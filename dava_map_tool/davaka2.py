"""KeyedArchive v2 (формат из игры, в исходниках репозитория ОТСУТСТВУЕТ — восстановлен экспериментально).
Корневой архив:  'KA' u8 ver=2, u8 flag=0, u32 N, N*(u16 len + utf8), N*u32 hash(строки), затем тело (u32 count + items).
Вложенный (тип 8): 'KA' u8 ver=2, u8 flag=1, u32 count, items.
item = u32 key_hash + variant. Строковые варианты хранят u32 hash строки (поиск в таблице корня).
Типы 0..25 — как eVariantType; 27 — массив (u32 count + variant'ы)."""
import struct
from davaka import FIXED, T_NONE, T_STRING, T_WSTRING, T_BYTES, T_KA, T_FASTNAME, T_FILEPATH

T_ARRAY = 27
T_TRANSFORM = 29   # position(3f) scale(3f) rotation quaternion(4f) = 40 байт (подтверждено нормой кватерниона ~1)

class StrTable:
    def __init__(self, strs, hashes):
        self.strs = strs; self.h2s = dict(zip(hashes, strs))
    def name(self, h): return self.h2s.get(h, '<?%08x>' % h)

class R2:
    def __init__(self, b, p=0, end=None): self.b=b; self.p=p; self.end = len(b) if end is None else end
    def u32(self): v=struct.unpack_from('<I',self.b,self.p)[0]; self.p+=4; return v
    def u8(self): v=self.b[self.p]; self.p+=1; return v
    def u16(self): v=struct.unpack_from('<H',self.b,self.p)[0]; self.p+=2; return v

def read_variant(r, tab, unknown_ok=False):
    t = r.u8()
    if t == T_NONE: return None
    if t in FIXED:
        f, n = FIXED[t]; v = struct.unpack_from(f, r.b, r.p); r.p += n
        return v[0] if len(v)==1 else v
    if t in (T_STRING, T_FASTNAME, T_FILEPATH):
        return tab.name(r.u32())
    if t == T_BYTES:
        n = r.u32(); v = bytes(r.b[r.p:r.p+n]); r.p += n; return v
    if t == T_KA:
        n = r.u32(); sub = R2(r.b, r.p, r.p+n); v = read_ka(sub, tab); r.p += n; return v
    if t == T_TRANSFORM:
        v = struct.unpack_from('<10f', r.b, r.p); r.p += 40; return ('TRANSFORM', v[0:3], v[3:6], v[6:10])
    if t == T_ARRAY:
        n = r.u32(); return [read_variant(r, tab) for _ in range(n)]
    raise ValueError('unknown variant type %d at 0x%x' % (t, r.p-1))

def read_ka(r, tab):
    assert r.b[r.p:r.p+2] == b'KA', 'no KA at 0x%x' % r.p
    r.p += 2; ver = r.u8(); flag = r.u8(); assert ver == 2, ver
    if flag == 0xFF: return {}          # пустой архив: 'KA' 02 FF (4 байта, без счётчика)
    n = r.u32(); d = {}
    for _ in range(n):
        k = tab.name(r.u32()); d[k] = read_variant(r, tab)
    return d

def load_root(buf, pos):
    """pos указывает на 'KA' корневого архива. Возвращает (dict, StrTable)."""
    assert buf[pos:pos+2] == b'KA' and buf[pos+2] == 2
    p = pos+4; N = struct.unpack_from('<I', buf, p)[0]; p += 4
    strs = []
    for _ in range(N):
        l = struct.unpack_from('<H', buf, p)[0]; p += 2; strs.append(buf[p:p+l].decode('utf-8','replace')); p += l
    hs = struct.unpack_from('<%dI' % N, buf, p); p += 4*N
    tab = StrTable(strs, hs)
    r = R2(buf, p)
    n = r.u32(); d = {}
    for _ in range(n):
        k = tab.name(r.u32()); d[k] = read_variant(r, tab)
    return d, tab, r.p
