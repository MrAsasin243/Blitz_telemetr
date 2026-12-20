"""Конвертер карты DAVA (WoT Blitz) -> несколько GLB. Читает .sc2 (KeyedArchive v2), .scg (PolygonGroup) и .heightmap.
Формат восстановлен экспериментально на карте Malinovka (см. format_notes.md).
Выход (рядом с картой):
  ИМЯ_terrain.glb     - только рельеф
  ИМЯ_objects.glb     - здания, камни, заборы, деревья и т.д. + точки спавна/захвата (меши-маркеры)
  ИМЯ_background.glb  - дальний фон (горы, далёкий лес, подложки), если он есть"""
import os, re, json, struct, zlib
import numpy as np
from davaka import Reader, read_ka_v1
from davaka2 import load_root
from polygongroup import load_scg
from heightmap import load_heightmap


class ConvertError(Exception):
    pass


def find_scenes(folder):
    """Пары (sc2, scg): сначала по одинаковому имени, иначе если в папке ровно по одному файлу."""
    sc2 = sorted(os.path.join(r, f) for r, _, fs in os.walk(folder) for f in fs if f.lower().endswith('.sc2'))
    scg = sorted(os.path.join(r, f) for r, _, fs in os.walk(folder) for f in fs if f.lower().endswith('.scg'))
    pairs = []
    for s in sc2:
        stem = os.path.splitext(s)[0]
        for g in scg:
            if os.path.splitext(g)[0] == stem:
                pairs.append((s, g)); break
    if not pairs and len(sc2) == 1 and len(scg) == 1:
        pairs = [(sc2[0], scg[0])]
    return pairs, sc2, scg


def locate_root(buf):
    """Заголовок SFV2: sig, version, nodeCount, KA v1 (теги версий), дескриптор, u32 dataNodeCount; затем корневой KA v2."""
    if buf[:4] != b'SFV2':
        raise ConvertError('Это не SFV2 (.sc2 DAVA): сигнатура %r' % bytes(buf[:4]))
    ver = struct.unpack_from('<i', buf, 4)[0]
    try:
        r = Reader(buf, 12); read_ka_v1(r)                  # теги версий
        size = r.u32(); p = r.p - 4 + size + 4              # дескриптор (size включает поле size), затем u32 dataNodeCount
        if buf[p:p + 4] == b'KA\x02\x00':
            return ver, p
    except Exception:
        pass
    p = buf.find(b'KA\x02\x00', 12, 4096)                   # запасной вариант
    if p < 0:
        raise ConvertError('Корневой KeyedArchive v2 не найден. Вероятно, .sc2 старого формата (KA v1) — не поддерживается.')
    return ver, p


class GlbBuilder:
    """Плоский GLB: все узлы лежат в корне сцены, без родителей и пустышек (в Blender нет линий родства)."""
    def __init__(self):
        self.buf = bytearray(); self.views = []; self.accs = []; self.meshes = []; self.nodes = []; self.roots = []

    def add(self, arr, target=None, minmax=False):
        a = np.ascontiguousarray(arr)
        while len(self.buf) % 4: self.buf.append(0)
        v = dict(buffer=0, byteOffset=len(self.buf), byteLength=a.nbytes)
        if target: v['target'] = target
        self.views.append(v); self.buf.extend(a.tobytes())
        ct = {np.dtype('<f4'): 5126, np.dtype('<u4'): 5125}[a.dtype]
        typ = {1: 'SCALAR', 2: 'VEC2', 3: 'VEC3'}[1 if a.ndim == 1 else a.shape[1]]
        acc = dict(bufferView=len(self.views) - 1, componentType=ct, count=int(a.shape[0]), type=typ)
        if minmax: acc['min'] = a.min(0).tolist(); acc['max'] = a.max(0).tolist()
        self.accs.append(acc); return len(self.accs) - 1

    def add_mesh(self, name, pos, nrm, uv, tris=None, edges=None):
        at = {'POSITION': self.add(pos.astype('<f4'), 34962, True)}
        if nrm is not None: at['NORMAL'] = self.add(nrm.astype('<f4'), 34962)
        if uv is not None: at['TEXCOORD_0'] = self.add(uv.astype('<f4'), 34962)
        ind = tris if tris is not None else edges
        self.meshes.append(dict(name=name, primitives=[dict(attributes=at, indices=self.add(ind.astype('<u4').ravel(), 34963),
                                                            mode=4 if tris is not None else 1)]))
        return len(self.meshes) - 1

    def add_node(self, name, mesh, matrix, extras=None):
        """matrix - 4x4 (вектор-столбец, как в xform.py), уже в осях glTF (Y вверх)."""
        nd = dict(name=name, matrix=[float(x) for x in np.asarray(matrix, float).flatten('F')])
        if mesh is not None: nd['mesh'] = mesh
        if extras: nd['extras'] = extras
        self.nodes.append(nd); self.roots.append(len(self.nodes) - 1)

    def save(self, path):
        g = dict(asset=dict(version='2.0', generator='dava_map_tool'), scene=0, scenes=[dict(nodes=self.roots)], nodes=self.nodes,
                 meshes=self.meshes, accessors=self.accs, bufferViews=self.views, buffers=[dict(byteLength=len(self.buf))])
        js = json.dumps(g, separators=(',', ':')).encode(); js += b' ' * (-len(js) % 4)
        while len(self.buf) % 4: self.buf.append(0)
        with open(path, 'wb') as f:
            f.write(struct.pack('<III', 0x46546C67, 2, 12 + 8 + len(js) + 8 + len(self.buf)))
            f.write(struct.pack('<II', len(js), 0x4E4F534A)); f.write(js)
            f.write(struct.pack('<II', len(self.buf), 0x004E4942)); f.write(self.buf)


