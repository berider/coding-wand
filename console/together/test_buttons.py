
from __future__ import annotations

import json
from typing import Any

from together.harness import Browser, PairCase


class Buttons(PairCase):
    PEOPLE = (("ada", "owner"), ("ben", "member"))

    def press(self, browser: Browser, cid: int, name: str, args: str | None = None) -> dict[str, Any]:
        pressed = browser.post("/c/action", {"conversation": cid, "action": name, "args": args})["id"]
        line = self.message(browser, cid, pressed)
        self.assertEqual((line["kind"], line["action"], line["content"]),
                         ("action", name, f"/bot {name} {args}" if args else f"/bot {name}"))
        return self.wait_for(f"the Bot's reply to the button {name}", lambda: next(
            (m for m in browser.messages(cid) if m["id"] > pressed and m["from"] == "bot" and m["kind"] == ""), None))

    def test_a_member_presses_the_rows_of_their_own_session(self) -> None:
        ben = self.browser("ben")
        cid = self.conversation(ben, "ben", "claude", "按钮 ben")
        listed = ben.get(f"/c/buttons?conversation={cid}")
        self.assertEqual(listed["custom"], [])
        rows = {row["name"]: row for row in listed["builtin"]}
        self.assertFalse({"find", "sessions", "usage", "account", "restart", "upgrade", "send", "discard"} & set(rows))
        for name, row in rows.items():
            if row["args"] == "required" or row["fresh"] or name in ("review", "close"):
                continue
            reply = self.press(ben, cid, name)
            self.assertNotIn("未知命令", reply["content"], name)
            self.assertNotIn("未绑定", reply["content"], name)
        self.assertIn("保温已开启", self.press(ben, cid, "keepalive", "on 2")["content"])
        self.assertIn("自动压缩", self.press(ben, cid, "autocompact", "40万")["content"])
        self.assertEqual(ben.get(f"/c/info?conversation={cid}")["keepalive"], "on")
        before = len(ben.messages(cid))
        for name, args, refusal in (("find", "按钮", (403, "FORBIDDEN")), ("restart", None, (403, "FORBIDDEN")),
                                    ("sessions", "claude", (403, "FORBIDDEN")), ("permission", "bypass", (400, "BAD_REQUEST")),
                                    ("rewind", "-1 别的话题", (400, "BAD_REQUEST")), ("fork", "新话题", (400, "BAD_REQUEST"))):
            status, answer = ben.json("POST", "/c/action", {"conversation": cid, "action": name, "args": args})
            self.assertEqual((status, answer["code"]), refusal, name)
        self.assertEqual(len(ben.messages(cid)), before)
        self.assertIn("不再连着 CLI 的会话", self.press(ben, cid, "close")["content"])
        self.assertFalse(ben.get(f"/c/info?conversation={cid}")["bound"])

    def test_the_owners_rows_and_a_row_that_needs_a_fresh_code(self) -> None:
        ada = self.browser("ada")
        cid = self.conversation(ada, "ada", "claude", "按钮 ada")
        rows = {row["name"]: row for row in ada.get(f"/c/buttons?conversation={cid}")["builtin"]}
        self.assertTrue({"find", "sessions", "usage", "restart", "upgrade", "account", "send", "discard"} <= set(rows))
        self.assertEqual([name for name, row in rows.items() if row["fresh"]], ["permission", "account", "restart", "upgrade"])
        if not ada.get("/auth/state")["fresh"]:
            status, answer = ada.json("POST", "/auth/verify", {"code": self.codes["ada"].code()})
            self.assertEqual((status, answer.get("fresh")), (200, True), answer)
        self.assertIn("manual", self.press(ada, cid, "permission", "manual")["content"])
        self.assertEqual(ada.get(f"/c/info?conversation={cid}")["permission"], "manual")
        self.assertIn("「按钮」", self.press(ada, cid, "find", "按钮")["content"])
        self.assertNotIn("未知命令", self.press(ada, cid, "sessions", "claude")["content"])

    def test_no_button_of_a_members_names_the_owners_conversation(self) -> None:
        ada, ben = self.browser("ada"), self.browser("ben")
        hers = self.conversation(ada, "ada", "claude", "ada 的并购谈判（made up）")
        other = self.conversation(ada, "ada", "claude", "ada 的另一件事")
        his = self.conversation(ben, "ben", "claude", "ben 的事")
        slow = ada.send(hers, "sleep 120 这一轮慢一点")
        self.wait_for("the owner's turn to run", lambda: ada.conversation(hers)["busy"])

        status, answer = ben.json("POST", "/c/action", {"conversation": his, "action": "status"})
        self.assertEqual((status, answer["code"]), (403, "FORBIDDEN"))
        rows = {row["name"]: row for row in ben.get(f"/c/buttons?conversation={his}")["builtin"]}
        self.assertNotIn("status", rows)
        pressed = []
        for name, row in rows.items():
            if row["args"] == "required" or row["fresh"] or name in ("review", "compact", "close"):
                continue
            sent = ben.post("/c/action", {"conversation": his, "action": name})["id"]
            self.wait_for(f"the Bot's reply to the button {name}", lambda: next(
                (m for m in ben.messages(his) if m["id"] > sent and m["from"] == "bot" and m["kind"] == ""), None))
            pressed.append(name)
        self.assertGreaterEqual(len(pressed), 10, pressed)
        said = "\n".join(m["content"] for m in ben.messages(his))
        self.assertNotIn("并购谈判", said)
        self.assertNotIn("另一件事", said)
        mine = ada.post("/c/action", {"conversation": other, "action": "status"})["id"]
        self.assertIn("并购谈判", self.bot_message(ada, other, "别处的任务", after=mine)["content"])
        ada.post("/c/stop", {"conversation": hers})
        self.settled(ada, hers, slow)


