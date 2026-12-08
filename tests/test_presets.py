import unittest

from crosshair_format import HEIGHT, WIDTH
from main import PRESET_NAMES, build_preset


class CrosshairPresetTests(unittest.TestCase):
    def test_presets_are_distinct_nonempty_centered_and_symmetrical(self):
        bitmaps = []
        for name in PRESET_NAMES:
            with self.subTest(preset=name):
                pixels = build_preset(name)
                self.assertEqual(len(pixels), HEIGHT)
                self.assertTrue(all(len(row) == WIDTH for row in pixels))
                active = [
                    (x, y)
                    for y, row in enumerate(pixels)
                    for x, value in enumerate(row)
                    if value
                ]
                self.assertTrue(active)
                xs, ys = zip(*active)
                self.assertEqual(min(xs) + max(xs), WIDTH - 1)
                self.assertEqual(min(ys) + max(ys), HEIGHT - 1)
                for y in range(HEIGHT):
                    for x in range(WIDTH):
                        self.assertEqual(pixels[y][x], pixels[y][WIDTH - 1 - x])
                        self.assertEqual(pixels[y][x], pixels[HEIGHT - 1 - y][x])
                bitmaps.append(tuple(tuple(row) for row in pixels))
        self.assertEqual(len(set(bitmaps)), len(PRESET_NAMES))

    def test_unknown_preset_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unknown crosshair preset"):
            build_preset("Not a preset")


if __name__ == "__main__":
    unittest.main()
