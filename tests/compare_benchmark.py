"""Reproducible comparison fixtures. Run with python tests/compare_benchmark.py."""

import json
import sys
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from structured_diff import diff_structured
from text_diff import diff_text


def fixtures():
    for n in (5000, 50000):
        a = "id,price,stock\n" + "".join(f"{i},{i * 10},{i % 7}\n" for i in range(n))
        b = "stock,id,price\n" + "".join(
            f"{i % 7},{i},{i * 10 + (i == 1234)}\n" for i in reversed(range(n))
        )
        yield f"table-{n}", "csv", a, b, ['id="1234" · price', "12340", "12341"]
    doc = {f"key{i}": i for i in range(1000)}
    a = json.dumps(doc, indent=2)
    b = dict(reversed(list(doc.items())))
    yield "json-order", "json", a, json.dumps(b, indent=2), []
    b["key700"] = 701
    yield "json-minified", "json", a, json.dumps(b, separators=(",", ":")), ["$.key700", "700", "701"]


def measure(root, name, extension, old, new, expected):
    left, right = (root / (s + "." + extension) for s in ("before", "after"))
    left.write_bytes(old.encode())
    right.write_bytes(new.encode())
    lines = diff_text(left, right)
    times = []
    for _ in range(3):
        start = perf_counter()
        data = diff_structured(left, right)
        times.append((perf_counter() - start) * 1000)
        if not data["available"] or data["truncated"] or data["preview"]:
            raise ValueError(data["warning"])
        if data["total"] != int(bool(expected)):
            raise ValueError(name)
        if expected:
            [row] = data["rows"]
            if (
                list(row[1:4]) != expected
                or old[row[4] : row[4] + row[5]] != expected[1]
                or new[row[6] : row[6] + row[7]] != expected[2]
            ):
                raise ValueError(row)
    return {
        "case": name,
        "bytes": [len(old), len(new)],
        "changedLines": len(lines["rows"]) if lines else None,
        "changes": data["total"],
        "medianMs": round(median(times), 2),
        "runs": len(times),
    }


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        print(json.dumps([measure(Path(folder), *case) for case in fixtures()], indent=2))
