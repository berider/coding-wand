from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from coding_wand.pricing import Price, Pricing
import uuid
from pathlib import Path

from coding_wand.claude_runner import (
    CONSOLE_ENTRYPOINT,
    ENTRYPOINT,
    is_bot_entrypoint,
    ClaudeRunner,
    TaskItem,
    TurnCallbacks,
    context_usage,
    project_slug,
)


import fake_extra_mcp
from fakes import alive, fake_bin, gone_within

FAKE = Path(fake_bin("fake_claude.py"))


class ClaudeRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        from coding_wand import claude_runner as _cr
        self.addCleanup(setattr, _cr, "STOP_GRACE_SECONDS", _cr.STOP_GRACE_SECONDS)
        _cr.STOP_GRACE_SECONDS = 0.2
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        self.cwd = root / "proj"
        self.cwd.mkdir()
        (self.cwd / "README.md").write_text("hi")
        self.projects = root / "projects"
        self.runner = ClaudeRunner(
            claude_bin=str(FAKE),
            projects_dir=self.projects,
            logs_dir=root / "logs",
            allowed_dirs=(str(root),),
            idle_timeout=5.0,
            total_timeout=30.0,
            base_env={
                "HOME": str(root),
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "ZCB_SECRET": "must-not-leak",
                "FAKE_CLAUDE_PROJECTS_DIR": str(self.projects),
            },
        )
        self.runner._base_env["FAKE_CLAUDE_PROJECTS_DIR"] = str(self.projects)
        original = self.runner.build_env

        def build_env() -> dict[str, str]:
            env = original()
            env["FAKE_CLAUDE_PROJECTS_DIR"] = str(self.projects)
            env["PYTHONPATH"] = os.pathsep.join(sys.path)
            return env

        self.runner.build_env = build_env
        self.session_id = "11111111-2222-3333-4444-555555555555"

    def run_turn(self, prompt: str, callbacks: TurnCallbacks | None = None, **kwargs):
        return self.runner.run_turn(
            turn_id=kwargs.pop("turn_id", "turn-1"),
            cwd=str(self.cwd),
            prompt=prompt,
            cli_session_id=self.session_id,
            display_name="Task one",
            callbacks=callbacks,
            **kwargs,
        )

    def test_a_lone_call_of_the_bots_own_commands_is_allowed_unasked_where_the_turn_has_them(self) -> None:
        answers: list[tuple[str, dict]] = []
        asked: list = []

        class Channel:
            def respond(self, request_id: str, body: dict) -> bool:
                answers.append((request_id, body))
                return True

        def request(tool: str, command: str, number: int) -> dict:
            return {"type": "control_request", "request_id": f"r{number}", "request": {
                "subtype": "can_use_tool", "tool_name": tool, "input": {"command": command}, "tool_use_id": f"t{number}"}}

        def forget() -> None:
            for _ask, timer, _callbacks in self.runner._permissions.pop("t", {}).values():
                timer.cancel()
        self.addCleanup(forget)
        callbacks = TurnCallbacks(on_permission=asked.append)
        self.runner._permission_asked("t", Channel(), request("Bash", "agent-say '答：好'", 1), callbacks, commands=True)
        self.assertEqual(answers, [("r1", {"behavior": "allow", "updatedInput": {"command": "agent-say '答：好'"}})])
        self.runner._permission_asked("t", Channel(), request("Bash", "zcb-say '答：好'", 5), callbacks, commands=True)
        self.assertEqual(answers.pop(), ("r5", {"behavior": "allow", "updatedInput": {"command": "zcb-say '答：好'"}}))
        self.assertEqual(asked, [])
        self.runner._permission_asked("t", Channel(), request("Bash", "agent-say '答：好'", 2), callbacks)
        self.runner._permission_asked("t", Channel(), request("Bash", "agent-say 好; make", 3), callbacks, commands=True)
        self.runner._permission_asked("t", Channel(), request("Shell", "agent-say 好", 4), callbacks, commands=True)
        self.assertEqual([ask.request_id for ask in asked], ["r2", "r3", "r4"])
        self.assertEqual(len(answers), 1)

    def test_account_token_is_injected_only_into_the_child_env(self) -> None:
        label, env = self.runner._env_for_account()
        self.assertEqual((label, "CLAUDE_CODE_OAUTH_TOKEN" in env), ("login", False))
        self.runner._account = lambda: ("b", "sk-ant-oat01-test")
        label, env = self.runner._env_for_account()
        self.assertEqual((label, env["CLAUDE_CODE_OAUTH_TOKEN"], self.runner.last_account), ("b", "sk-ant-oat01-test", "b"))
        self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", self.runner.build_env())
        self.runner._account = lambda: ("login", None)
        self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", self.runner._env_for_account()[1])

    def test_a_cli_that_exits_at_once_says_how_it_ended_and_what_to_check(self) -> None:
        previous = self.runner.build_env
        self.runner.build_env = lambda: {**previous(), "FAKE_EXIT_AT_ONCE": "3"}
        with self.assertLogs("coding_wand.claude_runner", "WARNING") as logged:
            result = self.run_turn("hello")
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error, f"Claude Code 没有给出结果就退出了（退出码 3）。请在终端里运行 `{FAKE} --version`，看它能不能正常启动。")
        self.assertIn("exited with status 3 and no result", "\n".join(logged.output))

    @unittest.skipIf(os.name == "nt", "signals")
    def test_a_cli_killed_outright_is_a_failure_that_says_so_and_one_told_to_stop_is_interrupted(self) -> None:
        previous = self.runner.build_env
        self.runner.build_env = lambda: {**previous(), "FAKE_EXIT_AT_ONCE": "-9"}
        with self.assertLogs("coding_wand.claude_runner", "WARNING"):
            killed = self.run_turn("hello")
        self.assertEqual(killed.status, "failed")
        self.assertIn("退出码 -9 (SIGKILL)", killed.error or "")
        self.runner.build_env = lambda: {**previous(), "FAKE_EXIT_AT_ONCE": "-1"}
        ended = self.run_turn("hello")
        self.assertEqual((ended.status, ended.error), ("interrupted", None))

    def test_the_check_is_suggested_only_for_a_cli_that_never_started_and_in_a_form_the_shell_runs(self) -> None:
        from unittest import mock
        from coding_wand import claude_runner
        with self.assertLogs("coding_wand.claude_runner", "WARNING"):
            self.assertEqual(claude_runner.silent_exit_error("Codex", "codex", -9, "t1", started=True),
                             "Codex 没有给出结果就退出了（退出码 -9 (SIGKILL)）。")
            self.assertIn('运行 `"/opt/my tools/claude" --version`',
                          claude_runner.silent_exit_error("Claude Code", "/opt/my tools/claude", 1, "t1"))
            with mock.patch.object(claude_runner.os, "name", "nt"):
                self.assertIn(r'运行 `& "C:\Program Files\x\claude.exe" --version`',
                              claude_runner.silent_exit_error("Claude Code", r"C:\Program Files\x\claude.exe", 1, "t1"))

    def test_exit_status_text_names_signals_and_shows_ntstatus_in_hex(self) -> None:
        from coding_wand.claude_runner import exit_status_text
        self.assertEqual(exit_status_text(1), "1")
        self.assertEqual(exit_status_text(-1073741674), "-1073741674 (0xC0000096)")
        self.assertEqual(exit_status_text(3221225622), "3221225622 (0xC0000096)")
        self.assertEqual(exit_status_text(-9), "-9 (SIGKILL)")
        self.assertEqual(exit_status_text(None), "未知")

    def test_claude_is_told_not_to_update_itself_unless_the_operator_said_otherwise(self) -> None:
        log = Path(self.temporary.name) / "env.jsonl"
        previous = self.runner.build_env
        self.runner.build_env = lambda: {**previous(), "FAKE_CLAUDE_ENV_LOG": str(log)}
        self.assertEqual(self.run_turn("hello").status, "done")
        (seen,) = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(seen["DISABLE_AUTOUPDATER"], "1")
        self.runner._base_env["DISABLE_AUTOUPDATER"] = "0"
        self.assertEqual(self.runner._env_for_account()[1]["DISABLE_AUTOUPDATER"], "0")

    def test_env_is_minimal_and_marks_entrypoint(self) -> None:
        env = self.runner.build_env()
        self.assertEqual(env["CLAUDE_CODE_ENTRYPOINT"], ENTRYPOINT)
        other = ClaudeRunner(claude_bin="claude", projects_dir=self.runner.projects_dir, logs_dir=self.runner.logs_dir,
                             allowed_dirs=("/w",), entrypoint=CONSOLE_ENTRYPOINT)
        self.assertEqual(other.build_env()["CLAUDE_CODE_ENTRYPOINT"], "coding-wand-console")
        self.assertRegex(CONSOLE_ENTRYPOINT, r"\A[a-z][a-z0-9_-]{0,31}\Z")
        self.assertTrue(is_bot_entrypoint(ENTRYPOINT) and is_bot_entrypoint(CONSOLE_ENTRYPOINT))
        self.assertFalse(any(map(is_bot_entrypoint, ("claude-vscode", "cli", "sdk-cli", "coding-wands", None, ["coding-wand"]))))
        self.assertEqual(env["MCP_TIMEOUT"], "90000")
        self.assertNotIn("ZCB_SECRET", env)
        self.assertEqual(env["TERM"], "dumb")

    def test_args_use_session_id_for_new_and_resume_for_existing(self) -> None:
        fresh = self.runner.build_args(
            cli_session_id=self.session_id, resume=False, display_name="Task one", model="opus"
        )
        self.assertIn("--session-id", fresh)
        self.assertIn("--name", fresh)
        self.assertIn("--print", fresh)
        self.assertEqual(fresh[fresh.index("--model") + 1], "opus")
        self.assertEqual(fresh[fresh.index("--permission-mode") + 1], "auto")
        self.assertEqual(fresh[fresh.index("--setting-sources") + 1], "user,project,local")
        self.assertIn("WebSearch", fresh)
        with self.assertRaises(ValueError):
            ClaudeRunner(
                claude_bin=str(FAKE), projects_dir=self.projects, logs_dir=self.projects,
                allowed_dirs=(), permission_mode="yolo",
            )
        resumed = self.runner.build_args(
            cli_session_id=self.session_id, resume=True, display_name="Task one", model=None
        )
        self.assertIn("--resume", resumed)
        self.assertNotIn("--name", resumed)
        self.assertNotIn("--model", resumed)
        manual = self.runner.build_args(cli_session_id=self.session_id, resume=True,
                                        display_name=None, model=None, permission_mode="manual")
        for args, more in ((fresh, []), (resumed, []), (manual, ["AskUserQuestion"])):
            at = args.index("--disallowedTools")
            end = at + 5 + len(more)
            self.assertEqual(args[at + 1:end], ["ScheduleWakeup", "CronCreate", "CronDelete", "CronList", *more])
            self.assertTrue(args[end].startswith("--"), args[end])
            self.assertNotIn("ScheduleWakeup", args[args.index("--allowedTools") + 1:at])
        self.assertIn("--permission-prompt-tool", manual)
        self.assertNotIn("AskUserQuestion", fresh)

    def test_autocompact_is_passed_with_the_clis_reserve_added(self) -> None:
        args = self.runner.build_args(cli_session_id=self.session_id, resume=True, display_name=None,
                                      model="opus", autocompact=400_000)
        self.assertEqual(args[args.index("--autocompact") + 1], "433000")

    def test_the_window_is_the_main_models_own_not_the_largest_in_model_usage(self) -> None:
        result = {"type": "result", "modelUsage": {
            "claude-haiku-4-5-20251001": {"contextWindow": 200_000},
            "claude-opus-5-5[1m]": {"contextWindow": 1_000_000},
            "claude-fable-5-2": {"contextWindow": 1_000_000},
        }}
        self.assertEqual(context_usage(result, "claude-haiku-4-5-20251001"), (None, 200_000))
        self.assertEqual(context_usage(result, "claude-opus-5-5"), (None, 1_000_000))
        self.assertEqual(context_usage(result, "claude-sonnet-9"), (None, 1_000_000))
        self.assertEqual(context_usage(result), (None, 1_000_000))

    def test_simple_turn_completes_and_second_turn_resumes(self) -> None:
        result = self.run_turn("你好")
        self.assertEqual(result.status, "done")
        self.assertEqual(result.final_text, "完成：你好")
        self.assertEqual(result.cli_session_id, self.session_id)
        self.assertEqual(result.actual_model, "claude-opus-5")
        self.assertEqual(result.context_window_tokens, 200000)
        self.assertEqual(result.context_used_tokens, 3000)
        self.assertIsNone(result.error)
        self.assertTrue(Path(result.raw_log_path).exists())
        transcript = self.projects / project_slug(str(self.cwd)) / f"{self.session_id}.jsonl"
        self.assertTrue(transcript.exists())
        self.assertIn(ENTRYPOINT, transcript.read_text(encoding="utf-8"))

        second = self.run_turn("再来", turn_id="turn-2")
        self.assertEqual(second.status, "done")
        first_line = Path(second.raw_log_path).read_text(encoding="utf-8").splitlines()[0]
        self.assertIn('"resumed": true', first_line)
        self.assertIn('"--resume"', first_line)

    def test_resume_seeds_files_whose_reminder_was_already_delivered(self) -> None:
        from coding_wand.claude_runner import read_state_seeds

        self.run_turn("你好")
        transcript = self.projects / project_slug(str(self.cwd)) / f"{self.session_id}.jsonl"
        shown = self.cwd / "shown.py"
        changed = self.cwd / "changed.py"
        compacted = self.cwd / "compacted.py"
        branched = self.cwd / "branched.py"
        for path in (shown, changed, compacted, branched):
            path.write_text("x = 1\n")
            os.utime(path, (1_700_000_000, 1_700_000_000))

        def record(uid: str, parent: str | None, **fields: object) -> str:
            return json.dumps({"uuid": uid, "parentUuid": parent, "isSidechain": False, **fields}) + "\n"

        def reminder(uid: str, parent: str | None, path: Path, when: str) -> str:
            return record(uid, parent, type="attachment", timestamp=when,
                          attachment={"type": "edited_text_file", "filename": str(path), "snippet": "1\tx = 1"})

        with transcript.open("a") as handle:
            handle.write(reminder("r1", None, compacted, "2099-01-01T00:00:00.000Z"))
            handle.write(record("b1", None, type="system", subtype="compact_boundary"))
            handle.write(reminder("r2", "b1", shown, "2099-01-01T00:00:00.000Z"))
            handle.write(reminder("r3", "r2", changed, "2020-01-01T00:00:00.000Z"))
            handle.write(reminder("x1", "r2", branched, "2099-01-01T00:00:00.000Z"))
            handle.write(record("u1", "r3", type="user", message={"role": "user", "content": "grep edited_text_file"}))
        self.assertEqual([path for path, _ in read_state_seeds(transcript)], [str(shown)])

        second = self.run_turn("再来", turn_id="turn-2")
        self.assertEqual(second.status, "done")
        self.assertEqual(second.final_text, "完成：再来")
        log = Path(second.raw_log_path).read_text(encoding="utf-8")
        self.assertIn(f'"fake_seeded": "{shown}"', log)
        self.assertNotIn(str(changed), log)

    def test_tools_and_todos_reach_callbacks(self) -> None:
        progress: list[str] = []
        activity: list[str] = []
        tasks: list[tuple[TaskItem, ...]] = []
        statuses: list = []
        result = self.run_turn(
            "use tool and todo",
            TurnCallbacks(
                on_progress=progress.append,
                on_activity=activity.append,
                on_tasks=tasks.append,
                on_status=statuses.append,
            ),
        )
        self.assertEqual(result.status, "done")
        self.assertEqual(statuses[0].requested_model, "claude-opus-5")
        self.assertEqual(statuses[0].permission_mode, "auto")
        self.assertEqual(statuses[0].requested_permission_mode, "auto")
        self.assertTrue(statuses[-1].thinking)
        self.assertEqual(statuses[-1].actual_model, "claude-opus-5")
        self.assertEqual(statuses[-1].context_window_tokens, 200000)
        self.assertEqual(progress, ["先看一下文件。"])
        self.assertEqual(activity, ["**Read** · 正在读取 `README.md`", "**Bash** · 列出目录"])
        self.assertEqual(
            [(t.content, t.status) for t in tasks[-1]],
            [("第一步", "completed"), ("第二步", "in_progress"), ("第三步", "pending")],
        )

    def test_other_clis_agents_started_from_the_shell_reach_the_status(self) -> None:
        statuses: list = []
        result = self.run_turn(
            "BASHRUN[codex exec 'fix it'] BASHRUN[grep -rn 'claude -p' src/] "
            "BASHRUN[nohup agy -p review > /tmp/x.log 2>&1 &]",
            TurnCallbacks(on_status=statuses.append),
        )
        self.assertEqual(result.status, "done")
        seen = [status.shell_agents for status in statuses if status.shell_agents is not None]
        self.assertTrue(seen, statuses)
        self.assertEqual(seen[0].counts, (("codex", 1),))
        self.assertEqual(seen[0].running, 1)
        last = statuses[-1].shell_agents
        self.assertEqual(last.counts, (("codex", 1), ("antigravity", 1)))
        self.assertEqual((last.running, last.detached), (0, 1))

    def test_a_shell_call_the_bot_refused_starts_no_agent(self) -> None:
        statuses: list = []
        callbacks = TurnCallbacks(on_status=statuses.append)
        callbacks.on_permission = lambda ask: self.runner.answer_permission("turn-1", ask.request_id, allow=False)
        result = self.run_turn("ASKPERM:{codex exec 'fix it'}", callbacks, permission_mode="manual")
        self.assertEqual(result.status, "done")
        self.assertTrue(any(status.shell_agents is not None for status in statuses), statuses)
        self.assertIsNone(statuses[-1].shell_agents, statuses[-1])

    def test_shell_calls_in_the_background_run_until_their_task_ends(self) -> None:
        from coding_wand.claude_runner import note_shell_calls
        from coding_wand.shell_agents import ShellAgents

        agents = ShellAgents()

        def bash(call: str, command: str, **extra) -> dict:
            return {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": call, "name": "Bash", "input": {"command": command, **extra}}]}}

        def result(call: str, **outcome) -> dict:
            return {"type": "user", "tool_use_result": outcome,
                    "message": {"content": [{"type": "tool_result", "tool_use_id": call, "content": "ok"}]}}

        note_shell_calls(agents, bash("t1", "claude -p x", run_in_background=True))
        note_shell_calls(agents, result("t1", backgroundTaskId="b1"))
        self.assertEqual(agents.summary().running, 1)
        note_shell_calls(agents, {"type": "system", "subtype": "task_notification", "task_id": "b1", "status": "completed"})
        self.assertEqual(agents.summary().running, 0)
        note_shell_calls(agents, bash("t2", "codex exec y"))
        note_shell_calls(agents, {"type": "system", "subtype": "task_started", "task_id": "b2", "tool_use_id": "t2",
                                  "task_type": "local_bash", "is_backgrounded": False})
        note_shell_calls(agents, {"type": "system", "subtype": "task_updated", "task_id": "b2", "patch": {"is_backgrounded": True}})
        note_shell_calls(agents, result("t2"))
        self.assertEqual(agents.summary().running, 1)
        note_shell_calls(agents, {"type": "system", "subtype": "task_notification", "task_id": "b2", "status": "completed"})
        self.assertEqual(agents.summary().running, 0)
        note_shell_calls(agents, bash("t3", "agy -p z"))
        note_shell_calls(agents, {"type": "result", "permission_denials": [{"tool_name": "Bash", "tool_use_id": "t3"}]})
        self.assertEqual(agents.summary().counts, (("codex", 1), ("claude", 1)))

    def test_the_main_agents_thinking_count_reaches_its_callback(self) -> None:
        thinking: list[int | None] = []
        result = self.run_turn("ponder this", TurnCallbacks(on_thinking=thinking.append))
        self.assertEqual(result.status, "done")
        self.assertEqual(thinking, [12, None, 50, 200, 350, 0])
        self.assertEqual(result.final_text, "完成：ponder this")

    def test_a_mid_turn_auto_compaction_is_counted_and_shown_on_the_card(self) -> None:
        for turn, (variant, count, lines) in enumerate((
            ("snake", 1, ["**Compact** · 已自动压缩上下文（180k → 12k）"]),
            ("camel", 1, ["**Compact** · 已自动压缩上下文（180k → 12k）"]),
            ("both", 1, ["**Compact** · 已自动压缩上下文（180k → 12k）"]),
            ("clash", 1, ["**Compact** · 已自动压缩上下文（压缩后 12k）"]),
            ("twice", 2, ["**Compact** · 已自动压缩上下文（180k → 12k）", "**Compact** · 已自动压缩上下文（190k → 15k）"]),
            ("child", 0, []),
        )):
            with self.subTest(variant=variant):
                activity: list[str] = []
                result = self.run_turn(f"midcompact {variant}", TurnCallbacks(on_activity=activity.append), turn_id=f"turn-c{turn}")
                self.assertEqual(result.status, "done", result.error)
                self.assertEqual(result.auto_compactions, count)
                self.assertEqual([line for line in activity if line.startswith("**Compact**")], lines)

    def test_no_compaction_and_a_manual_compact_count_nothing(self) -> None:
        self.assertEqual(self.run_turn("hello").auto_compactions, 0)
        activity: list[str] = []
        compacted = self.run_turn("/compact", TurnCallbacks(on_activity=activity.append), turn_id="turn-2")
        self.assertEqual((compacted.status, compacted.auto_compactions, activity), ("done", 0, []))

    def test_a_compact_turn_never_counts_its_boundary_as_automatic(self) -> None:
        original = self.runner.build_env
        for index, meta in enumerate(("none", "clash")):
            with self.subTest(meta=meta):
                self.runner.build_env = lambda meta=meta: {**original(), "FAKE_CLAUDE_COMPACT_META": meta}
                activity: list[str] = []
                compacted = self.run_turn("/compact", TurnCallbacks(on_activity=activity.append), turn_id=f"turn-m{index}")
                self.assertEqual((compacted.status, compacted.auto_compactions, activity), ("done", 0, []))
        self.runner.build_env = original

    def test_compact_boundary_reads_either_spelling_and_degrades(self) -> None:
        from coding_wand.claude_runner import CompactBoundary, compact_boundary
        base = {"type": "system", "subtype": "compact_boundary", "uuid": "u1"}
        self.assertEqual(compact_boundary({**base, "compact_metadata": {"trigger": "auto", "pre_tokens": 9, "post_tokens": 3}}),
                         CompactBoundary("u1", "auto", 9, 3))
        self.assertEqual(compact_boundary({**base, "compactMetadata": {"trigger": "manual", "preTokens": 9}}),
                         CompactBoundary("u1", "manual", 9, None))
        self.assertEqual(compact_boundary({**base, "compact_metadata": {"trigger": "sideways", "pre_tokens": "9"}}),
                         CompactBoundary("u1", "unknown", None, None))
        self.assertEqual(compact_boundary({**base, "compact_metadata": "garbled"}), CompactBoundary("u1", "unknown", None, None))
        self.assertEqual(compact_boundary({"type": "system", "subtype": "compact_boundary"}), CompactBoundary(None, "unknown", None, None))
        self.assertIsNone(compact_boundary({**base, "parent_tool_use_id": "toolu_x"}))
        self.assertIsNotNone(compact_boundary({**base, "parent_tool_use_id": None}))
        self.assertIsNone(compact_boundary({"type": "system", "subtype": "init"}))

    def test_background_workflow_waits_for_the_result_after_the_launch(self) -> None:
        progress: list[str] = []
        result = self.run_turn("run a workflow", TurnCallbacks(on_progress=progress.append))
        self.assertEqual(result.status, "done")
        self.assertIn("工作流完成", result.final_text or "")
        self.assertEqual(progress, ["已启动工作流。"])
        self.assertEqual(result.num_turns, 2)

    def test_an_empty_task_notification_result_does_not_end_a_turn_with_work_running(self) -> None:
        progress: list[str] = []
        result = self.run_turn("send two agents", TurnCallbacks(on_progress=progress.append))
        self.assertEqual(result.status, "done")
        self.assertIn("甲组也查完了。", result.final_text or "")
        self.assertIn("乙组查完了。", result.final_text or "")
        self.assertEqual(result.num_turns, 1)
        self.assertNotIn("", progress)

    def test_an_empty_task_notification_result_with_nothing_running_ends_the_turn(self) -> None:
        started = time.monotonic()
        result = self.run_turn("one agent, late notice")
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(result.status, "done")
        self.assertEqual(result.final_text, "已派出子 agent。")
        self.assertEqual(result.num_turns, 3)
        from coding_wand.executor import prompt_was_swallowed
        self.assertFalse(prompt_was_swallowed(result))

    def test_a_command_moved_to_the_background_keeps_the_turn_open(self) -> None:
        progress: list[str] = []
        result = self.run_turn("MOVED", TurnCallbacks(on_progress=progress.append))
        self.assertEqual(result.status, "done", result.error)
        self.assertIn("后台命令完成：done", result.final_text or "")
        self.assertIn("命令转到后台了，跑完再报。", progress)
        self.assertEqual(result.num_turns, 1)

    def test_a_task_updated_for_a_task_never_started_still_counts(self) -> None:
        result = self.run_turn("MOVED unknown")
        self.assertEqual(result.status, "done", result.error)
        self.assertIn("后台命令完成：done", result.final_text or "")

    def test_a_moved_command_that_ends_inside_the_turn_adds_no_wait(self) -> None:
        for prompt in ("MOVED early", "MOVED other"):
            started = time.monotonic()
            result = self.run_turn(prompt)
            self.assertLess(time.monotonic() - started, 3, prompt)
            self.assertEqual(result.status, "done", prompt)
            self.assertEqual(result.final_text, "命令跑完了。", prompt)

    def test_a_moved_command_that_never_ends_is_left_at_the_idle_limit(self) -> None:
        self.runner.idle_timeout = 1.0
        started = time.monotonic()
        result = self.run_turn("MOVED never")
        self.assertGreater(time.monotonic() - started, 0.9)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(result.status, "done", result.error)
        answer, _, warning = (result.final_text or "").partition("\n\n---\n\n")
        self.assertEqual(answer, "命令转到后台了，跑完再报。")
        self.assertTrue(warning.startswith("⚠️ Claude 已经"), warning)
        self.assertIn("没有任何输出，Bot 判它卡住", warning)
        self.assertIn("停下时还有 1 个后台任务没有报结束", warning)
        self.assertIsNone(result.error)

    def test_a_background_command_still_running_is_not_counted_as_stuck(self) -> None:
        self.runner.idle_timeout = 1.0
        started = time.monotonic()
        activity: list[str] = []
        result = self.run_turn("MOVED alive", TurnCallbacks(on_activity=activity.append))
        self.assertGreater(time.monotonic() - started, 2.4)
        self.assertEqual(result.status, "done", result.error)
        self.assertEqual(result.final_text, "命令转到后台了，跑完再报。\n\n---\n\n后台命令完成：done")
        waits = [line for line in activity if "后台任务没报结束" in line]
        self.assertEqual(len(waits), 1, activity)
        self.assertIn("还有 1 个后台任务没报结束", waits[0])
        self.assertIn("/stop", waits[0])

    def test_once_the_background_command_is_gone_the_idle_limit_holds_again(self) -> None:
        self.runner.idle_timeout = 2.0
        plain_env = self.runner.build_env
        self.runner.build_env = lambda: {**plain_env(), "FAKE_CLAUDE_BG_SECONDS": "3"}
        started = time.monotonic()
        result = self.run_turn("MOVED silent")
        elapsed = time.monotonic() - started
        self.assertGreater(elapsed, 3.9)
        self.assertLess(elapsed, 12)
        self.assertEqual(result.status, "done", result.error)
        self.assertIn("命令转到后台了，跑完再报。\n\n---\n\n⚠️ Claude 已经", result.final_text or "")
        self.assertIn("停下时还有 1 个后台任务没有报结束", result.final_text or "")

    def test_without_a_process_list_the_idle_limit_is_as_it_was(self) -> None:
        from unittest import mock
        from coding_wand import claude_runner
        self.runner.idle_timeout = 1.0
        started = time.monotonic()
        with mock.patch.object(claude_runner, "command_children", return_value=None):
            result = self.run_turn("MOVED alive")
        self.assertLess(time.monotonic() - started, 2.4)
        self.assertEqual(result.status, "done", result.error)
        self.assertIn("没有任何输出，Bot 判它卡住", result.final_text or "")

    def test_silence_before_any_answer_is_stuck_whatever_runs_in_the_background(self) -> None:
        self.runner.idle_timeout = 1.0
        started = time.monotonic()
        result = self.run_turn("MOVED mute")
        self.assertLess(time.monotonic() - started, 2.4)
        self.assertEqual(result.status, "failed")
        self.assertIn("没有任何输出，Bot 判它卡住", result.error or "")
        self.assertIn("停下时还有 1 个后台任务没有报结束", result.error or "")

    def test_command_children_are_the_live_children_in_sessions_of_their_own(self) -> None:
        from coding_wand.claude_runner import command_children
        own_session = subprocess.Popen(["sleep", "30"], start_new_session=True)
        same_session = subprocess.Popen(["sleep", "30"])
        try:
            found = command_children(os.getpid()) or set()
            self.assertIn(own_session.pid, found)
            self.assertNotIn(same_session.pid, found)
            self.assertEqual(command_children(own_session.pid), set())
            own_session.kill()
            deadline = time.monotonic() + 5
            while own_session.pid in (command_children(os.getpid()) or set()) and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertNotIn(own_session.pid, command_children(os.getpid()) or set())
        finally:
            for child in (own_session, same_session):
                child.kill()
                child.wait()

    def test_stop_ends_the_wait_for_a_moved_command(self) -> None:
        thread, holder = self.run_in_background("MOVED never")
        self.assertTrue(self.wait_for(lambda: self.runner.is_active("turn-1")))
        time.sleep(1.0)
        self.assertTrue(self.runner.stop("turn-1"))
        thread.join(10)
        self.assertEqual(holder[0].status, "interrupted")

    def test_compact_ends_on_its_empty_result(self) -> None:
        started = time.monotonic()
        result = self.run_turn("/compact")
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(result.status, "done")
        self.assertEqual(result.num_turns, 0)

    def test_a_previous_process_task_reported_before_the_prompt_is_not_this_turn(self) -> None:
        plain = self.runner.build_env
        self.runner.build_env = lambda: {**plain(), "FAKE_CLAUDE_STALE_TASK": "1"}
        result = self.run_turn("hello")
        self.assertEqual(result.status, "done")
        self.assertEqual(result.final_text, "完成：hello")
        self.assertEqual(result.num_turns, 1)
        self.assertLess(result.cost_total_usd or 0, 1)
        compacted = self.run_turn("/compact", turn_id="turn-2")
        self.assertEqual(compacted.status, "done")
        self.assertEqual(compacted.num_turns, 0)

    def test_fork_copies_the_session_and_refuses_a_fork_that_cost_a_turn(self) -> None:
        result = self.runner.run_turn(turn_id="t-f", cwd=str(self.cwd), prompt="第一轮",
                                      cli_session_id=str(uuid.uuid4()))
        forked = self.runner.fork_thread(result.cli_session_id, str(self.cwd))
        self.assertNotEqual(forked, result.cli_session_id)
        copy = self.runner.transcript_path(forked)
        self.assertIsNotNone(copy)
        self.assertIn("第一轮", json.dumps([json.loads(line) for line in
                                          copy.read_text(encoding="utf-8").splitlines()], ensure_ascii=False))
        self.assertIsNotNone(self.runner.transcript_path(result.cli_session_id))
        plain = self.runner.build_env
        self.runner.build_env = lambda: {**plain(), "FAKE_CLAUDE_FORK_TURNS": "1"}
        with self.assertRaises(RuntimeError) as caught:
            self.runner.fork_thread(result.cli_session_id, str(self.cwd))
        self.assertIn("本应 0 轮", str(caught.exception))

    def test_usage_probe_and_transcript_effort(self) -> None:
        model, windows = self.runner.probe_usage()
        self.assertEqual(model, "haiku")
        self.assertEqual(self.runner.probe_usage(model="claude-haiku-4-5-20251001")[0], "claude-haiku-4-5-20251001")
        self.assertEqual(windows["five_hour"]["utilization"], 0.15)
        self.assertGreater(windows["seven_day"]["resetsAt"], time.time())
        self.assertEqual(list(self.projects.glob("*/*.jsonl")), [])
        result = self.runner.run_turn(turn_id="t-e", cwd=str(self.cwd), prompt="hi", cli_session_id=str(uuid.uuid4()))
        self.assertEqual(result.status, "done")
        self.assertEqual(result.effort, "xhigh")
        self.assertEqual(result.rate_limits["five_hour"]["utilization"], 0.15)

    def test_error_result_is_failed_with_message(self) -> None:
        result = self.run_turn("please fail")
        self.assertEqual(result.status, "failed")
        self.assertIn("模拟失败", result.error or "")

    def test_an_overloaded_api_is_a_failed_turn_that_names_its_status(self) -> None:
        from coding_wand.claude_runner import event_error
        overloaded = {"FAKE_CLAUDE_OVERLOAD": "1"}
        previous = self.runner.build_env
        self.runner.build_env = lambda: {**previous(), **overloaded}
        result = self.run_turn("hi")
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.api_error_status, 529)
        self.assertFalse(result.model_replied)
        self.assertIsNone(result.actual_model)
        self.assertIn("API Error: 529", result.error or "")
        self.assertEqual(result.error.count("API Error: 529"), 1)
        again = self.run_turn("hi", turn_id="turn-2")
        self.assertEqual((again.status, again.api_error_status, again.model_replied), ("done", None, True))
        overloaded.update(FAKE_CLAUDE_OVERLOAD="3", FAKE_CLAUDE_OVERLOAD_SHAPE="text")
        words = self.run_turn("hi", turn_id="turn-3")
        self.assertEqual((words.status, words.api_error_status), ("failed", None))
        self.assertIn("overloaded_error", words.error or "")
        message = {"type": "assistant", "message": {"model": "<synthetic>", "content": [{"type": "text", "text": "API Error: 529"}]}}
        self.assertEqual(event_error({**message, "is_api_error_message": True}), "API Error: 529")
        self.assertEqual(event_error({**message, "isApiErrorMessage": True}), "API Error: 529")
        self.assertIsNone(event_error(message))

    def test_follow_up_input_joins_the_running_turn(self) -> None:
        started = threading.Event()
        result_holder: list = []

        def run() -> None:
            result_holder.append(
                self.run_turn("sleep 1.5", TurnCallbacks(on_started=lambda _pid: started.set()))
            )

        thread = threading.Thread(target=run)
        thread.start()
        self.assertTrue(started.wait(5))
        time.sleep(0.3)
        self.assertTrue(self.runner.send_input("turn-1", "追加一句"))
        thread.join(15)
        result = result_holder[0]
        self.assertEqual(result.status, "done")
        self.assertEqual(result.final_text, "完成：sleep 1.5\n\n---\n\n完成：追加一句")
        self.assertNotIn("追加消息", result.final_text)
        self.assertFalse(self.runner.send_input("turn-1", "too late"))

    def test_messages_the_cli_echoes_as_one_are_all_read_and_the_turn_ends(self) -> None:
        from coding_wand.claude_runner import _echoed_messages
        self.assertEqual(_echoed_messages({"type": "user", "isReplay": True, "message": {"role": "user", "content": [
            {"type": "text", "text": "一\n"}, {"type": "text", "text": "二\n"}, {"type": "text", "text": "三\n"}]}}), 3)
        self.assertEqual(_echoed_messages({"type": "user", "isReplay": True, "message": {"role": "user", "content": [{"type": "text", "text": "一"}]}}), 1)
        self.assertEqual(_echoed_messages({"type": "user", "isReplay": True, "message": {"role": "user", "content": "一"}}), 1)
        self.assertEqual(_echoed_messages({"type": "user", "isReplay": True}), 1)
        started = threading.Event()
        holder: list = []
        thread = threading.Thread(target=lambda: holder.append(
            self.run_turn("sleep 1", TurnCallbacks(on_started=lambda _pid: started.set()))))
        thread.start()
        self.assertTrue(started.wait(5))
        time.sleep(0.3)
        read: list[str] = []
        began = time.monotonic()
        for text in ("MERGED 2 一", "二", "三"):
            self.assertTrue(self.runner.send_input("turn-1", text, on_read=lambda text=text: read.append(text)))
        thread.join(30)
        self.assertFalse(thread.is_alive())
        self.assertLess(time.monotonic() - began, 6)
        self.assertEqual(holder[0].status, "done")
        self.assertEqual(read, ["MERGED 2 一", "二", "三"])
        self.assertIn("二\n三", holder[0].final_text)

    def _follow_up_after_a_replay(self, kind: str, follow_up: str) -> tuple[list[bool], object]:
        holder: list = []
        thread = threading.Thread(target=lambda: holder.append(self.run_turn(f"INTERNAL {kind}")))
        thread.start()
        deadline = time.monotonic() + 10
        while not (self.cwd / "prompt-echoed").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.3)
        read: list[bool] = []
        self.assertTrue(self.runner.send_input(
            "turn-1", follow_up, on_read=lambda: read.append((self.cwd / "followup-echoed").exists())))
        thread.join(20)
        self.assertFalse(thread.is_alive())
        return read, holder[0]

    def test_a_replay_that_echoes_nothing_we_wrote_does_not_mark_a_follow_up_read(self) -> None:
        from coding_wand.claude_runner import _echoed_messages
        text = {"role": "user", "content": [{"type": "text", "text": "通知"}]}
        self.assertEqual(_echoed_messages({"type": "user", "isReplay": True, "origin": {"kind": "task-notification"}, "message": text}), 0)
        self.assertEqual(_echoed_messages({"type": "user", "isReplay": True, "isSynthetic": True, "message": text}), 0)
        for kind in ("task", "peer"):
            with self.subTest(kind=kind):
                for marker in ("prompt-echoed", "followup-echoed"):
                    (self.cwd / marker).unlink(missing_ok=True)
                read, result = self._follow_up_after_a_replay(kind, "再看一下")
                self.assertEqual(read, [True])
                self.assertEqual(result.status, "done")
                self.assertIn("完成：再看一下 [stdin open]", result.final_text)

    def test_a_follow_up_echoed_as_a_string_counts_as_one(self) -> None:
        for follow_up, answer in (("   ", "(no content)"), ("/context", "/context")):
            with self.subTest(follow_up=follow_up):
                for marker in ("prompt-echoed", "followup-echoed"):
                    (self.cwd / marker).unlink(missing_ok=True)
                read, result = self._follow_up_after_a_replay("task", follow_up)
                self.assertEqual(read, [True])
                self.assertEqual(result.status, "done")
                self.assertIn(f"完成：{answer} [stdin open]", result.final_text)

    def test_the_read_count_never_runs_ahead_of_what_was_written(self) -> None:
        read, result = self._follow_up_after_a_replay("plain", "再看一下")
        self.assertEqual(read, [True])
        self.assertEqual(result.status, "done")
        self.assertIn("完成：再看一下 [stdin open]", result.final_text)

    def test_a_turn_out_of_time_says_so_and_keeps_an_answer_already_given(self) -> None:
        self.runner.total_timeout = 1.0
        result = self.run_turn("sleep 3")
        self.assertEqual(result.status, "failed")
        self.assertTrue(result.error.startswith("这一轮跑满了单轮"), result.error)
        self.runner.total_timeout = 3.0
        started = threading.Event()
        holder: list = []
        thread = threading.Thread(target=lambda: holder.append(
            self.run_turn("sleep 1", TurnCallbacks(on_started=lambda _pid: started.set()))))
        thread.start()
        self.assertTrue(started.wait(5))
        time.sleep(0.3)
        self.assertTrue(self.runner.send_input("turn-1", "sleep 10"))
        thread.join(20)
        (result,) = holder
        self.assertEqual(result.status, "done")
        self.assertTrue(result.final_text.startswith("完成：sleep 1\n\n---\n\n⚠️ 这一轮跑满了单轮"), result.final_text)

    def _exit_case(self, mode: str, follow_ups: list[str], exit_code: str = "0"):
        previous = self.runner.build_env
        self.runner.build_env = lambda: {**previous(), "FAKE_EXIT_CODE": exit_code}
        thread, holder = self.run_in_background(f"EXITCASE {mode}")
        self.assertTrue(self.wait_for(lambda: (self.cwd / "exitcase-ready").exists()))
        read: list[int] = []
        for number, text in enumerate(follow_ups):
            self.assertTrue(self.runner.send_input("turn-1", text, on_read=lambda number=number: read.append(number)))
        if mode == "b":
            time.sleep(0.3)
            (self.cwd / "exitcase-go").write_text("")
        thread.join(20)
        self.assertFalse(thread.is_alive())
        return read, holder[0]

    UNREAD = "条追加消息 CLI 没有读到就结束了"
    UNANSWERED = "条追加消息 CLI 读到了，但没答完就结束了"

    def test_a_follow_up_the_cli_never_echoed_before_it_exited_is_named(self) -> None:
        for code in ("0", "1"):
            with self.subTest(exit_code=code):
                (self.cwd / "exitcase-ready").unlink(missing_ok=True)
                read, result = self._exit_case("a", ["追加一句"], exit_code=code)
                self.assertEqual(read, [])
                self.assertEqual(result.status, "done", result.error)
                self.assertEqual(result.final_text, "第一条的回答\n\n---\n\n⚠️ 有 1 " + self.UNREAD
                                 + "（没有 📖 的那几条），需要的话请再发一次。")

    def test_follow_ups_still_in_the_channel_when_the_cli_exits_are_named(self) -> None:
        read, result = self._exit_case("b", ["X" * 300_000, "第二条追加"])
        self.assertEqual(read, [])
        self.assertEqual(result.status, "done", result.error)
        self.assertTrue(result.final_text.startswith("第一条的回答\n\n---\n\n⚠️ "), result.final_text)
        self.assertIn("有 2 " + self.UNREAD, result.final_text)
        self.assertNotIn(self.UNANSWERED, result.final_text)

    def test_a_follow_up_echoed_but_not_answered_is_named_and_the_first_answer_stays(self) -> None:
        read, result = self._exit_case("c", ["追加一句"])
        self.assertEqual(read, [0])
        self.assertEqual(result.status, "done", result.error)
        self.assertTrue(result.final_text.startswith("第一条的回答\n\n---\n\n⚠️ 有 1 " + self.UNANSWERED), result.final_text)
        self.assertNotIn(self.UNREAD, result.final_text)

    def test_a_failed_turn_names_the_follow_up_it_never_read(self) -> None:
        read, result = self._exit_case("d", ["追加一句"])
        self.assertEqual(read, [])
        self.assertEqual(result.status, "failed")
        self.assertIn("有 1 " + self.UNREAD, result.error or "")
        self.assertNotIn(self.UNANSWERED, result.error or "")

    def test_the_idle_limit_is_said_with_a_follow_up_left_over(self) -> None:
        self.runner.idle_timeout = 1.0
        read, result = self._exit_case("e", ["追加一句"])
        self.assertEqual(read, [])
        self.assertEqual(result.status, "done", result.error)
        self.assertTrue(result.final_text.startswith("第一条的回答\n\n---\n\n⚠️ "), result.final_text)
        self.assertIn("没有任何输出，Bot 判它卡住", result.final_text)
        self.assertIn("有 1 " + self.UNREAD, result.final_text)

    def test_a_stopped_turn_says_nothing_about_its_follow_ups(self) -> None:
        thread, holder = self.run_in_background("sleep 20")
        self.assertTrue(self.wait_for(lambda: self.runner.is_active("turn-1")))
        time.sleep(0.3)
        self.assertTrue(self.runner.send_input("turn-1", "追加一句"))
        self.assertTrue(self.runner.stop("turn-1"))
        thread.join(15)
        result = holder[0]
        self.assertEqual(result.status, "interrupted")
        self.assertNotIn("追加消息", (result.final_text or "") + (result.error or ""))

    def test_a_tick_goes_only_with_the_bots_mcp_server_up(self) -> None:
        fake_extra_mcp.install(self)
        self.runner.extra_mcp_key = fake_extra_mcp.key_in(Path(self.temporary.name))
        mode_now = {"mode": "connected"}
        controls = Path(self.temporary.name) / "controls.jsonl"
        wrapped = self.runner.build_env
        self.runner.build_env = lambda: {**wrapped(), "FAKE_CLAUDE_MCP": mode_now["mode"],
                                         "FAKE_CLAUDE_CONTROL_LOG": str(controls)}
        for mode, status in (("connected", "done"), ("pending:2", "done"), ("reconnect", "done"),
                             ("unsupported", "done"), ("failed", "failed"), ("exit", "failed")):
            mode_now["mode"] = mode
            result = self.run_turn("在", mcp_ready=True)
            self.assertEqual(result.status, status, (mode, result.error))
            if mode == "reconnect":
                asked = [json.loads(line) for line in controls.read_text(encoding="utf-8").splitlines()]
                self.assertEqual([request for request in asked if request.get("subtype") == "mcp_reconnect"],
                                 [{"subtype": "mcp_reconnect", "serverName": "atlas"}])
            if status == "failed":
                self.assertIsNone(result.final_text)
                self.assertIsNone(result.cache_read_tokens)
            if mode == "failed":
                self.assertTrue(result.error.startswith("保温前检查：Bot 的 MCP 服务 atlas 没连上（failed：ENOENT"), result.error)
            if mode == "exit":
                self.assertTrue(result.error.startswith("保温前检查：CLI 没有回答 MCP 状态查询"), result.error)
                self.assertIn("fatal: settings.json is not valid JSON", result.error)
        mode_now["mode"] = "pending:1000"
        started = time.monotonic()
        thread, holder = self.run_in_background("在", mcp_ready=True)
        self.assertTrue(self.wait_for(lambda: "turn-1" in self.runner._processes))
        self.assertTrue(self.runner.stop("turn-1"))
        thread.join(15)
        (result,) = holder
        self.assertEqual(result.status, "interrupted", result.error)
        self.assertLess(time.monotonic() - started, 10)
        raw = (Path(self.temporary.name) / "logs" / "turn-1.jsonl").read_text(encoding="utf-8")
        self.assertNotIn('"isReplay": true', raw)
        self.assertEqual(self.run_turn("在").status, "done")
        raw = (Path(self.temporary.name) / "logs" / "turn-1.jsonl").read_text(encoding="utf-8")
        self.assertNotIn('"mcpServers": [', raw)
        fake_extra_mcp.install(self, None)
        mode_now["mode"] = "failed"
        self.assertEqual(self.run_turn("在", mcp_ready=True).status, "done")
        raw = (Path(self.temporary.name) / "logs" / "turn-1.jsonl").read_text(encoding="utf-8")
        self.assertNotIn('"mcpServers": [', raw)
        self.assertNotIn("--mcp-config", raw)

    def run_in_background(self, prompt: str, **kwargs) -> tuple[threading.Thread, list]:
        holder: list = []
        thread = threading.Thread(target=lambda: holder.append(self.run_turn(prompt, **kwargs)))
        thread.start()
        return thread, holder

    def wait_for(self, condition, seconds: float = 10.0) -> bool:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if condition():
                return True
            time.sleep(0.02)
        return False

    def test_a_new_message_wakes_a_long_sleep_and_skips_what_follows(self) -> None:
        self.runner.idle_timeout = 1.0
        thread, holder = self.run_in_background('BASH: sleep 600 && echo SUF""FIX', wake_waits=True)
        self.assertTrue(self.wait_for(lambda: self.runner.is_waiting("turn-1")))
        time.sleep(1.5)
        started = time.monotonic()
        self.assertTrue(self.runner.send_input("turn-1", "新消息"))
        thread.join(10)
        self.assertLess(time.monotonic() - started, 5)
        result = holder[0]
        self.assertEqual(result.status, "done", result.error)
        self.assertIn("bash updated rc=75", result.final_text)
        self.assertIn("已提前结束这次等待", result.final_text)
        self.assertNotIn("SUFFIX", result.final_text)
        self.assertIn("完成：新消息", result.final_text)
        self.assertIn("hook timeout None", result.final_text)
        self.assertFalse(self.runner.is_waiting("turn-1"))
        self.assertEqual(list((self.runner.logs_dir.parent / "wake").glob("*")), [])

    def test_the_wake_notice_is_in_the_sessions_language(self) -> None:
        import shlex
        from coding_wand import i18n
        from coding_wand.claude_runner import WAIT_WOKEN, WAIT_WOKEN_EN, wakeable_wait
        self.assertIn(shlex.quote(WAIT_WOKEN), wakeable_wait("sleep 600", "/tmp/w"))
        self.assertIn(shlex.quote(WAIT_WOKEN_EN), wakeable_wait("sleep 600", "/tmp/w", language="en"))
        self.runner.idle_timeout = 1.0
        holder: list = []

        def english_turn() -> None:
            with i18n.use("en"):
                holder.append(self.run_turn('BASH: sleep 600 && echo SUF""FIX', wake_waits=True))

        thread = threading.Thread(target=english_turn)
        thread.start()
        self.assertTrue(self.wait_for(lambda: self.runner.is_waiting("turn-1")))
        self.assertTrue(self.runner.send_input("turn-1", "new message"))
        thread.join(10)
        result = holder[0]
        self.assertEqual(result.status, "done", result.error)
        self.assertIn("bash updated rc=75", result.final_text)
        self.assertIn("this wait was ended early", result.final_text)
        self.assertNotIn("已提前结束这次等待", result.final_text)

    def test_the_wake_notice_names_agent_say_only_for_a_turn_that_has_the_command(self) -> None:
        import shlex
        from coding_wand import say_spool
        from coding_wand.claude_runner import wait_woken, wakeable_wait
        for language in ("zh", "en"):
            self.assertIn("`agent-say '", wait_woken(language, True))
            self.assertNotIn("agent-say", wait_woken(language))
            self.assertIn(shlex.quote(wait_woken(language, True)), wakeable_wait("sleep 600", "/tmp/w", language=language, say=True))
        self.runner.idle_timeout = 1.0
        for number, env in enumerate(({say_spool.SEND_ENV: str(self.cwd / "spool")}, None), 1):
            holder: list = []
            thread = threading.Thread(target=lambda: holder.append(self.run_turn(
                'BASH: sleep 600 && echo SUF""FIX', wake_waits=True, turn_id=f"turn-{number}", extra_env=env)))
            thread.start()
            self.assertTrue(self.wait_for(lambda: self.runner.is_waiting(f"turn-{number}")))
            self.assertTrue(self.runner.send_input(f"turn-{number}", "新消息"))
            thread.join(10)
            self.assertEqual(holder[0].status, "done", holder[0].error)
            self.assertIn("已提前结束这次等待", holder[0].final_text)
            self.assertEqual("agent-say '答：…'" in holder[0].final_text, env is not None, holder[0].final_text)

    def test_a_long_sleep_that_runs_out_runs_on_as_written(self) -> None:
        from coding_wand import claude_runner
        self.addCleanup(setattr, claude_runner, "WAKE_MIN_SECONDS", claude_runner.WAKE_MIN_SECONDS)
        claude_runner.WAKE_MIN_SECONDS = 1.0
        result = self.run_turn('BASH: sleep 1.2; echo SUF""FIX', wake_waits=True)
        self.assertEqual(result.status, "done", result.error)
        self.assertIn("bash updated rc=0", result.final_text)
        self.assertIn("SUFFIX", result.final_text)

    def test_short_sleeps_subagents_and_unregistered_turns_run_as_written(self) -> None:
        for prompt, wake in (("BASH: sleep 5", True), ("BASH: sleep 600 &", True), ("BASH: sleep 600 && make &", True),
                             ("SUBAGENT BASH: sleep 600", True), ("BASH: sleep 600", False)):
            result = self.run_turn(prompt, wake_waits=wake)
            self.assertEqual(result.status, "done", (prompt, result.error))
            self.assertIn("bash ran", result.final_text, prompt)

    def test_stop_ends_a_wait_at_once(self) -> None:
        thread, holder = self.run_in_background("BASH: sleep infinity", wake_waits=True)
        self.assertTrue(self.wait_for(lambda: self.runner.is_waiting("turn-1")))
        self.assertTrue(self.runner.stop("turn-1"))
        thread.join(10)
        self.assertEqual(holder[0].status, "interrupted")
        self.assertFalse(self.runner.is_waiting("turn-1"))

    def test_after_stop_the_turn_takes_no_more_messages(self) -> None:
        from coding_wand import claude_runner
        self.addCleanup(setattr, claude_runner, "STOP_GRACE_SECONDS", claude_runner.STOP_GRACE_SECONDS)
        claude_runner.STOP_GRACE_SECONDS = 3.0
        thread, holder = self.run_in_background("sleep 20")
        self.assertTrue(self.wait_for(lambda: self.runner.is_active("turn-1")))
        time.sleep(0.3)
        self.assertTrue(self.runner.stop("turn-1"))
        self.assertTrue(self.runner.is_active("turn-1"))
        self.assertFalse(self.runner.send_input("turn-1", "follow-up"))
        thread.join(15)
        self.assertEqual(holder[0].status, "interrupted")

    def test_a_new_message_wakes_a_polling_wait_and_skips_what_follows(self) -> None:
        flag = self.cwd / "never"
        thread, holder = self.run_in_background(
            f'BASH: until [ -f {flag} ]; do sleep 30; done && echo SUF""FIX', wake_waits=True,
        )
        self.assertTrue(self.wait_for(lambda: self.runner.is_waiting("turn-1")))
        started = time.monotonic()
        self.assertTrue(self.runner.send_input("turn-1", "新消息"))
        thread.join(20)
        result = holder[0]
        self.assertEqual(result.status, "done", result.error)
        self.assertIn("bash updated rc=75", result.final_text)
        self.assertIn("已提前结束这次等待", result.final_text)
        self.assertNotIn("SUFFIX", result.final_text)
        self.assertIn("完成：新消息", result.final_text)
        self.assertLess(time.monotonic() - started, 10)
        self.assertFalse(self.runner.is_waiting("turn-1"))
        self.assertEqual(list((self.runner.logs_dir.parent / "wake").glob("*")), [])

    def test_a_polling_wait_whose_condition_holds_runs_on_as_written(self) -> None:
        flag = self.cwd / "ready"
        flag.touch()
        result = self.run_turn(f'BASH: while [ ! -f {flag} ]; do sleep 30; done && echo SUF""FIX', wake_waits=True)
        self.assertEqual(result.status, "done", result.error)
        self.assertIn("bash updated rc=0", result.final_text)
        self.assertIn("SUFFIX", result.final_text)

    def test_polling_waits_worth_waking(self) -> None:
        from coding_wand.claude_runner import wakeable_wait as wakeable_poll
        taken = (
            'timeout 590 bash -c "until grep -q 标志 日志; do sleep 30; done"',
            "until grep -q DONE /tmp/x.log; do sleep 5; done && tail -3 /tmp/x.log",
            "while [ ! -f /tmp/done ]; do sleep 5; done; cat /tmp/done",
            "while kill -0 1234 2>/dev/null; do sleep 10; done",
            'f=/tmp/a.log; until grep -qs ok "$f"; do sleep 2; done',
            "until grep -q 'state\": \"ready\"\\|state\": \"done\"' /tmp/s.json; do sleep 5; done; tr -d '\\n ' < /tmp/s.json",
            'until grep -qE "a|b" /tmp/x.log; do sleep 5; done',
            "until grep -q '<done>' /tmp/x.log 2>/dev/null; do sleep 5; done",
        )
        left = (
            "timeout 30 bash -c 'until [ -f x ]; do sleep 1; done'",
            "until curl -s localhost; do sleep 5; done",
            "until grep -q x f | head; do sleep 5; done",
            "until grep -q 'x' f > out; do sleep 5; done",
            "until grep -q 'x' f && true; do sleep 5; done",
            "until grep -q x $UNSET; do sleep 5; done",
            'bash -c "until grep -q x $f; do sleep 5; done"',
            "until [ -f x ]; do sleep 5; done &",
            "until [ -f x ]; do sleep 5; done && tail x &",
            "until [ -f x ]; do echo hi; sleep 5; done",
            "until [ -f x ]; do sleep " + "9" * 400 + "; done",
        )
        for command in taken:
            self.assertIsNotNone(wakeable_poll(command, "/tmp/w"), command)
        for command in left:
            self.assertIsNone(wakeable_poll(command, "/tmp/w"), command)

    def test_a_rewritten_poll_means_what_the_original_meant(self) -> None:
        from coding_wand.claude_runner import wakeable_wait as wakeable_poll
        alive = subprocess.Popen(["sleep", "30"])
        self.addCleanup(alive.wait)
        self.addCleanup(alive.kill)
        wake = self.cwd / "wake"
        for command, waits in ((f"until ! kill -0 {alive.pid}; do sleep 30; done", True),
                               (f"while ! kill -0 {alive.pid}; do sleep 30; done", False)):
            process = subprocess.Popen(["bash", "-c", wakeable_poll(command, str(wake))])
            try:
                process.wait(timeout=1.0)
                ended = True
            except subprocess.TimeoutExpired:
                ended = False
            wake.touch()
            self.assertEqual(process.wait(timeout=5), 75 if waits else 0, command)
            self.assertEqual(not ended, waits, command)
            wake.unlink()
        (self.cwd / "done").touch()
        command = f'D={self.cwd}; until test -f $D/done; do sleep 1; done; echo "D=[$D]"'
        ran = subprocess.run(["bash", "-c", wakeable_poll(command, str(wake))], capture_output=True, text=True)
        self.assertEqual(ran.stdout.strip(), f"D=[{self.cwd}]")
        state = self.cwd / "state.json"
        state.write_text('{"state": "waiting"}\n', encoding="utf-8")
        command = (f"until grep -q 'state\": \"ready\"\\|state\": \"done\"' {state}; do sleep 1; done; "
                   f"tr -d '\\n ' < {state}")
        rewritten = wakeable_poll(command, str(wake))
        self.assertIsNotNone(rewritten, command)
        process = subprocess.Popen(["bash", "-c", rewritten], stdout=subprocess.PIPE, text=True)
        try:
            process.wait(timeout=1.5)
            self.fail("ended before the state changed")
        except subprocess.TimeoutExpired:
            pass
        state.write_text('{"state": "done"}\n', encoding="utf-8")
        out, _ = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 0)
        self.assertEqual(out.strip(), '{"state":"done"}')

    def test_a_message_already_sent_ends_the_wait_at_once(self) -> None:
        class Channel:
            message_count, last_sent = 2, 7
            def __init__(self): self.answers = []
            def respond(self, request_id, response): self.answers.append(response)
            def wait_written(self, position, timeout): return True
        channel = Channel()
        event = {"type": "control_request", "request_id": "r1", "request": {
            "subtype": "hook_callback", "callback_id": "zcb_wait", "tool_use_id": "toolu_1",
            "input": {"tool_name": "Bash", "tool_input": {"command": "sleep 600"}}}}
        self.runner._hook_callback("turn-9", channel, event, {"toolu_1": "sleep 600"}, replayed=1)
        self.assertIn("updatedInput", channel.answers[0]["hookSpecificOutput"])
        wake = self.runner.logs_dir.parent / "wake" / "turn-9-toolu_1"
        self.assertTrue(self.wait_for(wake.exists, 3.0))
        self.runner._end_wait("turn-9")
        self.assertFalse(wake.exists())
        self.runner._nudges["turn-9"] = {2}
        self.runner._hook_callback("turn-9", channel, event, {"toolu_1": "sleep 600"}, replayed=1)
        self.assertTrue(self.wait_for(wake.exists, 3.0))
        self.runner._end_wait("turn-9")
        self.runner._hook_callback("turn-9", channel, event, {"toolu_1": "sleep 600"}, replayed=2)
        time.sleep(0.8)
        self.assertFalse(wake.exists())
        self.runner._end_wait("turn-9")

    def test_init_is_found_behind_the_answers_to_many_seeds(self) -> None:
        from coding_wand.claude_runner import init_event
        log = self.cwd / "raw.jsonl"
        answers = [json.dumps({"type": "control_response", "response": {"subtype": "success"}})] * 120
        init = json.dumps({"type": "system", "subtype": "init", "per_turn_effort_active": True})
        log.write_text("\n".join([*answers, init]) + "\n", encoding="utf-8")
        self.assertTrue(init_event(log)["per_turn_effort_active"])
        log.write_text("\n".join([json.dumps({"type": "assistant"}), init]) + "\n", encoding="utf-8")
        self.assertIsNone(init_event(log))

    def test_leading_sleeps_worth_waking(self) -> None:
        from coding_wand.claude_runner import foreground_sleep_seconds as seconds
        self.assertEqual(seconds("sleep 300"), 300)
        self.assertEqual(seconds("sleep 5m && git status"), 300)
        self.assertEqual(seconds("sleep 1m 30s; ls"), 90)
        self.assertEqual(seconds("sleep 600\ngit log"), 600)
        self.assertEqual(seconds("sleep infinity"), float("inf"))
        for command in ("sleep 59", "sleep 600 &", "sleep 600 && make &", "sleep $WAIT", "sleep 600 | cat",
                        "echo; sleep 600", "sleepy 600", "while true; do sleep 600; done"):
            self.assertIsNone(seconds(command), command)

    def test_stop_interrupts_and_idle_timeout_fails(self) -> None:
        started = threading.Event()
        holder: list = []
        thread = threading.Thread(
            target=lambda: holder.append(
                self.run_turn("sleep 20", TurnCallbacks(on_started=lambda _pid: started.set()))
            )
        )
        thread.start()
        self.assertTrue(started.wait(5))
        time.sleep(0.5)
        self.assertTrue(self.runner.is_active("turn-1"))
        self.assertTrue(self.runner.stop("turn-1"))
        thread.join(15)
        self.assertEqual(holder[0].status, "interrupted")
        self.assertFalse(self.runner.stop("turn-1"))

        self.runner.idle_timeout = 1.0
        timed_out = self.run_turn("hang", turn_id="turn-3")
        self.assertEqual(timed_out.status, "failed")
        self.assertIn("没有任何输出，Bot 判它卡住", timed_out.error or "")

    def test_turn_cost_comes_from_the_table_when_one_is_configured(self) -> None:
        self.runner.pricing = Pricing(models={"default": Price(input=10, output=50, cache_read=1, cache_write=12.5)}, currency="¥")
        result = self.run_turn("hello")
        self.assertEqual(result.status, "done")
        self.assertTrue(result.cost_local)
        self.assertAlmostEqual(result.cost_usd or 0.0, (1000 * 10 + 20 * 50) / 1_000_000)
        self.assertIsNotNone(result.cost_total_usd)
        self.runner.pricing = Pricing(models={"gpt-": Price(input=1, output=1, cache_read=0, cache_write=0)})
        unmatched = self.run_turn("hello too")
        self.assertTrue(unmatched.cost_local)
        self.assertIsNone(unmatched.cost_usd)
        self.runner.pricing = None
        plain = self.run_turn("hello again")
        self.assertFalse(plain.cost_local)

    def test_a_sub_agent_on_another_model_is_priced_at_its_own_model(self) -> None:
        self.runner.pricing = Pricing(models={
            "claude-opus-5": Price(input=10, output=50, cache_read=1, cache_write=12.5),
            "claude-haiku-4-5": Price(input=1, output=5, cache_read=0.1, cache_write=1.25),
        })
        result = self.run_turn("subagent task")
        self.assertEqual((result.status, result.actual_model), ("done", "claude-opus-5"))
        main = 1000 * 10 + 20 * 50
        child = 170_000 * 1 + 170_000 * 1.25 + 30 * 5
        self.assertAlmostEqual(result.cost_usd or 0.0, (main + child) / 1_000_000)
        self.runner.pricing = Pricing(models={"claude-opus-5": Price(input=10, output=50, cache_read=1, cache_write=12.5)})
        partial = self.run_turn("subagent task", turn_id="turn-2")
        self.assertAlmostEqual(partial.cost_usd or 0.0, main / 1_000_000)
        self.assertEqual(partial.cost_unpriced, ("claude-haiku-4-5",))
        self.runner.pricing = Pricing(models={"gpt-6-astra": Price(input=10, output=50, cache_read=1, cache_write=12.5)})
        none = self.run_turn("subagent task", turn_id="turn-3")
        self.assertIsNone(none.cost_usd)
        self.assertEqual(none.cost_unpriced, ())

    def test_a_sub_agent_write_its_usage_puts_in_the_5_minute_tier_is_not_priced_as_1_hour(self) -> None:
        wrapped = self.runner.build_env
        knobs = {"FAKE_CLAUDE_CACHE_WRITE": "500", "FAKE_CLAUDE_CACHE_TTL": "1h", "FAKE_CLAUDE_SUBAGENT_5M": "1"}
        self.runner.build_env = lambda: {**wrapped(), **knobs}
        self.runner.pricing = Pricing(models={
            "claude-opus-5": Price(input=10, output=50, cache_read=1, cache_write=12.5, cache_write_1h=20),
            "claude-haiku-4-5": Price(input=1, output=5, cache_read=0.1, cache_write=1.25, cache_write_1h=2),
        })
        result = self.run_turn("subagent task")
        self.assertEqual((result.status, result.cache_ttl), ("done", "1h"))
        main = 1000 * 10 + 20 * 50
        self.assertAlmostEqual(result.cost_usd or 0.0, (main + 170_000 * 1 + 170_000 * 1.25 + 30 * 5) / 1_000_000)
        knobs.pop("FAKE_CLAUDE_SUBAGENT_5M")
        unsplit = self.run_turn("subagent task", turn_id="turn-2")
        self.assertAlmostEqual(unsplit.cost_usd or 0.0, (main + 170_000 * 1 + 170_000 * 2 + 30 * 5) / 1_000_000)

    @unittest.skipUnless(Path("/proc/self/stat").exists(), "process groups and /proc")
    def test_what_the_cli_leaves_in_its_process_group_does_not_outlive_the_turn(self) -> None:
        pids = Path(self.temporary.name) / "leftover.pids"
        wrapped = self.runner.build_env
        self.runner.build_env = lambda: {**wrapped(), "FAKE_LEFTOVER": str(pids)}
        result = self.run_turn("你好")
        leftovers = [int(pid) for pid in pids.read_text().split()]
        for pid in leftovers:
            self.addCleanup(lambda pid=pid: alive(pid) and os.kill(pid, 9))
        self.assertEqual(result.status, "done", result.error)
        self.assertTrue(leftovers)
        for pid in leftovers:
            self.assertTrue(gone_within(pid, 3), "a process the CLI left in its group outlived the turn")

    def _turn_with_pipe_holder(self, writes: bool, turn_id: str) -> tuple[object, float, list[int], list]:
        from coding_wand import claude_runner as cr
        readers: list = []
        original = cr._LineReader

        class Recording(original):
            def __init__(self, stream) -> None:
                super().__init__(stream)
                readers.append(self)

        cr._LineReader = Recording
        self.addCleanup(setattr, cr, "_LineReader", original)
        pids = Path(self.temporary.name) / f"{turn_id}.pids"
        wrapped = self.runner.build_env
        knobs = {"FAKE_PIPE_HOLDER": str(pids), **({"FAKE_PIPE_HOLDER_WRITES": "1"} if writes else {})}
        self.runner.build_env = lambda: {**wrapped(), **knobs}
        self.addCleanup(setattr, self.runner, "build_env", wrapped)
        holder: list = []
        started = time.monotonic()
        thread = threading.Thread(target=lambda: holder.append(self.run_turn("你好", turn_id=turn_id)), daemon=True)
        thread.start()
        thread.join(15)
        seconds = time.monotonic() - started
        leftovers = [int(pid) for pid in pids.read_text().split()] if pids.exists() else []
        for pid in leftovers:
            self.addCleanup(lambda pid=pid: alive(pid) and os.kill(pid, 9))
        return (holder[0] if holder else None), seconds, leftovers, readers

    @unittest.skipIf(os.name == "nt", "a process of another session holding the pipes (POSIX)")
    def test_a_process_of_another_session_holding_the_pipes_does_not_hold_the_turn(self) -> None:
        baseline = self.run_turn("你好", turn_id="turn-0")
        result, seconds, leftovers, _readers = self._turn_with_pipe_holder(False, "turn-1")
        self.assertIsNotNone(result, f"the turn had not returned after {seconds:.1f} s")
        self.assertLess(seconds, 8, "the turn waited for the process holding its pipes")
        self.assertEqual((result.status, result.final_text, result.error),
                         (baseline.status, baseline.final_text, baseline.error))
        self.assertEqual(len(leftovers), 1)
        self.assertTrue(alive(leftovers[0]), "a process of another session was killed; only the CLI's group may be")

    @unittest.skipIf(os.name == "nt", "a process of another session holding the pipes (POSIX)")
    def test_a_process_that_keeps_writing_to_the_pipe_does_not_hold_the_turn_or_pile_up(self) -> None:
        baseline = self.run_turn("你好", turn_id="turn-0")
        result, seconds, leftovers, readers = self._turn_with_pipe_holder(True, "turn-1")
        self.assertIsNotNone(result, f"the turn had not returned after {seconds:.1f} s")
        self.assertLess(seconds, 10, "the turn read the leftover's output for as long as it wrote")
        self.assertEqual((result.status, result.final_text), (baseline.status, baseline.final_text))
        self.assertEqual(len(leftovers), 1)
        reader = readers[-1]
        before = reader._queue.qsize()
        time.sleep(1.5)
        self.assertLessEqual(reader._queue.qsize(), before + 1, "the reader kept what the leftover wrote after the turn")


