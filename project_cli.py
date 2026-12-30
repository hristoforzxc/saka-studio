"""Read-only batch commands, shared by the Python script and windowless Windows EXE."""

import argparse
import json
import os
import sys
from pathlib import Path

from folder_diff import PARTIAL_WARNING, compare_folders
from project_core import (
    MAX_SOURCES,
    MODES,
    _stamp,
    checked_path,
    local_path,
    scan,
    search,
    search_bytes,
)
from project_io import bind_project, changes, csv_bytes, dump_project, read_project
from structured_diff import FIELDS, diff_structured

CHANGE_FIELDS = ("status", "path", "old_path", "size", "old_size", "sha256", "old_sha256")
SNAPSHOT_DIFF_WARNING = (
    "Неполное сравнение снимков. Пропуски могут выглядеть как добавление или удаление. "
    "Поиск переименований по содержимому отключён."
)


class UsageError(ValueError):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse diagnostics can echo the query, arguments and local paths.
        raise UsageError("Проверьте параметры команды. Справка доступна через --help.")


def _parser():
    program = "SakaStudio.exe --project-cli" if getattr(sys, "frozen", False) else "python project_cli.py"
    parser = Parser(
        prog=program, description="saka studio · Работа с файлами, папками и снимками.", allow_abbrev=False
    )
    commands = parser.add_subparsers(dest="command", required=True)
    inventory = commands.add_parser("scan", help="Создать снимок .saka", allow_abbrev=False)
    inventory.add_argument("paths", metavar="PATH", nargs="+", help="Файл или папка, можно указать несколько")
    inventory.add_argument("--portable", action="store_true", help="Относительные пути для одной папки")
    find = commands.add_parser("search", help="Найти текст или байты по снимку", allow_abbrev=False)
    find.add_argument("project", metavar="NAME.saka", help="Снимок локальных файлов")
    find.add_argument("query", metavar="QUERY", help="Точный текст или последовательность HEX")
    find.add_argument("--mode", choices=MODES, default="UTF-8", help="Режим поиска (по умолчанию UTF-8)")
    find.add_argument("--root", metavar="DIR", help="Обязательная папка для переносимого снимка")
    diff = commands.add_parser("diff", help="Сравнить два снимка", allow_abbrev=False)
    diff.add_argument("old", metavar="OLD.saka", help="Исходный снимок")
    diff.add_argument("new", metavar="NEW.saka", help="Новый снимок")
    folders = commands.add_parser(
        "folders", help="Сравнить две папки по относительным путям", allow_abbrev=False
    )
    folders.add_argument("left", metavar="LEFT", help="Исходная папка")
    folders.add_argument("right", metavar="RIGHT", help="Новая папка")
    compare = commands.add_parser(
        "compare", help="Сравнить данные CSV, TSV, JSON или JSONL", allow_abbrev=False
    )
    compare.add_argument("left", metavar="LEFT", help="Исходный файл")
    compare.add_argument("right", metavar="RIGHT", help="Новый файл")
    compare.add_argument("--key", default="", metavar="NAME", help="Имя уникального столбца CSV или TSV")
    for command in (inventory, find, diff, folders, compare):
        command.add_argument(
            "-o",
            "--output",
            required=True,
            metavar="FILE",
            help="Новый файл .saka" if command is inventory else "Новый файл .csv или .json",
        )
    return parser


def _message(text):
    if sys.stderr is not None:
        try:
            print(text, file=sys.stderr)
        except (OSError, ValueError):
            pass  # The GUI build has no console. Preserve exit codes if a pipe closes.


def _output(args):
    path = local_path(args.output)
    if args.command == "scan":
        if path.suffix.lower() != ".saka":
            raise UsageError("Для снимка требуется расширение .saka.")
    elif path.suffix.lower() not in (".json", ".csv"):
        raise UsageError("Для отчёта требуется расширение .json или .csv.")
    checked_path(path.parent)
    if os.path.lexists(path):
        raise FileExistsError
    return path


def _save(path, payload):
    # Exclusive create also prevents overwriting a file created during a long scan.
    stream = path.open("xb")
    try:
        with stream:
            stream.write(payload)
    except (OSError, KeyboardInterrupt):
        path.unlink(missing_ok=True)
        raise


