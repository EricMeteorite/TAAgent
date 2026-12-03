import base64
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import struct
import tempfile
import unittest

from mcps.ue_blueprint_regression.text_positions import edit_position_exports


GRAPH = "/Game/Fixtures/Scale.Scale:Construction"
OBJECT = "Scale:Construction.Get_7"
GUID = "10203040AABBCCDD0123456789ABCDEF"
NAMES = ["None", "NodeGuid", "StructProperty", "Guid", "/Script/CoreUObject", "NodePosX",
         "IntProperty", "Other", "ByteProperty"]


def coordinate(name_index, value):
    return struct.pack("<iiiiBi", name_index, 6, 0, 4, 0, value)


def guid_tag():
    return (struct.pack("<iiiiiiiiB", 1, 2, 1, 3, 1, 4, 0, 16, 8)
            + struct.pack("<4I", 0x10203040, 0xAABBCCDD, 0x01234567, 0x89ABCDEF))


def encode(blob):
    return {"Digest": hashlib.sha1(blob).hexdigest(),
            "Base64": [base64.b64encode(blob).decode("ascii")]}


def fixture(blob):
    entry = {"BaseClassAutoGen": {"Names": list(NAMES), "Data": encode(blob), "Objects": ["-2", "3"]}}
    return {
        "Summary": {"Tag": -1641380927, "LegacyFileVersion": -9, "FileVersionUE4": 522,
                    "FileVersionUE5": 1018, "FileVersionLicenseeUE4": 0, "PackageName": "/Game/Fixtures/Scale"},
        "Exports": {
            "Scale:Construction": {"Properties": {"__Value": {"Nodes": {
                "__Type": "ArrayProperty(ObjectProperty)", "__Value": ["3", "4"]}}}},
            OBJECT: entry, "Scale:Construction.Get_8": deepcopy(entry),
        },
        "ExportTable": [
            {"ObjectName": "Scale", "OuterIndex": 0}, {"ObjectName": "Construction", "OuterIndex": 1},
            {"ObjectName": "Get_7", "OuterIndex": 2}, {"ObjectName": "Get_8", "OuterIndex": 2},
        ],
    }


class TextPositionsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "Scale.utxt"
        # The flag-control byte is followed by top-level property tags. Duplicate patterns inside
        # a property value and in the post-terminator native tail must remain byte-identical.
        self.opaque = coordinate(5, -128) + guid_tag()
        self.prefix = b"\0" + struct.pack("<iiiiB", 7, 8, 0, len(self.opaque), 8) + self.opaque
        self.tail = bytes(4) + self.opaque + b"\xff"
        self.blob = self.prefix + coordinate(5, -128) + guid_tag() + self.tail
        self.package = fixture(self.blob)
        self.move = {"name": "Get_7", "guid": GUID, "from": [-128, 0], "to": [16, -64]}

    def write(self):
        raw = json.dumps(self.package, indent=2).encode()
        self.path.write_bytes(raw)
        return raw

    def rejected(self, *, graph=GRAPH, moves=None):
        before = self.write()
        with self.assertRaises(ValueError):
            edit_position_exports(self.path, graph, moves if moves is not None else [self.move])
        self.assertEqual(self.path.read_bytes(), before)

    def test_exact_bytes_and_reference_tables_when_inserting_default_axis(self):
        self.write()
        edit_position_exports(self.path, GRAPH, [self.move])
        result = json.loads(self.path.read_bytes())
        expected = self.prefix + coordinate(5, 16) + coordinate(len(NAMES), -64) + guid_tag() + self.tail
        body = result["Exports"][OBJECT]["BaseClassAutoGen"]
        saved = b"".join(base64.b64decode(line) for line in body["Data"]["Base64"])
        self.assertEqual(saved, expected)
        self.assertEqual(body["Data"]["Digest"], hashlib.sha1(expected).hexdigest())
        self.assertEqual(body["Names"], NAMES + ["NodePosY"])
        self.assertEqual(body["Objects"], ["-2", "3"])
        result["Exports"][OBJECT] = self.package["Exports"][OBJECT]
        self.assertEqual(result, self.package)

    def test_empty_delta_reads_but_preserves_file_format_and_mtime(self):
        before = self.write()
        mtime = self.path.stat().st_mtime_ns
        self.move["to"] = self.move["from"]
        edit_position_exports(self.path, GRAPH, [self.move])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.path.stat().st_mtime_ns, mtime)

    def test_stale_guid_or_nondefault_missing_axis(self):
        for change in ({"from": [0, 0]}, {"from": [-128, 1]}, {"guid": "F" * 32}, {"guid": None}):
            with self.subTest(change=change):
                self.rejected(moves=[dict(self.move, **change)])

    def test_atomic_validation_of_full_plan(self):
        for second in (dict(self.move), dict(self.move, name="Get_8", guid="F" * 32)):
            with self.subTest(second=second):
                self.rejected(moves=[self.move, second])

    def test_scope_requires_export_under_correct_graph_and_array_membership(self):
        self.rejected(graph="/Game/Fake/Scale.Scale:Construction")
        self.rejected(graph="/Game/Fixtures/Scale.Scale:Other")
        self.package["ExportTable"][2]["OuterIndex"] = 1
        self.rejected()
        self.package["ExportTable"][2]["OuterIndex"] = 2
        self.package["Exports"]["Scale:Construction"]["Properties"]["__Value"]["Nodes"]["__Value"] = ["4"]
        self.rejected()

    def test_corrupt_unsupported_or_ambiguous_payload(self):
        for data in (encode(self.blob[:9]), {"Digest": "0" * 40, "Base64": ["YQ=="]}, "unsupported",
                     encode(bytes([1]) + self.blob[1:]), encode(self.prefix + guid_tag() + guid_tag() + self.tail),
                     encode(self.prefix + coordinate(5, -128) * 2 + guid_tag() + self.tail),
                     encode(self.prefix + coordinate(5, -128) + self.tail),
                     encode(self.prefix + coordinate(5, -128) + guid_tag().replace(
                         struct.pack("<iB", 16, 8), struct.pack("<iB", 16, 0)) + self.tail)):
            with self.subTest(data=str(data)[:80]):
                self.package["Exports"][OBJECT]["BaseClassAutoGen"]["Data"] = data
                self.rejected()

    def test_rejects_unsupported_version_and_duplicate_json_keys(self):
        self.package["Summary"]["FileVersionUE5"] += 1
        self.rejected()
        self.write()
        raw = self.path.read_bytes().replace(b'"Exports":', b'"Exports": {}, "Exports":', 1)
        self.path.write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "Duplicate JSON key"):
            edit_position_exports(self.path, GRAPH, [self.move])
        self.assertEqual(self.path.read_bytes(), raw)
