"""Read a staged Blueprint graph through the stock editor's native T3D exporter.

The configured map must load the Blueprint. Every snapshot launches a fresh
editor process bound to the supplied .uproject. No desktop input, live editor
connection, project plugin, or in-editor Python is used.
"""

import hashlib
import re
import tempfile
from pathlib import Path
from uuid import UUID

from mcps.ue_pie_regression.oracle import package_path

from .layout import parse_graph
from .native_editor import execute, file_argument
from .verify import expected_positions, graph_index, read_text, verify


_FIELD = re.compile(r'\b(Name|Class|ExportPath)=("[^"]*"|[^\s]+)')
_REFERENCE = re.compile(r"""([^'"]+)'([^'"]+)'""")
_NODE_ENTRY = re.compile(r'Nodes\((\d+)\)="([^"]+)"')


def _header(line):
    attrs = dict((key, value.strip('"')) for key, value in _FIELD.findall(line))
    ref = _REFERENCE.fullmatch(attrs.get("ExportPath", ""))
    if not attrs.get("Name") or ref is None or attrs.get("Class", ref[1]) != ref[1]:
        raise ValueError(f"Invalid native object header: {line[:200]}")
    return attrs["Name"], attrs.get("Class"), ref[1], ref[2]


def native_graph_nodes(text, graph_path):
    """Join native declarations and property blocks, checking the Nodes array.

    A whole-object T3D export can contain each child twice. Reading only the
    Class declarations would report the correct number of nodes with zero pins.
    Keep nested declarations and instance properties for strict comparisons.
    """
    lines = text.lstrip("\ufeff").splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    if len(lines) < 3 or not lines[0].startswith("Begin Object ") or lines[-1].strip() != "End Object":
        raise ValueError("Expected a complete native EdGraph export")
    graph_name, kind, _, exported_path = _header(lines[0])
    if not kind or graph_name != graph_path.rpartition(":")[2].rsplit(".", 1)[-1] or exported_path != graph_path:
        raise ValueError(f"Expected graph {graph_path}, exported {exported_path}")

    declarations = {}
    bodies = {}
    references = {}
    depth = 0
    for index in range(1, len(lines) - 1):
        line = lines[index].strip()
        if line.startswith("Begin Object "):
            if depth == 0:
                start = index
            depth += 1
        elif line == "End Object":
            if depth == 0:
                raise ValueError("Unexpected End Object in native graph")
            depth -= 1
            if depth:
                continue
            name, declared_class, class_path, owner = _header(lines[start])
            if owner != f"{graph_path}.{name}":
                raise ValueError(f"Wrong node owner: {owner}")
            collection = declarations if declared_class else bodies
            if name in collection:
                raise ValueError(f"Duplicate native node block: {name}")
            indent = lines[start][:len(lines[start]) - len(lines[start].lstrip())]
            block = [record.removeprefix(indent) for record in lines[start:index + 1]]
            collection[name] = (class_path, block)
        elif depth == 0 and line.startswith("Nodes"):
            entry = _NODE_ENTRY.fullmatch(line)
            if not entry or not (ref := _REFERENCE.fullmatch(entry[2])) or int(entry[1]) in references:
                raise ValueError(f"Invalid Nodes array entry: {line}")
            references[int(entry[1])] = ref.groups()
    if depth or not references or sorted(references) != list(range(len(references))):
        raise ValueError("Incomplete native node array or object block")

    result = []
    seen = set()
    for index in range(len(references)):
        class_path, object_path = references[index]
        name = object_path.removeprefix(graph_path + ".")
        if name in seen or name not in declarations or name not in bodies:
            raise ValueError(f"Missing or duplicate native node: {name}")
        decl_type, declaration = declarations[name]
        body_type, body = bodies[name]
        if decl_type != class_path or body_type != class_path:
            raise ValueError(f"Inconsistent native node class: {name}")
        seen.add(name)
        result.extend(declaration[:-1])
        result.extend(body[1:])
    if seen != declarations.keys() or seen != bodies.keys():
        raise ValueError("EdGraph Nodes array and exported objects disagree")
    node_text = "\n".join(result) + "\n"
    nodes = parse_graph(node_text)
    if set(nodes) != seen:
        raise ValueError("Incomplete native graph conversion")
    graph_index(nodes)  # Every link must resolve and have a reciprocal endpoint.
    return node_text


def _digest(path):
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


