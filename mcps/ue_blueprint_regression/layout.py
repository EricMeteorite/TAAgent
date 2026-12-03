"""Plan local Blueprint node positions from UE's native copied-node text."""

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID


@dataclass
class Pin:
    id: str
    name: str
    direction: str
    category: str
    links: list
    hidden: bool


@dataclass
class Node:
    name: str
    kind: str
    guid: str | None = None
    x: int = 0
    y: int = 0
    width: int | None = None
    height: int | None = None
    pins: list[Pin] = field(default_factory=list)


def _guid(value):
    return UUID(value.strip('"')).hex.upper()


def _fields(text):
    """Read top-level key=value pairs without splitting quoted strings or tuples."""
    start = depth = 0
    quoted = escaped = False
    for index, char in enumerate(text + ","):
        if escaped:
            escaped = False
        elif quoted and char == "\\":
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif not quoted:
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            elif char == "," and depth == 0:
                item = text[start:index].strip()
                if item:
                    key, sep, value = item.partition("=")
                    if not sep:
                        raise ValueError(f"Invalid pin field: {item!r}")
                    yield key.strip(), value.strip()
                start = index + 1
    if quoted or depth != 0:
        raise ValueError("Unbalanced pin text")


def _pin(text):
    if not (text.startswith("(") and text.endswith(")")):
        raise ValueError("Incomplete pin record")
    attrs = dict(_fields(text[1:-1]))
    if not attrs.get("PinId"):
        raise ValueError("Missing PinId")
    direction = attrs.get("Direction", "EGPD_Input").strip('"').split("::")[-1]
    if direction not in ("EGPD_Input", "EGPD_Output"):
        raise ValueError(f"Invalid pin direction {direction!r}")
    refs = attrs.get("LinkedTo", "()")
    if not (refs.startswith("(") and refs.endswith(")")):
        raise ValueError("Invalid LinkedTo record")
    links = []
    for ref in refs[1:-1].split(","):
        if ref.strip():
            owner, pin_id = ref.strip().rsplit(None, 1)
            links.append((owner, _guid(pin_id)))
    return Pin(_guid(attrs["PinId"]), attrs.get("PinName", "").strip('"'),
               "input" if direction == "EGPD_Input" else "output",
               attrs.get("PinType.PinCategory", "").strip('"'), links,
               attrs.get("bHidden", "False").lower() == "true")


def parse_graph(text):
    """Return outermost copied nodes by object name, preserving native pin order."""
    nodes = {}
    seen_guids = set()
    node = None
    depth = 0
    for raw in text.lstrip("\ufeff").splitlines():
        line = raw.strip()
        if line.startswith("Begin Object"):
            if depth == 0:
                attrs = dict(re.findall(r'\b(\w+)=("[^"]*"|[^\s]+)', line))
                name = attrs.get("Name", "").strip('"')
                kind = attrs.get("Class", "").strip('"')
                if not name or not kind or name in nodes:
                    raise ValueError(f"Missing or duplicate node name/class: {line}")
                node = Node(name, kind.rsplit(".", 1)[-1])
                nodes[name] = node
            depth += 1
        elif line == "End Object":
            if depth == 0:
                raise ValueError("Unexpected End Object")
            depth -= 1
            if depth == 0:
                node = None
        elif depth == 1 and line.startswith("CustomProperties Pin "):
            pin = _pin(line[len("CustomProperties Pin "):])
            if any(existing.id == pin.id for existing in node.pins):
                raise ValueError(f"Duplicate PinId on {node.name}: {pin.id}")
            node.pins.append(pin)
        elif depth == 1:
            key, _, value = line.partition("=")
            if key == "NodeGuid":
                node.guid = _guid(value)
                if node.guid in seen_guids:
                    raise ValueError(f"Duplicate NodeGuid: {node.guid}")
                seen_guids.add(node.guid)
            elif key in ("NodePosX", "NodePosY", "NodeWidth", "NodeHeight"):
                attr = {"NodePosX": "x", "NodePosY": "y", "NodeWidth": "width", "NodeHeight": "height"}[key]
                setattr(node, attr, int(value))
        elif depth == 0 and line:
            raise ValueError(f"Unexpected text outside a copied node: {line[:80]}")
    if depth or not nodes:
        raise ValueError("Expected complete Begin Object / End Object node blocks")
    return nodes


