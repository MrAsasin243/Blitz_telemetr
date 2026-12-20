"""Post-battle results adapter.

Battle result files and results_list.yaml are written after a battle. They are
control material for validation, not live telemetry.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..artifacts import find_results_index, parse_results_index, scan_results


class BattleResultsSource:
    kind = "battle_results"
    format = "protobuf-like *_full.dat / *_short.dat plus results_list.yaml"
    live_content_allowed = False

    def __init__(self, directory: Path | None, index_path: Path | None):
        self.directory = directory
        self.index_path = index_path

    @property
    def available(self) -> bool:
        return self.directory is not None and self.directory.is_dir()

    def scan(self) -> list[dict[str, Any]]:
        return scan_results(self.directory)

    def results_index(self) -> list[dict[str, Any]]:
        # Resolve on every call: the index appears only after the battle and
        # may move between the results root and the account directory.
        dynamic = find_results_index(self.directory)
        path = dynamic or self.index_path
        return parse_results_index(path)

    def describe(self) -> dict[str, Any]:
        path = find_results_index(self.directory) or self.index_path
        return {
            "kind": self.kind,
            "path": str(self.directory) if self.directory else None,
            "index": str(path) if path else None,
            "available": self.available,
            "format": self.format,
            "content_read_live": False,
            "provenance": "observed after battle",
            "limitations": [
                "results arrive seconds after the battle and can be absent",
                "file names carry the arenaUniqueId used for association",
                "contents are not decoded by this prototype",
            ],
        }
