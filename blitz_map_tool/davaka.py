"""KeyedArchive v1 / VariantType reader. Спецификация: Sources/Internal/FileSystem/{KeyedArchive,VariantType}.cpp
v1: 'KA' u16 ver=1, u32 count, затем пары (VariantType key, VariantType value).
VariantType: u8 type, затем payload (см. eVariantType в VariantType.h)."""
import struct

T_NONE,T_BOOL,T_INT32,T_FLOAT,T_STRING,T_WSTRING,T_BYTES,T_UINT32,T_KA,T_INT64,T_UINT64,\
T_VEC2,T_VEC3,T_VEC4,T_MAT2,T_MAT3,T_MAT4,T_COLOR,T_FASTNAME,T_AABB,T_FILEPATH,T_F64,\
T_INT8,T_UINT8,T_INT16,T_UINT16 = range(26)

FIXED = {T_BOOL:('<?',1),T_INT32:('<i',4),T_FLOAT:('<f',4),T_UINT32:('<I',4),T_INT64:('<q',8),T_UINT64:('<Q',8),
         T_VEC2:('<2f',8),T_VEC3:('<3f',12),T_VEC4:('<4f',16),T_MAT2:('<4f',16),T_MAT3:('<9f',36),T_MAT4:('<16f',64),
         T_COLOR:('<4f',16),T_AABB:('<6f',24),T_F64:('<d',8),T_INT8:('<b',1),T_UINT8:('<B',1),T_INT16:('<h',2),T_UINT16:('<H',2)}

class Reader:
    def __init__(self, buf, pos=0): self.b, self.p = buf, pos
    def u8(self):  v=self.b[self.p]; self.p+=1; return v
    def u16(self): v=struct.unpack_from('<H',self.b,self.p)[0]; self.p+=2; return v
    def u32(self): v=struct.unpack_from('<I',self.b,self.p)[0]; self.p+=4; return v
    def raw(self,n): v=self.b[self.p:self.p+n]; assert len(v)==n; self.p+=n; return v

def read_variant(r):
    t = r.u8()
    if t == T_NONE: return None
    if t in FIXED:
        f, n = FIXED[t]; v = struct.unpack_from(f, r.b, r.p); r.p += n
        return v[0] if len(v)==1 else v
    if t in (T_STRING, T_FASTNAME, T_FILEPATH):
        n = r.u32(); s = bytes(r.raw(n)); return s.split(b'\0')[0].decode('utf-8','replace')
    if t == T_WSTRING:
        n = r.u32(); return bytes(r.raw(4*n)).decode('utf-32le','replace')
    if t == T_BYTES:
        n = r.u32(); return bytes(r.raw(n))
    if t == T_KA:
        n = r.u32(); sub = Reader(r.raw(n)); return read_ka_v1(sub)
    raise ValueError('unknown variant type %d at %d' % (t, r.p))

def read_ka_v1(r):
    assert bytes(r.raw(2)) == b'KA', 'no KA magic'
    ver = r.u16(); assert ver == 1, 'KA version %d' % ver
    n = r.u32(); d = {}
    for _ in range(n):
        k = read_variant(r); v = read_variant(r); d[k] = v
    return d
