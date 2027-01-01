
from __future__ import annotations

import inspect
import unittest

from coding_wand.antigravity_runner import AntigravityRunner
from coding_wand.claude_runner import ClaudeRunner
from coding_wand.codex_runner import CodexRunner


class TurnLimits(unittest.TestCase):
    def test_twelve_hours_in_all_and_fifteen_minutes_without_output_for_every_backend(self) -> None:
        for runner in (ClaudeRunner, CodexRunner, AntigravityRunner):
            with self.subTest(runner=runner.__name__):
                parameters = inspect.signature(runner.__init__).parameters
                self.assertEqual(parameters["total_timeout"].default, 12 * 3600.0)
                self.assertEqual(parameters["idle_timeout"].default, 900.0)


if __name__ == "__main__":
    unittest.main()
