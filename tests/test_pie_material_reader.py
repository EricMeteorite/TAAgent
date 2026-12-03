from mcps.ue_pie_regression.material_reader import material_capture_commands, read_material_slots


WORLD = "/Game/Maps/UEDPIE_0_Stage"
ACTOR = WORLD + ".Stage:PersistentLevel.Light_1"
COMPONENT = ACTOR + ".Skybox"
MID = ACTOR + ".RuntimeMaterial_0"
MESH = "/Game/Geometry/Sphere.Sphere"
MATERIAL = "/Game/Materials/Day.Day"
CASE = {"id": "sky", "actor": "Light_1", "component": "Skybox", "material_slot": 0}
START = f"LogWorld: Bringing World {WORLD}.Stage up for play (max tick rate 0)"
END = f"LogWorld: BeginTearingDown for {WORLD}"
OVERRIDE = "Cmd: GETALL StaticMeshComponent OverrideMaterials NAME=Skybox"
PARENT = "Cmd: GETALL MaterialInstanceDynamic Parent"


def read(tmp_path, lines, *, case=CASE, close=True):
    log = tmp_path / "session.log"
    lines = [*lines, *([END] if close else [])]
    log.write_text("".join("[2026.11.25-08.10.00:123][ 10]" + line + "\n" for line in lines),
                   encoding="utf-8")
    return read_material_slots(log, WORLD, [case])[0]


def test_commands_are_readonly_and_only_use_component_selectors():
    unsafe = dict(CASE, component='skybox,QUIT', expected_material='/Expected/Secret.Secret')
    commands = material_capture_commands([unsafe, CASE])
    assert commands and all(c.startswith("DEFER DEFER GETALL ") for c in commands.split(","))
    assert "NAME=" not in commands and "QUIT" not in commands and "Secret" not in commands
    assert material_capture_commands([{"id": "scale_only", "component": "Mesh"}]) == ""
    assert material_capture_commands([CASE, CASE]) == material_capture_commands([CASE])


def test_pie_slot_is_exact_runtime_object_linked_to_its_actual_direct_parent(tmp_path):
    editor = COMPONENT.replace("UEDPIE_0_", "")
    other_mid = MID.replace("UEDPIE_0_", "")
    lines = [START, OVERRIDE, f"0) StaticMeshComponent {editor}.OverrideMaterials =",
             f"\t0: /Script/Engine.MaterialInstanceDynamic'{other_mid}'",
             f"1) StaticMeshComponent {COMPONENT}.OverrideMaterials =",
             f"\t0: /Script/Engine.MaterialInstanceDynamic'{MID}'", PARENT,
             f"0) MaterialInstanceDynamic {other_mid}.Parent = /Script/Engine.Material'/Other/Wrong.Wrong'",
             f"1) MaterialInstanceDynamic {MID}.Parent = /Script/Engine.MaterialInstanceConstant'{MATERIAL}'"]
    row = read(tmp_path, lines)
    assert (row["component_path"], row["observed_material"], row["observed_material_parent"]) == (
        COMPONENT, MID, MATERIAL)
    assert (row["source"], row["observed_material_class"], row["parent_log_line"]) == (
        "OverrideMaterials", "MaterialInstanceDynamic", 9)
    assert not row["reasons"]
    missing_parent = read(tmp_path, lines[:-1])
    assert missing_parent["observed_material"] == MID
    assert missing_parent["observed_material_parent"] is None and missing_parent["parent_reason"]
    separate = read(tmp_path, [*lines[:6], "Cmd: Other", *lines[6:]])
    assert separate["observed_material"] == MID and separate["observed_material_parent"] is None


def test_no_live_component_or_incomplete_lifecycle_cannot_supply_an_assignment(tmp_path):
    header = f"0) StaticMeshComponent {COMPONENT}.OverrideMaterials ="
    live = [OVERRIDE, header, f"\t0: /Script/Engine.Material'{MATERIAL}'"]
    for lines, close in (([*live, START], True), ([START, END, *live], False),
                         ([START, *live], False), ([START, "Cmd: Unrelated", *live[1:]], True)):
        row = read(tmp_path, lines, close=close)
        assert row["observed_material"] is None and row["reasons"]


def test_static_mesh_fallback_uses_referenced_mesh_and_slot(tmp_path):
    lines = [START, OVERRIDE, f"0) StaticMeshComponent {COMPONENT}.OverrideMaterials =",
             "\t0: None", "Cmd: GETALL StaticMeshComponent StaticMesh NAME=Skybox",
             f"0) StaticMeshComponent {COMPONENT}.StaticMesh = /Script/Engine.StaticMesh'{MESH}'",
             OVERRIDE, f"0) StaticMeshComponent {COMPONENT}.OverrideMaterials =", "\t0: None",
             "Cmd: GETALL StaticMesh StaticMaterials", f"0) StaticMesh {MESH}.StaticMaterials =",
             '\t0: (MaterialInterface=None,MaterialSlotName="Unused")',
             f"""\t1: (MaterialInterface="/Script/Engine.Material'{MATERIAL}'",MaterialSlotName="Sky")"""]
    row = read(tmp_path, lines, case=dict(CASE, material_slot=1))
    assert (row["source"], row["static_mesh"], row["observed_material"]) == ("StaticMaterials", MESH, MATERIAL)
    assert not row["reasons"]
    bad = read(tmp_path, lines[:-2] + [lines[-1]], case=dict(CASE, material_slot=1))
    assert bad["observed_material"] is None and bad["reasons"]
    missing_repeat = read(tmp_path, lines[:6] + lines[9:], case=dict(CASE, material_slot=1))
    assert missing_repeat["observed_material"] is None and missing_repeat["reasons"]
    lost_tail = list(lines)
    lost_tail.insert(4, f"\t1: /Script/Engine.Material'{MATERIAL}'")
    assert read(tmp_path, lost_tail, case=dict(CASE, material_slot=1))["reasons"]
    malformed = [s + " unknown-array-syntax" if s.endswith("OverrideMaterials =") else s for s in lines]
    assert read(tmp_path, malformed, case=dict(CASE, material_slot=1))["reasons"]


def test_conflicting_repeated_observations_are_unverified(tmp_path):
    lines = [START, OVERRIDE, f"0) StaticMeshComponent {COMPONENT}.OverrideMaterials =",
             f"\t0: /Script/Engine.Material'{MATERIAL}'", OVERRIDE,
             f"0) StaticMeshComponent {COMPONENT}.OverrideMaterials =",
             "\t0: /Script/Engine.Material'/Game/Other.Other'"]
    assert read(tmp_path, lines)["reasons"]
