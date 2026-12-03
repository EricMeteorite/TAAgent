import json
import struct

import pytest

from mcps.ue_pie_regression.oracle import evaluate_trace, package_path, validate_config


# A small protocol-7 fixture for an unrelated mount, map and component. The
# encoded world scales below are independent of the expectations in config().
FIELDS = {
    "Object": [("Id", "Q"), ("ClassId", "Q"), ("OuterId", "Q"), ("Name", "wide"), ("Path", "wide")],
    "Type": [("Id", "Q"), ("SuperId", "Q"), ("Path", "wide")],
    "World": [("Id", "Q"), ("PIEInstanceId", "i"), ("Type", "B"), ("IsSimulating", "B")],
    "RecordingInfo": [("WorldId", "Q"), ("Cycle", "Q"), ("FrameIndex", "I"), ("ElapsedTime", "d")],
    "ObjectTransform": [("Id", "Q"), ("Cycle", "Q"), ("RecordingTime", "d"), ("Transform", "vector")],
    "ObjectLifetimeEnd2": [("Id", "Q"), ("Cycle", "Q")],
}
CODES = {"Q": 3, "i": 18, "B": 0, "I": 2, "d": 67, "wide": 137, "vector": 195}


def packet(tid, body):
    return struct.pack("<HH", 4 + len(body), tid) + body


def fixture_bytes(events):
    types, records = bytearray(), bytearray()
    for uid, (kind, fields) in enumerate(FIELDS.items(), 16):
        auxiliary = any(fmt in ("wide", "vector") for _, fmt in fields)
        flags = 4 | (2 if auxiliary else 0)
        definition = bytearray(struct.pack("<HBBBB", uid, len(fields), flags, 6, len(kind)))
        offset = 0
        for name, fmt in fields:
            n = 0 if fmt in ("wide", "vector") else struct.calcsize("<" + fmt)
            definition.extend(struct.pack("<BxHHBB", 0, offset, n, CODES[fmt], len(name)))
            offset += n
        definition.extend(("Object" + kind + "".join(k for k, _ in fields)).encode("ascii"))
        types.extend(struct.pack("<HH", 0, len(definition)) + definition)
        for args in events.get(kind, []):
            assert len(args) == len(fields)
            records.extend(struct.pack("<H", uid * 2 + 1))
            payloads = []
            for i, ((_, fmt), value) in enumerate(zip(fields, args)):
                if fmt == "wide":
                    payloads.append((i, value.encode("utf-16-le")))
                elif fmt == "vector":
                    payloads.append((i, struct.pack("<12d", 0, 0, 0, 1, 10, 20, 30, 0, *value, 0)))
                else:
                    records.extend(struct.pack("<" + fmt, value))
            for i, value in payloads:
                records.extend(struct.pack("<I", len(value) << 13 | i << 8 | 2) + value)
            if auxiliary:
                records.append(6)
    return b"ECRT\x04\x07" + packet(0, types) + packet(2, records)


def sample():
    wp = "/Demo/Stages/UEDPIE_7_Garden.Garden"
    return {
        "Type": [(1, 0, "/Script/Engine.Actor"), (2, 1, "/Demo/Fixture.Toggle_C"),
                 (3, 0, "/Script/Engine.SceneComponent"), (4, 3, "/Script/Engine.StaticMeshComponent")],
        "World": [(10, 7, 3, 0)],
        "Object": [(10, 0, 0, "Garden", wp), (11, 0, 10, "PersistentLevel", wp + ":PersistentLevel"),
                   (12, 2, 11, "Flower_42", wp + ":PersistentLevel.Flower_42"),
                   (13, 4, 12, "Petals", wp + ":PersistentLevel.Flower_42.Petals"),
                   (14, 3, 12, "Root", wp + ":PersistentLevel.Flower_42.Root")],
        "RecordingInfo": [(10, 150, 1, .05), (10, 250, 8, .4)],
        "ObjectTransform": [(13, 100, 0., [3, 3, 3]), (14, 100, 0., [3, 1, 1])],
        "ObjectLifetimeEnd2": [(13, 300), (14, 300)],
    }


def config():
    return {"map": "/Demo/Stages/Garden", "cases": [
        {"id": "flower", "actor": "Flower_42", "component": "Petals", "expected_world_scale": [3, 3, 3],
         "input_root_component": "Root", "expected_actor_scale": [3, 1, 1]}
    ]}


def run(tmp_path, events=None, cfg=None, **kwargs):
    path = tmp_path / "session.utrace"
    path.write_bytes(fixture_bytes(sample() if events is None else events))
    return evaluate_trace(path, cfg or config(), **kwargs)


def test_reads_real_wire_values_during_the_selected_world(tmp_path):
    result = run(tmp_path)
    assert result["status"] == "pass", result["reasons"]
    assert result["world"]["pie_instance_id"] == 7
    case, = result["cases"]
    assert case["observed_actor_scale"] == [3, 1, 1]
    assert case["observed_world_scale"] == [3, 3, 3]
    assert case["measurement"]["sample_before_first_tick"]
    assert len(result["trace"]["sha256"]) == 64
    json.dumps(result, allow_nan=False)


