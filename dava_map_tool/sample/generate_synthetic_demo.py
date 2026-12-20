"""Generate synthetic PNG/SVG examples for the minimap renderer.

This is a renderer smoke-test only. It does not contain WoT Blitz map data and
must not be treated as a Savanna/game-map validation.
"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
from shapely.geometry import Polygon, box

from minimap_vector import render_mode_minimap


def synthetic_heightmap_style(width=320, height=240):
    x = np.linspace(0, 1, width, dtype=np.float64)
    y = np.linspace(0, 1, height, dtype=np.float64)
    xx, yy = np.meshgrid(x, y)
    z = (
        0.90 * np.exp(-((xx - 0.20) ** 2 / 0.030 + (yy - 0.22) ** 2 / 0.055))
        + 0.62 * np.exp(-((xx - 0.86) ** 2 / 0.045 + (yy - 0.18) ** 2 / 0.075))
        + 0.48 * np.exp(-((xx - 0.73) ** 2 / 0.020 + (yy - 0.72) ** 2 / 0.045))
        + 0.30 * np.exp(-((xx - 0.40) ** 2 / 0.10 + (yy - 0.88) ** 2 / 0.07))
    )
    z += 0.08 * np.sin(xx * 12.0) * np.cos(yy * 8.0)
    z_min, z_max = float(z.min()), float(z.max())
    t = (z - z_min) / max(z_max - z_min, 1e-8)
    stops = [0.0, 0.5, 1.0]
    palette = np.array([[40, 36, 34], [104, 86, 64], [205, 190, 165]], dtype=np.float64)
    image = np.stack([np.interp(t, stops, palette[:, k]) for k in range(3)], axis=-1)
    gy, gx = np.gradient(z, 1.0)
    normal = np.sqrt((gx * 2.0) ** 2 + (gy * 2.0) ** 2 + 1.0)
    shade = (0.707 - 0.5 * gx * 2.0 - 0.5 * gy * 2.0) / normal / 0.707
    image *= (0.45 + 0.55 * np.clip(shade, 0.0, 1.6))[..., None]
    levels = np.floor(z * 22.0)
    edges = np.zeros((height, width), dtype=bool)
    edges[:, 1:] |= levels[:, 1:] != levels[:, :-1]
    edges[1:, :] |= levels[1:, :] != levels[:-1, :]
    image[edges] = image[edges] * 0.65 + np.array([225, 220, 200]) * 0.35
    return np.clip(image, 0, 255).astype(np.uint8)


def main():
    out = Path(__file__).resolve().parent
    background = synthetic_heightmap_style()
    obstacles = [
        box(42, 40, 94, 78),
        box(102, 52, 132, 67),
        Polygon([(164, 54), (188, 63), (194, 86), (177, 101), (154, 87), (151, 68)]),
        Polygon([(250, 145), (267, 137), (279, 148), (274, 168), (257, 172), (246, 160)]),
    ]
    encounter = [
        {"name": "Spawn11", "kind": "spawn", "position": [28, 32, 0]},
        {"name": "Spawn21", "kind": "spawn", "position": [292, 208, 0]},
        {"name": "Control1", "kind": "control", "position": [160, 120, 0]},
    ]
    supremacy = [
        {"name": "Spawn_02_11", "kind": "spawn", "position": [28, 208, 0]},
        {"name": "Spawn_02_21", "kind": "spawn", "position": [292, 32, 0]},
        {"name": "Spawn_02_12", "kind": "spawn", "position": [56, 120, 0]},
        {"name": "Control1", "kind": "control", "position": [160, 120, 0]},
    ]
    options = dict(pixels_per_meter=1.0, obstacle_fill="#8d7864",
                   obstacle_outline="#352d27", obstacle_opacity=0.78,
                   obstacle_outline_width=1.0, min_obstacle_area=0.5, svg_detail=2)
    render_mode_minimap(str(out / "demo_minimap_encounter"), background,
                        (0, 0, 320, 240), obstacles, encounter, **options)
    render_mode_minimap(str(out / "demo_minimap_supremacy"), background,
                        (0, 0, 320, 240), obstacles, supremacy, **options)


if __name__ == "__main__":
    main()
