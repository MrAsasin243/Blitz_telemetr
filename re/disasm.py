"""Дизассемблер участков tanksblitz.exe через capstone (Python 3.10, где он есть).

Запуск:
  py -3.10 -X utf8 disasm.py <exe> <rva_start> [<rva_end>]
  py -3.10 -X utf8 disasm.py <exe> func <rva> [count_instructions]
Если end не задан, печатается граница функции из .pdata.
RIP-relative ссылки на строки показываются комментарием.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "blitz_replay"))

from blitz_schema.pe_image import Image  # noqa: E402


def cstr(img: Image, rva: int, limit: int = 160) -> str | None:
    off = img.rva_to_offset(rva)
    if off is None or not (0 <= off < len(img.data)):
        return None
    raw = img.data[off:off + limit]
    if not raw or not (32 <= raw[0] < 127):
        return None
    out = bytearray()
    for b in raw:
        if b == 0:
            break
        if b in (9, 10, 13):
            out.append(32)
        elif 32 <= b < 127:
            out.append(b)
        else:
            return None
    return out.decode("ascii", "replace")


def disasm(img: Image, start: int, end: int, md):
    text = img.section(".text")
    base = img.base
    off = img.rva_to_offset(start)
    code = img.data[off:off + (end - start)]
    for ins in md.disasm(code, base + start):
        rva = ins.address - base
        note = ""
        if "rip" in ins.op_str:
            import re
            m = re.search(r"rip ([+-]) (0x[0-9a-f]+)", ins.op_str)
            if m:
                disp = int(m.group(2), 16)
                if m.group(1) == "-":
                    disp = -disp
                target = rva + ins.size + disp
                s = cstr(img, target)
                if s:
                    note = f"  ; {hex(target)} {s!r}"
                else:
                    note = f"  ; {hex(target)}"
        print(f"{rva:08x}: {ins.mnemonic:8s} {ins.op_str}{note}")


def main() -> int:
    try:
        from capstone import Cs, CS_ARCH_X86, CS_MODE_64
    except ImportError:
        print("нужен capstone (pip install capstone)", file=sys.stderr)
        return 2
    exe = sys.argv[1]
    img = Image(exe)
    md = Cs(CS_ARCH_X86, CS_MODE_64)
    md.detail = False
    if len(sys.argv) >= 4 and sys.argv[2] == "func":
        rva = int(sys.argv[3], 16)
        fb = img.function_bounds(rva)
        if not fb:
            print("функция не найдена в .pdata", file=sys.stderr)
            return 1
        start, end = fb
        print(f"; функция {hex(start)}..{hex(end)} ({end - start} байт)")
    else:
        start = int(sys.argv[2], 16)
        if len(sys.argv) >= 4:
            end = int(sys.argv[3], 16)
        else:
            fb = img.function_bounds(start)
            if not fb:
                print("укажите end", file=sys.stderr)
                return 1
            start, end = fb
    disasm(img, start, end, md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
