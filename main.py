"""saka studio entry point. Workers never import Qt or create windows."""

import json
import os
import sys
from pathlib import Path

from app_info import NAME, ICON


def run_worker(request):
    if os.name == "nt":
        import ctypes

        ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002 | 0x8000)
    if request.name == "project.json":
        import time
        from project_core import scan, search

        updated = 0.0

        def progress(count, total):
            nonlocal updated
            now = time.monotonic()
            if now - updated >= 0.25:
                updated = now
                try:
                    request.with_name("progress.txt").write_text(f"{count} {total}\n", encoding="ascii")
                except OSError:
                    # Progress is optional, including when Windows temporarily locks the file.
                    return

        try:
            params = json.loads(request.read_bytes())
            if params["mode"] == "project_scan":
                value = scan(params["paths"], progress)
            elif params["mode"] == "project_folders":
                from folder_diff import compare_folders

                value = compare_folders(params["left"], params["right"], progress)
            elif params["mode"] == "project_search":
                value = search(params["files"], params["query"], params["encoding"], progress)
            else:
                raise ValueError("Неизвестная операция над проектом.")
            result = {"value": value}
        except Exception as exc:
            result = {"error": str(exc) or type(exc).__name__}
        request.with_name("result.json").write_text(
            json.dumps(result, ensure_ascii=False), encoding="utf-8", errors="backslashreplace"
        )
    elif request.name == "discover.json":
        from engines import installed_paths

        result = {"value": installed_paths()}
        request.with_name("result.json").write_text(json.dumps(result, default=str), encoding="ascii")
    else:
        from analysis import worker

        worker(request)


def main():
    if sys.argv[1:2] == ["--project-cli"]:
        import project_cli

        return project_cli.main(sys.argv[2:])
    if len(sys.argv) == 3 and sys.argv[1] == "--worker":
        run_worker(Path(sys.argv[2]))
        return 0
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication, QMessageBox
    from studio import Studio

    if os.name == "nt":
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("saka.studio.desktop")
    app = QApplication(sys.argv)
    app.setOrganizationName("saka")
    app.setApplicationName(NAME)
    app.setWindowIcon(QIcon(str(ICON)))

    if len(sys.argv) in (2, 3) and sys.argv[1] == "--self-test":
        from selfcheck import run

        return run(app, sys.argv[2] if len(sys.argv) > 2 else None)

    def handle_error(kind, exc, trace):
        import traceback

        message = QMessageBox(QMessageBox.Icon.Warning, NAME, str(exc) or kind.__name__)
        message.setDetailedText("".join(traceback.format_exception(kind, exc, trace)))
        message.exec()

    sys.excepthook = handle_error
    window = Studio()
    window.show()
    if len(sys.argv) > 1:
        window.open_files(sys.argv[1:])
    elif not window.get_state("seenDemo", False):
        window.put_state("seenDemo", True)
        window.open_demo()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
