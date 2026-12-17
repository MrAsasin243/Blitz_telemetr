from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from wotb_telemetry.artifacts import (
    associate,
    filename_local_start,
    new_entries,
    parse_results_index,
    result_metadata,
    replay_metadata,
    scan_replays,
    scan_results,
)
from wotb_telemetry.models import BattleSession

ARENA = 3470317122945569582


class ArtifactTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.replays = self.root / "replays"
        self.results = self.root / "battle_results" / "58635415_Russia"
        self.replays.mkdir(parents=True)
        self.results.mkdir(parents=True)
        self.index = self.root / "battle_results" / "results_list.yaml"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_replay_metadata_reads_only_file_facts(self) -> None:
        local_start = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M")
        path = self.replays / f"{local_start}__Player_Tank_{ARENA}.tbreplay"
        path.write_bytes(b"replay bytes")
        meta = replay_metadata(path)
        self.assertEqual(meta["kind"], "replay")
        self.assertEqual(meta["arena_unique_id"], ARENA)
        self.assertFalse(meta["content_read"])
        self.assertEqual(meta["filename_local_time"], local_start.split("_")[1])
        self.assertEqual(meta["size"], len(b"replay bytes"))

    def test_result_metadata_and_filename_arena(self) -> None:
        path = self.results / f"{ARENA}_full.dat"
        path.write_bytes(b"result bytes")
        meta = result_metadata(path)
        self.assertEqual(meta["kind"], "battle_result")
        self.assertEqual(meta["arena_unique_id"], ARENA)
        self.assertEqual(meta["variant"], "full")
        self.assertFalse(meta["content_read"])

    def test_filename_local_start_applies_offset(self) -> None:
        path = Path("20261215_0136__Player_Tank_1.tbreplay")
        utc, local_text = filename_local_start(path, 18000)
        self.assertEqual(utc.isoformat(), "2026-12-14T20:36:00+00:00")
        self.assertEqual(local_text, "2026-12-15T01:36")

    def test_results_index_parses_both_key_orders(self) -> None:
        self.index.write_text(
            "arenaUniqueIDs: [\n"
            f"  {{arenaEndTime: 1797327875, arenaUniqueId: {ARENA}, isExcellentBattle: false}},\n"
            "  {arenaUniqueId: 3470317122945569583, arenaEndTime: 1797327999},\n"
            "]\n",
            encoding="utf-8",
        )
        entries = parse_results_index(self.index)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["arena_unique_id"], ARENA)
        self.assertEqual(entries[1]["arena_unique_id"], 3470317122945569583)
        self.assertEqual(entries[0]["provenance"], "observed")

    def test_associate_uses_arena_id_for_results(self) -> None:
        now = datetime.now(timezone.utc)
        local_start = now.strftime("%Y%m%d_%H%M")
        replay = self.replays / f"{local_start}__Player_Tank_{ARENA}.tbreplay"
        replay.write_bytes(b"replay")
        full = self.results / f"{ARENA}_full.dat"
        short = self.results / f"{ARENA}_short.dat"
        full.write_bytes(b"full")
        short.write_bytes(b"short")
        self.index.write_text(
            f"arenaUniqueIDs: [{{arenaEndTime: {int(now.timestamp())}, "
            f"arenaUniqueId: {ARENA}, isExcellentBattle: false}}]\n",
            encoding="utf-8",
        )
        session = BattleSession(
            battle_id="battle",
            log_path=Path("log.txt"),
            log_mtime=now,
            created_at=now,
            received_at=now,
            started_at=now,
            closed_at=now + timedelta(seconds=5),
            status="complete",
        )
        artifacts, arena = associate(
            session,
            replays=scan_replays(self.replays),
            results=scan_results(self.root / "battle_results"),
            results_index=parse_results_index(self.index),
            offset_seconds=0,
            allow_hash=False,
        )
        self.assertEqual(session.arena_unique_id, ARENA)
        self.assertEqual(session.replay_path, str(replay))
        self.assertEqual(set(session.battle_results), {"full", "short"})
        self.assertEqual(arena["arena_unique_id"], ARENA)
        self.assertFalse(arena["content_read_during_battle"])
        kinds = [item["kind"] for item in artifacts]
        self.assertEqual(kinds.count("replay"), 1)
        self.assertEqual(kinds.count("battle_result"), 2)
        self.assertEqual(kinds.count("results_index_entry"), 1)
        self.assertFalse(any("sha256" in item for item in artifacts))

    def test_associate_without_replay_leaves_arena_unknown(self) -> None:
        now = datetime.now(timezone.utc)
        session = BattleSession(
            battle_id="battle",
            log_path=Path("log.txt"),
            log_mtime=now,
            created_at=now,
            received_at=now,
            started_at=now,
            wait_at=now + timedelta(seconds=5),
        )
        artifacts, arena = associate(
            session,
            replays=[],
            results=[],
            results_index=[],
            offset_seconds=0,
        )
        self.assertEqual(artifacts, [])
        self.assertIsNone(arena["arena_unique_id"])
        self.assertIsNone(session.replay_path)

    def test_new_entries_filters_known_paths(self) -> None:
        rows = [{"path": "a"}, {"path": "b"}]
        self.assertEqual(new_entries(rows, {"a"}), [{"path": "b"}])
        self.assertEqual(new_entries(rows, {"a", "b"}), [])


if __name__ == "__main__":
    unittest.main()
