"""GLB validation and Blender-compatibility conversion helpers."""
from __future__ import annotations

import json
import struct
from pathlib import Path

MAGIC = 0x46546C67
JSON_CHUNK = 0x4E4F534A
BIN_CHUNK = 0x004E4942


def read_glb(path: Path):
    data = Path(path).read_bytes()
    if len(data) < 20:
        raise ValueError(f"GLB is too short: {path}")
    magic, version, total = struct.unpack_from('<III', data, 0)
    if magic != MAGIC or version != 2 or total != len(data):
        raise ValueError(f"Invalid GLB header: {path}")
    offset = 12
    chunks = []
    while offset < len(data):
        if offset + 8 > len(data):
            raise ValueError('Truncated GLB chunk header')
        length, kind = struct.unpack_from('<II', data, offset)
        offset += 8
        if offset + length > len(data):
            raise ValueError('GLB chunk extends beyond file length')
        chunks.append((kind, data[offset:offset + length]))
        offset += length
    json_chunks = [content for kind, content in chunks if kind == JSON_CHUNK]
    if len(json_chunks) != 1:
        raise ValueError('GLB must contain exactly one JSON chunk')
    document = json.loads(json_chunks[0].decode('utf-8').rstrip(' \t\r\n\0'))
    binary = next((content for kind, content in chunks if kind == BIN_CHUNK), b'')
    return document, binary


def write_glb(path: Path, document: dict, binary: bytes):
    path = Path(path)
    payload = json.dumps(document, separators=(',', ':'), ensure_ascii=False,
                         allow_nan=False).encode('utf-8')
    payload += b' ' * ((-len(payload)) % 4)
    binary = bytes(binary)
    binary += b'\0' * ((-len(binary)) % 4)
    total = 12 + 8 + len(payload) + 8 + len(binary)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('wb') as stream:
        stream.write(struct.pack('<III', MAGIC, 2, total))
        stream.write(struct.pack('<II', len(payload), JSON_CHUNK))
        stream.write(payload)
        stream.write(struct.pack('<II', len(binary), BIN_CHUNK))
        stream.write(binary)


def make_blender_compatible(source: Path, destination: Path):
    """Remove only extension-driven material/track animation features old Blender importers reject."""
    document, binary = read_glb(source)
    animations = []
    for animation in document.get('animations', []):
        old_samplers = animation.get('samplers', [])
        channels = []
        used = set()
        for channel in animation.get('channels', []):
            target = channel.get('target', {})
            if target.get('path') == 'pointer' or 'KHR_animation_pointer' in target.get('extensions', {}):
                continue
            sampler_index = channel.get('sampler')
            if not isinstance(sampler_index, int) or sampler_index < 0 or sampler_index >= len(old_samplers):
                continue
            used.add(sampler_index)
            channels.append(channel)
        if not channels:
            continue
        ordered = sorted(used)
        remap = {old: new for new, old in enumerate(ordered)}
        animation['samplers'] = [old_samplers[index] for index in ordered]
        for channel in channels:
            channel['sampler'] = remap[channel['sampler']]
        animation['channels'] = channels
        animations.append(animation)
    if animations:
        document['animations'] = animations
    else:
        document.pop('animations', None)

    for material in document.get('materials', []):
        pbr = material.get('pbrMetallicRoughness', {})
        for info in (pbr.get('baseColorTexture'), pbr.get('metallicRoughnessTexture'),
                     material.get('normalTexture'), material.get('occlusionTexture'),
                     material.get('emissiveTexture')):
            if isinstance(info, dict):
                info.pop('extensions', None)
        # Also remove extensions from non-PBR texture slots if present.
        for key in ('normalTexture', 'occlusionTexture', 'emissiveTexture'):
            info = material.get(key)
            if isinstance(info, dict):
                info.pop('extensions', None)

    used = [name for name in document.get('extensionsUsed', [])
            if name not in ('KHR_animation_pointer', 'KHR_texture_transform')]
    required = [name for name in document.get('extensionsRequired', [])
                if name not in ('KHR_animation_pointer', 'KHR_texture_transform')]
    if used:
        document['extensionsUsed'] = used
    else:
        document.pop('extensionsUsed', None)
    if required:
        document['extensionsRequired'] = required
    else:
        document.pop('extensionsRequired', None)

    for scene in document.get('scenes', []):
        extras = scene.setdefault('extras', {})
        extras['blenderCompatibility'] = {
            'removedExtensions': ['KHR_animation_pointer', 'KHR_texture_transform'],
            'trackBeltScroll': 'Removed for importer compatibility; track UV scrolling is not animated in this copy.'
        }
    write_glb(destination, document, binary)
    return destination


