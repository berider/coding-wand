from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from coding_wand import say_spool, send_spool


def setUpModule() -> None:
    saved = os.environ.pop("ZCB_LANGUAGE", None)
    if saved is not None:
        unittest.addModuleCleanup(os.environ.__setitem__, "ZCB_LANGUAGE", saved)


class SaySpoolTests(unittest.TestCase):
    def setUp(self) -> None:
        saved = {name: os.environ.pop(name) for name in (say_spool.SEND_ENV,) if name in os.environ}
        self.addCleanup(os.environ.update, saved)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        self.root = self.tmp / "send"
        self.spool = self.root / "session-1"
        self.env = {**os.environ, say_spool.SEND_ENV: str(self.spool)}

    def run_main(self, *args: str, stdin: str | None = None, take: float = 20.0, done: float = 20.0) -> tuple[int, str, str]:
        os.environ[say_spool.SEND_ENV] = str(self.spool)
        self.addCleanup(os.environ.pop, say_spool.SEND_ENV, None)
        out, err = io.StringIO(), io.StringIO()
        saved = sys.stdin
        sys.stdin = io.StringIO(stdin) if stdin is not None else saved
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = say_spool.main(list(args), take=take, done=done)
        finally:
            sys.stdin = saved
        return code, out.getvalue(), err.getvalue()

    def bot(self, refusal: str = "", *, heard: list[str | None] | None = None, after: float = 0.0) -> threading.Thread:
        def work() -> None:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                for request in say_spool.requests(self.root):
                    claimed = say_spool.take(request)
                    if claimed is not None:
                        if heard is not None:
                            heard.append(claimed[1])
                        time.sleep(after)
                        say_spool.answer(claimed[0], refusal)
                        return
                time.sleep(0.02)
        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 25)
        return thread

    def test_the_spool_is_the_one_agent_send_is_given(self) -> None:
        self.assertEqual(say_spool.SEND_ENV, send_spool.SEND_ENV)

    def test_words_as_arguments_are_handed_over_and_nothing_is_left_behind(self) -> None:
        heard: list[str | None] = []
        self.bot(heard=heard)
        code, out, err = self.run_main("答：在跑测试，", "还要两分钟")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, say_spool.HANDED + "\n")
        self.assertEqual(heard, ["答：在跑测试， 还要两分钟"])
        self.assertEqual(list(self.spool.iterdir()), [])

    def test_a_long_text_of_several_paragraphs_on_standard_input(self) -> None:
        text = "答：改了三处。\n\n" + "第二段，带 `反引号`、$HOME 和 \"引号\"。" * 80 + "\n\n❓ 要不要现在重启？"
        for args in ((), ("-",)):
            heard: list[str | None] = []
            self.bot(heard=heard)
            code, out, err = self.run_main(*args, stdin=text + "\n")
            self.assertEqual((code, err), (0, ""), args)
            self.assertEqual(heard, [text], args)

    def test_not_taken_in_time_says_so_exits_non_zero_and_withdraws_the_text(self) -> None:
        code, out, err = self.run_main("答：在跑", take=0.3)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("没有接收", err)
        self.assertIn("没有发出去", err)
        self.assertEqual(list(self.spool.iterdir()), [])
        self.assertEqual(say_spool.requests(self.root), [])

    def test_a_refusal_is_told_and_exits_non_zero(self) -> None:
        self.bot("`agent-say` 只在这个会话的任务进行中能用；这段话没有发出去。")
        code, out, err = self.run_main("答：在跑")
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(err, "agent-say：`agent-say` 只在这个会话的任务进行中能用；这段话没有发出去。\n")
        self.assertEqual(list(self.spool.iterdir()), [])

    def test_taken_but_slow_to_confirm_is_not_reported_as_lost(self) -> None:
        self.bot(after=1.0)
        code, out, err = self.run_main("答：在跑", take=0.2, done=0.2)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("不用重发", out)

    def test_outside_a_bot_task_without_words_and_help(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(say_spool.main(["答：在跑"]), 2)
        self.assertIn(say_spool.SEND_ENV, err.getvalue())
        self.assertFalse(self.spool.exists())
        code, out_text, _ = self.run_main("--help")
        self.assertEqual(code, 0)
        self.assertIn("agent-say", out_text)
        code, _, err_text = self.run_main(stdin="  \n")
        self.assertEqual(code, 2)
        self.assertIn("没有要说的话", err_text)
        self.assertFalse(self.spool.exists())

    def test_a_request_is_claimed_once_and_an_unreadable_one_carries_no_text(self) -> None:
        self.spool.mkdir(parents=True)
        request = self.spool / f"a{say_spool.ASK}"
        request.write_text(json.dumps({"text": "答：好"}))
        self.assertEqual(say_spool.requests(self.root), [request])
        claimed = say_spool.take(request)
        assert claimed is not None
        self.assertEqual((claimed[0].suffix, claimed[1]), (say_spool.TAKEN, "答：好"))
        self.assertIsNone(say_spool.take(request))
        self.assertEqual(say_spool.requests(self.root), [])
        claimed[0].unlink()
        self.assertFalse(say_spool.answer(claimed[0]))
        self.assertEqual(list(self.spool.iterdir()), [])
        for index, content in enumerate(("not json", "[1]", json.dumps({"text": "  "}), json.dumps({"text": 5}))):
            broken = self.spool / f"b{index}{say_spool.ASK}"
            broken.write_text(content)
            claimed = say_spool.take(broken)
            assert claimed is not None
            self.assertIsNone(claimed[1], content)
        self.assertEqual(send_spool.prune(self.root, 3, now=time.time() + 4 * 86400), 4)
        self.assertEqual(list(self.spool.iterdir()), [])

    def test_the_bot_reads_and_writes_nothing_through_a_name_the_asker_planted(self) -> None:
        self.spool.mkdir(parents=True)
        outside = self.tmp / "outside.txt"
        outside.write_text(json.dumps({"text": "别人的文件"}), encoding="utf-8")
        linked = self.spool / f"a{say_spool.ASK}"
        linked.symlink_to(outside)
        self.assertIsNone(say_spool.take(linked))
        fifo = self.spool / f"b{say_spool.ASK}"
        os.mkfifo(fifo)
        result: list = []
        thread = threading.Thread(target=lambda: result.append(say_spool.take(fifo)), daemon=True)
        thread.start()
        thread.join(5)
        self.assertFalse(thread.is_alive(), "the Bot waits on a FIFO")
        self.assertEqual(result, [None])
        (self.spool / f"c{say_spool.ASK}").mkdir()
        self.assertIsNone(say_spool.take(self.spool / f"c{say_spool.ASK}"))
        self.assertEqual(list(self.spool.iterdir()), [])
        self.assertEqual(json.loads(outside.read_text(encoding="utf-8")), {"text": "别人的文件"})
        swapped = self.spool / f"s{say_spool.ASK}"
        swapped.write_text(json.dumps({"text": "答：好"}), encoding="utf-8")
        claimed = say_spool.take(swapped)
        assert claimed is not None
        claimed[0].unlink()
        claimed[0].symlink_to(outside)
        self.assertFalse(say_spool.answer(claimed[0], "没有发出去"))
        self.assertEqual([path.name for path in self.spool.iterdir()], [claimed[0].name])
        claimed[0].unlink()
        request = self.spool / f"e{say_spool.ASK}"
        request.write_text(json.dumps({"text": "答：好"}), encoding="utf-8")
        claimed = say_spool.take(request)
        assert claimed is not None and claimed[1] == "答：好"
        (self.spool / f"e{say_spool.PARTIAL}").symlink_to(outside)
        (self.spool / f"e{say_spool.ANSWER}").symlink_to(outside)
        self.assertTrue(say_spool.answer(claimed[0], "没有发出去"))
        self.assertEqual(json.loads(outside.read_text(encoding="utf-8")), {"text": "别人的文件"})
        answer = self.spool / f"e{say_spool.ANSWER}"
        self.assertFalse(answer.is_symlink())
        self.assertEqual(answer.read_text(encoding="utf-8"), "没有发出去")
        self.assertEqual([path.name for path in self.spool.iterdir() if path.name.startswith(".")], [])

    def test_a_link_in_a_sessions_place_is_not_a_session(self) -> None:
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / f"notes{say_spool.ASK}").write_text(json.dumps({"text": "不是给 Bot 的"}), encoding="utf-8")
        self.root.mkdir(parents=True)
        (self.root / "session-linked").symlink_to(elsewhere, target_is_directory=True)
        self.assertEqual(say_spool.requests(self.root), [])
        self.assertEqual([path.name for path in elsewhere.iterdir()], [f"notes{say_spool.ASK}"])
        self.assertEqual(say_spool.requests(self.tmp / "no-such-root"), [])

    def test_a_text_that_is_too_long_is_refused_and_the_limit_is_said(self) -> None:
        limit = say_spool.MAX_CHARS
        code, out, err = self.run_main(stdin="长" * (limit + 1))
        self.assertEqual((code, out), (1, ""))
        self.assertIn(f"太长了（{limit + 1} 个字），最多 {limit} 个字", err)
        self.assertFalse(self.spool.exists())
        for text in ("𠀀" * limit, "\x01" * limit):
            heard: list[str | None] = []
            self.bot(heard=heard)
            code, _, err = self.run_main(stdin=text)
            self.assertEqual((code, err), (0, ""), repr(text[0]))
            self.assertEqual(heard, [text], repr(text[0]))
        for name, content in (("long", json.dumps({"text": "长" * (limit + 1)}, ensure_ascii=False)),
                              ("big", json.dumps({"text": "长" * say_spool.MAX_BYTES}, ensure_ascii=False))):
            request = self.spool / f"{name}{say_spool.ASK}"
            request.write_text(content, encoding="utf-8")
            claimed = say_spool.take(request)
            assert claimed is not None
            self.assertEqual(claimed[1:], (None, True), name)
        request = self.spool / f"fits{say_spool.ASK}"
        request.write_text(json.dumps({"text": "长" * limit}, ensure_ascii=False), encoding="utf-8")
        claimed = say_spool.take(request)
        assert claimed is not None
        self.assertEqual(claimed[1:], ("长" * limit, False))

    def test_what_no_command_can_still_be_waiting_for_is_swept(self) -> None:
        self.spool.mkdir(parents=True)
        killed = self.spool / f"k{say_spool.ASK}"
        killed.write_text(json.dumps({"text": "答：好"}), encoding="utf-8")
        claimed = say_spool.take(killed)
        assert claimed is not None
        self.assertTrue(say_spool.answer(claimed[0], ""))
        stuck = self.spool / f"e{say_spool.ASK}"
        stuck.write_text(json.dumps({"text": "答：好"}), encoding="utf-8")
        (self.spool / f"e{say_spool.TAKEN}").mkdir()
        (self.spool / f"e{say_spool.TAKEN}" / "x").write_text("x")
        self.assertIsNone(say_spool.take(stuck))
        (self.spool / f".bot{say_spool.PARTIAL}").write_text("")
        for name in ("m.json", "u.usage-ask"):
            (self.spool / name).write_text("{}")
        now = time.time()
        self.assertEqual(say_spool.sweep(self.root, now=now + say_spool.STALE_SECONDS - 5), 0)
        self.assertEqual(say_spool.sweep(self.root, now=now + say_spool.STALE_SECONDS + 5), 3)
        self.assertEqual(sorted(path.name for path in self.spool.iterdir()), [f"e{say_spool.TAKEN}", "m.json", "u.usage-ask"])
        self.assertGreater(say_spool.STALE_SECONDS, say_spool.TAKE_SECONDS + say_spool.DONE_SECONDS)

    def test_the_wrapper_runs_the_command_with_arguments_and_with_standard_input(self) -> None:
        wrapper = say_spool.install(self.tmp / "bin")
        self.assertTrue(os.access(wrapper, os.X_OK))
        self.assertEqual(wrapper.name, "agent-say")
        heard: list[str | None] = []
        self.bot(heard=heard)
        done = subprocess.run([str(wrapper), "答：在跑测试"], env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(done.stdout, say_spool.HANDED + "\n")
        self.bot(heard=heard)
        done = subprocess.run([str(wrapper)], env=self.env, input="第一段\n\n第二段\n".encode(), capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(heard, ["答：在跑测试", "第一段\n\n第二段"])

    def test_the_text_is_read_as_utf8_whatever_the_locale_says(self) -> None:
        heard: list[str | None] = []
        self.bot(heard=heard)
        os.environ[say_spool.SEND_ENV] = str(self.spool)
        self.addCleanup(os.environ.pop, say_spool.SEND_ENV, None)
        saved, sys.stdin = sys.stdin, io.TextIOWrapper(io.BytesIO("答：第一段\n\n第二段\n".encode()), encoding="latin-1")
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(say_spool.main([]), 0)
        finally:
            sys.stdin = saved
        self.assertEqual(heard, ["答：第一段\n\n第二段"])
        self.bot(heard=heard)
        code, _, err = self.run_main("答：好\udcff")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(heard[-1], "答：好\ufffd")

    def test_what_powershell_pipes_a_bom_and_crlf_is_read_as_the_text(self) -> None:
        heard: list[str | None] = []
        self.bot(heard=heard)
        wrapper = say_spool.install(self.tmp / "bin")
        fed = "\ufeff答：第一段\r\n\r\n第二段\r\n".encode()
        done = subprocess.run([str(wrapper)], env=self.env, input=fed, capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(heard, ["答：第一段\n\n第二段"])
        with mock.patch.object(say_spool.locale, "getencoding", return_value="gbk"):
            self.assertEqual(say_spool._stdin_text("中文\r\n".encode("gbk"), windows=True), "中文\n")
            self.assertEqual(say_spool._stdin_text("中文".encode("gbk"), windows=False), "\ufffd" * 4)

    def test_the_bot_puts_the_command_into_the_directory_on_a_tasks_path(self) -> None:
        from coding_wand.__main__ import _task_commands
        bin_dir = _task_commands(self.tmp / "data" / "bin")
        self.assertEqual(sorted(path.name for path in bin_dir.iterdir()),
                         ["agent-board", "agent-say", "agent-send", "agent-tell", "agent-usage", "agent-work",
                          "zcb-say", "zcb-send", "zcb-tell", "zcb-usage", "zcb-work"])
        self.assertTrue(all(os.access(path, os.X_OK) for path in bin_dir.iterdir()))


if __name__ == "__main__":
    unittest.main()
