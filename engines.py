"""Adapters for installed tools. All paths and arguments are passed directly, without a shell."""

import base64
import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from app_info import NAME, PREVIOUS

ROOT = Path(__file__).resolve().parent
CATALOG = ROOT / "reverse-tools.txt"
if not CATALOG.is_file():
    CATALOG = ROOT.parent / "reverse-tools.txt"
OUTPUT_LIMIT = 24 * 1024 * 1024


@dataclass(frozen=True)
class Module:
    filename: str
    summary: str
    formats: tuple
    args: tuple = ()


NATIVE = ("PE", "ELF", "Mach-O")
JVM = ("Java Class", "JAR")
ANDROID = ("APK", "DEX", "AAB")
MEDIA = ("MP3", "FLAC", "WAVE", "Ogg", "ISO BMFF", "AVI", "Matroska", "WEBP", "RIFF")
ARCHIVES = ("ZIP", "7-Zip", "GZIP", "RAR", "XZ", "APK", "JAR", "AAB")
MODULES = {
    "Ghidra": Module("analyzeHeadless.bat", "Псевдокод C и навигация по функциям", NATIVE),
    "JADX": Module("jadx-*-all.jar", "Декомпиляция в Java", ANDROID + JVM),
    "javap": Module("javap.exe", "Байткод, поля и сигнатуры JVM", ("Java Class",)),
    "Apktool": Module("apktool.jar", "Манифест и XML-ресурсы Android", ("APK",)),
    "radare2": Module("rabin2.exe", "Заголовки, секции и библиотеки", NATIVE + ANDROID),
    "ffprobe": Module("ffprobe.exe", "Метаданные и потоки в JSON", MEDIA + ("PNG", "GIF", "JPEG")),
    "jdeps": Module("jdeps.exe", "Зависимости классов Java", JVM, ("-verbose:class", "-filter:none")),
    "jar": Module(
        "jar.exe",
        "Оглавление и размеры элементов",
        ("JAR", "ZIP", "APK", "AAB"),
        ("--list", "--verbose", "--file"),
    ),
    "ILSpy": Module("ilspycmd.exe", "Декомпиляция .NET в C#", (".NET",)),
    "ILDasm": Module("ildasm.exe", "Разметка и байткод CIL", (".NET",), ("/text", "/utf8", "/nobar")),
    "7-Zip": Module("7z.exe", "Состав архива и параметры сжатия", ARCHIVES, ("l", "-slt", "-sccUTF-8", "--")),
    "ExifTool": Module(
        "exiftool.exe", "Метаданные и EXIF в JSON", MEDIA + ("JPEG", "PNG", "GIF", "PDF"), ("-j", "-G")
    ),
    "MediaInfo": Module("MediaInfo.exe", "Параметры медиаконтейнера", MEDIA, ("--Output=JSON",)),
    "qpdf": Module("qpdf.exe", "Страницы и объекты документа", ("PDF",), ("--show-pages",)),
    "capinfos": Module("capinfos.exe", "Сводка по файлу захвата", ("PCAP", "PCAPNG")),
    "WABT": Module("wasm-objdump.exe", "Секции и инструкции WebAssembly", ("WebAssembly",), ("-x", "-d")),
    "SPIRV-Tools": Module("spirv-dis.exe", "Инструкции шейдера SPIR-V", ("SPIR-V",)),
    "DUMPBIN": Module(
        "dumpbin.exe",
        "Заголовки, импорт и экспорт PE",
        ("PE",),
        ("/nologo", "/headers", "/imports", "/exports"),
    ),
    "llvm-readobj": Module(
        "llvm-readobj.exe",
        "Заголовки, секции и символы",
        NATIVE,
        ("--file-headers", "--sections", "--symbols"),
    ),
    "llvm-objdump": Module("llvm-objdump.exe", "Дизассемблирование секций кода", NATIVE, ("-d",)),
    "llvm-nm": Module("llvm-nm.exe", "Имена и адреса символов", NATIVE + ("LLVM BC",), ("-n",)),
    "llvm-size": Module("llvm-size.exe", "Размеры секций", NATIVE, ("-A",)),
    "objdump": Module("objdump.exe", "Заголовки и символы", NATIVE, ("-x",)),
    "readelf": Module("readelf.exe", "Заголовки и секции ELF", ("ELF",), ("-h", "-l", "-S", "-W")),
    "nm": Module("nm.exe", "Таблица символов", NATIVE, ("-n",)),
    "size": Module("size.exe", "Размеры секций", NATIVE, ("-A",)),
}
JAVA_MODULES = ("Ghidra", "JADX", "Apktool")
JVM_FLAGS = ("-Xms16m", "-XX:+UseSerialGC", "-XX:ActiveProcessorCount=2", "-XX:ReservedCodeCacheSize=64m")
FILES = {"Java": "java.exe", **{name: module.filename for name, module in MODULES.items()}}


