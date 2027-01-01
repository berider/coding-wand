
from __future__ import annotations

import sys
import unittest

from tests.helpers import SRC, EventStream, Instance
from zcb_console import asks
from zcb_console.store import Store

try:
    sys.path.insert(0, str(SRC))
    from coding_wand import i18n
    from coding_wand.i18n import tr
    from coding_wand.progress import AskCard, ProgressReporter, asked_items
    MISSING = ""
except ImportError as exc:
    MISSING = f"the Bot's code is not importable ({exc.name})"

SAID = "先看了配置，有两处要你定。\n\n❓ 端口用哪个？\n- 8080\n- 9090\n\n迁移脚本会删旧表。\n\n❓ 要不要先备份？回「备份」或「不用」"
BACKGROUND = "先看了配置，有两处要你定。\n\n迁移脚本会删旧表。"


class Recorder:

    def __init__(self) -> None:
        self.states: list[list[str]] = []

    def send(self, *, stream_id: int, topic: str, content: str) -> int:
        self.states.append([content])
        return len(self.states)

    def edit(self, *, message_id: int, content: str) -> None:
        self.states[message_id - 1].append(content)

    def send_text(self, *, stream_id: int, topic: str, content: str) -> list[int]:
        return [self.send(stream_id=stream_id, topic=topic, content=content)]


def progress_card(language: str, said: list[tuple[str, str]], *, ref: str, running: bool = True) -> str:
    recorder = Recorder()
    with i18n.use(language):
        reporter = ProgressReporter(recorder, stream_id=1, topic="甲", label="Claude Code", flush_seconds=30, ref=ref)
        for method, text in said:
            getattr(reporter, method)(text)
        reporter.close()
        if not running:
            return recorder.states[0][-1]
        closed, still = tr("进度记录已结束，结果见后续消息。"), tr("任务仍在运行。")
        assert closed in recorder.states[0][-1]
        return recorder.states[0][-1].replace(closed, still)


def ask_card(language: str, rounds: list[tuple[str, int | None]], *, ref: str, old: bool = False,
             **options) -> list[list[str]]:
    recorder = Recorder()
    with i18n.use(language):
        card = AskCard(recorder, stream_id=1, topic="甲", label="Claude Code", ref=ref, **options)
        for text, number in rounds:
            said = tr("进度第 {number} 条 · {at}", number=number, at="20:55") if number else "20:55"
            if old:
                card.add(asked_items(text), where=said)
            else:
                card.collect(text, where=said)
            card.close()
    return recorder.states


