"""Урон по кадрам HP, привязка попаданий и разбор слитых кадров."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from .models import Hit, ParsedEvents
from .results import ResultField
from .vehicles import VehicleState

DAMAGE_FLAG_NAMES = {0: "shot", 1: "fire", 2: "ram", 3: "self"}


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


def derive_damage(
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


def attach_hits(damage_events: list[DamageEvent], hits: list[Hit]) -> None:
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


def reconcile_merged_damage(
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
        delta[entity] = (state.result.field(ResultField.DAMAGE_DEALT) or 0) - replay_dealt.get(entity, 0)
        missing_hits[entity] = (state.result.field(ResultField.DIRECT_HITS) or 0) - state.hits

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
