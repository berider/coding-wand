
from __future__ import annotations

import functools
import json
import time
import unittest
from unittest import mock

from tests.helpers import ORIGIN, BotQueue, Instance, LinkBot, Phone
from zcb_console.actions import ACTIONS, action_line
from zcb_console.config import BOT_USER_ID
from zcb_console.link import LinkError

SESSION = "0a1b2c3d-1111-2222-3333-444455556666"
CARD = "**Claude Code · 本轮进度**\n\n**1. 状态**\n开始了\n\n*已记录 1 条事件。任务仍在运行。 · 回合 1a2b3c4d*"


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.instance = Instance()
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.auth = self.instance.auth
        self.ada = self.instance.person("Ada", 1, role="owner", roots=("/srv/work/ada", "/srv/shared"))
        self.ben = self.instance.person("Ben", 2)
        self.bot = BotQueue(self.app)

    def identity(self, phone: Phone):
        return self.auth.sessions[phone.cookie]

    def code(self, answer: tuple[int, dict]) -> tuple[int, str]:
        return answer[0], answer[1]["code"]


class SessionTests(Base):
    def test_me(self) -> None:
        self.assertEqual(self.ada.json("GET", "/c/me"), (200, {
            "user": {"id": 1, "name": "Ada", "role": "owner"},
            "person": {"id": 10},
            "device": {"id": 1, "name": "测试手机"},
            "app": {"name": "我的魔杖", "version": "0.1.0", "language": "zh"},
            "limits": {"max_upload_bytes": 50 * 1024 * 1024, "max_message_chars": 20000},
            "bot": {"connected": False},
            "machines": [{"id": 1, "name": "本机", "connected": False, "removed": False}],
        }))
        self.assertEqual(self.ben.json("GET", "/c/me")[1]["user"], {"id": 2, "name": "Ben", "role": "member"})
        self.assertEqual(self.ben.json("GET", "/c/me")[1]["person"], {"id": 11})

    def test_no_route_of_the_table_is_forgotten(self) -> None:
        from zcb_console import phone_api
        open_to_all = (phone_api.index, phone_api.static, phone_api.auth)
        anon = Phone(self.instance.phone_port)
        asked = 0
        for method, pattern, func in phone_api.ROUTES:
            if func in open_to_all:
                continue
            path = pattern.pattern.replace(".+", "2/ab/" + "A" * 24 + "/x.txt")
            status, data = anon.json(method, path, {} if method == "POST" else None, raw=b"x" if method == "PUT" else None)
            self.assertEqual((status, data["code"]), (401, "LOGIN"), (method, path))
            asked += 1
        self.assertEqual(asked, len(phone_api.ROUTES) - 4)

    def test_no_route_with_a_session_answers_a_request_another_site_made(self) -> None:
        from zcb_console import phone_api
        open_to_all = (phone_api.index, phone_api.static, phone_api.auth)
        asked = 0
        for method, pattern, func in phone_api.ROUTES:
            path = pattern.pattern.replace("(.+)", "app.js").replace(".+", "2/ab/" + "A" * 24 + "/x.txt") \
                .replace("(sw\\.js|manifest\\.webmanifest)", "sw.js").replace("(?:/.*)?", "/")
            for site in ("same-site", "cross-site", "Same-Site", "nonsense"):
                status, data = self.ada.json("GET" if method == "*" else method, path, {} if method == "POST" else None,
                                             raw=b"x" if method == "PUT" else None, headers={"Sec-Fetch-Site": site})
                if func in open_to_all:
                    self.assertNotEqual(status, 403, (method, path, site))
                else:
                    self.assertEqual((status, data["code"]), (403, "BAD_ORIGIN"), (method, path, site))
                    asked += 1
        self.assertEqual(asked, 4 * (len(phone_api.ROUTES) - 4))
        for site in ("same-origin", "none", None):
            headers = {"Sec-Fetch-Site": site} if site else {}
            self.assertEqual(self.ada.json("GET", "/c/me", headers=headers)[0], 200, site)
            self.assertEqual(self.ada.json("GET", "/c/conversations", headers=headers)[0], 200, site)
        status, _, _ = self.ada.request("GET", "/c/me", headers={"Sec-Fetch-Site": "same-origin, cross-site"})
        self.assertEqual(status, 403)

    def test_every_route_needs_a_session(self) -> None:
        anon = Phone(self.instance.phone_port)
        forged = Phone(self.instance.phone_port)
        forged.cookie = "cookie-1-99"
        routes = [("GET", "/c/me"), ("GET", "/c/conversations"), ("GET", "/c/messages?conversation=1"),
                  ("GET", "/c/events"), ("GET", "/c/commands?conversation=1"), ("GET", "/c/info?conversation=1"),
                  ("GET", "/c/history?conversation=1"), ("GET", "/c/sessions"), ("GET", "/c/choices"),
                  ("GET", "/c/buttons?conversation=1"), ("GET", "/c/usage"),
                  ("GET", "/c/upload/state?id=x"), ("GET", "/user_uploads/2/ab/" + "A" * 24 + "/x.txt"),
                  ("POST", "/c/new"), ("POST", "/c/attach"), ("POST", "/c/rename"), ("POST", "/c/archive"),
                  ("POST", "/c/read"), ("POST", "/c/send"), ("POST", "/c/action"), ("POST", "/c/stop"),
                  ("POST", "/c/retry"),
                  ("POST", "/c/upload/start"), ("POST", "/c/upload/cancel"), ("PUT", "/c/upload?name=a"),
                  ("PUT", "/c/upload/part?id=x&offset=0")]
        for phone in (anon, forged):
            for method, path in routes:
                status, data = phone.json(method, path, {} if method == "POST" else None,
                                          raw=b"x" if method == "PUT" else None)
                self.assertEqual((status, data["code"]), (401, "LOGIN"), path)
        self.assertEqual(self.auth.audits, [])

    def test_a_login_user_who_is_no_person_of_the_console_is_forbidden(self) -> None:
        stranger = self.instance.device("Cy", 77)
        for method, path in (("GET", "/c/me"), ("GET", "/c/conversations"), ("POST", "/c/new"), ("GET", "/c/events")):
            self.assertEqual(self.code(stranger.json(method, path, {} if method == "POST" else None)), (403, "FORBIDDEN"))

    def test_two_cookies_of_the_name_mean_no_session(self) -> None:
        both = f"zcba={self.ada.cookie}; zcba=planted"
        self.assertEqual(self.ada.json("GET", "/c/me", headers={"Cookie": both})[0], 401)

    def test_a_state_change_needs_the_header_and_the_origin(self) -> None:
        conversation = self.ada.new("/srv/work/ada")
        body = {"conversation": conversation["id"], "content": "x"}
        self.assertEqual(self.code(self.ada.json("POST", "/c/send", body, xzcb=False)), (403, "BAD_ORIGIN"))
        self.assertEqual(self.code(self.ada.json("POST", "/c/send", body, headers={"Origin": "https://evil.example.test"})),
                         (403, "BAD_ORIGIN"))
        self.assertEqual(self.code(self.ada.json("POST", "/c/send", body, headers={"Origin": "null"})), (403, "BAD_ORIGIN"))
        self.assertEqual(self.code(self.ada.json("PUT", "/c/upload?name=a", raw=b"x", headers={"Origin": ORIGIN + ".evil.test"})),
                         (403, "BAD_ORIGIN"))
        for method, path in (("POST", "/c/new"), ("POST", "/c/attach"), ("POST", "/c/rename"), ("POST", "/c/archive"),
                             ("POST", "/c/read"), ("POST", "/c/action"), ("POST", "/c/stop"), ("POST", "/c/retry"),
                             ("POST", "/c/upload/start"),
                             ("POST", "/c/upload/cancel")):
            self.assertEqual(self.code(self.ada.json(method, path, {}, xzcb=False)), (403, "BAD_ORIGIN"), path)
        self.assertEqual(self.code(Phone(self.instance.phone_port).json("POST", "/c/send", body, xzcb=False)), (403, "BAD_ORIGIN"))
        self.assertEqual(len(self.ada.messages(conversation["id"])), 1)
        no_origin = Phone(self.instance.phone_port, origin=None)
        no_origin.cookie = self.ada.cookie
        self.assertEqual(no_origin.send(conversation["id"], "x")[0], 200)

    def test_get_never_changes_state(self) -> None:
        conversation = self.ada.new("/srv/work/ada")
        self.app.chat.bot_send(conversation["title"], "回答")
        for path in ("/c/read", "/c/stop", "/c/send", "/c/new", "/c/archive", "/c/rename", "/c/action", "/c/attach"):
            status, data = self.ada.json("GET", f"{path}?conversation={conversation['id']}&archived=true&title=x")
            self.assertEqual((status, data["code"]), (405, "METHOD_NOT_ALLOWED"), path)
        view = self.ada.json("GET", "/c/conversations")[1]["conversations"][0]
        self.assertEqual((view["unread"], view["archived"], view["title"]), (True, False, "ada"))

    def test_the_login_modules_new_cookie_goes_onto_the_answer(self) -> None:
        conversation = self.ada.new("/srv/work/ada")
        _, up = self.ada.upload("a.txt", b"a")
        self.identity(self.ada).set_cookie = "zcba=slid; HttpOnly; Path=/"
        for method, path, body in (("GET", "/c/me", None), ("GET", up["url"], None), ("GET", "/c/messages?conversation=999", None),
                                   ("POST", "/c/read", {"conversation": conversation["id"]})):
            status, headers, _ = self.ada.request(method, path, body)
            self.assertEqual(headers.get("set-cookie"), "zcba=slid; HttpOnly; Path=/", (path, status))
        self.identity(self.ada).set_cookie = None
        self.assertNotIn("set-cookie", self.ada.request("GET", "/c/me")[1])


