"""Модель карты без текстур: объекты по цветам, невидимые барьеры, спавны, флаги, границы режима.

  python schema.py ПАПКА_КАРТЫ -o out [--zone rd0 | all]

Всё, что вне квадрата ландшафта (задники), отбрасывается.
"""
import argparse, json, os, struct, tempfile
import numpy as np
from scipy.spatial import ConvexHull

from davaka2 import load_root
from polygongroup import load_scg
from heightmap import load_heightmap
from convert import locate_root, trs, STATE_RE
from textured import read, key
from modes import Glb, COLORS, BASE_RADIUS

# имя слоя, цвет RGBA
LAYERS = {'неразрушаемые': (0.55, 0.12, 0.12, 1), 'разрушаемые': (1.0, 0.55, 0.0, 1),
          'деревья': (0.05, 0.40, 0.12, 1), 'кусты': (0.55, 0.85, 0.20, 1),
          'невидимые_барьеры': (1.0, 0.0, 1.0, 0.45), 'без_коллизии': (0.62, 0.62, 0.68, 1)}
# смысл CollisionType выведен по именам объектов
BY_CODE = {3: 'разрушаемые', 4: 'разрушаемые', 5: 'разрушаемые', 6: 'неразрушаемые',
           7: 'невидимые_барьеры', 8: 'деревья'}


def load(map_dir):
    name = os.path.basename(os.path.normpath(map_dir))
    base = os.path.join(map_dir, name)
    buf = read(base + '.sc2')
    return load_root(buf, locate_root(buf)[1])[0], base


def survey(root):
    """(метки границ, все метки, есть ли ландшафт)."""
    borders, every, land = set(), set(), [False]

    def walk(node):
        comps = {c.get('comp.typename'): c for c in (node.get('components') or {}).values() if isinstance(c, dict)}
        labels = (comps.get('LabelComponent') or {}).get('lc.labels') or []
        every.update(labels)
        if 'MapBorderComponent' in comps:
            borders.update(labels)
        rc = comps.get('RenderComponent')
        if rc and rc['rc.renderObj'].get('##name') == 'Landscape':
            land[0] = True
        for child in node.get('#hierarchy') or []:
            walk(child)

    for n in root['#hierarchy']:
        walk(n)
    return sorted(borders), sorted(every), land[0]


def parse(root, groups, zone):
    objects, rects, base, points, spawns, land = [], [], [], [], [], []

    def walk(node, parent, inherited):
        comps = {c.get('comp.typename'): c for c in (node.get('components') or {}).values() if isinstance(c, dict)}
        labels = (comps.get('LabelComponent') or {}).get('lc.labels')
        name = str(node.get('name'))
        if (zone != 'none' and labels and zone not in labels) or STATE_RE.search(name):
            return
        t = comps.get('TransformComponent') or {}
        world = parent
        if 'tc.localTranslation' in t:
            world = parent @ trs(list(t['tc.localTranslation']), list(t['tc.localRotation']), list(t['tc.localScale']))
        col = comps.get('CollisionTypeComponent') or inherited
        pos = [round(float(v), 2) for v in world[:3, 3]]
        if 'MapBorderComponent' in comps:
            rects.append(list(struct.unpack('<4f', comps['MapBorderComponent']['mbc.rect'])))
        p = (comps.get('CustomPropertiesComponent') or {}).get('cpc.properties.archive') or {}
        if p.get('type') == 'controlpoint':
            base.append(dict(pos=pos, radius=p.get('radius', BASE_RADIUS)))
        elif p.get('type') == 'strategicpoint':
            points.append(dict(base_id=p.get('baseID', len(points)), pos=pos, radius=p.get('radius', 15.0)))
        elif p.get('type') == 'spawnpoint':
            spawns.append(dict(name=name, pos=pos, team=p.get('team')))
        rc = comps.get('RenderComponent')
        if rc:
            first = len(objects)
            obj = rc['rc.renderObj']
            kind = obj.get('##name')
            if kind == 'Landscape':
                land.append((np.frombuffer(obj['bbox'], '<f4').astype(float), obj['hmap']))
            elif kind in ('Mesh', 'RenderObject', 'SpeedTreeObject', 'SkinnedMesh'):
                low = name.lower()
                code = col.get('CollisionType') if col else None
                layer = BY_CODE.get(code)
                if 'invisible' in low:
                    layer = 'невидимые_барьеры'
                elif 'bush' in low:
                    layer = 'кусты'
                elif col is None:
                    layer = 'без_коллизии'
                if layer and (obj.get('ro.flags', 1) & 1 or layer == 'невидимые_барьеры'):
                    for i in range(obj.get('ro.batchCount', 0)):
                        b = (obj.get('ro.batches') or {}).get('%04d' % i)
                        g = b and groups.get(key(b['rb.datasource']))
                        if g is None or g.prim_type != 1 or obj.get('rb%d.lodIndex' % i, -1) not in (0, -1):
                            continue
                        xyz = g.get('pos')
                        if g.has('pivot4'):                        # листья: ставим вертикально
                            pv = g.get('pivot4')
                            off = xyz - pv[:, :3]
                            leaf = pv[:, 3:] > 0
                            xyz = np.where(leaf, pv[:, :3] + off[:, [0, 2, 1]], xyz)
                        objects.append((layer, (xyz @ world[:3, :3].T + world[:3, 3])[g.indices.reshape(-1, 3)]))
            own = objects[first:]
            if own and own[0][0] in ('деревья', 'кусты'):
                objects[first:] = [(own[0][0], np.concatenate([t for _, t in own]))]
        for child in node.get('#hierarchy') or []:
            walk(child, world, col)

    for n in root['#hierarchy']:
        walk(n, np.eye(4), None)
    points.sort(key=lambda x: x['base_id'])
    for i, point in enumerate(points):
        point['name'] = chr(ord('A') + i)
    for b in base:
        b['name'] = 'base'
    return objects, rects, base, points, spawns, land


