import json
from copy import deepcopy
from pathlib import Path
from uuid import NAMESPACE_DNS, uuid5

import pytest

from mcps.ue_blueprint_regression import workflow


def graph_text(positions):
    pairs = [(("Left", "Value"), ("Add", "A")), (("Right", "Value"), ("Add", "B")),
             (("Add", "Result"), ("Outside", "In"))]
    blocks = []
    for name, (x, y) in positions.items():
        rows = [f'Begin Object Class=/Script/BlueprintGraph.K2Node_CallFunction Name="{name}"',
                f"   NodeGuid={uuid5(NAMESPACE_DNS, name).hex.upper()}", f"   NodePosX={x}", f"   NodePosY={y}"]
        for pair in pairs:
            for index, (owner, pin_name) in enumerate(pair):
                if owner != name:
                    continue
                target, target_pin = pair[1-index]
                pin_id = uuid5(NAMESPACE_DNS, name + pin_name).hex.upper()
                target_id = uuid5(NAMESPACE_DNS, target + target_pin).hex.upper()
                direction = "EGPD_Input" if index else "EGPD_Output"
                rows.append(f'   CustomProperties Pin (PinId={pin_id},PinName="{pin_name}",'
                            f'Direction="{direction}",PinType.PinCategory="real",LinkedTo=({target} {target_id},),)')
        blocks.append("\n".join([*rows, "End Object"]))
    return "\n".join(blocks)


@pytest.fixture
def scene(tmp_path, monkeypatch):
    src = tmp_path / "Original"
    (src / "Content").mkdir(parents=True)
    project = src / "World.uproject"
    project.write_text("{}", encoding="utf-8")
    asset = src / "Content" / "Add.uasset"
    asset.write_bytes(b"original fixture asset")
    editor = tmp_path / "UnrealEditor.exe"
    editor.touch()
    config = {"editor_exe": str(editor), "project": str(project), "map": "/Game/Map.Map",
              "blueprint": "/Game/Add", "graph": "EventGraph", "selection": ["Add", "Left", "Right"],
              "cases": [{"id": "cube", "actor": "Actor_0", "component": "Mesh",
                         "input_root_component": "Root", "expected_actor_scale": [1, 1, 1],
                         "expected_world_scale": [2, 2, 2]}]}
    state = {"positions": {"Left": (-1000, 256), "Right": (-768, -512), "Add": (256, 128), "Outside": (1024, 512)},
             "edits": [], "pie": [], "session_count": 0, "saved": 0}

    class Session:
        def __init__(self, executable, copy, ref, graph, *, map_path, **opts):
            assert executable == editor and copy != project and ref == "/Game/Add.Add"
            assert graph == "EventGraph" and map_path == "/Game/Map"
            state["session_count"] += 1
            self.pid = state["session_count"]
            self.positions = deepcopy(state["positions"])
            self.asset = copy.parent / "Content" / "Add.uasset"

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def snapshot(self):
            return graph_text(self.positions)

        def apply_moves(self, moves, grid):
            state["edits"].append(moves)
            self.positions.update({p["name"]: p["to"] for p in moves})
            if state.get("outside_move"):
                self.positions["Outside"] = (900, 512)
            return self.snapshot()

        def save(self):
            state["saved"] += 1
            if not state.get("lost_save"):
                state["positions"] = deepcopy(self.positions)
                self.asset.write_bytes(b"edited asset")

    def pie(cfg, out):
        state["pie"].append(cfg)
        if len(state["pie"]) == 1 and "baseline_result" in state:
            return deepcopy(state["baseline_result"])
        case = dict(cfg["cases"][0], status="pass", observed_world_scale=[2, 2, 2], observed_actor_scale=[1, 1, 1])
        if state.get("drift") and len(state["pie"]) == 2:
            case["observed_world_scale"] = [3, 3, 3]
            case["status"] = "fail"
        if state.get("missing") and len(state["pie"]) == 2:
            case.update(observed_world_scale=None, status="unverified")
        return {"status": case["status"], "cases": [case], "reasons": []}

    monkeypatch.setattr(workflow, "_editor_session", Session)
    monkeypatch.setattr(workflow, "run_regression", pie)
    return config, state, tmp_path / "reports", asset


