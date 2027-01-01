
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from coding_wand.turn_diff import apply_patch, fence, read_turn_diff, split_git_diff


def codex_diff(thread: str, turn: str, diff: Any) -> dict:
    return {"jsonrpc": "2.0", "method": "turn/diff/updated", "params": {"threadId": thread, "turnId": turn, "diff": diff}}


def agy_edit(call: str, path: str, new: str, old: str | None = None, *, status: str = "completed") -> dict:
    block = {"type": "diff", "path": path, "newText": new}
    if old is not None:
        block["oldText"] = old
    return {"received": {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "s1", "update": {
        "sessionUpdate": "tool_call_update", "toolCallId": call, "name": "edit_file", "status": status,
        "kind": "edit", "content": [block]}}}}


def claude_use(use_id: str, name: str, inputs: dict, *, sub: bool = False) -> dict:
    return {"type": "assistant", "parent_tool_use_id": "agent-1" if sub else None,
            "message": {"role": "assistant", "content": [{"type": "tool_use", "id": use_id, "name": name, "input": inputs}]}}


def claude_result(use_id: str, outcome: Any, *, sub: bool = False, error: bool = False) -> dict:
    item = {"type": "tool_result", "tool_use_id": use_id, "content": "ok"}
    if error:
        item["is_error"] = True
    return {"type": "user", "parent_tool_use_id": "agent-1" if sub else None,
            "message": {"role": "user", "content": [item]}, "tool_use_result": outcome}


def edit_result(path: str, original: str, old: str, new: str, hunks: list) -> dict:
    return {"filePath": path, "oldString": old, "newString": new, "originalFile": original,
            "structuredPatch": hunks, "userModified": False, "replaceAll": False}


class TurnDiffTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.cwd = str(self.root / "work")
        Path(self.cwd).mkdir()

    def log(self, records: list, *, tail: str = "") -> Path:
        path = self.root / "turn.jsonl"
        path.write_text("".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records) + tail,
                        encoding="utf-8")
        return path

    def at(self, name: str) -> str:
        return str(Path(self.cwd) / name)

    def main_edit(self, use_id: str, path: str, original: str, hunks: list) -> list:
        return [claude_use(use_id, "Edit", {"file_path": path}),
                claude_result(use_id, edit_result(path, original, "", "", hunks))]

    def sub_edit(self, use_id: str, path: str, old: str, new: str) -> list:
        return [claude_use(use_id, "Edit", {"file_path": path, "old_string": old, "new_string": new}, sub=True),
                claude_result(use_id, None, sub=True)]


    def test_codex_takes_the_last_cumulative_turn_diff_and_counts_its_commands(self) -> None:
        first = "diff --git a/notes.txt b/notes.txt\n--- a/notes.txt\n+++ b/notes.txt\n@@ -1 +1 @@\n-one\n+ONE\n"
        last = first + ("diff --git a/plan.md b/plan.md\nnew file mode 100644\n--- /dev/null\n+++ b/plan.md\n"
                        "@@ -0,0 +1,2 @@\n+step\n+--- not a header\n")
        command = {"method": "item/completed", "params": {"item": {"type": "commandExecution", "id": "x1", "status": "completed"}}}
        diff = read_turn_diff(self.log([
            codex_diff("t1", "u1", first), command,
            {"method": "item/completed", "params": {"item": {"type": "commandExecution", "id": "x2"}}},
            codex_diff("t1", "u1", last),
        ]), "codex", self.cwd)
        self.assertEqual([(c.path, c.added, c.removed, c.exact) for c in diff.files],
                         [("notes.txt", 1, 1, True), ("plan.md", 2, 0, True)])
        self.assertEqual(diff.text(), last)
        self.assertEqual((diff.skipped, diff.too_large, diff.commands), (0, False, 2))

    def test_a_deleted_file_is_named_from_its_old_path(self) -> None:
        ((path, added, removed, _text),) = split_git_diff("diff --git a/old.txt b/old.txt\ndeleted file mode 100644\n"
                                                         "--- a/old.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-gone\n")
        self.assertEqual((path, added, removed), ("old.txt", 0, 1))


    def test_agy_diffs_each_file_from_its_first_old_text_to_its_last_new_text(self) -> None:
        execute = agy_edit("x1", self.at("ignored"), "")
        execute["received"]["params"]["update"].update(kind="execute", name="run_command", content=[])
        mcp = agy_edit("x2", self.at("ignored"), "")
        mcp["received"]["params"]["update"].update(kind="execute", name="call_mcp_tool", content=[])
        diff = read_turn_diff(self.log([
            {"argv": ["agy", "acp"], "cwd": self.cwd},
            {"sent": {"jsonrpc": "2.0", "method": "session/prompt", "params": {"prompt": [{"type": "text", "text": "diff"}]}}},
            {"received": {"jsonrpc": "2.0", "method": "session/request_permission", "params": {"toolCall": {
                "content": [{"type": "diff", "path": self.at("notes.txt"), "oldText": "b", "newText": "B"}]}}}},
            agy_edit("c1", self.at("notes.txt"), "a\nB\nc\n", "a\nb\nc\n"),
            agy_edit("c2", self.at("notes.txt"), "a\nB\nC\n", "a\nB\nc\n"),
            agy_edit("c3", self.at("todo.txt"), "first\n"),
            agy_edit("c4", self.at("skipped.txt"), "x\n", "y\n", status="in_progress"),
            execute, execute, mcp,
        ]), "antigravity", self.cwd)
        notes, todo = diff.files
        self.assertEqual((notes.path, notes.added, notes.removed), ("notes.txt", 2, 2))
        self.assertIn("-b\n-c\n+B\n+C\n", notes.text)
        self.assertEqual((todo.path, todo.added, todo.removed), ("todo.txt", 1, 0))
        self.assertTrue(todo.text.startswith("--- /dev/null\n+++ b/todo.txt\n"), todo.text)
        self.assertEqual(diff.commands, 1)

    def test_agy_completed_edit_without_a_diff_block_is_counted(self) -> None:
        record = agy_edit("c1", self.at("notes.txt"), "x\n")
        record["received"]["params"]["update"]["content"] = [{"type": "content", "content": {"type": "text", "text": "ok"}}]
        diff = read_turn_diff(self.log([record]), "antigravity", self.cwd)
        self.assertEqual((diff.files, diff.skipped), ([], 1))


    def test_claude_two_edits_of_one_file_make_one_diff_from_first_before_to_last_after(self) -> None:
        path = self.at("notes.txt")
        diff = read_turn_diff(self.log([
            *self.main_edit("e1", path, "alpha\nbeta\ngamma\n", [{"oldStart": 1, "oldLines": 3, "newStart": 1, "newLines": 3,
                                                                  "lines": [" alpha", "-beta", "+BETA", " gamma"]}]),
            claude_use("b1", "Bash", {"command": "make"}),
            claude_use("b2", "Bash", {"command": "make"}, sub=True),
            *self.main_edit("e2", path, "alpha\nBETA\ngamma\n", [{"oldStart": 1, "oldLines": 3, "newStart": 1, "newLines": 4,
                                                                  "lines": [" alpha", " BETA", "-gamma", "+GAMMA", "+delta"]}]),
        ]), "claude", self.cwd)
        (change,) = diff.files
        self.assertTrue(change.exact)
        self.assertEqual((change.path, change.added, change.removed), ("notes.txt", 3, 2))
        self.assertEqual(change.text, "--- a/notes.txt\n+++ b/notes.txt\n@@ -1,3 +1,4 @@\n alpha\n-beta\n-gamma\n+BETA\n+GAMMA\n+delta\n")
        self.assertEqual(diff.commands, 2)

    def test_claude_write_create_and_overwrite(self) -> None:
        new, old = self.at("new.txt"), self.at("old.txt")
        diff = read_turn_diff(self.log([
            claude_use("w1", "Write", {"file_path": new, "content": "one\ntwo"}),
            claude_result("w1", {"type": "create", "filePath": new, "content": "one\ntwo", "structuredPatch": [],
                                 "originalFile": None, "userModified": False}),
            claude_use("w2", "Write", {"file_path": old, "content": "kept\nnew\n"}),
            claude_result("w2", {"type": "update", "filePath": old, "content": "kept\nnew\n", "originalFile": "kept\nold\n",
                                 "structuredPatch": [], "userModified": False}),
        ]), "claude", self.cwd)
        created, overwritten = diff.files
        self.assertEqual(created.text, "--- /dev/null\n+++ b/new.txt\n@@ -0,0 +1,2 @@\n+one\n+two\n\\ No newline at end of file\n")
        self.assertEqual((overwritten.added, overwritten.removed), (1, 1))
        self.assertIn(" kept\n-old\n+new\n", overwritten.text)

    def test_one_line_per_file_and_honest_totals_with_sub_agents(self) -> None:
        a, b = self.at("a.py"), self.at("b.py")
        records = [
            *self.main_edit("m1", a, "l1\nl2\nl3\n", [{"oldStart": 1, "oldLines": 1, "lines": ["-l1", "+X"]}]),
            *self.sub_edit("s1", a, "l2\n", "Y\n"),
            *self.main_edit("m2", a, "X\nY\nl3\n", [{"oldStart": 3, "oldLines": 1, "lines": ["-l3", "+Z"]}]),
        ]
        for n in range(5):
            records += self.sub_edit(f"t{n}", b, f"b{n}", f"B{n}")
        records += [claude_use("w1", "Write", {"file_path": self.at("c.txt"), "content": "made\n"}, sub=True),
                    claude_result("w1", None, sub=True)]
        diff = read_turn_diff(self.log(records), "claude", self.cwd)
        self.assertEqual([(c.path, c.added, c.removed, c.exact, c.sub_edits) for c in diff.files],
                         [("a.py", 3, 3, True, 1), ("b.py", 5, 5, False, 5), ("c.txt", 1, 0, False, 1)])
        self.assertEqual((diff.added, diff.removed), (9, 8))
        text = diff.text()
        self.assertLess(text.index("+++ b/a.py"), text.index("以下是子 agent 改动的片段"))
        positions = [text.index(f"+B{n}") for n in range(5)]
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn("+++ b/c.txt", text[positions[0]:positions[-1]])

    def test_an_edit_that_cannot_be_rebuilt_is_counted_not_shown(self) -> None:
        path = self.at("notes.txt")
        diff = read_turn_diff(self.log(self.main_edit("e1", path, "something else\n", [
            {"oldStart": 1, "oldLines": 1, "lines": ["-not there", "+here"]}])), "claude", self.cwd)
        self.assertEqual((diff.files, diff.skipped), ([], 1))

    def test_unknown_and_failed_records_are_skipped_and_counted(self) -> None:
        path = self.at("notes.txt")
        diff = read_turn_diff(self.log([
            claude_use("m1", "MultiEdit", {"file_path": path, "edits": []}),
            claude_result("m1", {"filePath": path}),
            claude_use("e1", "Edit", {"file_path": path, "old_string": "a", "new_string": "b"}),
            claude_result("e1", None),
            claude_use("e2", "Edit", {"file_path": path, "old_string": "a", "new_string": "b"}),
            claude_result("e2", "Error: String to replace not found", error=True),
            claude_use("e3", "Edit", {"file_path": path, "old_string": "a", "new_string": "b"}),
            claude_result("e3", {"filePath": path, "something": "new"}),
            ["a", "list"], "a string", 7,
        ]), "claude", self.cwd)
        self.assertEqual((diff.files, diff.skipped), ([], 3))

    def test_an_empty_log_and_a_cut_last_line(self) -> None:
        empty = self.root / "empty.jsonl"
        empty.write_bytes(b"")
        self.assertEqual(read_turn_diff(empty, "claude", self.cwd).files, [])
        path = self.at("notes.txt")
        cut = json.dumps(claude_result("e2", {"filePath": path, "structuredPatch": []}))[:40]
        diff = read_turn_diff(self.log([
            claude_use("w1", "Write", {"file_path": path, "content": "x\n"}),
            claude_result("w1", {"type": "create", "filePath": path, "content": "x\n", "structuredPatch": []}),
        ], tail=cut), "claude", self.cwd)
        self.assertEqual(([c.path for c in diff.files], diff.skipped), (["notes.txt"], 0))

    def test_logs_of_another_format_do_not_raise(self) -> None:
        for backend in ("claude", "codex", "antigravity"):
            diff = read_turn_diff(self.log([
                {"type": "system", "subtype": "init"},
                {"received": "not a message"},
                {"method": "session/update", "params": None},
                {"message": {"content": "tool_use as text"}},
                {"method": "turn/diff/updated", "params": "commandExecution"},
            ], tail="\x00\xff not json tool_use\n"), backend, self.cwd)
            self.assertEqual(diff.files, [], backend)

    def test_past_the_bound_it_gives_up_instead_of_holding_everything(self) -> None:
        big = "line\n" * 400
        records = [agy_edit(f"c{n}", self.at(f"f{n}.txt"), big, big + "x\n") for n in range(10)]
        diff = read_turn_diff(self.log(records), "antigravity", self.cwd, limit=10_000)
        self.assertTrue(diff.too_large)
        self.assertEqual(diff.files, [])
        long_line = self.log([{"type": "assistant", "message": {"content": "y" * 50_000}}],
                             tail=json.dumps(claude_use("w1", "Write", {"file_path": "/a", "content": "z" * 50_000})) + "\n")
        self.assertTrue(read_turn_diff(long_line, "claude", self.cwd, limit=10_000).too_large)
        quiet = self.log([{"type": "assistant", "message": {"content": "y" * 50_000}}])
        self.assertFalse(read_turn_diff(quiet, "claude", self.cwd, limit=10_000).too_large)

    def test_a_file_too_long_to_compare_is_listed_without_counts(self) -> None:
        import time
        many = "".join(f"line {n}\n" for n in range(6000))
        changed = "".join(f"LINE {n}\n" if n % 10 == 0 else f"line {n}\n" for n in range(6000))
        started = time.monotonic()
        diff = read_turn_diff(self.log([agy_edit("c1", self.at("data.csv"), changed, many)]), "antigravity", self.cwd)
        self.assertLess(time.monotonic() - started, 2)
        (change,) = diff.files
        self.assertTrue(change.too_big)
        self.assertEqual((change.added, change.removed, change.text, diff.text()), (None, None, "", ""))

    def test_the_missing_log_is_the_callers_to_say(self) -> None:
        with self.assertRaises(FileNotFoundError):
            read_turn_diff(self.root / "gone.jsonl", "claude", self.cwd)


    def test_a_control_character_in_a_path_is_shown_as_a_space_for_every_back_end(self) -> None:
        name = "a\n@**all**`b.py"
        claude = read_turn_diff(self.log([
            claude_use("w1", "Write", {"file_path": self.at(name), "content": "x\n"}),
            claude_result("w1", {"type": "create", "filePath": self.at(name), "content": "x\n"})]), "claude", self.cwd)
        agy = read_turn_diff(self.log([agy_edit("c1", self.at(name), "x\n")]), "antigravity", self.cwd)
        codex = read_turn_diff(self.log([codex_diff("t", "u", "diff --git a/x b/x\n--- /dev/null\n+++ b/a\t@**all**`b.py\n"
                                                              "@@ -0,0 +1 @@\n+x\n")]), "codex", self.cwd)
        for diff in (claude, agy, codex):
            self.assertEqual(diff.files[0].path, "a @**all**ˋb.py")


    SECRET = "SECRET-VALUE-2030"

    def assert_withheld(self, diff, name: str, added: int, removed: int) -> None:
        self.assertNotIn(self.SECRET, diff.text())
        (change,) = [c for c in diff.files if c.withheld]
        self.assertTrue(change.path.endswith(name), change.path)
        self.assertEqual((change.added, change.removed), (added, removed))

    def test_a_claude_edit_of_an_env_file_is_counted_without_content(self) -> None:
        path = self.at(".env")
        diff = read_turn_diff(self.log(self.main_edit("e1", path, "KEY=old\n", [
            {"oldStart": 1, "oldLines": 1, "lines": ["-KEY=old", f"+KEY={self.SECRET}"]}])), "claude", self.cwd)
        self.assert_withheld(diff, ".env", 1, 1)

    def test_a_symlinked_env_is_judged_by_the_name_the_log_gives(self) -> None:
        target = Path(self.cwd) / "shared" / "prod.vars"
        target.parent.mkdir()
        target.write_text("x\n")
        (Path(self.cwd) / ".env").symlink_to(target)
        diff = read_turn_diff(self.log(self.main_edit("e1", self.at(".env"), "x\n", [
            {"oldStart": 1, "oldLines": 1, "lines": ["-x", f"+{self.SECRET}"]}])), "claude", self.cwd)
        self.assert_withheld(diff, "prod.vars", 1, 1)

    def test_an_env_under_a_very_long_path_is_withheld(self) -> None:
        deep = "/" + "/".join(["d" * 50] * 6) + "/.env"
        diff = read_turn_diff(self.log([agy_edit("c1", deep, self.SECRET + "\n")]), "antigravity", self.cwd)
        self.assert_withheld(diff, ".env", 1, 0)

    def test_a_codex_section_for_a_key_file_is_withheld_and_the_rest_kept(self) -> None:
        text = ("diff --git a/deploy/api.key b/deploy/api.key\n--- /dev/null\n+++ b/deploy/api.key\n"
                f"@@ -0,0 +1 @@\n+{self.SECRET}\n"
                "diff --git a/notes.txt b/notes.txt\n--- a/notes.txt\n+++ b/notes.txt\n@@ -1 +1 @@\n-a\n+b\n")
        diff = read_turn_diff(self.log([codex_diff("t", "u", text)]), "codex", self.cwd)
        self.assert_withheld(diff, "deploy/api.key", 1, 0)
        self.assertIn("-a\n+b\n", diff.text())

    def test_an_agy_edit_of_auth_json_is_withheld(self) -> None:
        diff = read_turn_diff(self.log([agy_edit("c1", self.at("Auth.JSON"), f'{{"token": "{self.SECRET}"}}\n')]),
                              "antigravity", self.cwd)
        self.assert_withheld(diff, "Auth.JSON", 1, 0)

    def test_a_sub_agent_fragment_for_a_token_file_is_withheld(self) -> None:
        path = self.at("x.token")
        diff = read_turn_diff(self.log([
            claude_use("s1", "Write", {"file_path": path, "content": self.SECRET + "\n"}, sub=True),
            claude_result("s1", None, sub=True),
        ]), "claude", self.cwd)
        self.assert_withheld(diff, "x.token", 1, 0)
        self.assertEqual(diff.files[0].sub_edits, 1)

    def test_which_names_look_like_credentials(self) -> None:
        from coding_wand.turn_diff import looks_secret
        for name in (".env", ".env.local", "prod.env", ".envrc", "a/b/server.PEM", "id_rsa.pub", "credentials",
                     "gcp-credentials.json", "service-account.json", "token.json", "secrets.yaml", "bot-keyfile",
                     ".credentials.json", ".npmrc", ".pgpass", ".git-credentials", "kubeconfig", "rclone.conf",
                     "cookies.txt", "/x/y\\.env"):
            self.assertTrue(looks_secret(name), name)
        for name in ("env.txt", "notes.md", "keys.py", "credentials.py", "secrets.py", ".env.example",
                     "secrets.yaml.sample", "config.json.dist", "auth.json.md"):
            self.assertFalse(looks_secret(name), name)


    def test_apply_patch_keeps_line_endings_and_a_missing_last_newline(self) -> None:
        self.assertEqual(apply_patch("a\r\nb\r\n", [{"oldStart": 1, "oldLines": 2, "newStart": 1, "newLines": 3,
                                                     "lines": [" a", "-b", "+B", "+c"]}]), "a\r\nB\r\nc\r\n")
        self.assertEqual(apply_patch("a\nb", [{"oldStart": 2, "oldLines": 1, "newStart": 2, "newLines": 1,
                                               "lines": ["-b", "\\ No newline at end of file", "+B",
                                                         "\\ No newline at end of file"]}]), "a\nB")
        self.assertIsNone(apply_patch("a\n", [{"oldStart": 5, "oldLines": 1, "lines": ["-a"]}]))

    def test_a_fence_is_longer_than_any_backticks_in_the_diff(self) -> None:
        for text in ("+plain\n", " ```\n+````python\n"):
            run = fence(text)
            self.assertTrue(set(run) == {"`"} and len(run) >= 3)
            self.assertNotIn(run, text)


if __name__ == "__main__":
    unittest.main()
