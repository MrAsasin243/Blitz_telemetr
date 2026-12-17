from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from wotb_telemetry.config import Settings
from wotb_telemetry.watcher import Watcher


def log_time(moment: datetime) -> str:
    return f"{moment:%H:%M:%S.%f}"[:-3] + "Z"


def write_open_battle_log(path: Path, start: datetime) -> None:
    lines = [
        ("battle", "Game mode: regular"),
        ("legacy", "SetBattleState CREATED"),
        ("battle", "Battle started on map: savanna"),
        ("battle", "    vehicleId: 0 -> 1087801153"),
        ("battle", "    observerMode: 0 -> 0"),
        ("battle", "    teamId: 0 -> 2"),
        ("legacy", "SetBattleState LOADING"),
        ("battle", "ArenaController::LoadGameScene begins"),
        ("battle", "ArenaController::LoadGameScene ends"),
        ("legacy", "SetBattleState LOADED"),
        ("battle", "PlayerDamageStatisticsController::OnGameLogicComes"),
        ("base", "Preloaded resources for battle"),
        ("battle", "[Damaged] modules: left_track - 2"),
        ("replay", "ReplayRecorder::StartRecording"),
    ]
    content = []
    for index, (tag, message) in enumerate(lines):
        moment = start + timedelta(seconds=index * 0.2)
        content.append(f"{log_time(moment)} [I] [{tag}] {message}")
    path.write_text("\n".join(content) + "\n", encoding="utf-8")


