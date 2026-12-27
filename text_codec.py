"""Shared text detection, strict decoding and byte-accurate line locations."""

import codecs
import io
import re

ENCODINGS = {
    "UTF-8": "utf-8",
    "UTF-16 LE": "utf-16-le",
    "UTF-16 BE": "utf-16-be",
    "UTF-32 LE": "utf-32-le",
    "UTF-32 BE": "utf-32-be",
    "Windows-1251": "cp1251",
    "Windows-1252": "cp1252",
    "CP866": "cp866",
    "KOI8-R": "koi8-r",
    "Latin-1": "latin1",
}
BOMS = {
    "UTF-32 LE": codecs.BOM_UTF32_LE,
    "UTF-32 BE": codecs.BOM_UTF32_BE,
    "UTF-8": codecs.BOM_UTF8,
    "UTF-16 LE": codecs.BOM_UTF16_LE,
    "UTF-16 BE": codecs.BOM_UTF16_BE,
}


def decode(data, encoding, truncated):
    codec = ENCODINGS[encoding]
    bom = BOMS.get(encoding, b"")
    start = len(bom) if data.startswith(bom) else 0
    # At the preview boundary an otherwise valid character may be incomplete.
    return codecs.getincrementaldecoder(codec)().decode(data[start:], final=not truncated), start


def detect(data, truncated):
    if not data or data.startswith((b"MZ\x90\0", b"\x7fELF", b"PK\x03\x04", b"\x89PNG", b"\xff\xd8\xff")):
        return None
    candidates = [name for name, bom in BOMS.items() if data.startswith(bom)]
    sample = data[:8192]
    if candidates:
        candidates = candidates[:1]
    elif b"\0" in sample or b"\x04" in sample:
        # In BOM-less UTF-16, Latin and Cyrillic often alternate with 00 and 04 respectively.
        for side, name in ((1, "UTF-16 LE"), (0, "UTF-16 BE")):
            high, low = sample[side::2], sample[1 - side :: 2]
            latin = high.count(0) > len(high) // 4 and low.count(0) * 16 < len(low)
            cyrillic = len(high) >= 3 and high.count(4) > len(high) // 2 and low.count(4) < high.count(4)
            if latin or cyrillic:
                candidates.append(name)
    else:
        candidates = ["UTF-8", "Windows-1251", "Windows-1252", "Latin-1"]
    for name in candidates:
        try:
            text, _ = decode(data, name, truncated)
        except UnicodeError:
            continue
        if text and "\0" not in text and not re.search(r"[\x01-\x07\x0e-\x1a\x1c-\x1f]", text):
            return name, text
    return None


def lines(text, codec, base):
    for n, line in enumerate(io.StringIO(text, newline=""), 1):
        body = line.rstrip("\r\n")
        yield base, n, body, len(body.encode(codec))
        base += len(line.encode(codec))
