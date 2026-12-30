"""Recover from bad reader input and report worker failures to the parent process."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import analysis
import jobs
import main
import selfcheck
from studio import Studio


class ReaderFailure(Exception):
    """Represents a library-specific error outside the standard exception hierarchy."""


class ErrorBoundaryTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.result = self.root / "result.json"

    def test_worker_cleanup_retries_delayed_release(self):
        folder = self.root / "worker"
        folder.mkdir()
        directory = Mock()
        directory.name = str(folder)
        directory.cleanup.side_effect = lambda: folder.rmdir() if directory.cleanup.call_count == 3 else None
        with patch("jobs.time.sleep") as sleep:
            jobs.cleanup_worker(directory)
        self.assertFalse(folder.exists())
        self.assertEqual(directory.cleanup.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    def test_worker_cleanup_is_bounded(self):
        directory = Mock()
        directory.name = str(self.root)
        with patch("jobs.time.sleep"), self.assertLogs("jobs", level="WARNING"):
            jobs.cleanup_worker(directory)
        self.assertEqual(directory.cleanup.call_count, 4)

    def test_truncated_request_returns_json_for_file_and_project(self):
        for name in ("request.json", "project.json"):
            with self.subTest(name=name):
                request = self.root / name
                request.write_bytes(b"{")
                with self.assertNoLogs("analysis"):
                    main.run_worker(request)
                result = json.loads(self.result.read_bytes())
                self.assertEqual(set(result), {"error"})
                self.assertTrue(result["error"])
                self.result.unlink()

    def test_invalid_reply_does_not_publish_partial_data(self):
        with analysis.worker_result(self.root / "request.json") as result:
            result["value"] = [1, object()]
        reply = json.loads(self.result.read_bytes())
        self.assertEqual(set(reply), {"error"})
        self.assertIn("serializable", reply["error"])

    def test_discovery_fails_with_diagnostic_then_recovers(self):
        request = self.root / "discover.json"
        path = self.root / "путь с пробелами"
        with patch("engines.installed_paths", side_effect=[ReaderFailure(), {"test": path}]):
            with self.assertLogs("analysis", "ERROR") as log:
                main.run_worker(request)
            self.assertIsNotNone(log.records[0].exc_info)
            self.assertEqual(json.loads(self.result.read_bytes()), {"error": "ReaderFailure"})
            main.run_worker(request)
            self.assertEqual(json.loads(self.result.read_bytes()), {"value": {"test": str(path)}})

    def test_known_reader_failure_has_bounded_warning(self):
        report = {"warnings": []}
        with self.assertNoLogs("analysis"), analysis.optional_reader(report, "reader ", 3):
            raise ValueError("failure")
        self.assertEqual(report["warnings"], ["reader fai"])

    def test_unexpected_reader_failure_retains_header_and_logs_traceback(self):
        sample = Path(__file__).resolve().parents[1] / "demo.sample"
        with (
            analysis.binary(sample) as (data, version),
            patch("analysis.native", side_effect=ReaderFailure("reader failed")),
            self.assertLogs("analysis", "ERROR") as log,
        ):
            report = analysis.analyze(sample, data, version)
        self.assertIsNotNone(log.records[0].exc_info)
        self.assertEqual(report["size"], sample.stat().st_size)
        self.assertTrue(report["format"].startswith("PE"))
        self.assertIn("reader failed", report["warnings"][-1])

    def test_interrupt_is_not_converted_to_a_worker_reply(self):
        with self.assertRaises(KeyboardInterrupt), analysis.worker_result(self.root / "request.json"):
            raise KeyboardInterrupt
        self.assertFalse(self.result.exists())

    def test_incorrect_annotation_type_preserves_existing_data(self):
        target = self.root / "notes.json"
        target.write_text(json.dumps({"sha256": "abc", "bookmarks": {}}), encoding="utf-8")
        window = Mock(report={"sha256": "abc"})
        Studio.load_annotations(window, target)
        window.alert.assert_called_once()
        self.assertIn("формат разметки", window.alert.call_args.args[0])
        window.store_notes.assert_not_called()

    def test_selfcheck_restores_hook_and_records_initialization_error(self):
        original = sys.excepthook
        with (
            patch("studio.Studio", side_effect=ReaderFailure("init failed")),
            self.assertLogs("selfcheck", "ERROR") as log,
        ):
            self.assertEqual(selfcheck.run(Mock(), self.result), 1)
        self.assertIs(sys.excepthook, original)
        self.assertIsNotNone(log.records[0].exc_info)
        reply = json.loads(self.result.read_bytes())
        self.assertFalse(reply["ok"])
        self.assertIn("init failed", reply["error"])