def volume(tris, layer):
    """Объёмная форма вместо плоских листьев: выпуклая оболочка кроны, для дерева ещё и ствол."""
    p = tris.reshape(-1, 3)
    z0, z1 = p[:, 2].min(), p[:, 2].max()
    parts = []
    if layer == 'деревья':
        low = z0 + 0.25 * (z1 - z0)
        crown = p[p[:, 2] > low]
        x, y = np.median(p[p[:, 2] <= low][:, :2], 0) if (p[:, 2] <= low).any() else p[:, :2].mean(0)
        ang = np.linspace(0, 2 * np.pi, 7)
        ring = np.stack([x + 0.25 * np.cos(ang), y + 0.25 * np.sin(ang), np.full(7, z0)], 1)
        top = ring + [0, 0, (z1 - z0) * 0.45]
        parts += [np.stack([ring[i], ring[i + 1], top[i + 1]]) for i in range(6)]
        parts += [np.stack([ring[i], top[i + 1], top[i]]) for i in range(6)]
    else:
        crown = p
    try:
        hull = ConvexHull(crown)
        parts += list(crown[hull.simplices])
    except Exception:                        # плоская или вырожденная форма - оставляем как есть
        parts += list(tris)
    return np.array(parts)


def shaded(tris):
    """Яркость граней по направлению: без неё одноцветный объём выглядит плоским пятном."""
    n = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-9)
    n *= np.where(((tris.mean(1) - tris.reshape(-1, 3).mean(0)) * n).sum(1) < 0, -1, 1)[:, None]
    light = np.clip(0.75 + 0.35 * (n @ np.array([-0.5, -0.3, 0.81])), 0.4, 1.0)
    return np.repeat(np.repeat(light, 3)[:, None], 3, 1).astype('<f4')


def terrain_layer(glb, bb, hm):
    """Рельеф серым с простой отмывкой по склонам, чтобы форма читалась без текстур."""
    x0, y0, z0, x1, y1, z1 = bb
    n = hm.shape[0]
    xs = x0 + np.arange(n) / n * (x1 - x0)
    ys = y0 + np.arange(n) / n * (y1 - y0)
    z = z0 + hm / 65535 * (z1 - z0)
    gy, gx = np.gradient(z, (y1 - y0) / n, (x1 - x0) / n)
    shade = np.clip(0.62 + 0.25 * (gx - gy) / np.sqrt(1 + gx * gx + gy * gy), 0.25, 0.9)
    X, Y = np.meshgrid(xs, ys)
    pos = np.stack([X, z, -Y], -1).reshape(-1, 3).astype('<f4')
    a = (np.arange(n - 1)[:, None] * n + np.arange(n - 1)).ravel()
    tris = np.stack([a, a + 1, a + n + 1, a, a + n + 1, a + n], 1).ravel().astype('<u4')
    colors = np.repeat(shade.reshape(-1, 1), 3, 1).astype('<f4')
    glb.mesh('рельеф', pos, tris, (1, 1, 1, 1), colors)
    return lambda x, y: z[np.clip(((y - y0) / (y1 - y0) * n).astype(int), 0, n - 1),
                          np.clip(((x - x0) / (x1 - x0) * n).astype(int), 0, n - 1)]


