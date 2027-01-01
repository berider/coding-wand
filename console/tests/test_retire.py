
from __future__ import annotations

import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from tests.helpers import ORIGIN, EventStream, Instance, run_admin
from zcb_console import adopt, server
from zcb_console.config import Config, ConfigError
from zcb_console.errors import Refused
from zcb_console.store import Store

HOUR = 3600.0
DAY = 24 * HOUR
STATES = {"running": "还在运行", "done": "已完成", "failed": "失败", "stopped": "被人停止", "full": "停下了：账号额度已满",
          "": "新的状态"}
NAMES_A_CONVERSATION = {"conversations", "messages", "reactions", "upload_links", "uploads", "meta", "gone_uploads"}
NAMES_NONE = {"people", "machines", "roots", "sqlite_sequence"}


def card(asking: str, state: str = "running", number: int = 1) -> str:
    return f"**🧰 worker {number} · 来自「{asking}」 · {STATES[state]}**\n\n账号 `b` · 任务说明 `/srv/work/ada/brief.md`"


class Base(unittest.TestCase):
    settings: dict = {}

    def setUp(self) -> None:
        self.instance = Instance(**self.settings)
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.chat = self.app.chat
        self.store = self.app.store
        self.ada = self.instance.person("Ada", 1, role="owner")
        self.assertEqual(self.ada.json("GET", "/c/me")[0], 200)
        self.now = time.time()
        self.chat.clock = lambda: self.now
        self.asking = self.ada.new("/srv/work/ada", title="审查")

    def later(self, seconds: float) -> None:
        self.now += seconds

    def worker(self, name: str, state: str = "done") -> int:
        topic = f"🧰 {name}"
        first = self.chat.bot_send(topic, card("审查"))
        self.chat.bot_send(topic, "📄 会话「审查」的 agent 给这个 worker 的任务说明")
        if state != "running":
            self.chat.bot_edit(first, card("审查", state))
        return self.store.conversation_by_topic(topic)["id"]

    def listed(self, *, archived: bool = False) -> list[dict]:
        return self.ada.json("GET", "/c/conversations" + ("?archived=1" if archived else ""))[1]["conversations"]

    def ids(self, *, archived: bool = False) -> set[int]:
        return {view["id"] for view in self.listed(archived=archived)}

    def take_out(self, conversation: int) -> None:
        status, data = self.ada.json("POST", "/c/archive", {"conversation": conversation, "archived": False})
        self.assertEqual((status, data["conversation"]["archived"]), (200, False), data)

    def put_away(self, conversation: int) -> None:
        status, data = self.ada.json("POST", "/c/archive", {"conversation": conversation, "archived": True})
        self.assertEqual((status, data["conversation"]["archived"]), (200, True), data)

    def bot_file(self, name: str, data: bytes):
        path, handle = self.app.uploads.temp_file()
        with handle:
            handle.write(data)
        return self.app.uploads.adopt(path, name, 1)

    def tables(self) -> set[str]:
        return {row["name"] for row in self.store.all("SELECT name FROM sqlite_master WHERE type = 'table'")}

    def naming(self, conversation: int, messages: list[int], uploads: list[int], paths: list[str]) -> dict[str, int]:
        def count(sql: str, *args: object) -> int:
            return self.store.one(f"SELECT COUNT(*) AS n FROM {sql}", *args)["n"]

        def among(values: list) -> str:
            return ",".join("?" * len(values)) or "NULL"

        return {
            "conversations": count("conversations WHERE id = ?", conversation),
            "messages": count(f"messages WHERE conversation_id = ? OR id IN ({among(messages)})", conversation, *messages),
            "reactions": count(f"reactions WHERE message_id IN ({among(messages)})", *messages),
            "upload_links": count("upload_links WHERE conversation_id = ?", conversation),
            "uploads": count(f"uploads WHERE id IN ({among(uploads)})", *uploads),
            "meta": count("meta WHERE key LIKE ? AND value = ?", adopt.MADE_FOR + "%", str(conversation)),
            "gone_uploads": count(f"gone_uploads WHERE path_id IN ({among(paths)})", *paths),
        }


