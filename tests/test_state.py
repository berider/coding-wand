from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import sqlite3
import tempfile
import unittest
from pathlib import Path

from coding_wand.backends import BACKENDS
from coding_wand.state import InvalidTransition, StateConflict, StateStore


class StateStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = StateStore(Path(self.temporary.name) / "state.sqlite3")
        self.store.initialize()

    def create_session(self, message_id: int, topic: str = "task") -> dict:
        return self.store.create_session(
            owner_user_id=101,
            stream_id=202,
            topic=topic,
            created_by_message_id=message_id,
            backend="codex",
            cwd="/srv/workspaces/project",
        )

    def test_keepalive_anchor_ignores_turns_that_never_reached_a_model(self) -> None:
        session = self.create_session(1001)
        first, _ = self.store.enqueue_turn(session_id=session["id"], source_message_id=1, prompt="one")
        self.store.claim_next_turn(1)
        self.store.finish_turn(first["id"], "done")
        self.store.update_turn(first["id"], actual_model="gpt-6-astra")
        anchored = self.store.get_turn(first["id"])["finished_at"]
        second, _ = self.store.enqueue_turn(session_id=session["id"], source_message_id=2, prompt="two")
        self.store.claim_next_turn(1)
        self.store.finish_turn(second["id"], "failed", error="quota")
        view = self.store.keepalive_view(session["id"])
        self.assertEqual(view["last_turn_at"], anchored)
        self.assertEqual(view["last_prompt_at"], self.store.get_turn(second["id"])["queued_at"])

    def test_keepalive_anchor_skips_a_codex_review(self) -> None:
        session = self.create_session(1002)
        first, _ = self.store.enqueue_turn(session_id=session["id"], source_message_id=1, prompt="one")
        self.store.claim_next_turn(1)
        self.store.finish_turn(first["id"], "done")
        self.store.update_turn(first["id"], actual_model="gpt-6-astra")
        anchored = self.store.get_turn(first["id"])["finished_at"]
        review, _ = self.store.enqueue_turn(session_id=session["id"], source_message_id=2, prompt="/review", kind="review")
        self.store.claim_next_turn(1)
        self.store.finish_turn(review["id"], "done")
        self.store.update_turn(review["id"], actual_model="gpt-6-astra")
        view = self.store.keepalive_view(session["id"])
        self.assertEqual(view["last_turn_at"], anchored)
        self.assertEqual(view["last_prompt_at"], self.store.get_turn(review["id"])["queued_at"])

    def test_open_turn_places_says_where_the_open_turns_are(self) -> None:
        busy = self.create_session(1, topic="重构登录")
        waiting = self.create_session(2, topic="写周报")
        idle = self.create_session(3, topic="闲着")
        finished, _ = self.store.enqueue_turn(session_id=idle["id"], source_message_id=10, prompt="done")
        self.store.claim_next_turn(1)
        self.store.finish_turn(finished["id"], "done")
        self.store.enqueue_turn(session_id=waiting["id"], source_message_id=11, prompt="w1")
        self.assertEqual([row["current_topic"] for row in self.store.open_turn_places()], ["写周报"])
        tick, _ = self.store.enqueue_turn(session_id=busy["id"], source_message_id=12, prompt="t", kind="tick")
        self.store.enqueue_turn(session_id=busy["id"], source_message_id=13, prompt="b2")
        self.store.enqueue_turn(session_id=busy["id"], source_message_id=14, prompt="b3")
        claimed = self.store.claim_next_turn(1, except_sessions=[waiting["id"]])
        self.assertEqual(claimed["id"], tick["id"])
        rows = self.store.open_turn_places()
        self.assertEqual([row["current_topic"] for row in rows], ["重构登录", "写周报"])
        first, second = rows
        self.assertEqual((first["session_id"], first["stream_id"], first["backend"]), (busy["id"], 202, "codex"))
        self.assertEqual((first["running"], first["queued"], first["running_kind"]), (1, 2, "tick"))
        self.assertEqual(first["started_at"], self.store.get_turn(tick["id"])["started_at"])
        self.assertEqual((second["running"], second["queued"], second["started_at"], second["running_kind"]),
                         (0, 1, None, None))
        self.assertEqual(sum(row["running"] + row["queued"] for row in rows), self.store.count_open_turns())

    def test_the_anchor_carries_what_its_cache_is_keyed_on(self) -> None:
        session = self.create_session(1)
        warm, _ = self.store.enqueue_turn(session_id=session["id"], source_message_id=1, prompt="one")
        self.store.claim_next_turn(1)
        self.store.update_turn(warm["id"], account="c", cli_build="/x/2.1.293|1|2", effort="high")
        self.store.finish_turn(warm["id"], "done")
        self.store.update_turn(warm["id"], actual_model="gpt-6-astra")
        view = self.store.keepalive_view(session["id"])
        self.assertEqual(
            (view["last_turn_model"], view["last_turn_account"], view["last_turn_cli"], view["last_turn_effort"]),
            ("gpt-6-astra", "c", "/x/2.1.293|1|2", "high"),
        )
        self.assertFalse(view["compacted_since"])
        failed, _ = self.store.enqueue_turn(
            session_id=session["id"], source_message_id=2, prompt="/compact", kind="compact"
        )
        self.store.claim_next_turn(1)
        self.store.finish_turn(failed["id"], "failed", error="quota")
        self.assertFalse(self.store.keepalive_view(session["id"])["compacted_since"])
        done, _ = self.store.enqueue_turn(
            session_id=session["id"], source_message_id=3, prompt="/compact", kind="compact"
        )
        self.store.claim_next_turn(1)
        self.store.finish_turn(done["id"], "done")
        self.assertTrue(self.store.keepalive_view(session["id"])["compacted_since"])
        later, _ = self.store.enqueue_turn(session_id=session["id"], source_message_id=4, prompt="two")
        self.store.claim_next_turn(1)
        self.store.finish_turn(later["id"], "done")
        self.store.update_turn(later["id"], actual_model="gpt-6-astra")
        view = self.store.keepalive_view(session["id"])
        self.assertFalse(view["compacted_since"])
        self.assertIsNone(view["last_turn_account"])

    def test_keepalive_ticks_neither_wait_for_nor_take_a_work_slot(self) -> None:
        busy, warm, other = (self.create_session(n, topic=f"t{n}") for n in (1, 2, 3))
        self.store.enqueue_turn(session_id=busy["id"], source_message_id=1, prompt="long task")
        self.assertIsNotNone(self.store.claim_next_turn(1))
        self.store.enqueue_turn(session_id=other["id"], source_message_id=2, prompt="waits")
        self.store.enqueue_turn(session_id=warm["id"], source_message_id=3, prompt="tick", kind="tick")
        claimed = self.store.claim_next_turn(1)
        self.assertEqual((claimed["kind"], claimed["session_id"]), ("tick", warm["id"]))
        self.assertIsNone(self.store.claim_next_turn(1))
        self.store.enqueue_turn(session_id=other["id"], source_message_id=4, prompt="/compact", kind="compact")
        self.assertIsNone(self.store.claim_next_turn(1))
        self.assertEqual(self.store.claim_next_turn(2)["session_id"], other["id"])

    def test_v19_turns_get_their_kind_from_the_prompt(self) -> None:
        from coding_wand import keepalive
        session = self.create_session(1)
        for number, prompt in enumerate(("hello", "/compact", keepalive.PROMPT), start=1):
            self.store.enqueue_turn(session_id=session["id"], source_message_id=number, prompt=prompt)
        with sqlite3.connect(self.store.path) as connection:
            for column in ("kind", "account", "cli_build", "effort", "runtime"):
                connection.execute(f"ALTER TABLE turns DROP COLUMN {column}")
            connection.execute("PRAGMA user_version = 19")
        self.store.initialize()
        kinds = [turn["kind"] for turn in self.store.list_turns(session["id"])]
        self.assertEqual(kinds, ["task", "compact", "tick"])
        self.assertIn("runtime", self.store.list_turns(session["id"])[0])

    def test_session_creation_is_idempotent_but_rejects_conflict(self) -> None:
        first = self.create_session(1001)
        repeated = self.create_session(1001)
        self.assertEqual(first["id"], repeated["id"])

        with self.assertRaises(StateConflict):
            self.store.create_session(
                owner_user_id=101,
                stream_id=202,
                topic="task",
                created_by_message_id=1001,
                backend="claude",
                cwd="/srv/workspaces/project",
            )

    def test_topic_binding_survives_rename_via_message_id(self) -> None:
        session = self.create_session(1001, "Build API")
        self.assertEqual(
            self.store.resolve_session(stream_id=202, topic="build api")["id"],
            session["id"],
        )
        self.store.bind_message(
            session_id=session["id"],
            message_id=1002,
            stream_id=202,
            topic="Build API",
        )

        self.store.rebind_session_topic(
            session_id=session["id"], stream_id=303, topic="Renamed task"
        )

        self.assertIsNone(
            self.store.resolve_session(stream_id=202, topic="Build API")
        )
        self.assertEqual(
            self.store.resolve_session(stream_id=303, topic="RENAMED TASK")["id"],
            session["id"],
        )
        self.assertEqual(
            self.store.resolve_session(
                stream_id=202, topic="Build API", message_id=1002
            )["id"],
            session["id"],
        )

    def test_redelivered_creation_message_survives_rename_and_move(self) -> None:
        session = self.create_session(1001, "Build API")
        self.store.rebind_session_topic(
            session_id=session["id"], stream_id=303, topic="Renamed task"
        )

        replayed = self.create_session(1001, "Build API")

        self.assertEqual(replayed["id"], session["id"])
        self.assertEqual(replayed["stream_id"], 303)
        self.assertEqual(replayed["current_topic"], "Renamed task")

    def test_active_topic_and_message_cannot_bind_two_sessions(self) -> None:
        first = self.create_session(1001, "task")
        with self.assertRaises(StateConflict):
            self.create_session(1002, "TASK")

        second = self.create_session(1003, "other")
        self.store.bind_message(
            session_id=first["id"],
            message_id=1010,
            stream_id=202,
            topic="task",
        )
        with self.assertRaises(StateConflict):
            self.store.bind_message(
                session_id=second["id"],
                message_id=1010,
                stream_id=202,
                topic="other",
            )


    def test_turn_message_is_idempotent_but_rejects_conflict(self) -> None:
        session = self.create_session(1001)
        first, created = self.store.enqueue_turn(
            session_id=session["id"], source_message_id=2001, prompt="work"
        )
        repeated, created_again = self.store.enqueue_turn(
            session_id=session["id"], source_message_id=2001, prompt="work"
        )

        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first["id"], repeated["id"])
        with self.assertRaises(StateConflict):
            self.store.enqueue_turn(
                session_id=session["id"],
                source_message_id=2001,
                prompt="different work",
            )

    def test_two_sessions_can_run_while_same_session_stays_serial(self) -> None:
        first_session = self.create_session(1001, "first")
        second_session = self.create_session(1002, "second")
        first, _ = self.store.enqueue_turn(
            session_id=first_session["id"], source_message_id=2001, prompt="one"
        )
        blocked, _ = self.store.enqueue_turn(
            session_id=first_session["id"], source_message_id=2002, prompt="two"
        )
        other, _ = self.store.enqueue_turn(
            session_id=second_session["id"], source_message_id=2003, prompt="three"
        )

        self.assertEqual(self.store.claim_next_turn(2)["id"], first["id"])
        self.assertEqual(self.store.claim_next_turn(2)["id"], other["id"])
        self.assertIsNone(self.store.claim_next_turn(2))

        self.store.finish_turn(first["id"], "done", final_text="complete")
        self.assertEqual(self.store.claim_next_turn(2)["id"], blocked["id"])
        self.assertIsNone(self.store.claim_next_turn(2))
        self.store.finish_turn(other["id"], "done")
        self.store.finish_turn(blocked["id"], "done")

    def test_single_concurrency_gate_remains_available(self) -> None:
        first_session = self.create_session(1001, "first")
        second_session = self.create_session(1002, "second")
        self.store.enqueue_turn(
            session_id=first_session["id"], source_message_id=2001, prompt="one"
        )
        self.store.enqueue_turn(
            session_id=second_session["id"], source_message_id=2002, prompt="two"
        )

        self.assertIsNotNone(self.store.claim_next_turn(1))
        self.assertIsNone(self.store.claim_next_turn(1))


    def queue_up(self, *topics: str) -> dict[str, dict]:
        turns = {}
        for topic in topics:
            self.queued_up = number = getattr(self, "queued_up", 5000) + 1
            session = self.create_session(number, topic)
            turns[topic], _ = self.store.enqueue_turn(session_id=session["id"], source_message_id=number + 1000, prompt=topic)
        return turns

    def claim_all(self, limit: int, turns: dict[str, dict], workers: tuple[str, ...]) -> list[str]:
        topic_of = {turn["id"]: topic for topic, turn in turns.items()}
        sessions = [turns[topic]["session_id"] for topic in workers]
        started = []
        while (claimed := self.store.claim_next_turn(limit, worker_sessions=sessions)) is not None:
            started.append(topic_of[claimed["id"]])
        return started

    def test_how_many_places_workers_turns_may_hold(self) -> None:
        from coding_wand.state import worker_places
        self.assertEqual([worker_places(limit) for limit in range(1, 9)], [1, 1, 1, 2, 3, 4, 5, 6])

    def test_workers_turns_hold_their_share_and_a_place_is_kept_for_a_turn_that_is_not_theirs(self) -> None:
        for limit, share in ((3, 1), (6, 4)):
            with self.subTest(limit=limit):
                self.store = StateStore(Path(self.temporary.name) / f"limit-{limit}.sqlite3")
                self.store.initialize()
                workers = tuple(f"w{number}" for number in range(1, 9))
                turns = self.queue_up("asker", *workers)
                self.assertEqual(self.claim_all(limit, turns, workers), ["asker", *workers[:share]])
                self.assertEqual(len(self.store.running_turns()), limit - 1)
                turns.update(self.queue_up("person"))
                self.assertEqual(self.claim_all(limit, turns, workers), ["person"])
                turns.update(self.queue_up("another"))
                self.assertEqual(self.claim_all(limit, turns, workers), [])
                self.store.finish_turn(turns["w1"]["id"], "done")
                self.assertEqual(self.claim_all(limit, turns, workers), ["another"])
                self.store.finish_turn(turns["person"]["id"], "done")
                self.assertEqual(self.claim_all(limit, turns, workers), [workers[share]])
                self.store.finish_turn(turns["another"]["id"], "done")
                self.assertEqual(self.claim_all(limit, turns, workers), [])
                rest = []
                for topic in (*workers[1:share + 1], *workers[share + 1:]):
                    self.store.finish_turn(turns[topic]["id"], "done")
                    rest += self.claim_all(limit, turns, workers)
                self.assertEqual(rest, list(workers[share + 1:]))

    def test_with_a_limit_of_two_a_worker_still_runs_and_a_person_goes_first(self) -> None:
        turns = self.queue_up("asker", "w1", "w2", "w3")
        workers = ("w1", "w2", "w3")
        self.assertEqual(self.claim_all(2, turns, workers), ["asker", "w1"])
        turns.update(self.queue_up("person"))
        self.assertEqual(self.claim_all(2, turns, workers), [])
        self.store.finish_turn(turns["w1"]["id"], "done")
        self.assertEqual(self.claim_all(2, turns, workers), ["person"])
        self.store.finish_turn(turns["person"]["id"], "done")
        self.assertEqual(self.claim_all(2, turns, workers), ["w2"])
        self.store.finish_turn(turns["asker"]["id"], "done")
        self.assertEqual(self.claim_all(2, turns, workers), [])
        self.store.finish_turn(turns["w2"]["id"], "done")
        self.assertEqual(self.claim_all(2, turns, workers), ["w3"])
        self.store.finish_turn(turns["w3"]["id"], "done")
        self.assertEqual(self.store.count_open_turns(), 0)

    def test_with_a_limit_of_one_turns_run_one_at_a_time_and_a_person_goes_first(self) -> None:
        turns = self.queue_up("w1", "w2", "person")
        workers = ("w1", "w2")
        order = []
        for _ in range(3):
            order += (started := self.claim_all(1, turns, workers))
            self.assertEqual(len(started), 1, order)
            self.store.finish_turn(turns[started[0]]["id"], "done")
        self.assertEqual(order, ["person", "w1", "w2"])

    def test_a_workers_tick_is_outside_the_share_and_a_held_session_is_passed_over(self) -> None:
        turns = self.queue_up("asker", "w1", "w2", "person")
        workers = ("w1", "w2")
        ids = [turns[topic]["session_id"] for topic in workers]
        tick, _ = self.store.enqueue_turn(session_id=turns["w2"]["session_id"], source_message_id=9, prompt="tick", kind="tick")
        claim = lambda: self.store.claim_next_turn(3, except_sessions=[turns["person"]["session_id"]], worker_sessions=ids)
        self.assertEqual([claim()["id"] for _ in range(3)], [turns["asker"]["id"], turns["w1"]["id"], tick["id"]])
        self.assertIsNone(claim())
        self.store.finish_turn(tick["id"], "done")
        self.assertIsNone(claim())
        self.assertEqual(self.store.claim_next_turn(3, worker_sessions=ids)["id"], turns["person"]["id"])
        again, _ = self.store.enqueue_turn(session_id=turns["w2"]["session_id"], source_message_id=10, prompt="tick", kind="tick")
        self.assertEqual(self.store.claim_next_turn(3, worker_sessions=ids)["id"], again["id"])

    def test_without_workers_the_order_is_the_queues(self) -> None:
        turns = self.queue_up("one", "two", "three", "four")
        self.assertEqual(self.claim_all(3, turns, ()), ["one", "two", "three"])
        self.store.finish_turn(turns["one"]["id"], "done")
        self.assertEqual(self.claim_all(3, turns, ("one",)), ["four"])

    def test_concurrent_claimers_cannot_exceed_global_limit(self) -> None:
        first_session = self.create_session(1001, "first")
        second_session = self.create_session(1002, "second")
        self.store.enqueue_turn(
            session_id=first_session["id"], source_message_id=2001, prompt="one"
        )
        self.store.enqueue_turn(
            session_id=second_session["id"], source_message_id=2002, prompt="two"
        )

        def claim(_: int) -> dict | None:
            independent_store = StateStore(self.store.path)
            return independent_store.claim_next_turn(1)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(claim, range(2)))

        claimed = [result for result in results if result is not None]
        self.assertEqual(len(claimed), 1)

    def test_restart_recovery_interrupts_running_turns(self) -> None:
        session = self.create_session(1001)
        turn, _ = self.store.enqueue_turn(
            session_id=session["id"], source_message_id=2001, prompt="work"
        )
        self.store.claim_next_turn(1)

        recovered = self.store.recover_running_turns("restart")
        stored = self.store.get_turn(turn["id"])

        self.assertEqual(recovered, (turn["id"],))
        self.assertEqual(stored["status"], "interrupted")
        self.assertEqual(stored["error"], "restart")

    def test_only_running_turn_can_finish(self) -> None:
        session = self.create_session(1001)
        turn, _ = self.store.enqueue_turn(
            session_id=session["id"], source_message_id=2001, prompt="work"
        )

        with self.assertRaises(InvalidTransition):
            self.store.finish_turn(turn["id"], "done")

    def test_inbound_event_reservation_deduplicates_event_id(self) -> None:
        self.assertTrue(
            self.store.reserve_inbound_event(
                event_id="queue:1", event_type="message", message_id=2001
            )
        )
        self.assertTrue(
            self.store.reserve_inbound_event(
                event_id="queue:1", event_type="message", message_id=2001
            )
        )
        self.store.finish_inbound_event("queue:1")
        self.assertFalse(
            self.store.reserve_inbound_event(
                event_id="queue:1", event_type="message", message_id=2001
            )
        )
        with self.assertRaises(InvalidTransition):
            self.store.finish_inbound_event("queue:1")

    def test_a_sessions_last_word_is_a_persons_newest_message_and_no_card_of_the_bots(self) -> None:
        session = self.create_session(1001)
        for message_id in (2001, 2003):
            self.store.reserve_inbound_event(event_id=f"queue:{message_id}", event_type="message", message_id=message_id)
        turn, _ = self.store.enqueue_turn(session_id=session["id"], source_message_id=2000, prompt="（Bot 转交：…）")
        self.assertIsNone(self.store.last_word(session["id"]))
        self.store.reserve_turn_input(turn_id=turn["id"], source_message_id=2001, text="继续")
        self.store.reserve_turn_input(turn_id=turn["id"], source_message_id=2002, text="（Bot 转交：…）")
        self.assertEqual(self.store.last_word(session["id"]), 2001)
        self.store.enqueue_turn(session_id=session["id"], source_message_id=2004, prompt="（Bot 转交：…）")
        self.assertEqual(self.store.last_word(session["id"]), 2001)
        self.store.enqueue_turn(session_id=session["id"], source_message_id=2003, prompt="去留言板看看")
        self.assertEqual(self.store.last_word(session["id"]), 2003)
        self.assertIsNone(self.store.last_word("another"))

    def test_listener_cursor_tracks_queue_and_highest_message(self) -> None:
        self.assertIsNone(self.state_cursor()["queue_id"])
        self.store.record_seen_message(50)
        self.store.record_seen_message(40)
        self.store.save_queue_cursor(queue_id="1700:3", last_event_id=12)
        cursor = self.state_cursor()
        self.assertEqual(cursor["last_message_id"], 50)
        self.assertEqual(cursor["queue_id"], "1700:3")
        self.assertEqual(cursor["last_event_id"], 12)

        self.store.save_queue_cursor(queue_id=None, last_event_id=None)
        cursor = self.state_cursor()
        self.assertIsNone(cursor["queue_id"])
        self.assertEqual(cursor["last_message_id"], 50)

    def state_cursor(self) -> dict:
        return self.store.load_cursor()

    def test_keepalive_streak_counts_ticks_since_the_last_real_turn(self) -> None:
        tick = "保温 tick"
        session = self.store.create_session(
            owner_user_id=8, stream_id=4, topic="streak", created_by_message_id=9101, backend="claude", cwd="/tmp"
        )
        sid = session["id"]
        def turn(mid, prompt, status="done", model="m", cost=0.1, written=None):
            t, _ = self.store.enqueue_turn(
                session_id=sid, source_message_id=mid, prompt=prompt, kind="tick" if prompt == tick else "task"
            )
            self.store.claim_next_turn(8); self.store.finish_turn(t["id"], status, final_text="x", error=None)
            self.store.update_turn(t["id"], actual_model=model, cost_usd=cost, cache_write_tokens=written)
            return t
        turn(9102, tick, written=500); turn(9103, tick)
        spoke = turn(9104, "real question", written=9000)
        turn(9105, tick, cost=0.2, written=62); turn(9106, tick, model=None, cost=0.0)
        last = turn(9107, tick, cost=0.3)
        count, spent, since, until, written, unknown = self.store.keepalive_streak(sid)
        self.assertEqual((count, round(spent, 2)), (2, 0.5))
        self.assertEqual((written, unknown), (62, 1))
        self.assertEqual(since, self.store.get_turn(spoke["id"])["finished_at"])
        self.assertEqual(until, self.store.get_turn(last["id"])["finished_at"])
        self.assertEqual(self.store.keepalive_totals(sid)[0], 4)
        cancelled, _ = self.store.enqueue_turn(session_id=sid, source_message_id=9110, prompt="never ran")
        self.store.cancel_queued_turn(cancelled["id"])
        self.assertEqual(self.store.keepalive_streak(sid)[:3], (2, 0.5, since))
        turn(9108, "again", status="failed")
        self.assertEqual(self.store.keepalive_streak(sid)[0], 0)

    def test_last_cost_total_reads_the_previous_turn_of_the_same_session(self) -> None:
        session = self.store.create_session(
            owner_user_id=8, stream_id=4, topic="cost", created_by_message_id=9001, backend="claude", cwd="/tmp"
        )
        first, _ = self.store.enqueue_turn(session_id=session["id"], source_message_id=9002, prompt="a")
        second, _ = self.store.enqueue_turn(session_id=session["id"], source_message_id=9003, prompt="b")
        self.assertIsNone(self.store.last_cost_total(session["id"], before_turn=first["id"]))
        self.store.update_turn(first["id"], cost_usd=0.5, cost_total_usd=0.5)
        self.assertEqual(self.store.last_cost_total(session["id"], before_turn=second["id"]), 0.5)
        self.assertIsNone(self.store.last_cost_total(session["id"], before_turn=first["id"]))

    def test_schema_v1_migration_backfills_bindings(self) -> None:
        path = Path(self.temporary.name) / "v1.sqlite3"
        with sqlite3.connect(path) as connection:
            connection.executescript(
                """
                CREATE TABLE sessions (
                    id TEXT PRIMARY KEY,
                    owner_user_id INTEGER NOT NULL,
                    stream_id INTEGER NOT NULL,
                    current_topic TEXT NOT NULL,
                    created_by_message_id INTEGER NOT NULL,
                    backend TEXT NOT NULL,
                    cwd TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                INSERT INTO sessions VALUES (
                    'legacy', 101, 202, 'Legacy Topic', 1001, 'claude', '/tmp',
                    '2026-09-06T00:00:00+00:00',
                    '2026-09-06T00:00:00+00:00'
                );
                CREATE TABLE turns (
                    queue_order INTEGER PRIMARY KEY AUTOINCREMENT,
                    id TEXT NOT NULL UNIQUE,
                    session_id TEXT NOT NULL REFERENCES sessions(id),
                    source_message_id INTEGER NOT NULL UNIQUE,
                    prompt TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    queued_at TEXT NOT NULL
                );
                PRAGMA user_version = 1;
                """
            )

        migrated = StateStore(path)
        migrated.initialize()

        self.assertEqual(
            migrated.resolve_session(stream_id=202, topic="legacy topic")["id"],
            "legacy",
        )
        self.assertEqual(
            migrated.resolve_session(
                stream_id=999, topic="ignored", message_id=1001
            )["id"],
            "legacy",
        )

    def test_schema_v6_migration_reaches_current_version(self) -> None:
        path = Path(self.temporary.name) / "v6.sqlite3"
        fresh = StateStore(path)
        fresh.initialize()
        with sqlite3.connect(path) as connection:
            connection.executescript(
                """
                ALTER TABLE turns DROP COLUMN native_turn_id;
                ALTER TABLE attachments DROP COLUMN remote_path;
                ALTER TABLE attachments DROP COLUMN status;
                ALTER TABLE attachments DROP COLUMN error;
                ALTER TABLE sessions DROP COLUMN last_effort;
                ALTER TABLE sessions DROP COLUMN effort_override;
                ALTER TABLE sessions DROP COLUMN context_used;
                ALTER TABLE sessions DROP COLUMN context_window;
                ALTER TABLE sessions DROP COLUMN context_at;
                DROP TABLE usage_windows;
                PRAGMA user_version = 6;
                """
            )
        migrated = StateStore(path)
        migrated.initialize()
        with sqlite3.connect(path) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], StateStore.SCHEMA_VERSION)
            columns = {row[1] for row in connection.execute("PRAGMA table_info(attachments)")}
            turn_columns = {row[1] for row in connection.execute("PRAGMA table_info(turns)")}
        self.assertTrue({"remote_path", "status", "error"} <= columns)
        self.assertIn("native_turn_id", turn_columns)
        migrated.record_usage(model="claude-haiku-4-5-20251001", windows={
            "five_hour": {"utilization": 0.15, "resetsAt": 1788738000},
            "seven_day": {"utilization": 0.14, "resetsAt": 1788976800},
            "junk": {"utilization": "n/a"},
        })
        rows = migrated.usage_windows()
        self.assertEqual([(r["name"], r["utilization"], r["resets_at"]) for r in rows],
                         [("five_hour", 0.15, 1788738000), ("seven_day", 0.14, 1788976800)])
        migrated.record_usage(model="claude-opus-5", windows={"five_hour": {"utilization": 0.2}})
        self.assertEqual([(r["name"], r["utilization"], r["model"]) for r in migrated.usage_windows()][0],
                         ("five_hour", 0.2, "claude-opus-5"))
        session = migrated.create_session(
            owner_user_id=8, stream_id=4, topic="t", created_by_message_id=1, backend="claude", cwd="/tmp"
        )
        row = migrated.add_attachment(
            session_id=session["id"], message_id=5, original_name="a", local_path="/x/a", remote_path="/user_uploads/2/a"
        )
        self.assertEqual(row["status"], "pending")
        marked = migrated.mark_attachment(row["id"], status="ready", size_bytes=3)
        self.assertEqual((marked["status"], marked["size_bytes"], marked["error"]), ("ready", 3, None))
        self.assertEqual(migrated.consume_attachments(session["id"], "turn1")[0]["id"], row["id"])
        self.assertEqual(migrated.pending_attachments(session["id"]), [])