class ConversationTests(Base):
    def test_new_makes_the_topic_and_posts_the_bots_command(self) -> None:
        status, data = self.ada.json("POST", "/c/new", {"backend": "claude", "cwd": "/srv/work/ada/proj"})
        self.assertEqual(status, 200, data)
        view = data["conversation"]
        self.assertEqual({k: view[k] for k in ("title", "backend", "cwd", "busy", "unread", "archived")},
                         {"title": "proj", "backend": "claude", "cwd": "/srv/work/ada/proj", "busy": False,
                          "unread": False, "archived": False})
        self.assertEqual(set(view), {"id", "title", "backend", "cwd", "busy", "unread", "last_ts", "archived",
                                     "asks_open",
                                     "pinned", "pinned_ts",
                                     "worker",
                                     "machine"})
        self.assertIsNone(view["worker"])
        self.assertEqual(view["machine"], 1)
        self.assertIsInstance(view["last_ts"], float)
        sent = self.bot.messages()
        self.assertEqual([(m["subject"], m["content"], m["sender_id"], m["sender_full_name"], m["stream_id"], m["type"])
                          for m in sent], [("proj", "/bot new claude /srv/work/ada/proj", 10, "Ada", 1, "stream")])
        page = self.ada.messages(view["id"])
        self.assertEqual([(m["from"], m["kind"], m["action"], m["content"]) for m in page],
                         [("me", "action", "new", "/bot new claude /srv/work/ada/proj")])
        self.assertEqual(self.auth.audits, [(1, "new", f"conversation={view['id']} backend=claude", "127.0.0.1")])

    def test_new_with_a_title_and_a_model(self) -> None:
        view = self.ada.new("/srv/shared", backend="codex", title="  重构  登录 ", model="gpt-6.1-codex")
        self.assertEqual((view["title"], view["backend"], view["cwd"]), ("重构 登录", "codex", "/srv/shared"))
        self.assertEqual(self.bot.lines(), [("重构 登录", "/bot new codex /srv/shared"),
                                            ("重构 登录", "/bot model gpt-6.1-codex")])
        self.assertEqual([m["action"] for m in self.ada.messages(view["id"])], ["new", "model"])
        self.assertEqual(self.ada.new("/srv/shared", model="")["title"], "shared")

    def test_a_default_title_is_numbered_and_a_given_one_must_be_free(self) -> None:
        titles = [self.ada.new("/srv/work/ada/proj")["title"] for _ in range(3)]
        self.assertEqual(titles, ["proj", "proj 2", "proj 3"])
        self.assertEqual(self.code(self.ada.json("POST", "/c/new", {"backend": "claude", "cwd": "/srv/shared", "title": "PROJ 2"})),
                         (400, "BAD_REQUEST"))
        self.assertEqual(self.ada.new("/srv/work/ada/" + "长" * 80)["title"], "长" * 60)
        self.assertEqual(self.ada.new("/srv/work/ada/" + "长" * 80)["title"], "长" * 58 + " 2")
        self.assertEqual(self.ada.new("/srv/work/ada/" + "长" * 59 + " 尾巴")["title"], "长" * 59)

    def test_new_refusals(self) -> None:
        cases = [
            ({"backend": "gpt", "cwd": "/srv/work/ada"}, (400, "BAD_REQUEST")),
            ({"cwd": "/srv/work/ada"}, (400, "BAD_REQUEST")),
            ({"backend": "claude"}, (400, "BAD_REQUEST")),
            ({"backend": "claude", "cwd": "proj"}, (400, "BAD_REQUEST")),
            ({"backend": "claude", "cwd": "/srv/work/ada/../ben"}, (400, "BAD_REQUEST")),
            ({"backend": "claude", "cwd": "/srv/work/ada\n/bot permission bypass"}, (400, "BAD_REQUEST")),
            ({"backend": "claude", "cwd": "/srv/work/ben"}, (403, "FORBIDDEN")),
            ({"backend": "claude", "cwd": "/"}, (403, "FORBIDDEN")),
            ({"backend": "claude", "cwd": "/srv/work/ada", "title": ""}, (400, "BAD_REQUEST")),
            ({"backend": "claude", "cwd": "/srv/work/ada", "title": "长" * 61}, (400, "BAD_REQUEST")),
            ({"backend": "claude", "cwd": "/srv/work/ada", "title": "a\x00b"}, (400, "BAD_REQUEST")),
            ({"backend": "claude", "cwd": "/srv/work/ada", "title": 5}, (400, "BAD_REQUEST")),
            ({"backend": "claude", "cwd": "/srv/work/ada", "model": "x y"}, (400, "BAD_REQUEST")),
            ({"backend": "claude", "cwd": "/srv/work/ada", "model": "a\n/bot stop"}, (400, "BAD_REQUEST")),
        ]
        for body, expected in cases:
            self.assertEqual(self.code(self.ada.json("POST", "/c/new", body)), expected, body)
        self.assertEqual(self.ada.json("POST", "/c/new", ["not", "an", "object"])[0], 400)
        self.assertEqual(self.ada.request("POST", "/c/new", raw=b"{")[0], 400)
        self.assertEqual(self.ada.json("GET", "/c/conversations")[1], {"conversations": []})
        self.assertEqual(self.bot.lines(), [])
        self.assertEqual(self.auth.audits, [])

    def test_attach_is_the_owners(self) -> None:
        status, data = self.ada.json("POST", "/c/attach", {"backend": "codex", "session_id": SESSION.upper()})
        self.assertEqual(status, 200, data)
        view = data["conversation"]
        self.assertEqual((view["title"], view["backend"], view["cwd"]), ("codex 0a1b2c3d", "codex", None))
        self.assertEqual(self.bot.lines(), [("codex 0a1b2c3d", f"/bot attach codex {SESSION}")])
        self.assertEqual(self.ada.messages(view["id"])[0]["action"], "attach")
        self.assertEqual(self.auth.audits, [(1, "attach", f"conversation={view['id']} backend=codex", "127.0.0.1")])
        named = self.ada.json("POST", "/c/attach", {"backend": "claude", "session_id": SESSION, "title": "接着做"})[1]
        self.assertEqual(named["conversation"]["title"], "接着做")
        for body in ({"backend": "codex", "session_id": "abc"}, {"backend": "codex"}, {"backend": "x", "session_id": SESSION},
                     {"backend": "codex", "session_id": SESSION + "\n/bot stop"},
                     {"backend": "codex", "session_id": SESSION, "title": "接着做"}):
            self.assertEqual(self.code(self.ada.json("POST", "/c/attach", body)), (400, "BAD_REQUEST"), body)
        self.assertEqual(self.code(self.ben.json("POST", "/c/attach", {"backend": "codex", "session_id": SESSION})),
                         (403, "FORBIDDEN"))
        self.assertEqual(self.ben.json("GET", "/c/conversations")[1], {"conversations": []})

    def test_rename_changes_the_title_and_tells_the_bot_the_name(self) -> None:
        view = self.ada.new("/srv/work/ada/proj")
        other = self.ada.new("/srv/shared")
        self.bot.messages()
        status, data = self.ada.json("POST", "/c/rename", {"conversation": view["id"], "title": " 登录  重构 "})
        self.assertEqual((status, data["conversation"]["title"], data["conversation"]["id"]), (200, "登录 重构", view["id"]))
        self.assertEqual(self.bot.lines(), [("proj", "/bot rename 登录 重构")])
        self.assertEqual(self.ada.messages(view["id"])[-1]["action"], "rename")
        self.assertEqual(self.app.chat.bot_send("proj", "会话已改名为「登录 重构」。"), self.ada.messages(view["id"])[-1]["id"])
        self.assertEqual(self.auth.audits[-1], (1, "rename", f"conversation={view['id']}", "127.0.0.1"))
        self.assertEqual(self.ada.json("POST", "/c/rename", {"conversation": view["id"], "title": "登录 重构"})[0], 200)
        self.assertEqual(self.bot.lines(), [("proj", "会话已改名为「登录 重构」。")])
        self.assertEqual(self.ada.json("POST", "/c/rename", {"conversation": other["id"], "title": "Shared"})[0], 200)
        for title, expected in (("shared", (400, "BAD_REQUEST")), ("", (400, "BAD_REQUEST")), ("长" * 61, (400, "BAD_REQUEST")),
                                ("a\nb\x07", (400, "BAD_REQUEST")), (None, (400, "BAD_REQUEST")), (["x"], (400, "BAD_REQUEST"))):
            self.assertEqual(self.code(self.ada.json("POST", "/c/rename", {"conversation": view["id"], "title": title})),
                             expected, title)
        for conversation in (999, "1", None, True, 1.5, -1, 10**20):
            self.assertIn(self.code(self.ada.json("POST", "/c/rename", {"conversation": conversation, "title": "x"})),
                          ((404, "NOT_FOUND"), (400, "BAD_REQUEST")), conversation)
        self.assertEqual(self.code(self.ada.json("POST", "/c/rename", {"conversation": 999, "title": "x"})), (404, "NOT_FOUND"))
        self.assertEqual([c["title"] for c in self.ada.json("GET", "/c/conversations")[1]["conversations"]],
                         ["Shared", "登录 重构"])

    def test_new_with_a_model_and_an_effort(self) -> None:
        status, data = self.ada.json("POST", "/c/new", {"backend": "claude", "cwd": "/srv/shared", "title": "强度",
                                                        "model": "claude-large", "effort": "high"})
        self.assertEqual(status, 200, data)
        self.assertEqual(self.bot.lines(), [("强度", "/bot new claude /srv/shared"), ("强度", "/bot model claude-large"),
                                            ("强度", "/bot effort high")])
        self.assertEqual([(m["kind"], m["action"]) for m in self.ada.messages(data["conversation"]["id"])],
                         [("action", "new"), ("action", "model"), ("action", "effort")])
        self.ada.json("POST", "/c/new", {"backend": "codex", "cwd": "/srv/shared", "title": "只有强度", "effort": "auto"})
        self.assertEqual(self.bot.lines(), [("只有强度", "/bot new codex /srv/shared"), ("只有强度", "/bot effort auto")])
        for effort in (None, ""):
            self.ada.json("POST", "/c/new", {"backend": "codex", "cwd": "/srv/shared", "effort": effort})
            self.assertEqual(len(self.bot.lines()), 1, effort)
        before = len(self.ada.json("GET", "/c/conversations")[1]["conversations"])
        for effort in ("high low", "高", "x" * 33, "9high", "high\n/bot restart", 3, ["high"], True):
            self.assertEqual(self.code(self.ada.json("POST", "/c/new", {"backend": "claude", "cwd": "/srv/shared",
                                                                        "effort": effort})), (400, "BAD_REQUEST"), effort)
        self.assertEqual((len(self.ada.json("GET", "/c/conversations")[1]["conversations"]), self.bot.lines()), (before, []))

    def test_out_of_the_archive(self) -> None:
        from tests.helpers import EventStream
        kept = self.ada.new("/srv/work/ada/proj")
        his = self.ben.new("/srv/work/ben")
        self.ada.json("POST", "/c/archive", {"conversation": kept["id"], "archived": True})
        self.ben.json("POST", "/c/archive", {"conversation": his["id"], "archived": True})
        self.assertEqual([c["id"] for c in self.ada.json("GET", "/c/conversations?archived=1")[1]["conversations"]], [kept["id"]])
        self.assertEqual(self.code(self.ben.json("POST", "/c/archive", {"conversation": kept["id"], "archived": False})),
                         (404, "NOT_FOUND"))
        stream = EventStream(self.ada)
        self.addCleanup(stream.close)
        status, data = self.ada.json("POST", "/c/archive", {"conversation": kept["id"], "archived": False})
        self.assertEqual((status, data["conversation"]["archived"]), (200, False))
        self.assertEqual(stream.until("conversation"), data["conversation"])
        self.assertEqual([c["id"] for c in self.ada.json("GET", "/c/conversations")[1]["conversations"]], [kept["id"]])
        self.ada.json("POST", "/c/archive", {"conversation": kept["id"], "archived": True})
        self.ada.new("/srv/work/ada/proj")
        status, data = self.ada.json("POST", "/c/archive", {"conversation": kept["id"], "archived": False})
        self.assertEqual((status, data["code"]), (400, "BAD_REQUEST"))
        self.assertIn("改名", data["error"])

    def test_archive_and_the_two_lists(self) -> None:
        first = self.ada.new("/srv/work/ada/proj")
        second = self.ada.new("/srv/shared")
        status, data = self.ada.json("POST", "/c/archive", {"conversation": first["id"], "archived": True})
        self.assertEqual((status, data["conversation"]["archived"]), (200, True))
        self.assertEqual([c["id"] for c in self.ada.json("GET", "/c/conversations")[1]["conversations"]], [second["id"]])
        self.assertEqual([c["id"] for c in self.ada.json("GET", "/c/conversations?archived=1")[1]["conversations"]], [first["id"]])
        self.assertEqual(self.auth.audits[-1], (1, "archive", f"conversation={first['id']} archived=1", "127.0.0.1"))
        again = self.ada.new("/srv/work/ada/proj")
        self.assertEqual(again["title"], "proj")
        self.assertEqual(self.bot.lines()[-1], ("proj (2)", "/bot new claude /srv/work/ada/proj"))
        self.app.chat.bot_send("proj", "晚到的回答")
        self.assertEqual(self.ada.messages(first["id"])[-1]["content"], "晚到的回答")
        self.assertEqual(self.ada.send(first["id"], "再问一句")[0], 200)
        self.assertEqual(self.code(self.ada.json("POST", "/c/archive", {"conversation": first["id"], "archived": False})),
                         (400, "BAD_REQUEST"))
        self.ada.json("POST", "/c/rename", {"conversation": again["id"], "title": "proj 新"})
        self.assertEqual(self.ada.json("POST", "/c/archive", {"conversation": first["id"], "archived": False})[0], 200)
        self.assertEqual(self.ada.json("GET", "/c/conversations?archived=1")[1], {"conversations": []})
        for archived in ("true", 1, None):
            self.assertEqual(self.code(self.ada.json("POST", "/c/archive", {"conversation": first["id"], "archived": archived})),
                             (400, "BAD_REQUEST"), archived)
        self.assertEqual(self.code(self.ada.json("POST", "/c/archive", {"conversation": 999, "archived": True})), (404, "NOT_FOUND"))

    def test_the_list_is_by_latest_activity(self) -> None:
        first = self.ada.new("/srv/work/ada/one")
        second = self.ada.new("/srv/work/ada/two")
        self.assertEqual([c["id"] for c in self.ada.json("GET", "/c/conversations")[1]["conversations"]],
                         [second["id"], first["id"]])
        self.app.chat.bot_send("one", "回答")
        listed = self.ada.json("GET", "/c/conversations")[1]["conversations"]
        self.assertEqual([c["id"] for c in listed], [first["id"], second["id"]])
        self.assertGreater(listed[0]["last_ts"], listed[1]["last_ts"])

    def test_two_people_may_use_the_same_title(self) -> None:
        hers = self.ada.new("/srv/work/ada", title="项目")
        his = self.ben.new("/srv/work/ben", title="项目")
        self.assertEqual((hers["title"], his["title"]), ("项目", "项目"))
        his_topic = self.instance.topic(his["id"])
        self.assertEqual(self.bot.lines(), [("项目", "/bot new claude /srv/work/ada"), (his_topic, "/bot new claude /srv/work/ben")])
        self.assertNotEqual(his_topic, "项目")
        self.app.chat.bot_send("项目", "给 Ada")
        self.app.chat.bot_send(his_topic, "给 Ben")
        self.assertEqual(self.ada.messages(hers["id"])[-1]["content"], "给 Ada")
        self.assertEqual(self.ben.messages(his["id"])[-1]["content"], "给 Ben")

    def test_a_topic_the_bot_writes_into_on_its_own_is_no_conversation_of_that_title(self) -> None:
        self.app.chat.bot_send("CLI 版本变化", "claude 升级了")
        view = self.ada.new("/srv/work/ada", title="cli 版本变化")
        self.assertEqual(self.bot.lines()[-1][0], "cli 版本变化 (2)")
        self.app.chat.bot_send("CLI 版本变化", "又升级了")
        self.assertEqual(len(self.ada.messages(view["id"])), 1)
        self.assertEqual(self.app.store.one("SELECT COUNT(*) AS n FROM messages WHERE conversation_id IS NULL")["n"], 1)
        self.assertEqual([c["title"] for c in self.ada.json("GET", "/c/conversations")[1]["conversations"]],
                         ["通知", "cli 版本变化"])


