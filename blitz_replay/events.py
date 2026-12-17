"""Разбор пакетов data.replay в типизированные события."""

from __future__ import annotations

import math
import struct
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable

from .arena import ArenaEvent, ArenaEventError, decode_arena_event
from .stream import Packet

GAME_ENTITY = 0x111DFEFD
UNKNOWN_ENTITY = 0xFFFFFFFF

PACKET_MOVEMENT = 10
PACKET_PROPERTY = 7
PACKET_ENTITY_METHOD = 8
PACKET_ENTITY_CREATE = 5

METHOD_HEALTH = 2
METHOD_BATTLE_END = 6
METHOD_HIT = 9
METHOD_PROJECTILE_POINT = 25
METHOD_IMPACT = 33
METHOD_SHOT = 35
METHOD_ARENA_EVENT = 55

PROPERTY_VISIBILITY = 0
PROPERTY_TURRET_YAW = 2
PROPERTY_HEALTH = 3


@dataclass(frozen=True, slots=True)
class Movement:
    time: float
    packet_index: int
    entity: int
    x: float
    y: float
    z: float
    error_x: float
    error_y: float
    error_z: float
    yaw: float
    pitch: float
    roll: float
    volatile: bool


@dataclass(frozen=True, slots=True)
class TurretYaw:
    time: float
    packet_index: int
    entity: int
    raw: int
    yaw: float  # радианы


@dataclass(frozen=True, slots=True)
class HealthUpdate:
    time: float
    packet_index: int
    entity: int
    hp: int
    attacker: int
    flags: int


@dataclass(frozen=True, slots=True)
class Visibility:
    time: float
    packet_index: int
    entity: int
    visible: bool


@dataclass(frozen=True, slots=True)
class HealthSnapshot:
    time: float
    packet_index: int
    entity: int
    hp: int


@dataclass(frozen=True, slots=True)
class Shot:
    time: float
    packet_index: int
    shooter: int
    projectile: int
    flags: int
    origin_x: float
    origin_y: float
    origin_z: float
    velocity_x: float
    velocity_y: float
    velocity_z: float
    gravity: float
    speed: float
    tail: bytes = b""


@dataclass(frozen=True, slots=True)
class ProjectilePoint:
    time: float
    packet_index: int
    projectile: int
    x: float
    y: float
    z: float


@dataclass(frozen=True, slots=True)
class Impact:
    time: float
    packet_index: int
    projectile: int
    flags: bytes
    x: float
    y: float
    z: float
    normal_x: float
    normal_y: float
    normal_z: float
    tail: bytes = b""


@dataclass(frozen=True, slots=True)
class Hit:
    time: float
    packet_index: int
    shooter: int
    victim: int
    params: bytes
    extra: bytes
    potential_damage: int
    applied: int