class ConnectionLifetimeTests(unittest.TestCase):
    def test_a_connection_is_closed_when_its_with_block_ends(self) -> None:
        import gc, os
        with tempfile.TemporaryDirectory() as folder:
            store = StateStore(Path(folder) / "state.sqlite3")
            store.initialize()
            with store.connect() as connection:
                connection.execute("SELECT 1").fetchone()
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute("SELECT 1")
            with store.transaction() as connection:
                connection.execute("SELECT 1").fetchone()
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute("SELECT 1")
            if not Path("/proc/self/fd").is_dir():
                return

            def handles() -> int:
                count = 0
                for name in os.listdir("/proc/self/fd"):
                    try:
                        count += os.readlink(f"/proc/self/fd/{name}").startswith(folder)
                    except OSError:
                        continue
                return count

            gc.disable()
            try:
                before = handles()
                for _ in range(150):
                    store.list_turns("nothing")
                self.assertEqual(handles(), before)
            finally:
                gc.enable()


class KeepaliveMigrationTests(unittest.TestCase):
    def test_a_new_default_does_not_reach_back_into_existing_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.sqlite3"
            StateStore(path).initialize()
            with sqlite3.connect(path) as connection:
                connection.executescript(
                    """
                    UPDATE sessions SET keepalive_on = 0;
                    ALTER TABLE sessions DROP COLUMN keepalive_on;
                    ALTER TABLE sessions ADD COLUMN keepalive_off INTEGER NOT NULL DEFAULT 0;
                    PRAGMA user_version = 14;
                    """
                )
            store = StateStore(path)
            was_on = store.create_session(
                owner_user_id=8, stream_id=4, topic="一直开着的", created_by_message_id=901,
                backend="claude", cwd=temporary,
            )["id"]
            was_off = store.create_session(
                owner_user_id=8, stream_id=4, topic="用户关掉的", created_by_message_id=902,
                backend="claude", cwd=temporary,
            )["id"]
            with sqlite3.connect(path) as connection:
                connection.execute(
                    "UPDATE sessions SET keepalive_off = 1 WHERE id = ?", (was_off,)
                )
            store.initialize()
            self.assertEqual(store.get_session(was_on)["keepalive_on"], 1)
            self.assertEqual(store.get_session(was_off)["keepalive_on"], 0)
            fresh = store.create_session(
                owner_user_id=8, stream_id=4, topic="迁移之后新建的", created_by_message_id=903,
                backend="claude", cwd=temporary,
            )
            self.assertEqual(fresh["keepalive_on"], 0)


