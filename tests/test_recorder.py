from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from wotb_telemetry.recorder import Recorder


class RecorderRunTests(unittest.TestCase):
    def test_refresh_run_tracks_source_rotation_and_totals(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            recorder = Recorder(
                root / "run",
                install_info={},
                source_log=root / "blitz-logs_old.txt",
                source_kind="live_watch",
            )
            try:
                recorder.battle_count = 1
                recorder.events_written = 2
                recorder.set_source_log(root / "blitz-logs_new.txt")
                manifest = json.loads(
                    (root / "run" / "run.json").read_text(encoding="utf-8")
                )
                self.assertEqual(manifest["status"], "running")
                self.assertEqual(manifest["source_log"], str(root / "blitz-logs_new.txt"))
                self.assertEqual(manifest["totals"]["battles_started"], 1)
                self.assertEqual(manifest["totals"]["events_written"], 2)
            finally:
                recorder.close()


if __name__ == "__main__":
    unittest.main()