class WatcherBackfillTests(unittest.TestCase):
    def test_watcher_adopts_an_open_battle_from_backfill(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            data = root / "data"
            data.mkdir()
            log = data / "blitz-logs_20261215100000.txt"
            write_open_battle_log(
                log, datetime.now(timezone.utc).replace(microsecond=0)
            )
            settings = Settings(
                install_dir=root / "missing_install",
                data_dir=data,
                log_path=log,
                output_dir=root / "out",
                poll_seconds=0.05,
                snapshot_seconds=0.05,
                backfill_lines=5000,
            )
            watcher = Watcher(settings)
            result = watcher.run(max_seconds=0.2)

            self.assertEqual(result["stop_reason"], "duration_reached")
            self.assertEqual(len(result["battles"]), 1)
            run_dir = Path(result["run_dir"])
            battle_id = result["battles"][0]
            battle_dir = run_dir / "battles" / battle_id

            diagnostics = [
                json.loads(line)
                for line in (run_dir / "diagnostics.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
            ]
            kinds = [item["kind"] for item in diagnostics]
            self.assertIn("backfill_adopting_open_battle", kinds)

            events = [
                json.loads(line)
                for line in (battle_dir / "events.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
            ]
            created = next(
                item for item in events if item["event_type"] == "battle_created"
            )
            self.assertEqual(created["delivery"], "backfill")
            self.assertTrue(
                all(item["delivery"] == "backfill" for item in events), events
            )

            raw_meta = [
                json.loads(line)
                for line in (battle_dir / "raw_meta.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
            ]
            self.assertEqual(len(raw_meta), 14)
            self.assertTrue(all(item["delivery"] == "backfill" for item in raw_meta))

            summary = json.loads(
                (battle_dir / "summary.json").read_text(encoding="utf-8")
            )
            self.assertEqual(summary["status"], "incomplete")
            self.assertEqual(summary["close_reason"], "interrupted")
            self.assertEqual(summary["session"]["mode"]["value"], "regular")
            self.assertEqual(summary["session"]["map"]["value"], "savanna")
            self.assertEqual(summary["session"]["self_vehicle_id"]["value"], 1087801153)
            self.assertEqual(summary["session"]["team_id"]["value"], 2)

            manifest = json.loads(
                (run_dir / "run.json").read_text(encoding="utf-8")
            )
            self.assertEqual(manifest["status"], "duration_reached")
            self.assertEqual(manifest["source_log"], str(log))
            self.assertEqual(manifest["totals"]["battles_started"], 1)
            self.assertTrue((run_dir / "run_summary.json").is_file())


class WatcherFileWatchTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Win32 change notifications only")
    def test_appended_line_wakes_watcher_before_fallback_poll(self) -> None:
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
                poll_seconds=2.0,
                snapshot_seconds=10.0,
                artifact_seconds=10.0,
                process_seconds=10.0,
                heartbeat_seconds=10.0,
                backfill_lines=0,
            )
            watcher = Watcher(settings)
            if not watcher.file_watch_supported:
                watcher._close_file_watch()
                self.skipTest(f"file watch unavailable: {watcher.file_watch_error}")

            outcome: dict[str, object] = {}
            errors: list[BaseException] = []

            def run_watcher() -> None:
                try:
                    outcome["result"] = watcher.run(max_seconds=1.5)
                except BaseException as exc:  # pragma: no cover - reported below
                    errors.append(exc)

            thread = threading.Thread(target=run_watcher, daemon=True)
            thread.start()
            deadline = time.monotonic() + 2.0
            while (
                thread.is_alive()
                and watcher.poll_count < 1
                and time.monotonic() < deadline
            ):
                time.sleep(0.005)
            self.assertGreaterEqual(watcher.poll_count, 1)

            stamp = log_time(datetime.now(timezone.utc))
            started = time.monotonic()
            elapsed: float | None = None
            # Keep the log handle open, like the game client does. Windows may
            # defer directory notifications for open-file writes, so either the
            # notifier or the fast stat check must detect the append.
            with log.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(f"{stamp} [I] [base] wake probe\n")
                handle.flush()
                while time.monotonic() - started < 1.0:
                    if watcher.tail_stats.lines >= 1:
                        elapsed = time.monotonic() - started
                        break
                    time.sleep(0.001)
            thread.join(timeout=3.0)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
            self.assertIsNotNone(elapsed, "watcher did not receive the appended line")
            self.assertLess(elapsed, 0.5)

            result = outcome["result"]
            self.assertEqual(result["stop_reason"], "duration_reached")
            run_dir = Path(result["run_dir"])
            diagnostics = [
                json.loads(line)
                for line in (run_dir / "diagnostics.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
            ]
            watch_start = next(
                item for item in diagnostics if item["kind"] == "file_watch_started"
            )
            self.assertTrue(watch_start["supported"], watch_start)

            summary = json.loads(
                (run_dir / "run_summary.json").read_text(encoding="utf-8")
            )
            tail = summary["tail"]
            self.assertTrue(tail["file_watch_enabled"])
            self.assertTrue(tail["file_watch_supported"])
            self.assertGreaterEqual(
                tail["file_watch_wakeups"] + tail["fast_poll_wakeups"], 1
            )

    @unittest.skipUnless(os.name == "nt", "Win32 change notifications only")
    def test_rotated_log_is_followed_before_fallback_poll(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            data = root / "data"
            data.mkdir()
            old_log = data / "blitz-logs_20261215100000.txt"
            old_log.write_text("", encoding="utf-8")
            settings = Settings(
                install_dir=root / "missing_install",
                data_dir=data,
                log_path=old_log,
                output_dir=root / "out",
                poll_seconds=5.0,
                snapshot_seconds=10.0,
                artifact_seconds=10.0,
                process_seconds=10.0,
                heartbeat_seconds=10.0,
                backfill_lines=0,
            )
            watcher = Watcher(settings)
            if not watcher.file_watch_supported:
                watcher._close_file_watch()
                self.skipTest(f"file watch unavailable: {watcher.file_watch_error}")

            outcome: dict[str, object] = {}
            errors: list[BaseException] = []

            def run_watcher() -> None:
                try:
                    outcome["result"] = watcher.run(max_seconds=1.8)
                except BaseException as exc:  # pragma: no cover - reported below
                    errors.append(exc)

            thread = threading.Thread(target=run_watcher, daemon=True)
            thread.start()
            deadline = time.monotonic() + 2.0
            while (
                thread.is_alive()
                and watcher.poll_count < 1
                and time.monotonic() < deadline
            ):
                time.sleep(0.005)
            self.assertGreaterEqual(watcher.poll_count, 1)

            new_log = data / "blitz-logs_20261215101500.txt"
            stamp = log_time(datetime.now(timezone.utc))
            started = time.monotonic()
            new_log.write_text(
                f"{stamp} [I] [base] rotated log probe\n", encoding="utf-8"
            )
            elapsed: float | None = None
            while time.monotonic() - started < 1.0:
                if watcher.tailer.switches >= 1 and watcher.tail_stats.lines >= 1:
                    elapsed = time.monotonic() - started
                    break
                time.sleep(0.001)
            thread.join(timeout=4.0)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
            self.assertIsNotNone(elapsed, "watcher did not follow the rotated log")
            self.assertLess(elapsed, 0.5)
            self.assertEqual(watcher.tailer.path, new_log)

            result = outcome["result"]
            self.assertEqual(result["stop_reason"], "duration_reached")
            run_dir = Path(result["run_dir"])
            summary = json.loads(
                (run_dir / "run_summary.json").read_text(encoding="utf-8")
            )
            tail = summary["tail"]
            self.assertEqual(tail["log_switches"], 1)
            self.assertGreaterEqual(
                tail["file_watch_wakeups"] + tail["fast_poll_wakeups"], 1
            )

    def test_disabling_file_watch_falls_back_to_polling(self) -> None:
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
                poll_seconds=0.02,
                file_watch=False,
                snapshot_seconds=10.0,
                artifact_seconds=10.0,
                process_seconds=10.0,
                heartbeat_seconds=10.0,
                backfill_lines=0,
            )
            watcher = Watcher(settings)
            result = watcher.run(max_seconds=0.12)
            self.assertEqual(result["stop_reason"], "duration_reached")
            run_dir = Path(result["run_dir"])
            manifest = json.loads(
                (run_dir / "run.json").read_text(encoding="utf-8")
            )
            self.assertFalse(manifest["settings"]["file_watch"])
            diagnostics = [
                json.loads(line)
                for line in (run_dir / "diagnostics.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
            ]
            self.assertIn("file_watch_disabled", [item["kind"] for item in diagnostics])
            summary = json.loads(
                (run_dir / "run_summary.json").read_text(encoding="utf-8")
            )
            tail = summary["tail"]
            self.assertFalse(tail["file_watch_enabled"])
            self.assertFalse(tail["file_watch_supported"])
            self.assertGreaterEqual(tail["file_watch_fallbacks"], 1)


if __name__ == "__main__":
    unittest.main()
