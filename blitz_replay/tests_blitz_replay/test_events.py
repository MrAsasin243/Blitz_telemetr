"""Тесты новых декодеров. Запуск: python -m unittest discover tests_blitz_replay"""

import glob
import math
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from blitz_replay import parse_replay
from blitz_replay.arena import ArenaEvent
from blitz_replay.events import parse_events
from blitz_replay.models import Shot, ProjectilePoint
from blitz_replay.objectives import base_timeline
from blitz_replay.stream import Packet
from blitz_replay.world import Projectile, link_destructions, link_projectiles


def packet(index, ptype, payload, clock=1.0):
    return Packet(index, 0, len(payload), ptype, clock, payload)


def capture(time, base=0, progress=0, capturing=None, owner=None):
    return ArenaEvent(
        time, int(time * 10), 12, "base_capture", 11,
        {"base": base, "progress": progress, "capturing_team": capturing,
         "owner_team": owner, "capture_stopped": False, "player_on_point": False},
        b"",
    )


class BaseTimelineTest(unittest.TestCase):
    def test_full_cycle(self):
        events = [
            capture(1, progress=3, capturing=1),
            capture(2, progress=50, capturing=1),
            capture(3, progress=20, capturing=1),   # сбили очки
            capture(4, progress=0, capturing=None),  # сброс
            capture(5, progress=0, owner=1),         # захват
        ]
        actions = [e.action for e in base_timeline(events)]
        self.assertEqual(
            actions,
            ["capture_start", "capture_progress", "progress_lost",
             "capture_reset", "captured"],
        )
        self.assertEqual(base_timeline(events)[3].capturing_team, 1)

    def test_no_change_is_skipped(self):
        events = [capture(1, progress=10, capturing=2), capture(2, progress=10, capturing=2)]
        self.assertEqual(len(base_timeline(events)), 1)


class DestructionTest(unittest.TestCase):
    def _create(self, entity, x, z):
        return packet(0, 5, struct.pack("<IH8x3f", entity, 3, x, 0.0, z) + b"\0" * 10)

    def _nested(self, entity, body, is_slice=1, clock=2.0):
        return packet(1, 32, struct.pack("<IBI", entity, is_slice, len(body)) + body, clock)

    def test_destruction_decoded_with_chunk(self):
        events = parse_events([self._create(7, 250.0, -50.0), self._nested(7, b"\xa0\x1b\x80\xe3\x02")])
        self.assertEqual(len(events.destructions), 1)
        d = events.destructions[0]
        self.assertEqual((d.entity, d.code, d.x, d.z), (7, 0xA0, 250.0, -50.0))
        self.assertFalse(events.undecoded)

    def test_unknown_entity_goes_to_undecoded(self):
        events = parse_events([self._nested(99, b"\x01\x02")])
        self.assertEqual(events.destructions, [])
        self.assertEqual(events.undecoded["packet_32"], 1)

    def test_link_to_nearby_shell(self):
        events = parse_events([self._create(7, 250.0, 50.0), self._nested(7, b"\xa0\x01", clock=2.0)])
        shot = Shot(2.0, 0, 1, 55, 0, 0, 0, 0, 1, 0, 0, 9.8, 100.0)
        end = ProjectilePoint(2.05, 1, 55, 260.0, 5.0, 60.0)
        info = link_destructions(events.destructions, [Projectile(shot, end)])
        self.assertEqual(info[0].projectile, 55)


class BallisticsTest(unittest.TestCase):
    def test_trajectory_hits_recorded_end_point(self):
        g, v = 9.8, (100.0, 20.0, 0.0)
        t = 1.5
        end = (v[0] * t, 5.0 + v[1] * t - 0.5 * g * t * t, 0.0)
        shot = Shot(0, 0, 1, 1, 0, 0.0, 5.0, 0.0, *v, g, 102.0)
        item = Projectile(shot, ProjectilePoint(0, 0, 1, *end))
        self.assertAlmostEqual(item.flight_time, t, places=6)
        last = item.trajectory(10)[-1]
        for a, b in zip(last, end):
            self.assertAlmostEqual(a, b, places=6)

    def test_outcomes(self):
        shot = Shot(0, 0, 1, 1, 0, 0, 0, 0, 1, 0, 0, 0, 1)
        self.assertEqual(Projectile(shot).outcome, "no_end_point")
        self.assertEqual(Projectile(shot, ProjectilePoint(0, 0, 1, 1, 1, 1)).outcome, "ground_or_object")


class ReplayIntegrationTest(unittest.TestCase):
    PATTERN = os.environ.get("BLITZ_REPLAYS", "/mnt/user-data/uploads/*.tbreplay")

    def test_real_replays(self):
        files = glob.glob(self.PATTERN)
        if not files:
            self.skipTest("нет реплеев (задайте BLITZ_REPLAYS)")
        errors = []
        for path in files:
            battle = parse_replay(path)
            self.assertTrue(battle.validation["damage_dealt_match"])
            self.assertEqual(len(battle.projectiles), len(battle.events.shots))
            self.assertTrue(battle.destructions)
            self.assertTrue(all(0 <= e.progress <= 100 for e in battle.base_events))
            for item in battle.projectiles:
                if item.end:
                    t = item.flight_time
                    shot = item.shot
                    y = shot.origin_y + shot.velocity_y * t - 0.5 * shot.gravity * t * t
                    errors.append(abs(y - item.end.y))
        # рикошеты и отражения выбиваются, поэтому проверяем долю по всем боям
        fit = sum(1 for e in errors if e < 0.5) / len(errors)
        self.assertGreater(fit, 0.9)


if __name__ == "__main__":
    unittest.main()
