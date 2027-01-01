
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from coding_wand import __main__ as main_module
from coding_wand.config import Settings
from coding_wand.transport_server import ServerTransport

from test_transport import FakeApi

SRC = str(Path(main_module.__file__).resolve().parent.parent)


def gone_pid() -> int:
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


class FakeListener:

    def __init__(self, **_kwargs) -> None:
        pass

    def run(self, *, stop: threading.Event) -> None:
        stop.wait(20)


class ListenProcessTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "work").mkdir()
        self.settings = Settings.from_env({
            "WAND_KEYFILE": str(self.root / "keyfile"), "WAND_ALLOWED_USER_IDS": "8", "WAND_ALLOWED_STREAM_IDS": "4",
            "WAND_WORKSPACE_ROOTS": str(self.root / "work"), "WAND_STATE_DIR": str(self.root / "state"),
            "WAND_DATA_DIR": str(self.root / "data"), "WAND_CLAUDE_HOME": str(self.root / "claude"),
            "WAND_CLAUDE_ACCOUNTS_DIR": str(self.root / "accounts"), "WAND_CODEX_HOME": str(self.root / "codex"),
            "WAND_ANTIGRAVITY_HOME": str(self.root / "agy"),
            "WAND_CLAUDE_BIN": "", "WAND_CODEX_BIN": "", "WAND_ANTIGRAVITY_BIN": "",
        })

    def hold_in_child(self, directory: Path | None = None) -> tuple[subprocess.Popen, int]:
        code = ("import os, sys, time; from pathlib import Path; from coding_wand.__main__ import hold_state_lock; "
                "lock = hold_state_lock(Path(sys.argv[1])); "
                "print('held' if lock else 'refused', os.getpid(), flush=True); time.sleep(60)")
        child = subprocess.Popen([sys.executable, "-c", code, str(directory or self.settings.state_dir)], stdout=subprocess.PIPE,
                                 text=True, env={**os.environ, "PYTHONPATH": SRC})
        self.addCleanup(lambda: (child.kill(), child.wait(), child.stdout.close()))
        answer, pid = child.stdout.readline().split()
        self.assertEqual(answer, "held")
        if os.name != "nt":
            self.assertEqual(int(pid), child.pid)
        return child, int(pid)

    def listen(self, parent: str | None = None, seconds: float | None = None, listener: type = FakeListener,
               private: frozenset[int] = frozenset({4})) -> int:
        transport = ServerTransport(FakeApi(), sleep=lambda _: None)
        environ = {key: value for key, value in os.environ.items() if key not in ("WAND_PARENT_PID", "ZCB_PARENT_PID")}
        if parent is not None:
            environ["WAND_PARENT_PID"] = parent
        with mock.patch.object(main_module, "require_ready"), \
                mock.patch.object(main_module, "connect", return_value=(transport, frozenset({9}), private)), \
                mock.patch.object(main_module, "Listener", listener), \
                mock.patch.object(main_module, "NativeSyncer"), \
                mock.patch.object(main_module, "check_cli_versions", return_value=([], {})), \
                mock.patch.object(main_module, "ide_bundled_binaries", return_value={}), \
                mock.patch.object(main_module.signal, "signal"), \
                mock.patch.dict(os.environ, environ, clear=True):
            return main_module.cmd_listen(self.settings, seconds)

    def test_a_second_bot_on_the_same_state_directory_refuses_and_starts_once_the_first_is_gone(self) -> None:
        first, holder = self.hold_in_child()
        with mock.patch.object(main_module, "require_ready"), \
                mock.patch.object(main_module, "connect", side_effect=AssertionError("must not connect")), \
                self.assertLogs("coding_wand", "ERROR") as logged:
            status = main_module.cmd_listen(self.settings, None)
        self.assertEqual(status, main_module.LOCKED_EXIT_STATUS)
        self.assertNotIn(status, (0, main_module.RESTART_EXIT_STATUS))
        self.assertIn(f"another Bot is running on the state directory {self.settings.state_dir} (pid {holder})",
                      logged.output[0])
        first.kill()
        first.wait()
        self.assertEqual((self.settings.state_dir / main_module.LOCK_NAME).read_text().strip(), str(holder))
        self.assertEqual(self.listen(seconds=0.2), 0)

    @unittest.skipIf(os.name == "nt", "the commands are POSIX shell scripts; on Windows a task is not given them")
    def test_listen_puts_the_commands_a_task_may_run_where_its_path_will_find_them(self) -> None:
        self.assertEqual(self.listen(seconds=0.2), 0)
        commands = self.settings.data_dir / "bin"
        for name in ("agent-send", "agent-usage"):
            self.assertTrue(os.access(commands / name, os.X_OK), sorted(path.name for path in commands.glob("*")))

    def test_listen_listens_only_in_the_allowed_channels_it_is_subscribed_to_and_that_are_private(self) -> None:
        import dataclasses
        made: list[dict] = []

        class Seen(FakeListener):
            def __init__(self, **kwargs) -> None:
                made.append(kwargs)

        self.settings = dataclasses.replace(self.settings, allowed_stream_ids=frozenset({4, 9, 99}), worker_stream_id=9,
                                            worker_stream_ignored=21)
        with self.assertLogs("coding_wand", "WARNING") as logged:
            self.assertEqual(self.listen(seconds=0.2, listener=Seen, private=frozenset({4, 6})), 0)
        (kwargs,) = made
        self.assertEqual(kwargs["stream_ids"], frozenset({4}))
        self.assertEqual(kwargs["on_action"].executor.workers.listening, frozenset({4}))
        warnings = [line for line in logged.output if line.startswith("WARNING")]
        for stream_id in (9, 99):
            self.assertTrue(any(f"allowed channel {stream_id} is not a private channel the Bot is subscribed to" in line
                                and "restart the Bot" in line for line in warnings), warnings)
        self.assertFalse(any("allowed channel 4 " in line for line in warnings), warnings)
        self.assertEqual(len([line for line in warnings if "WAND_WORKER_STREAM_ID 21 isn't in WAND_ALLOWED_STREAM_IDS, so it's ignored" in line]), 1,
                         warnings)

    def test_listen_has_boards_only_when_the_server_has_their_channel(self) -> None:
        import dataclasses
        made: list[dict] = []

        class Seen(FakeListener):
            def __init__(self, **kwargs) -> None:
                made.append(kwargs)

        plain = self.settings
        for link, board, private, stream_id, said in (
            (False, None, {4}, None, None),
            (False, 15, {4, 15}, 15, None),
            (False, 15, {4}, None, "WARNING"),
            (True, 2, {4, 2}, 2, None),
            (True, 2, {4}, None, "INFO"),
        ):
            with self.subTest(link=link, board=board, private=private):
                made.clear()
                self.settings = dataclasses.replace(plain, console_link=link, board_stream_id=board)
                with mock.patch.object(main_module.console_link, "start", return_value=None), \
                        self.assertLogs("coding_wand", "INFO") as logged:
                    self.assertEqual(self.listen(seconds=0.2, listener=Seen, private=frozenset(private)), 0)
                (kwargs,) = made
                self.assertEqual(kwargs["on_action"].executor.boards.stream_id, stream_id)
                self.assertEqual(kwargs["stream_ids"], frozenset({4}))
                lines = [line for line in logged.output if ":boards: channel" in line]
                self.assertEqual([line.split(":")[0] for line in lines], [said] if said else [])

    def test_listen_gives_ingress_the_workers_own_sentence_for_a_turn_that_waits(self) -> None:
        made: list[dict] = []

        class Seen(FakeListener):
            def __init__(self, **kwargs) -> None:
                made.append(kwargs)

        self.assertEqual(self.listen(seconds=0.2, listener=Seen), 0)
        (kwargs,) = made
        self.assertEqual(kwargs["ingress"].worker_wait, kwargs["on_action"].executor.workers.waiting_line)
        self.assertEqual(kwargs["ingress"].person_wrote, kwargs["on_action"].executor.person_wrote)

    def test_two_bots_that_differ_in_the_state_directory_alone_do_not_run_on_one_data_directory(self) -> None:
        from dataclasses import replace
        other, holder = self.hold_in_child(self.settings.data_dir)
        with mock.patch.object(main_module, "require_ready"), \
                mock.patch.object(main_module, "connect", side_effect=AssertionError("must not connect")), \
                mock.patch.object(main_module, "release_state_lock", wraps=main_module.release_state_lock) as released, \
                self.assertLogs("coding_wand", "ERROR") as logged:
            status = main_module.cmd_listen(self.settings, None)
        self.assertEqual(status, main_module.LOCKED_EXIT_STATUS)
        self.assertEqual(released.call_count, 1)
        self.assertIn(f"another Bot is running on the data directory {self.settings.data_dir} (pid {holder})", logged.output[0])
        self.assertIn("WAND_DATA_DIR", logged.output[0])
        other.kill()
        other.wait()
        self.assertEqual(self.listen(seconds=0.2), 0)
        for directory in (self.settings.state_dir, self.settings.data_dir):
            again = main_module.hold_state_lock(directory)
            self.assertIsNotNone(again, directory)
            main_module.release_state_lock(again)
        self.settings = replace(self.settings, data_dir=self.settings.state_dir)
        self.assertEqual(self.listen(seconds=0.2), 0)

    def test_the_lock_is_one_per_state_directory(self) -> None:
        lock = main_module.hold_state_lock(self.settings.state_dir)
        self.addCleanup(lock.close)
        self.assertEqual((self.settings.state_dir / main_module.LOCK_NAME).read_text().strip(), str(os.getpid()))
        self.assertIsNone(main_module.hold_state_lock(self.settings.state_dir))
        other = main_module.hold_state_lock(self.root / "other-state")
        self.assertIsNotNone(other)
        other.close()
        main_module.release_state_lock(lock)
        again = main_module.hold_state_lock(self.settings.state_dir)
        self.assertIsNotNone(again)
        main_module.release_state_lock(again)

    @unittest.skipIf(os.name == "nt", "fcntl is POSIX-only; Windows locks with msvcrt.locking")
    def test_a_file_system_without_locks_does_not_keep_the_bot_from_starting(self) -> None:
        import errno
        import fcntl
        with mock.patch.object(fcntl, "flock", side_effect=OSError(errno.ENOLCK, "No locks available")), \
                self.assertLogs("coding_wand", "WARNING") as logged:
            lock = main_module.hold_state_lock(self.settings.state_dir)
        self.assertIsNotNone(lock)
        lock.close()
        self.assertIn("starting without the one-Bot check", logged.output[0])

    def test_a_launcher_already_gone_does_not_start_at_all(self) -> None:
        with mock.patch.object(main_module, "require_ready"), \
                mock.patch.object(main_module, "connect", side_effect=AssertionError("must not connect")), \
                mock.patch.dict(os.environ, {"WAND_PARENT_PID": f"{os.getppid()},{gone_pid()}"}), \
                self.assertLogs("coding_wand", "WARNING") as logged:
            status = main_module.cmd_listen(self.settings, None)
        self.assertEqual(status, 0)
        self.assertIn("is gone; not starting", logged.output[0])
        self.assertFalse((self.settings.state_dir / main_module.LOCK_NAME).exists())

    def test_a_launcher_that_goes_while_listening_ends_listen_as_sigterm_does_not_as_a_restart(self) -> None:
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(lambda: (child.kill(), child.wait()))
        timer = threading.Timer(0.3, lambda: (child.kill(), child.wait()))
        timer.start()
        self.addCleanup(timer.cancel)
        with self.assertLogs("coding_wand", "WARNING") as logged:
            status = self.listen(str(child.pid))
        self.assertEqual(status, 0)
        self.assertIn("is gone; shutting down", "\n".join(logged.output))


