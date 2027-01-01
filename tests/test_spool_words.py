
from __future__ import annotations

import ast
import contextlib
import io
import os
import re
import string
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from coding_wand import board_spool, say_spool, send_spool, tell_spool, usage_spool, work_spool

MODULES = (say_spool, send_spool, tell_spool, usage_spool, work_spool, board_spool)
CHINESE = re.compile(r"[\u4e00-\u9fff]")
ASKING = {say_spool: ["hi"], send_spool: ["x.png"], tell_spool: ["--list"], usage_spool: [], work_spool: ["list"],
          board_spool: ["list"]}


def fields(template: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(template) if name}


def chinese_literals(module) -> list[str]:
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    documents = {id(node.value) for node in ast.walk(tree)
                 if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)}
    return [node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
            and id(node) not in documents and CHINESE.search(node.value)]


def run(module, args: list[str], language: str | None, **environment: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.dict(os.environ):
        for name in (send_spool.SEND_ENV, send_spool.ROOTS_ENV, send_spool.MAX_ENV, send_spool.LANGUAGE_ENV):
            os.environ.pop(name, None)
        os.environ.update(environment if language is None else {**environment, module.LANGUAGE_ENV: language})
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = module.main(list(args))
    return code, out.getvalue(), err.getvalue()


class TableTests(unittest.TestCase):
    def test_the_language_is_handed_over_under_one_name(self) -> None:
        self.assertEqual({module.LANGUAGE_ENV for module in MODULES}, {send_spool.LANGUAGE_ENV})

    def test_every_line_has_both_languages_with_the_same_placeholders(self) -> None:
        for module in MODULES:
            lines = chinese_literals(module)
            self.assertGreaterEqual(len(lines), 3, module.__name__)
            for line in lines:
                self.assertIn(line, module.EN, f"{module.__name__}: no English for {line!r}")
            for chinese, english in module.EN.items():
                self.assertEqual(fields(chinese), fields(english), f"{module.__name__}: {chinese!r}")
                self.assertNotRegex(english, CHINESE, module.__name__)
                self.assertNotIn("\u2014", english, module.__name__)

    def test_no_line_names_the_place_the_user_reads(self) -> None:
        for module in MODULES:
            for text in (*module.EN, *module.EN.values()):
                self.assertNotRegex(text, r"(?i)话题|频道|\btopics?\b|\bchannels?\b", module.__name__)

    def test_a_line_the_table_does_not_know_comes_out_as_it_is(self) -> None:
        with mock.patch.dict(os.environ, {say_spool.LANGUAGE_ENV: "en"}):
            self.assertEqual(say_spool.say("没有的一句 {called}"), "没有的一句 agent-say")


class LanguageTests(unittest.TestCase):
    def test_outside_a_task_each_says_so_in_the_language_it_was_given(self) -> None:
        for module in MODULES:
            name = module.COMMAND
            for language, begins in (("en", f"{name}: "), ("zh", f"{name}："), (None, f"{name}："), ("fr", f"{name}：")):
                code, out, err = run(module, ASKING[module], language)
                self.assertEqual((code, out), (2, ""), (name, language))
                self.assertTrue(err.startswith(begins), (name, language, err))
                self.assertEqual(bool(CHINESE.search(err)), language != "en", (name, language, err))
                self.assertIn(module.SEND_ENV, err)

    def test_the_usage_in_english_and_without_a_language_in_chinese(self) -> None:
        for module in (say_spool, send_spool, tell_spool, usage_spool, work_spool):
            for language in ("en", None):
                code, out, err = run(module, ["--help"], language)
                self.assertEqual((code, err), (0, ""), (module.COMMAND, language))
                self.assertTrue(out.startswith(f"Usage: {module.COMMAND}" if language else f"用法：{module.COMMAND}"), out)
                self.assertEqual(bool(CHINESE.search(out)), language is None, (module.COMMAND, out))
                self.assertNotIn("{", out)

    def test_run_by_path_alone_it_reads_the_language_from_the_environment(self) -> None:
        env = {name: value for name, value in os.environ.items() if name != send_spool.SEND_ENV}
        for module in MODULES:
            shown = {}
            for language in ("en", "zh"):
                shown[language] = subprocess.run(
                    [sys.executable, "-I", module.__file__, *ASKING[module]], env={**env, module.LANGUAGE_ENV: language},
                    capture_output=True, text=True, encoding="utf-8", timeout=60, stdin=subprocess.DEVNULL)
                self.assertEqual((shown[language].returncode, shown[language].stdout), (2, ""), module.COMMAND)
            self.assertTrue(shown["en"].stderr.startswith(f"{module.COMMAND}: "), shown["en"].stderr)
            self.assertNotRegex(shown["en"].stderr, CHINESE)
            self.assertTrue(shown["zh"].stderr.startswith(f"{module.COMMAND}："), shown["zh"].stderr)


class SendWordsTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        (self.tmp / "work").mkdir()
        self.files = [self.tmp / "work" / "a.txt", self.tmp / "work" / "b.txt"]
        for path in self.files:
            path.write_text("made up", encoding="utf-8")

    def send(self, language: str | None, *args: str, **more: str) -> tuple[int, str, str]:
        return run(send_spool, list(args), language, **{send_spool.SEND_ENV: str(self.tmp / "spool"), **more})

    def test_what_was_handed_over_is_said_in_the_turns_language_and_names_no_place(self) -> None:
        code, out, err = self.send("en", *map(str, self.files))
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(out.startswith("Handed to the Bot: a.txt, b.txt. It sends them to the user at once"), out)
        self.assertNotRegex(out, CHINESE)
        code, out, err = self.send(None, *map(str, self.files))
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(out.startswith("已交给 Bot：a.txt、b.txt。它会马上作为单独的消息发给用户，"), out)

    def test_its_refusals_in_english(self) -> None:
        missing = str(self.tmp / "work" / "none.txt")
        outside = self.tmp / "elsewhere.txt"
        outside.write_text("made up", encoding="utf-8")
        for args, more, said in (
            ([missing, missing], {}, f"agent-send: not a file, or not there; nothing was sent: {missing}, {missing}\n"),
            ([str(outside)], {send_spool.ROOTS_ENV: str(self.tmp / "work")},
             f"agent-send: only files in the workspace are sent, and these are not in it; nothing was sent: {outside}\n"),
            ([str(self.files[0])], {send_spool.MAX_ENV: "1"},
             f"agent-send: over the upload limit of 0 MB for one file; nothing was sent: {self.files[0]}. "
             "Split or compress them and send again.\n"),
        ):
            code, out, err = self.send("en", *args, **more)
            self.assertEqual((code, out, err), (1, "", said))


class WorkWordsTests(unittest.TestCase):
    STATUS = {"number": 2, "name": "n · w2", "state": "failed", "account": "b", "reason": "API Error: 500",
              "report": "/nowhere/report.md", "last_text": "x" * (work_spool.LAST_TEXT_CHARS + 1)}

    def test_a_workers_state_in_english(self) -> None:
        with mock.patch.dict(os.environ, {work_spool.LANGUAGE_ENV: "en"}):
            said = work_spool.describe(self.STATUS)
            unknown = work_spool.describe({"number": 3, "state": "resting"})
            none = work_spool.describe({"number": 4})
        self.assertEqual(said.splitlines()[:4], [
            "worker 2 (n · w2): failed, account b",
            "Reason: API Error: 500",
            "Report: /nowhere/report.md (the file is not there yet)",
            f"Its last message (the first {work_spool.LAST_TEXT_CHARS} characters):",
        ])
        self.assertNotRegex(said, CHINESE)
        self.assertEqual(unknown, "worker 3 (): resting")
        self.assertEqual(none, "worker 4 (): state unknown")

    def test_every_state_the_command_names_has_its_english(self) -> None:
        with mock.patch.dict(os.environ, {work_spool.LANGUAGE_ENV: "en"}):
            for state in work_spool.STATE_WORDS:
                self.assertNotRegex(work_spool.describe({"number": 1, "state": state}), CHINESE, state)

    def test_an_option_that_names_an_account_is_refused_in_english(self) -> None:
        code, out, err = run(work_spool, ["start", "brief.md", "--account", "b"], "en", **{work_spool.SEND_ENV: "/nowhere"})
        self.assertEqual((code, out), (2, ""))
        self.assertTrue(err.startswith("agent-work: there is no option that chooses an account."), err)


if __name__ == "__main__":
    unittest.main()
