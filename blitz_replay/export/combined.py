"""Общие таблицы по нескольким боям и краткая сводка одного боя."""

from __future__ import annotations

import csv
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from ..battle import ReplayBattle
from .csvio import CSV_ENCODING

BATTLE_HEADER = [
    "file", "arena_id", "map", "version", "duration_s",
    "winner_team", "winner", "finish_reason", "results_available",
    "players", "shots", "hits", "damage_events", "kills",
    "damage_dealt_replay", "damage_dealt_results",
    "damage_received_replay", "damage_received_results",
    "self_damage", "reconciled_damage_events",
    "recorder", "recorder_damage_dealt", "recorder_damage_received",
    "recorder_kills",
    "tracer_hits", "tracer_bursts", "base_captures", "destroyed_objects",
]
PLAYER_HEADER = [
    "file", "arena_id", "map", "entity_id", "account_id", "nickname",
    "team", "team_label", "tank_id", "is_recorder",
    "damage_dealt", "damage_received", "self_damage", "kills", "deaths",
    "shots", "hits", "penetrations", "distance_m",
    "br_damage_dealt", "br_damage_received", "br_shots", "br_hits",
    "br_spotting_assist", "br_tracking_assist", "br_xp", "br_credits",
]


def _outcome_counts(battle: ReplayBattle) -> list[int]:
    outcomes = [p.outcome for p in battle.projectiles]
    return [
        outcomes.count("tank"),
        outcomes.count("ground_or_object"),
        sum(1 for b in battle.base_events if b.action == "captured"),
        len(battle.destructions),
    ]


def _battle_row(battle: ReplayBattle) -> list[Any]:
    v, rec = battle.validation, battle.recorder
    has_results = v.get("results_available")
    return [
        battle.path.name, battle.arena_unique_id or "",
        battle.meta.get("mapName", ""), battle.header.client_version,
        f"{battle.duration:.1f}",
        battle.winner_team if battle.winner_team is not None else "",
        battle.team_label(battle.winner_team), battle.finish_reason_name,
        int(bool(has_results)), len(battle.vehicles),
        len(battle.events.shots), len(battle.events.hits),
        len(battle.damage_events), len(battle.events.kills),
        v.get("damage_dealt_replay", ""),
        v.get("damage_dealt_results", "") if has_results else "",
        v.get("damage_received_replay", ""),
        v.get("damage_received_results", "") if has_results else "",
        v.get("self_damage_total", ""), v.get("reconciled_damage_events", 0),
        rec.nickname if rec else "",
        rec.damage_dealt if rec else "", rec.damage_received if rec else "",
        rec.kills if rec else "",
        *_outcome_counts(battle),
    ]


def _player_rows(battle: ReplayBattle) -> list[list[Any]]:
    rows = []
    for s in battle.vehicle_list():
        r = s.result
        rows.append([
            battle.path.name, battle.arena_unique_id or "",
            battle.meta.get("mapName", ""), s.entity_id, s.account_id or "",
            s.nickname, s.team if s.team is not None else "",
            battle.team_label(s.team), s.tank_id or "",
            int(s.account_id == battle.recorder_account),
            s.damage_dealt, s.damage_received, s.self_damage, s.kills,
            s.deaths, s.shots, s.hits, s.penetrations, f"{s.distance:.1f}",
            *(
                [r.field(8), r.damage_received, r.field(4), r.field(5),
                 r.field(9), r.field(10), r.field(23), r.field(2)]
                if r else [""] * 8
            ),
        ])
    return rows


class CombinedWriter:
    """Дописывает строки в all_battles.csv / all_players.csv по одному бою.

    Бои не хранятся в памяти: после add() объект боя можно выбросить.
    """

    def __init__(self, out_root: str | Path) -> None:
        self._root = Path(out_root)
        self._stack = ExitStack()
        self._battles = None
        self._players = None

    def __enter__(self) -> "CombinedWriter":
        self._root.mkdir(parents=True, exist_ok=True)
        self._battles = self._open("all_battles.csv", BATTLE_HEADER)
        self._players = self._open("all_players.csv", PLAYER_HEADER)
        return self

    def __exit__(self, *exc) -> None:
        self._stack.close()

    def _open(self, name: str, header: list[str]):
        handle = self._stack.enter_context(
            (self._root / name).open("w", encoding=CSV_ENCODING, newline="")
        )
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        return writer

    def add(self, battle: ReplayBattle) -> None:
        self._battles.writerow(_battle_row(battle))
        self._players.writerows(_player_rows(battle))


def write_combined(battles: list[ReplayBattle], out_root: str | Path) -> None:
    """Совместимость: то же, что CombinedWriter, для готового списка боёв."""
    with CombinedWriter(out_root) as writer:
        for battle in battles:
            writer.add(battle)


def battle_summary(battle: ReplayBattle) -> dict:
    v, rec = battle.validation, battle.recorder
    has_results = v.get("results_available")
    hits, bursts, captures, destroyed = _outcome_counts(battle)
    return {
        "file": battle.path.name,
        "arena_id": battle.arena_unique_id,
        "map": battle.meta.get("mapName", ""),
        "version": battle.header.client_version,
        "duration": battle.duration,
        "winner_team": battle.winner_team,
        "winner": battle.team_label(battle.winner_team),
        "finish_reason": battle.finish_reason,
        "finish_reason_name": battle.finish_reason_name,
        "players": len(battle.vehicles),
        "shots": len(battle.events.shots),
        "hits": len(battle.events.hits),
        "damage_events": len(battle.damage_events),
        "kills": len(battle.events.kills),
        "results_available": has_results,
        "damage_dealt": v.get("damage_dealt_replay"),
        "damage_dealt_results": v.get("damage_dealt_results") if has_results else None,
        "damage_received": v.get("damage_received_replay"),
        "damage_received_results": v.get("damage_received_results") if has_results else None,
        "self_damage": v.get("self_damage_total"),
        "reconciled_damage_events": v.get("reconciled_damage_events", 0),
        "damage_attribution_mismatches": v.get("damage_attribution_mismatches", []),
        "shots_results": sum(s.result_shots or 0 for s in battle.vehicles.values()),
        "hits_results": sum(s.result_hits or 0 for s in battle.vehicles.values()),
        "recorder": rec.nickname if rec else battle.meta.get("playerName", ""),
        "recorder_damage_dealt": rec.damage_dealt if rec else "",
        "recorder_damage_received": rec.damage_received if rec else "",
        "recorder_kills": rec.kills if rec else "",
        "tracer_hits": hits,
        "tracer_bursts": bursts,
        "base_captures": captures,
        "destroyed_objects": destroyed,
    }
