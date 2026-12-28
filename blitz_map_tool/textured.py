"""Экспорт карты Blitz в GLB с текстурами.

  python textured.py ПАПКА_КАРТЫ -o rudniki.glb
  python textured.py ПАПКА_Maps --maps-yaml maps.yaml --map rudniki -o rudniki.glb

Общие текстуры (../00_global_content) ищутся относительно папки карты,
поэтому запускайте на папке игры или укажите --global-dir ПАПКА_00_global_content.
"""
import argparse, collections, io, json, os, struct, sys
import numpy as np
from PIL import Image

from davaka2 import load_root
from polygongroup import load_scg
from heightmap import load_heightmap
from convert import locate_root, trs, terrain_mesh, GlbBuilder, ZUP_TO_YUP, STATE_RE
from minimap import decode_dvpl


# ---------------------------------------------------------------- файлы и текстуры
def find(path):
    for p in (path, path + '.dvpl'):
        if os.path.isfile(p):
            return p
    return None


def read(path):
    p = find(path)
    if p is None:
        raise FileNotFoundError(path)
    with open(p, 'rb') as f:
        return decode_dvpl(f.read())


def open_dds(b):
    """DDS. Заголовок DX10 с BC1-BC3 (в т.ч. sRGB, так лежит небо) Pillow не всегда открывает."""
    if b[84:88] == b'DX10':
        old = {70: b'DXT1', 71: b'DXT1', 72: b'DXT1', 73: b'DXT3', 74: b'DXT3', 75: b'DXT3',
               76: b'DXT5', 77: b'DXT5', 78: b'DXT5'}.get(struct.unpack_from('<I', b, 128)[0])
        if old:
            b = b[:84] + old + b[88:128] + b[148:]
    return Image.open(io.BytesIO(b)).convert('RGBA')


def decode_pvr(b):
    assert b[:4] == b'PVR\x03', 'не PVR3'
    h, w = struct.unpack_from('<II', b, 24)
    start = 52 + struct.unpack_from('<I', b, 48)[0]
    names, bits = b[8:12].rstrip(b'\0').decode('ascii', 'replace'), tuple(b[12:16])
    bits = bits[:len(names)]
    if names == 'rgba' and bits == (4, 4, 4, 4):
        p = np.frombuffer(b, '<u2', w * h, start).reshape(h, w)
        a = np.stack([(p >> s) & 15 for s in (12, 8, 4, 0)], -1) * 17
        return Image.fromarray(a.astype(np.uint8), 'RGBA')
    if names and set(bits) == {8}:                       # rgba8888, rgb888, l8, a8, la88
        k = len(names)
        a = np.frombuffer(b, np.uint8, w * h * k, start).reshape(h, w, k)
        ch = {c: a[..., i] for i, c in enumerate(names)}
        grey = ch.get('l', ch.get('a'))
        full = np.full((h, w), 255, np.uint8)
        out = [ch.get(c, grey if grey is not None else full) for c in 'rgb'] + [ch.get('a', full)]
        return Image.fromarray(np.stack(out, -1), 'RGBA')
    raise ValueError('формат PVR %r не поддержан' % b[8:16])


class Textures:
    def __init__(self, map_dir, global_dir=None):
        self.map_dir, self.global_dir = map_dir, global_dir
        self.cache, self.missing = {}, collections.Counter()

    def load(self, ref):
        """'a/b.tex' -> PIL RGBA или None."""
        if ref in self.cache:
            return self.cache[ref]
        stem = os.path.normpath(os.path.join(self.map_dir, ref))[:-4]
        if self.global_dir and '00_global_content/' in ref:
            stem = os.path.join(self.global_dir, ref.split('00_global_content/', 1)[1])[:-4]
        img = None
        for suffix in ('.dx11.dds', '.dx11.pvr'):
            if find(stem + suffix):
                try:
                    data = read(stem + suffix)
                    img = decode_pvr(data) if suffix.endswith('pvr') else open_dds(data)
                except Exception as ex:
                    print('  не прочитана %s: %s' % (ref, ex))
                break
        if img is None:
            self.missing[ref] += 1
        self.cache[ref] = img
        return img


# ---------------------------------------------------------------- материалы
def key(x):
    return int.from_bytes(x, 'little') if isinstance(x, bytes) else x


