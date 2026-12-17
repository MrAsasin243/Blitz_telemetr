from __future__ import annotations

import http.client
import json
import queue
import socket
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from wotb_telemetry.config import Settings
from wotb_telemetry.dashboard import (
    MAX_MOVEMENT_PAYLOADS,
    SUBSCRIBER_QUEUE_SIZE,
    DashboardHub,
    LiveDashboard,
)
from wotb_telemetry.watcher import Watcher


def get_json(port: int, path: str) -> tuple[int, Any]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        body = response.read()
        return response.status, json.loads(body.decode("utf-8"))
    finally:
        connection.close()


def open_sse(port: int, path: str, *, last_event_id: int | None = None) -> tuple[
    http.client.HTTPConnection, http.client.HTTPResponse
]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"Accept": "text/event-stream"}
    if last_event_id is not None:
        headers["Last-Event-ID"] = str(last_event_id)
    connection.request("GET", path, headers=headers)
    response = connection.getresponse()
    if connection.sock is not None:
        connection.sock.settimeout(5)
    return connection, response


def read_sse_frame(
    response: http.client.HTTPResponse, deadline: float
) -> dict[str, Any]:
    """Read the next SSE frame that carries data, skipping comments/retry."""
    while True:
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting for an SSE data frame")
        fields: list[str] = []
        while True:
            raw = response.readline()
            if not raw:
                raise AssertionError("SSE stream closed before a data frame arrived")
            line = raw.decode("utf-8").rstrip("\r\n")
            if line == "":
                break
            if line.startswith(":"):
                continue
            fields.append(line)
        event = "message"
        event_id: int | None = None
        data_lines: list[str] = []
        for field in fields:
            name, _, value = field.partition(":")
            if value.startswith(" "):
                value = value[1:]
            if name == "event":
                event = value
            elif name == "id":
                event_id = int(value)
            elif name == "data":
                data_lines.append(value)
        if not data_lines:
            # retry: ... and comment-only frames are not dispatched events.
            continue
        return {
            "event": event,
            "id": event_id,
            "data": json.loads("\n".join(data_lines)),
        }


def wait_until(
    predicate: Callable[[], Any],
    *,
    timeout: float = 3.0,
    interval: float = 0.02,
    label: str = "condition",
) -> Any:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            value = predicate()
            if value:
                return value
        except Exception as exc:  # noqa: BLE001 - retried until timeout
            last_error = exc
        time.sleep(interval)
    if last_error is not None:
        raise AssertionError(f"timed out waiting for {label}") from last_error
    raise AssertionError(f"timed out waiting for {label}")


def log_time(moment: datetime) -> str:
    return f"{moment:%H:%M:%S.%f}"[:-3] + "Z"


def append_log_lines(path: Path, lines: list[tuple[str, str]], start: datetime) -> None:
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        for index, (tag, message) in enumerate(lines):
            moment = start + timedelta(milliseconds=index)
            handle.write(f"{log_time(moment)} [I] [{tag}] {message}\n")
        handle.flush()


