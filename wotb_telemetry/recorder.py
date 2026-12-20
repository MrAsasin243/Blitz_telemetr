"""Per-battle and per-run recording.

Layout::

    <base>/
      run.json
      diagnostics.jsonl
      battles.jsonl
      templates.json
      battles/<battle_id>/
        metadata.json
        events.jsonl
        events.csv
        raw.log
        raw_meta.jsonl
        snapshots.jsonl
        diagnostics.jsonl
        modules.csv
        vehicles.csv
        artifacts.json
        summary.json
        validation.json

Files are flushed as they are written so an interrupted run still leaves usable
provenance. Final JSON documents are written atomically.
"""

from __future__ import annotations

import csv
import json
import os
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from . import SCHEMA_VERSION
from .capabilities import FIELDS, LIVE_REPLAY_FIELDS, OBSERVED_LIVE_FIELDS, UNAVAILABLE_FIELDS
from .models import BattleSession, Delivery, ParsedLine, Phase, TelemetryEvent
from .util import (
    append_jsonl,
    atomic_write_json,
    ensure_dir,
    iso_utc,
    json_default,
    parse_iso,
    slug,
    utc_now,
)
from .validation import latency_stats, validate_battle

SOURCE_GAP_SECONDS = 5.0
TAIL_GAP_SECONDS = 5.0


def _observe(value: Any) -> dict[str, Any]:
    return {"value": value, "provenance": "observed"}


def _derive(value: Any) -> dict[str, Any]:
    return {"value": value, "provenance": "derived"}


