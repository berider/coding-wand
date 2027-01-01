
from __future__ import annotations

import ast
import json
import sys
import time
import unittest

from tests.helpers import REPO, SRC, BotQueue, Instance, LinkBot, run_admin
from zcb_console import topics
from zcb_console.chat import clean_title
from zcb_console.config import MAX_TOPIC_LENGTH, Config, ConfigError
from zcb_console.errors import Refused

try:
    sys.path.insert(0, str(SRC))
    from coding_wand.state import StateStore
    MISSING = ""
except ImportError as exc:
    MISSING = f"the Bot's code is not importable ({exc.name})"

MARK = topics.PERSON_MARK


class FormTests(unittest.TestCase):
    def test_the_one_cut(self) -> None:
        self.assertEqual(topics.cut("  甲 \t 乙\n丙  "), "甲 乙 丙")
        self.assertEqual(topics.cut("x" * 70), "x" * 60)
        self.assertEqual(topics.cut("y" * 59 + " z"), "y" * 59)
        for topic in ("甲 乙", "y" * 59, f"11{MARK} 项目", "x" * 60):
            self.assertEqual(topics.cut(topic), topic)
            self.assertEqual(topics.cut(topics.cut(topic + "  more and more " * 5)), topics.cut(topic + "  more and more " * 5))

    def test_a_members_topic_carries_the_person_and_an_owners_is_the_title(self) -> None:
        member, owner = {"id": 11, "owner": 0}, {"id": 10, "owner": 1}
        self.assertEqual(topics.for_person(owner, "项目"), "项目")
        self.assertEqual(topics.for_person(member, "项目"), f"11{MARK} 项目")
        self.assertEqual(topics.person_of(f"11{MARK} 项目"), 11)
        for bare in ("项目", "11 项目", "11", f"x11{MARK} 项目", f"{MARK}11 项目", f"011{MARK} 项目", f"１１{MARK} 项目", ""):
            self.assertIsNone(topics.person_of(bare), repr(bare))

    def test_no_title_makes_a_members_topic(self) -> None:
        with self.assertRaises(Refused):
            clean_title(f"11{MARK} 项目")
        with self.assertRaises(Refused):
            clean_title(f"项目{MARK}")

    def test_whose_a_topic_is(self) -> None:
        owner, member, other = {"id": 10, "owner": 1}, {"id": 11, "owner": 0}, {"id": 12, "owner": 0}
        mine = f"11{MARK} 项目"
        self.assertTrue(topics.belongs(mine, member))
        self.assertFalse(topics.belongs(mine, other))
        self.assertFalse(topics.belongs(mine, owner))
        self.assertTrue(topics.belongs("项目", owner))
        self.assertFalse(topics.belongs("项目", member))
        self.assertTrue(topics.belongs(mine, {"id": 11, "owner": 1}))

    @unittest.skipIf(MISSING, MISSING)
    def test_the_bot_keeps_a_members_topic_as_it_got_it(self) -> None:
        for title in ("项目", "A Title With Capitals", "长" * 60, "ends in a space at sixty " + "x" * 34 + " y"):
            topic = (topics.for_person({"id": 11, "owner": 0}, title))[:MAX_TOPIC_LENGTH].rstrip()
            display, key = StateStore._topic(topic)
            self.assertEqual((display, key), (topic, topic.casefold()))
            self.assertEqual(topics.cut(display), topic)
            self.assertEqual(topics.person_of(display), 11)


