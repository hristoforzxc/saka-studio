"""Small, bounded file-structure readers. All addresses here are file offsets."""

from struct import unpack_from

from analysis import MAX_ROWS, add_region, human, short


class Reader:
    def __init__(self, data, pos=0, end=None):
        self.data = data
        self.pos = pos
        self.end = len(data) if end is None else end

    def skip(self, size):
        start = self.pos
        if size < 0 or start + size > self.end:
            raise ValueError(f"Неполная запись по смещению 0x{start:X}.")
        self.pos += size
        return start

    def uint(self, size):
        start = self.skip(size)
        return int.from_bytes(self.data[start : self.pos], "big")

    def leb(self):
        value = 0
        for shift in range(0, 35, 7):
            part = self.uint(1)
            value |= (part & 127) << shift
            if part < 128 and value < 2**32:
                return value
        raise ValueError("Неверное число LEB128.")

    def text(self, size):
        start = self.skip(size)
        return short(self.data[start : start + min(size, 1024)].decode("utf8", "replace"))


def java(report, data):
    report.update(arch="JVM", endian="BIG")
    stream = Reader(data, 8)
    count = stream.uint(2)
    constants = {}
    classes = {}
    sizes = {
        3: 4,
        4: 4,
        5: 8,
        6: 8,
        8: 2,
        9: 4,
        10: 4,
        11: 4,
        12: 4,
        15: 3,
        16: 2,
        17: 4,
        18: 4,
        19: 2,
        20: 2,
    }
    index = 1
    while index < count:
        tag = stream.uint(1)
        if tag == 1:
            constants[index] = stream.text(stream.uint(2))
        elif tag == 7:
            classes[index] = stream.uint(2)
        elif tag in sizes:
            stream.skip(sizes[tag])
        else:
            raise ValueError(f"Неизвестный тег JVM {tag}.")
        index += 2 if tag in (5, 6) else 1
    add_region(report, data, "Constant pool", 10, stream.pos - 10)
    stream.skip(2)
    # Constant pool indices start at 1, so 0 also covers a missing class entry.
    owner = constants.get(classes.get(stream.uint(2), 0), "—").replace("/", ".")
    report["meta"]["Класс"] = owner
    stream.skip(2)
    stream.skip(2 * stream.uint(2))
    for kind, label in [("Поле", "Поля"), ("Метод", "Методы")]:
        n = stream.uint(2)
        report["meta"][label] = str(n)
        for _ in range(n):
            start = stream.skip(2)
            name = constants.get(stream.uint(2), "?")
            signature = constants.get(stream.uint(2), "")
            pos = start
            for _ in range(stream.uint(2)):
                attribute = constants.get(stream.uint(2))
                size = stream.uint(4)
                payload = stream.skip(size)
                if attribute == "Code" and size >= 8:
                    length = unpack_from(">I", data, payload + 4)[0]
                    if length > size - 8:
                        raise ValueError("Неверная длина байткода JVM.")
                    pos = payload + 8
                    add_region(report, data, name + signature, pos, length, flags="JVM")
            if len(report["symbols"]) >= MAX_ROWS:
                report["warnings"].append("Список символов JVM ограничен 50 000 записями.")
                return
            report["symbols"].append((kind, owner, short(name + " " + signature), -1, pos))


def dex(report, data):
    report["arch"] = "Dalvik"
    header_size, endian_tag = unpack_from("<II", data, 36)
    if endian_tag != 0x12345678 or not 112 <= header_size <= len(data):
        raise ValueError("Заголовок DEX повреждён или использует другой порядок байтов.")
    add_region(report, data, "header", 0, header_size)
    for index, (name, stride) in enumerate(
        [
            ("string_ids", 4),
            ("type_ids", 4),
            ("proto_ids", 12),
            ("field_ids", 8),
            ("method_ids", 8),
            ("class_defs", 32),
            ("data", 1),
        ]
    ):
        count, offset = unpack_from("<II", data, 56 + index * 8)
        if count and (not offset or offset + count * stride > len(data)):
            raise ValueError(f"Таблица {name} выходит за границы DEX.")
        if count:
            add_region(report, data, name, offset, count * stride, flags=f"× {count}" if stride > 1 else "")
    nstrings, strings, ntypes, types = unpack_from("<IIII", data, 56)
    nmethods, methods, nclasses, _ = unpack_from("<IIII", data, 88)
    report["meta"].update({"Классы": str(nclasses), "Ссылки на методы": str(nmethods)})

    def string_at(index):
        if index >= nstrings:
            raise ValueError("Индекс строки DEX вне таблицы.")
        reader = Reader(data, unpack_from("<I", data, strings + index * 4)[0])
        reader.leb()
        return short(data[reader.pos : reader.pos + 512].split(b"\0", 1)[0].decode("utf8", "replace"))

    for index in range(min(nmethods, MAX_ROWS)):
        offset = methods + index * 8
        class_id, _, name_id = unpack_from("<HHI", data, offset)
        if class_id >= ntypes:
            raise ValueError("Неверный индекс класса DEX.")
        owner = string_at(unpack_from("<I", data, types + 4 * class_id)[0])
        report["symbols"].append(("Метод", owner, string_at(name_id), -1, offset))
    if nmethods > MAX_ROWS:
        report["warnings"].append("Список ссылок DEX ограничен 50 000 записями.")


