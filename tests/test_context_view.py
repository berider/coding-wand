from __future__ import annotations

import unittest

from coding_wand.claude_runner import TurnResult, TurnStatus_
from coding_wand.context_view import (
    AUTOCOMPACT, CLAUDE_COMPACT_RESERVE, DEFAULT, WINDOW, card_text, context_view, session_view, usable_limit,
)
from coding_wand.executor import TurnExecutor


class UsableLimitTests(unittest.TestCase):

    def test_claude_compacts_its_reserve_before_the_window(self) -> None:
        self.assertEqual(CLAUDE_COMPACT_RESERVE, 33_000)
        self.assertEqual(usable_limit("claude", 1_000_000, None), (967_000, DEFAULT))
        self.assertEqual(usable_limit("claude", 200_000, None), (167_000, DEFAULT))
        self.assertEqual(usable_limit("claude", 1_000_000, 400_000), (400_000, AUTOCOMPACT))
        self.assertEqual(usable_limit("claude", 200_000, 400_000), (167_000, DEFAULT))
        self.assertEqual(usable_limit("claude", 1_000_000, 967_000), (967_000, DEFAULT))

    def test_codex_compacts_at_ninety_percent_of_the_models_window(self) -> None:
        self.assertEqual(usable_limit("codex", 258_400, None), (244_800, DEFAULT))
        self.assertEqual(usable_limit("codex", 475_000, None), (450_000, DEFAULT))
        self.assertEqual(usable_limit("codex", 828_400, None), (784_800, DEFAULT))
        self.assertEqual(usable_limit("codex", 258_400, 200_000), (200_000, AUTOCOMPACT))
        self.assertEqual(usable_limit("codex", 258_400, 400_000), (244_800, DEFAULT))

    def test_antigravity_and_unknown_windows_have_no_line(self) -> None:
        self.assertEqual(usable_limit("antigravity", 1_048_576, None), (None, None))
        self.assertEqual(usable_limit("antigravity", 1_048_576, 200_000), (None, None))
        self.assertEqual(usable_limit("claude", None, 400_000), (None, None))
        self.assertEqual(usable_limit("codex", 0, None), (None, None))
        self.assertEqual(usable_limit("claude", 30_000, None), (None, None))

    def test_antigravity_takes_the_line_it_reported(self) -> None:
        self.assertEqual(usable_limit("antigravity", 1_048_576, None, 512_000), (512_000, DEFAULT))
        self.assertEqual(usable_limit("antigravity", None, None, 512_000), (512_000, DEFAULT))
        self.assertEqual(usable_limit("antigravity", 1_048_576, 200_000, 512_000), (512_000, DEFAULT))
        for bad in (None, 0, -1, True, "512000", 2_000_000):
            with self.subTest(reported=bad):
                self.assertEqual(usable_limit("antigravity", 1_048_576, None, bad), (None, None))
        self.assertEqual(usable_limit("claude", 1_000_000, None, 512_000), (967_000, DEFAULT))
        self.assertEqual(usable_limit("codex", 258_400, None, 100_000), (244_800, DEFAULT))
        view = session_view({"backend": "antigravity", "context_used": 362_000, "context_window": 1_048_576,
                             "context_limit": 512_000})
        self.assertEqual((view.limit, view.origin, view.left, round(view.percent, 1)), (512_000, DEFAULT, 150_000, 70.7))
        row = {"backend": "antigravity", "context_window": 1_048_576, "context_limit": 512_000}
        self.assertEqual(session_view(row, 100_000, 1_048_576, 256_000).limit, 256_000)
        self.assertIsNone(session_view(row, 100_000, 1_048_576, None).limit)
        self.assertEqual(session_view(row, 100_000, 1_048_576).limit, 512_000)
        claude = session_view({"backend": "claude", "context_used": 1, "context_window": 1_000_000, "context_limit": 5})
        self.assertEqual(claude.limit, 967_000)

    def test_the_view(self) -> None:
        view = context_view("codex", 208_275, 258_400)
        self.assertEqual((view.limit, view.origin, view.left, round(view.percent, 1), view.model_window),
                         (244_800, DEFAULT, 36_525, 85.1, 272_000))
        agy = context_view("antigravity", 513_257, 1_048_576)
        self.assertEqual((agy.limit, agy.origin, agy.denominator, agy.model_window), (None, WINDOW, 1_048_576, 1_048_576))
        bare = context_view("claude", 12_345, None)
        self.assertEqual((bare.denominator, bare.percent, bare.left), (None, None, None))
        self.assertIsNone(context_view("claude", None, 1_000_000))
        over = context_view("claude", 410_000, 1_000_000, 400_000)
        self.assertEqual((round(over.percent, 1), over.left), (102.5, 0))
        live = session_view({"backend": "claude", "context_window": 1_000_000, "autocompact": None}, 50_000)
        self.assertEqual(live.limit, 967_000)

    def test_card_text(self) -> None:
        self.assertEqual(card_text(context_view("claude", 208_275, 1_000_000)), "208k/967k（22%）")
        self.assertEqual(card_text(context_view("codex", 208_275, 258_400)), "208k/245k（85%）")
        self.assertEqual(card_text(context_view("antigravity", 513_257, 1_048_576)), "513k/1.0M 窗口（49%）")
        self.assertEqual(card_text(context_view("antigravity", 12_345, None)), "12k")
        self.assertEqual(card_text(context_view("antigravity", 362_000, 1_048_576, None, 512_000)), "362k/512k（71%）")


