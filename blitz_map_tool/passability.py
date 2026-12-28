"""Коллизии и зоны проезда карты Blitz.

  python passability.py ПАПКА_КАРТЫ -o out_dir [--variant rd0] [--max-slope 35] [--max-water 1.5]

Пороги уклона и глубины - предположения, в клиентских файлах карты они не найдены.
"""
import argparse, collections, json, os, re, struct
import numpy as np
from PIL import Image
from scipy.ndimage import binary_closing, binary_fill_holes

from davaka2 import load_root
from polygongroup import load_scg
from heightmap import load_heightmap
from convert import locate_root, trs, ZUP_TO_YUP, STATE_RE
from textured import read, key, TexturedGlb

# смысл CollisionType выведен по именам объектов на Рудниках
KINDS = {3: 'destructible', 4: 'destructible', 5: 'falling', 6: 'solid', 7: 'invisible_wall', 8: 'tree'}
# классы сетки: номер -> (имя, цвет). Больший номер перекрывает меньший
CLASSES = [('drivable', (90, 150, 70)), ('shallow_water', (100, 190, 210)), ('destructible', (235, 170, 40)), ('steep', (150, 110, 80)),
           ('blocked', (190, 40, 40)), ('deep_water', (40, 90, 190)), ('out_of_zone', (45, 45, 45))]
N = 1024


