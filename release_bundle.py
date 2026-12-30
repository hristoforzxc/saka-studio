"""Build the release from the checked-out commit and test both packaged programs."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

from analysis import analyze, binary
from app_info import VERSION
from package_release import ARCHIVE, EXECUTABLES, PREFIX, ROOT, package
from reports import html_report, prepare

SOURCE = "SakaStudio-source.zip"
DIST = ROOT / "build/dist"


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def source_archive(target: Path, commit: str) -> None:
    """Archive Git objects, even if the native build changed the DLL in the checkout."""
    subprocess.run(
        [
            "git",
            "archive",
            "--format=zip",
            "--prefix=SakaStudio-source/",
            "-o",
            target,
            commit,
        ],
        cwd=ROOT,
        check=True,
    )
    tree = subprocess.check_output(["git", "ls-tree", "-rz", commit], cwd=ROOT)
    expected = {}
    for row in tree.rstrip(b"\0").split(b"\0"):
        meta, name = row.split(b"\t", 1)
        mode, kind, oid = meta.split()
        require(kind == b"blob" and mode in (b"100644", b"100755"), "Unexpected Git entry")
        expected["SakaStudio-source/" + name.decode("utf8")] = oid.decode("ascii")
    with ZipFile(target) as archive:
        actual = [m.filename for m in archive.infolist() if not m.is_dir()]
        require(sorted(expected) == sorted(actual), "Source archive membership mismatch")
        for filename in actual:
            data = archive.read(filename)
            header = f"blob {len(data)}\0".encode("ascii")
            actual_oid = hashlib.sha1(header + data, usedforsecurity=False).hexdigest()
            require(actual_oid == expected[filename], f"Git object mismatch for {filename}")
    print(f"Verified {len(expected)} Git blobs at {commit}")


def gui_test(command: list[str], report: Path) -> dict:
    process = subprocess.run([*command, "--self-test", report], timeout=300, check=False)
    if not report.is_file():
        raise RuntimeError(f"No GUI report for {command[0]} (exit {process.returncode})")
    result = json.loads(report.read_bytes())
    if process.returncode or not result.get("ok"):
        print(f"GUI self-test failed: {result}", flush=True)
        process.check_returncode()
    require(result["ok"] is True and len(result["checks"]) >= 93, "Incomplete GUI checks")
    print(f"Passed {len(result['checks'])} GUI checks")
    return result


def smoke_mcp(command: list[str], work: Path) -> None:
    """Exercise inherited pipes, including the windowed PyInstaller bootloader."""
    root = work / "Проект MCP"
    root.mkdir()
    target = root / "notes.txt"
    target.write_bytes("строка".encode())
    (root / "a.json").write_bytes(b'{"name":"J","price":20}')
    (root / "b.json").write_bytes(b'{ "price": 21, "name":"J" }')
    messages: list[dict] = [
        {
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "clientInfo": {"name": "release-test", "version": "1"},
                "capabilities": {},
            },
        },
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/list"},
        {
            "id": 3,
            "method": "tools/call",
            "params": {"name": "read_text", "arguments": {"path": target.name}},
        },
        {
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "compare_files",
                "arguments": {"left": "a.json", "right": "b.json", "data_only": True},
            },
        },
    ]
    payload = b"".join(json.dumps({"jsonrpc": "2.0", **m}).encode() + b"\n" for m in messages)
    result = subprocess.run(
        [*command, "--mcp", "--root", str(root)], input=payload, capture_output=True, check=True, timeout=60
    )
    replies = [json.loads(line) for line in result.stdout.splitlines()]
    require([r["id"] for r in replies] == [1, 2, 3, 4], "Unexpected MCP stdout")
    names = {t["name"] for t in replies[1]["result"]["tools"]}
    require("preview_patch" in names and "apply_patch" not in names, "Read-only tools expected")
    require(replies[2]["result"]["structuredContent"]["text"] == "строка", "MCP text mismatch")
    data = replies[3]["result"]["structuredContent"]["structured"]
    require(data["total"] == 1 and data["items"][0][1:4] == ["$.price", "20", "21"], "MCP JSON mismatch")
    print("MCP stdio handshake, discovery and Unicode read passed")


def smoke_test(folder: Path, work: Path) -> None:
    gui, cli = (folder / name for name in EXECUTABLES)
    smoke_mcp([str(gui)], work)
    sample = folder / "demo.sample"
    check = json.loads(subprocess.check_output([cli, "inspect", sample], timeout=60))
    require(check["sha256"] == digest(sample), "Native CLI hash mismatch")
    for args, offset in [
        (["find", str(sample), "740B", "7000", "--back"], 6877),
        (["text", str(sample), "KERNEL32.dll", "0"], 131086),
    ]:
        value = json.loads(subprocess.check_output([cli, *args], timeout=60))
        require(value["offset"] == offset, "Demo offset mismatch")

    def project(*args: str) -> None:
        subprocess.run([gui, "--project-cli", *args], cwd=work, check=True, timeout=120)

    original = work / "Первая папка"
    original.mkdir()
    name = "пример.txt"
    (original / name).write_bytes(b"one two three")
    project("scan", original.name, "--portable", "-o", "before.saka")
    before = json.loads((work / "before.saka").read_bytes())
    require(
        before["paths"] == ["."] and before["files"][0]["path"] == name,
        "Portable paths",
    )
    moved = original.rename(work / "Вторая папка")
    project("search", "before.saka", "two", "--root", moved.name, "-o", "hits.json")
    hits = json.loads((work / "hits.json").read_bytes())["hits"]
    require([(r["path"], r["offset"]) for r in hits] == [(name, 4)], "Relocated search")
    (moved / name).write_bytes(b"changed")
    project("scan", moved.name, "--portable", "-o", "after.saka")
    project("diff", "before.saka", "after.saka", "-o", "delta.json")
    delta = json.loads((work / "delta.json").read_bytes())["changes"]
    require(
        [(r["path"], r["status"]) for r in delta] == [(name, "changed")],
        "Portable diff",
    )
    print("Unpacked CLI, portable scan, move, search and diff passed")
    (work / "old.csv").write_bytes(b"id,name\n1,A\n2,B\n")
    (work / "new.tsv").write_bytes(b"name\tid\nC\t2\nA\t1\n")
    project("compare", "old.csv", "new.tsv", "--key", "id", "-o", "records.json")
    [change] = json.loads((work / "records.json").read_bytes())["changes"]
    require((change["path"], change["before"], change["after"]) == ('id="2" · name', "B", "C"), "CSV diff")
    require(change["offset_a"] == 14 and change["offset_b"] == 8, "Wrong cell offsets")
    print("Structured CSV, TSV and MCP JSON comparisons passed")


def build() -> None:
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    require(commit == os.environ.get("GITHUB_SHA", commit), "Unexpected checkout")
    release = ROOT / "build/release"
    release.mkdir(parents=True, exist_ok=False)
    source_archive(release / SOURCE, commit)
    with tempfile.TemporaryDirectory(prefix="SakaRelease-") as directory:
        work = Path(directory)
        for name in EXECUTABLES:
            shutil.copyfile(DIST / name, release / name)
        source = gui_test([sys.executable, str(ROOT / "main.py")], work / "source.json")
        packed = gui_test([str(release / EXECUTABLES[0])], work / "gui.json")
        require(source["checks"] == packed["checks"], "GUI check lists differ")
        sample = ROOT / "demo.sample"
        with binary(sample) as (data, stamp):
            report = analyze(sample, data, stamp)
        require(report["sha256"] == digest(sample), "Unexpected report digest")
        html = html_report(prepare(sample.name, report, [], SimpleNamespace(data=None)))
        require(digest(sample).encode() in html, "Missing digest in demo report")
        (work / "demo.html").write_bytes(html)
        results = {
            "version": ".".join(map(str, VERSION)),
            "commit": commit,
            "selfTest": packed,
            "binary": digest(release / EXECUTABLES[0]),
            "cli": digest(release / EXECUTABLES[1]),
            "sample": digest(sample),
            "nativeCore": digest(ROOT / "neoncore.dll"),
        }
        validation = work / "validation.json"
        validation.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf8")
        package(
            release,
            release / ARCHIVE,
            validation=validation,
            demo_report=work / "demo.html",
        )
        with ZipFile(release / ARCHIVE) as archive:
            archive.extractall(work)
        folder = work / PREFIX
        for name in EXECUTABLES:
            require(
                digest(folder / name) == digest(release / name),
                "Unpacked program differs",
            )
        smoke_test(folder, work)
    for path in sorted(release.iterdir()):
        print(digest(path), path.name)


if __name__ == "__main__":
    build()
