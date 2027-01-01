from __future__ import annotations

import json
import re
import tempfile
import time
import unittest
import uuid
from pathlib import Path

from test_transport import FakeApi
from coding_wand import i18n, keepalive, tell, workers
from coding_wand.attachments import AttachmentFetcher, names_for_blocks
from coding_wand.executor import delivery_note, followup_note, unanswered_note
from coding_wand.native_sync import (
    NativeSyncer,
    NativeTurn,
    agy_turn_is_own,
    chain_turns,
    own_entrypoints,
    read_agy_transcript,
    read_codex_rollout,
    read_transcript,
    snapshot_of,
    typed_text,
)
from coding_wand.state import StateStore
from coding_wand.transport_server import ServerTransport


class TranscriptWriter:

    def __init__(self, path: Path, cwd: str = "/srv/workspaces") -> None:
        self.path = path
        self.cwd = cwd
        self.session_id = path.stem
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    def _write(self, event: dict) -> str:
        event.setdefault("uuid", str(uuid.uuid4()))
        event.setdefault("sessionId", self.session_id)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")
        return event["uuid"]

    def title(self, text: str) -> None:
        self._write({"type": "custom-title", "customTitle": text})

    def user(self, text: str, *, entrypoint: str = "claude-vscode", meta: bool = False, timestamp: str | None = None) -> str:
        event = {
            "type": "user",
            "isMeta": meta,
            "isSidechain": False,
            "entrypoint": entrypoint,
            "cwd": self.cwd,
            "message": {"role": "user", "content": [{"type": "text", "text": text}]},
        }
        if timestamp:
            event["timestamp"] = timestamp
        return self._write(event)

    def tool_round(self, entrypoint: str = "claude-vscode") -> None:
        self._write(
            {
                "type": "assistant", "isSidechain": False, "entrypoint": entrypoint, "cwd": self.cwd,
                "message": {"model": "claude-opus-5", "content": [{"type": "text", "text": "先看看。"}, {"type": "tool_use", "id": "t1", "name": "Read", "input": {}}], "stop_reason": "tool_use"},
            }
        )
        self._write(
            {
                "type": "user", "isSidechain": False, "entrypoint": entrypoint, "cwd": self.cwd,
                "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]},
            }
        )

    def answer(self, text: str, *, entrypoint: str = "claude-vscode", model: str = "claude-opus-5", parent: str | None = None) -> str:
        event = {
            "type": "assistant", "isSidechain": False, "entrypoint": entrypoint, "cwd": self.cwd,
            "message": {"model": model, "content": [{"type": "thinking", "thinking": "..."}], "stop_reason": None},
        }
        self._write(event)
        final = {
            "type": "assistant", "isSidechain": False, "entrypoint": entrypoint, "cwd": self.cwd,
            "message": {"model": model, "content": [{"type": "text", "text": text}], "stop_reason": "end_turn"},
        }
        if parent:
            final["parentUuid"] = parent
        uid = self._write(final)
        self._write({"type": "last-prompt", "lastPrompt": "x", "leafUuid": uid})
        return uid

    def compact_summary(self, text: str = "This session is being continued from a previous conversation that ran out of context. …",
                        trigger: str = "manual") -> str:
        self._write({"type": "system", "subtype": "compact_boundary", "isSidechain": False, "cwd": self.cwd,
                     "timestamp": "2026-09-13T10:00:00.000Z",
                     "compactMetadata": {"trigger": trigger, "preTokens": 564311, "postTokens": 4933}})
        return self._write({
            "type": "user", "isSidechain": False, "isCompactSummary": True, "isVisibleInTranscriptOnly": True,
            "entrypoint": "claude-vscode", "cwd": self.cwd,
            "message": {"role": "user", "content": text},
        })

    def interrupt(self) -> None:
        self.user("[Request interrupted by user]")


