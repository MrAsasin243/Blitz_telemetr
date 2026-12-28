"""Экспорт всех карт из папки Maps.

  python batch.py "...\\Data\\3d\\Maps" -o out [--maps-yaml maps.yaml]

Для каждой карты в out/<карта>/: <карта>.glb, *_encounter.glb, *_supremacy.glb, pass/ и log.txt.
Готовое пропускается (--force переделывает). Ошибка на одной карте не останавливает остальные.
"""
import argparse, os, subprocess, sys

from schema import load, survey

HERE = os.path.dirname(os.path.abspath(__file__))


def find_maps(folder):
    for name in sorted(os.listdir(folder)):
        base = os.path.join(folder, name, name + '.sc2')
        if not name.startswith('00_') and (os.path.isfile(base) or os.path.isfile(base + '.dvpl')):
            yield name


def yaml_tags(path):
    """Папка карты -> главная метка режима из maps.yaml (поле tags)."""
    if not path:
        return {}
    import yaml
    with open(path, encoding='utf-8') as f:
        maps = yaml.safe_load(f)['maps']
    tags = {}
    for m in maps.values():                        # на папку бывает несколько записей: берём первую (основную)
        if m.get('tags') and m.get('localName'):
            tags.setdefault(m['localName'].split('/')[0], str(m['tags']).split(',')[0].strip())
    return tags


def run(log, script, *args):
    log.write('\n$ %s %s\n' % (script, ' '.join(args)))
    log.flush()
    env = dict(os.environ, PYTHONIOENCODING='utf-8')
    return subprocess.run([sys.executable, os.path.join(HERE, script), *args],
                          stdout=log, stderr=subprocess.STDOUT, env=env).returncode == 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('maps'); ap.add_argument('-o', '--out', required=True)
    ap.add_argument('--maps-yaml')
    ap.add_argument('--global-dir')
    ap.add_argument('--objects', help='Data/3d/Objects, по умолчанию рядом с Maps')
    ap.add_argument('--only', help='только карты, в имени которых есть эта строка')
    ap.add_argument('--max-tex', default='1024')
    ap.add_argument('--grass', default='0.12')
    ap.add_argument('--no-modes', action='store_true')
    ap.add_argument('--no-pass', action='store_true')
    ap.add_argument('--no-schema', action='store_true')
    ap.add_argument('--redo-missing', action='store_true', help='переделать карты, где не хватило текстур')
    ap.add_argument('--force', action='store_true')
    a = ap.parse_args()

    tags = yaml_tags(a.maps_yaml)
    names = [n for n in find_maps(a.maps) if not a.only or a.only in n]
    if not names:
        raise SystemExit('в %s не найдено карт (нужны папки вида имя/имя.sc2)' % a.maps)
    report = []
    for i, name in enumerate(names, 1):
        print('[%d/%d] %s' % (i, len(names), name), flush=True)
        folder = os.path.join(a.maps, name)
        sc2 = os.path.join(folder, name + '.sc2')
        out = os.path.join(a.out, name)
        os.makedirs(out, exist_ok=True)
        glb = os.path.join(out, name + '.glb')
        errors = []
        with open(os.path.join(out, 'log.txt'), 'w', encoding='utf-8') as log:
            redo = a.redo_missing and os.path.isfile(glb[:-4] + '_missing.txt')
            if a.force or redo or not os.path.isfile(glb):
                part = os.path.join(out, name + '.part.glb')       # недописанный файл не считается готовым
                extra = ['--global-dir', a.global_dir] if a.global_dir else []
                if run(log, 'textured.py', folder, '-o', part, '--max-tex', a.max_tex, '--grass', a.grass, *extra):
                    os.replace(part, glb)
                    missing = part[:-4] + '_missing.txt'
                    if os.path.isfile(missing):
                        os.replace(missing, glb[:-4] + '_missing.txt')
                        errors.append('не все текстуры')
                else:
                    errors.append('экспорт')
            zone, has_land = None, True
            try:
                labels, every, has_land = survey(load(folder)[0])
                zone = tags.get(name)
                if zone not in (labels or every):
                    zone = labels[0] if labels else None          # обычно md1, rd0 и т.п.
            except Exception as ex:
                log.write('чтение сцены: %r\n' % ex)
            log.write('\nзона: %s\n' % zone)
            z = zone or 'none'
            if not has_land:
                errors = [e for e in errors if e != 'экспорт'] + ['нет ландшафта (служебная сцена)']
            else:
                if not a.no_modes and os.path.isfile(glb):
                    objects = a.objects or os.path.join(os.path.abspath(a.maps), '..', 'Objects')
                    if not run(log, 'modes.py', glb, sc2, '-o', out, '--zone', z, '--objects', objects):
                        errors.append('режимы')
                if not a.no_schema:
                    if not run(log, 'schema.py', folder, '-o', os.path.join(out, 'schema'), '--zone', 'all'):
                        errors.append('схема')
                if not a.no_pass and (a.force or not os.path.isfile(os.path.join(out, 'pass', 'passability.png'))):
                    if not run(log, 'passability.py', folder, '-o', os.path.join(out, 'pass'), '--variant', z):
                        errors.append('проходимость')
        report.append('%-32s зона %-5s %s' % (name, zone, 'ОШИБКИ: ' + ', '.join(errors) if errors else 'ок'))
        print('      ' + report[-1].split(None, 1)[1], flush=True)

    path = os.path.join(a.out, 'report.txt')
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(report) + '\n')
    print('отчёт:', path)


if __name__ == '__main__':
    main()
