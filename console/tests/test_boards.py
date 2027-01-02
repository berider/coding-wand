
from __future__ import annotations

import json
import unittest
import uuid

from tests.helpers import BotQueue, EventStream, Instance, LinkBot
from tests.test_bot_api import MISSING, Base as BotBase
from tests.test_machines import BotClient, TwoMachinesBase
from tests.test_notices import CARD as PROGRESS
from zcb_console import bot_api, texts
from zcb_console.chat import MAX_BOARD_CHARS, BOARD_POSTS_PER_MINUTE, worker_card
from zcb_console.store import sha256_hex

ASK = "**❓ Claude Code · 待你处理**\n\n1. ❓ 用哪一个？"
WORKER = "**🧰 worker 7 · 来自「proj」 · 已完成**"


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.instance = Instance()
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.store = self.app.store
        self.ben = self.instance.person("Ben", 2)
        self.ada = self.instance.person("Ada", 1, role="owner")
        self.cy = self.instance.person("Cy", 3, role="owner")
        for phone in (self.ben, self.ada, self.cy):
            self.assertEqual(phone.json("GET", "/c/me")[0], 200)

    def board(self, title: str, phone=None) -> dict:
        status, data = (phone or self.ada).json("POST", "/c/board/new", {"title": title})
        self.assertEqual(status, 200, data)
        return data["conversation"]

    def listed(self, phone, archived: bool = False) -> list[dict]:
        return phone.json("GET", "/c/conversations" + ("?archived=1" if archived else ""))[1]["conversations"]


