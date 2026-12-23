"""Типы событий, извлекаемых из data.replay."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from .arena import ArenaEvent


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


@dataclass(frozen=True, slots=True)
class Destruction:
    """Разрушение объекта карты. Известен только сектор 100×100 м."""

    time: float
    packet_index: int
    entity: int
    x: float  # положение сущности сектора, а не самого объекта
    z: float
    code: int
    raw: bytes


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
    destructions: list[Destruction] = field(default_factory=list)
    chunks: dict[int, tuple[float, float]] = field(default_factory=dict)
    undecoded: Counter = field(default_factory=Counter)
    packet_type_counts: Counter = field(default_factory=Counter)
    method_counts: Counter = field(default_factory=Counter)
    shot_packets: int = 0
    duplicate_shots: int = 0
    parse_errors: list[str] = field(default_factory=list)
