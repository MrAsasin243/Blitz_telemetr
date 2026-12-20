"""Periodic state snapshots.

Snapshots answer "what did the collector know at this instant" and preserve
unknowns as unknown. Event data is not repeated here; snapshots are sampled
state for changing fields.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .capabilities import UNAVAILABLE_FIELDS
from .models import BattleSession, Phase
from .util import iso_utc, utc_now


def _field(value: Any, provenance: str, **extra: Any) -> dict[str, Any]:
    payload = {"value": value, "provenance": provenance}
    payload.update(extra)
    return payload


def build_battle_snapshot(
    session: BattleSession,
    *,
    monitor: dict[str, Any],
    counts: dict[str, int],
    latency: dict[str, Any] | None,
    delivery: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    taken = now or utc_now()
    fields: dict[str, Any] = {
        "mode": _field(session.mode, "observed" if session.mode else "unknown"),
        "map": _field(session.map, "observed" if session.map else "unknown"),
        "self_vehicle_id": _field(
            session.self_vehicle_id, "observed" if session.self_vehicle_id is not None else "unknown"
        ),
        "team_id": _field(
            session.team_id, "observed" if session.team_id is not None else "unknown"
        ),
        "observer_mode": _field(
            session.observer_mode,
            "observed" if session.observer_mode is not None else "unknown",
        ),
        "phase": _field(session.phase.value, "derived"),
        "self_left_world": _field(
            True if session.self_left_world else None,
            "observed" if session.self_left_world else "unknown",
            note="absence means no leave event has been observed yet",
        ),
        "modules": _field(dict(session.modules), "observed"),
        "recording_active": _field(
            True
            if session.replay_started_at and not session.replay_stopped_at
            else False
            if session.replay_stopped_at
            else None,
            "derived",
            note="derived from ReplayRecorder start/stop markers only",
        ),
        "elapsed_seconds": _field(
            round((taken - session.started_at).total_seconds(), 1)
            if session.started_at
            else None,
            "derived" if session.started_at else "unknown",
        ),
        "seconds_since_last_log_line": _field(
            round((taken - session.last_source_time).total_seconds(), 1)
            if session.last_source_time
            else None,
            "derived" if session.last_source_time else "unknown",
        ),
    }
    return {
        "schema_version": 1,
        "snapshot_type": "battle",
        "battle_id": session.battle_id,
        "taken_at": iso_utc(taken),
        "source_time": iso_utc(session.last_source_time) if session.last_source_time else None,
        "delivery": delivery,
        "phase": session.phase.value,
        "monitor": monitor,
        "fields": fields,
        "counts": counts,
        "latency": latency or {},
        "unavailable_live": UNAVAILABLE_FIELDS,
        "note": "snapshot fields are sampled; null with provenance unknown means not observed",
    }


def build_idle_snapshot(
    *,
    monitor: dict[str, Any],
    log_state: dict[str, Any],
    active_battle: BattleSession | None,
    stats: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    taken = now or utc_now()
    return {
        "schema_version": 1,
        "snapshot_type": "idle",
        "taken_at": iso_utc(taken),
        "monitor": monitor,
        "log": log_state,
        "active_battle": {
            "battle_id": active_battle.battle_id,
            "phase": active_battle.phase.value,
            "mode": active_battle.mode,
            "map": active_battle.map,
            "self_vehicle_id": active_battle.self_vehicle_id,
        }
        if active_battle
        else None,
        "stats": stats or {},
        "note": "idle heartbeat; no battle was open at this instant",
    }


def empty_counts() -> dict[str, int]:
    return {}


def phase_name(value: Phase) -> str:
    return value.value
