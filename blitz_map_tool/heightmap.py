"""Декодер DAVA .heightmap (Heightmap::Load, Sources/Internal/Render/Highlevel/Heightmap.cpp).
Формат: int32 size, int32 tileSize, затем size*size uint16 LE, записанные тайлами tileSize x tileSize
(тайлы в порядке row-major, внутри тайла строки подряд)."""
import struct, numpy as np

def load_heightmap(path):
    raw = open(path, 'rb').read()
    size, tile = struct.unpack_from('<ii', raw, 0)
    assert size > 0 and tile > 0 and size % tile == 0, (size, tile)
    assert len(raw) == 8 + size*size*2, (len(raw), size)
    a = np.frombuffer(raw, dtype='<u2', offset=8)
    nb = size // tile
    # (blockRow, blockCol, tileRow, tileCol) -> (blockRow, tileRow, blockCol, tileCol)
    a = a.reshape(nb, nb, tile, tile).transpose(0, 2, 1, 3).reshape(size, size)
    return a  # a[y, x], как data[x + y*size] в движке

def to_world(hm, bbox_min, bbox_max):
    """Вершины как Heightmap::GetPoint: x = min.x + x/size*(max.x-min.x), z = min.z + h/65535*(max.z-min.z)"""
    size = hm.shape[0]
    xs = bbox_min[0] + np.arange(size)/size*(bbox_max[0]-bbox_min[0])
    ys = bbox_min[1] + np.arange(size)/size*(bbox_max[1]-bbox_min[1])
    zs = bbox_min[2] + hm.astype(np.float64)/65535.0*(bbox_max[2]-bbox_min[2])
    return xs, ys, zs

if __name__ == '__main__':
    import sys
    hm = load_heightmap(sys.argv[1])
    print('shape', hm.shape, 'dtype', hm.dtype)
    print('min/max/mean', hm.min(), hm.max(), round(hm.mean(),1))
    pct = np.percentile(hm, [1,5,25,50,75,95,99])
    print('percentiles 1/5/25/50/75/95/99', pct)
    # непрерывность: средний |dx| для проверки правильности порядка тайлов
    dx = np.abs(np.diff(hm.astype(np.int32), axis=1)).mean()
    dy = np.abs(np.diff(hm.astype(np.int32), axis=0)).mean()
    print('mean |d/dx|, |d/dy| =', round(dx,2), round(dy,2))
    # контроль: если бы тайлы читались неправильно (плоский порядок), гладкость была бы хуже
    raw = np.frombuffer(open(sys.argv[1],'rb').read(), dtype='<u2', offset=8).reshape(512,512).astype(np.int32)
    print('naive (no-tile) |d/dx|, |d/dy| =', round(np.abs(np.diff(raw,axis=1)).mean(),2), round(np.abs(np.diff(raw,axis=0)).mean(),2))
