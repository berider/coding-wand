
from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import uuid
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from test_listen_process import FakeListener
from test_native_sync import TranscriptWriter, agy_step, agy_user
from test_transport import FakeApi
from coding_wand import __main__ as main_module
from coding_wand import console_link, i18n, keepalive, native_sync, records, workers
from coding_wand.codex_runner import SIDE_PROMPT
from coding_wand.config import ConfigError, Settings
from coding_wand.console_link import BadArgs, Catalogs, ConsoleLink
from coding_wand.executor import delivery_note
from coding_wand.model_catalog import ModelInfo
from coding_wand.state import StateStore
from coding_wand.transport_server import ServerTransport, build_client

STREAM = 4
LOGGER = "coding_wand.console_link"


class LinkCase(unittest.TestCase):

    streams = str(STREAM)

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(os.path.realpath(temporary.name))
        self.work = self.root / "work"
        (self.work / "shop").mkdir(parents=True)
        self.settings = self.make_settings()
        self.state = StateStore(self.settings.state_dir / "bot.sqlite3")
        self.state.initialize()
        self.message_id = 100
        for forget in (records.forget, console_link._listed.clear, native_sync._snapshots.clear):
            forget()
            self.addCleanup(forget)

    def make_settings(self, **extra: str) -> Settings:
        return Settings.from_env({
            "WAND_KEYFILE": str(self.root / "keyfile"), "WAND_ALLOWED_USER_IDS": "8", "WAND_ALLOWED_STREAM_IDS": self.streams,
            "WAND_WORKSPACE_ROOTS": str(self.work), "WAND_STATE_DIR": str(self.root / "state"),
            "WAND_DATA_DIR": str(self.root / "data"), "WAND_CLAUDE_HOME": str(self.root / "claude"),
            "WAND_CLAUDE_ACCOUNTS_DIR": str(self.root / "accounts"), "WAND_CODEX_HOME": str(self.root / "codex"),
            "WAND_ANTIGRAVITY_HOME": str(self.root / "agy"),
            "WAND_CLAUDE_BIN": "", "WAND_CODEX_BIN": "", "WAND_ANTIGRAVITY_BIN": "", **extra,
        })


    def bind(self, topic: str, backend: str = "claude", *, cli_id: str | None = None, cwd: Path | None = None,
             stream: int = STREAM) -> dict:
        self.message_id += 1
        return self.state.create_session(
            owner_user_id=8, stream_id=stream, topic=topic, created_by_message_id=self.message_id,
            backend=backend, cwd=str(cwd or self.work), cli_session_id=cli_id,
        )

    def claude_record(self, cli_id: str | None = None, *, cwd: Path | None = None) -> TranscriptWriter:
        cli_id = cli_id or str(uuid.uuid4())
        cwd = cwd or self.work
        slug = str(cwd).replace("/", "-")
        return TranscriptWriter(self.settings.claude_home / "projects" / slug / f"{cli_id}.jsonl", cwd=str(cwd))

    def codex_record(self, thread: str, turns: list[tuple[str, str]], *, cwd: Path | None = None, **meta: str) -> Path:
        path = self.settings.codex_home / "sessions" / "2026" / "12" / "22" / f"rollout-2026-12-22T00-00-00-{thread}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = [{"type": "session_meta", "payload": {"id": thread, "cwd": str(cwd or self.work),
                                                     "originator": "codex_vscode", **meta}}]
        for number, (user, answer) in enumerate(turns):
            rows += [
                {"type": "event_msg", "payload": {"type": "task_started", "turn_id": f"t{number}"}},
                {"type": "event_msg", "payload": {"type": "user_message", "message": user}},
                {"type": "event_msg", "payload": {"type": "agent_message", "message": answer, "phase": "final_answer"}},
                {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": f"t{number}", "last_agent_message": answer}},
            ]
        path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
        return path

    def agy_record(self, conversation: str, turns: list[tuple[str, str]]) -> Path:
        path = self.settings.antigravity_home / "brain" / conversation / ".system_generated" / "logs" / "transcript_full.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = []
        for number, (user, answer) in enumerate(turns):
            lines += [agy_user(2 * number, user), agy_step(2 * number + 1, "PLANNER_RESPONSE", answer)]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    @staticmethod
    def aged(path: Path, seconds: int) -> Path:
        os.utime(path, (1_800_000_000 + seconds, 1_800_000_000 + seconds))
        return path


class SessionsListTests(LinkCase):
    def list(self, backends: tuple[str, ...] = ("claude", "codex", "antigravity"), **args: object) -> dict:
        return console_link.sessions_list(args, settings=self.settings, state=self.state, backends=backends)

    def three(self) -> tuple[str, str, str]:
        claude = self.claude_record(cwd=self.work / "shop")
        claude.user("给购物车加一个清空按钮")
        claude.answer("加好了。")
        self.aged(claude.path, 10)
        codex = str(uuid.uuid4())
        self.aged(self.codex_record(codex, [("把报表导出成 CSV", "导出了。")]), 20)
        agy = str(uuid.uuid4())
        self.aged(self.agy_record(agy, [("画一张架构图", "画好了。")]), 30)
        return claude.session_id, codex, agy

    def test_every_session_of_the_three_clis_latest_first_with_the_topic_this_console_has_it_under(self) -> None:
        claude, codex, agy = self.three()
        self.bind("购物车", cli_id=claude, cwd=self.work / "shop")
        self.bind("另一个频道的话题", "codex", cli_id=codex, stream=99)
        self.assertEqual(self.list(), {"has_more": False, "sessions": [
            {"backend": "antigravity", "session_id": agy, "title": "画一张架构图", "cwd": None,
             "last_ts": 1_800_000_030.0, "topic": None},
            {"backend": "codex", "session_id": codex, "title": "把报表导出成 CSV", "cwd": str(self.work),
             "last_ts": 1_800_000_020.0, "topic": None},
            {"backend": "claude", "session_id": claude, "title": "给购物车加一个清空按钮", "cwd": str(self.work / "shop"),
             "last_ts": 1_800_000_010.0, "topic": "购物车"},
        ]})

    def test_only_the_backends_this_bot_runs_and_the_one_asked_for(self) -> None:
        claude, codex, agy = self.three()
        self.assertEqual([item["session_id"] for item in self.list(("claude", "codex"))["sessions"]], [codex, claude])
        self.assertEqual([item["session_id"] for item in self.list(backend="agy")["sessions"]], [agy])
        self.assertEqual([item["session_id"] for item in self.list(backend="Codex")["sessions"]], [codex])
        self.assertEqual(self.list(("claude",), backend="codex"), {"sessions": [], "has_more": False})
        self.assertEqual(len(self.list(backend=None)["sessions"]), 3)
        self.assertEqual(len(self.list(backend="")["sessions"]), 3)

    def test_what_the_bot_would_not_attach_is_left_out(self) -> None:
        claude, _codex, _agy = self.three()
        outside = self.root / "elsewhere"
        outside.mkdir()
        stray = self.claude_record(cwd=outside)
        stray.user("在别处做的事")
        stray.answer("做了。")
        helper = str(uuid.uuid4())
        self.codex_record(helper, [("审一下这个命令", "可以。")], thread_source="guardian_review")
        self.agy_record(str(uuid.uuid4()), [(SIDE_PROMPT + "顺便问一句", "答。")])
        projects = self.settings.claude_home / "projects"
        record = projects / str(self.work / "shop").replace("/", "-") / f"{claude}.jsonl"
        other = TranscriptWriter(record.with_name("agent-notes.jsonl"), cwd=str(self.work))
        other.user("不是一个会话")
        other.answer("对。")
        alias = projects / "-alias" / f"{claude}.jsonl"
        alias.parent.mkdir(parents=True)
        os.link(record, alias)
        os.symlink(record, alias.with_name(f"{uuid.uuid4()}.jsonl"))
        listed = self.list()["sessions"]
        self.assertEqual(len(listed), 3, listed)
        self.assertEqual(sorted(item["backend"] for item in listed), ["antigravity", "claude", "codex"])
        self.assertNotIn(str(outside), json.dumps(listed, ensure_ascii=False))

    def test_a_workers_session_is_left_out_whichever_bot_sent_it_out(self) -> None:
        kept = set(self.three())
        for language in ("zh", "en"):
            with i18n.use(language):
                frame = workers.first_frame(asker="修登录页", number=3, brief="/srv/work/brief.md", report="/srv/work/report.md")
            worker = self.claude_record()
            worker.user(frame + delivery_note(language))
            worker.answer("报告写好了。")
            worker.title("起过名字也一样")
            self.codex_record(str(uuid.uuid4()), [(frame, "写好了。")])
            self.agy_record(str(uuid.uuid4()), [(frame, "写好了。")])
        about = self.claude_record()
        about.user("这是一个 worker 会话的截图，帮我看看")
        about.answer("好。")
        self.assertEqual({item["session_id"] for item in self.list()["sessions"]}, kept | {about.session_id})

    def test_query_filters_title_and_directory_and_pages_follow_offset(self) -> None:
        ids = []
        for number, (title, folder) in enumerate([("修登录页", "shop"), ("写发布说明", ""), ("Login 重构", ""), ("清理日志", "shop")]):
            writer = self.claude_record(cwd=self.work / folder if folder else self.work)
            writer.title(title)
            writer.user("开始")
            writer.answer("好。")
            self.aged(writer.path, number)
            ids.append(writer.session_id)
        found = lambda **args: [item["session_id"] for item in self.list(**args)["sessions"]]
        self.assertEqual(found(query="login"), [ids[2]])
        self.assertEqual(found(query="SHOP"), [ids[3], ids[0]])
        self.assertEqual(found(query="  "), list(reversed(ids)))
        self.assertEqual(found(query="没有这样的"), [])
        first = self.list(limit=3)
        self.assertEqual(([item["session_id"] for item in first["sessions"]], first["has_more"]), (ids[:0:-1], True))
        rest = self.list(limit=3, offset=3)
        self.assertEqual(([item["session_id"] for item in rest["sessions"]], rest["has_more"]), ([ids[0]], False))
        self.assertEqual(self.list(limit=1, offset=1, query="shop"), {"has_more": False, "sessions": [mock.ANY]})
        self.assertEqual(len(self.list(limit=10 ** 6)["sessions"]), 4)
        self.assertEqual(self.list(offset=50), {"sessions": [], "has_more": False})

    def test_a_codex_thread_is_titled_by_its_name(self) -> None:
        thread = str(uuid.uuid4())
        self.codex_record(thread, [("把报表导出成 CSV", "导出了。")])
        self.assertEqual(self.list()["sessions"][0]["title"], "把报表导出成 CSV")
        (self.settings.codex_home / "session_index.jsonl").write_text(
            json.dumps({"id": thread, "thread_name": "报表导出"}, ensure_ascii=False) + "\n", encoding="utf-8")
        self.assertEqual(self.list()["sessions"][0]["title"], "报表导出")
        self.assertEqual(len(self.list(query="报表导出")["sessions"]), 1)

    def test_a_record_is_read_once_and_again_when_it_changed(self) -> None:
        writer = self.claude_record()
        writer.user("第一句话")
        writer.answer("好。")
        with mock.patch.object(console_link, "read_transcript", wraps=console_link.read_transcript) as read:
            self.assertEqual(self.list()["sessions"][0]["title"], "第一句话")
            self.assertEqual(self.list(query="第一")["sessions"][0]["title"], "第一句话")
            self.assertEqual(read.call_count, 1)
            writer.title("起了名字")
            self.assertEqual(self.list()["sessions"][0]["title"], "起了名字")
            self.assertEqual(read.call_count, 2)

    def test_reading_stops_at_its_time_and_the_next_query_goes_on_from_what_was_read(self) -> None:
        ids = []
        for number in range(4):
            writer = self.claude_record()
            writer.user(f"第 {number} 件事")
            writer.answer("好。")
            self.aged(writer.path, number)
            ids.append(writer.session_id)
        ticks = iter(range(0, 10_000, 4))
        clock = lambda: float(next(ticks))
        ask = lambda **args: console_link.sessions_list(
            args, settings=self.settings, state=self.state, backends=("claude",), clock=clock)
        first = ask()
        self.assertEqual(([item["session_id"] for item in first["sessions"]], first["has_more"]), ([ids[3]], True))
        second = ask(offset=1)
        self.assertEqual(([item["session_id"] for item in second["sessions"]], second["has_more"]), ([ids[2]], True))
        self.assertEqual([item["session_id"] for item in ask()["sessions"]], [ids[3], ids[2], ids[1]])
        last = ask()
        self.assertEqual(([item["session_id"] for item in last["sessions"]], last["has_more"]), (ids[::-1], False))

    def test_a_record_of_another_shape_does_not_take_the_list_with_it(self) -> None:
        claude, codex, agy = self.three()
        odd = self.claude_record(cwd=self.work / "shop")
        odd.user("另一件事")
        odd._write({"type": "assistant", "parentUuid": []})
        self.aged(odd.path, 5)
        self.assertEqual([item["session_id"] for item in self.list()["sessions"]], [agy, codex, claude, odd.session_id])
        console_link._listed.clear()
        real = console_link.read_transcript

        def reader(path: Path):
            if path.stem == odd.session_id:
                raise TypeError("a shape no reader knows")
            return real(path)

        with mock.patch.object(console_link, "read_transcript", side_effect=reader), \
                self.assertLogs(console_link.log, "WARNING") as logged:
            self.assertEqual([item["session_id"] for item in self.list()["sessions"]], [agy, codex, claude])
        self.assertEqual(len(logged.records), 1)

    def test_arguments_of_the_wrong_type_are_refused(self) -> None:
        for args in ({"backend": 3}, {"backend": "gemini"}, {"backend": "x" * 41}, {"query": ["a"]}, {"query": "x" * 201},
                     {"limit": "10"}, {"limit": True}, {"limit": 1.5}, {"offset": "0"}, {"offset": None, "limit": []}):
            with self.subTest(args=args), self.assertRaises(BadArgs):
                self.list(**args)
        self.assertEqual(self.list(limit=0, offset=-5), {"sessions": [], "has_more": False})


class HistoryReadTests(LinkCase):
    def read(self, topic: object = "修登录页", **args: object) -> dict:
        return console_link.history_read({"topic": topic, **args}, settings=self.settings, state=self.state)

    def conversation(self) -> TranscriptWriter:
        writer = self.claude_record()
        self.bind("修登录页", cli_id=writer.session_id)
        writer.user("<system-reminder>\n别提这个\n</system-reminder>\n先看看目录结构", entrypoint="claude-vscode")
        writer.tool_round()
        writer.answer("看过了。")
        writer.user("修一下登录页的样式" + delivery_note("zh"), entrypoint="coding-wand")
        writer.answer("改好了。", entrypoint="coding-wand")
        writer.user(keepalive.PROMPT, entrypoint="coding-wand")
        writer.answer("在", entrypoint="coding-wand")
        writer.user("再加一个测试" + delivery_note("en"), entrypoint="coding-wand")
        writer.answer("加了。", entrypoint="coding-wand")
        writer.user("还在做的事", entrypoint="coding-wand")
        return writer

    def test_the_newest_page_first_and_the_cursor_goes_backwards_to_the_start(self) -> None:
        self.conversation()
        newest = self.read(limit=2)
        self.assertEqual(newest, {"before": "1", "turns": [
            {"ts": None, "user": "修一下登录页的样式", "answer": "改好了。"},
            {"ts": None, "user": "再加一个测试", "answer": "加了。"},
        ]})
        self.assertEqual(self.read(limit=2, before=newest["before"]), {"before": None, "turns": [
            {"ts": None, "user": "先看看目录结构", "answer": "看过了。"},
        ]})
        self.assertEqual(len(self.read()["turns"]), 3)
        self.assertEqual(self.read(before="0"), {"turns": [], "before": None})
        self.assertEqual(len(self.read(before="999")["turns"]), 3)

    def test_the_cursor_stays_right_while_the_session_goes_on(self) -> None:
        writer = self.conversation()
        cursor = self.read(limit=1)["before"]
        writer.answer("做完了。", entrypoint="coding-wand")
        writer.user("又来一件", entrypoint="coding-wand")
        writer.answer("也好了。", entrypoint="coding-wand")
        self.assertEqual([turn["user"] for turn in self.read(limit=2)["turns"]], ["还在做的事", "又来一件"])
        self.assertEqual([turn["user"] for turn in self.read(limit=1, before=cursor)["turns"]], ["修一下登录页的样式"])

    def test_codex_and_antigravity_sessions_are_read_with_their_own_readers(self) -> None:
        thread, conversation = str(uuid.uuid4()), str(uuid.uuid4())
        self.codex_record(thread, [("把报表导出成 CSV", "导出了。"), ("再加一列合计" + delivery_note("zh"), "加了。")])
        self.bind("报表", "codex", cli_id=thread)
        self.agy_record(conversation, [("画一张架构图", "画好了。"), ("标上端口", "标了。")])
        self.bind("架构图", "antigravity", cli_id=conversation)
        self.assertEqual(self.read("报表"), {"before": None, "turns": [
            {"ts": None, "user": "把报表导出成 CSV", "answer": "导出了。"},
            {"ts": None, "user": "再加一列合计", "answer": "加了。"},
        ]})
        self.assertEqual(self.read("架构图", limit=1), {"before": "1", "turns": [
            {"ts": None, "user": "标上端口", "answer": "标了。"},
        ]})

    def test_nothing_to_read_is_an_empty_page(self) -> None:
        self.assertEqual(self.read("没人用的话题"), {"turns": [], "before": None})
        self.bind("刚建的会话")
        self.assertEqual(self.read("刚建的会话"), {"turns": [], "before": None})
        self.bind("记录不见了", cli_id=str(uuid.uuid4()))
        self.assertEqual(self.read("记录不见了"), {"turns": [], "before": None})

    def test_a_long_text_is_cut_and_its_turn_says_so(self) -> None:
        writer = self.claude_record()
        self.bind("修登录页", cli_id=writer.session_id)
        writer.user("写一份很长的报告")
        writer.answer("长" * (console_link.TEXT_CHARS + 500))
        writer.user("问" * (console_link.TEXT_CHARS + 1))
        writer.answer("短的。")
        report, question = self.read()["turns"]
        self.assertEqual((report["user"], report["cut"]), ("写一份很长的报告", True))
        self.assertEqual(report["answer"], "长" * console_link.TEXT_CHARS + "…")
        self.assertEqual((question["user"], question["answer"], question["cut"]),
                         ("问" * console_link.TEXT_CHARS + "…", "短的。", True))

    def test_a_page_stays_under_its_size_and_the_cursor_loses_no_turn(self) -> None:
        writer = self.claude_record()
        self.bind("修登录页", cli_id=writer.session_id)
        for number in range(7):
            writer.user(f"第 {number} 问")
            writer.answer("答" * 300)
        seen: list[str] = []
        cursor, pages = None, 0
        with mock.patch.object(console_link, "PAGE_BYTES", 2500):
            while True:
                page = self.read(limit=50, before=cursor)
                self.assertLessEqual(len(json.dumps(page["turns"], ensure_ascii=False).encode()), 2500 + 100)
                seen = [turn["user"] for turn in page["turns"]] + seen
                cursor, pages = page["before"], pages + 1
                if cursor is None:
                    break
        self.assertEqual(seen, [f"第 {number} 问" for number in range(7)])
        self.assertEqual(pages, 4)
        with mock.patch.object(console_link, "PAGE_BYTES", 10):
            self.assertEqual([turn["user"] for turn in self.read()["turns"]], ["第 6 问"])

    def test_with_several_streams_the_first_that_has_the_topic(self) -> None:
        self.settings = self.make_settings(WAND_ALLOWED_STREAM_IDS="9,4")
        nine = self.claude_record()
        nine.user("九号频道里的话")
        nine.answer("好。")
        self.bind("修登录页", cli_id=nine.session_id, stream=9)
        self.assertEqual(self.read()["turns"][0]["user"], "九号频道里的话")
        four = self.claude_record()
        four.user("四号频道里的话")
        four.answer("好。")
        self.bind("修登录页", cli_id=four.session_id, stream=4)
        self.assertEqual(self.read()["turns"][0]["user"], "四号频道里的话")
        other = self.claude_record()
        other.user("不是这个 Bot 的频道")
        other.answer("好。")
        self.bind("别处的话题", cli_id=other.session_id, stream=99)
        self.assertEqual(self.read("别处的话题"), {"turns": [], "before": None})

    def test_a_lone_surrogate_in_a_record_does_not_fail_the_page(self) -> None:
        writer = self.claude_record()
        self.bind("修登录页", cli_id=writer.session_id)
        event = {"type": "user", "isMeta": False, "isSidechain": False, "entrypoint": "claude-vscode",
                 "cwd": str(self.work), "uuid": str(uuid.uuid4()), "sessionId": writer.session_id,
                 "message": {"role": "user", "content": [{"type": "text", "text": "half \ud83d"}]}}
        with writer.path.open("a", encoding="ascii") as handle:
            handle.write(json.dumps(event) + "\n")
        writer.answer("好。")
        page = self.read()
        self.assertEqual(page["turns"][0]["user"], "half \ud83d")
        self.assertIn(b'"half ?"', console_link._encode(page))

    def test_arguments_of_the_wrong_type_are_refused(self) -> None:
        self.conversation()
        for args in ({"topic": 5}, {"topic": None}, {"topic": "  "}, {"topic": "题" * 201}, {"before": 3},
                     {"before": "abc"}, {"before": "-1"}, {"before": "１２"}, {"before": "1" * 13}, {"limit": "2"}, {"limit": False}):
            with self.subTest(args=args), self.assertRaises(BadArgs):
                console_link.history_read({"topic": "修登录页", **args}, settings=self.settings, state=self.state)
        with self.assertRaises(BadArgs):
            console_link.history_read({}, settings=self.settings, state=self.state)
        self.assertEqual(len(self.read(limit=10 ** 6)["turns"]), 3)
        self.assertEqual(len(self.read(limit=-1)["turns"]), 1)
        self.assertEqual(len(self.read(" 修登录页 ", before=None, limit=None, path="/etc/passwd")["turns"]), 3)


class SessionInfoTests(LinkCase):
    def info(self, topic: object = "修登录页", **more: object) -> dict:
        return console_link.session_info({"topic": topic}, settings=self.settings, state=self.state, **more)

    def test_the_boards_a_session_is_in_where_there_are_any(self) -> None:
        asked = []
        self.assertNotIn("boards", self.info(boards=lambda session: [7]))
        session = self.bind("修登录页", cwd=self.work / "shop")
        self.assertEqual(self.info(boards=lambda given: asked.append(given["id"]) or [7, 9])["boards"], [7, 9])
        self.assertEqual(self.info(boards=lambda given: [])["boards"], [])
        self.assertEqual(asked, [session["id"]])
        self.assertNotIn("boards", self.info(boards=lambda given: None))

    def test_a_topic_without_a_session(self) -> None:
        self.assertEqual(self.info(), {
            "bound": False, "backend": None, "session_id": None, "cwd": None, "model": None, "effort": None,
            "permission": None, "keepalive": None, "context": None, "account": None, "state": None, "queued": 0,
        })

    def test_a_new_claude_session_and_what_changes_as_it_is_used(self) -> None:
        session = self.bind("修登录页", cwd=self.work / "shop")
        self.assertEqual(self.info(), {
            "bound": True, "backend": "claude", "session_id": None, "cwd": str(self.work / "shop"), "model": None,
            "effort": None, "permission": "auto", "keepalive": "off", "context": None, "account": "login",
            "state": "idle", "queued": 0,
        })
        cli_id = str(uuid.uuid4())
        self.state.update_session(session["id"], cli_session_id=cli_id, last_model="claude-opus-5-5", last_effort="high",
                                  context_used=120_000, context_window=1_000_000, keepalive_on=1)
        (self.settings.state_dir / "claude-account").write_text("b\n", encoding="utf-8")
        self.state.enqueue_turn(session_id=session["id"], source_message_id=1, prompt="第一件")
        self.state.enqueue_turn(session_id=session["id"], source_message_id=2, prompt="第二件")
        info = self.info()
        self.assertEqual((info["session_id"], info["model"], info["effort"], info["keepalive"], info["account"]),
                         (cli_id, "claude-opus-5-5", "high", "on", "b"))
        self.assertEqual(info["context"], {"used": 120_000, "limit": 967_000})
        self.assertEqual((info["state"], info["queued"]), ("queued", 2))
        self.state.claim_next_turn(3)
        self.assertEqual((self.info()["state"], self.info()["queued"]), ("running", 1))
        self.state.update_session(session["id"], model_override="claude-fable-5-2[1m]", effort_override="max",
                                  permission_mode="manual", keepalive_paused="模型变了", autocompact=400_000)
        info = self.info()
        self.assertEqual((info["model"], info["effort"], info["permission"], info["keepalive"]),
                         ("claude-fable-5-2[1m]", "max", "manual", "paused"))
        self.assertEqual(info["context"], {"used": 120_000, "limit": 400_000})

    def test_the_configured_claude_model_and_permission_mode_are_the_defaults(self) -> None:
        self.settings = self.make_settings(WAND_CLAUDE_MODEL="claude-sonnet-5", WAND_CLAUDE_PERMISSION_MODE="acceptEdits")
        self.bind("修登录页")
        self.assertEqual((self.info()["model"], self.info()["permission"]), ("claude-sonnet-5", "acceptEdits"))

    def test_codex_and_antigravity_sessions(self) -> None:
        codex = self.bind("报表", "codex", cli_id=str(uuid.uuid4()))
        self.state.update_session(codex["id"], context_used=50_000, context_window=258_400, keepalive_on=1)
        info = self.info("报表")
        self.assertEqual((info["backend"], info["permission"], info["keepalive"], info["account"], info["model"]),
                         ("codex", None, "on", "codex", None))
        self.assertEqual(info["context"], {"used": 50_000, "limit": 244_800})
        agy = self.bind("架构图", "antigravity", cli_id=str(uuid.uuid4()))
        self.state.update_session(agy["id"], context_used=30_000, context_window=1_048_576, last_model="gemini-4-carbon")
        info = self.info("架构图")
        self.assertEqual((info["permission"], info["keepalive"], info["account"], info["model"]),
                         ("auto", "unavailable", "antigravity", "gemini-4-carbon"))
        self.assertEqual(info["context"], {"used": 30_000, "limit": None})
        self.state.update_session(agy["id"], context_limit=512_000, permission_mode="manual")
        self.assertEqual((self.info("架构图")["context"], self.info("架构图")["permission"]),
                         ({"used": 30_000, "limit": 512_000}, "manual"))

    def test_arguments_of_the_wrong_type_are_refused(self) -> None:
        for topic in (None, 7, ["修登录页"], "", "题" * 201):
            with self.subTest(topic=topic), self.assertRaises(BadArgs):
                self.info(topic)


NONE = {"commands": [], "source": "none"}


class CommandsListTests(LinkCase):
    def commands(self, topic: object = "修登录页") -> dict:
        return console_link.commands_list({"topic": topic}, settings=self.settings, state=self.state)

    def table(self) -> None:
        with self.state.connect() as connection:
            connection.execute("SELECT session_id, backend, commands_json, updated_at FROM native_commands LIMIT 0")

    def drop_table(self) -> None:
        with self.state.connect() as connection:
            connection.execute("DROP TABLE native_commands")

    def keep(self, session: dict, commands: object, *, raw: str | None = None) -> None:
        with self.state.connect() as connection:
            connection.execute("INSERT OR REPLACE INTO native_commands VALUES (?, ?, ?, ?)", (
                session["id"], session["backend"], raw if raw is not None else json.dumps(commands, ensure_ascii=False),
                "2026-12-22T02:00:00+00:00"))

    def test_without_the_table_a_row_or_a_session_there_is_nothing(self) -> None:
        self.assertEqual(self.commands(), NONE)
        self.bind("修登录页")
        self.table()
        self.assertEqual(self.commands(), NONE)
        self.drop_table()
        self.assertEqual(self.commands(), NONE)

    def test_the_list_the_cli_reported(self) -> None:
        self.table()
        self.keep(self.bind("修登录页"), [
            {"name": "cost", "description": "这个会话花了多少", "hint": "[说明]"},
            {"name": "init", "description": "", "hint": ""},
        ])
        self.assertEqual(self.commands(), {"source": "cli", "commands": [
            {"name": "cost", "description": "这个会话花了多少", "hint": "[说明]"},
            {"name": "init", "description": "", "hint": ""},
        ]})
        self.keep(self.bind("架构图", "antigravity"), [])
        self.assertEqual(self.commands("架构图"), {"commands": [], "source": "cli"})

    def test_what_cannot_be_used_here_is_not_offered(self) -> None:
        from coding_wand import native_slash
        from coding_wand.ingress import BOT_COMMANDS
        self.table()
        session = self.bind("修登录页")
        usable = ["cost", "init", "tidy", "code-review", "usage-credits", "mcp__server__prompt", "plugin:name", "clear"]
        stored = ([{"name": name, "description": "", "hint": ""} for name in usable]
                  + [{"name": name, "description": "终端里才有用", "hint": "", "terminal": True} for name in ("doctor", "color", "focus", "tidy2")]
                  + [{"name": name, "description": "", "hint": ""} for name in sorted(BOT_COMMANDS)]
                  + [{"name": "Compact"}, {"name": "CONTEXT"}, {"name": " model "}, {"name": "bot"}, {"name": "zcb"}]
                  + [{"name": name, "description": "", "hint": ""} for name in native_slash.NOT_OFFERED]
                  + [{"name": "__remote-workflow"}, {"name": "__anything"}])
        self.keep(session, stored)
        listed = [command["name"] for command in self.commands()["commands"]]
        self.assertEqual(listed, usable)
        self.assertFalse(set(listed) & BOT_COMMANDS)
        self.keep(session, [{"name": "a", "terminal": False}, {"name": "b", "terminal": "yes"}, {"name": "c", "terminal": None},
                            {"name": "d", "terminal": True}])
        self.assertEqual([command["name"] for command in self.commands()["commands"]], ["a", "b", "c"])
        self.assertEqual({tuple(sorted(item)) for item in self.commands()["commands"]}, {("description", "hint", "name")})
        self.assertEqual(native_slash.NOT_OFFERED_READ_FROM, "Claude Code 2.1.353")
        self.assertEqual(set(native_slash.NOT_OFFERED), {"workflow-launch-exec", "heapdump", "auto-mode-setup", "agents", "extra-usage"})
        self.assertTrue(all(reason.strip() for reason in native_slash.NOT_OFFERED.values()))
        self.assertFalse(set(native_slash.NOT_OFFERED) & BOT_COMMANDS)

    def test_codex_has_the_bots_own_table_of_which_nothing_is_offered(self) -> None:
        self.table()
        self.keep(self.bind("报表", "codex"), [{"name": "compact", "description": "压缩", "hint": "[模型]"},
                                              {"name": "review", "description": "审查改动", "hint": "[目标]"}])
        self.assertEqual(self.commands("报表"), {"source": "table", "commands": []})

    def test_what_is_not_understood_is_left_out(self) -> None:
        self.table()
        session = self.bind("修登录页")
        for raw in ("{not json", '{"commands": []}', '"compact"', "null", ""):
            self.keep(session, None, raw=raw)
            with self.subTest(raw=raw):
                self.assertEqual(self.commands(), NONE)
        self.keep(session, ["compact", {"description": "没有名字"}, {"name": 5}, {"name": " "}, None,
                            {"name": "plan", "description": 7, "extra": {"later": True}},
                            {"name": "n" * 500, "description": "d" * 500, "hint": "h" * 500}])
        self.assertEqual(self.commands(), {"source": "cli", "commands": [
            {"name": "plan", "description": "", "hint": ""},
            {"name": "n" * 100, "description": "d" * 300, "hint": "h" * 200},
        ]})
        self.keep(session, [{"name": f"c{number}"} for number in range(console_link.COMMANDS_MAX + 20)])
        self.assertEqual(len(self.commands()["commands"]), console_link.COMMANDS_MAX)

    def test_a_table_of_another_shape_is_nothing_known(self) -> None:
        self.drop_table()
        with self.state.connect() as connection:
            connection.execute("CREATE TABLE native_commands (id INTEGER PRIMARY KEY, list TEXT)")
        self.bind("修登录页")
        self.assertEqual(self.commands(), NONE)


def models_of(backend: str) -> list[ModelInfo]:
    return [
        ModelInfo(value=f"{backend}-large", display="Large", efforts=("low", "high"), is_default=True),
        ModelInfo(value=f"{backend}-small", display="Small"),
        ModelInfo(value=f"{backend}-large-high", display="Large (High)", resolved=f"{backend}-large", lookup_only=True),
    ]


class ChoicesTests(LinkCase):
    def test_backends_models_roots_and_the_directories_used_lately(self) -> None:
        (self.work / "docs").mkdir()
        gone = self.work / "gone"
        gone.mkdir()
        outside = self.root / "elsewhere"
        outside.mkdir()
        for number, cwd in enumerate([self.work / "shop", self.work, outside, gone, self.work / "shop", self.work / "docs"]):
            session = self.bind(f"话题 {number}", cli_id=str(uuid.uuid4()), cwd=cwd)
            with self.state.connect() as connection:
                connection.execute("UPDATE sessions SET updated_at = ? WHERE id = ?",
                                   (f"2026-12-22T01:00:{number:02d}.000+00:00", session["id"]))
        gone.rmdir()
        catalogs = Catalogs(models_of)
        answer = console_link.choices({}, settings=self.settings, state=self.state, backends=("claude", "antigravity"),
                                      models=catalogs.known)
        self.assertEqual(answer, {
            "backends": [
                {"id": "claude", "models": [
                    {"id": "claude-large", "label": "Large", "efforts": ["low", "high"]},
                    {"id": "claude-small", "label": "Small", "efforts": []}]},
                {"id": "antigravity", "models": [
                    {"id": "antigravity-large", "label": "Large", "efforts": ["low", "high"]},
                    {"id": "antigravity-small", "label": "Small", "efforts": []}]},
            ],
            "workspace_roots": [str(self.work)],
            "recent_dirs": [str(self.work / "docs"), str(self.work / "shop"), str(self.work)],
        })

    def test_no_more_than_a_few_directories(self) -> None:
        for number in range(console_link.RECENT_DIRS + 3):
            (self.work / f"p{number}").mkdir()
            self.bind(f"话题 {number}", cli_id=str(uuid.uuid4()), cwd=self.work / f"p{number}")
        answer = console_link.choices({}, settings=self.settings, state=self.state, backends=(), models=lambda _: {})
        self.assertEqual((answer["backends"], len(answer["recent_dirs"])), ([], console_link.RECENT_DIRS))


class DirsListTests(LinkCase):

    def setUp(self) -> None:
        super().setUp()
        self.mine = self.work / "mine"
        self.theirs = self.work / "theirs"
        self.outside = self.root / "elsewhere"
        for made in (self.mine / "beta", self.mine / "Alpha", self.mine / ".hidden", self.theirs / "secret",
                     self.outside / "far"):
            made.mkdir(parents=True)
        (self.mine / "notes.txt").write_text("a file is no directory", encoding="utf-8")

    def ask(self, path: object, roots: object = None) -> dict:
        return console_link.dirs_list({"path": str(path) if isinstance(path, Path) else path,
                                       "roots": [str(self.mine)] if roots is None else roots}, settings=self.settings)

    def test_one_level_directories_only_dotted_names_last(self) -> None:
        (self.mine / "beta" / "deeper").mkdir()
        self.assertEqual(self.ask(self.mine), {"allowed": True, "found": True, "dirs": ["Alpha", "beta", ".hidden"],
                                               "cut": False})
        self.assertEqual(self.ask(self.mine / "beta")["dirs"], ["deeper"])
        self.assertEqual(self.ask(self.mine / "Alpha"), {"allowed": True, "found": True, "dirs": [], "cut": False})

    def test_a_path_that_is_not_one_is_refused(self) -> None:
        for path in (f"{self.mine}/../theirs", f"{self.mine}/beta/..", "mine", "", f"{self.mine}/", f"{self.mine}//beta",
                     f"{self.mine}/./beta", f"{self.mine}/be\x00ta", 7, None, "/" + "a" * 1001):
            with self.assertRaises(BadArgs, msg=repr(path)):
                self.ask(path)
        for roots in ({}, "x", [7], ["relative"], [str(self.mine)] * 51):
            with self.assertRaises(BadArgs, msg=repr(roots)):
                console_link.dirs_list({"path": str(self.mine), "roots": roots}, settings=self.settings)
        with self.assertRaises(BadArgs):
            console_link.dirs_list({"path": str(self.mine)}, settings=self.settings)

    def test_outside_the_askers_roots_or_the_bots_nothing_is_said(self) -> None:
        nothing = {"allowed": False, "found": False, "dirs": [], "cut": False}
        self.assertEqual(self.ask(self.theirs), nothing)
        self.assertEqual(self.ask(self.work), nothing)
        self.assertEqual(self.ask(self.outside, [str(self.outside)]), nothing)
        self.assertEqual(self.ask(self.theirs / "no-such"), nothing)
        self.assertEqual(self.ask(self.mine, []), nothing)
        self.assertEqual(self.ask(self.theirs, [str(self.mine), str(self.theirs)])["dirs"], ["secret"])

    def test_a_link_that_leads_out_of_a_root(self) -> None:
        (self.mine / "to-theirs").symlink_to(self.theirs)
        (self.mine / "to-outside").symlink_to(self.outside)
        (self.mine / "to-beta").symlink_to(self.mine / "beta")
        (self.mine / "to-file").symlink_to(self.mine / "notes.txt")
        (self.mine / "to-nothing").symlink_to(self.mine / "gone")
        nothing = {"allowed": False, "found": False, "dirs": [], "cut": False}
        self.assertEqual(self.ask(self.mine / "to-theirs"), nothing)
        self.assertEqual(self.ask(self.mine / "to-theirs" / "secret"), nothing)
        self.assertEqual(self.ask(self.mine / "to-outside"), nothing)
        self.assertEqual(self.ask(self.mine / "to-beta")["found"], True)
        self.assertEqual(self.ask(self.mine)["dirs"], ["Alpha", "beta", "to-beta", ".hidden"])
        (self.work / "alias").symlink_to(self.mine)
        self.assertEqual(self.ask(self.work / "alias", [str(self.work / "alias")])["dirs"],
                         ["Alpha", "beta", "to-beta", ".hidden"])

    def test_what_is_not_a_directory_that_can_be_read(self) -> None:
        missing = {"allowed": True, "found": False, "dirs": [], "cut": False}
        self.assertEqual(self.ask(self.mine / "no-such"), missing)
        self.assertEqual(self.ask(self.mine / "notes.txt"), missing)
        locked = self.mine / "locked"
        locked.mkdir()
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o700)
        if os.geteuid() != 0:
            self.assertEqual(self.ask(locked), missing)

    def test_ten_thousand_entries_are_cut(self) -> None:
        big = self.mine / "big"
        big.mkdir()
        for number in range(10_000):
            (big / f"d{number:05d}").mkdir()
        answer = self.ask(big)
        self.assertEqual((answer["cut"], len(answer["dirs"])), (True, console_link.DIRS_MAX))
        self.assertEqual(answer["dirs"][:2] + answer["dirs"][-1:], ["d00000", "d00001", "d00499"])
        self.assertEqual(console_link.DIRS_MAX, 500)
        with mock.patch.object(console_link, "DIRS_LOOKED_AT", 100):
            answer = self.ask(big)
        self.assertEqual((answer["cut"], len(answer["dirs"])), (True, 100))
        self.assertLess(len(console_link._encode(self.ask(big))), console_link.MAX_ANSWER_BYTES // 8)

    def test_through_the_link(self) -> None:
        link = ConsoleLink(settings=self.settings, client=None, state=self.state, runners={})
        answer = link.answer({"id": "q1", "op": "dirs.list", "args": {"path": str(self.mine), "roots": [str(self.mine)]}})
        self.assertEqual((answer["ok"], answer["data"]["dirs"]), (True, ["Alpha", "beta", ".hidden"]))
        with self.assertLogs(LOGGER, level="INFO"):
            answer = link.answer({"id": "q2", "op": "dirs.list", "args": {"path": f"{self.mine}/..", "roots": []}})
        self.assertEqual((answer["ok"], answer["code"]), (False, "BAD_ARGS"))


class RepoNewsTests(LinkCase):

    WHEN = 1797900000
    UNKNOWN = "0123456789abcdef0123456789abcdef01234567"

    def setUp(self) -> None:
        super().setUp()
        if shutil.which("git") is None:
            self.skipTest("no git on this machine")
        self.repo = self.root / "checkout"
        self.home = self.root / "home"
        self.home.mkdir()
        self.made = 0
        for patch in (mock.patch.dict(os.environ, {"HOME": str(self.home)}),
                      mock.patch.dict(console_link.GIT_ENVIRONMENT, {"GIT_CONFIG_NOSYSTEM": "1"})):
            patch.start()
            self.addCleanup(patch.stop)
        self.git("init", "-q", str(self.repo), cwd=self.root)
        self.git("symbolic-ref", "HEAD", "refs/heads/main")
        self.settings = self.make_settings(WAND_CONSOLE_REPO=str(self.repo))

    def git(self, *words: str, cwd: Path | None = None, check: bool = True, **extra: str) -> str:
        when = f"{self.WHEN + self.made} +0000"
        environment = {"HOME": str(self.home), "PATH": os.environ.get("PATH", os.defpath), "GIT_CONFIG_NOSYSTEM": "1",
                       "GIT_AUTHOR_NAME": "Made Up", "GIT_AUTHOR_EMAIL": "made-up@example.invalid",
                       "GIT_COMMITTER_NAME": "Made Up", "GIT_COMMITTER_EMAIL": "made-up@example.invalid",
                       "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when, **extra}
        done = subprocess.run(["git", *words], cwd=cwd or self.repo, env=environment, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=120)
        if check:
            self.assertEqual(done.returncode, 0, (words, done.stderr))
        return done.stdout.strip()

    def commit(self, message: str) -> str:
        note = self.root / "message"
        note.write_text(message, encoding="utf-8")
        self.git("commit", "-q", "--allow-empty", "-F", str(note))
        self.made += 1
        return self.git("rev-parse", "HEAD")

    def rewritten(self, commit: str, old: bytes, new: bytes) -> str:
        raw = self.root / "commit"
        raw.write_bytes(self.git("cat-file", "commit", commit).encode("utf-8").replace(old, new, 1) + b"\n")
        made = self.git("hash-object", "-t", "commit", "-w", str(raw))
        self.git("update-ref", "refs/heads/main", made)
        return made

    def news(self, installed: object = None, settings: Settings | None = None) -> dict:
        return console_link.repo_news({"installed": installed}, settings=settings or self.settings)

    def stand_in(self) -> tuple[Path, Path]:
        mark, program = self.root / "ran", self.root / "stand-in.sh"
        program.write_text(f'#!/bin/sh\necho "$0 $*" >> {mark}\n', encoding="utf-8")
        program.chmod(0o755)
        return program, mark

    def test_what_main_has_that_the_installed_version_has_not(self) -> None:
        first = self.commit("第一个提交")
        second = self.commit("第二个提交：修登录页\n\n正文不是标题。\n正文的第二行。")
        third = self.commit("第三个提交")
        self.assertEqual(self.news(first), {
            "state": "ok", "branch": "main", "head": third, "ahead": 2, "more": False,
            "commits": [{"id": third, "subject": "第三个提交", "when": self.WHEN + 2},
                        {"id": second, "subject": "第二个提交：修登录页", "when": self.WHEN + 1}]})
        self.assertEqual(self.news(second)["commits"], [{"id": third, "subject": "第三个提交", "when": self.WHEN + 2}])
        self.assertEqual(self.news(third), {"state": "ok", "branch": "main", "head": third, "ahead": 0, "commits": [],
                                            "more": False})

    def test_without_an_installed_version_that_main_continues_the_newest_of_main(self) -> None:
        first = self.commit("第一个提交")
        second = self.commit("第二个提交")
        beside = self.git("commit-tree", f"{first}^{{tree}}", "-p", first, "-m", "岔出去的提交")
        whole = [{"id": second, "subject": "第二个提交", "when": self.WHEN + 1},
                 {"id": first, "subject": "第一个提交", "when": self.WHEN}]
        for installed in (None, self.UNKNOWN, beside):
            self.assertEqual(self.news(installed), {"state": "ok", "branch": "main", "head": second, "ahead": None,
                                                    "commits": whole, "more": False}, installed)
        self.assertEqual(self.news(self.git("rev-parse", f"{first}^{{tree}}"))["ahead"], None)

    def test_thirty_commits_and_that_there_are_more(self) -> None:
        ids = [self.commit(f"提交 {number}") for number in range(32)]
        answer = self.news(ids[0])
        self.assertEqual((answer["ahead"], answer["more"], len(answer["commits"])), (31, True, 30))
        self.assertEqual([commit["id"] for commit in answer["commits"]], ids[:1:-1])
        self.assertEqual(answer["commits"][0], {"id": ids[31], "subject": "提交 31", "when": self.WHEN + 31})
        answer = self.news(ids[1])
        self.assertEqual((answer["ahead"], answer["more"], [commit["id"] for commit in answer["commits"]]),
                         (30, False, ids[:1:-1]))
        answer = self.news(None)
        self.assertEqual((answer["ahead"], answer["more"], len(answer["commits"])), (None, True, 30))
        self.assertEqual(console_link.NEWS_COMMITS, 30)

    def test_a_title_is_one_line_of_what_a_person_sees(self) -> None:
        told = {
            "响铃\x07在标题里": "响铃 在标题里",
            "零宽\u200b字符和\u2060连接符": "零宽 字符和 连接符",
            "方向\u202e反转 标签\U000e0041字符": "方向 反转 标签 字符",
            "分行符\u2028在标题里": "分行符 在标题里",
            "制表\t符": "制表 符",
            "私用区\ue000 没分配\u0378": "私用区  没分配",
            "\u200b前后都有\u200b": "前后都有",
            "标题一行\n\n正文第一行\n正文第二行": "标题一行",
            "标题分两行\n写的": "标题分两行 写的",
            "长" * 300: "长" * 199 + "\u2026",
            "整" * 200: "整" * 200,
            "**粗体** [链接](https://example.invalid) <b>": "**粗体** [链接](https://example.invalid) <b>",
            "占位": "\ufffd\ufffd not UTF-8",
        }
        for message in told:
            head = self.commit(message)
        self.rewritten(head, "占位".encode("utf-8"), b"\xff\xfe not UTF-8")
        answer = self.news(None)
        self.assertEqual([commit["subject"] for commit in answer["commits"]], list(told.values())[::-1])
        self.assertTrue(all(len(commit["subject"]) <= 200 for commit in answer["commits"]))
        self.assertEqual(console_link.SUBJECT_CHARS, 200)

    def test_no_setting_no_directory_no_repository_no_main(self) -> None:
        self.commit("第一个提交")
        with mock.patch.object(console_link.subprocess, "run") as run:
            self.assertEqual(self.news(settings=self.make_settings()), {"state": "not_set"})
            self.assertEqual(self.news(settings=self.make_settings(WAND_CONSOLE_REPO="")), {"state": "not_set"})
            for path in (self.root / "no-such", self.root / "keyfile-is-a-file"):
                (self.root / "keyfile-is-a-file").write_text("made up", encoding="utf-8")
                self.assertEqual(self.news(settings=self.make_settings(WAND_CONSOLE_REPO=str(path))), {"state": "not_set"})
            run.assert_not_called()
        plain = self.root / "plain"
        plain.mkdir()
        self.assertEqual(self.news(settings=self.make_settings(WAND_CONSOLE_REPO=str(plain))), {"state": "unreadable"})
        self.git("branch", "-m", "main", "trunk")
        self.assertEqual(self.news(), {"state": "unreadable"})
        self.git("update-ref", "refs/heads/main/deeper", "HEAD")
        self.assertEqual(self.news(), {"state": "unreadable"})
        self.git("update-ref", "-d", "refs/heads/main/deeper")
        self.git("update-ref", "refs/tags/refs/heads/main", "HEAD")
        self.assertEqual(self.news(), {"state": "unreadable"})
        self.git("branch", "-m", "trunk", "main")
        self.assertEqual(self.news()["state"], "ok")

    def test_a_repository_without_a_commit_and_a_machine_without_git(self) -> None:
        self.assertEqual(self.news(), {"state": "unreadable"})
        self.commit("第一个提交")
        empty = self.root / "no-programs"
        empty.mkdir()
        with mock.patch.dict(os.environ, {"PATH": str(empty)}):
            self.assertEqual(self.news(), {"state": "unreadable"})

    def test_an_installed_that_is_no_commit_id_reaches_no_command_line(self) -> None:
        head = self.commit("第一个提交")
        with mock.patch.object(console_link.subprocess, "run") as run:
            for installed in ("", "main", "HEAD", "--output=/made/up", "-n1", head[:39], head + "0", head.upper(),
                              head + "\n", " " + head, head[:20] + ".." + head[:18], "g" * 40, 7, True, [head], {"id": head}):
                with self.assertRaises(BadArgs, msg=repr(installed)):
                    self.news(installed)
            run.assert_not_called()
        link = ConsoleLink(settings=self.settings, client=None, state=self.state, runners={})
        with self.assertLogs(LOGGER, level="INFO"):
            answer = link.answer({"id": "q1", "op": "repo.news", "args": {"installed": "--all"}})
        self.assertEqual((answer["ok"], answer["code"]), (False, "BAD_ARGS"))
        answer = link.answer({"id": "q2", "op": "repo.news", "args": {"installed": head}})
        self.assertEqual((answer["ok"], answer["data"]["head"], answer["data"]["ahead"]), (True, head, 0))
        self.assertEqual(link.answer({"id": "q3", "op": "repo.news"})["data"]["ahead"], None)

    def test_git_is_given_fixed_words_and_an_environment_made_for_it(self) -> None:
        first = self.commit("第一个提交")
        head = self.commit("第二个提交")
        elsewhere = self.root / "elsewhere"
        self.git("init", "-q", str(elsewhere), cwd=self.root)
        with mock.patch.dict(os.environ, {"GIT_DIR": str(elsewhere / ".git"), "GIT_CONFIG_COUNT": "1",
                                          "GIT_CONFIG_KEY_0": "core.bare", "GIT_CONFIG_VALUE_0": "true",
                                          "ZCB_MADE_UP_SECRET": "not for git"}), \
                mock.patch.object(console_link.subprocess, "run", wraps=subprocess.run) as run:
            self.assertEqual((self.news(first)["head"], self.news(first)["ahead"]), (head, 1))
        range_ = f"{first}..{head}"
        self.assertEqual([call.args[0] for call in run.call_args_list[:4]], [
            ["git", "--no-pager", "-c", "core.fsmonitor=false", "for-each-ref", "--count=1",
             "--format=%(refname)%00%(objecttype)%00%(objectname)", "refs/heads/main"],
            ["git", "--no-pager", "-c", "core.fsmonitor=false", "merge-base", "--is-ancestor", first, head],
            ["git", "--no-pager", "-c", "core.fsmonitor=false", "rev-list", "--count", range_, "--"],
            ["git", "--no-pager", "-c", "core.fsmonitor=false", "rev-list", "--max-count=31", "--format=%ct%x00%s%x00",
             "--encoding=UTF-8", range_, "--"]])
        for call in run.call_args_list:
            self.assertEqual(call.kwargs["env"], {
                "HOME": str(self.home), "PATH": os.environ["PATH"], "GIT_NO_REPLACE_OBJECTS": "1",
                "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "", "GIT_CONFIG_NOSYSTEM": "1"})
            self.assertEqual((call.kwargs["cwd"], call.kwargs["stdin"], call.kwargs["stderr"]),
                             (self.repo, subprocess.DEVNULL, subprocess.DEVNULL))
            self.assertTrue(0 < call.kwargs["timeout"] <= console_link.REPO_NEWS_SECONDS, call.kwargs["timeout"])
            self.assertNotIn("shell", call.kwargs)

    def test_nothing_the_repository_names_is_run_and_nothing_is_fetched(self) -> None:
        if os.name == "nt":
            self.skipTest("the stand-ins are shell scripts")
        program, mark = self.stand_in()
        first = self.commit("第一个提交")
        head = self.rewritten(self.commit("带签名的提交"), b"\n\n",
                              b"\ngpgsig -----BEGIN PGP SIGNATURE-----\n \n made-up\n -----END PGP SIGNATURE-----\n\n")
        for name, value in {
            "core.pager": str(program), "pager.log": str(program), "pager.rev-list": str(program),
            "pager.for-each-ref": str(program), "pager.merge-base": str(program),
            "alias.log": f"!{program}", "alias.rev-list": f"!{program}", "alias.for-each-ref": f"!{program}",
            "alias.merge-base": f"!{program}", "core.fsmonitor": str(program), "core.sshCommand": str(program),
            "log.showSignature": "true", "gpg.program": str(program),
            "extensions.partialClone": "origin", "remote.origin.promisor": "true",
            "remote.origin.url": f"ext::{program} %S", "protocol.ext.allow": "always",
        }.items():
            self.git("config", name, value)

        def ran() -> bool:
            there = mark.exists()
            mark.unlink(missing_ok=True)
            return there

        self.git("status", check=False)
        self.assertTrue(ran(), "core.fsmonitor was not run by `git status`: this test holds nothing")
        self.git("log", "-n", "1", "--format=%s", check=False)
        self.assertTrue(ran(), "gpg.program was not run by `git log`: this test holds nothing")
        self.git("cat-file", "-e", self.UNKNOWN, check=False)
        self.assertTrue(ran(), "the promisor remote's program was not run: this test holds nothing")

        for installed, ahead in ((first, 1), (None, None), (self.UNKNOWN, None), (head, 0)):
            answer = self.news(installed)
            self.assertEqual((answer["state"], answer["head"], answer["ahead"]), ("ok", head, ahead), installed)
            self.assertFalse(ran(), f"something the repository names was run (installed: {installed})")
        self.assertEqual(self.news(None)["commits"][0]["subject"], "带签名的提交")

    def test_a_commit_is_what_its_id_names_not_what_stands_in_its_place(self) -> None:
        first = self.commit("第一个提交")
        head = self.commit("真的标题")
        other = self.git("commit-tree", f"{first}^{{tree}}", "-p", first, "-m", "换上去的标题")
        self.git("replace", head, other)
        self.assertEqual(self.git("log", "-n", "1", "--format=%s", head), "换上去的标题")
        self.assertEqual(self.news(first)["commits"], [{"id": head, "subject": "真的标题", "when": self.WHEN + 1}])

    def test_a_git_that_does_not_end_or_prints_too_much_is_not_waited_for_or_read(self) -> None:
        if os.name == "nt":
            self.skipTest("the stand-in is a shell script")
        self.commit("标题" * 60)
        with mock.patch.object(console_link, "GIT_OUTPUT_BYTES", 100):
            self.assertEqual(self.news(), {"state": "unreadable"})
        self.assertEqual(self.news()["state"], "ok")
        slow = self.root / "slow"
        slow.mkdir()
        (slow / "git").write_text("#!/bin/sh\nsleep 30\n", encoding="utf-8")
        (slow / "git").chmod(0o755)
        began = time.monotonic()
        with mock.patch.dict(os.environ, {"PATH": f"{slow}{os.pathsep}{os.environ['PATH']}"}), \
                mock.patch.object(console_link, "REPO_NEWS_SECONDS", 0.3):
            self.assertEqual(self.news(), {"state": "unreadable"})
        self.assertLess(time.monotonic() - began, 20)

    def test_one_deadline_for_all_the_git_calls(self) -> None:
        if os.name == "nt":
            self.skipTest("the stand-in is a shell script")
        first = self.commit("第一个")
        self.commit("第二个")
        real = shutil.which("git")
        slow = self.root / "slow"
        slow.mkdir()
        (slow / "git").write_text(f'#!/bin/sh\nsleep 0.4\nexec "{real}" "$@"\n', encoding="utf-8")
        (slow / "git").chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{slow}{os.pathsep}{os.environ['PATH']}"}):
            with mock.patch.object(console_link, "REPO_NEWS_SECONDS", 3.0):
                self.assertEqual(self.news(first)["ahead"], 1)
            began = time.monotonic()
            with mock.patch.object(console_link, "REPO_NEWS_SECONDS", 1.0):
                self.assertEqual(self.news(first), {"state": "unreadable"})
            self.assertLess(time.monotonic() - began, 1.0 + 2 * console_link.GIT_FLOOR_SECONDS + 0.5)
        self.assertEqual((console_link.REPO_NEWS_SECONDS, console_link.GIT_FLOOR_SECONDS), (4.0, 0.1))

    def test_what_git_prints_is_held_to_its_pattern(self) -> None:
        head = self.commit("第一个提交")
        listing = f"commit {head}\n{self.WHEN}\x00第一个提交\x00\n"
        main = f"refs/heads/main\x00commit\x00{head}\n"

        def answer(*printed: tuple[int, str] | None) -> dict:
            with mock.patch.object(console_link, "_git", side_effect=list(printed)):
                return self.news(None)

        self.assertEqual(answer((0, main), (0, listing))["commits"], [{"id": head, "subject": "第一个提交", "when": self.WHEN}])
        for broken in (f"refs/heads/main\x00tag\x00{head}\n", f"refs/heads/main\x00commit\x00{head[:39]}\n",
                       f"refs/heads/main\x00commit\x00{head}\nrefs/heads/main\x00commit\x00{head}\n", "", main[:-1]):
            self.assertEqual(answer((0, broken)), {"state": "unreadable"}, broken)
        self.assertEqual(answer((1, main)), {"state": "unreadable"})
        self.assertEqual(answer(None), {"state": "unreadable"})
        for broken in (listing[:-1], listing + "warning: made up\n", f"commit {head[:39]}\n1\x00x\x00\n",
                       f"commit {head}\n-5\x00x\x00\n", f"commit {head}\n1\x00x\n", f"{head}\n1\x00x\x00\n"):
            self.assertEqual(answer((0, main), (0, broken)), {"state": "unreadable"}, broken)
        self.assertEqual(answer((0, main), (128, listing)), {"state": "unreadable"})
        self.assertEqual(answer((0, main), None), {"state": "unreadable"})
        for when in ("", "9" * 13):
            self.assertEqual(answer((0, main), (0, f"commit {head}\n{when}\x00第一个提交\x00\n"))["commits"],
                             [{"id": head, "subject": "第一个提交", "when": 0}], when)
        with mock.patch.object(console_link, "_git", side_effect=[(0, main), None]):
            self.assertEqual(self.news(head), {"state": "unreadable"})
        for count in ((0, "many\n"), (0, "3"), (0, "-1\n"), (128, "3\n"), None):
            with mock.patch.object(console_link, "_git", side_effect=[(0, main), (0, ""), count]):
                self.assertEqual(self.news(head), {"state": "unreadable"}, count)

    def test_the_setting(self) -> None:
        self.assertIsNone(self.make_settings().console_repo)
        self.assertIsNone(self.make_settings(WAND_CONSOLE_REPO="  ").console_repo)
        self.assertEqual(self.make_settings(WAND_CONSOLE_REPO=f" {self.repo} ").console_repo, self.repo)
        with self.assertRaises(ConfigError):
            self.make_settings(WAND_CONSOLE_REPO="checkout")


class CatalogsTests(unittest.TestCase):
    def test_a_list_that_takes_long_is_not_waited_for_and_is_there_the_next_time(self) -> None:
        gate, asked = threading.Event(), []

        def read(backend: str) -> list[ModelInfo]:
            asked.append(backend)
            gate.wait(60)
            return models_of(backend)

        catalogs = Catalogs(read, wait=0.05)
        began = time.monotonic()
        self.assertEqual(catalogs.known(("codex",)), {})
        self.assertEqual(catalogs.known(("codex",)), {})
        self.assertLess(time.monotonic() - began, 30)
        gate.set()
        catalogs._reader.join(60)
        self.assertEqual(list(catalogs.known(("codex",))), ["codex"])
        self.assertEqual(asked, ["codex"])

    def test_a_list_is_kept_for_a_while_and_then_read_again(self) -> None:
        now, asked = [1000.0], []

        def read(backend: str) -> list[ModelInfo]:
            asked.append(backend)
            return models_of(backend)[:len(asked)]

        catalogs = Catalogs(read, keep=600, wait=30, clock=lambda: now[0])
        self.assertEqual(len(catalogs.known(("claude",))["claude"]), 1)
        now[0] += 599
        self.assertEqual(len(catalogs.known(("claude",))["claude"]), 1)
        self.assertEqual(asked, ["claude"])
        now[0] += 2
        self.assertEqual(len(catalogs.known(("claude",))["claude"]), 2)
        self.assertEqual(asked, ["claude", "claude"])

    def test_a_list_that_cannot_be_read_is_left_out_and_asked_for_again(self) -> None:
        failing = [True]

        def read(backend: str) -> list[ModelInfo]:
            if failing[0] and backend == "codex":
                raise RuntimeError("could not read /made/up/path/of/a/cli")
            return models_of(backend)

        catalogs = Catalogs(read, wait=30)
        with self.assertLogs(LOGGER, "WARNING") as logged:
            self.assertEqual(list(catalogs.known(("codex", "claude"))), ["claude"])
        self.assertEqual(len(logged.output), 1)
        self.assertIn("the codex model list could not be read (RuntimeError)", logged.output[0])
        self.assertNotIn("/made/up", logged.output[0])
        failing[0] = False
        self.assertEqual(list(catalogs.known(("codex", "claude"))), ["codex", "claude"])


class AnswerTests(LinkCase):
    def link(self, **parts: object) -> ConsoleLink:
        runners = {"claude": object(), "codex": object()}
        return ConsoleLink(settings=self.settings, client=None, state=self.state, runners=runners,
                           catalog=models_of, **parts)

    def test_an_operation_answers_with_its_data(self) -> None:
        self.bind("修登录页")
        answer = self.link().answer({"id": "q1", "op": "session.info", "args": {"topic": "修登录页"}})
        self.assertEqual((answer["id"], answer["ok"], answer["data"]["backend"]), ("q1", True, "claude"))
        answer = self.link().answer({"id": 7, "op": "choices"})
        self.assertEqual((answer["id"], answer["ok"]), (7, True))
        self.assertEqual([item["id"] for item in answer["data"]["backends"]], ["claude", "codex"])

    def test_the_eight_operations(self) -> None:
        self.assertEqual(sorted(self.link().operations),
                         ["choices", "commands.list", "dirs.list", "history.read", "repo.news", "session.info",
                          "sessions.list", "usage.read"])

    def test_usage_read_is_the_text_usage_gives_read_at_that_moment(self) -> None:
        reads = []

        def usage_now() -> str:
            reads.append(1)
            return f"**用量**\n\n账号 b · 5 小时 {30 + len(reads)}%"

        link = self.link(usage=usage_now)
        link.usage._clock = lambda: 1797900000.0 + len(reads)
        first = link.answer({"id": "q1", "op": "usage.read", "args": {}})
        self.assertEqual(first, {"id": "q1", "ok": True, "data": {
            "text": "**用量**\n\n账号 b · 5 小时 31%", "at": 1797900001.0, "pending": False}})
        second = link.answer({"id": "q2", "op": "usage.read"})
        self.assertEqual((second["data"]["text"][-3:], second["data"]["at"], len(reads)), ("32%", 1797900002.0, 2))

    def test_a_reading_that_takes_long_is_not_waited_for_on_the_links_thread(self) -> None:
        release = threading.Event()
        texts = iter(["第一次", "第二次"])

        def slow() -> str:
            release.wait(10)
            return next(texts)

        link = self.link(usage=slow)
        link.usage.wait = 0.05
        started = time.monotonic()
        answer = link.answer({"id": "q", "op": "usage.read", "args": {}})
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(answer["data"], {"text": "", "at": None, "pending": True})
        self.assertTrue(link.answer({"id": "q", "op": "choices"})["ok"])
        reader = link.usage._reader
        self.assertEqual(link.answer({"id": "q", "op": "usage.read"})["data"]["pending"], True)
        self.assertIs(link.usage._reader, reader)
        release.set()
        reader.join(5)
        link.usage.wait = 5
        done = link.answer({"id": "q", "op": "usage.read"})["data"]
        self.assertEqual((done["text"], done["pending"]), ("第二次", False))

    def test_the_reading_before_is_given_while_the_next_is_on_its_way(self) -> None:
        release = threading.Event()
        release.set()
        link = self.link(usage=lambda: (release.wait(10), "读到的用量")[1])
        self.assertEqual(link.answer({"id": "q", "op": "usage.read"})["data"]["text"], "读到的用量")
        release.clear()
        link.usage.wait = 0.05
        late = link.answer({"id": "q", "op": "usage.read"})["data"]
        self.assertEqual((late["text"], late["pending"], isinstance(late["at"], float)), ("读到的用量", True, True))
        release.set()

    def test_usage_read_without_a_reader_and_one_that_fails(self) -> None:
        self.assertEqual(self.link().answer({"id": "q", "op": "usage.read", "args": {}}),
                         {"id": "q", "ok": False, "code": "UNAVAILABLE", "msg": "this Bot cannot read its usage"})

        def broken() -> str:
            raise OSError(13, "Permission denied", "/made/up/accounts/b.token")

        with self.assertLogs(LOGGER, "ERROR"):
            answer = self.link(usage=broken).answer({"id": "q", "op": "usage.read", "args": {}})
        self.assertEqual(answer, {"id": "q", "ok": False, "code": "INTERNAL", "msg": "PermissionError"})

    def test_an_unknown_operation(self) -> None:
        for op in ("files.read", "", None, 5, ["choices"]):
            with self.subTest(op=op):
                self.assertEqual(self.link().answer({"id": "q", "op": op, "args": {}}),
                                 {"id": "q", "ok": False, "code": "UNKNOWN_OP", "msg": "the Bot has no such operation"})

    def test_bad_arguments(self) -> None:
        with self.assertLogs(LOGGER, "INFO"):
            answer = self.link().answer({"id": "q", "op": "history.read", "args": {"topic": 5}})
            self.assertEqual(answer, {"id": "q", "ok": False, "code": "BAD_ARGS", "msg": "topic must be a string"})
            for args in ([], "topic", 3):
                answer = self.link().answer({"id": "q", "op": "choices", "args": args})
                self.assertEqual((answer["ok"], answer["code"], answer["msg"]), (False, "BAD_ARGS", "args must be an object"))

    def test_an_operation_that_raises_is_answered_and_logged_without_its_text(self) -> None:
        link = self.link()
        link.operations["history.read"] = mock.Mock(side_effect=OSError(13, "Permission denied", "/made/up/record.jsonl"))
        with self.assertLogs(LOGGER, "ERROR") as logged:
            answer = link.answer({"id": "q", "op": "history.read", "args": {"topic": "修登录页"}})
        self.assertEqual(answer, {"id": "q", "ok": False, "code": "INTERNAL", "msg": "PermissionError"})
        self.assertIn("history.read failed", logged.output[0])

    def test_a_malformed_record_is_answered_and_the_next_query_too(self) -> None:
        link = self.link()
        writer = self.claude_record()
        self.bind("修登录页", cli_id=writer.session_id)
        writer.user("第一句", entrypoint="claude-vscode")
        writer.answer("好。")
        with writer.path.open("ab") as handle:
            handle.write(b"\xff\xfe not utf-8\n{no json\n[1, 2]\n")
            handle.write(json.dumps({"type": "user", "message": {"role": "user", "content": 5}}).encode() + b"\n")
            handle.write(json.dumps({"type": "assistant", "message": "text", "cwd": 5}).encode() + b"\n")
        answer = link.answer({"id": "q1", "op": "history.read", "args": {"topic": "修登录页"}})
        self.assertEqual(answer, {"id": "q1", "ok": True, "data": {"before": None, "turns": [
            {"ts": None, "user": "第一句", "answer": "好。"}]}})
        with writer.path.open("ab") as handle:
            handle.write(b"[" * 200_000 + b"\n")
        with self.assertLogs(LOGGER, "ERROR"):
            answer = link.answer({"id": "q2", "op": "history.read", "args": {"topic": "修登录页"}})
        self.assertEqual(answer, {"id": "q2", "ok": False, "code": "INTERNAL", "msg": "RecursionError"})
        self.assertEqual(link.answer({"id": "q3", "op": "session.info", "args": {"topic": "修登录页"}})["ok"], True)

    def test_an_answer_over_the_links_size_is_not_sent(self) -> None:
        self.bind("修登录页")
        with mock.patch.object(console_link, "MAX_ANSWER_BYTES", 50), self.assertLogs(LOGGER, "WARNING"):
            answer = self.link().answer({"id": "q", "op": "session.info", "args": {"topic": "修登录页"}})
        self.assertEqual((answer["id"], answer["ok"], answer["code"]), ("q", False, "TOO_LARGE"))


DROP = "drop"
HIGH_FD = 600


def beyond_reach(listener: socket.socket) -> socket.socket:
    try:
        import fcntl
        number = fcntl.fcntl(listener.fileno(), fcntl.F_DUPFD_CLOEXEC, HIGH_FD)
    except (ImportError, OSError):
        return listener
    family, kind, protocol = listener.family, listener.type, listener.proto
    listener.close()
    return socket.socket(family, kind, protocol, fileno=number)


class FakeConsole:

    def __init__(self, hold: float = 0.05) -> None:
        self.script: deque = deque()
        self.polls: list[dict] = []
        self.answers: list[dict] = []
        self.cut: deque = deque()
        self.requests: list[tuple[str, dict]] = []
        self.changed = threading.Condition()
        self.closing = threading.Event()
        self.released = threading.Event()
        self.hold = hold
        console = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: object) -> None:
                pass

            def reply(self, status: int, body: dict) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                if self.path == "/api/v1/server_settings":
                    self.reply(200, {"result": "success", "msg": "", "server_version": "12.2", "server_feature_level": 400})
                else:
                    self.reply(404, {"result": "error", "msg": "Not found", "code": "NOT_FOUND"})

            def do_POST(self) -> None:
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                with console.changed:
                    console.requests.append((self.path, dict(self.headers)))
                    step = None
                    if self.path == "/api/v1/zcb/link/poll":
                        console.polls.append(json.loads(raw))
                        step = console.script.popleft() if console.script else []
                    elif self.path == "/api/v1/zcb/link/answer":
                        console.answers.append(json.loads(raw))
                        step = console.cut.popleft() if console.cut else None
                    console.changed.notify_all()
                if step == DROP:
                    self.close_connection = True
                elif self.path == "/api/v1/zcb/link/answer":
                    self.reply(200, {"result": "success", "msg": ""})
                elif isinstance(step, int):
                    self.reply(step, {"result": "error", "msg": "made up", "code": "MADE_UP"})
                elif step is None:
                    self.reply(404, {"result": "error", "msg": "Not found", "code": "NOT_FOUND"})
                elif isinstance(step, dict):
                    console.released.wait(60)
                    self.reply(200, {"result": "success", "msg": "", "queries": step["held"]})
                else:
                    if not step:
                        console.closing.wait(console.hold)
                    self.reply(200, {"result": "success", "msg": "", "queries": step})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.socket = beyond_reach(self.server.socket)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True, name="fake-console")
        self.thread.start()

    @property
    def site(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.closing.set()
        self.released.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(10)

    def wait(self, ready, seconds: float = 20.0) -> bool:
        with self.changed:
            return self.changed.wait_for(ready, seconds)


class LoopTests(LinkCase):
    EMAIL, KEY = "console-bot@example.invalid", "made-up-key-0123456789"
    BUILTIN = False

    def broken(self) -> type[BaseException]:
        from coding_wand import server_client
        kind: type[BaseException] = server_client.ConnectionError
        return kind

    def setUp(self) -> None:
        super().setUp()
        self.console = FakeConsole()
        self.addCleanup(self.console.close)
        keyfile = self.root / "keyfile"
        keyfile.write_text(f"[api]\nemail = {self.EMAIL}\nkey = {self.KEY}\nsite = {self.console.site}\n", encoding="utf-8")
        keyfile.chmod(0o600)
        self.client = build_client(keyfile, builtin=self.BUILTIN)
        self.addCleanup(lambda: self.client.session and self.client.session.close())

    def link(self, **parts: object) -> ConsoleLink:
        link = ConsoleLink(settings=self.settings, client=self.client, state=self.state,
                           runners={"claude": object()}, catalog=models_of,
                           **{"backoff": (0.02, 0.1), "quiet": 0.01, **parts})
        self.addCleanup(link.shutdown, 10)
        return link

    def state_of(self, link: ConsoleLink) -> str:
        return (f"polls={len(self.console.polls)} answers={self.console.answers!r} script={list(self.console.script)!r} "
                f"alive={link._thread is not None and link._thread.is_alive()}")

    def test_a_round_trip_for_every_operation_and_for_what_cannot_be_carried_out(self) -> None:
        writer = self.claude_record()
        writer.user("修一下登录页的样式" + delivery_note("zh"), entrypoint="coding-wand")
        writer.answer("改好了。", entrypoint="coding-wand")
        self.bind("修登录页", cli_id=writer.session_id)
        link = self.link()
        link.operations["broken"] = mock.Mock(side_effect=RuntimeError("made up"))
        self.console.script.append([
            {"id": "q1", "op": "sessions.list", "args": {"backend": None, "query": "", "limit": 10, "offset": 0}},
            {"id": "q2", "op": "history.read", "args": {"topic": "修登录页", "before": None, "limit": 10}},
            {"id": "q3", "op": "session.info", "args": {"topic": "修登录页"}},
            {"id": "q4", "op": "commands.list", "args": {"topic": "修登录页"}},
            {"id": "q5", "op": "choices", "args": {}},
            {"id": "q6", "op": "files.read", "args": {"path": "/etc/passwd"}},
            {"id": "q7", "op": "history.read", "args": {"topic": ["修登录页"]}},
            {"id": "q8", "op": "broken", "args": {}},
            {"op": "choices", "args": {}},
            "not a query",
            {"id": "q9", "op": "session.info", "args": {"topic": "没人用的话题"}},
        ])
        with self.assertLogs(LOGGER, "INFO") as logged:
            link.start()
            self.assertTrue(self.console.wait(lambda: len(self.console.answers) >= 9), self.state_of(link))
        answers = {answer["id"]: answer for answer in self.console.answers}
        self.assertEqual(sorted(answer["id"] for answer in self.console.answers), [f"q{number}" for number in range(1, 10)])
        self.assertEqual(answers["q1"], {"id": "q1", "ok": True, "data": {"has_more": False, "sessions": [
            {"backend": "claude", "session_id": writer.session_id, "title": "修一下登录页的样式", "cwd": str(self.work),
             "last_ts": mock.ANY, "topic": "修登录页"}]}})
        self.assertEqual(answers["q2"], {"id": "q2", "ok": True, "data": {"before": None, "turns": [
            {"ts": None, "user": "修一下登录页的样式", "answer": "改好了。"}]}})
        self.assertEqual((answers["q3"]["ok"], answers["q3"]["data"]["bound"], answers["q3"]["data"]["session_id"]),
                         (True, True, writer.session_id))
        self.assertEqual(answers["q4"], {"id": "q4", "ok": True, "data": {"commands": [], "source": "none"}})
        self.assertEqual(answers["q5"]["data"]["backends"], [{"id": "claude", "models": [
            {"id": "claude-large", "label": "Large", "efforts": ["low", "high"]},
            {"id": "claude-small", "label": "Small", "efforts": []}]}])
        self.assertEqual((answers["q6"]["ok"], answers["q6"]["code"]), (False, "UNKNOWN_OP"))
        self.assertEqual((answers["q7"]["ok"], answers["q7"]["code"]), (False, "BAD_ARGS"))
        self.assertEqual(answers["q8"], {"id": "q8", "ok": False, "code": "INTERNAL", "msg": "RuntimeError"})
        self.assertEqual((answers["q9"]["ok"], answers["q9"]["data"]["bound"]), (True, False))
        self.assertEqual(sum("a query without an id was dropped" in line for line in logged.output), 2)
        self.assertEqual(self.console.polls[0], {"wait": 25})
        basic = "Basic " + base64.b64encode(f"{self.EMAIL}:{self.KEY}".encode()).decode()
        self.assertEqual({path for path, _headers in self.console.requests},
                         {"/api/v1/zcb/link/poll", "/api/v1/zcb/link/answer"})
        for path, headers in self.console.requests:
            self.assertEqual((headers.get("Authorization"), headers.get("Content-Type")), (basic, "application/json"), path)
        polls = len(self.console.polls)
        self.assertTrue(self.console.wait(lambda: len(self.console.polls) > polls + 1), self.state_of(link))

    def test_the_first_404_ends_it_for_good_and_is_said_once(self) -> None:
        self.console.script.append(404)
        link = self.link()
        with self.assertLogs(LOGGER, "INFO") as logged:
            link.start()
            link._thread.join(20)
        self.assertFalse(link._thread.is_alive(), self.state_of(link))
        time.sleep(0.3)
        self.assertEqual(len(self.console.polls), 1)
        self.assertEqual(len(logged.output), 1, logged.output)
        self.assertIn("has no /api/v1/zcb/link/poll (404)", logged.output[0])
        self.assertIn("not asking again", logged.output[0])

    def test_a_connection_error_or_a_refusal_backs_off_and_it_recovers(self) -> None:
        self.bind("修登录页")
        self.console.script.extend([DROP, 502, 401, [{"id": "q1", "op": "session.info", "args": {"topic": "修登录页"}}]])
        link = self.link()
        with self.assertLogs(LOGGER, "INFO") as logged:
            link.start()
            self.assertTrue(self.console.wait(lambda: len(self.console.answers) >= 1), self.state_of(link))
        self.assertEqual((self.console.answers[0]["id"], self.console.answers[0]["ok"]), ("q1", True))
        failed = [line for line in logged.output if "the poll failed" in line]
        self.assertEqual(len(failed), 1, logged.output)
        self.assertIn("ConnectionError", failed[0])
        self.assertNotIn("127.0.0.1", "\n".join(logged.output))
        self.assertEqual(sum("connected again after 3 failed poll(s)" in line for line in logged.output), 1, logged.output)

    def test_the_wait_between_failed_polls_grows_to_its_cap(self) -> None:
        self.console.script.extend([500] * 6)
        link = self.link(backoff=(1.0, 5.0))
        waits: list[float] = []
        link._stop = mock.Mock(is_set=lambda: len(waits) >= 6, wait=waits.append)
        with self.assertLogs(LOGGER, "WARNING"):
            link._loop()
        self.assertEqual(waits, [1.0, 2.0, 4.0, 5.0, 5.0, 5.0])
        self.assertEqual(len(self.console.polls), 6)

    def test_an_answer_that_cannot_be_delivered_does_not_end_the_loop(self) -> None:
        self.bind("修登录页")
        link = self.link()
        posted = link._post

        def post(route: str, body: dict, *seconds: float) -> tuple[int, object]:
            if body.get("id") == "q1":
                raise ConnectionError("made up")
            return posted(route, body, *seconds)

        link._post = post
        self.console.script.extend([[{"id": "q1", "op": "choices"}], [{"id": "q2", "op": "choices"}]])
        with self.assertLogs(LOGGER, "WARNING") as logged:
            link.start()
            self.assertTrue(self.console.wait(lambda: len(self.console.answers) >= 1), self.state_of(link))
            for thread in threading.enumerate():
                if thread.name == "console-link-answer":
                    thread.join(20)
        self.assertEqual([answer["id"] for answer in self.console.answers], ["q2"])
        self.assertIn("an answer was not delivered (ConnectionError)", logged.output[0])

    def test_an_answer_whose_connection_broke_is_sent_once_more(self) -> None:
        self.bind("修登录页")
        link = self.link()
        self.console.cut.append(DROP)
        link._deliver({"id": "q1", "op": "session.info", "args": {"topic": "修登录页"}})
        self.assertEqual([answer["id"] for answer in self.console.answers], ["q1", "q1"])
        self.assertEqual(self.console.answers[0], self.console.answers[1])
        self.console.cut.extend([DROP] * 5)
        with self.assertLogs(LOGGER, "WARNING") as logged:
            link._deliver({"id": "q2", "op": "choices"})
        self.assertEqual([answer["id"] for answer in self.console.answers], ["q1", "q1", "q2", "q2"])
        self.assertEqual(len(logged.output), 1, logged.output)
        self.assertIn("an answer was not delivered (ConnectionError)", logged.output[0])

    def test_an_answer_that_ran_out_of_time_is_not_sent_again(self) -> None:
        listening = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listening.close)
        link = self.link()
        for size, error in ((16_000_000, "ConnectionError"), (10, "ReadTimeout")):
            client = mock.Mock(base_url=f"http://127.0.0.1:{listening.getsockname()[1]}/", session=mock.Mock(wraps=self.client.session))
            link.client = client
            link.operations["choices"] = lambda args, size=size: {"text": "x" * size}
            with mock.patch.object(console_link, "ANSWER_TIMEOUT", 0.5), \
                    mock.patch.object(console_link, "MAX_ANSWER_BYTES", 10 ** 9), self.assertLogs(LOGGER, "WARNING") as logged:
                link._deliver({"id": "q1", "op": "choices"})
            self.assertEqual(client.session.post.call_count, 1, error)
            self.assertIn(f"an answer was not delivered ({error})", logged.output[0])

    def test_a_second_try_has_what_is_left_of_the_time(self) -> None:
        Broken = self.broken()
        now = [0.0]
        link = self.link(clock=lambda: now[0])
        times: list[tuple[float, float]] = []

        def post(route: str, body: dict, *seconds: float) -> tuple[int, object]:
            times.append(seconds)
            if len(times) == 1:
                now[0] += 60.0
                raise Broken("made up")
            return 200, {}

        link._post = post
        link._deliver({"id": "q1", "op": "choices"})
        self.assertEqual(times, [(100.0, 100.0), (40.0, 100.0)])

    def test_the_loop_goes_on_when_no_thread_can_be_started(self) -> None:
        self.bind("修登录页")
        link = self.link()
        start = threading.Thread.start
        refused: list[str] = []

        def none_left(thread: threading.Thread) -> None:
            if thread.name == "console-link-answer" and not refused:
                refused.append(thread.name)
                raise RuntimeError("can't start new thread")
            start(thread)

        self.console.script.extend([[{"id": f"q{n}", "op": "session.info", "args": {"topic": "修登录页"}}] for n in (1, 2)])
        with mock.patch.object(threading.Thread, "start", none_left), self.assertLogs(LOGGER, "WARNING") as logged:
            link.start()
            self.assertTrue(self.console.wait(lambda: len(self.console.answers) >= 2), self.state_of(link))
        self.assertEqual([(answer["id"], answer["ok"]) for answer in self.console.answers], [("q1", True), ("q2", True)])
        self.assertEqual(len(refused), 1)
        self.assertIn("no thread could be started; session.info", logged.output[0])
        self.assertTrue(link._thread.is_alive(), self.state_of(link))

    def test_an_answer_that_takes_long_holds_up_neither_the_others_nor_the_poll(self) -> None:
        self.bind("修登录页")
        link = self.link()
        go = threading.Event()
        self.addCleanup(go.set)
        link.operations["usage.read"] = lambda args: {"text": str(go.wait(60)), "at": 1.0, "pending": False}
        posted = link._post

        def post(route: str, body: dict, *seconds: float) -> tuple[int, object]:
            if body.get("id") == "q2":
                go.wait(60)
            return posted(route, body, *seconds)

        link._post = post
        self.console.script.extend([
            [{"id": "q1", "op": "usage.read"}, {"id": "q2", "op": "history.read", "args": {"topic": "修登录页"}},
             {"id": "q3", "op": "session.info", "args": {"topic": "修登录页"}}],
            [{"id": "q4", "op": "commands.list", "args": {"topic": "修登录页"}}]])
        link.start()
        self.assertTrue(self.console.wait(lambda: len(self.console.answers) >= 2), self.state_of(link))
        self.assertEqual(sorted(answer["id"] for answer in self.console.answers), ["q3", "q4"])
        polls = len(self.console.polls)
        self.assertTrue(self.console.wait(lambda: len(self.console.polls) > polls + 1), self.state_of(link))
        go.set()
        self.assertTrue(self.console.wait(lambda: len(self.console.answers) >= 4), self.state_of(link))
        answers = {answer["id"]: answer["data"] for answer in self.console.answers}
        self.assertEqual((answers["q1"]["text"], answers["q2"]), ("True", {"turns": [], "before": None}))

    def test_a_large_answer_has_its_time_for_the_sending_too(self) -> None:
        link = self.link()
        link.client = mock.Mock(base_url="http://127.0.0.1/api/")
        link._deliver({"id": "q1", "op": "nothing"})
        with self.assertRaises(console_link.PollFailed):
            link._poll()
        answer, poll = (call.kwargs["timeout"] for call in link.client.session.post.call_args_list)
        self.assertEqual((answer, poll), ((100.0, 100.0), (10.0, 40.0)))

    def test_two_lists_of_sessions_are_made_one_after_the_other(self) -> None:
        inside, most = [], []

        def listed(args: object, **parts: object) -> dict:
            inside.append(1)
            most.append(len(inside))
            time.sleep(0.05)
            inside.pop()
            return {"sessions": [], "has_more": False}

        with mock.patch.object(console_link, "sessions_list", listed):
            link = self.link()
            self.console.script.append([{"id": f"q{n}", "op": "sessions.list"} for n in range(4)])
            link.start()
            self.assertTrue(self.console.wait(lambda: len(self.console.answers) >= 4), self.state_of(link))
        self.assertEqual(most, [1, 1, 1, 1])

    def test_a_clean_stop(self) -> None:
        link = self.link()
        link.start()
        self.assertTrue(self.console.wait(lambda: len(self.console.polls) >= 2), self.state_of(link))
        link.shutdown(timeout=20)
        self.assertFalse(link._thread.is_alive(), self.state_of(link))
        polls = len(self.console.polls)
        time.sleep(0.3)
        self.assertEqual(len(self.console.polls), polls)

    def test_a_stop_does_not_wait_for_a_poll_the_service_is_holding(self) -> None:
        self.console.script.append({"held": [{"id": "late", "op": "choices"}]})
        link = self.link()
        link.start()
        self.assertTrue(self.console.wait(lambda: len(self.console.polls) >= 1), self.state_of(link))
        began = time.monotonic()
        link.shutdown(timeout=0.2)
        self.assertLess(time.monotonic() - began, 10)
        self.assertTrue(link._thread.is_alive(), self.state_of(link))
        self.console.released.set()
        link._thread.join(20)
        self.assertFalse(link._thread.is_alive(), self.state_of(link))
        self.assertEqual(self.console.answers, [])

    def test_a_server_that_does_not_hold_the_poll_is_not_hammered(self) -> None:
        self.console.hold = 0
        link = self.link(quiet=0.25)
        link.start()
        self.assertTrue(self.console.wait(lambda: len(self.console.polls) >= 2), self.state_of(link))
        time.sleep(1.0)
        link.shutdown(timeout=20)
        self.assertLessEqual(len(self.console.polls), 8, self.state_of(link))


class LoopTestsOwnClient(LoopTests):
    BUILTIN = True


class SettingTests(LinkCase):
    def test_off_unless_asked_for(self) -> None:
        self.assertFalse(self.settings.console_link)
        self.assertFalse(Settings.from_env({"WAND_ALLOWED_USER_IDS": "1", "WAND_ALLOWED_STREAM_IDS": "2"}).console_link)
        for value in ("1", "true", "YES", "on"):
            self.assertTrue(self.make_settings(WAND_CONSOLE_LINK=value).console_link, value)
        for value in ("0", "", "off", "no"):
            self.assertFalse(self.make_settings(WAND_CONSOLE_LINK=value).console_link, value)

    def test_off_nothing_is_started_and_nothing_is_asked(self) -> None:
        console = FakeConsole()
        self.addCleanup(console.close)
        client = mock.Mock()
        self.assertIsNone(console_link.start(self.settings, client=client, state=self.state, runners={}))
        time.sleep(0.2)
        self.assertEqual(client.mock_calls, [])
        self.assertEqual(console.requests, [])
        self.assertNotIn("console-link", [thread.name for thread in threading.enumerate()])

    def test_on_the_thread_runs_until_the_bot_stops_it(self) -> None:
        console = FakeConsole()
        self.addCleanup(console.close)
        keyfile = self.root / "keyfile"
        keyfile.write_text(f"[api]\nemail = bot@example.invalid\nkey = made-up\nsite = {console.site}\n", encoding="utf-8")
        client = build_client(keyfile)
        self.addCleanup(lambda: client.session and client.session.close())
        with self.assertLogs(LOGGER, "INFO"):
            link = console_link.start(self.make_settings(WAND_CONSOLE_LINK="1"), client=client, state=self.state, runners={})
        self.addCleanup(link.shutdown, 10)
        self.assertTrue(console.wait(lambda: len(console.polls) >= 1))
        self.assertIn("console-link", [thread.name for thread in threading.enumerate()])
        link.shutdown(timeout=20)
        self.assertFalse(link._thread.is_alive())

    def listen(self, settings: Settings) -> tuple[mock.Mock, ServerTransport]:
        transport = ServerTransport(FakeApi(), sleep=lambda _: None)
        environ = {key: value for key, value in os.environ.items() if key not in ("WAND_PARENT_PID", "ZCB_PARENT_PID")}
        with mock.patch.object(main_module, "require_ready"), \
                mock.patch.object(main_module, "connect", return_value=(transport, frozenset({9}), frozenset({STREAM}))), \
                mock.patch.object(main_module, "Listener", FakeListener), \
                mock.patch.object(main_module, "NativeSyncer"), \
                mock.patch.object(main_module, "check_cli_versions", return_value=([], {})), \
                mock.patch.object(main_module, "ide_bundled_binaries", return_value={}), \
                mock.patch.object(main_module.signal, "signal"), \
                mock.patch.object(console_link, "ConsoleLink") as made, \
                mock.patch.dict(os.environ, environ, clear=True), \
                self.assertLogs("coding_wand", "WARNING"):
            self.assertEqual(main_module.cmd_listen(settings, 0.2), 0)
        return made, transport

    def test_the_bot_starts_no_link_with_the_setting_off(self) -> None:
        made, _transport = self.listen(self.settings)
        made.assert_not_called()

    def test_the_bot_starts_the_link_with_its_own_client_and_stops_it_as_it_ends(self) -> None:
        settings = self.make_settings(WAND_CONSOLE_LINK="1")
        made, transport = self.listen(settings)
        made.assert_called_once()
        parts = made.call_args.kwargs
        self.assertIs(parts["settings"], settings)
        self.assertIs(parts["client"], transport.api)
        self.assertIsInstance(parts["state"], StateStore)
        self.assertEqual(parts["runners"], {})
        self.assertTrue(callable(parts["catalog"]))
        self.assertEqual(made.return_value.mock_calls, [mock.call.start(), mock.call.shutdown()])

    def test_both_settings_are_in_the_development_documents_table(self) -> None:
        document = Path(__file__).resolve().parent.parent / "docs" / "DEVELOPMENT.md"
        if not document.is_file():
            self.skipTest("no docs/DEVELOPMENT.md next to the tests (an installed copy)")
        rows = [line for line in document.read_text(encoding="utf-8").splitlines() if line.startswith("| WAND_")]
        for name in ("WAND_CONSOLE_LINK", "WAND_CONSOLE_REPO"):
            self.assertTrue(any(row.startswith(f"| {name} |") for row in rows), name)


if __name__ == "__main__":
    unittest.main()
