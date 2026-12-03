import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "ue_blueprint_layout_verify.py"
with patch.object(sys, "path", [str(SCRIPT.parent), *sys.path]):
    from ue_blueprint_layout_verify import verify
SOURCE_PIN, TARGET_PIN, SOURCE_GUID, TARGET_GUID = (str(n) * 32 for n in (1, 2, 3, 4))


def graph(source_x=0, target_x=400, *, linked=True, nested_x=8):
    def pin(pin_id, direction, peer):
        link = f"LinkedTo=({peer},)," if linked else ""
        return f'   CustomProperties Pin (PinId={pin_id},PinName="Value",Direction="EGPD_{direction}",PinType.PinCategory="int",{link})'

    return "\n".join([
        'Begin Object Class=/Script/BlueprintGraph.K2Node_VariableGet Name="Source"',
        f"   NodeGuid={SOURCE_GUID}",
        f"   NodePosX={source_x}",
        '   Begin Object Class=/Script/CoreUObject.Object Name="Nested"',
        f"      NodePosX={nested_x}",
        "   End Object",
        pin(SOURCE_PIN, "Output", f"Target {TARGET_PIN}"),
        "End Object",
        'Begin Object Class=/Script/BlueprintGraph.K2Node_CallFunction Name="Target"',
        f"   NodeGuid={TARGET_GUID}",
        f"   NodePosX={target_x}",
        pin(TARGET_PIN, "Input", f"Source {SOURCE_PIN}"),
        "End Object",
    ])


def test_selected_movement_keeps_boundary_connection_and_nested_data():
    report = verify(graph(), graph(-16), expect={SOURCE_GUID: [-16, 0]})
    assert report["ok"]
    assert report["before"] == {"nodes": 2, "pins": 2, "connections": 1, "boundary_connections": 1}
    assert [move["name"] for move in report["moved"]] == ["Source"]
    bad = verify(graph(), graph(-16, nested_x=9), expect={"Source": [-16, 0]})
    assert [item["name"] for item in bad["differences"]["content"]] == ["Source"]


def test_dropping_boundary_or_moving_unselected_node_fails():
    bad = verify(graph(), graph(-16, 416, linked=False), expect={"Source": [-16, 0]})
    assert not bad["ok"]
    assert bad["after"]["boundary_connections"] == 0
    assert len(bad["differences"]["connections"]["removed"]) == 1
    assert bad["differences"]["positions"][0]["name"] == "Target"


def test_plan_checks_input_guid_starting_position_and_expected_target():
    move = {"name": "Source", "guid": SOURCE_GUID, "from": [0, 0], "to": [16, 0]}
    plan = {"schema_version": 1, "moves": [move]}
    assert verify(graph(), graph(16), plan=plan)["ok"]
    assert not verify(graph(), graph(32), plan=plan)["ok"]
    with pytest.raises(ValueError, match="stale starting position"):
        verify(graph(1), graph(16), plan=plan)
    move["guid"] = TARGET_GUID
    with pytest.raises(ValueError, match="different nodes"):
        verify(graph(), graph(16), plan=plan)


def test_unchanged_cli_accepts_utf16_and_reports_position_regression(tmp_path):
    before, after = tmp_path / "before.txt", tmp_path / "after.txt"
    before.write_text(graph(), encoding="utf-16")
    for position, ok in [(0, True), (16, False)]:
        after.write_text(graph(position), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(SCRIPT), str(before), str(after), "--unchanged"],
            capture_output=True, text=True, check=False,
        )
        assert result.returncode == (0 if ok else 1), result.stderr
        assert json.loads(result.stdout)["ok"] is ok
