
from __future__ import annotations

from together.harness import PairCase

TEXT = "接口改好了，字段 total 改名 count。"


class Tell(PairCase):
    PEOPLE = (("ada", "owner"), ("ben", "member"))
    BACKENDS = ("claude", "codex")

    def tell_cards(self, browser, conversation: int) -> list[dict]:
        return [m for m in browser.messages(conversation) if m["kind"] == "tell"]

    def test_an_agent_proposes_the_owner_presses_and_the_other_conversation_answers(self) -> None:
        ada, ben = self.browser("ada"), self.browser("ben")
        back = self.conversation(ada, "ada", "claude", "后端")
        front = self.conversation(ada, "ada", "codex", "前端")
        his = self.conversation(ben, "ben", "claude", "ben 的事")
        quiet = len(ada.messages(front))

        _, answer = self.ask(ada, back, f"告诉前端一声 ZCBTELL[前端][{TEXT}]")
        self.assertIn("[agent-tell: 已提出，编号 1：用户同意后才会发给「前端」。", answer["content"],
                      self.explain("the command did not say that it proposed"))
        (card,) = self.tell_cards(ada, back)
        self.assertEqual(card["card"], {"number": 1, "to": "前端", "state": "waiting", "at": None, "why": None, "text": TEXT})
        self.assertEqual(card["from"], "bot")
        self.assertLess(card["id"], answer["id"])
        self.assertEqual(len(ada.messages(front)), quiet)
        status, refused = ben.json("POST", "/c/action", {"conversation": his, "action": "tell", "args": "ok 1"})
        self.assertEqual((status, refused["code"]), (403, "FORBIDDEN"))
        status, refused = ben.json("POST", "/c/send", {"conversation": his, "content": "/tell ok 1"})
        self.assertEqual((status, refused["code"]), (403, "FORBIDDEN"))
        _, theirs = self.ask(ben, his, f"也告诉一声 ZCBTELL[前端][{TEXT}]")
        self.assertIn("[agent-tell: 这个会话不是这台 Bot 的机主的，用不了 `agent-tell`", theirs["content"])
        self.assertEqual(self.tell_cards(ben, his), [])
        self.assertEqual(len(ada.messages(front)), quiet)
        self.assertEqual(self.tell_cards(ada, back)[0]["card"]["state"], "waiting")

        events = self.events(ada)
        pressed = ada.post("/c/action", {"conversation": back, "action": "tell",
                                         "args": f"ok {card['card']['number']} @{card['id']}"})["id"]
        line = self.message(ada, back, pressed)
        self.assertEqual((line["kind"], line["action"], line["content"]), ("action", "tell", f"/bot tell ok 1 @{card['id']}"))
        sent = self.wait_for("the card to say that it was sent", lambda: next(
            (m for m in self.tell_cards(ada, back) if m["card"]["state"] == "sent"), None))
        self.assertEqual((sent["id"], sent["card"]["number"], sent["card"]["to"]), (card["id"], 1, "前端"))
        self.assertRegex(sent["card"]["at"], r"^\d\d:\d\d$")
        update = self.wait_for("the update event of the card", lambda: next(
            (data for data in events.all("update") if data["id"] == card["id"] and data.get("kind") == "tell"), None))
        self.assertEqual(update["card"]["state"], "sent")
        told = self.bot_message(ada, front, "**📨 来自「后端」**")
        self.assertTrue(told["content"].endswith(f"\n\n```\n{TEXT}\n```"), told["content"])
        self.assertEqual(told["kind"], "")
        answered = self.wait_for("the other conversation's answer", lambda: next(
            (m for m in ada.messages(front) if m["id"] > told["id"] and m["from"] == "bot" and m["kind"] == ""
             and "Bot 转交：下面是会话「后端」的 agent 写给你的话" in m["content"]), None))
        self.assertIn(TEXT, answered["content"])
        self.wait_for("the outcome mark on the card that stands for the message", lambda: "check" in self.message(
            ada, front, told["id"])["reactions"])
        again = ada.post("/c/action", {"conversation": back, "action": "tell", "args": "ok 1"})["id"]
        self.assertIn("第 1 条已经处理过了（已发送", self.bot_message(ada, back, "已经处理过了", after=again)["content"])
        self.assertEqual(len([m for m in ada.messages(front) if m["content"].startswith("**📨 来自")]), 1)
        _, answer = self.ask(ada, back, "再告诉一声 ZCBTELL[前端][这一条不用发]")
        self.assertIn("已提出，编号 2", answer["content"])
        after = len(ada.messages(front))
        second = next(m for m in self.tell_cards(ada, back) if m["card"]["number"] == 2)
        status, refused = ada.json("POST", "/c/action", {"conversation": back, "action": "tell", "args": f"ok 2 @{answer['id']}"})
        self.assertEqual((status, refused["code"]), (400, "BAD_REQUEST"))
        wrong = ada.post("/c/action", {"conversation": back, "action": "tell", "args": f"ok 2 @{card['id']}"})["id"]
        self.assertIn("不是第 2 条自己的卡片", self.bot_message(ada, back, "自己的卡片", after=wrong)["content"])
        self.assertEqual(len(ada.messages(front)), after)
        ada.post("/c/action", {"conversation": back, "action": "tell", "args": f"no 2 @{second['id']}"})
        declined = self.wait_for("the card to say that it was not sent", lambda: next(
            (m for m in self.tell_cards(ada, back) if m["card"]["number"] == 2 and m["card"]["state"] == "not_sent"), None))
        self.assertEqual(declined["card"]["why"], "你选了不发")
        self.assertEqual(len(ada.messages(front)), after)
