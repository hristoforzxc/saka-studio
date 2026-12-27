"""Offline reports and atomic user-initiated exports."""

import json
from base64 import b64encode
from html import escape
from pathlib import Path

from PySide6.QtCore import QIODevice, QSaveFile

from analysis import address, human, to_va
from app_info import LOGO, NAME


def write_file(path, data, protected):
    target = Path(path)
    for source in protected:
        if source and Path(source).exists() and target.exists() and target.samefile(source):
            raise ValueError("Для экспорта выберите путь, отличный от открытого файла.")
    out = QSaveFile(str(target))
    if not out.open(QIODevice.OpenModeFlag.WriteOnly):
        raise OSError(out.errorString())
    if out.write(data) != len(data):
        out.cancelWriting()
        raise OSError(out.errorString())
    if not out.commit():
        raise OSError(out.errorString())


def prepare(name, report, notes, diff):
    data = {"file": name, **{key: val for key, val in report.items() if key != "stamp"}}
    data["bookmarks"] = [{"offset": offset, "note": note} for offset, note in notes]
    if diff.data is not None:
        data["comparison"] = {"file": diff.other.name, **diff.data}
    return data


def json_report(report):
    return json.dumps(report, ensure_ascii=False, indent=2).encode("utf8", "backslashreplace")


