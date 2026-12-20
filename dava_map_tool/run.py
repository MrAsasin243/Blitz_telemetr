#!/usr/bin/env python3
"""Recursive DAVA map converter + GLB-derived minimap generator.

This file replaces dava_map_tool/run.py. Existing convert.py and its binary
format readers remain unchanged; glb_minimap.py and minimap_vector.py are the
new post-processing stages.
"""

import argparse
import json
import math
import os
import shutil
import sys
import traceback
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def resolve_folder(value):
    value = os.path.expandvars(os.path.expanduser(str(value).strip().strip('"').strip("'")))
    candidates = [value] if os.path.isabs(value) else [
        os.path.join(os.getcwd(), value), os.path.join(HERE, value),
        os.path.join(os.path.dirname(HERE), value),
    ]
    for candidate in candidates:
        candidate = os.path.abspath(candidate)
        if os.path.isdir(candidate):
            return candidate
    return None


def choose_spawn_variants(points, requested_supremacy_group=None, requested_encounter_group=None):
    """Split spawn groups and keep Encounter/Supremacy capture markers separate.

    Legacy control points without a mode are treated as Encounter markers. A
    point is shared only when its source metadata explicitly says shared/both.
    """
    groups, encounter_controls, supremacy_controls, shared_controls = {}, [], [], []
    for point in points:
        if point.get("kind") == "control":
            mode = str(point.get("mode") or "encounter").lower()
            if mode in ("supremacy", "capture", "capturepoint"):
                supremacy_controls.append(point)
            elif mode in ("shared", "both"):
                shared_controls.append(point)
            else:
                encounter_controls.append(point)
        elif point.get("kind") == "spawn":
            key = point.get("mode")
            key = str(key) if key is not None else None
            groups.setdefault(key, []).append(point)

    untagged = groups.get(None, [])
    tagged = {key: value for key, value in groups.items() if key is not None and value}
    if requested_encounter_group is not None:
        requested = str(requested_encounter_group)
        if requested.lower() in ("default", "untagged", "none"):
            if not untagged:
                raise ValueError("Немаркированная группа SpawnXY не найдена")
            encounter, encounter_note = untagged, "default"
        elif requested in tagged:
            encounter, encounter_note = tagged[requested], requested
        else:
            raise ValueError("Группа встречного боя %r не найдена. Доступны: default, %s" %
                             (requested, ", ".join(sorted(tagged)) or "нет"))
    elif untagged:
        encounter, encounter_note = untagged, "default"
    elif groups:
        fallback = max(groups, key=lambda key: (len(groups[key]), key))
        encounter, encounter_note = groups[fallback], "fallback:%s" % fallback
    else:
        encounter, encounter_note = [], "missing"

    if requested_supremacy_group is not None:
        requested = str(requested_supremacy_group)
        if requested not in tagged:
            raise ValueError("Группа респавнов %r не найдена. Доступны: %s" %
                             (requested, ", ".join(sorted(tagged)) or "нет"))
        supremacy_id = requested
    else:
        supremacy_id = max(tagged, key=lambda key: (len(tagged[key]), key)) if tagged else None
    supremacy = tagged[supremacy_id] if supremacy_id is not None else encounter
    variants = {
        "encounter": encounter + encounter_controls + shared_controls,
        "supremacy": supremacy + supremacy_controls + shared_controls,
    }
    metadata = {
        "detected_groups": {("default" if key is None else str(key)): len(value) for key, value in groups.items()},
        "encounter_group": encounter_note,
        "supremacy_group": supremacy_id,
        "encounter_control_points": len(encounter_controls) + len(shared_controls),
        "supremacy_control_points": len(supremacy_controls) + len(shared_controls),
        "control_points": len(encounter_controls) + len(supremacy_controls) + len(shared_controls),
        "ambiguous_supremacy": len(tagged) > 1 and requested_supremacy_group is None,
    }
    return variants, metadata


def _save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(tmp, path)


