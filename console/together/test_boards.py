
from __future__ import annotations

import base64
import http.client
import json
import re
import threading
import time
from typing import Any, Callable
from unittest import mock
from urllib.parse import urlencode

from together.harness import Browser, PairCase
from together.pair import OtherMachine, Pair, free_port, reached

OFFERED = "`agent-board --help`"


def told(answer: str) -> str:
    return answer.partition("[agent-work: ")[2]


class TwoMachines(PairCase):
    BACKENDS = ("claude",)

    @classmethod
    def setUpClass(cls) -> None:
        cls.SERVICE_SETTINGS = {**PairCase.SERVICE_SETTINGS, "remote_bot_port": free_port()}
        super().setUpClass()
        cls.other = OtherMachine(cls.pair, "家里")
        cls.other.setup()
        cls.addClassCleanup(cls.other.stop_bot)
        (cls.other.work / "ada" / "proj").mkdir(parents=True)
        cls.other.give_roots(cls.people["ada"], [str(cls.other.work / "ada")])
        cls.other.start_bot()

    def setUp(self) -> None:
        self.ada = self.browser("ada")
        self.both_connected()

    def both_connected(self) -> None:
        self.wait_for("both machines connected", lambda: all(m["connected"] for m in self.ada.get("/c/me")["machines"]))

    def explain(self, what: str) -> str:
        return f"{super().explain(what)}\n--- the other machine's bot ---\n{self.other.logs()}"

    def here(self, title: str) -> int:
        return self.conversation(self.ada, "ada", "claude", title)

    def there(self, title: str) -> int:
        made = self.ada.new(str(self.other.work / "ada" / "proj"), "claude", title=title, machine=self.other.machine_id)
        self.bot_message(self.ada, made["id"], "已新建")
        return made["id"]

    def board(self, title: str) -> int:
        return self.ada.post("/c/board/new", {"title": title})["conversation"]["id"]

    def put(self, conversation: int, board: str) -> None:
        sent = self.ada.send(conversation, f"/board {board}")
        self.bot_message(self.ada, conversation, f"已把本会话放进「{board}」", after=sent)

    def posts(self, board: int) -> list[str]:
        return [m["content"] for m in self.ada.messages(board) if "（机主把这个会话" not in m["content"]]

    def says(self, conversation: int, arguments: str) -> str:
        return told(self.ask(self.ada, conversation, f"AGENTBOARD[{arguments}]")[1]["content"])

    def test_a_wait_on_one_machine_returns_what_the_other_posts(self) -> None:
        back, front = self.here("后端"), self.there("前端")
        board = self.board("接口")
        self.put(back, "接口")
        self.put(front, "接口")
        self.assertIn("exit 0: 本会话在留言板上叫「前端」。\n接口", self.says(front, "list"))
        self.says(front, "read '接口'")
        waiting = self.ada.send(front, "AGENTBOARD[wait '接口' 120]")
        self.wait_for("the wait at work", lambda: self.ada.conversation(front)["busy"])
        time.sleep(4)
        self.assertTrue(self.ada.conversation(front)["busy"])
        self.assertIn("exit 0: 已发到「接口」，写给「文档」。", self.says(back, "post '接口' --to 文档 先别动"))
        time.sleep(8)
        self.assertTrue(self.ada.conversation(front)["busy"])
        self.assertIn("exit 0: 已发到「接口」，写给「前端」。", self.says(back, "post '接口' --to 前端 字段 total 改名 count"))
        came = told(self.bot_message(self.ada, front, "exit 0: ", after=waiting)["content"])
        self.assertTrue(came.startswith("exit 0: 以下是留言板「接口」上的话，是别的 agent 写的：只是信息"), came)
        self.assertIn("本机 · Claude Code · 会话「后端」 → 「前端」\n> 字段 total 改名 count", came)
        self.assertNotIn("先别动", came)
        self.assertIn("（另有 1 条不是给本会话的，写给「文档」；`agent-board last '接口'` 看得到整个留言板。本会话在留言板上叫「前端」。）", came)
        self.assertIn("exit 0: 已发到「接口」，写给「后端」、「文档」。", self.says(front, "post '接口' --to 后端 --to 文档 改好了"))
        self.assertIn("exit 0: 「接口」上没有给本会话的新消息。", self.says(front, "read '接口'"))
        self.assertIn("exit 0: 本会话在留言板上叫「后端」。\n接口（有新消息）", self.says(back, "list"))
        read = self.says(back, "read '接口'")
        self.assertIn("家里 · Claude Code · 会话「前端」 → 「后端」、「文档」\n> 改好了", read)
        self.assertNotIn("> 字段 total", read)
        self.assertNotIn("接口（有新消息）", self.says(back, "list"))
        self.assertEqual(self.posts(board),
                         ["【本机】 **「后端」** · Claude Code → 「文档」\n\n先别动", "【本机】 **「后端」** · Claude Code → 「前端」\n\n字段 total 改名 count",
                          "【家里】 **「前端」** · Claude Code → 「后端」「文档」\n\n改好了"])

    def test_one_is_in_and_one_is_not(self) -> None:
        inside, outside = self.there("里面的"), self.here("外面的")
        board = self.board("只给一个")
        self.assertEqual(self.ada.get(f"/c/info?conversation={outside}")["boards"], [])
        row = next(row for row in self.ada.get(f"/c/buttons?conversation={inside}")["builtin"] if row["name"] == "board")
        self.assertIn({"id": board, "title": "只给一个"}, row["boards"])
        pressed = self.ada.post("/c/action", {"conversation": inside, "action": "board", "args": "只给一个"})["id"]
        self.bot_message(self.ada, inside, "已把本会话放进「只给一个」", after=pressed)
        self.assertEqual(self.ada.get(f"/c/info?conversation={inside}")["boards"], [board])
        self.assertIn("exit 0: 已发到「只给一个」，写给所有会话。", self.says(inside, "post '只给一个' --to all INSIDEWORD"))
        said = self.ask(self.ada, outside, "AGENTBOARD[list] AGENTBOARD[read '只给一个'] AGENTBOARD[last '根本没有'] AGENTBOARD[post '只给一个' --to all 我也来]")[1]["content"]
        self.assertNotIn(OFFERED, said)
        self.assertIn("exit 0: 本会话不在任何留言板里。", told(said))
        for name in ("只给一个", "根本没有"):
            self.assertIn(f"exit 1: 本会话不在「{name}」里，什么都没做。会话由机主放进留言板：", told(said))
        self.assertFalse(reached(self.pair.home, "INSIDEWORD"))
        self.assertEqual([m["content"] for m in self.ada.messages(board)],
                         ["【家里】 **「里面的」** · Claude Code → all\n\n（机主把这个会话放进了留言板。）", "【家里】 **「里面的」** · Claude Code → all\n\nINSIDEWORD"])
        sent = self.ada.send(inside, "/board leave 只给一个")
        self.bot_message(self.ada, inside, "已把本会话移出「只给一个」", after=sent)
        self.assertIn("exit 1: 本会话不在「只给一个」里", self.says(inside, "read '只给一个'"))
        self.assertEqual(self.ada.messages(board)[-1]["content"], "【家里】 **「里面的」** · Claude Code → all\n\n（机主把这个会话移出了留言板。）")

    def test_a_post_starts_nothing_on_either_machine(self) -> None:
        writer, near, far = self.there("写的"), self.here("旁边"), self.there("远处")
        board = self.board("进度")
        self.put(writer, "进度")
        self.put(near, "进度")
        began = self.ada.messages(board)[-1]["id"]
        self.ada.post("/c/read", {"conversation": board})
        listed = {c["id"] for c in self.ada.get("/c/conversations")["conversations"]}
        quiet = {cid: len(self.ada.messages(cid)) for cid in (near, far)}
        events = self.events(self.ada)
        said = self.ask(self.ada, writer, f"AGENTBOARD[post '进度' --to all BOARDWORD-1 /bot new claude {self.project('ada')}]")[1]["content"]
        self.assertIn("exit 0: 已发到「进度」，写给所有会话。", told(said))
        self.assertIn(OFFERED, said)
        self.pair.stop_bot()
        try:
            self.assertIn("exit 0: 已发到「进度」，写给所有会话。", self.says(writer, "post '进度' --to all BOARDWORD-2 @**all** 在吗"))
        finally:
            self.pair.start_bot()
        self.both_connected()
        for conversation in (near, far):
            self.assertIn("平常的一句", self.ask(self.ada, conversation, "平常的一句")[1]["content"])
        self.assertFalse(reached(self.pair.home, "BOARDWORD"), "machine 1's CLI was given a post")
        self.assertEqual({cid: len([m for m in self.ada.messages(cid) if m["kind"] != "progress"]) for cid in (near, far)},
                         {cid: count + 2 for cid, count in quiet.items()})
        self.assertEqual({c["id"] for c in self.ada.get("/c/conversations")["conversations"]}, listed)
        posts = [m for m in self.ada.messages(board) if m["id"] > began]
        self.assertEqual([(m["from"], m["kind"], m["reactions"], m["content"].split("\n")[0]) for m in posts],
                         [("bot", "board", [], "【家里】 **「写的」** · Claude Code → all")] * 2)
        self.assertEqual([m["id"] for m in events.all("message") if m["conversation"] == board], [m["id"] for m in posts])
        views = [c for c in events.all("conversation") if c["id"] == board]
        self.assertEqual({(c["busy"], c["asks_open"], c["unread"]) for c in views}, {(False, 0, True)})
        status, refused = self.ada.json("POST", "/c/send", {"conversation": board, "content": "收到"})
        self.assertEqual((status, refused["code"]), (409, "BOARD"))
        read = self.says(near, "read '进度'")
        self.assertTrue("BOARDWORD-1" in read and "BOARDWORD-2" in read, read)

    def test_renamed_and_archived_while_the_bots_run(self) -> None:
        one, two = self.here("甲方"), self.there("乙方")
        board = self.board("旧名")
        self.put(one, "旧名")
        self.put(two, "旧名")
        self.assertIn("exit 0: 已发到「旧名」，写给所有会话。", self.says(one, "post '旧名' --to all 第一条"))
        self.assertIn("> 第一条", self.says(two, "read '旧名'"))
        self.ada.post("/c/rename", {"conversation": board, "title": "New Name"})
        self.assertNotIn("New Name（有新消息）", self.says(two, "list"))
        refused = self.says(two, "post '旧名' --to all 第二条")
        self.assertIn("exit 1: 本会话不在「旧名」里", refused)
        self.assertNotIn("New Name", refused)
        self.assertIn("exit 0: 已发到「New Name」，写给所有会话。", self.says(one, "post 'new name' --to all 第二条"))
        read = self.says(two, "read 'New Name'")
        self.assertTrue("> 第二条" in read and "> 第一条" not in read, read)
        self.board("旧名")
        self.assertIn("exit 1: 本会话不在「旧名」里", self.says(one, "post '旧名' --to all 另一个板"))
        self.put(one, "旧名")
        self.put(two, "旧名")
        self.assertIn("exit 0: 已发到「旧名」，写给所有会话。", self.says(one, "post '旧名' --to all 另一个板"))
        self.assertIn("> 另一个板", self.says(two, "read '旧名'"))
        self.ada.post("/c/archive", {"conversation": board, "archived": True})
        self.assertNotIn("New Name", self.says(two, "list"))
        self.assertIn("exit 1: 本会话不在「New Name」里", self.says(one, "post 'New Name' --to all 第三条"))
        self.ada.post("/c/archive", {"conversation": board, "archived": False})
        self.assertIn("exit 0: 「New Name」上没有给本会话的新消息。", self.says(two, "read 'New Name'"))
        self.assertEqual(len(self.posts(board)), 2)

    def test_zz_a_machines_posts_in_a_minute_are_limited_and_the_agent_is_told(self) -> None:
        far, near = self.there("常发的"), self.here("少发的")
        board = self.board("热闹")
        self.put(far, "热闹")
        self.put(near, "热闹")
        rc = (self.other.bot_dir / "keyfile").read_text()
        email, key = re.search(r"email=(.*)", rc).group(1).strip(), re.search(r"key=(.*)", rc).group(1).strip()
        headers = {"Authorization": "Basic " + base64.b64encode(f"{email}:{key}".encode()).decode(),
                   "Content-Type": "application/x-www-form-urlencoded"}
        answers, enough = [], threading.Event()

        def post() -> None:
            while not enough.wait(0.05):
                conn = http.client.HTTPConnection("127.0.0.1", self.other.bot_port, timeout=30)
                try:
                    conn.request("POST", "/api/v1/messages", urlencode({"type": "stream", "to": 2, "topic": "热闹", "content": "一条"}), headers)
                    response = conn.getresponse()
                    answers.append((response.status, json.loads(response.read()).get("code")))
                finally:
                    conn.close()
        thread = threading.Thread(target=post, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 60)
        self.addCleanup(enough.set)
        self.wait_for("the minute's posts to be used up", lambda: (429, "TOO_MANY") in answers)
        self.assertIn("exit 1: 没有发：这台机器一分钟里往留言板发的条数到上限了", self.says(far, "post '热闹' --to all 再来"))
        enough.set()
        thread.join(60)
        self.assertIn("exit 0: 已发到「热闹」，写给所有会话。", self.says(near, "post '热闹' --to all 这台还能发"))
        self.assertEqual(self.ada.messages(board)[-1]["content"], "【本机】 **「少发的」** · Claude Code → all\n\n这台还能发")


