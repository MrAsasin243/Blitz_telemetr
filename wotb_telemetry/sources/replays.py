"""Replay file adapter (metadata only).

Replay contents are deliberately out of scope for live collection and are never
opened here. The adapter exposes file facts that are safe to observe at any
time, including while a battle is running.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..artifacts import scan_replays


class ReplaySource:
    kind = "replays"
    format = "*.tbreplay file metadata"
    live_content_allowed = False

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
            "provenance": "observed metadata",
            "limitations": [
                "a replay file can exist before the battle ends",
                "contents may contain information the player did not have in battle",
                "post-battle parsing belongs to the offline replay module, not this adapter",
            ],
        }