class PageTests(Base):
    def test_the_owner_makes_one_and_reads_what_was_posted(self) -> None:
        stream, bens = EventStream(self.ada), EventStream(self.ben)
        self.addCleanup(stream.close)
        self.addCleanup(bens.close)
        self.assertEqual((stream.line(), bens.line()), (b": connected\n", b": connected\n"))
        bot = BotQueue(self.app)
        view = self.board("  构建   进度 ")
        self.assertEqual({key: view[key] for key in ("title", "backend", "cwd", "machine", "board", "busy", "unread",
                                                     "archived", "asks_open", "pinned", "worker")},
                         {"title": "构建 进度", "backend": None, "cwd": None, "machine": 0, "board": True, "busy": False,
                          "unread": False, "archived": False, "asks_open": 0, "pinned": False, "worker": None})
        self.assertEqual(stream.until("conversation"), view)
        first = self.app.chat.board_send("构建 进度", "**「proj」**\n\n好了", 1)
        told = stream.until("message")
        self.assertEqual({key: told[key] for key in ("id", "conversation", "from", "kind", "content")},
                         {"id": first, "conversation": view["id"], "from": "bot", "kind": "board",
                          "content": "【本机】 **「proj」**\n\n好了"})
        self.assertTrue(stream.until("conversation")["unread"])
        self.assertEqual(self.ada.messages(view["id"]), [told])
        self.assertEqual(self.ada.json("POST", "/c/read", {"conversation": view["id"]}), (200, {}))
        (now,) = self.listed(self.ada)
        self.assertEqual((now["board"], now["unread"]), (True, False))
        self.assertNotIn("board", self.ada.new("/srv/work/ada", title="proj"))
        self.assertEqual([line[1] for line in bot.lines()], ["/bot new claude /srv/work/ada"])
        self.assertEqual([m["id"] for m in self.ada.json("GET", "/c/me")[1]["machines"]], [1])
        self.assertEqual(self.listed(self.ben), [])
        self.assertEqual(self.ben.json("GET", "/c/search?q=proj")[1]["hits"], [])
        cid = view["id"]
        for method, path, body in (("GET", f"/c/messages?conversation={cid}", None),
                                   ("GET", f"/c/search?q=x&conversation={cid}", None),
                                   ("POST", "/c/rename", {"conversation": cid, "title": "x"}),
                                   ("POST", "/c/archive", {"conversation": cid, "archived": True}),
                                   ("POST", "/c/pin", {"conversation": cid, "pinned": True}),
                                   ("POST", "/c/read", {"conversation": cid})):
            for phone in (self.ben, self.cy):
                self.assertEqual(phone.json(method, path, body)[0], 404, path)
        his = self.ben.new("/srv/work/ben", title="他的")
        name, data = next(event for event in iter(bens.next, None) if event[0] in ("conversation", "message"))
        self.assertEqual((name, data["id"]), ("conversation", his["id"]))

    def test_only_an_owner_makes_one(self) -> None:
        self.assertEqual(self.ben.json("POST", "/c/board/new", {"title": "甲"})[1]["code"], "FORBIDDEN")
        for title in (None, "", "  ", 7, "x" * 61, "a\u0007b", "🧰 甲"):
            status, data = self.ada.json("POST", "/c/board/new", {"title": title})
            self.assertEqual((status, data["code"]), (400, "BAD_REQUEST"), title)
        self.assertEqual(self.listed(self.ada), [])
        self.board("甲")
        self.assertEqual(self.instance.auth.audits[-1][1:3], ("board", "conversation=1"))

    def test_a_title_is_one_conversations(self) -> None:
        talk = self.ada.new("/srv/work/ada", title="Proj")
        board = self.board("Build")

        def refused(phone, path: str, body: dict) -> None:
            status, data = phone.json("POST", path, body)
            self.assertEqual((status, data["code"], data["error"]), (400, "BAD_REQUEST", texts.TITLE_TAKEN), (path, body))

        refused(self.ada, "/c/board/new", {"title": "pROJ"})
        refused(self.ada, "/c/board/new", {"title": "BUILD"})
        refused(self.ada, "/c/rename", {"conversation": board["id"], "title": "proj"})
        refused(self.ada, "/c/rename", {"conversation": talk["id"], "title": "build"})
        refused(self.cy, "/c/board/new", {"title": "build"})
        his = self.board("Other", self.cy)
        refused(self.cy, "/c/rename", {"conversation": his["id"], "title": "build"})
        self.ada.json("POST", "/c/archive", {"conversation": board["id"], "archived": True})
        second = self.board("build", self.cy)
        refused(self.ada, "/c/archive", {"conversation": board["id"], "archived": False})
        self.assertEqual([r["id"] for r in self.store.boards("BUILD")], [second["id"]])
        self.assertEqual(self.cy.new("/srv/work/cy", title="proj")["title"], "proj")

    def test_a_rename_is_the_title_only(self) -> None:
        board = self.board("甲")
        first = self.app.chat.board_send("甲", "一", 1)
        bot = BotQueue(self.app)
        status, data = self.ada.json("POST", "/c/rename", {"conversation": board["id"], "title": "乙"})
        self.assertEqual((status, data["conversation"]["title"], data["conversation"]["board"]), (200, "乙", True))
        self.assertEqual([m["id"] for m in self.ada.messages(board["id"])], [first])
        self.assertEqual(bot.lines(), [])
        self.assertEqual([(r["title"], r["max_id"]) for r in self.store.boards()], [("乙", first)])
        self.app.chat.board_send("乙", "二", 1)
        self.assertEqual([m["content"] for m in self.ada.messages(board["id"])], ["【本机】 一", "【本机】 二"])
        other = self.board("甲")
        self.app.chat.board_send("甲", "三", 1)
        self.assertEqual((len(self.ada.messages(board["id"])), len(self.ada.messages(other["id"]))), (2, 1))

    def test_archive_pin_and_search(self) -> None:
        board = self.board("甲")
        sent = self.app.chat.board_send("甲", "找得到的字", 1)
        self.assertTrue(self.ada.json("POST", "/c/pin", {"conversation": board["id"], "pinned": True})[1]["conversation"]["pinned"])
        for path in ("/c/search?q=得到", f"/c/search?q=得到&conversation={board['id']}"):
            (hit,) = self.ada.json("GET", path.replace("得到", "%E5%BE%97%E5%88%B0"))[1]["hits"]
            self.assertEqual((hit["conversation"], hit["title"], hit["message"], hit["from"]), (board["id"], "甲", sent, "bot"))
        view = self.ada.json("POST", "/c/archive", {"conversation": board["id"], "archived": True})[1]["conversation"]
        self.assertEqual((view["archived"], view["board"]), (True, True))
        self.assertEqual((self.listed(self.ada), [c["id"] for c in self.listed(self.ada, archived=True)]), ([], [board["id"]]))
        self.assertEqual(self.store.boards(), [])
        with self.assertRaisesRegex(Exception, "No such board"):
            self.app.chat.board_send("甲", "还在吗", 1)
        self.assertEqual(self.ada.json("POST", "/c/archive", {"conversation": board["id"], "archived": False})[0], 200)
        self.app.chat.board_send("甲", "回来了", 1)

    def test_what_a_board_cannot_do_is_refused(self) -> None:
        cid = self.board("甲")["id"]
        bot = BotQueue(self.app)
        audits = len(self.instance.auth.audits)
        self.instance.auth.sessions[self.ada.cookie].fresh = True
        with LinkBot(self.app, lambda op, args: {"ok": True, "data": {"bound": True, "session_id": "x"}}) as link:
            for method, path, body in (
                    ("POST", "/c/send", {"conversation": cid, "content": "收到"}),
                    ("POST", "/c/send", {"conversation": cid, "content": "/bot status"}),
                    ("POST", "/c/action", {"conversation": cid, "action": "status"}),
                    ("POST", "/c/action", {"conversation": cid, "action": "restart"}),
                    ("POST", "/c/stop", {"conversation": cid}), ("POST", "/c/retry", {"conversation": cid}),
                    ("POST", "/c/fork", {"conversation": cid}), ("GET", f"/c/info?conversation={cid}", None),
                    ("GET", f"/c/commands?conversation={cid}", None), ("GET", f"/c/history?conversation={cid}", None)):
                status, data = self.ada.json(method, path, body)
                self.assertEqual((status, data["code"], data["error"]), (409, "BOARD", texts.BOARD), path)
            self.assertEqual(link.asked, [])
        self.assertEqual((bot.lines(), self.ada.messages(cid), len(self.instance.auth.audits)), ([], [], audits))
        self.assertEqual(self.ada.json("GET", f"/c/buttons?conversation={cid}"), (200, {"builtin": [], "custom": []}))

    def test_no_text_in_a_board_is_a_card(self) -> None:
        board = self.board("甲")
        self.ada.new("/srv/work/ada", title="proj")
        self.assertIsNotNone(worker_card(WORKER))
        for text in (WORKER, PROGRESS, ASK, "/bot stop"):
            self.app.chat.board_send("甲", text, 1)
        for shown, text in zip(self.ada.messages(board["id"]), (WORKER, PROGRESS, ASK, "/bot stop"), strict=True):
            self.assertEqual((shown["kind"], shown["content"], "card" in shown), ("board", "【本机】 " + text, False))
        view = next(c for c in self.listed(self.ada) if c["id"] == board["id"])
        self.assertEqual((view["asks_open"], view["worker"], view["busy"]), (0, None, False))
        now = self.app.chat.clock()
        self.app.chat.clock = lambda: now + 400 * 86400
        self.assertEqual(self.app.chat.retire_workers(), ([], []))

    def test_somebody_who_is_no_owner_any_more(self) -> None:
        board = self.board("甲")
        self.app.chat.board_send("甲", "一", 1)
        self.instance.auth.sessions[self.ada.cookie].role = "member"
        self.assertEqual(self.ada.json("GET", "/c/me")[0], 200)
        self.assertEqual(self.store.boards(), [])
        with self.assertRaisesRegex(Exception, "No such board"):
            self.app.chat.board_send("甲", "二", 1)
        self.assertEqual(len(self.ada.messages(board["id"])), 1)
        self.board("甲", self.cy)


