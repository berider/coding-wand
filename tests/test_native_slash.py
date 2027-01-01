
from __future__ import annotations

import inspect
import json
import re
import sqlite3
import types
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

import test_claude_runner
import test_executor
import test_ingress
from test_ingress import STREAM
from coding_wand import i18n, native_slash
from coding_wand.antigravity_runner import available_commands
from coding_wand.claude_runner import (
    COMPACT_PROMPT, compact_prompt, initialize_commands, is_compaction, printed_text, slash_commands,
)
from coding_wand.i18n import tr
from coding_wand.i18n_en import EN
from coding_wand.ingress import (
    BOT_COMMANDS,
    CODEX_COMMAND_TEXT,
    COMPACT_INSTRUCTIONS_USAGE,
    COMPACT_NO_INSTRUCTIONS_TEXT,
    COMPACT_USAGE_FOR,
    EMPTY_TOPIC_TEXT,
    HELP_TEXT,
    TOPIC_FREE_COMMANDS,
    UNBOUND_TEXT,
    UNKNOWN_COMMAND_TEXT,
    Ingress,
    Reply,
    StopRequested,
    TurnInput,
    TurnQueued,
)
from coding_wand.native_sync import chain_turns

CONTEXT_SAID = "Context: 42k of 200k tokens used.\n收到「{text}」"
COST_SAID = "Total cost: $0.0100 (this session)\n收到「{text}」"


def borrowed(case: unittest.TestCase, harness: type[unittest.TestCase], *, native: bool) -> Any:
    made = harness("setUp")
    made.setUp()
    case.addCleanup(made.doCleanups)
    if native:
        made.settings = replace(made.settings, native_slash=True)
        made.ingress.settings = made.settings
        if hasattr(made, "executor"):
            made.executor.settings = made.settings
    return made


def told(actions: tuple, root: str) -> list[tuple]:
    out = []
    for action in actions:
        if isinstance(action, Reply):
            out.append(("reply", action.topic, action.content.replace(root, "<root>")))
        elif isinstance(action, TurnQueued):
            out.append(("queued", action.turn["kind"], action.turn["prompt"], action.turn["model_override"]))
        elif isinstance(action, TurnInput):
            out.append(("input", action.input["text"]))
        else:
            out.append((type(action).__name__, getattr(action, "reason", None)))
    return out


class CommandNameTests(unittest.TestCase):
    def test_what_names_a_command(self) -> None:
        for text, name in (
            ("/context", "context"), ("/code-review base main", "code-review"), ("/plugin:skill x", "plugin:skill"),
            ("/mcp__files__list", "mcp__files__list"), ("/__remote-workflow", "__remote-workflow"),
            ("/Compact", "Compact"), ("/goal 写测试\n第二行", "goal"), ("/bot stop", "bot"), ("/zcb stop", "zcb"), ("/2fa", "2fa"),
            ("/tmp 里有什么", "tmp"),
        ):
            self.assertEqual(native_slash.command_name(text), name, text)
        for text in ("/srv/project/file.py 这个文件", "/tmp/", "/tmp/out.log", "/etc/hosts", "/file.py", "/", "/ context",
                     "/-rf", "/:x", "/总结 一下", "/a,b", "//context", "context", "", "/a|b"):
            self.assertIsNone(native_slash.command_name(text), text)

    def test_the_table_of_what_the_bot_carries_out(self) -> None:
        self.assertEqual(native_slash.CARRIED_OUT, {"claude": ("compact", "review"), "codex": ("compact", "review"),
                                                    "antigravity": ("compact",)})
        self.assertLessEqual({name for names in native_slash.CARRIED_OUT.values() for name in names}, BOT_COMMANDS)
        self.assertEqual((native_slash.RESERVED, native_slash.RESERVED_SPELLINGS), ("bot", ("bot", "zcb")))
        self.assertTrue(BOT_COMMANDS.isdisjoint(native_slash.RESERVED_SPELLINGS))
        listed = native_slash.carried_out("codex")
        self.assertEqual([item["name"] for item in listed], ["compact", "review"])
        self.assertEqual(listed[0], {"name": "compact", "description": "压缩会话上下文；带模型名时只这一次用那个模型压", "hint": "[模型]"})
        with i18n.use("en"):
            self.assertEqual(native_slash.carried_out("codex")[1], {
                "name": "review", "description": "Codex's own code review, as a turn of this session",
                "hint": "[base <branch> | commit <commit> | instructions]"})
        self.assertEqual(native_slash.carried_out("nosuch"), [])
        for text, line in (("/bot stop", "/stop"), ("/BOT  new claude /dir\n", "/new claude /dir\n"), ("/bot", "/"), ("/bot\nstatus", "/status"),
                           ("/zcb stop", "/stop"), ("/ZCB  new claude /dir\n", "/new claude /dir\n"), ("/zcb", "/"), ("/zcb\nstatus", "/status"),
                           ("/bot zcb stop", "/zcb stop"),
                           ("/botx", None), ("/zcbx", None), ("/bots", None), ("/stop", None), ("bot stop", None), ("zcb stop", None), ("", None)):
            self.assertEqual(native_slash.unwrapped(text), line, text)

    def test_the_prompt_of_a_compaction(self) -> None:
        self.assertEqual((compact_prompt(), compact_prompt("  "), compact_prompt(" 只留结论\n第二行 ")),
                         ("/compact", "/compact", "/compact 只留结论\n第二行"))
        for prompt in ("/compact", " /compact\n", "/compact 只留结论", "/compact\n只留结论"):
            self.assertTrue(is_compaction(prompt), prompt)
        for prompt in ("", "compact", "/compacts", "/compact-all x", "/Compact", "说 /compact", "/context", "/code-review /compact"):
            self.assertFalse(is_compaction(prompt), prompt)

    def test_the_lists_the_clis_report(self) -> None:
        answer = {"type": "control_response", "response": {"subtype": "success", "request_id": "r1", "response": {
            "commands": [{"name": "context", "description": " Show the context ", "argumentHint": "", "builtin": True},
                         {"name": "tidy", "description": "Tidy a file", "argumentHint": "<file>", "aliases": ["neat"]},
                         {"name": "only-here", "description": "Not in init"}, "odd", {"description": "nameless"}],
            "models": []}}}
        described = initialize_commands(answer)
        self.assertEqual(len(described), 5)
        self.assertEqual(slash_commands(["context", "tidy", "plain", 7], described), (
            {"name": "context", "description": "Show the context", "hint": ""},
            {"name": "tidy", "description": "Tidy a file", "hint": "<file>"},
            {"name": "plain", "description": "", "hint": ""}))
        self.assertEqual(slash_commands(["context"], None), ({"name": "context", "description": "", "hint": ""},))
        self.assertEqual([item["name"] for item in slash_commands(None, described)], ["context", "tidy", "only-here"])
        self.assertIsNone(slash_commands(None, None))
        self.assertEqual(slash_commands([], None), ())
        for other in ({"type": "control_response", "response": {"subtype": "error", "error": "no"}},
                      {"type": "control_response", "response": {"subtype": "success", "response": {"mcpServers": []}}},
                      {"type": "control_response", "response": {"subtype": "success"}}, {"type": "control_response"}):
            self.assertIsNone(initialize_commands(other), other)
        self.assertEqual(available_commands({"sessionUpdate": "available_commands_update", "availableCommands": [
            {"name": "goal", "description": "Run until done"}, {"name": "web", "description": "Search", "input": {"hint": "query"}},
            {"name": "bare"}, "odd", {"description": "nameless"}]}), (
            {"name": "goal", "description": "Run until done", "hint": ""}, {"name": "web", "description": "Search", "hint": "query"},
            {"name": "bare", "description": "", "hint": ""}))
        self.assertIsNone(available_commands({"sessionUpdate": "available_commands_update"}))
        self.assertEqual(slash_commands(["dataviz", "context", "blank", "odd"], [
            {"name": "dataviz", "description": "Use this skill whenever you are about to create ANY chart", "argumentHint": "",
             "menuDescription": " Chart and dashboard design guidance "},
            {"name": "context", "description": "Show current context usage", "argumentHint": ""},
            {"name": "blank", "description": "Its description", "menuDescription": "  "},
            {"name": "odd", "description": "Its description", "menuDescription": 7}]), (
            {"name": "dataviz", "description": "Chart and dashboard design guidance", "hint": ""},
            {"name": "context", "description": "Show current context usage", "hint": ""},
            {"name": "blank", "description": "Its description", "hint": ""},
            {"name": "odd", "description": "Its description", "hint": ""}))
        self.assertEqual(printed_text("<local-command-stdout> 42k </local-command-stdout>"), "42k")
        self.assertEqual(printed_text("<local-command-stdout>a</local-command-stdout><local-command-stderr>b</local-command-stderr>"), "a\nb")
        self.assertEqual((printed_text(" plain text "), printed_text(None)), ("plain text", ""))


