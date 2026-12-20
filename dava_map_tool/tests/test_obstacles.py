import tempfile
import unittest
from pathlib import Path

from glb_minimap import extract_obstacles
from tests.glb_fixtures import mesh, write_glb


class ObstacleSilhouetteTests(unittest.TestCase):
    def test_coplanar_triangles_are_unioned_without_internal_edges(self):
        # Two adjacent square halves share one diagonal; union should be one rectangle.
        vertices = [[0,0,0], [5,0,0], [5,0,5], [0,0,5], [10,0,0], [10,0,5]]
        indices = [0,1,2, 0,2,3, 1,4,5, 1,5,2]
        with tempfile.TemporaryDirectory() as tmp:
            path = write_glb(Path(tmp)/"joined.glb", [{"name":"house","mesh":0}], [mesh()], vertices, indices)
            result = extract_obstacles(path, min_area=0)
            self.assertEqual(len(result.obstacles), 1)
            geom = result.obstacles[0].geometry
            self.assertEqual(geom.geom_type, "Polygon")
            self.assertAlmostEqual(geom.area, 50.0)
            self.assertEqual(len(geom.exterior.coords), 5)

    def test_degenerate_triangles_are_ignored(self):
        vertices = [[0,0,0], [1,0,0], [2,0,0], [0,0,1]]
        indices = [0,1,2, 0,1,3]
        with tempfile.TemporaryDirectory() as tmp:
            path = write_glb(Path(tmp)/"degenerate.glb", [{"name":"wall","mesh":0}], [mesh()], vertices, indices)
            result = extract_obstacles(path, min_area=0)
            self.assertEqual(len(result.obstacles), 1)
            self.assertEqual(result.stats["invalid_triangles"], 1)
            self.assertAlmostEqual(result.obstacles[0].area, 0.5)

    def test_triangle_strip_and_fan_are_supported(self):
        cases = ((5, "strip", [[0,0,0], [0,0,1], [1,0,0], [1,0,1]]),
                 (6, "fan", [[0,0,0], [1,0,0], [1,0,1], [0,0,1]]))
        for mode, name, verts in cases:
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                path = write_glb(Path(tmp)/(name+".glb"), [{"name":name,"mesh":0}], [mesh(mode=mode)], verts, [0,1,2,3])
                result = extract_obstacles(path, min_area=0)
                self.assertEqual(len(result.obstacles), 1)
                self.assertAlmostEqual(result.obstacles[0].area, 1.0)


    def test_vertical_only_wall_uses_2d_footprint_fallback(self):
        # Two separated vertical faces describe a 0.4m-thick wall in plan view.
        vertices = [[0,0,0], [0,3,0], [0,3,-4], [0,0,-4],
                    [0.4,0,0], [0.4,3,0], [0.4,3,-4], [0.4,0,-4]]
        indices = [0,1,2, 0,2,3, 4,6,5, 4,7,6]
        with tempfile.TemporaryDirectory() as tmp:
            path = write_glb(Path(tmp)/"vertical_wall.glb", [{"name":"Wall", "mesh":0}],
                             [mesh()], vertices, indices)
            result = extract_obstacles(path, min_area=0)
            self.assertEqual(len(result.obstacles), 1)
            minx, miny, maxx, maxy = result.obstacles[0].geometry.bounds
            self.assertAlmostEqual(maxx-minx, 0.4, places=5)
            self.assertAlmostEqual(maxy-miny, 4.0, places=5)
            self.assertEqual(result.stats["vertical_only_objects"], 1)


    def test_zero_thickness_vertical_mesh_gets_minimum_footprint(self):
        vertices = [[0,0,0], [0,3,0], [0,3,-4], [0,0,-4]]
        indices = [0,1,2, 0,2,3]
        with tempfile.TemporaryDirectory() as tmp:
            path = write_glb(Path(tmp)/"thin_wall.glb", [{"name":"Fence", "mesh":0}],
                             [mesh()], vertices, indices)
            result = extract_obstacles(path, min_area=0)
            self.assertEqual(len(result.obstacles), 1)
            minx, miny, maxx, maxy = result.obstacles[0].geometry.bounds
            self.assertAlmostEqual(maxx-minx, 0.3, places=5)
            self.assertAlmostEqual(maxy-miny, 4.0, places=5)


if __name__ == "__main__":
    unittest.main()
