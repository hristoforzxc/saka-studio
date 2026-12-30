"""Read-only file analysis and address mapping. Slow parsers run in a separate process."""

import itertools
import json
import logging
import mmap
import os
import struct
import zipfile
from contextlib import contextmanager
from pathlib import Path

MIB = 1024 * 1024
MAX_ROWS = 50000

logger = logging.getLogger(__name__)
_READER_ERRORS = (
    OSError, ValueError, EOFError, LookupError, ImportError, RuntimeError,
    ArithmeticError, struct.error, zipfile.BadZipFile,
)


@contextmanager
def optional_reader(report, warning, limit):
    """Preserve the base report if a secondary reader cannot finish."""
    try:
        yield
    except _READER_ERRORS as exc:
        reason = str(exc) or type(exc).__name__
    except Exception as exc:
        # Third-party readers can raise their own exceptions. Retain a traceback.
        logger.exception("Unexpected error in a secondary reader")
        reason = str(exc) or type(exc).__name__
    else:
        return
    report["warnings"].append(warning + reason[:limit])


@contextmanager
def worker_result(request_file, *, default=None):
    """Deliver a single JSON reply, including request and serialization failures."""
    output: dict[str, object] = {}
    try:
        yield output
        body = json.dumps(output, ensure_ascii=False, default=default)
    except (*_READER_ERRORS, TypeError) as exc:
        body = json.dumps({"error": str(exc) or type(exc).__name__})
    except Exception as exc:
        logger.exception("Unexpected worker failure")
        body = json.dumps({"error": str(exc) or type(exc).__name__})
    Path(request_file).with_name("result.json").write_text(
        body, encoding="utf-8", errors="backslashreplace"
    )


def stamp(handle):
    stat = os.fstat(handle.fileno())
    return [stat.st_size, stat.st_mtime_ns, stat.st_dev, stat.st_ino]


@contextmanager
def binary(path):
    with Path(path).open("rb") as handle:
        before = stamp(handle)
        if before[0]:
            with mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as view:
                yield view, before
        else:
            yield b"", before
        if stamp(handle) != before:
            raise ValueError("Файл изменился во время чтения. Откройте его заново.")


def human(value):
    for unit in ("Б", "КиБ", "МиБ", "ГиБ", "ТиБ"):
        if value < 1024 or unit == "ТиБ":
            return f"{value} Б" if unit == "Б" else f"{value:.2f} {unit}"
        value /= 1024


def address(n):
    return "—" if n is None or n < 0 else f"0x{n:08X}"


def to_offset(report, va):
    for offset, start, size in report["maps"]:
        if start <= va < start + size:
            return offset + va - start
    return -1


def to_va(report, pos):
    for offset, start, size in report["maps"]:
        if offset <= pos < offset + size:
            return start + pos - offset
    return -1


def short(value):
    return str(value).replace("\x00", "").strip()[:512]


def add_region(report, data, name, offset, size, va=-1, flags=""):
    if offset < 0 or offset >= len(data) or size <= 0:
        return
    size = min(size, len(data) - offset)
    if va >= 0:
        report["maps"].append((offset, va, size))
    report["sections"].append((short(name) or "—", offset, size, va, flags))


def dotnet(report, path):
    import dnfile

    pe = dnfile.dnPE(str(path), clr_lazy_load=True)
    try:
        if not pe.net or not pe.net.mdtables or not pe.net.mdtables.TypeDef:
            return
        if pe.net.metadata is None:
            raise ValueError("Отсутствует заголовок метаданных CLR.")
        report["meta"]["CLR"] = short(pe.net.metadata.struct.Version.decode("ascii", "replace"))
        for definition in pe.net.mdtables.TypeDef:
            prefix = f"{definition.TypeNamespace}.{definition.TypeName}".strip(".")
            for ref in definition.MethodList:
                method = ref.row
                if not method or not method.Rva or not method.ImplFlags.miIL:
                    continue
                va = report["base"] + method.Rva
                off = to_offset(report, va)
                if off >= 0:
                    report["methods"].append((short(f"{prefix}::{method.Name}"), off, va, ref.row_index))
                if len(report["methods"]) >= MAX_ROWS:
                    report["warnings"].append("Методы .NET ограничены первыми 50 000 записями.")
                    return
    finally:
        pe.close()


