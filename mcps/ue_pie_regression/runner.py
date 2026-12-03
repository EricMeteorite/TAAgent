"""Launch a dedicated Windows Unreal Editor and verify its ordinary PIE session."""

import ctypes
import json
import math
import os
import re
import subprocess
import tempfile
import time
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path

from . import material_reader
from .launch_options import disabled_plugin_switches
from .log_patterns import BP_ERROR
from .oracle import evaluate_trace, package_path, validate_config


BRING_UP = re.compile(r"LogWorld:\s+Bringing World (\S+) up for play", re.I)
TEARDOWN = re.compile(r"LogWorld:\s+BeginTearingDown for (\S+)", re.I)
CLEANUP = re.compile(r"LogWorld:\s+UWorld::CleanupWorld for (\S+?), bSessionEnded=true", re.I)
FATAL = re.compile(r"\b(?:Fatal error:|Unhandled Exception:|appError called:)", re.I)
ENGINE_ERROR = re.compile(r"\b(Log\w+):\s*(?:Error|Fatal):\s*(.*)$", re.I)


class SessionLog:
    def __init__(self, path, map_path, instance):
        self.path = path
        self.map_path = map_path
        self.instance = instance
        self.offset = 0
        self.partial = b""
        self.world = None
        self.teardown = False
        self.cleanup = False
        self.blueprint_errors = []
        self.fatals = []
        self.line_count = 0
        self.engine_diagnostics = {}

    def update(self, *, final=False):
        if not self.path.is_file():
            return
        with self.path.open("rb") as stream:
            stream.seek(self.offset)
            while block := stream.read(262144):
                self.offset += len(block)
                lines = (self.partial + block).split(b"\n")
                self.partial = lines.pop()
                for line in lines:
                    self._record(line)
        if final and self.partial:
            self._record(self.partial)
            self.partial = b""

    def _record(self, data):
        self.line_count += 1
        line = data.decode("utf-8-sig", errors="replace").rstrip("\r")
        if len(self.blueprint_errors) < 20 and BP_ERROR.search(line):
            self.blueprint_errors.append(line)
        if len(self.fatals) < 10 and FATAL.search(line):
            self.fatals.append(line)
        if entry := ENGINE_ERROR.search(line):
            self._diagnostic(entry[1], entry[2], line)
        if match := BRING_UP.search(line):
            package = match.group(1).split(".", 1)[0]
            folder, _, leaf = package.rpartition("/")
            prefix = re.fullmatch(r"UEDPIE_(\d+)_(.+)", leaf)
            if prefix and folder + "/" + prefix[2] == self.map_path:
                if self.instance is None or int(prefix[1]) == self.instance:
                    self.world = package
        if self.world:
            if match := TEARDOWN.search(line):
                if match[1].split(".", 1)[0] == self.world:
                    self.teardown = True
            if self.teardown and (match := CLEANUP.search(line)):
                if match[1].rsplit("/", 1)[-1] in {self.map_path.rsplit("/", 1)[-1], self.world.rsplit("/", 1)[-1]}:
                    self.cleanup = True

    def _diagnostic(self, category, message, line):
        if "ensure condition failed:" in message.casefold():
            kind = "ensure"
        elif category.casefold() == "logautomationtest":
            kind = "automation_test_error"
        elif not message or message.startswith(("[Callstack]", "Stack:", "=== Handled ensure:")):
            return  # UE repeats the same error prefix on stack frames and separators.
        elif BP_ERROR.search(line) or FATAL.search(line):
            return  # Reported separately as Blueprint/fatal errors.
        else:
            kind = "other_engine_error"
        phase = "shutdown" if self.teardown else ("pie" if self.world else "startup")
        group = self.engine_diagnostics.setdefault(kind, {"count": 0, "by_phase": {}, "examples": []})
        group["count"] += 1
        group["by_phase"][phase] = group["by_phase"].get(phase, 0) + 1
        if len(group["examples"]) < 3:
            group["examples"].append({"line": self.line_count, "phase": phase, "category": category, "text": line[:1600]})


def _duration(config, key, default, minimum):
    value = config.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < minimum:
        raise ValueError(f"{key} must be a finite number >= {minimum}")
    return float(value)


