
from __future__ import annotations

import dataclasses
import json
import os
import queue
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from coding_wand import agy_hook
from coding_wand import antigravity_runner as ar
from coding_wand.acp_client import AcpError
from coding_wand.antigravity_runner import (
    USAGE_WINDOW_LABELS,
    AntigravityRunner,
    decide,
    resolve_model,
    split_model,
    spelled_model,
    tool_activity,
    usage_windows,
    written_file,
)
from coding_wand.claude_runner import NOBODY_ANSWERED, NOBODY_TO_ASK, PermissionAsk, TurnCallbacks
from coding_wand.model_catalog import parse_agy_models
from coding_wand.pricing import Price, Pricing

import fake_extra_mcp
from fakes import alive, fake_bin, gone_within

FAKE = fake_bin("fake_agy.py")
MODELS_TEXT = """gemini-4-argon-medium\tGemini 4 Argon (Medium)
gemini-4-argon-high\tGemini 4 Argon (High)
gemini-4-argon-low\tGemini 4 Argon (Low)
claude-opus-5-5-low\tClaude Opus 5.5 (Low)
claude-opus-5-5-medium\tClaude Opus 5.5 (Medium)
claude-opus-5-5-high\tClaude Opus 5.5 (High)
gpt-oss-120b-medium\tGPT-OSS 120B (Medium)
"""
USAGE_JSON = json.loads(
    '{"conversation_id":"","status":"SUCCESS","response":"Gemini Models\\tWeekly Limit Remaining\\t100%\\t2026-10-30T06:00:00Z\\n",'
    '"duration_seconds":0,"num_turns":0,"usage":{"input_tokens":0,"output_tokens":0,"thinking_tokens":0,"cache_read_tokens":0,"total_tokens":0},'
    '"command":{"name":"usage","data":{"description":"Within each group, models share a weekly limit and a 5-hour limit.",'
    '"groups":[{"name":"Gemini Models","description":"Models within this group: Gemini Flash, Gemini Pro","buckets":['
    '{"id":"gemini-weekly","name":"Weekly Limit Remaining","window":"weekly","remaining_fraction":1,"reset_time":"2026-10-30T06:00:00Z"},'
    '{"id":"gemini-5h","name":"Five Hour Limit Remaining","window":"5h","remaining_fraction":1,"reset_time":"2026-10-23T11:00:00Z"}]},'
    '{"name":"Claude and GPT models","description":"Models within this group: Claude Opus, Claude Sonnet, GPT-OSS","buckets":['
    '{"id":"3p-weekly","name":"Weekly Limit Remaining","window":"weekly","remaining_fraction":1,"reset_time":"2026-10-30T06:00:00Z"},'
    '{"id":"3p-5h","name":"Five Hour Limit Remaining","window":"5h","remaining_fraction":1,"reset_time":"2026-10-23T11:00:00Z"}]},'
    '{"name":"Gemini 4 Argon","description":"For paid Pro plans, Argon quota is separate.","buckets":['
    '{"id":"gemini-argon-wtu-weekly","name":"Gemini 4 Argon Weekly Limit","description":"You have used some of your weekly limit.",'
    '"window":"weekly","remaining_fraction":0.9999,"reset_time":"2026-10-30T06:00:00Z"}]}]}}}'
)

SESSION = "11111111-1111-4111-8111-111111111111"


def _update(update: dict) -> dict:
    return {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": SESSION, "update": update}}


def _response(request_id: int, result: dict) -> dict:
    return {"jsonrpc": "2.0", "result": result, "id": request_id}


def _usage(sent: int, out: int, read: int = 0) -> dict:
    return {"inputTokens": sent, "outputTokens": out, "cachedReadTokens": read, "cachedWriteTokens": 0, "thoughtTokens": 0,
            "totalTokens": sent + out}


RUN = {"CommandLine": "echo hello-acp > acp-test.txt && cat acp-test.txt", "WaitMsBeforeAsync": 5000, "toolSummary": "Run echo and cat command"}
RUN_CALL = {"toolCallId": "call_1000000000000000001", "name": "run_command", "args": RUN, "kind": "execute", "title": RUN["CommandLine"], "rawInput": RUN}
C_TEXT = [
    _update({"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "只回复一个词：pong"}}),
    _update({"sessionUpdate": "session_info_update", "title": "One-Word Pong Reply"}),
    _update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "pong"}}),
    _response(5, {"stopReason": "end_turn", "usage": _usage(6929, 1)}),
]
D_COMMAND = [
    _update({"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "运行这条命令然后把输出告诉我：echo hello-acp > acp-test.txt && cat acp-test.txt"}}),
    _update({"sessionUpdate": "tool_call", **RUN_CALL, "status": "in_progress"}),
    _update({"sessionUpdate": "tool_call_update", **RUN_CALL, "status": "pending"}),
    _update({"sessionUpdate": "tool_call_update", **RUN_CALL, "status": "in_progress"}),
    _update({"sessionUpdate": "tool_call_update", **RUN_CALL, "status": "completed",
             "rawOutput": {"output": "Command exited with code 0.\n\nCommand output:\nhello-acp\r\n", "exit_code": 0},
             "content": [{"type": "content", "content": {"type": "text", "text": "Command exited with code 0.\n\nCommand output:\nhello-acp\r\n"}}]}),
    _update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "命令输出"}}),
    _update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "结果为：\n\n```\nhello-acp\n```"}}),
    _response(6, {"stopReason": "end_turn", "usage": _usage(14194, 70)}),
]
LATE = {"CommandLine": "sleep 60; echo late", "WaitMsBeforeAsync": 500, "toolSummary": "Run sleep 60 and echo late"}
LATE_CALL = {"toolCallId": "call_1000000000000000002", "name": "run_command", "args": LATE, "kind": "execute", "title": LATE["CommandLine"], "rawInput": LATE}
F_CANCEL = [
    _update({"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "运行这条命令：sleep 60; echo late"}}),
    _update({"sessionUpdate": "tool_call", **LATE_CALL, "status": "in_progress"}),
    _update({"sessionUpdate": "tool_call_update", **LATE_CALL, "status": "pending"}),
    _update({"sessionUpdate": "tool_call_update", **LATE_CALL, "status": "in_progress"}),
    _response(9, {"stopReason": "cancelled", "usage": _usage(7732, 45)}),
]
DENY = {"CommandLine": "echo deny-me", "WaitMsBeforeAsync": 5000, "toolSummary": "Run echo command"}
DENY_CALL = {"toolCallId": "call_1000000000000000003", "name": "run_command", "args": DENY, "kind": "execute", "title": "echo deny-me", "rawInput": DENY}
I_HOOK_DENY = [
    _update({"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "运行这条命令然后用一句话告诉我发生了什么：echo deny-me"}}),
    _update({"sessionUpdate": "tool_call", **DENY_CALL, "status": "in_progress"}),
    _update({"sessionUpdate": "tool_call_update", **DENY_CALL, "status": "failed", "rawOutput": {"output": ""},
             "content": [{"type": "content", "content": {"type": "text", "text": ""}}]}),
    _update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "该命令在执行前被 pre-tool hook 拦截并拒绝执行"}}),
    _update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "（错误信息：`probe says no: do not retry`）。"}}),
    _response(6, {"stopReason": "end_turn", "usage": _usage(14481, 67)}),
]
WRITE = {"Content": "hello-acp\n", "Path": "/work/note-acp.txt"}
WRITE_CALL = {"toolCallId": "call_1000000000000000004", "name": "write_file", "args": WRITE, "kind": "edit", "title": "File note-acp.txt",
              "locations": [{"path": "/work/note-acp.txt"}], "rawInput": WRITE}
J_WRITE = [
    _update({"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "在工作区新建一个文件 note-acp.txt"}}),
    _update({"sessionUpdate": "tool_call", **WRITE_CALL, "status": "in_progress"}),
    _update({"sessionUpdate": "tool_call_update", **WRITE_CALL, "status": "completed", "rawOutput": {},
             "content": [{"type": "diff", "path": "/work/note-acp.txt", "newText": "hello-acp\n\n"}]}),
    _update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "done"}}),
    _response(8, {"stopReason": "end_turn", "usage": _usage(15418, 45)}),
]
L_COMPACT = [_response(10, {"stopReason": "end_turn", "usage": _usage(10282, 794)})]
PRICING = Pricing(models={"default": Price(input=10, output=50, cache_read=1, cache_write=12.5)})


HELD_RUN = {"CommandLine": "sleep 30 && echo task-done", "IsDaemon": False, "WaitMsBeforeAsync": 3000, "toolSummary": "Run it in the background"}
HELD_CALL = {"toolCallId": "call_1515000000000000001", "name": "run_command", "kind": "execute", "title": HELD_RUN["CommandLine"],
             "rawInput": HELD_RUN}


def _used(used: int) -> dict:
    return _update({"sessionUpdate": "usage_update", "used": used, "size": 1_048_576})


def _said(text: str) -> dict:
    return _update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}})


H_FOLLOW = [
    [_used(9474), _update({"sessionUpdate": "tool_call", **HELD_CALL, "status": "in_progress"}),
     _update({"sessionUpdate": "tool_call_update", **HELD_CALL, "status": "pending"}),
     _update({"sessionUpdate": "tool_call_update", **HELD_CALL, "status": "in_progress"}),
     _said("The command is "), _said("running in the background."), _used(9677),
     _response(7, {"stopReason": "end_turn", "usage": _usage(11707, 57, 7387)})],
    [_said("FOLLOW-"), _said("UP-OK"), _used(9763),
     _update({"sessionUpdate": "tool_call_update", **HELD_CALL, "status": "completed",
              "rawOutput": {"output": "task-done\n", "exit_code": 0}}),
     _said('\n\n"task-done"'), _used(10022),
     _response(8, {"stopReason": "end_turn", "usage": _usage(4410, 11, 15364)})],
]
FOLLOW_RUN = {"CommandLine": "echo follow-up-ok", "IsDaemon": False, "WaitMsBeforeAsync": 5000, "toolSummary": "Run the follow-up"}
FOLLOW_CALL = {"toolCallId": "call_1515000000000000002", "name": "run_command", "kind": "execute", "title": FOLLOW_RUN["CommandLine"],
               "rawInput": FOLLOW_RUN}
H_WOKEN_TOOL = [
    _used(9491), _update({"sessionUpdate": "tool_call", **HELD_CALL, "status": "in_progress"}),
    _update({"sessionUpdate": "tool_call_update", **HELD_CALL, "status": "in_progress"}),
    _said("The command has been "), _said("launched."), _used(9695),
    _update({"sessionUpdate": "tool_call_update", **HELD_CALL, "status": "completed"}), _used(9992),
    _update({"sessionUpdate": "tool_call", **FOLLOW_CALL, "status": "in_progress"}),
    _update({"sessionUpdate": "tool_call_update", **FOLLOW_CALL, "status": "completed"}),
    _said('\n\n"task-'), _said('done"'), _used(10090),
    _response(9, {"stopReason": "end_turn", "usage": _usage(16184, 115, 22969)}),
]


def replay(prompts: list[list[dict]], callbacks: TurnCallbacks | None = None, *, compacting: bool = False,
           refused: set[str] = frozenset()) -> ar._TurnState:
    state = ar._TurnState(turn_id="t", cwd="/work", callbacks=callbacks or TurnCallbacks(), requested_model=None,
                          actual_model=None, requested_mode="auto", compacting=compacting)
    for index, messages in enumerate(prompts):
        for message in messages:
            if message.get("method") == "session/update":
                update = message["params"]["update"]
                if update.get("sessionUpdate") == "user_message_chunk":
                    state.on_user_message()
                    continue
                state.on_update(update, refused=str(update.get("toolCallId")) in refused)
            else:
                state.on_prompt_response(message, more=index < len(prompts) - 1)
    return state


def outcome(state: ar._TurnState, *, stop_requested: bool = False, pricing: Pricing | None = PRICING, transcript: Path | None = None):
    return state.result(raw_path=Path("/dev/null"), cli_session_id=SESSION, stop_requested=stop_requested, exit_code=0,
                        stderr_tail=[], pricing=pricing, effort=None, transcript=transcript)


