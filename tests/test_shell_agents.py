from __future__ import annotations

import unittest

from coding_wand import i18n
from coding_wand.shell_agents import ShellAgents, ShellAgentSummary, started

CODEX, AGY, CLAUDE = "codex", "antigravity", "claude"


class RecogniserTests(unittest.TestCase):

    def test_the_forms_start_an_agent(self) -> None:
        forms = {
            "codex exec 'fix the test'": [(CODEX, False)],
            "codex e 'fix the test'": [(CODEX, False)],
            "~/.local/bin/codex exec -C /tmp/wt --disable multi_agent -c agents.enabled=false 'brief'": [(CODEX, False)],
            "codex -m some-model exec 'x'": [(CODEX, False)],
            "agy -p 'review this'": [(AGY, False)],
            "agy --print 'review this'": [(AGY, False)],
            "claude -p 'hello'": [(CLAUDE, False)],
            "claude --print 'hello'": [(CLAUDE, False)],
            "/usr/local/bin/claude -p hi": [(CLAUDE, False)],
            ".venv/bin/python -I tools/agy_headless.py /tmp/out /tmp/wd /tmp/prompt.md --model m": [(AGY, False)],
            "python3 tools/agy_headless.py a b c": [(AGY, False)],
            "tools/agy_headless.py a b c": [(AGY, False)],
            "nohup codex exec x": [(CODEX, False)],
            "setsid codex exec x": [(CODEX, False)],
            "timeout 600 codex exec x": [(CODEX, False)],
            "timeout -k 5 -s INT 10m claude -p x": [(CLAUDE, False)],
            "env FOO=1 BAR=2 agy -p x": [(AGY, False)],
            "env -u HOME codex exec x": [(CODEX, False)],
            "FOO=1 claude -p x": [(CLAUDE, False)],
            "bash -lc \"agy -p 'q'\"": [(AGY, False)],
            "out=$(codex exec x); echo \"$out\"": [(CODEX, False)],
            "echo \"$(claude -p x)\"": [(CLAUDE, False)],
            "cd /tmp && codex exec x 2>&1 | tail -5": [(CODEX, False)],
            "x=$((1 + 2)) codex exec y": [(CODEX, False)],
            "codex exec \\\n  -C /tmp 'x'": [(CODEX, False)],
        }
        for command, expected in forms.items():
            self.assertEqual(started(command), expected, command)

    def test_two_programs_in_one_line_count_two(self) -> None:
        self.assertEqual(started("codex exec a && agy -p b"), [(CODEX, False), (AGY, False)])
        self.assertEqual(started("codex exec a; codex exec b"), [(CODEX, False), (CODEX, False)])
        self.assertEqual(started("claude -p a\nclaude -p b"), [(CLAUDE, False), (CLAUDE, False)])

    def test_a_line_that_detaches_it_says_so(self) -> None:
        house = ("nohup setsid bash -c 'codex exec x > /tmp/l 2>&1; echo \"exit $?\" > /tmp/d' "
                 "> /dev/null 2>&1 &")
        self.assertEqual(started(house), [(CODEX, True)])
        self.assertEqual(started("codex exec a & claude -p b"), [(CODEX, True), (CLAUDE, False)])
        self.assertEqual(started("(codex exec a; claude -p b) &"), [(CODEX, True), (CLAUDE, True)])
        self.assertEqual(started("codex exec a 2>&1; agy -p b &> log"), [(CODEX, False), (AGY, False)])

    def test_mentions_are_not_starts(self) -> None:
        traps = [
            "echo codex exec x",
            "echo 'run codex exec now'",
            "printf '%s\\n' \"claude -p x\"",
            "grep -rn 'codex exec' src/",
            "grep -rn agy_headless src/ tools/",
            "rg 'claude -p'",
            "cat tools/agy_headless.py",
            "ls ~/.codex/codex /usr/bin/claude",
            "vim codex",
            "# codex exec x",
            "echo hi # claude -p x",
            "git commit -m 'claude -p in a message'",
            "cat <<'EOF'\ncodex exec x\nagy -p y\nEOF",
            "cat > /tmp/note.md <<EOF\nclaude -p z\nEOF",
            "python3 -c 'import os; os.system(\"codex exec x\")'",
            "python3 -m codex exec",
            "bash run-codex.sh",
            "./codex-notes.sh exec",
            "codex --version",
            "codex login status",
            "codex exec --help",
            "claude 'interactive'",
            "claude -p --help",
            "agy --version",
            "",
        ]
        for command in traps:
            self.assertEqual(started(command), [], command)
        self.assertEqual(started(None), [])
        self.assertEqual(started(["codex", "exec"]), [])

    def test_a_heredoc_body_is_data_and_what_follows_it_is_read(self) -> None:
        self.assertEqual(started("cat <<'EOF'\ncodex exec x\nEOF\nclaude -p y"), [(CLAUDE, False)])
        self.assertEqual(started("cat <<-END\n\tcodex exec x\n\tEND\ncodex e y"), [(CODEX, False)])


