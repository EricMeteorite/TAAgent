import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from mcps.ue_pie_regression import run_pie_regression


ROOT = Path(__file__).resolve().parents[1]


def write_config(folder):
    config = json.loads((ROOT / "config" / "pie_regression.example.json").read_text())
    config["editor_exe"] = "Engine/Binaries/Win64/UnrealEditor.exe"
    config["project"] = "Projects/Sample.uproject"
    path = folder / "settings.json"
    path.write_text(json.dumps(config), encoding="utf-8-sig")
    return path


def test_run_resolves_paths_relative_to_config(tmp_path, monkeypatch):
    from mcps.ue_pie_regression import runner

    config = write_config(tmp_path)

    def inspect(options, output_dir):
        assert options["editor_exe"] == str(tmp_path / "Engine/Binaries/Win64/UnrealEditor.exe")
        assert options["project"] == str(tmp_path / "Projects/Sample.uproject")
        assert output_dir == tmp_path / "reports"
        assert options["cases"][1]["expected_actor_scale"] == [2, 1, 1]
        return {"status": "pass"}

    monkeypatch.setattr(runner, "run_regression", inspect)
    assert run_pie_regression(str(config), "reports")["status"] == "pass"


def test_cli_outputs_machine_readable_unverified_for_missing_trace(tmp_path):
    config = write_config(tmp_path)
    sub = subprocess.run(
        [sys.executable, "-m", "mcps.ue_pie_regression", "evaluate",
         "--config", str(config), "--trace", "missing.utrace"],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(ROOT)},
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert sub.returncode == 2, sub.stderr
    result = json.loads(sub.stdout)
    assert result["status"] == "unverified"
    assert result["evidence_scope"] == "trace_only"


def test_stdio_discovery_and_call_from_another_directory(tmp_path):
    config = write_config(tmp_path)

    async def probe():
        server = StdioServerParameters(
            command=sys.executable, args=["-m", "mcps.ue_pie_regression", "serve"],
            cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(ROOT)},
        )
        async with stdio_client(server) as streams, ClientSession(*streams) as session:
            await session.initialize()
            listed = {tool.name: tool for tool in (await session.list_tools()).tools}
            assert set(listed) == {"run_pie_regression", "evaluate_pie_trace", "run_pie_input_comparison"}
            assert "config_path" in listed["run_pie_regression"].model_dump(by_alias=True)["inputSchema"]["required"]
            reply = await session.call_tool("evaluate_pie_trace", {
                "config_path": str(config), "trace_path": "missing.utrace",
            })
            assert not reply.model_dump(by_alias=True).get("isError")
            assert json.loads(reply.content[0].text)["status"] == "unverified"

    asyncio.run(probe())


def test_existing_unreal_server_lists_the_new_tool_via_its_script_entrypoint(tmp_path):
    older_install = tmp_path / "older-install"
    stale = older_install / "mcps" / "ue_pie_regression"
    stale.mkdir(parents=True)
    (stale / "__init__.py").write_text("raise RuntimeError('Loaded a different TAAgent installation')")

    async def probe():
        script = ROOT / "mcps" / "unreal_render_mcp" / "server.py"
        server = StdioServerParameters(
            command=sys.executable, args=[str(script)], cwd=tmp_path,
            env={**os.environ, "TAAGENT_RUNTIME_ROOT": str(tmp_path), "PYTHONPATH": str(older_install)},
        )
        async with stdio_client(server) as streams, ClientSession(*streams) as session:
            await session.initialize()
            names = {tool.name for tool in (await session.list_tools()).tools}
            assert {"get_editor_context", "run_pie_regression", "run_blueprint_layout_regression",
                      "find_blueprint_layout_selection", "run_pie_input_comparison",
                      "find_niagara_effects", "search_niagara_catalog", "convert_niagara_to_ui"} <= names

    asyncio.run(probe())
