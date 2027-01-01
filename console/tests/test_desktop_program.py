
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import ORIGIN

REPO = Path(__file__).resolve().parents[2]
if str(REPO / "src") not in sys.path:
    sys.path.insert(0, str(REPO / "src"))
PROGRAM = REPO / "deploy" / "console-desktop" / "console_desktop.py"
_spec = importlib.util.spec_from_file_location("console_desktop", PROGRAM)
desktop = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(desktop)

FAKE_KEY = "made-up-gemini-key-0123"


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = desktop.main(list(argv))
    return code, out.getvalue()


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="zcbd-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.instance = self.root / "inst"
        self.layout = desktop.Layout(self.instance)

    def cli(self, *argv: str, code: int = 0) -> str:
        got, said = run("--instance", str(self.instance), *argv)
        self.assertEqual(got, code, said)
        return said

    def setup_instance(self, *extra: str) -> str:
        return self.cli("setup", "--origin", ORIGIN, "--no-env", "--phone-port", "0", "--bot-port", "0", *extra)


class Places(unittest.TestCase):
    def test_the_instance_under_the_users_own_data_directory(self) -> None:
        home = Path("/home/ada")
        self.assertEqual(desktop.default_instance(system="win32", env={"LOCALAPPDATA": "C:/Users/ada/AppData/Local"},
                                                  home=home), Path("C:/Users/ada/AppData/Local/coding-wand-console"))
        self.assertEqual(desktop.default_instance(system="darwin", env={}, home=home),
                         home / "Library" / "Application Support" / "coding-wand-console")
        self.assertEqual(desktop.default_instance(system="linux", env={}, home=home), home / ".local/share/coding-wand-console")
        self.assertEqual(desktop.default_instance(system="linux", env={"XDG_DATA_HOME": "/x"}, home=home), Path("/x/coding-wand-console"))
        with tempfile.TemporaryDirectory(prefix="zcbd-") as tmp:
            for system, env, base in (("win32", {"LOCALAPPDATA": f"{tmp}/local"}, Path(tmp) / "local"),
                                      ("darwin", {}, Path(tmp) / "Library" / "Application Support"),
                                      ("linux", {}, Path(tmp) / ".local" / "share")):
                self.assertEqual(desktop.default_instance(system=system, env=env, home=Path(tmp)), base / "coding-wand-console")
                (base / "zcb-console").mkdir(parents=True)
                self.assertEqual(desktop.default_instance(system=system, env=env, home=Path(tmp)), base / "zcb-console")
            from coding_wand.config import own_directory
            for name in ("coding-wand",
                         ):
                (Path(tmp) / ".config" / name).mkdir(parents=True)
                self.assertEqual(desktop.bot_settings(Path(tmp)), Path(tmp) / ".config" / name / "config.env")
                self.assertEqual(own_directory(Path(tmp) / ".config"), Path(tmp) / ".config" / name)
        self.assertEqual(desktop.default_instance(system="win32", env={"ZCB_CONSOLE_HOME": "/elsewhere"}, home=home),
                         Path("/elsewhere"), "its name before the rename")
        self.assertEqual(desktop.default_instance(system="win32", env={"WAND_CONSOLE_HOME": "/elsewhere"}, home=home),
                         Path("/elsewhere"))

    def test_the_repositorys_python(self) -> None:
        self.assertEqual(desktop.venv_python(Path("/r"), windows=True), Path("/r/.venv/Scripts/python.exe"))
        self.assertEqual(desktop.venv_python(Path("/r"), windows=False), Path("/r/.venv/bin/python"))


    def test_help_and_a_wrong_command_print_the_usage_line_and_the_commands(self) -> None:
        for argv, code in (([], 0), (["help"], 0), (["--help"], 0), (["nonsense"], 2)):
            with self.subTest(argv=argv):
                with mock.patch.object(desktop, "default_instance", return_value=Path("/nowhere/coding-wand-console")):
                    got, out = run(*argv)
                self.assertEqual(got, code)
                self.assertIn("COMMAND ...", out)
                for command in ("setup --origin", "add-person", "add-user", "buttons FILE", "start | stop | status",
                                "run service | run bot"):
                    self.assertIn(command, out)
                self.assertNotIn("Standard library only", out)