class CardLineTests(unittest.TestCase):

    def status(self, used, window):
        return TurnStatus_(requested_model=None, actual_model="m", context_used_tokens=used,
                           context_window_tokens=window)

    def test_progress_card(self) -> None:
        cases = (
            ({"backend": "claude", "context_window": 1_000_000, "autocompact": 400_000}, (208_275, None),
             "上下文 208k/400k（52%）"),
            ({"backend": "codex", "context_window": None}, (208_275, 258_400), "上下文 208k/245k（85%）"),
            ({"backend": "antigravity", "context_window": None}, (513_257, 1_048_576), "上下文 513k/1.0M 窗口（49%）"),
            ({"backend": "antigravity", "context_window": None}, (12_345, None), "上下文 12k"),
            ({"backend": "antigravity", "context_window": 1_048_576, "context_limit": 512_000}, (362_000, 1_048_576),
             "上下文 362k/512k（71%）"),
        )
        for session, (used, window), expected in cases:
            with self.subTest(backend=session["backend"]):
                line = TurnExecutor._meta_line(self.status(used, window), session=session)
                self.assertIn(expected, line)

    def test_progress_card_takes_the_turns_own_line(self) -> None:
        status = TurnStatus_(requested_model=None, actual_model="m", context_used_tokens=362_000,
                             context_window_tokens=1_048_576, context_limit_tokens=256_000)
        line = TurnExecutor._meta_line(status, session={"backend": "antigravity", "context_limit": 512_000})
        self.assertIn("上下文 362k/256k（141%）", line)

    def test_result_footer(self) -> None:
        cases = (
            ("claude", (40_000, 200_000), "上下文 40k/167k（24%）"),
            ("codex", (440_000, 475_000), "上下文 440k/450k（98%）"),
            ("antigravity", (34_056, 1_048_576), "上下文 34k/1.0M 窗口（3%）"),
            ("antigravity", (362_000, 1_048_576, 512_000), "上下文 362k/512k（71%）"),
        )
        for backend, (used, window, *limit), expected in cases:
            with self.subTest(backend=backend, limit=limit):
                content = TurnExecutor._final_content(
                    TurnResult(status="done", final_text="ok", error=None, cli_session_id=None, actual_model="m",
                               raw_log_path="", num_turns=1, context_used_tokens=used, context_window_tokens=window,
                               context_limit_tokens=limit[0] if limit else None),
                    elapsed=1.0, session={"backend": backend, "context_limit": None if limit else 512_000})
                self.assertIn(expected, content)
                self.assertTrue(content.startswith("ok\n\n---\n\n*模型 m · "), content)


if __name__ == "__main__":
    unittest.main()
