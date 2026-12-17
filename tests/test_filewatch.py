from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

from wotb_telemetry.filewatch import DirectoryChangeNotifier


class DirectoryChangeNotifierTests(unittest.TestCase):
    def test_missing_directory_is_reported_as_unsupported(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            notifier = DirectoryChangeNotifier(Path(temp) / "missing")
            self.assertFalse(notifier.supported)
            self.assertIsNotNone(notifier.error)
            notifier.close()

    @unittest.skipUnless(os.name == "nt", "Win32 change notifications only")
    def test_new_log_file_wakes_directory_notifier_promptly(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "blitz-logs_test.txt").write_text("first\n", encoding="utf-8")
            notifier = DirectoryChangeNotifier(root)
            self.addCleanup(notifier.close)
            if not notifier.supported:
                self.skipTest(f"file watch unavailable: {notifier.error}")
            self.assertFalse(notifier.wait(0.03))
            started = time.monotonic()
            new_log = root / "blitz-logs_rotated.txt"
            with new_log.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write("first line of rotated log\n")
                handle.flush()
                self.assertTrue(notifier.wait(1.0))
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 0.5)


if __name__ == "__main__":
    unittest.main()