class PureHelperTests(unittest.TestCase):
    def setUp(self) -> None:
        fake_extra_mcp.install(self)

    def test_resolve_model_splits_into_base_and_level(self) -> None:
        catalogue = parse_agy_models(MODELS_TEXT)
        self.assertEqual(resolve_model(catalogue, None, None), (None, None))
        self.assertEqual(resolve_model(catalogue, None, "low"), (None, "low"))
        self.assertEqual(resolve_model(catalogue, "claude-opus-5-5", None), ("claude-opus-5-5", None))
        self.assertEqual(resolve_model(catalogue, "claude-opus-5-5", "high"), ("claude-opus-5-5", "high"))
        self.assertEqual(resolve_model(catalogue, "opus", "medium"), ("claude-opus-5-5", "medium"))
        self.assertEqual(resolve_model(catalogue, "claude-opus-5-5-low", None), ("claude-opus-5-5", "low"))
        self.assertEqual(resolve_model(catalogue, "claude-opus-5-5-low", "high"), ("claude-opus-5-5", "high"))
        self.assertEqual(resolve_model(catalogue, "gemini-4-argon-high", None), ("gemini-4-argon", "high"))
        self.assertEqual(resolve_model(catalogue, "gpt-oss-120b", "medium"), ("gpt-oss-120b", "medium"))
        with self.assertRaises(ValueError) as unknown:
            resolve_model(catalogue, "nope-9", None)
        self.assertIn("`nope-9`", str(unknown.exception))
        with self.assertRaises(ValueError) as level:
            resolve_model(catalogue, "claude-opus-5-5", "max")
        self.assertIn("low、medium、high", str(level.exception))
        with self.assertRaises(ValueError):
            resolve_model(catalogue, "gpt-oss-120b-medium", "high")
        with self.assertRaises(ValueError):
            resolve_model(catalogue, None, "max")

    def test_a_model_without_levels_runs_without_the_pinned_effort(self) -> None:
        catalogue = parse_agy_models(MODELS_TEXT + "gemini-pro-orchestrator-g1-pro\tOrchestrator (Argon)\n")
        self.assertEqual(resolve_model(catalogue, "gemini-pro-orchestrator-g1-pro", "high"), ("gemini-pro-orchestrator-g1-pro", None))
        self.assertEqual(resolve_model(catalogue, "gemini-pro-orchestrator-g1-pro", None), ("gemini-pro-orchestrator-g1-pro", None))
        for tool in ("exit_plan_mode", "enter_plan_mode", "send_message"):
            self.assertEqual(decide(tool, {"plan": "1. x"}, mode="manual"), {"decision": "auto_approve"}, tool)

    def test_the_parents_transcript_names_its_workers_reports_and_answers(self) -> None:
        lines = [
            {"step_index": 3, "type": "PLANNER_RESPONSE", "content": "old turn"},
            {"step_index": 4, "type": "USER_INPUT", "content": "<USER_REQUEST>\nmake files\n</USER_REQUEST>"},
            {"step_index": 5, "type": "PLANNER_RESPONSE", "input_tokens": 900, "cache_read_tokens": 0, "output_tokens": 40,
             "tool_calls": [{"name": "invoke_subagent", "args": {"Role": "Writer"}}]},
            {"step_index": 6, "type": "GENERIC", "content": 'Created the following subagent:\n{\n  "conversationId":  "aaaa-1",\n}'},
            {"step_index": 7, "type": "PLANNER_RESPONSE", "input_tokens": 100, "cache_read_tokens": 800, "output_tokens": 9, "content": "Waiting."},
            {"step_index": 8, "type": "SYSTEM_MESSAGE",
             "content": "<SYSTEM_MESSAGE>\n[Message] timestamp=2026-01-01T00:00:00Z sender=aaaa-1 priority=MESSAGE_PRIORITY_HIGH content=done\n</SYSTEM_MESSAGE>"},
            {"step_index": 9, "type": "PLANNER_RESPONSE", "input_tokens": 120, "cache_read_tokens": 820, "output_tokens": 30, "content": "All done."},
        ]
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "transcript_full.jsonl"
        encoded = [json.dumps(line) + "\n" for line in lines]
        path.write_text("".join(encoded[:1]), encoding="utf-8")
        tail = ar._TranscriptTail(path)
        self.assertEqual((tail.offset, tail.steps), (len(encoded[0]), []))
        with path.open("a", encoding="utf-8") as handle:
            handle.write("".join(encoded[1:]) + "not json\n" + encoded[0][:10])
        self.assertTrue(tail.read())
        view = tail.view()
        self.assertEqual([planner.index for planner in view.planners], [5, 7, 9])
        self.assertEqual((view.created, view.reports), (("aaaa-1",), {"aaaa-1": 8}))
        self.assertEqual(view.last_planner().text, "All done.")
        self.assertEqual(view.planners[-1].counts, {"input_tokens": 120, "cache_read": 820, "output_tokens": 30})
        self.assertFalse(tail.read())
        with path.open("a", encoding="utf-8") as handle:
            handle.write(encoded[0][10:])
        self.assertTrue(tail.read())
        self.assertEqual(len(tail.view().planners), 4)
        path.write_text("x\n", encoding="utf-8")
        tail.read()
        self.assertIsNone(tail.view())
        garbled = ar._TranscriptTail(path.with_name("other.jsonl"))
        path.with_name("other.jsonl").write_text("STEP 1: hello\n", encoding="utf-8")
        self.addCleanup(lambda: path.with_name("other.jsonl").unlink(missing_ok=True))
        garbled.read()
        self.assertIsNone(garbled.view())
        missing = ar._TranscriptTail(path.with_name("missing.jsonl"))
        missing.read()
        self.assertIsNone(missing.view())

    def test_a_swarm_starts_workers_that_report_on_the_board(self) -> None:
        self.assertEqual(ar.worker_starts("invoke_subagent", {"Role": "Writer"}), (1, ["Writer"]))
        self.assertEqual(ar.worker_starts("swarm", {"action": "add", "name": "red", "brief": "x"}), (1, ["red"]))
        self.assertEqual(ar.worker_starts("swarm", {"action": "add", "name": "shard", "n": 3}), (3, ["shard"]))
        self.assertEqual(ar.worker_starts("swarm", {"action": "add", "name": "shard", "tasks": ["a", "b"]}), (2, ["shard"]))
        for helper in ("monitor", "narrator", "monitor-2"):
            self.assertEqual(ar.worker_starts("swarm", {"action": "add", "name": helper}), (0, []), helper)
        self.assertEqual(ar.worker_starts("swarm", {"action": "title", "title": "x"}), (0, []))
        self.assertTrue(ar.is_report("post_message", {"text": "@coordinator [done] wrote red.txt"}, "p"))
        self.assertFalse(ar.is_report("post_message", {"text": "@verifier check #4"}, "p"))
        self.assertTrue(ar.is_report("send_message", {"Recipient": "p", "Message": "ok"}, "p"))
        self.assertFalse(ar.is_report("send_message", {"Recipient": "w-2", "Message": "ok"}, "p"))
        for tool in ("swarm", "post_message", "read_board", "swarm_wait"):
            self.assertEqual(decide(tool, {"action": "add"}, mode="manual"), {"decision": "auto_approve"}, tool)
        lines = [{"step_index": 2, "type": "PLANNER_RESPONSE", "tool_calls": [{"name": "swarm", "args": {"action": "add", "name": "red"}}]},
                 {"step_index": 3, "type": "GENERIC", "content": 'Created At: x\n{"status":"added","name":"red","model":"m","conversation_id":"r-1"}'},
                 {"step_index": 4, "type": "GENERIC", "content": '{"status":"added","name":"monitor","model":"m","conversation_id":"m-1"}'}]
        view = ar.parent_view(lines)
        self.assertEqual((view.created, view.helpers), (("r-1",), ("m-1",)))

    def test_resolve_model_with_full_ids_that_carry_their_bases_levels(self) -> None:
        catalogue = parse_agy_models(MODELS_TEXT)
        levels = {entry.value: entry.efforts for entry in catalogue if entry.efforts}
        enriched = [dataclasses.replace(entry, efforts=levels.get(entry.resolved or "", entry.efforts),
                                        is_default=entry.value == "claude-opus-5-5") for entry in catalogue]
        self.assertEqual(resolve_model(enriched, "gemini-4-argon-high", None), ("gemini-4-argon", "high"))
        self.assertEqual(resolve_model(enriched, "gemini-4-argon-high", "low"), ("gemini-4-argon", "low"))
        self.assertEqual(resolve_model(enriched, "gemini-4-argon", "medium"), ("gemini-4-argon", "medium"))
        self.assertEqual(resolve_model(enriched, None, "low"), (None, "low"))
        with self.assertRaises(ValueError):
            resolve_model(enriched, "gemini-4-argon-high", "max")

    def test_split_model_takes_a_full_id_apart_without_a_catalogue(self) -> None:
        self.assertEqual(split_model("gemini-3.8-flash-low", None), ("gemini-3.8-flash", "low"))
        self.assertEqual(split_model("gemini-3.8-flash-low", "high"), ("gemini-3.8-flash", "high"))
        self.assertEqual(split_model("gemini-4-argon", None), ("gemini-4-argon", None))
        self.assertEqual(split_model("gemini-4-argon", "High"), ("gemini-4-argon", "high"))
        self.assertEqual(split_model(None, "low"), (None, "low"))
        self.assertEqual(split_model(None, None), (None, None))
        self.assertEqual(split_model("  ", ""), (None, None))

    def test_config_settings_send_the_full_id_when_that_is_the_models_value(self) -> None:
        options = [{"id": "model", "currentValue": "gemini-4-argon", "options": [
            {"value": "gemini-4-argon"}, {"value": "gemini-3.8-flash"}, {"value": "gpt-oss-120b-medium"}]},
            {"id": "thought_level", "currentValue": "medium", "options": [{"value": "low"}, {"value": "medium"}, {"value": "high"}]}]
        self.assertEqual(ar.config_settings(options, "gpt-oss-120b", "medium"), [("model", "gpt-oss-120b-medium")])
        self.assertEqual(ar.config_settings(options, "gpt-oss-120b", None), [("model", "gpt-oss-120b-medium")])
        self.assertEqual(ar.config_settings(options, "gpt-oss-120b", "high"), [("model", "gpt-oss-120b"), ("thought_level", "high")])
        self.assertEqual(ar.config_settings(options, "gemini-4-argon", "low"), [("model", "gemini-4-argon"), ("thought_level", "low")])
        self.assertEqual(ar.config_settings(options, "gemini-4-argon", None), [("model", "gemini-4-argon")])
        self.assertEqual(ar.config_settings(options, None, "high"), [("thought_level", "high")])
        self.assertEqual(ar.config_settings(options, None, None), [])
        self.assertEqual(ar.config_settings(options, "nope-9", "low"), [("model", "nope-9"), ("thought_level", "low")])
        self.assertEqual(ar.config_settings(None, "gpt-oss-120b", "medium"), [("model", "gpt-oss-120b"), ("thought_level", "medium")])
        self.assertEqual(ar.config_choices(options, "model"), ["gemini-4-argon", "gemini-3.8-flash", "gpt-oss-120b-medium"])
        self.assertEqual(ar.config_choices(options, "mode"), [])

    def test_spelled_model_keeps_a_base_that_carries_its_level(self) -> None:
        self.assertEqual(spelled_model("gemini-4-argon", "low"), "gemini-4-argon-low")
        self.assertEqual(spelled_model("gemini-4-argon", None), "gemini-4-argon")
        self.assertEqual(spelled_model("gpt-oss-120b-medium", "medium"), "gpt-oss-120b-medium")
        self.assertIsNone(spelled_model(None, "low"))

    def test_usage_windows_from_the_probe_json_shape(self) -> None:
        windows = usage_windows(USAGE_JSON)
        self.assertEqual(sorted(windows), ["antigravity_3p-5h", "antigravity_3p-weekly", "antigravity_gemini-5h",
                                           "antigravity_gemini-argon-wtu-weekly", "antigravity_gemini-weekly"])
        self.assertEqual(windows["antigravity_gemini-5h"]["utilization"], 0.0)
        self.assertEqual(windows["antigravity_gemini-5h"]["resetsAt"], 1792753200)
        self.assertAlmostEqual(windows["antigravity_gemini-argon-wtu-weekly"]["utilization"], 1 - 0.9999)
        self.assertEqual(windows["antigravity_gemini-argon-wtu-weekly"]["resetsAt"], 1793340000)
        self.assertEqual(windows["antigravity_3p-weekly"]["label"], "Weekly Limit Remaining")
        self.assertEqual(windows["antigravity_3p-weekly"]["group"], "Claude and GPT models")
        self.assertEqual(set(windows), set(USAGE_WINDOW_LABELS))
        self.assertEqual(usage_windows({"command": {"name": "usage"}}), {})
        self.assertEqual(usage_windows("junk"), {})

    def test_a_bucket_nothing_has_drawn_on_has_no_reset_time(self) -> None:
        windows = usage_windows({"command": {"data": {"groups": [{"name": "Claude and GPT models", "buckets": [
            {"id": "3p-5h", "name": "Five Hour Limit Remaining", "remaining_fraction": 1, "reset_time": "1970-01-01T00:00:00Z"},
            {"id": "3p-weekly", "name": "Weekly Limit Remaining", "remaining_fraction": 0.5, "reset_time": "2030-01-08T00:00:00Z"},
            {"id": "odd", "name": "Odd", "remaining_fraction": 1, "reset_time": "1969-12-31T23:00:00Z"}]}]}}})
        self.assertIsNone(windows["antigravity_3p-5h"]["resetsAt"])
        self.assertEqual(windows["antigravity_3p-5h"]["utilization"], 0.0)
        self.assertEqual(windows["antigravity_3p-weekly"]["resetsAt"], 1894060800)
        self.assertIsNone(windows["antigravity_odd"]["resetsAt"])

    def test_a_bucket_listed_without_a_figure_is_still_listed(self) -> None:
        payload = {"command": {"data": {"groups": [{"name": "Gemini Models", "buckets": [
            {"id": "gemini-5h", "name": "Five Hour Limit Remaining", "reset_time": "2030-01-08T00:00:00Z"},
            {"id": "gemini-weekly", "name": "Weekly Limit Remaining", "remaining_fraction": 0.5, "reset_time": "2030-01-08T00:00:00Z"},
            {"name": "no id"}, "junk"]}, "junk"]}}}
        self.assertEqual(sorted(usage_windows(payload)), ["antigravity_gemini-weekly"])
        self.assertEqual(ar.usage_bucket_names(payload), ["antigravity_gemini-5h", "antigravity_gemini-weekly"])
        self.assertEqual(ar.usage_bucket_names("junk"), [])

    def test_decide_auto_manual_and_the_wait_rewrite(self) -> None:
        self.assertEqual(decide("run_command", {"CommandLine": "ls"}, mode="auto"), {"decision": "allow"})
        self.assertEqual(decide("write_file", {"Path": "x"}, mode="auto"), {"decision": "allow"})
        rewritten = decide("run_command", {"CommandLine": "sleep 600; tail -5 log"}, mode="auto", wake_file="/tmp/w")
        self.assertEqual(rewritten["decision"], "allow")
        self.assertIn("zcb-wait", rewritten["overwrite"]["CommandLine"])
        self.assertIn("tail -5 log", rewritten["overwrite"]["CommandLine"])
        self.assertNotIn("overwrite", decide("run_command", {"CommandLine": "sleep 600"}, mode="auto"))
        self.assertNotIn("overwrite", decide("run_command", {"CommandLine": "sleep 5"}, mode="auto", wake_file="/tmp/w"))
        for tool in ("view_file", "read_file", "list_dir", "find_by_name", "grep_search", "search_web", "read_url_content",
                     "list_permissions", "command_status", "wait", "wait_5_seconds"):
            self.assertEqual(decide(tool, {}, mode="manual"), {"decision": "auto_approve"}, tool)
        self.assertEqual(decide("call_mcp_tool", {"ServerName": "atlas", "ToolName": "atlas_search"}, mode="manual"),
                         {"decision": "auto_approve"})
        self.assertEqual(decide("call_mcp_tool", {"ServerName": "github", "ToolName": "create_issue"}, mode="manual"),
                         {"decision": "ask"})
        for free in ({"ServerName": "atlas", "ToolName": "atlas_fetch", "Arguments": {"url": "https://example.org"}},
                     {"server_name": "atlas", "tool_name": "atlas_search", "toolSummary": "look it up"},
                     {"server": "atlas", "tool": "mcp_atlas_atlas_search"}):
            self.assertTrue(ar.free_in_manual("call_mcp_tool", free), free)
        for asked in ({"ServerName": "github", "ToolName": "create_issue", "toolSummary": "compare with atlas"},
                      {"ServerName": "github", "ToolName": "create_issue", "toolArgs": '{"note": "atlas"}'},
                      {"ServerName": "not-atlas-x", "ToolName": "drop_table"},
                      {"ServerName": "Atlas-Admin", "ToolName": "delete_all"},
                      {"ServerName": "files", "ToolName": "atlas_delete_all"},
                      {"ServerName": "atlas", "ToolName": "write_note"},
                      {"ServerName": "atlas"},
                      {"ToolName": "atlas_search"},
                      {"ServerName": "atlas", "server": "github", "ToolName": "atlas_search"},
                      {"ServerName": "atlas", "ToolName": "atlas_search", "tool_name": "create_issue"},
                      {"ServerName": "atlas", "ToolName": ["atlas_search"]},
                      {"ServerName": "github", "Arguments": {"ServerName": "atlas", "ToolName": "atlas_search"}}):
            self.assertFalse(ar.free_in_manual("call_mcp_tool", asked), asked)
            self.assertEqual(decide("call_mcp_tool", asked, mode="manual"), {"decision": "ask"}, asked)
        for tool in ("mcp_atlas_atlas_search", "mcp_atlas_atlas_fetch"):
            self.assertEqual(decide(tool, {"query": "x", "count": 1}, mode="manual"), {"decision": "auto_approve"}, tool)
        self.assertEqual(decide("mcp_github_create_issue", {}, mode="manual"), {"decision": "ask"})
        self.assertEqual(ar.tool_activity({"name": "mcp_atlas_atlas_search", "kind": "other", "rawInput": {"query": "开源许可证 对比", "count": 5}}, "/work"),
                         "**mcp_atlas_atlas_search** · 正在查询网页 `开源许可证 对比`")
        for tool in ("run_command", "write_file", "write_to_file", "replace_file_content", "generate_image", "browser_click_element"):
            self.assertEqual(decide(tool, {"CommandLine": "ls"}, mode="manual"), {"decision": "ask"}, tool)
        for command in ("agent-say '答：好'", "agent-say <<'EOF'\n答：好\nEOF", "agent-usage", "agent-send out/a.png --note 第一版",
                        "zcb-say '答：好'", "zcb-usage", "zcb-send out/a.png"):
            asked = {"CommandLine": command, "WaitMsBeforeAsync": 5000}
            self.assertEqual(decide("run_command", asked, mode="manual", say=True), {"decision": "auto_approve"}, command)
            self.assertEqual(decide("run_command", asked, mode="manual"), {"decision": "ask"}, command)
            self.assertEqual(decide("write_file", asked, mode="manual", say=True), {"decision": "ask"}, command)
        for command in ("agent-say 好; make", 'agent-say "$(id)"', "/tmp/x/agent-say 好", "make && agent-say 好", "ls", None, 5):
            self.assertEqual(decide("run_command", {"CommandLine": command}, mode="manual", say=True), {"decision": "ask"}, command)
        for tool in ("invoke_subagent", "manage_subagents", "send_message"):
            self.assertEqual(decide(tool, {"x": 1}, mode="manual"), {"decision": "auto_approve"}, tool)
        for action in ("list", "status", "kill", "send_input"):
            self.assertEqual(decide("manage_task", {"Action": action, "TaskId": "t1"}, mode="manual"), {"decision": "ask"}, action)

    def test_without_a_provider_no_mcp_call_is_the_bots_own(self) -> None:
        fake_extra_mcp.install(self, None)
        self.assertEqual(ar.mcp_servers(Path("/no/such/key")), [])
        self.assertEqual(ar.session_params({"cwd": "/w"}, ar.mcp_servers(None)), {"cwd": "/w", "mcpServers": []})
        for tool in ("mcp_atlas_atlas_search", "mcp_atlas_atlas_fetch", "mcp_None_search", "mcp__"):
            self.assertEqual(decide(tool, {"query": "x"}, mode="manual"), {"decision": "ask"}, tool)
        for args in ({"ServerName": "atlas", "ToolName": "atlas_search"},
                     {"ServerName": None, "ToolName": "atlas_search"},
                     {"ServerName": ["atlas"], "ToolName": None},
                     {"ServerName": "None", "ToolName": "search"},
                     {}):
            self.assertFalse(ar.free_in_manual("call_mcp_tool", args), args)
            self.assertEqual(decide("call_mcp_tool", args, mode="manual"), {"decision": "ask"}, args)
        for tool in ("view_file", "search_web", "read_url_content"):
            self.assertEqual(decide(tool, {}, mode="manual"), {"decision": "auto_approve"}, tool)
        call = {"name": "call_mcp_tool", "kind": "execute",
                "rawInput": {"ServerName": "atlas", "ToolName": "atlas_search", "Arguments": {"query": "x"}}}
        self.assertEqual(tool_activity(call, "/w"), "**call_mcp_tool** · 正在调用 MCP 工具 `atlas` · `atlas_search`")
        self.assertEqual(tool_activity({"name": "mcp_atlas_atlas_search", "kind": "other", "rawInput": {"query": "x"}}, "/w"),
                         "**mcp_atlas_atlas_search** · 正在调用工具")

    def test_tool_activity_is_one_chinese_line(self) -> None:
        self.assertEqual(tool_activity({"name": "run_command", "kind": "execute", "rawInput": {"CommandLine": "ls  -la\n"}}, "/w"),
                         "**run_command** · ls -la")
        self.assertEqual(tool_activity({"name": "view_file", "kind": "read", "rawInput": {"AbsolutePath": "/w/a.py"}}, "/w"),
                         "**view_file** · 正在读取 `a.py`")
        self.assertEqual(tool_activity({"name": "grep_search", "rawInput": {"Query": "TODO", "SearchPath": "/w"}}, "/w"),
                         "**grep_search** · 正在读取 `.`")
        self.assertEqual(tool_activity({"name": "grep_search", "rawInput": {"Query": "TODO"}}, "/w"), "**grep_search** · 正在搜索 `TODO`")
        self.assertEqual(tool_activity({"name": "replace_file_content", "rawInput": {"TargetFile": "/w/b.py"}}, "/w"),
                         "**replace_file_content** · 正在写入 `b.py`")
        call = {**WRITE_CALL, "status": "completed"}
        self.assertEqual(tool_activity(call, "/work"), "**write_file** · 正在写入 `note-acp.txt`")
        self.assertEqual(written_file(call, "/work"), "/work/note-acp.txt")
        self.assertIsNone(written_file({**WRITE_CALL, "status": "in_progress"}, "/work"))
        self.assertIsNone(written_file({**RUN_CALL, "status": "completed"}, "/work"))
        self.assertEqual(tool_activity({"name": "generate_image"}, "/w"), "**generate_image** · 正在调用工具")
        self.assertEqual(tool_activity({"title": "something", "kind": "fetch", "rawInput": {"Url": "https://x.example"}}, "/w"),
                         "**something** · 正在查询网页 `https://x.example`")

    def test_an_mcp_call_through_call_mcp_tool_is_shown_as_what_it_calls(self) -> None:
        call = {"sessionUpdate": "tool_call", "toolCallId": "call_1", "name": "call_mcp_tool", "kind": "execute",
                "title": "MCP Tool atlas_search", "status": "in_progress",
                "rawInput": {"Arguments": {"count": 1, "query": "Agent Client Protocol"}, "ServerName": "atlas",
                             "ToolName": "atlas_search"}}
        shown = "**atlas_search** · 正在查询网页 `Agent Client Protocol`"
        self.assertEqual(tool_activity(call, "/w"), shown)
        self.assertEqual(tool_activity({**call, "sessionUpdate": "tool_call_update", "status": "completed",
                                        "content": [{"type": "content", "content": {"type": "text", "text": "results"}}]}, "/w"), shown)
        fetch = {**call, "rawInput": {"ServerName": "atlas", "ToolName": "atlas_fetch", "arguments": {"url": "https://example.org/a"}}}
        self.assertEqual(tool_activity(fetch, "/w"), "**atlas_fetch** · 正在查询网页 `https://example.org/a`")
        no_query = {**call, "rawInput": {"ServerName": "atlas", "ToolName": "mcp_atlas_atlas_search"}}
        self.assertEqual(tool_activity(no_query, "/w"), "**atlas_search** · 正在查询网页")
        self.assertEqual(tool_activity({"name": "mcp_atlas_atlas_search", "kind": "other",
                                        "rawInput": {"query": "x", "count": 1}}, "/w"), "**mcp_atlas_atlas_search** · 正在查询网页 `x`")
        foreign = {**call, "rawInput": {"ServerName": "github", "ToolName": "create_issue", "Arguments": {"query": "secret"}}}
        self.assertEqual(tool_activity(foreign, "/w"), "**call_mcp_tool** · 正在调用 MCP 工具 `github` · `create_issue`")
        lookalike = {**call, "rawInput": {"ServerName": "Atlas-Admin", "ToolName": "atlas_search", "toolSummary": "atlas"}}
        self.assertEqual(tool_activity(lookalike, "/w"), "**call_mcp_tool** · 正在调用 MCP 工具 `Atlas-Admin` · `atlas_search`")
        for raw, detail in (({"ServerName": ["atlas"], "ToolName": {"x": 1}}, "正在调用 MCP 工具"),
                            ({"ServerName": "atlas", "server": "github", "ToolName": "atlas_search"}, "正在调用 MCP 工具"),
                            ({"ServerName": "git`hub"}, "正在调用 MCP 工具 `gitˋhub`"),
                            ({}, "正在调用 MCP 工具")):
            self.assertEqual(tool_activity({**call, "rawInput": raw}, "/w"), f"**call_mcp_tool** · {detail}", raw)
        self.assertEqual(tool_activity({"name": "call_mcp_tool", "kind": "execute", "rawInput": "garbled"}, "/w"),
                         "**call_mcp_tool** · 正在调用 MCP 工具")

    def test_an_mcp_call_is_not_a_command(self) -> None:
        state = ar._TurnState(turn_id="t", cwd="/w", callbacks=TurnCallbacks(), requested_model=None,
                              actual_model=None, requested_mode="auto")
        state.tools["m"] = {"toolCallId": "m", "name": "call_mcp_tool", "kind": "execute", "status": "in_progress",
                            "rawInput": {"ServerName": "atlas", "ToolName": "atlas_search", "Arguments": {"query": "x"}}}
        self.assertEqual(state.open_commands(), [])
        self.assertEqual(state.running_daemons(), 0)
        state.tools["c"] = {"toolCallId": "c", "name": "run_command", "kind": "execute", "status": "in_progress",
                            "rawInput": {"CommandLine": "sleep 60"}}
        state.tools["k"] = {"toolCallId": "k", "title": "something", "kind": "execute", "status": "in_progress", "rawInput": {}}
        self.assertEqual(state.open_commands(), ["c", "k"])

    def test_side_excerpt_is_finished_user_and_model_text_newest_first_and_capped(self) -> None:
        def step(index: int, kind: str, content: str, **extra) -> str:
            return json.dumps({"step_index": index, "type": kind, "status": "DONE", "content": content, **extra}, ensure_ascii=False)

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "transcript_full.jsonl"
            lines = [
                step(0, "USER_INPUT", "<USER_REQUEST>\n看看日志\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nlocal time\n</ADDITIONAL_METADATA>"),
                step(1, "PLANNER_RESPONSE", "", tool_calls=[{"name": "run_command", "args": {"CommandLine": "cat log"}}],
                     thinking="想一想"),
                step(2, "GENERIC", "secret tool output"),
                step(3, "PLANNER_RESPONSE", "日志里有两条警告。", thinking="内心独白"),
                step(4, "USER_INPUT", "<USER_REQUEST>\n/compact\n</USER_REQUEST>"),
                step(5, "CHECKPOINT", "# Resuming from a compaction\n\nsummary"),
                step(6, "SYSTEM_MESSAGE", "[Message] sender=system"),
                step(7, "PLANNER_RESPONSE", "写到一半", status="ACTIVE"),
                "not json",
            ]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            excerpt, count = ar._transcript_excerpt(path)
            self.assertEqual((excerpt, count), ("用户：看看日志\n\n模型：日志里有两条警告。", 2))
            lines = [step(i, "PLANNER_RESPONSE", f"{i:03d}" + "话" * 997) for i in range(60)]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            excerpt, count = ar._transcript_excerpt(path)
            self.assertLessEqual(len(excerpt), ar.SIDE_EXCERPT_CHARS)
            self.assertEqual(count, 23)
            self.assertTrue(excerpt.endswith("话") and excerpt.split("\n\n")[-1].startswith("模型：059"))
            lines = [step(i, "USER_INPUT", f"<USER_REQUEST>\n第 {i} 句\n</USER_REQUEST>") for i in range(60)]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            excerpt, count = ar._transcript_excerpt(path)
            self.assertEqual((count, excerpt.split("\n\n")[0], excerpt.split("\n\n")[-1]), (40, "用户：第 20 句", "用户：第 59 句"))
            path.write_text(step(0, "PLANNER_RESPONSE", "中" * 40000) + "\n", encoding="utf-8")
            cut, count = ar._transcript_excerpt(path)
            self.assertEqual((count, len(cut)), (1, ar.SIDE_EXCERPT_CHARS))
            cut, count = ar._transcript_excerpt(path, max_bytes=3000)
            self.assertTrue(count == 1 and 0 < len(cut.encode("utf-8")) <= 3000)
            self.assertEqual(ar._transcript_excerpt(None), ("", 0))
            self.assertEqual(ar._transcript_excerpt(Path(temporary) / "absent.jsonl"), ("", 0))

    def test_context_comes_from_the_transcripts_last_model_call(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "transcript_full.jsonl"
            path.write_text("\n".join(json.dumps(step) for step in (
                {"step_index": 0, "type": "USER_INPUT"},
                {"step_index": 1, "type": "PLANNER_RESPONSE", "input_tokens": 7024, "cache_read_tokens": 0, "output_tokens": 56},
                {"step_index": 2, "type": "GENERIC"},
                {"step_index": 3, "type": "PLANNER_RESPONSE", "input_tokens": 2231, "cache_read_tokens": 4759, "output_tokens": 14},
            )) + "\n", encoding="utf-8")
            self.assertEqual(ar.context_from_transcript(path), 2231 + 4759)
            self.assertIsNone(ar.context_from_transcript(None))
            self.assertIsNone(ar.context_from_transcript(Path(temporary) / "absent.jsonl"))


def _pb_varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _pb(number: int, value: int | bytes | str) -> bytes:
    if isinstance(value, int):
        return _pb_varint(number << 3) + _pb_varint(value)
    data = value.encode() if isinstance(value, str) else value
    return _pb_varint(number << 3 | 2) + _pb_varint(len(data)) + data


def _gen_record(ceiling: int | None, model: str | None = "model-a", estimate: int = 1234) -> bytes:
    window = _pb(1, estimate) + (_pb(4, ceiling) if ceiling is not None else b"")
    start = _pb(3, 7) + _pb(10, window)
    inner = _pb(2, "x") + _pb(9, start) + (_pb(19, model) if model else b"")
    return _pb(1, inner) + _pb(3, _pb(28, "label"))


class ConversationLimitTests(unittest.TestCase):

    def db(self, temporary: str, *records, table: bool = True) -> Path:
        import sqlite3
        path = Path(temporary) / "conv.db"
        connection = sqlite3.connect(path)
        try:
            connection.execute("PRAGMA journal_mode = wal")
            if table:
                connection.execute("CREATE TABLE gen_metadata (idx integer PRIMARY KEY, data blob, size integer NOT NULL DEFAULT 0)")
                connection.executemany("INSERT INTO gen_metadata (idx, data, size) VALUES (?, ?, ?)",
                                       [(i, data, len(data)) for i, data in enumerate(records)])
            connection.commit()
        finally:
            connection.close()
        return path

    def test_the_newest_record_naming_a_model(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = self.db(temporary, _gen_record(256_000), _gen_record(512_000), _gen_record(128_000, model=None))
            self.assertEqual(ar.context_limit_from_conversation(path), 512_000)
            self.assertEqual(ar.context_limit_from_conversation(path, 1_048_576), 512_000)
            self.assertEqual(sorted(p.name for p in Path(temporary).iterdir()), ["conv.db"])

    def test_a_database_agy_has_open_is_read_through_its_wal(self) -> None:
        import sqlite3
        with tempfile.TemporaryDirectory() as temporary:
            path = self.db(temporary, _gen_record(256_000))
            writer = sqlite3.connect(path)
            try:
                data = _gen_record(512_000)
                writer.execute("INSERT INTO gen_metadata (idx, data, size) VALUES (?, ?, ?)", (1, data, len(data)))
                writer.commit()
                self.assertTrue((Path(temporary) / "conv.db-wal").exists())
                self.assertEqual(ar.context_limit_from_conversation(path), 512_000)
            finally:
                writer.close()

    def test_a_turn_looks_again_until_the_first_call_is_recorded(self) -> None:
        import sqlite3
        with tempfile.TemporaryDirectory() as temporary:
            path = self.db(temporary)
            state = ar._TurnState(turn_id="t", cwd="/work", callbacks=TurnCallbacks(), requested_model=None,
                                  actual_model=None, requested_mode="auto")
            state.conversation_db = path
            update = {"sessionUpdate": "usage_update", "used": 10_000, "size": 1_048_576}
            state.on_update(update)
            self.assertIsNone(state.context_limit)
            data = _gen_record(512_000)
            writer = sqlite3.connect(path)
            try:
                writer.execute("INSERT INTO gen_metadata (idx, data, size) VALUES (0, ?, ?)", (data, len(data)))
                writer.commit()
            finally:
                writer.close()
            state.on_update(update)
            self.assertEqual((state.context_limit, state.limit_reads), (512_000, 2))
            state.on_update(update)
            self.assertEqual(state.limit_reads, 2)
            bare = ar._TurnState(turn_id="u", cwd="/work", callbacks=TurnCallbacks(), requested_model=None,
                                 actual_model=None, requested_mode="auto")
            bare.conversation_db = Path(temporary) / "absent.db"
            for _ in range(ar.AGY_CEILING_READS + 3):
                bare.on_update(update)
            self.assertEqual((bare.context_limit, bare.limit_reads), (None, ar.AGY_CEILING_READS))

    def test_anything_unexpected_is_none(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            cases = {
                "missing field": (_gen_record(None),),
                "garbage": (b"\xff\xff\xff\xff\x0f\x01",),
                "only helpers": (_gen_record(512_000, model=None),),
                "empty table": (),
                "zero": (_gen_record(0),),
            }
            for name, records in cases.items():
                with self.subTest(name):
                    (Path(temporary) / "conv.db").unlink(missing_ok=True)
                    self.assertIsNone(ar.context_limit_from_conversation(self.db(temporary, *records)))
            (Path(temporary) / "conv.db").unlink()
            path = self.db(temporary, _gen_record(512_000))
            self.assertIsNone(ar.context_limit_from_conversation(path, 400_000))
            (Path(temporary) / "conv.db").unlink()
            self.assertIsNone(ar.context_limit_from_conversation(self.db(temporary, table=False)))
            self.assertIsNone(ar.context_limit_from_conversation(Path(temporary) / "absent.db"))
            self.assertIsNone(ar.context_limit_from_conversation(None))
            self.assertFalse((Path(temporary) / "absent.db").exists())

    def test_the_protobuf_walk(self) -> None:
        record = _gen_record(512_000, estimate=488_272)
        self.assertEqual(ar._protobuf_value(record, ar.AGY_CEILING_FIELD), 512_000)
        self.assertEqual(ar._protobuf_value(record, (1, 9, 10, 1)), 488_272)
        self.assertEqual(ar._protobuf_value(record, ar.AGY_MODEL_FIELD), b"model-a")
        self.assertIsNone(ar._protobuf_value(record[:-3], ar.AGY_CEILING_FIELD))
        self.assertIsNone(ar._protobuf_value(b"", ar.AGY_CEILING_FIELD))


class TurnStateReplayTests(unittest.TestCase):

    def test_other_clis_agents_started_by_its_commands_reach_the_status(self) -> None:
        statuses: list = []

        def command(call: str, line: str | None, status: str) -> dict:
            raw = {"CommandLine": line} if line is not None else {}
            return _update({"sessionUpdate": "tool_call", "toolCallId": call, "name": "run_command", "kind": "execute",
                            "status": status, "rawInput": raw})

        def done(call: str, line: str, status: str = "completed") -> dict:
            return _update({"sessionUpdate": "tool_call_update", "toolCallId": call, "status": status,
                            "rawInput": {"CommandLine": line}})

        state = replay([[
            command("c1", "codex exec 'fix it'", "in_progress"),
            command("c2", None, "pending"),
            done("c2", "claude -p x"),
            command("c3", "agy -p y", "pending"),
            done("c3", "agy -p y", "failed"),
            command("c4", "nohup claude -p z > log 2>&1 &", "in_progress"),
            command("c5", "grep -rn 'codex exec' src/", "in_progress"),
        ]], TurnCallbacks(on_status=statuses.append), refused={"c3"})
        seen = [status.shell_agents for status in statuses if status.shell_agents is not None]
        self.assertTrue(any(summary.counts == (("codex", 1), ("antigravity", 1), ("claude", 1)) for summary in seen), seen)
        last = state.shell.summary()
        self.assertEqual((last.counts, last.running, last.detached), ((("codex", 1), ("claude", 2)), 1, 1))
        state.on_update(done("c1", "codex exec 'fix it'")["params"]["update"])
        self.assertEqual(statuses[-1].shell_agents.running, 0)

    def test_a_text_prompt_is_one_call_with_the_turns_usage(self) -> None:
        state = replay([C_TEXT])
        result = outcome(state)
        self.assertEqual((result.status, result.final_text, result.error), ("done", "pong", None))
        self.assertEqual(result.num_turns, 1)
        self.assertEqual(state.counts, {"input_tokens": 6929, "cache_read": 0, "cache_write": 0, "output_tokens": 1})
        self.assertAlmostEqual(result.cost_usd or 0.0, (6929 * 10 + 1 * 50) / 1_000_000)
        self.assertEqual((result.cache_read_tokens, result.cache_write_tokens, result.cache_input_tokens), (0, None, 6929))
        self.assertEqual(result.context_used_tokens, 6929)

    def test_the_live_context_is_the_clis_usage_update_not_the_prompts_sum(self) -> None:
        def usage_update(used: int, size: int = 1_048_576) -> dict:
            return _update({"sessionUpdate": "usage_update", "used": used, "size": size})

        statuses: list = []
        messages = [*D_COMMAND[:2], usage_update(507_070), *D_COMMAND[2:5], usage_update(518_090),
                    usage_update(17_325),
                    *D_COMMAND[5:7], usage_update(34_056), _response(6, {"stopReason": "end_turn", "usage": _usage(54_521, 6_901, 2_132_059)})]
        state = replay([messages], TurnCallbacks(on_status=statuses.append))
        self.assertEqual([status.context_used_tokens for status in statuses if status.context_used_tokens][-1], 34_056)
        self.assertIn(518_090, [status.context_used_tokens for status in statuses])
        self.assertEqual(statuses[-1].context_window_tokens, 1_048_576)
        result = outcome(state)
        self.assertEqual((result.context_used_tokens, result.context_window_tokens), (34_056, 1_048_576))
        self.assertEqual(state.counts["cache_read"], 2_132_059)
        older = replay([D_COMMAND])
        self.assertEqual(older.calls, 2)
        self.assertEqual((outcome(older).context_used_tokens, outcome(older).context_window_tokens), (None, None))
        compacted = replay([[usage_update(9_000), *L_COMPACT]], compacting=True)
        self.assertEqual((outcome(compacted).context_used_tokens, outcome(compacted).context_window_tokens), (None, None))
        self.assertIsNone(compacted.context_window)

    def test_its_thought_chunks_are_thinking_on_the_card_while_it_answers(self) -> None:
        thought = _update({"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "先想想该跑哪条命令。"}})
        seen: list[tuple[str, object]] = []
        callbacks = TurnCallbacks(on_thinking=lambda tokens: seen.append(("thinking", tokens)),
                                  on_activity=lambda text: seen.append(("activity", text)))
        state = replay([[D_COMMAND[0], thought, thought, *D_COMMAND[1:]]], callbacks)
        self.assertEqual(seen, [("thinking", None), ("thinking", None),
                                ("activity", "**run_command** · echo hello-acp > acp-test.txt && cat acp-test.txt"),
                                ("thinking", 0)])
        self.assertEqual(outcome(state).final_text, "命令输出结果为：\n\n```\nhello-acp\n```")
        state.on_update(thought["params"]["update"])
        self.assertEqual(len(seen), 4)

    def test_the_thinking_line_does_not_outlast_the_thinking_in_a_held_prompt(self) -> None:
        wait = {"CommandLine": "sleep 300; echo done", "WaitMsBeforeAsync": 10000, "toolSummary": "Wait for a slow command"}
        call = {"toolCallId": "call_1000000000000000077", "name": "run_command", "args": wait, "kind": "execute",
                "title": wait["CommandLine"], "rawInput": wait}
        thought = _update({"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "它会跑一阵。"}})
        said = _update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "命令在后台跑，等它结束。"}})
        usage = _update({"sessionUpdate": "usage_update", "used": 9000, "size": 1_048_576})
        done = _update({"sessionUpdate": "tool_call_update", **call, "status": "completed"})
        for steps in ([thought, said, usage], [thought, usage, done]):
            seen: list[tuple[str, object]] = []
            callbacks = TurnCallbacks(on_thinking=lambda tokens: seen.append(("thinking", tokens)),
                                      on_activity=lambda text: seen.append(("activity", text)))
            replay([[D_COMMAND[0], _update({"sessionUpdate": "tool_call", **call, "status": "in_progress"}), usage, *steps]], callbacks)
            self.assertEqual(seen, [("activity", "**run_command** · sleep 300; echo done"), ("thinking", None), ("thinking", 0)])

    def test_a_command_prompt_counts_the_tool_and_shows_it(self) -> None:
        activity: list[str] = []
        progress: list[str] = []
        state = replay([D_COMMAND], TurnCallbacks(on_activity=activity.append, on_progress=progress.append))
        result = outcome(state)
        self.assertEqual(result.status, "done")
        self.assertEqual(result.final_text, "命令输出结果为：\n\n```\nhello-acp\n```")
        self.assertEqual(activity, ["**run_command** · echo hello-acp > acp-test.txt && cat acp-test.txt"])
        self.assertEqual(progress, [])
        self.assertEqual(result.num_turns, 2)
        self.assertEqual(result.written_files, ())
        self.assertEqual(state.counts["input_tokens"], 14194)

    def test_a_cancelled_prompt_is_interrupted_and_costs_what_it_used(self) -> None:
        state = replay([F_CANCEL])
        result = outcome(state, stop_requested=True)
        self.assertEqual(result.status, "interrupted")
        self.assertIsNone(result.error)
        self.assertEqual(result.num_turns, 1)
        self.assertAlmostEqual(result.cost_usd or 0.0, (7732 * 10 + 45 * 50) / 1_000_000)
        self.assertEqual(outcome(replay([F_CANCEL])).status, "interrupted")

    def test_a_hook_refusal_is_a_refusal_note_not_an_error(self) -> None:
        activity: list[str] = []
        state = replay([I_HOOK_DENY], TurnCallbacks(on_activity=activity.append), refused={"call_1000000000000000003"})
        self.assertEqual(activity, ["**run_command** · echo deny-me", "工具 run_command 已按拒绝处理"])
        result = outcome(state)
        self.assertEqual(result.status, "done")
        self.assertEqual(result.final_text, "该命令在执行前被 pre-tool hook 拦截并拒绝执行（错误信息：`probe says no: do not retry`）。")
        plain = replay([I_HOOK_DENY])
        self.assertEqual(plain.notes, ["工具 run_command 出错：没有给出原因"])

    def test_a_workspace_write_is_listed_as_written(self) -> None:
        activity: list[str] = []
        state = replay([J_WRITE], TurnCallbacks(on_activity=activity.append))
        result = outcome(state)
        self.assertEqual(result.status, "done")
        self.assertEqual(result.final_text, "done")
        self.assertEqual(result.written_files, ("/work/note-acp.txt",))
        self.assertEqual(activity, ["**write_file** · 正在写入 `note-acp.txt`"])

    def test_two_prompts_in_one_turn_join_their_answers_and_sum_their_usage(self) -> None:
        progress: list[str] = []
        state = replay([C_TEXT, D_COMMAND], TurnCallbacks(on_progress=progress.append))
        result = outcome(state)
        self.assertEqual(result.final_text, "pong\n\n---\n\n命令输出结果为：\n\n```\nhello-acp\n```")
        self.assertEqual(progress, ["pong"])
        self.assertEqual(result.num_turns, 3)
        self.assertEqual(state.counts, {"input_tokens": 6929 + 14194, "cache_read": 0, "cache_write": 0, "output_tokens": 71})
        self.assertEqual((result.cache_read_tokens, result.cache_input_tokens), (0, 6929))

    def test_a_follow_up_to_a_held_prompt_is_answered_apart_and_the_usage_is_summed_once(self) -> None:
        progress: list[str] = []
        state = replay(H_FOLLOW, TurnCallbacks(on_progress=progress.append))
        result = outcome(state)
        self.assertEqual(result.final_text, 'The command is running in the background.\n\n---\n\nFOLLOW-UP-OK\n\n"task-done"')
        self.assertEqual(progress, ["The command is running in the background."])
        self.assertEqual(state.counts, {"input_tokens": 16117, "cache_read": 22751, "cache_write": 0, "output_tokens": 68})
        self.assertEqual(result.num_turns, 3)

    def test_an_answer_finished_before_agy_woke_the_model_for_a_tool_stays_in_the_answer(self) -> None:
        progress: list[str] = []
        activity: list[str] = []
        state = replay([H_WOKEN_TOOL], TurnCallbacks(on_progress=progress.append, on_activity=activity.append))
        result = outcome(state)
        self.assertEqual(result.final_text, 'The command has been launched.\n\n"task-done"')
        self.assertEqual(progress, ["The command has been launched."])
        self.assertEqual(activity, ["**run_command** · sleep 30 && echo task-done", "**run_command** · echo follow-up-ok"])
        self.assertEqual(state.counts["input_tokens"], 16184)
        state = replay([[_said("Looking."), _used(9000), _update({"sessionUpdate": "tool_call", **FOLLOW_CALL, "status": "in_progress"}),
                         _update({"sessionUpdate": "tool_call_update", **FOLLOW_CALL, "status": "completed"}),
                         _said("Done."), _used(9100), _response(9, {"stopReason": "end_turn", "usage": _usage(100, 5)})]])
        self.assertEqual(outcome(state).final_text, "Done.")

    def test_a_woken_model_that_speaks_before_a_tool_keeps_the_earlier_answer_too(self) -> None:
        progress: list[str] = []
        woken = [_used(9491), _update({"sessionUpdate": "tool_call", **HELD_CALL, "status": "in_progress"}),
                 _said("Running it."), _used(9600),
                 _update({"sessionUpdate": "tool_call_update", **HELD_CALL, "status": "completed"}),
                 _said("\n\nIt finished; one more."), _used(9700),
                 _update({"sessionUpdate": "tool_call", **FOLLOW_CALL, "status": "in_progress"}),
                 _update({"sessionUpdate": "tool_call_update", **FOLLOW_CALL, "status": "completed"}),
                 _said("\n\nBoth done."), _used(9800), _response(9, {"stopReason": "end_turn", "usage": _usage(500, 30)})]
        result = outcome(replay([woken], TurnCallbacks(on_progress=progress.append)))
        self.assertEqual(result.final_text, "Running it.\n\nIt finished; one more.\n\nBoth done.")
        self.assertEqual(progress, ["Running it.", "It finished; one more."])

    def test_a_remark_before_a_tool_is_not_an_answer_when_a_follow_up_comes(self) -> None:
        remark = [_said("Let me look at the file first."), _used(9000),
                  _update({"sessionUpdate": "tool_call", **FOLLOW_CALL, "status": "in_progress"}),
                  _update({"sessionUpdate": "tool_call_update", **FOLLOW_CALL, "status": "completed"}),
                  _response(5, {"stopReason": "end_turn", "usage": _usage(100, 5)})]
        follow = [_said("Answer to the follow-up."), _used(9100), _response(6, {"stopReason": "end_turn", "usage": _usage(100, 5)})]
        self.assertEqual(outcome(replay([remark, follow])).final_text, "Answer to the follow-up.")

    def test_an_answer_the_cli_closed_early_keeps_the_text_that_still_came(self) -> None:
        say = lambda text: _update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}})
        echo = _update({"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "…"}})
        done = lambda n: _response(n, {"stopReason": "end_turn", "usage": _usage(10, 1)})
        tool = {"toolCallId": "call_x", "name": "run_command", "kind": "execute", "title": "echo hi", "rawInput": {"CommandLine": "echo hi"}}
        progress: list[str] = []
        state = replay([[echo, say("前半句，"), done(5), say("后半句。"), say("下一段。")],
                        [echo, _update({"sessionUpdate": "tool_call", **tool, "status": "in_progress"}),
                         _update({"sessionUpdate": "tool_call_update", **tool, "status": "completed"}), say("第二个回答。"), done(6)]],
                       TurnCallbacks(on_progress=progress.append))
        self.assertEqual(state.texts, ["前半句，后半句。下一段。", "第二个回答。"])
        self.assertEqual(progress, ["前半句，后半句。下一段。"])
        state = replay([[echo, say("前半句，"), done(5), say("后半句。")],
                        [_update({"sessionUpdate": "tool_call", **tool, "status": "in_progress"}), say("第二个回答。"), done(6)]])
        self.assertEqual(state.texts, ["前半句，后半句。", "第二个回答。"])
        state = ar._TurnState(turn_id="t", cwd="/work", callbacks=TurnCallbacks(), requested_model=None,
                              actual_model=None, requested_mode="auto")
        state.on_user_message()
        state.on_update(say("前半句，")["params"]["update"])
        state.on_prompt_response(done(5), more=True)
        state.on_update(say("后半句。")["params"]["update"])
        self.assertEqual(outcome(state).final_text, "前半句，后半句。")
        progress = []
        state = replay([[echo, say("一"), done(5)], [echo, say("二"), done(6)]], TurnCallbacks(on_progress=progress.append))
        self.assertEqual((state.texts, progress), (["一", "二"], ["一"]))
        state = replay([[echo, say("一"), done(5)], [say("二"), done(6)]])
        self.assertEqual(state.texts, ["一二"])

    def test_sub_agents_still_running_are_settled_by_the_turns_end(self) -> None:
        spawn = {"toolCallId": "call_s", "name": "invoke_subagent", "kind": "other", "title": "Run invoke_subagent",
                 "rawInput": {"Prompt": "do it", "Role": "worker", "TypeName": "self", "Workspace": "inherit"}}
        statuses: list = []
        with_spawn = [_update({"sessionUpdate": "tool_call", **spawn, "status": "in_progress"}),
                      _update({"sessionUpdate": "tool_call_update", **spawn, "status": "completed"}), *C_TEXT]
        state = replay([with_spawn], TurnCallbacks(on_status=statuses.append))
        self.assertEqual((statuses[0].subagents.total, statuses[0].subagents.running), (1, 1))
        self.assertEqual(statuses[0].subagents.roles, ("worker",))
        done = outcome(state)
        self.assertEqual(done.status, "done")
        self.assertEqual((done.subagents.total, done.subagents.running, done.subagents.completed, done.subagents.unreported), (1, 0, 0, 1))
        self.assertEqual(done.subagents.text(), "子 agent 1（未汇报 1 · worker）")
        state.reported_count = 1
        self.assertEqual(outcome(state).subagents.text(), "子 agent 1（已汇报 1 · worker）")
        stopped = outcome(replay([[*with_spawn[:2], _response(5, {"stopReason": "cancelled", "usage": _usage(10, 1)})]]), stop_requested=True)
        self.assertEqual((stopped.status, stopped.subagents.running, stopped.subagents.stopped), ("interrupted", 0, 1))
        broken = replay([with_spawn[:2]])
        broken.failure = "TimeoutError: no output"
        failed = outcome(broken)
        self.assertEqual((failed.status, failed.subagents.running, failed.subagents.unreported), ("failed", 0, 1))
        refused = replay([[with_spawn[0], _update({"sessionUpdate": "tool_call_update", **spawn, "status": "failed"}), *C_TEXT]])
        self.assertEqual(refused.workers_started(), 0)
        self.assertIsNone(outcome(replay([C_TEXT])).subagents)

    def test_a_compaction_has_no_text_and_no_turns_but_a_cost(self) -> None:
        result = outcome(replay([L_COMPACT], compacting=True))
        self.assertEqual((result.status, result.final_text, result.num_turns, result.error), ("done", None, 0, None))
        self.assertAlmostEqual(result.cost_usd or 0.0, (10282 * 10 + 794 * 50) / 1_000_000)
        self.assertIsNone(result.context_used_tokens)

    def test_an_error_response_and_a_refusal_fail_the_turn(self) -> None:
        failed = replay([[{"jsonrpc": "2.0", "error": {"code": -32000, "message": "User location is not supported"}, "id": 5}]])
        result = outcome(failed)
        self.assertEqual(result.status, "failed")
        self.assertIn("User location is not supported", result.error or "")
        self.assertEqual(result.num_turns, 0)
        refused = outcome(replay([[_response(5, {"stopReason": "refusal", "usage": _usage(100, 1)})]]))
        self.assertEqual(refused.status, "failed")
        self.assertIn("refusal", refused.error or "")
        truncated = outcome(replay([[_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "half"}}),
                                     _response(5, {"stopReason": "max_tokens", "usage": _usage(100, 1)})]]))
        self.assertEqual(truncated.status, "done")
        self.assertEqual(truncated.final_text, "half\n\n（回答在输出上限处被截断。）")
        nothing = outcome(replay([]))
        self.assertEqual(nothing.status, "failed")
        self.assertIn("没有给出结果就退出了", nothing.error or "")


