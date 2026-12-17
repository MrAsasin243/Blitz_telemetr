from __future__ import annotations

import http.client
import json
import tempfile
import unittest
from pathlib import Path

from wotb_telemetry.dashboard import DashboardHub, LiveDashboard


class LiveReplayDashboardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.hub = DashboardHub(
            run_dir=Path("C:/tmp/live_run"),
            source_log=Path("C:/tmp/blitz-logs_live.txt"),
        )

    def tearDown(self) -> None:
        self.hub.close()

    def test_live_replay_payload_is_cached_by_battle(self) -> None:
        payload = {
            "battle_id": "battle_live",
            "status": "live",
            "tracks": {"101": {"point_count": 2, "segments": [[[0.0, 1.0, 0.0, 2.0]]]}},
            "actions": [{"type": "shot", "time": 1.0}],
        }
        status = {
            "battle_id": "battle_live",
            "status": "live",
            "updated_at": "2026-12-17T10:00:00Z",
            "provenance": "live_replay_recording",
        }
        subscriber, _backlog, _state = self.hub.subscribe(after=0)
        self.hub.publish_live_replay(status, payload)
        self.assertEqual(self.hub.get_live_replay(battle_id="battle_live"), payload)
        self.assertEqual(self.hub.get_state()["live_replay"]["status"], "live")
        kind, message = subscriber.get_nowait()
        self.assertEqual(kind, "live_replay")
        self.assertEqual(message["status"]["battle_id"], "battle_live")

    def test_live_replay_status_is_returned_without_payload(self) -> None:
        status = {
            "battle_id": "battle_waiting",
            "status": "waiting_for_recording",
            "reason": "waiting",
            "provenance": "unavailable",
        }
        self.hub.publish_live_replay(status)
        self.assertEqual(self.hub.get_live_replay(battle_id="battle_waiting"), status)
        self.assertEqual(self.hub.get_live_replay(battle_id="unknown")["status"], "unavailable")


class LiveReplayDashboardHttpTests(unittest.TestCase):
    def test_api_endpoint_and_panel_are_served(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            dashboard = LiveDashboard(
                run_dir=root / "run",
                source_log=root / "blitz-logs.txt",
                port=0,
                open_browser=False,
            )
            dashboard.start()
            try:
                payload = {
                    "battle_id": "battle_http",
                    "status": "live",
                    "tracks": {"101": {"point_count": 1, "segments": [[[0, 0, 0, 0]]]}},
                }
                dashboard.publish_live_replay(
                    {"battle_id": "battle_http", "status": "live", "updated_at": "v1"},
                    payload=payload,
                )
                connection = http.client.HTTPConnection("127.0.0.1", dashboard.port, timeout=5)
                try:
                    connection.request("GET", "/api/live-replay?battle_id=battle_http")
                    response = connection.getresponse()
                    received = json.loads(response.read().decode("utf-8"))
                    self.assertEqual(response.status, 200)
                    self.assertEqual(received, payload)
                    connection.request("GET", "/")
                    page_response = connection.getresponse()
                    page = page_response.read().decode("utf-8")
                    self.assertEqual(page_response.status, 200)
                    self.assertIn('id="live-replay-panel"', page)
                    self.assertIn('id="lr-tank-select"', page)
                    self.assertIn('id="lr-canvas"', page)
                finally:
                    connection.close()
            finally:
                dashboard.stop()


if __name__ == "__main__":
    unittest.main()
