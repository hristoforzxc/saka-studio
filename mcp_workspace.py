"""MCP workspace. The client cannot change the selected directory or access mode."""

import hashlib
import json
import os
import re
import secrets
import stat
from pathlib import Path

import project_core as core
from data_rows import MAX_BYTES, TEXT_COLUMNS, guess_format, read_rows
from project_io import _member, changes
from structured_diff import FIELDS, diff_structured
from text_codec import BOMS, decode, detect
from text_diff import diff_text

SCAN_BYTES = 128 * 1024**2
SNAPSHOTS = 5
PRIVATE = re.compile(
    r"(?:^|[._ -])(?:credentials?|secrets?|passwords?|tokens?|id_rsa|id_ed25519|id_ecdsa|id_dsa|private[._ -]?key)(?:$|[._ -])"
    r"|[.](pem|key|pfx|p12|kdbx|jks|ppk|env|saka)$|^studio[.]ini$",
    re.IGNORECASE,
)


def page(rows: list, start: int, limit: int) -> dict:
    items: list = []
    size = 0
    for row in rows[start : start + limit]:
        size += len(json.dumps(row, ensure_ascii=False).encode("utf8"))
        if size > 64 * 1024:
            if items:
                break
            raise ValueError("Запись больше 64 КиБ. Используйте read_text с указанием start и limit.")
        items.append(row)
    stop = start + len(items)
    return {"items": items, "total": len(rows), "next_start": stop if stop < len(rows) else None}


def allowed(path: Path, info: os.stat_result) -> bool:
    return not (
        path.name.startswith(".")
        or PRIVATE.search(path.name)
        or getattr(info, "st_file_attributes", 0)
        & (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM)
        or (stat.S_ISREG(info.st_mode) and info.st_nlink != 1)
    )


