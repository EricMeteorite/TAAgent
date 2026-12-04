from __future__ import annotations

import importlib
import runpy
from pathlib import Path
from types import SimpleNamespace


REPO_ROOT = Path(__file__).resolve().parents[1]


def test_manual_scripts_compile() -> None:
    harness = REPO_ROOT / "unreal" / "agent-harness"
    for path in (
        harness / "init_unreal.py",
        harness / "auto_reload_system.py",
        *(REPO_ROOT / "tests" / "manual").glob("*.py"),
    ):
        compile(path.read_bytes(), str(path), "exec")


def test_root_has_one_windows_entry_point() -> None:
    assert [p.name for p in REPO_ROOT.glob("*TAAgent.bat")] == ["安装TAAgent.bat"]
    assert (REPO_ROOT / "tools" / "管理TAAgent.bat").is_file()


def test_manual_viewport_probe_uses_runtime_output(tmp_path, monkeypatch) -> None:
    probe = runpy.run_path(str(REPO_ROOT / "tests/manual/viewport_screenshot_rgb.py"))
    tool_file = Path(probe["_load_viewport_tool"]().__file__).resolve()
    assert tool_file == REPO_ROOT / "mcps/unreal_render_mcp/tools/viewport.py"
    calls = []

    def capture(**options):
        calls.append((options["output_mode"], Path(options["output_path"])))
        return {"success": True}

    monkeypatch.setenv("TAAGENT_RUNTIME_ROOT", str(tmp_path))
    viewport = SimpleNamespace(get_viewport_screenshot=capture)
    monkeypatch.setitem(probe["main"].__globals__, "_load_viewport_tool", lambda: viewport)
    probe["main"]()
    output = tmp_path / "output" / "viewport"
    assert calls == [("rgb", output / "test_rgb.png"), ("file", output / "test_file.png")]


def test_pyproject_declares_fastmcp_dependency() -> None:
    pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert '"fastmcp' in pyproject


def test_socket_server_import_is_safe_without_pyside2() -> None:
    module = importlib.import_module("src.extension.socket_server")
    assert hasattr(module, "MCPBridgeServer")


def test_editor_tools_export_context_controls() -> None:
    module = importlib.import_module("mcps.unreal_render_mcp.tools.editor")
    for attr in (
        "get_editor_context",
        "get_open_asset_editors",
        "get_selected_assets",
        "get_selected_actors",
        "open_asset",
        "focus_asset_editor",
        "close_asset_editors",
        "save_asset",
    ):
        assert hasattr(module, attr)


def test_niagara_tools_export_bake_command() -> None:
    module = importlib.import_module("mcps.unreal_render_mcp.tools.niagara")
    assert hasattr(module, "bake_niagara_system")


def test_unreal_insights_tools_are_available() -> None:
    module = importlib.import_module("mcps.unreal_render_mcp.tools.insights")
    assert hasattr(module, "list_unreal_insights_traces")
    assert hasattr(module, "get_unreal_insights_timing_summary")
    assert hasattr(module, "export_unreal_insights_timing_events")


def test_unreal_insights_csv_conversion(tmp_path) -> None:
    module = importlib.import_module("mcps.unreal_render_mcp.tools.insights")
    csv_path = tmp_path / "timers.csv"
    csv_path.write_text(
        "Name,Count,Incl,I.Max,Excl,Duration\nPostProcessMaterial,4,0.003,0.001,0.002,0.0005\n",
        encoding="utf-8",
    )

    rows = module._read_csv_rows(csv_path)

    assert rows[0]["Name"] == "PostProcessMaterial"
    assert rows[0]["Count"] == 4
    assert rows[0]["Incl_ms"] == 3.0
    assert rows[0]["I.Max_ms"] == 1.0
    assert rows[0]["Duration_ms"] == 0.5


