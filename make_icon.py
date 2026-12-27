"""Build the Windows icon from the supplied logo. Run with Pillow installed."""

from io import BytesIO
from pathlib import Path
from struct import pack

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent
SIZES = (16, 20, 24, 28, 32, 40, 48, 56, 64, 72, 80, 96, 128, 256)


def make_frame(image, size):
    # Reduce the background margin at taskbar sizes so the eyes and smile stay legible.
    pad = 61 if size <= 24 else 52 if size <= 40 else 39 if size <= 64 else 24 if size <= 96 else 0
    x, y = image.width // 2, image.height // 2 + round(pad * 0.12)
    r = image.width // 2 - pad
    frame = image.crop((x - r, y - r, x + r, y + r)).resize((size, size), Image.Resampling.LANCZOS)
    if size <= 64:
        frame = frame.filter(ImageFilter.UnsharpMask(radius=0.65, percent=68, threshold=3))
    edge = size * 6
    mask = Image.new("L", (edge, edge))
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, edge - 1, edge - 1), radius=round(edge * 0.20), fill=255)
    frame.putalpha(mask.resize((size, size), Image.Resampling.LANCZOS))
    data = BytesIO()
    frame.save(data, format="PNG", optimize=True)
    return data.getvalue()


def build():
    with Image.open(ROOT / "logo.png") as source:
        if source.size != (400, 400):
            raise ValueError("Expected a 400 x 400 logo")
        frames = [make_frame(source.convert("RGB"), n) for n in SIZES]
    table = bytearray(pack("<HHH", 0, 1, len(frames)))
    offset = 6 + 16 * len(frames)
    for n, data in zip(SIZES, frames):
        table.extend(pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(data), offset))
        offset += len(data)
    (ROOT / "saka.ico").write_bytes(table + b"".join(frames))


if __name__ == "__main__":
    build()
