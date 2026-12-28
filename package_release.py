"""Create and verify a portable Windows release from two already built executables."""

import argparse
import hashlib
import os
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parent
ARCHIVE = "SakaStudio-Windows-x64.zip"
PREFIX = "SakaStudio/"
MANIFEST = PREFIX + "SHA256SUMS.txt"
EXECUTABLES = ("SakaStudio.exe", "SakaCLI.exe")
# Keep the release independent of any other files in the checkout or build directory.
RESOURCES = (
    "demo.sample",
    "README.md",
    "ECC_AUDIT.md",
    "PROJECT_CLI.md",
    "MCP.md",
    "THIRD_PARTY.md",
    "listing.png",
    "project.png",
    "lines.png",
    "data.png",
    "flow_dark.png",
    "start.png",
    "about.png",
    "folders.png",
    "logo.png",
    "saka.ico",
    "licenses/Apache-2.0.txt",
    "licenses/capstone-5.0.9.txt",
    "licenses/dncil-1.0.2.txt",
    "licenses/dnfile-0.18.0.txt",
    "licenses/GPL-3.0.txt",
    "licenses/LGPL-3.0.txt",
    "licenses/pefile-2024.8.26.txt",
    "licenses/pyinstaller-6.22.3.txt",
    "licenses/Python.txt",
)


def member(name):
    # Fixed DOS metadata makes equal inputs reproducible across changes of mtime and permissions.
    info = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    info.create_system = 0
    info.external_attr = 0x20
    info.compress_type = ZIP_DEFLATED
    return info


def write_archive(stream, files):
    digests = {}
    with ZipFile(stream, "w") as archive:
        for name, path in sorted(files.items()):
            digest = hashlib.sha256()
            with path.open("rb") as source, archive.open(member(PREFIX + name), "w") as dest:
                while block := source.read(1024**2):
                    digest.update(block)
                    dest.write(block)
            digests[name] = digest.hexdigest()
        manifest = "".join(f"{value}  {name}\n" for name, value in digests.items()).encode("utf-8")
        archive.writestr(member(MANIFEST), manifest)
    return digests, manifest


def verify_archive(path, digests, manifest):
    with ZipFile(path) as archive:
        if archive.namelist() != [*(PREFIX + name for name in digests), MANIFEST]:
            raise ValueError("Состав ZIP не совпадает со списком файлов поставки.")
        if archive.read(MANIFEST) != manifest:
            raise ValueError("Список контрольных сумм в ZIP повреждён.")
        # Reading every member through EOF also verifies its CRC in zipfile.
        for name, expected in digests.items():
            with archive.open(PREFIX + name) as item:
                digest = hashlib.sha256()
                while block := item.read(1024**2):
                    digest.update(block)
                if digest.hexdigest() != expected:
                    raise ValueError(f"Не совпадает SHA-256 файла {name}.")


def package(dist, output, *, validation=None, demo_report=None):
    if output.suffix.lower() != ".zip":
        raise ValueError("Укажите выходной файл с расширением .zip.")
    if os.path.lexists(output):
        raise FileExistsError(f"Файл уже существует. Выберите другое имя для архива — {output}")
    files = {name: dist / name for name in EXECUTABLES}
    files.update({name: ROOT / name for name in RESOURCES})
    if validation is not None:
        files["validation.json"] = validation
    if demo_report is not None:
        files["demo-report.html"] = demo_report
    for path in files.values():
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Для упаковки нужен обычный файл — {path}")

    output.parent.mkdir(parents=True, exist_ok=True)
    # Publish on the same filesystem only after closing and verifying the temporary ZIP.
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".saka-") as temp:
        staged = Path(temp) / "release.zip"
        with staged.open("xb") as stream:
            digests, manifest = write_archive(stream, files)
        verify_archive(staged, digests, manifest)
        if os.name == "nt":
            staged.rename(output)  # Windows rename fails if a competing writer created the destination.
        else:
            os.link(staged, output)  # POSIX rename would silently replace it.
    return len(files) + 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="Упаковать готовую сборку saka studio для Windows x64.")
    parser.add_argument("--dist", type=Path, default=ROOT / "build" / "dist", help="Папка с обоими EXE")
    parser.add_argument(
        "-o", "--output", type=Path, help=f"Новый ZIP. По умолчанию в папке сборки — {ARCHIVE}"
    )
    parser.add_argument("--validation", type=Path, help="Включить результат проверки как validation.json")
    parser.add_argument("--demo-report", type=Path, help="Включить отчёт как demo-report.html")
    args = parser.parse_args(argv)
    output = args.output or args.dist / ARCHIVE
    try:
        count = package(args.dist, output, validation=args.validation, demo_report=args.demo_report)
    except (OSError, ValueError, BadZipFile, RuntimeError) as exc:
        parser.exit(1, f"Не удалось создать архив. {exc}\n")
    print(f"{output.absolute()}\nФайлов в архиве — {count}. CRC и SHA-256 проверены.")


if __name__ == "__main__":
    main()
