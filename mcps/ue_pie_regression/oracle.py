"""Compare observed PIE components against independent expectations."""

import math
from pathlib import Path

from .launch_options import disabled_plugin_switches
from .trace_reader import read_trace


def package_path(path, *, pie_id=None):
    """Map an Unreal package or world object path to its source map package."""
    if not isinstance(path, str) or not path.startswith("/") or ":" in path:
        raise ValueError("Expected an absolute Unreal map package or world object path")
    parent, _, leaf = path.rpartition("/")
    package, dot, obj = leaf.partition(".")
    # UE's INVALID_LONGPACKAGE_CHARACTERS in NameTypes.h. A NUL cannot be
    # represented in a process argument or an Unreal package name.
    invalid_chars = "\\:*?\"<>|' ,.&!~\n\r\t@#\0"
    if not parent or not package or "//" in path or any(c in invalid_chars for c in f"{parent}/{package}"):
        raise ValueError(f"Invalid map package {path!r}")
    prefix = f"UEDPIE_{pie_id}_"
    source = package.removeprefix(prefix) if pie_id is not None else package
    if not source:
        raise ValueError(f"Empty map package name in {path!r}")
    if dot and obj not in (source, package):
        raise ValueError(f"World object name does not match map package {path!r}")
    return f"{parent}/{source}"


