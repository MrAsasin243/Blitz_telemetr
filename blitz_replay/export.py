"""Экспорт разобранного боя в JSON/CSV/Markdown."""

from __future__ import annotations

import csv
import json
import math
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .battle import ReplayBattle, VehicleState
from .events import GAME_ENTITY

CSV_ENCODING = "utf-8-sig"


def _write_csv(
    path: Path, header: list[str], rows: Iterable[list[Any]]
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding=CSV_ENCODING, newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def _md_escape(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ").strip()


def _fmt_number(value: float | int | None, digits: int = 1) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _team_name(battle: ReplayBattle, team: int | None) -> str:
    if team is None:
        return "?"
    label = battle.team_label(team)
    return f"{label} ({team})"


def _player_kind(battle: ReplayBattle, state: VehicleState) -> str:
    return "вы" if state.account_id == battle.recorder_account else ""


def _tank_label(battle: ReplayBattle, state: VehicleState) -> str:
    if state.tank_id is None:
        return "?"
    if state.account_id == battle.recorder_account:
        vehicle_name = battle.meta.get("playerVehicleName")
        if vehicle_name:
            return f"{state.tank_id} ({vehicle_name})"
    return str(state.tank_id)


def _damage_display(state: VehicleState) -> str:
    replay = state.damage_dealt
    result = state.result_damage_dealt
    if result is None or result == replay:
        return str(replay)
    return f"{replay} (рез. {result})"


def _received_display(state: VehicleState) -> str:
    replay = state.damage_received
    result = state.result_damage_received
    if result is None or result == replay:
        return str(replay)
    return f"{replay} (рез. {result})"


def _player_dict(battle: ReplayBattle, state: VehicleState) -> dict:
    result = state.result
    result_data: dict[str, Any] = {}
    if result is not None:
        result_data = {
            "damage_dealt": result.field(8),
            "damage_received": result.damage_received,
            "shots": result.field(4),
            "hits": result.field(5),
            "spotting_assist": result.field(9),
            "tracking_assist": result.field(10),
            "xp": result.field(23),
            "credits": result.field(2),
            "current_hp": result.current_hp,
            "raw_fields": {
                str(number): values
                for number, values in sorted(result.raw_fields.items())
            },
        }
    return {
        "entity_id": state.entity_id,
        "account_id": state.account_id,
        "nickname": state.nickname,
        "team": state.team,
        "team_label": battle.team_label(state.team),
        "tank_id": state.tank_id,
        "tank_name": (
            battle.meta.get("playerVehicleName")
            if state.account_id == battle.recorder_account
            else None
        ),
        "is_recorder": state.account_id == battle.recorder_account,
        "initial_hp": state.initial_hp,
        "final_hp": state.final_hp,
        "destroyed": state.destroyed,
        "death_time": state.death_time,
        "killer_id": state.killer,
        "killer": battle.name_of(state.killer) if state.killer else None,
        "first_seen": state.first_seen,
        "last_seen": state.last_seen,
        "stats": {
            "damage_dealt": state.damage_dealt,
            "damage_received": state.damage_received,
            "self_damage": state.self_damage,
            "kills": state.kills,
            "deaths": state.deaths,
            "kills_confirmed": state.kills_confirmed,
            "shots": state.shots,
            "hits": state.hits,
            "penetrations": state.penetrations,
            "hit_damage_potential": state.hit_damage_potential,
            "hit_damage_applied": state.hit_damage_applied,
            "distance_m": state.distance,
        },
        "battle_results": result_data,
    }


def _hit_dict(hit) -> dict:
    return {
        "time": hit.time,
        "shooter": hit.shooter,
        "victim": hit.victim,
        "potential_damage": hit.potential_damage,
        "applied": hit.applied,
        "params_hex": hit.params.hex(),
        "extra_hex": hit.extra.hex(),
    }


def _arena_event_dict(battle: ReplayBattle, event) -> dict:
    data = event.data
    result = {
        "time": event.time,
        "type": event.event_type,
        "kind": event.kind,
        "data": data,
    }
    if event.event_type == 4:
        entities = data.get("vehicle_entities", [])
        result["data"] = {
            "vehicle_entities": entities,
            "vehicle_names": [battle.name_of(entity) for entity in entities],
        }
    elif event.event_type == 5:
        confirmations = []
        for confirmation in data.get("confirmations", []):
            confirmations.append(
                {
                    **confirmation,
                    "player_name": battle.name_of(confirmation.get("player")),
                }
            )
        result["data"] = {"confirmations": confirmations}
    elif event.event_type == 6:
        result["data"] = {
            **data,
            "victim_name": battle.name_of(data.get("victim")),
            "killer_name": battle.name_of(data.get("killer")),
            "assistant_name": battle.name_of(data.get("assistant")),
        }
    elif event.event_type == 7:
        result["data"] = {
            **data,
            "player_name": battle.name_of(data.get("player")),
        }
    elif event.event_type == 13:
        result["data"] = {
            **data,
            "team_label": battle.team_label(data.get("team")),
        }
    elif event.event_type == 15:
        metrics = []
        for metric in data.get("metrics", []):
            metrics.append(
                {
                    **metric,
                    "player_name": battle.name_of(metric.get("player")),
                }
            )
        result["data"] = {"metrics": metrics}
    elif event.event_type == 17:
        entries = []
        for entry in data.get("entries", []):
            entries.append(
                {
                    **entry,
                    "player_name": battle.name_of(entry.get("player")),
                }
            )
        result["data"] = {"entries": entries}
    return result


def battle_to_dict(battle: ReplayBattle) -> dict:
    header = asdict(battle.header)
    players = [_player_dict(battle, state) for state in battle.vehicle_list()]

    shots = []
    for shot in battle.events.shots:
        shots.append(
            {
                "time": shot.time,
                "packet_index": shot.packet_index,
                "shooter_id": shot.shooter,
                "shooter": battle.name_of(shot.shooter),
                "projectile_id": shot.projectile,
                "flags": shot.flags,
                "origin": [shot.origin_x, shot.origin_y, shot.origin_z],
                "velocity": [shot.velocity_x, shot.velocity_y, shot.velocity_z],
                "gravity": shot.gravity,
                "speed": shot.speed,
                "tail_hex": shot.tail.hex(),
            }
        )

    hits = []
    for hit in battle.events.hits:
        hits.append(
            {
                "time": hit.time,
                "packet_index": hit.packet_index,
                "shooter_id": hit.shooter,
                "shooter": battle.name_of(hit.shooter),
                "victim_id": hit.victim,
                "victim": battle.name_of(hit.victim),
                "potential_damage": hit.potential_damage,
                "applied": hit.applied,
                "params_hex": hit.params.hex(),
                "extra_hex": hit.extra.hex(),
            }
        )

    damage_events = []
    for damage in battle.damage_events:
        item = {
            "time": damage.time,
            "packet_index": damage.packet_index,
            "attacker_id": damage.attacker,
            "attacker": battle.name_of(damage.attacker),
            "victim_id": damage.victim,
            "victim": battle.name_of(damage.victim),
            "damage": damage.damage,
            "hp_before": damage.hp_before,
            "hp_after": damage.hp_after,
            "kind": damage.kind,
            "synthetic": damage.synthetic,
            "estimated": damage.estimated,
            "note": damage.note,
            "hit": _hit_dict(damage.hit) if damage.hit else None,
        }
        damage_events.append(item)

    kills = []
    for kill in battle.events.kills:
        kills.append(
            {
                "time": kill.time,
                "packet_index": kill.packet_index,
                "victim_id": kill.victim,
                "victim": battle.name_of(kill.victim),
                "killer_id": kill.killer,
                "killer": battle.name_of(kill.killer),
                "assistant_id": kill.assistant,
                "assistant": battle.name_of(kill.assistant),
                "extra": {str(key): value for key, value in kill.extra.items()},
            }
        )

    score_ticks = [
        {
            "time": tick.time,
            "team": tick.team,
            "team_label": battle.team_label(tick.team),
            "points": tick.points,
        }
        for tick in battle.events.score_ticks
    ]

    arena_events = [
        _arena_event_dict(battle, event)
        for event in battle.events.arena_events
        if event.event_type != 1  # ростер уже есть в players
    ]

    winner = battle.winner_team
    return {
        "file": battle.path.name,
        "path": str(battle.path),
        "meta": battle.meta,
        "header": header,
        "arena_unique_id": battle.arena_unique_id,
        "packet_count": battle.packet_count,
        "duration": battle.duration,
        "teams": {
            "recorder_account": battle.recorder_account,
            "recorder_team": battle.recorder_team,
            "recorder_team_label": battle.team_label(battle.recorder_team),
            "winner_team": winner,
            "winner_label": battle.team_label(winner),
            "finish_reason": battle.finish_reason,
            "finish_reason_name": battle.finish_reason_name,
        },
        "battle_end": (
            {
                "time": battle.events.battle_end.time,
                "winner": battle.events.battle_end.winner,
                "winner_label": battle.team_label(battle.events.battle_end.winner),
                "reason": battle.events.battle_end.reason,
                "reason_name": battle.finish_reason_name,
            }
            if battle.events.battle_end
            else None
        ),
        "players": players,
        "events": {
            "shots": shots,
            "hits": hits,
            "damage": damage_events,
            "kills": kills,
            "score_ticks": score_ticks,
        },
        "arena_events": arena_events,
        "diagnostics": {
            "packet_types": {
                str(packet_type): count
                for packet_type, count in sorted(battle.events.packet_type_counts.items())
            },
            "methods": {
                str(method): count
                for method, count in sorted(battle.events.method_counts.items())
            },
            "shot_packets": battle.events.shot_packets,
            "duplicate_shots": battle.events.duplicate_shots,
            "parse_errors": battle.events.parse_errors,
            "warnings": battle.warnings,
        },
        "validation": battle.validation,
    }


def _write_movement(battle: ReplayBattle, path: Path) -> None:
    rows = []
    for movement in battle.events.movements:
        is_camera = movement.entity == GAME_ENTITY
        rows.append(
            [
                f"{movement.time:.3f}",
                movement.entity,
                "__camera__" if is_camera else battle.name_of(movement.entity),
                1 if is_camera else 0,
                f"{movement.x:.3f}",
                f"{movement.y:.3f}",
                f"{movement.z:.3f}",
                f"{math.degrees(movement.yaw):.3f}",
                f"{math.degrees(movement.pitch):.3f}",
                f"{math.degrees(movement.roll):.3f}",
                f"{movement.error_x:.3f}",
                f"{movement.error_y:.3f}",
                f"{movement.error_z:.3f}",
                1 if movement.volatile else 0,
            ]
        )
    _write_csv(
        path,
        [
            "time", "entity_id", "entity", "is_camera",
            "x", "y", "z",
            "yaw_deg", "pitch_deg", "roll_deg",
            "error_x", "error_y", "error_z", "volatile",
        ],
        rows,
    )


def _write_turrets(battle: ReplayBattle, path: Path) -> None:
    rows = []
    for turret in battle.events.turret_yaws:
        rows.append(
            [
                f"{turret.time:.3f}",
                turret.entity,
                battle.name_of(turret.entity),
                turret.raw,
                f"{turret.yaw:.6f}",
                f"{math.degrees(turret.yaw):.3f}",
            ]
        )
    _write_csv(
        path,
        ["time", "entity_id", "entity", "raw", "yaw_rad", "yaw_deg"],
        rows,
    )


def _write_visibility(battle: ReplayBattle, path: Path) -> None:
    rows = []
    for visibility in battle.events.visibility:
        rows.append(
            [
                f"{visibility.time:.3f}",
                visibility.entity,
                battle.name_of(visibility.entity),
                1 if visibility.visible else 0,
            ]
        )
    _write_csv(
        path,
        ["time", "entity_id", "entity", "visible"],
        rows,
    )


def _write_players(battle: ReplayBattle, path: Path) -> None:
    rows = []
    for state in battle.vehicle_list():
        result = state.result
        rows.append(
            [
                state.entity_id,
                state.account_id or "",
                state.nickname,
                state.team or "",
                battle.team_label(state.team),
                state.tank_id or "",
                1 if state.account_id == battle.recorder_account else 0,
                state.initial_hp if state.initial_hp is not None else "",
                state.final_hp if state.final_hp is not None else "",
                1 if state.destroyed else 0,
                f"{state.death_time:.3f}" if state.death_time is not None else "",
                battle.name_of(state.killer) if state.killer else "",
                f"{state.first_seen:.3f}" if state.first_seen is not None else "",
                f"{state.last_seen:.3f}" if state.last_seen is not None else "",
                state.damage_dealt,
                state.damage_received,
                state.self_damage,
                state.kills,
                state.deaths,
                state.kills_confirmed,
                state.shots,
                state.hits,
                state.penetrations,
                state.hit_damage_potential,
                state.hit_damage_applied,
                f"{state.distance:.1f}",
                result.field(8) if result else "",
                result.damage_received if result else "",
                result.field(4) if result else "",
                result.field(5) if result else "",
                result.field(9) if result else "",
                result.field(10) if result else "",
                result.field(23) if result else "",
                result.field(2) if result else "",
            ]
        )
    _write_csv(
        path,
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
        rows,
    )


def _write_shots(battle: ReplayBattle, path: Path) -> None:
    rows = []
    for shot in battle.events.shots:
        rows.append(
            [
                f"{shot.time:.3f}",
                shot.shooter,
                battle.name_of(shot.shooter),
                shot.projectile,
                shot.flags,
                f"{shot.origin_x:.3f}",
                f"{shot.origin_y:.3f}",
                f"{shot.origin_z:.3f}",
                f"{shot.velocity_x:.3f}",
                f"{shot.velocity_y:.3f}",
                f"{shot.velocity_z:.3f}",
                f"{shot.gravity:.4f}",
                f"{shot.speed:.2f}",
                shot.tail.hex(),
                shot.packet_index,
            ]
        )
    _write_csv(
        path,
        [
            "time", "shooter_id", "shooter", "projectile_id", "flags",
            "origin_x", "origin_y", "origin_z",
            "velocity_x", "velocity_y", "velocity_z",
            "gravity", "speed", "tail_hex", "packet_index",
        ],
        rows,
    )


def _write_hits(battle: ReplayBattle, path: Path) -> None:
    rows = []
    for hit in battle.events.hits:
        rows.append(
            [
                f"{hit.time:.3f}",
                hit.shooter,
                battle.name_of(hit.shooter),
                hit.victim,
                battle.name_of(hit.victim),
                hit.potential_damage,
                1 if hit.applied else 0,
                hit.params.hex(),
                hit.extra.hex(),
                hit.packet_index,
            ]
        )
    _write_csv(
        path,
        [
            "time", "shooter_id", "shooter", "victim_id", "victim",
            "potential_damage", "applied", "params_hex", "extra_hex",
            "packet_index",
        ],
        rows,
    )


def _write_damage(battle: ReplayBattle, path: Path) -> None:
    rows = []
    for damage in battle.damage_events:
        hit = damage.hit
        rows.append(
            [
                f"{damage.time:.3f}",
                damage.attacker,
                battle.name_of(damage.attacker),
                damage.victim,
                battle.name_of(damage.victim),
                damage.damage,
                damage.hp_before,
                damage.hp_after,
                damage.kind,
                1 if damage.synthetic else 0,
                1 if damage.estimated else 0,
                damage.note,
                f"{hit.time:.3f}" if hit else "",
                hit.potential_damage if hit else "",
                hit.applied if hit else "",
                damage.packet_index,
            ]
        )
    _write_csv(
        path,
        [
            "time", "attacker_id", "attacker", "victim_id", "victim",
            "damage", "hp_before", "hp_after", "kind", "synthetic",
            "estimated", "note",
            "hit_time", "hit_potential_damage", "hit_applied", "packet_index",
        ],
        rows,
    )


def _write_kills(battle: ReplayBattle, path: Path) -> None:
    rows = []
    for kill in battle.events.kills:
        rows.append(
            [
                f"{kill.time:.3f}",
                kill.victim,
                battle.name_of(kill.victim),
                kill.killer or "",
                battle.name_of(kill.killer),
                kill.assistant or "",
                battle.name_of(kill.assistant),
                kill.packet_index,
            ]
        )
    _write_csv(
        path,
        [
            "time", "victim_id", "victim", "killer_id", "killer",
            "assistant_id", "assistant", "packet_index",
        ],
        rows,
    )


def _write_timeline(battle: ReplayBattle, path: Path) -> None:
    timeline: list[tuple[float, int, int, str, Any, Any, Any, str]] = []

    for shot in battle.events.shots:
        timeline.append(
            (
                shot.time,
                0,
                shot.packet_index,
                "shot",
                shot.shooter,
                None,
                f"flags={shot.flags}",
                f"projectile={shot.projectile}, speed={shot.speed:.1f}, "
                f"origin=({shot.origin_x:.1f},{shot.origin_y:.1f},{shot.origin_z:.1f})",
            )
        )
    for hit in battle.events.hits:
        timeline.append(
            (
                hit.time,
                1,
                hit.packet_index,
                "hit",
                hit.shooter,
                hit.victim,
                str(hit.potential_damage),
                f"applied={hit.applied}",
            )
        )
    for damage in battle.damage_events:
        timeline.append(
            (
                damage.time,
                2,
                damage.packet_index,
                "damage",
                damage.attacker,
                damage.victim,
                str(damage.damage),
                f"kind={damage.kind}, hp {damage.hp_before}->{damage.hp_after}"
                + (", estimated" if damage.estimated else ""),
            )
        )
    for kill in battle.events.kills:
        timeline.append(
            (
                kill.time,
                3,
                kill.packet_index,
                "kill",
                kill.killer,
                kill.victim,
                "",
                f"assistant={battle.name_of(kill.assistant)}"
                if kill.assistant
                else "",
            )
        )
    if battle.events.battle_end is not None:
        end = battle.events.battle_end
        timeline.append(
            (
                end.time,
                4,
                end.packet_index,
                "battle_end",
                None,
                None,
                str(end.winner),
                f"reason={end.reason} ({battle.finish_reason_name})",
            )
        )

    timeline.sort(key=lambda item: (item[0], item[1], item[2]))
    rows = []
    for time, _order, _packet, kind, actor, target, value, details in timeline:
        rows.append(
            [
                f"{time:.3f}",
                kind,
                actor if actor is not None else "",
                battle.name_of(actor),
                target if target is not None else "",
                battle.name_of(target),
                value,
                details,
            ]
        )
    _write_csv(
        path,
        [
            "time", "kind", "actor_id", "actor", "target_id", "target",
            "value", "details",
        ],
        rows,
    )


def _summary_markdown(battle: ReplayBattle) -> str:
    meta = battle.meta
    lines: list[str] = []
    lines.append(f"# Бой на карте {meta.get('mapName', '?')}")
    lines.append("")
    lines.append(f"- Файл: `{battle.path.name}`")
    lines.append(f"- Версия клиента: `{battle.header.client_version}`")
    lines.append(f"- ID арены: `{battle.arena_unique_id}`")
    if meta.get("battleStartTime"):
        try:
            started = datetime.fromtimestamp(
                int(meta["battleStartTime"]), tz=timezone.utc
            ).strftime("%Y-%m-%d %H:%M:%S UTC")
            lines.append(f"- Начало боя: {started}")
        except (TypeError, ValueError, OSError):
            pass
    lines.append(f"- Длительность: {battle.duration:.1f} c")
    lines.append(
        f"- Победитель: {_team_name(battle, battle.winner_team)}, "
        f"причина: {battle.finish_reason_name}"
    )
    recorder = None
    for state in battle.vehicles.values():
        if state.account_id == battle.recorder_account:
            recorder = state
            break
    if recorder:
        lines.append(
            f"- Запись: {recorder.nickname} "
            f"({_team_name(battle, recorder.team)}, танк {_tank_label(battle, recorder)})"
        )
    lines.append("")

    lines.append("## Игроки")
    lines.append("")
    lines.append(
        "| Команда | Игрок | Танк | Урон | Получено | Убийства | Смерти | "
        "Выстрелы | Попадания | Пробития | Дистанция, м |"
    )
    lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    ordered = sorted(
        battle.vehicle_list(),
        key=lambda state: (
            state.team or 0,
            -state.damage_dealt,
            state.nickname.lower(),
        ),
    )
    for state in ordered:
        lines.append(
            "| {team} | {name}{kind} | {tank} | {damage} | {received} | "
            "{kills} | {deaths} | {shots} | {hits} | {pens} | {distance} |".format(
                team=_md_escape(_team_name(battle, state.team)),
                name=_md_escape(state.nickname or f"#{state.entity_id}"),
                kind=" (вы)" if state.account_id == battle.recorder_account else "",
                tank=_md_escape(_tank_label(battle, state)),
                damage=_damage_display(state),
                received=_received_display(state),
                kills=state.kills,
                deaths=state.deaths,
                shots=state.shots,
                hits=state.hits,
                pens=state.penetrations,
                distance=f"{state.distance:.0f}",
            )
        )
    lines.append("")

    lines.append("## Уничтожения")
    lines.append("")
    if battle.events.kills:
        for kill in battle.events.kills:
            assistant = (
                f", помощь: {battle.name_of(kill.assistant)}"
                if kill.assistant
                else ""
            )
            lines.append(
                f"- {kill.time:8.3f} — **{battle.name_of(kill.killer)}** "
                f"уничтожил **{battle.name_of(kill.victim)}**{assistant}"
            )
    else:
        lines.append("- Килл-события не найдены")
    lines.append("")

    lines.append("## Сводка событий")
    lines.append("")
    lines.append(f"- Пакетов: {battle.packet_count}")
    lines.append(f"- Кадров движения: {len(battle.events.movements)}")
    lines.append(f"- Выстрелов: {len(battle.events.shots)}")
    lines.append(f"- Записей попаданий: {len(battle.events.hits)}")
    lines.append(f"- Событий урона: {len(battle.damage_events)}")
    lines.append(f"- Киллов: {len(battle.events.kills)}")
    if battle.events.score_ticks:
        last = battle.events.score_ticks[-1]
        lines.append(
            f"- Последний счёт: {last.points} у команды {last.team}"
        )
    lines.append("")

    validation = battle.validation
    lines.append("## Проверка по battle_results.dat")
    lines.append("")
    if not validation.get("results_available"):
        lines.append(
            "- `battle_results.dat` в архиве отсутствует, поэтому сверить "
            "урон и статистику не с чем."
        )
        lines.append(
            f"- Киллы по арена-событиям: {validation.get('kills')}"
        )
        lines.append(
            f"- Выстрелы: {validation.get('shots_replay')} "
            f"(пакетов: {validation.get('shot_packets')}, "
            f"дублей: {validation.get('duplicate_shots')})"
        )
        lines.append(
            f"- Попадания: {validation.get('hits_replay')}, "
            f"пробития: {validation.get('penetrations_replay')}"
        )
    else:
        lines.append(
            f"- Урон нанесён: реплей {validation.get('damage_dealt_replay')} / "
            f"результаты {validation.get('damage_dealt_results')} "
            f"({'совпадает' if validation.get('damage_dealt_match') else 'РАСХОЖДЕНИЕ'})"
        )
        lines.append(
            f"- Урон получен: реплей {validation.get('damage_received_replay')} / "
            f"результаты {validation.get('damage_received_results')} "
            f"({'совпадает' if validation.get('damage_received_match') else 'РАСХОЖДЕНИЕ'})"
        )
        if validation.get("self_damage_total"):
            lines.append(
                f"- Самоурон: {validation.get('self_damage_total')} "
                f"(входит в полученный, не входит в нанесённый)"
            )
        mismatches = validation.get("damage_attribution_mismatches") or []
        if mismatches:
            lines.append(
                "- Расхождения атрибуции урона по игрокам: "
                + ", ".join(mismatches)
            )
        reconciled = validation.get("reconciled_damage_events") or 0
        if reconciled:
            lines.append(
                f"- Слитых кадров HP, восстановленных по результатам: "
                f"{reconciled} (в damage.csv помечены estimated)"
            )
        lines.append(
            f"- Киллы: {validation.get('kills')} "
            f"(подтверждений: {validation.get('kills_confirmed')})"
        )
        lines.append(
            f"- Выстрелы: {validation.get('shots_replay')} "
            f"(пакетов: {validation.get('shot_packets')}, дублей: {validation.get('duplicate_shots')})"
        )
        lines.append(
            f"- Попадания: {validation.get('hits_replay')}, "
            f"пробития: {validation.get('penetrations_replay')}"
        )
    if validation.get("winner_match") is not None:
        lines.append(
            f"- Победитель в пакетах и результатах: "
            f"{'совпадает' if validation.get('winner_match') else 'РАСХОЖДЕНИЕ'}"
        )
    if battle.warnings:
        lines.append("")
        lines.append("Предупреждения:")
        for warning in battle.warnings:
            lines.append(f"- {warning}")
    lines.append("")
    return "\n".join(lines)


def export_battle(
    battle: ReplayBattle,
    out_dir: str | Path,
    *,
    movement: bool = True,
    turret: bool = False,
    visibility: bool = False,
) -> dict:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    data = battle_to_dict(battle)
    with (out_dir / "battle.json").open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)

    (out_dir / "summary.md").write_text(
        _summary_markdown(battle), encoding="utf-8"
    )

    _write_players(battle, out_dir / "players.csv")
    _write_shots(battle, out_dir / "shots.csv")
    _write_hits(battle, out_dir / "hits.csv")
    _write_damage(battle, out_dir / "damage.csv")
    _write_kills(battle, out_dir / "kills.csv")
    _write_timeline(battle, out_dir / "timeline.csv")
    if movement:
        _write_movement(battle, out_dir / "movement.csv")
    if turret:
        _write_turrets(battle, out_dir / "turret.csv")
    if visibility:
        _write_visibility(battle, out_dir / "visibility.csv")

    recorder = next(
        (
            state
            for state in battle.vehicles.values()
            if state.account_id == battle.recorder_account
        ),
        None,
    )
    return {
        "file": battle.path.name,
        "folder": str(out_dir),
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
        "results_available": battle.validation.get("results_available"),
        "damage_dealt": battle.validation.get("damage_dealt_replay"),
        "damage_dealt_results": (
            battle.validation.get("damage_dealt_results")
            if battle.validation.get("results_available")
            else None
        ),
        "damage_received": battle.validation.get("damage_received_replay"),
        "damage_received_results": (
            battle.validation.get("damage_received_results")
            if battle.validation.get("results_available")
            else None
        ),
        "self_damage": battle.validation.get("self_damage_total"),
        "reconciled_damage_events": battle.validation.get(
            "reconciled_damage_events", 0
        ),
        "damage_attribution_mismatches": battle.validation.get(
            "damage_attribution_mismatches", []
        ),
        "shots_results": sum(
            state.result_shots or 0 for state in battle.vehicles.values()
        ),
        "hits_results": sum(
            state.result_hits or 0 for state in battle.vehicles.values()
        ),
        "recorder": recorder.nickname if recorder else battle.meta.get("playerName", ""),
        "recorder_damage_dealt": recorder.damage_dealt if recorder else "",
        "recorder_damage_received": recorder.damage_received if recorder else "",
        "recorder_kills": recorder.kills if recorder else "",
    }


def write_combined(battles: list[ReplayBattle], out_root: str | Path) -> None:
    out_root = Path(out_root)
    out_root.mkdir(parents=True, exist_ok=True)

    battle_rows = []
    player_rows = []
    for battle in battles:
        recorder = next(
            (
                state
                for state in battle.vehicles.values()
                if state.account_id == battle.recorder_account
            ),
            None,
        )
        battle_rows.append(
            [
                battle.path.name,
                battle.arena_unique_id or "",
                battle.meta.get("mapName", ""),
                battle.header.client_version,
                f"{battle.duration:.1f}",
                battle.winner_team if battle.winner_team is not None else "",
                battle.team_label(battle.winner_team),
                battle.finish_reason_name,
                1 if battle.validation.get("results_available") else 0,
                len(battle.vehicles),
                len(battle.events.shots),
                len(battle.events.hits),
                len(battle.damage_events),
                len(battle.events.kills),
                battle.validation.get("damage_dealt_replay", ""),
                (
                    battle.validation.get("damage_dealt_results", "")
                    if battle.validation.get("results_available")
                    else ""
                ),
                battle.validation.get("damage_received_replay", ""),
                (
                    battle.validation.get("damage_received_results", "")
                    if battle.validation.get("results_available")
                    else ""
                ),
                battle.validation.get("self_damage_total", ""),
                battle.validation.get("reconciled_damage_events", 0),
                recorder.nickname if recorder else "",
                recorder.damage_dealt if recorder else "",
                recorder.damage_received if recorder else "",
                recorder.kills if recorder else "",
            ]
        )
        for state in battle.vehicle_list():
            result = state.result
            player_rows.append(
                [
                    battle.path.name,
                    battle.arena_unique_id or "",
                    battle.meta.get("mapName", ""),
                    state.entity_id,
                    state.account_id or "",
                    state.nickname,
                    state.team if state.team is not None else "",
                    battle.team_label(state.team),
                    state.tank_id or "",
                    1 if state.account_id == battle.recorder_account else 0,
                    state.damage_dealt,
                    state.damage_received,
                    state.self_damage,
                    state.kills,
                    state.deaths,
                    state.shots,
                    state.hits,
                    state.penetrations,
                    f"{state.distance:.1f}",
                    result.field(8) if result else "",
                    result.damage_received if result else "",
                    result.field(4) if result else "",
                    result.field(5) if result else "",
                    result.field(9) if result else "",
                    result.field(10) if result else "",
                    result.field(23) if result else "",
                    result.field(2) if result else "",
                ]
            )

    _write_csv(
        out_root / "all_battles.csv",
        [
            "file", "arena_id", "map", "version", "duration_s",
            "winner_team", "winner", "finish_reason",
            "results_available",
            "players", "shots", "hits", "damage_events", "kills",
            "damage_dealt_replay", "damage_dealt_results",
            "damage_received_replay", "damage_received_results",
            "self_damage", "reconciled_damage_events",
            "recorder", "recorder_damage_dealt", "recorder_damage_received",
            "recorder_kills",
        ],
        battle_rows,
    )
    _write_csv(
        out_root / "all_players.csv",
        [
            "file", "arena_id", "map", "entity_id", "account_id", "nickname",
            "team", "team_label", "tank_id", "is_recorder",
            "damage_dealt", "damage_received", "self_damage", "kills", "deaths",
            "shots", "hits", "penetrations", "distance_m",
            "br_damage_dealt", "br_damage_received", "br_shots", "br_hits",
            "br_spotting_assist", "br_tracking_assist", "br_xp", "br_credits",
        ],
        player_rows,
    )
