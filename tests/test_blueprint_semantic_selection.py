from uuid import NAMESPACE_URL, uuid5

import pytest

from mcps.ue_blueprint_regression.selection import match_selection


OWNER = "/Script/Engine.SceneComponent"


def guid(text):
    return uuid5(NAMESPACE_URL, text).hex.upper()


def group(tag, *, component="SM_Inverted_SkySphere", function="SetWorldScale3D", owner=OWNER,
          receiver="direct", parameter=None, dynamic_parameter=False, extra_input=False, self_member=True):
    """Object names deliberately have no relationship to function or variable names."""
    getter = tag + "_1"
    value = tag + "_2"
    consumer = tag + "_3"
    knot = tag + "_4"
    names = {getter: ("K2Node_VariableGet", [f'VariableReference=(MemberName="{component}",'
                                              f'bSelfContext={str(self_member)})']),
             value: ("K2Node_CallFunction", []),
             consumer: ("K2Node_CallFunction", [f'FunctionReference=(MemberName="{function}",'
                                                f'MemberParent="/Script/CoreUObject.Class\'{owner}\'")',
                                                "NodePosX=64", "NodePosY=-32"])}
    pins = {}

    def pin(node, name, category, direction, *, default=None):
        pins[node, name] = {"category": category, "direction": direction, "default": default, "links": []}

    def link(a, b):
        pins[a]["links"].append(b)
        pins[b]["links"].append(a)

    pin(getter, component, "object", "Output")
    pin(value, "Result", "struct", "Output")
    pin(consumer, "self", "object", "Input")
    pin(consumer, "Value", "struct", "Input")
    link((value, "Result"), (consumer, "Value"))
    if receiver in ("direct", "foreign"):
        link((getter, component), (consumer, "self"))
        if receiver == "foreign":
            names[getter] = ("K2Node_CallFunction", [])
    elif receiver == "knot":
        names[knot] = ("K2Node_Knot", [])
        pin(knot, "Input", "object", "Input")
        pin(knot, "Output", "object", "Output")
        link((getter, component), (knot, "Input"))
        link((knot, "Output"), (consumer, "self"))
    if parameter is not None:
        pin(consumer, "ParameterName", "name", "Input", default=parameter)
        if dynamic_parameter:
            pin(value, "Parameter", "name", "Output")
            link((value, "Parameter"), (consumer, "ParameterName"))
    if extra_input:
        pin(consumer, "Value_R", "real", "Input")
        pin(value, "Value_R", "real", "Output")
        link((value, "Value_R"), (consumer, "Value_R"))

    blocks = []
    for node, (kind, fields) in names.items():
        lines = [f'Begin Object Class=/Script/BlueprintGraph.{kind} Name="{node}"', *fields,
                 f'NodeGuid={guid(node)}']
        for (source, name), spec in pins.items():
            if source != node:
                continue
            values = [f'PinId={guid(node + "/" + name)}', f'PinName="{name}"',
                      f'Direction="EGPD_{spec["direction"]}"', f'PinType.PinCategory="{spec["category"]}"']
            if spec["default"] is not None:
                values.append(f'DefaultValue="{spec["default"]}"')
            refs = "".join(f"{other} {guid(other + '/' + p)}," for other, p in spec["links"])
            values.append(f"LinkedTo=({refs})")
            lines.append("CustomProperties Pin (" + ",".join(values) + ",)")
        blocks.append("\n".join([*lines, "End Object"]))
    return "\n".join(blocks) + "\n"


@pytest.mark.parametrize("tag", ["First", "EntirelyRenamed"])
def test_finds_unique_semantic_wires_and_native_guids_without_saved_node_ids(tag):
    graph = group(tag) + group("other", component="Hemisphere") + group("decoy", function="SetWorldScale3DExtra")
    result = match_selection(graph, function=("Unused", "setworldscale3d"), component=["Sphere", "球体"],
                             function_owner=OWNER)
    assert result["status"] == "matched"
    assert result["selection"] == [guid(tag + suffix) for suffix in ("_1", "_2", "_3")]
    candidate, = result["candidates"]
    assert candidate["component"] == "SM_Inverted_SkySphere"
    assert candidate["consumer"]["position"] == [64, -32]
    assert candidate["receiver_pin"]["name"] == "self"
    assert [wire["input_pin"]["name"] for wire in candidate["sources"]] == ["self", "Value"]
    assert match_selection(graph, function="SetWorldScale3D", component="SkySphere")["status"] == "matched"


def test_owner_is_authoritative_and_nested_decoy_reference_does_not_count():
    first = group("n", function="Different", owner="/Script/Other.Shadow").replace(
        "NodePosX=64", 'Begin Object Class=/Script/CoreUObject.Object Name="Inner"\n'
        'FunctionReference=(MemberName="SetWorldScale3D")\nEnd Object\nNodePosX=64')
    graph = first + group("s", owner="/Script/Other.Shadow")
    assert match_selection(graph, function="SetWorldScale3D", function_owner=OWNER)["status"] == "not_found"
    assert match_selection(graph, function="SetWorldScale")["status"] == "not_found"
    assert match_selection(graph, function="SetWorldScale3D", component="Sphere")["selection"][-1] == guid("s_3")