class HintTests(unittest.TestCase):

    def test_the_names_are_the_ones_the_bot_carries_out(self) -> None:
        dispatched = set(re.findall(r'name == "/([a-z]+)"', inspect.getsource(Ingress._command)))
        self.assertEqual(dispatched, set(BOT_COMMANDS))
        self.assertLessEqual({name[1:] for name in TOPIC_FREE_COMMANDS}, BOT_COMMANDS)

    def test_with_the_setting_on_the_hints_name_the_commands_as_they_are_typed(self) -> None:
        from coding_wand import __main__ as main_module

        self.addCleanup(i18n.set_rewrite, None)
        self.addCleanup(i18n.set_default, i18n.DEFAULT)
        for native in (True, False):
            settings = types.SimpleNamespace(
                native_slash=native, default_language="zh", max_upload_mb=1, max_turn_upload_mb=1, turn_log_days=1,
                state_dir=Path("/nonexistent/state"), data_dir=Path("/nonexistent/data"))
            with mock.patch.object(main_module, "load_settings", return_value=settings), \
                    mock.patch.object(main_module, "cmd_check", return_value=0) as checked, \
                    mock.patch.object(main_module.logging, "basicConfig"), \
                    mock.patch.object(main_module, "attachments_module", types.SimpleNamespace()), \
                    mock.patch.object(main_module, "diskspace", types.SimpleNamespace()), \
                    mock.patch.object(main_module, "housekeeping", types.SimpleNamespace()):
                self.assertEqual(main_module.main(["check"]), 0)
            checked.assert_called_once_with(settings)
            self.assertEqual(tr(UNKNOWN_COMMAND_TEXT), "未知命令，`/help` 查看可用命令。", native)
            self.assertIn("用 `/new <claude|codex|antigravity> [目录]` 新建", tr(UNBOUND_TEXT))
            self.assertTrue(all(line.startswith("- `/") and not line.startswith("- `/bot ")
                                for line in tr(HELP_TEXT).splitlines() if line.startswith("- ")))

    def test_the_pass_that_is_switched_on_nowhere_names_every_command_with_the_reserved_name(self) -> None:
        rewrite = native_slash.zcb_hints(BOT_COMMANDS)
        plain = re.compile(r"(?<![\w/.:-])/(" + "|".join(sorted(BOT_COMMANDS, key=len, reverse=True)) + r")(?![\w/-])")
        changed = 0
        for template in [*EN, *EN.values()]:
            said = rewrite(template)
            self.assertEqual(said.replace("/bot ", "/"), template, template[:60])
            self.assertEqual(rewrite(said), said, template[:60])
            left = [found.group(0) for found in plain.finditer(said)]
            if "agy -p /usage" in template:
                self.assertEqual(left, ["/usage"], template[:60])
                self.assertIn("`agy -p /usage`", said)
            else:
                self.assertEqual(left, [], template[:60])
            changed += said != template
        self.assertGreater(changed, 150)
        self.assertEqual(rewrite("`/stop` 可中止；发 /stop，或 `/queue cancel 1`。"), "`/bot stop` 可中止；发 /bot stop，或 `/bot queue cancel 1`。")
        for kept in ("`/user_uploads/1/ab/help`", "images/files attached", "https://example.org/help", "`/usage-credits`",
                     "`/helpful`", "`/srv/new/x`", "/tmp/stop.txt", "a/b", "`/{name}`", "x.com/status", "`/bot stop`"):
            self.assertEqual(rewrite(kept), kept)

    def test_tr_applies_the_pass_to_the_template_and_never_to_a_parameter(self) -> None:
        self.addCleanup(i18n.set_rewrite, None)
        self.assertEqual(tr(UNKNOWN_COMMAND_TEXT), "未知命令，`/help` 查看可用命令。")
        i18n.set_rewrite(native_slash.zcb_hints(BOT_COMMANDS))
        self.assertEqual(tr(UNKNOWN_COMMAND_TEXT), "未知命令，`/bot help` 查看可用命令。")
        self.assertEqual(tr("会话已改名为「{name}」。", name="`/stop`"), "会话已改名为「`/stop`」。")
        self.assertIn("用 `/bot new <claude|codex|antigravity> [目录]` 新建", tr(UNBOUND_TEXT))
        self.assertEqual(tr("`/keepalive`"), "`/bot keepalive`")
        entries = [line for line in tr(HELP_TEXT).splitlines() if line.startswith("- ")]
        self.assertTrue(entries and all(line.startswith("- `/bot ") for line in entries), entries)
        with i18n.use("en"):
            self.assertEqual(tr(UNKNOWN_COMMAND_TEXT), "No such command. `/bot help` has the list.")
            self.assertEqual(tr(CODEX_COMMAND_TEXT, name="context", commands="`/compact`, `/review`"),
                             "Codex's `/context` doesn't work here: Codex's protocol has no way to pass on a command you type. "
                             "The Codex commands that do work here: `/compact`, `/review`.")
        i18n.set_rewrite(None)
        self.assertEqual(tr(UNKNOWN_COMMAND_TEXT), "未知命令，`/help` 查看可用命令。")