def validate_glb(path: Path) -> dict:
    document, binary = read_glb(path)
    buffers = document.get('buffers', [])
    if len(buffers) != 1:
        raise ValueError('Expected exactly one embedded glTF buffer')
    if int(buffers[0].get('byteLength', -1)) > len(binary):
        raise ValueError('buffer.byteLength exceeds the BIN chunk size')
    for i, view in enumerate(document.get('bufferViews', [])):
        if view.get('buffer', 0) != 0:
            raise ValueError(f'bufferView {i} references a non-embedded buffer')
        start = int(view.get('byteOffset', 0))
        length = int(view.get('byteLength', 0))
        if start < 0 or length < 0 or start + length > len(binary):
            raise ValueError(f'bufferView {i} exceeds the BIN chunk')
    for i, accessor in enumerate(document.get('accessors', [])):
        view = accessor.get('bufferView')
        if view is not None and not (0 <= int(view) < len(document.get('bufferViews', []))):
            raise ValueError(f'accessor {i} references a missing bufferView')
    meshes = document.get('meshes', [])
    materials = document.get('materials', [])
    for i, mesh in enumerate(meshes):
        for primitive in mesh.get('primitives', []):
            if 'indices' in primitive and not (0 <= int(primitive['indices']) < len(document.get('accessors', []))):
                raise ValueError(f'mesh {i} has invalid indices accessor')
            mat = primitive.get('material')
            if mat is not None and not (0 <= int(mat) < len(materials)):
                raise ValueError(f'mesh {i} references missing material')
            for semantic, accessor in primitive.get('attributes', {}).items():
                if not (0 <= int(accessor) < len(document.get('accessors', []))):
                    raise ValueError(f'mesh {i} attribute {semantic} references missing accessor')
    nodes = document.get('nodes', [])
    for i, node in enumerate(nodes):
        if 'mesh' in node and not (0 <= int(node['mesh']) < len(meshes)):
            raise ValueError(f'node {i} references missing mesh')
        for child in node.get('children', []):
            if not (0 <= int(child) < len(nodes)):
                raise ValueError(f'node {i} references missing child')
    for i, animation in enumerate(document.get('animations', [])):
        samplers = animation.get('samplers', [])
        for channel in animation.get('channels', []):
            target = channel.get('target', {})
            if target.get('path') == 'pointer':
                pointer = target.get('extensions', {}).get('KHR_animation_pointer', {}).get('pointer')
                if not isinstance(pointer, str) or not pointer.startswith('/'):
                    raise ValueError(f'animation {i} contains invalid KHR_animation_pointer target')
            else:
                if target.get('path') not in ('translation', 'rotation', 'scale', 'weights'):
                    raise ValueError(f'animation {i} has invalid target path')
                if not (0 <= int(target.get('node', -1)) < len(nodes)):
                    raise ValueError(f'animation {i} references missing target node')
            if not (0 <= int(channel.get('sampler', -1)) < len(samplers)):
                raise ValueError(f'animation {i} channel references missing sampler')
    return {'path': str(path), 'bytes': Path(path).stat().st_size,
            'nodes': len(nodes), 'meshes': len(meshes), 'materials': len(materials),
            'animations': len(document.get('animations', [])), 'accessors': len(document.get('accessors', [])),
            'textures': len(document.get('textures', []))}
