from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any

from .util import iso_utc


class Provenance(str, Enum):
    OBSERVED = "observed"
    DERIVED = "derived"
    ESTIMATED = "estimated"
    UNKNOWN = "unknown"
    UNAVAILABLE = "unavailable"


class Phase(str, Enum):
    IDLE = "idle"
    CREATED = "created"
    LOADING = "loading"
    LOADED = "loaded"
    ENDING = "ending"
    LEAVING = "leaving"
    UNLOADING = "unloading"
    UNLOADED = "unloaded"
    UNKNOWN = "unknown"


class Delivery(str, Enum):
    LIVE_TAIL = "live_tail"
    BACKFILL = "backfill"
    OFFLINE_SCAN = "offline_scan"


@dataclass(slots=True)
class SourceRef:
    kind: str
    path: str
    line_no: int | None = None
    byte_offset: int | None = None
    file_mtime: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "path": self.path,
            "line_no": self.line_no,
            "byte_offset": self.byte_offset,
            "file_mtime": self.file_mtime,
        }


@dataclass(slots=True)
class ParsedLine:
    raw: str
    source: SourceRef
    delivered_at: datetime
    delivery: Delivery
    occurred_at: datetime | None = None
    time_text: str | None = None
    level: str | None = None
    tag: str | None = None
    message: str | None = None
    date_inferred: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw": self.raw,
            "source": self.source.to_dict(),
            "delivered_at": iso_utc(self.delivered_at),
            "delivery": self.delivery.value,
            "occurred_at": iso_utc(self.occurred_at) if self.occurred_at else None,
            "time_text": self.time_text,
            "level": self.level,
            "tag": self.tag,
            "message": self.message,
            "date_inferred": self.date_inferred,
        }


@dataclass(slots=True)
class TelemetryEvent:
    battle_id: str
    event_type: str
    occurred_at: datetime
    received_at: datetime
    monotonic_ns: int
    source: SourceRef
    phase: Phase
    provenance: Provenance
    payload: dict[str, Any] = field(default_factory=dict)
    delivery: Delivery = Delivery.LIVE_TAIL
    ingest_delay_ms: float | None = None
    event_id: str = field(default_factory=lambda: uuid.uuid4().hex)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "battle_id": self.battle_id,
            "event_type": self.event_type,
            "occurred_at": iso_utc(self.occurred_at),
            "received_at": iso_utc(self.received_at),
            "ingest_delay_ms": self.ingest_delay_ms,
            "monotonic_ns": self.monotonic_ns,
            "phase": self.phase.value,
            "provenance": self.provenance.value,
            "delivery": self.delivery.value,
            "source": self.source.to_dict(),
            "payload": self.payload,
        }


@dataclass(slots=True)
class BattleSession:
    battle_id: str
    log_path: Path
    log_mtime: datetime
    created_at: datetime
    received_at: datetime
    phase: Phase = Phase.CREATED
    map: str | None = None
    mode: str | None = None
    self_vehicle_id: int | None = None
    team_id: int | None = None
    observer_mode: int | None = None
    started_at: datetime | None = None
    loaded_at: datetime | None = None
    wait_at: datetime | None = None
    replay_started_at: datetime | None = None
    replay_stopped_at: datetime | None = None
    leave_at: datetime | None = None
    unload_at: datetime | None = None
    unloaded_at: datetime | None = None
    closed_reason: str | None = None
    closed_at: datetime | None = None
    status: str = "open"
    first_line_no: int | None = None
    last_line_no: int | None = None
    first_byte_offset: int | None = None
    last_byte_offset: int | None = None
    first_source_time: datetime | None = None
    last_source_time: datetime | None = None
    pending_mode_line: ParsedLine | None = None
    raw_line_count: int = 0
    event_count: int = 0
    snapshot_count: int = 0
    modules: dict[str, dict[str, Any]] = field(default_factory=dict)
    self_left_world: bool = False
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    replay_path: str | None = None
    replay_meta: dict[str, Any] | None = None
    arena_unique_id: int | None = None
    battle_results: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def end_observed_at(self) -> datetime | None:
        candidates = [self.wait_at, self.replay_stopped_at, self.unloaded_at]
        present = [item for item in candidates if item is not None]
        return min(present) if present else None

    def duration_seconds(self) -> float | None:
        start = self.started_at or self.created_at
        end = self.end_observed_at()
        return (end - start).total_seconds() if end else None
