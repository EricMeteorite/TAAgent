import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "ue_blueprint_layout.py"
with patch.object(sys, "path", [str(SCRIPT.parent), *sys.path]):
    from ue_blueprint_layout import parse_graph, plan_layout
NAMES = (
    "K2Node_VariableGet_91", "K2Node_VariableGet_7",
    "K2Node_CallFunction_12", "K2Node_CallFunction_65",
)
POSITIONS = [(-768, 160), (-304, -352), (320, 224), (1280, 512)]
SIZES = [(208, 64), (144, 80), (256, 176), (224, 112)]


def guid(label):
    return uuid5(NAMESPACE_URL, label).hex.upper()


def pin(node, key, *, label, category="real", output=False, link=None):
    fields = [f"PinId={guid(node + key)}", f'PinName="{label}"']
    if output:
        fields.append('Direction="EGPD_Output"')
    fields.append(f'PinType.PinCategory="{category}"')
    if link:
        other, other_key = link
        fields.append(f"LinkedTo=({other} {guid(other + other_key)},)")
    return "   CustomProperties Pin (" + ",".join(fields) + ",)"


def graph_blocks(names=NAMES, positions=POSITIONS):
    first, second, consumer, outside = names
    pins = [
        [pin(first, "value", label="Strength", output=True, link=(consumer, "strength"))],
        [pin(second, "value", label="Radius", output=True, link=(consumer, "radius"))],
        [
            pin(consumer, "exec", label="execute", category="exec", link=(outside, "then")),
            pin(consumer, "then", label="then", category="exec", output=True),
            pin(consumer, "strength", label="Strength", link=(first, "value")),
            pin(consumer, "radius", label="Radius", link=(second, "value")),
        ],
        [pin(outside, "then", label="then", category="exec", output=True,
             link=(consumer, "exec"))],
    ]
    blocks = []
    for name, (x, y), node_pins in zip(names, positions, pins):
        class_name = name.rsplit("_", 1)[0]
        blocks.append("\n".join([
            f'Begin Object Class=/Script/BlueprintGraph.{class_name} Name="{name}"',
            f"   NodePosX={x}", f"   NodePosY={y}", f"   NodeGuid={guid(name)}",
            *node_pins, "End Object",
        ]))
    return blocks


def plan(names=NAMES, positions=POSITIONS, selection=None):
    graph = parse_graph("\n".join(graph_blocks(names, positions)))
    chosen = selection if selection is not None else names[:3]
    return plan_layout(graph, chosen, sizes=dict(zip(names, SIZES)))


@pytest.mark.parametrize("names", [
    NAMES,
    ("K2Node_VariableGet_4", "K2Node_VariableGet_12345",
     "K2Node_CallFunction_830", "K2Node_CallFunction_3"),
])
def test_resolves_roles_from_data_pins_with_unordered_names_or_guids(names):
    first, second, consumer, outside = names
    result = plan(names, selection=[guid(second), consumer, guid(first)])
    assert result["consumer"] == consumer
    assert result["sources"] == [first, second]
    moves = {move["name"]: move for move in result["moves"]}
    assert set(moves) == {first, second, consumer}
    assert outside not in moves
    first_x, first_y = moves[first]["to"]
    second_x, second_y = moves[second]["to"]
    consumer_x, _ = moves[consumer]["to"]
    assert max(first_x + SIZES[0][0], second_x + SIZES[1][0]) < consumer_x
    assert first_y + SIZES[0][1] <= second_y
    for i, name in enumerate(names[:3]):
        assert moves[name]["guid"].upper() == guid(name)
        assert moves[name]["from"] == list(POSITIONS[i])
        assert moves[name]["delta"] == [
            target - start for target, start in zip(moves[name]["to"], POSITIONS[i])
        ]


def test_an_execution_link_does_not_supply_a_missing_data_input():
    _, second, consumer, outside = NAMES
    with pytest.raises(ValueError):
        plan(selection=[outside, second, consumer])


@pytest.mark.parametrize("indices", [(0, 2), (0, 1, 2, 3), (0, 1, 1)])
def test_rejects_a_selection_other_than_three_distinct_nodes(indices):
    with pytest.raises(ValueError):
        plan(selection=[NAMES[i] for i in indices])


