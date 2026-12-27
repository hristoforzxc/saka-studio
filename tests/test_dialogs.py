"""Exercise Qt's own modal file dialogs in a disposable, offscreen process."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]


def isolate_windows_settings(folder):
    # QFileDialog caches its history in QtProject, independent of the studio's INI.
    # Redirect HKCU in this child only, including during Qt's shutdown handlers.
    import ctypes
    import winreg
    from ctypes import wintypes

    registry = ctypes.WinDLL("advapi32")
    hive = wintypes.HKEY()
    reg_process_appkey = 1
    error = registry.RegLoadAppKeyW(
        str(folder / "qt.dat"), ctypes.byref(hive), winreg.KEY_ALL_ACCESS, reg_process_appkey, 0
    )
    if error:
        raise ctypes.WinError(error)
    try:
        current = wintypes.HKEY(ctypes.c_int32(winreg.HKEY_CURRENT_USER).value)
        error = registry.RegOverridePredefKey(current, hive)
        if error:
            raise ctypes.WinError(error)
    finally:
        registry.RegCloseKey(hive)


def exercise_dialogs():
    # A hosted runner can expose TEMP through a DOS short path. Qt expands it.
    folder = Path.cwd().resolve()
    if os.name == "nt":
        isolate_windows_settings(folder)

    from PySide6.QtCore import QEvent, Qt, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QFileDialog, QLineEdit, QPushButton

    from project_core import scan
    from project_view import LOCAL_FILTER, PORTABLE_FILTER, ProjectView

    check = unittest.TestCase()
    attribute = Qt.ApplicationAttribute.AA_DontUseNativeDialogs
    previous = QApplication.testAttribute(attribute)
    QApplication.setAttribute(attribute, True)
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    host = Mock(path=None, parents=[])
    host.diff.other = host.job.process = None
    view = ProjectView(host)
    origin = folder / "Исходная папка"
    moved = folder / "Новое место"
    target = folder / "Снимок проекта.saka"
    name = "тест 1.txt"
    mode = QFileDialog.FileMode

    def enter_name(dialog):
        # selectFile() can leave an already focused editor empty on Windows.
        # Enter the actual name and let the asynchronous directory model settle.
        if Path(dialog.directory().absolutePath()).resolve() != target.parent:
            dialog.setDirectory(str(target.parent))
        editor = dialog.findChild(QLineEdit, "fileNameEdit")
        check.assertIsNotNone(editor)
        if editor.text() != target.name:
            editor.setText(target.name)
        if [Path(value).resolve() for value in dialog.selectedFiles()] == [target]:
            dialog.accept()

    def save(dialog):
        check.assertEqual(dialog.acceptMode(), QFileDialog.AcceptMode.AcceptSave)
        check.assertEqual(dialog.nameFilters(), [LOCAL_FILTER, PORTABLE_FILTER])
        if dialog.selectedNameFilter() != PORTABLE_FILTER:
            dialog.selectNameFilter(PORTABLE_FILTER)
        enter_name(dialog)

    def reopen(dialog):
        check.assertEqual(dialog.fileMode(), mode.ExistingFile)
        enter_name(dialog)

    def cancel(dialog):
        check.assertEqual(dialog.fileMode(), mode.Directory)
        QTest.keyClick(dialog, Qt.Key.Key_Escape)

    def choose(dialog):
        check.assertEqual(dialog.fileMode(), mode.Directory)
        if Path(dialog.directory().absolutePath()).resolve() != moved:
            dialog.setDirectory(str(moved))
        if [Path(value).resolve() for value in dialog.selectedFiles()] == [moved]:
            dialog.accept()

    def click(button, *actions):
        pending = list(actions)
        errors = []
        deadline = time.monotonic() + 12

        def respond():
            dialog = app.activeModalWidget()
            if dialog is None:
                return
            try:
                check.assertIsInstance(dialog, QFileDialog)
                check.assertTrue(pending, f"Unexpected dialog: {dialog.windowTitle()}")
                pending[0](dialog)
                if not dialog.isVisible():
                    pending.pop(0)
                elif time.monotonic() >= deadline:
                    check.fail(f"Dialog stayed open: {dialog.windowTitle()}, {dialog.selectedFiles()}, expected {target}")
            except (AssertionError, RuntimeError, TypeError, ValueError) as exc:
                errors.append(exc)
                dialog.close()

        timer = QTimer()
        timer.timeout.connect(respond)
        timer.start(20)
        try:
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        finally:
            timer.stop()
        if errors:
            raise errors[0]
        host.alert.assert_not_called()
        check.assertEqual([step.__name__ for step in pending], [])

    try:
        check.assertEqual(app.platformName(), "offscreen")
        origin.mkdir()
        (origin / name).write_bytes(b"sample")
        sources = [str(origin)]
        files = scan(sources)["files"]
        view.set_data(sources, files, [], False, None)
        view.show()
        app.processEvents()
        click(view.save_btn, save)
        snapshot = json.loads(target.read_bytes())
        check.assertEqual(snapshot["version"], 2)
        check.assertEqual(snapshot["paths"], ["."])
        check.assertEqual(snapshot["files"][0]["path"], name)
        check.assertTrue(view.portable)
        origin.rename(moved)
        load = view.findChild(QPushButton, "projectLoad")
        check.assertIsNotNone(load)
        click(load, reopen, cancel)
        check.assertIs(view.files, files)
        check.assertEqual(view.paths, sources)
        host.job.stop.assert_not_called()
        click(load, reopen, choose)
        check.assertEqual(view.paths, [str(moved)])
        check.assertEqual(view.files, [{**files[0], "path": str(moved / name)}])
        check.assertTrue(view.portable)
        host.job.start.assert_not_called()
    finally:
        view.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QApplication.setAttribute(attribute, previous)


class SnapshotDialogTest(unittest.TestCase):
    def test_save_cancel_then_relocate(self):
        with tempfile.TemporaryDirectory(prefix="SakaDialogs-", dir=os.environ.get("RUNNER_TEMP")) as temp:
            env = dict.fromkeys(("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME"), temp)
            result = subprocess.run(
                [sys.executable, "-X", "utf8", str(Path(__file__).resolve()), "--dialogs"],
                cwd=Path(temp).resolve(),
                env={**os.environ, **env, "PYTHONPATH": str(ROOT), "QT_QPA_PLATFORM": "offscreen"},
                timeout=45,
                check=False,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    if sys.argv[1:] == ["--dialogs"]:
        exercise_dialogs()
    else:
        unittest.main()