class IngressRuleTests(unittest.TestCase):

    def setUp(self) -> None:
        self.off = borrowed(self, test_ingress.IngressTests, native=False)
        self.on = borrowed(self, test_ingress.IngressTests, native=True)

    def both(self, plain: str, native: str | None = None, **where: Any) -> list[tuple]:
        before = told(self.off.message(plain, **where), self.off.temporary.name)
        after = told(self.on.message(plain if native is None else native, **where), self.on.temporary.name)
        self.assertEqual(before, after, plain)
        return before

    def test_off_every_message_that_begins_with_a_slash_is_the_bots_command_line_as_it_came(self) -> None:
        for text in ("/stop", "/bot stop", "/zcb stop", "/BOT", "/ZCB", "/context", "/nosuch x", "/srv/project/file.py 看看", "/", "/-x", "/总结",
                     "/compact 只留结论", "/new claude proj", "/Help"):
            self.assertEqual(self.off.ingress._slash(text), ("bot", text), text)

    def test_on_a_name_of_the_bots_is_the_bots_and_any_other_name_the_clis(self) -> None:
        decide = self.on.ingress._slash
        for name in sorted(BOT_COMMANDS):
            for text in (f"/{name}", f"/{name.upper()} 参数 a/b.txt", f"/{name.capitalize()}\n第二行"):
                self.assertEqual(decide(text), ("bot", text), text)
            for word in ("/bot", "/zcb", "/Bot"):
                self.assertEqual(decide(f"{word} {name} x"), ("bot", f"/{name} x"))
        for text in ("/clear", "/cost", "/init", "/code-review base main", "/goal 写测试", "/plugin:skill x", "/helpful",
                     "/stopx", "/new-thing", "/usage-credits", "/permissions", "/resume", "/model:x", "/review_all",
                     "/nosuch", "/botx stop", "/bots", "/zcbx stop"):
            self.assertEqual(decide(text), ("cli", text), text)
        for text in ("/srv/project/file.py 看看", "/stop/now", "/help.md", "/", "/-stop", "/总结"):
            self.assertEqual(decide(text), ("text", text), text)

    def test_off_the_reserved_name_and_the_clis_commands_are_unknown_commands(self) -> None:
        self.off.message("/new claude proj")
        for text in ("/bot", "/bot help", "/bot stop", "/zcb stop", "/cost", "/goal 写测试", "/srv/project/file.py 这个文件", "/", "/-x"):
            self.assertEqual(self.off.message(text), (Reply(STREAM, "Task one", UNKNOWN_COMMAND_TEXT),), text)
        self.assertEqual(self.off.state.list_turns(self.off.state.resolve_session(stream_id=STREAM, topic="Task one")["id"]), [])
        self.assertEqual(self.off.message("/bot help", topic=""), (Reply(STREAM, "", EMPTY_TOPIC_TEXT),))
        self.assertEqual(self.off.message("/help", topic=""), (Reply(STREAM, "", HELP_TEXT),))

    def scripted(self, typed: Any) -> None:
        script = [
            "/help", "/status", "/nosuch", "/language", "/sessions", "/sessions claude", "/usage bad", "/find", "/attach claude",
            "/new", "/new nosuch", "/new claude nowhere", "/new claude proj", "/new claude proj", "/status", "/context",
            "/model bad name!", "/effort BAD!", "/autocompact", "/autocompact 40万", "/autocompact auto", "/permission",
            "/permission manual", "/keepalive", "/keepalive off", "/keepalive nonsense", "/queue", "/queue cancel 3", "/stop",
            "/compact", "/review", "/review base main", "/recap", "/btw", "/rename", "/rename 新的名字", "/fork", "/rewind",
            "/rewind -2", "/restore", "/diff 预览", "/send", "/send nosuch.txt", "/discard", "/restart nonsense", "/upgrade nosuch",
            "/language en", "/status", "/help", "/language zh", "/COMPACT", "/Stop", "/close", "/status",
        ]
        for line in script:
            self.both(line, typed(line))

    def test_a_typed_name_of_the_bots_is_that_command_with_the_same_replies(self) -> None:
        self.scripted(lambda line: "/bot nosuch" if line == "/nosuch" else line)

    def test_the_reserved_word_before_is_every_bot_command_too(self) -> None:
        self.scripted(lambda line: "/zcb " + line[1:])

    def test_the_reserved_word_is_every_bot_command_with_the_same_replies(self) -> None:
        self.scripted(lambda line: "/bot " + line[1:])
        self.on.message("/BOT new claude proj")
        self.assertIsNotNone(self.on.state.resolve_session(stream_id=STREAM, topic="Task one"))
        self.assertIn("后端：claude", self.on.message("/bot\n  status")[0].content)
        for line in ("/help", "/language", "/sessions claude", "/find", "/status", "/new claude proj"):
            self.both(line, "/bot " + line[1:], topic="")
            self.both(line, "/zcb " + line[1:], topic="")
            self.both(line, topic="")
        for text in ("/bot", "/bot nosuch", "/context", "/cost", "/srv/project/file.py"):
            self.assertEqual(self.on.message(text, topic=""), (Reply(STREAM, "", EMPTY_TOPIC_TEXT),), text)

    def test_the_reserved_word_alone_or_with_no_bot_command_is_the_unknown_command_reply(self) -> None:
        for bound in (False, True):
            for text in ("/bot", "/bot ", "/bot nosuch", "/bot /help", "/bot bot help", "/bot zcb help", "/bot context7",
                         "/zcb", "/zcb nosuch", "/zcb zcb help"):
                self.assertEqual(self.on.message(text), (Reply(STREAM, "Task one", UNKNOWN_COMMAND_TEXT),), text)
            self.on.message("/bot new claude proj")

    def test_messages_that_are_no_commands_go_the_same_way_off_and_on(self) -> None:
        for harness in (self.off, self.on):
            harness.message("/bot new claude proj" if harness is self.on else "/new claude proj")
        self.both("hello", topic="Unbound")
        self.both("[a.png](/user_uploads/1/ab/a.png)")
        (first,) = self.both("先做这个 [b.txt](/user_uploads/1/cd/b.txt)")
        self.assertEqual(first[:2], ("queued", "task"))
        self.both("> /cost\n\n这是引用后面的话")
        self.both("```quote\n/bot stop\n```\n再说一句")
        self.both("[c.png](/user_uploads/1/ef/c.png) /cost")
        self.both("@**Bot** /status")
        for harness in (self.off, self.on):
            session = harness.state.resolve_session(stream_id=STREAM, topic="Task one")
            self.assertEqual(len(harness.state.queued_turns(session["id"])), 1)
            harness.state.claim_next_turn(1)
        (steered,) = self.both("任务在跑时再说一句")
        self.assertEqual(steered, ("input", "任务在跑时再说一句"))
        (alone,) = self.both("[d.png](/user_uploads/1/gh/d.png)")
        self.assertEqual(alone[0], "input")

    def test_the_compaction_and_the_review_take_the_bots_path_typed_bare(self) -> None:
        for backend in ("claude", "codex"):
            topic = f"T {backend}"
            self.off.message(f"/new {backend} proj", topic=topic)
            self.on.message(f"/new {backend} proj", topic=topic)
            self.both("/compact", topic=topic)
            self.both("/compact sonnet", topic=topic)
            (queued,) = self.both("/review", topic=topic)
            self.assertEqual(queued[:3], ("queued", "review", "/review"))
            self.both("/review base main" if backend == "claude" else "/review base", topic=topic)
            for harness in (self.off, self.on):
                session = harness.state.resolve_session(stream_id=STREAM, topic=topic)
                harness.state.update_session(session["id"], cli_session_id="11111111-2222-3333-4444-555555555555"
                                             if backend == "claude" else "22222222-2222-3333-4444-555555555555")
            (compact, queued) = self.both("/compact", topic=topic)
            self.assertEqual(queued[:3], ("queued", "compact", "/compact"))
            self.assertIn("压缩排在它们后面", compact[2])
        self.off.message("/new agy proj", topic="T agy")
        self.on.message("/new agy proj", topic="T agy")
        self.both("/compact", topic="T agy")
        (said,) = self.both("/review 看看改动", topic="T agy")
        self.assertIn("没有 Bot 能启动的自带审查", said[2])

    def test_a_cli_command_is_a_turn_of_its_own_as_written(self) -> None:
        self.on.message("/bot new claude proj")
        session = self.on.state.resolve_session(stream_id=STREAM, topic="Task one")
        written = "/tidy  第一行 [a.png](/user_uploads/1/ab/a.png)\n\n第二行"
        (queued,) = self.on.message(written)
        self.assertIsInstance(queued, TurnQueued)
        self.assertEqual((queued.turn["kind"], queued.turn["prompt"], queued.turn["model_override"]), ("command", written, None))
        self.assertEqual(self.on.state.pending_attachments(session["id"]), [])
        (after,) = self.on.message("接着说")
        self.assertEqual((after.turn["kind"], after.turn["prompt"]), ("task", "接着说"))
        self.assertEqual(self.on.state.get_turn(queued.turn["id"])["prompt"], written)
        self.assertEqual(type(self.on.message(written, message_id=queued.turn["source_message_id"])[0]).__name__, "Ignored")

    def test_a_cli_command_while_a_turn_runs_waits_its_turn_and_takes_no_follow_up(self) -> None:
        self.on.message("/bot new claude proj")
        session = self.on.state.resolve_session(stream_id=STREAM, topic="Task one")
        self.on.message("长任务")
        running = self.on.state.claim_next_turn(1)
        said, queued = self.on.message("/cost")
        self.assertEqual(said.content, "有任务在跑或在排队，`/cost` 排在它们后面：命令不能中途交给正在跑的任务，"
                                       "轮到时自动执行；`/queue` 查看。")
        self.assertIsInstance(queued, TurnQueued)
        self.assertEqual((queued.turn["kind"], queued.turn["status"]), ("command", "queued"))
        self.assertEqual(self.on.state.turn_inputs_for(running["id"]), [])
        self.on.state.finish_turn(running["id"], "done", final_text="ok")
        self.assertEqual(self.on.state.claim_next_turn(1)["id"], queued.turn["id"])
        *said, waits = self.on.message("命令在跑时说一句")
        self.assertIsInstance(waits, TurnQueued)
        self.assertEqual([reply.content for reply in said], ["现在已有 1 个任务在跑（最多同时 1 个），这条排着，有空位自动开始。"])
        self.assertEqual((waits.turn["kind"], waits.turn["prompt"]), ("task", "命令在跑时说一句"))
        self.assertEqual(self.on.state.turn_inputs_for(queued.turn["id"]), [])
        self.on.message("/more")
        listing = self.on.message("/bot queue")[0].content
        self.assertIn("运行中：「/cost」", listing)
        self.assertIn("2. 「/more」", listing)
        (stop,) = self.on.message("/bot stop")
        self.assertIsInstance(stop, StopRequested)
        self.assertEqual((stop.turn["id"], len(stop.cancelled)), (queued.turn["id"], 2))
        self.assertEqual(self.on.state.queued_turns(session["id"]), [])

    def compactable(self, backend: str, topic: str = "Task one") -> dict:
        catalogue = {**test_ingress.CATALOGUE, "antigravity": [
            test_ingress.ModelInfo(value="gemini-4-carbon", display="Gemini 4 Carbon")]}
        for harness in (self.off, self.on):
            harness.ingress.resolve_model = test_ingress.resolve_from(catalogue)
            harness.message(f"/new {backend} proj", topic=topic)
            harness.state.update_session(harness.state.resolve_session(stream_id=STREAM, topic=topic)["id"],
                                         cli_session_id="12345678-1234-4123-8123-123456789abc")
        return self.on.state.resolve_session(stream_id=STREAM, topic=topic)

    def test_compact_takes_the_bots_model_first_and_else_the_clis_instructions(self) -> None:
        session = self.compactable("claude")
        waiting = lambda: [(turn["kind"], turn["prompt"], turn["model_override"])
                           for turn in self.on.state.queued_turns(session["id"])]
        (queued,) = self.on.message("/compact 只留结论和没做完的事")
        self.assertEqual((queued.turn["kind"], queued.turn["prompt"], queued.turn["model_override"]),
                         ("compact", "/compact 只留结论和没做完的事", None))
        _told, lines = self.on.message("/Compact   Keep only the decisions\nand what is still open  ")
        self.assertEqual(lines.turn["prompt"], "/compact Keep only the decisions\nand what is still open")
        _told, reserved = self.on.message("/bot compact 一句话就够")
        self.assertEqual((reserved.turn["kind"], reserved.turn["prompt"]), ("compact", "/compact 一句话就够"))
        (again,) = self.on.message("/compact 一句话就够")
        self.assertIn("同样的压缩已经在排队", again.content)
        self.assertEqual(len(waiting()), 3)
        _told, cheap = self.on.message("/compact SONNET force")
        self.assertEqual((cheap.turn["kind"], cheap.turn["prompt"], cheap.turn["model_override"]),
                         ("compact", COMPACT_PROMPT, "claude-sonnet-5-5[1m]"))
        (warm,) = self.on.message("/compact haiku 只留结论")
        self.assertIn("缓存可能还热着", warm.content)
        before = waiting()
        usage = "".join(COMPACT_USAGE_FOR["claude"]) + COMPACT_INSTRUCTIONS_USAGE["claude"]
        for text, word in (("/compact sonet", "sonet"), ("/compact sonet force", "sonet"), ("/compact force", "force"),
                           ("/compact gpt-7-nova 确定", "gpt-7-nova"), ("/bot compact brief", "brief")):
            self.assertEqual(self.on.message(text), (Reply(STREAM, "Task one", f"目录里没有 `{word}`。\n{usage}"),), text)
        self.assertIn("还可以 `/compact <说明>`", usage)
        self.assertEqual(waiting(), before)
        def unreadable(backend: str, name: str) -> None:
            raise OSError("network down")
        self.on.ingress.resolve_model = unreadable
        _told, blind = self.on.message("/compact 不看目录也能压")
        self.assertEqual(blind.turn["prompt"], "/compact 不看目录也能压")
        (unknown,) = self.on.message("/compact keep the decisions")
        self.assertIn("查不到 claude 的模型目录", unknown.content)

    def test_compact_instructions_are_refused_where_the_compaction_takes_none(self) -> None:
        for backend, agent in (("codex", "Codex"), ("antigravity", "Antigravity")):
            topic = f"T {backend}"
            session = self.compactable(backend, topic)
            for text in ("/compact 只留结论", "/compact keep only the decisions", "/bot compact 只留结论"):
                self.assertEqual(self.on.message(text, topic=topic), (Reply(STREAM, topic, tr(
                    COMPACT_NO_INSTRUCTIONS_TEXT, agent=agent)),), text)
            self.assertEqual(self.on.message("/compact 只留结论", topic=topic)[0].content,
                             f"{agent} 的压缩不接受说明，这次没有压缩。`/compact` 后面只能是模型名；不带参数就用本会话当前的模型压。")
            self.assertEqual(self.on.state.queued_turns(session["id"]), [])
            wrong = self.on.message("/compact nosuchmodel", topic=topic)[0].content
            self.assertTrue(wrong.endswith(tr(COMPACT_INSTRUCTIONS_USAGE[backend])), wrong)
            self.assertIn("不接受说明", wrong)
            (plain,) = self.both("/compact", topic=topic)
            self.assertEqual(plain[1:3], ("compact", COMPACT_PROMPT))

    def test_off_compact_takes_a_model_and_nothing_else(self) -> None:
        session = self.compactable("claude")
        usage = "".join(COMPACT_USAGE_FOR["claude"])
        for text, word in (("/compact 只留结论和没做完的事", "只留结论和没做完的事"), ("/compact keep only the decisions", "keep"),
                           ("/compact sonet", "sonet")):
            self.assertEqual(self.off.message(text), (Reply(STREAM, "Task one", f"目录里没有 `{word}`。\n{usage}"),), text)
        self.assertNotIn("说明", usage.split("\n")[0])
        off = self.off.state.resolve_session(stream_id=STREAM, topic="Task one")
        self.assertEqual(self.off.state.queued_turns(off["id"]), [])
        self.assertEqual(self.on.state.queued_turns(session["id"]), [])
        def unreadable(backend: str, name: str) -> None:
            raise OSError("network down")
        self.off.ingress.resolve_model = unreadable
        self.assertIn("查不到 claude 的模型目录", self.off.message("/compact 只留结论")[0].content)

    def test_codex_has_no_channel_one_sentence_and_nothing_sent(self) -> None:
        self.on.message("/bot new codex proj")
        session = self.on.state.resolve_session(stream_id=STREAM, topic="Task one")
        for text, name in (("/init", "init"), ("/mcp list", "mcp"), ("/Clear", "Clear"), ("/plugin:skill x\ny", "plugin:skill")):
            self.assertEqual(self.on.message(text), (Reply(STREAM, "Task one", tr(
                CODEX_COMMAND_TEXT, name=name, commands="`/compact`、`/review`")),), text)
        self.assertEqual(self.on.message("/cost")[0].content,
                         "Codex 的 `/cost` 在这里用不了：Codex 的协议没有把输入的命令传过去的通道。这里能用的 Codex 命令：`/compact`、`/review`。")
        self.assertEqual(self.on.state.list_turns(session["id"]), [])
        self.assertIn("后端：codex", self.on.message("/status")[0].content)
        self.on.message("长任务")
        running = self.on.state.claim_next_turn(1)
        self.assertIsInstance(self.on.message("/cost")[0], Reply)
        self.assertEqual(self.on.state.turn_inputs_for(running["id"]), [])
        self.assertEqual(len(self.on.state.list_turns(session["id"])), 1)

    def test_a_first_word_that_names_no_command_is_ordinary_text_for_every_backend(self) -> None:
        path = "/srv/project/file.py 这个文件里的函数是做什么的"
        for backend in ("claude", "codex", "antigravity"):
            topic = f"T {backend}"
            self.on.message(f"/bot new {backend} proj", topic=topic)
            (queued,) = self.on.message(path, topic=topic)
            self.assertEqual((queued.turn["kind"], queued.turn["prompt"]), ("task", path), backend)
            (merged,) = self.on.message("/ 再补一句", topic=topic)
            self.assertIn("这条已并进去", merged.content)
            claimed = self.on.state.claim_next_turn(1)
            (steered,) = self.on.message("/tmp/out.log 也看一下", topic=topic)
            self.assertIsInstance(steered, TurnInput, backend)
            self.assertEqual(steered.input["text"], "/tmp/out.log 也看一下")
            self.on.state.finish_turn(claimed["id"], "done", final_text="ok")

    def test_without_a_session_the_usual_reply(self) -> None:
        for text in ("/cost", "/goal 写测试", "/compact", "/review", "/context", "/status", "/bot status",
                     "/srv/project/file.py 看看", "hello"):
            self.assertEqual(self.on.message(text, topic="Unbound"), (Reply(STREAM, "Unbound", UNBOUND_TEXT),), text)
        self.assertTrue(self.on.message("/new claude proj", topic="Unbound")[0].content.startswith("已新建 claude 会话"))

    def test_a_full_queue_refuses_a_command_like_any_message(self) -> None:
        self.on.message("/bot new claude proj")
        session = self.on.state.resolve_session(stream_id=STREAM, topic="Task one")
        for number in range(100):
            self.on.state.enqueue_turn(session_id=session["id"], source_message_id=5000 + number, prompt=f"第 {number} 条")
        (refused,) = self.on.message("/cost")
        self.assertIn("已经有 100 项在排队，这条没有收下", refused.content)
        self.assertEqual(len(self.on.state.queued_turns(session["id"])), 100)


