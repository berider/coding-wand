from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from coding_wand import claude_runner
from coding_wand.claude_runner import ClaudeRunner, TurnCallbacks

from fakes import fake_bin

FAKE = Path(fake_bin("fake_claude.py"))
SEP = "\n\n---\n\n"


def text(said: str, *, sub: str | None = None) -> dict:
    return {"type": "assistant", "parent_tool_use_id": sub, "message": {
        "model": "claude-opus-5", "role": "assistant", "content": [{"type": "text", "text": said}],
        "stop_reason": None, "usage": {"input_tokens": 2, "output_tokens": 5}}}


def call(tool_id: str, name: str, args: dict, *, sub: str | None = None) -> dict:
    return {"type": "assistant", "parent_tool_use_id": sub, "message": {
        "model": "claude-opus-5", "role": "assistant",
        "content": [{"type": "tool_use", "id": tool_id, "name": name, "input": args}],
        "stop_reason": None, "usage": {"input_tokens": 2, "output_tokens": 5}}}


def tool_result(tool_id: str, said: str = "ok", detail: dict | None = None, *, sub: str | None = None) -> dict:
    return {"type": "user", "parent_tool_use_id": sub, "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": tool_id, "content": said}]},
        **({"tool_use_result": detail} if detail is not None else {})}


def started(task: str, kind: str, tool_id: str, background: bool, **extra) -> dict:
    return {"type": "system", "subtype": "task_started", "task_id": task, "task_type": kind,
            "tool_use_id": tool_id, "run_id": f"run-{task}", "is_backgrounded": background,
            "description": "placeholder", **extra}


def ended(task: str, tool_id: str, status: str = "completed", handback: bool = False) -> dict:
    return {"type": "system", "subtype": "task_notification", "task_id": task, "tool_use_id": tool_id,
            "run_id": f"run-{task}", "status": status, "summary": "placeholder",
            **({"handback": "send", "handback_report": "placeholder report"} if handback else {})}


def listed(*tasks: str) -> dict:
    return {"type": "system", "subtype": "background_tasks_changed",
            "tasks": [{"task_id": task, "task_type": "local_agent"} for task in tasks]}


def init() -> dict:
    return {"type": "system", "subtype": "init", "model": "claude-opus-5", "permissionMode": "auto",
            "cwd": "/placeholder", "claude_code_version": "fake"}


def peer(task: str, tool_id: str | None = None) -> dict:
    origin = {"kind": "peer", "from": task, "name": "helper", "senderTaskId": task, "handback": True,
              "body": "placeholder", "handbackReportText": "placeholder report"}
    if tool_id:
        origin["handbackToolUseId"] = tool_id
    return {"type": "user", "isReplay": True, "isSynthetic": True, "origin": origin, "parent_tool_use_id": None,
            "message": {"role": "user", "content": [{"type": "text", "text": "[hand-back placeholder]"}]}}


def notice_replay(task: str) -> dict:
    return {"type": "user", "isReplay": True, "parent_tool_use_id": None,
            "origin": {"kind": "task-notification", "producer": "session-task", "runId": f"run-{task}"},
            "message": {"role": "user", "content": [{"type": "text", "text": "<task-notification>placeholder</task-notification>"}]}}


def result(said: str, origin: str | None = None, turns: int = 1) -> dict:
    return {"type": "result", "subtype": "success", "is_error": False, "result": said, "num_turns": turns,
            "queued_turn_count": 0, "stop_reason": "end_turn", "terminal_reason": "completed",
            "duration_api_ms": 100, "total_cost_usd": 0.01, "usage": {"input_tokens": 10, "output_tokens": 5},
            **({"origin": {"kind": origin}} if origin else {})}


def empty_notice() -> dict:
    return {"type": "result", "subtype": "success", "is_error": False, "result": "", "num_turns": 0,
            "queued_turn_count": 0, "duration_api_ms": 0, "total_cost_usd": 0.01,
            "usage": {"input_tokens": 0, "output_tokens": 0},
            "origin": {"kind": "task-notification", "producer": "session-task"}}