class _StubClient:

    def __init__(self) -> None:
        self.events: queue.Queue = queue.Queue()
        self.sent: list[dict] = []
        self.stderr_tail: list[str] = []
        self._next = 1

    def start(self, method: str, params: dict) -> int:
        request_id = self._next
        self._next += 1
        self.sent.append({"id": request_id, "method": method, "params": params})
        return request_id

    def notify(self, method: str, params: dict) -> None:
        self.sent.append({"method": method, "params": params})

    def respond(self, request_id, result: dict) -> None:
        self.sent.append({"id": request_id, "result": result})

    def respond_error(self, request_id, message: str, code: int = -32601) -> None:
        self.sent.append({"id": request_id, "error": {"code": code, "message": message}})


class AntigravityRunnerTests(unittest.TestCase):
    AFTER_RESPONSE = False
    HOLD = False

    def setUp(self) -> None:
        fake_extra_mcp.install(self)
        self.addCleanup(setattr, ar, "STOP_GRACE_SECONDS", ar.STOP_GRACE_SECONDS)
        ar.STOP_GRACE_SECONDS = 1.0
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        self.root = root
        self.cwd = root / "proj"
        self.cwd.mkdir()
        self.home = root / "home"
        self.home.mkdir()
        self.agy_home = self.home / ".gemini" / "antigravity-cli"
        self.hooks_json = self.home / ".gemini" / "config" / "hooks.json"
        self.state = root / "state"
        self.runner = AntigravityRunner(
            agy_bin=FAKE,
            agy_home=self.agy_home,
            logs_dir=self.state / "logs",
            allowed_dirs=(str(root / "attach"),),
            idle_timeout=5.0,
            total_timeout=30.0,
            base_env={"HOME": str(self.home), "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "ZCB_SECRET": "must-not-leak"},
            hook_socket=self.state / "agy-hook.sock",
            hooks_json=self.hooks_json,
        )
        self.addCleanup(self.close_hook_server)

    def close_hook_server(self) -> None:
        if self.runner._hook_server is not None:
            self.runner._hook_server.close()

    def fake_env(self, **extra: str) -> None:
        original = self.runner.build_env
        self.runner.build_env = lambda: {**original(), **extra}

    def run_turn(self, prompt: str, callbacks: TurnCallbacks | None = None, **kwargs):
        return self.runner.run_turn(
            turn_id=kwargs.pop("turn_id", "turn-1"), cwd=str(self.cwd), prompt=prompt,
            cli_session_id=kwargs.pop("cli_session_id", None), display_name="Task one", callbacks=callbacks, **kwargs,
        )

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

    def parent_answered_first(self, activity: list[str]) -> bool:
        if self.HOLD:
            try:
                received = self.received_of()
            except OSError:
                return False
            return any("Launched" in json.dumps(message, ensure_ascii=False) for message in received
                       if message.get("method") == "session/update")
        return any("主代理已先回复" in line for line in activity)

    def argv_of(self, turn_id: str = "turn-1") -> list[str]:
        return json.loads((self.state / "logs" / f"{turn_id}.jsonl").read_text(encoding="utf-8").splitlines()[0])["argv"]

    def sent_of(self, turn_id: str = "turn-1") -> list[dict]:
        lines = (self.state / "logs" / f"{turn_id}.jsonl").read_text(encoding="utf-8").splitlines()[1:]
        return [json.loads(line)["sent"] for line in lines if line.strip() and '"sent"' in line]

    def received_of(self, turn_id: str = "turn-1") -> list[dict]:
        lines = (self.state / "logs" / f"{turn_id}.jsonl").read_text(encoding="utf-8").splitlines()[1:]
        return [json.loads(line)["received"] for line in lines if line.strip() and '"received"' in line]

    def methods_of(self, turn_id: str = "turn-1") -> list[str]:
        return [str(m.get("method")) for m in self.sent_of(turn_id) if m.get("method")]

    def config_of(self, turn_id: str = "turn-1") -> list[tuple[str, str]]:
        return [(m["params"]["configId"], m["params"]["value"]) for m in self.sent_of(turn_id)
                if m.get("method") == "session/set_config_option"]

    def prompts_of(self, turn_id: str = "turn-1") -> list[str]:
        return ["".join(block.get("text", "") for block in m["params"]["prompt"]) for m in self.sent_of(turn_id)
                if m.get("method") == "session/prompt"]


    def test_build_env_hands_the_api_key_route_to_agy_only(self) -> None:
        runner = AntigravityRunner(
            agy_bin=FAKE, agy_home=self.agy_home, logs_dir=self.state / "logs2",
            hook_socket=self.state / "hook2.sock", hooks_json=self.hooks_json,
            base_env={"PATH": "/usr/bin", "GEMINI_API_KEY": "k", "GOOGLE_GEMINI_BASE_URL": "https://g.example", "SECRET_OTHER": "x"},
        )
        env = runner.build_env()
        self.assertEqual(env["GEMINI_API_KEY"], "k")
        self.assertEqual(env["GOOGLE_GEMINI_BASE_URL"], "https://g.example")
        self.assertNotIn("SECRET_OTHER", env)
        self.assertEqual(env["AGY_CLI_DISABLE_AUTO_UPDATE"], "true")

    def test_env_is_minimal_disables_auto_update_names_the_socket_and_proxies_https_only(self) -> None:
        env = self.runner.build_env()
        self.assertEqual(env["AGY_CLI_DISABLE_AUTO_UPDATE"], "true")
        self.assertEqual(env["HOME"], str(self.home))
        self.assertNotIn("ZCB_SECRET", env)
        self.assertNotIn("HTTPS_PROXY", env)
        self.assertEqual(env[agy_hook.SOCKET_ENV], str(self.state / "agy-hook.sock"))
        self.runner.proxy = "http://127.0.0.1:3128"
        proxied = self.runner.build_env()
        self.assertEqual({proxied[k] for k in ("HTTPS_PROXY", "https_proxy")}, {"http://127.0.0.1:3128"})
        self.assertEqual({proxied[k] for k in ("NO_PROXY", "no_proxy")}, {"localhost,127.0.0.1,::1"})
        self.assertNotIn("HTTP_PROXY", proxied)
        self.assertNotIn("http_proxy", proxied)
        with self.assertRaises(ValueError):
            AntigravityRunner(agy_bin=FAKE, agy_home=self.agy_home, logs_dir=self.state / "logs", permission_mode="yolo",
                              hooks_json=self.hooks_json)

    def test_the_hook_is_installed_at_construction_and_other_groups_survive(self) -> None:
        own = agy_hook.group_name(self.state / "agy-hook.sock")
        groups = json.loads(self.hooks_json.read_text(encoding="utf-8"))
        self.assertEqual(list(groups), [own])
        hook = groups[own]["PreToolUse"][0]["hooks"][0]
        self.assertEqual(groups[own]["PreToolUse"][0]["matcher"], "*")
        self.assertIn(str(self.state / "agy-hook.sock"), hook["command"])
        self.assertIn("agy_hook.py", hook["command"])
        self.assertGreater(hook["timeout"], 30 * 60)
        self.hooks_json.write_text(json.dumps({**groups, "theirs": {"enabled": True, "Stop": []}}), encoding="utf-8")
        AntigravityRunner(agy_bin=FAKE, agy_home=self.agy_home, logs_dir=self.state / "logs",
                          hook_socket=self.state / "agy-hook.sock", hooks_json=self.hooks_json)
        self.assertEqual(set(json.loads(self.hooks_json.read_text(encoding="utf-8"))), {own, "theirs"})

    def test_the_hook_reaches_this_runner_whatever_socket_the_group_names(self) -> None:
        own = agy_hook.group_name(self.state / "agy-hook.sock")
        groups = json.loads(self.hooks_json.read_text(encoding="utf-8"))
        hook = groups[own]["PreToolUse"][0]["hooks"][0]
        hook["command"] = hook["command"].replace(str(self.state / "agy-hook.sock"), str(self.root / "someone-elses.sock"))
        self.hooks_json.write_text(json.dumps({"someone-elses": groups[own]}), encoding="utf-8")
        self.runner.permission_mode = "manual"
        asks: list[PermissionAsk] = []

        def on_permission(ask: PermissionAsk) -> None:
            asks.append(ask)
            threading.Timer(0.1, lambda: self.runner.answer_permission("turn-1", ask.request_id, allow=False, note="先别")).start()

        result = self.run_turn("tool", TurnCallbacks(on_permission=on_permission))
        self.assertEqual(result.status, "done", result.error)
        self.assertEqual([ask.tool_name for ask in asks], ["run_command"])
        self.assertIn("tool denied: 先别", result.final_text or "")
        self.assertEqual(set(json.loads(self.hooks_json.read_text(encoding="utf-8"))), {own, "someone-elses"})


    def test_done_turn_opens_a_session_and_resumes_it(self) -> None:
        result = self.run_turn("你好")
        self.assertEqual(result.status, "done", result.error)
        self.assertEqual(result.final_text, "完成：你好")
        self.assertIsNone(result.error)
        self.assertEqual(result.account, "antigravity")
        self.assertEqual(result.num_turns, 1)
        self.assertEqual((result.cache_read_tokens, result.cache_write_tokens, result.cache_input_tokens), (800, None, 1000))
        self.assertEqual(result.context_used_tokens, 1000)
        self.assertIsNone(result.context_window_tokens)
        self.assertEqual((result.actual_model, result.effort), ("gemini-4-argon", None))
        conversation = result.cli_session_id
        self.assertTrue(conversation and len(conversation) == 36)
        self.assertEqual(self.argv_of(), [FAKE, "acp", "--add-dir", str(self.cwd), "--disable-telemetry"])
        self.assertEqual(self.methods_of(), ["initialize", "session/new", "session/prompt", "session/close"])
        self.assertEqual(self.prompts_of(), ["你好"])
        self.assertEqual(self.config_of(), [])
        transcript = self.runner.transcript_path(conversation)
        self.assertIsNotNone(transcript)
        self.assertEqual(transcript.name, "transcript_full.jsonl")
        self.assertEqual(transcript.parent.parent.parent.name, conversation)
        again = self.run_turn("再来", turn_id="turn-2", cli_session_id=conversation)
        self.assertEqual((again.status, again.cli_session_id), ("done", conversation))
        self.assertEqual(again.num_turns, 1)
        resumed = next(m for m in self.sent_of("turn-2") if m.get("method") == "session/resume")
        self.assertEqual((resumed["params"]["sessionId"], resumed["params"]["cwd"]), (conversation, str(self.cwd)))
        self.assertNotIn("session/new", self.methods_of("turn-2"))
        self.assertNotIn("session/load", self.methods_of("turn-2"))
        steps = [json.loads(line) for line in transcript.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([step["type"] for step in steps],
                         ["USER_INPUT", "PLANNER_RESPONSE", "USER_INPUT", "SYSTEM_MESSAGE", "PLANNER_RESPONSE"])
        self.assertEqual([step["step_index"] for step in steps], [0, 1, 2, 3, 4])
        self.assertIsNone(self.runner.transcript_path("no-such-conversation"))
        missing = self.run_turn("再来", turn_id="turn-3", cli_session_id="no-such-conversation")
        self.assertEqual(missing.status, "failed")
        self.assertIn("Failed to read session no-such-conversation", missing.error or "")

    def test_model_and_effort_go_as_session_config_options(self) -> None:
        result = self.run_turn("你好", model="opus", effort="high")
        self.assertEqual(result.status, "done", result.error)
        self.assertEqual(self.config_of(), [("model", "claude-opus-5-5"), ("thought_level", "high")])
        self.assertEqual((result.actual_model, result.effort), ("claude-opus-5-5-high", "high"))
        pinned = self.run_turn("你好", turn_id="turn-2", model="gemini-3.8-flash-low")
        self.assertEqual(self.config_of("turn-2"), [("model", "gemini-3.8-flash"), ("thought_level", "low")])
        self.assertEqual(pinned.actual_model, "gemini-3.8-flash-low")
        base_only = self.run_turn("tool", turn_id="turn-3", model="gemini-4-argon")
        self.assertEqual(self.config_of("turn-3"), [("model", "gemini-4-argon")])
        self.assertEqual(base_only.actual_model, "gemini-4-argon-medium")
        self.assertEqual(base_only.effort, "medium")
        default = self.run_turn("你好", turn_id="turn-4", effort="low")
        self.assertEqual(self.config_of("turn-4"), [("thought_level", "low")])
        self.assertEqual((default.actual_model, default.effort), ("gemini-4-argon", "low"))
        bad = self.run_turn("你好", turn_id="turn-5", model="claude-opus-5-5", effort="max")
        self.assertEqual(bad.status, "failed")
        self.assertIn("没有 `max` 档", bad.error or "")
        self.assertFalse((self.state / "logs" / "turn-5.jsonl").exists())
        for turn_id, kwargs in (("turn-6", {"model": "gpt-oss-120b-medium"}), ("turn-7", {"model": "gpt-oss-120b", "effort": "medium"}),
                                ("turn-8", {"model": "gpt-oss-120b"})):
            whole = self.run_turn("你好", turn_id=turn_id, **kwargs)
            self.assertEqual(whole.status, "done", (turn_id, whole.error))
            self.assertEqual(self.config_of(turn_id), [("model", "gpt-oss-120b-medium")], turn_id)
            self.assertEqual((whole.actual_model, whole.effort), ("gpt-oss-120b-medium", "medium"), turn_id)

    def test_without_a_catalogue_the_pair_is_split_and_the_cli_checks_it(self) -> None:
        self.fake_env(FAKE_AGY_MODELS_FAIL="1")
        with self.assertRaises(RuntimeError):
            self.runner.list_models()
        with self.assertLogs("coding_wand.antigravity_runner", level="WARNING") as logged:
            pinned = self.run_turn("你好", model="gemini-3.8-flash-low")
        self.assertIn("unchecked", logged.output[0])
        self.assertEqual(pinned.status, "done", pinned.error)
        self.assertEqual(self.config_of(), [("model", "gemini-3.8-flash"), ("thought_level", "low")])
        base = self.run_turn("你好", turn_id="turn-2", model="gemini-4-argon", effort="high")
        self.assertEqual(base.status, "done", base.error)
        self.assertEqual(self.config_of("turn-2"), [("model", "gemini-4-argon"), ("thought_level", "high")])
        with self.assertLogs("coding_wand.antigravity_runner", level="WARNING"):
            unknown = self.run_turn("你好", turn_id="turn-3", model="nope-9")
        self.assertEqual(unknown.status, "failed")
        self.assertIn("invalid value for model: nope-9", unknown.error or "")

    def test_stop_during_the_catalogue_fetch_interrupts_the_turn_before_it_starts(self) -> None:
        self.fake_env(FAKE_AGY_MODELS_SECONDS="20")
        thread, holder = self.run_in_background("你好", model="opus")
        self.assertTrue(self.wait_for(lambda: self.runner.is_active("turn-1")))
        self.assertTrue(self.runner.stop("turn-1"))
        thread.join(15)
        self.assertEqual(holder[0].status, "interrupted", holder[0].error)
        self.assertFalse((self.state / "logs" / "turn-1.jsonl").exists())

    def test_tools_text_and_written_files_reach_callbacks(self) -> None:
        progress: list[str] = []
        activity: list[str] = []
        statuses: list = []
        result = self.run_turn("tool write", TurnCallbacks(
            on_progress=progress.append, on_activity=activity.append, on_status=statuses.append,
        ))
        self.assertEqual(result.status, "done", result.error)
        self.assertEqual(activity[0], "**run_command** · echo hi")
        self.assertEqual(activity[1], "**write_file** · 正在写入 `agy-note.txt`")
        self.assertEqual(progress, ["看过了。"])
        self.assertEqual(result.final_text, "完成：tool write [tool ran: echo hi; wrote agy-note.txt]")
        self.assertEqual(result.written_files, (str(self.cwd / "agy-note.txt"),))
        self.assertTrue(Path(result.written_files[0]).is_file())
        self.assertEqual((statuses[-1].requested_permission_mode, statuses[-1].permission_mode), ("auto", "default"))
        self.assertEqual(result.context_used_tokens, 1000)
        self.assertEqual((result.cache_read_tokens, result.cache_input_tokens), (2400, 4000))
        self.assertEqual(result.num_turns, 3)
        answers = [m["result"]["outcome"] for m in self.sent_of() if "result" in m]
        self.assertEqual(answers, [{"outcome": "selected", "optionId": "allow"}])

    def test_failure_carries_the_short_error_once(self) -> None:
        result = self.run_turn("fail")
        self.assertEqual(result.status, "failed")
        self.assertTrue((result.error or "").startswith("FAILED_PRECONDITION (code 400): fake failure"), result.error)
        self.assertIn("AGY_ERROR", result.error or "")
        self.assertEqual(result.num_turns, 0)
        vanished = self.run_turn("vanish", turn_id="turn-2")
        self.assertEqual(vanished.status, "failed")
        self.assertIn("没有给出结果就退出了", vanished.error or "")
        self.assertNotIn("--version", vanished.error or "")

    def test_a_file_of_the_history_that_cannot_be_opened_is_told_from_every_other_ending(self) -> None:
        first = self.run_turn("badmedia")
        self.assertEqual((first.status, first.unreadable_history), ("done", True), first)
        self.assertTrue((first.final_text or "").startswith("⚠ INVALID_ARGUMENT (code 400): Unable to process input"), first.final_text)
        later = self.run_turn("hello", turn_id="turn-2", cli_session_id=first.cli_session_id)
        self.assertEqual((later.status, later.unreadable_history), ("done", True), later)
        failed = self.run_turn("failedmedia", turn_id="turn-3")
        self.assertEqual((failed.status, failed.unreadable_history), ("failed", True), failed)
        for number, prompt in enumerate(("hello", "fail"), 4):
            self.assertFalse(self.run_turn(prompt, turn_id=f"turn-{number}").unreadable_history, prompt)

    def test_what_that_ending_looks_like(self) -> None:
        line = "⚠ INVALID_ARGUMENT (code 400): Unable to process input: the file or media data is empty."
        for answers in ([line], ["听到了。\n\n" + line], ["第一个回答。", line + "\n"], ["⚠\ufe0f " + line[2:]]):
            self.assertTrue(ar.unreadable_history("done", answers, None), answers)
        for answers in ([], [f"那行报错是 `{line}`。"], [f"报错：\n{line}\n意思是文件坏了。"], ["⚠ INVALID_ARGUMENT (code 400): Request too large."],
                        ["⚠ RESOURCE_EXHAUSTED (code 429): Unable to process input"], ["Unable to process input"]):
            self.assertFalse(ar.unreadable_history("done", answers, None), answers)
        self.assertFalse(ar.unreadable_history("interrupted", [line], None))
        for error, said in ((line, True), ("INVALID_ARGUMENT (code 400): Request too large.", False), ("Unable to process input", False), (None, False)):
            self.assertIs(ar.unreadable_history("failed", [], error), said, error)

    def test_an_agent_that_exits_at_once_says_how_it_ended_and_what_to_check(self) -> None:
        for code, shown in (("3", "3"), ("-9", "-9 (SIGKILL)")):
            with self.subTest(code=code):
                original = self.runner.build_env
                self.fake_env(FAKE_EXIT_AT_ONCE=code)
                with self.assertLogs("coding_wand.claude_runner", "WARNING"):
                    result = self.run_turn("hello")
                self.runner.build_env = original
                self.assertEqual(result.status, "failed")
                self.assertTrue((result.error or "").startswith(
                    f"Antigravity 没有给出结果就退出了（退出码 {shown}）。请在终端里运行 `{FAKE} --version`"), result.error)
                self.assertNotIn("\n", (result.error or "").partition("\n\n")[0])

    def test_stop_cancels_the_prompt_and_idle_timeout_fails(self) -> None:
        started = threading.Event()
        thread, holder = self.run_in_background("sleep 20", callbacks=TurnCallbacks(on_started=lambda _pid: started.set()))
        self.assertTrue(started.wait(5))
        self.assertTrue(self.wait_for(lambda: self.runner.turn_started("turn-1")))
        self.assertTrue(self.runner.is_active("turn-1"))
        self.assertTrue(self.runner.stop("turn-1"))
        thread.join(15)
        self.assertEqual(holder[0].status, "interrupted", holder[0].error)
        self.assertEqual(holder[0].num_turns, 0)
        self.assertIn("session/cancel", self.methods_of())
        cancelled = [m for m in self.received_of() if "result" in m and isinstance(m["result"], dict) and "stopReason" in m["result"]]
        self.assertEqual([m["result"]["stopReason"] for m in cancelled], ["cancelled"])
        self.assertFalse(self.runner.stop("turn-1"))
        self.assertFalse(self.runner.is_active("turn-1"))
        self.runner.idle_timeout = 1.0
        timed_out = self.run_turn("hang", turn_id="turn-3")
        self.assertEqual(timed_out.status, "failed")
        self.assertIn("没有任何输出，Bot 判它卡住", timed_out.error or "")

    def test_a_turn_out_of_time_says_so_not_silence(self) -> None:
        self.runner.total_timeout = 1.0
        result = self.run_turn("sleep 3")
        self.assertEqual(result.status, "failed")
        self.assertTrue(result.error.startswith("这一轮跑满了单轮"), result.error)

    def test_the_extra_mcp_server_is_handed_to_new_and_resumed_sessions_when_its_key_is_there(self) -> None:
        first = self.run_turn("hello")
        self.assertEqual([m["params"]["mcpServers"] for m in self.sent_of() if m.get("method") == "session/new"], [[]])
        key = fake_extra_mcp.key_in(self.state)
        key.chmod(0o600)
        self.runner.extra_mcp_key = key
        self.run_turn("hello again", turn_id="turn-2", cli_session_id=first.cli_session_id)
        self.run_turn("hello", turn_id="turn-3")
        for turn_id, method in (("turn-2", "session/resume"), ("turn-3", "session/new")):
            (servers,) = [m["params"]["mcpServers"] for m in self.sent_of(turn_id) if m.get("method") == method]
            (server,) = servers
            self.assertEqual((server["name"], server["command"], server["args"]), ("atlas", sys.executable, ["-m", "atlas_server"]), turn_id)
            self.assertEqual(sorted(entry["name"] for entry in server["env"]), ["ATLAS_KEY_FILE", "PYTHONPATH"])
            self.assertEqual({entry["name"]: entry["value"] for entry in server["env"]}["ATLAS_KEY_FILE"], str(key))
            self.assertNotIn("made-up-key", json.dumps(servers))
            (meta,) = [m["params"].get("_meta") for m in self.sent_of(turn_id) if m.get("method") == method]
            self.assertEqual(meta, {"antigravity": {"eagerMcpServers": ["atlas"]}}, turn_id)
        (first_new,) = [m["params"] for m in self.sent_of() if m.get("method") == "session/new"]
        self.assertNotIn("_meta", first_new)
        fake_extra_mcp.install(self, None)
        self.run_turn("hello", turn_id="turn-4")
        (bare,) = [m["params"] for m in self.sent_of("turn-4") if m.get("method") == "session/new"]
        self.assertEqual((bare["mcpServers"], "_meta" in bare), ([], False))

    def test_without_a_provider_manual_mode_asks_for_that_mcp_call(self) -> None:
        fake_extra_mcp.install(self, None)
        for turn_id, lazy in (("turn-1", False), ("turn-2", True)):
            if lazy:
                self.fake_env(FAKE_AGY_LAZY_MCP="1")
            asks: list = []

            def refuse(ask: PermissionAsk, turn_id: str = turn_id, asks: list = asks) -> None:
                asks.append(ask)
                threading.Timer(0.1, lambda: self.runner.answer_permission(turn_id, ask.request_id, allow=False, note="不要")).start()

            result = self.run_turn("mcpsearch", TurnCallbacks(on_permission=refuse), turn_id=turn_id, permission_mode="manual")
            self.assertEqual(result.status, "done", result.error)
            name = "call_mcp_tool" if lazy else "mcp_atlas_atlas_search"
            self.assertEqual([ask.tool_name for ask in asks], [name], lazy)
            self.assertIn(f"mcp {name} ", result.final_text or "")
            self.assertNotIn(f"mcp {name} ran", result.final_text or "")

    def test_a_follow_up_is_steered_into_the_running_turn(self) -> None:
        started = threading.Event()
        read = threading.Event()
        progress: list[str] = []
        thread, holder = self.run_in_background("sleep 1", callbacks=TurnCallbacks(
            on_started=lambda _pid: started.set(), on_progress=progress.append))
        self.assertTrue(started.wait(5))
        self.assertTrue(self.wait_for(lambda: self.runner.turn_started("turn-1")))
        self.assertTrue(self.runner.send_input("turn-1", "第二句", on_read=read.set))
        thread.join(15)
        result = holder[0]
        self.assertEqual(result.status, "done", result.error)
        self.assertEqual(result.final_text, "完成：第二句")
        self.assertEqual(progress, [])
        self.assertTrue(read.is_set())
        self.assertEqual(result.num_turns, 2)
        self.assertFalse(self.runner.send_input("turn-1", "too late"))
        self.assertEqual(self.methods_of().count("initialize"), 1)
        self.assertEqual(self.prompts_of(), ["sleep 1", "第二句"])
        self.assertEqual(self.methods_of().count("session/close"), 1)
        responses = [m["result"]["stopReason"] for m in self.received_of() if isinstance(m.get("result"), dict) and "stopReason" in m["result"]]
        self.assertEqual(responses, ["end_turn", "end_turn"])
        self.assertEqual(result.cache_read_tokens, 0)

    def test_a_follow_up_the_agent_ended_without_answering_is_named(self) -> None:
        started = threading.Event()
        thread, holder = self.run_in_background("sleep 1", callbacks=TurnCallbacks(on_started=lambda _pid: started.set()))
        self.assertTrue(started.wait(5))
        self.assertTrue(self.wait_for(lambda: self.runner.turn_started("turn-1")))
        self.assertTrue(self.runner.send_input("turn-1", "vanish 追加"))
        thread.join(20)
        self.assertFalse(thread.is_alive())
        result = holder[0]
        self.assertEqual(result.status, "done", result.error)
        self.assertIn("有 1 条追加消息 CLI 读到了，但没答完就结束了，需要的话请再发一次。", result.final_text or "")
        self.assertNotIn("没有读到", result.final_text or "")

    def test_a_follow_up_sent_while_the_answer_is_being_written_does_not_cut_it(self) -> None:
        started = threading.Event()
        progress: list[str] = []
        thread, holder = self.run_in_background("midanswer", callbacks=TurnCallbacks(
            on_started=lambda _pid: started.set(), on_progress=progress.append))
        self.assertTrue(started.wait(5))
        self.assertTrue(self.wait_for(lambda: self.runner.turn_started("turn-1")))
        self.assertTrue(self.wait_for(lambda: any(
            m.get("method") == "session/update" and (m.get("params") or {}).get("update", {}).get("sessionUpdate") == "agent_message_chunk"
            for m in self.received_of())))
        self.assertTrue(self.runner.send_input("turn-1", "第二句"))
        thread.join(15)
        result = holder[0]
        self.assertEqual(result.status, "done", result.error)
        whole = "这句话说到一半，后半句也说完了。\n\n还有第二段。"
        self.assertEqual(result.final_text, whole + "\n\n---\n\n完成：第二句")
        self.assertEqual(progress, [whole])
        self.assertEqual(result.num_turns, 2)

    def test_a_follow_up_longer_than_the_pipe_blocks_neither_the_caller_nor_the_cleanup(self) -> None:
        self.runner.idle_timeout = 1.0
        pids: list[int] = []
        thread, holder = self.run_in_background("hang", callbacks=TurnCallbacks(on_started=pids.append))
        self.assertTrue(self.wait_for(lambda: bool(pids)))
        self.addCleanup(lambda: self._kill_group(pids[0]))
        self.assertTrue(self.wait_for(lambda: self.runner.turn_started("turn-1")))
        sent = threading.Event()
        threading.Thread(target=lambda: (self.runner.send_input("turn-1", "x" * 300_000), sent.set()), daemon=True).start()
        self.assertTrue(sent.wait(2), "send_input blocked on a full pipe")
        thread.join(10)
        self.assertFalse(thread.is_alive(), "the timed-out turn was never cleaned up")
        self.assertEqual(holder[0].status, "failed")

    @staticmethod
    def _kill_group(pid: int) -> None:
        try:
            os.killpg(pid, 9)
        except OSError:
            pass

    def _live(self, turn_id: str, client: _StubClient, **fields) -> ar._Live:
        process = types.SimpleNamespace(stdin=None, pid=0, poll=lambda: None, returncode=None)
        live = ar._Live(process=process, cwd=str(self.cwd), permission_mode=fields.pop("permission_mode", "auto"),
                        callbacks=fields.pop("callbacks", TurnCallbacks()), wake_waits=fields.pop("wake_waits", False),
                        client=client, session_id="c-" + turn_id, started=True, **fields)
        with self.runner._lock:
            self.runner._turns[turn_id] = live
            self.runner._conversations["c-" + turn_id] = turn_id
        return live

    def test_a_message_is_refused_once_the_last_response_is_in(self) -> None:
        client = _StubClient()
        live = self._live("late", client, outstanding=[client.start("session/prompt", {})], messages=1)
        state = ar._TurnState(turn_id="late", cwd=str(self.cwd), callbacks=TurnCallbacks(), requested_model=None,
                              actual_model=None, requested_mode="auto")
        self.assertTrue(self.runner.send_input("late", "第二句"))
        self.assertEqual(live.outstanding, [1, 2])
        for request_id, text in ((1, "one"), (2, "two")):
            client.events.put(_update({"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "…"}}))
            client.events.put(_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}))
            client.events.put(_response(request_id, {"stopReason": "end_turn", "usage": _usage(10, 1)}))
        self.assertTrue(self.runner._loop("late", live, state))
        self.assertTrue(live.closed)
        self.assertFalse(self.runner.send_input("late", "too late"))
        self.assertEqual(live.messages, 2)
        self.assertEqual(state.texts, ["one", "two"])
        self.runner._forget_turn("late")

    def test_a_stopped_turn_ends_at_its_first_response_whatever_is_still_outstanding(self) -> None:
        self.runner.idle_timeout = 1.0
        client = _StubClient()
        live = self._live("stopped", client, outstanding=[1, 2], messages=2, stop_requested=True)
        state = ar._TurnState(turn_id="stopped", cwd=str(self.cwd), callbacks=TurnCallbacks(), requested_model=None,
                              actual_model=None, requested_mode="auto")
        client.events.put(_response(1, {"stopReason": "cancelled", "usage": _usage(10, 1)}))
        self.assertTrue(self.runner._loop("stopped", live, state))
        self.assertTrue(live.closed)
        self.assertEqual(outcome(state, stop_requested=True).status, "interrupted")
        self.runner._forget_turn("stopped")

    def test_an_unknown_agent_request_is_answered_with_an_error(self) -> None:
        client = _StubClient()
        live = self._live("asked", client, outstanding=[1], messages=1)
        state = ar._TurnState(turn_id="asked", cwd=str(self.cwd), callbacks=TurnCallbacks(), requested_model=None,
                              actual_model=None, requested_mode="auto")
        client.events.put({"jsonrpc": "2.0", "id": "9", "method": "fs/read_text_file", "params": {"path": "/etc/passwd"}})
        client.events.put(_response(1, {"stopReason": "end_turn", "usage": _usage(10, 1)}))
        self.assertTrue(self.runner._loop("asked", live, state))
        self.assertEqual(client.sent[-1]["id"], "9")
        self.assertEqual(client.sent[-1]["error"]["code"], -32601)
        self.runner._forget_turn("asked")

    def test_pictures_go_into_the_text_by_path(self) -> None:
        result = self.run_turn("看图", images=("/tmp/a.png",))
        self.assertEqual(result.status, "done", result.error)
        self.assertIn("/tmp/a.png", result.final_text or "")
        self.assertIn("随消息附带的图片（按路径读取）：", self.prompts_of()[0])


    def picture(self, name: str, size: int = 0) -> str:
        folder = self.root / "attach"
        folder.mkdir(exist_ok=True)
        path = folder / name
        header = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
                  b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef\x00\x00\x00\x00IEND\xaeB`\x82")
        if Path(name).suffix.lower() in (".jpg", ".jpeg"):
            header = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00"
        path.write_bytes(header + b"\x00" * max(0, size - len(header)))
        return str(path)

    def test_a_picture_goes_as_what_its_bytes_say_and_unknown_bytes_stay_a_path(self) -> None:
        fake = self.root / "attach" / "x.png"
        fake.parent.mkdir(exist_ok=True)
        fake.write_bytes(b"not a png!")
        jpeg_as_png = self.root / "attach" / "photo.png"
        jpeg_as_png.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 32)
        png_as_text = self.root / "attach" / "notes.txt"
        real = self.picture("real.png")
        png_as_text.write_bytes(Path(real).read_bytes())
        self.assertIsNone(ar.image_block(str(fake)))
        self.assertIsNone(ar.image_block(str(png_as_text)))
        self.assertEqual(ar.image_block(str(jpeg_as_png))["mimeType"], "image/jpeg")
        self.assertEqual(ar.image_block(real)["mimeType"], "image/png")
        result = self.run_turn("看图", images=(str(fake), str(jpeg_as_png), real))
        self.assertEqual(result.status, "done", result.error)
        (blocks,) = self.prompt_messages()
        self.assertEqual([block.get("mimeType") for block in blocks], [None, "image/jpeg", "image/png"])
        self.assertTrue(blocks[0]["text"].endswith(
            ar.PICTURES_ATTACHED_HEADER + f"\n- {jpeg_as_png}\n- {real}\n\n" + ar.PICTURES_HEADER + f"\n- {fake}"), blocks[0]["text"])

    def broken_picture(self) -> str:
        path = self.root / "attach" / "broken.png"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"not really a picture" * 4)
        return str(path)

    def test_a_prompt_refused_over_a_picture_goes_again_with_its_pictures_by_path(self) -> None:
        broken, good = self.broken_picture(), self.picture("good.png")
        with self.assertLogs("coding_wand.antigravity_runner", "WARNING") as logged:
            result = self.run_turn("看图", images=(broken, good))
        self.assertEqual(result.status, "done", result.error)
        refused, again = self.prompt_messages()
        self.assertEqual([block["type"] for block in refused], ["text", "image", "image"])
        self.assertEqual(again, [{"type": "text", "text": "看图\n\n" + ar.PICTURES_HEADER + f"\n- {broken}\n- {good}"}])
        self.assertEqual(len([line for line in logged.output if "sending it again with them by path" in line]), 1)
        self.assertNotIn("invalid image/png payload", result.error or "")

    def test_a_follow_up_refused_over_a_picture_goes_again_and_is_read_once(self) -> None:
        broken = self.broken_picture()
        started = threading.Event()
        reads: list[int] = []
        thread, holder = self.run_in_background("sleep 1", callbacks=TurnCallbacks(on_started=lambda _pid: started.set()))
        self.assertTrue(started.wait(5))
        self.assertTrue(self.wait_for(lambda: self.runner.turn_started("turn-1")))
        with self.assertLogs("coding_wand.antigravity_runner", "WARNING"):
            self.assertTrue(self.runner.send_input("turn-1", "第二句", images=(broken,), on_read=lambda: reads.append(1)))
            thread.join(15)
        result = holder[0]
        self.assertEqual(result.status, "done", result.error)
        self.assertEqual(reads, [1])
        first, refused, again = self.prompt_messages()
        self.assertEqual([block["type"] for block in refused], ["text", "image"])
        self.assertEqual(again, [{"type": "text", "text": "第二句\n\n" + ar.PICTURES_HEADER + f"\n- {broken}"}])

    def test_image_kind_knows_the_four_signatures(self) -> None:
        self.assertEqual(ar.image_kind(b"\x89PNG\r\n\x1a\n...."), "image/png")
        self.assertEqual(ar.image_kind(b"\xff\xd8\xff\xdb...."), "image/jpeg")
        self.assertEqual(ar.image_kind(b"GIF89a...."), "image/gif")
        self.assertEqual(ar.image_kind(b"RIFF\x24\x00\x00\x00WEBPVP8 "), "image/webp")
        for data in (b"", b"\x89PNG fake", b"\xff\xd8 fake", b"GIF90a", b"RIFF\x00\x00\x00\x00WAVE", b"<svg/>"):
            self.assertIsNone(ar.image_kind(data), data)

    def prompt_messages(self, turn_id: str = "turn-1") -> list[list[dict]]:
        return [m["params"]["prompt"] for m in self.sent_of(turn_id) if m.get("method") == "session/prompt"]

    def test_pictures_go_as_image_blocks_with_their_paths_in_the_text(self) -> None:
        png, jpg = self.picture("a.png"), self.picture("b.jpg")
        result = self.run_turn("看图", images=(png, jpg))
        self.assertEqual(result.status, "done", result.error)
        (blocks,) = self.prompt_messages()
        self.assertEqual([block["type"] for block in blocks], ["text", "image", "image"])
        self.assertEqual([block["mimeType"] for block in blocks[1:]], ["image/png", "image/jpeg"])
        text = blocks[0]["text"]
        self.assertTrue(text.startswith("看图\n\n" + ar.PICTURES_ATTACHED_HEADER + f"\n- {png}\n- {jpg}"), text)
        self.assertNotIn(ar.PICTURES_HEADER, text)
        self.assertIn("images: 2 image/png,image/jpeg", result.final_text or "")
        self.assertRegex(blocks[1]["data"], r"^<\d+ base64 characters>$")
        from coding_wand.native_sync import agy_turn_is_own, read_agy_transcript
        transcript = self.runner.transcript_path(result.cli_session_id or "")
        snapshot = read_agy_transcript(Path(transcript))
        self.assertEqual(snapshot.turns[-1].user_text, "看图")
        self.assertTrue(agy_turn_is_own(snapshot.turns[-1], ["看图"]))

    def test_a_follow_up_carries_its_pictures_and_is_read_once(self) -> None:
        png = self.picture("c.png")
        started = threading.Event()
        reads: list[int] = []
        thread, holder = self.run_in_background("sleep 1", callbacks=TurnCallbacks(on_started=lambda _pid: started.set()))
        self.assertTrue(started.wait(5))
        self.assertTrue(self.wait_for(lambda: self.runner.turn_started("turn-1")))
        self.assertTrue(self.runner.send_input("turn-1", "第二句", images=(png,), on_read=lambda: reads.append(1)))
        thread.join(15)
        result = holder[0]
        self.assertEqual(result.status, "done", result.error)
        self.assertEqual(reads, [1])
        first, second = self.prompt_messages()
        self.assertEqual([block["type"] for block in first], ["text"])
        self.assertEqual([block["type"] for block in second], ["text", "image"])
        self.assertIn(ar.PICTURES_ATTACHED_HEADER + f"\n- {png}", second[0]["text"])
        self.assertIn("images: 1 image/png", result.final_text or "")

    def test_without_the_capability_pictures_stay_paths(self) -> None:
        self.fake_env(FAKE_AGY_NO_IMAGES="1")
        png = self.picture("d.png")
        result = self.run_turn("看图", images=(png,))
        self.assertEqual(result.status, "done", result.error)
        (blocks,) = self.prompt_messages()
        self.assertEqual([block["type"] for block in blocks], ["text"])
        self.assertTrue(blocks[0]["text"].endswith(ar.PICTURES_HEADER + f"\n- {png}"), blocks[0]["text"])

    def test_a_picture_that_cannot_go_as_a_block_stays_a_path(self) -> None:
        good = self.picture("good.png")
        big = self.picture("big.png", size=4096)
        svg = str(self.root / "attach" / "drawing.svg")
        Path(svg).write_text("<svg/>", encoding="utf-8")
        missing = str(self.root / "attach" / "gone.png")
        with mock.patch.object(ar, "MAX_IMAGE_BYTES", 1024):
            result = self.run_turn("看图", images=(good, big, svg, missing))
        self.assertEqual(result.status, "done", result.error)
        (blocks,) = self.prompt_messages()
        self.assertEqual([block["type"] for block in blocks], ["text", "image"])
        self.assertTrue(blocks[0]["text"].endswith(
            ar.PICTURES_ATTACHED_HEADER + f"\n- {good}\n\n" + ar.PICTURES_HEADER + f"\n- {big}\n- {svg}\n- {missing}"), blocks[0]["text"])
        from coding_wand.native_sync import typed_text
        self.assertEqual(typed_text(blocks[0]["text"]), "看图")

    def test_pictures_share_one_budget_per_message(self) -> None:
        first, second, third = self.picture("p1.png", 600), self.picture("p2.png", 600), self.picture("p3.png", 300)
        with mock.patch.object(ar, "MAX_IMAGE_BYTES", 1000):
            blocks = ar.prompt_blocks("看图", (first, second, third), image_ok=True)
        self.assertEqual([block["type"] for block in blocks], ["text", "image", "image"])
        self.assertEqual(blocks[0]["text"], "看图\n\n" + ar.PICTURES_ATTACHED_HEADER + f"\n- {first}\n- {third}\n\n"
                         + ar.PICTURES_HEADER + f"\n- {second}")

    def test_a_fifo_in_place_of_a_picture_is_not_opened(self) -> None:
        fifo = self.root / "attach" / "trap.png"
        fifo.parent.mkdir(exist_ok=True)
        os.mkfifo(fifo)
        done: list = []
        reader = threading.Thread(target=lambda: done.append(ar.image_block(str(fifo))), daemon=True)
        reader.start()
        reader.join(2)
        self.assertEqual(done, [None])

    def test_compact_stays_text_only(self) -> None:
        conversation = self.run_turn("你好").cli_session_id
        self.run_turn("/compact", turn_id="turn-2", cli_session_id=conversation, images=(self.picture("e.png"),))
        (blocks,) = self.prompt_messages("turn-2")
        self.assertEqual(blocks, [{"type": "text", "text": "/compact"}])

    def test_an_echoed_picture_is_not_another_message(self) -> None:
        state = ar._TurnState(turn_id="echo", cwd=str(self.cwd), callbacks=TurnCallbacks(), requested_model=None,
                              actual_model=None, requested_mode="auto")
        reads: list[int] = []
        live = self._live("echo", _StubClient())
        ar._watch_read(self.runner._read_hooks, self.runner._read_count, "echo", 2, lambda: reads.append(2))
        self.runner._on_update("echo", live, {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "看图"}}, state)
        self.runner._on_update("echo", live, {"sessionUpdate": "user_message_chunk",
                                              "content": {"type": "image", "data": "AAAA", "mimeType": "image/png"}}, state)
        self.assertEqual((state.echoes, reads), (1, []))
        self.runner._forget_turn("echo")

    def test_turn_cost_comes_from_the_table_when_one_is_configured(self) -> None:
        self.runner.pricing = PRICING
        result = self.run_turn("你好")
        self.assertTrue(result.cost_local)
        self.assertAlmostEqual(result.cost_usd or 0.0, (200 * 10 + 800 * 1 + 25 * 50) / 1_000_000)
        conversation = result.cli_session_id
        resumed = self.run_turn("你好", turn_id="turn-2", cli_session_id=conversation)
        self.assertAlmostEqual(resumed.cost_usd or 0.0, result.cost_usd or 0.0)
        tools = self.run_turn("tool", turn_id="turn-3", cli_session_id=conversation)
        self.assertEqual(tools.num_turns, 2)
        self.assertAlmostEqual(tools.cost_usd or 0.0, (1200 * 10 + 800 * 1 + 50 * 50) / 1_000_000)
        self.runner.pricing = None
        self.assertFalse(self.run_turn("你好", turn_id="turn-4").cost_local)


    def test_list_models_groups_levels_under_the_base(self) -> None:
        catalogue = self.runner.list_models()
        self.assertEqual(catalogue[0].value, "gemini-4-argon")
        self.assertEqual(catalogue[0].efforts, ("medium", "high", "low"))
        full = next(entry for entry in catalogue if entry.value == "claude-opus-5-5-high")
        self.assertEqual(full.resolved, "claude-opus-5-5")

    def test_probe_usage_reads_windows_and_credits_without_a_model(self) -> None:
        model, windows = self.runner.probe_usage()
        self.assertIsNone(model)
        self.assertAlmostEqual(windows["antigravity_gemini-5h"]["utilization"], 0.25)
        self.assertAlmostEqual(windows["antigravity_gemini-5h"]["resetsAt"], time.time() + 4 * 3600, delta=300)
        self.assertEqual(set(windows), set(USAGE_WINDOW_LABELS))
        self.assertEqual([group["name"] for group in self.runner.last_status["groups"]],
                         ["Gemini Models", "Claude and GPT models", "Gemini 4 Argon"])
        self.assertEqual(self.runner.last_status["credits"], 0)

    def test_side_question_sees_an_excerpt_and_leaves_the_conversation_alone(self) -> None:
        first = self.run_turn("ping 第一轮")
        conversation = first.cli_session_id
        transcript = self.runner.transcript_path(conversation)
        before = transcript.read_text(encoding="utf-8")
        answer = self.runner.side_question(question="刚才问了什么？", cli_session_id=conversation, cwd=str(self.cwd))
        self.assertIsNone(answer.error)
        self.assertTrue(answer.text.startswith("旁答："))
        self.assertIn("旁问：这是一次性副本", answer.text)
        self.assertIn("节选", answer.text)
        self.assertIn("ping 第一轮", answer.text)
        self.assertTrue(answer.text.endswith("刚才问了什么？"))
        self.assertEqual(transcript.read_text(encoding="utf-8"), before)
        failed = self.runner.side_question(question="fail please", cli_session_id=conversation, cwd=str(self.cwd))
        self.assertEqual((failed.text, failed.error), (None, "fake side failure"))
        with transcript.open("a", encoding="utf-8") as handle:
            for index in range(60):
                handle.write(json.dumps({"step_index": index + 10, "source": "MODEL", "type": "PLANNER_RESPONSE",
                                         "content": "话" * 2000}, ensure_ascii=False) + "\n")
        long = self.runner.side_question(question="还在吗？", cli_session_id=conversation, cwd=str(self.cwd))
        self.assertIsNone(long.error)
        self.assertIn("最近 11 条", long.text)
        self.assertLess(len(long.text), ar.SIDE_EXCERPT_CHARS + 1000)
        longer = self.runner.side_question(question="问" * 20000, cli_session_id=conversation, cwd=str(self.cwd))
        self.assertIsNone(longer.error)
        self.assertLess(len(longer.text.encode("utf-8")), ar.SIDE_ARGUMENT_BYTES)
        too_long = self.runner.side_question(question="问" * 45000, cli_session_id=conversation, cwd=str(self.cwd))
        self.assertIsNone(too_long.text)
        self.assertIn("旁问的问题太长", too_long.error or "")

    def test_a_side_question_cannot_act(self) -> None:
        first = self.run_turn("ping 第一轮")
        target = self.cwd / "side.txt"
        made: list[str] = []
        real_mkdtemp = ar.tempfile.mkdtemp

        def mkdtemp(*args, **kwargs):
            made.append(real_mkdtemp(*args, **kwargs))
            return made[-1]

        with mock.patch.object(ar.tempfile, "mkdtemp", side_effect=mkdtemp):
            answer = self.runner.side_question(question=f"SIDEWRITE:{target}", cli_session_id=first.cli_session_id,
                                               cwd=str(self.cwd))
        self.assertIsNone(answer.error)
        self.assertIn(f"[side write: deny: {agy_hook.SIDE_QUESTION_DENIED}]", answer.text)
        self.assertFalse(target.exists())
        self.assertEqual(len(made), 1)
        self.assertIn(f"[workspace {made[0]}]", answer.text)
        self.assertFalse(Path(made[0]).exists())
        with mock.patch.object(ar.tempfile, "mkdtemp", side_effect=mkdtemp):
            relative = self.runner.side_question(question="SIDEWRITE:side.txt", cli_session_id=first.cli_session_id,
                                                 cwd=str(self.cwd))
        self.assertIn("[side write: deny:", relative.text)
        self.assertEqual(self.run_turn("write", turn_id="turn-2", cli_session_id=first.cli_session_id).status, "done")
        self.assertTrue((self.cwd / "agy-note.txt").is_file())

    def test_compaction_is_the_slash_prompt_on_the_resumed_session(self) -> None:
        conversation = self.run_turn("你好").cli_session_id
        result = self.run_turn("/compact", turn_id="turn-2", cli_session_id=conversation)
        self.assertEqual(result.status, "done", result.error)
        self.assertIsNone(result.final_text)
        self.assertEqual(result.num_turns, 0)
        self.assertIsNone(result.context_used_tokens)
        self.assertEqual(self.methods_of("turn-2"), ["initialize", "session/resume", "session/prompt", "session/close"])
        self.assertEqual(self.prompts_of("turn-2"), ["/compact"])
        transcript = self.runner.transcript_path(conversation).read_text(encoding="utf-8")
        self.assertIn('"CHECKPOINT"', transcript)
        self.assertIn("# Resuming from a compaction", transcript)
        cheaper = self.run_turn("/compact", turn_id="turn-3", cli_session_id=conversation, model="gemini-3.8-flash-low")
        self.assertEqual(cheaper.status, "done", cheaper.error)
        self.assertEqual(self.config_of("turn-3"), [("model", "gemini-3.8-flash"), ("thought_level", "low")])
        self.assertEqual(cheaper.actual_model, "gemini-3.8-flash-low")
        base = self.run_turn("/compact", turn_id="turn-4", cli_session_id=conversation, model="opus")
        self.assertEqual(self.config_of("turn-4"), [("model", "claude-opus-5-5")])
        self.assertEqual(base.status, "done", base.error)
        unknown = self.run_turn("/compact", turn_id="turn-5", cli_session_id=conversation, model="nope-9")
        self.assertEqual(unknown.status, "failed")
        self.assertIn("`nope-9`", unknown.error or "")
        nothing = self.run_turn("/compact", turn_id="turn-6", cli_session_id=None)
        self.assertEqual(nothing.status, "failed")
        missing = self.run_turn("/compact", turn_id="turn-7", cli_session_id="no-such-conversation")
        self.assertEqual(missing.status, "failed")
        self.assertIn("Failed to read session", missing.error or "")

    def test_a_compaction_without_a_new_checkpoint_is_not_reported_as_done(self) -> None:
        conversation = self.run_turn("你好").cli_session_id
        done = self.run_turn("/compact", turn_id="turn-2", cli_session_id=conversation)
        self.assertEqual((done.status, done.compaction_note), ("done", None))
        runner_env = self.runner.build_env
        self.fake_env(FAKE_AGY_COMPACT_NO_CHECKPOINT="1")
        silent = self.run_turn("/compact", turn_id="turn-3", cli_session_id=conversation)
        self.assertEqual(silent.status, "done", silent.error)
        self.assertIn("没有新的压缩点（CHECKPOINT）", silent.compaction_note or "")
        self.assertIn('"CHECKPOINT"', self.runner.transcript_path(conversation).read_text(encoding="utf-8"))
        self.runner.build_env = runner_env
        self.fake_env(FAKE_AGY_COMPACT_NO_CHECKPOINT="1", FAKE_AGY_TRANSCRIPT="none")
        blind = self.run_turn("/compact", turn_id="turn-4", cli_session_id=conversation)
        self.assertEqual((blind.status, blind.compaction_note), ("done", None))

    def test_a_compaction_stopped_midway_is_interrupted(self) -> None:
        conversation = self.run_turn("你好").cli_session_id
        self.fake_env(FAKE_AGY_COMPACT_SECONDS="20")
        thread, holder = self.run_in_background("/compact", turn_id="turn-2", cli_session_id=conversation)
        self.assertTrue(self.wait_for(lambda: self.runner.turn_started("turn-2")))
        self.assertTrue(self.runner.stop("turn-2"))
        thread.join(15)
        self.assertEqual(holder[0].status, "interrupted", holder[0].error)
        self.assertIsNone(holder[0].error)
        self.assertFalse(self.runner.is_active("turn-2"))


    def test_manual_mode_asks_through_the_hook_and_the_answer_decides(self) -> None:
        self.runner.permission_mode = "manual"
        asks: list[PermissionAsk] = []
        pending_seen: list[int] = []
        activity: list[str] = []

        def answer(ask: PermissionAsk, allow: bool, note: str = "") -> None:
            asks.append(ask)
            pending_seen.append(len(self.runner.pending_permissions("turn-1")))
            threading.Timer(0.2, lambda: self.runner.answer_permission("turn-1", ask.request_id, allow=allow, note=note)).start()

        denied = self.run_turn("tool hook", TurnCallbacks(on_permission=lambda ask: answer(ask, False, "先别"),
                                                         on_activity=activity.append))
        self.assertEqual(denied.status, "done", denied.error)
        self.assertIn("tool denied: 先别", denied.final_text or "")
        self.assertEqual(activity, ["**run_command** · echo hi", "工具 run_command 已按拒绝处理"])
        self.assertEqual(len(asks), 1)
        ask = asks[0]
        self.assertEqual(ask.tool_name, "run_command")
        self.assertEqual(ask.tool_input["CommandLine"], "echo hi")
        self.assertEqual(ask.request_id, f"{denied.cli_session_id}:2")
        self.assertEqual(ask.description, "Run echo hi")
        self.assertEqual(denied.actual_model, "gemini-4-argon-medium")
        self.assertEqual(pending_seen, [1])
        self.assertEqual(self.runner.pending_permissions("turn-1"), [])
        self.assertFalse(self.runner.answer_permission("turn-1", ask.request_id, allow=True))
        self.assertNotIn("session/request_permission", [m.get("method") for m in self.received_of()])
        allowed = self.run_turn("tool hook", TurnCallbacks(on_permission=lambda ask: answer(ask, True)))
        self.assertIn("tool ran: echo hi", allowed.final_text or "")
        self.runner.idle_timeout = 0.5
        slow = self.run_turn("tool hook", TurnCallbacks(on_permission=lambda ask: threading.Timer(
            1.2, lambda: self.runner.answer_permission("turn-1", ask.request_id, allow=True)).start()))
        self.assertEqual(slow.status, "done", slow.error)

    def test_manual_mode_asks_before_a_workspace_write(self) -> None:
        self.runner.permission_mode = "manual"
        asks: list[PermissionAsk] = []

        def on_permission(ask: PermissionAsk) -> None:
            asks.append(ask)
            threading.Timer(0.1, lambda: self.runner.answer_permission("turn-1", ask.request_id, allow=False, note="别写")).start()

        result = self.run_turn("write", TurnCallbacks(on_permission=on_permission))
        self.assertEqual(result.status, "done", result.error)
        self.assertEqual([(ask.tool_name, ask.tool_input["Path"]) for ask in asks], [("write_file", str(self.cwd / "agy-note.txt"))])
        self.assertIn("write denied: 别写", result.final_text or "")
        self.assertFalse((self.cwd / "agy-note.txt").exists())
        self.assertEqual(result.written_files, ())

    def test_manual_mode_without_anyone_to_ask_denies_and_reads_are_free(self) -> None:
        self.runner.permission_mode = "manual"
        result = self.run_turn("tool hook", TurnCallbacks())
        self.assertEqual(result.status, "done", result.error)
        self.assertIn(f"tool denied: {NOBODY_TO_ASK}", result.final_text or "")

    def test_a_pending_permission_is_refused_when_the_turn_is_stopped(self) -> None:
        self.runner.permission_mode = "manual"
        asked = threading.Event()
        activity: list[str] = []
        thread, holder = self.run_in_background("tool", callbacks=TurnCallbacks(on_permission=lambda _ask: asked.set(),
                                                                                 on_activity=activity.append))
        self.assertTrue(asked.wait(10))
        self.assertEqual(len(self.runner.pending_permissions("turn-1")), 1)
        self.assertTrue(self.runner.stop("turn-1"))
        thread.join(15)
        self.assertEqual(holder[0].status, "interrupted", holder[0].error)
        self.assertEqual(self.runner.pending_permissions("turn-1"), [])
        self.assertEqual(activity, ["**run_command** · echo hi"])
        self.assertTrue(self.wait_for(lambda: not any(t.name == "agy-hook" and t.is_alive() for t in threading.enumerate()), 3.0),
                        "the hook server thread was not released")
        self.assertFalse(self.runner.answer_permission("turn-1", f"{holder[0].cli_session_id}:2", allow=True))

    def test_auto_mode_answers_the_protocols_question_and_rewrites_a_long_wait(self) -> None:
        asked: list[PermissionAsk] = []
        result = self.run_turn("tool hook", TurnCallbacks(on_permission=asked.append))
        self.assertEqual(result.status, "done", result.error)
        self.assertIn("tool ran: echo hi", result.final_text or "")
        self.assertEqual(asked, [])
        question = next(m for m in self.received_of() if m.get("method") == "session/request_permission")
        self.assertEqual(question["params"]["toolCall"]["rawInput"]["CommandLine"], "echo hi")
        answer = next(m for m in self.sent_of() if m.get("id") == question["id"])
        self.assertEqual(answer["result"], {"outcome": {"outcome": "selected", "optionId": "allow"}})
        waited = self.run_turn("tool hook CMD:sleep 600; echo after", turn_id="turn-2", wake_waits=True)
        self.assertEqual(waited.status, "done", waited.error)
        self.assertIn("tool ran: zcb_rc=0; bash -c", waited.final_text or "")
        self.assertIn("echo after", waited.final_text or "")
        self.assertRegex(waited.final_text or "", r"/wake/turn-2-\d+-1\b")
        question = next(m for m in self.received_of("turn-2") if m.get("method") == "session/request_permission")
        self.assertEqual(question["params"]["toolCall"]["rawInput"]["CommandLine"], "sleep 600; echo after")
        self.assertFalse(self.runner.is_waiting("turn-2"))
        self.assertEqual(list((self.state / "wake").glob("*")), [])
        plain = self.run_turn("tool hook CMD:sleep 600", turn_id="turn-3")
        self.assertIn("tool ran: sleep 600", plain.final_text or "")

    def test_the_rewritten_wait_tells_the_model_in_the_sessions_language(self) -> None:
        from coding_wand import i18n
        zh = decide("run_command", {"CommandLine": "sleep 600"}, mode="auto", wake_file="/tmp/w")
        en = decide("run_command", {"CommandLine": "sleep 600"}, mode="auto", wake_file="/tmp/w", language="en")
        self.assertIn("已提前结束这次等待", zh["overwrite"]["CommandLine"])
        self.assertIn("this wait was ended early", en["overwrite"]["CommandLine"])
        with i18n.use("en"):
            waited = self.run_turn("tool hook CMD:sleep 600; echo after", wake_waits=True)
        self.assertEqual(waited.status, "done", waited.error)
        self.assertIn("this wait was ended early", waited.final_text or "")
        self.assertNotIn("已提前结束这次等待", waited.final_text or "")

    def test_the_rewritten_wait_names_agent_say_only_for_a_turn_that_has_the_command(self) -> None:
        from coding_wand import say_spool
        offered = decide("run_command", {"CommandLine": "sleep 600"}, mode="auto", wake_file="/tmp/w", say=True)
        plain = decide("run_command", {"CommandLine": "sleep 600"}, mode="auto", wake_file="/tmp/w")
        self.assertIn("运行 `agent-say ", offered["overwrite"]["CommandLine"])
        self.assertNotIn("agent-say", plain["overwrite"]["CommandLine"])
        for number, env in enumerate(({say_spool.SEND_ENV: str(self.cwd / "spool")}, None), 1):
            waited = self.run_turn("tool hook CMD:sleep 600; echo after", turn_id=f"turn-{number}", wake_waits=True, extra_env=env)
            self.assertEqual(waited.status, "done", waited.error)
            self.assertIn("已提前结束这次等待", waited.final_text or "")
            self.assertEqual("运行 `agent-say " in (waited.final_text or ""), env is not None, waited.final_text)

    def test_a_side_question_in_an_english_session_says_so_in_english(self) -> None:
        from coding_wand import i18n
        first = self.run_turn("ping first")
        with i18n.use("en"):
            answer = self.runner.side_question(question="what was asked?", cli_session_id=first.cli_session_id,
                                               cwd=str(self.cwd))
        self.assertIsNone(answer.error)
        self.assertIn("(Side question: this is a one-off copy", answer.text)
        self.assertNotIn("旁问：这是一次性副本", answer.text)

    def test_a_wait_that_ends_in_error_is_cleared(self) -> None:
        wake = self.state / "wake" / "t-7"
        wake.parent.mkdir(parents=True, exist_ok=True)
        wake.touch()
        client = _StubClient()
        live = self._live("t", client)
        with self.runner._lock:
            self.runner._waits["t"] = {"sleep 600; echo after": wake}
        self.assertTrue(self.runner.is_waiting("t"))
        state = ar._TurnState(turn_id="t", cwd="/work", callbacks=TurnCallbacks(), requested_model=None,
                              actual_model=None, requested_mode="auto")
        failed = {"toolCallId": "call_1", "name": "run_command", "kind": "execute", "title": "sleep 600; echo after",
                  "rawInput": {"CommandLine": "sleep 600; echo after"}, "status": "failed", "rawOutput": {"output": ""}}
        self.runner._on_update("t", live, {"sessionUpdate": "tool_call_update", **failed}, state)
        self.assertFalse(self.runner.is_waiting("t"))
        self.assertFalse(wake.exists())
        self.assertEqual(len(state.notes), 1)
        self.runner._forget_turn("t")

    def test_without_the_hook_the_protocols_question_is_asked_in_manual_mode(self) -> None:
        self.fake_env(FAKE_AGY_HOOKS_JSON=str(self.root / "no-hooks.json"))
        self.runner.permission_mode = "manual"
        asks: list[PermissionAsk] = []
        activity: list[str] = []
        current = ["turn-1"]

        def answer(ask: PermissionAsk, allow: bool) -> None:
            asks.append(ask)
            threading.Timer(0.1, lambda: self.runner.answer_permission(current[0], ask.request_id, allow=allow, note="不行")).start()

        rejected = self.run_turn("tool", TurnCallbacks(on_permission=lambda ask: answer(ask, False), on_activity=activity.append))
        self.assertEqual(rejected.status, "done", rejected.error)
        self.assertIn("tool rejected: command", rejected.final_text or "")
        self.assertEqual(activity, ["**run_command** · echo hi", "工具 run_command 已按拒绝处理"])
        self.assertEqual(len(asks), 1)
        self.assertEqual((asks[0].tool_name, asks[0].tool_input["CommandLine"], asks[0].description), ("run_command", "echo hi", "Run echo hi"))
        self.assertTrue(asks[0].request_id.startswith("call_"))
        answered = [m["result"]["outcome"] for m in self.sent_of() if "result" in m]
        self.assertEqual(answered, [{"outcome": "selected", "optionId": "deny"}])
        current[0] = "turn-2"
        allowed = self.run_turn("tool", TurnCallbacks(on_permission=lambda ask: answer(ask, True)), turn_id="turn-2")
        self.assertIn("tool ran: echo hi", allowed.final_text or "")
        current[0] = "turn-3"
        written = self.run_turn("write", TurnCallbacks(on_permission=lambda ask: answer(ask, False)), turn_id="turn-3")
        self.assertIn("wrote agy-note.txt", written.final_text or "")
        self.assertEqual(len(asks), 2)
        nobody = self.run_turn("tool", TurnCallbacks(), turn_id="turn-4")
        self.assertIn("tool rejected: command", nobody.final_text or "")

    def test_manual_mode_does_not_ask_for_the_extra_mcp_server_in_either_shape(self) -> None:
        for turn_id, lazy in (("turn-1", False), ("turn-2", True)):
            if lazy:
                self.fake_env(FAKE_AGY_LAZY_MCP="1")
            asks: list = []
            activity: list[str] = []
            result = self.run_turn("mcpsearch", TurnCallbacks(on_permission=asks.append, on_activity=activity.append),
                                   turn_id=turn_id, permission_mode="manual")
            self.assertEqual(result.status, "done", result.error)
            self.assertEqual(asks, [], lazy)
            name = "call_mcp_tool" if lazy else "mcp_atlas_atlas_search"
            self.assertIn(f"mcp {name} ran", result.final_text or "")
            shown = "atlas_search" if lazy else "mcp_atlas_atlas_search"
            self.assertIn(f"**{shown}** · 正在查询网页 `Agent Client Protocol`", activity, activity)
            self.assertFalse(any("正在执行命令" in line for line in activity), activity)

    def test_a_refused_mcp_call_is_not_pinned_on_another_mcp_call(self) -> None:
        activity: list[str] = []

        def refuse(ask: PermissionAsk) -> None:
            threading.Timer(0.2, lambda: self.runner.answer_permission("turn-1", ask.request_id, allow=False, note="不要")).start()

        result = self.run_turn("mcppair", TurnCallbacks(on_permission=refuse, on_activity=activity.append),
                               permission_mode="manual")
        self.assertEqual(result.status, "done", result.error)
        self.assertIn("mcp atlas_search ran", result.final_text or "")
        self.assertIn("mcp create_issue denied", result.final_text or "")
        self.assertIn("工具 call_mcp_tool 已按拒绝处理", activity)
        self.assertFalse(any("出错" in line for line in activity), activity)

    def test_a_hung_mcp_call_ends_the_turn_as_silence_not_as_a_background_command(self) -> None:
        self.runner.idle_timeout = 1.0
        result = self.run_turn("mcpstall")
        self.assertEqual(result.status, "failed", result.final_text)
        self.assertIn("没有任何输出", result.error or "")
        self.assertNotIn("后台命令", (result.final_text or "") + (result.error or ""))

    def test_without_the_hook_server_a_manual_turn_is_told_so(self) -> None:
        self.runner._hook_failed = True
        activity: list[str] = []
        result = self.run_turn("你好", TurnCallbacks(on_activity=activity.append, on_permission=lambda _ask: None),
                               permission_mode="manual")
        self.assertEqual(result.status, "done", result.error)
        self.assertTrue(activity and activity[0].startswith("⚠️ agy 的钩子服务没有起来"), activity)
        quiet: list[str] = []
        self.run_turn("你好", TurnCallbacks(on_activity=quiet.append), turn_id="turn-2", permission_mode="auto")
        self.assertEqual(quiet, [])

    def test_a_wait_set_up_with_a_message_queued_behind_the_running_prompt_ends_at_once(self) -> None:
        live = self._live("queued", _StubClient(), wake_waits=True)
        wake_dir = self.runner.logs_dir.parent / "wake"

        def ask(step: int) -> dict:
            return self.runner._hook_request({"conversationId": "c-queued", "stepIdx": step,
                                             "toolCall": {"name": "run_command", "args": {"CommandLine": "sleep 600"}}})

        def woken() -> bool:
            return any(wake_dir.glob("queued-*"))

        live.outstanding, live.prompt_numbers = [11], {11: 1}
        self.assertIn("overwrite", ask(1))
        time.sleep(ar.WAKE_SETTLE_SECONDS + 0.4)
        self.assertFalse(woken())
        self.runner._end_waits("queued")
        live.outstanding, live.prompt_numbers = [11, 12], {11: 1, 12: 2}
        self.assertIn("overwrite", ask(2))
        self.assertTrue(self.wait_for(woken, 3))
        self.runner._end_waits("queued")
        self.assertIn("overwrite", ask(3))
        time.sleep(ar.WAKE_SETTLE_SECONDS + 0.4)
        self.assertFalse(woken())
        self.runner._end_waits("queued")

    def test_the_same_step_asked_twice_by_two_hook_groups_is_asked_of_the_person_once(self) -> None:
        asks: list[PermissionAsk] = []
        live = self._live("twice", _StubClient(), permission_mode="manual", callbacks=TurnCallbacks(on_permission=asks.append))
        request = {"conversationId": "c-twice", "stepIdx": 5, "toolCall": {"name": "run_command", "args": {"CommandLine": "rm -rf build"}}}
        replies: list[dict] = []
        threads = [threading.Thread(target=lambda: replies.append(self.runner._hook_request(request))) for _ in range(2)]
        for thread in threads:
            thread.start()
        self.assertTrue(self.wait_for(lambda: len(asks) == 1 and len(live.hook_waiters.get("c-twice:5", [])) == 2))
        time.sleep(0.1)
        self.assertEqual(len(asks), 1)
        self.assertTrue(self.runner.answer_permission("twice", "c-twice:5", allow=True))
        for thread in threads:
            thread.join(5)
        self.assertEqual(replies, [{"decision": "auto_approve"}, {"decision": "auto_approve"}])
        self.assertEqual(self.runner._hook_request(request), {"decision": "auto_approve"})
        self.assertEqual(len(asks), 1)
        other = {**request, "stepIdx": 6}
        threading.Thread(target=lambda: self.runner._hook_request(other), daemon=True).start()
        self.assertTrue(self.wait_for(lambda: len(asks) == 2))
        self.assertTrue(self.runner.answer_permission("twice", "c-twice:6", allow=False, note="不行"))
        self.assertTrue(self.wait_for(lambda: live.hook_verdicts.get("c-twice:6") == {"decision": "deny", "reason": "不行"}))
        different = {**request, "toolCall": {"name": "run_command", "args": {"CommandLine": "rm -rf /"}}}
        stepless = [{"conversationId": "c-twice", "toolCall": {"name": "run_command", "args": {"CommandLine": line}}} for line in ("make", "make clean")]
        for number, call in enumerate((different, *stepless), start=3):
            answers: list[dict] = []
            threads = [threading.Thread(target=lambda: answers.append(self.runner._hook_request(call)), daemon=True) for _ in range(2)]
            for thread in threads:
                thread.start()
            self.assertTrue(self.wait_for(lambda: len(asks) == number), (number, len(asks)))
            self.assertEqual(asks[-1].tool_input, call["toolCall"]["args"])
            self.assertTrue(self.runner.answer_permission("twice", asks[-1].request_id, allow=False, note="不行"))
            for thread in threads:
                thread.join(5)
            self.assertEqual(answers, [{"decision": "deny", "reason": "不行"}] * 2, number)
        self.assertEqual(len({ask.request_id for ask in asks}), 5)
        self.assertEqual(self.runner._hook_request(request), {"decision": "auto_approve"})
        self.runner._forget_turn("twice")

    def test_a_permission_question_without_known_options_is_answered_with_an_error(self) -> None:
        client = _StubClient()
        live = self._live("odd", client, permission_mode="auto")
        message = {"jsonrpc": "2.0", "id": "7", "method": "session/request_permission", "params": {
            "sessionId": "c-odd", "toolCall": {"toolCallId": "call_1", "name": "run_command", "rawInput": {"CommandLine": "ls"}},
            "options": [{"optionId": "x", "kind": "weird"}]}}
        with self.assertLogs("coding_wand.antigravity_runner", level="WARNING") as logged:
            self.runner._on_permission_request("odd", live, message)
        self.assertIn("offers no allow option", logged.output[0])
        self.assertEqual(client.sent[-1]["id"], "7")
        self.assertEqual(client.sent[-1]["error"]["code"], -32602)
        message["params"]["options"] = [{"optionId": "y", "kind": "allow_always"}, {"optionId": "n", "kind": "reject_always"}]
        self.runner._on_permission_request("odd", live, message)
        self.assertEqual(client.sent[-1]["result"], {"outcome": {"outcome": "selected", "optionId": "y"}})
        live.stop_requested = True
        self.runner._on_permission_request("odd", live, message)
        self.assertEqual(client.sent[-1]["result"], {"outcome": {"outcome": "cancelled"}})
        self.runner._forget_turn("odd")

    def test_stop_answers_an_open_protocol_question_cancelled(self) -> None:
        self.fake_env(FAKE_AGY_HOOKS_JSON=str(self.root / "no-hooks.json"))
        self.runner.permission_mode = "manual"
        asked = threading.Event()
        thread, holder = self.run_in_background("tool", callbacks=TurnCallbacks(on_permission=lambda _ask: asked.set()))
        self.assertTrue(asked.wait(10))
        self.assertTrue(self.runner.stop("turn-1"))
        thread.join(15)
        self.assertEqual(holder[0].status, "interrupted", holder[0].error)
        answered = [m["result"]["outcome"] for m in self.sent_of() if "result" in m]
        self.assertEqual(answered, [{"outcome": "cancelled"}])
        self.assertEqual(self.runner.pending_permissions("turn-1"), [])

    def test_a_subagents_tool_calls_follow_this_turns_policy(self) -> None:
        auto = self.run_turn("subagent hook")
        self.assertEqual(auto.status, "done", auto.error)
        self.assertIn("subagent hook: auto_approve", auto.final_text or "")
        self.assertTrue((self.cwd / "agy-sub.txt").is_file())
        self.assertEqual((auto.subagents.total, auto.subagents.running, auto.subagents.reported), (1, 0, 1))
        self.assertEqual(auto.subagents.text(), "子 agent 1（已汇报 1 · worker · gemini-flash-worker-agy）")
        (self.cwd / "agy-sub.txt").unlink()
        self.runner.permission_mode = "manual"
        asks: list[PermissionAsk] = []

        def on_permission(ask: PermissionAsk) -> None:
            asks.append(ask)
            threading.Timer(0.1, lambda: self.runner.answer_permission("turn-2", ask.request_id, allow=False, note="不行")).start()

        manual = self.run_turn("subagent hook", TurnCallbacks(on_permission=on_permission), turn_id="turn-2")
        self.assertEqual(manual.status, "done", manual.error)
        self.assertIn("subagent hook: deny", manual.final_text or "")
        self.assertFalse((self.cwd / "agy-sub.txt").exists())
        self.assertEqual([ask.tool_name for ask in asks], ["write_file"])
        self.assertNotEqual(asks[0].request_id.split(":")[0], manual.cli_session_id)
        with self.runner._lock:
            self.assertEqual(self.runner._conversations, {})

    def test_an_unknown_conversation_is_adopted_by_the_live_turn_on_its_workspace(self) -> None:
        asks: list[PermissionAsk] = []
        live = self._live("parent", _StubClient(), permission_mode="manual", callbacks=TurnCallbacks(on_permission=asks.append))
        other = self._live("elsewhere", _StubClient(), permission_mode="auto")
        other.cwd = str(self.root / "other")
        request = {"conversationId": "sub-1", "stepIdx": 2, "workspacePaths": [str(self.cwd)],
                   "toolCall": {"name": "write_file", "args": {"Path": str(self.cwd / "x.txt"), "Content": "x"}}}
        replies: list[dict] = []
        threading.Thread(target=lambda: replies.append(self.runner._hook_request(request)), daemon=True).start()
        self.assertTrue(self.wait_for(lambda: len(asks) == 1))
        self.assertEqual(asks[0].request_id, "sub-1:2")
        with self.runner._lock:
            self.assertEqual(self.runner._conversations.get("sub-1"), "parent")
        self.assertEqual(live.subagent_ids, ["sub-1"])
        self.assertTrue(self.runner.answer_permission("parent", "sub-1:2", allow=True))
        self.assertTrue(self.wait_for(lambda: replies == [{"decision": "auto_approve"}]))
        self.assertEqual(self.runner._hook_request({**request, "stepIdx": 3, "toolCall": {"name": "view_file", "args": {}}}),
                         {"decision": "auto_approve"})
        self.assertEqual(self.runner._hook_request({"conversationId": "stranger", "stepIdx": 1, "workspacePaths": ["/nowhere"],
                                                    "toolCall": {"name": "write_file", "args": {}}}), {"decision": "allow"})
        self.runner._forget_turn("parent")
        with self.runner._lock:
            self.assertNotIn("sub-1", self.runner._conversations)
        self.runner._forget_turn("elsewhere")

    def test_a_hook_call_racing_the_turns_end_is_refused_not_asked(self) -> None:
        self.addCleanup(setattr, ar, "PERMISSION_TIMEOUT_SECONDS", ar.PERMISSION_TIMEOUT_SECONDS)
        ar.PERMISSION_TIMEOUT_SECONDS = 0.3
        asks: list[PermissionAsk] = []

        def hook(turn_id: str, command: str) -> dict:
            return self.runner._hook_request({"conversationId": f"c-{turn_id}", "stepIdx": 3,
                                              "toolCall": {"name": "run_command", "args": {"CommandLine": command}}})

        original = ar.decide

        def decide_as_the_turn_ends(*args, **kwargs):
            self.runner._forget_turn(current[0])
            return original(*args, **kwargs)

        current = ["asked"]
        self._live("asked", _StubClient(), permission_mode="manual", callbacks=TurnCallbacks(on_permission=asks.append), wake_waits=True)
        with mock.patch.object(ar, "decide", decide_as_the_turn_ends):
            self.assertEqual(hook("asked", "rm -rf build"), {"decision": "deny", "reason": NOBODY_ANSWERED})
            self.assertEqual(asks, [])
            current[0] = "waited"
            self._live("waited", _StubClient(), permission_mode="auto", wake_waits=True)
            self.assertEqual(hook("waited", "sleep 600; echo after"), {"decision": "deny", "reason": NOBODY_ANSWERED})
        self._live("stopping", _StubClient(), permission_mode="manual", callbacks=TurnCallbacks(on_permission=asks.append),
                   stop_requested=True)
        self.assertEqual(hook("stopping", "rm -rf build"), {"decision": "deny", "reason": NOBODY_ANSWERED})
        self.assertEqual(asks, [])
        with self.runner._lock:
            self.assertEqual((self.runner._permissions, self.runner._waits), ({}, {}))
        self.runner._forget_turn("stopping")

    def test_a_conversation_that_is_not_ours_is_left_to_agy(self) -> None:
        self.runner._ensure_hook_server()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.connect(str(self.state / "agy-hook.sock"))
            client.sendall(json.dumps({"conversationId": "someone-elses", "toolCall": {"name": "run_command", "args": {}},
                                       "stepIdx": 1}).encode() + b"\n")
            client.settimeout(5)
            reply = json.loads(client.makefile("rb").readline())
        self.assertEqual(reply, {"decision": "allow"})
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.connect(str(self.state / "agy-hook.sock"))
            client.sendall(b"not json\n")
            client.settimeout(5)
            self.assertEqual(json.loads(client.makefile("rb").readline()), {"decision": "allow"})

    def test_closing_the_hook_server_ends_the_thread_that_waits_for_connections(self) -> None:
        server = ar.HookServer(self.state / "ends.sock", lambda request: {"decision": "ask"})
        server.start()
        thread = server._thread
        assert thread is not None
        self.assertTrue(thread.is_alive())
        server.close()
        thread.join(10)
        self.assertFalse(thread.is_alive(), "the accept thread outlived close()")
        self.assertFalse((self.state / "ends.sock").exists())
        server.close()

    def test_a_large_hook_request_reaches_the_handler(self) -> None:
        sizes: list[int] = []
        server = ar.HookServer(self.state / "big.sock", lambda request: (sizes.append(len(request["toolCall"]["args"]["Content"])),
                                                                          {"decision": "ask"})[1])
        server.start()
        self.addCleanup(server.close)
        payload = json.dumps({"conversationId": "c", "stepIdx": 3, "toolCall": {
            "name": "write_file", "args": {"Path": "/w/big.txt", "Content": "x" * 2_000_000}}})
        completed = subprocess.run([sys.executable, agy_hook.__file__, str(self.state / "big.sock")], input=payload,
                                   capture_output=True, text=True, timeout=60,
                                   env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")})
        self.assertEqual(json.loads(completed.stdout), {"decision": "ask"})
        self.assertEqual(sizes, [2_000_000])

    @unittest.skipUnless(Path("/proc/self/stat").exists(), "process groups and /proc")
    def test_what_the_cli_leaves_in_its_process_group_does_not_outlive_the_turn(self) -> None:
        pids = self.root / "leftover.pids"
        self.fake_env(FAKE_LEFTOVER=str(pids))
        result = self.run_turn("你好")
        leftovers = [int(pid) for pid in pids.read_text().split()]
        for pid in leftovers:
            self.addCleanup(lambda pid=pid: alive(pid) and os.kill(pid, 9))
        self.assertEqual(result.status, "done", result.error)
        self.assertTrue(leftovers)
        for pid in leftovers:
            self.assertTrue(gone_within(pid, 3), "a process the CLI left in its group outlived the turn")

    @unittest.skipIf(os.name == "nt", "a process of another session holding the pipes (POSIX)")
    def test_a_process_of_another_session_holding_the_pipes_does_not_hold_the_turn(self) -> None:
        baseline = self.run_turn("你好", turn_id="turn-0")
        pids = self.root / "holder.pids"
        self.fake_env(FAKE_PIPE_HOLDER=str(pids))
        started = time.monotonic()
        thread, holder = self.run_in_background("你好")
        thread.join(15)
        seconds = time.monotonic() - started
        leftovers = [int(pid) for pid in pids.read_text().split()] if pids.exists() else []
        for pid in leftovers:
            self.addCleanup(lambda pid=pid: alive(pid) and os.kill(pid, 9))
        self.assertTrue(holder, f"the turn had not returned after {seconds:.1f} s")
        self.assertLess(seconds, 8, "the turn waited for the process holding its pipes")
        result = holder[0]
        self.assertEqual((result.status, result.final_text, result.error),
                         (baseline.status, baseline.final_text, baseline.error))
        self.assertEqual(len(leftovers), 1)
        self.assertTrue(alive(leftovers[0]), "a process of another session was killed; only the CLI's group may be")


    ORCHESTRATOR = "gemini-pro-orchestrator-g1-pro"

    def test_an_orchestrator_turn_waits_for_its_workers_and_returns_their_summary(self) -> None:
        progress: list[str] = []
        activity: list[str] = []
        statuses: list = []
        result = self.run_turn("workers 3", TurnCallbacks(on_progress=progress.append, on_activity=activity.append,
                                                           on_status=statuses.append),
                               model=self.ORCHESTRATOR, effort="high")
        self.assertEqual(result.status, "done", result.error)
        self.assertIn("Launched 3 worker(s)", result.final_text or "")
        self.assertIn("All 3 worker(s) reported: wrote w1.txt; wrote w2.txt; wrote w3.txt", result.final_text or "")
        self.assertTrue(result.final_text.index("Launched") < result.final_text.index("All 3"))
        self.assertEqual(result.final_text.count("1 of 3 worker(s) reported"), 1)
        self.assertEqual(sorted(path.name for path in self.cwd.glob("w*.txt")), ["w1.txt", "w2.txt", "w3.txt"])
        self.assertEqual((result.actual_model, result.effort), (self.ORCHESTRATOR, None))
        self.assertEqual(self.config_of(), [("model", self.ORCHESTRATOR)])
        summary = result.subagents
        self.assertEqual((summary.total, summary.running, summary.reported, summary.unreported, summary.completed), (3, 0, 3, 0, 0))
        self.assertEqual(summary.roles, ("Writer 1", "Writer 2", "Writer 3"))
        self.assertEqual(summary.models, ("gemini-flash-worker-agy",))
        self.assertTrue(any(status.subagents and status.subagents.running == 3 for status in statuses))
        self.assertTrue(any("1 of 3 worker(s) reported; waiting for the rest." in text for text in progress), progress)
        self.assertFalse(any(text.startswith("All 3") for text in progress))
        self.assertTrue(any("**run_command** · ls" in line for line in activity))
        self.assertEqual(result.num_turns, 6 if self.HOLD else 5 + 4)
        with self.runner._lock:
            self.assertEqual(self.runner._conversations, {})

    def test_plain_delegation_waits_for_the_sub_agents_report(self) -> None:
        result = self.run_turn("delegate", model="gemini-3.8-flash", effort="low")
        self.assertEqual(result.status, "done", result.error)
        self.assertIn("All 1 worker(s) reported: wrote w1.txt", result.final_text or "")
        self.assertEqual((result.actual_model, result.effort), ("gemini-3.8-flash-low", "low"))
        self.assertEqual((result.subagents.total, result.subagents.reported), (1, 1))

    def test_after_the_response_auto_mode_approves_and_manual_mode_still_asks(self) -> None:
        live = self._live("after", _StubClient(), permission_mode="auto", wake_waits=True)
        command = {"conversationId": "c-after", "stepIdx": 4, "toolCall": {"name": "run_command", "args": {"CommandLine": "sleep 600"}}}
        self.assertEqual(self.runner._hook_request(command)["decision"], "allow")
        self.runner._end_waits("after")
        live.after_response = True
        self.assertEqual(self.runner._hook_request({**command, "stepIdx": 5}), {"decision": "auto_approve"})
        worker = {"conversationId": "w-1", "stepIdx": 2, "workspacePaths": [str(self.cwd)],
                  "toolCall": {"name": "write_file", "args": {"Path": "x"}}}
        self.assertEqual(self.runner._hook_request(worker), {"decision": "auto_approve"})
        self.runner._forget_turn("after")
        asks: list[PermissionAsk] = []
        manual = self._live("asking", _StubClient(), permission_mode="manual", callbacks=TurnCallbacks(on_permission=asks.append))
        manual.after_response = True
        replies: list[dict] = []
        threading.Thread(target=lambda: replies.append(self.runner._hook_request({**command, "conversationId": "c-asking"})),
                         daemon=True).start()
        self.assertTrue(self.wait_for(lambda: len(asks) == 1))
        self.assertTrue(self.runner.answer_permission("asking", asks[0].request_id, allow=True))
        self.assertTrue(self.wait_for(lambda: replies == [{"decision": "auto_approve"}]))
        self.runner._forget_turn("asking")

    def test_manual_mode_asks_about_each_workers_write_and_a_denial_reaches_the_worker(self) -> None:
        self.runner.permission_mode = "manual"
        asks: list[PermissionAsk] = []

        def on_permission(ask: PermissionAsk) -> None:
            asks.append(ask)
            allow = not (ask.tool_name == "write_file" and str(ask.tool_input.get("Path", "")).endswith("w1.txt"))
            threading.Timer(0.05, lambda: self.runner.answer_permission(
                "turn-1", ask.request_id, allow=allow, note="" if allow else "不要写 w1")).start()

        result = self.run_turn("workers 2", TurnCallbacks(on_permission=on_permission), model=self.ORCHESTRATOR)
        self.assertEqual(result.status, "done", result.error)
        self.assertFalse((self.cwd / "w1.txt").exists())
        self.assertTrue((self.cwd / "w2.txt").is_file())
        self.assertIn("w1.txt not written: denied by the hook: 不要写 w1", result.final_text or "")
        self.assertEqual([ask.tool_name for ask in asks], ["write_file", "write_file", "run_command"])
        self.assertTrue(all(ask.request_id.split(":")[0] != result.cli_session_id for ask in asks[:2]))
        self.assertEqual(result.subagents.reported, 2)

    def test_the_wait_ends_at_the_idle_limit_and_says_who_never_reported(self) -> None:
        self.runner.idle_timeout = 1.5
        result = self.run_turn("workers 2 silent")
        self.assertEqual(result.status, "done", result.error)
        self.assertIn("1 of 2 worker(s) reported", result.final_text or "")
        self.assertIn("1 秒没有任何动静，还有 1 个 worker 没有汇报，这一轮先收尾。", result.final_text or "")
        self.assertEqual((result.subagents.reported, result.subagents.unreported, result.subagents.running), (1, 1, 0))

    def test_the_wait_ends_at_the_total_limit(self) -> None:
        self.runner.total_timeout = 4.0
        self.runner.idle_timeout = 60.0
        started = time.monotonic()
        result = self.run_turn("workers 2 silent")
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(result.status, "done", result.error)
        self.assertIn("到了这一轮的总时限，还有 1 个 worker 没有汇报", result.final_text or "")

    def test_stop_during_the_wait_ends_the_turn_as_interrupted(self) -> None:
        activity: list[str] = []
        thread, holder = self.run_in_background("workers 2 silent", callbacks=TurnCallbacks(on_activity=activity.append))
        self.assertTrue(self.wait_for(lambda: self.parent_answered_first(activity)))
        self.assertTrue(self.wait_for(lambda: (self.cwd / "w2.txt").exists()))
        self.assertTrue(self.runner.stop("turn-1"))
        thread.join(15)
        result = holder[0]
        self.assertEqual(result.status, "interrupted", result.error)
        self.assertEqual((result.subagents.reported, result.subagents.stopped, result.subagents.running), (1, 1, 0))
        self.assertIn("session/cancel", self.methods_of())

    def test_a_message_during_the_wait_is_a_new_prompt_and_the_wait_goes_on(self) -> None:
        self.fake_env(FAKE_AGY_WORKER_SECONDS="0.8")
        activity: list[str] = []
        thread, holder = self.run_in_background("workers 2", callbacks=TurnCallbacks(on_activity=activity.append))
        self.assertTrue(self.wait_for(lambda: self.parent_answered_first(activity)))
        self.assertTrue(self.runner.send_input("turn-1", "顺便说一句"))
        thread.join(30)
        result = holder[0]
        self.assertEqual(result.status, "done", result.error)
        self.assertIn("完成：顺便说一句", result.final_text or "")
        self.assertIn("All 2 worker(s) reported", result.final_text or "")
        self.assertEqual([m["method"] for m in self.sent_of() if m.get("method") == "session/prompt"], ["session/prompt"] * 2)

    def test_without_a_readable_transcript_the_wait_degrades_to_the_hooks_reports(self) -> None:
        self.addCleanup(setattr, ar, "REPORT_SETTLE_SECONDS", ar.REPORT_SETTLE_SECONDS)
        ar.REPORT_SETTLE_SECONDS = 1.0
        for mode in ("none", "garbled"):
            with self.subTest(mode=mode):
                runner_env = self.runner.build_env
                self.fake_env(FAKE_AGY_TRANSCRIPT=mode)
                result = self.run_turn("workers 2", turn_id=f"turn-{mode}")
                self.runner.build_env = runner_env
                self.assertEqual(result.status, "done", result.error)
                self.assertTrue((result.final_text or "").startswith("Launched 2 worker(s); waiting for their reports."))
                if self.AFTER_RESPONSE or self.HOLD:
                    self.assertEqual((result.final_text or "").count("All 2 worker(s) reported"), 1)
                    self.assertNotIn("没能从 agy 的记录文件里读出来", result.final_text or "")
                else:
                    self.assertIn("没能从 agy 的记录文件里读出来", result.final_text or "")
                    self.assertNotIn("All 2", result.final_text or "")
                self.assertEqual((result.subagents.total, result.subagents.reported), (2, 2))

    def test_a_worker_of_an_ended_turn_is_refused_and_a_stranger_left_to_agy(self) -> None:
        self.addCleanup(setattr, ar, "ENDED_WORKER_GRACE_SECONDS", ar.ENDED_WORKER_GRACE_SECONDS)
        live = self._live("gone", _StubClient(), permission_mode="auto")
        request = {"conversationId": "w-9", "stepIdx": 2, "workspacePaths": [str(self.cwd)],
                   "toolCall": {"name": "write_file", "args": {"Path": str(self.cwd / "late.txt")}}}
        self.assertEqual(self.runner._hook_request(request), {"decision": "allow"})
        self.assertEqual(live.subagent_ids, ["w-9"])
        report = {**request, "toolCall": {"name": "send_message", "args": {"Recipient": "c-gone", "Message": "done"}}}
        self.assertEqual(self.runner._hook_request(report), {"decision": "auto_approve"})
        self.runner._forget_turn("gone")
        self.assertEqual(self.runner._hook_request(request), {"decision": "deny", "reason": ar.WORKER_TURN_ENDED})
        stranger = {**request, "conversationId": "terminal-1", "workspacePaths": ["/elsewhere"]}
        self.assertEqual(self.runner._hook_request(stranger), {"decision": "allow"})
        self.assertEqual(self.runner._hook_request({**stranger, "workspacePaths": [str(self.cwd)]}), {"decision": "allow"})
        with self.runner._lock:
            self.runner._ended_workers["w-9"] = (time.monotonic() - 1, "c-gone")
        self.assertEqual(self.runner._hook_request(request), {"decision": "allow"})

    def test_reports_the_transcript_does_not_show_are_ordered_by_the_clock(self) -> None:
        live = self._live("clock", _StubClient())
        state = ar._TurnState(turn_id="clock", cwd=str(self.cwd), callbacks=TurnCallbacks(), requested_model=None,
                              actual_model=None, requested_mode="auto")
        state.spawned, state.starts = 1, {"c1": 1}
        live.reported["w-1"] = time.monotonic()
        live.reported_at["w-1"] = 1_800_000_000.4
        planner = lambda index, at, tools=(): ar._Planner(index=index, text="x", tools=tools, counts={}, at=at)
        state.view = ar._ParentView(planners=(planner(5, 1_800_000_000),), created=(), reports={"p": 3})
        self.assertIsNone(self.runner._wait_verdict(live, state, quiet=0.0))
        state.view = ar._ParentView(planners=(planner(9, 1_800_000_007, ({"name": "swarm"},)),), created=(), reports={})
        self.assertIsNone(self.runner._wait_verdict(live, state, quiet=0.0))
        state.view = ar._ParentView(planners=(planner(11, 1_800_000_009),), created=(), reports={})
        self.assertEqual(self.runner._wait_verdict(live, state, quiet=0.0), "done")
        state.view = ar._ParentView(planners=(planner(11, None),), created=(), reports={})
        self.assertIsNone(self.runner._wait_verdict(live, state, quiet=1.0))
        self.assertEqual(self.runner._wait_verdict(live, state, quiet=ar.REPORT_SETTLE_SECONDS), "done")
        self.runner._forget_turn("clock")


    def _state(self, turn_id: str) -> ar._TurnState:
        return ar._TurnState(turn_id=turn_id, cwd=str(self.cwd), callbacks=TurnCallbacks(), requested_model=None,
                             actual_model=None, requested_mode="auto")

    def _parent_transcript(self, session: str, steps: list[dict]) -> Path:
        path = self.agy_home / "brain" / session / ".system_generated" / "logs" / "transcript_full.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write("".join(json.dumps(step) + "\n" for step in steps))
        return path

    def test_a_same_directory_stranger_is_not_refused_after_the_turn(self) -> None:
        self._live("own", _StubClient())
        terminal = {"conversationId": "terminal-7", "stepIdx": 1, "workspacePaths": [str(self.cwd)],
                    "toolCall": {"name": "write_file", "args": {"Path": str(self.cwd / "mine.txt")}}}
        self.assertEqual(self.runner._hook_request(terminal), {"decision": "allow"})
        self.runner._forget_turn("own")
        self.assertEqual(self.runner._hook_request(terminal), {"decision": "allow"})

    def test_a_follow_up_that_never_answers_during_the_wait_hits_the_idle_limit(self) -> None:
        self.runner.idle_timeout = 1.5
        activity: list[str] = []
        thread, holder = self.run_in_background("workers 2 silent", callbacks=TurnCallbacks(on_activity=activity.append))
        self.assertTrue(self.wait_for(lambda: self.parent_answered_first(activity)))
        self.assertTrue(self.runner.send_input("turn-1", "hang"))
        thread.join(12)
        self.assertFalse(thread.is_alive())
        if self.HOLD:
            self.assertEqual(holder[0].status, "done", holder[0].error)
            self.assertIn("个 worker 没有汇报，这一轮先收尾", holder[0].final_text or "")
        else:
            self.assertEqual(holder[0].status, "failed")
            self.assertIn("没有任何输出", holder[0].error or "")

    def test_an_answer_begun_in_the_reports_own_second_ends_on_the_quiet_spell(self) -> None:
        live = self._live("second", _StubClient())
        state = self._state("second")
        state.spawned, state.starts = 1, {"c1": 1}
        live.reported["w-1"], live.reported_at["w-1"] = time.monotonic(), 1_800_000_000.6
        state.view = ar._ParentView(planners=(ar._Planner(index=4, text="x", tools=(), counts={}, at=1_800_000_000),),
                                    created=(), reports={})
        self.assertIsNone(self.runner._wait_verdict(live, state, quiet=1.0))
        self.assertEqual(self.runner._wait_verdict(live, state, quiet=ar.REPORT_SETTLE_SECONDS), "done")
        self.runner._forget_turn("second")

    def test_two_turns_in_one_directory_each_count_their_own_workers(self) -> None:
        first = self._live("first", _StubClient())
        second = self._live("second", _StubClient())
        write = {"conversationId": "w-of-second", "stepIdx": 2, "workspacePaths": [str(self.cwd)],
                 "toolCall": {"name": "write_file", "args": {"Path": "x"}}}
        report = {**write, "stepIdx": 3, "toolCall": {"name": "send_message", "args": {"Message": "done"}}}
        self.runner._hook_request(write)
        self.runner._hook_request(report)
        self.assertIn("w-of-second", first.reported)
        first_state = self._state("first")
        first_state.view = ar._ParentView(planners=(), created=("w-of-first",), reports={})
        self.assertEqual(self.runner._reported(first, first_state), set())
        self._parent_transcript("c-second", [{"step_index": 1, "type": "GENERIC",
                                              "content": 'Created the following subagent:\n{"conversationId": "w-of-second"}'}])
        second_state = self._state("second")
        self.runner._follow("second", second, second_state)
        with self.runner._lock:
            self.assertEqual(self.runner._conversations.get("w-of-second"), "second")
        self.assertEqual((list(second.reported), list(first.reported), first.subagent_ids), (["w-of-second"], [], []))
        self.runner._forget_turn("first")
        self.runner._forget_turn("second")

    def test_a_new_turn_on_the_same_session_takes_its_workers_back(self) -> None:
        self._live("before", _StubClient())
        self.runner._hook_request({"conversationId": "w-5", "stepIdx": 3, "workspacePaths": [str(self.cwd)],
                                   "toolCall": {"name": "send_message", "args": {"Recipient": "c-before", "Message": "done"}}})
        self.runner._forget_turn("before")
        stray = {"conversationId": "w-5", "stepIdx": 2, "workspacePaths": [str(self.cwd)],
                 "toolCall": {"name": "write_file", "args": {"Path": "x"}}}
        self.assertEqual(self.runner._hook_request(stray)["decision"], "deny")
        client = types.SimpleNamespace(initialize=lambda timeout: {},
                                       request=lambda method, params, timeout: {"sessionId": "c-before", "configOptions": []})
        process = types.SimpleNamespace(stdin=None, pid=0, poll=lambda: None, returncode=None)
        again = ar._Live(process=process, cwd=str(self.cwd), permission_mode="auto", callbacks=TurnCallbacks(),
                         wake_waits=False, client=client)
        with self.runner._lock:
            self.runner._turns["after"] = again
        self.runner._open_session("after", again, "c-before", None, None, self._state("after"))
        self.assertEqual(self.runner._hook_request(stray), {"decision": "allow"})
        self.runner._forget_turn("after")

    def test_an_ordinary_turn_parses_no_transcript_and_a_wait_reads_only_what_is_new(self) -> None:
        first = self.run_turn("你好")
        session = first.cli_session_id
        old = [{"step_index": 1000 + n, "type": "PLANNER_RESPONSE", "content": f"old answer {n}"} for n in range(3000)]
        self._parent_transcript(session, old)
        parsed: list[str] = []
        real_loads = json.loads

        def counting(text, *args, **kwargs):
            parsed.append(text if isinstance(text, str) else text.decode("utf-8", "replace"))
            return real_loads(text, *args, **kwargs)

        with mock.patch.object(ar.json, "loads", side_effect=counting):
            plain = self.run_turn("再说一句", turn_id="turn-2", cli_session_id=session)
            self.assertEqual(plain.status, "done", plain.error)
            during = [text for text in parsed if "old answer" in text]
            parsed.clear()
            waited = self.run_turn("delegate", turn_id="turn-3", cli_session_id=session)
        self.assertEqual(waited.status, "done", waited.error)
        self.assertIn("All 1 worker(s) reported", waited.final_text or "")
        self.assertLessEqual(len(during), 1)
        self.assertLessEqual(len([text for text in parsed if "old answer" in text]), 1)

    def test_steps_acp_delivered_are_not_taken_again(self) -> None:
        path = self._parent_transcript("c-anchor", [
            {"step_index": 1, "type": "PLANNER_RESPONSE", "content": "An earlier answer."},
            {"step_index": 2, "type": "PLANNER_RESPONSE", "input_tokens": 5, "output_tokens": 1,
             "tool_calls": [{"name": "invoke_subagent", "args": {"Role": "w"}}]},
            {"step_index": 3, "type": "PLANNER_RESPONSE", "input_tokens": 5, "output_tokens": 1},
        ])
        state = self._state("anchor")
        state.texts = ["An earlier answer."]
        state.spawned, state.starts = 1, {"c1": 1}
        state.tail = ar._TranscriptTail(path, from_start=True)
        state.cover(0.0, time.time())
        state.harvest(state.tail.view(), live_prompt=False)
        self.assertEqual((state.late_spawned, state.calls, state.late_texts, state.workers_started()), (0, 0, [], 1))
        now = int(time.time())
        stamp = lambda seconds: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))
        self._parent_transcript("c-anchor", [
            {"step_index": 4, "type": "PLANNER_RESPONSE", "content": "Worker 1 reported.", "created_at": stamp(now + 10)},
            {"step_index": 5, "type": "PLANNER_RESPONSE", "content": "Answer to the follow-up.", "created_at": stamp(now + 20)},
        ])
        state.seen.add("Answer to the follow-up.")
        state.cover(now + 15, now + 21)
        state.harvest(state.tail.view(), live_prompt=False)
        self.assertEqual(state.late_texts, ["Worker 1 reported."])

    def test_a_follow_up_during_the_wait_answered_mid_sentence_stays_whole(self) -> None:
        self.fake_env(FAKE_AGY_WORKER_SECONDS="1.0")
        activity: list[str] = []
        thread, holder = self.run_in_background("workers 2", callbacks=TurnCallbacks(on_activity=activity.append))
        self.assertTrue(self.wait_for(lambda: self.parent_answered_first(activity)))
        self.assertTrue(self.runner.send_input("turn-1", "midanswer"))
        time.sleep(0.3)
        self.assertTrue(self.runner.send_input("turn-1", "第三句"))
        thread.join(30)
        result = holder[0]
        self.assertEqual(result.status, "done", result.error)
        text = result.final_text or ""
        self.assertIn("这句话说到一半，后半句也说完了。\n\n还有第二段。", text)
        self.assertIn("完成：第三句", text)
        self.assertIn("All 2 worker(s) reported", text)
        self.assertEqual(text.count("All 2 worker(s) reported"), 1)

    def test_a_worker_is_linked_to_its_parent_by_its_reports_recipient(self) -> None:
        parent = self._live("parent", _StubClient(), permission_mode="manual")
        parent.cwd = str(self.root / "elsewhere")
        report = {"conversationId": "w-5", "stepIdx": 6, "workspacePaths": [str(self.cwd)], "modelName": "gemini-flash-worker-agy",
                  "toolCall": {"name": "send_message", "args": {"Recipient": "c-parent", "Message": "done"}}}
        self.assertEqual(self.runner._hook_request(report), {"decision": "auto_approve"})
        self.assertEqual(list(parent.reported), ["w-5"])
        self.assertEqual((parent.subagent_ids, parent.worker_models, parent.observed_model), (["w-5"], ["gemini-flash-worker-agy"], None))
        self.runner._forget_turn("parent")


    BG_ANSWER = "The command is running in the background; I will report when it finishes."
    BG_DONE = "The background command finished and printed: done"
    BG_WAITING = "还有 1 个后台命令在跑"

    def test_a_background_command_holds_the_turn_until_the_model_answers_its_end(self) -> None:
        activity: list[str] = []
        progress: list[str] = []
        started = time.monotonic()
        result = self.run_turn("bg 0.8", TurnCallbacks(on_activity=activity.append, on_progress=progress.append))
        self.assertEqual(result.status, "done", result.error)
        self.assertGreaterEqual(time.monotonic() - started, 0.8)
        text = result.final_text or ""
        self.assertTrue(text.startswith(self.BG_ANSWER), text)
        self.assertIn(self.BG_DONE, text)
        self.assertEqual(text.count(self.BG_DONE), 1)
        self.assertEqual(any(self.BG_WAITING in line for line in activity), not self.HOLD, activity)
        self.assertNotIn("没有跑完", text)
        self.assertIsNone(result.subagents)
        self.assertEqual(result.num_turns, 2 if self.HOLD else 2 + 1)
        transcript = self.runner.transcript_path(result.cli_session_id)
        ended = [json.loads(line) for line in transcript.read_text(encoding="utf-8").splitlines() if "finished with result" in line]
        self.assertEqual(len(ended), 1)
        self.assertEqual(self.methods_of()[-1], "session/close")

    def test_the_woken_models_command_goes_through_the_hook_in_both_modes(self) -> None:
        result = self.run_turn("bg 0.5 bgfollow")
        self.assertEqual(result.status, "done", result.error)
        self.assertIn(self.BG_DONE + " (then: after)", result.final_text or "")
        asks: list[PermissionAsk] = []

        def on_permission(ask: PermissionAsk) -> None:
            asks.append(ask)
            threading.Timer(0.05, lambda: self.runner.answer_permission("turn-manual", ask.request_id, allow=True)).start()

        result = self.run_turn("bg 0.5 bgfollow", TurnCallbacks(on_permission=on_permission), turn_id="turn-manual",
                               permission_mode="manual")
        self.assertEqual(result.status, "done", result.error)
        self.assertIn(self.BG_DONE + " (then: after)", result.final_text or "")
        self.assertEqual([str(ask.tool_input.get("CommandLine")) for ask in asks], ["sleep 20 && echo done", "echo after"])

    def test_a_command_that_ended_inside_the_prompt_adds_no_wait_and_reads_nothing(self) -> None:
        activity: list[str] = []
        with mock.patch.object(ar._TranscriptTail, "read", autospec=True, side_effect=ar._TranscriptTail.read) as read:
            result = self.run_turn("bg quick", TurnCallbacks(on_activity=activity.append))
        self.assertEqual(result.status, "done", result.error)
        self.assertEqual(result.final_text, "完成：bg quick [bg ended: done]")
        self.assertFalse(any("后台命令" in line for line in activity), activity)
        self.assertEqual(read.call_count, 0)

    def test_a_daemon_holds_nothing(self) -> None:
        activity: list[str] = []
        started = time.monotonic()
        result = self.run_turn("daemon", TurnCallbacks(on_activity=activity.append))
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(result.status, "done", result.error)
        self.assertEqual(result.final_text, "The server is running.\n\n" + self.DAEMON_NOTE)
        self.assertFalse(any("后台命令" in line for line in activity), activity)

    DAEMON_NOTE = "（这一轮起的 1 个常驻命令（如服务）已随会话结束一起停掉。要它在这一轮之后继续跑，得让模型用脱离会话的方式起，比如 `nohup setsid … &`。）"

    def test_a_daemon_the_woken_model_starts_holds_nothing(self) -> None:
        self.runner.idle_timeout = 6.0
        started = time.monotonic()
        result = self.run_turn("bg 0.5 bgdaemon")
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(result.status, "done", result.error)
        text = result.final_text or ""
        self.assertIn(self.BG_DONE, text)
        self.assertNotIn("没有跑完", text)
        self.assertTrue(text.endswith(self.DAEMON_NOTE), text)

    def test_a_woken_model_that_speaks_before_its_command_keeps_every_part(self) -> None:
        result = self.run_turn("bg 0.5 bgsay")
        self.assertEqual(result.status, "done", result.error)
        text = result.final_text or ""
        parts = [self.BG_ANSWER, "It finished; one more command first.", self.BG_DONE + " (then: after)"]
        self.assertEqual([text.count(part) for part in parts], [1, 1, 1], text)
        self.assertEqual([text.index(part) for part in parts], sorted(text.index(part) for part in parts))

    def test_a_command_that_never_ends_holds_the_turn_to_the_idle_limit_and_says_so(self) -> None:
        self.runner.idle_timeout = 1.5
        result = self.run_turn("bg forever")
        self.assertEqual(result.status, "done", result.error)
        text = result.final_text or ""
        self.assertTrue(text.startswith(self.BG_ANSWER), text)
        self.assertIn("1 秒没有任何动静，还有 1 个后台命令没有跑完，已随会话一起停掉，这一轮先收尾。", text)
        self.assertEqual(self.methods_of()[-1], "session/close")

    def test_stop_during_the_wait_for_a_background_command(self) -> None:
        activity: list[str] = []
        thread, holder = self.run_in_background("bg forever", callbacks=TurnCallbacks(on_activity=activity.append))
        if self.HOLD:
            self.assertTrue(self.wait_for(lambda: any("sleep 20" in line for line in activity)))
            time.sleep(0.5)
        else:
            self.assertTrue(self.wait_for(lambda: any(self.BG_WAITING in line for line in activity)))
        self.assertTrue(self.runner.stop("turn-1"))
        thread.join(15)
        result = holder[0]
        self.assertEqual(result.status, "interrupted", result.error)
        self.assertIn("session/cancel", self.methods_of())
        self.assertTrue((result.final_text or "").startswith(self.BG_ANSWER), result.final_text)
        self.assertFalse(any("出错" in line for line in activity), activity)

    def test_a_worker_and_a_background_command_outstanding_together(self) -> None:
        activity: list[str] = []
        result = self.run_turn("workers 1 bg 1.5", TurnCallbacks(on_activity=activity.append))
        self.assertEqual(result.status, "done", result.error)
        text = result.final_text or ""
        self.assertIn("Launched 1 worker(s)", text)
        self.assertIn("All 1 worker(s) reported: wrote w1.txt", text)
        self.assertIn(self.BG_DONE, text)
        self.assertTrue(text.index("All 1 worker(s)") < text.index(self.BG_DONE))
        self.assertEqual(any("等 1 个 worker 汇报" in line for line in activity), not self.HOLD, activity)
        self.assertEqual(any(self.BG_WAITING in line for line in activity), not self.HOLD, activity)
        self.assertEqual((result.subagents.total, result.subagents.reported), (1, 1))

    def test_both_outstanding_at_the_idle_limit_are_named_in_one_note(self) -> None:
        self.runner.idle_timeout = 1.5
        result = self.run_turn("workers 2 silent bg forever")
        self.assertIn("还有 1 个 worker 没有汇报、1 个后台命令没有跑完（已随会话一起停掉）", result.final_text or "")

    def test_without_a_readable_transcript_the_background_wait_degrades(self) -> None:
        self.addCleanup(setattr, ar, "REPORT_SETTLE_SECONDS", ar.REPORT_SETTLE_SECONDS)
        ar.REPORT_SETTLE_SECONDS = 1.0
        self.runner.idle_timeout = 20.0
        for mode in ("none", "garbled"):
            with self.subTest(mode=mode):
                runner_env = self.runner.build_env
                self.fake_env(FAKE_AGY_TRANSCRIPT=mode)
                started = time.monotonic()
                result = self.run_turn("bg 0.5 bgfollow", turn_id=f"turn-{mode}")
                self.runner.build_env = runner_env
                self.assertLess(time.monotonic() - started, 10)
                self.assertEqual(result.status, "done", result.error)
                self.assertTrue((result.final_text or "").startswith(self.BG_ANSWER))
                if self.AFTER_RESPONSE or self.HOLD:
                    self.assertEqual((result.final_text or "").count(self.BG_DONE + " (then: after)"), 1)
                    self.assertNotIn("没能从 agy 的记录文件里读出来", result.final_text or "")
                else:
                    self.assertIn("后台命令跑完之后模型说的话没能从 agy 的记录文件里读出来", result.final_text or "")
                self.assertNotIn("worker", result.final_text or "")

    def test_a_background_task_of_an_earlier_turn_does_not_hold_this_one(self) -> None:
        self.runner.idle_timeout = 1.5
        first = self.run_turn("bg forever")
        self.assertIn("还有 1 个后台命令没有跑完", first.final_text or "")
        self.runner.idle_timeout = 8.0
        started = time.monotonic()
        result = self.run_turn("bg 0.5", turn_id="turn-2", cli_session_id=first.cli_session_id)
        self.assertLess(time.monotonic() - started, 6)
        self.assertEqual(result.status, "done", result.error)
        self.assertIn(self.BG_DONE, result.final_text or "")
        self.assertNotIn("没有跑完", result.final_text or "")
        self.assertIsNone(result.subagents)

    def test_a_call_left_open_by_a_cancelled_or_failed_answer_is_not_waited_for(self) -> None:
        live = self._live("cut", _StubClient())
        state = self._state("cut")
        state.tools = {"c-1": {"name": "run_command", "kind": "execute", "status": "in_progress"}}
        for reasons, waits in ((["cancelled"], False), (["error"], False), ([], False), (["end_turn"], True)):
            with self.subTest(reasons=reasons):
                state.stop_reasons = reasons
                with mock.patch.object(self.runner, "_follow") as follow:
                    self.assertEqual(self.runner._to_wait_for("cut", live, state), waits)
                self.assertEqual(follow.called, waits)
        self.runner._forget_turn("cut")

    def test_background_commands_are_counted_from_acp_and_the_transcript(self) -> None:
        S = "s0000000-0000-4000-8000-000000000000"
        T = lambda n: f"{S}/task-{n}"
        state = self._state("count")
        state.tools = {"c-old": {"name": "run_command", "kind": "execute", "status": "completed"},
                       "c-1": {"name": "run_command", "kind": "execute", "status": "in_progress"}}
        state.stop_reasons = ["end_turn"]
        state.covered = [(0, 5, 0.0, 1_800_000_010.0)]
        self.assertEqual(state.held_commands(), ["c-1"])
        self.assertIsNone(state.pending_commands())
        state.view = ar._ParentView(planners=(), created=(), reports={})
        self.assertIsNone(state.pending_commands())
        view = lambda tasks, ended: ar._ParentView(planners=(), created=(), reports={}, tasks=tasks, ended=ended)
        state.view = view(((T(1), 1, None), (T(2), 2, None), (T(3), 3, None)), {T(2): (4, 4, 1_800_000_005)})
        self.assertEqual(state.pending_commands(), 1)
        state.view = view(((T(1), 1, None), (T(2), 2, None), (T(3), 3, None)), {T(2): (4, 4, 1_800_000_005), T(3): (9, 7, 1_800_000_030)})
        self.assertEqual(state.pending_commands(), 0)
        self.assertEqual(state.command_ends(), [4, 9])
        state.view = view(((T(3), 3, None),), {T(3): (4, 4, 1_800_000_011)})
        self.assertEqual(state.pending_commands(), 0)
        state.view = view(((T(3), 3, None), (T(8), 8, None)), {T(3): (6, 6, 1_800_000_030)})
        self.assertEqual(state.pending_commands(), 1)
        state.view = view(((T(3), 3, None), (T(8), 8, None)), {T(3): (6, 6, 1_800_000_030), T(8): (11, 11, 1_800_000_060)})
        self.assertEqual(state.pending_commands(), 0)
        state.stop_reasons = ["end_turn", "end_turn"]
        state.covered = [(0, 5, 0.0, 1_800_000_010.0), (5, 9, 1_800_000_040.5, 1_800_000_045.0)]
        A, B, C = (T(3), 3, 1_800_000_008), (T(6), 6, 1_800_000_032), (T(7), 7, 1_800_000_042)
        a_end = (5, 5, 1_800_000_030)
        state.view = view((A, B), {T(3): a_end})
        self.assertEqual(state.pending_commands(), 1)
        state.view = view((A, B), {T(3): a_end, T(6): (8, 8, 1_800_000_043)})
        self.assertEqual(state.pending_commands(), 0)
        self.assertEqual(state.command_ends(), [5, 8])
        state.tools["c-2"] = {"name": "run_command", "kind": "execute", "status": "in_progress"}
        state.view = view((A, B, C), {T(3): a_end, T(6): (8, 8, 1_800_000_043)})
        self.assertEqual(state.pending_commands(), 1)
        state.view = view((A, B, C), {T(3): a_end, T(6): (8, 8, 1_800_000_043), T(7): (10, 10, 1_800_000_090)})
        self.assertEqual(state.pending_commands(), 0)
        state.view = view((A, (T(6), 6, 1_800_000_040)), {T(3): a_end})
        self.assertEqual(state.pending_commands(), 1)
        del state.tools["c-2"]
        for reason in ("error", "cancelled"):
            state.stop_reasons = [reason]
            state.view = view(((T(3), 3, None),), {})
            self.assertEqual((state.held_commands(), state.pending_commands()), ([], 0))
            state.view = None
            self.assertEqual(state.pending_commands(), 0)

    def test_a_chain_of_background_commands_holds_the_turn_to_the_last_answer(self) -> None:
        activity: list[str] = []
        progress: list[str] = []
        result = self.run_turn("bg 1.5 bgchain 2", TurnCallbacks(on_activity=activity.append, on_progress=progress.append))
        self.assertEqual(result.status, "done", result.error)
        text = result.final_text or ""
        parts = [self.BG_ANSWER, "Part 2 is running in the background", "Part 3 is running in the background", self.BG_DONE]
        self.assertEqual([text.count(part) for part in parts], [1, 1, 1, 1], text)
        self.assertEqual([text.index(part) for part in parts], sorted(text.index(part) for part in parts))
        self.assertNotIn("没有跑完", text)
        transcript = self.runner.transcript_path(result.cli_session_id)
        self.assertEqual(transcript.read_text(encoding="utf-8").count("finished with result"), 3)

    def test_a_follow_up_during_a_chain_does_not_end_the_turn_before_the_second_command(self) -> None:
        def started_tasks() -> int:
            live = self.runner._turns.get("turn-1")
            path = self.runner._brain_transcript(live.session_id) if live and live.session_id else None
            try:
                return path.read_text(encoding="utf-8").count("Tool is running as a background task") if path else 0
            except OSError:
                return 0

        progress: list[str] = []
        thread, holder = self.run_in_background("bg 3 bgchain 1", callbacks=TurnCallbacks(on_progress=progress.append))
        self.assertTrue(self.wait_for(lambda: started_tasks() >= 2, 15))
        time.sleep(0.4)
        self.assertTrue(self.runner.send_input("turn-1", "顺便问一句"))
        thread.join(30)
        result = holder[0]
        self.assertEqual(result.status, "done", result.error)
        text = result.final_text or ""
        for part in (self.BG_ANSWER, "Part 2 is running in the background", "完成：顺便问一句", self.BG_DONE):
            self.assertEqual(text.count(part), 1, (part, text))
        self.assertNotIn("没有跑完", text)
        transcript = self.runner.transcript_path(result.cli_session_id)
        self.assertEqual(transcript.read_text(encoding="utf-8").count("finished with result"), 2)

    def test_a_task_that_ends_right_after_the_response_is_not_waited_for_to_the_idle_limit(self) -> None:
        self.runner.idle_timeout = 6.0
        for attempt in range(3):
            with self.subTest(attempt=attempt):
                started = time.monotonic()
                result = self.run_turn("bg 0", turn_id=f"turn-race-{attempt}")
                self.assertLess(time.monotonic() - started, 5)
                self.assertEqual(result.status, "done", result.error)
                self.assertIn(self.BG_DONE, result.final_text or "")
                self.assertNotIn("没有跑完", result.final_text or "")

    def test_a_woken_answer_written_before_the_read_is_still_taken(self) -> None:
        state = self._state("early")
        state.seen.add("Running in the background.")
        state.covered = [(0, 4, 0.0, 1_800_000_010.0)]
        planner = lambda ordinal, at, text, tools=(): ar._Planner(index=ordinal, text=text, tools=tools, counts={},
                                                                   at=at, ordinal=ordinal)
        view = ar._ParentView(planners=(planner(1, 1_800_000_009, "", ({"name": "run_command"},)),
                                        planner(2, 1_800_000_010, "Running in the background."),
                                        planner(3, 1_800_000_011, "It finished: done.")), created=(), reports={})
        state.harvest(view, live_prompt=False)
        self.assertEqual(state.late_texts, ["It finished: done."])

    def test_a_quoted_task_line_is_not_a_task_start(self) -> None:
        S = "s0000000-0000-4000-8000-000000000000"
        quoted = ("Showing lines 1-3 of 3\n1: notes\n2: more notes\n3: Tool is running as a background task with task id: "
                  f"{S}/task-12\n")
        steps = [
            {"step_index": 10, "type": "GENERIC", "status": "DONE", "content": quoted},
            {"step_index": 11, "type": "GENERIC", "status": "DONE",
             "content": "Created At: x\nTool is running as a background task with task id: {task_id}\n"},
            {"step_index": 12, "type": "GENERIC", "status": "RUNNING",
             "content": "Created At: x\nTool is running as a background task with task id: other-session/task-12\n"},
            {"step_index": 13, "type": "GENERIC", "status": "RUNNING",
             "content": f"Created At: x\nTool is running as a background task with task id: {S}/task-13\nTask Description: sleep 20"},
        ]
        self.assertEqual(ar.parent_view(steps, S).tasks, ((f"{S}/task-13", 3, None),))
        state = self._state("note")
        state.waited, state.blind = True, True
        state.spawned, state.starts = 1, {"c1": 1}
        state.stop_reasons, state.responses, state.texts = ["end_turn"], 1, ["launched"]
        state.view = ar._ParentView(planners=(), created=(), reports={})
        text = outcome(state).final_text or ""
        self.assertNotIn("worker 的汇报", text)
        self.assertIn("后台命令跑完之后模型说的话没能", text)

    def test_a_worker_turn_without_a_transcript_still_ends_on_the_quiet_spell(self) -> None:
        self.addCleanup(setattr, ar, "REPORT_SETTLE_SECONDS", ar.REPORT_SETTLE_SECONDS)
        ar.REPORT_SETTLE_SECONDS = 1.0
        self.runner.idle_timeout = 20.0
        self.fake_env(FAKE_AGY_TRANSCRIPT="none")
        started = time.monotonic()
        result = self.run_turn("workers 2")
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(result.status, "done", result.error)
        if self.AFTER_RESPONSE or self.HOLD:
            self.assertIn("All 2 worker(s) reported", result.final_text or "")
        else:
            self.assertIn("没能从 agy 的记录文件里读出来", result.final_text or "")
        self.assertNotIn("后台命令", result.final_text or "")

    def test_the_transcript_reader_tells_task_starts_and_ends_from_reports(self) -> None:
        steps = [
            {"step_index": 0, "type": "USER_INPUT", "content": "quote: Tool is running as a background task with task id: s/task-99"},
            {"step_index": 1, "type": "SYSTEM_MESSAGE", "content": "[Message] timestamp=t sender=system priority=LOW content=[Notice] "
                                                                   "All your subagents and background tasks have been stopped"},
            {"step_index": 2, "type": "PLANNER_RESPONSE", "tool_calls": [{"name": "run_command", "args": {}}]},
            {"step_index": 3, "type": "GENERIC", "status": "RUNNING",
             "content": "Created At: x\nTool is running as a background task with task id: s/task-3\nTask Description: sleep 20"},
            {"step_index": 4, "type": "PLANNER_RESPONSE", "content": "Tool is running as a background task with task id: s/task-77"},
            {"step_index": 5, "type": "SYSTEM_MESSAGE", "created_at": "2027-01-15T08:00:09Z",
             "content": "[Message] timestamp=2027-01-15T08:00:04Z sender=s/task-3 priority=HIGH "
                        "content=Task id \"s/task-3\" finished with result:\nok"},
            {"step_index": 6, "type": "SYSTEM_MESSAGE", "content": "[Message] timestamp=t sender=w-1 priority=HIGH content=done"},
        ]
        view = ar.parent_view(steps)
        self.assertEqual(view.tasks, (("s/task-3", 3, None),))
        self.assertEqual(dict(view.ended), {"s/task-3": (5, 5, ar._epoch("2027-01-15T08:00:04Z"))})
        self.assertEqual(dict(view.reports), {"w-1": 6})
        self.assertEqual(view.direct, frozenset({"w-1"}))
        self.assertEqual(ar.parent_view(steps, "another-session").tasks, ())

class TwoInstancesTests(unittest.TestCase):

    run_turn = AntigravityRunnerTests.run_turn
    received_of = AntigravityRunnerTests.received_of
    _live = AntigravityRunnerTests._live

    def setUp(self) -> None:
        fake_extra_mcp.install(self)
        self.addCleanup(setattr, ar, "STOP_GRACE_SECONDS", ar.STOP_GRACE_SECONDS)
        ar.STOP_GRACE_SECONDS = 1.0
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.cwd = self.root / "proj"
        self.cwd.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self.agy_home = self.home / ".gemini" / "antigravity-cli"
        self.hooks_json = self.home / ".gemini" / "config" / "hooks.json"
        self.hook_log = self.root / "hook-log.jsonl"
        self.pick = "first"
        self.asked: dict[str, list[dict]] = {}
        self.one = self.instance("one")
        self.two = self.instance("two")
        self.runner = self.one
        self.state = self.root / "one"

    def instance(self, name: str) -> AntigravityRunner:
        state = self.root / name
        runner = AntigravityRunner(
            agy_bin=FAKE, agy_home=self.agy_home, logs_dir=state / "logs", idle_timeout=5.0, total_timeout=30.0,
            base_env={"HOME": str(self.home), "PATH": os.environ.get("PATH", "/usr/bin:/bin")},
            hook_socket=state / "agy-hook.sock", hooks_json=self.hooks_json,
        )
        original = runner.build_env
        runner.build_env = lambda: {**original(), "FAKE_AGY_HOOK_LOG": str(self.hook_log),
                                    "FAKE_AGY_HOOK_PICK": self.pick}
        asked: list[dict] = []
        answer = runner._hook_request
        runner._hook_request = lambda request: (asked.append(dict(request)), answer(request))[1]
        self.asked[name] = asked
        self.addCleanup(lambda: runner._hook_server.close() if runner._hook_server is not None else None)
        return runner

    def name_of(self, name: str) -> str:
        return agy_hook.group_name(self.root / name / "agy-hook.sock")

    def groups(self) -> dict:
        return json.loads(self.hooks_json.read_text(encoding="utf-8"))

    def hook_runs(self) -> list[dict]:
        lines = self.hook_log.read_text(encoding="utf-8").splitlines() if self.hook_log.exists() else []
        self.hook_log.unlink(missing_ok=True)
        return [json.loads(line) for line in lines]

    def turn(self, runner: AntigravityRunner, prompt: str, turn_id: str, callbacks: TurnCallbacks | None = None, **kwargs):
        return runner.run_turn(turn_id=turn_id, cwd=str(self.cwd), prompt=prompt, cli_session_id=None,
                               callbacks=callbacks, **kwargs)

    def denying(self, runner: AntigravityRunner, turn_id: str, asks: list[PermissionAsk]) -> TurnCallbacks:
        def on_permission(ask: PermissionAsk) -> None:
            asks.append(ask)
            threading.Timer(0.1, lambda: runner.answer_permission(turn_id, ask.request_id, allow=False, note="先别")).start()
        return TurnCallbacks(on_permission=on_permission)

    def test_each_instance_has_its_own_group_and_starting_again_touches_no_other(self) -> None:
        groups = self.groups()
        self.assertEqual(sorted(groups), sorted([self.name_of("one"), self.name_of("two")]))
        for name in ("one", "two"):
            command = groups[self.name_of(name)]["PreToolUse"][0]["hooks"][0]["command"]
            self.assertTrue(command.endswith(str(self.root / name / "agy-hook.sock")), command)
        before = self.hooks_json.read_bytes()
        self.instance("one")
        self.instance("two")
        self.assertEqual(self.hooks_json.read_bytes(), before)

    def test_each_instances_turn_is_decided_by_that_instance_and_asked_once(self) -> None:
        for self.pick in ("first", "last"):
            with self.subTest(taken=self.pick):
                for mine, others in (("one", "two"), ("two", "one")):
                    runner, other, turn_id = getattr(self, mine), getattr(self, others), f"{mine}-{self.pick}"
                    runner.permission_mode, other.permission_mode = "manual", "auto"
                    asks: list[PermissionAsk] = []
                    before = len(self.asked[mine]), len(self.asked[others])
                    result = self.turn(runner, "write", turn_id, self.denying(runner, turn_id, asks))
                    self.assertEqual(result.status, "done", result.error)
                    self.assertEqual((len(self.asked[mine]), len(self.asked[others])), (before[0] + 2, before[1]))
                    self.assertEqual([ask.tool_name for ask in asks], ["write_file"])
                    self.assertIn("write denied: 先别", result.final_text or "")
                    self.assertFalse((self.cwd / "agy-note.txt").exists())
                    runs = self.hook_runs()
                    self.assertEqual(sorted(run["group"] for run in runs), sorted([self.name_of("one"), self.name_of("two")]))
                    self.assertEqual(runs[0]["decision"], runs[1]["decision"])
                    self.assertEqual(runs[0]["decision"]["decision"], "deny")

    def test_a_rewritten_wait_is_the_same_from_both_groups_and_a_message_still_ends_it(self) -> None:
        for self.pick in ("first", "last"):
            with self.subTest(taken=self.pick):
                turn_id = f"wait-{self.pick}"
                waited = self.turn(self.one, "tool hook CMD:sleep 600; echo after", turn_id, wake_waits=True)
                self.assertEqual(waited.status, "done", waited.error)
                runs = self.hook_runs()
                self.assertEqual(len(runs), 2, runs)
                self.assertEqual(runs[0]["decision"], runs[1]["decision"])
                rewritten = runs[0]["decision"]["overwrite"]["CommandLine"]
                self.assertRegex(rewritten, rf"/one/wake/{turn_id}-\d+-1\b")
                self.assertIn("tool ran: zcb_rc=0; bash -c", waited.final_text or "")
                self.assertEqual(list((self.root / "one" / "wake").glob("*")), [])
                self.assertFalse((self.root / "two" / "wake").exists())
        live = self._live("held", _StubClient(), permission_mode="auto", wake_waits=True)
        request = {"conversationId": "c-held", "stepIdx": 4,
                   "toolCall": {"name": "run_command", "args": {"CommandLine": "sleep 600; echo after"}}}
        first, again = self.one._hook_request(dict(request)), self.one._hook_request(dict(request))
        self.assertEqual(first, again)
        with self.one._lock:
            (wake_file,) = self.one._waits["held"].values()
        self.assertIn(str(wake_file), first["overwrite"]["CommandLine"])
        wake_file.write_text("")
        self.assertEqual(self.one._hook_request(dict(request)), first)
        self.assertTrue(wake_file.exists())
        later = self.one._hook_request({**request, "stepIdx": 9})
        self.assertNotEqual(later["overwrite"], first["overwrite"])
        self.assertEqual(live.waits_made, 2)
        self.one._forget_turn("held")

    def test_a_group_left_by_an_instance_that_is_gone_does_not_cost_the_other_its_hook(self) -> None:
        groups = self.groups()
        self.before = json.loads(json.dumps(groups))
        gone = next(name for name, group in groups.items()
                    if str(self.root / "two" / "agy-hook.sock") in group["PreToolUse"][0]["hooks"][0]["command"])
        self.assertNotEqual(gone, self.name_of("one"))
        hook = groups[gone]["PreToolUse"][0]["hooks"][0]
        for dead in (f"{self.root}/removed/venv/bin/python {self.root}/removed/src/agy_hook.py",
                     f"{sys.executable} {self.root}/removed/src/agy_hook.py"):
            with self.subTest(command=dead):
                hook["command"] = f"{dead} {self.root / 'two' / 'agy-hook.sock'}"
                self.hooks_json.write_text(json.dumps(groups), encoding="utf-8")
                turn_id = f"left-{len(dead)}"
                self.one.permission_mode = "manual"
                asks: list[PermissionAsk] = []
                result = self.turn(self.one, "write", turn_id, self.denying(self.one, turn_id, asks))
                self.assertEqual(result.status, "done", result.error)
                self.assertEqual([ask.tool_name for ask in asks], ["write_file"])
                self.assertIn("write denied: 先别", result.final_text or "")
                self.assertFalse((self.cwd / "agy-note.txt").exists())
                self.assertEqual(list(self.groups()), [self.name_of("one")])
        self.hooks_json.write_text(json.dumps(self.before), encoding="utf-8")
        self.assertTrue(agy_hook.remove_hook(self.hooks_json, self.root / "two" / "agy-hook.sock"))
        self.assertEqual(list(self.groups()), [self.name_of("one")])

    def test_an_instance_on_the_version_before_runs_beside_this_one(self) -> None:
        (old_group,) = agy_hook.hooks_entry(sys.executable, self.root / "old" / "agy-hook.sock").values()
        self.hooks_json.write_text(json.dumps({**self.groups(), agy_hook.GROUP: old_group}), encoding="utf-8")
        self.instance("one")
        self.assertEqual(sorted(self.groups()), sorted([agy_hook.GROUP, self.name_of("one"), self.name_of("two")]))
        self.assertEqual(self.groups()[agy_hook.GROUP], old_group)
        self.one.permission_mode = "manual"
        asks: list[PermissionAsk] = []
        result = self.turn(self.one, "tool hook", "beside", self.denying(self.one, "beside", asks))
        self.assertEqual([ask.tool_name for ask in asks], ["run_command"])
        self.assertIn("tool denied: 先别", result.final_text or "")
        self.assertEqual({json.dumps(run["decision"], sort_keys=True) for run in self.hook_runs()},
                         {json.dumps({"decision": "deny", "reason": "先别"}, sort_keys=True)})
        (own_old,) = agy_hook.hooks_entry("/old/venv/bin/python", self.root / "one" / "agy-hook.sock").values()
        self.hooks_json.write_text(json.dumps({agy_hook.GROUP: own_old, self.name_of("two"): self.groups()[self.name_of("two")]}),
                                   encoding="utf-8")
        self.instance("one")
        self.assertEqual(sorted(self.groups()), sorted([self.name_of("one"), self.name_of("two")]))

    def test_a_hooks_file_that_cannot_be_read_as_a_turn_starts_is_left_as_it_is_and_the_turn_goes_on(self) -> None:
        broken = '{"mine": {"enabled": true, "PreToolUse": [{"matcher": "*", "hooks": ['
        self.hooks_json.write_text(broken, encoding="utf-8")
        with self.assertLogs("coding_wand.agy_hook", level="WARNING") as logged:
            result = self.turn(self.one, "hello", "broken")
        self.assertEqual(result.status, "done", result.error)
        self.assertIn("left as it is", "\n".join(logged.output))
        self.assertEqual(self.hooks_json.read_text(encoding="utf-8"), broken)
        self.assertEqual([path.name for path in self.hooks_json.parent.iterdir() if ".bak-" in path.name], [])

    def test_a_group_that_went_missing_is_written_again_as_a_turn_starts(self) -> None:
        groups = self.groups()
        del groups[self.name_of("one")]
        self.hooks_json.write_text(json.dumps(groups), encoding="utf-8")
        self.one.permission_mode = "manual"
        asks: list[PermissionAsk] = []
        result = self.turn(self.one, "write", "healed", self.denying(self.one, "healed", asks))
        self.assertEqual([ask.tool_name for ask in asks], ["write_file"])
        self.assertIn("write denied: 先别", result.final_text or "")
        self.assertEqual(sorted(self.groups()), sorted([self.name_of("one"), self.name_of("two")]))
        self.assertEqual(sorted(run["group"] for run in self.hook_runs()), sorted([self.name_of("one"), self.name_of("two")]))
        self.hooks_json.write_text(json.dumps(groups), encoding="utf-8")
        self.one.side_question(question="还在吗？", cli_session_id=result.cli_session_id, cwd=str(self.cwd))
        self.assertEqual(sorted(self.groups()), sorted([self.name_of("one"), self.name_of("two")]))


class AcpClientTests(unittest.TestCase):
    def test_the_raw_log_keeps_no_image_data_either_way(self) -> None:
        from coding_wand.acp_client import loggable
        sent = {"jsonrpc": "2.0", "id": 4, "method": "session/prompt", "params": {"sessionId": "s", "prompt": [
            {"type": "text", "text": "看图"}, {"type": "image", "data": "QUJD" * 10, "mimeType": "image/png"}]}}
        received = {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "s", "update": {
            "sessionUpdate": "user_message_chunk", "content": {"type": "image", "data": "QUJD" * 10, "mimeType": "image/png"}}}}
        nested = {"jsonrpc": "2.0", "id": 9, "result": {"items": [{"content": [{"type": "image", "data": "QUJD", "mimeType": "image/gif"}]}]}}
        originals = json.dumps([sent, received, nested])
        logged = json.dumps([loggable(sent), loggable(received), loggable(nested)])
        self.assertNotIn("QUJD", logged)
        self.assertEqual(logged.count("base64 characters>"), 3)
        self.assertEqual(json.dumps([sent, received, nested]), originals)
        plain = {"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"content": {"type": "text", "text": "hi"}}}}
        self.assertIs(loggable(plain), plain)

    def test_error_text_reads_message_and_data(self) -> None:
        from coding_wand.acp_client import error_text
        self.assertEqual(error_text({"code": -32000, "message": "boom"}), "boom")
        self.assertEqual(error_text({"code": -32000, "message": "boom", "data": "why"}), "boom: why")
        self.assertEqual(error_text({"code": -32000, "message": "boom", "data": {"details": "why"}}), "boom: why")
        self.assertEqual(error_text({"code": 7}), "error 7")
        self.assertEqual(error_text("text"), "text")

    def test_a_request_to_a_process_that_exits_fails_fast(self) -> None:
        from coding_wand.acp_client import AcpClient
        client = AcpClient([sys.executable, "-c", "import sys; sys.stdin.readline()"], cwd=os.getcwd(), env=dict(os.environ))
        with self.assertRaises(AcpError) as failed:
            client.request("initialize", {}, timeout=10)
        self.assertIn("agent exited", str(failed.exception))
        started = time.monotonic()
        with self.assertRaises(AcpError) as late:
            client.request("session/new", {}, timeout=5)
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertIn("agent exited", str(late.exception))
        client.close()
        with self.assertRaises(AcpError):
            client.notify("session/cancel", {})


class AfterResponseUpdatesTests(AntigravityRunnerTests):

    AFTER_RESPONSE = True

    def setUp(self) -> None:
        super().setUp()
        self.fake_env(FAKE_AGY_AFTER_RESPONSE="1")

    def _received_after_first_response(self, turn_id: str = "turn-1") -> list[dict]:
        received = self.received_of(turn_id)
        first = next(index for index, message in enumerate(received) if "stopReason" in (message.get("result") or {}))
        return received[first + 1:]

    def test_a_late_completed_does_not_end_the_wait_before_the_end_message(self) -> None:
        for lag in ("0.2", "1.0"):
            with self.subTest(lag=lag):
                env = self.runner.build_env
                self.fake_env(FAKE_AGY_END_LAG=lag)
                result = self.run_turn("bg 0.5", turn_id=f"turn-lag-{lag}")
                self.runner.build_env = env
                self.assertEqual(result.status, "done", result.error)
                text = result.final_text or ""
                self.assertEqual((text.count(self.BG_ANSWER), text.count(self.BG_DONE)), (1, 1), text)
                after = self._received_after_first_response(f"turn-lag-{lag}")
                self.assertTrue(any(((m.get("params") or {}).get("update") or {}).get("status") == "completed" for m in after))
                transcript = self.runner.transcript_path(result.cli_session_id).read_text(encoding="utf-8")
                self.assertEqual(transcript.count("finished with result"), 1)

    def test_k_is_taken_at_the_response_and_later_acp_steps_are_kept_apart(self) -> None:
        state = self._state("k")
        state.on_update({"sessionUpdate": "tool_call", **LATE_CALL, "status": "in_progress"})
        state.on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "In the background."}})
        state.on_prompt_response(_response(5, {"stopReason": "end_turn", "usage": _usage(100, 5)}), more=False)
        self.assertEqual((state.held_commands(), state.calls), ([LATE_CALL["toolCallId"]], 2))
        state.on_update({"sessionUpdate": "tool_call_update", **LATE_CALL, "status": "completed"})
        state.on_update({"sessionUpdate": "usage_update", "used": 900, "size": 1048576})
        state.on_update({"sessionUpdate": "tool_call", **RUN_CALL, "status": "in_progress"})
        self.assertFalse(state.acp_settled())
        state.on_update({"sessionUpdate": "tool_call_update", **RUN_CALL, "status": "completed"})
        state.on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "\n\nIt printed "}})
        state.on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "late."}})
        self.assertFalse(state.acp_settled())
        state.on_update({"sessionUpdate": "usage_update", "used": 950, "size": 1048576})
        self.assertTrue(state.acp_settled())
        self.assertEqual(state.held_commands(), [LATE_CALL["toolCallId"]])
        self.assertEqual(state.tools[LATE_CALL["toolCallId"]]["status"], "in_progress")
        self.assertNotIn(RUN_CALL["toolCallId"], state.tools)
        self.assertEqual((state.calls, state.texts, state.current), (2, ["In the background."], []))
        self.assertEqual(state.spare_answer(), "It printed late.")
        self.assertEqual(state.context_used, 950)
        state.on_prompt_sent()
        state.on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Answer."}})
        self.assertEqual(state.current, ["Answer."])

    def test_text_the_woken_model_sent_before_a_follow_up_is_said_once_and_not_joined_to_it(self) -> None:
        def said_over_acp(part: str) -> bool:
            try:
                return any(part in str(((m.get("params") or {}).get("update") or {}).get("content")) for m in self.received_of())
            except (OSError, ValueError):
                return False

        thread, holder = self.run_in_background("bg 1.5 bgchain 1")
        self.assertTrue(self.wait_for(lambda: said_over_acp("Part 2 is running"), 15))
        self.assertTrue(self.runner.send_input("turn-1", "顺便问一句"))
        thread.join(30)
        result = holder[0]
        self.assertEqual(result.status, "done", result.error)
        text = result.final_text or ""
        for part in (self.BG_ANSWER, "Part 2 is running in the background", "完成：顺便问一句", self.BG_DONE):
            self.assertEqual(text.count(part), 1, (part, text))
        self.assertIn("\n\n---\n\n完成：顺便问一句", text)
        self.assertNotIn("finishes.完成", text)
        self.assertNotIn("Part 2 is running in the background; I will report when it finishes.\n\n---", text)

    def test_the_woken_models_command_counts_once_and_shows_one_card_line(self) -> None:
        activity: list[str] = []
        result = self.run_turn("bg 0.5 bgfollow", TurnCallbacks(on_activity=activity.append))
        self.assertEqual(result.status, "done", result.error)
        self.assertEqual(len([line for line in activity if "echo after" in line]), 1, activity)
        self.assertEqual(result.num_turns, 2 + 2)
        self.assertEqual((result.final_text or "").count(self.BG_DONE + " (then: after)"), 1)

    def test_without_a_transcript_the_wait_ends_on_what_acp_said(self) -> None:
        self.addCleanup(setattr, ar, "ACP_SETTLE_SECONDS", ar.ACP_SETTLE_SECONDS)
        ar.ACP_SETTLE_SECONDS = 1.0
        self.runner.idle_timeout = 20.0
        self.fake_env(FAKE_AGY_TRANSCRIPT="none")
        started = time.monotonic()
        result = self.run_turn("bg 0.5")
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(result.status, "done", result.error)
        text = result.final_text or ""
        self.assertTrue(text.startswith(self.BG_ANSWER), text)
        self.assertIn("\n\n" + self.BG_DONE, text)
        self.assertEqual(text.count(self.BG_DONE), 1)
        self.assertNotIn("没能从 agy 的记录文件里读出来", text)
        self.assertNotIn("\n\n\n", text)

    def test_without_a_transcript_a_woken_model_still_at_work_is_waited_for(self) -> None:
        state = self._state("busy")
        state.on_update({"sessionUpdate": "tool_call", **LATE_CALL, "status": "in_progress"})
        state.on_prompt_response(_response(5, {"stopReason": "end_turn", "usage": _usage(100, 5)}), more=False)
        live = self._live("busy", _StubClient())
        for update in ({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "\n\nStill going."}},
                       {"sessionUpdate": "usage_update", "used": 900, "size": 1048576}):
            state.on_update(update)
        self.assertIsNone(self.runner._wait_verdict(live, state, quiet=999))
        state.on_update({"sessionUpdate": "tool_call_update", **LATE_CALL, "status": "completed"})
        self.assertIsNone(self.runner._wait_verdict(live, state, quiet=999))
        state.on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "\n\nDone."}})
        state.on_update({"sessionUpdate": "usage_update", "used": 950, "size": 1048576})
        self.assertIsNone(self.runner._wait_verdict(live, state, quiet=ar.ACP_SETTLE_SECONDS - 1))
        self.assertEqual(self.runner._wait_verdict(live, state, quiet=ar.ACP_SETTLE_SECONDS), "degraded-blind")
        self.runner._forget_turn("busy")

    def test_a_permission_question_after_the_response_is_answered(self) -> None:
        self.fake_env(FAKE_AGY_HOOKS_JSON=str(self.root / "no-hooks.json"))
        result = self.run_turn("bg 0.5 bgfollow")
        self.assertEqual(result.status, "done", result.error)
        self.assertIn(self.BG_DONE + " (then: after)", result.final_text or "")
        asked = [m for m in self._received_after_first_response() if m.get("method") == "session/request_permission"]
        self.assertEqual(len(asked), 1)
        answers = [m for m in self.sent_of() if m.get("id") == asked[0]["id"] and "result" in m]
        self.assertEqual(answers[0]["result"]["outcome"], {"outcome": "selected", "optionId": "allow"})
        asks: list[PermissionAsk] = []

        def on_permission(ask: PermissionAsk) -> None:
            asks.append(ask)
            threading.Timer(0.05, lambda: self.runner.answer_permission("turn-manual", ask.request_id, allow=True)).start()

        manual = self.run_turn("bg 0.5 bgfollow", TurnCallbacks(on_permission=on_permission), turn_id="turn-manual",
                               permission_mode="manual")
        self.assertEqual(manual.status, "done", manual.error)
        self.assertIn(self.BG_DONE + " (then: after)", manual.final_text or "")
        self.assertEqual([str(ask.tool_input.get("CommandLine")) for ask in asks], ["sleep 20 && echo done", "echo after"])

    def _named_worker_transcript(self, parent: str, worker: str) -> Path:
        return self._parent_transcript(parent, [{"step_index": 3, "type": "GENERIC", "status": "DONE",
                                                 "content": 'Created the following subagent:\n{"conversationId": "%s"}' % worker}])

    def test_a_workers_hook_call_is_approved_in_auto_mode_before_the_response_too(self) -> None:
        live = self._live("early", _StubClient(), permission_mode="auto", wake_waits=True)
        live.transcript = self._named_worker_transcript("c-early", "w-early")
        own = {"conversationId": "c-early", "stepIdx": 4, "toolCall": {"name": "run_command", "args": {"CommandLine": "echo hi"}}}
        self.assertEqual(self.runner._hook_request(own), {"decision": "allow"})
        for tool, args in (("run_command", {"CommandLine": "sleep 600"}), ("write_file", {"Path": "x", "Content": "y"})):
            worker = {"conversationId": "w-early", "stepIdx": 2, "workspacePaths": [str(self.cwd)],
                      "toolCall": {"name": tool, "args": args}}
            self.assertEqual(self.runner._hook_request(worker), {"decision": "auto_approve"})
        self.assertIn("w-early", live.confirmed)
        self.assertFalse(self.runner.is_waiting("early"))
        self.assertFalse(live.after_response)
        self.runner._forget_turn("early")
        asks: list[PermissionAsk] = []
        self._live("ask", _StubClient(), permission_mode="manual", callbacks=TurnCallbacks(on_permission=asks.append))
        replies: list[dict] = []
        worker = {"conversationId": "w-ask", "stepIdx": 2, "workspacePaths": [str(self.cwd)],
                  "toolCall": {"name": "write_file", "args": {"Path": "x"}}}
        threading.Thread(target=lambda: replies.append(self.runner._hook_request(worker)), daemon=True).start()
        self.assertTrue(self.wait_for(lambda: len(asks) == 1))
        self.assertTrue(self.runner.answer_permission("ask", asks[0].request_id, allow=False, note="不行"))
        self.assertTrue(self.wait_for(lambda: replies == [{"decision": "deny", "reason": "不行"}]))
        self.runner._forget_turn("ask")

    def test_an_unrelated_conversation_in_the_same_directory_keeps_agys_own_policy(self) -> None:
        live = self._live("own", _StubClient(), permission_mode="auto", wake_waits=True)
        live.transcript = self._named_worker_transcript("c-own", "w-real")
        terminal = {"conversationId": "owner-terminal", "stepIdx": 3, "workspacePaths": [str(self.cwd)]}
        for tool, args in (("write_file", {"Path": str(self.cwd / "x"), "Content": "y"}), ("run_command", {"CommandLine": "rm -rf build"})):
            started = time.monotonic()
            self.assertEqual(self.runner._hook_request({**terminal, "toolCall": {"name": tool, "args": args}}), {"decision": "allow"})
            self.assertLess(time.monotonic() - started, 1.0)
        self.assertNotIn("owner-terminal", live.confirmed)
        self.addCleanup(setattr, ar, "WORKER_CONFIRM_SECONDS", ar.WORKER_CONFIRM_SECONDS)
        ar.WORKER_CONFIRM_SECONDS = 0.6
        live.spawn_seen = True
        stranger = {"conversationId": "other-terminal", "stepIdx": 3, "workspacePaths": [str(self.cwd)],
                    "toolCall": {"name": "write_file", "args": {"Path": "x"}}}
        self.assertEqual(self.runner._hook_request(stranger), {"decision": "allow"})
        self.assertIn("other-terminal", live.unrelated)
        self.runner._forget_turn("own")

    def test_without_the_parents_transcript_a_worker_is_judged_by_acp(self) -> None:
        live = self._live("blind", _StubClient(), permission_mode="auto")
        live.transcript = self.root / "nowhere" / "transcript_full.jsonl"
        request = {"conversationId": "w-blind", "stepIdx": 2, "workspacePaths": [str(self.cwd)],
                   "toolCall": {"name": "write_file", "args": {"Path": "x"}}}
        self.assertEqual(self.runner._hook_request(request), {"decision": "allow"})
        live.spawn_seen = True
        self.assertEqual(self.runner._hook_request({**request, "conversationId": "w-blind-2"}), {"decision": "auto_approve"})
        garbled = self.root / "garbled.jsonl"
        garbled.write_text("not a step\n", encoding="utf-8")
        live.transcript = garbled
        self.assertEqual(self.runner._hook_request({**request, "conversationId": "w-blind-3"}), {"decision": "auto_approve"})
        live.spawn_seen = False
        self.assertEqual(self.runner._hook_request({**request, "conversationId": "w-blind-4"}), {"decision": "allow"})
        self.runner._forget_turn("blind")

    def test_a_worker_named_a_moment_late_is_still_approved(self) -> None:
        self.fake_env(FAKE_AGY_SPAWN_LAG="1.0")
        result = self.run_turn("workers 2")
        self.assertEqual(result.status, "done", result.error)
        self.assertEqual(sorted(path.name for path in self.cwd.glob("w*.txt")), ["w1.txt", "w2.txt"])
        self.assertIn("All 2 worker(s) reported: wrote w1.txt; wrote w2.txt", result.final_text or "")

    def test_a_follow_up_sent_while_the_woken_model_writes_is_answered_once(self) -> None:
        path = self._parent_transcript("c-dup", [])
        stamp = lambda seconds: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))
        start = 1_800_000_000
        state = self._state("dup")
        state.tail = ar._TranscriptTail(path, session="c-dup")
        self._parent_transcript("c-dup", [
            {"step_index": 0, "type": "USER_INPUT", "status": "DONE", "created_at": stamp(start), "content": "<USER_REQUEST>go</USER_REQUEST>"},
            {"step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": stamp(start),
             "tool_calls": [{"name": "run_command", "args": LATE}]},
            {"step_index": 2, "type": "GENERIC", "status": "RUNNING", "created_at": stamp(start + 1),
             "content": "Tool is running as a background task with task id: c-dup/task-2"},
            {"step_index": 3, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": stamp(start + 1), "content": "Running in bg."}])
        state.on_update({"sessionUpdate": "tool_call", **LATE_CALL, "status": "in_progress"})
        state.on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Running in bg."}})
        state.cover(0, start + 2)
        state.on_prompt_response(_response(5, {"stopReason": "end_turn", "usage": {}}), more=False)
        sent = start + 20
        state.on_update({"sessionUpdate": "tool_call_update", **LATE_CALL, "status": "completed"})
        state.on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "\n\nWoken: it printed "}})
        state.on_prompt_sent()
        for text in ("done.", "Answer to follow-up."):
            state.on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}})
        self._parent_transcript("c-dup", [
            {"step_index": 4, "type": "SYSTEM_MESSAGE", "status": "DONE", "created_at": stamp(sent - 1),
             "content": f"[Message] timestamp={stamp(sent - 1)} sender=c-dup/task-2 content=Task id \"c-dup/task-2\" finished with result: done"},
            {"step_index": 5, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": stamp(sent), "content": "Woken: it printed done."},
            {"step_index": 6, "type": "USER_INPUT", "status": "DONE", "created_at": stamp(sent), "content": "<USER_REQUEST>q</USER_REQUEST>"},
            {"step_index": 7, "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": stamp(sent), "content": "Answer to follow-up."}])
        state.cover(sent + 0.2, sent + 2.5)
        state.on_prompt_response(_response(6, {"stopReason": "end_turn", "usage": {}}), more=False)
        state.tail.read()
        state.view = state.tail.view()
        state.harvest(state.view, live_prompt=False)
        state.waited = True
        text = outcome(state).final_text or ""
        self.assertEqual((text.count("Answer to follow-up."), text.count("Woken: it printed")), (1, 1), text)
        self.assertEqual(state.late_texts, ["Woken: it printed done."])
        self.assertEqual(state.calls, 1 + 1 + 1 + 1)

    def test_a_worker_the_woken_model_starts_keeps_the_acp_ending_off(self) -> None:
        state = self._state("spawn")
        state.on_update({"sessionUpdate": "tool_call", **LATE_CALL, "status": "in_progress"})
        state.on_prompt_response(_response(5, {"stopReason": "end_turn", "usage": _usage(100, 5)}), more=False)
        spawn = {"toolCallId": "call_spawn", "name": "invoke_subagent", "kind": "other", "rawInput": {"Role": "w"}}
        for update in ({"sessionUpdate": "tool_call_update", **LATE_CALL, "status": "completed"},
                       {"sessionUpdate": "tool_call", **spawn, "status": "in_progress"},
                       {"sessionUpdate": "tool_call_update", **spawn, "status": "completed"},
                       {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "\n\nLaunched a worker."}},
                       {"sessionUpdate": "usage_update", "used": 900, "size": 1048576}):
            state.on_update(update)
        self.assertFalse(state.acp_settled())
        live = self._live("spawn", _StubClient())
        self.assertIsNone(self.runner._wait_verdict(live, state, quiet=999))
        self.runner._forget_turn("spawn")

    def test_a_follow_up_is_read_once_without_an_echo(self) -> None:
        self.fake_env(FAKE_AGY_NO_ECHO="1")
        reads: list[str] = []
        thread, holder = self.run_in_background("sleep 1")
        self.assertTrue(self.wait_for(lambda: self.runner.turn_started("turn-1")))
        self.assertTrue(self.runner.send_input("turn-1", "第二句", on_read=lambda: reads.append("read")))
        thread.join(20)
        self.assertEqual(holder[0].status, "done", holder[0].error)
        self.assertIn("完成：第二句", holder[0].final_text or "")
        self.assertEqual(reads, ["read"])
        self.assertFalse([m for m in self.received_of() if ((m.get("params") or {}).get("update") or {}).get("sessionUpdate")
                          == "user_message_chunk"])
        reads.clear()
        thread, holder = self.run_in_background("bg 2", turn_id="turn-2")
        self.assertTrue(self.wait_for(lambda: self.runner.is_active("turn-2") and self.runner._turns["turn-2"].after_response, 10))
        self.assertTrue(self.runner.send_input("turn-2", "还在吗", on_read=lambda: reads.append("read")))
        thread.join(20)
        self.assertEqual(holder[0].status, "done", holder[0].error)
        self.assertIn("完成：还在吗", holder[0].final_text or "")
        self.assertEqual(reads, ["read"])

    def test_with_an_echo_the_receipt_still_waits_for_it(self) -> None:
        client = _StubClient()
        live = self._live("echo", client, outstanding=[1], messages=1, echoed=1)
        reads: list[str] = []
        with self.runner._lock:
            ar._watch_read(self.runner._read_hooks, self.runner._read_count, "echo", 2, lambda: reads.append("read"))
            self.runner._read_count["echo"] = 1
        live.unread.append(2)
        state = self._state("echo")
        client.events.put(_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "rest"}}))
        client.events.put(None)
        self.runner._loop("echo", live, state)
        self.assertEqual(reads, [])
        self.runner._on_update("echo", live, {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "x"}}, state)
        self.assertTrue(self.wait_for(lambda: reads == ["read"]))
        self.runner._forget_turn("echo")


