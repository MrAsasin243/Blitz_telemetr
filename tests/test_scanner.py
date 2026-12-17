from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from wotb_telemetry.config import Settings
from wotb_telemetry.scanner import scan_log


def log_time(moment: datetime) -> str:
    return f"{moment:%H:%M:%S.%f}"[:-3] + "Z"


def make_log(path: Path, start: datetime) -> None:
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
        (
            "battle",
            "VehicleGameLogic::onLeaveWorld id:  1087801153 isPlayer: 1",
        ),
        ("battle", "VehiclesInBattle: player's vehicle leave world"),
        ("replay", "ReplayRecorder::StopRecording"),
        ("legacy", "SetBattleState LEAVE"),
        ("legacy", "SetBattleState WAIT"),
        ("legacy", "SetBattleState UNLOAD"),
        ("battle", "ClientArena::ClearVehicleMap size: 14"),
        ("legacy", "SetBattleState UNLOADED"),
    ]
    content = []
    for index, (tag, message) in enumerate(lines):
        moment = start + timedelta(seconds=index * 0.2)
        content.append(f"{log_time(moment)} [I] [{tag}] {message}")
    path.write_text("\n".join(content) + "\n", encoding="utf-8")


class ScannerIntegrationTests(unittest.TestCase):
    def test_scan_produces_a_complete_battle_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            data = root / "data"
            data.mkdir()
            log = data / "blitz-logs_20261215100000.txt"
            make_log(log, datetime.now(timezone.utc).replace(microsecond=0))
            settings = Settings(
                install_dir=root / "missing_install",
                data_dir=data,
                log_path=log,
                output_dir=root / "out",
            )
            report = scan_log(log, settings, associate_artifacts=False)

            self.assertEqual(report["lines_scanned"], 22)
            self.assertEqual(report["battles_found"], 1, report)
            battle = report["battles"][0]
            self.assertEqual(battle["mode"], "regular")
            self.assertEqual(battle["map"], "savanna")
            self.assertEqual(battle["status"], "complete")
            self.assertEqual(battle["validation_status"], "pass")

            battle_dir = Path(battle["directory"])
            for name in [
                "metadata.json",
                "events.jsonl",
                "events.csv",
                "modules.csv",
                "vehicles.csv",
                "summary.json",
                "validation.json",
                "diagnostics.jsonl",
                "raw.log",
                "arena.json",
            ]:
                self.assertTrue((battle_dir / name).is_file(), name)

            event_types = [
                json.loads(line)["event_type"]
                for line in (battle_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
            ]
            self.assertIn("battle_created", event_types)
            self.assertIn("battle_started", event_types)
            self.assertIn("self_vehicle_id", event_types)
            self.assertIn("module_damaged", event_types)
            self.assertIn("self_vehicle_left_world", event_types)
            self.assertIn("replay_recording_stopped", event_types)
            self.assertEqual(event_types.count("battle_created"), 1)

            summary = json.loads((battle_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["session"]["self_vehicle_id"]["value"], 1087801153)
            self.assertEqual(summary["session"]["team_id"]["value"], 2)
            self.assertFalse((battle_dir / "snapshots.jsonl").stat().st_size)

            templates = json.loads((Path(report["base_dir"]) / "templates.json").read_text(encoding="utf-8"))
            self.assertGreater(templates["lines_seen"], 0)
            self.assertIn("battle", templates["tags"])


if __name__ == "__main__":
    unittest.main()
