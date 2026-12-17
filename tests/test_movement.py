from __future__ import annotations

import csv
import http.client
import io
import json
import math
import os
import subprocess
import tempfile
import threading
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest import mock

from wotb_telemetry.cli import _settings, build_parser, main
from wotb_telemetry.config import Settings
from wotb_telemetry.dashboard import LiveDashboard
from wotb_telemetry.movement import (
    MovementError,
    MovementUnavailable,
    build_movement_payload,
    categorize_live_event,
    prepare_movement_for_battle,
    run_replay_decoder,
)
from wotb_telemetry.util import iso_utc
from wotb_telemetry.watcher import Watcher

ORIGIN = datetime(2026, 12, 16, 17, 49, 57, 140000, tzinfo=timezone.utc)
BATTLE_ID = "20261216T175000.000Z_rating"

TRACK_ROWS = [
    # (time, entity_id, is_camera, x, y, z)
    (0.5, 100, 0, 0.0, 10.0, 0.0),
    (1.5, 100, 0, 10.0, 10.0, 0.0),
    (2.5, 100, 0, 20.0, 10.0, 5.0),
    (3.5, 100, 0, 20.0, 10.0, 15.0),
    (4.5, 100, 0, 10.0, 11.0, 15.0),
    # intentionally out of order: the reader must sort by time
    (2.0, 100, 0, 15.0, 10.0, 2.5),
    # camera row and other vehicle rows must be ignored
    (2.1, 100, 1, 999.0, 999.0, 999.0),
    (2.2, 200, 0, -50.0, 10.0, -50.0),
]


def at(seconds: float) -> str:
    return iso_utc(ORIGIN + timedelta(seconds=seconds))


def live_event(
    event_type: str,
    offset: float,
    *,
    event_id: str,
    payload: dict[str, Any] | None = None,
    phase: str = "loaded",
) -> dict[str, Any]:
    stamp = at(offset)
    return {
        "event_id": event_id,
        "event_type": event_type,
        "occurred_at": stamp,
        "received_at": stamp,
        "phase": phase,
        "provenance": "observed",
        "delivery": "live_tail",
        "payload": payload or {},
    }


DEFAULT_LIVE_EVENTS = [
    live_event("replay_recording_started", 0.0, event_id="e-start", phase="loading"),
    live_event("battle_started", 0.6, event_id="e-battle", payload={"map": "savanna"}),
    live_event(
        "client_shell_type_warning",
        1.6,
        event_id="e-shell",
        payload={"shell_type": "AP"},
    ),
    live_event(
        "module_damaged",
        2.1,
        event_id="e-module",
        payload={"module": "left_track", "module_level": 2, "attribution": "unknown"},
    ),
    live_event(
        "vehicle_left_world",
        3.0,
        event_id="e-leave",
        payload={"vehicle_id": 200, "is_player": 0},
    ),
    live_event("self_vehicle_left_world", 4.6, event_id="e-self-leave"),
    live_event("replay_recording_stopped", 4.65, event_id="e-stop"),
    # outside the track window (+/- 1 s) and must be skipped
    live_event("battle_state", 9.0, event_id="e-late", payload={"state": "WAIT"}),
    live_event(
        "module_destroyed",
        -2.0,
        event_id="e-early",
        payload={"module": "engine", "module_level": 0},
    ),
]


def replay_fixture() -> dict[str, Any]:
    battle_start = ORIGIN + timedelta(seconds=17.86)
    return {
        "arena_unique_id": 1234567890123456789,
        "duration": 30.0,
        "meta": {
            "battleStartTime": battle_start.timestamp(),
            "battleDuration": 20.0,
            "mapName": "savanna",
            "playerVehicleName": "M48A1",
        },
        "players": [
            {
                "entity_id": 100,
                "nickname": "Tester",
                "team": 1,
                "tank_name": "M48A1",
                "is_recorder": True,
                "stats": {"distance_m": 123.4},
            },
            {
                "entity_id": 200,
                "nickname": "Enemy",
                "team": 2,
                "tank_name": "IS-7",
                "is_recorder": False,
            },
            {
                "entity_id": 300,
                "nickname": "Ally",
                "team": 1,
                "tank_name": "T-44",
                "is_recorder": False,
            },
        ],
        "events": {
            "shots": [
                {
                    "time": 2.2,
                    "shooter_id": 100,
                    "shooter": "Tester",
                    "projectile_id": 5,
                    "flags": 0,
                    "speed": 800.0,
                    "origin": [15.0, 10.0, 2.5],
                    "packet_index": 11,
                },
                # own shot too early for the first track frame (-0.4 s)
                {
                    "time": 0.1,
                    "shooter_id": 100,
                    "shooter": "Tester",
                    "projectile_id": 4,
                    "flags": 0,
                    "speed": 800.0,
                    "origin": [0.0, 10.0, 0.0],
                    "packet_index": 10,
                },
                # someone else's shot
                {
                    "time": 2.3,
                    "shooter_id": 200,
                    "shooter": "Enemy",
                    "projectile_id": 6,
                    "flags": 0,
                    "speed": 700.0,
                    "origin": [-50.0, 10.0, -50.0],
                    "packet_index": 9,
                },
            ],
            "damage": [
                {
                    "time": 2.6,
                    "attacker_id": 100,
                    "attacker": "Tester",
                    "victim_id": 300,
                    "victim": "Ally",
                    "damage": 300,
                    "hp_before": 1000,
                    "hp_after": 700,
                    "kind": "damage",
                    "packet_index": 12,
                },
                {
                    "time": 3.6,
                    "attacker_id": 200,
                    "attacker": "Enemy",
                    "victim_id": 100,
                    "victim": "Tester",
                    "damage": 150,
                    "hp_before": 1500,
                    "hp_after": 1350,
                    "kind": "damage",
                    "packet_index": 13,
                },
                # damage between two other vehicles is not a self event
                {
                    "time": 3.0,
                    "attacker_id": 200,
                    "attacker": "Enemy",
                    "victim_id": 300,
                    "victim": "Ally",
                    "damage": 50,
                    "hp_before": 700,
                    "hp_after": 650,
                    "kind": "damage",
                    "packet_index": 19,
                },
                {
                    "time": 4.4,
                    "attacker_id": 100,
                    "attacker": "Tester",
                    "victim_id": 100,
                    "victim": "Tester",
                    "damage": 10,
                    "hp_before": 1500,
                    "hp_after": 1490,
                    "kind": "synthetic",
                    "synthetic": True,
                    "estimated": True,
                    "note": "test",
                    "packet_index": 15,
                },
            ],
            "kills": [
                {
                    "time": 2.7,
                    "killer_id": 100,
                    "killer": "Tester",
                    "victim_id": 300,
                    "victim": "Ally",
                    "assistant_id": None,
                    "packet_index": 16,
                },
                {
                    "time": 3.3,
                    "killer_id": 200,
                    "killer": "Enemy",
                    "victim_id": 300,
                    "victim": "Ally",
                    "assistant_id": 100,
                    "assistant": "Tester",
                    "packet_index": 17,
                },
                {
                    "time": 4.5,
                    "killer_id": 200,
                    "killer": "Enemy",
                    "victim_id": 100,
                    "victim": "Tester",
                    "assistant_id": None,
                    "packet_index": 18,
                },
            ],
        },
    }


