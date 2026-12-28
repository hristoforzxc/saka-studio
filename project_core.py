"""Bounded read-only project inventory and literal byte search. No Qt imports."""

import codecs
import hashlib
import os
import re
import stat
from collections import deque
from pathlib import Path

MAX_SOURCES = 5_000
MAX_FILES = 5_000
MAX_ENTRIES = 50_000
MAX_PATH_CHARS = 2_048
MAX_BYTES = 16 * 1024**3
MAX_HITS = 5_000
MAX_ERRORS = 100
MAX_QUERY = 65_536
BLOCK_SIZE = 1024**2
ENCODINGS = {"UTF-8": "utf8", "UTF-16 LE": "utf-16-le", "UTF-16 BE": "utf-16-be"}
MODES = (*ENCODINGS, "HEX")


def local_path(value) -> Path:
    """Normalize a local path without opening anything, including during project import."""
    if not isinstance(value, (str, Path)) or not value or "\0" in str(value):
        raise ValueError("Некорректный путь.")
    raw = str(value)
    raw.encode("utf-8")
    if os.name == "nt" and raw.replace("/", "\\").startswith("\\\\"):
        raise ValueError("Сетевые пути и пути устройств не поддерживаются.")
    # GetFullPathNameW strips trailing dots and spaces. Reject such names first
    # so an imported path cannot silently refer to another file.
    original = Path(raw)
    if os.name == "nt" and any(part != ".." and part.endswith((".", " ")) for part in original.parts):
        raise ValueError("Компонент пути заканчивается точкой или пробелом.")
    path = original if original.is_absolute() and ".." not in original.parts else Path(os.path.abspath(raw))
    if len(str(path)) > MAX_PATH_CHARS:
        raise ValueError(f"Путь длиннее {MAX_PATH_CHARS} символов.")
    if os.name == "nt" and (
        not re.fullmatch(r"[a-zA-Z]:", path.drive)
        or any(":" in part or Path(part).is_reserved() for part in path.parts[1:])
    ):
        raise ValueError("Нужен обычный локальный путь без имён устройств и потоков.")
    return path


