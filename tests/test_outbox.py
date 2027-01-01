from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from coding_wand.outbox import DurableOutbox, OutboxDispatcher
from coding_wand.state import InvalidTransition, StateConflict, StateStore


class FakeTransport:
    def __init__(self, failures: int = 0) -> None:
        self.failures = failures
        self.calls: list[tuple[str, dict]] = []
        self.attempts: list[int] = []

    def execute(self, operation: str, payload: dict, attempts: int = 1) -> str:
        self.attempts.append(attempts)
        self.calls.append((operation, payload))
        if self.failures:
            self.failures -= 1
            raise RuntimeError("temporary failure at https://secret.example/token")
        return "message-42"


class DurableOutboxTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        state = StateStore(Path(self.temporary.name) / "state.sqlite3")
        state.initialize()
        self.outbox = DurableOutbox(state)
        self.now = datetime(2026, 9, 6, 12, tzinfo=timezone.utc)

    def test_enqueue_is_idempotent_but_rejects_conflicting_payload(self) -> None:
        first, created = self.outbox.enqueue(
            idempotency_key="reply:1",
            operation="send_message",
            payload={"content": "hello"},
            now=self.now,
        )
        repeated, created_again = self.outbox.enqueue(
            idempotency_key="reply:1",
            operation="send_message",
            payload={"content": "hello"},
            now=self.now,
        )

        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first["id"], repeated["id"])
        with self.assertRaises(StateConflict):
            self.outbox.enqueue(
                idempotency_key="reply:1",
                operation="send_message",
                payload={"content": "different"},
                now=self.now,
            )

    def test_expired_lease_can_be_reclaimed(self) -> None:
        item, _ = self.outbox.enqueue(
            idempotency_key="reply:1",
            operation="send_message",
            payload={"content": "hello"},
            now=self.now,
        )
        first = self.outbox.claim(
            lease_owner="worker-a", lease_seconds=60, now=self.now
        )
        self.assertEqual(first["id"], item["id"])
        self.assertIsNone(
            self.outbox.claim(
                lease_owner="worker-b",
                now=self.now + timedelta(seconds=59),
            )
        )

        reclaimed = self.outbox.claim(
            lease_owner="worker-b",
            now=self.now + timedelta(seconds=61),
        )
        self.assertEqual(reclaimed["id"], item["id"])
        self.assertEqual(reclaimed["attempts"], 2)
        with self.assertRaises(InvalidTransition):
            self.outbox.complete(item["id"], lease_owner="worker-a")
        self.outbox.complete(
            item["id"],
            lease_owner="worker-b",
            external_message_id="42",
            now=self.now + timedelta(seconds=61),
        )
        self.assertEqual(self.outbox.get(item["id"])["status"], "sent")

    def test_dispatcher_retries_without_duplicate_outbox_item(self) -> None:
        item, _ = self.outbox.enqueue(
            idempotency_key="reply:1",
            operation="send_message",
            payload={"content": "hello"},
            now=self.now,
        )
        transport = FakeTransport(failures=1)
        dispatcher = OutboxDispatcher(self.outbox, transport, retry_seconds=5)

        self.assertEqual(
            dispatcher.dispatch_once(lease_owner="worker", now=self.now),
            "retry",
        )
        stored = self.outbox.get(item["id"])
        self.assertEqual(stored["status"], "pending")
        self.assertEqual(stored["attempts"], 1)
        self.assertNotIn("secret.example", stored["last_error"])
        self.assertEqual(
            dispatcher.dispatch_once(
                lease_owner="worker", now=self.now + timedelta(seconds=4)
            ),
            "idle",
        )
        self.assertEqual(
            dispatcher.dispatch_once(
                lease_owner="worker", now=self.now + timedelta(seconds=5)
            ),
            "sent",
        )
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(transport.attempts, [1, 2])
        self.assertEqual(self.outbox.get(item["id"])["external_message_id"], "message-42")

    def test_rows_with_files_can_be_claimed_apart(self) -> None:
        for key, operation, payload in (("a", "send_message", {"content": 'text about "uploads": none here'}),
                                        ("b", "send_message", {"content": "x", "uploads": ["/w/p.pdf"]}),
                                        ("c", "upload_file", {"paths": ["/w/p.png"]}),
                                        ("d", "update_message", {"message_id": 7, "content": "y"})):
            self.outbox.enqueue(idempotency_key=key, operation=operation, payload=payload, now=self.now)

        def claimed(files: bool | None, now: datetime) -> list[str]:
            keys = []
            while (item := self.outbox.claim(lease_owner="worker", now=now, files=files)) is not None:
                keys.append(item["idempotency_key"])
            return keys

        self.assertEqual(claimed(True, self.now), ["b", "c"])
        self.assertEqual(claimed(False, self.now), ["a", "d"])
        later = self.now + timedelta(seconds=61)
        self.assertEqual(claimed(False, later), ["a", "d"])
        self.assertEqual(claimed(None, later), ["b", "c"])

    def test_within_one_topic_the_two_lanes_keep_the_order(self) -> None:
        def put(key: str, topic: str, **payload: object) -> None:
            self.outbox.enqueue(idempotency_key=key, operation="send_message", now=self.now,
                                payload={"stream_id": 1, "topic": topic, "content": key, **payload})

        def claim(files: bool, now: datetime) -> tuple[int, str] | None:
            item = self.outbox.claim(lease_owner="worker", now=now, files=files)
            return item and (item["id"], item["idempotency_key"])

        put("ada's file", "Ada", uploads=["/w/p.pdf"])
        put("ada again", "Ada")
        put("ben", "Ben")
        put("ben's file", "Ben", uploads=["/w/q.pdf"])
        self.assertEqual(claim(False, self.now)[1], "ben", "another topic goes on; ada's file is still pending")
        file_id, name = claim(True, self.now)
        self.assertEqual(name, "ada's file")
        self.assertIsNone(claim(True, self.now), "and ben's file waits for his answer before it")
        later = self.now + timedelta(seconds=30)
        self.assertIsNone(claim(False, later), "ada's file is being sent")
        self.outbox.retry(file_id, lease_owner="worker", error=RuntimeError("x"), delay_seconds=60, now=later)
        self.assertIsNone(claim(False, later), "it failed and waits to be tried again")
        later += timedelta(seconds=60)
        self.assertEqual(claim(True, later), (file_id, "ada's file"))
        self.outbox.complete(file_id, lease_owner="worker", now=later)
        self.assertEqual(claim(False, later)[1], "ada again")

    def test_after_an_outage_the_answers_of_a_topic_come_in_their_order(self) -> None:
        for files, row in ((False, {}), (True, {"uploads": ["/w/p.pdf"]})):
            transport = FakeTransport(failures=5)
            dispatcher = OutboxDispatcher(self.outbox, transport, retry_seconds=5)
            clock = self.now

            def put(content: str, topic: str) -> None:
                self.outbox.enqueue(idempotency_key=f"{files}:{content}", operation="send_message", now=clock,
                                    payload={"stream_id": 1, "topic": topic, "content": content, **row})

            put("first answer", "Ada")
            for _ in range(4):
                dispatcher.dispatch_once(lease_owner="w", now=clock, files=files)
                clock += timedelta(seconds=10)
            put("second answer", "Ada")
            put("ben", "Ben")
            tried = len(transport.calls)
            sent = []
            for _ in range(30):
                while (result := dispatcher.dispatch_once(lease_owner="w", now=clock, files=files)) != "idle":
                    if result == "sent":
                        sent.append(transport.calls[-1][1]["content"])
                clock += timedelta(seconds=5)
            self.assertGreaterEqual(tried, 3)
            self.assertEqual([text for text in sent if text != "ben"], ["first answer", "second answer"])
            self.assertEqual(sent[0], "ben", "another topic does not wait for them")

    def test_repeated_failures_back_off_exponentially_with_cap(self) -> None:
        item, _ = self.outbox.enqueue(
            idempotency_key="reply:1",
            operation="send_message",
            payload={"content": "x" * 20000},
            now=self.now,
        )
        transport = FakeTransport(failures=99)
        dispatcher = OutboxDispatcher(self.outbox, transport, retry_seconds=5)

        expected_delays = [5, 10, 20, 40, 80, 160, 300, 300]
        clock = self.now
        for attempt, delay in enumerate(expected_delays, start=1):
            self.assertEqual(
                dispatcher.dispatch_once(lease_owner="worker", now=clock), "retry"
            )
            stored = self.outbox.get(item["id"])
            self.assertEqual(stored["attempts"], attempt)
            self.assertEqual(
                stored["available_at"],
                (clock + timedelta(seconds=delay)).isoformat(timespec="milliseconds"),
            )
            self.assertEqual(
                dispatcher.dispatch_once(
                    lease_owner="worker", now=clock + timedelta(seconds=delay - 1)
                ),
                "idle",
            )
            clock = clock + timedelta(seconds=delay)

        with self.assertRaises(InvalidTransition):
            self.outbox.retry(
                item["id"], lease_owner="someone-else", error=RuntimeError("x")
            )


if __name__ == "__main__":
    unittest.main()
