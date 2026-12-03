import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from mcps.ue_pie_regression import runner


MAP = "/Game/Tests/ScaleProbe"
PLAY_WORLD = "/Game/Tests/UEDPIE_0_ScaleProbe"
START = f"LogWorld: Bringing World {PLAY_WORLD}.ScaleProbe up for play (max tick rate 0)\n"
END = (
    f"LogWorld: BeginTearingDown for {PLAY_WORLD}\n"
    "LogWorld: UWorld::CleanupWorld for ScaleProbe, bSessionEnded=true, bCleanupResources=true\n"
)


def test_log_reads_incrementally_matches_map_and_detects_final_unterminated_error(tmp_path):
    path = tmp_path / "session.log"
    evidence = runner.SessionLog(path, MAP, 0)
    path.write_bytes((START.replace("UEDPIE_0", "UEDPIE_2") + START[:20]).encode())
    evidence.update()
    assert evidence.world is None
    with path.open("ab") as stream:
        stream.write((START[20:] + END + "LogBlueprint: Error: [Compiler] Missing pin").encode())
    evidence.update()
    assert evidence.world == PLAY_WORLD
    assert evidence.cleanup and evidence.teardown
    assert evidence.blueprint_errors == []
    evidence.update(final=True)
    assert evidence.blueprint_errors == ["LogBlueprint: Error: [Compiler] Missing pin"]


def test_command_uses_stock_pie_and_private_paths_with_spaces(tmp_path):
    log = tmp_path / "run evidence" / "session.log"
    trace = log.with_suffix(".utrace")
    user = log.parent / "User"
    command = runner._command(tmp_path / "UnrealEditor.exe", tmp_path / "Project A.uproject", MAP, log, trace, user)
    assert " -pie " in command and "-trace=object" in command
    for name, path in [("abslog", log), ("tracefile", trace), ("UserDir", user)]:
        assert f'-{name}="{path}"' in command
    assert "-execcmds" not in command.lower()
    assert "-DisablePlugins=" not in command
    configured = runner._command(tmp_path / "UnrealEditor.exe", tmp_path / "Project A.uproject", MAP, log, trace, user,
                                 disable_plugins=["Extra_1", "Extra2"])
    assert configured == command + " -DisablePlugins=Extra_1,Extra2"


