"""Stage a UE project, verify a local Blueprint layout and compare two PIE runs."""

import math
import tempfile
from pathlib import Path

from mcps.ue_pie_regression.oracle import package_path, validate_config
from mcps.ue_pie_regression.runner import run_regression
from mcps.ue_pie_regression.interaction import compare_input_pairs, run_input_pair, validate_interaction

from .copy_project import stage_project
from .discover import discover_staged
from .evidence import blueprint_file as _blueprint_file, file_digest as _digest, write_json as _json
from .layout import parse_graph, plan_layout
from .verify import graph_index, verify


def _combined(statuses):
    states = set(statuses)
    if "fail" in states:
        return "fail"
    return "pass" if states == {"pass"} else "unverified"


def _close_vectors(left, right, tolerance):
    return all(abs(a - b) <= tolerance for a, b in zip(left, right))


def _vector(value):
    return isinstance(value, (list, tuple)) and len(value) == 3 and all(
        type(n) in (int, float) and math.isfinite(n) for n in value
    )


def _compare_behavior(baseline, candidate, config):
    """Compare observed baseline and candidate, independently of their configured oracle."""
    tolerance = config.get("tolerance", 1e-4)
    rows = []
    for expected in config["cases"]:
        key = expected["id"]
        row = {"id": key, "actor": expected["actor"], "component": expected["component"],
               "status": "unverified", "reasons": []}
        for field in ("expected_world_scale", "material_slot", "expected_material", "expected_material_parent"):
            if field in expected:
                row[field] = expected[field]
        material_identities = []
        rows.append(row)
        for phase, result in (("before", baseline), ("after", candidate)):
            if result.get("status") not in ("pass", "fail"):
                row["reasons"].append(f"{phase} PIE session was not verified")
            matches = [case for case in result.get("cases", []) if case.get("id") == key
                       and case.get("actor") == expected["actor"] and case.get("component") == expected["component"]]
            if len(matches) != 1:
                row["reasons"].append(f"Missing or ambiguous {phase} observation")
                continue
            item = matches[0]
            row[phase + "_oracle_status"] = item.get("status", "unverified")
            if item.get("status") not in ("pass", "fail"):
                row["reasons"].append(f"{phase} observation or input precondition was not verified")
            if "expected_world_scale" in expected:
                measured = item.get("observed_world_scale")
                row[phase] = measured
                if not _vector(measured):
                    row["reasons"].append(f"Missing {phase} component world scale")
            if "material_slot" in expected:
                material = item.get("observed_material")
                kind = item.get("observed_material_class")
                parent = item.get("observed_material_parent")
                row[phase + "_material"] = material
                row[phase + "_material_class"] = kind
                row[phase + "_material_parent"] = parent
                if (item.get("material_slot") != expected["material_slot"] or not material or not kind or
                        item.get("material_status") not in ("pass", "fail")):
                    row["reasons"].append(f"Missing verified {phase} material slot identity")
                if "expected_material_parent" in expected and kind == "MaterialInstanceDynamic":
                    if not parent:
                        row["reasons"].append(f"Missing verified {phase} MID parent")
                    material_identities.append((kind, parent))
                else:
                    material_identities.append((kind, material))
            if "expected_actor_scale" in expected:
                observed = item.get("observed_actor_scale")
                row[phase + "_input"] = observed
                if not _vector(observed) or not _close_vectors(observed, expected["expected_actor_scale"], tolerance):
                    row["reasons"].append(f"{phase} input scale differs from the requested test conditions")
        if row["reasons"]:
            continue
        if "expected_actor_scale" in expected and not _close_vectors(row["before_input"], row["after_input"], tolerance):
            row["reasons"].append("The input changed between PIE runs")
            continue
        if "expected_world_scale" in expected and not _close_vectors(row["before"], row["after"], tolerance):
            row["reasons"].append("The component world scale changed between PIE runs")
        if "material_slot" in expected and material_identities[0] != material_identities[1]:
            row["reasons"].append(f"The material in slot {expected['material_slot']} changed between PIE runs")
        row["status"] = "fail" if row["reasons"] else "pass"
    return {"status": _combined(row["status"] for row in rows), "cases": rows,
            "reasons": [f"{row['id']}: {reason}" for row in rows for reason in row["reasons"]]}


class _CheckFailed(Exception):
    """A concrete difference was observed."""


def _editor_session(editor, project, asset, graph_name, **options):
    # Reports, configuration and unit tests can be read without loading a
    # platform-specific editor backend.
    if options.pop("level", False):
        from .level_graph import LevelGraphEditorSession
        return LevelGraphEditorSession(editor, project, options.pop("map_path"), graph_name, **options)
    from .ui import BlueprintEditorSession

    return BlueprintEditorSession(editor, project, asset, graph_name, **options)