class DashboardHubTests(unittest.TestCase):
    def test_publish_subscribe_and_history_are_ordered(self) -> None:
        hub = DashboardHub(
            run_dir=Path("C:/tmp/run_demo"),
            source_log=Path("C:/tmp/blitz-logs_demo.txt"),
            max_events=3,
        )
        for index in range(5):
            hub.publish_event({"event_type": f"evt_{index}", "payload": {}})

        history = hub.get_events(limit=10)
        self.assertEqual([item["seq"] for item in history["events"]], [3, 4, 5])
        self.assertEqual(history["seq"], 5)
        # `limit` keeps the newest matching events (tail semantics).
        self.assertEqual(
            [item["seq"] for item in hub.get_events(after=1, limit=1)["events"]],
            [5],
        )
        self.assertEqual(hub.get_events(limit=0)["events"], [])

        subscriber, backlog, state = hub.subscribe(after=4)
        self.assertEqual([item["seq"] for item in backlog], [5])
        self.assertEqual(state["seq"], 5)
        self.assertEqual(state["run"]["run_id"], "run_demo")

        record = hub.publish_event({"event_type": "evt_live", "payload": {}})
        self.assertEqual(record["seq"], 6)
        kind, payload = subscriber.get_nowait()
        self.assertEqual(kind, "event")
        self.assertEqual(payload["event_type"], "evt_live")

        hub.publish_state(
            {"active_battle": {"battle_id": "b1", "phase": "created"}}
        )
        kind, payload = subscriber.get_nowait()
        self.assertEqual(kind, "state")
        self.assertEqual(payload["active_battle"]["battle_id"], "b1")
        self.assertEqual(payload["run"]["run_dir"], str(Path("C:/tmp/run_demo")))
        self.assertEqual(payload["seq"], 6)

        snapshot = {"snapshot_type": "battle", "battle_id": "b1", "fields": {}}
        hub.publish_snapshot(snapshot)
        kind, payload = subscriber.get_nowait()
        self.assertEqual((kind, payload["snapshot_type"]), ("snapshot", "battle"))
        kind, payload = subscriber.get_nowait()
        self.assertEqual(kind, "state")
        self.assertEqual(payload["latest_snapshot"]["battle_id"], "b1")
        self.assertEqual(hub.get_snapshots(limit=10)["count"], 1)

        hub.close()
        self.assertTrue(hub.closed)
        self.assertIsNone(subscriber.get_nowait())
        self.assertEqual(hub.subscriber_count, 0)
        self.assertEqual(hub.publish_event({"event_type": "late"}), {})
        self.assertEqual(hub.seq, 6)

    def test_full_subscriber_queue_is_dropped_with_sentinel(self) -> None:
        hub = DashboardHub(
            run_dir=Path("C:/tmp/run_demo"),
            source_log=Path("C:/tmp/blitz-logs_demo.txt"),
        )
        hub.publish_event({"event_type": "seed"})
        subscriber, backlog, _state = hub.subscribe(after=1)
        self.assertEqual(backlog, [])
        self.assertEqual(hub.subscriber_count, 1)
        for index in range(SUBSCRIBER_QUEUE_SIZE):
            subscriber.put_nowait(("noise", index))

        hub.publish_event({"event_type": "overflow"})
        self.assertEqual(hub.subscriber_count, 0)
        drained = []
        while True:
            try:
                drained.append(subscriber.get_nowait())
            except queue.Empty:
                break
        self.assertEqual(drained, [None])
        events = hub.get_events(after=1, limit=10)["events"]
        self.assertEqual([item["event_type"] for item in events], ["overflow"])
        hub.close()

    def test_movement_status_and_payloads_are_bounded(self) -> None:
        hub = DashboardHub(
            run_dir=Path("C:/tmp/run_demo"),
            source_log=Path("C:/tmp/blitz-logs_demo.txt"),
        )
        subscriber, _backlog, state = hub.subscribe(after=0)
        self.assertEqual(state["movement"]["status"], "idle")
        self.assertIsNone(hub.get_movement()["battle_id"])
        self.assertEqual(hub.get_movement()["status"], "idle")

        hub.publish_movement(
            {
                "battle_id": "b1",
                "status": "decoding",
                "reason": "Разбор реплея (после боя)…",
                "provenance": "unavailable",
            }
        )
        kind, message = subscriber.get_nowait()
        self.assertEqual(kind, "movement")
        self.assertIsNone(message["payload"])
        self.assertEqual(message["status"]["status"], "decoding")
        self.assertEqual(hub.get_state()["movement"]["status"], "decoding")
        self.assertEqual(hub.get_movement(battle_id="b1")["status"], "decoding")
        other = hub.get_movement(battle_id="other")
        self.assertEqual(other["status"], "unavailable")
        self.assertEqual(other["provenance"], "unavailable")

        for index in range(MAX_MOVEMENT_PAYLOADS + 1):
            battle_id = f"b{index}"
            payload = {
                "battle_id": battle_id,
                "status": "ready",
                "track": {"points": [[0.5, 0.0, 10.0, 0.0]]},
                "event_markers": [],
            }
            hub.publish_movement(
                {
                    "battle_id": battle_id,
                    "status": "ready",
                    "provenance": "post_battle_replay_decoded",
                },
                payload=payload,
            )
            kind, message = subscriber.get_nowait()
            self.assertEqual(kind, "movement")
            self.assertEqual(message["status"]["status"], "ready")
            self.assertEqual(message["payload"]["battle_id"], battle_id)

        # Only the newest MAX_MOVEMENT_PAYLOADS payloads stay addressable.
        newest = f"b{MAX_MOVEMENT_PAYLOADS}"
        self.assertEqual(hub.get_movement(battle_id=newest)["track"]["points"], [[0.5, 0.0, 10.0, 0.0]])
        self.assertEqual(hub.get_movement()["battle_id"], newest)
        self.assertEqual(hub.get_movement(battle_id="b0")["status"], "unavailable")
        self.assertEqual(hub.get_state()["movement"]["status"], "ready")

        hub.close()
        hub.publish_movement(
            {"battle_id": "late", "status": "ready"},
            payload={"battle_id": "late", "status": "ready"},
        )
        self.assertIsNone(subscriber.get_nowait())
        self.assertEqual(hub.get_movement(battle_id="late")["status"], "unavailable")


class DashboardHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        root = Path(self._temp.name)
        self.dashboard = LiveDashboard(
            run_dir=root / "20261216T000000_watch",
            source_log=root / "blitz-logs_demo.txt",
            port=0,
            open_browser=False,
        )
        self.url = self.dashboard.start()
        self.port = self.dashboard.port
        self.addCleanup(self.dashboard.stop)

    def test_serves_html_health_state_events_and_snapshots(self) -> None:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            connection.request("GET", "/")
            response = connection.getresponse()
            body = response.read().decode("utf-8")
            self.assertEqual(response.status, 200)
            self.assertIn("text/html", response.getheader("Content-Type", ""))
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            self.assertIn("WoT Blitz", body)
            self.assertIn('id="events-body"', body)
            self.assertIn('id="time-column"', body)
            self.assertIn("syncEvents", body)
            self.assertIn("/api/stream", body)
            self.assertIn('id="mv-canvas"', body)
            self.assertIn('id="mv-slider"', body)
            self.assertIn('id="mv-filters"', body)
            self.assertIn('id="mv-event-list"', body)
            self.assertIn("applyMovementEvent", body)
            self.assertIn("ensureMovementPayload", body)
            self.assertIn('addEventListener("movement"', body)
            self.assertIn("/api/movement", body)
            for category in ("battle", "self", "log", "other"):
                self.assertIn(f'data-category="{category}"', body)

            connection.request("GET", "/api/missing")
            response = connection.getresponse()
            payload = json.loads(response.read().decode("utf-8"))
            self.assertEqual(response.status, 404)
            self.assertEqual(payload["error"], "not found")
        finally:
            connection.close()

        status, health = get_json(self.port, "/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(health["ok"])
        self.assertEqual(health["seq"], 0)
        self.assertEqual(health["run_id"], "20261216T000000_watch")

        first = self.dashboard.publish_event(
            {
                "event_type": "battle_created",
                "battle_id": "b1",
                "payload": {"mode": "regular"},
            }
        )
        second = self.dashboard.publish_event(
            {
                "event_type": "battle_state",
                "battle_id": "b1",
                "payload": {"state": "LOADED"},
            }
        )
        self.assertEqual((first["seq"], second["seq"]), (1, 2))
        self.dashboard.publish_state(
            {"active_battle": {"battle_id": "b1", "phase": "loaded"}}
        )
        snapshot = {
            "schema_version": 1,
            "snapshot_type": "battle",
            "battle_id": "b1",
            "taken_at": "2026-12-16T17:30:00.000Z",
            "fields": {"map": {"value": "skit", "provenance": "observed"}},
        }
        self.dashboard.publish_snapshot(snapshot)

        status, state = get_json(self.port, "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["seq"], 2)
        self.assertEqual(state["active_battle"]["phase"], "loaded")
        self.assertEqual(state["latest_snapshot"]["battle_id"], "b1")
        self.assertEqual(
            state["run"]["source_log"],
            str(Path(self._temp.name) / "blitz-logs_demo.txt"),
        )

        status, events = get_json(self.port, "/api/events?after=1&limit=10")
        self.assertEqual(status, 200)
        self.assertEqual(events["seq"], 2)
        self.assertEqual([item["event_type"] for item in events["events"]], ["battle_state"])
        status, tail = get_json(self.port, "/api/events?limit=1")
        self.assertEqual([item["seq"] for item in tail["events"]], [2])
        status, empty = get_json(self.port, "/api/events?limit=0")
        self.assertEqual(empty["events"], [])

        status, snapshots = get_json(self.port, "/api/snapshots?limit=10")
        self.assertEqual(status, 200)
        self.assertEqual(snapshots["count"], 1)
        self.assertEqual(snapshots["snapshots"][0]["battle_id"], "b1")
        status, limited = get_json(self.port, "/api/snapshots?limit=0")
        self.assertEqual(limited["snapshots"], [])

    def test_movement_endpoint_and_sse_frame(self) -> None:
        connection, response = open_sse(self.port, "/api/stream?after=0")
        try:
            deadline = time.monotonic() + 5.0
            state_frame = read_sse_frame(response, deadline)
            self.assertEqual(state_frame["event"], "state")
            self.assertEqual(state_frame["data"]["movement"]["status"], "idle")

            status, initial = get_json(self.port, "/api/movement")
            self.assertEqual(status, 200)
            self.assertEqual(initial["status"], "idle")
            self.assertIsNone(initial["battle_id"])
            self.assertEqual(initial["provenance"], "unavailable")

            payload = {
                "battle_id": "b1",
                "status": "ready",
                "provenance": "post_battle_replay_decoded",
                "track": {"points": [[0.5, 0.0, 10.0, 0.0]]},
                "event_markers": [],
            }
            self.dashboard.publish_movement(
                {"battle_id": "b1", "status": "decoding", "reason": "…"}, payload=None
            )
            self.dashboard.publish_movement(
                {
                    "battle_id": "b1",
                    "status": "ready",
                    "reason": None,
                    "provenance": "post_battle_replay_decoded",
                },
                payload=payload,
            )
            decoding_frame = read_sse_frame(response, deadline)
            self.assertEqual(decoding_frame["event"], "movement")
            self.assertEqual(decoding_frame["data"]["status"]["status"], "decoding")
            self.assertIsNone(decoding_frame["data"]["payload"])
            ready_frame = read_sse_frame(response, deadline)
            self.assertEqual(ready_frame["event"], "movement")
            self.assertEqual(ready_frame["data"]["status"]["status"], "ready")
            self.assertEqual(ready_frame["data"]["payload"]["battle_id"], "b1")
            self.assertEqual(
                ready_frame["data"]["payload"]["track"]["points"],
                [[0.5, 0.0, 10.0, 0.0]],
            )

            status, by_id = get_json(self.port, "/api/movement?battle_id=b1")
            self.assertEqual(status, 200)
            self.assertEqual(by_id, payload)
            status, current = get_json(self.port, "/api/movement")
            self.assertEqual(current["battle_id"], "b1")
            status, state = get_json(self.port, "/api/state")
            self.assertEqual(state["movement"]["status"], "ready")
            self.assertEqual(state["movement"]["battle_id"], "b1")
        finally:
            connection.close()

    def test_sse_sends_state_backlog_and_live_frames(self) -> None:
        self.dashboard.publish_event(
            {"event_type": "battle_created", "battle_id": "b1", "payload": {}}
        )
        connection, response = open_sse(self.port, "/api/stream?after=0")
        try:
            self.assertEqual(response.status, 200)
            self.assertIn("text/event-stream", response.getheader("Content-Type", ""))
            self.assertEqual(response.getheader("Transfer-Encoding"), "chunked")
            deadline = time.monotonic() + 5.0

            state_frame = read_sse_frame(response, deadline)
            self.assertEqual(state_frame["event"], "state")
            self.assertEqual(state_frame["data"]["seq"], 1)
            backlog_frame = read_sse_frame(response, deadline)
            self.assertEqual(backlog_frame["event"], "event")
            self.assertEqual(backlog_frame["id"], 1)
            self.assertEqual(backlog_frame["data"]["event_type"], "battle_created")

            self.dashboard.publish_snapshot(
                {"snapshot_type": "battle", "battle_id": "b1", "fields": {}}
            )
            self.dashboard.publish_event(
                {"event_type": "battle_state", "battle_id": "b1", "payload": {"state": "LOADED"}}
            )

            snapshot_frame = read_sse_frame(response, deadline)
            self.assertEqual(snapshot_frame["event"], "snapshot")
            self.assertEqual(snapshot_frame["data"]["battle_id"], "b1")
            state_after_snapshot = read_sse_frame(response, deadline)
            self.assertEqual(state_after_snapshot["event"], "state")
            self.assertEqual(
                state_after_snapshot["data"]["latest_snapshot"]["battle_id"], "b1"
            )
            live_frame = read_sse_frame(response, deadline)
            self.assertEqual(live_frame["event"], "event")
            self.assertEqual(live_frame["id"], 2)
            self.assertEqual(live_frame["data"]["payload"]["state"], "LOADED")
        finally:
            connection.close()

        # A reconnect with Last-Event-ID resumes from the backlog after seq 2.
        self.dashboard.publish_event(
            {"event_type": "module_damaged", "battle_id": "b1", "payload": {}}
        )
        reconnect, response = open_sse(self.port, "/api/stream?after=0", last_event_id=2)
        try:
            deadline = time.monotonic() + 5.0
            state_frame = read_sse_frame(response, deadline)
            self.assertEqual(state_frame["event"], "state")
            self.assertEqual(state_frame["data"]["seq"], 3)
            resumed = read_sse_frame(response, deadline)
            self.assertEqual(resumed["id"], 3)
            self.assertEqual(resumed["data"]["event_type"], "module_damaged")
        finally:
            reconnect.close()


class DashboardPortTests(unittest.TestCase):
    def test_busy_wildcard_port_is_skipped(self) -> None:
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        blocker.bind(("0.0.0.0", 0))
        blocker.listen(5)
        self.addCleanup(blocker.close)
        busy_port = blocker.getsockname()[1]

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            dashboard = LiveDashboard(
                run_dir=root / "20261216T000000_watch",
                source_log=root / "blitz-logs_demo.txt",
                port=busy_port,
                open_browser=False,
            )
            self.addCleanup(dashboard.stop)
            url = dashboard.start()
            self.assertNotEqual(dashboard.port, busy_port)
            self.assertEqual(url, f"http://127.0.0.1:{dashboard.port}/")
            status, health = get_json(dashboard.port, "/api/health")
            self.assertEqual(status, 200)
            self.assertTrue(health["ok"])


class DashboardWatcherIntegrationTests(unittest.TestCase):
    def test_watcher_publishes_live_events_state_and_snapshots(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            data = root / "data"
            data.mkdir()
            log = data / "blitz-logs_20261216173000.txt"
            log.write_text("", encoding="utf-8")
            settings = Settings(
                install_dir=root / "missing_install",
                data_dir=data,
                log_path=log,
                output_dir=root / "out",
                poll_seconds=0.02,
                file_watch=False,
                snapshot_seconds=0.05,
                artifact_seconds=10.0,
                process_seconds=10.0,
                heartbeat_seconds=10.0,
                backfill_lines=0,
                artifact_grace_seconds=0.01,
                max_seconds=2.0,
            )
            watcher = Watcher(settings)
            dashboard = LiveDashboard(
                run_dir=watcher.base_dir,
                source_log=watcher.tailer.path,
                port=0,
                open_browser=False,
            )
            dashboard.start()
            self.addCleanup(dashboard.stop)
            watcher.attach_dashboard(dashboard)

            outcome: dict[str, Any] = {}
            errors: list[BaseException] = []

            def run_watcher() -> None:
                try:
                    outcome["result"] = watcher.run(max_seconds=2.0)
                except BaseException as exc:  # pragma: no cover - reported below
                    errors.append(exc)

            thread = threading.Thread(target=run_watcher, daemon=True)
            thread.start()
            wait_until(
                lambda: watcher.running and watcher.poll_count >= 1,
                label="watcher loop start",
            )
            port = dashboard.port
            base = datetime.now(timezone.utc) - timedelta(seconds=1)

            append_log_lines(
                log,
                [
                    ("battle", "Game mode: regular"),
                    ("legacy", "SetBattleState CREATED"),
                    ("battle", "Battle started on map: savanna"),
                    ("battle", "    vehicleId: 0 -> 1087801153"),
                    ("battle", "    teamId: 0 -> 2"),
                    ("battle", "    observerMode: 0 -> 0"),
                    ("legacy", "SetBattleState LOADING"),
                    ("legacy", "SetBattleState LOADED"),
                    ("battle", "[Damaged] modules: left_track - 2"),
                    ("replay", "ReplayRecorder::StartRecording"),
                ],
                base,
            )

            def active_battle() -> dict[str, Any] | None:
                _status, state = get_json(port, "/api/state")
                battle = state.get("active_battle")
                if not battle:
                    return None
                fields = battle["fields"]
                if (
                    fields["map"]["value"] == "savanna"
                    and fields["self_vehicle_id"]["value"] == 1087801153
                    and fields["recording_active"]["value"] is True
                    and "left_track" in fields["modules"]["value"]
                    and battle["event_count"] >= 9
                    and battle["raw_lines"] >= 10
                    and battle["snapshot_count"] >= 1
                ):
                    return battle
                return None

            battle = wait_until(active_battle, label="active battle in dashboard")
            self.assertEqual(battle["phase"], "loaded")
            self.assertEqual(battle["fields"]["mode"]["value"], "regular")
            self.assertEqual(battle["fields"]["mode"]["provenance"], "observed")
            self.assertEqual(battle["fields"]["team_id"]["value"], 2)
            self.assertEqual(battle["fields"]["observer_mode"]["value"], 0)
            self.assertEqual(battle["fields"]["recording_active"]["provenance"], "derived")
            module = battle["fields"]["modules"]["value"]["left_track"]
            self.assertEqual(module["last_event"], "damaged")
            self.assertEqual(module["level"], 2)
            self.assertGreaterEqual(battle["latency"]["count"], 9)
            self.assertIn("median_ms", battle["latency"])
            battle_id = battle["battle_id"]

            _status, active_state = get_json(port, "/api/state")
            self.assertEqual(active_state["movement"]["status"], "unavailable_live")
            self.assertEqual(active_state["movement"]["battle_id"], battle_id)
            self.assertEqual(active_state["movement"]["live_coordinates"], "unavailable")
            self.assertEqual(active_state["movement"]["provenance"], "unavailable")
            _status, active_movement = get_json(
                port, f"/api/movement?battle_id={battle_id}"
            )
            self.assertEqual(active_movement["status"], "unavailable_live")

            status, events = get_json(port, "/api/events?limit=200")
            self.assertEqual(status, 200)
            types = [item["event_type"] for item in events["events"]]
            for expected in (
                "battle_created",
                "battle_started",
                "self_vehicle_id",
                "module_damaged",
                "replay_recording_started",
            ):
                self.assertIn(expected, types)
            self.assertEqual(events["seq"], events["events"][-1]["seq"])
            created = next(item for item in events["events"] if item["event_type"] == "battle_created")
            self.assertEqual(created["payload"]["mode"], "regular")
            self.assertEqual(created["provenance"], "observed")
            self.assertEqual(created["delivery"], "live_tail")

            status, snapshots = get_json(port, "/api/snapshots?limit=50")
            self.assertEqual(status, 200)
            self.assertGreaterEqual(snapshots["count"], 1)
            latest = snapshots["snapshots"][-1]
            self.assertEqual(latest["battle_id"], battle_id)
            self.assertEqual(latest["fields"]["map"]["value"], "savanna")
            self.assertEqual(latest["fields"]["map"]["provenance"], "observed")

            append_log_lines(
                log,
                [
                    ("replay", "ReplayRecorder::StopRecording"),
                    ("battle", "VehiclesInBattle: player's vehicle leave world"),
                    ("legacy", "SetBattleState LEAVE"),
                    ("legacy", "SetBattleState WAIT"),
                    ("legacy", "SetBattleState UNLOADED"),
                ],
                datetime.now(timezone.utc) - timedelta(milliseconds=500),
            )

            def closed_battle() -> dict[str, Any] | None:
                _status, state = get_json(port, "/api/state")
                if state.get("active_battle") is not None:
                    return None
                last = state.get("last_battle")
                if last and last["battle_id"] == battle_id and last["phase"] == "unloaded":
                    return last
                return None

            last = wait_until(closed_battle, label="closed battle in dashboard")
            self.assertEqual(last["closed_reason"], "unloaded")
            self.assertEqual(last["fields"]["recording_active"]["value"], False)
            self.assertEqual(last["fields"]["self_left_world"]["value"], True)
            self.assertEqual(last["fields"]["self_left_world"]["provenance"], "observed")
            self.assertIsNotNone(last["elapsed_seconds"])
            self.assertGreaterEqual(last["event_count"], 14)
            self.assertGreaterEqual(last["snapshot_count"], 1)

            status, events = get_json(port, "/api/events?limit=200")
            types = [item["event_type"] for item in events["events"]]
            self.assertIn("replay_recording_stopped", types)
            self.assertIn("self_vehicle_left_world", types)
            unloaded = [
                item
                for item in events["events"]
                if item["event_type"] == "battle_state"
                and item["payload"].get("state") == "UNLOADED"
            ]
            self.assertEqual(len(unloaded), 1)

            thread.join(timeout=4.0)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
            result = outcome["result"]
            self.assertEqual(result["stop_reason"], "duration_reached")
            self.assertEqual(result["battles"], [battle_id])

            _status, final_state = get_json(port, "/api/state")
            self.assertFalse(final_state["running"])
            self.assertEqual(final_state["stop_reason"], "duration_reached")
            self.assertEqual(final_state["run"]["source_log"], str(log))
            self.assertEqual(final_state["run"]["run_id"], watcher.base_dir.name)
            self.assertIsNone(final_state["active_battle"])
            self.assertEqual(final_state["last_battle"]["battle_id"], battle_id)
            self.assertEqual(final_state["battles_finalized"], [battle_id])
            self.assertEqual(final_state["movement"]["battle_id"], battle_id)
            self.assertEqual(final_state["movement"]["status"], "unavailable")
            self.assertEqual(final_state["movement"]["provenance"], "unavailable")
            self.assertIn("Реплей не найден", final_state["movement"]["reason"])


if __name__ == "__main__":
    unittest.main()