class ClaudeRunnerTests(unittest.TestCase):

    def setUp(self) -> None:
        self.h = borrowed(self, test_claude_runner.ClaudeRunnerTests, native=False)

    def shaped(self, shape: str) -> None:
        previous = self.h.runner.build_env
        self.h.runner.build_env = lambda: {**previous(), "FAKE_CLAUDE_LOCAL": shape}

    def test_a_command_the_cli_answers_by_itself_ends_with_what_it_printed(self) -> None:
        expected = CONTEXT_SAID.format(text="/context")
        for number, shape in enumerate(("", "event", "bare")):
            self.shaped(shape)
            result = self.h.run_turn("/context", command=True, turn_id=f"turn-{number}")
            self.assertEqual((result.status, result.final_text, result.error, result.num_turns), ("done", expected, None, 0), shape)
            self.assertFalse(result.model_replied, shape)
            self.assertEqual((result.cache_read_tokens, result.context_used_tokens), (None, None), shape)

    def test_a_command_that_prints_nothing_ends_all_the_same(self) -> None:
        for number, shape in enumerate(("", "event", "bare")):
            self.shaped(shape)
            result = self.h.run_turn("/quiet", command=True, turn_id=f"turn-{number}")
            self.assertEqual((result.status, result.final_text, result.error, result.num_turns), ("done", None, None, 0), shape)

    def test_without_the_flag_a_local_commands_record_is_not_the_answer(self) -> None:
        self.shaped("event")
        result = self.h.run_turn("/context")
        self.assertEqual((result.status, result.final_text, result.num_turns), ("done", None, 0))

    def test_a_refusal_is_the_answer_and_a_prompt_command_a_turn_like_any(self) -> None:
        for number, name in enumerate(("help", "status", "rewind")):
            result = self.h.run_turn(f"/{name} 参数", command=True, turn_id=f"turn-{number}")
            self.assertEqual((result.status, result.final_text, result.num_turns),
                             ("done", f"/{name} isn't available in this environment.", 0), name)
            self.assertFalse(result.model_replied, name)
        result = self.h.run_turn("/tidy README.md", command=True, turn_id="turn-9")
        self.assertEqual((result.status, result.final_text, result.num_turns), ("done", "完成：/tidy README.md", 1))
        self.assertEqual(result.actual_model, "claude-opus-5")
        self.assertTrue(result.model_replied)

    def test_a_name_the_cli_does_not_know_is_a_prompt_for_the_model(self) -> None:
        result = self.h.run_turn("/nosuch 参数", command=True, turn_id="turn-1")
        self.assertEqual((result.status, result.final_text, result.num_turns), ("done", "完成：/nosuch 参数", 1))
        self.assertEqual(result.actual_model, "claude-opus-5")
        self.assertTrue(result.model_replied)

    def test_a_compaction_with_instructions_is_a_compaction_to_the_runner(self) -> None:
        from coding_wand.claude_runner import TurnCallbacks

        self.h.run_turn("hello")
        previous = self.h.runner.build_env
        self.h.runner.build_env = lambda: {**previous(), "FAKE_CLAUDE_COMPACT_META": "none"}
        for number, prompt in enumerate(("/compact", "/compact 只留结论和没做完的事", "/compact\n只留结论")):
            activity: list[str] = []
            compacted = self.h.run_turn(prompt, TurnCallbacks(on_activity=activity.append), turn_id=f"turn-c{number}")
            self.assertEqual((compacted.status, compacted.auto_compactions, activity, compacted.num_turns), ("done", 0, [], 0), prompt)

    def test_the_commands_the_cli_lists_come_back_with_the_turn(self) -> None:
        named = self.h.run_turn("hello")
        self.assertEqual(named.commands, (*({"name": name, "description": "", "hint": ""}
                                            for name in ("compact", "context", "code-review", "tidy", "config")),
                                          {"name": "color", "description": "", "hint": "", "terminal": True}))
        described = self.h.run_turn("hello again", wake_waits=True, turn_id="turn-2")
        self.assertEqual([item["name"] for item in described.commands], ["compact", "context", "code-review", "tidy", "config", "color"])
        self.assertEqual([item["name"] for item in described.commands if item.get("terminal")], ["color"])
        from coding_wand.claude_runner import slash_commands
        self.assertEqual(slash_commands(["cost", "color"], None, ["/color ", 5, None]),
                         ({"name": "cost", "description": "", "hint": ""}, {"name": "color", "description": "", "hint": "", "terminal": True}))
        self.assertEqual(slash_commands(["cost"], None, "color"), ({"name": "cost", "description": "", "hint": ""},))
        self.assertEqual(described.commands[3], {"name": "tidy", "description": "Tidy the named file (a project skill)", "hint": "<file>"})
        self.assertEqual(described.commands[1]["hint"], "")
        previous = self.h.runner.build_env
        self.h.runner.build_env = lambda: {**previous(), "FAKE_CLAUDE_COMMANDS": "context,plan"}
        other = self.h.run_turn("third", wake_waits=True, turn_id="turn-3")
        self.assertEqual(other.commands, ({"name": "context", "description": "Show what fills the context", "hint": ""},
                                          {"name": "plan", "description": "", "hint": ""}))


