"""Read position property tags in uncooked Win64 map packages with UE5 version 1004.

The binary layout follows FPackageFileSummary, FObjectExport and the legacy
FPropertyTag serialization in UObject/PropertyTag.cpp. This version
predates the package SavedHash. Only existing, fixed-width int32 fields can
be written without shifting the rest of the map.
"""

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import struct
import tempfile


def _require(value, message):
    if not value:
        raise ValueError(message)


class _Reader:
    def __init__(self, data, offset=0, end=None):
        self.data = data
        self.pos = offset
        self.end = len(data) if end is None else end

    def take(self, length):
        _require(0 <= length <= self.end - self.pos, "Field exceeds its package section")
        start = self.pos
        self.pos += length
        return self.data[start:self.pos]

    def integer(self):
        return struct.unpack("<i", self.take(4))[0]

    def string(self):
        n = self.integer()
        if not n:
            return ""
        value = self.take(n if n > 0 else -2*n).decode("ascii" if n > 0 else "utf-16-le")
        _require(value.endswith("\0") and "\0" not in value[:-1], "Malformed UE string")
        return value[:-1]


@dataclass(frozen=True)
class Export:
    index: int
    owner: int
    name: str
    offset: int
    size: int


class LevelPackage:
    def __init__(self, data):
        self.data = data
        reader = _Reader(data)
        magic, legacy, _, ue4, ue5, licensee = struct.unpack("<6i", reader.take(24))
        _require((magic, legacy, ue4, ue5, licensee) == (-1641380927, -8, 522, 1004, 0),
                 "Unsupported binary map version for an equal-length coordinate edit (requires UE 522/1004)")
        reader.take(20 * reader.integer())  # Optimized custom versions: FGuid and int32.
        header_end = reader.integer()
        reader.string()  # Legacy FolderName
        flags = reader.integer()
        _require(flags & 0x20000 and not flags & (0x200 | 0x2000 | 0x80000000), "Expected an uncooked editor map")
        name_count, name_start = reader.integer(), reader.integer()
        reader.string()  # LocalizationId
        reader.take(8)  # Gatherable text count and offset
        count, start = reader.integer(), reader.integer()
        reader.take(8)  # Import count and offset
        depends = reader.integer()
        reader.take(16)  # soft references (count, offset), searchable names, thumbnails
        reader.take(32)  # LegacyGuid and PersistentGuid
        reader.take(8 * reader.integer())  # generation export/name counts
        for _ in range(2):  # SavedByEngineVersion and CompatibleWithEngineVersion
            reader.take(10)  # major, minor, patch, changelist
            reader.string()
        _require(reader.integer() == 0 and reader.integer() == 0, "Compressed map packages are unsupported")
        # FObjectExport is 108 bytes in version 1004, before REMOVE_OBJECT_EXPORT_PACKAGE_GUID.
        _require(0 < name_count and 0 < count and reader.pos <= name_start < start
                 and start + 108*count == depends <= header_end < len(data), "Invalid binary map tables")
        names = _Reader(data, name_start, start)
        self.names = []
        for _ in range(name_count):
            self.names.append(names.string())
            names.take(4)  # serialized lowercase and case-preserving FName hashes
        self.exports = []
        for i in range(count):
            entry = _Reader(data, start + i*108, start + (i+1)*108)
            entry.take(12)
            owner, name = entry.integer(), self._name(entry)
            entry.take(4)
            size, offset = struct.unpack("<qq", entry.take(16))
            _require(0 <= size and (not size or header_end <= offset <= len(data)-size), "Invalid export bounds")
            self.exports.append(Export(i+1, owner, name, offset, size))
        ranges = sorted((e.offset, e.offset+e.size) for e in self.exports if e.size)
        _require(all(left[1] <= right[0] for left, right in zip(ranges, ranges[1:])), "Overlapping export ranges")

    def _name(self, reader):
        index, suffix = reader.integer(), reader.integer()
        _require(0 <= index < len(self.names) and suffix >= 0, "Invalid FName in package")
        raw = self.names[index]
        return raw if suffix == 0 else f"{raw}_{suffix-1}"

    def _tags(self, export):
        r = _Reader(self.data, export.offset, export.offset + export.size)
        while (key := self._name(r)) != "None":
            kind = self._name(r)
            size, array_index = r.integer(), r.integer()
            param = None
            if kind == "StructProperty":
                param = self._name(r)
                r.take(16)  # StructGuid
            elif kind == "BoolProperty":
                r.take(1)
            elif kind in ("EnumProperty", "ByteProperty", "ArrayProperty", "SetProperty"):
                param = self._name(r)
            elif kind == "MapProperty":
                param = (self._name(r), self._name(r))
            else:
                _require(kind in ("IntProperty", "Int64Property", "FloatProperty", "DoubleProperty", "NameProperty",
                                  "StrProperty", "TextProperty", "ObjectProperty", "SoftObjectProperty",
                                  "ClassProperty", "SoftClassProperty"), f"Unsupported map node property type {kind}")
            has_guid = r.take(1)
            _require(has_guid in (b"\x00", b"\x01"), "Malformed property GUID flag")
            if has_guid == b"\x01":
                r.take(16)
            offset = r.pos
            payload = r.take(size)
            yield key, kind, param, array_index, offset, payload

    def graph_nodes(self, graph_path):
        world_path, sep, sub = graph_path.partition(":")
        package, dot, world = world_path.partition(".")
        chain = sub.split(".")
        _require(sep and dot and world == package.rsplit("/", 1)[-1] and len(chain) == 3
                 and chain[:2] == ["PersistentLevel", world], "Expected a persistent level Blueprint graph")
        owner = 0
        for name in (world, *chain):
            matches = [e for e in self.exports if e.name == name and e.owner == owner]
            _require(len(matches) == 1, f"Cannot uniquely resolve map export {name} under {owner}")
            graph = matches[0]
            owner = graph.index
        arrays = [t for t in self._tags(graph) if t[0] == "Nodes"]
        _require(len(arrays) == 1 and arrays[0][1:4] == ("ArrayProperty", "ObjectProperty", 0),
                 "Missing a typed EdGraph Nodes array")
        array = _Reader(arrays[0][-1])
        count = array.integer()
        _require(0 < count <= len(self.exports) and count*4 == array.end-array.pos, "Invalid graph membership count")
        result = {}
        for _ in range(count):
            idx = array.integer()
            _require(1 <= idx <= len(self.exports), "Invalid graph member export index")
            e = self.exports[idx-1]
            _require(e.owner == graph.index and e.name not in result, "Wrong or repeated graph member")
            result[e.name] = e
        return result

    def coordinate_edits(self, graph_path, moves):
        nodes = self.graph_nodes(graph_path)
        edits = []
        seen = set()
        for move in moves:
            name = move["name"]
            _require(name in nodes and name not in seen, f"Missing or repeated graph node {name}")
            seen.add(name)
            node = nodes[name]
            fields = {}
            for key, kind, param, arr, pos, payload in self._tags(node):
                if key not in ("NodeGuid", "NodePosX", "NodePosY"):
                    continue
                _require(arr == 0 and key not in fields, f"Duplicate or indexed {key} in {name}")
                if key == "NodeGuid":
                    _require(kind == "StructProperty" and param == "Guid" and len(payload) == 16, "Invalid node GUID")
                    fields[key] = "".join(f"{word:08X}" for word in struct.unpack("<4I", payload))
                else:
                    _require(kind == "IntProperty" and len(payload) == 4, f"Invalid {key}")
                    fields[key] = (pos, struct.unpack("<i", payload)[0])
            _require(fields.get("NodeGuid") == move["guid"].upper(), f"Binary and native NodeGuid differ on {name}")
            for axis, field in enumerate(("NodePosX", "NodePosY")):
                pos, old = fields.get(field, (None, 0))
                new = move["to"][axis]
                _require(type(new) is int and -(2**31) <= new < 2**31 and old == move["from"][axis],
                         f"Invalid or stale {field} on {name}")
                if old != new:
                    _require(pos is not None, f"{name}.{field} is defaulted and has no equal-length write location")
                    edits.append(dict(node=name, guid=fields["NodeGuid"], field=field, offset=pos,
                                      old=old, new=new, export_offset=node.offset, export_size=node.size))
        return edits


