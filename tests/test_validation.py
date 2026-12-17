from __future__ import annotations

import unittest
from datetime import datetime, timezone
from pathlib import Path

from wotb_telemetry.models import BattleSession, Phase
from wotb_telemetry.util import iso_utc
from wotb_telemetry.validation import latency_stats, percentile, validate_battle

NOW = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)


def make_session(**overrides) -> BattleSession:
    session = BattleSession(
        battle_id="20261215T100000.000Z_regular",
        log_path=Path("blitz-logs_test.txt"),
        log_mtime=NOW,
        created_at=NOW,
        received_at=NOW,
    )
    for key, value in overrides.items():
        setattr(session, key, value)
    return session


def event_meta(
    event_type: str,
    phase: Phase,
    *,
    event_id: str,
    seconds: float,
    delivery: str = "offline_scan",
    payload: dict | None = None,
) -> dict:
    return {
        "event_id": event_id,
        "event_type": event_type,
        "phase": phase.value,
        "occurred_at": iso_utc(datetime.fromtimestamp(NOW.timestamp() + seconds, tz=timezone.utc)),
        "delivery": delivery,
        "payload": payload or {},
    }


def healthy_events() -> list[dict]:
    return [
        event_meta("battle_created", Phase.CREATED, event_id="1", seconds=0),
        event_meta("battle_started", Phase.CREATED, event_id="2", seconds=0.1),
        event_meta("self_vehicle_id", Phase.CREATED, event_id="3", seconds=0.2),
        event_meta("battle_state", Phase.LOADING, event_id="4", seconds=1),
        event_meta("battle_state", Phase.LOADED, event_id="5", seconds=5),
        event_meta(
            "module_damaged",
            Phase.LOADED,
            event_id="6",
            seconds=10,
            payload={"attribution": "unknown"},
        ),
        event_meta("battle_state", Phase.LEAVING, event_id="7", seconds=20),
        event_meta("battle_state", Phase.ENDING, event_id="8", seconds=20.1),
        event_meta("battle_state", Phase.UNLOADING, event_id="9", seconds=21),
        event_meta("battle_state", Phase.UNLOADED, event_id="10", seconds=21.1),
    ]


def healthy_session() -> BattleSession:
    return make_session(
        status="complete",
        closed_reason="unloaded",
        unloaded_at=datetime.fromtimestamp(NOW.timestamp() + 21.1, tz=timezone.utc),
        self_vehicle_id=1087801153,
        first_line_no=10,
        last_line_no=30,
    )


class ValidationTests(unittest.TestCase):
    def test_healthy_offline_battle_passes(self) -> None:
        events = healthy_events()
        report = validate_battle(
            healthy_session(),
            events,
            raw_line_count=21,
            event_types=[item["event_type"] for item in events],
            latencies=[],
            snapshot_count=0,
        )
        self.assertEqual(report["status"], "pass", report)
        self.assertIn("snapshots_present", report["informational"])

    def test_missing_created_event_fails(self) -> None:
        events = [item for item in healthy_events() if item["event_type"] != "battle_created"]
        report = validate_battle(
            healthy_session(),
            events,
            raw_line_count=21,
            event_types=[item["event_type"] for item in events],
            latencies=[],
            snapshot_count=0,
        )
        self.assertEqual(report["status"], "fail")
        self.assertIn("battle_created", report["failed"])

    def test_missing_self_id_fails(self) -> None:
        session = healthy_session()
        session.self_vehicle_id = None
        report = validate_battle(
            session,
            healthy_events(),
            raw_line_count=21,
            event_types=[item["event_type"] for item in healthy_events()],
            latencies=[],
            snapshot_count=0,
        )
        self.assertEqual(report["status"], "fail")
        self.assertIn("self_vehicle_identity", report["failed"])

    def test_module_attribution_must_stay_unknown(self) -> None:
        events = healthy_events()
        module = next(item for item in events if item["event_type"] == "module_damaged")
        module["payload"]["attribution"] = "player"
        report = validate_battle(
            healthy_session(),
            events,
            raw_line_count=21,
            event_types=[item["event_type"] for item in events],
            latencies=[],
            snapshot_count=0,
        )
        self.assertEqual(report["status"], "fail")
        self.assertIn("module_attribution_not_invented", report["failed"])

    def test_live_battle_without_snapshots_warns(self) -> None:
        events = healthy_events()
        for item in events:
            item["delivery"] = "live_tail"
        report = validate_battle(
            healthy_session(),
            events,
            raw_line_count=21,
            event_types=[item["event_type"] for item in events],
            latencies=[120.0],
            snapshot_count=0,
        )
        self.assertEqual(report["status"], "warn")
        self.assertIn("snapshots_present", report["failed"])

    def test_negative_latency_warns(self) -> None:
        report = validate_battle(
            healthy_session(),
            healthy_events(),
            raw_line_count=21,
            event_types=[item["event_type"] for item in healthy_events()],
            latencies=[10.0, -1.0],
            snapshot_count=3,
        )
        self.assertEqual(report["status"], "warn")
        self.assertIn("latency_nonnegative", report["failed"])

    def test_incomplete_battle_only_warns(self) -> None:
        session = healthy_session()
        session.status = "incomplete"
        session.closed_reason = "interrupted"
        session.unloaded_at = None
        report = validate_battle(
            session,
            healthy_events()[:-1],
            raw_line_count=21,
            event_types=[item["event_type"] for item in healthy_events()[:-1]],
            latencies=[],
            snapshot_count=0,
        )
        self.assertEqual(report["status"], "warn")
        self.assertIn("unload_observed", report["failed"])

    def test_percentiles_and_latency_stats(self) -> None:
        self.assertIsNone(percentile([], 0.5))
        self.assertEqual(percentile([10.0], 0.95), 10.0)
        self.assertAlmostEqual(percentile([0.0, 10.0], 0.5), 5.0)
        stats = latency_stats([100.0, 200.0, 300.0])
        self.assertEqual(stats["count"], 3)
        self.assertEqual(stats["median_ms"], 200.0)
        self.assertEqual(stats["min_ms"], 100.0)
        self.assertEqual(stats["max_ms"], 300.0)


if __name__ == "__main__":
    unittest.main()