class ExposeTranscriptTests(unittest.TestCase):
    def test_subdirectory_transcript_gets_a_root_alias_once_and_dangling_links_go(self) -> None:
        from coding_wand.claude_runner import expose_transcript_to_root, project_slug

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ws"
            sub = root / "proj"
            sub.mkdir(parents=True)
            projects = Path(tmp) / "projects"
            source = projects / project_slug(str(sub)) / "11111111-2222-3333-4444-555555555555.jsonl"
            source.parent.mkdir(parents=True)
            root_dir = projects / project_slug(str(root))
            root_dir.mkdir()
            stale = root_dir / "99999999-2222-3333-4444-555555555555.jsonl"
            stale.symlink_to(projects / "gone" / stale.name)

            self.assertIsNone(expose_transcript_to_root(projects, str(sub), (root,), source.stem))
            source.write_text("{}\n")
            alias = expose_transcript_to_root(projects, str(sub), (root,), source.stem)
            self.assertEqual(alias, root_dir / source.name)
            self.assertFalse(alias.is_symlink())
            self.assertTrue(os.path.samefile(alias, source))
            self.assertEqual(source.stat().st_nlink, 2)
            self.assertFalse(stale.exists() or stale.is_symlink())
            self.assertEqual(expose_transcript_to_root(projects, str(sub), (root,), source.stem), alias)
            self.assertEqual(source.stat().st_nlink, 2)
            with alias.open("a") as handle:
                handle.write('{"type":"user"}\n')
            self.assertEqual(source.read_text().count("\n"), 2)
            alias.unlink()
            alias.symlink_to(source)
            self.assertEqual(expose_transcript_to_root(projects, str(sub), (root,), source.stem), alias)
            self.assertFalse(alias.is_symlink())
            self.assertTrue(os.path.samefile(alias, source))
            self.assertIsNone(expose_transcript_to_root(projects, str(root), (root,), source.stem))
            self.assertIsNone(expose_transcript_to_root(projects, "/elsewhere/x", (root,), source.stem))