class CompactionCountTests(unittest.TestCase):
    def test_counts_are_per_trigger_and_re_reading_adds_nothing(self) -> None:
        from coding_wand.native_sync import Compaction

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.sqlite3"
            store = StateStore(path)
            store.initialize()
            rows = [
                Compaction("u1", "manual", 500_000, 5_000, "2026-09-12T04:12:12.832Z"),
                Compaction("u2", "auto", 167_645, 6_506, "2026-09-13T10:00:00.000Z"),
            ]
            self.assertEqual(store.record_compactions("s1", rows), 2)
            self.assertEqual(store.record_compactions("s1", rows), 0)
            self.assertEqual(store.record_compactions("s1", [Compaction("u3", "auto", None, None, "")]), 1)
            counts = store.compaction_counts("s1")
            self.assertEqual((counts["manual"], counts["auto"]), (1, 2))
            self.assertEqual(counts["last_at"], "2026-09-13T10:00:00.000Z")
            self.assertEqual(store.compaction_counts("other"), {"last_at": None})

    def test_a_v10_database_gains_the_table(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.sqlite3"
            StateStore(path).initialize()
            with sqlite3.connect(path) as connection:
                connection.executescript("DROP TABLE compactions; PRAGMA user_version = 10;")
            store = StateStore(path)
            store.initialize()
            with sqlite3.connect(path) as connection:
                self.assertEqual(
                    connection.execute("PRAGMA user_version").fetchone()[0], StateStore.SCHEMA_VERSION
                )
            self.assertEqual(store.compaction_counts("s1"), {"last_at": None})


class UsagePerAccountTests(unittest.TestCase):
    def test_windows_are_kept_per_account_and_v9_rows_are_relabelled(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.sqlite3"
            StateStore(path).initialize()
            with sqlite3.connect(path) as connection:
                connection.executescript(
                    """
                    DROP TABLE usage_windows;
                    CREATE TABLE usage_windows (
                        name TEXT PRIMARY KEY, utilization REAL NOT NULL, resets_at INTEGER,
                        model TEXT, observed_at TEXT NOT NULL
                    );
                    INSERT INTO usage_windows VALUES ('five_hour', 0.5, 1, 'claude-opus-5', 't1');
                    INSERT INTO usage_windows VALUES ('codex_5h', 0.1, 2, 'codex', 't1');
                    PRAGMA user_version = 9;
                    """
                )
            store = StateStore(path)
            store.initialize()
            self.assertEqual(
                [(r["account"], r["name"], r["utilization"]) for r in store.usage_windows()],
                [("codex", "codex_5h", 0.1), ("login", "five_hour", 0.5)],
            )
            store.record_usage(model="claude-fable-5-1", windows={"five_hour": {"utilization": 0.9}}, account="b")
            store.record_usage(model="claude-opus-5", windows={"five_hour": {"utilization": 0.6}})
            self.assertEqual(
                [(r["account"], r["name"], r["utilization"]) for r in store.usage_windows()],
                [("b", "five_hour", 0.9), ("codex", "codex_5h", 0.1), ("login", "five_hour", 0.6)],
            )


class ContextLimitMigrationTests(unittest.TestCase):

    def test_v26_sessions_gain_the_line(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.sqlite3"
            store = StateStore(path)
            store.initialize()
            session = store.create_session(
                owner_user_id=8, stream_id=4, topic="老会话", created_by_message_id=901,
                backend="antigravity", cwd=temporary,
            )
            store.update_session(session["id"], context_used=1234, context_window=1_048_576)
            with sqlite3.connect(path) as connection:
                connection.executescript("ALTER TABLE sessions DROP COLUMN context_limit; PRAGMA user_version = 26;")
            migrated = StateStore(path)
            migrated.initialize()
            with sqlite3.connect(path) as connection:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], StateStore.SCHEMA_VERSION)
            old = migrated.get_session(session["id"])
            self.assertEqual((old["context_used"], old["context_window"], old["context_limit"]), (1234, 1_048_576, None))
            migrated.update_session(session["id"], context_limit=512_000)
            self.assertEqual(migrated.get_session(session["id"])["context_limit"], 512_000)


class TurnInputTotalMigrationTests(unittest.TestCase):

    def test_v25_turns_gain_the_input_total(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.sqlite3"
            store = StateStore(path)
            store.initialize()
            session = store.create_session(
                owner_user_id=8, stream_id=4, topic="老会话", created_by_message_id=901,
                backend="codex", cwd=temporary,
            )
            turn, _ = store.enqueue_turn(session_id=session["id"], source_message_id=902, prompt="hello")
            store.update_turn(turn["id"], cache_read_tokens=8064)
            with sqlite3.connect(path) as connection:
                connection.executescript("ALTER TABLE turns DROP COLUMN cache_input_tokens; PRAGMA user_version = 25;")
            migrated = StateStore(path)
            migrated.initialize()
            with sqlite3.connect(path) as connection:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], StateStore.SCHEMA_VERSION)
            old = migrated.get_turn(turn["id"])
            self.assertEqual((old["cache_read_tokens"], old["cache_input_tokens"]), (8064, None))
            migrated.update_turn(turn["id"], cache_input_tokens=310_059)
            self.assertEqual(migrated.get_turn(turn["id"])["cache_input_tokens"], 310_059)


