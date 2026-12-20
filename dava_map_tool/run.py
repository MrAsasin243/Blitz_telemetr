#!/usr/bin/env python3
"""Recursive WoT Blitz map converter entry point.

Examples:
    python run.py "D:/Games/World of Tanks Blitz/Data/3d/maps"
    python run.py ./maps --minimap-ppm=1.5
    python run.py ./maps --supremacy-spawn-group=02

All GLB, minimap, dimensions and report files are written beside each source
SC2/SCG map pair, not into the selected root folder.
"""

import argparse
import json
import os
import shutil
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def resolve_folder(value):
    value = os.path.expandvars(os.path.expanduser(str(value).strip().strip('"').strip("'")))
    candidates = [value] if os.path.isabs(value) else [
        os.path.join(os.getcwd(), value),
        os.path.join(HERE, value),
        os.path.join(os.path.dirname(HERE), value),
    ]
    for candidate in candidates:
        candidate = os.path.abspath(candidate)
        if os.path.isdir(candidate):
            return candidate
    return None


def choose_spawn_variants(points, requested_supremacy_group=None, requested_encounter_group=None):
    """The SC2 naming convention has an untagged spawn set and optional tagged sets.

    Untagged SpawnXY points are used for Encounter. Tagged Spawn_<mode>_XY sets
    are alternatives; the largest tagged set is selected for Supremacy by default.
    The selection is recorded in dimensions.json and can be overridden explicitly.
    """
    groups = {}
    controls = []
    for point in points:
        if point.get("kind") == "control":
            controls.append(point)
        elif point.get("kind") == "spawn":
            key = point.get("mode")
            if key is not None:
                key = str(key)
            groups.setdefault(key, []).append(point)

    untagged = groups.get(None, [])
    tagged = {key: value for key, value in groups.items() if key is not None and value}
    selection_note = "untagged spawn group"

    if requested_encounter_group is not None:
        requested = str(requested_encounter_group)
        if requested.lower() in ("default", "untagged", "none"):
            if not untagged:
                raise ValueError("Немаркированная группа SpawnXY не найдена")
            encounter_spawns = untagged
            selection_note = "untagged spawn group"
        elif requested in tagged:
            encounter_spawns = tagged[requested]
            selection_note = "explicit group %s" % requested
        else:
            available = ", ".join(sorted(tagged)) or "нет"
            raise ValueError("Группа встречного боя %r не найдена. Доступны: default, %s" % (requested, available))
    elif not untagged and groups:
        # Some scene revisions tag every spawn group. Use the most populated set
        # for Encounter as a safe fallback, but surface the choice in metadata.
        fallback_key = max(groups, key=lambda key: len(groups[key]))
        encounter_spawns = groups[fallback_key]
        selection_note = "fallback: largest available group %s" % fallback_key
    else:
        encounter_spawns = untagged

    selected_supremacy = None
    if requested_supremacy_group is not None:
        requested = str(requested_supremacy_group)
        if requested not in tagged:
            available = ", ".join(sorted(tagged)) or "нет"
            raise ValueError("Группа респавнов %r не найдена. Доступны: %s" % (requested, available))
        selected_supremacy = requested
    elif tagged:
        # If several tagged alternatives exist, prefer the set with most points.
        selected_supremacy = max(tagged, key=lambda key: (len(tagged[key]), key))

    if selected_supremacy is None:
        supremacy_spawns = encounter_spawns
        supremacy_note = "отдельная tagged-группа не найдена; используется Encounter-набор"
    else:
        supremacy_spawns = tagged[selected_supremacy]
        supremacy_note = "выбрана tagged-группа %s" % selected_supremacy

    return {
        "encounter": encounter_spawns + controls,
        "supremacy": supremacy_spawns + controls,
    }, {
        "detected_groups": {("default" if key is None else str(key)): len(value) for key, value in groups.items()},
        "encounter_group": selection_note,
        "supremacy_group": selected_supremacy,
        "selection_note": supremacy_note,
        "control_points": len(controls),
    }


def _read_world_bounds(dimensions):
    landscape = dimensions.get("landscape")
    if not landscape:
        raise ValueError("dimensions.json не содержит landscape")
    mn = landscape.get("min")
    mx = landscape.get("max")
    if not mn or not mx or len(mn) < 2 or len(mx) < 2:
        raise ValueError("В dimensions.json отсутствуют координаты landscape min/max")
    landscape_bbox = [float(mn[0]), float(mn[1]), float(mx[0]), float(mx[1])]

    playzone = dimensions.get("playzone")
    if playzone and playzone.get("min") and playzone.get("max"):
        zone = [float(playzone["min"][0]), float(playzone["min"][1]),
                float(playzone["max"][0]), float(playzone["max"][1])]
    else:
        zone = landscape_bbox[:]
    return landscape_bbox, zone


