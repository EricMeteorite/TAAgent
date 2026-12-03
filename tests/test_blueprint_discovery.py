import base64
import hashlib
import json
import struct
from pathlib import Path

import pytest

from mcps.ue_blueprint_regression import discover, selection


ASSET = "/Game/Cube.Cube"
HEADER = f"Obj List: CLASS=/Script/Engine.EdGraph INSIDE={ASSET} -CSV -SKIPMEMORYSIZE"
REQUEST = "设置世界缩放"
IDS = ["1" * 32, "2" * 32, "3" * 32]


def log(rows, total):
    return "\n".join(["[UE][0]LogInit: Display: " + HEADER, "LogInit: Display: ,Object,NumKB,MaxKB",
                      *(f"[UE][0]LogInit: Display: ,{kind} {path},0.00,0.00,0.00,0.00,0.00,0.00"
                        for kind, path in rows), f"LogInit: Display: {total} Objects"])


def test_native_subclass_inventory_requires_complete_count_and_owner():
    paths = {ASSET + ":EventGraph": "EdGraph", ASSET + ":EventGraph.Child": "DerivedGraph"}
    assert discover._object_list(log([(kind, path) for path, kind in paths.items()], 2), ASSET) == paths
    raw = log([(kind, path) for path, kind in paths.items()], 2).replace(
        "[UE][0]LogInit: Display: ", "").replace("LogInit: Display: ", "")
    native = "\n".join("[2026.11.25-07.59.59:360][  1]" + line for line in raw.splitlines())
    assert discover._object_list(native, ASSET) == paths
    for bad in (log([], 1), log([("EdGraph", "/Game/Other.Other:G")], 1),
                log([("EdGraph", ASSET + ":G")] * 2, 2), log([], 0).split("0 Objects")[0]):
        with pytest.raises(ValueError):
            discover._object_list(bad, ASSET)


def test_inventory_cross_checks_real_outer_chain_and_graph_node_array(tmp_path, monkeypatch):
    rows = [{"OuterIndex": 0, "ObjectName": "Cube", "ClassIndex": -1},
            {"OuterIndex": 1, "ObjectName": "Main", "ClassIndex": -2},
            {"OuterIndex": 2, "ObjectName": "N_0", "ClassIndex": -3},
            {"OuterIndex": 3, "ObjectName": "Nested", "ClassIndex": -4}]
    data = {"Summary": {"PackageName": "/Game/Cube", "ExportCount": 4}, "ExportTable": rows,
            "ImportTable": [{"ObjectName": n} for n in ("Blueprint", "EdGraph", "Node", "CustomGraph")],
            "Exports": {"Cube": {"Properties": {"__Value": {"FunctionGraphs": {
                "__Type": "ArrayProperty(ObjectProperty)", "__Value": ["2", "4"]}}}},
                        "Cube:Main": {"Properties": {"__Value": {"Nodes": {
                "__Type": "ArrayProperty(ObjectProperty)", "__Value": ["3"]}}}},
                        "Cube:Main.N_0.Nested": {"Properties": {"__Value": {}}}}}
    objects = [("EdGraph", ASSET + ":Main"), ("CustomGraph", ASSET + ":Main.N_0.Nested")]

    def native(*args, **kwargs):
        (tmp_path / "inventory.utxt").write_text(json.dumps(data), encoding="utf-8")
        kwargs["log"].write_text(log(objects, len(objects)), encoding="utf-8")

    monkeypatch.setattr(discover, "execute", native)
    args = ({"map": "/Game/Test", "editor_exe": "Editor"}, "project", tmp_path, "/Game/Cube", ASSET)
    entries = discover._inventory(*args)
    assert [(x["name"], x["node_names"]) for x in entries] == [("Main", ["N_0"]), ("Main.N_0.Nested", None)]
    subclass = objects.pop()
    with pytest.raises(ValueError, match="absent"):
        discover._inventory(*args)
    assert [g["name"] for g in discover._inventory(*args, scope="Main")] == ["Main"]
    objects.append(subclass)
    objects.pop(0)
    with pytest.raises(ValueError, match="disagrees"):
        discover._inventory(*args)


