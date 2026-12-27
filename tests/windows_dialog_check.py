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
    user.GetDlgItem.restype = wt.HWND
    user.SendMessageW.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    user.SendMessageW.restype = wt.LPARAM
    gw_enabledpopup, bm_click, ok, cancel = 6, 0x00F5, 1, 2
    next_control, set_selection, replace_selection = 0x0028, 0x00B1, 0x00C2

    def own(hwnd):
        pid = wt.DWORD()
        user.GetWindowThreadProcessId(wt.HWND(hwnd), ct.byref(pid))
        return pid.value == os.getpid()

    def text(hwnd, *, cls=False):
        buf = ct.create_unicode_buffer(1024)
        read = user.GetClassNameW if cls else user.GetWindowTextW
        read(wt.HWND(hwnd), buf, len(buf))
        return buf.value

    def file_field(dialog, directory):
        fields, combos = [], []

        @ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        def collect(hwnd, _):
            if own(hwnd) and user.IsWindowVisible(wt.HWND(hwnd)) and text(hwnd, cls=True) == "Edit":
                parent = user.GetParent(wt.HWND(hwnd))
                fields.append(hwnd)
                if parent and own(parent) and text(parent, cls=True) == "ComboBox":
                    combos.append(hwnd)
            return True

        user.EnumChildWindows(wt.HWND(dialog), collect, 0)
        # Folder pickers can have a single plain Edit instead of a ComboBox.
        if directory and len(fields) == 1:
            return fields[0]
        return combos[0] if len(combos) == 1 else None

    for title, path in steps:
        print(f"Waiting for native dialog {title!r}, {'cancel' if path is None else 'accept'}", flush=True)
        deadline = time.monotonic() + 15
        directory = path is not None and path.is_dir()
        last_state = "waiting for window"
        while time.monotonic() < deadline:
            time.sleep(0.05)
            dialog = user.GetWindow(wt.HWND(owner), gw_enabledpopup)
            if not dialog or dialog == owner or not own(dialog) or not user.IsWindowVisible(wt.HWND(dialog)):
                continue
            if text(dialog, cls=True) != "#32770" or text(dialog) != title:
                continue
            command = cancel if path is None else ok
            button = user.GetDlgItem(wt.HWND(dialog), command)
            if not button or not own(button) or not user.IsWindowVisible(wt.HWND(button)):
                last_state = "waiting for button"
                continue
            if path is not None:
                field = file_field(dialog, directory)
                if not field or not own(field):
                    last_state = "waiting for file field"
                    continue
                # Let the shell populate the default name before editing the selection.
                time.sleep(0.35)
                if field != file_field(dialog, directory) or not own(field):
                    continue
                user.SendMessageW(dialog, next_control, field, 1)
                user.SendMessageW(field, set_selection, 0, -1)
                value = ct.create_unicode_buffer(str(path))
                user.SendMessageW(field, replace_selection, 1, ct.addressof(value))
                time.sleep(0.25)
                if text(field) != str(path):
                    print(f"Waiting for {path!s}, current value {text(field)!r}", flush=True)
                    continue
            if not user.IsWindowEnabled(wt.HWND(button)):
                last_state = "waiting for button to be enabled"
                continue
            print(f"Found {title!r} in this process, clicking {text(button)!r}", flush=True)
            if not own(button) or not user.PostMessageW(wt.HWND(button), bm_click, 0, 0):
                raise RuntimeError(f"Could not confirm {title!r}")
            break
        else:
            if dialog and own(dialog) and text(dialog) == title:
                @ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
                def describe(hwnd, _):
                    if own(hwnd) and user.IsWindowVisible(wt.HWND(hwnd)):
                        print(text(hwnd, cls=True), user.GetDlgCtrlID(wt.HWND(hwnd)), text(hwnd)[:80], flush=True)
                    return True

                user.EnumChildWindows(wt.HWND(dialog), describe, 0)
                user.PostMessageW(wt.HWND(dialog), 0x0010, 0, 0)  # WM_CLOSE
            raise TimeoutError(f"Native dialog {title!r}: {last_state}")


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
        print(f"{window.status_label.text()}, expected {target}, contents {list(folder.iterdir())}", flush=True)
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
        with tempfile.TemporaryDirectory(prefix="SakaNative-", dir=os.environ["RUNNER_TEMP"]) as temp:
            subprocess.run(
                [sys.executable, "-X", "utf8", str(script), "--child"],
                cwd=Path(temp).resolve(),
                env={**os.environ, "QT_QPA_PLATFORM": "windows", "PYTHONPATH": str(script.parents[1])},
                timeout=90,
                check=True,
            )
