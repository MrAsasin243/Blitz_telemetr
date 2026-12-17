"""Turns raw game-log lines into normalized, strongly-typed telemetry events.

The game log is the only live source. The sessionizer keeps one battle open at a
time and never invents a field that is not present in the log. Every event
carries the exact source line reference, delivery mode and provenance.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Iterable

from .models import (
    BattleSession,
    Delivery,
    ParsedLine,
    Phase,
    Provenance,
    TelemetryEvent,
)
from .util import iso_utc, utc_now

MODE_RE = re.compile(r"Game mode:\s*(?P<mode>.+?)\s*$")
STATE_RE = re.compile(r"SetBattleState\s+(?P<state>[A-Za-z_]+)")
MAP_RE = re.compile(r"Battle started on map:\s*(?P<map>.+?)\s*$")
VEHICLE_ID_RE = re.compile(r"vehicleId:\s*\d+\s*->\s*(?P<id>\d+)")
TEAM_ID_RE = re.compile(r"teamId:\s*\d+\s*->\s*(?P<id>\d+)")
OBSERVER_RE = re.compile(r"observerMode:\s*\d+\s*->\s*(?P<mode>\d+)")
LEAVE_WORLD_RE = re.compile(
    r"VehicleGameLogic::onLeaveWorld id:\s*(?P<id>\d+) isPlayer:\s*(?P<player>[01])"
)
MODULE_RE = re.compile(
    r"\[(?P<kind>Damaged|Destroyed)\] modules:\s*(?P<module>.+?)\s+-\s+(?P<level>\d+)\s*$"
)
SHELL_TYPE_RE = re.compile(r"Can't find proper shell type:\s*(?P<shell>.+?)\s*$")
CLEAR_MAP_RE = re.compile(r"ClientArena::ClearVehicleMap size:\s*(?P<size>\d+)")
SCENE_RE = re.compile(r"ArenaController::LoadGameScene (?P<action>begins|ends)")
FRAME_RE = re.compile(r"Frame:\s*(?P<frame>\d+)")
LOCAL_TIME_RE = re.compile(
    r"Local time:\s*(?P<time>\d{2}:\d{2}:\d{2})\s*\((?P<zone>[^)]+)\)"
)

STATE_PHASES: dict[str, Phase] = {
    "CREATED": Phase.CREATED,
    "LOADING": Phase.LOADING,
    "LOADED": Phase.LOADED,
    "LEAVE": Phase.LEAVING,
    "WAIT": Phase.ENDING,
    "UNLOAD": Phase.UNLOADING,
    "UNLOADED": Phase.UNLOADED,
    "unknown": Phase.UNKNOWN,
}


@dataclass(slots=True)
class FeedResult:
    events: list[TelemetryEvent] = field(default_factory=list)
    session: BattleSession | None = None
    closed: list[BattleSession] = field(default_factory=list)
    local_offset: dict[str, object] | None = None


SessionFactory = Callable[[ParsedLine, str | None], BattleSession]


def build_event(
    session: BattleSession,
    event_type: str,
    line: ParsedLine,
    payload: dict[str, object] | None = None,
    *,
    phase: Phase | None = None,
    provenance: Provenance = Provenance.OBSERVED,
) -> TelemetryEvent:
    occurred = line.occurred_at or line.delivered_at
    received = line.delivered_at
    delay_ms: float | None = None
    if line.delivery == Delivery.LIVE_TAIL and line.occurred_at is not None:
        # Keep the real difference, including a negative value caused by clock
        # skew. Validation reports it instead of silently clamping to zero.
        delay_ms = (received - line.occurred_at).total_seconds() * 1000.0
    body: dict[str, object] = {
        "date_inferred": line.date_inferred,
        "level": line.level,
        "tag": line.tag,
    }
    if payload:
        body.update(payload)
    return TelemetryEvent(
        battle_id=session.battle_id,
        event_type=event_type,
        occurred_at=occurred,
        received_at=received,
        monotonic_ns=time.monotonic_ns(),
        source=line.source,
        phase=phase or session.phase,
        provenance=provenance,
        payload=body,
        delivery=line.delivery,
        ingest_delay_ms=delay_ms,
    )


class Sessionizer:
    """Maintains battle sessions from the game's own lifecycle messages."""

    def __init__(self, factory: SessionFactory):
        self.factory = factory
        self.current: BattleSession | None = None
        self.closed: list[BattleSession] = []
        self.last_session: BattleSession | None = None
        self.last_mode: str | None = None
        self.last_mode_line: ParsedLine | None = None
        self.local_offset: dict[str, object] | None = None
        self.observed_templates: set[str] = set()

    # ------------------------------------------------------------------ feed
    def feed(self, line: ParsedLine) -> FeedResult:
        result = FeedResult()
        message = line.message or ""
        occurred = line.occurred_at or line.delivered_at

        if message.startswith("Local time:"):
            offset = self._parse_local_offset(line)
            if offset is not None:
                self.local_offset = offset
                result.local_offset = offset

        mode_match = MODE_RE.search(message)
        if mode_match and line.tag == "battle":
            mode = mode_match.group("mode").strip()
            self.last_mode = mode
            self.last_mode_line = line
            if self.current is not None:
                self.current.mode = mode
                self._touch(self.current, line)
                result.session = self.current
                result.events.append(
                    build_event(self.current, "game_mode", line, {"mode": mode})
                )
                return result

        if "SetBattleState" in message:
            state_match = STATE_RE.search(message)
            if state_match:
                state = state_match.group("state")
                if state == "CREATED":
                    if self.current is not None:
                        closed = self._close("superseded_by_new_battle", occurred)
                        result.closed.append(closed)
                    pending_mode = self._recent_mode_line(line)
                    self.current = self.factory(line, self.last_mode)
                    self.current.pending_mode_line = pending_mode
                    self.current.phase = Phase.CREATED
                    self._touch(self.current, line)
                    if pending_mode is not None:
                        # The mode line is written immediately before CREATED and
                        # belongs to this battle, but the session did not exist
                        # when it was first seen. Adopt it as the first raw line.
                        self.current.first_line_no = pending_mode.source.line_no
                        self.current.first_byte_offset = pending_mode.source.byte_offset
                        self.current.first_source_time = (
                            pending_mode.occurred_at or pending_mode.delivered_at
                        )
                        self.current.raw_line_count += 1
                    result.session = self.current
                    payload: dict[str, object] = {
                        "state": state,
                        "mode": self.current.mode,
                        "map": self.current.map,
                    }
                    if pending_mode is not None:
                        payload["mode_source_line"] = pending_mode.source.line_no
                        payload["mode_source_offset"] = pending_mode.source.byte_offset
                        payload["mode_observed_at"] = iso_utc(
                            pending_mode.occurred_at or pending_mode.delivered_at
                        )
                    result.events.append(
                        build_event(
                            self.current,
                            "battle_created",
                            line,
                            payload,
                        )
                    )
                    self.last_session = self.current
                    return result
                if self.current is not None:
                    phase = STATE_PHASES.get(state, Phase.UNKNOWN)
                    self.current.phase = phase
                    if state == "LOADED":
                        self.current.loaded_at = occurred
                    elif state == "LEAVE":
                        self.current.leave_at = occurred
                    elif state == "WAIT":
                        self.current.wait_at = occurred
                    elif state == "UNLOAD":
                        self.current.unload_at = occurred
                    elif state == "UNLOADED":
                        self.current.unloaded_at = occurred
                    result.session = self.current
                    result.events.append(
                        build_event(
                            self.current,
                            "battle_state",
                            line,
                            {"state": state},
                            phase=phase,
                        )
                    )
                    if state == "UNLOADED":
                        self._touch(self.current, line)
                        closed = self._close("unloaded", occurred)
                        result.closed.append(closed)
                    else:
                        self._touch(self.current, line)
                    self.last_session = result.session
                    return result

        if self.current is None:
            return result

        session = self.current
        result.session = session
        self.last_session = session
        self._touch(session, line)
        event_type: str | None = None
        payload: dict[str, object] = {}

        if "Battle started on map:" in message:
            match = MAP_RE.search(message)
            if match:
                session.map = match.group("map").strip()
                session.started_at = occurred
                event_type = "battle_started"
                payload = {"map": session.map}

        elif "AvatarGameLogic::set_playerVehicleID" in message:
            event_type = "self_vehicle_identity_begin"

        elif VEHICLE_ID_RE.search(message):
            match = VEHICLE_ID_RE.search(message)
            assert match is not None
            session.self_vehicle_id = int(match.group("id"))
            event_type = "self_vehicle_id"
            payload = {"vehicle_id": session.self_vehicle_id}

        elif TEAM_ID_RE.search(message):
            match = TEAM_ID_RE.search(message)
            assert match is not None
            session.team_id = int(match.group("id"))
            event_type = "team_id"
            payload = {"team_id": session.team_id}

        elif OBSERVER_RE.search(message):
            match = OBSERVER_RE.search(message)
            assert match is not None
            session.observer_mode = int(match.group("mode"))
            event_type = "observer_mode"
            payload = {"observer_mode": session.observer_mode}

        elif "ReplayRecorder::StartRecording" in message:
            session.replay_started_at = occurred
            event_type = "replay_recording_started"

        elif "ReplayRecorder::StopRecording" in message:
            session.replay_stopped_at = occurred
            event_type = "replay_recording_stopped"

        elif "PlayerDamageStatisticsController::OnGameLogicComes" in message:
            event_type = "damage_stats_controller_entered"

        elif "PlayerDamageStatisticsController::OnVehicleLeaveWorld" in message:
            event_type = "damage_stats_vehicle_left"

        elif "PlayerDamageStatisticsController::OnGameLogicLeaves" in message:
            event_type = "damage_stats_controller_left"

        elif "VehiclesInBattle: player's vehicle leave world" in message:
            session.self_left_world = True
            event_type = "self_vehicle_left_world"
            payload = {
                "vehicle_id": session.self_vehicle_id,
                "note": "player vehicle left world; cause unknown",
            }

        elif LEAVE_WORLD_RE.search(message):
            match = LEAVE_WORLD_RE.search(message)
            assert match is not None
            vehicle_id = int(match.group("id"))
            is_player = match.group("player") == "1"
            if is_player:
                session.self_left_world = True
            event_type = "vehicle_left_world"
            payload = {
                "vehicle_id": vehicle_id,
                "is_player": is_player,
                "note": "entity left world; this is not evidence of death or a kill",
            }

        elif MODULE_RE.search(message):
            match = MODULE_RE.search(message)
            assert match is not None
            kind = match.group("kind")
            module = match.group("module").strip()
            level = int(match.group("level"))
            session.modules[module] = {
                "last_event": kind.lower(),
                "level": level,
                "at": occurred.isoformat(),
            }
            event_type = "module_damaged" if kind == "Damaged" else "module_destroyed"
            payload = {
                "module": module,
                "module_level": level,
                "attribution": "unknown",
                "note": "module state only; the log does not identify the vehicle or attacker",
            }

        elif SHELL_TYPE_RE.search(message):
            match = SHELL_TYPE_RE.search(message)
            assert match is not None
            event_type = "client_shell_type_warning"
            payload = {
                "shell_type": match.group("shell").strip(),
                "note": "client-side warning; not treated as a shot or hit event",
            }

        elif CLEAR_MAP_RE.search(message):
            match = CLEAR_MAP_RE.search(message)
            assert match is not None
            event_type = "vehicle_map_cleared"
            payload = {"size": int(match.group("size"))}

        elif SCENE_RE.search(message):
            match = SCENE_RE.search(message)
            assert match is not None
            action = match.group("action")
            event_type = "scene_load_started" if action == "begins" else "scene_load_finished"

        elif "Preloaded resources for battle" in message:
            event_type = "resources_preloaded"

        elif "AvatarGameLogic::onBecomePlayer" in message:
            frame = FRAME_RE.search(message)
            event_type = "avatar_became_player"
            if frame:
                payload = {"frame": int(frame.group("frame"))}

        elif "AvatarGameLogic::onBecomeNonPlayer" in message:
            frame = FRAME_RE.search(message)
            event_type = "avatar_became_non_player"
            if frame:
                payload = {"frame": int(frame.group("frame"))}

        if event_type is not None:
            provenance = Provenance.OBSERVED
            result.events.append(build_event(session, event_type, line, payload, provenance=provenance))
        return result

    # --------------------------------------------------------------- helpers
    def _recent_mode_line(self, created: ParsedLine) -> ParsedLine | None:
        """Return the immediately preceding Game mode line, if it is this battle's.

        The client writes ``Game mode:`` one or two lines before
        ``SetBattleState CREATED``. The line is observed before a session exists,
        so it is adopted into the session when the lifecycle event arrives. A
        stale mode line from an earlier battle is rejected by both line distance
        and time distance.
        """
        line = self.last_mode_line
        if line is None or line is created:
            return None
        if line.source.path != created.source.path:
            return None
        last_no = line.source.line_no
        current_no = created.source.line_no
        if last_no is None or current_no is None:
            return None
        if not 0 < current_no - last_no <= 5:
            return None
        mode_time = line.occurred_at or line.delivered_at
        created_time = created.occurred_at or created.delivered_at
        delta = (created_time - mode_time).total_seconds()
        if delta < -1.0 or delta > 15.0:
            return None
        return line

    def _touch(self, session: BattleSession, line: ParsedLine) -> None:
        occurred = line.occurred_at or line.delivered_at
        if session.first_line_no is None:
            session.first_line_no = line.source.line_no
            session.first_byte_offset = line.source.byte_offset
            session.first_source_time = occurred
        session.last_line_no = line.source.line_no
        session.last_byte_offset = line.source.byte_offset
        session.last_source_time = occurred
        session.raw_line_count += 1

    def _close(self, reason: str, at: datetime) -> BattleSession:
        assert self.current is not None
        session = self.current
        session.status = "complete" if reason == "unloaded" else "incomplete"
        session.closed_reason = reason
        session.closed_at = at
        if reason == "unloaded":
            session.phase = Phase.UNLOADED
        self.closed.append(session)
        self.current = None
        return session

    def close_open(self, reason: str = "interrupted") -> BattleSession | None:
        if self.current is None:
            return None
        return self._close(reason, utc_now())

    def drain_closed(self) -> list[BattleSession]:
        closed = self.closed
        self.closed = []
        return closed

    def _parse_local_offset(self, line: ParsedLine) -> dict[str, object] | None:
        match = LOCAL_TIME_RE.search(line.message or "")
        if not match or line.occurred_at is None:
            return None
        local_parts = [int(part) for part in match.group("time").split(":")]
        local_seconds = local_parts[0] * 3600 + local_parts[1] * 60 + local_parts[2]
        utc = line.occurred_at
        utc_seconds = utc.hour * 3600 + utc.minute * 60 + utc.second
        delta = local_seconds - utc_seconds
        if delta > 12 * 3600:
            delta -= 24 * 3600
        elif delta < -12 * 3600:
            delta += 24 * 3600
        # Snap to a quarter hour to remove second-level logging skew.
        delta = int(round(delta / 900.0) * 900)
        return {
            "zone": match.group("zone"),
            "offset_seconds": delta,
            "source_line": line.source.line_no,
            "provenance": "derived",
        }


def iter_event_types(events: Iterable[TelemetryEvent]) -> set[str]:
    return {event.event_type for event in events}
