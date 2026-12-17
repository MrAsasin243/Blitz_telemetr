from __future__ import annotations

import unittest
from datetime import timedelta

from wotb_telemetry.models import Delivery
from wotb_telemetry.sessionizer import Sessionizer
from tests.helpers import FIXED_TIME, make_line, session_factory


def run_sequence(messages: list[tuple[str, str]]) -> tuple[Sessionizer, list]:
    sessionizer = Sessionizer(session_factory)
    events = []
    for index, (message, tag) in enumerate(messages, 1):
        result = sessionizer.feed(make_line(message, tag=tag, line_no=index))
        events.extend(result.events)
    return sessionizer, events


class SessionizerTests(unittest.TestCase):
    def test_lifecycle_and_fields(self) -> None:
        sessionizer, events = run_sequence(
            [
                ("Game mode: regular", "battle"),
                ("SetBattleState CREATED", "legacy"),
                ("Battle started on map: savanna", "battle"),
                ("    vehicleId: 0 -> 1087801153", "battle"),
                ("    observerMode: 0 -> 0", "battle"),
                ("    teamId: 0 -> 2", "battle"),
                ("SetBattleState LOADING", "legacy"),
                ("SetBattleState LOADED", "legacy"),
                ("ReplayRecorder::StartRecording", "replay"),
                ("[Damaged] modules: left_track - 2", "battle"),
                (
                    "VehicleGameLogic::onLeaveWorld id:  1087801153 isPlayer: 1",
                    "battle",
                ),
                ("VehiclesInBattle: player's vehicle leave world", "battle"),
                ("ReplayRecorder::StopRecording", "replay"),
                ("SetBattleState LEAVE", "legacy"),
                ("SetBattleState WAIT", "legacy"),
                ("SetBattleState UNLOAD", "legacy"),
                ("SetBattleState UNLOADED", "legacy"),
            ]
        )
        self.assertIsNone(sessionizer.current)
        self.assertEqual(len(sessionizer.closed), 1)
        session = sessionizer.closed[0]
        self.assertEqual(session.status, "complete")
        self.assertEqual(session.mode, "regular")
        self.assertEqual(session.map, "savanna")
        self.assertEqual(session.self_vehicle_id, 1087801153)
        self.assertEqual(session.team_id, 2)
        self.assertEqual(session.observer_mode, 0)
        self.assertTrue(session.self_left_world)
        self.assertEqual(session.modules["left_track"]["last_event"], "damaged")
        # The Game mode line precedes CREATED and is adopted into the battle.
        self.assertEqual(session.first_line_no, 1)
        self.assertEqual(session.raw_line_count, 17)

        types = {event.event_type for event in events}
        for expected in {
            "battle_created",
            "battle_started",
            "self_vehicle_id",
            "team_id",
            "observer_mode",
            "replay_recording_started",
            "replay_recording_stopped",
            "module_damaged",
            "vehicle_left_world",
            "self_vehicle_left_world",
            "battle_state",
        }:
            self.assertIn(expected, types)

        module_event = next(
            event for event in events if event.event_type == "module_damaged"
        )
        self.assertEqual(module_event.payload["module_level"], 2)
        self.assertEqual(module_event.payload["level"], "I")
        self.assertEqual(module_event.payload["attribution"], "unknown")

        created = next(event for event in events if event.event_type == "battle_created")
        self.assertEqual(created.payload["mode"], "regular")
        self.assertEqual(created.payload["mode_source_line"], 1)

        leave = next(event for event in events if event.event_type == "vehicle_left_world")
        self.assertIn("not evidence of death", leave.payload["note"])

    def test_stale_mode_line_is_not_adopted(self) -> None:
        sessionizer, _ = run_sequence(
            [
                ("Game mode: regular", "battle"),
                ("noise one", "battle"),
                ("noise two", "battle"),
                ("noise three", "battle"),
                ("noise four", "battle"),
                ("noise five", "battle"),
                ("noise six", "battle"),
                ("SetBattleState CREATED", "legacy"),
            ]
        )
        session = sessionizer.current
        self.assertIsNotNone(session)
        self.assertIsNone(session.pending_mode_line)
        self.assertEqual(session.first_line_no, 8)
        self.assertEqual(session.raw_line_count, 1)

    def test_shell_warning_is_not_a_shot(self) -> None:
        _, events = run_sequence(
            [
                ("Game mode: regular", "battle"),
                ("SetBattleState CREATED", "legacy"),
                ("Can't find proper shell type: IMPROVED_DETECTION", "battle"),
            ]
        )
        warning = next(
            event for event in events if event.event_type == "client_shell_type_warning"
        )
        self.assertIn("not treated as a shot", warning.payload["note"])
        self.assertFalse(any(event.event_type == "shot" for event in events))

    def test_leave_world_is_not_death(self) -> None:
        _, events = run_sequence(
            [
                ("SetBattleState CREATED", "legacy"),
                (
                    "VehicleGameLogic::onLeaveWorld id:  1087801153 isPlayer: 1",
                    "battle",
                ),
            ]
        )
        leave = next(event for event in events if event.event_type == "vehicle_left_world")
        self.assertTrue(leave.payload["is_player"])
        self.assertIn("not evidence of death", leave.payload["note"])

    def test_second_created_supersedes_open_battle(self) -> None:
        sessionizer, _ = run_sequence(
            [
                ("SetBattleState CREATED", "legacy"),
                ("SetBattleState LOADED", "legacy"),
                ("SetBattleState CREATED", "legacy"),
            ]
        )
        self.assertEqual(len(sessionizer.closed), 1)
        self.assertEqual(sessionizer.closed[0].closed_reason, "superseded_by_new_battle")
        self.assertIsNotNone(sessionizer.current)
        self.assertEqual(sessionizer.current.status, "open")

    def test_module_level_name_does_not_replace_log_level(self) -> None:
        _, events = run_sequence(
            [
                ("Game mode: regular", "battle"),
                ("SetBattleState CREATED", "legacy"),
                ("[Destroyed] modules: ammo_bay - 3", "battle"),
            ]
        )
        event = next(event for event in events if event.event_type == "module_destroyed")
        self.assertEqual(event.payload["module"], "ammo_bay")
        self.assertEqual(event.payload["module_level"], 3)
        self.assertEqual(event.payload["level"], "I")

    def test_local_offset_is_derived(self) -> None:
        sessionizer, _ = run_sequence(
            [
                (
                    "Local time: 15:00:00 (Asia/Yekaterinburg)",
                    "base",
                )
            ]
        )
        self.assertEqual(sessionizer.local_offset["offset_seconds"], 18000)
        self.assertEqual(sessionizer.local_offset["provenance"], "derived")

    def test_negative_ingest_delay_is_preserved(self) -> None:
        sessionizer = Sessionizer(session_factory)
        line = make_line(
            "SetBattleState CREATED",
            tag="legacy",
            line_no=1,
            when=FIXED_TIME,
            delivery=Delivery.LIVE_TAIL,
        )
        line.delivered_at = FIXED_TIME - timedelta(seconds=0.5)
        result = sessionizer.feed(line)
        event = next(item for item in result.events if item.event_type == "battle_created")
        self.assertEqual(event.ingest_delay_ms, -500.0)


if __name__ == "__main__":
    unittest.main()
