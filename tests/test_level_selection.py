"""Independent reflected graph fixture, including shared pin IDs across function instances."""

import uuid

import pytest

from mcps.ue_blueprint_regression.level_selection import match_level_selection


GRAPH = "/Game/Park.Park:PersistentLevel.Park.EventGraph"
BP = "/Script/BlueprintGraph.K2Node_"
SUN = "/Script/Engine.DirectionalLight"
SCENE = "/Script/Engine.SceneComponent"
CLASS = "/Script/CoreUObject.Class"
QUERY = {"operation": "adjust_light", "target_class": SUN}


def guid(s):
    return uuid.uuid5(uuid.NAMESPACE_URL, s).hex.upper()


def fixture(*, start=-1, random=False, reset=False, key="E", event="Released", light=SUN, dynamic=False,
            direct=False, extra=False, modified=False, clip=False, orphan=False, raw_rotation=None,
            engine_event=False, intermediate=False, split=False):
    pins, nodes, links = {}, {}, []

    def node(name, kind, *properties):
        nodes[name] = (BP+kind, properties)
        pins[name] = []

    def link(src, out, dst, inp):
        links.append(((src, out), (dst, inp)))

    def pin(node, name, category, *, out=False, sub=None, default=None, fields_extra=()):
        pin_id = guid(name)  # UEdGraphPin IDs are node-qualified.
        fields = [f"PinId={pin_id}", f'PinName="{name}"', f'PinType.PinCategory="{category}"']
        if sub:
            fields.append(f'PinType.PinSubCategoryObject="{sub}"')
        if default is not None:
            fields.append(f'DefaultValue="{default}"')
        if out:
            fields.append('Direction="EGPD_Output"')
        if orphan and node == "SunArg" and name == "LightComponent":
            fields.append("bOrphanedPin=True")
        fields.extend(fields_extra)
        pins[node].append((name, fields))

    node("Input", "InputKey", f"InputKey={key}", f"bShift={modified}")
    pin("Input", event, "exec", out=True)
    node("Gate", "MultiGate")
    pin("Gate", "execute", "exec")
    pin("Gate", "Reset", "exec")
    pin("Gate", "Loop", "bool", default="true")
    pin("Gate", "StartIndex", "int", default=str(start))
    pin("Gate", "IsRandom", "bool", default=str(random))
    node("Sun", "Literal", f'ObjectRef="{light}\'Park:PersistentLevel.Tree_0\'"')
    pin("Sun", "literal", "object", out=True, sub=f"{CLASS}'{light}'")
    ref = f'(MemberParent="{CLASS}\'/Script/Engine.Light\'",MemberName="LightComponent")'
    node("SunArg", "VariableGet", "VariableReference="+ref)
    pin("SunArg", "self", "object", sub=f"{CLASS}'/Script/Engine.Light'")
    pin("SunArg", "LightComponent", "object", out=True, sub=f"{CLASS}'/Script/Engine.LightComponent'")
    link("Sun", "literal", "SunArg", "self")
    link("Input", event, "Gate", "execute")
    if reset:
        link("Input", event, "Gate", "Reset")
    for idx, name in enumerate(("Yellow", "Blue", "Green")):
        method = "SetIntensity" if extra and idx == 0 else "K2_SetWorldRotation"
        owner = "/Script/Engine.LightComponent" if method == "SetIntensity" else SCENE
        node(name, "CallFunction", f'FunctionReference=(MemberParent="{CLASS}\'{owner}\'",MemberName="{method}")')
        pin(name, "self", "object", sub=f"{CLASS}'{owner}'")
        pin(name, "execute", "exec")
        parts = ["NewRotation_Roll", "NewRotation_Pitch", "NewRotation_Yaw"]
        subpins = "SubPins=("+",".join(f"{name} {guid(p)}" for p in parts)+",)"
        pin(name, "NewRotation", "struct", sub="/Script/CoreUObject.ScriptStruct'/Script/CoreUObject.Rotator'",
            default=raw_rotation or f"{idx+1},12,3.5", fields_extra=[subpins] if split else [])
        if split:
            for p, value in zip(parts, [50,8,11]):
                pin(name, p, "real", default=str(value), fields_extra=[f"ParentPin={name} {guid('NewRotation')}"])
        pin("Gate", f"Out {idx}", "exec", out=True)
        link("SunArg", "LightComponent", name, "self")
        if direct and idx == 0:
            if engine_event:
                node("Origin", "Event", f'EventReference=(MemberParent="{CLASS}\'/Script/Engine.Actor\'",MemberName="ReceiveBeginPlay")')
                signal = "then"
            else:
                node("Origin", "InputKey", "InputKey=Q")
                signal = "Pressed"
            pin("Origin", signal, "exec", out=True)
            if intermediate:
                node("Check", "IfThenElse")
                pin("Check", "then", "exec", out=True)
                pin("Check", "execute", "exec")
                link("Origin", signal, "Check", "execute")
                link("Check", "then", name, "execute")
            else:
                link("Origin", signal, name, "execute")
        else:
            link("Gate", f"Out {idx}", name, "execute")
    if dynamic:
        node("FromRuntime", "VariableGet")
        pin("FromRuntime", "Value", "struct", out=True, sub="/Script/CoreUObject.ScriptStruct'/Script/CoreUObject.Rotator'")
        link("FromRuntime", "Value", "Blue", "NewRotation")
    result = []
    for n, (kind, props) in reversed(list(nodes.items())):
        result.append(f'Begin Object Class={kind} Name="{n}" ExportPath="{kind}\'{GRAPH}.{n}\'"')
        result.extend(["    NodeGuid="+guid(n), *["    "+p for p in props]])
        for name, fields in pins[n]:
            neighbors = [edge[1-i] for edge in links for i in (0, 1) if edge[i]==(n, name)]
            if neighbors and not (clip and (n, name) == ("SunArg", "self")):
                fields.append("LinkedTo=(" + "".join(f"{dst} {guid(pin)}," for dst, pin in neighbors)+")")
            result.append("    CustomProperties Pin ("+",".join(fields)+",)")
        result.append("End Object")
    return "\n".join(result)


