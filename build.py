"""Build a one-file Windows application with a verified PyInstaller bootloader."""

import hashlib
import os
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path
from zipfile import ZipFile

from app_info import EXE, ICON, LOGO
from win_resources import product_info

BOOTLOADER = "PyInstaller/bootloader/Windows-64bit-intel/runw.exe"
BOOTLOADER_SHA256 = "2291f269c3a3804fde1079462239e09a8b32fffbeeaa8f628a531faf5be77d41"
WHEEL_SHA256 = "500bd58c7bf7e584a8435adccbd763a0b918d5c12b08d74ff50fd79b2915458b"


def build_environment(out):
    env = os.environ.copy()
    spec = find_spec("PyInstaller")
    if spec and spec.origin:
        loader = Path(spec.origin).parent.parent / BOOTLOADER
        if loader.is_file() and hashlib.sha256(loader.read_bytes()).hexdigest() == BOOTLOADER_SHA256:
            return env
    # Use a project-local wheel if a global bootloader differs from the published distribution.
    wheels = out / "wheels"
    wheels.mkdir(exist_ok=True)
    wheel = wheels / "pyinstaller-6.22.3-py3-none-win_amd64.whl"
    if not wheel.exists():
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "download",
                "--only-binary=:all:",
                "--no-deps",
                "--index-url",
                "https://pypi.org/simple",
                "--dest",
                str(wheels),
                "pyinstaller==6.22.3",
            ],
            check=True,
        )
    if hashlib.sha256(wheel.read_bytes()).hexdigest() != WHEEL_SHA256:
        raise RuntimeError("Контрольная сумма PyInstaller отличается от опубликованной на PyPI.")
    target = out / "build-tools"
    with ZipFile(wheel) as package:
        package.extractall(target)
    env["PYTHONPATH"] = str(target)
    return env


def build():
    root = Path(__file__).resolve().parent
    if sys.platform != "win32":
        raise SystemExit("Сборка EXE выполняется в Windows.")
    if len(sys.argv) > 2:
        raise SystemExit("python build.py [папка_сборки]")
    out = Path(sys.argv[1]).resolve() if len(sys.argv) == 2 else root / "build"
    out.mkdir(parents=True, exist_ok=True)
    catalog = root / "reverse-tools.txt"
    if not catalog.is_file():
        catalog = root.parent / catalog.name
    version = out / "windows-info.txt"
    version.write_text(str(product_info(EXE)), encoding="utf-8")
    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--onefile",
        "--windowed",
        "--name",
        EXE,
        "--version-file",
        str(version),
        "--icon",
        str(ICON),
        "--noupx",
        "--workpath",
        str(out / "work"),
        "--specpath",
        str(out),
        "--distpath",
        str(out / "dist"),
        "--collect-binaries",
        "capstone",
        "--exclude-module",
        "tkinter",
        "--exclude-module",
        "numpy",
        "--exclude-module",
        "matplotlib",
        "--exclude-module",
        "IPython",
    ]
    command.extend(["--add-binary", str(root / "neoncore.dll") + ":."])
    for item in (
        root / "demo.sample",
        ICON,
        LOGO,
        root / "theme.qss",
        root / "SakaExport.java",
        root / "module-hashes.json",
        catalog,
    ):
        command.extend(["--add-data", f"{item}:."])
    subprocess.run([*command, str(root / "main.py")], cwd=root, env=build_environment(out), check=True)
    print(out / "dist" / (EXE + ".exe"))


if __name__ == "__main__":
    build()
