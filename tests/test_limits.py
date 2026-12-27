"""Real inventory limits and Qt worker cancellation, isolated from the user's profile."""

import ctypes
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIB = 1024**2
BYTE_LIMIT = 16 * 1024**3
FILE_LIMIT = 5_000


def peak_working_set():
    """Return the peak resident bytes of this probe, not the unittest runner."""
    if os.name != "nt":
        import resource

        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (
            1 if sys.platform == "darwin" else 1024
        )

    from ctypes import wintypes

    class MemoryCounters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    read = kernel.K32GetProcessMemoryInfo
    read.argtypes = [wintypes.HANDLE, ctypes.POINTER(MemoryCounters), wintypes.DWORD]
    read.restype = wintypes.BOOL
    counters = MemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    if not read(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    return counters.PeakWorkingSetSize


def linked_files(folder):
    # 512 names stay below the NTFS hard-link limit. Write only 32 MiB of payload.
    original = folder / "0000.bin"
    block = b"x" * MIB
    digest = hashlib.sha256()
    with original.open("xb") as stream:
        for _ in range(32):
            stream.write(block)
            digest.update(block)
    count = BYTE_LIMIT // original.stat().st_size
    for index in range(1, count):
        os.link(original, folder / f"{index:04}.bin")
    return count, digest.hexdigest()


def inventory(folder, limit, extra):
    from project_core import scan

    if limit == "bytes":
        count, digest = linked_files(folder)
    else:
        count, digest = FILE_LIMIT, hashlib.sha256(b"x").hexdigest()
        for index in range(count):
            (folder / f"{index:04}.bin").write_bytes(b"x")
    if extra:
        (folder / "overflow.bin").write_bytes(b"!")
    started = time.perf_counter()
    result = scan([str(folder)])
    seconds = time.perf_counter() - started
    peak = peak_working_set()
    files = result["files"]
    return {
        "seconds": seconds,
        "peak_bytes": peak,
        "count": len(files),
        "bytes": sum(row["size"] for row in files),
        "truncated": result["truncated"],
        "errors": result["errors"],
        "matches": all(
            row["path"] == str(folder / f"{index:04}.bin") and row["sha256"] == digest
            for index, row in enumerate(files)
        ),
    }


def interrupt_and_restart(folder, mode):
    from PySide6.QtCore import QEvent, QProcess
    from PySide6.QtWidgets import QApplication

    from jobs import Job

    app = QApplication([])
    if app.platformName() != "offscreen":
        raise RuntimeError("The test requires the offscreen Qt platform")
    linked_files(folder)
    job = Job(None)
    progress, events, completed = [], [], []
    job.progress.connect(progress.append)
    job.failed.connect(events.append)
    job.cancelled.connect(lambda: events.append("cancelled"))

    def wait_for(condition):
        deadline = time.monotonic() + 30
        while not condition():
            if time.monotonic() > deadline:
                raise TimeoutError(f"Worker did not respond, events {events!r}")
            app.processEvents()
            time.sleep(0.01)

    def check_cleanup(work):
        if job.process or job.directory or job.callback or work.exists():
            raise RuntimeError("Worker or temporary files survived completion")
        if job.poll.isActive() or job.timeout.isActive():
            raise RuntimeError("A timer is still active")

    try:
        started = time.perf_counter()
        job.start(
            "Inventory",
            {"mode": "project_scan", "paths": [folder]},
            completed.append,
            60,
        )
        work = Path(job.directory.name)
        wait_for(lambda: progress or job.process is None)
        if (
            not progress
            or job.process is None
            or job.process.state() != QProcess.ProcessState.Running
        ):
            raise RuntimeError(
                f"Expected progress from a running worker, events {events!r}"
            )
        # Arm the real timeout only once the subprocess has started scanning.
        if mode == "timeout":
            job.timeout.start(100)
            wait_for(lambda: job.process is None)
        else:
            job.stop()
        check_cleanup(work)
        if completed:
            raise RuntimeError("An interrupted scan returned partial data")

        sample = folder / "retry.txt"
        sample.write_bytes(b"retry")
        job.start(
            "Retry", {"mode": "project_scan", "paths": [sample]}, completed.append, 30
        )
        retry = Path(job.directory.name)
        wait_for(lambda: job.process is None)
        check_cleanup(retry)
        return {
            "seconds": time.perf_counter() - started,
            "peak_bytes": peak_working_set(),  # Controller only, not its workers.
            "events": events,
            "completed": completed,
        }
    finally:
        job.stop(quiet=True)
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


class LimitTest(unittest.TestCase):
    def probe(self, name):
        with tempfile.TemporaryDirectory(prefix="SakaLimits-") as temp:
            folder = Path(temp) / "data"
            folder.mkdir()
            run = subprocess.run(
                [sys.executable, "-X", "utf8", __file__, "--probe", name, str(folder)],
                cwd=ROOT,
                env={
                    **os.environ,
                    "PYTHONPATH": os.pathsep.join(
                        filter(None, (str(ROOT), os.environ.get("PYTHONPATH")))
                    ),
                    "QT_QPA_PLATFORM": "offscreen",
                    "TEMP": temp,
                    "TMP": temp,
                    "TMPDIR": temp,
                },
                timeout=165,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(run.returncode, 0, run.stderr)
            result = json.loads(run.stdout)
            self.assertGreater(result["peak_bytes"], 0)
            print(
                f"{name} {result['seconds']:.3f} s, peak {result['peak_bytes'] / MIB:.2f} MiB",
                flush=True,
            )
            return result

    def check_inventory(self, limit, extra):
        result = self.probe(limit + ("+1" if extra else ""))
        self.assertTrue(result["matches"])
        self.assertEqual(result["count"], 512 if limit == "bytes" else FILE_LIMIT)
        self.assertEqual(
            result["bytes"], BYTE_LIMIT if limit == "bytes" else FILE_LIMIT
        )
        self.assertEqual(result["truncated"], extra)
        if extra:
            self.assertEqual(len(result["errors"]), 1)
            self.assertIn(
                str(BYTE_LIMIT if limit == "bytes" else FILE_LIMIT), result["errors"][0]
            )
        else:
            self.assertFalse(result["errors"])

    def test_5000_files(self):
        self.check_inventory("files", False)

    def test_5001_files(self):
        self.check_inventory("files", True)

    def test_16_gib(self):
        self.check_inventory("bytes", False)

    def test_16_gib_plus_one_byte(self):
        self.check_inventory("bytes", True)

    def check_restart(self, mode, expected_event):
        result = self.probe(mode)
        self.assertEqual(len(result["events"]), 1)
        self.assertIn(expected_event, result["events"][0])
        self.assertEqual(len(result["completed"]), 1)
        reply = result["completed"][0]
        self.assertFalse(reply["errors"])
        self.assertFalse(reply["truncated"])
        self.assertEqual(len(reply["files"]), 1)
        self.assertEqual(
            reply["files"][0]["sha256"], hashlib.sha256(b"retry").hexdigest()
        )

    def test_cancel_running_scan_then_restart(self):
        self.check_restart("cancel", "cancelled")

    def test_timeout_running_scan_then_restart(self):
        self.check_restart("timeout", "Превышено время ожидания")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--probe"]:
        kind, path = sys.argv[2:]
        if kind in ("cancel", "timeout"):
            measured = interrupt_and_restart(Path(path), kind)
        else:
            measured = inventory(
                Path(path), kind.removesuffix("+1"), kind.endswith("+1")
            )
        print(json.dumps(measured))
    else:
        unittest.main()
