"""Extract top-down obstacle silhouettes from glTF 2.0 binary scenes.

The parser intentionally handles GLB files emitted by dava_map_tool and general
 glTF 2.0 scene transforms. Coordinates returned for the minimap are
(map_x, map_y) = (world_glb_x, -world_glb_z), i.e. game XY with north-up.
"""
from __future__ import annotations

import base64
import json
import math
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import numpy as np
from shapely.geometry import GeometryCollection, LineString, MultiPoint, MultiPolygon, Polygon, box
from shapely.ops import unary_union
from shapely import polygons as _shapely_polygons, union_all as _union_all

GLB_MAGIC = 0x46546C67
JSON_CHUNK = 0x4E4F534A
BIN_CHUNK = 0x004E4942
_COMPONENTS = {
    5120: (np.dtype("i1"), 1),
    5121: (np.dtype("u1"), 1),
    5122: (np.dtype("<i2"), 2),
    5123: (np.dtype("<u2"), 2),
    5125: (np.dtype("<u4"), 4),
    5126: (np.dtype("<f4"), 4),
}
_TYPE_WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4,
               "MAT2": 4, "MAT3": 9, "MAT4": 16}


class GLBError(ValueError):
    """Malformed or unsupported GLB/glTF input."""


@dataclass
class GLBDocument:
    json: dict[str, Any]
    buffers: list[bytes | memoryview]
    accessor_cache: dict[int, np.ndarray] = field(default_factory=dict)

    @classmethod
    def load(cls, path: str | Path) -> "GLBDocument":
        data = Path(path).read_bytes()
        if len(data) < 20:
            raise GLBError("Файл слишком короткий для GLB")
        magic, version, total_length = struct.unpack_from("<III", data, 0)
        if magic != GLB_MAGIC:
            raise GLBError("Неверная сигнатура GLB")
        if version != 2:
            raise GLBError("Поддерживается GLB version 2, получена %d" % version)
        if total_length != len(data):
            raise GLBError("Длина GLB в заголовке не совпадает с размером файла")

        pos = 12
        json_chunk = None
        bin_chunks: list[memoryview] = []
        while pos < len(data):
            if pos + 8 > len(data):
                raise GLBError("Обрезан заголовок GLB chunk")
            length, kind = struct.unpack_from("<II", data, pos)
            pos += 8
            end = pos + length
            if end > len(data):
                raise GLBError("GLB chunk выходит за границы файла")
            chunk = memoryview(data)[pos:end]
            pos = end
            if kind == JSON_CHUNK:
                if json_chunk is not None:
                    raise GLBError("GLB содержит более одного JSON chunk")
                json_chunk = bytes(chunk)
            elif kind == BIN_CHUNK:
                # Keep the BIN chunk as a view over the original GLB bytes;
                # copying a large terrain buffer here would temporarily double
                # the peak memory footprint.
                bin_chunks.append(chunk)

        if json_chunk is None:
            raise GLBError("В GLB отсутствует JSON chunk")
        try:
            gltf = json.loads(json_chunk.decode("utf-8").rstrip(" \t\r\n\x00"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise GLBError("Некорректный JSON chunk: %s" % exc) from exc
        if gltf.get("asset", {}).get("version") != "2.0":
            raise GLBError("Ожидался glTF asset.version=2.0")

        buffers: list[bytes] = []
        bin_index = 0
        for i, entry in enumerate(gltf.get("buffers", [])):
            uri = entry.get("uri")
            if uri is None:
                if bin_index >= len(bin_chunks):
                    raise GLBError("Для buffer %d отсутствует BIN chunk" % i)
                raw = bin_chunks[bin_index]
                bin_index += 1
            elif uri.startswith("data:") and ";base64," in uri:
                try:
                    raw = base64.b64decode(uri.split(";base64,", 1)[1], validate=True)
                except ValueError as exc:
                    raise GLBError("Некорректный data URI в buffer %d" % i) from exc
            else:
                raise GLBError("Внешние URI buffer не поддерживаются в GLB: %s" % uri)
            declared = int(entry.get("byteLength", len(raw)))
            if declared > len(raw):
                raise GLBError("Buffer %d короче заявленного byteLength" % i)
            buffers.append(raw)
        if not buffers and bin_chunks:
            buffers.append(bin_chunks[0])
        return cls(gltf, buffers)

    def accessor(self, index: int) -> np.ndarray:
        cached = self.accessor_cache.get(index)
        if cached is not None:
            return cached
        accessors = self.json.get("accessors", [])
        if index < 0 or index >= len(accessors):
            raise GLBError("Индекс accessor вне диапазона: %d" % index)
        acc = accessors[index]
        comp = int(acc.get("componentType", 0))
        if comp not in _COMPONENTS:
            raise GLBError("Неподдерживаемый componentType accessor: %s" % comp)
        dtype, comp_size = _COMPONENTS[comp]
        typ = acc.get("type")
        if typ not in _TYPE_WIDTH:
            raise GLBError("Неизвестный тип accessor: %r" % typ)
        width = _TYPE_WIDTH[typ]
        count = int(acc.get("count", 0))
        if count < 0:
            raise GLBError("Отрицательный count accessor")
        result = np.zeros((count, width), dtype=dtype)

        if "bufferView" in acc:
            view_index = int(acc["bufferView"])
            views = self.json.get("bufferViews", [])
            if view_index < 0 or view_index >= len(views):
                raise GLBError("Индекс bufferView вне диапазона")
            view = views[view_index]
            buffer_index = int(view.get("buffer", 0))
            if buffer_index >= len(self.buffers):
                raise GLBError("Индекс buffer вне диапазона")
            raw = self.buffers[buffer_index]
            view_start = int(view.get("byteOffset", 0))
            view_length = int(view.get("byteLength", len(raw) - view_start))
            start = view_start + int(acc.get("byteOffset", 0))
            stride = int(view.get("byteStride", comp_size * width))
            element_size = comp_size * width
            view_end = view_start + view_length
            if stride < element_size:
                raise GLBError("byteStride меньше размера элемента accessor")
            if start < view_start or (count and start + (count - 1) * stride + element_size > view_end):
                raise GLBError("Accessor выходит за границы bufferView")
            if view_end > len(raw):
                raise GLBError("bufferView выходит за границы buffer")
            if stride == element_size:
                result = np.frombuffer(raw, dtype=dtype, count=count * width, offset=start).reshape(count, width)
            else:
                result = np.ndarray((count, width), dtype=dtype, buffer=raw,
                                    offset=start, strides=(stride, comp_size))
        elif not acc.get("sparse"):
            raise GLBError("Accessor не содержит bufferView и sparse данных")

        sparse = acc.get("sparse")
        if sparse:
            # Sparse values patch the base accessor; copy only this uncommon
            # case because the regular GLB-backed view is intentionally readonly.
            result = result.copy()
            scount = int(sparse.get("count", 0))
            indices_info = sparse.get("indices", {})
            values_info = sparse.get("values", {})
            icomp = int(indices_info.get("componentType", 0))
            if icomp not in (5121, 5123, 5125):
                raise GLBError("Недопустимый sparse index componentType")
            indices = self._read_sparse_part(indices_info, scount, _COMPONENTS[icomp][0])
            values = self._read_sparse_part(values_info, scount, dtype, width=width)
            indices = indices.reshape(-1).astype(np.int64)
            if indices.size and (indices.min() < 0 or indices.max() >= count):
                raise GLBError("Sparse accessor index вне диапазона")
            result[indices] = values.reshape(scount, width)

        if acc.get("normalized") and comp != 5126:
            if np.issubdtype(dtype, np.signedinteger):
                max_value = float(np.iinfo(dtype).max)
                result = np.maximum(result.astype(np.float32) / max_value, -1.0)
            else:
                result = result.astype(np.float32) / float(np.iinfo(dtype).max)
        output = result[:, 0] if width == 1 else result
        self.accessor_cache[index] = output
        return output

    def _read_sparse_part(self, info: dict[str, Any], count: int, dtype: np.dtype,
                          width: int = 1) -> np.ndarray:
        view_index = int(info.get("bufferView", -1))
        views = self.json.get("bufferViews", [])
        if view_index < 0 or view_index >= len(views):
            raise GLBError("Sparse bufferView вне диапазона")
        view = views[view_index]
        buffer_index = int(view.get("buffer", 0))
        if buffer_index < 0 or buffer_index >= len(self.buffers):
            raise GLBError("Sparse buffer index вне диапазона")
        raw = self.buffers[buffer_index]
        view_start = int(view.get("byteOffset", 0))
        view_end = view_start + int(view.get("byteLength", len(raw) - view_start))
        offset = view_start + int(info.get("byteOffset", 0))
        n = count * width
        if offset < view_start or offset + n * dtype.itemsize > view_end or view_end > len(raw):
            raise GLBError("Sparse accessor выходит за границы bufferView")
        return np.frombuffer(raw, dtype=dtype, count=n, offset=offset).copy()


def _quaternion_matrix(q: Iterable[float]) -> np.ndarray:
    x, y, z, w = [float(v) for v in q]
    norm = x*x + y*y + z*z + w*w
    if norm <= 1e-20:
        raise GLBError("Нулевая quaternion rotation")
    s = 2.0 / norm
    return np.array([
        [1-s*(y*y+z*z), s*(x*y-z*w), s*(x*z+y*w)],
        [s*(x*y+z*w), 1-s*(x*x+z*z), s*(y*z-x*w)],
        [s*(x*z-y*w), s*(y*z+x*w), 1-s*(x*x+y*y)],
    ], dtype=np.float64)


def node_local_matrix(node: dict[str, Any]) -> np.ndarray:
    if "matrix" in node:
        matrix = np.asarray(node["matrix"], dtype=np.float64)
        if matrix.size != 16:
            raise GLBError("Node matrix должен содержать 16 чисел")
        return matrix.reshape((4, 4), order="F")
    t = np.asarray(node.get("translation", [0, 0, 0]), dtype=np.float64)
    r = node.get("rotation", [0, 0, 0, 1])
    s = np.asarray(node.get("scale", [1, 1, 1]), dtype=np.float64)
    if t.size != 3 or s.size != 3:
        raise GLBError("Некорректные translation/scale в node")
    m = np.eye(4, dtype=np.float64)
    m[:3, :3] = _quaternion_matrix(r) @ np.diag(s)
    m[:3, 3] = t
    return m


def _primitive_triangles(mode: int, count: int) -> np.ndarray:
    seq = np.arange(count, dtype=np.int64)
    if mode == 4:
        usable = count - count % 3
        return seq[:usable].reshape((-1, 3))
    if mode == 5:
        tris = []
        for i in range(count - 2):
            a, b, c = i, i + 1, i + 2
            tris.append((a, b, c) if i % 2 == 0 else (b, a, c))
        return np.asarray(tris, dtype=np.int64).reshape((-1, 3))
    if mode == 6:
        return np.asarray([(0, i, i + 1) for i in range(1, count - 1)], dtype=np.int64).reshape((-1, 3))
    return np.empty((0, 3), dtype=np.int64)


def _polygons(geometry) -> list[Polygon]:
    if geometry.is_empty:
        return []
    if isinstance(geometry, Polygon):
        return [geometry]
    if isinstance(geometry, MultiPolygon):
        return list(geometry.geoms)
    if hasattr(geometry, "geoms"):
        result = []
        for child in geometry.geoms:
            result.extend(_polygons(child))
        return result
    return []


@dataclass
class Obstacle:
    name: str
    kind: str
    geometry: Any
    node_indices: list[int] = field(default_factory=list)
    area: float = 0.0


@dataclass
class GLBExtraction:
    obstacles: list[Obstacle]
    terrain_bounds: tuple[float, float, float, float] | None
    stats: dict[str, int]
    warnings: list[str]
    # DAVA-space bounds: minX, minY, minZ, maxX, maxY, maxZ.
    terrain_bounds_3d: tuple[float, float, float, float, float, float] | None = None
    # Extracted world-space markers in game coordinates: X, Y, Z.
    markers: list[dict[str, Any]] = field(default_factory=list)


def _classify(node: dict[str, Any], extras: dict[str, Any], mesh_present: bool) -> str:
    name = str(node.get("name", ""))
    kind = str(extras.get("kind", ""))
    low_name = name.lower()
    low_kind = kind.lower()
    if low_kind == "landscape" or low_name.startswith("landscape"):
        return "terrain"
    if low_kind == "spawn" or re.match(r"^spawn", low_name):
        return "spawn"
    if (low_kind in ("control", "capture", "capturepoint", "capture_point") or
            str(extras.get("mode", "")).lower() == "supremacy" or re.match(r"^control", low_name)):
        return "control"
    if "mapborder" in low_kind or low_name.startswith("mapborder"):
        return "technical"
    if not mesh_present:
        return "empty"
    # Unknown extras.kind is deliberately not a reason to discard a mesh node.
    return "obstacle"


def extract_obstacles(path: str | Path, bounds: tuple[float, float, float, float] | None = None,
                      min_area: float = 0.5, include_hidden: bool = False,
                      simplify_tolerance: float = 0.05) -> GLBExtraction:
    """Read a GLB and union projected triangles by object identity.

    If ``bounds`` are supplied they are also the clip rectangle. Landscape nodes
    are measured for fallback bounds, never returned as obstacles.
    """
    doc = GLBDocument.load(path)
    gltf = doc.json
    nodes = gltf.get("nodes", [])
    meshes = gltf.get("meshes", [])
    stats = {"nodes": 0, "mesh_nodes": 0, "obstacles": 0, "triangles": 0,
             "invalid_triangles": 0, "hidden_skipped": 0, "marker_nodes": 0,
             "terrain_nodes": 0, "technical_nodes": 0, "vertical_only_objects": 0}
    warnings: list[str] = []
    markers: list[dict[str, Any]] = []
    numeric_controls: dict[str, list[tuple[int, np.ndarray, dict[str, Any]]]] = {}
    grouped: dict[tuple[str, str], list[np.ndarray]] = {}
    grouped_vertices: dict[tuple[str, str], list[np.ndarray]] = {}
    grouped_indices: dict[tuple[str, str], list[int]] = {}
    terrain_min = np.array([np.inf, np.inf, np.inf], dtype=np.float64)  # DAVA X/Y/Z
    terrain_max = np.array([-np.inf, -np.inf, -np.inf], dtype=np.float64)
    active_scene = int(gltf.get("scene", 0))
    scenes = gltf.get("scenes", [])
    if scenes:
        if active_scene < 0 or active_scene >= len(scenes):
            raise GLBError("Активная scene указана вне диапазона")
        roots = [int(x) for x in scenes[active_scene].get("nodes", [])]
    else:
        children = {int(c) for n in nodes for c in n.get("children", [])}
        roots = [i for i in range(len(nodes)) if i not in children]

    visited: set[int] = set()
    def walk(node_index: int, parent: np.ndarray, parent_hidden: bool = False) -> None:
        nonlocal terrain_min, terrain_max
        if node_index < 0 or node_index >= len(nodes):
            warnings.append("node index вне диапазона: %d" % node_index)
            return
        if node_index in visited:
            warnings.append("node %d встречен повторно/цикл в hierarchy; повтор пропущен" % node_index)
            return
        visited.add(node_index)
        node = nodes[node_index]
        world = parent @ node_local_matrix(node)
        mesh_index = node.get("mesh")
        has_mesh = mesh_index is not None and 0 <= int(mesh_index) < len(meshes)
        extras = node.get("extras") if isinstance(node.get("extras"), dict) else {}
        classification = _classify(node, extras, has_mesh)
        hidden_by_name = bool(re.search(r"state\s*[1-9]\d*(?:\.sc2)?$", str(node.get("name", "")), re.I))
        hidden = parent_hidden or bool(extras.get("hidden_state")) or hidden_by_name
        stats["nodes"] += 1
        if has_mesh:
            stats["mesh_nodes"] += 1
        if hidden and not include_hidden:
            stats["hidden_skipped"] += 1
            for child in node.get("children", []):
                walk(int(child), world, hidden)
            return
        if classification in ("spawn", "control"):
            stats["marker_nodes"] += 1
            marker_name = str(node.get("name", "node_%d" % node_index))
            extra_mode = str(extras.get("mode", "")).lower()
            if classification == "spawn":
                spawn_match = re.match(r"(?i)^spawn(?:_(\d+)_)?(\d)(\d+)$", marker_name)
                marker_mode = spawn_match.group(1) if spawn_match and spawn_match.group(1) else None
                marker_team = int(spawn_match.group(2)) if spawn_match else None
                marker_slot = int(spawn_match.group(3)) if spawn_match else None
                marker_label = ""
                stats["spawn_markers"] = stats.get("spawn_markers", 0) + 1
            else:
                numeric_label = re.fullmatch(r"([123])(?:\.sc2)?", marker_name, re.I)
                marker_mode = extra_mode or ("supremacy" if numeric_label else "encounter")
                marker_team = None
                marker_slot = None
                digits = re.findall(r"\d+", marker_name)
                marker_label = str(extras.get("label") or (numeric_label.group(1) if numeric_label else (digits[-1] if digits else "")))
                stats["control_markers"] = stats.get("control_markers", 0) + 1
            markers.append({"name": marker_name, "kind": classification, "mode": marker_mode,
                            "label": marker_label, "team": marker_team, "slot": marker_slot,
                            "position": [float(world[0, 3]), float(-world[2, 3]), float(world[1, 3])],
                            **({"radius": float(extras["radius"])} if extras.get("radius") is not None else {})})
        elif not has_mesh:
            numeric_match = re.fullmatch(r"([123])(?:\.sc2)?", str(node.get("name", "")), re.I)
            if numeric_match and extras.get("dava_id") is not None:
                numeric_controls.setdefault(numeric_match.group(1), []).append((node_index, world.copy(), extras))
        if classification == "technical":
            stats["technical_nodes"] += 1
        elif classification == "terrain":
            stats["terrain_nodes"] += 1

        if has_mesh and classification in ("obstacle", "terrain"):
            mesh = meshes[int(mesh_index)]
            for primitive in mesh.get("primitives", []):
                mode = int(primitive.get("mode", 4))
                if mode not in (4, 5, 6):
                    continue
                attrs = primitive.get("attributes", {})
                if "POSITION" not in attrs:
                    warnings.append("node %d: primitive без POSITION пропущен" % node_index)
                    continue
                try:
                    pos = np.asarray(doc.accessor(int(attrs["POSITION"])), dtype=np.float64)
                    if pos.ndim != 2 or pos.shape[1] < 3:
                        raise GLBError("POSITION должен быть VEC3")
                    if "indices" in primitive:
                        indices = np.asarray(doc.accessor(int(primitive["indices"])), dtype=np.int64).reshape(-1)
                    else:
                        indices = np.arange(len(pos), dtype=np.int64)
                    local_tris = _primitive_triangles(mode, len(indices))
                    if local_tris.size == 0:
                        continue
                    tris = indices[local_tris]
                    valid_indices = (tris >= 0) & (tris < len(pos))
                    valid = valid_indices.all(axis=1)
                    stats["invalid_triangles"] += int((~valid).sum())
                    tris = tris[valid]
                    if not len(tris):
                        continue
                    # Transform each accessor vertex once; triangle indices only
                    # gather the object faces after the world transform.
                    homogeneous_vertices = np.concatenate((pos[:, :3], np.ones((len(pos), 1))), axis=1)
                    world_vertices = (world @ homogeneous_vertices.T).T[:, :3]
                    if classification == "terrain":
                        finite_vertices = np.isfinite(world_vertices).all(axis=1)
                        if np.any(finite_vertices):
                            terrain_world = world_vertices[finite_vertices]
                            # glTF Y-up -> DAVA Z-up: (x, y, z) -> (x, -z, y).
                            terrain_min = np.minimum(terrain_min, [terrain_world[:, 0].min(),
                                                                   (-terrain_world[:, 2]).min(),
                                                                   terrain_world[:, 1].min()])
                            terrain_max = np.maximum(terrain_max, [terrain_world[:, 0].max(),
                                                                   (-terrain_world[:, 2]).max(),
                                                                   terrain_world[:, 1].max()])
                        continue
                    # World GLB is Y-up; the ground plane is X/Z.
                    projected_vertices = np.column_stack((world_vertices[:, 0], -world_vertices[:, 2]))
                    vertex_finite = np.isfinite(projected_vertices).all(axis=1)
                    projected_vertices = projected_vertices[vertex_finite]
                    object_id = extras.get("dava_id", node_index)
                    raw_name = str(node.get("name", "node_%d" % node_index))
                    # convert.py exports one node per PolygonGroup batch and appends
                    # _b0/_b1/... to those names; batches with the same DAVA ID are
                    # one object and must be unioned into a single silhouette.
                    clean_name = re.sub(r"_b\d+$", "", raw_name)
                    key = (str(object_id), clean_name)

                    points = world_vertices[tris].reshape(-1, 3)
                    map_points = np.column_stack((points[:, 0], -points[:, 2])).reshape(-1, 3, 2)
                    finite = np.isfinite(map_points).all(axis=(1, 2))
                    map_points = map_points[finite]
                    if not len(map_points):
                        stats["invalid_triangles"] += len(tris)
                        continue
                    area2 = ((map_points[:, 1, 0] - map_points[:, 0, 0]) *
                             (map_points[:, 2, 1] - map_points[:, 0, 1]) -
                             (map_points[:, 2, 0] - map_points[:, 0, 0]) *
                             (map_points[:, 1, 1] - map_points[:, 0, 1]))
                    keep = np.abs(area2) > 1e-8
                    stats["invalid_triangles"] += int((~keep).sum())
                    map_points = map_points[keep]
                    if len(map_points):
                        stats["triangles"] += int(len(map_points))
                        grouped.setdefault(key, []).append(map_points)
                    elif len(projected_vertices):
                        # Vertical-only meshes (e.g. thin walls/fences) collapse
                        # to lines in a top-down triangle projection. Keep their
                        # 2D vertices so a conservative plan-view hull can recover
                        # the physical footprint instead of silently dropping them.
                        grouped_vertices.setdefault(key, []).append(projected_vertices)
                    grouped_indices.setdefault(key, []).append(node_index)
                except (GLBError, ValueError, IndexError, TypeError) as exc:
                    warnings.append("node %d: геометрия primitive пропущена: %s" % (node_index, exc))
        for child in node.get("children", []):
            walk(int(child), world, hidden)

    for root in roots:
        walk(root, np.eye(4, dtype=np.float64))

    # The 1/2/3 empty nodes form a single Supremacy set. Partial sets are
    # reported and never padded with guessed coordinates.
    numeric_count = sum(len(items) for items in numeric_controls.values())
    complete_numeric_set = (set(numeric_controls) == {"1", "2", "3"} and
                            all(len(numeric_controls[label]) == 1 for label in ("1", "2", "3")))
    if complete_numeric_set:
        for label in ("1", "2", "3"):
            node_index, world, extras = numeric_controls[label][0]
            markers.append({"name": str(nodes[node_index].get("name", label)), "kind": "control",
                            "mode": "supremacy", "label": label, "team": None, "slot": None,
                            "position": [float(world[0, 3]), float(-world[2, 3]), float(world[1, 3])],
                            **({"radius": float(extras["radius"])} if extras.get("radius") is not None else {})})
        stats["numeric_control_markers"] = 3
        stats["marker_nodes"] = stats.get("marker_nodes", 0) + 3
        stats["control_markers"] = stats.get("control_markers", 0) + 3
    elif numeric_controls:
        details = [label if len(numeric_controls[label]) == 1 else label + " x" + str(len(numeric_controls[label]))
                   for label in sorted(numeric_controls)]
        warnings.append("набор точек Supremacy не является уникальным комплектом 1/2/3 (%s); координаты не подставлялись" %
                        ", ".join(details))
        stats["numeric_control_markers"] = numeric_count

    clip = box(*bounds) if bounds is not None else None
    obstacles: list[Obstacle] = []
    for key in sorted(set(grouped) | set(grouped_vertices)):
        try:
            polylist = grouped.get(key, [])
            if polylist:
                triangle_coords = np.concatenate(polylist, axis=0)
                merged = _union_all(_shapely_polygons(triangle_coords))
            else:
                vertices = np.vstack(grouped_vertices[key])
                merged = MultiPoint(vertices).convex_hull
                if isinstance(merged, LineString):
                    # A zero-thickness projected wall still needs a visible
                    # footprint. Buffer 15 cm on each side as a minimal map
                    # representation; meshes with real thickness use their hull.
                    merged = merged.buffer(0.15, cap_style=2, join_style=2)
                if merged.is_empty or merged.area <= 1e-8:
                    continue
                stats["vertical_only_objects"] += 1
            if simplify_tolerance > 0:
                merged = merged.simplify(float(simplify_tolerance), preserve_topology=True)
            if clip is not None:
                merged = merged.intersection(clip)
            pieces = [p for p in _polygons(merged) if p.area >= float(min_area)]
            if not pieces:
                continue
            final = unary_union(pieces)
            name = key[1]
            kinds = []
            for node_idx in grouped_indices[key]:
                ex = nodes[node_idx].get("extras") or {}
                kinds.append(str(ex.get("kind", "object")))
            kind = next((v for v in kinds if v not in ("", "object")), "object")
            obstacles.append(Obstacle(name=name, kind=kind, geometry=final,
                                      node_indices=sorted(set(grouped_indices[key])), area=float(final.area)))
        except Exception as exc:
            warnings.append("объект %s не объединён: %s" % (key[1], exc))
    stats["obstacles"] = len(obstacles)

    terrain_bounds = None
    terrain_bounds_3d = None
    if np.isfinite(terrain_min).all() and np.isfinite(terrain_max).all():
        terrain_bounds = (float(terrain_min[0]), float(terrain_min[1]),
                          float(terrain_max[0]), float(terrain_max[1]))
        terrain_bounds_3d = (float(terrain_min[0]), float(terrain_min[1]), float(terrain_min[2]),
                             float(terrain_max[0]), float(terrain_max[1]), float(terrain_max[2]))
    stats.setdefault("spawn_markers", sum(m["kind"] == "spawn" for m in markers))
    stats.setdefault("control_markers", sum(m["kind"] == "control" for m in markers))
    return GLBExtraction(obstacles, terrain_bounds, stats, warnings, terrain_bounds_3d, markers)


def choose_bounds(dimensions: dict[str, Any], extraction: GLBExtraction) -> tuple[tuple[float, float, float, float], str]:
    """Resolve authoritative map bounds: playzone -> landscape -> GLB terrain."""
    playzone = dimensions.get("playzone") or {}
    if playzone.get("min") and playzone.get("max"):
        mn, mx = playzone["min"], playzone["max"]
        return (float(mn[0]), float(mn[1]), float(mx[0]), float(mx[1])), "dimensions.playzone"
    landscape = dimensions.get("landscape") or {}
    if landscape.get("min") and landscape.get("max"):
        mn, mx = landscape["min"], landscape["max"]
        return (float(mn[0]), float(mn[1]), float(mx[0]), float(mx[1])), "dimensions.landscape"
    if extraction.terrain_bounds:
        return extraction.terrain_bounds, "GLB Landscape POSITION"
    raise GLBError("Не удалось определить границы игровой зоны (playzone/landscape/GLB terrain)")
