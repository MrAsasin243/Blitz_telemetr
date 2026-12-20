"""PolygonGroup из .scg. Спецификация: Sources/Internal/Render/3D/PolygonGroup.cpp (LoadPolygonData,
UpdateDataPointersAndStreams) и Render/RenderBase.h (eVertexFormat, GetVertexSize).
.scg = 'SCPG' u32 ver=1, u32 count, u32 count, затем count подряд идущих KeyedArchive v1 (##name=PolygonGroup)."""
import struct, numpy as np
from davaka import Reader, read_ka_v1

# порядок потоков в вершине — как в UpdateDataPointersAndStreams: (флаг, имя, float-компонент)
STREAMS = [(1<<0,'pos',3),(1<<1,'normal',3),(1<<2,'color',None),(1<<3,'uv0',2),(1<<4,'uv1',2),(1<<5,'uv2',2),(1<<6,'uv3',2),
           (1<<7,'tangent',3),(1<<8,'binormal',3),(1<<9,'hard_joint',1),(1<<10,'pivot4',4),(1<<11,'pivot3_depr',3),
           (1<<12,'flex',1),(1<<13,'angle_sincos',2),(1<<14,'joint_idx',4),(1<<15,'joint_w',4),
           (1<<16,'cube0',3),(1<<17,'cube1',3),(1<<18,'cube2',3),(1<<19,'cube3',3)]

def vertex_layout(fmt):
    off, lay = 0, {}
    for flag, name, n in STREAMS:
        if fmt & flag:
            size = 4 if n is None else 4*n
            lay[name] = (off, n); off += size
    return lay, off

class PolygonGroup:
    __slots__ = ('id','fmt','vcount','icount','prim_type','prim_count','packing','index_fmt','data','indices','stride','lay')
    def get(self, name):
        off, n = self.lay[name]
        if n is None:
            return np.ndarray((self.vcount,), '<u4', self.data, off, (self.stride,))
        return np.ndarray((self.vcount, n), '<f4', self.data, off, (self.stride, 4))
    def has(self, name): return name in self.lay

def load_scg(path):
    buf = open(path,'rb').read()
    assert buf[:4] == b'SCPG'
    ver, c1, c2 = struct.unpack_from('<III', buf, 4)
    assert ver == 1 and c1 == c2
    r = Reader(buf, 16); groups = []
    for _ in range(c1):
        d = read_ka_v1(r); assert d['##name'] == 'PolygonGroup'
        g = PolygonGroup()
        g.id = struct.unpack('<Q', d['#id'])[0] if len(d['#id'])==8 else int.from_bytes(d['#id'],'little')
        g.fmt = d['vertexFormat']; g.vcount = d['vertexCount']; g.icount = d['indexCount']
        g.prim_type = d.get('rhi_primitiveType', 1); g.prim_count = d.get('primitiveCount')
        g.packing = d.get('packing', 0); g.index_fmt = d.get('indexFormat', 0)
        g.lay, g.stride = vertex_layout(g.fmt)
        assert g.packing == 0, 'packed vertices not supported'
        assert len(d['vertices']) == g.vcount*g.stride, (len(d['vertices']), g.vcount, g.stride)
        g.data = d['vertices']
        assert g.index_fmt == 0 and len(d['indices']) == g.icount*2
        g.indices = np.frombuffer(d['indices'], '<u2')
        groups.append(g)
    assert r.p == len(buf)
    return groups