def save_level_positions(asset, graph_path, moves, expected_hash, evidence):
    data = asset.read_bytes()
    _require(hashlib.sha256(data).hexdigest() == expected_hash, "Staged map changed after native capture")
    package = LevelPackage(data)
    edits = package.coordinate_edits(graph_path, moves)
    output = bytearray(data)
    for edit in edits:
        struct.pack_into("<i", output, edit["offset"], edit["new"])
    restored = bytearray(output)
    for edit in edits:
        struct.pack_into("<i", restored, edit["offset"], edit["old"])
    _require(restored == data, "Changes outside the checked coordinate fields")
    masked = bytearray(data)
    for edit in edits:
        struct.pack_into("<i", masked, edit["offset"], 0)
    audit = {"before_sha256": expected_hash, "after_sha256": hashlib.sha256(output).hexdigest(),
             "map_bytes": len(data), "masked_sha256": hashlib.sha256(masked).hexdigest(), "fields": edits,
             "mask": "Zero four bytes at each recorded offset before hashing either file."}
    fd, path = tempfile.mkstemp(prefix=".level-layout-", dir=asset.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(output)
            stream.flush()
            os.fsync(stream.fileno())
        _require(Path(path).read_bytes() == output and asset.read_bytes() == data, "Staged map publication conflict")
        (Path(evidence) / "coordinate-fields.json").write_text(json.dumps(audit, indent=2), encoding="utf-8")
        os.replace(path, asset)
    finally:
        Path(path).unlink(missing_ok=True)
