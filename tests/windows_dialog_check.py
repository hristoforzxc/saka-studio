"""Exercise the native snapshot dialogs only on disposable GitHub-hosted Windows runners."""

import ctypes as ct
import os
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes as wt
from pathlib import Path


def respond(owner, steps):
    # Qt can create the common dialog on a different thread. Never send global input.
    user = ct.WinDLL("user32", use_last_error=True)
    user.GetWindow.restype = user.GetParent.restype = wt.HWND
    gw_enabledpopup, wm_command, ok, cancel = 6, 0x0111, 1, 2

    def own(hwnd):
        pid = wt.DWORD()
        user.GetWindowThreadProcessId(wt.HWND(hwnd), ct.byref(pid))
        return pid.value == os.getpid()

    def text(hwnd, *, cls=False):
        buf = ct.create_unicode_buffer(1024)
        read = user.GetClassNameW if cls else user.GetWindowTextW
        read(wt.HWND(hwnd), buf, len(buf))
        return buf.value

    def file_field(dialog):
        fields = []

        @ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        def collect(hwnd, _):
            if own(hwnd) and user.IsWindowVisible(wt.HWND(hwnd)) and text(hwnd, cls=True) == "Edit":
                parent = user.GetParent(wt.HWND(hwnd))
                if parent and own(parent) and text(parent, cls=True) == "ComboBox":
                    fields.append(hwnd)
            return True

        user.EnumChildWindows(wt.HWND(dialog), collect, 0)
        return fields[0] if len(fields) == 1 else None

    for title, path in steps:
        print(f"Waiting for native dialog {title!r}, {'cancel' if path is None else 'accept'}", flush=True)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            time.sleep(0.05)
            dialog = user.GetWindow(wt.HWND(owner), gw_enabledpopup)
            if not dialog or dialog == owner or not own(dialog) or not user.IsWindowVisible(wt.HWND(dialog)):
                continue
            if text(dialog, cls=True) != "#32770" or text(dialog) != title:
                continue
            if path is not None:
                field = file_field(dialog)
                if not field or not own(field):
                    continue
                if not user.SetWindowTextW(wt.HWND(field), str(path)) or text(field) != str(path):
                    raise RuntimeError(f"Could not enter the path in {title!r}")
            print(f"Found {title!r} in this process", flush=True)
            command = cancel if path is None else ok
            if not own(dialog) or not user.PostMessageW(wt.HWND(dialog), wm_command, command, 0):
                raise RuntimeError(f"Could not confirm {title!r}")
            break
        else:
            raise TimeoutError(f"No matching native dialog or unambiguous file field for {title!r}")


def exercise():
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QPushButton

    from project_core import scan
    from project_io import read_project
    from studio import Studio

    check = unittest.TestCase()
    app = QApplication([])
    check.assertEqual(app.platformName(), "windows")
    check.assertFalse(app.testAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs))
    folder = Path.cwd().resolve()
    root = folder / "Исходные файлы"
    moved = folder / "Новое место"
    target = folder / "Снимок проекта.saka"
    root.mkdir()
    name = "образец.txt"
    (root / name).write_bytes(b"sample")
    paths = [str(root)]
    files = scan(paths)["files"]
    window = Studio(settings_file=folder / "test.ini")
    try:
        window.show()
        window.go("project")
        app.processEvents()
        view = window.project
        # A portable project offers the portable format first in the native Save dialog.
        view.set_data(paths, files, [], False, None, portable=True)
        load = view.findChild(QPushButton, "projectLoad")
        check.assertIsNotNone(load)
        reopen = ("Открыть снимок проекта", target)
        select = "Выберите папку с файлами переносимого снимка"

        def report_failure(action):
            # A disabled or missing control can leave the Qt thread inside a modal call.
            if error := action.exception():
                print(f"Native dialog driver failed: {error}", file=sys.stderr, flush=True)

        def click(button, *steps):
            with ThreadPoolExecutor(max_workers=1) as driver:
                action = driver.submit(respond, int(window.winId()), steps)
                action.add_done_callback(report_failure)
                button.click()
                action.result()
            check.assertFalse(window.notice.isVisible(), window.error.text())

        click(view.save_btn, ("Сохранить снимок проекта", target))
        saved = read_project(target)
        check.assertTrue(saved["portable"])
        check.assertEqual(saved["paths"], ["."])
        check.assertEqual(saved["files"][0]["path"], name)
        root.rename(moved)
        click(load, reopen, (select, None))
        check.assertEqual(view.paths, paths)
        check.assertIs(view.files, files)
        check.assertIsNone(view.source_file)
        click(load, reopen, (select, moved))
        check.assertTrue(view.portable)
        if view.source_file is None:
            check.fail("The portable project did not open")
        check.assertEqual(Path(view.source_file), target)
        check.assertEqual(view.paths, [str(moved)])
        check.assertEqual(view.files, [{**files[0], "path": str(moved / name)}])
    finally:
        window.close()
    print("Native save, open, cancel and relocation passed", flush=True)


if __name__ == "__main__":
    if (
        sys.platform != "win32"
        or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted"
        or os.getenv("GITHUB_ACTIONS") != "true"
    ):
        raise SystemExit("This test requires a GitHub-hosted Windows runner")
    script = Path(__file__).resolve()
    if sys.argv[1:] == ["--child"]:
        exercise()
    else:
        # A modal dialog blocks the GUI thread. Enforce a deadline outside that process.
        with tempfile.TemporaryDirectory(prefix="SakaNative-") as temp:
            subprocess.run(
                [sys.executable, "-X", "utf8", str(script), "--child"],
                cwd=temp,
                env={**os.environ, "QT_QPA_PLATFORM": "windows", "PYTHONPATH": str(script.parents[1])},
                timeout=90,
                check=True,
            )