def _find_heightmap(scene_folder, landscape):
    """Resolve the heightmap without searching outside this map's own folder.

    Older dimensions.json versions do not persist the hmap filename, so a
    deterministic in-folder fallback is required.
    """
    name = None
    if isinstance(landscape, dict):
        name = landscape.get("heightmap") or landscape.get("hmap")
    if name:
        candidate = os.path.join(scene_folder, str(name))
        if os.path.isfile(candidate):
            return candidate
        target = os.path.basename(str(name)).lower()
        for root, dirs, files in os.walk(scene_folder):
            dirs[:] = [d for d in dirs if d.lower() not in (".git", "__pycache__")]
            for filename in files:
                if filename.lower() == target:
                    return os.path.join(root, filename)

    candidates = []
    for root, dirs, files in os.walk(scene_folder):
        dirs[:] = [d for d in dirs if d.lower() not in (".git", "__pycache__")]
        for filename in files:
            if filename.lower().endswith(".heightmap"):
                path = os.path.join(root, filename)
                score = 10 if os.path.basename(root).lower() == "landscape" else 0
                if landscape and str(landscape.get("name", "")).lower() in filename.lower():
                    score += 20
                candidates.append((score, path))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (-item[0], item[1].lower()))
    # The converter normally has one Landscape heightmap. If there are multiple
    # equally ranked candidates, a deterministic first path is used and the
    # report will still record the actual selected source path.
    return candidates[0][1]


def _erase_legacy_spawn_markers(rgb, landscape_bounds, points):
    """Remove old red/green team diamonds from the fallback minimap background.

    This is only used when the actual heightmap is unavailable. The original
    converter baked markers into its legacy PNG; clearing those known marker
    footprints prevents stale team colors from leaking into the new neutral map.
    """
    import numpy as np
    image = np.asarray(rgb, dtype=np.uint8).copy()
    if image.ndim != 3 or image.shape[2] != 3:
        return image
    bx0, by0, bx1, by1 = map(float, landscape_bounds[:4])
    if bx1 <= bx0 or by1 <= by0:
        return image
    height, width = image.shape[:2]
    ppm = min(width / (bx1 - bx0), height / (by1 - by0))
    for point in points or []:
        if point.get("kind") != "spawn":
            continue
        position = point.get("position") or point.get("pos")
        if not isinstance(position, (list, tuple)) or len(position) < 2:
            continue
        x, y = float(position[0]), float(position[1])
        if not (bx0 <= x <= bx1 and by0 <= y <= by1):
            continue
        cx = int(round((x - bx0) * width / (bx1 - bx0)))
        cy = int(round((by1 - y) * height / (by1 - by0)))
        radius = max(4, int(round(8.0 * ppm)))
        outer = radius + max(3, int(round(3.0 * ppm)))
        left, right = max(0, cx-outer), min(width, cx+outer+1)
        top, bottom = max(0, cy-outer), min(height, cy+outer+1)
        yy, xx = np.mgrid[top:bottom, left:right]
        distance = np.abs(xx-cx) + np.abs(yy-cy)
        patch = image[top:bottom, left:right]
        ring = patch[(distance >= radius+2) & (distance <= outer)]
        if ring.size:
            replacement = np.median(ring, axis=0).astype(np.uint8)
        else:
            replacement = np.median(image.reshape(-1, 3), axis=0).astype(np.uint8)
        patch[distance <= radius+1] = replacement
    return image