class OwnButtons(PairCase):

    PEOPLE = (("ada", "owner"), ("ben", "member"))

    def write(self, buttons: object) -> None:
        (self.pair.console_dir / "buttons.json").write_text(json.dumps(buttons, ensure_ascii=False), encoding="utf-8")

    def test_the_owners_own_buttons_reach_the_cli_and_the_bot_as_if_typed(self) -> None:
        ada, ben = self.browser("ada"), self.browser("ben")
        hers = self.conversation(ada, "ada", "claude", "自定义 ada")
        his = self.conversation(ben, "ben", "claude", "自定义 ben")
        self.assertEqual(ada.get(f"/c/buttons?conversation={hers}")["custom"], [])
        self.write([{"label": "总结", "text": "用三句话总结这个项目"},
                    {"label": "费用", "text": "/cost", "backends": ["claude"]},
                    {"label": "状态", "text": "/bot status", "confirm": True},
                    {"label": "找", "text": "/bot find 自定义"},
                    {"label": "只给 Codex", "text": "codex 专用", "backends": ["codex"]}])
        custom = self.wait_for("the buttons of the file", lambda: ada.get(f"/c/buttons?conversation={hers}")["custom"], 10)
        self.assertEqual([(row["label"], row["confirm"]) for row in custom],
                         [("总结", False), ("费用", False), ("状态", True), ("找", False)])
        _, answer = self.ask(ada, hers, custom[0]["text"])
        self.assertIn("完成：用三句话总结这个项目", answer["content"])
        _, answer = self.ask(ada, hers, custom[1]["text"])
        self.assertIn("Total cost:", answer["content"])
        self.assertNotIn("Bot 附注", answer["content"])
        _, answer = self.ask(ada, hers, custom[2]["text"])
        self.assertIn("后端：claude", answer["content"])
        self.assertEqual([row["label"] for row in ben.get(f"/c/buttons?conversation={his}")["custom"]], ["总结", "费用"])
        status, answer = ben.json("POST", "/c/send", {"conversation": his, "content": custom[3]["text"]})
        self.assertEqual((status, answer["code"]), (403, "FORBIDDEN"))
        _, answer = self.ask(ben, his, custom[0]["text"])
        self.assertIn("完成：用三句话总结这个项目", answer["content"])
        self.write([{"label": "总结", "text": "用三句话总结这个项目"}, {"label": "坏", "text": "x", "backends": ["gpt"]}])
        self.wait_for("the broken file to be noticed", lambda: ada.get(f"/c/buttons?conversation={hers}")["custom"] == [], 10)
        self.assertTrue(ada.get(f"/c/buttons?conversation={hers}")["builtin"])
        log = self.pair.service_log.read_text(encoding="utf-8", errors="replace")
        self.assertEqual(log.count("buttons.json gives no custom buttons: entry 2: backends"), 1, log[-2000:])
        _, answer = self.ask(ada, hers, "文件坏了以后还能用吗")
        self.assertIn("完成：文件坏了以后还能用吗", answer["content"])