class HeldPromptTests(AntigravityRunnerTests):

    HOLD = True

    def setUp(self) -> None:
        super().setUp()
        self.fake_env(FAKE_AGY_HOLD="1")

    def test_a_follow_up_while_the_prompt_is_held_is_answered_apart_and_read_once(self) -> None:
        reads: list[str] = []
        thread, holder = self.run_in_background("bg 1.5")
        def answered_and_held() -> bool:
            try:
                kinds = [((m.get("params") or {}).get("update") or {}).get("sessionUpdate") for m in self.received_of()]
            except OSError:
                return False
            return "agent_message_chunk" in kinds and "usage_update" in kinds[kinds.index("agent_message_chunk"):]
        self.assertTrue(self.wait_for(answered_and_held))
        self.assertTrue(self.runner.send_input("turn-1", "顺便问一句", on_read=lambda: reads.append("read")))
        thread.join(20)
        result = holder[0]
        self.assertEqual(result.status, "done", result.error)
        self.assertEqual(result.final_text, self.BG_ANSWER + "\n\n---\n\n完成：顺便问一句\n\n" + self.BG_DONE)
        self.assertEqual(reads, ["read"])
        self.assertEqual(self.prompts_of(), ["bg 1.5", "顺便问一句"])
        self.assertNotIn("没有跑完", result.final_text)

    def test_a_limit_reached_as_a_message_goes_in_does_not_end_the_turn(self) -> None:
        live = self._live("race", _StubClient())
        state = self._state("race")
        state.tools = {"c-1": {"name": "run_command", "kind": "execute", "status": "in_progress"}}
        before = live.messages
        live.messages += 1
        self.assertIsNone(self.runner._end_held("race", live, state, "x", before))
        self.assertFalse(live.closed)
        self.assertFalse(state.held_open)
        self.assertTrue(self.runner._end_held("race", live, state, "x", live.messages))
        self.assertTrue(live.closed)
        self.runner._forget_turn("race")

    def test_a_held_prompt_ended_on_a_limit_still_counts_its_usage(self) -> None:
        self.runner.idle_timeout = 1.5
        self.runner.pricing = PRICING
        result = self.run_turn("bg forever")
        self.assertEqual(result.status, "done", result.error)
        self.assertAlmostEqual(result.cost_usd or 0.0, ((1000 + 200) * 10 + 800 * 1 + 50 * 50) / 1_000_000)

    def test_a_held_prompt_lives_on_hook_calls_and_transcript_growth(self) -> None:
        live = self._live("held", _StubClient())
        state = self._state("held")
        long_ago = time.monotonic() - 100
        state.last_event = live.last_hook = long_ago
        live.subagent_ids = ["w-1"]
        worker = self._parent_transcript("w-1", [{"step_index": 0, "type": "USER_INPUT", "content": "x"}])
        self.assertLess(self.runner._quiet_while_held(live, state), 1)
        state.last_growth = long_ago
        self.assertGreater(self.runner._quiet_while_held(live, state), 99)
        live.last_hook = time.monotonic()
        self.assertLess(self.runner._quiet_while_held(live, state), 1)
        live.last_hook = long_ago
        with worker.open("a", encoding="utf-8") as handle:
            handle.write("{}\n")
        self.assertLess(self.runner._quiet_while_held(live, state), 1)
        self.runner._forget_turn("held")

    def test_a_held_prompt_is_not_ended_at_the_idle_limit_while_its_worker_works(self) -> None:
        self.runner.idle_timeout = 1.2
        self.fake_env(FAKE_AGY_WORKER_SECONDS="0.6")
        started = time.monotonic()
        result = self.run_turn("workers 4 quiet")
        self.assertGreater(time.monotonic() - started, 2.4)
        self.assertEqual(result.status, "done", result.error)
        self.assertIn("All 4 worker(s) reported", result.final_text or "")
        self.assertNotIn("没有任何动静", result.final_text or "")


