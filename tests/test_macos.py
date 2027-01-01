
from __future__ import annotations

import contextlib
import dataclasses
import io
import logging
import os
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path, PureWindowsPath
from unittest import mock

from coding_wand import __main__ as main_module
from coding_wand import claude_runner, keepalive
from coding_wand.config import Settings

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "deploy" / "macos" / "coding-wand.plist"
INSTALLER = ROOT / "deploy" / "macos" / "install-agent.sh"
LABEL = "io.github.berider.coding-wand"
BASH = shutil.which("bash")


class PlistTemplateTests(unittest.TestCase):
    def render(self) -> tuple[str, dict]:
        text = TEMPLATE.read_text(encoding="utf-8")
        for placeholder, value in (("@REPO@", "/Users/ada/coding-wand"), ("@LABEL@", LABEL),
                                   ("@CONFIG@", "/Users/ada/.config/coding-wand/config.env"),
                                   ("@LOGS@", "/Users/ada/Library/Logs/coding-wand"),
                                   ("@PATH@", "/Users/ada/.local/bin:/opt/homebrew/bin:/usr/bin:/bin")):
            text = text.replace(placeholder, value)
        return text, plistlib.loads(text.encode("utf-8"))

    def test_the_rendered_template_is_the_agent_we_mean(self) -> None:
        text, plist = self.render()
        self.assertIsNone(re.search(r"@[A-Z]+@", text))
        self.assertEqual(plist["Label"], LABEL)
        self.assertEqual(plist["ProgramArguments"], [
            "/Users/ada/coding-wand/.venv/bin/python", "-m", "coding_wand",
            "--env-file", "/Users/ada/.config/coding-wand/config.env",
            "--log-file", "/Users/ada/Library/Logs/coding-wand/bot.log", "listen",
        ])
        self.assertEqual(plist["KeepAlive"], {"SuccessfulExit": False, "Crashed": True})
        self.assertIs(plist["RunAtLoad"], True)
        self.assertEqual((plist["ThrottleInterval"], plist["ExitTimeOut"]), (10, 150))
        self.assertEqual((plist["ProcessType"], plist["LimitLoadToSessionType"]), ("Interactive", "Aqua"))
        self.assertEqual(plist["WorkingDirectory"], "/Users/ada/coding-wand")
        env = plist["EnvironmentVariables"]
        self.assertEqual(env["PATH"], "/Users/ada/.local/bin:/opt/homebrew/bin:/usr/bin:/bin")
        self.assertEqual(env["PYTHONPATH"], "/Users/ada/coding-wand/src")
        self.assertEqual((env["PYTHONUNBUFFERED"], env["PYTHONUTF8"], env["LANG"]), ("1", "1", "en_US.UTF-8"))
        log = "/Users/ada/Library/Logs/coding-wand/launchd.log"
        self.assertEqual((plist["StandardOutPath"], plist["StandardErrorPath"]), (log, log))