class ThirdBackendMigrationTests(unittest.TestCase):

    def test_v24_sessions_table_is_rebuilt_with_rows_and_children_intact(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.sqlite3"
            store = StateStore(path)
            store.initialize()
            session = store.create_session(
                owner_user_id=8, stream_id=4, topic="老会话", created_by_message_id=901,
                backend="claude", cwd=temporary,
            )
            turn, _ = store.enqueue_turn(session_id=session["id"], source_message_id=902, prompt="hello")
            with sqlite3.connect(path) as connection:
                ddl = connection.execute("SELECT sql FROM sqlite_master WHERE name = 'sessions'").fetchone()[0]
                self.assertIn("'claude', 'codex', 'antigravity'", ddl)
                body = ddl.split("(", 1)[1].replace("'claude', 'codex', 'antigravity'", "'claude', 'codex'")
                columns = ", ".join(row[1] for row in connection.execute("PRAGMA table_info(sessions)"))
                connection.executescript(
                    f"CREATE TABLE sessions_v24 ({body};"
                    f"INSERT INTO sessions_v24 ({columns}) SELECT {columns} FROM sessions;"
                    "DROP TABLE sessions; ALTER TABLE sessions_v24 RENAME TO sessions; PRAGMA user_version = 24;"
                )
                with self.assertRaises(sqlite3.IntegrityError):
                    connection.execute(
                        "INSERT INTO sessions (id, owner_user_id, stream_id, current_topic, created_by_message_id,"
                        " backend, cwd, created_at, updated_at) VALUES ('x', 1, 1, 't', 1, 'antigravity', '/', '', '')"
                    )

            migrated = StateStore(path)
            migrated.initialize()
            with sqlite3.connect(path) as connection:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], StateStore.SCHEMA_VERSION)
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                parents = {row[2] for table in ("turns", "topic_bindings", "message_bindings", "attachments")
                           for row in connection.execute(f"PRAGMA foreign_key_list({table})")}
                self.assertEqual(parents, {"sessions"})
            self.assertEqual(migrated.get_session(session["id"]), session)
            self.assertEqual([t["id"] for t in migrated.list_turns(session["id"])], [turn["id"]])
            self.assertEqual(migrated.resolve_session(stream_id=4, topic="老会话")["id"], session["id"])
            for number, backend in enumerate(BACKENDS, start=1):
                with self.subTest(backend=backend):
                    created = migrated.create_session(
                        owner_user_id=8, stream_id=4, topic=f"new {backend}", created_by_message_id=1000 + number,
                        backend=backend, cwd=temporary,
                    )
                    self.assertEqual(created["backend"], backend)
            with self.assertRaises(sqlite3.IntegrityError):
                migrated.create_session(
                    owner_user_id=8, stream_id=4, topic="bogus", created_by_message_id=1999,
                    backend="gemini", cwd=temporary,
                )
            with self.assertRaises(sqlite3.IntegrityError):
                migrated.enqueue_turn(session_id="no-such-session", source_message_id=2000, prompt="x")


