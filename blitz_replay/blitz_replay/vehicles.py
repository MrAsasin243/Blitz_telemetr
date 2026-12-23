"""Состояние танка за бой и подсчёт его статистики."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .arena import RosterEntry
from .models import ParsedEvents
from .protocol import GAME_ENTITY, UNKNOWN_ENTITY
from .results import BattleResults, ResultField, VehicleResult

if TYPE_CHECKING:
    from .damage import DamageEvent

MAX_SEGMENT_SPEED = 60.0  # м/с; всё быстрее считаем скачком видимости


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
        return self.result.field(ResultField.DAMAGE_DEALT) if self.result else None

    @property
    def result_damage_received(self) -> int | None:
        return self.result.damage_received if self.result else None

    @property
    def result_shots(self) -> int | None:
        return self.result.field(ResultField.SHOTS) if self.result else None

    @property
    def result_hits(self) -> int | None:
        return self.result.field(ResultField.DIRECT_HITS) if self.result else None

    @property
    def result_spotting_assist(self) -> int | None:
        return self.result.field(ResultField.DAMAGE_ASSISTED_RADIO) if self.result else None

    @property
    def result_tracking_assist(self) -> int | None:
        return self.result.field(ResultField.DAMAGE_ASSISTED_TRACK) if self.result else None

    @property
    def result_xp(self) -> int | None:
        return self.result.field(ResultField.XP) if self.result else None

    @property
    def result_mileage(self) -> int | None:
        return self.result.field(ResultField.MILEAGE) if self.result else None

    @property
    def result_credits(self) -> int | None:
        return self.result.field(ResultField.CREDITS) if self.result else None


def merge_vehicles(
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


def first_last_seen(events: ParsedEvents, vehicles: dict[int, VehicleState]) -> None:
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


def fill_missing_hp(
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


def apply_kills(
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
                from .damage import DamageEvent  # разрыв цикла импортов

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


def compute_stats(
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


def compute_distance(events: ParsedEvents, vehicles: dict[int, VehicleState]) -> None:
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
