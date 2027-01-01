
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from tests.helpers import BotQueue, EventStream, Instance, LinkBot
from zcb_console.store import Store

CARD = "**Claude Code · 本轮进度**\n\n**1. 状态**\n开始了\n\n*已记录 1 条事件。任务仍在运行。 · 回合 1a2b3c4d*"


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.instance = Instance()
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.ben = self.instance.person("Ben", 2)
        self.ada = self.instance.person("Ada", 1, role="owner")
        self.cy = self.instance.person("Cy", 3, role="owner")
        for phone in (self.ben, self.ada, self.cy):
            self.assertEqual(phone.json("GET", "/c/me")[0], 200)
        self.bot = BotQueue(self.app)

    def listed(self, phone, archived: bool = False) -> list[dict]:
        return phone.json("GET", "/c/conversations" + ("?archived=1" if archived else ""))[1]["conversations"]


class NoticesTests(Base):
    def test_the_first_notice_makes_the_owners_conversation(self) -> None:
        self.assertEqual(self.listed(self.ada), [])
        stream = EventStream(self.ada)
        self.addCleanup(stream.close)
        first = self.app.chat.bot_send("CLI 版本变化", "Claude Code 2.1.353 → 2.1.354")
        (view,) = self.listed(self.ada)
        self.assertEqual((view["title"], view["backend"], view["cwd"], view["unread"], view["archived"]),
                         ("通知", None, None, True, False))
        self.assertEqual(stream.until("conversation")["id"], view["id"])
        self.assertEqual(stream.until("message")["content"], "**CLI 版本变化**\n\nClaude Code 2.1.353 → 2.1.354")
        second = self.app.chat.bot_send("登录到期提醒", "账号 b 的登录 3 天后到期")
        self.assertEqual([(m["id"], m["from"], m["kind"], m["content"]) for m in self.ada.messages(view["id"])], [
            (first, "bot", "", "**CLI 版本变化**\n\nClaude Code 2.1.353 → 2.1.354"),
            (second, "bot", "", "**登录到期提醒**\n\n账号 b 的登录 3 天后到期")])
        self.assertEqual(len(self.listed(self.ada)), 1)
        for other in (self.ben, self.cy):
            self.assertEqual(self.listed(other), [])
            self.assertEqual(other.json("GET", f"/c/messages?conversation={view['id']}")[0], 404)
        self.assertEqual(self.ada.json("POST", "/c/read", {"conversation": view["id"]}), (200, {}))
        self.assertFalse(self.listed(self.ada)[0]["unread"])

    def test_the_bot_reads_back_what_it_sent_under_its_own_topic(self) -> None:
        notice = self.app.chat.bot_send("CLI 版本变化", "旧的")
        row = self.app.store.message(notice)
        self.assertEqual((row["topic"], row["content"]), ("CLI 版本变化", "旧的"))
        self.assertEqual(self.bot.lines(), [("CLI 版本变化", "旧的")])
        self.assertEqual(self.app.chat.server_message(row)["subject"], "CLI 版本变化")
        cid = self.listed(self.ada)[0]["id"]
        stream = EventStream(self.ada)
        self.addCleanup(stream.close)
        self.app.chat.bot_edit(notice, "新的")
        self.assertEqual(stream.until("update")["content"], "**CLI 版本变化**\n\n新的")
        self.assertEqual(self.app.store.message(notice)["content"], "新的")
        card = self.app.chat.bot_send("没有会话的话题", CARD)
        shown = self.ada.messages(cid)[-1]
        self.assertEqual((shown["id"], shown["kind"], shown["content"]), (card, "progress", "**没有会话的话题**\n\n" + CARD))

    def test_nothing_is_written_into_it(self) -> None:
        self.app.chat.bot_send("CLI 版本变化", "升级了")
        cid = self.listed(self.ada)[0]["id"]
        self.bot.messages()
        audits = len(self.instance.auth.audits)
        self.instance.auth.sessions[self.ada.cookie].fresh = True
        for path, body in (("/c/send", {"conversation": cid, "content": "收到"}),
                           ("/c/send", {"conversation": cid, "content": "/bot status"}),
                           ("/c/action", {"conversation": cid, "action": "status"}),
                           ("/c/action", {"conversation": cid, "action": "restart"}),
                           ("/c/stop", {"conversation": cid}), ("/c/retry", {"conversation": cid}),
                           ("/c/rename", {"conversation": cid, "title": "别的名字"})):
            status, data = self.ada.json("POST", path, body)
            self.assertEqual((status, data["code"]), (409, "NOTICES"), path)
            self.assertIn("通知", data["error"])
        self.assertEqual(self.bot.lines(), [])
        self.assertEqual(len(self.instance.auth.audits), audits)
        self.assertEqual(len(self.ada.messages(cid)), 1)
        self.assertEqual(self.ada.json("GET", f"/c/buttons?conversation={cid}"), (200, {"builtin": [], "custom": []}))
        with LinkBot(self.app, lambda op, args: {"ok": True, "data": {"bound": False}}):
            self.assertEqual(self.ada.json("GET", f"/c/info?conversation={cid}"), (200, {"bound": False}))

    def test_archived_it_comes_back_with_the_next_notice(self) -> None:
        self.app.chat.bot_send("CLI 版本变化", "一")
        cid = self.listed(self.ada)[0]["id"]
        self.assertEqual(self.ada.json("POST", "/c/archive", {"conversation": cid, "archived": True})[0], 200)
        self.assertEqual((self.listed(self.ada), [c["id"] for c in self.listed(self.ada, archived=True)]), ([], [cid]))
        self.app.chat.bot_send("备份", "二")
        (view,) = self.listed(self.ada)
        self.assertEqual((view["id"], view["title"], view["unread"]), (cid, "通知", True))
        self.assertEqual(len(self.ada.messages(cid)), 2)
        self.ada.json("POST", "/c/archive", {"conversation": cid, "archived": True})
        other = self.ada.new("/srv/work/ada", title="通知")
        self.app.chat.bot_send("备份", "三")
        titles = {c["id"]: c["title"] for c in self.listed(self.ada)}
        self.assertEqual(titles, {cid: "通知 2", other["id"]: "通知"})
        self.assertEqual(len(self.ada.messages(other["id"])), 1)

    def test_a_notices_topic_cannot_be_taken_by_naming_a_conversation_after_it(self) -> None:
        self.app.chat.bot_send("脚本的通知", "一")
        for phone, cwd in ((self.ben, "/srv/work/ben"), (self.cy, "/srv/work/cy")):
            taken = phone.new(cwd, title="脚本的通知")
            self.assertEqual(self.bot.lines()[-1][0], self.instance.topic(taken["id"]))
            self.assertNotEqual(self.instance.topic(taken["id"]), "脚本的通知")
            self.app.chat.bot_send("脚本的通知", "又来了")
            self.assertEqual(len(phone.messages(taken["id"])), 1)
        self.assertEqual(self.instance.topic(taken["id"]), "脚本的通知 (2)")
        self.assertEqual(len(self.ada.messages(self.listed(self.ada)[0]["id"])), 3)
        mine = self.ben.new("/srv/work/ben", title="通知")
        self.app.chat.bot_send("备份", "备份好了")
        self.assertEqual(len(self.ben.messages(mine["id"])), 1)

    def test_a_topic_that_is_a_conversation_is_not_a_notice(self) -> None:
        his = self.ben.new("/srv/work/ben", title="成员的")
        self.app.chat.bot_send(self.instance.topic(his["id"]), "回答")
        self.assertEqual(self.ben.messages(his["id"])[-1]["content"], "回答")
        self.assertEqual(self.listed(self.ada), [])


