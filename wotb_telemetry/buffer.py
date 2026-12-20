"""Bounded event buffer.

The buffer decouples log parsing from disk writes and bounds memory during a
burst of events. It is deliberately small: telemetry must reach disk quickly so
an interrupted battle still leaves a usable record.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Iterable


class EventBuffer:
    def __init__(
        self,
        sink: Callable[[Any], None],
        *,
        max_events: int = 256,
        max_seconds: float = 0.5,
    ):
        self.sink = sink
        self.max_events = max(1, max_events)
        self.max_seconds = max(0.0, max_seconds)
        self._items: list[Any] = []
        self._last_flush = time.monotonic()
        self.flushed = 0

    def __len__(self) -> int:
        return len(self._items)

    def add(self, event: Any) -> int:
        self._items.append(event)
        if len(self._items) >= self.max_events:
            return self.flush()
        return 0

    def add_many(self, events: Iterable[Any]) -> int:
        written = 0
        for event in events:
            written += self.add(event)
        return written

    def flush_if_due(self) -> int:
        if self._items and time.monotonic() - self._last_flush >= self.max_seconds:
            return self.flush()
        return 0

    def flush(self) -> int:
        if not self._items:
            self._last_flush = time.monotonic()
            return 0
        items = self._items
        self._items = []
        for event in items:
            self.sink(event)
        self.flushed += len(items)
        self._last_flush = time.monotonic()
        return len(items)
