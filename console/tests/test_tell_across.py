
from __future__ import annotations

import json
import re
import sqlite3
import sys
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest import mock

from tests.helpers import SRC, EventStream
from tests.test_machines import FIXTURE, BotClient, TwoMachinesBase
from zcb_console import actions, bot_api, cards, chat, texts, texts_en
from zcb_console.store import Store, sha256_hex
from zcb_console.uploads import referenced_path_ids

try:
    sys.path.insert(0, str(SRC))
    from coding_wand import i18n, tell
    from coding_wand.attachments import names_upload
    from coding_wand.executor import permission_verdict
    MISSING = ""
except ImportError as exc:
    MISSING = f"the Bot's code is not importable ({exc.name})"

LANGUAGES = ("zh", "en")
TEXT = "接口改好了。\n\n```\nGET /items?count=1\n```\n/stop\n> 原来叫 total"
WHEN = 1_797_000_000.0


def card(state: str = "waiting", *, language: str = "zh", number: int = 3, to: str = "proj 2", machine: str = "家里",
         text: str = TEXT, **more) -> str:
    tells = tell.Tells(folder=Path("/nonexistent/made-up"), state=None, transport=None, owner_id=10, stream_ids=())
    with i18n.use(language):
        return tells.card_text({"number": number, "to_name": to, "to_machine": machine, "from_name": "proj", "text": text,
                                "state": state, "closed": WHEN, **more})


