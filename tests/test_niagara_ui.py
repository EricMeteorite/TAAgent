import errno
import json
import os
from pathlib import Path

import pytest

from mcps.ue_niagara_ui import convert_niagara_to_ui, find_niagara_effects, search_niagara_catalog
from mcps.ue_niagara_ui.catalog import search_catalog
from mcps.ue_niagara_ui.workspace import Workspace, dump, package_parts


def project(tmp_path):
    root = tmp_path / "Source"
    (root / "Content").mkdir(parents=True)
    file = root / "Sample.uproject"
    dump(file, {"FileVersion": 3})
    return file


def test_search_requires_evidence_for_every_term_and_keeps_ambiguous_names():
    a = {"package": "/Game/Battle/NS_Storm", "widgets": ["/Game/UI/WBP_Battle"],
         "controls": [{"widget": "/Game/UI/WBP_Battle", "control": "敌人伏击"}]}
    b = {"package": "/Game/Test/NS_Storm", "widgets": []}
    assert search_catalog([a, b], "NS_Storm")["total"] == 2
    assert search_catalog([a, b], "敌人伏击")["results"][0]["matched"] == {"敌人伏击": "control"}
    assert search_catalog([a, b], "storm otter")["status"] == "no_match"
    assert search_catalog([a, b], "闪电", {b["package"]: ["闪电"]})["results"][0]["package"] == b["package"]


def test_unknown_versions_are_listed_and_a_negative_search_stays_incomplete(tmp_path):
    src = project(tmp_path)
    raw = src.parent / "Content" / "Something.uasset"
    raw.write_bytes(b"unknown package")
    result = find_niagara_effects(str(src), "otter", str(tmp_path / "Reports"))
    assert result["status"] == "incomplete"
    index = json.loads(Path(result["catalog"]).read_text(encoding="utf8"))
    assert "/Game/Something" in index["errors"]
    assert search_niagara_catalog(result["catalog"], "Unobserved")["status"] == "incomplete"
    assert raw.read_bytes() == b"unknown package"


@pytest.mark.parametrize("folder", ["Content/Hidden", "Plugins/Hidden", "Plugins/FX/Content/Hidden"])
def test_search_records_denied_directories_and_keeps_readable_matches(tmp_path, monkeypatch, folder):
    from mcps.ue_niagara_ui import packages

    src = project(tmp_path)
    plugin = src.parent / "Plugins/FX"
    plugin.mkdir(parents=True)
    dump(plugin / "FX.uplugin", {"CanContainContent": True})
    hidden = src.parent / folder
    hidden.mkdir(parents=True)
    (hidden / "Missing.uasset").touch()
    (src.parent / "Content/Storm.uasset").touch()
    scandir = os.scandir

    def deny_hidden(path):
        if Path(path) == hidden:
            raise PermissionError(errno.EACCES, "Access denied", str(hidden))
        return scandir(path)

    monkeypatch.setattr(os, "scandir", deny_hidden)
    monkeypatch.setattr(packages, "scan_file", lambda item, thumbnails: (item[0], ("system", ({}, None))))
    result = find_niagara_effects(str(src), "Missing", str(tmp_path / "Reports"))
    assert result["status"] == "incomplete"
    assert (result["unreadable_packages"], result["unreadable_directories"]) == (0, 1)
    index = json.loads(Path(result["catalog"]).read_text(encoding="utf8"))
    assert set(index["directory_errors"]) == {str(hidden)}
    monkeypatch.setattr(os, "scandir", scandir)
    assert search_niagara_catalog(result["catalog"], "Missing")["status"] == "incomplete"
    hit = search_niagara_catalog(result["catalog"], "Storm")
    assert hit["status"] == "found" and hit["results"][0]["package"] == "/Game/Storm"
    assert hit["unreadable_directories"] == 1


def test_missing_optional_content_and_older_catalogs(tmp_path):
    src = project(tmp_path)
    output = str(tmp_path / "Reports")
    assert find_niagara_effects(str(src), "Storm", output)["status"] == "no_match"
    plugin = src.parent / "Plugins/FX"
    plugin.mkdir(parents=True)
    descriptor = plugin / "FX.uplugin"
    dump(descriptor, {"CanContainContent": True})
    result = find_niagara_effects(str(src), "Storm", output)
    assert result["status"] == "no_match" and result["unreadable_directories"] == 0
    descriptor.write_text("{", encoding="utf8")
    assert find_niagara_effects(str(src), "Storm", output)["status"] == "incomplete"
    legacy = tmp_path / "old.json"
    dump(legacy, {"project": str(src), "errors": {}, "systems": []})
    older = search_niagara_catalog(str(legacy), "Storm")
    assert older["status"] == "incomplete" and older["unreadable_directories"] is None


def test_workspace_is_independent_and_includes_bulk_data(tmp_path):
    src = project(tmp_path)
    content = src.parent / "Content"
    asset = content / "Storm.uasset"
    asset.write_bytes(b"source")
    asset.with_suffix(".ubulk").write_bytes(b"bulk")
    editor = tmp_path / "UnrealEditor.exe"
    editor.touch()
    work = Workspace(src, editor, tmp_path / "Review", [])
    host = work.host({"/Game/Storm"})
    copy = host.parent / "Content" / asset.name
    copy.write_bytes(b"changed")
    assert asset.read_bytes() == b"source"
    assert copy.with_suffix(".ubulk").read_bytes() == b"bulk"
    with pytest.raises(ValueError, match="outside"):
        Workspace(src, editor, content, [])
    with pytest.raises(ValueError):
        package_parts("/Game/../../Escape")