class ArchiveTests(Base):
    def test_a_worker_that_is_over_is_archived_after_a_day_and_nothing_else_is(self) -> None:
        over = {state: self.worker(f"审查 · {state}", state) for state in ("done", "stopped", "failed")}
        kept = {state: self.worker(f"审查 · {state or 'new'}", state) for state in ("running", "full", "")}
        self.chat.bot_send("CLI 版本变化", "claude 9.9.9")
        notices = next(view["id"] for view in self.listed() if view["backend"] is None)
        self.assertEqual(self.ada.json("POST", "/c/pin", {"conversation": over["done"], "pinned": True})[0], 200)
        everything = self.ids()
        self.assertEqual(len(everything), 8)

        self.later(23 * HOUR)
        self.assertEqual(self.chat.retire_workers(), ([], []))
        self.assertEqual(self.ids(), everything)

        self.later(2 * HOUR)
        stream = EventStream(self.ada)
        self.addCleanup(stream.close)
        self.assertEqual(self.chat.retire_workers(), (sorted(over.values()), []))
        told = stream.until("conversation")
        self.assertEqual((told["id"], told["archived"], told["pinned"]), (min(over.values()), True, False))
        self.assertEqual(self.ids(archived=True), set(over.values()))
        self.assertEqual(self.ids(), {self.asking["id"], notices, *kept.values()})
        self.assertEqual(self.chat.retire_workers(), ([], []))
        self.later(30 * DAY)
        self.chat.retire_workers()
        self.assertEqual(self.ids(), {self.asking["id"], notices, *kept.values()})

    def test_a_new_message_starts_the_day_again(self) -> None:
        worker = self.worker("审查 · w1")
        self.later(23 * HOUR)
        self.assertEqual(self.ada.send(worker, "再看一眼第二节")[0], 200)
        self.later(2 * HOUR)
        self.assertEqual(self.chat.retire_workers(), ([], []))
        self.later(22.5 * HOUR)
        self.assertEqual(self.chat.retire_workers(), ([worker], []))

    def test_taken_out_by_hand_it_stays_out_until_it_has_been_quiet_for_another_day(self) -> None:
        worker = self.worker("审查 · w1")
        self.later(25 * HOUR)
        self.assertEqual(self.chat.retire_workers(), ([worker], []))
        self.take_out(worker)
        self.assertEqual(self.store.conversation(worker)["taken_out"], self.now)
        for hours in (0, 1, 22.5):
            self.later(hours * HOUR)
            self.assertEqual(self.chat.retire_workers(), ([], []), hours)
            self.assertIn(worker, self.ids())
        self.later(1 * HOUR)
        self.assertEqual(self.chat.retire_workers(), ([worker], []))
        self.take_out(worker)
        self.assertIn(worker, self.ids())

    def test_archived_by_itself_a_new_round_leaves_it_in_the_archive_and_starts_its_days_again(self) -> None:
        worker = self.worker("审查 · w1")
        self.later(25 * HOUR)
        self.chat.retire_workers()
        self.later(5 * DAY)
        answer = self.chat.bot_send("🧰 审查 · w1", "📄 又一份指示")
        self.assertEqual(self.ada.messages(worker)[-1]["id"], answer)
        view = next(view for view in self.listed(archived=True) if view["id"] == worker)
        self.assertEqual((view["archived"], view["unread"], view["last_ts"]), (True, True, self.now))
        self.later(6 * DAY)
        self.assertEqual(self.chat.retire_workers(), ([], []))
        self.later(1.5 * DAY)
        self.assertEqual(self.chat.retire_workers(), ([], [worker]))

    def test_the_view_of_an_archived_worker_says_when_it_is_deleted(self) -> None:
        worker = self.worker("审查 · w1")
        last = self.store.conversation(worker)["last_ts"]
        self.assertNotIn("delete_ts", next(view for view in self.listed() if view["id"] == worker)["worker"])
        self.put_away(worker)
        self.put_away(self.asking["id"])
        views = {view["id"]: view for view in self.listed(archived=True)}
        self.assertEqual(views[worker]["worker"], {"of": self.asking["id"], "number": 1, "state": "done",
                                                   "delete_ts": last + 7 * DAY})
        self.assertIsNone(views[self.asking["id"]]["worker"])