class MessageTests(Base):
    def setUp(self) -> None:
        super().setUp()
        self.conversation = self.ada.new("/srv/work/ada/proj")
        self.cid = self.conversation["id"]
        self.bot.messages()
        self.auth.audits.clear()

    def test_what_a_person_types_goes_to_the_bot_as_written(self) -> None:
        for text in ("你好", "/compact", "/model opus", "  /bot status", "/new claude /etc", "/stop", "//", "/"):
            status, data = self.ada.send(self.cid, text)
            self.assertEqual(status, 200, (text, data))
        self.assertEqual([content for _, content in self.bot.lines()],
                         ["你好", "/compact", "/model opus", "  /bot status", "/new claude /etc", "/stop", "//", "/"])
        page = self.ada.messages(self.cid)[1:]
        self.assertEqual({(m["from"], m["kind"], m["action"]) for m in page}, {("me", "", None)})
        self.assertEqual(set(page[0]), {"id", "conversation", "from", "kind", "content", "ts", "edited", "client_id",
                                        "action", "reactions", "uploads"})
        self.assertEqual((page[0]["conversation"], page[0]["edited"], page[0]["reactions"], page[0]["uploads"]),
                         (self.cid, None, [], []))
        self.assertIsInstance(page[0]["ts"], float)

    def test_the_same_client_id_stores_nothing_twice(self) -> None:
        status, first = self.ada.send(self.cid, "一次", client_id="c-1")
        self.assertEqual(status, 200)
        self.assertEqual(self.ada.send(self.cid, "一次", client_id="c-1"), (200, first))
        self.assertEqual(self.ada.send(self.cid, "别的内容也一样", client_id="c-1"), (200, first))
        self.assertEqual(len(self.bot.messages()), 1)
        self.assertEqual(self.ada.messages(self.cid)[-1]["client_id"], "c-1")
        his = self.ben.new("/srv/work/ben")
        status, other = self.ben.send(his["id"], "一次", client_id="c-1")
        self.assertEqual(status, 200)
        self.assertNotEqual(other["id"], first["id"])
        self.assertEqual(self.auth.audits[0], (1, "send", f"conversation={self.cid} message={first['id']}", "127.0.0.1"))
        self.assertNotIn("一次", json.dumps(self.auth.audits, ensure_ascii=False))

    def test_send_refusals(self) -> None:
        cases = [
            ({"conversation": self.cid, "content": "  \n"}, (400, "BAD_REQUEST")),
            ({"conversation": self.cid}, (400, "BAD_REQUEST")),
            ({"conversation": self.cid, "content": 5}, (400, "BAD_REQUEST")),
            ({"conversation": self.cid, "content": "x" * 20001}, (413, "TOO_LARGE")),
            ({"conversation": self.cid, "content": "x", "client_id": ""}, (400, "BAD_REQUEST")),
            ({"conversation": self.cid, "content": "x", "client_id": "c" * 101}, (400, "BAD_REQUEST")),
            ({"conversation": self.cid, "content": "x", "client_id": 7}, (400, "BAD_REQUEST")),
            ({"conversation": self.cid, "content": "x", "uploads": "1"}, (400, "BAD_REQUEST")),
            ({"conversation": self.cid, "content": "x", "uploads": [True]}, (400, "BAD_REQUEST")),
            ({"conversation": self.cid, "content": "x", "uploads": [1.5]}, (400, "BAD_REQUEST")),
            ({"conversation": self.cid, "content": "x", "uploads": list(range(1, 22))}, (400, "BAD_REQUEST")),
            ({"conversation": self.cid, "content": "x", "uploads": [999]}, (404, "NOT_FOUND")),
            ({"conversation": self.cid, "content": "x", "uploads": [10**30]}, (404, "NOT_FOUND")),
            ({"conversation": 999, "content": "x"}, (404, "NOT_FOUND")),
            ({"content": "x"}, (400, "BAD_REQUEST")),
            ({"conversation": "1", "content": "x"}, (400, "BAD_REQUEST")),
        ]
        for body, expected in cases:
            self.assertEqual(self.code(self.ada.json("POST", "/c/send", body)), expected, str(body)[:80])
        self.assertEqual(self.ada.json("POST", "/c/send", ["not", "an", "object"])[0], 400)
        self.assertEqual(self.code(self.ada.json("POST", "/c/send", raw=b"[" * 100000)), (400, "BAD_REQUEST"))
        status, _, body = self.ada.request("POST", "/c/send", raw=b"x" * (256 * 1024 + 1))
        self.assertEqual((status, json.loads(body)["code"]), (413, "TOO_LARGE"))
        self.assertEqual(self.ada.send(self.cid, "x" * 20000)[0], 200)
        self.assertEqual(len(self.bot.messages()), 1)

    def test_uploads_ride_as_link_lines(self) -> None:
        _, one = self.ada.upload("../照片.PNG", b"\x89PNG fake")
        _, two = self.ada.upload("说明.txt", b"text")
        status, data = self.ada.send(self.cid, "看看", uploads=[one["id"], two["url"], one["id"]])
        self.assertEqual(status, 200, data)
        content = self.bot.messages()[-1]["content"]
        self.assertEqual(content, f"看看\n[照片.PNG]({one['url']})\n[说明.txt]({two['url']})")
        message = self.ada.messages(self.cid)[-1]
        self.assertEqual((message["content"], message["uploads"]), (content, [one, two]))
        self.assertEqual(self.ada.send(self.cid, "", uploads=[two["id"]])[0], 200)
        self.assertEqual(self.bot.messages()[-1]["content"], f"[说明.txt]({two['url']})")

    def test_rate_limit(self) -> None:
        self.app.config.messages_per_minute = 3
        self.app.chat._sent.clear()
        for i in range(3):
            self.assertEqual(self.ada.send(self.cid, f"m{i}")[0], 200)
        self.assertEqual(self.code(self.ada.send(self.cid, "m3")), (429, "TOO_MANY"))
        self.assertEqual(self.code(self.ada.json("POST", "/c/stop", {"conversation": self.cid})), (429, "TOO_MANY"))
        self.assertEqual(self.code(self.ada.json("POST", "/c/new", {"backend": "claude", "cwd": "/srv/shared"})), (429, "TOO_MANY"))
        self.assertEqual(self.code(self.ada.json("POST", "/c/rename", {"conversation": self.cid, "title": "x"})), (429, "TOO_MANY"))
        his = self.ben.new("/srv/work/ben")
        self.assertEqual(self.ben.send(his["id"], "hi")[0], 200)

    def test_paging(self) -> None:
        ids = [self.ada.messages(self.cid)[0]["id"]] + [self.ada.send(self.cid, f"m{i}")[1]["id"] for i in range(6)]
        status, page = self.ada.json("GET", f"/c/messages?conversation={self.cid}&limit=3")
        self.assertEqual(([m["id"] for m in page["messages"]], page["has_more"]), (ids[4:], True))
        status, page = self.ada.json("GET", f"/c/messages?conversation={self.cid}&limit=3&before={ids[4]}")
        self.assertEqual(([m["id"] for m in page["messages"]], page["has_more"]), (ids[1:4], True))
        status, page = self.ada.json("GET", f"/c/messages?conversation={self.cid}&limit=3&before={ids[1]}")
        self.assertEqual(([m["id"] for m in page["messages"]], page["has_more"]), (ids[:1], False))
        self.assertEqual(len(self.ada.json("GET", f"/c/messages?conversation={self.cid}")[1]["messages"]), 7)
        for query in ("limit=0", "limit=101", "before=x", "limit=%D9%A1", "before=-1"):
            self.assertEqual(self.code(self.ada.json("GET", f"/c/messages?conversation={self.cid}&{query}")),
                             (400, "BAD_REQUEST"), query)
        self.assertEqual(self.code(self.ada.json("GET", "/c/messages")), (400, "BAD_REQUEST"))
        self.assertEqual(self.code(self.ada.json("GET", "/c/messages?conversation=abc")), (400, "BAD_REQUEST"))
        self.assertEqual(self.code(self.ada.json("GET", "/c/messages?conversation=999")), (404, "NOT_FOUND"))


    def test_stop_is_an_action_line(self) -> None:
        status, data = self.ada.json("POST", "/c/action", {"conversation": self.cid, "action": "stop"})
        self.assertEqual(status, 200, data)
        self.assertEqual(self.bot.lines(), [("proj", "/bot stop")])
        message = self.ada.messages(self.cid)[-1]
        self.assertEqual((message["id"], message["from"], message["kind"], message["action"], message["content"]),
                         (data["id"], "me", "action", "stop", "/bot stop"))
        status, again = self.ada.json("POST", "/c/stop", {"conversation": self.cid})
        self.assertEqual(status, 200)
        self.assertEqual(self.bot.lines(), [("proj", "/bot stop")])
        self.assertEqual(self.auth.audits, [(1, "action", f"stop conversation={self.cid} message={data['id']}", "127.0.0.1"),
                                            (1, "action", f"stop conversation={self.cid} message={again['id']}", "127.0.0.1")])

    def test_action_refusals(self) -> None:
        for body, expected in (
                ({"conversation": self.cid, "action": "fork"}, (400, "BAD_REQUEST")),
                ({"conversation": self.cid, "action": "new"}, (400, "BAD_REQUEST")),
                ({"conversation": self.cid, "action": "permission", "args": "bypass"}, (400, "BAD_REQUEST")),
                ({"conversation": self.cid, "action": "rewind"}, (400, "BAD_REQUEST")),
                ({"conversation": self.cid}, (400, "BAD_REQUEST")),
                ({"conversation": self.cid, "action": ["stop"]}, (400, "BAD_REQUEST")),
                ({"conversation": self.cid, "action": "stop", "args": "now"}, (400, "BAD_REQUEST")),
                ({"conversation": self.cid, "action": "stop", "args": 5}, (400, "BAD_REQUEST")),
                ({"conversation": 999, "action": "stop"}, (404, "NOT_FOUND")),
                ({"action": "stop"}, (400, "BAD_REQUEST"))):
            self.assertEqual(self.code(self.ada.json("POST", "/c/action", body)), expected, body)
        self.assertEqual(self.code(self.ada.json("POST", "/c/stop", {"conversation": 999})), (404, "NOT_FOUND"))
        self.assertEqual(self.code(self.ada.json("POST", "/c/stop", {})), (400, "BAD_REQUEST"))
        self.assertEqual(self.bot.lines(), [])
        self.assertEqual(self.auth.audits, [])

    def test_an_action_that_needs_fresh_asks_for_the_code_again(self) -> None:
        body = {"conversation": self.cid, "action": "permission", "args": "auto"}
        self.assertEqual(self.code(self.ada.json("POST", "/c/action", body)), (403, "REVERIFY"))
        self.assertEqual(self.code(self.ada.send(self.cid, "/bot permission auto")), (403, "REVERIFY"))
        self.assertEqual(self.code(self.ada.send(self.cid, " /ZCB  Permission auto")), (403, "REVERIFY"))
        self.assertEqual(self.code(self.ada.send(self.cid, "/permission auto")), (403, "REVERIFY"))
        for name in ("restart", "upgrade", "account"):
            self.assertEqual(self.code(self.ada.json("POST", "/c/action", {"conversation": self.cid, "action": name})),
                             (403, "REVERIFY"), name)
            self.assertEqual(self.code(self.ada.send(self.cid, f"/bot {name}")), (403, "REVERIFY"), name)
            self.assertEqual(self.code(self.ada.send(self.cid, f"/{name.capitalize()}")), (403, "REVERIFY"), name)
        self.assertEqual(self.bot.lines(), [])
        self.assertEqual(self.ada.json("POST", "/c/action", {"conversation": self.cid, "action": "effort", "args": "high"})[0], 200)
        self.assertEqual(self.ada.send(self.cid, "/bot effort high")[0], 200)
        self.identity(self.ada).fresh = True
        self.assertEqual(self.ada.json("POST", "/c/action", body)[0], 200)
        self.assertEqual(self.ada.send(self.cid, "/bot permission auto")[0], 200)
        self.assertEqual(self.code(self.ada.json("POST", "/c/action", {**body, "args": "a\n/bot stop"})), (400, "BAD_REQUEST"))
        self.assertEqual(self.code(self.ada.json("POST", "/c/action", {**body, "args": "auto\n/bot restart"})), (400, "BAD_REQUEST"))
        self.assertEqual([content for _, content in self.bot.lines()],
                         ["/bot effort high", "/bot effort high", "/bot permission auto", "/bot permission auto"])
        self.assertEqual(self.ada.messages(self.cid)[-2]["action"], "permission")

    def test_the_buttons_of_a_conversation(self) -> None:
        status, hers = self.ada.json("GET", f"/c/buttons?conversation={self.cid}")
        self.assertEqual((status, list(hers)), (200, ["builtin", "custom"]))
        self.assertEqual([row["name"] for row in hers["builtin"]], [name for name in ACTIONS if name != "board"])
        self.assertEqual(hers["builtin"][0], {"name": "stop", "label": "停止", "args": "none", "hint": "", "fresh": False,
                                             "group": "session", "confirm": False})
        self.assertEqual([row["name"] for row in hers["builtin"] if row["confirm"]],
                         ["close", "compact", "rewind", "restore", "discard"])
        for name in ("rewind", "restore"):
            for args in ("-2 预览", "-2 preview"):
                self.assertTrue(action_line(name, args)[1].endswith(args), (name, args))
        self.assertTrue(all(type(row["confirm"]) is bool for row in hers["builtin"]))
        self.assertEqual(hers["custom"], [])
        his = self.ben.new("/srv/work/ben", backend="codex")["id"]
        mine = [row["name"] for row in self.ben.json("GET", f"/c/buttons?conversation={his}")[1]["builtin"]]
        self.assertEqual(mine, [name for name, row in ACTIONS.items() if not row.owner and "codex" in row.backends])
        self.assertFalse({"find", "sessions", "restart", "usage", "send", "permission", "restore", "status"} & set(mine))
        self.assertEqual(self.code(self.ada.json("GET", "/c/buttons")), (400, "BAD_REQUEST"))
        self.assertEqual(self.code(self.ada.json("GET", "/c/buttons?conversation=999")), (404, "NOT_FOUND"))
        self.assertEqual(self.code(self.ben.json("GET", f"/c/buttons?conversation={self.cid}")), (404, "NOT_FOUND"))
        self.assertEqual(self.bot.lines()[1:], [])

    def test_a_member_presses_what_reaches_only_their_own_session(self) -> None:
        his = self.ben.new("/srv/work/ben")["id"]
        self.bot.messages()

        def press(phone, cid, name, args=None):
            return self.code(phone.json("POST", "/c/action", {"conversation": cid, "action": name, "args": args}))

        for name, args in (("context", None), ("model", "opus-5.5"), ("keepalive", "on 3"), ("rewind", "-1 预览"),
                           ("btw", "这是做什么的"), ("close", None), ("help", None)):
            self.assertEqual(self.ben.json("POST", "/c/action", {"conversation": his, "action": name, "args": args})[0],
                             200, name)
        self.assertEqual([content for _, content in self.bot.lines()],
                         ["/bot context", "/bot model opus-5.5", "/bot keepalive on 3", "/bot rewind -1 预览",
                          "/bot btw 这是做什么的", "/bot close", "/bot help"])
        for fresh in (False, True):
            self.identity(self.ben).fresh = fresh
            for name, args in (("find", "密码"), ("sessions", "claude"), ("usage", None), ("send", "/srv/work/ada/x"),
                               ("discard", None), ("account", "b"), ("restart", None), ("upgrade", "claude"),
                               ("status", None)):
                self.assertEqual(press(self.ben, his, name, args), (403, "FORBIDDEN"), (name, fresh))
        self.assertEqual(self.ben.json("POST", "/c/action", {"conversation": his, "action": "permission", "args": "manual"})[0], 200)
        self.identity(self.ben).fresh = False
        self.assertEqual(press(self.ben, his, "permission", "manual"), (403, "REVERIFY"))
        self.assertEqual(self.bot.lines(), [(self.instance.topic(his), "/bot permission manual")])
        self.assertEqual(press(self.ada, self.cid, "restart"), (403, "REVERIFY"))
        for name, args in (("find", "密码"), ("sessions", "claude"), ("usage", None), ("discard", None)):
            self.assertEqual(self.ada.json("POST", "/c/action", {"conversation": self.cid, "action": name, "args": args})[0], 200)
        self.identity(self.ada).fresh = True
        self.assertEqual(self.ada.json("POST", "/c/action", {"conversation": self.cid, "action": "restart"})[0], 200)
        self.assertEqual([content for _, content in self.bot.lines()],
                         ["/bot find 密码", "/bot sessions claude", "/bot usage", "/bot discard", "/bot restart"])

    def test_the_bots_commands_that_reach_beyond_a_conversation_are_the_owners_to_type(self) -> None:
        his = self.ben.new("/srv/work/ben")["id"]
        self.bot.messages()
        for text in ("/bot find 密码", "  /ZCB  sessions claude", "/bot attach claude 0a1b2c3d-1111-2222-3333-444455556666",
                     "/bot new claude /srv/work/ada", "/bot", "/Zcb\tsend /srv/work/ada/x",
                     "/find 密码", "/Sessions claude", "/new claude /srv/work/ada", "/send /srv/work/ada/x"):
            status, data = self.ben.send(his, text)
            self.assertEqual((status, data["code"]), (403, "FORBIDDEN"), text)
        self.assertEqual(self.bot.lines(), [])
        for text in ("你好", "/compact", "/model opus", "/srv/work/ben/file.py 里有什么", "说说 /bot find"):
            self.assertEqual(self.ben.send(his, text)[0], 200, text)
        self.assertEqual(self.ben.json("POST", "/c/stop", {"conversation": his})[0], 200)
        self.assertEqual(len(self.bot.lines()), 6)
        self.assertEqual(self.code(self.ben.json("POST", "/c/action", {"conversation": his, "action": "find", "args": "x"})),
                         (403, "FORBIDDEN"))
        self.assertEqual(self.ada.json("POST", "/c/action", {"conversation": self.cid, "action": "find", "args": "x"})[0], 200)
        self.assertEqual(self.ada.send(self.cid, "/bot find 登录")[0], 200)
        self.assertEqual(self.bot.lines(), [("proj", "/bot find x"), ("proj", "/bot find 登录")])


    def test_the_bots_messages_and_its_progress_card(self) -> None:
        answer = self.app.chat.bot_send("proj", "已新建 claude 会话，目录 `/srv/work/ada/proj`。")
        card = self.app.chat.bot_send("PROJ", CARD)
        page = self.ada.messages(self.cid)
        self.assertEqual([(m["id"], m["from"], m["kind"]) for m in page[1:]], [(answer, "bot", ""), (card, "bot", "progress")])
        self.app.chat.bot_edit(card, CARD.replace("开始了", "读文件"))
        edited = self.ada.messages(self.cid)[-1]
        self.assertEqual((edited["kind"], "读文件" in edited["content"]), ("progress", True))
        self.assertIsInstance(edited["edited"], float)
        self.assertEqual(self.app.store.message(card)["topic"], "proj")

    def test_unread_is_set_by_the_bots_words_not_by_its_card(self) -> None:
        def view() -> dict:
            return self.ada.json("GET", "/c/conversations")[1]["conversations"][0]

        self.app.chat.bot_send("proj", CARD)
        self.ada.send(self.cid, "我自己的")
        self.assertFalse(view()["unread"])
        self.app.chat.bot_send("proj", "回答")
        self.assertTrue(view()["unread"])
        self.assertEqual(self.ada.json("POST", "/c/read", {"conversation": self.cid}), (200, {}))
        self.assertFalse(view()["unread"])
        self.assertEqual(self.ada.json("POST", "/c/read", {"conversation": self.cid}), (200, {}))
        self.assertEqual(self.code(self.ada.json("POST", "/c/read", {"conversation": 999})), (404, "NOT_FOUND"))
        self.assertEqual(self.code(self.ada.json("POST", "/c/read", {})), (400, "BAD_REQUEST"))

    def test_busy_follows_the_bots_marks(self) -> None:
        def busy() -> bool:
            return self.ada.json("GET", "/c/conversations")[1]["conversations"][0]["busy"]

        mine = self.ada.send(self.cid, "干活")[1]["id"]
        other = self.ada.new("/srv/shared")
        self.assertFalse(busy())
        self.app.chat.bot_react(mine, "hourglass", remove=False)
        views = {c["id"]: c["busy"] for c in self.ada.json("GET", "/c/conversations")[1]["conversations"]}
        self.assertEqual(views, {self.cid: True, other["id"]: False})
        self.app.chat.bot_react(mine, "hourglass", remove=True)
        self.app.chat.bot_react(mine, "eyes", remove=False)
        self.assertEqual(self.ada.messages(self.cid)[-1]["reactions"], ["eyes"])
        self.app.chat.bot_react(mine, "eyes", remove=True)
        self.app.chat.bot_react(mine, "check", remove=False)
        views = {c["id"]: c["busy"] for c in self.ada.json("GET", "/c/conversations")[1]["conversations"]}
        self.assertEqual(views, {self.cid: False, other["id"]: False})
        self.app.chat.bot_react(mine, "hourglass", remove=False)
        self.assertFalse({c["id"]: c["busy"] for c in self.ada.json("GET", "/c/conversations")[1]["conversations"]}[self.cid])

    def test_the_bots_files_follow_the_conversation(self) -> None:
        temp, handle = self.app.uploads.temp_file()
        with handle:
            handle.write(b"<svg onload=alert(1)>")
        stored = self.app.uploads.adopt(temp, "chart.svg", BOT_USER_ID)
        self.assertEqual(self.ada.request("GET", stored.url)[0], 404)
        self.app.chat.bot_send("proj", f"[chart.svg]({stored.url})")
        status, headers, body = self.ada.request("GET", stored.url)
        self.assertEqual((status, body), (200, b"<svg onload=alert(1)>"))
        self.assertEqual(headers["content-type"], "application/octet-stream")
        self.assertTrue(headers["content-disposition"].startswith("attachment"))
        self.assertEqual(self.ada.messages(self.cid)[-1]["uploads"], [stored.view()])
        self.assertEqual(self.ben.request("GET", stored.url)[0], 404)
        temp, handle = self.app.uploads.temp_file()
        with handle:
            handle.write(b"later")
        later = self.app.uploads.adopt(temp, "later.txt", BOT_USER_ID)
        card = self.app.chat.bot_send("proj", CARD)
        self.app.chat.bot_edit(card, CARD + f"\n[later.txt]({later.url})")
        self.assertEqual(self.ada.request("GET", later.url)[0], 200)
        self.assertEqual(self.ada.messages(self.cid)[-1]["uploads"], [later.view()])


