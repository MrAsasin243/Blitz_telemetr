"""Мир <-> миникарта.

Мир: координаты игры X (восток), Y (север) в метрах, Z - высота. В Blender они же.
Миникарта: пиксели (u вправо, v вниз) картинки MiniMapSmall, обрезанной по альфе.

  python mapcoords.py fit ПАПКА_КАРТЫ MiniMapSmall_2x.webp [--zone rd0]
      подбирает коэффициенты под карту, пишет <карта>_minimap.json и картинку проверки
  python mapcoords.py to-map  <json> X Y
  python mapcoords.py to-world <json> u v
"""
import json, os, sys
import numpy as np
from PIL import Image, ImageDraw


class MiniMap:
    """u = sx*X + tx,  v = ty - sy*Y. Коэффициенты хранятся в долях ширины картинки,
    поэтому подходят и для обычной, и для @2x, и для растянутой на экране."""

    def __init__(self, width, height=None, bbox=(-300, -300, 300, 300), calib=None):
        self.w, self.h = width, height or width
        if calib is None:                                  # без калибровки: весь ландшафт внутри рамки в 1 px из 327
            x0, y0, x1, y1 = bbox
            k = 325 / 327
            calib = [k / (x1 - x0), k / (y1 - y0), 1 / 327 - x0 * k / (x1 - x0), 1 / 327 + y1 * k / (y1 - y0)]
        self.sx, self.sy, self.tx, self.ty = calib

    def to_map(self, X, Y):
        return (self.sx * X + self.tx) * self.w, (self.ty - self.sy * Y) * self.h

    def to_world(self, u, v):
        return (u / self.w - self.tx) / self.sx, (self.ty - v / self.h) / self.sy


def fit(map_dir, image_path, zone=None):
    from scipy.ndimage import (distance_transform_edt as edt, median_filter, binary_erosion,
                               binary_fill_holes, binary_closing)
    from scipy.optimize import differential_evolution
    from schema import load, parse, survey
    from polygongroup import load_scg
    from heightmap import load_heightmap
    from textured import read
    import tempfile

    root, base = load(map_dir)
    borders, every, _ = survey(root)
    zone = zone if zone in every else (borders[0] if borders else 'none')
    path = base + '.scg'
    if not os.path.isfile(path):
        t = tempfile.NamedTemporaryFile(delete=False); t.write(read(path)); t.close(); path = t.name
    objects, _, _, _, _, land = parse(root, {g.id: g for g in load_scg(path)}, zone)
    bb, hmap = land[0]
    x0, y0, z0, x1, y1, z1 = bb

    # контуры миникарты: пиксели заметно синее своего окружения
    im = Image.open(image_path).convert('RGBA')
    im = im.crop(im.getchannel('A').getbbox())
    size = im.width
    a = np.array(im.resize((327, 327), Image.BICUBIC), float)
    k = a[..., 2] - a[..., 0]
    line = (k - median_filter(k, 7)) > 14
    line[:4] = line[-4:] = False
    line[:, :4] = line[:, -4:] = False
    dist = np.minimum(edt(~line), 3.0)

    # контуры мира: неразрушаемые объекты (камни, дома)
    n = 1200
    cell = np.array([(x1 - x0) / n, (y1 - y0) / n])
    mask = Image.new('1', (n, n))
    draw = ImageDraw.Draw(mask)
    for layer, tris in objects:
        if layer == 'неразрушаемые':
            for t in (tris[..., :2] - (x0, y0)) / cell:
                draw.polygon([tuple(p) for p in t], fill=1, outline=1)
    solid = binary_fill_holes(binary_closing(np.array(mask), iterations=2))
    yy, xx = np.nonzero(solid & ~binary_erosion(solid))
    pts = np.stack([x0 + (xx + 0.5) * cell[0], y0 + (yy + 0.5) * cell[1]], 1)
    if len(pts) < 100:
        raise SystemExit('мало объектов для подгонки')
    pts = pts[np.random.default_rng(0).permutation(len(pts))[:4000]]

    def cost(q):
        sx, sy, tx, ty = q
        u, v = sx * pts[:, 0] + tx, ty - sy * pts[:, 1]
        ok = (u >= 0) & (u < 327) & (v >= 0) & (v < 327)
        r = np.full(len(u), 3.0)
        r[ok] = dist[v[ok].astype(int), u[ok].astype(int)]
        return r.mean()

    s = 327 / (x1 - x0)
    res = differential_evolution(cost, [(0.75 * s, 1.5 * s)] * 2 + [(90, 240)] * 2, seed=1,
                                 popsize=40, maxiter=200, tol=1e-8)
    sx, sy, tx, ty = res.x
    calib = [sx / 327, sy / 327, tx / 327, ty / 327]
    name = os.path.basename(base)
    data = dict(map=name, image_size=size, bbox=[x0, y0, x1, y1], calib=calib, error_px_of_327=round(float(res.fun), 3))
    with open(name + '_minimap.json', 'w') as f:
        json.dump(data, f, indent=1)

    check = im.resize((981, 981), Image.NEAREST).convert('RGB')
    draw = ImageDraw.Draw(check)
    m = MiniMap(981, calib=calib)
    for X, Y in pts:
        draw.point(m.to_map(X, Y), fill=(255, 60, 60))
    check.save(name + '_minimap_check.png')
    print(json.dumps(data))
    if res.fun > 1.5:
        print('ВНИМАНИЕ: большая ошибка, проверьте картинку - возможно, миникарта от другой карты')


if __name__ == '__main__':
    args = sys.argv[1:]
    if args[:1] == ['fit']:
        zone = args[args.index('--zone') + 1] if '--zone' in args else None
        fit(args[1], args[2], zone)
    elif args[:1] in (['to-map'], ['to-world']):
        with open(args[1]) as f:
            d = json.load(f)
        m = MiniMap(d['image_size'], bbox=d['bbox'], calib=d['calib'])
        func = m.to_map if args[0] == 'to-map' else m.to_world
        print('%.2f %.2f' % func(float(args[2]), float(args[3])))
    else:
        print(__doc__)