def run_blueprint_regression(config, output_dir):
    """Operate only on a fresh, local project copy; retain independently inspectable evidence."""
    try:
        source = Path(config["project"]).expanduser().resolve()
        output = Path(output_dir).expanduser().resolve()
        if output.is_relative_to(source.parent):
            raise ValueError("Choose an evidence directory outside the source project")
        output.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix="blueprint-", dir=output))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {"status": "unverified", "reasons": [str(exc)], "result_path": None}

    stages = {}
    report = {"status": "unverified", "reasons": [], "run_dir": str(work),
              "result_path": str(work / "result.json"), "source_project": str(source),
              "artifacts": {}, "stages": stages}

    def snapshot(label, text):
        path = work / f"{label}.txt"
        path.write_bytes(text.encode("utf-8"))
        report["artifacts"][label] = str(path)
        return text

    def artifact(label, data):
        path = work / f"{label}.json"
        _json(path, data)
        report["artifacts"][label] = str(path)

    def graph_check(stage, before_text, after_text, plan=None):
        check = verify(before_text, after_text, plan=plan)
        stages[stage] = {"status": "pass" if check["ok"] else "fail", "comparison": check}
        artifact(stage, check)
        if not check["ok"]:
            raise _CheckFailed(f"{stage}: whole-graph comparison found an unexpected change")

    original_hashes = {}
    stage = "configuration"
    try:
        paired = "interaction" in config
        (validate_interaction if paired else validate_config)(config)
        play = run_input_pair if paired else run_regression
        editor = Path(config["editor_exe"]).expanduser().resolve(strict=True)
        if not editor.is_file() or not source.is_file() or source.suffix.lower() != ".uproject":
            raise ValueError("Expected an existing editor executable and a saved .uproject")
        level = config.get("level_blueprint", False)
        if type(level) is not bool or level == ("blueprint" in config):
            raise ValueError("Specify a blueprint asset or select the map with level_blueprint=true")
        package = package_path(config["map"] if level else config["blueprint"])
        asset_reference = package + "." + package.rsplit("/", 1)[-1]
        graph_name = config.get("graph")
        selection = config.get("selection")
        automatic = "selection_request" in config
        if automatic and level:
            raise ValueError("Level graph layout needs a selection of three saved node names or GUIDs")
        if automatic == ("selection" in config):
            raise ValueError("Specify exactly one of selection or selection_request")
        if (not automatic or graph_name is not None) and (not isinstance(graph_name, str) or not graph_name.strip()):
            raise ValueError("graph must be a nonempty graph name")
        if not automatic and (not isinstance(selection, list) or len(selection) != 3 or any(
            not isinstance(n, str) or not n.strip() for n in selection
        ) or len(set(selection)) != 3):
            raise ValueError("selection must contain three distinct node names or GUIDs")
        layout = config.get("layout", {})
        if not isinstance(layout, dict) or set(layout) - {"shape", "grid", "sizes", "row_gap", "column_gap", "clearance"}:
            raise ValueError("Invalid layout options")
        ui_config = config.get("ui", {})
        timeout = config.get("ui_timeout_seconds", 90)
        if not isinstance(ui_config, dict) or type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Expected a ui settings object and a positive ui_timeout_seconds")
        target = _blueprint_file(source.parent, package, level=level)
        original_hashes = {source: _digest(source), target: _digest(target)}
        report.update(blueprint=asset_reference, graph=graph_name, selection=selection or [])
        if level:
            report.update(level_blueprint=True, map=package)
        stages[stage] = {"status": "pass"}
        stage = "stage_project"
        staged = Path(stage_project(source, work / "project")).resolve(strict=True)
        if not staged.is_relative_to(work / "project"):
            raise ValueError("Project staging returned a path outside the allocated copy")
        staged_target = _blueprint_file(staged.parent, package, level=level)
        if staged_target.samefile(target) or staged.samefile(source):
            raise ValueError("The copy must not share the source Blueprint or descriptor file")
        staged_hash = _digest(staged_target)
        if staged_hash != original_hashes[target] or _digest(staged) != original_hashes[source]:
            raise ValueError("Staged project descriptor or target differs from the source")
        stages[stage] = {"status": "pass", "project": str(staged), "asset": str(staged_target),
                         "source_blueprint_sha256": original_hashes[target], "staged_blueprint_sha256": staged_hash}
        report["staged_project"] = str(staged)
        pie_config = dict(config, editor_exe=str(editor), project=str(staged))
        session_options = {"timeout": timeout, "ui_config": ui_config, "map_path": package_path(config["map"]),
                           "disable_plugins": config.get("disable_plugins", ())}
        if level:
            session_options["level"] = True
            stage = "inspect_level_graph"
            with _editor_session(editor, staged, asset_reference, graph_name, evidence_dir=work/"editor-inspect",
                                 **session_options) as ui:
                inspected = snapshot("inspected", ui.snapshot())
                graph_check(stage, inspected, inspected)
                stages[stage]["graph_path"] = ui.graph_path
        if automatic:
            stage = "locate_selection"
            located = discover_staged(pie_config, staged, work / "discovery")
            stages[stage] = located
            if located["status"] != "pass" or located["resolution"] != "matched":
                return report
            graph_name, selection = located["graph"], located["selection"]
            if located["asset_sha256"] != staged_hash or _digest(staged_target) != staged_hash:
                raise ValueError("The staged Blueprint changed between copy and selection")
            report.update(graph=graph_name, selection=selection)
        stage = "baseline_pie"
        stages[stage] = play(pie_config, work / "baseline")
        if stages[stage]["status"] != "pass":
            return report  # The finally block checks source files and publishes the baseline verdict.
        stage = "baseline_graph"
        edit_evidence = work / "editor-layout"
        report["editor_layout_dir"] = str(edit_evidence)
        with _editor_session(editor, staged, asset_reference, graph_name, evidence_dir=edit_evidence, **session_options) as ui:
            initial = snapshot("before", ui.snapshot())
            if level and (_digest(staged_target) != staged_hash or not verify(inspected, initial)["ok"]):
                raise ValueError("The saved level graph changed after the initial inspection")
            if automatic:
                if _digest(staged_target) != located["asset_sha256"]:
                    raise ValueError("The staged Blueprint changed after locating the selection")
                observed = next(g for g in located["graphs"] if g["name"] == graph_name)
                reference = Path(observed["snapshot_path"])
                if _digest(reference) != observed["snapshot_sha256"]:
                    raise ValueError("The saved selection evidence changed")
                if not verify(reference.read_text(encoding="utf-8"), initial)["ok"]:
                    raise ValueError("The graph no longer matches the selection evidence")
            graph = parse_graph(initial)
            plan = plan_layout(graph, selection, **layout)
            verify(initial, initial)  # Require complete endpoints before attempting any moves.
            artifact("plan", plan)
            selected = {move["name"] for move in plan["moves"]}
            _, edges = graph_index(graph)
            scope = {"outside_nodes": len(graph) - len(selected), "inside_edges": 0,
                     "boundary_edges": 0, "outside_edges": 0}
            for a, b in edges:
                endpoints = int(a[0] in selected) + int(b[0] in selected)
                scope[("outside_edges", "boundary_edges", "inside_edges")[endpoints]] += 1
            stages[stage] = {"status": "pass", "pid": ui.pid, "plan": plan, "scope": scope}
            stage = "layout"
            after = snapshot("after", ui.apply_moves(plan["moves"], grid=plan["grid"]))
            graph_check(stage, initial, after, plan)
            stage = "save"
            ui.save()
            stages[stage] = {"status": "pass"}
        stage = "reopen"
        reopen_evidence = work / "editor-reopen"
        report["editor_reopen_dir"] = str(reopen_evidence)
        with _editor_session(editor, staged, asset_reference, graph_name, evidence_dir=reopen_evidence, **session_options) as ui:
            restored = snapshot("reopened", ui.snapshot())
            graph_check(stage, after, restored)
            stages[stage]["pid"] = ui.pid
            saved_hash = _digest(staged_target)
            stages[stage]["saved_blueprint_sha256"] = saved_hash
            if any(move["from"] != move["to"] for move in plan["moves"]) and saved_hash == staged_hash:
                raise _CheckFailed("The graph appeared moved, but its on-disk Blueprint was unchanged")
            stage = "idempotence"
            repeated = plan_layout(parse_graph(restored), selection, **layout)
            artifact("second-plan", repeated)
            if any(move["from"] != move["to"] for move in repeated["moves"]):
                raise _CheckFailed("The second layout still requested movement")
            second = snapshot("second", ui.apply_moves(repeated["moves"], grid=repeated["grid"]))
            graph_check(stage, restored, second, repeated)
            stages[stage]["requested_moves"] = sum(move["from"] != move["to"] for move in repeated["moves"])
        stage = "after_pie"
        stages[stage] = play(pie_config, work / "after-pie")
        stage = "runtime_comparison"
        if paired:
            stages[stage] = compare_input_pairs(stages["baseline_pie"], stages["after_pie"], config["interaction"])
        else:
            stages[stage] = _compare_behavior(stages["baseline_pie"], stages["after_pie"], config)
    except Exception as exc:
        result = stages.setdefault(stage, {})
        result["status"] = "fail" if isinstance(exc, _CheckFailed) or result.get("status") == "fail" else "unverified"
        result.setdefault("reasons", []).append(str(exc))
    finally:
        if original_hashes:
            source_check = {"status": "pass", "files": [], "reasons": []}
            for path, before in original_hashes.items():
                try:
                    current = _digest(path)
                    source_check["files"].append({"path": str(path), "before_sha256": before, "after_sha256": current})
                    if current != before:
                        source_check["status"] = "fail"
                        source_check["reasons"].append(f"Source file changed during the run: {path}")
                except OSError as exc:
                    if source_check["status"] != "fail":
                        source_check["status"] = "unverified"
                    source_check["reasons"].append(str(exc))
            stages["source_files"] = source_check
        report["status"] = _combined(stage["status"] for stage in stages.values())
        report["reasons"] = [f"{name}: {reason}" for name, stage in stages.items() for reason in stage.get("reasons", [])]
        _json(Path(report["result_path"]), report)
    return report
