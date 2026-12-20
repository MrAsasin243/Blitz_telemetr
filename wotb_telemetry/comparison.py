"""Post-battle comparison between a closed live capture and decoded replay JSON.

The comparator never opens a ``.tbreplay`` archive or a results binary. It only
consumes the live battle's ``summary.json`` and a ``battle.json`` produced by
the separate post-battle replay decoder. Replay-only facts are listed for
control but are never promoted to live telemetry.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import SCHEMA_VERSION
from .util import atomic_write_json, iso_utc, parse_iso, utc_now

UTC = timezone.utc


def _get(obj: Any, *keys: str, default: Any = None) -> Any:
    current = obj
    for key in keys:
        if not isinstance(current, dict) or key not in current:
            return default
        current = current[key]
    return current


def _live_value(summary: dict[str, Any], field: str) -> Any:
    return _get(summary, "session", field, "value")


def _live_time(summary: dict[str, Any], key: str) -> datetime | None:
    value = _get(summary, "timeline", key, "value")
    if isinstance(value, str):
        try:
            return parse_iso(value)
        except ValueError:
            return None
    return None


def _epoch_to_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(float(value), tz=UTC)
    except (TypeError, ValueError, OSError):
        return None


def _delta_seconds(later: datetime | None, earlier: datetime | None) -> float | None:
    if later is None or earlier is None:
        return None
    return round((later - earlier).total_seconds(), 3)


def _iso(value: datetime | None) -> str | None:
    return iso_utc(value) if value is not None else None


def _recorder_player(replay: dict[str, Any]) -> dict[str, Any]:
    players = replay.get("players") or []
    for player in players:
        if isinstance(player, dict) and player.get("is_recorder"):
            return player
    if len(players) == 1 and isinstance(players[0], dict):
        return players[0]
    return {}


def _replay_mode(replay: dict[str, Any]) -> str | None:
    for event in replay.get("arena_events") or []:
        if not isinstance(event, dict) or event.get("kind") != "mode_config":
            continue
        data = event.get("data") or {}
        config = data.get("17") if isinstance(data, dict) else None
        if isinstance(config, dict):
            for key in ("5", "mode", "name"):
                if key in config:
                    return str(config[key])
    return None


def _match_entry(
    field: str,
    live_value: Any,
    replay_value: Any,
    *,
    live_provenance: str,
    post_provenance: str,
    note: str,
) -> dict[str, Any]:
    if live_value is None and replay_value is None:
        status = "unverified"
    elif live_value is None:
        status = "live_unavailable"
    elif replay_value is None:
        status = "post_battle_unavailable"
    elif live_value == replay_value:
        status = "match"
    else:
        status = "mismatch"
    return {
        "field": field,
        "status": status,
        "live": {"value": live_value, "provenance": live_provenance},
        "post_battle": {"value": replay_value, "provenance": post_provenance},
        "note": note,
    }


def compare_battle(
    live_summary: dict[str, Any],
    replay_battle: dict[str, Any],
    *,
    live_summary_path: str | Path | None = None,
    replay_json_path: str | Path | None = None,
    tolerance_seconds: float = 1.0,
) -> dict[str, Any]:
    """Compare confirmed live fields with post-battle decoded replay facts."""
    meta = replay_battle.get("meta") or {}
    recorder = _recorder_player(replay_battle)
    stats = recorder.get("stats") or {}
    teams = replay_battle.get("teams") or {}
    replay_arena_raw = replay_battle.get("arena_unique_id", meta.get("arenaUniqueId"))
    try:
        replay_arena = int(replay_arena_raw) if replay_arena_raw is not None else None
    except (TypeError, ValueError):
        replay_arena = None
    live_arena = _get(live_summary, "arena", "arena_unique_id")
    if live_arena is not None:
        try:
            live_arena = int(live_arena)
        except (TypeError, ValueError):
            pass

    comparisons: list[dict[str, Any]] = [
        _match_entry(
            "arena_unique_id",
            live_arena,
            replay_arena,
            live_provenance="post_battle_artifact_metadata",
            post_provenance="replay_decoded",
            note="live arena id is taken from post-battle artifact metadata, not the log",
        ),
        _match_entry(
            "map",
            _live_value(live_summary, "map"),
            meta.get("mapName"),
            live_provenance="observed_live",
            post_provenance="replay_decoded",
            note="internal map id",
        ),
        _match_entry(
            "mode",
            _live_value(live_summary, "mode"),
            _replay_mode(replay_battle),
            live_provenance="observed_live",
            post_provenance="replay_decoded",
            note="replay mode comes from the arena mode_config event",
        ),
        _match_entry(
            "self_vehicle_entity_id",
            _live_value(live_summary, "self_vehicle_id"),
            recorder.get("entity_id"),
            live_provenance="observed_live",
            post_provenance="replay_decoded",
            note="battle-local entity id of the recording player",
        ),
        _match_entry(
            "team_id",
            _live_value(live_summary, "team_id"),
            recorder.get("team"),
            live_provenance="observed_live",
            post_provenance="replay_decoded",
            note="team slot of the recording player",
        ),
    ]

    replay_start = _epoch_to_dt(meta.get("battleStartTime"))
    live_loaded = _live_time(live_summary, "loaded_at")
    live_created = _live_time(live_summary, "created_at")
    live_record_start = _live_time(live_summary, "replay_record_started_at")
    start_deltas = {
        "replay_start_minus_loaded_seconds": _delta_seconds(replay_start, live_loaded),
        "replay_start_minus_created_seconds": _delta_seconds(replay_start, live_created),
        "replay_start_minus_recording_start_seconds": _delta_seconds(
            replay_start, live_record_start
        ),
    }
    deltas = [value for key, value in start_deltas.items() if key.endswith("loaded_seconds") and value is not None]
    if replay_start is None:
        start_status = "post_battle_unavailable"
    elif deltas and abs(deltas[0]) <= tolerance_seconds:
        start_status = "consistent"
    elif deltas:
        start_status = "mismatch"
    else:
        start_status = "unverified"
    comparisons.append(
        {
            "field": "battle_start",
            "status": start_status,
            "live": {
                "loaded_at": _iso(live_loaded),
                "created_at": _iso(live_created),
                "replay_record_started_at": _iso(live_record_start),
                "provenance": "observed_live",
            },
            "post_battle": {
                "battle_start_at": _iso(replay_start),
                "raw_battleStartTime": meta.get("battleStartTime"),
                "provenance": "replay_decoded",
            },
            "deltas_seconds": start_deltas,
            "tolerance_seconds": tolerance_seconds,
            "note": (
                "replay battle clock starts near live LOADED, not at CREATED; "
                "the CREATED delta includes loading time"
            ),
        }
    )

    replay_duration = meta.get("battleDuration")
    if replay_duration is None:
        replay_duration = replay_battle.get("duration")
    try:
        replay_duration_value = float(replay_duration) if replay_duration is not None else None
    except (TypeError, ValueError):
        replay_duration_value = None
    replay_end = (
        replay_start + timedelta(seconds=replay_duration_value)
        if replay_start is not None and replay_duration_value is not None
        else None
    )
    end_keys = ("wait_at", "replay_record_stopped_at", "leave_at", "unloaded_at")
    live_ends = {key: _live_time(live_summary, key) for key in end_keys}
    end_deltas = {key: _delta_seconds(replay_end, value) for key, value in live_ends.items()}
    near_boundary = [
        value
        for key, value in end_deltas.items()
        if key in {"wait_at", "replay_record_stopped_at"} and value is not None
    ]
    if replay_end is None:
        end_status = "post_battle_unavailable"
    elif near_boundary and min(abs(value) for value in near_boundary) <= tolerance_seconds:
        end_status = "consistent"
    elif near_boundary:
        end_status = "mismatch"
    else:
        end_status = "unverified"
    comparisons.append(
        {
            "field": "battle_end",
            "status": end_status,
            "live": {key: _iso(value) for key, value in live_ends.items()},
            "post_battle": {
                "battle_end_at": _iso(replay_end),
                "battle_duration_seconds": replay_duration_value,
                "provenance": "replay_decoded",
            },
            "deltas_seconds": end_deltas,
            "tolerance_seconds": tolerance_seconds,
            "note": "replay end is compared with live WAIT, StopRecording, LEAVE and UNLOADED",
        }
    )

    live_span = _get(live_summary, "durations", "battle_seconds", "value")
    live_recording = _get(live_summary, "durations", "replay_recording_seconds", "value")
    live_loaded_to_stop = _delta_seconds(
        live_ends["replay_record_stopped_at"], live_loaded
    )
    duration_delta = (
        round(live_loaded_to_stop - replay_duration_value, 3)
        if live_loaded_to_stop is not None and replay_duration_value is not None
        else None
    )
    if live_span is None and replay_duration_value is None:
        duration_status = "unverified"
    elif replay_duration_value is None:
        duration_status = "post_battle_unavailable"
    elif live_span is None:
        duration_status = "live_unavailable"
    else:
        duration_status = "definition_differs"
    comparisons.append(
        {
            "field": "battle_duration",
            "status": duration_status,
            "live": {
                "log_span_seconds": live_span,
                "loaded_to_stop_seconds": live_loaded_to_stop,
                "replay_recording_seconds": live_recording,
                "provenance": "derived_live",
            },
            "post_battle": {
                "battle_duration_seconds": replay_duration_value,
                "provenance": "replay_decoded",
            },
            "deltas_seconds": {
                "live_loaded_to_stop_minus_replay": duration_delta,
            },
            "note": (
                "live log span includes loading; replay battleDuration is a separate "
                "battle clock. loaded_to_stop is shown for context, not as an equality claim"
            ),
        }
    )

    live_event_types = _get(live_summary, "events", "types", default={}) or {}
    live_module_events = sum(
        int(live_event_types.get(name, 0))
        for name in ("module_damaged", "module_destroyed")
    )
    comparisons.append(
        {
            "field": "module_events",
            "status": "unverified",
            "live": {
                "module_events": live_module_events,
                "event_types": live_event_types,
                "modules_state": _live_value(live_summary, "modules"),
                "provenance": "observed_live",
            },
            "post_battle": {
                "available": False,
                "provenance": "replay_decoded",
                "note": "the decoded replay JSON does not expose module state",
            },
            "note": (
                "live module lines carry no vehicle or attacker attribution; "
                "post-battle module parity cannot be established from this decoder"
            ),
        }
    )

    replay_only = {
        "player_name": meta.get("playerName"),
        "account_id": meta.get("dbid"),
        "tank_name": meta.get("playerVehicleName") or recorder.get("tank_name"),
        "initial_hp": recorder.get("initial_hp"),
        "final_hp": recorder.get("final_hp"),
        "destroyed": recorder.get("destroyed"),
        "shots": stats.get("shots"),
        "hits": stats.get("hits"),
        "penetrations": stats.get("penetrations"),
        "damage_dealt": stats.get("damage_dealt"),
        "damage_received": stats.get("damage_received"),
        "kills": stats.get("kills"),
        "deaths": stats.get("deaths"),
        "winner_team": teams.get("winner_team"),
        "finish_reason": teams.get("finish_reason_name"),
    }
    comparisons.append(
        {
            "field": "replay_only_gameplay",
            "status": "live_unavailable",
            "live": {
                "available": False,
                "provenance": "unavailable",
                "note": "not present in the client log",
            },
            "post_battle": {
                "values": replay_only,
                "provenance": "replay_decoded",
            },
            "note": (
                "listed for post-battle control only; never used to fill live "
                "snapshots or attribute live events"
            ),
        }
    )

    counts = Counter(item["status"] for item in comparisons)
    mismatches = [item["field"] for item in comparisons if item["status"] == "mismatch"]
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": iso_utc(utc_now()),
        "battle_id": live_summary.get("battle_id"),
        "tolerance_seconds": tolerance_seconds,
        "sources": {
            "live_summary": str(live_summary_path) if live_summary_path else None,
            "replay_decoded_json": str(replay_json_path) if replay_json_path else None,
        },
        "live_capture": {
            "status": live_summary.get("status"),
            "close_reason": live_summary.get("close_reason"),
            "mode": _live_value(live_summary, "mode"),
            "map": _live_value(live_summary, "map"),
            "self_vehicle_id": _live_value(live_summary, "self_vehicle_id"),
            "team_id": _live_value(live_summary, "team_id"),
            "observer_mode": _live_value(live_summary, "observer_mode"),
            "validation_status": live_summary.get("validation_status"),
        },
        "post_battle": {
            "client_version": meta.get("version"),
            "map": meta.get("mapName"),
            "mode": _replay_mode(replay_battle),
            "arena_unique_id": replay_arena,
            "battle_start_at": _iso(replay_start),
            "battle_duration_seconds": replay_duration_value,
            "battle_end_at": _iso(replay_end),
            "player": {
                "entity_id": recorder.get("entity_id"),
                "nickname": recorder.get("nickname"),
                "tank_name": recorder.get("tank_name"),
                "is_recorder": recorder.get("is_recorder"),
            },
            "replay_validation": {
                "results_available": _get(replay_battle, "validation", "results_available"),
                "damage_dealt_match": _get(replay_battle, "validation", "damage_dealt_match"),
                "damage_received_match": _get(replay_battle, "validation", "damage_received_match"),
                "shots_replay": _get(replay_battle, "validation", "shots_replay"),
                "hits_replay": _get(replay_battle, "validation", "hits_replay"),
                "kills": _get(replay_battle, "validation", "kills"),
            },
        },
        "comparisons": comparisons,
        "summary": dict(counts),
        "mismatched_fields": mismatches,
        "notes": [
            "post-battle replay/results material is control data, not live telemetry",
            "replay-only values are explicitly marked live_unavailable",
            "module parity is unverified because the decoded replay JSON has no module data",
        ],
    }


def load_and_compare(
    summary_path: Path,
    replay_json_path: Path,
    *,
    tolerance_seconds: float = 1.0,
) -> dict[str, Any]:
    live_summary = json.loads(summary_path.read_text(encoding="utf-8"))
    replay_battle = json.loads(replay_json_path.read_text(encoding="utf-8"))
    return compare_battle(
        live_summary,
        replay_battle,
        live_summary_path=summary_path,
        replay_json_path=replay_json_path,
        tolerance_seconds=tolerance_seconds,
    )


def write_comparison(path: Path, result: dict[str, Any]) -> None:
    atomic_write_json(path, result)
