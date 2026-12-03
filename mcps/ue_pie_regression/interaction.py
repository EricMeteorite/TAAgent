"""Compare one keyboard action with the same observation window in a fresh PIE run."""

import json
import math
import tempfile
from pathlib import Path

from . import game_input
from .launch_options import disabled_plugin_switches
from .oracle import _actor, _component, _world, package_path
from .trace_reader import read_trace


def _number(value):
    return type(value) in (float, int) and math.isfinite(value)


def validate_interaction(config):
    package_path(config["map"])
    disabled_plugin_switches(config.get("disable_plugins", ()))
    spec = config["interaction"]
    if not isinstance(spec, dict) or "cases" in config:
        raise ValueError("Provide an interaction object for the paired input test")
    for key in ("actor", "component", "key"):
        if not isinstance(spec.get(key), str) or not spec[key].strip():
            raise ValueError(f"Missing interaction {key}")
    game_input.virtual_key(spec["key"])
    field = spec.get("property")
    if field not in ("world_location", "world_scale", "world_rotation"):
        raise ValueError("Select world_location, world_scale or world_rotation")
    if field == "world_rotation":
        if "axis" in spec:
            raise ValueError("Rotation uses the angular distance between two unit quaternions")
    elif spec.get("axis") not in ("x", "y", "z"):
        raise ValueError("Select x, y or z for a vector observation")
    delta = spec.get("delta")
    if field == "world_rotation":
        if "delta" in spec:
            raise ValueError("For rotation, specify initial_rotator and target_rotator in UE degrees")
        start = _quaternion(spec.get("initial_rotator"))
        target = _quaternion(spec.get("target_rotator"))
        delta = _distance(start, target, True)
    elif not _number(delta) or delta == 0:
        raise ValueError("Expected a nonzero signed vector delta")
    tolerance = spec.get("initial_tolerance", 0.01)
    if not _number(tolerance) or not 0 <= tolerance < abs(delta)/2:
        raise ValueError("initial_tolerance must be less than half the expected change")
    for key, default, minimum in (("warmup_seconds", 4, 1), ("timeout_seconds", 3, 0.1), ("hold_seconds", 0.12, 0.01)):
        value = spec.get(key, default)
        if not _number(value) or value < minimum:
            raise ValueError(f"{key} must be finite and at least {minimum}")
    if spec.get("hold_seconds", 0.12) > spec.get("timeout_seconds", 3):
        raise ValueError("Key hold must fit within the observation window")


def make_action(config, phase, report):
    validate_interaction(config)
    if phase not in ("press", "skip"):
        raise ValueError("Unknown input phase")
    spec = config["interaction"]

    def mark(pid, project):
        if phase == "press":
            mark = game_input.send_game_key(pid, project, spec["key"], spec.get("hold_seconds", 0.12))
            anchor = mark["down_cycle"]
        else:
            mark = game_input.identify_game_window(pid, project)
            anchor, mark["qpc_frequency"] = game_input.qpc_time()
        report["input"] = {**mark, "phase": phase, "anchor_cycle": anchor}

    return {"warmup": spec.get("warmup_seconds", 4), "timeout": spec.get("timeout_seconds", 3), "mark": mark}


def _quaternion(rotator):
    if not isinstance(rotator, list) or len(rotator) != 3 or not all(_number(v) for v in rotator):
        raise ValueError("Expected [pitch, yaw, roll] in degrees")
    pitch, yaw, roll = [math.radians(v)/2 for v in rotator]
    sp, sy, sr = map(math.sin, (pitch, yaw, roll))
    cp, cy, cr = map(math.cos, (pitch, yaw, roll))
    return [cr*sp*sy-sr*cp*cy, -cr*sp*cy-sr*cp*sy, cr*cp*sy-sr*sp*cy, cr*cp*cy+sr*sp*sy]


def _distance(a, b, rotation):
    if rotation:
        dot = sum(x * y for x, y in zip(a, b)) / math.sqrt(sum(x*x for x in a) * sum(y*y for y in b))
        return math.degrees(2 * math.acos(min(1.0, abs(dot))))
    return max(abs(x-y) for x, y in zip(a, b))


def _rotator(quaternion):
    """UE FQuat4d::Rotator convention in degrees, ordered pitch, yaw, roll."""
    norm = math.sqrt(sum(v*v for v in quaternion))
    x, y, z, w = (v/norm for v in quaternion)
    sin_pitch = 2 * (z*x - w*y)
    if abs(sin_pitch) > 0.999999:
        sign = math.copysign(1, sin_pitch)
        yaw = math.remainder(sign * 2 * math.degrees(math.atan2(x, w)), 360)
        return [sign * 90, yaw, 0.]
    return [math.degrees(math.asin(sin_pitch)),
            math.degrees(math.atan2(2*(w*z + x*y), 1 - 2*(y*y + z*z))),
            math.degrees(math.atan2(-2*(w*x + y*z), 1 - 2*(x*x + y*y)))]


