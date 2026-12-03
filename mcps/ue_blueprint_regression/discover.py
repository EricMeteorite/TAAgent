"""Locate layout candidates in a saved Blueprint without starting PIE or editing its assets."""

import base64
import hashlib
import json
import re
import struct
import tempfile
from pathlib import Path

from mcps.ue_pie_regression.oracle import package_path

from .copy_project import stage_project
from .evidence import blueprint_file, file_digest, write_json
from .layout import parse_graph
from .level_graph import LevelGraphEditorSession
from .native_editor import execute, file_argument
from .text_positions import tagged_properties
from .ui import BlueprintEditorSession
from .verify import graph_index, read_text


def _object_list(text, asset_ref):
    """Read UE's per-object CSV lines and verify the native total including graph subclasses."""
    start = f"Obj List: CLASS=/Script/Engine.EdGraph INSIDE={asset_ref} -CSV -SKIPMEMORYSIZE"
    sections = text.split(start)
    if len(sections) != 2:
        raise ValueError("Missing or ambiguous native EdGraph inventory")
    paths = {}
    for line in sections[1].splitlines():
        line = re.sub(r"^\[\d{4}\.\d{2}\.\d{2}-[\d.:]+\]\[\s*\d+\]", "", line)
        # The stock log device may prefix the message with a timestamp, category or verbosity.
        record = re.search(r"(?:^|:\s*),([^,\s]+) ([^,]+),-?\d+\.\d+,", line)
        if record:
            kind, path = record.groups()
            if not path.startswith(asset_ref + ":") or path in paths:
                raise ValueError(f"Unexpected or duplicate object in native EdGraph inventory: {path}")
            paths[path] = kind
        end = re.search(r"(?:^|:\s*)(\d+) Objects\s*$", line)
        if end:
            if int(end[1]) != len(paths):
                raise ValueError("Native EdGraph inventory count differs from its object rows")
            return paths
    raise ValueError("Incomplete native EdGraph inventory")


def _graph_references(body, arrays, *, package_version, full_scope):
    """Read graph export references in structured properties or UE's BaseClassAutoGen archive."""
    references = []
    other_owners = {"ImplementedInterfaces", "Extensions"} if full_scope else set()
    if "Properties" in body:
        props = body["Properties"]["__Value"]
        for name in other_owners.intersection(props):
            if props[name]["__Value"]:
                raise ValueError(f"Cannot certify all graphs provided by {name}")
        for name in arrays.intersection(props):
            field = props[name]
            if field["__Type"] != "ArrayProperty(ObjectProperty)" or not isinstance(field["__Value"], list):
                raise ValueError(f"Unsupported graph reference array {name}")
            references.extend(field["__Value"])
    elif "BaseClassAutoGen" in body:
        if package_version != 1018:
            raise ValueError("Unsupported native graph-reference package version")
        archive = body["BaseClassAutoGen"]
        data, names, objects = archive["Data"], archive["Names"], archive.get("Objects", [])
        binary = base64.b64decode("".join(data["Base64"]), validate=True)
        if hashlib.sha1(binary).hexdigest() != data["Digest"].lower():
            raise ValueError("Native Blueprint property archive has a mismatched digest")
        seen = set()
        for name, tree, flags, _, start, size in tagged_properties(binary, names):
            if name not in arrays and name not in other_owners:
                continue
            if size < 4 or name in seen:
                raise ValueError(f"Invalid native graph property {name}")
            seen.add(name)
            count, = struct.unpack_from("<i", binary, start)
            if name in other_owners:
                if count:
                    raise ValueError(f"Cannot certify all graphs provided by {name}")
                continue
            if (tree != [("ArrayProperty", 1), ("ObjectProperty", 0)] or flags
                    or count < 0 or size != 4 + count * 4):
                raise ValueError(f"Unsupported native graph reference array {name}")
            for index, in struct.iter_unpack("<i", binary[start + 4:start + size]):
                if not 0 <= index < len(objects):
                    raise ValueError(f"Out-of-range graph object index in {name}")
                references.append(objects[index])
    else:
        raise ValueError("No readable property archive for persisted Blueprint graph references")
    if any(not isinstance(ref, str) or not re.fullmatch(r"[1-9]\d*", ref) for ref in references):
        raise ValueError("Expected graph references within the saved Blueprint package")
    return {int(ref) for ref in references}


