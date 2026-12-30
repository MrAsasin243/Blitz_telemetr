"""Из готового .glb и .sc2 карты делает версии под режимы боя.

  python modes.py карта.glb карта.sc2 -o out [--zone md1] [--drop X,Y,R ...]

Выход: *_encounter.glb (одна база), *_supremacy.glb (точки A, B, C), *_points.json.
--drop удаляет все объекты в радиусе R метров вокруг точки (X, Y), координаты как в игре (Z вверх).
"""
import argparse, io, json, os, struct
import numpy as np
from davaka2 import load_root
from convert import locate_root, trs
from textured import Materials
from textured import read, key, open_dds, decode_pvr, find, Textures
from polygongroup import load_scg

# радиус базы, если его нет в файле карты; измерен по скриншотам игры (пустыня, встречный бой)
BASE_RADIUS = 25.0
# цвета точек A, B, C, D
COLORS = [(0.9, 0.2, 0.2), (0.95, 0.75, 0.1), (0.2, 0.6, 0.95), (0.6, 0.3, 0.9)]


def scene_info(path, zone):
    buf = read(path)
    root = load_root(buf, locate_root(buf)[1])[0]
    foreign, base, points, spawns, rects = [], [], [], [], []

    def walk(node, parent, hidden):
        comps = {c.get('comp.typename'): c for c in (node.get('components') or {}).values() if isinstance(c, dict)}
        t = comps.get('TransformComponent') or {}
        world = parent
        if 'tc.localTranslation' in t:
            world = parent @ trs(list(t['tc.localTranslation']), list(t['tc.localRotation']), list(t['tc.localScale']))
        labels = (comps.get('LabelComponent') or {}).get('lc.labels')
        hidden = hidden or bool(zone != 'none' and labels and zone not in labels)
        name, pos = str(node.get('name')), [round(float(v), 2) for v in world[:3, 3]]
        if hidden and 'RenderComponent' in comps:
            foreign.append((name, pos))
        p = (comps.get('CustomPropertiesComponent') or {}).get('cpc.properties.archive') or {}
        if not hidden and 'MapBorderComponent' in comps:
            rects.append(list(struct.unpack('<4f', comps['MapBorderComponent']['mbc.rect'])))
        if not hidden:
            if p.get('type') == 'controlpoint':
                base.append(dict(name='base', pos=pos, radius=p.get('radius', BASE_RADIUS)))
            elif p.get('type') == 'strategicpoint':
                points.append(dict(base_id=p.get('baseID', len(points)), pos=pos, radius=p.get('radius', 15.0)))
            elif p.get('type') == 'spawnpoint':
                spawns.append(dict(name=name, pos=pos, team=p.get('team')))
        for child in node.get('#hierarchy') or []:
            walk(child, world, hidden)

    for n in root['#hierarchy']:
        walk(n, np.eye(4), False)
    points.sort(key=lambda x: x['base_id'])
    for i, point in enumerate(points):                 # номера бывают не 0-2, поэтому буквы по порядку
        point['name'] = chr(ord('A') + i)
    return foreign, base, points, spawns, rects