# DAVA: Z вверх -> glTF: Y вверх, (x, y, z) -> (x, z, -y). Blender при импорте вернёт Z вверх.
ZUP_TO_YUP = np.array([[1, 0, 0, 0], [0, 0, 1, 0], [0, -1, 0, 0], [0, 0, 0, 1]], float)
SPAWN_RE = re.compile(r'^spawn', re.I)
CONTROL_RE = re.compile(r'^control', re.I)
NUMERIC_CONTROL_RE = re.compile(r'^(1|2|3)(?:\.sc2)?$', re.I)
# разрушенные состояния объектов: State1, State2, ..., 'xxx_State1.sc2' (State0 - целый объект). Видимость там не в ro.flags, поэтому по имени.
STATE_RE = re.compile(r'state\s*[1-9]\d*(\.sc2)?$', re.I)


def quat_mat(q):
    x, y, z, w = q; n = x * x + y * y + z * z + w * w; s = 2.0 / n
    return np.array([[1 - s * (y * y + z * z), s * (x * y - z * w), s * (x * z + y * w)],
                     [s * (x * y + z * w), 1 - s * (x * x + z * z), s * (y * z - x * w)],
                     [s * (x * z - y * w), s * (y * z + x * w), 1 - s * (x * x + y * y)]])


def trs(t, r, s):
    M = np.eye(4); M[:3, :3] = quat_mat(r) @ np.diag(s); M[:3, 3] = t; return M     # p' = M p


def point_marker():
    """Маленькая пирамида (основание 1x1 м, высота 3 м, остриё вверх по Z) - видимый маркер для точек спавна/захвата."""
    v = np.array([[-.5, -.5, 0], [.5, -.5, 0], [.5, .5, 0], [-.5, .5, 0], [0, 0, 3]], '<f4')
    t = np.array([[0, 1, 4], [1, 2, 4], [2, 3, 4], [3, 0, 4], [0, 3, 2], [0, 2, 1]], '<u4')
    return v, t


def terrain_mesh(hm, bb, window=None):
    """Сетка по правилу движка: x = min + i/size*(max-min); z = min.z + h/65535*(max.z-min.z).
    window=(x0, y0, x1, y1) - вырезать только эту область (в метрах), UV остаются от всего ландшафта."""
    ny, nx0 = hm.shape
    dx = (bb[3] - bb[0]) / nx0; dy = (bb[4] - bb[1]) / ny
    i0, i1, j0, j1 = 0, nx0 - 1, 0, ny - 1
    if window is not None:
        x0, y0, x1, y1 = window
        i0 = int(np.clip(np.floor((x0 - bb[0]) / dx), 0, nx0 - 2)); i1 = int(np.clip(np.ceil((x1 - bb[0]) / dx), i0 + 1, nx0 - 1))
        j0 = int(np.clip(np.floor((y0 - bb[1]) / dy), 0, ny - 2)); j1 = int(np.clip(np.ceil((y1 - bb[1]) / dy), j0 + 1, ny - 1))
    z = bb[2] + hm[j0:j1 + 1, i0:i1 + 1].astype('<f8') / 65535.0 * (bb[5] - bb[2])
    xs = bb[0] + np.arange(i0, i1 + 1) / nx0 * (bb[3] - bb[0])
    ys = bb[1] + np.arange(j0, j1 + 1) / ny * (bb[4] - bb[1])
    X, Y = np.meshgrid(xs, ys); gy, gx = z.shape
    v = np.stack([X, Y, z], -1).reshape(-1, 3).astype('<f4')
    a = (np.arange(gy - 1)[:, None] * gx + np.arange(gx - 1)[None, :]).ravel()
    b, c, d = a + 1, a + gx, a + gx + 1
    t = np.concatenate([np.stack([a, b, d], 1), np.stack([a, d, c], 1)]).astype('<u4')
    uv = np.stack([X / (bb[3] - bb[0]) + 0.5, Y / (bb[4] - bb[1]) + 0.5], -1).reshape(-1, 2).astype('<f4')
    return v, t, uv


