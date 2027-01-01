
from __future__ import annotations

import time
import unittest

import test_executor
from test_listener import BOT, STREAM, message_event
from coding_wand.i18n_en import EN
from coding_wand.ingress import Ignored, Reply

BACKENDS = ("claude", "codex", "antigravity")
STRANGER = 12
PATIENCE = 90.0


class TurnClockTests(unittest.TestCase):
    sends, session = test_executor.ExecutorTests.sends, test_executor.ExecutorTests.session

    def setUp(self) -> None:
        test_executor.ExecutorTests.setUp(self)
        self.ingress.person_wrote = self.executor.person_wrote
        self.addCleanup(self.end_turns)

    def running(self) -> list[tuple[str, str]]:
        sessions = [(name, self.state.resolve_session(stream_id=STREAM, topic=name)) for name in BACKENDS]
        turns = [(name, self.state.get_running_turn(session["id"])) for name, session in sessions if session is not None]
        return [(name, str(turn["id"])) for name, turn in turns if turn is not None]

    def end_turns(self) -> None:
        for backend, turn_id in self.running():
            self.executor.runners[backend].stop(turn_id)
        self.executor.wait_idle(PATIENCE)

    def say(self, content: str, *, topic: str, sender: int = test_executor.USER, message_id: int | None = None,
            act: bool = True) -> tuple:
        self.event_id += 1
        if message_id is None:
            self.message_id += 1
            message_id = self.message_id
        actions = self.ingress.handle(self.decoder.decode(
            message_event(self.event_id, message_id, content, sender=sender, topic=topic)))
        for action in actions if act else ():
            self.handler(action)
        return actions

    def start(self, *backends: str, limit: float) -> dict[str, tuple[str, object]]:
        for backend in backends:
            runner = self.executor.runners[backend]
            runner.total_timeout, runner.idle_timeout = limit, 300.0
            self.say(f"/new {backend} proj", topic=backend)
            self.say("sleep 200", topic=backend)
        self.executor.run_once()
        started = {}
        deadline = time.monotonic() + PATIENCE
        for backend in backends:
            turn_id = None
            while turn_id is None:
                turn = self.state.get_running_turn(self.session_in(backend)["id"])
                if turn is not None and str(turn["id"]) in self.executor.runners[backend]._clocks._clocks:
                    turn_id = str(turn["id"])
                    break
                self.assertLess(time.monotonic(), deadline, (backend, self.state.list_turns(self.session_in(backend)["id"])))
                time.sleep(0.02)
            started[backend] = (turn_id, self.executor.runners[backend]._clocks._clocks[turn_id])
        return started

    def session_in(self, topic: str) -> dict:
        session = self.state.resolve_session(stream_id=STREAM, topic=topic)
        assert session is not None, topic
        return session

    def ended_at(self, turn_id: str) -> float:
        deadline = time.monotonic() + PATIENCE
        while (turn := self.state.get_turn(turn_id))["status"] == "running":
            self.assertLess(time.monotonic(), deadline, turn)
            time.sleep(0.02)
        self.assertEqual(turn["status"], "failed", turn)
        self.assertTrue(turn["error"].startswith("这一轮跑满了单轮"), turn["error"])
        self.assertIn("就从最后一条重新算起", turn["error"])
        return time.monotonic()

    def test_without_a_persons_message_a_turn_ends_at_its_limit_whatever_else_arrives(self) -> None:
        turns = self.start(*BACKENDS, limit=8.0)
        ends = {backend: clock.ends for backend, (_, clock) in turns.items()}
        for backend in BACKENDS:
            session = self.session_in(backend)
            self.assertIsInstance(self.say("还在吗", topic=backend, sender=STRANGER)[0], Ignored)
            self.assertIsInstance(self.say("📬 **回答**", topic=backend, sender=BOT)[0], Ignored)
            for number, route in enumerate((self.ingress.told, self.ingress.worker_message)):
                self.message_id += 1
                for action in route(session, message_id=self.message_id, text=f"〔来自另一个会话〕第 {number} 句"):
                    self.handler(action)
            self.state.enqueue_turn(session_id=session["id"], source_message_id=-self.message_id, prompt="保温 tick", kind="tick")
        self.executor.run_once()
        for backend, (turn_id, clock) in turns.items():
            with self.subTest(backend=backend):
                self.assertGreaterEqual(self.ended_at(turn_id), ends[backend])
                self.assertEqual(clock.ends, ends[backend])
                self.assertEqual(self.executor.runners[backend]._clocks._clocks.get(turn_id), None)

    def test_a_persons_message_shortly_before_the_limit_gives_the_turn_the_whole_limit_again(self) -> None:
        turns = self.start(*BACKENDS, limit=12.0)
        first = {backend: clock.ends for backend, (_, clock) in turns.items()}
        time.sleep(max(0.0, min(first.values()) - time.monotonic() - 6.0))
        said = {}
        for backend in BACKENDS:
            said[backend] = time.monotonic()
            self.assertIsInstance(self.say("/status", topic=backend)[0], Reply)
        for backend, (turn_id, clock) in turns.items():
            with self.subTest(backend=backend):
                self.assertGreaterEqual(clock.ends, said[backend] + 12.0)
                self.assertGreater(clock.ends, first[backend])
                self.assertGreaterEqual(self.ended_at(turn_id), said[backend] + 12.0)

    def test_every_kind_of_message_counts_and_only_for_the_turn_of_its_own_conversation(self) -> None:
        turns = self.start("claude", "codex", limit=600.0)
        (_, clock), (_, other) = turns["claude"], turns["codex"]
        untouched = other.ends
        for text in ("顺便看一下日志", "允许", "2", "/status", "/usage", "/queue", "/model", "/btw 为什么这么慢", "/tell ok 7",
                     "/nosuch", "[a.png](/user_uploads/1/ab/a.png)"):
            with self.subTest(text=text):
                clock.ends = before = clock.ends - 60.0
                self.say(text, topic="claude", act=False)
                self.assertGreater(clock.ends, before + 30.0)
        clock.ends = before = clock.ends - 60.0
        self.assertIsInstance(self.say("顺便看一下日志", topic="claude", message_id=self.message_id, act=False)[0], Ignored)
        self.assertEqual((clock.ends, other.ends), (before, untouched))

    def test_a_turn_without_a_clock_takes_the_call_and_a_failing_call_loses_no_message(self) -> None:
        self.executor._run_turn = lambda turn: None
        for backend in BACKENDS:
            with self.subTest(backend=backend):
                self.say(f"/new {backend} proj", topic=backend)
                self.executor.person_wrote(self.session_in(backend))
                self.say("做点事", topic=backend)
                self.executor.run_once()
                self.assertIsNotNone(self.state.get_running_turn(self.session_in(backend)["id"]))
                self.assertIsInstance(self.say("/status", topic=backend)[0], Reply)
        self.ingress.person_wrote = lambda session: 1 / 0
        with self.assertLogs("coding_wand.ingress", "ERROR"):
            self.assertIsInstance(self.say("/status", topic="claude")[0], Reply)
        for _, turn_id in self.running():
            self.state.finish_turn(turn_id, "interrupted")

    def test_the_sentence_says_in_both_languages_what_the_time_counts_from(self) -> None:
        (chinese,) = [text for text in EN if text.startswith("这一轮跑满了单轮")]
        self.assertIn("时间从这一轮开始算，中途你在本话题发过消息，就从最后一条重新算起", chinese)
        self.assertIn("counted from the start of the turn or from your last message in this topic, whichever came later",
                      EN[chinese])


if __name__ == "__main__":
    unittest.main()
