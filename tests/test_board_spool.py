
from __future__ import annotations

import contextlib
import io
import json
import os
import signal
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from coding_wand import board_spool, send_spool
from coding_wand.board_spool import AGAIN, NOTHING


def setUpModule() -> None:
    saved = os.environ.pop("ZCB_LANGUAGE", None)
    if saved is not None:
        unittest.addModuleCleanup(os.environ.__setitem__, "ZCB_LANGUAGE", saved)


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


class Clock:

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class BoardSpoolCase(unittest.TestCase):
    def setUp(self) -> None:
        saved = {name: os.environ.pop(name) for name in (board_spool.SEND_ENV,) if name in os.environ}
        self.addCleanup(os.environ.update, saved)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        self.root = self.tmp / "send"
        self.spool = self.root / "session-1"
        self.seen: list[Any] = []

    def run_main(self, *args: str, stdin: str | None = None, take: float = 20.0, done: float = 20.0) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        fed = io.TextIOWrapper(io.BytesIO(stdin.encode("utf-8")), encoding="utf-8") if stdin is not None else _Terminal()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.dict(os.environ, {board_spool.SEND_ENV: str(self.spool)}), \
                mock.patch.object(board_spool.sys, "stdin", fed):
            code = board_spool.main(list(args), take=take, done=done)
        return code, out.getvalue(), err.getvalue()

    def bot(self, *answers: tuple[Any, ...]) -> threading.Thread:
        left = list(answers)

        def work() -> None:
            deadline = time.monotonic() + 30
            while left and time.monotonic() < deadline:
                for request in board_spool.requests(self.root):
                    claimed = board_spool.take(request)
                    if claimed is not None:
                        self.seen.append(claimed[1])
                        board_spool.answer(claimed[0], *left.pop(0))
                time.sleep(0.02)
        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 35)
        return thread