def prop(raw):
    """Свойство материала: u8 тип, u32 размер массива, затем float'ы."""
    return list(struct.unpack('<%df' % ((len(raw) - 5) // 4), raw[5:]))


class Materials:
    def __init__(self, data_nodes):
        nodes = data_nodes.values() if isinstance(data_nodes, dict) else data_nodes
        self.raw = {key(d['#id']): d for d in nodes if isinstance(d, dict) and d.get('##name') == 'NMaterial'}
        self.cache = {}

    def get(self, mid):
        """Материал с учётом цепочки parentMaterialKey: потомок перекрывает родителя."""
        if mid in self.cache:
            return self.cache[mid]
        d = self.raw.get(mid, {})
        out = dict(fx='', tex={}, flags={}, props={})
        parent = key(d.get('parentMaterialKey', 0))
        if parent and parent != mid and parent in self.raw:
            base = self.get(parent)
            out = dict(fx=base['fx'], tex=dict(base['tex']), flags=dict(base['flags']), props=dict(base['props']))
        out['fx'] = d.get('fxName') or out['fx']
        for dst, src in (('tex', 'textures'), ('flags', 'flags'), ('props', 'properties')):
            out[dst].update({k: v for k, v in (d.get(src) or {}).items() if k != 'count'})
        self.cache[mid] = out
        return out


# ---------------------------------------------------------------- GLB
class TexturedGlb(GlbBuilder):
    def __init__(self, max_tex):
        super().__init__()
        self.max_tex = max_tex
        self.images, self.textures, self.materials, self.tex_ids, self.mat_ids = [], [], [], {}, {}

    def add(self, arr, target=None, minmax=False):
        if arr.ndim == 2 and arr.shape[1] == 4:            # convert.py знает только до VEC3
            i = super().add(arr.reshape(-1, 2), target)
            self.accs[i].update(type='VEC4', count=len(arr))
            return i
        return super().add(arr, target, minmax)

    def texture(self, name, img, alpha=False):
        if (name, alpha) in self.tex_ids:
            return self.tex_ids[name, alpha]
        im = img
        if max(im.size) > self.max_tex:
            k = self.max_tex / max(im.size)
            im = im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.LANCZOS)
        out = io.BytesIO()
        if alpha:
            im.save(out, 'PNG'); mime = 'image/png'
        else:
            im.convert('RGB').save(out, 'JPEG', quality=92); mime = 'image/jpeg'
        while len(self.buf) % 4:
            self.buf.append(0)
        self.views.append(dict(buffer=0, byteOffset=len(self.buf), byteLength=out.tell()))
        self.buf.extend(out.getvalue())
        self.images.append(dict(name=name, bufferView=len(self.views) - 1, mimeType=mime))
        self.textures.append(dict(source=len(self.images) - 1, sampler=0))
        self.tex_ids[name, alpha] = len(self.textures) - 1
        return len(self.textures) - 1

    def material(self, name, tex=None, color=(1, 1, 1, 1), mode='OPAQUE'):
        color = [float(np.clip(c, 0, 1)) for c in color]
        k = (tex, tuple(color), mode)
        if k not in self.mat_ids:
            pbr = dict(baseColorFactor=color, metallicFactor=0.0, roughnessFactor=1.0)
            if tex is not None:
                pbr['baseColorTexture'] = dict(index=tex)
            m = dict(name=name, pbrMetallicRoughness=pbr, alphaMode=mode, extensions={'KHR_materials_unlit': {}})
            if mode != 'OPAQUE':
                m['doubleSided'] = True
            if mode == 'MASK':
                m['alphaCutoff'] = 0.4
            self.materials.append(m)
            self.mat_ids[k] = len(self.materials) - 1
        return self.mat_ids[k]

    def mesh(self, name, attrs, tris, material):
        """attrs: {'POSITION': acc, ...} - аксессоры общие для всех материалов одной группы."""
        self.meshes.append(dict(name=name, primitives=[dict(attributes=attrs, indices=tris, material=material)]))
        return len(self.meshes) - 1

    def save(self, path, scene_extras):
        g = dict(asset=dict(version='2.0', generator='textured.py'), extensionsUsed=['KHR_materials_unlit'], scene=0,
                 scenes=[dict(nodes=self.roots, extras=scene_extras)], nodes=self.nodes, meshes=self.meshes,
                 accessors=self.accs, bufferViews=self.views, images=self.images, textures=self.textures,
                 samplers=[dict(wrapS=10497, wrapT=10497)], materials=self.materials,
                 buffers=[dict(byteLength=len(self.buf) + (-len(self.buf) % 4))])
        js = json.dumps(g, separators=(',', ':')).encode()
        js += b' ' * (-len(js) % 4)
        self.buf.extend(b'\0' * (-len(self.buf) % 4))
        with open(path, 'wb') as f:
            f.write(struct.pack('<III', 0x46546C67, 2, 28 + len(js) + len(self.buf)))
            f.write(struct.pack('<II', len(js), 0x4E4F534A)); f.write(js)
            f.write(struct.pack('<II', len(self.buf), 0x004E4942)); f.write(self.buf)


# ---------------------------------------------------------------- ландшафт
def sample(img, u, v):
    """Билинейная выборка с повторением. img: float32 (h, w, c)."""
    h, w = img.shape[:2]
    x, y = u * w - 0.5, v * h - 0.5
    x0, y0 = np.floor(x).astype(np.int32), np.floor(y).astype(np.int32)
    fx, fy = (x - x0)[..., None], (y - y0)[..., None]
    x0, x1, y0, y1 = x0 % w, (x0 + 1) % w, y0 % h, (y0 + 1) % h
    return ((img[y0, x0] * (1 - fx) + img[y0, x1] * fx) * (1 - fy) +
            (img[y1, x0] * (1 - fx) + img[y1, x1] * fx) * fy)


def bake_ground(mat, tex, size):
    """Классический tilemask DAVA: сумма(tile[i] * mask[i] * tileColor[i]) * colormap * 2.
    Height blend (tileHeightTexture, tileMaskHeightBlend) не воспроизводится."""
    imgs = [tex.load(mat['tex'].get(n, 'none.tex')) for n in ('colorTexture', 'tileMask', 'tileTexture0')]
    if any(i is None for i in imgs):
        return None
    cm, mask, tile = (np.asarray(i, np.float32) / 255 for i in imgs)
    tiling = prop(mat['props']['textureTiling']) if 'textureTiling' in mat['props'] else [50, 50]
    colors = np.array([prop(mat['props']['tileColor%d' % i])[:3] if 'tileColor%d' % i in mat['props'] else [1, 1, 1]
                       for i in range(4)], np.float32)
    out = np.empty((size, size, 3), np.uint8)
    u = ((np.arange(size) + 0.5) / size).astype(np.float32)
    for row in range(0, size, 256):                       # полосами, чтобы не съесть память
        U, V = np.meshgrid(u, u[row:row + 256])
        w = sample(mask, U, V) * sample(tile, U * tiling[0], V * tiling[1])
        base = sample(cm, U, V)
        light = base[..., :3]
        if mat['flags'].get('LANDSCAPE_SEPARATE_LIGHTMAP_CHANNEL'):
            light = light * base[..., 3:]                 # в альфе colormap - запечённый свет (tilemask-fp.sl)
        rgb = (w @ colors) * light * 2
        out[row:row + 256] = np.clip(rgb * 255, 0, 255).astype(np.uint8)
    # DAVA берёт текстуры земли с V = 1 - y/size: строка 0 картинки - это максимальный Y
    return Image.fromarray(out[::-1].copy(), 'RGB')


# ---------------------------------------------------------------- трава
def add_grass(B, tex, mats, layers, bbox, hm, density, seed=1):
    """Трава из VegetationRenderObject: геометрия и карта плотности лежат прямо в .sc2.
    Где растёт - по карте плотности из игры; сколько кустиков на м2 (density) - наша настройка."""
    rng = np.random.default_rng(seed)
    x0, y0, z0, x1, y1, z1 = bbox
    n = hm.shape[0]

    def height(x, y):
        i = np.clip((x - x0) / (x1 - x0) * n, 0, n - 1.001)
        j = np.clip((y - y0) / (y1 - y0) * n, 0, n - 1.001)
        a, b = i.astype(int), j.astype(int)
        fx, fy = i - a, j - b
        h = hm.astype(np.float64)
        v = ((h[b, a] * (1 - fx) + h[b, a + 1] * fx) * (1 - fy) + (h[b + 1, a] * (1 - fx) + h[b + 1, a + 1] * fx) * fy)
        return z0 + v / 65535 * (z1 - z0)

    total = 0
    for obj in layers:
        cs = obj['vro.geometryData']['cgd.chunkSet']
        raw = np.frombuffer(obj['vro.flippedDensityMap'], np.uint8)
        side = int(round(len(raw) ** 0.5))
        dens = raw.reshape(side, side)                      # строка 0 = минимальный Y
        cell = (x1 - x0) / side, (y1 - y0) / side
        cm = tex.load(obj.get('vro.lightmap', 'none.tex'))
        cm = None if cm is None else np.asarray(cm, np.float32)[..., :3] / 255
        mult = obj.get('vro.baseColorMultilplier', 2.0)
        spread = float(np.mean(obj.get('vro.scaleVariation', (0.2,))))
        mat = mats.get(cs['cgd.materialId'])
        img = tex.load(mat['tex'].get('albedo', 'none.tex'))
        if img is None:
            continue
        m = B.material('grass', B.texture(mat['tex']['albedo'], img))
        B.materials[m]['doubleSided'] = True

        jj, ii = np.nonzero(dens)
        count = rng.poisson(density / len(layers) * cell[0] * cell[1], len(ii))
        ii, jj = np.repeat(ii, count), np.repeat(jj, count)
        x = x0 + (ii + rng.random(len(ii))) * cell[0]
        y = y0 + (jj + rng.random(len(ii))) * cell[1]
        z = height(x, y)
        kind = rng.integers(0, cs['cgd.variationsCount'], len(x))
        angle = rng.random(len(x)) * 2 * np.pi
        scale = 1 + (rng.random(len(x)) * 2 - 1) * spread
        chunk = ((x - x0) // 100).astype(int) * 100 + ((y - y0) // 100).astype(int)

        shapes = []
        for k in range(cs['cgd.variationsCount']):
            l = cs['cgd.variation.%d' % k]['cgd.lod.0']
            shapes.append((np.array([l['cgd.lod.pos.%d' % i] for i in range(l['cgd.lod.posCount'])]),
                           np.array([l['cgd.lod.tex.%d' % i] for i in range(l['cgd.lod.texCoordCount'])], np.float32),
                           np.array([l['cgd.lod.index.%d' % i] for i in range(l['cgd.lod.indexCount'])], np.uint32)))

        for c in np.unique(chunk):
            P, T, C, I, base = [], [], [], [], 0
            for k, (pos, uv, idx) in enumerate(shapes):
                sel = np.nonzero((chunk == c) & (kind == k))[0]
                if not len(sel):
                    continue
                co, si = np.cos(angle[sel]) * scale[sel], np.sin(angle[sel]) * scale[sel]
                px = x[sel, None] + pos[:, 0] * co[:, None] - pos[:, 1] * si[:, None]
                py = y[sel, None] + pos[:, 0] * si[:, None] + pos[:, 1] * co[:, None]
                pz = z[sel, None] + pos[:, 2] * scale[sel, None]
                P.append(np.stack([px, py, pz], -1).reshape(-1, 3))
                T.append(np.tile(uv, (len(sel), 1)))        # без переворота: кончики листьев сверху
                col = np.ones((len(sel), 3))
                if cm is not None:
                    h, w = cm.shape[:2]
                    col = cm[np.clip(((y1 - y[sel]) / (y1 - y0) * h).astype(int), 0, h - 1),
                             np.clip(((x[sel] - x0) / (x1 - x0) * w).astype(int), 0, w - 1)] * mult
                C.append(np.repeat(np.clip(col, 0, 1), len(pos), 0))
                I.append((idx[None, :] + base + len(pos) * np.arange(len(sel), dtype=np.uint32)[:, None]).ravel())
                base += len(pos) * len(sel)
            attrs = {'POSITION': B.add(np.concatenate(P).astype('<f4'), 34962, True),
                     'TEXCOORD_0': B.add(np.concatenate(T).astype('<f4'), 34962),
                     'COLOR_0': B.add(np.concatenate(C).astype('<f4'), 34962)}
            B.add_node('Grass', B.mesh('Grass', attrs, B.add(np.concatenate(I).astype('<u4'), 34963), m), ZUP_TO_YUP)
        total += len(x)
    return total


# ---------------------------------------------------------------- сцена
def export(map_dir, out, global_dir=None, max_tex=1024, ground_size=4096, include_sky=True, grass=0.12):
    sc2 = [f for f in sorted(os.listdir(map_dir)) if f.endswith(('.sc2', '.sc2.dvpl'))]
    want = os.path.basename(os.path.normpath(map_dir)) + '.sc2'
    name = next((f for f in sc2 if f.startswith(want)), sc2[0]).replace('.dvpl', '')
    base = os.path.join(map_dir, name[:-4])
    buf = read(base + '.sc2')
    root, _, _ = load_root(buf, locate_root(buf)[1])
    scg = base + '.scg'
    if not os.path.isfile(scg):                            # load_scg читает файл по пути
        import tempfile
        t = tempfile.NamedTemporaryFile(delete=False); t.write(read(scg)); t.close(); scg = t.name
    groups = {g.id: g for g in load_scg(scg)}
    mats, tex, B = Materials(root['#dataNodes']), Textures(map_dir, global_dir), TexturedGlb(max_tex)
    attrs_cache, mesh_cache, alpha_cache, lightmaps = {}, {}, {}, {}
    stats = collections.Counter()
    landscape, vegetation = [], []

    def billboard(pos, pivot, a):
        """Листья SpeedTree. Как в speedtree-materials-vp.sl: у вершин с pivot4.w > 0
        pivot4.xyz - центр листа, а pos - центр плюс смещение в осях ЭКРАНА."""
        leaf = pivot[:, 3] > 0
        if not leaf.any():
            return
        off = np.where(leaf[:, None], pos - pivot[:, :3], 0).astype('<f4')
        center = np.where(leaf[:, None], pivot[:, :3], pos).astype('<f4')
        # статичная поза для Blender: каждый лист - три вертикальные плоскости крест-накрест
        ang = (center @ np.array([12.9, 78.2, 37.7])) % (2 * np.pi)
        poses = []
        for turn in (0, np.pi / 3, 2 * np.pi / 3):
            flat = np.stack([off[:, 0] * np.cos(ang + turn), off[:, 0] * np.sin(ang + turn), off[:, 1]], 1)
            poses.append(np.where(leaf[:, None], center + flat, pos))
        a['POSITION'] = B.add(np.concatenate(poses).astype('<f4'), 34962, True)
        # для вьювера: настоящий разворот к камере
        a['_PIVOT'] = B.add(np.tile(np.column_stack([center, leaf]), (3, 1)).astype('<f4'), 34962)
        a['_OFFSET'] = B.add(np.tile(off[:, :2], (3, 1)).astype('<f4'), 34962)

    def geometry(gid):
        if gid not in attrs_cache:
            g = groups.get(gid)
            if g is None or g.prim_type != 1:
                attrs_cache[gid] = None
            else:
                p = g.get('pos').astype('<f4')
                a = {'POSITION': B.add(p, 34962, True)}
                # UV берём как есть: так делает шейдер игры (materials-vp.sl)
                copies = 3 if g.has('pivot4') and (g.get('pivot4')[:, 3] > 0).any() else 1
                for src, dst in (('uv0', 'TEXCOORD_0'), ('uv1', 'TEXCOORD_1')):
                    if g.has(src):
                        a[dst] = B.add(np.tile(np.nan_to_num(g.get(src).astype('<f4')), (copies, 1)), 34962)
                if copies > 1:
                    billboard(g.get('pos'), g.get('pivot4'), a)
                indices = np.concatenate([g.indices.astype('<u4') + i * len(p) for i in range(copies)])
                attrs_cache[gid] = (a, B.add(indices.astype('<u4'), 34963))
        return attrs_cache[gid]

    def gltf_material(mat):
        fx = mat['fx'].lower()
        color = [1, 1, 1, 1]
        if mat['flags'].get('FLATCOLOR') and 'flatColor' in mat['props']:
            color = prop(mat['props']['flatColor'])
        if 'water' in fx:
            return B.material('water', None, (0.05, 0.18, 0.22, 0.75), 'BLEND')
        ref = mat['tex'].get('albedo')
        img = tex.load(ref) if ref else None
        if img is None:
            return B.material('missing', None, (0.5, 0.5, 0.5, 1))
        if 'alphamask' in mat['tex'] and any(s in ref.lower() for s in ('waves', 'smoke')):
            mask = tex.load(mat['tex']['alphamask'])         # пена и дым: полупрозрачные, по маске
            if mask is not None:
                alpha = np.asarray(img.getchannel('A'), np.float32) * np.asarray(mask.resize(img.size), np.float32)[..., 0] / 255
                merged = img.copy()
                merged.putalpha(Image.fromarray(alpha.astype(np.uint8)))
                name = ref + '+mask'
                return B.material(os.path.basename(name), B.texture(name, merged, True), list(color[:3]) + [1], 'BLEND')
        if ref not in alpha_cache:
            alpha_cache[ref] = float((np.asarray(img.getchannel('A')) < 100).mean()) > 0.02
        # у обычных материалов альфа часто служит не прозрачностью, поэтому режем только листву и т.п.
        cut = alpha_cache[ref] and any(s in (ref + fx).lower() for s in
                                       ('speedtree', 'grass', 'bush', 'tree', 'fence', 'flower', 'grape', 'wire', 'tros'))
        color = list(color[:3]) + [1]
        return B.material(os.path.basename(ref), B.texture(ref, img, cut), color, 'MASK' if cut else 'OPAQUE')

    def lightmap_info(mat):
        ref = mat['tex'].get('lightmap')
        if not ref or 'uvScale' not in mat['props']:
            return None
        if ref not in lightmaps:
            img = tex.load(ref)
            lightmaps[ref] = None if img is None else B.texture(ref, img)
        if lightmaps[ref] is None:
            return None
        return dict(texture=lightmaps[ref], scale=prop(mat['props']['uvScale']), offset=prop(mat['props']['uvOffset']) if 'uvOffset' in mat['props'] else [0.0, 0.0])

    def add_sky(geo, mat, world, group):
        """Сфера неба в игре радиусом 10 рисуется "на бесконечности"; в GLB раздуваем её до ~1200 м."""
        ref = mat['tex'].get('albedo')
        img = tex.load(ref) if ref else None
        if img is None:
            return
        m = B.material('sky', B.texture(ref, img))
        p = group.get('pos')
        tri = group.indices.reshape(-1, 3).astype('<u4')
        normal = np.cross(p[tri[:, 1]] - p[tri[:, 0]], p[tri[:, 2]] - p[tri[:, 0]])
        if np.median((normal * p[tri].mean(1)).sum(1)) > 0:     # видна только изнутри
            tri = tri[:, ::-1].copy()
        B.materials[m].pop('doubleSided', None)
        matrix = np.eye(4)
        matrix[:3, :3] = world[:3, :3] / np.linalg.norm(world[:3, :3], axis=0) * (1200 / np.abs(p).max())
        B.add_node('Sky', B.mesh('Sky', geo[0], B.add(tri.ravel().copy(), 34963), m), ZUP_TO_YUP @ matrix)
        stats['небо'] += 1

    def walk(node, parent, hidden_parent):
        comps = {c.get('comp.typename'): c for c in (node.get('components') or {}).values() if isinstance(c, dict)}
        t = comps.get('TransformComponent') or {}
        local = np.eye(4)
        if 'tc.localTranslation' in t:
            local = trs(list(t['tc.localTranslation']), list(t['tc.localRotation']), list(t['tc.localScale']))
        world = parent @ local
        nm = str(node.get('name', 'Entity'))
        hidden = hidden_parent or bool(STATE_RE.search(nm))
        rc = comps.get('RenderComponent')
        if rc:
            obj = rc['rc.renderObj']
            kind = obj.get('##name', '')
            if kind == 'Landscape':
                landscape.append((np.frombuffer(obj['bbox'], '<f4').tolist(), obj['hmap'], key(obj.get('matname', 0))))
            elif kind == 'VegetationRenderObject':
                vegetation.append(obj)
            elif kind != 'MapBorderRenderObject' and not hidden and obj.get('ro.flags', 1) & 1:
                batches = obj.get('ro.batches') or {}
                for i in range(obj.get('ro.batchCount', 0)):
                    b = batches.get('%04d' % i)
                    if not b or obj.get('rb%d.lodIndex' % i, -1) not in (0, -1):
                        continue
                    gid, mid = key(b['rb.datasource']), key(b.get('rb.nmatname', 0))
                    mat = mats.get(mid)
                    sky = 'sky' in mat['fx'].lower()
                    if sky and not include_sky:
                        continue
                    geo = geometry(gid)
                    if geo is None:
                        stats['батч без геометрии'] += 1
                        continue
                    if sky:
                        add_sky(geo, mat, world, groups[gid])
                        continue
                    m = gltf_material(mat)
                    if (gid, m) not in mesh_cache:
                        mesh_cache[gid, m] = B.mesh('PG_%d' % gid, geo[0], geo[1], m)
                    lm = lightmap_info(mat)
                    B.add_node(nm, mesh_cache[gid, m], ZUP_TO_YUP @ world, dict(lightmap=lm) if lm else None)
                    stats['объекты'] += 1
                    stats['с lightmap'] += bool(lm)
        for ch in node.get('#hierarchy') or []:
            walk(ch, world, hidden)

    for n in root['#hierarchy']:
        walk(n, np.eye(4), False)

    for bbox, hmap, mid in landscape:
        hpath = os.path.join(map_dir, hmap)
        data = read(hpath)
        if find(hpath) != hpath:
            import tempfile
            t = tempfile.NamedTemporaryFile(delete=False); t.write(data); t.close(); hpath = t.name
        v, tris, uv = terrain_mesh(load_heightmap(hpath), bbox)
        if mid not in mats.raw:                            # matname может быть ключом не из dataNodes
            mid = next((k for k, d in mats.raw.items() if 'tileMask' in (d.get('textures') or {})), 0)
        ground = bake_ground(mats.get(mid), tex, ground_size)
        attrs = {'POSITION': B.add(v, 34962, True), 'TEXCOORD_0': B.add(uv, 34962)}
        if ground is None:
            m = B.material('ground-missing', None, (0.35, 0.3, 0.22, 1))
        else:
            keep, B.max_tex = B.max_tex, ground_size
            m = B.material('ground', B.texture('ground', ground))
            B.max_tex = keep
        B.add_node('Landscape', B.mesh('Landscape', attrs, B.add(tris.ravel(), 34963), m), ZUP_TO_YUP)

    if vegetation and landscape and grass > 0:
        stats['кустиков травы'] = add_grass(B, tex, mats, vegetation, bbox, load_heightmap(hpath), grass)

    B.save(out, dict(lightmapTextures=sorted(v for v in lightmaps.values() if v is not None)))
    print('\n'.join('  %s: %d' % kv for kv in stats.items()))
    print('  готово: %s, %.1f МБ, материалов %d, текстур %d' % (out, os.path.getsize(out) / 2**20, len(B.materials), len(B.textures)))
    report = os.path.splitext(out)[0] + '_missing.txt'
    if not tex.missing and os.path.exists(report):
        os.remove(report)                                  # отчёт прошлого запуска
    if tex.missing:
        with open(report, 'w', encoding='utf-8') as f:
            f.write('\n'.join(sorted(tex.missing)))
        print('  не найдено текстур: %d (список: %s)' % (len(tex.missing), report))
    return stats


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('folder', help='папка карты или папка Maps (с --map)')
    ap.add_argument('--maps-yaml')
    ap.add_argument('--map', help='ключ из maps.yaml, например rudniki')
    ap.add_argument('--global-dir')
    ap.add_argument('--max-tex', type=int, default=1024)
    ap.add_argument('--ground-size', type=int, default=4096)
    ap.add_argument('--no-sky', dest='sky', action='store_false')
    ap.add_argument('--grass', type=float, default=0.12, help='кустиков на м2, 0 - без травы')
    ap.add_argument('-o', '--out', required=True)
    a = ap.parse_args()
    folder = a.folder
    if a.map:
        if not a.maps_yaml:
            ap.error('для --map нужен --maps-yaml')
        import yaml
        with open(a.maps_yaml, encoding='utf-8') as f:
            maps = yaml.safe_load(f)['maps']
        if a.map not in maps:
            ap.error('нет такой карты. Есть: ' + ', '.join(maps))
        folder = os.path.join(folder, os.path.dirname(maps[a.map]['localName']))
    export(folder, a.out, a.global_dir, a.max_tex, a.ground_size, a.sky, a.grass)


if __name__ == '__main__':
    main()