def parse_spawn(name):
    """Spawn11 / spawn110 -> (None, команда 1, слот 1/10); Spawn_02_21 -> ('02', команда 2, слот 1)."""
    m = re.match(r'(?i)spawn_(\d+)_(\d)(\d+)$', name)
    if m: return m.group(1), int(m.group(2)), int(m.group(3))
    m = re.match(r'(?i)spawn(\d)(\d+)$', name)
    if m: return None, int(m.group(1)), int(m.group(2))
    return None, None, None


def write_png(path, rgb):
    """RGB uint8 (H, W, 3) -> PNG без внешних библиотек."""
    h, w, _ = rgb.shape
    raw = np.concatenate([np.zeros((h, 1), np.uint8), rgb.reshape(h, w * 3)], 1).tobytes()
    def chunk(t, d):
        c = struct.pack('>I', len(d)) + t + d
        return c + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
    with open(path, 'wb') as f:
        f.write(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)) +
                chunk(b'IDAT', zlib.compress(raw, 6)) + chunk(b'IEND', b''))


_DIGITS = {'0': '111101101101111', '1': '010110010010111', '2': '111001111100111', '3': '111001111001111', '4': '101101111001001',
           '5': '111100111001111', '6': '111100111101111', '7': '111001001010010', '8': '111101111101111', '9': '111101111001111'}


