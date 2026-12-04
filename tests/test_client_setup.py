import codecs
import json
import os
from pathlib import Path
import shutil
import subprocess
import venv

import pytest
import tomlkit

with pytest.MonkeyPatch.context() as paths:
    paths.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    import setup_ai_clients as setup

client_json = setup.client_json


def servers(root):
    return {key: {"command": str(root / "python.exe"), "args": [key],
                  "env": {"TAAGENT_ROOT": str(root)}} for key in setup.NAMES}


def test_only_installed_clients_and_codebuddy_precedence(tmp_path):
    user, roaming, local = (tmp_path / name for name in ("user", "roaming", "local"))
    codex = tmp_path / "custom-codex"
    assert not setup.clients(user, roaming, local, codex)
    for folder in (codex, user / ".cursor", user / ".gemini", roaming / "Code/User",
                   local / "Packages/Claude_example/LocalCache/Roaming/Claude", user / ".codebuddy"):
        folder.mkdir(parents=True)
    (user / ".claude.json").touch()
    legacy = user / ".codebuddy/mcp.json"
    legacy.touch()
    paths = {name: path for name, path, _ in setup.clients(user, roaming, local, codex)}
    assert set(paths) == {"Codex", "Cursor", "Gemini CLI", "Claude Desktop", "Claude Code", "VS Code", "CodeBuddy CLI"}
    assert paths["Codex"] == codex / "config.toml"
    assert paths["CodeBuddy CLI"] == legacy
    current = user / ".codebuddy/.mcp.json"
    current.touch()
    assert ("CodeBuddy CLI", current, "mcpServers") in setup.clients(user, roaming, local, codex)


@pytest.mark.parametrize("section", ["servers", "mcpServers"])
def test_jsonc_preserves_other_values_comments_and_is_repeatable(tmp_path, section):
    root = tmp_path / "美术组 (A)"
    cfg = tmp_path / "mcp.json"
    original = ('{\r\n  // do not change\r\n  "' + section + '": { "other": {"url":"https://abc/,}"}, },'
                '\r\n  "preferences": {"count": 1, "label": "/* artist */"},\r\n}')
    cfg.write_bytes(codecs.BOM_UTF8 + original.encode())
    setup.configure(cfg, section, servers(root), root)
    first = cfg.read_bytes()
    assert first.startswith(codecs.BOM_UTF8) and b"// do not change" in first and b"\r\n" in first
    edited = client_json.load(first.decode("utf-8-sig"))
    assert edited[section]["other"]["url"] == "https://abc/,}"
    assert edited["preferences"] == {"count": 1, "label": "/* artist */"}
    assert edited[section]["taagent-unreal"]["env"][setup.MARKER] == "1"
    if section == "servers":
        assert edited[section]["taagent-unreal"]["type"] == "stdio"
    setup.configure(cfg, section, servers(root), root)
    assert cfg.read_bytes() == first
    new_root = tmp_path / "new folder"
    setup.configure(cfg, section, servers(new_root), new_root)
    setup.configure(cfg, section, {}, root, remove=True)
    assert client_json.load(cfg.read_text(encoding="utf-8-sig"))[section]["taagent-unreal"]["command"] == str(new_root / "python.exe")
    setup.configure(cfg, section, {}, new_root, remove=True)
    assert client_json.load(cfg.read_text(encoding="utf-8-sig")) == client_json.load(original)
    assert "// do not change" in cfg.read_text(encoding="utf-8-sig")