if __name__ == "__main__":
    unittest.main()


class NativeCommandsTests(unittest.TestCase):

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "state.sqlite3"
        self.store = StateStore(self.path)
        self.store.initialize()
        self.session = self.store.create_session(
            owner_user_id=8, stream_id=4, topic="命令", created_by_message_id=901, backend="claude", cwd=self.temporary.name,
        )["id"]

    def stamp(self) -> str:
        with sqlite3.connect(self.path) as connection:
            return connection.execute("SELECT updated_at FROM native_commands WHERE session_id = ?", (self.session,)).fetchone()[0]

    def test_a_v27_database_gains_the_table_and_keeps_its_rows(self) -> None:
        turn, _ = self.store.enqueue_turn(session_id=self.session, source_message_id=902, prompt="hello")
        with sqlite3.connect(self.path) as connection:
            connection.executescript("DROP TABLE native_commands; PRAGMA user_version = 27;")
        migrated = StateStore(self.path)
        migrated.initialize()
        with sqlite3.connect(self.path) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], StateStore.SCHEMA_VERSION)
            columns = [row[1] for row in connection.execute("PRAGMA table_info(native_commands)")]
        self.assertEqual(columns, ["session_id", "backend", "commands_json", "updated_at"])
        self.assertEqual(migrated.get_turn(turn["id"])["prompt"], "hello")
        self.assertIsNone(migrated.native_commands(self.session))
        self.assertTrue(migrated.record_native_commands(self.session, "claude", [{"name": "context"}]))
        with sqlite3.connect(self.path) as connection:
            connection.execute("PRAGMA user_version = 27")
        StateStore(self.path).initialize()
        self.assertEqual([c["name"] for c in migrated.native_commands(self.session)["commands"]], ["context"])

    def test_a_list_is_written_only_when_it_differs(self) -> None:
        listed = [{"name": "context", "description": "Show the context", "hint": ""},
                  {"name": "tidy", "description": "Tidy a file", "hint": "<file>"}]
        self.assertIsNone(self.store.native_commands(self.session))
        self.assertTrue(self.store.record_native_commands(self.session, "claude", listed))
        kept = self.store.native_commands(self.session)
        self.assertEqual((kept["backend"], kept["commands"]), ("claude", listed))
        with sqlite3.connect(self.path) as connection:
            connection.execute("UPDATE native_commands SET updated_at = 'then'")
        self.assertFalse(self.store.record_native_commands(self.session, "claude", [dict(item) for item in listed]))
        self.assertEqual(self.stamp(), "then")
        for changed in ([*listed, {"name": "plan"}], listed[::-1], [{**listed[0], "description": "Other"}, listed[1]]):
            with sqlite3.connect(self.path) as connection:
                connection.execute("UPDATE native_commands SET updated_at = 'then'")
            self.assertTrue(self.store.record_native_commands(self.session, "claude", changed), changed)
            self.assertNotEqual(self.stamp(), "then")
        self.assertTrue(self.store.record_native_commands(self.session, "antigravity", self.store.native_commands(self.session)["commands"]))
        self.assertEqual(self.store.native_commands(self.session)["backend"], "antigravity")
        self.assertTrue(self.store.record_native_commands(self.session, "antigravity", []))
        self.assertEqual(self.store.native_commands(self.session)["commands"], [])

    def test_names_alone_keep_what_was_said_of_them_before(self) -> None:
        self.store.record_native_commands(self.session, "claude", [
            {"name": "context", "description": "Show the context", "hint": ""},
            {"name": "tidy", "description": "Tidy a file", "hint": "<file>"}])
        with sqlite3.connect(self.path) as connection:
            connection.execute("UPDATE native_commands SET updated_at = 'then'")
        self.assertFalse(self.store.record_native_commands(self.session, "claude", [{"name": "context"}, {"name": "tidy"}]))
        self.assertEqual(self.stamp(), "then")
        self.assertTrue(self.store.record_native_commands(self.session, "claude", [{"name": "tidy"}, {"name": "plan"}]))
        self.assertEqual(self.store.native_commands(self.session)["commands"], [
            {"name": "tidy", "description": "Tidy a file", "hint": "<file>"}, {"name": "plan", "description": "", "hint": ""}])
        self.assertTrue(self.store.record_native_commands(self.session, "claude", [{"name": ""}, {"description": "x"}, {"name": "ok", "hint": None}]))
        self.assertEqual(self.store.native_commands(self.session)["commands"], [{"name": "ok", "description": "", "hint": ""}])
        with sqlite3.connect(self.path) as connection:
            connection.execute("UPDATE native_commands SET commands_json = '{\"not\": \"a list\"}'")
        self.assertEqual(self.store.native_commands(self.session)["commands"], [])
        self.assertTrue(self.store.record_native_commands(self.session, "claude", [{"name": "context"}]))