def _run(args):
    output = _output(args)
    partial = False
    if args.command == "scan":
        if len(args.paths) > MAX_SOURCES:
            raise UsageError(f"Можно передать до {MAX_SOURCES} источников.")
        paths = [str(local_path(value)) for value in args.paths]
        if args.portable and (len(paths) != 1 or not checked_path(paths[0]).is_dir()):
            raise UsageError("Для --portable укажите одну папку.")
        result = scan(paths)
        partial = bool(result["errors"] or result["truncated"])
        if partial and not result["files"]:
            _message("Не удалось прочитать файлы источников. Снимок не создан.")
            return 1
        payload = dump_project(paths, result["files"], partial=partial, portable=args.portable)
    else:
        if args.command == "search":
            try:
                search_bytes(args.query, args.mode)
            except ValueError as exc:
                raise UsageError("Проверьте длину и формат поискового запроса.") from exc
            snapshot = read_project(args.project)
            if bool(snapshot.get("portable")) != (args.root is not None):
                raise UsageError("Укажите --root DIR только для переносимого снимка. Для него папка обязательна.")
            if args.root is not None:
                snapshot = bind_project(snapshot, args.root)
            result = search(snapshot["files"], args.query, args.mode)
            partial = bool(snapshot.get("partial", False) or result["errors"] or result["truncated"])
            rows = result["hits"]
            if args.root is not None:
                for hit in rows:
                    hit["path"] = Path(hit["path"]).relative_to(snapshot["paths"][0]).as_posix()
            document = {"hits": rows, "error_count": len(result["errors"]), "truncated": result["truncated"]}
            fields: tuple[str, ...] = ("path", "offset", "length", "preview")
        elif args.command == "compare":
            left, right = checked_path(args.left), checked_path(args.right)
            if not left.is_file() or not right.is_file():
                raise UsageError("Для compare укажите два файла.")
            stamps = [_stamp(path.stat()) for path in (left, right)]
            document = diff_structured(left, right, key=args.key)
            if not document:
                raise UsageError("Укажите две таблицы CSV/TSV, два файла JSON или два файла JSONL/NDJSON.")
            if not document["available"]:
                _message(document["warning"])
                return 1
            if stamps != [_stamp(checked_path(path).stat()) for path in (left, right)]:
                _message("Файл изменился во время сравнения. Отчёт не создан.")
                return 1
            fields = FIELDS
            rows = [dict(zip(fields, row, strict=True)) for row in document.pop("rows")]
            document["changes"] = rows
            partial = document["truncated"] or document["preview"]
        elif args.command == "folders":
            document = compare_folders(args.left, args.right)
            # Local diagnostics can contain absolute paths. Keep exported paths relative.
            document["error_count"] = len(document.pop("errors"))
            partial = document["partial"]
            if partial:
                document["warning"] = PARTIAL_WARNING
            rows = document["changes"]
            fields = CHANGE_FIELDS
        else:
            old = read_project(args.old)
            new = read_project(args.new)
            if old.get("portable") != new.get("portable"):
                raise UsageError("Сравните два переносимых снимка или два снимка с локальными путями.")
            partial = old.get("partial", False) or new.get("partial", False)
            delta = changes(old["files"], new["files"], infer_renames=not partial)
            rows = [row for row in delta if row["status"] != "unchanged"]
            document = {"changes": rows}
            fields = CHANGE_FIELDS
        if output.suffix.lower() == ".csv":
            payload = csv_bytes(rows, [(key, key) for key in fields])
        else:
            if partial:
                document["partial"] = True
            payload = json.dumps(document, ensure_ascii=False, indent=2).encode("utf-8")
    _save(output, payload)
    if partial:
        if args.command == "folders":
            _message(PARTIAL_WARNING)
        elif args.command == "compare":
            _message("В отчёте показана только часть изменений или сокращены длинные значения.")
        elif args.command == "diff":
            _message(SNAPSHOT_DIFF_WARNING)
        else:
            _message(
                "Частичный результат записан. Исходный снимок неполный, файлы пропущены или достигнут лимит."
            )
        return 3
    return 0


def main(argv=None) -> int:
    try:
        try:
            args = _parser().parse_args(argv)
        except SystemExit as exc:  # argparse --help
            return int(exc.code or 0)
        return _run(args)
    except UsageError as exc:
        _message(str(exc))
        return 2
    except FileExistsError:
        _message("Выходной файл уже существует. Выберите новое имя.")
    except (ValueError, OSError, OverflowError):
        _message("Не удалось прочитать источники, проверить снимок или записать результат.")
    except KeyboardInterrupt:
        return 130
    return 1


if __name__ == "__main__":
    sys.exit(main())
