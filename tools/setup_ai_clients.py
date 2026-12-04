"""Connect an installed TAAgent to local AI clients in the current Windows profile."""

import argparse
import asyncio
import codecs
import json
import os
from pathlib import Path
import sys
import tempfile
import traceback

import tomlkit

if __package__:
    from . import client_json
else:
    import client_json


ROOT = Path(__file__).resolve().parents[1]
MARKER = "TAAGENT_CLIENT_SETUP"
NAMES = {"unreal-render": "taagent-unreal", "renderdoc": "taagent-renderdoc"}


def clients(user, roaming, local, codex):
    """Use per-user profiles clients have created. Never register in a UE project."""
    targets = []
    if codex.is_dir():
        targets.append(("Codex", codex / "config.toml", "mcp_servers"))
    if (user / ".cursor").is_dir() or (roaming / "Cursor").is_dir():
        targets.append(("Cursor", user / ".cursor/mcp.json", "mcpServers"))
    claude_profiles = [roaming / "Claude", *(local / "Packages").glob("Claude_*/LocalCache/Roaming/Claude")]
    for directory in claude_profiles:
        if directory.is_dir():
            targets.append(("Claude Desktop", directory / "claude_desktop_config.json", "mcpServers"))
    if (user / ".claude.json").is_file():
        targets.append(("Claude Code", user / ".claude.json", "mcpServers"))
    for edition in ("Code", "Code - Insiders"):
        profile = roaming / edition / "User"
        if profile.is_dir():
            targets.append(("VS Code" if edition == "Code" else "VS Code Insiders", profile / "mcp.json", "servers"))
    if (user / ".gemini").is_dir():
        targets.append(("Gemini CLI", user / ".gemini/settings.json", "mcpServers"))
    codebuddy = [user / ".codebuddy/.mcp.json", user / ".codebuddy/mcp.json", user / ".codebuddy.json"]
    if codebuddy[0].parent.is_dir() or codebuddy[-1].is_file():
        targets.append(("CodeBuddy CLI", next((p for p in codebuddy if p.is_file()), codebuddy[0]), "mcpServers"))
    return targets


def _same_launch(existing, wanted, root, service):
    if not isinstance(existing, dict):
        return False
    # Recognize hand-configured entries that already launch this checkout.
    if existing.get("command") == wanted["command"] and existing.get("args") == wanted["args"]:
        env = existing.get("env", {})
        return isinstance(env, dict) and all(env.get(k) == v for k, v in wanted.get("env", {}).items())
    args = existing.get("args", [])
    wrapper = "start_unreal_mcp.ps1" if service == "unreal-render" else "start_renderdoc_mcp.ps1"
    return (isinstance(args, list) and len(args) >= 2 and all(isinstance(v, str) for v in args)
            and isinstance(existing.get("command"), str) and args[-2].lower() == "-file"
            and Path(args[-1]) == root / "tools" / wrapper
            and Path(existing.get("command", "")).name.lower() in {"powershell", "powershell.exe"})


def _replace_file(path, previous, replacement):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(replacement)
        except BaseException:
            stream.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        if (path.read_bytes() if path.exists() else None) != previous:
            raise ValueError("客户端刚刚修改了配置，请再双击一次")
        if previous is not None and os.name == "nt":
            # ReplaceFileW retains the original ACL on client files which may also contain account settings.
            import ctypes
            replace = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
            replace.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
                                ctypes.c_ulong, ctypes.c_void_p, ctypes.c_void_p]
            if not replace(str(path), str(tmp), None, 0, None, None):
                raise ctypes.WinError(ctypes.get_last_error())
        else:
            os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def configure(path, section, specs, root, remove=False, *, strict_json=False):
    previous = path.read_bytes() if path.exists() else None
    if remove and (not previous or MARKER.encode() not in previous):
        return
    is_toml = section == "mcp_servers"
    source = previous.decode("utf-8-sig") if previous is not None else ("" if is_toml else "{}\n")
    if strict_json:
        json.loads(source)
    document = tomlkit.parse(source) if is_toml else client_json.load(source)
    if not isinstance(document, dict) or not isinstance(document.get(section, {}), dict):
        raise ValueError("已有配置中的 MCP 服务列表格式无法识别")
    servers = document.get(section, {})
    changed = False
    for service, name in NAMES.items():
        old = servers.get(name)
        environment = old.get("env", {}) if isinstance(old, dict) else {}
        owned = isinstance(environment, dict) and environment.get(MARKER) == "1"
        if remove:
            if not owned or Path(environment.get("TAAGENT_ROOT", "")) != root:
                continue
            value = None
        else:
            spec = specs[service]
            if name in servers and not owned:
                raise ValueError(f"{name} 已由其他配置使用")
            if not owned and any(_same_launch(entry, spec, root, service) for entry in servers.values()):
                continue
            value = {**(old or {}), **spec, "env": {**environment, **spec["env"], MARKER: "1"}}
            if section == "servers":
                value["type"] = "stdio"
            if is_toml and service == "unreal-render":
                value.setdefault("tool_timeout_sec", 1800)
            if old == value:
                continue
        if is_toml:
            if section not in document:
                document.add(section, tomlkit.table())
            servers = document[section]
            if value is None:
                del servers[name]
            else:
                servers[name] = value
        else:
            source = client_json.edit(source, section, name, value)
            servers = client_json.load(source)[section]
        changed = True
    if changed:
        new_text = tomlkit.dumps(document) if is_toml else source
        if is_toml:
            tomlkit.parse(new_text)
        bom = codecs.BOM_UTF8 if previous and previous.startswith(codecs.BOM_UTF8) else b""
        _replace_file(path, previous, bom + new_text.encode("utf-8"))


