import unittest

from run import choose_spawn_variants


class SpawnVariantTests(unittest.TestCase):
    def test_encounter_uses_untagged_and_supremacy_uses_largest_tagged(self):
        points = [
            {"kind": "spawn", "name": "Spawn11", "mode": None},
            {"kind": "spawn", "name": "Spawn21", "mode": None},
            {"kind": "spawn", "name": "Spawn_02_11", "mode": "02"},
            {"kind": "spawn", "name": "Spawn_02_12", "mode": "02"},
            {"kind": "spawn", "name": "Spawn_02_21", "mode": "02"},
            {"kind": "spawn", "name": "Spawn_03_11", "mode": "03"},
            {"kind": "control", "name": "Control1"},
        ]
        variants, meta = choose_spawn_variants(points)
        self.assertEqual(sum(p["kind"] == "spawn" for p in variants["encounter"]), 2)
        self.assertEqual(sum(p["kind"] == "spawn" for p in variants["supremacy"]), 3)
        self.assertEqual(meta["supremacy_group"], "02")
        self.assertEqual(sum(p["kind"] == "control" for p in variants["supremacy"]), 1)

    def test_explicit_encounter_group(self):
        points = [
            {"kind": "spawn", "name": "Spawn11", "mode": None},
            {"kind": "spawn", "name": "Spawn_02_11", "mode": "02"},
            {"kind": "spawn", "name": "Spawn_02_21", "mode": "02"},
        ]
        variants, meta = choose_spawn_variants(points, requested_encounter_group="02")
        self.assertEqual(meta["encounter_group"], "explicit group 02")
        self.assertEqual(len(variants["encounter"]), 2)

    def test_explicit_supremacy_group(self):
        points = [
            {"kind": "spawn", "name": "Spawn_01_11", "mode": "01"},
            {"kind": "spawn", "name": "Spawn_02_11", "mode": "02"},
            {"kind": "spawn", "name": "Spawn_02_21", "mode": "02"},
        ]
        variants, meta = choose_spawn_variants(points, "01")
        self.assertEqual(meta["supremacy_group"], "01")
        self.assertEqual(len(variants["supremacy"]), 1)

    def test_missing_explicit_group_fails_clearly(self):
        with self.assertRaisesRegex(ValueError, "не найдена"):
            choose_spawn_variants([], "99")


if __name__ == "__main__":
    unittest.main()
