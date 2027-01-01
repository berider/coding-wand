
from __future__ import annotations

import sys
import time
import unittest

from tests.helpers import SRC, BotQueue, EventStream, Instance
from zcb_console import chat as chat_module, texts, topics
from zcb_console.chat import worker_card

try:
    sys.path.insert(0, str(SRC))
    from coding_wand import i18n, workers
    MISSING = ""
except ImportError as exc:
    MISSING = f"the Bot's code is not importable ({exc.name})"

STATES = ("running", "done", "failed", "stopped", "full")


def card(topic: str, *, number: int = 1, state: str = "running", language: str = "zh") -> str:
    with i18n.use(language):
        return workers.card_text(number=number, topic=topic, state=state, asker=topic, account="b",
                                 brief="/srv/work/ada/brief.md", report="/srv/work/ada/brief.w1.report.md")


@unittest.skipIf(MISSING, MISSING)
class CardTests(unittest.TestCase):
    def test_the_bots_card_is_read_in_both_languages_and_every_state(self) -> None:
        self.assertEqual(set(STATES), set(workers.STATE_NAMES))
        for language in ("zh", "en"):
            for state in STATES:
                for topic in ("审查", "a 」 in it", "say “hi” · w2", "x · y"):
                    text = card(topic, number=12, state=state, language=language)
                    self.assertEqual(worker_card(text), {"topic": topic, "number": 12, "state": state}, text)
        self.assertEqual(card("审查").split("\n")[0], "**🧰 worker 1 · 来自「审查」 · 还在运行**")
        self.assertEqual(card("x", language="en").split("\n")[0], "**🧰 worker 1 · of “x” · still running**")

    def test_other_texts_are_no_card(self) -> None:
        for text in ("", "🧰 worker 1 · 来自「审查」 · 还在运行", "**🧰 worker x · 来自「审查」 · 还在运行**",
                     "说明\n**🧰 worker 1 · 来自「审查」 · 还在运行**", "**Claude Code · 本轮进度**", "**🧰 worker 1 · 来自「审查」**"):
            self.assertIsNone(worker_card(text), text)
        self.assertEqual(worker_card("**🧰 worker 3 · 来自「审查」 · 新的状态**"), {"topic": "审查", "number": 3, "state": ""})