class NoticeListTests(unittest.TestCase):
    def test_the_list_is_the_bots_own(self) -> None:
        found: dict[str, list[str]] = {}
        for path in sorted((SRC / "coding_wand").glob("*.py")):
            for node in ast.parse(path.read_text(encoding="utf-8")).body:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
                for target in targets:
                    if isinstance(target, ast.Name) and target.id.endswith("_TOPICS") and isinstance(node.value, ast.Dict):
                        found[target.id] = [value.value for value in node.value.values if isinstance(value, ast.Constant)]
        self.assertEqual(sorted(found), ["LOGIN_TOPICS", "MEMORY_TOPICS", "UNIT_TOPICS", "VERSION_TOPICS"])
        self.assertEqual(sorted(topic for names in found.values() for topic in names), sorted(topics.NOTICE_TOPICS))
        self.assertEqual(len(topics.reserved()), 8)
        self.assertIn("cli 版本变化", topics.reserved())

    def test_reserved_topics_of_the_settings(self) -> None:
        instance = Instance(reserved_topics=["每晚 备份", "  Disk  alerts "])
        self.addCleanup(instance.close)
        self.assertEqual(instance.app.chat.reserved - topics.reserved(), {"每晚 备份", "disk alerts"})
        config = Config(public_origin="https://console.example.test")
        for bad in ("每晚备份", [1], ["  "], [None]):
            config.reserved_topics = bad
            with self.assertRaises(ConfigError):
                config.validate()


class Base(unittest.TestCase):
    overrides: dict = {}

    def setUp(self) -> None:
        self.instance = Instance(**self.overrides)
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.chat = self.app.chat
        self.ada = self.instance.person("Ada", 1, role="owner", roots=("/srv/work/ada",))
        self.ben = self.instance.person("Ben", 2, roots=("/srv/work/ben",))
        self.cy = self.instance.person("Cy", 3, role="owner", roots=("/srv/work/cy",))
        for phone in (self.ada, self.ben, self.cy):
            self.assertEqual(phone.json("GET", "/c/me")[0], 200)
        self.bot = BotQueue(self.app)

    def listed(self, phone) -> list[dict]:
        return phone.json("GET", "/c/conversations")[1]["conversations"]

    def notices(self) -> list[str]:
        found = [view for view in self.listed(self.ada) if view["backend"] is None]
        return [message["content"] for message in self.ada.messages(found[0]["id"])] if found else []

    def said(self, phone, conversation: int) -> list[str]:
        return [message["content"] for message in phone.messages(conversation) if message["from"] == "bot"]

    def old_conversation(self, person: int, topic: str, *, line: str | None = None) -> int:
        now = time.time()
        with self.app.store.tx() as db:
            return int(db.execute(
                "INSERT INTO conversations(user_id, title, title_key, topic, topic_key, backend, cwd, created, last_ts, line) "
                "VALUES (?, ?, ?, ?, ?, 'claude', NULL, ?, ?, ?)",
                (person, topic, topic.casefold(), topic, topic.casefold(), now, now, line)).lastrowid)


class TopicTests(Base):
    def test_a_member_sees_the_title_and_the_bot_the_person(self) -> None:
        mine = self.ben.new("/srv/work/ben", title="项目")
        hers = self.ada.new("/srv/work/ada", title="项目")
        self.assertEqual((mine["title"], hers["title"]), ("项目", "项目"))
        self.assertEqual(self.bot.lines(), [(f"11{MARK} 项目", "/bot new claude /srv/work/ben"),
                                            ("项目", "/bot new claude /srv/work/ada")])
        self.chat.bot_send(f"11{MARK} 项目", "给成员的")
        self.chat.bot_send("项目", "给机主的")
        self.assertEqual((self.said(self.ben, mine["id"]), self.said(self.ada, hers["id"])), (["给成员的"], ["给机主的"]))
        self.assertNotIn(MARK, json.dumps(self.listed(self.ben) + self.ben.messages(mine["id"]), ensure_ascii=False))
        self.assertEqual(self.ben.json("POST", "/c/rename", {"conversation": mine["id"], "title": "新名字"})[0], 200)
        self.assertEqual(self.bot.lines()[-1], (f"11{MARK} 项目", "/bot rename 新名字"))

    def test_a_long_title_keeps_its_person_and_a_taken_topic_is_numbered(self) -> None:
        first = self.ben.new("/srv/work/ben", title="长" * 59 + "甲")
        second = self.ben.new("/srv/work/ben", title="长" * 59 + "乙")
        got = [self.instance.topic(view["id"]) for view in (first, second)]
        self.assertEqual(got, [f"11{MARK} " + "长" * 56, f"11{MARK} " + "长" * 52 + " (2)"])
        self.assertEqual([view["title"] for view in (first, second)], ["长" * 59 + "甲", "长" * 59 + "乙"])
        for topic in got:
            self.assertLessEqual(len(topic), MAX_TOPIC_LENGTH)
            self.assertEqual(topics.person_of(topic), 11)

    def test_a_member_who_becomes_an_owner_keeps_what_carries_them(self) -> None:
        mine = self.ben.new("/srv/work/ben", title="项目")
        self.instance.auth.sessions[self.ben.cookie].role = "owner"
        later = self.ben.new("/srv/work/ben", title="后来的")
        self.assertEqual([self.instance.topic(view["id"]) for view in (mine, later)], [f"11{MARK} 项目", "后来的"])
        self.chat.bot_send(f"11{MARK} 项目", "一")
        self.chat.bot_send("后来的", "二")
        self.assertEqual((self.said(self.ben, mine["id"]), self.said(self.ben, later["id"])), (["一"], ["二"]))


