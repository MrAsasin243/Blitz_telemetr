"""Единая хронология боя (timeline.csv)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..battle import ReplayBattle
from .csvio import write_csv

# Порядок внутри одного тика. Старые виды сохраняют прежние номера.
ORDER = {
    "shot": 0, "hit": 1, "burst": 1.5, "damage": 2, "kill": 3,
    "destruction": 3.5, "base": 3.7, "battle_end": 4,
}

HEADER = [
    "time", "kind", "actor_id", "actor", "target_id", "target", "value", "details",
]


@dataclass(frozen=True)
class Entry:
    time: float
    kind: str
    packet: int
    actor: Any = None
    target: Any = None
    value: str = ""
    details: str = ""
    label: str | None = None  # то, что пишется в колонку kind


def _entries(battle: ReplayBattle) -> list[Entry]:
    out: list[Entry] = []
    for s in battle.events.shots:
        out.append(Entry(
            s.time, "shot", s.packet_index, s.shooter, None, f"flags={s.flags}",
            f"projectile={s.projectile}, speed={s.speed:.1f}, "
            f"origin=({s.origin_x:.1f},{s.origin_y:.1f},{s.origin_z:.1f})",
        ))
    for h in battle.events.hits:
        out.append(Entry(
            h.time, "hit", h.packet_index, h.shooter, h.victim,
            str(h.potential_damage), f"applied={h.applied}",
        ))
    for item in battle.projectiles:
        if item.outcome == "ground_or_object":
            e = item.end
            out.append(Entry(
                e.time, "burst", e.packet_index, item.shot.shooter, None, "",
                f"projectile={item.shot.projectile}, "
                f"pos=({e.x:.1f},{e.y:.1f},{e.z:.1f})",
            ))
    for d in battle.damage_events:
        out.append(Entry(
            d.time, "damage", d.packet_index, d.attacker, d.victim,
            str(d.damage),
            f"kind={d.kind}, hp {d.hp_before}->{d.hp_after}"
            + (", estimated" if d.estimated else ""),
        ))
    for k in battle.events.kills:
        out.append(Entry(
            k.time, "kill", k.packet_index, k.killer, k.victim, "",
            f"assistant={battle.name_of(k.assistant)}" if k.assistant else "",
        ))
    for info in battle.destructions:
        e = info.event
        out.append(Entry(
            e.time, "destruction", e.packet_index, None,
            None, f"{e.code:02x}",
            f"chunk=({int(e.x // 100)},{int(e.z // 100)}), raw={e.raw.hex()}",
        ))
    for b in battle.base_events:
        out.append(Entry(
            b.time, "base", b.packet_index, b.capturing_team, None,
            str(b.progress), f"base={b.name}, action={b.action}, "
            f"owner={b.owner_team}", label=f"base_{b.action}",
        ))
    end = battle.events.battle_end
    if end is not None:
        out.append(Entry(
            end.time, "battle_end", end.packet_index, None, None, str(end.winner),
            f"reason={end.reason} ({battle.finish_reason_name})",
        ))
    return out


def write_timeline(battle: ReplayBattle, path: Path) -> None:
    entries = sorted(_entries(battle), key=lambda e: (e.time, ORDER[e.kind], e.packet))
    rows = []
    for e in entries:
        is_base = e.kind == "base"
        actor = e.actor
        rows.append([
            f"{e.time:.3f}", e.label or e.kind,
            actor if actor is not None else "",
            battle.team_label(actor) if is_base and actor else battle.name_of(actor),
            e.target if e.target is not None else "",
            battle.name_of(e.target), e.value, e.details,
        ])
    write_csv(path, HEADER, rows)