def export(map_dir, out, zone=None, everything=False):
    root, base_path = load(map_dir)
    border_labels, every, has_land = survey(root)
    if not has_land:
        print('в сцене нет ландшафта - пропуск')
        return
    if zone == 'all':
        zones = border_labels or ['none']
    else:
        zones = [zone if zone in every else (border_labels[0] if border_labels else 'none')]
    scg = base_path + '.scg'
    if not os.path.isfile(scg):
        t = tempfile.NamedTemporaryFile(delete=False); t.write(read(scg)); t.close(); scg = t.name
    groups = {g.id: g for g in load_scg(scg)}
    name = os.path.basename(base_path)
    os.makedirs(out, exist_ok=True)

    for z in zones:
        objects, rects, base, points, spawns, land = parse(root, groups, z)
        bb, hmap = land[0]
        hpath = os.path.join(map_dir, hmap)
        if not os.path.isfile(hpath):
            t = tempfile.NamedTemporaryFile(delete=False); t.write(read(hpath)); t.close(); hpath = t.name
        hm = load_heightmap(hpath).astype(np.float64)
        rects = rects or [[bb[0], bb[1], bb[3], bb[4]]]

        layers, colors = {}, {}
        for layer, tr in objects:
            if layer in ('деревья', 'кусты'):
                c = tr.reshape(-1, 3).mean(0)
                if bb[0] <= c[0] <= bb[3] and bb[1] <= c[1] <= bb[4]:
                    solid = volume(tr, layer)
                    layers.setdefault(layer, []).append(solid)
                    colors.setdefault(layer, []).append(shaded(solid))
                continue                              # задники: центр треугольника вне ландшафта
            c = tr.mean(1)
            inside = (c[:, 0] >= bb[0]) & (c[:, 0] <= bb[3]) & (c[:, 1] >= bb[1]) & (c[:, 1] <= bb[4])
            if inside.any() and (everything or layer != 'без_коллизии'):
                layers.setdefault(layer, []).append(tr[inside])

        for mode, areas in (('encounter', base), ('supremacy', points)):
            if not areas:
                continue
            glb = Glb.empty()
            height = terrain_layer(glb, bb, hm[::2, ::2])         # шага 2.3 м для схемы хватает
            for layer, parts in layers.items():
                p = np.concatenate(parts).reshape(-1, 3)
                pos = np.stack([p[:, 0], p[:, 2], -p[:, 1]], 1).astype('<f4')
                if layer in colors:                                          # деревья и кусты с отмывкой
                    glb.mesh(layer, pos, np.arange(len(pos), dtype='<u4'), LAYERS[layer], np.concatenate(colors[layer]))
                    continue
                pos, tris = np.unique(pos, axis=0, return_inverse=True)      # общие вершины один раз
                glb.mesh(layer, pos, tris.ravel().astype('<u4'), LAYERS[layer])
            glb.markers(mode, areas, spawns, rects, height)
            glb.save('%s/%s_schema_%s_%s.glb' % (out, name, z, mode), list(range(len(glb.g['nodes']))))
        counts = {k: len(v) for k, v in layers.items()}
        with open('%s/%s_schema_%s.json' % (out, name, z), 'w', encoding='utf-8') as f:
            json.dump(dict(zone=z, border=rects, encounter=base, supremacy=points, spawns=spawns, parts=counts),
                      f, ensure_ascii=False, indent=1)
        print('зона %s: %s' % (z, counts))


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('folder'); ap.add_argument('-o', '--out', required=True)
    ap.add_argument('--zone')
    ap.add_argument('--all', action='store_true', help='добавить объекты без коллизии (декорации)')
    a = ap.parse_args()
    export(a.folder, a.out, a.zone, a.all)
