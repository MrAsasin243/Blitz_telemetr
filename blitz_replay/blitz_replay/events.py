"""Разбор пакетов data.replay в типизированные события.

Каждому типу пакета / методу / свойству соответствует один обработчик
в таблицах PACKET_HANDLERS, METHOD_HANDLERS, PROPERTY_HANDLERS. Всё, что
не нашло обработчика, считается в ParsedEvents.undecoded.
"""

from __future__ import annotations

import math
import struct
from typing import Callable, Iterable

from . import protocol as p
from .arena import ArenaEventError, decode_arena_event
from .models import (
    BattleEnd,
    Destruction,
    HealthSnapshot,
    HealthUpdate,
    Hit,
    Impact,
    Kill,
    KillConfirmation,
    Movement,
    ParsedEvents,
    ProjectilePoint,
    ScoreTick,
    Shot,
    TurretYaw,
    Visibility,
)
from .stream import Packet

_U32 = struct.Struct("<I")
_I16 = struct.Struct("<h")
_MOVEMENT = struct.Struct("<I8x9fB")
_METHOD_HEADER = struct.Struct("<IIi")
_PROPERTY_HEADER = struct.Struct("<III")
_HEALTH = struct.Struct("<hIB")
_HIT = struct.Struct("<II3s7sHB")
_POINT = struct.Struct("<I3f")
_IMPACT = struct.Struct("<I5s6f1s")
_SHOT = struct.Struct("<IIB8f4s")
_ENTITY_CREATE = struct.Struct("<IH8x3f")
_NESTED_HEADER = struct.Struct("<IBI")
# Avatar.methods[6] = 3 байта. Метод №6 у Vehicle другой длины (18) — не путать.
_BATTLE_END_SIZE = 3


# --- методы сущностей ------------------------------------------------

def _on_health(events: ParsedEvents, packet: Packet, entity: int, body: bytes) -> None:
    hp, attacker, flags = _HEALTH.unpack(body)
    # Служебное отрицательное значение (-3) означает «танк уничтожен».
    events.health.append(
        HealthUpdate(packet.clock, packet.index, entity, max(hp, 0), attacker, flags)
    )


def _on_battle_end(events: ParsedEvents, packet: Packet, entity: int, body: bytes) -> None:
    events.battle_end = BattleEnd(
        packet.clock, packet.index, body[0], body[1], body[3:]
    )


def _on_hit(events: ParsedEvents, packet: Packet, entity: int, body: bytes) -> None:
    events.hits.append(Hit(packet.clock, packet.index, *_HIT.unpack(body)))


def _on_point(events: ParsedEvents, packet: Packet, entity: int, body: bytes) -> None:
    events.projectile_points.append(
        ProjectilePoint(packet.clock, packet.index, *_POINT.unpack(body))
    )


def _on_impact(events: ParsedEvents, packet: Packet, entity: int, body: bytes) -> None:
    events.impacts.append(Impact(packet.clock, packet.index, *_IMPACT.unpack(body)))


def _on_shot(events: ParsedEvents, packet: Packet, entity: int, body: bytes) -> None:
    events.shots.append(Shot(packet.clock, packet.index, *_SHOT.unpack(body)))


def _on_arena(events: ParsedEvents, packet: Packet, entity: int, body: bytes) -> None:
    try:
        event = decode_arena_event(body, time=packet.clock, packet_index=packet.index)
    except ArenaEventError as exc:
        events.parse_errors.append(f"пакет {packet.index}: {exc}")
        return
    events.arena_events.append(event)
    expected = p.ARENA_EVENTS.get(event.event_type)
    if expected and event.payload_field not in (None, expected[1]):
        events.parse_errors.append(
            f"пакет {packet.index}: арена-событие {event.event_type} "
            f"({expected[0]}) пришло в поле {event.payload_field}, ожидалось "
            f"{expected[1]}: формат клиента изменился"
        )
    at = (packet.clock, packet.index)
    data = event.data
    if event.event_type == p.ARENA_VEHICLE_STATISTICS:
        events.kill_confirmations.extend(
            KillConfirmation(*at, c["player"], c["count"])
            for c in data.get("confirmations", [])
        )
    elif event.event_type == p.ARENA_VEHICLE_KILLED:
        events.kills.append(
            Kill(*at, data.get("victim"), data.get("killer"),
                 data.get("assistant"), data.get("extra", {}))
        )
    elif event.event_type == p.ARENA_WIN_POINTS:
        events.score_ticks.append(ScoreTick(*at, data.get("team"), data.get("points")))


# id метода -> (ожидаемая длина тела или None, обработчик)
METHOD_HANDLERS: dict[int, tuple[int | None, Callable]] = {
    p.METHOD_HEALTH: (_HEALTH.size, _on_health),
    p.METHOD_BATTLE_END: (_BATTLE_END_SIZE, _on_battle_end),
    p.METHOD_HIT: (_HIT.size, _on_hit),
    p.METHOD_PROJECTILE_POINT: (_POINT.size, _on_point),
    p.METHOD_IMPACT: (_IMPACT.size, _on_impact),
    p.METHOD_SHOT: (_SHOT.size, _on_shot),
    p.METHOD_ARENA_EVENT: (None, _on_arena),
}


# --- свойства сущностей ----------------------------------------------

def _on_visibility(events: ParsedEvents, packet: Packet, entity: int, value: bytes) -> None:
    events.visibility.append(
        Visibility(packet.clock, packet.index, entity, value[0] != 0)
    )


