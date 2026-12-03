import pytest

from mcps.ue_blueprint_regression.selection_intent import parse_selection_request


ASSET = "/Game/Lights/BP_LightActor"


def test_natural_request_resolves_to_reflection_terms_without_node_ids():
    assert parse_selection_request("把 BP_LightActor 里给球体设置世界缩放的那段排整齐", blueprint=ASSET) == {
        "component": "Sphere", "function": "SetWorldScale3D", "function_owner": "/Script/Engine.SceneComponent",
    }


def test_can_narrow_a_parameter_and_graph_without_changing_literal():
    query = "把 BP_LightActor 的构造脚本里给 DMI_Billboard 设置名为「Color」的向量参数的那段排整齐。"
    assert parse_selection_request(query, blueprint=ASSET) == {
        "graph": "UserConstructionScript", "component": "DMI_Billboard", "component_exact": True, "parameter": "Color",
        "function": "SetVectorParameterValue", "function_owner": "/Script/Engine.MaterialInstanceDynamic",
    }


def test_broad_request_does_not_invent_a_receiver_or_graph():
    result = parse_selection_request("整理设置颜色参数的节点", blueprint=ASSET)
    assert set(result) == {"function", "function_owner"}
    assert result["function"] == "SetVectorParameterValue"


@pytest.mark.parametrize("request_text", [
    "把 BP_LightActor 构造脚本里给球体设世界缩放的那段排整齐",
    "整理构造图里设置球体的世界缩放的节点",
])
def test_equivalent_scope_and_receiver_phrasing(request_text):
    query = parse_selection_request(request_text, blueprint=ASSET)
    assert (query["graph"], query["component"], query["function"]) == ("UserConstructionScript", "Sphere", "SetWorldScale3D")


@pytest.mark.parametrize("query", [
    "把 BP_Other 里给球体设置世界缩放的那段排整齐",
    "把 BP_LightActor 里除了球体以外设置世界缩放的那段排整齐",
    "给球体设置世界缩放，然后把灯光删掉",
    "设置名为「Color”的向量参数", "整理设置世界缩放的第二个节点",
    "", "把 BP_LightActor 删除", "MySetMaterial",
])
def test_unrecognised_qualifiers_cannot_broaden_a_request(query):
    with pytest.raises(ValueError):
        parse_selection_request(query, blueprint=ASSET)
