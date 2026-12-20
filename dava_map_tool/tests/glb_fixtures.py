import json
import struct
from pathlib import Path

import numpy as np


def write_glb(path, nodes, meshes, positions, indices=None, modes=None):
    """Minimal deterministic GLB writer for parser tests."""
    positions = np.asarray(positions, dtype="<f4")
    index_bytes = b"" if indices is None else np.asarray(indices, dtype="<u2").tobytes()
    pos_bytes = positions.tobytes()
    while len(pos_bytes) % 4:
        pos_bytes += b"\x00"
    bin_data = pos_bytes + index_bytes
    views = [{"buffer": 0, "byteOffset": 0, "byteLength": len(positions.tobytes())}]
    accessors = [{"bufferView": 0, "componentType": 5126, "count": len(positions), "type": "VEC3"}]
    if indices is not None:
        views.append({"buffer": 0, "byteOffset": len(pos_bytes), "byteLength": len(index_bytes)})
        accessors.append({"bufferView": 1, "componentType": 5123, "count": len(indices), "type": "SCALAR"})
        for mesh in meshes:
            for prim in mesh["primitives"]:
                prim["indices"] = 1
    child_indices = {int(child) for node in nodes for child in node.get("children", [])}
    scene_roots = [i for i in range(len(nodes)) if i not in child_indices]
    gltf = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": scene_roots}],
            "nodes": nodes, "meshes": meshes, "accessors": accessors,
            "bufferViews": views, "buffers": [{"byteLength": len(bin_data)}]}
    json_chunk = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    json_chunk += b" " * (-len(json_chunk) % 4)
    bin_data += b"\x00" * (-len(bin_data) % 4)
    total = 12 + 8 + len(json_chunk) + 8 + len(bin_data)
    with open(path, "wb") as f:
        f.write(struct.pack("<III", 0x46546C67, 2, total))
        f.write(struct.pack("<II", len(json_chunk), 0x4E4F534A))
        f.write(json_chunk)
        f.write(struct.pack("<II", len(bin_data), 0x004E4942))
        f.write(bin_data)
    return Path(path)


def cube_positions(size=10.0):
    # Top and bottom faces have a non-degenerate XY projection after X/-Z.
    return np.array([
        [0, 0, 0], [size, 0, 0], [size, 0, size], [0, 0, size],
        [0, size, 0], [size, size, 0], [size, size, size], [0, size, size],
    ], dtype=np.float32)


def mesh(index_accessor=1, mode=4):
    primitive = {"attributes": {"POSITION": 0}, "mode": mode}
    if index_accessor is not None:
        primitive["indices"] = index_accessor
    return {"primitives": [primitive]}
