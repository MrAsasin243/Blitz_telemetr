"""Minimal, self-contained readers for the DAVA scene/geometry formats used by the exporter."""
from __future__ import annotations

import struct
from pathlib import Path
from dataclasses import dataclass
from typing import Any

import numpy as np

# DAVA Z-up -> glTF Y-up: (x, y, z) -> (x, z, -y)
ZUP_TO_YUP = np.array(
    [[1.0, 0.0, 0.0, 0.0],
     [0.0, 0.0, 1.0, 0.0],
     [0.0, -1.0, 0.0, 0.0],
     [0.0, 0.0, 0.0, 1.0]], dtype=np.float64
)


class FormatError(ValueError):
    """Raised when a DAVA binary resource is malformed or unsupported."""


class Reader:
    def __init__(self, data: bytes, pos: int = 0):
        self.data = data
        self.pos = pos

    def _need(self, count: int):
        if count < 0 or self.pos + count > len(self.data):
            raise FormatError(f"Unexpected end of archive at 0x{self.pos:x}")

    def u8(self) -> int:
        self._need(1)
        value = self.data[self.pos]
        self.pos += 1
        return value

    def u16(self) -> int:
        self._need(2)
        value = struct.unpack_from('<H', self.data, self.pos)[0]
        self.pos += 2
        return value

    def u32(self) -> int:
        self._need(4)
        value = struct.unpack_from('<I', self.data, self.pos)[0]
        self.pos += 4
        return value

    def raw(self, count: int) -> bytes:
        self._need(count)
        value = self.data[self.pos:self.pos + count]
        self.pos += count
        return value


# KeyedArchive v1 VariantType values.
T_NONE, T_BOOL, T_INT32, T_FLOAT, T_STRING, T_WSTRING, T_BYTES, T_UINT32, T_KA, T_INT64, T_UINT64, \
    T_VEC2, T_VEC3, T_VEC4, T_MAT2, T_MAT3, T_MAT4, T_COLOR, T_FASTNAME, T_AABB, T_FILEPATH, T_F64, \
    T_INT8, T_UINT8, T_INT16, T_UINT16 = range(26)

_FIXED = {
    T_BOOL: ('<?', 1), T_INT32: ('<i', 4), T_FLOAT: ('<f', 4), T_UINT32: ('<I', 4),
    T_INT64: ('<q', 8), T_UINT64: ('<Q', 8), T_VEC2: ('<2f', 8), T_VEC3: ('<3f', 12),
    T_VEC4: ('<4f', 16), T_MAT2: ('<4f', 16), T_MAT3: ('<9f', 36), T_MAT4: ('<16f', 64),
    T_COLOR: ('<4f', 16), T_AABB: ('<6f', 24), T_F64: ('<d', 8), T_INT8: ('<b', 1),
    T_UINT8: ('<B', 1), T_INT16: ('<h', 2), T_UINT16: ('<H', 2),
}


def read_variant_v1(reader: Reader):
    kind = reader.u8()
    if kind == T_NONE:
        return None
    if kind in _FIXED:
        fmt, size = _FIXED[kind]
        raw = reader.raw(size)
        values = struct.unpack(fmt, raw)
        return values[0] if len(values) == 1 else values
    if kind in (T_STRING, T_FASTNAME, T_FILEPATH):
        size = reader.u32()
        return reader.raw(size).split(b'\0', 1)[0].decode('utf-8', 'replace')
    if kind == T_WSTRING:
        size = reader.u32()
        return reader.raw(size * 4).decode('utf-32le', 'replace')
    if kind == T_BYTES:
        return reader.raw(reader.u32())
    if kind == T_KA:
        size = reader.u32()
        nested = Reader(reader.raw(size))
        return read_archive_v1(nested)
    raise FormatError(f"Unsupported KeyedArchive v1 VariantType {kind} at 0x{reader.pos - 1:x}")


def read_archive_v1(reader: Reader) -> dict:
    if reader.raw(2) != b'KA':
        raise FormatError(f"No KA signature at 0x{reader.pos - 2:x}")
    version = reader.u16()
    if version != 1:
        raise FormatError(f"Expected KeyedArchive v1, got {version}")
    count = reader.u32()
    result = {}
    for _ in range(count):
        key = read_variant_v1(reader)
        result[key] = read_variant_v1(reader)
    return result


T_ARRAY = 27
T_TRANSFORM = 29


class StringTable:
    def __init__(self, strings: list[str], hashes: tuple[int, ...]):
        self.hash_to_string = dict(zip(hashes, strings))

    def name(self, value: int) -> str:
        return self.hash_to_string.get(value, f"<?{value:08x}>")