class CommandTests(BoardSpoolCase):
    def test_the_spool_is_the_one_agent_send_is_given(self) -> None:
        self.assertEqual(board_spool.SEND_ENV, send_spool.SEND_ENV)

    def test_each_verb_asks_its_own_and_prints_the_bots_words_with_nothing_left_behind(self) -> None:
        for args, stdin, expected in (
            (("list",), None, {"verb": "list"}),
            (("read", "接口 讨论"), None, {"verb": "read", "board": "接口 讨论"}),
            (("last", "接口 讨论"), None, {"verb": "last", "board": "接口 讨论", "number": None}),
            (("last", "接口 讨论", "5"), None, {"verb": "last", "board": "接口 讨论", "number": 5}),
            (("post", "接口 讨论", "--to", "前端", "字段", "改名了"), None, {"verb": "post", "board": "接口 讨论", "to": ["前端"], "text": "字段 改名了"}),
            (("post", "接口 讨论", "--to", "前端", "--to=数据 迁移", "改名了"), None,
             {"verb": "post", "board": "接口 讨论", "to": ["前端", "数据 迁移"], "text": "改名了"}),
            (("post", "--to", "all", "接口 讨论", "改名了"), None, {"verb": "post", "board": "接口 讨论", "to": ["all"], "text": "改名了"}),
            (("post", "接口 讨论", "改名了"), None, {"verb": "post", "board": "接口 讨论", "to": [], "text": "改名了"}),
            (("post", "接口 讨论", "改名了", "--to", "前端"), None, {"verb": "post", "board": "接口 讨论", "to": [], "text": "改名了 --to 前端"}),
            (("post", "接口 讨论", "--to", "前端", "用", "--to", "all"), None, {"verb": "post", "board": "接口 讨论", "to": [], "text": "用 --to all"}),
            (("post", "接口 讨论", "--to", "前端", "改名了", "--to=后端"), None, {"verb": "post", "board": "接口 讨论", "to": [], "text": "改名了 --to=后端"}),
            (("post", "接口 讨论", "--to", "前端", "用 --to all 发"), None, {"verb": "post", "board": "接口 讨论", "to": ["前端"], "text": "用 --to all 发"}),
            (("post", "接口 讨论", "--to", "前端"), "第一行\n`rm -rf` 不要跑\n$HOME 原样\n",
             {"verb": "post", "board": "接口 讨论", "to": ["前端"], "text": "第一行\n`rm -rf` 不要跑\n$HOME 原样"}),
            (("post", "接口 讨论", "--to", "all", "-"), "\ufeff一\r\n二\r\n", {"verb": "post", "board": "接口 讨论", "to": ["all"], "text": "一\n二"}),
        ):
            with self.subTest(args=args):
                self.seen.clear()
                self.bot((True, "好的\n", ""))
                self.assertEqual(self.run_main(*args, stdin=stdin), (0, "好的\n", ""))
                (said,) = self.seen
                self.assertIsInstance(said.pop("created"), float)
                self.assertEqual(said, expected)
                self.assertEqual(list(self.spool.iterdir()), [])

    def test_a_refusal_is_said_on_standard_error_and_the_command_fails(self) -> None:
        self.bot((False, "没有叫「接囗」的留言板", ""))
        self.assertEqual(self.run_main("post", "接囗", "你好"), (1, "", "没有叫「接囗」的留言板\n"))

    def test_the_usage_is_the_bots_and_arguments_that_ask_nothing_show_it(self) -> None:
        for args, code in (((), 2), (("--help",), 0), (("-h",), 0), (("post", "--help"), 0), (("list", "x"), 2), (("read",), 2),
                           (("read", "a", "b"), 2), (("wait", "a", "soon"), 2), (("wait", "a", "-5"), 2), (("last", "a", "1", "2"), 2),
                           (("post",), 2), (("post", "a"), 2), (("post", "a", "--to"), 2), (("post", "--to", "a"), 2), (("post", "a", "--to", "b"), 2), (("new", "a"), 2)):
            with self.subTest(args=args):
                self.seen.clear()
                self.bot((True, "用法：…", ""))
                self.assertEqual(self.run_main(*args), (code, "用法：…\n", ""))
                self.assertEqual(self.seen[0]["verb"], "help")

    def test_no_more_is_sent_than_the_bot_needs_to_refuse_it(self) -> None:
        self.bot((False, "太长", ""))
        self.assertEqual(self.run_main("post", "a", stdin="字" * 100_000)[0], 1)
        self.assertEqual(len(self.seen[0]["text"]), 2 * board_spool.MAX_CHARS + 1)

    def test_outside_a_task_and_with_a_bot_that_does_not_answer_it_says_so(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(board_spool.main(["list"]), 2)
        self.assertIn("只能在 Bot 跑的任务里用", err.getvalue())
        self.assertNotIn("only in a task", err.getvalue())
        code, out_text, err_text = self.run_main("post", "a", "你好", take=0.3)
        self.assertEqual((code, out_text), (1, ""))
        self.assertIn("什么都没做", err_text)
        self.assertNotIn("nothing was done", err_text)
        self.assertEqual(list(self.spool.iterdir()), [])

        def take_only() -> None:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and not [board_spool.take(path) for path in board_spool.requests(self.root)]:
                time.sleep(0.02)
        thread = threading.Thread(target=take_only, daemon=True)
        thread.start()
        code, _, err_text = self.run_main("post", "a", "你好", take=0.5, done=0.3)
        thread.join(25)
        self.assertEqual(code, 1)
        self.assertIn("发没发出去不确定", err_text)
        self.assertEqual(list(self.spool.iterdir()), [])


class WaitTests(BoardSpoolCase):
    def waiting(self, *answers: tuple[Any, ...], seconds: float = 90) -> tuple[tuple[bool, str], list[dict], Clock]:
        clock, asked, left = Clock(), [], list(answers)

        def put(request: dict) -> tuple[bool, str, str]:
            asked.append(request)
            done, text, state, *turn = left.pop(0) if len(left) > 1 else left[0]
            return done, text, state, turn[0] if turn else ""
        return board_spool.wait(put, "接口", seconds, clock=clock, sleep=clock.sleep), asked, clock

    def test_it_asks_every_five_seconds_until_something_is_new(self) -> None:
        said, asked, clock = self.waiting((True, "没有", NOTHING), (True, "没有", NOTHING), (True, "来了一条", ""))
        self.assertEqual(said, (True, "来了一条"))
        self.assertEqual(clock.slept, [5.0, 5.0])
        self.assertEqual([request["waited"] for request in asked], [0, 5, 10])
        self.assertEqual({(request["verb"], request["board"]) for request in asked}, {("read", "接口")})

    def test_each_ask_names_the_turn_the_first_was_answered_in(self) -> None:
        _, asked, _ = self.waiting((False, "没有接收", AGAIN), (True, "没有", NOTHING, "t1"), (True, "没有", NOTHING, "t2"), (True, "来了一条", ""))
        self.assertEqual([request["turn"] for request in asked], ["", "", "t1", "t1"])

    def test_when_the_time_is_up_it_ends_with_the_bots_last_words(self) -> None:
        said, asked, clock = self.waiting((True, "没有", NOTHING), seconds=12)
        self.assertEqual(said, (True, "没有"))
        self.assertEqual(clock.slept, [5.0, 5.0, 2.0])
        self.assertEqual(asked[-1]["waited"], 12)
        self.assertEqual(len(self.waiting((True, "没有", NOTHING), seconds=0)[1]), 1)

    def test_every_ask_but_the_last_says_that_another_follows(self) -> None:
        _, asked, _ = self.waiting((True, "没有", NOTHING), seconds=12)
        self.assertEqual([request["waits"] for request in asked], [True, True, True, False])
        for state, asks in ((NOTHING, [True, False]), (AGAIN, [True])):
            clock, asked = Clock(), []

            def put(request: dict) -> tuple[bool, str, str, str]:
                asked.append(request["waits"])
                clock.now += 7
                return True, "没有", state, ""
            self.assertEqual(board_spool.wait(put, "接口", 5, clock=clock, sleep=clock.sleep), (True, "没有"))
            self.assertEqual(asked, asks)

    def test_a_refusal_ends_it_and_a_failed_line_does_not(self) -> None:
        said, asked, _ = self.waiting((True, "没有", NOTHING), (False, "任务已经结束", ""), (True, "来了一条", ""))
        self.assertEqual((said, len(asked)), ((False, "任务已经结束"), 2))
        said, asked, _ = self.waiting((False, "线路断了", AGAIN), (True, "来了一条", ""))
        self.assertEqual((said, len(asked)), ((True, "来了一条"), 2))
        self.assertEqual(self.waiting((False, "线路断了", AGAIN), seconds=5)[0], (False, "线路断了"))

    def test_how_long_the_command_waits(self) -> None:
        for args, seconds in ((("wait", "a"), 90), (("wait", "a", "300"), 300), (("wait", "a", "3600"), 540)):
            with self.subTest(args=args), mock.patch.object(board_spool, "wait", return_value=(True, "没有")) as waited:
                self.assertEqual(self.run_main(*args), (0, "没有\n", ""))
                self.assertEqual(waited.call_args.args[1:], ("a", seconds))

    def test_a_command_stopped_in_the_middle_takes_its_request_along(self) -> None:
        wrapper = board_spool.install(self.tmp / "bin")
        for after_taking in (False, True):
            with self.subTest(after_taking=after_taking):
                process = subprocess.Popen([str(wrapper), "wait", "接口"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                           env={**os.environ, board_spool.SEND_ENV: str(self.spool)})
                self.addCleanup(lambda started=process: (started.kill(), started.communicate()))
                deadline = time.monotonic() + 30
                while not (waiting := board_spool.requests(self.root)):
                    self.assertLess(time.monotonic(), deadline, process.poll())
                    time.sleep(0.02)
                taken = board_spool.take(waiting[0]) if after_taking else None
                process.send_signal(signal.SIGTERM)
                self.assertEqual(process.wait(30), 143)
                self.assertEqual(list(self.spool.iterdir()), [])
                if taken is not None:
                    self.assertFalse(board_spool.answer(taken[0], True, "来了一条"))
                    self.assertEqual(list(self.spool.iterdir()), [])


class BotSideTests(BoardSpoolCase):
    def test_only_a_plain_file_of_a_sane_size_that_is_a_json_object_is_read(self) -> None:
        self.spool.mkdir(parents=True)
        secret = self.tmp / "secret.json"
        secret.write_text(json.dumps({"verb": "list"}))

        def claim(name: str) -> tuple[Path, Any] | None:
            (request,) = [path for path in board_spool.requests(self.root) if path.stem == name]
            return board_spool.take(request)

        (self.spool / f"link{board_spool.ASK}").symlink_to(secret)
        self.assertIsNone(claim("link")[1])
        os.mkfifo(self.spool / f"fifo{board_spool.ASK}")
        self.assertIsNone(claim("fifo")[1])
        (self.spool / f"big{board_spool.ASK}").write_text(json.dumps({"text": "x" * board_spool.MAX_BYTES}))
        self.assertIsNone(claim("big")[1])
        for name, content in (("list", "[1]"), ("broken", "{no"), ("bytes", "\xff\xfe")):
            (self.spool / f"{name}{board_spool.ASK}").write_bytes(content.encode("latin-1"))
            self.assertIsNone(claim(name)[1], name)

    def test_the_answer_goes_through_no_name_the_asker_chose(self) -> None:
        self.spool.mkdir(parents=True)
        victim = self.tmp / "victim.txt"
        victim.write_text("原样")
        (self.spool / f"a{board_spool.ASK}").write_text("{}")
        taken, _ = board_spool.take(self.spool / f"a{board_spool.ASK}")
        (self.spool / f"a{board_spool.ANSWER}").symlink_to(victim)
        self.assertTrue(board_spool.answer(taken, True, "好", NOTHING))
        self.assertEqual(victim.read_text(), "原样")
        self.assertEqual(json.loads((self.spool / f"a{board_spool.ANSWER}").read_text()), {"ok": True, "text": "好", "state": NOTHING, "turn": ""})
        self.assertFalse(board_spool.was_read(taken, 0.1))
        (self.spool / f"a{board_spool.ANSWER}").unlink()
        self.assertTrue(board_spool.was_read(taken, 0.1))

    def test_what_a_killed_asker_left_is_swept(self) -> None:
        self.spool.mkdir(parents=True)
        for suffix in (board_spool.ASK, board_spool.TAKEN, board_spool.ANSWER, board_spool.PARTIAL):
            (self.spool / f"old{suffix}").write_text("{}")
        (self.spool / "other.tell").write_text("{}")
        self.assertEqual(board_spool.sweep(self.root), 0)
        self.assertEqual(board_spool.sweep(self.root, now=time.time() + board_spool.STALE_SECONDS + 5), 4)
        self.assertEqual([path.name for path in self.spool.iterdir()], ["other.tell"])


if __name__ == "__main__":
    unittest.main()
