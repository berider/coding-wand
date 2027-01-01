
from __future__ import annotations

import unittest

from tests.helpers import BotQueue, Instance, LinkBot, run_admin

SESSION = "0a1b2c3d-1111-2222-3333-444455556666"


class RetryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.instance = Instance()
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.ada = self.instance.person("Ada", 1, role="owner")
        self.ben = self.instance.person("Ben", 2)
        self.bot = BotQueue(self.app)

    def bound(self, value) -> LinkBot:
        return LinkBot(self.app, lambda op, args: {"ok": True, "data": {"bound": value}})

    def test_the_creation_line_is_posted_again(self) -> None:
        his = self.ben.new("/srv/work/ben/我的 项目", title="成员的", model="opus-5.5")["id"]
        hers = self.ada.json("POST", "/c/attach", {"backend": "codex", "session_id": SESSION.upper()})[1]["conversation"]["id"]
        self.bot.messages()
        self.instance.auth.audits.clear()
        with self.bound(False) as link:
            status, again = self.ben.json("POST", "/c/retry", {"conversation": his})
            self.assertEqual((status, list(again)), (200, ["id"]))
            self.assertEqual(self.ada.json("POST", "/c/retry", {"conversation": hers})[0], 200)
            topic = self.instance.topic(his)
            self.assertEqual(link.asked, [("session.info", {"topic": topic}), ("session.info", {"topic": "codex 0a1b2c3d"})])
        self.assertEqual(self.bot.lines(), [(topic, "/bot new claude /srv/work/ben/我的 项目"),
                                            ("codex 0a1b2c3d", f"/bot attach codex {SESSION}")])
        last = self.ben.messages(his)[-1]
        self.assertEqual((last["id"], last["from"], last["kind"], last["action"]), (again["id"], "me", "action", "new"))
        self.assertEqual(self.ada.messages(hers)[-1]["action"], "attach")
        self.assertEqual([(who, what) for who, what, _, _ in self.instance.auth.audits], [(2, "retry"), (1, "retry")])
        self.assertEqual(self.instance.auth.audits[0][2], f"conversation={his} message={again['id']}")

    def test_not_when_the_bot_says_it_has_a_session_and_not_without_its_word(self) -> None:
        cid = self.ada.new("/srv/work/ada")["id"]
        self.bot.messages()
        status, data = self.ada.json("POST", "/c/retry", {"conversation": cid})
        self.assertEqual((status, data["code"]), (502, "BOT_AWAY"))
        with self.bound(True):
            status, data = self.ada.json("POST", "/c/retry", {"conversation": cid})
        self.assertEqual((status, data["code"]), (409, "BOUND"))
        with LinkBot(self.app, lambda op, args: {"ok": False, "code": "INTERNAL", "msg": "读不到"}):
            status, data = self.ada.json("POST", "/c/retry", {"conversation": cid})
        self.assertEqual((status, data["code"]), (502, "BOT_ERROR"))
        self.assertEqual(self.bot.lines(), [])
        self.assertEqual(self.instance.auth.audits[1:], [])

    def test_a_conversation_of_before_has_no_line(self) -> None:
        cid = self.ada.new("/srv/work/ada")["id"]
        with self.app.store.tx() as db:
            db.execute("UPDATE conversations SET line = NULL WHERE id = ?", (cid,))
        self.bot.messages()
        with self.bound(False) as link:
            status, data = self.ada.json("POST", "/c/retry", {"conversation": cid})
            self.assertEqual((status, data["code"]), (409, "NO_LINE"))
            self.assertIn("归档", data["error"])
            self.assertEqual(link.asked, [])
        self.assertEqual(self.bot.lines(), [])

    def test_only_ones_own_and_only_with_the_header(self) -> None:
        his = self.ben.new("/srv/work/ben")["id"]
        self.bot.messages()
        with self.bound(False) as link:
            missing = self.ada.json("POST", "/c/retry", {"conversation": 987654})
            self.assertEqual((missing[0], missing[1]["code"]), (404, "NOT_FOUND"))
            self.assertEqual(self.ada.json("POST", "/c/retry", {"conversation": his}), missing)
            self.assertEqual(self.ada.json("POST", "/c/retry", {})[1]["code"], "BAD_REQUEST")
            self.assertEqual(self.ben.json("POST", "/c/retry", {"conversation": his}, xzcb=False)[1]["code"], "BAD_ORIGIN")
            self.assertEqual(self.ben.json("GET", f"/c/retry?conversation={his}")[1]["code"], "METHOD_NOT_ALLOWED")
            self.assertEqual(link.asked, [])
        self.assertEqual(self.bot.lines(), [])

    def test_the_line_is_held_to_the_roots_as_they_are_now(self) -> None:
        his = self.ben.new("/srv/work/ben/我的 项目")["id"]
        self.bot.messages()
        run_admin("add-person", "--dir", str(self.instance.dir), "--auth-user", "2", "--name", "Ben", "--root", "/srv/work/elsewhere")
        refused = self.ben.json("POST", "/c/new", {"backend": "claude", "cwd": "/srv/work/ben/我的 项目"})
        self.assertEqual((refused[0], refused[1]["code"]), (403, "FORBIDDEN"))
        with self.bound(False) as link:
            self.assertEqual(self.ben.json("POST", "/c/retry", {"conversation": his}), refused)
            self.assertEqual(link.asked, [])
            self.assertEqual(self.bot.lines(), [])
            run_admin("add-person", "--dir", str(self.instance.dir), "--auth-user", "2", "--name", "Ben", "--root", "/srv/work")
            self.assertEqual(self.ben.json("POST", "/c/retry", {"conversation": his})[0], 200)
        self.assertEqual([content for _, content in self.bot.lines()], ["/bot new claude /srv/work/ben/我的 项目"])

    def test_a_line_kept_with_the_word_before_is_read_and_held_to_the_roots_all_the_same(self) -> None:
        made = self.ben.new("/srv/work/ben/x")["id"]
        attached = self.ada.json("POST", "/c/attach", {"backend": "codex", "session_id": SESSION})[1]["conversation"]["id"]
        with self.app.store.tx() as db:
            db.execute("UPDATE conversations SET line = '/zcb new claude /srv/work/ben/x' WHERE id = ?", (made,))
            db.execute("UPDATE conversations SET line = ? WHERE id = ?", (f"/zcb attach codex {SESSION}", attached))
        self.bot.messages()
        with self.bound(False):
            self.assertEqual(self.ben.json("POST", "/c/retry", {"conversation": made})[0], 200)
            self.assertEqual(self.ada.json("POST", "/c/retry", {"conversation": attached})[0], 200)
            self.assertEqual([content for _, content in self.bot.lines()],
                             ["/zcb new claude /srv/work/ben/x", f"/zcb attach codex {SESSION}"])
            self.assertEqual(self.ben.messages(made)[-1]["action"], "new")
            self.assertEqual(self.ada.messages(attached)[-1]["action"], "attach")
            run_admin("add-person", "--dir", str(self.instance.dir), "--auth-user", "2", "--name", "Ben", "--root", "/srv/work/elsewhere")
            refused = self.ben.json("POST", "/c/retry", {"conversation": made})
            self.assertEqual((refused[0], refused[1]["code"]), (403, "FORBIDDEN"))
            self.assertEqual(self.bot.lines(), [])

    def test_it_counts_against_the_persons_rate(self) -> None:
        self.app.config.messages_per_minute = 3
        cid = self.ada.new("/srv/work/ada")["id"]
        with self.bound(False):
            answers = [self.ada.json("POST", "/c/retry", {"conversation": cid})[0] for _ in range(3)]
        self.assertEqual(answers, [200, 200, 429])

    def test_sessions_says_which_a_conversation_has_already(self) -> None:
        mine = self.ada.new("/srv/work/ada", title="我的")["id"]
        self.ben.new("/srv/work/ben", title="成员的")
        listed = {"sessions": [{"session_id": "a", "topic": "我的"}, {"session_id": "b", "topic": "成员的"},
                               {"session_id": "c", "topic": None}, {"session_id": "d"}, {"session_id": "e", "topic": ""}],
                  "has_more": False}
        with LinkBot(self.app, lambda op, args: {"ok": True, "data": listed}):
            sessions = self.ada.json("GET", "/c/sessions")[1]["sessions"]
        self.assertEqual([(s["session_id"], s["bound"], s["conversation"]) for s in sessions],
                         [("a", True, mine), ("b", True, None), ("c", False, None), ("d", False, None), ("e", False, None)])


if __name__ == "__main__":
    unittest.main()