class ReaderV2:
    def __init__(self, data: bytes, pos: int = 0, end: int | None = None):
        self.data = data
        self.pos = pos
        self.end = len(data) if end is None else end

    def _need(self, count: int):
        if count < 0 or self.pos + count > self.end:
            raise FormatError(f"Unexpected end of KeyedArchive v2 at 0x{self.pos:x}")

    def u8(self):
        self._need(1); value = self.data[self.pos]; self.pos += 1; return value

    def u32(self):
        self._need(4); value = struct.unpack_from('<I', self.data, self.pos)[0]; self.pos += 4; return value

    def raw(self, count):
        self._need(count); value = self.data[self.pos:self.pos + count]; self.pos += count; return value


def read_variant_v2(reader: ReaderV2, strings: StringTable):
    kind = reader.u8()
    if kind == T_NONE:
        return None
    if kind in _FIXED:
        fmt, size = _FIXED[kind]
        values = struct.unpack(fmt, reader.raw(size))
        return values[0] if len(values) == 1 else values
    if kind in (T_STRING, T_FASTNAME, T_FILEPATH):
        return strings.name(reader.u32())
    if kind == T_BYTES:
        return reader.raw(reader.u32())
    if kind == T_KA:
        size = reader.u32()
        nested = ReaderV2(reader.data, reader.pos, reader.pos + size)
        value = read_archive_v2(nested, strings)
        reader.pos += size
        return value
    if kind == T_TRANSFORM:
        vals = struct.unpack('<10f', reader.raw(40))
        return ('TRANSFORM', vals[0:3], vals[3:6], vals[6:10])
    if kind == T_ARRAY:
        return [read_variant_v2(reader, strings) for _ in range(reader.u32())]
    raise FormatError(f"Unsupported KeyedArchive v2 VariantType {kind} at 0x{reader.pos - 1:x}")


def read_archive_v2(reader: ReaderV2, strings: StringTable):
    if reader.raw(2) != b'KA':
        raise FormatError(f"No KA v2 signature at 0x{reader.pos - 2:x}")
    version = reader.u8()
    flags = reader.u8()
    if version != 2:
        raise FormatError(f"Expected KeyedArchive v2, got {version}")
    if flags == 0xFF:
        return {}
    count = reader.u32()
    result = {}
    for _ in range(count):
        key = strings.name(reader.u32())
        value = read_variant_v2(reader, strings)
        result[key] = value
    return result


def load_scene_archive(data: bytes, offset: int) -> tuple[dict, StringTable, int]:
    if data[offset:offset + 3] != b'KA\x02':
        raise FormatError("KeyedArchive v2 root not found")
    pos = offset + 4
    if pos + 4 > len(data):
        raise FormatError("Truncated KeyedArchive v2 string table")
    count = struct.unpack_from('<I', data, pos)[0]
    pos += 4
    strings = []
    for _ in range(count):
        if pos + 2 > len(data):
            raise FormatError("Truncated KeyedArchive v2 string entry")
        length = struct.unpack_from('<H', data, pos)[0]
        pos += 2
        if pos + length > len(data):
            raise FormatError("Truncated KeyedArchive v2 string")
        strings.append(data[pos:pos + length].decode('utf-8', 'replace'))
        pos += length
    if pos + 4 * count + 4 > len(data):
        raise FormatError("Truncated KeyedArchive v2 hash table")
    hashes = struct.unpack_from(f'<{count}I', data, pos)
    pos += 4 * count
    table = StringTable(strings, hashes)
    reader = ReaderV2(data, pos)
    item_count = reader.u32()
    root = {}
    for _ in range(item_count):
        key = table.name(reader.u32())
        value = read_variant_v2(reader, table)
        root[key] = value
    return root, table, reader.pos


def locate_scene_root(data: bytes) -> int:
    if data[:4] != b'SFV2':
        raise FormatError(f"Not an SFV2 scene (signature={data[:4]!r})")
    # Header + version tags + descriptor, matching the layout recovered by the map exporter.
    try:
        reader = Reader(data, 12)
        read_archive_v1(reader)
        size = reader.u32()
        pos = reader.pos - 4 + size + 4
        if data[pos:pos + 4] == b'KA\x02\x00':
            return pos
    except Exception:
        pass
    pos = data.find(b'KA\x02\x00', 12, min(len(data), 4096))
    if pos < 0:
        raise FormatError("Scene root KeyedArchive v2 not found")
    return pos


def quat_matrix(q) -> np.ndarray:
    x, y, z, w = [float(v) for v in q]
    norm = x*x + y*y + z*z + w*w
    if norm < 1e-20:
        return np.eye(3)
    scale = 2.0 / norm
    return np.array([
        [1 - scale*(y*y + z*z), scale*(x*y - z*w), scale*(x*z + y*w)],
        [scale*(x*y + z*w), 1 - scale*(x*x + z*z), scale*(y*z - x*w)],
        [scale*(x*z - y*w), scale*(y*z + x*w), 1 - scale*(x*x + y*y)],
    ], dtype=np.float64)


