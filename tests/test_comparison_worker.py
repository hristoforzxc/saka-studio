"""Check both sides before reusing an earlier comparison."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from analysis import stamp, worker


class ComparisonWorkerTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.left, self.right = [Path(temp.name) / name for name in ("первая.txt", "вторая.txt")]
        self.left.write_bytes(b"test 1")
        self.right.write_bytes(b"test 2")
        with self.left.open("rb") as file:
            self.request = {
                "file": str(self.left),
                "mode": "compare",
                "stamp": stamp(file),
                "other": str(self.right),
                "expected_hash": hashlib.sha256(self.right.read_bytes()).hexdigest(),
            }

    def compare(self):
        path = self.left.with_name("request.json")
        path.write_text(json.dumps(self.request), encoding="ascii")
        worker(path)
        return json.loads(path.with_name("result.json").read_bytes())

    def test_same_size_different_content_on_second_side(self):
        self.right.write_bytes(b"test 3")
        result = self.compare()
        self.assertIn("Второй файл изменился", result["error"])
        self.assertNotIn("value", result)

    def test_changed_size_on_first_side(self):
        self.left.write_bytes(b"updated")
        self.assertIn("Файл изменился", self.compare()["error"])

    def test_empty_second_file(self):
        self.right.write_bytes(b"")
        self.request["expected_hash"] = hashlib.sha256(b"").hexdigest()
        self.assertEqual(self.compare()["value"]["changed"], len(self.left.read_bytes()))
