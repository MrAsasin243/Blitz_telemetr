import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

from tank_env import TankArenaEnv


class MapGeometryHelpersTest(unittest.TestCase):
    def setUp(self):
        self.env = TankArenaEnv()
        self.env.map_geometry = {
            "heightmap": {
                "width": 2,
                "height": 2,
                "x_coordinates": [0.0, 2.0],
                "z_coordinates": [0.0, 2.0],
                # X-major: [x0z0, x0z1, x1z0, x1z1]
                "values": [0.0, 2.0, 2.0, 4.0],
            },
            "navigation_grid": {
                "origin_x": 0.0,
                "origin_z": 0.0,
                "cell_size": 1.0,
                "cols": 2,
                "rows": 2,
                "blocked": [0, 1, 1, 0],
                "component_id": [0, -1, -1, 1],
            },
        }

    def test_bilinear_heightmap_interpolation(self):
        self.assertAlmostEqual(self.env.terrain_height_at(1.0, 1.0), 2.0)
        self.assertAlmostEqual(self.env.terrain_height_at(0.0, 2.0), 2.0)

    def test_navigation_occupancy_and_components(self):
        self.assertTrue(self.env.is_navigation_cell_open(0.2, 0.2))
        self.assertFalse(self.env.is_navigation_cell_open(1.2, 0.2))
        self.assertEqual(self.env.navigation_component_at(0.2, 0.2), 0)
        self.assertIsNone(self.env.navigation_component_at(1.2, 0.2))
        self.assertEqual(self.env.navigation_component_at(1.2, 1.2), 1)
        self.assertIsNone(self.env.navigation_component_at(-1.0, 0.0))

    def tearDown(self):
        self.env.close()


if __name__ == "__main__":
    unittest.main()