def test_workflow_runs_both_sessions_and_pie_on_copy_and_persists_receipt(scene):
    config, state, output, asset = scene
    report = workflow.run_blueprint_regression(config, output)
    assert report["status"] == "pass", report["reasons"]
    assert report["stages"]["baseline_graph"]["scope"] == {
        "outside_nodes": 1, "inside_edges": 2, "outside_edges": 0, "boundary_edges": 1,
    }
    assert state["session_count"] == 2 and state["saved"] == 1
    assert len(state["edits"]) == 2 and any(m["delta"] != [0, 0] for m in state["edits"][0])
    assert all(m["delta"] == [0, 0] for m in state["edits"][1])
    assert state["pie"][0] == state["pie"][1] and state["pie"][0]["project"] != config["project"]
    assert asset.read_bytes() == b"original fixture asset"
    assert report["stages"]["runtime_comparison"]["cases"][0]["after"] == [2, 2, 2]
    assert json.loads(Path(report["result_path"]).read_text(encoding="utf-8"))["status"] == "pass"
    assert all(Path(p).is_file() for p in report["artifacts"].values())


@pytest.mark.parametrize(("condition", "stage", "status"), [
    ("outside_move", "layout", "fail"),
    ("lost_save", "reopen", "fail"),
    ("drift", "runtime_comparison", "fail"),
    ("missing", "runtime_comparison", "unverified"),
])
def test_wrong_edit_persistence_or_playback_cannot_pass(scene, condition, stage, status):
    config, state, output, asset = scene
    state[condition] = True
    report = workflow.run_blueprint_regression(config, output)
    assert report["status"] == status and report["stages"][stage]["status"] == status
    assert report["stages"]["source_files"]["status"] == "pass"
    if condition == "outside_move":
        assert state["saved"] == 0 and len(state["pie"]) == 1
    assert asset.read_bytes() == b"original fixture asset"


def test_rejects_a_workspace_beneath_the_authoring_project(scene):
    config, state, _, _ = scene
    output = Path(config["project"]).parent / "nested" / "evidence"
    report = workflow.run_blueprint_regression(config, output)
    assert report["status"] == "unverified" and not output.exists() and not state["pie"]


@pytest.mark.parametrize("wrong_baseline", [False, True])
def test_input_pairs_use_saved_asset_and_gate_editing(scene, monkeypatch, wrong_baseline):
    config, state, output, _ = scene
    config.pop("cases")
    config["interaction"] = {"key": "Space", "actor": "Actor_0", "component": "Mesh",
                             "property": "world_scale", "axis": "x", "delta": 2}
    assets_seen = []

    def pair(cfg, _out):
        staged_asset = Path(cfg["project"]).parent / "Content/Add.uasset"
        assets_seen.append(staged_asset.read_bytes())
        if wrong_baseline:
            return {"status": "fail", "reasons": ["Observed incorrect response"], "runs": {}}
        runs = {}
        for phase, end in (("press", 3), ("skip", 1)):
            runs[phase] = {"log": {"status": "pass"}, "observation": {
                "initial_value": [1, 1, 1], "final_value": [end, 1, 1], "largest_excursion": end - 1,
                "first_hit": {"value": [3, 1, 1]} if phase == "press" else None}}
        return {"status": "pass", "reasons": [], "runs": runs}

    monkeypatch.setattr(workflow, "run_input_pair", pair)
    report = workflow.run_blueprint_regression(config, output)
    if wrong_baseline:
        assert report["status"] == "fail" and not state["edits"] and len(assets_seen) == 1
    else:
        assert report["status"] == "pass" and assets_seen == [b"original fixture asset", b"edited asset"]
        assert report["stages"]["runtime_comparison"]["phases"]["press"]["final_difference"] == 0


@pytest.mark.parametrize(("status", "reason"), [
    ("fail", "Component world scale differs from the expected vector"),
    ("unverified", "No usable transform observations in the baseline trace"),
])
def test_baseline_must_pass_before_any_graph_edit_or_second_pie(scene, status, reason):
    config, state, output, asset = scene
    baseline = {"status": status, "reasons": [reason], "cases": [{"id": "cube", "status": status}]}
    state["baseline_result"] = baseline
    report = workflow.run_blueprint_regression(config, output)
    assert report["status"] == status and report["stages"]["baseline_pie"] == baseline
    assert report["reasons"] == [f"baseline_pie: {reason}"]
    assert report["stages"]["source_files"]["status"] == "pass"
    assert set(report["stages"]) == {"configuration", "stage_project", "baseline_pie", "source_files"}
    assert len(state["pie"]) == 1 and state["session_count"] == state["saved"] == 0 and not state["edits"]
    assert Path(report["stages"]["stage_project"]["asset"]).read_bytes() == asset.read_bytes() == b"original fixture asset"
    assert json.loads(Path(report["result_path"]).read_text(encoding="utf-8")) == report


