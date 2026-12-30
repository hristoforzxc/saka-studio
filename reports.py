"""Offline reports and atomic user-initiated exports."""

import json
from base64 import b64encode
from html import escape
from pathlib import Path

from PySide6.QtCore import QIODevice, QSaveFile

from analysis import address, human, to_va
from app_info import LOGO, NAME
from data_rows import number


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


def structured_summary(data, *, include_key=True):
    parts = [data["format"]]
    if not data["available"]:
        parts.append("Не удалось сравнить данные.")
    else:
        if data["key"] and include_key:
            parts.append(f'Ключ «{data["key"]}»')
        elif not data["key"] and data["columns"]:
            parts.append("По номеру записи")
        if data["total"]:
            parts.extend((
                f'Изменено {number(data["changed"])}',
                f'Добавлено {number(data["added"])}',
                f'Удалено {number(data["removed"])}',
            ))
        else:
            parts.append("Данные совпадают.")
    return "   ·   ".join(parts)


_HTML_ROWS = 1_000

_STYLE = """
body{max-width:84rem;margin:0 auto;padding:0 3% 2rem;color:#1c2028;background:#fff;
    font:0.9375rem/1.45 'Segoe UI',sans-serif;overflow-wrap:anywhere}
header,header span,nav,.scale{display:flex;align-items:center;flex-wrap:wrap}
header,.scale{justify-content:space-between;gap:.5rem}
header{padding:1rem 0;border-bottom:1px solid #aeb5bf}
header span{gap:.5rem;font-weight:600}header img{width:1.75rem;height:1.75rem}
h1,h2,h3{margin:0;line-height:1.3;font-weight:600;break-after:avoid}
h1{font-size:1.625rem}h2{font-size:1.2rem;padding-top:1.5rem}h3{font-size:1rem;padding-top:1rem}
nav{gap:.25rem 1.25rem;padding-top:1rem}a,summary{color:#134c9d}
a{text-underline-offset:.2em;text-decoration-color:#aeb5bf}a:hover{text-decoration-color:currentColor}
:focus-visible{outline:2px solid #1c65b2;outline-offset:2px}
p,ul,details,.grid{margin:.6rem 0 0}
ul{color:#813b09;padding-left:1.25rem}
.grid{overflow:auto}table{width:100%;border-collapse:collapse}
th,td{text-align:left;vertical-align:top;padding:.375rem .625rem;border-bottom:1px solid #d7dce2}
th{color:#354050;background:#e8ebef;font-weight:600;overflow-wrap:normal}
td,.scale{font:0.875rem/1.45 Consolas,monospace;white-space:pre-wrap}
tr{break-inside:avoid}tbody tr:hover{background:#e4eefb}
.properties td:first-child{width:12rem;font:inherit;color:#525e70;padding-left:0}
.properties thead{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
.chart{display:flex;align-items:flex-end;height:6rem;background:#f1f3f6;margin:.75rem 0 .25rem}
.chart i{flex:1;background:#147162}.chart i:hover{background:#134c9d}
.scale{color:#525e70}summary{cursor:pointer;width:fit-content}
@media screen{
    .grid{container-type:inline-size}
    .wide{min-width:40rem}.address{white-space:nowrap}nav a{padding:.25rem 0}
    .properties td:first-child{width:min(12rem,38vw)}
}
@container (width < 21rem){
    .properties td{display:block;padding:.125rem 0 .375rem}
    .properties td:first-child{width:auto;padding:.375rem 0 0;border:0}
}
@media screen and (width < 58rem) and (min-height:36rem){
    nav{position:sticky;top:0;z-index:1;max-height:6rem;overflow:auto;padding:.5rem 0;
        border-bottom:1px solid #c4c9d0;background:#fff}
    h2{scroll-margin-top:6rem}
}
@media screen and (min-width:58rem){
    body{display:grid;grid-template-columns:11rem minmax(0,1fr);column-gap:1.5rem}
    header{grid-column:1/-1}nav{display:block;position:sticky;top:0;align-self:start;
        max-height:100vh;overflow:auto;box-sizing:border-box;padding:1.25rem .25rem}
    nav a{display:block}
}
@media print{
    nav,footer{display:none}body{max-width:none;margin:0;padding:0}
    td,th{font-size:9pt;padding:.25rem;overflow-wrap:anywhere}.grid{overflow:visible}
    .chart{print-color-adjust:exact}details:not([open]){display:none}
}
"""


