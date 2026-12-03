"""Read material slot assignments from stock UE's GETALL output during PIE."""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path


def material_capture_commands(cases):
    """Build a read-only console batch. Never put assertion values into UE commands."""
    components = {case["component"] for case in cases if "material_slot" in case}
    if not components:
        return ""
    # For names with punctuation, avoid interpolating any part into the console.
    # One unfiltered query then covers all requested names.
    filters = ([" NAME=" + name for name in sorted(components)]
               if all(re.fullmatch(r"\w{1,200}", name) for name in components) else [""])
    # GETALL prints array entries without a length. Capture overrides twice so
    # one missing last line cannot turn a real override into a mesh fallback.
    commands = [f"GETALL StaticMeshComponent {prop}{suffix}"
                for prop in ("OverrideMaterials", "StaticMesh", "OverrideMaterials") for suffix in filters]
    commands.extend(["GETALL MaterialInstanceDynamic Parent", "GETALL StaticMesh StaticMaterials"])
    # UE's TickDeferredCommands takes a snapshot of its queue per frame.
    return ",".join("DEFER DEFER " + command for command in commands)


_LOG = re.compile(r"^\[[\d.:-]+\]\[\s*(\d+)\](.*)$")
_START = re.compile(r"LogWorld: Bringing World (\S+) up for play\b")
_END = re.compile(r"LogWorld: BeginTearingDown for (\S+)")
_COMMAND = re.compile(r"Cmd:\s*GETALL\s+(StaticMeshComponent|MaterialInstanceDynamic|StaticMesh)\s+"
                      r"(OverrideMaterials|StaticMesh|Parent|StaticMaterials)(?:\s+NAME=\w+)?\s*$", re.I)
_HEADER = re.compile(r"\d+\) (\S+) (/.+)\.(OverrideMaterials|StaticMesh|Parent|StaticMaterials) =(?: (.*))?")
_ELEMENT = re.compile(r"\s+(\d+): (.*)")
_REF = re.compile(r"(?:/Script/[\w.]+\.)?(\w+)'(/[^']+)'")
_SLOT_INTERFACE = re.compile(r'(?:^\(|,)MaterialInterface=("([^"]*)"|[^,)]*)')


@dataclass
class _Property:
    line: int
    frame: int
    command_line: int
    value: str | None
    elements: dict = field(default_factory=dict)
    element_lines: dict = field(default_factory=dict)
    valid: bool = True
    complete: bool = False


def _properties(path, world):
    if not isinstance(world, str):
        raise ValueError("Missing live PIE world in the session log")
    package = world.partition(".")[0]
    if not re.fullmatch(r"UEDPIE_\d+_.+", package.rsplit("/", 1)[-1]):
        raise ValueError("Material capture requires an identified PIE world package")
    batches = []
    properties = None
    active = closed = False
    command = current = None
    command_line = 0
    with Path(path).open(encoding="utf-8-sig", errors="replace") as stream:
        for number, line in enumerate(stream, 1):
            entry = _LOG.fullmatch(line.rstrip("\r\n"))
            if not entry:
                continue
            frame, message = int(entry[1]), entry[2]
            if start := _START.match(message):
                if start[1].partition(".")[0] == package:
                    if active or closed:
                        raise ValueError("Repeated PIE lifecycle for material capture")
                    active = True
                continue
            if not active:
                continue
            if end := _END.match(message):
                if end[1].partition(".")[0] == package:
                    active, closed = False, True
                continue
            if message.startswith("Cmd:"):
                if current:
                    current.complete = True
                command = _COMMAND.fullmatch(message)
                command_line = number
                current = None
                if not command:
                    properties = None
                elif properties is None:
                    properties = defaultdict(list)
                    batches.append(properties)
            elif command and (header := _HEADER.fullmatch(message)):
                if current:
                    current.complete = True
                current = None
                if header[3].casefold() == command[2].casefold():
                    current = _Property(number, frame, command_line, header[4])
                    if header[3] in ("OverrideMaterials", "StaticMaterials") and header[4]:
                        current.valid = False
                    properties[header[2], header[3]].append(current)
            elif current and (item := _ELEMENT.fullmatch(message)):
                index = int(item[1])
                if index != len(current.elements):
                    current.valid = False
                current.elements[index] = item[2]
                current.element_lines[index] = number
            elif current and (message[:1].isspace() or re.match(r"\d+\)", message)):
                current.valid = False  # Unrecognized array continuation.
    if not closed:
        raise ValueError("Material capture has no complete matching PIE log lifecycle")
    # A later, unrelated query must not fill a missing reference in our batch.
    # UE labels log lines as its log writer drains them, so even a single
    # synchronous native GETALL command may span many printed frame numbers.
    return next((batch for batch in reversed(batches)
                 if any(key == "OverrideMaterials" for _, key in batch)), {})


