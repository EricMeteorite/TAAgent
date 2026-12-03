from pathlib import Path

import pytest

from mcps.ue_blueprint_regression.copy_project import stage_project


def test_copy_preserves_assets_and_plugins_and_omits_only_generated_folders(tmp_path):
    source = tmp_path / "Project"
    for relative in ("Test.uproject", "Content/Saved/probe.uasset", "Plugins/Test/Test.uplugin",
                     "Plugins/Test/Binaries/Win64/plugin.dll", "Plugins/Test/Intermediate/build.txt",
                     "Saved/Autosaves/probe.uasset", ".svn/meta"):
        file = source / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("source", encoding="utf-8")
    project = source / "Test.uproject"
    clone = stage_project(project, tmp_path / "Copy")
    assert clone.read_bytes() == project.read_bytes()
    target = clone.parent / "Content/Saved/probe.uasset"
    target.write_bytes(b"changed")
    assert (source / "Content/Saved/probe.uasset").read_bytes() == b"source"
    assert (clone.parent / "Plugins/Test/Binaries/Win64/plugin.dll").is_file()
    for relative in ("Plugins/Test/Intermediate", "Saved", ".svn"):
        assert not (clone.parent / relative).exists()
    with pytest.raises(FileExistsError):
        stage_project(project, clone.parent)
    with pytest.raises(ValueError, match="outside"):
        stage_project(project, source / "subdir")


def test_copy_refuses_to_follow_linked_content(tmp_path):
    source = tmp_path / "Project"
    source.mkdir()
    project = source / "Test.uproject"
    project.touch()
    original = tmp_path / "external.uasset"
    original.write_bytes(b"external")
    try:
        (source / "Alias.uasset").symlink_to(original)
    except OSError:
        pytest.skip("Filesystem link creation unavailable")
    with pytest.raises(ValueError, match="linked"):
        stage_project(project, tmp_path / "Copy")
    assert original.read_bytes() == b"external"