def test_negative_expectation_fails_only_affected_case(tmp_path):
    cfg = config()
    cfg["cases"].append(dict(cfg["cases"][0], id="wrong-output", expected_world_scale=[3, 1, 1]))
    result = run(tmp_path, cfg=cfg)
    assert result["status"] == "fail"
    assert [c["status"] for c in result["cases"]] == ["pass", "fail"]
    assert result["cases"][1]["observed_world_scale"] == [3, 3, 3]


MATERIAL = "/Demo/Materials/Satin.Satin"
PETALS = "/Demo/Stages/UEDPIE_7_Garden.Garden:PersistentLevel.Flower_42.Petals"


def material_case(**fields):
    cfg = config()
    cfg["cases"][0].update(material_slot=0, **fields)
    return cfg


def observed_slot(**fields):
    return dict({"id": "flower", "actor": "Flower_42", "component": "Petals", "material_slot": 0,
                 "component_path": PETALS, "observed_material": PETALS + ".MID_54",
                 "observed_material_class": "MaterialInstanceDynamic", "observed_material_parent": MATERIAL,
                 "reasons": []}, **fields)


def test_observes_mid_and_parent_independently_of_expectation(tmp_path):
    cfg = material_case(expected_material_parent=MATERIAL)
    report = run(tmp_path, cfg=cfg, material_observations=[observed_slot()])
    assert report["status"] == "pass"
    case, = report["cases"]
    assert case["observed_material"] == PETALS + ".MID_54"
    assert case["observed_material_parent"] == MATERIAL
    cfg["cases"][0]["expected_material_parent"] = "/Demo/Other.Other"
    report = run(tmp_path, cfg=cfg, material_observations=[observed_slot()])
    assert report["status"] == "fail"
    assert report["cases"][0]["observed_world_scale"] == [3, 3, 3]
    diagnostic, = report["reasons"]
    assert "Flower_42.Petals slot 0" in diagnostic
    assert f"expected /Demo/Other.Other, observed {MATERIAL}" in diagnostic


def test_parent_asset_in_slot_is_not_an_instance(tmp_path):
    row = observed_slot(observed_material=MATERIAL, observed_material_class="Material", observed_material_parent=None)
    assert run(tmp_path, cfg=material_case(expected_material_parent=MATERIAL), material_observations=[row])["status"] == "fail"
    cfg = material_case(expected_material=MATERIAL)
    del cfg["cases"][0]["expected_world_scale"]
    events = sample()
    events["ObjectTransform"] = [events["ObjectTransform"][1]]  # only the input root publishes a transform
    assert run(tmp_path, cfg=cfg, events=events, material_observations=[row])["status"] == "pass"
    assert run(tmp_path, cfg=cfg, events=events, material_observations=[observed_slot()])["status"] == "fail"


@pytest.mark.parametrize("slots", [[], [observed_slot(), observed_slot()], [observed_slot(material_slot=1)],
                                  [observed_slot(component_path=PETALS.replace("UEDPIE_7_", ""))],
                                  [observed_slot(observed_material_parent=None)], [observed_slot(reasons=["ambiguous"])]])
def test_missing_or_unscoped_material_observation_is_unverified(tmp_path, slots):
    assert run(tmp_path, cfg=material_case(expected_material_parent=MATERIAL), material_observations=slots)["status"] == "unverified"


@pytest.mark.parametrize("fields", [{"material_slot": 0}, {"expected_material": MATERIAL},
                                    {"material_slot": False, "expected_material": MATERIAL},
                                    {"material_slot": 0, "expected_material": MATERIAL, "expected_material_parent": MATERIAL},
                                    {"material_slot": 0, "expected_material": "/Demo/Materials/Satin"}])
def test_material_config_rejects_ambiguous_or_incomplete_assertions(fields):
    cfg = config()
    cfg["cases"][0].update(fields)
    with pytest.raises(ValueError):
        validate_config(cfg)


def test_wrong_input_is_inconclusive_even_if_output_would_fail(tmp_path):
    cfg = config()
    cfg["cases"][0].update(expected_actor_scale=[1, 1, 1], expected_world_scale=[1, 1, 1])
    result = run(tmp_path, cfg=cfg)
    assert result["status"] == "unverified"
    assert result["cases"][0]["observed_actor_scale"] == [3, 1, 1]
    assert result["cases"][0]["observed_world_scale"] == [3, 3, 3]


@pytest.mark.parametrize("missing", ["RecordingInfo", "ObjectTransform", "ObjectLifetimeEnd2", "Type", "World"])
def test_missing_game_or_identity_evidence_is_unverified(tmp_path, missing):
    events = sample()
    del events[missing]
    assert run(tmp_path, events)["status"] == "unverified"


@pytest.mark.parametrize("cut", [1, 5, 40])
def test_partial_transport_does_not_pass(tmp_path, cut):
    trace = tmp_path / "cut.utrace"
    trace.write_bytes(fixture_bytes(sample())[:-cut])
    assert evaluate_trace(trace, config())["status"] == "unverified"