def _number(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _vector(values):
    return isinstance(values, (list, tuple)) and len(values) == 3 and all(_number(n) for n in values)


def validate_config(config):
    """Raise ValueError before starting UE if a required expectation is invalid."""
    if not isinstance(config, dict):
        raise ValueError("Configuration must be an object")
    disabled_plugin_switches(config.get("disable_plugins", ()))
    package_path(config.get("map"))
    tolerance = config.get("tolerance", 1e-4)
    if not _number(tolerance) or tolerance < 0:
        raise ValueError("tolerance must be a finite nonnegative number")
    if "pie_instance_id" in config and (type(config["pie_instance_id"]) is not int or config["pie_instance_id"] < 0):
        raise ValueError("pie_instance_id must be a nonnegative integer")
    cases = config.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("At least one test case is required")
    ids = set()
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("Each case must be an object")
        for key in ("id", "actor", "component"):
            if not isinstance(case.get(key), str) or not case[key].strip():
                raise ValueError(f"Each case needs a nonempty {key}")
        if case["id"] in ids:
            raise ValueError(f"Duplicate case ID: {case['id']}")
        ids.add(case["id"])
        material_keys = [key for key in ("expected_material", "expected_material_parent") if key in case]
        if "material_slot" in case or material_keys:
            if len(material_keys) != 1 or type(case.get("material_slot")) is not int or case["material_slot"] < 0:
                raise ValueError(f"{case['id']}: supply a nonnegative material_slot and exactly one material expectation")
            path = case[material_keys[0]]
            package = package_path(path)
            if path != package + "." + package.rsplit("/", 1)[-1]:
                raise ValueError(f"{case['id']}: expected a full material asset path such as /Game/M_Flower.M_Flower")
        elif "expected_world_scale" not in case:
            raise ValueError(f"{case['id']}: expected_world_scale or a material assertion is required")
        if "expected_world_scale" in case and not _vector(case["expected_world_scale"]):
            raise ValueError(f"{case['id']}: expected_world_scale must contain three finite numbers")
        if "input_root_component" in case or "expected_actor_scale" in case:
            root = case.get("input_root_component")
            if not isinstance(root, str) or not root.strip() or not _vector(case.get("expected_actor_scale")):
                raise ValueError(f"{case['id']}: input_root_component and expected_actor_scale are required together")


def _ancestors(table, oid, parent_key):
    seen = set()
    while oid in table and oid not in seen:
        seen.add(oid)
        yield oid
        oid = table[oid].get(parent_key)


def _is_a(trace, obj, class_path):
    return any(trace.classes[cid].get("Path") == class_path
               for cid in _ancestors(trace.classes, obj["ClassId"], "SuperId"))


def _world(trace, config):
    wanted = package_path(config["map"])
    candidates = []
    for oid, w in trace.worlds.items():
        if w.get("Type") != 3 or w.get("IsSimulating") != 0:
            continue  # EWorldType::PIE, ordinary play rather than simulation
        instance = w.get("PIEInstanceId")
        if instance is None or instance < 0 or config.get("pie_instance_id", instance) != instance:
            continue
        path = trace.objects.get(oid, {}).get("Path")
        if not path:
            continue
        if package_path(path.partition(".")[0], pie_id=instance) == wanted:
            candidates.append((oid, instance, path))
    if len(candidates) != 1:
        raise ValueError(f"Expected one matching ordinary PIE world for {wanted}, found {len(candidates)}")
    oid, instance, path = candidates[0]
    ticks = [t for t in trace.ticks[oid] if t["FrameIndex"] > 0 and t["ElapsedTime"] > 0]
    if not ticks:
        raise ValueError(f"No completed game ticks for {path}")
    first = min(ticks, key=lambda t: t["Cycle"])
    last = max(ticks, key=lambda t: t["Cycle"])
    return {"id": oid, "path": path, "pie_instance_id": instance, "tick_count": len(ticks),
            "first_tick_cycle": first["Cycle"], "last_tick_cycle": last["Cycle"],
            "elapsed_seconds": last["ElapsedTime"]}


def _actor(trace, world_id, name):
    matches = [obj for obj in trace.objects.values()
               if obj.get("Name") == name
               and world_id in _ancestors(trace.objects, obj["OuterId"], "OuterId")
               and _is_a(trace, obj, "/Script/Engine.Actor")]
    if len(matches) != 1:
        raise ValueError(f"Expected one PIE actor named {name!r}, found {len(matches)}")
    return matches[0]


def _component(trace, actor, name, world):
    matches = []
    for obj in trace.objects.values():
        if obj.get("Name") != name or not _is_a(trace, obj, "/Script/Engine.SceneComponent"):
            continue
        chain = _ancestors(trace.objects, obj["OuterId"], "OuterId")
        owner = next((oid for oid in chain if _is_a(trace, trace.objects[oid], "/Script/Engine.Actor")), None)
        if owner == actor["Id"]:
            matches.append(obj)
    if len(matches) != 1:
        raise ValueError(f"Expected one owned scene component {name!r}, found {len(matches)}")
    obj = matches[0]
    # The trace has no footer. A lifetime-end record after the last ordinary
    # game tick also prevents a packet-aligned cut mid-play from yielding green.
    cutoff = world["last_tick_cycle"]
    end = trace.end_cycles.get(obj["Id"])
    if end is None or end < cutoff:
        raise ValueError(f"Component {name!r} has no lifetime evidence through the end of play")
    return obj


def _scale_measurement(trace, obj, world):
    name = obj["Name"]
    cutoff = world["last_tick_cycle"]
    samples = [s for s in trace.transforms[obj["Id"]] if s["Cycle"] <= cutoff]
    if not samples:
        raise ValueError(f"No world-transform sample for {name!r} at or before the last game tick")
    latest = max(samples, key=lambda s: s["Cycle"])
    scale = latest.get("world_scale")
    if not _vector(scale) or any(s.get("world_scale") != scale for s in samples if s["Cycle"] == latest["Cycle"]):
        raise ValueError(f"Invalid or ambiguous final world-scale sample for {name!r}")
    return {"object_id": obj["Id"], "object_path": obj["Path"], "world_scale": scale,
            "sample_cycle": latest["Cycle"], "sample_recording_seconds": latest["RecordingTime"],
            "sample_count_through_last_tick": len(samples),
            "sample_before_first_tick": latest["Cycle"] < world["first_tick_cycle"]}


def _equal(actual, expected, tolerance):
    return all(abs(measured - wanted) <= tolerance for measured, wanted in zip(actual, expected))


def _case_template(case):
    item = {"id": case["id"], "actor": case["actor"], "component": case["component"],
            "status": "unverified", "reasons": []}
    if "expected_world_scale" in case:
        item.update(expected_world_scale=list(case["expected_world_scale"]), observed_world_scale=None)
    if "material_slot" in case:
        key = "expected_material_parent" if "expected_material_parent" in case else "expected_material"
        item.update({key: case[key]}, material_slot=case["material_slot"], observed_material=None,
                    observed_material_parent=None, observed_material_class=None, material_status="unverified")
    if "input_root_component" in case:
        item.update(input_root_component=case["input_root_component"],
                    expected_actor_scale=list(case["expected_actor_scale"]), observed_actor_scale=None)
    return item


def _observe_material(result, obj, observations):
    matches = [row for row in observations if all(row.get(key) == result[key]
               for key in ("id", "actor", "component", "material_slot"))]
    if len(matches) != 1:
        raise ValueError(f"Expected one live PIE material-slot observation, found {len(matches)}")
    row = matches[0]
    result["material_measurement"] = row
    if row.get("reasons"):
        raise ValueError("Incomplete live material observation: " + "; ".join(row["reasons"]))
    if row.get("component_path") != obj["Path"]:
        raise ValueError("Material capture and Object trace identify different PIE components")
    material = row.get("observed_material")
    kind = row.get("observed_material_class")
    parent = row.get("observed_material_parent")
    if not isinstance(material, str) or not material.startswith("/") or not kind:
        raise ValueError("Missing live material object path or class")
    result.update(observed_material=material, observed_material_class=kind, observed_material_parent=parent)
    if "expected_material_parent" in result:
        is_mid = kind == "MaterialInstanceDynamic"
        if is_mid and not parent:
            raise ValueError(row.get("parent_reason") or "The observed MID has no verified direct parent")
        actual = parent if is_mid else f"{kind} {material} (not a MID)"
        expected = result["expected_material_parent"]
    else:
        actual, expected = material, result["expected_material"]
    result["material_status"] = "pass" if actual == expected else "fail"
    if actual != expected:
        assertion = "MID direct parent" if "expected_material_parent" in result else "assigned material"
        result["reasons"].append(
            f"{result['actor']}.{result['component']} slot {result['material_slot']} "
            f"({assertion}): expected {expected}, observed {actual}"
        )
    return result["material_status"]


def _observe_case(trace, result, world, tolerance, material_observations):
    actor = _actor(trace, world["id"], result["actor"])
    result["actor_path"] = actor["Path"]
    if "input_root_component" in result:
        try:
            root = _scale_measurement(trace, _component(trace, actor, result["input_root_component"], world), world)
            result.update(input_measurement=root, observed_actor_scale=root["world_scale"])
            if not _equal(root["world_scale"], result["expected_actor_scale"], tolerance):
                result["reasons"].append("Observed input scale differs from the configured test precondition")
        except (ValueError, KeyError) as exc:
            result["reasons"].append(str(exc))
    preconditions_met = not result["reasons"]
    target = _component(trace, actor, result["component"], world)
    states = []
    if "expected_world_scale" in result:
        try:
            measurement = _scale_measurement(trace, target, world)
            result.update(measurement=measurement, observed_world_scale=measurement["world_scale"])
            if _equal(measurement["world_scale"], result["expected_world_scale"], tolerance):
                states.append("pass")
            else:
                states.append("fail")
                result["reasons"].append("Observed component world scale differs from the expectation")
        except (ValueError, KeyError) as exc:
            states.append("unverified")
            result["reasons"].append(str(exc))
    if "material_slot" in result:
        try:
            states.append(_observe_material(result, target, material_observations))
        except (ValueError, KeyError) as exc:
            states.append("unverified")
            result["reasons"].append(str(exc))
    if preconditions_met:
        result["status"] = "fail" if "fail" in states else "unverified" if "unverified" in states else "pass"


def evaluate_trace(trace_path, config, *, log_result=None, material_observations=()):
    """Evaluate final traced scales and optional material snapshots from the live PIE session.

    A missing or ambiguous observation is unverified. A mismatched measurement
    is a failure only when the requested input preconditions were observed.
    input_root_component is the actual root component's object name supplied
    by the caller; Object trace records its world scale, not an Actor transform.
    """
    validate_config(config)
    if log_result is not None and (not isinstance(log_result, dict) or
                                   log_result.get("status") not in ("pass", "fail", "unverified")):
        raise ValueError("log_result must contain status pass, fail or unverified")
    cases = [_case_template(case) for case in config["cases"]]
    report = {"status": "unverified", "reasons": [], "world": None, "cases": cases,
              "trace": {"path": str(Path(trace_path))}}
    try:
        trace = read_trace(trace_path)
        report["trace"].update(sha256=trace.sha256, bytes=trace.size)
        world = _world(trace, config)
        report["world"] = world
        if log_result and log_result.get("play_world"):
            logged = package_path(log_result["play_world"], pie_id=world["pie_instance_id"])
            if logged != package_path(config["map"]):
                raise ValueError("PIE log and Object trace identify different map packages")
        for case in cases:
            try:
                _observe_case(trace, case, world, config.get("tolerance", 1e-4), material_observations)
            except (ValueError, KeyError) as exc:
                case["reasons"].append(str(exc))
    except (OSError, ValueError, KeyError) as exc:
        for case in cases:
            case["reasons"].append(str(exc))
    states = {case["status"] for case in cases}
    for case in cases:
        report["reasons"].extend(f"{case['id']}: {reason}" for reason in case["reasons"])
    if log_result:
        states.add(log_result["status"])
        if log_result["status"] != "pass":
            report["reasons"].extend(log_result.get("reasons") or [f"PIE log status: {log_result['status']}"])
    report["status"] = "fail" if "fail" in states else "unverified" if "unverified" in states else "pass"
    return report