class Setup(Base):
    def test_settings_under_their_old_names_are_taken_as_under_the_new(self) -> None:
        from coding_wand.config import load_env_file, new_names

        copied = ("WAND_WORKSPACE_ROOTS=/srv/code\nexport WAND_CLAUDE_MODEL=opus\nWAND_KEYFILE=/old/keyfile\n"
                  "WAND_ALLOWED_USER_IDS=8\nWAND_WATCH_UNITS=backup.service\nWAND_PRICES_FILE=/old/table.json\n")
        read = []
        for text in (copied, copied.replace("WAND_", "ZCB_")):
            env, taken = desktop.bot_env_text(self.layout, text, [], Path("/old/prices.json"))
            path = self.root / "read.env"
            path.write_text(env, encoding="utf-8")
            values, twice = new_names(load_env_file(path))
            self.assertEqual((taken, twice), (3, ()))
            read.append(values)
        self.assertEqual(*read)
        self.assertEqual((read[0]["WAND_ALLOWED_USER_IDS"].split(",")[0], read[0]["WAND_PRICES_FILE"]), ("10", "/old/table.json"))
        self.assertNotIn("WAND_WATCH_UNITS", read[0])

    def test_the_bot_beside_the_page_speaks_the_pages_language(self) -> None:
        def named(text: str) -> list[str]:
            return [line for line in text.splitlines() if "DEFAULT_LANGUAGE" in line]

        self.assertEqual(named(desktop.bot_env_text(self.layout, None, [], None, "zh")[0]), ["WAND_DEFAULT_LANGUAGE=zh"])
        self.assertEqual(named(desktop.bot_env_text(self.layout, None, [], None)[0]), [])
        for own in ("WAND_DEFAULT_LANGUAGE=en", "export ZCB_DEFAULT_LANGUAGE=en"):
            self.assertEqual(named(desktop.bot_env_text(self.layout, own + "\n", [], None, "zh")[0]), [own])
        self.setup_instance("--language", "zh")
        self.assertEqual(named(self.layout.bot_env.read_text(encoding="utf-8")), ["WAND_DEFAULT_LANGUAGE=zh"])
        self.assertFalse(desktop.bot_speaks_the_pages_language(self.layout))
        before = self.layout.bot_env.read_text(encoding="utf-8").replace("WAND_DEFAULT_LANGUAGE=zh\n", "")
        self.layout.bot_env.write_text(before, encoding="utf-8")
        self.assertTrue(desktop.bot_speaks_the_pages_language(self.layout))
        self.assertEqual(self.layout.bot_env.read_text(encoding="utf-8"), before + "WAND_DEFAULT_LANGUAGE=zh\n")
        self.assertFalse(desktop.bot_speaks_the_pages_language(self.layout))
        self.layout.bot_env.write_text(before + "WAND_DEFAULT_LANGUAGE=en\n", encoding="utf-8")
        self.assertFalse(desktop.bot_speaks_the_pages_language(self.layout))
        self.assertEqual(named(self.layout.bot_env.read_text(encoding="utf-8")), ["WAND_DEFAULT_LANGUAGE=en"])


    def test_setup_makes_the_four_parts_and_the_bots_settings(self) -> None:
        old = self.root / "old"
        old.mkdir()
        (old / "config.env").write_text(
            "# the existing instance\n"
            "WAND_WORKSPACE_ROOTS=/srv/code,/srv/notes\n"
            "export WAND_CLAUDE_MODEL=opus\n"
            "WAND_KEYFILE=/old/keyfile\n"
            "WAND_ALLOWED_USER_IDS=8\n"
            "WAND_WATCH_UNITS=backup.service\n"
            "WAND_BOARD_STREAM_ID=15\n"
            f"GEMINI_API_KEY={FAKE_KEY}\n"
            "SOMETHING_ELSE=1\n", encoding="utf-8")
        (old / "prices.json").write_text("{}")
        said = self.cli("setup", "--origin", ORIGIN, "--from-env", str(old / "config.env"))
        self.assertNotIn(FAKE_KEY, said)
        self.assertNotIn("/srv/code", said)
        self.assertIn("3 setting(s) taken", said)
        layout = self.layout
        config = json.loads(layout.config.read_text())
        self.assertEqual((config["public_origin"], config["client_ip_header"]), (ORIGIN, ""))
        self.assertFalse((layout.service / "keyfile").exists())
        rc = layout.keyfile.read_text()
        self.assertRegex(rc, r"key=\w{48}")
        self.assertNotIn(re.search(r"key=(\w+)", rc).group(1), said)
        env = layout.bot_env.read_text()
        lines = [line for line in env.splitlines() if not line.startswith("#")]
        self.assertEqual(lines[:3], ["WAND_WORKSPACE_ROOTS=/srv/code,/srv/notes", "export WAND_CLAUDE_MODEL=opus",
                                     f"GEMINI_API_KEY={FAKE_KEY}"])
        for wanted in (f"WAND_PRICES_FILE={old / 'prices.json'}", f"WAND_KEYFILE={layout.keyfile}",
                       "WAND_ALLOWED_STREAM_IDS=1", "WAND_ALLOWED_USER_IDS=" + ",".join(map(str, range(10, 30))),
                       f"WAND_STATE_DIR={layout.bot_state}", f"WAND_DATA_DIR={layout.bot_data}", "WAND_NATIVE_SLASH=1",
                       "WAND_CONSOLE_LINK=1", "WAND_MAX_UPLOAD_MB=50"):
            self.assertIn(wanted, lines)
        for gone in ("/old/keyfile", "WAND_ALLOWED_USER_IDS=8", "WAND_WATCH_UNITS", "WAND_BOARD_STREAM_ID", "SOMETHING_ELSE"):
            self.assertNotIn(gone, env)
        if os.name == "nt":
            return
        for path in (layout.bot_env, layout.keyfile):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600, path)
        for path in (layout.root, layout.etc, layout.bot_state, layout.bot_data, layout.logs, layout.run):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700, path)

    def test_the_language_word(self) -> None:
        import json
        self.setup_instance("--language", "zh")
        self.assertEqual(json.loads((self.layout.service / "config.json").read_text(encoding="utf-8"))["language"], "zh")
        self.tmp2 = tempfile.TemporaryDirectory(prefix="zcbd-")
        self.addCleanup(self.tmp2.cleanup)
        self.instance = Path(self.tmp2.name) / "inst"
        self.layout = desktop.Layout(self.instance)
        self.setup_instance()
        self.assertEqual(json.loads((self.layout.service / "config.json").read_text(encoding="utf-8"))["language"], "en")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as refused:
            run("--instance", str(self.root / "other"), "setup", "--origin", ORIGIN, "--no-env", "--language", "fr")
        self.assertEqual(refused.exception.code, 2)

    def test_the_bot_reads_the_settings_as_written(self) -> None:
        sys.path.insert(0, str(REPO / "src"))
        self.addCleanup(sys.path.remove, str(REPO / "src"))
        try:
            from coding_wand.config import load_env_file
        except ImportError as exc:
            self.skipTest(f"the Bot's code does not import here: {exc}")
        from coding_wand.config import _workspace_roots
        self.setup_instance("--root", "/srv/work", "--root", "/home/John Smith/code")
        values = load_env_file(self.layout.bot_env)
        self.assertEqual((values["WAND_KEYFILE"], values["WAND_WORKSPACE_ROOTS"], values["WAND_CONSOLE_LINK"]),
                         (str(self.layout.keyfile), "/srv/work,/home/John Smith/code", "1"))
        self.assertEqual(_workspace_roots(values["WAND_WORKSPACE_ROOTS"]),
                         (Path("/srv/work"), Path("/home/John Smith/code")))

    def test_refusals(self) -> None:
        said = self.cli("setup", "--origin", "http://console.example.test", "--no-env", code=1)
        self.assertIn("https", said)
        self.assertFalse(self.layout.config.exists())
        for bad in ("/srv/a,b", f"/srv/a{os.pathsep}b", "srv/relative"):
            said = self.cli("setup", "--origin", ORIGIN, "--no-env", "--root", bad, code=1)
            self.assertIn("a root is an absolute directory", said)
            self.assertFalse(self.layout.config.exists())
        self.setup_instance()
        self.assertIn("set up already", self.cli("setup", "--origin", ORIGIN, "--no-env", code=1))
        self.assertIn("run `setup` first", run("--instance", str(self.root / "none"), "status")[1])

    def test_a_store_python_is_warned_about_and_setup_goes_on(self) -> None:
        store = r"C:\Program Files\WindowsApps\PythonSoftwareFoundation.Python.3.12_3.12.10_x64__qbz5n2kfra8p0"
        self.assertIn("Microsoft Store", desktop.store_python_warning(windows=True, base_prefix=store))
        self.assertIsNone(desktop.store_python_warning(windows=True, base_prefix=r"C:\Python312"))
        self.assertIsNone(desktop.store_python_warning(windows=False, base_prefix="/opt/WindowsApps/x"))
        with mock.patch.object(desktop, "store_python_warning", return_value="WARNING: made up"):
            said = self.setup_instance()
        self.assertEqual(said.count("WARNING: made up"), 1)
        self.assertTrue(self.layout.set_up())

    def test_without_an_existing_instance(self) -> None:
        with mock.patch.object(Path, "home", lambda: self.root / "nohome"):
            said = self.cli("setup", "--origin", ORIGIN)
        self.assertIn("No existing Bot settings were copied", said)
        self.assertIn("No WAND_WORKSPACE_ROOTS", said)
        self.assertNotIn("WAND_WORKSPACE_ROOTS", self.layout.bot_env.read_text())