class BattleWriter:
    def __init__(self, root: Path, session: BattleSession, install_info: dict[str, Any]):
        self.root = root
        self.dir = ensure_dir(root / session.battle_id)
        self.session = session
        self.install_info = install_info
        self.created_wall = utc_now()
        self.status = "open"
        self.counts: Counter[str] = Counter()
        self.delivery_counts: Counter[str] = Counter()
        self.latencies: list[float] = []
        self.events_meta: list[dict[str, Any]] = []
        self.event_types: set[str] = set()
        self.raw_count = 0
        self.snapshot_count = 0
        self.source_gaps: list[dict[str, Any]] = []
        self.tail_gaps: list[dict[str, Any]] = []
        self.last_source_time: datetime | None = None
        self.last_received_time: datetime | None = None
        self.finalized = False

        self._events_handle = (self.dir / "events.jsonl").open("w", encoding="utf-8", newline="\n")
        self._raw_handle = (self.dir / "raw.log").open("wb")
        self._raw_meta_handle = (self.dir / "raw_meta.jsonl").open("w", encoding="utf-8", newline="\n")
        self._snapshots_handle = (self.dir / "snapshots.jsonl").open("w", encoding="utf-8", newline="\n")
        self._diagnostics_handle = (self.dir / "diagnostics.jsonl").open("w", encoding="utf-8", newline="\n")
        self._events_csv = (self.dir / "events.csv").open("w", encoding="utf-8", newline="")
        self._modules_csv = (self.dir / "modules.csv").open("w", encoding="utf-8", newline="")
        self._vehicles_csv = (self.dir / "vehicles.csv").open("w", encoding="utf-8", newline="")

        self._events_writer = csv.writer(self._events_csv)
        self._events_writer.writerow(
            [
                "event_id",
                "battle_id",
                "event_type",
                "occurred_at",
                "received_at",
                "ingest_delay_ms",
                "phase",
                "provenance",
                "delivery",
                "line_no",
                "byte_offset",
                "payload_json",
            ]
        )
        self._modules_writer = csv.writer(self._modules_csv)
        self._modules_writer.writerow(
            ["occurred_at", "event_type", "module", "level", "attribution", "line_no"]
        )
        self._vehicles_writer = csv.writer(self._vehicles_csv)
        self._vehicles_writer.writerow(
            ["occurred_at", "event_type", "vehicle_id", "is_player", "line_no"]
        )

        self.initial_metadata = self._metadata()
        atomic_write_json(self.dir / "metadata.json", self.initial_metadata)
        self.diagnostic("info", "battle_opened", phase=session.phase.value)

    # ------------------------------------------------------------------ write
    def write_raw(self, line: ParsedLine) -> None:
        if self.finalized:
            return
        raw_bytes = line.raw.encode("utf-8", errors="replace") + b"\n"
        self._raw_handle.write(raw_bytes)
        self._raw_handle.flush()
        self.raw_count += 1
        occurred = line.occurred_at or line.delivered_at
        meta = {
            "line_no": line.source.line_no,
            "byte_offset": line.source.byte_offset,
            "occurred_at": iso_utc(occurred),
            "received_at": iso_utc(line.delivered_at),
            "delivery": line.delivery.value,
            "date_inferred": line.date_inferred,
            "raw": line.raw,
        }
        append_jsonl(self._raw_meta_handle, meta)

        if self.last_source_time is not None and line.delivery != Delivery.OFFLINE_SCAN:
            gap = (occurred - self.last_source_time).total_seconds()
            if gap > SOURCE_GAP_SECONDS:
                record = {
                    "seconds": round(gap, 3),
                    "from": iso_utc(self.last_source_time),
                    "to": iso_utc(occurred),
                    "line_no": line.source.line_no,
                }
                self.source_gaps.append(record)
                self.diagnostic("warning", "source_gap", **record)
        if (
            self.last_received_time is not None
            and line.delivery == Delivery.LIVE_TAIL
        ):
            gap = (line.delivered_at - self.last_received_time).total_seconds()
            if gap > TAIL_GAP_SECONDS:
                record = {
                    "seconds": round(gap, 3),
                    "from": iso_utc(self.last_received_time),
                    "to": iso_utc(line.delivered_at),
                    "line_no": line.source.line_no,
                }
                self.tail_gaps.append(record)
                self.diagnostic("warning", "tail_delivery_gap", **record)
        self.last_source_time = occurred
        self.last_received_time = line.delivered_at

    def write_event(self, event: TelemetryEvent) -> None:
        if self.finalized:
            return
        payload = event.to_dict()
        append_jsonl(self._events_handle, payload)
        self.counts[event.event_type] += 1
        self.delivery_counts[event.delivery.value] += 1
        self.event_types.add(event.event_type)
        if event.ingest_delay_ms is not None:
            self.latencies.append(event.ingest_delay_ms)
        self.events_meta.append(
            {
                "event_id": event.event_id,
                "event_type": event.event_type,
                "occurred_at": event.occurred_at,
                "phase": event.phase.value,
                "payload": event.payload,
                "line_no": event.source.line_no,
                "delivery": event.delivery.value,
            }
        )
        self._events_writer.writerow(
            [
                event.event_id,
                event.battle_id,
                event.event_type,
                iso_utc(event.occurred_at),
                iso_utc(event.received_at),
                "" if event.ingest_delay_ms is None else f"{event.ingest_delay_ms:.3f}",
                event.phase.value,
                event.provenance.value,
                event.delivery.value,
                event.source.line_no,
                event.source.byte_offset,
                json.dumps(event.payload, ensure_ascii=False, default=json_default),
            ]
        )
        if event.event_type in {"module_damaged", "module_destroyed"}:
            self._modules_writer.writerow(
            [
                iso_utc(event.occurred_at),
                event.event_type,
                event.payload.get("module"),
                event.payload.get("module_level"),
                event.payload.get("attribution", "unknown"),
                event.source.line_no,
            ]
        )
        if event.event_type in {"vehicle_left_world", "self_vehicle_left_world"}:
            self._vehicles_writer.writerow(
                [
                    iso_utc(event.occurred_at),
                    event.event_type,
                    event.payload.get("vehicle_id"),
                    event.payload.get("is_player", ""),
                    event.source.line_no,
                ]
            )
        self.session.event_count += 1

    def write_snapshot(self, snapshot: dict[str, Any]) -> None:
        if self.finalized:
            return
        append_jsonl(self._snapshots_handle, snapshot)
        self.snapshot_count += 1
        self.session.snapshot_count = self.snapshot_count

    def diagnostic(self, level: str, kind: str, **fields: Any) -> None:
        if self.finalized:
            return
        record = {
            "ts": iso_utc(utc_now()),
            "battle_id": self.session.battle_id,
            "level": level,
            "kind": kind,
        }
        record.update(fields)
        append_jsonl(self._diagnostics_handle, record)

    # ---------------------------------------------------------------- finalize
    def finalize(
        self,
        *,
        artifacts: list[dict[str, Any]] | None = None,
        notes: Iterable[str] = (),
        reason: str | None = None,
    ) -> dict[str, Any]:
        if self.finalized:
            summary_path = self.dir / "summary.json"
            if summary_path.is_file():
                return json.loads(summary_path.read_text(encoding="utf-8"))
            return {}
        if reason and self.session.closed_reason is None:
            self.session.closed_reason = reason
        if self.session.status == "open":
            self.session.status = "incomplete"
        if self.session.closed_at is None:
            self.session.closed_at = utc_now()
        if artifacts:
            self.session.artifacts.extend(artifacts)
            atomic_write_json(self.dir / "artifacts.json", artifacts)
        elif (self.dir / "artifacts.json").is_file():
            self.session.artifacts = json.loads((self.dir / "artifacts.json").read_text(encoding="utf-8"))

        for handle in (
            self._events_handle,
            self._raw_handle,
            self._raw_meta_handle,
            self._snapshots_handle,
            self._diagnostics_handle,
            self._events_csv,
            self._modules_csv,
            self._vehicles_csv,
        ):
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass

        validation = validate_battle(
            self.session,
            self.events_meta,
            raw_line_count=self.raw_count,
            event_types=self.event_types,
            latencies=self.latencies,
            snapshot_count=self.snapshot_count,
        )
        summary = self._summary(validation, artifacts=artifacts, notes=notes)
        atomic_write_json(self.dir / "validation.json", validation)
        atomic_write_json(self.dir / "summary.json", summary)
        self.status = "closed"
        final_metadata = self._metadata(summary=summary, validation=validation)
        atomic_write_json(self.dir / "metadata.json", final_metadata)

        self.diagnostic(
            "info",
            "battle_closed",
            status=validation["status"],
            reason=self.session.closed_reason,
        )
        for handle in (
            self._events_handle,
            self._raw_handle,
            self._raw_meta_handle,
            self._snapshots_handle,
            self._diagnostics_handle,
            self._events_csv,
            self._modules_csv,
            self._vehicles_csv,
        ):
            handle.close()
        self.finalized = True
        return summary

    # ----------------------------------------------------------------- helpers
    def _summary(
        self,
        validation: dict[str, Any],
        *,
        artifacts: list[dict[str, Any]] | None,
        notes: Iterable[str],
    ) -> dict[str, Any]:
        session = self.session
        duration = session.duration_seconds()
        recording_duration = None
        if session.replay_started_at and session.replay_stopped_at:
            recording_duration = (session.replay_stopped_at - session.replay_started_at).total_seconds()
        timeline = {
            "created_at": _observe(iso_utc(session.created_at)),
            "started_at": _observe(iso_utc(session.started_at)) if session.started_at else None,
            "loaded_at": _observe(iso_utc(session.loaded_at)) if session.loaded_at else None,
            "replay_record_started_at": _observe(iso_utc(session.replay_started_at))
            if session.replay_started_at
            else None,
            "replay_record_stopped_at": _observe(iso_utc(session.replay_stopped_at))
            if session.replay_stopped_at
            else None,
            "leave_at": _observe(iso_utc(session.leave_at)) if session.leave_at else None,
            "wait_at": _observe(iso_utc(session.wait_at)) if session.wait_at else None,
            "unload_at": _observe(iso_utc(session.unload_at)) if session.unload_at else None,
            "unloaded_at": _observe(iso_utc(session.unloaded_at)) if session.unloaded_at else None,
            "closed_at": _observe(iso_utc(session.closed_at)) if session.closed_at else None,
        }
        timeline = {key: value for key, value in timeline.items() if value is not None}
        source_gap_total = sum(item["seconds"] for item in self.source_gaps)
        tail_gap_total = sum(item["seconds"] for item in self.tail_gaps)
        return {
            "schema_version": SCHEMA_VERSION,
            "battle_id": session.battle_id,
            "status": session.status,
            "close_reason": session.closed_reason,
            "source": {
                "kind": "game_log",
                "path": str(session.log_path),
                "observed_line_range": [session.first_line_no, session.last_line_no],
                "observed_byte_range": [session.first_byte_offset, session.last_byte_offset],
                "raw_lines_recorded": self.raw_count,
                "date_inferred": True,
                "clock_note": "log lines carry UTC time-of-day only; the date is inferred",
            },
            "timeline": timeline,
            "durations": {
                "battle_seconds": _derive(round(duration, 3)) if duration is not None else None,
                "replay_recording_seconds": _derive(round(recording_duration, 3))
                if recording_duration is not None
                else None,
                "duration_basis": _derive(
                    "started_at or created_at -> earliest of wait_at, replay_record_stopped_at, unloaded_at"
                ),
            },
            "session": {
                "mode": _observe(session.mode),
                "map": _observe(session.map),
                "self_vehicle_id": _observe(session.self_vehicle_id),
                "team_id": _observe(session.team_id),
                "observer_mode": _observe(session.observer_mode),
                "self_left_world": _observe(session.self_left_world),
                "modules": _observe(session.modules),
            },
            "events": {
                "count": session.event_count,
                "types": dict(sorted(self.counts.items())),
                "delivery": dict(self.delivery_counts),
            },
            "snapshots": {"count": self.snapshot_count},
            "latency": {
                "live_ingest": latency_stats(self.latencies),
                "definition": "received_at minus the log line's UTC time-of-day",
                "note": "backfill and offline events have no ingest latency",
            },
            "gaps": {
                "source_silence": {
                    "threshold_seconds": SOURCE_GAP_SECONDS,
                    "count": len(self.source_gaps),
                    "total_seconds": round(source_gap_total, 3),
                    "max_seconds": round(max((item["seconds"] for item in self.source_gaps), default=0.0), 3),
                },
                "tail_delivery": {
                    "threshold_seconds": TAIL_GAP_SECONDS,
                    "count": len(self.tail_gaps),
                    "total_seconds": round(tail_gap_total, 3),
                    "max_seconds": round(max((item["seconds"] for item in self.tail_gaps), default=0.0), 3),
                },
            },
            "artifacts": session.artifacts,
            "arena": {
                "arena_unique_id": session.arena_unique_id,
                "replay_path": session.replay_path,
                "replay_metadata": session.replay_meta,
                "results": {
                    key: {
                        "path": value.get("path"),
                        "size": value.get("size"),
                        "created_at": value.get("created_at"),
                        "modified_at": value.get("modified_at"),
                        "arena_unique_id": value.get("arena_unique_id"),
                    }
                    for key, value in session.battle_results.items()
                },
                "provenance": "observed after battle",
                "content_read_during_battle": False,
            },
            "capabilities": {
                "observed_live_fields": OBSERVED_LIVE_FIELDS,
                "unavailable_fields": UNAVAILABLE_FIELDS,
                "live_replay_fields": LIVE_REPLAY_FIELDS,
                "matrix": FIELDS,
            },
            "validation_status": validation["status"],
            "notes": list(notes) + session.notes,
            "collection": {
                "started_wall": iso_utc(self.created_wall),
                "finished_wall": iso_utc(utc_now()),
                "python": "3.12+",
                "legal_basis": (
                    "read-only local diagnostic log, visibility-gated preliminary "
                    "live recording, and post-battle artifact metadata"
                ),
            },
        }

    def _metadata(
        self,
        *,
        summary: dict[str, Any] | None = None,
        validation: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        session = self.session
        return {
            "schema_version": SCHEMA_VERSION,
            "battle_id": session.battle_id,
            "status": session.status,
            "close_reason": session.closed_reason,
            "created_at": iso_utc(session.created_at),
            "received_at": iso_utc(session.received_at),
            "closed_at": iso_utc(session.closed_at) if session.closed_at else None,
            "source_log": str(session.log_path),
            "install": self.install_info,
            "session": {
                "phase": session.phase.value,
                "mode": session.mode,
                "map": session.map,
                "self_vehicle_id": session.self_vehicle_id,
                "team_id": session.team_id,
                "observer_mode": session.observer_mode,
                "self_left_world": session.self_left_world,
                "modules": session.modules,
            },
            "provenance": {
                "observed": [
                    "lifecycle",
                    "mode",
                    "map",
                    "self_vehicle_id",
                    "team_id",
                    "observer_mode",
                    "vehicle_left_world",
                    "module_damaged",
                    "module_destroyed",
                    "replay_recording_markers",
                ],
                "derived": ["battle_id", "battle_duration", "phase_sequence"],
                "unknown": ["module ownership and attacker", "cause of vehicle leave"],
                "unavailable_live": UNAVAILABLE_FIELDS,
            },
            "files": {
                "events": "events.jsonl",
                "events_csv": "events.csv",
                "raw": "raw.log",
                "raw_meta": "raw_meta.jsonl",
                "snapshots": "snapshots.jsonl",
                "modules": "modules.csv",
                "vehicles": "vehicles.csv",
                "diagnostics": "diagnostics.jsonl",
                "artifacts": "artifacts.json" if session.artifacts else None,
                "summary": "summary.json" if summary else None,
                "validation": "validation.json" if validation else None,
            },
            "validation_status": validation["status"] if validation else None,
        }


class Recorder:
    """Owns run-level files and all battle writers."""

    def __init__(
        self,
        base_dir: Path,
        *,
        install_info: dict[str, Any],
        source_log: Path | None,
        source_kind: str,
        settings: dict[str, Any] | None = None,
        local_offset: dict[str, Any] | None = None,
    ):
        self.base_dir = ensure_dir(base_dir)
        self.battles_dir = ensure_dir(self.base_dir / "battles")
        self.install_info = install_info
        self.source_log = source_log
        self.source_kind = source_kind
        self.settings = settings or {}
        self.local_offset = local_offset
        self.started_at = utc_now()
        self.writers: dict[str, BattleWriter] = {}
        self.closed_battles: list[str] = []
        self.lines_seen = 0
        self.events_written = 0
        self.errors = 0
        self.battle_count = 0
        self._diagnostics = (self.base_dir / "diagnostics.jsonl").open(
            "w", encoding="utf-8", newline="\n"
        )
        self._battles_index = (self.base_dir / "battles.jsonl").open(
            "w", encoding="utf-8", newline="\n"
        )
        self._idle_snapshots = (self.base_dir / "snapshots_idle.jsonl").open(
            "w", encoding="utf-8", newline="\n"
        )
        self._templates = None
        atomic_write_json(self.base_dir / "run.json", self._run_metadata())

    # ------------------------------------------------------------------ battles
    def new_session(self, line: ParsedLine, mode: str | None) -> BattleSession:
        created = line.occurred_at or line.delivered_at
        battle_id = self._allocate_id(created, mode)
        log_mtime = parse_iso(line.source.file_mtime) if line.source.file_mtime else utc_now()
        session = BattleSession(
            battle_id=battle_id,
            log_path=Path(line.source.path),
            log_mtime=log_mtime,
            created_at=created,
            received_at=line.delivered_at,
        )
        session.mode = mode
        session.phase = Phase.CREATED
        session.first_line_no = line.source.line_no
        session.first_byte_offset = line.source.byte_offset
        session.first_source_time = created
        session.last_line_no = line.source.line_no
        session.last_byte_offset = line.source.byte_offset
        session.last_source_time = created
        session.raw_line_count = 1
        writer = BattleWriter(self.battles_dir, session, self.install_info)
        self.writers[battle_id] = writer
        self.battle_count += 1
        self.diagnostic(
            "info",
            "battle_registered",
            battle_id=battle_id,
            created_at=iso_utc(created),
            mode=mode,
            log=str(line.source.path),
        )
        self.refresh_run()
        return session

    def write_raw(self, line: ParsedLine, session: BattleSession | None) -> None:
        self.lines_seen += 1
        if session is None:
            return
        writer = self.writers.get(session.battle_id)
        if writer is None:
            return
        pending = session.pending_mode_line
        if pending is not None:
            session.pending_mode_line = None
            writer.write_raw(pending)
        writer.write_raw(line)

    def write_event(self, event: TelemetryEvent) -> None:
        writer = self.writers.get(event.battle_id)
        if writer is None:
            self.diagnostic(
                "error",
                "event_without_writer",
                battle_id=event.battle_id,
                event_type=event.event_type,
            )
            self.errors += 1
            return
        writer.write_event(event)
        self.events_written += 1

    def write_snapshot(self, session: BattleSession, snapshot: dict[str, Any]) -> None:
        writer = self.writers.get(session.battle_id)
        if writer is None:
            return
        writer.write_snapshot(snapshot)

    def write_idle_snapshot(self, snapshot: dict[str, Any]) -> None:
        append_jsonl(self._idle_snapshots, snapshot)

    def battle_stats(self, session: BattleSession) -> dict[str, Any]:
        writer = self.writers.get(session.battle_id)
        if writer is None:
            return {}
        return {
            "counts": dict(sorted(writer.counts.items())),
            "event_count": writer.session.event_count,
            "raw_lines": writer.raw_count,
            "snapshots": writer.snapshot_count,
            "latency": latency_stats(writer.latencies),
        }

    def battle_diagnostic(self, session: BattleSession, level: str, kind: str, **fields: Any) -> None:
        writer = self.writers.get(session.battle_id)
        if writer is None:
            return
        writer.diagnostic(level, kind, **fields)

    def finalize_battle(
        self,
        session: BattleSession,
        *,
        artifacts: list[dict[str, Any]] | None = None,
        notes: Iterable[str] = (),
        reason: str | None = None,
    ) -> dict[str, Any]:
        writer = self.writers.get(session.battle_id)
        if writer is None:
            return {}
        summary = writer.finalize(artifacts=artifacts, notes=notes, reason=reason)
        append_jsonl(
            self._battles_index,
            {
                "battle_id": session.battle_id,
                "status": session.status,
                "close_reason": session.closed_reason,
                "created_at": iso_utc(session.created_at),
                "closed_at": iso_utc(session.closed_at) if session.closed_at else None,
                "mode": session.mode,
                "map": session.map,
                "self_vehicle_id": session.self_vehicle_id,
                "events": session.event_count,
                "snapshots": session.snapshot_count,
                "validation_status": summary.get("validation_status"),
                "directory": str(writer.dir),
            },
        )
        self.closed_battles.append(session.battle_id)
        self.diagnostic(
            "info",
            "battle_finalized",
            battle_id=session.battle_id,
            status=session.status,
            reason=session.closed_reason,
            validation=summary.get("validation_status"),
        )
        return summary

    # -------------------------------------------------------------------- run
    def set_local_offset(self, offset: dict[str, Any] | None) -> None:
        if offset:
            self.local_offset = offset

    def diagnostic(self, level: str, kind: str, **fields: Any) -> None:
        record = {
            "ts": iso_utc(utc_now()),
            "level": level,
            "kind": kind,
        }
        record.update(fields)
        append_jsonl(self._diagnostics, record)
        if level == "error":
            self.errors += 1

    def set_source_log(self, path: Path) -> None:
        """Track a rotated log and refresh the live run manifest."""
        self.source_log = path
        self.refresh_run()

    def refresh_run(self) -> None:
        """Rewrite run.json with current counters while the watcher is live."""
        atomic_write_json(self.base_dir / "run.json", self._run_metadata())

    def write_templates(self, payload: dict[str, Any]) -> None:
        atomic_write_json(self.base_dir / "templates.json", payload)

    def close(
        self,
        *,
        status: str = "finished",
        stats: dict[str, Any] | None = None,
        notes: Iterable[str] = (),
    ) -> None:
        for battle_id, writer in list(self.writers.items()):
            if not writer.finalized:
                writer.finalize(reason="recorder_closed")
                self.diagnostic(
                    "warning",
                    "battle_force_finalized",
                    battle_id=battle_id,
                )
        payload = self._run_metadata(status=status, stats=stats, notes=notes)
        atomic_write_json(self.base_dir / "run.json", payload)
        self._diagnostics.flush()
        try:
            os.fsync(self._diagnostics.fileno())
        except OSError:
            pass
        self._diagnostics.close()
        self._battles_index.close()
        self._idle_snapshots.close()

    # ---------------------------------------------------------------- helpers
    def _allocate_id(self, created_at: datetime, mode: str | None) -> str:
        stamp = created_at.strftime("%Y%m%dT%H%M%S") + f".{created_at.microsecond // 1000:03d}Z"
        base = f"{stamp}_{slug(mode or 'unknown', limit=24)}"
        candidate = base
        index = 2
        while (self.battles_dir / candidate).exists() or candidate in self.writers:
            candidate = f"{base}_{index}"
            index += 1
        return candidate

    def _run_metadata(
        self,
        *,
        status: str = "running",
        stats: dict[str, Any] | None = None,
        notes: Iterable[str] = (),
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "run_id": self.base_dir.name,
            "source_kind": self.source_kind,
            "status": status,
            "started_at": iso_utc(self.started_at),
            "updated_at": iso_utc(utc_now()),
            "source_log": str(self.source_log) if self.source_log else None,
            "install": self.install_info,
            "settings": self.settings,
            "local_time_offset": self.local_offset,
            "totals": {
                "lines_seen": self.lines_seen,
                "events_written": self.events_written,
                "battles_started": self.battle_count,
                "battles_closed": len(self.closed_battles),
                "errors": self.errors,
            },
            "capabilities": {
                "observed_live_fields": OBSERVED_LIVE_FIELDS,
                "unavailable_fields": UNAVAILABLE_FIELDS,
                "live_replay_fields": LIVE_REPLAY_FIELDS,
                "matrix": FIELDS,
            },
            "notes": list(notes),
        }
        if stats:
            payload["stats"] = stats
        return payload
