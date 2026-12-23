"""Тесты blitz_schema. Запуск: python -m unittest discover tests_blitz_schema

Основаны на сохранённой схеме schemas/26.12.1_ruby и не требуют exe.
Тест извлечения запускается, только если задана переменная BLITZ_EXE.
"""

import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from blitz_replay import protocol, versions  # noqa: E402
from blitz_schema.contract import SIZE_RULES, check_fields, check_layout  # noqa: E402
from blitz_schema.diffing import diff_layout, diff_protos  # noqa: E402

BASE = ROOT / "schemas" / "26.12.1_ruby"


def load(name):
    return json.loads((BASE / name).read_text(encoding="utf-8"))


class ContractTest(unittest.TestCase):
    def test_committed_schema_satisfies_contract(self):
        failed = [r for r in check_fields(load("protos.json")) + check_layout(load("layout.json")) if not r.ok]
        self.assertEqual(failed, [])

    def test_renumbered_field_is_reported_with_hint(self):
        protos = copy.deepcopy(load("protos.json"))
        msg = protos["UpdateArena.proto"]["messages"]["StrategicPointStatus"]
        msg["9"] = msg.pop("7")
        failed = [r for r in check_fields(protos) if not r.ok]
        self.assertEqual(len(failed), 1)
        self.assertIn("9", failed[0].detail)
        self.assertEqual(failed[0].used_by, "arena._base_capture")

    def test_changed_size_and_removed_method(self):
        layout = copy.deepcopy(load("layout.json"))
        layout["Vehicle"]["methods"]["2"] = 9
        del layout["Avatar"]["methods"]["33"]
        failed = [r for r in check_layout(layout) if not r.ok]
        self.assertEqual(len(failed), 2)

    def test_variable_size_rule_rejects_fixed(self):
        layout = copy.deepcopy(load("layout.json"))
        layout["Avatar"]["methods"]["55"] = 10  # было «переменная»
        self.assertEqual(len([r for r in check_layout(layout) if not r.ok]), 1)

    def test_missing_class_is_reported(self):
        layout = copy.deepcopy(load("layout.json"))
        layout["Vehicle"]["methods"] = None
        self.assertGreater(len([r for r in check_layout(layout) if not r.ok]), 0)

    def test_every_arena_event_has_a_rule(self):
        from blitz_schema.contract import FIELD_RULES
        rules = {(r.name, r.number) for r in FIELD_RULES if r.message == "UpdateArena"}
        self.assertEqual(rules, set(protocol.ARENA_EVENTS.values()))


class DiffTest(unittest.TestCase):
    def test_identical_has_no_changes(self):
        self.assertEqual(diff_protos(load("protos.json"), load("protos.json")), ([], 0))
        self.assertEqual(diff_layout(load("layout.json"), load("layout.json")), ([], 0))

    def test_harmless_addition_is_not_flagged(self):
        layout = copy.deepcopy(load("layout.json"))
        layout["Avatar"]["methods"]["61"] = 12
        lines, risky = diff_layout(load("layout.json"), layout)
        self.assertEqual((len(lines), risky), (1, 0))

    def test_used_field_change_is_flagged(self):
        protos = copy.deepcopy(load("protos.json"))
        protos["UpdateArena.proto"]["messages"]["WinPoints"]["2"]["name"] = "score"
        lines, risky = diff_protos(load("protos.json"), protos)
        self.assertEqual(risky, 1)
        self.assertIn("ИСПОЛЬЗУЕТСЯ ДЕКОДЕРОМ", lines[0])


class VersionsTest(unittest.TestCase):
    def test_known_version_is_verified(self):
        self.assertTrue(versions.is_verified("26.12.1_ruby"))
        self.assertIsNone(versions.warning_for("26.12.1_ruby"))

    def test_unknown_version_warns(self):
        text = versions.warning_for("99.0.0_x")
        self.assertIn("99.0.0_x", text)
        self.assertIn("blitz_schema", text)


@unittest.skipUnless(os.environ.get("BLITZ_EXE"), "задайте BLITZ_EXE=путь/к/tanksblitz.exe")
class ExtractTest(unittest.TestCase):
    def test_extract_reproduces_committed_schema(self):
        from blitz_schema import extract

        with tempfile.TemporaryDirectory() as tmp:
            out = extract.run(Path(os.environ["BLITZ_EXE"]), Path(tmp), None, False, say=lambda *_: None)
            for name in ("protos.json", "layout.json"):
                self.assertEqual(
                    json.loads((out / name).read_text(encoding="utf-8")), load(name), name
                )


if __name__ == "__main__":
    unittest.main()
