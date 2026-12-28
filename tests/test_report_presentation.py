"""Presentation and data boundaries of a standalone HTML export."""

import json
import re
import unittest

from reports import html_report, json_report


def render(**changes):
    report = {
        "file": "данные & тест.bin", "format": "BIN", "size": 4, "arch": "", "entry": -1, "base": -1,
        "entropy": 1, "sampled": False, "sha256": "a" * 64, "meta": {}, "warnings": [], "heat": [],
        "bookmarks": [], "sections": [], "symbols": [], "methods": [], "resources": [], "members": [], "strings": [],
    }
    report.update(changes)
    result = html_report(report).decode("utf8")
    return result, json.loads(json_report(report))


class ReportPresentationTest(unittest.TestCase):
    def test_graph_values_and_warnings_are_readable_without_hover(self):
        html, _ = render(heat=[0.0, 1.0], step=2, warnings=["Неполный индекс <A>"])
        self.assertIn("данные &amp; тест.bin", html)
        self.assertLess(html.index("Неполный индекс &lt;A&gt;"), html.index('id="meta"'))
        self.assertIn('style="height:0.000%"', html)
        self.assertIn("<td>0x00000002</td><td>1.0</td>", html)
        targets = re.findall(r'href="#([a-z]+)"', html)
        self.assertEqual(set(targets), {"contents", "warnings", "meta", "heat"})
        for target in targets:
            self.assertEqual(html.count(f'id="{target}"'), 1)

    def test_table_limit_precedes_rows_and_does_not_truncate_json(self):
        strings = [(i, "UTF-8", 5, f"x{i:04d}") for i in range(1001)]
        html, exported = render(strings=strings)
        self.assertIn("Строки · 1\u202f001", html)
        self.assertLess(html.index("первые 1\u202f000"), html.index("x0000</td>"))
        self.assertIn('class="address">0x000003E7</td>', html)
        self.assertIn("x0999</td>", html)
        self.assertNotIn("x1000</td>", html)
        self.assertEqual(exported["strings"][-1][-1], "x1000")
        self.assertNotIn('href="#heat"', html)

    def test_comparison_distinguishes_displayed_indexed_and_total_ranges(self):
        comparison = {
            "file": "файл <2>", "changed": 15001, "count": 15001,
            "regions": [(i * 2, 1, "41", "42") for i in range(15000)],
            "text": {"summary": "BOM & EOL", "rows": [(-1, 3, "Добавлено", "", "<текст>", -1, 0)]},
        }
        html, _ = render(comparison=comparison)
        self.assertIn("Сравнение с файл &lt;2&gt;", html)
        self.assertIn("Диапазонов — 15\u202f001", html)
        self.assertIn("первые 1\u202f000 диапазонов", html)
        self.assertIn("первые 15\u202f000", html)
        self.assertIn("BOM &amp; EOL", html)
        self.assertIn("<td>—</td><td>3</td><td>Добавлено</td><td></td><td>&lt;текст&gt;</td>", html)
        self.assertNotIn("весь индекс", html)