def _make_heightmap_background(scene_folder, output_base, dimensions, bounds, ppm,
                               fallback_landscape_bounds=None):
    """Re-use the original heightmap renderer, with no spawn/control overlay."""
    from heightmap import load_heightmap
    from convert import render_minimap as render_heightmap
    from minimap import _crop_world, read_rgb_png

    landscape = dimensions.get("landscape") or {}
    mn, mx = landscape.get("min"), landscape.get("max")
    if mn and mx and len(mn) >= 3 and len(mx) >= 3:
        landscape_bounds = [float(mn[0]), float(mn[1]), float(mn[2]),
                            float(mx[0]), float(mx[1]), float(mx[2])]
    elif fallback_landscape_bounds is not None:
        landscape_bounds = [float(v) for v in fallback_landscape_bounds]
    else:
        raise ValueError("нет 3D bounds для подложки: dimensions.landscape и GLB Landscape пусты")
    hmap_path = _find_heightmap(scene_folder, landscape)
    warnings = []
    if hmap_path:
        hm = load_heightmap(hmap_path)
        # Bound the intermediate full-landscape render: a high --minimap-ppm
        # must not allocate an unbounded temporary image before final scaling.
        landscape_width = max(1.0, landscape_bounds[3] - landscape_bounds[0])
        landscape_height = max(1.0, landscape_bounds[4] - landscape_bounds[1])
        safe_ppm = min(float(ppm), 8192.0 / max(landscape_width, landscape_height),
                        math.sqrt(24_000_000.0 / (landscape_width * landscape_height)))
        # The existing brown hypsometric palette, hillshade and contour lines
        # are reused exactly; points are deliberately omitted at this stage.
        full = render_heightmap(hm, landscape_bounds, None, [], ppm=safe_ppm, contour_step=5.0)
        cropped, _ = _crop_world(full, [landscape_bounds[0], landscape_bounds[1],
                                        landscape_bounds[3], landscape_bounds[4]], bounds)
        return cropped, os.path.relpath(hmap_path, scene_folder), warnings

    legacy_path = output_base + "_minimap.png"
    if os.path.isfile(legacy_path):
        base = read_rgb_png(legacy_path)
        base = _erase_legacy_spawn_markers(base,
            [landscape_bounds[0], landscape_bounds[1], landscape_bounds[3], landscape_bounds[4]],
            (dimensions.get("points") or {}).get("list", []))
        cropped, _ = _crop_world(base, [landscape_bounds[0], landscape_bounds[1],
                                        landscape_bounds[3], landscape_bounds[4]], bounds)
        warnings.append("heightmap не найден; использован совместимый PNG, старые маркеры спавна по metadata очищены")
        return cropped, os.path.basename(legacy_path), warnings
    raise FileNotFoundError("не найден heightmap и отсутствует резервный _minimap.png")


