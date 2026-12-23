"""Сборка боя из архива реплея."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .archive import open_archive
from .arena import RosterEntry, roster_from_events
from .damage import DamageEvent, attach_hits, derive_damage, reconcile_merged_damage
from .models import BattleEnd, ParsedEvents
from .events import parse_events
from .objectives import BaseEvent, base_timeline
from .protocol import GAME_ENTITY, UNKNOWN_ENTITY
from .results import BattleResults, parse_battle_results
from .stream import ReplayHeader, iter_packets, parse_header
from . import versions
from .validation import build_validation
from .vehicles import (
    VehicleState,
    apply_kills,
    compute_distance,
    compute_stats,
    fill_missing_hp,
    first_last_seen,
    merge_vehicles,
)
from .world import DestructionInfo, Projectile, link_destructions, link_projectiles

FINISH_REASON_NAMES = {
    1: "уничтожение команды",
    6: "очки превосходства",
}


@dataclass
class ReplayBattle:
    path: Path
    meta: dict
    header: ReplayHeader
    results: BattleResults | None
    roster: dict[int, RosterEntry]
    vehicles: dict[int, VehicleState]
    events: ParsedEvents
    damage_events: list[DamageEvent]
    packet_count: int
    recorder_account: int | None
    recorder_team: int | None
    warnings: list[str] = field(default_factory=list)
    validation: dict = field(default_factory=dict)
    projectiles: list[Projectile] = field(default_factory=list)
    base_events: list[BaseEvent] = field(default_factory=list)
    destructions: list[DestructionInfo] = field(default_factory=list)

    @property
    def battle_end(self) -> BattleEnd | None:
        return self.events.battle_end

    @property
    def winner_team(self) -> int | None:
        if self.events.battle_end is not None:
            return self.events.battle_end.winner
        if self.results is not None:
            return self.results.winner_team
        return None

    @property
    def finish_reason(self) -> int | None:
        if self.events.battle_end is not None:
            return self.events.battle_end.reason
        if self.results is not None:
            return self.results.finish_reason
        return None

    @property
    def finish_reason_name(self) -> str:
        reason = self.finish_reason
        if reason is None:
            return "неизвестно"
        return FINISH_REASON_NAMES.get(reason, f"код {reason}")

    @property
    def duration(self) -> float:
        value = self.meta.get("battleDuration")
        if value:
            try:
                return float(value)
            except (TypeError, ValueError):
                pass
        if self.events.battle_end is not None:
            return self.events.battle_end.time
        if self.events.movements:
            return max(m.time for m in self.events.movements)
        return 0.0

    @property
    def arena_unique_id(self) -> int | None:
        if self.results is not None:
            return self.results.arena_unique_id
        raw = self.meta.get("arenaUniqueId")
        try:
            return int(raw) if raw is not None else None
        except (TypeError, ValueError):
            return None

    def name_of(self, entity: int | None) -> str:
        if entity is None:
            return ""
        if entity == GAME_ENTITY:
            return "GAME"
        if entity == UNKNOWN_ENTITY:
            return "UNKNOWN"
        state = self.vehicles.get(entity)
        if state and state.nickname:
            return state.nickname
        entry = self.roster.get(entity)
        if entry and entry.nickname:
            return entry.nickname
        return f"#{entity}"

    def team_of(self, entity: int | None) -> int | None:
        if entity is None:
            return None
        state = self.vehicles.get(entity)
        if state:
            return state.team
        entry = self.roster.get(entity)
        return entry.team if entry else None

    def team_label(self, team: int | None) -> str:
        if team is None:
            return "?"
        if self.recorder_team is None:
            return f"команда {team}"
        return "союзники" if team == self.recorder_team else "противники"

    @property
    def recorder(self) -> VehicleState | None:
        return next(
            (s for s in self.vehicles.values()
             if s.account_id == self.recorder_account),
            None,
        )

    def vehicle_list(self) -> list[VehicleState]:
        return sorted(
            self.vehicles.values(),
            key=lambda state: (state.team or 0, state.nickname.lower(), state.entity_id),
        )


def _to_int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_replay(path: str | Path) -> ReplayBattle:
    path = Path(path)
    archive = open_archive(path)
    header = parse_header(archive.data_replay)
    # Пакеты разбираются потоком: их десятки тысяч, и список объектов
    # держал бы в памяти лишнюю копию всего data.replay.
    events = parse_events(iter_packets(archive.data_replay, header.packet_start))
    packet_count = sum(events.packet_type_counts.values())

    warnings = list(events.parse_errors)
    version_warning = versions.warning_for(header.client_version)
    if version_warning:
        warnings.append(version_warning)
    try:
        results = parse_battle_results(archive.battle_results_dat)
    except ValueError as exc:
        results = None
        warnings.append(f"battle_results.dat не разобран: {exc}")
    if results is None:
        warnings.append("battle_results.dat отсутствует или пуст")

    roster = roster_from_events(events.arena_events)
    vehicles = merge_vehicles(results, roster)
    first_last_seen(events, vehicles)
    fill_missing_hp(events, vehicles, warnings)
    damage_events = derive_damage(events, vehicles, warnings)
    attach_hits(damage_events, events.hits)
    apply_kills(events, vehicles, damage_events, warnings)
    reconciled = reconcile_merged_damage(events, vehicles, damage_events, warnings)
    compute_stats(events, vehicles, damage_events)
    compute_distance(events, vehicles)

    recorder_account = _to_int(archive.meta.get("dbid"))
    projectiles = link_projectiles(events)
    battle = ReplayBattle(
        path=path,
        meta=archive.meta,
        header=header,
        results=results,
        roster=roster,
        vehicles=vehicles,
        events=events,
        damage_events=sorted(damage_events, key=lambda e: (e.time, e.packet_index)),
        packet_count=packet_count,
        recorder_account=recorder_account,
        recorder_team=None,
        warnings=warnings,
        projectiles=projectiles,
        base_events=base_timeline(events.arena_events),
        destructions=link_destructions(events.destructions, projectiles),
    )
    if recorder_account is not None and battle.recorder:
        battle.recorder_team = battle.recorder.team
    battle.validation = build_validation(battle)
    battle.validation["reconciled_damage_events"] = reconciled
    return battle
