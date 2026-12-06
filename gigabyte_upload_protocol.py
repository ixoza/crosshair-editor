"""GIGABYTE OSD Sidekick Realtek crosshair upload protocol.

Reverse-engineered from the user's installed OSD Sidekick executable.
The Sidekick file codec is 72x72 one-byte pixels; the USB upload path first
rearranges that bitmap into 24 interleaved BitArrays (216 bits each), then
packs six 4-bit values into three bytes in Sidekick's reverse pair order.

This module deliberately mirrors the Sidekick routine rather than using a
conventional row-major/bitstream encoding.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable
import time

from crosshair_format import CrosshairDocument, WIDTH, HEIGHT

ROW_COUNT = 24
BITS_PER_BUFFER = 216
ROW_BITMAP_BYTES = 27
UPLOAD_PACKET_LENGTH = 40
MODE_PACKET_LENGTH = 32
HID_PAYLOAD_OFFSET = 65
HID_VENDOR_HEADER = b"\x40\xc6"
HID_I2C_ADDRESS = 0x6E


class UploadProtocolError(ValueError):
    pass


def build_sidekick_bit_arrays(doc: CrosshairDocument) -> list[list[bool]]:
    """Literal translation of GOSD.Crosshair.Preview() bitmap remapping.

    Sidekick's 72x72 btnList is not transmitted as 24 consecutive 216-bit
    slices. The executable walks the flattened 5184 cells, maintaining
    loc2/loc3/loc4/loc5 and writing into bmp_ary[loc2][loc5 + loc4*12].
    """
    doc.validate()
    buffers = [[False] * BITS_PER_BUFFER for _ in range(ROW_COUNT)]
    loc3 = 0
    loc2 = 0
    loc5 = 0
    loc4 = 0

    flat_index = 0
    for row in doc.pixels:
        for pixel in row:
            if flat_index % 12 != 0 or flat_index == 0:
                target_row = loc2
                target_bit = loc5 + loc4 * 12
                loc5 += 1
            else:
                loc5 = 0
                # IL checks (loc2 + 1) % 6 without storing the increment.
                if (loc2 + 1) % 6 == 0:
                    loc4 += 1
                    if loc4 == 18:
                        loc3 += 1
                        loc4 = 0
                    loc2 = loc3 * 6
                else:
                    loc2 += 1
                target_row = loc2
                target_bit = loc5 + loc4 * 12
                loc5 += 1

            if not (0 <= target_row < ROW_COUNT and 0 <= target_bit < BITS_PER_BUFFER):
                raise UploadProtocolError(
                    "Sidekick bitmap remapping exceeded its 24x216 buffer "
                    f"at source pixel {flat_index}."
                )
            buffers[target_row][target_bit] = bool(pixel)
            flat_index += 1

    return buffers


def _sidekick_pack_bit_array(bits: list[bool]) -> bytes:
    """Mirror bmp_ary2bytes_RT: 4-bit groups, then reversed pair order.

    Each group of four BitArray bits becomes a nibble weighted 8,4,2,1.
    For every six nibbles [a,b,c,d,e,f], Sidekick writes bytes:
       (e<<4)|f, (c<<4)|d, (a<<4)|b
    """
    if len(bits) != BITS_PER_BUFFER:
        raise UploadProtocolError(
            f"Expected {BITS_PER_BUFFER} bits, got {len(bits)}."
        )

    nibbles: list[int] = []
    for pos in range(0, BITS_PER_BUFFER, 4):
        nibble = (
            (8 if bits[pos] else 0)
            | (4 if bits[pos + 1] else 0)
            | (2 if bits[pos + 2] else 0)
            | (1 if bits[pos + 3] else 0)
        )
        nibbles.append(nibble)

    packed = bytearray()
    for pos in range(0, len(nibbles), 6):
        group = nibbles[pos:pos + 6]
        packed.extend((
            (group[4] << 4) | group[5],
            (group[2] << 4) | group[3],
            (group[0] << 4) | group[1],
        ))

    if len(packed) != ROW_BITMAP_BYTES:
        raise UploadProtocolError(
            f"Packed Sidekick buffer is {len(packed)} bytes, expected 27."
        )
    return bytes(packed)


def pack_bitmap_rows(doc: CrosshairDocument) -> list[bytes]:
    """Return the 24 packed buffers in the exact order used by Sidekick."""
    return [_sidekick_pack_bit_array(bits) for bits in build_sidekick_bit_arrays(doc)]


def derive_buffer_color_indexes(
    doc: CrosshairDocument,
    pixel_colors: list[list[int | None]],
    *,
    fallback_color_index: int | None = None,
) -> list[int]:
    """Resolve one palette index for each 12x18 Sidekick upload tile.

    The Realtek packet contains one colour byte per 216-bit tile. It cannot
    represent two colours inside the same tile, though different tiles can
    carry different palette indices.
    """
    doc.validate()
    if len(pixel_colors) != HEIGHT or any(len(row) != WIDTH for row in pixel_colors):
        raise UploadProtocolError(f"Pixel colour map must be {WIDTH}x{HEIGHT}.")
    if fallback_color_index is None:
        fallback_color_index = doc.color_index
    if not 0 <= fallback_color_index < 16:
        raise UploadProtocolError("Fallback colour index must be between 0 and 15.")

    result: list[int] = []
    for tile_y in range(HEIGHT // 18):
        for tile_x in range(WIDTH // 12):
            colours = set()
            for y in range(tile_y * 18, (tile_y + 1) * 18):
                for x in range(tile_x * 12, (tile_x + 1) * 12):
                    if doc.pixels[y][x]:
                        colour = pixel_colors[y][x]
                        if colour is None:
                            colour = fallback_color_index
                        if not isinstance(colour, int) or not 0 <= colour < 16:
                            raise UploadProtocolError(
                                f"Invalid colour index in tile {tile_x + 1},{tile_y + 1}."
                            )
                        colours.add(colour)
            if len(colours) > 1:
                names = ", ".join(str(c) for c in sorted(colours))
                col_start, col_end = tile_x * 12 + 1, (tile_x + 1) * 12
                row_start, row_end = tile_y * 18 + 1, (tile_y + 1) * 18
                raise UploadProtocolError(
                    f"Tile {tile_x + 1},{tile_y + 1} (columns {col_start}–{col_end}, "
                    f"rows {row_start}–{row_end}) contains multiple colours "
                    f"(palette indices {names}). The monitor upload format carries "
                    "one colour per 12 × 18 tile. Keep each outlined tile to one colour."
                )
            result.append(next(iter(colours)) if colours else fallback_color_index)
    return result


def build_upload_packets(
    doc: CrosshairDocument,
    *,
    buffer_color_indexes: list[int] | tuple[int, ...] | None = None,
) -> list[bytes]:
    """Create the 24 40-byte Realtek upload packets, with one colour per tile."""
    if doc.style not in (0, 1, 2):
        raise UploadProtocolError(
            "The monitor has three custom slots; choose Custom 1, 2, or 3."
        )
    rows = pack_bitmap_rows(doc)
    if buffer_color_indexes is None:
        buffer_color_indexes = [doc.color_index] * ROW_COUNT
    if len(buffer_color_indexes) != ROW_COUNT or any(
        not isinstance(value, int) or not 0 <= value < 16
        for value in buffer_color_indexes
    ):
        raise UploadProtocolError("Expected 24 valid per-buffer palette indices (0–15).")
    result: list[bytes] = []
    for row_index, packed in enumerate(rows):
        packet = (
            bytes((
                0x51, 0xA2, 0x03, 0xE0, 0x36,
                doc.style,
                ROW_COUNT,
                row_index,
                buffer_color_indexes[row_index],
            ))
            + packed
            + b"\x00\x00\x00\x00"
        )
        if len(packet) != UPLOAD_PACKET_LENGTH:
            raise UploadProtocolError(
                f"Upload packet {row_index} is {len(packet)} bytes, expected 40."
            )
        result.append(packet)
    return result


def xor_checksum(data: bytes | bytearray) -> int:
    result = 0
    for value in data:
        result ^= value
    return result


def build_user_crosshair_mode_packet(mode: int) -> bytes:
    """Build Sidekick's 32-byte E0 37 command.

    The first 8 bytes are meaningful; SetOSDCross allocates a 32-byte buffer
    and sends all 32 bytes through HID_i2cwrite.
    """
    if not 0 <= mode <= 255:
        raise UploadProtocolError("Crosshair mode must fit in one byte.")
    packet = bytearray(MODE_PACKET_LENGTH)
    packet[:7] = bytes((0x51, 0x85, 0x03, 0xE0, 0x37, 0x00, mode))
    packet[7] = xor_checksum(packet[:7])
    return bytes(packet)


def build_hid_output_report(
    payload: bytes,
    output_report_length: int,
    *,
    address: int = HID_I2C_ADDRESS,
    flags: int = 0,
) -> bytes:
    """Recreate RtHIDlib.dll HID_i2cwrite output-report framing."""
    if not payload:
        raise UploadProtocolError("Cannot send an empty I2C payload.")
    if len(payload) > 0x80:
        raise UploadProtocolError("Sidekick HID_i2cwrite rejects payloads over 128 bytes.")
    if output_report_length < HID_PAYLOAD_OFFSET + len(payload):
        raise UploadProtocolError(
            f"HID output report is only {output_report_length} bytes; "
            f"{HID_PAYLOAD_OFFSET + len(payload)} are required."
        )
    if not 0 <= address <= 255 or not 0 <= flags <= 0x7F:
        raise UploadProtocolError("HID address or flags are out of range.")

    report = bytearray(output_report_length)
    report[0] = 0
    report[1:3] = HID_VENDOR_HEADER
    report[7] = len(payload)
    report[9] = address
    report[11] = flags | 0x80
    report[HID_PAYLOAD_OFFSET:HID_PAYLOAD_OFFSET + len(payload)] = payload
    return bytes(report)


@dataclass
class UploadResult:
    rows_sent: int
    mode_command_sent: bool
    elapsed_seconds: float
    selected_mode: int


def upload_document(
    hid_device,
    doc: CrosshairDocument,
    *,
    select_user_mode: bool = True,
    delay_seconds: float = 0.300,
    progress: Callable[[int, str], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    buffer_color_indexes: list[int] | tuple[int, ...] | None = None,
) -> UploadResult:
    """Mirror Sidekick DoCVWork -> Crosshair_ON_OFF -> bmp_ary2bytes_RT."""
    doc.validate()
    if doc.style not in (0, 1, 2):
        raise UploadProtocolError(
            "The monitor has three custom crosshair slots; choose Custom 1, 2, or 3."
        )
    packets = build_upload_packets(doc, buffer_color_indexes=buffer_color_indexes)
    start = time.monotonic()

    # Sidekick disables the currently displayed crosshair before uploading.
    hid_device.send_i2c(build_user_crosshair_mode_packet(0))
    if delay_seconds > 0:
        sleep(delay_seconds)

    # bmp_ary2bytes_RT begins with its own 300 ms pause.
    if delay_seconds > 0:
        sleep(delay_seconds)

    for index, packet in enumerate(packets):
        hid_device.send_i2c(packet)
        if progress:
            progress(index + 1, f"Uploaded Sidekick buffer {index + 1}/{ROW_COUNT}")
        # Sidekick sleeps 300 ms after every buffer, including the last.
        if delay_seconds > 0:
            sleep(delay_seconds)

    # Sidekick activates its custom slots as StyleNum + 2 (0->2, 1->3, 2->4).
    selected_mode = doc.style + 2
    mode_sent = False
    if select_user_mode:
        hid_device.send_i2c(build_user_crosshair_mode_packet(selected_mode))
        mode_sent = True
        if delay_seconds > 0:
            sleep(delay_seconds)
        if progress:
            progress(ROW_COUNT, f"Selected Custom {doc.style + 1} (mode {selected_mode})")

    return UploadResult(
        rows_sent=ROW_COUNT,
        mode_command_sent=mode_sent,
        elapsed_seconds=time.monotonic() - start,
        selected_mode=selected_mode if select_user_mode else -1,
    )
