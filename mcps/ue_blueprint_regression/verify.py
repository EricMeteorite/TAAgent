"""Verify a layout change using two full Unreal Blueprint clipboard exports."""

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

from .layout import parse_graph


OBJECT_NAME = re.compile(r'(?:^|\s)Name=(?:"([^"]+)"|([^\s]+))')
POSITION = re.compile(r"NodePos([XY])=(-?\d+)")
GUID = re.compile(r"[0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


def read_text(path):
    data = Path(path).read_bytes()
    return data.decode("utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")


def object_records(text):
    """Keep the original node payload, including nested objects and opaque properties."""
    records = {}
    depth = 0
    for number, line in enumerate(text.split("\n"), start=1):
        line = line.removesuffix("\r")
        stripped = line.strip()
        if depth == 0:
            if not stripped:
                continue
            header = OBJECT_NAME.search(stripped)
            if not stripped.startswith("Begin Object ") or not header:
                raise ValueError(f"Expected a named top-level Begin Object at line {number}")
            name = header.group(1) or header.group(2)
            if name in records:
                raise ValueError(f"Duplicate top-level node name {name}")
            records[name] = []
            coordinates = set()
        if depth == 1 and (match := POSITION.fullmatch(stripped)):
            axis = match.group(1)
            if axis in coordinates:
                raise ValueError(f"Duplicate NodePos{axis} for {name}")
            coordinates.add(axis)
            continue
        records[name].append(line)
        if stripped.startswith("Begin Object "):
            depth += 1
        elif stripped == "End Object":
            depth -= 1
    if depth or not records:
        raise ValueError("Incomplete or empty Unreal object export")
    return records


def graph_index(nodes):
    """Use node-qualified pins, including both endpoints of boundary connections."""
    pins = set()
    links = Counter()
    for name, node in nodes.items():
        for pin in node.pins:
            source = (name, pin.id.upper())
            if source in pins:
                raise ValueError(f"Duplicate pin identity {source}")
            pins.add(source)
            for target_name, target_id in pin.links:
                links[source, (target_name, target_id.upper())] += 1
    edges = set()
    for (source, target), count in links.items():
        if target not in pins:
            raise ValueError(f"Unresolved link from {source} to {target}; a full graph export is required")
        if links[target, source] != count:
            raise ValueError(f"Asymmetric link between {source} and {target}")
        edges.add(tuple(sorted((source, target))))
    return pins, edges


def checked_position(value):
    if not isinstance(value, list) or len(value) != 2 or any(type(item) is not int for item in value):
        raise ValueError("Expected an integer coordinate pair [x, y]")
    return tuple(value)


def resolve_name(key, nodes):
    if not isinstance(key, str) or not key:
        raise ValueError("A node name or GUID is required")
    if key in nodes:
        return key
    unwrapped = key.removeprefix("{").removesuffix("}")
    if GUID.fullmatch(unwrapped):
        guid = unwrapped.replace("-", "").upper()
        matches = [name for name, node in nodes.items() if node.guid == guid]
        if len(matches) == 1:
            return matches[0]
    raise ValueError(f"Unresolved or ambiguous node identity {key}")


def expected_positions(nodes, *, plan, expect):
    targets = {}

    def add(name, target):
        if name in targets:
            raise ValueError(f"Duplicate target for {name}")
        targets[name] = checked_position(target)

    if plan is not None:
        if not isinstance(plan, dict) or plan.get("schema_version") != 1 or not isinstance(plan.get("moves"), list):
            raise ValueError("Expected a schema_version 1 layout plan with a moves list")
        for move in plan["moves"]:
            if not isinstance(move, dict):
                raise ValueError("Invalid plan move")
            name = resolve_name(move.get("name") or move.get("guid"), nodes)
            if move.get("guid") is not None and resolve_name(move["guid"], nodes) != name:
                raise ValueError(f"Plan GUID and name refer to different nodes for {name}")
            if checked_position(move.get("from")) != (nodes[name].x, nodes[name].y):
                raise ValueError(f"Plan has a stale starting position for {name}")
            add(name, move.get("to"))
    elif expect is not None:
        if not isinstance(expect, dict):
            raise ValueError("Expected a JSON object mapping node names or GUIDs to [x, y]")
        for key, target in expect.items():
            add(resolve_name(key, nodes), target)
    return targets


def set_changes(before, after):
    return {"removed": sorted(before - after), "added": sorted(after - before)}


def verify(before_text, after_text, *, plan=None, expect=None):
    before_records = object_records(before_text)
    after_records = object_records(after_text)
    before = parse_graph(before_text)
    after = parse_graph(after_text)
    if before.keys() != before_records.keys() or after.keys() != after_records.keys():
        raise ValueError("Graph parser did not recognize every exported top-level object")
    before_pins, before_edges = graph_index(before)
    after_pins, after_edges = graph_index(after)
    targets = expected_positions(before, plan=plan, expect=expect)
    differences = {}
    for kind, old, new in (
        ("nodes", before.keys(), after.keys()),
        ("pins", before_pins, after_pins),
        ("connections", before_edges, after_edges),
    ):
        if old != new:
            differences[kind] = set_changes(old, new)

    moved = []
    for name in sorted(before.keys() & after.keys()):
        original = (before[name].x, before[name].y)
        actual = (after[name].x, after[name].y)
        expected = targets.get(name, original)
        if actual != original:
            moved.append({"name": name, "from": original, "to": actual})
        if actual != expected:
            differences.setdefault("positions", []).append({"name": name, "expected": expected, "actual": actual})
        left, right = before_records[name], after_records[name]
        if left != right:
            first = next((i for i, (a, b) in enumerate(zip(left, right)) if a != b), min(len(left), len(right)))
            differences.setdefault("content", []).append({
                "name": name,
                "record": first + 1,
                "before": left[first].strip()[:300] if first < len(left) else None,
                "after": right[first].strip()[:300] if first < len(right) else None,
            })

    def counts(nodes, pins, edges):
        return {
            "nodes": len(nodes),
            "pins": len(pins),
            "connections": len(edges),
            "boundary_connections": sum((a[0] in targets) != (b[0] in targets) for a, b in edges),
        }

    return {
        "ok": not differences,
        "before": counts(before, before_pins, before_edges),
        "after": counts(after, after_pins, after_edges),
        "moved": moved,
        "differences": differences,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", help="Full graph export before layout")
    parser.add_argument("after", help="Full graph export after layout")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", help="JSON plan from ue_blueprint_layout.py")
    mode.add_argument("--expect", help="JSON file mapping node names or GUIDs to expected [x, y]")
    mode.add_argument("--unchanged", action="store_true", help="Require identical coordinates for every node")
    args = parser.parse_args()
    try:
        plan = json.loads(read_text(args.plan)) if args.plan else None
        expect = json.loads(read_text(args.expect)) if args.expect else None
        if (args.plan and plan is None) or (args.expect and expect is None):
            raise ValueError("Expected a JSON object, got null")
        report = verify(read_text(args.before), read_text(args.after), plan=plan, expect=expect)
        status = 0 if report["ok"] else 1
    except (OSError, ValueError) as error:
        report = {"ok": False, "error": str(error)}
        status = 2
    print(json.dumps(report, indent=2))
    return status


if __name__ == "__main__":
    sys.exit(main())
