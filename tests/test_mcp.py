"""MCP protocol, project scope and reversible document edits. All fixtures are disposable."""

import codecs
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_edits import HISTORY_SIZE, Edits, digest
from mcp_workspace import MAX_BYTES, SNAPSHOTS, Workspace, page
from release_bundle import smoke_mcp
from saka_mcp import DISCOVERY, FRAME, HANDSHAKES, VERSION_KEY, Server, run


class ProjectCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="Проект MCP ")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.ws = Workspace(self.root, writable=True)
        self.edits = Edits(self.ws)
        self.path = self.root / "пример.txt"
        self.path.write_bytes("дом".encode())


class TransportTest(ProjectCase):
    def setUp(self):
        super().setUp()
        self.server = Server(self.ws)

    def rpc(self, method, **params):
        return self.server.dispatch({"jsonrpc": "2.0", "method": method, "id": "reply", "params": params})

    def init(self, version=HANDSHAKES[-1]):
        init = self.rpc("initialize", protocolVersion=version)
        self.assertIsNone(self.server.dispatch({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        return init["result"]

    def test_cli_with_inherited_pipes(self):
        smoke_mcp([sys.executable, str(Path(__file__).resolve().parents[1] / "main.py")], self.root)

    def test_handshake_order_and_version(self):
        self.assertEqual(self.rpc("ping")["result"], {})
        self.assertEqual(self.rpc("tools/list")["error"]["code"], -32002)
        self.assertEqual(self.init("unknown")["protocolVersion"], HANDSHAKES[-1])
        self.assertIn("error", self.rpc("initialize", protocolVersion=HANDSHAKES[-1]))
        self.assertEqual(self.rpc("other")["error"]["code"], -32601)
        self.assertIn("error", self.rpc("tools/list", cursor="unknown"))
        self.assertIn("error", self.rpc("tools/call", name="missing"))

    def test_versions_and_tool_catalog(self):
        for v in HANDSHAKES:
            self.server = Server(self.ws)
            self.assertEqual(self.init(v)["protocolVersion"], v)
            tools = self.rpc("tools/list")["result"]["tools"]
            info = self.rpc("tools/call", name="workspace_info")["result"]
            self.assertEqual("structuredContent" in info, v >= "2025-06-18")
            self.assertEqual([t["name"] for t in tools], json.loads(info["content"][0]["text"])["tools"])
            for t in tools:
                self.assertTrue(t["description"])
                self.assertFalse(t["inputSchema"]["additionalProperties"])
                self.assertFalse(t["annotations"]["openWorldHint"])

    def test_modern_client_discovery_and_per_request_version(self):
        meta = {VERSION_KEY: DISCOVERY}
        self.assertIn(DISCOVERY, self.rpc("server/discover", _meta=meta)["result"]["supportedVersions"])
        self.assertEqual(self.rpc("tools/list", _meta=meta)["result"]["cacheScope"], "private")
        self.assertEqual(self.rpc("tools/list", _meta={VERSION_KEY: "unknown"})["error"]["code"], -32022)
        self.assertEqual(
            self.rpc("tools/call", _meta=meta, name="workspace_info")["result"]["resultType"], "complete"
        )

    def test_bad_frames_do_not_desync(self):
        raw = b"\xff\n{\nNaN\n[]\n" + b"x" * (FRAME + 20) + b'\n{"jsonrpc":"2.0","id":1,"method":"ping"}\n'
        out = io.BytesIO()
        run(self.server, io.BytesIO(raw), out)
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([r["error"]["code"] for r in replies[:-1]], [-32700] * 3 + [-32600] * 2)
        self.assertEqual(replies[-1]["result"], {})

    def test_invalid_arguments_and_opaque_errors(self):
        for args in [
            None,
            {},
            {"path": True},
            {"path": "missing.txt"},
            {"path": "\ud800"},
            {"path": self.path.name, "start": False},
            {"path": self.path.name, "extra": 1},
            {"path": self.path.name, "limit": 0},
            {"path": self.path.name, "encoding": "UTF-7"},
        ]:
            result = self.server.call("read_text", args)
            self.assertTrue(result["isError"], args)
            self.assertNotIn(str(self.root), result["content"][0]["text"])
        self.assertFalse(self.server.call("read_text", {"path": self.path.name})["isError"])

    def test_read_only_preview_never_enables_write(self):
        ws = Workspace(self.root)
        self.server = Server(ws)
        self.init()
        result = self.rpc(
            "tools/call",
            name="preview_patch",
            arguments={"path": self.path.name, "old": "дом", "new": "сад"},
        )
        preview = result["result"]["structuredContent"]
        self.assertFalse(preview["writable"])
        self.assertNotIn("apply_patch", self.server.tools)
        self.assertNotIn("undo_patch", self.server.tools)
        self.assertIn(
            "error", self.rpc("tools/call", name="apply_patch", arguments={"patch_id": preview["patch_id"]})
        )
        edits = Edits(ws)
        with self.assertRaises(ValueError):
            edits.apply_patch(edits.preview_patch(self.path.name, "дом", "сад")["patch_id"])
        self.assertEqual(self.path.read_bytes(), "дом".encode())


class WorkspaceTest(ProjectCase):
    def test_explicit_root_and_paths(self):
        for root in [Path("."), Path.home(), Path(self.root.anchor), self.path]:
            with self.assertRaises(ValueError):
                Workspace(root)
        for name in ["../a", "/a", "c:/x", r"\\server\x", "x:ads", ".", "CON", "x/../test", "a./b", "a//b"]:
            with self.subTest(name=name), self.assertRaises((OSError, ValueError)):
                self.ws.file(name)
        with self.assertRaises(ValueError):
            self.ws.list_files(folder=self.path.name)

    def test_hidden_private_and_hardlinked_entries_excluded_everywhere(self):
        (self.root / ".git").mkdir()
        names = [
            ".env",
            ".git/config",
            "secret.json",
            "credentials.txt",
            "profile.pem",
            "studio.ini",
            "test.saka",
        ]
        for name in names:
            (self.root / name).write_bytes(b"unlisted")
        (self.root / "link.txt").hardlink_to(self.root / "secret.json")
        for name in [*names, "link.txt"]:
            with self.assertRaises(ValueError):
                self.ws.read_text(name)
        self.assertEqual(self.ws.search_project("unlisted")["total"], 0)
        self.assertEqual(self.ws.list_files()["total"], 1)
        self.assertEqual(self.ws.take_snapshot()["files"], 1)

    def test_root_replacement_refused(self):
        folder = self.root / "dir"
        folder.mkdir()
        ws = Workspace(folder)
        folder.rename(self.root / "old")
        folder.mkdir()
        with self.assertRaises(ValueError):
            ws.list_files()

    def test_unicode_paging_and_tables(self):
        file = self.root / "Данные.csv"
        file.write_bytes(codecs.BOM_UTF8 + "Код,Имя\r\n1,дом\r\n2,лес".encode())
        self.assertEqual(self.ws.read_text(file.name, start=1, limit=2)["text"], "од")
        data = self.ws.read_data(file.name, header=True, contains="ЛЕС")
        self.assertEqual(data["columns"][2:4], ["Код", "Имя"])
        self.assertEqual(data["items"][0][3], "лес")
        row = self.ws.search_project("лес", contains="csv")["items"][0]
        self.assertEqual(row["offset"], file.read_bytes().index("лес".encode()))
        self.assertEqual(row["path"], file.name)
        self.assertEqual(self.ws.list_files(limit=1)["next_start"], 1)
        self.assertIsNone(self.ws.list_files(start=1)["next_start"])
        self.assertEqual(page(["a", "z" * 65536], 0, 2)["next_start"], 1)
        with self.assertRaises(ValueError):
            page(["z" * 65536], 0, 2)

    def test_comparisons_and_session_snapshot(self):
        folders = [self.root / "a", self.root / "b"]
        for directory in folders:
            directory.mkdir()
            (directory / "data.txt").write_text(directory.name, encoding="utf8")
        self.assertEqual(self.ws.compare_folders("a", "b")["items"][0]["status"], "changed")
        self.assertEqual(self.ws.compare_files("a/data.txt", "b/data.txt")["items"][0][3:5], ("a", "b"))
        before = self.ws.take_snapshot(folder="a")["snapshot_id"]
        (folders[0] / "data.txt").rename(folders[0] / "new.txt")
        self.assertEqual(self.ws.snapshot_changes(before)["items"][0]["status"], "renamed")
        for _ in range(SNAPSHOTS):
            self.ws.take_snapshot()
        self.assertEqual(len(self.ws.list_snapshots()["snapshots"]), SNAPSHOTS)
        with self.assertRaises(ValueError):
            self.ws.snapshot_changes(before)

    def test_incomplete_scan_does_not_infer_deletions(self):
        before = self.ws.take_snapshot()["snapshot_id"]
        with patch("mcp_workspace.SCAN_BYTES", 1):
            result = self.ws.snapshot_changes(before)
            self.assertTrue(result["partial"])
            self.assertFalse(result["items"])
            self.assertEqual(result["right"]["over_budget"], 1)
            with self.assertRaises(ValueError):
                self.ws.inspect_file(self.path.name)

    def test_empty_binary_and_size_limit(self):
        self.path.write_bytes(b"")
        self.assertEqual(self.ws.read_text(self.path.name)["text"], "")
        self.path.write_bytes(bytes(32))
        for enc in ["auto", "UTF-8"]:
            with self.assertRaises(ValueError):
                self.ws.read_text(self.path.name, enc)
        self.path.write_bytes(b"0" * (MAX_BYTES + 1))
        with self.assertRaises(ValueError):
            self.ws.read_text(self.path.name)


class EditTest(ProjectCase):
    def preview(self):
        return self.edits.preview_patch(self.path.name, "дом", "сад")["patch_id"]

    def test_round_trip_encodings_and_one_use(self):
        for codec in ("utf-8-sig", "utf-16", "cp1251"):
            before = "мой дом\r\n".encode(codec)
            self.path.write_bytes(before)
            key = self.preview()
            self.assertEqual(self.path.read_bytes(), before)
            result = self.edits.apply_patch(key)
            self.assertEqual(self.path.read_bytes(), "мой сад\r\n".encode(codec))
            self.assertEqual(result["after_sha256"], digest(self.path.read_bytes()))
            with self.assertRaises(ValueError):
                self.edits.apply_patch(key)
            self.edits.undo_patch(result["undo_id"])
            self.assertEqual(self.path.read_bytes(), before)
            with self.assertRaises(ValueError):
                self.edits.undo_patch(result["undo_id"])
            self.assertEqual(self.edits.patch_history()["edits"], [])

    def test_external_edit_blocks_apply_and_undo(self):
        key = self.preview()
        self.path.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.edits.apply_patch(key)
        self.assertEqual(self.path.read_bytes(), b"changed")
        self.path.write_bytes("дом".encode())
        applied = self.edits.apply_patch(key)
        self.path.write_bytes(b"other")
        with self.assertRaises(ValueError):
            self.edits.undo_patch(applied["undo_id"])
        self.assertEqual(self.path.read_bytes(), b"other")
        self.assertEqual(self.edits.patch_history()["edits"][0]["undo_id"], applied["undo_id"])

    def test_failed_commit_removes_temporary_file(self):
        key = self.preview()
        with patch("mcp_edits.os.replace", side_effect=PermissionError), self.assertRaises(PermissionError):
            self.edits.apply_patch(key)
        self.assertEqual(list(self.root.iterdir()), [self.path])
        self.assertEqual(self.path.read_bytes(), "дом".encode())
        self.assertEqual(self.edits.patch_history()["edits"], [])

    def test_ambiguous_or_invalid_preview(self):
        self.path.write_bytes(b"aaa")
        for old, new, sha in [
            ("aa", "b", ""),
            ("", "b", ""),
            ("aaa", "aaa", ""),
            ("aaa", "x", "a" * 64),
            ("aaa", "\0", ""),
        ]:
            with self.assertRaises(ValueError):
                self.edits.preview_patch(self.path.name, old, new, sha)
        for ext in ["exe", "py", "ps1", "dll", "saka"]:
            with self.assertRaises(ValueError):
                self.edits.preview_patch("x." + ext, "aaa", "x")

    def test_validate_structured_documents(self):
        for ext, doc, old, new in [
            ("json", "[1]", "1", "NaN"),
            ("jsonl", "1\n2", "2", "{"),
            ("xml", "<a/>", "a", "!"),
            ("toml", "a=1", "1", "["),
        ]:
            file = self.root / ("file." + ext)
            file.write_bytes(doc.encode())
            with self.assertRaises(ValueError):
                self.edits.preview_patch(file.name, old, new)
            self.assertEqual(file.read_bytes(), doc.encode())

    def test_bounded_history(self):
        self.path.write_bytes(b"0")
        keys = []
        for i in range(HISTORY_SIZE + 1):
            data = self.edits.preview_patch(self.path.name, str(i), str(i + 1))
            applied = self.edits.apply_patch(data["patch_id"])
            keys.append(applied["undo_id"])
        self.assertEqual(applied["expired_undo_id"], keys[0])
        self.assertEqual(len(self.edits.patch_history()["edits"]), HISTORY_SIZE)
        with self.assertRaises(ValueError):
            self.edits.undo_patch(keys[0])
