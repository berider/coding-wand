
from __future__ import annotations

from together.harness import PairCase


class Workers(PairCase):
    BACKENDS = ("claude",)

    def test_an_agent_hands_a_brief_to_a_worker_and_waits_for_it(self) -> None:
        ada = self.browser("ada")
        cid = self.conversation(ada, "ada", "claude", "派活")
        token = self.pair.home / "accounts" / "b.token"
        token.write_text("made-up-token-b\n", encoding="utf-8")
        token.chmod(0o600)
        brief = self.pair.work / "ada" / "proj" / "brief.md"
        brief.write_text("made up for the test: 审查 README，把发现写进报告。\n", encoding="utf-8")

        _sent, refused = self.ask(ada, cid, f"先试一次 ZCBWORK[start {brief}]")
        self.assertIn("[agent-work: exit 1: 机主没有给 worker 指定账号，什么都没做。", refused["content"], self.explain("the refusal"))
        self.assertEqual([c["title"] for c in ada.get("/c/conversations")["conversations"]], ["派活"])

        if not ada.get("/auth/state")["fresh"]:
            status, answer = ada.json("POST", "/auth/verify", {"code": self.codes["ada"].code()})
            self.assertEqual((status, answer.get("fresh")), (200, True), answer)
        pressed = ada.post("/c/action", {"conversation": cid, "action": "account", "args": "worker b"})["id"]
        said = self.wait_for("the Bot's reply to /bot account worker b", lambda: next(
            (m for m in ada.messages(cid) if m["id"] > pressed and m["from"] == "bot" and m["kind"] == ""), None))
        self.assertIn("worker 的下一个回合起使用账号 `b`", said["content"])

        _sent, answer = self.ask(ada, cid, f"派个活 ZCBWORK[start {brief}] ZCBWORK[wait 1 --timeout 80]")
        text = answer["content"]
        self.assertIn("[agent-work: exit 0: 已派出 worker 1：会话「🧰 派活 · w1」，账号 `b`。", text, self.explain("agent-work start"))
        self.assertIn("[agent-work: exit 0: worker 1（派活 · w1）：已完成，账号 b", text, self.explain("agent-work wait"))
        self.assertIn("它最后一条消息：\n完成：这是一个 worker 会话", text)
        self.assertIn("账号 login", text)

        worker = self.wait_for("the worker's conversation, done", lambda: next(
            (c for c in ada.get("/c/conversations")["conversations"]
             if c["worker"] == {"of": cid, "number": 1, "state": "done"}), None))
        self.assertEqual((worker["title"], worker["backend"]), ("派活 · w1", "claude"))
        self.assertIsNone(ada.conversation(cid)["worker"])
        messages = ada.messages(worker["id"])
        self.assertTrue(messages[0]["content"].startswith("**🧰 worker 1 · 来自「派活」 · 已完成**"), messages[0])
        result = next(m for m in messages if m["from"] == "bot" and "完成：这是一个 worker 会话" in m["content"])
        self.assertIn(f"任务说明（先完整读一遍，再照做）：{brief}", result["content"])
        self.assertIn("账号 b", result["content"])
        self.assertNotIn("派个活", result["content"])
