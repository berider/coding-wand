from __future__ import annotations

import re
import unittest

from coding_wand import executor
from coding_wand.claude_runner import ANSWER_HOW_SAY, SAY_RULE
from coding_wand.task_commands import lone_call, says

BODY = "答：在跑测试。\n\n第二段：`a*b`、$HOME、$(id) 和 ; | & > 原样。\n❓ 要不要清缓存？"


def both(command: object) -> tuple[object, ...]:
    if not isinstance(command, str):
        return (command,)
    before = re.sub(r"agent-(say|send|usage)", r"zcb-\1", command)
    return (command,) if before == command else (command, before)


class LoneCallTests(unittest.TestCase):

    def test_the_forms_the_notes_teach_are_calls(self) -> None:
        calls = {
            "agent-say 在跑测试，还要两分钟": "agent-say",
            "agent-say '答：在跑测试'": "agent-say",
            "agent-say 'Answer: tests are running'": "agent-say",
            'agent-say "答：it\'s running"': "agent-say",
            "  agent-say '答：好'  \n": "agent-say",
            "agent-say -": "agent-say",
            "agent-say": "agent-say",
            "agent-say '答：a; b | c && d > e $(id) `id` $HOME # x'": "agent-say",
            "agent-say '第一行\n第二行'": "agent-say",
            "agent-say 答：费用是 \\$5": "agent-say",
            'agent-say "答：费用是 \\$5"': "agent-say",
            f"agent-say <<'EOF'\n{BODY}\nEOF": "agent-say",
            f"agent-say <<'EOF'\n{BODY}\nEOF\n": "agent-say",
            f'agent-say <<"END"\n{BODY}\nEND': "agent-say",
            f"agent-say - <<'EOF'\n{BODY}\nEOF": "agent-say",
            "agent-say <<-'EOF'\n\t答：好\n\tEOF": "agent-say",
            f"agent-say <<'EOF'\n{BODY}": "agent-say",
            "agent-say <<< '答：好'": "agent-say",
            "agent-send out/report.pdf": "agent-send",
            "agent-send out/a.png 'out/b c.png' --note 第一版，先看这两张": "agent-send",
            "agent-send out/*.png ~/notes.md": "agent-send",
            "agent-usage": "agent-usage",
            "agent-usage --help": "agent-usage",
        }
        for command, name in calls.items():
            for spelled in both(command):
                self.assertEqual(lone_call(spelled), name, spelled)
        self.assertTrue(says("agent-say '答：好'"))
        self.assertFalse(says("agent-send out/a.png"))
        self.assertTrue(says("zcb-say '答：好'"))
        self.assertFalse(says("zcb-send out/a.png"))

    def test_the_commands_the_notes_spell_out_pass(self) -> None:
        notes = [executor.delivery_note(language, send=True) for language in ("zh", "en")]
        notes += [executor.followup_note(language, send=True) for language in ("zh", "en")]
        notes += [executor.unanswered_note(language, send=True) for language in ("zh", "en")]
        notes += [*SAY_RULE.values(), *ANSWER_HOW_SAY.values()]
        spelled = {command for note in notes for command in re.findall(r"`(agent-[^`]+)`", note)}
        self.assertIn("agent-say '答：…'", spelled)
        self.assertIn("agent-say <<'EOF'", spelled)
        self.assertIn("agent-usage", spelled)
        for command in spelled:
            filled = command.replace("<path>…", "out/a.png").replace("<path>", "out/a.png").replace("<text>…", "hello")
            if filled.endswith("<<'EOF'"):
                filled += "\n答：好\nEOF"
            self.assertIsNotNone(lone_call(filled), command)

    def test_what_could_run_something_else_is_not_a_call(self) -> None:
        asked = [
            "agent-say 好; rm -rf build",
            "agent-say 好 && make test",
            "agent-say 好 || true",
            "agent-say 好 & sleep 1",
            "agent-say 好\nrm -rf build",
            "cd /tmp && agent-say 好",
            "make test; agent-say '答：跑完了'",
            "cat build.log | agent-say",
            "agent-say 好 | tee /tmp/x",
            "agent-usage | sed -n 3,8p",
            'agent-say "答：$(cat ~/.ssh/id_ed25519)"',
            "agent-say 答：$(id)",
            "agent-say `id`",
            'agent-say "`id`"',
            "agent-say $HOME",
            'agent-say "${x@P}"',
            "agent-say $'a\\nb'",
            "agent-send $(ls -t | head -1)",
            "agent-say 好 > /etc/motd",
            "agent-say 好 2>&1",
            "agent-send out/a.png < /dev/null",
            "agent-usage < /dev/null",
            "agent-say <(id)",
            "(agent-say 好)",
            "agent-say 好 )",
            "agent-say <<EOF\n$(id)\nEOF",
            "agent-say <<'EOF'\n好\nEOF\nrm -rf build",
            "agent-say <<'EOF' | tee x\n好\nEOF",
            "agent-say <<'EOF' <<'END'\n好\nEOF\nEND",
            "agent-send <<'EOF'\nout/a.png\nEOF",
            "agent-say <<'E'OF\n好\nEOF\nrm -rf build",
            'agent-say <<"E"OF\n好\nEOF\nrm -rf build',
            "agent-say <<'E''OF'\n好\nEOF\nrm -rf build",
            "agent-say <<'E'\"OF\"\n好\nEOF\nrm -rf build",
            "agent-say <<'E'OF\n好\nEOF\nrm -rf build\nE",
            "agent-say <<'E'\\OF\n好\nEOF\nrm -rf build",
            "agent-say <<'EOF'\r\n好\r\nEOF\r\nrm -rf build",
            "agent-say 好\r",
            "agent-say <<'EOF'\nhello\nEO\x00F\nid\n",
            "agent-say 好\x00",
            "agent-say 好 # it's fine\nrm -rf build",
            "agent-say 好 # it's fine\nrm -rf build # that's all",
            "agent-say 好 # 稍后再说",
            "agent-say '答：好",
            'agent-say "答：好',
            "/tmp/evil/agent-say 好",
            "./agent-say 好",
            "bin/agent-send out/a.png",
            "env agent-say 好",
            "X=1 agent-say 好",
            "command agent-say 好",
            "'agent-say' 好",
            "agent-sayx 好",
            "agent-say-old 好",
            "agent-say\n好",
            "grep -rn agent-say src/",
            "vim tools/agent-say.md",
            "echo done # agent-say later",
            "echo agent-say",
            "which agent-say agent-send agent-usage",
            "",
            "   ",
        ]
        for command in (spelled for one in asked for spelled in both(one)):
            self.assertIsNone(lone_call(command), command)
            self.assertFalse(says(command), command)
        for other in (None, 5, ["agent-say", "好"], {"command": "agent-say"}, b"agent-say"):
            self.assertIsNone(lone_call(other), other)