@unittest.skipIf(BASH is None, "no bash here")
class InstallerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.home = self.root / "home"
        (self.home / ".config" / "coding-wand").mkdir(parents=True)
        (self.home / ".config" / "coding-wand" / "config.env").write_text("WAND_ALLOWED_USER_IDS=1\n")
        self.repo = self.root / "repo & <co>"
        (self.repo / ".venv" / "bin").mkdir(parents=True)
        python = self.repo / ".venv" / "bin" / "python"
        python.write_text("#!/bin/sh\nexit 1\n")
        python.chmod(0o755)

    def run_installer(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = {"HOME": str(self.home), "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
               "WAND_MACOS_REPO": str(self.repo), "WAND_MACOS_DRY_RUN": "1"}
        return subprocess.run([BASH, str(INSTALLER), *args], env=env, capture_output=True, text=True, timeout=30)

    def test_the_script_parses(self) -> None:
        done = subprocess.run([BASH, "-n", str(INSTALLER)], capture_output=True, text=True, timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertTrue(os.access(INSTALLER, os.X_OK))

    def test_a_dry_run_prints_the_plist_and_touches_nothing(self) -> None:
        done = self.run_installer()
        self.assertEqual(done.returncode, 0, done.stderr)
        plist = plistlib.loads(done.stdout.encode("utf-8"))
        self.assertEqual(plist["Label"], LABEL)
        self.assertEqual(plist["ProgramArguments"][0], f"{self.repo}/.venv/bin/python")
        self.assertEqual(plist["EnvironmentVariables"]["PYTHONPATH"], f"{self.repo}/src")
        self.assertIn(f"{self.home}/.config/coding-wand/config.env", plist["ProgramArguments"])
        path = plist["EnvironmentVariables"]["PATH"].split(":")
        self.assertIn(f"{self.home}/.local/bin", path)
        for directory in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"):
            self.assertIn(directory, path)
        self.assertEqual(len(path), len(set(path)), path)
        self.assertTrue(all(entry.startswith("/") for entry in path), path)
        self.assertIsNone(re.search(r"@[A-Z]+@", done.stdout))
        self.assertFalse((self.home / "Library").exists())


    def test_without_its_config_it_says_so_and_fails(self) -> None:
        (self.home / ".config" / "coding-wand" / "config.env").unlink()
        done = self.run_installer()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("config.env", done.stderr)
        self.assertEqual(done.stdout, "")

    def test_uninstall_and_bad_arguments(self) -> None:
        done = self.run_installer("--uninstall")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f"launchctl bootout gui/{os.getuid()}/{LABEL}", done.stdout)
        self.assertNotEqual(self.run_installer("--bogus").returncode, 0)

    def test_no_bash_4_only_syntax(self) -> None:
        text = INSTALLER.read_text(encoding="utf-8")
        for pattern in (r"declare\s+-A", r"\bmapfile\b", r"\breadarray\b", r"\$\{[^}]*,,", r"\$\{[^}]*\^\^",
                        r"&>>", r"\bgetent\b", r"\brunuser\b", r"readlink\s+-f", r"\brealpath\b",
                        r"sed\s+-i\s", r"\btimeout\s"):
            with self.subTest(pattern=pattern):
                self.assertIsNone(re.search(pattern, text))


class DarwinBranchTests(unittest.TestCase):
    def test_tmpdir_reaches_the_cli_on_macos_only(self) -> None:
        base = {"PATH": "/usr/bin:/bin", "HOME": "/Users/ada", "TMPDIR": "/var/folders/xy/abc/T/"}
        with mock.patch("sys.platform", "darwin"):
            self.assertEqual(claude_runner.child_env(base)["TMPDIR"], "/var/folders/xy/abc/T/")
        with mock.patch("sys.platform", "linux"):
            self.assertNotIn("TMPDIR", claude_runner.child_env(base))

    def test_managed_settings_where_claude_code_reads_them(self) -> None:
        self.assertEqual(keepalive.managed_settings_path("darwin", {}),
                         Path("/Library/Application Support/ClaudeCode/managed-settings.json"))
        self.assertEqual(keepalive.managed_settings_path("linux", {}), Path("/etc/claude-code/managed-settings.json"))
        self.assertEqual(PureWindowsPath(str(keepalive.managed_settings_path("win32", {"ProgramFiles": r"D:\Apps"}))),
                         PureWindowsPath(r"D:\Apps\ClaudeCode\managed-settings.json"))
        self.assertEqual(PureWindowsPath(str(keepalive.managed_settings_path("win32", {}))),
                         PureWindowsPath(r"C:\Program Files\ClaudeCode\managed-settings.json"))

    def test_with_a_log_file_a_stderr_nobody_watches_gets_warnings_only(self) -> None:
        class Terminal(io.StringIO):
            def isatty(self) -> bool:
                return True

        with tempfile.TemporaryDirectory() as temporary:
            log_file = str(Path(temporary) / "logs" / "bot.log")
            for stderr, log, level in ((io.StringIO(), log_file, logging.WARNING), (Terminal(), log_file, logging.NOTSET),
                                       (io.StringIO(), None, logging.NOTSET)):
                handlers = main_module.log_handlers(log, stderr)
                try:
                    self.assertEqual(handlers[0].level, level)
                    self.assertEqual(len(handlers), 2 if log else 1)
                    if log:
                        self.assertEqual(handlers[1].level, logging.NOTSET)
                finally:
                    for handler in handlers:
                        handler.close()

    def test_caffeinate_holds_off_idle_sleep_on_macos_only(self) -> None:
        with mock.patch("sys.platform", "darwin"), mock.patch("os.path.exists", return_value=True), \
                mock.patch.object(main_module.subprocess, "Popen") as popen:
            self.assertIs(main_module.keep_awake(), popen.return_value)
        self.assertEqual(popen.call_args.args[0], ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())])
        for platform, exists in (("linux", True), ("win32", True), ("darwin", False)):
            with mock.patch("sys.platform", platform), mock.patch("os.path.exists", return_value=exists), \
                    mock.patch.object(main_module.subprocess, "Popen") as popen:
                self.assertIsNone(main_module.keep_awake())
            popen.assert_not_called()

    def test_caffeinate_failing_is_a_warning_not_a_failure(self) -> None:
        with mock.patch("sys.platform", "darwin"), mock.patch("os.path.exists", return_value=True), \
                mock.patch.object(main_module.subprocess, "Popen", side_effect=PermissionError("denied")), \
                self.assertLogs("coding_wand", logging.WARNING):
            self.assertIsNone(main_module.keep_awake())


