"""Connection settings and live MCP controls in a disposable Studio profile."""

import json
import sys
import tempfile
import time
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog

from mcp_window import SetupDialog, WindowBridge, config
from mcp_workspace import Workspace
from saka_mcp import Server
from studio import Studio


class WindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.addClassCleanup(cls.app.sendPostedEvents, None, QEvent.Type.DeferredDelete)

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="SakaMCP-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "Проект с пробелами"
        self.root.mkdir()
        self.file = self.root / "table.json"
        self.file.write_bytes(b'{"id":23}')
        self.workspace = Workspace(self.root)
        self.window = Studio(self.base / "studio.ini", auto_discover=False)
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.close)
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.bridge = WindowBridge(self.window, self.workspace)
        self.server = Server(self.workspace, self.bridge)

    def call(self, tool, **args):
        response = self.server.call(tool, args)
        self.assertFalse(response["isError"], response)
        return response["structuredContent"]

    def wait(self):
        end = time.monotonic() + 40
        while self.call("studio_state")["busy"]:
            self.assertLess(time.monotonic(), end)
            QTest.qWait(20)
        return self.call("studio_state")

    def test_settings_render_real_command_and_explicit_write_switch(self):
        dialog = SetupDialog(self.window)
        self.addCleanup(dialog.close)
        self.assertFalse(dialog.copy.isEnabled())
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.root)):
            dialog.browse()
        self.assertTrue(dialog.copy.isEnabled())
        default = json.loads(dialog.preview.toPlainText())["mcpServers"]["saka_studio"]
        self.assertEqual(default["command"], sys.executable)
        self.assertEqual(default["args"][-4:], ["--mcp", "--root", str(self.root), "--window"])
        dialog.write.setChecked(True)
        dialog.with_window.setChecked(False)
        dialog.format.setCurrentText("TOML")
        edited = tomllib.loads(dialog.preview.toPlainText())["mcp_servers"]["saka_studio"]
        self.assertEqual(edited["args"][-4:], ["--mcp", "--root", str(self.root), "--allow-write"])
        dialog.format.setCurrentText("VS Code")
        self.assertEqual(
            json.loads(dialog.preview.toPlainText())["servers"]["saka_studio"], {**edited, "type": "stdio"}
        )
        with patch.object(sys, "frozen", True, create=True):
            command = json.loads(config(self.root))["mcpServers"]["saka_studio"]
            self.assertEqual(command["args"], ["--mcp", "--root", str(self.root)])

    def test_open_select_bookmark_and_close(self):
        self.assertIsNone(self.call("studio_state")["path"])
        self.assertTrue(self.call("studio_open", path=self.file.name)["busy"])
        self.assertEqual(self.wait()["path"], self.file.name)
        self.assertEqual(self.call("studio_navigate", view="hex", offset=6, length=2)["offset"], 6)
        self.assertEqual(self.window.current, "hex")
        self.assertEqual(self.call("studio_bookmark", offset=6, note="значение")["bookmarks"], 1)
        self.assertEqual(self.window.notes_data, [(6, "значение")])
        self.assertEqual(self.call("studio_navigate", view="notes")["view"], "notes")
        self.assertTrue(self.server.call("studio_navigate", {"view": "hex", "offset": 100})["isError"])
        self.assertTrue(self.server.call("studio_bookmark", {"offset": 99, "note": "value"})["isError"])
        self.assertIsNone(self.call("studio_close")["path"])
        self.assertEqual(self.file.read_bytes(), b'{"id":23}')

    def test_compare_two_documents(self):
        other = self.root / "after.json"
        other.write_bytes(b'{"id":27}')
        self.call("studio_open", path=self.file.name, compare_to=other.name)
        self.assertEqual(self.wait()["view"], "diff")
        self.assertTrue(self.window.diff.data)

    def test_outside_window_document_hidden(self):
        outside = self.base / "outside.txt"
        outside.write_bytes(b"outside")
        self.window.path = outside
        self.assertIsNone(self.call("studio_state")["path"])
        self.assertTrue(self.server.call("studio_close", {})["isError"])
        self.assertTrue(self.server.call("studio_open", {"path": "../outside.txt"})["isError"])
        self.assertEqual(self.window.path, outside)
