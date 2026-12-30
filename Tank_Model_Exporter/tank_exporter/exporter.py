#!/usr/bin/env python3
"""Export a DAVA Tanks Blitz vehicle scene to articulated GLB and collision/armor GLB.

This module is self-contained and uses only the readers included in this project.
"""
from __future__ import annotations

import argparse
import base64
import collections
import io
import json
import math
import os
import re
import struct
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import yaml
from PIL import Image

from .dava_io import ZUP_TO_YUP, trs, read_scene_file, read_geometry_file
from .texture_io import open_dds, decode_pvr
from .stats import extract_stats
from .armor import GREY, SCALE, colour, read_plates, split_by_plate


# DAVA tank geometry is Z-up. The XML vehicle pivot vectors use the game's Y-up convention.
def xml_vec_to_dava(value):
    x, y, z = [float(v) for v in value]
    return np.array([x, z, y], dtype=np.float64)


def as_id(value):
    if isinstance(value, bytes):
        return int.from_bytes(value, 'little')
    return int(value or 0)


def read_asset(path):
    return Path(path).read_bytes()


def source_name(path):
    """File name for output metadata: no local paths."""
    return Path(path).name if path else None


def read_scene(path):
    return read_scene_file(Path(path))


def read_groups(path):
    return read_geometry_file(Path(path))


def comp_map(node):
    return {c.get('comp.typename'): c for c in (node.get('components') or {}).values()
            if isinstance(c, dict) and c.get('comp.typename')}


def node_transform(node):
    t = comp_map(node).get('TransformComponent') or {}
    if 'tc.localTranslation' not in t:
        return np.eye(4)
    return trs(list(t.get('tc.localTranslation', (0, 0, 0))),
               list(t.get('tc.localRotation', (0, 0, 0, 1))),
               list(t.get('tc.localScale', (1, 1, 1))))


def walk_scene(nodes):
    """Yield (node, world matrix) from a source scene hierarchy."""
    def walk(node, parent):
        world = parent @ node_transform(node)
        yield node, world
        for child in node.get('#hierarchy') or []:
            yield from walk(child, world)
    for node in nodes:
        yield from walk(node, np.eye(4))


def collect_render_records(root, include_lod_negative=False):
    """Collect active LOD0/-1 render batches, keeping additional batches as sibling records."""
    records = {}
    for node, world in walk_scene(root.get('#hierarchy') or []):
        comps = comp_map(node)
        rc = comps.get('RenderComponent')
        if not rc:
            continue
        obj = rc.get('rc.renderObj') or {}
        if not (obj.get('ro.flags', 1) & 1):
            continue
        batches = obj.get('ro.batches') or {}
        candidates = []
        for i in range(int(obj.get('ro.batchCount', 0))):
            batch = batches.get('%04d' % i)
            if not isinstance(batch, dict) or 'rb.datasource' not in batch:
                continue
            lod = int(obj.get('rb%d.lodIndex' % i, 0))
            if lod < 0 and not (include_lod_negative and lod == -1):
                continue
            candidates.append((lod, i, as_id(batch['rb.datasource']), as_id(batch.get('rb.nmatname', 0))))
        if not candidates:
            continue
        target_lod = 0 if any(item[0] == 0 for item in candidates) else min(item[0] for item in candidates)
        selected = [item for item in candidates if item[0] == target_lod]
        name = str(node.get('name') or node.get('##name') or 'Entity')
        for batch_order, (lod, original_index, gid, mid) in enumerate(selected):
            record_name = name if batch_order == 0 else f'{name}_batch_{original_index:02d}'
            records[record_name] = dict(name=record_name, source_name=name, node=node, world=world,
                                        group=gid, material=mid, lod=lod,
                                        render_kind=obj.get('##name', ''), batch_index=original_index)
    return records


class TankMaterials:
    """Resolve NMaterial instances and choose a quality/skin config archive."""
    def __init__(self, data_nodes, skin_index=0):
        self.skin_index = int(skin_index)
        nodes = data_nodes.values() if isinstance(data_nodes, dict) else data_nodes
        self.raw = {as_id(d['#id']): d for d in nodes
                    if isinstance(d, dict) and d.get('##name') == 'NMaterial' and '#id' in d}
        self.cache = {}

    def get(self, material_id):
        mid = as_id(material_id)
        if mid in self.cache:
            return self.cache[mid]
        d = self.raw.get(mid, {})
        cfg_key = f'configArchive_{self.skin_index}'
        cfg = d.get(cfg_key)
        if self.skin_index == 0 and not cfg:
            cfg_count = int(d.get('configCount', 0) or 0)
            configs = [d.get(f'configArchive_{i}') for i in range(cfg_count)]
            cfg = next((item for item in configs if isinstance(item, dict) and item.get('configName', '').lower() == 'default'), None)
            cfg = cfg or next((item for item in configs if isinstance(item, dict)), None)
        if cfg:
            out = {k: cfg.get(k) for k in ('fxName', 'textures', 'flags', 'properties')}
            out['name'] = d.get('materialName') or f'material_{mid}'
        else:
            parent = as_id(d.get('parentMaterialKey', 0))
            out = dict(self.get(parent)) if parent and parent != mid else {
                'fxName': d.get('fxName', ''), 'textures': d.get('textures') or {},
                'flags': d.get('flags') or {}, 'properties': d.get('properties') or {},
                'name': f'material_{mid}'}
            out['name'] = d.get('materialName') or out.get('name')
        out['textures'] = dict(out.get('textures') or {})
        out['flags'] = dict(out.get('flags') or {})
        out['properties'] = dict(out.get('properties') or {})
        self.cache[mid] = out
        return out


def decode_prop(raw):
    if not isinstance(raw, (bytes, bytearray)) or len(raw) < 5:
        return None
    n = (len(raw) - 5) // 4
    if n <= 0:
        return None
    try:
        return list(struct.unpack('<%df' % n, raw[5:5 + 4*n]))
    except struct.error:
        return None


class TankTextureResolver:
    """Resolve .tex references from a tank folder or a local game Data/3d/Tanks directory."""
    _shared_indices = {}

    def __init__(self, asset_dir, game_data=None):
        self.asset_dir = Path(asset_dir)
        self.game_data = Path(game_data) if game_data else None
        roots_for_key = [self.asset_dir]
        if self.game_data is not None:
            try:
                self.asset_dir.resolve().relative_to(self.game_data.resolve())
                roots_for_key = [self.game_data]
            except ValueError:
                roots_for_key = [self.asset_dir, self.game_data]
        key = tuple(str(p.resolve()) for p in roots_for_key)
        self.index = self._shared_indices.get(key)
        self.cache = {}
        self.source_formats = {}
        self.missing = set()

    def _build_index(self):
        roots = [self.asset_dir]
        if self.game_data and self.game_data.exists():
            try:
                self.asset_dir.resolve().relative_to(self.game_data.resolve())
                roots = [self.game_data]
            except ValueError:
                roots.append(self.game_data)
        idx = collections.defaultdict(list)
        for root in roots:
            for path in root.rglob('*'):
                if path.is_file() and (path.name.lower().endswith(('.dds', '.pvr'))):
                    idx[path.name.lower()].append(path)
        self.index = idx
        roots_for_key = [self.asset_dir]
        if self.game_data is not None:
            try:
                self.asset_dir.resolve().relative_to(self.game_data.resolve())
                roots_for_key = [self.game_data]
            except ValueError:
                roots_for_key = [self.asset_dir, self.game_data]
        key = tuple(str(p.resolve()) for p in roots_for_key)
        self._shared_indices[key] = idx

    def load(self, ref, role=None):
        if not ref:
            return None
        cache_key = (str(ref), role)
        if cache_key in self.cache:
            return self.cache[cache_key]
        if self.index is None:
            self._build_index()
        ref_text = str(ref).replace('\\', '/')
        global_ref = ref_text.startswith('~res:/')
        if global_ref:
            ref_text = ref_text[len('~res:/'):]
        if ref_text.lower().startswith('3d/tanks/'):
            ref_text = ref_text[len('3d/tanks/'):]
            expected_root = self.game_data or self.asset_dir
        elif ref_text.lower().startswith('3d/'):
            ref_text = ref_text[len('3d/'):]
            expected_root = self.game_data.parent if self.game_data else self.asset_dir
        elif global_ref:
            expected_root = self.game_data or self.asset_dir
        else:
            expected_root = self.asset_dir
        p = Path(ref_text)
        stem = p.name
        if stem.lower().endswith('.tex'):
            stem = stem[:-4]
        expected_dir = (expected_root / p.parent).resolve()
        candidates = [stem + '.dx11.dds', stem + '.dx11.pvr',
                      stem + '.dds', stem + '.pvr']
        found = None
        for candidate in candidates:
            choices = self.index.get(candidate.lower(), [])
            if choices:
                # Prefer the directory implied by the resource reference; basename-only fallback is last.
                def score(candidate):
                    try:
                        parent = candidate.parent.resolve()
                        exact_dir = parent == expected_dir
                        under_dir = expected_dir in parent.parents
                    except OSError:
                        exact_dir = under_dir = False
                    return (0 if exact_dir else 1 if under_dir else 2, len(str(candidate)))
                choices = sorted(choices, key=score)
                found = choices[0]
                break
        img = None
        if found is not None:
            try:
                raw = found.read_bytes()
                if raw[:4] == b'PVR\x03':
                    self.source_formats[ref] = 'PVR'
                    img = decode_pvr(raw)
                elif raw[:4] == b'DDS ':
                    fourcc = raw[84:88]
                    pf_flags = struct.unpack_from('<I', raw, 80)[0]
                    self.source_formats[ref] = fourcc.decode('ascii', 'replace').rstrip('\0')
                    if role == 'normal' and fourcc == b'BC5U':
                        img = decode_bc5u_normal(raw)
                    elif role == 'normal' and fourcc == b'DXT5' and (pf_flags & 0x80000000):
                        img = decode_dxt5nm_normal(raw)
                    else:
                        img = open_dds(raw)
            except Exception as exc:
                print(f'WARNING: cannot decode texture {found}: {exc}')
        if img is None:
            self.missing.add(str(ref))
        self.cache[cache_key] = img
        return img



