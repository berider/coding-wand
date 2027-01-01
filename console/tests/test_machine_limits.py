
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from tests.helpers import ORIGIN, run_admin
from tests.test_machines import TwoMachinesBase
from zcb_console import asks, bot_api, cards, chat
from zcb_console import hub as hub_module
from zcb_console.hub import Hub
from zcb_console.store import Store

BIG = "字" * 20_000


class QueueInCharacters(unittest.TestCase):
    def test_a_queue_past_its_characters_is_dropped(self) -> None:
        hub = Hub()
        queue = hub.register(2)
        event = {"type": "message", "message": {"content": BIG}}
        fits = hub_module.MAX_QUEUE_CHARS // (20_000 + 100)
        for _ in range(fits - 5):
            hub.publish_bot(event, 2)
        self.assertTrue(queue.alive)
        self.assertLessEqual(queue.chars, hub_module.MAX_QUEUE_CHARS)
        for _ in range(10):
            hub.publish_bot(event, 2)
        self.assertFalse(queue.alive)
        self.assertIsNone(hub.poll(queue.queue_id, -1, block=False, timeout=0, machine=2))

    def test_a_poll_hands_out_what_fits_oldest_first_and_the_rest_next(self) -> None:
        hub = Hub()
        queue = hub.register(1)
        for n in range(10):
            hub.publish_bot({"type": "message", "n": n, "message": {"content": "x" * 1000}})
        first = hub.poll(queue.queue_id, -1, block=False, timeout=0, most_chars=3500)
        self.assertEqual([event["n"] for event in first], [0, 1, 2])
        second = hub.poll(queue.queue_id, first[-1]["id"], block=True, timeout=5, most_chars=3500)
        self.assertEqual([event["n"] for event in second], [3, 4, 5])
        self.assertEqual(len(hub.poll(queue.queue_id, second[-1]["id"], block=False, timeout=0, most_chars=10)), 1)
        self.assertEqual(len(hub.poll(queue.queue_id, second[-1]["id"], block=False, timeout=0)), 4)
        hub.poll(queue.queue_id, 9, block=False, timeout=0)
        self.assertEqual((len(queue.events), queue.chars), (0, 0))


class QueueThroughTheListener(TwoMachinesBase):
    def test_machine_twos_poll_is_cut_and_its_full_queue_dropped(self) -> None:
        status, data = self.two.call("POST", "/api/v1/register", {"event_types": ["message"]})
        self.assertEqual(status, 200, data)
        queue_id = data["queue_id"]
        self.addCleanup(setattr, bot_api, "MAX_ANSWER_CHARS", bot_api.MAX_ANSWER_CHARS)
        bot_api.MAX_ANSWER_CHARS = 100_000
        for n in range(12):
            self.two.send(self.c2["topic"], f"{n} " + "字" * 19_990)
        got, last = [], -1
        for _ in range(10):
            status, data = self.two.call("GET", "/api/v1/events",
                                         {"queue_id": queue_id, "last_event_id": last, "dont_block": True})
            self.assertEqual(status, 200, data.get("msg"))
            events = [event for event in data["events"] if event["type"] == "message"]
            if not events:
                break
            self.assertLessEqual(len(events), 5)
            got += [int(event["message"]["content"].split()[0]) for event in events]
            last = data["events"][-1]["id"]
        self.assertEqual(got, list(range(12)))
        self.addCleanup(setattr, hub_module, "MAX_QUEUE_CHARS", hub_module.MAX_QUEUE_CHARS)
        hub_module.MAX_QUEUE_CHARS = 100_000
        for n in range(6):
            self.two.send(self.c2["topic"], BIG)
        status, data = self.two.call("GET", "/api/v1/events", {"queue_id": queue_id, "last_event_id": last,
                                                                "dont_block": True})
        self.assertEqual((status, data["code"]), (400, "BAD_EVENT_QUEUE_ID"))