class CompactionRecordTests(unittest.TestCase):
    def test_boundaries_are_reported_with_their_trigger_and_token_counts(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            writer = TranscriptWriter(Path(temporary) / f"{uuid.uuid4()}.jsonl")
            writer.user("q1"); writer.answer("a1")
            writer.compact_summary(trigger="manual")
            writer.user("q2"); writer.answer("a2")
            writer.compact_summary(trigger="auto")
            writer.user("q3"); writer.answer("a3")
            snapshot = read_transcript(writer.path)
            self.assertEqual([c.trigger for c in snapshot.compactions], ["manual", "auto"])
            self.assertEqual(len({c.uuid for c in snapshot.compactions}), 2)
            first = snapshot.compactions[0]
            self.assertEqual((first.pre_tokens, first.post_tokens), (564311, 4933))
            self.assertTrue(first.at.startswith("2026-09-13"))
            self.assertEqual([t.user_text for t in snapshot.turns], ["q1", "q2", "q3"])

    def test_a_boundary_without_metadata_still_counts(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            writer = TranscriptWriter(Path(temporary) / f"{uuid.uuid4()}.jsonl")
            writer._write({"type": "system", "subtype": "compact_boundary", "cwd": writer.cwd})
            snapshot = read_transcript(writer.path)
            self.assertEqual([(c.trigger, c.pre_tokens) for c in snapshot.compactions], [("unknown", None)])


class ApiErrorMessageTests(unittest.TestCase):
    def test_an_api_error_message_fails_its_turn_in_either_spelling(self) -> None:
        for flag in ("isApiErrorMessage", "is_api_error_message"):
            with tempfile.TemporaryDirectory() as temporary:
                writer = TranscriptWriter(Path(temporary) / f"{uuid.uuid4()}.jsonl")
                writer.user("q1")
                writer._write({"type": "assistant", "isSidechain": False, "entrypoint": "claude-vscode", "cwd": writer.cwd,
                               flag: True, "message": {"model": "<synthetic>", "stop_reason": "end_turn",
                                                       "content": [{"type": "text", "text": "API Error: 529 overloaded"}]}})
                (turn,) = read_transcript(writer.path).turns
                self.assertEqual(turn.status, "failed", flag)
                self.assertIsNone(turn.model)


class ContextAfterCompactionTests(unittest.TestCase):

    def field(self, context_at, *boundaries):
        from coding_wand.native_sync import Compaction, _context_after_compaction
        return _context_after_compaction({"context_at": context_at}, tuple(boundaries))

    def test_the_newest_boundary_wins_when_it_is_newer_than_the_last_observation(self) -> None:
        from coding_wand.native_sync import Compaction
        old = Compaction("u1", "manual", 600_000, 9_000, "2026-09-12T04:00:00.000Z")
        new = Compaction("u2", "auto", 500_000, 6_506, "2026-09-13T10:00:00.000Z")
        self.assertEqual(
            self.field("2026-09-12T00:00:00.000+00:00", old, new),
            {"context_used": 6506, "context_at": "2026-09-13T10:00:00.000Z"},
        )
        self.assertEqual(self.field("2026-09-13T11:00:00.000+00:00", old, new), {})
        self.assertEqual(self.field(None, new)["context_used"], 6506)

    def test_boundaries_without_a_usable_post_token_count_are_ignored(self) -> None:
        from coding_wand.native_sync import Compaction
        self.assertEqual(self.field(None, Compaction("u", "auto", 1, None, "2026-09-13T10:00:00Z")), {})
        self.assertEqual(self.field(None, Compaction("u", "auto", 1, -5, "2026-09-13T10:00:00Z")), {})
        self.assertEqual(self.field(None, Compaction("u", "auto", 1, 10, "")), {})
        self.assertEqual(self.field(None, Compaction("u", "auto", 1, 10, "not a date")), {})
        self.assertEqual(self.field(None), {})


class CodexCompactionTests(unittest.TestCase):
    def rollout(self, directory: Path, session_id: str) -> Path:
        path = directory / f"rollout-2026-09-06T11-00-00-{session_id}.jsonl"
        rows = [
            {"type": "session_meta", "timestamp": "2026-09-06T11:00:00.000Z",
             "payload": {"id": session_id, "cwd": "/srv/workspaces", "originator": "codex_vscode",
                         "source": "vscode", "thread_source": "user"}},
            {"type": "event_msg", "timestamp": "2026-09-06T11:10:00.000Z",
             "payload": {"type": "task_started", "turn_id": "t-1"}},
            {"type": "event_msg", "timestamp": "2026-09-06T11:10:01.000Z",
             "payload": {"type": "user_message", "message": "做点事"}},
            {"type": "event_msg", "timestamp": "2026-09-06T11:29:35.711Z",
             "payload": {"type": "item_completed", "thread_id": session_id, "turn_id": "t-1",
                         "completed_at_ms": 1788664175711, "item": {"type": "ContextCompaction", "id": "item-32"}}},
            {"type": "event_msg", "timestamp": "2026-09-06T11:30:00.000Z",
             "payload": {"type": "item_completed", "turn_id": "t-1",
                         "item": {"type": "AgentMessage", "id": "item-33",
                                  "content": [{"type": "output_text", "text": "好了"}]}}},
            {"type": "event_msg", "timestamp": "2026-09-06T11:30:01.000Z", "payload": {"type": "task_complete"}},
        ]
        path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
        return path

    def test_token_count_moves_the_gauge_so_ide_turns_count_too(self) -> None:
        from coding_wand.native_sync import _context_fields, read_codex_rollout
        with tempfile.TemporaryDirectory() as temporary:
            session_id = "01900002-0000-7000-8000-000000000012"
            path = self.rollout(Path(temporary), session_id)
            with path.open("a", encoding="utf-8") as handle:
                for stamp, used in (("2026-09-06T11:29:40.000Z", 221893), ("2026-09-06T11:31:00.000Z", 12647)):
                    handle.write(json.dumps({
                        "type": "event_msg", "timestamp": stamp,
                        "payload": {"type": "token_count", "info": {
                            "total_token_usage": {"total_tokens": used},
                            "last_token_usage": {"total_tokens": used},
                            "model_context_window": 258400}}}) + "\n")
            snapshot = read_codex_rollout(path)
            self.assertEqual(
                (snapshot.context.used, snapshot.context.window, snapshot.context.at),
                (12647, 258400, "2026-09-06T11:31:00.000Z"),
            )
            self.assertEqual([t.user_text for t in snapshot.turns], ["做点事"])
            self.assertEqual(
                _context_fields({"context_at": None}, used=snapshot.context.used,
                                window=snapshot.context.window, at=snapshot.context.at),
                {"context_used": 12647, "context_at": "2026-09-06T11:31:00.000Z", "context_window": 258400},
            )
            self.assertEqual(
                _context_fields({"context_at": "2026-09-06T12:00:00+00:00"}, used=snapshot.context.used,
                                window=snapshot.context.window, at=snapshot.context.at),
                {},
            )

    def test_a_malformed_token_count_leaves_the_gauge_alone(self) -> None:
        from coding_wand.native_sync import _context_fields
        for used in (None, True, -1, "12647", 1.5):
            self.assertEqual(_context_fields({}, used=used, window=1, at="2026-09-06T11:00:00Z"), {})
        self.assertEqual(
            _context_fields({}, used=5, window=0, at="2026-09-06T11:00:00Z"),
            {"context_used": 5, "context_at": "2026-09-06T11:00:00Z"},
        )
        self.assertEqual(_context_fields({}, used=5, window=1, at="not a date"), {})

    def test_a_compaction_item_is_read_and_keyed_by_thread_and_item_id(self) -> None:
        from coding_wand.native_sync import read_codex_rollout
        with tempfile.TemporaryDirectory() as temporary:
            session_id = "01900002-0000-7000-8000-000000000012"
            snapshot = read_codex_rollout(self.rollout(Path(temporary), session_id))
            self.assertEqual(len(snapshot.compactions), 1)
            item = snapshot.compactions[0]
            self.assertEqual(item.uuid, f"{session_id}:item-32")
            self.assertEqual((item.trigger, item.turn_id), ("unknown", "t-1"))
            self.assertEqual([(t.user_text, t.assistant_text) for t in snapshot.turns], [("做点事", "好了")])

    def test_the_trigger_comes_from_the_turn_we_drove(self) -> None:
        from coding_wand.native_sync import Compaction, _label_codex_compactions
        boundaries = (
            Compaction("s:item-1", "unknown", None, None, "2026-09-06T11:00:00Z", turn_id="t-compact"),
            Compaction("s:item-2", "unknown", None, None, "2026-09-06T12:00:00Z", turn_id="t-work"),
            Compaction("s:item-3", "unknown", None, None, "2026-09-06T13:00:00Z", turn_id="t-ide"),
        )
        own = [
            {"native_turn_id": "t-compact", "prompt": "/compact"},
            {"native_turn_id": "t-work", "prompt": "改一下代码"},
            {"native_turn_id": None, "prompt": "/compact"},
        ]
        self.assertEqual(
            [c.trigger for c in _label_codex_compactions(boundaries, own)],
            ["manual", "auto", "unknown"],
        )
        for prompt in ("/compact 只留结论和没做完的事", " /compact\n只留结论 ", "/compact keep the decisions"):
            own[0]["prompt"] = prompt
            self.assertEqual([c.trigger for c in _label_codex_compactions(boundaries, own)], ["manual", "auto", "unknown"], prompt)
        for prompt in ("/compactx", "说一下 /compact", "/review"):
            own[0]["prompt"] = prompt
            self.assertEqual(_label_codex_compactions(boundaries, own)[0].trigger, "auto", prompt)


class ReadTranscriptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "-srv-workspaces" / f"{uuid.uuid4()}.jsonl"
        self.writer = TranscriptWriter(self.path)

    def test_compaction_after_a_completed_turn_adds_no_turn(self) -> None:
        w = self.writer
        w.user("问题一")
        w.answer("回答一")
        summary = w.compact_summary()
        w.user("<local-command-caveat>…", meta=True)
        w.answer("摘要之后的自动续写", parent=summary)
        snap = read_transcript(self.path)
        self.assertEqual([(t.user_text, t.assistant_text, t.status) for t in snap.turns],
                         [("问题一", "回答一", "completed")])

    def test_compaction_inside_an_open_turn_keeps_the_answer_on_the_question(self) -> None:
        w = self.writer
        w.user("问题二")
        w.tool_round()
        summary = w.compact_summary()
        w.answer("回答二", parent=summary)
        snap = read_transcript(self.path)
        self.assertEqual([(t.user_text, t.assistant_text, t.status) for t in snap.turns],
                         [("问题二", "回答二", "completed")])
        self.assertIsNone(snap.running)

    def test_turns_are_reconstructed_with_sources_and_statuses(self) -> None:
        w = self.writer
        w.title("我的会话")
        w.user("第一问")
        w.tool_round()
        first = w.answer("第一答")
        meta = w.user("This session is being continued", meta=True)
        w.answer("continued", parent=meta)
        w.user("Bot 的问题", entrypoint="coding-wand")
        w.answer("Bot 的答复", entrypoint="coding-wand", model="claude-opus-5[1m]")
        w.user("被打断的问题")
        w.tool_round()
        w.interrupt()
        w.user("追加一句", entrypoint="claude-vscode")
        w.user("还在进行中的问题")

        snapshot = read_transcript(self.path)

        self.assertEqual(snapshot.title, "我的会话")
        self.assertEqual(snapshot.cwd, "/srv/workspaces")
        self.assertEqual(snapshot.last_model, "claude-opus-5")
        statuses = [(t.user_text, t.assistant_text, t.status, t.entrypoint) for t in snapshot.turns]
        self.assertEqual(
            statuses,
            [
                ("第一问", "第一答", "completed", "claude-vscode"),
                ("Bot 的问题", "Bot 的答复", "completed", "coding-wand"),
                ("被打断的问题", "先看看。", "interrupted", "claude-vscode"),
                ("追加一句\n\n还在进行中的问题", "", "running", "claude-vscode"),
            ],
        )
        self.assertEqual(snapshot.turns[0].turn_id, first)
        self.assertEqual(snapshot.turns[1].model, "claude-opus-5[1m]")
        self.assertIsNotNone(snapshot.running)


    def test_compaction_summary_does_not_open_a_turn(self) -> None:
        w = self.writer
        w.user("压缩前的问题")
        done = w.answer("压缩前的回答")
        w._write({"type": "system", "subtype": "compact_boundary", "content": "Conversation compacted",
                  "compactMetadata": {"trigger": "manual", "preTokens": 120000}, "isMeta": False})
        summary = w._write({"type": "user", "isCompactSummary": True, "isVisibleInTranscriptOnly": True,
                            "message": {"role": "user", "content": "This session is being continued from a previous conversation that ran out of context. Summary..."}})
        w.answer("synthetic ack", parent=summary)
        w.user("This session is being continued from a previous conversation. More summary text.")

        snapshot = read_transcript(self.path)
        self.assertEqual([t.status for t in snapshot.turns], ["completed"])
        self.assertEqual(snapshot.turns[-1].turn_id, done)
        self.assertIsNone(snapshot.running)

        w.user("压缩后的新问题")
        w.answer("压缩后的回答")
        snapshot = read_transcript(self.path)
        self.assertEqual([t.user_text for t in snapshot.turns], ["压缩前的问题", "压缩后的新问题"])

    def test_silently_killed_turn_does_not_swallow_the_next_clients_message(self) -> None:
        w = self.writer
        w.user("下一次例会是什么时候？", entrypoint="coding-wand", timestamp="2026-09-07T03:30:00.000Z")
        w._write({"type": "assistant", "isSidechain": False, "entrypoint": "coding-wand", "cwd": w.cwd,
                  "timestamp": "2026-09-07T03:30:05.000Z",
                  "message": {"model": "claude-opus-5", "content": [{"type": "tool_use", "id": "t9", "name": "WebSearch", "input": {}}], "stop_reason": "tool_use"}})
        ide = w.user("例会什么时候开，开多久？", entrypoint="claude-vscode", timestamp="2026-09-07T07:44:00.000Z")
        w.answer("下周一上午，一小时。", parent=None)

        snapshot = read_transcript(self.path)
        self.assertEqual(
            [(t.status, t.entrypoint, t.user_text) for t in snapshot.turns],
            [("interrupted", "coding-wand", "下一次例会是什么时候？"),
             ("completed", "claude-vscode", "例会什么时候开，开多久？")],
        )

        w2 = TranscriptWriter(self.path.with_name("steer.jsonl"))
        w2.user("第一句", timestamp="2026-09-07T08:00:00.000Z")
        w2.user("补充一句", timestamp="2026-09-07T08:05:00.000Z")
        w2.answer("好")
        self.assertEqual([t.user_text for t in read_transcript(w2.path).turns], ["第一句\n\n补充一句"])

        w3 = TranscriptWriter(self.path.with_name("stale.jsonl"))
        w3.user("旧问题", timestamp="2026-09-07T01:00:00.000Z")
        w3.user("新问题", timestamp="2026-09-07T13:00:00.000Z")
        w3.answer("答")
        self.assertEqual([(t.status, t.user_text) for t in read_transcript(w3.path).turns],
                         [("interrupted", "旧问题"), ("completed", "新问题")])

    def test_local_command_records_are_not_conversation(self) -> None:
        w = self.writer
        w.user("<local-command-caveat>Caveat: ...</local-command-caveat>", meta=True)
        w.user("<command-name>/compact</command-name>\n<command-message>compact</command-message>\n<command-args></command-args>")
        w.user("<local-command-stdout>Compacted </local-command-stdout>")
        opened = w.user("接着做\n<system-reminder>\nbackground context\n</system-reminder>")
        w.answer("好")
        w.user("<command-name>/model</command-name><command-args>opus</command-args>")

        snapshot = read_transcript(self.path)
        self.assertEqual([(t.user_text, t.status) for t in snapshot.turns], [("接着做", "completed")])
        self.assertIsNone(snapshot.running)
        self.assertEqual(typed_text("<ide_selection>x</ide_selection>问题"), "问题")

    def _notice(self, timestamp: str) -> str:
        return self.writer._write({
            "type": "user", "isSidechain": False, "entrypoint": "claude-vscode", "cwd": self.writer.cwd,
            "timestamp": timestamp, "rowSource": "recorded", "sentAtMs": 1893456000000,
            "origin": {"kind": "task-notification", "producer": "session-task", "runId": "run-x1"},
            "message": {"role": "user", "content": "<task-notification><task-id>x1</task-id></task-notification>"},
        })

    def test_a_notification_inside_an_open_turn_is_not_a_steer(self) -> None:
        w = self.writer
        w.user("起个后台任务", timestamp="2030-01-02T08:00:00.000Z")
        w.tool_round()
        self._notice("2030-01-02T08:01:00.000Z")
        done = w.answer("任务跑完了")
        (turn,) = read_transcript(self.path).turns
        self.assertEqual((turn.user_text, turn.assistant_text, turn.status, turn.extra, turn.turn_id),
                         ("起个后台任务", "任务跑完了", "completed", 0, done))

    def test_a_notification_after_a_closed_turn_is_read_as_before(self) -> None:
        w = self.writer
        w.user("起个后台任务", timestamp="2030-01-02T08:00:00.000Z")
        first = w.answer("已经在后台跑了")
        self._notice("2030-01-02T08:10:00.000Z")
        second = w.answer("任务跑完了")
        turns = read_transcript(self.path).turns
        self.assertEqual([(t.turn_id, t.assistant_text) for t in turns], [(first, "已经在后台跑了"), (second, "任务跑完了")])
        self.assertTrue(turns[1].user_text.startswith("<task-notification>"))

    def test_ordinary_turns_keep_their_ids_and_order(self) -> None:
        w = self.writer
        w.user("一", timestamp="2030-01-02T08:00:00.000Z")
        first = w.answer("甲")
        w.user("二", timestamp="2030-01-02T08:01:00.000Z")
        w.user("二补充", timestamp="2030-01-02T08:02:00.000Z")
        second = w.answer("乙")
        w.user("三", timestamp="2030-01-02T08:03:00.000Z")
        third = w.answer("丙")
        self.assertEqual([(t.turn_id, t.user_text, t.extra) for t in read_transcript(self.path).turns],
                         [(first, "一", 0), (second, "二\n\n二补充", 1), (third, "三", 0)])


class ChainTurnsTests(unittest.TestCase):
    def _chain(self, records: list[dict]) -> list:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.jsonl"
            parent = None
            with path.open("w", encoding="utf-8") as handle:
                for number, record in enumerate(records):
                    record = {"uuid": f"u{number}", "parentUuid": parent, **record}
                    handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                    parent = record["uuid"]
            return chain_turns(path)

    @staticmethod
    def _user(text: str, **extra: object) -> dict:
        return {"type": "user", "message": {"role": "user", "content": text}, **extra}

    @staticmethod
    def _answer(text: str) -> dict:
        return {"type": "assistant", "message": {"role": "assistant", "stop_reason": "end_turn",
                                                 "content": [{"type": "text", "text": text}]}}

    def test_a_background_tasks_notification_continues_the_turn_that_started_it(self) -> None:
        notice = "<task-notification>\n<task-id>t1</task-id>\n<status>completed</status>\n</task-notification>"
        turns = self._chain([
            self._user("一"),
            self._answer("起了后台任务"),
            self._user(notice, origin={"kind": "task-notification"}, promptSource="system"),
            self._answer("跑完了"),
            self._user("二", origin={"kind": "human"}),
            self._answer("好"),
        ])
        self.assertEqual([(t.user_text, t.assistant_text, t.last, t.extra) for t in turns],
                         [("一", "跑完了", "u3", 0), ("二", "好", "u5", 0)])

    def test_an_origin_this_reader_does_not_know_still_opens_a_turn(self) -> None:
        turns = self._chain([
            self._user("一"), self._answer("好"),
            self._user("另一路来的话", origin={"kind": "some-later-kind"}), self._answer("收到"),
            self._user("三", origin="not-a-mapping"), self._answer("嗯"),
        ])
        self.assertEqual([t.user_text for t in turns], ["一", "另一路来的话", "三"])


class ClaudeReviewTurnTests(unittest.TestCase):

    def _write(self, records: list[dict]) -> Path:
        path = Path(self.tmp.name) / f"{uuid.uuid4()}.jsonl"
        parent = None
        with path.open("w", encoding="utf-8") as handle:
            for number, record in enumerate(records):
                record = {"uuid": f"u{number}", "parentUuid": parent, "entrypoint": "coding-wand",
                          "timestamp": "2026-12-22T01:00:00.000Z", **record}
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                parent = record["uuid"]
        return path

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    @staticmethod
    def _task(text: str, answer: str) -> list[dict]:
        return [{"type": "user", "message": {"role": "user", "content": text}},
                {"type": "assistant", "message": {"role": "assistant", "model": "claude-opus-5", "stop_reason": "end_turn",
                                                  "content": [{"type": "text", "text": answer}]}}]

    @staticmethod
    def _review(command: str, output: str) -> list[dict]:
        return [{"type": "user", "isMeta": True, "message": {"role": "user", "content":
                 "<local-command-caveat>The command below was run directly in Claude Code.</local-command-caveat>"}},
                {"type": "user", "message": {"role": "user", "content": command}},
                {"type": "system", "subtype": "local_command", "isMeta": False, "level": "info",
                 "content": f"<local-command-stdout>{output}</local-command-stdout>"}]

    def both(self, path: Path) -> tuple[list, list]:
        chain = [(t.user_text, t.assistant_text, t.extra) for t in chain_turns(path)]
        read = [(t.user_text, t.assistant_text, t.status) for t in read_transcript(path).turns]
        return chain, read

    def test_a_review_then_a_task_are_two_turns(self) -> None:
        path = self._write([*self._review("/code-review", "没有发现问题。"), *self._task("改一下标题", "改好了")])
        chain, read = self.both(path)
        self.assertEqual(chain, [("/code-review", "没有发现问题。", 0), ("改一下标题", "改好了", 0)])
        self.assertEqual(read, [("/code-review", "没有发现问题。", "completed"), ("改一下标题", "改好了", "completed")])

    def test_a_review_last_is_a_finished_turn(self) -> None:
        path = self._write([*self._task("先做这个", "做完了"), *self._review("/code-review base main", "- [P1] 少算一项")])
        chain, read = self.both(path)
        self.assertEqual(chain[-1], ("/code-review base main", "- [P1] 少算一项", 0))
        self.assertEqual(read[-1], ("/code-review base main", "- [P1] 少算一项", "completed"))

    def test_task_review_task_rewinding_one_cuts_after_the_review(self) -> None:
        path = self._write([*self._task("一", "好"), *self._review("/code-review", "审查完"), *self._task("三", "嗯")])
        turns = chain_turns(path)
        self.assertEqual([t.user_text for t in turns], ["一", "/code-review", "三"])
        self.assertEqual(turns[1].last, "u4")
        self.assertEqual(turns[2].prompt, "u5")

    def test_other_local_commands_are_read_as_before(self) -> None:
        ide = {"entrypoint": "claude-vscode"}
        path = self._write([{"type": "user", "message": {"role": "user", "content": "/context"}, **ide},
                            {"type": "system", "subtype": "local_command", "content": "<local-command-stdout>42k</local-command-stdout>", **ide},
                            *({**record, **ide} for record in self._task("接着", "好"))])
        chain, read = self.both(path)
        self.assertEqual(chain, [("/context", "好", 1)])
        self.assertEqual([r[0] for r in read], ["/context\n\n接着"])

    def test_a_command_the_bot_handed_over_ends_at_its_output(self) -> None:
        path = self._write([*self._task("先做这个", "做完了"), *self._review("/my-skill 看一下", "看过了，两处要改。"),
                            *self._task("接着", "好")])
        chain, read = self.both(path)
        self.assertEqual(chain, [("先做这个", "做完了", 0), ("/my-skill 看一下", "看过了，两处要改。", 0), ("接着", "好", 0)])
        self.assertEqual(read, [("先做这个", "做完了", "completed"), ("/my-skill 看一下", "看过了，两处要改。", "completed"),
                                ("接着", "好", "completed")])
        for opened in ("/srv/project/file.py 这个文件", "/compact"):
            path = self._write([*self._review(opened, "输出"), *self._task("接着", "好")])
            chain, read = self.both(path)
            self.assertEqual(chain, [(opened, "好", 1)], opened)
            self.assertEqual([r[0] for r in read], [opened + "\n\n接着"], opened)


class ClaudeCommandTurnTests(unittest.TestCase):

    setUp = ClaudeReviewTurnTests.setUp
    _write = ClaudeReviewTurnTests._write
    _task = staticmethod(ClaudeReviewTurnTests._task)
    _review = staticmethod(ClaudeReviewTurnTests._review)
    both = ClaudeReviewTurnTests.both
    CAVEAT = {"type": "user", "isMeta": True, "message": {"role": "user", "content":
              "<local-command-caveat>The command below was run directly in Claude Code.</local-command-caveat>"}}

    @staticmethod
    def _output(text: str) -> dict:
        return {"type": "system", "subtype": "local_command", "isMeta": False, "level": "info",
                "content": f"<local-command-stdout>{text}</local-command-stdout>"}

    @classmethod
    def _built_in(cls, name: str, args: str, output: str) -> list[dict]:
        return [cls.CAVEAT,
                {"type": "user", "message": {"role": "user", "content":
                 f"<command-name>/{name}</command-name>\n            <command-message>{name}</command-message>\n"
                 f"            <command-args>{args}</command-args>"}},
                cls._output(output)]

    @classmethod
    def _refusal(cls, line: str) -> list[dict]:
        return [{"type": "system", "subtype": "local_command", "isMeta": False, "level": "info", "content": line},
                cls._output(f"{line.split()[0]} isn't available in this environment.")]

    @staticmethod
    def _prompt_command(name: str, args: str, answer: str, *, tool: bool = True) -> list[dict]:
        return [{"type": "user", "message": {"role": "user", "content":
                 f"<command-message>{name}</command-message>\n<command-name>/{name}</command-name>"
                 + (f"\n<command-args>{args}</command-args>" if args else "")}},
                {"type": "user", "isMeta": True, "message": {"role": "user", "content": [{"type": "text", "text": "Tidy the named file.\n"}]}},
                *([{"type": "assistant", "message": {"role": "assistant", "model": "claude-opus-5", "stop_reason": "tool_use",
                                                     "content": [{"type": "tool_use", "id": "t1", "name": "Read", "input": {}}]}},
                   {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}}]
                  if tool else []),
                {"type": "assistant", "message": {"role": "assistant", "model": "claude-opus-5", "stop_reason": "end_turn",
                                                  "content": [{"type": "text", "text": answer}]}}]

    def test_a_built_in_the_cli_ran_is_a_turn_of_its_own(self) -> None:
        path = self._write([*self._task("一", "好"), *self._built_in("cost", "", "Total cost: $0.01"),
                            *self._built_in("context", "详细  一点", "42k of 200k"), *self._task("四", "嗯")])
        chain, read = self.both(path)
        self.assertEqual(chain, [("一", "好", 0), ("/cost", "Total cost: $0.01", 0),
                                 ("/context 详细  一点", "42k of 200k", 0), ("四", "嗯", 0)])
        self.assertEqual(read, [("一", "好", "completed"), ("/cost", "Total cost: $0.01", "completed"),
                                ("/context 详细  一点", "42k of 200k", "completed"), ("四", "嗯", "completed")])
        turns = chain_turns(path)
        self.assertEqual([(t.prompt, t.last) for t in turns], [("u0", "u2"), ("u3", "u5"), ("u6", "u7"), ("u8", "u9")])
        snapshot = read_transcript(path)
        self.assertEqual([t.turn_id for t in snapshot.turns], ["u1", "u4", "u7", "u9"])
        self.assertEqual({t.entrypoint for t in snapshot.turns}, {"coding-wand"})
        self.assertIsNone(snapshot.running)

    def test_a_refusal_is_a_turn_though_it_has_no_user_record(self) -> None:
        path = self._write([*self._task("一", "好"), *self._refusal("/memory"), *self._refusal("/resume 昨天那个"),
                            *self._task("四", "嗯")])
        chain, read = self.both(path)
        self.assertEqual(chain, [("一", "好", 0), ("/memory", "/memory isn't available in this environment.", 0),
                                 ("/resume 昨天那个", "/resume isn't available in this environment.", 0), ("四", "嗯", 0)])
        self.assertEqual([(r[0], r[2]) for r in read], [("一", "completed"), ("/memory", "completed"),
                                                        ("/resume 昨天那个", "completed"), ("四", "completed")])
        self.assertEqual(read[1][1], "/memory isn't available in this environment.")
        self.assertEqual([(t.prompt, t.last) for t in chain_turns(path)], [("u0", "u1"), ("u2", "u3"), ("u4", "u5"), ("u6", "u7")])

    def test_a_prompt_command_keeps_its_answer_and_the_turn_before_keeps_its_own(self) -> None:
        path = self._write([*self._task("一", "好"), *self._prompt_command("tidy", "README.md", "整理好了"),
                            *self._task("三", "嗯")])
        chain, read = self.both(path)
        self.assertEqual(chain, [("一", "好", 0), ("/tidy README.md", "整理好了", 0), ("三", "嗯", 0)])
        self.assertEqual(read, [("一", "好", "completed"), ("/tidy README.md", "整理好了", "completed"), ("三", "嗯", "completed")])
        turns = chain_turns(path)
        self.assertEqual([(t.prompt, t.last) for t in turns], [("u0", "u1"), ("u2", "u6"), ("u7", "u8")])
        self.assertEqual(read_transcript(path).turns[1].model, "claude-opus-5")
        path = self._write([*self._task("一", "好"), *self._prompt_command("tidy", "", "整理好了", tool=False)])
        chain, read = self.both(path)
        self.assertEqual((chain[-1], read[-1]), (("/tidy", "整理好了", 0), ("/tidy", "整理好了", "completed")))

    def test_only_the_first_meta_record_of_a_command_is_its_prompt(self) -> None:
        records = self._prompt_command("tidy", "", "整理好了")
        control = {"type": "user", "isMeta": True, "message": {"role": "user", "content": "Continue from where you left off."}}
        synthetic = {"type": "assistant", "message": {"role": "assistant", "model": "<synthetic>", "stop_reason": "end_turn",
                                                      "content": [{"type": "text", "text": "No response requested."}]}}
        path = self._write([*records[:4], control, synthetic, records[4]])
        self.assertEqual([(t.user_text, t.assistant_text, t.status) for t in read_transcript(path).turns],
                         [("/tidy", "整理好了", "completed")])
        path = self._write([records[0], records[2], records[3], control, synthetic])
        self.assertEqual([(t.user_text, t.assistant_text, t.status) for t in read_transcript(path).turns],
                         [("/tidy", "", "running")])
        summary = {"type": "user", "isCompactSummary": True, "isVisibleInTranscriptOnly": True,
                   "message": {"role": "user", "content": "This session is being continued from a previous conversation. …"}}
        direct = self._prompt_command("tidy", "", "整理好了", tool=False)
        path = self._write([direct[0], summary, *direct[1:]])
        self.assertEqual([(t.user_text, t.assistant_text, t.status) for t in read_transcript(path).turns],
                         [("/tidy", "整理好了", "completed")])
        path = self._write([self._task("一", "")[0], control, synthetic, self._task("x", "好")[1]])
        self.assertEqual([(t.user_text, t.assistant_text, t.status) for t in read_transcript(path).turns],
                         [("一", "好", "completed")])

    def test_the_same_records_from_another_client_are_read_as_before(self) -> None:
        for entrypoint in ("cli", "claude-vscode", "sdk-cli", None):
            there = {"entrypoint": entrypoint}
            records = [*self._task("一", "好"), *self._built_in("model", "opus", "Set model to opus"),
                       *self._refusal("/memory"), *self._prompt_command("tidy", "README.md", "整理好了"), *self._task("五", "嗯")]
            path = self._write([{**record, **there} for record in records])
            chain, read = self.both(path)
            self.assertEqual(chain, [("一", "整理好了", 0), ("五", "嗯", 0)], entrypoint)
            self.assertEqual(read, [("一", "好", "completed"), ("五", "嗯", "completed")], entrypoint)

    def test_the_bots_own_usage_and_compaction_are_no_turns(self) -> None:
        from coding_wand.claude_runner import COMPACT_PROMPT, LOCAL_RESUME_COMMAND
        from coding_wand.ingress import BOT_COMMANDS
        self.assertEqual((LOCAL_RESUME_COMMAND, COMPACT_PROMPT), ("/usage", "/compact"))
        self.assertLessEqual({LOCAL_RESUME_COMMAND[1:], COMPACT_PROMPT[1:]}, BOT_COMMANDS)
        path = self._write([*self._task("一", "好"), *self._built_in("usage", "", "Total cost: $0.01"),
                            *self._built_in("compact", "", "Compacted"), *self._built_in("compact", "只留结论", "Compacted"),
                            *self._refusal("/usage"), *self._task("三", "嗯")])
        chain, read = self.both(path)
        self.assertEqual(chain, [("一", "好", 0), ("三", "嗯", 0)])
        self.assertEqual(read, [("一", "好", "completed"), ("三", "嗯", "completed")])
        path = self._write([*self._built_in("usage-credits", "", "0 credits")])
        self.assertEqual(self.both(path)[0], [("/usage-credits", "0 credits", 0)])

    def test_a_commands_turn_takes_no_follow_up(self) -> None:
        command = self._built_in("frobnicate", "", "x")[1]
        path = self._write([command, *self._task("接着", "好"), command, command, *self._refusal("/memory")])
        chain, read = self.both(path)
        self.assertEqual(chain, [("/frobnicate", "", 0), ("接着", "好", 0), ("/frobnicate", "", 0), ("/frobnicate", "", 0),
                                 ("/memory", "/memory isn't available in this environment.", 0)])
        self.assertEqual(read, [("/frobnicate", "", "completed"), ("接着", "好", "completed"), ("/frobnicate", "", "completed"),
                                ("/frobnicate", "", "completed"), ("/memory", "/memory isn't available in this environment.", "completed")])
        records = self._prompt_command("tidy", "", "整理好了")
        for cut, status in ((1, "completed"), (2, "interrupted"), (3, "interrupted"), (4, "interrupted")):
            for after in (self._task("接着", "好"), [command, *self._task("接着", "好")]):
                path = self._write([*records[:cut], *after])
                turns = read_transcript(path).turns
                self.assertEqual((turns[0].user_text, turns[0].assistant_text, turns[0].status), ("/tidy", "", status), cut)
                self.assertEqual((turns[-1].user_text, turns[-1].status), ("接着", "completed"), cut)
                self.assertEqual([t.user_text for t in chain_turns(path)][0], "/tidy")
        path = self._write([*self._task("一", "好"), command])
        self.assertEqual([(t.user_text, t.status) for t in read_transcript(path).turns], [("一", "completed"), ("/frobnicate", "running")])
        records = self._prompt_command("tidy", "", "整理好了")
        notice = {"type": "user", "origin": {"kind": "task-notification"},
                  "message": {"role": "user", "content": "<task-notification><task-id>x1</task-id></task-notification>"}}
        path = self._write([*records[:4], notice, records[4]])
        self.assertEqual(self.both(path), ([("/tidy", "整理好了", 0)], [("/tidy", "整理好了", "completed")]))

    def test_inside_a_turn_a_typed_message_opened_such_records_are_read_as_before(self) -> None:
        tags = self._built_in("frobnicate", "", "x")[1]
        going = {"type": "assistant", "message": {"role": "assistant", "model": "claude-opus-5", "stop_reason": "tool_use",
                                                  "content": [{"type": "tool_use", "id": "t1", "name": "Read", "input": {}}]}}
        done = self._task("x", "做完了")[1]
        for inside in (tags, self._refusal("/memory")[0]):
            path = self._write([self._task("跑一下", "")[0], going, inside, done, *self._task("二", "好")])
            chain, read = self.both(path)
            self.assertEqual(chain, [("跑一下", "做完了", 0), ("二", "好", 0)])
            self.assertEqual(read, [("跑一下", "做完了", "completed"), ("二", "好", "completed")])
        path = self._write([self._task("/my-skill", "")[0], {"type": "system", "subtype": "local_command", "content": "/tmp 里放好了"}])
        self.assertEqual(self.both(path), ([("/my-skill", "/tmp 里放好了", 0)], [("/my-skill", "/tmp 里放好了", "completed")]))

    def test_what_is_no_command_line_opens_nothing(self) -> None:
        for record in (
                {"type": "user", "message": {"role": "user", "content": "<command-name>/srv/project/file.py</command-name>"}},
                {"type": "user", "message": {"role": "user", "content": "<command-name>tidy</command-name>"}},
                {"type": "user", "message": {"role": "user", "content": "<command-name>/tidy</command-name> 另外说一句"}},
                {"type": "user", "message": {"role": "user", "content": "<command-message>tidy</command-message>"}},
                {"type": "user", "origin": {"kind": "peer"},
                 "message": {"role": "user", "content": "<command-name>/tidy</command-name>"}},
                {"type": "system", "subtype": "local_command", "content": "/srv/project/file.py 看看"},
                {"type": "system", "subtype": "local_command", "content": "<local-command-stdout>/memory</local-command-stdout>"},
                {"type": "system", "subtype": "local_command", "content": "isn't available"},
                {"type": "system", "subtype": "local_command", "content": ""},
                {"type": "system", "subtype": "local_command", "content": None},
                {"type": "system", "subtype": "local_command"},
                {"type": "system", "subtype": "local_command", "content": ["/memory"]}):
            path = self._write([*self._task("一", "好"), record, *self._task("三", "嗯")])
            chain, read = self.both(path)
            self.assertEqual([c[1] for c in chain], ["好", "嗯"], record)
            self.assertEqual([r[1] for r in read], ["好", "嗯"], record)
        self.assertEqual(self.both(self._write([{"type": "user", "message": {"role": "user", "content":
                         "<command-name>/tidy</command-name> 另外说一句"}}]))[1], [("另外说一句", "", "running")])

    def test_a_record_of_a_chat_instance_reads_as_it_did(self) -> None:
        bot, ide, term = {"entrypoint": "coding-wand"}, {"entrypoint": "claude-vscode"}, {"entrypoint": "cli"}
        note = "\n\n（Bot 附注，不是用户写的：最后一条回复请逐项交代。）"
        records = [
            {**self._task("先做这个" + note, "做完了")[0], **bot}, {**self._task("x", "做完了")[1], **bot},
            *({**r, **bot} for r in self._review("/code-review base main", "- [P1] 少算一项")),
            *({**r, **bot} for r in self._built_in("usage", "", "Total cost: $0.01")),
            *({**r, **ide} for r in self._task("IDE 里问一句", "IDE 里答一句")),
            *({**r, **ide} for r in self._built_in("model", "opus", "Set model to opus")),
            *({**r, **term} for r in self._built_in("context", "", "42k of 200k")),
            {**self.CAVEAT, **ide},
            {"type": "user", "message": {"role": "user", "content": "<command-name>/compact</command-name>\n"
             "<command-message>compact</command-message>\n<command-args></command-args>"}, **ide},
            {"type": "user", "message": {"role": "user", "content": "<local-command-stdout>Compacted </local-command-stdout>"}, **ide},
            *({**r, **bot} for r in self._built_in("compact", "", "Compacted")),
            {**self._task("接着做" + note, "好")[0], **bot}, {**self._task("x", "好")[1], **bot},
        ]
        path = self._write(records)
        self.assertEqual([(t.turn_id, t.user_text, t.assistant_text, t.status, t.entrypoint, t.extra) for t in read_transcript(path).turns], [
            ("u1", "先做这个", "做完了", "completed", "coding-wand", 0),
            ("u4", "/code-review base main", "- [P1] 少算一项", "completed", "coding-wand", 0),
            ("u9", "IDE 里问一句", "IDE 里答一句", "completed", "claude-vscode", 0),
            ("u23", "接着做", "好", "completed", "coding-wand", 0)])
        self.assertEqual([(t.prompt, t.last, t.user_text, t.assistant_text, t.extra) for t in chain_turns(path)], [
            ("u0", "u2", "先做这个", "做完了", 0),
            ("u3", "u7", "/code-review base main", "- [P1] 少算一项", 0),
            ("u8", "u21", "IDE 里问一句", "IDE 里答一句", 0),
            ("u22", "u23", "接着做", "好", 0)])


class CodexRolloutTests(unittest.TestCase):
    def test_turns_reconstructed_from_rollout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sessions" / "2026" / "09" / "07" / "rollout-2026-09-07T00-00-00-01900001-0000-7000-8000-000000000013.jsonl"
            path.parent.mkdir(parents=True)
            def rec(kind, payload):
                return json.dumps({"timestamp": "2026-09-07T00:00:00Z", "type": kind, "payload": payload}, ensure_ascii=False)
            path.write_text("\n".join([
                rec("session_meta", {"id": "01900001-0000-7000-8000-000000000013", "cwd": "/srv/workspaces", "originator": "codex_vscode", "source": "vscode"}),
                rec("event_msg", {"type": "thread_settings_applied", "thread_settings": {"model": "gpt-5.6-sol", "reasoning_effort": "low"}}),
                rec("event_msg", {"type": "task_started", "turn_id": "t1"}),
                rec("event_msg", {"type": "user_message", "message": "你好！\n"}),
                rec("event_msg", {"type": "agent_message", "message": "想一想。", "phase": "commentary"}),
                rec("event_msg", {"type": "agent_message", "message": "你好！有什么可以帮你？", "phase": "final_answer"}),
                rec("event_msg", {"type": "task_complete", "turn_id": "t1", "last_agent_message": "你好！有什么可以帮你？"}),
                rec("compacted", {"message": ""}),
                rec("event_msg", {"type": "task_started", "turn_id": "t2"}),
                rec("event_msg", {"type": "user_message", "message": "再来"}),
                rec("event_msg", {"type": "turn_aborted", "turn_id": "t2"}),
                rec("event_msg", {"type": "task_started", "turn_id": "t3"}),
                rec("event_msg", {"type": "user_message", "message": "还在吗"}),
            ]) + "\n", encoding="utf-8")
            snap = read_codex_rollout(path, names={"01900001-0000-7000-8000-000000000013": "问候"})
            self.assertEqual((snap.session_id, snap.cwd, snap.title, snap.last_model, snap.last_effort),
                             ("01900001-0000-7000-8000-000000000013", "/srv/workspaces", "问候", "gpt-5.6-sol", "low"))
            self.assertEqual(snap.originator, "codex_vscode")
            self.assertEqual([(t.turn_id, t.status, t.entrypoint, t.user_text, t.assistant_text) for t in snap.turns], [
                ("t1", "completed", None, "你好！", "你好！有什么可以帮你？"),
                ("t2", "interrupted", None, "再来", ""),
                ("t3", "running", None, "还在吗", ""),
            ])
            self.assertEqual(snap.running.turn_id, "t3")
            self.assertFalse(snap.subthread)
            guardian = path.with_name("rollout-2026-09-07T00-00-01-01900002-0000-7000-8000-000000000012.jsonl")
            guardian.write_text(rec("session_meta", {"id": "01900002-0000-7000-8000-000000000012", "cwd": "/srv/workspaces",
                                                      "originator": "codex_vscode", "thread_source": "guardian_review",
                                                      "parent_thread_id": "01900001-0000-7000-8000-000000000013"}) + "\n")
            self.assertTrue(read_codex_rollout(guardian).subthread)

    def test_turns_reconstructed_from_0153_item_records(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rollout-2026-09-07T04-01-29-01900003-0000-7000-8000-000000000011.jsonl"
            def rec(kind, payload):
                return json.dumps({"timestamp": "2026-09-07T04:01:29Z", "type": kind, "payload": payload}, ensure_ascii=False)
            path.write_text("\n".join([
                rec("session_meta", {"id": "01900003-0000-7000-8000-000000000011", "cwd": "/srv/workspaces/scratch", "originator": "coding_wand", "source": "vscode"}),
                rec("event_msg", {"type": "task_started", "turn_id": "t1"}),
                rec("response_item", {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "<skills_instructions>…"}]}),
                rec("response_item", {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<recommended_plugins>…"}]}),
                rec("turn_context", {"turn_id": "t1", "model": "gpt-6-astra"}),
                rec("event_msg", {"type": "item_completed", "turn_id": "t1", "item": {"type": "UserMessage", "content": [{"type": "text", "text": "这张图片主要是什么颜色？"}]}}),
                rec("response_item", {"type": "message", "role": "assistant", "phase": "final_answer", "content": [{"type": "output_text", "text": "红色"}]}),
                rec("event_msg", {"type": "task_complete", "turn_id": "t1", "last_agent_message": "红色"}),
                rec("event_msg", {"type": "task_started", "turn_id": "t2"}),
                rec("event_msg", {"type": "item_completed", "turn_id": "t2", "item": {"type": "UserMessage", "content": [{"type": "text", "text": "运行 sleep 120"}]}}),
                rec("event_msg", {"type": "item_completed", "turn_id": "t2", "item": {"type": "AgentMessage", "content": [{"type": "text", "text": "我会运行 sleep 120。"}]}}),
                rec("event_msg", {"type": "turn_aborted", "turn_id": "t2", "reason": "interrupted"}),
            ]) + "\n", encoding="utf-8")
            snap = read_codex_rollout(path)
            self.assertEqual(snap.last_model, "gpt-6-astra")
            self.assertEqual([(t.turn_id, t.status, t.user_text, t.assistant_text) for t in snap.turns], [
                ("t1", "completed", "这张图片主要是什么颜色？", "红色"),
                ("t2", "interrupted", "运行 sleep 120", "我会运行 sleep 120。"),
            ])
            self.assertIsNone(snap.running)

    def test_the_samples_read_as_recorded(self) -> None:
        samples = Path(__file__).resolve().parent.parent / "samples"
        shape = read_codex_rollout(samples / "codex-0153-rollout-shape.jsonl")
        self.assertEqual((shape.session_id, shape.cwd, shape.originator, shape.subthread, shape.last_model),
                         ("01900004-0000-7000-8000-000000000001", "/srv/workspace", "coding_wand", False, "gpt-6-astra"))
        self.assertEqual([(t.turn_id, t.status, t.user_text, t.assistant_text) for t in shape.turns], [
            ("01900005-0000-7000-8000-00000000000a", "completed", "<用户问题占位>", "<最终回答占位>"),
            ("01900005-0000-7000-8000-00000000000b", "interrupted", "<第二个问题占位>", ""),
        ])
        self.assertEqual(shape.compactions, ())
        meta = read_codex_rollout(samples / "codex-0153-subagent-meta.jsonl")
        self.assertEqual((meta.session_id, meta.originator, meta.subthread), ("01900007-0000-7000-8000-000000000003", "codex_vscode", True))

    def test_a_rollout_without_session_meta_takes_its_id_from_the_file_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rollout-2026-10-18T13-37-24-01900009-0000-7000-8000-000000000014.jsonl"
            path.write_text(json.dumps({"timestamp": "2026-10-18T13:37:24Z", "type": "event_msg",
                                        "payload": {"type": "task_started", "turn_id": "t1"}}) + "\n")
            self.assertEqual(read_codex_rollout(path).session_id, "01900009-0000-7000-8000-000000000014")

    def test_mid_turn_question_does_not_split_the_turn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rollout-2026-10-18T13-28-44-01900008-0000-7000-8000-000000000015.jsonl"
            def rec(kind, payload):
                return json.dumps({"timestamp": "2026-10-18T13:51:17Z", "type": kind, "payload": payload}, ensure_ascii=False)
            def agent(turn, text, **fields):
                return rec("event_msg", {"type": "item_completed", "turn_id": turn,
                                         "item": {"type": "AgentMessage", "content": [{"type": "Text", "text": text}], **fields}})
            def user(turn, text):
                return rec("event_msg", {"type": "item_completed", "turn_id": turn,
                                         "item": {"type": "UserMessage", "content": [{"type": "text", "text": text}]}})
            path.write_text("\n".join([
                rec("session_meta", {"id": "01900008-0000-7000-8000-000000000015", "cwd": "/srv/workspaces", "originator": "coding_wand"}),
                rec("event_msg", {"type": "task_started", "turn_id": "t1"}),
                user("t1", "表格做好了"),
                agent("t1", "我先核对表格的列名。", phase="commentary"),
                agent("t1", "标题要改吗？", phase="final_answer", delivery="async", questions=[{"title": "标题要改吗？", "options": None}]),
                user("t1", "顺便把说明也改了"),
                agent("t1", "好，我来改。", phase="commentary"),
                agent("t1", "都改好了。", phase="final_answer"),
                rec("event_msg", {"type": "task_complete", "turn_id": "t1", "last_agent_message": "都改好了。"}),
                rec("event_msg", {"type": "task_started", "turn_id": "t2"}),
                user("t2", "再画一张图"),
                agent("t2", "用哪个方案？", phase="final_answer", delivery="async", questions=[{"title": "用哪个方案？", "options": None}]),
                user("t2", "第二个"),
                agent("t2", "画好了。"),
                rec("event_msg", {"type": "task_complete", "turn_id": "t2", "last_agent_message": "画好了。"}),
                rec("event_msg", {"type": "task_started", "turn_id": "t3"}),
                user("t3", "这个方案行吗"),
                agent("t3", "可以先推进。", phase="final_answer"),
                user("t3", "需求变了"),
                agent("t3", "那就换个方案。", phase="final_answer"),
                rec("event_msg", {"type": "task_complete", "turn_id": "t3", "last_agent_message": "那就换个方案。"}),
            ]) + "\n", encoding="utf-8")
            snap = read_codex_rollout(path)
            self.assertEqual([(t.turn_id, t.status, t.user_text, t.assistant_text, t.extra) for t in snap.turns], [
                ("t1", "completed", "表格做好了\n\n顺便把说明也改了", "都改好了。", 1),
                ("t2", "completed", "再画一张图\n\n第二个", "画好了。", 1),
                ("t3", "completed", "这个方案行吗\n\n需求变了", "那就换个方案。", 1),
            ])


SAMPLES = Path(__file__).resolve().parent.parent / "samples"


def agy_step(index: int, kind: str, content: str | None = None, *, source: str | None = None,
             status: str = "DONE", tool_calls: list | None = None) -> str:
    step: dict = {
        "step_index": index,
        "source": source or {"USER_INPUT": "USER_EXPLICIT", "SYSTEM_MESSAGE": "SYSTEM", "CHECKPOINT": "SYSTEM"}.get(kind, "MODEL"),
        "type": kind, "status": status, "created_at": f"2026-10-23T06:{index:02d}:00Z",
    }
    if content is not None:
        step["content"] = content
    if kind == "PLANNER_RESPONSE":
        step.update(input_tokens=100, cache_read_tokens=0, output_tokens=5)
    if tool_calls:
        step["tool_calls"] = tool_calls
    return json.dumps(step, ensure_ascii=False)


def agy_user(index: int, text: str) -> str:
    return agy_step(index, "USER_INPUT", f"<USER_REQUEST>\n{text}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nThe current local time is: 2026-10-23T06:{index:02d}:00+00:00.\n</ADDITIONAL_METADATA>")


class CodexForkRolloutTests(unittest.TestCase):

    PARENT = "01900021-0000-7000-8000-000000000001"
    FORK = "01900021-0000-7000-8000-000000000002"
    SECOND = "01900021-0000-7000-8000-000000000003"

    def write(self, home: Path, thread: str, records: list[tuple[str, dict]], first: int = 0, ordinals: bool = True) -> Path:
        path = home / "sessions" / "2026" / "12" / "23" / f"rollout-2026-12-23T00-00-00-{thread}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = []
        for index, (kind, payload) in enumerate(records):
            entry = {"timestamp": "2026-12-23T00:00:00Z", "type": kind, "payload": payload}
            if ordinals:
                entry["ordinal"] = first + index
            lines.append(json.dumps(entry, ensure_ascii=False))
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def turn(self, number: int, question: str, answer: str) -> list[tuple[str, dict]]:
        return [
            ("event_msg", {"type": "task_started", "turn_id": f"t{number}"}),
            ("turn_context", {"turn_id": f"t{number}", "model": "gpt-6-luna"}),
            ("event_msg", {"type": "item_completed", "turn_id": f"t{number}",
                           "item": {"type": "UserMessage", "content": [{"type": "text", "text": question}]}}),
            ("event_msg", {"type": "task_complete", "turn_id": f"t{number}", "last_agent_message": answer}),
        ]

    def meta(self, thread: str, base: tuple[str, int, int] | None = None) -> tuple[str, dict]:
        payload = {"id": thread, "session_id": thread, "cwd": "/srv/workspaces/orchard", "originator": "coding_wand",
                   "source": "vscode", "history_mode": "paginated"}
        if base is not None:
            payload.update({"forked_from_id": base[0], "forked_from_ordinal_exclusive": base[1],
                            "history_base": {"thread_id": base[0], "end_ordinal_exclusive": base[1], "end_byte_offset": base[2]}})
        return ("session_meta", payload)

    def parent(self, home: Path, **how) -> Path:
        return self.write(home, self.PARENT, [self.meta(self.PARENT), *self.turn(1, "第一问", "第一答"),
                                              *self.turn(2, "第二问", "第二答"), *self.turn(3, "第三问", "第三答")], **how)

    def said(self, path: Path) -> list[tuple[str, str, str]]:
        return [(t.turn_id, t.user_text, t.assistant_text) for t in read_codex_rollout(path).turns]

    def test_a_fork_is_read_with_the_turns_it_was_forked_with(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            parent = self.parent(home)
            fork = self.write(home, self.FORK, [self.meta(self.FORK, (self.PARENT, 9, 0)),
                                                *self.turn(7, "分叉后的一问", "分叉后的一答")], first=9)
            snap = read_codex_rollout(fork)
            self.assertEqual((snap.session_id, snap.cwd, snap.originator), (self.FORK, "/srv/workspaces/orchard", "coding_wand"))
            self.assertEqual(self.said(fork), [("t1", "第一问", "第一答"), ("t2", "第二问", "第二答"),
                                               ("t7", "分叉后的一问", "分叉后的一答")])
            self.assertEqual(len(read_codex_rollout(parent).turns), 3)

    def test_a_fork_of_a_fork_and_nothing_the_first_fork_did_later(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.parent(home)
            first = [self.meta(self.FORK, (self.PARENT, 9, 0)),
                     ("event_msg", {"type": "thread_settings_applied", "thread_settings": {"model": "gpt-6-luna"}}),
                     *self.turn(7, "第一个分叉自己的一问", "第一个分叉自己的一答")]
            self.write(home, self.FORK, first, first=9)
            second = self.write(home, self.SECOND, [self.meta(self.SECOND, (self.FORK, 11, 0)),
                                                    *self.turn(8, "第二个分叉的一问", "第二个分叉的一答")], first=11)
            self.assertEqual(self.said(second), [("t1", "第一问", "第一答"), ("t2", "第二问", "第二答"),
                                                 ("t8", "第二个分叉的一问", "第二个分叉的一答")])

    def test_a_second_cut_that_goes_back_past_the_first(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.parent(home)
            self.write(home, self.FORK, [self.meta(self.FORK, (self.PARENT, 9, 0)), *self.turn(7, "分叉自己的", "好")], first=9)
            kind, payload = self.meta(self.SECOND, (self.PARENT, 5, 0))
            payload["forked_from_id"] = self.FORK
            second = self.write(home, self.SECOND, [(kind, payload), *self.turn(8, "再往后", "好")], first=5)
            self.assertEqual(self.said(second), [("t1", "第一问", "第一答"), ("t8", "再往后", "好")])
            through = self.write(home, self.SECOND, [self.meta(self.SECOND, (self.FORK, 5, 0)), *self.turn(8, "再往后", "好")], first=5)
            self.assertEqual(self.said(through), [("t1", "第一问", "第一答"), ("t8", "再往后", "好")])

    def test_a_parent_without_ordinals_is_cut_by_the_byte_offset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            parent = self.parent(home, ordinals=False)
            lines = parent.read_bytes().splitlines(keepends=True)
            offset = sum(len(line) for line in lines[:5])
            fork = self.write(home, self.FORK, [self.meta(self.FORK, (self.PARENT, 5, offset)),
                                                *self.turn(7, "之后", "好")], first=5)
            self.assertEqual(self.said(fork), [("t1", "第一问", "第一答"), ("t7", "之后", "好")])

    def test_a_fork_whose_parent_is_gone_or_names_itself_is_read_as_the_one_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            gone = self.write(home, self.FORK, [self.meta(self.FORK, (self.PARENT, 9, 0)), *self.turn(7, "之后", "好")], first=9)
            self.assertEqual(self.said(gone), [("t7", "之后", "好")])
            loop = self.write(home, self.SECOND, [self.meta(self.SECOND, (self.SECOND, 9, 0)), *self.turn(8, "自己", "好")], first=9)
            self.assertEqual(self.said(loop), [("t8", "自己", "好")])
            self.write(home, self.PARENT, [self.meta(self.PARENT, (self.FORK, 99, 0)), *self.turn(1, "甲", "乙")])
            self.assertEqual([turn[0] for turn in self.said(gone)], ["t1", "t7"])

    def test_a_compaction_before_the_fork_is_the_forks_own_in_the_ledgers_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.write(home, self.PARENT, [self.meta(self.PARENT), *self.turn(1, "第一问", "第一答"),
                                           ("event_msg", {"type": "item_completed", "turn_id": "c1",
                                                          "item": {"type": "ContextCompaction", "id": "item-5"}})])
            fork = self.write(home, self.FORK, [self.meta(self.FORK, (self.PARENT, 6, 0))], first=6)
            self.assertEqual([item.uuid for item in read_codex_rollout(fork).compactions], [f"{self.FORK}:item-5"])


class CodexReviewRolloutTests(unittest.TestCase):
    def test_a_review_is_one_turn_that_starts_at_its_reviewers_turn(self) -> None:
        rows = [
            {"type": "session_meta", "payload": {"id": "t1", "cwd": "/w"}},
            {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "A", "root_turn_id": "A"}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": "改一下"}},
            {"type": "event_msg", "payload": {"type": "agent_message", "message": "好", "phase": "final_answer"}},
            {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "A", "last_agent_message": "好"}},
            {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "I", "root_turn_id": "R"}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": "Review the current code changes."}},
            {"type": "event_msg", "payload": {"type": "agent_message", "message": "没有问题。"}},
            {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "R", "last_agent_message": "没有问题。"}},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rollout-2026-12-22T00-00-00-t1.jsonl"
            path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            turns = read_codex_rollout(path).turns
        self.assertEqual([(t.turn_id, t.start_id, t.status) for t in turns], [("A", None, "completed"), ("R", "I", "completed")])
        self.assertEqual(turns[1].assistant_text, "没有问题。")


class AgyTranscriptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name)

    def write(self, conversation_id: str, lines: list[str]) -> Path:
        path = self.home / "brain" / conversation_id / ".system_generated" / "logs" / "transcript_full.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def test_the_samples_read_as_recorded(self) -> None:
        shape = read_agy_transcript(SAMPLES / "agy-146-transcript-shape.jsonl")
        self.assertEqual(len(shape.turns), 1)
        turn = shape.turns[0]
        self.assertTrue(turn.user_text.startswith("Create the file inside.txt in the workspace containing the word pelican"))
        self.assertNotIn("<USER_REQUEST>", turn.user_text)
        self.assertNotIn("ADDITIONAL_METADATA", turn.user_text)
        self.assertEqual((turn.assistant_text, turn.status, turn.turn_id), ("done", "completed", "step-0"))
        self.assertEqual(shape.title, turn.user_text[:80])
        self.assertEqual(shape.cwd, "")
        self.assertIsNone(shape.last_model)
        self.assertIsNone(turn.entrypoint)

        compacted = read_agy_transcript(SAMPLES / "agy-146-transcript-compaction.jsonl")
        self.assertEqual([t.user_text[:12] for t in compacted.turns], ["Reply with e", "What did I a", "After the co"])
        self.assertEqual([t.assistant_text for t in compacted.turns], ["pong", 'You asked for "pong".', "pong"])
        self.assertEqual([t.turn_id for t in compacted.turns], ["step-0", "step-2", "step-11"])
        self.assertEqual(len(compacted.compactions), 1)
        boundary = compacted.compactions[0]
        self.assertEqual((boundary.uuid, boundary.trigger, boundary.at), ("agy-146-transcript-compaction:step-7", "manual", "2026-10-23T06:20:15Z"))
        self.assertIsNone(boundary.post_tokens)

    def test_the_session_id_is_the_brain_directory_and_snapshot_of_dispatches(self) -> None:
        cid = "0a1b2c3d-1111-4222-8333-444455556666"
        path = self.write(cid, [agy_user(0, "你好"), agy_step(1, "PLANNER_RESPONSE", "你好！")])
        snapshot = snapshot_of(path, "antigravity")
        self.assertEqual(snapshot.session_id, cid)
        self.assertEqual([(t.user_text, t.assistant_text, t.status) for t in snapshot.turns], [("你好", "你好！", "completed")])
        self.assertEqual(snapshot.title, "你好")

    def test_open_turn_states(self) -> None:
        cid = "0a1b2c3d-7777-4888-8999-aaaabbbbcccc"
        path = self.write(cid, [agy_user(0, "跑一下"), agy_step(1, "SYSTEM_MESSAGE", "notice")])
        self.assertEqual(read_agy_transcript(path).running.user_text, "跑一下")
        path = self.write(cid, [agy_user(0, "跑一下"), agy_step(1, "PLANNER_RESPONSE", "先看看", status="ACTIVE")])
        self.assertIsNotNone(read_agy_transcript(path).running)
        pending = [agy_user(0, "跑一下"), agy_step(1, "PLANNER_RESPONSE", tool_calls=[{"name": "run_command", "args": {"CommandLine": "ls"}}])]
        snapshot = read_agy_transcript(self.write(cid, pending))
        self.assertIsNotNone(snapshot.running)
        self.assertEqual((snapshot.turns[0].status, snapshot.turns[0].assistant_text, snapshot.turns[0].turn_id), ("running", "", "step-0"))
        snapshot = read_agy_transcript(self.write(cid, pending + [agy_step(2, "GENERIC", "Created At: … Completed At: …\nout")]))
        self.assertEqual((snapshot.turns[0].status, snapshot.turns[0].turn_id), ("running", "step-0"))
        snapshot = read_agy_transcript(self.write(cid, pending + [agy_step(2, "GENERIC", "out"), agy_step(3, "PLANNER_RESPONSE", "好了")]))
        self.assertIsNone(snapshot.running)
        self.assertEqual((snapshot.turns[0].status, snapshot.turns[0].assistant_text, snapshot.turns[0].turn_id), ("completed", "好了", "step-0"))
        snapshot = read_agy_transcript(self.write(cid, pending + [agy_step(2, "GENERIC", "denied", status="ERROR"), agy_step(3, "PLANNER_RESPONSE", "被拒了")]))
        self.assertEqual((snapshot.turns[0].status, snapshot.turns[0].assistant_text), ("completed", "被拒了"))
        path = self.write(cid, [agy_user(0, "第一问"), agy_user(1, "第二问"), agy_step(2, "PLANNER_RESPONSE", "答二")])
        snapshot = read_agy_transcript(path)
        self.assertEqual([(t.user_text, t.status) for t in snapshot.turns], [("第一问", "interrupted"), ("第二问", "completed")])
        path = self.write(cid, pending + [agy_user(2, "换个问题"), agy_step(3, "PLANNER_RESPONSE", "好的")])
        self.assertEqual([(t.turn_id, t.status, t.assistant_text) for t in read_agy_transcript(path).turns],
                         [("step-0", "completed", ""), ("step-2", "completed", "好的")])
        path = self.write(cid, [
            agy_user(0, "写文件"),
            agy_step(1, "PLANNER_RESPONSE", "我来写。", tool_calls=[{"name": "write_to_file", "args": {"Path": "/work/a.txt"}}]),
            agy_step(2, "GENERIC", "Created file."),
            agy_step(3, "PLANNER_RESPONSE", "写好了。"),
        ])
        turn = read_agy_transcript(path).turns[0]
        self.assertEqual((turn.assistant_text, turn.turn_id, turn.status), ("写好了。", "step-0", "completed"))
        path = self.write(cid, ["not json", agy_user(0, "/compact"), agy_step(1, "CHECKPOINT", "# Resuming from a compaction\n...")])
        snapshot = read_agy_transcript(path)
        self.assertEqual(snapshot.turns, ())
        self.assertEqual(snapshot.title, cid)
        self.assertEqual(snapshot.compactions[0].trigger, "manual")
        path = self.write(cid, [agy_user(0, "长活"), agy_step(1, "CHECKPOINT", "# Resuming from a compaction\n..."), agy_step(2, "PLANNER_RESPONSE", "接着干")])
        self.assertEqual(read_agy_transcript(path).compactions[0].trigger, "auto")

    def test_the_bots_reminder_is_no_turn_boundary(self) -> None:
        from coding_wand.executor import unanswered_note
        cid = "0a1b2c3d-1212-4333-8444-555566667777"
        tool = [{"name": "run_command", "args": {"CommandLine": "ls"}}]
        for language in ("zh", "en"):
            with self.subTest(language=language):
                path = self.write(cid, [
                    agy_user(0, "跑测试"),
                    agy_step(1, "PLANNER_RESPONSE", "先跑。", tool_calls=tool),
                    agy_step(2, "GENERIC", "ok"),
                    agy_user(3, unanswered_note(language)),
                    agy_step(4, "PLANNER_RESPONSE", "答：在跑测试。", tool_calls=tool),
                    agy_step(5, "GENERIC", "ok"),
                    agy_step(6, "PLANNER_RESPONSE", "测试都过了。"),
                ])
                self.assertEqual([(t.turn_id, t.user_text, t.assistant_text, t.status) for t in read_agy_transcript(path).turns],
                                 [("step-0", "跑测试", "测试都过了。", "completed")])
        path = self.write(cid, [agy_user(0, "第一问"), agy_step(1, "PLANNER_RESPONSE", "答一"),
                                agy_user(2, "/compact"), agy_step(3, "PLANNER_RESPONSE", "压缩好了")])
        self.assertEqual([(t.user_text, t.assistant_text) for t in read_agy_transcript(path).turns], [("第一问", "答一")])

    def test_a_request_that_begins_with_a_slash_is_a_turn_unless_the_cli_carried_it_out_itself(self) -> None:
        cid = "0a1b2c3d-2424-4333-8444-555566667777"
        tool = [{"name": "view_file", "args": {"AbsolutePath": "/srv/proj/file.py"}}]
        path = self.write(cid, [
            agy_user(0, "先问一句"), agy_step(1, "PLANNER_RESPONSE", "答一"),
            agy_user(2, "/srv/proj/file.py 第 3 行看看"),
            agy_step(3, "PLANNER_RESPONSE", "我看看。", tool_calls=tool), agy_step(4, "GENERIC", "line 3"),
            agy_step(5, "PLANNER_RESPONSE", "第 3 行是 import。"),
            agy_user(6, "/plan 先想清楚"), agy_step(7, "PLANNER_RESPONSE", "计划：一步。"),
            agy_user(8, "/clear"), agy_step(9, "PLANNER_RESPONSE", "Cleared."),
            agy_user(10, "/usage"),
            agy_user(11, "/notes.md"), agy_step(12, "PLANNER_RESPONSE", "没有这个文件。"),
            agy_user(13, "最后一问"), agy_step(14, "PLANNER_RESPONSE", "答完"),
        ])
        self.assertEqual([(t.turn_id, t.user_text, t.assistant_text, t.status) for t in read_agy_transcript(path).turns], [
            ("step-0", "先问一句", "答一", "completed"),
            ("step-2", "/srv/proj/file.py 第 3 行看看", "第 3 行是 import。", "completed"),
            ("step-6", "/plan 先想清楚", "计划：一步。", "completed"),
            ("step-8", "/clear", "Cleared.", "completed"),
            ("step-11", "/notes.md", "没有这个文件。", "completed"),
            ("step-13", "最后一问", "答完", "completed"),
        ])
        for last, running in (([agy_user(2, "/model")], None),
                              ([agy_user(2, "/plan 再想想"), agy_step(3, "PLANNER_RESPONSE", "看一眼。", tool_calls=tool)], "/plan 再想想"),
                              ([agy_user(2, "/srv/proj/file.py 呢")], "/srv/proj/file.py 呢")):
            snapshot = read_agy_transcript(self.write(cid, [agy_user(0, "先问一句"), agy_step(1, "PLANNER_RESPONSE", "答一")] + last))
            self.assertEqual(snapshot.running.user_text if snapshot.running else None, running, last)
            self.assertEqual(snapshot.turns[0].status, "completed")
        path = self.write(cid, [agy_user(0, "/srv/proj/a.py 看"), agy_user(1, "/usage"), agy_user(2, "算了"), agy_step(3, "PLANNER_RESPONSE", "好")])
        self.assertEqual([(t.user_text, t.status) for t in read_agy_transcript(path).turns],
                         [("/srv/proj/a.py 看", "interrupted"), ("算了", "completed")])
        for request in ("/compact", "/Compact", "/compact 只留结论"):
            path = self.write(cid, [agy_user(0, request), agy_step(1, "PLANNER_RESPONSE", "压缩好了"),
                                    agy_step(2, "CHECKPOINT", "# Resuming from a compaction\n...")])
            snapshot = read_agy_transcript(path)
            self.assertEqual((snapshot.turns, [c.trigger for c in snapshot.compactions]), ((), ["manual"]), request)

    def test_own_turns_are_known_by_their_text_including_follow_ups(self) -> None:
        from coding_wand.native_sync import NativeTurn
        turn = lambda text: NativeTurn("step-1", text, "ok", "completed", None, None)
        self.assertTrue(agy_turn_is_own(turn("修 bug"), ["修 bug", "继续"]))
        self.assertTrue(agy_turn_is_own(turn("继续"), ["修 bug", "继续"]))
        self.assertTrue(agy_turn_is_own(turn("修 bug\n\n用户随消息发来的附件：\n- /tmp/a.png"), ["修 bug"]))
        self.assertFalse(agy_turn_is_own(turn("修 bug 然后跑测试"), ["修 bug"]))
        self.assertFalse(agy_turn_is_own(turn("别的"), []))


class NativeSyncerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        self.projects = root / "projects"
        self.state = StateStore(root / "state.sqlite3")
        self.state.initialize()
        self.api = FakeApi()
        self.transport = ServerTransport(self.api, sleep=lambda _: None)
        self.syncer = NativeSyncer(state=self.state, transport=self.transport, projects_dir=self.projects)
        self.cli_id = str(uuid.uuid4())
        self.writer = TranscriptWriter(self.projects / "-srv-workspaces" / f"{self.cli_id}.jsonl")
        self.session = self.state.create_session(
            owner_user_id=8, stream_id=4, topic="Task one", created_by_message_id=1,
            backend="claude", cwd="/srv/workspaces", cli_session_id=self.cli_id,
        )

    def test_first_sync_records_tip_then_mirrors_only_ide_turns(self) -> None:
        self.writer.user("Bot 问", entrypoint="coding-wand")
        self.writer.answer("Bot 答", entrypoint="coding-wand")
        self.writer.user("旧的 IDE 问题")
        old = self.writer.answer("旧的 IDE 回答")

        self.assertEqual(self.syncer.sync_once(), 0)
        self.assertEqual(self.api.calls_to("send_message"), [])
        session = self.state.get_session(self.session["id"])
        self.assertEqual(session["sync_cursor"], old)
        self.assertIsNotNone(session["sync_marker"])

        self.assertEqual(self.syncer.sync_once(), 0)

        self.writer.user("VS Code 里新问的")
        self.writer.tool_round()
        new = self.writer.answer("VS Code 里的新回答", model="claude-opus-5[1m]")
        self.writer.user("Bot 又问", entrypoint="coding-wand")
        bot = self.writer.answer("Bot 又答", entrypoint="coding-wand")

        self.assertEqual(self.syncer.sync_once(), 1)
        sent = self.api.calls_to("send_message")
        self.assertEqual(len(sent), 1)
        self.assertEqual((sent[0]["to"], sent[0]["topic"]), (4, "Task one"))
        self.assertIn("**VS Code 侧 · 你**\nVS Code 里新问的", sent[0]["content"])
        self.assertIn("**VS Code 侧 · Claude Code**\nVS Code 里的新回答", sent[0]["content"])
        self.assertIn("*模型 claude-opus-5[1m]*", sent[0]["content"])
        session = self.state.get_session(self.session["id"])
        self.assertEqual(session["sync_cursor"], bot)
        self.assertEqual(session["last_model"], "claude-opus-5[1m]")

    def test_a_commands_turn_is_the_bots_own_and_another_clients_command_is_no_turn(self) -> None:
        def command(name: str, output: str, entrypoint: str) -> str:
            self.writer._write({"type": "user", "isSidechain": False, "entrypoint": entrypoint, "cwd": self.writer.cwd, "message": {
                "role": "user", "content": f"<command-name>/{name}</command-name>\n<command-message>{name}</command-message>\n<command-args></command-args>"}})
            return self.writer._write({"type": "system", "subtype": "local_command", "entrypoint": entrypoint, "cwd": self.writer.cwd,
                                       "content": f"<local-command-stdout>{output}</local-command-stdout>"})

        self.writer.user("Bot 问", entrypoint="coding-wand")
        first = self.writer.answer("Bot 答", entrypoint="coding-wand")
        self.assertEqual(self.syncer.sync_once(), 0)
        self.assertEqual(self.state.get_session(self.session["id"])["sync_cursor"], first)
        ours = command("cost", "Total cost: $0.01", "coding-wand")
        self.assertEqual(self.syncer.sync_once(), 0)
        self.assertEqual(self.api.calls_to("send_message"), [])
        self.assertEqual(self.state.get_session(self.session["id"])["sync_cursor"], ours)
        command("model", "Set model to opus", "claude-vscode")
        command("context", "42k of 200k", "cli")
        self.assertEqual(self.syncer.sync_once(), 0)
        self.assertEqual(self.state.get_session(self.session["id"])["sync_cursor"], ours)
        self.writer.user("VS Code 里新问的")
        theirs = self.writer.answer("VS Code 里的新回答")
        self.assertEqual(self.syncer.sync_once(), 1)
        (sent,) = self.api.calls_to("send_message")
        self.assertIn("**VS Code 侧 · 你**\nVS Code 里新问的", sent["content"])
        self.assertNotIn("/model", sent["content"])
        self.assertEqual(self.state.get_session(self.session["id"])["sync_cursor"], theirs)

    def test_a_compaction_with_instructions_goes_into_the_ledger_as_manual(self) -> None:
        self.writer.user("Bot 问", entrypoint="coding-wand")
        self.writer.answer("Bot 答", entrypoint="coding-wand")
        self.writer._write({"type": "user", "isSidechain": False, "entrypoint": "coding-wand", "cwd": self.writer.cwd, "message": {
            "role": "user", "content": "<command-name>/compact</command-name>\n<command-message>compact</command-message>\n"
                                       "<command-args>只留结论和没做完的事</command-args>"}})
        self.writer.compact_summary(trigger="manual")
        self.writer._write({"type": "system", "subtype": "local_command", "entrypoint": "coding-wand", "cwd": self.writer.cwd,
                            "content": "<local-command-stdout>Compacted</local-command-stdout>"})
        self.assertEqual(self.syncer.sync_once(), 0)
        counts = self.state.compaction_counts(self.session["id"])
        self.assertEqual({key: value for key, value in counts.items() if key != "last_at"}, {"manual": 1})
        self.assertEqual([t.user_text for t in read_transcript(self.writer.path).turns], ["Bot 问"])
        for request, trigger in (("/compact", "manual"), ("/compact 只留结论和没做完的事", "manual"), ("长活", "auto")):
            path = Path(self.temporary.name) / "brain" / str(uuid.uuid4()) / ".system_generated" / "logs" / "transcript_full.jsonl"
            path.parent.mkdir(parents=True)
            path.write_text("\n".join([agy_user(0, request), agy_step(1, "CHECKPOINT", "# Resuming from a compaction\n...")]) + "\n",
                            encoding="utf-8")
            self.assertEqual([c.trigger for c in read_agy_transcript(path).compactions], [trigger], request)

    def test_running_ide_turn_is_not_mirrored_until_it_completes(self) -> None:
        self.syncer.sync_once()
        self.writer.user("正在问")
        self.assertEqual(self.syncer.sync_once(), 0)
        self.writer.answer("答完了")
        self.assertEqual(self.syncer.sync_once(), 1)

    def test_send_failure_keeps_cursor_and_retries(self) -> None:
        self.syncer.sync_once()
        self.writer.user("问")
        done = self.writer.answer("答")
        self.api.queue("send_message", {"result": "http-error", "msg": "Unexpected error from the server", "status_code": 502})
        self.assertEqual(self.syncer.sync_once(), 0)
        self.assertEqual(self.state.get_session(self.session["id"])["sync_cursor"], "")
        self.syncer._failures.clear()
        self.assertEqual(self.syncer.sync_once(), 1)
        self.assertEqual(self.state.get_session(self.session["id"])["sync_cursor"], done)

    def test_a_refused_turn_goes_up_as_a_file_and_does_not_hold_back_the_rest(self) -> None:
        self.syncer.sync_once()
        self.writer.user("问")
        done = self.writer.answer("答")
        refused = {"result": "error", "code": "BAD_REQUEST", "msg": "Unable to render message"}
        self.api.queue("send_message", refused, refused, refused)
        self.assertEqual(self.syncer.sync_once(), 1)
        self.assertEqual(self.state.get_session(self.session["id"])["sync_cursor"], done)
        self.assertEqual(self.api.calls_to("upload_file"), [{"name": "message.md"}])
        self.assertIn("服务器拒收了这条消息（BAD_REQUEST: Unable to render message），全文作为文件附上", self.api.calls_to("send_message")[-1]["content"])

    def test_a_rebind_during_a_sync_does_not_get_the_old_cursor(self) -> None:
        self.syncer.sync_once()
        self.writer.user("IDE 问")
        self.writer.answer("IDE 答")
        stale = self.state.get_session(self.session["id"])
        forked = str(uuid.uuid4())
        self.state.update_session(self.session["id"], cli_session_id=forked, sync_cursor=None, sync_marker=None)
        self.syncer.sync_session(stale)
        after = self.state.get_session(self.session["id"])
        self.assertEqual(after["cli_session_id"], forked)
        self.assertIsNone(after["sync_cursor"])
        self.assertIsNone(after["sync_marker"])

    def test_skips_sessions_with_a_running_bot_turn(self) -> None:
        self.syncer.sync_once()
        self.state.enqueue_turn(session_id=self.session["id"], source_message_id=5, prompt="x")
        self.state.claim_next_turn(1)
        self.writer.user("IDE 问")
        self.writer.answer("IDE 答")
        self.assertEqual(self.syncer.sync_once(), 0)


    def test_first_cycle_after_start_rereads_unchanged_transcripts(self) -> None:
        self.syncer.sync_once()
        self.writer.user("问")
        done = self.writer.answer("答")
        self.assertEqual(self.syncer.sync_once(), 1)
        self.state.update_session(self.session["id"], sync_cursor="")
        self.assertEqual(self.syncer.sync_once(), 0)
        fresh = NativeSyncer(state=self.state, transport=self.transport, projects_dir=self.projects)
        self.assertEqual(fresh.sync_once(), 1)
        self.assertEqual(self.state.get_session(self.session["id"])["sync_cursor"], done)

    def test_codex_thread_created_by_bot_still_mirrors_ide_turns(self) -> None:
        codex_home = Path(self.temporary.name) / "codex"
        cid = "01900004-0000-7000-8000-000000000016"
        path = codex_home / "sessions" / "2026" / "09" / "09" / f"rollout-2026-09-09T04-00-00-{cid}.jsonl"
        path.parent.mkdir(parents=True)
        session = self.state.create_session(
            owner_user_id=8, stream_id=4, topic="示例话题", created_by_message_id=2,
            backend="codex", cwd="/srv/workspaces", cli_session_id=cid,
        )
        self.state.enqueue_turn(session_id=session["id"], source_message_id=3, prompt="Bot 的问题")
        self.state.enqueue_turn(session_id=session["id"], source_message_id=4, prompt="看看这张图")
        short, _ = self.state.enqueue_turn(session_id=session["id"], source_message_id=5, prompt="继续")
        self.state.update_turn(short["id"], native_turn_id="t4")

        def rec(kind, payload):
            return json.dumps({"timestamp": "2026-09-09T04:00:00Z", "type": kind, "payload": payload}, ensure_ascii=False)

        def turn(tid, question, answer):
            return [
                rec("event_msg", {"type": "task_started", "turn_id": tid}),
                rec("turn_context", {"turn_id": tid, "model": "gpt-6-astra"}),
                rec("event_msg", {"type": "item_completed", "turn_id": tid,
                                  "item": {"type": "UserMessage", "content": [{"type": "text", "text": question}]}}),
                rec("event_msg", {"type": "task_complete", "turn_id": tid, "last_agent_message": answer}),
            ]

        lines = [rec("session_meta", {"id": cid, "cwd": "/srv/workspaces", "originator": "coding_wand", "source": "vscode"})]
        lines += turn("t1", "Bot 的问题", "Bot 的答复")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        syncer = NativeSyncer(state=self.state, transport=self.transport, projects_dir=self.projects, codex_home=codex_home)
        self.assertEqual(syncer.sync_once(), 0)

        lines += turn("t2", "VS Code 里问 GPT image", "可以生成图片")
        lines += turn("t3", "看看这张图\n\n用户随消息发来的附件（已保存在本机，可直接读取）：\n- /tmp/a.png", "红色")
        lines += turn("t4", "继续", "Bot 让我继续")
        lines += turn("t5", "继续", "VS Code 让我继续")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.assertEqual(syncer.sync_once(), 2)
        sent = self.api.calls_to("send_message")
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0]["topic"], "示例话题")
        self.assertIn("**VS Code 侧 · 你**\nVS Code 里问 GPT image", sent[0]["content"])
        self.assertIn("**VS Code 侧 · Codex**\n可以生成图片", sent[0]["content"])
        self.assertIn("VS Code 让我继续", sent[1]["content"])
        self.assertEqual(self.state.get_session(session["id"])["sync_cursor"], "t5")

    def test_agy_turns_are_mirrored_by_text_and_steers_count_as_ours(self) -> None:
        agy_home = Path(self.temporary.name) / "agy"
        cid = "0a1b2c3d-1111-4222-8333-444455556666"
        path = agy_home / "brain" / cid / ".system_generated" / "logs" / "transcript_full.jsonl"
        path.parent.mkdir(parents=True)
        session = self.state.create_session(
            owner_user_id=8, stream_id=4, topic="agy 话题", created_by_message_id=2,
            backend="antigravity", cwd="/srv/workspaces", cli_session_id=cid,
        )
        first, _ = self.state.enqueue_turn(session_id=session["id"], source_message_id=3, prompt="Bot 的问题")
        self.state.claim_next_turn(1)
        self.state.reserve_turn_input(turn_id=first["id"], source_message_id=4, text="顺便也看看测试")
        self.state.finish_turn(first["id"], "done", final_text="好")
        lines = [agy_user(0, "Bot 的问题"), agy_step(1, "PLANNER_RESPONSE", "Bot 的答复"),
                 agy_user(2, "顺便也看看测试"), agy_step(3, "PLANNER_RESPONSE", "测试通过")]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        without_home = NativeSyncer(state=self.state, transport=self.transport, projects_dir=self.projects)
        self.assertEqual(without_home.sync_once(), 0)
        self.assertIsNone(self.state.get_session(session["id"])["sync_cursor"])
        syncer = NativeSyncer(state=self.state, transport=self.transport, projects_dir=self.projects, antigravity_home=agy_home)
        self.assertEqual(syncer.sync_once(), 0)
        self.assertEqual(self.state.get_session(session["id"])["sync_cursor"], "step-2")

        lines += [agy_user(4, "CLI 里问的"), agy_step(5, "PLANNER_RESPONSE", "CLI 里答的"),
                  agy_user(6, "顺便也看看测试"), agy_step(7, "PLANNER_RESPONSE", "Bot 让我再看一遍"),
                  agy_user(8, "/compact"), agy_step(9, "CHECKPOINT", "# Resuming from a compaction\n…"),
                  agy_user(10, "CLI 里又问"), agy_step(11, "PLANNER_RESPONSE", tool_calls=[{"name": "run_command", "args": {"CommandLine": "ls"}}])]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.assertEqual(syncer.sync_once(), 1)
        sent = self.api.calls_to("send_message")
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["topic"], "agy 话题")
        self.assertIn("**终端侧 · 你**\nCLI 里问的", sent[0]["content"])
        self.assertIn("**终端侧 · Antigravity**\nCLI 里答的", sent[0]["content"])
        self.assertNotIn("VS Code", sent[0]["content"])
        self.assertNotIn("模型", sent[0]["content"])
        row = self.state.get_session(session["id"])
        self.assertEqual(row["sync_cursor"], "step-6")
        self.assertIsNone(row["last_model"])
        self.assertEqual(self.state.compaction_counts(session["id"]).get("manual"), 1)
        lines += [agy_step(12, "GENERIC", "Created At: … Completed At: …\nfile list"), agy_step(13, "PLANNER_RESPONSE", "CLI 里的答案")]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.assertEqual(syncer.sync_once(), 1)
        sent = self.api.calls_to("send_message")
        self.assertEqual(len(sent), 2)
        self.assertIn("**终端侧 · 你**\nCLI 里又问", sent[1]["content"])
        self.assertIn("**终端侧 · Antigravity**\nCLI 里的答案", sent[1]["content"])
        self.assertEqual(self.state.get_session(session["id"])["sync_cursor"], "step-10")
        self.assertEqual(syncer.sync_once(), 0)


