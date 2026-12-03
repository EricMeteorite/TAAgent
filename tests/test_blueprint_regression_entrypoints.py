import json
import os
from pathlib import Path
import subprocess
import sys

from mcps.ue_blueprint_regression import find_blueprint_layout_selection, run_blueprint_layout_regression


ROOT = Path(__file__).resolve().parents[1]


def test_blueprint_command_resolves_relative_project_paths(tmp_path, monkeypatch):
    from mcps.ue_blueprint_regression import workflow

    sample = ROOT / "config" / "blueprint_layout_regression.example.json"
    config = tmp_path / "layout.json"
    config.write_text(sample.read_text(encoding="utf-8"), encoding="utf-8-sig")

    def inspect(options, output):
        assert options["project"] == str((tmp_path.parent / "Sample/Sample.uproject").resolve())
        assert output == (tmp_path / "runs").resolve()
        assert set(options["selection"]) == set(options["layout"]["sizes"])
        return {"status": "pass"}

    monkeypatch.setattr(workflow, "run_blueprint_regression", inspect)
    assert run_blueprint_layout_regression(str(config), "runs")["status"] == "pass"


def test_blueprint_command_emits_json_and_exit_code_for_missing_configuration(tmp_path):
    sub = subprocess.run(
        [sys.executable, "-m", "mcps.ue_blueprint_regression", "--config", "missing.json"],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True,
        text=True, check=False, timeout=15,
    )
    assert sub.returncode == 2, sub.stderr
    result = json.loads(sub.stdout)
    assert result["status"] == "unverified"
    assert result["reasons"]


def test_find_reads_description_and_optional_graph_from_portable_config(tmp_path, monkeypatch):
    from mcps.ue_blueprint_regression import discover

    sample = ROOT / "config" / "blueprint_selection.example.json"
    config = tmp_path / "find.json"
    config.write_bytes(sample.read_bytes())

    def inspect(options, output_dir):
        assert options["selection_request"] == "把 BP_ScaleProbe 里给球体设置世界缩放的那段排整齐"
        assert "selection" not in options and "graph" not in options and "cases" not in options
        assert Path(options["project"]).is_absolute()
        assert output_dir == tmp_path / "evidence"
        return {"status": "unverified", "resolution": "ambiguous", "selection": []}

    monkeypatch.setattr(discover, "locate_blueprint_selection", inspect)
    result = find_blueprint_layout_selection(str(config), output_dir="evidence")
    assert result["resolution"] == "ambiguous" and not result["selection"]


def test_explicit_description_replaces_ids_for_find_and_edit_without_changing_the_config(tmp_path, monkeypatch):
    from mcps.ue_blueprint_regression import discover, workflow

    sample = ROOT / "config" / "blueprint_layout_regression.example.json"
    config = tmp_path / "by-id.json"
    config.write_bytes(sample.read_bytes())
    request = "把 BP_ScaleProbe 里设置名为「Color」的向量参数的那段排整齐"

    def inspect(options, output_dir):
        assert "selection" not in options and options["selection_request"] == request
        assert options["graph"] == "UserConstructionScript"
        return {"status": "pass"}

    monkeypatch.setattr(discover, "locate_blueprint_selection", inspect)
    monkeypatch.setattr(workflow, "run_blueprint_regression", inspect)
    assert find_blueprint_layout_selection(str(config), selection_request=request)["status"] == "pass"
    assert run_blueprint_layout_regression(str(config), selection_request=request)["status"] == "pass"
    assert config.read_bytes() == sample.read_bytes()


def test_read_only_cli_returns_unverified_json_on_invalid_config(tmp_path):
    sub = subprocess.run(
        [sys.executable, "-m", "mcps.ue_blueprint_regression", "--find",
         "--config", "missing.json", "--selection-request", "整理给球体设置世界缩放的节点"],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True,
        text=True, check=False, timeout=15,
    )
    assert sub.returncode == 2, sub.stderr
    result = json.loads(sub.stdout)
    assert result["resolution"] == "unverified" and result["selection"] == []