class ConversationTipTests(unittest.TestCase):

    def setUp(self) -> None:
        import json, tempfile
        self.json = json
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "s.jsonl"

    def write(self, *records: dict) -> None:
        with self.path.open("a", encoding="utf-8") as handle:
            for record in records:
                handle.write(self.json.dumps(record) + "\n")

    def test_appended_messages_continue_and_a_rewind_does_not(self) -> None:
        from coding_wand.claude_runner import conversation_tip, still_continues
        self.write({"type": "user", "uuid": "u1", "parentUuid": None},
                   {"type": "assistant", "uuid": "a1", "parentUuid": "u1"},
                   {"type": "custom-title", "customTitle": "renamed"})
        self.assertEqual(conversation_tip(self.path), "a1")
        self.assertIs(still_continues(self.path, "a1"), True)
        self.write({"type": "user", "uuid": "u2", "parentUuid": "a1"},
                   {"type": "assistant", "uuid": "a2", "parentUuid": "u2"})
        self.assertIs(still_continues(self.path, "a1"), True)
        self.write({"type": "user", "uuid": "u3", "parentUuid": "a1"})
        self.assertIs(still_continues(self.path, "a2"), False)
        self.assertIs(still_continues(self.path, "a1"), True)

    def test_a_compaction_after_the_tip_ends_the_chain(self) -> None:
        from coding_wand.claude_runner import still_continues
        self.write({"type": "user", "uuid": "u1", "parentUuid": None},
                   {"type": "assistant", "uuid": "a1", "parentUuid": "u1"},
                   {"type": "system", "subtype": "compact_boundary", "uuid": "b1", "parentUuid": None},
                   {"type": "user", "uuid": "s1", "parentUuid": "b1"})
        self.assertIs(still_continues(self.path, "a1"), False)

    def test_an_unreadable_transcript_is_unknown(self) -> None:
        from coding_wand.claude_runner import conversation_tip, still_continues
        self.assertIsNone(still_continues(self.path, "a1"))
        self.assertIsNone(conversation_tip(None))