class DeleteTests(Base):
    def filled(self, name: str) -> tuple[int, dict]:
        worker = self.worker(name)
        topic = f"🧰 {name}"
        mine = self.ada.upload("截图.png", b"\x89PNG mine")[1]
        shared = self.ada.upload("两处都有.txt", b"in two conversations")[1]
        bots = self.bot_file("报告.md", b"# report")
        status, sent = self.ada.json("POST", "/c/send", {"conversation": worker, "content": "看这两个",
                                                         "uploads": [mine["id"], shared["id"]]})
        self.assertEqual(status, 200, sent)
        self.chat.bot_react(sent["id"], "eyes", remove=False)
        self.chat.bot_send(topic, f"报告在这里 [报告.md]({bots.url})")
        self.assertEqual(self.ada.send(self.asking["id"], f"转过来 [两处都有.txt]({shared['url']})")[0], 200)
        self.chat.bot_is_back()
        messages = [row["id"] for row in self.store.all("SELECT id FROM messages WHERE conversation_id = ?", worker)]
        with self.store.tx() as db:
            db.execute("INSERT INTO meta(key, value) VALUES (?, ?)", (adopt.MADE_FOR + f"session-{worker}", str(worker)))
        paths = {key: self.store.upload(upload_id)["path_id"]
                 for key, upload_id in (("mine", mine["id"]), ("bots", bots.id), ("shared", shared["id"]))}
        return worker, {"messages": messages, "uploads": [mine["id"], bots.id], "shared": shared, "mine": mine,
                        "paths": paths, "gone": [paths["mine"], paths["bots"]]}

    def file(self, path_id: str) -> Path:
        return self.app.uploads.file_path(path_id)

    def test_the_tables_are_the_ones_this_file_knows(self) -> None:
        self.assertEqual(self.tables(), NAMES_A_CONVERSATION | NAMES_NONE)
        self.assertEqual(set(self.naming(0, [], [], [])), NAMES_A_CONVERSATION)
        for table in sorted(NAMES_NONE):
            columns = {row["name"] for row in self.store.all(f"PRAGMA table_info({table})")}
            self.assertFalse(columns & {"conversation_id", "conversation", "message_id", "upload_id"}, table)

    def test_after_seven_days_in_the_archive_it_is_gone_with_every_row_and_file(self) -> None:
        worker, had = self.filled("审查 · w1")
        ordinary = self.ada.new("/srv/work/ada", title="普通的会话")
        kept = self.ada.upload("留下的.txt", b"an ordinary conversation's file")[1]
        self.assertEqual(self.ada.json("POST", "/c/send", {"conversation": ordinary["id"], "content": "留着", "uploads": [kept["id"]]})[0], 200)
        self.chat.bot_send("CLI 版本变化", "claude 9.9.9")
        notices = next(view["id"] for view in self.listed() if view["backend"] is None)
        waiting = self.worker("审查 · w2", "full")
        for conversation in (ordinary["id"], notices):
            self.put_away(conversation)
        before = self.naming(worker, had["messages"], had["uploads"], had["gone"])
        self.assertEqual(before, {"conversations": 1, "messages": 4, "reactions": 1, "upload_links": 3, "uploads": 2,
                                  "meta": 1, "gone_uploads": 0})
        room = self.store.total_upload_bytes()

        self.later(25 * HOUR)
        self.assertEqual(self.chat.retire_workers(), ([worker], []))
        self.later(6 * DAY - 2 * HOUR)
        self.assertEqual(self.chat.retire_workers(), ([], []))
        self.assertEqual(self.naming(worker, had["messages"], had["uploads"], had["gone"]), before)
        self.later(2 * HOUR)
        self.assertEqual(self.chat.retire_workers(), ([], [worker]))

        self.assertEqual(self.naming(worker, had["messages"], had["uploads"], had["gone"]), dict.fromkeys(before, 0))
        self.assertFalse(self.file(had["paths"]["mine"]).exists())
        self.assertFalse(self.file(had["paths"]["bots"]).exists())
        self.assertEqual(self.store.total_upload_bytes(), room - len(b"\x89PNG mine") - len(b"# report"))
        self.assertTrue(self.file(had["paths"]["shared"]).exists())
        self.assertEqual(self.ada.request("GET", had["shared"]["url"])[0], 200)
        self.assertEqual([row["conversation_id"] for row in
                          self.store.all("SELECT conversation_id FROM upload_links ORDER BY conversation_id")],
                         [self.asking["id"], ordinary["id"]])
        self.assertNotIn(worker, self.ids(archived=True) | self.ids())
        self.assertEqual(self.ada.json("GET", f"/c/messages?conversation={worker}")[0], 404)
        self.assertEqual(self.ada.request("GET", had["mine"]["url"])[0], 404)
        self.assertEqual(self.ada.json("POST", "/c/archive", {"conversation": worker, "archived": False})[0], 404)
        self.later(30 * DAY)
        self.assertEqual(self.chat.retire_workers(), ([], []))
        self.assertEqual(self.ids(archived=True), {ordinary["id"], notices})
        self.assertEqual([message["content"] for message in self.ada.messages(ordinary["id"])][-1:],
                         [f"留着\n[留下的.txt]({kept['url']})"])
        self.assertEqual(self.ada.request("GET", kept["url"])[0], 200)
        self.assertEqual(len(self.ada.messages(notices)), 1)
        self.assertIn(waiting, self.ids())
        self.assertEqual(len(self.ada.messages(self.asking["id"])), 2)

    def test_a_worker_with_a_message_still_waiting_for_its_machine_is_not_deleted(self) -> None:
        worker = self.worker("审查 · w1")
        file = self.ada.upload("只在这里.txt", b"for the next task")[1]
        self.assertEqual(self.ada.json("POST", "/c/send", {"conversation": worker, "content": "再做一件", "uploads": [file["id"]]})[1]
                         .get("bot_away"), True)
        self.later(25 * HOUR)
        self.assertEqual(self.chat.retire_workers(), ([worker], []))
        self.later(30 * DAY)
        self.assertEqual(self.chat.retire_workers(), ([], []))
        self.assertEqual(self.ada.request("GET", file["url"])[0], 200)
        self.chat.bot_is_back()
        self.assertEqual(self.chat.retire_workers(), ([], [worker]))

    def test_nothing_waits_for_a_machine_that_was_removed(self) -> None:
        worker = self.worker("审查 · w1")
        self.assertEqual(self.ada.send(worker, "再做一件")[0], 200)
        with self.store.tx() as db:
            db.execute("UPDATE machines SET removed = ? WHERE id = 1", (self.now,))
        self.put_away(worker)
        self.later(8 * DAY)
        self.assertEqual(self.chat.retire_workers(), ([], [worker]))

    def test_archived_by_hand_a_worker_is_deleted_after_its_seven_days_whatever_its_state(self) -> None:
        running = self.worker("审查 · w1", "running")
        self.put_away(running)
        self.later(7 * DAY - HOUR)
        self.assertEqual(self.chat.retire_workers(), ([], []))
        self.later(2 * HOUR)
        self.assertEqual(self.chat.retire_workers(), ([], [running]))

    def test_one_taken_out_on_its_last_day_is_not_deleted_when_it_goes_back(self) -> None:
        worker = self.worker("审查 · w1")
        self.later(6 * DAY + 22 * HOUR)
        self.assertEqual(self.chat.retire_workers(), ([worker], []))
        self.take_out(worker)
        taken = self.now
        self.later(3 * HOUR)
        self.assertEqual(self.chat.retire_workers(), ([], []))
        self.assertIn(worker, self.ids())
        self.later(22 * HOUR)
        self.assertEqual(self.chat.retire_workers(), ([worker], []))
        view = next(view for view in self.listed(archived=True) if view["id"] == worker)
        self.assertEqual(view["worker"]["delete_ts"], taken + 7 * DAY)
        self.later(6 * DAY - 2 * HOUR)
        self.assertEqual(self.chat.retire_workers(), ([], []))
        self.assertIn(worker, self.ids(archived=True))
        self.later(2 * HOUR)
        self.assertEqual(self.chat.retire_workers(), ([], [worker]))

    def test_a_conversation_that_only_holds_a_card_later_is_no_worker(self) -> None:
        self.chat.bot_send("审查", card("别的话题", "done"))
        self.put_away(self.asking["id"])
        self.later(30 * DAY)
        self.assertEqual(self.chat.retire_workers(), ([], []))
        self.assertEqual(self.ids(archived=True), {self.asking["id"]})

    def test_a_stop_between_the_rows_and_the_files_leaves_what_the_next_round_removes(self) -> None:
        worker, had = self.filled("审查 · w1")
        self.store.delete_conversation(worker)
        self.assertEqual(self.store.gone_uploads(), sorted(had["gone"]))
        self.assertTrue(all(self.file(path_id).exists() for path_id in had["gone"]))
        again = Store(self.instance.config.db_path)
        self.assertEqual(again.gone_uploads(), sorted(had["gone"]))
        again.close()
        self.assertEqual(self.ada.request("GET", had["mine"]["url"])[0], 404)
        self.assertEqual(self.chat.retire_workers(), ([], []))
        self.assertEqual(self.store.gone_uploads(), [])
        self.assertFalse(any(self.file(path_id).exists() for path_id in had["gone"]))
        self.assertTrue(self.file(had["paths"]["shared"]).exists())

    def test_a_file_that_cannot_be_removed_now_is_tried_again(self) -> None:
        worker, had = self.filled("审查 · w1")
        stuck = self.file(had["paths"]["mine"])
        stuck.unlink()
        stuck.mkdir()
        self.put_away(worker)
        self.later(8 * DAY)
        with self.assertLogs("zcb_console", level="WARNING") as logs:
            self.assertEqual(self.chat.retire_workers(), ([], [worker]))
        self.assertEqual(len(logs.output), 1, logs.output)
        self.assertNotIn(had["paths"]["mine"], logs.output[0])
        self.assertEqual(self.store.gone_uploads(), [had["paths"]["mine"]])
        stuck.rmdir()
        stuck.write_bytes(b"\x89PNG mine")
        self.assertEqual(self.chat.retire_workers(), ([], []))
        self.assertEqual(self.store.gone_uploads(), [])
        self.assertFalse(stuck.exists())


