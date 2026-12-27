"""Structure readers exercised with small media files and databases generated in memory."""

import sqlite3
import unittest
import wave
import zlib
from contextlib import closing
from io import BytesIO
from struct import pack

from formats import parse_structure


def png_chunk(name, payload):
    return pack(">I", len(payload)) + name + payload + pack(">I", zlib.crc32(name + payload))


def png_image(split=False):
    header = pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    pixels = zlib.compress(b"\x00\x12\x34\x56")
    parts = (pixels[:3], pixels[3:]) if split else (pixels,)
    return (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", header)
        + b"".join(png_chunk(b"IDAT", part) for part in parts)
        + png_chunk(b"IEND", b"")
    )


def pcm_wave(channels, width, rate):
    buffer = BytesIO()
    with wave.open(buffer, "wb") as sound:
        sound.setnchannels(channels)
        sound.setsampwidth(width)
        sound.setframerate(rate)
        sound.writeframes(bytes(4 * channels * width))
    return buffer.getvalue()


def database(page_size):
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(f"PRAGMA page_size = {page_size}")
        db.execute("PRAGMA user_version = 37")
        db.execute("CREATE TABLE notes (title TEXT)")
        db.execute("CREATE INDEX by_title ON notes (title)")
        db.execute("INSERT INTO notes VALUES ('Заметка')")
        db.commit()
        return db.serialize()


class FormatTest(unittest.TestCase):
    def read_structure(self, kind, data):
        report = {"format": kind, "sections": [], "maps": [], "meta": {}, "warnings": [], "symbols": []}
        parse_structure(report, data)
        self.assertEqual(report["warnings"], [])
        self.assertEqual(report["maps"], [])
        return report

    def test_java_interface_declarations(self):
        # public interface sample.Demo { int value(); } with no executable code.
        def utf8(text):
            data = text.encode()
            return b"\x01" + len(data).to_bytes(2, "big") + data

        pool = (
            utf8("sample/Demo")
            + b"\x07\x00\x01"
            + utf8("java/lang/Object")
            + b"\x07\x00\x03"
            + utf8("value")
            + utf8("()I")
        )
        data = bytes.fromhex("cafebabe 0000 0034 0007") + pool
        data += bytes.fromhex("0601 0002 0004 0000 0000 0001 0401 0005 0006 0000 0000")
        report = self.read_structure("Java Class", data)
        self.assertEqual(report["arch"], "JVM")
        self.assertEqual(report["endian"], "BIG")
        self.assertEqual(report["meta"], {"Класс": "sample.Demo", "Поля": "0", "Методы": "1"})
        self.assertEqual(report["symbols"], [("Метод", "sample.Demo", "value ()I", -1, len(data) - 10)])

    def test_wasm_memory_and_named_custom_section(self):
        # One page of exported memory and a 128-byte custom section, no functions.
        data = bytes.fromhex("0061736d 01000000 05 03 010001 07 07 01 03 6d656d 02 00")
        data += b"\x00\x80\x01\x04info" + bytes(123)
        report = self.read_structure("WebAssembly", data)
        self.assertEqual(report["arch"], "Wasm")
        self.assertEqual([item[0] for item in report["sections"]], ["Memory", "Export", "Custom · info"])
        self.assertEqual(report["symbols"], [("Экспорт", "memory #0", "mem", -1, 16)])

    def test_png_regions_include_chunk_headers_and_crc(self):
        data = png_image()
        report = self.read_structure("PNG", data)
        self.assertEqual(
            report["sections"],
            [
                ("IHDR", 8, 25, -1, ""),
                ("IDAT", 33, len(data) - 45, -1, ""),
                ("IEND", len(data) - 12, 12, -1, ""),
            ],
        )

    def test_png_consecutive_image_chunks_keep_their_own_offsets(self):
        data = png_image(split=True)
        sections = self.read_structure("PNG", data)["sections"]
        self.assertEqual([row[0] for row in sections], ["IHDR", "IDAT", "IDAT", "IEND"])
        self.assertEqual(sections[1][1:3], (33, 15))
        self.assertEqual(sections[2][1:3], (48, len(data) - 60))

    def test_stereo_wave_metadata_and_frames(self):
        report = self.read_structure("WAVE", pcm_wave(2, 2, 48000))
        self.assertEqual(report["meta"]["Звук"], "48000 Гц · 16 бит · каналов 2")
        self.assertEqual(report["sections"], [("fmt", 12, 24, -1, ""), ("data", 36, 24, -1, "")])

    def test_wave_skips_padding_after_odd_sized_chunk(self):
        original = pcm_wave(1, 1, 8000)
        junk = b"JUNK" + pack("<I", 3) + b"abc\0"
        payload = original[8:12] + junk + original[12:]
        data = b"RIFF" + pack("<I", len(payload)) + payload
        report = self.read_structure("WAVE", data)
        self.assertEqual(report["meta"]["Звук"], "8000 Гц · 8 бит · каналов 1")
        self.assertEqual(
            report["sections"],
            [("JUNK", 12, 12, -1, ""), ("fmt", 24, 24, -1, ""), ("data", 48, 12, -1, "")],
        )

    def test_sqlite_header_table_and_index_pages(self):
        report = self.read_structure("SQLite", database(512))
        self.assertEqual(report["meta"]["Версия пользователя"], "37")
        self.assertEqual(report["meta"]["Размер страницы"], "512 Б")
        self.assertEqual(report["meta"]["Страницы"], "3")
        self.assertEqual(
            report["sections"],
            [
                ("Заголовок SQLite", 0, 100, -1, ""),
                ("Страница 1", 100, 412, -1, "Лист таблицы"),
                ("Страница 2", 512, 512, -1, "Лист таблицы"),
                ("Страница 3", 1024, 512, -1, "Лист индекса"),
            ],
        )

    def test_sqlite_64k_page_size_uses_special_header_value(self):
        data = database(65536)
        self.assertEqual(data[16:18], b"\x00\x01")
        report = self.read_structure("SQLite", data)
        self.assertEqual(report["meta"]["Размер страницы"], "64.00 КиБ")
        self.assertEqual(report["meta"]["Страницы"], "3")
        self.assertEqual(report["sections"][-1][1:3], (131072, 65536))


if __name__ == "__main__":
    unittest.main()
