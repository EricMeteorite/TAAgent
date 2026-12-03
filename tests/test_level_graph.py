from copy import deepcopy
import hashlib
import json
import struct

import pytest

from mcps.ue_blueprint_regression.level_graph import LevelGraphEditorSession
from mcps.ue_blueprint_regression.level_package import LevelPackage, save_level_positions


GRAPH = "/Game/Maps/Stage.Stage:PersistentLevel.Stage.EventGraph"
GUID = "21222324313233344142434451525354"
MOVE = {"name": "Switch_0", "guid": GUID, "from": [-20, 0], "to": [24, 0]}


def fixture(node_id=5, guid=GUID, duplicate=False):
    """Encode separate name/export tables and actual UE 1004 tagged properties."""
    names = ["None", "Stage", "PersistentLevel", "EventGraph", "Switch", "Nodes", "ArrayProperty",
             "ObjectProperty", "NodeGuid", "Guid", "StructProperty", "NodePosX", "IntProperty"]
    integer = lambda n: struct.pack("<i", n)
    fname = lambda label: struct.pack("<ii", names.index(label), 0)
    string = lambda label: integer(len(label)+1) + label.encode("ascii") + b"\0"
    def tag(label, kind, payload, extra=b""):
        return fname(label) + fname(kind) + struct.pack("<ii", len(payload), 0) + extra + b"\0" + payload
    def u32guid(value):
        return struct.pack("<4I", *(int(value[i:i+8], 16) for i in range(0,32,8)))

    nodes = tag("Nodes", "ArrayProperty", struct.pack("<ii", 1, node_id), fname("ObjectProperty")) + fname("None")
    coordinate = tag("NodePosX", "IntProperty", integer(-20))
    node = coordinate + (coordinate if duplicate else b"")
    node += tag("NodeGuid", "StructProperty", u32guid(guid), fname("Guid")+bytes(16)) + fname("None")
    node += coordinate  # mimic same byte pattern inside the opaque native tail
    rows = [(0, "Stage", 0, b""), (1, "PersistentLevel", 0, b""), (2, "Stage", 0, b""),
            (3, "EventGraph", 0, nodes), (4, "Switch", 1, node), (3, "Switch", 1, node)]
    names_table = b"".join(string(s)+bytes(4) for s in names)
    def summary(header_size, name_start, export_start):
        return (struct.pack("<7i", -1641380927, -8, 864, 522, 1004, 0, 0) + integer(header_size)
                + string("None") + struct.pack("<Iii", 0x60000, len(names), name_start) + string("loc")
                + struct.pack("<7i", 0, 0, len(rows), export_start, 0, export_start, header_size)
                + bytes(48) + integer(0) + (bytes(10)+string("UE"))*2 + bytes(8))
    start = len(summary(0, 0, 0))
    exports_start = start+len(names_table)
    header_size = exports_start+108*len(rows)
    header = bytearray(summary(header_size, start, exports_start)+names_table)
    body = bytearray()
    for owner, label, suffix, value in rows:
        entry = struct.pack("<6iIqq", -1, 0, 0, owner, names.index(label), suffix, 0,
                            len(value), header_size+len(body))
        header += entry.ljust(108, b"\0")
        body += value
    return bytes(header+body)


def test_equal_length_coordinate_write_only_changes_checked_bytes(tmp_path):
    asset = tmp_path/"Content/Maps/Stage.umap"
    asset.parent.mkdir(parents=True)
    original = fixture()
    asset.write_bytes(original)
    editor = tmp_path/"UnrealEditor.exe"
    project = tmp_path/"Test.uproject"
    editor.touch()
    project.touch()
    session = LevelGraphEditorSession(editor, project, "/Game/Maps/Stage", evidence_dir=tmp_path)
    assert session.asset == asset and session.graph_path == GRAPH
    save_level_positions(asset, GRAPH, [MOVE], hashlib.sha256(original).hexdigest(), tmp_path)
    audit = json.loads((tmp_path/"coordinate-fields.json").read_text())
    field, = audit["fields"]
    offset = field["offset"]
    saved = asset.read_bytes()
    assert field["old"] == -20 and field["new"] == 24 and field["guid"] == GUID
    assert saved == original[:offset] + struct.pack("<i", 24) + original[offset+4:]
    masked = saved[:offset] + bytes(4) + saved[offset+4:]
    assert hashlib.sha256(masked).hexdigest() == audit["masked_sha256"]
    assert LevelPackage(saved).coordinate_edits(GRAPH, [{**MOVE, "from": [24, 0]}]) == []


@pytest.mark.parametrize("corruption", ["new_version", "wrong_node", "wrong_guid", "duplicated_tag", "default_axis",
                                       "stale_position", "stale_hash", "wrong_graph"])
def test_map_write_refuses_unproven_offsets_and_leaves_original(tmp_path, corruption):
    original = fixture(node_id=6 if corruption == "wrong_node" else 5, duplicate=corruption == "duplicated_tag")
    if corruption == "new_version":
        original = original[:16] + struct.pack("<i", 1018) + original[20:]
    move = deepcopy(MOVE)
    if corruption == "wrong_guid":
        move["guid"] = "0"*32
    if corruption == "default_axis":
        move["to"][1] = 1
    if corruption == "stale_position":
        move["from"][0] = 12
    graph = GRAPH if corruption != "wrong_graph" else GRAPH.replace("PersistentLevel", "Level2")
    before_hash = hashlib.sha256(original).hexdigest() if corruption != "stale_hash" else "stale"
    asset = tmp_path/"Stage.umap"
    asset.write_bytes(original)
    with pytest.raises(ValueError):
        save_level_positions(asset, graph, [move], before_hash, tmp_path)
    assert asset.read_bytes() == original and not (tmp_path/"coordinate-fields.json").exists()
