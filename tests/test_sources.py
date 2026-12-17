from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from wotb_telemetry.sources.game_log import TailReader
from wotb_telemetry.sources.results import BattleResultsSource


class TailReaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "blitz-logs_test.txt"
        self.path.write_text("first\nsecond\n", encoding="utf-8")
        self.readers: list[TailReader] = []

    def tearDown(self) -> None:
        for reader in self.readers:
            reader.close()
        self.temp.cleanup()

    def open(self, **kwargs) -> TailReader:
        reader = TailReader(self.path, **kwargs)
        self.readers.append(reader)
        return reader

    def test_final_poll_does_not_emit_trailing_blank_line(self) -> None:
        records = list(self.open().poll(final=True))
        self.assertEqual([record.raw for record in records], ["first", "second"])
        self.assertEqual([record.line_no for record in records], [1, 2])

    def test_incremental_poll_waits_for_newline(self) -> None:
        self.path.write_text("first\npart", encoding="utf-8")
        reader = self.open()
        self.assertEqual([record.raw for record in reader.poll()], ["first"])
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write("ial\n")
        self.assertEqual([record.raw for record in reader.poll()], ["partial"])

    def test_final_poll_emits_unterminated_last_line(self) -> None:
        self.path.write_text("first\nlast", encoding="utf-8")
        records = list(self.open().poll(final=True))
        self.assertEqual([record.raw for record in records], ["first", "last"])

    def test_start_at_end_ignores_existing_content(self) -> None:
        reader = self.open(start_at_end=True)
        self.assertEqual(list(reader.poll()), [])
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write("new\n")
        self.assertEqual([record.raw for record in reader.poll()], ["new"])

    def test_changed_on_disk_sees_open_handle_append_and_clears_after_poll(self) -> None:
        reader = self.open()
        self.assertEqual([record.raw for record in reader.poll()], ["first", "second"])
        self.assertFalse(reader.changed_on_disk())
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write("third\n")
            handle.flush()
            self.assertTrue(reader.changed_on_disk())
            self.assertEqual([record.raw for record in reader.poll()], ["third"])
            self.assertFalse(reader.changed_on_disk())

    def test_changed_on_disk_sees_truncation(self) -> None:
        reader = self.open()
        list(reader.poll())
        self.path.write_text("x\n", encoding="utf-8")
        self.assertTrue(reader.changed_on_disk())


class ResultsSourceTests(unittest.TestCase):
    def test_index_is_discovered_after_source_creation(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            results = Path(temp) / "battle_results"
            account = results / "58635415_Russia"
            account.mkdir(parents=True)
            source = BattleResultsSource(results, None)
            self.assertEqual(source.results_index(), [])
            index = account / "results_list.yaml"
            index.write_text(
                "arenaUniqueIDs: [{arenaEndTime: 1797327875, "
                "arenaUniqueId: 3470317122945569582}]\n",
                encoding="utf-8",
            )
            entries = source.results_index()
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["arena_unique_id"], 3470317122945569582)
            self.assertEqual(source.describe()["index"], str(index))


if __name__ == "__main__":
    unittest.main()