def render_mode_minimaps(scene_path, output_base, dimensions=None, ppm=1.0,
                         requested_group=None, requested_encounter_group=None,
                         obstacle_fill="#8d7864", obstacle_outline="#352d27",
                         obstacle_opacity=0.78, obstacle_outline_width=1.0,
                         min_obstacle_area=0.5, include_hidden_obstacles=False):
    """Generate Encounter/Supremacy PNG+HTML Canvas from heightmap and GLB."""
    from glb_minimap import GLBExtraction, GLBError, extract_obstacles, choose_bounds
    from minimap_vector import prepare_minimap_scene, render_mode_minimap
    from shapely.geometry import box

    scene_folder = os.path.dirname(os.path.abspath(scene_path))
    dimensions_path = output_base + "_dimensions.json"
    warnings = []
    if os.path.isfile(dimensions_path):
        try:
            with open(dimensions_path, "r", encoding="utf-8") as handle:
                dimensions = json.load(handle)
            if not isinstance(dimensions, dict):
                raise ValueError("корень dimensions.json должен быть объектом")
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            dimensions = {}
            warnings.append("dimensions.json не прочитан (%s); пробуем восстановить bounds из GLB" % exc)
    else:
        dimensions = {}
        warnings.append("dimensions.json отсутствует; пробуем восстановить bounds из GLB, режимные точки будут пустыми")
    points = list((dimensions.get("points") or {}).get("list", []))

    # Prefer JSON playzone bounds; otherwise landscape bounds. GLB terrain bounds
    # are used only if both metadata sources are absent.
    raw_playzone = dimensions.get("playzone") or {}
    raw_landscape = dimensions.get("landscape") or {}
    known_bounds = None
    if raw_playzone.get("min") and raw_playzone.get("max"):
        known_bounds = (float(raw_playzone["min"][0]), float(raw_playzone["min"][1]),
                        float(raw_playzone["max"][0]), float(raw_playzone["max"][1]))
    elif raw_landscape.get("min") and raw_landscape.get("max"):
        known_bounds = (float(raw_landscape["min"][0]), float(raw_landscape["min"][1]),
                        float(raw_landscape["max"][0]), float(raw_landscape["max"][1]))

    full_glb = output_base + "_full.glb"
    extraction = GLBExtraction([], None, {}, [])
    timings = {}
    extract_started = time.perf_counter()
    if os.path.isfile(full_glb):
        try:
            extraction = extract_obstacles(full_glb, bounds=known_bounds,
                                            min_area=min_obstacle_area,
                                            include_hidden=include_hidden_obstacles)
            warnings.extend(extraction.warnings[:30])
            print("  GLB: узлов %d, треугольников %d, силуэтов %d" %
                  (extraction.stats.get("nodes", 0), extraction.stats.get("triangles", 0),
                   len(extraction.obstacles)))
        except (OSError, GLBError, ValueError) as exc:
            warnings.append("не удалось извлечь объекты из %s: %s" % (os.path.basename(full_glb), exc))
    else:
        warnings.append("*_full.glb не найден — препятствия не будут показаны")
    timings["glb_extract_seconds"] = round(time.perf_counter() - extract_started, 4)

    # JSON remains authoritative for existing spawn metadata; missing GLB
    # marker nodes (notably empty 1.sc2/2.sc2/3.sc2 nodes) are appended.
    known_points = {(str(p.get("name", "")), str(p.get("kind", ""))): p for p in points}
    for marker in getattr(extraction, "markers", []):
        key = (str(marker.get("name", "")), str(marker.get("kind", "")))
        if key not in known_points:
            point = {k: v for k, v in marker.items() if k in ("name", "kind", "mode", "label", "team", "slot", "position", "radius")}
            points.append(point)
            known_points[key] = point
    variants, spawn_meta = choose_spawn_variants(points, requested_group, requested_encounter_group)
    if not spawn_meta["detected_groups"]:
        warnings.append("не обнаружены точки появления")
    tagged_spawn_groups = [key for key in spawn_meta["detected_groups"] if key != "default"]
    if not tagged_spawn_groups:
        warnings.append("отдельная группа респаунов Supremacy не найдена; используются респауны Encounter")
    if spawn_meta["ambiguous_supremacy"]:
        tagged = [key for key in spawn_meta["detected_groups"] if key != "default"]
        warnings.append("режимная группа Supremacy неоднозначна (%s); выбрана %s. Укажите --supremacy-spawn-group явно" %
                        (", ".join(sorted(tagged)), spawn_meta["supremacy_group"]))
    supremacy_captures = [p for p in variants["supremacy"] if p.get("kind") == "control"]
    capture_labels = [str(p.get("label") or "") for p in supremacy_captures]
    if not supremacy_captures:
        warnings.append("не обнаружены точки захвата Supremacy; вымышленные координаты не добавлялись")
    elif len(supremacy_captures) != 3 or set(capture_labels) != {"1", "2", "3"}:
        warnings.append("для Supremacy нет полного уникального набора точек 1/2/3 (найдено: %s); координаты не подставлялись" % ", ".join(capture_labels))
    dimensions.setdefault("points", {})["list"] = points
    dimensions["points"]["spawn"] = sum(p.get("kind") == "spawn" for p in points)
    dimensions["points"]["control"] = sum(p.get("kind") == "control" for p in points)

    try:
        bounds, bounds_source = choose_bounds(dimensions, extraction)
    except GLBError as exc:
        return [], warnings + [str(exc)]
    if known_bounds is None:
        warnings.append("границы взяты из %s" % bounds_source)

    # A missing/incomplete dimensions.json can still be recovered from the
    # Landscape POSITION accessor in *_full.glb. DAVA axes are X/Y/Z while GLB
    # stores X/Z/-Y, so the extractor returns these values already converted.
    raw_landscape = dimensions.get("landscape") or {}
    lm, lx = raw_landscape.get("min"), raw_landscape.get("max")
    has_3d_landscape = bool(lm and lx and len(lm) >= 3 and len(lx) >= 3)
    if not has_3d_landscape and extraction.terrain_bounds_3d:
        b3 = extraction.terrain_bounds_3d
        raw_landscape = {"min": list(b3[:3]), "max": list(b3[3:]),
                         "size": [b3[3]-b3[0], b3[4]-b3[1], b3[5]-b3[2]],
                         "bounds_source": "GLB Landscape POSITION"}
        dimensions["landscape"] = raw_landscape
        warnings.append("3D bounds ландшафта восстановлены из GLB Landscape")
    # Ensure late fallback bounds also clip every obstacle silhouette.
    clip = box(*bounds)
    for obstacle in extraction.obstacles:
        obstacle.geometry = obstacle.geometry.intersection(clip)

    background_started = time.perf_counter()
    try:
        background, background_source, bg_warnings = _make_heightmap_background(
            scene_folder, output_base, dimensions, bounds, ppm,
            fallback_landscape_bounds=extraction.terrain_bounds_3d)
        warnings.extend(bg_warnings)
    except Exception as exc:
        return [], warnings + ["не удалось построить подложку по heightmap: %s" % exc]
    timings["heightmap_seconds"] = round(time.perf_counter() - background_started, 4)

    prepare_started = time.perf_counter()
    try:
        prepared_scene = prepare_minimap_scene(
            background, bounds, extraction.obstacles, pixels_per_meter=ppm,
            obstacle_fill=obstacle_fill, obstacle_outline=obstacle_outline,
            obstacle_opacity=obstacle_opacity, obstacle_outline_width=obstacle_outline_width,
            min_obstacle_area=min_obstacle_area)
    except Exception as exc:
        return [], warnings + ["не удалось подготовить общую геометрию миникарты: %s" % exc]
    timings["geometry_prepare_seconds"] = round(time.perf_counter() - prepare_started, 4)
    results = []
    minimap_meta = {}
    for mode in ("encounter", "supremacy"):
        prefix = output_base + "_minimap_" + mode
        render_started = time.perf_counter()
        info = render_mode_minimap(
            prefix, background, bounds, extraction.obstacles, variants[mode],
            pixels_per_meter=ppm, obstacle_fill=obstacle_fill,
            obstacle_outline=obstacle_outline, obstacle_opacity=obstacle_opacity,
            obstacle_outline_width=obstacle_outline_width,
            min_obstacle_area=min_obstacle_area, _prepared=prepared_scene)
        info["render_seconds"] = round(time.perf_counter() - render_started, 4)
        if mode == "supremacy" and info["capture_points"] < len(supremacy_captures):
            warnings.append("Supremacy: %d точек захвата находятся вне границ миникарты и не отображены" % (len(supremacy_captures) - info["capture_points"]))
        info["timings"] = dict(timings)
        info["mode"] = mode
        info["background_source"] = background_source
        info["obstacle_count"] = len(extraction.obstacles)
        info["spawn_points"] = sum(p.get("kind") == "spawn" for p in variants[mode])
        info["capture_points"] = sum(p.get("kind") == "control" for p in variants[mode])
        info["spawn_group"] = spawn_meta["encounter_group"] if mode == "encounter" else spawn_meta["supremacy_group"]
        minimap_meta[mode] = info
        results.append({"mode": mode, "path": info["png"], "html": info["html"],
                        "width_px": info["width_px"], "height_px": info["height_px"],
                        "render_seconds": info["render_seconds"], "timings": info["timings"]})

    # Preserve the legacy PNG path for scripts depending on the old filename.
    shutil.copyfile(output_base + "_minimap_encounter.png", output_base + "_minimap.png")
    dimensions["minimaps"] = minimap_meta
    dimensions["minimap_spawn_groups"] = spawn_meta
    dimensions["minimap_obstacles"] = extraction.stats
    dimensions["minimap_timings"] = timings
    dimensions["minimap_bounds_source"] = bounds_source
    dimensions["minimap"] = dict(minimap_meta["encounter"])
    dimensions["minimap"]["file"] = os.path.basename(output_base + "_minimap.png")
    dimensions["minimap"]["legacy_alias_of"] = "encounter"
    _save_json(dimensions_path, dimensions)
    return results, warnings


