from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from wotb_telemetry.config import Settings
from wotb_telemetry.discovery import find_results_index, resolve_sources


class DiscoveryTests(unittest.TestCase):
    def test_find_results_index_prefers_newest_account_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "battle_results"
            account = root / "58635415_Russia"
            account.mkdir(parents=True)
            root_index = root / "results_list.yaml"
            account_index = account / "results_list.yaml"
            root_index.write_text("arenaUniqueIDs: []\n", encoding="utf-8")
            account_index.write_text("arenaUniqueIDs: []\n", encoding="utf-8")
            os.utime(root_index, (1000, 1000))
            os.utime(account_index, (2000, 2000))
            self.assertEqual(find_results_index(root), account_index)
            self.assertIsNone(find_results_index(root / "missing"))

    def test_resolve_sources_finds_account_results_index(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            data = root / "TanksBlitz"
            account = data / "battle_results" / "58635415_Russia"
            account.mkdir(parents=True)
            index = account / "results_list.yaml"
            index.write_text("arenaUniqueIDs: []\n", encoding="utf-8")
            settings = Settings(
                install_dir=root / "missing_install",
                data_dir=data,
                log_path=data / "blitz-logs_test.txt",
                output_dir=root / "out",
            )
            sources = resolve_sources(settings)
            self.assertEqual(sources["results_index"], index)
            self.assertEqual(sources["results_dir"], data / "battle_results")


if __name__ == "__main__":
    unittest.main()
