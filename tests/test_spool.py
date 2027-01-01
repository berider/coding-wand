from __future__ import annotations

import contextlib
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from coding_wand import spool


class SpoolTests(unittest.TestCase):

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        self.root = self.tmp / "send"
        self.session = self.root / "session-1"
        self.session.mkdir(parents=True)

    def test_a_session_is_a_real_directory_and_what_waits_is_listed_oldest_first(self) -> None:
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "notes.say").write_text("somebody's file that happens to end so")
        (self.root / "linked").symlink_to(elsewhere, target_is_directory=True)
        (self.root / "a-file").write_text("no directory")
        other = self.root / "session-2"
        other.mkdir()
        (self.session / "20261222-2.say").write_text("b")
        (other / "20261222-1.say").write_text("a")
        (other / "20261222-3.other").write_text("c")
        self.assertEqual(sorted(path.name for path in spool.folders(self.root)), ["session-1", "session-2"])
        self.assertEqual([path.name for path in spool.waiting(self.root, ".say")], ["20261222-1.say", "20261222-2.say"])
        self.assertEqual(spool.folders(self.tmp / "none"), [])
        self.assertEqual(spool.waiting(self.tmp / "none", ".say"), [])

    def test_only_a_regular_file_of_a_sane_size_is_read_and_never_waited_for(self) -> None:
        outside = self.tmp / "outside.txt"
        outside.write_text("not the spool's")
        plain = self.session / "a"
        plain.write_bytes(b"12345")
        self.assertEqual(spool.read(plain, 5), b"12345")
        self.assertIsNone(spool.read(plain, 4))
        self.assertTrue(spool.plain(plain))
        link = self.session / "b"
        link.symlink_to(outside)
        folder = self.session / "c"
        folder.mkdir()
        for other in (link, folder, self.session / "gone"):
            self.assertIsNone(spool.read(other, 100), other.name)
            self.assertFalse(spool.plain(other), other.name)
        fifo = self.session / "d"
        os.mkfifo(fifo)
        self.assertFalse(spool.plain(fifo))
        result: list = []
        thread = threading.Thread(target=lambda: result.append(spool.read(fifo, 100)), daemon=True)
        thread.start()
        thread.join(5)
        self.assertFalse(thread.is_alive(), "the Bot waits on a FIFO")
        self.assertEqual(result, [None])

    def test_dropping_removes_the_thing_itself_and_an_empty_directory_in_its_place(self) -> None:
        outside = self.tmp / "outside.txt"
        outside.write_text("kept")
        link = self.session / "a"
        link.symlink_to(outside)
        empty, full = self.session / "b", self.session / "c"
        empty.mkdir()
        full.mkdir()
        (full / "x").write_text("x")
        self.assertTrue(spool.drop(link))
        self.assertEqual(outside.read_text(), "kept")
        self.assertTrue(spool.drop(empty))
        self.assertTrue(spool.drop(self.session / "gone"))
        self.assertFalse(spool.drop(full))
        self.assertEqual([path.name for path in self.session.iterdir()], ["c"])

    def test_the_sweep_takes_what_is_old_and_carries_one_of_the_suffixes(self) -> None:
        now = time.time()
        old = now - 500
        names = ("a.say", "b.say-answer", ".x.say-tmp", "c.usage-ask", "d.json", "young.say")
        for name in names:
            (self.session / name).write_text("x")
            if name != "young.say":
                os.utime(self.session / name, (old, old))
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "e.say").write_text("x")
        os.utime(elsewhere / "e.say", (old, old))
        (self.root / "linked").symlink_to(elsewhere, target_is_directory=True)
        self.assertEqual(spool.sweep(self.root, (".say", ".say-answer", ".say-tmp"), 100, now=now), 3)
        self.assertEqual(sorted(path.name for path in self.session.iterdir()), ["c.usage-ask", "d.json", "young.say"])
        self.assertTrue((elsewhere / "e.say").exists())
        self.assertEqual(spool.sweep(self.tmp / "none", (".say",), 100), 0)


if __name__ == "__main__":
    unittest.main()


@contextlib.contextmanager
def without_posix_open_flags():
    saved = {name: getattr(os, name) for name in ("O_NOFOLLOW", "O_NONBLOCK") if hasattr(os, name)}
    for name in saved:
        delattr(os, name)
    try:
        yield
    finally:
        for name, value in saved.items():
            setattr(os, name, value)