def _read(properties, path, key, slot=None):
    records = properties.get((path, key))
    if not records:
        raise ValueError(f"No native GETALL record for {path}.{key}")
    values = {r.value if slot is None else r.elements.get(slot) for r in records}
    if len(values) != 1 or not all(r.valid for r in records):
        raise ValueError(f"Inconsistent or incomplete GETALL records for {path}.{key}")
    value = values.pop()
    if key == "OverrideMaterials" and value is None:
        bounded = {r.command_line for r in records if r.complete}
        if len(bounded) < 2 or not all(r.complete for r in records):
            raise ValueError(f"Unconfirmed end of OverrideMaterials before slot {slot} on {path}")
    return value, records[-1]


def _reference(text):
    if not isinstance(text, str) or not (match := _REF.fullmatch(text)):
        raise ValueError(f"Missing or unrecognized Unreal object reference: {text!r}")
    return match[1], match[2]


def _observe(row, properties, world):
    actor, component, slot = row["actor"], row["component"], row["material_slot"]
    package = world.partition(".")[0]
    candidates = []
    for path, prop in properties:
        outer, colon, chain = path.partition(":")
        names = chain.split(".")
        if (prop == "OverrideMaterials" and colon and outer.partition(".")[0] == package
                and names[-1] == component and actor in names[1:-1]):
            candidates.append(path)
    if len(candidates) != 1:
        raise ValueError(f"Expected one PIE GETALL component for {actor}.{component}, found {len(candidates)}")
    path = row["component_path"] = candidates[0]
    value, record = _read(properties, path, "OverrideMaterials", slot)
    row.update(source="OverrideMaterials", log_line=record.line, log_frame=record.frame)
    if value is None or value == "None":
        mesh, _ = _read(properties, path, "StaticMesh")
        _, mesh_path = _reference(mesh)
        row["static_mesh"] = mesh_path
        default, default_record = _read(properties, mesh_path, "StaticMaterials", slot)
        interface = _SLOT_INTERFACE.search(default or "")
        if not interface:
            raise ValueError(f"No readable StaticMaterials[{slot}].MaterialInterface on {mesh_path}")
        value = interface[2] or interface[1]
        row.update(source="StaticMaterials", mesh_material_log_line=default_record.line,
                   slot_log_line=default_record.element_lines[slot])
    else:
        row["slot_log_line"] = record.element_lines[slot]
    klass, material = _reference(value)
    row.update(observed_material=material, observed_material_class=klass)
    if klass == "MaterialInstanceDynamic":
        try:
            parent, parent_record = _read(properties, material, "Parent")
            parent_class, parent_path = _reference(parent)
            row.update(observed_material_parent=parent_path, observed_material_parent_class=parent_class,
                       parent_log_line=parent_record.line)
        except ValueError as exc:
            row["parent_reason"] = str(exc)


def read_material_slots(log_path, play_world, cases):
    """Return observed assignments, before renderer-specific material substitution.

    A dynamic slot object and its immediate parent are separate observations.
    The caller joins the exact component path to its independent Object trace.
    """
    rows = [{**{key: case[key] for key in ("id", "actor", "component", "material_slot")},
             "component_path": None, "observed_material": None, "observed_material_class": None,
             "observed_material_parent": None, "reasons": []}
            for case in cases if "material_slot" in case]
    if not rows:
        return rows
    try:
        properties = _properties(log_path, play_world)
    except (OSError, ValueError) as exc:
        for row in rows:
            row["reasons"].append(str(exc))
        return rows
    for row in rows:
        try:
            _observe(row, properties, play_world)
        except ValueError as exc:
            row["reasons"].append(str(exc))
    return rows
