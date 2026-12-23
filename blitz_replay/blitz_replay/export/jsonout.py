"""Сборка battle.json."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from ..battle import ReplayBattle, VehicleState
from .. import protocol as p
from ..models import Hit
from ..results import ResultField


def _hit(hit: Hit) -> dict:
    return {
        "time": hit.time,
        "potential_damage": hit.potential_damage,
        "applied": hit.applied,
        "shooter": hit.shooter,
        "victim": hit.victim,
        "params_hex": hit.params.hex(),
        "extra_hex": hit.extra.hex(),
    }


def _player(battle: ReplayBattle, s: VehicleState) -> dict:
    r = s.result
    results: dict[str, Any] = {}
    if r is not None:
        results = {
            "damage_dealt": r.field(ResultField.DAMAGE_DEALT), "damage_received": r.damage_received,
            "shots": r.field(ResultField.SHOTS), "hits": r.field(ResultField.DIRECT_HITS),
            "spotting_assist": r.field(ResultField.DAMAGE_ASSISTED_RADIO), "tracking_assist": r.field(ResultField.DAMAGE_ASSISTED_TRACK),
            "xp": r.field(ResultField.XP),
            "mileage": r.field(ResultField.MILEAGE), "credits": r.field(ResultField.CREDITS), "current_hp": r.current_hp,
            "raw_fields": {str(n): v for n, v in sorted(r.raw_fields.items())},
        }
    is_recorder = s.account_id == battle.recorder_account
    return {
        "entity_id": s.entity_id, "account_id": s.account_id,
        "nickname": s.nickname, "team": s.team,
        "team_label": battle.team_label(s.team), "tank_id": s.tank_id,
        "tank_name": battle.meta.get("playerVehicleName") if is_recorder else None,
        "is_recorder": is_recorder,
        "initial_hp": s.initial_hp, "final_hp": s.final_hp,
        "destroyed": s.destroyed, "death_time": s.death_time,
        "killer_id": s.killer,
        "killer": battle.name_of(s.killer) if s.killer else None,
        "first_seen": s.first_seen, "last_seen": s.last_seen,
        "stats": {
            "damage_dealt": s.damage_dealt, "damage_received": s.damage_received,
            "self_damage": s.self_damage, "kills": s.kills, "deaths": s.deaths,
            "kills_confirmed": s.kills_confirmed, "shots": s.shots,
            "hits": s.hits, "penetrations": s.penetrations,
            "hit_damage_potential": s.hit_damage_potential,
            "hit_damage_applied": s.hit_damage_applied, "distance_m": s.distance,
        },
        "battle_results": results,
    }


def _name_list(battle: ReplayBattle, data: dict, key: str, name_key: str, entity_key: str) -> dict:
    return {key: [{**x, name_key: battle.name_of(x.get(entity_key))} for x in data.get(key, [])]}


def _arena_event(battle: ReplayBattle, event) -> dict:
    data = event.data
    t = event.event_type
    if t == p.ARENA_STATISTICS:
        ids = data.get("vehicle_entities", [])
        data = {"vehicle_entities": ids, "vehicle_names": [battle.name_of(i) for i in ids]}
    elif t == p.ARENA_VEHICLE_STATISTICS:
        data = _name_list(battle, data, "confirmations", "player_name", "player")
    elif t == p.ARENA_VEHICLE_KILLED:
        data = {**data, **{
            f"{role}_name": battle.name_of(data.get(role))
            for role in ("victim", "killer", "assistant")
        }}
    elif t == p.ARENA_AVATAR_READY:
        data = {**data, "player_name": battle.name_of(data.get("player"))}
    elif t == p.ARENA_STRATEGIC_POINT_STATUS and "base" in data:
        data = {
            **data,
            "capturing_label": battle.team_label(data["capturing_team"]),
            "owner_label": battle.team_label(data["owner_team"]),
        }
    elif t == p.ARENA_WIN_POINTS:
        data = {**data, "team_label": battle.team_label(data.get("team"))}
    elif t in (p.ARENA_RELOAD_TIME, p.ARENA_RELOAD_TIME_LIST):
        data = _name_list(battle, data, "updates", "vehicle_name", "vehicle")
    return {"time": event.time, "type": t, "kind": event.kind, "data": data}


def _projectile(battle: ReplayBattle, item) -> dict:
    s, end = item.shot, item.end
    return {
        "time": s.time, "shooter_id": s.shooter,
        "shooter": battle.name_of(s.shooter), "projectile_id": s.projectile,
        "outcome": item.outcome,
        "origin": list(item.origin),
        "end": list(item.end_position) if end else None,
        "end_time": end.time if end else None,
        "flight_time": item.flight_time, "distance": item.distance,
        "hits": [
            {"victim_id": h.victim, "victim": battle.name_of(h.victim),
             "applied": h.applied, "potential_damage": h.potential_damage}
            for h in item.hits
        ],
        "impact": (
            {"flags_hex": item.impact.flags.hex(),
             "normal": [item.impact.normal_x, item.impact.normal_y, item.impact.normal_z]}
            if item.impact else None
        ),
    }


def battle_to_dict(battle: ReplayBattle) -> dict:
    ev = battle.events
    end = ev.battle_end
    shooters = {i.shot.projectile: i.shot.shooter for i in battle.projectiles}
    shots = [{
        "time": s.time, "packet_index": s.packet_index, "shooter_id": s.shooter,
        "shooter": battle.name_of(s.shooter), "projectile_id": s.projectile,
        "flags": s.flags, "origin": [s.origin_x, s.origin_y, s.origin_z],
        "velocity": [s.velocity_x, s.velocity_y, s.velocity_z],
        "gravity": s.gravity, "speed": s.speed, "tail_hex": s.tail.hex(),
    } for s in ev.shots]
    hits = [{
        "time": h.time, "packet_index": h.packet_index, "shooter_id": h.shooter,
        "shooter": battle.name_of(h.shooter), "victim_id": h.victim,
        "victim": battle.name_of(h.victim),
        "potential_damage": h.potential_damage, "applied": h.applied,
        "params_hex": h.params.hex(), "extra_hex": h.extra.hex(),
    } for h in ev.hits]
    damage = [{
        "time": d.time, "packet_index": d.packet_index, "attacker_id": d.attacker,
        "attacker": battle.name_of(d.attacker), "victim_id": d.victim,
        "victim": battle.name_of(d.victim), "damage": d.damage,
        "hp_before": d.hp_before, "hp_after": d.hp_after, "kind": d.kind,
        "synthetic": d.synthetic, "estimated": d.estimated, "note": d.note,
        "hit": _hit(d.hit) if d.hit else None,
    } for d in battle.damage_events]
    kills = [{
        "time": k.time, "packet_index": k.packet_index, "victim_id": k.victim,
        "victim": battle.name_of(k.victim), "killer_id": k.killer,
        "killer": battle.name_of(k.killer), "assistant_id": k.assistant,
        "assistant": battle.name_of(k.assistant),
        "extra": {str(key): v for key, v in k.extra.items()},
    } for k in ev.kills]
    score_ticks = [{
        "time": t.time, "team": t.team, "team_label": battle.team_label(t.team),
        "points": t.points,
    } for t in ev.score_ticks]
    bases = [{
        "time": b.time, "base": b.name, "action": b.action, "progress": b.progress,
        "capturing_team": b.capturing_team,
        "capturing_label": battle.team_label(b.capturing_team),
        "owner_team": b.owner_team, "owner_label": battle.team_label(b.owner_team),
    } for b in battle.base_events]
    destructions = [{
        "time": i.event.time, "chunk_entity": i.event.entity,
        "chunk": [int(i.event.x // 100), int(i.event.z // 100)],
        "code": i.event.code, "raw_hex": i.event.raw.hex(),
        "shell_projectile_id": i.projectile,
        "shell_shooter": battle.name_of(shooters[i.projectile]) if i.projectile else None,
    } for i in battle.destructions]
    winner = battle.winner_team
    return {
        "file": battle.path.name, "path": str(battle.path), "meta": battle.meta,
        "header": asdict(battle.header), "arena_unique_id": battle.arena_unique_id,
        "packet_count": battle.packet_count, "duration": battle.duration,
        "teams": {
            "recorder_account": battle.recorder_account,
            "recorder_team": battle.recorder_team,
            "recorder_team_label": battle.team_label(battle.recorder_team),
            "winner_team": winner, "winner_label": battle.team_label(winner),
            "finish_reason": battle.finish_reason,
            "finish_reason_name": battle.finish_reason_name,
        },
        "battle_end": {
            "time": end.time, "winner": end.winner,
            "winner_label": battle.team_label(end.winner), "reason": end.reason,
            "reason_name": battle.finish_reason_name,
        } if end else None,
        "players": [_player(battle, s) for s in battle.vehicle_list()],
        "events": {
            "shots": shots, "hits": hits, "damage": damage, "kills": kills,
            "score_ticks": score_ticks,
            "projectiles": [_projectile(battle, i) for i in battle.projectiles],
            "bases": bases, "destructions": destructions,
        },
        "arena_events": [_arena_event(battle, e) for e in ev.arena_events
                         if e.event_type != 1],  # ростер уже в players
        "diagnostics": {
            "packet_types": {str(k): v for k, v in sorted(ev.packet_type_counts.items())},
            "methods": {str(k): v for k, v in sorted(ev.method_counts.items())},
            "undecoded": dict(sorted(ev.undecoded.items())),
            "shot_packets": ev.shot_packets,
            "duplicate_shots": ev.duplicate_shots,
            "parse_errors": ev.parse_errors, "warnings": battle.warnings,
        },
        "validation": battle.validation,
    }
