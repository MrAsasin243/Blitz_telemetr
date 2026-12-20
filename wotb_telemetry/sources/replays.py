"""Replay archive adapter (metadata only).

Finalized ``*.tbreplay`` archives are never opened here: this adapter exposes
only file facts that are safe to observe at any time, including while a battle
is running. The growing preliminary ``recording_*.tbreplay/data.replay``
stream is read incrementally by the separate ``wotb_telemetry.live_replay``
parser, which publishes only a visibility-gated view (own vehicle and allies
always; enemies only inside confirmed ``Visibility=True`` intervals; non-roster
entities excluded).

The raw preliminary stream contains movement and events of entities the
player cannot see; raw bytes are never published or exported.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..artifacts import scan_replays


class ReplaySource:
    kind = "replays"
    format = "*.tbreplay file metadata"
    # Finalized archive contents are not read live by this adapter.
    live_content_allowed = False
    # The preliminary recording data.replay has a separate gated reader.
    live_recording_content_allowed = True

    def __init__(self, directory: Path | None):
        self.directory = directory

    @property
    def available(self) -> bool:
        return self.directory is not None and self.directory.is_dir()

    def scan(self) -> list[dict[str, Any]]:
        return scan_replays(self.directory)

    def describe(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "path": str(self.directory) if self.directory else None,
            "available": self.available,
            "format": self.format,
            "content_read_live": False,
            "live_recording_content_allowed": True,
            "live_recording_reader": "wotb_telemetry.live_replay",
            "provenance": "observed metadata",
            "limitations": [
                "a finalized replay file can exist before the battle ends; its archive contents are never opened by this adapter",
                "the preliminary recording_<nick>.tbreplay/data.replay stream is read incrementally by live_replay only as a visibility-gated view (own vehicle and allies always; enemies only inside confirmed Visibility=True intervals; non-roster entities excluded)",
                "the raw preliminary stream contains hidden entities; raw bytes and ungated state are never displayed, exported or published",
                "finalized replay archives may contain information the player did not have in battle; post-battle parsing belongs to blitz_replay, not this adapter",
            ],
        }