class BlueprintEditorSession:
    """Operate on the workflow's independently staged /Game Blueprint asset."""

    _asset_suffix = ".uasset"

    @staticmethod
    def _graph_path(package, leaf, graph_name):
        return f"{package}.{leaf}:{graph_name}"

    def __init__(self, editor_exe, staged_project, asset_path, graph_name, *,
                 map_path, timeout=90, ui_config=None, evidence_dir=None, disable_plugins=()):
        self.editor = Path(editor_exe).resolve(strict=True)
        self.project = Path(staged_project).resolve(strict=True)
        if not self.editor.is_file() or not self.project.is_file() or self.project.suffix.lower() != ".uproject":
            raise ValueError("Expected a dedicated staged project and an Unreal Editor executable")
        self.map = package_path(map_path)
        package = package_path(asset_path)
        if (not package.startswith("/Game/") or not re.fullmatch(r"/[\w/-]+", package)
                or not isinstance(graph_name, str) or not re.fullmatch(r"\w+", graph_name)):
            raise ValueError("Expected a /Game Blueprint and a simple graph object name")
        leaf = package.rsplit("/", 1)[1]
        self.graph_path = self._graph_path(package, leaf, graph_name)
        content = (self.project.parent / "Content").resolve(strict=True)
        self.asset = (content / (package.removeprefix("/Game/") + self._asset_suffix)).resolve(strict=True)
        if not self.asset.is_relative_to(content) or not self.asset.is_file():
            raise ValueError("Target is outside the staged project Content directory")
        if ui_config:
            raise ValueError("The native export backend does not use desktop options")
        if type(timeout) not in (int, float) or not 0 < timeout < float("inf"):
            raise ValueError("Editor timeout must be positive and finite")
        self.timeout = timeout
        self.disable_plugins = disable_plugins
        base = Path(evidence_dir) if evidence_dir else self.project.parent / "Saved" / "TAAgent"
        base.mkdir(parents=True, exist_ok=True)
        self.evidence = Path(tempfile.mkdtemp(prefix="native-", dir=base)).resolve()
        self.pid = None
        self._count = 0
        self._current = None
        self._hash = None
        self._open = False

    def __enter__(self):
        self._open = True
        return self

    def __exit__(self, *exc):
        self._open = False

    def snapshot(self):
        if not self._open:
            raise RuntimeError("A native editor session requires an active context")
        digest = _digest(self.asset)
        self._count += 1
        destination = self.evidence / f"graph-{self._count}.t3d"
        log = self.evidence / f"graph-{self._count}.log"
        export = f"OBJ EXPORT TYPE=/Script/Engine.EdGraph NAME={self.graph_path} FILE={file_argument(destination)}"
        self.pid = execute(self.editor, self.project, self.map, [export],
                           log=log, user_dir=self.evidence / "User", timeout=self.timeout,
                           disable_plugins=self.disable_plugins)
        if not destination.is_file() or not destination.stat().st_size:
            raise RuntimeError(f"Could not export {self.graph_path} from {self.map}; see {log}")
        graph = native_graph_nodes(read_text(destination), self.graph_path)
        if _digest(self.asset) != digest:
            raise ValueError("The staged asset changed during its native export")
        self._hash = digest
        self._current = graph
        return graph

    def apply_moves(self, moves, grid=16):
        if self._current is None or not self._open:
            raise ValueError("Capture the staged graph before applying a layout")
        plan = moves if isinstance(moves, dict) else {"schema_version": 1, "moves": moves}
        before = self._current
        nodes = parse_graph(before)
        targets = expected_positions(nodes, plan=plan, expect=None)
        for move in plan["moves"]:
            if not move.get("guid") or move.get("name") not in nodes:
                raise ValueError("A native layout write requires the exact node name and GUID")
            guid = UUID(move["guid"])
            if not guid.int or guid.hex.upper() != nodes[move["name"]].guid:
                raise ValueError(f"Wrong GUID for native node {move['name']}")
        if _digest(self.asset) != self._hash:
            raise ValueError("The staged asset changed since the layout snapshot")
        if any((nodes[name].x, nodes[name].y) != target for name, target in targets.items()):
            self._write_positions(plan["moves"])
        self._current = None
        observed = self.snapshot()
        checked = verify(before, observed, plan=plan)
        if not checked["ok"]:
            # The workflow records this actual graph and reports its differences.
            # Keep save() unavailable to standalone callers for this state.
            self._current = None
        return observed

    def _write_positions(self, moves):
        from .asset_positions import update_positions
        update_positions(self.asset, self.graph_path, moves, editor=self.editor, project=self.project,
                         map_path=self.map, evidence_dir=self.evidence, timeout=self.timeout,
                         disable_plugins=self.disable_plugins)

    def save(self):
        # update_positions writes the private staged asset before its cold readback.
        if not self._open or self._current is None or _digest(self.asset) != self._hash:
            raise ValueError("The staged asset has no matching on-disk snapshot")
