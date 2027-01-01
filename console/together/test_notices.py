
from __future__ import annotations

from together.harness import PairCase


class Notices(PairCase):
    PEOPLE = (("ada", "owner"), ("ben", "member"))

    def test_a_typed_fork_with_a_name_is_refused_and_never_reaches_the_bot(self) -> None:
        ada, ben = self.browser("ada"), self.browser("ben")
        mine = self.conversation(ben, "ben", "claude", "成员的会话")
        cid = self.conversation(ada, "ada", "claude", "要分叉的")
        self.ask(ada, cid, "先说一句话")
        before = {c["id"] for c in ada.get("/c/conversations")["conversations"]}
        for browser, conversation in ((ada, cid), (ben, mine)):
            status, answer = browser.json("POST", "/c/send", {"conversation": conversation, "content": "/bot fork 分出去的话题"})
            self.assertEqual((status, answer["code"]), (400, "BAD_REQUEST"))
            self.assertIn("「分叉」", answer["error"])
        self.ask(ada, cid, "再说一句话")
        self.assertEqual({c["id"] for c in ada.get("/c/conversations")["conversations"]}, before)
        self.assertFalse(any("分出去的话题" in (m.get("content") or "") for m in ada.messages(cid)))
        self.assertEqual([c["id"] for c in ben.get("/c/conversations")["conversations"]], [mine])
