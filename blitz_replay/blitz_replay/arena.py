"""Арена-события (method 55): ростер, киллы, счёт, конфигурация боя."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterator

from . import protocol as p

from .proto import (
    ProtoError,
    ProtoField,
    WIRE_FIXED32,
    WIRE_FIXED64,
    WIRE_LENGTH,
    WIRE_VARINT,
    all_fields,
    first_field,
    read_fields,
    try_read_fields,
)


class ArenaEventError(ValueError):
    """Некорректная полезная нагрузка арена-события."""


@dataclass
class RosterEntry:
    entity_id: int
    nickname: str
    team: int | None
    account_id: int | None


@dataclass
class ArenaEvent:
    time: float
    packet_index: int
    event_type: int
    kind: str
    payload_field: int | None
    data: dict[str, Any]
    raw_body: bytes = field(repr=False)


_EVENT_KINDS = {event_type: name for event_type, (name, _) in p.ARENA_EVENTS.items()}


def split_arena_payload(payload: bytes) -> tuple[int, bytes]:
    """[тип u8][длина (u8 или 0xFF+3 байта)][protobuf]."""
    if len(payload) < 2:
        raise ArenaEventError("арена-событие короче 2 байт")
    event_type = payload[0]
    length = payload[1]
    header = 2
    if length == 0xFF:
        if len(payload) < 5:
            raise ArenaEventError("удлинённая длина арена-события обрывается")
        length = payload[2] | (payload[3] << 8) | (payload[4] << 16)
        header = 5
    if length > len(payload) - header:
        raise ArenaEventError(
            f"арена-событие типа {event_type}: длина {length} больше остатка "
            f"{len(payload) - header}"
        )
    return event_type, payload[header:header + length]


def _pack(values: list[Any]) -> Any:
    return values[0] if len(values) == 1 else values


def fields_to_dict(fields: list[ProtoField]) -> dict[str, Any]:
    """Универсальное представление protobuf-полей для JSON."""
    result: dict[int, list[Any]] = {}
    for proto_field in fields:
        if proto_field.wire_type == WIRE_VARINT:
            value: Any = proto_field.varint
        elif proto_field.wire_type == WIRE_FIXED32:
            value = proto_field.as_float()
        elif proto_field.wire_type == WIRE_FIXED64:
            value = proto_field.as_double()
        else:
            nested = try_read_fields(proto_field.data)
            if nested:
                value = fields_to_dict(nested)
            else:
                try:
                    text = proto_field.data.decode("utf-8")
                except UnicodeDecodeError:
                    text = ""
                if text and all(31 < ord(ch) < 127 or ch in "\t\r\n" for ch in text):
                    value = text
                else:
                    value = proto_field.data.hex()
        result.setdefault(proto_field.number, []).append(value)
    return {number: _pack(values) for number, values in result.items()}


def _read_payload_message(
    body_fields: list[ProtoField],
) -> tuple[int | None, list[ProtoField] | None]:
    for body_field in body_fields:
        if body_field.wire_type == WIRE_LENGTH:
            try:
                return body_field.number, read_fields(body_field.data)
            except ProtoError:
                return body_field.number, None
    return None, None


def _parse_roster(payload_fields: list[ProtoField]) -> list[RosterEntry]:
    players: list[RosterEntry] = []
    for entry_field in all_fields(payload_fields, 1, WIRE_LENGTH):
        try:
            player_fields = read_fields(entry_field.data)
        except ProtoError:
            continue
        entity_field = first_field(player_fields, 1, WIRE_VARINT)
        nickname_field = first_field(player_fields, 3, WIRE_LENGTH)
        team_field = first_field(player_fields, 4, WIRE_VARINT)
        account_field = first_field(player_fields, 7, WIRE_VARINT)
        if entity_field is None or entity_field.varint is None:
            continue
        players.append(
            RosterEntry(
                entity_id=entity_field.varint,
                nickname=nickname_field.as_str() if nickname_field else "",
                team=team_field.varint if team_field else None,
                account_id=account_field.varint if account_field else None,
            )
        )
    return players


def _int(fields: list[ProtoField], number: int, default: int | None = None) -> int | None:
    found = first_field(fields, number, WIRE_VARINT)
    return default if found is None else found.varint


def _float(fields: list[ProtoField], number: int) -> float | None:
    found = first_field(fields, number, WIRE_FIXED32)
    return None if found is None else found.as_float()


def _double(fields: list[ProtoField], number: int) -> float | None:
    found = first_field(fields, number, WIRE_FIXED64)
    return None if found is None else found.as_double()


def _entries(fields: list[ProtoField]) -> Iterator[list[ProtoField]]:
    """Повторяющиеся вложенные сообщения в поле 1."""
    for entry in all_fields(fields, 1, WIRE_LENGTH):
        parsed = try_read_fields(entry.data)
        if parsed is not None:
            yield parsed


def _vehicle_list(fields):
    return {"vehicle_entities": [
        _int(e, 1) for e in _entries(fields) if _int(e, 1) is not None
    ]}


def _kill_confirmations(fields):
    return {"confirmations": [
        {"player": _int(e, 1), "count": _int(e, 2, 0)}
        for e in _entries(fields) if _int(e, 1) is not None
    ]}


def _kill(fields):
    return {
        "victim": _int(fields, 1),
        "killer": _int(fields, 2),
        "assistant": _int(fields, 3),
        "extra": {
            f.number: f.varint for f in fields
            if f.wire_type == WIRE_VARINT and f.number > 3
        },
    }


def _base_capture(fields):
    # protobuf не передаёт нули: нет поля — база 0, прогресс 0, команды нет.
    return {
        "base": _int(fields, 1, 0),
        "progress": _int(fields, 4, 0),
        "capturing_team": _int(fields, 8),
        "owner_team": _int(fields, 7),
        "capture_stopped": bool(_int(fields, 5, 0)),
        "player_on_point": bool(_int(fields, 6, 0)),
    }


def _score(fields):
    return {"points": _int(fields, 2), "team": _int(fields, 3)}


def _player_ready(fields):
    return {"player": _int(fields, 1)}


def _reload(fields):
    """ReloadTime / ReloadTimeList: список ReloadTimeUpdate в поле 1."""
    return {"updates": [
        {"vehicle": _int(e, 1), "reload_state": _int(e, 2, 0),
         "time_left": _float(e, 3), "clip_size_left": _int(e, 4, 0)}
        for e in _entries(fields)
    ]}


def _period(fields):
    return {
        "period": _int(fields, 1, 0), "time_left": _double(fields, 2),
        "length": _int(fields, 3, 0), "winner_team": _int(fields, 5),
        "finish_reason": _int(fields, 6),
    }


_DECODERS = {
    p.ARENA_VEHICLE_LIST: lambda f: {"players": [e.__dict__ for e in _parse_roster(f)]},
    p.ARENA_STATISTICS: _vehicle_list,
    p.ARENA_VEHICLE_STATISTICS: _kill_confirmations,
    p.ARENA_VEHICLE_KILLED: _kill,
    p.ARENA_AVATAR_READY: _player_ready,
    p.ARENA_STRATEGIC_POINT_STATUS: _base_capture,
    p.ARENA_WIN_POINTS: _score,
    p.ARENA_PERIOD: _period,
    p.ARENA_RELOAD_TIME: _reload,
    p.ARENA_RELOAD_TIME_LIST: _reload,
}


def decode_arena_event(
    payload: bytes, *, time: float, packet_index: int
) -> ArenaEvent:
    event_type, body = split_arena_payload(payload)
    try:
        body_fields = read_fields(body)
    except ProtoError as exc:
        raise ArenaEventError(f"арена-событие типа {event_type}: {exc}") from exc

    payload_field, payload_fields = _read_payload_message(body_fields)
    decoder = _DECODERS.get(event_type)
    if decoder and payload_fields is not None:
        data = decoder(payload_fields)
    else:
        data = fields_to_dict(body_fields)

    return ArenaEvent(
        time=time,
        packet_index=packet_index,
        event_type=event_type,
        kind=_EVENT_KINDS.get(event_type, f"event_{event_type}"),
        payload_field=payload_field,
        data=data,
        raw_body=body,
    )


def roster_from_events(events: list[ArenaEvent]) -> dict[int, RosterEntry]:
    roster: dict[int, RosterEntry] = {}
    for event in events:
        if event.event_type != 1:
            continue
        for player in event.data.get("players", []):
            entity_id = player.get("entity_id")
            if entity_id is None:
                continue
            roster[entity_id] = RosterEntry(
                entity_id=entity_id,
                nickname=player.get("nickname") or "",
                team=player.get("team"),
                account_id=player.get("account_id"),
            )
    return roster
