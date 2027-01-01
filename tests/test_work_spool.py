
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

from coding_wand import work_spool


def setUpModule() -> None:
    saved = os.environ.pop("ZCB_LANGUAGE", None)
    if saved is not None:
        unittest.addModuleCleanup(os.environ.__setitem__, "ZCB_LANGUAGE", saved)


def run(args: list[str], spool: Path | None, **more) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    previous = os.environ.get(work_spool.SEND_ENV)
    if spool is None:
        os.environ.pop(work_spool.SEND_ENV, None)
    else:
        os.environ[work_spool.SEND_ENV] = str(spool)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = work_spool.main(args, **more)
    finally:
        if previous is None:
            os.environ.pop(work_spool.SEND_ENV, None)
        else:
            os.environ[work_spool.SEND_ENV] = previous
    return code, out.getvalue(), err.getvalue()


class ParseTests(unittest.TestCase):
    def test_start_takes_a_brief_and_the_five_options_and_nothing_else(self) -> None:
        request, why = work_spool.parse(["start", "/w/brief.md", "--name", "审查 · w1", "--cwd", "/w", "--model", "opus",
                                         "--effort", "high", "--report", "/w/report.md"])
        self.assertEqual(why, "")
        self.assertEqual(request, {"verb": "start", "brief": "/w/brief.md", "name": "审查 · w1", "cwd": "/w",
                                   "model": "opus", "effort": "high", "report": "/w/report.md"})
        self.assertEqual(set(request) - {"verb"}, set(work_spool.FIELDS["start"]))
        for bad in (["start"], ["start", "/a", "/b"], ["start", "/a", "--name"], ["start", "/a", "--turns", "3"], ["nonsense"]):
            self.assertEqual(work_spool.parse(bad), (None, work_spool.USAGE), bad)

    def test_a_relative_brief_is_made_absolute_where_the_command_runs(self) -> None:
        request, _ = work_spool.parse(["start", "notes/brief.md"])
        self.assertEqual(request["brief"], os.path.abspath("notes/brief.md"))

    def test_no_option_names_an_account(self) -> None:
        for option in ("--account", "--worker-account", "--claude-account", "--ACCOUNT", "--account=b"):
            for args in (["start", "/w/brief.md", option, "b"], ["start", option, "b", "/w/brief.md"]):
                request, why = work_spool.parse(args)
                self.assertIsNone(request, args)
                self.assertEqual(why, work_spool.NO_ACCOUNT, args)
        self.assertNotIn("account", {name for names in work_spool.FIELDS.values() for name in names})
        with tempfile.TemporaryDirectory() as folder:
            code, out, err = run(["start", "/w/brief.md", "--account", "b"], Path(folder))
            self.assertEqual((code, out), (2, ""))
            self.assertIn("没有选账号的参数", err)
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_send_stop_and_list(self) -> None:
        self.assertEqual(work_spool.parse(["list"]), ({"verb": "list"}, ""))
        self.assertEqual(work_spool.parse(["stop", "3"]), ({"verb": "stop", "number": 3}, ""))
        self.assertEqual(work_spool.parse(["send", "2", "/w/more.md"]), ({"verb": "send", "number": 2, "file": "/w/more.md"}, ""))
        for bad in (["list", "x"], ["stop"], ["stop", "x"], ["stop", "1", "2"], ["send", "1"], ["send", "-1", "/f"]):
            self.assertEqual(work_spool.parse(bad), (None, work_spool.USAGE), bad)

    def test_outside_a_task_it_says_so(self) -> None:
        code, _out, err = run(["list"], None)
        self.assertEqual(code, 2)
        self.assertIn("只能在 Bot 跑的任务里用", err)


class RequestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "spool"
        self.spool = self.root / "session-1"
        self.spool.mkdir(parents=True)

    def bot(self, ok: bool, text: str, seen: list) -> threading.Thread:
        def serve() -> None:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                for request in work_spool.requests(self.root):
                    taken = work_spool.take(request)
                    if taken is not None:
                        seen.append(taken[1])
                        work_spool.answer(taken[0], ok, text)
                        return
                time.sleep(0.02)
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        return thread

    def test_a_request_is_answered_and_nothing_is_left(self) -> None:
        seen: list = []
        thread = self.bot(True, "已派出 worker 1", seen)
        code, out, err = run(["start", "/w/brief.md", "--name", "n"], self.spool)
        thread.join(10)
        self.assertEqual((code, out.strip(), err), (0, "已派出 worker 1", ""))
        self.assertEqual({key: value for key, value in seen[0].items() if key != "created"},
                         {"verb": "start", "brief": "/w/brief.md", "name": "n"})
        self.assertEqual(list(self.spool.iterdir()), [])

    def test_a_refusal_goes_to_stderr_with_status_one(self) -> None:
        thread = self.bot(False, "没有指定账号", [])
        code, out, err = run(["list"], self.spool)
        thread.join(10)
        self.assertEqual((code, out, err.strip()), (1, "", "没有指定账号"))

    def test_nobody_takes_it_the_request_is_withdrawn(self) -> None:
        code, _out, err = run(["list"], self.spool, take=0.2)
        self.assertEqual(code, 1)
        self.assertIn("没有接收，什么都没做", err)
        self.assertEqual(work_spool.requests(self.root), [])

    def test_the_bot_reads_no_link_no_fifo_and_nothing_large(self) -> None:
        secret = Path(self.temporary.name) / "elsewhere.json"
        secret.write_text(json.dumps({"verb": "list"}))
        os.symlink(secret, self.spool / "a.work")
        os.mkfifo(self.spool / "b.work")
        (self.spool / "c.work").write_text(json.dumps({"verb": "list", "pad": "x" * work_spool.MAX_BYTES}))
        (self.spool / "d.work").write_text("[1, 2]")
        for request in work_spool.requests(self.root):
            taken = work_spool.take(request)
            self.assertIsNotNone(taken)
            self.assertIsNone(taken[1], request.name)

    def test_the_answer_is_not_written_through_a_planted_link(self) -> None:
        (self.spool / "a.work").write_text(json.dumps({"verb": "list"}))
        taken, _data = work_spool.take(self.spool / "a.work")
        target = Path(self.temporary.name) / "victim"
        target.write_text("keep")
        os.symlink(target, taken.with_suffix(work_spool.ANSWER))
        self.assertTrue(work_spool.answer(taken, True, "x"))
        self.assertEqual(target.read_text(), "keep")
        self.assertFalse(taken.with_suffix(work_spool.ANSWER).is_symlink())

    def test_sweep_removes_what_was_left_behind_and_keeps_the_statuses(self) -> None:
        for name in ("a.work", "b.work-taken", "c.work-answer", "d.work-tmp"):
            (self.spool / name).write_text("{}")
            os.utime(self.spool / name, (1, 1))
        work_spool.write_status(self.root, "session-1", {"number": 1, "state": "done"})
        os.utime(work_spool.status_path(self.spool, 1), (1, 1))
        self.assertEqual(work_spool.sweep(self.root), 4)
        self.assertEqual([path.name for path in self.spool.iterdir()], ["work-1.status"])

    def test_the_wrapper_runs_this_file(self) -> None:
        wrapper = work_spool.install(Path(self.temporary.name) / "bin")
        self.assertEqual(wrapper.name, "agent-work")
        self.assertIn("work_spool.py", wrapper.read_text())
        self.assertTrue(os.access(wrapper, os.X_OK))


class WaitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "spool"
        self.spool = self.root / "asker"
        self.now = 0.0

    def status(self, number: int, state: str, **more) -> None:
        self.assertTrue(work_spool.write_status(self.root, "asker", {"number": number, "name": f"n · w{number}", "state": state, **more}))

    def wait(self, args: list[str], *, then=None) -> tuple[int, str, str]:
        ticks = [0]

        def sleep(_seconds: float) -> None:
            ticks[0] += 1
            self.now += 1.0
            if then is not None:
                then(ticks[0])
            self.assertLess(ticks[0], 500, "the wait did not end")

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = work_spool.wait(self.spool, args, clock=lambda: self.now, sleep=sleep)
        return code, out.getvalue(), err.getvalue()

    def test_it_blocks_until_the_workers_turn_has_ended_and_prints_what_it_came_to(self) -> None:
        self.status(1, "running", report=str(Path(self.temporary.name) / "report.md"), account="b")

        def then(tick: int) -> None:
            if tick == 3:
                self.status(1, "done", report=str(Path(self.temporary.name) / "report.md"), account="b", last_text="写好了。" + "长" * 3000)

        code, out, _err = self.wait(["1"], then=then)
        self.assertEqual(code, 0)
        self.assertEqual(self.now, 3.0)
        self.assertIn("worker 1（n · w1）：已完成，账号 b", out)
        self.assertIn("report.md（文件还不在）", out)
        self.assertIn("它最后一条消息（前 2000 个字）：\n写好了。", out)
        self.assertEqual(out.count("长"), 2000 - len("写好了。"))

    def test_the_report_is_said_to_be_there_when_it_is(self) -> None:
        report = Path(self.temporary.name) / "report.md"
        report.write_text("done")
        self.status(1, "failed", report=str(report), reason="API Error: 500")
        code, out, _err = self.wait(["1"])
        self.assertEqual(code, 0)
        self.assertIn("worker 1（n · w1）：失败", out)
        self.assertIn("原因：API Error: 500", out)
        self.assertIn("report.md（文件已在）", out)

    def test_every_state_has_its_words(self) -> None:
        for number, (state, words) in enumerate((("done", "已完成"), ("failed", "失败"), ("stopped", "被人停止"),
                                                 ("full", "停下了：它的账号额度已满")), start=1):
            self.status(number, state)
            code, out, _err = self.wait([str(number)])
            self.assertEqual(code, 0)
            self.assertIn(f"worker {number}（n · w{number}）：{words}", out)

    def test_the_time_passed_says_still_running_with_status_three(self) -> None:
        self.status(1, "running")
        code, out, _err = self.wait(["1", "--timeout", "5"])
        self.assertEqual(code, 3)
        self.assertEqual(self.now, 5.0)
        self.assertIn("worker 1（n · w1）：还在运行", out)
        self.assertIn("等了 5 秒，还没有结束", out)

    def test_a_status_that_vanishes_and_comes_back_does_not_end_the_wait(self) -> None:
        self.status(1, "running")

        def then(tick: int) -> None:
            if tick == 4:
                self.status(1, "stopped")

        code, out, _err = self.wait(["1"], then=then)
        self.assertEqual((code, self.now), (0, 4.0))
        self.assertIn("被人停止", out)

    def test_no_such_worker(self) -> None:
        self.spool.mkdir(parents=True)
        code, _out, err = self.wait(["7"])
        self.assertEqual(code, 2)
        self.assertIn("本会话没有 worker 7", err)
        code, _out, err = self.wait(["--any"])
        self.assertEqual(code, 2)
        self.assertIn("还没有派出过 worker", err)

    def test_any_ends_with_the_first_of_the_running_ones_and_names_the_others(self) -> None:
        self.status(1, "done")
        self.status(2, "running")
        self.status(3, "running")

        def then(tick: int) -> None:
            if tick == 2:
                self.status(3, "full", account="b")

        code, out, _err = self.wait(["--any"], then=then)
        self.assertEqual((code, self.now), (0, 2.0))
        self.assertIn("worker 3（n · w3）：停下了：它的账号额度已满，账号 b", out)
        self.assertIn("其余：worker 1 已完成；worker 2 还在运行", out)

    def test_any_with_none_running_prints_them_all_at_once(self) -> None:
        self.status(1, "done")
        self.status(2, "failed")
        code, out, _err = self.wait(["--any"])
        self.assertEqual((code, self.now), (0, 0.0))
        self.assertIn("worker 1（n · w1）：已完成", out)
        self.assertIn("worker 2（n · w2）：失败", out)

    def test_wrong_arguments_print_the_usage(self) -> None:
        for bad in ([], ["x"], ["1", "2"], ["1", "--timeout"], ["1", "--timeout", "soon"], ["1", "--timeout", "-1"], ["--account", "b"]):
            code, out, _err = self.wait(bad)
            self.assertEqual((code, out.strip()), (2, work_spool.say(work_spool.USAGE)), bad)

    def test_a_status_is_not_written_through_a_link(self) -> None:
        elsewhere = Path(self.temporary.name) / "elsewhere"
        elsewhere.mkdir()
        self.root.mkdir()
        os.symlink(elsewhere, self.root / "linked")
        self.assertFalse(work_spool.write_status(self.root, "linked", {"number": 1, "state": "done"}))
        self.assertEqual(list(elsewhere.iterdir()), [])
        self.status(1, "running")
        victim = Path(self.temporary.name) / "victim"
        victim.write_text("keep")
        work_spool.status_path(self.spool, 2).symlink_to(victim)
        self.status(2, "done")
        self.assertEqual(victim.read_text(), "keep")


if __name__ == "__main__":
    unittest.main()
