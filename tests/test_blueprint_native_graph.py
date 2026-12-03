import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from mcps.ue_blueprint_regression import native_editor, ui
from mcps.ue_blueprint_regression.layout import parse_graph
from mcps.ue_blueprint_regression.verify import verify


GRAPH = "/Game/Assets/Fixture.Fixture:Function"
KIND = "/Script/BlueprintGraph.K2Node_VariableGet"
GUID = "00000000000000000000000000000011"
PIN = "00000000000000000000000000000022"


def native(x=14):
    root = f'/Script/Engine.EdGraph\'{GRAPH}\''
    export = f"{KIND}'{GRAPH}.MyNode'"
    return "\n".join([
        f'Begin Object Class=/Script/Engine.EdGraph Name="Function" ExportPath="{root}"',
        f'   Begin Object Class={KIND} Name="MyNode" ExportPath="{export}"',
        '      Begin Object Class=/Script/CoreUObject.Object Name="Nested"',
        '      End Object',
        '   End Object',
        f'   Begin Object Name="MyNode" ExportPath="{export}"',
        '      Begin Object Name="Nested"',
        '         NodePosX=15',
        '      End Object',
        f'      NodePosX={x}',
        f'      NodeGuid={GUID}',
        f'      CustomProperties Pin (PinId={PIN},PinName="out",Direction="EGPD_Output",PinType.PinCategory="int",)',
        '   End Object',
        f'   Nodes(0)="{KIND}\'MyNode\'"',
        'End Object',
    ])


class NativeGraphTest(unittest.TestCase):
    def test_joins_declarations_and_bodies_preserving_nested_payload(self):
        text = ui.native_graph_nodes(native(), GRAPH)
        node = parse_graph(text)["MyNode"]
        self.assertEqual((node.x, node.guid, node.pins[0].id), (14, GUID, PIN))
        self.assertIn('Class=/Script/CoreUObject.Object Name="Nested"', text)
        self.assertIn("NodePosX=15", text)
        changed = ui.native_graph_nodes(native().replace("NodePosX=15", "NodePosX=16"), GRAPH)
        self.assertFalse(verify(text, changed)["ok"])

    def test_rejects_wrong_graph_and_node_identity(self):
        with self.assertRaises(ValueError):
            ui.native_graph_nodes(native(), "/Game/Other.Fixture:Function")
        for text in (native().replace(".MyNode'", ".Wrong'"),
                     native().replace(f'Nodes(0)="{KIND}', 'Nodes(0)="WrongClass'),
                     native().replace("Nodes(0)", "Nodes(1)")):
            with self.subTest(text=text), self.assertRaises(ValueError):
                ui.native_graph_nodes(text, GRAPH)

    def test_rejects_missing_duplicate_or_unaccounted_nodes(self):
        original = native().splitlines()
        reference = next(line for line in original if "Nodes(0)" in line)
        for text in ("\n".join(original[:5] + original[-2:]),
                     "\n".join(original[:1] + original[5:]),
                     native().replace(reference, reference + "\n" + reference),
                     native().replace(reference, reference.replace("MyNode", "Other")),
                     native().replace(reference, reference + "\n" + reference.replace("Nodes(0)", "Nodes(1)")),
                     native().removesuffix("End Object")):
            with self.subTest(text=text), self.assertRaises(ValueError):
                ui.native_graph_nodes(text, GRAPH)

    def test_rejects_unresolved_edges_in_ostensibly_complete_graph(self):
        text = native().replace('PinName="out"', f'LinkedTo=(Missing {PIN},),PinName="out"')
        with self.assertRaisesRegex(ValueError, "Unresolved"):
            ui.native_graph_nodes(text, GRAPH)

    def test_native_command_file_argument_quotes_and_rejected_delimiters(self):
        self.assertEqual(native_editor.file_argument("With spaces, commas.txt"), "'With spaces, commas.txt'")
        for value in ('quote".txt', "one'two.txt", "x\nquit"):
            with self.assertRaises(ValueError):
                native_editor.file_argument(value)


class NativeSessionTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        project = base / "staged" / "Test.uproject"
        self.asset = project.parent / "Content/Assets/Fixture.uasset"
        self.asset.parent.mkdir(parents=True)
        self.asset.write_bytes(b"original")
        project.touch()
        editor = base / "UnrealEditor.exe"
        editor.touch()
        self.evidence = base / "with spaces, and commas"
        self.session = ui.BlueprintEditorSession(editor, project, "/Game/Assets/Fixture", "Function",
                                                 map_path="/Game/TestMap", evidence_dir=self.evidence,
                                                 disable_plugins=["Extra_1", "Extra2"])
        self.moves = [{"name": "MyNode", "guid": GUID, "from": [14, 0], "to": [30, 0]}]
        self.commands = []

        @contextmanager
        def launch(command, executable):
            self.commands.append(command)
            output = Path(re.search(r"FILE='([^']+)'", command)[1])
            output.write_text(native(30 if self.asset.read_bytes() == b"edited" else 14), encoding="utf-8")
            self.assertIn(str(project), command)
            self.assertEqual(editor, executable)
            yield SimpleNamespace(pid=200 + len(self.commands), wait=lambda **kwargs: 0)

        mock_process = patch.object(native_editor, "_owned_editor", launch)
        mock_process.start()
        self.addCleanup(mock_process.stop)

    @unittest.skipUnless(sys.platform == "win32", "Native process adapter runs on Windows")
    def test_uses_cold_exports_for_edit_and_for_noop(self):
        writer = Mock(side_effect=lambda asset, graph, moves, **options: asset.write_bytes(b"edited"))
        with patch.dict(sys.modules, {"mcps.ue_blueprint_regression.asset_positions":
                                     SimpleNamespace(update_positions=writer)}), self.session as session:
            before = session.snapshot()
            after = session.apply_moves(self.moves)
            self.assertTrue(verify(before, after, expect={"MyNode": [30, 0]})["ok"])
            session.save()
            self.moves[0] = dict(self.moves[0], **{"from": [30, 0]})
            session.apply_moves(self.moves)
            self.assertEqual(writer.call_count, 1)
            self.assertEqual(writer.call_args.kwargs["disable_plugins"], ["Extra_1", "Extra2"])
            self.assertEqual(len(self.commands), 3)
            self.assertTrue(all("OBJ EXPORT" in command for command in self.commands))
            self.assertTrue(all(" -DisablePlugins=Extra_1,Extra2 " in command for command in self.commands))

    @unittest.skipUnless(sys.platform == "win32", "Native process adapter runs on Windows")
    def test_rejects_stale_files_coordinates_and_bad_identity_before_writing(self):
        writer = Mock()
        with patch.dict(sys.modules, {"mcps.ue_blueprint_regression.asset_positions":
                                     SimpleNamespace(update_positions=writer)}), self.session as session:
            session.snapshot()
            for move in (dict(self.moves[0], guid="MyNode"), dict(self.moves[0], **{"from": [5, 0]})):
                with self.assertRaises(ValueError):
                    session.apply_moves([move])
            self.asset.write_bytes(b"external")
            with self.assertRaisesRegex(ValueError, "changed"):
                session.apply_moves(self.moves)
            writer.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "Native process adapter runs on Windows")
    def test_mismatched_actual_write_cannot_be_confirmed(self):
        with patch.dict(sys.modules, {"mcps.ue_blueprint_regression.asset_positions":
                                     SimpleNamespace(update_positions=Mock())}), self.session as session:
            session.snapshot()
            actual = session.apply_moves(self.moves)
            self.assertEqual(parse_graph(actual)["MyNode"].x, 14)
            with self.assertRaises(ValueError):
                session.save()

    @unittest.skipUnless(sys.platform == "win32", "Native process adapter runs on Windows")
    def test_native_process_failure_and_timeout_preserve_log_reference(self):
        log = self.evidence / "failed.log"
        for end in (7, subprocess.TimeoutExpired("UnrealEditor", 1)):
            @contextmanager
            def fail(command, executable):
                self.assertTrue(command.endswith(',QUIT_EDITOR"'))
                wait = Mock(side_effect=end) if isinstance(end, Exception) else Mock(return_value=end)
                yield SimpleNamespace(pid=42, wait=wait)
            with self.subTest(end=end), patch.object(native_editor, "_owned_editor", fail):
                with self.assertRaisesRegex(RuntimeError, "failed.log"):
                    native_editor.execute(self.session.editor, self.session.project, self.session.map,
                                          ["OBJ EXPORT"], log=log, user_dir=self.evidence / "User", timeout=1)