def _save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def render_mode_minimaps(scene_path, output_base, dimensions, ppm, requested_group=None, requested_encounter_group=None):
    """Post-process converter output into the two requested game-mode minimaps."""
    from minimap import find_colormap, load_colormap, read_rgb_png, render_minimap, write_png

    scene_folder = os.path.dirname(os.path.abspath(scene_path))
    stem = os.path.splitext(os.path.basename(scene_path))[0]
    dimensions_path = output_base + "_dimensions.json"
    if not os.path.isfile(dimensions_path):
        return [], ["dimensions.json не создан — миникарты не обновлены"]

    with open(dimensions_path, "r", encoding="utf-8") as f:
        dimensions = json.load(f)
    try:
        landscape_bbox, zone = _read_world_bounds(dimensions)
    except ValueError as exc:
        return [], [str(exc)]
    points = dimensions.get("points", {}).get("list", [])
    variants, spawn_meta = choose_spawn_variants(points, requested_group, requested_encounter_group)
    detected_tagged = [key for key in spawn_meta["detected_groups"] if key != "default"]
    if not detected_tagged:
        warnings = ["не обнаружено отдельных Spawn_<ID>_... групп; обе версии будут использовать один набор респавнов"]
    elif len(detected_tagged) > 1 and requested_group is None:
        warnings = ["найдено несколько режимных групп (%s); для превосходства автоматически выбрана %s. При необходимости укажите --supremacy-spawn-group" %
                    (", ".join(sorted(detected_tagged)), spawn_meta["supremacy_group"])]
    else:
        warnings = []

    texture_path = find_colormap(scene_folder, stem)
    source = None
    source_name = None
    if texture_path:
        try:
            source = load_colormap(texture_path)
            source_name = os.path.relpath(texture_path, scene_folder)
            print("  подложка миникарты: %s (%dx%d)" % (source_name, source.shape[1], source.shape[0]))
        except Exception as exc:
            warnings.append("не удалось прочитать colormap %s: %s" % (texture_path, exc))

    if source is None:
        legacy_path = output_base + "_minimap.png"
        if os.path.isfile(legacy_path):
            try:
                source = read_rgb_png(legacy_path)
                source_name = "heightmap fallback: " + os.path.basename(legacy_path)
                print("  подложка миникарты: резервный рендер heightmap")
            except Exception as exc:
                warnings.append("не удалось прочитать резервную миникарту: %s" % exc)

    if source is None:
        warnings.append("не найдена игровая colormap и отсутствует PNG по heightmap")
        return [], warnings

    results = []
    minimap_meta = {}
    for mode in ("encounter", "supremacy"):
        path = output_base + "_minimap_%s.png" % mode
        image, info = render_minimap(source, landscape_bbox, zone, variants[mode], pixels_per_meter=ppm)
        write_png(path, image)
        mode_meta = {
            "file": os.path.basename(path),
            "size_px": info["size_px"],
            "pixels_per_meter": info["pixels_per_meter"],
            "source": source_name,
            "spawn_points": sum(1 for p in variants[mode] if p.get("kind") == "spawn"),
            "capture_points": sum(1 for p in variants[mode] if p.get("kind") == "control"),
            "spawn_group": spawn_meta["encounter_group"] if mode == "encounter" else spawn_meta["supremacy_group"],
            "world_bounds": info["world_bounds"],
        }
        minimap_meta[mode] = mode_meta
        results.append({"mode": mode, "path": path, "width_px": info["size_px"][0], "height_px": info["size_px"][1]})

    # Keep the old filename usable by existing downstream scripts: it is now
    # an alias of Encounter, rather than the mixed-mode legacy image.
    shutil.copyfile(output_base + "_minimap_encounter.png", output_base + "_minimap.png")
    dimensions["minimaps"] = minimap_meta
    dimensions["minimap_spawn_groups"] = spawn_meta
    dimensions["minimap"] = dict(minimap_meta["encounter"])
    dimensions["minimap"]["file"] = os.path.basename(output_base + "_minimap.png")
    dimensions["minimap"]["legacy_alias_of"] = "encounter"
    _save_json(dimensions_path, dimensions)
    return results, warnings


