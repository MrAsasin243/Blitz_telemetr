"""Incremental parser for the live preliminary replay recording.

While a battle is open, the client appends packets to::

    <TanksBlitz>/replays/recording_<nick>.tbreplay/data.replay

The file is a growing raw stream (header + ``<IIF`` length/type/clock packets)
whose complete prefix matches the finalized ``.tbreplay`` archive. This module
reads only complete packets, remembers the absolute byte offset and packet
index, and exposes raw events plus a visibility-gated view for live output.

Visibility policy (``live_replay_recording`` provenance)
---------------------------------------------------------
The raw stream contains movement, turret and event packets for entities that
the player cannot currently see. Those bytes are not displayed, exported or
published outside confirmed visibility:

- the recording player's vehicle is always exposed;
- roster teammates are always exposed;
- roster enemies are exposed only at packet indices where the last
  ``visibility`` property event (packet order) is ``True``;
- non-roster movement entities (including the built-in camera entity) are
  excluded from vehicle output and only counted in diagnostics;
- enemy turret yaw, health snapshots, hits, kills and shots are gated the same
  way; hidden attackers/killers in otherwise visible HP/kill events are
  redacted to ``unknown`` rather than disclosed.

No interpolation is performed: every exposed point is an observed movement
frame. Enemy tracks are split into segments at visibility gaps so a display
never draws a line across an unobserved interval.
"""

from __future__ import annotations

import bisect
import csv
import json
import math
import os
import struct
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .util import atomic_write_json, iso_utc, utc_now

try:  # project-root package (standard library only)
    from blitz_replay.arena import RosterEntry
    from blitz_replay.battle import (
        ReplayBattle,
        VehicleState,
        _apply_kills,
        _attach_hits,
        _compute_distance,
        _compute_stats,
        _derive_damage,
        _fill_missing_hp,
        _first_last_seen,
        _merge_vehicles,
    )
    from blitz_replay.events import (
        GAME_ENTITY,
        UNKNOWN_ENTITY,
        BattleEnd,
        HealthSnapshot,
        HealthUpdate,
        Hit,
        Kill,
        KillConfirmation,
        Movement,
        ParsedEvents,
        ProjectilePoint,
        Impact,
        ScoreTick,
        Shot,
        TurretYaw,
        Visibility,
        parse_events,
    )
    from blitz_replay.export import (
        _write_damage,
        _write_hits,
        _write_kills,
        _write_movement,
        _write_players,
        _write_shots,
        _write_timeline,
        _write_turrets,
        _write_visibility,
        battle_to_dict,
    )
    from blitz_replay.stream import (
        MAGIC,
        PACKET_HEADER_SIZE,
        Packet,
        ReplayHeader,
        ReplayStreamError,
        parse_header,
    )
except ImportError:  # pragma: no cover - depends on launch directory
    _ROOT = Path(__file__).resolve().parent.parent
    if str(_ROOT) not in sys.path:
        sys.path.insert(0, str(_ROOT))
    from blitz_replay.arena import RosterEntry
    from blitz_replay.battle import (
        ReplayBattle,
        VehicleState,
        _apply_kills,
        _attach_hits,
        _compute_distance,
        _compute_stats,
        _derive_damage,
        _fill_missing_hp,
        _first_last_seen,
        _merge_vehicles,
    )
    from blitz_replay.events import (
        GAME_ENTITY,
        UNKNOWN_ENTITY,
        BattleEnd,
        HealthSnapshot,
        HealthUpdate,
        Hit,
        Kill,
        KillConfirmation,
        Movement,
        ParsedEvents,
        ProjectilePoint,
        Impact,
        ScoreTick,
        Shot,
        TurretYaw,
        Visibility,
        parse_events,
    )
    from blitz_replay.export import (
        _write_damage,
        _write_hits,
        _write_kills,
        _write_movement,
        _write_players,
        _write_shots,
        _write_timeline,
        _write_turrets,
        _write_visibility,
        battle_to_dict,
    )
    from blitz_replay.stream import (
        MAGIC,
        PACKET_HEADER_SIZE,
        Packet,
        ReplayHeader,
        ReplayStreamError,
        parse_header,
    )

LIVE_SCHEMA_VERSION = 1
LIVE_PROVENANCE = "live_replay_recording"
MAX_PARSE_ERRORS = 200
MAX_PACKET_BYTES = 16 * 1024 * 1024
DEFAULT_MAX_ACTIONS = 120
DEFAULT_MAX_SCORE_TICKS = 40

# Arena event types that carry only public configuration/score/roster data.
# Types 8 and 23 use unknown/generic payload semantics that cannot be tied
# safely to an exposed entity, so they are suppressed conservatively (counted
# in gating as arena_event_8 / arena_event_23).
_PUBLIC_ARENA_TYPES = {1, 3, 4, 12, 13, 18, 25}
# Types 5, 6, 7, 15, 16 and 17 carry an entity reference and are filtered
# entry-by-entry against the visibility gate below.
_ENTITY_GATED_ARENA_TYPES = {5, 6, 7, 15, 16, 17}

VISIBILITY_POLICY: dict[str, Any] = {
    "provenance": LIVE_PROVENANCE,
    "own_vehicle": "always_exposed",
    "allies": "always_exposed",
    "enemies": "exposed_only_inside_confirmed_visibility_true_intervals",
    "non_roster_entities": "excluded_from_vehicles_and_tracks",
    "enemy_events": (
        "shots require an exposed shooter; hits, kills and damage require "
        "exposed referenced vehicles; hidden attackers/killers are redacted "
        "to unknown or the event is suppressed"
    ),
    "raw_stream_note": (
        "Предварительная запись data.replay содержит кадры движения и события "
        "всех сущностей, включая скрытых противников. Сырой поток не выводится: "
        "координаты, башня, HP-снимки, выстрелы и действия противников "
        "публикуются только в подтверждённых интервалах Visibility=True; "
        "сущности вне ростера исключаются."
    ),
    "no_interpolation": True,
}


class LiveReplayError(RuntimeError):
    """Raised for invalid live replay operations."""


@dataclass(slots=True)
class LivePoll:
    """Result of one incremental poll of the recording file."""

    status: str = "missing"  # missing | waiting | live | error
    changed: bool = False
    reset: bool = False
    reset_reason: str | None = None
    missing: bool = False
    header_ready: bool = False
    new_packets: int = 0
    packet_count: int = 0
    bytes_read: int = 0
    bytes_consumed: int = 0
    size: int = 0
    tail_bytes: int = 0
    clock: float | None = None
    error: str | None = None


