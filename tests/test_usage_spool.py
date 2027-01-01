from __future__ import annotations

import contextlib
import io
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

from coding_wand import send_spool, usage_spool


def setUpModule() -> None:
    saved = os.environ.pop("ZCB_LANGUAGE", None)
    if saved is not None:
        unittest.addModuleCleanup(os.environ.__setitem__, "ZCB_LANGUAGE", saved)


class UsageSpoolTests(unittest.TestCase):
    def setUp(self) -> None:
        saved = {name: os.environ.pop(name) for name in (usage_spool.SEND_ENV,) if name in os.environ}
        self.addCleanup(os.environ.update, saved)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        self.root = self.tmp / "send"
        self.spool = self.root / "session-1"
        self.env = {**os.environ, usage_spool.SEND_ENV: str(self.spool)}

    def run_main(self, *args: str, wait: float = 20.0) -> tuple[int, str, str]:
        os.environ[usage_spool.SEND_ENV] = str(self.spool)
        self.addCleanup(os.environ.pop, usage_spool.SEND_ENV, None)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = usage_spool.main(list(args), wait=wait)
        return code, out.getvalue(), err.getvalue()

    def bot(self, text: str, *, seen: list[Path] | None = None) -> threading.Thread:
        def work() -> None:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                for ask in usage_spool.asks(self.root):
                    taken = usage_spool.take(ask)
                    if taken is not None:
                        if seen is not None:
                            seen.append(taken)
                        usage_spool.answer(taken, text)
                        return
                time.sleep(0.02)
        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 25)
        return thread

    def test_the_spool_is_the_one_agent_send_is_given(self) -> None:
        self.assertEqual(usage_spool.SEND_ENV, send_spool.SEND_ENV)

    def test_a_question_by_rename_and_the_answer_printed_with_nothing_left_behind(self) -> None:
        seen: list[Path] = []
        self.bot("5 小时 41%\n每周 12%\n", seen=seen)
        code, out, err = self.run_main()
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, "5 小时 41%\n每周 12%\n")
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].suffix, usage_spool.TAKEN)
        self.assertEqual(list(self.spool.iterdir()), [])

    def test_no_answer_in_time_says_so_and_takes_its_question_back(self) -> None:
        code, out, err = self.run_main(wait=0.3)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("没有答复", err)
        self.assertEqual(list(self.spool.iterdir()), [])
        self.assertEqual(usage_spool.asks(self.root), [])

    def test_outside_a_bot_task_and_with_arguments(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(usage_spool.main([]), 2)
        self.assertIn(usage_spool.SEND_ENV, err.getvalue())
        self.assertFalse(self.spool.exists())
        code, out_text, _ = self.run_main("--help")
        self.assertEqual(code, 0)
        self.assertIn("agent-usage", out_text)
        self.assertEqual(self.run_main("now")[0], 2)
        self.assertFalse(self.spool.exists())

    def test_a_question_is_claimed_once_and_an_answer_after_the_asker_left_is_not_written(self) -> None:
        self.spool.mkdir(parents=True)
        ask = self.spool / f"q{usage_spool.ASK}"
        ask.write_text("{}")
        self.assertEqual(usage_spool.asks(self.root), [ask])
        taken = usage_spool.take(ask)
        self.assertIsNotNone(taken)
        self.assertIsNone(usage_spool.take(ask))
        self.assertEqual(usage_spool.asks(self.root), [])
        assert taken is not None
        taken.unlink()
        self.assertFalse(usage_spool.answer(taken, "late"))
        self.assertEqual(list(self.spool.iterdir()), [])
        (self.spool / f"old{usage_spool.ANSWER}").write_text("x")
        self.assertEqual(send_spool.prune(self.root, 3, now=time.time() + 4 * 86400), 1)
        self.assertEqual(list(self.spool.iterdir()), [])

    def claimed(self, name: str) -> Path:
        self.spool.mkdir(parents=True, exist_ok=True)
        ask = self.spool / f"{name}{usage_spool.ASK}"
        ask.write_text("{}")
        taken = usage_spool.take(ask)
        assert taken is not None
        return taken

    def test_the_answer_is_not_written_through_what_sits_at_a_name_the_asker_chose(self) -> None:
        outside = self.tmp / "outside"
        outside.mkdir()
        victim = outside / "victim.txt"
        victim.write_text("mine")
        for suffix in (usage_spool.PARTIAL, usage_spool.ANSWER):
            for name, target in (("to-a-file", victim), ("dangling", outside / "new-file")):
                with self.subTest(at=suffix, link=name):
                    taken = self.claimed(f"{name}{suffix.replace('.', '-')}")
                    planted, answer = taken.with_suffix(suffix), taken.with_suffix(usage_spool.ANSWER)
                    os.symlink(target, planted)
                    self.assertTrue(usage_spool.answer(taken, "额度"))
                    self.assertFalse(answer.is_symlink())
                    self.assertEqual(answer.read_text(encoding="utf-8"), "额度")
                    self.assertEqual(victim.read_text(), "mine")
                    self.assertEqual([path.name for path in outside.iterdir()], ["victim.txt"])
                    self.assertFalse(taken.exists())
        self.assertEqual(sorted(path.suffix for path in self.spool.iterdir()),
                         [usage_spool.ANSWER] * 4 + [usage_spool.PARTIAL] * 2)
        self.assertTrue(all(path.is_symlink() for path in self.spool.glob(f"*{usage_spool.PARTIAL}")))

    @unittest.skipUnless(hasattr(os, "mkfifo"), "no FIFOs on this system")
    def test_a_fifo_at_a_name_the_asker_chose_does_not_keep_the_bots_thread(self) -> None:
        import stat
        for suffix in (usage_spool.PARTIAL, usage_spool.ANSWER):
            with self.subTest(at=suffix):
                taken = self.claimed(f"fifo{suffix.replace('.', '-')}")
                os.mkfifo(taken.with_suffix(suffix))
                done: list[bool] = []
                thread = threading.Thread(target=lambda: done.append(usage_spool.answer(taken, "额度")), daemon=True)
                thread.start()
                thread.join(20)
                self.assertFalse(thread.is_alive(), "the answer is still being opened through the FIFO")
                self.assertEqual(done, [True])
                answer = taken.with_suffix(usage_spool.ANSWER)
                self.assertTrue(stat.S_ISREG(os.lstat(answer).st_mode))
                self.assertEqual(answer.read_text(encoding="utf-8"), "额度")

    def test_a_question_that_is_not_a_plain_file_is_dropped_when_claimed(self) -> None:
        self.spool.mkdir(parents=True)
        victim = self.tmp / "victim.txt"
        victim.write_text("mine")
        plants = {"link": lambda path: os.symlink(victim, path), "dangling": lambda path: os.symlink(self.tmp / "nowhere", path),
                  "folder": lambda path: path.mkdir()}
        if hasattr(os, "mkfifo"):
            plants["fifo"] = os.mkfifo
        for name, plant in plants.items():
            with self.subTest(question=name):
                ask = self.spool / f"{name}{usage_spool.ASK}"
                plant(ask)
                self.assertEqual(usage_spool.asks(self.root), [ask])
                self.assertIsNone(usage_spool.take(ask))
                self.assertEqual(list(self.spool.iterdir()), [])
        self.assertEqual(victim.read_text(), "mine")
        taken = self.claimed("swapped")
        taken.unlink()
        os.symlink(victim, taken)
        self.assertFalse(usage_spool.answer(taken, "额度"))
        self.assertEqual(victim.read_text(), "mine")
        self.assertEqual([path.name for path in self.spool.iterdir()], [taken.name])

    def test_a_link_in_a_sessions_place_is_not_a_session(self) -> None:
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        ask = elsewhere / f"q{usage_spool.ASK}"
        ask.write_text("{}")
        os.utime(ask, (1, 1))
        self.root.mkdir()
        os.symlink(elsewhere, self.root / "session-2")
        self.assertEqual(usage_spool.asks(self.root), [])
        self.assertEqual(usage_spool.sweep(self.root), 0)
        self.assertTrue(ask.exists())

    def test_an_answer_that_cannot_be_put_in_place_leaves_no_file_of_the_bots(self) -> None:
        taken = self.claimed("q")
        taken.with_suffix(usage_spool.ANSWER).mkdir()
        with self.assertRaises(OSError):
            usage_spool.answer(taken, "额度")
        self.assertEqual(sorted(path.name for path in self.spool.iterdir()),
                         [f"q{usage_spool.ANSWER}", f"q{usage_spool.TAKEN}"])

    def test_what_no_asker_can_still_be_waiting_for_is_swept(self) -> None:
        self.spool.mkdir(parents=True)
        suffixes = (usage_spool.ASK, usage_spool.TAKEN, usage_spool.ANSWER, usage_spool.PARTIAL)
        long_ago = time.time() - usage_spool.STALE_SECONDS - 5
        for suffix in suffixes:
            (self.spool / f"new{suffix}").write_text("x")
            (self.spool / f"old{suffix}").write_text("x")
            os.utime(self.spool / f"old{suffix}", (long_ago, long_ago))
        manifest = self.spool / f"old{send_spool.QUEUED}"
        manifest.write_text("{}")
        os.utime(manifest, (long_ago, long_ago))
        self.assertGreater(usage_spool.STALE_SECONDS, usage_spool.WAIT_SECONDS)
        self.assertEqual(usage_spool.sweep(self.root), 4)
        self.assertEqual(sorted(path.name for path in self.spool.iterdir()),
                         sorted([f"new{suffix}" for suffix in suffixes] + [manifest.name]))
        self.assertEqual(usage_spool.asks(self.root), [self.spool / f"new{usage_spool.ASK}"])
        self.assertEqual(usage_spool.sweep(self.root, now=time.time() + usage_spool.STALE_SECONDS + 5), 4)
        self.assertEqual(list(self.spool.iterdir()), [manifest])
        self.assertEqual(usage_spool.sweep(self.tmp / "no-such-root"), 0)

    def test_the_wrapper_runs_the_command(self) -> None:
        wrapper = usage_spool.install(self.tmp / "bin")
        self.assertTrue(os.access(wrapper, os.X_OK))
        self.assertEqual(wrapper.name, "agent-usage")
        self.bot("额度：刚刚探测")
        done = subprocess.run([str(wrapper)], env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, "额度：刚刚探测\n")


    def test_the_bot_puts_both_commands_into_the_directory_on_a_tasks_path(self) -> None:
        from coding_wand.__main__ import _task_commands
        bin_dir = _task_commands(self.tmp / "data" / "bin")
        self.assertEqual(sorted(path.name for path in bin_dir.iterdir()),
                         ["agent-board", "agent-say", "agent-send", "agent-tell", "agent-usage", "agent-work",
                          "zcb-say", "zcb-send", "zcb-tell", "zcb-usage", "zcb-work"])
        self.assertTrue(all(os.access(path, os.X_OK) for path in bin_dir.iterdir()))


if __name__ == "__main__":
    unittest.main()
