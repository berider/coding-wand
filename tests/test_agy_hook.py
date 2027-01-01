
from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import socket
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

from coding_wand import agy_hook
from coding_wand.claude_runner import PERMISSION_TIMEOUT_SECONDS

HOOK = Path(agy_hook.__file__).resolve()
REQUEST = {"conversationId": "c1", "stepIdx": 2, "modelName": "gemini-4-argon-medium",
           "toolCall": {"name": "run_command", "args": {"CommandLine": "ls"}}, "workspacePaths": ["/w"]}


def run_hook(args: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(HOOK), *args], input=json.dumps(REQUEST), capture_output=True, text=True,
                          timeout=30, env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **(env or {})})


class HookClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def serve_once(self, reply: bytes) -> tuple[Path, list[bytes]]:
        path = self.root / "hook.sock"
        path.unlink(missing_ok=True)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(path))
        listener.listen(1)
        seen: list[bytes] = []

        def serve() -> None:
            connection, _ = listener.accept()
            with connection:
                seen.append(connection.makefile("rb").readline())
                connection.sendall(reply)
            listener.close()

        threading.Thread(target=serve, daemon=True).start()
        return path, seen

    def test_the_reply_is_relayed_and_the_request_passed_through(self) -> None:
        path, seen = self.serve_once(b'{"decision": "deny", "reason": "nope"}\n')
        completed = run_hook([str(path)])
        self.assertEqual((completed.returncode, json.loads(completed.stdout)), (0, {"decision": "deny", "reason": "nope"}))
        self.assertEqual(json.loads(seen[0]), REQUEST)
        path, _seen = self.serve_once(b'{"decision": "auto_approve", "overwrite": {"CommandLine": "ls -la"}}\n')
        completed = run_hook([], env={agy_hook.SOCKET_ENV: str(path)})
        self.assertEqual(json.loads(completed.stdout)["overwrite"], {"CommandLine": "ls -la"})
        path, seen = self.serve_once(b'{"decision": "ask"}\n')
        completed = run_hook([str(self.root / "stale.sock")], env={agy_hook.SOCKET_ENV: str(path)})
        self.assertEqual(json.loads(completed.stdout), {"decision": "ask"})
        self.assertEqual(json.loads(seen[0]), REQUEST)

    def test_every_failure_leaves_the_decision_to_agy(self) -> None:
        nothing = run_hook([])
        self.assertEqual((nothing.returncode, json.loads(nothing.stdout)), (0, {"decision": "allow"}))
        self.assertIn("no socket named", nothing.stderr)
        missing = run_hook([str(self.root / "absent.sock")])
        self.assertEqual(json.loads(missing.stdout), {"decision": "allow"})
        self.assertIn("leaving the decision to agy", missing.stderr)
        path, _seen = self.serve_once(b"garbage\n")
        self.assertEqual(json.loads(run_hook([str(path)]).stdout), {"decision": "allow"})
        path, _seen = self.serve_once(b'{"no": "decision"}\n')
        self.assertEqual(json.loads(run_hook([str(path)]).stdout), {"decision": "allow"})

    def test_a_side_question_is_refused_without_asking_anyone(self) -> None:
        path, seen = self.serve_once(b'{"decision": "allow"}\n')
        completed = run_hook([str(path)], env={agy_hook.SIDE_QUESTION_ENV: "1"})
        self.assertEqual((completed.returncode, json.loads(completed.stdout)),
                         (0, {"decision": "deny", "reason": agy_hook.SIDE_QUESTION_DENIED}))
        self.assertEqual(seen, [])
        self.assertEqual(json.loads(run_hook([str(path)]).stdout), {"decision": "allow"})

    def test_a_platform_without_unix_sockets_still_gets_an_answer(self) -> None:
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(agy_hook, "socket", types.SimpleNamespace(SOCK_STREAM=1)), \
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps(REQUEST))), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = agy_hook.main([str(self.root / "hook.sock")])
        self.assertEqual((code, json.loads(stdout.getvalue())), (0, {"decision": "allow"}))
        self.assertIn("AttributeError", stderr.getvalue())
        self.assertIn("leaving the decision to agy", stderr.getvalue())

    def test_the_wait_matches_the_runners_permission_timeout(self) -> None:
        self.assertEqual(agy_hook.REPLY_WAIT_SECONDS, PERMISSION_TIMEOUT_SECONDS + 60)
        entry = agy_hook.hooks_entry("/venv/bin/python", Path("/state/agy-hook.sock"))
        (group,) = entry.values()
        hook = group["PreToolUse"][0]["hooks"][0]
        self.assertEqual(hook["timeout"], int(PERMISSION_TIMEOUT_SECONDS) + 120)
        self.assertEqual(hook["command"], f"/venv/bin/python {HOOK} /state/agy-hook.sock")
        self.assertEqual(group["PreToolUse"][0]["matcher"], "*")
        self.assertTrue(group["enabled"])

    def test_each_instance_has_a_group_of_its_own_named_after_its_socket(self) -> None:
        first = agy_hook.hooks_entry("/venv/bin/python", Path("/state/agy-hook.sock"))
        second = agy_hook.hooks_entry("/venv/bin/python", Path("/var/lib/other/state/agy-hook.sock"))
        self.assertEqual(list(first), [agy_hook.group_name(Path("/state/agy-hook.sock"))])
        self.assertNotEqual(list(first), list(second))
        self.assertEqual(list(first), list(agy_hook.hooks_entry("/another/python", "/state/agy-hook.sock")))
        for name in (*first, *second):
            self.assertRegex(name, r"^coding-wand-[0-9a-f]{8}$")
        real = self.root / "state"
        real.mkdir()
        (self.root / "link").symlink_to(real)
        self.assertEqual(agy_hook.group_name(real / "agy-hook.sock"), agy_hook.group_name(self.root / "link" / "agy-hook.sock"))

    def test_the_command_quotes_paths_with_spaces(self) -> None:
        entry = agy_hook.hooks_entry("/my venv/bin/python", Path("/state dir/agy-hook.sock"))
        (group,) = entry.values()
        command = group["PreToolUse"][0]["hooks"][0]["command"]
        self.assertEqual(command, f"'/my venv/bin/python' {HOOK} '/state dir/agy-hook.sock'")
        self.assertEqual(shlex.split(command), ["/my venv/bin/python", str(HOOK), "/state dir/agy-hook.sock"])
        self.assertEqual(agy_hook.MAX_REQUEST_BYTES, 32 << 20)


class InstallHookTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.hooks = Path(self.temporary.name) / "config" / "hooks.json"
        self.entry = agy_hook.hooks_entry("py", Path("/s.sock"))
        self.name = agy_hook.group_name(Path("/s.sock"))

    def read(self) -> dict:
        return json.loads(self.hooks.read_text(encoding="utf-8"))

    def legacy(self, socket_file: str, python: str = "old-py") -> dict:
        (group,) = agy_hook.hooks_entry(python, Path(socket_file)).values()
        return {agy_hook.GROUP: group}

    def test_creates_the_file_and_is_idempotent(self) -> None:
        self.assertTrue(agy_hook.install_hook(self.hooks, self.entry))
        self.assertEqual(self.read(), self.entry)
        self.assertFalse(agy_hook.install_hook(self.hooks, self.entry))
        changed = agy_hook.hooks_entry("other-py", Path("/s.sock"))
        self.assertTrue(agy_hook.install_hook(self.hooks, changed))
        self.assertEqual(self.read(), changed)
        self.assertEqual([p.name for p in self.hooks.parent.iterdir()], ["hooks.json"])

    def test_other_groups_are_kept_and_only_ours_replaced(self) -> None:
        self.hooks.parent.mkdir(parents=True)
        theirs = {"their-tool": {"enabled": True, "Stop": [{"hooks": [{"type": "command", "command": "x"}]}]},
                  self.name: {"enabled": False, "PreToolUse": []}}
        self.hooks.write_text(json.dumps(theirs), encoding="utf-8")
        self.assertTrue(agy_hook.install_hook(self.hooks, self.entry))
        merged = self.read()
        self.assertEqual(merged["their-tool"], theirs["their-tool"])
        self.assertEqual(merged[self.name], self.entry[self.name])
        empty = self.hooks.with_name("empty.json")
        empty.write_text("", encoding="utf-8")
        self.assertTrue(agy_hook.install_hook(empty, self.entry))
        self.assertEqual(json.loads(empty.read_text(encoding="utf-8")), self.entry)

    def test_two_instances_each_keep_their_own_group(self) -> None:
        other = agy_hook.hooks_entry("console-py", Path("/var/lib/console/state/agy-hook.sock"))
        self.assertTrue(agy_hook.install_hook(self.hooks, self.entry))
        self.assertTrue(agy_hook.install_hook(self.hooks, other))
        self.assertEqual(self.read(), {**self.entry, **other})
        self.assertFalse(agy_hook.install_hook(self.hooks, self.entry))
        self.assertFalse(agy_hook.install_hook(self.hooks, other))
        self.assertEqual(self.read(), {**self.entry, **other})

    def test_the_old_shared_group_is_replaced_when_it_is_this_instances_own(self) -> None:
        self.hooks.parent.mkdir(parents=True)
        self.hooks.write_text(json.dumps({**self.legacy("/s.sock"), "their-tool": {"Stop": []}}), encoding="utf-8")
        self.assertTrue(agy_hook.install_hook(self.hooks, self.entry))
        self.assertEqual(self.read(), {"their-tool": {"Stop": []}, **self.entry})
        self.assertFalse(agy_hook.install_hook(self.hooks, self.entry))

    def test_the_old_shared_group_is_this_instances_own_through_a_link_too(self) -> None:
        real, link = self.hooks.parent.parent / "state-real", self.hooks.parent.parent / "state-link"
        real.mkdir(parents=True)
        link.symlink_to(real, target_is_directory=True)
        self.hooks.parent.mkdir(parents=True, exist_ok=True)
        self.hooks.write_text(json.dumps(self.legacy(str(link / "agy-hook.sock"))), encoding="utf-8")
        entry = agy_hook.hooks_entry("py", real / "agy-hook.sock")
        self.assertTrue(agy_hook.install_hook(self.hooks, entry))
        self.assertEqual(self.read(), entry)
        self.assertEqual(agy_hook.group_name(link / "agy-hook.sock"), agy_hook.group_name(real / "agy-hook.sock"))

    def test_the_old_shared_group_of_another_instance_is_left_alone(self) -> None:
        self.hooks.parent.mkdir(parents=True)
        theirs = self.legacy("/home/someone/.local/state/coding-wand/agy-hook.sock")
        self.hooks.write_text(json.dumps(theirs), encoding="utf-8")
        self.assertTrue(agy_hook.install_hook(self.hooks, self.entry))
        self.assertEqual(self.read(), {**theirs, **self.entry})
        older = dict(self.read())
        older.update(self.legacy("/home/someone/.local/state/coding-wand/agy-hook.sock", python="old-py-2"))
        self.hooks.write_text(json.dumps(older), encoding="utf-8")
        self.assertFalse(agy_hook.install_hook(self.hooks, self.entry))
        self.assertEqual(self.read(), older)
        self.hooks.write_text(json.dumps({agy_hook.GROUP: {"enabled": False, "PreToolUse": []}}), encoding="utf-8")
        self.assertTrue(agy_hook.install_hook(self.hooks, self.entry))
        self.assertEqual(self.read(), {agy_hook.GROUP: {"enabled": False, "PreToolUse": []}, **self.entry})

    def test_remove_takes_out_this_instances_groups_only(self) -> None:
        other = agy_hook.hooks_entry("console-py", Path("/var/lib/console/state/agy-hook.sock"))
        self.assertFalse(agy_hook.remove_hook(self.hooks, Path("/s.sock")))
        self.assertFalse(self.hooks.parent.exists())
        self.hooks.parent.mkdir(parents=True)
        self.hooks.write_text(json.dumps({"their-tool": {"Stop": []}, **self.entry, **other}), encoding="utf-8")
        self.assertTrue(agy_hook.remove_hook(self.hooks, Path("/s.sock")))
        self.assertEqual(self.read(), {"their-tool": {"Stop": []}, **other})
        self.assertFalse(agy_hook.remove_hook(self.hooks, Path("/s.sock")))
        self.hooks.write_text(json.dumps({**self.legacy("/s.sock"), **other}), encoding="utf-8")
        self.assertTrue(agy_hook.remove_hook(self.hooks, Path("/s.sock")))
        self.assertEqual(self.read(), other)
        self.hooks.write_text(json.dumps({**self.legacy("/elsewhere.sock"), **self.entry}), encoding="utf-8")
        self.assertTrue(agy_hook.remove_hook(self.hooks, Path("/s.sock")))
        self.assertEqual(self.read(), self.legacy("/elsewhere.sock"))
        self.hooks.write_text('{"their-tool": {"Stop": []},}', encoding="utf-8")
        self.assertFalse(agy_hook.remove_hook(self.hooks, Path("/s.sock")))
        self.assertEqual(self.hooks.read_text(encoding="utf-8"), '{"their-tool": {"Stop": []},}')
        self.assertEqual([p.name for p in self.hooks.parent.iterdir()], ["hooks.json"])

    def test_instances_starting_together_all_end_up_in_the_file(self) -> None:
        entries = [agy_hook.hooks_entry("py", Path(f"/state-{number}/agy-hook.sock")) for number in range(6)]
        real_read = agy_hook._read
        inside = threading.Barrier(len(entries))
        looked: set[int] = set()

        def slow_read(path: Path):
            result = real_read(path)
            me = threading.get_ident()
            if me in looked:
                try:
                    inside.wait(timeout=0.5)
                except threading.BrokenBarrierError:
                    pass
            looked.add(me)
            return result

        with mock.patch.object(agy_hook, "_read", slow_read), mock.patch.object(agy_hook, "LOCK_WAIT_SECONDS", 30.0):
            threads = [threading.Thread(target=agy_hook.install_hook, args=(self.hooks, entry)) for entry in entries]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=60)
        self.assertEqual(sorted(self.read()), sorted(name for entry in entries for name in entry))

    def test_a_shape_nobody_wrote_is_passed_over_never_raised(self) -> None:
        odd = [5, True, {"a": 1}, "text", None, [5], [None], [{"command": 5}], [{"command": "'unclosed"}]]
        for hooks in odd:
            for name in (agy_hook.GROUP, agy_hook.GROUP + "-0a1b2c3d", "their-tool"):
                before = {name: {"enabled": True, "PreToolUse": [{"matcher": "*", "hooks": hooks}]}}
                self.hooks.parent.mkdir(parents=True, exist_ok=True)
                self.hooks.write_text(json.dumps(before), encoding="utf-8")
                self.assertTrue(agy_hook.install_hook(self.hooks, self.entry), (name, hooks))
                self.assertEqual(self.read(), {**before, **self.entry}, (name, hooks))
                self.assertTrue(agy_hook.remove_hook(self.hooks, Path("/s.sock")), (name, hooks))
                self.assertEqual(self.read(), before, (name, hooks))
        for group in (5, None, "text", [1], {"PreToolUse": 5}, {"PreToolUse": [5]}, {"PreToolUse": {"hooks": []}}):
            self.hooks.write_text(json.dumps({agy_hook.GROUP: group, "x": group}), encoding="utf-8")
            self.assertTrue(agy_hook.install_hook(self.hooks, self.entry), group)
            self.assertEqual(self.read(), {agy_hook.GROUP: group, "x": group, **self.entry}, group)
            self.hooks.unlink()

    def test_a_group_of_ours_that_nobody_stands_behind_is_retired_when_ours_is_written(self) -> None:
        state = self.hooks.parent.parent / "state"
        elsewhere = self.hooks.parent.parent / "state-new"
        link = self.hooks.parent.parent / "link"
        for folder in (state, elsewhere):
            folder.mkdir(parents=True)
        link.symlink_to(state, target_is_directory=True)
        first = agy_hook.hooks_entry("py", link / "agy-hook.sock")
        self.assertTrue(agy_hook.install_hook(self.hooks, first))
        link.unlink()
        link.symlink_to(elsewhere, target_is_directory=True)
        second = agy_hook.hooks_entry("py", link / "agy-hook.sock")
        self.assertNotEqual(list(first), list(second))
        self.assertTrue(agy_hook.install_hook(self.hooks, second))
        self.assertEqual(self.read(), second)
        self.assertFalse(agy_hook.install_hook(self.hooks, second))
        def gone(name: str, script: str = "/opt/removed/src/coding_wand/agy_hook.py") -> dict:
            return {name: {"enabled": True, "PreToolUse": [{"matcher": "*", "hooks": [
                {"type": "command", "command": f"py {script} /var/lib/removed/agy-hook.sock", "timeout": 60}]}]}}
        stopped = agy_hook.hooks_entry("py", Path("/var/lib/other/agy-hook.sock"))
        theirs = {**gone("their-tool"), "coding-wand-notes": {"Stop": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}}
        self.hooks.write_text(json.dumps({**gone(agy_hook.GROUP + "-deadbeef"), **gone(agy_hook.GROUP), **stopped, **theirs}), encoding="utf-8")
        self.assertTrue(agy_hook.install_hook(self.hooks, second))
        self.assertEqual(self.read(), {**stopped, **theirs, **second})
        self.assertFalse(agy_hook.install_hook(self.hooks, second))

    def test_as_a_turn_starts_a_file_that_cannot_be_read_is_left_as_it_is(self) -> None:
        self.hooks.parent.mkdir(parents=True)
        for content in ('{"mine": {"enabled": true, "PreToolUse": [{"matcher": "*", "hooks": [', "[1, 2]", "not json"):
            self.hooks.write_text(content, encoding="utf-8")
            with self.assertLogs("coding_wand.agy_hook", level="WARNING") as logged:
                self.assertFalse(agy_hook.install_hook(self.hooks, self.entry, repair=False), content)
            self.assertIn("left as it is", "\n".join(logged.output))
            self.assertEqual(self.hooks.read_text(encoding="utf-8"), content)
            self.assertEqual([p.name for p in self.hooks.parent.iterdir()], ["hooks.json"])
        self.hooks.write_bytes(b"\xff\xfe not text")
        with self.assertLogs("coding_wand.agy_hook", level="WARNING"):
            self.assertFalse(agy_hook.install_hook(self.hooks, self.entry, repair=False))
        self.assertEqual(self.hooks.read_bytes(), b"\xff\xfe not text")
        for content in ('{"mine": {"Stop": []}}', "", None):
            if content is None:
                self.hooks.unlink()
            else:
                self.hooks.write_text(content, encoding="utf-8")
            self.assertTrue(agy_hook.install_hook(self.hooks, self.entry, repair=False), content)
            self.assertEqual(self.read(), {**(json.loads(content) if content else {}), **self.entry})
        self.hooks.write_text("not json", encoding="utf-8")
        with self.assertLogs("coding_wand.agy_hook", level="WARNING"):
            self.assertTrue(agy_hook.install_hook(self.hooks, self.entry))
        self.assertEqual(self.read(), self.entry)
        self.assertEqual(len([p for p in self.hooks.parent.iterdir() if ".bak-" in p.name]), 1)

    def test_a_lock_held_too_long_does_not_keep_the_bot_from_starting(self) -> None:
        import fcntl
        self.hooks.parent.mkdir(parents=True)
        holder = os.open(self.hooks.parent, os.O_RDONLY)
        self.addCleanup(os.close, holder)
        fcntl.flock(holder, fcntl.LOCK_EX)
        with mock.patch.object(agy_hook, "LOCK_WAIT_SECONDS", 0.2):
            self.assertTrue(agy_hook.install_hook(self.hooks, self.entry))
        self.assertEqual(self.read(), self.entry)

    def test_a_malformed_file_is_backed_up_before_our_group_replaces_it(self) -> None:
        self.hooks.parent.mkdir(parents=True)
        self.hooks.write_text('{"their-tool": {"Stop": []},}', encoding="utf-8")
        with self.assertLogs("coding_wand.agy_hook", level="WARNING") as logged:
            self.assertTrue(agy_hook.install_hook(self.hooks, self.entry))
        self.assertIn("is not JSON", logged.output[0])
        backups = sorted(p for p in self.hooks.parent.iterdir() if p.name.startswith("hooks.json.bak-"))
        self.assertEqual(len(backups), 1)
        self.assertRegex(backups[0].name, r"^hooks\.json\.bak-\d{8}-\d{6}$")
        self.assertIn(backups[0].name, logged.output[0])
        self.assertEqual(backups[0].read_text(encoding="utf-8"), '{"their-tool": {"Stop": []},}')
        self.assertEqual(self.read(), self.entry)
        self.hooks.write_text("[1, 2]", encoding="utf-8")
        with self.assertLogs("coding_wand.agy_hook", level="WARNING") as logged:
            agy_hook.install_hook(self.hooks, self.entry)
        self.assertIn("is not an object", logged.output[0])
        self.assertEqual(self.read(), self.entry)
        backups = sorted(p for p in self.hooks.parent.iterdir() if p.name.startswith("hooks.json.bak-"))
        self.assertEqual(len(backups), 2)
        self.assertEqual(sorted(p.read_text(encoding="utf-8") for p in backups), ['[1, 2]', '{"their-tool": {"Stop": []},}'])
        self.assertEqual(sorted(p.name for p in self.hooks.parent.iterdir() if not p.name.startswith("hooks.json.bak-")), ["hooks.json"])


if __name__ == "__main__":
    unittest.main()