class PlatformNotesTests(unittest.TestCase):
    def settings(self, home: Path, **changes) -> Settings:
        base = Settings(
            keyfile_path=home / "keyfile", allowed_user_ids=frozenset({1}), allowed_stream_ids=frozenset({2}),
            workspace_roots=(home / "code",), state_dir=home / ".local" / "state" / "coding-wand",
            data_dir=home / "data", claude_home=home / ".claude", codex_home=home / ".codex",
            antigravity_home=home / ".gemini", claude_accounts_dir=home / "accounts", antigravity_bin="/opt/agy",
        )
        return dataclasses.replace(base, **changes)

    def test_nothing_to_say_off_macos_or_with_the_defaults(self) -> None:
        home = Path("/Users/ada")
        guarded = self.settings(home, workspace_roots=(home / "Documents",), state_dir=Path("/" + "x" * 120))
        self.assertEqual(guarded.platform_notes("linux", home), ())
        self.assertEqual(guarded.platform_notes("win32", home), ())
        self.assertEqual(self.settings(home).platform_notes("darwin", home), ())

    def test_folders_macos_guards_are_named(self) -> None:
        home = Path("/Users/ada")
        roots = (home / "code", home / "Documents" / "work", home / "Desktop", home / "Downloads" / "x",
                 home / "Library" / "Mobile Documents" / "com~apple~CloudDocs" / "p", home / "Documentsx")
        notes = self.settings(home, workspace_roots=roots).platform_notes("darwin", home)
        self.assertEqual(len(notes), 4, notes)
        for root in roots[1:5]:
            self.assertTrue(any(note.startswith(f"workspace root {root} is under") for note in notes), root)

    def test_a_socket_path_too_long_for_macos(self) -> None:
        home = Path("/Users/ada")
        fits = Path("/" + "s" * (103 - len("/agy-hook.sock") - 1))
        too_long = Path("/" + "s" * (104 - len("/agy-hook.sock") - 1))
        self.assertEqual(len(os.fsencode(str(fits / "agy-hook.sock"))), 103)
        self.assertEqual(self.settings(home, state_dir=fits).platform_notes("darwin", home), ())
        notes = self.settings(home, state_dir=too_long).platform_notes("darwin", home)
        self.assertEqual(len(notes), 1)
        self.assertIn("longer than 103 bytes", notes[0])
        self.assertEqual(self.settings(home, state_dir=too_long, antigravity_bin=None).platform_notes("darwin", home), ())

    def test_check_prints_the_notes_and_still_passes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            keyfile = Path(temporary) / "keyfile"
            keyfile.write_text("[api]\nemail = bot@example.com\nkey = made-up\nsite = https://chat.example.com\n", encoding="utf-8")
            keyfile.chmod(0o600)
            claude = Path(temporary) / "claude"
            claude.write_text("#!/bin/sh\n", encoding="utf-8")
            claude.chmod(0o755)
            settings = Settings.from_env({
                "WAND_ALLOWED_USER_IDS": "1", "WAND_ALLOWED_STREAM_IDS": "2", "WAND_WORKSPACE_ROOTS": temporary,
                "WAND_KEYFILE": str(keyfile), "WAND_CLAUDE_BIN": str(claude), "WAND_CLAUDE_HOME": temporary,
                "WAND_CODEX_BIN": "", "WAND_ANTIGRAVITY_BIN": "",
            })
            out = io.StringIO()
            with mock.patch.object(Settings, "platform_notes", return_value=("one thing", "another")), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(main_module.cmd_check(settings), 0)
        self.assertIn("note: one thing\nnote: another\n", out.getvalue())