def _inventory(config, staged, work, package, asset_ref, *, scope=None):
    """Cross-check an IsA(UEdGraph) inventory with UE's saved text-package export table."""
    archive = work / "inventory.utxt"
    log = work / "inventory.log"
    commands = [
        f"OBJ SAVEPACKAGE PACKAGE={package} FILE={file_argument(archive)} SILENT=True",
        f"OBJ LIST CLASS=/Script/Engine.EdGraph INSIDE={asset_ref} -CSV -SKIPMEMORYSIZE",
    ]
    execute(config["editor_exe"], staged, config["map"], commands, log=log, user_dir=work / "User",
            timeout=config.get("ui_timeout_seconds", 90), disable_plugins=config.get("disable_plugins", ()))
    found = _object_list(read_text(log), asset_ref)
    data = json.loads(read_text(archive))
    summary, exports, imports, bodies = data["Summary"], data["ExportTable"], data["ImportTable"], data["Exports"]
    if summary["PackageName"] != package or summary["ExportCount"] != len(exports):
        raise ValueError("Unexpected saved package or incomplete export table")
    leaf = package.rsplit("/", 1)[1]
    roots = [index for index, entry in enumerate(exports, 1)
             if entry["ObjectName"] == leaf and entry["OuterIndex"] == 0]
    if len(roots) != 1:
        raise ValueError("Cannot resolve a unique asset root in the saved package")
    version = summary.get("FileVersionUE5")
    referenced = set()
    if scope is None:
        graph_arrays = {"UbergraphPages", "FunctionGraphs", "MacroGraphs", "DelegateSignatureGraphs"}
        referenced = _graph_references(bodies[leaf], graph_arrays, package_version=version, full_scope=True)
    known = {}
    found_indices = set()
    for index, entry in enumerate(exports, 1):
        parent = entry["OuterIndex"]
        names = [entry["ObjectName"]]
        visited = {index}
        while parent > 0 and parent != roots[0]:
            if parent in visited or parent > len(exports):
                raise ValueError("Invalid export outer chain")
            visited.add(parent)
            entry_parent = exports[parent - 1]
            names.append(entry_parent["ObjectName"])
            parent = entry_parent["OuterIndex"]
        if parent != roots[0]:
            continue
        local = ".".join(reversed(names))
        if scope is not None and local != scope:
            continue
        path = f"{asset_ref}:{local}"
        class_id = entry["ClassIndex"]
        kind = imports[-class_id - 1]["ObjectName"] if class_id < 0 else None
        if path not in found and kind != "EdGraph":
            continue
        if path not in found or found[path] != kind or path in known:
            raise ValueError(f"Native EdGraph inventory disagrees with saved package: {path}")
        body = bodies[f"{leaf}:{local}"]
        found_indices.add(index)
        referenced.update(_graph_references(body, {"SubGraphs"}, package_version=version, full_scope=False))
        members = None
        props = body.get("Properties", {}).get("__Value")
        if kind == "EdGraph" and isinstance(props, dict):
            nodes = props.get("Nodes", {"__Type": "ArrayProperty(ObjectProperty)", "__Value": []})
            if nodes["__Type"] == "ArrayProperty(ObjectProperty)" and isinstance(nodes["__Value"], list):
                members = []
                for reference in nodes["__Value"]:
                    if not isinstance(reference, str) or not re.fullmatch(r"[1-9]\d*", reference):
                        raise ValueError(f"Invalid EdGraph.Nodes reference in {path}")
                    child = exports[int(reference) - 1]
                    if child["OuterIndex"] != index or child["ObjectName"] in members:
                        raise ValueError(f"Invalid or repeated node export in {path}")
                    members.append(child["ObjectName"])
        known[path] = {"name": local, "path": path, "class": kind, "export_index": index,
                       "node_count": len(members) if members is not None else None, "node_names": members}
    inspected = set(found) if scope is None else {path for path in found if path == f"{asset_ref}:{scope}"}
    if set(known) != inspected or (scope is None and referenced - found_indices):
        raise ValueError("Persisted graph reference or native EdGraph is absent from the verified inventory")
    return list(known.values())


def _receipt():
    return {"status": "unverified", "resolution": "unverified", "graph": None,
            "selection": [], "candidates": [], "graphs": [], "reasons": []}


