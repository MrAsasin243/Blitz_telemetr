"""Арена-события (method 55): ростер, киллы, счёт, конфигурация боя."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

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

ARENA_METHOD_ID = 55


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


_EVENT_KINDS = {
    1: "roster",
    3: "battle_config",
    4: "vehicle_list",
    5: "kill_confirmation",
    6: "kill",
    7: "player_ready",
    12: "score_event",
    13: "score_tick",
    15: "player_metric",
    16: "player_status",
    17: "spawn_state",
    18: "mode_config",
    23: "arena_bonus",
    25: "arena_flags",
}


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


def _parse_vehicle_list(payload_fields: list[ProtoField]) -> list[int]:
    entities: list[int] = []
    for entry_field in all_fields(payload_fields, 1, WIRE_LENGTH):
        try:
            entry = read_fields(entry_field.data)
        except ProtoError:
            continue
        entity_field = first_field(entry, 1, WIRE_VARINT)
        if entity_field is not None and entity_field.varint is not None:
            entities.append(entity_field.varint)
    return entities


def _parse_kill_confirmations(payload_fields: list[ProtoField]) -> list[dict[str, int]]:
    confirmations: list[dict[str, int]] = []
    for entry_field in all_fields(payload_fields, 1, WIRE_LENGTH):
        try:
            entry = read_fields(entry_field.data)
        except ProtoError:
            continue
        player = first_field(entry, 1, WIRE_VARINT)
        count = first_field(entry, 2, WIRE_VARINT)
        if player is None or player.varint is None:
            continue
        confirmations.append(
            {
                "player": player.varint,
                "count": count.varint if count and count.varint is not None else 0,
            }
        )
    return confirmations


def decode_arena_event(
    payload: bytes, *, time: float, packet_index: int
) -> ArenaEvent:
    event_type, body = split_arena_payload(payload)
    try:
        body_fields = read_fields(body)
    except ProtoError as exc:
        raise ArenaEventError(
            f"арена-событие типа {event_type}: {exc}"
        ) from exc

    payload_field, payload_fields = _read_payload_message(body_fields)
    kind = _EVENT_KINDS.get(event_type, f"event_{event_type}")
    data: dict[str, Any]

    if event_type == 1 and payload_fields is not None:
        roster = _parse_roster(payload_fields)
        data = {"players": [entry.__dict__ for entry in roster]}
    elif event_type == 4 and payload_fields is not None:
        data = {"vehicle_entities": _parse_vehicle_list(payload_fields)}
    elif event_type == 5 and payload_fields is not None:
        data = {"confirmations": _parse_kill_confirmations(payload_fields)}
    elif event_type == 6 and payload_fields is not None:
        victim = first_field(payload_fields, 1, WIRE_VARINT)
        killer = first_field(payload_fields, 2, WIRE_VARINT)
        assistant = first_field(payload_fields, 3, WIRE_VARINT)
        extra = {
            field_.number: field_.varint
            for field_ in payload_fields
            if field_.wire_type == WIRE_VARINT and field_.number > 3
        }
        data = {
            "victim": victim.varint if victim and victim.varint is not None else None,
            "killer": killer.varint if killer and killer.varint is not None else None,
            "assistant": (
                assistant.varint
                if assistant and assistant.varint is not None
                else None
            ),
            "extra": extra,
        }
    elif event_type == 13 and payload_fields is not None:
        points = first_field(payload_fields, 2, WIRE_VARINT)
        team = first_field(payload_fields, 3, WIRE_VARINT)
        data = {
            "points": points.varint if points and points.varint is not None else None,
            "team": team.varint if team and team.varint is not None else None,
        }
    elif event_type == 7 and payload_fields is not None:
        player = first_field(payload_fields, 1, WIRE_VARINT)
        data = {
            "player": player.varint if player and player.varint is not None else None
        }
    elif event_type == 15 and payload_fields is not None:
        metrics: list[dict[str, Any]] = []
        for entry_field in all_fields(payload_fields, 1, WIRE_LENGTH):
            try:
                entry = read_fields(entry_field.data)
            except ProtoError:
                continue
            player = first_field(entry, 1, WIRE_VARINT)
            metric = first_field(entry, 2, WIRE_VARINT)
            value = first_field(entry, 3, WIRE_FIXED32)
            metrics.append(
                {
                    "player": player.varint if player else None,
                    "metric": metric.varint if metric else None,
                    "value": value.as_float() if value else None,
                }
            )
        data = {"metrics": metrics}
    elif event_type == 17 and payload_fields is not None:
        entries: list[dict[str, Any]] = []
        for entry_field in all_fields(payload_fields, 1, WIRE_LENGTH):
            try:
                entry = read_fields(entry_field.data)
            except ProtoError:
                continue
            player = first_field(entry, 1, WIRE_VARINT)
            value = first_field(entry, 3, WIRE_FIXED32)
            state = first_field(entry, 4, WIRE_VARINT)
            entries.append(
                {
                    "player": player.varint if player else None,
                    "value": value.as_float() if value else None,
                    "state": state.varint if state else None,
                }
            )
        data = {"entries": entries}
    else:
        data = fields_to_dict(body_fields)

    return ArenaEvent(
        time=time,
        packet_index=packet_index,
        event_type=event_type,
        kind=kind,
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