def ready(paths, name):
    return bool(paths.get(name) and (name not in JAVA_MODULES or paths.get("Java")))


def recommended(paths, fmt):
    matches = [
        name
        for name, mod in MODULES.items()
        if ready(paths, name) and any(part in fmt for part in mod.formats)
    ]
    if ".NET" in fmt and "ILSpy" in matches:
        matches.remove("ILSpy")
        matches.insert(0, "ILSpy")
    return matches


def catalog():
    group = section = ""
    lines = iter(CATALOG.read_text(encoding="utf-8-sig").splitlines())
    for line in lines:
        if "] — " in line:
            title, description = line.split("] — ", 1)
            name, types = title.rsplit(" [", 1)
            url, _, notice = next(lines).partition(" ")
            yield name, section, types, description, group, url, notice
        elif " / " in line:
            group, section = line.split(" / ", 1)


def private_modules(product=NAME):
    local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    return local / product / "Modules"


def verify_private_module(path):
    for folder in (private_modules(), private_modules(PREVIOUS)):
        if path != folder and path.is_relative_to(folder):
            package = path.relative_to(folder).parts[0]
            break
    else:
        return
    checksums = json.loads((ROOT / "module-hashes.json").read_text(encoding="utf-8"))
    for name, checksum in checksums.items():
        if name.split("/", 1)[0] != package:
            continue
        file = folder / name
        with file.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if actual != checksum:
            raise ValueError(f"Изменился файл модуля {file.name}. Укажите проверенную копию в настройках.")


def installed_paths():
    # Only inspect program directories, never the current input directory.
    folders = [Path(p.strip('"')) for p in os.get_exec_path() if p and Path(p.strip('"')).is_absolute()]
    folders = [p for p in folders if not str(p).startswith("\\\\")]
    tools = Path.home() / "Tools"
    folders.extend(
        [
            tools / "ghidra" / "support",
            tools / "jadx" / "bin",
            tools / "radare2" / "bin",
            tools / "apktool",
            Path.home() / ".local" / "bin",
            Path.home() / ".dotnet" / "tools",
        ]
    )
    program_files = Path(os.environ.get("ProgramFiles", "C:/Program Files"))
    folders.extend(program_files / sub for sub in ("7-Zip", "Wireshark", "LLVM/bin"))
    if os.getenv("JAVA_HOME"):
        folders.append(Path(os.environ["JAVA_HOME"]) / "bin")

    # One directory listing per candidate folder avoids hundreds of separate file queries.
    wanted = {name.casefold() for name in FILES.values()} | {"jadx.bat", "radare2.exe"}
    found: dict[str, Path] = {}
    for folder in dict.fromkeys(folders):
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    key = entry.name.casefold()
                    if key in wanted and entry.is_file():
                        found.setdefault(key, Path(entry.path))
        except OSError:
            continue

    paths = {name: found.get(filename.casefold()) for name, filename in FILES.items()}
    jadx = found.get("jadx.bat")
    if jadx:
        jars = sorted((jadx.parent.parent / "lib").glob("jadx-*-all.jar"))
        paths["JADX"] = jars[-1] if jars else None
    paths["radare2"] = found.get("radare2.exe") or paths["radare2"]
    # The private installation takes priority over any unrelated programs on PATH.
    directories = (private_modules(), private_modules(PREVIOUS))
    for name, relative in {
        "Ghidra": "ghidra_12.2_PUBLIC/support/analyzeHeadless.bat",
        "radare2": "radare2-6.2.4-w64/bin/radare2.exe",
        "ffprobe": "ffmpeg-9.1-essentials_build/bin/ffprobe.exe",
        "7-Zip": "7zip-26.06/7z.exe",
    }.items():
        for directory in directories:
            path = directory / relative
            if path.is_file():
                paths[name] = path
                break
    return paths


def ghidra_args(paths, file, work, offset):
    support = paths["Ghidra"].parent
    utility = support.parent / "Ghidra/Framework/Utility/lib/Utility.jar"
    if not utility.is_file():
        raise ValueError("Укажите analyzeHeadless.bat из установленной сборки Ghidra.")
    script_dir = work / "scripts"
    script_dir.mkdir()
    shutil.copyfile(ROOT / "SakaExport.java", script_dir / "SakaExport.java")
    flags = []
    for line in (support / "launch.properties").read_text(encoding="utf-8-sig").splitlines():
        if line.startswith(("VMARGS=", "VMARGS_WINDOWS=")):
            flags.append(line.split("=", 1)[1].strip())
    return [
        paths["Java"],
        *flags,
        *JVM_FLAGS,
        "-Xmx1536m",
        "-Djava.awt.headless=true",
        "-cp",
        utility,
        "ghidra.Ghidra",
        "ghidra.app.util.headless.AnalyzeHeadless",
        work,
        "SakaAnalysis",
        "-import",
        file,
        "-analysisTimeoutPerFile",
        "120",
        "-max-cpu",
        "3",
        "-scriptPath",
        script_dir,
        "-postScript",
        "SakaExport.java",
        work / "functions.tsv",
        str(offset),
        "-deleteProject",
    ]