def _discover_level(config, staged, work):
    """Inspect one named graph in the persistent LevelScriptBlueprint on a private map copy."""
    from .level_intent import parse_level_request
    from .level_selection import match_level_selection

    result = _receipt()
    work.mkdir(parents=True, exist_ok=False)
    result["result_path"] = str(work / "selection.json")
    try:
        package = package_path(config["map"])
        graph_name = config.get("graph", "EventGraph")
        asset = blueprint_file(staged.parent, package, level=True)
        result.update(level_blueprint=True, map=package, scope_graph=graph_name,
                      selection_request=config["selection_request"], asset_sha256=file_digest(asset))
        selectors = parse_level_request(config["selection_request"])
        result["selectors"] = selectors
        with LevelGraphEditorSession(config["editor_exe"], staged, package, graph_name,
                                     evidence_dir=work / "native", timeout=config.get("ui_timeout_seconds", 90),
                                     disable_plugins=config.get("disable_plugins", ())) as session:
            text = session.snapshot()
            graph_path = session.graph_path
        snapshot = work / "graph.txt"
        snapshot.write_bytes(text.encode("utf-8"))
        nodes = parse_graph(text)
        pins, edges = graph_index(nodes)
        graph = {"name": graph_name, "path": graph_path, "node_count": len(nodes), "pin_count": len(pins),
                 "connection_count": len(edges), "snapshot_path": str(snapshot), "snapshot_sha256": file_digest(snapshot)}
        result["graphs"].append(graph)
        match = match_level_selection(text, graph_path=graph_path, **selectors)
        if file_digest(asset) != result["asset_sha256"]:
            raise ValueError("The staged map changed during graph discovery")
        resolution = match["status"]
        graph["status"] = resolution
        result.update(resolution=resolution, candidates=match["candidates"], reasons=match["reasons"])
        if "scope" in match:
            result["scope"] = match["scope"]
        if resolution == "matched":
            result.update(status="pass", graph=graph_name, selection=match["selection"])
    except Exception as exc:
        result.update(status="unverified", resolution="unverified", selection=[], graph=None, reasons=[str(exc)])
    write_json(Path(result["result_path"]), result)
    return result


def discover_staged(config, staged, work):
    """Run once on the workflow's private project copy. Its digest binds discovery to execution."""
    from .selection import match_selection
    from .selection_intent import parse_selection_request

    result = _receipt()
    work.mkdir(parents=True, exist_ok=False)
    result["result_path"] = str(work / "selection.json")
    try:
        package = package_path(config["blueprint"])
        if not re.fullmatch(r"/Game/[\w/-]+", package):
            raise ValueError("Native discovery requires a Blueprint package below /Game")
        asset_ref = package + "." + package.rsplit("/", 1)[1]
        asset_file = blueprint_file(staged.parent, package)
        result.update(blueprint=asset_ref, selection_request=config["selection_request"],
                      asset_sha256=file_digest(asset_file))
        selectors = dict(parse_selection_request(config["selection_request"], blueprint=package))
        intent_graph = selectors.pop("graph", None)
        config_graph = config.get("graph")
        if intent_graph and config_graph and intent_graph != config_graph:
            raise ValueError("The requested graph conflicts with the configured graph")
        scope = config_graph if config_graph is not None else intent_graph
        if scope is not None and (not isinstance(scope, str) or not re.fullmatch(r"\w+", scope)):
            raise ValueError("Expected a simple graph object name")
        result.update(selectors=selectors, scope_graph=scope)
        entries = _inventory(config, staged, work, package, asset_ref, scope=scope)
        result["inventory_path"] = str(work / "inventory.utxt")
        result["inventory_log"] = str(work / "inventory.log")
        if scope is not None:
            entries = [entry for entry in entries if entry["name"] == scope]
        for number, entry in enumerate(entries):
            graph = dict(entry, status="unverified", reasons=[])
            result["graphs"].append(graph)
            if not re.fullmatch(r"\w+", entry["name"]):
                graph.update(status="unsupported", reasons=["Nested graph paths are unsupported by the native layout editor"])
                continue
            if entry["node_count"] == 0:
                graph.update(status="not_found", reasons=["The saved EdGraph contains zero nodes"])
                continue
            try:
                with BlueprintEditorSession(config["editor_exe"], staged, asset_ref, entry["name"],
                                            map_path=config["map"], evidence_dir=work / f"graph-{number}",
                                            timeout=config.get("ui_timeout_seconds", 90), ui_config=config.get("ui"),
                                            disable_plugins=config.get("disable_plugins", ())) as session:
                    text = session.snapshot()
                snapshot = work / f"graph-{number}.txt"
                snapshot.write_bytes(text.encode("utf-8"))
                graph.update(snapshot_path=str(snapshot), snapshot_sha256=file_digest(snapshot))
                if entry.get("node_names") is not None and set(parse_graph(text)) != set(entry["node_names"]):
                    raise ValueError("Native graph snapshot and saved node array disagree")
                match = match_selection(text, **selectors)
                graph.update(status=match["status"], reasons=match["reasons"])
                result["candidates"].extend(dict(candidate, graph=entry["name"], graph_path=entry["path"])
                                            for candidate in match["candidates"])
            except Exception as exc:
                graph["reasons"].append(str(exc))
        if file_digest(asset_file) != result["asset_sha256"]:
            raise ValueError("The staged Blueprint changed while the locator was reading its graphs")
        candidates = result["candidates"]
        incomplete = [g for g in result["graphs"] if g["status"] in ("unverified", "unsupported")]
        if len(candidates) > 1:
            result.update(resolution="ambiguous", reasons=[f"{len(candidates)} candidates match in the requested scope"])
        elif incomplete:
            resolution = "unverified" if any(g["status"] == "unverified" for g in incomplete) else "unsupported"
            result.update(resolution=resolution, reasons=[f"{g['name']}: {r}" for g in incomplete for r in g["reasons"]])
        elif not candidates:
            result.update(resolution="not_found", reasons=["No matching call was found in the requested graph scope"])
        elif candidates[0]["supported"] and len(candidates[0]["selection"]) == 3:
            result.update(status="pass", resolution="matched", graph=candidates[0]["graph"],
                          selection=candidates[0]["selection"])
        else:
            result.update(resolution="unsupported", reasons=[candidates[0]["reason"] or "Unsupported matched call"])
    except Exception as exc:
        result["reasons"] = [str(exc)]
    write_json(Path(result["result_path"]), result)
    return result