async def verify_services(specs, work, log):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    for service, tool in (("unreal-render", "find_niagara_effects"), ("renderdoc", "get_capture_status")):
        params = StdioServerParameters(**specs[service], cwd=work)
        async with stdio_client(params, errlog=log) as streams, ClientSession(*streams) as session:
            await session.initialize()
            names = {entry.name for entry in (await session.list_tools()).tools}
            if tool not in names:
                raise RuntimeError(f"{service} 缺少预期工具 {tool}")
            if service == "unreal-render":
                sample = work / "Sample"
                (sample / "Content").mkdir(parents=True)
                project = sample / "Sample.uproject"
                project.write_text('{"FileVersion":3}', encoding="utf-8")
                reply = await session.call_tool(tool, {
                    "project": str(project), "query": "安装自检", "output_dir": str(work / "reports"),
                })
                payload = reply.model_dump(by_alias=True)
                if payload.get("isError") or json.loads(payload["content"][0]["text"])["status"] != "no_match":
                    raise RuntimeError("测试项目的 Niagara 查询没有返回预期结果")
        print(f"[TAAgent] 已验证 {service}。", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["connect", "remove"])
    args = parser.parse_args()
    config = ROOT / ".taagent-local/config/mcp_config.local.json"
    remove = args.action == "remove"
    specs = {} if remove else json.loads(config.read_text(encoding="utf-8-sig"))["mcpServers"]
    if not remove:
        log_path = ROOT / ".taagent-local/logs/install-mcp.log"
        with log_path.open("w", encoding="utf-8") as log, tempfile.TemporaryDirectory(prefix="taagent-check-") as tmp:
            try:
                asyncio.run(asyncio.wait_for(verify_services(specs, Path(tmp), log), timeout=90))
            except Exception:
                traceback.print_exc(file=log)
                print(f"MCP 自检未通过，详情见 {log_path}。", file=sys.stderr)
                return 1
        print(f"其他支持本地 MCP 的 AI 可以导入 {config}。使用 servers 格式的客户端选同目录的 mcp_config.servers.json。")
    user = Path.home()
    targets = clients(user, Path(os.environ["APPDATA"]), Path(os.environ["LOCALAPPDATA"]),
                      Path(os.environ.get("CODEX_HOME") or user / ".codex"))
    failures = 0
    for label, path, section in targets:
        try:
            configure(path, section, specs, ROOT, remove, strict_json=label in {"Claude Desktop", "Claude Code"})
            print(f"{label} 已处理本安装的连接。" if remove else f"{label} 已配置。")
        except (OSError, ValueError, TypeError, tomlkit.exceptions.TOMLKitError) as exc:
            print(f"{label} 配置失败（{path}）：{exc}", file=sys.stderr)
            failures += 1
    if not remove and not targets:
        print("工具自检通过。尚未识别到已打开过的 AI 客户端。打开客户端后再运行安装，或导入通用配置。")
        return 2
    if not remove:
        print("已配置的客户端请完全退出后重新打开。如客户端询问是否启用 TAAgent，请按其提示操作。")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
