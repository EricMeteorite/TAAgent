import json
import math
from pathlib import Path

import pytest

from mcps.ue_pie_regression import interaction, runner
from mcps.ue_pie_regression.trace_reader import ObjectTrace


MAP = "/Demo/Garden"
PIE = "/Demo/UEDPIE_0_Garden"
WORLD = PIE + ".Garden"
FLOWER = WORLD + ":PersistentLevel.Flower"
EVENT = {"anchor_cycle": 100, "qpc_frequency": 100}
BASE = {"actor": "Flower", "component": "Stem", "key": "Space", "timeout_seconds": 1}
LOCATION = {**BASE, "property": "world_location", "axis": "z", "delta": 20}
ROTATION = {**BASE, "property": "world_rotation", "initial_rotator": [0, 0, 0], "target_rotator": [0, 90, 0]}
ORIGIN = [2, 4, 8]
RAISED = [2, 4, 28]


def game_trace(property_name, samples):
    trace = ObjectTrace("test-digest", 123)
    trace.worlds[1] = {"Type": 3, "PIEInstanceId": 0, "IsSimulating": 0}
    trace.objects[1] = {"Path": WORLD, "OuterId": 0}
    trace.classes[11] = {"Path": "/Script/Engine.Actor"}
    trace.classes[12] = {"Path": "/Script/Engine.SceneComponent"}
    trace.objects[2] = {"Id": 2, "Name": "Flower", "Path": FLOWER, "OuterId": 1, "ClassId": 11}
    trace.objects[3] = {"Id": 3, "Name": "Stem", "Path": FLOWER + ".Stem", "OuterId": 2, "ClassId": 12}
    trace.end_cycles[3] = 230
    trace.ticks[1] = [{"Cycle": t, "FrameIndex": i, "ElapsedTime": i / 20}
                      for i, t in enumerate((20, 60, 90, 110, 140, 180, 220), 1)]
    trace.transforms[3] = [{"Cycle": cycle, property_name: value} for cycle, value in samples]
    return trace


def evaluate(monkeypatch, trace, phase="press", spec=LOCATION):
    monkeypatch.setattr(interaction, "read_trace", lambda path: trace)
    return interaction.evaluate_input("capture.utrace", {"map": MAP, "interaction": spec}, phase,
                                      {**EVENT, "phase": phase}, PIE)


def test_key_moves_component_within_window_and_control_stays_still(monkeypatch):
    down = game_trace("world_location", [(20, ORIGIN), (130, RAISED), (150, ORIGIN)])
    baseline = game_trace("world_location", [(20, ORIGIN)])
    action = evaluate(monkeypatch, down)
    assert action["status"] == "pass"
    assert action["observation"]["first_hit"]["seconds"] == pytest.approx(0.3)
    assert action["observation"]["first_hit"]["value"] == RAISED
    assert evaluate(monkeypatch, baseline, "skip")["status"] == "pass"
    assert evaluate(monkeypatch, baseline)["status"] == "fail"
    assert evaluate(monkeypatch, down, "skip")["status"] == "fail"


def test_hits_outside_action_window_do_not_count(monkeypatch):
    trace = game_trace("world_location", [(10, RAISED), (20, ORIGIN), (201, RAISED)])
    result = evaluate(monkeypatch, trace)
    assert result["status"] == "fail"
    assert result["observation"]["first_hit"] is None


def test_control_drifting_in_opposite_direction_fails_even_if_it_returns(monkeypatch):
    trace = game_trace("world_location", [(20, ORIGIN), (130, [2, 4, -12]), (140, ORIGIN)])
    assert evaluate(monkeypatch, trace, "skip")["status"] == "fail"


def test_rotation_requires_the_target_orientation_and_accepts_quaternion_sign(monkeypatch):
    half = math.sqrt(0.5)
    # Positive 90-degree yaw, represented by the negation of its quaternion.
    positive = [0, 0, -half, -half]
    negative = [0, 0, -half, half]
    for value, expected in ((positive, "pass"), (negative, "fail")):
        trace = game_trace("world_rotation", [(20, [0, 0, 0, -1]), (130, value)])
        assert evaluate(monkeypatch, trace, spec=ROTATION)["status"] == expected


