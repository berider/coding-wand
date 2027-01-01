
from __future__ import annotations

from pathlib import Path

from together.harness import PairCase


class Retry(PairCase):
    PEOPLE = (("ada", "owner"), ("ben", "member"))

    def test_a_member_tries_again_once_the_directory_is_there(self) -> None:
        ben = self.browser("ben")
        missing = Path(self.project("ben")).parent / "还没建的目录"
        made = ben.new(str(missing), "claude", title="没建成的")
        cid = made["id"]
        refusal = self.bot_message(ben, cid, "无法新建会话")
        self.assertFalse(ben.get(f"/c/info?conversation={cid}")["bound"])
        missing.mkdir()
        again = ben.post("/c/retry", {"conversation": cid})["id"]
        line = self.message(ben, cid, again)
        self.assertEqual((line["kind"], line["action"], line["content"]), ("action", "new", f"/bot new claude {missing}"))
        self.bot_message(ben, cid, "已新建", after=refusal["id"])
        info = ben.get(f"/c/info?conversation={cid}")
        self.assertEqual((info["bound"], info["cwd"]), (True, str(missing)))
        before = len(ben.messages(cid))
        status, answer = ben.json("POST", "/c/retry", {"conversation": cid})
        self.assertEqual((status, answer["code"]), (409, "BOUND"))
        self.assertEqual(len(ben.messages(cid)), before)
        _, answer = self.ask(ben, cid, "现在能用了吗")
        self.assertIn("完成：现在能用了吗", answer["content"])

    def test_sessions_marks_what_a_conversation_has(self) -> None:
        ada = self.browser("ada")
        kept = self.conversation(ada, "ada", "claude", "留着的")
        freed = self.conversation(ada, "ada", "claude", "放开的")
        for cid, text in ((kept, "留着的会话说一句"), (freed, "放开的会话说一句")):
            self.ask(ada, cid, text)
        ada.post("/c/action", {"conversation": freed, "action": "close"})
        self.wait_for("the session to be let go", lambda: not ada.get(f"/c/info?conversation={freed}")["bound"])
        sessions = self.wait_for("both sessions in the list", lambda: (
            lambda found: found if len(found) >= 2 else None)(ada.get("/c/sessions?backend=claude")["sessions"]))
        marks = {session["title"]: (session["bound"], session["conversation"]) for session in sessions}
        self.assertEqual((marks["留着的"], marks["放开的"]), ((True, kept), (False, None)), sessions)
        for session in sessions:
            if session["title"] not in ("留着的", "放开的"):
                self.assertEqual((session["bound"], session["conversation"]), (True, None), session)