def _command(editor, project, map_path, log, trace, user_dir, *, disable_plugins=(), material_commands=""):
    # FParse::Value reads quoted switch VALUES, including paths with whitespace.
    args = subprocess.list2cmdline([str(editor), str(project), map_path])
    switches = [
        "-pie", "-NoSplash", "-NoLiveCoding", "-NoSourceControl", "-SkipCompile",
        "-trace=object", f'-tracefile="{trace}"', f'-abslog="{log}"', f'-UserDir="{user_dir}"',
        "-ForceLogFlush",
        "-ini:EditorPerProjectUserSettings:[/Script/UnrealEd.EditorLoadingSavingSettings]:bAutoSaveEnable=False",
        "-ini:EditorPerProjectUserSettings:[/Script/UnrealEd.EditorLoadingSavingSettings]:RestoreOpenAssetTabsOnRestart=NeverRestore",
    ]
    if material_commands:
        switches.append(f'-ExecCmds="{material_commands}"')
    return " ".join([args, *switches, *disabled_plugin_switches(disable_plugins)])


def _win_function(dll, name, result, *arguments):
    function = getattr(dll, name)
    function.argtypes = list(arguments)
    function.restype = result
    return function


def _check(value):
    if not value:
        raise ctypes.WinError(ctypes.get_last_error())
    return value


