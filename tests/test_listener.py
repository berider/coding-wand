from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from test_transport import FakeApi, ok
from coding_wand.config import Settings
from coding_wand.ingress import Ingress
from coding_wand.listener import Listener
from coding_wand.policy import AccessPolicy
from coding_wand.state import StateStore
from coding_wand.transport_server import ServerTransport


USER = 8
BOT = 9
STREAM = 4


def message_event(event_id: int, message_id: int, content: str, *, sender: int = USER, topic: str = "Task one") -> dict:
    return {
        "id": event_id,
        "type": "message",
        "message": stream_message(message_id, content, sender=sender, topic=topic),
    }


def stream_message(message_id: int, content: str, *, sender: int = USER, topic: str = "Task one") -> dict:
    return {
        "id": message_id,
        "type": "stream",
        "sender_id": sender,
        "stream_id": STREAM,
        "display_recipient": "project-private",
        "subject": topic,
        "content": content,
    }


class ListenerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        (root / "workspaces" / "proj").mkdir(parents=True)
        settings = Settings.from_env(
            {
                "WAND_KEYFILE": str(root / "keyfile"),
                "WAND_ALLOWED_USER_IDS": str(USER),
                "WAND_ALLOWED_STREAM_IDS": str(STREAM),
                "WAND_WORKSPACE_ROOTS": str(root / "workspaces"),
                "WAND_STATE_DIR": str(root / "state"),
                "WAND_DATA_DIR": str(root / "data"),
                "WAND_CLAUDE_HOME": str(root / "claude"),
                "WAND_CLAUDE_ACCOUNTS_DIR": str(root / "accounts"),
                "WAND_CODEX_HOME": str(root / "codex"),
            }
        )
        self.state = StateStore(root / "state.sqlite3")
        self.state.initialize()
        self.api = FakeApi()
        self.transport = ServerTransport(self.api, sleep=lambda _: None)
        ingress = Ingress(
            settings=settings,
            state=self.state,
            policy=AccessPolicy(settings.allowed_user_ids, settings.allowed_stream_ids),
            private_stream_ids=frozenset({STREAM}),
            bot_user_ids=frozenset({BOT}),
        )
        self.ingress = ingress
        self.listener = Listener(
            transport=self.transport,
            state=self.state,
            ingress=ingress,
            stream_ids=frozenset({STREAM}),
        )

    def test_first_run_registers_replies_and_persists_cursor(self) -> None:
        self.api.queue(
            "get_events",
            ok(
                events=[
                    {"id": 0, "type": "heartbeat"},
                    message_event(1, 201, "/help"),
                    message_event(2, 202, "echo", sender=BOT),
                ]
            ),
        )

        self.assertEqual(self.listener.step(), 2)

        self.assertEqual(len(self.api.calls_to("register")), 1)
        sent = self.api.calls_to("send_message")
        self.assertEqual(len(sent), 1)
        self.assertEqual((sent[0]["to"], sent[0]["topic"]), (STREAM, "Task one"))
        self.assertIn("/new", sent[0]["content"])
        cursor = self.state.load_cursor()
        self.assertEqual((cursor["queue_id"], cursor["last_event_id"]), ("q1", 2))
        self.assertEqual(cursor["last_message_id"], 201)

    def test_a_full_disk_is_said_once_an_hour_and_recovery_once(self) -> None:
        import sqlite3
        self.api.queue("get_events", ok(events=[message_event(1, 201, "hello")]))
        self.listener.step()
        before = len(self.api.calls_to("send_message"))
        real = self.state.save_queue_cursor

        def broken(**kwargs):
            raise sqlite3.OperationalError("database or disk is full")

        self.state.save_queue_cursor = broken
        stop = threading.Event()
        self.api.queue("get_events", ok(events=[{"id": 2, "type": "heartbeat"}]))
        self.listener.run(stop=stop, max_steps=1)
        sent = self.api.calls_to("send_message")
        self.assertEqual(len(sent), before + 1)
        self.assertEqual((sent[-1]["to"], sent[-1]["topic"]), (STREAM, "Task one"))
        self.assertTrue(sent[-1]["content"].startswith("⚠️ 磁盘满了"), sent[-1]["content"])
        self.api.queue("get_events", ok(events=[{"id": 3, "type": "heartbeat"}]))
        self.listener.run(stop=stop, max_steps=1)
        self.assertEqual(len(self.api.calls_to("send_message")), before + 1)
        self.state.save_queue_cursor = real
        self.api.queue("get_events", ok(events=[{"id": 4, "type": "heartbeat"}]))
        self.listener.step()
        sent = self.api.calls_to("send_message")
        self.assertEqual(len(sent), before + 2)
        self.assertTrue(sent[-1]["content"].startswith("✅ 磁盘有空间了"), sent[-1]["content"])
        self.api.queue("get_events", ok(events=[{"id": 5, "type": "heartbeat"}]))
        self.listener.step()
        self.assertEqual(len(self.api.calls_to("send_message")), before + 2)

    def test_a_message_whose_handling_failed_is_polled_again(self) -> None:
        ingress = self.listener.ingress
        real = ingress._route
        failures = [RuntimeError("database is locked")]

        def flaky(event):
            if failures:
                raise failures.pop()
            return real(event)

        ingress._route = flaky
        self.api.queue("get_events", ok(events=[message_event(1, 201, "/help")]))
        with self.assertLogs("coding_wand.listener", level="ERROR"), self.assertRaises(RuntimeError):
            self.listener.step()
        self.assertNotEqual(self.state.load_cursor()["last_event_id"], 1)
        self.assertEqual(self.api.calls_to("send_message"), [])
        self.api.queue("get_events", ok(events=[message_event(1, 201, "/help")]))
        self.assertEqual(self.listener.step(), 1)
        self.assertIn("/new", self.api.calls_to("send_message")[-1]["content"])
        self.assertEqual(self.state.load_cursor()["last_event_id"], 1)

    def test_a_message_that_keeps_failing_is_skipped_and_its_topic_told(self) -> None:
        def broken(event):
            raise RuntimeError("boom")

        self.listener.ingress._route = broken
        for attempt in range(3):
            self.api.queue("get_events", ok(events=[message_event(1, 201, "do it")]))
            with self.assertLogs("coding_wand.listener", level="ERROR"):
                if attempt < 2:
                    with self.assertRaises(RuntimeError):
                        self.listener.step()
                else:
                    self.listener.step()
        sent = self.api.calls_to("send_message")
        self.assertEqual(len(sent), 1)
        self.assertEqual((sent[0]["to"], sent[0]["topic"]), (STREAM, "Task one"))
        self.assertIn("试了 3 次都没成功", sent[0]["content"])
        self.assertIn("RuntimeError: boom", sent[0]["content"])
        self.assertEqual(self.state.load_cursor()["last_event_id"], 1)

    def test_a_message_whose_failure_could_not_even_be_recorded_is_taken_again(self) -> None:
        import sqlite3
        ingress = self.listener.ingress
        real_route, real_finish = ingress._route, self.state.finish_inbound_event
        failures = [sqlite3.OperationalError("database is locked")]

        def flaky_route(event):
            if failures:
                raise failures.pop()
            return real_route(event)

        def flaky_finish(event_id, *, error=None):
            if error:
                raise sqlite3.OperationalError("database is locked")
            return real_finish(event_id, error=error)

        ingress._route = flaky_route
        self.state.finish_inbound_event = flaky_finish
        self.api.queue("get_events", ok(events=[message_event(1, 201, "/help")]))
        with self.assertLogs("coding_wand.listener", level="ERROR"), self.assertRaises(sqlite3.OperationalError):
            self.listener.step()
        self.api.queue("get_events", ok(events=[message_event(1, 201, "/help")]))
        self.assertEqual(self.listener.step(), 1)
        self.assertIn("/new", self.api.calls_to("send_message")[-1]["content"])

    def test_a_backfilled_message_that_keeps_failing_is_retried_then_given_up_in_its_language(self) -> None:
        from unittest import mock
        from coding_wand import listener as listener_module
        self.state.set_language("en", stream_id=STREAM, topic="Task one")
        attempts = []

        def broken(event):
            attempts.append(event)
            raise RuntimeError("boom")

        self.listener.ingress._route = broken
        self.api.queue("get_messages", ok(messages=[stream_message(301, "do it")], found_newest=True))
        with mock.patch.object(listener_module.time, "sleep"), \
                self.assertLogs("coding_wand.listener", level="ERROR"):
            self.assertEqual(self.listener._backfill(after=300), 1)
        self.assertEqual(len(attempts), listener_module.INGRESS_ATTEMPTS)
        (sent,) = self.api.calls_to("send_message")
        self.assertEqual((sent["to"], sent["topic"]), (STREAM, "Task one"))
        self.assertIn("tried 3 times to handle that message", sent["content"])

    def test_a_cursor_that_could_not_be_saved_on_registering_still_gets_its_backfill(self) -> None:
        import sqlite3
        from coding_wand.transport_server import QueueExpired
        self.state.save_queue_cursor(queue_id="old-queue", last_event_id=41)
        self.state.record_seen_message(300)

        def poll(queue_id, last_event_id):
            if queue_id == "old-queue":
                raise QueueExpired("BAD_EVENT_QUEUE_ID", "Bad event queue ID: old-queue")
            return []

        self.listener.transport.poll = poll
        self.api.queue("register", ok(queue_id="q2", last_event_id=-1), ok(queue_id="q3", last_event_id=-1))
        self.api.queue("get_messages", ok(messages=[stream_message(301, "/new claude proj")], found_newest=True))
        real, calls = self.state.save_queue_cursor, []

        def full_once(**kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                raise sqlite3.OperationalError("database or disk is full")
            return real(**kwargs)

        self.state.save_queue_cursor = full_once
        self.listener.resume_or_register()
        with self.assertRaises(sqlite3.OperationalError):
            self.listener.step()
        self.listener.step()
        self.assertEqual(len(self.api.calls_to("get_messages")), 1)
        self.assertIsNotNone(self.state.resolve_session(stream_id=STREAM, topic="Task one"))

    def test_a_backfill_stopped_by_a_full_disk_runs_again_once_there_is_room(self) -> None:
        import sqlite3
        from unittest import mock
        from coding_wand import listener as listener_module
        ingress = self.listener.ingress
        real, failures = ingress._route, [sqlite3.OperationalError("database or disk is full")] * 4

        def full_for_a_while(event):
            if failures:
                raise failures.pop()
            return real(event)

        ingress._route = full_for_a_while
        self.listener._backfill_from = 300
        for _ in range(2):
            self.api.queue("get_messages", ok(messages=[stream_message(301, "/new claude proj")], found_newest=True))
        with mock.patch.object(listener_module.time, "sleep"), self.assertLogs("coding_wand.listener", level="ERROR"):
            for _ in range(4):
                with self.assertRaises(sqlite3.OperationalError):
                    self.listener._catch_up()
                self.api.queue("get_messages", ok(messages=[stream_message(301, "/new claude proj")], found_newest=True))
            self.listener._catch_up()
        self.assertIsNone(self.listener._backfill_from)
        self.assertIsNotNone(self.state.resolve_session(stream_id=STREAM, topic="Task one"))
        self.assertFalse(any("已跳过" in c["content"] for c in self.api.calls_to("send_message")))

    def test_restart_resumes_saved_queue_without_registering(self) -> None:
        self.state.save_queue_cursor(queue_id="old-queue", last_event_id=41)

        self.listener.step()

        self.assertEqual(self.api.calls_to("register"), [])
        self.assertEqual(
            self.api.calls_to("get_events")[0],
            {"queue_id": "old-queue", "last_event_id": 41, "dont_block": False},
        )

    def waiting(self) -> None:
        self.api.queue("get_messages", ok(messages=[
            stream_message(1, "/new claude proj"), stream_message(2, "echo", sender=BOT), stream_message(3, "please run"),
        ], found_newest=True))
        self.api.queue("get_events", ok(events=[{"id": 0, "type": "heartbeat"}]))

    def test_a_first_start_on_server_replays_nothing(self) -> None:
        self.waiting()
        self.assertEqual(self.listener.step(), 0)
        self.assertEqual(self.api.calls_to("get_messages"), [])
        self.assertIsNone(self.state.resolve_session(stream_id=STREAM, topic="Task one"))
        self.assertEqual(self.api.calls_to("send_message"), [])

    def test_the_consoles_bot_reads_what_is_waiting_at_its_first_start(self) -> None:
        listener = Listener(transport=self.transport, state=self.state, ingress=self.ingress,
                            stream_ids=frozenset({STREAM}), from_start=True)
        self.waiting()
        self.assertEqual(listener.step(), 0)
        self.assertEqual(self.api.calls_to("get_messages")[0]["anchor"], 0)
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        self.assertIsNotNone(session)
        self.assertEqual([turn["prompt"] for turn in self.state.list_turns(session["id"])], ["please run"])
        self.assertEqual(len(self.api.calls_to("send_message")), 1)
        self.assertEqual(self.state.load_cursor()["last_message_id"], 3)
        self.state.save_queue_cursor(queue_id=None, last_event_id=-1)
        again = Listener(transport=self.transport, state=self.state, ingress=self.ingress,
                         stream_ids=frozenset({STREAM}), from_start=True)
        self.api.queue("get_messages", ok(messages=[], found_newest=True))
        self.api.queue("get_events", ok(events=[{"id": 0, "type": "heartbeat"}]))
        again.step()
        self.assertEqual(self.api.calls_to("get_messages")[1]["anchor"], 3)
        self.assertEqual(len(self.api.calls_to("send_message")), 1)

    def test_the_consoles_bot_whose_queue_expired_before_any_message_reads_from_the_start_too(self) -> None:
        listener = Listener(transport=self.transport, state=self.state, ingress=self.ingress,
                            stream_ids=frozenset({STREAM}), from_start=True)
        self.state.save_queue_cursor(queue_id="old-queue", last_event_id=-1)
        self.api.queue("get_events",
                       {"result": "error", "code": "BAD_EVENT_QUEUE_ID", "msg": "Bad event queue ID: old-queue"})
        self.api.queue("register", ok(queue_id="q2", last_event_id=-1))
        self.api.queue("get_messages", ok(messages=[stream_message(1, "/new claude proj")], found_newest=True))
        self.assertEqual(listener.step(), 0)
        self.assertEqual(self.api.calls_to("get_messages")[0]["anchor"], 0)
        self.assertIsNotNone(self.state.resolve_session(stream_id=STREAM, topic="Task one"))

    def test_expired_queue_reregisters_backfills_and_dedupes_live_replay(self) -> None:
        self.state.save_queue_cursor(queue_id="old-queue", last_event_id=41)
        self.state.record_seen_message(300)
        self.api.queue(
            "get_events",
            {"result": "error", "code": "BAD_EVENT_QUEUE_ID", "msg": "Bad event queue ID: old-queue"},
            ok(events=[message_event(1, 301, "/new claude proj")]),
        )
        self.api.queue("register", ok(queue_id="q2", last_event_id=-1))
        self.api.queue(
            "get_messages",
            ok(messages=[stream_message(301, "/new claude proj"), stream_message(302, "please run")], found_newest=True),
        )

        self.assertEqual(self.listener.step(), 0)
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        self.assertIsNotNone(session)
        self.assertEqual(len(self.state.list_turns(session["id"])), 1)
        self.assertEqual(self.api.calls_to("get_messages")[0]["anchor"], 300)
        sent = self.api.calls_to("send_message")
        self.assertEqual(len(sent), 1)
        self.assertIn("已新建", sent[0]["content"])
        cursor = self.state.load_cursor()
        self.assertEqual(cursor["queue_id"], "q2")
        self.assertEqual(cursor["last_message_id"], 302)

        self.assertEqual(self.listener.step(), 1)
        self.assertEqual(len(self.api.calls_to("send_message")), 1)
        self.assertEqual(self.state.load_cursor()["last_event_id"], 1)

    def test_nothing_said_in_the_boards_channel_reaches_a_session_whoever_says_it(self) -> None:
        boards = 6
        self.ingress.private_stream_ids = frozenset({STREAM, boards})
        self.api.queue("get_events", ok(events=[message_event(1, 301, "/new claude proj")]))
        self.listener.step()
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        sent = len(self.api.calls_to("send_message"))
        said = [(USER, "please run"), (USER, "/new claude proj"), (USER, "/stop"), (77, "**「前端」**\n\nplease run"), (BOT, "please run")]
        events = [message_event(number, 400 + number, text, sender=sender) for number, (sender, text) in enumerate(said, 2)]
        for event in events:
            event["message"].update(stream_id=boards, display_recipient="boards")
        events.append({"id": 20, "type": "update_message", "user_id": USER, "message_id": 402, "message_ids": [402], "stream_id": boards,
                       "new_stream_id": STREAM, "orig_subject": "Task one", "subject": "Task one", "propagate_mode": "change_one"})
        with mock.patch.object(self.ingress, "handle", wraps=self.ingress.handle) as handled:
            results = []
            handled.side_effect = lambda event: results.append(type(self.ingress).handle(self.ingress, event)) or results[-1]
            self.api.queue("get_events", ok(events=events))
            self.assertEqual(self.listener.step(), len(events))
        self.assertEqual(len(results), len(events))
        for actions in results:
            self.assertEqual([type(action).__name__ for action in actions], ["Ignored"], actions)
        self.assertEqual(self.state.list_turns(session["id"]), [])
        self.assertIsNone(self.state.resolve_session(stream_id=boards, topic="Task one"))
        self.assertEqual(len(self.api.calls_to("send_message")), sent)

    def test_undecodable_event_is_dropped_and_cursor_still_advances(self) -> None:
        self.api.queue(
            "get_events",
            ok(events=[{"id": 5, "type": "message", "message": {"type": "stream", "id": "bad"}}]),
        )
        self.assertEqual(self.listener.step(), 1)
        self.assertEqual(self.state.load_cursor()["last_event_id"], 5)
        self.assertEqual(self.api.calls_to("send_message"), [])

    def test_run_honours_stop_and_max_steps(self) -> None:
        stop = threading.Event()
        self.listener.run(stop=stop, max_steps=3)
        self.assertEqual(len(self.api.calls_to("get_events")), 3)

        stop.set()
        self.listener.run(stop=stop, max_steps=3)
        self.assertEqual(len(self.api.calls_to("get_events")), 3)


if __name__ == "__main__":
    unittest.main()
