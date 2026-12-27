"""Portable snapshots of local file metadata, content comparisons and CSV export."""

import csv
import io
import json
import os
import re
from collections import defaultdict
from pathlib import Path, PureWindowsPath

from project_core import (
    MAX_FILES,
    MAX_PATH_CHARS,
    MAX_SOURCES,
    checked_path,
    local_path,
)

SCHEMA = "saka-studio-project"
VERSION = 1
PORTABLE_VERSION = 2
MAX_SNAPSHOT_BYTES = 32 * 1024**2
_FIELDS = {"path", "size", "mtime_ns", "sha256", "kind"}
_FORMULA = re.compile(r"^[\s\x00-\x1f\ufeff\u200b]*[=+@\-＝＋＠－]")


def _path(value):
    # Never resolve, stat or open paths from a snapshot during import.
    if isinstance(value, Path):
        value = str(value)
    if not isinstance(value, str) or not 1 <= len(value) <= MAX_PATH_CHARS:
        raise ValueError("Неверный путь в проекте.")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts or any(ord(c) < 32 for c in value):
        raise ValueError("Проект должен содержать абсолютные пути без переходов «..».")
    return str(local_path(value))


def _member(value: str) -> str:
    """Accept only canonical slash-separated names, without touching the filesystem."""
    error = "В переносимом снимке нужен относительный путь внутри одной папки."
    if not isinstance(value, str) or not 1 <= len(value) <= MAX_PATH_CHARS:
        raise ValueError(error)
    value.encode("utf-8")
    if re.search(r'[\x00-\x1f<>:"\\|?*]', value):
        raise ValueError(error)
    for part in value.split("/"):
        if not part or part.endswith((".", " ")) or PureWindowsPath(part).is_reserved():
            raise ValueError(error)
    return value


def _validate(paths, files, *, portable=False):
    if not isinstance(paths, (list, tuple)) or len(paths) > MAX_SOURCES:
        raise ValueError(f"Ожидается список не более чем из {MAX_SOURCES} источников.")
    if not isinstance(files, (list, tuple)) or len(files) > MAX_FILES:
        raise ValueError(f"Ожидается список не более чем из {MAX_FILES} файлов.")
    sources = {}
    if portable:
        if paths != ["."]:
            raise ValueError("У переносимого снимка должна быть одна относительная корневая папка.")
        sources["."] = "."
    else:
        for value in paths:
            source = _path(value)
            sources.setdefault(os.path.normcase(source), source)

    entries = {}
    for index, row in enumerate(files, 1):
        error = f"Некорректная запись файла № {index} в проекте."
        if not isinstance(row, dict) or row.keys() != _FIELDS:
            raise ValueError(error)
        path = _member(row["path"]) if portable else _path(row["path"])
        key = os.path.normcase(path)
        if key in entries:
            raise ValueError(f"Путь файла № {index} повторяется в проекте.")
        parent = key
        while not portable and parent not in sources:
            parent, name = os.path.split(parent)
            if not name:
                raise ValueError(f"Файл № {index} находится вне источников проекта.")
        size, mtime = row["size"], row["mtime_ns"]
        kind, digest = row["kind"], row["sha256"]
        if type(size) is not int or not 0 <= size < 2**63:
            raise ValueError(error)
        # Windows times can be earlier than the Unix epoch.
        if type(mtime) is not int or not -(2**71) <= mtime < 2**71:
            raise ValueError(error)
        if not isinstance(kind, str) or not 1 <= len(kind) <= 128 or not kind.isprintable():
            raise ValueError(error)
        if not isinstance(digest, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", digest):
            raise ValueError(error)
        entries[key] = {**row, "path": path, "sha256": digest.lower()}
    return {"paths": list(sources.values()), "files": list(entries.values())}


def dump_project(paths, files, *, partial=False, portable=False) -> bytes:
    """Serialize a snapshot without including file contents or application settings."""
    if type(partial) is not bool:
        raise ValueError("Признак неполного проекта должен быть логическим.")
    snapshot = _validate(paths, files)
    if portable:
        if len(paths) != 1 or not checked_path(paths[0]).is_dir():
            raise ValueError("Для переносимого снимка выберите одну папку проекта.")
        root = Path(snapshot["paths"][0])
        snapshot["paths"] = ["."]
        for row in snapshot["files"]:
            row["path"] = _member(Path(row["path"]).relative_to(root).as_posix())
    document = {"schema": SCHEMA, "version": PORTABLE_VERSION if portable else VERSION, **snapshot}
    if partial:
        document["partial"] = True
    data = json.dumps(document, ensure_ascii=False, indent=2).encode("utf-8")
    if len(data) > MAX_SNAPSHOT_BYTES:
        raise ValueError("Размер проекта превышает 32 МиБ.")
    return data


def _unique_keys(pairs):
    obj = dict(pairs)
    if len(pairs) != len(obj):
        raise ValueError("Повторяющийся ключ в JSON проекта.")
    return obj


def read_project(path: str | Path) -> dict:
    """Read only snapshot metadata. Portable paths stay unbound for offline comparisons."""
    with checked_path(path).open("rb") as stream:
        data = stream.read(MAX_SNAPSHOT_BYTES + 1)
    if len(data) > MAX_SNAPSHOT_BYTES:
        raise ValueError("Размер проекта превышает 32 МиБ.")
    try:
        obj = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError) as exc:
        raise ValueError("Некорректный JSON проекта. Требуется UTF-8.") from exc
    if not isinstance(obj, dict) or obj.keys() - {"partial"} != {"schema", "version", "paths", "files"}:
        raise ValueError("Неверная структура проекта.")
    version = obj["version"]
    if obj["schema"] != SCHEMA or type(version) is not int or version not in (VERSION, PORTABLE_VERSION):
        raise ValueError("Неизвестный формат или версия проекта.")
    partial = obj.get("partial", False)
    if type(partial) is not bool:
        raise ValueError("Признак неполного проекта должен быть логическим.")
    portable = version == PORTABLE_VERSION
    result = _validate(obj["paths"], obj["files"], portable=portable)
    if portable:
        result["portable"] = True
    if partial:
        result["partial"] = True
    return result


