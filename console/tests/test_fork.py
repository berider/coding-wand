
from __future__ import annotations

import sys
import unittest

from tests.helpers import SRC, BotQueue, EventStream, Instance, LinkBot
from zcb_console import actions, texts
from zcb_console.topics import PERSON_MARK

try:
    sys.path.insert(0, str(SRC))
    from coding_wand import ingress
    MISSING = ""
except ImportError as exc:
    MISSING = f"the Bot's code is not importable ({exc.name})"

SESSION = "0a1b2c3d-1111-2222-3333-444455556666"


class ForkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.instance = Instance()
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.auth = self.instance.auth
        self.ada = self.instance.person("Ada", 1, role="owner", roots=("/srv/work/ada",))
        self.ben = self.instance.person("Ben", 2)
        self.hers = self.ada.new("/srv/work/ada/proj", title="登录页")["id"]
        self.his = self.ben.new("/srv/work/ben", title="登录页", backend="codex")["id"]
        self.info = {"bound": True, "session_id": SESSION, "state": "idle"}
        self.link = LinkBot(self.app, lambda op, args: {"ok": True, "data": dict(self.info)})
        self.link.__enter__()
        self.addCleanup(self.link.__exit__)
        self.bot = BotQueue(self.app)
        self.bot.messages()

    def fork(self, phone, conversation, **more):
        return phone.json("POST", "/c/fork", {"conversation": conversation, **more})

    def code(self, answer):
        return answer[0], answer[1]["code"]

    def count(self) -> int:
        return self.app.store.one("SELECT COUNT(*) AS n FROM conversations")["n"]

    def test_the_branch_is_a_conversation_of_its_own(self) -> None:
        stream = EventStream(self.ada)
        self.addCleanup(stream.close)
        status, data = self.fork(self.ada, self.hers)
        self.assertEqual(status, 200, data)
        branch = data["conversation"]
        self.assertEqual((set(data), branch["title"], branch["backend"], branch["cwd"], branch["archived"]),
                         ({"conversation"}, "登录页 支线", "claude", "/srv/work/ada/proj", False))
        self.assertEqual(self.link.asked, [("session.info", {"topic": "登录页"})])
        self.assertEqual(self.bot.lines(), [("登录页", "/bot fork 登录页 支线")])
        line = self.ada.messages(self.hers)[-1]
        self.assertEqual((line["kind"], line["action"], line["from"]), ("action", "fork", "me"))
        self.assertEqual(self.ada.messages(branch["id"]), [])
        self.assertEqual(self.auth.audits[-1], (1, "fork", f"conversation={self.hers} branch={branch['id']}", "127.0.0.1"))
        self.assertEqual(stream.until("conversation"), branch)
        self.assertEqual(stream.until("message")["id"], line["id"])
        self.app.chat.bot_send("登录页 支线", "🍴 从话题「登录页」分叉而来。")
        self.assertEqual([m["content"] for m in self.ada.messages(branch["id"])], ["🍴 从话题「登录页」分叉而来。"])
        self.assertEqual(self.fork(self.ada, self.hers)[1]["conversation"]["title"], "登录页 支线 2")
        self.assertEqual(self.code(self.ada.json("POST", "/c/retry", {"conversation": branch["id"]})), (409, "NO_LINE"))

    def test_a_title_and_how_far_back(self) -> None:
        status, data = self.fork(self.ada, self.hers, title="  换个  做法 ", back=2)
        self.assertEqual((status, data["conversation"]["title"]), (200, "换个 做法"))
        self.assertEqual(self.bot.lines(), [("登录页", "/bot fork -2 换个 做法")])
        self.assertEqual(self.fork(self.ada, self.hers, title="从头", back=0)[0], 200)
        self.assertEqual(self.bot.lines(), [("登录页", "/bot fork 从头")])
        self.assertEqual(self.fork(self.ada, self.hers, title="最远", back=999)[0], 200)

    def test_a_members_branch_is_the_members(self) -> None:
        status, data = self.fork(self.ben, self.his, title="试试")
        self.assertEqual((status, data["conversation"]["backend"], data["conversation"]["cwd"]), (200, "codex", "/srv/work/ben"))
        topic = self.instance.topic(data["conversation"]["id"])
        self.assertEqual(topic, f"11{PERSON_MARK} 试试")
        self.assertEqual(self.bot.lines(), [(f"11{PERSON_MARK} 登录页", f"/bot fork {topic}")])
        self.app.chat.bot_send(topic, "🍴 分叉而来")
        self.assertEqual([m["content"] for m in self.ben.messages(data["conversation"]["id"])], ["🍴 分叉而来"])
        self.bot.lines()
        self.assertEqual(self.ada.json("GET", f"/c/messages?conversation={data['conversation']['id']}")[0], 404)
        before = self.count()
        self.assertEqual(self.code(self.fork(self.ben, self.hers)), (404, "NOT_FOUND"))
        self.assertEqual((self.count(), self.bot.lines()), (before, []))

    def refused(self, phone, conversation, expected, **more) -> None:
        before = self.count()
        self.assertEqual(self.code(self.fork(phone, conversation, **more)), expected, more)
        self.assertEqual((self.count(), self.bot.lines()), (before, []), more)

    def test_a_title_the_bot_would_read_as_a_flag(self) -> None:
        for title in ("预览", "看看 preview", "PREVIEW 一下", "-2 支线", "支线 -12", "x --dry-run", "dryrun", "试 -٣"):
            self.refused(self.ada, self.hers, (400, "BAD_REQUEST"), title=title)
        self.assertEqual(self.link.asked, [])
        for title in ("preview版", "previews", "-2a", "-1234", "a-2"):
            self.assertEqual(self.fork(self.ada, self.hers, title=title)[0], 200, title)
        self.bot.lines()
        flagged = self.ada.new("/srv/work/ada", title="接口 preview")["id"]
        self.bot.lines()
        self.refused(self.ada, flagged, (400, "BAD_REQUEST"))
        self.assertEqual(self.fork(self.ada, flagged, title="接口的支线")[0], 200)
        self.bot.lines()
        title = "a" * 48 + " previewing"
        self.assertEqual(f"11{PERSON_MARK} {title}"[:60].split()[-1], "preview")
        self.refused(self.ben, self.his, (400, "BAD_REQUEST"), title=title)

    def test_what_is_refused_before_the_bot_is_asked(self) -> None:
        for back in (-1, 1000, "2", True, 1.5, [2]):
            self.refused(self.ada, self.hers, (400, "BAD_REQUEST"), back=back)
        for title in ("", "x" * 61, "a\u2063b", 7):
            self.refused(self.ada, self.hers, (400, "BAD_REQUEST"), title=title)
        self.refused(self.ada, self.hers, (400, "BAD_REQUEST"), title="登录页")
        self.refused(self.ada, 999, (404, "NOT_FOUND"))
        self.refused(self.ada, "1", (400, "BAD_REQUEST"))
        agy = self.ada.new("/srv/work/ada", backend="antigravity", title="别的后端")["id"]
        self.bot.lines()
        self.refused(self.ada, agy, (409, "NO_FORK"))
        self.app.chat.bot_send("CLI 版本变化", "claude 9.9.9")
        self.bot.lines()
        notices = next(c["id"] for c in self.ada.json("GET", "/c/conversations")[1]["conversations"] if c["backend"] is None)
        self.refused(self.ada, notices, (409, "NOTICES"))
        self.assertEqual(self.link.asked, [])

    def test_a_topic_that_is_not_the_persons_and_roots_that_were_narrowed(self) -> None:
        from tests.helpers import run_admin
        run_admin("add-person", "--dir", str(self.instance.dir), "--auth-user", "1", "--name", "Ada", "--root", "/srv/elsewhere")
        self.refused(self.ada, self.hers, (403, "FORBIDDEN"))
        with self.app.store.tx() as db:
            db.execute("UPDATE conversations SET topic = '旧的', topic_key = '旧的' WHERE id = ?", (self.his,))
        self.refused(self.ben, self.his, (409, "OLD_TOPIC"))
        self.assertEqual(self.link.asked, [])

    def test_what_the_bot_says_of_the_session(self) -> None:
        for info, expected in (({"bound": False, "session_id": None, "state": None}, (409, "UNBOUND")),
                               ({"bound": True, "session_id": None, "state": "idle"}, (409, "UNBOUND")),
                               ({"bound": True, "session_id": SESSION, "state": "running"}, (409, "RUNNING")),
                               ({}, (409, "UNBOUND"))):
            self.info = info
            self.refused(self.ada, self.hers, expected)
        self.info = {"bound": True, "session_id": SESSION, "state": "queued"}
        self.assertEqual(self.fork(self.ada, self.hers)[0], 200)

    def test_without_the_bot_nothing_is_made(self) -> None:
        self.link.__exit__()
        self.app.link.clock = self.app.hub.clock = lambda: 10.0 ** 9
        self.refused(self.ada, self.hers, (502, "BOT_AWAY"))

    def test_it_counts_as_one_of_the_persons_posts(self) -> None:
        self.app.config.messages_per_minute = 1
        self.app.chat._sent.clear()
        self.assertEqual(self.fork(self.ada, self.hers)[0], 200)
        self.bot.lines()
        self.refused(self.ada, self.hers, (429, "TOO_MANY"))