class WindowsWrapperTests(unittest.TestCase):

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)

    def test_off_windows_only_the_shell_wrapper_as_before(self) -> None:
        script = self.tmp / "send_spool.py"
        script.write_text("")
        wrapper = spool.install(self.tmp / "bin", "agent-send", script, python="/venv/bin/python", windows=False)
        self.assertEqual(wrapper.read_bytes(), f'#!/bin/sh\nexec "/venv/bin/python" -I "{script.resolve()}" "$@"\n'.encode())
        self.assertEqual([path.name for path in wrapper.parent.iterdir()], ["agent-send"])
        self.assertEqual(spool.wrapper_env(windows=False), {})

    def test_the_former_name_is_put_beside_the_command_and_says_which_name_was_called(self) -> None:
        script = self.tmp / "say_spool.py"
        script.write_text("")
        for windows, utf8 in ((False, ""), (True, "-X utf8 ")):
            bin_dir = self.tmp / f"bin-{windows}"
            wrapper = spool.install(bin_dir, "agent-say", script, former="zcb-say", python="/venv/bin/python", windows=windows)
            self.assertEqual(wrapper, bin_dir / "agent-say")
            self.assertEqual(sorted(path.name for path in bin_dir.iterdir()),
                             ["agent-say", "agent-say.cmd", "zcb-say", "zcb-say.cmd"] if windows else ["agent-say", "zcb-say"])
            self.assertEqual(wrapper.read_text(), f'#!/bin/sh\nexec "/venv/bin/python" {utf8}-I "{script.resolve()}" "$@"\n')
            self.assertEqual((bin_dir / "zcb-say").read_text(),
                             f'#!/bin/sh\nexec "/venv/bin/python" {utf8}-X called=zcb-say -I "{script.resolve()}" "$@"\n')
            self.assertEqual((bin_dir / "zcb-say").stat().st_mode, wrapper.stat().st_mode)
        new, before = ((bin_dir / f"{name}.cmd").read_bytes().decode("ascii") for name in ("agent-say", "zcb-say"))
        self.assertNotIn("called", new)
        self.assertIn('"%ZCB_PYTHON%" -X utf8 -X called=zcb-say -I "%ZCB_COMMANDS_DIR%\\say_spool.py" %*\r\n', before)
        self.assertEqual(before.replace("-X called=zcb-say ", "").replace("zcb-say", "agent-say"), new)

    def test_every_command_runs_under_both_names_and_speaks_of_itself_by_the_one_called(self) -> None:
        import subprocess
        from coding_wand import say_spool, send_spool, tell_spool, usage_spool, work_spool
        from coding_wand.__main__ import _task_commands
        bin_dir = _task_commands(self.tmp / "bin")
        env = {name: value for name, value in os.environ.items() if name not in (send_spool.SEND_ENV, send_spool.LANGUAGE_ENV)}
        for module, asking in ((send_spool, ["x.png"]), (say_spool, ["hi"]), (tell_spool, ["--list"]), (usage_spool, []), (work_spool, ["list"])):
            kind = module.COMMAND.removeprefix("agent-")
            self.assertEqual((module.COMMAND, module.FORMER), (f"agent-{kind}", f"zcb-{kind}"))
            shown = {}
            for name in (module.COMMAND, module.FORMER):
                shown[name] = subprocess.run([str(bin_dir / name), "--help"], env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual((shown[name].returncode, shown[name].stderr), (0, ""))
                refused = subprocess.run([str(bin_dir / name), *asking], env=env, capture_output=True, text=True, timeout=60,
                                         stdin=subprocess.DEVNULL)
                self.assertEqual((refused.returncode, refused.stdout), (2, ""), name)
                self.assertTrue(refused.stderr.startswith(f"{name}：没有 ZCB_SEND_DIR"), refused.stderr)
            self.assertEqual(shown[module.COMMAND].stdout, module.USAGE.format(called=module.COMMAND) + "\n")
            self.assertTrue(shown[module.COMMAND].stdout.startswith(f"用法：{module.COMMAND}"))
            self.assertNotIn("zcb-", shown[module.COMMAND].stdout)
            self.assertEqual(shown[module.FORMER].stdout, module.USAGE.format(called=module.FORMER) + "\n")

    def test_on_windows_a_cmd_beside_it_ascii_crlf_paths_from_the_environment(self) -> None:
        script = self.tmp / "src dir" / "say_spool.py"
        script.parent.mkdir()
        script.write_text("")
        bin_dir = self.tmp / "用户 张三" / "bin"
        python = r"C:\Users\张三\my coding bot\.venv\Scripts\python.exe"
        wrapper = spool.install(bin_dir, "agent-say", script, python=python, windows=True)
        self.assertEqual(sorted(path.name for path in bin_dir.iterdir()), ["agent-say", "agent-say.cmd"])
        self.assertIn(python, wrapper.read_text(encoding="utf-8"))
        self.assertEqual(wrapper.read_text(encoding="utf-8"),
                         f'#!/bin/sh\nexec "{python}" -X utf8 -I "{script.resolve()}" "$@"\n')
        raw = (bin_dir / "agent-say.cmd").read_bytes()
        raw.decode("ascii")
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        self.assertTrue(raw.endswith(b"\r\n"))
        text = raw.decode("ascii")
        self.assertIn('"%ZCB_PYTHON%" -X utf8 -I "%ZCB_COMMANDS_DIR%\\say_spool.py" %*', text)
        self.assertIn("if not defined ZCB_PYTHON goto missing", text)
        self.assertEqual(spool.wrapper_env(windows=True, python=python),
                         {"ZCB_PYTHON": python, "ZCB_COMMANDS_DIR": str(Path(spool.__file__).resolve().parent)})
        before = (bin_dir / "agent-say.cmd").stat().st_mtime_ns
        time.sleep(0.01)
        spool.install(bin_dir, "agent-say", script, python=python, windows=True)
        self.assertEqual((bin_dir / "agent-say.cmd").stat().st_mtime_ns, before)

    def test_every_command_names_its_own_module_in_its_cmd(self) -> None:
        from coding_wand import board_spool, say_spool, send_spool, tell_spool, usage_spool, work_spool
        real = spool.install
        for module in (send_spool, say_spool, tell_spool, usage_spool, work_spool, board_spool):
            with mock.patch.object(spool, "install", side_effect=lambda *args, **kwargs: real(*args, **kwargs, windows=True)):
                module.install(self.tmp / "bin")
            text = (self.tmp / "bin" / f"{module.COMMAND}.cmd").read_text(encoding="ascii")
            self.assertIn(f"\\{Path(module.__file__).name}\" %*", text)
            if module is not board_spool:
                before = (self.tmp / "bin" / f"{module.FORMER}.cmd").read_text(encoding="ascii")
                self.assertIn(f"-X called={module.FORMER} -I \"%ZCB_COMMANDS_DIR%\\{Path(module.__file__).name}\" %*", before)
            self.assertTrue(Path(spool.wrapper_env(windows=True)["ZCB_COMMANDS_DIR"], Path(module.__file__).name).is_file())

    def test_the_spool_is_read_without_the_posix_flags(self) -> None:
        path = self.tmp / "a.json"
        path.write_bytes(b'{"text": "a\\r\\nb"}\r\n')
        with without_posix_open_flags():
            self.assertFalse(hasattr(os, "O_NOFOLLOW"))
            self.assertEqual(spool.read(path, 100), b'{"text": "a\\r\\nb"}\r\n')

    def test_each_bots_side_writes_and_reads_its_files_without_the_posix_flags(self) -> None:
        import json
        from coding_wand import board_spool, say_spool, tell, tell_spool, work_spool
        folder = self.tmp / "send" / "session-1"
        folder.mkdir(parents=True)
        with without_posix_open_flags():
            for module, request, args, expected in (
                (say_spool, {"text": "答：好"}, ("",), ""),
                (tell_spool, {"to": "前端", "text": "好"}, (True, "已提出"), {"ok": True, "text": "已提出"}),
                (work_spool, {"verb": "list"}, (True, "没有"), {"ok": True, "text": "没有"}),
                (board_spool, {"verb": "list"}, (True, "没有"), {"ok": True, "text": "没有", "state": "", "turn": ""}),
            ):
                ask = folder / f"x{module.ASK}"
                ask.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
                taken, said, *_ = module.take(ask)
                self.assertEqual(said, request["text"] if module is say_spool else request)
                self.assertTrue(module.answer(taken, *args), module.__name__)
                answer = taken.with_suffix(module.ANSWER).read_text(encoding="utf-8")
                self.assertEqual(answer if isinstance(expected, str) else json.loads(answer), expected)
            proposals = tell.Proposals(self.tmp / "tell")
            number = proposals.new_number()
            record = {"number": number, "owner": 8, "state": "open", "text": "第一行\n第二行", "from_session": "a",
                      "to_session": "b", "from_name": "甲", "to_name": "乙"}
            proposals.save(record)
            self.assertEqual(proposals.get(number), record)