def launch(task: str, tool_id: str, report: str) -> list[dict]:
    return [
        call(tool_id, "Agent", {"description": "placeholder", "prompt": "placeholder", "run_in_background": True}),
        started(task, "local_agent", tool_id, True, subagent_type="general-purpose"),
        listed(task),
        tool_result(tool_id, "Async agent launched", {"isAsync": True, "status": "async_launched", "agentId": task}),
        text(report, sub=tool_id),
    ]


def hand_back(task: str, tool_id: str, left: tuple[str, ...] = ()) -> list[dict]:
    return [ended(task, tool_id, handback=True), listed(*left), init(), peer(task, tool_id)]


def foreground_bash(tool_id: str, task: str) -> list[dict]:
    return [
        call(tool_id, "Bash", {"command": "true", "description": "placeholder"}),
        started(task, "local_bash", tool_id, False),
        ended(task, tool_id),
        tool_result(tool_id, "ok", {"stdout": "", "stderr": "", "interrupted": False, "isImage": False}),
    ]


class _Replay(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.cwd = self.root / "proj"
        self.cwd.mkdir()
        self.projects = self.root / "projects"
        self.script = self.root / "script.json"
        self.notes = self.root / "notes.txt"
        self.runner = ClaudeRunner(
            claude_bin=str(FAKE), projects_dir=self.projects, logs_dir=self.root / "logs",
            allowed_dirs=(str(self.root),), idle_timeout=8.0, total_timeout=30.0,
            base_env={"HOME": str(self.root), "PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        )
        original = self.runner.build_env

        def build_env() -> dict[str, str]:
            env = original()
            env.update(FAKE_CLAUDE_PROJECTS_DIR=str(self.projects), PYTHONPATH=os.pathsep.join(sys.path),
                       FAKE_CLAUDE_SCRIPT=str(self.script), FAKE_CLAUDE_SCRIPT_LOG=str(self.notes))
            return env

        self.runner.build_env = build_env

    def replay(self, events: list[dict], callbacks: TurnCallbacks | None = None):
        self.script.write_text(json.dumps(events, ensure_ascii=False), encoding="utf-8")
        began = time.monotonic()
        outcome = self.runner.run_turn(turn_id="turn-1", cwd=str(self.cwd), prompt="placeholder question",
                                       cli_session_id="11111111-2222-3333-4444-555555555555", callbacks=callbacks)
        return outcome, time.monotonic() - began

    def assert_ends_at_final_result(self, events: list[dict], final: str, *, not_in: tuple[str, ...] = (),
                                    callbacks: TurnCallbacks | None = None):
        self.assertEqual(events[-1]["type"], "result")
        outcome, took = self.replay(events, callbacks)
        emitted = sum(1 for event in events if "_pause" not in event)
        self.assertEqual(self.notes.read_text(encoding="utf-8").splitlines(), [f"eof before {emitted}"],
                         "stdin must close once, right after the final result")
        self.assertEqual(outcome.status, "done", outcome.error)
        self.assertIsNone(outcome.error)
        self.assertEqual((outcome.final_text or "").split(SEP)[-1], final)
        for wrong in not_in:
            self.assertNotIn(wrong, outcome.final_text or "")
        self.assertLess(took, 6.0, "nothing may wait for a timeout")
        return outcome


class TheirSequencesTests(_Replay):
    def test_foreground_bash_after_hand_back_without_a_later_empty_list(self) -> None:
        events = [
            *launch("a1", "toolu_a1", "SUB REPORT"),
            text("ROOT INTERIM"), result("ROOT INTERIM", turns=2),
            *hand_back("a1", "toolu_a1"),
            *foreground_bash("toolu_b1", "b1"),
            notice_replay("a1"),
            text("ROOT FINAL"), result("ROOT FINAL", "peer", turns=2),
        ]
        outcome = self.assert_ends_at_final_result(events, "ROOT FINAL", not_in=("SUB REPORT",))
        self.assertEqual(outcome.final_text, "ROOT INTERIM" + SEP + "ROOT FINAL")

    def test_first_agent_seen_was_woken_from_an_earlier_turn(self) -> None:
        events = [
            call("toolu_s1", "SendMessage", {"to": "a0", "message": "placeholder"}),
            started("a0", "local_agent", "toolu_s1", True),
            listed("a0"),
            tool_result("toolu_s1", "ok", {"success": True, "message": "placeholder",
                                          "resumedAgentId": "a0", "revivedAgentId": "a0"}),
            text("SUB REPORT", sub="toolu_s1"),
            text("ROOT INTERIM"), result("ROOT INTERIM", turns=2),
            *hand_back("a0", "toolu_s1"),
            *foreground_bash("toolu_b1", "b1"),
            notice_replay("a0"),
            text("ROOT FINAL"), result("ROOT FINAL", "peer", turns=2),
        ]
        self.assert_ends_at_final_result(events, "ROOT FINAL", not_in=("SUB REPORT",))

    def test_a_hands_back_root_starts_b_alternating_wakes_b_last(self) -> None:
        wake_a = lambda tool_id: [
            call(tool_id, "SendMessage", {"to": "a1", "message": "placeholder"}),
            started("a1", "local_agent", tool_id, True), listed("a1", "a2"),
            tool_result(tool_id, "ok", {"success": True, "resumedAgentId": "a1", "revivedAgentId": "a1"}),
        ]
        events = [
            *launch("a1", "toolu_a1", "SUB A REPORT"),
            text("ROOT INTERIM 1"), result("ROOT INTERIM 1", turns=2),
            *hand_back("a1", "toolu_a1"),
            *launch("a2", "toolu_a2", "SUB B REPORT"),
            notice_replay("a1"),
            *wake_a("toolu_s1"),
            text("ROOT INTERIM 2"), result("ROOT INTERIM 2", "peer", turns=3),
            *hand_back("a1", "toolu_s1", left=("a2",)),
            *wake_a("toolu_s2"),
            text("ROOT INTERIM 3"), result("ROOT INTERIM 3", "peer", turns=2),
            *hand_back("a1", "toolu_s2", left=("a2",)),
            text("ROOT INTERIM 4"), result("ROOT INTERIM 4", "peer"),
            *hand_back("a2", "toolu_a2"),
            notice_replay("a2"),
            text("ROOT FINAL"), result("ROOT FINAL", "peer"),
        ]
        self.assert_ends_at_final_result(events, "ROOT FINAL", not_in=("SUB A REPORT", "SUB B REPORT"))

    def test_monitor_replay_between_hand_back_and_root_answer(self) -> None:
        events = [
            call("toolu_m1", "Monitor", {"command": "tail -f placeholder", "description": "placeholder"}),
            started("m1", "local_bash", "toolu_m1", True),
            tool_result("toolu_m1", "Monitor started"),
            *launch("a1", "toolu_a1", "SUB REPORT"),
            text("ROOT INTERIM"), result("ROOT INTERIM", turns=3),
            *hand_back("a1", "toolu_a1", left=("m1",)),
            ended("m1", "toolu_m1"), listed(),
            notice_replay("m1"),
            text("ROOT FINAL"), result("ROOT FINAL", "peer", turns=1),
        ]
        self.assert_ends_at_final_result(events, "ROOT FINAL", not_in=("SUB REPORT",))

    def test_root_delegates_to_a_foreground_agent_after_a_hand_back(self) -> None:
        events = [
            *launch("a1", "toolu_a1", "SUB REPORT"),
            text("ROOT INTERIM"), result("ROOT INTERIM", turns=2),
            *hand_back("a1", "toolu_a1"),
            notice_replay("a1"),
            call("toolu_f1", "Agent", {"description": "placeholder", "prompt": "placeholder"}),
            started("f1", "local_agent", "toolu_f1", False),
            text("FOREGROUND SUB REPORT", sub="toolu_f1"),
            ended("f1", "toolu_f1", handback=True),
            tool_result("toolu_f1", "FOREGROUND SUB REPORT", {
                "status": "completed", "agentId": "f1", "handback": "send", "handbackReport": "FOREGROUND SUB REPORT",
                "content": [{"type": "text", "text": "FOREGROUND SUB REPORT"}]}),
            peer("f1", "toolu_f1"),
            text("ROOT FINAL"), result("ROOT FINAL", "peer", turns=3),
        ]
        self.assert_ends_at_final_result(events, "ROOT FINAL", not_in=("SUB REPORT", "FOREGROUND SUB REPORT"))


def session_task_result(said: str, task: str, turns: int = 1) -> dict:
    return {**result(said, turns=turns),
            "origin": {"kind": "task-notification", "producer": "session-task", "runId": f"run-{task}"}}


def follow_up_echo(said: str) -> dict:
    return {"type": "user", "isReplay": True, "parent_tool_use_id": None,
            "message": {"role": "user", "content": [{"type": "text", "text": said}]}}


class PeerBotSequencesTests(_Replay):

    def test_agent_without_hand_back_ends_at_its_session_task_result(self) -> None:
        events = [
            *launch("a1", "toolu_a1", "SUB REPORT"),
            text("ROOT INTERIM"), result("ROOT INTERIM", turns=2),
            ended("a1", "toolu_a1"), listed(), init(), notice_replay("a1"),
            text("ROOT FINAL"), session_task_result("ROOT FINAL", "a1"),
        ]
        outcome = self.assert_ends_at_final_result(events, "ROOT FINAL", not_in=("SUB REPORT",))
        self.assertEqual(outcome.final_text, "ROOT INTERIM" + SEP + "ROOT FINAL")

    def test_two_agents_finishing_apart_end_at_the_last(self) -> None:
        events = [
            *launch("a1", "toolu_a1", "SUB 1"), *launch("a2", "toolu_a2", "SUB 2"),
            text("ROOT INTERIM"), result("ROOT INTERIM", turns=3),
            ended("a1", "toolu_a1"), listed("a2"), init(), notice_replay("a1"),
            text("ROOT MID"), session_task_result("ROOT MID", "a1"), {"_pause": 1.0},
            ended("a2", "toolu_a2"), listed(), init(), notice_replay("a2"),
            text("ROOT FINAL"), session_task_result("ROOT FINAL", "a2"),
        ]
        outcome = self.assert_ends_at_final_result(events, "ROOT FINAL", not_in=("SUB 1", "SUB 2"))
        self.assertEqual(outcome.final_text, SEP.join(["ROOT INTERIM", "ROOT MID", "ROOT FINAL"]))

    def test_no_run_ids_anywhere_still_ends(self) -> None:
        notification = ended("a1", "toolu_a1")
        notification.pop("run_id")
        events = [
            *launch("a1", "toolu_a1", "SUB REPORT"),
            text("ROOT INTERIM"), result("ROOT INTERIM", turns=2),
            notification, listed(), init(), notice_replay("a1"),
            text("ROOT FINAL"), result("ROOT FINAL", "task-notification"),
        ]
        self.assert_ends_at_final_result(events, "ROOT FINAL")

    def test_a_follow_up_while_waiting_is_answered_and_the_agent_still_awaited(self) -> None:
        events = [
            *launch("a1", "toolu_a1", "SUB REPORT"),
            text("ROOT INTERIM"), result("ROOT INTERIM", turns=2), {"_pause": 1.0},
            follow_up_echo("placeholder follow-up"),
            text("ROOT ANSWERS FOLLOW-UP"), result("ROOT ANSWERS FOLLOW-UP"), {"_pause": 0.5},
            ended("a1", "toolu_a1"), listed(), init(), notice_replay("a1"),
            text("ROOT FINAL"), session_task_result("ROOT FINAL", "a1"),
        ]
        sent: list[bool] = []

        def follow_up(line: str) -> None:
            if "后台任务没报结束" in line and not sent:
                sent.append(self.runner.send_input("turn-1", "placeholder follow-up"))

        outcome = self.assert_ends_at_final_result(events, "ROOT FINAL", not_in=("SUB REPORT",),
                                                   callbacks=TurnCallbacks(on_activity=follow_up))
        self.assertTrue(sent and sent[0])
        self.assertEqual(outcome.final_text, SEP.join(["ROOT INTERIM", "ROOT ANSWERS FOLLOW-UP", "ROOT FINAL"]))

    def test_a_notification_that_never_comes_ends_at_the_idle_limit_with_the_reason(self) -> None:
        self.runner.idle_timeout = 1.5
        events = [
            *launch("a1", "toolu_a1", "SUB REPORT"),
            text("ROOT INTERIM"), result("ROOT INTERIM", turns=2),
            listed(), init(), notice_replay("a1"),
            text("ROOT FINAL"), session_task_result("ROOT FINAL", "a1"), {"_pause": 4.0},
        ]
        outcome, took = self.replay(events)
        self.assertGreater(took, 1.4)
        self.assertLess(took, 6.0)
        self.assertEqual(outcome.status, "done", outcome.error)
        answer, _, warning = (outcome.final_text or "").rpartition(SEP)
        self.assertEqual(answer, "ROOT INTERIM" + SEP + "ROOT FINAL")
        self.assertTrue(warning.startswith("⚠️ "), warning)
        self.assertIn("停下时还有 1 个后台任务没有报结束", warning)


class EarlyCloseTests(_Replay):

    def test_zero_turn_notice_while_another_agent_runs_keeps_stdin_open(self) -> None:
        events = [
            *launch("a1", "toolu_a1", "SUB REPORT 1"),
            *launch("a2", "toolu_a2", "SUB REPORT 2"),
            text("ROOT INTERIM"), result("ROOT INTERIM", turns=3),
            ended("a1", "toolu_a1"), listed("a2"), init(), empty_notice(),
            *hand_back("a2", "toolu_a2"),
            notice_replay("a2"),
            text("ROOT FINAL"), result("ROOT FINAL", "peer"),
        ]
        self.assert_ends_at_final_result(events, "ROOT FINAL", not_in=("SUB REPORT 1", "SUB REPORT 2"))

    def test_hand_back_injected_into_the_running_segment(self) -> None:
        events = [
            *launch("a1", "toolu_a1", "SUB REPORT"),
            call("toolu_b0", "Bash", {"command": "true", "description": "placeholder"}),
            ended("a1", "toolu_a1", handback=True), listed(),
            tool_result("toolu_b0"),
            peer("a1", "toolu_a1"), notice_replay("a1"),
            text("ROOT FINAL"), result("ROOT FINAL", turns=4),
        ]
        self.assert_ends_at_final_result(events, "ROOT FINAL", not_in=("SUB REPORT",))

    def test_zero_turn_notice_between_hand_back_and_its_replay(self) -> None:
        events = [
            call("toolu_m1", "Monitor", {"command": "placeholder", "description": "placeholder"}),
            started("m1", "local_bash", "toolu_m1", True), tool_result("toolu_m1", "Monitor started"),
            *launch("a1", "toolu_a1", "SUB REPORT"),
            text("ROOT INTERIM"), result("ROOT INTERIM", turns=3),
            ended("a1", "toolu_a1", handback=True), listed("m1"),
            ended("m1", "toolu_m1"), listed(), init(), empty_notice(), {"_pause": 1.0},
            init(), peer("a1", "toolu_a1"), notice_replay("a1"),
            text("ROOT FINAL"), result("ROOT FINAL", "peer"),
        ]
        self.assert_ends_at_final_result(events, "ROOT FINAL")

    def test_root_result_after_last_agent_ended_before_hand_back_turn(self) -> None:
        events = [
            *launch("a1", "toolu_a1", "SUB REPORT"),
            ended("a1", "toolu_a1", handback=True), listed(),
            text("ROOT INTERIM"), result("ROOT INTERIM", turns=2), {"_pause": 1.0},
            init(), peer("a1", "toolu_a1"), notice_replay("a1"),
            text("ROOT FINAL"), result("ROOT FINAL", "peer"),
        ]
        self.assert_ends_at_final_result(events, "ROOT FINAL")

    def test_woken_agent_task_started_after_the_root_result(self) -> None:
        events = [
            call("toolu_s1", "SendMessage", {"to": "a0", "message": "placeholder"}),
            tool_result("toolu_s1", "ok", {"success": True, "resumedAgentId": "a0", "revivedAgentId": "a0"}),
            text("ROOT INTERIM"), result("ROOT INTERIM", turns=2), {"_pause": 1.0},
            started("a0", "local_agent", "toolu_s1", True), listed("a0"),
            *hand_back("a0", "toolu_s1"), notice_replay("a0"),
            text("ROOT FINAL"), result("ROOT FINAL", "peer"),
        ]
        self.assert_ends_at_final_result(events, "ROOT FINAL")


class AnnouncedWorkTests(_Replay):

    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(setattr, claude_runner, "ANNOUNCED_GRACE_SECONDS", claude_runner.ANNOUNCED_GRACE_SECONDS)
        self.addCleanup(setattr, claude_runner, "STOP_GRACE_SECONDS", claude_runner.STOP_GRACE_SECONDS)
        claude_runner.STOP_GRACE_SECONDS = 0.2

    def ends_after_the_grace(self, events: list[dict], grace: float = 1.5) -> None:
        claude_runner.ANNOUNCED_GRACE_SECONDS = grace
        outcome, took = self.replay(events)
        emitted = sum(1 for event in events if "_pause" not in event)
        self.assertEqual(self.notes.read_text(encoding="utf-8").splitlines(), [f"eof before {emitted}"])
        self.assertEqual(outcome.status, "done", outcome.error)
        self.assertEqual((outcome.final_text or "").split(SEP)[-1], "ROOT FINAL")
        self.assertGreaterEqual(took, grace)
        self.assertLess(took, grace + 4.0, "the grace, not the idle limit")

    def test_hand_back_announced_and_never_replayed_ends_after_the_grace(self) -> None:
        self.ends_after_the_grace([
            *launch("a1", "toolu_a1", "SUB REPORT"),
            ended("a1", "toolu_a1", handback=True), listed(),
            text("ROOT FINAL"), result("ROOT FINAL", turns=2),
        ])

    def test_wake_announced_and_never_started_ends_after_the_grace(self) -> None:
        self.ends_after_the_grace([
            call("toolu_s1", "SendMessage", {"to": "a0", "message": "placeholder"}),
            tool_result("toolu_s1", "ok", {"success": True, "resumedAgentId": "a0", "revivedAgentId": "a0"}),
            text("ROOT FINAL"), result("ROOT FINAL", turns=2),
        ])

    def test_follow_up_taken_in_during_the_grace_is_answered_before_the_turn_ends(self) -> None:
        claude_runner.ANNOUNCED_GRACE_SECONDS = 1.5
        events = [
            *launch("a1", "toolu_a1", "SUB REPORT"),
            ended("a1", "toolu_a1", handback=True), listed(),
            text("ROOT INTERIM"), result("ROOT INTERIM", turns=2),
            {"_pause": 0.5},
            follow_up_echo("placeholder follow-up"), init(),
            {"_pause": 3.0},
            text("ROOT ANSWERS FOLLOW-UP"), result("ROOT ANSWERS FOLLOW-UP"),
        ]
        sent: list[bool] = []

        def follow_up(said: str) -> None:
            if said == "ROOT INTERIM" and not sent:
                sent.append(self.runner.send_input("turn-1", "placeholder follow-up"))

        outcome, took = self.replay(events, TurnCallbacks(on_progress=follow_up))
        emitted = sum(1 for event in events if "_pause" not in event)
        self.assertTrue(sent and sent[0])
        self.assertEqual(self.notes.read_text(encoding="utf-8").splitlines(), [f"eof before {emitted}"])
        self.assertEqual(outcome.status, "done", outcome.error)
        self.assertEqual(outcome.final_text, SEP.join(["ROOT INTERIM", "ROOT ANSWERS FOLLOW-UP"]))
        self.assertGreaterEqual(took, 3.5 + 1.5)
        self.assertLess(took, 3.5 + 1.5 + 4.0, "the grace, not the idle limit")

    def test_segment_the_cli_opens_during_the_grace_runs_to_its_result(self) -> None:
        claude_runner.ANNOUNCED_GRACE_SECONDS = 1.5
        events = [
            *launch("a1", "toolu_a1", "SUB REPORT"),
            ended("a1", "toolu_a1", handback=True), listed(),
            text("ROOT INTERIM"), result("ROOT INTERIM", turns=2),
            {"_pause": 0.5},
            notice_replay("a1"), init(),
            {"_pause": 3.0},
            text("ROOT FINAL"), session_task_result("ROOT FINAL", "a1"),
        ]
        outcome, took = self.replay(events)
        emitted = sum(1 for event in events if "_pause" not in event)
        self.assertEqual(self.notes.read_text(encoding="utf-8").splitlines(), [f"eof before {emitted}"])
        self.assertEqual(outcome.status, "done", outcome.error)
        self.assertEqual((outcome.final_text or "").split(SEP)[-1], "ROOT FINAL")
        self.assertLess(took, 3.5 + 1.5 + 4.0, "the grace, not the idle limit")

    def test_notice_without_a_model_call_during_the_grace_does_not_extend_it(self) -> None:
        self.ends_after_the_grace([
            *launch("a1", "toolu_a1", "SUB REPORT"),
            ended("a1", "toolu_a1", handback=True), listed(),
            text("ROOT FINAL"), result("ROOT FINAL", turns=2),
            {"_pause": 0.5},
            notice_replay("a1"), init(), empty_notice(),
        ])

    def test_wake_whose_start_came_first_does_not_hold(self) -> None:
        claude_runner.ANNOUNCED_GRACE_SECONDS = 20.0
        events = [
            call("toolu_s1", "SendMessage", {"to": "a0", "message": "placeholder"}),
            started("a0", "local_agent", "toolu_s1", True), listed("a0"),
            tool_result("toolu_s1", "ok", {"success": True, "resumedAgentId": "a0", "revivedAgentId": "a0"}),
            ended("a0", "toolu_s1"), listed(),
            text("ROOT FINAL"), result("ROOT FINAL", turns=2),
        ]
        self.assert_ends_at_final_result(events, "ROOT FINAL")

    def test_message_to_a_running_agent_does_not_hold(self) -> None:
        claude_runner.ANNOUNCED_GRACE_SECONDS = 20.0
        events = [
            call("toolu_s1", "SendMessage", {"to": "a0", "message": "placeholder"}),
            tool_result("toolu_s1", "ok", {"success": True, "message": "placeholder"}),
            text("ROOT FINAL"), result("ROOT FINAL", turns=2),
        ]
        self.assert_ends_at_final_result(events, "ROOT FINAL")

    def test_foreground_agent_hand_back_does_not_hold(self) -> None:
        claude_runner.ANNOUNCED_GRACE_SECONDS = 20.0
        events = [
            call("toolu_f1", "Agent", {"description": "placeholder", "prompt": "placeholder"}),
            started("f1", "local_agent", "toolu_f1", False),
            ended("f1", "toolu_f1", handback=True),
            tool_result("toolu_f1", "FOREGROUND SUB REPORT", {"status": "completed", "agentId": "f1"}),
            text("ROOT FINAL"), result("ROOT FINAL", turns=2),
        ]
        self.assert_ends_at_final_result(events, "ROOT FINAL")

    def test_agent_ending_without_hand_back_does_not_hold(self) -> None:
        claude_runner.ANNOUNCED_GRACE_SECONDS = 20.0
        for status in ("completed", "failed", "stopped"):
            with self.subTest(status=status):
                self.notes.unlink(missing_ok=True)
                events = [
                    *launch("a1", "toolu_a1", "SUB REPORT"),
                    ended("a1", "toolu_a1", status=status), listed(),
                    text("ROOT FINAL"), result("ROOT FINAL", turns=2),
                ]
                self.assert_ends_at_final_result(events, "ROOT FINAL")

    def test_error_result_during_the_hold_ends_at_once(self) -> None:
        claude_runner.ANNOUNCED_GRACE_SECONDS = 20.0
        events = [
            *launch("a1", "toolu_a1", "SUB REPORT"),
            ended("a1", "toolu_a1", handback=True), listed(),
            text("ROOT INTERIM"), result("ROOT INTERIM", turns=2), {"_pause": 0.5},
            {**result("API Error: placeholder"), "is_error": True},
        ]
        outcome, took = self.replay(events)
        self.assertEqual(self.notes.read_text(encoding="utf-8").splitlines(), [f"eof before {len(events) - 1}"])
        self.assertEqual(outcome.status, "failed")
        self.assertLess(took, 6.0)

    def test_stop_during_the_hold_ends_at_once(self) -> None:
        claude_runner.ANNOUNCED_GRACE_SECONDS = 20.0
        events = [
            *launch("a1", "toolu_a1", "SUB REPORT"),
            ended("a1", "toolu_a1", handback=True), listed(),
            text("ROOT INTERIM"), result("ROOT INTERIM", turns=2), {"_pause": 15.0},
            text("ROOT LATE"), result("ROOT LATE", turns=1),
        ]
        stopper = lambda _text: threading.Thread(target=self.runner.stop, args=("turn-1",)).start()
        outcome, took = self.replay(events, TurnCallbacks(on_progress=stopper))
        self.assertEqual(outcome.status, "interrupted")
        self.assertNotIn("ROOT LATE", outcome.final_text or "")
        self.assertLess(took, 6.0)


class AnnouncedWorkShapeTests(unittest.TestCase):

    def test_unknown_shapes_announce_nothing(self) -> None:
        odd = [None, 7, ["a"], {"k": "v"}, True]
        work = claude_runner.AnnouncedWork()
        background = {"a1"}
        for value in odd:
            for event in (
                {"type": "system", "subtype": "task_started", "task_id": value, "tool_use_id": value, "owned_by_subagent": True},
                {"type": "system", "subtype": "task_notification", "task_id": value, "handback": "send", "status": "completed"},
                {"type": "system", "subtype": "task_notification", "task_id": "a1", "handback": value, "status": "completed"},
                {"type": "user", "isReplay": True, "origin": {"kind": "peer", "senderTaskId": value, "from": value}},
                {"type": "user", "isReplay": True, "origin": value},
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "SendMessage", "id": value}]}},
                {"type": "user", "tool_use_result": value,
                 "message": {"content": [{"type": "tool_result", "tool_use_id": value}]}},
                {"type": "user", "tool_use_result": {"revivedAgentId": value, "success": True},
                 "message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_x"}]}},
                {"type": value, "subtype": value},
            ):
                work.consume(event, background)
                self.assertFalse(work.pending(), event)

    def test_the_known_shapes_do_announce(self) -> None:
        work = claude_runner.AnnouncedWork()
        work.consume({"type": "system", "subtype": "task_notification", "task_id": "a1", "handback": "send",
                      "status": "completed"}, {"a1"})
        self.assertTrue(work.pending())
        work.consume({"type": "user", "isReplay": True, "origin": {"kind": "peer", "senderTaskId": "a1"}}, set())
        self.assertFalse(work.pending())
        work.consume({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "SendMessage", "id": "toolu_s"}]}}, set())
        work.consume({"type": "user", "tool_use_result": {"revivedAgentId": "a0", "success": True},
                      "message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_s"}]}}, set())
        self.assertTrue(work.pending())
        work.consume({"type": "system", "subtype": "task_started", "task_id": "a0", "is_backgrounded": True}, set())
        self.assertFalse(work.pending())


if __name__ == "__main__":
    unittest.main()
