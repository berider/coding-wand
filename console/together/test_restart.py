
from __future__ import annotations

import os
import signal
import threading
import time

from together.harness import Browser, PairCase

BACKENDS = ("claude", "codex", "antigravity")


class Restarts(PairCase):
    def answers(self, browser: Browser, cid: int, text: str) -> list[dict]:
        return [m for m in browser.messages(cid) if m["from"] == "bot" and m["kind"] == "" and f"完成：{text}" in m["content"]]

    def link_is_back(self, browser: Browser, cid: int) -> dict:
        return self.wait_for("the link to answer again", lambda: (
            lambda status, data: data if status == 200 else None)(*browser.json("GET", f"/c/info?conversation={cid}")))

    def test_the_service_restarted_while_the_bot_runs(self) -> None:
        ada = self.browser("ada")
        conversations = {backend: self.conversation(ada, "ada", backend, f"服务重启 {backend}") for backend in BACKENDS}
        sessions = {}
        for backend, cid in conversations.items():
            self.ask(ada, cid, f"重启之前 {backend}")
            sessions[backend] = ada.get(f"/c/info?conversation={cid}")["session_id"]
        stream = self.events(ada)
        busy = conversations["claude"]
        running = ada.send(busy, "sleep 4 跨过重启")
        self.wait_for("the running mark", lambda: "eyes" in self.message(ada, busy, running)["reactions"])
        self.pair.stop_service()
        self.assertTrue(stream.ended.wait(10), "the event stream stayed open after the service stopped")
        time.sleep(6)
        self.pair.start_service()

        self.assertEqual(ada.get("/c/me")["user"]["name"], "ada")
        self.assertLessEqual(set(conversations.values()), {c["id"] for c in ada.get("/c/conversations")["conversations"]})
        self.wait_for("the answer of the turn that ran across the restart", lambda: self.answers(ada, busy, "sleep 4 跨过重启"))
        self.assertEqual(self.settled(ada, busy, running)["reactions"], ["check"])
        self.wait_for("not busy", lambda: not ada.conversation(busy)["busy"])
        again = self.events(ada)
        for backend, cid in conversations.items():
            self.assertEqual(self.link_is_back(ada, cid)["session_id"], sessions[backend])
            sent = ada.send(cid, f"重启之后 {backend}")
            self.wait_for(f"the answer after the restart ({backend})", lambda: self.answers(ada, cid, f"重启之后 {backend}"))
            self.settled(ada, cid, sent)
        self.wait_for("events on the new stream", lambda: [m for m in again.all("message") if m["from"] == "bot"])
        time.sleep(3)
        for backend, cid in conversations.items():
            self.assertEqual(len(self.answers(ada, cid, f"重启之后 {backend}")), 1)
            self.assertEqual(len(self.answers(ada, cid, f"重启之前 {backend}")), 1)
            stored = ada.messages(cid)
            self.assertEqual(len([m for m in stored if m["action"] == "new"]), 1)
            self.assertEqual(len([m for m in stored if m["from"] == "bot" and "已新建" in m["content"]]), 1)
        self.assertEqual(len(self.answers(ada, busy, "sleep 4 跨过重启")), 1)

    def test_the_bot_restarted_while_the_service_runs(self) -> None:
        ada = self.browser("ada")
        stream = self.events(ada)
        conversations = {backend: self.conversation(ada, "ada", backend, f"Bot 重启 {backend}") for backend in BACKENDS}
        sessions = {}
        for backend, cid in conversations.items():
            self.ask(ada, cid, f"重启之前 {backend}")
            sessions[backend] = ada.get(f"/c/info?conversation={cid}")["session_id"]
        self.pair.stop_bot()
        waiting = {backend: ada.send(cid, f"Bot 不在时发的 {backend}") for backend, cid in conversations.items()}
        status, answer = ada.json("GET", f"/c/info?conversation={conversations['claude']}")
        self.assertEqual((status, answer["code"]), (502, "BOT_TIMEOUT"))
        fresh = self.conversation_while_away(ada)
        self.pair.start_bot()

        for backend, cid in conversations.items():
            self.wait_for(f"the answer to what was sent while the Bot was away ({backend})",
                          lambda: self.answers(ada, cid, f"Bot 不在时发的 {backend}"))
            self.assertEqual(self.settled(ada, cid, waiting[backend])["reactions"], ["check"])
            self.assertEqual(self.link_is_back(ada, cid)["session_id"], sessions[backend])
        self.bot_message(ada, fresh, "已新建")
        _, answer = self.ask(ada, fresh, "新对话里第一条")
        self.assertIn("完成：新对话里第一条", answer["content"])
        time.sleep(3)
        for backend, cid in conversations.items():
            self.assertEqual(len(self.answers(ada, cid, f"Bot 不在时发的 {backend}")), 1)
            self.assertEqual(len(self.answers(ada, cid, f"重启之前 {backend}")), 1)
        self.assertEqual(len([m for m in ada.messages(fresh) if m["from"] == "bot" and "已新建" in m["content"]]), 1)
        self.assertFalse(stream.ended.is_set(), "the page's event stream ended although the service never stopped")
        self.assertTrue([m for m in stream.all("message") if "Bot 不在时发的" in m["content"] and m["from"] == "bot"])

    def test_the_bot_killed_while_a_turn_runs(self) -> None:
        ada = self.browser("ada")
        cid = self.conversation(ada, "ada", "codex", "Bot 被杀")
        self.ask(ada, cid, "被杀之前")
        running = ada.send(cid, "sleep 30 被杀的一轮")
        self.wait_for("the running mark", lambda: "eyes" in self.message(ada, cid, running)["reactions"])
        self.assertTrue(ada.conversation(cid)["busy"])
        os.killpg(self.pair.bot.pid, signal.SIGKILL)
        self.pair.bot.wait(timeout=10)
        self.pair.bot = None
        self.pair.start_bot()
        self.bot_message(ada, cid, "上一次运行中 Bot 重启，此任务被中断", after=running)
        self.assertEqual(self.settled(ada, cid, running)["reactions"], ["stop_button"])
        self.wait_for("not busy once the new Bot has said so", lambda: not ada.conversation(cid)["busy"])
        sent, answer = self.ask(ada, cid, "被杀之后")
        self.assertIn("完成：被杀之后", answer["content"])
        self.settled(ada, cid, sent)
        self.wait_for("not busy after the next turn", lambda: not ada.conversation(cid)["busy"])

    def test_a_question_asked_while_the_bot_restarts_is_answered_by_the_new_bot(self) -> None:
        ada = self.browser("ada")
        cid = self.conversation(ada, "ada", "codex", "问在重启当口")
        self.ask(ada, cid, "先来一轮")
        session = ada.get(f"/c/info?conversation={cid}")["session_id"]
        self.pair.stop_bot()
        asked: dict = {}
        asker = threading.Thread(target=lambda: asked.update(answer=ada.json("GET", f"/c/info?conversation={cid}")),
                                 daemon=True)
        began = time.monotonic()
        asker.start()
        time.sleep(0.5)
        self.pair.start_bot()
        took = time.monotonic() - began
        asker.join(45)
        if took > 25:
            self.skipTest(f"the Bot took {took:.0f} s to start on this machine: the question's 30 s ran out")
        status, data = asked["answer"]
        self.assertEqual(status, 200, self.explain(f"the question was lost: {data}"))
        self.assertEqual(data["session_id"], session)

    def test_both_restarted_and_a_message_sent_before_the_bot_is_back(self) -> None:
        ada = self.browser("ada")
        cid = self.conversation(ada, "ada", "antigravity", "都重启")
        self.ask(ada, cid, "重启之前")
        session = ada.get(f"/c/info?conversation={cid}")["session_id"]
        self.pair.stop_bot()
        self.pair.stop_service()
        self.pair.start_service()
        sent = ada.send(cid, "Bot 还没回来时发的")
        made = ada.new(self.project("ada"), "codex", title="Bot 还没回来时建的")["id"]
        self.pair.start_bot()
        self.wait_for("the answer to what was sent before the Bot was back", lambda: self.answers(ada, cid, "Bot 还没回来时发的"))
        self.assertEqual(self.settled(ada, cid, sent)["reactions"], ["check"])
        self.assertEqual(self.link_is_back(ada, cid)["session_id"], session)
        self.bot_message(ada, made, "已新建")
        time.sleep(3)
        self.assertEqual(len(self.answers(ada, cid, "Bot 还没回来时发的")), 1)
        self.assertEqual(len(self.answers(ada, cid, "重启之前")), 1)
        self.assertEqual(len([m for m in ada.messages(made) if m["from"] == "bot" and "已新建" in m["content"]]), 1)

    def conversation_while_away(self, browser: Browser) -> int:
        return browser.new(self.project("ada"), "claude", title="Bot 不在时建的")["id"]
