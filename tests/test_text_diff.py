"""Line comparison, byte offsets, deterministic limits and repeated-line alignment."""

import codecs
import itertools
import tempfile
import unittest
from pathlib import Path

from text_diff import MAX_BYTES, MAX_LINES, MAX_WIDTH, _matches, diff_text


class TextDiffTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="SakaDiffTest-")
        self.addCleanup(temp.cleanup)
        self.first = Path(temp.name) / "Снимок 1.txt"
        self.second = Path(temp.name) / "Снимок 2.txt"

    def compare(self, before, after):
        self.first.write_bytes(before)
        self.second.write_bytes(after)
        return diff_text(str(self.first), self.second)

    def test_separate_edits_and_insertions(self):
        a = b"title\r\nbefore\r\nkeep\r\ndrop\r\nfooter"
        b = b"added\ntitle\nafter\nkeep\nfooter\nappend\n"
        result = self.compare(a, b)
        self.assertEqual(
            result["rows"],
            [
                (-1, 1, "Добавлено", "", "added", -1, 0),
                (2, 3, "Изменено", "before", "after", a.index(b"before"), 6),
                (4, -1, "Удалено", "drop", "", a.index(b"drop"), 4),
                (-1, 6, "Добавлено", "", "append", -1, 0),
            ],
        )
        self.assertIn("Добавлено 2", result["summary"])
        self.assertIn("Удалено 1", result["summary"])
        self.assertIn("Изменено 1", result["summary"])

    def test_utf16_byte_lengths_and_blank_lines(self):
        old = codecs.BOM_UTF16_BE + "Заголовок\r\n🌐\r\n\r\nниз".encode("utf-16-be")
        new = "Заголовок\nтекст\nниз".encode("cp1251")
        result = self.compare(old, new)
        offset = old.index("🌐".encode("utf-16-be"))
        self.assertEqual(
            result["rows"],
            [
                (2, 2, "Изменено", "🌐", "текст", offset, 4),
                (3, -1, "Удалено", "", "", offset + 8, 2),
            ],
        )
        self.assertIn("UTF-16 BE → Windows-1251", result["summary"])

    def test_terminators_bom_and_whitespace(self):
        result = self.compare(codecs.BOM_UTF8 + b"x\r\ny\r", b"x\ny")
        self.assertEqual(result["rows"], [])
        self.assertIn("окончания строк", result["summary"])
        self.assertEqual(self.compare(b"x ", b"x")["rows"], [(1, 1, "Изменено", "x ", "x", 0, 2)])
        self.assertEqual(self.compare(b"", codecs.BOM_UTF8)["rows"], [])
        self.assertEqual(self.compare(b"", b"\n")["rows"], [(-1, 1, "Добавлено", "", "", -1, 0)])
        self.assertEqual(self.compare(b"abc", b"")["rows"], [(1, -1, "Удалено", "abc", "", 0, 3)])

    def test_unreadable_binary_and_limits(self):
        self.assertEqual(diff_text(self.first, self.second), {})
        for data in (
            b"MZ\x90\x00",
            bytes(range(256)),
            b"\0" * 1000,
            b"x" * (MAX_WIDTH + 1),
            b"\n" * (MAX_LINES + 1),
            b"x" * (MAX_BYTES + 1),
        ):
            with self.subTest(size=len(data)):
                self.assertEqual(self.compare(data, b"abc"), {})
                self.assertEqual(self.compare(b"abc", data), {})
        at_limit = (b"x" * (MAX_WIDTH - 1) + b"\n") * (MAX_BYTES // MAX_WIDTH)
        self.assertEqual(len(at_limit), MAX_BYTES)
        self.assertEqual(self.compare(at_limit, at_limit)["rows"], [])

    def test_large_repeated_and_distinct_inputs(self):
        a = b"A\nB\n" * (MAX_LINES // 2)
        b = b"B\nA\n" * (MAX_LINES // 2)
        result = self.compare(a, b)
        self.assertEqual(sorted(r[2] for r in result["rows"]), ["Добавлено", "Удалено"])
        unique = [str(n).encode() for n in range(MAX_LINES)]
        rows = self.compare(b"\n".join(unique), b"\n".join(reversed(unique)))["rows"]
        self.assertEqual(sum(r[0] != -1 for r in rows), MAX_LINES - 1)
        self.assertEqual(sum(r[1] != -1 for r in rows), MAX_LINES - 1)

    def test_alignment_against_small_reference(self):
        def reference(old, new):
            # Simple full-length dynamic programming recurrence on tiny input pairs.
            prev = [0] * (len(new) + 1)
            for a in old:
                current = [0]
                for j, b in enumerate(new):
                    current.append(prev[j] + 1 if a == b else max(prev[j + 1], current[j]))
                prev = current
            return prev[-1]

        seqs = [list(it) for n in range(5) for it in itertools.product([("a",), ("b",)], repeat=n)]
        for old, new in itertools.product(seqs, repeat=2):
            found = list(_matches(old, new))
            self.assertEqual(found.pop(), (len(old), len(new)))
            self.assertEqual(len(found), reference(old, new))
            self.assertTrue(all(old[i] == new[j] for i, j in found))
            self.assertTrue(all(x < a and y < b for (x, y), (a, b) in itertools.pairwise(found)))
