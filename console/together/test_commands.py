
from __future__ import annotations

import time

from together.harness import PairCase


class BotCommands(PairCase):
    PEOPLE = (("ada", "owner"), ("ben", "member"))

    def test_a_typed_command_of_the_bots_is_held_to_the_buttons_table(self) -> None:
        ada = self.browser("ada")
        cid = self.conversation(ada, "ada", "claude", "命令 ada")
        for text in ("/bot status", "/ZCB status"):
            sent, answer = self.ask(ada, cid, text)
            self.assertIn("后端：claude", answer["content"])
            self.assertIn(self.project("ada"), answer["content"])
            typed = self.message(ada, cid, sent)
            self.assertEqual((typed["kind"], typed["action"]), ("", None))
            self.assertEqual(self.cards_after(ada, cid, sent), [])
        _, answer = self.ask(ada, cid, "/bot frobnicate")
        self.assertIn("`/help`", answer["content"])

        ben = self.browser("ben")
        mine = self.conversation(ben, "ben", "claude", "命令 ben")
        before = len(ben.messages(mine))
        for text in ("/ZCB find 密码", "  /bot\tsessions claude", "/bot", "/find 密码", "/Sessions claude", "/usage",
                     "/new claude " + self.project("ada"), "/bot frobnicate"):
            status, answer = ben.json("POST", "/c/send", {"conversation": mine, "content": text})
            self.assertEqual((text, status, answer["code"]), (text, 403, "FORBIDDEN"))
        self.assertEqual(len(ben.messages(mine)), before)
        for text, said in (("/model", "模型"), ("/bot queue", "排队"), ("/Help", "/new <claude|codex|antigravity>")):
            sent, answer = self.ask(ben, mine, text)
            self.assertIn(said, answer["content"], text)
            self.assertEqual(self.cards_after(ben, mine, sent), [], text)
        if not ben.get("/auth/state")["fresh"]:
            status, answer = ben.json("POST", "/auth/verify", {"code": self.codes["ben"].code()})
            self.assertEqual((status, answer.get("fresh")), (200, True), answer)
        sent, answer = self.ask(ben, mine, "/permission manual")
        self.assertIn("manual", answer["content"])
        self.assertEqual(ben.get(f"/c/info?conversation={mine}")["permission"], "manual")
        _, answer = self.ask(ben, mine, "zcb 是什么")
        self.assertIn("完成：zcb 是什么", answer["content"])

    def test_a_permission_question_comes_with_buttons_and_a_press_answers_it(self) -> None:
        ada = self.browser("ada")
        if not ada.get("/auth/state")["fresh"]:
            status, answer = ada.json("POST", "/auth/verify", {"code": self.codes["ada"].code()})
            self.assertEqual((status, answer.get("fresh")), (200, True), answer)
        for backend, prompt, choices, pick, said, ran in (
                ("claude", "ASKPERM:make", ["允许", "永久允许", "拒绝"], "允许", "已允许：Bash `make`。", "[ran make]"),
                ("antigravity", "tool hook", ["允许", "拒绝"], "拒绝", "已拒绝：run_command `echo hi`。", "[tool denied")):
            cid = self.conversation(ada, "ada", backend, f"权限 {backend}")
            _, answer = self.ask(ada, cid, "/permission manual")
            self.assertIn("manual", answer["content"], backend)
            sent = ada.send(cid, prompt)
            card = self.wait_for(f"{backend}'s question on the card", lambda: next(
                (m for m in ada.messages(cid) if m["id"] > sent and m["kind"] == "ask"), None))
            (item,) = card["card"]["items"]
            self.assertEqual((item["n"], item["options"]), (1, choices), backend)
            self.assertIn("请求权限", item["text"], backend)
            self.assertEqual([m["content"] for m in ada.messages(cid)
                              if m["id"] > sent and m["kind"] == "" and "请求权限" in m["content"]], [], backend)
            pressed, answer = self.ask(ada, cid, f"1. {pick}")
            self.assertEqual(answer["content"], said, backend)
            self.wait_for(f"{backend}'s turn to end with the answer taken", lambda: next(
                (m for m in ada.messages(cid) if m["id"] > pressed and m["from"] == "bot" and m["kind"] == ""
                 and ran in m["content"]), None))

    def stop_a_running_turn(self, backend: str, route: str) -> None:
        ben = self.browser("ben")
        events = self.events(ben)
        cid = self.conversation(ben, "ben", backend, f"停 {backend}")
        sent = ben.send(cid, "sleep 60 然后再回答")
        self.wait_for("the running mark", lambda: "eyes" in self.message(ben, cid, sent)["reactions"])
        self.wait_for("busy", lambda: ben.conversation(cid)["busy"])
        self.assertEqual(ben.get(f"/c/info?conversation={cid}")["state"], "running")
        started = time.monotonic()
        body = {"conversation": cid} if route == "/c/stop" else {"conversation": cid, "action": "stop"}
        pressed = ben.post(route, body)["id"]
        line = self.message(ben, cid, pressed)
        self.assertEqual((line["from"], line["kind"], line["action"], line["content"]),
                         ("me", "action", "stop", "/bot stop"))
        marks = self.settled(ben, cid, sent)["reactions"]
        self.assertLess(time.monotonic() - started, 45, self.explain("the turn was not stopped, it ran out"))
        self.assertEqual(marks, ["stop_button"])
        self.wait_for("not busy", lambda: not ben.conversation(cid)["busy"])
        self.wait_for("the page told so",
                      lambda: [c for c in events.all("conversation") if c["id"] == cid][-1]["busy"] is False)
        self.assertEqual(ben.get(f"/c/info?conversation={cid}")["state"], "idle")
        said = [m for m in ben.messages(cid) if m["id"] > pressed and m["from"] == "bot" and m["kind"] == ""]
        self.assertTrue(said, self.explain("the Bot said nothing to the stop"))
        _, answer = self.ask(ben, cid, "停了以后再来一条")
        self.assertIn("完成：停了以后再来一条", answer["content"])

    def test_stop_claude(self) -> None:
        self.stop_a_running_turn("claude", "/c/action")

    def test_stop_codex(self) -> None:
        self.stop_a_running_turn("codex", "/c/stop")

    def test_stop_antigravity(self) -> None:
        self.stop_a_running_turn("antigravity", "/c/action")

    def test_the_button_channel_takes_the_tables_names_only(self) -> None:
        ada = self.browser("ada")
        cid = self.conversation(ada, "ada", "codex", "按钮")
        before = len(ada.messages(cid))
        for body in ({"action": "new"}, {"action": "fork"}, {"action": "frobnicate"}, {"action": "/bot stop"},
                     {"action": "stop", "args": "all"}, {"action": None}, {}):
            status, answer = ada.json("POST", "/c/action", {"conversation": cid, **body})
            self.assertEqual((body, status, answer["code"]), (body, 400, "BAD_REQUEST"))
        self.assertEqual(len(ada.messages(cid)), before)
        pressed = ada.post("/c/stop", {"conversation": cid})["id"]
        reply = self.wait_for("the Bot's reply to a stop with nothing running", lambda: next(
            (m for m in ada.messages(cid) if m["id"] > pressed and m["from"] == "bot"), None))
        self.assertIn("没有", reply["content"])