def render_minimap(hm, bb, zone, points, ppm=1.0, contour_step=5.0):
    """Миникарта всего ландшафта: 1 пиксель = 1/ppm метра, размер картинки = размер ландшафта * ppm.
    Верх картинки = +Y, право = +X. Подложка - карта высот (цвет по высоте + тени + изолинии), вне игровой зоны темнее."""
    W = int(round((bb[3] - bb[0]) * ppm)); H = int(round((bb[4] - bb[1]) * ppm))
    ny, nx = hm.shape; dx = (bb[3] - bb[0]) / nx; dy = (bb[4] - bb[1]) / ny
    xw = bb[0] + (np.arange(W) + 0.5) / ppm; yw = bb[4] - (np.arange(H) + 0.5) / ppm
    FX, FY = np.meshgrid(np.clip((xw - bb[0]) / dx, 0, nx - 1), np.clip((yw - bb[1]) / dy, 0, ny - 1))
    x0 = np.floor(FX).astype(int); y0 = np.floor(FY).astype(int); x1 = np.minimum(x0 + 1, nx - 1); y1 = np.minimum(y0 + 1, ny - 1)
    tx, ty = FX - x0, FY - y0; h = hm.astype('<f8')
    Zn = (h[y0, x0] * (1 - tx) + h[y0, x1] * tx) * (1 - ty) + (h[y1, x0] * (1 - tx) + h[y1, x1] * tx) * ty
    Z = bb[2] + Zn / 65535.0 * (bb[5] - bb[2])
    zmin, zmax = float(Z.min()), float(Z.max()); t = (Z - zmin) / max(zmax - zmin, 1e-6)
    stops = [0.0, 0.5, 1.0]; cols = np.array([[40, 36, 34], [104, 86, 64], [205, 190, 165]], float)
    img = np.stack([np.interp(t, stops, cols[:, k]) for k in range(3)], -1)
    gy_rows, gx = np.gradient(Z, 1.0 / ppm); gy = -gy_rows                      # строки идут вниз, Y мира - вверх
    gx *= 2.0; gy *= 2.0                                                        # усиление рельефа
    nrm = np.sqrt(gx * gx + gy * gy + 1.0); alt = np.radians(45); az = np.radians(135)       # свет с северо-запада
    shade = (-gx * np.cos(alt) * np.cos(az) - gy * np.cos(alt) * np.sin(az) + np.sin(alt)) / nrm / np.sin(alt)
    img *= (0.45 + 0.55 * np.clip(shade, 0, 1.6))[..., None]
    lv = np.floor((Z - zmin) / contour_step); edge = np.zeros(Z.shape, bool)
    edge[:, 1:] |= lv[:, 1:] != lv[:, :-1]; edge[1:, :] |= lv[1:, :] != lv[:-1, :]
    img[edge] = img[edge] * 0.65 + np.array([225, 220, 200]) * 0.35
    w2p = lambda x, y: ((x - bb[0]) * ppm, (bb[4] - y) * ppm)
    if zone is not None:
        xa, yb = w2p(zone[0], zone[1]); xb, ya = w2p(zone[2], zone[3])         # px: левый, нижний / правый, верхний
        inside = np.zeros((H, W), bool); inside[max(0, int(round(ya))):max(0, int(round(yb))), max(0, int(round(xa))):max(0, int(round(xb)))] = True
        img[~inside] *= 0.55
        th = max(1, int(round(ppm)))
        for (r0, r1, c0, c1) in [(ya, ya + th, xa, xb), (yb - th, yb, xa, xb), (ya, yb, xa, xa + th), (ya, yb, xb - th, xb)]:
            img[max(0, int(round(r0))):max(0, int(round(r1))), max(0, int(round(c0))):max(0, int(round(c1)))] = (255, 255, 255)

    def blend(r0, r1, c0, c1, mask, color, alpha=1.0):
        r0c, c0c = max(r0, 0), max(c0, 0); r1c, c1c = min(r1, H), min(c1, W)
        if r1c <= r0c or c1c <= c0c: return
        m = mask[r0c - r0:r1c - r0, c0c - c0:c1c - c0]; sub = img[r0c:r1c, c0c:c1c]
        sub[m] = sub[m] * (1 - alpha) + np.array(color, float) * alpha

    def diamond(cx, cy, r, fill, alpha=1.0):
        r = max(3, int(round(r))); cx, cy = int(round(cx)), int(round(cy))
        d = np.abs(np.arange(-r, r + 1))[None, :] + np.abs(np.arange(-r, r + 1))[:, None]
        blend(cy - r, cy + r + 1, cx - r, cx + r + 1, d <= r, fill, alpha)
        blend(cy - r, cy + r + 1, cx - r, cx + r + 1, (d <= r) & (d > r - max(1, round(ppm * 1.5))), (255, 255, 255), alpha)

    colors = {1: (46, 204, 64), 2: (255, 65, 54)}
    sp = [p for p in points if p['kind'] == 'spawn']
    for p in sp:                                                                 # режимы кроме основного - мельче и прозрачнее
        mode, team, _ = parse_spawn(p['name'])
        if mode is None: continue
        cx, cy = w2p(*p['W'][:2, 3]); diamond(cx, cy, 4 * ppm, colors.get(team, (200, 200, 200)), 0.55)
    for p in sp:
        mode, team, _ = parse_spawn(p['name'])
        if mode is not None: continue
        cx, cy = w2p(*p['W'][:2, 3]); diamond(cx, cy, 6 * ppm, colors.get(team, (200, 200, 200)))
    for p in points:
        if p['kind'] != 'control': continue
        cx, cy = w2p(*p['W'][:2, 3]); r = max(5, int(round(9 * ppm))); cx, cy = int(round(cx)), int(round(cy))
        yy, xx = np.mgrid[-r:r + 1, -r:r + 1]; d2 = xx * xx + yy * yy
        blend(cy - r, cy + r + 1, cx - r, cx + r + 1, d2 <= r * r, (20, 20, 20), 0.9)
        blend(cy - r, cy + r + 1, cx - r, cx + r + 1, (d2 <= r * r) & (d2 > (r - max(1, round(ppm * 1.5))) ** 2), (255, 255, 255))
        num = ''.join(re.findall(r'\d', p['name']))[:2] or '?'
        sc = max(1, int(round(ppm * 1.5))); gw = 4 * sc * len(num) - sc; x00 = cx - gw // 2; y00 = cy - (5 * sc) // 2
        for k, ch in enumerate(num):
            if ch not in _DIGITS: continue
            bits = np.array([int(b) for b in _DIGITS[ch]], bool).reshape(5, 3)
            big = np.kron(bits, np.ones((sc, sc), bool))
            blend(y00, y00 + 5 * sc, x00 + k * 4 * sc, x00 + k * 4 * sc + 3 * sc, big, (255, 255, 255))
    return np.clip(img, 0, 255).astype(np.uint8)