class LiveReplayParser:
    """Incremental reader/state for a growing ``data.replay`` file."""

    def __init__(
        self,
        path: Path | str,
        *,
        self_entity_id: int | None = None,
    ):
        self.path = Path(path)
        self.self_entity_id = int(self_entity_id) if self_entity_id is not None else None
        self.header: ReplayHeader | None = None
        self.offset = 0
        self.next_packet_index = 0
        self.last_clock: float | None = None
        self.last_error: str | None = None
        self.file_exists = False
        self.size = 0
        self.last_polled_at: datetime | None = None
        self.last_stat_mtime: datetime | None = None
        self.last_protocol_error: str | None = None
        self.generation = 0
        self.reset_count = 0
        self._identity: tuple[int, int] | None = None
        self._header_bytes = b""
        self._status = "missing"
        self._roster_events_seen = 0
        self.bytes_read_total = 0
        self._init_state()

    # ------------------------------------------------------------------ state
    def _init_state(self) -> None:
        self.movements: list[Movement] = []
        self.turret_yaws: list[TurretYaw] = []
        self.health: list[HealthUpdate] = []
        self.health_snapshots: list[HealthSnapshot] = []
        self.visibility: list[Visibility] = []
        self.visibility_by_entity: dict[int, list[tuple[int, float, bool]]] = {}
        self.hits: list[Hit] = []
        self.kills: list[Kill] = []
        self.kill_confirmations: list[KillConfirmation] = []
        self.score_ticks: list[ScoreTick] = []
        self.arena_events: list[Any] = []
        self.projectile_points: list[ProjectilePoint] = []
        self.impacts: list[Impact] = []
        self.entities_created: list[int] = []
        self.shots_by_projectile: dict[int, Shot] = {}
        self.shot_packets = 0
        self.duplicate_shots = 0
        self.battle_end: BattleEnd | None = None
        self.packet_type_counts: dict[int, int] = {}
        self.method_counts: dict[int, int] = {}
        self.parse_errors: list[str] = []
        self.parse_error_count = 0
        self.roster: dict[int, RosterEntry] = {}
        self.roster_entities: list[int] = []
        self.vehicle_entities: list[int] = []

    def reset(self, reason: str = "reset") -> None:
        """Drop parsed state and prepare to read the file from its header."""
        self.header = None
        self.offset = 0
        self.next_packet_index = 0
        self.last_clock = None
        self.last_error = None
        self.last_protocol_error = None
        self._identity = None
        self._header_bytes = b""
        self._status = "missing"
        self._init_state()
        self.generation += 1
        self.reset_count += 1
        self.bytes_read_total = 0

    @property
    def bytes_consumed(self) -> int:
        return self.offset if self.header is not None else 0

    @property
    def tail_bytes(self) -> int:
        if self.header is None or self.size <= self.offset:
            return 0
        return max(0, self.size - self.offset)

    @property
    def packet_count(self) -> int:
        return self.next_packet_index

    @property
    def shots(self) -> list[Shot]:
        return sorted(
            self.shots_by_projectile.values(),
            key=lambda shot: (shot.time, shot.packet_index),
        )

    # -------------------------------------------------------------- entity API
    @property
    def recorder_team(self) -> int | None:
        if self.self_entity_id is None:
            return None
        entry = self.roster.get(self.self_entity_id)
        return entry.team if entry is not None else None

    @property
    def recorder_account(self) -> int | None:
        if self.self_entity_id is None:
            return None
        entry = self.roster.get(self.self_entity_id)
        return entry.account_id if entry is not None else None

    @property
    def recorder_nickname(self) -> str | None:
        if self.self_entity_id is None:
            return None
        entry = self.roster.get(self.self_entity_id)
        return entry.nickname if entry is not None and entry.nickname else None

    def relation(self, entity: int | None) -> str:
        """Return ``self``, ``ally``, ``enemy``, ``roster_unknown`` or ``non_roster``."""
        if entity is None:
            return "unknown"
        if self.self_entity_id is not None and entity == self.self_entity_id:
            return "self"
        entry = self.roster.get(entity)
        if entry is None:
            if entity in (GAME_ENTITY, UNKNOWN_ENTITY):
                return "non_roster"
            return "non_roster"
        team = entry.team
        own_team = self.recorder_team
        if team is None or own_team is None:
            return "roster_unknown"
        return "ally" if team == own_team else "enemy"

    def visibility_at(self, entity: int, packet_index: int) -> bool | None:
        """Last visibility property value for ``entity`` at ``packet_index``."""
        timeline = self.visibility_by_entity.get(entity)
        if not timeline:
            return None
        position = bisect.bisect_right(
            timeline, (int(packet_index), float("inf"), True)
        ) - 1
        if position < 0:
            return None
        return timeline[position][2]

    def visibility_state(self, entity: int) -> str:
        """Current visibility state relative to the player's observation."""
        rel = self.relation(entity)
        if rel in ("self", "ally"):
            return "always"
        if rel == "non_roster":
            return "excluded"
        last_index = self.next_packet_index - 1
        if last_index < 0:
            return "unknown"
        value = self.visibility_at(entity, last_index)
        if value is True:
            return "visible"
        if value is False:
            return "hidden"
        return "unknown"

    def current_visible_start(self, entity: int) -> int | None:
        """Packet index of the visibility=True toggle for the current interval."""
        timeline = self.visibility_by_entity.get(entity)
        if not timeline:
            return None
        index, _time, visible = timeline[-1]
        return index if visible else None

    def is_entity_exposed(self, entity: int, packet_index: int) -> bool:
        """Whether state of ``entity`` may be exposed at ``packet_index``."""
        if entity == UNKNOWN_ENTITY:
            return False
        if self.self_entity_id is not None and entity == self.self_entity_id:
            return True
        if entity == GAME_ENTITY:
            return False
        entry = self.roster.get(entity)
        if entry is None:
            return False
        team = entry.team
        own_team = self.recorder_team
        if team is not None and own_team is not None and team == own_team:
            return True
        return self.visibility_at(entity, packet_index) is True

    def suppression_reason(self, entity: int) -> str | None:
        if entity == UNKNOWN_ENTITY:
            return "unattributed"
        if self.self_entity_id is not None and entity == self.self_entity_id:
            return None
        if entity == GAME_ENTITY:
            return "camera"
        entry = self.roster.get(entity)
        if entry is None:
            return "non_roster"
        team = entry.team
        own_team = self.recorder_team
        if team is not None and own_team is not None and team == own_team:
            return None
        return "hidden_enemy"

    def entity_name(self, entity: int | None) -> str:
        if entity is None:
            return ""
        if entity == GAME_ENTITY:
            return "GAME"
        if entity == UNKNOWN_ENTITY:
            return "UNKNOWN"
        entry = self.roster.get(entity)
        if entry is not None and entry.nickname:
            return entry.nickname
        return f"#{entity}"

    def roster_entries(self) -> dict[int, RosterEntry]:
        return dict(self.roster)

    def diagnostic_summary(self) -> dict[str, Any]:
        non_roster: dict[str, int] = {}
        for movement in self.movements:
            reason = self.suppression_reason(movement.entity)
            if reason in ("non_roster", "camera"):
                key = str(movement.entity)
                non_roster[key] = non_roster.get(key, 0) + 1
        return {
            "path": str(self.path),
            "exists": self.file_exists,
            "size": self.size,
            "bytes_consumed": self.bytes_consumed,
            "tail_bytes": self.tail_bytes,
            "packet_count": self.packet_count,
            "clock": self.last_clock,
            "generation": self.generation,
            "reset_count": self.reset_count,
            "parse_errors": self.parse_error_count,
            "excluded_non_roster_movement_frames": non_roster,
            "shot_packets": self.shot_packets,
            "duplicate_shots": self.duplicate_shots,
        }

    # -------------------------------------------------------------------- poll
    def poll(self) -> LivePoll:
        """Read newly appended complete packets; handles rotation/truncation."""
        self.last_polled_at = utc_now()
        try:
            stat = self.path.stat()
        except OSError:
            self.file_exists = False
            self.last_error = "файл записи не найден"
            return LivePoll(
                status="missing" if self.header is None else "stale",
                missing=True,
                header_ready=self.header is not None,
                packet_count=self.packet_count,
                bytes_consumed=self.bytes_consumed,
                size=0,
                tail_bytes=0,
                clock=self.last_clock,
                error=self.last_error,
            )

        self.file_exists = True
        self.last_error = None
        size = stat.st_size
        self.size = size
        self.last_stat_mtime = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
        identity = (
            int(getattr(stat, "st_dev", 0) or 0),
            int(getattr(stat, "st_ino", 0) or 0),
        )
        poll = LivePoll(size=size)
        reset_reason: str | None = None
        if self.header is not None:
            if self._identity is not None and identity != self._identity and any(identity):
                reset_reason = "file_identity_changed"
            elif size < self.offset:
                reset_reason = "file_truncated"
            elif size >= self.header.packet_start:
                try:
                    with self.path.open("rb") as handle:
                        head = handle.read(self.header.packet_start)
                except OSError:
                    head = self._header_bytes
                if head != self._header_bytes:
                    reset_reason = "header_changed"
        if reset_reason is not None:
            self.reset(reset_reason)
            poll.reset = True
            poll.reset_reason = reset_reason
            poll.changed = True

        if self.header is None:
            if size < PACKET_HEADER_SIZE:
                poll.status = "waiting" if size >= 0 else "missing"
                poll.header_ready = False
                poll.bytes_consumed = 0
                poll.error = self.last_error
                return poll
            try:
                with self.path.open("rb") as handle:
                    head = handle.read(4096)
            except OSError as exc:
                self.last_error = f"не удалось открыть файл записи: {exc}"
                poll.status = "error"
                poll.error = self.last_error
                return poll
            magic = struct.unpack_from("<I", head, 0)[0] if len(head) >= 4 else 0
            if magic != MAGIC:
                self.last_error = f"неверная сигнатура data.replay: 0x{magic:08x}"
                poll.status = "error"
                poll.error = self.last_error
                return poll
            try:
                header = parse_header(head)
            except ReplayStreamError as exc:
                if size < 256:
                    poll.status = "waiting"
                    poll.header_ready = False
                    return poll
                self.last_error = f"не разобран заголовок data.replay: {exc}"
                poll.status = "error"
                poll.error = self.last_error
                return poll
            self.header = header
            self._header_bytes = head[: header.packet_start]
            self._identity = identity
            self.offset = header.packet_start
            self.last_error = None
            poll.changed = True

        if size <= self.offset:
            poll.status = "live"
            poll.header_ready = True
            poll.bytes_consumed = self.bytes_consumed
            poll.packet_count = self.packet_count
            poll.tail_bytes = self.tail_bytes
            poll.clock = self.last_clock
            poll.changed = poll.changed or poll.reset
            poll.new_packets = 0
            self._status = poll.status
            return poll

        try:
            with self.path.open("rb") as handle:
                handle.seek(self.offset)
                data = handle.read(size - self.offset)
        except OSError as exc:
            self.last_error = f"не удалось прочитать файл записи: {exc}"
            poll.status = "error"
            poll.error = self.last_error
            return poll
        poll.bytes_read = len(data)
        self.bytes_read_total += len(data)

        packets, end_offset, next_index, protocol_error = self._parse_complete_packets(
            data, self.offset
        )
        if protocol_error:
            self.last_protocol_error = protocol_error
            self.last_error = protocol_error
        if packets:
            self._merge_batch(packets)
            self.offset = end_offset
            self.next_packet_index = next_index
            self.last_clock = packets[-1].clock
            poll.changed = True
            poll.new_packets = len(packets)
        elif protocol_error:
            pass
        # else: only an incomplete trailing packet; keep offset at packet start.

        self.file_exists = True
        poll.header_ready = True
        poll.packet_count = self.packet_count
        poll.bytes_consumed = self.bytes_consumed
        poll.tail_bytes = self.tail_bytes
        poll.clock = self.last_clock
        if protocol_error:
            poll.status = "error"
            poll.error = protocol_error
        else:
            poll.status = "live"
            self.last_error = None
            poll.error = None
        self._status = poll.status
        return poll

    def _parse_complete_packets(
        self, data: bytes, base_offset: int
    ) -> tuple[list[Packet], int, int, str | None]:
        packets: list[Packet] = []
        position = 0
        size = len(data)
        index = self.next_packet_index
        while position < size:
            if position + PACKET_HEADER_SIZE > size:
                break
            length, packet_type, clock = struct.unpack_from("<IIf", data, position)
            if length > MAX_PACKET_BYTES:
                return (
                    packets,
                    base_offset + position,
                    index,
                    f"пакет #{index}: заявленная длина {length} байт превышает предел",
                )
            body_start = position + PACKET_HEADER_SIZE
            body_end = body_start + length
            if body_end > size:
                break
            packets.append(
                Packet(
                    index=index,
                    offset=base_offset + position,
                    length=length,
                    type=packet_type,
                    clock=clock,
                    payload=data[body_start:body_end],
                )
            )
            index += 1
            position = body_end
        return packets, base_offset + position, index, None

    def _merge_batch(self, packets: list[Packet]) -> None:
        events = parse_events(packets)
        self.movements.extend(events.movements)
        self.turret_yaws.extend(events.turret_yaws)
        self.health.extend(events.health)
        self.health_snapshots.extend(events.health_snapshots)
        self.visibility.extend(events.visibility)
        for visibility in events.visibility:
            self.visibility_by_entity.setdefault(visibility.entity, []).append(
                (visibility.packet_index, visibility.time, visibility.visible)
            )
        self.hits.extend(events.hits)
        self.kills.extend(events.kills)
        self.kill_confirmations.extend(events.kill_confirmations)
        self.score_ticks.extend(events.score_ticks)
        self.arena_events.extend(events.arena_events)
        self.projectile_points.extend(events.projectile_points)
        self.impacts.extend(events.impacts)
        self.entities_created.extend(events.entities_created)
        self.shot_packets += events.shot_packets
        self.duplicate_shots += events.duplicate_shots
        for shot in events.shots:
            existing = self.shots_by_projectile.get(shot.projectile)
            if existing is None:
                self.shots_by_projectile[shot.projectile] = shot
                continue
            self.duplicate_shots += 1
            if existing.shooter == UNKNOWN_ENTITY and shot.shooter != UNKNOWN_ENTITY:
                self.shots_by_projectile[shot.projectile] = shot
        if events.battle_end is not None:
            self.battle_end = events.battle_end
        for packet_type, count in events.packet_type_counts.items():
            self.packet_type_counts[packet_type] = (
                self.packet_type_counts.get(packet_type, 0) + count
            )
        for method, count in events.method_counts.items():
            self.method_counts[method] = self.method_counts.get(method, 0) + count
        if events.parse_errors:
            self.parse_error_count += len(events.parse_errors)
            room = MAX_PARSE_ERRORS - len(self.parse_errors)
            if room > 0:
                self.parse_errors.extend(events.parse_errors[:room])
        for arena_event in events.arena_events:
            if arena_event.event_type == 1:
                for player in arena_event.data.get("players", []):
                    entity_id = player.get("entity_id")
                    if entity_id is None:
                        continue
                    self.roster[entity_id] = RosterEntry(
                        entity_id=entity_id,
                        nickname=player.get("nickname") or "",
                        team=player.get("team"),
                        account_id=player.get("account_id"),
                    )
                    if entity_id not in self.roster_entities:
                        self.roster_entities.append(entity_id)
            elif arena_event.event_type == 4:
                entities = arena_event.data.get("vehicle_entities")
                if isinstance(entities, list):
                    self.vehicle_entities = [int(item) for item in entities]


