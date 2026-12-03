"""Edit graph node coordinates in UE 5.7 text-package exports."""

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import tempfile


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, f"Duplicate JSON key {key!r}")
        result[key] = value
    return result


def _node_exports(package, graph_path):
    summary = package["Summary"]
    versions = ("Tag", "LegacyFileVersion", "FileVersionUE4", "FileVersionUE5", "FileVersionLicenseeUE4")
    _require(tuple(summary.get(key) for key in versions) == (-1641380927, -9, 522, 1018, 0),
             "Unsupported UE text-package version (requires UE 5.7 tagged exports)")
    pkg = summary["PackageName"]
    asset = pkg.rsplit("/", 1)[-1]
    path = f"{pkg}.{asset}:"
    _require(graph_path.startswith(path), "The supplied graph belongs to a different package")
    graph = graph_path[len(path):]
    _require(graph and "." not in graph and ":" not in graph, "Expected a directly owned Blueprint graph")
    exports = package["Exports"]
    table = package["ExportTable"]
    _require(isinstance(table, list) and isinstance(exports, dict), "Invalid package export table")

    def find_child(outer, name):
        matches = [idx for idx, entry in enumerate(table, 1)
                   if entry["ObjectName"] == name and entry["OuterIndex"] == outer]
        _require(len(matches) == 1, f"Expected one {name!r} export under outer {outer}")
        return matches[0]

    blueprint_index = find_child(0, asset)
    graph_index = find_child(blueprint_index, graph)
    graph_key = f"{asset}:{graph}"
    nodes = exports[graph_key]["Properties"]["__Value"]["Nodes"]
    _require(nodes["__Type"] == "ArrayProperty(ObjectProperty)" and isinstance(nodes["__Value"], list),
             "Unsupported graph Nodes array")
    members = {}
    for index in nodes["__Value"]:
        _require(isinstance(index, str) and re.fullmatch(r"[1-9][0-9]*", index),
                 "Graph contains an invalid node export reference")
        number = int(index)
        _require(number <= len(table), "Graph node reference exceeds the export table")
        entry = table[number - 1]
        name = entry["ObjectName"]
        _require(entry["OuterIndex"] == graph_index and name not in members,
                 f"Wrong or duplicate graph node export {name}")
        members[name] = exports[f"{graph_key}.{name}"]
    return members


def tagged_properties(data, names):
    """Yield top-level UE 5.7 tags. Bytes after NAME_None belong to native serialization."""
    _require(data[:1] == b"\x00", "Unsupported class serialization control extensions")
    position = 1

    def integer():
        nonlocal position
        _require(position + 4 <= len(data), "Truncated property header")
        value, = struct.unpack_from("<i", data, position)
        position += 4
        return value

    def local_name():
        index = integer()
        _require(0 <= index < len(names), "Invalid property name-table reference")
        return names[index]

    while True:
        start = position
        name = local_name()
        if name == "None":
            return
        # FPropertyTypeName serializes the complete type as preorder (FName, child count) pairs.
        remaining = 1
        type_tree = []
        while remaining:
            label, children = local_name(), integer()
            _require(0 <= children <= len(names), "Invalid property type arity")
            type_tree.append((label, children))
            remaining += children - 1
        size = integer()
        _require(size >= 0 and position < len(data), "Invalid property payload size")
        flags = data[position]
        position += 1
        _require(not flags & ~0x3B, "Unsupported property extensions or tag flags")
        position += (4 if flags & 1 else 0) + (16 if flags & 2 else 0)
        _require(position + size <= len(data), "Truncated property payload")
        yield name, type_tree, flags, start, position, size
        position += size


def _tags(data, names):
    result = {}
    for name, type_tree, flags, start, position, size in tagged_properties(data, names):
        if name in ("NodePosX", "NodePosY", "NodeGuid"):
            _require(name not in result, f"Duplicate top-level {name} property")
            if name == "NodeGuid":
                _require(type_tree == [("StructProperty", 1), ("Guid", 1), ("/Script/CoreUObject", 0)]
                         and flags == 8 and size == 16, "Unsupported NodeGuid property")
            else:
                _require(type_tree == [("IntProperty", 0)] and flags == 0 and size == 4,
                         f"Unsupported {name} property")
            result[name] = (start, position)
    return result


