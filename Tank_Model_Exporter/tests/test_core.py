from __future__ import annotations
import tempfile
import unittest
from pathlib import Path

from tank_exporter.gltf_tools import write_glb, validate_glb, make_blender_compatible, read_glb
from tank_exporter.texture_io import decode_dvpl
from tank_exporter.discovery import discover_all_tanks, normalize_tanks_root


class CoreTests(unittest.TestCase):
    def test_dvpl_passthrough(self):
        payload = b'plain uncompressed test payload'
        self.assertEqual(decode_dvpl(payload), payload)

    def test_glb_roundtrip(self):
        doc = {
            'asset': {'version': '2.0'}, 'scene': 0, 'scenes': [{'nodes': [0]}],
            'nodes': [{'name': 'root'}], 'buffers': [{'byteLength': 0}],
            'bufferViews': [], 'accessors': [], 'meshes': [], 'materials': []
        }
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'sample.glb'
            write_glb(path, doc, b'')
            self.assertEqual(read_glb(path)[0]['asset']['version'], '2.0')
            self.assertEqual(validate_glb(path)['nodes'], 1)

    def test_blender_compatibility_removes_pointer_channels(self):
        doc = {
            'asset': {'version': '2.0'}, 'scene': 0, 'scenes': [{'nodes': [0]}],
            'nodes': [{'name': 'root'}], 'buffers': [{'byteLength': 0}],
            'bufferViews': [], 'accessors': [], 'meshes': [], 'materials': [],
            'extensionsUsed': ['KHR_animation_pointer', 'KHR_texture_transform'],
            'animations': [{'samplers': [{'input': 0, 'output': 0}, {'input': 0, 'output': 0}],
                           'channels': [
                               {'sampler': 0, 'target': {'path': 'pointer', 'extensions': {'KHR_animation_pointer': {'pointer': '/materials/0/roughnessFactor'}}}},
                               {'sampler': 1, 'target': {'node': 0, 'path': 'rotation'}}]}]
        }
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / 'source.glb'
            destination = Path(temp) / 'blender.glb'
            write_glb(source, doc, b'')
            make_blender_compatible(source, destination)
            result, _ = read_glb(destination)
            self.assertNotIn('KHR_animation_pointer', result.get('extensionsUsed', []))
            self.assertEqual(len(result['animations'][0]['channels']), 1)
            self.assertEqual(result['animations'][0]['channels'][0]['target']['path'], 'rotation')
            validate_glb(destination)

    def test_batch_discovery_from_data_tree(self):
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp) / 'Data'
            tanks = data / '3d' / 'Tanks'
            (tanks / 'Parameters' / 'ussr').mkdir(parents=True)
            (data / '3d' / 'Tanks' / 'USSR').mkdir(parents=True)
            (data / '3d' / 'CollisionMeshes').mkdir(parents=True)
            (data / 'XML' / 'item_defs' / 'vehicles' / 'ussr').mkdir(parents=True)

            (tanks / 'Parameters' / 'ussr' / 'Object_140.yaml').write_text(
                'resourcesPath:\n  blitzModelPath: "Tanks/USSR/Object_140.sc2"\n'
                '  collisionMesh: "CollisionMeshes/ussr-Object_140.sc2"\n',
                encoding='utf-8')
            for path in (
                data / '3d' / 'Tanks' / 'USSR' / 'Object_140.sc2',
                data / '3d' / 'Tanks' / 'USSR' / 'Object_140.scg',
                data / '3d' / 'CollisionMeshes' / 'ussr-Object_140.sc2',
                data / '3d' / 'CollisionMeshes' / 'ussr-Object_140.scg',
                data / 'XML' / 'item_defs' / 'vehicles' / 'ussr' / 'Object_140.xml',
            ):
                path.write_bytes(b'test')

            tanks_root, model_root, data_root = normalize_tanks_root(data)
            self.assertEqual(tanks_root, data / '3d' / 'Tanks')
            self.assertEqual(model_root, data / '3d')
            self.assertEqual(data_root, data)
            jobs = discover_all_tanks(tanks_root)
            self.assertEqual(len(jobs), 1)
            self.assertEqual(jobs[0].name, 'Object_140')
            self.assertEqual(jobs[0].nation, 'ussr')
            self.assertTrue(jobs[0].collision_file.name.startswith('ussr-Object_140'))
            self.assertEqual(jobs[0].xml_file.name, 'Object_140.xml')


if __name__ == '__main__':
    unittest.main()