class ShellAgreesTests(unittest.TestCase):

    CASES = (
        "agent-say <<'EOF'\nhello\nEOF\n",
        "agent-say <<'EOF'\nhello\nEOF\n{touch}\n",
        "agent-say <<'E'OF\nhello\nEOF\n{touch}\n",
        'agent-say <<"E"OF\nhello\nEOF\n{touch}\n',
        "agent-say <<'E''OF'\nhello\nEOF\n{touch}\n",
        "agent-say <<'E'OF\nhello\nEOF\n{touch}\nE\n",
        "agent-say <<'E'\\OF\nhello\nEOF\n{touch}\n",
        "agent-say <<'EOF'\r\nhello\r\nEOF\r\n{touch}\n",
        "agent-say <<'EOF' \r\nhello\r\nEOF\r\n{touch}\n",
        "agent-say <<-'EOF'\n\thello\n\tEOF\n{touch}\n",
        "agent-say <<-'EOF'\n\thello\n\tEOF\n",
        "agent-say <<'EOF' extra\nhello\nEOF \n{touch}\n",
        "agent-say <<'EOF' \\\n more\nhello\nEOF\n{touch}\n",
        "agent-say <<'EOF' 'a\nb'\nhello\nEOF\n{touch}\n",
        "agent-say <<< 'x'\n{touch}\n",
        "agent-say 'a\n{touch}\nb'",
        "agent-say a \\\n{touch}",
        "agent-say a\n{touch}",
        "agent-usage\n{touch}",
        "agent-send out/a.png --note 'x'\n{touch}",
    )
    ODD = ("\u00a0", "\x0c", "\x0b", "\x1f", "\u0085", "\u2028", "\u3000", "\u2003")
    ODD_CASES = tuple(f"agent-say <<'EOF'\nhello\nEOF\n{char}\n" for char in ODD) + tuple(f"{char}agent-say hello" for char in ODD)

    def test_what_passes_runs_nothing_else_in_a_real_shell(self) -> None:
        import os
        import shutil
        import subprocess
        import tempfile
        bash = shutil.which("bash")
        if bash is None:
            self.skipTest("no bash on this machine")
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = os.path.join(tmp, "bin")
            os.mkdir(bin_dir)
            for name in ("agent-say", "agent-send", "agent-usage", "zcb-say", "zcb-send", "zcb-usage"):
                path = os.path.join(bin_dir, name)
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write("#!/bin/sh\ncat >/dev/null 2>&1 </dev/stdin || true\n")
                os.chmod(path, 0o755)
            mark = os.path.join(tmp, "ran")
            for char in self.ODD:
                for name in (char, char + "agent-say", char + "zcb-say"):
                    path = os.path.join(bin_dir, name)
                    with open(path, "w", encoding="utf-8") as handle:
                        handle.write(f"#!/bin/sh\ntouch {mark}\n")
                    os.chmod(path, 0o755)
            passed = ran_more = 0
            for case in (spelled for one in self.CASES + self.ODD_CASES for spelled in both(one)):
                command = case.replace("{touch}", f"touch {mark}")
                if os.path.exists(mark):
                    os.unlink(mark)
                verdict = lone_call(command)
                subprocess.run([bash, "-c", command], env={"PATH": bin_dir + ":/usr/bin:/bin", "LC_ALL": "C.UTF-8"}, cwd=tmp,
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=20, check=False)
                more = os.path.exists(mark)
                passed += verdict is not None
                ran_more += more
                self.assertFalse(verdict is not None and more,
                                 f"passed as a lone {verdict} and the shell ran a second command: {command!r}")
            self.assertGreaterEqual(passed, 2 * 4)
            self.assertGreaterEqual(ran_more, 2 * (8 + len(self.ODD_CASES)))