def export(map_dir, out, variant='rd0', max_slope=35.0, max_water=1.5):
    name = os.path.basename(os.path.normpath(map_dir))
    base = os.path.join(map_dir, name)
    buf = read(base + '.sc2')
    root = load_root(buf, locate_root(buf)[1])[0]
    scg = base + '.scg'
    if not os.path.isfile(scg):
        import tempfile
        t = tempfile.NamedTemporaryFile(delete=False); t.write(read(scg)); t.close(); scg = t.name
    groups = {g.id: g for g in load_scg(scg)}
    objects, paths, borders, land, water = [], [], {}, [], []

    def walk(node, parent, inherited):
        comps = {c.get('comp.typename'): c for c in (node.get('components') or {}).values() if isinstance(c, dict)}
        labels = (comps.get('LabelComponent') or {}).get('lc.labels')
        if variant != 'none' and labels and variant not in labels:
            return
        nm = str(node.get('name'))
        if STATE_RE.search(nm):                      # разрушенные состояния
            return
        t = comps.get('TransformComponent') or {}
        world = parent
        if 'tc.localTranslation' in t:
            world = parent @ trs(list(t['tc.localTranslation']), list(t['tc.localRotation']), list(t['tc.localScale']))
        col = comps.get('CollisionTypeComponent') or inherited
        if 'MapBorderComponent' in comps:
            for key_ in labels or [nm.split('_')[-1]]:          # MapBorder1 помечен md1, поэтому по метке
                borders[key_] = struct.unpack('<4f', comps['MapBorderComponent']['mbc.rect'])
        rc = comps.get('RenderComponent')
        if rc:
            o = rc['rc.renderObj']
            kind = o.get('##name')
            if kind == 'Landscape':
                land.append((np.frombuffer(o['bbox'], '<f4').astype(float), o['hmap']))
            elif kind != 'MapBorderRenderObject':
                tris = []
                for i in range(o.get('ro.batchCount', 0)):
                    b = (o.get('ro.batches') or {}).get('%04d' % i)
                    g = b and groups.get(key(b['rb.datasource']))
                    if g is None or g.prim_type != 1 or o.get('rb%d.lodIndex' % i, -1) not in (0, -1):
                        continue
                    P = g.get('pos') @ world[:3, :3].T + world[:3, 3]
                    tris.append(P[g.indices.reshape(-1, 3)])
                if tris:
                    tris = np.concatenate(tris)
                    code = col.get('CollisionType') if col else None
                    if code == 9:
                        water.append(float(np.median(tris[..., 2])))
                    elif code in KINDS:
                        low = nm.lower()
                        objects.append(dict(name=nm, kind=KINDS[code], code=code, health=col.get('Health'),
                                            tris=tris, origin=world[:3, 3], bush=low.startswith('bush')))
        for ch in node.get('#hierarchy') or []:
            walk(ch, world, col)

    for n in root['#hierarchy']:
        walk(n, np.eye(4), None)

    def bot_paths(node):
        for c in (node.get('components') or {}).values():
            if isinstance(c, dict) and c.get('comp.typename') == 'PathComponent':
                paths.append([c['waypoint_%d' % i]['position'][:2] for i in range(c['waypointCount'])])
        for ch in node.get('#hierarchy') or []:
            bot_paths(ch)

    for n in root['#hierarchy']:
        bot_paths(n)

    if not land:
        print('в сцене нет ландшафта - пропуск')
        return
    # ---------- рельеф
    bb, hmap = land[0]
    x0, y0, z0, x1, y1, z1 = bb
    cell = (x1 - x0) / N
    hpath = os.path.join(map_dir, hmap)
    if not os.path.isfile(hpath):                    # в игре лежит .heightmap.dvpl
        import tempfile
        t = tempfile.NamedTemporaryFile(delete=False); t.write(read(hpath)); t.close(); hpath = t.name
    hm = load_heightmap(hpath)
    H = np.asarray(Image.fromarray((z0 + hm.astype(np.float32) / 65535 * (z1 - z0)).astype(np.float32)).resize((N, N), Image.BILINEAR))
    gy, gx = np.gradient(H, cell)
    slope = np.degrees(np.arctan(np.hypot(gx, gy)))
    grid = np.zeros((N, N), np.uint8)                # строка 0 = минимальный Y
    grid[slope > max_slope] = 3

    # ---------- объекты: точки на поверхности в полосе высот корпуса танка
    rng = np.random.default_rng(1)

    def footprint(obj):
        tr = obj['tris']
        if obj['kind'] == 'tree':                    # мешает только ствол
            a, r = np.meshgrid(np.linspace(0, 2 * np.pi, 16), np.linspace(0, 0.5, 4))
            pts = obj['origin'][:2] + np.stack([r * np.cos(a), r * np.sin(a)], -1).reshape(-1, 2)
        else:
            area = np.linalg.norm(np.cross(tr[:, 1] - tr[:, 0], tr[:, 2] - tr[:, 0]), axis=1) / 2
            k = np.repeat(np.arange(len(tr)), np.ceil(area * 20).astype(int) + 8)
            u, v = rng.random((2, len(k)))
            flip = u + v > 1
            u[flip], v[flip] = 1 - u[flip], 1 - v[flip]
            p = tr[k, 0] + (tr[k, 1] - tr[k, 0]) * u[:, None] + (tr[k, 2] - tr[k, 0]) * v[:, None]
            c = np.clip(((p[:, :2] - (x0, y0)) / cell).astype(int), 0, N - 1)
            above = p[:, 2] - H[c[:, 1], c[:, 0]]
            pts = p[(above > 0.2) & (above < 3.0), :2]
        c = ((pts - (x0, y0)) / cell).astype(int)
        return c[((c >= 0) & (c < N)).all(1)]

    for o in objects:
        if o['bush']:                                # кусты проезжаются
            continue
        c = footprint(o)
        cls = 4 if o['kind'] in ('solid', 'invisible_wall') else 2
        if cls == 4 and len(c):                      # здания и камни - сплошные внутри
            lo = c.min(0)
            m = np.zeros(c.max(0)[::-1] - lo[::-1] + 1, bool)
            m[c[:, 1] - lo[1], c[:, 0] - lo[0]] = True
            c = np.argwhere(binary_fill_holes(binary_closing(np.pad(m, 2), iterations=1))[2:-2, 2:-2] | m)[:, ::-1] + lo
        grid[c[:, 1], c[:, 0]] = np.maximum(grid[c[:, 1], c[:, 0]], cls)
    wz = float(np.median(water)) if water else None
    if wz is not None:
        grid[(wz - H > 0) & (grid == 0)] = 1
        grid[(wz - H) > max_water] = 5
    if not borders:                                    # без границ - весь ландшафт
        borders['none'] = (x0, y0, x1, y1)
    if variant not in borders and len(borders) == 1:     # карта без режимов
        variant = next(iter(borders))
    if variant not in borders:
        raise SystemExit('нет MapBorder для %s, есть: %s' % (variant, ', '.join(borders)))
    bx0, by0, bx1, by1 = borders[variant]
    xs = x0 + (np.arange(N) + 0.5) * cell
    ys = y0 + (np.arange(N) + 0.5) * cell
    grid[~(((ys >= by0) & (ys <= by1))[:, None] & ((xs >= bx0) & (xs <= bx1))[None, :])] = 6

    # ---------- вывод
    os.makedirs(out, exist_ok=True)
    pal = np.array([c for _, c in CLASSES], np.uint8)
    Image.fromarray(pal[grid][::-1]).save(os.path.join(out, 'passability.png'))
    Image.fromarray(grid[::-1]).save(os.path.join(out, 'passability_classes.png'))
    mkm = os.path.join(map_dir, 'blitz', name + '.mkm')
    if os.path.isfile(mkm) or os.path.isfile(mkm + '.dvpl'):
        d = read(mkm)
        side = struct.unpack_from('<I', d, 8)[0]
        a = np.frombuffer(d, np.uint8, offset=24)
        v = np.stack([(a >> s) & 3 for s in (0, 2, 4, 6)], 1).reshape(side, side)
        Image.fromarray(v.astype(np.uint8)).save(os.path.join(out, 'surface_types.png'))

    B = TexturedGlb(1024)
    colors = dict(solid=(.75, .15, .15), invisible_wall=(1, 0, 1), destructible=(.95, .65, .1),
                  falling=(.95, .9, .2), tree=(.2, .6, .2))
    for o in objects:
        P = o['tris'].reshape(-1, 3).astype('<f4')
        attrs = {'POSITION': B.add(P, 34962, True)}
        m = B.material(o['kind'], None, (*colors[o['kind']], 1))
        B.materials[m]['doubleSided'] = True
        mesh = B.mesh(o['name'], attrs, B.add(np.arange(len(P), dtype='<u4'), 34963), m)
        B.add_node(o['name'], mesh, ZUP_TO_YUP, dict(kind=o['kind'], collisionType=o['code'], health=o['health']))
    B.save(os.path.join(out, 'collision.glb'), {})

    # проверка: по маршрутам ботов танки ездят, значит там должно быть проезжаемо
    samples = []
    for p in paths:
        for a, b in zip(p[:-1], p[1:]):
            a, b = np.array(a), np.array(b)
            steps = max(int(np.linalg.norm(b - a)), 1)
            samples.extend(a + (b - a) * t for t in np.linspace(0, 1, steps, endpoint=False))
    check = {}
    if samples:
        c = np.clip(((np.array(samples) - (x0, y0)) / cell).astype(int), 0, N - 1)
        cnt = np.bincount(grid[c[:, 1], c[:, 0]], minlength=len(CLASSES))
        check = {CLASSES[i][0]: round(float(cnt[i]) / len(c), 4) for i in range(len(CLASSES))}
    info = dict(variant=variant, grid=dict(size=N, world_min=[x0, y0], world_max=[x1, y1], row0='max Y в PNG'),
                zones=borders, water_z=wz, max_slope=max_slope, max_water=max_water,
                classes=[c for c, _ in CLASSES], objects=dict(collections.Counter(o['kind'] for o in objects)),
                bot_paths_check=check)
    with open(os.path.join(out, 'passability.json'), 'w', encoding='utf-8') as f:
        json.dump(info, f, ensure_ascii=False, indent=1)
    print(json.dumps(info, ensure_ascii=False))


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('folder'); ap.add_argument('-o', '--out', required=True)
    ap.add_argument('--variant', default='rd0')
    ap.add_argument('--max-slope', type=float, default=35.0)
    ap.add_argument('--max-water', type=float, default=1.5)
    a = ap.parse_args()
    export(a.folder, a.out, a.variant, a.max_slope, a.max_water)
