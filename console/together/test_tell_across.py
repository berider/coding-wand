
from __future__ import annotations

import base64
import http.client
import json
import re
from typing import Any
from urllib.parse import urlencode

from together.harness import PairCase
from together.pair import OtherMachine, Pair, free_port, reached


class TellAcross(PairCase):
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
        self.wait_for("both machines connected", lambda: all(m["connected"] for m in self.ada.get("/c/me")["machines"]))

    def explain(self, what: str) -> str:
        return f"{super().explain(what)}\n--- the other machine's bot ---\n{self.other.logs()}"

    def here(self, title: str) -> int:
        return self.conversation(self.ada, "ada", "claude", title)

    def there(self, title: str) -> int:
        made = self.ada.new(str(self.other.work / "ada" / "proj"), "claude", title=title, machine=self.other.machine_id)
        self.bot_message(self.ada, made["id"], "已新建")
        return made["id"]

    def cards(self, conversation: int) -> list[dict[str, Any]]:
        return [m for m in self.ada.messages(conversation) if m["kind"] == "tell"]

    def proposed(self, conversation: int, to: str, text: str) -> dict[str, Any]:
        _, answer = self.ask(self.ada, conversation, f"告诉那边一声 ZCBTELL[{to}][{text}]")
        self.assertIn("[agent-tell: 已提出，编号 ", answer["content"], self.explain("the command did not say that it proposed"))
        return self.cards(conversation)[-1]

    def press(self, conversation: int, card: dict[str, Any], answer: str = "ok") -> tuple[int, dict[str, Any]]:
        return self.ada.json("POST", "/c/action", {"conversation": conversation, "action": "tell",
                                                   "args": f"{answer} {card['card']['number']} @{card['id']}"})

    def in_state(self, conversation: int, card: dict[str, Any], state: str) -> dict[str, Any]:
        return self.wait_for(f"the card to be {state}", lambda: next(
            (m for m in self.cards(conversation) if m["id"] == card["id"] and m["card"]["state"] == state), None))

    def call(self, pair: Pair, method: str, path: str, values: dict[str, Any]) -> tuple[int, Any]:
        rc = (pair.bot_dir / "keyfile").read_text()
        email, key = re.search(r"email=(.*)", rc).group(1).strip(), re.search(r"key=(.*)", rc).group(1).strip()
        headers = {"Authorization": "Basic " + base64.b64encode(f"{email}:{key}".encode()).decode()}
        query = urlencode({k: v if isinstance(v, str) else json.dumps(v) for k, v in values.items()})
        conn = http.client.HTTPConnection("127.0.0.1", pair.bot_port, timeout=30)
        try:
            if method == "GET":
                conn.request("GET", f"{path}?{query}", headers=headers)
            else:
                conn.request(method, path, body=query, headers={**headers, "Content-Type": "application/x-www-form-urlencoded"})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def test_the_text_reaches_the_other_machine_after_the_press_and_not_before(self) -> None:
        back, home = self.here("后端"), self.there("家里的活")
        text = "接口改好了，字段 total 改名 count。"
        self.here("文档")
        _, listed = self.ask(self.ada, back, "有谁 ZCBTELL[--list][]")
        names = listed["content"].partition("[agent-tell: ")[2]
        self.assertIn("文档\tClaude Code", names)
        self.assertIn("家里的活\tClaude Code\t机器「家里」", names)
        quiet = len(self.ada.messages(home))
        card = self.proposed(back, "家里的活", text)
        number = card["card"]["number"]
        self.assertEqual(card["card"], {"number": number, "to": "家里的活", "machine": "家里", "state": "waiting", "at": None, "why": None, "text": text})
        typed = self.ada.send(back, f"/tell ok {number}")
        self.assertIn("点它那张卡片上的「发送」", self.bot_message(self.ada, back, "转给另一台机器", after=typed)["content"])
        self.assertEqual(self.cards(back)[0]["card"]["state"], "waiting")
        self.assertEqual(len(self.ada.messages(home)), quiet)
        self.assertFalse(reached(self.other.home, text), "the other machine's CLI was given the text before the press")
        status, pressed = self.press(back, card)
        self.assertEqual(status, 200, pressed)
        told = self.wait_for("the owner's message over there", lambda: next(
            (m for m in self.ada.messages(home) if m["from"] == "me" and m["content"].endswith("\n\n" + text)), None))
        self.assertTrue(told["content"].startswith("（转交：下面是机器「本机」上会话「后端」的 agent 写给你的话"), told["content"])
        self.assertEqual(told["kind"], "")
        answered = self.wait_for("the other machine's answer", lambda: next(
            (m for m in self.ada.messages(home) if m["id"] > told["id"] and m["from"] == "bot" and m["kind"] == "" and text in m["content"]), None))
        self.assertIn("agent-tell '后端'", answered["content"])
        self.assertTrue(reached(self.other.home, text))
        sent = self.in_state(back, card, "sent")
        self.assertEqual((sent["card"]["machine"], sent["card"]["to"]), ("家里", "家里的活"))
        self.assertRegex(sent["card"]["at"], r"^\d\d:\d\d$")
        line = self.message(self.ada, back, pressed["id"])
        self.assertEqual((line["kind"], line["content"]), ("action", f"/bot tell sent {number} @{card['id']}"))
        status, again = self.press(back, card)
        self.assertEqual((status, again["code"]), (409, "TELL_SENT"))
        self.assertEqual(len([m for m in self.ada.messages(home) if m["content"].endswith("\n\n" + text) and m["from"] == "me"]), 1)
        self.assertEqual([m for m in self.ada.messages(back) if m["id"] > pressed["id"] and m["from"] == "bot"], [])
        reply = self.proposed(home, "后端", "收到，今晚改。")
        self.assertEqual((reply["card"]["to"], reply["card"]["machine"]), ("后端", "本机"))
        self.assertEqual([m for m in self.ada.messages(back) if "收到，今晚改" in m["content"]], [])
        self.assertEqual(self.press(home, reply)[0], 200)
        self.wait_for("the answer back here", lambda: next(
            (m for m in self.ada.messages(back) if m["from"] == "bot" and m["kind"] == "" and "收到，今晚改。" in m["content"]), None))

    def test_a_press_that_delivers_nothing_leaves_the_card(self) -> None:
        asking, target = self.here("改名前"), self.there("目标甲")
        card = self.proposed(asking, "目标甲", "给甲的话")
        self.ada.post("/c/rename", {"conversation": target, "title": "目标乙"})
        status, refused = self.press(asking, card)
        self.assertEqual((status, refused["code"]), (409, "TELL_NO_TARGET"))
        self.ada.post("/c/rename", {"conversation": target, "title": "目标甲"})
        self.ada.post("/c/archive", {"conversation": target, "archived": True})
        self.assertEqual(self.press(asking, card)[1]["code"], "TELL_NO_TARGET")
        self.ada.post("/c/archive", {"conversation": target, "archived": False})
        self.assertEqual(self.cards(asking)[0]["card"]["state"], "waiting")
        self.assertEqual(self.press(asking, card, "no")[0], 200)
        self.assertEqual(self.in_state(asking, card, "not_sent")["card"]["why"], "你选了不发")
        second = self.proposed(asking, "目标甲", "第二段话")
        content = next(m["content"] for m in self.ada.messages(asking) if m["id"] == second["id"])
        status, data = self.call(self.pair, "PATCH", f"/api/v1/messages/{second['id']}", {"content": content.replace("第二段话", "换掉的话")})
        self.assertEqual(status, 200, data)
        self.assertEqual(self.press(asking, second)[1]["code"], "TELL_EDITED")
        for number, machine in ((91, "本机"), (92, "没有的")):
            posted = self.call(self.pair, "POST", "/api/v1/messages", {"type": "stream", "to": 1, "topic": "改名前", "content":
                               content.replace("家里", machine).replace(f"第 {second['card']['number']} 条", f"第 {number} 条")
                               .replace(f"ok {second['card']['number']}", f"ok {number}").replace(f"no {second['card']['number']}", f"no {number}")})
            self.assertEqual(posted[0], 200, posted)
            forged = next(m for m in self.cards(asking) if m["id"] == posted[1]["id"])
            self.assertEqual(self.press(asking, forged)[1]["code"], "TELL_NO_TARGET")
        self.assertEqual([m for m in self.ada.messages(target) if m["content"].startswith("（转交")], [])
        for text in ("给甲的话", "第二段话", "换掉的话"):
            self.assertFalse(reached(self.other.home, text), text)

    def test_a_name_in_the_archive_here_does_not_hide_the_one_elsewhere(self) -> None:
        asking, old = self.here("问的人"), self.here("同名的")
        self.ada.post("/c/archive", {"conversation": old, "archived": True})
        self.there("同名的")
        _, answer = self.ask(self.ada, asking, "告诉一声 ZCBTELL[同名的][给谁的]")
        self.assertIn("[agent-tell: 叫「同名的」的会话不止一个：这台机器上有（可能在归档里），机器「家里」上也有", answer["content"])
        self.assertEqual(self.cards(asking), [])

    def test_a_machines_key_learns_the_names_for_its_own_conversation_alone(self) -> None:
        self.here("只在这边"), self.there("只在那边")
        ask = lambda pair, topic: self.call(pair, "GET", "/api/v1/zcb/tell/targets", {"topic": topic})
        status, data = ask(self.other, "只在那边")
        self.assertEqual(status, 200)
        self.assertIn({"title": "只在这边", "machine": "本机", "backend": "claude"}, data["targets"])
        for pair, topic in ((self.other, "只在这边"), (self.pair, "只在那边"), (self.other, "没有这个")):
            self.assertEqual(ask(pair, topic), (200, {"result": "success", "msg": "", "targets": []}))

    def test_zz_the_owner_agrees_while_the_target_is_away_and_while_the_asker_is(self) -> None:
        asking, target = self.here("等着的"), self.there("睡着的")
        first, second = self.proposed(asking, "睡着的", "醒来再看这句"), self.proposed(asking, "睡着的", "第二句也等")
        away = lambda number: next(m for m in self.ada.get("/c/me")["machines"] if m["id"] == number)["connected"] is False
        self.other.stop_bot()
        try:
            self.wait_for("machine 2 away", lambda: away(self.other.machine_id))
            self.assertEqual(self.press(asking, first)[0], 200)
            self.in_state(asking, first, "sent")
            waiting = next(m for m in self.ada.messages(target) if "醒来再看这句" in m["content"])
            self.assertTrue(waiting.get("bot_away"))
        finally:
            self.other.start_bot()
        self.wait_for("the answer once it is back", lambda: next(
            (m for m in self.ada.messages(target) if m["from"] == "bot" and m["kind"] == "" and "醒来再看这句" in m["content"]), None))
        self.pair.stop_bot()
        try:
            self.wait_for("machine 1 away", lambda: away(1))
            self.assertEqual(self.press(asking, second)[0], 200)
            shown = next(m for m in self.cards(asking) if m["id"] == second["id"])["card"]
            self.assertEqual((shown["state"], shown.get("delivered")), ("waiting", True))
            self.assertEqual(self.press(asking, second)[1]["code"], "TELL_SENT")
            self.wait_for("the answer with the asker away", lambda: next(
                (m for m in self.ada.messages(target) if m["from"] == "bot" and m["kind"] == "" and "第二句也等" in m["content"]), None))
        finally:
            self.pair.start_bot()
        self.in_state(asking, second, "sent")
        self.assertEqual(len([m for m in self.ada.messages(target) if m["from"] == "me" and "第二句也等" in m["content"]]), 1)