def _resolve(graph, identifier):
    if identifier in graph:
        return identifier
    try:
        guid = _guid(identifier)
    except ValueError:
        guid = None
    if guid:
        for node in graph.values():
            if node.guid == guid:
                return node.name
    raise ValueError(f"Node not found in full graph: {identifier}")


def _internal_edges(graph, selected):
    """Yield physical links with both endpoints inside the requested selection."""
    pins = {(name, p.id): p for name in selected for p in graph[name].pins}
    for (name, pin_id), pin in pins.items():
        for other_name, other_id in pin.links:
            if other_name not in selected:
                continue
            other = pins.get((other_name, other_id))
            if not other or other.direction == pin.direction or (name, pin_id) not in other.links:
                raise ValueError(f"Unresolved, asymmetric or misdirected link at {name}.{pin.name}")
            if pin.direction == "input":
                yield other_name, other, name, pin


def _roles(graph, selected):
    edges = set()
    for source, source_pin, sink, sink_pin in _internal_edges(graph, selected):
        if source_pin.category.lower() == "exec" or sink_pin.category.lower() == "exec":
            raise ValueError("Selected nodes must form a two-source data graph without internal exec links")
        edges.add((sink, sink_pin.id, source, source_pin.id))
    consumers = {edge[0] for edge in edges}
    if len(edges) != 2 or len(consumers) != 1:
        raise ValueError("Expected exactly two selected data edges feeding one consumer")
    consumer = consumers.pop()
    by_input = {pin_id: source for _, pin_id, source, _ in edges}
    sources = [by_input[pin.id] for pin in graph[consumer].pins if pin.id in by_input]
    if len(sources) != 2 or set(sources) != selected - {consumer}:
        raise ValueError("Expected two distinct input pins fed by two distinct source nodes")
    return sources, consumer


def _exec_chain(graph, selected):
    """Identify a three-step execution path by selected pins, regardless of other branches."""
    successors = {}
    for source, output, sink, input_pin in _internal_edges(graph, selected):
        if (output.category.lower() != "exec" or input_pin.category.lower() != "exec"
                or source in successors or sink in successors.values() or source == sink):
            raise ValueError("Expected one unambiguous chain of two execution links inside the selection")
        successors[source] = sink
    heads = selected - set(successors.values())
    if len(successors) != 2 or len(heads) != 1:
        raise ValueError("Expected a three-node execution chain")
    first, = heads
    second = successors.get(first)
    if second not in successors:
        raise ValueError("The selected execution links do not form one connected path")
    return first, second, successors[second]


def _dimensions(node, override):
    if override is not None:
        if (not isinstance(override, (tuple, list)) or len(override) != 2
                or not all(type(n) is int and n > 0 for n in override)):
            raise ValueError(f"Expected positive integer [width, height] for {node.name}")
        return tuple(override), False
    if node.width and node.width > 0 and node.height and node.height > 0:
        return (node.width, node.height), False
    visible = [p for p in node.pins if not p.hidden]
    rows = max(sum(p.direction == direction for p in visible) for direction in ("input", "output"))
    label = max((len(p.name) for p in visible), default=0)
    compact = node.kind in ("K2Node_VariableGet", "K2Node_Knot")
    width = max(176 if compact else 256, 72 + label * 9)
    height = 24 + max(1, rows) * 24 if compact else 56 + max(1, rows) * 28
    return (max(node.width or 0, width), max(node.height or 0, height)), True