class LaterPostTests(Base):

    def deleted(self) -> tuple[int, int]:
        worker = self.worker("审查 · w1")
        first = self.store.all("SELECT MIN(id) AS id FROM messages WHERE conversation_id = ?", worker)[0]["id"]
        self.put_away(worker)
        self.later(8 * DAY)
        self.assertEqual(self.chat.retire_workers(), ([], [worker]))
        return worker, first

    def notices(self) -> list[str]:
        found = [view for view in self.listed() if view["backend"] is None]
        return [message["content"] for message in self.ada.messages(found[0]["id"])] if found else []

    def test_what_follows_in_a_deleted_workers_topic_is_a_notice_and_no_post_is_lost(self) -> None:
        worker, first = self.deleted()
        posted = [self.chat.bot_send("🧰 审查 · w1", text) for text in
                  ("📄 会话「审查」的 agent 给这个 worker 的又一份指示：", "**Claude Code · 本轮进度**\n\n1. 读文件", "📬 做完了")]
        self.assertEqual(len(set(posted)), 3)
        self.assertEqual(self.notices(), ["**🧰 审查 · w1**\n\n📄 会话「审查」的 agent 给这个 worker 的又一份指示：",
                                          "**🧰 审查 · w1**\n\n**Claude Code · 本轮进度**\n\n1. 读文件",
                                          "**🧰 审查 · w1**\n\n📬 做完了"])
        self.assertTrue(all(self.store.message(message)["topic"] == "🧰 审查 · w1" for message in posted))
        with self.assertRaises(Refused) as refused:
            self.chat.bot_edit(first, card("审查", "running"))
        self.assertEqual((refused.exception.status, refused.exception.message), (400, "Invalid message(s)"))
        with self.assertRaises(Refused):
            self.chat.bot_react(first, "eyes", remove=False)
        self.assertIsNone(self.store.conversation_by_topic("🧰 审查 · w1"))
        self.assertEqual({view["title"] for view in self.listed()}, {"审查", "通知"})
        self.assertGreater(self.ada.new("/srv/work/ada", title="下一个")["id"], worker)
        self.chat.bot_send("🧰 审查 · w1", card("审查"))
        self.assertEqual(len(self.notices()), 4)

    def test_a_card_as_the_first_post_there_opens_a_conversation_as_a_first_card_does(self) -> None:
        worker, _ = self.deleted()
        self.chat.bot_send("🧰 审查 · w1", card("审查", number=2))
        self.chat.bot_send("🧰 审查 · w1", "📬 做完了")
        made = next(view for view in self.listed() if view["title"] == "审查 · w1")
        self.assertNotEqual(made["id"], worker)
        self.assertEqual(made["worker"], {"of": self.asking["id"], "number": 2, "state": "running"})
        self.assertEqual([message["content"] for message in self.ada.messages(made["id"])], [card("审查", number=2), "📬 做完了"])


