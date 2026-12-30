"""Exercise the packaged GUI and its workers without displaying windows or editing the user profile."""

import hashlib
import json
import logging
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

from PySide6.QtCore import QEventLoop, Qt

logger = logging.getLogger(__name__)


def run(app, output=None):
    import zipfile

    from analysis import to_offset, to_va
    from app_info import NAME
    from project_io import load_project, read_project
    from quickjump import QuickJump, matches
    from reports import html_report, json_report, prepare, write_file
    from studio import Studio, profile_path
    from workbench import DEMO

    errors = []
    checks: list[str] = []
    result: dict[str, object] = {"checks": checks}
    original = sys.excepthook

    def handle(*args):
        errors.append("".join(traceback.format_exception(*args)))

    def verify(value, name):
        if not value:
            raise RuntimeError(name)
        checks.append(name)

    def jump(text):
        dlg = QuickJump(w)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        dlg.query.setText(text)
        dlg.query.returnPressed.emit()
        dlg.deleteLater()
        wait()

    def wait():
        if w is None:
            raise RuntimeError("No window to process events")
        deadline = time.monotonic() + 120
        cycles = 0
        while cycles < 4 or w.job.process is not None or w.discovery.process is not None:
            app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
            if errors:
                raise RuntimeError(errors[0])
            if w.notice.isVisible():
                raise RuntimeError(w.error.text())
            if time.monotonic() > deadline:
                raise TimeoutError(w.activity.text())
            time.sleep(0.01)
            cycles += 1

    sys.excepthook = handle
    w = None
    try:
        with tempfile.TemporaryDirectory(prefix="SakaCheck-", ignore_cleanup_errors=True) as temp:
            work = Path(temp)
            try:
                w = Studio(settings_file=work / "test.ini")
                w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
                w.resize(1280, 720)
                w.show()
                wait()
                verify(
                    w.windowTitle() == app.applicationName() == w.brand.text() == NAME
                    and not w.brand.icon().pixmap(20, 20).isNull()
                    and w.home.no_recent.isVisible(),
                    "product name and icon",
                )
                verify(
                    w.current == "home" and not w.report and not w.toolbar.isVisible()
                    and not w.save_action.isEnabled(),
                    "start without a document",
                )
                w.go("folders")
                verify(not w.save_action.isEnabled() and w.folders.listing.isHidden(), "no empty export")
                w.history(-1)
                verify(w.current == "home" and w.home.open_button.isVisible(), "back to start")
                previous = work / "NEON Studio" / "studio.ini"
                previous.parent.mkdir()
                previous.write_bytes(b"[General]\nseenDemo=true\n")
                copied = profile_path(work)
                preserved = copied.read_bytes() == previous.read_bytes()
                copied.write_bytes(b"[General]\nseenDemo=false\n")
                verify(
                    preserved
                    and profile_path(work) == work / NAME / "studio.ini"
                    and copied.read_bytes() != previous.read_bytes(),
                    "preserve previous profile",
                )
                w.home.example_button.click()
                wait()
                verify(w.windowTitle().endswith(" — " + NAME), "document title")
                report = w.report
                result.update(
                    engine=report["engine"],
                    format=report["format"],
                    functions=len(w.navigator.bounds),
                    fields=len(report["fields"]),
                    instructions=len(w.code.raw_rows),
                    catalog=len(w.catalog.records),
                )
                verify(w.current == "code" and w.code.raw_rows and report["engine"] == "Sakust", "open demo")
                verify(report["sha256"] == hashlib.sha256(DEMO.read_bytes()).hexdigest(), "SHA-256")
                verify(
                    w.display_name == DEMO.name and w.overview.digest.toPlainText() == report["sha256"]
                    and not w.home.recent.grid.rows and w.toolbar.isVisible(),
                    "sample name and full digest",
                )
                verify(
                    w.position == report["start"]
                    and to_offset(report, to_va(report, w.position)) == w.position,
                    "entry VA",
                )
                verify(bool(report["fields"]) and bool(w.navigator.bounds), "headers and functions")
                i = next(
                    i for i, r in enumerate(w.code.raw_rows) if r[6] == "branch" and r[8] in w.code.indices
                )
                w.code.table.selectRow(i)
                r = w.code.table.current()
                verify(
                    w.outputs.model.selected == r[0] and w.outputs.model.length == len(bytes.fromhex(r[2])),
                    "linked bytes",
                )
                w.code.toggle_graph()
                wait()
                verify(
                    w.code.graph_mode and r[0] in w.code.graph.nodes and len(w.code.graph.nodes) > 1,
                    "flow graph",
                )
                w.code.references()
                verify(bool(w.outputs.refs.grid.rows) and w.outputs.currentIndex() == 1, "local references")
                w.code.toggle_graph()
                w.code.follow()
                wait()
                verify(w.position == r[8], "direct jump")
                w.history(-1)
                wait()
                verify(w.position == r[0], "back")
                w.store_notes({r[0]: "Тест <note>"})
                w.notes.table.selectRow(0)
                verify(w.edit_bookmark.isEnabled() and w.delete_bookmark.isEnabled(), "selected bookmark")
                w.notes.search.setText("нет совпадений")
                w.notes.apply_filter()
                verify(
                    not w.notes.table.grid.order and not w.edit_bookmark.isEnabled()
                    and not w.delete_bookmark.isEnabled(),
                    "filtered bookmark actions",
                )
                w.notes.search.clear()
                w.notes.apply_filter()
                jump("тест <note>")
                verify(w.current == "hex" and w.position == r[0], "jump to bookmark")
                jump(f"VA:0x{report['entry']:X}")
                verify(w.current == "code" and w.position == report["start"], "quick VA")
                jump(f"RVA:0x{r[1] - report['base']:X}")
                verify(w.position == r[0] and w.code.table.current()[0] == r[0], "quick RVA")
                jump("file:0x10")
                verify(w.position == 16 and w.current == "hex", "quick file offset")
                w.history(-1)
                wait()
                verify(w.current == "code" and w.position == r[0], "HEX to code history")
                invalid = matches(w, "VA:0xFFFFFFFFFFFFFFFF")
                verify(not invalid, "unmapped VA")
                annotation = work / "Разметка.json"
                w.navigator.aliases[str(r[0])] = "ветвление_пример"
                write_file(annotation, w.annotation_bytes(), [DEMO])
                w.navigator.aliases.clear()
                w.store_notes({0: "Сохранить"})
                w.load_annotations(annotation)
                verify(
                    dict(w.notes_data) == {0: "Сохранить", r[0]: "Тест <note>"}
                    and w.navigator.names[r[0]] == "ветвление_пример",
                    "merge annotations",
                )
                jump("ветвление_пример")
                verify(w.current == "code" and w.position == r[0], "jump to local name")
                w.focus_search()
                w.code.find_query.setText("call")
                w.find_next(False)
                a = w.position
                w.find_next(False)
                b = w.position
                w.find_next(True)
                verify(
                    a != b and a == w.position and len(w.code.table.hits) > 1,
                    "listing search in both directions",
                )
                w.code.find_query.setText("ветвление_пример")
                w.find_next(False)
                w.escape()
                verify(
                    w.position == r[0] and not w.code.find_bar.isVisible() and not w.code.table.hits,
                    "find annotation and close search",
                )
                w.dark_action.trigger()
                w.focus_action.trigger()
                w.focus_action.trigger()
                wait()
                verify(
                    w.theme == "dark" and all(d.isVisible() for d in w.docks) and not w.grab().isNull(),
                    "theme and panels",
                )
                w.go("fields")
                w.fields.table.selectRow(0)
                w.fields.table.picked.emit(w.fields.table.current())
                verify(w.current == "hex" and w.position == 0 and w.hex.model.length == 2, "field to bytes")
                w.hex.query.setText("4D5A")
                w.hex.search()
                wait()
                verify(w.hex.last_hit == 0, "byte search")
                w.diff.compare(DEMO)
                wait()
                verify(
                    w.diff.data is not None and w.diff.data["changed"] == 0 and w.diff.data["count"] == 0,
                    "identical files",
                )
                verify(w.diff.stack.isHidden() and w.diff.pick.isVisible(), "hide empty comparison table")
                data = prepare(
                    w.display_name, dict(report, aliases=w.navigator.aliases), w.notes_data, w.diff
                )
                html = html_report(data).decode("utf8")
                verify(f"<title>{NAME} · " in html and 'src="data:image/png;base64,' in html, "report logo")
                verify(
                    json.loads(json_report(data))["bookmarks"][1]["offset"] == r[0]
                    and "&lt;note&gt;" in html
                    and "ветвление_пример" in html
                    and all(
                        f'id="{part}"' in html for part in ("fields", "aliases", "functions", "comparison")
                    ),
                    "reports",
                )
                p = work / "Пример с пробелом.bin"
                p.write_bytes("Привет, мир!".encode() + b"\x00" + "Привет, мир!".encode("utf-16-le"))
                w.open_path(p)
                w.escape()
                wait()
                verify(
                    w.path == DEMO and w.report is report and not w.job.process, "cancel preserves document"
                )
                w.open_path(work / "отсутствует")
                verify(w.notice.isVisible() and w.report is report, "unavailable file")
                w.escape()
                w.open_path(p)
                wait()
                verify(w.report["size"] == p.stat().st_size and w.path == p, "Unicode path")
                verify(
                    w.report["strings"]
                    == [[0, "UTF-8", 21, "Привет, мир!"], [22, "UTF-16 LE", 24, "Привет, мир!"]],
                    "Sakust UTF-8 and UTF-16",
                )
                w.load_annotations(annotation)
                verify(
                    w.notice.isVisible() and not w.notes_data and not w.navigator.aliases,
                    "reject mismatched SHA-256",
                )
                w.escape()
                jump("utf-16 привет")
                verify(
                    w.current == "hex" and w.position == 22 and w.hex.model.length == 24,
                    "jump to Unicode string",
                )
                bundle = work / "Архив.zip"
                with zipfile.ZipFile(bundle, "w") as f:
                    f.writestr("samples/запись.txt", "Содержимое")
                w.open_path(bundle)
                wait()
                jump("запись.txt")
                verify(
                    w.path is not None and w.path.read_text(encoding="utf8") == "Содержимое" and len(w.parents) == 1,
                    "quick archive member",
                )
                w.open_parent()
                wait()
                verify(w.path == bundle and w.current == "archive", "return to archive")
                w.right_dock.hide()
                w.close()
                app.processEvents()
                w = Studio(settings_file=work / "test.ini")
                w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
                w.show()
                wait()
                w.open_demo()
                wait()
                verify(
                    w.theme == "dark" and w.right_dock.isHidden() and not w.left_dock.isHidden(),
                    "restore layout",
                )
                verify(
                    dict(w.notes_data)[r[0]] == "Тест <note>"
                    and w.navigator.names[r[0]] == "ветвление_пример",
                    "restore annotations",
                )
                w.reset_layout()
                wait()
                verify(all(d.isVisible() for d in w.docks), "reset layout")
                w.clear_document()
                wait()
                verify(not w.report and not w.code.raw_rows and not w.outputs.model.total, "close")
                folder = work / "Проект с пробелом"
                nested = folder / "data"
                nested.mkdir(parents=True)
                first, second, third = folder / "a.txt", folder / "b.txt", nested / "настройки.json"
                first.write_bytes("Копия файла".encode())
                second.write_bytes(first.read_bytes())
                third.write_bytes('{"ключ":"значение","enabled":true}'.encode())
                w.open_files([str(folder)])
                wait()
                project = w.project
                verify(
                    w.current == "project"
                    and len(project.files) == 3
                    and not project.issues
                    and not w.report,
                    "folder and subdirectory",
                )
                project.by_copy.setCurrentIndex(1)
                verify(
                    len(project.inventory.table.grid.rows) == 2
                    and {r[3] for r in project.inventory.table.grid.rows} == {2},
                    "duplicates by content",
                )
                from PySide6.QtCore import QItemSelectionModel

                table = project.inventory.table
                table.selectRow(0)
                table.selectionModel().select(
                    table.grid.index(1, 0),
                    QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
                )
                project.pair_btn.click()
                wait()
                verify(
                    w.current == "diff" and w.diff.data is not None and w.diff.data["changed"] == 0,
                    "project selection to comparison",
                )
                w.history(-1)
                wait()
                verify(w.current == "project" and len(project.files) == 3, "return to project")
                project.scope.setCurrentIndex(1)
                project.query.setText("Копия")
                project.query.returnPressed.emit()
                wait()
                verify(len(project.hits.table.grid.rows) == 2, "search filtered files")
                project.scope.setCurrentIndex(0)
                project.query.setText("значение")
                project.find_btn.click()
                wait()
                hits = project.hits.table.grid.rows
                verify(
                    len(hits) == 1
                    and hits[0][1] == third.read_bytes().find("значение".encode())
                    and hits[0][-1] == str(third),
                    "project search in UTF-8",
                )
                project.hits.table.picked.emit(hits[0])
                wait()
                verify(
                    w.current == "hex"
                    and w.path == third
                    and w.position == hits[0][1]
                    and w.hex.model.length == len("значение".encode()),
                    "search result to byte range",
                )
                w.go("data_view")
                w.focus_search()
                w.data_view.search.setText("значение")
                w.data_view.listing.first()
                verify(
                    w.current == "data_view"
                    and len(w.data_view.table.grid.order) == 1
                    and w.data_view.preview.toPlainText() == "значение",
                    "JSON preview and filter",
                )
                verify(
                    w.navigator.text_index and len(w.navigator.parts.grid.rows) == 3,
                    "structured navigation index",
                )
                w.navigator.parts.picked.emit(w.navigator.parts.grid.rows[2])
                verify(
                    w.data_view.table.current()[1] == "$.enabled"
                    and w.data_view.preview.toPlainText() == "true",
                    "navigate to JSON field outside filter",
                )
                w.navigator.parts.picked.emit(w.navigator.parts.grid.rows[1])
                w.data_view.jump_button.click()
                wait()
                verify(
                    w.current == "hex"
                    and w.position == hits[0][1] - 1
                    and w.hex.model.length == hits[0][2] + 2,
                    "JSON value to original bytes",
                )
                w.go("project")
                snapshot = work / "before.saka"
                project.save_snapshot(snapshot)
                wait()
                portable = work / "portable.saka"
                project.save_snapshot(portable, portable=True)
                wait()
                metadata = read_project(portable)
                verify(
                    metadata.get("portable") and project.portable and metadata["paths"] == ["."]
                    and {item["path"] for item in metadata["files"]} == {"a.txt", "b.txt", "data/настройки.json"},
                    "portable snapshot with relative paths",
                )
                try:
                    load_project(portable)
                except ValueError as error:
                    verify("папку" in str(error), "portable snapshot needs an explicit root")
                else:
                    raise RuntimeError("portable snapshot opened without a root")
                moved = shutil.copytree(folder, work / "Копия проекта")
                bound = load_project(portable, root=moved)
                project.set_data(bound["paths"], bound["files"], [], False, portable, portable=True)
                verify(
                    project.paths == [str(moved)] and len(project.files) == 3 and not w.job.process
                    and all(Path(item["path"]).is_relative_to(moved) for item in project.files),
                    "relocate portable snapshot without scanning",
                )
                project.query.setText("значение")
                project.find_btn.click()
                wait()
                relocated = project.hits.table.grid.rows
                verify(
                    len(relocated) == 1 and relocated[0][-1] == str(moved / "data" / third.name),
                    "search relocated portable project",
                )
                project.refresh()
                wait()
                verify(
                    project.portable and project.source_file == portable and not project.delta.table.grid.rows,
                    "refresh keeps portable snapshot type",
                )
                project.clear()
                w.open_files([str(snapshot)])
                wait()
                verify(
                    len(project.files) == 3 and not w.job.process and project.source_file,
                    "save and reopen snapshot",
                )
                existing = project.files
                project.refresh()
                w.escape()
                wait()
                verify(project.files is existing and not w.job.process, "cancel rescan preserves snapshot")
                project.save_snapshot(first)
                verify(
                    w.notice.isVisible() and first.read_bytes() == second.read_bytes(),
                    "protect project files from export",
                )
                w.escape()
                first.write_text("Обновление", encoding="utf8")
                second.rename(folder / "renamed.txt")
                third.unlink()
                (folder / "new.csv").write_bytes(b"id;price\r\nbanana;150\r\n")
                w.reload()
                wait()
                verify(
                    {r[0] for r in project.delta.table.grid.rows}
                    == {"Изменён", "Удалён", "Добавлен", "Переименован"},
                    "compare four kinds of changes",
                )
                project.by_kind.setCurrentText("CSV")
                project.inventory.table.picked.emit(project.inventory.table.grid.rows[0])
                wait()
                verify(
                    w.current == "data_view"
                    and w.data_view.mode.currentText() == "CSV"
                    and w.data_view.table.grid.rows[1][2:4] == ("banana", "150"),
                    "CSV automatic view",
                )
                w.data_view.delimiter.setCurrentIndex(1)
                verify(w.data_view.table.grid.rows[0][2] == "id;price", "manual CSV delimiter")
                w.data_view.delimiter.setCurrentIndex(2)
                w.data_view.first_row_header.setChecked(True)
                verify(
                    w.data_view.table.grid.headers == ["Смещение", "№ строки", "id", "price"]
                    and len(w.navigator.parts.grid.rows) == 1
                    and "banana" in w.navigator.parts.grid.rows[0][0],
                    "CSV column names and navigator refresh",
                )
                w.clear_document()
                wait()
                verify(
                    w.current == "project" and len(project.files) == 3 and not w.data_view.available,
                    "close file preserves project",
                )
                revision = work / "новая таблица.csv"
                revision.write_bytes(b"id;price\r\norange;140\r\nbanana;150\r\n")
                w.open_files([str(folder / "new.csv"), str(revision)])
                wait()
                verify(
                    w.diff.view.currentIndex() == 2 and w.diff.data is not None
                    and w.diff.data["structured"]["key"] == "id"
                    and w.diff.data["structured"]["added"] == 1
                    and w.diff.data_rows.isVisible(),
                    "match records by id despite insertion",
                )
                w.focus_search()
                w.diff.search.setText("orange")
                w.find_next(False)
                verify(w.diff.data_rows.table.current()[4] == -1, "find a new record before filter timeout")
                w.diff.key.activated.emit(w.diff.key.findData("price"))
                wait()
                verify(
                    w.diff.data is not None and w.diff.key.currentData() == w.diff.data["structured"]["key"] == "price",
                    "compare again with an explicit key",
                )
                w.diff.view.setCurrentIndex(1)
                verify(
                    w.current == "diff"
                    and w.diff.view.currentIndex() == 1
                    and len(w.diff.text_rows.table.grid.rows) == 1
                    and w.diff.text_rows.table.grid.rows[0][4] == "orange;140",
                    "align inserted text line",
                )
                html = html_report(prepare(w.display_name, w.report, [], w.diff)).decode("utf-8")
                verify("orange;140" in html and "Построчное сравнение" in html, "text differences in HTML")
                verify("Сравнение данных" in html and "Ключ «price»" in html, "keyed differences in HTML")
                w.diff.view.setCurrentIndex(0)
                verify(
                    w.diff.listing.isVisible() and w.diff.listing.table.grid.rows,
                    "switch back to byte comparison",
                )
                w.reload()
                wait()
                verify(
                    w.diff.other == revision and w.diff.data is not None and w.diff.data["changed"]
                    and w.diff.key.currentData() == "price",
                    "reload both sides of a comparison",
                )
                source_json, updated = work / "исходный.json", work / "правка.json"
                source_json.write_bytes(b'{"name":"a","value":100}')
                updated.write_bytes(b'{"value":120, "name":"a"}')
                w.open_files([str(source_json), str(updated)])
                wait()
                w.find_next(True)
                change = w.diff.data_rows.table.current()
                verify(
                    w.diff.data is not None and w.diff.data["structured"]["total"] == 1
                    and change[1:4] == ["$.value", "100", "120"]
                    and w.position == source_json.read_bytes().index(b"100"),
                    "preview changed JSON value in the original after key reordering",
                )
                before, after = work / "до", work / "после"
                for directory in (before, after):
                    directory.mkdir()
                    (directory / "same.txt").write_bytes(b"same")
                (before / "table.csv").write_bytes(b"product;count\npear;3\n")
                (after / "table.csv").write_bytes(b"product;count\npear;4\n")
                (before / "removed.txt").write_bytes(b"old")
                (after / "added.txt").write_bytes(b"new")
                (before / "a.txt").write_bytes(b"rename me")
                (after / "b.txt").write_bytes(b"rename me")
                w.buttons["folders"].trigger()
                folders = w.folders
                folders.set_paths(before, after)
                folders.run_btn.click()
                wait()
                verify(
                    w.current == "folders"
                    and len(project.files) == 3
                    and folders.result is not None
                    and folders.result["unchanged"] == 1
                    and {r[-1]["status"] for r in folders.table.grid.rows}
                    == {"added", "removed", "changed", "renamed"},
                    "compare folder trees independently of open project",
                )
                folders.kind.setCurrentIndex(1)
                verify(
                    len(folders.table.grid.rows) == 1 and folders.table.grid.rows[0][1] == "table.csv",
                    "filter change type",
                )
                folders.kind.setCurrentIndex(0)
                w.focus_search()
                folders.listing.search.setText("table.csv")
                folders.save(work / "changes.json")
                data = json.loads((work / "changes.json").read_bytes())
                verify(
                    data["total_changes"] == 4
                    and len(data["changes"]) == 1
                    and data["changes"][0]["path"] == "table.csv"
                    and str(work) not in str(data),
                    "filtered folder report without local roots",
                )
                folders.save(work / "changes.csv")
                verify(
                    len((work / "changes.csv").read_bytes().splitlines()) == 2,
                    "export visible folder changes to CSV",
                )
                try:
                    folders.save(before / "table.csv")
                except ValueError:
                    verify((before / "table.csv").read_bytes().endswith(b"pear;3\n"), "protect folder inputs")
                else:
                    raise RuntimeError("folder input not protected")
                folders.table.picked.emit(folders.table.grid.raw(0))
                wait()
                verify(
                    w.current == "diff"
                    and w.path == before / "table.csv"
                    and w.diff.other == after / "table.csv",
                    "open changed file pair from folder view",
                )
                w.history(-1)
                verify(
                    w.current == "folders" and len(folders.table.grid.order) == 1,
                    "return to filtered folder list",
                )
                verify(w.save_action.isEnabled() and folders.export_btn.isEnabled(), "save compared folders")
                saved_result = folders.result
                w.reload()
                w.escape()
                wait()
                verify(folders.result is saved_result and not w.job.process, "cancel folder refresh")
                folders.swap()
                verify(
                    not folders.result and not folders.export_btn.isEnabled() and not w.save_action.isEnabled(),
                    "discard rows for different roots",
                )
                w.open_files([str(after), str(before)])
                wait()
                verify(
                    folders.roots == (after, before) and len(folders.table.grid.order) == 4,
                    "drop two folders",
                )
                folders.kind.setCurrentIndex(3)
                folders.table.picked.emit(folders.table.grid.raw(0))
                wait()
                verify(w.path == after / "added.txt" and not w.diff.other, "open a file present on one side")
                w.clear_document()
                verify(w.current == "folders" and len(project.files) == 3, "close file returns to comparison")
                result["ok"] = True
            finally:
                if w is not None:
                    w.close()
                    app.processEvents()
    except Exception:
        # Preserve a diagnostic even if the requested JSON cannot be written.
        logger.exception("GUI self-test failed")
        result.update(ok=False, error=traceback.format_exc())
    finally:
        sys.excepthook = original
    if errors:
        result.update(ok=False, guiErrors=errors)
    body = json.dumps(result, ensure_ascii=False, indent=2)
    if output:
        try:
            with Path(output).open("x", encoding="utf8") as stream:
                stream.write(body)
        except OSError:
            return 2
    elif sys.stdout is not None:
        print(body)
    return 0 if result.get("ok") else 1