BOARDS = {"operator": "channel", "operand": 2}


def topic(name: str) -> dict:
    return {"operator": "topic", "operand": name}


class BotTests(TwoMachinesBase):

    def setUp(self) -> None:
        super().setUp()
        third = self.store.add_machine("旧的", lambda n: f"console-bot-{n}@console.example.test", sha256_hex("3" * 48), "posix")
        self.three = BotClient(self.instance.bot_port, third["email"], "3" * 48)
        status, data = self.ada_phone.json("POST", "/c/board/new", {"title": "Build 进度"})
        self.assertEqual(status, 200, data)
        self.board = data["conversation"]["id"]

    def post(self, client: BotClient, content: str, board: str = "Build 进度", **extra) -> tuple[int, dict]:
        return client.call("POST", "/api/v1/messages", {"type": "stream", "to": 2, "topic": board, "content": content, **extra})

    def posted(self, client: BotClient, content: str, board: str = "Build 进度") -> int:
        status, data = self.post(client, content, board)
        self.assertEqual(status, 200, data)
        return data["id"]

    def test_each_reads_what_the_others_posted_in_the_servers_shape(self) -> None:
        status, data = self.two.call("GET", "/api/v1/users/me/2/topics")
        self.assertEqual((status, data["topics"]), (200, [{"name": "Build 进度", "max_id": 0, "id": self.board}]))
        first = self.posted(self.one, "**「proj」**\n\n一")
        second = self.posted(self.three, "三")
        self.store.remove_machine(3)
        third = self.posted(self.two, "二", " build  进度 ")
        self.assertEqual(self.two.call("GET", "/api/v1/users/me/2/topics")[1]["topics"],
                         [{"name": "Build 进度", "max_id": third, "id": self.board}])
        for client in (self.one, self.two):
            got = client.messages([BOARDS, topic("BUILD 进度")])
            self.assertEqual([(m["id"], m["sender_id"], m["sender_full_name"], m["content"]) for m in got],
                             [(first, 1, "本机", "**「proj」**\n\n一"), (second, 3, "旧的", "三"), (third, 2, "家里", "二")])
            self.assertEqual({(m["type"], m["stream_id"], m["display_recipient"], m["subject"]) for m in got},
                             {("stream", 2, "boards", "Build 进度")})
        for narrow in ([["stream", 2], ["topic", "Build 进度"]],
                       [topic("Build 进度"), {"operator": "stream", "operand": "boards"}]):
            status, data = self.one.call("GET", "/api/v1/messages", {"anchor": first, "include_anchor": False, "num_before": 0,
                                                                     "num_after": 1, "narrow": narrow})
            self.assertEqual((status, [m["id"] for m in data["messages"]], data["found_newest"]), (200, [second], False))
        self.ada_phone.json("POST", "/c/rename", {"conversation": self.board, "title": "乙"})
        self.assertEqual({m["subject"] for m in self.one.messages([BOARDS, topic("乙")])}, {"乙"})
        self.assertEqual(self.one.messages([BOARDS, topic("Build 进度")]), [])
        self.assertEqual(self.post(self.one, "x")[1]["code"], "BOARD_DOES_NOT_EXIST")
        self.ada_phone.json("POST", "/c/archive", {"conversation": self.board, "archived": True})
        self.assertEqual(self.one.messages([BOARDS, topic("乙")]), [])
        self.assertEqual(self.one.call("GET", "/api/v1/users/me/2/topics")[1]["topics"], [])
        status, data = self.post(self.one, "x", "乙")
        self.assertEqual((status, data["code"]), (400, "BOARD_DOES_NOT_EXIST"))

    def test_a_post_is_plain_text_and_starts_nothing(self) -> None:
        queues = [(client, client.call("POST", "/api/v1/register", {})[1]) for client in (self.one, self.two, self.three)]
        for client in (self.one, self.two, self.three):
            for text in (PROGRESS, ASK, WORKER, "/bot new claude /srv/work/ada", "@**all** 开始吧"):
                message = self.posted(client, text)
                row = self.store.message(message)
                self.assertEqual((row["kind"], row["machine_id"], row["conversation_id"], row["content"], row["away"]),
                                 ("board", 0, self.board, text, 0))
        for client, queue in queues:
            status, data = client.call("GET", "/api/v1/events", {"queue_id": queue["queue_id"], "last_event_id": -1,
                                                                 "dont_block": True})
            self.assertEqual((status, [event["type"] for event in data["events"]]), (200, ["heartbeat"]))
            again = client.call("POST", "/api/v1/register", {})[1]
            self.assertEqual(again["max_message_id"], queue["max_message_id"])
        self.assertEqual({row["id"] for row in self.store.all("SELECT id FROM conversations")},
                         {self.c1["id"], self.c2["id"], self.board})
        stray = self.one.send("Build 进度", "走错了")
        self.assertNotIn(stray, [m["id"] for m in self.one.messages([BOARDS, topic("Build 进度")])])
        self.assertEqual(self.store.message(stray)["machine_id"], 1)

    def test_what_is_refused(self) -> None:
        self.assertEqual(self.post(self.one, "x", "没有这个")[1]["code"], "BOARD_DOES_NOT_EXIST")
        self.assertEqual(self.post(self.one, "x", "proj")[1]["code"], "BOARD_DOES_NOT_EXIST")
        self.assertEqual(self.post(self.one, " ")[0], 400)
        self.assertEqual(self.post(self.one, "x" * (MAX_BOARD_CHARS + 1))[0], 400)
        self.assertEqual(self.store.boards()[0]["max_id"], 0)
        self.posted(self.one, "x" * MAX_BOARD_CHARS)
        status, data = self.post(self.one, "带文件", files=[{"path": "/srv/work/ada/a.txt", "verb": "changed"}])
        self.assertEqual((status, self.store.message(data["id"])["files"]), (200, None))
        for narrow in ([BOARDS], [BOARDS, topic("proj"), ["sender_id", 1]], [BOARDS, ["id", 1]], [BOARDS, ["channel", 1]],
                       [BOARDS, topic("proj"), topic("proj")], [BOARDS, ["topic", 7]], [{**BOARDS, "negated": True}, topic("proj")],
                       [BOARDS, {**topic("proj"), "negated": True}], [["stream", "2"], ["has", "attachment"]],
                       [["channel", "boards"]], [BOARDS, "x"], [BOARDS, ["topic"]]):
            status, data = self.one.call("GET", "/api/v1/messages", {"num_before": 9, "narrow": narrow})
            self.assertEqual((status, data["code"]), (400, "BAD_NARROW"), narrow)
        self.assertEqual(self.one.call("GET", "/api/v1/users/me/1/topics")[0], 404)

    def test_a_machine_posts_thirty_a_minute_over_all_boards(self) -> None:
        self.ada_phone.json("POST", "/c/board/new", {"title": "乙"})
        for n in range(BOARD_POSTS_PER_MINUTE):
            self.posted(self.one, str(n), "乙" if n % 2 else "Build 进度")
        for board in ("乙", "Build 进度"):
            status, data = self.post(self.one, "再来", board)
            self.assertEqual((status, data["code"]), (429, "TOO_MANY"))
        self.posted(self.two, "另一台的")
        self.one.send("proj", "会话里的回答")
        self.assertEqual(len(self.one.messages([BOARDS, topic("乙")])), BOARD_POSTS_PER_MINUTE // 2)

    def test_no_route_of_any_key_leads_from_one_to_the_other(self) -> None:
        url = self.one.upload("一.txt", b"FILE-OF-ONE")
        in_board = self.posted(self.one, f"BOARDTEXT [一.txt]({url})")
        own = {self.one: self.one.send("proj", "TEXT-OF-ONE"), self.two: self.two.send(self.c2["topic"], "TEXT-OF-TWO")}
        text_of = {self.one: "TEXT-OF-ONE", self.two: "TEXT-OF-TWO"}
        self.store.remove_machine(3)
        read = {"anchor": "newest", "num_before": 100, "num_after": 0}
        narrow = [BOARDS, topic("Build 进度")]
        boundary = uuid.uuid4().hex
        requests = [
            ("GET", "/api/v1/server_settings", {}), ("GET", "/api/v1/users/me", {}),
            ("GET", "/api/v1/users/me/subscriptions", {}),
            ("GET", "/api/v1/users/me/2/topics", {}), ("GET", "/api/v1/zcb/tell/targets", {"topic": "proj"}),
            ("POST", "/api/v1/register", {}),
            ("GET", "/api/v1/events", {"queue_id": "x"}), ("DELETE", "/api/v1/events", {"queue_id": "x"}),
            ("GET", "/api/v1/messages", {**read, "narrow": []}),
            ("GET", "/api/v1/messages", {**read, "narrow": [["channel", 1]]}),
            ("GET", "/api/v1/messages", {**read, "narrow": [topic("Build 进度")]}),
            ("GET", "/api/v1/messages", {**read, "narrow": [["id", in_board]]}),
            ("GET", "/api/v1/messages", {**read, "narrow": [["sender_id", 1]]}),
            ("GET", "/api/v1/messages", {**read, "narrow": [["has", "attachment"]]}),
            ("GET", "/api/v1/messages", {**read, "anchor": in_board, "narrow": []}),
            ("GET", "/api/v1/messages", {**read, "narrow": [BOARDS, topic("proj")]}),
            ("GET", "/api/v1/messages", {**read, "narrow": [BOARDS, topic(self.c2["topic"])]}),
            ("GET", "/api/v1/messages", {**read, "anchor": own[self.one], "narrow": narrow}),
            ("GET", "/api/v1/messages", {**read, "narrow": narrow}),
            ("POST", "/api/v1/messages", {"to": 2, "topic": "proj", "content": "INTO"}),
            ("PATCH", f"/api/v1/messages/{in_board}", {"content": "CHANGED"}),
            ("POST", f"/api/v1/messages/{in_board}/reactions", {"emoji_name": "eyes"}),
            ("DELETE", f"/api/v1/messages/{in_board}/reactions", {"emoji_name": "eyes"}),
            ("POST", "/api/v1/user_uploads", {}), ("POST", "/api/v1/zcb/link/poll", {}),
            ("POST", "/api/v1/zcb/link/answer", {}),
            ("GET", url, {}),
        ]
        for method, pattern, _ in bot_api.ROUTES:
            self.assertTrue(any(method == m and pattern.fullmatch(path) for m, path, _ in requests), pattern.pattern)
        for client in (self.one, self.two, self.three):
            for method, path, params in requests:
                extra = {}
                if path.startswith("/api/v1/zcb/link/"):
                    extra = {"body": json.dumps({"wait": 0}).encode(), "headers": {"Content-Type": "application/json"}}
                elif path == "/api/v1/user_uploads":
                    extra = {"body": f"--{boundary}--\r\n".encode(),
                             "headers": {"Content-Type": f"multipart/form-data; boundary={boundary}"}}
                status, data = client.call(method, path, params, **extra)
                case = (client.email, method, path, params, status)
                if client is self.three:
                    self.assertEqual((status, data["code"]), (401, "INVALID_API_KEY"), case)
                    continue
                said = str(data)
                reads_board = params.get("narrow") == narrow
                self.assertEqual("BOARDTEXT" in said, reads_board, case)
                other = self.two if client is self.one else self.one
                self.assertNotIn(text_of[other], said, case)
                if reads_board:
                    self.assertNotIn(text_of[client], said, case)
                if path.startswith(f"/api/v1/messages/{in_board}"):
                    self.assertEqual((status, data["msg"]), (400, "Invalid message(s)"), case)
                if path == url:
                    self.assertEqual(status, 200 if client is self.one else 404, case)
                    self.assertEqual("FILE-OF-ONE" in said, client is self.one, case)
        kept = self.store.message(in_board)
        self.assertEqual((kept["content"].split()[0], kept["edited"]), ("BOARDTEXT", None))
        self.assertEqual(self.store.reactions(in_board), [])
        self.assertEqual(self.store.all("SELECT id FROM messages WHERE content = 'INTO'"), [])


@unittest.skipIf(MISSING, MISSING)
class TitleTests(Base):
    def test_no_board_begins_with_the_word_that_takes_a_session_out_of_one(self) -> None:
        board = self.board("接口")["id"]
        for title in ("leave", "Leave 接口", "  LEAVE\u3000接口"):
            self.assertEqual(self.ada.json("POST", "/c/board/new", {"title": title}),
                             (400, {"error": texts.BOARD_TITLE, "code": "BAD_REQUEST"}), title)
            self.assertEqual(self.ada.json("POST", "/c/rename", {"conversation": board, "title": title})[1]["error"], texts.BOARD_TITLE, title)
        self.board("leaves")
        self.ada.new("/srv/work/ada", title="leave 接口")


class PuttingInTests(Base):

    def row(self, phone, conversation: int) -> dict | None:
        status, data = phone.json("GET", f"/c/buttons?conversation={conversation}")
        self.assertEqual(status, 200)
        return next((row for row in data["builtin"] if row["name"] == "board"), None)

    def test_the_row_is_the_owners_and_there_only_with_a_board(self) -> None:
        bot = BotQueue(self.app)
        mine, bens = self.ada.new("/srv/work/ada", title="proj")["id"], self.ben.new("/srv/work/ben", title="proj")["id"]
        self.assertIsNone(self.row(self.ada, mine))
        board, other = self.board("接口")["id"], self.board("发布")["id"]
        self.assertEqual((lambda row: (row["args"], row["boards"]))(self.row(self.ada, mine)),
                         ("optional", [{"id": other, "title": "发布"}, {"id": board, "title": "接口"}]))
        self.assertIsNone(self.row(self.ben, bens))
        self.assertIsNone(self.row(self.ada, board))
        bot.lines()
        self.assertEqual(self.ada.json("POST", "/c/action", {"conversation": mine, "action": "board", "args": "leave 接口"})[0], 200)
        self.assertEqual([line[1] for line in bot.lines()], ["/bot board leave 接口"])
        self.assertEqual(self.ben.json("POST", "/c/action", {"conversation": bens, "action": "board", "args": "接口"})[0], 403)
        for typed in ("/board 接口", "/bot board 接口", "/BOARD leave 接口"):
            self.assertEqual(self.ben.json("POST", "/c/send", {"conversation": bens, "content": typed, "client_id": str(uuid.uuid4())})[0], 403, typed)
        self.assertEqual(bot.lines(), [])
        self.ada.json("POST", "/c/archive", {"conversation": board, "archived": True})
        self.assertEqual(self.row(self.ada, mine)["boards"], [{"id": other, "title": "发布"}])


class OlderBotTests(BotBase):
    def test_a_bot_that_never_asks_for_the_boards_sees_nothing_of_them(self) -> None:
        self.assertEqual(self.ada.json("POST", "/c/board/new", {"title": "甲"})[0], 200)
        self.app.chat.board_send("甲", "板上的话", 1)
        self.assertEqual(self.transport.private_stream_ids(), frozenset({1, 2}))
        asked = self.ada.new(str(self.work / "ada"), title="甲方")["id"]
        self.ada.send(asked, "问题")
        self.app.chat.board_send("甲", "又一句", 1)
        listening = frozenset({1}) & self.transport.private_stream_ids()
        backfill = [m["content"] for m in self.transport.messages_after(stream_ids=listening, anchor=0)]
        self.assertEqual(backfill, [f"/bot new claude {self.work / 'ada'}", "问题"])


if __name__ == "__main__":
    unittest.main()
