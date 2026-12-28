"""Connection settings and an optional Studio window owned by one MCP client."""

import json
import sys
import tempfile
from concurrent.futures import Future
from pathlib import Path
from threading import Thread

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFileDialog,
    QPlainTextEdit,
)

from app_info import ICON, NAME
from mcp_workspace import Workspace
from saka_mcp import VIEWS
from studio import Studio
from widgets import button, column, combo, field, identify, label, mono, row


def config(root, writable=False, window=False, kind="JSON"):
    args = ["--mcp", "--root", str(root)]
    if not getattr(sys, "frozen", False):
        args[:0] = ["-X", "utf8", str(Path(__file__).resolve().with_name("main.py"))]
    if window:
        args.append("--window")
    if writable:
        args.append("--allow-write")
    if kind == "TOML":
        return (
            "[mcp_servers.saka_studio]\ncommand = "
            + json.dumps(sys.executable, ensure_ascii=False)
            + "\nargs = "
            + json.dumps(args, ensure_ascii=False)
        )
    key = "servers" if kind == "VS Code" else "mcpServers"
    server = {"command": sys.executable, "args": args}
    if kind == "VS Code":
        server["type"] = "stdio"
    return json.dumps({key: {"saka_studio": server}}, ensure_ascii=False, indent=2)


class SetupDialog(QDialog):
    def __init__(self, studio):
        super().__init__(studio)
        self.setWindowTitle("Подключить ИИ по MCP")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(660, 480)
        layout = column(self, 10, 16)
        layout.addWidget(
            label("Клиент сможет читать файлы во всех подпапках. Выберите проект без секретов.", wrap=True)
        )
        source = row()
        self.root = field("Папка проекта", "mcpRoot")
        source.addWidget(self.root, 1)
        source.addWidget(button("Выбрать…", self.browse, "open"))
        layout.addLayout(source)
        self.with_window = QCheckBox("Открыть отдельное окно для ИИ")
        self.with_window.setChecked(True)
        self.write = QCheckBox("Разрешить правки текстовых документов в этой папке")
        layout.addWidget(self.with_window)
        layout.addWidget(self.write)
        options = row()
        options.addWidget(label("Настройки клиента"))
        self.format = combo(["JSON", "TOML", "VS Code"], "mcpFormat", "Формат настроек клиента")
        self.format.setMinimumWidth(120)
        options.addWidget(self.format)
        options.addStretch()
        layout.addLayout(options)
        self.preview = identify(QPlainTextEdit(), "mcpConfig", "Параметры подключения")
        self.preview.setReadOnly(True)
        self.preview.setFont(mono())
        layout.addWidget(self.preview, 1)
        buttons = row()
        self.hint = label("", wrap=True)
        buttons.addWidget(self.hint, 1)
        self.copy = button("Копировать", self.copy_config, style="primary", name="mcpCopy")
        buttons.addWidget(self.copy)
        buttons.addWidget(button("Закрыть", self.accept))
        layout.addLayout(buttons)
        if len(studio.project.paths) == 1 and Path(studio.project.paths[0]).is_dir():
            self.root.setText(str(studio.project.paths[0]))
        for signal in (
            self.format.currentIndexChanged,
            self.with_window.toggled,
            self.write.toggled,
            self.root.textChanged,
        ):
            signal.connect(self.update_config)
        self.update_config()

    def browse(self):
        path = QFileDialog.getExistingDirectory(self, "Папка для MCP")
        if path:
            self.root.setText(path)

    def copy_config(self):
        QApplication.clipboard().setText(self.preview.toPlainText())
        self.hint.setText("Скопировано. Добавьте в настройки клиента и перезапустите подключение.")

    def update_config(self):
        try:
            root = Workspace(Path(self.root.text())).root
        except (OSError, ValueError):
            self.preview.clear()
            self.copy.setEnabled(False)
            self.hint.setText("Выберите локальную папку проекта.")
            return
        self.preview.setPlainText(
            config(root, self.write.isChecked(), self.with_window.isChecked(), self.format.currentText())
        )
        self.copy.setEnabled(True)
        self.hint.setText(
            "Откат доступен до отключения клиента."
            if self.write.isChecked()
            else "Исходные файлы доступны только для чтения."
        )


