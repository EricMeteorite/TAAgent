import pytest

from mcps.ue_pie_regression import game_input


def window(title="Fixture - Unreal Editor", hwnd=101, *, available=True, owned=False):
    return dict(pid=37, hwnd=hwnd, title=title, available=available, owned=owned)


def test_selects_only_this_project_viewport_or_its_unique_separate_preview(monkeypatch):
    records = [window("Fixture - 虚幻编辑器"), window("OtherFixture - Unreal Editor", 102)]
    monkeypatch.setattr(game_input, "_window_records", lambda pid: records if pid == 37 else [])
    assert game_input.identify_game_window(37, "Fixture")["hwnd"] == 101
    records.append(window("Fixture Preview [NetMode: Standalone 0] (64-bit/SM6)", 103, owned=True))
    assert game_input.identify_game_window(37, "Fixture")["hwnd"] == 103
    records[-1]["available"] = False
    with pytest.raises(ValueError):
        game_input.identify_game_window(37, "Fixture")
    with pytest.raises(ValueError):
        game_input.identify_game_window(38, "Fixture")


@pytest.mark.parametrize("records", [
    [], [window("AnotherFixture - Unreal Editor")], [window(owned=True)],
    [window(available=False)], [window(), window(hwnd=102)],
])
def test_unavailable_or_ambiguous_windows_get_no_input(monkeypatch, records):
    monkeypatch.setattr(game_input, "_window_records", lambda _: records)
    with pytest.raises(ValueError, match="one enabled"):
        game_input.send_game_key(37, "Fixture", "Space")


def test_one_down_one_release_with_scan_code_and_qpc(monkeypatch):
    target = {"pid": 37, "hwnd": 101, "title": "Fixture - Unreal Editor"}
    monkeypatch.setattr(game_input, "identify_game_window", lambda pid, name: target)
    monkeypatch.setattr(game_input, "_scan_code", lambda vk: 0x39)
    clock = iter([(1000, 10000), (1001, 10000), (2200, 10000), (2201, 10000)])
    monkeypatch.setattr(game_input, "qpc_time", lambda: next(clock))
    events = []
    monkeypatch.setattr(game_input, "_post", lambda dest, msg, vk, flags: events.append((dest, msg, vk, flags)))
    monkeypatch.setattr(game_input.time, "sleep", lambda duration: events.append(duration))
    evidence = game_input.send_game_key(37, "Fixture", "Space")
    assert events == [(target, 0x100, 0x20, 0x390001), 0.12, (target, 0x101, 0x20, 0xc0390001)]
    assert evidence["down_cycle"] == 1000 and evidence["up_cycle"] == 2200
    assert evidence["down_queued_cycle"] == 1001 and evidence["up_queued_cycle"] == 2201
    assert evidence["qpc_frequency"] == 10000 and evidence["key_up_queued"]


def test_release_when_wait_is_interrupted(monkeypatch):
    target = {"pid": 37, "hwnd": 101}
    monkeypatch.setattr(game_input, "identify_game_window", lambda *_: target)
    monkeypatch.setattr(game_input, "_scan_code", lambda _: 0x11)
    monkeypatch.setattr(game_input, "qpc_time", lambda: (234, 10000))
    messages = []
    monkeypatch.setattr(game_input, "_post", lambda dest, msg, vk, flags: messages.append((dest, msg, vk)))

    def interrupt(_):
        raise KeyboardInterrupt

    monkeypatch.setattr(game_input.time, "sleep", interrupt)
    with pytest.raises(KeyboardInterrupt):
        game_input.send_game_key(37, "Fixture", "w")
    assert messages == [(target, 0x100, ord("W")), (target, 0x101, ord("W"))]


@pytest.mark.parametrize("key", [None, "", "Esc", "Ctrl+S", "é"])
def test_rejects_unsupported_key(key):
    with pytest.raises(ValueError):
        game_input.virtual_key(key)
