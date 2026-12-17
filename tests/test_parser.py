from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from wotb_telemetry.models import Delivery
from wotb_telemetry.parser import detect_local_offset, parse_source_line
from wotb_telemetry.util import LogClock


class LogClockTests(unittest.TestCase):
    def test_midnight_rollover_is_monotonic(self) -> None:
        clock = LogClock(datetime(2026, 12, 15, 23, 59, 59, 500000, tzinfo=timezone.utc))
        after_midnight = clock.resolve("00:00:01.000")
        self.assertEqual(after_midnight.date().isoformat(), "2026-12-16")
        later = clock.resolve("00:00:02.000")
        self.assertEqual((later - after_midnight).total_seconds(), 1.0)
        self.assertEqual(clock.rollovers, 1)

    def test_first_line_uses_nearest_date(self) -> None:
        clock = LogClock(datetime(2026, 12, 15, 23, 0, tzinfo=timezone.utc))
        resolved = clock.resolve("01:00:00.000")
        self.assertEqual(resolved.isoformat(), "2026-12-16T01:00:00+00:00")


class ParserTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "blitz-logs_20261215100000.txt"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_parses_standard_line(self) -> None:
        raw = "10:00:00.123Z [I] [battle] Battle started on map: savanna"
        self.path.write_text(raw + "\n", encoding="utf-8")
        clock = LogClock(datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc))
        line = parse_source_line(
            raw,
            path=self.path,
            line_no=7,
            byte_offset=1234,
            clock=clock,
            delivery=Delivery.OFFLINE_SCAN,
        )
        self.assertEqual(line.level, "I")
        self.assertEqual(line.tag, "battle")
        self.assertEqual(line.message, "Battle started on map: savanna")
        self.assertEqual(line.occurred_at.isoformat(), "2026-12-15T10:00:00.123000+00:00")
        self.assertEqual(line.source.line_no, 7)
        self.assertEqual(line.source.byte_offset, 1234)
        self.assertTrue(line.date_inferred)
        self.assertIsNotNone(line.source.file_mtime)

    def test_malformed_line_is_preserved_without_time(self) -> None:
        raw = "not a blitz log line"
        self.path.write_text(raw + "\n", encoding="utf-8")
        clock = LogClock(datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc))
        line = parse_source_line(
            raw, path=self.path, line_no=1, byte_offset=0, clock=clock
        )
        self.assertIsNone(line.occurred_at)
        self.assertIsNone(line.message)
        self.assertEqual(line.raw, raw)
        self.assertEqual(line.source.line_no, 1)

    def test_detect_local_offset_from_client_line(self) -> None:
        self.path.write_text(
            "09:59:59.000Z [I] [base] hello\n"
            "10:00:00.000Z [I] [base] Local time: 15:00:00 (Asia/Yekaterinburg)\n",
            encoding="utf-8",
        )
        detected = detect_local_offset(self.path)
        self.assertIsNotNone(detected)
        self.assertEqual(detected["offset_seconds"], 18000)
        self.assertEqual(detected["zone"], "Asia/Yekaterinburg")
        self.assertEqual(detected["provenance"], "derived")
        self.assertEqual(detected["source_line"], 2)

    def test_detect_local_offset_handles_absent_line(self) -> None:
        self.path.write_text("10:00:00.000Z [I] [base] hello\n", encoding="utf-8")
        self.assertIsNone(detect_local_offset(self.path))


if __name__ == "__main__":
    unittest.main()
