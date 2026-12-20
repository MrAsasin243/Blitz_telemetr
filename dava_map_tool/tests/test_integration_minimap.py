import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

from run import render_mode_minimaps, main
from tests.glb_fixtures import mesh, cube_positions, write_glb


def _crop_world(image, landscape_bbox, crop_bounds):
    bx0, by0, bx1, by1 = landscape_bbox
    x0, y0, x1, y1 = crop_bounds
    h, w = image.shape[:2]
    left = max(0, int((x0-bx0)/(bx1-bx0)*w))
    right = min(w, int(np.ceil((x1-bx0)/(bx1-bx0)*w)))
    top = max(0, int((by1-y1)/(by1-by0)*h))
    bottom = min(h, int(np.ceil((by1-y0)/(by1-by0)*h)))
    return image[top:bottom,left:right].copy(), (x0,y0,x1,y1)


class MinimapIntegrationTests(unittest.TestCase):
    def test_two_nested_maps_are_processed_independently(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "maps"
            maps = [root / "map_one", root / "region" / "map_two"]
            outputs = []
            for index, folder in enumerate(maps):
                (folder / "landscape").mkdir(parents=True)
                (folder / "landscape" / ("terrain_%d.heightmap" % index)).write_bytes(b"stub")
                base = str(folder / ("arena_%d" % index))
                dims = {
                    "landscape": {"min":[0,0,0], "max":[10,10,10]},
                    "playzone": {"min":[0,0], "max":[10,10]},
                    "points": {"list":[
                        {"name":"Spawn11", "kind":"spawn", "mode":None, "position":[1,1,0]},
                        {"name":"Spawn_02_11", "kind":"spawn", "mode":"02", "position":[9,9,0]},
                        {"name":"Control1", "kind":"control", "position":[5,5,0]},
                    ]},
                }
                Path(base + "_dimensions.json").write_text(json.dumps(dims), encoding="utf-8")
                write_glb(base + "_full.glb",
                    [{"name":"warehouse_%d" % index,"mesh":0,"translation":[2+index*4,0,-4],
                      "extras":{"kind":"Building","dava_id":7+index}}],
                    [mesh()], cube_positions(2), [0,1,2,0,2,3])
                outputs.append((folder, base))

            heightmap_mod = types.ModuleType("heightmap")
            heightmap_mod.load_heightmap = lambda path: np.zeros((10,10), dtype=np.uint16)
            convert_mod = types.ModuleType("convert")
            convert_mod.render_minimap = lambda hm, bbox, zone, points, ppm=1.0, contour_step=5.0: np.full(
                (int((bbox[4]-bbox[1])*ppm), int((bbox[3]-bbox[0])*ppm), 3), (88,72,56), dtype=np.uint8)
            minimap_mod = types.ModuleType("minimap")
            minimap_mod._crop_world = _crop_world
            minimap_mod.read_rgb_png = lambda path: np.zeros((10,10,3), dtype=np.uint8)

            with patch.dict(sys.modules, {"heightmap":heightmap_mod, "convert":convert_mod, "minimap":minimap_mod}):
                for folder, base in outputs:
                    result, warnings = render_mode_minimaps(str(folder / "arena.sc2"), base, {}, 1.0)
                    self.assertEqual(len(result), 2)
                    for mode in ("encounter", "supremacy"):
                        self.assertTrue(Path(base + "_minimap_" + mode + ".png").is_file())
                        self.assertTrue(Path(base + "_minimap_" + mode + ".html").is_file())
                    self.assertTrue(Path(base + "_minimap.png").is_file())
                    self.assertEqual(Image.open(base + "_minimap_encounter.png").size, (10,10))
                    metadata = json.loads(Path(base + "_dimensions.json").read_text(encoding="utf-8"))
                    self.assertEqual(metadata["minimaps"]["encounter"]["obstacle_count"], 1)
                    self.assertEqual(metadata["minimaps"]["supremacy"]["spawn_points"], 1)
                    self.assertEqual(metadata["minimaps"]["encounter"]["background_source"], "landscape/terrain_%d.heightmap" % outputs.index((folder, base)))



    def test_missing_dimensions_are_recovered_from_glb_landscape(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "map"
            (folder / "landscape").mkdir(parents=True)
            (folder / "landscape" / "terrain.heightmap").write_bytes(b"stub")
            base = str(folder / "arena")
            # This four-vertex ground mesh spans X=0..10 and game Y=0..10.
            ground = np.array([[0, 0, 0], [10, 0, 0], [10, 0, -10], [0, 0, -10]], dtype=np.float32)
            write_glb(base + "_full.glb",
                [{"name":"Landscape", "mesh":0, "extras":{"kind":"Landscape"}},
                 {"name":"shed", "mesh":0, "translation":[2,0,-3], "extras":{"kind":"Building", "dava_id":4}}],
                [mesh()], ground, [0,1,2,0,2,3])

            heightmap_mod = types.ModuleType("heightmap")
            heightmap_mod.load_heightmap = lambda path: np.zeros((10,10), dtype=np.uint16)
            convert_mod = types.ModuleType("convert")
            convert_mod.render_minimap = lambda hm, bbox, zone, points, ppm=1.0, contour_step=5.0: np.full(
                (int((bbox[4]-bbox[1])*ppm), int((bbox[3]-bbox[0])*ppm), 3), (88,72,56), dtype=np.uint8)
            minimap_mod = types.ModuleType("minimap")
            minimap_mod._crop_world = _crop_world
            minimap_mod.read_rgb_png = lambda path: np.zeros((10,10,3), dtype=np.uint8)
            with patch.dict(sys.modules, {"heightmap":heightmap_mod, "convert":convert_mod, "minimap":minimap_mod}):
                result, warnings = render_mode_minimaps(str(folder / "arena.sc2"), base, {}, 1.0)
            self.assertEqual(len(result), 2)
            self.assertTrue(any("dimensions.json отсутствует" in w for w in warnings))
            self.assertTrue(any("восстановлены из GLB" in w for w in warnings))
            metadata = json.loads(Path(base + "_dimensions.json").read_text(encoding="utf-8"))
            self.assertEqual(metadata["landscape"]["bounds_source"], "GLB Landscape POSITION")
            self.assertEqual(metadata["minimap_bounds_source"], "GLB Landscape POSITION")


    def test_cli_batch_processes_two_nested_map_pairs_independently(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            folders = [root / "map_alpha", root / "region" / "map_beta"]
            for folder in folders:
                folder.mkdir(parents=True)
                (folder / "arena.sc2").write_bytes(b"stub sc2")
                (folder / "arena.scg").write_bytes(b"stub scg")
                (folder / "landscape").mkdir()
                (folder / "landscape" / "terrain.heightmap").write_bytes(b"stub heightmap")

            def find_scenes(path):
                sc2 = sorted(str(p) for p in Path(path).rglob("*.sc2"))
                pairs = [(s, str(Path(s).with_suffix(".scg"))) for s in sc2
                         if Path(s).with_suffix(".scg").is_file()]
                scg = sorted(str(p) for p in Path(path).rglob("*.scg"))
                return pairs, sc2, scg

            def convert_scene(sc2, scg, folder, output_base, **kwargs):
                dims = {"landscape":{"min":[0,0,0], "max":[10,10,10]},
                        "playzone":{"min":[0,0], "max":[10,10]},
                        "points":{"list":[{"name":"Spawn11", "kind":"spawn", "mode":None,
                                              "position":[1,1,0]}]}}
                Path(output_base + "_dimensions.json").write_text(json.dumps(dims), encoding="utf-8")
                vertices = np.array([[0,0,0], [10,0,0], [10,0,-10], [0,0,-10]], dtype=np.float32)
                write_glb(output_base + "_full.glb",
                    [{"name":"Landscape", "mesh":0, "extras":{"kind":"Landscape"}},
                     {"name":"building", "mesh":0, "translation":[3,0,-3],
                      "extras":{"kind":"Building", "dava_id":12}}],
                    [mesh()], vertices, [0,1,2,0,2,3])
                return {"dimensions":dims, "dimensions_path":output_base+"_dimensions.json",
                        "warnings":[], "files":[], "entities":2, "spawn":1, "control":0}

            convert_mod = types.ModuleType("convert")
            convert_mod.find_scenes = find_scenes
            convert_mod.convert_scene = convert_scene
            convert_mod.ConvertError = type("ConvertError", (Exception,), {})
            convert_mod.render_minimap = lambda hm, bbox, zone, points, ppm=1.0, contour_step=5.0: np.full(
                (int((bbox[4]-bbox[1])*ppm), int((bbox[3]-bbox[0])*ppm), 3), (88,72,56), dtype=np.uint8)
            heightmap_mod = types.ModuleType("heightmap")
            heightmap_mod.load_heightmap = lambda path: np.zeros((10,10), dtype=np.uint16)
            minimap_mod = types.ModuleType("minimap")
            minimap_mod._crop_world = _crop_world
            minimap_mod.read_rgb_png = lambda path: np.zeros((10,10,3), dtype=np.uint8)
            with patch.dict(sys.modules, {"convert":convert_mod, "heightmap":heightmap_mod, "minimap":minimap_mod}):
                exit_code = main([str(root)])

            self.assertEqual(exit_code, 0)
            for folder in folders:
                base = folder / "arena"
                for suffix in ("_minimap_encounter.png", "_minimap_encounter.html",
                               "_minimap_supremacy.png", "_minimap_supremacy.html", "_report.txt"):
                    self.assertTrue(Path(str(base)+suffix).is_file(), str(base)+suffix)
            self.assertFalse((folders[0] / "arena_minimap_encounter.html").samefile(
                folders[1] / "arena_minimap_encounter.html"))


if __name__ == "__main__":
    unittest.main()