def _observe(trace, world, spec, event):
    actor = _actor(trace, world["id"], spec["actor"])
    target = _component(trace, actor, spec["component"], world)
    field = spec["property"]
    rotation = field == "world_rotation"
    tolerance = spec.get("initial_tolerance", 0.01)
    anchor, frequency = event["anchor_cycle"], event["qpc_frequency"]
    end = anchor + round(spec.get("timeout_seconds", 3) * frequency)
    warm = anchor - round(0.5 * frequency)
    ticks = [t["Cycle"] for t in trace.ticks[world["id"]] if t["FrameIndex"] > 0 and t["ElapsedTime"] > 0]
    if (not world["first_tick_cycle"] <= warm < anchor < end <= world["last_tick_cycle"]
            or not any(warm <= t < anchor for t in ticks) or sum(anchor < t <= end for t in ticks) < 2):
        raise ValueError("PIE ticks do not cover the baseline and the full timed observation")
    series = {}
    for sample in trace.transforms[target["Id"]]:
        cycle = sample["Cycle"]
        if cycle > end:
            continue
        value = sample.get(field)
        if (not isinstance(value, (tuple, list)) or len(value) != (4 if rotation else 3)
                or not all(_number(x) for x in value)
                or (rotation and abs(sum(x*x for x in value) - 1) > 1e-4)):
            raise ValueError(f"Invalid {field} sample")
        if cycle in series and series[cycle] != value:
            raise ValueError("Conflicting transform samples at the same cycle")
        series[cycle] = value
    pre = [t for t in series if t <= warm]
    if not pre:
        raise ValueError("No measured component transform before the stable baseline interval")
    reference = series[max(pre)]
    initial_cycle = max(t for t in series if t < anchor)
    initial = series[initial_cycle]
    if any(_distance(reference, v, rotation) > tolerance for t, v in series.items() if warm <= t < anchor):
        raise ValueError("Component was already changing before the action marker")
    if anchor in series:
        raise ValueError("Input order and transform order coincide at clock resolution")
    if rotation:
        if _distance(initial, _quaternion(spec["initial_rotator"]), True) > tolerance:
            raise ValueError("Measured initial orientation differs from the configured initial rotator")
        target_value = _quaternion(spec["target_rotator"])
        expected = _distance(initial, target_value, True)
    else:
        expected = spec["delta"]
    best = 0.
    largest_excursion = 0.
    first = None
    changed = None
    final = initial
    count = 0
    for t in sorted(t for t in series if anchor < t <= end):
        final = series[t]
        if rotation:
            delta = _distance(initial, final, True)
        else:
            i = "xyz".index(spec["axis"])
            delta = final[i] - initial[i]
        count += 1
        if changed is None and abs(delta) > tolerance:
            changed = {"cycle": t, "value": final, "seconds": (t-anchor)/frequency}
        largest_excursion = max(largest_excursion, abs(delta))
        if delta * math.copysign(1, expected) > best * math.copysign(1, expected):
            best = delta
        reached = _distance(final, target_value, True) <= tolerance if rotation else delta / expected >= 1
        if first is None and reached:
            first = {"cycle": t, "value": final, "delta": delta, "seconds": (t-anchor)/frequency}
    observation = {"component_path": target["Path"], "property": field, "initial_value": initial, "final_value": final,
                   "initial_sample_cycle": initial_cycle, "deadline_cycle": end, "expected_delta": expected,
                   "greatest_delta_in_requested_direction": best, "first_hit": first, "post_transform_events": count,
                   "first_change": changed, "largest_excursion": largest_excursion,
                   "observation_ticks": sum(anchor < t <= end for t in ticks)}
    if rotation:
        observation.update(initial_rotator=_rotator(initial), final_rotator=_rotator(final),
                           target_rotator=spec["target_rotator"], final_target_error_degrees=_distance(final, target_value, True))
    return observation


def evaluate_input(trace_path, config, phase, event, logged_world):
    if not event or event.get("phase") != phase:
        raise ValueError("Missing measured input or control marker")
    trace = read_trace(trace_path)
    world = _world(trace, config)
    if world["path"].split(".")[0] != logged_world:
        raise ValueError("The trace and editor log identify different PIE worlds")
    result = _observe(trace, world, config["interaction"], event)
    hit = result["first_hit"] is not None
    stayed_initial = result["largest_excursion"] <= config["interaction"].get("initial_tolerance", 0.01)
    okay = hit if phase == "press" else not hit and stayed_initial
    reason = "Response target was not reached after key-down" if phase == "press" else "Control changed without the key"
    if not okay and phase == "press" and "final_rotator" in result:
        motion = "changed" if result["first_change"] else "did not change"
        actual = ", ".join(f"{angle:.4g}" for angle in result["final_rotator"])
        spec = config["interaction"]
        reason = (f"{spec['actor']}.{spec['component']} {motion} after {spec['key']} "
                  f"(expected rotation {spec['target_rotator']}, observed [{actual}] degrees at the end of the observation)")
    return {"status": "pass" if okay else "fail", "reasons": [] if okay else [reason], "observation": result,
            "world": world, "trace": {"path": str(trace_path), "sha256": trace.sha256, "bytes": trace.size}}