PARENT = """
import subprocess, sys, time
zombie = subprocess.Popen(["true"], start_new_session=True)
time.sleep(0.3)
command = subprocess.Popen(["sh", "-c", "sleep 60 & wait"], start_new_session=True)
helper = subprocess.Popen(["sleep", "60"])
print(zombie.pid, command.pid, helper.pid, flush=True)
time.sleep(60)
"""


@unittest.skipIf(os.name == "nt", "POSIX process sessions")
class ProcessTableTests(unittest.TestCase):
    def setUp(self) -> None:
        self.parent = subprocess.Popen([sys.executable, "-c", PARENT], stdout=subprocess.PIPE, text=True,
                                       start_new_session=True)
        self.addCleanup(self.parent.wait, 5)
        self.addCleanup(self.parent.stdout.close)
        self.addCleanup(self._kill, self.parent.pid)
        self.zombie, self.command, self.helper = (int(pid) for pid in self.parent.stdout.readline().split())
        self.addCleanup(self._kill, self.command)
        deadline = time.monotonic() + 10
        with mock.patch.object(claude_runner, "PROC", "/nonexistent-proc-zcb"):
            while claude_runner.signal_sessions({self.command}, 0) < 2 and time.monotonic() < deadline:
                time.sleep(0.05)

    @staticmethod
    def _kill(group: int) -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(group, signal.SIGKILL)

    def through_ps(self) -> tuple[set[int] | None, int]:
        with mock.patch.object(claude_runner, "PROC", "/nonexistent-proc-zcb"):
            return claude_runner.command_children(self.parent.pid), claude_runner.signal_sessions({self.command}, 0)

    def test_ps_finds_the_commands(self) -> None:
        self.assertEqual(self.through_ps(), ({self.command}, 2))

    @unittest.skipUnless(Path("/proc/self/stat").exists(), "compares with /proc")
    def test_ps_and_proc_agree(self) -> None:
        by_proc = (claude_runner.command_children(self.parent.pid), claude_runner.signal_sessions({self.command}, 0))
        self.assertEqual(by_proc, ({self.command}, 2))
        self.assertEqual(self.through_ps(), by_proc)

    def test_signal_sessions_through_ps_ends_the_whole_session(self) -> None:
        with mock.patch.object(claude_runner, "PROC", "/nonexistent-proc-zcb"):
            self.assertEqual(claude_runner.signal_sessions({self.command}, signal.SIGKILL), 2)
            deadline = time.monotonic() + 5
            while claude_runner.signal_sessions({self.command}, 0) and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertEqual(claude_runner.signal_sessions({self.command}, 0), 0)

    def test_no_ps_means_not_known(self) -> None:
        with mock.patch.object(claude_runner, "PS", "/nonexistent/ps-zcb"):
            self.assertEqual(self.through_ps(), (None, 0))

    def test_the_tests_own_alive_without_proc(self) -> None:
        from fakes import _alive_without_proc, fake_bin
        self.assertTrue(_alive_without_proc(self.command))
        self.assertFalse(_alive_without_proc(self.zombie))
        sleeper = subprocess.Popen(["sleep", "60"])
        sleeper.kill()
        sleeper.wait()
        self.assertFalse(_alive_without_proc(sleeper.pid))
        wrapper = Path(fake_bin("fake_claude.py"))
        self.assertEqual(wrapper.read_text(encoding="utf-8").splitlines()[1].split()[:2], ["exec", sys.executable])
        self.assertTrue(os.access(wrapper, os.X_OK))


if __name__ == "__main__":
    unittest.main()