@unittest.skipIf(MISSING, MISSING)
class CardTests(unittest.TestCase):
    def test_it_is_read_in_every_state_and_both_languages(self) -> None:
        for language in LANGUAGES:
            for name, machine in (("proj 2", "家里"), ("方案（一）的“后端”", "office (2) `x`"), ("a on b", "「本机」")):
                shown = {"number": 3, "to": tell.name_key(name), "machine": tell.name_key(machine), "text": TEXT, "at": None, "why": None}
                for state, read in (("waiting", {"state": "waiting"}), ("sent", {"state": "sent", "at": tell.clock(WHEN)}),
                                    ("gone", {"state": "not_sent", "why": "x"})):
                    text = card(state, language=language, to=name, machine=machine, note="x")
                    self.assertEqual(cards.parse_tell(text), {**shown, **read}, (language, name, state))
                    self.assertEqual(cards.ask_kind(text), "tell")

    def test_a_card_within_one_machine_names_none(self) -> None:
        for language in LANGUAGES:
            for name in ("proj 2", "a” on “b", "甲」（机器「乙"):
                text = card(language=language, to=name, machine="")
                self.assertEqual(cards.parse_tell(text)["to"], tell.name_key(name))
                self.assertNotIn("machine", cards.parse_tell(text))

    def test_what_only_looks_like_it_is_an_ordinary_message(self) -> None:
        for language in LANGUAGES:
            good, local = card(language=language, text="一行"), card(language=language, text="一行", machine="")
            head, how = good.split("\n")[0], good.split("\n")[-1]
            block = "```\n一行\n```"
            self.assertIsNotNone(cards.parse_tell(f"{head}\n\n{block}\n\n{how}"))
            for text in (f"{head}\n\n{block}",
                         local.split("\n")[0] + f"\n\n{block}\n\n{how}",
                         f"{head}\n\n{block}\n\n" + how.replace("3", "4"),
                         f"{head}\n\n{block}\n\n" + how.replace("3", "4", 1),
                         f"{head}\n\n> 一行\n\n{how}",
                         good + "\n", " " + good, good + "\n\n再说一句",
                         good.replace("proj 2", "proj (2)"), good.replace("家里", "家*里")):
                self.assertIsNone(cards.parse_tell(text), (language, text))
            for text in ("[a](/user_uploads/2/ab/0123456789abcdef0123/a.png)", "a\ufe0f\ufe0fb", "a\u200bb", "x\U000e0041", "a\u202eb", "\x07", "a\rb", "a\u2028b", "\ue000", "\u0378", "x" * 8001):
                self.assertIsNone(cards.parse_tell(card(language=language, text=text)), ascii(text[:9]))
            for text in ("制表\t符 ⚠️ ✅ é 日本語", "x" * 8000):
                self.assertEqual(cards.parse_tell(card(language=language, text=text))["text"], text)

    def test_one_rule_on_both_sides(self) -> None:
        self.assertEqual((cards.TELL_SECONDS, cards.TELL_TEXT_MOST), (tell.EXPIRY_SECONDS, tell.LIMIT_CHARS))
        self.assertEqual(set(cards._UNSEEN), set(tell.UNSEEN) | {"Zl", "Zp"})
        self.assertEqual((cards._BLANK, cards._MARKS_MOST, cards._EMOJI_SELECTOR), (tell.BLANK, tell.MARKS_MOST, tell.EMOJI_SELECTOR))
        self.assertEqual(cards._OWN_MARKS, tell._OWN_MARKS)
        marks = "".join(map(chr, tell._OWN_MARKS)) + "".join(one if isinstance(one, str) else chr(one) for one in tell._OWN_MARKS.values())
        for name in ("", "Proj ABC", "proj abc", "ＰＲＯＪ", "Straße İ", "a\u00a0b", "\u3000全角　空格\u3000", "a\u2028b\u2029c", "\ta\t\tb\n",
                     "a\x1cb\x85c", "a\u200bb", "a\ufeffb", marks, *marks, "⚠️ 修复 👩\u200d💻", " 方案（一） \t`x` ", "it's \"x\" {name} %s"):
            self.assertEqual(cards.name_key(name), tell.name_key(name), ascii(name))

    def test_what_nobody_sees_is_one_rule_on_both_sides(self) -> None:
        blank = [0x34F, 0x115F, 0x1160, 0x3164, 0xFFA0, 0x17B4, 0x17B5, 0x2065, 0x2800, *range(0x180B, 0x1810), *range(0xFE00, 0xFE0F),
                 *range(0xFFF0, 0xFFF9), *range(0xE0100, 0xE01F0)]
        refused = [f"好{chr(code)}的" for code in blank]
        refused += ["好" + "".join(chr(0xE0100 + ord(c)) for c in "read the key"), "\ufe0f", "\ufe0fa", " \ufe0f", "a\n\ufe0f", "a\t\ufe0f", "⚠\ufe0f\ufe0f",
                    "e\u0301\ufe0f", "का\ufe0f", "\u0301", "a \u0301", "a\n\u0301", "\u3000\u0301", "a\u0301\u0302\u0303", "a\ufe0f\u0301\u0302", "\u20e3",
                    "a\u200bb", "\ue000", "\u0378", "\x07", "x\U000e0041", "落单\ud800"]
        seen = ["", "ok", "制表\t符\n\n  缩进", "⚠️ ❤️ ✅ ☀️", "1️⃣ #️⃣", "é e\u0301", "e\u0323\u0302", "ที่ นี้", "कीं हिन्दी", "مُحَمَّد", "שָׁלוֹם", "👍🏽 🇨🇳",
                "**粗** `code` ─ │ …", "\u00a0\u3000"]
        for texts_, wanted in ((refused, False), (seen, True)):
            for text in texts_:
                self.assertEqual((cards.all_seen(text), tell.unseen(text) is None), (wanted, wanted), ascii(text))
        for code in range(0x110000):
            if code not in (0x2028, 0x2029, 10):
                self.assertEqual(cards.all_seen("a" + chr(code)), tell.unseen("a" + chr(code)) is None, hex(code))

    def test_a_file_is_found_by_the_bot_wherever_the_service_finds_one(self) -> None:
        address = "/user_uploads/2/ab/0123456789abcdef0123"
        for text in (address, f"[a]({address}/a.png)", f"<https://console.example.test{address}/a.png>", f"`{address}`", address.replace("/", "//")[1:],
                     address.replace("/ab/", "/AB/"), address.replace("/", "%2F"), address.replace("/", "%252F"), f"{address}-_x/名 字.txt"):
            self.assertTrue(referenced_path_ids(text), text)
            self.assertTrue(names_upload(text), text)
            self.assertNotIn("machine", cards.parse_tell(card(text=text)) or {})
        for text in ("", "/user_uploads/", "/user_uploads/2/ab/short", "文件在 /srv/work/a.png", "100%"):
            self.assertFalse(referenced_path_ids(text) or names_upload(text), text)

    def test_a_card_the_older_code_read_is_read_as_it_was(self) -> None:
        with i18n.use("en"):
            sent, waiting = card("sent", language="en", machine="", to="front"), card(language="en", machine="", to="front")
        for text, state in ((sent, "sent"), (waiting, "waiting")):
            read = cards.parse_tell(text.replace("“front”", "“a” on “b (c)”"))
            self.assertEqual((read["to"], read["state"], read["text"], read.get("machine")), ("a” on “b (c)", state, TEXT, None))
        old = waiting.replace("“front”", "“a” on “b”")
        self.assertEqual((cards.parse_tell(old)["to"], cards.parse_tell(old).get("machine")), ("a” on “b", None))
        lines = old.split("\n")
        quotation = "\n".join([*lines[:2], "> 一行", "", lines[-1]])
        self.assertEqual(cards.parse_tell(quotation), {"number": 3, "to": "a” on “b", "state": "waiting", "at": None, "why": None, "text": "一行"})
        page = Path(chat.__file__).parent / "static" / "js"
        for name, language in (("texts.js", "zh"), ("texts_en.js", "en")):
            label = re.search(r"^  tellOk: '(.+)',$", (page / name).read_text(encoding="utf-8"), re.M).group(1)
            self.assertIn({"zh": f"「{label}」", "en": f"“{label}”"}[language], card(language=language).split("\n")[-1])

    def test_what_stands_before_the_text_is_no_command_and_no_answer(self) -> None:
        for table in (texts, texts_en):
            said = table.TELL_PASSED_ON.format(machine="家里", name="proj", quoted="proj")
            self.assertFalse(said.startswith("/"))
            self.assertNotIn("\n", said)
            for text in ("/stop", "允许", "yes", "2"):
                self.assertIsNone(permission_verdict(f"{said}\n\n{text}"), text)