def write_decoded_fixture(
    decoded_dir: Path,
    *,
    replay: dict[str, Any] | None = None,
    rows: list[tuple[Any, ...]] | None = None,
    include_movement: bool = True,
) -> None:
    decoded_dir.mkdir(parents=True, exist_ok=True)
    payload = replay if replay is not None else replay_fixture()
    (decoded_dir / "battle.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if include_movement:
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(["time", "entity_id", "is_camera", "x", "y", "z"])
        for row in rows if rows is not None else TRACK_ROWS:
            writer.writerow(row)
        (decoded_dir / "movement.csv").write_text(buffer.getvalue(), encoding="utf-8")


def write_battle_fixture(
    root: Path,
    *,
    live_events: list[dict[str, Any]] | None = None,
    battle_id: str = BATTLE_ID,
) -> tuple[Path, Path]:
    battle_dir = root / battle_id
    battle_dir.mkdir(parents=True, exist_ok=True)
    events = DEFAULT_LIVE_EVENTS if live_events is None else live_events
    with (battle_dir / "events.jsonl").open("w", encoding="utf-8", newline="\n") as handle:
        for event in events:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")
    decoded_dir = root / "decoded"
    write_decoded_fixture(decoded_dir)
    return battle_dir, decoded_dir


def get_json(port: int, path: str) -> tuple[int, Any]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        body = response.read()
        return response.status, json.loads(body.decode("utf-8"))
    finally:
        connection.close()


class MovementPayloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        self.battle_dir, self.decoded_dir = write_battle_fixture(self.root)

    def payload(self, **kwargs: Any) -> dict[str, Any]:
        return build_movement_payload(
            battle_dir=self.battle_dir,
            decoded_dir=self.decoded_dir,
            replay_path=kwargs.pop("replay_path", Path("replay.tbreplay")),
            decode=kwargs.pop("decode", {"decoder": "blitz_replay", "duration_seconds": 1.5}),
            **kwargs,
        )

    def test_track_uses_only_recorder_vehicle_sorted_by_time(self) -> None:
        payload = self.payload()
        self.assertEqual(payload["schema_version"], 1)
        self.assertEqual(payload["status"], "ready")
        self.assertEqual(payload["battle_id"], BATTLE_ID)
        self.assertEqual(payload["provenance"], "post_battle_replay_decoded")
        self.assertEqual(payload["live_positions"], "unavailable")
        self.assertEqual(payload["map"], "savanna")
        self.assertEqual(payload["player"]["entity_id"], 100)
        self.assertEqual(payload["player"]["nickname"], "Tester")
        self.assertEqual(payload["player"]["tank_name"], "M48A1")
        self.assertEqual(payload["player"]["distance_m"], 123.4)
        self.assertTrue(payload["player"]["is_recorder"])
        self.assertEqual(payload["replay_meta"]["player_vehicle_name"], "M48A1")
        self.assertEqual(payload["replay_meta"]["arena_unique_id"], 1234567890123456789)
        self.assertEqual(payload["source"]["type"], "post_battle_replay")
        self.assertFalse(payload["source"]["content_read_during_battle"])
        self.assertEqual(payload["source"]["decoder"], "blitz_replay")
        self.assertEqual(payload["source"]["events_jsonl"], str(self.battle_dir / "events.jsonl"))
        self.assertEqual(payload["decode"]["duration_seconds"], 1.5)

        track = payload["track"]
        self.assertEqual(track["coordinate_plane"], "x/z")
        self.assertEqual(track["units"], "m")
        self.assertEqual(track["point_count"], 6)
        self.assertEqual(track["movement_rows_seen"], 8)
        self.assertEqual(track["first_time"], 0.5)
        self.assertEqual(track["last_time"], 4.5)
        self.assertEqual(
            track["points"],
            [
                [0.5, 0.0, 10.0, 0.0],
                [1.5, 10.0, 10.0, 0.0],
                [2.0, 15.0, 10.0, 2.5],
                [2.5, 20.0, 10.0, 5.0],
                [3.5, 20.0, 10.0, 15.0],
                [4.5, 10.0, 11.0, 15.0],
            ],
        )
        self.assertEqual(
            track["bounds"],
            {
                "min_x": 0.0,
                "max_x": 20.0,
                "min_y": 10.0,
                "max_y": 11.0,
                "min_z": 0.0,
                "max_z": 15.0,
            },
        )
        expected_length = round(10.0 + 2 * math.hypot(5.0, 2.5) + 10.0 + 10.0, 1)
        self.assertEqual(track["planar_path_length_m"], expected_length)

    def test_time_alignment_uses_recording_start_not_battle_start(self) -> None:
        payload = self.payload()
        alignment = payload["time_alignment"]
        self.assertEqual(alignment["method"], "live_log_replay_recording_started")
        self.assertEqual(alignment["origin_at"], "2026-12-16T17:49:57.140Z")
        self.assertEqual(alignment["origin_epoch"], round(ORIGIN.timestamp(), 3))
        self.assertEqual(alignment["provenance"], "derived")
        self.assertEqual(alignment["track_first_frame_at"], at(0.5))
        self.assertEqual(alignment["track_last_frame_at"], at(4.5))
        self.assertEqual(alignment["last_frame_minus_stop_seconds"], -0.15)

        markers = payload["event_markers"]
        by_id = {marker["marker_id"]: marker for marker in markers}
        self.assertEqual(len(by_id), len(markers))
        self.assertEqual(len(markers), 14)

        # The battle start marker sits ~18 s after recording start; with the old
        # battleStartTime origin it fell outside the track and was dropped.
        battle_started = by_id["live:e-battle"]
        self.assertEqual(battle_started["source"], "live_log")
        self.assertEqual(battle_started["category"], "log")
        self.assertEqual(battle_started["replay_time"], 0.6)
        self.assertEqual(battle_started["sample_time"], 0.5)
        self.assertEqual(battle_started["delta_seconds"], 0.1)
        self.assertEqual((battle_started["x"], battle_started["z"]), (0.0, 0.0))
        self.assertEqual(battle_started["payload"], {"map": "savanna"})
        self.assertEqual(battle_started["provenance"], "derived")
        self.assertEqual(battle_started["occurred_at"], at(0.6))

        recording = by_id["live:e-start"]
        self.assertEqual(recording["category"], "log")
        self.assertEqual(recording["replay_time"], 0.0)
        self.assertEqual(recording["sample_time"], 0.5)
        self.assertEqual(recording["delta_seconds"], -0.5)

        module = by_id["live:e-module"]
        self.assertEqual(module["category"], "log")
        self.assertEqual(module["replay_time"], 2.1)
        self.assertEqual(module["sample_time"], 2.0)
        self.assertEqual(module["delta_seconds"], 0.1)
        self.assertEqual((module["x"], module["z"]), (15.0, 2.5))
        self.assertEqual(module["payload"]["module"], "left_track")

        shell = by_id["live:e-shell"]
        self.assertEqual(shell["category"], "other")
        self.assertEqual((shell["x"], shell["z"]), (10.0, 0.0))
        self.assertEqual(shell["delta_seconds"], 0.1)

        leave = by_id["live:e-leave"]
        self.assertEqual(leave["category"], "other")
        # tie between frames at 2.5 and 3.5 -> earlier frame, no interpolation
        self.assertEqual(leave["sample_time"], 2.5)
        self.assertEqual((leave["x"], leave["z"]), (20.0, 5.0))
        self.assertEqual(leave["delta_seconds"], 0.5)

        self_left = by_id["live:e-self-leave"]
        self.assertEqual(self_left["category"], "self")
        self.assertEqual(self_left["sample_time"], 4.5)
        self.assertEqual((self_left["x"], self_left["z"]), (10.0, 15.0))
        self.assertEqual(self_left["delta_seconds"], 0.1)

        stopped = by_id["live:e-stop"]
        self.assertEqual(stopped["category"], "log")
        self.assertEqual(stopped["replay_time"], 4.65)
        self.assertEqual(stopped["sample_time"], 4.5)
        self.assertEqual(stopped["delta_seconds"], 0.15)

        self.assertNotIn("live:e-late", by_id)
        self.assertNotIn("live:e-early", by_id)

    def test_replay_markers_include_only_self_involving_events(self) -> None:
        payload = self.payload()
        by_id = {marker["marker_id"]: marker for marker in payload["event_markers"]}

        # Own shot too early for the first frame, the other vehicle's shot, the
        # other-other damage row and any other rows are absent.
        self.assertEqual(
            {key for key in by_id if key.startswith("replay:")},
            {
                "replay:shot:11:0",
                "replay:damage:12:0",
                "replay:damage:13:1",
                "replay:damage:15:3",
                "replay:kill:16:0",
                "replay:kill:17:1",
                "replay:kill:18:2",
            },
        )

        shot = by_id["replay:shot:11:0"]
        self.assertEqual(shot["source"], "post_battle_replay")
        self.assertEqual(shot["category"], "battle")
        self.assertEqual(shot["event_type"], "shot")
        self.assertEqual(shot["replay_time"], 2.2)
        self.assertEqual(shot["sample_time"], 2.0)
        self.assertEqual(shot["delta_seconds"], 0.2)
        self.assertEqual((shot["x"], shot["y"], shot["z"]), (15.0, 10.0, 2.5))
        self.assertEqual(shot["occurred_at"], at(2.2))
        self.assertEqual(shot["occurred_at_provenance"], "derived")
        self.assertEqual(shot["provenance"], "post_battle_replay_decoded")
        self.assertEqual(shot["payload"]["projectile_id"], 5)
        self.assertEqual(shot["payload"]["speed"], 800.0)
        self.assertEqual(shot["payload"]["origin"], [15.0, 10.0, 2.5])

        dealt = by_id["replay:damage:12:0"]
        self.assertEqual(dealt["event_type"], "damage_dealt")
        self.assertEqual(dealt["replay_time"], 2.6)
        self.assertEqual(dealt["sample_time"], 2.5)
        self.assertEqual(dealt["delta_seconds"], 0.1)
        self.assertEqual((dealt["x"], dealt["z"]), (20.0, 5.0))
        self.assertEqual(dealt["payload"]["damage"], 300)
        self.assertEqual(dealt["payload"]["hp_before"], 1000)
        self.assertEqual(dealt["payload"]["hp_after"], 700)
        self.assertFalse(dealt["payload"]["synthetic"])
        self.assertFalse(dealt["payload"]["estimated"])

        received = by_id["replay:damage:13:1"]
        self.assertEqual(received["event_type"], "damage_received")
        self.assertEqual(received["replay_time"], 3.6)
        self.assertEqual((received["x"], received["z"]), (20.0, 15.0))
        self.assertEqual(received["payload"]["attacker"], "Enemy")
        self.assertEqual(received["payload"]["damage"], 150)

        self_damage = by_id["replay:damage:15:3"]
        self.assertEqual(self_damage["event_type"], "damage_self")
        self.assertEqual(self_damage["replay_time"], 4.4)
        self.assertEqual(self_damage["sample_time"], 4.5)
        self.assertEqual(self_damage["delta_seconds"], -0.1)
        self.assertTrue(self_damage["payload"]["synthetic"])
        self.assertTrue(self_damage["payload"]["estimated"])
        self.assertEqual(self_damage["payload"]["note"], "test")

        kill = by_id["replay:kill:16:0"]
        self.assertEqual(kill["event_type"], "kill")
        self.assertEqual(kill["replay_time"], 2.7)
        self.assertEqual(kill["sample_time"], 2.5)
        self.assertEqual(kill["delta_seconds"], 0.2)
        self.assertEqual(kill["payload"]["victim"], "Ally")

        assisted = by_id["replay:kill:17:1"]
        self.assertEqual(assisted["event_type"], "assisted_kill")
        self.assertEqual(assisted["replay_time"], 3.3)
        self.assertEqual(assisted["sample_time"], 3.5)
        self.assertEqual(assisted["delta_seconds"], -0.2)
        self.assertEqual(assisted["payload"]["killer"], "Enemy")
        self.assertEqual(assisted["payload"]["assistant"], "Tester")

        destroyed = by_id["replay:kill:18:2"]
        self.assertEqual(destroyed["event_type"], "vehicle_destroyed")
        self.assertEqual(destroyed["replay_time"], 4.5)
        self.assertEqual(destroyed["delta_seconds"], 0.0)
        self.assertEqual(destroyed["payload"]["victim"], "Tester")
        self.assertEqual(destroyed["payload"]["killer"], "Enemy")

    def test_markers_are_sorted_and_summarized(self) -> None:
        payload = self.payload()
        markers = payload["event_markers"]
        times = [marker["replay_time"] for marker in markers]
        self.assertEqual(times, sorted(times))
        summary = payload["marker_summary"]
        self.assertEqual(summary["total"], 14)
        self.assertEqual(
            summary["by_category"], {"battle": 7, "log": 4, "self": 1, "other": 2}
        )
        self.assertEqual(
            summary["by_source"], {"live_log": 7, "post_battle_replay": 7}
        )
        self.assertEqual(summary["live_events_in_file"], 9)
        self.assertEqual(summary["live_markers_skipped_no_time_origin"], 0)

    def test_fallback_origin_uses_stop_marker_minus_last_frame(self) -> None:
        battle_dir, decoded_dir = write_battle_fixture(
            self.root / "fallback",
            live_events=[
                live_event("battle_started", 0.6, event_id="e-battle"),
                live_event("module_damaged", 2.1, event_id="e-module"),
                live_event("replay_recording_stopped", 4.65, event_id="e-stop"),
            ],
        )
        payload = build_movement_payload(
            battle_dir=battle_dir, decoded_dir=decoded_dir
        )
        alignment = payload["time_alignment"]
        self.assertEqual(
            alignment["method"], "live_log_replay_recording_stopped_minus_last_frame"
        )
        expected_origin = round((ORIGIN + timedelta(seconds=4.65)).timestamp() - 4.5, 3)
        self.assertEqual(alignment["origin_epoch"], expected_origin)
        self.assertEqual(alignment["origin_at"], at(0.15))
        self.assertEqual(alignment["provenance"], "derived")
        self.assertNotIn("last_frame_minus_stop_seconds", alignment)
        self.assertEqual(alignment["track_first_frame_at"], at(0.65))
        self.assertEqual(alignment["track_last_frame_at"], at(4.65))

        by_id = {marker["marker_id"]: marker for marker in payload["event_markers"]}
        battle_started = by_id["live:e-battle"]
        self.assertEqual(battle_started["replay_time"], 0.45)
        self.assertEqual(battle_started["sample_time"], 0.5)
        self.assertEqual(battle_started["delta_seconds"], -0.05)
        self.assertEqual((battle_started["x"], battle_started["z"]), (0.0, 0.0))
        module = by_id["live:e-module"]
        self.assertEqual(module["replay_time"], 1.95)
        self.assertEqual(module["sample_time"], 2.0)
        self.assertEqual(module["delta_seconds"], -0.05)
        stopped = by_id["live:e-stop"]
        self.assertEqual(stopped["replay_time"], 4.5)
        self.assertEqual(stopped["sample_time"], 4.5)
        self.assertEqual(stopped["delta_seconds"], 0.0)
        # replay markers still resolve their happened-at time from the origin
        replay_shot = by_id["replay:shot:11:0"]
        self.assertEqual(replay_shot["occurred_at"], at(0.15 + 2.2))

    def test_missing_recording_markers_skip_live_markers_instead_of_guessing(self) -> None:
        battle_dir, decoded_dir = write_battle_fixture(
            self.root / "no_markers",
            live_events=[
                live_event("battle_started", 17.0, event_id="e-battle"),
                live_event("module_damaged", 19.0, event_id="e-module"),
            ],
        )
        payload = build_movement_payload(
            battle_dir=battle_dir, decoded_dir=decoded_dir
        )
        alignment = payload["time_alignment"]
        self.assertEqual(alignment["method"], "unavailable")
        self.assertIsNone(alignment["origin_at"])
        self.assertIsNone(alignment["origin_epoch"])
        self.assertEqual(alignment["provenance"], "unavailable")
        self.assertNotIn("track_first_frame_at", alignment)
        self.assertNotIn("last_frame_minus_stop_seconds", alignment)

        markers = payload["event_markers"]
        self.assertEqual(
            {marker["source"] for marker in markers}, {"post_battle_replay"}
        )
        self.assertEqual(len(markers), 7)
        self.assertTrue(all(marker["occurred_at"] is None for marker in markers))
        self.assertTrue(
            all(marker["occurred_at_provenance"] == "unavailable" for marker in markers)
        )
        summary = payload["marker_summary"]
        self.assertEqual(summary["live_events_in_file"], 2)
        self.assertEqual(summary["live_markers_skipped_no_time_origin"], 2)
        self.assertEqual(summary["by_source"], {"post_battle_replay": 7})

    def test_missing_events_file_is_treated_as_no_live_markers(self) -> None:
        payload = self.payload(events_path=self.root / "missing_events.jsonl")
        self.assertEqual(payload["time_alignment"]["method"], "unavailable")
        self.assertEqual(payload["marker_summary"]["live_events_in_file"], 0)
        self.assertEqual(payload["marker_summary"]["by_source"], {"post_battle_replay": 7})
        self.assertIsNone(payload["source"]["events_jsonl"])

    def test_marker_limit_caps_combined_sorted_markers(self) -> None:
        payload = self.payload(max_event_markers=3)
        markers = payload["event_markers"]
        self.assertEqual(len(markers), 3)
        self.assertEqual([marker["replay_time"] for marker in markers], [0.0, 0.6, 1.6])
        self.assertEqual(payload["marker_summary"]["total"], 3)
        self.assertEqual(
            sum(payload["marker_summary"]["by_category"].values()), 3
        )

    def test_categorize_live_event(self) -> None:
        for name in ("self_vehicle_id", "self_vehicle_identity_begin", "self_vehicle_left_world"):
            self.assertEqual(categorize_live_event(name), "self", name)
        for name in (
            "module_damaged",
            "module_destroyed",
            "replay_recording_started",
            "replay_recording_stopped",
            "battle_created",
            "battle_started",
            "battle_state",
            "resources_preloaded",
            "scene_load_started",
            "scene_load_finished",
            "avatar_became_player",
        ):
            self.assertEqual(categorize_live_event(name), "log", name)
        for name in (
            "vehicle_left_world",
            "client_shell_type_warning",
            "vehicle_map_cleared",
            "future_unknown_event",
            None,
            "",
        ):
            self.assertEqual(categorize_live_event(name), "other", repr(name))

    def test_prepare_movement_writes_json_from_existing_decoded_dir(self) -> None:
        result = prepare_movement_for_battle(
            battle_dir=self.battle_dir, decoded_dir=self.decoded_dir
        )
        movement_path = self.battle_dir / "movement.json"
        self.assertEqual(result["movement_path"], str(movement_path))
        self.assertTrue(movement_path.is_file())
        stored = json.loads(movement_path.read_text(encoding="utf-8"))
        self.assertEqual(stored, result["payload"])
        self.assertEqual(stored["battle_id"], BATTLE_ID)
        self.assertEqual(stored["decode"]["decoder"], "existing_decoded_dir")
        self.assertEqual(stored["track"]["point_count"], 6)

    def test_payload_errors_are_explicit(self) -> None:
        with self.assertRaises(MovementError) as caught:
            prepare_movement_for_battle(
                battle_dir=self.battle_dir, decoded_dir=self.root / "no_such_dir"
            )
        self.assertIn("battle.json", str(caught.exception))

        missing_csv = self.root / "missing_csv"
        write_decoded_fixture(missing_csv, include_movement=False)
        with self.assertRaises(MovementUnavailable) as caught:
            build_movement_payload(battle_dir=self.battle_dir, decoded_dir=missing_csv)
        self.assertIn("movement.csv", str(caught.exception))

        no_recorder = self.root / "no_recorder"
        replay = replay_fixture()
        replay["players"] = [p for p in replay["players"] if not p["is_recorder"]]
        write_decoded_fixture(no_recorder, replay=replay)
        with self.assertRaises(MovementUnavailable) as caught:
            build_movement_payload(battle_dir=self.battle_dir, decoded_dir=no_recorder)
        self.assertIn("игрок-рекордер", str(caught.exception))

        no_entity = self.root / "no_entity"
        replay = replay_fixture()
        del replay["players"][0]["entity_id"]
        write_decoded_fixture(no_entity, replay=replay)
        with self.assertRaises(MovementUnavailable) as caught:
            build_movement_payload(battle_dir=self.battle_dir, decoded_dir=no_entity)
        self.assertIn("entity_id", str(caught.exception))

        bad_columns = self.root / "bad_columns"
        write_decoded_fixture(bad_columns)
        (bad_columns / "movement.csv").write_text(
            "time,entity_id,x,y,z\n0.5,100,0,10,0\n", encoding="utf-8"
        )
        with self.assertRaises(MovementError) as caught:
            build_movement_payload(battle_dir=self.battle_dir, decoded_dir=bad_columns)
        self.assertIn("колонок", str(caught.exception))

        no_own_frames = self.root / "no_own_frames"
        write_decoded_fixture(
            no_own_frames, rows=[(0.5, 200, 0, 1.0, 2.0, 3.0)]
        )
        with self.assertRaises(MovementUnavailable) as caught:
            build_movement_payload(battle_dir=self.battle_dir, decoded_dir=no_own_frames)
        self.assertIn("нет кадров", str(caught.exception))

        broken_json = self.root / "broken_json"
        broken_json.mkdir()
        (broken_json / "battle.json").write_text("{not json", encoding="utf-8")
        with self.assertRaises(MovementError) as caught:
            build_movement_payload(battle_dir=self.battle_dir, decoded_dir=broken_json)
        self.assertIn("битый JSON", str(caught.exception))


class ReplayDecoderRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        self.project = self.root / "project"
        (self.project / "blitz_replay").mkdir(parents=True)
        (self.project / "blitz_replay" / "__init__.py").write_text("", encoding="utf-8")
        self.replay = self.root / "match.tbreplay"
        self.replay.write_bytes(b"fake-replay-content")
        self.out = self.root / "out"
        self.job = self.out / "match"

    def test_runs_separate_decoder_module_and_locates_output(self) -> None:
        captured: dict[str, Any] = {}

        def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            captured["command"] = command
            captured["kwargs"] = kwargs
            self.job.mkdir(parents=True, exist_ok=True)
            (self.job / "battle.json").write_text("{}", encoding="utf-8")
            (self.job / "movement.csv").write_text(
                "time,entity_id,is_camera,x,y,z\n", encoding="utf-8"
            )
            return subprocess.CompletedProcess(command, 0, stdout="decoded\n", stderr="")

        with mock.patch("wotb_telemetry.movement.subprocess.run", side_effect=fake_run) as run:
            result = run_replay_decoder(
                self.replay,
                self.out,
                python_exe="C:/fake/python.exe",
                project_root=self.project,
                timeout=12.5,
            )

        run.assert_called_once()
        command = captured["command"]
        self.assertEqual(
            command,
            [
                "C:/fake/python.exe",
                "-X",
                "utf8",
                "-m",
                "blitz_replay",
                str(self.replay),
                "-o",
                str(self.out),
                "--no-combined",
                "--quiet",
            ],
        )
        kwargs = captured["kwargs"]
        self.assertEqual(kwargs["cwd"], str(self.project))
        self.assertEqual(kwargs["timeout"], 12.5)
        self.assertFalse(kwargs["check"])
        self.assertEqual(kwargs["encoding"], "utf-8")
        self.assertEqual(kwargs["env"]["PYTHONPATH"].split(os.pathsep)[0], str(self.project))
        self.assertEqual(result["decoder"], "blitz_replay")
        self.assertEqual(result["decoded_dir"], str(self.job))
        self.assertEqual(result["replay_json"], str(self.job / "battle.json"))
        self.assertEqual(result["movement_csv"], str(self.job / "movement.csv"))
        self.assertEqual(result["returncode"], 0)
        self.assertEqual(result["stdout_tail"], "decoded\n")
        self.assertGreaterEqual(result["duration_seconds"], 0.0)

    def test_missing_or_empty_replay_and_missing_package(self) -> None:
        with self.assertRaises(MovementUnavailable) as caught:
            run_replay_decoder(self.root / "absent.tbreplay", self.out, project_root=self.project)
        self.assertIn("не найден", str(caught.exception))

        empty = self.root / "empty.tbreplay"
        empty.write_bytes(b"")
        with self.assertRaises(MovementUnavailable) as caught:
            run_replay_decoder(empty, self.out, project_root=self.project)
        self.assertIn("пуст", str(caught.exception))

        no_package = self.root / "empty_project"
        no_package.mkdir()
        with mock.patch("wotb_telemetry.movement.subprocess.run") as run:
            with self.assertRaises(MovementError) as caught:
                run_replay_decoder(self.replay, self.out, project_root=no_package)
        run.assert_not_called()
        self.assertIn("blitz_replay", str(caught.exception))

    def test_decoder_failures_are_reported(self) -> None:
        with mock.patch(
            "wotb_telemetry.movement.subprocess.run",
            return_value=subprocess.CompletedProcess(
                ["blitz_replay"], 3, stdout="", stderr="Traceback: broken replay"
            ),
        ):
            with self.assertRaises(MovementError) as caught:
                run_replay_decoder(self.replay, self.out, project_root=self.project)
        self.assertIn("кодом 3", str(caught.exception))
        self.assertIn("broken replay", str(caught.exception))

        with mock.patch(
            "wotb_telemetry.movement.subprocess.run",
            side_effect=FileNotFoundError("python missing"),
        ):
            with self.assertRaises(MovementError) as caught:
                run_replay_decoder(
                    self.replay,
                    self.out,
                    python_exe="missing-python",
                    project_root=self.project,
                )
        self.assertIn("интерпретатор", str(caught.exception))

        with mock.patch(
            "wotb_telemetry.movement.subprocess.run",
            side_effect=subprocess.TimeoutExpired(["blitz_replay"], 5),
        ):
            with self.assertRaises(MovementError) as caught:
                run_replay_decoder(
                    self.replay, self.out, project_root=self.project, timeout=5
                )
        self.assertIn("лимит", str(caught.exception))

    def test_decoder_output_validation(self) -> None:
        def ok_but_empty(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        with mock.patch(
            "wotb_telemetry.movement.subprocess.run", side_effect=ok_but_empty
        ):
            with self.assertRaises(MovementError) as caught:
                run_replay_decoder(self.replay, self.out, project_root=self.project)
        self.assertIn("не создал battle.json", str(caught.exception))

        def battle_without_movement(
            command: list[str], **kwargs: Any
        ) -> subprocess.CompletedProcess[str]:
            self.job.mkdir(parents=True, exist_ok=True)
            (self.job / "battle.json").write_text("{}", encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        with mock.patch(
            "wotb_telemetry.movement.subprocess.run", side_effect=battle_without_movement
        ):
            with self.assertRaises(MovementUnavailable) as caught:
                run_replay_decoder(self.replay, self.out, project_root=self.project)
        self.assertIn("movement.csv", str(caught.exception))


class MovementCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        self.battle_dir, self.decoded_dir = write_battle_fixture(self.root)

    def test_watch_no_replay_decode_switch(self) -> None:
        parser = build_parser()
        default = parser.parse_args(["watch"])
        self.assertTrue(default.replay_decode)
        self.assertTrue(_settings(default).replay_decode)

        disabled = parser.parse_args(["watch", "--no-replay-decode"])
        self.assertFalse(disabled.replay_decode)
        self.assertFalse(_settings(disabled).replay_decode)

    def test_movement_command_with_decoded_dir(self) -> None:
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = main(
                ["movement", str(self.battle_dir), "--decoded-dir", str(self.decoded_dir)]
            )
        self.assertEqual(code, 0)
        output = stdout.getvalue()
        self.assertIn(f"battle      : {BATTLE_ID}", output)
        self.assertIn("player      : Tester / M48A1 (entity 100)", output)
        self.assertIn("map         : savanna", output)
        self.assertIn("track       : 6 points, 0.5..4.5 s", output)
        self.assertIn("live_log_replay_recording_started", output)
        self.assertTrue((self.battle_dir / "movement.json").is_file())

    def test_movement_command_with_replay_uses_decoded_root(self) -> None:
        replay = self.root / "match.tbreplay"
        replay.write_bytes(b"fake replay")
        decoded_root = self.root / "decoded_root"
        decode_info = {
            "decoder": "blitz_replay",
            "interpreter": "fake",
            "decoded_dir": str(self.decoded_dir),
            "replay_json": str(self.decoded_dir / "battle.json"),
            "movement_csv": str(self.decoded_dir / "movement.csv"),
            "returncode": 0,
            "duration_seconds": 0.1,
            "stdout_tail": "",
            "stderr_tail": "",
        }
        stdout = io.StringIO()
        with mock.patch(
            "wotb_telemetry.movement.run_replay_decoder", return_value=decode_info
        ) as decoder:
            with redirect_stdout(stdout):
                code = main(
                    [
                        "movement",
                        str(self.battle_dir),
                        "--replay",
                        str(replay),
                        "--decoded-root",
                        str(decoded_root),
                    ]
                )
        self.assertEqual(code, 0)
        decoder.assert_called_once()
        self.assertEqual(Path(decoder.call_args.args[0]), replay)
        self.assertEqual(Path(decoder.call_args.args[1]), decoded_root)
        stored = json.loads((self.battle_dir / "movement.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["decode"]["decoder"], "blitz_replay")
        self.assertEqual(stored["source"]["replay_path"], str(replay))
        self.assertIn("movement    :", stdout.getvalue())

    def test_movement_command_errors(self) -> None:
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            code = main(["movement", str(self.root / "absent"), "--decoded-dir", str(self.decoded_dir)])
        self.assertEqual(code, 2)
        self.assertIn("battle directory not found", stderr.getvalue())

        stderr = io.StringIO()
        with redirect_stderr(stderr):
            code = main(["movement", str(self.battle_dir)])
        self.assertEqual(code, 2)
        self.assertIn("--replay", stderr.getvalue())

        stderr = io.StringIO()
        with redirect_stderr(stderr):
            code = main(["movement", str(self.battle_dir), "--replay", str(self.root / "none.tbreplay")])
        self.assertEqual(code, 2)
        self.assertIn("--replay", stderr.getvalue())

        stderr = io.StringIO()
        with redirect_stderr(stderr):
            code = main(
                ["movement", str(self.battle_dir), "--decoded-dir", str(self.root / "not_decoded")]
            )
        self.assertEqual(code, 2)
        self.assertIn("error:", stderr.getvalue())


class WatcherMovementIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        data = self.root / "data"
        data.mkdir()
        self.log = data / "blitz-logs_20261216173000.txt"
        self.log.write_text("", encoding="utf-8")
        self.battle_dir, self.decoded_dir = write_battle_fixture(self.root / "fixture")
        self.replay = self.root / "match.tbreplay"
        self.replay.write_bytes(b"fake replay bytes")

    def _watcher_and_dashboard(
        self, *, replay_decode: bool = True, output_name: str = "out"
    ) -> tuple[Watcher, LiveDashboard]:
        settings = Settings(
            install_dir=self.root / "missing_install",
            data_dir=self.root / "data",
            log_path=self.log,
            output_dir=self.root / output_name,
            poll_seconds=0.02,
            file_watch=False,
            snapshot_seconds=10.0,
            artifact_seconds=10.0,
            process_seconds=10.0,
            heartbeat_seconds=10.0,
            backfill_lines=0,
            replay_decode=replay_decode,
        )
        watcher = Watcher(settings)
        self.addCleanup(watcher.tailer.close)
        self.addCleanup(watcher.recorder.close)
        self.addCleanup(watcher._close_file_watch)
        dashboard = LiveDashboard(
            run_dir=watcher.base_dir,
            source_log=watcher.tailer.path,
            port=0,
            open_browser=False,
        )
        dashboard.start()
        self.addCleanup(dashboard.stop)
        watcher.attach_dashboard(dashboard)
        return watcher, dashboard

    def _session(self, battle_id: str) -> types.SimpleNamespace:
        return types.SimpleNamespace(
            battle_id=battle_id,
            closed_reason="unloaded",
            replay_path=str(self.replay),
        )

    def _decode_info(self) -> dict[str, Any]:
        return {
            "decoder": "blitz_replay",
            "interpreter": "fake",
            "decoded_dir": str(self.decoded_dir),
            "replay_json": str(self.decoded_dir / "battle.json"),
            "movement_csv": str(self.decoded_dir / "movement.csv"),
            "returncode": 0,
            "duration_seconds": 0.42,
            "stdout_tail": "",
            "stderr_tail": "",
        }

    def test_worker_publishes_ready_movement_to_hub_and_api(self) -> None:
        watcher, dashboard = self._watcher_and_dashboard()
        session = self._session(self.battle_dir.name)
        watcher.sessionizer.last_session = session
        entered = threading.Event()
        release = threading.Event()

        def fake_decoder(replay_path: str, decoded_root: Any, **kwargs: Any) -> dict[str, Any]:
            entered.set()
            self.assertTrue(release.wait(timeout=5.0))
            return self._decode_info()

        with mock.patch(
            "wotb_telemetry.watcher.run_replay_decoder", side_effect=fake_decoder
        ) as decoder:
            watcher._start_movement_decode(
                session,
                {},
                battle_dir=self.battle_dir,
                replay_path=str(self.replay),
            )
            # queued is published synchronously before the worker starts; the
            # worker may already have moved on to decoding by the time we look
            queued = watcher.movement_status
            self.assertIn(queued["status"], {"queued", "decoding"})
            self.assertEqual(queued["provenance"], "unavailable")
            self.assertTrue(entered.wait(timeout=3.0))
            status, state = get_json(dashboard.port, "/api/state")
            self.assertEqual(status, 200)
            self.assertEqual(state["movement"]["status"], "decoding")
            self.assertEqual(state["movement"]["battle_id"], self.battle_dir.name)
            release.set()
            watcher._join_movement_threads(timeout=5.0)

        watcher._flush_movement_diagnostics()
        decoder.assert_called_once()
        call = decoder.call_args
        self.assertEqual(call.args[0], str(self.replay))
        expected_root = (
            watcher.settings.resolved_output()
            / "post_battle"
            / self.battle_dir.name
            / "replay_decoded"
        )
        self.assertEqual(Path(call.args[1]), expected_root)

        movement_path = self.battle_dir / "movement.json"
        self.assertTrue(movement_path.is_file())
        stored = json.loads(movement_path.read_text(encoding="utf-8"))
        self.assertEqual(stored["status"], "ready")
        self.assertEqual(stored["track"]["point_count"], 6)
        self.assertEqual(stored["track"]["movement_rows_seen"], 8)
        self.assertEqual(stored["time_alignment"]["method"], "live_log_replay_recording_started")

        status, state = get_json(dashboard.port, "/api/state")
        self.assertEqual(status, 200)
        movement_status = state["movement"]
        self.assertEqual(movement_status["status"], "ready")
        self.assertEqual(movement_status["battle_id"], self.battle_dir.name)
        self.assertEqual(movement_status["provenance"], "post_battle_replay_decoded")
        self.assertEqual(movement_status["point_count"], 6)
        self.assertEqual(movement_status["event_marker_count"], 14)
        self.assertEqual(movement_status["movement_file"], str(movement_path))
        self.assertEqual(movement_status["replay_name"], "match.tbreplay")

        status, by_id = get_json(
            dashboard.port, f"/api/movement?battle_id={self.battle_dir.name}"
        )
        self.assertEqual(status, 200)
        self.assertEqual(by_id, stored)
        status, current = get_json(dashboard.port, "/api/movement")
        self.assertEqual(current["battle_id"], self.battle_dir.name)
        self.assertEqual(current["track"]["point_count"], 6)
        status, unknown = get_json(dashboard.port, "/api/movement?battle_id=missing")
        self.assertEqual(status, 200)
        self.assertEqual(unknown["status"], "unavailable")
        self.assertEqual(unknown["battle_id"], "missing")

        diagnostics = [
            json.loads(line)
            for line in (watcher.base_dir / "diagnostics.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
            if line.strip()
        ]
        decoded = next(item for item in diagnostics if item["kind"] == "movement_decoded")
        self.assertEqual(decoded["battle_id"], self.battle_dir.name)
        self.assertEqual(decoded["points"], 6)
        self.assertEqual(decoded["event_markers"], 14)

    def test_worker_failure_marks_movement_unavailable(self) -> None:
        watcher, dashboard = self._watcher_and_dashboard(output_name="out_fail")
        session = self._session(self.battle_dir.name)
        watcher.sessionizer.last_session = session
        with mock.patch(
            "wotb_telemetry.watcher.run_replay_decoder",
            side_effect=MovementUnavailable("в movement.csv нет кадров движения машины игрока"),
        ):
            watcher._start_movement_decode(
                session,
                {},
                battle_dir=self.battle_dir,
                replay_path=str(self.replay),
            )
            watcher._join_movement_threads(timeout=5.0)
        watcher._flush_movement_diagnostics()

        status, state = get_json(dashboard.port, "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["movement"]["status"], "unavailable")
        self.assertEqual(state["movement"]["provenance"], "unavailable")
        self.assertIn("нет кадров", state["movement"]["reason"])
        self.assertFalse((self.battle_dir / "movement.json").exists())
        diagnostics = [
            json.loads(line)
            for line in (watcher.base_dir / "diagnostics.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
            if line.strip()
        ]
        self.assertIn("movement_unavailable", [item["kind"] for item in diagnostics])

    def test_no_replay_decode_skips_worker(self) -> None:
        watcher, dashboard = self._watcher_and_dashboard(
            replay_decode=False, output_name="out_disabled"
        )
        session = self._session(self.battle_dir.name)
        watcher.sessionizer.last_session = session
        manifest = json.loads(
            (watcher.base_dir / "run.json").read_text(encoding="utf-8")
        )
        self.assertFalse(manifest["settings"]["replay_decode"])
        with mock.patch("wotb_telemetry.watcher.run_replay_decoder") as decoder:
            watcher._start_movement_decode(
                session,
                {},
                battle_dir=self.battle_dir,
                replay_path=str(self.replay),
            )
            decoder.assert_not_called()
        self.assertEqual(watcher._movement_threads, [])
        self.assertEqual(watcher.movement_status["status"], "unavailable")
        self.assertIn("отключён", watcher.movement_status["reason"])
        status, state = get_json(dashboard.port, "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["movement"]["status"], "unavailable")
        self.assertIn("отключён", state["movement"]["reason"])
        self.assertFalse((self.battle_dir / "movement.json").exists())

    def test_missing_replay_marks_movement_unavailable(self) -> None:
        watcher, dashboard = self._watcher_and_dashboard(output_name="out_no_replay")
        session = self._session(self.battle_dir.name)
        session.replay_path = None
        watcher.sessionizer.last_session = session
        watcher._start_movement_decode(session, {}, battle_dir=self.battle_dir)
        self.assertEqual(watcher.movement_status["status"], "unavailable")
        self.assertIn("Реплей не найден", watcher.movement_status["reason"])
        self.assertEqual(watcher._movement_threads, [])
        status, state = get_json(dashboard.port, "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["movement"]["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
