"""Сборка боя: ростер, события, урон, статистика и проверки."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .archive import ReplayArchive, open_archive
from .arena import RosterEntry, roster_from_events
from .events import (
    GAME_ENTITY,
    UNKNOWN_ENTITY,
    BattleEnd,
    Hit,
    ParsedEvents,
    parse_events,
)
from .results import BattleResults, VehicleResult, parse_battle_results
from .stream import ReplayHeader, iter_packets, parse_header

DAMAGE_FLAG_NAMES = {
    0: "shot",
    1: "fire",
    2: "ram",
    3: "self",
}

FINISH_REASON_NAMES = {
    1: "уничтожение команды",
    6: "очки превосходства",
}

MAX_SEGMENT_SPEED = 60.0  # м/с; всё быстрее считаем телепортом/скачком видимости


@dataclass
class DamageEvent:
    time: float
    packet_index: int
    victim: int
    attacker: int
    damage: int
    hp_before: int
    hp_after: int
    flags: int
    hit: Hit | None = None
    synthetic: bool = False
    estimated: bool = False
    note: str = ""

    @property
    def kind(self) -> str:
        if self.synthetic:
            return "destroy"
        return DAMAGE_FLAG_NAMES.get(self.flags, f"flag_{self.flags}")


@dataclass
class VehicleState:
    entity_id: int
    account_id: int | None = None
    nickname: str = ""
    team: int | None = None
    tank_id: int | None = None
    result: VehicleResult | None = None

    initial_hp: int | None = None
    final_hp: int | None = None
    destroyed: bool = False
    death_time: float | None = None
    killer: int | None = None

    damage_dealt: int = 0
    damage_received: int = 0
    self_damage: int = 0
    kills: int = 0
    deaths: int = 0
    kills_confirmed: int = 0
    shots: int = 0
    hits: int = 0
    penetrations: int = 0
    hit_damage_potential: int = 0
    hit_damage_applied: int = 0
    distance: float = 0.0
    first_seen: float | None = None
    last_seen: float | None = None
    health_frames: int = 0

    @property
    def result_damage_dealt(self) -> int | None:
        return self.result.field(8) if self.result else None

    @property
    def result_damage_received(self) -> int | None:
        return self.result.damage_received if self.result else None

    @property
    def result_shots(self) -> int | None:
        return self.result.field(4) if self.result else None

    @property
    def result_hits(self) -> int | None:
        return self.result.field(5) if self.result else None

    @property
    def result_spotting_assist(self) -> int | None:
        return self.result.field(9) if self.result else None

    @property
    def result_tracking_assist(self) -> int | None:
        return self.result.field(10) if self.result else None

    @property
    def result_xp(self) -> int | None:
        return self.result.field(23) if self.result else None

    @property
    def result_credits(self) -> int | None:
        return self.result.field(2) if self.result else None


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

    def vehicle_list(self) -> list[VehicleState]:
        return sorted(
            self.vehicles.values(),
            key=lambda state: (state.team or 0, state.nickname.lower(), state.entity_id),
        )


def _merge_vehicles(
    results: BattleResults | None, roster: dict[int, RosterEntry]
) -> dict[int, VehicleState]:
    vehicles: dict[int, VehicleState] = {}

    if results:
        for result in results.vehicles:
            vehicles[result.entity_id] = VehicleState(
                entity_id=result.entity_id,
                account_id=result.account_id,
                nickname=result.nickname,
                team=result.team,
                tank_id=result.tank_id,
                result=result,
                initial_hp=result.initial_hp,
                final_hp=result.current_hp,
                destroyed=result.destroyed,
            )

    for entity, entry in roster.items():
        state = vehicles.get(entity)
        if state is None:
            state = VehicleState(entity_id=entity)
            vehicles[entity] = state
        if not state.nickname:
            state.nickname = entry.nickname
        if state.account_id is None:
            state.account_id = entry.account_id
        if state.team is None:
            state.team = entry.team

    if results:
        by_account = {player.account_id: player for player in results.players}
        for state in vehicles.values():
            if not state.nickname and state.account_id in by_account:
                state.nickname = by_account[state.account_id].nickname
            if state.team is None and state.account_id in by_account:
                state.team = by_account[state.account_id].team

    return vehicles


def _first_last_seen(events: ParsedEvents, vehicles: dict[int, VehicleState]) -> None:
    for movement in events.movements:
        state = vehicles.get(movement.entity)
        if state is None:
            continue
        if state.first_seen is None or movement.time < state.first_seen:
            state.first_seen = movement.time
        if state.last_seen is None or movement.time > state.last_seen:
            state.last_seen = movement.time

    for update in events.health:
        state = vehicles.get(update.entity)
        if state is None:
            continue
        if state.first_seen is None or update.time < state.first_seen:
            state.first_seen = update.time
        if state.last_seen is None or update.time > state.last_seen:
            state.last_seen = update.time


def _fill_missing_hp(
    events: ParsedEvents, vehicles: dict[int, VehicleState], warnings: list[str]
) -> None:
    """Если battle_results нет, оценивает HP по снимкам свойства 3."""
    snapshots: dict[int, list[int]] = defaultdict(list)
    for snapshot in events.health_snapshots:
        snapshots[snapshot.entity].append(snapshot.hp)
    for update in events.health:
        snapshots[update.entity].append(update.hp)

    estimated: list[str] = []
    for entity, state in vehicles.items():
        values = [value for value in snapshots.get(entity, []) if 0 < value < 1_000_000]
        if state.initial_hp is None and values:
            state.initial_hp = max(values)
            estimated.append(state.nickname or str(entity))
        if state.final_hp is None and values:
            state.final_hp = values[-1]
    if estimated:
        warnings.append(
            f"battle_results.dat отсутствует: начальное HP оценено по снимкам "
            f"для {len(estimated)} танков ({', '.join(estimated)})"
        )


def _derive_damage(
    events: ParsedEvents,
    vehicles: dict[int, VehicleState],
    warnings: list[str],
) -> list[DamageEvent]:
    frames_by_entity: dict[int, list] = defaultdict(list)
    for update in events.health:
        frames_by_entity[update.entity].append(update)

    damage_events: list[DamageEvent] = []
    for entity, frames in frames_by_entity.items():
        state = vehicles.get(entity)
        if state is None:
            state = VehicleState(entity_id=entity)
            vehicles[entity] = state
        state.health_frames = len(frames)

        previous = state.initial_hp
        if previous is None:
            previous = frames[0].hp
            state.initial_hp = previous
            warnings.append(
                f"{state.nickname or entity}: стартовое HP неизвестно, "
                f"первый кадр HP={previous}"
            )

        for update in frames:
            if update.hp < previous:
                damage_events.append(
                    DamageEvent(
                        time=update.time,
                        packet_index=update.packet_index,
                        victim=entity,
                        attacker=update.attacker,
                        damage=previous - update.hp,
                        hp_before=previous,
                        hp_after=update.hp,
                        flags=update.flags,
                    )
                )
            elif update.hp > previous:
                warnings.append(
                    f"{state.nickname or entity}: HP выросло "
                    f"{previous} -> {update.hp} в t={update.time:.3f}"
                )
            previous = update.hp
        state.final_hp = previous

    return damage_events


def _attach_hits(damage_events: list[DamageEvent], hits: list[Hit]) -> None:
    """Сопоставляет падение HP с ближайшей записью попадания."""
    by_pair: dict[tuple[int, int], list[Hit]] = defaultdict(list)
    for hit in hits:
        if hit.applied:
            by_pair[(hit.shooter, hit.victim)].append(hit)

    used: set[int] = set()
    for damage in damage_events:
        if damage.synthetic or damage.flags != 0:
            continue
        candidates = by_pair.get((damage.attacker, damage.victim), [])
        best: Hit | None = None
        best_key: tuple[int, float] | None = None
        for hit in candidates:
            if id(hit) in used:
                continue
            delta_time = abs(hit.time - damage.time)
            if delta_time > 0.8:
                continue
            key = (0 if hit.potential_damage == damage.damage else 1, delta_time)
            if best_key is None or key < best_key:
                best = hit
                best_key = key
        if best is not None:
            damage.hit = best
            used.add(id(best))


def _apply_kills(
    events: ParsedEvents,
    vehicles: dict[int, VehicleState],
    damage_events: list[DamageEvent],
    warnings: list[str],
) -> None:
    for kill in events.kills:
        victim = vehicles.get(kill.victim)
        killer = vehicles.get(kill.killer) if kill.killer is not None else None
        if victim is not None:
            victim.destroyed = True
            victim.deaths = 1
            victim.death_time = kill.time
            victim.killer = kill.killer
            if victim.final_hp is None:
                victim.final_hp = 0
            elif victim.final_hp > 0 and victim.health_frames:
                # Килл-событие есть, а кадр HP=0 не дошёл.
                synthetic_damage = victim.final_hp
                damage_events.append(
                    DamageEvent(
                        time=kill.time,
                        packet_index=kill.packet_index,
                        victim=victim.entity_id,
                        attacker=kill.killer or UNKNOWN_ENTITY,
                        damage=synthetic_damage,
                        hp_before=synthetic_damage,
                        hp_after=0,
                        flags=255,
                        synthetic=True,
                    )
                )
                victim.final_hp = 0
            elif victim.final_hp > 0:
                victim.final_hp = 0
        if killer is not None:
            killer.kills += 1

    for confirmation in events.kill_confirmations:
        state = vehicles.get(confirmation.player)
        if state is not None:
            state.kills_confirmed = max(state.kills_confirmed, confirmation.count)

    # Если арена-события киллов отсутствуют, восстанавливаем смерти по HP=0.
    if not events.kills:
        last_damage: dict[int, DamageEvent] = {}
        for damage in damage_events:
            last_damage[damage.victim] = damage
        for entity, state in vehicles.items():
            if state.final_hp == 0 and not state.destroyed:
                state.destroyed = True
                state.deaths = 1
                hit = last_damage.get(entity)
                if hit is not None:
                    state.death_time = hit.time
                    state.killer = hit.attacker
                    killer = vehicles.get(hit.attacker)
                    if killer is not None:
                        killer.kills += 1
                warnings.append(
                    f"{state.nickname or entity}: смерть восстановлена по HP=0"
                )


def _reconcile_merged_damage(
    events: ParsedEvents,
    vehicles: dict[int, VehicleState],
    damage_events: list[DamageEvent],
    warnings: list[str],
) -> int:
    """Восстанавливает атрибуцию «слитых» кадров HP по battle_results.

    Иногда сервер объединяет два попадания в одном обновлении HP и указывает
    только одного атакующего. Если в результатах боя у второго игрока ровно
    на остаток больше урона, а у указанного — ровно на столько же меньше,
    остаток приписывается второму игроку с пометкой estimated.

    Применяется только при однозначном совпадении, иначе данные не трогаем.
    """
    if not any(state.result is not None for state in vehicles.values()):
        return 0

    replay_dealt: dict[int, int] = defaultdict(int)
    for damage in damage_events:
        if damage.synthetic or damage.attacker == damage.victim:
            continue
        replay_dealt[damage.attacker] += damage.damage

    delta: dict[int, int] = {}
    missing_hits: dict[int, int] = {}
    for entity, state in vehicles.items():
        if state.result is None:
            continue
        delta[entity] = (state.result.field(8) or 0) - replay_dealt.get(entity, 0)
        missing_hits[entity] = (state.result.field(5) or 0) - state.hits

    applied_hits: dict[int, list[Hit]] = defaultdict(list)
    for hit in events.hits:
        if hit.applied:
            applied_hits[hit.victim].append(hit)

    reconciled = 0
    for damage in list(damage_events):
        if damage.synthetic or damage.kind != "shot" or damage.flags != 0:
            continue
        matched = [
            hit
            for hit in applied_hits.get(damage.victim, [])
            if abs(hit.time - damage.time) < 0.02
        ]
        if len(matched) != 1:
            continue
        hit = matched[0]
        if damage.damage <= hit.potential_damage:
            continue
        residual = damage.damage - hit.potential_damage
        if delta.get(damage.attacker) != -residual:
            continue
        candidates = [
            entity
            for entity, value in delta.items()
            if entity != damage.attacker
            and value == residual
            and missing_hits.get(entity, 0) > 0
        ]
        if len(candidates) != 1:
            continue

        other = candidates[0]
        old_damage = damage.damage
        old_hp_after = damage.hp_after
        damage.damage = hit.potential_damage
        damage.hp_after = damage.hp_before - damage.damage
        damage.estimated = True
        damage.note = (
            "слитый кадр HP: разделён по battle_results, "
            "порядок попаданий неизвестен"
        )
        residual_event = DamageEvent(
            time=damage.time,
            packet_index=damage.packet_index,
            victim=damage.victim,
            attacker=other,
            damage=residual,
            hp_before=damage.hp_after,
            hp_after=old_hp_after,
            flags=damage.flags,
            hit=None,
            synthetic=False,
            estimated=True,
            note=(
                "остаток слитого кадра HP; атрибуция восстановлена "
                "по battle_results.dat"
            ),
        )
        damage_events.append(residual_event)
        delta[damage.attacker] += residual
        delta[other] -= residual
        reconciled += 1
        warnings.append(
            f"t={damage.time:.3f}: кадр HP {old_damage} объединён; "
            f"{vehicles[damage.attacker].nickname or damage.attacker} — "
            f"{hit.potential_damage}, "
            f"{vehicles[other].nickname or other} — {residual} "
            f"(атрибуция по battle_results.dat, estimated)"
        )
    return reconciled


def _compute_stats(
    events: ParsedEvents,
    vehicles: dict[int, VehicleState],
    damage_events: list[DamageEvent],
) -> None:
    for state in vehicles.values():
        state.damage_dealt = 0
        state.damage_received = 0
        state.self_damage = 0

    for damage in damage_events:
        victim = vehicles.get(damage.victim)
        if victim is not None:
            victim.damage_received += damage.damage
        if damage.attacker == damage.victim:
            # Самоурон учитывается в полученном, но не в нанесённом:
            # battle_results.dat (поле 8) его не засчитывает.
            if victim is not None:
                victim.self_damage += damage.damage
            continue
        attacker = vehicles.get(damage.attacker)
        if attacker is not None:
            attacker.damage_dealt += damage.damage

    for shot in events.shots:
        state = vehicles.get(shot.shooter)
        if state is not None:
            state.shots += 1

    for hit in events.hits:
        state = vehicles.get(hit.shooter)
        if state is None:
            continue
        state.hits += 1
        state.hit_damage_potential += hit.potential_damage
        if hit.applied:
            state.penetrations += 1
            state.hit_damage_applied += hit.potential_damage


def _compute_distance(events: ParsedEvents, vehicles: dict[int, VehicleState]) -> None:
    tracks: dict[int, list] = defaultdict(list)
    for movement in events.movements:
        if movement.entity == GAME_ENTITY:
            continue
        tracks[movement.entity].append(movement)

    for entity, frames in tracks.items():
        state = vehicles.get(entity)
        if state is None:
            continue
        frames.sort(key=lambda frame: (frame.time, frame.packet_index))
        total = 0.0
        previous = None
        for frame in frames:
            if previous is not None:
                dt = frame.time - previous.time
                if dt > 0:
                    distance = math.dist(
                        (frame.x, frame.y, frame.z),
                        (previous.x, previous.y, previous.z),
                    )
                    if distance <= dt * MAX_SEGMENT_SPEED + 5.0:
                        total += distance
            previous = frame
        state.distance = round(total, 1)


def _build_validation(battle: ReplayBattle) -> dict:
    per_vehicle: list[dict] = []
    for state in battle.vehicle_list():
        result = state.result
        if result is None:
            continue
        damage_dealt_result = result.field(8)
        # Отсутствующее поле означает 0 (например, игрок ни разу не попал).
        damage_dealt_expected = damage_dealt_result or 0
        damage_received_expected = result.damage_received or 0
        per_vehicle.append(
            {
                "entity_id": state.entity_id,
                "nickname": state.nickname,
                "team": state.team,
                "damage_dealt_replay": state.damage_dealt,
                "damage_dealt_results": damage_dealt_result,
                "damage_received_replay": state.damage_received,
                "damage_received_results": result.damage_received,
                "self_damage_replay": state.self_damage,
                "shots_replay": state.shots,
                "shots_results": result.field(4),
                "hits_replay": state.hits,
                "hits_results": result.field(5),
                "match_damage_dealt": damage_dealt_expected == state.damage_dealt,
                "match_damage_received": (
                    damage_received_expected == state.damage_received
                ),
            }
        )

    damage_dealt_replay = sum(item["damage_dealt_replay"] for item in per_vehicle)
    damage_received_replay = sum(item["damage_received_replay"] for item in per_vehicle)
    damage_dealt_results = sum(
        (item["damage_dealt_results"] or 0) for item in per_vehicle
    )
    damage_received_results = sum(
        (item["damage_received_results"] or 0) for item in per_vehicle
    )
    results_available = battle.results is not None

    winner_match = None
    if battle.results is not None and battle.events.battle_end is not None:
        winner_match = (
            battle.results.winner_team == battle.events.battle_end.winner
        )

    mismatched_attribution = [
        item["nickname"]
        for item in per_vehicle
        if not item["match_damage_dealt"]
    ]

    return {
        "results_available": results_available,
        "vehicles": len(battle.vehicles),
        "vehicles_with_results": len(per_vehicle),
        "damage_dealt_replay": damage_dealt_replay,
        "damage_dealt_results": damage_dealt_results,
        "damage_dealt_match": (
            damage_dealt_replay == damage_dealt_results
            if results_available
            else None
        ),
        "damage_received_replay": damage_received_replay,
        "damage_received_results": damage_received_results,
        "damage_received_match": (
            damage_received_replay == damage_received_results
            if results_available
            else None
        ),
        "damage_attribution_mismatches": mismatched_attribution,
        "self_damage_total": sum(
            state.self_damage for state in battle.vehicles.values()
        ),
        "winner_match": winner_match,
        "kills": len(battle.events.kills),
        "kills_confirmed": sum(
            state.kills_confirmed for state in battle.vehicles.values()
        ),
        "shots_replay": len(battle.events.shots),
        "shot_packets": battle.events.shot_packets,
        "duplicate_shots": battle.events.duplicate_shots,
        "hits_replay": len(battle.events.hits),
        "penetrations_replay": sum(
            state.penetrations for state in battle.vehicles.values()
        ),
        "movement_frames": len(battle.events.movements),
        "health_frames": len(battle.events.health),
        "per_vehicle": per_vehicle,
    }


def parse_replay(path: str | Path) -> ReplayBattle:
    path = Path(path)
    archive: ReplayArchive = open_archive(path)
    header = parse_header(archive.data_replay)
    packets = list(iter_packets(archive.data_replay, header.packet_start))
    events = parse_events(packets)

    warnings: list[str] = list(events.parse_errors)
    try:
        results = parse_battle_results(archive.battle_results_dat)
    except ValueError as exc:
        results = None
        warnings.append(f"battle_results.dat не разобран: {exc}")
    if results is None:
        warnings.append("battle_results.dat отсутствует или пуст")

    roster = roster_from_events(events.arena_events)
    vehicles = _merge_vehicles(results, roster)
    _first_last_seen(events, vehicles)
    _fill_missing_hp(events, vehicles, warnings)
    damage_events = _derive_damage(events, vehicles, warnings)
    _attach_hits(damage_events, events.hits)
    _apply_kills(events, vehicles, damage_events, warnings)
    reconciled = _reconcile_merged_damage(
        events, vehicles, damage_events, warnings
    )
    _compute_stats(events, vehicles, damage_events)
    _compute_distance(events, vehicles)

    recorder_account: int | None = None
    raw_dbid = archive.meta.get("dbid")
    if raw_dbid is not None:
        try:
            recorder_account = int(raw_dbid)
        except (TypeError, ValueError):
            recorder_account = None
    recorder_team: int | None = None
    for state in vehicles.values():
        if recorder_account is not None and state.account_id == recorder_account:
            recorder_team = state.team
            break

    battle = ReplayBattle(
        path=path,
        meta=archive.meta,
        header=header,
        results=results,
        roster=roster,
        vehicles=vehicles,
        events=events,
        damage_events=sorted(
            damage_events, key=lambda event: (event.time, event.packet_index)
        ),
        packet_count=len(packets),
        recorder_account=recorder_account,
        recorder_team=recorder_team,
        warnings=warnings,
    )
    battle.validation = _build_validation(battle)  # type: ignore[attr-defined]
    battle.validation["reconciled_damage_events"] = reconciled
    return battle