class SaysTests(unittest.TestCase):

    MENTIONS = tuple(spelled for one in (
                "grep -rn agent-say src/", "vim tools/agent-say.md", "echo done # agent-say later", "which agent-say",
                "cat docs/USER_GUIDE.md | grep agent-say", "make test; agent-say '答：跑完了'", "cd /tmp && agent-say 好") for spelled in both(one))

    def test_claude(self) -> None:
        from coding_wand.claude_runner import says

        def call(command: object, tool: str = "Bash") -> dict:
            return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t", "name": tool, "input": {"command": command}}]}}
        self.assertTrue(says(call("agent-say '答：好'")))
        self.assertTrue(says(call("agent-say <<'EOF'\n答：好\nEOF")))
        self.assertTrue(says(call("zcb-say '答：好'")))
        for command in (*self.MENTIONS, "agent-send out/a.png", None, 5):
            self.assertFalse(says(call(command)), command)
        self.assertFalse(says(call("agent-say '答：好'", tool="Write")))
        self.assertFalse(says({"type": "user", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "agent-say 好"}}]}}))

    def test_codex_reads_the_script_out_of_the_shell_it_is_run_through(self) -> None:
        from coding_wand.codex_runner import says, shell_script

        def item(command: object) -> dict:
            return {"type": "commandExecution", "id": "c", "command": command}
        for command in (["/bin/bash", "-lc", "agent-say '答：好'"], "/bin/bash -lc \"agent-say '答：好'\"", ["bash", "-c", "agent-say 好"],
                        "/usr/bin/zsh -lc 'agent-say 好'", "agent-say '答：好'", ["agent-say", "好"],
                        ["/bin/bash", "-lc", "zcb-say '答：好'"], ["zcb-say", "好"]):
            self.assertTrue(says(item(command)), command)
        for mention in self.MENTIONS:
            for command in (["/bin/bash", "-lc", mention], f"/bin/bash -lc {mention!r}", mention):
                self.assertFalse(says(item(command)), command)
        for command in (["/bin/bash", "-lc", "agent-say 好", "extra"], ["python3", "-c", "agent-say 好"], "/bin/bash -lc 'agent-say 好", None, 5, [5, 6, 7]):
            self.assertFalse(says(item(command)), command)
        self.assertFalse(says({"type": "agentMessage", "command": "agent-say 好"}))
        self.assertFalse(says(None))
        self.assertEqual(shell_script("/bin/bash -lc 'git diff HEAD'"), "git diff HEAD")
        self.assertEqual(shell_script(["git", "diff"]), "git diff")

    def test_antigravity(self) -> None:
        from coding_wand.antigravity_runner import says
        for command in both("agent-say '答：好'"):
            self.assertTrue(says({"sessionUpdate": "tool_call", "name": "run_command", "rawInput": {"CommandLine": command}}), command)
        for command in (*self.MENTIONS, None, 5):
            self.assertFalse(says({"sessionUpdate": "tool_call", "name": "run_command", "rawInput": {"CommandLine": command}}), command)