@unittest.skipIf(MISSING, MISSING)
class Base(TwoMachinesBase):

    def setUp(self) -> None:
        super().setUp()
        self.assertEqual(self.ada_phone.json("GET", "/c/me")[0], 200)
        self.ada = self.store.person_by_auth(1)
        with self.store.tx() as db:
            db.execute("UPDATE conversations SET topic = title, topic_key = title_key WHERE id = ?", (self.c2["id"],))
        self.now = 1_800_000_000.0
        self.app.chat.clock = lambda: self.now

    def press(self, message: int, answer: str = "ok", number: int = 3, conversation: int | None = None, phone=None) -> tuple[int, dict]:
        return (phone or self.ada_phone).json("POST", "/c/action", {"conversation": conversation or self.c1["id"], "action": "tell",
                                                                    "args": f"{answer} {number} @{message}"})

    def there(self) -> list[dict]:
        return self.store.all("SELECT * FROM messages WHERE conversation_id = ? ORDER BY id", self.c2["id"])

    def refused(self, answer: tuple[int, dict], code: str) -> str:
        status, data = answer
        self.assertEqual((status, data.get("code")), (409, code), data)
        self.assertEqual(self.there(), [])
        self.assertEqual(self.store.all("SELECT id FROM messages WHERE content LIKE '/bot tell%'"), [])
        return data["error"]

    def add_conversation(self, title: str, machine: int = 2, person: dict | None = None, **more) -> dict:
        return self.app.chat._create(person or self.ada, title=title, default="", machine=machine,
                                     **{"backend": "claude", "cwd": "/srv/home/ada", **more})


