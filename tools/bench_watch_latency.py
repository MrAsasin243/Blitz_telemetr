"""Synthetic latency benchmark for the live watcher wake-up paths.

The writer keeps a synthetic log open and appends event-producing lines at a
fixed interval, comparable to a client holding its diagnostic log open. The
benchmark measures two latencies per line:

- receive: from the completed log write to the watcher's ``on_event`` callback;
- persisted: from the completed log write to ``events.jsonl`` write completion.

No game files, processes, replays, or results are touched. Everything runs in a
temporary directory. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from wotb_telemetry.config import Settings  # noqa: E402
from wotb_telemetry.watcher import Watcher  # noqa: E402

MODES = (
    ("event_plus_fast_poll", {"file_watch": True, "fast_poll_seconds": 0.005, "poll_seconds": 0.25}),
    ("directory_events_only", {"file_watch": True, "fast_poll_seconds": 0.0, "poll_seconds": 0.25}),
    ("poll_250ms_only", {"file_watch": False, "poll_seconds": 0.25}),
)

SETUP_LINES = (
    ("battle", "Game mode: training"),
    ("legacy", "SetBattleState CREATED"),
    ("battle", "Battle started on map: savanna"),
    ("battle", "    vehicleId: 0 -> 1087801153"),
    ("battle", "    teamId: 0 -> 2"),
    ("legacy", "SetBattleState LOADED"),
)

MEASURED_LINES = (
    ("battle", "[Damaged] modules: left_track - 2"),
    ("battle", "VehicleGameLogic::onLeaveWorld id: 20 isPlayer: 0"),
)


def log_time(moment: datetime) -> str:
    return f"{moment:%H:%M:%S.%f}"[:-3] + "Z"


def source_line(tag: str, message: str) -> str:
    return f"{log_time(datetime.now(timezone.utc))} [I] [{tag}] {message}\n"


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, int(round(fraction * (len(ordered) - 1)))))
    return ordered[index]


def summarize(values: list[float]) -> dict[str, float | int]:
    return {
        "count": len(values),
        "min_ms": round(min(values), 3),
        "median_ms": round(statistics.median(values), 3),
        "p95_ms": round(percentile(values, 0.95), 3),
        "max_ms": round(max(values), 3),
    }


def run_mode(
    name: str,
    options: dict[str, object],
    events: int,
    interval: float,
) -> dict[str, object]:
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        data = root / "data"
        data.mkdir()
        log = data / "blitz-logs_20261215100000.txt"
        log.write_text("", encoding="utf-8")
        settings = Settings(
            install_dir=root / "missing_install",
            data_dir=data,
            log_path=log,
            output_dir=root / "out",
            snapshot_seconds=10.0,
            artifact_seconds=10.0,
            process_seconds=10.0,
            heartbeat_seconds=10.0,
            backfill_lines=0,
            artifact_grace_seconds=0.0,
            **options,
        )

        receive_times: dict[int, list[float]] = {}
        persisted_times: dict[int, list[float]] = {}

        def on_event(event) -> None:
            receive_times.setdefault(event.source.line_no, []).append(
                time.perf_counter()
            )

        watcher = Watcher(settings, on_event=on_event)
        original_write = watcher.recorder.write_event

        def timed_write(event) -> None:
            original_write(event)
            persisted_times.setdefault(event.source.line_no, []).append(
                time.perf_counter()
            )

        watcher.event_buffer.sink = timed_write

        outcome: dict[str, object] = {}
        errors: list[BaseException] = []
        max_seconds = 0.75 + events * interval + 1.5

        def run_watcher() -> None:
            try:
                outcome["result"] = watcher.run(max_seconds=max_seconds)
            except BaseException as exc:  # pragma: no cover - reported below
                errors.append(exc)

        thread = threading.Thread(target=run_watcher, daemon=True)
        thread.start()
        deadline = time.monotonic() + 2.0
        while thread.is_alive() and watcher.poll_count < 1 and time.monotonic() < deadline:
            time.sleep(0.002)

        write_times: dict[int, float] = {}
        write_order: list[int] = []
        with log.open("a", encoding="utf-8", newline="\n") as handle:
            for tag, message in SETUP_LINES:
                handle.write(source_line(tag, message))
            handle.flush()
            setup_deadline = time.monotonic() + 2.0
            while (
                thread.is_alive()
                and watcher.recorder.battle_count < 1
                and time.monotonic() < setup_deadline
            ):
                time.sleep(0.002)
            line_no = len(SETUP_LINES)
            for index in range(events):
                time.sleep(interval)
                tag, message = MEASURED_LINES[index % len(MEASURED_LINES)]
                line_no += 1
                handle.write(source_line(tag, message))
                handle.flush()
                write_times[line_no] = time.perf_counter()
                write_order.append(line_no)
            received_deadline = time.monotonic() + 1.5
            while time.monotonic() < received_deadline:
                if all(
                    line_no in persisted_times
                    for line_no in write_order
                ):
                    break
                time.sleep(0.002)

        thread.join(timeout=max_seconds + 2.0)
        if thread.is_alive():
            watcher._close_file_watch()
        if errors:
            raise errors[0]
        missing = [
            line_no
            for line_no in write_order
            if line_no not in receive_times or line_no not in persisted_times
        ]
        if missing:
            raise RuntimeError(f"{name}: events missing for lines {missing}")
        receive_latencies = [
            (receive_times[line_no][0] - write_times[line_no]) * 1000.0
            for line_no in write_order
        ]
        persisted_latencies = [
            (persisted_times[line_no][0] - write_times[line_no]) * 1000.0
            for line_no in write_order
        ]
        result = outcome.get("result", {})
        tails = result.get("stats", {}).get("tail", {}) if result else {}
        return {
            "mode": name,
            "options": options,
            "events_measured": len(write_order),
            "receive_latency": summarize(receive_latencies),
            "persist_latency": summarize(persisted_latencies),
            "tail": {
                key: tails.get(key)
                for key in (
                    "file_watch_enabled",
                    "file_watch_supported",
                    "fast_poll_seconds",
                    "file_watch_wakeups",
                    "fast_poll_wakeups",
                    "wait_timeouts",
                    "file_watch_fallbacks",
                    "file_watch_error",
                )
            },
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", type=int, default=40)
    parser.add_argument("--interval", type=float, default=0.05)
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument(
        "--mode",
        action="append",
        choices=[item[0] for item in MODES],
        help="run only the named mode (repeatable)",
    )
    args = parser.parse_args()
    selected = [item for item in MODES if not args.mode or item[0] in args.mode]
    results = []
    for name, options in selected:
        results.append(run_mode(name, options, args.events, args.interval))
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "python": sys.version.split()[0],
        "events_per_mode": args.events,
        "interval_seconds": args.interval,
        "results": results,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    print(text)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