class WindowBridge(QObject):
    requested = Signal(object, object)
    finished = Signal()

    def __init__(self, studio, workspace):
        super().__init__()
        self.studio = studio
        self.workspace = workspace
        self.requested.connect(self.execute)

    @Slot(object, object)
    def execute(self, callback, result):
        if result.set_running_or_notify_cancel():
            try:
                result.set_result(callback())
            except (OSError, ValueError, RuntimeError, TypeError, KeyError, IndexError) as exc:
                result.set_exception(exc)

    def invoke(self, callback):
        result: Future[dict] = Future()
        self.requested.emit(callback, result)
        try:
            return result.result(timeout=10)
        except TimeoutError as exc:
            result.cancel()
            raise ValueError("Окно не отвечает. Проверьте studio_state.") from exc

    def active(self):
        w = self.studio
        if w.job.process is not None:
            raise ValueError("Окно занято. Дождитесь busy=false в studio_state.")
        if not w.path or not w.path.is_relative_to(self.workspace.root) or w.parents:
            raise ValueError("Сначала откройте файл проекта через studio_open.")
        relative = w.path.relative_to(self.workspace.root).as_posix()
        self.workspace.file(relative)
        return relative

    def state(self):
        w = self.studio
        result = {"busy": w.job.process is not None, "visible": w.isVisible(), "path": None}
        try:
            path = self.active()
        except (ValueError, OSError):
            return result
        return {
            **result,
            "path": path,
            "offset": w.position,
            "view": w.current,
            "sha256": w.report["sha256"],
            "size": w.report["size"],
            "views": [v for v in VIEWS if w.buttons[v].isEnabled()],
            "bookmarks": len(w.notes_data),
        }

    def studio_state(self):
        """Get the session window's visible file, SHA-256, view, byte offset and busy state."""
        return self.invoke(self.state)

    def studio_open(self, path, compare_to=""):
        """Show a file or compare two files in the session window. Poll studio_state until busy=false and verify path."""
        first = self.workspace.inspect_file(path)
        other = self.workspace.inspect_file(compare_to) if compare_to else None

        def show():
            w = self.studio
            if w.job.process is not None:
                raise ValueError("Окно занято. Проверьте studio_state.")
            w.show()
            w.open_path(
                self.workspace.file(path),
                self.workspace.file(compare_to) if other else None,
                expected_hash=first["sha256"],
                expected_other_hash=other["sha256"] if other else None,
            )
            return {"requested": first["path"], "busy": w.job.process is not None}

        return self.invoke(show)

    def studio_navigate(self, view, offset=0, length=1):
        """Switch to an available view. In hex select length bytes at the zero-based offset."""

        def navigate():
            self.active()
            w = self.studio
            if not w.buttons[view].isEnabled():
                raise ValueError("Вкладка недоступна. Проверьте studio_state.")
            if view == "hex":
                if offset + length > w.report["size"]:
                    raise ValueError("Выделение выходит за границы файла.")
                w.navigate(offset, view, length)
            else:
                w.go(view)
            return self.state()

        return self.invoke(navigate)

    def studio_bookmark(self, offset, note):
        """Add or replace a session-only bookmark at a byte offset. Does not change your Studio profile."""

        def bookmark():
            self.active()
            w = self.studio
            if offset >= w.report["size"] or not note.strip():
                raise ValueError("Укажите позицию внутри файла и непустую заметку.")
            notes = dict(w.notes_data)
            if offset not in notes and len(notes) >= 500:
                raise ValueError("Достигнут предел в 500 закладок.")
            notes[offset] = note.strip()
            w.store_notes(notes)
            return self.state()

        return self.invoke(bookmark)

    def studio_close(self):
        """Close the displayed project file and keep this session running."""

        def close():
            self.active()
            self.studio.clear_document()
            return self.state()

        return self.invoke(close)


def serve_window(workspace, run):
    app = QApplication([sys.argv[0]])
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName(NAME)
    app.setWindowIcon(QIcon(str(ICON)))
    with tempfile.TemporaryDirectory(prefix="SakaMCP-") as folder:
        studio = Studio(Path(folder) / "studio.ini", auto_discover=False)
        studio.brand.setText("MCP · " + ("правка" if workspace.writable else "чтение"))
        bridge = WindowBridge(studio, workspace)
        bridge.finished.connect(app.quit, Qt.ConnectionType.QueuedConnection)
        studio.show()

        def session():
            try:
                run(bridge)
            finally:
                bridge.finished.emit()

        worker = Thread(target=session, name="mcp-stdio", daemon=True)
        worker.start()
        status = app.exec()
        studio.close()
        worker.join(timeout=1)
        return status