def html_report(report):
    def text(value):
        return escape(str(value))

    def block(title, headers, items, anchor=""):
        if not items:
            return ""
        heading = "".join(f"<th>{text(cell)}</th>" for cell in headers)
        rows = []
        for item in items[:1000]:
            cells = "".join(f"<td>{text(cell)}</td>" for cell in item)
            rows.append(f"<tr>{cells}</tr>")
        note = (
            "<p>Показаны первые 1 000 записей. Полный индекс доступен в JSON.</p>"
            if len(items) > 1000
            else ""
        )
        key = f' id="{anchor}"' if anchor else ""
        return (
            f"<h2{key}>{text(title)} · {len(items)}</h2>{note}<table><thead><tr>{heading}</tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table>"
        )

    title = text(report["file"])
    entropy = ("≈ " if report["sampled"] else "") + str(report["entropy"])
    meta = [
        ("Формат", report["format"]),
        ("Размер", human(report["size"])),
        ("Архитектура", report["arch"] or "—"),
        ("Точка входа", address(report["entry"])),
        ("Базовый адрес", address(report["base"])),
        ("Энтропия, бит/байт", entropy),
        ("SHA-256", report["sha256"]),
        *report["meta"].items(),
    ]
    chapters = [
        ("meta", "Свойства"),
        ("bookmarks", "Закладки"),
        ("aliases", "Имена"),
        ("sections", "Секции"),
        ("fields", "Заголовки"),
        ("functions", "Функции"),
        ("symbols", "Символы"),
        ("methods", "Методы"),
        ("resources", "Ресурсы"),
        ("members", "Архив"),
        ("strings", "Строки"),
        ("comparison", "Сравнение"),
    ]
    links = "".join(
        f'<a href="#{key}">{caption}</a>' for key, caption in chapters if key == "meta" or report.get(key)
    )
    logo = "data:image/png;base64," + b64encode(LOGO.read_bytes()).decode("ascii")
    out = [
        """<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'">
<title>""",
        NAME + " · ",
        title,
        """</title><style>
body{font:14px/1.5 'Segoe UI',sans-serif;max-width:1240px;margin:2% auto;padding:0 3%;color:#182d44}
nav{position:sticky;top:0;display:flex;flex-wrap:wrap;background:#fff;border-bottom:1px solid #cfd8e4;padding:8px 0;gap:6px 18px}
a{color:#11579c;text-decoration:none}a:hover{text-decoration:underline}h2{scroll-margin-top:90px}
td{font:13px/1.45 Consolas,monospace}tr:hover td{background:#e3effc}td:first-child{color:#155590}
@media print{nav{display:none}body{max-width:none;margin:0;padding:0}td{font-size:9pt}th{background:#fff!important;color:#000!important}}
h1{overflow-wrap:anywhere}h2{margin-top:2em;font-size:19px}small{color:#006855;font-weight:600}
table{border-collapse:collapse;width:100%;font-size:14px}td,th{text-align:left;vertical-align:top;
padding:7px 12px;border-bottom:1px solid #dae5eb;overflow-wrap:anywhere;white-space:pre-wrap}
th{background:#17394a;color:white}tr:nth-child(even){background:#f2f6f9}
tr{break-inside:avoid}h2{break-after:avoid}aside{display:flex;align-items:flex-end;height:94px;background:#eff6f7}
i{background:#198d82;flex:1;margin-right:1px;min-height:1px}
header{display:flex;align-items:center;gap:10px;font-size:18px;font-weight:600}
header img{width:36px;height:36px;border-radius:8px}header small{margin-left:6px;font-size:13px}
</style><body>""",
        f'<header><img src="{logo}" alt="">{NAME}<small>Анализ файла</small></header><h1>',
        title,
        "</h1><nav>",
        links,
        "</nav>",
        block("Свойства", ["Параметр", "Значение"], meta, "meta"),
    ]
    out.extend(f"<p>{text(warning)}</p>" for warning in report["warnings"])
    if report["heat"]:
        out.append("<h2>Энтропия по файлу · 0–8 бит/байт</h2><aside>")
        for index, value in enumerate(report["heat"]):
            out.append(
                f'<i title="{address(index * report["step"])} · {value}" style="height:{12.5 * value:.3f}%"></i>'
            )
        out.append("</aside>")
    out.append(
        block(
            "Закладки",
            ["Смещение", "Заметка"],
            [(address(n["offset"]), n["note"]) for n in report["bookmarks"]],
            "bookmarks",
        )
    )
    aliases = report.get("aliases", {})
    out.append(
        block(
            "Локальные имена",
            ["Смещение", "VA", "Имя"],
            [
                (address(int(k)), address(to_va(report, int(k))), v)
                for k, v in sorted(aliases.items(), key=lambda r: int(r[0]))
            ],
            "aliases",
        )
    )
    out.append(
        block(
            "Секции",
            ["Секция", "Смещение", "Размер", "VA", "Атрибуты"],
            [
                (name, address(off), size, address(va), flags)
                for name, off, size, va, flags in report["sections"]
            ],
            "sections",
        )
    )
    out.append(
        block(
            "Поля заголовков",
            ["Поле", "Смещение", "Байт", "Значение", "Описание"],
            [
                (key, address(off), size, value, desc)
                for key, off, size, value, desc in report.get("fields", ())
            ],
            "fields",
        )
    )
    out.append(
        block(
            "Функции",
            ["Имя", "Смещение", "VA", "Байт", "Источник"],
            [
                (aliases.get(str(off), name), address(off), address(va), size or "—", source)
                for name, off, va, size, source in report.get("functions", ())
            ],
            "functions",
        )
    )
    for kind, title, headers in [
        ("symbols", "Символы", ["Тип", "Объект", "Имя", "VA", "Смещение"]),
        ("methods", "Методы .NET", ["Метод", "Смещение", "VA", "MethodDef"]),
        ("resources", "Ресурсы", ["Ресурс", "Смещение", "Размер", "Кодовая страница"]),
        ("members", "Архив", ["Имя", "Смещение", "Сжато", "Размер", "CRC32"]),
        ("strings", "Строки", ["Смещение", "Кодировка", "Байты", "Текст"]),
    ]:
        columns = {"symbols": (3, 4), "methods": (1, 2), "resources": (1,), "members": (1,), "strings": (0,)}[
            kind
        ]
        items = report[kind]
        if items:
            display = [[address(v) if i in columns else v for i, v in enumerate(r)] for r in items[:1000]]
            out.append(
                block(title, headers, display, kind).replace(
                    f" · {len(display)}</h2>", f" · {len(items)}</h2>", 1
                )
            )
            if len(items) > 1000:
                out.append("<p>Показаны первые 1 000 записей. Полный индекс доступен в JSON.</p>")
    if "comparison" in report:
        result = report["comparison"]
        out.append(
            f'<h2 id="comparison">Сравнение с {text(result["file"])}</h2><p>Различий в байтах {result["changed"]}. '
            f"Диапазонов {result['count']}.</p>"
        )
        out.append(
            block(
                "Фрагменты",
                ["Смещение", "Длина", "Первый файл", "Второй файл"],
                [(address(row[0]), *row[1:]) for row in result["regions"]],
            )
        )
        if "text" in result:
            out.append("<p>" + text(result["text"]["summary"]) + "</p>")
            out.append(
                block(
                    "Построчное сравнение",
                    ["Было", "Стало", "Изменение", "Первый файл", "Второй файл"],
                    [
                        (a if a > 0 else "—", b if b > 0 else "—", status, old, new)
                        for a, b, status, old, new, *_ in result["text"]["rows"]
                    ],
                )
            )
        if result["count"] > len(result["regions"]):
            out.append(f"<p>В индекс попали первые {len(result['regions'])} диапазонов.</p>")
    out.append('<p><a href="#meta">↑ К свойствам файла</a></p></body></html>')
    return "".join(out).encode("utf8", "replace")
