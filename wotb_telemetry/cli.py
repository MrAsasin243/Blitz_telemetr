"""Command line interface for the WoT Blitz external telemetry prototype."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from . import __version__
from .capabilities import FIELDS, LIVE_REPLAY_FIELDS, OBSERVED_LIVE_FIELDS, UNAVAILABLE_FIELDS
from .config import Settings
from .discovery import resolve_sources
from .monitor import ProcessMonitor, log_file_state
from .parser import detect_local_offset
from .artifacts import scan_replays, scan_results
from .comparison import load_and_compare, write_comparison
from .util import iso_utc, utc_now


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--install", type=Path, help="clean client install directory")
    parser.add_argument("--data", type=Path, help="TanksBlitz Documents data directory")
    parser.add_argument("--log", type=Path, help="specific blitz-logs_*.txt file")
    parser.add_argument("--output", type=Path, default=None, help="output root directory")


def _settings(args: argparse.Namespace) -> Settings:
    return Settings(
        install_dir=args.install,
        data_dir=args.data,
        log_path=args.log,
        output_dir=args.output
        if args.output is not None
        else Path.cwd() / "telemetry_data",
        from_start=getattr(args, "from_start", False),
        backfill_lines=getattr(args, "backfill_lines", 5000),
        poll_seconds=getattr(args, "poll_seconds", 0.25),
        file_watch=getattr(args, "file_watch", True),
        fast_poll_seconds=getattr(args, "fast_poll_seconds", 0.005),
        ui=getattr(args, "ui", False),
        ui_port=getattr(args, "ui_port", 8765),
        ui_open_browser=not getattr(args, "no_browser", False),
        max_seconds=getattr(args, "duration", None),
        artifact_grace_seconds=getattr(args, "artifact_grace", 12.0),
        hash_artifacts=getattr(args, "hash_artifacts", False),
        include_existing_artifacts=getattr(args, "include_existing_artifacts", False),
        idle_exit_seconds=getattr(args, "idle_exit", None),
        local_offset_seconds=getattr(args, "offset_seconds", None),
        replay_decode=getattr(args, "replay_decode", True),
        live_replay=getattr(args, "live_replay", True),
        live_poll_seconds=getattr(args, "live_poll_seconds", 0.5),
        live_publish_seconds=getattr(args, "live_publish_seconds", 1.0),
        live_export_seconds=getattr(args, "live_export_seconds", 10.0),
    )


def _print_discovery(payload: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return
    install = payload["install_info"]
    print("WoT Blitz external telemetry - source discovery")
    print(f"install      : {payload['install_dir']}")
    print(f"app id       : {install.get('app_id')}")
    print(f"version      : {install.get('version_name')} / {install.get('client_version')}")
    print(f"data dir     : {payload['data_dir']}")
    print(f"current log  : {payload['log_path']}")
    log = payload["log_state"]
    if log.get("exists"):
        print(f"log size     : {log['size']} bytes, mtime {log['mtime']}, age {log['age_seconds']} s")
    print(f"replays      : {payload['replay_count']} files in {payload['replays_dir']}")
    print(f"results      : {payload['result_count']} files in {payload['results_dir']}")
    if payload.get("results_index"):
        print(f"results index: {payload['results_index']}")
    print(f"process      : running={payload['process']['running']} {payload['process']['processes']}")
    if payload.get("local_offset"):
        print(
            f"local offset : {payload['local_offset'].get('offset_seconds')} s "
            f"({payload['local_offset'].get('zone')}, {payload['local_offset'].get('provenance')})"
        )
    print()
    print("live-capable fields (observed/partial/derived):")
    for name in OBSERVED_LIVE_FIELDS:
        entry = next(item for item in FIELDS if item["field"] == name)
        print(f"  - {name:32s} {entry['status']:9s} {entry['source']}")
    print()
    print("visibility-gated preliminary recording fields (live replay):")
    for name in LIVE_REPLAY_FIELDS:
        entry = next(item for item in FIELDS if item["field"] == name)
        print(f"  - {name:32s} {entry['status']:11s} {entry['source']}")
    print()
    print("not available live:")
    for name in UNAVAILABLE_FIELDS:
        print(f"  - {name}")
    if payload["warnings"]:
        print()
        print("warnings:")
        for warning in payload["warnings"]:
            print(f"  ! {warning}")


def cmd_discover(args: argparse.Namespace) -> int:
    settings = _settings(args)
    sources = resolve_sources(settings)
    process = ProcessMonitor().sample()
    offset = None
    if sources["log_path"] is not None:
        offset = detect_local_offset(sources["log_path"])
    payload = {
        "generated_at": iso_utc(utc_now()),
        **sources,
        "log_state": log_file_state(sources["log_path"]),
        "process": process,
        "replay_count": len(scan_replays(sources["replays_dir"])),
        "result_count": len(scan_results(sources["results_dir"])),
        "local_offset": offset,
        "capabilities": FIELDS,
        "observed_live_fields": OBSERVED_LIVE_FIELDS,
        "unavailable_fields": UNAVAILABLE_FIELDS,
        "live_replay_fields": LIVE_REPLAY_FIELDS,
    }
    _print_discovery(payload, args.json)
    return 0 if sources["log_path"] is not None else 2


def _console_event(event: Any) -> None:
    event_type = event.event_type
    payload = event.payload
    stamp = iso_utc(event.occurred_at)
    if event_type == "battle_created":
        print(f"[{stamp}] battle created: {event.battle_id} mode={payload.get('mode')}")
    elif event_type == "battle_started":
        print(f"[{stamp}] battle started on map: {payload.get('map')}")
    elif event_type == "self_vehicle_id":
        print(f"[{stamp}] self vehicle entity id: {payload.get('vehicle_id')}")
    elif event_type == "replay_recording_started":
        print(f"[{stamp}] replay recording started")
    elif event_type == "replay_recording_stopped":
        print(f"[{stamp}] replay recording stopped")
    elif event_type == "battle_state" and payload.get("state") in {"UNLOADED", "LEAVE", "WAIT"}:
        print(f"[{stamp}] state: {payload.get('state')}")
    elif event_type == "self_vehicle_left_world":
        print(f"[{stamp}] self vehicle left world")
    elif event_type in {"module_damaged", "module_destroyed"}:
        print(
            f"[{stamp}] module {payload.get('module')} level {payload.get('module_level')} "
            f"({event_type}, attribution unknown)"
        )


def cmd_watch(args: argparse.Namespace) -> int:
    from .watcher import Watcher

    settings = _settings(args)
    try:
        watcher = Watcher(settings, on_event=_console_event)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    dashboard = None
    if settings.ui:
        from .dashboard import LiveDashboard

        try:
            dashboard = LiveDashboard(
                run_dir=watcher.base_dir,
                source_log=watcher.tailer.path,
                port=settings.ui_port,
                open_browser=settings.ui_open_browser,
            )
            dashboard.start()
        except Exception as exc:  # noqa: BLE001 - clear startup error
            print(f"error: live dashboard failed to start: {exc}", file=sys.stderr)
            watcher.tailer.close()
            watcher._close_file_watch()
            return 2
        watcher.attach_dashboard(dashboard)
    print(f"watching log: {watcher.tailer.path}")
    print(f"run directory: {watcher.base_dir}")
    if dashboard is not None and dashboard.url:
        print(f"live dashboard: {dashboard.url}")
    print("press Ctrl+C to stop")
    try:
        result = watcher.run()
    finally:
        if dashboard is not None:
            dashboard.stop()
    print()
    print(f"stopped: {result['stop_reason']}")
    print(f"battles finalized: {len(result['battles'])}")
    for battle_id in result["battles"]:
        print(f"  - {battle_id}")
    print(f"run summary: {Path(result['run_dir']) / 'run_summary.json'}")
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    from .scanner import scan_all, scan_log

    settings = _settings(args)
    try:
        if args.all:
            reports = scan_all(settings)
        elif args.log is not None:
            reports = [scan_log(args.log, settings, associate_artifacts=not args.no_artifacts)]
        else:
            sources = resolve_sources(settings)
            if sources["log_path"] is None:
                print("error: no log found; pass --log", file=sys.stderr)
                return 2
            reports = [
                scan_log(
                    sources["log_path"], settings, associate_artifacts=not args.no_artifacts
                )
            ]
    except (FileNotFoundError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(reports, ensure_ascii=False, indent=2, default=str))
        return 0
    for report in reports:
        print(f"log        : {report['source_log']}")
        print(f"output     : {report['base_dir']}")
        print(f"lines      : {report['lines_scanned']}")
        print(f"battles    : {report['battles_found']}")
        print(f"templates  : {report['templates']['unique']} unique / {report['templates']['lines_seen']} lines")
        for battle in report["battles"]:
            print(
                f"  - {battle['battle_id']} mode={battle['mode']} map={battle['map']} "
                f"events={battle['events']} validation={battle['validation_status']}"
            )
        print()
    return 0


def cmd_inspect(args: argparse.Namespace) -> int:
    path = args.battle_dir
    summary_path = path / "summary.json" if path.is_dir() else path
    if not summary_path.is_file():
        print(f"error: summary not found: {summary_path}", file=sys.stderr)
        return 2
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    battle_dir = args.battle_dir
    summary_path = battle_dir / "summary.json" if battle_dir.is_dir() else battle_dir
    if not summary_path.is_file():
        print(f"error: summary not found: {summary_path}", file=sys.stderr)
        return 2
    if not args.replay_json.is_file():
        print(f"error: decoded replay JSON not found: {args.replay_json}", file=sys.stderr)
        return 2
    try:
        result = load_and_compare(
            summary_path, args.replay_json, tolerance_seconds=args.tolerance
        )
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: comparison failed: {exc}", file=sys.stderr)
        return 2
    output = args.output or summary_path.parent / "comparison.json"
    write_comparison(output, result)
    print(f"battle      : {result['battle_id']}")
    print(f"comparison  : {output}")
    print(f"summary     : {result['summary']}")
    for item in result["comparisons"]:
        print(f"  - {item['field']:24s} {item['status']}")
    if result["mismatched_fields"]:
        print(f"mismatches  : {', '.join(result['mismatched_fields'])}")
    return 0


def cmd_movement(args: argparse.Namespace) -> int:
    from .movement import (
        MovementError,
        MovementUnavailable,
        prepare_movement_for_battle,
    )

    battle_dir = args.battle_dir
    if not battle_dir.is_dir():
        print(f"error: battle directory not found: {battle_dir}", file=sys.stderr)
        return 2
    replay = args.replay
    decoded_dir = args.decoded_dir
    if decoded_dir is None and (replay is None or not replay.is_file()):
        print(
            "error: pass --replay <file.tbreplay> or --decoded-dir <decoded replay dir>",
            file=sys.stderr,
        )
        return 2
    try:
        result = prepare_movement_for_battle(
            battle_dir=battle_dir,
            replay_path=replay,
            decoded_root=args.decoded_root,
            decoded_dir=decoded_dir,
            python_exe=args.python,
            timeout=args.timeout,
        )
    except (MovementUnavailable, MovementError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    payload = result["payload"]
    track = payload["track"]
    player = payload.get("player") or {}
    alignment = payload.get("time_alignment") or {}
    summary = payload.get("marker_summary") or {}
    print(f"battle      : {payload['battle_id']}")
    print(
        f"player      : {player.get('nickname') or '—'} / "
        f"{player.get('tank_name') or '—'} (entity {player.get('entity_id')})"
    )
    print(f"map         : {payload.get('map')}")
    print(
        f"track       : {track['point_count']} points, "
        f"{track['first_time']}..{track['last_time']} s, "
        f"{track['planar_path_length_m']} m (X/Z)"
    )
    print(
        f"markers     : {summary.get('total', 0)} "
        f"{json.dumps(summary.get('by_category') or {}, ensure_ascii=False)}"
    )
    print(
        f"alignment   : {alignment.get('method')} "
        f"({alignment.get('origin_at')}, provenance {alignment.get('provenance')})"
    )
    print(f"movement    : {result['movement_path']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wotb-telemetry",
        description="Read-only WoT Blitz live source discovery prototype",
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    discover = sub.add_parser("discover", help="show install, log, artifacts and field availability")
    _add_common(discover)
    discover.add_argument("--json", action="store_true")
    discover.set_defaults(func=cmd_discover)

    watch = sub.add_parser("watch", help="tail the live log and record battles")
    _add_common(watch)
    watch.add_argument("--from-start", action="store_true", help="process the whole existing log first")
    watch.add_argument("--backfill-lines", type=int, default=5000)
    watch.add_argument(
        "--poll",
        dest="poll_seconds",
        type=float,
        default=0.25,
        help="fallback log poll interval in seconds (default 0.25)",
    )
    watch.add_argument(
        "--fast-poll",
        dest="fast_poll_seconds",
        type=float,
        default=0.005,
        help=(
            "active-log size check interval in seconds (default 0.005; "
            "0 disables fast polling while keeping directory notifications)"
        ),
    )
    watch.add_argument(
        "--no-file-watch",
        dest="file_watch",
        action="store_false",
        default=True,
        help="disable low-latency file watching (directory events + fast polling); use --poll only",
    )
    watch.add_argument(
        "--ui",
        action="store_true",
        help="serve a local live web dashboard and open it in the browser",
    )
    watch.add_argument(
        "--ui-port",
        type=int,
        default=8765,
        help="live dashboard port on 127.0.0.1 (default 8765; 0 picks a free port)",
    )
    watch.add_argument(
        "--no-browser",
        action="store_true",
        help="with --ui, print the dashboard URL but do not open a browser",
    )
    watch.add_argument("--duration", type=float, default=None, help="stop after N seconds")
    watch.add_argument("--artifact-grace", type=float, default=12.0)
    watch.add_argument("--hash-artifacts", action="store_true", help="hash replay/results after close")
    watch.add_argument("--include-existing-artifacts", action="store_true")
    watch.add_argument("--idle-exit", type=float, default=None)
    watch.add_argument("--offset-seconds", type=int, default=None)
    watch.add_argument(
        "--no-replay-decode",
        dest="replay_decode",
        action="store_false",
        default=True,
        help=(
            "after a battle closes, do not run the separate post-battle replay "
            "decoder to build the movement square"
        ),
    )
    watch.add_argument(
        "--no-live-replay",
        dest="live_replay",
        action="store_false",
        default=True,
        help=(
            "do not incrementally read the preliminary recording data.replay "
            "during a battle (live positions stay unavailable until post-battle decode)"
        ),
    )
    watch.add_argument(
        "--live-poll",
        dest="live_poll_seconds",
        type=float,
        default=0.5,
        help="stat/poll interval for the live recording file in seconds (default 0.5)",
    )
    watch.add_argument(
        "--live-publish",
        dest="live_publish_seconds",
        type=float,
        default=1.0,
        help="minimum seconds between live dashboard payload updates (default 1.0)",
    )
    watch.add_argument(
        "--live-export",
        dest="live_export_seconds",
        type=float,
        default=10.0,
        help="minimum seconds between gated live artifact exports (default 10.0)",
    )
    watch.set_defaults(func=cmd_watch)

    scan = sub.add_parser("scan", help="offline scan of historical logs")
    _add_common(scan)
    scan.add_argument("--all", action="store_true", help="scan every blitz log in the data dir")
    scan.add_argument("--no-artifacts", action="store_true", help="skip replay/results association")
    scan.add_argument("--json", action="store_true")
    scan.set_defaults(func=cmd_scan)

    inspect = sub.add_parser("inspect", help="print a battle summary.json")
    inspect.add_argument("battle_dir", type=Path)
    inspect.set_defaults(func=cmd_inspect)

    compare = sub.add_parser(
        "compare", help="compare a closed live battle with post-battle decoded replay JSON"
    )
    compare.add_argument("battle_dir", type=Path, help="battle directory or summary.json")
    compare.add_argument(
        "--replay-json",
        type=Path,
        required=True,
        help="battle.json produced by the separate post-battle replay decoder",
    )
    compare.add_argument(
        "--output",
        type=Path,
        default=None,
        help="comparison JSON path (default: comparison.json beside summary.json)",
    )
    compare.add_argument(
        "--tolerance",
        type=float,
        default=1.0,
        help="timestamp alignment tolerance in seconds (default 1.0)",
    )
    compare.set_defaults(func=cmd_compare)

    movement = sub.add_parser(
        "movement",
        help=(
            "post-battle movement square data: decode a replay (or reuse a decoded "
            "directory) and write movement.json beside the battle summary"
        ),
    )
    movement.add_argument("battle_dir", type=Path, help="closed battle directory")
    movement.add_argument(
        "--replay",
        type=Path,
        default=None,
        help=".tbreplay file retained after the battle; decoded via blitz_replay",
    )
    movement.add_argument(
        "--decoded-dir",
        type=Path,
        default=None,
        help="reuse an existing decoded replay directory (battle.json + movement.csv)",
    )
    movement.add_argument(
        "--decoded-root",
        type=Path,
        default=None,
        help=(
            "directory where --replay decoding writes its output "
            "(default: <battle_dir>/replay_decoded)"
        ),
    )
    movement.add_argument(
        "--python",
        default=None,
        help="Python interpreter for the post-battle decoder (default: current)",
    )
    movement.add_argument(
        "--timeout",
        type=float,
        default=180.0,
        help="decoder timeout in seconds (default 180)",
    )
    movement.set_defaults(func=cmd_movement)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))