# ============================================================================
# Gated view computation
# ============================================================================


@dataclass(slots=True)
class GatedReplay:
    roster: dict[int, RosterEntry]
    events: ParsedEvents
    vehicles: dict[int, VehicleState]
    damage_events: list[Any]
    warnings: list[str]
    gating: dict[str, Any]
    validation: dict[str, Any]
    battle: ReplayBattle
    time_alignment: dict[str, Any]
    exposed_by_entity: dict[int, list[Movement]] = field(default_factory=dict)
    track_segments: dict[int, list[list[list[float]]]] = field(default_factory=dict)
    track_bounds: dict[str, float] | None = None


def build_time_alignment(origin: datetime | str | None) -> dict[str, Any]:
    """Align the recording clock with wall time using the log start marker."""
    origin_dt: datetime | None = None
    if isinstance(origin, datetime):
        origin_dt = origin
    elif isinstance(origin, str) and origin:
        try:
            origin_dt = datetime.fromisoformat(origin.replace("Z", "+00:00"))
        except ValueError:
            origin_dt = None
    if origin_dt is None:
        return {
            "method": "unavailable",
            "origin_at": None,
            "origin_epoch": None,
            "provenance": "unavailable",
            "note": (
                "В логе нет отметки ReplayRecorder::StartRecording; время "
                "событий показано только по шкале записи реплея."
            ),
        }
    if origin_dt.tzinfo is None:
        origin_dt = origin_dt.replace(tzinfo=timezone.utc)
    epoch = origin_dt.timestamp()
    return {
        "method": "live_log_replay_recording_started",
        "origin_at": iso_utc(origin_dt),
        "origin_epoch": round(epoch, 3),
        "provenance": "derived",
        "note": (
            "Шкала записи реплея сопоставлена с отметкой "
            "ReplayRecorder::StartRecording в логе (derived)."
        ),
    }


def _iso_from_origin(origin_epoch: float | None, replay_time: float) -> str | None:
    if origin_epoch is None:
        return None
    try:
        return iso_utc(
            datetime.fromtimestamp(origin_epoch + float(replay_time), tz=timezone.utc)
        )
    except (OverflowError, OSError, ValueError):
        return None


def _refs_exposed(
    parser: LiveReplayParser,
    packet_index: int,
    refs: list[int | None],
    *,
    allow_unknown: bool,
    allow_none: bool,
) -> bool:
    for entity in refs:
        if entity is None:
            if allow_none:
                continue
            return False
        if entity == UNKNOWN_ENTITY:
            if allow_unknown:
                continue
            return False
        if not parser.is_entity_exposed(int(entity), packet_index):
            return False
    return True


def _gate_counter() -> dict[str, int]:
    return {"total": 0, "included": 0, "suppressed": 0}


def _bump(counter: dict[str, int], included: bool) -> None:
    counter["total"] += 1
    if included:
        counter["included"] += 1
    else:
        counter["suppressed"] += 1