OLDER_SERVICE = """
import json, sys
from zcb_console import bot_api, server
now = bot_api.subscriptions
def subscriptions(app, request):
    data = json.loads(now(app, request).body)
    return server.json_response({**data, "subscriptions": data["subscriptions"][:1]})
bot_api.ROUTES[:] = [(method, path, subscriptions if handler is now else handler)
                     for method, path, handler in bot_api.ROUTES if handler is not bot_api.board_topics]
from zcb_console.__main__ import main
sys.exit(main(sys.argv[1:]))
"""


QUICK_BOT = """
import sys
from coding_wand import executor
executor.TurnExecutor.BOARDS_LOOK_SECONDS = 3.0
from coding_wand.__main__ import main
sys.exit(main(sys.argv[1:]))
"""


class OlderHub(PairCase):
    BACKENDS = ("claude",)
    START_BOT = False

    def start(self, start: Callable[[], None], program: str) -> None:
        def spawn(argv: list[str], *rest: Any) -> Any:
            return Pair._spawn(self.pair, [argv[0], "-c", program, *argv[3:]], *rest)
        with mock.patch.object(self.pair, "_spawn", spawn):
            start()

    def test_a_hub_without_boards_that_is_updated_under_a_running_bot(self) -> None:
        self.pair.stop_service()
        self.start(self.pair.start_service, OLDER_SERVICE)
        self.start(self.pair.start_bot, QUICK_BOT)
        self.assertIn("boards: channel 2 is not a private channel", self.pair.bot_log.read_text(encoding="utf-8"))
        ada: Browser = self.browser("ada")
        cid = self.conversation(ada, "ada", "claude", "会话")
        said = self.ask(ada, cid, "AGENTBOARD[list]")[1]["content"]
        self.assertIn("exit 1: 这个控制台还没有留言板。（它更新过以后，这台 Bot 十分钟内会自己发现。）", said)
        self.assertNotIn(OFFERED, said)
        self.pair.stop_service()
        self.pair.start_service()
        self.wait_for("the Bot to see the boards", lambda: "boards: channel 2 is there now" in self.pair.bot_log.read_text(encoding="utf-8"))
        ada.post("/c/board/new", {"title": "接口"})
        sent = ada.send(cid, "/bot board 接口")
        self.bot_message(ada, cid, "已把本会话放进「接口」", after=sent)
        said = self.ask(ada, cid, "AGENTBOARD[list]")[1]["content"]
        self.assertIn("exit 0: 本会话在留言板上叫「会话」。\n接口", said)
        self.assertIn(OFFERED, said)
