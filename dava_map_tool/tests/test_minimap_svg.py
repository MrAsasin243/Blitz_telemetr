import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
from shapely.geometry import box

from minimap_vector import render_mode_minimap


class SVGMinimapTests(unittest.TestCase):
    def test_svg_is_vector_only_and_has_obstacle_and_gray_spawn(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = np.full((20, 20, 3), (90, 75, 60), dtype=np.uint8)
            points = [{"kind":"spawn", "name":"Spawn11", "position":[2,2,0]},
                      {"kind":"control", "name":"Control1", "position":[8,8,0]}]
            result = render_mode_minimap(str(Path(tmp)/"map"), base, (0,0,10,10),
                                         [box(3,3,6,6)], points, pixels_per_meter=2)
            tree = ET.parse(result["svg"])
            root = tree.getroot()
            self.assertEqual(root.attrib["viewBox"], "0 0 20 20")
            tags = [e.tag.rsplit("}", 1)[-1] for e in root.iter()]
            self.assertNotIn("image", tags)
            self.assertIn("path", tags)
            xml = Path(result["svg"]).read_text(encoding="utf-8")
            self.assertIn("#aeb4b9", xml)
            self.assertIn('id="heightmap-background"', xml)
            self.assertIn('id="obstacles"', xml)
            self.assertTrue(len(xml) > 500)

    def test_svg_background_has_actual_vector_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = np.zeros((8, 8, 3), dtype=np.uint8)
            base[:, :4] = (32, 24, 16)
            base[:, 4:] = (160, 120, 80)
            result = render_mode_minimap(str(Path(tmp)/"layers"), base, (0,0,8,8), [], [], svg_detail=2)
            root = ET.parse(result["svg"]).getroot()
            bg = next(e for e in root if e.attrib.get("id") == "heightmap-background")
            self.assertGreaterEqual(sum(1 for child in bg if child.tag.endswith("path")), 2)


if __name__ == "__main__":
    unittest.main()