class NoArchivingTests(Base):
    settings = {"worker_archive_hours": 0}

    def test_no_archiving_by_itself_with_the_hours_at_zero(self) -> None:
        worker, by_hand = self.worker("审查 · w1"), self.worker("审查 · w2")
        self.put_away(by_hand)
        self.later(6 * DAY)
        self.assertEqual(self.chat.retire_workers(), ([], []))
        self.later(2 * DAY)
        self.assertEqual(self.chat.retire_workers(), ([], [by_hand]))
        self.assertEqual(self.ids(), {self.asking["id"], worker})


class NoDeletingTests(Base):
    settings = {"worker_delete_days": 0}

    def test_no_deleting_with_the_days_at_zero(self) -> None:
        worker = self.worker("审查 · w1")
        self.later(25 * HOUR)
        self.assertEqual(self.chat.retire_workers(), ([worker], []))
        self.later(365 * DAY)
        self.assertEqual(self.chat.retire_workers(), ([], []))
        view = next(view for view in self.listed(archived=True) if view["id"] == worker)
        self.assertEqual(view["worker"], {"of": self.asking["id"], "number": 1, "state": "done"})


class NeitherTests(Base):
    settings = {"worker_archive_hours": 0, "worker_delete_days": 0}

    def test_both_at_zero_nothing_is_touched(self) -> None:
        worker, by_hand = self.worker("审查 · w1"), self.worker("审查 · w2")
        self.put_away(by_hand)
        self.later(365 * DAY)
        self.assertEqual(self.chat.retire_workers(), ([], []))
        self.assertEqual((self.ids(), self.ids(archived=True)), ({self.asking["id"], worker}, {by_hand}))


