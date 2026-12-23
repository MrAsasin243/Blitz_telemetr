#!/usr/bin/env python3
"""Extract conservative 2D collision footprints from a Tanks Blitz FULL GLB.

Requires trimesh and shapely only for offline content conversion. The runtime
simulator consumes the resulting JSON and does not depend on either package.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import trimesh
from shapely.geometry import MultiPoint, Polygon, box
from shapely.ops import unary_union


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("glb", type=Path)
    parser.add_argument("map_json", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()

    map_data = json.loads(args.map_json.read_text(encoding="utf-8"))
    playzone = Polygon([(p[0], p[2]) for p in map_data["playzone_boundary"]])
    if not playzone.is_valid:
        playzone = playzone.buffer(0)

    scene = trimesh.load(args.glb, force="scene", process=False)
    # The simulation heightmap uses the map-local Y origin. Mesh node transforms
    # return source GLB world coordinates, so apply the same vertical offset to
    # collider bounds. PLAYZONE X/Z is already aligned with the extracted meshes.
    y_offset = float(map_data.get("coordinate_system", {}).get("origin_offset", {}).get("y", 0.0))
    candidates: list[dict] = []

    for node_name in scene.graph.nodes_geometry:
        lower_name = node_name.lower()
        if not (
            lower_name.startswith("bld_")
            or lower_name.startswith("stn_")
            or lower_name.startswith("env_rd_castle_wall")
            or lower_name.startswith("env_rd_platform")
            or lower_name == "env_rd_mine_base.sc2"
            or lower_name == "env_rock"
        ):
            continue

        transform, geometry_name = scene.graph[node_name]
        mesh = scene.geometry[geometry_name].copy()
        mesh.apply_transform(transform)
        bounds = mesh.bounds
        extents = bounds[1] - bounds[0]

        # Ignore thin ground decals, water stones and decorative fragments.
        minimum_height = 1.15 if lower_name.startswith("bld_") else 1.5
        if extents[1] < minimum_height or extents[0] < 1.0 or extents[2] < 1.0:
            continue

        points = [(float(v[0]), float(v[2])) for v in mesh.vertices]
        footprint = MultiPoint(points).convex_hull
        if footprint.is_empty or footprint.area < 2.5:
            continue
        clipped = footprint.intersection(playzone)
        if clipped.is_empty:
            continue
        if clipped.geom_type == "MultiPolygon":
            clipped = max(clipped.geoms, key=lambda g: g.area)
        if clipped.geom_type != "Polygon" or clipped.area < 2.5:
            continue

        # Avoid tiny geometry features while retaining the broad footprint.
        clipped = clipped.simplify(0.35, preserve_topology=True)
        if clipped.geom_type != "Polygon" or len(clipped.exterior.coords) < 4:
            continue

        if lower_name.startswith("bld_"):
            category = "building"
        elif lower_name.startswith("stn_"):
            category = "rock"
        else:
            category = "structure"

        candidates.append({
            "source": node_name,
            "category": category,
            "polygon": [[round(x, 3), round(z, 3)] for x, z in list(clipped.exterior.coords)[:-1]],
            "min_y": round(float(bounds[0][1]) + y_offset, 3),
            "max_y": round(float(bounds[1][1]) + y_offset, 3),
            "area": float(clipped.area),
            "centroid": [float(clipped.centroid.x), float(clipped.centroid.y)],
        })

    # Merge overlapping sub-meshes from the same world object. This reduces
    # duplicate material-part colliders without joining nearby separate props.
    candidates.sort(key=lambda c: (c["category"], c["centroid"][0], c["centroid"][1]))
    merged: list[dict] = []
    used: set[int] = set()
    for i, item in enumerate(candidates):
        if i in used:
            continue
        geom = Polygon(item["polygon"])
        group = [item]
        used.add(i)
        changed = True
        while changed:
            changed = False
            for j, other in enumerate(candidates):
                if j in used or other["category"] != item["category"]:
                    continue
                other_geom = Polygon(other["polygon"])
                if geom.distance(other_geom) <= 0.08 and geom.centroid.distance(other_geom.centroid) <= 2.0:
                    geom = unary_union([geom, other_geom]).convex_hull
                    group.append(other)
                    used.add(j)
                    changed = True
        if geom.geom_type == "MultiPolygon":
            geom = max(geom.geoms, key=lambda g: g.area)
        geom = geom.simplify(0.45, preserve_topology=True)
        if geom.geom_type != "Polygon" or geom.area < 2.5:
            continue
        merged.append({
            "id": f"rudniki_{item['category']}_{len(merged)+1:03d}",
            "category": item["category"],
            "polygon": [[round(x, 3), round(z, 3)] for x, z in list(geom.exterior.coords)[:-1]],
            "min_y": min(x["min_y"] for x in group),
            "max_y": max(x["max_y"] for x in group),
            "blocks_movement": True,
            "blocks_projectiles": True,
            "blocks_sight": True,
            "source_nodes": [x["source"] for x in group],
        })

    result = {
        "schema_version": 1,
        "source": args.glb.name,
        "coordinate_system": map_data.get("coordinate_system", {}),
        "method": "per-instance 2D convex hulls clipped to PLAYZONE; overlapping submeshes merged; vertical bounds shifted into simulation Y",
        "vertical_offset_applied": y_offset,
        "count": len(merged),
        "colliders": merged,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    by_category: dict[str, int] = {}
    for collider in merged:
        by_category[collider["category"]] = by_category.get(collider["category"], 0) + 1
    print(json.dumps({"count": len(merged), "by_category": by_category, "output": str(args.output)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