class HandedOn(Base):
    def test_the_service_and_login_commands_reach_the_instance(self) -> None:
        self.setup_instance()
        said = self.cli("add-person", "--auth-user", "1", "--name", "Ada", "--root", "/srv/work/ada",
                        "--root", "/home/Ada Smith/code")
        self.assertIn("person 10: Ada", said)
        self.assertIn("allows the ids 10 to 29", said)
        self.assertIn("/srv/work/ada, /home/Ada Smith/code", self.cli("list-people"))
        said = self.cli("add-user", "bob")
        self.assertTrue(self.layout.auth_db.exists())
        self.assertIn("bob", self.cli("list-users"))
        self.assertIn("local", self.cli("list-machines"))

    def test_add_machine_is_refused(self) -> None:
        self.setup_instance()
        said = self.cli("add-machine", "公司", "--keyfile", str(self.root / "w"), "--paths", "windows", code=1)
        self.assertIn("Linux server", said)
        self.assertFalse((self.root / "w").exists())
        self.assertNotIn("公司", self.cli("list-machines"))
        self.assertNotIn("add-machine", desktop.USAGE)

    def test_buttons(self) -> None:
        self.setup_instance()
        good = self.root / "b.json"
        good.write_text(json.dumps([{"label": "测试", "text": "跑一下测试"}], ensure_ascii=False), encoding="utf-8")
        self.assertIn("Installed: 1 button(s)", self.cli("buttons", str(good)))
        self.assertIn("跑一下测试", self.cli("buttons", "--show"))
        bad = self.root / "bad.json"
        bad.write_text('[{"label": "x"}]')
        self.assertIn("does not pass", self.cli("buttons", str(bad), code=1))
        self.assertIn("跑一下测试", (self.layout.service / "buttons.json").read_text(encoding="utf-8"))
        self.assertIn("Removed", self.cli("buttons", "--remove"))
        self.assertFalse((self.layout.service / "buttons.json").exists())
        self.assertEqual([p.name for p in self.layout.service.glob(".buttons-*")], [])