class LinkRouteTests(Base):

    def setUp(self) -> None:
        super().setUp()
        self.cid = self.ada.new("/srv/work/ada/proj", title="项目甲")["id"]

    def answering(self, data: dict) -> LinkBot:
        return LinkBot(self.app, lambda op, args: {"ok": True, "data": json.loads(json.dumps(data))})

    def test_an_empty_command_list_says_why(self) -> None:
        for told, why in (({"commands": [], "source": "none"}, "not_reported"),
                          ({"commands": [], "source": "table"}, "none_to_offer"),
                          ({"commands": [], "source": "cli"}, "none_to_offer"),
                          ({"commands": []}, "not_reported"),
                          ({"commands": [], "source": "a later version's"}, "not_reported"),
                          ({"commands": "none", "source": "cli"}, "none_to_offer"),
                          ({"commands": [{"name": "init", "description": "", "hint": ""}], "source": "cli"}, None)):
            with self.answering(told):
                status, data = self.ada.json("GET", f"/c/commands?conversation={self.cid}")
                self.assertEqual((status, data), (200, {**told, "empty": why}))

    def test_commands_info_and_history_turn_the_conversation_into_its_topic(self) -> None:
        commands = {"commands": [{"name": "compact", "description": "压缩上下文", "hint": "[说明]"}], "source": "cli"}
        with self.answering(commands) as bot:
            self.assertEqual(self.ada.json("GET", f"/c/commands?conversation={self.cid}"), (200, {**commands, "empty": None}))
            self.assertEqual(bot.asked, [("commands.list", {"topic": "项目甲"})])
        info = {"bound": True, "backend": "claude", "session_id": SESSION, "cwd": "/srv/work/ada/proj", "model": None,
                "effort": None, "permission": "default", "keepalive": False, "context": {"used": 1200, "limit": 200000},
                "account": None, "state": "idle", "queued": 0, "a_field_of_a_later_version": [1, 2]}
        with self.answering(info) as bot:
            self.assertEqual(self.ada.json("GET", f"/c/info?conversation={self.cid}"), (200, info))
            self.assertEqual(bot.asked, [("session.info", {"topic": "项目甲"})])
        his = self.ben.new("/srv/work/ben")["id"]
        with self.answering({**info, "account": "the-label-the-owner-gave"}):
            self.assertEqual(self.ada.json("GET", f"/c/info?conversation={self.cid}")[1]["account"], "the-label-the-owner-gave")
            status, told = self.ben.json("GET", f"/c/info?conversation={his}")
            self.assertEqual((status, told), (200, {key: value for key, value in info.items() if key != "account"}))
        turns = {"turns": [{"ts": 1797900000.5, "user": "你好", "answer": "你好！"}], "before": "cursor-7"}
        with self.answering(turns) as bot:
            self.assertEqual(self.ada.json("GET", f"/c/history?conversation={self.cid}"), (200, turns))
            self.assertEqual(self.ada.json("GET", f"/c/history?conversation={self.cid}&before=cursor-7&limit=5"), (200, turns))
            self.assertEqual(bot.asked, [("history.read", {"topic": "项目甲", "before": None, "limit": 20}),
                                         ("history.read", {"topic": "项目甲", "before": "cursor-7", "limit": 5})])
            for query in ("limit=0", "limit=101", "limit=x", "before=" + "c" * 501):
                self.assertEqual(self.code(self.ada.json("GET", f"/c/history?conversation={self.cid}&{query}")),
                                 (400, "BAD_REQUEST"), query)
            for path in ("/c/commands", "/c/info", "/c/history"):
                self.assertEqual(self.code(self.ada.json("GET", path)), (400, "BAD_REQUEST"), path)
                self.assertEqual(self.code(self.ada.json("GET", path + "?conversation=999")), (404, "NOT_FOUND"), path)
            self.assertEqual(len(bot.asked), 2)

    def test_every_route_asks_for_its_person(self) -> None:
        his = self.ben.new("/srv/work/ben")["id"]
        asked = []

        def full(op, args, *more, **named):
            asked.append((op, named.get("who")))
            raise LinkError("TOO_MANY")

        with mock.patch.object(self.app.link, "ask", side_effect=full):
            for path in (f"/c/commands?conversation={self.cid}", f"/c/info?conversation={self.cid}",
                         f"/c/history?conversation={self.cid}", "/c/sessions", "/c/choices", "/c/usage"):
                self.assertEqual(self.code(self.ada.json("GET", path)), (429, "TOO_MANY"), path)
            self.assertEqual(self.code(self.ada.json("POST", "/c/retry", {"conversation": self.cid})), (429, "TOO_MANY"))
            for path in (f"/c/info?conversation={his}", "/c/choices"):
                self.assertEqual(self.code(self.ben.json("GET", path)), (429, "TOO_MANY"), path)
        mine, theirs = self.app.store.person_by_auth(1)["id"], self.app.store.person_by_auth(2)["id"]
        self.assertEqual(asked, [("commands.list", mine), ("session.info", mine), ("history.read", mine),
                                 ("sessions.list", mine), ("choices", mine), ("usage.read", mine), ("session.info", mine),
                                 ("session.info", theirs), ("choices", theirs)])

    def test_sessions_is_the_owners_and_says_which_are_conversations_of_theirs(self) -> None:
        self.ben.new("/srv/work/ben", title="Ben 的")
        listed = {"sessions": [
            {"backend": "claude", "session_id": SESSION, "title": "登录", "cwd": "/srv/work/ada/proj", "last_ts": 1797900000.0,
             "topic": "项目甲"},
            {"backend": "codex", "session_id": SESSION[::-1], "title": "终端里的", "cwd": "/srv/elsewhere", "last_ts": 1797800000.0,
             "topic": None},
            {"backend": "claude", "session_id": "x", "title": "别人的", "cwd": "/srv/work/ben", "last_ts": 1.0, "topic": "Ben 的"},
            "a shape of a later version"], "has_more": False}
        with self.answering(listed) as bot:
            status, data = self.ada.json("GET", "/c/sessions")
            self.assertEqual(status, 200, data)
            self.assertEqual([s["conversation"] for s in data["sessions"][:3]], [self.cid, None, None])
            self.assertEqual(data["sessions"][3], "a shape of a later version")
            self.assertEqual(data["has_more"], False)
            self.assertEqual(self.ada.json("GET", "/c/sessions?backend=codex&q=%E7%99%BB%E5%BD%95&offset=30&limit=10")[0], 200)
            self.assertEqual(bot.asked, [("sessions.list", {"backend": None, "query": "", "limit": 30, "offset": 0}),
                                         ("sessions.list", {"backend": "codex", "query": "登录", "limit": 10, "offset": 30})])
            for query in ("backend=gpt", "q=" + "x" * 201, "offset=x", "limit=0", "limit=101"):
                self.assertEqual(self.code(self.ada.json("GET", "/c/sessions?" + query)), (400, "BAD_REQUEST"), query)
            self.assertEqual(self.code(self.ben.json("GET", "/c/sessions")), (403, "FORBIDDEN"))
            self.assertEqual(len(bot.asked), 2)

    def test_choices_offers_only_directories_the_person_may_use(self) -> None:
        offered = {"backends": [{"id": "claude", "models": [{"id": "opus-5.5", "label": "Opus 5.5", "efforts": ["high"]}]}],
                   "workspace_roots": ["/srv/work", "/srv/shared", "/srv/other"],
                   "recent_dirs": ["/srv/work/ada/proj", "/srv/work/ben/secret", "/srv/shared/x", "/srv/other/y", 5]}
        with self.answering(offered):
            status, hers = self.ada.json("GET", "/c/choices")
            self.assertEqual(status, 200, hers)
            self.assertEqual(hers["backends"], offered["backends"])
            self.assertEqual(hers["workspace_roots"], ["/srv/shared", "/srv/work/ada"])
            self.assertEqual(hers["recent_dirs"], ["/srv/work/ada/proj", "/srv/shared/x"])
            his = self.ben.json("GET", "/c/choices")[1]
            self.assertEqual((his["workspace_roots"], his["recent_dirs"]), (["/srv/work/ben"], ["/srv/work/ben/secret"]))
        with self.answering({"backends": [], "workspace_roots": "nonsense"}):
            self.assertEqual(self.ada.json("GET", "/c/choices")[1], {"backends": [], "workspace_roots": [], "recent_dirs": []})

    def test_usage_is_the_owners_and_is_the_bots_text_as_it_reads_it_now(self) -> None:
        read = {"text": "**用量**\n\n- 账号 `b`：5 小时 31%、7 天 55%", "at": 1797900000.5, "pending": False}
        with self.answering(read) as bot:
            self.assertEqual(self.ada.json("GET", "/c/usage"), (200, read))
            self.assertEqual(bot.asked, [("usage.read", {})])
            self.assertEqual(self.code(self.ben.json("GET", "/c/usage")), (403, "FORBIDDEN"))
            self.assertEqual(len(bot.asked), 1)
        for answer, shown in (({"text": "旧的", "at": 5, "pending": True, "accounts": ["b"]}, {"text": "旧的", "at": 5, "pending": True}),
                              ({"text": None, "at": "now", "pending": "yes"}, {"text": "", "at": None, "pending": False}),
                              ({}, {"text": "", "at": None, "pending": False}),
                              ({"text": ["x"], "at": True}, {"text": "", "at": None, "pending": False})):
            with self.answering(answer):
                self.assertEqual(self.ada.json("GET", "/c/usage"), (200, shown), answer)
        with LinkBot(self.app, lambda op, args: {"ok": False, "code": "UNAVAILABLE", "msg": "this Bot cannot read its usage"}):
            self.assertEqual(self.ada.json("GET", "/c/usage"), (502, {"error": "this Bot cannot read its usage", "code": "BOT_ERROR"}))

    def test_the_bot_away_silent_or_refusing(self) -> None:
        paths = (f"/c/commands?conversation={self.cid}", f"/c/info?conversation={self.cid}",
                 f"/c/history?conversation={self.cid}", "/c/sessions", "/c/choices", "/c/usage")
        for path in paths:
            status, data = self.ada.json("GET", path)
            self.assertEqual((status, data["code"]), (502, "BOT_AWAY"), path)
        self.app.link.ask = functools.partial(self.app.link.ask, timeout=0.15)
        with LinkBot(self.app, lambda op, args: None):
            started = time.monotonic()
            status, data = self.ada.json("GET", "/c/choices")
            self.assertEqual((status, data), (502, {"error": "Bot 没有及时回答，可以再试一次", "code": "BOT_TIMEOUT"}))
            self.assertLess(time.monotonic() - started, 5)
        with LinkBot(self.app, lambda op, args: {"ok": False, "code": "UNKNOWN_OP", "msg": "这个版本的 Bot 不认识这个请求"}):
            self.assertEqual(self.ada.json("GET", "/c/choices"),
                             (502, {"error": "这个版本的 Bot 不认识这个请求", "code": "BOT_ERROR"}))
        for answer in ({"ok": False}, {"ok": True, "data": ["not", "an", "object"]}, {"ok": True}, {"ok": "yes", "data": {}}):
            with LinkBot(self.app, lambda op, args, answer=answer: answer):
                status, data = self.ada.json("GET", "/c/choices")
                self.assertEqual((status, data["code"]), (502, "BOT_ERROR"), answer)
        with LinkBot(self.app, lambda op, args: {"ok": True, "data": {"turns": [{"user": "a\ud83d", "answer": "b"}]}}):
            self.assertEqual(self.ada.json("GET", f"/c/history?conversation={self.cid}"),
                             (200, {"turns": [{"user": "a?", "answer": "b"}]}))