def _ceil_div(n, d):
    return -(-n // d)


def _translation(positions, dimensions, obstacles, containers, grid, clearance):
    """Find the closest grid translation that leaves all three rectangles free."""
    blocked = []
    x_min = y_min = -float("inf")
    x_max = y_max = float("inf")
    for name, (x, y) in positions.items():
        w, h = dimensions[name]
        for ox, oy, ow, oh in containers:
            x_min = max(x_min, _ceil_div(ox - x, grid))
            x_max = min(x_max, (ox + ow - x - w) // grid)
            y_min = max(y_min, _ceil_div(oy - y, grid))
            y_max = min(y_max, (oy + oh - y - h) // grid)
        for ox, oy, ow, oh in obstacles:
            # Strict overlap: exactly clearance apart is a valid placement.
            lo_x = (ox - clearance - x - w) // grid + 1
            hi_x = _ceil_div(ox + ow + clearance - x, grid) - 1
            lo_y = (oy - clearance - y - h) // grid + 1
            hi_y = _ceil_div(oy + oh + clearance - y, grid) - 1
            if lo_x <= hi_x and lo_y <= hi_y:
                blocked.append((lo_x, hi_x, lo_y, hi_y))
    if x_min > x_max or y_min > y_max:
        raise ValueError("The layout does not fit inside its surrounding comment")

    # For any interval with an unchanged obstacle set, only the x closest
    # to zero can improve the answer. Check where a blocked rectangle ends.
    clamp = lambda value, low, high: min(max(value, low), high)
    xs = {clamp(0, x_min, x_max)}
    for left, right, _, _ in blocked:
        xs.update((clamp(left - 1, x_min, x_max), clamp(right + 1, x_min, x_max)))
    best = None
    for dx in sorted(xs, key=abs):
        if best and dx * dx > best[0][0]:
            break
        intervals = sorted((low, high) for left, right, low, high in blocked if left <= dx <= right)
        nearest = clamp(0, y_min, y_max)
        above = below = nearest
        for low, high in intervals:
            if low <= below <= high:
                below = high + 1
        for low, high in reversed(intervals):
            if low <= above <= high:
                above = low - 1
        for dy in (below, above):
            if y_min <= dy <= y_max:
                score = (dx * dx + dy * dy, abs(dx), abs(dy), dy, dx)
                if best is None or score < best[0]:
                    best = (score, (dx * grid, dy * grid))
    if best is None:
        raise ValueError("No collision-free placement inside the surrounding comment")
    return best[1]


def plan_layout(graph, selection, *, shape="two_sources", sizes=None, grid=16, column_gap=96, row_gap=32, clearance=16):
    """Plan changes in graph units; do not mutate the graph or its selection."""
    if type(grid) is not int or grid < 1:
        raise ValueError("grid must be a positive integer")
    if any(type(n) is not int or n < 0 for n in (column_gap, row_gap, clearance)):
        raise ValueError("column_gap, row_gap and clearance must be nonnegative integers")
    selected = {_resolve(graph, name) for name in selection}
    if len(selection) != 3 or len(selected) != 3:
        raise ValueError("Select exactly three distinct nodes")
    if shape not in ("two_sources", "exec_chain"):
        raise ValueError("Supported layout shapes are two_sources and exec_chain")
    if sizes is not None and not isinstance(sizes, dict):
        raise ValueError("sizes must be a JSON object mapping node identifiers to [width, height]")
    overrides = {_resolve(graph, key): size for key, size in (sizes or {}).items()}
    dimensions = {}
    estimated = []
    for n in graph.values():
        dimensions[n.name], approximate = _dimensions(n, overrides.get(n.name))
        if approximate:
            estimated.append(n.name)

    # Maintain each node's original grid phase, even on off-grid legacy graphs.
    def at_or_before(want, original):
        return original + (want - original) // grid * grid
    def at_or_after(want, original):
        return original + _ceil_div(want - original, grid) * grid
    if shape == "exec_chain":
        chain = _exec_chain(graph, selected)
        target = graph[chain[-1]]
        positions = {target.name: (target.x, target.y)}
        right = target.x
        for name in reversed(chain[:-1]):
            n = graph[name]
            right = at_or_before(right - column_gap - dimensions[name][0], n.x)
            positions[name] = (right, at_or_before(target.y, n.y))
        positions = {name: positions[name] for name in chain}
        roles = {"shape": shape, "chain": list(chain)}
    else:
        sources, consumer = _roles(graph, selected)
        target = graph[consumer]
        first, second = (graph[name] for name in sources)
        left = target.x - column_gap - max(dimensions[name][0] for name in sources)
        total_height = dimensions[first.name][1] + row_gap + dimensions[second.name][1]
        top = target.y + (dimensions[consumer][1] - total_height) // 2
        first_y = at_or_before(top, first.y)
        second_y = at_or_after(first_y + dimensions[first.name][1] + row_gap, second.y)
        positions = {
            first.name: (at_or_before(left, first.x), first_y),
            second.name: (at_or_before(left, second.x), second_y),
            consumer: (target.x, target.y),
        }
        roles = {"consumer": consumer, "sources": sources}
    obstacles, containers = [], []
    for name, n in graph.items():
        if name in selected:
            continue
        w, h = dimensions[name]
        rect = (n.x, n.y, w, h)
        if n.kind == "EdGraphNode_Comment":
            inside = [n.x <= graph[k].x and n.y <= graph[k].y
                      and graph[k].x + dimensions[k][0] <= n.x + w
                      and graph[k].y + dimensions[k][1] <= n.y + h for k in positions]
            if all(inside):
                containers.append(rect)
                continue
            if any(inside):
                raise ValueError(f"Selection crosses the boundary of comment {name}")
        obstacles.append(rect)
    dx, dy = _translation(positions, dimensions, obstacles, containers, grid, clearance)
    moves = []
    for name, (x, y) in positions.items():
        n = graph[name]
        dest = [x + dx, y + dy]
        delta = [dest[0] - n.x, dest[1] - n.y]
        moves.append({"name": name, "guid": n.guid, "from": [n.x, n.y], "to": dest,
                      "delta": delta, "grid_steps": [value // grid for value in delta],
                      "size": list(dimensions[name])})
    warnings = []
    if estimated:
        warnings.append("Some node bounds are estimated. Supply measured graph-unit sizes for exact clearance.")
    return {"schema_version": 1, "grid": grid, **roles,
            "moves": moves, "estimated_sizes": sorted(estimated), "warnings": warnings}


def _read(path):
    data = Path(path).read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    return data.decode("utf-8-sig")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--graph", required=True, help="Entire graph copied as UE node text")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--selection", help="Text copied from the three originally selected nodes")
    group.add_argument("--nodes", nargs=3, help="Three node object names or GUIDs, in any order")
    parser.add_argument("--sizes", help="JSON mapping node object names or GUIDs to measured [width,height]")
    parser.add_argument("--grid", type=int, default=16, help="Editor keyboard nudge size in graph units")
    parser.add_argument("--shape", choices=("two_sources", "exec_chain"), default="two_sources")
    parser.add_argument("--column-gap", type=int, default=96)
    parser.add_argument("--row-gap", type=int, default=32)
    parser.add_argument("--clearance", type=int, default=16)
    parser.add_argument("--output", help="Write plan JSON to a file instead of stdout")
    args = parser.parse_args(argv)
    try:
        graph = parse_graph(_read(args.graph))
        if args.selection:
            snapshot = parse_graph(_read(args.selection))
            selection = []
            for node in snapshot.values():
                counterpart = graph.get(node.name)
                if not counterpart or (node.guid and node.guid != counterpart.guid):
                    raise ValueError(f"Selection does not match full graph: {node.name}")
                selection.append(node.name)
        else:
            selection = args.nodes
        sizes = json.loads(_read(args.sizes)) if args.sizes else None
        plan = plan_layout(graph, selection, shape=args.shape, sizes=sizes, grid=args.grid, column_gap=args.column_gap,
                           row_gap=args.row_gap, clearance=args.clearance)
        output = json.dumps(plan, indent=2, ensure_ascii=True) + "\n"
        if args.output:
            Path(args.output).write_text(output, encoding="utf-8")
        else:
            sys.stdout.write(output)
    except (OSError, ValueError) as error:
        parser.exit(2, f"Layout error: {error}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