def locate_blueprint_selection(config, output_dir):
    """Stage a fresh independent project, perform native discovery and verify source file digests."""
    result = _receipt()
    work = None
    original = {}
    try:
        if not isinstance(config.get("selection_request"), str) or not config["selection_request"].strip():
            raise ValueError("Supply a nonempty selection_request in the configuration or tool call")
        source = Path(config["project"]).resolve(strict=True)
        out = Path(output_dir).resolve()
        if out.is_relative_to(source.parent):
            raise ValueError("Evidence must be saved outside the source project")
        out.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix="locate-", dir=out))
        level = config.get("level_blueprint", False)
        if type(level) is not bool or level == ("blueprint" in config):
            raise ValueError("Provide a blueprint asset or select the persistent level with level_blueprint=true")
        package = config["map"] if level else config["blueprint"]
        target = blueprint_file(source.parent, package, level=level)
        original = {source: file_digest(source), target: file_digest(target)}
        staged = stage_project(source, work / "project")
        staged_target = blueprint_file(staged.parent, package, level=level)
        if (source.samefile(staged) or target.samefile(staged_target)
                or file_digest(staged) != original[source] or file_digest(staged_target) != original[target]):
            raise ValueError("Blueprint discovery requires an independent, identical source asset copy")
        discover = _discover_level if level else discover_staged
        result = discover(config, staged, work / "discovery")
        result["discovery_path"] = result["result_path"]
        result["staged_project"] = str(staged)
    except Exception as exc:
        result["reasons"].append(str(exc))
    result["source_files"] = []
    for path, expected in original.items():
        try:
            current = file_digest(path)
            result["source_files"].append({"path": str(path), "before_sha256": expected, "after_sha256": current})
            if current != expected:
                raise ValueError(f"Source file changed during discovery: {path}")
        except (OSError, ValueError) as exc:
            result.update(status="unverified", resolution="unverified", selection=[], candidates=[], graph=None)
            result["reasons"].append(str(exc))
    if work is not None:
        result.update(result_path=str(work / "result.json"), run_dir=str(work))
        write_json(Path(result["result_path"]), result)
    else:
        result.update(result_path=None, run_dir=None)
    return result