def compare_input_pairs(before, after, spec):
    """Compare measured responses from two independent press/control pairs."""
    if any(pair.get("status") not in ("pass", "fail") for pair in (before, after)):
        return {"status": "unverified", "reasons": ["Both input pairs need verified runtime observations"]}
    rotation = spec["property"] == "world_rotation"
    tolerance = spec.get("initial_tolerance", 0.01)
    rows, reasons = {}, []
    initial_mismatch = False
    for phase in ("press", "skip"):
        observations = []
        for pair in (before, after):
            run = pair["runs"].get(phase, {})
            observation = run.get("observation")
            if not observation or run.get("log", {}).get("status") != "pass":
                return {"status": "unverified", "reasons": [f"Missing {phase} observation or verified PIE lifecycle"]}
            observations.append(observation)
        a, b = observations
        row = {"before": a, "after": b, "initial_difference": _distance(a["initial_value"], b["initial_value"], rotation),
               "final_difference": _distance(a["final_value"], b["final_value"], rotation)}
        rows[phase] = row
        if row["initial_difference"] > tolerance:
            reasons.append(f"{phase}: initial values differ between layout runs")
            initial_mismatch = True
        if row["final_difference"] > tolerance:
            reasons.append(f"{phase}: final values differ between layout runs")
        if bool(a["first_hit"]) != bool(b["first_hit"]):
            reasons.append(f"{phase}: the two runs did not both produce the same target response")
        if phase == "skip" and (a["largest_excursion"] <= tolerance) != (b["largest_excursion"] <= tolerance):
            reasons.append("skip: stability during the no-key observation changed")
    return {"status": "unverified" if initial_mismatch else "fail" if reasons else "pass",
            "phases": rows, "reasons": reasons}


def run_pie_input_comparison(config_path: str, output_dir: str | None = None) -> dict:
    """Stage two project copies and compare one real game key against a no-key control using timed Object trace."""
    path = Path(config_path).expanduser().resolve()
    config = json.loads(path.read_text(encoding="utf-8-sig"))
    config["project"] = str((path.parent / config["project"]).resolve(strict=True))
    config["editor_exe"] = str((path.parent / config["editor_exe"]).resolve(strict=True))
    output = (path.parent / output_dir).resolve() if output_dir else Path(tempfile.gettempdir()).resolve()
    return run_input_pair(config, output)


def run_input_pair(config, output):
    from mcps.ue_blueprint_regression.copy_project import stage_project
    from .runner import run_regression

    validate_interaction(config)
    source = Path(config["project"]).resolve(strict=True)
    output = Path(output).resolve()
    if output.is_relative_to(source.parent):
        raise ValueError("Choose an output directory outside the saved project")
    output.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="pie-input-", dir=output))
    result = {"status": "unverified", "source_project": str(source), "interaction": config["interaction"], "runs": {},
              "result_path": str(work/"result.json"), "reasons": []}
    try:
        # Make independent initial states before either run can save generated data.
        projects = {phase: stage_project(source, work/phase) for phase in ("press", "skip")}
        for phase, project in projects.items():
            run = run_regression({**config, "project": str(project)}, work/(phase+"-evidence"), input_phase=phase)
            result["runs"][phase] = run
            result["reasons"].extend(f"{phase}: {msg}" for msg in run["reasons"])
        press, skip = result["runs"]["press"], result["runs"]["skip"]
        if all("observation" in run and run.get("log", {}).get("status") == "pass" for run in (press, skip)):
            spec = config["interaction"]
            distance = _distance(press["observation"]["initial_value"], skip["observation"]["initial_value"],
                                 spec["property"] == "world_rotation")
            result["initial_difference"] = distance
            if distance > spec.get("initial_tolerance", 0.01):
                result["reasons"].append("Initial component transforms differ between the press and control runs")
            else:
                states = [press["status"], skip["status"]]
                result["status"] = "fail" if "fail" in states else "pass" if states == ["pass", "pass"] else "unverified"
        elif any(run.get("log", {}).get("blueprint_errors") for run in (press, skip)):
            result["status"] = "fail"
    except (OSError, ValueError, KeyError, TypeError) as exc:
        result["reasons"].append(str(exc))
    Path(result["result_path"]).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result