def native(report, path, data):
    import lief

    lief.logging.disable()
    fmt = report["format"]
    obj: lief.PE.Binary | lief.MachO.Binary | lief.ELF.Binary | None
    # The native Windows path API in some LIEF builds rejects non-ASCII file names.
    with Path(path).open("rb") as stream:
        source = str(path) if str(path).isascii() else stream
        if fmt == "PE":
            cfg = lief.PE.ParserConfig()
            cfg.parse_signature = cfg.parse_reloc = False
            obj = lief.PE.parse(source, cfg)
        elif fmt == "Mach-O":
            fat = lief.MachO.parse(source)
            obj = fat.at(0) if fat and len(fat) else None
            if fat and len(fat) > 1:
                report["warnings"].append("Универсальный Mach-O. Показан первый архитектурный срез.")
        else:
            obj = lief.ELF.parse(source)
    if obj is None:
        raise ValueError("Заголовок повреждён или формат не поддерживается парсером.")
    abstract = obj.abstract
    header = abstract.header
    arch = header.architecture.name
    bits = 64 if header.is_64 else 32
    arch = {
        "X86_64": "x86-64",
        "X86": "x86",
        "ARM64": "ARM64",
        "ARM": "ARM",
        "MIPS": "MIPS" + str(bits),
        "RISCV": "RISC-V " + str(bits),
    }.get(arch, arch)
    report.update(
        arch=arch, bits=bits, endian=header.endianness.name, entry=obj.entrypoint, base=obj.imagebase
    )
    report["meta"]["Тип объекта"] = header.object_type.name
    if isinstance(obj, lief.PE.Binary):
        report["format"] = "PE32+" if bits == 64 else "PE32"
        if not obj.optional_header.addressof_entrypoint:
            report["entry"] = -1
        report["meta"]["Подсистема"] = obj.optional_header.subsystem.name
        report["maps"].append((0, obj.imagebase, min(len(data), obj.optional_header.sizeof_headers)))
        for section in itertools.islice(obj.sections, 4096):
            perms = "".join(
                c
                for c, flag in [("R", 0x40000000), ("W", 0x80000000), ("X", 0x20000000)]
                if section.characteristics & flag
            )
            add_region(
                report,
                data,
                section.name,
                section.offset,
                section.sizeof_raw_data,
                obj.imagebase + section.virtual_address,
                perms,
            )
        for lib in obj.imports:
            for item in lib.entries:
                va = obj.imagebase + item.iat_address if item.iat_address else -1
                report["symbols"].append(
                    (
                        "Импорт",
                        short(lib.name),
                        short(item.name or f"#{item.ordinal}"),
                        va,
                        to_offset(report, va),
                    )
                )
                if len(report["symbols"]) >= MAX_ROWS:
                    break
            if len(report["symbols"]) >= MAX_ROWS:
                break
        if obj.has_exports:
            exports = obj.get_export()
            if exports is None:
                raise ValueError("Не удалось прочитать таблицу экспорта PE.")
            for fun in itertools.islice(exports.entries, MAX_ROWS):
                va = obj.imagebase + fun.address
                report["symbols"].append(
                    (
                        "Экспорт",
                        short(exports.name),
                        short(fun.name or f"#{fun.ordinal}"),
                        va,
                        to_offset(report, va),
                    )
                )
        if obj.has_resources:
            resources(report, obj.resources)
        if len(obj.data_directories) > 14 and obj.data_directories[14].rva:
            report["format"] += " · .NET"
            with optional_reader(report, "Не удалось прочитать метаданные .NET. ", 200):
                dotnet(report, path)
    else:
        if isinstance(obj, lief.ELF.Binary):
            for elf_section in itertools.islice(obj.sections, 4096):
                if elf_section.type == lief.ELF.Section.TYPE.NOBITS:
                    continue
                va = elf_section.virtual_address if elf_section.flags & 2 else -1
                flags = " ".join(flag.name or str(flag) for flag in elf_section.flags_list)
                add_region(report, data, elf_section.name, elf_section.offset, elf_section.size, va, flags)
            for seg in obj.segments:
                if seg.type == lief.ELF.Segment.TYPE.LOAD and seg.file_offset < len(data):
                    report["maps"].append(
                        (
                            seg.file_offset,
                            seg.virtual_address,
                            min(seg.physical_size, len(data) - seg.file_offset),
                        )
                    )
        else:
            for macho_section in itertools.islice(obj.sections, 4096):
                if "ZEROFILL" in macho_section.type.name:
                    continue
                offset = macho_section.offset + obj.fat_offset
                flags = " ".join(flag.name or str(flag) for flag in macho_section.flags_list)
                add_region(
                    report, data, macho_section.name, offset, macho_section.size,
                    macho_section.virtual_address, flags,
                )
        for kind, items in [
            ("Импорт", abstract.imported_functions),
            ("Экспорт", abstract.exported_functions),
        ]:
            for function in itertools.islice(items, MAX_ROWS):
                va = function.address if function.address else -1
                report["symbols"].append((kind, "", short(function.name), va, to_offset(report, va)))
        report["meta"]["Библиотеки"] = ", ".join(map(str, itertools.islice(abstract.libraries, 120))) or "—"
    if fmt in ("ELF", "Mach-O"):
        # LIEF exposes LC_FUNCTION_STARTS entries relative to the Mach-O image base.
        import bisect

        ranges = sorted(
            (va, va + n, off) for off, va, n in report["maps"][: len(report["sections"])] if n > 0 and va >= 0
        )
        starts = [x[0] for x in ranges]
        seen = set()
        for fn in itertools.islice(obj.functions, MAX_ROWS):
            va = fn.address
            if fmt == "Mach-O" and 0 < va < obj.imagebase:
                va += obj.imagebase
            idx = bisect.bisect_right(starts, va) - 1
            if idx < 0 or not ranges[idx][0] <= va < ranges[idx][1] or va in seen:
                continue
            begin, stop, raw = ranges[idx]
            offset = raw + va - begin
            if not 0 <= offset < len(data):
                continue
            seen.add(va)
            name = short(fn.name) if fn.name else f"sub_{va:X}"
            report["functions"].append((name, offset, va, min(fn.size, stop - va), fmt))
    entry = report["entry"]
    if report["arch"] == "ARM" and entry > 0 and entry & 1:
        report["arch"] = "Thumb"
        entry -= 1
    report["start"] = to_offset(report, entry) if entry > 0 else -1
    if report["start"] >= 0 and report["arch"] == "Thumb":
        report["entry"] = entry
    if len(report["symbols"]) >= MAX_ROWS:
        report["warnings"].append("Индексировано до 50 000 символов каждого типа.")