def test_opaque_root_resolves_local_object_indices_and_requires_valid_digest():
    body = b"\0" + struct.pack("<iiiiiiBiiii", 0, 1, 1, 2, 0, 12, 0, 2, 1, 0, 3)
    archive = {"Names": ["FunctionGraphs", "ArrayProperty", "ObjectProperty", "None"], "Objects": ["15", "11"],
               "Data": {"Base64": [base64.b64encode(body).decode()], "Digest": hashlib.sha1(body).hexdigest()}}
    args = ({"BaseClassAutoGen": archive}, {"FunctionGraphs"})
    assert discover._graph_references(*args, package_version=1018, full_scope=True) == {11, 15}
    archive["Data"]["Digest"] = "0" * 40
    with pytest.raises(ValueError, match="digest"):
        discover._graph_references(*args, package_version=1018, full_scope=True)


@pytest.fixture
def scene(tmp_path, monkeypatch):
    root = tmp_path / "Source"
    (root / "Content").mkdir(parents=True)
    asset = root / "Content" / "Cube.uasset"
    asset.write_bytes(b"saved fixture asset")
    project = root / "World.uproject"
    project.write_text("{}", encoding="utf-8")
    cfg = {"project": str(project), "editor_exe": "UnrealEditor.exe", "map": "/Game/Test",
           "blueprint": "/Game/Cube", "selection_request": REQUEST}
    state = {"graphs": ["Main", "Other"], "matched": {"Main"}, "broken": set(), "reads": []}

    def inventory(config, staged, work, package, ref, *, scope):
        assert staged != project and staged.parent.parent.is_relative_to(tmp_path / "out")
        return [{"name": g, "node_count": 1, "path": f"{ref}:{g}", "class": "EdGraph"} for g in state["graphs"]]

    class Session:
        def __init__(self, editor, staged, ref, name, **options):
            self.name = name
            assert staged != project

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def snapshot(self):
            state["reads"].append(self.name)
            if self.name in state["broken"]:
                raise ValueError("unreadable graph")
            return self.name

    def match(text, **kwargs):
        if text not in state["matched"]:
            return {"status": "not_found", "reasons": [], "candidates": []}
        return {"status": "matched", "reasons": [], "candidates": [
            {"selection": IDS, "supported": True, "reason": None, "function": kwargs["function"]}]}

    monkeypatch.setattr(discover, "_inventory", inventory)
    monkeypatch.setattr(discover, "BlueprintEditorSession", Session)
    monkeypatch.setattr(selection, "match_selection", match)
    return cfg, state, tmp_path / "out", asset


@pytest.mark.parametrize("expected", ["matched", "ambiguous", "unsupported", "unverified", "not_found"])
def test_readonly_global_resolution_without_ids(scene, expected):
    cfg, state, out, asset = scene
    if expected == "ambiguous":
        state["matched"].add("Other")
    elif expected == "unsupported":
        state["graphs"].append("Main.Child")
    elif expected == "unverified":
        state["broken"].add("Other")
    elif expected == "not_found":
        state["matched"].clear()
    result = discover.locate_blueprint_selection(cfg, out)
    assert result["resolution"] == expected, result
    assert result["selection"] == (IDS if expected == "matched" else [])
    assert result["status"] == ("pass" if expected == "matched" else "unverified")
    assert len(result["graphs"]) == len(state["graphs"]) and state["reads"] == ["Main", "Other"]
    assert asset.read_bytes() == b"saved fixture asset"
    assert json.loads(Path(result["result_path"]).read_text(encoding="utf-8")) == result


def test_explicit_graph_is_authoritative_and_conflicting_request_is_rejected(scene):
    cfg, state, out, _ = scene
    cfg["graph"] = "Main"
    state["matched"].add("Other")
    assert discover.locate_blueprint_selection(cfg, out)["resolution"] == "matched"
    assert state["reads"] == ["Main"]
    cfg["selection_request"] = "构造脚本里的设置世界缩放"
    result = discover.locate_blueprint_selection(cfg, out)
    assert result["resolution"] == "unverified" and "conflicts" in str(result["reasons"])
    assert state["reads"] == ["Main"]
