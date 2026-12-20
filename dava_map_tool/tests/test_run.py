import unittest

from run import choose_spawn_variants, _erase_legacy_spawn_markers
import numpy as np


class SpawnGroupTests(unittest.TestCase):
    def setUp(self):
        self.points = [
            {"kind":"spawn","name":"Spawn11","mode":None},
            {"kind":"spawn","name":"Spawn21","mode":None},
            {"kind":"spawn","name":"Spawn_02_11","mode":"02"},
            {"kind":"spawn","name":"Spawn_02_12","mode":"02"},
            {"kind":"spawn","name":"Spawn_02_21","mode":"02"},
            {"kind":"spawn","name":"Spawn_03_11","mode":"03"},
            {"kind":"control","name":"Control1"},
        ]

    def test_encounter_uses_default_and_supremacy_uses_largest_tagged(self):
        variants, meta = choose_spawn_variants(self.points)
        self.assertEqual(sum(p["kind"] == "spawn" for p in variants["encounter"]), 2)
        self.assertEqual(sum(p["kind"] == "spawn" for p in variants["supremacy"]), 3)
        self.assertEqual(meta["supremacy_group"], "02")
        self.assertTrue(meta["ambiguous_supremacy"])
        self.assertEqual(sum(p["kind"] == "control" for p in variants["encounter"]), 1)
        self.assertEqual(sum(p["kind"] == "control" for p in variants["supremacy"]), 0)

    def test_explicit_groups_are_respected(self):
        variants, meta = choose_spawn_variants(self.points, "03", "02")
        self.assertEqual(meta["encounter_group"], "02")
        self.assertEqual(meta["supremacy_group"], "03")
        self.assertEqual(len(variants["encounter"]), 4)
        self.assertEqual(len(variants["supremacy"]), 1)

    def test_missing_group_raises(self):
        with self.assertRaisesRegex(ValueError, "не найдена"):
            choose_spawn_variants(self.points, "99")

    def test_no_default_spawn_falls_back_and_reports(self):
        variants, meta = choose_spawn_variants([{"kind":"spawn","mode":"04"}])
        self.assertEqual(meta["encounter_group"], "fallback:04")
        self.assertEqual(len(variants["encounter"]), 1)



    def test_numeric_capture_trio_is_supremacy_only(self):
        points = [
            {"kind": "control", "name": "Control1", "mode": "encounter"},
            {"kind": "control", "name": "1.sc2", "mode": "supremacy", "label": "1"},
            {"kind": "control", "name": "2.sc2", "mode": "supremacy", "label": "2"},
            {"kind": "control", "name": "3.sc2", "mode": "supremacy", "label": "3"},
        ]
        variants, _ = choose_spawn_variants(points)
        self.assertEqual([p["name"] for p in variants["encounter"]], ["Control1"])
        self.assertEqual([p["name"] for p in variants["supremacy"]], ["1.sc2", "2.sc2", "3.sc2"])

    def test_legacy_background_spawn_team_colors_are_erased(self):
        image = np.full((40, 40, 3), (90, 75, 60), dtype=np.uint8)
        # Simulate the old converter's green spawn diamond and white border.
        for y in range(13, 28):
            for x in range(13, 28):
                if abs(x-20) + abs(y-20) <= 6:
                    image[y, x] = (46, 204, 64)
        image[13, 20] = (255, 255, 255)
        cleaned = _erase_legacy_spawn_markers(image, (0, 0, 40, 40),
            [{"kind":"spawn", "position":[20, 20, 0]}])
        self.assertFalse(np.any(np.all(cleaned == (46, 204, 64), axis=2)))
        self.assertTrue(np.all(cleaned[20, 20] == (90, 75, 60)))


if __name__ == "__main__":
    unittest.main()
