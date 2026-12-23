"""Строки, на которые ссылается диапазон кода (capstone rip-relative).

Запуск: py -3.10 -X utf8 func_strings.py <exe> <start_rva> <end_rva> [...]
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "blitz_replay"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from blitz_schema.pe_image import Image  # noqa: E402
from disasm import cstr  # noqa: E402


def main() -> int:
    from capstone import Cs, CS_ARCH_X86, CS_MODE_64
    exe = sys.argv[1]
    img = Image(exe)
    md = Cs(CS_ARCH_X86, CS_MODE_64)
    md.detail = True
    args = sys.argv[2:]
    for k in range(0, len(args), 2):
        start = int(args[k], 16)
        end = int(args[k + 1], 16)
        off = img.rva_to_offset(start)
        code = img.data[off:off + (end - start)]
        print(f"### {hex(start)}..{hex(end)}")
        for ins in md.disasm(code, img.base + start):
            for op in ins.operands:
                if op.type == 3 and op.mem.base == 41:  # RIP
                    target = ins.address + ins.size + op.mem.disp - img.base
                    s = cstr(img, target)
                    if s:
                        print(f"  {ins.address - img.base:08x}: {s!r}")
                    elif 0x3500000 <= target < 0x4a60000:
                        # возможно указатель/таблица
                        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