def test_literal_member_name_excludes_prefix_and_suffix_lookalikes():
    name = "SM_Inverted_Sphere"
    lookalikes = group("prefix", component="Other_" + name) + group("suffix", component=name + "_Backup")
    selectors = dict(function="SetWorldScale3D", component=name.lower(), component_exact=True)
    assert match_selection(lookalikes, **selectors)["status"] == "not_found"
    graph = lookalikes + group("exact", component=name)
    found = match_selection(graph, **selectors)
    assert found["status"] == "matched" and found["selection"][-1] == guid("exact_3")
    aliases = match_selection(graph, function="SetWorldScale3D", component="Sphere")
    assert aliases["status"] == "ambiguous" and len(aliases["candidates"]) == 3


def test_unhandled_invocation_subclass_cannot_turn_an_ambiguous_result_into_a_unique_match():
    other = group("other").replace('K2Node_CallFunction Name="other_3"', 'K2Node_Message Name="other_3"')
    graph = group("native") + other
    result = match_selection(graph, function="SetWorldScale3D", component="Sphere")
    assert result["status"] == "ambiguous"
    assert not result["candidates"][1]["supported"]


def test_layout_shape_never_breaks_a_semantic_tie_and_parameter_literals_can_disambiguate():
    func = "SetVectorParameterValue"
    graph = (group("x", function=func, component="DMI_Light", parameter="Light Color", extra_input=True)
             + group("y", function=func, component="DMI_Billboard", parameter="Color"))
    result = match_selection(graph, function=func)
    assert result["status"] == "ambiguous" and result["selection"] == []
    assert [c["supported"] for c in result["candidates"]] == [False, True]
    assert [(c["component"], next(p["default"] for p in c["parameters"] if p["name"] == "ParameterName"))
            for c in result["candidates"]] == [("DMI_Light", "Light Color"), ("DMI_Billboard", "Color")]
    assert match_selection(graph, function=func, parameter="COLOR")["selection"][-1] == guid("y_3")
    assert match_selection(graph, function=func, parameter="Light Color")["status"] == "unsupported"
    assert match_selection(graph, function=func, parameter="Col")["status"] == "not_found"


@pytest.mark.parametrize("case", [{"receiver": "foreign"}, {"self_member": False}])
def test_unproven_receiver_remains_a_candidate_and_cannot_be_selected(case):
    unknown = group("x", **case)
    result = match_selection(unknown, function="SetWorldScale3D", component="Sphere")
    assert result["status"] == "unsupported" and result["selection"] == []
    assert result["candidates"][0]["component"] is None and result["candidates"][0]["reason"]
    result = match_selection(unknown + group("y"), function="SetWorldScale3D", component="Sphere")
    assert result["status"] == "ambiguous" and result["selection"] == []


def test_reroute_evidence_identifies_member_but_three_nodes_cannot_include_the_getter():
    result = match_selection(group("n", receiver="knot"), function="SetWorldScale3D", component="Sphere")
    assert result["status"] == "unsupported"
    item, = result["candidates"]
    assert item["component"] == "SM_Inverted_SkySphere"
    assert [node["class"] for node in item["receiver_path"]] == ["K2Node_Knot", "K2Node_VariableGet"]


def test_dynamic_parameter_keeps_unknown_candidate_despite_cached_default():
    graph = group("x", function="SetScalarParameterValue", parameter="Other", dynamic_parameter=True)
    exact = group("y", function="SetScalarParameterValue", parameter="Color")
    result = match_selection(graph + exact, function="SetScalarParameterValue", parameter="Color")
    assert result["status"] == "ambiguous" and not result["selection"]
    unknown, supported = result["candidates"]
    assert not unknown["supported"] and "literal" in unknown["reason"] and supported["supported"]


def test_incomplete_graph_and_missing_identity_never_yield_a_partial_selection():
    intact = group("n")
    incomplete = intact.replace("LinkedTo=(n_3 ", "LinkedTo=(Unknown ")
    assert match_selection(incomplete, function="SetWorldScale3D")["status"] == "unsupported"
    zero = intact.replace(guid("n_2"), "0" * 32)
    assert match_selection(zero, function="SetWorldScale3D")["status"] == "unsupported"
    orphan = intact.replace('PinName="Result"', 'bOrphanedPin=True,PinName="Result"')
    assert match_selection(orphan, function="SetWorldScale3D")["status"] == "unsupported"
    assert match_selection(intact, function="SetWorldScale3D", receiver_pin="Value")["status"] == "unsupported"
    assert match_selection(intact)["status"] == "unsupported"
