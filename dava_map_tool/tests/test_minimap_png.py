import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image
from shapely.geometry import box

from minimap_vector import render_mode_minimap


class PNGMinimapTests(unittest.TestCase):
    def test_png_dimensions_and_geometry_render(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = np.full((10,20,3), (70,60,50), dtype=np.uint8)
            points = [{"kind":"spawn", "name":"Spawn11", "position":[1,1,0]}]
            result = render_mode_minimap(str(Path(tmp)/"scene"), base, (0,0,20,10),
                                         [box(5,2,10,7)], points, pixels_per_meter=2)
            image = np.asarray(Image.open(result["png"]).convert("RGB"))
            self.assertEqual(image.shape, (20,40,3))
            # Object center falls inside its muted brown overlay rather than the source flat background.
            self.assertFalse(np.array_equal(image[10,15], base[5,7]))
            # Spawn marker is neutral gray (R/G/B nearly equal).
            sample = image[18,2]
            self.assertLess(abs(int(sample[0])-int(sample[1])), 40)
            self.assertLess(abs(int(sample[1])-int(sample[2])), 40)

    def test_same_bounds_are_recorded_for_png_and_html(self):
        with tempfile.TemporaryDirectory() as tmp:
            info = render_mode_minimap(str(Path(tmp)/"same"), np.zeros((10,10,3),dtype=np.uint8),
                                       (-2,4,8,14), [], [], pixels_per_meter=3)
            self.assertEqual((info["width_px"], info["height_px"]), (30,30))
            self.assertEqual(info["world_bounds"], [-2.0,4.0,8.0,14.0])


if __name__ == "__main__":
    unittest.main()