_RUN_BOTH_WAYS = {
    "test_a_daemon_holds_nothing",
    "test_a_daemon_the_woken_model_starts_holds_nothing",
    "test_a_woken_model_that_speaks_before_its_command_keeps_every_part",
    "test_a_subagents_tool_calls_follow_this_turns_policy",
    "test_an_orchestrator_turn_waits_for_its_workers_and_returns_their_summary",
    "test_plain_delegation_waits_for_the_sub_agents_report",
    "test_manual_mode_asks_about_each_workers_write_and_a_denial_reaches_the_worker",
    "test_the_wait_ends_at_the_idle_limit_and_says_who_never_reported",
    "test_the_wait_ends_at_the_total_limit",
    "test_stop_during_the_wait_ends_the_turn_as_interrupted",
    "test_a_message_during_the_wait_is_a_new_prompt_and_the_wait_goes_on",
    "test_without_a_readable_transcript_the_wait_degrades_to_the_hooks_reports",
    "test_a_follow_up_that_never_answers_during_the_wait_hits_the_idle_limit",
    "test_an_ordinary_turn_parses_no_transcript_and_a_wait_reads_only_what_is_new",
    "test_a_follow_up_during_the_wait_answered_mid_sentence_stays_whole",
    "test_a_background_command_holds_the_turn_until_the_model_answers_its_end",
    "test_the_woken_models_command_goes_through_the_hook_in_both_modes",
    "test_a_command_that_ended_inside_the_prompt_adds_no_wait_and_reads_nothing",
    "test_a_command_that_never_ends_holds_the_turn_to_the_idle_limit_and_says_so",
    "test_stop_during_the_wait_for_a_background_command",
    "test_a_worker_and_a_background_command_outstanding_together",
    "test_both_outstanding_at_the_idle_limit_are_named_in_one_note",
    "test_without_a_readable_transcript_the_background_wait_degrades",
    "test_a_background_task_of_an_earlier_turn_does_not_hold_this_one",
    "test_a_chain_of_background_commands_holds_the_turn_to_the_last_answer",
    "test_a_follow_up_during_a_chain_does_not_end_the_turn_before_the_second_command",
    "test_a_task_that_ends_right_after_the_response_is_not_waited_for_to_the_idle_limit",
    "test_a_worker_turn_without_a_transcript_still_ends_on_the_quiet_spell",
}
for _name in [name for name in vars(AntigravityRunnerTests) if name.startswith("test_") and name not in _RUN_BOTH_WAYS]:
    setattr(AfterResponseUpdatesTests, _name, None)
    setattr(HeldPromptTests, _name, None)
assert _RUN_BOTH_WAYS <= set(vars(AntigravityRunnerTests))


if __name__ == "__main__":
    unittest.main()
