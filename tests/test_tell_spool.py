
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from coding_wand import send_spool, tell_spool


def setUpModule() -> None:
    saved = os.environ.pop("ZCB_LANGUAGE", None)
    if saved is not None:
        unittest.addModuleCleanup(os.environ.__setitem__, "ZCB_LANGUAGE", saved)


class TellSpoolTests(unittest.TestCase):
    def setUp(self) -> None:
        saved = {name: os.environ.pop(name) for name in (tell_spool.SEND_ENV,) if name in os.environ}
        self.addCleanup(os.environ.update, saved)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        self.root = self.tmp / "send"
        self.spool = self.root / "session-1"
        self.env = {**os.environ, tell_spool.SEND_ENV: str(self.spool)}

    def run_main(self, *args: str, stdin: str | None = None, take: float = 20.0, done: float = 20.0) -> tuple[int, str, str]:
        os.environ[tell_spool.SEND_ENV] = str(self.spool)
        self.addCleanup(os.environ.pop, tell_spool.SEND_ENV, None)
        out, err = io.StringIO(), io.StringIO()
        fed = io.TextIOWrapper(io.BytesIO((stdin or "").encode("utf-8")), encoding="utf-8") if stdin is not None else None
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(tell_spool.sys, "stdin", fed if fed is not None else _Terminal()):
            code = tell_spool.main(list(args), take=take, done=done)
        return code, out.getvalue(), err.getvalue()

    def bot(self, ok: bool, text: str, *, seen: list[Any] | None = None) -> threading.Thread:
        def work() -> None:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                for request in tell_spool.requests(self.root):
                    claimed = tell_spool.take(request)
                    if claimed is not None:
                        if seen is not None:
                            seen.append(claimed)
                        tell_spool.answer(claimed[0], ok, text)
                        return
                time.sleep(0.02)
        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 25)
        return thread

    def test_the_spool_is_the_one_agent_send_is_given(self) -> None:
        self.assertEqual(tell_spool.SEND_ENV, send_spool.SEND_ENV)

    def test_a_proposal_by_rename_and_the_bots_words_printed_with_nothing_left_behind(self) -> None:
        seen: list[Any] = []
        self.bot(True, "已提出，编号 3", seen=seen)
        code, out, err = self.run_main("前端 会话", "接口", "改好了")
        self.assertEqual((code, out, err), (0, "已提出，编号 3\n", ""))
        (taken, said), = seen
        self.assertEqual(taken.suffix, tell_spool.TAKEN)
        self.assertEqual((said["to"], said["text"]), ("前端 会话", "接口 改好了"))
        self.assertEqual(list(self.spool.iterdir()), [])

    def test_the_text_on_standard_input_and_a_name_that_begins_with_two_dashes(self) -> None:
        seen: list[Any] = []
        self.bot(True, "好", seen=seen)
        text = "第一行\n`rm -rf` 不要跑\n$HOME 原样\n"
        self.assertEqual(self.run_main("前端", stdin=text)[0], 0)
        self.assertEqual(seen[0][1]["text"], text)
        seen.clear()
        self.bot(True, "好", seen=seen)
        self.assertEqual(self.run_main("--", "--奇怪的名字", "你好")[0], 0)
        self.assertEqual((seen[0][1]["to"], seen[0][1]["text"]), ("--奇怪的名字", "你好"))
        seen.clear()
        self.bot(True, "好", seen=seen)
        self.assertEqual(self.run_main("前端", "-", stdin="从输入来")[0], 0)
        self.assertEqual(seen[0][1]["text"], "从输入来")

    def test_crlf_and_a_bom_on_standard_input_as_powershell_pipes_it(self) -> None:
        seen: list[Any] = []
        self.bot(True, "好", seen=seen)
        self.assertEqual(self.run_main("前端", stdin="\ufeff第一行\r\n第二行\r\n")[0], 0)
        self.assertEqual(seen[0][1]["text"], "第一行\n第二行\n")

    def test_the_list_is_asked_of_the_bot(self) -> None:
        seen: list[Any] = []
        self.bot(True, "前端\tClaude Code\n后端\tCodex", seen=seen)
        code, out, _ = self.run_main("--list")
        self.assertEqual((code, out), (0, "前端\tClaude Code\n后端\tCodex\n"))
        self.assertIs(seen[0][1]["list"], True)
        self.assertNotIn("to", seen[0][1])

    def test_a_refusal_is_said_on_standard_error_and_the_command_fails(self) -> None:
        self.bot(False, "没有叫「前段」的会话，没有提出。")
        code, out, err = self.run_main("前段", "你好")
        self.assertEqual((code, out, err), (1, "", "没有叫「前段」的会话，没有提出。\n"))
        self.assertEqual(list(self.spool.iterdir()), [])

    def test_what_the_command_refuses_itself_writes_no_request(self) -> None:
        for args, stdin, code in ((("前端", "  "), None, 2), (("前端",), "\n \n", 2), (("前端", "x" * (tell_spool.MAX_CHARS + 1)), None, 1),
                                  (("--all", "x"), None, 2), (("--",), None, 2), ((), None, 2), (("前端",), None, 2)):
            got, out, err = self.run_main(*args, stdin=stdin)
            self.assertEqual(got, code, (args, out, err))
            self.assertFalse(self.spool.exists() and list(self.spool.iterdir()), args)
        self.assertEqual(self.run_main("--help")[0], 0)
        self.bot(True, "好")
        self.assertEqual(self.run_main("前端", "x" * tell_spool.MAX_CHARS)[0], 0)
        os.environ.pop(tell_spool.SEND_ENV)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(tell_spool.main(["前端", "你好"]), 2)
        self.assertIn("只能在 Bot 跑的任务里用", err.getvalue())

    def test_not_taken_in_time_the_request_is_withdrawn_and_nothing_can_be_proposed_later(self) -> None:
        code, out, err = self.run_main("前端", "你好", take=0.3)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("没有接收，什么都没提出", err)
        self.assertEqual(tell_spool.requests(self.root), [])
        self.assertEqual(list(self.spool.iterdir()), [])

    def test_taken_and_never_answered_the_command_does_not_claim_either_way(self) -> None:
        def take_only() -> None:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and not tell_spool.requests(self.root):
                time.sleep(0.02)
            for request in tell_spool.requests(self.root):
                tell_spool.take(request)
        thread = threading.Thread(target=take_only, daemon=True)
        thread.start()
        code, out, err = self.run_main("前端", "你好", take=0.5, done=0.3)
        thread.join(25)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("提没提出不确定，不要重发", err)
        self.assertEqual(list(self.spool.iterdir()), [])

    def test_the_bot_reads_only_a_plain_file_of_a_sane_size_that_is_a_json_object(self) -> None:
        self.spool.mkdir(parents=True)
        secret = self.tmp / "secret.json"
        secret.write_text(json.dumps({"to": "前端", "text": "从别处读来的"}))

        def claim(name: str) -> tuple[Path, Any] | None:
            (request,) = [path for path in tell_spool.requests(self.root) if path.stem == name]
            return tell_spool.take(request)

        (self.spool / f"link{tell_spool.ASK}").symlink_to(secret)
        self.assertIsNone(claim("link")[1])
        os.mkfifo(self.spool / f"fifo{tell_spool.ASK}")
        started = time.monotonic()
        self.assertIsNone(claim("fifo")[1])
        self.assertLess(time.monotonic() - started, 5)
        (self.spool / f"dir{tell_spool.ASK}").mkdir()
        self.assertIsNone(claim("dir")[1])
        (self.spool / f"big{tell_spool.ASK}").write_text(json.dumps({"to": "前端", "text": "x" * tell_spool.MAX_BYTES}))
        self.assertIsNone(claim("big")[1])
        for name, content in (("list", "[1, 2]"), ("word", '"ok"'), ("broken", "{not json"), ("bytes", "\xff\xfe")):
            (self.spool / f"{name}{tell_spool.ASK}").write_bytes(content.encode("latin-1"))
            self.assertIsNone(claim(name)[1], name)
        (self.spool / f"fine{tell_spool.ASK}").write_text(json.dumps({"to": "前端", "text": "好", "more": 1}))
        self.assertEqual(claim("fine")[1], {"to": "前端", "text": "好", "more": 1})
        (self.root / "elsewhere").symlink_to(self.tmp)
        (self.tmp / f"x{tell_spool.ASK}").write_text("{}")
        self.assertNotIn(self.root / "elsewhere" / f"x{tell_spool.ASK}", tell_spool.requests(self.root))

    def test_the_answer_is_written_through_no_name_the_asker_chose(self) -> None:
        self.spool.mkdir(parents=True)
        victim = self.tmp / "victim.txt"
        victim.write_text("原样")
        (self.spool / f"a{tell_spool.ASK}").write_text("{}")
        taken, _ = tell_spool.take(self.spool / f"a{tell_spool.ASK}")
        (self.spool / f"a{tell_spool.ANSWER}").symlink_to(victim)
        self.assertTrue(tell_spool.answer(taken, True, "已提出"))
        self.assertEqual(victim.read_text(), "原样")
        answer = self.spool / f"a{tell_spool.ANSWER}"
        self.assertFalse(answer.is_symlink())
        self.assertEqual(json.loads(answer.read_text()), {"ok": True, "text": "已提出"})
        self.assertEqual(oct(answer.stat().st_mode & 0o777), "0o600")
        self.assertFalse(taken.exists())
        self.assertFalse(tell_spool.answer(self.spool / f"gone{tell_spool.TAKEN}", True, "x"))
        self.assertEqual(sorted(path.name for path in self.spool.iterdir()), [f"a{tell_spool.ANSWER}"])

    def test_what_a_killed_asker_left_is_swept(self) -> None:
        self.spool.mkdir(parents=True)
        for suffix in (tell_spool.ASK, tell_spool.TAKEN, tell_spool.ANSWER, tell_spool.PARTIAL):
            (self.spool / f"old{suffix}").write_text("{}")
        (self.spool / "kept.json").write_text("{}")
        self.assertEqual(tell_spool.sweep(self.root), 0)
        self.assertEqual(tell_spool.sweep(self.root, now=time.time() + tell_spool.STALE_SECONDS + 5), 4)
        self.assertEqual([path.name for path in self.spool.iterdir()], ["kept.json"])

    def test_the_wrapper_runs_the_command_and_the_bot_installs_it(self) -> None:
        wrapper = tell_spool.install(self.tmp / "bin")
        self.assertTrue(os.access(wrapper, os.X_OK))
        self.assertEqual(wrapper.name, "agent-tell")
        seen: list[Any] = []
        self.bot(True, "已提出，编号 1", seen=seen)
        done = subprocess.run([str(wrapper), "前端", "你好"], env=self.env, capture_output=True, text=True, timeout=30,
                              stdin=subprocess.DEVNULL)
        self.assertEqual((done.returncode, done.stdout), (0, "已提出，编号 1\n"), done.stderr)
        self.assertEqual(seen[0][1]["text"], "你好")
        from coding_wand.__main__ import _task_commands
        self.assertIn("agent-tell", [path.name for path in _task_commands(self.tmp / "data" / "bin").iterdir()])


class _Terminal:

    def isatty(self) -> bool:
        return True


if __name__ == "__main__":
    unittest.main()
