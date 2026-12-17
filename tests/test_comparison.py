from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone

from wotb_telemetry.comparison import compare_battle


def _live_summary() -> dict:
    return {
        "battle_id": "20261215T100949.301Z_training",
        "status": "complete",
        "close_reason": "unloaded",
        "validation_status": "pass",
        "timeline": {
            "created_at": {"value": "2026-12-15T10:09:49.301Z"},
            "loaded_at": {"value": "2026-12-15T10:09:56.519Z"},
            "replay_record_started_at": {"value": "2026-12-15T10:09:49.301Z"},
            "wait_at": {"value": "2026-12-15T10:11:52.036Z"},
            "replay_record_stopped_at": {"value": "2026-12-15T10:11:52.800Z"},
            "leave_at": {"value": "2026-12-15T10:11:52.932Z"},
            "unloaded_at": {"value": "2026-12-15T10:11:56.620Z"},
        },
        "durations": {
            "battle_seconds": {"value": 122.735},
            "replay_recording_seconds": {"value": 123.499},
        },
        "session": {
            "mode": {"value": "training"},
            "map": {"value": "canyon"},
            "self_vehicle_id": {"value": 1075212660},
            "team_id": {"value": 1},
            "observer_mode": {"value": 0},
            "modules": {"value": {}},
        },
        "events": {"types": {"module_damaged": 0, "battle_created": 1}},
        "arena": {"arena_unique_id": 4622112938099020270},
    }


def _replay_battle() -> dict:
    start = int(datetime(2026, 12, 15, 10, 9, 56, tzinfo=timezone.utc).timestamp())
    return {
        "arena_unique_id": 4622112938099020270,
        "meta": {
            "version": "26.12.1_ruby",
            "playerName": "MrAsasin243",
            "battleStartTime": str(start),
            "playerVehicleName": "E50_Ausf_M",
            "mapName": "canyon",
            "arenaUniqueId": "4622112938099020270",
            "battleDuration": 116.65327,
        },
        "arena_events": [
            {"kind": "mode_config", "data": {"17": {"5": "training"}}},
        ],
        "players": [
            {
                "entity_id": 1075212660,
                "nickname": "MrAsasin243",
                "team": 1,
                "tank_name": "E50_Ausf_M",
                "is_recorder": True,
                "initial_hp": 2100,
                "final_hp": 2100,
                "destroyed": False,
                "stats": {
                    "shots": 4,
                    "hits": 0,
                    "damage_dealt": 0,
                    "damage_received": 0,
                    "kills": 0,
                    "deaths": 0,
                },
            }
        ],
        "teams": {"winner_team": None, "finish_reason_name": "destroying team"},
        "validation": {
            "results_available": True,
            "damage_dealt_match": True,
            "damage_received_match": True,
            "shots_replay": 4,
            "hits_replay": 0,
            "kills": 0,
        },
    }


def _statuses(result: dict) -> dict[str, str]:
    return {item["field"]: item["status"] for item in result["comparisons"]}


class ComparisonTests(unittest.TestCase):
    def test_matching_live_battle_and_replay(self) -> None:
        result = compare_battle(_live_summary(), _replay_battle())
        statuses = _statuses(result)
        self.assertEqual(statuses["arena_unique_id"], "match")
        self.assertEqual(statuses["map"], "match")
        self.assertEqual(statuses["mode"], "match")
        self.assertEqual(statuses["self_vehicle_entity_id"], "match")
        self.assertEqual(statuses["team_id"], "match")
        self.assertEqual(statuses["battle_start"], "consistent")
        self.assertEqual(statuses["battle_end"], "consistent")
        self.assertEqual(statuses["battle_duration"], "definition_differs")
        self.assertEqual(statuses["module_events"], "unverified")
        self.assertEqual(statuses["replay_only_gameplay"], "live_unavailable")
        self.assertEqual(result["mismatched_fields"], [])
        start = next(i for i in result["comparisons"] if i["field"] == "battle_start")
        self.assertAlmostEqual(start["deltas_seconds"]["replay_start_minus_loaded_seconds"], -0.519)
        self.assertAlmostEqual(start["deltas_seconds"]["replay_start_minus_created_seconds"], 6.699)
        json.dumps(result)

    def test_map_mismatch_is_reported(self) -> None:
        replay = _replay_battle()
        replay["meta"]["mapName"] = "savanna"
        result = compare_battle(_live_summary(), replay)
        self.assertEqual(_statuses(result)["map"], "mismatch")
        self.assertIn("map", result["mismatched_fields"])

    def test_missing_replay_timestamps_do_not_create_false_mismatch(self) -> None:
        live = _live_summary()
        live["arena"]["arena_unique_id"] = None
        replay = _replay_battle()
        replay["meta"].pop("battleStartTime")
        replay["meta"].pop("battleDuration")
        result = compare_battle(live, replay)
        statuses = _statuses(result)
        self.assertEqual(statuses["arena_unique_id"], "live_unavailable")
        self.assertEqual(statuses["battle_start"], "post_battle_unavailable")
        self.assertEqual(statuses["battle_end"], "post_battle_unavailable")
        self.assertEqual(result["mismatched_fields"], [])


if __name__ == "__main__":
    unittest.main()