def _checked_stat(path):
    if os.name == "nt":
        from ctypes import windll

        if windll.kernel32.GetDriveTypeW(path.anchor) == 4:  # DRIVE_REMOTE
            raise ValueError("Сетевые диски не поддерживаются.")
    for item in (*reversed(path.parents), path):
        info = item.lstat()
        if (
            stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError("Пропущена ссылка или точка повторной обработки.")
    if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
        raise ValueError("Ожидался обычный файл или каталог.")
    return info


def checked_path(value) -> Path:
    """Reject paths that lead through symlinks, junctions or other reparse points."""
    path = local_path(value)
    _checked_stat(path)
    return path


_SIGNATURES = (
    (b"MZ", "PE"),
    (b"\x00\x00\x01\x00", "ICO"),
    (b"\x7fELF", "ELF"),
    (b"\0asm", "WebAssembly"),
    (b"dex\n", "DEX"),
    (b"\x89PNG\r\n\x1a\n", "PNG"),
    (b"\xff\xd8\xff", "JPEG"),
    (b"GIF8", "GIF"),
    (b"BM", "BMP"),
    (b"%PDF-", "PDF"),
    (b"SQLite format 3\0", "SQLite"),
    (b"\x1f\x8b", "GZIP"),
    (b"7z\xbc\xaf'\x1c", "7-Zip"),
    (b"Rar!\x1a\x07", "RAR"),
    (b"\xfd7zXZ\0", "XZ"),
    (b"BZh", "BZip2"),
    (b"fLaC", "FLAC"),
    (b"ID3", "MP3"),
    (b"OggS", "Ogg"),
    (b"\x28\xb5\x2f\xfd", "Zstandard"),
    (b"\x1a\x45\xdf\xa3", "Matroska"),
    (codecs.BOM_UTF32_LE, "Текст UTF-32 LE"),
    (codecs.BOM_UTF32_BE, "Текст UTF-32 BE"),
    (codecs.BOM_UTF16_LE, "Текст UTF-16 LE"),
    (codecs.BOM_UTF16_BE, "Текст UTF-16 BE"),
)
_MACH = {
    bytes.fromhex(s)
    for s in ("cefaedfe", "feedface", "cffaedfe", "feedfacf", "cafebabe", "bebafeca", "cafebabf", "bfbafeca")
}


def _kind(path, header):
    if not header:
        return "Пустой файл"
    ext = path.suffix[1:].upper()
    if header.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return ext if ext in {"JAR", "APK", "AAB", "DOCX", "XLSX", "PPTX", "EPUB", "ODT"} else "ZIP"
    if header[:4] == b"\xca\xfe\xba\xbe" and int.from_bytes(header[6:8], "big") >= 45:
        return "Java Class"
    if header[:4] in _MACH:
        return "Mach-O"
    if header[:4] == b"RIFF":
        return {b"WAVE": "WAVE", b"WEBP": "WEBP", b"AVI ": "AVI"}.get(header[8:12], "RIFF")
    if header[4:8] == b"ftyp":
        return "ISO BMFF"
    if header[257:262] == b"ustar":
        return "TAR"
    for magic, name in _SIGNATURES:
        if header.startswith(magic):
            return name
    if ext in {"CSV", "TSV", "JSON", "JSONL", "XML", "YAML", "TOML", "INI", "HTML", "SVG", "MD", "LOG"}:
        return ext
    if not re.search(rb"[\x00-\x08\x0e-\x1f]", header):
        try:
            codecs.utf_8_decode(header, "strict", len(header) < 4096)
            return "Текст UTF-8"
        except UnicodeDecodeError:
            pass
    return "Двоичный файл"


class _Batch:
    def __init__(self):
        self.errors = []
        self.truncated = False
        self.remaining = MAX_BYTES

    def error(self, message, *, limit=False):
        if len(self.errors) < MAX_ERRORS:
            self.errors.append(str(message)[:1024])
        else:
            self.truncated = True
        if limit:
            self.truncated = True

    def reserve(self, path, size):
        if size > self.remaining:
            self.error(f"Файл не помещается в лимит чтения ({MAX_BYTES} байт) — {path}", limit=True)
            return False
        self.remaining -= size
        return True


def _walk(paths, batch, accept=None):
    if len(paths) > MAX_SOURCES:
        batch.error(f"Показаны первые {MAX_SOURCES} источников.", limit=True)
    queue = deque(paths[:MAX_SOURCES])
    seen = set()
    count = len(queue)
    while queue:
        value = queue.popleft()
        try:
            path = local_path(value)
            if path in seen:
                continue
            seen.add(path)
            info = _checked_stat(path)
            if accept is not None and not accept(path, info):
                continue
            if stat.S_ISREG(info.st_mode):
                yield path, info
                continue
            if count >= MAX_ENTRIES:
                batch.error(f"Лимит обхода — {MAX_ENTRIES} путей.", limit=True)
                continue
            children = []
            with os.scandir(path) as directory:
                for entry in directory:
                    if count >= MAX_ENTRIES:
                        batch.error(f"Лимит обхода — {MAX_ENTRIES} путей.", limit=True)
                        break
                    children.append(entry.path)
                    count += 1
            queue.extend(sorted(children, key=str.casefold))
        except (OSError, ValueError) as exc:
            batch.error(f"{value} — {exc}")


def _stamp(info):
    return info.st_size, info.st_mtime_ns, info.st_dev, info.st_ino


def _blocks(path, initial, digest, buffer=None):
    """Finish reading the original extent and verify the opened file and its path."""
    changed = "Файл изменился во время чтения. Обновите проект."
    with path.open("rb") as stream:
        if _stamp(os.fstat(stream.fileno())) != _stamp(initial):
            raise ValueError(changed)
        remaining = initial.st_size
        while remaining:
            count = min(remaining, BLOCK_SIZE)
            if buffer is None:
                block = stream.read(count)
            else:
                # The scanner consumes each view before advancing the generator.
                used = stream.readinto(buffer[:count])
                block = buffer[:used]
            if not block:
                raise ValueError(changed)
            remaining -= len(block)
            digest.update(block)
            yield block
        if _stamp(os.fstat(stream.fileno())) != _stamp(initial) or _stamp(_checked_stat(path)) != _stamp(
            initial
        ):
            raise ValueError(changed)


def scan(paths: list[str], progress=None, *, accept=None) -> dict:
    """Read each distinct path once, retaining separate names for identical content."""
    batch = _Batch()
    files: list[dict] = []
    buffer = memoryview(bytearray(BLOCK_SIZE))
    for path, info in _walk(paths, batch, accept):
        if progress:
            progress(len(files), MAX_BYTES - batch.remaining)
        if len(files) >= MAX_FILES:
            batch.error(f"Показаны первые {MAX_FILES} файлов.", limit=True)
            break
        if not batch.reserve(path, info.st_size):
            continue
        try:
            digest = hashlib.sha256()
            header = b""
            for block in _blocks(path, info, digest, buffer):
                if len(header) < 4096:
                    header += block[: 4096 - len(header)]
            files.append(
                {
                    "path": str(path),
                    "size": info.st_size,
                    "mtime_ns": info.st_mtime_ns,
                    "sha256": digest.hexdigest(),
                    "kind": _kind(path, header),
                }
            )
        except (OSError, ValueError) as exc:
            batch.error(f"{path} — {exc}")
    return {"files": files, "errors": batch.errors, "truncated": batch.truncated}


def search_bytes(query, mode):
    if mode not in MODES:
        raise ValueError("Неизвестный режим поиска.")
    if not isinstance(query, str) or len(query) > MAX_QUERY * 5:
        raise ValueError("Недопустимый запрос.")
    if mode == "HEX":
        try:
            needle = bytes.fromhex(re.sub(r"(?i)0x|\\x|[\s,]", "", query))
        except ValueError:
            raise ValueError("Нужны пары шестнадцатеричных цифр, например 4D 5A.") from None
    else:
        needle = query.encode(ENCODINGS[mode])
    if not needle:
        raise ValueError("Введите последовательность для поиска.")
    if len(needle) > MAX_QUERY:
        raise ValueError(f"Максимальная длина запроса — {MAX_QUERY} байт.")
    return needle


def _preview(data, pos, length, mode):
    if mode == "HEX":
        fragment = data[max(0, pos - 8) : pos + min(24, length + 8)]
        return fragment.hex(" ").upper() + (" …" if length > 24 else "")
    left = min(pos, 32)
    if mode.startswith("UTF-16"):
        left -= left % 2
    value = data[pos - left : pos + min(96, length + 32)].decode(ENCODINGS[mode], "replace")
    return "".join(c if c.isprintable() else "·" for c in value) + ("…" if length > 96 else "")


def _matches(path, info, expected, needle, mode, limit):
    # Keep enough bytes for spanning matches plus left context. Skip matches whose
    # final byte already belonged to the previous block. Include overlaps.
    digest = hashlib.sha256()
    kept = b""
    consumed = 0
    hits: list[dict] = []
    for block in _blocks(path, info, digest):
        if len(hits) > limit:
            continue  # still hash the rest so results always refer to the snapshot
        data = kept + block
        start = max(0, len(kept) - len(needle) + 1)
        while len(hits) <= limit:
            pos = data.find(needle, start)
            if pos < 0:
                break
            hits.append(
                {
                    "path": str(path),
                    "offset": consumed - len(kept) + pos,
                    "length": len(needle),
                    "preview": _preview(data, pos, len(needle), mode),
                }
            )
            start = pos + 1
        consumed += len(block)
        kept = data[-(len(needle) - 1 + 32) :]
    if digest.hexdigest() != expected:
        raise ValueError("Содержимое файла изменилось. Обновите проект.")
    return hits


def search(files: list[dict], query: str, mode: str, progress=None) -> dict:
    """Search a project snapshot. Never publish stale matches from changed files."""
    needle = search_bytes(query, mode)
    batch = _Batch()
    hits: list[dict] = []
    seen = set()
    if len(files) > MAX_FILES:
        batch.error(f"Поиск ограничен первыми {MAX_FILES} файлами.", limit=True)
    for i, row in enumerate(files[:MAX_FILES]):
        if progress:
            progress(i, MAX_BYTES - batch.remaining)
        name = row.get("path") if isinstance(row, dict) else None
        try:
            path = local_path(name)
            if path in seen:
                continue
            seen.add(path)
            info = _checked_stat(path)
            if not stat.S_ISREG(info.st_mode) or (info.st_size, info.st_mtime_ns) != (
                row.get("size"),
                row.get("mtime_ns"),
            ):
                raise ValueError("Файл изменился. Обновите проект.")
            if not batch.reserve(path, info.st_size):
                continue
            limit = MAX_HITS - len(hits)
            found = _matches(path, info, row.get("sha256"), needle, mode, limit)
            hits.extend(found[:limit])
            if len(found) > limit:
                batch.error(f"Показаны первые {MAX_HITS} совпадений.", limit=True)
                break
        except (OSError, ValueError) as exc:
            batch.error(f"{name} — {exc}")
    return {"hits": hits, "errors": batch.errors, "truncated": batch.truncated}
