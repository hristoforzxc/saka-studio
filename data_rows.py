"""Shared bounded text and table readers with byte positions."""

import csv
import io
import json
import re
from collections import Counter
from collections.abc import Callable, Iterable
from xml.parsers import expat

from text_codec import ENCODINGS, lines


def number(n):
    return f"{n:,}".replace(",", "\u202f")


MAX_BYTES = 1024 * 1024
MAX_ROWS = 10_000
MAX_COLUMNS = 64
MAX_CELLS = 120_000
MAX_DEPTH = 64
MAX_PATH = 512
FORMATS = ("Текст", "JSON", "JSONL", "CSV", "TSV", "XML", "INI")
DELIMITERS = {
    "Авто": None,
    "Запятая  ,": ",",
    "Точка с запятой  ;": ";",
    "Табуляция": "\t",
    "Вертикальная черта  |": "|",
}
TEXT_COLUMNS = ["Смещение", "Строка", "Байт", "Текст"]
TREE_COLUMNS = ["Смещение", "Путь", "Тип", "Значение"]


def guess_format(suffix, text):
    known = {
        ".json": "JSON",
        ".jsonl": "JSONL",
        ".ndjson": "JSONL",
        ".csv": "CSV",
        ".tsv": "TSV",
        ".xml": "XML",
        ".xhtml": "XML",
        ".svg": "XML",
        ".ini": "INI",
        ".cfg": "INI",
    }
    if suffix.lower() in known:
        return known[suffix.lower()]
    prefix = text[:1024].lstrip()
    if prefix.startswith(("{", "[")):
        return "JSON"
    if prefix.startswith("<?xml"):
        return "XML"
    return "Текст"


def text_rows(text, codec, base):
    for start, num, body, width in lines(text, codec, base):
        yield start, num, width, body, width or len("\n".encode(codec))


def ini_rows(text, codec, base):
    section = ""
    for start, n, body, width in lines(text, codec, base):
        clean = body.strip()
        if not clean or clean.startswith((";", "#")):
            continue
        if clean.startswith("[") and clean.endswith("]"):
            section = clean[1:-1].strip()
            check_path(section, 0)
            yield start, section, "Секция", "", width
        else:
            pair = re.split(r"[=:]", clean, maxsplit=1)
            if len(pair) != 2 or not pair[0].strip():
                raise ValueError(f"В строке {n} ожидается запись «ключ=значение» или «ключ:значение».")
            path = (section + "/" if section else "") + pair[0].strip()
            check_path(path, 1)
            yield start, path, "Параметр", pair[1].strip(), width


def detect_delimiter(text):
    # Count consistent multi-field records, including quoted newlines. Bound the sample
    # so trying all four candidates is inexpensive even for a very long first record.
    sample = text[:8192]

    def score(separator):
        widths: Counter[int] = Counter()
        try:
            records = csv.reader(io.StringIO(sample, newline=""), delimiter=separator, strict=True)
            for index, values in enumerate(records):
                if len(values) > 1:
                    widths[len(values)] += 1
                if index >= 19:
                    break
        except csv.Error:
            pass  # A cut-off last record is ignored. The actual parse below is strict.
        return max(widths.values(), default=0), sum(widths.values()), max(widths, default=0)

    return max(",;\t|", key=score)


def _cell_ranges(raw, values, delimiter, codec, start):
    """Recover source spans from csv.reader values, including quotes and escaped quotes."""
    pos = 0
    step = len(delimiter.encode(codec))
    for value in values:
        size = len(value)
        if raw.startswith('"', pos):
            size += 2 + value.count('"')
        end = pos + size
        if end > len(raw) or (end < len(raw) and raw[end] != delimiter):
            raise ValueError("Не удалось определить границы ячейки.")
        width = len(raw[pos:end].encode(codec))
        yield value, start, width
        start += width + step
        pos = end + 1


def tabular(text, codec, base, delimiter, truncated, *, spans=False):
    stream = io.StringIO(text, newline="")
    reader = csv.reader(stream, delimiter=delimiter, strict=True)
    previous, line = 0, 1
    while True:
        try:
            values = next(reader, None)
        except csv.Error as error:
            # The 1 MiB preview may end inside a multi-line field. Keep complete records.
            if truncated and stream.tell() == len(text) and str(error) == "unexpected end of data":
                return
            raise
        if values is None:
            return
        end = stream.tell()
        raw = text[previous:end]
        if len(values) > MAX_COLUMNS:
            raise ValueError(f"В записи со строки {line} больше {MAX_COLUMNS} полей.")
        body = raw.rstrip("\r\n")
        fields = _cell_ranges(body, values, delimiter, codec, base) if spans else values
        yield base, line, *fields, len(body.encode(codec)) or len("\n".encode(codec))
        base += len(raw.encode(codec))
        previous, line = end, reader.line_num + 1