def _coordinate_pair(move, key):
    values = move[key]
    _require(isinstance(values, (list, tuple)) and len(values) == 2
             and all(type(n) is int and -(2**31) <= n < 2**31 for n in values),
             f"Expected two int32 coordinates in {key}")
    return values


def _edit_node(export, move):
    body = export["BaseClassAutoGen"]
    names, data = body["Names"], body["Data"]
    _require(isinstance(names, list) and all(isinstance(n, str) for n in names)
             and len(names) == len(set(names)), "Unsupported local FName table")
    _require(isinstance(data, dict) and isinstance(data.get("Base64"), list)
             and all(isinstance(s, str) for s in data["Base64"]), "Unsupported node payload encoding")
    blob = bytearray(base64.b64decode("".join(data["Base64"]), validate=True))
    _require(hashlib.sha1(blob).hexdigest() == data["Digest"].lower(), "Node export digest mismatch")
    tags = _tags(blob, names)
    _require("NodeGuid" in tags, "Missing top-level NodeGuid")
    guid_start, guid_offset = tags["NodeGuid"]
    guid = "".join(f"{word:08X}" for word in struct.unpack_from("<4I", blob, guid_offset))
    _require(guid == move["guid"].upper(), f"NodeGuid mismatch for {move['name']}")
    old, new = _coordinate_pair(move, "from"), _coordinate_pair(move, "to")
    insert = bytearray()
    for idx, axis in enumerate(("NodePosX", "NodePosY")):
        field = tags.get(axis)
        value = struct.unpack_from("<i", blob, field[1])[0] if field else 0
        _require(value == old[idx], f"Stale {axis} for {move['name']}: expected {old[idx]}, found {value}")
        if value == new[idx]:
            continue
        if field:
            struct.pack_into("<i", blob, field[1], new[idx])
        else:
            # The tagged stream omits defaults. Append local names to preserve every existing index.
            for label in (axis, "IntProperty"):
                if label not in names:
                    names.append(label)
            insert.extend(struct.pack("<iiiiBi", names.index(axis), names.index("IntProperty"), 0, 4, 0, new[idx]))
    if list(old) == list(new):
        return False
    blob[guid_start:guid_start] = insert
    encoded = base64.b64encode(blob).decode("ascii")
    data["Base64"] = [encoded[i:i + 120] for i in range(0, len(encoded), 120)]
    data["Digest"] = hashlib.sha1(blob).hexdigest()
    return True


def edit_position_exports(text_file: Path, graph_path: str, moves: list[dict]) -> None:
    """Atomically update a stock .utxt working copy after validating all requested exports."""
    path = Path(text_file)
    _require(path.suffix.lower() == ".utxt" and not path.is_symlink(), "Expected a regular .utxt file")
    original = path.read_bytes()
    package = json.loads(original.decode("utf-8-sig"), object_pairs_hook=_unique_keys)
    changed = False
    seen_names, seen_guids = set(), set()
    try:
        nodes = _node_exports(package, graph_path)
        for move in moves:
            name, guid = move["name"], move["guid"]
            _require(isinstance(guid, str) and re.fullmatch(r"[0-9a-fA-F]{32}", guid)
                     and int(guid, 16) != 0, f"Expected a valid 32-digit NodeGuid for {name}")
            _require(name not in seen_names and guid.upper() not in seen_guids, "Repeated node in move plan")
            seen_names.add(name)
            seen_guids.add(guid.upper())
            _require(name in nodes, f"Requested node {name!r} is missing from graph {graph_path}")
            if _edit_node(nodes[name], move):
                changed = True
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"Unsupported text-package layout or move plan: {exc}") from exc
    if changed:
        payload = json.dumps(package, ensure_ascii=False, allow_nan=False).encode("utf-8")
        descriptor, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            _require(path.read_bytes() == original, "Text package changed while preparing the edit")
            os.replace(temp, path)
        finally:
            Path(temp).unlink(missing_ok=True)
