import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image
from shapely.geometry import box

from minimap_vector import prepare_minimap_scene, render_mode_minimap


class HTMLCanvasMinimapTests(unittest.TestCase):
    def test_html_is_local_canvas_renderer_with_independent_geometry(self):
        with tempfile.TemporaryDirectory() as tmp:
            background = np.full((20, 30, 3), (90, 75, 60), dtype=np.uint8)
            points = [
                {"kind": "spawn", "name": "Spawn11", "position": [2, 2, 0]},
                {"kind": "control", "name": "1.sc2", "mode": "supremacy", "label": "1", "position": [14, 12, 0]},
            ]
            info = render_mode_minimap(str(Path(tmp) / "minimap_supremacy"), background,
                                       (0, 0, 30, 20), [box(4, 4, 10, 9)], points,
                                       pixels_per_meter=2)
            html = Path(info["html"]).read_text(encoding="utf-8")
            self.assertIn('<canvas id="map"', html)
            self.assertIn("Path2D", html)
            self.assertIn("addEventListener('wheel'", html)
            self.assertIn("setPointerCapture", html)
            self.assertIn("requestFullscreen", html)
            self.assertIn('data-layer="geometry"', html)
            self.assertIn('data-layer="relief"', html)
            self.assertIn('data-layer="spawn"', html)
            self.assertIn('data-layer="capture"', html)
            self.assertIn('data-layer="bounds"', html)
            self.assertIn("DATA.obstacles", html)
            self.assertIn("DATA.background", html)
            self.assertNotIn("<svg", html.lower())
            self.assertNotIn("https://", html)
            self.assertEqual(info["capture_points"], 1)
            with Image.open(info["png"]) as image:
                self.assertEqual(image.size, (60, 40))

    def test_both_modes_reuse_one_prepared_scene(self):
        with tempfile.TemporaryDirectory() as tmp:
            background = np.full((12, 16, 3), (70, 60, 50), dtype=np.uint8)
            bounds = (-8, -6, 8, 6)
            obstacles = [box(-2, -2, 2, 2)]
            prepared = prepare_minimap_scene(background, bounds, obstacles, pixels_per_meter=2)
            encounter = render_mode_minimap(str(Path(tmp) / "encounter"), background, bounds,
                                            obstacles, [], pixels_per_meter=2, _prepared=prepared)
            supremacy = render_mode_minimap(str(Path(tmp) / "supremacy"), background, bounds,
                                            obstacles, [{"kind": "control", "name": "1.sc2",
                                                         "mode": "supremacy", "label": "1",
                                                         "position": [0, 0, 0]}],
                                            pixels_per_meter=2, _prepared=prepared)
            self.assertEqual(encounter["world_bounds"], supremacy["world_bounds"])
            self.assertEqual(encounter["obstacle_count"], supremacy["obstacle_count"])
            html_a = Path(encounter["html"]).read_text(encoding="utf-8")
            html_b = Path(supremacy["html"]).read_text(encoding="utf-8")
            background_a = html_a.split('"background":"', 1)[1].split('"', 1)[0]
            background_b = html_b.split('"background":"', 1)[1].split('"', 1)[0]
            self.assertEqual(background_a, background_b)
            self.assertEqual(encounter["capture_points"], 0)
            self.assertEqual(supremacy["capture_points"], 1)

    def test_numeric_capture_name_without_label_keeps_its_number(self):
        from minimap_vector import _points_payload
        points = _points_payload([
            {"kind": "control", "name": "1.sc2", "position": [5, 5, 0]},
            {"kind": "control", "name": "2.sc2", "position": [10, 10, 0]},
            {"kind": "control", "name": "3.sc2", "position": [15, 15, 0]},
        ], (0, 0, 20, 20))
        self.assertEqual([p["label"] for p in points], ["1", "2", "3"])

    def test_world_bounds_and_point_layers_are_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            info = render_mode_minimap(str(Path(tmp) / "scene"), np.zeros((10, 10, 3), dtype=np.uint8),
                                       (-2, 4, 8, 14), [], [], pixels_per_meter=3)
            self.assertEqual((info["width_px"], info["height_px"]), (30, 30))
            self.assertEqual(info["world_bounds"], [-2.0, 4.0, 8.0, 14.0])
            html = Path(info["html"]).read_text(encoding="utf-8")
            self.assertIn('"bounds":[-2.0,4.0,8.0,14.0]', html)


if __name__ == "__main__":
    unittest.main()
