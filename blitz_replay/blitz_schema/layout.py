"""Таблицы методов и свойств сущностей: эмуляция функций getXxxStreamSize.

Клиент содержит для каждого класса сущности (Vehicle, Avatar, ...) сгенерированные
функции `Класс::getMethodStreamSize(id)` и `Класс::getPropertyStreamSize(id)`.
Они возвращают размер аргументов метода (или свойства) в байтах: -1 и -2 — переменная
длина. Функции маленькие и без побочных эффектов, поэтому мы просто выполняем их
эмулятором для каждого id и читаем ответ. Это не зависит от того, как именно
компилятор разложил switch в конкретной версии.
"""

from __future__ import annotations

import struct

from .pe_image import Image

CLASSES = [
    "OfflineEntity", "Account", "DetachedTurret", "KineticObject",
    "AreaDestructibles", "Avatar", "Login", "Flock", "Vehicle", "FlockExotic",
]
KINDS = (("methods", "Method"), ("properties", "Property"))
MAX_ID = 256

_STACK = 0x10000000
_RETURN = 0x20000000


def _build_emulator(image: Image):
    from unicorn import UC_ARCH_X86, UC_MODE_64, UC_PROT_ALL, Uc

    uc = Uc(UC_ARCH_X86, UC_MODE_64)
    page = 0x1000
    for s in image.sections:
        size = (max(s.vsize, s.raw_size) + page - 1) // page * page
        uc.mem_map(image.base + s.rva, size, UC_PROT_ALL)
        uc.mem_write(image.base + s.rva, image.data[s.raw_offset:s.raw_offset + s.raw_size])
    uc.mem_map(_STACK, 0x100000, UC_PROT_ALL)
    uc.mem_map(_RETURN, page, UC_PROT_ALL)
    uc.mem_write(_RETURN, b"\xc3")
    return uc


def _call(uc, image: Image, func_rva: int, ident: int) -> int | None:
    """Результат функции для id или None, если она ушла в обработку ошибки."""
    from unicorn import UC_HOOK_CODE
    from unicorn.x86_const import UC_X86_REG_EAX, UC_X86_REG_RCX, UC_X86_REG_RDX, UC_X86_REG_RSP

    failed = {"value": False}
    start = image.base + func_rva

    def on_instruction(emu, address, size, _):
        op = bytes(emu.mem_read(address, 2))
        # любой вызов функции = «неизвестный id» (логирование ошибки)
        if op[0] == 0xE8 or (op[0] == 0xFF and (op[1] >> 3) & 7 in (2, 3)):
            failed["value"] = True
            emu.emu_stop()

    hook = uc.hook_add(UC_HOOK_CODE, on_instruction, begin=start, end=start + 0x2000)
    sp = _STACK + 0x80000
    uc.mem_write(sp, struct.pack("<Q", _RETURN))
    uc.reg_write(UC_X86_REG_RSP, sp)
    uc.reg_write(UC_X86_REG_RCX, _STACK + 0x100)  # this
    uc.reg_write(UC_X86_REG_RDX, ident)
    try:
        uc.emu_start(start, _RETURN, count=400)
    except Exception:  # noqa: BLE001 - любое падение эмуляции = «не знаем»
        failed["value"] = True
    uc.hook_del(hook)
    if failed["value"]:
        return None
    value = uc.reg_read(UC_X86_REG_EAX)
    return value - (1 << 32) if value >= 1 << 31 else value


def extract_layout(image: Image, progress=None) -> dict:
    """{класс: {'methods': {id: размер}, 'properties': {id: размер}}}."""
    uc = _build_emulator(image)
    layout: dict = {}
    for cls in CLASSES:
        layout[cls] = {}
        for key, word in KINDS:
            marker = f"{cls}::get{word}StreamSize: Unknown {word.lower()} %d"
            text = image.find_cstring(marker)
            refs = image.code_xrefs(text) if text else []
            bounds = image.function_bounds(refs[0]) if refs else None
            if bounds is None:
                layout[cls][key] = None  # класса нет в этой версии клиента
                continue
            table = {}
            for ident in range(MAX_ID):
                size = _call(uc, image, bounds[0], ident)
                if size is not None:
                    table[str(ident)] = size
            layout[cls][key] = table
            if progress:
                progress(cls, key, len(table))
    return layout
