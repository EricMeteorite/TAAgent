"""Send one keyboard press to a run-owned Win64 editor playing in its viewport."""

import ctypes
from ctypes import wintypes as win
import math
import os
import re
import time


def virtual_key(key):
    """Accept UE's space key names and unmodified ASCII letters or digits."""
    if isinstance(key, str):
        if key.casefold() in ("space", "spacebar"):
            return 0x20
        if re.fullmatch("[a-zA-Z0-9]", key):
            return ord(key.upper())
    raise ValueError("Expected Space, SpaceBar, or one unmodified ASCII letter or digit")


def _dll(name):
    if os.name != "nt":
        raise OSError("PIE keyboard input requires Windows")
    return ctypes.WinDLL(name, use_last_error=True)


def qpc_time():
    """Return raw Win64 QueryPerformanceCounter ticks and frequency as used by UE Cycles64."""
    from .runner import _check, _win_function

    dll = _dll("kernel32")
    frequency, counter = ctypes.c_longlong(), ctypes.c_longlong()
    for api, value in (("QueryPerformanceFrequency", frequency), ("QueryPerformanceCounter", counter)):
        query = _win_function(dll, api, win.BOOL, ctypes.POINTER(ctypes.c_longlong))
        _check(query(ctypes.byref(value)))
    return counter.value, frequency.value


def _window_records(pid):
    from .runner import _check, _win_function

    dll = _dll("user32")
    callback = ctypes.WINFUNCTYPE(win.BOOL, win.HWND, win.LPARAM)
    window_pid = _win_function(dll, "GetWindowThreadProcessId", win.DWORD, win.HWND, ctypes.POINTER(win.DWORD))
    visible = _win_function(dll, "IsWindowVisible", win.BOOL, win.HWND)
    enabled = _win_function(dll, "IsWindowEnabled", win.BOOL, win.HWND)
    minimized = _win_function(dll, "IsIconic", win.BOOL, win.HWND)
    owner = _win_function(dll, "GetWindow", win.HWND, win.HWND, win.UINT)
    klass = _win_function(dll, "GetClassNameW", ctypes.c_int, win.HWND, win.LPWSTR, ctypes.c_int)
    title = _win_function(dll, "GetWindowTextW", ctypes.c_int, win.HWND, win.LPWSTR, ctypes.c_int)
    records = []

    @callback
    def collect(hwnd, _):
        actual = win.DWORD()
        window_pid(hwnd, ctypes.byref(actual))
        if actual.value == pid and visible(hwnd):
            name, caption = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(1024)
            klass(hwnd, name, len(name))
            title(hwnd, caption, len(caption))
            if name.value == "UnrealWindow":
                records.append({"pid": pid, "hwnd": hwnd, "title": caption.value,
                                "owned": bool(owner(hwnd, 4)),  # GW_OWNER
                                "available": bool(enabled(hwnd)) and not minimized(hwnd)})
        return True

    enum = _win_function(dll, "EnumWindows", win.BOOL, callback, win.LPARAM)
    _check(enum(collect, 0))
    return records


def identify_game_window(pid, project_name):
    """Resolve the embedded -pie viewport host after its PIE world has started.

    Caller owns the live editor process and verifies the matching map lifecycle.
    Stock -pie registers the game viewport in the project's main frame. Accept
    a separate stock Preview window if present. Never fall back to a random HWND.
    """
    if type(pid) is not int or pid <= 0 or not isinstance(project_name, str) or not project_name.strip():
        raise ValueError("Expected a run-owned PID and project name")
    windows = _window_records(pid)
    project = re.escape(project_name)
    preview = re.compile(rf"{project} Preview \[NetMode: [^\]]+\].*", re.I)
    main = re.compile(rf"{project}(?: \[[^\]]+\])? - (?:Unreal Editor|虚幻编辑器|虛幻編輯器)", re.I)
    candidates = [w for w in windows if preview.fullmatch(w["title"])]
    if not candidates:
        candidates = [w for w in windows if not w["owned"] and main.fullmatch(w["title"])]
    if len(candidates) != 1 or not candidates[0]["available"]:
        raise ValueError(f"Could not identify one enabled PIE viewport window on PID {pid}")
    return {k: candidates[0][k] for k in ("pid", "hwnd", "title")}


def _scan_code(vk):
    from .runner import _win_function

    mapper = _win_function(_dll("user32"), "MapVirtualKeyW", win.UINT, win.UINT, win.UINT)
    scan = mapper(vk, 0)  # MAPVK_VK_TO_VSC; the supported keys are nonextended.
    if not 0 < scan <= 0xff:
        raise ValueError("Could not map the game key to its Windows scan code")
    return scan


def _post(target, message, vk, flags):
    from .runner import _check, _win_function

    dll = _dll("user32")
    window_pid = _win_function(dll, "GetWindowThreadProcessId", win.DWORD, win.HWND, ctypes.POINTER(win.DWORD))
    actual = win.DWORD()
    if not window_pid(target["hwnd"], ctypes.byref(actual)) or actual.value != target["pid"]:
        raise ValueError("PIE window no longer belongs to the run-owned editor")
    post = _win_function(dll, "PostMessageW", win.BOOL, win.HWND, win.UINT, win.WPARAM, win.LPARAM)
    _check(post(target["hwnd"], message, vk, flags))


def send_game_key(pid, project_name, key, hold_seconds=0.12):
    """Queue one key down/up in the identified window. The game's response is verified separately."""
    vk = virtual_key(key)
    if type(hold_seconds) not in (int, float) or not math.isfinite(hold_seconds) or hold_seconds <= 0:
        raise ValueError("hold_seconds must be positive and finite")
    target = identify_game_window(pid, project_name)
    scan = _scan_code(vk)
    flags = 1 | (scan << 16)  # One initial press with no previous key state.
    down, frequency = qpc_time()
    _post(target, 0x0100, vk, flags)  # WM_KEYDOWN
    try:
        down_queued, _ = qpc_time()
        time.sleep(hold_seconds)
    finally:
        try:
            up, _ = qpc_time()
        finally:
            _post(target, 0x0101, vk, flags | 0xc0000000)  # WM_KEYUP, previous and transition bits set.
    up_queued, _ = qpc_time()
    return {**target, "key": key, "virtual_key": vk, "scan_code": scan,
            "down_cycle": down, "up_cycle": up, "qpc_frequency": frequency,
            "down_queued_cycle": down_queued, "up_queued_cycle": up_queued,
            "transport": "PostMessageW", "key_down_queued": True, "key_up_queued": True}
