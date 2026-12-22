"""Трассеры, разрывы снарядов и разрушения объектов."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field

from .models import Destruction, Hit, Impact, ParsedEvents, ProjectilePoint, Shot
from .protocol import CHUNK_SIZE

SAME_TICK = 0.001  # попадание и конец трассы приходят в один тик
DESTRUCTION_WINDOW = 0.15

Vec = tuple[float, float, float]


@dataclass
class Projectile:
    """Один снаряд: выстрел, конец трассы и то, во что он пришёл."""

    shot: Shot
    end: ProjectilePoint | None = None
    impact: Impact | None = None
    hits: list[Hit] = field(default_factory=list)

    @property
    def outcome(self) -> str:
        if self.hits:
            return "tank"
        # Разрыв без записи о танке: земля, здание или другой объект.
        return "ground_or_object" if self.end else "no_end_point"

    @property
    def flight_time(self) -> float | None:
        """Время полёта по физике.

        Метка времени конца трассы совпадает с меткой выстрела (запись
        идёт одним тиком), поэтому берём горизонтальное расстояние
        до точки разрыва, делённое на горизонтальную скорость.
        """
        if not self.end:
            return None
        horizontal = math.hypot(self.shot.velocity_x, self.shot.velocity_z)
        if not horizontal:
            return None
        x0, _, z0 = self.origin
        return math.hypot(self.end.x - x0, self.end.z - z0) / horizontal

    @property
    def origin(self) -> Vec:
        return self.shot.origin_x, self.shot.origin_y, self.shot.origin_z

    @property
    def end_position(self) -> Vec | None:
        return (self.end.x, self.end.y, self.end.z) if self.end else None

    @property
    def distance(self) -> float | None:
        return math.dist(self.origin, self.end_position) if self.end else None

    def trajectory(self, points: int = 20) -> list[Vec]:
        """Точки трассера от дула до разрыва: x,z — линейно, y — с гравитацией.

        Модель y = y0 + vy·t − g·t²/2 проверена на реплеях: медианное
        отклонение от записанной точки разрыва около 1 см.
        """
        flight = self.flight_time
        if flight is None:
            return []
        s = self.shot
        result = []
        for i in range(points + 1):
            t = flight * i / points
            result.append((
                s.origin_x + s.velocity_x * t,
                s.origin_y + s.velocity_y * t - 0.5 * s.gravity * t * t,
                s.origin_z + s.velocity_z * t,
            ))
        return result


def link_projectiles(events: ParsedEvents) -> list[Projectile]:
    ends = {point.projectile: point for point in events.projectile_points}
    impacts = {impact.projectile: impact for impact in events.impacts}
    projectiles = [
        Projectile(shot, ends.get(shot.projectile), impacts.get(shot.projectile))
        for shot in events.shots
    ]

    by_shooter: dict[int, list[Projectile]] = defaultdict(list)
    for item in projectiles:
        if item.end:
            by_shooter[item.shot.shooter].append(item)

    tracks = defaultdict(list)
    for move in events.movements:
        tracks[move.entity].append(move)

    for hit in events.hits:
        candidates = [
            item for item in by_shooter.get(hit.shooter, [])
            if abs(item.end.time - hit.time) < SAME_TICK
        ]
        if not candidates:
            continue  # не нашли однозначной пары — не выдумываем
        if len(candidates) > 1 and tracks.get(hit.victim):
            victim = min(tracks[hit.victim], key=lambda m: abs(m.time - hit.time))
            position = (victim.x, victim.y, victim.z)
            candidates.sort(key=lambda item: math.dist(item.end_position, position))
        candidates[0].hits.append(hit)
    return projectiles


@dataclass(frozen=True, slots=True)
class DestructionInfo:
    event: Destruction
    projectile: int | None  # снаряд, разорвавшийся тут же, если есть


def _chunk(x: float, z: float) -> tuple[int, int]:
    return int(x // CHUNK_SIZE), int(z // CHUNK_SIZE)


def link_destructions(
    destructions: list[Destruction], projectiles: list[Projectile]
) -> list[DestructionInfo]:
    ends = [item.end for item in projectiles if item.end]
    result = []
    for event in destructions:
        near = [
            end for end in ends
            if abs(end.time - event.time) <= DESTRUCTION_WINDOW
            and _chunk(end.x, end.z) == _chunk(event.x, event.z)
        ]
        best = min(near, key=lambda end: abs(end.time - event.time), default=None)
        result.append(DestructionInfo(event, best.projectile if best else None))
    return result
