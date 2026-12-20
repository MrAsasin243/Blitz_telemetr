"""PNG + genuine vector SVG minimap renderer for dava_map_tool."""
from __future__ import annotations

import html
import math
import os
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

import numpy as np
from PIL import Image, ImageDraw
from shapely.geometry import Polygon, MultiPolygon


DEFAULT_FILL = "#8d7864"
DEFAULT_OUTLINE = "#352d27"
SPAWN_FILL = "#aeb4b9"
SPAWN_STROKE = "#24282c"
CONTROL_FILL = "#30363b"
CONTROL_STROKE = "#f2eee5"


def _rgb(value: str) -> tuple[int, int, int]:
    value = value.strip().lstrip("#")
    if len(value) == 3:
        value = "".join(c * 2 for c in value)
    if len(value) != 6:
        raise ValueError("Цвет должен быть в формате #RRGGBB")
    try:
        return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError as exc:
        raise ValueError("Некорректный цвет: %s" % value) from exc


def _geometry_polygons(geom) -> list[Polygon]:
    if geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom]
    if isinstance(geom, MultiPolygon):
        return list(geom.geoms)
    if hasattr(geom, "geoms"):
        out = []
        for part in geom.geoms:
            out.extend(_geometry_polygons(part))
        return out
    return []


def _world_to_pixel(x: float, y: float, bounds: tuple[float, float, float, float],
                    width: int, height: int) -> tuple[float, float]:
    x0, y0, x1, y1 = bounds
    return ((x - x0) * width / (x1 - x0), (y1 - y) * height / (y1 - y0))


def _ring_pixels(ring, bounds, width, height):
    return [_world_to_pixel(float(x), float(y), bounds, width, height) for x, y in ring.coords]


def _draw_obstacle_layer(image: Image.Image, obstacles: Iterable[Any], bounds,
                         fill_color: str, outline_color: str, opacity: float,
                         outline_width: float, min_area: float) -> None:
    width, height = image.size
    fill = _rgb(fill_color)
    outline = _rgb(outline_color)
    alpha = int(round(255 * min(1.0, max(0.0, float(opacity)))))
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw_outline = ImageDraw.Draw(overlay)
    px_width = max(0, int(round(float(outline_width))))

    for item in obstacles:
        geom = getattr(item, "geometry", item)
        for poly in _geometry_polygons(geom):
            if poly.area < min_area:
                continue
            exterior = _ring_pixels(poly.exterior, bounds, width, height)
            holes = [_ring_pixels(hole, bounds, width, height) for hole in poly.interiors]
            all_points = exterior + [point for ring in holes for point in ring]
            if len(exterior) < 3 or not all_points:
                continue
            # Rasterize only this polygon's clipped bounding rectangle. This
            # avoids O(number_of_objects * full_map_area) temporary compositing.
            left = max(0, int(math.floor(min(p[0] for p in all_points))))
            top = max(0, int(math.floor(min(p[1] for p in all_points))))
            right = min(width, int(math.ceil(max(p[0] for p in all_points))) + 1)
            bottom = min(height, int(math.ceil(max(p[1] for p in all_points))) + 1)
            if right <= left or bottom <= top:
                continue
            local_mask = Image.new("L", (right-left, bottom-top), 0)
            local_draw = ImageDraw.Draw(local_mask)
            shifted = [(x-left, y-top) for x, y in exterior]
            local_draw.polygon(shifted, fill=255)
            for ring in holes:
                if len(ring) >= 3:
                    local_draw.polygon([(x-left, y-top) for x, y in ring], fill=0)
            color_layer = Image.new("RGBA", local_mask.size, (*fill, alpha))
            transparent = Image.new("RGBA", local_mask.size, (0, 0, 0, 0))
            local_fill = Image.composite(color_layer, transparent, local_mask)
            overlay.alpha_composite(local_fill, (left, top))
            if px_width > 0:
                draw_outline.line(exterior, fill=(*outline, 255), width=px_width, joint="curve")
                for ring in holes:
                    if ring:
                        draw_outline.line(ring, fill=(*outline, 255), width=px_width, joint="curve")
    image_rgba = image.convert("RGBA")
    image_rgba.alpha_composite(overlay)
    image.paste(image_rgba.convert("RGB"))


