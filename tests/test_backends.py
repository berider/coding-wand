
from __future__ import annotations

import unittest

from coding_wand import backends, keepalive
from coding_wand.backends import ALIASES, BACKENDS, DEFAULT_BACKEND, LABELS, label, normalize


class TableTests(unittest.TestCase):
    def test_every_backend_has_a_label_and_every_alias_a_backend(self) -> None:
        self.assertEqual(BACKENDS, ("claude", "codex", "antigravity"))
        self.assertIn(DEFAULT_BACKEND, BACKENDS)
        self.assertEqual(set(LABELS), set(BACKENDS))
        for alias, target in ALIASES.items():
            with self.subTest(alias=alias):
                self.assertIn(target, BACKENDS)
                self.assertNotIn(alias, BACKENDS)

    def test_every_backend_has_its_own_keepalive_window(self) -> None:
        self.assertEqual(set(keepalive.WINDOW), set(BACKENDS))


class NormalizeTests(unittest.TestCase):
    def test_aliases_case_and_spaces_are_forgiven(self) -> None:
        self.assertEqual(normalize("agy"), "antigravity")
        self.assertEqual(normalize(" AGY "), "antigravity")
        self.assertEqual(normalize("Codex"), "codex")
        self.assertEqual(normalize("claude"), "claude")
        self.assertEqual(normalize("antigravity"), "antigravity")

    def test_unknown_names_are_none_not_claude(self) -> None:
        for name in (None, "", "  ", "gemini", "claude-code"):
            with self.subTest(name=name):
                self.assertIsNone(normalize(name))


class LabelTests(unittest.TestCase):
    def test_product_names_are_not_translated(self) -> None:
        self.assertEqual(label("claude"), "Claude Code")
        self.assertEqual(label("codex"), "Codex")
        self.assertEqual(label("antigravity"), "Antigravity")
        self.assertEqual(label("agy"), "Antigravity")
        self.assertEqual(label(" CODEX "), "Codex")

    def test_nothing_at_hand_is_the_default_backend(self) -> None:
        self.assertEqual(label(None), "Claude Code")
        self.assertEqual(label(""), "Claude Code")

    def test_an_unknown_id_shows_itself_rather_than_another_product(self) -> None:
        self.assertEqual(label("gemini"), "Gemini")
        self.assertEqual(backends.label("x"), "X")


if __name__ == "__main__":
    unittest.main()