def trs(translation, rotation, scale) -> np.ndarray:
    matrix = np.eye(4, dtype=np.float64)
    matrix[:3, :3] = quat_matrix(rotation) @ np.diag(np.asarray(scale, dtype=np.float64))
    matrix[:3, 3] = np.asarray(translation, dtype=np.float64)
    return matrix


@dataclass
class PolygonGroup:
    id: int
    vertex_format: int
    vertex_count: int
    index_count: int
    primitive_type: int
    data: bytes
    indices: np.ndarray
    layout: dict
    stride: int

    @property
    def vcount(self):
        return self.vertex_count

    @property
    def icount(self):
        return self.index_count

    def has(self, name: str) -> bool:
        return name in self.layout

    def get(self, name: str) -> np.ndarray:
        offset, components = self.layout[name]
        if components is None:
            return np.ndarray((self.vertex_count,), '<u4', self.data, offset, (self.stride,))
        return np.ndarray((self.vertex_count, components), '<f4', self.data, offset, (self.stride, 4))


_STREAMS = [
    (1 << 0, 'pos', 3), (1 << 1, 'normal', 3), (1 << 2, 'color', None),
    (1 << 3, 'uv0', 2), (1 << 4, 'uv1', 2), (1 << 5, 'uv2', 2), (1 << 6, 'uv3', 2),
    (1 << 7, 'tangent', 3), (1 << 8, 'binormal', 3), (1 << 9, 'hard_joint', 1),
    (1 << 10, 'pivot4', 4), (1 << 11, 'pivot3_depr', 3), (1 << 12, 'flex', 1),
    (1 << 13, 'angle_sincos', 2), (1 << 14, 'joint_idx', 4), (1 << 15, 'joint_w', 4),
    (1 << 16, 'cube0', 3), (1 << 17, 'cube1', 3), (1 << 18, 'cube2', 3), (1 << 19, 'cube3', 3),
]


def _vertex_layout(vertex_format: int):
    offset = 0
    layout = {}
    for flag, name, components in _STREAMS:
        if vertex_format & flag:
            byte_size = 4 if components is None else 4 * components
            layout[name] = (offset, components)
            offset += byte_size
    return layout, offset


def load_polygon_groups(data: bytes) -> dict[int, PolygonGroup]:
    if data[:4] != b'SCPG':
        raise FormatError(f"Not an SCPG file (signature={data[:4]!r})")
    if len(data) < 16:
        raise FormatError("Truncated SCPG header")
    version, count_a, count_b = struct.unpack_from('<III', data, 4)
    if version != 1 or count_a != count_b:
        raise FormatError(f"Unsupported SCPG header version={version}, counts={count_a}/{count_b}")
    reader = Reader(data, 16)
    groups = {}
    for _ in range(count_a):
        record = read_archive_v1(reader)
        if record.get('##name') != 'PolygonGroup':
            raise FormatError("SCPG entry is not a PolygonGroup")
        raw_id = record.get('#id', b'\0')
        group_id = int.from_bytes(raw_id, 'little') if isinstance(raw_id, bytes) else int(raw_id)
        vertex_format = int(record['vertexFormat'])
        vertex_count = int(record['vertexCount'])
        index_count = int(record['indexCount'])
        layout, stride = _vertex_layout(vertex_format)
        if record.get('packing', 0) != 0:
            raise FormatError(f"PolygonGroup {group_id}: packed vertex buffers are not supported")
        vertices = record['vertices']
        if len(vertices) != vertex_count * stride:
            raise FormatError(f"PolygonGroup {group_id}: vertex buffer size mismatch")
        if record.get('indexFormat', 0) != 0:
            raise FormatError(f"PolygonGroup {group_id}: only 16-bit indices are supported")
        index_raw = record['indices']
        if len(index_raw) != index_count * 2:
            raise FormatError(f"PolygonGroup {group_id}: index buffer size mismatch")
        indices = np.frombuffer(index_raw, '<u2').copy()
        groups[group_id] = PolygonGroup(
            id=group_id, vertex_format=vertex_format, vertex_count=vertex_count,
            index_count=index_count, primitive_type=int(record.get('rhi_primitiveType', 1)),
            data=vertices, indices=indices, layout=layout, stride=stride,
        )
    if reader.pos != len(data):
        raise FormatError(f"SCPG parser stopped at {reader.pos}/{len(data)} bytes")
    return groups


def read_scene_file(path: Path, decode_dvpl):
    raw = decode_dvpl(path.read_bytes())
    root_pos = locate_scene_root(raw)
    root, _strings, end = load_scene_archive(raw, root_pos)
    if end != len(raw):
        # The source contains a descriptor/trailing data in some client builds; keep a warning.
        print(f"WARNING: scene parser stopped at {end}/{len(raw)} bytes: {path}")
    return root


def read_geometry_file(path: Path, decode_dvpl):
    raw = decode_dvpl(path.read_bytes())
    return load_polygon_groups(raw)