@unittest.skipUnless(Path("/proc/self/stat").exists(), "process groups and /proc")
class TerminateTests(unittest.TestCase):
    PARENT = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "print(1, flush=True); time.sleep(60)'], stdout=subprocess.PIPE)\n"
        "child.stdout.readline()\n"
        "print(child.pid, flush=True)\n"
        "time.sleep(60)\n"
    )

    @staticmethod
    def alive(pid: int) -> bool:
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
        except OSError:
            return False
        return stat.rsplit(")", 1)[1].split()[0] != "Z"

    def test_a_child_that_ignores_sigterm_does_not_outlive_the_cli(self) -> None:
        from coding_wand.claude_runner import _terminate, spawn_kwargs
        process = subprocess.Popen([sys.executable, "-c", self.PARENT], stdout=subprocess.PIPE, text=True, **spawn_kwargs())
        self.addCleanup(process.stdout.close)
        child = int(process.stdout.readline())
        self.addCleanup(lambda: self.alive(child) and os.kill(child, 9))
        _terminate(process)
        self.assertIsNotNone(process.returncode)
        deadline = time.monotonic() + 2
        while self.alive(child) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(self.alive(child), "the tool outlived the CLI")

    COMMANDS = (
        "import subprocess, sys\n"
        "line = \"setsid sh -c 'echo detached $$; exec sleep 600' & sleep 600 & echo inside $!; wait\"\n"
        "command = subprocess.Popen(['bash', '-c', line], start_new_session=True, stdout=subprocess.PIPE, text=True)\n"
        "pids = dict(command.stdout.readline().split() for _ in range(2))\n"
        "print(command.pid, pids['inside'], pids['detached'], flush=True)\n"
        "sys.stdin.readline()\n"
    )

    def cli_with_a_command(self) -> tuple[subprocess.Popen, int, int, int]:
        from coding_wand.claude_runner import spawn_kwargs
        process = subprocess.Popen([sys.executable, "-c", self.COMMANDS], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   text=True, **spawn_kwargs())
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.stdin.close)
        shell, inside, detached = (int(word) for word in process.stdout.readline().split())
        for pid in (shell, inside, detached):
            self.addCleanup(lambda pid=pid: self.alive(pid) and os.kill(pid, 9))
        return process, shell, inside, detached

    def gone(self, *pids: int) -> bool:
        deadline = time.monotonic() + 3
        while any(self.alive(pid) for pid in pids) and time.monotonic() < deadline:
            time.sleep(0.05)
        return not any(self.alive(pid) for pid in pids)

    def test_the_commands_of_a_cli_that_is_killed_go_with_it(self) -> None:
        from coding_wand.claude_runner import _terminate
        process, shell, inside, detached = self.cli_with_a_command()
        _terminate(process)
        self.assertIsNotNone(process.returncode)
        self.assertTrue(self.gone(shell, inside), "the command outlived the CLI that was killed")
        self.assertTrue(self.alive(detached), "what left the command's session on purpose was killed too")

    def test_what_a_cli_leaves_of_its_commands_as_it_exits_is_ended(self) -> None:
        from coding_wand.claude_runner import command_children, end_commands
        process, shell, inside, detached = self.cli_with_a_command()
        sessions = command_children(process.pid)
        self.assertEqual(sessions, {shell})
        process.stdin.close()
        process.wait(timeout=5)
        self.assertEqual(end_commands(sessions), 2)
        self.assertTrue(self.gone(shell, inside))
        self.assertTrue(self.alive(detached))
        self.assertEqual(end_commands(sessions), 0)
        self.assertEqual(end_commands(set()), 0)

    def test_the_commands_of_a_cli_that_dies_are_ended_from_what_was_noted(self) -> None:
        from unittest import mock
        from coding_wand import claude_runner
        process, shell, inside, detached = self.cli_with_a_command()
        with mock.patch.object(claude_runner, "COMMAND_WATCH_SECONDS", 0.05):
            claude_runner.watch_commands(process)
            deadline = time.monotonic() + 5
            while process._zcb_commands.last != {shell} and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(process._zcb_commands.last, {shell})
            os.kill(process.pid, 9)
            process.wait(timeout=5)
            self.assertEqual(claude_runner.command_children(process.pid), set())
            self.assertTrue(self.alive(shell) and self.alive(inside))
            with self.assertLogs("coding_wand.claude_runner", level="WARNING") as logs:
                claude_runner._end_group(process)
        self.assertIn("left 2 process(es) of its commands running", logs.output[0])
        self.assertTrue(self.gone(shell, inside))
        self.assertTrue(self.alive(detached))
        self.assertEqual(claude_runner.commands_of(process), {shell})
        claude_runner._end_group(process)


