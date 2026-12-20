"""Post-battle replay movement track for the dashboard square.

Live game logs never contain vehicle coordinates. Visibility-gated live
coordinates and visible actions are read separately from the growing
preliminary ``recording_*.tbreplay/data.replay`` stream by
``wotb_telemetry.live_replay``. This module runs only after a battle is closed
and its finalized replay file has been associated: it
invokes the separate ``blitz_replay`` decoder as a subprocess and reduces the
decoded playback to a compact x/z track for the recording player's vehicle,
plus event markers.

Two marker sources are combined, each with explicit provenance:

- post-battle replay battle events involving the recording player (shots,
  damage dealt/received, kills/assists/death), positioned at the nearest own
  track frame;
- live log events, positioned at the nearest own track frame after aligning
  the live log wall clock with the replay recording clock through the
  ``ReplayRecorder::StartRecording`` / ``StopRecording`` markers. The decoded
  replay clock starts when the recorder starts (during loading), not at
  ``battleStartTime``, so using ``battleStartTime`` directly would shift
  markers by the loading time (about 18 s in the observed battle).

Finalized replay archive contents are never read while a battle is open. This
module uses the standard library only; the decoder package remains independent.
"""

from __future__ import annotations

import bisect
import csv
import json
import math
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .util import atomic_write_json, iso_utc, parse_iso, utc_now

MOVEMENT_SCHEMA_VERSION = 1
DECODER_MODULE = "blitz_replay"
DEFAULT_DECODER_TIMEOUT_SECONDS = 180.0

# Live log events can sit at the edge of the track (for example battle_created
# at recording start while the first own-vehicle frame appears half a second
# later, or StopRecording slightly after the last decoded frame). They are
# still mapped to the nearest edge frame with an explicit delta_seconds.
LIVE_EVENT_TOLERANCE_SECONDS = 1.0
REPLAY_EVENT_TOLERANCE_SECONDS = 0.25

SELF_LOG_EVENTS = {
    "self_vehicle_id",
    "self_vehicle_identity_begin",
    "self_vehicle_left_world",
}
LOG_LIFECYCLE_EVENTS = {
    "battle_created",
    "battle_started",
    "battle_state",
    "game_mode",
    "team_id",
    "observer_mode",
    "replay_recording_started",
    "replay_recording_stopped",
    "scene_load_started",
    "scene_load_finished",
    "resources_preloaded",
    "avatar_became_player",
    "avatar_became_non_player",
    "damage_stats_controller_entered",
    "damage_stats_vehicle_left",
    "damage_stats_controller_left",
}


class MovementError(RuntimeError):
    """The replay could not be decoded or the movement payload is invalid."""


class MovementUnavailable(MovementError):
    """The replay was decoded, but it has no usable self-vehicle movement."""


def _project_root_default() -> Path:
    return Path(__file__).resolve().parent.parent


