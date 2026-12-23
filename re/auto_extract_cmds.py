"""Список automation-команд из функций-регистраторов (диассемблирование диапазона).

Запуск: py -3.10 -X utf8 auto_extract_cmds.py <exe> <start_rva> <end_rva> [...]
Ищет lea rdx, [rip+...] -> строка; рядом (в пределах 40 байт) lea r8, [rip+...] -> билдер.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "blitz_replay"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from blitz_schema.pe_image import Image  # noqa: E402
from disasm import cstr  # noqa: E402

CMD_RE = re.compile(r"^[a-z][a-z0-9_]{2,60}$")


def scan_range(img: Image, md, start: int, end: int, base: int) -> None:
    off = img.rva_to_offset(start)
    code = img.data[off:off + (end - start)]
    insns = list(md.disasm(code, base + start))
    last_r8 = None
    last_r8_insn = None
    for i, ins in enumerate(insns):
        if ins.mnemonic == "lea" and len(ins.operands) == 2 and ins.operands[1].type == 3 \
                and ins.operands[1].mem.base == 41:
            reg = md.reg_name(ins.operands[0].reg)
            target = (ins.address + ins.size + ins.operands[1].mem.disp) - base
            if reg == "r8" or reg == "r9":
                last_r8 = target
                last_r8_insn = i
                continue
            if reg == "rdx":
                s = cstr(img, target)
                if s and CMD_RE.match(s):
                    builder = None
                    if last_r8 is not None and last_r8_insn is not None and i - last_r8_insn <= 12:
                        builder = last_r8
                    print(f"{ins.address - base:08x}  {s:<44} builder={hex(builder) if builder else '-'}")
                continue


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
        print(f"### {hex(start)}..{hex(end)}")
        scan_range(img, md, start, end, img.base)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
