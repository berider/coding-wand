import os
import tempfile
import unittest
from pathlib import Path

from coding_wand import housekeeping
from coding_wand.config import ConfigError, Settings


class HousekeepingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.logs = Path(self.temporary.name) / "turn-logs"
        self.logs.mkdir()
        self.now = 1_800_000_000.0

    def file(self, name: str, age_days: float, size: int = 10) -> Path:
        path = self.logs / name
        path.write_bytes(b"x" * size)
        stamp = self.now - age_days * 86400
        os.utime(path, (stamp, stamp))
        return path

    def test_old_logs_go_new_ones_stay(self) -> None:
        old, new = self.file("old.jsonl", 31, 100), self.file("new.jsonl", 29)
        sub = self.logs / "keep"
        sub.mkdir()
        self.assertEqual(housekeeping.prune_turn_logs(self.logs, 30, now=self.now), (1, 100))
        self.assertFalse(old.exists())
        self.assertTrue(new.exists() and sub.exists())
        self.file("older.jsonl", 400)
        self.assertEqual(housekeeping.prune_turn_logs(self.logs, 0, now=self.now), (0, 0))
        self.assertEqual(housekeeping.prune_turn_logs(self.logs / "nope", 30, now=self.now), (0, 0))

    def test_due_runs_at_start_and_then_daily(self) -> None:
        import time
        self.now = time.time()
        housekeeping._last_run = None
        self.assertIsNone(housekeeping.due(clock=0.0))
        housekeeping.TURN_LOGS, housekeeping.TURN_LOG_DAYS = self.logs, 30
        try:
            self.file("old.jsonl", 40)
            self.assertEqual(housekeeping.due(clock=0.0), (1, 10))
            self.file("old2.jsonl", 40)
            self.assertIsNone(housekeeping.due(clock=3600.0))
            self.assertEqual(housekeeping.due(clock=90_000.0), (1, 10))
        finally:
            housekeeping.TURN_LOGS, housekeeping._last_run = None, None

    def test_config_key(self) -> None:
        root = Path(self.temporary.name)
        env = {"WAND_KEYFILE": str(root / "keyfile"), "WAND_ALLOWED_USER_IDS": "1", "WAND_ALLOWED_STREAM_IDS": "1",
               "WAND_WORKSPACE_ROOTS": str(root), "WAND_CLAUDE_HOME": str(root)}
        self.assertEqual(Settings.from_env(env).turn_log_days, 30)
        self.assertEqual(Settings.from_env({**env, "WAND_TURN_LOG_DAYS": "0"}).turn_log_days, 0)
        for bad in ("-1", "x", "4000"):
            with self.assertRaises(ConfigError):
                Settings.from_env({**env, "WAND_TURN_LOG_DAYS": bad})


if __name__ == "__main__":
    unittest.main()