def test_unreal_insights_name_filter_supports_substrings_and_wildcards() -> None:
    module = importlib.import_module("mcps.unreal_render_mcp.tools.insights")
    name = "PostProcessMaterial 370x768 Material=M_PP_DepthLine"
    assert module._matches_name(name, "DepthLine")
    assert module._matches_name(name, "PostProcessMaterial*")
    assert not module._matches_name(name, "Nanite*")


def test_unreal_insights_event_summary_groups_threads() -> None:
    module = importlib.import_module("mcps.unreal_render_mcp.tools.insights")
    groups = module._summarize_timing_events(
        [
            {"ThreadName": "GPU0", "TimerId": 7, "TimerName": "Pass", "Duration": 0.001},
            {"ThreadName": "GPU0", "TimerId": 7, "TimerName": "Pass", "Duration": 0.003},
            {"ThreadName": "RenderThread", "TimerId": 7, "TimerName": "Pass", "Duration": 0.0005},
        ]
    )

    assert groups[0]["thread_name"] == "GPU0"
    assert groups[0]["count"] == 2
    assert groups[0]["average_ms"] == 2.0
    assert groups[0]["max_ms"] == 3.0


def test_blueprint_tools_export_content_and_graph_analysis() -> None:
    module = importlib.import_module("mcps.unreal_render_mcp.tools.blueprint")
    assert hasattr(module, "read_blueprint_content")
    assert hasattr(module, "analyze_blueprint_graph")


def test_blueprint_inspection_tools_forward_nested_paths(monkeypatch) -> None:
    module = importlib.import_module("mcps.unreal_render_mcp.tools.blueprint")
    calls = []
    monkeypatch.setattr(
        module,
        "send_command",
        lambda command, params: calls.append((command, params)) or {"status": "success"},
    )
    path = "/Game/Cinematics/Intro.Intro:Intro_DirectorBP"

    module.read_blueprint_content(path, include_components=False)
    module.analyze_blueprint_graph(path, graph_name="EventGraph")

    assert calls[0][0] == "read_blueprint_content"
    assert calls[0][1]["blueprint_path"] == path
    assert calls[0][1]["include_components"] is False
    assert calls[1][0] == "analyze_blueprint_graph"
    assert calls[1][1]["blueprint_path"] == path
    assert calls[1][1]["graph_name"] == "EventGraph"


def test_blueprint_resolver_supports_nested_subobjects() -> None:
    source = (
        REPO_ROOT
        / "plugins"
        / "unreal"
        / "UnrealMCP"
        / "RenderingMCP"
        / "Plugins"
        / "UnrealMCP"
        / "Source"
        / "UnrealMCP"
        / "Private"
        / "Commands"
        / "EpicUnrealMCPCommonUtils.cpp"
    ).read_text(encoding="utf-8")
    assert 'ObjectPath.Split(TEXT(":"' in source
    assert "FindObject<UBlueprint>(OuterObject" in source


def test_asset_validation_plugin_exists() -> None:
    asset_validation_uplugin = (
        REPO_ROOT
        / "plugins"
        / "unreal"
        / "UnrealMCP"
        / "RenderingMCP"
        / "Plugins"
        / "AssetValidation"
        / "AssetValidation.uplugin"
    )
    assert asset_validation_uplugin.exists()


def test_no_legacy_codebuddy_paths_in_runtime_entrypoints() -> None:
    checked_files = (
        REPO_ROOT / "unreal" / "agent-harness" / "init_unreal.py",
        REPO_ROOT / "unreal" / "agent-harness" / "cli_anything" / "unreal" / "file_commander.py",
        REPO_ROOT / "plugins" / "unreal" / "UnrealMCP" / "RenderingMCP" / "Plugins" / "AssetValidation" / "AssetValidation.uplugin",
    )

    for checked_file in checked_files:
        content = checked_file.read_text(encoding="utf-8")
        assert "CodeBuddy" not in content
        assert "rendering-mcp" not in content