def _draw_markers(image: Image.Image, points: Iterable[dict[str, Any]], bounds) -> None:
    width, height = image.size
    draw = ImageDraw.Draw(image)
    min_dim = min(width, height)
    spawn_r = max(3, min(11, int(round(min_dim * 0.006))))
    control_r = max(6, min(18, int(round(min_dim * 0.011))))
    for point in points:
        kind = point.get("kind")
        pos = point.get("position") or point.get("pos")
        if not isinstance(pos, (list, tuple)) or len(pos) < 2:
            continue
        x, y = float(pos[0]), float(pos[1])
        x0, y0, x1, y1 = bounds
        if not (x0 <= x <= x1 and y0 <= y <= y1):
            continue
        cx, cy = _world_to_pixel(x, y, bounds, width, height)
        cx, cy = int(round(cx)), int(round(cy))
        if kind == "spawn":
            r = spawn_r
            draw.polygon([(cx, cy-r), (cx+r, cy), (cx, cy+r), (cx-r, cy)],
                         fill=SPAWN_FILL, outline=SPAWN_STROKE)
            draw.line([(cx, cy-r), (cx+r, cy), (cx, cy+r), (cx-r, cy), (cx, cy-r)],
                      fill=SPAWN_STROKE, width=max(1, r // 4))
        elif kind == "control":
            r = control_r
            draw.ellipse((cx-r, cy-r, cx+r, cy+r), fill=CONTROL_FILL,
                         outline=CONTROL_STROKE, width=max(1, r // 5))
            digits = "".join(c for c in str(point.get("name", "")) if c.isdigit())
            label = digits[:2] or "1"
            box = draw.textbbox((0, 0), label)
            tw, th = box[2]-box[0], box[3]-box[1]
            draw.text((cx-tw/2, cy-th/2-1), label, fill=(255, 255, 255))


def _draw_obstacles_svg(obstacles, bounds, width, height, fill_color, outline_color,
                        opacity, outline_width, min_area) -> str:
    pieces = []
    for item in obstacles:
        geom = getattr(item, "geometry", item)
        for poly in _geometry_polygons(geom):
            if poly.area < min_area:
                continue
            paths = []
            for ring in [poly.exterior, *poly.interiors]:
                coords = _ring_pixels(ring, bounds, width, height)
                if len(coords) < 3:
                    continue
                paths.append("M" + " ".join(("%.2f %.2f" % p) for p in coords) + " Z")
            if paths:
                pieces.append('<path d="%s" fill="%s" fill-opacity="%.3f" stroke="%s" stroke-width="%.2f" fill-rule="evenodd"/>' %
                              (" ".join(paths), html.escape(fill_color), max(0.0, min(1.0, opacity)),
                               html.escape(outline_color), max(0.0, float(outline_width))))
    return "\n".join(pieces)


def _markers_svg(points, bounds, width, height) -> str:
    parts = []
    min_dim = min(width, height)
    spawn_r = max(3.0, min(11.0, min_dim * 0.006))
    control_r = max(6.0, min(18.0, min_dim * 0.011))
    for point in points:
        kind = point.get("kind")
        pos = point.get("position") or point.get("pos")
        if not isinstance(pos, (list, tuple)) or len(pos) < 2:
            continue
        x, y = float(pos[0]), float(pos[1])
        x0, y0, x1, y1 = bounds
        if not (x0 <= x <= x1 and y0 <= y <= y1):
            continue
        cx, cy = _world_to_pixel(x, y, bounds, width, height)
        if kind == "spawn":
            r = spawn_r
            parts.append('<path d="M %.2f %.2f L %.2f %.2f L %.2f %.2f L %.2f %.2f Z" fill="%s" stroke="%s" stroke-width="1"/>' %
                         (cx, cy-r, cx+r, cy, cx, cy+r, cx-r, cy, SPAWN_FILL, SPAWN_STROKE))
        elif kind == "control":
            r = control_r
            parts.append('<circle cx="%.2f" cy="%.2f" r="%.2f" fill="%s" stroke="%s" stroke-width="1.5"/>' %
                         (cx, cy, r, CONTROL_FILL, CONTROL_STROKE))
            digits = "".join(c for c in str(point.get("name", "")) if c.isdigit())
            label = digits[:2] or "1"
            parts.append('<text x="%.2f" y="%.2f" text-anchor="middle" dominant-baseline="central" fill="#ffffff" font-family="sans-serif" font-size="%.2f" font-weight="600">%s</text>' %
                         (cx, cy+0.5, max(8, r*1.1), html.escape(label)))
    return "\n".join(parts)


def _vectorize_background(rgb: np.ndarray, detail: int = 2, quantization: int = 16) -> str:
    """Approximate the raster heightmap using compact colored vector-cell paths.

    The image is sampled at the requested cell size; no finer terrain detail is
    invented. Adjacent runs with equal color are merged horizontally and then
    vertically where their row extents match.
    """
    image = Image.fromarray(np.asarray(rgb, dtype=np.uint8), "RGB")
    detail = max(1, int(detail))
    grid_w = max(1, int(math.ceil(image.width / detail)))
    grid_h = max(1, int(math.ceil(image.height / detail)))
    small = image.resize((grid_w, grid_h), Image.Resampling.BOX)
    arr = np.asarray(small, dtype=np.uint8)
    q = max(2, min(64, int(quantization)))
    step = max(1, int(round(256 / q)))
    arr = (np.minimum(255, (arr.astype(np.uint16) // step) * step + step // 2)).astype(np.uint8)

    # Build runs by row, then coalesce exact repeated runs across rows.
    active: dict[tuple[int, int, tuple[int, int, int]], int] = {}
    rectangles: dict[tuple[int, int, int], list[tuple[int, int, int, int]]] = defaultdict(list)
    for row in range(grid_h + 1):
        runs = set()
        if row < grid_h:
            line = arr[row]
            start = 0
            for col in range(1, grid_w + 1):
                if col == grid_w or not np.array_equal(line[col], line[start]):
                    color = tuple(int(v) for v in line[start])
                    runs.add((start, col, color))
                    start = col
        for key in list(active):
            if key not in runs:
                y0 = active.pop(key)
                x0, x1, color = key
                rectangles[color].append((x0, y0, x1, row))
        for key in runs:
            active.setdefault(key, row)
    fragments = []
    for color, rects in rectangles.items():
        commands = []
        hex_color = "#%02x%02x%02x" % color
        for x0, y0, x1, y1 in rects:
            px0, py0 = x0 * detail, y0 * detail
            px1, py1 = min(image.width, x1 * detail), min(image.height, y1 * detail)
            commands.append("M%d %dh%dv%d h-%dZ" % (px0, py0, px1-px0, py1-py0, px1-px0))
        fragments.append('<path fill="%s" d="%s"/>' % (hex_color, "".join(commands)))
    return "\n".join(fragments)


def render_mode_minimap(output_base: str, background_rgb: np.ndarray,
                        bounds: tuple[float, float, float, float],
                        obstacles: Iterable[Any], points: Iterable[dict[str, Any]],
                        pixels_per_meter: float = 1.0,
                        obstacle_fill: str = DEFAULT_FILL,
                        obstacle_outline: str = DEFAULT_OUTLINE,
                        obstacle_opacity: float = 0.78,
                        obstacle_outline_width: float = 1.0,
                        min_obstacle_area: float = 0.5,
                        svg_detail: int = 2,
                        max_side: int = 8192) -> dict[str, Any]:
    """Create matching PNG and self-contained vector SVG for one game mode."""
    x0, y0, x1, y1 = map(float, bounds)
    if not all(math.isfinite(v) for v in bounds) or x1 <= x0 or y1 <= y0:
        raise ValueError("Некорректные границы миникарты")
    ppm = float(pixels_per_meter)
    if not math.isfinite(ppm) or ppm <= 0:
        raise ValueError("pixels_per_meter должен быть положительным числом")
    width = max(1, int(round((x1-x0) * ppm)))
    height = max(1, int(round((y1-y0) * ppm)))
    factor = min(1.0, max_side / max(width, height))
    if factor < 1:
        ppm *= factor
        width = max(1, int(round((x1-x0) * ppm)))
        height = max(1, int(round((y1-y0) * ppm)))
    if width * height > 64_000_000:
        raise ValueError("Размер миникарты превышает безопасный лимит 64 Мп")

    bg = Image.fromarray(np.asarray(background_rgb, dtype=np.uint8), "RGB")
    if bg.size != (width, height):
        bg = bg.resize((width, height), Image.Resampling.BILINEAR)
    _draw_obstacle_layer(bg, obstacles, bounds, obstacle_fill, obstacle_outline,
                         obstacle_opacity, obstacle_outline_width, min_obstacle_area)
    _draw_markers(bg, points, bounds)

    stem = output_base
    png_path = stem + ".png"
    svg_path = stem + ".svg"
    os.makedirs(os.path.dirname(os.path.abspath(png_path)), exist_ok=True)
    bg.save(png_path, format="PNG", optimize=True)

    background_svg = _vectorize_background(np.asarray(Image.fromarray(np.asarray(background_rgb, dtype=np.uint8)).resize((width, height), Image.Resampling.BILINEAR)),
                                           detail=svg_detail)
    obstacle_svg = _draw_obstacles_svg(obstacles, bounds, width, height, obstacle_fill,
                                       obstacle_outline, obstacle_opacity,
                                       obstacle_outline_width, min_obstacle_area)
    markers_svg = _markers_svg(points, bounds, width, height)
    svg = '''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="%d" height="%d" viewBox="0 0 %d %d">
<title>World of Tanks Blitz minimap</title>
<desc>Vector heightmap cells, obstacle silhouettes, spawn markers and capture points.</desc>
<defs><clipPath id="map-clip"><rect x="0" y="0" width="%d" height="%d"/></clipPath></defs>
<g id="heightmap-background" shape-rendering="crispEdges">%s</g>
<g id="obstacles" clip-path="url(#map-clip)">%s</g>
<g id="spawn-and-capture-markers" clip-path="url(#map-clip)">%s</g>
<rect x="0.5" y="0.5" width="%.2f" height="%.2f" fill="none" stroke="#e9e2d5" stroke-opacity="0.8" stroke-width="1"/>
</svg>
''' % (width, height, width, height, width, height, background_svg,
       obstacle_svg, markers_svg, max(0, width-1), max(0, height-1))
    Path(svg_path).write_text(svg, encoding="utf-8")
    return {"png": png_path, "svg": svg_path, "width_px": width,
            "height_px": height, "pixels_per_meter": round(ppm, 6),
            "world_bounds": [x0, y0, x1, y1]}