class TwoBotsTests(unittest.TestCase):

    MAIN, CONSOLE = "coding-wand", "coding-wand-console"

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.cli_id = str(uuid.uuid4())
        self.writer = TranscriptWriter(self.root / "projects" / "-srv-workspaces" / f"{self.cli_id}.jsonl")
        self.here, self.there = self.bot("here", self.MAIN), self.bot("there", self.CONSOLE)

    def bot(self, name: str, entrypoint: str) -> NativeSyncer:
        state = StateStore(self.root / f"{name}.sqlite3")
        state.initialize()
        syncer = NativeSyncer(
            state=state, transport=ServerTransport(FakeApi(), sleep=lambda _: None), projects_dir=self.root / "projects",
            codex_home=self.root / "codex", antigravity_home=self.root / "agy", own_entrypoint=entrypoint)
        self.bind(syncer, "claude", self.cli_id)
        return syncer

    @staticmethod
    def bind(syncer: NativeSyncer, backend: str, cli_id: str) -> dict:
        return syncer.state.create_session(
            owner_user_id=8, stream_id=4, topic=backend, created_by_message_id=len(syncer.state.list_sync_sessions()) + 1,
            backend=backend, cwd="/srv/workspaces", cli_session_id=cli_id)

    def posted(self, syncer: NativeSyncer) -> list[str]:
        before = len(syncer.transport.api.calls_to("send_message"))
        syncer.sync_once()
        return [call["content"] for call in syncer.transport.api.calls_to("send_message")[before:]]

    def test_each_shows_the_others_claude_turns_and_not_its_own(self) -> None:
        self.assertEqual((self.posted(self.here), self.posted(self.there)), ([], []))
        self.writer.user("从魔杖说的" + delivery_note("zh", send=True), entrypoint=self.CONSOLE)
        self.writer.answer("魔杖里的答复", entrypoint=self.CONSOLE)
        (shown,) = self.posted(self.here)
        self.assertEqual(shown, "**另一端 · 你**\n从魔杖说的\n\n**另一端 · Claude Code**\n魔杖里的答复\n\n*模型 claude-opus-5*")
        self.assertEqual(self.posted(self.there), [])
        self.writer.user("Said at the other end" + delivery_note("en"), entrypoint=self.MAIN)
        self.writer.answer("好", entrypoint=self.MAIN)
        self.assertEqual(self.posted(self.here), [])
        (shown,) = self.posted(self.there)
        self.assertTrue(shown.startswith("**另一端 · 你**\nSaid at the other end\n\n"), shown)
        self.writer.user("VS Code 里问的")
        self.writer.answer("VS Code 里答的")
        for syncer in (self.here, self.there):
            (shown,) = self.posted(syncer)
            self.assertIn("**VS Code 侧 · 你**\nVS Code 里问的", shown)

    def test_a_slash_command_sent_in_the_other_bot_is_shown_and_its_bookkeeping_is_not(self) -> None:
        def command(name: str, output: str) -> None:
            there = {"isSidechain": False, "entrypoint": self.CONSOLE, "cwd": self.writer.cwd}
            self.writer._write({"type": "user", **there, "message": {"role": "user", "content":
                f"<command-name>/{name}</command-name>\n<command-message>{name}</command-message>\n<command-args></command-args>"}})
            self.writer._write({"type": "system", "subtype": "local_command", **there,
                                "content": f"<local-command-stdout>{output}</local-command-stdout>"})
        self.posted(self.here)
        command("compact", "Compacted")
        command("usage", "5h: 10%")
        self.assertEqual(self.posted(self.here), [])
        command("cost", "Total cost: $0.01")
        (shown,) = self.posted(self.here)
        self.assertEqual(shown, "**另一端 · 你**\n/cost\n\n**另一端 · Claude Code**\nTotal cost: $0.01")
        self.assertEqual(self.posted(self.there), [])

    def test_the_other_bots_ticks_and_reminders_are_not_shown(self) -> None:
        self.posted(self.here)
        self.writer.user(keepalive.PROMPT, entrypoint=self.CONSOLE)
        tick = self.writer.answer("在", entrypoint=self.CONSOLE)
        self.assertEqual(self.posted(self.here), [])
        session = self.here.state.list_sync_sessions()[0]
        self.assertEqual((session["sync_cursor"], session["last_model"]), (tick, None))
        self.writer.user("查一下" + delivery_note("zh"), entrypoint=self.CONSOLE)
        self.writer.user("顺便看看测试" + followup_note("zh"), entrypoint=self.CONSOLE)
        for language in ("zh", "en"):
            for send in (False, True):
                self.writer.user(unanswered_note(language, send=send), entrypoint=self.CONSOLE)
        self.writer.answer("都看了", entrypoint=self.CONSOLE)
        (shown,) = self.posted(self.here)
        self.assertTrue(shown.startswith("**另一端 · 你**\n查一下\n\n顺便看看测试\n\n**另一端 · Claude Code**\n都看了"), shown)

    def test_words_a_bot_or_the_cli_wrote_are_not_shown_as_the_persons(self) -> None:
        self.posted(self.here)
        for language in ("zh", "en"):
            with i18n.use(language):
                frames = [workers.first_frame(asker="甲", number=3, brief="/w/a.md", report="/w/b.md"),
                          workers.next_frame(asker="甲", number=3, file="/w/c.md", report="/w/b.md")]
            for frame in frames:
                self.writer.user(frame + delivery_note(language), entrypoint=self.CONSOLE)
                self.writer.answer("报告写好了", entrypoint=self.CONSOLE)
                (shown,) = self.posted(self.here)
                self.assertTrue(shown.startswith("**另一端 · Claude Code**\n报告写好了"), shown)
            passed = tell.prompt_text({"from_name": "发布 (二)", "text": "包好了\n\n可以测"}, language)
            self.writer.user(passed + delivery_note(language), entrypoint=self.CONSOLE)
            self.writer.answer("收到", entrypoint=self.CONSOLE)
            (shown,) = self.posted(self.here)
            self.assertTrue(shown.startswith(
                "**另一端 · 会话「发布 [二]」的 agent 转来**\n包好了\n\n可以测\n\n**另一端 · Claude Code**\n收到"), shown)
        note = "<task-notification>\n<task-id>b1</task-id>\n</task-notification>"
        event = {"type": "user", "isSidechain": False, "entrypoint": self.CONSOLE, "cwd": self.writer.cwd,
                 "origin": {"kind": "task-notification"}, "message": {"role": "user", "content": note}}
        self.writer._write(dict(event))
        self.writer.answer("后台的测试都过了", entrypoint=self.CONSOLE)
        (shown,) = self.posted(self.here)
        self.assertTrue(shown.startswith("**另一端 · Claude Code**\n后台的测试都过了"), shown)
        self.writer._write(dict(event))
        self.writer.user("那就发吧", entrypoint=self.CONSOLE)
        self.writer.answer("发了", entrypoint=self.CONSOLE)
        (shown,) = self.posted(self.here)
        self.assertTrue(shown.startswith("**另一端 · 你**\n那就发吧\n\n"), shown)
        self.writer._write(dict(event))
        self.writer.interrupt()
        self.assertEqual(self.posted(self.here), [])

    def test_a_message_without_words_keeps_its_line(self) -> None:
        session = self.here.state.list_sync_sessions()[0]
        turn = NativeTurn("t", "", "是一只猫", "completed", "claude-vscode", None)
        self.assertFalse(turn.housekeeping)
        self.here._publish(session, turn)
        self.assertEqual(self.here.transport.api.calls_to("send_message")[-1]["content"],
                         "**VS Code 侧 · 你**\n（无文字）\n\n**VS Code 侧 · Claude Code**\n是一只猫")

    def test_attachments_of_the_other_side_are_named_without_the_bots_words(self) -> None:
        def row(name: str, **values) -> dict:
            return {"original_name": name, "status": "ready", "size_bytes": 120_000, "local_path": f"/srv/附件（1）/{name}", **values}
        self.posted(self.here)
        lost = row("坏的, 一份.pdf", status="failed", error="HTTP 404")
        for language, line in (("zh", "附件：菜单（新）.jpg、坏的, 一份.pdf"), ("en", "附件：菜单（新）.jpg、坏的, 一份.pdf")):
            for backend in ("claude", "antigravity"):
                for recording in (False, True):
                    rows = [row("菜单（新）.jpg"), lost] + ([row("voice.m4a")] if recording else [])
                    named = line + ("、voice.m4a" if recording else "")
                    block = AttachmentFetcher.prompt_block(rows, language, backend)
                    self.assertEqual("voice.m4a" in block.rsplit("\n\n", 1)[1], recording)
                    self.writer.user("看看这个" + block + delivery_note(language), entrypoint=self.CONSOLE)
                    self.writer.user("- 先看第一张\n- 再看别的" + followup_note(language), entrypoint=self.CONSOLE)
                    self.writer.user("还有这张" + AttachmentFetcher.prompt_block([row("b.png")], language) + followup_note(language),
                                     entrypoint=self.CONSOLE)
                    self.writer.answer("看了", entrypoint=self.CONSOLE)
                    (shown,) = self.posted(self.here)
                    self.assertEqual(shown.split("\n\n**另一端 · Claude Code**")[0],
                                     f"**另一端 · 你**\n看看这个\n\n{named}\n\n- 先看第一张\n- 再看别的\n\n还有这张\n\n附件：b.png")
        with i18n.use("en"):
            self.assertEqual(names_for_blocks("Look" + AttachmentFetcher.prompt_block([row("a.png"), row("b.png")], "en")),
                             "Look\n\nAttachments: a.png, b.png")
        self.assertEqual(names_for_blocks("附件如下：\n- a.png\n- b.png"), "附件如下：\n- a.png\n- b.png")

    def test_nothing_from_before_the_update_is_posted(self) -> None:
        def before(count: int) -> str:
            for number in range(count):
                self.writer.user(f"旧问题 {number}", entrypoint=self.MAIN)
                last = self.writer.answer(f"旧答复 {number}", entrypoint=self.MAIN)
            return last
        old = self.bot("old-console", self.MAIN)
        self.posted(old), self.posted(self.here)
        tip = before(50)
        self.assertEqual((self.posted(old), self.posted(self.here)), ([], []))
        self.assertEqual(old.state.list_sync_sessions()[0]["sync_cursor"], tip)
        for state, name in ((old.state, self.CONSOLE), (self.here.state, self.MAIN)):
            fresh = NativeSyncer(state=state, transport=ServerTransport(FakeApi(), sleep=lambda _: None),
                                 projects_dir=self.root / "projects", own_entrypoint=name)
            self.assertEqual(self.posted(fresh), [], name)
        for number in range(50):
            self.writer.user(f"魔杖的旧问题 {number}", entrypoint=self.CONSOLE)
            self.writer.answer("旧", entrypoint=self.CONSOLE)
        self.assertEqual(self.posted(self.bot("new", self.MAIN)), [])

    def test_the_process_records_and_reads_under_the_same_name(self) -> None:
        import inspect
        from coding_wand import __main__ as main_module
        source = inspect.getsource(main_module._listen)
        self.assertIn("entrypoint = CONSOLE_ENTRYPOINT if settings.console_link else ENTRYPOINT\n", source)
        self.assertIn("            entrypoint=entrypoint,\n", source)
        self.assertIn("own_entrypoint=entrypoint,", source)

    def test_codex_and_antigravity_the_other_bots_turns_by_their_note(self) -> None:
        cid = "01900004-0000-7000-8000-000000000077"
        path = self.root / "codex" / "sessions" / "2026" / "12" / "28" / f"rollout-2026-12-28T04-00-00-{cid}.jsonl"
        path.parent.mkdir(parents=True)
        rec = lambda kind, payload: json.dumps({"timestamp": "2026-12-28T04:00:00Z", "type": kind, "payload": payload}, ensure_ascii=False)
        lines = [rec("session_meta", {"id": cid, "cwd": "/srv/workspaces", "originator": "coding_wand"})]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.bind(self.here, "codex", cid)
        self.assertEqual(self.posted(self.here), [])
        for number, text in enumerate((keepalive.PROMPT, "魔杖里问 Codex" + delivery_note("zh"), "编辑器里问的")):
            lines += [rec("event_msg", {"type": "task_started", "turn_id": f"t{number}"}),
                      rec("event_msg", {"type": "item_completed", "turn_id": f"t{number}",
                                        "item": {"type": "UserMessage", "content": [{"type": "text", "text": text}]}}),
                      rec("event_msg", {"type": "task_complete", "turn_id": f"t{number}", "last_agent_message": "答"})]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.assertEqual([text.split("\n\n")[0] for text in self.posted(self.here)],
                         ["**另一端 · 你**\n魔杖里问 Codex", "**VS Code 侧 · 你**\n编辑器里问的"])

        cid = "0a1b2c3d-1111-4222-8333-444455557777"
        path = self.root / "agy" / "brain" / cid / ".system_generated" / "logs" / "transcript_full.jsonl"
        path.parent.mkdir(parents=True)
        path.touch()
        self.bind(self.here, "antigravity", cid)
        self.assertEqual(self.posted(self.here), [])
        path.write_text("\n".join([
            agy_user(0, "魔杖里问 agy" + delivery_note("en")), agy_step(1, "PLANNER_RESPONSE", "答"),
            agy_user(2, "/compact"), agy_step(3, "CHECKPOINT", "# Resuming from a compaction\n…"),
            agy_user(4, "终端里问的"), agy_step(5, "PLANNER_RESPONSE", "答"),
        ]) + "\n", encoding="utf-8")
        self.assertEqual([text.split("\n\n")[0] for text in self.posted(self.here)],
                         ["**另一端 · 你**\n魔杖里问 agy", "**终端侧 · 你**\n终端里问的"])