def compute_gated_replay(
    parser: LiveReplayParser,
    *,
    map_name: str | None = None,
    mode: str | None = None,
    recorder_hint: str | None = None,
) -> GatedReplay:
    """Build a visibility-gated replay view without interpolating anything."""
    roster = dict(parser.roster)
    events = ParsedEvents()
    gating: dict[str, Any] = {
        "counter_version": 1,
        "movements": _gate_counter(),
        "turret_yaws": _gate_counter(),
        "health_updates": _gate_counter(),
        "health_snapshots": _gate_counter(),
        "visibility_events": _gate_counter(),
        "shots": _gate_counter(),
        "hits": _gate_counter(),
        "kills": _gate_counter(),
        "arena_events": _gate_counter(),
        "suppressed_by_reason": {},
        "redacted": {
            "health_attackers": 0,
            "kill_actors": 0,
        },
        "excluded_non_roster_entities": {},
    }
    reasons: dict[str, int] = gating["suppressed_by_reason"]

    def bump_reason(reason: str | None, count: int = 1) -> None:
        if reason:
            reasons[reason] = reasons.get(reason, 0) + count

    # --- movement frames / tracks -----------------------------------------
    exposed_by_entity: dict[int, list[Movement]] = {}
    segments: dict[int, list[list[list[float]]]] = {}
    open_segment: dict[int, list[list[float]] | None] = {}
    target_entities = set(roster.keys())
    if parser.self_entity_id is not None:
        target_entities.add(parser.self_entity_id)
    bounds = {"min_x": math.inf, "max_x": -math.inf, "min_y": math.inf, "max_y": -math.inf, "min_z": math.inf, "max_z": -math.inf}
    for movement in parser.movements:
        exposed = parser.is_entity_exposed(movement.entity, movement.packet_index)
        _bump(gating["movements"], exposed)
        if exposed:
            events.movements.append(movement)
            exposed_by_entity.setdefault(movement.entity, []).append(movement)
            if movement.entity in target_entities:
                segment = open_segment.get(movement.entity)
                if segment is None:
                    segment = []
                    segments.setdefault(movement.entity, []).append(segment)
                    open_segment[movement.entity] = segment
                segment.append(
                    [
                        round(movement.time, 3),
                        round(movement.x, 3),
                        round(movement.y, 3),
                        round(movement.z, 3),
                    ]
                )
                if movement.entity != GAME_ENTITY:
                    bounds["min_x"] = min(bounds["min_x"], movement.x)
                    bounds["max_x"] = max(bounds["max_x"], movement.x)
                    bounds["min_y"] = min(bounds["min_y"], movement.y)
                    bounds["max_y"] = max(bounds["max_y"], movement.y)
                    bounds["min_z"] = min(bounds["min_z"], movement.z)
                    bounds["max_z"] = max(bounds["max_z"], movement.z)
        else:
            reason = parser.suppression_reason(movement.entity)
            bump_reason(reason)
            if reason in ("non_roster", "camera"):
                key = str(movement.entity)
                excluded = gating["excluded_non_roster_entities"]
                excluded[key] = excluded.get(key, 0) + 1
            if movement.entity in target_entities:
                open_segment[movement.entity] = None
    track_bounds: dict[str, float] | None = None
    if bounds["min_x"] != math.inf:
        track_bounds = {key: round(value, 3) for key, value in bounds.items()}

    # --- visibility property events (roster entities only) -----------------
    for visibility in parser.visibility:
        included = visibility.entity in roster
        _bump(gating["visibility_events"], included)
        if included:
            events.visibility.append(visibility)
        else:
            bump_reason(parser.suppression_reason(visibility.entity))

    # --- turret yaw ---------------------------------------------------------
    for turret in parser.turret_yaws:
        exposed = parser.is_entity_exposed(turret.entity, turret.packet_index)
        _bump(gating["turret_yaws"], exposed)
        if exposed:
            events.turret_yaws.append(turret)
        else:
            bump_reason(parser.suppression_reason(turret.entity))

    # --- health updates / snapshots ----------------------------------------
    redacted_health_keys: set[tuple[int, int]] = set()
    for update in parser.health:
        exposed = parser.is_entity_exposed(update.entity, update.packet_index)
        _bump(gating["health_updates"], exposed)
        if not exposed:
            bump_reason(parser.suppression_reason(update.entity))
            continue
        attacker = update.attacker
        if (
            attacker != UNKNOWN_ENTITY
            and not parser.is_entity_exposed(attacker, update.packet_index)
        ):
            attacker = UNKNOWN_ENTITY
            gating["redacted"]["health_attackers"] += 1
            redacted_health_keys.add((update.packet_index, update.entity))
        events.health.append(
            HealthUpdate(
                time=update.time,
                packet_index=update.packet_index,
                entity=update.entity,
                hp=update.hp,
                attacker=attacker,
                flags=update.flags,
            )
        )
    for snapshot in parser.health_snapshots:
        exposed = parser.is_entity_exposed(snapshot.entity, snapshot.packet_index)
        _bump(gating["health_snapshots"], exposed)
        if exposed:
            events.health_snapshots.append(snapshot)
        else:
            bump_reason(parser.suppression_reason(snapshot.entity))

    # --- shots --------------------------------------------------------------
    for shot in parser.shots:
        included = _refs_exposed(
            parser,
            shot.packet_index,
            [shot.shooter],
            allow_unknown=False,
            allow_none=False,
        )
        _bump(gating["shots"], included)
        if included:
            events.shots.append(shot)
        else:
            bump_reason(
                "unattributed"
                if shot.shooter == UNKNOWN_ENTITY
                else parser.suppression_reason(shot.shooter)
            )

    # --- hits ---------------------------------------------------------------
    for hit in parser.hits:
        included = _refs_exposed(
            parser,
            hit.packet_index,
            [hit.shooter, hit.victim],
            allow_unknown=True,
            allow_none=False,
        )
        _bump(gating["hits"], included)
        if included:
            events.hits.append(hit)
        else:
            bump_reason(
                parser.suppression_reason(hit.victim)
                if not parser.is_entity_exposed(hit.victim, hit.packet_index)
                else parser.suppression_reason(hit.shooter)
            )

    # --- arena events -------------------------------------------------------
    for arena_event in parser.arena_events:
        event_type = arena_event.event_type
        data = arena_event.data if isinstance(arena_event.data, dict) else {}
        included = True
        replacement: Any = arena_event
        suppressed_reason: str | None = None
        if event_type in _PUBLIC_ARENA_TYPES:
            included = True
        elif event_type == 5:
            confirmations: list[dict[str, Any]] = []
            for confirmation in data.get("confirmations", []):
                player = confirmation.get("player")
                if player is not None and parser.is_entity_exposed(
                    int(player), arena_event.packet_index
                ):
                    confirmations.append(confirmation)
            included = bool(confirmations)
            if included:
                replacement = _replace_arena_data(
                    arena_event, {"confirmations": confirmations}
                )
        elif event_type == 6:
            victim = data.get("victim")
            killer = data.get("killer")
            assistant = data.get("assistant")
            included = victim is not None and parser.is_entity_exposed(
                int(victim), arena_event.packet_index
            )
            redacted = False
            new_data = dict(data)
            if included and killer is not None and not parser.is_entity_exposed(
                int(killer), arena_event.packet_index
            ):
                new_data["killer"] = None
                redacted = True
            if included and assistant is not None and not parser.is_entity_exposed(
                int(assistant), arena_event.packet_index
            ):
                new_data["assistant"] = None
                redacted = True
            if redacted:
                gating["redacted"]["kill_actors"] += 1
                replacement = _replace_arena_data(arena_event, new_data)
        elif event_type == 7:
            player = data.get("player")
            included = player is not None and parser.is_entity_exposed(
                int(player), arena_event.packet_index
            )
        elif event_type == 15:
            metrics = [
                metric
                for metric in data.get("metrics", [])
                if metric.get("player") is not None
                and parser.is_entity_exposed(
                    int(metric["player"]), arena_event.packet_index
                )
            ]
            included = bool(metrics)
            if included:
                replacement = _replace_arena_data(arena_event, {"metrics": metrics})
        elif event_type == 16:
            # player_status: generic protobuf dict under payload_field, e.g.
            # {15: {1: entity_id, 2: 1, 3: 1}}. Expose only when that player
            # entity is exposed; suppress the whole event if unrecognised.
            inner: dict[Any, Any] | None = None
            if isinstance(data, dict):
                candidate = (
                    data.get(arena_event.payload_field)
                    if arena_event.payload_field is not None
                    else None
                )
                if isinstance(candidate, dict):
                    inner = candidate
                else:
                    for value in data.values():
                        if isinstance(value, dict) and (
                            1 in value or "1" in value
                        ):
                            inner = value
                            break
            player = None
            if inner is not None:
                player = inner.get(1, inner.get("1"))
            included = player is not None and parser.is_entity_exposed(
                int(player), arena_event.packet_index
            )
            if not included and player is not None:
                suppressed_reason = parser.suppression_reason(int(player))
        elif event_type == 17:
            entries = [
                entry
                for entry in data.get("entries", [])
                if entry.get("player") is None
                or parser.is_entity_exposed(
                    int(entry["player"]), arena_event.packet_index
                )
            ]
            included = bool(entries)
            if included:
                replacement = _replace_arena_data(arena_event, {"entries": entries})
        else:
            included = False
        _bump(gating["arena_events"], included)
        if included:
            events.arena_events.append(replacement)
            if event_type == 5:
                for confirmation in replacement.data.get("confirmations", []):
                    events.kill_confirmations.append(
                        KillConfirmation(
                            time=arena_event.time,
                            packet_index=arena_event.packet_index,
                            player=confirmation["player"],
                            count=confirmation["count"],
                        )
                    )
            elif event_type == 13:
                events.score_ticks.append(
                    ScoreTick(
                        time=arena_event.time,
                        packet_index=arena_event.packet_index,
                        team=data.get("team"),
                        points=data.get("points"),
                    )
                )
        else:
            bump_reason(suppressed_reason or f"arena_event_{event_type}")

    # --- kills (from arena type 6, redacted consistently) ------------------
    for arena_event in events.arena_events:
        if arena_event.event_type != 6:
            continue
        data = arena_event.data
        victim = data.get("victim")
        if victim is None:
            continue
        events.kills.append(
            Kill(
                time=arena_event.time,
                packet_index=arena_event.packet_index,
                victim=victim,
                killer=data.get("killer"),
                assistant=data.get("assistant"),
                extra=dict(data.get("extra", {})),
            )
        )
    for kill in parser.kills:
        # A raw kill whose arena event was dropped is counted here; kills that
        # produced a gated/redacted event are already appended above.
        if any(
            item.packet_index == kill.packet_index and item.victim == kill.victim
            for item in events.kills
        ):
            _bump(gating["kills"], True)
        else:
            _bump(gating["kills"], False)
            bump_reason(parser.suppression_reason(kill.victim))

    # --- battle end / diagnostics ------------------------------------------
    events.battle_end = parser.battle_end
    events.shot_packets = parser.shot_packets
    events.duplicate_shots = parser.duplicate_shots
    events.packet_type_counts.update(parser.packet_type_counts)
    events.method_counts.update(parser.method_counts)
    events.parse_errors = list(parser.parse_errors)

    # --- derived vehicles, damage, stats -----------------------------------
    recorder_hint = recorder_hint or parser.recorder_nickname
    warnings: list[str] = []
    derived_roster = dict(roster)
    if parser.self_entity_id is not None and parser.self_entity_id not in derived_roster:
        derived_roster[parser.self_entity_id] = RosterEntry(
            entity_id=parser.self_entity_id,
            nickname=recorder_hint or "",
            team=parser.recorder_team,
            account_id=parser.recorder_account,
        )
    vehicles = _merge_vehicles(None, derived_roster)
    if parser.self_entity_id is not None:
        state = vehicles.get(parser.self_entity_id)
        if state is not None and not state.nickname and recorder_hint:
            state.nickname = recorder_hint
    _first_last_seen(events, vehicles)
    _fill_missing_hp(events, vehicles, warnings)
    damage_events = _derive_damage(events, vehicles, warnings)
    for damage in damage_events:
        if (damage.packet_index, damage.victim) in redacted_health_keys:
            damage.note = (
                (damage.note + "; " if damage.note else "")
                + "атакующий вне подтверждённой видимости: скрыт (redacted)"
            )
    _attach_hits(damage_events, events.hits)
    _apply_kills(events, vehicles, damage_events, warnings)
    _compute_stats(events, vehicles, damage_events)
    _compute_distance(events, vehicles)
    warnings = [
        item.replace(
            "battle_results.dat отсутствует: начальное HP оценено по снимкам",
            "live-запись без battle_results: начальное HP оценено по видимым снимкам",
        )
        for item in warnings
    ]

    # --- battle object (decoded-replay-compatible) -------------------------
    header = parser.header
    if header is None:
        raise LiveReplayError("заголовок data.replay ещё не разобран")
    duration = (
        parser.battle_end.time
        if parser.battle_end is not None
        else (parser.last_clock if parser.last_clock is not None else 0.0)
    )
    meta: dict[str, Any] = {
        "source": LIVE_PROVENANCE,
        "mapName": map_name,
        "mode": mode,
        "playerName": parser.recorder_nickname or recorder_hint,
        "playerVehicleName": None,
        "battleStartTime": None,
        "battleDuration": duration,
        "battleDuration_provenance": "derived_from_live_recording_clock",
        "arenaUniqueId": None,
        "provenance": LIVE_PROVENANCE,
        "note": (
            "Предварительная live-запись data.replay: метаданные архива "
            "финализированного реплея (battle_results, mapName из архива) "
            "недоступны; карта и режим взяты из игрового лога, если известны."
        ),
    }
    recorder_account = parser.recorder_account
    if recorder_account is None:
        recorder_account = -1
    recorder_team = parser.recorder_team
    validation = _build_live_validation(
        vehicles=vehicles,
        events=events,
        damage_events=damage_events,
        gating=gating,
        parser=parser,
    )
    battle = ReplayBattle(
        path=parser.path,
        meta=meta,
        header=header,
        results=None,
        roster=derived_roster,
        vehicles=vehicles,
        events=events,
        damage_events=sorted(
            damage_events, key=lambda event: (event.time, event.packet_index)
        ),
        packet_count=parser.packet_count,
        recorder_account=recorder_account,
        recorder_team=recorder_team,
        warnings=warnings,
        validation=validation,
    )
    return GatedReplay(
        roster=derived_roster,
        events=events,
        vehicles=vehicles,
        damage_events=battle.damage_events,
        warnings=warnings,
        gating=gating,
        validation=validation,
        battle=battle,
        time_alignment={"method": "unavailable", "origin_at": None, "origin_epoch": None, "provenance": "unavailable"},
        exposed_by_entity=exposed_by_entity,
        track_segments=segments,
        track_bounds=track_bounds,
    )