def test_toml_preserves_settings_and_approval_choices(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text('# account note\n[mcp_servers.other]\ncommand = "other"\n', encoding="utf8")
    setup.configure(cfg, "mcp_servers", servers(tmp_path), tmp_path)
    doc = tomlkit.parse(cfg.read_text(encoding="utf8"))
    doc["mcp_servers"]["taagent-unreal"]["enabled"] = False
    doc["mcp_servers"]["taagent-unreal"]["tool_timeout_sec"] = 90
    cfg.write_text(tomlkit.dumps(doc), encoding="utf8")
    before = cfg.read_bytes()
    setup.configure(cfg, "mcp_servers", servers(tmp_path), tmp_path)
    assert cfg.read_bytes() == before
    setup.configure(cfg, "mcp_servers", {}, tmp_path, remove=True)
    current = cfg.read_text(encoding="utf8")
    assert "# account note" in current
    assert tomlkit.parse(current)["mcp_servers"] == {"other": {"command": "other"}}


@pytest.mark.parametrize("original", [
    '{"mcpServers": {"other": ',
    '{"mcpServers": null}', '{"mcpServers": [], "mcpServers": {}}', '{"mcpServers": {,}}',
    '{"mcpServers": {"taagent-renderdoc": {"command":"custom"}}}',
])
def test_bad_or_conflicting_config_survives_even_when_second_entry_fails(tmp_path, original):
    cfg = tmp_path / "mcp.json"
    cfg.write_bytes(original.encode())
    with pytest.raises(ValueError):
        setup.configure(cfg, "mcpServers", servers(tmp_path), tmp_path)
    assert cfg.read_bytes() == original.encode()


def test_working_legacy_connection_is_not_duplicated_or_uninstalled(tmp_path):
    cfg = tmp_path / "mcp.json"
    original = {"mcpServers": {"legacy": {"command": "powershell.exe",
                "args": ["-File", str(tmp_path / "tools/start_unreal_mcp.ps1")]}}}
    cfg.write_text(json.dumps(original), encoding="utf8")
    setup.configure(cfg, "mcpServers", servers(tmp_path), tmp_path)
    assert set(json.loads(cfg.read_bytes())["mcpServers"]) == {"legacy", "taagent-renderdoc"}
    setup.configure(cfg, "mcpServers", {}, tmp_path, remove=True)
    assert json.loads(cfg.read_bytes()) == original


@pytest.mark.skipif(os.name != "nt", reason="Windows setup entry point")
def test_management_menu_reads_saved_paths(tmp_path):
    root = Path(__file__).resolve().parents[1]
    checkout = tmp_path / "美术 & 项目 (UE)!"
    tools_dir = checkout / "tools"
    tools_dir.mkdir(parents=True)
    menu = tools_dir / "管理TAAgent.bat"
    shutil.copyfile(root / "tools" / menu.name, menu)
    config = checkout / ".taagent-local/config/taagent_user.cfg"
    config.parent.mkdir(parents=True)
    renderdoc = checkout / "RenderDoc" / "qrenderdoc.exe"
    renderdoc.parent.mkdir()
    renderdoc.touch()
    config.write_text(f"PROJECT_DIR={checkout}\nRENDERDOC_EXE={renderdoc.parent}\n", encoding="utf-8")

    run = subprocess.run([os.environ["COMSPEC"], "/d", "/c", menu.name], cwd=tools_dir,
                         input=b"Q\r\n", capture_output=True, timeout=10)
    assert run.returncode == 0 and not run.stderr
    output = run.stdout.decode("utf-8")
    assert str(checkout) in output and str(renderdoc) in output


@pytest.mark.skipif(os.name != "nt", reason="Windows setup entry point")
def test_failed_pip_cannot_report_installation_success(tmp_path):
    root = Path(__file__).resolve().parents[1]
    for rel in ("tools/common.ps1", "tools/setup_local.ps1", "pyproject.toml",
                "mcps/unreal_render_mcp/requirements.txt", "unreal/agent-harness/setup.py"):
        dest = tmp_path / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / rel, dest)
    (tmp_path / "pyproject.toml").write_text(
        '[build-system]\nrequires=["taagent-missing-on-purpose==0"]\nbuild-backend="setuptools.build_meta"\n')
    venv.EnvBuilder(with_pip=True).create(tmp_path / ".taagent-local/.venv")
    run = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                          str(tmp_path / "tools/setup_local.ps1"), "-ConnectClients"], cwd=tmp_path,
                         env={**os.environ, "PIP_NO_INDEX": "1"}, capture_output=True, timeout=40)
    assert run.returncode != 0
    assert b"taagent-missing-on-purpose" in run.stderr + run.stdout
    assert not (tmp_path / ".taagent-local/.venv/taagent-install.txt").exists()
    assert not (tmp_path / ".taagent-local/config/mcp_config.local.json").exists()
