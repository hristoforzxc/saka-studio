"""One cancellable subprocess per operation. Nothing in the GUI parses native objects."""

import json
import logging
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QTimer, Signal


def cleanup_worker(directory: tempfile.TemporaryDirectory[str]) -> None:
    # On Windows the worker can exit before its directory handle is released.
    # TemporaryDirectory(ignore_cleanup_errors=True) may leave files behind.
    path = Path(directory.name)
    directory.cleanup()
    for delay in (0.01, 0.03, 0.08):
        if not path.exists():
            return
        time.sleep(delay)
        directory.cleanup()
    if path.exists():
        logging.getLogger(__name__).warning("Temporary worker directory still in use after cleanup")


class Job(QObject):
    activity = Signal(str)
    failed = Signal(str)
    cancelled = Signal()
    progress = Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.process: QProcess | None = None
        self.directory: tempfile.TemporaryDirectory[str] | None = None
        self.callback: Callable[[object], object] | None = None
        self.timeout = QTimer(self, singleShot=True)
        self.timeout.timeout.connect(self.expired)
        self.poll = QTimer(self, interval=350)
        self.poll.timeout.connect(self.progress_text)

    def progress_text(self):
        if self.directory is None:
            return
        try:
            raw = (Path(self.directory.name) / "progress.txt").read_text(encoding="ascii")
            if raw.endswith("\n"):
                count, size = map(int, raw.split())
                from analysis import human

                self.progress.emit(f"{self.label}  ·  {count}  ·  {human(size)}")
        except (ValueError, OSError):
            return

    def start(self, label, request, callback, seconds=180):
        self.stop(quiet=True)
        mode = request["mode"]
        project = mode in ("project_scan", "project_search", "project_folders")
        name = "discover.json" if mode == "discover" else "request.json"
        if project:
            name = "project.json"
        try:
            folder = tempfile.TemporaryDirectory(prefix="SakaStudio-", ignore_cleanup_errors=True)
            self.directory = folder
            spec = Path(folder.name) / name
            spec.write_text(json.dumps(request, default=str), encoding="ascii")
        except (OSError, ValueError, TypeError, RecursionError) as exc:
            self.cleanup()
            if isinstance(exc, OSError):
                self.failed.emit(
                    "Не удалось создать временные файлы. Проверьте права доступа и место на диске."
                )
            else:
                self.failed.emit("Не удалось подготовить параметры операции.")
            return
        if project:
            self.label = label
            self.poll.start()
        args = ["--worker", str(spec)]
        if not getattr(sys, "frozen", False):
            args[:0] = ["-X", "utf8", str(Path(__file__).with_name("main.py"))]
        self.callback = callback
        process = QProcess(self)
        self.process = process
        process.setWorkingDirectory(folder.name)
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        process.errorOccurred.connect(self.process_error)
        process.finished.connect(self.complete)
        self.activity.emit(label)
        self.timeout.start(seconds * 1000)
        process.start(sys.executable, args)

    def expired(self):
        self.stop(quiet=True)
        self.failed.emit("Превышено время ожидания. Операция остановлена.")

    def process_error(self, error):
        if (
            self.process is not None
            and self.sender() == self.process
            and error == QProcess.ProcessError.FailedToStart
        ):
            message = self.process.errorString()
            self.cleanup()
            self.failed.emit("Не удалось запустить обработчик. " + message)

    def complete(self, status, exit_status):
        process, directory, callback = self.process, self.directory, self.callback
        if process is None or self.sender() != process or directory is None or callback is None:
            return
        try:
            result = Path(directory.name) / "result.json"
            if status or exit_status != QProcess.ExitStatus.NormalExit or not result.is_file():
                tail = process.readAllStandardOutput().right(1500)
                details = bytes(tail.data()).decode("utf-8", "replace")
                raise ValueError(f"Обработчик завершился с кодом 0x{status & 0xFFFFFFFF:08X}.\n{details}")
            payload = json.loads(result.read_bytes())
        except (OSError, ValueError) as exc:
            payload = {"error": str(exc)}
        self.cleanup()
        if "error" in payload:
            self.failed.emit(payload["error"])
        else:
            callback(payload["value"])

    def stop(self, quiet=False):
        if self.process is None:
            return
        proc, self.process = self.process, None
        if proc.state() != QProcess.ProcessState.NotRunning:
            proc.kill()
            proc.waitForFinished(2500)
        proc.deleteLater()
        self.cleanup()
        if not quiet:
            self.cancelled.emit()

    def cleanup(self):
        self.poll.stop()
        self.timeout.stop()
        if self.process is not None:
            self.process.deleteLater()
        self.process = self.callback = None
        if self.directory is not None:
            cleanup_worker(self.directory)
            self.directory = None
        self.activity.emit("")