class WordsTests(unittest.TestCase):
    def test_the_table_names_the_route(self) -> None:
        self.assertIn("POST /c/fork", actions.NO_ROW["fork"])
        self.assertEqual(actions.fork_line("支线", 0), "/bot fork 支线")
        self.assertEqual(actions.fork_line("支线", 3), "/bot fork -3 支线")
        self.assertIn("{title}", texts.FORK_TITLE)

    @unittest.skipIf(MISSING, MISSING)
    def test_the_bot_reads_the_line_back_whole(self) -> None:
        self.assertEqual(actions._FORK_FLAGS, ingress.DRY_RUN_WORDS)
        for topic in ("登录页 支线", "preview版", "a-2", "-1234", f"11{PERSON_MARK} 试试", f"11{PERSON_MARK} x (2)",
                      "one two three", "--", "-x"):
            actions.fork_topic(topic)
            for back in (0, 1, 999):
                line = actions.fork_line(topic, back)
                self.assertEqual(ingress.branch_args(line[len("/bot fork"):]), (back, False, topic), line)
        for topic in ("预览 支线", "支线 PREVIEW", "-2 支线", "支线 -12", "x --dry-run", "试 -٣"):
            self.assertNotEqual(ingress.branch_args(f" {topic}"), (0, False, topic), topic)
            with self.assertRaises(Exception, msg=topic):
                actions.fork_topic(topic)


if __name__ == "__main__":
    unittest.main()