def test_missing_or_corrupt_records_do_not_pass(tmp_path):
    trace = tmp_path / "absent.utrace"
    assert evaluate_trace(trace, config())["status"] == "unverified"
    # A complete unrelated packet followed by a malformed LZ4 packet.
    trace.write_bytes(fixture_bytes(sample()) + packet(0x8002, b"\xff\x00\x08\x00\x00"))
    assert evaluate_trace(trace, config())["status"] == "unverified"


@pytest.mark.parametrize("duplicate", ["actor", "component", "world"])
def test_duplicate_matching_identity_is_unverified(tmp_path, duplicate):
    events = sample()
    if duplicate == "world":
        events["World"].append((20, 8, 3, 0))
        events["Object"].append((20, 0, 0, "Garden", "/Demo/Stages/UEDPIE_8_Garden.Garden"))
    else:
        index = 2 if duplicate == "actor" else 3
        events["Object"].append((20,) + events["Object"][index][1:])
    assert run(tmp_path, events)["status"] == "unverified"
    if duplicate == "world":
        cfg = dict(config(), pie_instance_id=7)
        assert run(tmp_path, events, cfg)["status"] == "pass"


def test_wrong_map_mode_or_component_name_does_not_match(tmp_path):
    cfg = config()
    cfg["map"] = "/Other/Stages/Garden"
    assert run(tmp_path, cfg=cfg)["status"] == "unverified"
    cfg = config()
    cfg["cases"][0]["component"] = "Petal"
    assert run(tmp_path, cfg=cfg)["status"] == "unverified"
    events = sample()
    events["World"] = [(10, 7, 3, 1)]  # SIE
    assert run(tmp_path, events)["status"] == "unverified"


def test_an_editor_component_with_matching_names_cannot_supply_the_pie_measurement(tmp_path):
    events = sample()
    editor = "/Demo/Stages/Garden.Garden"
    events["World"].append((40, -1, 2, 0))
    events["Object"].extend([(40, 0, 0, "Garden", editor),
                             (41, 2, 40, "Flower_42", editor + ":PersistentLevel.Flower_42"),
                             (42, 4, 41, "Petals", editor + ":PersistentLevel.Flower_42.Petals")])
    events["ObjectTransform"] = [(42, 100, 0., [3, 3, 3]), (14, 100, 0., [3, 1, 1])]
    events["ObjectLifetimeEnd2"].append((42, 300))
    result = run(tmp_path, events)
    assert result["status"] == "unverified"
    assert result["cases"][0]["observed_world_scale"] is None


def test_component_owner_can_be_above_an_intermediate_uobject(tmp_path):
    events = sample()
    nested = "/Demo/Stages/UEDPIE_7_Garden.Garden:PersistentLevel.Flower_42.Container"
    events["Object"].append((22, 0, 12, "Container", nested))
    events["Object"][3] = (13, 4, 22, "Petals", nested + ".Petals")
    result = run(tmp_path, events)
    assert result["status"] == "pass"
    assert result["cases"][0]["measurement"]["object_path"] == nested + ".Petals"


def test_read_at_last_game_tick_with_absolute_tolerance(tmp_path):
    events = sample()
    events["ObjectTransform"].extend([(13, 200, .2, [3, 3, 3.00001]), (13, 260, .4, [99, 99, 99])])
    r = run(tmp_path, events)
    assert r["status"] == "pass"
    assert r["cases"][0]["measurement"]["sample_cycle"] == 200
    assert run(tmp_path, events, dict(config(), tolerance=0))["status"] == "fail"


def test_log_status_cannot_turn_missing_or_failed_trace_green(tmp_path):
    assert run(tmp_path, log_result={"status": "fail", "reasons": ["Blueprint Runtime Error"]})["status"] == "fail"
    assert run(tmp_path, log_result={"status": "unverified"})["status"] == "unverified"
    assert run(tmp_path, log_result={"status": "pass", "play_world": "/Demo/Stages/UEDPIE_7_Other"})["status"] == "unverified"


def test_rejects_invalid_expectations_before_launch():
    cfg = config()
    with pytest.raises(ValueError, match="Duplicate"):
        validate_config(dict(cfg, cases=cfg["cases"] * 2))
    with pytest.raises(ValueError, match="tolerance"):
        validate_config(dict(cfg, tolerance=float("nan")))
    cfg["cases"][0].pop("expected_actor_scale")
    with pytest.raises(ValueError, match="together"):
        validate_config(cfg)


def test_package_path_accepts_world_object_suffix_and_mounts():
    assert package_path("/Demo/Maps/Garden.Garden") == "/Demo/Maps/Garden"
    assert package_path("/Demo/Maps/UEDPIE_3_Garden.Garden", pie_id=3) == "/Demo/Maps/Garden"
    for path in ("/Demo/Map name", '/Demo/M"ap', "/Demo/Bad\nFolder/Map", "/D.emo/Map", "/Demo/Map.Bad"):
        with pytest.raises(ValueError):
            package_path(path)
