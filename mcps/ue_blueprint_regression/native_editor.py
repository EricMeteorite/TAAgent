"""Run internally constructed native console commands in an owned stock UE editor."""

import os
import subprocess
from pathlib import Path

from mcps.ue_pie_regression.launch_options import disabled_plugin_switches
from mcps.ue_pie_regression.oracle import package_path
from mcps.ue_pie_regression.runner import _owned_editor


def file_argument(path):
    """Quote a FILE value inside -ExecCmds using UE's native quote convention."""
    # ParseExecCommands converts single quotes to double quotes after splitting
    # commands. This keeps spaces and commas inside the same file argument.
    value = str(path)
    if any(c in value for c in "'\"|;\r\n\0"):
        raise ValueError(f"Path cannot be represented in a native UE command: {value!r}")
    return "'" + value + "'"


def execute(editor, project, map_path, commands, *, log, user_dir, timeout, disable_plugins=()) -> int:
    """Wait for one fresh Windows UE process, returning its PID upon clean exit."""
    if os.name != "nt":
        raise RuntimeError("Native editor execution requires Windows")
    editor = Path(editor).resolve(strict=True)
    project = Path(project).resolve(strict=True)
    if not editor.is_file() or editor.name.lower() != "unrealeditor.exe":
        raise ValueError("editor must refer to UnrealEditor.exe")
    if not project.is_file() or project.suffix.lower() != ".uproject":
        raise ValueError("project must refer to a staged .uproject file")
    if type(timeout) not in (int, float) or not 0 < timeout < float("inf"):
        raise ValueError("Editor timeout must be positive and finite")
    if not isinstance(commands, (list, tuple)) or not commands or any(
        not isinstance(cmd, str) or not cmd.strip() or any(c in cmd for c in '"\r\n\0') for cmd in commands
    ):
        raise ValueError("Expected a list of native editor commands with UE-style quoting")
    map_path = package_path(map_path)
    plugin_switches = disabled_plugin_switches(disable_plugins)
    log = Path(log).resolve()
    user_dir = Path(user_dir).resolve()
    log.parent.mkdir(parents=True, exist_ok=True)
    user_dir.mkdir(parents=True, exist_ok=True)
    exec_commands = ",".join([*commands, "QUIT_EDITOR"])
    cmd = " ".join([
        subprocess.list2cmdline([str(editor), str(project), map_path]),
        "-NoSplash -NoSound -NoLiveCoding -NoSourceControl -SkipCompile -unattended -nullrhi",
        "-NoRestoreOpenAssetTabs -ForceLogFlush",
        "-ini:EditorPerProjectUserSettings:[/Script/UnrealEd.EditorLoadingSavingSettings]:bAutoSaveEnable=False",
        *plugin_switches,
        f'-UserDir="{user_dir}"', f'-abslog="{log}"', f'-ExecCmds="{exec_commands}"',
    ])
    with _owned_editor(cmd, editor) as process:
        try:
            status = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"Native editor timed out after {timeout}s; see {log}") from exc
        if status:
            raise RuntimeError(f"Native editor exited with code {status}; see {log}")
        return process.pid