class TrackerTests(unittest.TestCase):
    def test_foreground_runs_until_its_result(self) -> None:
        agents = ShellAgents()
        agents.call("t1", "codex exec x")
        agents.call("t2", "ls -la")
        self.assertEqual(agents.summary(), ShellAgentSummary(((CODEX, 1),), running=1))
        agents.result("t1")
        self.assertEqual(agents.summary(), ShellAgentSummary(((CODEX, 1),), running=0))
        self.assertFalse(agents.known("t2"))

    def test_a_denied_call_is_not_counted(self) -> None:
        agents = ShellAgents()
        agents.call("t1", "claude -p x")
        agents.denied("t1")
        agents.result("t1")
        self.assertIsNone(agents.summary())

    def test_a_background_call_runs_until_its_task_ends(self) -> None:
        agents = ShellAgents()
        agents.call("t1", "agy -p x", background=True)
        agents.result("t1", task="b1")
        self.assertEqual(agents.summary().running, 1)
        agents.task_ended("b1")
        self.assertEqual(agents.summary().running, 0)
        agents.call("t2", "codex exec y")
        agents.task("t2", "b2", background=False)
        agents.moved("b2")
        agents.result("t2")
        self.assertEqual(agents.summary(), ShellAgentSummary(((CODEX, 1), (AGY, 1)), running=1))
        agents.task_ended("b2")
        self.assertEqual(agents.summary().running, 0)

    def test_a_detached_one_is_counted_and_never_running(self) -> None:
        agents = ShellAgents()
        agents.call("t1", "nohup codex exec x > log 2>&1 &")
        self.assertEqual(agents.summary(), ShellAgentSummary(((CODEX, 1),), running=0, detached=1))


class TextTests(unittest.TestCase):
    def test_the_line(self) -> None:
        summary = ShellAgentSummary(((CODEX, 1), (AGY, 2)), running=1, detached=1)
        with i18n.use("zh"):
            self.assertEqual(summary.text(), "其他 CLI 3（Codex 1 · Antigravity 2；运行 1 · 已脱离 1 不跟踪）")
            self.assertEqual(ShellAgentSummary(((CLAUDE, 2),)).text(), "其他 CLI 2（Claude 2）")
        with i18n.use("en"):
            self.assertEqual(summary.text(), "other CLIs 3 (Codex 1 · Antigravity 2; running 1 · 1 detached, not followed)")


class ReaderFailsTests(unittest.TestCase):
    def test_a_line_the_reader_fails_on_is_not_counted_and_nothing_is_raised(self) -> None:
        from unittest import mock

        from coding_wand import shell_agents

        agents = ShellAgents()
        with mock.patch.object(shell_agents, "started", side_effect=RuntimeError("made up")), \
                self.assertLogs("coding_wand.shell_agents", level="ERROR"):
            agents.call("call-1", "codex exec 'x'")
        self.assertIsNone(agents.summary())
        agents.call("call-2", "codex exec 'x'")
        self.assertEqual(agents.summary().total, 1)


if __name__ == "__main__":
    unittest.main()