def _decode_bc4_channel(data, width, height, offset=0):
    """Decode one unsigned BC4 channel (4x4 blocks, 8 bytes each)."""
    blocks_x = (width + 3) // 4
    blocks_y = (height + 3) // 4
    out = np.zeros((blocks_y * 4, blocks_x * 4), dtype=np.uint8)
    for by in range(blocks_y):
        for bx in range(blocks_x):
            b = data[offset:offset + 8]
            offset += 8
            if len(b) != 8:
                raise ValueError('Truncated BC4 block')
            a0, a1 = b[0], b[1]
            bits = int.from_bytes(b[2:8], 'little')
            palette = [a0, a1]
            if a0 > a1:
                palette.extend([((7-i)*a0 + (i-1)*a1 + 3)//7 for i in range(2, 8)])
            else:
                palette.extend([((5-i)*a0 + (i-1)*a1 + 2)//5 for i in range(2, 6)])
                palette.extend([0, 255])
            vals = np.empty(16, dtype=np.uint8)
            for i in range(16):
                vals[i] = palette[(bits >> (3*i)) & 7]
            out[by*4:by*4+4, bx*4:bx*4+4] = vals.reshape(4, 4)
    return out[:height, :width], offset


def decode_bc5u_normal(dds):
    """Decode BC5U normal map and reconstruct positive Z from its two stored axes."""
    if dds[:4] != b'DDS ' or dds[84:88] != b'BC5U':
        raise ValueError('Expected BC5U DDS')
    height, width = struct.unpack_from('<II', dds, 12)
    payload = dds[128:]
    blocks_x = (width + 3) // 4
    blocks_y = (height + 3) // 4
    plane_bytes = blocks_x * blocks_y * 8
    red, _ = _decode_bc4_channel(payload[:plane_bytes], width, height, 0)
    green, _ = _decode_bc4_channel(payload[plane_bytes:plane_bytes*2], width, height, 0)
    # DAVA's two-channel normal stores X in the first channel and Y in the second.
    # Z is reconstructed by the engine from the unit-length constraint.
    x = red.astype(np.float32) / 127.5 - 1.0
    y = green.astype(np.float32) / 127.5 - 1.0
    z = np.sqrt(np.clip(1.0 - x*x - y*y, 0.0, 1.0))
    rgba = np.stack(((x*0.5+0.5)*255, (y*0.5+0.5)*255,
                     (z*0.5+0.5)*255, np.full_like(z, 255)), axis=-1)
    return Image.fromarray(np.clip(rgba, 0, 255).astype(np.uint8), 'RGBA')

def decode_dxt5nm_normal(dds):
    """Decode the DAVA DXT5-wrapped two-channel normal convention (PF flag bit 31)."""
    if dds[:4] != b'DDS ' or dds[84:88] != b'DXT5':
        raise ValueError('Expected DXT5 DDS for packed DAVA normal')
    flags = struct.unpack_from('<I', dds, 80)[0]
    if not (flags & 0x80000000):
        raise ValueError('DDS does not have the DAVA packed-channel flag')
    source = np.asarray(open_dds(dds).convert('RGBA'), dtype=np.uint8)
    # DAVA stores X in the decoded alpha block and Y in the BC1 green channel.
    x = source[..., 3].astype(np.float32) / 127.5 - 1.0
    y = source[..., 1].astype(np.float32) / 127.5 - 1.0
    z = np.sqrt(np.clip(1.0 - x*x - y*y, 0.0, 1.0))
    rgba = np.stack(((x * 0.5 + 0.5) * 255.0,
                     (y * 0.5 + 0.5) * 255.0,
                     (z * 0.5 + 0.5) * 255.0,
                     np.full_like(z, 255.0)), axis=-1)
    return Image.fromarray(np.clip(rgba, 0, 255).astype(np.uint8), 'RGBA')


def make_track_fallback(size=512):
    """Neutral steel tread tile used only when the shared game tread texture is absent."""
    from PIL import ImageDraw
    image = Image.new('RGB', (size, size), (43, 48, 50))
    draw = ImageDraw.Draw(image)
    pitch = size // 8
    for row in range(8):
        y0 = row * pitch
        draw.rectangle((0, y0, size - 1, y0 + pitch - 2), fill=(57, 63, 65), outline=(22, 26, 28), width=3)
        for col in range(4):
            x0 = col * (size // 4) + (size // 16 if row % 2 else 0)
            x1 = min(size - 1, x0 + size // 5)
            draw.rectangle((x0, y0 + 5, x1, y0 + pitch - 7), fill=(76, 82, 83), outline=(30, 34, 36), width=3)
            draw.line((x0 + 5, y0 + 8, x1 - 5, y0 + 8), fill=(105, 110, 108), width=2)
        draw.line((0, y0 + pitch - 2, size, y0 + pitch - 2), fill=(18, 22, 24), width=4)
    return image


class GltfBuilder:
    """Small GLB writer with hierarchy, materials, texture embedding and glTF animations."""
    def __init__(self, max_texture=2048):
        self.max_texture = int(max_texture)
        self.buf = bytearray()
        self.views, self.accessors = [], []
        self.meshes, self.nodes, self.roots = [], [], []
        self.images, self.textures, self.materials = [], [], []
        self.texture_cache, self.material_cache = {}, {}
        self.animations = []
        self.extensions_used = set()
        self.track_materials = set()

    def add(self, array, target=None, minmax=False):
        a = np.ascontiguousarray(array)
        if a.dtype.kind == 'f':
            a = a.astype('<f4', copy=False); component = 5126
        elif a.dtype.kind == 'u':
            a = a.astype('<u4', copy=False); component = 5125
        elif a.dtype.kind == 'i':
            a = a.astype('<u4', copy=False); component = 5125
        else:
            raise TypeError(f'Unsupported GLTF array dtype {a.dtype}')
        while len(self.buf) % 4:
            self.buf.append(0)
        view = dict(buffer=0, byteOffset=len(self.buf), byteLength=a.nbytes)
        if target is not None:
            view['target'] = target
        self.views.append(view)
        self.buf.extend(a.tobytes())
        dims = 1 if a.ndim == 1 else a.shape[1]
        types = {1: 'SCALAR', 2: 'VEC2', 3: 'VEC3', 4: 'VEC4', 9: 'MAT3', 16: 'MAT4'}
        if dims not in types:
            raise ValueError(f'Unsupported accessor dimension: {a.shape}')
        acc = dict(bufferView=len(self.views) - 1, componentType=component,
                   count=int(a.shape[0]), type=types[dims])
        if minmax and a.size:
            flat = a.reshape(-1, dims) if dims > 1 else a.reshape(-1, 1)
            acc['min'] = flat.min(0).tolist()
            acc['max'] = flat.max(0).tolist()
        self.accessors.append(acc)
        return len(self.accessors) - 1

    def add_texture(self, name, image, preserve_alpha=False, lossless=False):
        key = (name, bool(preserve_alpha), bool(lossless))
        if key in self.texture_cache:
            return self.texture_cache[key]
        img = image.convert('RGBA' if preserve_alpha else 'RGB')
        if max(img.size) > self.max_texture:
            scale = self.max_texture / max(img.size)
            resample = getattr(Image, 'Resampling', Image).LANCZOS
            img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))), resample)
        stream = io.BytesIO()
        if preserve_alpha or lossless:
            img.save(stream, format='PNG', optimize=False, compress_level=3)
            mime = 'image/png'
        else:
            img.save(stream, format='JPEG', quality=94, optimize=True)
            mime = 'image/jpeg'
        while len(self.buf) % 4:
            self.buf.append(0)
        self.views.append(dict(buffer=0, byteOffset=len(self.buf), byteLength=stream.tell()))
        self.buf.extend(stream.getvalue())
        self.images.append(dict(name=name, bufferView=len(self.views) - 1, mimeType=mime))
        self.textures.append(dict(source=len(self.images) - 1, sampler=0))
        idx = len(self.textures) - 1
        self.texture_cache[key] = idx
        return idx

    def add_pbr_material(self, name, config, texture_resolver, is_track=False, track_fallback_ref=None):
        texrefs = config.get('textures') or {}
        base_ref = texrefs.get('baseColorMap') or texrefs.get('albedo')
        normal_ref = texrefs.get('baseNormalMap') or texrefs.get('normalmap')
        rm_ref = texrefs.get('baseRMMap')
        misc_ref = texrefs.get('miscMap')
        mask_ref = texrefs.get('maskMap')
        decal_ref = texrefs.get('decalmask')
        properties = config.get('properties') or {}
        base_factor = decode_prop(properties.get('baseColorFactor'))
        factor_key = tuple(float(x) for x in base_factor[:4]) if base_factor and len(base_factor) >= 4 else (1.0, 1.0, 1.0, 1.0)
        # Many scene nodes have unique material instance IDs but identical parent configs.
        # Deduplicate by the actual shader inputs rather than the instance name.
        key = (base_ref, normal_ref, rm_ref, misc_ref, mask_ref, decal_ref, factor_key,
               config.get('fxName', ''), bool(is_track), track_fallback_ref if is_track else None)
        if key in self.material_cache:
            return self.material_cache[key]

        base_img = texture_resolver.load(base_ref) if base_ref else None
        used_track_fallback = False
        if is_track and base_img is None and track_fallback_ref:
            base_img = texture_resolver.load(track_fallback_ref)
            if base_img is not None:
                base_ref = track_fallback_ref
                used_track_fallback = True
        if is_track and base_img is None:
            base_img = make_track_fallback()
            base_ref = 'generated://neutral_tread_pattern'
            used_track_fallback = True
        norm_img = texture_resolver.load(normal_ref, role='normal') if normal_ref else None
        rm_img = texture_resolver.load(rm_ref) if rm_ref else None
        misc_img = texture_resolver.load(misc_ref) if misc_ref else None
        mask_img = texture_resolver.load(mask_ref) if mask_ref else None
        decal_img = texture_resolver.load(decal_ref) if decal_ref else None

        pbr = dict(baseColorFactor=list(factor_key), metallicFactor=0.0, roughnessFactor=0.85)
        if base_img is not None:
            # BC maps are DXGI *_SRGB and carry alpha coverage; convert to a lossless embedded PNG.
            pbr['baseColorTexture'] = dict(index=self.add_texture(base_ref, base_img, preserve_alpha=True, lossless=True))
        if rm_img is not None:
            # Tanks Blitz DAVA packing: G=metalness, A=roughness.
            # glTF metallic-roughness expects G=roughness and B=metalness.
            src = np.asarray(rm_img.convert('RGBA'), dtype=np.uint8)
            packed = np.empty_like(src)
            packed[..., 0] = 255
            packed[..., 1] = src[..., 3]   # roughness -> glTF G
            packed[..., 2] = src[..., 1]   # metalness -> glTF B
            packed[..., 3] = 255
            mr_img = Image.fromarray(packed, 'RGBA')
            pbr['metallicRoughnessTexture'] = dict(index=self.add_texture(rm_ref + '#gltf_mr', mr_img, preserve_alpha=True, lossless=True))
            pbr['metallicFactor'] = 1.0
            pbr['roughnessFactor'] = 1.0
        mat = dict(name=name, pbrMetallicRoughness=pbr)
        if norm_img is not None:
            mat['normalTexture'] = dict(index=self.add_texture(normal_ref, norm_img, preserve_alpha=True, lossless=True), scale=1.0)
        if misc_img is not None:
            # DAVA MISC alpha stores AO; glTF occlusion reads the red channel.
            ao = np.asarray(misc_img.convert('RGBA'), dtype=np.uint8)[..., 3]
            ao_rgba = np.stack([ao, ao, ao, np.full_like(ao, 255)], axis=-1)
            ao_img = Image.fromarray(ao_rgba, 'RGBA')
            mat['occlusionTexture'] = dict(index=self.add_texture(misc_ref + '#gltf_ao', ao_img, preserve_alpha=True, lossless=True), strength=1.0)
        mat['extras'] = dict(sourceTextureRefs=texrefs, sourceFx=config.get('fxName', ''),
                             rmChannelSemantics={'sourceGreen': 'metallic', 'sourceAlpha': 'roughness',
                                                  'gltfGreen': 'roughness', 'gltfBlue': 'metallic'},
                             miscChannelSemantics={'sourceAlpha': 'ambientOcclusion', 'sourceGreen': 'emissive'},
                             retainedDavaMaps={'maskMap': mask_ref, 'decalMask': decal_ref},
                             trackTextureFallback=used_track_fallback if is_track else False)
        # Keep DAVA dirt/camouflage maps for a future custom game-shader viewer.
        if mask_img is not None:
            mat['extras']['davaMaskTexture'] = self.add_texture(mask_ref, mask_img, preserve_alpha=True, lossless=True)
        if decal_img is not None:
            mat['extras']['davaDecalMaskTexture'] = self.add_texture(decal_ref, decal_img, preserve_alpha=True, lossless=True)
        if is_track:
            self.track_materials.add(len(self.materials))
            if 'baseColorTexture' in pbr:
                pbr['baseColorTexture']['extensions'] = {'KHR_texture_transform': {'offset': [0.0, 0.0], 'scale': [1.0, 1.0]}}
                self.extensions_used.add('KHR_texture_transform')
        idx = len(self.materials)
        self.materials.append(mat)
        self.material_cache[key] = idx
        return idx

    def add_flat_material(self, name, color):
        idx = len(self.materials)
        self.materials.append(dict(name=name, pbrMetallicRoughness=dict(baseColorFactor=list(color),
                             metallicFactor=0.0, roughnessFactor=0.95)))
        return idx

    def add_mesh(self, name, positions, normals, uv, indices, material, extra_attributes=None):
        pos_acc = self.add(np.asarray(positions, dtype='<f4'), 34962, True)
        attrs = {'POSITION': pos_acc}
        if normals is not None and len(normals) == len(positions):
            attrs['NORMAL'] = self.add(np.asarray(normals, dtype='<f4'), 34962)
        if uv is not None and len(uv) == len(positions):
            attrs['TEXCOORD_0'] = self.add(np.asarray(uv, dtype='<f4'), 34962)
        for semantic, values in (extra_attributes or {}).items():
            arr = np.asarray(values, dtype='<f4')
            if len(arr) == len(positions):
                attrs[semantic] = self.add(arr, 34962)
        idx_acc = self.add(np.asarray(indices, dtype='<u4').reshape(-1), 34963)
        self.meshes.append(dict(name=name, primitives=[dict(attributes=attrs, indices=idx_acc, material=material, mode=4)]))
        return len(self.meshes) - 1

    def add_node(self, name, parent=None, mesh=None, translation=None, rotation=None, matrix=None, extras=None):
        node = dict(name=name)
        if mesh is not None:
            node['mesh'] = int(mesh)
        if matrix is not None:
            node['matrix'] = [float(x) for x in np.asarray(matrix, dtype=np.float64).flatten(order='F')]
        if translation is not None:
            node['translation'] = [float(x) for x in translation]
        if rotation is not None:
            node['rotation'] = [float(x) for x in rotation]
        if extras:
            node['extras'] = extras
        idx = len(self.nodes)
        self.nodes.append(node)
        if parent is None:
            self.roots.append(idx)
        else:
            self.nodes[parent].setdefault('children', []).append(idx)
        return idx

    def add_animation(self, name, channels):
        samplers, out_channels = [], []
        for channel in channels:
            times = np.asarray(channel['times'], dtype='<f4')
            values = np.asarray(channel['values'], dtype='<f4')
            input_acc = self.add(times, minmax=True)
            output_acc = self.add(values)
            sampler = len(samplers)
            samplers.append(dict(input=input_acc, output=output_acc, interpolation=channel.get('interpolation', 'LINEAR')))
            if channel.get('pointer'):
                target = {'path': 'pointer', 'extensions': {'KHR_animation_pointer': {'pointer': channel['pointer']}}}
                self.extensions_used.add('KHR_animation_pointer')
            else:
                target = {'node': int(channel['node']), 'path': channel['path']}
            out_channels.append(dict(sampler=sampler, target=target))
        if out_channels:
            self.animations.append(dict(name=name, samplers=samplers, channels=out_channels))

    def save(self, path, extras=None):
        gltf = dict(asset=dict(version='2.0', generator='Tank_Model_Exporter'), scene=0,
                    scenes=[dict(nodes=self.roots, extras=extras or {})], nodes=self.nodes, meshes=self.meshes,
                    accessors=self.accessors, bufferViews=self.views, images=self.images, textures=self.textures,
                    samplers=[dict(wrapS=10497, wrapT=10497)], materials=self.materials,
                    buffers=[dict(byteLength=len(self.buf) + (-len(self.buf) % 4))])
        if self.animations:
            gltf['animations'] = self.animations
        if self.extensions_used:
            gltf['extensionsUsed'] = sorted(self.extensions_used)
        js = json.dumps(gltf, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
        js += b' ' * (-len(js) % 4)
        self.buf.extend(b'\0' * (-len(self.buf) % 4))
        with open(path, 'wb') as f:
            total = 12 + 8 + len(js) + 8 + len(self.buf)
            f.write(struct.pack('<III', 0x46546C67, 2, total))
            f.write(struct.pack('<II', len(js), 0x4E4F534A)); f.write(js)
            f.write(struct.pack('<II', len(self.buf), 0x004E4942)); f.write(self.buf)


def _xml_root(xml_path):
    if not xml_path:
        return None
    path = Path(xml_path)
    if not path.exists():
        return None
    try:
        return ET.fromstring(read_asset(path))
    except Exception as exc:
        print(f"WARNING: cannot parse vehicle XML {path}: {exc}")
        return None


def _model_part_name(value):
    if not value:
        return None
    stem = Path(str(value).replace('\\', '/')).stem
    match = re.search(r'(?i)(hull|turret_\d+|gun_\d+)', stem)
    return match.group(1).lower() if match else None


def _turret_xml_entries(root):
    if root is None:
        return []
    entries = []
    for container in list(root):
        if re.fullmatch(r'turrets\d*', container.tag, re.I):
            for entry in list(container):
                if list(entry):
                    entries.append(entry)
    return entries


def _select_xml_parts(root, scene_turrets=None, scene_guns=None):
    scene_turrets = set(scene_turrets or [])
    scene_guns = set(scene_guns or [])
    for turret in _turret_xml_entries(root):
        model_path = turret.findtext('./models/undamaged') or turret.findtext('./models/normal')
        turret_name = _model_part_name(model_path)
        if turret_name is None:
            turret_name = next((x for x in scene_turrets if x), None)
        if scene_turrets and turret_name not in scene_turrets:
            continue
        gun_node = None
        gun_name = None
        guns = turret.find('guns')
        if guns is not None:
            for gun in list(guns):
                if not list(gun):
                    continue
                gun_model = gun.findtext('./models/undamaged') or gun.findtext('./models/normal')
                candidate = _model_part_name(gun_model)
                if candidate is None and scene_guns:
                    candidate = sorted(scene_guns)[0]
                if scene_guns and candidate not in scene_guns:
                    continue
                gun_node, gun_name = gun, candidate
                break
        if gun_node is not None or not scene_guns:
            return turret, gun_node, turret_name, gun_name
    return None, None, None, None


def extract_pivots(xml_path, turret_name=None, gun_name=None):
    """Read generic turret/gun pivots and limits from the first matching vehicle module."""
    fallback = dict(turret=np.zeros(3, dtype=np.float64), gun_local=np.zeros(3, dtype=np.float64),
                    pitch_limits=[-10.0, 10.0], yaw_limits=[-180.0, 180.0],
                    turret_name=turret_name, gun_name=gun_name)
    root = _xml_root(xml_path)
    if root is None:
        return fallback
    turret, gun, xml_turret_name, xml_gun_name = _select_xml_parts(
        root, [turret_name] if turret_name else None, [gun_name] if gun_name else None)
    turret_pos = root.findtext('./hull/turretPositions/turret')
    if turret_pos:
        fallback['turret'] = xml_vec_to_dava(turret_pos.split())
        # turretPosition is relative to the hull, while SCG vertices are in vehicle space.
        hull_pos = root.findtext('./chassis/*/hullPosition')
        if hull_pos:
            fallback['turret'] = fallback['turret'] + xml_vec_to_dava(hull_pos.split())
    if turret is not None:
        gun_pos = turret.findtext('gunPosition')
        if gun_pos:
            fallback['gun_local'] = xml_vec_to_dava(gun_pos.split())
        if gun is not None:
            pitch = gun.findtext('pitchLimits')
            yaw = gun.findtext('turretYawLimits') or turret.findtext('yawLimits')
        else:
            pitch = None
            yaw = turret.findtext('yawLimits')
        if pitch:
            vals = [float(x) for x in pitch.split()]
            if len(vals) >= 2:
                fallback['pitch_limits'] = vals[:2]
        if yaw:
            vals = [float(x) for x in yaw.split()]
            if len(vals) >= 2:
                fallback['yaw_limits'] = vals[:2]
        fallback['turret_name'] = xml_turret_name or turret_name
        fallback['gun_name'] = xml_gun_name or gun_name
    return fallback


def geometry_pivots(records, groups, turret_name, gun_name):
    """Estimate turret/gun pivots from the vertices: the scene itself stores no rotation axes."""
    def cloud(name):
        rec = records.get(name)
        if rec is None or rec['group'] not in groups:
            return None
        return mesh_arrays(groups[rec['group']], rec['world'])[0].astype(np.float64)

    result = {}
    turret = cloud(turret_name) if turret_name else None
    if turret is not None:
        low, high = turret[:, 2].min(), turret[:, 2].max()
        body = turret[turret[:, 2] < low + 0.5 * (high - low)]     # skip hatches and the roof gun
        # A turret is widest at its ring centre: take y of the points near the maximum |x|.
        wide = np.abs(body[:, 0]) > 0.97 * np.abs(body[:, 0]).max()
        result['turret'] = np.array([0.0, float(np.median(body[wide, 1])), low])
    gun = cloud(gun_name) if gun_name else None
    if gun is not None:
        mask = cloud(gun_name + '_mask')
        y = (mask[:, 1].min() + mask[:, 1].max()) / 2 if mask is not None else gun[:, 1].min()
        result['gun'] = np.array([0.0, y, (gun[:, 2].min() + gun[:, 2].max()) / 2])
    return result


def extract_armor(xml_path, turret_name=None, gun_name=None):
    root = _xml_root(xml_path)
    if root is None:
        return {}
    turret_node, gun_node, _tn, _gn = _select_xml_parts(
        root, [turret_name] if turret_name else None, [gun_name] if gun_name else None)
    def armor(node):
        if node is None:
            return {}
        values = {}
        a = node.find('armor')
        if a is not None:
            for child in a:
                if child.tag.startswith('armor_') or child.tag == 'gun':
                    try:
                        value = child.text.strip().split()[0]
                        values[child.tag] = float(value)
                    except (AttributeError, ValueError, IndexError):
                        pass
        primary = node.findtext('primaryArmor')
        return {'thickness': values, 'primary': primary.split() if primary else []}
    hull = armor(root.find('hull'))
    turret_data = armor(turret_node)
    gun_data = armor(gun_node)
    return {'hull': hull, 'turret': turret_data, 'gun': gun_data}


def extract_hull_swing(xml_path):
    root = _xml_root(xml_path)
    if root is None:
        return {}
    node = root.find('./hull/swinging')
    if node is None:
        return {}
    out = {}
    for key in ('pitchParams', 'rollParams', 'sensitivityToImpulse', 'lodDist'):
        value = node.findtext(key)
        if value:
            try:
                out[key] = [float(x) for x in value.split()] if key.endswith('Params') else float(value)
            except ValueError:
                out[key] = value
    return out


def yaml_data(path):
    if not path or not Path(path).exists():
        return {}
    try:
        return yaml.safe_load(read_asset(path).decode('utf-8-sig')) or {}
    except Exception as exc:
        print(f"WARNING: cannot parse vehicle YAML {path}: {exc}")
        return {}


def decode_track_chain(data):
    points = []
    if not isinstance(data, dict):
        return points
    for key, encoded in data.items():
        try:
            raw = base64.b64decode(encoded)
            if len(raw) % 12:
                continue
            rows = []
            for off in range(0, len(raw), 12):
                a, b, flags = struct.unpack_from('<ffI', raw, off)
                rows.append([float(a), float(b), int(flags)])
            points.append(dict(chain=str(key), records=rows))
        except Exception:
            continue
    return points


def mesh_arrays(group, world, local_origin=None):
    if not group.has('pos'):
        raise ValueError(f'PolygonGroup {group.id} has no position stream')
    p = group.get('pos').astype(np.float64).copy()
    A = world[:3, :3]
    p = p @ A.T + world[:3, 3]
    if local_origin is not None:
        p -= np.asarray(local_origin, dtype=np.float64)
    normals = None
    if group.has('normal'):
        normals = group.get('normal').astype(np.float64).copy()
        try:
            normals = normals @ np.linalg.inv(A)
        except np.linalg.LinAlgError:
            pass
        normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-12)
    # UV0 is the authored atlas layout in the .scg. Do not apply YAML's
    # textureTransform scale to vertex UVs: in this resource it would move
    # packed UV islands outside the 0..1 atlas. Keep the YAML value as metadata.
    uv = group.get('uv0').astype(np.float32).copy() if group.has('uv0') else None
    indices = group.indices.astype(np.uint32).copy()
    if indices.size and int(indices.max()) >= int(group.vcount):
        raise ValueError(f'PolygonGroup {group.id}: index outside vertex array')
    return p.astype('<f4'), None if normals is None else normals.astype('<f4'), uv, indices


def extra_vertex_attributes(group, world):
    # Preserve auxiliary UV sets and authored tangent basis from the source SCG.
    out = {}
    count = int(group.vcount)
    for channel in (1, 2, 3):
        key = f'uv{channel}'
        if group.has(key):
            uv = np.nan_to_num(group.get(key).astype(np.float32), nan=0.0, posinf=0.0, neginf=0.0)
            out[f'TEXCOORD_{channel}'] = uv
    if group.has('normal') and group.has('tangent') and group.has('binormal'):
        A = np.asarray(world[:3, :3], dtype=np.float64)
        n = group.get('normal').astype(np.float64) @ np.linalg.inv(A)
        n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
        t = group.get('tangent').astype(np.float64) @ A.T
        t = t - n * np.sum(n*t, axis=1, keepdims=True)
        t /= np.maximum(np.linalg.norm(t, axis=1, keepdims=True), 1e-12)
        b = group.get('binormal').astype(np.float64) @ A.T
        handedness = np.where(np.sum(np.cross(n, t) * b, axis=1) < 0.0, -1.0, 1.0)
        out['TANGENT'] = np.column_stack((t, handedness)).astype('<f4')
    return out


def add_record_mesh(builder, groups, records, name, parent, materials, textures, origin=None, uv_transforms=None,
                    track=False, track_fallback_ref=None, extras=None):
    rec = records.get(name)
    if rec is None:
        return None, None
    group = groups.get(rec['group'])
    if group is None:
        print(f'WARNING: {name}: PolygonGroup {rec["group"]} not found')
        return None, None
    config = materials.get(rec['material'])
    mat = builder.add_pbr_material(config.get('name', name), config, textures, is_track=track,
                                   track_fallback_ref=track_fallback_ref)
    source_uv_scale = (uv_transforms or {}).get(name)
    pos, nrm, uv, idx = mesh_arrays(group, rec['world'], origin)
    extras_attrs = extra_vertex_attributes(group, rec['world'])
    mesh = builder.add_mesh(name, pos, nrm, uv, idx, mat, extra_attributes=extras_attrs)
    node_extras = dict(sourceGroup=rec['group'], sourceMaterial=rec['material'], sourceLod=rec['lod'],
                       sourceYamlTextureTransform=source_uv_scale,
                       sourceYamlTextureTransformApplied=False, **(extras or {}))
    node = builder.add_node(name, parent=parent, mesh=mesh, extras=node_extras)
    return node, mat


def decode_wheel_records(encoded):
    """Decode the YAML wheel blob as opaque 12-byte records without guessing field semantics."""
    if not isinstance(encoded, str):
        return []
    try:
        raw = base64.b64decode(encoded)
    except Exception:
        return []
    if len(raw) % 12:
        return []
    return [{'value0': float(struct.unpack_from('<f', raw, off)[0]),
             'value1': float(struct.unpack_from('<f', raw, off + 4)[0]),
             'flags': int(struct.unpack_from('<I', raw, off + 8)[0])}
            for off in range(0, len(raw), 12)]


def extract_chassis_config(xml_path):
    root = _xml_root(xml_path)
    if root is None:
        return {}
    chassis_container = root.find('chassis')
    chassis = next(iter(chassis_container), None) if chassis_container is not None else None
    if chassis is None:
        return {}
    wheels = []
    wheel_root = chassis.find('wheels')
    if wheel_root is not None:
        for item in wheel_root:
            record = {'kind': item.tag}
            for child in item:
                if child.tag in ('isLeft', 'name', 'template', 'radius', 'startIndex', 'count'):
                    record[child.tag] = child.text
            if len(record) > 1:
                wheels.append(record)
    return {'moduleName': chassis.tag, 'wheelLayout': wheels,
            'drivingWheels': (chassis.findtext('drivingWheels') or '').split(),
            'rotationSpeed': chassis.findtext('rotationSpeed'),
            'maxClimbAngle': chassis.findtext('maxClimbAngle'),
            'terrainResistance': chassis.findtext('terrainResistance')}


def _find_companion(scene_path: Path, extension: str) -> Path | None:
    candidate = scene_path.with_suffix(extension)
    return candidate if candidate.exists() else None


def _select_scene_file(asset_path) -> Path:
    path = Path(asset_path)
    if path.is_file():
        if path.name.lower().endswith('.sc2'):
            return path
        raise ValueError(f'Expected a .sc2 scene file or a directory, got: {path}')
    if not path.is_dir():
        raise FileNotFoundError(path)
    scenes = sorted(path.glob('*.sc2'))
    if not scenes:
        raise FileNotFoundError(f'No .sc2 scene files in {path}')
    wanted = path.name.lower()
    exact = [scene for scene in scenes if scene.stem.lower() == wanted]
    if len(exact) == 1:
        return exact[0]
    # Common archive folders may contain the visual scene plus collision/skins.
    visual = [scene for scene in scenes if not any(x in scene.name.lower() for x in ('collision', 'ussr-', 'china-', 'state'))]
    if len(visual) == 1:
        return visual[0]
    if len(scenes) == 1:
        return scenes[0]
    names = ', '.join(scene.name for scene in scenes[:12])
    raise ValueError(f'Multiple .sc2 files found in {path}. Pass the exact scene file. Found: {names}')


def _scene_part_names(records):
    names = list(records)
    hull = 'hull' if 'hull' in records else None
    turrets = sorted((n for n in names if re.fullmatch(r'turret_\d+', n, re.I)),
                     key=lambda x: int(re.search(r'(\d+)$', x).group(1)))
    guns = sorted((n for n in names if re.fullmatch(r'gun_\d+', n, re.I)),
                  key=lambda x: int(re.search(r'(\d+)$', x).group(1)))
    wheel_set = {re.sub(r'_batch_\d+$', '', n) for n in names
                 if re.fullmatch(r'chassis_wheel_[LR]_\d+(?:_batch_\d+)?', n, re.I)}
    wheels = sorted(wheel_set, key=lambda n: (n.split('_')[2], int(re.search(r'(\d+)$', n).group(1))))
    tracks = {side: f'chassis_track_{side}' for side in ('L', 'R') if f'chassis_track_{side}' in records}
    # Destroyed tracks overlap the intact ones; chassis_chassis_* is the merged far-LOD copy of the wheels.
    has_wheels = any(name.startswith('chassis_wheel_') for name in records)
    for name in list(records):
        if name.startswith('chassis_track_crash_') or (has_wheels and name.startswith('chassis_chassis_')):
            del records[name]
    return hull, turrets, guns, wheels, tracks


def create_vehicle_glb(asset_dir, out_dir, xml_path=None, yaml_path=None, game_data=None,
                       max_tex=2048, skin_index=0, scene_file=None, collision_file=None):
    """Export one tank. Inputs may be an extracted resource directory or an exact .sc2 scene path."""
    asset_path = Path(asset_dir)
    sc2 = Path(scene_file) if scene_file else _select_scene_file(asset_path)
    if not sc2.is_absolute():
        sc2 = (Path.cwd() / sc2).resolve()
    scg = _find_companion(sc2, '.scg')
    if scg is None:
        raise FileNotFoundError(f'No companion .scg geometry for {sc2}')
    asset_root = sc2.parent
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = sc2.stem

    # Discover matching metadata beside an extracted scene when it was not supplied explicitly.
    if xml_path is None:
        for candidate in (asset_root / f'{stem}.xml',):
            if candidate.exists():
                xml_path = candidate; break
    if yaml_path is None:
        for candidate in (asset_root / f'{stem}.yaml',):
            if candidate.exists():
                yaml_path = candidate; break

    root = read_scene(sc2)
    groups = read_groups(scg)
    records = collect_render_records(root)
    if not records:
        raise ValueError(f'No visible render batches were found in {sc2}')
    hull_name, turret_names, gun_names, wheel_names, tracks = _scene_part_names(records)
    if not hull_name:
        print(f'WARNING: no node named "hull" in {sc2.name}; all parts will be exported as static nodes')
    materials = TankMaterials(root.get('#dataNodes') or [], skin_index=skin_index)
    tex = TankTextureResolver(asset_root, game_data)
    selected_turret = turret_names[0] if turret_names else None
    selected_gun = gun_names[0] if gun_names else None
    pivots = extract_pivots(xml_path, selected_turret, selected_gun)
    estimate = geometry_pivots(records, groups, selected_turret, selected_gun)
    if not np.any(pivots['turret']) and 'turret' in estimate:
        pivots['turret'] = estimate['turret']
        if 'gun' in estimate:
            pivots['gun_local'] = estimate['gun'] - estimate['turret']
        print(f'NOTE: {stem}: pivots estimated from geometry (no XML); pitch/yaw limits are defaults')
    elif 'turret' in estimate:
        gap = float(np.linalg.norm(pivots['turret'][1:] - estimate['turret'][1:]))
        if gap > 0.4:
            print(f'WARNING: {stem}: XML turret pivot {pivots["turret"].round(2)} is {gap:.2f} m away '
                  f'from the geometry estimate {estimate["turret"].round(2)}; check it visually')
    ydata = yaml_data(yaml_path)
    texture_transforms = {}
    for part, spec in (ydata.get('textureTransform') or {}).items():
        if isinstance(spec, dict):
            texture_transforms[part] = spec

    B = GltfBuilder(max_tex)
    root_node = B.add_node(stem, matrix=ZUP_TO_YUP,
                           extras={'coordinateSystem': 'DAVA Z-up converted to glTF Y-up',
                                   'vehicle': stem, 'sourceScene': source_name(sc2),
                                   'sourceGeometry': source_name(scg)})
    consumed = set()
    hull_swing_data = extract_hull_swing(xml_path)
    hull_swing = B.add_node('HullSwingPivot', parent=root_node,
                            extras={'role': 'hull-swing', 'pitchParams': hull_swing_data.get('pitchParams'),
                                    'rollParams': hull_swing_data.get('rollParams'),
                                    'sensitivityToImpulse': hull_swing_data.get('sensitivityToImpulse')})

    # Hull and its authored sub-parts remain in vehicle coordinates.
    if hull_name:
        hull_group = B.add_node('HullRig', parent=hull_swing, extras={'role': 'hull-fixed'})
        for name in sorted(records):
            if name == hull_name or name.startswith(hull_name + '_'):
                add_record_mesh(B, groups, records, name, hull_group, materials, tex,
                                 extras={'component': 'hull' if name == hull_name else 'hull-detail'})
                consumed.add(name)

    # Resolve the selected turret and gun from XML model paths; fall back to the first scene parts.
    if selected_turret:
        turret_pos = pivots['turret']
        turret_node = B.add_node('TurretYawPivot', parent=hull_swing, translation=turret_pos,
                                 extras={'role': 'turret-yaw', 'sourcePart': selected_turret,
                                         'axisDava': [0, 0, 1], 'limitsDeg': pivots['yaw_limits']})
        turret_group = B.add_node('TurretVisual', parent=turret_node, extras={'role': 'turret-meshes'})
        for name in sorted(records):
            if name == selected_turret or name.startswith(selected_turret + '_'):
                if name in consumed:
                    continue
                if selected_gun and (name == selected_gun or name.startswith(selected_gun + '_')):
                    continue
                add_record_mesh(B, groups, records, name, turret_group, materials, tex,
                                 origin=turret_pos,
                                 extras={'component': 'turret' if name == selected_turret else 'turret-detail'})
                consumed.add(name)

        if selected_gun:
            gun_local = pivots['gun_local']
            gun_pos = turret_pos + gun_local
            gun_node = B.add_node('GunPitchPivot', parent=turret_node, translation=gun_local,
                                  extras={'role': 'gun-pitch', 'sourcePart': selected_gun,
                                          'axisDava': [1, 0, 0], 'limitsDeg': pivots['pitch_limits'], 'elevationDeg': [-pivots['pitch_limits'][1], -pivots['pitch_limits'][0]]})
            for name in sorted(records):
                if name == selected_gun or name.startswith(selected_gun + '_'):
                    if name in consumed:
                        continue
                    add_record_mesh(B, groups, records, name, gun_node, materials, tex,
                                     origin=gun_pos,
                                     extras={'component': 'gun' if name == selected_gun else 'gun-detail'})
                    consumed.add(name)
        else:
            gun_node = None
    else:
        turret_node = None
        gun_node = None
        turret_pos = np.zeros(3, dtype=np.float64)
        gun_local = np.zeros(3, dtype=np.float64)
        gun_pos = np.zeros(3, dtype=np.float64)

    chassis_node = None
    wheel_suspension_nodes, wheel_spin_nodes = [], []
    tread_texture_path = (ydata.get('treadParameters') or {}).get('texturePath')
    chassis_related = [name for name in records if name.startswith('chassis_') and name not in consumed]
    if chassis_related:
        chassis_node = B.add_node('ChassisRig', parent=root_node, extras={'role': 'chassis-suspension'})
        # Static chassis side parts.
        for name in sorted(chassis_related):
            if name in tracks.values() or name in wheel_names or re.fullmatch(r'chassis_chassis_[LR]', name):
                continue
            if name.startswith('chassis_chassis_'):
                add_record_mesh(B, groups, records, name, chassis_node, materials, tex,
                                 extras={'component': 'chassis-side'})
                consumed.add(name)
        # Track meshes are individual nodes/materials, so left and right can be driven separately.
        for side, track_name in tracks.items():
            _, track_mat = add_record_mesh(B, groups, records, track_name, chassis_node, materials, tex,
                                           track=True, track_fallback_ref=tread_texture_path,
                                           extras={'component': 'track-belt', 'trackSide': side,
                                                   'motion': 'UV-scroll via KHR_animation_pointer when supported'})
            consumed.add(track_name)
            if track_mat is not None:
                B.track_materials.add(track_mat)
        for wname in wheel_names:
            batch_names = sorted(n for n in records if re.sub(r'_batch_\d+$', '', n) == wname)
            batch_items = []
            world_positions = []
            for batch_name in batch_names:
                rec = records[batch_name]
                group = groups.get(rec['group'])
                if group is None:
                    continue
                p, nrm, uv, inds = mesh_arrays(group, rec['world'])
                attrs = extra_vertex_attributes(group, rec['world'])
                batch_items.append((batch_name, rec, p, nrm, uv, inds, attrs))
                world_positions.append(p)
            if not batch_items:
                continue
            all_pos = np.vstack(world_positions)
            center = (all_pos.min(0).astype(np.float64) + all_pos.max(0).astype(np.float64)) * 0.5
            side_match = re.search(r'chassis_wheel_([LR])_', wname)
            side = side_match.group(1) if side_match else 'unknown'
            sus = B.add_node(wname + '_Suspension', parent=chassis_node, translation=center,
                             extras={'role': 'wheel-suspension', 'side': side, 'wheel': wname})
            spin = B.add_node(wname + '_Spin', parent=sus,
                              extras={'role': 'wheel-rotation', 'axisDava': [1, 0, 0]})
            for batch_name, rec, p, nrm, uv, inds, attrs in batch_items:
                config = materials.get(rec['material'])
                mat = B.add_pbr_material(config.get('name', wname), config, tex)
                mesh = B.add_mesh(batch_name, (p - center).astype('<f4'), nrm, uv, inds, mat,
                                  extra_attributes=attrs)
                B.add_node(batch_name, parent=spin, mesh=mesh,
                           extras={'sourceGroup': rec['group'], 'sourceMaterial': rec['material']})
                consumed.add(batch_name)
            wheel_suspension_nodes.append((sus, center, len(wheel_suspension_nodes)))
            wheel_spin_nodes.append(spin)

    # Preserve every remaining visible render record instead of silently dropping tank-specific details.
    for name in sorted(records):
        if name in consumed:
            continue
        add_record_mesh(B, groups, records, name, root_node, materials, tex,
                        extras={'component': 'unclassified', 'sourceNodeName': name})
        consumed.add(name)

    def quat_axis(axis, degrees):
        axis = np.asarray(axis, dtype=np.float64)
        norm = np.linalg.norm(axis)
        if norm < 1e-12:
            return [0.0, 0.0, 0.0, 1.0]
        axis = axis / norm
        a = math.radians(degrees) * 0.5
        return [float(axis[0] * math.sin(a)), float(axis[1] * math.sin(a)),
                float(axis[2] * math.sin(a)), float(math.cos(a))]

    def quat_mul(a, b):
        ax, ay, az, aw = a; bx, by, bz, bw = b
        return [aw*bx + ax*bw + ay*bz - az*by,
                aw*by - ax*bz + ay*bw + az*bx,
                aw*bz + ax*by - ay*bx + az*bw,
                aw*bw - ax*bx - ay*by - az*bz]

    if hull_swing is not None and hull_swing_data:
        body_pose = quat_mul(quat_axis([0, 0, 1], 1.5), quat_axis([1, 0, 0], 2.0))
        B.add_animation('HullSwingDemo', [dict(node=hull_swing, path='rotation', times=[0, 0.5, 1],
                            values=[[0, 0, 0, 1], body_pose, [0, 0, 0, 1]])])
    if turret_node is not None:
        B.add_animation('TurretTraverse', [dict(node=turret_node, path='rotation', times=[0, 2, 4],
                            values=[[0, 0, 0, 1], quat_axis([0, 0, 1], 180), [0, 0, 0, -1]])])
    if gun_node is not None:
        lo, hi = (-v for v in pivots['pitch_limits'])   # XML: negative pitch = barrel up
        B.add_animation('GunPitch', [dict(node=gun_node, path='rotation', times=[0, 1.5, 3],
                            values=[quat_axis([1, 0, 0], lo), quat_axis([1, 0, 0], hi), quat_axis([1, 0, 0], lo)])])
    if wheel_spin_nodes:
        B.add_animation('WheelsRotation', [dict(node=node_idx, path='rotation', times=[0, 1, 2],
                            values=[quat_axis([1, 0, 0], 0), quat_axis([1, 0, 0], 180),
                                    quat_axis([1, 0, 0], 360)]) for node_idx in wheel_spin_nodes])
    if wheel_suspension_nodes:
        suspension_channels = []
        for i, (node_idx, center, _index) in enumerate(wheel_suspension_nodes):
            dz = 0.045 if i % 2 == 0 else 0.025
            base = center.tolist()
            suspension_channels.append(dict(node=node_idx, path='translation', times=[0, 0.5, 1],
                                            values=[base, [base[0], base[1], base[2] + dz], base]))
        B.add_animation('SuspensionDemo', suspension_channels)
    track_scroll_channels = []
    for material_idx in sorted(B.track_materials):
        mat = B.materials[material_idx]
        tex_info = mat.get('pbrMetallicRoughness', {}).get('baseColorTexture', {})
        if 'extensions' not in tex_info:
            continue
        pointer = f'/materials/{material_idx}/pbrMetallicRoughness/baseColorTexture/extensions/KHR_texture_transform/offset'
        track_scroll_channels.append(dict(pointer=pointer, times=[0, 1, 2], values=[[0, 0], [0, 1], [0, 2]]))
    B.add_animation('TrackBeltScroll', track_scroll_channels)

    skin_names = ('Default', 'Skin_01', 'Skin_02')
    selected_skin = skin_names[skin_index] if skin_index < len(skin_names) else f'configArchive_{skin_index}'
    rig = {
        'vehicle': stem, 'selectedSkin': selected_skin,
        'sourceScene': source_name(sc2), 'sourceGeometry': source_name(scg),
        'metadata': {'xml': source_name(xml_path),
                     'yaml': source_name(yaml_path),
                     'collisionScene': source_name(collision_file)},
        'coordinateSystem': {'source': 'DAVA Z-up', 'glTF': 'Y-up',
                             'conversion': '(x, y, z) -> (x, z, -y)'},
        'parts': {'hull': hull_name, 'turret': selected_turret, 'gun': selected_gun,
                  'wheels': wheel_names, 'tracks': tracks},
        'pivotsDava': {'turret': turret_pos.tolist(), 'gun': gun_pos.tolist(),
                       'gunLocalToTurret': gun_local.tolist()},
        'controls': {'turretYaw': {'node': 'TurretYawPivot', 'sourcePart': selected_turret,
                                   'axisDava': [0, 0, 1], 'limitsDeg': pivots['yaw_limits']} if turret_node is not None else None,
                     'gunPitch': {'node': 'GunPitchPivot', 'sourcePart': selected_gun,
                                  'axisDava': [1, 0, 0], 'limitsDeg': pivots['pitch_limits'], 'elevationDeg': [-pivots['pitch_limits'][1], -pivots['pitch_limits'][0]]} if gun_node is not None else None,
                     'wheels': {'axisDava': [1, 0, 0], 'nodes': wheel_names,
                                'pivotsDava': {B.nodes[idx]['name'].replace('_Suspension', ''): center.tolist()
                                               for idx, center, _ in wheel_suspension_nodes}},
                     'suspension': {'nodes': [n + '_Suspension' for n in wheel_names], 'travelDemoMeters': 0.045}},
        'tracks': {'nodes': tracks, 'pathRecords': {
            'left': decode_track_chain((ydata.get('suspension') or {}).get('leftTrackChains')),
            'right': decode_track_chain((ydata.get('suspension') or {}).get('rightTrackChains'))},
            'parameters': ydata.get('trackBendingInfo', {}), 'laying': ydata.get('trackLayingInfo', {}),
            'texturePath': tread_texture_path},
        'sourceSuspension': {k: v for k, v in (ydata.get('suspension') or {}).items()
                             if k not in ('leftTrackChains', 'rightTrackChains', 'wheels')},
        'sourceTextureTransform': texture_transforms,
        'textureTransformPolicy': 'YAML textureTransform is metadata for game projection/camouflage; source SCG UVs are not rescaled',
        'wheelConfigRecordsOpaque': decode_wheel_records((ydata.get('suspension') or {}).get('wheels')),
        'sourceChassis': extract_chassis_config(xml_path),
        'sourceHullSwing': hull_swing_data,
        'animations': [a['name'] for a in B.animations], 'missingTextures': sorted(tex.missing),
        'warnings': [f'No XML metadata: exact turret/gun pivot positions may be unavailable'] if not xml_path else []
    }
    suffix = ('', '_skin', '_skin2')[skin_index] if skin_index < 3 else f'_config{skin_index}'
    output_stem = stem + suffix
    rig_name = f'{output_stem}_rig.json'
    with open(out_dir / rig_name, 'w', encoding='utf-8') as f:
        json.dump(rig, f, ensure_ascii=False, indent=2, allow_nan=False)
    if xml_path and Path(xml_path).is_file():
        stats = extract_stats(xml_path)          # top turret and gun
        with open(Path(out_dir) / f'{output_stem}_stats.json', 'w', encoding='utf-8') as f:
            json.dump(stats, f, ensure_ascii=False, indent=2)
    extras = {'vehicle': stem, 'skin': selected_skin, 'rigFile': rig_name,
              'texturePipeline': 'BC->sRGB baseColor; SCG UV sets kept unchanged; authored tangent basis preserved; BC5U normal reconstructed; RM channels mapped to glTF semantics; MISC alpha -> AO; MASK/CM retained in material extras',
              'armorMesh': f'{stem}_armor.glb', 'sourceScene': source_name(sc2)}
    model_path = out_dir / f'{output_stem}.glb'
    B.save(model_path, extras)
    print(f'VEHICLE: {model_path} ({model_path.stat().st_size/1024/1024:.2f} MiB)')
    print(f'  nodes={len(B.nodes)} meshes={len(B.meshes)} materials={len(B.materials)} animations={len(B.animations)}')
    if tex.missing:
        print('  missing textures:', ', '.join(sorted(tex.missing)))
    return stem, pivots, rig, {'scene': sc2, 'geometry': scg, 'asset_root': asset_root,
                               'parts': {'hull': hull_name, 'turret': selected_turret, 'gun': selected_gun}}


def create_armor_glb(collision_file, out_dir, stem, pivots, part_names, xml_path=None, visual=None):
    """Per-plate armor GLB. visual={'scene': .., 'geometry': ..} adds grey external modules."""
    if not collision_file:
        print('WARNING: no collision scene supplied; armor GLB skipped')
        return None
    collision_sc2 = Path(collision_file)
    if not collision_sc2.exists():
        print(f'WARNING: collision scene not found: {collision_file}; armor GLB skipped')
        return None
    collision_scg = _find_companion(collision_sc2, '.scg')
    if collision_scg is None:
        print(f'WARNING: collision geometry not found for {collision_sc2}; armor GLB skipped')
        return None
    groups = read_groups(collision_scg)
    records = collect_render_records(read_scene(collision_sc2), include_lod_negative=True)

    xml = _xml_root(xml_path)
    nodes = {'hull': None, 'turret': None, 'gun': None}
    chassis_mm = None
    if xml is not None:
        turret_node, gun_node, _t, _g = _select_xml_parts(xml, None, None)
        nodes = {'hull': xml.find('hull'), 'turret': turret_node, 'gun': gun_node}
        track = xml.findtext('./chassis/*/armor/leftTrack')
        chassis_mm = float(track.split()[0]) if track else None

    B = GltfBuilder(max_texture=512)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    root_node = B.add_node(stem + '_Armor', matrix=ZUP_TO_YUP)
    turret_node = B.add_node('ArmorTurretPivot', parent=root_node, translation=pivots['turret'])
    gun_pivot = B.add_node('ArmorGunPitchPivot', parent=turret_node, translation=pivots['gun_local'])
    parents = {'hull': root_node, 'turret': turret_node, 'gun': gun_pivot}
    materials, table = {}, []

    def material(name, rgba):
        if name not in materials:
            materials[name] = B.add_flat_material(name, rgba)
        return materials[name]

    def add(parent, label, pos, indices, mat, extras):
        used, local = np.unique(np.asarray(indices).ravel(), return_inverse=True)
        mesh = B.add_mesh(label, np.asarray(pos)[used], None, None, local.astype(np.uint32), mat)
        B.add_node(label, parent=parent, mesh=mesh, extras=extras)

    patterns = {'hull': r'hull', 'turret': r'turret_\d+', 'gun': r'gun_\d+'}
    for component, pattern in patterns.items():
        name = part_names.get(component)
        if name not in records:
            name = next((n for n in records if re.fullmatch(pattern, n, re.I)), None)
        if name is None or records[name]['group'] not in groups:
            print(f'WARNING: no collision geometry for {component}')
            continue
        group = groups[records[name]['group']]
        if not group.has('hard_joint'):
            print(f'WARNING: {name}: collision mesh has no plate numbers')
            continue
        # turret and gun collision vertices are already relative to their pivots
        pos, _n, _uv, indices = mesh_arrays(group, records[name]['world'])
        plates = read_plates(nodes[component])
        for number, tris in split_by_plate(group.get('hard_joint'), indices):
            mm, external = plates.get(number, (None, False))
            text = 'unknown' if mm is None else f'{mm:g}mm'
            if external:
                mat = material('external', GREY)
            else:
                mat = material('armor ' + text, colour(mm) if mm is not None else (1.0, 1.0, 1.0, 1.0))
            label = f'{component}_armor_{number}_{text}' + ('_external' if external else '')
            info = {'component': component, 'plate': number, 'thicknessMm': mm, 'external': external}
            add(parents[component], label, pos, tris, mat, info)
            table.append({**info, 'triangles': int(len(tris))})

    # external modules that the collision file does not contain: tracks, wheels and the barrel
    if visual:
        vis_groups = read_groups(visual['geometry'])
        vis = collect_render_records(read_scene(visual['scene']), include_lod_negative=True)
        gun_origin = np.asarray(pivots['turret']) + np.asarray(pivots['gun_local'])
        for name, rec in vis.items():
            group = vis_groups.get(rec['group'])
            track = bool(re.match(r'chassis_(track_[LR]$|wheel_)', name))
            barrel = name == part_names.get('gun')
            if group is None or not (track or barrel):
                continue
            pos, _n, _uv, indices = mesh_arrays(group, rec['world'])
            if barrel:
                pos = pos - gun_origin
            add(gun_pivot if barrel else root_node, f'external_{name}', pos, indices, material('external', GREY),
                {'component': 'gun' if barrel else 'chassis', 'external': True,
                 'thicknessMm': None if barrel else chassis_mm})

    B.save(out_dir / f'{stem}_armor.glb', {'vehicle': stem, 'plates': table})
    with open(out_dir / f'{stem}_armor.json', 'w', encoding='utf-8') as f:
        json.dump({'vehicle': stem, 'plates': table, 'trackArmorMm': chassis_mm,
                   'colourScaleMm': {str(mm): list(rgb) for mm, rgb in SCALE}},
                  f, ensure_ascii=False, indent=2, allow_nan=False)
    path = out_dir / f'{stem}_armor.glb'
    print(f'ARMOR: {path} ({len(table)} plates, {path.stat().st_size/1024/1024:.2f} MiB)')
    return path


def main(argv=None):
    from .cli import main as cli_main
    return cli_main(argv)


if __name__ == '__main__':
    main()
