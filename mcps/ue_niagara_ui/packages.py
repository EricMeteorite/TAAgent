"""Read saved uncooked UE package metadata. No UObject is loaded or written here.

Version boundaries are EUnrealEngineObjectUE4Version / EUnrealEngineObjectUE5Version
from ObjectVersion.h. Native authoring always uses the project's own Unreal Editor.
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
from io import BytesIO
from pathlib import Path
import struct

from .workspace import walk_directory


def require(value, message):
    if not value:
        raise ValueError(message)


class Reader:
    def __init__(self, stream):
        self.f = stream

    def take(self, n):
        require(0 <= n <= 128 << 20, "Invalid serialized length")
        data = self.f.read(n)
        require(len(data) == n, "Truncated package")
        return data

    def skip(self, n):
        require(n >= 0, "Invalid offset")
        self.f.seek(n, 1)

    def n(self):
        return struct.unpack("<i", self.take(4))[0]

    def count(self, limit):
        n = self.n()
        require(0 <= n <= limit, "Invalid table count")
        return n

    def string(self, keep=True):
        n = self.n()
        size = n if n >= 0 else -2 * n
        require(size <= 128 << 20, "Invalid string length")
        if not keep:
            self.skip(size)
            return ""
        data = self.take(size)
        return data[:-1].decode("latin1") if n >= 0 else data[:-2].decode("utf-16-le")


@dataclass
class Summary:
    v4: int
    v5: int
    names: tuple
    exports: tuple
    imports: tuple
    depends: int
    soft: tuple
    thumbnails: int
    registry: int


def summary(stream):
    r = Reader(BytesIO(stream.read(16384)))
    magic, legacy, _, v4 = struct.unpack("<4i", r.take(16))
    require(magic == -1641380927 and legacy in (-6, -7, -8, -9), "Unsupported UE package signature")
    v5 = r.n() if legacy <= -8 else 0
    require(459 <= v4 <= 522 and v5 <= 1018, f"Unsupported UE package version {v4}/{v5}")
    r.skip(4)
    if v5 >= 1016:
        r.skip(24)
    r.skip(20 * r.count(600))
    if v5 < 1016:
        r.skip(4)
    r.string(False)
    flags = r.n() & 0xffffffff
    require(not flags & (0x80000000 | 0x200), "Cooked or filtered packages require an editor copy")
    names = (r.count(8000000), r.n())
    if v5 >= 1008:
        r.skip(8)
    if v4 >= 516:
        r.string(False)
    r.skip(8)
    exports = (r.count(2000000), r.n())
    imports = (r.count(2000000), r.n())
    if v5 >= 1015:
        r.skip(16)
    if v5 >= 1014:
        r.skip(4)
    depends = r.n()
    soft = (r.count(2000000), r.n())
    if v4 >= 510:
        r.skip(4)
    thumbnails = r.n()
    if v5 >= 1018:
        r.skip(8)
    if v5 < 1016:
        r.skip(16)
    if v4 >= 518:
        r.skip(16)
    if 518 <= v4 < 520:
        r.skip(16)
    r.skip(8 * r.count(500))
    for _ in range(2):
        r.skip(10)
        r.string(False)
    r.skip(4)
    require(r.n() == 0, "Unsupported compressed package")
    r.skip(4)
    for _ in range(r.count(10000)):
        r.string(False)
    if legacy > -7:
        require(r.n() == 0, "Unsupported legacy texture allocation")
    return Summary(v4, v5, names, exports, imports, depends, soft, thumbnails, r.n())


def thumbnail(stream, h, name, folder):
    if folder is None or not h.thumbnails:
        return None
    stream.seek(h.thumbnails)
    r = Reader(stream)
    for _ in range(r.count(10000)):
        cls, obj, offset = r.string(), r.string(), r.n()
        if cls.split(".")[-1] != "NiagaraSystem" or obj != name or offset <= 0:
            continue
        stream.seek(offset)
        w, height, n = r.n(), r.n(), r.n()
        if not (0 < w <= 4096 and 0 < abs(height) <= 4096 and 0 < n < 8_000_000):
            return None
        raw = r.take(n)
        ext = ".png" if raw.startswith(b"\x89PNG") else ".jpg" if raw.startswith(b"\xff\xd8\xff") else None
        if ext:
            file = folder / (hashlib.sha256(raw).hexdigest() + ext)
            file.write_bytes(raw)
            return str(file)
    return None


TAGS = {"ActiveEmitters", "ActiveRenderers", "ActiveStatelessEmitters", "HasGPUEmitter",
        "SpriteRenderer", "RibbonRenderer", "MeshRenderer", "LightRenderer", "ComponentRenderer"}


def metadata(stream, h):
    if not h.registry:
        return []
    stream.seek(h.registry)
    r = Reader(stream)
    if h.v4 >= 521:
        r.skip(8)
    rows = []
    for _ in range(r.count(20000)):
        name, cls = r.string(), r.string().rsplit(".", 1)[-1]
        tags = {}
        for _ in range(r.count(50000)):
            k = r.string()
            keep = (cls == "NiagaraSystem" and k in TAGS) or (cls == "MaterialInstanceConstant" and k == "Parent")
            value = r.string(keep)
            if keep:
                tags[k] = value
        rows.append((name, cls, tags))
    return rows


def at(data, offset):
    return struct.unpack_from("<i", data, offset)[0]


class Tables:
    def __init__(self, stream, h):
        self.f, self.h = stream, h
        r = Reader(stream)
        stream.seek(h.names[1])
        self.names = []
        for _ in range(h.names[0]):
            self.names.append(r.string())
            if h.v4 >= 504:
                r.skip(4)
        stride = 28 + 8 * (h.v4 >= 520) + 4 * (h.v5 >= 1003)
        stream.seek(h.imports[1])
        data = r.take(h.imports[0] * stride)
        self.imports = [(self.name(data, p+8), at(data, p+16), self.name(data, p+20))
                        for p in range(0, len(data), stride)]

    def name(self, data, offset):
        idx, n = struct.unpack_from("<ii", data, offset)
        require(0 <= idx < len(self.names) and n >= 0, "Invalid FName")
        return self.names[idx] if n == 0 else f"{self.names[idx]}_{n-1}"

    def dependencies(self):
        result = {name for cls, outer, name in self.imports if cls == "Package" and name.startswith("/")}
        n, offset = self.h.soft
        self.f.seek(offset)
        r = Reader(self.f)
        if self.h.v4 >= 514:
            data = r.take(8*n)
            result.update(self.name(data, i*8) for i in range(n))
        else:
            result.update(r.string().split(".")[0] for _ in range(n))
        return result

    def object_package(self, idx):
        if idx == 0:
            return None
        require(idx < 0, "Expected imported asset")
        for _ in range(40):
            _, outer, name = self.imports[-idx-1]
            if outer == 0:
                require(name.startswith("/"), "Unresolved package reference")
                return name
            require(outer < 0, "Invalid import chain")
            idx = outer
        raise ValueError("Cyclic imports")

    def exports(self):
        count, offset = self.h.exports
        if not count:
            return
        stride, remainder = divmod(self.h.depends - offset, count)
        require(not remainder and 60 <= stride <= 160, "Unsupported export table")
        self.f.seek(offset)
        raw = Reader(self.f).take(stride*count)
        for p in range(0, len(raw), stride):
            cls = at(raw, p)
            if cls >= 0:
                continue
            off = p + (12 if self.h.v4 >= 508 else 8)
            size, start = struct.unpack_from("<qq" if self.h.v4 >= 511 else "<ii", raw, off+16)
            begin, end = struct.unpack_from("<qq", raw, p+stride-16) if self.h.v5 >= 1010 else (0, size)
            require(0 <= begin <= end <= size, "Invalid export size")
            yield self.imports[-cls-1][2], self.name(raw, off+4), at(raw, off), start+begin, end-begin

    def properties(self, data):
        pos = 0
        if self.h.v5 >= 1011:
            require(data[:1] == b"\0", "Unsupported class serialization extensions")
            pos = 1
        while pos < len(data):
            key = self.name(data, pos)
            pos += 8
            if key == "None":
                return
            kind = self.name(data, pos)
            if self.h.v5 >= 1012:
                children = 1
                while children:
                    extra = at(data, pos+8)
                    require(0 <= extra < 40, "Invalid type tree")
                    children += extra - 1
                    pos += 12
                size, flags = at(data, pos), data[pos+4]
                require(not flags & ~0x3b, "Unsupported extended property")
                pos += 5 + (4 if flags & 1 else 0) + (16 if flags & 2 else 0)
            else:
                size = at(data, pos+8)
                pos += 16
                pos += {"StructProperty": 24, "BoolProperty": 1, "ByteProperty": 8, "EnumProperty": 8,
                        "ArrayProperty": 8, "SetProperty": 8, "OptionalProperty": 8, "MapProperty": 16}.get(kind, 0)
                guid = data[pos]
                require(guid <= 1, "Invalid property GUID")
                pos += 1 + 16*guid
                if self.h.v5 >= 1011:
                    require(data[pos] == 0, "Unsupported property extensions")
                    pos += 1
            require(0 <= size <= len(data)-pos, "Invalid property payload")
            yield key, kind, data[pos:pos+size]
            pos += size
        raise ValueError("Missing property terminator")

    def widgets(self):
        if "NiagaraSystemWidget" not in self.names:
            return []
        rows = []
        for cls, name, _, start, length in self.exports():
            if cls != "NiagaraSystemWidget":
                continue
            self.f.seek(start)
            props = {k: (kind, v) for k, kind, v in self.properties(Reader(self.f).take(length))
                     if k in {"NiagaraSystemReference", "MaterialRemapList"}}
            ref = props.get("NiagaraSystemReference")
            if not ref or ref[0] != "ObjectProperty":
                continue
            system = self.object_package(at(ref[1], 0))
            pairs = []
            if "MaterialRemapList" in props:
                kind, data = props["MaterialRemapList"]
                require(kind == "MapProperty" and at(data, 0) == 0 and len(data) == 8 + 8*at(data, 4),
                        "Unsupported material remap encoding")
                for p in range(8, len(data), 8):
                    a, b = self.object_package(at(data, p)), self.object_package(at(data, p+4))
                    if a and b:
                        pairs.append([a, b])
            rows.append({"control": name, "system": system, "pairs": pairs})
        return rows


def files(mounts, directory_errors):
    for name, root in mounts.items():
        for here, dirs, entries in walk_directory(root, directory_errors, optional=True):
            dirs[:] = [d for d in dirs if d not in {".svn", ".git"}]
            for filename in entries:
                if filename.lower().endswith((".uasset", ".umap")):
                    file = Path(here) / filename
                    yield "/" + name + "/" + file.relative_to(root).with_suffix("").as_posix(), file


def scan_file(item, thumbnail_dir=None):
    pkg, file = item
    try:
        with file.open("rb", buffering=32768) as f:
            h = summary(f)
            rows = metadata(f, h)
            if not rows and file.suffix.lower() == ".uasset":
                tables = Tables(f, h)
                rows = [(name, cls, {}) for cls, name, owner, _, _ in tables.exports() if owner == 0]
            leaf = pkg.rsplit("/", 1)[-1]
            for name, cls, tags in rows:
                if name != leaf:
                    continue
                if cls == "NiagaraSystem":
                    try:
                        preview = thumbnail(f, h, name, thumbnail_dir)
                    except (ValueError, OSError, struct.error):
                        preview = None
                    return pkg, ("system", (tags, preview))
                if cls == "MaterialInstanceConstant" and tags.get("Parent"):
                    ref = tags["Parent"].split("'")
                    parent = (ref[-2] if len(ref) > 1 else ref[0]).split(".")[0]
                    return pkg, ("material", parent)
                if cls.endswith("WidgetBlueprint"):
                    tables = Tables(f, h)
                    return pkg, ("widget", (tables.dependencies(), tables.widgets()))
    except (ValueError, IndexError, OSError, struct.error, UnicodeError) as exc:
        return pkg, ("error", str(exc))
    return pkg, None


def catalog(mounts, thumbnail_dir=None, *, directory_errors=None):
    systems, widgets, materials, errors = {}, {}, {}, {}
    directory_errors = dict(directory_errors or {})
    count = 0
    if thumbnail_dir is not None:
        thumbnail_dir.mkdir()
    with ThreadPoolExecutor(max_workers=8) as pool:
        for package, row in pool.map(lambda item: scan_file(item, thumbnail_dir), files(mounts, directory_errors)):
            count += 1
            if row:
                {"system": systems, "widget": widgets, "material": materials, "error": errors}[row[0]][package] = row[1]
    owners = {pkg: set() for pkg in systems}
    uses = {pkg: set() for pkg in systems}
    bindings = set()
    for widget, (deps, controls) in widgets.items():
        for pkg in deps.intersection(systems):
            owners[pkg].add(widget)
        for control in controls:
            if control["system"] in owners:
                owners[control["system"]].add(widget)
                uses[control["system"]].add((widget, control["control"]))
            for source, ui in control["pairs"]:
                bindings.add((widget, control["control"], control["system"], source, ui))
    return {"systems": [{"package": p, "widgets": sorted(owners[p]), "tags": systems[p][0], "thumbnail": systems[p][1],
                         "controls": [{"widget": w, "control": c} for w, c in sorted(uses[p])]}
                        for p in sorted(systems)],
            "bindings": [dict(zip(("widget", "control", "system", "source", "ui"), row)) for row in sorted(bindings)],
            "material_parents": materials, "files_scanned": count, "errors": errors,
            "directory_errors": directory_errors, "mounts": sorted(mounts)}


def dependencies(file):
    with file.open("rb") as f:
        return Tables(f, summary(f)).dependencies()


def imported_materials(file):
    with file.open("rb") as f:
        tables = Tables(f, summary(f))
        return {tables.object_package(-i) for i, (cls, outer, _) in enumerate(tables.imports, 1)
                if outer < 0 and cls in {"MaterialInstanceConstant", "Material"}}