@unittest.skipIf(MISSING, MISSING)
class ConversationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.instance = Instance()
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.ada = self.instance.person("Ada", 1, role="owner")
        self.ben = self.instance.person("Ben", 2)
        for phone in (self.ada, self.ben):
            self.assertEqual(phone.json("GET", "/c/me")[0], 200)
        self.bot = BotQueue(self.app)
        self.asking = self.ada.new("/srv/work/ada", title="审查")

    def listed(self, phone) -> list[dict]:
        return phone.json("GET", "/c/conversations")[1]["conversations"]

    def view(self, phone, conversation: int) -> dict:
        return next(row for row in self.listed(phone) if row["id"] == conversation)

    def test_the_card_opens_a_conversation_of_the_asking_persons_that_says_whose_worker_it_is(self) -> None:
        stream = EventStream(self.ada)
        self.addCleanup(stream.close)
        first = self.app.chat.bot_send("🧰 审查 · w1", card("审查"))
        made = stream.until("conversation")
        self.assertEqual((made["title"], made["backend"], made["cwd"], made["archived"]), ("审查 · w1", "claude", None, False))
        made = stream.until("conversation")
        self.assertEqual(made["worker"], {"of": self.asking["id"], "number": 1, "state": "running"})
        row = self.app.store.conversation(made["id"])
        self.assertEqual((row["topic"], row["user_id"]), ("🧰 审查 · w1", self.app.store.conversation(self.asking["id"])["user_id"]))
        answer = self.app.chat.bot_send("🧰 审查 · w1", "📬 做完了")
        self.assertEqual([(m["id"], m["from"], m["content"]) for m in self.ada.messages(made["id"])],
                         [(first, "bot", card("审查")), (answer, "bot", "📬 做完了")])
        self.assertEqual(sorted(view["title"] for view in self.listed(self.ada)), ["审查", "审查 · w1"])
        self.assertIsNone(self.view(self.ada, self.asking["id"])["worker"])
        self.assertEqual(self.ada.send(made["id"], "接着做")[0], 200)
        self.assertEqual(self.bot.lines()[-1], ("🧰 审查 · w1", "接着做"))
        self.assertEqual(self.listed(self.ben), [])
        self.assertEqual(self.ben.json("GET", f"/c/messages?conversation={made['id']}")[0], 404)

    def test_the_bots_edit_of_the_card_changes_the_state_and_is_announced(self) -> None:
        first = self.app.chat.bot_send("🧰 审查 · w1", card("审查"))
        made = next(view for view in self.listed(self.ada) if view["title"] == "审查 · w1")
        stream = EventStream(self.ada)
        self.addCleanup(stream.close)
        for state in ("done", "running", "full", "stopped", "failed"):
            self.app.chat.bot_edit(first, card("审查", state=state))
            self.assertEqual(stream.until("conversation")["worker"], {"of": self.asking["id"], "number": 1, "state": state})
            self.assertEqual(self.view(self.ada, made["id"])["worker"]["state"], state)
        self.app.chat.bot_edit(first, card("审查", state="done", language="en"))
        self.assertEqual(self.view(self.ada, made["id"])["worker"], {"of": self.asking["id"], "number": 1, "state": "done"})

    def test_a_card_for_nobodys_topic_and_one_in_a_topic_the_bot_wrote_into_stay_notices(self) -> None:
        self.app.chat.bot_send("🧰 没人的 · w1", card("没人的话题"))
        self.app.chat.bot_send("🧰 某个脚本的话题", "第一条通知")
        self.app.chat.bot_send("🧰 某个脚本的话题", card("审查"))
        titles = sorted(view["title"] for view in self.listed(self.ada))
        self.assertEqual(titles, ["审查", "通知"])
        notices = next(view for view in self.listed(self.ada) if view["title"] == "通知")
        self.assertIsNone(notices["worker"])
        self.assertEqual(len(self.ada.messages(notices["id"])), 3)

    def test_only_the_first_message_of_a_conversation_makes_it_a_worker(self) -> None:
        self.app.chat.bot_send("审查", card("别的话题"))
        self.assertEqual(self.ada.send(self.asking["id"], card("审查"))[0], 200)
        self.assertIsNone(self.view(self.ada, self.asking["id"])["worker"])
        self.assertEqual([view["title"] for view in self.listed(self.ada)], ["审查"])

    def test_the_asking_topic_of_another_person_is_not_named(self) -> None:
        bens = self.ben.new("/srv/work/ben", title="本的会话")
        first = self.app.chat.bot_send("🧰 审查 · w1", card("审查"))
        made = next(view for view in self.listed(self.ada) if view["title"] == "审查 · w1")
        self.app.chat.bot_edit(first, card("本的会话", state="done"))
        self.assertEqual(self.view(self.ada, made["id"])["worker"], {"of": None, "number": 1, "state": "done"})
        self.assertIsNone(self.view(self.ben, bens["id"])["worker"])

    def test_a_title_the_person_already_has_is_numbered_and_the_topic_is_the_bots(self) -> None:
        other = self.ada.new("/srv/work/ada", title="先占着")
        self.assertEqual(self.ada.json("POST", "/c/rename", {"conversation": other["id"], "title": "审查 · w1"})[0], 200)
        self.app.chat.bot_send("🧰 审查 · w1", card("审查"))
        made = next(view for view in self.listed(self.ada) if view["worker"] is not None)
        self.assertEqual(made["title"], "审查 · w1 2")
        self.assertEqual(self.app.store.conversation(made["id"])["topic"], "🧰 审查 · w1")
        self.app.chat.bot_send("🧰 审查 · w1", "📬 做完了")
        self.assertEqual(len(self.ada.messages(made["id"])), 2)