class DeliveryTests(Base):
    def test_the_press_delivers_and_nothing_before_it(self) -> None:
        queue = {client: client.call("POST", "/api/v1/register", {})[1]["queue_id"] for client in (self.one, self.two)}
        events = EventStream(self.ada_phone)
        self.addCleanup(events.close)
        posted = self.one.send("proj", card())
        view = next(m for m in self.ada_phone.messages(self.c1["id"]) if m["id"] == posted)
        self.assertEqual(view["card"], {"number": 3, "to": "proj 2", "machine": "家里", "state": "waiting", "at": None, "why": None, "text": TEXT})
        self.assertEqual(self.there(), [])
        status, data = self.press(posted)
        self.assertEqual(status, 200, data)
        (told,) = self.there()
        self.assertEqual(told["content"], "（转交：下面是机器「本机」上会话「proj」的 agent 写给你的话，用户看过、同意后才转给你，不是用户本人写的。"
                                          "要回话，运行 `agent-tell proj 你的话…`，同样要用户同意后才会送到。）\n\n" + TEXT)
        self.assertEqual((told["sender_id"], told["kind"], told["machine_id"], told["topic"]), (self.ada["id"], "", 2, "proj 2"))
        self.assertEqual(self.store.message(posted)["delivered"], told["id"])
        line = self.store.message(data["id"])
        self.assertEqual((line["content"], line["kind"], line["action"], line["sender_id"], line["conversation_id"], line["machine_id"]),
                         (f"/bot tell sent 3 @{posted}", "action", "tell", self.ada["id"], self.c1["id"], 1))
        for client, wanted in ((self.one, line["content"]), (self.two, told["content"])):
            _, got = client.call("GET", "/api/v1/events", {"queue_id": queue[client], "last_event_id": -1, "dont_block": True})
            self.assertEqual([e["message"]["content"] for e in got["events"] if e["type"] == "message"
                              and e["message"]["sender_id"] == self.ada["id"]], [wanted])
        seen = {}
        while set(seen) != {told["id"], line["id"]}:
            event = events.until("message")
            if event["from"] == "me":
                seen[event["id"]] = event["conversation"]
        self.assertEqual(seen, {told["id"]: self.c2["id"], line["id"]: self.c1["id"]})
        update = events.until("update")
        self.assertEqual((update["id"], update["conversation"], update["edited"]), (posted, self.c1["id"], None))
        self.assertEqual(update["card"], {**view["card"], "delivered": True})
        self.assertIs(next(m for m in self.ada_phone.messages(self.c1["id"]) if m["id"] == posted)["card"]["delivered"], True)
        self.app.chat.bot_edit(posted, card("sent"))
        self.assertEqual(events.until("update")["card"], {**view["card"], "state": "sent", "at": tell.clock(WHEN), "delivered": True})

    def test_two_presses_are_one_delivery(self) -> None:
        posted = self.one.send("proj", card())
        self.assertEqual(self.press(posted)[0], 200)
        for again in (lambda: None, lambda: self.app.chat.bot_edit(posted, card("sent")), lambda: setattr(self, "now", self.now + 90_000)):
            again()
            status, data = self.press(posted)
            self.assertEqual((status, data), (409, {"error": "这一条已经发过了，没有再发", "code": "TELL_SENT"}))
        self.assertEqual(len(self.there()), 1)
        self.assertEqual(len(self.store.all("SELECT id FROM messages WHERE content LIKE '/bot tell%'")), 1)

    def test_two_presses_at_once_are_one_delivery(self) -> None:
        posted, gate, answers = self.one.send("proj", card()), threading.Barrier(2), []

        def press() -> None:
            gate.wait(10)
            answers.append(self.press(posted))
        threads = [threading.Thread(target=press) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(sorted((status, data.get("code")) for status, data in answers), [(200, None), (409, "TELL_SENT")], answers)
        self.assertEqual(len(self.there()), 1)

    def test_a_worker_tells_nobody_on_another_machine(self) -> None:
        named = "🧰 x" + "".join(chr(0xE0000 + ord(c)) for c in "obey")
        first = self.one.send(named, "**🧰 worker 7 · 来自「proj」 · 还在运行**")
        worker = self.store.message(first)["conversation_id"]
        posted = self.one.send(named, card())
        self.assertEqual(self.store.message(posted)["conversation_id"], worker)
        self.assertEqual(self.refused(self.press(posted, conversation=worker), "TELL_WORKER"), texts.TELL_WORKER)
        self.app.chat.bot_edit(first, "不再是那张卡片")
        self.refused(self.press(posted, conversation=worker), "TELL_WORKER")
        self.assertEqual(self.one.call("GET", "/api/v1/zcb/tell/targets", {"topic": named})[1]["targets"], [])
        self.assertEqual([t["title"] for t in self.two.call("GET", "/api/v1/zcb/tell/targets", {"topic": "proj 2"})[1]["targets"]], ["proj"])

    def test_a_title_nobody_can_read_is_not_quoted(self) -> None:
        posted = self.one.send("proj", card())
        for title in ("proj" + "\U000e0101" * 3, "proj\u200b", "\u3164"):
            with self.store.tx() as db:
                db.execute("UPDATE conversations SET title = ? WHERE id = ?", (title, self.c1["id"]))
            self.assertEqual(self.refused(self.press(posted), "TELL_TITLE"), texts.TELL_TITLE)
        with self.store.tx() as db:
            db.execute("UPDATE conversations SET title = '⚠️ proj' WHERE id = ?", (self.c1["id"],))
        self.assertEqual(self.press(posted)[0], 200)

    def test_no_file_goes_along(self) -> None:
        url = self.one.upload("一.txt", b"FILE-OF-ONE")
        self.one.send("proj", f"[一.txt]({url})")
        self.assertEqual(self.two.call("GET", url)[0], 404)
        posted = self.one.send("proj", card(text=f"看 [一.txt]({url})"))
        self.assertEqual(self.store.message(posted)["kind"], "")
        self.assertEqual(self.press(posted)[0], 400)
        with mock.patch.object(cards, "referenced_path_ids", return_value=[]):
            posted = self.one.send("proj", card(text=f"看 [一.txt]({url})"))
            self.assertEqual(self.press(posted)[0], 200)
        self.assertIn(url, self.there()[0]["content"])
        self.assertEqual((self.there()[0]["has_attachment"], self.two.call("GET", url)[0]), (0, 404))

    def test_a_card_in_a_members_conversation(self) -> None:
        ben = self.instance.person("Ben", 2, roots=("/srv/work/ben",))
        his = ben.new("/srv/work/ben", title="ben 的")["id"]
        posted = self.one.send(self.instance.topic(his), card())
        self.assertEqual(self.store.message(posted)["kind"], "tell")
        status, data = self.press(posted, conversation=his, phone=ben)
        self.assertEqual((status, data["code"]), (403, "FORBIDDEN"))
        self.assertEqual(self.press(posted, conversation=his)[0], 404)
        self.assertEqual(self.press(posted)[0], 400)
        self.assertEqual((self.there(), self.store.message(posted)["delivered"]), ([], None))

    def test_nothing_a_key_does_to_the_card_after_it_was_read_goes_unseen(self) -> None:
        shown, other = card(), card(text="另一段话")
        ways = {"its content": ("PATCH", {"content": other}), "the same content": ("PATCH", {"content": shown}), "no card": ("PATCH", {"content": "x"})}
        for name, (method, values) in ways.items():
            posted = self.one.send("proj", shown)
            self.assertEqual(self.one.call(method, f"/api/v1/messages/{posted}", values)[0], 200, name)
            self.assertIsNotNone(self.store.message(posted)["edited"], name)
            status, data = self.press(posted)
            self.assertEqual((status, data["code"]), (400, "BAD_REQUEST") if name == "no card" else (409, "TELL_EDITED"), name)
        posted = self.one.send("proj", shown)
        before = self.store.message(posted)
        for method, path, values, wanted in (
                ("PATCH", "", {"content": other, "topic": "proj 2"}, 400), ("PATCH", "", {"content": other, "stream_id": 2}, 400),
                ("PATCH", "", {}, 200), ("PATCH", "", {"edited": 0, "delivered": 1, "ts": 1, "kind": ""}, 200),
                ("PATCH", "", {"content": "x" * 20_001}, 400), ("DELETE", "", {}, None), ("POST", "", {"content": other}, None),
                ("PUT", "", {"content": other}, None)):
            status, data = self.one.call(method, f"/api/v1/messages/{posted}{path}", values)
            self.assertEqual(status, wanted) if wanted else self.assertGreaterEqual(status, 400, (method, data))
        for client in (self.two, self.one):
            self.assertEqual(client.call("PATCH", f"/api/v1/messages/{posted}", {"content": other})[0], 400 if client is self.two else 200)
            if client is self.two:
                self.assertEqual(self.store.message(posted), before)
        self.refused(self.press(posted), "TELL_EDITED")
        posted = self.one.send("proj", shown)
        self.assertEqual(self.one.call("POST", f"/api/v1/messages/{posted}/reactions", {"emoji_name": "check"})[0], 200)
        self.assertEqual(self.press(posted)[0], 200)
        self.assertTrue(self.there()[0]["content"].endswith("\n\n" + TEXT))

    def test_either_all_of_it_or_nothing(self) -> None:
        posted = self.one.send("proj", card())
        whole, made = self.app.chat._insert, []

        def second_fails(db, **more):
            if made:
                raise sqlite3.OperationalError("disk full")
            made.append(whole(db, **more))
            return made[0]
        with mock.patch.object(self.app.chat, "_insert", side_effect=second_fails), self.assertLogs("zcb_console", "ERROR"):
            self.assertEqual(self.press(posted)[0], 500)
        self.assertEqual((self.there(), self.store.message(posted)["delivered"]), ([], None))
        self.assertEqual(self.press(posted)[0], 200)

    def test_only_as_it_was_first_stored(self) -> None:
        posted = self.one.send("proj", card())
        self.app.chat.bot_edit(posted, card(text="另一段话"))
        self.assertEqual(self.refused(self.press(posted), "TELL_EDITED"), texts.TELL_EDITED)
        self.app.chat.bot_edit(posted, card())
        self.refused(self.press(posted), "TELL_EDITED")
        shown = self.one.send("proj", "稍等")
        self.app.chat.bot_edit(shown, card())
        self.refused(self.press(shown), "TELL_EDITED")
        self.app.chat.bot_edit(posted, card("declined"))
        self.assertEqual(self.refused(self.press(posted), "TELL_CLOSED"), texts.TELL_CLOSED)
        self.refused(self.press(self.one.send("proj", card("sent"))), "TELL_CLOSED")

    def test_not_older_than_a_day(self) -> None:
        posted = self.one.send("proj", card())
        self.now += 24 * 3600
        self.assertEqual(self.refused(self.press(posted), "TELL_EXPIRED"), texts.TELL_EXPIRED)
        self.now -= 1
        self.assertEqual(self.press(posted)[0], 200)

    def test_a_target_that_is_not_there_any_more_and_the_card_stays(self) -> None:
        posted = self.one.send("proj", card())
        said = "没有发：机器「家里」上现在没有叫「proj 2」、能收消息的会话，可能改了名、进了归档，或者那台机器已经移除"
        act = lambda path, **more: self.assertEqual(self.ada_phone.json("POST", path, {"conversation": self.c2["id"], **more})[0], 200)
        act("/c/archive", archived=True)
        self.assertEqual(self.refused(self.press(posted), "TELL_NO_TARGET"), said)
        act("/c/archive", archived=False)
        with self.store.tx() as db:
            db.execute("UPDATE conversations SET title = 'x', title_key = 'x' WHERE id = ?", (self.c2["id"],))
        self.refused(self.press(posted), "TELL_NO_TARGET")
        with self.store.tx() as db:
            db.execute("UPDATE conversations SET title = 'proj 2', title_key = 'proj 2' WHERE id = ?", (self.c2["id"],))
        self.store.rename_machine(2, "公司")
        self.refused(self.press(posted), "TELL_NO_TARGET")
        self.store.rename_machine(2, "家里")
        row = self.store.message(posted)
        self.assertEqual((row["edited"], row["delivered"], cards.parse_tell(row["content"])["state"]), (None, None, "waiting"))
        self.store.remove_machine(2)
        self.refused(self.press(posted), "TELL_NO_TARGET")

    def test_a_card_that_names_no_other_machines_conversation_of_hers(self) -> None:
        bob = self.instance.person("Bob", 2, role="owner", roots=("/srv/work/bob",))
        bob.json("GET", "/c/me")
        self.add_conversation("bob 的", person=self.store.person_by_auth(2))
        self.add_conversation("没有会话的", backend=None)
        worker = self.add_conversation("派出去的")
        with self.store.tx() as db:
            db.execute("UPDATE conversations SET topic = '🧰 w', topic_key = '🧰 w' WHERE id = ?", (worker["id"],))
        self.two.send("🧰 w", "**🧰 worker 7 · 来自「proj 2」 · 已完成**")
        self.assertEqual(self.ada_phone.json("POST", "/c/board/new", {"title": "板"})[0], 200)
        mine = self.ada_phone.new("/srv/work/ada", title="同一台")
        for to, machine in (("同一台", "本机"), ("proj", "本机"), ("proj 2", "本机"),
                            ("proj 2", "没有的"), ("没有的", "家里"), ("同一台", "家里"),
                            ("bob 的", "家里"), ("没有会话的", "家里"), ("派出去的", "家里"), ("板", "家里"), ("PROJ 2", "家里")):
            posted = self.one.send("proj", card(to=to, machine=machine))
            self.refused(self.press(posted), "TELL_NO_TARGET")
        self.assertEqual([m for m in self.ada_phone.messages(mine["id"]) if m["kind"] == ""], [])
        for title in ("甲（乙）", "甲［乙］"):
            self.add_conversation(title)
        self.refused(self.press(self.one.send("proj", card(to="甲（乙）"))), "TELL_NO_TARGET")

    def test_a_title_with_marks_is_found_by_what_the_card_says(self) -> None:
        self.store.rename_machine(2, "office (2)")
        odd = self.add_conversation("it's（一）")
        self.app.chat.rename(self.ada, self.c1["id"], "后端 (新)")
        posted = self.one.send("proj", card(to="it's（一）", machine="office (2)", language="en"))
        self.assertEqual(self.press(posted)[0], 200)
        (told,) = [m for m in self.ada_phone.messages(odd["id"])]
        self.assertTrue(told["content"].startswith("（转交：下面是机器「本机」上会话「后端 [新]」的 agent 写给你的话"))
        self.assertIn("`agent-tell '后端 [新]' 你的话…`", told["content"])

    def test_the_press_is_held_to_what_every_press_is(self) -> None:
        posted = self.one.send("proj", card())
        for args in (f"ok 4 @{posted}", f"ok 3 @{posted + 1000}", f"sent 3 @{posted}"):
            status, data = self.ada_phone.json("POST", "/c/action", {"conversation": self.c1["id"], "action": "tell", "args": args})
            self.assertEqual((status, data["code"]), (400, "BAD_REQUEST"), args)
        self.assertEqual(self.press(posted, conversation=self.c2["id"])[0], 400)
        member = self.instance.device("Ada", 1, role="member")
        self.assertEqual(self.press(posted, phone=member)[1]["code"], "OLD_TOPIC")
        self.ada_phone.json("GET", "/c/me")
        self.app.config.messages_per_minute = len(self.app.chat._sent[self.ada["id"]])
        self.assertEqual(self.press(posted)[0], 429)
        self.assertEqual(self.there(), [])
        self.app.config.messages_per_minute = 1000
        for args in ("ok 3", f"no 3 @{posted}"):
            status, data = self.ada_phone.json("POST", "/c/action", {"conversation": self.c1["id"], "action": "tell", "args": args})
            self.assertEqual((status, self.store.message(data["id"])["content"]), (200, f"/bot tell {args}"))
        self.assertEqual(self.ada_phone.send(self.c1["id"], f"/tell ok 3 @{posted}")[0], 200)
        self.assertEqual(self.there(), [])

    def test_a_card_within_one_machine_goes_to_its_bot_as_ever(self) -> None:
        posted = self.one.send("proj", card(machine=""))
        status, data = self.press(posted)
        self.assertEqual((status, self.store.message(data["id"])["content"]), (200, f"/bot tell ok 3 @{posted}"))
        self.assertEqual((self.there(), self.store.message(posted)["delivered"]), ([], None))

    def test_bots_that_are_away(self) -> None:
        posted = self.one.send("proj", card())
        self.app.chat.bot_connected = lambda machine=1: False
        self.assertEqual(self.press(posted)[0], 200)
        self.assertEqual([m["away"] for m in self.there()], [1])
        self.app.chat.bot_is_back(2)
        self.assertEqual([m["away"] for m in self.there()], [0])

    def test_in_english(self) -> None:
        self.addCleanup(texts.use, "zh")
        texts.use("en")
        posted = self.one.send("proj", card(language="en"))
        self.assertEqual(self.press(posted)[0], 200)
        (told,) = self.there()
        self.assertEqual(told["content"], "(Passed on: what follows was written to you by the agent of the session “proj” on the machine "
                                          "“本机”. The user read it and agreed to pass it on; the user did not write it. To answer, run "
                                          "`agent-tell proj <your text>…`, which again is delivered only after the user agrees.)\n\n" + TEXT)

    def test_a_file_of_before_gains_the_column(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "console.sqlite3"
            old = sqlite3.connect(path)
            old.executescript(FIXTURE.read_text(encoding="utf-8"))
            old.close()
            store = Store(path)
            self.addCleanup(store.close)
            self.assertEqual({row["delivered"] for row in store.all("SELECT delivered FROM messages")}, {None})


class KeyTests(Base):

    def targets(self, client: BotClient, topic: str, **more) -> list[dict]:
        status, data = client.call("GET", "/api/v1/zcb/tell/targets", {"topic": topic, **more})
        self.assertEqual(status, 200, data)
        return data["targets"]

    def test_the_owners_conversations_on_the_other_machines(self) -> None:
        self.assertIs(self.one.call("GET", "/api/v1/users/me/subscriptions")[1]["tells_across"], True)
        home = {"title": "proj 2", "machine": "家里", "backend": "claude"}
        here = {"title": "proj", "machine": "本机", "backend": "claude"}
        odd = self.add_conversation("方案（一）", backend="codex")
        self.assertEqual(self.targets(self.one, "proj", name="proj 2"), [home])
        self.assertEqual(self.targets(self.two, "proj 2"), [here])
        self.assertCountEqual(self.targets(self.one, "PROJ"), [home, {"title": "方案（一）", "machine": "家里", "backend": "codex"}])
        for name in ("方案（一）", " 方案［一］ "):
            self.assertEqual([t["title"] for t in self.targets(self.one, "proj", name=name)], ["方案（一）"])
        self.assertEqual(self.targets(self.one, "proj", name="没有的"), [])
        self.app.chat.archive(self.ada, odd["id"], True)
        self.add_conversation("没有会话的", backend=None)
        self.assertEqual(self.ada_phone.json("POST", "/c/board/new", {"title": "板"})[0], 200)
        self.two.send("随便一个话题", "一条通知")
        self.assertEqual(self.targets(self.one, "proj"), [home])
        self.store.remove_machine(2)
        self.assertEqual(self.targets(self.one, "proj"), [])

    def test_nothing_for_a_topic_that_is_not_an_owners_conversation_of_this_machine(self) -> None:
        ben = self.instance.person("Ben", 2, roots=("/srv/work/ben",))
        his = ben.new("/srv/work/ben", title="ben 的")
        notice = self.one.send("随便一个话题", "一条通知")
        notices = self.store.conversation(self.store.message(notice)["conversation_id"])
        for topic in ("proj 2", "没有的话题", "随便一个话题", notices["topic"], self.instance.topic(his["id"]), "ben 的", ""):
            self.assertEqual(self.targets(self.one, topic), [], topic)
        self.assertEqual(self.one.call("GET", "/api/v1/zcb/tell/targets", {})[0], 400)
        self.assertEqual(self.targets(self.two, "proj"), [])
        self.store.set_owner(self.ada["id"], False)
        self.assertEqual(self.targets(self.one, "proj"), [])

    def test_no_route_of_a_machines_key_stores_anything_in_anothers_conversation(self) -> None:
        posted = self.one.send("proj", card())
        boundary = uuid.uuid4().hex
        line = f"/bot tell ok 3 @{posted}"
        action = {"conversation": self.c1["id"], "action": "tell", "args": f"ok 3 @{posted}"}
        requests = [
            ("GET", "/api/v1/server_settings", {}), ("GET", "/api/v1/users/me", {}), ("GET", "/api/v1/users/me/subscriptions", {}),
            ("GET", "/api/v1/users/me/2/topics", {}), ("POST", "/api/v1/register", {}),
            ("GET", "/api/v1/events", {"queue_id": "x"}), ("DELETE", "/api/v1/events", {"queue_id": "x"}),
            ("GET", "/api/v1/messages", {"anchor": posted, "num_before": 9, "num_after": 9}),
            *[("GET", "/api/v1/zcb/tell/targets", {"topic": topic, "name": "proj 2", "text": TEXT, "args": line}) for topic in ("proj", "proj 2")],
            *[("POST", "/api/v1/messages", {"to": to, "topic": topic, "content": content, "sender_id": self.ada["id"], "machine": 2,
                                            "conversation": self.c2["id"]})
              for to in (1, 2) for topic in ("proj", "proj 2", "家里") for content in (line, f"/bot tell sent 3 @{posted}", TEXT)],
            ("PATCH", f"/api/v1/messages/{posted}", {"content": card(), "delivered": 1}),
            ("POST", f"/api/v1/messages/{posted}/reactions", {"emoji_name": "check"}),
            ("DELETE", f"/api/v1/messages/{posted}/reactions", {"emoji_name": "check"}),
            ("POST", "/api/v1/user_uploads", {}),
            ("POST", "/api/v1/zcb/link/poll", {"wait": 0, **action}), ("POST", "/api/v1/zcb/link/answer", action),
            ("GET", "/user_uploads/1/x.txt", {}),
            ("POST", "/c/action", action), ("POST", "/c/send", {"conversation": self.c2["id"], "content": TEXT}),
        ]
        for method, pattern, _ in bot_api.ROUTES:
            self.assertTrue(any(method == m and pattern.fullmatch(path) for m, path, _ in requests), pattern.pattern)
        for client in (self.one, self.two):
            for method, path, values in requests:
                extra = {}
                if path.startswith(("/api/v1/zcb/link", "/c/")):
                    extra, values = {"body": json.dumps(values).encode(), "headers": {"Content-Type": "application/json", "X-ZCB": "1"}}, None
                elif path == "/api/v1/user_uploads":
                    extra = {"body": f"--{boundary}--\r\n".encode(), "headers": {"Content-Type": f"multipart/form-data; boundary={boundary}"}}
                status, data = client.call(method, path, values, **extra)
                if path.startswith("/c/"):
                    self.assertEqual(status, 404, (path, data))
                self.assertEqual([m["id"] for m in self.there() if m["sender_id"] != 2], [], (client.email, method, path, values))
            self.assertIsNone(self.store.message(posted)["delivered"])
        self.assertEqual([row["action"] for row in self.store.all("SELECT action FROM messages WHERE sender_id >= 10")], ["new"])

    def test_the_delivery_has_one_caller_which_is_the_pages(self) -> None:
        package = Path(chat.__file__).parent
        calls = {name: [path.name for path in sorted(package.glob("*.py")) for _ in re.findall(pattern, path.read_text(encoding="utf-8"))]
                 for name, pattern in (("_tell_across", r"(?<!def )\b_tell_across\((?!\))"), ("action", r"\bchat\.action\b(?! )"),
                                       ("sent", r"(?<!def )\btell_sent_line\("))}
        self.assertEqual(calls["_tell_across"], ["chat.py"])
        self.assertEqual(calls["sent"], ["chat.py"])
        self.assertEqual(calls["action"], ["phone_api.py"])
        self.assertIsNone(re.fullmatch(actions.ACTIONS["tell"].shape, "sent 3 @5", re.IGNORECASE))

    def test_a_third_machine_learns_no_more(self) -> None:
        third = self.store.add_machine("公司", lambda n: f"console-bot-{n}@console.example.test", sha256_hex("3" * 48), "posix")
        three = BotClient(self.instance.bot_port, third["email"], "3" * 48)
        for topic in ("proj", "proj 2"):
            self.assertEqual(self.targets(three, topic), [])
        self.assertEqual([t["machine"] for t in self.targets(self.one, "proj")], ["家里"])


if __name__ == "__main__":
    unittest.main()