class SquatTests(Base):
    overrides = {"reserved_topics": ["每晚备份"]}

    def test_nobody_takes_a_notices_topic_by_a_title(self) -> None:
        squats = {}
        for name in (*topics.NOTICE_TOPICS, "每晚备份"):
            for phone, cwd in ((self.ben, "/srv/work/ben"), (self.cy, "/srv/work/cy")):
                view = phone.new(cwd, title=name)
                self.assertEqual(view["title"], name)
                squats[view["id"]] = phone
        for conversation in squats:
            self.assertNotIn(self.instance.topic(conversation).casefold(), self.chat.reserved)
        self.assertIn(("备份提醒 (2)", "/bot new claude /srv/work/cy"), self.bot.lines())
        for name in (*topics.NOTICE_TOPICS, "每晚备份", "每晚备份".upper(), "cli 版本变化"):
            self.chat.bot_send(name, f"{name} 的通知")
        self.assertEqual(len(self.notices()), len(topics.NOTICE_TOPICS) + 3)
        self.assertEqual(self.notices()[0], "**CLI 版本变化**\n\nCLI 版本变化 的通知")
        for conversation, phone in squats.items():
            self.assertEqual(self.said(phone, conversation), [])

    def test_the_owners_own_title_of_that_name_is_numbered_too(self) -> None:
        mine = self.ada.new("/srv/work/ada", title="内存提醒")
        self.assertEqual(self.instance.topic(mine["id"]), "内存提醒 (2)")
        self.chat.bot_send("内存提醒", "内核杀了一个进程")
        self.assertEqual(self.said(self.ada, mine["id"]), [])
        self.assertEqual(self.notices(), ["**内存提醒**\n\n内核杀了一个进程"])


class MoveTests(Base):

    def test_the_owners_moved_session_is_the_owners(self) -> None:
        his = self.ben.new("/srv/work/ben", title="ada 的旧项目")
        plan = {"format": 1, "sessions": [{"id": "a" * 32, "backend": "claude", "topic": "ada 的旧项目", "person": 10,
                                           "cwd": "/srv/work/ada/proj", "last_active": time.time() - 3600}]}
        path = self.instance.root / "plan.json"
        path.write_text(json.dumps(plan), encoding="utf-8")
        out = run_admin("adopt", "--dir", str(self.instance.dir), "--plan", str(path), "--person", "10")
        self.assertIn("1 conversations made", out)
        self.assertNotIn("NOT ADOPTED", out)
        (hers,) = [view for view in self.listed(self.ada) if view["title"] == "ada 的旧项目"]
        self.chat.bot_send("ada 的旧项目", "记住口令 made-up-9917")
        self.assertEqual(self.said(self.ada, hers["id"]), ["记住口令 made-up-9917"])
        self.assertEqual(self.said(self.ben, his["id"]), [])
        with LinkBot(self.app, lambda op, args: {"ok": True, "data": {"bound": False}}) as link:
            self.assertEqual(self.ben.json("GET", f"/c/info?conversation={his['id']}")[0], 200)
            self.assertEqual(self.ben.json("GET", f"/c/history?conversation={his['id']}")[0], 200)
            self.assertEqual(self.ada.json("GET", f"/c/info?conversation={hers['id']}")[0], 200)
        self.assertEqual([args["topic"] for _, args in link.asked],
                         [f"11{MARK} ada 的旧项目", f"11{MARK} ada 的旧项目", "ada 的旧项目"])
        self.bot.messages()
        self.assertEqual(self.ben.send(his["id"], "口令是什么")[0], 200)
        self.assertEqual(self.bot.lines(), [(f"11{MARK} ada 的旧项目", "口令是什么")])