def test_existing_target_is_never_modified(tmp_path):
    src = project(tmp_path)
    original = src.parent / "Content" / "Existing.uasset"
    original.write_bytes(b"keep")
    editor = tmp_path / "UnrealEditor.exe"
    editor.touch()
    result = convert_niagara_to_ui(str(src), str(editor), "/Game/Absent", "/Game/Existing", str(tmp_path / "out"))
    assert result["status"] == "conflict"
    assert original.read_bytes() == b"keep"
    assert not (Path(result["report"]).parent / "deliverable").exists()


def test_external_editor_cannot_read_the_mcp_transport(tmp_path, monkeypatch):
    import subprocess
    src = project(tmp_path)
    editor = tmp_path / "UnrealEditor.exe"
    editor.touch()
    area = Workspace(src, editor, tmp_path / "out", [])
    host = area.host(set())

    def launch(args, **kwargs):
        assert kwargs["stdin"] == subprocess.DEVNULL
        dump(area.run_dir / "plan-result.json", {"status": "ok"})
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(subprocess, "run", launch)
    assert area.invoke("plan", host, {}) == {"status": "ok"}


def test_ambiguous_control_stops_before_native_edit(tmp_path, monkeypatch):
    from mcps.ue_niagara_ui import workflow
    src = project(tmp_path)
    (src.parent / "Content" / "Storm.uasset").touch()
    editor = tmp_path / "UnrealEditor.exe"
    editor.touch()
    bindings = [{"system": "/Game/Storm", "widget": "/Game/Menu", "control": c, "source": "/Game/WorldMat",
                 "ui": "/Game/" + c} for c in ("Gold", "Silver")]
    monkeypatch.setattr(workflow, "_index", lambda area: {
        "systems": [{"package": "/Game/Storm", "tags": {}, "widgets": ["/Game/Menu"]}], "errors": {}, "bindings": bindings})
    monkeypatch.setattr(workflow, "imported_materials", lambda file: {"/Game/WorldMat"})
    result = convert_niagara_to_ui(str(src), str(editor), "/Game/Storm", "/Game/Test", str(tmp_path / "out"))
    assert result["status"] == "ambiguous"
    assert {row["control"] for row in result["choices"]} == {"Gold", "Silver"}
    assert not (Path(result["report"]).parent / "Project").exists()


def test_mobile_evidence_and_shader_fallback(tmp_path):
    from mcps.ue_niagara_ui.workflow import _log_evidence
    profile = "VULKAN_ES3_1_ANDROID Android_Low"
    (tmp_path / "author.log").write_text("")
    play = tmp_path / "play.log"
    play.write_text("LogWorld: Changing Feature Level (Enum) from SM5 to ES3_1 (forced)\n")
    assert not _log_evidence(tmp_path, profile)["preview_confirmed"]
    with play.open("a") as f:
        f.write("LogConsoleManager: Previewing/Stomping CVars for Platform 'Android', DeviceProfile 'Android_Low'\n")
        f.write("LogMaterial: Warning: Failed to compile Material /Game/UI/M_A. Default Material will be used\n")
    evidence = _log_evidence(tmp_path, profile)
    assert evidence["preview_confirmed"]
    assert len(evidence["compile_errors"]) == 1
    assert evidence["blueprint_errors"] == []


@pytest.mark.parametrize(("phase", "diagnostic"), [
    ("author", "LogK2Compiler: Error: Invalid pin type"),
    ("play", "LogScript: Warning: Accessed None trying to read property Widget"),
    ("play", "LogScriptCore: Warning: Attempted to access Widget via property Owner"),
    ("play", 'Blueprint Runtime Error: "Accessed None".'),
    ("play", "LogScript: Warning: An optional display label is unset"),
])
def test_native_playback_needs_clean_blueprint_logs_to_deliver(tmp_path, monkeypatch, phase, diagnostic):
    from mcps.ue_niagara_ui import workflow

    src = project(tmp_path)
    (src.parent / "Content/Storm.uasset").touch()
    editor = tmp_path / "UnrealEditor.exe"
    editor.touch()
    monkeypatch.setattr(workflow, "_index", lambda area: {
        "systems": [{"package": "/Game/Storm", "tags": {"ActiveRenderers": "1"}, "widgets": []}],
        "errors": {}, "directory_errors": {}, "bindings": []})
    monkeypatch.setattr(workflow, "imported_materials", lambda file: set())
    monkeypatch.setattr(workflow, "_collect", lambda area, roots: (roots, set(), set()))
    monkeypatch.setattr(workflow, "_engine_plugins", lambda area, external: [])

    def invoke(area, name, host, request, **options):
        if name == "plan":
            return {"status": "ok", "tags": {"ActiveRenderers": "1"}, "mapping": {}}
        (area.run_dir / (name + ".log")).write_text(diagnostic if name == phase else "", encoding="utf8")
        if name == "author":
            (host.parent / "Content/Test.uasset").write_bytes(b"widget")
            return {"status": "ok", "generated": ["/Game/Test"], "mapping": {}, "parameter_edits": {}}
        assert name == "play" and options["graphical"]
        return {"status": "verified"}

    monkeypatch.setattr(Workspace, "invoke", invoke)
    result = convert_niagara_to_ui(str(src), str(editor), "/Game/Storm", "/Game/Test",
                                   str(tmp_path / "out"), preview_platform="")
    assert result["playback"]["status"] == "verified"
    if "optional display" in diagnostic:
        assert result["status"] == "verified" and result["verification"]["blueprint_errors"] == []
        assert (Path(result["deliverable"]) / "Test.uasset").read_bytes() == b"widget"
    else:
        assert result["status"] == "unverified" and "Blueprint" in result["reason"]
        assert result["verification"]["blueprint_errors"] == [f"{phase}: {diagnostic}"]
        assert not (Path(result["report"]).parent / "deliverable").exists()