if __name__ == "__main__":
    unittest.main()


class DeliveryNoteTests(unittest.TestCase):
    def test_english_delivery_note_is_stripped(self) -> None:
        from coding_wand.executor import delivery_note
        from coding_wand.native_sync import typed_text
        self.assertEqual(typed_text("fix the bug" + delivery_note("en")), "fix the bug")
        self.assertEqual(typed_text("修 bug" + delivery_note("zh")), "修 bug")
        from coding_wand.antigravity_runner import user_line
        from coding_wand.executor import followup_note
        from coding_wand import i18n
        for language in ("zh", "en"):
            with i18n.use(language):
                line = user_line("看图" + followup_note(language), ["/tmp/a.png", "/tmp/b.png"])["message"]["content"]
            self.assertEqual(typed_text(line), "看图", language)
        from coding_wand.antigravity_runner import prompt_text
        for language in ("zh", "en"):
            with i18n.use(language):
                both = prompt_text("看图" + followup_note(language), ["/tmp/a.png", "/tmp/b.svg"], attached=["/tmp/a.png"])
                attached = prompt_text("看图", ["/tmp/a.png"], attached=["/tmp/a.png"])
            self.assertEqual(typed_text(both), "看图", language)
            self.assertEqual(typed_text(attached), "看图", language)
        self.assertEqual(typed_text("- 列表项\n- 第二项"), "- 列表项\n- 第二项")

    def test_the_bots_reminder_goes_as_a_line_and_leaves_what_the_person_wrote(self) -> None:
        from coding_wand.executor import followup_note, unanswered_note
        for language in ("zh", "en"):
            reminder, note = unanswered_note(language), followup_note(language)
            self.assertEqual(typed_text(reminder + "\n" + "顺便看下日志" + note), "顺便看下日志", language)
            self.assertEqual(typed_text("顺便看下日志" + note + "\n" + reminder), "顺便看下日志", language)
            self.assertEqual(typed_text(reminder), "", language)
        self.assertEqual(typed_text("第一行\n（括号里的话）\n第三行"), "第一行\n（括号里的话）\n第三行")

    def test_a_long_run_of_white_space_is_read_in_linear_time(self) -> None:
        from coding_wand import native_sync as ns
        header = ns._AGY_PICTURE_HEADERS[0]
        texts = {
            "spaces": "please look at this" + " " * 19900 + "thanks",
            "line breaks and spaces": "please look at this" + " \n" * 9950 + "thanks",
            "an item of spaces": "a\n" + header + "\n- " + " " * 19900 + "x\nmore",
            "spaces after a note": "a（Bot 附注，不是用户写的：x）" + " " * 19900 + "b",
        }
        for name, text in texts.items():
            started = time.perf_counter()
            typed_text(text)
            self.assertLess(time.perf_counter() - started, 0.2, name)

    def test_white_space_around_the_notes_is_read_as_before(self) -> None:
        import itertools
        from coding_wand import native_sync as ns
        from coding_wand.executor import delivery_note, followup_note, unanswered_note
        headers = "|".join(re.escape(header) for header in ns._AGY_PICTURE_HEADERS)
        old_pictures = re.compile(r"(?:\s*(?:" + headers + r")\n(?:- [^\n]*\n?)+)+\Z")
        old_note = re.compile(
            r"\s*(?:（Bot 附注，不是用户写的：.*）|\(Note from the Bot, not written by the user:.*\))\s*\Z", re.DOTALL
        )

        def old(text: str) -> str:
            return old_note.sub("", ns._NOTE_LINE.sub("", ns._INJECTED_BLOCK.sub("", old_pictures.sub("", text)))).strip()

        header = ns._AGY_PICTURE_HEADERS[0]
        blanks = ("", " ", "\n", " \n\t ", "\u3000")
        notes = (delivery_note("zh"), delivery_note("en"), followup_note("zh"), unanswered_note("en"),
                 "（Bot 附注，不是用户写的：x）", "(Note from the Bot, not written by the user: x)")
        pictures = (header + "\n- /tmp/a.png\n- /tmp/b.png\n", header + "\n- /tmp/a.png", header + "\n-  a - b  \n- c",
                    header + "\n- a\n" + header + "\n- b", "- 列表项\n- 第二项")
        heads = ("修 bug", "", "- 列表项")
        checked = 0
        for head, before, note, inside, picture, after in itertools.product(heads, blanks, notes, blanks, pictures, blanks):
            for text in (head + before + note + after, head + before + picture + after,
                         head + before + note + inside + picture + after, head + before + picture + inside + note + after):
                self.assertEqual(typed_text(text), old(text), repr(text))
                checked += 1
        self.assertGreater(checked, 10000)


