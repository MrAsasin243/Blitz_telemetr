import tempfile
import unittest
from pathlib import Path

from glb_minimap import extract_obstacles
from tests.glb_fixtures import cube_positions, mesh, write_glb


class ProjectionTests(unittest.TestCase):
    def test_positive_game_y_is_at_image_top(self):
        # In GLB, map_y = -glb_z. A cube at glb z=-20 projects to game Y=10..20.
        with tempfile.TemporaryDirectory() as tmp:
            path = write_glb(Path(tmp) / "north.glb",
                             [{"name": "north", "mesh": 0, "translation": [0, 0, -20],
                               "extras": {"kind": "rock"}}],
                             [mesh()], cube_positions(10), [0, 1, 2, 0, 2, 3])
            ob = extract_obstacles(path, min_area=0).obstacles[0]
            self.assertEqual(ob.geometry.bounds, (0.0, 10.0, 10.0, 20.0))

    def test_clip_limits_geometry_to_playzone(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_glb(Path(tmp) / "clip.glb",
                             [{"name": "overlap", "mesh": 0}], [mesh()],
                             cube_positions(10), [0, 1, 2, 0, 2, 3])
            ob = extract_obstacles(path, bounds=(5, -10, 10, -5), min_area=0).obstacles[0]
            self.assertEqual(ob.geometry.bounds, (5.0, -10.0, 10.0, -5.0))


if __name__ == "__main__":
    unittest.main()