def write_report(output_base, rep, minimaps, warnings):
    lines = [
        "Сущностей в сцене: %d | точек спавна: %d | точек захвата: %d" %
        (rep.get("entities", 0), rep.get("spawn", 0), rep.get("control", 0))
    ]
    for item in rep.get("files", []):
        lines.append("Готово: %s (%s МБ) | экземпляров: %d | уникальных мешей: %d | вершин: %d | треугольников: %d" %
                     (item.get("path"), item.get("size_mb"), item.get("instances"), item.get("unique_meshes"),
                      item.get("vertices"), item.get("triangles")))
    for item in minimaps:
        lines.append("Миникарта %s: %s (%dx%d px)" %
                     (item["mode"], item["path"], item["width_px"], item["height_px"]))
    lines.append("Респауны на обеих миникартах: серые маркеры")
    lines.append("рельеф: %s | пропущено: скрытых состояний %d, пустых узлов %d, линейных мешей %d, батчей LOD>0 %d | не найдено групп: %d | битых групп: %d" %
                 ("да" if rep.get("terrain") else "нет", rep.get("hidden_skipped", 0), rep.get("empties_skipped", 0),
                  rep.get("lines_skipped", 0), rep.get("lod_skipped", 0), rep.get("missing_groups", 0), rep.get("bad_groups", 0)))
    lines.append("Размеры: " + str(rep.get("dimensions_path", output_base + "_dimensions.json")))
    lines.extend("ПРЕДУПРЕЖДЕНИЕ: " + str(w) for w in rep.get("warnings", [])[:50])
    lines.extend("ПРЕДУПРЕЖДЕНИЕ: " + str(w) for w in warnings[:50])
    report_path = output_base + "_report.txt"
    with open(report_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return report_path


def main(argv=None):
    parser = argparse.ArgumentParser(description="Рекурсивная конвертация карт WoT Blitz в GLB и игровые миникарты")
    parser.add_argument("folder", nargs="?", help="Корневая папка с картами (поиск .sc2/.scg рекурсивный)")
    parser.add_argument("--include-hidden", action="store_true", help="Экспортировать скрытые состояния объектов")
    parser.add_argument("--include-lines", action="store_true", help="Экспортировать линейные меши MapBorder")
    parser.add_argument("--merge-background", action="store_true", help="Объединить фон с objects.glb")
    parser.add_argument("--minimap-ppm", type=float, default=1.0, help="Разрешение миникарты в пикселях на метр (по умолчанию: 1)")
    parser.add_argument("--encounter-spawn-group", default=None,
                        help="Явно выбрать группу для встречного боя: default или числовой ID")
    parser.add_argument("--supremacy-spawn-group", default=None,
                        help="Явно выбрать числовую группу Spawn_<ID>_.. для режима превосходства")
    args = parser.parse_args(argv)

    try:
        import numpy  # noqa: F401
    except ImportError:
        print("Нужен numpy: pip install numpy")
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
    print("Результаты каждой карты будут сохранены рядом с её .sc2/.scg.")

    code = 0
    for index, (sc2_path, scg_path) in enumerate(pairs, 1):
        scene_folder = os.path.dirname(os.path.abspath(sc2_path))
        stem = os.path.splitext(os.path.basename(sc2_path))[0]
        output_base = os.path.join(scene_folder, stem)
        print("\n[%d/%d] Карта: %s" % (index, len(pairs), os.path.relpath(sc2_path, root)))
        try:
            rep = convert_scene(
                sc2_path,
                scg_path,
                scene_folder,  # hmap fallback search is scoped to this map only
                output_base,
                include_hidden=args.include_hidden,
                include_lines=args.include_lines,
                merge_background=args.merge_background,
                minimap_ppm=args.minimap_ppm,
            )
            minimaps, warnings = render_mode_minimaps(
                sc2_path, output_base, rep.get("dimensions", {}), args.minimap_ppm,
                requested_group=args.supremacy_spawn_group,
                requested_encounter_group=args.encounter_spawn_group,
            )
            report_path = write_report(output_base, rep, minimaps, warnings)
            for item in minimaps:
                print("  Миникарта %s: %s (%dx%d)" %
                      (item["mode"], item["path"], item["width_px"], item["height_px"]))
            print("  Отчёт: %s" % report_path)
            for warning in warnings:
                print("  ПРЕДУПРЕЖДЕНИЕ: %s" % warning)
        except ConvertError as exc:
            print("  ОШИБКА конвертации: %s" % exc)
            code = 1
        except ValueError as exc:
            print("  ОШИБКА параметров/мини-карты: %s" % exc)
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