class ExecutorTests(unittest.TestCase):

    def setUp(self) -> None:
        self.h = borrowed(self, test_executor.ExecutorTests, native=True)
        self.state = self.h.state

    def claude_env(self, **extra: str) -> None:
        previous = self.h.runner.build_env
        self.h.runner.build_env = lambda: {**previous(), **extra}

    def run_one(self, text: str, **where: Any) -> dict:
        (queued,) = self.h.deliver(text, **where)
        self.assertIsInstance(queued, TurnQueued, queued)
        self.h.run_until_idle()
        return self.state.get_turn(queued.turn["id"])

    def stamp(self, session_id: str, value: str | None = None) -> str:
        with sqlite3.connect(self.state.path) as connection:
            if value is not None:
                connection.execute("UPDATE native_commands SET updated_at = ? WHERE session_id = ?", (value, session_id))
            return connection.execute("SELECT updated_at FROM native_commands WHERE session_id = ?", (session_id,)).fetchone()[0]

    def test_claude_a_local_command_is_answered_by_the_cli_and_costs_nothing(self) -> None:
        self.h.deliver("/bot new claude proj")
        first = self.run_one("第一轮")
        self.assertEqual((first["kind"], first["actual_model"], round(first["cost_usd"], 4)), ("task", "claude-opus-5", 0.01))
        session = self.h.session()
        anchor = self.state.keepalive_view(session["id"])["last_turn_at"]
        for shape in ("", "event", "bare"):
            self.claude_env(FAKE_CLAUDE_LOCAL=shape)
            turn = self.run_one("/cost")
            said = COST_SAID.format(text="/cost")
            self.assertEqual((turn["kind"], turn["status"], turn["prompt"], turn["final_text"]), ("command", "done", "/cost", said), shape)
            final = self.h.sends()[-1]
            self.assertTrue(final.startswith("📬 **回复「/cost」**\n\n" + said + "\n\n---\n\n*"), final)
            self.assertNotIn("模型 ", final)
            self.assertNotIn("自动重跑", final)
            self.assertNotIn("没有收到这条提示", final)
            self.assertIsNone(turn["actual_model"], shape)
            self.assertEqual(self.state.keepalive_view(session["id"])["last_turn_at"], anchor, shape)
            if shape != "bare":
                self.assertEqual((turn["cost_usd"], round(turn["cost_total_usd"], 4)), (0.0, 0.01), shape)
            else:
                self.assertEqual((turn["cost_usd"], turn["cost_total_usd"]), (None, None))
        self.assertEqual(self.h.session()["last_model"], "claude-opus-5")
        cards = [call["content"] for call in self.h.api.calls_to("update_message")]
        self.assertFalse(any("正在重跑" in card for card in cards))
        third = self.run_one("第三轮")
        self.assertEqual(round(third["cost_usd"], 4), 0.01)
        self.h.deliver("/bot diff -4")
        self.h.run_until_idle()
        self.assertIn("第一轮", self.h.sends()[-1])

    def test_claude_the_clis_record_shows_a_command_as_a_turn_of_its_own(self) -> None:
        self.h.deliver("/bot new claude proj")
        self.run_one("第一轮")
        self.run_one("/cost")
        self.run_one("/tidy README.md")
        self.run_one("第三轮")
        native = self.h.session()["cli_session_id"]
        chain = [(t.user_text, t.assistant_text) for t in chain_turns(self.h.runner.transcript_path(native)) if not t.tick]
        self.assertEqual([c[0] for c in chain], ["第一轮", "/cost", "/tidy README.md", "第三轮"])
        self.assertEqual(chain[1][1], COST_SAID.format(text="/cost"))
        self.assertEqual(chain[2][1], "完成：/tidy README.md")
        self.h.deliver("/bot recap 3")
        recap = self.h.sends()[-1]
        self.assertIn("**你**：/cost", recap)
        self.assertIn("Total cost: $0.0100 (this session)", recap)
        self.assertIn("**你**：/tidy README.md", recap)
        self.assertIn("完成：/tidy README.md", recap)
        self.run_one("/memory")
        self.run_one("第五轮")
        chain = [(t.user_text, t.assistant_text) for t in chain_turns(self.h.runner.transcript_path(native)) if not t.tick]
        self.assertEqual([c[0] for c in chain], ["第一轮", "/cost", "/tidy README.md", "第三轮", "/memory", "第五轮"])
        self.assertEqual(chain[4][1], "/memory isn't available in this environment.")
        self.h.deliver("/bot rewind -2 预览")
        self.h.run_until_idle()
        preview = self.h.sends()[-1]
        self.assertIn("/memory", preview)
        self.assertIn("第五轮", preview)
        self.assertNotIn("/tidy", preview, preview[:600])

    def test_codex_persistent_is_offered_and_taken_here_and_left_out_on_a_chat_instance(self) -> None:
        from coding_wand.codex_runner import CodexRunner
        levels = ("low", "medium", "high", "xhigh", "max", "ultra", "persistent")
        answer = {"data": [{"id": "gpt-6.3-astra", "model": "gpt-6.3-astra", "displayName": "GPT-6.3-Astra", "isDefault": True,
                            "supportedReasoningEfforts": [{"reasoningEffort": level, "description": level} for level in levels]},
                           {"id": "gpt-6.2-sol", "model": "gpt-6.2-sol", "displayName": "GPT-6.2-Sol", "isDefault": False,
                            "supportedReasoningEfforts": [{"reasoningEffort": level, "description": level} for level in levels[:6]]}],
                  "nextCursor": None}
        self.assertFalse(CodexRunner(codex_bin="codex", codex_home=Path("/nonexistent"), logs_dir=Path("/nonexistent")).every_effort)
        import inspect
        from coding_wand import __main__ as main_module
        self.assertIn("every_effort=settings.native_slash", inspect.getsource(main_module._listen))
        for native in (True, False):
            h = self.h if native else borrowed(self, test_executor.ExecutorTests, native=False)
            runner = h.executor.runners["codex"]
            runner.every_effort = h.settings.native_slash
            runner._oneshot = lambda method, params: answer
            h.deliver("/new codex proj")
            h.deliver("/model")
            listing = h.sends()[-1]
            h.deliver("/effort")
            offered = h.sends()[-1]
            h.deliver("/effort persistent")
            said = h.sends()[-1]
            if native:
                self.assertIn("Effort low/medium/high/xhigh/max/ultra/persistent（默认）", listing)
                self.assertIn("`ultra`、`persistent`", offered)
                self.assertIn("下一条任务起使用 Effort `persistent`", said)
                self.assertEqual(h.session()["effort_override"], "persistent")
            else:
                self.assertIn("Effort low/medium/high/xhigh/max/ultra（默认）", listing)
                self.assertNotIn("persistent", listing + offered)
                self.assertIn("`persistent` 这个 Bot 暂不提供", said)
                self.assertIsNone(h.session()["effort_override"])
            h.deliver("/effort eternal")
            self.assertIn("不支持 `eternal`", h.sends()[-1])
            self.assertNotIn("暂不提供", h.sends()[-1])
            h.deliver("/model gpt-6.2-sol")
            h.deliver("/effort persistent")
            self.assertIn("GPT-6.2-Sol 不支持 `persistent`", h.sends()[-1])
            self.assertEqual("暂不提供" in h.sends()[-1], not native)

    def test_claude_a_total_below_the_sessions_on_such_a_turn_is_not_kept(self) -> None:
        self.h.deliver("/bot new claude proj")
        self.run_one("第一轮")
        self.claude_env(FAKE_CLAUDE_LOCAL_COST="0")
        turn = self.run_one("/cost")
        self.assertEqual((turn["cost_usd"], round(turn["cost_total_usd"], 4)), (0.0, 0.01))

    def test_claude_clear_starts_a_new_cli_session_which_the_bot_follows(self) -> None:
        self.h.deliver("/bot new claude proj")
        self.run_one("第一轮")
        self.run_one("第二轮")
        before = self.h.session()["cli_session_id"]
        turn = self.run_one("/clear")
        after = self.h.session()["cli_session_id"]
        self.assertNotEqual(after, before)
        self.assertEqual((turn["kind"], turn["status"], turn["final_text"], turn["actual_model"]), ("command", "done", None, None))
        self.assertEqual((turn["cost_usd"], turn["cost_total_usd"]), (0.0, 0.0))
        self.assertNotIn("本轮没有文字输出", self.h.sends()[-1])
        self.assertIn(f"🆕 这条命令让 CLI 开了一个新会话：上下文从头开始。之前的对话记录还在，要接回去在另一个话题发 `/attach claude {before}`。",
                      self.h.sends()[-1])
        self.assertIsNotNone(self.h.runner.transcript_path(before))
        kept = self.state.native_commands(self.h.session()["id"])["commands"]
        self.assertEqual([item["name"] for item in kept if item.get("terminal")], ["color"])
        third = self.run_one("第三轮")
        self.assertEqual(self.h.session()["cli_session_id"], after)
        self.assertEqual((round(third["cost_usd"], 4), round(third["cost_total_usd"], 4)), (0.01, 0.01))
        self.assertEqual([t.user_text for t in chain_turns(self.h.runner.transcript_path(after)) if not t.tick], ["第三轮"])
        fourth = self.run_one("第四轮")
        self.assertEqual((round(fourth["cost_usd"], 4), round(fourth["cost_total_usd"], 4)), (0.01, 0.02))

    def test_claude_compact_with_instructions_is_the_bots_compaction_and_the_clis_instructions(self) -> None:
        self.h.deliver("/new claude proj")
        first = self.run_one("第一轮")
        native = self.h.session()["cli_session_id"]
        handed: list[tuple[str, Any]] = []
        run_turn = self.h.runner.run_turn

        def watched(**kwargs: Any) -> Any:
            handed.append((kwargs["prompt"], kwargs.get("model")))
            return run_turn(**kwargs)

        self.h.runner.run_turn = watched
        turn = self.run_one("/compact 只留结论和没做完的事")
        self.assertEqual((turn["kind"], turn["status"], turn["model_override"], turn["error"]), ("compact", "done", None, None))
        self.assertEqual(handed, [("/compact 只留结论和没做完的事", handed[0][1])])
        final = self.h.sends()[-1]
        self.assertTrue(final.startswith("✅ 会话上下文已压缩；下一条任务从摘要继续。"), final)
        self.assertIn("模型 claude-opus-5", final)
        self.assertIn("Claude Code · 压缩上下文", self.h.api.calls_to("update_message")[-1]["content"])
        self.assertNotIn("自动压缩", final)
        records = [json.loads(line) for line in self.h.runner.transcript_path(native).read_text(encoding="utf-8").splitlines()]
        (summary,) = [record["message"]["content"] for record in records if record.get("isCompactSummary")]
        self.assertTrue(summary.endswith("Summary... (as instructed: 只留结论和没做完的事)"), summary[-80:])
        self.assertEqual(sum(record.get("subtype") == "compact_boundary" for record in records), 1)
        second = self.run_one("第二轮")
        self.assertEqual((second["status"], second["final_text"][:6]), ("done", "完成：第二轮"))
        self.assertEqual(first["status"], "done")
        (wrong,) = self.h.deliver("/compact sonet")
        self.assertIn("目录里没有 `sonet`", wrong.content)
        self.assertIn("还可以 `/compact <说明>`", wrong.content)
        self.assertEqual(len(handed), 2)

    def test_codex_and_antigravity_compact_nothing_when_given_instructions(self) -> None:
        for backend, agent in (("codex", "Codex"), ("agy", "Antigravity")):
            topic = f"T {backend}"
            self.h.deliver(f"/new {backend} proj", topic=topic)
            self.run_one("第一轮", topic=topic)
            session = self.state.resolve_session(stream_id=STREAM, topic=topic)
            turns = len(self.state.list_turns(session["id"]))
            (refused,) = self.h.deliver("/compact 只留结论和没做完的事", topic=topic)
            self.assertIn(f"{agent} 的压缩不接受说明，这次没有压缩。", refused.content)
            self.assertEqual(len(self.state.list_turns(session["id"])), turns)
            (compact,) = self.h.deliver("/compact", topic=topic)
            self.h.run_until_idle()
            self.assertEqual((self.state.get_turn(compact.turn["id"])["kind"], self.state.get_turn(compact.turn["id"])["status"]),
                             ("compact", "done"))

    def test_claude_a_command_that_prints_nothing_is_not_taken_for_a_swallowed_prompt(self) -> None:
        self.h.deliver("/bot new claude proj")
        self.run_one("第一轮")
        for shape in ("", "event", "bare"):
            self.claude_env(FAKE_CLAUDE_LOCAL=shape)
            turn = self.run_one("/quiet")
            self.assertEqual((turn["status"], turn["final_text"], turn["actual_model"]), ("done", None, None), shape)
            final = self.h.sends()[-1]
            self.assertIn("（本轮没有文字输出。）", final)
            self.assertNotIn("没有收到这条提示", final)
        transcript = self.h.runner.transcript_path(self.h.session()["cli_session_id"]).read_text(encoding="utf-8")
        self.assertEqual(transcript.count("<command-name>/quiet</command-name>"), 3)
        cards = [call["content"] for call in self.h.api.calls_to("update_message")]
        self.assertFalse(any("正在重跑" in card for card in cards))

    def test_claude_a_refusal_is_shown_as_the_cli_said_it(self) -> None:
        self.h.deliver("/bot new claude proj")
        for text, said in (("/resume", "/resume isn't available in this environment."),
                           ("/memory 加一条", "/memory isn't available in this environment.")):
            turn = self.run_one(text)
            self.assertEqual((turn["kind"], turn["status"], turn["final_text"], turn["actual_model"]), ("command", "done", said, None), text)
            self.assertIn(said, self.h.sends()[-1])
            self.assertNotIn("模型 ", self.h.sends()[-1])

    def test_claude_a_name_the_cli_does_not_know_runs_the_model_with_the_bare_text(self) -> None:
        self.h.deliver("/bot new claude proj")
        turn = self.run_one("/frobnicate 参数")
        self.assertEqual((turn["kind"], turn["status"], turn["final_text"]), ("command", "done", "完成：/frobnicate 参数"))
        self.assertEqual(turn["actual_model"], "claude-opus-5")
        self.assertIn("模型 claude-opus-5", self.h.sends()[-1])

    def test_claude_the_bots_names_typed_bare_never_reach_the_cli(self) -> None:
        self.h.deliver("/new claude proj")
        first = self.run_one("第一轮")
        session = self.h.session()
        native = session["cli_session_id"]
        for text, said in (("/files", "本话题里还没有 Bot 发过的文件。"), ("/status", "后端：claude"),
                           ("/rewind -1 预览", "往前最多能退 0 轮"), ("/diff", "**这一轮的改动**"),
                           ("/model sonnet", "下一条任务起使用模型 `sonnet`"), ("/effort low", "下一条任务起使用 Effort `low`"),
                           ("/usage", "订阅额度"), ("/context", "自动压缩线"),
                           ("/help", "- `/new <claude|codex|antigravity> [目录]`")):
            before = len(self.h.sends())
            self.h.deliver(text)
            self.h.run_until_idle()
            new = "\n".join(self.h.sends()[before:])
            self.assertIn(said, new, text)
        self.assertEqual([(turn["kind"], turn["prompt"]) for turn in self.state.list_turns(session["id"])], [("task", "第一轮")])
        self.assertEqual(first["status"], "done")
        record = self.h.runner.transcript_path(native).read_text(encoding="utf-8")
        for name in ("files", "status", "rewind", "diff", "model", "effort", "usage", "context", "help"):
            self.assertNotIn(f"/{name}", record, name)
        self.assertEqual(self.run_one("第二轮")["actual_model"], "sonnet")
        (bound,) = self.h.deliver("/new claude proj")
        self.assertIn("当前话题已绑定会话", bound.content)
        self.assertEqual(self.h.session()["cli_session_id"], native)

    def test_claude_a_prompt_command_is_a_turn_like_any_other_sent_bare(self) -> None:
        self.h.deliver("/bot new claude proj")
        self.h.uploads["/user_uploads/3/ab/notes.txt"] = b"notes"
        self.h.deliver("[notes.txt](/user_uploads/3/ab/notes.txt)")
        session = self.h.session()
        self.assertEqual(len(self.state.pending_attachments(session["id"])), 1)
        written = "/tidy README.md\n把标题也改了 [x.png](/user_uploads/3/cd/x.png)"
        turn = self.run_one(written)
        self.assertEqual((turn["kind"], turn["status"], turn["final_text"]), ("command", "done", "完成：" + written))
        self.assertEqual(turn["actual_model"], "claude-opus-5")
        self.assertEqual(self.state.keepalive_view(session["id"])["last_turn_at"], turn["finished_at"])
        self.assertEqual(len(self.state.pending_attachments(session["id"])), 1)
        self.assertIn("模型 claude-opus-5", self.h.sends()[-1])
        path = self.run_one("/srv/project/file.py 这个文件是做什么的")
        self.assertEqual(path["kind"], "task")
        self.assertTrue(path["final_text"].startswith("完成：/srv/project/file.py 这个文件是做什么的"), path["final_text"])
        self.assertIn("Bot 附注", path["final_text"])
        self.assertEqual(self.state.pending_attachments(session["id"]), [])

    def test_claude_a_command_waits_behind_a_task_and_stops_like_any_turn(self) -> None:
        self.h.deliver("/bot new claude proj")
        (task,) = self.h.deliver("sleep 2 再回答")
        self.h.executor.run_once()
        self.h.wait_active(task.turn["id"])
        said, command = self.h.deliver("/cost")
        self.assertIsInstance(command, TurnQueued)
        self.assertIn("`/cost` 排在它们后面", self.h.sends()[-1])
        self.assertEqual(self.state.turn_inputs_for(task.turn["id"]), [])
        self.assertTrue(self.h.executor.wait_idle(20))
        self.h.run_until_idle()
        rows = {name: self.state.get_turn(turn.turn["id"]) for name, turn in (("task", task), ("command", command))}
        self.assertEqual((rows["task"]["status"], rows["command"]["status"]), ("done", "done"))
        self.assertGreaterEqual(rows["command"]["started_at"], rows["task"]["finished_at"])
        self.assertNotIn("/cost", rows["task"]["final_text"])
        (slow,) = self.h.deliver("/tidy sleep 30 慢慢来")
        self.h.executor.run_once()
        self.h.wait_active(slow.turn["id"])
        (beside,) = self.h.deliver("旁边说一句")
        self.assertIsInstance(beside, TurnQueued)
        self.h.deliver("/bot stop")
        self.assertTrue(self.h.executor.wait_idle(20))
        self.h.executor.run_once()
        self.assertEqual(self.state.get_turn(slow.turn["id"])["status"], "interrupted")
        self.assertTrue(any("⏹️ 任务已中断" in sent for sent in self.h.sends()))
        self.assertEqual(self.state.get_turn(beside.turn["id"])["status"], "interrupted")

    def test_claude_the_listed_commands_are_kept_and_written_only_on_change(self) -> None:
        self.h.deliver("/bot new claude proj")
        session = self.h.session()
        self.assertIsNone(self.state.native_commands(session["id"]))
        self.run_one("第一轮")
        kept = self.state.native_commands(session["id"])
        self.assertEqual(kept["backend"], "claude")
        self.assertEqual([item["name"] for item in kept["commands"]], ["compact", "context", "code-review", "tidy", "config", "color"])
        self.assertEqual(kept["commands"][5], {"name": "color", "description": "Set the prompt bar color for this session",
                                               "hint": "<color>", "terminal": True})
        self.assertEqual([item["name"] for item in kept["commands"] if item.get("terminal")], ["color"])
        self.assertEqual(kept["commands"][3], {"name": "tidy", "description": "Tidy the named file (a project skill)", "hint": "<file>"})
        self.assertEqual(kept["commands"][2], {"name": "code-review", "description": "Review the current changes", "hint": "[target]"})
        self.stamp(session["id"], "then")
        self.run_one("第二轮")
        self.h.deliver("/compact")
        self.h.run_until_idle()
        self.run_one("/cost")
        self.assertEqual(self.stamp(session["id"]), "then")
        self.assertEqual(self.state.native_commands(session["id"])["commands"], kept["commands"])
        self.claude_env(FAKE_CLAUDE_COMMANDS="context,plan")
        self.run_one("第三轮")
        self.assertNotEqual(self.stamp(session["id"]), "then")
        self.assertEqual(self.state.native_commands(session["id"])["commands"], [
            {"name": "context", "description": "Show what fills the context", "hint": ""}, {"name": "plan", "description": "", "hint": ""}])

    def test_antigravity_gets_the_text_as_written_and_lists_its_commands(self) -> None:
        self.h.deliver("/bot new agy proj")
        session = self.h.session()
        written = "/goal 写完测试\n再跑一遍"
        turn = self.run_one(written)
        self.assertEqual((turn["kind"], turn["status"], turn["final_text"]), ("command", "done", "完成：" + written))
        kept = self.state.native_commands(session["id"])
        self.assertEqual((kept["backend"], [item["name"] for item in kept["commands"]]), ("antigravity", ["goal", "compact", "plan"]))
        self.assertEqual(kept["commands"][2], {"name": "plan", "description": "Plan carefully before executing a task.", "hint": ""})
        self.stamp(session["id"], "then")
        plan = self.run_one("/plan 先想清楚")
        self.assertEqual((plan["kind"], plan["final_text"]), ("command", "完成：/plan 先想清楚"))
        (said,) = self.h.deliver("/review 看看改动")
        self.assertIn("没有 Bot 能启动的自带审查", said.content)
        task = self.run_one("/srv/project/file.py 这个文件")
        self.assertEqual(task["kind"], "task")
        self.assertIn("Bot 附注", task["final_text"])
        self.assertEqual(self.stamp(session["id"]), "then")
        (compact,) = self.h.deliver("/compact")
        self.h.run_until_idle()
        self.assertEqual(self.state.get_turn(compact.turn["id"])["kind"], "compact")
        self.assertIn("会话上下文已压缩", self.h.sends()[-1])

    def test_codex_runs_only_what_the_bot_carries_out_and_its_table_is_the_list(self) -> None:
        self.h.deliver("/bot new codex proj")
        session = self.h.session()
        (refused,) = self.h.deliver("/init")
        self.assertIn("Codex 的 `/init` 在这里用不了", refused.content)
        self.assertEqual(self.state.list_turns(session["id"]), [])
        self.assertIsNone(self.state.native_commands(session["id"]))
        self.run_one("hello")
        kept = self.state.native_commands(session["id"])
        self.assertEqual((kept["backend"], kept["commands"]), ("codex", native_slash.carried_out("codex")))
        review = self.run_one("/review")
        self.assertEqual((review["kind"], review["status"]), ("review", "done"), review["error"])
        (compact,) = self.h.deliver("/compact")
        self.h.run_until_idle()
        self.assertEqual((self.state.get_turn(compact.turn["id"])["kind"], self.state.get_turn(compact.turn["id"])["status"]),
                         ("compact", "done"))
        self.assertEqual(len(self.state.list_turns(session["id"])), 3)
        self.h.deliver("/bot language en")
        self.run_one("hello again")
        with i18n.use("en"):
            self.assertEqual(self.state.native_commands(session["id"])["commands"], native_slash.carried_out("codex"))

    def test_a_find_after_the_reserved_word_does_not_list_its_own_command(self) -> None:
        from test_transport import ok

        def messages() -> None:
            self.h.api.queue("get_messages", ok(found_newest=True, messages=[
                {"id": 900 + number, "stream_id": STREAM, "display_recipient": "project-private", "subject": "运维",
                 "sender_full_name": "Alice", "timestamp": 1789000000 + number, "content": content}
                for number, content in enumerate(("昨天的备份失败了", "/bot find 备份", "  /ZCB find 备份 失败\n", "/find 备份", "/zcb 备份"))]))

        messages()
        self.h.deliver("/bot find 备份")
        found = self.h.sends()[-1]
        self.assertIn("在本频道 5 条消息里找到 **2** 条含 「备份」", found)
        self.assertIn("/near/900)", found)
        self.assertIn("/near/904)", found)
        for own in (901, 902, 903):
            self.assertNotIn(f"/near/{own})", found)
        self.h.executor.settings = replace(self.h.settings, native_slash=False)
        self.h.ingress.settings = self.h.executor.settings
        messages()
        self.h.deliver("/find 备份")
        self.assertIn("在本频道 5 条消息里找到 **4** 条含 「备份」", self.h.sends()[-1])

    def test_off_no_list_is_kept(self) -> None:
        off = borrowed(self, test_executor.ExecutorTests, native=False)
        off.deliver("/new claude proj")
        off.deliver("hello")
        off.run_until_idle()
        self.assertEqual(off.state.get_turn(off.state.list_turns(off.session()["id"])[0]["id"])["status"], "done")
        self.assertIsNone(off.state.native_commands(off.session()["id"]))
        with sqlite3.connect(off.state.path) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM native_commands").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