def write_report(output_base, rep, minimaps, warnings):
    lines = ["Сущностей в сцене: %d | точек спавна: %d | точек захвата: %d" %
             (rep.get("entities", 0), rep.get("spawn", 0), rep.get("control", 0))]
    for item in rep.get("files", []):
        lines.append("GLB: %s (%s МБ) | экземпляров: %d | мешей: %d | вершин: %d | треугольников: %d" %
                     (item.get("path"), item.get("size_mb"), item.get("instances"), item.get("unique_meshes"),
                      item.get("vertices"), item.get("triangles")))
    for item in minimaps:
        lines.append("Миникарта %s: PNG %s; HTML Canvas %s (%dx%d px)" %
                     (item["mode"], item["path"], item.get("html"), item["width_px"], item["height_px"]))
    lines.append("Респауны: серые маркеры; точки захвата: круги с номерами")
    timing_info = rep.get("timings", {})
    if timing_info:
        lines.append("Время конвертации: %.3f с" % timing_info.get("conversion_seconds", 0.0))
    for item in minimaps:
        lines.append("Время %s: рендер %.3f с" % (item["mode"], item.get("render_seconds", 0.0)))
    if minimaps and minimaps[0].get("timings"):
        stage_times = minimaps[0]["timings"]
        lines.append("Этапы миникарты: " + ", ".join("%s=%.3f с" % (k, v) for k, v in stage_times.items()))
    lines.append("Размеры: " + str(rep.get("dimensions_path", output_base + "_dimensions.json")))
    lines.extend("ПРЕДУПРЕЖДЕНИЕ: " + str(w) for w in rep.get("warnings", [])[:50])
    lines.extend("ПРЕДУПРЕЖДЕНИЕ: " + str(w) for w in warnings[:50])
    report_path = output_base + "_report.txt"
    with open(report_path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return report_path


def main(argv=None):
    parser = argparse.ArgumentParser(description="Рекурсивная конвертация WoT Blitz в GLB и миникарты PNG/HTML Canvas")
    parser.add_argument("folder", nargs="?", help="Корневая папка с .sc2/.scg; поиск рекурсивный")
    parser.add_argument("--include-hidden", action="store_true", help="Экспортировать скрытые состояния объектов")
    parser.add_argument("--include-hidden-obstacles", action="store_true", help="Показывать скрытые состояния из уже созданного GLB")
    parser.add_argument("--include-lines", action="store_true", help="Экспортировать линейные меши MapBorder")
    parser.add_argument("--merge-background", action="store_true", help="Объединить фон с objects.glb")
    parser.add_argument("--minimap-ppm", type=float, default=1.0, help="Пикселей на метр (по умолчанию 1)")
    parser.add_argument("--encounter-spawn-group", default=None, help="Группа Encounter: default или ID")
    parser.add_argument("--supremacy-spawn-group", default=None, help="Группа Supremacy: ID")
    parser.add_argument("--obstacle-fill", default="#8d7864", help="Цвет заливки препятствий (#RRGGBB)")
    parser.add_argument("--obstacle-outline", default="#352d27", help="Цвет контура препятствий (#RRGGBB)")
    parser.add_argument("--obstacle-opacity", type=float, default=0.78, help="Прозрачность заливки 0..1")
    parser.add_argument("--obstacle-outline-width", type=float, default=1.0, help="Толщина контура в пикселях")
    parser.add_argument("--min-obstacle-area", type=float, default=0.5, help="Минимальная площадь силуэта, м²")
    args = parser.parse_args(argv)

    if not math.isfinite(args.minimap_ppm) or args.minimap_ppm <= 0 or args.minimap_ppm > 20:
        parser.error("--minimap-ppm должен быть конечным числом в диапазоне (0, 20]")
    if not math.isfinite(args.obstacle_opacity) or not 0 <= args.obstacle_opacity <= 1:
        parser.error("--obstacle-opacity должен быть конечным числом в диапазоне 0..1")
    if (not math.isfinite(args.obstacle_outline_width) or args.obstacle_outline_width < 0 or
            not math.isfinite(args.min_obstacle_area) or args.min_obstacle_area < 0):
        parser.error("ширина контура и min area должны быть конечными неотрицательными числами")

    try:
        import numpy  # noqa: F401
        import shapely  # noqa: F401
        import PIL  # noqa: F401
    except ImportError as exc:
        print("Не хватает зависимости %s. Установите: pip install -r requirements.txt" % exc.name)
        return 2

    from convert import find_scenes, convert_scene, ConvertError

    interactive = args.folder is None
    folder_name = args.folder if args.folder is not None else input("Введите корневую папку с картами: ")
    root = resolve_folder(folder_name)
    if not root:
        print("Папка не найдена: %s" % folder_name)
        return 1
    pairs, sc2_files, scg_files = find_scenes(root)
    if not pairs:
        print("В %s не найдены пары .sc2 + .scg (sc2: %d, scg: %d)." % (root, len(sc2_files), len(scg_files)))
        return 1

    print("Корневая папка: %s" % root)
    print("Найдено пар карт: %d" % len(pairs))
    code = 0
    for index, (sc2_path, scg_path) in enumerate(pairs, 1):
        scene_folder = os.path.dirname(os.path.abspath(sc2_path))
        stem = os.path.splitext(os.path.basename(sc2_path))[0]
        output_base = os.path.join(scene_folder, stem)
        print("\n[%d/%d] Карта: %s" % (index, len(pairs), os.path.relpath(sc2_path, root)))
        try:
            conversion_started = time.perf_counter()
            rep = convert_scene(
                sc2_path, scg_path, scene_folder, output_base,
                include_hidden=(args.include_hidden or args.include_hidden_obstacles),
                include_lines=args.include_lines, merge_background=args.merge_background,
                minimap_ppm=args.minimap_ppm)
            rep.setdefault("timings", {})["conversion_seconds"] = round(time.perf_counter() - conversion_started, 4)
            minimaps, warnings = render_mode_minimaps(
                sc2_path, output_base, rep.get("dimensions", {}), args.minimap_ppm,
                requested_group=args.supremacy_spawn_group,
                requested_encounter_group=args.encounter_spawn_group,
                obstacle_fill=args.obstacle_fill, obstacle_outline=args.obstacle_outline,
                obstacle_opacity=args.obstacle_opacity,
                obstacle_outline_width=args.obstacle_outline_width,
                min_obstacle_area=args.min_obstacle_area,
                include_hidden_obstacles=(args.include_hidden or args.include_hidden_obstacles))
            report_path = write_report(output_base, rep, minimaps, warnings)
            for item in minimaps:
                print("  %s: PNG %s | HTML %s (%dx%d)" %
                      (item["mode"], item["path"], item["html"], item["width_px"], item["height_px"]))
            print("  Отчёт: %s" % report_path)
            for warning in warnings:
                print("  ПРЕДУПРЕЖДЕНИЕ: %s" % warning)
        except ConvertError as exc:
            print("  ОШИБКА конвертации: %s" % exc)
            code = 1
        except Exception:
            print("  ОШИБКА при обработке карты:")
            traceback.print_exc()
            code = 1

    if interactive and os.name == "nt":
        input("Нажмите Enter для выхода...")
    return code


if __name__ == "__main__":
    sys.exit(main())
