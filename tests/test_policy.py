from __future__ import annotations

import unittest

from coding_wand.policy import AccessPolicy, IncomingScope


class AccessPolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = AccessPolicy(
            allowed_user_ids=frozenset({101}),
            allowed_stream_ids=frozenset({202}),
        )

    def test_allows_owner_in_allowed_private_channel(self) -> None:
        decision = self.policy.evaluate(IncomingScope(101, 202, True))
        self.assertTrue(decision.allowed)

    def test_denies_other_user(self) -> None:
        decision = self.policy.evaluate(IncomingScope(999, 202, True))
        self.assertFalse(decision.allowed)
        self.assertIn("sender", decision.reason)

    def test_denies_public_channel(self) -> None:
        decision = self.policy.evaluate(IncomingScope(101, 202, False))
        self.assertFalse(decision.allowed)
        self.assertIn("not private", decision.reason)

    def test_denies_other_private_channel(self) -> None:
        decision = self.policy.evaluate(IncomingScope(101, 303, True))
        self.assertFalse(decision.allowed)
        self.assertIn("not allowlisted", decision.reason)

    def test_denies_direct_message(self) -> None:
        decision = self.policy.evaluate(IncomingScope(101, None, False))
        self.assertFalse(decision.allowed)
        self.assertIn("direct messages", decision.reason)

    def test_denies_bot_messages(self) -> None:
        decision = self.policy.evaluate(IncomingScope(101, 202, True, sender_is_bot=True))
        self.assertFalse(decision.allowed)
        self.assertIn("bot sender", decision.reason)


if __name__ == "__main__":
    unittest.main()
