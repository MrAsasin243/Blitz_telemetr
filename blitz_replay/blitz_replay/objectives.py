"""Захват баз (точек): превращает состояния из арены в понятные действия."""

from __future__ import annotations

from dataclasses import dataclass

from .arena import ArenaEvent
from .protocol import ARENA_STRATEGIC_POINT_STATUS

# Буквы присвоены по порядку индексов; сверьте с миникартой.
BASE_NAMES = "ABCD"


@dataclass(frozen=True, slots=True)
class BaseEvent:
    time: float
    packet_index: int
    base: int
    action: str  # capture_start / capture_progress / progress_lost / capture_reset / captured
    progress: int
    capturing_team: int | None
    owner_team: int | None

    @property
    def name(self) -> str:
        return BASE_NAMES[self.base] if self.base < len(BASE_NAMES) else str(self.base)


def base_timeline(arena_events: list[ArenaEvent]) -> list[BaseEvent]:
    previous: dict[int, tuple[int, int | None]] = {}  # база -> (прогресс, владелец)
    last_capturer: dict[int, int | None] = {}
    timeline: list[BaseEvent] = []
    for event in arena_events:
        if event.event_type != ARENA_STRATEGIC_POINT_STATUS or "base" not in event.data:
            continue
        data = event.data
        base, progress, owner = data["base"], data["progress"], data["owner_team"]
        old_progress, old_owner = previous.get(base, (0, None))
        previous[base] = (progress, owner)
        capturer = data["capturing_team"] or last_capturer.get(base)
        if data["capturing_team"]:
            last_capturer[base] = data["capturing_team"]
        if owner and owner != old_owner:
            action = "captured"
        elif progress > old_progress:
            action = "capture_progress" if old_progress else "capture_start"
        elif progress < old_progress:
            action = "progress_lost" if progress else "capture_reset"
        else:
            continue  # состояние не изменилось
        timeline.append(BaseEvent(
            event.time, event.packet_index, base, action, progress,
            capturer, owner,
        ))
    return timeline
