"""Извлечение зарегистрированных Automation-команд из tanksblitz.exe.

Ищет все вызовы функции-регистратора (по умолчанию 0x14120ca38, найдена в
SAutomationBattleApi-регистраторе 0x11ded9a) и достаёт строку-имя команды
(аргумент rdx = lea rdx, [rip+...]) и адрес билдера (r8 = lea r8, [rip+...]).

Запуск: py -3.10 -X utf8 auto_commands.py <exe> [rva_registrar]
"""
from __future__ import annotations

import re
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "blitz_replay"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from blitz_schema.pe_image import Image  # noqa: E402
from disasm import cstr  # noqa: E402


def main() -> int:
    from capstone import Cs, CS_ARCH_X86, CS_MODE_64

    exe = sys.argv[1]
    registrar = int(sys.argv[2], 16) if len(sys.argv) > 2 else 0x14120ca38
    img = Image(exe)
    md = Cs(CS_ARCH_X86, CS_MODE_64)
    md.detail = True

    text = img.section(".text")
    code_off = text.raw_offset
    code = img.data[code_off:code_off + text.raw_size]
    base = img.base

    # все e8-вызовы registrar
    calls = []
    for m in re.finditer(b"\xe8", code):
        p = m.start()
        if p + 5 > len(code):
            break
        rel = struct.unpack_from("<i", code, p + 1)[0]
        target = text.rva + p + 5 + rel
        if target == registrar - base:
            calls.append(text.rva + p)
    print(f"# calls to {hex(registrar)}: {len(calls)}")

    results = []
    for call_rva in calls:
        # дизассемблируем окно назад (до 0x120 байт, с выравниванием на границу инструкции)
        fb = img.function_bounds(call_rva)
        start = max((fb[0] if fb else call_rva - 0x120), call_rva - 0x140)
        off = img.rva_to_offset(start) - code_off
        chunk = code[off:off + (call_rva - start) + 5]
        insns = list(md.disasm(chunk, base + start))
        # оставляем инструкции до call и ищем последние lea rdx/r8 с rip-rel
        name = None
        builder = None
        for ins in insns:
            if ins.address - base > call_rva:
                break
            if ins.mnemonic == "lea" and len(ins.operands) == 2:
                op0 = ins.operands[0].reg
                reg = md.reg_name(op0)
                if ins.operands[1].type == 3 and ins.operands[1].mem.base == 41:  # X86_REG_RIP
                    target = ins.address + ins.size + ins.operands[1].mem.disp - base
                    if reg == "rdx":
                        s = cstr(img, target)
                        if s:
                            name = s
                    elif reg == "r8":
                        builder = target
        results.append((call_rva, name, builder, fb))

    results.sort()
    for call_rva, name, builder, fb in results:
        print(f"{call_rva:08x}  {name!s:<48} builder={hex(builder) if builder else None}  func={hex(fb[0]) if fb else None}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
