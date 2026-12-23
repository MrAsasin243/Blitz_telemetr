"""Минимальный разбор PE (Windows .exe) без внешних библиотек."""

from __future__ import annotations

import bisect
import re
import struct
from dataclasses import dataclass
from pathlib import Path


class ImageError(ValueError):
    """Файл не похож на 64-битный PE."""


@dataclass(frozen=True)
class Section:
    name: str
    rva: int
    vsize: int
    raw_offset: int
    raw_size: int


class Image:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.data = self.path.read_bytes()
        d = self.data
        if d[:2] != b"MZ":
            raise ImageError("нет сигнатуры MZ")
        pe = struct.unpack_from("<I", d, 0x3C)[0]
        if d[pe:pe + 4] != b"PE\0\0":
            raise ImageError("нет сигнатуры PE")
        machine, count = struct.unpack_from("<HH", d, pe + 4)
        if machine != 0x8664:
            raise ImageError("ожидался 64-битный exe (x86-64)")
        opt_size = struct.unpack_from("<H", d, pe + 20)[0]
        opt = pe + 24
        if struct.unpack_from("<H", d, opt)[0] != 0x20B:
            raise ImageError("ожидался PE32+")
        self.base = struct.unpack_from("<Q", d, opt + 24)[0]
        table = opt + opt_size
        self.sections: list[Section] = []
        for i in range(count):
            name, vsize, rva, rsize, roff = struct.unpack_from("<8sIIII", d, table + i * 40)
            self.sections.append(
                Section(name.rstrip(b"\0").decode("ascii", "replace"), rva, vsize, roff, rsize)
            )
        self._functions: list[tuple[int, int]] | None = None

    # --- адреса -----------------------------------------------------------

    def section(self, name: str) -> Section:
        for s in self.sections:
            if s.name == name:
                return s
        raise ImageError(f"нет секции {name}")

    def rva_to_offset(self, rva: int) -> int | None:
        for s in self.sections:
            if s.rva <= rva < s.rva + max(s.vsize, s.raw_size):
                return rva - s.rva + s.raw_offset
        return None

    def offset_to_rva(self, offset: int) -> int | None:
        for s in self.sections:
            if s.raw_offset <= offset < s.raw_offset + s.raw_size:
                return offset - s.raw_offset + s.rva
        return None

    # --- поиск ------------------------------------------------------------

    def find_cstring(self, text: str) -> int | None:
        """RVA строки `text`. Клиент хранит сообщения как «текст\\n\\0» или «текст\\0»."""
        raw = text.encode()
        for tail in (b"\n\0", b"\0"):
            offset = self.data.find(raw + tail)
            if offset >= 0:
                return self.offset_to_rva(offset)
        return None

    def code_xrefs(self, target_rva: int) -> list[int]:
        """RVA инструкций `lea reg, [rip+disp]`, указывающих на target_rva."""
        text = self.section(".text")
        code = self.data[text.raw_offset:text.raw_offset + text.raw_size]
        found = []
        for m in re.finditer(rb"[\x48\x4c]\x8d[\x05\x0d\x15\x1d\x25\x2d\x35\x3d]", code):
            p = m.start()
            disp = struct.unpack_from("<i", code, p + 3)[0]
            if text.rva + p + 7 + disp == target_rva:
                found.append(text.rva + p)
        return found

    def function_bounds(self, rva: int) -> tuple[int, int] | None:
        """Границы функции по таблице исключений .pdata."""
        if self._functions is None:
            s = self.section(".pdata")
            raw = self.data[s.raw_offset:s.raw_offset + s.vsize]
            self._functions = sorted(
                struct.unpack_from("<II", raw, i)[:2] for i in range(0, len(raw) - 11, 12)
            )
            self._starts = [f[0] for f in self._functions]
        i = bisect.bisect_right(self._starts, rva) - 1
        if i >= 0 and self._functions[i][0] <= rva < self._functions[i][1]:
            return self._functions[i]
        return None

    def detect_version(self) -> str | None:
        """Строка версии вида 26.12.1_ruby (как в заголовке реплея)."""
        counts: dict[bytes, int] = {}
        for m in re.finditer(rb"(?<![\d.])(\d{1,2}\.\d{1,2}\.\d{1,2}_[a-z]+)\b", self.data):
            counts[m.group(1)] = counts.get(m.group(1), 0) + 1
        if not counts:
            return None
        return max(counts, key=counts.get).decode()
