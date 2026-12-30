"""Compare tables by record and JSON by path, retaining both source byte ranges."""

import csv
import json
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import NamedTuple

from data_rows import detect_delimiter, guess_format, json_lines, json_rows, tabular
from text_codec import BOMS, ENCODINGS, detect

MAX_BYTES = 8 << 20
MAX_CELLS = 300_000
MAX_RECORDS = 100_000
MAX_NODES = 100_000
MAX_CHANGES = 10_000
MAX_VALUE = 512
FIELDS = (
    "status",
    "path",
    "before",
    "after",
    "offset_a",
    "width_a",
    "offset_b",
    "width_b",
)
KEY_NAMES = ("id", "uuid", "sku", "key", "ид", "код", "артикул")


class Value(NamedTuple):
    text: str
    start: int
    size: int


class Table(NamedTuple):
    header: dict[str, Value]
    records: list[tuple[int, list[Value], int]]


class Changes:
    def __init__(self, kind: str):
        self.result: dict = {
            "format": kind,
            "available": False,
            "warning": "",
            "key": "",
            "columns": [],
            "total": 0,
            "added": 0,
            "removed": 0,
            "changed": 0,
            "truncated": False,
            "preview": False,
            "rows": [],
        }

    def preview(self, value: Value | None, first_change: int) -> str:
        if value is None:
            return ""
        if len(value.text) <= MAX_VALUE:
            return value.text
        self.result["preview"] = True
        span = MAX_VALUE - 24
        start = min(max(first_change - 96, 0), len(value.text) - span)
        end = start + span
        return (
            ("[…] " if start else "") + value.text[start:end] + (" […]" if end < len(value.text) else "")
        )

    def add(self, path: str, a: Value | None, b: Value | None):
        if a is None:
            code, title = "added", "Добавлено"
        elif b is None:
            code, title = "removed", "Удалено"
        else:
            code, title = "changed", "Изменено"
        result = self.result
        result[code] += 1
        result["total"] += 1
        if result["total"] > MAX_CHANGES:
            result["truncated"] = True
            return
        first_change = 0
        if a and b and max(len(a.text), len(b.text)) > MAX_VALUE:
            # A common prefix can be much longer than the visible value.
            for x, y in zip(a.text, b.text, strict=False):
                if x != y:
                    break
                first_change += 1
        result["rows"].append(
            (
                title,
                path,
                self.preview(a, first_change),
                self.preview(b, first_change),
                a.start if a else -1,
                a.size if a else 0,
                b.start if b else -1,
                b.size if b else 0,
            )
        )

    def finish(self) -> dict:
        r = self.result
        r["available"] = True
        messages = [r["warning"]]
        if r["truncated"]:
            messages.append(f"Показаны первые {MAX_CHANGES} отличий. Счётчики учитывают все.")
        if r["preview"]:
            messages.append(f"Значения длиннее {MAX_VALUE} знаков показаны частично.")
        r["warning"] = " ".join(filter(None, messages))
        return r


def _read(path):
    with Path(path).open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("Для сравнения данных размер каждого файла должен быть не больше 8 МиБ.")
    detected = detect(data, False)
    if not detected:
        raise ValueError("Файл пуст или не удалось определить кодировку.")
    name, text = detected
    bom = BOMS.get(name, b"")
    return text, ENCODINGS[name], len(bom) if data.startswith(bom) else 0


