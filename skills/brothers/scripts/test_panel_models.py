import contextlib
import copy
import importlib.util
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location("panel", Path(__file__).with_name("panel.py"))
panel = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(panel)
BASELINE = json.loads(Path(__file__).resolve().parent.parent.joinpath("members.json").read_text())


class ModelSelectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="brothers-model-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.mem = copy.deepcopy(BASELINE)
        self.source = self.root / "selected.json"
        self.question = self.root / "question.md"
        self.target = self.root / "discussion"
        self.source.write_text(json.dumps(self.mem))
        self.question.write_text("Synthetic test question.")
        self.args = SimpleNamespace(dir=str(self.target), question=str(self.question), members=str(self.source))

    def init(self):
        with contextlib.redirect_stdout(io.StringIO()):
            panel.cmd_init(self.args)

    def test_the_example_is_valid(self):
        self.assertEqual(panel.validate_members(self.mem), self.mem)

    def test_exactly_three_vendors_required(self):
        del self.mem["agy"]
        with self.assertRaises(ValueError):
            panel.validate_members(self.mem)

    def test_wrong_vendor_is_rejected(self):
        self.mem["agy"]["model"] = "claude-opus-5-5"
        with self.assertRaises(ValueError):
            panel.validate_members(self.mem)

    def test_aliases_are_not_frozen_model_ids(self):
        for alias in ("default", "best", "latest", "fable", "claude-fable"):
            with self.subTest(alias=alias):
                self.mem["claude"]["model"] = alias
                with self.assertRaises(ValueError):
                    panel.validate_members(self.mem)

    def test_invalid_effort_rejected(self):
        self.mem["codex"]["effort"] = "automatic-best"
        with self.assertRaises(ValueError):
            panel.validate_members(self.mem)

    def test_effort_whitelist_is_per_vendor(self):
        self.mem["codex"]["effort"] = "ultra"
        self.assertEqual(panel.validate_members(self.mem)["codex"]["effort"], "ultra")
        self.mem["claude"]["effort"] = "ultra"
        with self.assertRaises(ValueError):
            panel.validate_members(self.mem)

    def test_anonymized_labels_preserved(self):
        self.mem["agy"]["label"] = "A"
        with self.assertRaises(ValueError):
            panel.validate_members(self.mem)

    def test_whitespace_in_model_rejected(self):
        self.mem["agy"]["model"] += " "
        with self.assertRaises(ValueError):
            panel.validate_members(self.mem)

    def test_selected_models_and_evidence_are_frozen(self):
        self.mem["agy"]["selection_reason"] = "Synthetic evidence"
        self.source.write_text(json.dumps(self.mem))
        self.init()
        self.source.write_text("{}")
        self.assertEqual(panel.members(str(self.target)), self.mem)

    def test_corrupt_snapshot_fails_closed(self):
        self.init()
        (self.target / "panel.json").write_text("{broken")
        with self.assertRaisesRegex(SystemExit, "no other models"):
            panel.members(str(self.target))

    def test_missing_snapshot_fails_closed(self):
        with self.assertRaisesRegex(SystemExit, "no other models"):
            panel.members(str(self.target))

    def test_missing_selected_file_cannot_fallback(self):
        self.args.members = str(self.root / "missing.json")
        with self.assertRaisesRegex(SystemExit, "no other models"):
            self.init()
        self.assertFalse(self.target.exists())

    def test_invalid_selected_file_cannot_fallback(self):
        self.source.write_text("[]")
        with self.assertRaises(SystemExit):
            self.init()
        self.assertFalse(self.target.exists())

    def test_reinit_does_not_overwrite_existing_discussion(self):
        self.init()
        before = (self.target / "panel.json").read_bytes()
        with self.assertRaisesRegex(SystemExit, "nothing is overwritten"):
            self.init()
        self.assertEqual((self.target / "panel.json").read_bytes(), before)

    def test_round_data_without_snapshot_prevents_reinit(self):
        (self.target / "r1").mkdir(parents=True)
        with self.assertRaises(SystemExit):
            self.init()
        self.assertFalse((self.target / "panel.json").exists())

    def test_cli_requires_explicit_model_selection(self):
        argv = ["panel.py", "init", "--dir", str(self.target), "--question", str(self.question)]
        with patch("sys.argv", argv), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as error:
                panel.main()
        self.assertEqual(error.exception.code, 2)
        self.assertFalse(self.target.exists())


if __name__ == "__main__":
    unittest.main()