@unittest.skipIf(MISSING, MISSING)
class AskTests(unittest.TestCase):
    def setUp(self) -> None:
        self.instance = Instance()
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.chat = self.app.chat
        self.ada = self.instance.person("Ada", 1, role="owner")
        self.ben = self.instance.person("Ben", 2)
        self.ada_id = self.app.store.person_by_auth(1)["id"]
        self.conv = self.ada.new("/srv/work/ada/proj")
        self.id = self.conv["id"]

    def stream(self, phone) -> EventStream:
        stream = EventStream(phone)
        self.addCleanup(stream.close)
        self.assertEqual(stream.line(), b": connected\n")
        self.assertEqual(stream.line(), b"\n")
        return stream

    def view(self, phone=None, conversation: int | None = None) -> dict:
        status, data = (phone or self.ada).json("GET", "/c/conversations")
        self.assertEqual(status, 200, data)
        return {view["id"]: view for view in data["conversations"]}[conversation or self.id]

    def message(self, message_id: int) -> dict:
        return {message["id"]: message for message in self.ada.messages(self.id)}[message_id]


    def test_the_card_its_older_copy_and_the_progress_card_each_get_their_kind_and_their_card(self) -> None:
        for language in ("zh", "en"):
            ref = "1a2b3c4d" if language == "zh" else "5e6f7a8b"
            progress = self.chat.bot_send("proj", progress_card(language, [("note", "开始了"), ("progress", SAID)], ref=ref))
            first, second = ask_card(language, [(SAID, 2), ("❓ 第三件：发不发版？", None)], ref=ref)
            old = self.chat.bot_send("proj", first[0])
            self.assertEqual(self.message(old)["kind"], "ask", language)
            new = self.chat.bot_send("proj", second[0])
            self.chat.bot_edit(old, first[1])
            plain = self.chat.bot_send("proj", "回答在这里。")
            shown = {message["id"]: message for message in self.ada.messages(self.id)}
            self.assertEqual([shown[i]["kind"] for i in (progress, old, new, plain)], ["progress", "ask_old", "ask", ""])
            self.assertNotIn("card", shown[old])
            self.assertNotIn("card", shown[plain])
            self.assertEqual(shown[progress]["card"], {"label": "Claude Code", "ref": ref, "entries": [
                {"n": 1, "kind": "status", "text": "开始了"}, {"n": 2, "kind": "progress", "text": SAID}]})
            card = shown[new]["card"]
            self.assertEqual((card["label"], card["ref"]), ("Claude Code", ref))
            self.assertEqual(card["items"], [
                {"n": 1, "text": "端口用哪个？", "entry": 2, "at": "20:55", "options": ["8080", "9090"],
                 "background": BACKGROUND, "message": progress},
                {"n": 2, "text": "要不要先备份？回「备份」或「不用」", "entry": 2, "at": "20:55", "options": ["备份", "不用"],
                 "background": BACKGROUND, "message": progress},
                {"n": 3, "text": "第三件：发不发版？", "entry": None, "at": "20:55", "options": [],
                 "background": None, "message": None},
            ], language)

    def test_the_events_say_the_kind_and_carry_the_card(self) -> None:
        stream = self.stream(self.ada)
        first, second = ask_card("zh", [("❓ 用哪个目录？", None), ("❓ 要不要提交？", None)], ref="1a2b3c4d")
        old = self.chat.bot_send("proj", first[0])
        posted = stream.until("message")
        self.assertEqual((posted["id"], posted["kind"], len(posted["card"]["items"])), (old, "ask", 1))
        new = self.chat.bot_send("proj", second[0])
        self.assertEqual(len(stream.until("message")["card"]["items"]), 2)
        self.chat.bot_edit(old, first[1])
        update = stream.until("update")
        self.assertEqual((update["id"], update["kind"], update["content"]), (old, "ask_old", first[1]))
        self.assertNotIn("card", update)
        self.assertEqual(self.view()["asks_open"], 2, "the newer card is the one that counts")
        self.assertEqual(self.message(new)["kind"], "ask")


    def test_an_items_background_arrives_when_the_progress_card_shows_its_entry(self) -> None:
        stream = self.stream(self.ada)
        ref = "1a2b3c4d"
        progress = self.chat.bot_send("proj", progress_card("zh", [("note", "开始了")], ref=ref))
        ask = self.chat.bot_send("proj", ask_card("zh", [(SAID, 2)], ref=ref, old=True)[0][0])
        posted = [stream.until("message") for _ in range(2)][1]
        self.assertEqual([(item["background"], item["message"]) for item in posted["card"]["items"]], [(None, None)] * 2)
        with_entry = progress_card("zh", [("note", "开始了"), ("progress", SAID)], ref=ref)
        self.chat.bot_edit(progress, with_entry)
        own = stream.until("update")
        self.assertEqual((own["id"], own["kind"]), (progress, "progress"))
        self.assertEqual([(entry["n"], entry["kind"]) for entry in own["card"]["entries"]],
                         [(1, "status"), (2, "progress")], "an edited card's update says what the card holds now")
        name, update = stream.next()
        self.assertEqual((name, update["id"], update["kind"], update["content"]),
                         ("update", ask, "ask", self.message(ask)["content"]))
        self.assertEqual([(item["background"], item["message"]) for item in update["card"]["items"]],
                         [(BACKGROUND, progress)] * 2)
        self.assertEqual(self.message(ask)["card"], update["card"], "a page that loads the message gets the same")
        self.chat.bot_edit(progress, progress_card("zh", [("note", "开始了"), ("progress", SAID), ("activity", "**Bash** ls"),
                                                          ("progress", "接着做。")], ref=ref))
        self.assertEqual(stream.until("update")["id"], progress)
        self.chat.bot_send("proj", "哨兵")
        name, sentinel = stream.next()
        self.assertEqual((name, sentinel["content"]), ("message", "哨兵"))

    def test_a_first_progress_card_that_comes_after_the_item_brings_its_background_too(self) -> None:
        stream = self.stream(self.ada)
        ask = self.chat.bot_send("proj", ask_card("zh", [(SAID, 1)], ref="1a2b3c4d", old=True)[0][0])
        self.assertIsNone(stream.until("message")["card"]["items"][0]["background"])
        progress = self.chat.bot_send("proj", progress_card("zh", [("progress", SAID)], ref="1a2b3c4d"))
        self.assertEqual(stream.until("message")["id"], progress)
        name, update = stream.next()
        self.assertEqual((name, update["id"]), ("update", ask))
        self.assertEqual(update["card"]["items"][0]["background"], BACKGROUND)

    def test_another_turns_progress_card_does_not_send_the_items_card_again(self) -> None:
        stream = self.stream(self.ada)
        self.chat.bot_send("proj", ask_card("zh", [(SAID, 2)], ref="1a2b3c4d")[0][0])
        self.assertEqual(stream.until("conversation")["asks_open"], 2)
        self.chat.bot_send("proj", progress_card("zh", [("note", "上一轮"), ("progress", "上一轮的第二条，回合 1a2b3c4d。")],
                                                 ref="99999999", running=False))
        self.chat.bot_send("proj", "哨兵")
        seen = [stream.next() for _ in range(2)]
        self.assertEqual([(name, data["kind"]) for name, data in seen], [("message", "progress"), ("message", "")], seen)

    def test_the_background_is_the_same_turns_in_the_same_conversation_and_nobody_elses(self) -> None:
        ref = "1a2b3c4d"
        other = self.ada.new("/srv/work/ada/other")
        bens = self.ben.new("/srv/work/ben/proj")
        topic = self.instance.topic(bens["id"])
        self.chat.bot_send("other", progress_card("zh", [("note", "别的会话"), ("progress", "别的会话里的第二条。\n\n❓ 甲？")], ref=ref))
        self.chat.bot_send(topic, progress_card("zh", [("note", "别人的"), ("progress", "别人的第二条。\n\n❓ 甲？")], ref=ref))
        self.chat.bot_send("proj", progress_card("zh", [("note", "上一轮"), ("progress", "上一轮的第二条，回合 1a2b3c4d。\n\n❓ 甲？")],
                                                 ref="99999999", running=False))
        ask = self.chat.bot_send("proj", ask_card("zh", [(SAID, 2)], ref=ref, old=True)[0][0])
        self.assertEqual([(item["background"], item["message"]) for item in self.message(ask)["card"]["items"]],
                         [(None, None)] * 2)
        self.assertEqual(self.ben.messages(bens["id"])[-1]["kind"], "progress")
        self.assertEqual(self.ada.messages(other["id"])[-1]["kind"], "progress")
        first = self.chat.bot_send("proj", progress_card("zh", [("note", "开始了"), ("progress", SAID)], ref=ref))
        recorder = Recorder()
        with i18n.use("zh"):
            reporter = ProgressReporter(recorder, stream_id=1, topic="甲", label="Claude Code", flush_seconds=30, ref=ref)
            reporter._start_index, reporter._event_count = 3, 2
            reporter.progress("第三条在第二张卡上。")
            reporter.close()
        self.chat.bot_send("proj", recorder.states[0][-1])
        self.assertEqual([(item["background"], item["message"]) for item in self.message(ask)["card"]["items"]],
                         [(BACKGROUND, first)] * 2)

    def test_a_card_that_carries_its_background_has_it_at_once_and_gets_the_place_to_jump_to_later(self) -> None:
        for language in ("zh", "en"):
            stream = self.stream(self.ada)
            ref = "1a2b3c4d" if language == "zh" else "5e6f7a8b"
            ask = self.chat.bot_send("proj", ask_card(language, [(SAID, 2)], ref=ref)[0][0])
            posted = stream.until("message")
            self.assertEqual([(item["background"], item["message"]) for item in posted["card"]["items"]],
                             [(BACKGROUND, None)] * 2, language)
            self.assertEqual([item["options"] for item in posted["card"]["items"]], [["8080", "9090"], ["备份", "不用"]])
            progress = self.chat.bot_send("proj", progress_card(language, [("note", "开始了"), ("progress", SAID)], ref=ref))
            self.assertEqual(stream.until("message")["id"], progress)
            name, update = stream.next()
            self.assertEqual((name, update["id"]), ("update", ask), language)
            self.assertEqual([(item["background"], item["message"]) for item in update["card"]["items"]],
                             [(BACKGROUND, progress)] * 2, language)
            stream.close()

    def test_the_cards_own_background_comes_before_the_progress_entrys(self) -> None:
        ref = "1a2b3c4d"
        long = "很长的说明。" * 400 + "\n\n❓ 看完回我"
        progress = self.chat.bot_send("proj", progress_card("zh", [("progress", long)], ref=ref))
        ask = self.chat.bot_send("proj", ask_card("zh", [(long, 1)], ref=ref)[0][0])
        (item,) = self.message(ask)["card"]["items"]
        self.assertEqual(item["message"], progress)
        self.assertTrue(item["background"].endswith("…\n\n*（背景过长，已截断；全文在本轮进度卡，进度第 1 条 · 20:55）*"),
                        item["background"][-80:])
        self.assertLess(len(item["background"]), 1600)
        old = self.chat.bot_send("proj", ask_card("zh", [(long, 1)], ref=ref, old=True)[0][0])
        self.assertEqual(self.message(old)["card"]["items"][0]["background"], "很长的说明。" * 400)

    def test_a_card_that_had_no_room_for_a_background_gets_it_from_the_progress_entry(self) -> None:
        ref = "1a2b3c4d"
        first, second = "甲" * 300 + "\n\n❓ 第一件？", "乙" * 300 + "\n\n❓ 第二件？"
        progress = self.chat.bot_send("proj", progress_card("zh", [("progress", first), ("progress", second)], ref=ref))
        states = ask_card("zh", [(first, 1), (second, 2)], ref=ref, max_chars=700)
        self.assertNotIn("甲甲", states[1][0])
        ask = self.chat.bot_send("proj", states[1][0])
        self.assertEqual([(item["text"], item["background"], item["message"]) for item in self.message(ask)["card"]["items"]],
                         [("第一件？", "甲" * 300, progress), ("第二件？", "乙" * 300, progress)])

    def test_an_entry_that_says_nothing_but_its_items_has_no_background_but_can_be_jumped_to(self) -> None:
        progress = self.chat.bot_send("proj", progress_card("zh", [("progress", "❓ 只有一句问话")], ref="1a2b3c4d"))
        ask = self.chat.bot_send("proj", ask_card("zh", [("❓ 只有一句问话", 1)], ref="1a2b3c4d")[0][0])
        self.assertEqual(self.message(ask)["card"]["items"],
                         [{"n": 1, "text": "只有一句问话", "entry": 1, "at": "20:55", "options": [],
                           "background": None, "message": progress}])


    def test_asks_open_counts_the_newest_cards_items_until_the_person_says_something(self) -> None:
        self.assertEqual(self.view()["asks_open"], 0)
        first, second = ask_card("zh", [(SAID, None), ("❓ 第三件？", None)], ref="1a2b3c4d")
        old = self.chat.bot_send("proj", first[0])
        self.assertEqual(self.view()["asks_open"], 2)
        self.chat.bot_send("proj", second[0])
        self.assertEqual(len(self.app.store.all(asks._OPEN.format(one=""), self.ada_id)), 1)
        self.assertEqual(self.view()["asks_open"], 3)
        self.chat.bot_edit(old, first[1])
        self.assertEqual(self.view()["asks_open"], 3)
        self.assertEqual(self.ada.json("POST", "/c/stop", {"conversation": self.id})[0], 200)
        self.chat.bot_send("proj", "已发送中断信号。")
        self.assertEqual(self.view()["asks_open"], 3)
        self.assertEqual(self.ada.send(self.id, "备份")[0], 200)
        self.assertEqual(self.view()["asks_open"], 0)
        self.chat.bot_send("proj", "好的。")
        self.assertEqual(self.view()["asks_open"], 0)
        self.chat.bot_send("proj", ask_card("zh", [("❓ 新的一轮：行不行？", None)], ref="22222222")[0][0])
        self.assertEqual(self.view()["asks_open"], 1)
        status, data = self.ada.json("POST", "/c/rename", {"conversation": self.id, "title": "改了名"})
        self.assertEqual((status, data["conversation"]["asks_open"]), (200, 1), "every conversation view carries it")

    def test_each_conversation_and_each_person_has_its_own_count(self) -> None:
        other = self.ada.new("/srv/work/ada/other")
        bens = self.ben.new("/srv/work/ben/proj")
        self.chat.bot_send("proj", ask_card("zh", [(SAID, None)], ref="1a2b3c4d")[0][0])
        self.chat.bot_send(self.instance.topic(bens["id"]), ask_card("zh", [("❓ 本的事？", None)], ref="33333333")[0][0])
        self.assertEqual((self.view()["asks_open"], self.view(conversation=other["id"])["asks_open"]), (2, 0))
        self.assertEqual(self.view(self.ben, bens["id"])["asks_open"], 1)
        store, ben_id = self.app.store, self.app.store.person_by_auth(2)["id"]
        self.assertEqual(asks.open_counts(store, self.ada_id), {self.id: 2})
        self.assertEqual(asks.open_counts(store, ben_id), {bens["id"]: 1})
        self.assertEqual(asks.open_counts(store, self.ada_id, bens["id"]), {}, "named, somebody else's is still not theirs")
        self.assertEqual(self.ben.send(bens["id"], "好")[0], 200)
        self.assertEqual((self.view()["asks_open"], self.view(self.ben, bens["id"])["asks_open"]), (2, 0))
        self.assertEqual(self.ada.json("POST", "/c/archive", {"conversation": self.id, "archived": True})[0], 200)
        status, data = self.ada.json("GET", "/c/conversations?archived=1")
        self.assertEqual([(view["id"], view["asks_open"]) for view in data["conversations"]], [(self.id, 2)])

    def test_a_conversation_asked_for_alone_gets_its_own_count(self) -> None:
        other = self.ada.new("/srv/work/ada/other")
        third = self.ada.new("/srv/work/ada/third")
        self.chat.bot_send("proj", ask_card("zh", [(SAID, None)], ref="1a2b3c4d")[0][0])
        self.chat.bot_send("other", ask_card("zh", [("❓ 另一个会话的事？", None)], ref="44444444")[0][0])
        store = self.app.store
        self.assertEqual(asks.open_counts(store, self.ada_id, self.id), {self.id: 2})
        self.assertEqual(asks.open_counts(store, self.ada_id, other["id"]), {other["id"]: 1})
        self.assertEqual(asks.open_counts(store, self.ada_id, third["id"]), {})
        for conversation, title, count in ((self.id, "甲", 2), (other["id"], "乙", 1), (third["id"], "丙", 0)):
            status, data = self.ada.json("POST", "/c/rename", {"conversation": conversation, "title": title})
            self.assertEqual((status, data["conversation"]["asks_open"]), (200, count), title)

    def test_a_card_the_person_pastes_is_their_message_and_no_card(self) -> None:
        text = ask_card("zh", [(SAID, None)], ref="1a2b3c4d")[0][0]
        self.assertEqual(self.ada.send(self.id, text)[0], 200)
        mine = self.ada.messages(self.id)[-1]
        self.assertEqual((mine["from"], mine["kind"], mine["content"]), ("me", "", text))
        self.assertNotIn("card", mine)
        self.assertEqual(self.view()["asks_open"], 0)
        self.chat.bot_send("proj", text)
        self.assertEqual(self.view()["asks_open"], 2)

    def test_what_a_button_posts_right_after_the_answer_brings_no_second_event(self) -> None:
        stream = self.stream(self.ada)
        self.chat.bot_send("proj", ask_card("zh", [("❓ 用哪个目录？", None)], ref="1a2b3c4d")[0][0])
        self.assertEqual(stream.until("conversation")["asks_open"], 1)
        self.assertEqual(self.ada.send(self.id, "就用这个")[0], 200)
        self.assertEqual(stream.until("conversation")["asks_open"], 0)
        self.assertEqual(self.ada.json("POST", "/c/stop", {"conversation": self.id})[0], 200)
        self.chat.bot_send("proj", "哨兵")
        seen = [stream.next() for _ in range(2)]
        self.assertEqual([(name, data.get("kind")) for name, data in seen], [("message", "action"), ("message", "")], seen)

    def test_a_conversation_event_follows_when_the_count_moves(self) -> None:
        stream = self.stream(self.ada)
        self.chat.bot_send("proj", "先说一句。")
        self.assertEqual(stream.until("conversation")["unread"], True)
        first, second = ask_card("zh", [("❓ 用哪个目录？", None), ("❓ 要不要提交？", None)], ref="1a2b3c4d")
        old = self.chat.bot_send("proj", first[0])
        self.assertEqual(stream.next()[0], "message")
        name, view = stream.next()
        self.assertEqual((name, view["id"], view["asks_open"], view["unread"]), ("conversation", self.id, 1, True))
        self.chat.bot_send("proj", second[0])
        self.assertEqual(stream.until("conversation")["asks_open"], 2)
        self.chat.bot_edit(old, first[1])
        self.assertEqual(stream.next()[0], "update")
        self.assertEqual(self.ada.send(self.id, "第一个：`/srv/work/ada/proj`")[0], 200)
        self.assertEqual(stream.next()[0], "message")
        name, view = stream.next()
        self.assertEqual((name, view["asks_open"]), ("conversation", 0))
        self.assertEqual(self.ada.send(self.id, "第二个：提交")[0], 200)
        self.assertEqual(self.ada.json("POST", "/c/stop", {"conversation": self.id})[0], 200)
        self.chat.bot_send("proj", "哨兵")
        self.assertEqual([stream.next()[0] for _ in range(3)], ["message"] * 3)
        self.chat.bot_send("proj", "再一条")
        name, sentinel = stream.next()
        self.assertEqual((name, sentinel["content"]), ("message", "再一条"))

    def test_a_card_that_stops_being_one_by_an_edit_is_told(self) -> None:
        stream = self.stream(self.ada)
        card = self.chat.bot_send("proj", ask_card("zh", [("❓ 用哪个目录？", None)], ref="1a2b3c4d")[0][0])
        self.assertEqual(stream.until("conversation")["asks_open"], 1)
        self.chat.bot_edit(card, "这张卡片撤回了。")
        self.assertEqual(stream.until("conversation")["asks_open"], 0)

    def test_the_list_costs_one_query_however_many_conversations_wait(self) -> None:
        def statements() -> int:
            seen: list[str] = []
            self.app.store.db.set_trace_callback(seen.append)
            try:
                self.assertEqual(self.ada.json("GET", "/c/conversations")[0], 200)
            finally:
                self.app.store.db.set_trace_callback(None)
            return len(seen)

        self.chat.bot_send("proj", ask_card("zh", [(SAID, None)], ref="1a2b3c4d")[0][0])
        few = statements()
        for n in range(2, 7):
            self.ada.new(f"/srv/work/ada/proj{n}")
            self.chat.bot_send(f"proj{n}", ask_card("zh", [(f"❓ 第 {n} 个会话的事？", None)], ref=f"{n:08d}")[0][0])
        self.assertEqual(statements(), few)
        status, data = self.ada.json("GET", "/c/conversations")
        self.assertEqual(sorted(view["asks_open"] for view in data["conversations"]), [1, 1, 1, 1, 1, 2])

    def test_the_cards_have_an_index_of_their_own_also_in_a_file_made_before_it(self) -> None:
        store = self.app.store
        for query, arguments in ((asks._OPEN.format(one=""), (10,)), (asks._OPEN.format(one="AND c.id = ? "), (10, 3))):
            plan = [row["detail"] for row in store.all("EXPLAIN QUERY PLAN " + query, *arguments)]
            self.assertTrue(any(" m " in line and "messages_asks" in line for line in plan), plan)
        with store.tx() as db:
            db.execute("DROP INDEX messages_asks")
        again = Store(store.path)
        self.addCleanup(again.close)
        self.assertEqual([row["name"] for row in again.all("SELECT name FROM sqlite_master WHERE name = 'messages_asks'")],
                         ["messages_asks"])


if __name__ == "__main__":
    unittest.main()
