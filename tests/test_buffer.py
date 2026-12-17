from __future__ import annotations

import unittest

from wotb_telemetry.buffer import EventBuffer


class EventBufferTests(unittest.TestCase):
    def test_flushes_automatically_at_capacity(self) -> None:
        written: list[int] = []
        buffer = EventBuffer(written.append, max_events=2, max_seconds=60)
        self.assertEqual(buffer.add(1), 0)
        self.assertEqual(buffer.add(2), 2)
        self.assertEqual(written, [1, 2])
        self.assertEqual(len(buffer), 0)

    def test_flush_if_due_with_zero_window(self) -> None:
        written: list[int] = []
        buffer = EventBuffer(written.append, max_events=10, max_seconds=0.0)
        buffer.add(1)
        self.assertEqual(buffer.flush_if_due(), 1)
        self.assertEqual(written, [1])

    def test_flush_preserves_order(self) -> None:
        written: list[int] = []
        buffer = EventBuffer(written.append)
        buffer.add_many([3, 1, 2])
        self.assertEqual(buffer.flush(), 3)
        self.assertEqual(written, [3, 1, 2])
        self.assertEqual(buffer.flushed, 3)

    def test_empty_flush_is_noop(self) -> None:
        buffer = EventBuffer(lambda event: None)
        self.assertEqual(buffer.flush(), 0)
        self.assertEqual(buffer.flush_if_due(), 0)


if __name__ == "__main__":
    unittest.main()