class ParentWatchTests(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "on Windows os.kill(pid, 0) is no probe: it ends the process it names "
                     "(which is why the Bot asks kernel32 there)")
    def test_posix_reads_a_real_process(self) -> None:
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(lambda: (child.kill(), child.wait()))
        self.assertTrue(main_module.pid_alive(child.pid, windows=False))
        child.kill()
        child.wait()
        self.assertFalse(main_module.pid_alive(child.pid, windows=False))
        with mock.patch.object(main_module.os, "kill", side_effect=PermissionError):
            self.assertTrue(main_module.pid_alive(1, windows=False))

    def test_windows_asks_kernel32_and_never_signals(self) -> None:
        class Kernel32:
            def __init__(self, handle, wait=0x102) -> None:
                self.handle, self.wait, self.closed = handle, wait, []

            def OpenProcess(self, access, inherit, pid):
                self.access = access
                return self.handle

            def WaitForSingleObject(self, handle, milliseconds):
                return self.wait

            def CloseHandle(self, handle):
                self.closed.append(handle)

        def check(kernel32: Kernel32, last_error: int = 0) -> bool:
            with mock.patch.object(main_module, "_kernel32", return_value=(kernel32, lambda: last_error)), \
                    mock.patch.object(main_module.os, "kill", side_effect=AssertionError("os.kill ends the process on Windows")):
                return main_module.pid_alive(4242, windows=True)

        running = Kernel32(handle=77)
        self.assertTrue(check(running))
        self.assertEqual((running.access, running.closed), (0x00101000, [77]))
        ended = Kernel32(handle=78, wait=0)
        self.assertFalse(check(ended))
        self.assertEqual(ended.closed, [78])
        self.assertTrue(check(Kernel32(handle=None), last_error=5))
        self.assertFalse(check(Kernel32(handle=None), last_error=87))

    def test_the_watch_ends_listen_when_the_launcher_goes(self) -> None:
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(lambda: (child.kill(), child.wait()))
        stop = threading.Event()
        thread = main_module.watch_parent(stop, str(child.pid), interval=0.05)
        self.assertIsNotNone(thread)
        self.assertFalse(stop.wait(0.3))
        with self.assertLogs("coding_wand", "WARNING"):
            child.kill()
            child.wait()
            self.assertTrue(stop.wait(5))
        thread.join(5)

    def test_any_one_of_several_launcher_processes_going_ends_listen(self) -> None:
        loop, host = (subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"]) for _ in range(2))
        self.addCleanup(lambda: [(child.kill(), child.wait()) for child in (loop, host)])
        stop = threading.Event()
        with self.assertLogs("coding_wand", "INFO") as logged:
            thread = main_module.watch_parent(stop, f"{loop.pid},{host.pid}", interval=0.05)
            self.assertFalse(stop.wait(0.3))
            host.kill()
            host.wait()
            self.assertTrue(stop.wait(5))
        thread.join(5)
        self.assertIn(f"watching the launcher (pid {loop.pid}, {host.pid})", logged.output[0])
        self.assertIn(f"the launcher (pid {host.pid}) is gone", logged.output[-1])

    def test_unset_or_unusable_values_watch_nothing(self) -> None:
        stop = threading.Event()
        self.assertIsNone(main_module.watch_parent(stop, None))
        self.assertIsNone(main_module.watch_parent(stop, ""))
        for value in ("launcher", str(os.getpid()), "0"):
            with self.subTest(value=value), self.assertLogs("coding_wand", "WARNING"):
                self.assertIsNone(main_module.watch_parent(stop, value))
        self.assertFalse(stop.is_set())


class WindowsTaskScripts(unittest.TestCase):

    def test_the_task_gives_run_bot_only_words_it_takes(self) -> None:
        folder = Path(__file__).resolve().parent.parent / "deploy" / "windows"
        task, loop = ((folder / name).read_text(encoding="utf-8") for name in ("install-task.ps1", "run-bot.ps1"))
        self.assertTrue(task.isascii() and loop.isascii())
        taken = set(re.findall(r"^    \[string\]\$(\w+) = ", loop, flags=re.M))
        given = re.findall(r' -(\w+) `"\$\1`"', task)
        self.assertEqual(given, ["Repo", "EnvFile", "LogFile"])
        self.assertLessEqual(set(given), taken)
        self.assertIn('if (-not $PSBoundParameters.ContainsKey("TaskName")) { throw', task)
        self.assertIn('$LogFile = Join-Path $logs "$TaskName.log"', task)


if __name__ == "__main__":
    unittest.main()