def test_sampling_waits_requested_time_before_stopping_its_editor(tmp_path, monkeypatch):
    log = tmp_path / "session.log"
    log.write_text(START, encoding="utf-8")
    clock = SimpleNamespace(now=0.0)
    process = SimpleNamespace(pid=1234, code=None)
    process.poll = lambda: process.code
    monkeypatch.setattr(runner.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(runner.time, "sleep", lambda seconds: setattr(clock, "now", clock.now + seconds))
    messages = []

    def send(pid, project, *, close=False):
        messages.append((pid, project, close, clock.now))
        if close:
            process.code = 0
        else:
            with log.open("a", encoding="utf-8") as stream:
                stream.write(END)
        return True

    monkeypatch.setattr(runner, "_window_message", send)
    evidence = runner.SessionLog(log, MAP, 0)
    reasons, elapsed = runner._sample(process, evidence, "Fixture", startup=10, duration=3.5, shutdown=5)
    assert not reasons
    assert elapsed >= 3.5
    assert [m[:3] for m in messages] == [(1234, "Fixture", False), (1234, "Fixture", True)]
    assert messages[0][3] >= 3.5 and evidence.cleanup


@pytest.fixture
def fixture_config(tmp_path):
    editor = tmp_path / "UnrealEditor.exe"
    project = tmp_path / "Fixture.uproject"
    editor.touch()
    project.write_text("{}", encoding="utf-8")
    return {
        "editor_exe": str(editor), "project": str(project), "map": MAP + ".ScaleProbe",
        "cases": [{"id": "sample", "actor": "Actor_1", "component": "Mesh", "expected_world_scale": [1, 2, 3]}],
    }


@pytest.mark.parametrize("names", ["Extra", None, [1], [""], ["Extra*"], ["two,three"], ["file.txt"],
                                   ["one -other"], ["two/three"]])
def test_invalid_plugin_names_rejected_before_editor_launch(tmp_path, monkeypatch, fixture_config, names):
    monkeypatch.setattr(runner, "_owned_editor", lambda *args: pytest.fail("editor launched"))
    fixture_config["disable_plugins"] = names
    report = runner.run_regression(fixture_config, tmp_path / "evidence")
    assert report["status"] == "unverified" and report["pid"] is None
    assert any("disable_plugins" in reason for reason in report["reasons"])


@pytest.mark.parametrize(
    ("final_log", "lifecycle", "trace_status", "status"),
    [
        (START + END, [], "pass", "pass"),
        ("LogAutomationTest: Error: Condition failed\n" + START + END +
         "LogOutputDevice: Error: Ensure condition failed: InRHITexture\n", [], "pass", "pass"),
        (START, [], "pass", "unverified"),
        (START + END, ["Timed out"], "fail", "unverified"),
        (START + END, [], "unverified", "unverified"),
        (START + END, [], "fail", "fail"),
        (START + END + "LogScript: Error: Blueprint Runtime Error: Script error\n", ["Timed out"], "unverified", "fail"),
    ],
)
def test_run_result_requires_both_lifecycle_and_trace(
    tmp_path, monkeypatch, fixture_config, final_log, lifecycle, trace_status, status
):
    monkeypatch.setattr(runner, "os", SimpleNamespace(name="nt"))
    issued = []

    @contextmanager
    def owned(command, editor):
        issued.append(command)
        yield SimpleNamespace(pid=42, poll=lambda: 0)

    def sample(process, evidence, *_args):
        assert evidence.map_path == MAP
        evidence.path.write_text(final_log, encoding="utf-8")
        return lifecycle.copy(), 5.0

    def evaluate(path, config, *, log_result):
        assert log_result["play_world"] == PLAY_WORLD
        return {"status": trace_status, "reasons": [], "cases": []}

    monkeypatch.setattr(runner, "_owned_editor", owned)
    monkeypatch.setattr(runner, "_sample", sample)
    monkeypatch.setattr(runner, "evaluate_trace", evaluate)
    output = tmp_path / "existing"
    output.mkdir()
    one, two = [runner.run_regression(fixture_config, output) for _ in range(2)]
    assert one["status"] == status
    assert one["map"] == MAP and MAP + ".ScaleProbe" not in issued[0]
    assert one["run_dir"] != two["run_dir"]
    assert json.loads(Path(one["result_path"]).read_text(encoding="utf-8")) == one
    if "LogAutomationTest" in final_log:
        assert one["log"]["engine_diagnostics"]["automation_test_error"]["by_phase"] == {"startup": 1}
        assert one["log"]["engine_diagnostics"]["ensure"]["by_phase"] == {"shutdown": 1}


def test_material_capture_uses_only_queries_and_joins_the_owned_log(tmp_path, monkeypatch, fixture_config):
    from mcps.ue_pie_regression import material_reader

    fixture_config["cases"][0].update(material_slot=3, expected_material="/Game/Secret.Secret")
    monkeypatch.setattr(runner, "os", SimpleNamespace(name="nt"))
    observed = [{"id": "sample", "reasons": ["no material in test log"]}]

    @contextmanager
    def owned(command, editor):
        assert '-ExecCmds="' in command and "GETALL" in command and "Secret" not in command
        yield SimpleNamespace(pid=9, poll=lambda: 0)

    def sample(_process, evidence, *_):
        evidence.path.write_text(START + END, encoding="utf-8")
        return [], 5.0

    def read(log, world, cases):
        assert world == PLAY_WORLD and log.read_text(encoding="utf-8") == START + END
        assert cases == [{"id": "sample", "actor": "Actor_1", "component": "Mesh", "material_slot": 3}]
        return observed

    def evaluate(trace, config, *, log_result, material_observations):
        assert trace.parent.joinpath("session.log").is_file() and log_result["status"] == "pass"
        assert material_observations is observed and config["cases"][0]["expected_material"] == "/Game/Secret.Secret"
        return {"status": "unverified", "reasons": ["missing slot"], "cases": []}

    monkeypatch.setattr(runner, "_owned_editor", owned)
    monkeypatch.setattr(runner, "_sample", sample)
    monkeypatch.setattr(material_reader, "read_material_slots", read)
    monkeypatch.setattr(runner, "evaluate_trace", evaluate)
    result = runner.run_regression(fixture_config, tmp_path / "capture")
    assert result["status"] == "unverified" and result["reasons"] == ["missing slot"]


def test_engine_diagnostics_count_incidents_and_keep_bounded_original_lines(tmp_path):
    path = tmp_path / "session.log"
    automation = "LogAutomationTest: Error: Condition failed"
    rhi = "LogOutputDevice: Error: Ensure condition failed: InRHITexture [File:D3D12RenderTarget.cpp]"
    path.write_text(
        (automation + "\n") * 5 + START + "LogTexture: Error: Sample error\n" + END +
        "LogOutputDevice: Error: === Handled ensure: ===\n" + rhi + "\n" +
        "LogOutputDevice: Error: [Callstack] UnrealEditor-Engine.dll!Function\n",
        encoding="utf-8",
    )
    evidence = runner.SessionLog(path, MAP, None)
    evidence.update(final=True)
    diagnostics = evidence.engine_diagnostics
    assert diagnostics["automation_test_error"]["count"] == 5
    assert len(diagnostics["automation_test_error"]["examples"]) == 3
    assert diagnostics["automation_test_error"]["examples"][0] == {
        "line": 1, "phase": "startup", "category": "LogAutomationTest", "text": automation,
    }
    assert diagnostics["other_engine_error"]["by_phase"] == {"pie": 1}
    assert diagnostics["ensure"]["count"] == 1 and diagnostics["ensure"]["examples"][0]["text"] == rhi
    assert diagnostics["ensure"]["examples"][0]["phase"] == "shutdown"
    assert not evidence.blueprint_errors and not evidence.fatals


def test_incomplete_shutdown_closes_only_owned_process(tmp_path, fixture_config, monkeypatch):
    monkeypatch.setattr(runner, "os", SimpleNamespace(name="nt"))
    sent = []
    process = SimpleNamespace(pid=777, code=None)
    process.poll = lambda: process.code

    @contextmanager
    def owned(command, editor):
        try:
            yield process
        finally:
            process.code = 1

    monkeypatch.setattr(runner, "_owned_editor", owned)
    monkeypatch.setattr(runner, "_sample", lambda *args: (["Startup timeout"], 0))
    monkeypatch.setattr(runner, "_window_message", lambda pid, name, close: sent.append((pid, name, close)) or False)
    result = runner.run_regression(fixture_config, tmp_path / "out")
    assert sent == [(777, "Fixture", True)]
    assert result["forced_cleanup"] and result["exit_code"] == 1 and result["status"] == "unverified"
