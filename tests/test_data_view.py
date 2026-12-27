"""Text preview and structured data regression checks; no user files or visible windows."""

import codecs
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from data_view import (
    MAX_BYTES,
    MAX_COLUMNS,
    MAX_ROWS,
    TEXT_COLUMNS,
    TREE_COLUMNS,
    DataView,
    decode,
    detect,
    read_rows,
)


class DataParsingTest(unittest.TestCase):
    def test_detection_and_byte_positions(self):
        text = "тест 🚇\r\n\nпуть\rзакат"
        for name, marker, codec in (
            ("UTF-8", codecs.BOM_UTF8, "utf-8"),
            ("UTF-16 LE", codecs.BOM_UTF16_LE, "utf-16-le"),
            ("UTF-16 BE", codecs.BOM_UTF16_BE, "utf-16-be"),
            ("UTF-32 LE", codecs.BOM_UTF32_LE, "utf-32-le"),
        ):
            with self.subTest(codec=codec):
                data = marker + text.encode(codec)
                self.assertEqual(detect(data, False), (name, text))
                value, base = decode(data, name, False)
                headers, rows, warning = read_rows(value, name, base, "Текст")
                self.assertFalse(warning)
                self.assertEqual(headers, TEXT_COLUMNS)
                self.assertEqual([r[1] for r in rows], [1, 2, 3, 4])
                self.assertEqual(rows[1][-1], len("\n".encode(codec)))
                for offset, _, size, body, _ in rows:
                    self.assertEqual(data[offset : offset + size].decode(codec), body)
        self.assertIsNone(detect(b"MZ\x90\0" + bytes(range(256)), False))
        self.assertIsNone(detect(b"\0" * 500, False))
        self.assertEqual(detect("Привет".encode("cp1251"), False)[0], "Windows-1251")
        self.assertEqual(detect("Привет".encode("utf-16-le"), False), ("UTF-16 LE", "Привет"))
        self.assertEqual(detect("Путь\nДанные".encode("utf-16-be"), False), ("UTF-16 BE", "Путь\nДанные"))
        self.assertEqual(detect(b"A" * 20 + b"\xf0\x9f", True), ("UTF-8", "A" * 20))

    def test_json_offsets_duplicates_and_escaping(self):
        text = r'{"ключ": [true, 1.00, null, "x\ny"], "ключ":42, "a.b":"\ud800\u0000"}'
        blob = codecs.BOM_UTF16_BE + text.encode("utf-16-be")
        headers, rows, warning = read_rows(text, "UTF-16 BE", 2, "JSON")
        self.assertEqual(headers, TREE_COLUMNS)
        self.assertFalse(warning)
        self.assertEqual([r[1] for r in rows].count("$.ключ"), 2)
        self.assertEqual(rows[3][3], "1.00")
        self.assertEqual(rows[5][3], "x\ny")
        self.assertEqual(rows[-1][1], '$["a.b"]')
        self.assertEqual(rows[-1][3], r"\ud800\u0000")
        for item, token in zip(
            rows, ("{", "[", "true", "1.00", "null", r'"x\ny"', "42", r'"\ud800\u0000"'), strict=True
        ):
            start = item[0]
            self.assertEqual(blob[start : start + item[-1]].decode("utf-16-be"), token)

    def test_invalid_or_overly_deep_data_falls_back_to_text(self):
        for mode, text in (
            ("JSON", "{"),
            ("JSON", "[1,]"),
            ("JSON", "{} trailing"),
            ("JSON", "-Infinity"),
            ("JSON", "[" * 70 + "]" * 70),
            ("JSONL", "{}\nnot-json"),
            ("INI", "[" + "x" * 600 + "]"),
            ("XML", "<tag>"),
            ("XML", "<a>" * 70 + "</a>" * 70),
            ("CSV", '"no end'),
            ("CSV", "x," * MAX_COLUMNS + "x"),
        ):
            with self.subTest(mode=mode, sample=text[:18]):
                headers, rows, warning = read_rows(text, "UTF-8", 0, mode)
                self.assertEqual(headers, TEXT_COLUMNS)
                self.assertIn("Показан текст", warning)
                self.assertEqual(rows[0][3], text.splitlines()[0])

    def test_xml_paths_and_dtd_rejection(self):
        text = '<путь><a id="1">🐈</a><a id="2">А &amp; Б</a></путь>'
        data = text.encode("utf-16-le")
        _, rows, warning = read_rows(text, "UTF-16 LE", 0, "XML")
        self.assertFalse(warning)
        self.assertEqual(rows[-2][3], "А & Б")
        self.assertEqual(rows[-1][1:4], ("/путь/a[2]/@id", "Атрибут", "2"))
        self.assertEqual(rows[-1][0], data.rfind("<a".encode("utf-16-le")))
        for payload in ('<!DOCTYPE x [<!ENTITY n "value">]><x>&n;</x>', '<!DOCTYPE x SYSTEM "no.dtd"><x/>'):
            headers, _, warning = read_rows(payload, "UTF-8", 0, "XML")
            self.assertEqual(headers, TEXT_COLUMNS)
            self.assertIn("DTD", warning)

    def test_csv_multiline_and_tsv_padding(self):
        text = 'name;value\r\n"старт\r\nфиниш";"x;y"\r\nlast'
        _, rows, warning = read_rows(text, "UTF-8", 0, "CSV")
        self.assertFalse(warning)
        self.assertEqual(rows[1][2:4], ("старт\r\nфиниш", "x;y"))
        self.assertEqual(rows[-1], (len(text.encode()) - 4, 4, "last", "", 4))
        head, rows, _ = read_rows("first\nA\tB\tC", "UTF-8", 0, "TSV")
        self.assertEqual(len(head), 5)
        self.assertEqual(rows[0][2:-1], ("first", "", ""))

    def test_json_lines_ini_and_limits(self):
        text = '{"a":1}\r\n\r\n{"b":"кино"}\n{"c":'
        _, rows, warning = read_rows(text, "UTF-8", 0, "JSONL", True)
        self.assertIn("1 МиБ", warning)
        self.assertEqual(rows[-1][1], "[3].b")
        self.assertEqual(rows[-1][0], text.index('"кино"'))
        _, rows, warning = read_rows(";comment\n[Главное]\nЦвет: синий\np=%(untouched)s", "UTF-8", 0, "INI")
        self.assertFalse(warning)
        self.assertEqual(rows[1][1:4], ("Главное/Цвет", "Параметр", "синий"))
        self.assertEqual(rows[-1][3], "%(untouched)s")
        _, rows, warning = read_rows("a\r\n" * (MAX_ROWS + 1), "UTF-8", 0, "Текст")
        self.assertEqual(len(rows), MAX_ROWS)
        self.assertTrue(warning)


class DataViewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="SakaDataTest-")
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "Тест данных.csv"
        self.host = Mock(report={})
        self.view = DataView(self.host)
        self.view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.view.resize(800, 470)
        self.view.show()
        self.addCleanup(self.view.close)

    def test_filter_sort_copy_export_and_jump(self):
        self.path.write_bytes("id;name;price\r\n42;Яблоко;=123\r\n10;Груша;5".encode("cp1251"))
        view = self.view
        self.assertTrue(view.load_path(self.path))
        self.app.processEvents()
        self.assertFalse(view.grab().isNull())
        self.assertEqual(view.mode.currentText(), "CSV")
        self.assertEqual(view.encoding.currentText(), "Windows-1251")
        view.table.sortByColumn(4, Qt.SortOrder.DescendingOrder)
        view.search.setText("ябЛОКО")
        view.listing.first()
        self.assertEqual(len(view.table.grid.order), 1)
        self.assertIn("Яблоко", view.preview.toPlainText())
        view.jump_button.click()
        self.host.navigate.assert_called_once_with(15, "hex", 14)
        with patch.object(QApplication, "clipboard") as clipboard:
            view.copy_button.click()
            clipboard.return_value.setText.assert_called_once_with("42\tЯблоко\t=123")
        exported = view.table.csv_bytes().decode("utf-8-sig")
        self.assertIn("'=123", exported)
        self.assertNotIn("Груша", exported)
        view.mode.setCurrentText("Текст")
        self.assertEqual(view.table.grid.headers, TEXT_COLUMNS)
        self.assertEqual(len(view.table.grid.order), 3)
        view.encoding.setCurrentText("UTF-8")
        self.assertIn("кодировку", view.warning.text())
        self.assertFalse(view.jump_button.isEnabled())
        view.encoding.setCurrentText("Windows-1251")
        self.assertEqual(view.table.grid.rows[1][3], "42;Яблоко;=123")
        self.assertFalse(view.load_path(""))
        self.assertFalse(view.available)
        self.assertFalse(view.raw)
        self.assertFalse(view.table.grid.rows)
        self.assertFalse(view.preview.toPlainText())

    def test_limits_and_stale_files(self):
        self.assertFalse(self.view.load_path(self.path))
        path = self.path.with_suffix(".json")
        path.write_bytes(b'{"k":"' + b"a" * MAX_BYTES + b'"}')
        self.assertTrue(self.view.load_path(path))
        self.assertTrue(self.view.truncated)
        self.assertEqual(len(self.view.raw), MAX_BYTES)
        self.assertEqual(self.view.table.grid.headers, TEXT_COLUMNS)
        self.assertIn("1 МиБ", self.view.warning.text())
        self.host.report = {"stamp": [1, 2, 3, 4]}
        self.assertFalse(self.view.load_path(path))