@unittest.skipIf(MISSING, MISSING)
class WhoseTopicTests(unittest.TestCase):

    def setUp(self) -> None:
        self.instance = Instance(reserved_topics=["每晚备份", "🧰 预留的"])
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.chat = self.app.chat
        self.ada = self.instance.person("Ada", 1, role="owner")
        self.ben = self.instance.person("Ben", 2)
        for phone in (self.ada, self.ben):
            self.assertEqual(phone.json("GET", "/c/me")[0], 200)
        self.asking = self.ada.new("/srv/work/ada", title="审查")
        self.bens = self.ben.new("/srv/work/ben", title="本的活")
        self.bens_topic = self.app.store.conversation(self.bens["id"])["topic"]
        self.ben_id = self.app.store.conversation(self.bens["id"])["user_id"]
        self.assertEqual(self.bens_topic, f"{self.ben_id}{topics.PERSON_MARK} 本的活")

    def listed(self, phone) -> list[dict]:
        return phone.json("GET", "/c/conversations")[1]["conversations"]

    def titles(self, phone) -> list[str]:
        return sorted(view["title"] for view in self.listed(phone))

    def notices(self) -> list[str]:
        found = [view for view in self.listed(self.ada) if view["backend"] is None]
        return [message["content"] for message in self.ada.messages(found[0]["id"])] if found else []

    def old_conversation(self, person: int, topic: str) -> int:
        now = time.time()
        with self.app.store.tx() as db:
            return int(db.execute(
                "INSERT INTO conversations(user_id, title, title_key, topic, topic_key, backend, cwd, created, last_ts, line) "
                "VALUES (?, ?, ?, ?, ?, 'claude', NULL, ?, ?, NULL)",
                (person, topic, topic.casefold(), topic, topic.casefold(), now, now)).lastrowid)

    def test_the_prefix_is_the_bots_own_constant(self) -> None:
        self.assertEqual(chat_module.WORKER_TOPIC, workers.TOPIC_PREFIX)
        self.assertEqual(chat_module.WORKER_TOPIC, "🧰 ")

    def test_only_a_topic_of_a_workers_form_is_opened(self) -> None:
        for topic in ("审查 · w1", "🧰审查", "🧰", "🧰 🧰 审查", "x 🧰 审查", "本的活"):
            self.chat.bot_send(topic, card("审查"))
        self.assertEqual(self.titles(self.ada), ["审查", "通知"])
        self.assertEqual(self.titles(self.ben), ["本的活"])
        self.assertEqual(len(self.notices()), 6)

    def test_a_topic_some_conversation_already_has_is_not_opened_again(self) -> None:
        old = self.old_conversation(self.ben_id, "🧰 审查 · w1")
        self.chat.bot_send("🧰 审查 · w1", card("审查"))
        self.assertEqual(self.titles(self.ada), ["审查", "通知"])
        self.assertEqual(self.ben.messages(old), [])
        self.assertEqual(len(self.notices()), 1)
        self.assertTrue(all(view["worker"] is None for view in self.listed(self.ada) + self.listed(self.ben)))

    def test_a_reserved_topic_is_nobodys_conversation(self) -> None:
        for topic in ("每晚备份", "CLI 版本变化", "Account login expiry", "cli 版本变化", "🧰 预留的", "🧰 预留的".upper()):
            self.chat.bot_send(topic, card("审查"))
        self.assertEqual(self.titles(self.ada), ["审查", "通知"])
        self.assertEqual(len(self.notices()), 6)
        self.chat.bot_send("🧰 每晚备份", card("审查"))
        self.assertEqual(self.titles(self.ada), ["审查", "每晚备份", "通知"])
        self.chat.bot_send("每晚备份", "脚本的下一条通知")
        self.assertEqual(self.notices()[-1], "**每晚备份**\n\n脚本的下一条通知")
        made = next(view for view in self.listed(self.ada) if view["worker"] is not None)
        self.assertEqual(len(self.ada.messages(made["id"])), 1)

    def test_a_card_naming_a_members_topic_as_the_asker_opens_nothing(self) -> None:
        self.chat.bot_send("🧰 本的活 · w1", card(self.bens_topic))
        self.chat.bot_send("🧰 notes", card(f"{self.ben_id}{topics.PERSON_MARK} notes"))
        self.assertEqual(self.titles(self.ben), ["本的活"])
        self.assertEqual(self.titles(self.ada), ["审查", "通知"])
        self.assertEqual(len(self.notices()), 2)

    def test_a_topic_not_in_the_one_form_is_not_opened(self) -> None:
        for topic in ("🧰 审查  ·  w1", "🧰 审查 · w1 ", "🧰 " + "长" * 60):
            self.chat.bot_send(topic, card("审查"))
        self.assertEqual(self.titles(self.ada), ["审查", "通知"])
        self.assertEqual(len(self.notices()), 3)

    def test_an_asking_conversation_that_is_not_its_persons_opens_nothing(self) -> None:
        self.old_conversation(self.ben_id, "旧的裸话题")
        self.chat.bot_send("🧰 旧的 · w1", card("旧的裸话题"))
        ada_id = self.app.store.conversation(self.asking["id"])["user_id"]
        carried = f"{self.ben_id}{topics.PERSON_MARK} 拿来的"
        self.old_conversation(ada_id, carried)
        self.chat.bot_send("🧰 拿来的 · w1", card(carried))
        self.assertEqual(self.titles(self.ada), sorted(["审查", "通知", carried]))
        self.assertEqual(self.titles(self.ben), ["旧的裸话题", "本的活"])
        self.assertEqual(len(self.notices()), 2)
        self.assertTrue(all(view["worker"] is None for view in self.listed(self.ada) + self.listed(self.ben)))

    def test_no_title_a_person_gives_begins_as_a_workers_topic_does(self) -> None:
        for phone, cwd in ((self.ada, "/srv/work/ada"), (self.ben, "/srv/work/ben")):
            for title in ("🧰 审查 · w9", "🧰", "  🧰   x ", "🧰x"):
                status, answer = phone.json("POST", "/c/new", {"backend": "claude", "cwd": cwd, "title": title})
                self.assertEqual((status, answer["error"]), (400, texts.WORKER_TITLE), title)
                if phone is self.ada:
                    status, answer = phone.json("POST", "/c/attach", {"backend": "claude", "session_id": "0f0e0d0c-0b0a-4a09-8807-060504030201", "title": title})
                    self.assertEqual((status, answer["error"]), (400, texts.WORKER_TITLE), title)
        for phone, mine in ((self.ada, self.asking), (self.ben, self.bens)):
            status, answer = phone.json("POST", "/c/rename", {"conversation": mine["id"], "title": "🧰 改个名"})
            self.assertEqual((status, answer["error"]), (400, texts.WORKER_TITLE))
        instance = Instance()
        self.addCleanup(instance.close)
        owner = instance.person("Dee", 1, role="owner", roots=("/srv/work/dee",))
        self.assertEqual(owner.json("GET", "/c/me")[0], 200)
        status, answer = owner.json("POST", "/c/new", {"backend": "claude", "cwd": "/srv/work/dee/🧰 x"})
        self.assertEqual((status, answer["error"]), (400, texts.WORKER_TITLE))
        self.assertEqual(owner.json("GET", "/c/conversations")[1]["conversations"], [])
        self.assertEqual(self.titles(self.ada), ["审查"])
        self.assertEqual(self.titles(self.ben), ["本的活"])
        self.assertEqual(self.ada.new("/srv/work/ada", title="工具 🧰 箱")["title"], "工具 🧰 箱")


if __name__ == "__main__":
    unittest.main()
