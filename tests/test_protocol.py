import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from crosshair_format import (
    decode_file, encode_file, FILE_SIZE, WIDTH, HEIGHT, empty_document
)
from gigabyte_upload_protocol import (
    build_sidekick_bit_arrays, build_upload_packets, pack_bitmap_rows,
    build_hid_output_report, build_user_crosshair_mode_packet, upload_document,
    derive_buffer_color_indexes, UploadProtocolError,
)


class FakeHID:
    def __init__(self):
        self.payloads = []
    def send_i2c(self, payload):
        self.payloads.append(bytes(payload))


class SidekickFormatTests(unittest.TestCase):
    def test_round_trip_user_export_when_present(self):
        sample = Path(__file__).resolve().parents[1] / "samples" / "Custom2.bin"
        if not sample.exists():
            self.skipTest("Reference crosshair sample isn't included in this package.")
        raw = sample.read_bytes()
        doc = decode_file(raw)
        self.assertEqual(len(raw), FILE_SIZE)
        self.assertEqual(doc.style, 1)
        self.assertEqual(doc.color_index, 12)
        self.assertEqual(encode_file(doc), raw)

    def test_72_by_72_document(self):
        doc = decode_file(b"@JIMMY" + bytes((1, 12)) + bytes(72 * 72))
        self.assertEqual(len(doc.pixels), HEIGHT)
        self.assertTrue(all(len(row) == WIDTH for row in doc.pixels))

    def test_sidekick_buffer_mapping_uses_12x18_tiles(self):
        doc = empty_document(style=1, color_index=12)
        doc.pixels[26][26] = True
        buffers = build_sidekick_bit_arrays(doc)
        active = [(i, j) for i, row in enumerate(buffers)
                  for j, value in enumerate(row) if value]
        # Sidekick Preview(): (y//18)*6 + (x//12), (y%18)*12 + (x%12)
        self.assertEqual(active, [(8, 98)])

    def test_single_pixel_nibble_order_matches_sidekick(self):
        doc = empty_document(style=1, color_index=12)
        doc.pixels[26][26] = True
        packed = pack_bitmap_rows(doc)[8]
        # (26,26) maps to buffer 8, bit 98; Sidekick writes that third
        # bit into the third byte of the reversed six-nibble group.
        self.assertEqual(packed[12:15], bytes.fromhex("00 00 20"))

    def test_packed_all_zero_and_all_one_buffers(self):
        zeros = empty_document(style=1, color_index=12)
        self.assertTrue(all(b == bytes(27) for b in pack_bitmap_rows(zeros)))
        ones = empty_document(style=1, color_index=12)
        ones.pixels = [[True] * 72 for _ in range(72)]
        self.assertTrue(all(b == b"\xff" * 27 for b in pack_bitmap_rows(ones)))

    def test_24_packet_layout_and_sidekick_header(self):
        doc = empty_document(style=1, color_index=12)
        doc.pixels[26][26] = True
        rows = pack_bitmap_rows(doc)
        packets = build_upload_packets(doc)
        self.assertEqual(len(rows), 24)
        self.assertTrue(all(len(row) == 27 for row in rows))
        self.assertEqual(len(packets), 24)
        self.assertTrue(all(len(packet) == 40 for packet in packets))
        self.assertEqual(packets[0][:9], bytes.fromhex("51 A2 03 E0 36 01 18 00 0C"))
        self.assertEqual(packets[8][9:36], rows[8])
        self.assertEqual(packets[-1][7], 23)


    def test_multi_colour_upload_assigns_one_colour_per_12x18_tile(self):
        doc = empty_document(style=1, color_index=12)
        colors = [[None for _ in range(WIDTH)] for _ in range(HEIGHT)]
        doc.pixels[0][0] = True
        colors[0][0] = 10  # Red in tile 0
        doc.pixels[20][25] = True
        colors[20][25] = 14  # Blue in tile 8
        indexes = derive_buffer_color_indexes(doc, colors, fallback_color_index=12)
        self.assertEqual(len(indexes), 24)
        self.assertEqual(indexes[0], 10)
        self.assertEqual(indexes[8], 14)
        self.assertEqual(indexes[1], 12)
        packets = build_upload_packets(doc, buffer_color_indexes=indexes)
        self.assertEqual(packets[0][8], 10)
        self.assertEqual(packets[8][8], 14)

    def test_multi_colour_inside_one_tile_is_rejected(self):
        doc = empty_document(style=1, color_index=12)
        colors = [[None for _ in range(WIDTH)] for _ in range(HEIGHT)]
        doc.pixels[2][2] = True
        doc.pixels[3][3] = True
        colors[2][2] = 10
        colors[3][3] = 14
        with self.assertRaisesRegex(UploadProtocolError, "one colour per 12 × 18 tile"):
            derive_buffer_color_indexes(doc, colors, fallback_color_index=12)

    def test_mode_packet_is_32_bytes_with_xor_checksum(self):
        packet = build_user_crosshair_mode_packet(3)
        self.assertEqual(len(packet), 32)
        self.assertEqual(packet[:7], bytes.fromhex("51 85 03 E0 37 00 03"))
        self.assertEqual(packet[7], 0x51 ^ 0x85 ^ 0x03 ^ 0xE0 ^ 0x37 ^ 0x00 ^ 0x03)
        self.assertEqual(packet[8:], bytes(24))

    def test_hid_sidekick_framing(self):
        payload = build_user_crosshair_mode_packet(3)
        report = build_hid_output_report(payload, 193)
        self.assertEqual(len(report), 193)
        self.assertEqual(report[1:3], bytes.fromhex("40 C6"))
        self.assertEqual(report[7], 32)
        self.assertEqual(report[9], 0x6E)
        self.assertEqual(report[11], 0x80)
        self.assertEqual(report[65:97], payload)

    def test_full_upload_sequence_off_24_buffers_then_custom_slot_mode(self):
        doc = empty_document(style=1, color_index=12)
        fake = FakeHID()
        sleeps = []
        result = upload_document(fake, doc, sleep=sleeps.append, delay_seconds=0.3)
        self.assertEqual(len(fake.payloads), 26)
        self.assertEqual(fake.payloads[0], build_user_crosshair_mode_packet(0))
        self.assertEqual([len(x) for x in fake.payloads[1:25]], [40] * 24)
        self.assertEqual(fake.payloads[-1], build_user_crosshair_mode_packet(3))
        self.assertEqual(result.selected_mode, 3)
        self.assertEqual(result.rows_sent, 24)
        self.assertEqual(len(sleeps), 27)


if __name__ == "__main__":
    unittest.main()
