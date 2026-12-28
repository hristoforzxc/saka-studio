"""Read-only, byte-addressable line comparisons. No GUI or third-party dependencies."""

from collections import Counter
from pathlib import Path

from text_codec import BOMS, ENCODINGS, detect, lines

MAX_BYTES = 1 << 20
MAX_LINES = 10_000
MAX_WIDTH = 8192


def _read(path):
    with Path(path).open("rb") as source:
        data = source.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        return None
    if not data:
        return "Пустой файл", []
    for name, bom in BOMS.items():
        if data == bom:
            return name, []
    result = detect(data, False)
    if result is None:
        return None
    encoding, text = result
    codec = ENCODINGS[encoding]
    bom = BOMS.get(encoding, b"")
    base = len(bom) if data.startswith(bom) else 0
    records = []
    for start, n, body, width in lines(text, codec, base):
        if n > MAX_LINES or len(body) > MAX_WIDTH:
            return None
        records.append((body, start, width or len("\n".encode(codec))))
    return encoding, records


def _matches(old, new):
    """Recover a longest common subsequence without quadratic Python object counts.

    Bit j in row i marks where appending new[j] increases the LCS length for
    old[:i]. The subtraction picks the earliest eligible match between each
    pair of existing increases. At 10,000 lines the table uses at most 10,001
    integers of 10,000 bits each, including on highly repetitive inputs.
    """
    i, j = len(old), len(new)
    prefix = 0
    while prefix < min(i, j) and old[prefix][0] == new[prefix][0]:
        yield prefix, prefix
        prefix += 1
    while min(i, j) > prefix and old[i - 1][0] == new[j - 1][0]:
        i -= 1
        j -= 1
    suffix = i, j
    if i > prefix and j > prefix:
        positions: dict[str, int] = {}
        for at in range(prefix, j):
            key = new[at][0]
            positions[key] = positions.get(key, 0) | (1 << (at - prefix))
        rows = [0]
        for at in range(prefix, i):
            prev = rows[-1]
            choices = prev | positions.get(old[at][0], 0)
            rows.append(choices & ~(choices - ((prev << 1) | 1)))
        backwards = []
        while i > prefix and j > prefix:
            if old[i - 1][0] == new[j - 1][0]:
                i -= 1
                j -= 1
                backwards.append((i, j))
            elif rows[i - prefix] & (1 << (j - prefix - 1)):
                # Dropping new[j-1] would shorten the subsequence. Drop old[i-1].
                i -= 1
            else:
                j -= 1
        yield from reversed(backwards)
    i, j = suffix
    yield from zip(range(i, len(old)), range(j, len(new)), strict=True)
    yield len(old), len(new)


def diff_text(first_path, second_path):
    """Return differing rows and a summary, or {} when only byte comparison is available."""
    try:
        first = _read(first_path)
        if first is None:
            return {}
        second = _read(second_path)
        if second is None:
            return {}
    except (OSError, ValueError):
        return {}
    old_encoding, old = first
    new_encoding, new = second
    rows = []
    totals: Counter[str] = Counter()
    i = j = 0
    for stop_old, stop_new in _matches(old, new):
        # Pair replacements within a single gap. Surplus rows are insertions or deletions.
        while i < stop_old or j < stop_new:
            if i < stop_old:
                before, offset, size = old[i]
                i += 1
                a = i
            else:
                a, before, offset, size = -1, "", -1, 0
            if j < stop_new:
                after = new[j][0]
                j += 1
                b = j
            else:
                b, after = -1, ""
            status = "Добавлено" if a < 0 else "Удалено" if b < 0 else "Изменено"
            rows.append((a, b, status, before, after, offset, size))
            totals[status] += 1
        i, j = stop_old + 1, stop_new + 1
    encoding = old_encoding if old_encoding == new_encoding else f"{old_encoding} → {new_encoding}"
    counts = [f"{name} {totals[name]}" for name in ("Изменено", "Добавлено", "Удалено") if totals[name]]
    changes = "  ·  ".join(counts) or "Строки совпадают"
    summary = f"{encoding}  ·  {changes}. BOM и окончания строк не учитываются."
    return {"rows": rows, "summary": summary}