def command(name, paths, file, work, offset):
    if name in JAVA_MODULES and not paths.get("Java"):
        raise ValueError("Укажите путь к java.exe в настройках модулей.")
    program = paths.get(name)
    if not program or not program.is_file():
        raise ValueError(f"Укажите путь к модулю {name} в настройках.")
    if name == "Ghidra":
        args = ghidra_args(paths, file, work, offset)
    elif name == "JADX":
        args = [
            paths["Java"],
            *JVM_FLAGS,
            "-Xmx1536m",
            "-Dfile.encoding=UTF-8",
            "-cp",
            program,
            "jadx.cli.JadxCLI",
            "--no-res",
            "--threads-count",
            "3",
            "-d",
            work / "result",
            file,
        ]
    elif name == "Apktool":
        args = [
            paths["Java"],
            *JVM_FLAGS,
            "-Xmx1g",
            "-jar",
            program,
            "d",
            "--no-src",
            "-p",
            work / "frame",
            "-o",
            work / "result",
            file,
        ]
    elif name == "javap":
        args = [program, "-J-Dfile.encoding=UTF-8", "-p", "-c", "-s", file]
    elif name == "radare2":
        if program.name.lower() == "radare2.exe":
            args = [program, "-N", "-q", "-e", "scr.color=0", "-c", "iI", "-c", "iS", "-c", "il", file]
        else:
            args = [program, "-I", "-S", "-l", file]
    elif name == "ffprobe":
        args = [
            program,
            "-v",
            "error",
            "-protocol_whitelist",
            "file",
            "-print_format",
            "json",
            "-show_streams",
            "-show_format",
            file,
        ]
    elif name in MODULES:
        args = [program, *MODULES[name].args, file]
    else:
        raise ValueError("Неизвестный модуль")
    if name in ("javap", "jar", "jdeps"):
        args[1:1] = ["-J" + flag for flag in JVM_FLAGS]
    return [str(x) for x in args]


def parse_output(name, work, text, status):
    entries = []
    notes = []
    if name == "Ghidra":
        output = work / "functions.tsv"
        if output.is_file():
            size = 0
            with output.open(encoding="utf-8") as stream:
                for line in stream:
                    if line.strip() == "DONE":
                        break
                    if line.strip() == "LIMIT":
                        notes.append("Показаны первые 600 функций и выбранная функция.")
                        continue
                    size += len(line)
                    if size > OUTPUT_LIMIT:
                        notes.append("Достигнут лимит вывода 24 МиБ.")
                        break
                    off, va, encoded_name, kind, data = line.rstrip("\n").split("\t")
                    title = base64.b64decode(encoded_name).decode("utf-8", "replace")
                    code = base64.b64decode(data).decode("utf-8", "replace")
                    if kind == "ERROR":
                        code = "Ошибка декомпиляции\n" + code
                    entries.append((title, "0x" + va, int(off), code))
                else:
                    notes.append("Анализ завершился частично.")
    elif name in ("JADX", "Apktool"):
        folder = work / "result"
        suffix = "*.java" if name == "JADX" else "*.xml"
        size = 0
        for entry in folder.rglob(suffix):
            if not entry.is_file() or not entry.resolve().is_relative_to(folder.resolve()):
                continue
            size += entry.stat().st_size
            if size > OUTPUT_LIMIT or len(entries) >= 3000:
                notes.append("Показано до 3 000 файлов или 24 МиБ текста.")
                break
            title = entry.relative_to(folder).as_posix().removeprefix("sources/")
            entries.append((title, "", -1, entry.read_text(encoding="utf-8", errors="replace")))
        entries.sort(key=lambda x: (x[0] != "AndroidManifest.xml", x[0].casefold()))
    elif status == 0 and text.strip():
        entries.append((name, "", -1, text))
    if not entries:
        raise ValueError(
            f"{name} не вернул результат (код {status}). Проверьте формат и путь к модулю.\n\n" + text[-2600:]
        )
    if status != 0:
        notes.append(f"{name} завершился с кодом {status}. Показан частичный результат.")
    return entries, " ".join(notes)


@contextmanager
def system_libraries():
    # Windows children must resolve their own DLLs, outside the PyInstaller directory.
    bundled = os.name == "nt" and getattr(sys, "frozen", False)
    if bundled:
        ctypes.windll.kernel32.SetDllDirectoryW(None)
    try:
        yield
    finally:
        if bundled:
            ctypes.windll.kernel32.SetDllDirectoryW(getattr(sys, "_MEIPASS", None))


