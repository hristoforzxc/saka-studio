"""One-file, compare-before-replace edits. Tokens and undo contents live in this process only."""

import hashlib
import json
import os
import secrets
import stat
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

from data_rows import MAX_BYTES, xml_rows
from mcp_workspace import Workspace
from text_codec import BOMS, ENCODINGS

EXTENSIONS = (".txt", ".md", ".rst", ".csv", ".tsv", ".json", ".jsonl", ".ndjson", ".xml", ".ini", ".toml")
HISTORY_SIZE = 16


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def invalid_number(_):
    raise ValueError("Недопустимое число JSON.")


def validate(ext: str, text: str) -> None:
    if any(ord(ch) < 32 and ch not in "\r\n\t" for ch in text):
        raise ValueError("Допускается только текст без управляющих символов.")
    try:
        if ext == ".json":
            json.loads(text, parse_constant=invalid_number)
        elif ext in (".jsonl", ".ndjson"):
            for line in text.splitlines():
                if line.strip():
                    json.loads(line, parse_constant=invalid_number)
        elif ext == ".toml":
            tomllib.loads(text)
        elif ext == ".xml":
            from xml.parsers.expat import ExpatError

            try:
                xml_rows(text, "utf-8", 0)
            except ExpatError as exc:
                raise ValueError from exc
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"После замены документ {ext} не проходит проверку формата.") from exc


@dataclass(frozen=True)
class Change:
    path: str
    before: bytes
    after: bytes

    def summary(self):
        return {"path": self.path, "before_sha256": digest(self.before), "after_sha256": digest(self.after)}


class Edits:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace
        self.pending: dict[str, Change] = {}
        self.history: dict[str, Change] = {}

    def preview_patch(self, path, old, new, sha256=""):
        """Preview one unique exact substring replacement in a text document. Copy old from read_text. No disk writes."""
        ext = Path(path).suffix.lower()
        if ext not in EXTENSIONS or Path(path).name.lower() in ("desktop.ini", "autorun.ini"):
            raise ValueError("Изменять можно только документы из списка workspace_info.")
        text, base, meta = self.workspace.text(path, "auto")
        if sha256 and meta["sha256"] != sha256.lower():
            raise ValueError("SHA-256 не совпадает. Повторите read_text.")
        if not old or old == new:
            raise ValueError("Задайте непустой исходный фрагмент и отличающуюся замену.")
        start = text.find(old)
        if start < 0 or text.find(old, start + 1) >= 0:
            raise ValueError(
                "Нужно ровно одно совпадение. Добавьте контекст из read_text, включая окончания строк."
            )
        result = text[:start] + new + text[start + len(old) :]
        validate(ext, result)
        name = meta["encoding"]
        prefix = BOMS[name] if base else b""

        def encode(value):
            return prefix + value.encode(ENCODINGS[name])

        change = Change(path, encode(text), encode(result))
        if digest(change.before) != meta["sha256"] or len(change.after) > MAX_BYTES:
            raise ValueError("Проверьте кодировку и размер результата (до 1 МиБ).")
        key = secrets.token_hex(16)
        if len(self.pending) >= HISTORY_SIZE:
            del self.pending[next(iter(self.pending))]
        self.pending[key] = change
        return {
            **change.summary(),
            "patch_id": key,
            "writable": self.workspace.writable,
            "encoding": name,
            "line": text.count("\n", 0, start) + 1,
            "start": start,
            "old": old,
            "new": new,
            "context_before": text[max(0, start - 100) : start],
            "context_after": text[start + len(old) : start + len(old) + 100],
        }

    def replace(self, name: str, expected: bytes, content: bytes):
        if not self.workspace.writable:
            raise ValueError("Запись выключена. Владелец должен запустить сервер с --allow-write.")
        target = self.workspace.file(name)
        initial = target.stat()
        if not initial.st_mode & stat.S_IWRITE:
            raise ValueError("Файл доступен только для чтения.")
        if self.workspace.read(name) != expected:
            raise ValueError("Файл изменён. Сначала вызовите read_text и preview_patch.")
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".saka-", delete_on_close=False) as tmp:
            tmp.write(content)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            os.chmod(tmp.name, stat.S_IMODE(initial.st_mode) & 0o777)
            if (
                self.workspace.file(name) != target
                or not os.path.samestat(initial, target.stat())
                or self.workspace.read(name) != expected
            ):
                raise ValueError("Во время записи исходный файл изменился.")
            os.replace(tmp.name, target)

    def apply_patch(self, patch_id):
        """Apply a reviewed preview only to the unchanged file. Returns an undo_id valid in this session."""
        if patch_id not in self.pending:
            raise ValueError("Предпросмотр истёк или уже использован. Вызовите preview_patch.")
        change = self.pending[patch_id]
        self.replace(change.path, change.before, change.after)
        del self.pending[patch_id]
        expired = None
        if len(self.history) >= HISTORY_SIZE:
            expired = next(iter(self.history))
            del self.history[expired]
        key = secrets.token_hex(16)
        self.history[key] = change
        return {**change.summary(), "undo_id": key, "expired_undo_id": expired}

    def patch_history(self):
        """List the last 16 undoable edits, newest first. Undo content expires when the server stops."""
        return {"edits": [{"undo_id": k, **v.summary()} for k, v in reversed(self.history.items())]}

    def undo_patch(self, undo_id):
        """Restore original file bytes only if the applied version is still on disk. Undo newest changes first."""
        if undo_id not in self.history:
            raise ValueError("Откат недоступен. См. patch_history.")
        change = self.history[undo_id]
        self.replace(change.path, change.after, change.before)
        del self.history[undo_id]
        return {"path": change.path, "sha256": digest(change.before)}