def html_report(report):
    def text(value):
        return escape(str(value))

    links = []
    out = []

    def heading(key, title, count=None, *, link=None):
        caption = text(title)
        links.append(f'<a href="#{key}">{text(link) if link else caption}</a>')
        suffix = "" if count is None else f" · {number(count)}"
        out.append(f'<h2 id="{key}">{caption}{suffix}</h2>')

    def table(label, headers, rows, style="wide", addresses=()):
        out.append(f'<div class="grid" role="region" aria-label="{text(label)}" tabindex="0">')
        out.append(f'<table class="{style}"><thead><tr>')
        out.extend(f'<th scope="col">{text(cell)}</th>' for cell in headers)
        out.append("</tr></thead><tbody>")
        for row in rows:
            cells = "".join(
                f'<td class="address">{address(value)}</td>' if i in addresses else f"<td>{text(value)}</td>"
                for i, value in enumerate(row)
            )
            out.append(f"<tr>{cells}</tr>")
        out.append("</tbody></table></div>")

    def block(key, title, headers, items, addresses=(), *, total=None, format_row=None, noun="записей"):
        if not items:
            return
        count = len(items) if total is None else total
        if key:
            heading(key, title, count)
        if count > len(items):
            out.append(
                f"<p>В HTML показаны первые {number(min(_HTML_ROWS, len(items)))} {noun}. "
                f"В JSON сохраняются первые {number(len(items))}.</p>"
            )
        elif count > _HTML_ROWS:
            out.append(
                f"<p>В HTML показаны первые {number(_HTML_ROWS)} записей. "
                "Чтобы сохранить весь индекс, выберите экспорт в JSON.</p>"
            )
        rows = items[:_HTML_ROWS]
        if format_row:
            rows = map(format_row, rows)
        table(title, headers, rows, addresses=addresses)

    if report["warnings"]:
        heading("warnings", "Предупреждения")
        out.append("<ul>")
        out.extend(f"<li>{text(warning)}</li>" for warning in report["warnings"])
        out.append("</ul>")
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
    heading("meta", "Свойства")
    table("Свойства", ["Параметр", "Значение"], meta, "properties")
    if report["heat"]:
        heading("heat", "Энтропия по файлу")
        step = report["step"]
        out.append(f'<p>0–8 бит/байт, шаг {number(step)} Б</p><div class="chart" aria-hidden="true">')
        values = [(address(i * step), v) for i, v in enumerate(report["heat"])]
        for offset, value in values:
            out.append(f'<i title="{offset} · {value} бит/байт" style="height:{12.5 * value:.3f}%"></i>')
        out.append(f'</div><div class="scale"><span>0x0</span><span>{address(report["size"] - 1)}</span></div>')
        out.append("<details><summary>Значения по смещениям</summary>")
        table("Энтропия по файлу", ["Начало блока", "Бит/байт"], values, "entropy")
        out.append("</details>")

    block(
        "bookmarks", "Закладки", ["Смещение", "Заметка"], report["bookmarks"], (0,),
        format_row=lambda item: (item["offset"], item["note"]),
    )
    aliases = report.get("aliases", {})
    block(
        "aliases", "Локальные имена", ["Смещение", "VA", "Имя"],
        sorted(aliases.items(), key=lambda pair: int(pair[0])), (0, 1),
        format_row=lambda pair: (int(pair[0]), to_va(report, int(pair[0])), pair[1]),
    )
    block(
        "sections", "Секции", ["Секция", "Смещение", "Размер, Б", "VA", "Атрибуты"],
        report["sections"], (1, 3),
    )
    block(
        "fields", "Поля заголовков", ["Поле", "Смещение", "Байт", "Значение", "Описание"],
        report.get("fields", ()), (1,),
    )

    def function_row(row):
        name, offset, va, size, source = row
        return aliases.get(str(offset), name), offset, va, size or "—", source

    block(
        "functions", "Функции", ["Имя", "Смещение", "VA", "Байт", "Источник"],
        report.get("functions", ()), (1, 2), format_row=function_row,
    )
    for key, title, headers, addresses in [
        ("symbols", "Символы", ["Тип", "Объект", "Имя", "VA", "Смещение"], (3, 4)),
        ("methods", "Методы .NET", ["Метод", "Смещение", "VA", "MethodDef"], (1, 2)),
        ("resources", "Ресурсы", ["Ресурс", "Смещение", "Размер, Б", "Кодовая страница"], (1,)),
        ("members", "Архив", ["Имя", "Смещение", "Сжато, Б", "Размер, Б", "CRC32"], (1,)),
        ("strings", "Строки", ["Смещение", "Кодировка", "Байт", "Текст"], (0,)),
    ]:
        block(key, title, headers, report[key], addresses)
    if "comparison" in report:
        result = report["comparison"]
        heading("comparison", f'Сравнение с {result["file"]}', link="Сравнение")
        if data := result.get("structured"):
            out.append("<h3>Сравнение данных</h3><p>" + text(structured_summary(data)) + "</p>")
            if data["warning"]:
                out.append("<p>" + text(data["warning"]) + "</p>")
            if data["available"]:
                block(
                    "", "Сравнение данных", ["Изменение", "Путь", "Было", "Стало"],
                    data["rows"], total=data["total"], format_row=lambda item: item[:4],
                )
            out.append("<h3>Побайтное сравнение</h3>")
        if result["changed"]:
            out.append(
                f'<p>Отличающихся байтов — {number(result["changed"])}. '
                f'Диапазонов — {number(result["count"])}. В каждой ячейке до 16 байт.</p>'
            )
        else:
            out.append("<p>Файлы совпадают побайтно.</p>")
        block(
            "", "Диапазоны отличий", ["Смещение", "Длина, Б", "Первый файл", "Второй файл"],
            result["regions"], (0,), total=result["count"], noun="диапазонов",
        )
        if "text" in result:
            lines = result["text"]
            out.append("<h3>Построчное сравнение</h3><p>" + text(lines["summary"]) + "</p>")

            def line_row(row):
                before, after, status, old, new, *_ = row
                return before if before > 0 else "—", after if after > 0 else "—", status, old, new

            block(
                "", "Построчное сравнение", ["Было", "Стало", "Изменение", "Первый файл", "Второй файл"],
                lines["rows"], format_row=line_row,
            )

    logo = b64encode(LOGO.read_bytes()).decode("ascii")
    title = text(report["file"])
    html = f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'">
<title>{NAME} · {title}</title><style>{_STYLE}</style></head><body>
<header><h1>{title}</h1><span><img src="data:image/png;base64,{logo}" alt="">{NAME}</span></header>
<nav id="contents" aria-label="Оглавление">{''.join(links)}</nav>
<main>{''.join(out)}<footer><p><a href="#contents">К оглавлению</a></p></footer></main>
</body></html>"""
    return html.encode("utf8", "replace")