def table_headers(names, width):
    # The first two columns are metadata, never interpreted as user values.
    headers = ["Смещение", "№ строки" if names else "Строка"]
    used = {name.casefold() for name in headers}
    for i in range(width):
        name = " ".join(names[i].split()) if i < len(names) else ""
        name = name or f"Поле {i + 1}"
        if len(name) > 256:
            raise ValueError(
                f"Заголовок поля {i + 1} длиннее 256 знаков. Снимите флажок «Заголовки из первой строки»."
            )
        candidate = name
        suffix = 2
        while candidate.casefold() in used:
            candidate = f"{name} ({suffix})"
            suffix += 1
        used.add(candidate.casefold())
        headers.append(candidate)
    return headers


def check_path(path, depth):
    if depth > MAX_DEPTH:
        raise ValueError(f"Глубина вложения превышает {MAX_DEPTH} уровней.")
    if len(path) > MAX_PATH:
        raise ValueError(f"Путь длиннее {MAX_PATH} знаков.")


def json_rows(text, codec, base, prefix="$"):
    """Walk containers, letting the standard JSON decoder handle string escapes and atomic values."""
    decoder = json.JSONDecoder()
    spaces = re.compile(r"[ \r\n\t]*").match
    pos = previous = 0

    def skip():
        nonlocal pos
        match = spaces(text, pos)
        if match is not None:
            pos = match.end()

    def take(ch):
        nonlocal pos
        skip()
        if text.startswith(ch, pos):
            pos += 1
            return True
        return False

    def require(ch):
        if not take(ch):
            raise json.JSONDecodeError(f"Ожидалось {ch}", text, pos)

    def walk(path, depth):
        nonlocal base, pos, previous
        check_path(path, depth)
        skip()
        base += len(text[previous:pos].encode(codec))
        previous = pos
        token = text[pos : pos + 1]
        if token in ("{", "["):
            obj = token == "{"
            close = "}" if obj else "]"
            pos += 1
            empty = take(close)
            summary = token + ("" if empty else "…") + close
            yield base, path, "Объект" if obj else "Массив", summary, len(token.encode(codec))
            if empty:
                return
            index = 0
            while True:
                if obj:
                    skip()
                    if not text.startswith('"', pos):
                        raise json.JSONDecodeError("Ожидалось имя поля", text, pos)
                    key, pos = decoder.raw_decode(text, pos)
                    if len(key) > MAX_PATH:
                        raise ValueError(f"Имя поля длиннее {MAX_PATH} знаков.")
                    part = (
                        "." + key if key.isidentifier() else "[" + json.dumps(key, ensure_ascii=False) + "]"
                    )
                    require(":")
                else:
                    part = f"[{index}]"
                yield from walk(path + part, depth + 1)
                index += 1
                if take(close):
                    break
                require(",")
            return
        value, pos = decoder.raw_decode(text, pos)
        raw = text[previous:pos]
        if raw in ("NaN", "Infinity", "-Infinity"):
            raise json.JSONDecodeError("Некорректное число", text, previous)
        kind = {str: "Строка", bool: "Логическое", type(None): "null"}.get(type(value), "Число")
        yield base, path, kind, value if isinstance(value, str) else raw, len(raw.encode(codec))

    yield from walk(prefix, 0)
    skip()
    if pos != len(text):
        raise json.JSONDecodeError("Лишние символы", text, pos)


def json_lines(text, codec, base):
    for start, line, body, _ in lines(text, codec, base):
        if body.strip():
            try:
                yield from json_rows(body, codec, start, f"[{line}]")
            except json.JSONDecodeError as err:
                raise ValueError(f"Ошибка JSONL в строке {line}, столбце {err.colno}.") from err