class WhoseTests(unittest.TestCase):
    def test_while_no_owner_is_known_a_notice_is_nobodys(self) -> None:
        instance = Instance()
        self.addCleanup(instance.close)
        ada = instance.person("Ada", 1, role="owner")
        ben = instance.person("Ben", 2)
        self.assertEqual(ben.json("GET", "/c/me")[0], 200)
        early = instance.app.chat.bot_send("CLI 版本变化", "在机主登录之前")
        self.assertIsNone(instance.app.store.message(early)["conversation_id"])
        self.assertEqual(ben.json("GET", "/c/conversations")[1], {"conversations": []})
        self.assertEqual(ada.json("GET", "/c/conversations")[1], {"conversations": []})
        instance.app.chat.bot_send("CLI 版本变化", "在机主登录之后")
        (view,) = ada.json("GET", "/c/conversations")[1]["conversations"]
        self.assertEqual([m["content"] for m in ada.messages(view["id"])], ["**CLI 版本变化**\n\n在机主登录之后"])
        stream = EventStream(ada)
        self.addCleanup(stream.close)
        self.assertEqual(stream.line(), b": connected\n")
        instance.auth.sessions[ada.cookie].role = "member"
        instance.app.chat.bot_send("CLI 版本变化", "她的页面还开着")
        self.assertIsNone(stream.next())
        ada.json("GET", "/c/me")
        self.assertIsNone(instance.app.store.first_owner())
        instance.app.chat.bot_send("CLI 版本变化", "没有机主的时候")
        self.assertEqual(len(ada.messages(view["id"])), 2)
        cy = instance.person("Cy", 3, role="owner")
        self.assertEqual(cy.json("GET", "/c/conversations")[1], {"conversations": []})
        instance.app.chat.bot_send("备份提醒", "给新的机主")
        (hers,) = cy.json("GET", "/c/conversations")[1]["conversations"]
        self.assertEqual((hers["title"], hers["backend"]), ("通知", None))
        self.assertEqual([m["content"] for m in cy.messages(hers["id"])], ["**备份提醒**\n\n给新的机主"])
        self.assertEqual(len(ada.messages(view["id"])), 2)
        self.assertEqual(ada.send(view["id"], "还能写吗")[1]["code"], "OLD_TOPIC")
        instance.auth.sessions[ada.cookie].role = "owner"
        ada.json("GET", "/c/me")
        instance.app.chat.bot_send("备份提醒", "还是给她")
        self.assertEqual(len(cy.messages(hers["id"])), 2)

    def test_the_lowest_owner_and_a_restart_keeps_the_conversation(self) -> None:
        instance = Instance()
        self.addCleanup(lambda: instance._tmp.cleanup())
        cy = instance.person("Cy", 3, role="owner")
        ada = instance.person("Ada", 1, role="owner")
        for phone in (cy, ada):
            phone.json("GET", "/c/me")
        self.assertEqual(instance.app.store.first_owner()["name"], "Cy")
        instance.app.chat.bot_send("备份", "一")
        instance.app.stop()
        app = instance.make_app()
        self.addCleanup(app.stop)
        app.chat.bot_send("备份", "二")
        rows = app.store.all("SELECT id, user_id, title, backend FROM conversations")
        self.assertEqual([(row["user_id"], row["title"], row["backend"]) for row in rows], [(10, "通知", None)])
        self.assertEqual(app.store.one("SELECT COUNT(*) AS n FROM messages WHERE conversation_id = ?", rows[0]["id"])["n"], 2)

    def test_a_file_of_the_first_step_gets_the_new_columns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "console.sqlite3"
            old = sqlite3.connect(path)
            old.executescript(
                "CREATE TABLE people (id INTEGER PRIMARY KEY, auth_user_id INTEGER NOT NULL UNIQUE, name TEXT NOT NULL, "
                "roots TEXT NOT NULL, created REAL NOT NULL);"
                "CREATE TABLE conversations (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, title TEXT NOT NULL, "
                "title_key TEXT NOT NULL, topic TEXT NOT NULL, topic_key TEXT NOT NULL UNIQUE, backend TEXT, cwd TEXT, "
                "created REAL NOT NULL, last_ts REAL NOT NULL, unread INTEGER NOT NULL DEFAULT 0, archived INTEGER NOT NULL DEFAULT 0);"
                "INSERT INTO people VALUES (10, 1, 'Ada', '[]', 1.0);"
                "INSERT INTO conversations(user_id, title, title_key, topic, topic_key, created, last_ts) VALUES (10, 'a', 'a', 'a', 'a', 1.0, 1.0);")
            old.commit()
            old.close()
            for _ in range(2):
                store = Store(path)
                self.assertEqual((store.person(10)["owner"], store.conversation(1)["line"]), (0, None))
                store.close()


if __name__ == "__main__":
    unittest.main()
