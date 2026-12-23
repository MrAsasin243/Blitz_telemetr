"""Сверка данных реплея с battle_results.dat."""

from __future__ import annotations

from .results import ResultField


def build_validation(battle) -> dict:
    per_vehicle: list[dict] = []
    for state in battle.vehicle_list():
        result = state.result
        if result is None:
            continue
        damage_dealt_result = result.field(ResultField.DAMAGE_DEALT)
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
                "shots_results": result.field(ResultField.SHOTS),
                "hits_replay": state.hits,
                "hits_results": result.field(ResultField.DIRECT_HITS),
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
