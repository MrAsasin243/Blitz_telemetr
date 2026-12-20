import os
import struct
import tempfile
import unittest
import zlib

import numpy as np

from minimap import decode_dds, decode_dvpl, _lz4_decompress_block, _crop_world, render_minimap, write_png, read_rgb_png


class MinimapTests(unittest.TestCase):
    def test_lz4_literal_only(self):
        raw = b"hello"
        encoded = bytes([len(raw) << 4]) + raw
        self.assertEqual(_lz4_decompress_block(encoded, len(raw)), raw)

    def test_dvpl_uncompressed(self):
        payload = b"plain data"
        footer = struct.pack("<IIII", len(payload), len(payload), zlib.crc32(payload) & 0xFFFFFFFF, 0) + b"DVPL"
        self.assertEqual(decode_dvpl(payload + footer), payload)

    def test_dxt5_single_block_shape_and_color(self):
        # One DXT5 block: opaque alpha, solid red RGB565 endpoint, all indices = 0.
        alpha = bytes([255, 0, 0, 0, 0, 0, 0, 0])
        red565 = 0xF800
        color = struct.pack("<HHI", red565, 0, 0)
        header = bytearray(128)
        header[:4] = b"DDS "
        struct.pack_into("<I", header, 4, 124)
        struct.pack_into("<II", header, 12, 4, 4)
        header[84:88] = b"DXT5"
        rgb = decode_dds(bytes(header) + alpha + color)
        self.assertEqual(rgb.shape, (4, 4, 3))
        self.assertTrue(np.all(rgb[..., 0] >= 248))
        self.assertTrue(np.all(rgb[..., 1] <= 2))
        self.assertTrue(np.all(rgb[..., 2] <= 2))

    def test_world_crop_north_up(self):
        # 4x4 image: pixel row 0 is north (+Y); crop the upper-right quarter.
        image = np.zeros((4, 4, 3), dtype=np.uint8)
        for y in range(4):
            for x in range(4):
                image[y, x] = (x * 50, y * 50, 0)
        cropped, bounds = _crop_world(image, [0, 0, 4, 4], [2, 2, 4, 4])
        self.assertEqual(cropped.shape[:2], (2, 2))
        self.assertEqual(tuple(cropped[0, 0]), (100, 0, 0))

    def test_png_roundtrip_and_marker_render(self):
        base = np.full((100, 100, 3), 80, dtype=np.uint8)
        points = [
            {"name": "Spawn11", "kind": "spawn", "position": [5, 5, 0]},
            {"name": "Control1", "kind": "control", "position": [5, 5, 0]},
        ]
        image, meta = render_minimap(base, [0, 0, 10, 10], [0, 0, 10, 10], points, pixels_per_meter=10)
        self.assertEqual(image.shape, (100, 100, 3))
        self.assertEqual(meta["size_px"], [100, 100])
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "roundtrip.png")
            write_png(path, image)
            loaded = read_rgb_png(path)
            self.assertTrue(np.array_equal(loaded, image))


if __name__ == "__main__":
    unittest.main()