def bind_project(snapshot: dict, root: str | Path) -> dict:
    """Map validated relative names onto a directory explicitly chosen by the user."""
    if not snapshot.get("portable"):
        raise ValueError("Папку можно указать только для переносимого снимка.")
    base = checked_path(root)
    if not base.is_dir():
        raise ValueError("Выберите папку с файлами переносимого снимка.")
    files = [{**row, "path": str(base / _member(row["path"]))} for row in snapshot["files"]]
    bound = _validate([str(base)], files)
    if snapshot.get("partial"):
        bound["partial"] = True
    return bound


def load_project(path: str | Path, *, root: str | Path | None = None) -> dict:
    """Return absolute project paths. Never infer a base from cwd or the .saka location."""
    snapshot = read_project(path)
    if root is not None:
        return bind_project(snapshot, root)
    if snapshot.get("portable"):
        raise ValueError("Для переносимого снимка укажите папку с исходными файлами.")
    return snapshot


def _fingerprint(row):
    return row["size"], row["sha256"].lower()


def _delta(status, old, new):
    return {
        "path": (new or old)["path"],
        "status": status,
        "old_path": old.get("path", ""),
        "old_size": old.get("size"),
        "size": new.get("size"),
        "old_sha256": old.get("sha256", ""),
        "sha256": new.get("sha256", ""),
    }


def changes(old_files, new_files, *, infer_renames=True) -> list[dict]:
    """Match by path. Only complete inventories can establish unique move candidates."""
    old = {os.path.normcase(row["path"]): row for row in old_files}
    new = {os.path.normcase(row["path"]): row for row in new_files}
    missing, added = defaultdict(list), defaultdict(list)
    if infer_renames:
        for key, row in old.items():
            if key not in new:
                missing[_fingerprint(row)].append(key)
        for key, row in new.items():
            if key not in old:
                added[_fingerprint(row)].append(key)

    result = []
    for key, after in new.items():
        fingerprint = _fingerprint(after)
        if key in old:
            before = old.pop(key)
            if _fingerprint(before) != fingerprint:
                status = "changed"
            elif os.path.normpath(before["path"]) != os.path.normpath(after["path"]):
                status = "renamed"
            else:
                status = "unchanged"
        elif infer_renames and len(missing[fingerprint]) == len(added[fingerprint]) == 1:
            before = old.pop(missing[fingerprint][0])
            status = "renamed"
        else:
            before, status = {}, "added"
        result.append(_delta(status, before, after))
    result.extend(_delta("removed", row, {}) for row in old.values())
    return result


def _cell(value):
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return value
    text = str(value).replace("\x00", "\ufffd")
    # Quoting a CSV cell alone does not stop spreadsheets evaluating formulas.
    if _FORMULA.match(text) or text.startswith(("\t", "\r", "\n")):
        return "'" + text
    return text


def csv_bytes(rows, columns) -> bytes:
    """Export in caller-defined order, preserving line breaks and literal text in cells."""
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=";", quoting=csv.QUOTE_ALL)
    columns = tuple(columns)
    writer.writerow(_cell(title) for _, title in columns)
    for row in rows:
        writer.writerow(_cell(row.get(key)) for key, _ in columns)
    return output.getvalue().encode("utf-8-sig", "replace")