def convert_scene(sc2, scg, folder, out_base, include_hidden=False, include_lines=False, merge_background=False,
                  bg_margin=0.15, minimap_ppm=1.0, contour_step=5.0, log=print):
    """Собирает: ИМЯ_terrain.glb (чистый ландшафт), ИМЯ_full.glb (ландшафт + все объекты + точки), ИМЯ_objects.glb (только
    объекты + точки, для наложения на terrain), ИМЯ_playzone.glb (игровая зона, ТОЛЬКО рельеф), (если есть фон)
    ИМЯ_background.glb, ИМЯ_minimap.png (миникарта по высотам размером с ландшафт) и ИМЯ_dimensions.json.
    Игровая зона = рамка по объектам MapBorder (если их нет - весь ландшафт, с предупреждением).
    out_base - путь без суффикса и расширения. bg_margin - доля размера ландшафта: объекты, чей центр дальше
    этого запаса за краем ландшафта (или сами крупнее 1.5 ландшафта), считаются фоном."""
    rep = dict(scene=os.path.basename(sc2), entities=0, hidden_skipped=0, lod_skipped=0, empties_skipped=0, lines_skipped=0,
               missing_groups=0, bad_groups=0, spawn=0, control=0, terrain=False, files=[], warnings=[])
    buf = open(sc2, 'rb').read()
    ver, root_pos = locate_root(buf)
    log('  sc2: версия %d, корневой архив @0x%x' % (ver, root_pos))
    root, tab, endp = load_root(buf, root_pos)
    if endp != len(buf):
        rep['warnings'].append('sc2 разобран не до конца (%d из %d байт)' % (endp, len(buf)))
    groups = {g.id: g for g in load_scg(scg)}
    log('  scg: %d PolygonGroup' % len(groups))

    mcache = {}

    def mesh_data(gid):
        """Проверенные данные группы (кэш) или None."""
        if gid in mcache: return mcache[gid]
        g = groups.get(gid); md = None
        if g is None:
            rep['missing_groups'] += 1
        else:
            try:
                if not g.has('pos'): raise ValueError('нет позиций')
                p = g.get('pos').astype('<f4')
                n = None
                if g.has('normal'):
                    n = g.get('normal').astype('<f4').copy(); bad = ~np.isfinite(n).all(1); n[bad] = (0, 0, 1)
                uv = g.get('uv0').astype('<f4').copy() if g.has('uv0') else None
                if uv is not None: uv[:, 1] = 1.0 - uv[:, 1]       # V DirectX (сверху) -> glTF/Blender (гипотеза)
                idx = g.indices.astype(np.uint32)
                if idx.size and idx.max() >= g.vcount: raise ValueError('индекс вне диапазона')
                if not np.isfinite(p).all(): raise ValueError('NaN/Inf в позициях')
                if g.prim_type == 1: md = dict(p=p, n=n, uv=uv, tris=idx.reshape(-1, 3), edges=None, lines=False)
                elif g.prim_type == 2: md = dict(p=p, n=None, uv=None, tris=None, edges=idx.reshape(-1, 2), lines=True)
                else: raise ValueError('тип примитива %d не поддерживается' % g.prim_type)
                md['bmin'] = p.min(0).astype(float); md['bmax'] = p.max(0).astype(float); md['gid'] = gid
                md['vcount'] = g.vcount; md['tcount'] = g.icount // 3 if g.prim_type == 1 else 0
            except Exception as ex:
                rep['bad_groups'] += 1; rep['warnings'].append('группа %d пропущена: %s' % (gid, ex)); md = None
        mcache[gid] = md; return md

    landscape = None
    insts, points, borders = [], [], []
    numeric_control_candidates = {}

    def walk(n, PM, PH=False):
        nonlocal landscape
        rep['entities'] += 1
        comps = {c.get('comp.typename'): c for k, c in (n.get('components') or {}).items() if k != 'count' and isinstance(c, dict)}
        t = comps.get('TransformComponent')
        if t is not None and 'tc.localTranslation' in t:
            L = trs(list(t['tc.localTranslation']), list(t['tc.localRotation']), list(t['tc.localScale']))
        else:
            L = np.eye(4)
        W = PM @ L
        name = str(n.get('name', 'Entity')); did = n.get('id', -1)
        hid_name = PH or bool(STATE_RE.search(name))     # сам State1+ или потомок такого
        rc = comps.get('RenderComponent'); visible = True; batches = []; kind = ''
        if rc is not None:
            obj = rc['rc.renderObj']; kind = obj.get('##name', '')
            visible = bool(obj.get('ro.flags', 1) & 1) and not hid_name
            if kind == 'Landscape' and 'bbox' in obj:
                landscape = dict(bbox=np.frombuffer(obj['bbox'], '<f4').tolist(), hmap=obj.get('hmap', ''))
            else:
                nb = obj.get('ro.batchCount', 0); bt = obj.get('ro.batches') or {}
                for i in range(nb):
                    b = bt.get('%04d' % i)
                    if not isinstance(b, dict) or 'rb.datasource' not in b: continue
                    if obj.get('rb%d.lodIndex' % i, -1) not in (0, -1):
                        rep['lod_skipped'] += 1; continue
                    batches.append(b['rb.datasource'])
        if kind == 'Landscape':
            pass
        elif kind == 'MapBorderRenderObject':
            borders.append(dict(name=name, W=W, groups=batches, id=did))       # граница игровой зоны
            if batches and include_lines: insts.append(dict(name=name, kind=kind, W=W, groups=batches, id=did, hidden=not visible))
        elif batches:
            if not visible and not include_hidden: rep['hidden_skipped'] += 1
            else: insts.append(dict(name=name, kind=kind, W=W, groups=batches, id=did, hidden=not visible))
        elif SPAWN_RE.match(name) or CONTROL_RE.match(name):
            marker_kind = 'spawn' if SPAWN_RE.match(name) else 'control'
            point = dict(name=name, kind=marker_kind, W=W, id=did)
            if marker_kind == 'control':
                point.update(mode='encounter', label=(re.findall(r'\d+', name)[-1] if re.findall(r'\d+', name) else ''))
            points.append(point)
        elif NUMERIC_CONTROL_RE.fullmatch(name):
            numeric_control_candidates.setdefault(name[0], []).append(dict(name=name, kind='control', mode='supremacy', label=name[0], W=W, id=did))
        else:
            rep['empties_skipped'] += 1
        for ch in n.get('#hierarchy') or []: walk(ch, W, hid_name)

    for n in root['#hierarchy']: walk(n, np.eye(4))
    complete_numeric_set = (set(numeric_control_candidates) == {'1', '2', '3'} and
                            all(len(numeric_control_candidates[k]) == 1 for k in ('1', '2', '3')))
    if complete_numeric_set:
        points.extend(numeric_control_candidates[k][0] for k in ('1', '2', '3'))
    elif numeric_control_candidates:
        details = [k if len(v) == 1 else k + ' x' + str(len(v)) for k, v in sorted(numeric_control_candidates.items())]
        rep['warnings'].append('не найден уникальный комплект точек Supremacy 1/2/3 (%s); координаты не подставлялись' %
                                 ', '.join(details))

    # --- какие экземпляры реально дадут геометрию; классификация объекты / фон
    bb = landscape['bbox'] if landscape else None
    objs, back = [], []
    for it in insts:
        ms = []
        for gid in it['groups']:
            md = mesh_data(gid)
            if md is None: continue
            if md['lines'] and not include_lines:
                rep['lines_skipped'] += 1; continue
            ms.append(md)
        if not ms: continue
        it['mds'] = ms
        lo = np.min([m['bmin'] for m in ms], 0); hi = np.max([m['bmax'] for m in ms], 0)
        c = np.array([[x, y, z, 1.0] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]) @ it['W'].T
        wl, wh = c[:, :3].min(0), c[:, :3].max(0); ctr = (wl + wh) / 2; size = wh - wl; it['ctr'] = ctr
        is_bg = False
        if bb is not None:
            w, d = bb[3] - bb[0], bb[4] - bb[1]
            mx, my = w * bg_margin, d * bg_margin
            outside = not (bb[0] - mx <= ctr[0] <= bb[3] + mx and bb[1] - my <= ctr[1] <= bb[4] + my)
            huge = size[0] > 1.5 * w or size[1] > 1.5 * d
            is_bg = outside or huge
        (back if is_bg and not merge_background else objs).append(it)

    # --- игровая зона по MapBorder
    bdat = []
    for b in borders:
        mds = [m for m in (mesh_data(g) for g in b['groups']) if m is not None]
        if not mds: continue
        P = np.vstack([np.c_[m['p'].astype(float), np.ones(len(m['p']))] @ b['W'].T for m in mds])[:, :3]
        bdat.append(dict(name=b['name'], W=b['W'], mds=mds, id=b['id'], mn=P.min(0), mx=P.max(0), verts=len(P)))
    if bdat:
        zmin = np.min([b['mn'][:2] for b in bdat], 0); zmax = np.max([b['mx'][:2] for b in bdat], 0)
        zone_src = 'MapBorder: ' + ', '.join(b['name'] for b in bdat)
    elif bb is not None:
        zmin, zmax = np.array(bb[:2], float), np.array(bb[3:5], float); zone_src = 'ландшафт целиком (MapBorder не найден)'
        rep['warnings'].append('MapBorder не найден — игровой зоной считается весь ландшафт')
    else:
        zmin = zmax = None; zone_src = None
    zone = None if zmin is None else (float(zmin[0]), float(zmin[1]), float(zmax[0]), float(zmax[1]))
    in_zone = lambda p: zone is not None and zone[0] <= p[0] <= zone[2] and zone[1] <= p[1] <= zone[3]

    def write_objects(path, items, with_points, terrain=None, terrain_name='Landscape'):
        B = GlbBuilder(); local = {}; ninst = 0; verts = tris = 0
        if terrain is not None:
            tv, tt, tuv = terrain
            B.add_node(terrain_name, B.add_mesh(terrain_name + '_mesh', tv, None, tuv, tris=tt), ZUP_TO_YUP, dict(kind='Landscape'))
            verts += len(tv); tris += len(tt); ninst += 1
        for it in items:
            ex_base = dict(dava_id=it['id'], kind=it['kind'])
            if it['hidden']: ex_base['hidden_state'] = True
            multi = len(it['mds']) > 1
            for k, md in enumerate(it['mds']):
                if md['gid'] not in local:
                    local[md['gid']] = B.add_mesh('PG_%d' % md['gid'], md['p'], md['n'], md['uv'], tris=md['tris'], edges=md['edges'])
                    verts += md['vcount']; tris += md['tcount']
                B.add_node(it['name'] + ('_b%d' % k if multi else ''), local[md['gid']], ZUP_TO_YUP @ it['W'], ex_base)
                ninst += 1
        if with_points:
            mv, mt = point_marker(); mk = B.add_mesh('PointMarker', mv, None, None, tris=mt)
            for pt in points:
                M = np.eye(4); M[:3, :3] = pt['W'][:3, :3] / np.maximum(np.linalg.norm(pt['W'][:3, :3], axis=0), 1e-9)  # без масштаба
                M[:3, 3] = pt['W'][:3, 3]
                extras = dict(dava_id=pt['id'], kind=pt['kind'])
                if pt.get('mode') is not None: extras['mode'] = pt['mode']
                if pt.get('label') is not None: extras['label'] = pt['label']
                B.add_node(pt['name'], mk, ZUP_TO_YUP @ M, extras)
        B.save(path)
        return dict(path=path, size_mb=round(os.path.getsize(path) / 1048576, 1), instances=ninst, unique_meshes=len(local),
                    vertices=verts, triangles=tris, points=len(points) if with_points else 0)

    # --- 1) рельеф (весь) и вырезка игровой зоны
    hm = None; crop = None; full_terrain = None
    if landscape:
        hp = None
        cand = os.path.join(os.path.dirname(sc2), landscape['hmap'])
        if os.path.isfile(cand): hp = cand
        else:
            base = os.path.basename(landscape['hmap']).lower()
            for r, _, fs in os.walk(folder):
                for f in fs:
                    if f.lower() == base: hp = os.path.join(r, f)
        if hp:
            hm = load_heightmap(hp)
            v, t, uv = terrain_mesh(hm, landscape['bbox']); full_terrain = (v, t, uv)
            B = GlbBuilder(); B.add_node('Landscape', B.add_mesh('Landscape_mesh', v, None, uv, tris=t), ZUP_TO_YUP, dict(kind='Landscape'))
            path = out_base + '_terrain.glb'; B.save(path)
            rep['terrain'] = True
            rep['files'].append(dict(path=path, size_mb=round(os.path.getsize(path) / 1048576, 1), instances=1, unique_meshes=1,
                                     vertices=len(v), triangles=len(t), points=0))
            log('  ландшафт: %s (%dx%d)' % (os.path.relpath(hp, folder), hm.shape[1], hm.shape[0]))
            if zone is not None: crop = terrain_mesh(hm, landscape['bbox'], window=zone)
        else:
            rep['warnings'].append('heightmap %s не найден — рельеф пропущен' % landscape['hmap'])
    else:
        rep['warnings'].append('в сцене нет Landscape — рельеф не создан, весь фон считается объектами')

    # --- 2) объекты + точки спавна/захвата
    rep['spawn'] = sum(1 for p in points if p['kind'] == 'spawn'); rep['control'] = len(points) - rep['spawn']
    rep['files'].append(write_objects(out_base + '_objects.glb', objs, True))
    # --- 2b) ландшафт + все объекты + точки одним файлом
    if full_terrain is not None:
        rep['files'].append(write_objects(out_base + '_full.glb', objs, True, terrain=full_terrain, terrain_name='Landscape'))
    # --- 3) игровая зона: ТОЛЬКО рельеф (карта высот), без объектов
    zobjs = [it for it in objs if in_zone(it['ctr'])] if zone is not None else []
    if zone is not None:
        if crop is not None:
            rep['files'].append(write_objects(out_base + '_playzone.glb', [], False, terrain=crop, terrain_name='Landscape_playzone'))
        outside = [p['name'] for p in points if not in_zone(p['W'][:3, 3])]
        if outside: rep['warnings'].append('точки вне игровой зоны: %s' % ', '.join(outside[:10]))
    # --- 3b) миникарта
    mm = None
    if hm is not None:
        img = render_minimap(hm, landscape['bbox'], zone, points, ppm=minimap_ppm, contour_step=contour_step)
        mpath = out_base + '_minimap.png'; write_png(mpath, img)
        mm = dict(path=mpath, width_px=int(img.shape[1]), height_px=int(img.shape[0]), pixels_per_meter=minimap_ppm)
        rep['minimap'] = mm
    # --- 4) дальний фон
    if back:
        rep['files'].append(write_objects(out_base + '_background.glb', back, False))

    # --- 5) размеры
    r3 = lambda a: [round(float(x), 2) for x in a]
    dims = dict(map=os.path.splitext(os.path.basename(sc2))[0], units='метры',
                axes='X, Y - горизонталь, Z - вверх (оси игры; в Blender те же)')
    if landscape:
        lb = landscape['bbox']
        L = dict(min=r3(lb[:3]), max=r3(lb[3:]), size=r3([lb[3] - lb[0], lb[4] - lb[1], lb[5] - lb[2]]),
                 note='bbox ландшафта из sc2; последняя вершина сетки на 1 ячейку меньше максимума')
        if hm is not None:
            L['heightmap_resolution'] = [int(hm.shape[1]), int(hm.shape[0])]
            L['cell_size'] = r3([(lb[3] - lb[0]) / hm.shape[1], (lb[4] - lb[1]) / hm.shape[0]])
            L['height_range_actual'] = r3([lb[2] + hm.min() / 65535.0 * (lb[5] - lb[2]), lb[2] + hm.max() / 65535.0 * (lb[5] - lb[2])])
        dims['landscape'] = L
    if zone is not None:
        P = dict(source=zone_src, min=r3(zone[:2]), max=r3(zone[2:]), size=r3([zone[2] - zone[0], zone[3] - zone[1]]),
                 center=r3([(zone[0] + zone[2]) / 2, (zone[1] + zone[3]) / 2]), area_m2=round((zone[2] - zone[0]) * (zone[3] - zone[1]), 1),
                 objects_inside=len(zobjs))
        if crop is not None: P['terrain_height_range'] = r3([crop[0][:, 2].min(), crop[0][:, 2].max()])
        if landscape:
            lb = landscape['bbox']; P['inside_landscape_fraction'] = round(
                max(0.0, min(zone[2], lb[3]) - max(zone[0], lb[0])) * max(0.0, min(zone[3], lb[4]) - max(zone[1], lb[1])) /
                ((lb[3] - lb[0]) * (lb[4] - lb[1])), 3)
        P['borders'] = [dict(name=b['name'], min=r3(b['mn'][:2]), max=r3(b['mx'][:2]), size=r3((b['mx'] - b['mn'])[:2]), vertices=b['verts']) for b in bdat]
        dims['playzone'] = P
    if points:
        pp = np.array([p['W'][:3, 3] for p in points])
        dims['points'] = dict(spawn=rep['spawn'], control=rep['control'], bbox_min=r3(pp.min(0)[:2]), bbox_max=r3(pp.max(0)[:2]),
                              list=[dict(name=p['name'], kind=p['kind'], position=r3(p['W'][:3, 3]),
                                          **({'mode': p.get('mode', 'encounter'), 'label': p.get('label', '')} if p['kind'] == 'control' else dict(zip(('mode', 'team', 'slot'), parse_spawn(p['name'])))))
                                   for p in points])
    if mm is not None:
        lb = landscape['bbox']
        dims['minimap'] = dict(file=os.path.basename(mm['path']), size_px=[mm['width_px'], mm['height_px']], pixels_per_meter=minimap_ppm,
                               covers='весь ландшафт (bbox ландшафта)', orientation='верх картинки = +Y, право = +X',
                               pixel_from_world='px = (x %s %.2f) * ppm; py = (%.2f %s y) * ppm' % ('-' if lb[0] >= 0 else '+', abs(lb[0]), abs(lb[4]), '-' if lb[4] >= 0 else '+'),
                               legend='зелёный ромб - команда 1, красный - команда 2 (основной режим), бледные мелкие - спавны других режимов, кружок с цифрой - точка захвата, белая рамка - игровая зона')
    dims['objects'] = dict(total=len(objs), in_playzone=len(zobjs), background=len(back))
    dpath = out_base + '_dimensions.json'
    with open(dpath, 'w', encoding='utf-8') as f: json.dump(dims, f, ensure_ascii=False, indent=2)
    rep['dimensions'] = dims; rep['dimensions_path'] = dpath
    return rep
