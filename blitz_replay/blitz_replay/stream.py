"""Заголовок и пакеты data.replay."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Iterator

MAGIC = 0x12345678
PACKET_HEADER_SIZE = 12


class ReplayStreamError(ValueError):
    """Некорректный поток data.replay."""


@dataclass(frozen=True)
class ReplayHeader:
    magic: int
    unknown_u64: int
    client_hash: str
    client_version: str
    extra_byte: int
    packet_start: int


@dataclass(frozen=True, slots=True)
class Packet:
    index: int
    offset: int
    length: int
    type: int
    clock: float
    payload: bytes


def read_quirky_length(data: bytes, offset: int) -> tuple[int, int]:
    """Читает «хитрую» длину BigWorld.

    Обычно это один байт. Если он равен 0xFF, дальше идут u16-длина
    и нулевой байт-маркер.
    """
    if offset >= len(data):
        raise ReplayStreamError("длина строки обрывается")
    first = data[offset]
    offset += 1
    if first == 0xFF:
        if offset + 3 > len(data):
            raise ReplayStreamError("удлинённая длина строки обрывается")
        length = data[offset] | (data[offset + 1] << 8)
        marker = data[offset + 2]
        offset += 3
        if marker != 0:
            raise ReplayStreamError(f"неожиданный маркер длины: 0x{marker:02x}")
        return length, offset
    return first, offset


def parse_header(data: bytes) -> ReplayHeader:
    if len(data) < 16:
        raise ReplayStreamError("data.replay слишком короткий")
    magic, unknown_u64 = struct.unpack_from("<IQ", data, 0)
    if magic != MAGIC:
        raise ReplayStreamError(f"неверная сигнатура: 0x{magic:08x}")
    offset = 12

    hash_length, offset = read_quirky_length(data, offset)
    if offset + hash_length > len(data):
        raise ReplayStreamError("client hash обрывается")
    client_hash = data[offset:offset + hash_length].decode("ascii", "replace")
    offset += hash_length

    version_length, offset = read_quirky_length(data, offset)
    if offset + version_length > len(data):
        raise ReplayStreamError("client version обрывается")
    client_version = data[offset:offset + version_length].decode("ascii", "replace")
    offset += version_length

    if offset >= len(data):
        raise ReplayStreamError("нет завершающего байта заголовка")
    extra_byte = data[offset]
    offset += 1

    return ReplayHeader(
        magic=magic,
        unknown_u64=unknown_u64,
        client_hash=client_hash,
        client_version=client_version,
        extra_byte=extra_byte,
        packet_start=offset,
    )


def iter_packets(
    data: bytes, start: int, *, strict: bool = True
) -> Iterator[Packet]:
    offset = start
    index = 0
    size = len(data)
    while offset < size:
        if offset + PACKET_HEADER_SIZE > size:
            if strict:
                raise ReplayStreamError(
                    f"хвост из {size - offset} байт после последнего пакета"
                )
            return
        length, packet_type, clock = struct.unpack_from("<IIf", data, offset)
        body_start = offset + PACKET_HEADER_SIZE
        body_end = body_start + length
        if body_end > size:
            if strict:
                raise ReplayStreamError(
                    f"пакет #{index} типа {packet_type} выходит за границы файла"
                )
            return
        yield Packet(
            index=index,
            offset=offset,
            length=length,
            type=packet_type,
            clock=clock,
            payload=data[body_start:body_end],
        )
        offset = body_end
        index += 1