def _quote(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def _json_index(source, kind):
    reader = json_lines if kind == "JSONL" else json_rows
    index: dict[str, tuple[object, Value]] = {}
    for start, path, tag, text, width in reader(*source):
        if len(index) >= MAX_NODES:
            raise ValueError(f"В JSON больше {MAX_NODES} узлов.")
        if path in index:
            raise ValueError(f"Повторяется поле JSON {path[:120]}. Проверьте имена полей.")
        # Keep the original spelling for display, including numbers beyond float precision.
        if tag == "Число":
            token: object = Decimal(text)
        elif tag == "Строка":
            text = _quote(text)
            token = text
        elif tag in ("Массив", "Объект"):
            token = None  # Children carry the changes inside a container.
        else:
            token = text
        path.encode("utf-8")
        text.encode("utf-8")
        index[path] = ((tag, token), Value(text, start, width))
    return index


def _json_diff(a, b, changes):
    for path, (token, old) in a.items():
        if path not in b:
            changes.add(path, old, None)
        elif b[path][0] != token:
            changes.add(path, old, b[path][1])
    for path, (_, new) in b.items():
        if path not in a:
            changes.add(path, None, new)


def _table(source, kind):
    text, codec, base = source
    delimiter = "\t" if kind == "TSV" else detect_delimiter(text)
    header: dict[str, Value] = {}
    records: list[tuple[int, list[Value], int]] = []
    for start, line, *values, width in tabular(text, codec, base, delimiter, False, spans=True):
        if not values:
            continue
        if header and len(values) != len(header):
            raise ValueError(f"Строка {line}. Ожидалось полей: {len(header)}, получено: {len(values)}.")
        if len(records) >= MAX_RECORDS or (len(records) + 1) * len(values) > MAX_CELLS:
            raise ValueError(f"В таблице больше {MAX_RECORDS} записей или {MAX_CELLS} ячеек.")
        cells = [Value(*value) for value in values]
        if not header:
            for cell in cells:
                name = cell.text
                if not name.strip() or len(name) > 128 or not name.isprintable():
                    raise ValueError("Проверьте заголовки. Нужны непустые имена до 128 знаков.")
                if name in header:
                    raise ValueError(
                        f"Повторяется заголовок «{name}». Укажите уникальные имена столбцов."
                    )
                header[name] = cell
        else:
            records.append((start, cells, width))
    if not header:
        raise ValueError("В таблице нет заголовков.")
    return Table(header, records)


def _identifier(value: str) -> str:
    return value if value.isidentifier() else _quote(value)


def _index(table: Table, key: str):
    at = list(table.header).index(key) if key else None
    records: dict[str, tuple[int, list[Value], int]] = {}
    for i, record in enumerate(table.records, 1):
        name = record[1][at].text if at is not None else str(i)
        if not name.strip() or len(_quote(name)) > 512:
            raise ValueError(f"Запись {i}. Ключ пуст или длиннее 512 знаков после экранирования.")
        if name in records:
            raise ValueError(f"Запись {i}. Повторяется ключ в столбце «{key}». Выберите другой столбец.")
        records[name] = record
    return records


def _record(table, row):
    start, cells, width = row
    body = {field: cell.text for field, cell in zip(table.header, cells, strict=True)}
    return Value(json.dumps(body, ensure_ascii=False), start, width)


def _match(a: Table, b: Table, key: str, changes: Changes):
    common = [name for name in a.header if name in b.header]
    result = changes.result
    result["columns"] = common
    if key:
        if key not in common:
            raise ValueError("Столбец ключа должен присутствовать в обеих таблицах.")
        result["key"] = key
        return _index(a, key), _index(b, key)
    for candidate in KEY_NAMES:
        matches = [name for name in common if name.casefold() == candidate]
        if len(matches) != 1:
            continue
        try:
            pair = _index(a, matches[0]), _index(b, matches[0])
        except ValueError:
            continue
        result["key"] = matches[0]
        return pair
    result["warning"] = "Уникальный ключ не найден. Записи сопоставлены по порядку."
    return _index(a, ""), _index(b, "")


def _tables(a: Table, b: Table, key: str, changes: Changes):
    old, new = _match(a, b, key, changes)
    key = changes.result["key"]
    left = {name: i for i, name in enumerate(a.header)}
    right = {name: i for i, name in enumerate(b.header)}
    for name in left:
        if name not in right:
            changes.add("Столбец · " + _identifier(name), a.header[name], None)
    for name in right:
        if name not in left:
            changes.add("Столбец · " + _identifier(name), None, b.header[name])
    fields = [(left.get(n), right.get(n), _identifier(n)) for n in left | right if n != key]

    def label(name):
        return _identifier(key) + "=" + _quote(name) if key else "Запись " + name

    for name, row in old.items():
        if name not in new:
            changes.add(label(name), _record(a, row), None)
            continue
        for i, j, field in fields:
            x = row[1][i] if i is not None else None
            y = new[name][1][j] if j is not None else None
            if x is None or y is None or x.text != y.text:
                changes.add(label(name) + " · " + field, x, y)
    for name, row in new.items():
        if name not in old:
            changes.add(label(name), None, _record(b, row))


def diff_structured(first_path, second_path, key: str = "") -> dict:
    """Return {} for other formats. Invalid or over-limit inputs never compare equal."""
    a, b = (guess_format(Path(p).suffix, "") for p in (first_path, second_path))
    tables = {a, b} <= {"CSV", "TSV"}
    if not tables and not (a == b and a in ("JSON", "JSONL")):
        return {}
    changes = Changes(a if a == b else "CSV/TSV")
    try:
        if tables:
            _tables(
                _table(_read(first_path), a),
                _table(_read(second_path), b),
                key,
                changes,
            )
        else:
            if key:
                raise ValueError("Ключ можно выбрать только для CSV и TSV.")
            _json_diff(
                _json_index(_read(first_path), a),
                _json_index(_read(second_path), b),
                changes,
            )
    except (OSError, ValueError, csv.Error, InvalidOperation) as exc:
        if isinstance(exc, json.JSONDecodeError):
            message = f"Ошибка JSON в строке {exc.lineno}, столбце {exc.colno}."
        elif isinstance(exc, UnicodeError):
            message = "Строка JSON содержит непарный суррогат Unicode."
        elif isinstance(exc, InvalidOperation):
            message = "Число JSON выходит за диапазон точного сравнения."
        elif isinstance(exc, csv.Error):
            message = "Проверьте кавычки и длину полей таблицы."
        elif isinstance(exc, OSError):
            message = "Не удалось прочитать файл для сравнения данных."
        else:
            message = str(exc).encode("utf8", "backslashreplace").decode("utf8")[:300]
        changes.result["warning"] = message
        return changes.result
    return changes.finish()
