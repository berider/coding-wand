
from __future__ import annotations

import os

from together.harness import PairCase


class FirstStart(PairCase):
    PEOPLE = (("ada", "owner"), ("ben", "member"))
    START_BOT = False

    def test_what_was_posted_before_the_bots_first_start_gets_its_session_and_its_answer(self) -> None:
        ben = self.browser("ben")
        self.assertEqual(ben.get("/c/me")["bot"], {"connected": False})
        made = ben.new(self.project("ben"), "claude", title="Bot 起来之前建的")
        cid = made["id"]
        sent = ben.post("/c/send", {"conversation": cid, "content": "Bot 还没起来时发的"})
        self.assertIs(sent.get("bot_away"), True)
        self.pair.start_bot()
        self.bot_message(ben, cid, "已新建")
        self.assertIn("check", self.settled(ben, cid, sent["id"])["reactions"])
        self.bot_message(ben, cid, "完成：Bot 还没起来时发的", after=sent["id"])
        self.assertTrue(ben.get(f"/c/info?conversation={cid}")["bound"])
        self.assertEqual(ben.get("/c/me")["bot"], {"connected": True})
