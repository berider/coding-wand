
from __future__ import annotations

from together.harness import PairCase

NOTE = "（Bot 附注"


class NativeSlash(PairCase):
    def test_claude_gets_its_own_commands_as_written(self) -> None:
        browser = self.browser("ada")
        cid = self.conversation(browser, "ada", "claude", "斜杠 claude")
        sent, answer = self.ask(browser, cid, "/cost 细节 a/b.txt")
        self.assertIn("Total cost: $0.0100 (this session)\n收到「/cost 细节 a/b.txt」", answer["content"])
        self.assertNotIn(NOTE, answer["content"])
        self.assertEqual(self.settled(browser, cid, sent)["reactions"], ["check"])
        _, answer = self.ask(browser, cid, "/resume")
        self.assertIn("/resume isn't available in this environment.", answer["content"])
        _, answer = self.ask(browser, cid, "/frobnicate 一 二")
        self.assertIn("完成：/frobnicate 一 二", answer["content"])
        self.assertNotIn(NOTE, answer["content"])
        _, answer = self.ask(browser, cid, "/tidy README.md")
        self.assertIn("完成：/tidy README.md", answer["content"])
        self.assertNotIn(NOTE, answer["content"])
        turns = self.wait_for("the four commands as turns of the history", lambda: (
            lambda found: found if len(found) == 4 else None)(browser.get(f"/c/history?conversation={cid}")["turns"]))
        self.assertEqual([turn["user"] for turn in turns], ["/cost 细节 a/b.txt", "/resume", "/frobnicate 一 二", "/tidy README.md"])
        self.assertEqual([turn["answer"].split("\n")[0] for turn in turns], [
            "Total cost: $0.0100 (this session)", "/resume isn't available in this environment.",
            "完成：/frobnicate 一 二", "完成：/tidy README.md"])
        sent, answer = self.ask(browser, cid, "/review 看看")
        self.assertIn("审查结果：收到「/review 看看」", answer["content"])
        self.assertIn("代码审查", self.cards_after(browser, cid, sent)[0]["content"].split("\n")[0])
        sent, answer = self.ask(browser, cid, "/compact")
        self.assertIn("已压缩", answer["content"])
        self.assertIn("压缩上下文", self.cards_after(browser, cid, sent)[0]["content"].split("\n")[0])
        for text, said in (("/status", "后端：claude"), ("/Context", "上下文"), ("/files", "还没有 Bot 发过的文件")):
            sent, answer = self.ask(browser, cid, text)
            self.assertIn(said, answer["content"], text)
            self.assertEqual(self.cards_after(browser, cid, sent), [], text)
        _, answer = self.ask(browser, cid, "/bot frobnicate")
        self.assertIn("`/help`", answer["content"])
        self.assertNotIn("/bot", answer["content"])

    def test_antigravity_gets_its_own_commands_as_written(self) -> None:
        browser = self.browser("ada")
        cid = self.conversation(browser, "ada", "antigravity", "斜杠 agy")
        for text in ("/goal 写完测试", "/plan 先想清楚"):
            sent, answer = self.ask(browser, cid, text)
            self.assertIn(f"完成：{text}", answer["content"])
            self.assertNotIn(NOTE, answer["content"])
            self.assertEqual(self.settled(browser, cid, sent)["reactions"], ["check"])
        turns = self.wait_for("agy's two commands as turns of the history", lambda: (
            lambda found: found if len(found) == 2 else None)(browser.get(f"/c/history?conversation={cid}")["turns"]))
        self.assertEqual([(turn["user"], turn["answer"].split("\n")[0]) for turn in turns],
                         [("/goal 写完测试", "完成：/goal 写完测试"), ("/plan 先想清楚", "完成：/plan 先想清楚")])
        sent, answer = self.ask(browser, cid, "/compact")
        self.assertIn("已压缩", answer["content"])
        self.assertEqual(len(browser.get(f"/c/history?conversation={cid}")["turns"]), 2)
        sent, answer = self.ask(browser, cid, "/review 看看")
        self.assertIn("没有 Bot 能启动的自带审查", answer["content"])
        self.assertEqual(self.cards_after(browser, cid, sent), [])
        _, answer = self.ask(browser, cid, "/status")
        self.assertIn("CLI 自己的模式 default", answer["content"])
        self.assertNotIn("还没跑过任务", answer["content"])

    def test_codex_is_told_that_a_typed_command_cannot_be_handed_over(self) -> None:
        browser = self.browser("ada")
        cid = self.conversation(browser, "ada", "codex", "斜杠 codex")
        sent, answer = self.ask(browser, cid, "/cost 细节")
        self.assertIn("`/cost`", answer["content"])
        self.assertIn("用不了", answer["content"])
        self.assertIn("`/compact`、`/review`", answer["content"])
        self.assertEqual(self.cards_after(browser, cid, sent), [])
        self.assertEqual(self.message(browser, cid, sent)["reactions"], [])
        self.assertEqual(browser.get(f"/c/history?conversation={cid}")["turns"], [])
        self.assertIsNone(browser.get(f"/c/info?conversation={cid}")["session_id"])
        sent, answer = self.ask(browser, cid, "/review 看看")
        self.assertIn("审查了 看看", answer["content"])
        sent, answer = self.ask(browser, cid, "/compact")
        self.assertIn("已压缩", answer["content"])

    def test_a_first_word_with_a_second_slash_or_a_dot_is_plain_text(self) -> None:
        browser = self.browser("ada")
        for backend in ("claude", "codex", "antigravity"):
            cid = self.conversation(browser, "ada", backend, f"路径 {backend}")
            for text in ("/srv/proj/file.py 第 3 行看看", "/notes.md", "/"):
                with self.subTest(backend=backend, text=text):
                    sent, answer = self.ask(browser, cid, text)
                    self.assertIn(f"完成：{text}\n\n{NOTE}", answer["content"])
                    self.assertEqual(self.settled(browser, cid, sent)["reactions"], ["check"])
            turns = self.wait_for(f"the three messages as turns of {backend}'s history", lambda: (
                lambda found: found if len(found) == 3 else None)(browser.get(f"/c/history?conversation={cid}")["turns"]))
            self.assertEqual([turn["user"] for turn in turns], ["/srv/proj/file.py 第 3 行看看", "/notes.md", "/"], backend)