def wasm(report, data):
    names = (
        "Custom",
        "Type",
        "Import",
        "Function",
        "Table",
        "Memory",
        "Global",
        "Export",
        "Start",
        "Element",
        "Code",
        "Data",
        "Data count",
        "Tag",
    )
    report["arch"] = "Wasm"
    if data[4:8] != b"\1\0\0\0":
        raise ValueError("Ожидается двоичный модуль WebAssembly версии 1.")
    stream = Reader(data, 8)
    while stream.pos < stream.end:
        start = stream.pos
        key = stream.uint(1)
        size = stream.leb()
        payload = stream.skip(size)
        section = Reader(data, payload, stream.pos)
        name = names[key] if key < len(names) else f"ID {key}"
        if key == 0:
            name += " · " + section.text(section.leb())
        add_region(report, data, name, start, stream.pos - start)
        if key == 7:
            for _ in range(section.leb()):
                pos = section.pos
                title = section.text(section.leb())
                kind = section.uint(1)
                idx = section.leb()
                target = {0: "func", 1: "table", 2: "memory", 3: "global", 4: "tag"}.get(kind, "?")
                report["symbols"].append(("Экспорт", f"{target} #{idx}", title, -1, pos))
                if len(report["symbols"]) >= MAX_ROWS:
                    raise ValueError("Показаны первые 50 000 экспортов.")
        if len(report["sections"]) >= 4096:
            raise ValueError("Показаны первые 4 096 разделов.")


def chunks(report, data):
    png = report["format"] == "PNG"
    stream = Reader(data, 8 if png else 12)
    while stream.pos < stream.end:
        start = stream.pos
        if png:
            size = stream.uint(4)
            name = stream.text(4)
            stream.skip(size + 4)
        else:
            name = stream.text(4)
            size = unpack_from("<I", data, stream.skip(4))[0]
            payload = stream.skip(size)
            if size & 1 and stream.pos < stream.end:
                stream.skip(1)
            if name == "fmt" and report["format"] == "WAVE" and size >= 16:
                _, channels, rate, _, _, bits = unpack_from("<HHIIHH", data, payload)
                report["meta"]["Звук"] = f"{rate} Гц · {bits} бит · каналов {channels}"
        add_region(report, data, name, start, stream.pos - start)
        if png and name == "IEND":
            break
        if len(report["sections"]) >= 4096:
            raise ValueError("Показаны первые 4 096 блоков.")


def sqlite(report, data):
    if len(data) < 100:
        raise ValueError("Заголовок SQLite короче 100 байтов.")
    size = unpack_from(">H", data, 16)[0]
    size = 65536 if size == 1 else size
    if not 512 <= size <= 65536 or size & (size - 1):
        raise ValueError("Недопустимый размер страницы SQLite.")
    count = (len(data) + size - 1) // size
    report["meta"].update(
        {
            "Размер страницы": human(size),
            "Страницы": str(count),
            "Версия пользователя": str(unpack_from(">i", data, 60)[0]),
        }
    )
    add_region(report, data, "Заголовок SQLite", 0, 100)
    kinds = {2: "Ветвь индекса", 5: "Ветвь таблицы", 10: "Лист индекса", 13: "Лист таблицы"}
    for index in range(min(count, 4096)):
        pos = index * size + (100 if index == 0 else 0)
        if pos < len(data):
            add_region(
                report,
                data,
                f"Страница {index + 1}",
                pos,
                (index + 1) * size - pos,
                flags=kinds.get(data[pos], ""),
            )
    if count > 4096:
        report["warnings"].append("Показаны первые 4 096 страниц базы.")


def parse_structure(report, data):
    parsers = {
        "Java Class": java,
        "DEX": dex,
        "WebAssembly": wasm,
        "PNG": chunks,
        "WAVE": chunks,
        "AVI": chunks,
        "WEBP": chunks,
        "RIFF": chunks,
        "SQLite": sqlite,
    }
    parser = parsers.get(report["format"])
    if parser:
        parser(report, data)
