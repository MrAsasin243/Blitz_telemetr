"""Offline log scanner.

This is the repeatable part of the Source Discovery Prototype: it replays any
historical blitz log through the same sessionizer and recorder used live, then
reports what was actually present. It is also the regression test harness.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import SCHEMA_VERSION
from .artifacts import associate
from .config import Settings
from .diagnostics import TemplateCatalog
from .discovery import resolve_sources
from .models import BattleSession, Delivery
from .monitor import system_utc_offset_seconds
from .parser import detect_local_offset
from .recorder import Recorder
from .sessionizer import Sessionizer
from .sources.game_log import LogTailer
from .sources.replays import ReplaySource
from .sources.results import BattleResultsSource
from .util import atomic_write_json, iso_utc, slug, utc_now


def _scan_base(output_root: Path, log_path: Path) -> Path:
    stamp = utc_now().strftime("%Y%m%dT%H%M%S")
    return output_root / "scans" / f"{slug(log_path.stem, 'log', 80)}_{stamp}"


def scan_log(
    log_path: Path,
    settings: Settings,
    *,
    base_dir: Path | None = None,
    associate_artifacts: bool = True,
) -> dict[str, Any]:
    log_path = log_path.expanduser().resolve()
    if not log_path.is_file():
        raise FileNotFoundError(log_path)
    sources = resolve_sources(settings)
    output_root = settings.resolved_output()
    base_dir = base_dir or _scan_base(output_root, log_path)
    offset = (
        {"offset_seconds": settings.local_offset_seconds, "provenance": "settings"}
        if settings.local_offset_seconds is not None
        else detect_local_offset(log_path)
        or {"offset_seconds": system_utc_offset_seconds(), "provenance": "system"}
    )
    mtime = datetime.fromtimestamp(log_path.stat().st_mtime, tz=timezone.utc)
    recorder = Recorder(
        base_dir,
        install_info=sources["install_info"],
        source_log=log_path,
        source_kind="offline_scan",
        settings={
            "from_start": True,
            "associate_artifacts": associate_artifacts,
            "log_mtime": iso_utc(mtime),
        },
        local_offset=offset,
    )
    templates = TemplateCatalog()
    sessionizer = Sessionizer(recorder.new_session)
    tailer = LogTailer(
        log_path.parent,
        log_path=log_path,
        from_start=True,
        backfill_lines=0,
        clock_anchor=mtime,
        delivery=Delivery.OFFLINE_SCAN,
        follow=False,
    )
    replay_source = ReplaySource(sources["replays_dir"])
    results_source = BattleResultsSource(sources["results_dir"], sources["results_index"])
    replays = replay_source.scan() if associate_artifacts else []
    results = results_source.scan() if associate_artifacts else []
    results_index = results_source.results_index() if associate_artifacts else []
    finalized: list[str] = []

    def finalize(session: BattleSession, reason: str) -> None:
        artifacts: list[dict[str, Any]] = []
        if associate_artifacts:
            artifacts, arena = associate(
                session,
                replays=replays,
                results=results,
                results_index=results_index,
                offset_seconds=int(offset["offset_seconds"]),
                allow_hash=False,
            )
        else:
            arena = {"arena_unique_id": None, "notes": ["artifact association disabled"]}
        recorder.finalize_battle(
            session,
            artifacts=artifacts,
            notes=["offline scan of an existing log", f"closed: {reason}"],
            reason=reason,
        )
        atomic_write_json(base_dir / "battles" / session.battle_id / "arena.json", arena)
        finalized.append(session.battle_id)

    lines = tailer.poll(final=True)
    lines_scanned = 0
    for line in lines:
        lines_scanned += 1
        templates.observe(line)
        result = sessionizer.feed(line)
        if result.local_offset is not None:
            recorder.set_local_offset(result.local_offset)
        recorder.write_raw(line, result.session)
        for event in result.events:
            recorder.write_event(event)
        for closed in result.closed:
            finalize(closed, closed.closed_reason or "unloaded")
    tailer.close()

    if sessionizer.current is not None:
        closed = sessionizer.close_open("end_of_log")
        if closed is not None:
            finalize(closed, "end_of_log")

    battles = []
    for battle_dir in sorted((base_dir / "battles").glob("*")):
        summary_path = battle_dir / "summary.json"
        if not summary_path.is_file():
            continue

        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        session = summary.get("session") or {}

        def value_of(name: str) -> Any:
            item = session.get(name)
            return item.get("value") if isinstance(item, dict) else None

        duration_value = (summary.get("durations") or {}).get("battle_seconds")
        battles.append(
            {
                "battle_id": summary.get("battle_id"),
                "status": summary.get("status"),
                "mode": value_of("mode"),
                "map": value_of("map"),
                "created_at": (summary.get("timeline") or {}).get("created_at", {}).get("value"),
                "duration_seconds": duration_value.get("value")
                if isinstance(duration_value, dict)
                else None,
                "events": (summary.get("events") or {}).get("count"),
                "validation_status": summary.get("validation_status"),
                "directory": str(battle_dir),
            }
        )

    report = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": iso_utc(utc_now()),
        "source_log": str(log_path),
        "source_log_mtime": iso_utc(mtime),
        "base_dir": str(base_dir),
        "delivery": "offline_scan",
        "lines_scanned": lines_scanned,
        "battles_found": len(battles),
        "battles": battles,
        "templates": {
            "lines_seen": templates.lines_seen,
            "unique": len(templates.entries),
            "by_tag": dict(templates.by_tag),
            "dropped": dict(templates.dropped),
            "path": str(base_dir / "templates.json"),
        },
        "artifacts": {
            "replays_available": len(replays),
            "results_available": len(results),
            "results_index_entries": len(results_index),
            "association": associate_artifacts,
        },
        "local_time_offset": offset,
        "legal_note": "read-only offline scan of historical log files; replay contents were not read",
    }
    recorder.write_templates(templates.to_dict())
    stats = {
        "lines_scanned": lines_scanned,
        "battles_found": len(battles),
        "finalized": finalized,
        "templates": report["templates"],
    }
    recorder.close(status="scan_complete", stats=stats)
    atomic_write_json(base_dir / "scan_report.json", report)
    return report


def scan_all(settings: Settings, *, pattern: str = "blitz-logs_*.txt") -> list[dict[str, Any]]:
    sources = resolve_sources(settings)
    data_dir = sources["data_dir"]
    if data_dir is None:
        raise RuntimeError("TanksBlitz data directory was not found")
    reports = []
    for path in sorted(data_dir.glob(pattern), key=lambda item: item.stat().st_mtime):
        reports.append(scan_log(path, settings))
    return reports
