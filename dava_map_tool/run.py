#!/usr/bin/env python3
"""Точка входа: python run.py [папка_с_картой] [--include-hidden] [--include-lines] [--merge-background] [--minimap-ppm=2]
Если папка не указана — программа спросит её в консоли. Результат в папке карты (Blender: File > Import > glTF 2.0):
  <имя>_terrain.glb     - только рельеф
  <имя>_objects.glb     - только объекты + точки (без рельефа, для наложения на terrain)
  <имя>_full.glb        - ландшафт + все объекты + точки спавна/захвата
  <имя>_playzone.glb    - игровая зона (по MapBorder), ТОЛЬКО рельеф
  <имя>_minimap.png     - миникарта по высотам, размер = размеру ландшафта (1 пикс = 1 м, --minimap-ppm=N пикселей на метр)
  <имя>_dimensions.json - размеры карты (ландшафт) и игровой зоны, список точек
  <имя>_background.glb  - дальний фон (если есть; --merge-background кладёт его в objects)
  <имя>_report.txt      - отчёт"""
import os, sys, json, traceback
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)


def resolve(name):
    name = name.strip().strip('"').strip("'")
    for base in (os.getcwd(), HERE, os.path.dirname(HERE)):
        p = os.path.abspath(os.path.join(base, name))
        if os.path.isdir(p): return p
    return None


def main():
    try:
        import numpy  # noqa
    except ImportError:
        print('Нужен numpy:  pip install numpy'); return 2
    from convert import find_scenes, convert_scene, ConvertError
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    include_hidden = '--include-hidden' in sys.argv
    include_lines = '--include-lines' in sys.argv
    merge_background = '--merge-background' in sys.argv
    ppm = 1.0
    for a_ in sys.argv:
        if a_.startswith('--minimap-ppm='): ppm = float(a_.split('=', 1)[1])
    interactive = not args
    name = args[0] if args else input('Введите имя папки с файлами карты: ')
    folder = resolve(name)
    if not folder:
        print('Папка не найдена: %s (искал в текущей папке и рядом с программой)' % name); return 1
    pairs, sc2, scg = find_scenes(folder)
    if not pairs:
        print('В папке %s не найдена пара .sc2 + .scg (найдено sc2: %d, scg: %d).' % (folder, len(sc2), len(scg))); return 1
    code = 0
    for s, g in pairs:
        stem = os.path.splitext(os.path.basename(s))[0]
        out = os.path.join(folder, stem)
        print('Сцена: %s' % os.path.relpath(s, folder))
        try:
            rep = convert_scene(s, g, folder, out, include_hidden=include_hidden, include_lines=include_lines,
                                merge_background=merge_background, minimap_ppm=ppm)
        except ConvertError as e:
            print('  ОШИБКА: %s' % e); code = 1; continue
        except Exception:
            print('  ОШИБКА при конвертации:'); traceback.print_exc(); code = 1; continue
        lines = ['Сущностей в сцене: %d | точек спавна: %d | точек захвата: %d' % (rep['entities'], rep['spawn'], rep['control'])]
        for f in rep['files']:
            lines.append('Готово: %s (%s МБ) | экземпляров: %d | уникальных мешей: %d | вершин: %d | треугольников: %d | маркеров точек: %d' % (
                f['path'], f['size_mb'], f['instances'], f['unique_meshes'], f['vertices'], f['triangles'], f['points']))
        if 'minimap' in rep: lines.append('Миникарта: %s (%dx%d px)' % (rep['minimap']['path'], rep['minimap']['width_px'], rep['minimap']['height_px']))
        lines.append('рельеф: %s | пропущено: скрытых состояний %d, пустых узлов %d, линейных мешей %d, батчей LOD>0 %d | не найдено групп: %d | битых групп: %d' % (
            'да' if rep['terrain'] else 'нет', rep['hidden_skipped'], rep['empties_skipped'], rep['lines_skipped'],
            rep['lod_skipped'], rep['missing_groups'], rep['bad_groups']))
        d = rep['dimensions']
        if 'landscape' in d: lines.append('Ландшафт: %s x %s м (высота %s м)' % tuple(d['landscape']['size']))
        if 'playzone' in d:
            p = d['playzone']
            lines.append('Игровая зона: %s x %s м, x %s..%s, y %s..%s | источник: %s | объектов внутри: %d' % (
                p['size'][0], p['size'][1], p['min'][0], p['max'][0], p['min'][1], p['max'][1], p['source'], p['objects_inside']))
        lines.append('Размеры сохранены: ' + rep['dimensions_path'])
        lines += ['ПРЕДУПРЕЖДЕНИЕ: ' + w for w in rep['warnings'][:50]]
        print('\n'.join('  ' + l for l in lines))
        open(os.path.join(folder, stem + '_report.txt'), 'w', encoding='utf-8').write('\n'.join(lines) + '\n')
    if interactive and os.name == 'nt': input('Нажмите Enter для выхода...')
    return code


if __name__ == '__main__':
    sys.exit(main())
