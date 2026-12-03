import json
from pathlib import Path

import pytest

from mcps.ue_blueprint_regression import find_blueprint_layout_selection
from mcps.ue_blueprint_regression import discover, level_selection


@pytest.mark.parametrize("outcome", ["matched", "ambiguous", "not_found", "changed_copy", "wrong_request"])
def test_level_find_uses_only_the_staged_graph(tmp_path, monkeypatch, outcome):
    project = tmp_path / "game/Demo.uproject"
    asset = project.parent / "Content/Maps/Garden.umap"
    asset.parent.mkdir(parents=True)
    project.write_text("{}", encoding="utf-8")
    asset.write_bytes(b"source map")
    cfg = tmp_path / "input.json"
    cfg.write_text(json.dumps({"project": "game/Demo.uproject", "editor_exe": "UnrealEditor.exe",
                               "map": "/Game/Maps/Garden", "level_blueprint": True}), encoding="utf-8")
    captured = []
    staged_paths = []
    graph = 'Begin Object Class=/Script/BlueprintGraph.K2Node_InputKey Name="Switch"\nEnd Object\n'
    class ReadSession:
        def __init__(self, editor, staged, package, name, **options):
            staged_paths.append(staged)
            assert name == "EventGraph" and staged != project and staged.is_relative_to(tmp_path / "reports")
            self.graph_path = package + ".Garden:PersistentLevel.Garden.EventGraph"
        def __enter__(self):
            return self
        def __exit__(self, *_):
            pass
        def snapshot(self):
            if outcome == "changed_copy":
                (staged_paths[-1].parent / "Content/Maps/Garden.umap").write_bytes(b"changed copy")
            return graph

    def match(text, *, graph_path, **selectors):
        captured.append(text)
        assert selectors["key"] == "SpaceBar" and selectors["ordinal"] == 1
        assert graph_path.endswith(":PersistentLevel.Garden.EventGraph")
        status = "matched" if outcome == "changed_copy" else outcome
        return {"status": status, "selection": ["a", "b", "c"] if status == "matched" else [],
                "candidates": [{"selection": ["a", "b", "c"]}] if status == "matched" else [], "reasons": []}

    monkeypatch.setattr(discover, "LevelGraphEditorSession", ReadSession)
    monkeypatch.setattr(level_selection, "match_level_selection", match)
    request = "找出第一次按空格调整方向光的那段。" if outcome != "wrong_request" else "删除这个世界。"
    result = find_blueprint_layout_selection(str(cfg), selection_request=request, output_dir="reports")
    assert result["resolution"] == ("unverified" if outcome in ("changed_copy", "wrong_request") else outcome)
    assert bool(result["selection"]) == (outcome == "matched")
    assert asset.read_bytes() == b"source map"
    assert all(item["before_sha256"] == item["after_sha256"] for item in result["source_files"])
    assert len(result["source_files"]) == 2
    if outcome == "wrong_request":
        assert not staged_paths
    else:
        assert captured == [graph]
    assert json.loads(Path(result["result_path"]).read_text(encoding="utf-8")) == result
