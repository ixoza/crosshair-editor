"""GIGABYTE OSD Sidekick crosshair file codec.

Reverse-engineered from the user's M27Q X Sidekick export and checked against
the Sidekick Import_file/Export_file implementation in OSDSidekick.exe.

File layout:
    0..5      b"@JIMMY"
    6         style/slot number
    7         color index (0..15)
    8..5191   72*72 one-byte pixels (00=off, 01=on)

This is the Sidekick *file* representation. It is not the USB upload format.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

MAGIC = b"@JIMMY"
WIDTH = 72
HEIGHT = 72
PIXEL_COUNT = WIDTH * HEIGHT
HEADER_SIZE = 8
FILE_SIZE = HEADER_SIZE + PIXEL_COUNT

PALETTE: tuple[tuple[str, str], ...] = (
    ("Black", "#000000"),
    ("Gray", "#808080"),
    ("Maroon", "#800000"),
    ("Purple", "#800080"),
    ("Green", "#008000"),
    ("Olive", "#808000"),
    ("Navy", "#000080"),
    ("Teal", "#008080"),
    ("Silver", "#C0C0C0"),
    ("White", "#FEFEFE"),
    ("Red", "#FF0000"),
    ("Magenta", "#FF00FF"),
    ("Lime", "#00FF00"),
    ("Yellow", "#FFFF00"),
    ("Blue", "#0000FF"),
    ("Aqua", "#00FFFF"),
)


class CrosshairFileError(ValueError):
    pass


@dataclass
class CrosshairDocument:
    pixels: list[list[bool]]
    style: int = 1
    color_index: int = 12

    def validate(self) -> None:
        if len(self.pixels) != HEIGHT:
            raise CrosshairFileError(f"Expected {HEIGHT} pixel rows, got {len(self.pixels)}.")
        for y, row in enumerate(self.pixels):
            if len(row) != WIDTH:
                raise CrosshairFileError(
                    f"Row {y} has {len(row)} pixels; expected {WIDTH}."
                )
            if any(type(p) not in (bool, int) or p not in (0, 1) for p in row):
                raise CrosshairFileError(f"Row {y} contains a non-boolean pixel.")
        if not 0 <= self.style <= 255:
            raise CrosshairFileError("Style/slot byte must be between 0 and 255.")
        if not 0 <= self.color_index < len(PALETTE):
            raise CrosshairFileError("Color index must be between 0 and 15.")


def decode_file(data: bytes | bytearray | memoryview) -> CrosshairDocument:
    raw = bytes(data)
    if len(raw) != FILE_SIZE:
        raise CrosshairFileError(
            f"Wrong file size: expected {FILE_SIZE} bytes, got {len(raw)}."
        )
    if raw[:6] != MAGIC:
        raise CrosshairFileError("Missing GIGABYTE Sidekick @JIMMY signature.")
    bitmap = raw[HEADER_SIZE:]
    if any(v not in (0, 1) for v in bitmap):
        raise CrosshairFileError("Pixel data contains values other than 00 or 01.")
    pixels = [
        [bool(bitmap[y * WIDTH + x]) for x in range(WIDTH)]
        for y in range(HEIGHT)
    ]
    doc = CrosshairDocument(pixels=pixels, style=raw[6], color_index=raw[7])
    doc.validate()
    return doc


def encode_file(doc: CrosshairDocument) -> bytes:
    doc.validate()
    out = bytearray(FILE_SIZE)
    out[:6] = MAGIC
    out[6] = doc.style
    out[7] = doc.color_index
    pos = HEADER_SIZE
    for row in doc.pixels:
        for pixel in row:
            out[pos] = 1 if pixel else 0
            pos += 1
    return bytes(out)


def load_file(path: str | Path) -> CrosshairDocument:
    return decode_file(Path(path).read_bytes())


def save_file(path: str | Path, doc: CrosshairDocument) -> None:
    Path(path).write_bytes(encode_file(doc))


def empty_document(style: int = 1, color_index: int = 12) -> CrosshairDocument:
    return CrosshairDocument(
        pixels=[[False for _ in range(WIDTH)] for _ in range(HEIGHT)],
        style=style,
        color_index=color_index,
    )


def active_bounds(doc: CrosshairDocument):
    coords = [
        (x, y)
        for y, row in enumerate(doc.pixels)
        for x, val in enumerate(row)
        if val
    ]
    if not coords:
        return None
    xs, ys = zip(*coords)
    return min(xs), min(ys), max(xs), max(ys)