def _replace_arena_data(arena_event: Any, data: dict[str, Any]) -> Any:
    from blitz_replay.arena import ArenaEvent

    return ArenaEvent(
        time=arena_event.time,
        packet_index=arena_event.packet_index,
        event_type=arena_event.event_type,
        kind=arena_event.kind,
        payload_field=arena_event.payload_field,
        data=data,
        # Drop the original protobuf bytes: redacted kill actors must not
        # remain recoverable from the raw body kept on the object.
        raw_body=b"",
    )


def _build_live_validation(
    *,
    vehicles: dict[int, VehicleState],
    events: ParsedEvents,
    damage_events: list[Any],
    gating: dict[str, Any],
    parser: LiveReplayParser,
) -> dict[str, Any]:
    per_vehicle: list[dict[str, Any]] = []
    for state in sorted(
        vehicles.values(),
        key=lambda item: ((item.team or 0), item.nickname.lower(), item.entity_id),
    ):
        per_vehicle.append(
            {
                "entity_id": state.entity_id,
                "nickname": state.nickname,
                "team": state.team,
                "damage_dealt_replay": state.damage_dealt,
                "damage_received_replay": state.damage_received,
                "self_damage_replay": state.self_damage,
                "shots_replay": state.shots,
                "hits_replay": state.hits,
                "penetrations_replay": state.penetrations,
                "movement_frames_exposed": len(
                    [m for m in events.movements if m.entity == state.entity_id]
                ),
            }
        )
    return {
        "results_available": False,
        "live_gating": gating,
        "vehicles": len(vehicles),
        "damage_dealt_replay": sum(state.damage_dealt for state in vehicles.values()),
        "damage_received_replay": sum(
            state.damage_received for state in vehicles.values()
        ),
        "self_damage_total": sum(state.self_damage for state in vehicles.values()),
        "kills": len(events.kills),
        "kills_confirmed": sum(state.kills_confirmed for state in vehicles.values()),
        "shots_replay": len(events.shots),
        "shot_packets": parser.shot_packets,
        "duplicate_shots": parser.duplicate_shots,
        "hits_replay": len(events.hits),
        "penetrations_replay": sum(
            state.penetrations for state in vehicles.values()
        ),
        "movement_frames": len(events.movements),
        "health_frames": len(events.health),
        "per_vehicle": per_vehicle,
        "damage_events": len(damage_events),
    }


# ============================================================================
# Live dashboard payload
# ============================================================================


def _relation_label(relation: str) -> str:
    return {
        "self": "вы",
        "ally": "союзник",
        "enemy": "противник",
        "roster_unknown": "ростер (команда unknown)",
        "non_roster": "вне ростера",
        "unknown": "неизвестно",
    }.get(relation, relation)


def _latest_exposed_frame(
    parser: LiveReplayParser,
    gated: GatedReplay,
    entity: int,
) -> Movement | None:
    frames = gated.exposed_by_entity.get(entity)
    if not frames:
        return None
    frame = frames[-1]
    relation = parser.relation(entity)
    if relation in ("self", "ally"):
        return frame
    start = parser.current_visible_start(entity)
    if start is None or frame.packet_index < start:
        return None
    return frame


def _latest_exposed_turret(
    parser: LiveReplayParser,
    gated: GatedReplay,
    entity: int,
) -> TurretYaw | None:
    last: TurretYaw | None = None
    for turret in reversed(gated.events.turret_yaws):
        if turret.entity == entity:
            last = turret
            break
    if last is None:
        return None
    relation = parser.relation(entity)
    if relation in ("self", "ally"):
        return last
    start = parser.current_visible_start(entity)
    if start is None or last.packet_index < start:
        return None
    return last