class Workspace:
    def __init__(self, root: Path, writable: bool = False):
        if not root.is_absolute():
            raise ValueError("Задайте полный путь к папке проекта.")
        self.root = core.checked_path(root).resolve(strict=True)
        if not self.root.is_dir() or self.root.parent == self.root or self.root == Path.home():
            raise ValueError("Выберите отдельную папку проекта, а не диск или профиль пользователя.")
        self.identity = self.root.stat()
        self.writable = writable
        self.snapshots: dict[str, tuple[str, list, dict]] = {}

    def resolve(self, path: str, *, folder=False) -> Path:
        result = core.checked_path(self.root)
        if not os.path.samestat(self.identity, result.stat()):
            raise ValueError("Папка проекта заменена. Перезапустите сервер.")
        if path != ".":
            for part in _member(path.replace("\\", "/")).split("/"):
                result = result / part
                info = core._checked_stat(core.local_path(result))
                if not allowed(result, info):
                    raise ValueError("Доступ к служебным файлам и ссылкам закрыт.")
            # Reject Windows short-name aliases, including aliases for excluded files.
            if result.resolve(strict=True) != result:
                raise ValueError("Используйте полное имя из list_files.")
        if result.is_dir() != folder:
            raise ValueError("Укажите папку." if folder else "Укажите файл.")
        return result

    def file(self, path: str) -> Path:
        return self.resolve(path)

    def read(self, path: str, limit: int = MAX_BYTES) -> bytes:
        target = self.file(path)
        info = target.stat()
        if info.st_size > limit:
            raise ValueError(f"Файл больше {limit} байт.")
        return b"".join(core._blocks(target, info, hashlib.sha256()))

    def inventory(self, root: Path, contains: str = "") -> tuple[list, dict]:
        remaining = SCAN_BYTES
        excluded = oversized = 0
        needle = contains.casefold()

        def accept(path, info):
            nonlocal remaining, excluded, oversized
            if path != root and not allowed(path, info):
                excluded += 1
                return False
            if stat.S_ISREG(info.st_mode):
                if needle not in path.relative_to(self.root).as_posix().casefold():
                    return False
                if info.st_size > remaining:
                    oversized += 1
                    return False
                remaining -= info.st_size
            return True

        result = core.scan([str(root)], accept=accept)
        return result["files"], {
            "partial": bool(oversized or result["errors"] or result["truncated"]),
            "excluded": excluded,
            "over_budget": oversized,
            "errors": len(result["errors"]),
        }

    def tree(self, folder: str) -> tuple[list, dict]:
        root = self.resolve(folder, folder=True)
        rows, status = self.inventory(root)
        for row in rows:
            row["path"] = Path(row["path"]).relative_to(root).as_posix()
        return rows, status

    def list_files(self, folder=".", contains="", start=0, limit=50):
        """List files with types, sizes and SHA-256. Filter by a substring of the workspace path."""
        rows, status = self.inventory(self.resolve(folder, folder=True), contains)
        for row in rows:
            row["path"] = Path(row["path"]).relative_to(self.root).as_posix()
        return {**status, **page(rows, start, limit)}

    def inspect_file(self, path):
        """Get the current file size, modification time in ns, detected format and SHA-256."""
        target = self.file(path)
        rows, status = self.inventory(target)
        if not rows or status["partial"]:
            raise ValueError("Не удалось прочесть файл целиком. Проверьте размер и доступность.")
        return {**rows[0], "path": target.relative_to(self.root).as_posix()}

    def text(self, path, encoding):
        data = self.read(path)
        if encoding == "auto":
            found = detect(data, False)
            if found:
                encoding, text = found
            elif not data or data in BOMS.values():
                encoding = next((name for name, bom in BOMS.items() if data == bom), "UTF-8")
                text = ""
            else:
                raise ValueError("Не удалось распознать текст.")
        else:
            text, _ = decode(data, encoding, False)
            if "\0" in text:
                raise ValueError("Обнаружены двоичные данные.")
        bom = BOMS.get(encoding, b"")
        return (
            text,
            len(bom) if data.startswith(bom) else 0,
            {
                "path": path,
                "encoding": encoding,
                "sha256": hashlib.sha256(data).hexdigest(),
            },
        )

    def read_text(self, path, encoding="auto", start=0, limit=4000):
        """Read text preserving line endings. start and limit count Unicode characters from zero."""
        text, _, meta = self.text(path, encoding)
        end = start + limit
        return {
            **meta,
            "text": text[start:end],
            "total": len(text),
            "next_start": end if end < len(text) else None,
        }

    def read_data(self, path, format="auto", encoding="auto", header=False, contains="", start=0, limit=50):
        """Read the Studio data table with byte offsets. header uses the first CSV/TSV record as column names."""
        text, base, meta = self.text(path, encoding)
        mode = guess_format(Path(path).suffix, text) if format == "auto" else format
        columns, rows, warning = read_rows(text, meta["encoding"], base, mode, first_row_header=header)
        if contains:
            needle = contains.casefold()
            rows = [r for r in rows if any(needle in str(c).casefold() for c in r[1:-1])]
        return {
            **meta,
            "format": "text" if columns == TEXT_COLUMNS else mode,
            "columns": [*columns, "byte_length"],
            "warning": warning,
            **page(rows, start, limit),
        }

    def search_project(self, query, folder=".", contains="", encoding="UTF-8", start=0, limit=50):
        """Find literal case-sensitive text. Returns byte offsets and previews. contains filters file paths."""
        core.search_bytes(query, encoding)
        rows, status = self.inventory(self.resolve(folder, folder=True), contains)
        result = core.search(rows, query, encoding)
        if result["errors"] or result["truncated"]:
            status["partial"] = True
            status["errors"] += len(result["errors"])
        for row in result["hits"]:
            row["path"] = Path(row["path"]).relative_to(self.root).as_posix()
        return {**status, **page(result["hits"], start, limit)}

    def compare_files(self, left, right, start=0, limit=50, key="", data_only=False):
        """Compare hashes and lines. CSV/TSV and JSON/JSONL also return structured changes.

        Set data_only to omit raw lines. Use structured.next_start to page structured.items.
        Check structured.available, truncated and preview before interpreting results.
        """
        before, after = self.inspect_file(left), self.inspect_file(right)
        data = diff_structured(self.file(left), self.file(right), key=key)
        if not data and (data_only or key):
            raise ValueError("Укажите две таблицы CSV/TSV, два файла JSON или два файла JSONL/NDJSON.")
        diff = {} if data_only else diff_text(self.file(left), self.file(right))
        if before != self.inspect_file(left) or after != self.inspect_file(right):
            raise ValueError("Во время сравнения файл изменился. Повторите запрос.")
        result = {
            "left": before,
            "right": after,
            "identical": before["sha256"] == after["sha256"],
        }
        if data:
            # The engine counts all differences, even when the row cache reaches its limit.
            window = page(data.pop("rows"), start, limit)
            result["structured"] = {**window, **data, "fields": list(FIELDS)}
        if data_only:
            return result
        return {
            **result,
            "summary": diff.get("summary", "Построчное сравнение недоступно."),
            "columns": ["old_line", "new_line", "status", "before", "after", "offset", "byte_length"],
            **page(diff.get("rows", []), start, limit),
        }

    @staticmethod
    def delta(old, new, start, limit):
        a, first = old
        b, second = new
        partial = first["partial"] or second["partial"]
        rows = [
            r
            for r in changes(a, b, infer_renames=not partial)
            if r["status"] != "unchanged" and (not partial or r["status"] == "changed")
        ]
        return {"partial": partial, "left": first, "right": second, **page(rows, start, limit)}

    def compare_folders(self, left, right, start=0, limit=50):
        """Compare subfolders by relative path and hash. Partial scans show only confirmed changes."""
        return self.delta(self.tree(left), self.tree(right), start, limit)

    def take_snapshot(self, folder="."):
        """Remember file metadata in this session. Keeps the five most recent snapshots. No backup of contents."""
        rows, status = self.tree(folder)
        key = secrets.token_hex(12)
        if len(self.snapshots) >= SNAPSHOTS:
            del self.snapshots[next(iter(self.snapshots))]
        self.snapshots[key] = folder, rows, status
        return {"snapshot_id": key, "folder": folder, "files": len(rows), **status}

    def list_snapshots(self):
        """List available session snapshots and their IDs."""
        return {
            "snapshots": [
                {"snapshot_id": k, "folder": folder, "files": len(rows), **status}
                for k, (folder, rows, status) in self.snapshots.items()
            ]
        }

    def snapshot_changes(self, snapshot_id, start=0, limit=50):
        """Compare a session snapshot with its current folder, including unique renames."""
        if snapshot_id not in self.snapshots:
            raise ValueError("Снимок не найден. См. list_snapshots.")
        folder, rows, status = self.snapshots[snapshot_id]
        return self.delta((rows, status), self.tree(folder), start, limit)