def xml_rows(text, codec, base):
    parser = expat.ParserCreate()
    rows: list[tuple[int, str, str, str, int]] = []
    stack: list[tuple[str, Counter[str], int, list[str]]] = []
    source = text.encode("utf-8")
    previous = 0

    def reject(*_):
        raise ValueError("DTD и внешние сущности отключены.")

    def begin(name, attributes):
        nonlocal previous, base
        if len(rows) + len(attributes) >= MAX_ROWS:
            raise ValueError(f"В XML больше {number(MAX_ROWS)} записей.")
        start = parser.CurrentByteIndex
        base += len(source[previous:start].decode("utf-8").encode(codec))
        previous = start
        if stack:
            parent, counts, _, _ = stack[-1]
            counts[name] += 1
            path = f"{parent}/{name}[{counts[name]}]"
        else:
            path = "/" + name
        check_path(path, len(stack))
        span = len(("<" + name).encode(codec))
        stack.append((path, Counter(), len(rows), []))
        rows.append((base, path, "Элемент", "", span))
        for key, value in attributes.items():
            attr_path = path + "/@" + key
            check_path(attr_path, len(stack))
            rows.append((base, attr_path, "Атрибут", value, span))

    def content(value):
        if stack:
            stack[-1][3].append(value)

    def end(_):
        _, _, index, parts = stack.pop()
        start, path, kind, _, span = rows[index]
        rows[index] = start, path, kind, "".join(parts).strip(), span

    parser.StartDoctypeDeclHandler = parser.ExternalEntityRefHandler = parser.EntityDeclHandler = reject
    parser.StartElementHandler, parser.EndElementHandler = begin, end
    parser.CharacterDataHandler = content
    parser.Parse(text, True)
    return rows


def read_rows(text, encoding, base, mode, truncated=False, *, delimiter=None, first_row_header=False):
    """Return headers, rows (hidden last field is the byte count) and a preview warning."""
    codec = ENCODINGS[encoding]
    warning = "Показано начало файла (до 1 МиБ)." if truncated else ""
    if truncated and mode in ("XML", "JSON"):
        warning = f"Файл {mode} больше 1 МиБ. Показано начало в виде текста."
        mode = "Текст"
    if truncated and mode in ("CSV", "TSV", "JSONL", "INI"):
        # Do not interpret a partially read line as a complete record.
        boundary = max(text.rfind("\n"), text.rfind("\r")) + 1
        if boundary:
            text = text[:boundary]
        else:
            mode = "Текст"
            warning = "Первая строка длиннее 1 МиБ. Показано начало текста."
    headers = TEXT_COLUMNS if mode == "Текст" else TREE_COLUMNS
    try:
        tab = mode in ("CSV", "TSV")
        names = ()
        if tab:
            if delimiter is None:
                delimiter = "\t" if mode == "TSV" else detect_delimiter(text)
            source = tabular(text, codec, base, delimiter, truncated)
            if first_row_header:
                for item in source:
                    if item[1] > MAX_ROWS:
                        raise ValueError(f"В первых {number(MAX_ROWS)} строках нет заголовков.")
                    if len(item) > 3:
                        names = item[2:-1]
                        break
        else:
            readers: dict[str, Callable[[str, str, int], Iterable[tuple[str | int, ...]]]] = {
                "Текст": text_rows,
                "JSON": json_rows,
                "JSONL": json_lines,
                "XML": xml_rows,
                "INI": ini_rows,
            }
            source = readers[mode](text, codec, base)
        records: list[tuple[str | int, ...]] = []
        width = len(names)
        for item in source:
            next_width = max(width, len(item) - 3)
            if len(records) >= MAX_ROWS:
                warning = f"Показаны первые {number(MAX_ROWS)} записей."
                break
            if tab and (len(records) + 1) * next_width > MAX_CELLS:
                warning = f"Таблица показана частично. Лимит просмотра — {number(MAX_CELLS)} ячеек."
                break
            width = next_width
            if mode in ("JSON", "JSONL"):
                # Escaped lone surrogates and NUL must remain printable and exportable.
                item = tuple(
                    x.encode("utf8", "backslashreplace").decode("utf8").replace("\0", "\\u0000")
                    if isinstance(x, str)
                    else x
                    for x in item
                )
            records.append(item)
        if tab:
            width = max(1, width)
            headers = table_headers(names, width)
            records = [(*r[:-1], *([""] * (width + 3 - len(r))), r[-1]) for r in records]
        return headers, records, warning
    except (ValueError, csv.Error, expat.ExpatError) as err:
        if isinstance(err, json.JSONDecodeError):
            warning = f"Ошибка JSON в строке {err.lineno}, столбце {err.colno}."
        elif isinstance(err, expat.ExpatError):
            warning = f"Ошибка XML в строке {err.lineno}, столбце {err.offset + 1}."
        elif isinstance(err, csv.Error):
            warning = "Не удалось прочитать поля таблицы. Проверьте кавычки и длину полей."
        else:
            warning = str(err)[:160]
        headers, records, limit = read_rows(text, encoding, base, "Текст", truncated)
        return headers, records, (warning + " Показан текст. " + limit).strip()
