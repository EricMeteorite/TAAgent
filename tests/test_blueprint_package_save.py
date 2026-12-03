import re
from pathlib import Path

import pytest

from mcps.ue_blueprint_regression import asset_positions


@pytest.mark.parametrize("abort", [False, True])
def test_native_save_publishes_only_a_complete_binary(tmp_path, monkeypatch, abort):
    project = tmp_path / "Copy.uproject"
    project.touch()
    asset = tmp_path / "Content" / "original.uasset"
    asset.parent.mkdir()
    asset.write_bytes(b"original binary")
    evidence = tmp_path / "reports"
    evidence.mkdir()
    mounted = asset.with_suffix(".utxt")

    def native(editor, descriptor, map_path, commands, **options):
        assert options["disable_plugins"] == ["Extra_1", "Extra2"]
        output = Path(re.search(r"FILE='([^']+)'", commands[0])[1])
        if output.suffix == ".utxt":
            assert asset.read_bytes() == b"original binary"
            output.write_bytes(b"package text")
        else:
            assert not asset.exists()
            assert mounted.read_bytes() == b"edited text"
            output.write_bytes(b"new binary")
            if abort:
                raise RuntimeError("save interrupted")

    monkeypatch.setattr(asset_positions, "execute", native)
    monkeypatch.setattr(asset_positions, "edit_position_exports",
                        lambda path, *_: path.write_bytes(b"edited text"))
    args = (asset, "/Game/original.original:Graph", [{"from": [0, 0], "to": [16, 0]}])
    options = dict(editor="editor", project=project, map_path="/Game/Map", evidence_dir=evidence, timeout=10,
                   disable_plugins=["Extra_1", "Extra2"])
    if abort:
        with pytest.raises(RuntimeError, match="interrupted"):
            asset_positions.update_positions(*args, **options)
        assert asset.read_bytes() == b"original binary"
    else:
        asset_positions.update_positions(*args, **options)
        assert asset.read_bytes() == b"new binary"
        assert next(evidence.rglob("original.uasset")).read_bytes() == b"original binary"
    assert not mounted.exists()