class SettingsTests(unittest.TestCase):
    def test_the_two_numbers_their_defaults_and_what_is_refused(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zcbc-") as tmp:
            where = Path(tmp) / "instance"
            run_admin("init", "--dir", str(where), "--public-origin", ORIGIN, "--phone-port", "0", "--bot-port", "0",
                      "--language", "zh")
            path = where / "config.json"
            written = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual((written["worker_archive_hours"], written["worker_delete_days"]), (24, 7))
            path.write_text(json.dumps({key: value for key, value in written.items() if not key.startswith("worker_")}),
                            encoding="utf-8")
            config = Config.load(where)
            self.assertEqual((config.worker_archive_hours, config.worker_delete_days), (24, 7))
            for name in ("worker_archive_hours", "worker_delete_days"):
                path.write_text(json.dumps({**written, name: 0}), encoding="utf-8")
                self.assertEqual(getattr(Config.load(where), name), 0)
                for bad in (-1, 1.5, "7", True, None):
                    path.write_text(json.dumps({**written, name: bad}), encoding="utf-8")
                    with self.assertRaises(ConfigError, msg=(name, bad)) as refused:
                        Config.load(where)
                    self.assertIn(f"{name} must be 0 or a positive integer", str(refused.exception))


class JanitorTests(Base):
    def test_every_ten_minutes_and_one_line_for_a_round_that_did_something(self) -> None:
        self.assertEqual(server.RETIRE_ROUNDS * self.app.janitor_seconds, 600.0)
        worker = self.worker("审查 · w1")
        self.later(25 * HOUR)
        with self.assertNoLogs("zcb_console", level="INFO"):
            for rounds in range(1, server.RETIRE_ROUNDS):
                self.app._janitor_round(rounds)
        self.assertIn(worker, self.ids())
        with self.assertLogs("zcb_console", level="INFO") as logs:
            self.app._janitor_round(server.RETIRE_ROUNDS)
        self.assertEqual(logs.output, [f"INFO:zcb_console:workers' conversations: 1 archived [{worker}], 0 deleted []"])
        with self.assertNoLogs("zcb_console", level="INFO"):
            self.app._janitor_round(2 * server.RETIRE_ROUNDS)
        self.later(7 * DAY)
        with self.assertLogs("zcb_console", level="INFO") as logs:
            self.app._janitor_round(3 * server.RETIRE_ROUNDS)
        self.assertEqual(logs.output, [f"INFO:zcb_console:workers' conversations: 0 archived [], 1 deleted [{worker}]"])

    def test_a_round_that_fails_is_said_and_the_janitor_goes_on(self) -> None:
        def broken() -> None:
            raise sqlite3.OperationalError("database is locked")

        self.chat.retire_workers = broken
        with self.assertLogs("zcb_console", level="ERROR") as logs:
            self.app._janitor_round(server.RETIRE_ROUNDS)
        self.assertIn("the workers' housekeeping failed", logs.output[0])
        del self.chat.retire_workers
        self.app._janitor_round(2 * server.RETIRE_ROUNDS)


class OldFileTests(unittest.TestCase):
    def test_a_file_made_before_the_housekeeping_gets_its_column_and_its_table(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zcbc-") as tmp:
            path = Path(tmp) / "console.sqlite3"
            Store(path).close()
            db = sqlite3.connect(path)
            db.execute("ALTER TABLE conversations DROP COLUMN taken_out")
            db.execute("DROP TABLE gone_uploads")
            db.execute("INSERT INTO conversations(user_id, title, title_key, topic, topic_key, created, last_ts) "
                       "VALUES (10, 'old', 'old', 'old', 'old', 1, 1)")
            db.commit()
            db.close()
            store = Store(path)
            self.addCleanup(store.close)
            self.assertIsNone(store.conversation(1)["taken_out"])
            self.assertEqual(store.gone_uploads(), [])


if __name__ == "__main__":
    unittest.main()