RESOURCE_NAMES = {
    1: "CURSOR",
    2: "BITMAP",
    3: "ICON",
    4: "MENU",
    5: "DIALOG",
    6: "STRING",
    7: "FONTDIR",
    8: "FONT",
    9: "ACCELERATOR",
    10: "RCDATA",
    11: "MESSAGETABLE",
    12: "GROUP_CURSOR",
    14: "GROUP_ICON",
    16: "VERSION",
    23: "HTML",
    24: "MANIFEST",
}


def resources(report, node, parents=()):
    if len(parents) >= 8:
        return
    for child in node.childs:
        if len(report["resources"]) >= MAX_ROWS:
            return
        name = short(child.name) if child.has_name else str(child.id)
        if not parents and not child.has_name:
            name = RESOURCE_NAMES.get(child.id, name)
        parts = (*parents, name)
        if child.is_directory:
            resources(report, child, parts)
        elif child.is_data:
            pos, size = child.offset, len(child.content)
            if 0 <= pos <= pos + size <= report["size"]:
                report["resources"].append(("/".join(parts), pos, size, child.code_page))


def archive(report, path, data):
    with zipfile.ZipFile(path) as archive_file:
        items = archive_file.infolist()
        if "AndroidManifest.xml" in archive_file.NameToInfo:
            report["format"] = "APK"
        elif "BundleConfig.pb" in archive_file.NameToInfo:
            report["format"] = "AAB"
        elif "META-INF/MANIFEST.MF" in archive_file.NameToInfo:
            report["format"] = "JAR"
        report["meta"]["Записей архива"] = str(len(items))
        report["meta"]["После распаковки"] = human(sum(entry.file_size for entry in items))
        for item in items[:MAX_ROWS]:
            name = short(item.filename)
            if item.is_dir() or not name:
                continue
            report["members"].append(
                (name, item.header_offset, item.compress_size, item.file_size, f"{item.CRC:08X}")
            )
        if len(items) > MAX_ROWS:
            report["warnings"].append("В списке показаны первые 50 000 записей архива.")


def read_member(path, offset, output):
    # Locate by header offset so duplicate names are unambiguous. The archive never supplies a disk path.
    limit = 128 * MIB
    with zipfile.ZipFile(path) as bundle:
        info = next((item for item in bundle.infolist() if item.header_offset == offset), None)
        if not info or info.is_dir():
            raise ValueError("Запись архива не найдена.")
        if info.file_size > limit:
            raise ValueError("Внутри приложения можно открыть запись до 128 МиБ.")
        with bundle.open(info) as src, Path(output).open("xb") as dst:
            while block := src.read(MIB):
                if dst.tell() + len(block) > limit:
                    raise ValueError("Превышен предел размера записи в 128 МиБ.")
                dst.write(block)
            if dst.tell() != info.file_size:
                raise ValueError("Длина записи отличается от описания архива.")
    return str(output)