class StaticAndAuthTests(Base):
    def setUp(self) -> None:
        super().setUp()
        static = self.instance.static
        (static / "js").mkdir()
        (static / "index.html").write_text("<!doctype html><title>t</title>")
        (static / "js" / "app.js").write_text("export {};")
        (static / "sw.js").write_text("// sw")
        (static / "manifest.webmanifest").write_text("{}")
        (static / ".secret").write_text("no")
        (self.instance.root / "outside.txt").write_text("no")
        (static / "out.txt").symlink_to(self.instance.root / "outside.txt")
        self.anon = Phone(self.instance.phone_port)

    def test_only_the_pages_own_kinds_of_file_are_handed_out(self) -> None:
        static = self.instance.static
        for name in ("notes.md", "js/app.js.map", "dump.sqlite3", "README", "data.bin", "LICENSE-x.txt", "font.woff2",
                     "table.bcmap"):
            (static / name).write_text("x")
        for name, status in (("notes.md", 404), ("js/app.js.map", 404), ("dump.sqlite3", 404), ("README", 404),
                             ("data.bin", 404), ("LICENSE-x.txt", 200), ("font.woff2", 200), ("js/app.js", 200),
                             ("table.bcmap", 200)):
            self.assertEqual(self.anon.request("GET", f"/static/{name}")[0], status, name)
        from zcb_console.server import STATIC_TYPES
        real = self.instance.config.static_dir
        other = sorted(str(path.relative_to(real)) for path in real.rglob("*")
                       if path.is_file() and path.suffix.lower() not in STATIC_TYPES)
        self.assertEqual(other, ["vendor/VENDORED.md"])
        self.assertNotIn(".md", STATIC_TYPES)
        self.assertNotIn(".map", STATIC_TYPES)

    def test_what_an_upload_is_shown_as_is_a_decision(self) -> None:
        from zcb_console.uploads import INLINE_TYPES, UPLOAD_HEADERS, content_type_for
        self.assertEqual(set(INLINE_TYPES), {".png", ".jpg", ".jpeg", ".gif", ".webp",
                                             ".webm", ".m4a", ".ogg", ".mp3", ".wav", ".aac"})
        self.assertTrue(all(kind.startswith(("image/", "audio/")) and "svg" not in kind for kind in INLINE_TYPES.values()))
        for name in ("a.svg", "a.html", "a.htm", "a.xhtml", "a.pdf", "a.mp4", "a.js", "a.xml", "a.png.html", "a"):
            self.assertEqual(content_type_for(name), ("application/octet-stream", False), name)
        headers = dict(UPLOAD_HEADERS)
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertTrue(headers["Content-Security-Policy"].startswith("sandbox;"))

    def test_the_page_and_its_files_need_no_session(self) -> None:
        status, headers, body = self.anon.request("GET", "/")
        self.assertEqual((status, body[:9], headers["content-type"]), (200, b"<!doctype", "text/html; charset=utf-8"))
        status, headers, _ = self.anon.request("GET", "/static/js/app.js")
        self.assertEqual((status, headers["content-type"], headers["cache-control"]),
                         (200, "text/javascript; charset=utf-8", "no-cache"))
        self.assertEqual(self.anon.request("GET", "/sw.js")[0], 200)
        self.assertEqual(self.anon.request("GET", "/manifest.webmanifest")[1]["content-type"], "application/manifest+json")

    def test_traversal_dot_files_and_links_out_are_refused(self) -> None:
        for path in ("/static/.secret", "/static/../outside.txt", "/static/%2e%2e/outside.txt", "/static/..%2foutside.txt",
                     "/static/js/../../outside.txt", "/index.html", "/static/js/", "/static//etc/passwd", "/config.json",
                     "/static/out.txt", "/static/js%5c..%5c..%5coutside.txt", "/static/%00", "/static/js/app.js/",
                     "/console.sqlite3", "/keyfile", "/static/../../instance/keyfile"):
            status, _, body = self.anon.request("GET", path)
            self.assertEqual(status, 404, path)
            self.assertEqual(json.loads(body)["code"], "NOT_FOUND", path)

    def test_everything_under_auth_is_the_login_modules(self) -> None:
        status, headers, body = self.anon.request("GET", "/auth/")
        self.assertEqual((status, body.decode()), (200, "<p>登录页</p>"))
        status, _, _ = self.anon.request("POST", "/auth/enroll?x=1&x=2", raw=b'{"token": "t", "code": "000000"}', xzcb=False,
                                         headers={"Origin": "https://elsewhere.example.test", "X-Real-IP": "198.51.100.7"})
        self.assertEqual(status, 200)
        self.assertEqual(self.anon.request("DELETE", "/auth")[0], 200)
        self.assertEqual(self.auth.handled, [
            {"method": "GET", "path": "/auth/", "query": {}, "body": b"", "peer": "127.0.0.1"},
            {"method": "POST", "path": "/auth/enroll", "query": {"x": "2"}, "body": b'{"token": "t", "code": "000000"}',
             "peer": "198.51.100.7"},
            {"method": "DELETE", "path": "/auth", "query": {}, "body": b"", "peer": "127.0.0.1"}])
        self.assertEqual(self.anon.request("GET", "/authx")[0], 404)
        self.assertEqual(self.anon.request("GET", "/c/auth/")[0], 404)

    def test_a_body_longer_than_the_modules_limit_is_413(self) -> None:
        status, _, body = self.anon.request("POST", "/auth/verify", raw=b"x" * (self.auth.MAX_BODY + 1))
        self.assertEqual((status, json.loads(body)["code"]), (413, "TOO_LARGE"))
        self.assertEqual(self.anon.request("POST", "/auth/verify", raw=b"x" * self.auth.MAX_BODY)[0], 200)
        self.assertEqual(len(self.auth.handled), 1)

    def test_the_modules_answer_goes_out_as_it_is(self) -> None:
        self.auth.answer.status = 403
        self.auth.answer.headers = {"Content-Type": "application/json", "Set-Cookie": "zcba=; Max-Age=0",
                                    "Content-Security-Policy": "default-src 'none'", "Content-Length": "999",
                                    "X-Broken": "a\r\nSet-Cookie: planted=1"}
        self.auth.answer.body = '{"code": "REVERIFY"}'
        status, headers, body = self.anon.request("POST", "/auth/link", {})
        self.assertEqual((status, body), (403, b'{"code": "REVERIFY"}'))
        self.assertEqual((headers["content-type"], headers["set-cookie"], headers["content-security-policy"],
                          headers["content-length"]), ("application/json", "zcba=; Max-Age=0", "default-src 'none'", "20"))
        self.assertNotIn("x-broken", headers)


if __name__ == "__main__":
    unittest.main()