def fake(script: str) -> list[str]:
    return [sys.executable, "-c", script]


class Supervisor(Base):

    def setUp(self) -> None:
        super().setUp()
        self.layout.run.mkdir(parents=True)
        self.count = self.root / "count"

    def child(self, script: str):
        counting = f"import pathlib; p = pathlib.Path({str(self.count)!r}); p.write_text(str(int(p.read_text() or 0) + 1) if p.exists() else '1');"
        return lambda: (fake(counting + script), dict(os.environ), self.root)

    def starts(self) -> int:
        return int(self.count.read_text()) if self.count.exists() else 0

    def test_75_at_once_a_crash_after_a_wait_0_ends(self) -> None:
        script = "import sys; sys.exit({1: 75, 2: 3}.get(int(p.read_text()), 0))"
        began = time.monotonic()
        self.assertEqual(desktop.supervise(self.layout, "bot", command=self.child(script), retry_seconds=0.3), 0)
        self.assertEqual(self.starts(), 3)
        self.assertGreaterEqual(time.monotonic() - began, 0.3)
        log = (self.layout.logs / "bot-start.log").read_text()
        self.assertIn("exited with 75", log)
        self.assertIn("exited with 3", log)
        self.assertFalse(desktop.supervisor_running(self.layout, "bot"))

    def test_the_stop_file_ends_the_service_by_its_standard_input(self) -> None:
        marker = self.root / "ended"
        script = f"import sys; sys.stdin.read(); open({str(marker)!r}, 'w').write('stdin ended')"
        done: list[int] = []
        thread = threading.Thread(target=lambda: done.append(
            desktop.supervise(self.layout, "service", command=self.child(script))))
        thread.start()
        self.assertTrue(desktop._wait(lambda: desktop.read_pids(self.layout, "service")[1] > 0, 20),
                        "the supervisor never started its child")
        self.assertTrue(desktop.supervisor_running(self.layout, "service"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(desktop.supervise(self.layout, "service", command=self.child("")), 0)
        self.assertIn("runs already", out.getvalue())
        self.layout.stop_file("service").touch()
        thread.join(30)
        self.assertFalse(thread.is_alive())
        self.assertEqual((done, marker.read_text()), ([0], "stdin ended"))
        self.assertFalse(self.layout.stop_file("service").exists())
        self.assertFalse(desktop.supervisor_running(self.layout, "service"))

    @unittest.skipIf(os.name == "nt", "SIGTERM to the Bot is the POSIX way")
    def test_the_bot_gets_sigterm(self) -> None:
        marker = self.root / "ended"
        script = (f"import signal, sys, time; signal.signal(signal.SIGTERM, lambda *_: (open({str(marker)!r}, 'w')"
                  ".write('term'), sys.exit(0))); time.sleep(60)")
        stopping = threading.Event()
        thread = threading.Thread(target=desktop.supervise, args=(self.layout, "bot"),
                                  kwargs={"command": self.child(script), "stopping": stopping})
        thread.start()
        self.assertTrue(desktop._wait(lambda: desktop.read_pids(self.layout, "bot")[1] > 0, 20))
        time.sleep(0.5)
        stopping.set()
        thread.join(30)
        self.assertEqual(marker.read_text(), "term")

    def test_a_program_that_is_not_there_is_a_crash_not_the_end(self) -> None:
        stopping = threading.Event()
        command = lambda: ([str(self.root / "no-such-python")], dict(os.environ), self.root)
        thread = threading.Thread(target=desktop.supervise, args=(self.layout, "bot"),
                                  kwargs={"command": command, "stopping": stopping, "retry_seconds": 0.1})
        thread.start()
        log = self.layout.logs / "bot-start.log"
        self.assertTrue(desktop._wait(lambda: log.exists() and log.read_text().count("could not be started") >= 2, 20),
                        log.read_text() if log.exists() else "no log")
        stopping.set()
        thread.join(30)
        self.assertFalse(thread.is_alive())

    def test_the_child_commands(self) -> None:
        self.setup_instance()
        argv, env, cwd = desktop.child_command(self.layout, "bot", python="py")
        self.assertEqual(argv, [str(desktop.venv_python()), "-m", "coding_wand", "--env-file", str(self.layout.bot_env),
                                "--log-file", str(self.layout.logs / "bot.log"), "listen"])
        self.assertEqual((env["WAND_PARENT_PID"], env["PYTHONPATH"], env["PYTHONUTF8"], cwd),
                         (str(os.getpid()), str(REPO / "src"), "1", REPO))
        self.assertEqual(env["ZCB_PARENT_PID"], env["WAND_PARENT_PID"])
        argv, env, cwd = desktop.child_command(self.layout, "service", python="py")
        self.assertEqual(argv, ["py", str(PROGRAM), "--instance", str(self.layout.root), "_service"])

    def test_the_bot_gets_what_is_the_instances_own_from_its_settings_file_alone(self) -> None:
        from coding_wand.config import load_env_file, new_names

        self.setup_instance()
        theirs = {prefix + name[len("WAND_"):]: "/made/up/elsewhere" for name in desktop.OWN_KEYS for prefix in ("WAND_", "ZCB_")}
        with mock.patch.dict(os.environ, {**theirs, "WAND_CLAUDE_MODEL": "opus", "MADE_UP_OTHER": "1"}):
            _, env, _ = desktop.child_command(self.layout, "bot", python="py")
            _, service, _ = desktop.child_command(self.layout, "service", python="py")
        self.assertEqual(sorted(set(theirs) & set(env)), [])
        self.assertEqual((env["WAND_CLAUDE_MODEL"], env["MADE_UP_OTHER"]), ("opus", "1"))
        self.assertEqual(env["WAND_PARENT_PID"], str(os.getpid()))
        self.assertEqual(set(theirs) - set(service), set())
        own, _ = new_names(load_env_file(self.layout.bot_env))
        self.assertEqual((own["WAND_KEYFILE"], own["WAND_STATE_DIR"], own["WAND_DATA_DIR"]),
                         (str(self.layout.keyfile), str(self.layout.bot_state), str(self.layout.bot_data)))
        self.assertLessEqual({"WAND_KEYFILE", "WAND_STATE_DIR", "WAND_DATA_DIR"}, set(desktop.OWN_KEYS))


class Running(Base):

    def test_the_service_ends_when_its_standard_input_does(self) -> None:
        self.setup_instance()
        child = subprocess.Popen([sys.executable, str(PROGRAM), "--instance", str(self.instance), "_service"],
                                 stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self.addCleanup(lambda: child.poll() is None and child.kill())
        time.sleep(1.5)
        self.assertIsNone(child.poll(), "the service did not stay up")
        child.stdin.close()
        self.assertEqual(child.wait(30), 0)
        with child.stderr:
            self.assertIn(b"stopping", child.stderr.read())

    def test_start_status_stop(self) -> None:
        self.setup_instance()
        with self.layout.config.open() as handle:
            config = json.load(handle)
        with socket_port() as port:
            config["phone_port"] = port
        self.layout.config.write_text(json.dumps(config))
        self.addCleanup(self.kill_left)
        with mock.patch.object(desktop, "venv_python", lambda *a, **k: Path(sys.executable)):
            said = self.cli("start")
        self.assertIn("service: started", said)
        self.assertIn("bot: started", said)
        said = self.cli("status")
        self.assertRegex(said, r"service: running \(supervisor pid \d+, service pid \d+\); 127.0.0.1:\d+ answers")
        self.assertIn("bot: running", said)
        with mock.patch.object(desktop, "venv_python", lambda *a, **k: Path(sys.executable)):
            said = self.cli("start")
        self.assertEqual((said.count("runs already"), said.count("started")), (2, 0), said)
        said = self.cli("stop")
        self.assertIn("bot: stopped", said)
        self.assertIn("service: stopped", said)
        self.assertIn("service: not running", self.cli("status", code=3))

    def test_update_brings_the_checkouts_commit_up_and_records_it(self) -> None:
        head = desktop.checkout_head()
        if head is None:
            self.skipTest("this tree is no git checkout here")
        self.setup_instance()
        with self.layout.config.open() as handle:
            config = json.load(handle)
        with socket_port() as port:
            config["phone_port"] = port
        self.layout.config.write_text(json.dumps(config))
        self.addCleanup(self.kill_left)
        installs = []
        with mock.patch.object(desktop, "venv_python", lambda *a, **k: Path(sys.executable)), \
                mock.patch.object(desktop, "checkout_changes", lambda *a, **k: []), \
                mock.patch.object(desktop, "run_install", lambda: installs.append(1) or 0), \
                mock.patch.object(desktop.shutil, "which", lambda name: "/made/up/uv"):
            self.cli("start")
            self.assertEqual(desktop.recorded_version(self.layout), head)
            said = self.cli("status")
            self.assertIn(f"version: {head[:12]}", said)
            self.assertNotIn("an update is waiting", said)
            self.assertIn("nothing to do", self.cli("update"))
            self.assertEqual(installs, [])
            desktop.record_version(self.layout, "0" * 40)
            self.assertIn("an update is waiting: run `update`", self.cli("status"))
            said = self.cli("update")
        self.assertIn(f"updating from 000000000000 to {head[:12]}", said)
        self.assertLess(said.index("service: stopped"), said.index("service: started"))
        self.assertIn(f"now runs {head[:12]}", said)
        self.assertEqual(installs, [1], said)
        self.assertEqual(desktop.recorded_version(self.layout), head)
        self.assertRegex(self.cli("status"), r"service: running .* answers")
        self.cli("stop")

    def kill_left(self) -> None:
        for part in ("service", "bot"):
            for pid in desktop.read_pids(self.layout, part):
                if pid > 0 and desktop.pid_alive(pid):
                    with contextlib.suppress(OSError):
                        os.kill(pid, 9)


def git_repo(where: Path) -> str:
    def git(*words: str) -> None:
        subprocess.run(["git", "-C", str(where), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *words],
                       check=True, capture_output=True)
    (where / "console").mkdir(parents=True)
    (where / "console" / "a.py").write_text("a\n")
    (where / "console" / "old.py").write_text("old\n")
    (where / "README.md").write_text("r\n")
    (where / "pyproject.toml").write_text('[project]\nname = "x"\ndependencies = ["b>=1", "a"]\n')
    git("init", "-q")
    git("add", "-A")
    git("commit", "-q", "-m", "one")
    return desktop.git("rev-parse", "HEAD", repo=where).strip()


class Checkout(Base):
    def setUp(self) -> None:
        super().setUp()
        if shutil.which("git") is None:
            self.skipTest("no git here")
        self.repo = self.root / "repo"
        self.head = git_repo(self.repo)

    def test_the_commit_and_the_changes_in_what_the_console_runs_from(self) -> None:
        self.assertEqual(desktop.checkout_head(self.repo), self.head)
        self.assertEqual(desktop.checkout_changes(self.repo), [])
        (self.repo / "README.md").write_text("changed\n")
        (self.repo / "console" / "new.py").write_text("untracked\n")
        self.assertEqual(desktop.checkout_changes(self.repo), [])
        (self.repo / "console" / "a.py").write_text("changed\n")
        subprocess.run(["git", "-C", str(self.repo), "mv", "console/old.py", "console/moved.py"], check=True)
        self.assertEqual(sorted(desktop.checkout_changes(self.repo)), ["console/a.py", "console/moved.py"])

    def test_no_checkout(self) -> None:
        plain = self.root / "plain"
        plain.mkdir()
        with mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": str(self.root)}):
            self.assertIsNone(desktop.checkout_head(plain))
            self.assertIsNone(desktop.checkout_changes(plain))

    def test_the_dependency_list(self) -> None:
        text = (self.repo / "pyproject.toml").read_text()
        self.assertEqual(desktop.dependencies(text), ["a", "b>=1"])
        self.assertEqual(desktop.dependencies(text.replace('"a"]', '"a"]  # same')), ["a", "b>=1"])
        self.assertIsNone(desktop.dependencies("not toml ["))
        self.assertIsNone(desktop.dependencies(None))
        self.assertIsNone(desktop.dependencies('[project]\nname = "x"\n'))


class Version(Base):
    def test_recorded_as_the_service_reads_it(self) -> None:
        self.instance.mkdir()
        self.assertIsNone(desktop.recorded_version(self.layout))
        desktop.record_version(self.layout, "a" * 40)
        self.assertEqual(self.layout.version.read_bytes(), b"a" * 40 + b"\n")
        sys.path.insert(0, str(REPO / "console"))
        from zcb_console.release import Release
        self.assertEqual(Release(self.root / "r", version_path=self.layout.version,
                                 status_path=self.layout.release_status).installed(), "a" * 40)
        desktop.record_version(self.layout, None)
        self.assertFalse(self.layout.version.exists())
        self.layout.version.write_text("not a commit\n")
        self.assertIsNone(desktop.recorded_version(self.layout))

    def test_status_says_an_update_waits(self) -> None:
        self.setup_instance()
        desktop.record_version(self.layout, "a" * 40)
        with mock.patch.object(desktop, "checkout_head", lambda *a, **k: "b" * 40):
            said = self.cli("status", code=3)
        self.assertIn("version: aaaaaaaaaaaa (the last one the service ran)", said)
        self.assertIn("checkout: at bbbbbbbbbbbb: an update is waiting: run `update`", said)
        with mock.patch.object(desktop, "checkout_head", lambda *a, **k: "a" * 40):
            self.assertNotIn("checkout:", self.cli("status", code=3))
        with mock.patch.object(desktop, "checkout_head", lambda *a, **k: None):
            self.assertIn("checkout: not a git checkout", self.cli("status", code=3))


OLD, NEW = "a" * 40, "b" * 40
PYPROJECT = '[project]\nname = "x"\ndependencies = ["a"]\n'


class Update(Base):

    def setUp(self) -> None:
        super().setUp()
        self.setup_instance()
        desktop.record_version(self.layout, OLD)
        self.calls: list[str] = []
        self.old_pyproject = PYPROJECT
        self.stop_code = 0
        self.install_code = 0
        self.start_fails = False
        self.running = False

        def start(layout, **_):
            self.calls.append("start")
            if self.start_fails:
                raise desktop.Failed("the service started but does not answer on 127.0.0.1:1; see LOGS")
            desktop.record_version(layout, NEW)
            return 0

        def stop(layout):
            self.calls.append("stop")
            return self.stop_code

        patches = {
            "checkout_head": lambda *a, **k: NEW,
            "checkout_changes": lambda *a, **k: [],
            "git": lambda *words, **k: self.old_pyproject if words == ("show", f"{OLD}:pyproject.toml") else None,
            "cmd_stop": stop, "cmd_start": start,
            "run_install": lambda: self.calls.append("install") or self.install_code,
            "supervisor_running": lambda *a: self.running,
        }
        for name, value in patches.items():
            patcher = mock.patch.object(desktop, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        which = mock.patch.object(desktop.shutil, "which", lambda name: "/made/up/uv")
        which.start()
        self.addCleanup(which.stop)
        self.repo_pyproject = PYPROJECT
        reading = mock.patch.object(desktop, "checkout_pyproject", lambda *a, **k: self.repo_pyproject)
        reading.start()
        self.addCleanup(reading.stop)

    def test_same_dependencies_no_install(self) -> None:
        said = self.cli("update")
        self.assertEqual(self.calls, ["stop", "start"])
        self.assertIn("updating from aaaaaaaaaaaa to bbbbbbbbbbbb", said)
        self.assertIn("now runs bbbbbbbbbbbb", said)
        self.assertNotIn("NOTE", said)

    def test_changed_dependencies_install_between_stop_and_start(self) -> None:
        self.repo_pyproject = PYPROJECT.replace('["a"]', '["a", "c>=2"]')
        said = self.cli("update")
        self.assertEqual(self.calls, ["stop", "install", "start"])
        self.assertIn("the dependency list changed: uv pip install --python", said)

    def test_unknown_version_installs_to_be_sure(self) -> None:
        desktop.record_version(self.layout, None)
        said = self.cli("update")
        self.assertEqual(self.calls, ["stop", "install", "start"])
        self.assertIn("the version that ran is not known", said)

    def test_refusals_change_nothing(self) -> None:
        with mock.patch.object(desktop, "checkout_head", lambda *a, **k: None):
            said = self.cli("update", code=1)
        self.assertIn("is not a git checkout, or git is not found: nothing was changed. To update by hand", said)
        with mock.patch.object(desktop, "checkout_changes", lambda *a, **k: ["console/a.py", "src/b.py"]):
            said = self.cli("update", code=1)
        self.assertIn("not committed", said)
        self.assertIn("\n  console/a.py\n  src/b.py", said)
        self.repo_pyproject = PYPROJECT.replace('["a"]', '["c"]')
        with mock.patch.object(desktop.shutil, "which", lambda name: None):
            said = self.cli("update", code=1)
        self.assertIn("needs uv, which is not found: nothing was changed", said)
        self.assertEqual(self.calls, [])
        self.assertEqual(desktop.recorded_version(self.layout), OLD)

    def test_without_uv_the_way_the_refusal_names_ends_in_running_parts(self) -> None:
        self.repo_pyproject = PYPROJECT.replace('["a"]', '["c"]')
        with mock.patch.object(desktop.shutil, "which", lambda name: None):
            said = self.cli("update", code=1)
            self.assertIn(f"`{desktop.venv_python()} -m pip install -e .`", said)
            self.assertRegex(said, r"then `[^`]+ stop` and `[^`]+ start`")
            self.assertEqual(self.calls, [])
            self.cli("stop")
            self.cli("start")
            self.running = True
            self.assertIn("already runs bbbbbbbbbbbb: nothing to do", self.cli("update"))
        self.assertEqual(self.calls, ["stop", "start"])
        self.assertEqual(desktop.recorded_version(self.layout), NEW)

    def test_already_running_that_commit(self) -> None:
        desktop.record_version(self.layout, NEW)
        self.running = True
        self.assertIn("already runs bbbbbbbbbbbb: nothing to do", self.cli("update"))
        self.assertEqual(self.calls, [])

    def test_what_did_not_stop_or_install_is_not_started(self) -> None:
        self.stop_code = 1
        self.assertIn("something did not stop, so nothing was started", self.cli("update", code=1))
        self.assertEqual(self.calls, ["stop"])
        self.calls.clear()
        self.stop_code, self.install_code = 0, 2
        self.repo_pyproject = PYPROJECT.replace('["a"]', '["c"]')
        self.assertIn("the install step failed (exit 2); nothing was started", self.cli("update", code=1))
        self.assertEqual(self.calls, ["stop", "install"])

    def test_a_new_version_that_does_not_come_up(self) -> None:
        self.start_fails = True
        said = self.cli("update", code=1)
        self.assertIn("The new version bbbbbbbbbbbb did not come up: the service started but does not answer", said)
        self.assertIn(f"Nothing was undone. The logs: {self.layout.logs}", said)
        self.assertIn(f"To run the version that ran before: `git checkout {OLD}`, then `", said)
        self.assertIn(" update`", said)


@contextlib.contextmanager
def socket_port():
    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    yield port


if __name__ == "__main__":
    unittest.main()


class StartingAtLogin(unittest.TestCase):

    @unittest.skipUnless(Path("/bin/bash").exists(), "the installer is a bash script")
    def test_the_two_plists(self) -> None:
        import plistlib
        with tempfile.TemporaryDirectory(prefix="zcbd-") as tmp:
            instance = Path(tmp) / "Application Support" / "coding-wand-console <&>"
            env = {"HOME": tmp, "PATH": "/usr/bin:/bin", "WAND_CONSOLE_HOME": str(instance), "WAND_MACOS_DRY_RUN": "1"}
            done = subprocess.run(["/bin/bash", str(PROGRAM.parent / "install-agents.sh")], env=env,
                                  capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            pieces = re.split(r"^==> (\S+)\n", done.stdout, flags=re.M)[1:]
            plists = dict(zip(pieces[::2], pieces[1::2]))
            self.assertEqual(sorted(plists), ["io.github.berider.coding-wand-console-bot.plist",
                                              "io.github.berider.coding-wand-console-service.plist"])
            for name, text in plists.items():
                part = "bot" if name.endswith("-bot.plist") else "service"
                data = plistlib.loads(text.encode("utf-8"))
                self.assertEqual(data["Label"], name[:-len(".plist")])
                self.assertEqual(data["ProgramArguments"], [str(REPO / ".venv/bin/python"), str(PROGRAM),
                                                            "--instance", str(instance), "run", part])
                self.assertTrue(Path(data["ProgramArguments"][1]).is_file())
                self.assertTrue(Path(data["WorkingDirectory"]).is_dir())
                self.assertEqual(data["StandardOutPath"], f"{instance}/logs/launchd-{part}.log")
                self.assertEqual(data["KeepAlive"], {"SuccessfulExit": False, "Crashed": True})
                self.assertGreater(data["ExitTimeOut"], desktop.STOP_WAIT[part])
                self.assertEqual(data["LimitLoadToSessionType"], "Aqua")
                self.assertIn("/usr/bin", data["EnvironmentVariables"]["PATH"].split(":"))
            self.assertFalse((Path(tmp) / "Library").exists())
            done = subprocess.run(["/bin/bash", str(PROGRAM.parent / "install-agents.sh"), "--uninstall"], env=env,
                                  capture_output=True, text=True, timeout=60)
            self.assertEqual((done.returncode, done.stdout.count("would run: launchctl bootout")), (0, 2), done.stderr)

    @unittest.skipUnless(Path("/bin/bash").exists(), "the installer is a bash script")
    def test_agents_with_the_names_of_before_are_updated_and_never_doubled(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zcbd-") as tmp:
            agents = Path(tmp) / "Library" / "LaunchAgents"
            agents.mkdir(parents=True)
            (agents / "io.github.berider.zcb-console-bot.plist").write_text("made up")
            (Path(tmp) / "Library" / "Application Support" / "zcb-console").mkdir(parents=True)
            env = {"HOME": tmp, "PATH": "/usr/bin:/bin", "WAND_MACOS_DRY_RUN": "1"}

            def said(*words: str) -> subprocess.CompletedProcess:
                return subprocess.run(["/bin/bash", str(PROGRAM.parent / "install-agents.sh"), *words], env=env,
                                      capture_output=True, text=True, timeout=60)
            done = said()
            self.assertEqual(re.findall(r"(?m)^==> (\S+)$", done.stdout),
                             ["io.github.berider.zcb-console-service.plist", "io.github.berider.zcb-console-bot.plist"], done.stderr)
            self.assertIn(f"<string>{tmp}/Library/Application Support/zcb-console</string>", done.stdout)
            done = said("--uninstall")
            self.assertEqual(done.stdout.count("/io.github.berider.zcb-console-"), 4, done.stdout)
            (agents / "io.github.berider.coding-wand-console-service.plist").write_text("made up")
            for words in ((), ("--uninstall",)):
                done = said(*words)
                self.assertEqual((done.returncode, done.stdout), (1, ""))
                self.assertIn("agents under both names", done.stderr)

    def test_the_windows_installer_names_what_exists(self) -> None:
        text = (PROGRAM.parent / "install-tasks.ps1").read_text(encoding="utf-8")
        self.assertIn('Join-Path $Repo "deploy\\console-desktop\\console_desktop.py"', text)
        self.assertIn('Join-Path $Repo ".venv\\Scripts\\python.exe"', text)
        self.assertIn("[ordered]@{ service = ", text)
        self.assertIn('"run $part"', text)
        self.assertIn('$before = [ordered]@{ service = "ZcbConsoleService"; bot = "ZcbConsoleBot" }', text)
        self.assertLess(text.index("$tasks = $before"), text.index("if ($Uninstall)"))
        self.assertTrue(PROGRAM.is_file())
        self.assertNotIn("\t", text)
        self.assertTrue(text.isascii())
        self.assertLess(text.index('$env:PYTHONUTF8 = "1"'), text.index("& $python"))
