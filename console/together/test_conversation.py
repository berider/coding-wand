
from __future__ import annotations

from together.harness import PairCase


class Conversation(PairCase):
    def flow(self, backend: str) -> None:
        browser = self.browser("ada")
        events = self.events(browser)
        cwd = self.project("ada")

        made = browser.new(cwd, backend, title=f"第一个 {backend}")
        cid = made["id"]
        self.assertEqual((made["backend"], made["cwd"], made["title"], made["busy"], made["archived"]),
                         (backend, cwd, f"第一个 {backend}", False, False))
        self.wait_for("the new conversation on the event stream",
                      lambda: [c for c in events.all("conversation") if c["id"] == cid])
        created = self.bot_message(browser, cid, "已新建")
        line = browser.messages(cid)[0]
        self.assertEqual((line["from"], line["kind"], line["action"], line["content"]),
                         ("me", "action", "new", f"/bot new {backend} {cwd}"))
        self.assertIn(cwd, created["content"])

        body = {"conversation": cid, "content": f"你好 tool {backend} 第一条", "client_id": f"first-{backend}"}
        first = browser.post("/c/send", body)["id"]
        self.assertEqual(browser.post("/c/send", body)["id"], first)

        answer = self.wait_for("the answer on the event stream", lambda: next(
            (m for m in events.all("message") if m["conversation"] == cid and m["from"] == "bot"
             and f"完成：你好 tool {backend} 第一条" in m["content"]), None))
        self.assertEqual(self.settled(browser, cid, first)["reactions"], ["check"])
        stored = browser.messages(cid)
        self.assertEqual([m["id"] for m in stored if m["content"] == body["content"]], [first])
        self.assertEqual(next(m for m in stored if m["id"] == answer["id"])["content"], answer["content"])

        cards = [m for m in stored if m["kind"] == "progress"]
        self.assertEqual(len(cards), 1, stored)
        card = cards[0]
        self.assertTrue(first < card["id"] < answer["id"], (first, card["id"], answer["id"]))
        self.assertIsNotNone(card["edited"])
        self.assertTrue(any(m["id"] == card["id"] and m["kind"] == "progress" for m in events.all("message")))
        updates = [u for u in events.all("update") if u["id"] == card["id"]]
        self.assertTrue(updates and all(u["kind"] == "progress" for u in updates), updates)
        self.assertEqual(updates[-1]["content"], card["content"])

        mine = [c for c in events.all("conversation") if c["id"] == cid]
        self.assertIn(True, [c["busy"] for c in mine])
        self.wait_for("the conversation to be told idle",
                      lambda: [c for c in events.all("conversation") if c["id"] == cid][-1]["busy"] is False)
        self.assertEqual((browser.conversation(cid)["busy"], browser.conversation(cid)["unread"]), (False, True))
        browser.post("/c/read", {"conversation": cid})
        self.assertFalse(browser.conversation(cid)["unread"])

        session = browser.get(f"/c/info?conversation={cid}")
        self.assertEqual((session["bound"], session["backend"], session["cwd"], session["state"]),
                         (True, backend, cwd, "idle"))
        second = browser.send(cid, f"再来 {backend} 第二条")
        self.bot_message(browser, cid, f"完成：再来 {backend} 第二条", after=second)
        self.settled(browser, cid, second)
        self.assertEqual(browser.get(f"/c/info?conversation={cid}")["session_id"], session["session_id"])
        turns = self.wait_for("both turns in the CLI's own record", lambda: (
            lambda t: t if len(t) == 2 else None)(browser.get(f"/c/history?conversation={cid}")["turns"]))
        self.assertEqual([turn["user"] for turn in turns], [body["content"], f"再来 {backend} 第二条"])
        self.assertIn(f"完成：再来 {backend} 第二条", turns[1]["answer"])

        stored = browser.messages(cid)
        self.assertEqual(len([m for m in stored if m["from"] == "bot" and m["kind"] == "" and m["id"] > first]), 2,
                         stored)
        self.assertEqual(len([m for m in stored if m["kind"] == "progress"]), 2, stored)

    def test_claude(self) -> None:
        self.flow("claude")

    def test_codex(self) -> None:
        self.flow("codex")

    def test_antigravity(self) -> None:
        self.flow("antigravity")