def test_wrong_end_rotation_reports_the_actual_response(monkeypatch):
    spec = {**ROTATION, "initial_rotator": [-22, 60, 30], "target_rotator": [5, 60, 30]}
    trace = game_trace("world_rotation", [(20, interaction._quaternion(spec["initial_rotator"])),
                                          (130, interaction._quaternion([15, 60, 30]))])
    result = evaluate(monkeypatch, trace, spec=spec)
    assert result["status"] == "fail"
    observation = result["observation"]
    assert observation["first_change"]["seconds"] == pytest.approx(0.3)
    assert observation["first_hit"] is None
    assert observation["final_rotator"] == pytest.approx([15, 60, 30])
    assert observation["final_target_error_degrees"] == pytest.approx(10)
    assert "expected rotation [5, 60, 30], observed [15, 60, 30]" in result["reasons"][0]


def test_compare_layout_input_pairs_uses_measured_control_and_endpoints(monkeypatch):
    config = {**LOCATION, "initial_tolerance": 0.05}
    moving = game_trace("world_location", [(20, ORIGIN), (130, RAISED)])
    still = game_trace("world_location", [(20, ORIGIN)])
    def pair():
        runs = {p: evaluate(monkeypatch, t, p, config) for p, t in (("press", moving), ("skip", still))}
        for run in runs.values():
            run["log"] = {"status": "pass"}
        return {"status": "pass", "runs": runs}
    before, after = pair(), pair()
    assert interaction.compare_input_pairs(before, after, config)["status"] == "pass"
    after["runs"]["press"]["observation"]["final_value"] = ORIGIN
    assert interaction.compare_input_pairs(before, after, config)["status"] == "fail"
    after["runs"]["skip"]["log"]["status"] = "unverified"
    assert interaction.compare_input_pairs(before, after, config)["status"] == "unverified"


@pytest.mark.parametrize("missing", ["baseline", "ticks", "component", "lifetime"])
def test_incomplete_observations_cannot_generate_a_verdict(monkeypatch, missing):
    trace = game_trace("world_location", [(20, ORIGIN), (130, RAISED)])
    if missing == "baseline":
        del trace.transforms[3][0]
    elif missing == "ticks":
        trace.ticks[1] = [tick for tick in trace.ticks[1] if tick["Cycle"] < EVENT["anchor_cycle"]]
    elif missing == "component":
        del trace.objects[3]
    else:
        trace.end_cycles[3] = 120
    with pytest.raises(ValueError):
        evaluate(monkeypatch, trace)


@pytest.mark.parametrize(("control", "initial", "expected"), [
    ("pass", ORIGIN, "pass"),
    ("fail", ORIGIN, "fail"),
    ("unverified", None, "unverified"),
    ("pass", RAISED, "unverified"),
])
def test_pair_requires_two_matching_observed_start_states(tmp_path, monkeypatch, control, initial, expected):
    source = tmp_path / "game"
    source.mkdir()
    project = source / "Demo.uproject"
    project.write_text("{}", encoding="utf-8")
    editor = tmp_path / "UnrealEditor.exe"
    editor.touch()
    config = tmp_path / "input.json"
    config.write_text(json.dumps({"map": MAP, "interaction": LOCATION, "project": str(project),
                                  "editor_exe": str(editor)}), encoding="utf-8")
    projects = []

    def run_phase(cfg, output, *, input_phase):
        projects.append(Path(cfg["project"]))
        pressed = input_phase == "press"
        result = {"status": "pass" if pressed else control, "log": {"status": "pass"}, "reasons": []}
        if pressed or initial is not None:
            result["observation"] = {"initial_value": ORIGIN if pressed else initial}
        return result

    monkeypatch.setattr(runner, "run_regression", run_phase)
    result = interaction.run_pie_input_comparison(str(config), str(tmp_path / "results"))
    assert result["status"] == expected, result["reasons"]
    assert len(set(projects)) == 2 and project not in projects