def stamp_path(path):
    with Path(path).open("rb") as handle:
        return stamp(handle)


def analyze(path, data, version):
    import neoncore

    report = json.loads(neoncore.inspect(str(path), True))
    if report["size"] != len(data) or stamp_path(path) != version:
        raise ValueError("Файл изменился во время чтения. Откройте его заново.")
    report.update(stamp=version, methods=[])
    native_type = "PE" if report["format"].startswith("PE") else report["format"]
    if report["format"] == "PNG" and len(data) >= 24:
        w, h = struct.unpack_from(">II", data, 16)
        report["meta"]["Размер изображения"] = f"{w} × {h}"
    if report["format"] == "Java Class":
        report["meta"]["Версия класса"] = str(int.from_bytes(data[6:8], "big"))
    if report["format"] == "DEX":
        report["meta"]["Версия DEX"] = data[4:7].decode("ascii", "replace")
    if len(data) <= 512 * MIB:
        with optional_reader(report, "Разбор структуры прерван. ", 300):
            if native_type in ("ELF", "PE", "Mach-O"):
                # Keep the validated Sakust header if the independent extended reader cannot continue.
                extended = dict(
                    report,
                    format=native_type,
                    sections=[],
                    maps=[],
                    meta=dict(report["meta"]),
                    warnings=list(report["warnings"]),
                    functions=list(report["functions"]),
                    resources=[],
                    symbols=[],
                    methods=[],
                )
                native(extended, path, data)
                report = extended
            elif report["format"] == "ZIP":
                archive(report, path, data)
            else:
                from formats import parse_structure

                parse_structure(report, data)
    elif native_type in (
        "ELF",
        "PE",
        "Mach-O",
        "ZIP",
        "Java Class",
        "WebAssembly",
        "PNG",
        "DEX",
        "WAVE",
        "AVI",
        "WEBP",
        "RIFF",
        "SQLite",
    ):
        report["warnings"].append("Структурный разбор доступен для файлов до 512 МиБ.")
    return report


ARCHITECTURES = (
    "x86-64",
    "x86",
    "x86-16",
    "ARM64",
    "ARM",
    "Thumb",
    "MIPS32",
    "MIPS64",
    "PPC",
    "PPC64",
    "RISC-V 32",
    "RISC-V 64",
    "SPARC",
)