class FieldsOfAnotherTypeTests(unittest.TestCase):

    ODD = ([], ["x"], {}, {"a": 1})

    def test_claude_origin_kind_parent_uuid_and_stop_reason(self) -> None:
        odd_lines = {
            "origin.kind": lambda value: {"type": "user", "origin": {"kind": value},
                                          "message": {"role": "user", "content": [{"type": "text", "text": "插进来的"}]}},
            "parentUuid": lambda value: {"type": "assistant", "parentUuid": value,
                                         "message": {"content": [{"type": "text", "text": "x"}], "stop_reason": "end_turn"}},
            "stop_reason": lambda value: {"type": "assistant",
                                          "message": {"content": [{"type": "text", "text": "x"}], "stop_reason": value}},
        }
        with tempfile.TemporaryDirectory() as temporary:
            for field, line in odd_lines.items():
                for value in self.ODD:
                    with self.subTest(field=field, value=value):
                        writer = TranscriptWriter(Path(temporary) / f"{uuid.uuid4()}.jsonl")
                        writer.user("第一件事")
                        writer._write(line(value))
                        writer.answer("好。")
                        writer._write(line(value))
                        writer.user("第二件事")
                        writer.answer("也好。")
                        users = [turn.user_text for turn in read_transcript(writer.path).turns]
                        self.assertEqual((users[0], users[-1]), ("第一件事", "第二件事"), users)
                        self.assertIsNotNone(chain_turns(writer.path))

    def test_claude_entrypoint(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            for value in self.ODD:
                with self.subTest(value=value):
                    writer = TranscriptWriter(Path(temporary) / f"{uuid.uuid4()}.jsonl")
                    writer.user("第一件事", entrypoint=value)
                    writer.answer("好。")
                    turns = read_transcript(writer.path).turns
                    self.assertEqual([(turn.user_text, turn.entrypoint) for turn in turns], [("第一件事", None)])
                    self.assertFalse(turns[0].entrypoint in own_entrypoints("coding-wand"))

    def test_codex_payload_type(self) -> None:
        thread = "0a1b2c3d-0000-4000-8000-0000000000aa"

        def turn(number: int, user: str) -> list[dict]:
            return [
                {"type": "event_msg", "payload": {"type": "task_started", "turn_id": f"t{number}"}},
                {"type": "event_msg", "payload": {"type": "user_message", "message": user}},
                {"type": "event_msg", "payload": {"type": "agent_message", "message": "好。", "phase": "final_answer"}},
                {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": f"t{number}", "last_agent_message": "好。"}},
            ]

        with tempfile.TemporaryDirectory() as temporary:
            for value in self.ODD:
                with self.subTest(value=value):
                    path = Path(temporary) / f"rollout-2026-12-23T00-00-00-{uuid.uuid4()}.jsonl"
                    rows = [{"type": "session_meta", "payload": {"id": thread, "cwd": "/srv/demo", "originator": "codex_cli_rs"}}]
                    rows += turn(0, "第一件事") + [{"type": "event_msg", "payload": {"type": value}}] + turn(1, "第二件事")
                    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
                    users = [item.user_text for item in read_codex_rollout(path).turns]
                    self.assertEqual(users, ["第一件事", "第二件事"])