def _find_decoded_dir(output_root: Path) -> Path | None:
    if (output_root / "battle.json").is_file():
        return output_root
    try:
        children = sorted(
            (item for item in output_root.iterdir() if item.is_dir()),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return None
    for child in children:
        if (child / "battle.json").is_file():
            return child
    return None


def run_replay_decoder(
    replay_path: Path | str,
    output_root: Path | str,
    *,
    python_exe: str | Path | None = None,
    project_root: Path | str | None = None,
    timeout: float = DEFAULT_DECODER_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Run ``blitz_replay`` post-battle and return metadata about the output."""
    replay = Path(replay_path)
    if not replay.is_file():
        raise MovementUnavailable(f"файл реплея не найден: {replay}")
    if replay.stat().st_size <= 0:
        raise MovementUnavailable(f"файл реплея пуст: {replay}")

    root = Path(project_root) if project_root is not None else _project_root_default()
    if not (root / DECODER_MODULE).is_dir():
        raise MovementError(
            f"пакет декодера {DECODER_MODULE} не найден в {root}; "
            "укажите каталог проекта с blitz_replay"
        )
    interpreter = str(python_exe) if python_exe is not None else sys.executable
    out_dir = Path(output_root)
    out_dir.mkdir(parents=True, exist_ok=True)

    command = [
        interpreter,
        "-X",
        "utf8",
        "-m",
        DECODER_MODULE,
        str(replay),
        "-o",
        str(out_dir),
        "--no-combined",
        "--quiet",
    ]
    env = os.environ.copy()
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(root) + (os.pathsep + existing if existing else "")
    env["PYTHONIOENCODING"] = "utf-8"
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

    started = time.monotonic()
    try:
        completed = subprocess.run(
            command,
            cwd=str(root),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=creation_flags,
            check=False,
        )
    except FileNotFoundError as exc:
        raise MovementError(f"интерпретатор декодера не найден: {interpreter}") from exc
    except subprocess.TimeoutExpired as exc:
        raise MovementError(f"декодер реплея превысил лимит {timeout:.0f} с") from exc
    except OSError as exc:
        raise MovementError(f"не удалось запустить декодер реплея: {exc}") from exc
    elapsed = time.monotonic() - started
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        if len(detail) > 400:
            detail = detail[-400:]
        raise MovementError(
            f"{DECODER_MODULE} завершился с кодом {completed.returncode}"
            + (f": {detail}" if detail else "")
        )

    decoded_dir = _find_decoded_dir(out_dir)
    if decoded_dir is None:
        raise MovementError(f"декодер не создал battle.json в {out_dir}")
    if not (decoded_dir / "movement.csv").is_file():
        raise MovementUnavailable(
            "декодер не записал movement.csv: в реплее нет кадров движения"
        )
    return {
        "decoder": DECODER_MODULE,
        "interpreter": interpreter,
        "decoded_dir": str(decoded_dir),
        "replay_json": str(decoded_dir / "battle.json"),
        "movement_csv": str(decoded_dir / "movement.csv"),
        "returncode": completed.returncode,
        "duration_seconds": round(elapsed, 3),
        "stdout_tail": (completed.stdout or "")[-400:],
        "stderr_tail": (completed.stderr or "")[-400:],
    }


def _load_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise MovementError(f"не удалось прочитать {path.name}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise MovementError(f"битый JSON в {path.name}: {exc}") from exc
    if not isinstance(data, dict):
        raise MovementError(f"{path.name}: ожидался JSON-объект")
    return data


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _recorder_player(replay: dict[str, Any]) -> dict[str, Any]:
    players = replay.get("players") or []
    for player in players:
        if isinstance(player, dict) and player.get("is_recorder"):
            return player
    if len(players) == 1 and isinstance(players[0], dict):
        return players[0]
    raise MovementUnavailable("в декодированном реплее не найден игрок-рекордер")


def _read_track(
    movement_path: Path, entity_id: int
) -> tuple[list[tuple[float, float, float, float]], int]:
    if not movement_path.is_file():
        raise MovementUnavailable("в декодированном реплее нет movement.csv")
    points: list[tuple[float, float, float, float]] = []
    rows_seen = 0
    try:
        with movement_path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            fields = set(reader.fieldnames or [])
            required = {"time", "entity_id", "is_camera", "x", "y", "z"}
            missing = required - fields
            if missing:
                raise MovementError(
                    "movement.csv: нет колонок " + ", ".join(sorted(missing))
                )
            for row in reader:
                rows_seen += 1
                try:
                    is_camera = str(row.get("is_camera", "0")).strip() in {
                        "1",
                        "true",
                        "True",
                    }
                    row_entity = int(str(row.get("entity_id", "")).strip())
                    if is_camera or row_entity != entity_id:
                        continue
                    moment = float(row["time"])
                    x = float(row["x"])
                    y = float(row["y"])
                    z = float(row["z"])
                except (TypeError, ValueError):
                    continue
                if not all(math.isfinite(value) for value in (moment, x, y, z)):
                    continue
                points.append((moment, x, y, z))
    except OSError as exc:
        raise MovementError(f"не удалось прочитать movement.csv: {exc}") from exc
    if not points:
        raise MovementUnavailable("в movement.csv нет кадров движения машины игрока")
    points.sort(key=lambda item: item[0])
    return points, rows_seen


def _load_events(events_path: Path | None) -> list[dict[str, Any]]:
    if events_path is None or not events_path.is_file():
        return []
    events: list[dict[str, Any]] = []
    try:
        for line in events_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                events.append(item)
    except OSError:
        return []
    return events


def _nearest_sample(times: list[float], replay_time: float) -> tuple[int, float]:
    index = bisect.bisect_left(times, replay_time)
    if index <= 0:
        return 0, times[0]
    if index >= len(times):
        return len(times) - 1, times[-1]
    before = index - 1
    if abs(replay_time - times[before]) <= abs(times[index] - replay_time):
        return before, times[before]
    return index, times[index]


def _epoch_of(value: Any) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return parse_iso(value).timestamp()
    except ValueError:
        return None


def _iso_from_epoch(value: float) -> str:
    return iso_utc(datetime.fromtimestamp(value, tz=timezone.utc))


def categorize_live_event(event_type: Any) -> str:
    """Group a live log event for marker display/filtering."""
    name = str(event_type or "")
    if name in SELF_LOG_EVENTS:
        return "self"
    if name.startswith("module_"):
        return "log"
    if name in LOG_LIFECYCLE_EVENTS:
        return "log"
    # Other vehicles, shell-type warnings, map clearing and unknown events are
    # not tied to the recording player's position.
    return "other"


def _resolve_time_origin(
    live_events: list[dict[str, Any]], times: list[float]
) -> dict[str, Any]:
    """Align the replay recording clock with the live log wall clock.

    The decoded replay clock starts at ``ReplayRecorder::StartRecording``
    (during loading), while replay metadata ``battleStartTime`` corresponds to
    the battle start later. The live log records both recorder markers, so the
    recording start is used as the origin; when the start marker is missing,
    the stop marker and the last decoded frame are used instead. Without
    either marker live events cannot be placed on the track and are skipped
    rather than guessed from ``battleStartTime``.
    """
    started_epoch: float | None = None
    stopped_epoch: float | None = None
    for event in live_events:
        event_type = event.get("event_type")
        if event_type not in {"replay_recording_started", "replay_recording_stopped"}:
            continue
        epoch = _epoch_of(event.get("occurred_at"))
        if epoch is None:
            continue
        if event_type == "replay_recording_started":
            if started_epoch is None or epoch < started_epoch:
                started_epoch = epoch
        else:
            if stopped_epoch is None or epoch > stopped_epoch:
                stopped_epoch = epoch

    origin_epoch: float | None
    method: str
    note: str
    if started_epoch is not None:
        origin_epoch = started_epoch
        method = "live_log_replay_recording_started"
        note = (
            "Начало шкалы реплея сопоставлено с отметкой "
            "ReplayRecorder::StartRecording в логе; шкала реплея начинается "
            "при старте записи (во время загрузки), а не в battleStartTime."
        )
    elif stopped_epoch is not None:
        origin_epoch = stopped_epoch - times[-1]
        method = "live_log_replay_recording_stopped_minus_last_frame"
        note = (
            "Отметка StartRecording отсутствует: начало шкалы вычислено как "
            "StopRecording минус время последнего кадра трека; возможна "
            "погрешность порядка долей секунды."
        )
    else:
        origin_epoch = None
        method = "unavailable"
        note = (
            "В events.jsonl нет отметок начала/остановки записи реплея; "
            "события лога на трек не нанесены, чтобы не подменять время "
            "догадкой."
        )

    alignment: dict[str, Any] = {
        "method": method,
        "origin_at": _iso_from_epoch(origin_epoch) if origin_epoch is not None else None,
        "origin_epoch": round(origin_epoch, 3) if origin_epoch is not None else None,
        "provenance": "derived" if origin_epoch is not None else "unavailable",
        "note": note,
    }
    if origin_epoch is not None:
        alignment["track_first_frame_at"] = _iso_from_epoch(origin_epoch + times[0])
        alignment["track_last_frame_at"] = _iso_from_epoch(origin_epoch + times[-1])
        if started_epoch is not None and stopped_epoch is not None:
            alignment["last_frame_minus_stop_seconds"] = round(
                (origin_epoch + times[-1]) - stopped_epoch, 3
            )
    return alignment


def _live_markers(
    live_events: list[dict[str, Any]],
    points: list[tuple[float, float, float, float]],
    times: list[float],
    origin_epoch: float | None,
    *,
    max_markers: int,
) -> list[dict[str, Any]]:
    if origin_epoch is None or max_markers <= 0:
        return []
    markers: list[dict[str, Any]] = []
    first_time = times[0]
    last_time = times[-1]
    for position, event in enumerate(live_events):
        occurred_at = event.get("occurred_at")
        occurred_epoch = _epoch_of(occurred_at)
        if occurred_epoch is None:
            continue
        replay_time = occurred_epoch - origin_epoch
        if (
            replay_time < first_time - LIVE_EVENT_TOLERANCE_SECONDS
            or replay_time > last_time + LIVE_EVENT_TOLERANCE_SECONDS
        ):
            continue
        index, sample_time = _nearest_sample(times, replay_time)
        point = points[index]
        event_type = event.get("event_type")
        event_id = event.get("event_id")
        markers.append(
            {
                "marker_id": f"live:{event_id or position}",
                "source": "live_log",
                "category": categorize_live_event(event_type),
                "event_type": event_type,
                "event_id": event_id,
                "occurred_at": occurred_at,
                "received_at": event.get("received_at"),
                "phase": event.get("phase"),
                "payload": event.get("payload")
                if isinstance(event.get("payload"), dict)
                else {},
                "replay_time": round(replay_time, 3),
                "x": round(point[1], 3),
                "y": round(point[2], 3),
                "z": round(point[3], 3),
                "sample_time": round(sample_time, 3),
                "delta_seconds": round(replay_time - sample_time, 3),
                "provenance": "derived",
                "note": (
                    "событие лога; позиция — ближайший кадр движения машины "
                    "игрока из реплея, время сопоставлено по отметкам записи "
                    "реплея в логе"
                ),
            }
        )
        if len(markers) >= max_markers:
            break
    return markers


def _replay_markers(
    replay: dict[str, Any],
    own_id: int,
    points: list[tuple[float, float, float, float]],
    times: list[float],
    origin_epoch: float | None,
    *,
    max_markers: int,
) -> list[dict[str, Any]]:
    """Extract self-involving battle events from decoded replay JSON."""
    if max_markers <= 0:
        return []
    events = replay.get("events") or {}
    if not isinstance(events, dict):
        return []
    raw: list[tuple[float, str, dict[str, Any], str]] = []

    def add(kind: str, moment: Any, payload: dict[str, Any], key: str) -> None:
        try:
            value = float(moment)
        except (TypeError, ValueError):
            return
        if math.isfinite(value):
            raw.append((value, kind, payload, key))

    for shot_index, shot in enumerate(events.get("shots") or []):
        if not isinstance(shot, dict):
            continue
        if _as_int(shot.get("shooter_id")) != own_id:
            continue
        add(
            "shot",
            shot.get("time"),
            {
                "shooter": shot.get("shooter"),
                "shooter_id": own_id,
                "projectile_id": shot.get("projectile_id"),
                "flags": shot.get("flags"),
                "speed": shot.get("speed"),
                "origin": shot.get("origin"),
            },
            f"shot:{shot.get('packet_index')}:{shot_index}",
        )

    for damage_index, row in enumerate(events.get("damage") or []):
        if not isinstance(row, dict):
            continue
        attacker_id = _as_int(row.get("attacker_id"))
        victim_id = _as_int(row.get("victim_id"))
        if attacker_id == own_id and victim_id == own_id:
            kind = "damage_self"
        elif attacker_id == own_id:
            kind = "damage_dealt"
        elif victim_id == own_id:
            kind = "damage_received"
        else:
            continue
        add(
            kind,
            row.get("time"),
            {
                "attacker": row.get("attacker"),
                "attacker_id": attacker_id,
                "victim": row.get("victim"),
                "victim_id": victim_id,
                "damage": row.get("damage"),
                "hp_before": row.get("hp_before"),
                "hp_after": row.get("hp_after"),
                "kind": row.get("kind"),
                "synthetic": bool(row.get("synthetic")),
                "estimated": bool(row.get("estimated")),
                "note": row.get("note") or "",
            },
            f"damage:{row.get('packet_index')}:{damage_index}",
        )

    for kill_index, row in enumerate(events.get("kills") or []):
        if not isinstance(row, dict):
            continue
        killer_id = _as_int(row.get("killer_id"))
        victim_id = _as_int(row.get("victim_id"))
        assistant_id = _as_int(row.get("assistant_id"))
        if killer_id == own_id:
            kind = "kill"
        elif victim_id == own_id:
            kind = "vehicle_destroyed"
        elif assistant_id == own_id:
            kind = "assisted_kill"
        else:
            continue
        add(
            kind,
            row.get("time"),
            {
                "killer": row.get("killer"),
                "killer_id": killer_id,
                "victim": row.get("victim"),
                "victim_id": victim_id,
                "assistant": row.get("assistant"),
                "assistant_id": assistant_id,
            },
            f"kill:{row.get('packet_index')}:{kill_index}",
        )

    raw.sort(key=lambda item: (item[0], item[1], item[3]))
    markers: list[dict[str, Any]] = []
    first_time = times[0]
    last_time = times[-1]
    for replay_time, kind, payload, key in raw:
        if (
            replay_time < first_time - REPLAY_EVENT_TOLERANCE_SECONDS
            or replay_time > last_time + REPLAY_EVENT_TOLERANCE_SECONDS
        ):
            continue
        index, sample_time = _nearest_sample(times, replay_time)
        point = points[index]
        occurred_at = (
            _iso_from_epoch(origin_epoch + replay_time)
            if origin_epoch is not None
            else None
        )
        markers.append(
            {
                "marker_id": f"replay:{key}",
                "source": "post_battle_replay",
                "category": "battle",
                "event_type": kind,
                "occurred_at": occurred_at,
                "occurred_at_provenance": "derived"
                if occurred_at is not None
                else "unavailable",
                "payload": payload,
                "replay_time": round(replay_time, 3),
                "x": round(point[1], 3),
                "y": round(point[2], 3),
                "z": round(point[3], 3),
                "sample_time": round(sample_time, 3),
                "delta_seconds": round(replay_time - sample_time, 3),
                "provenance": "post_battle_replay_decoded",
                "note": (
                    "событие из декодированного реплея; позиция — ближайший "
                    "кадр движения машины игрока"
                ),
            }
        )
        if len(markers) >= max_markers:
            break
    return markers


def build_movement_payload(
    *,
    battle_dir: Path | str,
    decoded_dir: Path | str,
    replay_path: Path | str | None = None,
    events_path: Path | str | None = None,
    decode: dict[str, Any] | None = None,
    max_event_markers: int = 500,
) -> dict[str, Any]:
    """Build the dashboard movement payload from a decoded replay directory."""
    battle = Path(battle_dir)
    decoded = Path(decoded_dir)
    replay_json = decoded / "battle.json"
    if not replay_json.is_file():
        raise MovementUnavailable("в каталоге декодированного реплея нет battle.json")
    replay = _load_json(replay_json)
    meta = replay.get("meta") or {}
    recorder = _recorder_player(replay)
    try:
        entity_id = int(recorder.get("entity_id"))
    except (TypeError, ValueError) as exc:
        raise MovementUnavailable("у игрока-рекордера нет entity_id") from exc

    points, rows_seen = _read_track(decoded / "movement.csv", entity_id)
    times = [item[0] for item in points]
    xs = [item[1] for item in points]
    ys = [item[2] for item in points]
    zs = [item[3] for item in points]
    bounds = {
        "min_x": round(min(xs), 3),
        "max_x": round(max(xs), 3),
        "min_y": round(min(ys), 3),
        "max_y": round(max(ys), 3),
        "min_z": round(min(zs), 3),
        "max_z": round(max(zs), 3),
    }
    planar_length = 0.0
    for first, second in zip(points, points[1:]):
        planar_length += math.hypot(second[1] - first[1], second[3] - first[3])

    raw_start = meta.get("battleStartTime")
    battle_start_epoch: float | None = None
    try:
        if raw_start is not None:
            battle_start_epoch = float(raw_start)
    except (TypeError, ValueError):
        battle_start_epoch = None
    battle_start_at: str | None = None
    if battle_start_epoch is not None and math.isfinite(battle_start_epoch):
        battle_start_at = _iso_from_epoch(battle_start_epoch)

    resolved_events_path = (
        Path(events_path) if events_path is not None else battle / "events.jsonl"
    )
    live_events = _load_events(resolved_events_path)
    alignment = _resolve_time_origin(live_events, times)
    origin_epoch: float | None = None
    if alignment.get("origin_epoch") is not None:
        origin_epoch = float(alignment["origin_epoch"])

    per_source_limit = max(0, int(max_event_markers))
    live_markers = _live_markers(
        live_events, points, times, origin_epoch, max_markers=per_source_limit
    )
    replay_markers = _replay_markers(
        replay, entity_id, points, times, origin_epoch, max_markers=per_source_limit
    )
    markers = sorted(
        [*replay_markers, *live_markers],
        key=lambda item: (
            item.get("replay_time", 0.0),
            str(item.get("source")),
            str(item.get("marker_id")),
        ),
    )
    if len(markers) > per_source_limit:
        markers = markers[:per_source_limit]

    category_counts: dict[str, int] = {}
    source_counts: dict[str, int] = {}
    for marker in markers:
        category = str(marker.get("category"))
        source = str(marker.get("source"))
        category_counts[category] = category_counts.get(category, 0) + 1
        source_counts[source] = source_counts.get(source, 0) + 1

    stats = recorder.get("stats") or {}
    payload: dict[str, Any] = {
        "schema_version": MOVEMENT_SCHEMA_VERSION,
        "status": "ready",
        "battle_id": battle.name,
        "generated_at": iso_utc(utc_now()),
        "provenance": "post_battle_replay_decoded",
        "live_positions": "unavailable",
        "source": {
            "type": "post_battle_replay",
            "replay_path": str(replay_path) if replay_path is not None else None,
            "decoded_dir": str(decoded),
            "battle_json": str(replay_json),
            "movement_csv": str(decoded / "movement.csv"),
            "events_jsonl": str(resolved_events_path)
            if resolved_events_path.is_file()
            else None,
            "content_read_during_battle": False,
            "decoder": (decode or {}).get("decoder", DECODER_MODULE),
            "note": (
                "Игровой лог не содержит координат движения; трек построен из "
                "финализированного реплея после окончания боя (финализированный "
                "архив не открывался во время боя)."
            ),
        },
        "map": meta.get("mapName"),
        "replay_meta": {
            "battle_start_time": meta.get("battleStartTime"),
            "battle_start_at": battle_start_at,
            "battle_duration": meta.get("battleDuration"),
            "duration": replay.get("duration"),
            "arena_unique_id": replay.get("arena_unique_id"),
            "player_vehicle_name": meta.get("playerVehicleName"),
        },
        "time_alignment": alignment,
        "player": {
            "entity_id": entity_id,
            "nickname": recorder.get("nickname"),
            "team": recorder.get("team"),
            "tank_name": recorder.get("tank_name") or meta.get("playerVehicleName"),
            "is_recorder": True,
            "distance_m": stats.get("distance_m"),
        },
        "track": {
            "coordinate_plane": "x/z",
            "units": "m",
            "point_count": len(points),
            "movement_rows_seen": rows_seen,
            "first_time": round(times[0], 3),
            "last_time": round(times[-1], 3),
            "bounds": bounds,
            "planar_path_length_m": round(planar_length, 1),
            "provenance": "post_battle_replay_decoded",
            "note": (
                "Кадры движения машины игрока из вывода декодера реплея "
                "(movement.csv), без интерполяции; время — секунды от начала "
                "записи реплея (ReplayRecorder::StartRecording)."
            ),
            "points": [
                [round(t, 3), round(x, 3), round(y, 3), round(z, 3)]
                for t, x, y, z in points
            ],
        },
        "event_markers": markers,
        "marker_summary": {
            "total": len(markers),
            "by_category": category_counts,
            "by_source": source_counts,
            "live_events_in_file": len(live_events),
            "live_markers_skipped_no_time_origin": len(live_events)
            if origin_epoch is None
            else 0,
            "replay_events_note": (
                "Выстрелы, урон и уничтожения с участием машины игрока из "
                "событий декодированного реплея; попадания без урона не "
                "выделены отдельными маркерами."
            ),
        },
        "decode": decode,
    }
    return payload


def prepare_movement_for_battle(
    *,
    battle_dir: Path | str,
    replay_path: Path | str | None = None,
    decoded_root: Path | str | None = None,
    python_exe: str | Path | None = None,
    project_root: Path | str | None = None,
    events_path: Path | str | None = None,
    decoded_dir: Path | str | None = None,
    timeout: float = DEFAULT_DECODER_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Decode a replay (unless already decoded) and write ``movement.json``."""
    battle = Path(battle_dir)
    decode_info: dict[str, Any]
    if decoded_dir is not None:
        decoded = Path(decoded_dir)
        if not (decoded / "battle.json").is_file():
            raise MovementError(f"в {decoded} нет battle.json")
        decode_info = {
            "decoder": "existing_decoded_dir",
            "decoded_dir": str(decoded),
            "replay_json": str(decoded / "battle.json"),
            "movement_csv": str(decoded / "movement.csv"),
        }
    else:
        if replay_path is None:
            raise MovementError("не указан путь к реплею")
        if decoded_root is None:
            decoded_root = battle / "replay_decoded"
        decode_info = run_replay_decoder(
            replay_path,
            decoded_root,
            python_exe=python_exe,
            project_root=project_root,
            timeout=timeout,
        )
        decoded = Path(decode_info["decoded_dir"])
    payload = build_movement_payload(
        battle_dir=battle,
        decoded_dir=decoded,
        replay_path=replay_path,
        events_path=events_path,
        decode=decode_info,
    )
    movement_path = battle / "movement.json"
    atomic_write_json(movement_path, payload)
    return {
        "payload": payload,
        "decode": decode_info,
        "movement_path": str(movement_path),
    }
