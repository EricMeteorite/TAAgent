import pytest

from mcps.ue_blueprint_regression.level_intent import parse_level_request


ADJUST = {"operation": "adjust_light", "target_class": "/Script/Engine.DirectionalLight"}
ROTATE_LIGHT = {**ADJUST, "operation": "set_world_rotation"}


@pytest.mark.parametrize("request_text", [
    "找出第一次按空格调整方向光的那段。",
    "把第一次按空格调整方向光的那段排整齐",
    "请帮我定位关卡蓝图里首次按下 SpaceBar 键调整定向光的节点",
    "找出空格键按下第一次触发时调整方向光的那段",
])
def test_first_press_keeps_the_activation_ordinal(request_text):
    assert parse_level_request(request_text) == {**ADJUST, "ordinal": 1, "key": "SpaceBar", "event": "Pressed"}


def test_broad_light_adjustment_invents_no_key_order_or_specific_rotation():
    assert parse_level_request("找出调整方向光的那段。") == ADJUST
    assert parse_level_request("找出旋转方向光的那段。") == ROTATE_LIGHT
    assert parse_level_request("找出设置世界旋转的那段。") == {"operation": "set_world_rotation"}


@pytest.mark.parametrize(("request_text", "expected"), [
    ("查找松开 W 键后给定向光设置世界旋转的那段", {**ROTATE_LIGHT, "key": "W", "event": "Released"}),
    ("查找第二次释放空格键时旋转方向光的节点", {**ROTATE_LIGHT, "ordinal": 2, "key": "SpaceBar", "event": "Released"}),
    ("按下回车后走第一路设置旋转", {"operation": "set_world_rotation", "key": "Enter", "event": "Pressed", "branch_index": 0}),
    ("找出按 2 键走 MultiGate 的 Out 3 分支调整方向光的那段", {**ADJUST, "key": "Two", "event": "Pressed", "branch_index": 3}),
    ("查找 MultiGate 的 Out 0 设置方向光的旋转", {**ROTATE_LIGHT, "branch_index": 0}),
    ("找出第三个分支设置世界旋转的那段", {"operation": "set_world_rotation", "branch_index": 2}),
    ("找出第一次按空格，走 Out 2 调整方向光的那段", {**ADJUST, "key": "SpaceBar", "event": "Pressed", "ordinal": 1, "branch_index": 2}),
])
def test_trigger_and_named_output_constraints(request_text, expected):
    assert parse_level_request(request_text) == expected


@pytest.mark.parametrize("request_text", [
    "", None, "不要找第一次按空格调整方向光的那段", "按空格或回车调整方向光", "第二次或第三次按空格调整方向光",
    "找出随机按几次空格调整方向光的那段", "长按空格五秒调整方向光", "按空格两次调整方向光",
    "第一次调整方向光的那段", "按下 W 保存关卡然后调整方向光", "找出按 Ctrl+W 调整方向光的那段",
    "第一次按空格调整方向光的亮度", "把第一次按空格调整方向光的那段删除", "找出按空格把方向光转到 15 度的那段",
    "调整指定点光源的角度", "找出第二十分钟按空格调整方向光", "找出 Out -1 调整方向光",
    "找出加载其他地图后按下空格调整方向光", "找出第一次按空格第二次触发调整方向光",
])
def test_unsupported_or_ambiguous_words_cannot_broaden_the_search(request_text):
    with pytest.raises(ValueError):
        parse_level_request(request_text)