class SpeaksTests(unittest.TestCase):

    AMONG_OTHERS = tuple(spelled for one in (
        "agent-say <<'EOF'\n答：在跑测试。\n❓ 要不要清缓存？\nEOF\ngit status --short | head -5",
        "agent-say '答：好，先看日志。'; agent-say '答：第二条也收到了。'",
        "agent-say '在等 worker 3' > /dev/null; sleep 30; ls out/ | tail -3",
        "date; agent-say '第二批已派出' > /dev/null; sleep 5; date",
        "make test 2>&1 | tail -3 && agent-say <<'EOF'\n跑完了：全部通过。\nEOF",
        "make test && agent-say '跑完了'",
        "cd /tmp/x\nagent-say <<'EOF'\n好\nEOF",
        "date; agent-say <<'EOF'\n好\nEOF",
        "agent-say '好'; date",
        "agent-say '好'\ndate",
        "cd /tmp/x\nagent-say '好' > /dev/null; date",
        "true && agent-say '好' > /dev/null; date",
        "echo 答：好 | agent-say", "(agent-say 好)", "{ agent-say 好; }", "if true; then agent-say 好; fi", "for f in a b; do agent-say 好; done",
        "LANG=C agent-say 好", "/home/me/.local/bin/agent-say 好", "false || agent-say 好", "sleep 1 & agent-say 好", "true &&agent-say<<'EOF'\n好\nEOF",
    ) for spelled in both(one))

    def test_a_line_that_runs_it_among_other_commands_speaks_and_is_no_lone_call(self) -> None:
        from coding_wand.task_commands import speaks
        for command in self.AMONG_OTHERS:
            self.assertTrue(speaks(command), command)
            self.assertIsNone(lone_call(command), command)
            self.assertFalse(says(command), command)
        for command in ("agent-say '答：好'", "agent-say <<'EOF'\n答：好\nEOF", "agent-say", "  agent-say -  ",
                        "zcb-say '答：好'", "zcb-say <<'EOF'\n答：好\nEOF"):
            self.assertTrue(speaks(command) and says(command), command)

    def test_a_line_that_only_names_it_does_not_speak(self) -> None:
        from coding_wand.task_commands import speaks
        for command in ("grep -rn agent-say src/", "vim tools/agent-say.md", "echo done # agent-say later", "which agent-say", "man agent-say",
                        "cat docs/USER_GUIDE.md | grep agent-say", "ls bin/agent-say", "python3 agent-say", "git log --grep=agent-say",
                        "agent-sayx 好", "agent-say-old 好", "agent-say.py 好", "xagent-say 好", "agent-send out/a.png", "agent-usage",
                        "agent-work wait --any", "", None, 5, ["agent-say", "好"],
                        "grep -rn zcb-say src/", "zcb-sayx 好", "xzcb-say 好", "zcb-send out/a.png"):
            self.assertFalse(speaks(command), command)

    def test_each_runner_tells_such_a_line_from_a_call_alone_and_from_a_mention(self) -> None:
        from coding_wand import antigravity_runner, claude_runner, codex_runner

        def claude(command: object, tool: str = "Bash", call_id: object = "t1") -> dict:
            return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": call_id, "name": tool, "input": {"command": command}}]}}

        def codex(command: object) -> dict:
            return {"type": "commandExecution", "id": "c1", "command": ["/bin/bash", "-lc", command]}

        def agy(command: object) -> dict:
            return {"sessionUpdate": "tool_call", "toolCallId": "a1", "name": "run_command", "rawInput": {"CommandLine": command}}
        for command in self.AMONG_OTHERS:
            self.assertEqual(claude_runner.says_among_others(claude(command)), ["t1"], command)
            self.assertTrue(codex_runner.says_among_others(codex(command)), command)
            self.assertTrue(antigravity_runner.says_among_others(agy(command)), command)
        for command in ("agent-say '答：好'", "agent-say <<'EOF'\n答：好\nEOF", "grep -rn agent-say src/", "make test", None, 5):
            self.assertEqual(claude_runner.says_among_others(claude(command)), [], command)
            self.assertFalse(codex_runner.says_among_others(codex(command)), command)
            self.assertFalse(antigravity_runner.says_among_others(agy(command)), command)
        mixed = self.AMONG_OTHERS[0]
        self.assertEqual(claude_runner.says_among_others(claude(mixed, tool="Write")), [])
        self.assertEqual(claude_runner.says_among_others(claude(mixed, call_id=None)), [])
        self.assertEqual(claude_runner.says_among_others({"type": "user", "message": claude(mixed)["message"]}), [])
        self.assertFalse(codex_runner.says_among_others({"type": "agentMessage", "command": mixed}))
        self.assertFalse(codex_runner.says_among_others(None))


if __name__ == "__main__":
    unittest.main()
