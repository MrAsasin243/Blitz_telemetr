import tempfile
import unittest
from pathlib import Path

import numpy as np

from glb_minimap import GLBDocument, GLBError, extract_obstacles, node_local_matrix
from tests.glb_fixtures import cube_positions, mesh, write_glb


class GLBParserTests(unittest.TestCase):
    def test_reads_json_accessors_and_indices(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_glb(Path(tmp) / "cube.glb",
                             [{"name": "cube", "mesh": 0, "extras": {"kind": "Building", "dava_id": 10}}],
                             [mesh()], cube_positions(), [0, 1, 2, 0, 2, 3])
            doc = GLBDocument.load(path)
            self.assertEqual(doc.json["nodes"][0]["extras"]["kind"], "Building")
            self.assertEqual(doc.accessor(0).shape, (8, 3))
            self.assertIs(doc.accessor(0), doc.accessor(0))  # accessor cache avoids repeated copies for mesh instances
            np.testing.assert_array_equal(doc.accessor(1), [0, 1, 2, 0, 2, 3])

    def test_cube_projection_uses_x_and_negative_z(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_glb(Path(tmp) / "cube.glb",
                             [{"name": "cube", "mesh": 0, "translation": [20, 0, -30],
                               "extras": {"kind": "Building", "dava_id": 10}}],
                             [mesh()], cube_positions(), [0, 1, 2, 0, 2, 3])
            extracted = extract_obstacles(path, bounds=(20, 20, 30, 30), min_area=0)
            self.assertEqual(len(extracted.obstacles), 1)
            minx, miny, maxx, maxy = extracted.obstacles[0].geometry.bounds
            self.assertAlmostEqual(minx, 20)
            self.assertAlmostEqual(maxx, 30)
            self.assertAlmostEqual(miny, 20)
            self.assertAlmostEqual(maxy, 30)

    def test_parent_child_translation_and_scale_are_applied_once(self):
        # Parent T(5,0,-7), child T(1,0,0) * S(2,1,3). Projected X=[6,8], Y=[4,7].
        nodes = [
            {"name": "root", "translation": [5, 0, -7], "children": [1]},
            {"name": "building", "mesh": 0, "translation": [1, 0, 0], "scale": [2, 1, 3],
             "extras": {"dava_id": 101, "kind": "House"}},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = write_glb(Path(tmp) / "nested.glb", nodes, [mesh()], cube_positions(1), [0, 1, 2, 0, 2, 3])
            extracted = extract_obstacles(path, min_area=0)
            minx, miny, maxx, maxy = extracted.obstacles[0].geometry.bounds
            self.assertAlmostEqual(minx, 6)
            self.assertAlmostEqual(maxx, 8)
            self.assertAlmostEqual(miny, 4)
            self.assertAlmostEqual(maxy, 7)

    def test_matrix_transform_and_reused_mesh_instances(self):
        # Translation x=12 and GLB z=-4 stored column-major in node matrix.
        matrix = np.eye(4)
        matrix[:3, 3] = [12, 0, -4]
        nodes = [
            {"name": "copy_a", "mesh": 0, "matrix": matrix.flatten(order="F").tolist(), "extras": {"dava_id": 1}},
            {"name": "copy_b", "mesh": 0, "translation": [30, 0, -4], "extras": {"dava_id": 2}},
        ]
        # Two roots need be listed in the active scene.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "instances.glb"
            # build helper uses only root 0; adjust JSON chunk to include second root via direct fixture
            write_glb(path, nodes, [mesh()], cube_positions(2), [0, 1, 2, 0, 2, 3])
            data = path.read_bytes()
            import json, struct
            jlen = struct.unpack_from("<I", data, 12)[0]
            j = json.loads(data[20:20+jlen])
            j["scenes"][0]["nodes"] = [0, 1]
            jb = json.dumps(j, separators=(",", ":")).encode(); jb += b" " * (-len(jb) % 4)
            binpos = 20 + jlen + 8
            binary = data[binpos:]
            total = 12 + 8 + len(jb) + 8 + len(binary)
            path.write_bytes(struct.pack("<III", 0x46546C67, 2, total) +
                             struct.pack("<II", len(jb), 0x4E4F534A) + jb +
                             struct.pack("<II", len(binary), 0x004E4942) + binary)
            extracted = extract_obstacles(path, min_area=0)
            self.assertEqual(len(extracted.obstacles), 2)
            self.assertEqual(sorted(round(o.geometry.bounds[0]) for o in extracted.obstacles), [12, 30])

    def test_landscape_spawn_and_control_are_not_obstacles(self):
        nodes = [
            {"name": "Landscape", "mesh": 0, "extras": {"kind": "Landscape"}},
            {"name": "Spawn11", "mesh": 0, "extras": {"kind": "spawn"}},
            {"name": "Control1", "mesh": 0, "extras": {"kind": "control"}},
            {"name": "MapBorder", "mesh": 0, "extras": {"kind": "MapBorderRenderObject"}},
            {"name": "Building", "mesh": 0, "extras": {"kind": "Building", "dava_id": 2}},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = write_glb(Path(tmp) / "classify.glb", nodes, [mesh()], cube_positions(1), [0, 1, 2, 0, 2, 3])
            result = extract_obstacles(path, min_area=0)
            self.assertEqual([o.name for o in result.obstacles], ["Building"])
            self.assertEqual(result.stats["marker_nodes"], 2)
            self.assertEqual(result.stats["terrain_nodes"], 1)
            self.assertEqual(result.stats["technical_nodes"], 1)


    def test_numeric_supremacy_markers_keep_parent_world_transform(self):
        # Same DAVA_Z_to_Y root rotation and marker transforms found in the Savanna GLB.
        root_rotation = [-np.sin(np.pi / 4), 0.0, 0.0, np.cos(np.pi / 4)]
        nodes = [
            {"name": "DAVA_Z_to_Y", "rotation": root_rotation, "children": [1, 2, 3, 4]},
            {"name": "Control1", "translation": [-89.7372665, 81.7105865, 40.9433517]},
            {"name": "1.sc2", "translation": [-186.0, 176.6000061, 39.9930839], "extras": {"dava_id": 1721}},
            {"name": "2.sc2", "translation": [-76.4, 66.5999985, 40.7648544], "extras": {"dava_id": 1722}},
            {"name": "3.sc2", "translation": [64.1, -104.5999985, 37.1868401], "extras": {"dava_id": 1723}},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = write_glb(Path(tmp) / "capture_markers.glb", nodes, [], [[0, 0, 0]])
            extracted = extract_obstacles(path, min_area=0)
        controls = {m["name"]: m for m in extracted.markers if m["kind"] == "control"}
        self.assertEqual(set(controls), {"Control1", "1.sc2", "2.sc2", "3.sc2"})
        self.assertEqual(controls["Control1"]["mode"], "encounter")
        for name, expected in {
            "1.sc2": (-186.0, 176.6),
            "2.sc2": (-76.4, 66.6),
            "3.sc2": (64.1, -104.6),
        }.items():
            self.assertAlmostEqual(controls[name]["position"][0], expected[0], places=3)
            self.assertAlmostEqual(controls[name]["position"][1], expected[1], places=3)
            self.assertEqual(controls[name]["mode"], "supremacy")

    def test_hidden_states_are_optional(self):
        nodes = [{"name": "DestroyedHouse", "mesh": 0,
                  "extras": {"kind": "House", "hidden_state": True, "dava_id": 9}}]
        with tempfile.TemporaryDirectory() as tmp:
            path = write_glb(Path(tmp) / "hidden.glb", nodes, [mesh()], cube_positions(2), [0, 1, 2, 0, 2, 3])
            self.assertEqual(len(extract_obstacles(path).obstacles), 0)
            self.assertEqual(len(extract_obstacles(path, include_hidden=True).obstacles), 1)

    def test_hidden_state_name_is_excluded_without_extras(self):
        nodes = [{"name": "building_State1", "mesh": 0}]
        with tempfile.TemporaryDirectory() as tmp:
            path = write_glb(Path(tmp) / "state.glb", nodes, [mesh()], cube_positions(2), [0,1,2,0,2,3])
            self.assertEqual(len(extract_obstacles(path).obstacles), 0)
            self.assertEqual(len(extract_obstacles(path, include_hidden=True).obstacles), 1)

    def test_node_matrix_is_column_major(self):
        m = np.eye(4); m[:3, 3] = [3, 4, 5]
        decoded = node_local_matrix({"matrix": m.flatten(order="F").tolist()})
        np.testing.assert_allclose(decoded, m)


    def test_node_rotation_changes_projected_footprint(self):
        # A 4x2 rectangle rotated 90 degrees around GLB Y becomes 2x4 on map.
        q = [0.0, np.sin(np.pi/4), 0.0, np.cos(np.pi/4)]
        vertices = [[-2,0,-1], [2,0,-1], [2,0,1], [-2,0,1]]
        with tempfile.TemporaryDirectory() as tmp:
            path = write_glb(Path(tmp)/"rotated.glb", [{"name":"rotated", "mesh":0,
                "rotation":q, "extras":{"kind":"wall"}}], [mesh()], vertices, [0,1,2,0,2,3])
            geom = extract_obstacles(path, min_area=0).obstacles[0].geometry
            minx, miny, maxx, maxy = geom.bounds
            self.assertAlmostEqual(maxx-minx, 2.0, places=5)
            self.assertAlmostEqual(maxy-miny, 4.0, places=5)


if __name__ == "__main__":
    unittest.main()