class MakeWayTests(unittest.TestCase):

    run_turn = ClaudeRunnerTests.run_turn
    run_in_background = ClaudeRunnerTests.run_in_background
    wait_for = ClaudeRunnerTests.wait_for
    PATIENCE = 60.0

    def setUp(self) -> None:
        ClaudeRunnerTests.setUp(self)
        self.controls = Path(self.temporary.name) / "controls.jsonl"
        shared = self.runner.build_env

        def build_env() -> dict[str, str]:
            return {**shared(), "FAKE_CLAUDE_CONTROL_LOG": str(self.controls)}

        self.runner.build_env = build_env
        self.runner.idle_timeout = 30.0
        self.runner.total_timeout = 120.0

    def moves(self) -> list[dict]:
        lines = self.controls.read_text(encoding="utf-8").splitlines() if self.controls.exists() else []
        return [request for request in map(json.loads, lines) if request.get("subtype") == "background_tasks"]

    def raw(self, turn_id: str = "turn-1") -> str:
        path = Path(self.temporary.name) / "logs" / f"{turn_id}.jsonl"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def state(self, turn_id: str = "turn-1") -> str:
        runner = self.runner
        with runner._lock:
            known = {"foreground": dict(runner._foreground.get(turn_id, {})),
                     "asked": sorted(runner._moves_asked.get(turn_id, ())), "refused": turn_id in runner._moves_refused,
                     "made_way": runner._made_way.get(turn_id), "waiting": bool(runner._waits.get(turn_id)),
                     "input open": turn_id in runner._inputs}
        tail = "\n".join(line[:300] for line in self.raw(turn_id).splitlines()[-12:])
        return (f"turn {turn_id}: {known}; asked of the CLI: {self.moves()}; "
                f"the step's mark: {(self.cwd / 'yield-started').exists()}; the CLI's last lines:\n{tail}")

    def until(self, what: str, condition, turn_id: str = "turn-1") -> None:
        if not self.wait_for(condition, self.PATIENCE):
            self.fail(f"timed out after {self.PATIENCE:.0f} s waiting for {what}; {self.state(turn_id)}")

    def started(self, turn_id: str = "turn-1", steps: tuple[str, ...] = ("toolu_y1",)) -> None:
        self.until(f"the step to run and the runner to know {steps} as in the foreground",
                   lambda: (self.cwd / "yield-started").exists()
                   and set(steps) <= set(self.runner._foreground.get(turn_id, {})), turn_id)

    def waiting(self, turn_id: str = "turn-1") -> None:
        self.until("a wait of ours on a step the runner knows", lambda: self.runner.is_waiting(turn_id)
                   and "toolu_b" in self.runner._foreground.get(turn_id, {}), turn_id)

    def follow_up(self, text: str, turn_id: str = "turn-1") -> list[float]:
        read: list[float] = []
        sent = time.monotonic()
        self.assertTrue(self.runner.send_input(turn_id, text, on_read=lambda: read.append(time.monotonic() - sent)),
                        self.state(turn_id))
        return read

    def finished(self, thread: threading.Thread, holder: list, turn_id: str = "turn-1"):
        thread.join(self.PATIENCE)
        if thread.is_alive() or not holder:
            self.fail(f"the turn did not end within {self.PATIENCE:.0f} s; {self.state(turn_id)}")
        self.assertEqual(holder[0].status, "done", f"{holder[0].error}; {self.state(turn_id)}")
        return holder[0]

    def read_before_the_step_ended(self, text: str, step: str = "by1", turn_id: str = "turn-1") -> bool:
        echo = over = None
        for number, line in enumerate(self.raw(turn_id).splitlines()):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if echo is None and event.get("type") == "user" and event.get("isReplay") is True \
                    and text in json.dumps(event.get("message"), ensure_ascii=False):
                echo = number
            if over is None and event.get("subtype") == "task_notification" and event.get("task_id") == step \
                    and event.get("status") == "completed":
                over = number
        self.assertIsNotNone(echo, f"the CLI never echoed {text!r}; {self.state(turn_id)}")
        self.assertIsNotNone(over, f"step {step} never reported its end; {self.state(turn_id)}")
        return echo < over

    def test_which_task_starts_are_foreground_steps(self) -> None:
        from coding_wand.claude_runner import foreground_step, step_left_foreground
        root = {"toolu_r"}
        base = {"type": "system", "subtype": "task_started", "task_id": "t1", "tool_use_id": "toolu_r",
                "task_type": "local_bash", "is_backgrounded": False}
        self.assertEqual(foreground_step(base, root), ("toolu_r", "t1"))
        self.assertEqual(foreground_step({**base, "task_type": "local_agent"}, root), ("toolu_r", "t1"))
        for changed in ({"is_backgrounded": True}, {"is_backgrounded": None}, {"task_type": "local_workflow"},
                        {"task_type": "remote_agent"}, {"owned_by_subagent": True}, {"parent_task_id": "a1"},
                        {"tool_use_id": "toolu_sub"}, {"task_id": ""}, {"subtype": "task_updated"}):
            self.assertIsNone(foreground_step({**base, **changed}, root), changed)
        unknown = dict(base)
        del unknown["is_backgrounded"]
        self.assertIsNone(foreground_step(unknown, root))
        self.assertEqual(step_left_foreground({"type": "system", "subtype": "task_notification", "task_id": "t1", "status": "completed"}), "t1")
        self.assertEqual(step_left_foreground({"type": "system", "subtype": "task_updated", "task_id": "t1",
                                               "patch": {"is_backgrounded": True}}), "t1")
        self.assertIsNone(step_left_foreground({"type": "system", "subtype": "task_updated", "task_id": "t1", "patch": {"status": "running"}}))
        self.assertIsNone(step_left_foreground({"type": "system", "subtype": "task_started", "task_id": "t1"}))
        self.runner._foreground["t"] = {"toolu_a": "ta", "toolu_b": "tb", "toolu_c": "tc"}
        self.runner._step_over("t", tool_use_id="toolu_a")
        self.runner._step_over("t", task_id="tb")
        self.runner._step_over("t", tool_use_id="toolu_x")
        self.assertEqual(self.runner._foreground["t"], {"toolu_c": "tc"})

    def test_a_follow_up_moves_a_foreground_bash_step_and_is_read_at_once(self) -> None:
        thread, holder = self.run_in_background("YIELD bash secs=4", wake_waits=True)
        self.started()
        read = self.follow_up("新消息")
        self.assertTrue(self.runner.made_way("turn-1"), self.state())
        self.until("the follow-up to be read", lambda: read)
        result = self.finished(thread, holder)
        self.assertTrue(self.read_before_the_step_ended("新消息"))
        self.assertEqual(self.moves(), [{"subtype": "background_tasks", "tool_use_id": "toolu_y1"}])
        self.assertIn("已读追加：新消息", result.final_text)
        self.assertIn("后台步骤 by1 完成。", result.final_text)
        self.assertFalse(self.runner.made_way("turn-1"))

    def test_a_follow_up_before_the_step_announces_itself_is_asked_for_then(self) -> None:
        thread, holder = self.run_in_background("YIELD bash late secs=4", wake_waits=True)
        self.until("the tool call (the fake then waits for the follow-up)", lambda: "toolu_y1" in self.raw())
        read = self.follow_up("先看这个")
        self.assertFalse(self.runner.made_way("turn-1"))
        self.until("the follow-up to be read", lambda: read)
        result = self.finished(thread, holder)
        self.assertTrue(self.read_before_the_step_ended("先看这个"))
        self.assertEqual(self.moves(), [{"subtype": "background_tasks", "tool_use_id": "toolu_y1"}])
        self.assertIn("已读追加：先看这个", result.final_text)

    def test_nothing_is_asked_when_nobody_sends_anything(self) -> None:
        result = self.run_turn("YIELD bash secs=1.5", wake_waits=True)
        self.assertEqual(result.status, "done", f"{result.error}; {self.state()}")
        self.assertIn("步骤跑完了。", result.final_text)
        self.assertEqual(self.moves(), [])
        self.assertIn('"task_started"', self.raw())

    def test_nothing_is_asked_while_the_model_answers(self) -> None:
        thread, holder = self.run_in_background("sleep 1.5", wake_waits=True)
        self.until("the model's first words", lambda: "开始处理" in self.raw())
        self.follow_up("追加")
        self.assertFalse(self.runner.made_way("turn-1"))
        result = self.finished(thread, holder)
        self.assertIn("完成：追加", result.final_text)
        self.assertEqual(self.moves(), [])

    def test_a_foreground_agent_is_moved_not_its_sub_agents_command(self) -> None:
        thread, holder = self.run_in_background("YIELD agent secs=4", wake_waits=True)
        self.started(steps=("toolu_ya",))
        read = self.follow_up("顺便看看日志")
        self.until("the follow-up to be read", lambda: read)
        result = self.finished(thread, holder)
        self.assertTrue(self.read_before_the_step_ended("顺便看看日志", step="ya"))
        self.assertEqual(self.moves(), [{"subtype": "background_tasks", "tool_use_id": "toolu_ya"}])
        self.assertIn("已读追加：顺便看看日志", result.final_text)
        self.assertIn("后台步骤 ya 完成。", result.final_text)

    def test_a_sub_agents_command_under_a_background_agent_is_left_alone(self) -> None:
        thread, holder = self.run_in_background("YIELD bgagent secs=3", wake_waits=True)
        self.started(steps=())
        self.until("the sub-agent's command to be announced", lambda: '"toolu_ys"' in self.raw())
        read = self.follow_up("进展如何")
        self.assertFalse(self.runner.made_way("turn-1"))
        self.until("the follow-up to be read", lambda: read)
        result = self.finished(thread, holder)
        self.assertIn("已读追加：进展如何", result.final_text)
        self.assertEqual(self.moves(), [])

    def test_a_wait_of_ours_is_woken_and_not_moved(self) -> None:
        self.runner.idle_timeout = 1.0
        thread, holder = self.run_in_background("STARTED BASH: sleep 600", wake_waits=True)
        self.waiting()
        self.follow_up("新消息")
        self.assertFalse(self.runner.made_way("turn-1"))
        result = self.finished(thread, holder)
        self.assertIn("bash updated rc=75", result.final_text)
        self.assertIn("完成：新消息", result.final_text)
        self.assertEqual(self.moves(), [])

    def test_the_bots_reminder_ends_a_wait_and_moves_no_step(self) -> None:
        idle, self.runner.idle_timeout = self.runner.idle_timeout, 1.0
        thread, holder = self.run_in_background("STARTED BASH: sleep 600", wake_waits=True)
        self.waiting()
        self.assertTrue(self.runner.send_input("turn-1", "提醒", nudge=True), self.state())
        result = self.finished(thread, holder)
        self.assertIn("bash updated rc=75", result.final_text)
        self.assertIn("来了新消息", result.final_text)
        self.assertIn("完成：提醒", result.final_text)
        self.assertNotIn("⚠️", result.final_text)
        self.assertEqual(self.moves(), [])
        self.runner.idle_timeout = idle
        (self.cwd / "yield-started").unlink(missing_ok=True)
        thread, holder = self.run_in_background("YIELD bash secs=3", wake_waits=True)
        self.started()
        read: list[int] = []
        self.assertTrue(self.runner.send_input("turn-1", "提醒", on_read=lambda: read.append(1), nudge=True), self.state())
        self.assertFalse(self.runner.made_way("turn-1"))
        result = self.finished(thread, holder)
        self.assertEqual(self.moves(), [])
        self.assertTrue(read)
        self.assertFalse(self.read_before_the_step_ended("提醒"))
        self.assertNotIn("⚠️", result.final_text)

    def test_a_refusal_ends_the_asking_for_that_turn_only(self) -> None:
        thread, holder = self.run_in_background("YIELD bash error secs=3", wake_waits=True)
        self.started()
        with self.assertLogs("coding_wand.claude_runner", level="WARNING") as logs:
            read = self.follow_up("新消息")
            self.until("the CLI's refusal", lambda: "turn-1" in self.runner._moves_refused)
            self.follow_up("第二条")
            self.assertFalse(self.runner.made_way("turn-1"))
            result = self.finished(thread, holder)
        self.assertEqual(len([line for line in logs.output if "refused background_tasks" in line]), 1)
        self.assertTrue(read)
        self.assertFalse(self.read_before_the_step_ended("新消息"))
        self.assertIn("已读追加：新消息", result.final_text)
        self.assertEqual(len(self.moves()), 1)
        self.assertEqual(self.runner._moves_refused, set())
        (self.cwd / "yield-started").unlink()
        thread, holder = self.run_in_background("YIELD bash secs=4", wake_waits=True, turn_id="turn-2")
        self.started("turn-2")
        again = self.follow_up("再一条", turn_id="turn-2")
        self.assertTrue(self.runner.made_way("turn-2"), self.state("turn-2"))
        self.until("the follow-up to be read", lambda: again, "turn-2")
        result = self.finished(thread, holder, "turn-2")
        self.assertTrue(self.read_before_the_step_ended("再一条", turn_id="turn-2"))
        self.assertIn("已读追加：再一条", result.final_text)
        self.assertEqual(len(self.moves()), 2)

    def test_nothing_to_move_is_harmless(self) -> None:
        thread, holder = self.run_in_background("YIELD bash gone secs=2", wake_waits=True)
        self.started()
        read = self.follow_up("新消息")
        self.assertTrue(self.runner.made_way("turn-1"), self.state())
        self.follow_up("第二条")
        self.assertTrue(self.runner.made_way("turn-1"), self.state())
        result = self.finished(thread, holder)
        self.assertTrue(read)
        self.assertFalse(self.read_before_the_step_ended("新消息"))
        self.assertIn("已读追加：新消息", result.final_text)
        self.assertEqual(len(self.moves()), 1)
        self.assertFalse(self.runner._moves_refused)

    def test_two_foreground_steps_are_asked_for_each(self) -> None:
        thread, holder = self.run_in_background("YIELD two secs=4", wake_waits=True)
        self.started(steps=("toolu_y1", "toolu_y2"))
        read = self.follow_up("新消息")
        self.until("the follow-up to be read", lambda: read)
        result = self.finished(thread, holder)
        self.assertEqual(sorted(request["tool_use_id"] for request in self.moves()), ["toolu_y1", "toolu_y2"])
        self.assertIn("后台步骤 by1 完成。", result.final_text)
        self.assertIn("后台步骤 by2 完成。", result.final_text)

    def test_a_second_follow_up_asks_nothing_more(self) -> None:
        thread, holder = self.run_in_background("YIELD bash secs=4", wake_waits=True)
        self.started()
        first = self.follow_up("第一条")
        second = self.follow_up("第二条")
        self.until("both follow-ups to be read", lambda: first and second)
        third = self.follow_up("第三条")
        self.assertFalse(self.runner.made_way("turn-1"))
        self.finished(thread, holder)
        self.assertTrue(third)
        self.assertEqual(len(self.moves()), 1)


if __name__ == "__main__":
    unittest.main()