def test_avoids_an_existing_node_and_is_idempotent():
    initial = plan()
    positions = list(POSITIONS)
    obstacle = next(move["to"] for move in initial["moves"] if move["name"] == NAMES[0])
    positions[3] = obstacle
    corrected = plan(positions=positions)
    ox, oy = obstacle
    ow, oh = SIZES[3]
    for move in corrected["moves"]:
        i = NAMES.index(move["name"])
        assert i < 3
        x, y = move["to"]
        w, h = SIZES[i]
        assert x + w + 16 <= ox or ox + ow + 16 <= x or y + h + 16 <= oy or oy + oh + 16 <= y
        positions[i] = (x, y)
    repeated = plan(positions=positions)
    assert len(repeated["moves"]) == 3
    assert all(move["delta"] == [0, 0] for move in repeated["moves"])


def test_off_grid_nodes_can_reach_the_plan_by_whole_keyboard_nudges():
    positions = [(-763, 163), (-302, -345), (325, 229), POSITIONS[3]]
    for move in plan(positions=positions)["moves"]:
        assert [step * 16 for step in move["grid_steps"]] == move["delta"]


def test_cli_applies_only_the_nodes_in_selection_export(tmp_path):
    blocks = graph_blocks()
    full = tmp_path / "full.txt"
    selected = tmp_path / "selection.txt"
    sizes = tmp_path / "sizes.json"
    output = tmp_path / "plan.json"
    full.write_text("\n".join(blocks), encoding="utf-8")
    selected.write_text("\n".join(blocks[i] for i in (2, 1, 0)), encoding="utf-8")
    sizes.write_text(json.dumps(dict(zip(NAMES, SIZES))), encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, str(SCRIPT), "--graph", str(full), "--selection", str(selected),
         "--sizes", str(sizes), "--output", str(output)],
        capture_output=True, text=True, check=False,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(output.read_text(encoding="utf-8-sig"))
    assert result == plan()


def test_cli_rejects_a_selection_from_another_graph_with_the_same_object_names(tmp_path):
    blocks = graph_blocks()
    full = tmp_path / "full.txt"
    selected = tmp_path / "selection.txt"
    output = tmp_path / "plan.json"
    full.write_text("\n".join(blocks), encoding="utf-8")
    other_graph = "\n".join(blocks[:3]).replace(guid(NAMES[0]), guid("other asset node"))
    selected.write_text(other_graph, encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, str(SCRIPT), "--graph", str(full), "--selection", str(selected),
         "--output", str(output)], capture_output=True, text=True, check=False,
    )
    assert completed.returncode != 0
    assert not output.exists()


def exec_graph(*, shortcut=False, loop=False, first_category="exec"):
    from mcps.ue_blueprint_regression.layout import Node, Pin

    graph = {}
    for name, point in zip(("Input", "Switch", "Apply", "Other"), [(-500, -31), (70, 14), (400, 80), (900, 100)]):
        graph[name] = Node(name, "K2Node", guid(name), *point, width=160, height=80)

    def connect(source, target, out_name, category="exec"):
        out_id, in_id = guid(out_name + source), guid(out_name + target)
        graph[source].pins.append(Pin(out_id, out_name, "output", category, [(target, in_id)], False))
        graph[target].pins.append(Pin(in_id, "execute", "input", category, [(source, out_id)], False))

    connect("Input", "Switch", "Pressed", first_category)
    connect("Switch", "Apply", "Out 0")
    connect("Switch", "Other", "Out 1")
    if shortcut:
        connect("Input", "Apply", "Extra")
    if loop:
        connect("Apply", "Input", "Back")
    return graph


def test_execution_chain_follows_selected_wires_and_keeps_second_plan_still():
    graph = exec_graph()
    selected = [guid("Switch"), "Apply", "Input"]
    with pytest.raises(ValueError):
        plan_layout(graph, selected)
    first = plan_layout(graph, selected, shape="exec_chain")
    assert first["chain"] == ["Input", "Switch", "Apply"]
    moves = first["moves"]
    assert moves[-1]["from"] == moves[-1]["to"]
    assert max(m["to"][1] for m in moves) - min(m["to"][1] for m in moves) < first["grid"]
    assert all(left["to"][0] + left["size"][0] + 96 <= right["to"][0] for left, right in zip(moves, moves[1:]))
    for move in moves:
        assert move["delta"] == [step * first["grid"] for step in move["grid_steps"]]
        graph[move["name"]].x, graph[move["name"]].y = move["to"]
    assert all(m["delta"] == [0, 0] for m in plan_layout(graph, selected, shape="exec_chain")["moves"])
    assert (graph["Other"].x, graph["Other"].y) == (900, 100)


@pytest.mark.parametrize("options", [{"shortcut": True}, {"loop": True}, {"first_category": "object"}])
def test_execution_chain_rejects_extra_internal_edges_cycles_and_data(options):
    with pytest.raises(ValueError, match="execution"):
        plan_layout(exec_graph(**options), ["Switch", "Apply", "Input"], shape="exec_chain")