class Glb:
    def __init__(self, path):
        with open(path, 'rb') as f:
            b = f.read()
        n = struct.unpack_from('<I', b, 12)[0]
        self.g = json.loads(b[20:20 + n])
        self.bin = bytearray(b[28 + n:])

    def array(self, i):
        a = self.g['accessors'][i]
        v = self.g['bufferViews'][a['bufferView']]
        k = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4}[a['type']]
        dtype = {5126: '<f4', 5125: '<u4', 5123: '<u2'}[a['componentType']]
        return np.frombuffer(bytes(self.bin), dtype, a['count'] * k, v.get('byteOffset', 0)).reshape(a['count'], -1)

    def add(self, key, item):
        self.g[key].append(item)
        return len(self.g[key]) - 1

    def accessor(self, arr):
        self.bin += bytes(-len(self.bin) % 4)
        view = self.add('bufferViews', dict(buffer=0, byteOffset=len(self.bin), byteLength=arr.nbytes))
        self.bin += arr.tobytes()
        item = dict(bufferView=view, count=len(arr), type='SCALAR' if arr.ndim == 1 else 'VEC%d' % arr.shape[1],
                    componentType=5125 if arr.dtype.kind == 'u' else 5126)
        if arr.ndim == 2:
            item.update(min=arr.min(0).tolist(), max=arr.max(0).tolist())
        return self.add('accessors', item)

    def terrain(self):
        node = next(n for n in self.g['nodes'] if n.get('name') == 'Landscape')
        prim = self.g['meshes'][node['mesh']]['primitives'][0]
        p = self.array(prim['attributes']['POSITION'])          # координаты игры, Z вверх
        xs, ys = np.unique(p[:, 0]), np.unique(p[:, 1])
        h = np.zeros((len(ys), len(xs)))
        h[np.searchsorted(ys, p[:, 1]), np.searchsorted(xs, p[:, 0])] = p[:, 2]
        return lambda x, y: h[np.clip(np.searchsorted(ys, y), 0, len(ys) - 1), np.clip(np.searchsorted(xs, x), 0, len(xs) - 1)]

    @classmethod
    def empty(cls):
        g = cls.__new__(cls)
        g.g = dict(asset=dict(version='2.0'), extensionsUsed=['KHR_materials_unlit'], scene=0, scenes=[{}],
                   nodes=[], meshes=[], materials=[], accessors=[], bufferViews=[])
        g.bin = bytearray()
        return g

    def mesh(self, name, pos, tris, color, colors=None):
        """pos - уже в осях glTF (x, высота, -y)."""
        mat = dict(name=name, doubleSided=True, extensions={'KHR_materials_unlit': {}},
                   pbrMetallicRoughness=dict(baseColorFactor=[float(c) for c in color], metallicFactor=0))
        if color[3] < 1:
            mat['alphaMode'] = 'BLEND'
        attrs = dict(POSITION=self.accessor(pos))
        if colors is not None:
            attrs['COLOR_0'] = self.accessor(colors)
        mesh = self.add('meshes', dict(name=name, primitives=[dict(attributes=attrs, indices=self.accessor(tris),
                                                                   material=self.add('materials', mat))]))
        self.g.setdefault('extensionsUsed', [])
        if 'KHR_materials_unlit' not in self.g['extensionsUsed']:
            self.g['extensionsUsed'].append('KHR_materials_unlit')
        return self.add('nodes', dict(name=name, mesh=mesh))

    def quads(self, name, a, b, color):
        """Лента между линиями a и b (точки в осях игры)."""
        p = np.concatenate([a, b])
        pos = np.stack([p[:, 0], p[:, 2], -p[:, 1]], 1).astype('<f4')
        n = len(a)
        i = np.arange(n - 1)
        tris = np.stack([i, i + 1, i + n + 1, i, i + n + 1, i + n], 1).ravel().astype('<u4')
        return self.mesh(name, pos, tris, color)

    def circle(self, name, center, radius, color, height):
        """Полупрозрачный круг, уложенный по рельефу."""
        ang = np.linspace(0, 2 * np.pi, 65)
        lines = []
        for r in np.linspace(0, radius, 9):
            x, y = center[0] + r * np.cos(ang), center[1] + r * np.sin(ang)
            lines.append(np.stack([x, y, height(x, y) + 0.35], 1))
        return [self.quads(name, lines[k], lines[k + 1], (*color, 0.55)) for k in range(8)]

    def flag(self, name, center, color, height):
        x, y = center[0], center[1]
        z = float(height(np.array(x), np.array(y)))
        nodes = []
        ang = np.linspace(0, 2 * np.pi, 7)                       # древко
        ring = np.stack([x + 0.7 * np.cos(ang), y + 0.7 * np.sin(ang), np.full(7, z)], 1)
        nodes.append(self.quads(name + '_древко', ring, ring + [0, 0, 30], (0.1, 0.1, 0.1, 1)))
        for i, (dx, dy) in enumerate(((14, 0), (0, 14))):         # два полотнища крестом
            low = np.array([[x, y, z + 20], [x + dx, y + dy, z + 20]])
            nodes.append(self.quads('%s_флаг%d' % (name, i), low, low + [0, 0, 10], (*color, 1)))
        return nodes

    def image(self, img, alpha=False):
        out = io.BytesIO()
        (img if alpha else img.convert('RGB')).save(out, 'PNG')
        self.bin += bytes(-len(self.bin) % 4)
        view = self.add('bufferViews', dict(buffer=0, byteOffset=len(self.bin), byteLength=out.tell()))
        self.bin += out.getvalue()
        self.g.setdefault('images', []); self.g.setdefault('textures', []); self.g.setdefault('samplers', [{}])
        src = self.add('images', dict(bufferView=view, mimeType='image/png'))
        return self.add('textures', dict(source=src, sampler=0))

    def load_flag(self, objects_dir):
        """Игровой флаг базы из Data/3d/Objects. Возвращает (части модели, высота значка)."""
        base = os.path.join(objects_dir or '', 'base_flag', 'base_flag')
        if not find(base + '.sc2'):
            return None
        buf = read(base + '.sc2')
        root = load_root(buf, locate_root(buf)[1])[0]
        scg = base + '.scg'
        groups = {g.id: g for g in load_scg(scg)}
        mats, tex = Materials(root['#dataNodes']), Textures(os.path.dirname(base))
        parts, gui, textures = [], [18.5], {}

        def walk(node, parent):
            comps = {c.get('comp.typename'): c for c in (node.get('components') or {}).values() if isinstance(c, dict)}
            t = comps.get('TransformComponent') or {}
            world = parent
            if 'tc.localTranslation' in t:
                world = parent @ trs(list(t['tc.localTranslation']), list(t['tc.localRotation']), list(t['tc.localScale']))
            if node.get('name') == 'HP_gui':
                gui[0] = float(world[2, 3])
            elif 'RenderComponent' in comps:
                obj = comps['RenderComponent']['rc.renderObj']
                for b in (obj.get('ro.batches') or {}).values():
                    if not isinstance(b, dict):
                        continue
                    g = groups[key(b['rb.datasource'])]
                    ref = mats.get(key(b['rb.nmatname']))['tex'].get('albedo')
                    if ref not in textures:
                        img = tex.load(ref) if ref else None
                        textures[ref] = None if img is None else self.image(img)
                    p = g.get('pos') @ world[:3, :3].T + world[:3, 3]
                    parts.append((p, g.get('uv0'), g.indices.astype('<u4'), textures[ref]))
            for child in node.get('#hierarchy') or []:
                walk(child, world)

        for n in root['#hierarchy']:
            walk(n, np.eye(4))
        return parts, gui[0]

    def surface(self, terrain, cx, cy, radius, lift=1.5):
        """Высота "по верху": рельеф плюс плиты, настилы и дороги, лежащие на нём не выше lift метров.
        Крыши и навесы выше не учитываются."""
        found = []
        reach = radius + 2
        for node in self.g['nodes']:
            if 'mesh' not in node or 'matrix' not in node or node.get('name') in ('Landscape', 'Grass', 'Sky'):
                continue
            m = np.array(node['matrix']).reshape(4, 4).T
            for prim in self.g['meshes'][node['mesh']]['primitives']:
                p = self.array(prim['attributes']['POSITION']) @ m[:3, :3].T + m[:3, 3]
                p = np.stack([p[:, 0], -p[:, 2], p[:, 1]], 1)              # в оси игры
                if (p[:, 0].max() < cx - reach or p[:, 0].min() > cx + reach or
                        p[:, 1].max() < cy - reach or p[:, 1].min() > cy + reach):
                    continue
                t = p[self.array(prim['indices']).reshape(-1, 3)]
                n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
                flat = np.abs(n[:, 2]) > 0.6 * np.maximum(np.linalg.norm(n, axis=1), 1e-12)
                near = ((t[..., 0].max(1) >= cx - reach) & (t[..., 0].min(1) <= cx + reach) &
                        (t[..., 1].max(1) >= cy - reach) & (t[..., 1].min(1) <= cy + reach))
                found.append(t[flat & near])
        tris = np.concatenate(found) if found else np.zeros((0, 3, 3))

        def height(x, y):
            x, y = np.asarray(x, float), np.asarray(y, float)
            ground = np.asarray(terrain(x, y), float)
            top = ground.ravel().copy()
            px, py, g = x.ravel()[:, None], y.ravel()[:, None], ground.ravel()[:, None]
            for i in range(0, len(tris), 2000):
                a, b, c = (tris[i:i + 2000, k] for k in range(3))
                d = (b[:, 1] - c[:, 1]) * (a[:, 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (a[:, 1] - c[:, 1])
                d = np.where(np.abs(d) < 1e-9, np.inf, d)
                u = ((b[:, 1] - c[:, 1]) * (px - c[:, 0]) + (c[:, 0] - b[:, 0]) * (py - c[:, 1])) / d
                v = ((c[:, 1] - a[:, 1]) * (px - c[:, 0]) + (a[:, 0] - c[:, 0]) * (py - c[:, 1])) / d
                w = 1 - u - v
                z = u * a[:, 2] + v * b[:, 2] + w * c[:, 2]
                hit = (u >= -1e-3) & (v >= -1e-3) & (w >= -1e-3) & np.isfinite(d) & (z <= g + lift)
                top = np.maximum(top, np.where(hit, z, -np.inf).max(1))
            return top.reshape(x.shape)

        return height

    def canon(self, mode, areas, rects, height, flag, border=True):
        """Как в игре: флаг, белая лента по кругу захвата и значок (его рисует вьювер поверх всего)."""
        nodes = []
        tops = [self.surface(height, a['pos'][0], a['pos'][1], a['radius']) for a in areas]   # до добавления своих узлов
        for area, top in zip(areas, tops):
            x, y = area['pos'][0], area['pos'][1]
            z = float(top(x, y))
            label = '%s_%s' % (mode, area['name'])
            ang = np.linspace(0, 2 * np.pi, int(area['radius'] * 25) + 1)     # точка каждые 25 см
            ring = []
            for r in (area['radius'] - 0.2, area['radius'] + 0.2):
                px, py = x + r * np.cos(ang), y + r * np.sin(ang)
                ring.append(np.stack([px, py, top(px, py) + 0.12], 1))
            nodes.append(self.quads(label + '_круг', ring[0], ring[1], (0.92, 0.92, 0.9, 0.85)))
            if flag:
                for i, (p, uv, tri, tex) in enumerate(flag[0]):
                    q = p + (x, y, z)
                    pos = np.stack([q[:, 0], q[:, 2], -q[:, 1]], 1).astype('<f4')
                    node = self.mesh('%s_флаг%d' % (label, i), pos, tri, (1, 1, 1, 1))
                    if tex is not None:
                        prim = self.g['meshes'][self.g['nodes'][node]['mesh']]['primitives'][0]
                        prim['attributes']['TEXCOORD_0'] = self.accessor(np.asarray(uv, '<f4').copy())
                        self.g['materials'][prim['material']]['pbrMetallicRoughness']['baseColorTexture'] = dict(index=tex)
                    nodes.append(node)
            icon = dict(name='indicator_%s' % area['name'], translation=[x, z + (flag[1] if flag else 18.5), -y],
                        extras=dict(indicator=area['name']))
            nodes.append(self.add('nodes', icon))
        if border:
            for i, (bx0, by0, bx1, by1) in enumerate(rects):
                corners = [(bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1), (bx0, by0)]
                xy = np.array([p for a, b in zip(corners[:-1], corners[1:])
                               for p in np.linspace(a, b, int(np.hypot(b[0] - a[0], b[1] - a[1]) / 3) + 2)])
                inner = xy - np.sign(xy - [(bx0 + bx1) / 2, (by0 + by1) / 2]) * 0.8
                lines = [np.column_stack([v, height(v[:, 0], v[:, 1]) + 0.3]) for v in (xy, inner)]
                nodes.append(self.quads('граница_%d' % i, lines[0], lines[1], (0.85, 0.1, 0.08, 0.8)))
        return nodes

    def border(self, name, rect, height):
        x0, y0, x1, y1 = rect
        corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
        xy = []
        for p, q in zip(corners[:-1], corners[1:]):
            n = max(int(np.hypot(q[0] - p[0], q[1] - p[1]) / 3), 2)
            xy.extend(np.linspace(p, q, n))
        xy = np.array(xy + [corners[0]])
        base = np.column_stack([xy, height(xy[:, 0], xy[:, 1])])
        return [self.quads(name, base, base + [0, 0, 8], (1.0, 0.05, 0.05, 0.35)),
                self.quads(name + '_верх', base + [0, 0, 8], base + [0, 0, 9], (1.0, 0.0, 0.0, 1))]

    def markers(self, mode, areas, spawns, rects, height):
        """Круги и флаги баз/точек, спавны, стены по границе. Возвращает номера узлов."""
        nodes = []
        for k, area in enumerate(areas):
            color = COLORS[k % len(COLORS)] if mode == 'supremacy' else (1.0, 0.82, 0.0)
            label = '%s_%s' % (mode, area['name'])
            nodes += self.circle(label, area['pos'], area['radius'], color, height)
            nodes += self.flag(label, area['pos'], color, height)
        for s in spawns:
            color = (0.1, 0.8, 0.2) if s['team'] == 1 else (0.9, 0.1, 0.1) if s['team'] == 2 else (0.1, 0.8, 0.9)
            nodes += self.circle('spawn_' + s['name'], s['pos'], 3.0, color, height)
        for i, rect in enumerate(rects):
            nodes += self.border('граница_%d' % i, rect, height)
        return nodes

    def save(self, path, roots):
        self.g['scenes'][0]['nodes'] = roots
        self.bin += bytes(-len(self.bin) % 4)
        self.g['buffers'] = [dict(byteLength=len(self.bin))]
        js = json.dumps(self.g, separators=(',', ':')).encode()
        js += b' ' * (-len(js) % 4)
        with open(path, 'wb') as f:
            f.write(struct.pack('<4sII', b'glTF', 2, 28 + len(js) + len(self.bin)))
            f.write(struct.pack('<I4s', len(js), b'JSON') + js)
            f.write(struct.pack('<I4s', len(self.bin), b'BIN\0') + self.bin)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('glb'); ap.add_argument('sc2'); ap.add_argument('-o', '--out', required=True)
    ap.add_argument('--zone', default='md1')
    ap.add_argument('--drop', action='append', default=[], help='X,Y,R')
    ap.add_argument('--objects', help='папка Data/3d/Objects (там base_flag)')
    ap.add_argument('--no-border', dest='border', action='store_false')
    a = ap.parse_args()
    foreign, base, points, spawns, rects = scene_info(a.sc2, a.zone)
    drops = [[float(v) for v in d.split(',')] for d in a.drop]
    os.makedirs(a.out, exist_ok=True)
    stem = os.path.join(a.out, os.path.splitext(os.path.basename(a.glb))[0])

    for mode, areas in (('encounter', base), ('supremacy', points)):
        if not areas:
            print('в зоне %s нет точек для режима %s' % (a.zone, mode))
            continue
        glb = Glb(a.glb)
        keep, removed = [], []
        for i in glb.g['scenes'][0]['nodes']:
            node = glb.g['nodes'][i]
            name = node.get('name', '')
            m = node.get('matrix')
            p = np.array([m[12], -m[14], m[13]]) if m else None            # обратно в оси игры
            other = p is not None and any(n == name and np.allclose(p, q, atol=0.1) for n, q in foreign)
            dropped = (p is not None and name not in ('Landscape', 'Grass', 'Sky')
                       and any(np.hypot(p[0] - x, p[1] - y) <= r for x, y, r in drops))
            (removed if other or dropped else keep).append(i if not (other or dropped) else name)
        objects = a.objects or os.path.join(os.path.dirname(os.path.abspath(a.sc2)), '..', '..', 'Objects')
        flag = glb.load_flag(objects)
        if flag is None:
            print('ВНИМАНИЕ: нет %s - флаги не добавлены, укажите --objects' % os.path.join(objects, 'base_flag'))
        keep += glb.canon(mode, areas, rects, glb.terrain(), flag, a.border)
        glb.save('%s_%s.glb' % (stem, mode), keep)
        print('%s: убрано объектов %d %s' % (mode, len(removed), sorted(set(removed))))
        if mode == 'supremacy':
            print('точки (буква, baseID, x, y):', [(p['name'], p['base_id'], p['pos'][0], p['pos'][1]) for p in areas])

    with open(stem + '_points.json', 'w', encoding='utf-8') as f:
        json.dump(dict(zone=a.zone, encounter=base, supremacy=points, spawns=spawns), f, ensure_ascii=False, indent=1)


if __name__ == '__main__':
    main()
