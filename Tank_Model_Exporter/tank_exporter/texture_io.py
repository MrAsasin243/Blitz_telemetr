"""Self-contained DDS and PVR texture decoders for Tanks Blitz resources."""
from __future__ import annotations

import io
import struct
import zlib
from PIL import Image
import numpy as np


def open_dds(data: bytes) -> Image.Image:
    """Open standard DDS BC1/BC2/BC3 (and common DX10 aliases) as RGBA."""
    data = bytes(data)
    if len(data) < 128 or data[:4] != b'DDS ':
        raise ValueError('Not a DDS file')
    if data[84:88] == b'DX10':
        if len(data) < 148: raise ValueError('Truncated DDS DX10 header')
        dxgi = struct.unpack_from('<I', data, 128)[0]
        old = {70: b'DXT1', 71: b'DXT1', 72: b'DXT1', 73: b'DXT3', 74: b'DXT3', 75: b'DXT3',
               76: b'DXT5', 77: b'DXT5', 78: b'DXT5'}.get(dxgi)
        if old is None:
            raise ValueError(f'Unsupported DDS DXGI format {dxgi}')
        data = data[:84] + old + data[88:128] + data[148:]
    return Image.open(io.BytesIO(data)).convert('RGBA')


def decode_pvr(data: bytes) -> Image.Image:
    if data[:4] != b'PVR\x03':
        raise ValueError('Not a PVR3 file')
    if len(data) < 52: raise ValueError('Truncated PVR3 header')
    height, width = struct.unpack_from('<II', data, 24)
    metadata_size = struct.unpack_from('<I', data, 48)[0]
    start = 52 + metadata_size
    names = data[8:12].rstrip(b'\0').decode('ascii', 'replace')
    bits = tuple(data[12:16])[:len(names)]
    if width <= 0 or height <= 0: raise ValueError('Invalid PVR dimensions')
    if names == 'rgba' and bits == (4, 4, 4, 4):
        count = width * height
        raw = np.frombuffer(data, '<u2', count, start).reshape(height, width)
        rgba = np.stack([(raw >> shift) & 15 for shift in (12, 8, 4, 0)], -1) * 17
        return Image.fromarray(rgba.astype(np.uint8), 'RGBA')
    if names and set(bits) == {8}:
        channels = len(names)
        raw = np.frombuffer(data, np.uint8, width * height * channels, start).reshape(height, width, channels)
        planes = {c: raw[..., i] for i, c in enumerate(names)}
        grey = planes.get('l', planes.get('a'))
        full = np.full((height, width), 255, np.uint8)
        rgba = np.stack([planes.get('r', grey if grey is not None else full),
                         planes.get('g', grey if grey is not None else full),
                         planes.get('b', grey if grey is not None else full),
                         planes.get('a', full)], -1)
        return Image.fromarray(rgba, 'RGBA')
    raise ValueError(f'Unsupported PVR pixel format {data[8:16]!r}')