N = 20_000
ITEM = "**❓ 待你处理 · p**（1 件）\n\n**1.** ❓ "
CRAFTED = [
    ("worker card, 」 · ", chat.worker_card, "**🧰 worker 1 · 来自「" + "」 · " * (N // 4)),
    ("worker card, ” · ", chat.worker_card, "**🧰 worker 1 · of “" + "” · " * (N // 4)),
    ("tell card's head", cards.ask_kind, "**\U0001f4e8 第 1 条 · 转给「" + "」**（" * (N // 4)),
    ("tell card's head, English", cards.ask_kind, "**\U0001f4e8 No. 1 · for “" + "”** (" * (N // 4)),
    ("blank lines before a fold", cards.parse_ask, ITEM + "a" + "\n" * N + "**2.** b"),
    ("the two blank lines of the review", cards.parse_ask,
     "**❓ 待你处理 · p**（2 件）\n\n**1.** ❓ a" + "\n" * 19_900 + "**2.** ❓ b"),
    ("a reply verb and spaces", cards.parse_ask, ITEM + "reply" + " " * N + "x"),
    ("回复 and spaces", cards.parse_ask, ITEM + "回复" + " " * N + "x"),
    ("a reply verb, spaces, a colon, spaces", cards.parse_ask, ITEM + "reply" + " " * (N // 2) + ":" + " " * (N // 2)),
    ("a choice, a comma and spaces", cards.parse_ask, ITEM + "回复「a」," + " " * N + "x"),
    ("backticks after a code span", cards.parse_ask, ITEM + "``a" + "`" * (N - 3)),
    ("a list line of [", cards.parse_ask, ITEM + "x\n- " + "[" * N + "\n- b"),
    ("a list line of [a](", cards.parse_ask, ITEM + "x\n- " + "[a](" * (N // 4) + "\n- b"),
    ("runs of backticks, each shorter", cards.parse_ask,
     ITEM + "x\n- " + "".join("`" * k + "a" for k in range(199, 0, -1)) + "\n- b"),
]


class CardsInTime(unittest.TestCase):
    def test_each_crafted_text_is_read_in_well_under_a_tenth_of_a_second(self) -> None:
        for name, read, text in CRAFTED:
            started = time.perf_counter()
            read(text)
            took = time.perf_counter() - started
            self.assertLess(took, 0.05, f"{name}: {took:.3f} s for {len(text)} characters")

    def test_a_number_of_twenty_thousand_digits_is_no_card_and_no_error(self) -> None:
        digits = "1" * N
        self.assertIsNone(cards.parse_ask("**❓ 待你处理 · p**（" + digits + " 件）\n\n**1.** ❓ a"))
        self.assertIsNone(cards.parse_ask("**❓ 待你处理 · p**（1 件）\n\n**" + digits + ".** ❓ a"))
        card = cards.parse_ask(ITEM + "a\n*（进度第 " + digits + " 条 · 20:55）*")
        self.assertIsNone(card["items"][0]["entry"])
        self.assertEqual(cards.parse_progress("**p · 本轮进度**\n\n**" + digits + ". 进度**\nx")["entries"], [])
        self.assertEqual(cards.parse_progress("**p · 本轮进度**\n\n```spoiler 🔧 x\n**" + digits + ".** a\n```\n\n"
                                              "**1. 进度**\nx")["entries"][0]["n"], 1)

    def test_code_spans_are_paired_by_their_runs(self) -> None:
        self.assertEqual(cards._plain("use `a` and ``b`c`` then ```x``"), "use a and b`c then ```x``")
        self.assertEqual(cards.options_of("x\n- `rm -rf` no\n- ok `y`")[0], ["rm -rf no", "ok y"])
        self.assertEqual(cards._plain("[是](https://x.test/a) or [[x]](y) or [a [b](c)"), "是 or [[x]](y) or [a b")


class ListInTime(TwoMachinesBase):
    def test_machine_twos_crafted_cards_cost_the_owners_list_nothing(self) -> None:
        topic = self.c2["topic"]
        for n in range(5):
            card = self.two.send(f"🧰 w{n}", f"**🧰 worker 1 · 来自「{topic}」 · 还在运行**")
            status, data = self.two.call("PATCH", f"/api/v1/messages/{card}",
                                         {"content": "**🧰 worker 1 · 来自「" + "」 · " * 4_990})
            self.assertEqual(status, 200, data)
        self.two.send(topic, "**❓ 待你处理 · p**（2 件）\n\n**1.** ❓ a" + "\n" * 19_900 + "**2.** ❓ b")
        started = time.perf_counter()
        status, data = self.ada_phone.json("GET", "/c/conversations")
        took = time.perf_counter() - started
        self.assertEqual(status, 200, data)
        self.assertEqual(len(data["conversations"]), 2 + 5, [view["title"] for view in data["conversations"]])
        self.assertLess(took, 0.5, f"{took:.2f} s")


class TurnCards(TwoMachinesBase):
    def test_an_items_turn_is_read_from_its_newest_progress_cards_only(self) -> None:
        self.addCleanup(setattr, asks, "TURN_CARDS_MOST", asks.TURN_CARDS_MOST)
        asks.TURN_CARDS_MOST = 2
        ids = [self.app.chat.bot_send("proj", f"**p · 本轮进度**\n\n**{n}. 进度**\n说了 {n}\n\n*已记录。 · 回合 r1*")
               for n in (1, 2, 3)]
        said = asks._said_in_turn(self.store, self.c1["id"], "r1")
        self.assertEqual(said, {2: (ids[1], "说了 2"), 3: (ids[2], "说了 3")})


if __name__ == "__main__":
    unittest.main()


class RemovedName(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.dir = str(self.root / "instance")
        run_admin("init", "--dir", self.dir, "--public-origin", ORIGIN, "--phone-port", "0", "--bot-port", "0",
                  "--language", "zh")
        self.admin("add-machine", "家里", "--keyfile", str(self.root / "old"))
        self.store = Store(Path(self.dir) / "console.sqlite3")
        self.addCleanup(self.store.close)

    def admin(self, *argv: str) -> str:
        return run_admin(*argv[:1], "--dir", self.dir, *argv[1:])

    def failing(self, *argv: str) -> str:
        with self.assertRaises(AssertionError) as caught:
            self.admin(*argv)
        return str(caught.exception)

    def test_the_settings_add_machine_prints_can_be_pasted_as_they_are(self) -> None:
        import re

        import sys

        src = str(Path(__file__).resolve().parents[2] / "src")
        if src not in sys.path:
            sys.path.insert(0, src)
        from coding_wand.config import load_env_file

        said = self.admin("add-machine", "公司", "--keyfile", str(self.root / "work"))
        lines = [line.strip() for line in said.splitlines() if re.match(r"\s*WAND_[A-Z_]+=", line)]
        self.assertEqual(lines, ["WAND_CONSOLE_LINK=1", "WAND_NATIVE_SLASH=1", "WAND_ALLOWED_STREAM_IDS=1", "WAND_MAX_UPLOAD_MB=50"])
        pasted = self.root / "config.env"
        pasted.write_text("".join(line + "\n" for line in said.splitlines() if re.match(r"\s*WAND_[A-Z_]+=", line)), encoding="utf-8")
        self.assertEqual(load_env_file(pasted), {"WAND_CONSOLE_LINK": "1", "WAND_NATIVE_SLASH": "1",
                                                 "WAND_ALLOWED_STREAM_IDS": "1", "WAND_MAX_UPLOAD_MB": "50"})
        guide = (Path(__file__).resolve().parents[2] / "docs" / "CONSOLE.md").read_text(encoding="utf-8")
        for line in lines:
            self.assertIn(f"\n{line}\n", guide)

    def test_a_removed_machines_name_may_be_taken_again(self) -> None:
        self.admin("remove-machine", "家里")
        said = self.admin("add-machine", "家里", "--keyfile", str(self.root / "again"))
        self.assertIn("machine 3: 家里", said)
        self.assertEqual([(row["id"], row["name"], row["removed"] is not None) for row in self.store.machines()],
                         [(1, "本机", False), (2, "家里", True), (3, "家里", False)])
        self.assertEqual(self.store.machine_by_name("家里")["id"], 3)
        self.assertIn("taken", self.failing("add-machine", "家里", "--keyfile", str(self.root / "third")))
        listing = self.admin("list-machines").splitlines()
        self.assertRegex(listing[1], r"^ 2  家里  posix .* removed \d{4}-")
        self.assertRegex(listing[2], r"^ 3  家里  posix ")
        self.admin("remove-machine", "家里")
        self.assertIn("machine 4: 家里", self.admin("add-machine", "家里", "--keyfile", str(self.root / "fourth")))


class UploadShare(TwoMachinesBase):
    def test_the_bots_upload_share_is_divided_by_the_machines_not_removed(self) -> None:
        self.assertEqual(self.app.uploads.bot_share(), self.app.uploads.max_bot_bytes // 2)
        self.store.remove_machine(2)
        self.assertEqual(self.app.uploads.bot_share(), self.app.uploads.max_bot_bytes)


class RemovedMachine(TwoMachinesBase):
    def test_a_removed_machines_conversation_is_neither_busy_nor_waiting(self) -> None:
        cid = self.c2["id"]
        topic = self.instance.topic(cid)
        mid = self.app.chat._store(topic=topic, conversation=self.store.conversation(cid), sender_id=self.ada["id"],
                                   content="go")["id"]
        self.assertEqual(self.two.call("POST", f"/api/v1/messages/{mid}/reactions", {"emoji_name": "eyes"})[0], 200)
        self.two.send(topic, "**❓ 待你处理 · proj**（1 件）\n\n**1.** ❓ 要不要继续？")

        def view() -> dict:
            status, data = self.ada_phone.json("GET", "/c/conversations")
            self.assertEqual(status, 200, data)
            return next(view for view in data["conversations"] if view["id"] == cid)

        def waiting() -> bool:
            message = next(m for m in self.ada_phone.messages(cid) if m["id"] == mid)
            return message.get("bot_away", False)

        with self.store.tx() as db:
            db.execute("UPDATE messages SET away = 1 WHERE id = ?", (mid,))
        self.app.chat.bot_connected = lambda machine=1: machine != 2
        self.assertEqual((view()["busy"], view()["asks_open"], waiting()), (True, 1, True))
        self.store.remove_machine(2)
        self.assertEqual((view()["busy"], view()["asks_open"], waiting()), (False, 0, False))
        mine = self.app.chat._store(topic="proj", conversation=self.store.conversation(self.c1["id"]),
                                    sender_id=self.ada["id"], content="go")["id"]
        self.assertEqual(self.one.call("POST", f"/api/v1/messages/{mine}/reactions", {"emoji_name": "eyes"})[0], 200)
        self.assertIn(self.c1["id"], self.store.busy_conversations(self.ada["id"]))


if __name__ == "__main__":
    unittest.main()
