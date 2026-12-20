"""Live source-discovery watcher.

It tails the client's diagnostic log and records replay/result metadata. When
the dashboard is attached, it also incrementally reads the active raw
`data.replay` stream and applies the replay visibility gate before publishing
live coordinates or actions. After close, an optional separate decoder still
builds the legacy post-battle movement payload.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from . import SCHEMA_VERSION
from .artifacts import associate, new_entries
from .buffer import EventBuffer
from .config import Settings
from .diagnostics import TailStats, TemplateCatalog
from .discovery import resolve_sources
from .filewatch import DirectoryChangeNotifier
from .models import BattleSession, Delivery, ParsedLine, TelemetryEvent
from .monitor import ProcessMonitor, log_file_state, system_utc_offset_seconds
from .movement import (
    MovementUnavailable,
    build_movement_payload,
    run_replay_decoder,
)
from .live_replay import (
    LiveReplayParser,
    build_live_payload,
    compute_gated_replay,
    export_live_replay,
)
from .parser import detect_local_offset
from .recorder import Recorder
from .sampler import build_battle_snapshot, build_idle_snapshot
from .sessionizer import Sessionizer
from .sources.game_log import LogTailer
from .sources.replays import ReplaySource
from .sources.results import BattleResultsSource
from .util import atomic_write_json, iso_utc, utc_now


class Watcher:
    def __init__(self, settings: Settings, on_event: Any | None = None):
        self.settings = settings
        self.on_event = on_event
        self.sources = resolve_sources(settings)
        self.replay_source = ReplaySource(self.sources["replays_dir"])
        self.results_source = BattleResultsSource(
            self.sources["results_dir"], self.sources["results_index"]
        )
        log_path: Path | None = self.sources["log_path"]
        data_dir: Path | None = self.sources["data_dir"]
        if log_path is None:
            raise RuntimeError(
                "No blitz log found. Start the client once, or pass --log explicitly. "
                + " ".join(self.sources["warnings"])
            )
        if not log_path.is_file():
            raise RuntimeError(f"log does not exist: {log_path}")

        stamp = utc_now().strftime("%Y%m%dT%H%M%S")
        self.base_dir = settings.resolved_output() / "runs" / f"{stamp}_watch"
        self.started_wall = utc_now()
        self.started_monotonic = time.monotonic()
        # Resolve the initial offset once; reading the head of the log on
        # every dashboard state refresh would add needless I/O to the live loop.
        self.initial_offset = self._initial_offset()
        self.recorder = Recorder(
            self.base_dir,
            install_info=self.sources["install_info"],
            source_log=log_path,
            source_kind="live_watch",
            settings=self._settings_payload(),
            local_offset=self.initial_offset,
        )
        self.templates = TemplateCatalog()
        self.tail_stats = TailStats()
        self.process_monitor = ProcessMonitor()
        self.event_buffer = EventBuffer(self.recorder.write_event)
        self.process_sample: dict[str, Any] = {
            "supported": self.process_monitor.supported,
            "running": None,
            "processes": [],
        }
        self.sessionizer = Sessionizer(self.recorder.new_session)
        self.tailer = LogTailer(
            data_dir or log_path.parent,
            log_path=log_path,
            from_start=settings.from_start,
            backfill_lines=0 if settings.from_start else settings.backfill_lines,
            delivery=Delivery.LIVE_TAIL,
            follow=True,
        )
        self.change_notifier: DirectoryChangeNotifier | None = None
        self.file_watch_directory: Path | None = None
        self.file_watch_supported = False
        self.file_watch_error: str | None = None
        self.file_watch_wakeups = 0
        self.fast_poll_wakeups = 0
        self.wait_timeouts = 0
        self.file_watch_fallbacks = 0
        if settings.file_watch:
            self.file_watch_directory = self.tailer.data_dir
            self.change_notifier = DirectoryChangeNotifier(self.file_watch_directory)
            self.file_watch_supported = self.change_notifier.supported
            self.file_watch_error = self.change_notifier.error
        self._watch_dir_mtime_ns = self._current_dir_mtime_ns()
        self.last_poll_batch: list[ParsedLine] = []
        self.last_line_delivery: str | None = None
        self.pending: list[dict[str, Any]] = []
        self.finalized: list[str] = []
        self.observed_artifacts: dict[str, dict[str, dict[str, Any]]] = {}
        self.known_replays: set[str] = set()
        self.known_results: set[str] = set()
        if not settings.include_existing_artifacts:
            self.known_replays = {
                row["path"] for row in self.replay_source.scan()
            }
            self.known_results = {
                row["path"] for row in self.results_source.scan()
            }
        self.last_snapshot_monotonic = 0.0
        self.last_heartbeat_monotonic = 0.0
        self.last_run_refresh_monotonic = 0.0
        self.last_process_monotonic = 0.0
        self.last_artifact_monotonic = 0.0
        self.last_battle_activity = time.monotonic()
        self.process_absent_since: float | None = None
        self.stop_reason = "stopped"
        self.poll_count = 0
        self.running = False
        self.dashboard: Any | None = None
        self.dashboard_errors = 0
        self.last_dashboard_publish_monotonic = 0.0
        self.movement_status: dict[str, Any] = {
            "battle_id": None,
            "status": "idle",
            "reason": None,
            "live_coordinates": "unavailable",
            "provenance": "unavailable",
        }
        self._movement_lock = threading.Lock()
        self._movement_threads: list[threading.Thread] = []
        self._movement_diagnostics: list[dict[str, Any]] = []
        self._live_replay_parser: LiveReplayParser | None = None
        self._live_replay_battle_id: str | None = None
        self._live_replay_payload: dict[str, Any] | None = None
        self._live_replay_status: dict[str, Any] = {
            "battle_id": None, "status": "idle", "reason": None,
            "provenance": "unavailable",
        }
        self._live_replay_last_scan = 0.0
        self._live_replay_last_build = 0.0
        self._live_replay_signature: tuple[Any, ...] | None = None
        self._live_replay_position_signature: tuple[Any, ...] | None = None

        self.recorder.diagnostic(
            "info",
            "watcher_started",
            log=str(log_path),
            data_dir=str(data_dir) if data_dir else None,
            install=self.sources["install_info"],
            warnings=self.sources["warnings"],
        )
        if self.change_notifier is not None:
            self.recorder.diagnostic(
                "info" if self.change_notifier.supported else "warning",
                "file_watch_started",
                directory=str(self.file_watch_directory),
                supported=self.change_notifier.supported,
                fast_poll_seconds=settings.fast_poll_seconds,
                error=self.change_notifier.error,
            )
        elif not settings.file_watch:
            self.recorder.diagnostic("info", "file_watch_disabled")

    # ------------------------------------------------------------------ startup
    def _settings_payload(self) -> dict[str, Any]:
        settings = self.settings
        return {
            "poll_seconds": settings.poll_seconds,
            "file_watch": settings.file_watch,
            "fast_poll_seconds": settings.fast_poll_seconds,
            "ui": settings.ui,
            "ui_port": settings.ui_port,
            "ui_open_browser": settings.ui_open_browser,
            "snapshot_seconds": settings.snapshot_seconds,
            "artifact_seconds": settings.artifact_seconds,
            "process_seconds": settings.process_seconds,
            "heartbeat_seconds": settings.heartbeat_seconds,
            "backfill_lines": settings.backfill_lines,
            "from_start": settings.from_start,
            "artifact_grace_seconds": settings.artifact_grace_seconds,
            "hash_artifacts": settings.hash_artifacts,
            "include_existing_artifacts": settings.include_existing_artifacts,
            "replay_decode": settings.replay_decode,
            "output_dir": str(settings.resolved_output()),
        }

    def _initial_offset(self) -> dict[str, Any]:
        if self.settings.local_offset_seconds is not None:
            return {
                "offset_seconds": self.settings.local_offset_seconds,
                "zone": None,
                "provenance": "settings",
            }
        log_path = self.sources.get("log_path")
        if log_path is not None:
            detected = detect_local_offset(Path(log_path))
            if detected is not None:
                return detected
        return {
            "offset_seconds": system_utc_offset_seconds(),
            "zone": None,
            "provenance": "system",
        }

    def attach_dashboard(self, dashboard: Any | None) -> None:
        self.dashboard = dashboard
        if dashboard is not None:
            dashboard.publish_live_replay(
                self._live_replay_status, payload=self._live_replay_payload
            )
            self._publish_dashboard_state(force=True)

    def startup(self) -> None:
        self.process_sample = self.process_monitor.sample()
        self.last_process_monotonic = time.monotonic()
        self._record_process_transition(self.process_sample, initial=True)
        self._backfill_open_battle()
        self.event_buffer.flush()
        self.last_battle_activity = time.monotonic()
        self._publish_dashboard_state(force=True)

    def _backfill_open_battle(self) -> None:
        if self.settings.from_start:
            return
        lines = self.tailer.read_backfill()
        if not lines:
            self.recorder.diagnostic("info", "backfill_empty")
            return
        created_indexes = [
            index
            for index, line in enumerate(lines)
            if line.message and "SetBattleState CREATED" in line.message
        ]
        unloaded_indexes = [
            index
            for index, line in enumerate(lines)
            if line.message and "SetBattleState UNLOADED" in line.message
        ]
        last_created = created_indexes[-1] if created_indexes else -1
        last_unloaded = unloaded_indexes[-1] if unloaded_indexes else -1
        if last_created <= last_unloaded:
            self.recorder.diagnostic(
                "info",
                "backfill_no_open_battle",
                scanned=len(lines),
                last_created_line=lines[last_created].source.line_no if last_created >= 0 else None,
                last_unloaded_line=lines[last_unloaded].source.line_no if last_unloaded >= 0 else None,
            )
            return
        start = max(0, last_created - 5)
        adopted = lines[start:]
        self.recorder.diagnostic(
            "info",
            "backfill_adopting_open_battle",
            scanned=len(lines),
            adopted=len(adopted),
            created_line=lines[last_created].source.line_no,
        )
        for line in adopted:
            self._handle_line(line)

    # --------------------------------------------------------------------- run
    def run(self, max_seconds: float | None = None) -> dict[str, Any]:
        self.running = True
        self.startup()
        limit = max_seconds if max_seconds is not None else self.settings.max_seconds
        try:
            while True:
                self._tick()
                if limit is not None and time.monotonic() - self.started_monotonic >= limit:
                    self.stop_reason = "duration_reached"
                    break
                if self._should_exit_idle():
                    self.stop_reason = "idle_exit"
                    break
                wait_seconds = max(0.01, self.settings.poll_seconds)
                if limit is not None:
                    remaining = limit - (time.monotonic() - self.started_monotonic)
                    if remaining <= 0:
                        self.stop_reason = "duration_reached"
                        break
                    wait_seconds = min(wait_seconds, max(0.01, remaining))
                self._wait_for_activity(wait_seconds)
        except KeyboardInterrupt:
            self.stop_reason = "interrupted"
        return self.shutdown()

    def _current_dir_mtime_ns(self) -> int | None:
        directory = self.file_watch_directory
        if directory is None:
            return None
        try:
            return directory.stat().st_mtime_ns
        except OSError:
            return None

    def _directory_changed(self) -> bool:
        current = self._current_dir_mtime_ns()
        if current is None:
            return False
        if self._watch_dir_mtime_ns is None:
            self._watch_dir_mtime_ns = current
            return False
        if current != self._watch_dir_mtime_ns:
            self._watch_dir_mtime_ns = current
            return True
        return False

    def _wait_for_activity(self, timeout: float) -> bool:
        """Wait for log activity, a directory change, or the timeout.

        Win32 directory notifications are not delivered for writes to a file
        that another process keeps open. The fast stat check covers that case,
        while the directory notifier still wakes immediately on rotation or a
        new log file. Both are bounded by the fallback poll timeout.
        """
        timeout = max(0.0, timeout)
        if not self.settings.file_watch:
            if timeout > 0:
                time.sleep(max(0.01, timeout))
            self.file_watch_fallbacks += 1
            return False
        deadline = time.monotonic() + timeout
        fast = max(0.0, self.settings.fast_poll_seconds)
        notifier = self.change_notifier
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.wait_timeouts += 1
                return False
            if fast > 0:
                slice_seconds = min(remaining, fast)
                if notifier is not None and notifier.supported:
                    if notifier.wait(0):
                        self.file_watch_wakeups += 1
                        self._refresh_notifier_state()
                        return True
                    self._refresh_notifier_state()
                time.sleep(max(0.001, slice_seconds))
                if notifier is not None and notifier.supported:
                    if notifier.wait(0):
                        self.file_watch_wakeups += 1
                        self._refresh_notifier_state()
                        return True
                    self._refresh_notifier_state()
                if self.tailer.has_unread_data() or self._directory_changed():
                    self.fast_poll_wakeups += 1
                    return True
            else:
                if notifier is not None and notifier.supported:
                    if notifier.wait(remaining):
                        self.file_watch_wakeups += 1
                        self._refresh_notifier_state()
                        return True
                    if notifier.supported:
                        self.wait_timeouts += 1
                        return False
                    self._refresh_notifier_state()
                time.sleep(max(0.01, remaining))
                self.file_watch_fallbacks += 1
                return False

    def _refresh_notifier_state(self) -> None:
        notifier = self.change_notifier
        if notifier is not None and notifier.error:
            self.file_watch_error = notifier.error
        if notifier is not None and not notifier.supported:
            self.file_watch_supported = False
        elif notifier is not None:
            self.file_watch_supported = notifier.supported

    def _close_file_watch(self) -> None:
        if self.change_notifier is not None:
            self.change_notifier.close()

    def _tick(self) -> None:
        now = time.monotonic()
        self.poll_count += 1
        if self.tailer.switch_if_needed():
            self.tail_stats.switches += 1
            self.recorder.set_source_log(self.tailer.path)
            self.recorder.diagnostic(
                "info",
                "log_rotated",
                new_path=str(self.tailer.path),
                active_battle=self.sessionizer.current.battle_id
                if self.sessionizer.current
                else None,
            )
            if self.sessionizer.current is not None:
                closed = self.sessionizer.close_open("log_rotated")
                if closed is not None:
                    self._queue_finalize(closed, immediate=True)

        lines = self.tailer.poll()
        self.tail_stats.observe_batch(len(lines))
        self.last_poll_batch = lines
        if lines:
            self.last_line_delivery = lines[-1].delivery.value
            for line in lines:
                self._handle_line(line)
            self.last_battle_activity = now
        self.event_buffer.flush_if_due()
        self._poll_live_replay()

        if now - self.last_process_monotonic >= self.settings.process_seconds:
            previous = self.process_sample
            self.process_sample = self.process_monitor.sample()
            self.last_process_monotonic = now
            self._record_process_transition(previous)

        if now - self.last_artifact_monotonic >= self.settings.artifact_seconds:
            self._scan_artifacts()
            self.last_artifact_monotonic = now

        if now - self.last_snapshot_monotonic >= self.settings.snapshot_seconds:
            self._snapshot()
            self.last_snapshot_monotonic = now

        if (
            self.sessionizer.current is None
            and now - self.last_heartbeat_monotonic >= self.settings.heartbeat_seconds
        ):
            self._heartbeat()
            self.last_heartbeat_monotonic = now

        if now - self.last_run_refresh_monotonic >= self.settings.heartbeat_seconds:
            self.recorder.refresh_run()
            self.last_run_refresh_monotonic = now

        self._close_on_process_exit(now)
        self._finalize_due(now)
        self._flush_movement_diagnostics()
        self._publish_dashboard_state(now, force=bool(lines))

    def _handle_line(self, line: ParsedLine) -> None:
        self.templates.observe(line)
        result = self.sessionizer.feed(line)
        if result.local_offset is not None:
            self.recorder.set_local_offset(result.local_offset)
        self.recorder.write_raw(line, result.session)
        for event in result.events:
            self.event_buffer.add(event)
            if self.on_event is not None:
                try:
                    self.on_event(event)
                except Exception:
                    pass
        if result.events:
            # Persist events as soon as the line is observed; the buffer bounds
            # bursts within a line but must not add disk-write latency.
            self.event_buffer.flush()
            for event in result.events:
                self._publish_dashboard_event(event)
        for closed in result.closed:
            self._queue_finalize(closed)
        if result.events or result.session is not None:
            self.last_battle_activity = time.monotonic()

    def _queue_finalize(self, session: BattleSession, *, immediate: bool = False) -> None:
        self.event_buffer.flush()
        delay = 0.0 if immediate or session.closed_reason != "unloaded" else self.settings.artifact_grace_seconds
        self.pending.append(
            {
                "session": session,
                "deadline": time.monotonic() + delay,
            }
        )
        self.recorder.diagnostic(
            "info",
            "battle_close_queued",
            battle_id=session.battle_id,
            reason=session.closed_reason,
            grace_seconds=delay,
        )

    def _finalize_due(self, now: float) -> None:
        remaining: list[dict[str, Any]] = []
        for item in self.pending:
            if item["deadline"] <= now:
                self._finalize_session(item["session"])
            else:
                remaining.append(item)
        self.pending = remaining

    def _finalize_session(self, session: BattleSession) -> None:
        self.event_buffer.flush()
        replays = self.replay_source.scan()
        results = self.results_source.scan()
        index = self.results_source.results_index()
        offset = (self.sessionizer.local_offset or {}).get(
            "offset_seconds", system_utc_offset_seconds()
        )
        artifacts, arena = associate(
            session,
            replays=replays,
            results=results,
            results_index=index,
            offset_seconds=int(offset),
            allow_hash=self.settings.hash_artifacts,
        )
        merged = self._merge_artifacts(session, artifacts)
        live_replay_saved = self._finalize_live_replay(session)
        notes = ["live watcher capture"]
        if live_replay_saved:
            notes.append("active data.replay was incrementally parsed with the visibility gate")
        else:
            notes.append("no usable active data.replay was available for live trajectory export")
        if session.closed_reason not in {"unloaded"}:
            notes.append(f"battle ended without UNLOADED: {session.closed_reason}")
        summary = self.recorder.finalize_battle(
            session,
            artifacts=merged,
            notes=notes,
            reason=session.closed_reason,
        )
        arena_path = self.base_dir / "battles" / session.battle_id / "arena.json"
        atomic_write_json(arena_path, arena)
        self.finalized.append(session.battle_id)
        self.last_battle_activity = time.monotonic()
        self.recorder.refresh_run()
        self.recorder.diagnostic(
            "info",
            "battle_finalized",
            battle_id=session.battle_id,
            arena_unique_id=arena.get("arena_unique_id"),
            replay=arena.get("replay_path"),
            artifacts=len(merged),
            validation=summary.get("validation_status") if summary else None,
        )
        self._start_movement_decode(session, arena)
        self._publish_dashboard_state(force=True)

    def _merge_artifacts(
        self, session: BattleSession, associated: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        observed = self.observed_artifacts.pop(session.battle_id, {})
        merged: dict[str, dict[str, Any]] = dict(observed)
        for row in associated:
            path = row.get("path")
            key = path or f"{row.get('kind', '?')}:{row.get('arena_unique_id')}:{row.get('source')}"
            existing = merged.get(key, {})
            existing.update(row)
            merged[key] = existing
        return list(merged.values())

    # ----------------------------------------------------------------- monitors
    def _monitor_payload(self) -> dict[str, Any]:
        return {
            "sampled_at": iso_utc(utc_now()),
            "process": self.process_sample,
            "log": log_file_state(self.tailer.path),
            "install_version": self.sources["install_info"].get("client_version"),
            "install_path": self.sources["install_info"].get("path"),
        }

    def _snapshot(self) -> None:
        session = self.sessionizer.current
        if session is None:
            return
        stats = self.recorder.battle_stats(session)
        latency = stats.get("latency", {})
        snapshot = build_battle_snapshot(
            session,
            monitor=self._monitor_payload(),
            counts=stats.get("counts", {}),
            latency=latency,
            delivery=self.last_line_delivery,
        )
        self.recorder.write_snapshot(session, snapshot)
        if self.dashboard is not None:
            try:
                self.dashboard.publish_snapshot(snapshot)
            except Exception as exc:  # noqa: BLE001 - UI must not break capture
                self._record_dashboard_error(exc)

    def _heartbeat(self) -> None:
        snapshot = build_idle_snapshot(
            monitor=self._monitor_payload(),
            log_state=log_file_state(self.tailer.path),
            active_battle=self.sessionizer.current,
            stats={
                "tail": self.tail_stats.to_dict(),
                "battles_started": self.recorder.battle_count,
                "battles_closed": len(self.finalized),
                "pending_finalization": len(self.pending),
                "templates": len(self.templates.entries),
            },
        )
        self.recorder.write_idle_snapshot(snapshot)

    def _record_process_transition(
        self, previous: dict[str, Any] | None, *, initial: bool = False
    ) -> None:
        running = self.process_sample.get("running")
        if initial or previous is None or previous.get("running") != running:
            self.recorder.diagnostic(
                "info" if initial else "warning",
                "process_state",
                running=running,
                processes=self.process_sample.get("processes", []),
            )
        if running:
            self.process_absent_since = None
        elif self.process_absent_since is None:
            self.process_absent_since = time.monotonic()

    def _close_on_process_exit(self, now: float) -> None:
        session = self.sessionizer.current
        if session is None or self.process_absent_since is None:
            return
        absent_for = now - self.process_absent_since
        grace = max(20.0, self.settings.process_seconds * 2)
        if absent_for >= grace:
            self.recorder.diagnostic(
                "warning",
                "process_exit_close",
                battle_id=session.battle_id,
                absent_seconds=round(absent_for, 1),
            )
            closed = self.sessionizer.close_open("process_exited")
            if closed is not None:
                self._queue_finalize(closed, immediate=True)

    def _scan_artifacts(self) -> None:
        replays = self.replay_source.scan()
        new_replays = new_entries(replays, self.known_replays)
        if new_replays:
            self.known_replays.update(row["path"] for row in new_replays)
            for row in new_replays:
                self.recorder.diagnostic(
                    "info",
                    "replay_appeared",
                    path=row["path"],
                    size=row["size"],
                    created_at=row["created_at"],
                    modified_at=row["modified_at"],
                    arena_unique_id=row.get("arena_unique_id"),
                    content_read=False,
                )
                self._remember_artifact(row)

        results = self.results_source.scan()
        new_results = new_entries(results, self.known_results)
        if new_results:
            self.known_results.update(row["path"] for row in new_results)
            for row in new_results:
                self.recorder.diagnostic(
                    "info",
                    "battle_result_appeared",
                    path=row["path"],
                    size=row["size"],
                    created_at=row["created_at"],
                    modified_at=row["modified_at"],
                    arena_unique_id=row.get("arena_unique_id"),
                    variant=row.get("variant"),
                )
                self._remember_artifact(row)

    def _remember_artifact(self, row: dict[str, Any]) -> None:
        target = self.sessionizer.current
        if target is None and self.pending:
            target = self.pending[-1]["session"]
        if target is None:
            return
        enriched = dict(row)
        enriched["observed_at"] = iso_utc(utc_now())
        self.observed_artifacts.setdefault(target.battle_id, {})[row["path"]] = enriched
        self.recorder.battle_diagnostic(
            target,
            "info",
            "artifact_metadata_observed",
            path=row["path"],
            artifact_kind=row.get("kind"),
            arena_unique_id=row.get("arena_unique_id"),
            content_read=False,
        )

    def _should_exit_idle(self) -> bool:
        idle_exit = self.settings.idle_exit_seconds
        if idle_exit is None or self.sessionizer.current is not None or self.pending:
            return False
        return (time.monotonic() - self.last_battle_activity) >= idle_exit

    # ---------------------------------------------------------------- dashboard
    def _record_dashboard_error(self, exc: Exception) -> None:
        self.dashboard_errors += 1
        if self.dashboard_errors == 1:
            try:
                self.recorder.diagnostic(
                    "warning", "dashboard_publish_failed", error=str(exc)
                )
            except Exception:
                pass

    def _publish_dashboard_event(self, event: TelemetryEvent) -> None:
        if self.dashboard is None:
            return
        try:
            self.dashboard.publish_event(event)
        except Exception as exc:  # noqa: BLE001 - UI must not break capture
            self._record_dashboard_error(exc)

    def _publish_dashboard_state(
        self, now: float | None = None, *, force: bool = False
    ) -> None:
        if self.dashboard is None:
            return
        moment = time.monotonic() if now is None else now
        if not force and moment - self.last_dashboard_publish_monotonic < 0.2:
            return
        try:
            self.dashboard.publish_state(self._dashboard_state())
            self.last_dashboard_publish_monotonic = moment
        except Exception as exc:  # noqa: BLE001 - UI must not break capture
            self._record_dashboard_error(exc)

    def _dashboard_battle(
        self, session: BattleSession | None, *, active: bool
    ) -> dict[str, Any] | None:
        if session is None:
            return None
        stats = self.recorder.battle_stats(session)
        if active:
            start = session.started_at or session.created_at
            elapsed = (utc_now() - start).total_seconds() if start else None
            end_at = None
        else:
            end_at = session.end_observed_at()
            elapsed = session.duration_seconds()
        recording: bool | None
        if session.replay_started_at and not session.replay_stopped_at:
            recording = True
        elif session.replay_stopped_at:
            recording = False
        else:
            recording = None

        def field(value: Any, provenance: str) -> dict[str, Any]:
            seen = value is not None
            return {
                "value": value,
                "provenance": provenance if seen else "unknown",
            }

        return {
            "battle_id": session.battle_id,
            "active": active,
            "status": session.status,
            "phase": session.phase.value,
            "closed_reason": session.closed_reason,
            "created_at": iso_utc(session.created_at),
            "started_at": iso_utc(session.started_at) if session.started_at else None,
            "loaded_at": iso_utc(session.loaded_at) if session.loaded_at else None,
            "ended_at": iso_utc(end_at) if end_at else None,
            "elapsed_seconds": round(elapsed, 1) if elapsed is not None else None,
            "fields": {
                "mode": field(session.mode, "observed"),
                "map": field(session.map, "observed"),
                "self_vehicle_id": field(session.self_vehicle_id, "observed"),
                "team_id": field(session.team_id, "observed"),
                "observer_mode": field(session.observer_mode, "observed"),
                "phase": {"value": session.phase.value, "provenance": "derived"},
                "recording_active": {"value": recording, "provenance": "derived"},
                "self_left_world": {
                    "value": True if session.self_left_world else None,
                    "provenance": "observed" if session.self_left_world else "unknown",
                },
                "modules": {
                    "value": dict(session.modules),
                    "provenance": "observed",
                },
            },
            "counts": stats.get("counts", {}),
            "latency": stats.get("latency", {}),
            "raw_lines": stats.get("raw_lines", 0),
            "event_count": stats.get("event_count", 0),
            "snapshot_count": stats.get("snapshots", 0),
            "artifacts": [
                {
                    "kind": item.get("kind"),
                    "path": item.get("path"),
                    "arena_unique_id": item.get("arena_unique_id"),
                    "source": item.get("source"),
                }
                for item in session.artifacts
            ],
        }

    # ------------------------------------------------------- post-battle motion
    def _movement_status_for(
        self, active: BattleSession | None, last: BattleSession | None
    ) -> dict[str, Any]:
        if active is not None:
            return {
                "battle_id": active.battle_id,
                "status": "unavailable_live",
                "reason": (
                    "Игровой лог не содержит координат движения. Во время боя они "
                    "недоступны; после окончания боя трек будет построен из реплея."
                ),
                "live_coordinates": "unavailable",
                "provenance": "unavailable",
            }
        if last is None:
            return {
                "battle_id": None,
                "status": "idle",
                "reason": None,
                "live_coordinates": "unavailable",
                "provenance": "unavailable",
            }
        with self._movement_lock:
            stored = dict(self.movement_status)
        if stored.get("battle_id") == last.battle_id:
            return stored
        if last.closed_reason == "unloaded":
            reason = "Бой завершён; ожидание артефактов и разбора реплея."
            status = "pending"
        else:
            reason = "Бой закрыт без UNLOADED; реплей не разбирается автоматически."
            status = "unavailable"
            stored = {"provenance": "unavailable"}
        return {
            "battle_id": last.battle_id,
            "status": status,
            "reason": reason,
            "live_coordinates": "unavailable",
            "provenance": stored.get("provenance", "unavailable"),
        }

    def _queue_movement_diagnostic(self, level: str, kind: str, **fields: Any) -> None:
        with self._movement_lock:
            self._movement_diagnostics.append(
                {"level": level, "kind": kind, "fields": fields}
            )

    def _flush_movement_diagnostics(self) -> None:
        """Write worker diagnostics from the watcher thread only."""
        with self._movement_lock:
            pending = self._movement_diagnostics
            self._movement_diagnostics = []
        for item in pending:
            try:
                self.recorder.diagnostic(item["level"], item["kind"], **item["fields"])
            except Exception:  # noqa: BLE001 - diagnostics must not break capture
                pass

    def _set_movement_status(
        self,
        status: dict[str, Any],
        *,
        payload: dict[str, Any] | None = None,
        worker: bool = False,
    ) -> None:
        with self._movement_lock:
            self.movement_status = dict(status)
        if self.dashboard is not None:
            try:
                self.dashboard.publish_movement(dict(status), payload=payload)
            except Exception as exc:  # noqa: BLE001 - UI must not break capture
                if worker:
                    self._queue_movement_diagnostic(
                        "warning", "dashboard_publish_failed", error=str(exc)
                    )
                else:
                    self._record_dashboard_error(exc)
        if not worker:
            self._publish_dashboard_state(force=True)

    def _start_movement_decode(
        self,
        session: BattleSession,
        arena: dict[str, Any],
        *,
        battle_dir: Path | str | None = None,
        replay_path: Path | str | None = None,
    ) -> None:
        if self.dashboard is None:
            return
        target_dir = (
            Path(battle_dir)
            if battle_dir is not None
            else self.base_dir / "battles" / session.battle_id
        )
        replay = replay_path
        if replay is None:
            replay = arena.get("replay_path") or session.replay_path
        base: dict[str, Any] = {
            "battle_id": session.battle_id,
            "live_coordinates": "unavailable",
            "provenance": "unavailable",
            "replay_name": Path(str(replay)).name if replay else None,
        }
        if not self.settings.replay_decode:
            self._set_movement_status(
                {
                    **base,
                    "status": "unavailable",
                    "reason": "Автоматический разбор реплея отключён (--no-replay-decode).",
                }
            )
            return
        if session.closed_reason != "unloaded":
            self._set_movement_status(
                {
                    **base,
                    "status": "unavailable",
                    "reason": (
                        "Бой закрыт без UNLOADED; неполный реплей не разбирается "
                        "автоматически."
                    ),
                }
            )
            return
        if not replay or not Path(str(replay)).is_file():
            self._set_movement_status(
                {
                    **base,
                    "status": "unavailable",
                    "reason": "Реплей не найден среди артефактов боя.",
                }
            )
            return
        self._set_movement_status(
            {
                **base,
                "status": "queued",
                "reason": "Реплей найден; запуск постбоевого разбора…",
            }
        )
        thread = threading.Thread(
            target=self._movement_decode_worker,
            args=(session.battle_id, str(target_dir), str(replay), Path(str(replay)).name),
            name=f"wotb-movement-{session.battle_id}",
            daemon=True,
        )
        with self._movement_lock:
            self._movement_threads = [
                item for item in self._movement_threads if item.is_alive()
            ]
            self._movement_threads.append(thread)
        thread.start()

    def _movement_decode_worker(
        self,
        battle_id: str,
        battle_dir: str | Path,
        replay_path: str,
        replay_name: str,
    ) -> None:
        started = time.monotonic()
        base: dict[str, Any] = {
            "battle_id": battle_id,
            "live_coordinates": "unavailable",
            "provenance": "unavailable",
            "replay_name": replay_name,
        }
        self._set_movement_status(
            {
                **base,
                "status": "decoding",
                "reason": "Разбор реплея (после боя)…",
                "started_at": iso_utc(utc_now()),
            },
            worker=True,
        )
        target_dir = Path(battle_dir)
        try:
            decoded_root = (
                self.settings.resolved_output()
                / "post_battle"
                / battle_id
                / "replay_decoded"
            )
            decode = run_replay_decoder(replay_path, decoded_root)
            decoded_dir = decode["decoded_dir"]
            payload = build_movement_payload(
                battle_dir=target_dir,
                decoded_dir=decoded_dir,
                replay_path=replay_path,
                decode=decode,
            )
            movement_path = target_dir / "movement.json"
            atomic_write_json(movement_path, payload)
            elapsed = round(time.monotonic() - started, 3)
            track = payload["track"]
            status = {
                **base,
                "status": "ready",
                "reason": None,
                "provenance": "post_battle_replay_decoded",
                "point_count": track["point_count"],
                "first_time": track["first_time"],
                "last_time": track["last_time"],
                "bounds": track["bounds"],
                "event_marker_count": len(payload.get("event_markers") or []),
                "decoded_at": iso_utc(utc_now()),
                "movement_file": str(movement_path),
                "decoded_dir": decoded_dir,
                "decode_seconds": decode.get("duration_seconds"),
                "elapsed_seconds": elapsed,
            }
            self._set_movement_status(status, payload=payload, worker=True)
            self._queue_movement_diagnostic(
                "info",
                "movement_decoded",
                battle_id=battle_id,
                replay=replay_path,
                points=track["point_count"],
                event_markers=len(payload.get("event_markers") or []),
                decode_seconds=decode.get("duration_seconds"),
                elapsed_seconds=elapsed,
                movement_file=str(movement_path),
            )
        except MovementUnavailable as exc:
            elapsed = round(time.monotonic() - started, 3)
            self._set_movement_status(
                {
                    **base,
                    "status": "unavailable",
                    "reason": str(exc),
                    "elapsed_seconds": elapsed,
                },
                worker=True,
            )
            self._queue_movement_diagnostic(
                "warning",
                "movement_unavailable",
                battle_id=battle_id,
                replay=replay_path,
                reason=str(exc),
            )
        except Exception as exc:  # noqa: BLE001 - decoded UI status
            elapsed = round(time.monotonic() - started, 3)
            self._set_movement_status(
                {
                    **base,
                    "status": "error",
                    "reason": f"Не удалось разобрать реплей: {exc}",
                    "elapsed_seconds": elapsed,
                },
                worker=True,
            )
            self._queue_movement_diagnostic(
                "warning",
                "movement_decode_failed",
                battle_id=battle_id,
                replay=replay_path,
                error=str(exc),
            )

    def _join_movement_threads(self, timeout: float = 8.0) -> None:
        with self._movement_lock:
            threads = list(self._movement_threads)
        deadline = time.monotonic() + timeout
        for thread in threads:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            thread.join(timeout=remaining)

    # --------------------------------------------------------- live replay view
    def _publish_live_replay(
        self, status: dict[str, Any], payload: dict[str, Any] | None = None
    ) -> None:
        self._live_replay_status = dict(status)
        if payload is not None:
            self._live_replay_payload = payload
        if self.dashboard is not None:
            try:
                self.dashboard.publish_live_replay(dict(status), payload=payload)
            except Exception as exc:  # noqa: BLE001 - display must not stop capture
                self._record_dashboard_error(exc)

    def _publish_live_replay_positions(
        self, parser: LiveReplayParser, battle_id: str
    ) -> None:
        """Push small current-position updates without rebuilding the full tracks."""
        if self.dashboard is None or parser.packet_count <= 0:
            return
        entity_ids = set(parser.roster)
        if parser.self_entity_id is not None:
            entity_ids.add(parser.self_entity_id)
        if not entity_ids:
            return

        # The parser maintains this index incrementally; avoid rescanning the
        # entire (ever-growing) movement history on every fast watcher tick.
        latest = {
            entity: parser.latest_movements[entity]
            for entity in entity_ids
            if entity in parser.latest_movements
        }

        current_packet = parser.packet_count - 1
        positions: list[dict[str, Any]] = []
        signature_rows: list[tuple[Any, ...]] = []
        for entity in sorted(latest):
            movement = latest[entity]
            relation = parser.relation(entity)
            if relation not in ("self", "ally", "enemy", "roster_unknown"):
                continue
            # Apply the same visibility gate both at the movement frame and now.
            if not parser.is_entity_exposed(entity, movement.packet_index):
                continue
            if not parser.is_entity_exposed(entity, current_packet):
                continue
            if relation == "enemy":
                visible_start = parser.current_visible_start(entity)
                if visible_start is None or movement.packet_index < visible_start:
                    continue

            entry = parser.roster.get(entity)
            nickname = (entry.nickname if entry and entry.nickname else parser.entity_name(entity))
            position = {
                "time": round(movement.time, 3),
                "packet_index": movement.packet_index,
                "x": round(movement.x, 3),
                "y": round(movement.y, 3),
                "z": round(movement.z, 3),
                "yaw_deg": round(movement.yaw * 57.29577951308232, 3),
                "pitch_deg": round(movement.pitch * 57.29577951308232, 3),
                "roll_deg": round(movement.roll * 57.29577951308232, 3),
                "error_x": round(movement.error_x, 3),
                "error_y": round(movement.error_y, 3),
                "error_z": round(movement.error_z, 3),
                "volatile": bool(movement.volatile),
                "provenance": "observed",
            }
            positions.append({
                "entity_id": entity,
                "nickname": nickname,
                "relation": relation,
                "exposed": True,
                "position": position,
            })
            signature_rows.append((entity, movement.packet_index, position["x"], position["z"]))

        signature = tuple(signature_rows)
        if signature == self._live_replay_position_signature:
            return
        self._live_replay_position_signature = signature
        self.dashboard.publish_live_positions({
            "battle_id": battle_id,
            "packet_count": parser.packet_count,
            "positions": positions,
        })

    def _find_live_recording(self, session: BattleSession) -> Path | None:
        replay_root = self.sources.get("replays_dir")
        if replay_root is None or not Path(replay_root).is_dir():
            return None
        started = session.replay_started_at
        started_epoch = started.timestamp() if started is not None else None
        candidates: list[tuple[float, Path]] = []
        try:
            for path in Path(replay_root).glob("recording_*.tbreplay/data.replay"):
                try:
                    stat = path.stat()
                except OSError:
                    continue
                # Reject stale recordings left by an earlier battle. The client
                # creates this directory around StartRecording; a small margin
                # accommodates filesystem timestamp granularity.
                if started_epoch is not None and stat.st_mtime < started_epoch - 30.0:
                    continue
                candidates.append((stat.st_mtime, path))
        except OSError:
            return None
        return max(candidates, key=lambda row: row[0])[1] if candidates else None

    def _poll_live_replay(self) -> None:
        """Incrementally read the active recording and publish gated tracks."""
        if self.dashboard is None:
            return
        session = self.sessionizer.current
        if session is None:
            return
        now = time.monotonic()
        if self._live_replay_battle_id != session.battle_id:
            self._live_replay_battle_id = session.battle_id
            self._live_replay_parser = None
            self._live_replay_payload = None
            self._live_replay_signature = None
            self._live_replay_last_scan = 0.0
            self._live_replay_last_build = 0.0
            self._live_replay_position_signature = None
            self._publish_live_replay({
                "battle_id": session.battle_id,
                "status": "waiting_for_recording",
                "reason": "Ожидание recording_*.tbreplay/data.replay после начала записи боя.",
                "provenance": "unavailable",
            })

        parser = self._live_replay_parser
        if parser is None:
            if now - self._live_replay_last_scan >= 0.5:
                self._live_replay_last_scan = now
                recording_path = self._find_live_recording(session)
                if recording_path is not None:
                    parser = LiveReplayParser(
                        recording_path, self_entity_id=session.self_vehicle_id
                    )
                    self._live_replay_parser = parser
            if parser is None:
                waiting = {
                    "battle_id": session.battle_id,
                    "status": "waiting_for_recording",
                    "reason": "Файл активной записи data.replay пока не появился.",
                    "provenance": "unavailable",
                }
                if waiting != self._live_replay_status:
                    self._publish_live_replay(waiting)
                return

        parser.self_entity_id = session.self_vehicle_id
        poll = parser.poll()
        if poll.status != "error" and poll.header_ready and parser.self_entity_id is not None:
            self._publish_live_replay_positions(parser, session.battle_id)
        if poll.status == "error":
            failed = {
                "battle_id": session.battle_id,
                "status": "error",
                "reason": poll.error or "Не удалось разобрать поток data.replay.",
                "provenance": "live_replay_recording",
                "packet_count": parser.packet_count,
                "recording_path": str(parser.path),
            }
            if failed != self._live_replay_status:
                self._publish_live_replay(failed)
            return
        if parser.header is None or not poll.header_ready:
            waiting = {
                "battle_id": session.battle_id,
                "status": "waiting_for_header",
                "reason": "Ожидание полного заголовка активного реплея.",
                "provenance": "live_replay_recording",
                "recording_path": str(parser.path),
            }
            if waiting != self._live_replay_status:
                self._publish_live_replay(waiting)
            return
        if parser.packet_count <= 0:
            waiting = {
                "battle_id": session.battle_id,
                "status": "waiting_for_packets",
                "reason": "Заголовок прочитан; ожидание первых пакетов движения.",
                "provenance": "live_replay_recording",
                "recording_path": str(parser.path),
            }
            if waiting != self._live_replay_status:
                self._publish_live_replay(waiting)
            return
        if session.self_vehicle_id is None:
            waiting = {
                "battle_id": session.battle_id,
                "status": "waiting_for_player_identity",
                "reason": "Ожидание идентификатора машины игрока из игрового лога.",
                "provenance": "live_replay_recording",
                "packet_count": parser.packet_count,
                "recording_path": str(parser.path),
            }
            if waiting != self._live_replay_status:
                self._publish_live_replay(waiting)
            return

        signature = (
            parser.generation,
            parser.packet_count,
            session.self_vehicle_id,
            session.mode,
            session.map,
            session.replay_started_at.isoformat() if session.replay_started_at else None,
        )
        if signature == self._live_replay_signature:
            return
        if now - self._live_replay_last_build < 0.35:
            return
        try:
            gated = compute_gated_replay(
                parser, map_name=session.map, mode=session.mode
            )
            payload = build_live_payload(
                parser,
                battle_id=session.battle_id,
                map_name=session.map,
                mode=session.mode,
                origin=session.replay_started_at,
                gated=gated,
                recent_actions=2000,
                file_info={
                    "stale_seconds": round(
                        max(0.0, (utc_now() - parser.last_stat_mtime).total_seconds()), 3
                    ) if parser.last_stat_mtime is not None else None,
                },
            )
        except Exception as exc:  # noqa: BLE001 - keep the collector alive
            failed = {
                "battle_id": session.battle_id,
                "status": "error",
                "reason": f"Ошибка live-разбора реплея: {exc}",
                "provenance": "live_replay_recording",
                "packet_count": parser.packet_count,
                "recording_path": str(parser.path),
            }
            if failed != self._live_replay_status:
                self._publish_live_replay(failed)
            return

        self._live_replay_signature = signature
        self._live_replay_last_build = now
        vehicles = payload.get("vehicles") or []
        tracks = payload.get("tracks") or {}
        status = {
            "battle_id": session.battle_id,
            "status": "live",
            "reason": None,
            "provenance": "live_replay_recording",
            "updated_at": payload.get("generated_at"),
            "map": session.map,
            "packet_count": parser.packet_count,
            "vehicle_count": len(vehicles),
            "visible_vehicle_count": sum(1 for item in vehicles if item.get("position")),
            "tracked_vehicle_count": sum(1 for item in tracks.values() if item.get("point_count", 0)),
            "point_count": payload.get("total_track_points", 0),
            "action_count": (payload.get("action_summary") or {}).get("total", 0),
            "recording_path": str(parser.path),
        }
        self._publish_live_replay(status, payload)

    def _finalize_live_replay(self, session: BattleSession) -> bool:
        """Write a final, visibility-gated live replay bundle beside the battle."""
        parser = self._live_replay_parser
        if parser is None or self._live_replay_battle_id != session.battle_id:
            status = {
                "battle_id": session.battle_id,
                "status": "unavailable",
                "reason": "Во время боя не удалось получить активный data.replay.",
                "provenance": "unavailable",
            }
            self._publish_live_replay(status)
            return False
        parser.self_entity_id = session.self_vehicle_id
        try:
            # Read the final complete packet prefix once more after UNLOADED.
            parser.poll()
            if parser.header is None or parser.packet_count <= 0:
                raise RuntimeError("в активной записи нет разобранных пакетов")
            gated = compute_gated_replay(
                parser, map_name=session.map, mode=session.mode
            )
            live_dir = self.base_dir / "battles" / session.battle_id / "live_replay"
            payload = build_live_payload(
                parser,
                battle_id=session.battle_id,
                map_name=session.map,
                mode=session.mode,
                origin=session.replay_started_at,
                gated=gated,
                artifact_dir=live_dir,
                recent_actions=2000,
            )
            payload["status"] = "ready"
            export_live_replay(
                parser,
                live_dir,
                battle_id=session.battle_id,
                map_name=session.map,
                mode=session.mode,
                origin=session.replay_started_at,
                gated=gated,
                payload=payload,
                write_payload=True,
            )
            vehicles = payload.get("vehicles") or []
            tracks = payload.get("tracks") or {}
            status = {
                "battle_id": session.battle_id,
                "status": "ready",
                "reason": None,
                "provenance": "live_replay_recording",
                "updated_at": payload.get("generated_at"),
                "finished_at": iso_utc(utc_now()),
                "map": session.map,
                "packet_count": parser.packet_count,
                "vehicle_count": len(vehicles),
                "visible_vehicle_count": sum(1 for item in vehicles if item.get("position")),
                "tracked_vehicle_count": sum(1 for item in tracks.values() if item.get("point_count", 0)),
                "point_count": payload.get("total_track_points", 0),
                "action_count": (payload.get("action_summary") or {}).get("total", 0),
                "recording_path": str(parser.path),
                "live_replay_dir": str(live_dir),
            }
            self._publish_live_replay(status, payload)
            self._live_replay_parser = None
            return True
        except Exception as exc:  # noqa: BLE001 - final export is best-effort
            self._publish_live_replay({
                "battle_id": session.battle_id,
                "status": "error",
                "reason": f"Не удалось сохранить live-треки: {exc}",
                "provenance": "live_replay_recording",
                "recording_path": str(parser.path),
            })
            return False

    def _live_replay_status_for(
        self, active: BattleSession | None, last: BattleSession | None
    ) -> dict[str, Any]:
        status = dict(self._live_replay_status)
        if active is not None and status.get("battle_id") != active.battle_id:
            return {
                "battle_id": active.battle_id,
                "status": "waiting_for_recording",
                "reason": "Ожидание активной записи data.replay.",
                "provenance": "unavailable",
            }
        if active is None and last is not None and status.get("battle_id") != last.battle_id:
            return {
                "battle_id": last.battle_id,
                "status": "unavailable",
                "reason": "Для последнего боя live-траектории не сохранены.",
                "provenance": "unavailable",
            }
        return status

    def _dashboard_state(self) -> dict[str, Any]:
        active = self.sessionizer.current
        last = self.sessionizer.last_session
        return {
            "run": {
                "run_id": self.base_dir.name,
                "run_dir": str(self.base_dir),
                "source_log": str(self.tailer.path),
                "started_at": iso_utc(self.started_wall),
            },
            "running": self.running,
            "stop_reason": self.stop_reason,
            "active_battle": self._dashboard_battle(active, active=True)
            if active is not None
            else None,
            "last_battle": self._dashboard_battle(last, active=False)
            if last is not None and last is not active
            else None,
            "process": self.process_sample,
            "log": log_file_state(self.tailer.path),
            "tail": self._tail_stats_payload(),
            "install": self.sources["install_info"],
            "battles_finalized": list(self.finalized),
            "pending_finalization": len(self.pending),
            "local_time_offset": self.sessionizer.local_offset
            or self.initial_offset,
            "movement": self._movement_status_for(active, last),
            "live_replay": self._live_replay_status_for(active, last),
        }

    def _tail_stats_payload(self) -> dict[str, Any]:
        tailer_stats = self.tail_stats.to_dict()
        tailer_stats["log_switches"] = self.tailer.switches
        tailer_stats["reader_resets"] = (
            self.tailer.reader.reset_count if self.tailer.reader else 0
        )
        tailer_stats["file_watch_enabled"] = bool(self.settings.file_watch)
        tailer_stats["file_watch_supported"] = self.file_watch_supported
        tailer_stats["file_watch_directory"] = (
            str(self.file_watch_directory) if self.file_watch_directory else None
        )
        tailer_stats["fast_poll_seconds"] = self.settings.fast_poll_seconds
        tailer_stats["file_watch_wakeups"] = self.file_watch_wakeups
        tailer_stats["fast_poll_wakeups"] = self.fast_poll_wakeups
        tailer_stats["wait_timeouts"] = self.wait_timeouts
        tailer_stats["file_watch_fallbacks"] = self.file_watch_fallbacks
        tailer_stats["file_watch_error"] = self.file_watch_error
        return tailer_stats

    # ----------------------------------------------------------------- shutdown
    def shutdown(self) -> dict[str, Any]:
        try:
            tail = self.tailer.poll(final=True)
            for line in tail:
                self._handle_line(line)
        except Exception as exc:  # noqa: BLE001 - diagnostics must survive
            self.recorder.diagnostic("error", "final_poll_failed", error=str(exc))
        finally:
            self.tailer.close()
            self._close_file_watch()
        self.event_buffer.flush()
        if self.sessionizer.current is not None:
            closed = self.sessionizer.close_open("interrupted")
            if closed is not None:
                self._queue_finalize(closed, immediate=True)
        self._finalize_due(time.monotonic() + 1e9)
        self._join_movement_threads(timeout=8.0)
        self._flush_movement_diagnostics()
        tailer_stats = self._tail_stats_payload()
        stats = {
            "schema_version": SCHEMA_VERSION,
            "started_at": iso_utc(self.started_wall),
            "finished_at": iso_utc(utc_now()),
            "stop_reason": self.stop_reason,
            "sources": {
                "log": str(self.tailer.path),
                "data_dir": str(self.sources["data_dir"])
                if self.sources["data_dir"]
                else None,
                "replays_dir": str(self.sources["replays_dir"])
                if self.sources["replays_dir"]
                else None,
                "results_dir": str(self.sources["results_dir"])
                if self.sources["results_dir"]
                else None,
            },
            "install": self.sources["install_info"],
            "local_time_offset": self.sessionizer.local_offset
            or self.initial_offset,
            "tail": tailer_stats,
            "battles": {
                "started": self.recorder.battle_count,
                "finalized": len(self.finalized),
                "ids": self.finalized,
            },
            "templates": {
                "lines_seen": self.templates.lines_seen,
                "unique": len(self.templates.entries),
                "by_tag": dict(self.templates.by_tag),
                "dropped": dict(self.templates.dropped),
            },
            "process_last": self.process_sample,
            "warnings": self.sources["warnings"],
        }
        self.recorder.write_templates(self.templates.to_dict())
        self.recorder.close(status=self.stop_reason, stats=stats)
        atomic_write_json(self.base_dir / "run_summary.json", stats)
        self.running = False
        self._publish_dashboard_state(force=True)
        return {
            "run_dir": str(self.base_dir),
            "stop_reason": self.stop_reason,
            "battles": self.finalized,
            "stats": stats,
        }