@pytest.mark.parametrize("resolution", ["ambiguous", "unsupported", "not_found", "unverified"])
def test_incomplete_automatic_selection_never_starts_pie_or_layout(scene, monkeypatch, resolution):
    config, state, output, asset = scene
    config.pop("selection")
    config.pop("graph")
    config["selection_request"] = "设置世界缩放"
    monkeypatch.setattr(workflow, "discover_staged", lambda *args: {
        "status": "unverified", "resolution": resolution, "selection": [], "reasons": ["candidate evidence"]})
    report = workflow.run_blueprint_regression(config, output)
    assert report["status"] == "unverified" and report["stages"]["locate_selection"]["resolution"] == resolution
    assert not state["pie"] and state["session_count"] == 0 and not state["edits"]
    assert asset.read_bytes() == Path(report["stages"]["stage_project"]["asset"]).read_bytes()


@pytest.mark.parametrize("stale", [False, True])
def test_unique_selection_must_match_against_the_live_edit_snapshot(scene, monkeypatch, stale):
    config, state, output, _ = scene
    ids = [uuid5(NAMESPACE_DNS, node).hex.upper() for node in config.pop("selection")]
    name = config.pop("graph")
    config["selection_request"] = "设置世界缩放"

    def locate(cfg, project, work):
        assert not state["pie"] and not state["edits"]
        work.mkdir()
        reference = work / "unique.txt"
        positions = deepcopy(state["positions"])
        if stale:
            positions["Outside"] = (0, 0)
        reference.write_text(graph_text(positions), encoding="utf-8")
        return {"status": "pass", "resolution": "matched", "graph": name, "selection": ids,
                "asset_sha256": workflow._digest(project.parent / "Content" / "Add.uasset"),
                "graphs": [{"name": name, "snapshot_sha256": workflow._digest(reference), "snapshot_path": str(reference)}]}

    monkeypatch.setattr(workflow, "discover_staged", locate)
    report = workflow.run_blueprint_regression(config, output)
    assert report["status"] == ("unverified" if stale else "pass"), report["reasons"]
    assert report["selection"] == ids and report["graph"] == name
    if stale:
        assert len(state["pie"]) == 1 and not state["edits"] and not state["saved"]
        assert "no longer matches" in str(report["reasons"])
    else:
        assert len(state["pie"]) == 2 and state["saved"] == 1


def test_runtime_comparison_detects_drift_inside_each_independent_tolerance(scene):
    config, *_ = scene
    config["tolerance"] = 0.125
    case = dict(config["cases"][0], observed_actor_scale=[1, 1, 1], status="pass")
    a = {"status": "pass", "cases": [dict(case, observed_world_scale=[1.9, 2, 2])]}
    b = {"status": "pass", "cases": [dict(case, observed_world_scale=[2.1, 2, 2])]}
    comparison = workflow._compare_behavior(a, b, config)
    assert comparison["status"] == "fail" and "changed between PIE" in comparison["reasons"][0]
    b["status"] = "unverified"
    assert workflow._compare_behavior(a, b, config)["status"] == "unverified"


def test_runtime_comparison_keeps_mid_identity_local_to_each_session(scene):
    config, *_ = scene
    expected = config["cases"][0]
    expected.update(material_slot=0, expected_material_parent="/Demo/Cloth.Cloth")
    case = dict(expected, status="pass", material_status="pass", observed_actor_scale=[1, 1, 1],
                observed_world_scale=[2, 2, 2], observed_material_class="MaterialInstanceDynamic",
                observed_material_parent="/Demo/Cloth.Cloth")
    a = {"status": "pass", "cases": [dict(case, observed_material="/Temp/MID_1")]}
    b = {"status": "pass", "cases": [dict(case, observed_material="/Temp/MID_2")]}
    assert workflow._compare_behavior(a, b, config)["status"] == "pass"
    b["cases"][0].update(status="fail", material_status="fail", observed_material_parent="/Demo/Steel.Steel")
    b["status"] = "fail"
    comparison = workflow._compare_behavior(a, b, config)
    assert comparison["status"] == "fail"
    assert comparison["cases"][0]["after_material_parent"] == "/Demo/Steel.Steel"
    assert "slot 0" in str(comparison["reasons"])
