"""CSV-таблицы боя. Каждая — заголовок + функция, отдающая строки."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from ..battle import ReplayBattle
from ..objectives import BASE_NAMES
from ..protocol import GAME_ENTITY
from .csvio import blank, num, write_csv

Rows = Callable[[ReplayBattle], Iterable[list[Any]]]


@dataclass(frozen=True)
class Table:
    filename: str
    header: list[str]
    rows: Rows
    option: str | None = None  # имя флага export_battle, если таблица необязательна


TABLES: list[Table] = []


def table(filename: str, header: list[str], option: str | None = None):
    def register(func: Rows) -> Rows:
        TABLES.append(Table(filename, header, func, option))
        return func
    return register


# --- игроки ------------------------------------------------------------

@table(
    "players.csv",
    [
        "entity_id", "account_id", "nickname", "team", "team_label",
        "tank_id", "is_recorder", "initial_hp", "final_hp", "destroyed",
        "death_time", "killer", "first_seen", "last_seen",
        "damage_dealt", "damage_received", "self_damage", "kills", "deaths",
        "kills_confirmed", "shots", "hits", "penetrations",
        "hit_damage_potential", "hit_damage_applied", "distance_m",
        "br_damage_dealt", "br_damage_received", "br_shots", "br_hits",
        "br_spotting_assist", "br_tracking_assist", "br_xp", "br_credits",
    ],
)
def players(battle):
    for s in battle.vehicle_list():
        r = s.result
        yield [
            s.entity_id, s.account_id or "", s.nickname, s.team or "",
            battle.team_label(s.team), s.tank_id or "",
            int(s.account_id == battle.recorder_account),
            blank(s.initial_hp), blank(s.final_hp), int(s.destroyed),
            num(s.death_time), battle.name_of(s.killer) if s.killer else "",
            num(s.first_seen), num(s.last_seen),
            s.damage_dealt, s.damage_received, s.self_damage, s.kills,
            s.deaths, s.kills_confirmed, s.shots, s.hits, s.penetrations,
            s.hit_damage_potential, s.hit_damage_applied, f"{s.distance:.1f}",
            *(
                [r.field(8), r.damage_received, r.field(4), r.field(5),
                 r.field(9), r.field(10), r.field(23), r.field(2)]
                if r else [""] * 8
            ),
        ]


# --- стрельба ------------------------------------------------------------

@table(
    "shots.csv",
    [
        "time", "shooter_id", "shooter", "projectile_id", "flags",
        "origin_x", "origin_y", "origin_z",
        "velocity_x", "velocity_y", "velocity_z",
        "gravity", "speed", "tail_hex", "packet_index",
    ],
)
def shots(battle):
    for s in battle.events.shots:
        yield [
            f"{s.time:.3f}", s.shooter, battle.name_of(s.shooter), s.projectile,
            s.flags, f"{s.origin_x:.3f}", f"{s.origin_y:.3f}", f"{s.origin_z:.3f}",
            f"{s.velocity_x:.3f}", f"{s.velocity_y:.3f}", f"{s.velocity_z:.3f}",
            f"{s.gravity:.4f}", f"{s.speed:.2f}", s.tail.hex(), s.packet_index,
        ]


@table(
    "hits.csv",
    [
        "time", "shooter_id", "shooter", "victim_id", "victim",
        "potential_damage", "applied", "params_hex", "extra_hex", "packet_index",
    ],
)
def hits(battle):
    for h in battle.events.hits:
        yield [
            f"{h.time:.3f}", h.shooter, battle.name_of(h.shooter), h.victim,
            battle.name_of(h.victim), h.potential_damage, int(bool(h.applied)),
            h.params.hex(), h.extra.hex(), h.packet_index,
        ]


@table(
    "tracers.csv",
    [
        "shot_time", "shooter_id", "shooter", "projectile_id", "outcome",
        "victim_id", "victim", "applied", "potential_damage",
        "origin_x", "origin_y", "origin_z", "end_x", "end_y", "end_z",
        "end_time", "flight_time_s", "distance_m", "has_impact_record",
    ],
)
def tracers(battle):
    """Один снаряд — одна строка: откуда, куда и чем закончился полёт."""
    for item in battle.projectiles:
        s, end, hit = item.shot, item.end, (item.hits[0] if item.hits else None)
        yield [
            f"{s.time:.3f}", s.shooter, battle.name_of(s.shooter), s.projectile,
            item.outcome, hit.victim if hit else "",
            battle.name_of(hit.victim) if hit else "",
            int(bool(hit.applied)) if hit else "",
            hit.potential_damage if hit else "",
            f"{s.origin_x:.3f}", f"{s.origin_y:.3f}", f"{s.origin_z:.3f}",
            num(end and end.x), num(end and end.y), num(end and end.z),
            num(end and end.time), num(item.flight_time),
            num(item.distance, 1), int(item.impact is not None),
        ]


@table(
    "tracer_paths.csv",
    ["projectile_id", "shooter", "step", "x", "y", "z"],
    option="tracer_paths",
)
def tracer_paths(battle):
    for item in battle.projectiles:
        for step, (x, y, z) in enumerate(item.trajectory()):
            yield [
                item.shot.projectile, battle.name_of(item.shot.shooter),
                step, f"{x:.3f}", f"{y:.3f}", f"{z:.3f}",
            ]


@table(
    "bursts.csv",
    [
        "time", "shooter_id", "shooter", "projectile_id", "x", "y", "z",
        "flight_time_s", "distance_m", "has_impact_record", "impact_flags_hex",
        "normal_x", "normal_y", "normal_z",
    ],
)
def bursts(battle):
    """Разрывы снарядов не по танку: земля, постройки, объекты."""
    for item in battle.projectiles:
        if item.outcome != "ground_or_object":
            continue
        end, imp = item.end, item.impact
        yield [
            f"{end.time:.3f}", item.shot.shooter,
            battle.name_of(item.shot.shooter), item.shot.projectile,
            f"{end.x:.3f}", f"{end.y:.3f}", f"{end.z:.3f}",
            num(item.flight_time), num(item.distance, 1), int(imp is not None),
            imp.flags.hex() if imp else "",
            num(imp and imp.normal_x, 2), num(imp and imp.normal_y, 2),
            num(imp and imp.normal_z, 2),
        ]


# --- урон и киллы ----------------------------------------------------------

@table(
    "damage.csv",
    [
        "time", "attacker_id", "attacker", "victim_id", "victim",
        "damage", "hp_before", "hp_after", "kind", "synthetic",
        "estimated", "note",
        "hit_time", "hit_potential_damage", "hit_applied", "packet_index",
    ],
)
def damage(battle):
    for d in battle.damage_events:
        h = d.hit
        yield [
            f"{d.time:.3f}", d.attacker, battle.name_of(d.attacker), d.victim,
            battle.name_of(d.victim), d.damage, d.hp_before, d.hp_after, d.kind,
            int(d.synthetic), int(d.estimated), d.note,
            f"{h.time:.3f}" if h else "",
            h.potential_damage if h else "", h.applied if h else "",
            d.packet_index,
        ]


@table(
    "kills.csv",
    [
        "time", "victim_id", "victim", "killer_id", "killer",
        "assistant_id", "assistant", "packet_index",
    ],
)
def kills(battle):
    for k in battle.events.kills:
        yield [
            f"{k.time:.3f}", k.victim, battle.name_of(k.victim),
            k.killer or "", battle.name_of(k.killer),
            k.assistant or "", battle.name_of(k.assistant), k.packet_index,
        ]


# --- цели боя и карта --------------------------------------------------------

@table(
    "bases.csv",
    [
        "time", "base", "action", "progress", "capturing_team",
        "capturing_label", "owner_team", "owner_label", "packet_index",
    ],
)
def bases(battle):
    for e in battle.base_events:
        yield [
            f"{e.time:.3f}", e.name, e.action, e.progress,
            blank(e.capturing_team), battle.team_label(e.capturing_team)
            if e.capturing_team else "",
            blank(e.owner_team),
            battle.team_label(e.owner_team) if e.owner_team else "",
            e.packet_index,
        ]


@table(
    "score.csv",
    ["time", "team", "team_label", "points"],
)
def score(battle):
    for t in battle.events.score_ticks:
        yield [f"{t.time:.3f}", blank(t.team), battle.team_label(t.team), blank(t.points)]


@table(
    "destruction.csv",
    [
        "time", "chunk_entity", "chunk_x", "chunk_z", "code_hex", "raw_hex",
        "shell_projectile_id", "shell_shooter", "packet_index",
    ],
)
def destruction(battle):
    """Разрушенные объекты карты. Положение — сектор 100×100 м."""
    shooters = {i.shot.projectile: i.shot.shooter for i in battle.projectiles}
    for info in battle.destructions:
        e = info.event
        yield [
            f"{e.time:.3f}", e.entity, int(e.x // 100), int(e.z // 100),
            f"{e.code:02x}", e.raw.hex(), blank(info.projectile),
            battle.name_of(shooters[info.projectile]) if info.projectile else "",
            e.packet_index,
        ]


# --- траектории и прочие потоки ---------------------------------------------

@table(
    "movement.csv",
    [
        "time", "entity_id", "entity", "is_camera", "x", "y", "z",
        "yaw_deg", "pitch_deg", "roll_deg",
        "error_x", "error_y", "error_z", "volatile",
    ],
    option="movement",
)
def movement(battle):
    for m in battle.events.movements:
        camera = m.entity == GAME_ENTITY
        yield [
            f"{m.time:.3f}", m.entity,
            "__camera__" if camera else battle.name_of(m.entity), int(camera),
            f"{m.x:.3f}", f"{m.y:.3f}", f"{m.z:.3f}",
            f"{math.degrees(m.yaw):.3f}", f"{math.degrees(m.pitch):.3f}",
            f"{math.degrees(m.roll):.3f}",
            f"{m.error_x:.3f}", f"{m.error_y:.3f}", f"{m.error_z:.3f}",
            int(m.volatile),
        ]


@table(
    "turret.csv",
    ["time", "entity_id", "entity", "raw", "yaw_rad", "yaw_deg"],
    option="turret",
)
def turret(battle):
    for t in battle.events.turret_yaws:
        yield [
            f"{t.time:.3f}", t.entity, battle.name_of(t.entity), t.raw,
            f"{t.yaw:.6f}", f"{math.degrees(t.yaw):.3f}",
        ]


@table(
    "visibility.csv",
    ["time", "entity_id", "entity", "visible"],
    option="visibility",
)
def visibility(battle):
    for v in battle.events.visibility:
        yield [f"{v.time:.3f}", v.entity, battle.name_of(v.entity), int(v.visible)]


def write_tables(battle: ReplayBattle, out_dir: Path, enabled: dict[str, bool]) -> None:
    for tbl in TABLES:
        if tbl.option is None or enabled.get(tbl.option, False):
            write_csv(out_dir / tbl.filename, tbl.header, tbl.rows(battle))