def _on_turret(events: ParsedEvents, packet: Packet, entity: int, value: bytes) -> None:
    raw = _I16.unpack(value)[0]
    events.turret_yaws.append(
        TurretYaw(packet.clock, packet.index, entity, raw, raw * math.pi / 32768.0)
    )


def _on_health_snapshot(events: ParsedEvents, packet: Packet, entity: int, value: bytes) -> None:
    # Снимок HP без атакующего: для урона не годится, но даёт стартовое HP.
    events.health_snapshots.append(
        HealthSnapshot(packet.clock, packet.index, entity, _I16.unpack(value)[0])
    )


PROPERTY_HANDLERS: dict[int, tuple[int, Callable]] = {
    p.PROPERTY_VISIBILITY: (1, _on_visibility),
    p.PROPERTY_TURRET_YAW: (2, _on_turret),
    p.PROPERTY_HEALTH: (2, _on_health_snapshot),
}


# --- пакеты -----------------------------------------------------------

def _on_movement(events: ParsedEvents, packet: Packet) -> None:
    if len(packet.payload) != _MOVEMENT.size:
        events.parse_errors.append(
            f"пакет {packet.index}: движение длиной {len(packet.payload)}, "
            f"ожидалось {_MOVEMENT.size}"
        )
        return
    entity, *values, volatile = _MOVEMENT.unpack(packet.payload)
    events.movements.append(
        Movement(packet.clock, packet.index, entity, *values, volatile != 0)
    )


def _on_property(events: ParsedEvents, packet: Packet) -> None:
    payload = packet.payload
    if len(payload) < _PROPERTY_HEADER.size:
        events.parse_errors.append(f"пакет {packet.index}: свойство короче 12 байт")
        return
    entity, prop, length = _PROPERTY_HEADER.unpack_from(payload)
    if length > len(payload) - _PROPERTY_HEADER.size:
        events.parse_errors.append(
            f"пакет {packet.index}: длина свойства {prop} больше остатка"
        )
        return
    handler = PROPERTY_HANDLERS.get(prop)
    if handler and handler[0] == length:
        value = payload[_PROPERTY_HEADER.size:_PROPERTY_HEADER.size + length]
        handler[1](events, packet, entity, value)
    else:
        events.undecoded[f"property_{prop}"] += 1


def _on_method(events: ParsedEvents, packet: Packet) -> None:
    if len(packet.payload) < _METHOD_HEADER.size:
        events.parse_errors.append(f"пакет {packet.index}: method-пакет короче 12 байт")
        return
    entity, method_id, declared = _METHOD_HEADER.unpack_from(packet.payload)
    body = packet.payload[_METHOD_HEADER.size:]
    if declared != len(body):
        events.parse_errors.append(
            f"пакет {packet.index}: method {method_id}, длина {declared} "
            f"не совпадает с фактической {len(body)}"
        )
    events.method_counts[method_id] += 1
    handler = METHOD_HANDLERS.get(method_id)
    if handler and handler[0] in (None, len(body)):
        handler[1](events, packet, entity, body)
    else:
        events.undecoded[f"method_{method_id}"] += 1


def _on_entity_create(events: ParsedEvents, packet: Packet) -> None:
    payload = packet.payload
    if len(payload) >= 4:
        events.entities_created.append(_U32.unpack_from(payload)[0])
    if len(payload) >= _ENTITY_CREATE.size:
        entity, kind, x, _y, z = _ENTITY_CREATE.unpack_from(payload)
        if kind == p.ENTITY_TYPE_DESTRUCTIBLE_CHUNK:
            events.chunks[entity] = (x, z)


def _on_nested_property(events: ParsedEvents, packet: Packet) -> None:
    """Дописывание в список свойства. Для секторов карты это разрушения."""
    payload = packet.payload
    if len(payload) >= _NESTED_HEADER.size:
        entity, is_slice, length = _NESTED_HEADER.unpack_from(payload)
        body = payload[_NESTED_HEADER.size:]
        chunk = events.chunks.get(entity)
        if chunk and is_slice and length == len(body) and body:
            events.destructions.append(
                Destruction(packet.clock, packet.index, entity, *chunk, body[0], body)
            )
            return
    events.undecoded[f"packet_{packet.type}"] += 1


PACKET_HANDLERS: dict[int, Callable] = {
    p.PACKET_MOVEMENT: _on_movement,
    p.PACKET_PROPERTY: _on_property,
    p.PACKET_ENTITY_METHOD: _on_method,
    p.PACKET_ENTITY_CREATE: _on_entity_create,
    p.PACKET_NESTED_PROPERTY: _on_nested_property,
}


def _dedupe_shots(shots: list[Shot]) -> list[Shot]:
    """Один выстрел может прийти дважды; предпочитаем вариант с известным стрелком."""
    unique: dict[int, Shot] = {}
    for shot in shots:
        old = unique.get(shot.projectile)
        if old is None or (
            old.shooter == p.UNKNOWN_ENTITY and shot.shooter != p.UNKNOWN_ENTITY
        ):
            unique[shot.projectile] = shot
    return sorted(unique.values(), key=lambda s: (s.time, s.packet_index))


def parse_events(packets: Iterable[Packet]) -> ParsedEvents:
    events = ParsedEvents()
    for packet in packets:
        events.packet_type_counts[packet.type] += 1
        handler = PACKET_HANDLERS.get(packet.type)
        if handler:
            handler(events, packet)
        else:
            events.undecoded[f"packet_{packet.type}"] += 1
    events.shot_packets = len(events.shots)
    events.shots = _dedupe_shots(events.shots)
    events.duplicate_shots = events.shot_packets - len(events.shots)
    return events