class ForkTests(Base):

    def test_the_branch_is_not_the_members(self) -> None:
        his = self.ben.new("/srv/work/ben", title="分支")
        hers = self.ada.new("/srv/work/ada", title="主线")
        self.assertEqual(self.ada.send(hers["id"], "/bot fork 分支")[0], 400)
        intro = "🍴 从话题「主线」（会话「主线」）分叉而来。"
        self.chat.bot_send("分支", intro)
        self.chat.bot_send("分支", "分支里的第一个回答")
        self.assertEqual(self.said(self.ben, his["id"]), [])
        self.assertEqual(self.notices(), [f"**分支**\n\n{intro}", "**分支**\n\n分支里的第一个回答"])


class OldFileTests(Base):

    def refused_everywhere(self, phone, conversation: int) -> None:
        self.bot.messages()
        self.instance.auth.sessions[phone.cookie].fresh = True
        for path, body in (("/c/send", {"conversation": conversation, "content": "口令是什么"}),
                           ("/c/action", {"conversation": conversation, "action": "recap"}),
                           ("/c/stop", {"conversation": conversation}), ("/c/retry", {"conversation": conversation}),
                           ("/c/rename", {"conversation": conversation, "title": "别的名字"})):
            status, data = phone.json("POST", path, body)
            self.assertEqual((status, data["code"]), (409, "OLD_TOPIC"), path)
        self.assertEqual(self.bot.lines(), [])
        with LinkBot(self.app, lambda op, args: {"ok": True, "data": {"bound": True, "session_id": "theirs"}}) as link:
            for route in ("info", "history", "commands"):
                status, data = phone.json("GET", f"/c/{route}?conversation={conversation}")
                self.assertEqual((status, data["code"]), (409, "OLD_TOPIC"), route)
        self.assertEqual(link.asked, [])

    def test_a_bare_topic_in_a_members_hands(self) -> None:
        old = self.old_conversation(11, "ada 的旧项目", line="/bot new claude /srv/work/ben")
        self.chat.bot_send("ada 的旧项目", "记住口令 made-up-9917")
        self.assertEqual(self.said(self.ben, old), [])
        self.assertEqual(self.notices(), ["**ada 的旧项目**\n\n记住口令 made-up-9917"])
        self.refused_everywhere(self.ben, old)
        self.assertEqual(self.ben.json("GET", f"/c/messages?conversation={old}")[0], 200)
        self.assertEqual(self.ben.json("POST", "/c/archive", {"conversation": old, "archived": True})[0], 200)

    def test_a_topic_that_carries_somebody_else(self) -> None:
        old = self.old_conversation(11, f"13{MARK} 项目")
        self.chat.bot_send(f"13{MARK} 项目", "给十三号的")
        self.assertEqual(self.said(self.ben, old), [])
        self.refused_everywhere(self.ben, old)
        hers = self.old_conversation(10, f"11{MARK} 别的")
        self.chat.bot_send(f"11{MARK} 别的", "给十一号的")
        self.assertEqual(self.said(self.ada, hers), [])

    def test_somebody_who_is_no_owner_any_more(self) -> None:
        was = self.cy.new("/srv/work/cy", title="她当机主时建的")
        self.chat.bot_send("她当机主时建的", "一")
        self.assertEqual(self.said(self.cy, was["id"]), ["一"])
        self.instance.auth.sessions[self.cy.cookie].role = "member"
        self.assertEqual(self.cy.json("GET", "/c/me")[0], 200)
        self.chat.bot_send("她当机主时建的", "二")
        self.assertEqual(self.said(self.cy, was["id"]), ["一"])
        self.assertEqual(self.notices(), ["**她当机主时建的**\n\n二"])
        self.refused_everywhere(self.cy, was["id"])


if __name__ == "__main__":
    unittest.main()