def build_live_payload(
    parser: LiveReplayParser,
    *,
    battle_id: str,
    map_name: str | None = None,
    mode: str | None = None,
    origin: datetime | str | None = None,
    gated: GatedReplay | None = None,
    artifact_dir: str | Path | None = None,
    recent_actions: int = DEFAULT_MAX_ACTIONS,
    file_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the all-vehicle live payload for the dashboard and live_state.json."""
    if gated is None:
        gated = compute_gated_replay(parser, map_name=map_name, mode=mode)
    alignment = build_time_alignment(origin)
    gated.time_alignment = alignment
    origin_epoch = alignment.get("origin_epoch")
    if origin_epoch is not None:
        origin_epoch = float(origin_epoch)
    battle = gated.battle
    gating = gated.gating

    entities: list[int] = []
    if parser.self_entity_id is not None:
        entities.append(parser.self_entity_id)
    for entity in sorted(gated.roster.keys()):
        if entity not in entities:
            entities.append(entity)

    def sort_key(entity: int) -> tuple[int, str, int]:
        relation_order = {"self": 0, "ally": 1, "enemy": 2}.get(
            parser.relation(entity), 3
        )
        entry = gated.roster.get(entity)
        nickname = (entry.nickname if entry else "") or battle.name_of(entity)
        return (relation_order, nickname.lower(), entity)

    entities.sort(key=sort_key)

    vehicles_payload: list[dict[str, Any]] = []
    tracks_payload: dict[str, Any] = {}
    total_track_points = 0
    for entity in entities:
        entry = gated.roster.get(entity)
        relation = parser.relation(entity)
        state = gated.vehicles.get(entity)
        visibility = parser.visibility_state(entity)
        exposed_now = bool(
            parser.packet_count > 0
            and parser.is_entity_exposed(entity, parser.packet_count - 1)
        ) or relation in ("self", "ally")
        nickname = (entry.nickname if entry else "") or battle.name_of(entity)
        position: dict[str, Any] | None = None
        turret_payload: dict[str, Any] | None = None
        hp_payload: dict[str, Any] | None = None
        frame_count = len(gated.exposed_by_entity.get(entity, []))
        first_time = None
        last_time = None
        if exposed_now:
            frame = _latest_exposed_frame(parser, gated, entity)
            if frame is not None:
                first_frames = gated.exposed_by_entity.get(entity) or []
                if first_frames:
                    first_time = round(first_frames[0].time, 3)
                    last_time = round(first_frames[-1].time, 3)
                position = {
                    "time": round(frame.time, 3),
                    "packet_index": frame.packet_index,
                    "x": round(frame.x, 3),
                    "y": round(frame.y, 3),
                    "z": round(frame.z, 3),
                    "yaw_deg": round(math.degrees(frame.yaw), 3),
                    "pitch_deg": round(math.degrees(frame.pitch), 3),
                    "roll_deg": round(math.degrees(frame.roll), 3),
                    "error_x": round(frame.error_x, 3),
                    "error_y": round(frame.error_y, 3),
                    "error_z": round(frame.error_z, 3),
                    "volatile": bool(frame.volatile),
                    "provenance": "observed",
                    "occurred_at": _iso_from_origin(origin_epoch, frame.time),
                }
            else:
                exposed_frames = gated.exposed_by_entity.get(entity) or []
                if exposed_frames:
                    first_time = round(exposed_frames[0].time, 3)
                    last_time = round(exposed_frames[-1].time, 3)
            turret = _latest_exposed_turret(parser, gated, entity)
            if turret is not None:
                turret_payload = {
                    "time": round(turret.time, 3),
                    "packet_index": turret.packet_index,
                    "raw": turret.raw,
                    "yaw_rad": round(turret.yaw, 6),
                    "yaw_deg": round(math.degrees(turret.yaw), 3),
                    "provenance": "observed",
                }
            if state is not None:
                hp_payload = {
                    "initial_hp": state.initial_hp,
                    "current_hp": state.final_hp,
                    "destroyed": bool(state.destroyed),
                    "death_time": round(state.death_time, 3)
                    if state.death_time is not None
                    else None,
                    "killer": battle.name_of(state.killer) if state.killer else None,
                    "killer_id": state.killer,
                    "provenance": "derived_from_visible_health_frames",
                }
        segments = gated.track_segments.get(entity, [])
        point_count = sum(len(segment) for segment in segments)
        total_track_points += point_count
        if point_count:
            times_first = min(segment[0][0] for segment in segments if segment)
            times_last = max(segment[-1][0] for segment in segments if segment)
        else:
            times_first = None
            times_last = None
        tracks_payload[str(entity)] = {
            "entity_id": entity,
            "nickname": nickname,
            "team": entry.team if entry else None,
            "relation": relation,
            "relation_label": _relation_label(relation),
            "provenance": LIVE_PROVENANCE,
            "point_count": point_count,
            "first_time": times_first,
            "last_time": times_last,
            "segments": segments,
            "gaps_split": len(segments) > 1,
            "note": (
                "Наблюдаемые кадры движения без интерполяции; разрывы "
                "видимости противника разделяют трек на сегменты."
                if relation not in ("self", "ally")
                else "Наблюдаемые кадры движения без интерполяции."
            ),
        }
        vehicles_payload.append(
            {
                "entity_id": entity,
                "nickname": nickname,
                "team": entry.team if entry else None,
                "team_label": battle.team_label(entry.team if entry else None),
                "relation": relation,
                "relation_label": _relation_label(relation),
                "is_recorder": relation == "self",
                "visibility": visibility,
                "exposed": exposed_now,
                "position": position,
                "turret_yaw": turret_payload,
                "hp": hp_payload,
                "frames_exposed": frame_count,
                "first_time": first_time,
                "last_time": last_time,
                "distance_m": state.distance if state is not None else None,
                "shots": state.shots if state is not None else None,
                "hits": state.hits if state is not None else None,
                "kills": state.kills if state is not None else None,
                "deaths": state.deaths if state is not None else None,
                "damage_dealt": state.damage_dealt if state is not None else None,
                "damage_received": state.damage_received
                if state is not None
                else None,
            }
        )

    # --- recent visible actions --------------------------------------------
    raw_actions: list[tuple[float, int, int, str, dict[str, Any]]] = []

    def add_action(
        kind: str,
        moment: float,
        packet_index: int,
        actor_id: int | None,
        target_id: int | None,
        details: dict[str, Any],
    ) -> None:
        name = battle.name_of(actor_id) if actor_id is not None else ""
        target = battle.name_of(target_id) if target_id is not None else ""
        item = {
            "time": round(float(moment), 3),
            "packet_index": packet_index,
            "type": kind,
            "actor_id": actor_id,
            "actor": name,
            "target_id": target_id,
            "target": target,
            "details": details,
            "provenance": "observed",
            "occurred_at": _iso_from_origin(origin_epoch, moment),
        }
        raw_actions.append((float(moment), packet_index, len(raw_actions), kind, item))

    for shot in gated.events.shots:
        add_action(
            "shot",
            shot.time,
            shot.packet_index,
            shot.shooter,
            None,
            {
                "projectile_id": shot.projectile,
                "flags": shot.flags,
                "origin": [
                    round(shot.origin_x, 3),
                    round(shot.origin_y, 3),
                    round(shot.origin_z, 3),
                ],
                "velocity": [
                    round(shot.velocity_x, 3),
                    round(shot.velocity_y, 3),
                    round(shot.velocity_z, 3),
                ],
                "speed": round(shot.speed, 2),
                "gravity": round(shot.gravity, 4),
            },
        )
    for hit in gated.events.hits:
        add_action(
            "hit",
            hit.time,
            hit.packet_index,
            hit.shooter if hit.shooter != UNKNOWN_ENTITY else None,
            hit.victim,
            {
                "potential_damage": hit.potential_damage,
                "applied": hit.applied,
                "shooter_unknown": hit.shooter == UNKNOWN_ENTITY,
            },
        )
    for damage in gated.damage_events:
        add_action(
            "damage",
            damage.time,
            damage.packet_index,
            damage.attacker if damage.attacker != UNKNOWN_ENTITY else None,
            damage.victim,
            {
                "damage": damage.damage,
                "hp_before": damage.hp_before,
                "hp_after": damage.hp_after,
                "kind": damage.kind,
                "synthetic": bool(damage.synthetic),
                "estimated": bool(damage.estimated),
                "note": damage.note,
                "attacker_unknown": damage.attacker == UNKNOWN_ENTITY,
            },
        )
    for kill in gated.events.kills:
        add_action(
            "kill",
            kill.time,
            kill.packet_index,
            kill.killer,
            kill.victim,
            {
                "assistant_id": kill.assistant,
                "assistant": battle.name_of(kill.assistant) if kill.assistant else None,
                "extra": {str(key): value for key, value in kill.extra.items()},
            },
        )
    if gated.events.battle_end is not None:
        end = gated.events.battle_end
        add_action(
            "battle_end",
            end.time,
            end.packet_index,
            None,
            None,
            {
                "winner": end.winner,
                "winner_label": battle.team_label(end.winner),
                "reason": end.reason,
                "reason_name": battle.finish_reason_name,
            },
        )
    suppressed_movements = {"hidden_enemy": 0, "non_roster": 0, "camera": 0}
    for movement in parser.movements:
        if parser.is_entity_exposed(movement.entity, movement.packet_index):
            continue
        reason = parser.suppression_reason(movement.entity)
        if reason in suppressed_movements:
            suppressed_movements[reason] += 1
    raw_actions.sort(key=lambda item: (item[0], item[1], item[2]))
    if recent_actions > 0:
        actions = [item[4] for item in raw_actions[-recent_actions:]]
    else:
        actions = []
    action_counts: dict[str, int] = {}
    for _t, _p, _i, kind, _item in raw_actions:
        action_counts[kind] = action_counts.get(kind, 0) + 1

    score_ticks = [
        {
            "time": round(tick.time, 3),
            "team": tick.team,
            "team_label": battle.team_label(tick.team),
            "points": tick.points,
        }
        for tick in gated.events.score_ticks[-DEFAULT_MAX_SCORE_TICKS:]
    ]
    latest_scores: dict[str, dict[str, Any]] = {}
    for tick in gated.events.score_ticks:
        if tick.team is None:
            continue
        latest_scores[str(tick.team)] = {
            "team": tick.team,
            "team_label": battle.team_label(tick.team),
            "points": tick.points,
            "time": round(tick.time, 3),
        }

    # Caller-supplied extras go first so they can never replace the fixed
    # security-relevant source fields below (note, header, paths, counters).
    file_info = dict(file_info or {})
    stale_seconds = file_info.pop("stale_seconds", None)
    source_payload: dict[str, Any] = {
        **file_info,
        "type": "live_replay_recording",
        "recording_path": str(parser.path),
        "recording_archive_dir": str(parser.path.parent),
        "content_read_during_battle": True,
        "exists": parser.file_exists,
        "size": parser.size,
        "bytes_consumed": parser.bytes_consumed,
        "tail_bytes": parser.tail_bytes,
        "packet_count": parser.packet_count,
        "clock": parser.last_clock,
        "generation": parser.generation,
        "reset_count": parser.reset_count,
        "parse_errors": parser.parse_error_count,
        "last_polled_at": iso_utc(parser.last_polled_at)
        if parser.last_polled_at is not None
        else None,
        "last_file_modified_at": iso_utc(parser.last_stat_mtime)
        if parser.last_stat_mtime is not None
        else None,
        "stale_seconds": stale_seconds,
        "header": {
            "magic": parser.header.magic,
            "client_hash": parser.header.client_hash,
            "client_version": parser.header.client_version,
            "extra_byte": parser.header.extra_byte,
            "packet_start": parser.header.packet_start,
        }
        if parser.header is not None
        else None,
        "note": (
            "Предварительная запись data.replay читается инкрементально во время "
            "боя; в вывод попадают только полные пакеты и только разрешённое "
            "политикой видимости состояние."
        ),
    }

    battle_end_payload = None
    if gated.events.battle_end is not None:
        end = gated.events.battle_end
        battle_end_payload = {
            "time": round(end.time, 3),
            "winner": end.winner,
            "winner_label": battle.team_label(end.winner),
            "reason": end.reason,
            "reason_name": battle.finish_reason_name,
        }

    artifact_paths = None
    if artifact_dir is not None:
        out = Path(artifact_dir)
        artifact_paths = {
            "live_dir": str(out),
            "battle_json": str(out / "battle.json"),
            "live_state_json": str(out / "live_state.json"),
            "movement_csv": str(out / "movement.csv"),
            "turret_csv": str(out / "turret.csv"),
            "visibility_csv": str(out / "visibility.csv"),
            "shots_csv": str(out / "shots.csv"),
            "hits_csv": str(out / "hits.csv"),
            "damage_csv": str(out / "damage.csv"),
            "kills_csv": str(out / "kills.csv"),
            "players_csv": str(out / "players.csv"),
            "timeline_csv": str(out / "timeline.csv"),
            "summary_md": str(out / "summary.md"),
        }

    payload: dict[str, Any] = {
        "schema_version": LIVE_SCHEMA_VERSION,
        "kind": "live_replay",
        "status": "live",
        "battle_id": battle_id,
        "generated_at": iso_utc(utc_now()),
        "provenance": LIVE_PROVENANCE,
        "live_positions": "available",
        "map": map_name,
        "mode": mode,
        "source": source_payload,
        "time_alignment": alignment,
        "visibility_policy": VISIBILITY_POLICY,
        "recorder": {
            "entity_id": parser.self_entity_id,
            "nickname": parser.recorder_nickname or (parser.entity_name(parser.self_entity_id) if parser.self_entity_id is not None else None),
            "team": parser.recorder_team,
            "account_id": parser.recorder_account,
            "is_recorder": True,
        },
        "teams": {
            "recorder_entity_id": parser.self_entity_id,
            "recorder_team": parser.recorder_team,
            "recorder_team_label": battle.team_label(parser.recorder_team),
        },
        "battle_end": battle_end_payload,
        "vehicles": vehicles_payload,
        "tracks": tracks_payload,
        "track_bounds": gated.track_bounds,
        "total_track_points": total_track_points,
        "actions": actions,
        "action_summary": {
            "total": len(raw_actions),
            "included_in_feed": len(actions),
            "by_type": action_counts,
            "suppressed": {
                "shots": gating["shots"]["suppressed"],
                "hits": gating["hits"]["suppressed"],
                "kills": gating["kills"]["suppressed"],
                "enemy_movement_frames": suppressed_movements["hidden_enemy"],
                "non_roster_frames": suppressed_movements["non_roster"],
                "camera_frames": suppressed_movements["camera"],
            },
        },
        "scores": {
            "latest": latest_scores,
            "ticks": score_ticks,
        },
        "gating": gating,
        "artifacts": artifact_paths,
        "stats": {
            "packet_count": parser.packet_count,
            "movement_frames_total": gating["movements"]["total"],
            "movement_frames_exposed": gating["movements"]["included"],
            "turret_yaws_exposed": gating["turret_yaws"]["included"],
            "shots_exposed": gating["shots"]["included"],
            "hits_exposed": gating["hits"]["included"],
            "damage_events_exposed": len(gated.damage_events),
            "kills_exposed": len(gated.events.kills),
            "visibility_events": len(gated.events.visibility),
            "roster_entities": len(gated.roster),
        },
    }
    return payload


# ============================================================================
# Decoded-replay-compatible export
# ============================================================================


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + f".{os.getpid()}.tmp")
    with temp.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    os.replace(temp, path)


def _atomic_csv_write(path: Path, writer_func: Any, battle: ReplayBattle) -> None:
    temp = path.with_name(path.name + f".{os.getpid()}.tmp")
    writer_func(battle, temp)
    os.replace(temp, path)


def _live_summary_markdown(
    gated: GatedReplay,
    *,
    battle_id: str | None,
    map_name: str | None,
    mode: str | None,
    source: dict[str, Any],
) -> str:
    battle = gated.battle
    gating = gated.gating
    lines: list[str] = []
    lines.append(f"# Live-запись боя на карте {map_name or '?'}")
    lines.append("")
    lines.append("- Источник: предварительная запись `data.replay` (чтение во время боя)")
    lines.append(f"- Provenance: `{LIVE_PROVENANCE}`")
    if battle_id:
        lines.append(f"- Идентификатор боя watcher: `{battle_id}`")
    lines.append(f"- Файл записи: `{source.get('recording_path')}`")
    lines.append(f"- Версия клиента: `{battle.header.client_version}`")
    lines.append(f"- Режим: `{mode or 'unknown'}`")
    lines.append(f"- Длительность по часам записи: {battle.duration:.1f} c")
    lines.append(
        f"- Победитель: {'команда ' + str(battle.winner_team) if battle.winner_team is not None else 'неизвестно'}, "
        f"причина: {battle.finish_reason_name}"
    )
    lines.append(
        f"- Пакетов: {source.get('packet_count')}, потреблено байт: {source.get('bytes_consumed')}, "
        f"незавершённый хвост: {source.get('tail_bytes')} байт"
    )
    lines.append(
        "- Статус: запись ещё продолжается или снята до финализации; `battle_results.dat` "
        "недоступен, метаданные архива появятся только после боя."
    )
    lines.append("")
    lines.append("## Политика видимости")
    lines.append("")
    lines.append(
        "- Своя машина и союзники: координаты, башня и HP публикуются всегда."
    )
    lines.append(
        "- Противники: координаты, башня, HP-снимки и действия публикуются только "
        "в подтверждённых интервалах `Visibility=True`; вне них — скрыты."
    )
    lines.append(
        "- Сущности вне ростера (включая камеру) исключены из таблиц и треков."
    )
    lines.append(
        "- Сырой поток `data.replay` содержит скрытые кадры противников; они не "
        "выводятся и не интерполируются."
    )
    lines.append("")
    lines.append("## Игроки")
    lines.append("")
    lines.append(
        "| Команда | Игрок | Танк | Урон | Получено | Убийства | Смерти | "
        "Выстрелы | Попадания | Пробития | Дистанция, м |"
    )
    lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    from blitz_replay.export import _md_escape, _team_name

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
                tank=state.tank_id if state.tank_id is not None else "?",
                damage=state.damage_dealt,
                received=state.damage_received,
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
            killer_name = battle.name_of(kill.killer) if kill.killer else "UNKNOWN"
            lines.append(
                f"- {kill.time:8.3f} — **{killer_name}** уничтожил "
                f"**{battle.name_of(kill.victim)}**{assistant}"
            )
    else:
        lines.append("- Видимые килл-события не найдены")
    lines.append("")
    lines.append("## Сводка событий (видимые)")
    lines.append("")
    lines.append(f"- Пакетов в записи: {battle.packet_count}")
    lines.append(f"- Кадров движения опубликовано: {len(battle.events.movements)}")
    lines.append(f"- Выстрелов опубликовано: {len(battle.events.shots)}")
    lines.append(f"- Записей попаданий: {len(battle.events.hits)}")
    lines.append(f"- Событий урона: {len(battle.damage_events)}")
    lines.append(f"- Киллов: {len(battle.events.kills)}")
    lines.append("")
    lines.append("## Гейтинг видимости (счётчики)")
    lines.append("")
    for name in (
        "movements",
        "turret_yaws",
        "health_updates",
        "health_snapshots",
        "shots",
        "hits",
        "kills",
        "arena_events",
        "visibility_events",
    ):
        counter = gating.get(name, {})
        lines.append(
            f"- {name}: всего {counter.get('total', 0)}, опубликовано "
            f"{counter.get('included', 0)}, скрыто {counter.get('suppressed', 0)}"
        )
    excluded = gating.get("excluded_non_roster_entities") or {}
    if excluded:
        lines.append(
            "- Исключённые сущности вне ростера (id: кадров движения): "
            + ", ".join(f"{key}: {value}" for key, value in sorted(excluded.items()))
        )
    redacted = gating.get("redacted") or {}
    if any(redacted.values()):
        lines.append(
            "- Редактирование скрытых акторов: "
            f"атакующие в HP-кадрах — {redacted.get('health_attackers', 0)}, "
            f"киллы — {redacted.get('kill_actors', 0)}"
        )
    if gated.warnings:
        lines.append("")
        lines.append("Предупреждения:")
        for warning in gated.warnings:
            lines.append(f"- {warning}")
    lines.append("")
    return "\n".join(lines)


def export_live_replay(
    parser: LiveReplayParser,
    out_dir: Path | str,
    *,
    battle_id: str | None = None,
    map_name: str | None = None,
    mode: str | None = None,
    origin: datetime | str | None = None,
    gated: GatedReplay | None = None,
    payload: dict[str, Any] | None = None,
    write_payload: bool = True,
) -> dict[str, Any]:
    """Write decoded-replay-compatible artifacts for the live recording.

    Writes ``battle.json``, ``summary.md``, ``players.csv``, ``shots.csv``,
    ``hits.csv``, ``damage.csv``, ``kills.csv``, ``timeline.csv``,
    ``movement.csv``, ``turret.csv`` and ``visibility.csv`` using the same
    columns/formatting as ``blitz_replay.export``. All rows are visibility-gated.
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    if gated is None:
        gated = compute_gated_replay(parser, map_name=map_name, mode=mode)
    if gated.time_alignment.get("method") == "unavailable" and origin is not None:
        gated.time_alignment = build_time_alignment(origin)
    now = iso_utc(utc_now())
    data = battle_to_dict(gated.battle)
    source_info = {
        "provenance": LIVE_PROVENANCE,
        "battle_id": battle_id,
        "map": map_name,
        "mode": mode,
        "generated_at": now,
        "recording_path": str(parser.path),
        "recording_archive_dir": str(parser.path.parent),
        "content_read_during_battle": True,
        "bytes_consumed": parser.bytes_consumed,
        "size": parser.size,
        "tail_bytes": parser.tail_bytes,
        "packet_count": parser.packet_count,
        "clock": parser.last_clock,
        "generation": parser.generation,
        "reset_count": parser.reset_count,
        "visibility_policy": VISIBILITY_POLICY,
        "time_alignment": gated.time_alignment,
        "note": (
            "Live-запись data.replay, прочитанная во время боя. Формат файлов "
            "совместим с декодированным постбоевым реплеем; данные противников "
            "прошли гейтинг по подтверждённой видимости, сущности вне ростера "
            "исключены."
        ),
    }
    data["live_replay"] = {
        **source_info,
        "gating": gated.gating,
    }
    atomic_write_json(out / "battle.json", data)
    _atomic_write_text(
        out / "summary.md",
        _live_summary_markdown(
            gated,
            battle_id=battle_id,
            map_name=map_name,
            mode=mode,
            source=source_info,
        ),
    )
    writers: list[tuple[str, Any]] = [
        ("players.csv", _write_players),
        ("shots.csv", _write_shots),
        ("hits.csv", _write_hits),
        ("damage.csv", _write_damage),
        ("kills.csv", _write_kills),
        ("timeline.csv", _write_timeline),
        ("movement.csv", _write_movement),
        ("turret.csv", _write_turrets),
        ("visibility.csv", _write_visibility),
    ]
    files: list[str] = ["battle.json", "summary.md"]
    for name, writer_func in writers:
        _atomic_csv_write(out / name, writer_func, gated.battle)
        files.append(name)
    if write_payload:
        if payload is None:
            payload = build_live_payload(
                parser,
                battle_id=battle_id or out.parent.name,
                map_name=map_name,
                mode=mode,
                origin=origin,
                gated=gated,
                artifact_dir=out,
            )
        atomic_write_json(out / "live_state.json", payload)
        files.append("live_state.json")
    return {
        "live_dir": str(out),
        "files": files,
        "battle_json": str(out / "battle.json"),
        "live_state_json": str(out / "live_state.json")
        if "live_state.json" in files
        else None,
        "movement_csv": str(out / "movement.csv"),
        "turret_csv": str(out / "turret.csv"),
        "visibility_csv": str(out / "visibility.csv"),
        "summary_md": str(out / "summary.md"),
    }


def find_live_recording(
    replays_dir: Path | str | None,
    *,
    min_mtime: datetime | float | None = None,
) -> Path | None:
    """Locate the newest ``recording_*.tbreplay/data.replay`` stream.

    Returns the ``data.replay`` path even if the directory exists but the file
    has not been flushed yet. ``min_mtime`` filters out stale recording folders
    left over from an earlier battle (the path/directory mtime must be at or
    after the threshold, with 120 s tolerance applied by the caller).
    """
    if replays_dir is None:
        return None
    root = Path(replays_dir)
    if not root.is_dir():
        return None
    threshold: float | None = None
    if isinstance(min_mtime, datetime):
        moment = min_mtime
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        threshold = moment.timestamp()
    elif isinstance(min_mtime, (int, float)):
        threshold = float(min_mtime)

    candidates: list[tuple[int, float, int, int, str, Path]] = []
    try:
        directories = list(root.glob("recording_*.tbreplay"))
    except OSError:
        return None
    for directory in directories:
        try:
            if not directory.is_dir():
                continue
            directory_stat = directory.stat()
            data_path = directory / "data.replay"
            try:
                data_stat = data_path.stat()
                data_ok = data_path.is_file()
                data_mtime = data_stat.st_mtime if data_ok else 0.0
                data_ns = data_stat.st_mtime_ns if data_ok else 0
                data_size = data_stat.st_size if data_ok else 0
            except OSError:
                data_ok = False
                data_mtime = 0.0
                data_ns = 0
                data_size = 0
            newest = max(directory_stat.st_mtime, data_mtime)
            if threshold is not None and newest < threshold:
                continue
            candidates.append(
                (
                    1 if data_ok else 0,
                    newest,
                    data_ns,
                    data_size,
                    directory.name,
                    data_path,
                )
            )
        except OSError:
            continue
    if not candidates:
        return None
    candidates.sort()
    return candidates[-1][5]


def parse_live_recording_file(
    path: Path | str,
    *,
    self_entity_id: int | None = None,
) -> LiveReplayParser:
    """Parse all currently complete packets from one snapshot of ``data.replay``."""
    parser = LiveReplayParser(path, self_entity_id=self_entity_id)
    parser.poll()
    return parser