def match(graph, **filters):
    return match_level_selection(graph, graph_path=GRAPH, **{**QUERY, **filters})


def test_literal_receiver_key_and_exact_cross_boundary_endpoints():
    graph = fixture()
    report = match(graph, key="E", event="Released", ordinal=2)
    assert report["status"] == "matched", report["reasons"]
    assert report["selection"] == [guid(n) for n in ("Input", "Gate", "Blue")]
    c, = report["candidates"]
    assert c["trigger"]["output_pin"] == "Out 1"
    assert c["target"]["actor_path"] == "/Game/Park.Park:PersistentLevel.Tree_0"
    assert c["rotation"]["pitch_yaw_roll"] == [2, 12, 3.5]
    assert len(c["exec_edges"]) == 2 and len(c["target"]["receiver_edges"]) == 2
    assert {(e["from"]["node"],e["to"]["node"],e["to"]["pin"]) for e in c["boundary_edges"]} == {
        ("Gate","Yellow","execute"), ("Gate","Green","execute"), ("SunArg","Blue","self")}
    all_paths = match(graph)
    assert all_paths["status"] == "ambiguous" and all_paths["selection"] == []
    assert [c["trigger"]["press_number"] for c in all_paths["candidates"]] == [1,2,3]
    assert match(graph, key="E", event="Pressed")["status"] == "not_found"


def test_order_follows_serialized_start_index_and_loop():
    graph = fixture(start=1)
    for ordinal, name in [(1,"Blue"),(2,"Green"),(3,"Yellow"),(4,"Blue")]:
        report = match(graph, ordinal=ordinal)
        assert report["selection"][-1] == guid(name)
    assert match(graph, ordinal=1, branch_index=0)["status"] == "not_found"
    assert match(fixture(random=True, start=2), ordinal=1)["selection"][-1] == guid("Green")
    assert match(fixture(random=True, start=2), ordinal=4)["selection"][-1] == guid("Green")
    assert match(fixture(random=True, start=-1), ordinal=1)["status"] == "unverified"
    assert match(fixture(reset=True), ordinal=1)["status"] == "unverified"
    assert match(fixture(modified=True), key="E", ordinal=1)["status"] == "not_found"


def test_runtime_rotator_and_other_light_operation_do_not_become_literal_rotation():
    dynamic = match(fixture(dynamic=True), ordinal=2)
    rotation = dynamic["candidates"][0]["rotation"]
    assert rotation["source"] == "dynamic" and rotation["pitch_yaw_roll"] == [None]*3
    assert rotation["dynamic_inputs"][0]["from"]["node"] == "FromRuntime"
    extra = match(fixture(extra=True), ordinal=1)
    assert extra["status"] == "unverified" and extra["selection"] == []
    assert extra["candidates"][0]["function"] == "SetIntensity"
    assert match(fixture(extra=True), operation="set_world_rotation", ordinal=1)["status"] == "not_found"


def test_different_key_direct_to_setter_is_retained_as_read_only_evidence():
    graph = fixture(direct=True)
    assert match(graph, key="E", ordinal=2)["status"] == "matched"
    direct = match(graph, key="Q", event="Pressed")
    assert direct["status"] == "unverified" and not direct["selection"]
    candidate, = direct["candidates"]
    assert candidate["trigger"]["key"] == "Q" and candidate["trigger"]["event"] == "Pressed"
    assert len(candidate["exec_edges"]) == 1 and candidate["rotation"]["source"] == "literal"


def test_partial_execution_path_records_conditional_or_native_lifecycle_origin():
    graph = fixture(direct=True, intermediate=True)
    candidate, = match(graph, key="Q")["candidates"]
    assert {e["from"]["node"] for e in candidate["exec_edges"]} == {"Check", "Origin"}
    assert candidate["trigger"]["via"][0]["name"] == "Check" and not candidate["selection"]
    graph = fixture(direct=True, engine_event=True)
    assert match(graph, key="Q")["status"] == "not_found"
    broadly = match(graph)
    assert any(c["trigger"].get("event") == "ReceiveBeginPlay" for c in broadly["candidates"])


def test_split_rotator_is_read_from_named_subpins_in_ue_rotator_order():
    result = match(fixture(split=True), ordinal=1)
    assert result["candidates"][0]["rotation"]["pitch_yaw_roll"] == [8,11,50]
    damaged = fixture(split=True).replace("ParentPin=Yellow", "ParentPin=Blue")
    assert match(damaged, ordinal=1)["status"] == "unverified"


@pytest.mark.parametrize("options", [{"orphan":True},{"clip":True},{"raw_rotation":"nan,1,2"}])
def test_missing_native_evidence_never_selects_nodes(options):
    report = match(fixture(**options), ordinal=1)
    assert report["status"] == "unverified" and report["selection"] == []


def test_point_light_with_a_directional_looking_node_name_does_not_match():
    report = match(fixture(light="/Script/Engine.PointLight").replace('SunArg','DirectionalLight'), ordinal=1)
    assert report["status"] == "not_found"
