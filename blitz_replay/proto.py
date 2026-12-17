"""Минимальный декодер protobuf wire format.

Полноценный protobuf-компилятор здесь не нужен: сообщения в реплеях
разбираются как набор полей (номер, wire type, значение).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Iterable

WIRE_VARINT = 0
WIRE_FIXED64 = 1
WIRE_LENGTH = 2
WIRE_FIXED32 = 5

MAX_VARINT_BYTES = 10


class ProtoError(ValueError):
    """Некорректное protobuf-сообщение."""


@dataclass(frozen=True)
class ProtoField:
    number: int
    wire_type: int
    varint: int | None = None
    data: bytes = b""

    # --- удобные преобразования -------------------------------------
    def as_int(self, default: int | None = None) -> int | None:
        if self.wire_type != WIRE_VARINT:
            return default
        return self.varint

    def as_bytes(self) -> bytes:
        return self.data if self.wire_type == WIRE_LENGTH else b""

    def as_str(self, default: str = "") -> str:
        if self.wire_type != WIRE_LENGTH:
            return default
        try:
            return self.data.decode("utf-8")
        except UnicodeDecodeError:
            return self.data.decode("utf-8", "replace")

    def as_float(self, default: float | None = None) -> float | None:
        if self.wire_type != WIRE_FIXED32 or len(self.data) != 4:
            return default
        return struct.unpack("<f", self.data)[0]

    def as_double(self, default: float | None = None) -> float | None:
        if self.wire_type != WIRE_FIXED64 or len(self.data) != 8:
            return default
        return struct.unpack("<d", self.data)[0]


def read_varint(buf: bytes, offset: int) -> tuple[int, int]:
    """Читает unsigned varint, возвращает (значение, новый offset)."""
    value = 0
    shift = 0
    while True:
        if offset >= len(buf):
            raise ProtoError("varint обрывается за концом буфера")
        byte = buf[offset]
        offset += 1
        if shift == 63 and byte > 1:
            raise ProtoError("varint не помещается в 64 бита")
        value |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return value, offset
        shift += 7
        if shift > 63:
            raise ProtoError("varint длиннее 10 байт")


def read_fields(buf: bytes) -> list[ProtoField]:
    """Разбирает protobuf-сообщение в список полей."""
    fields: list[ProtoField] = []
    offset = 0
    size = len(buf)
    while offset < size:
        tag, offset = read_varint(buf, offset)
        number = tag >> 3
        wire_type = tag & 0x07
        if number == 0:
            raise ProtoError("номер protobuf-поля не может быть нулём")

        if wire_type == WIRE_VARINT:
            value, offset = read_varint(buf, offset)
            fields.append(ProtoField(number, wire_type, varint=value))
        elif wire_type == WIRE_FIXED64:
            if offset + 8 > size:
                raise ProtoError("fixed64 обрывается")
            fields.append(ProtoField(number, wire_type, data=buf[offset:offset + 8]))
            offset += 8
        elif wire_type == WIRE_LENGTH:
            length, offset = read_varint(buf, offset)
            if length > size - offset:
                raise ProtoError(
                    f"length-delimited поле {number} длиннее буфера "
                    f"({length} > {size - offset})"
                )
            fields.append(ProtoField(number, wire_type, data=buf[offset:offset + length]))
            offset += length
        elif wire_type == WIRE_FIXED32:
            if offset + 4 > size:
                raise ProtoError("fixed32 обрывается")
            fields.append(ProtoField(number, wire_type, data=buf[offset:offset + 4]))
            offset += 4
        else:
            raise ProtoError(f"неизвестный wire type {wire_type}")
    return fields


def try_read_fields(buf: bytes) -> list[ProtoField] | None:
    try:
        return read_fields(buf)
    except ProtoError:
        return None


def first_field(
    fields: Iterable[ProtoField], number: int, wire_type: int | None = None
) -> ProtoField | None:
    for field in fields:
        if field.number == number and (wire_type is None or field.wire_type == wire_type):
            return field
    return None


def all_fields(
    fields: Iterable[ProtoField], number: int, wire_type: int | None = None
) -> list[ProtoField]:
    return [
        field
        for field in fields
        if field.number == number and (wire_type is None or field.wire_type == wire_type)
    ]


def varint_dict(fields: Iterable[ProtoField]) -> dict[int, list[int]]:
    """Собирает все varint-поля в словарь {номер: [значения]}."""
    result: dict[int, list[int]] = {}
    for field in fields:
        if field.wire_type == WIRE_VARINT and field.varint is not None:
            result.setdefault(field.number, []).append(field.varint)
    return result