@contextmanager
def _owned_editor(command, editor):
    """Keep ownership by process handle. Closing the job cleans up run-owned children."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle, dword, wordsize = wintypes.HANDLE, wintypes.DWORD, ctypes.c_size_t

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("process_time", ctypes.c_longlong), ("job_time", ctypes.c_longlong),
            ("flags", dword), ("min_ws", wordsize), ("max_ws", wordsize),
            ("active_limit", dword), ("affinity", wordsize),
            ("priority_class", dword), ("scheduling_class", dword),
        ]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("basic", BasicLimits), ("io_counters", ctypes.c_ulonglong * 6),
            ("process_memory", wordsize), ("job_memory", wordsize),
            ("peak_process_memory", wordsize), ("peak_job_memory", wordsize),
        ]

    create = _win_function(k32, "CreateJobObjectW", handle, ctypes.c_void_p, wintypes.LPCWSTR)
    configure = _win_function(k32, "SetInformationJobObject", wintypes.BOOL, handle, ctypes.c_int, ctypes.c_void_p, dword)
    assign = _win_function(k32, "AssignProcessToJobObject", wintypes.BOOL, handle, handle)
    close = _win_function(k32, "CloseHandle", wintypes.BOOL, handle)
    job = _check(create(None, None))
    process = None
    try:
        limits = ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        _check(configure(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)))
        process = subprocess.Popen(
            command, executable=str(editor), cwd=str(editor.parent), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        _check(assign(job, int(process._handle)))
        yield process
    finally:
        close(job)
        if process is not None and process.poll() is None:
            # Also covers job assignment failure before the new editor entered the job.
            process.kill()
            process.wait(timeout=10)


def _window_message(pid, project_name, *, close=False):
    """Post to the dedicated editor's sole identified main window, without global input."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    hwnd_type = wintypes.HWND
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, hwnd_type, wintypes.LPARAM)
    enumerate_windows = _win_function(user32, "EnumWindows", wintypes.BOOL, callback, wintypes.LPARAM)
    window_pid = _win_function(user32, "GetWindowThreadProcessId", wintypes.DWORD, hwnd_type, ctypes.POINTER(wintypes.DWORD))
    visible = _win_function(user32, "IsWindowVisible", wintypes.BOOL, hwnd_type)
    owner = _win_function(user32, "GetWindow", hwnd_type, hwnd_type, wintypes.UINT)
    class_name = _win_function(user32, "GetClassNameW", ctypes.c_int, hwnd_type, wintypes.LPWSTR, ctypes.c_int)
    window_title = _win_function(user32, "GetWindowTextW", ctypes.c_int, hwnd_type, wintypes.LPWSTR, ctypes.c_int)
    post = _win_function(user32, "PostMessageW", wintypes.BOOL, hwnd_type, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    candidates = []

    @callback
    def collect(hwnd, _):
        actual_pid = wintypes.DWORD()
        window_pid(hwnd, ctypes.byref(actual_pid))
        if actual_pid.value == pid and visible(hwnd) and not owner(hwnd, 4):  # GW_OWNER
            klass = ctypes.create_unicode_buffer(256)
            title = ctypes.create_unicode_buffer(1024)
            class_name(hwnd, klass, len(klass))
            window_title(hwnd, title, len(title))
            if klass.value == "UnrealWindow" and title.value:
                candidates.append((hwnd, title.value))
        return True

    _check(enumerate_windows(collect, 0))
    named = [item for item in candidates if project_name.casefold() in item[1].casefold()]
    chosen = named or candidates
    if len(chosen) != 1:
        return False
    hwnd = chosen[0][0]
    actual_pid = wintypes.DWORD()
    window_pid(hwnd, ctypes.byref(actual_pid))
    if actual_pid.value != pid:
        return False
    if close:
        return bool(post(hwnd, 0x0010, 0, 0))  # WM_CLOSE
    return bool(post(hwnd, 0x0100, 0x1B, 0x00010001) and post(hwnd, 0x0101, 0x1B, 0xC0010001))


def _sample(process, evidence, project_name, startup, duration, shutdown, *, action=None):
    started_at = time.monotonic()
    deadline = started_at + startup
    while True:
        evidence.update()
        if process.poll() is not None:
            return ["Editor exited before sampling was complete"], 0.0
        if evidence.fatals:
            return ["Editor reported a fatal error"], 0.0
        if evidence.world:
            break
        if time.monotonic() >= deadline:
            return ["Timed out waiting for the requested PIE map"], 0.0
        time.sleep(0.25)

    sample_start = time.monotonic()
    sample_end = sample_start + duration
    while True:
        evidence.update()
        elapsed = time.monotonic() - sample_start
        if process.poll() is not None or evidence.teardown or evidence.fatals:
            return ["PIE ended or crashed during the sampling interval"], elapsed
        if action and elapsed >= action["warmup"]:
            action["mark"](process.pid, project_name)
            # Include the whole observation window even if editor readiness or
            # key release took longer than expected. Allow a tick past its end.
            sample_end = time.monotonic() + action["timeout"] + 1
            action = None
        remaining = sample_end - time.monotonic()
        if remaining <= 0 and action is None:
            break
        time.sleep(min(0.25, max(0.01, remaining)))

    until = time.monotonic() + shutdown
    # The stock Escape command ends the session in the game viewport. WM_CLOSE
    # also requests EndPlayMap during a normal editor shutdown.
    _window_message(process.pid, project_name)
    grace = min(until, time.monotonic() + min(4, shutdown / 3))
    while time.monotonic() < grace and process.poll() is None and not evidence.teardown:
        time.sleep(0.15)
        evidence.update()
    sent_close = False
    while process.poll() is None and time.monotonic() < until:
        if not sent_close:
            sent_close = _window_message(process.pid, project_name, close=True)
        time.sleep(0.25)
        evidence.update()
    if process.poll() is None:
        return ["Dedicated editor did not exit gracefully within the shutdown timeout"], elapsed
    return [], elapsed


def run_regression(config, output_dir, *, input_phase=None):
    """Run a saved project/map. Return a JSON-ready report and save result.json."""
    base = Path(output_dir).expanduser().resolve()
    base.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="pie-", dir=base))
    log, trace = run_dir / "session.log", run_dir / "session.utrace"
    report = {
        "status": "unverified", "reasons": [], "run_dir": str(run_dir),
        "log_path": str(log), "trace_path": str(trace), "result_path": str(run_dir / "result.json"),
        "pid": None, "exit_code": None,
    }
    evidence = None
    process = None
    reasons = []
    elapsed = 0.0
    material_cases = []
    try:
        action = None
        if input_phase is None:
            validate_config(config)
        else:
            from .interaction import make_action
            action = make_action(config, input_phase, report)
        startup = _duration(config, "startup_timeout_seconds", 240, 1)
        duration = _duration(config, "play_seconds", 5, 2)
        shutdown = _duration(config, "shutdown_timeout_seconds", 90, 1)
        editor = Path(config["editor_exe"]).expanduser().resolve(strict=True)
        project = Path(config["project"]).expanduser().resolve(strict=True)
        if not editor.is_file() or editor.name.lower() != "unrealeditor.exe":
            raise ValueError("editor_exe must refer to UnrealEditor.exe")
        if not project.is_file() or project.suffix.lower() != ".uproject":
            raise ValueError("project must refer to a saved .uproject")
        if os.name != "nt":
            raise ValueError("The external PIE runner currently requires Windows")
        package = package_path(config["map"])
        material_cases = [{key: case[key] for key in ("id", "actor", "component", "material_slot")}
                          for case in config.get("cases", []) if "material_slot" in case]
        material_commands = material_reader.material_capture_commands(material_cases)
        evidence = SessionLog(log, package, config.get("pie_instance_id"))
        command = _command(editor, project, package, log, trace, run_dir / "User",
                           disable_plugins=config.get("disable_plugins", ()), material_commands=material_commands)
        if action:
            command += (" -immersive -ini:EditorPerProjectUserSettings:"
                        "[/Script/UnrealEd.LevelEditorPlaySettings]:GameGetsMouseControl=True")
        report.update(project=str(project), map=package, editor_exe=str(editor), launch_mode="-pie")
        with _owned_editor(command, editor) as process:
            report["pid"] = process.pid
            try:
                if action:
                    reasons, elapsed = _sample(process, evidence, project.stem, startup,
                                               action["warmup"] + action["timeout"] + 1, shutdown, action=action)
                else:
                    reasons, elapsed = _sample(process, evidence, project.stem, startup, duration, shutdown)
            finally:
                if process.poll() is None:
                    # Early failures may occur before PIE is ready. Offer the newly
                    # launched editor a normal close before the job cleans it up.
                    if _window_message(process.pid, project.stem, close=True):
                        try:
                            process.wait(timeout=min(shutdown, 5))
                        except subprocess.TimeoutExpired:
                            pass
                    report["forced_cleanup"] = process.poll() is None
        report["exit_code"] = process.poll()
        if report["exit_code"] != 0:
            reasons.append("A clean exit from the dedicated editor was not observed")
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        reasons.append(str(exc))
    if evidence is not None:
        try:
            evidence.update(final=True)
        except OSError as exc:
            reasons.append(f"Could not read the complete editor log: {exc}")
        if not (evidence.world and evidence.teardown and evidence.cleanup):
            reasons.append("Requested PIE world startup, teardown and cleanup were not all observed")
        if evidence.fatals:
            reasons.append("Editor log contains a fatal error")
        if evidence.blueprint_errors:
            reasons.append("Editor log contains Blueprint compilation or runtime errors")
        status = "fail" if evidence.blueprint_errors else ("unverified" if reasons else "pass")
        log_result = {
            "status": status, "reasons": reasons, "play_world": evidence.world,
            "teardown": evidence.teardown, "cleanup": evidence.cleanup, "sample_seconds": elapsed,
            "blueprint_errors": evidence.blueprint_errors, "fatal_errors": evidence.fatals,
            "engine_diagnostics": evidence.engine_diagnostics,
        }
        report["log"] = log_result
        try:
            arguments = {}
            if material_cases and evidence.world:
                arguments["material_observations"] = material_reader.read_material_slots(log, evidence.world, material_cases)
            if input_phase is None:
                verdict = evaluate_trace(trace, config, log_result=log_result, **arguments)
            else:
                from .interaction import evaluate_input
                verdict = evaluate_input(trace, config, input_phase, report.get("input"), evidence.world)
            report.update(verdict)
        except (ValueError, OSError) as exc:
            report["reasons"] = reasons + [f"Trace could not be evaluated: {exc}"]
        if status != "pass":
            report["status"] = status
        report["reasons"] = list(dict.fromkeys([*reasons, *report.get("reasons", [])]))
    else:
        report["reasons"] = reasons
    Path(report["result_path"]).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report
