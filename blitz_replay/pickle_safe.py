"""Безопасное извлечение protobuf-полезной нагрузки из battle_results.dat.

Файл battle_results.dat — это pickle-кортеж:

    PROTO 2
    LONG1 <arenaUniqueId>
    BINSTRING <protobuf>
    TUPLE2
    BINPUT 1
    STOP

Здесь реализован только разбор этой структуры. Интерпретатор pickle
не используется, произвольный код из файла не исполняется.
"""

from __future__ import annotations

import struct

PROTO = 0x80
LONG1 = 0x8A
INT = 0x49
LONG = 0x4C
BINSTRING = 0x54
TUPLE2 = 0x86
BINPUT = 0x71
LONG_BINPUT = 0x72
STOP = 0x2E


class PickleFormatError(ValueError):
    """battle_results.dat не соответствует ожидаемому формату."""


def parse_battle_results_dat(data: bytes) -> tuple[int, bytes]:
    """Возвращает (arenaUniqueId, protobuf-байты).

    Хвост pickle (TUPLE2/BINPUT/STOP) намеренно не исполняется.
    """
    if len(data) < 8:
        raise PickleFormatError("battle_results.dat слишком короткий")
    if data[0] != PROTO or data[1] != 2:
        raise PickleFormatError("ожидался pickle protocol 2")

    offset = 2
    opcode = data[offset]
    offset += 1

    if opcode == LONG1:
        if offset >= len(data):
            raise PickleFormatError("LONG1 обрывается")
        length = data[offset]
        offset += 1
        if not 1 <= length <= 9:
            raise PickleFormatError(f"недопустимая длина LONG1: {length}")
        if offset + length > len(data):
            raise PickleFormatError("LONG1 обрывается")
        arena_unique_id = int.from_bytes(data[offset:offset + length], "little")
        offset += length
    elif opcode in (INT, LONG):
        end = data.find(b"\n", offset)
        if end < 0 or end - offset > 21:
            raise PickleFormatError("INT/LONG обрывается")
        text = data[offset:end].decode("ascii").rstrip("L")
        try:
            arena_unique_id = int(text, 10)
        except ValueError as exc:
            raise PickleFormatError("некорректное число в INT/LONG") from exc
        offset = end + 1
    else:
        raise PickleFormatError(f"неожиданный pickle-опкод 0x{opcode:02x}")

    if offset >= len(data) or data[offset] != BINSTRING:
        raise PickleFormatError("ожидалась BINSTRING с protobuf")
    offset += 1
    if offset + 4 > len(data):
        raise PickleFormatError("длина BINSTRING обрывается")
    length = struct.unpack_from("<i", data, offset)[0]
    offset += 4
    if length < 0 or length > len(data) - offset:
        raise PickleFormatError("некорректная длина BINSTRING")

    protobuf = data[offset:offset + length]
    return arena_unique_id, protobuf