def disassemble(data, report, offset, arch, big_endian=False, raw_base=0):
    import capstone as cs

    if not 0 <= offset < len(data):
        raise ValueError("Смещение находится за пределами файла.")
    engines = {
        "x86-64": (cs.CS_ARCH_X86, cs.CS_MODE_64),
        "x86": (cs.CS_ARCH_X86, cs.CS_MODE_32),
        "x86-16": (cs.CS_ARCH_X86, cs.CS_MODE_16),
        "ARM64": (cs.CS_ARCH_ARM64, 0),
        "ARM": (cs.CS_ARCH_ARM, cs.CS_MODE_ARM),
        "Thumb": (cs.CS_ARCH_ARM, cs.CS_MODE_THUMB),
        "MIPS32": (cs.CS_ARCH_MIPS, cs.CS_MODE_MIPS32),
        "MIPS64": (cs.CS_ARCH_MIPS, cs.CS_MODE_MIPS64),
        "PPC": (cs.CS_ARCH_PPC, cs.CS_MODE_32),
        "PPC64": (cs.CS_ARCH_PPC, cs.CS_MODE_64),
        "RISC-V 32": (cs.CS_ARCH_RISCV, cs.CS_MODE_RISCV32 | cs.CS_MODE_RISCVC),
        "RISC-V 64": (cs.CS_ARCH_RISCV, cs.CS_MODE_RISCV64 | cs.CS_MODE_RISCVC),
        "SPARC": (cs.CS_ARCH_SPARC, 0),
    }
    family, mode = engines[arch]
    if big_endian:
        mode |= cs.CS_MODE_BIG_ENDIAN
    decoder = cs.Cs(family, mode)
    decoder.skipdata = True
    decoder.detail = True
    start = to_va(report, offset)
    if start < 0:
        start = offset + raw_base
    if not 0 <= start < (1 << 64) - min(32768, len(data) - offset) + 1:
        raise ValueError("Адрес выходит за пределы 64 бит.")
    end = min(len(data), offset + 32768)
    for off, va, size in report["maps"]:
        if off <= offset < off + size:
            end = min(end, off + size)
            break
    rows = []
    for ins in decoder.disasm(data[offset:end], start, count=2048):
        pos = offset + ins.address - start
        kind, target, ref = "data" if not ins.id else "", -1, ""
        if ins.id:
            groups = ins.groups
            if cs.CS_GRP_CALL in groups:
                kind = "call"
            elif cs.CS_GRP_RET in groups or cs.CS_GRP_IRET in groups:
                kind = "return"
            elif cs.CS_GRP_JUMP in groups:
                kind = (
                    "jump"
                    if ins.mnemonic in ("jmp", "ljmp", "b", "b.w", "br", "j", "jr", "bra", "ba", "bx")
                    else "branch"
                )
            if ins.mnemonic in ("ret", "retq", "retn", "retf", "iret", "eret"):
                kind = "return"
            if kind in ("jump", "branch", "call"):
                immediate = [op.imm for op in ins.operands if op.type == cs.CS_OP_IMM]
                if immediate:
                    target = immediate[-1] & ((1 << 64) - 1)
                    ref = "code"
            if family == cs.CS_ARCH_X86:
                from capstone.x86_const import X86_OP_MEM, X86_REG_EIP, X86_REG_RIP

                for op in ins.operands:
                    if op.type != X86_OP_MEM:
                        continue
                    m = op.mem
                    if m.base in (X86_REG_RIP, X86_REG_EIP) and not m.index:
                        target = (ins.address + ins.size + m.disp) & (
                            (1 << (64 if m.base == X86_REG_RIP else 32)) - 1
                        )
                        ref = "data"
                    elif not m.base and not m.index and not m.segment and m.disp >= 0:
                        target, ref = m.disp, "data"
                    if ref:
                        break
        dest = to_offset(report, target) if target >= 0 else -1
        if not report["maps"] and target >= raw_base and target - raw_base < len(data):
            dest = target - raw_base
        rows.append(
            (
                pos,
                ins.address,
                bytes(ins.bytes).hex(" ").upper(),
                ins.mnemonic,
                ins.op_str,
                "",
                kind,
                target,
                dest,
                ref,
            )
        )
    return rows


def cil(data, pos):
    from dncil.cil.body.reader import read_method_body_from_bytes

    body = read_method_body_from_bytes(data[pos : pos + MIB])
    return [
        (
            pos + item.offset,
            item.get_bytes().hex(" ").upper(),
            str(item.opcode),
            str(item.operand) if item.operand is not None else "",
        )
        for item in body.instructions[:20000]
    ]


def worker(request_file):
    with worker_result(request_file) as output:
        request = json.loads(Path(request_file).read_text(encoding="utf8"))
        with binary(request["file"]) as (data, version):
            if "stamp" in request and version != request["stamp"]:
                raise ValueError("Файл изменился. Откройте его заново.")
            mode = request["mode"]
            if mode == "analyze":
                result = analyze(request["file"], data, version)
            elif mode == "compare":
                import neoncore

                with binary(request["other"]) as (other, _):
                    if request.get("expected_hash"):
                        import hashlib

                        if hashlib.sha256(other).hexdigest() != request["expected_hash"]:
                            raise ValueError("Второй файл изменился. Обновите список и повторите сравнение.")
                    result = json.loads(neoncore.compare(request["file"], request["other"]))
                    from structured_diff import diff_structured
                    from text_diff import diff_text

                    text_comparison = diff_text(request["file"], request["other"])
                    if text_comparison:
                        result["text"] = text_comparison
                    structured = diff_structured(request["file"], request["other"], request.get("key", ""))
                    if structured:
                        result["structured"] = structured
            elif mode == "search":
                import neoncore

                result = neoncore.locate(
                    request["file"],
                    bytes.fromhex(request["hex"]),
                    request["start"],
                    bool(request.get("reverse")),
                )
            elif mode == "cil":
                result = cil(data, request["offset"])
            elif mode == "disassemble":
                result = disassemble(
                    data,
                    request,
                    request["offset"],
                    request["arch"],
                    request["big_endian"],
                    request["raw_base"],
                )
            elif mode == "member":
                result = read_member(request["file"], request["offset"], request["output"])
            elif mode == "module":
                from engines import run_module

                result = run_module(request, Path(request_file).parent)
            else:
                raise ValueError("Неизвестная операция.")
        output["value"] = result