@dataclass(frozen=True, slots=True)
class Kill:
    time: float
    packet_index: int
    victim: int
    killer: int | None
    assistant: int | None
    extra: dict[int, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class KillConfirmation:
    time: float
    packet_index: int
    player: int
    count: int


@dataclass(frozen=True, slots=True)
class ScoreTick:
    time: float
    packet_index: int
    team: int | None
    points: int | None


@dataclass(frozen=True, slots=True)
class BattleEnd:
    time: float
    packet_index: int
    winner: int
    reason: int
    extra: bytes = b""


@dataclass
class ParsedEvents:
    movements: list[Movement] = field(default_factory=list)
    turret_yaws: list[TurretYaw] = field(default_factory=list)
    health: list[HealthUpdate] = field(default_factory=list)
    health_snapshots: list[HealthSnapshot] = field(default_factory=list)
    visibility: list[Visibility] = field(default_factory=list)
    shots: list[Shot] = field(default_factory=list)
    projectile_points: list[ProjectilePoint] = field(default_factory=list)
    impacts: list[Impact] = field(default_factory=list)
    hits: list[Hit] = field(default_factory=list)
    kills: list[Kill] = field(default_factory=list)
    kill_confirmations: list[KillConfirmation] = field(default_factory=list)
    score_ticks: list[ScoreTick] = field(default_factory=list)
    arena_events: list[ArenaEvent] = field(default_factory=list)
    battle_end: BattleEnd | None = None
    entities_created: list[int] = field(default_factory=list)
    packet_type_counts: Counter = field(default_factory=Counter)
    method_counts: Counter = field(default_factory=Counter)
    shot_packets: int = 0
    duplicate_shots: int = 0
    parse_errors: list[str] = field(default_factory=list)


def _f32(data: bytes, offset: int) -> float:
    return struct.unpack_from("<f", data, offset)[0]


def _u32(data: bytes, offset: int) -> int:
    return struct.unpack_from("<I", data, offset)[0]


def _u16(data: bytes, offset: int) -> int:
    return struct.unpack_from("<H", data, offset)[0]


def _i16(data: bytes, offset: int) -> int:
    return struct.unpack_from("<h", data, offset)[0]


def _dedupe_shots(raw_shots: list[Shot]) -> tuple[list[Shot], int]:
    """Убирает дубли выстрелов по projectile_id.

    Иногда один и тот же выстрел приходит дважды: с нормальным shooter
    и с shooter = 0xFFFFFFFF. Оставляем вариант с известным стрелком.
    """
    by_projectile: dict[int, Shot] = {}
    duplicates = 0
    for shot in raw_shots:
        existing = by_projectile.get(shot.projectile)
        if existing is None:
            by_projectile[shot.projectile] = shot
            continue
        duplicates += 1
        if existing.shooter == UNKNOWN_ENTITY and shot.shooter != UNKNOWN_ENTITY:
            by_projectile[shot.projectile] = shot
    return list(by_projectile.values()), duplicates


def parse_events(packets: Iterable[Packet]) -> ParsedEvents:
    events = ParsedEvents()
    raw_shots: list[Shot] = []

    for packet in packets:
        events.packet_type_counts[packet.type] += 1
        payload = packet.payload

        if packet.type == PACKET_MOVEMENT:
            if len(payload) != 49:
                events.parse_errors.append(
                    f"пакет {packet.index}: движение длиной {len(payload)}, ожидалось 49"
                )
                continue
            events.movements.append(
                Movement(
                    time=packet.clock,
                    packet_index=packet.index,
                    entity=_u32(payload, 0),
                    x=_f32(payload, 12),
                    y=_f32(payload, 16),
                    z=_f32(payload, 20),
                    error_x=_f32(payload, 24),
                    error_y=_f32(payload, 28),
                    error_z=_f32(payload, 32),
                    yaw=_f32(payload, 36),
                    pitch=_f32(payload, 40),
                    roll=_f32(payload, 44),
                    volatile=payload[48] != 0,
                )
            )

        elif packet.type == PACKET_PROPERTY:
            if len(payload) < 12:
                events.parse_errors.append(
                    f"пакет {packet.index}: свойство короче 12 байт"
                )
                continue
            entity = _u32(payload, 0)
            prop = _u32(payload, 4)
            length = _u32(payload, 8)
            if length > len(payload) - 12:
                events.parse_errors.append(
                    f"пакет {packet.index}: длина свойства {prop} больше остатка"
                )
                continue
            value = payload[12:12 + length]
            if prop == PROPERTY_VISIBILITY and length >= 1:
                events.visibility.append(
                    Visibility(packet.clock, packet.index, entity, value[0] != 0)
                )
            elif prop == PROPERTY_TURRET_YAW and length == 2:
                raw = _i16(value, 0)
                events.turret_yaws.append(
                    TurretYaw(
                        time=packet.clock,
                        packet_index=packet.index,
                        entity=entity,
                        raw=raw,
                        yaw=raw * math.pi / 32768.0,
                    )
                )
            elif prop == PROPERTY_HEALTH and length == 2:
                # Периодический снимок HP без атакующего. Для урона
                # используем method 2, но снимок полезен для начального HP.
                events.health_snapshots.append(
                    HealthSnapshot(
                        time=packet.clock,
                        packet_index=packet.index,
                        entity=entity,
                        hp=_i16(value, 0),
                    )
                )

        elif packet.type == PACKET_ENTITY_METHOD:
            if len(payload) < 12:
                events.parse_errors.append(
                    f"пакет {packet.index}: method-пакет короче 12 байт"
                )
                continue
            entity = _u32(payload, 0)
            method_id = _u32(payload, 4)
            declared_length = struct.unpack_from("<i", payload, 8)[0]
            body = payload[12:]
            if declared_length != len(body):
                events.parse_errors.append(
                    f"пакет {packet.index}: method {method_id}, длина {declared_length} "
                    f"не совпадает с фактической {len(body)}"
                )
            events.method_counts[method_id] += 1

            if method_id == METHOD_HEALTH and len(body) == 7:
                # HP — знаковое int16. Служебное значение -3 (0xFFFD)
                # означает «танк уничтожен», а не 65533 HP.
                hp = _i16(body, 0)
                if hp < 0:
                    hp = 0
                events.health.append(
                    HealthUpdate(
                        time=packet.clock,
                        packet_index=packet.index,
                        entity=entity,
                        hp=hp,
                        attacker=_u32(body, 2),
                        flags=body[6],
                    )
                )
            elif method_id == METHOD_BATTLE_END and len(body) >= 3:
                events.battle_end = BattleEnd(
                    time=packet.clock,
                    packet_index=packet.index,
                    winner=body[0],
                    reason=body[1],
                    extra=body[3:],
                )
            elif method_id == METHOD_HIT and len(body) == 21:
                events.hits.append(
                    Hit(
                        time=packet.clock,
                        packet_index=packet.index,
                        shooter=_u32(body, 0),
                        victim=_u32(body, 4),
                        params=body[8:11],
                        extra=body[11:18],
                        potential_damage=_u16(body, 18),
                        applied=body[20],
                    )
                )
            elif method_id == METHOD_PROJECTILE_POINT and len(body) == 16:
                events.projectile_points.append(
                    ProjectilePoint(
                        time=packet.clock,
                        packet_index=packet.index,
                        projectile=_u32(body, 0),
                        x=_f32(body, 4),
                        y=_f32(body, 8),
                        z=_f32(body, 12),
                    )
                )
            elif method_id == METHOD_IMPACT and len(body) == 34:
                events.impacts.append(
                    Impact(
                        time=packet.clock,
                        packet_index=packet.index,
                        projectile=_u32(body, 0),
                        flags=body[4:9],
                        x=_f32(body, 9),
                        y=_f32(body, 13),
                        z=_f32(body, 17),
                        normal_x=_f32(body, 21),
                        normal_y=_f32(body, 25),
                        normal_z=_f32(body, 29),
                        tail=body[33:34],
                    )
                )
            elif method_id == METHOD_SHOT and len(body) == 45:
                raw_shots.append(
                    Shot(
                        time=packet.clock,
                        packet_index=packet.index,
                        shooter=_u32(body, 0),
                        projectile=_u32(body, 4),
                        flags=body[8],
                        origin_x=_f32(body, 9),
                        origin_y=_f32(body, 13),
                        origin_z=_f32(body, 17),
                        velocity_x=_f32(body, 21),
                        velocity_y=_f32(body, 25),
                        velocity_z=_f32(body, 29),
                        gravity=_f32(body, 33),
                        speed=_f32(body, 37),
                        tail=body[41:45],
                    )
                )
            elif method_id == METHOD_ARENA_EVENT:
                try:
                    arena_event = decode_arena_event(
                        body, time=packet.clock, packet_index=packet.index
                    )
                except ArenaEventError as exc:
                    events.parse_errors.append(
                        f"пакет {packet.index}: {exc}"
                    )
                    continue
                events.arena_events.append(arena_event)
                if arena_event.event_type == 5:
                    for confirmation in arena_event.data.get("confirmations", []):
                        events.kill_confirmations.append(
                            KillConfirmation(
                                time=packet.clock,
                                packet_index=packet.index,
                                player=confirmation["player"],
                                count=confirmation["count"],
                            )
                        )
                elif arena_event.event_type == 6:
                    events.kills.append(
                        Kill(
                            time=packet.clock,
                            packet_index=packet.index,
                            victim=arena_event.data.get("victim"),
                            killer=arena_event.data.get("killer"),
                            assistant=arena_event.data.get("assistant"),
                            extra=arena_event.data.get("extra", {}),
                        )
                    )
                elif arena_event.event_type == 13:
                    events.score_ticks.append(
                        ScoreTick(
                            time=packet.clock,
                            packet_index=packet.index,
                            team=arena_event.data.get("team"),
                            points=arena_event.data.get("points"),
                        )
                    )

        elif packet.type == PACKET_ENTITY_CREATE:
            if len(payload) >= 4:
                events.entities_created.append(_u32(payload, 0))

    events.shot_packets = len(raw_shots)
    events.shots, events.duplicate_shots = _dedupe_shots(raw_shots)
    events.shots.sort(key=lambda shot: (shot.time, shot.packet_index))
    return events