def contain_children():
    """Keep the job handle in this worker only, so cancellation closes its whole child tree."""
    if os.name != "nt":
        return
    from ctypes import wintypes

    class Limits(ctypes.Structure):
        _fields_ = [
            ("process_time", ctypes.c_longlong),
            ("job_time", ctypes.c_longlong),
            ("flags", wintypes.DWORD),
            ("min_ws", ctypes.c_size_t),
            ("max_ws", ctypes.c_size_t),
            ("processes", wintypes.DWORD),
            ("affinity", ctypes.c_size_t),
            ("priority", wintypes.DWORD),
            ("scheduling", wintypes.DWORD),
            ("io", ctypes.c_ulonglong * 6),
            ("memory", ctypes.c_size_t * 4),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    handle = kernel.CreateJobObjectW(None, None)
    limits = Limits(flags=0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not (
        handle
        and kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits))
        and kernel.AssignProcessToJobObject(handle, kernel.GetCurrentProcess())
    ):
        raise ctypes.WinError(ctypes.get_last_error())


def _execute(name, args, work):
    env = None
    if name == "ExifTool":
        # Avoid Perl locale diagnostics mixed into the JSON output.
        env = {**os.environ, "LC_ALL": "C", "LC_CTYPE": "C", "LANG": "C"}
    with (
        system_libraries(),
        subprocess.Popen(
            args,
            cwd=work,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as process,
    ):
        assert process.stdout is not None
        output = process.stdout.read(OUTPUT_LIMIT + 1)
        if len(output) > OUTPUT_LIMIT:
            process.kill()
            raise ValueError(f"{name} превысил предел текстового вывода 24 МиБ.")
        status = process.wait()
    return status, output


COPY_LIMIT = 512 * 1024**2


@contextmanager
def _module_input(name, file, work):
    # Some Windows builds of GNU binutils reject even valid Unicode arguments.
    # Use a relative name so the user's TEMP path need not be ASCII either.
    if name not in ("readelf", "objdump", "nm", "size") or str(file).isascii():
        yield file
        return

    target = work / "input.bin"
    dest = target.open("xb")
    try:
        with dest, file.open("rb") as source:
            initial = os.fstat(source.fileno())
            remaining = initial.st_size
            if remaining > COPY_LIMIT:
                raise ValueError("Для этого модуля и файла свыше 512 МиБ нужен путь из символов ASCII.")
            while remaining:
                block = source.read(min(1024**2, remaining))
                if not block:
                    raise ValueError("Файл изменился при подготовке данных для модуля.")
                dest.write(block)
                remaining -= len(block)
            latest = file.stat()
            if (
                source.read(1)
                or not os.path.samestat(initial, latest)
                or initial.st_size != latest.st_size
                or initial.st_mtime_ns != latest.st_mtime_ns
            ):
                raise ValueError("Файл изменился при подготовке данных для модуля.")
        yield Path(target.name)
    finally:
        target.unlink(missing_ok=True)


def run_module(request, work):
    name = request["name"]
    paths = {key: Path(value) for key, value in request["paths"].items() if value}
    file = Path(request["file"]).absolute()
    if name not in MODULES:
        raise ValueError("Неизвестный модуль.")
    if not ready(paths, name):
        raise ValueError(f"Проверьте путь к модулю {name} в настройках.")
    verify_private_module(paths[name])
    if any(file.samefile(path) for path in paths.values() if path.is_file()):
        raise ValueError("Файл анализа совпадает с программой модуля.")
    contain_children()
    with _module_input(name, file, work) as entered:
        args = command(name, paths, entered, work, request["offset"])
        status, output = _execute(name, args, work)
    retry_note = ""
    if name == "ILDasm" and status == 1 and re.search(
        rb"(?im)^INVALID COMMAND LINE OPTION: /(?:text|nobar)\s*$", output
    ):
        # The .NET SDK console edition rejects the desktop edition's GUI switches.
        status, output = _execute(name, [args[0], "/utf8", args[-1]], work)
    elif name == "radare2":
        primary = paths[name]
        alternate = primary.with_name(
            "rabin2.exe" if primary.name.lower() == "radare2.exe" else "radare2.exe"
        )
        for program in (alternate if alternate.is_file() else primary, primary):
            if status not in (3221225477, -1073741819):
                break
            verify_private_module(program)
            paths[name] = program
            args = command(name, paths, file, work, request["offset"])
            status, output = _execute(name, args, work)
            retry_note = f"Повторный запуск через {program.name}. "
    text = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", output.decode("utf8", "replace")).replace("\r\n", "\n")
    entries, notes = parse_output(name, work, text, status)
    return {"entries": entries, "notes": (retry_note + notes).strip()}
