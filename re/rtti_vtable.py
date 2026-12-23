"""Поиск vtable и списка виртуальных методов по RTTI-имени MSVC (x64 PE).

TypeDescriptor: [+0] vftable, [+8] spare, [+16..] имя вида .?AVClass@Ns@@.
COL: [0] signature=1, [+12] pTypeDescriptor (RVA), [+16] pClassDescriptor (RVA).
vtable: первый qword = VA CompleteObjectLocator; далее qword'ы = VA функций.

Запуск:
  py -3.10 -X utf8 rtti_vtable.py <exe> "Outer::Inner::Class" [...]
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "blitz_replay"))
from blitz_schema.pe_image import Image  # noqa: E402


def decorated(name: str) -> bytes:
    return (".?AV" + "@".join(reversed(name.split("::"))) + "@@").encode()


def find_col(img: Image, name: str) -> dict | None:
    data = img.data
    dec = decorated(name)
    i = data.find(dec + b"\0")
    if i < 0:
        return None
    name_rva = img.offset_to_rva(i)
    if name_rva is None or name_rva < 16:
        return None
    td_rva = name_rva - 16
    td_off = img.rva_to_offset(td_rva)
    vf = struct.unpack_from("<Q", data, td_off)[0]
    if not (img.base <= vf < img.base + 0x6000000):
        return None
    n = struct.pack("<I", td_rva)
    k = data.find(n)
    while k >= 0:
        col_off = k - 12
        sig, off_, cd, ptd, pcd = struct.unpack_from("<5I", data, col_off)
        if sig == 1 and ptd == td_rva:
            col_rva = img.offset_to_rva(col_off)
            # ищем 8-байтный указатель (VA) на COL
            n2 = struct.pack("<Q", img.base + col_rva)
            v = data.find(n2)
            while v >= 0:
                vtable_rva = (img.offset_to_rva(v) or 0) + 8
                off_v = img.rva_to_offset(vtable_rva)
                if off_v is not None:
                    first = struct.unpack_from("<Q", data, off_v)[0]
                    ts = img.base + img.section(".text").rva
                    te = ts + img.section(".text").vsize
                    if ts <= first < te:
                        return {"td": td_rva, "col": col_rva, "vtable": vtable_rva, "off": off_v}
                v = data.find(n2, v + 1)
        k = data.find(n, k + 1)
    return None


def vtable_methods(img: Image, vtable_rva: int, limit: int = 500) -> list[int]:
    off = img.rva_to_offset(vtable_rva)
    if off is None:
        return []
    ts = img.base + img.section(".text").rva
    te = ts + img.section(".text").vsize
    out = []
    for i in range(limit):
        p = off + i * 8
        if p + 8 > len(img.data):
            break
        va = struct.unpack_from("<Q", img.data, p)[0]
        if not (ts <= va < te):
            break
        out.append(va - img.base)
    return out


def main() -> int:
    exe = sys.argv[1]
    img = Image(exe)
    for name in [a for a in sys.argv[2:] if not a.startswith("--")]:
        r = find_col(img, name)
        if not r:
            print(f"{name}: RTTI/vtable не найдены")
            continue
        ms = vtable_methods(img, r["vtable"])
        print(f"\n{name}: td={hex(r['td'])} col={hex(r['col'])} vtable={hex(r['vtable'])} methods={len(ms)}")
        for i, m in enumerate(ms):
            fb = img.function_bounds(m)
            sz = (fb[1] - fb[0]) if fb else 0
            print(f"  [{i:2d}] {hex(m)}  size={sz}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
