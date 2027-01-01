from __future__ import annotations

import os
from dataclasses import replace
import tempfile
import unittest
from pathlib import Path

from coding_wand import keepalive
from coding_wand.config import Settings
from coding_wand.events import ServerEventDecoder
from coding_wand.ingress import (
    ALREADY_BOUND_TEXT,
    COMPACT_PROMPT,
    CloseRequested,
    UsageRequested,
    EMPTY_TOPIC_TEXT,
    UNBOUND_TEXT,
    UNKNOWN_COMMAND_TEXT,
    Ignored,
    Ingress,
    Reply,
    SendFile,
    RenameRequested,
    SessionRebound,
    StopRequested,
    TurnInput,
    TurnQueued,
)
from coding_wand.executor import _spelling
from coding_wand.ingress import HELP_TEXT, UpgradeRequested
from coding_wand.search import topic_link
from coding_wand import i18n
from coding_wand.i18n import tr
from coding_wand.model_catalog import ModelInfo, find
from coding_wand.policy import AccessPolicy
from coding_wand.state import StateStore
from test_native_sync import TranscriptWriter, agy_step, agy_user


USER = 8
BOT = 9
STREAM = 4


CATALOGUE = {
    "claude": [
        ModelInfo(value="claude-haiku-5-5[1m]", display="Claude Haiku 5.5", resolved="claude-haiku-5-5"),
        ModelInfo(value="claude-sonnet-5-5[1m]", display="Claude Sonnet 5.5", resolved="claude-sonnet-5-5"),
        ModelInfo(value="claude-opus-5-5[1m]", display="Claude Opus 5.5", resolved="claude-opus-5-5"),
        ModelInfo(value="claude-opus-5[1m]", display="Claude Opus 5", resolved="claude-opus-5"),
        ModelInfo(value="claude-haiku-4-5-20251001", display="Claude Haiku 4.5", context_window=200_000),
    ],
    "codex": [
        ModelInfo(value="gpt-6.1-sol", display="GPT-6.1-Sol", is_default=True),
        ModelInfo(value="gpt-6-luna", display="GPT-6-Luna"),
        ModelInfo(value="gpt-5.6-luna", display="GPT-5.6-Luna"),
    ],
}


def resolve_from(catalogue: dict[str, list[ModelInfo]]):
    def resolve(backend: str, name: str) -> str | None:
        entry = find(catalogue[backend], name)
        return None if entry is None else (_spelling(name, entry), entry.context_window)
    return resolve

class IngressTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        self.workspace = root / "workspaces"
        (self.workspace / "proj").mkdir(parents=True)
        (root / "outside").mkdir()
        os.symlink(root / "outside", self.workspace / "escape")

        self.settings = Settings.from_env(
            {
                "WAND_KEYFILE": str(root / "keyfile"),
                "WAND_ALLOWED_USER_IDS": str(USER),
                "WAND_ALLOWED_STREAM_IDS": str(STREAM),
                "WAND_WORKSPACE_ROOTS": str(self.workspace),
                "WAND_STATE_DIR": str(root / "state"),
                "WAND_DATA_DIR": str(root / "data"),
                "WAND_CLAUDE_HOME": str(root / "claude"),
                "WAND_CODEX_HOME": str(root / "codex"),
                "WAND_ANTIGRAVITY_HOME": str(root / "agy"),
                "WAND_CLAUDE_ACCOUNTS_DIR": str(root / "accounts"),
                "WAND_KEEPALIVE_DEFAULT_HOURS": "0",
                "WAND_MAX_CONCURRENT_TURNS": "1",
            }
        )
        self.state = StateStore(root / "state.sqlite3")
        self.state.initialize()
        self.decoder = ServerEventDecoder("q1")
        self.ingress = Ingress(
            settings=self.settings,
            state=self.state,
            policy=AccessPolicy(
                self.settings.allowed_user_ids, self.settings.allowed_stream_ids
            ),
            private_stream_ids=frozenset({STREAM}),
            bot_user_ids=frozenset({BOT}),
        )
        self.next_event_id = 0
        self.last_message_id = 100

    def message(
        self,
        content: str,
        *,
        topic: str = "Task one",
        sender: int = USER,
        stream: int = STREAM,
        message_id: int | None = None,
        event_id: int | None = None,
    ) -> tuple:
        self.next_event_id += 1
        if message_id is None:
            self.last_message_id += 1
            message_id = self.last_message_id
        event = {
            "id": event_id or self.next_event_id,
            "type": "message",
            "message": {
                "id": message_id,
                "type": "stream",
                "sender_id": sender,
                "stream_id": stream,
                "display_recipient": "project-private",
                "subject": topic,
                "content": content,
            },
        }
        return self.ingress.handle(self.decoder.decode(event))

    def update(
        self,
        message_ids: list[int],
        *,
        actor: int = USER,
        stream: int = STREAM,
        new_stream: int | None = None,
        subject: str | None = None,
        **extra: object,
    ) -> tuple:
        self.next_event_id += 1
        event: dict = {
            "id": self.next_event_id,
            "type": "update_message",
            "user_id": actor,
            "message_id": message_ids[0],
            "message_ids": message_ids,
            "stream_id": stream,
            **extra,
        }
        if new_stream is not None:
            event["new_stream_id"] = new_stream
        if subject is not None:
            event["subject"] = subject
        return self.ingress.handle(self.decoder.decode(event))

    def real(self, *parts: str) -> str:
        return os.path.realpath(self.workspace.joinpath(*parts))


    def test_bot_own_message_is_dropped_before_reservation(self) -> None:
        self.assertEqual(self.message("hello", sender=BOT), (Ignored("bot sender"),))
        self.assertTrue(
            self.state.reserve_inbound_event(event_id="q1:1", event_type="message")
        )

    def test_denied_senders_and_streams_are_ignored_but_deduplicated(self) -> None:
        self.assertEqual(
            self.message("/help", sender=77),
            (Ignored("sender is not allowlisted"),),
        )
        self.assertEqual(
            self.message("/help", sender=77, event_id=1, message_id=101),
            (Ignored("duplicate event"),),
        )
        self.assertEqual(
            self.message("/help", stream=5), (Ignored("channel is not private"),)
        )
        self.assertEqual(self.state.load_cursor()["last_message_id"], 102)

    def test_duplicate_allowed_event_is_not_processed_twice(self) -> None:
        (first,) = self.message("/help")
        self.assertIsInstance(first, Reply)
        self.assertEqual(
            self.message("/help", event_id=1, message_id=101),
            (Ignored("duplicate event"),),
        )


    def test_unbound_topic_and_empty_topic_get_hints(self) -> None:
        self.assertEqual(
            self.message("do work"), (Reply(STREAM, "Task one", UNBOUND_TEXT),)
        )
        self.assertIn("/new", UNBOUND_TEXT)
        self.assertEqual(
            self.message("do work", topic=""), (Reply(STREAM, "", EMPTY_TOPIC_TEXT),)
        )
        self.assertEqual(self.message("/new claude proj", topic=""), (Reply(STREAM, "", EMPTY_TOPIC_TEXT),))
        (helped,) = self.message("/help", topic="")
        self.assertIn("/attach", helped.content)
        (listed,) = self.message("/sessions claude 3", topic="")
        self.assertIn("没有找到 Claude Code 会话", listed.content)
        self.assertEqual(self.message("/usage", topic="", message_id=7002), (UsageRequested(STREAM, "", message_id=7002),))
        self.assertEqual(
            self.message("/frobnicate"),
            (Reply(STREAM, "Task one", UNKNOWN_COMMAND_TEXT),),
        )
        (help_reply,) = self.message("/HELP")
        for command in ("/new", "/status", "/stop"):
            self.assertIn(command, help_reply.content)


    def test_new_binds_topic_then_plain_text_queues_turn(self) -> None:
        (reply,) = self.message("/new Claude proj")
        self.assertIn("已新建 claude 会话", reply.content)
        self.assertIn(self.real("proj"), reply.content)
        session = self.state.resolve_session(stream_id=STREAM, topic="task one")
        self.assertEqual(session["backend"], "claude")
        self.assertEqual(session["cwd"], self.real("proj"))
        self.assertEqual(session["owner_user_id"], USER)

        (queued,) = self.message("fix the bug")
        self.assertIsInstance(queued, TurnQueued)
        self.assertEqual(queued.turn["prompt"], "fix the bug")
        self.assertEqual(queued.session["id"], session["id"])
        self.assertEqual(
            self.state.session_for_message(self.last_message_id)["id"], session["id"]
        )
        self.assertEqual(self.state.load_cursor()["last_message_id"], self.last_message_id)

        self.assertEqual(
            self.message("fix the bug", message_id=self.last_message_id),
            (Ignored("turn already queued for message"),),
        )
        self.assertEqual(len(self.state.list_turns(session["id"])), 1)

    def test_new_defaults_to_first_workspace_root(self) -> None:
        self.message("/new codex")
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        self.assertEqual(session["backend"], "codex")
        self.assertEqual(session["cwd"], self.real())

    def test_new_rejects_bad_backend_escapes_and_missing_dirs(self) -> None:
        cases = {
            "/new gpt proj": "用法",
            "/new claude ../outside": "不在允许的工作区内",
            "/new claude escape": "不在允许的工作区内",
            f"/new claude {Path(self.temporary.name) / 'outside'}": "不在允许的工作区内",
            "/new claude nope": "目录不存在",
        }
        for content, expected in cases.items():
            with self.subTest(content=content):
                (reply,) = self.message(content)
                self.assertIsInstance(reply, Reply)
                self.assertIn(expected, reply.content)
        self.assertIsNone(self.state.resolve_session(stream_id=STREAM, topic="Task one"))

    def test_new_in_bound_topic_and_replayed_creation(self) -> None:
        self.message("/new claude proj")
        creation_id = self.last_message_id
        self.assertEqual(
            self.message("/new codex"), (Reply(STREAM, "Task one", ALREADY_BOUND_TEXT),)
        )
        self.assertEqual(
            self.message("/new claude proj", message_id=creation_id),
            (Ignored("replayed creation message"),),
        )


    def test_status_and_stop_follow_turn_lifecycle(self) -> None:
        self.assertEqual(
            self.message("/status"), (Reply(STREAM, "Task one", UNBOUND_TEXT),)
        )
        self.message("/new claude proj")
        (status,) = self.message("/status")
        self.assertIn("后端：claude", status.content)
        self.assertIn("权限：auto · 分类器代答不询问（启动配置；本会话还没跑过任务，CLI 未报告）", status.content)
        self.assertIn("运行中 0，排队 0", status.content)
        self.assertEqual(
            self.message("/stop"), (Reply(STREAM, "Task one", "当前没有运行中或排队中的任务。"),)
        )

        (queued,) = self.message("run tests")
        running = self.state.claim_next_turn(1)
        self.assertEqual(running["id"], queued.turn["id"])
        (stop,) = self.message("/stop")
        self.assertIsInstance(stop, StopRequested)
        self.assertEqual(stop.turn["id"], running["id"])
        (status,) = self.message("/status")
        self.assertIn("运行中 1", status.content)

    def test_status_says_where_other_topics_are_busy_and_only_then(self) -> None:
        self.message("/new claude proj")
        self.message("/new codex proj", topic="写周报")
        (status,) = self.message("/status")
        self.assertNotIn("别处的任务", status.content)
        self.message("run tests")
        (status,) = self.message("/status")
        self.assertIn("运行中 0，排队 1", status.content)
        self.assertNotIn("别处的任务", status.content)
        self.message("weekly", topic="写周报")
        (status,) = self.message("/status")
        link = topic_link(stream_id=STREAM, stream_name="project-private", topic="写周报")
        self.assertIn(f"\n别处的任务：[「写周报」]({link})（Codex，排队 1 项）", status.content)
        self.assertNotIn("本话题", status.content)

    def test_for_a_console_status_names_the_busy_chats_without_links(self) -> None:
        self.ingress.settings = replace(self.ingress.settings, console_link=True)
        self.message("/new claude proj")
        self.message("/new codex proj", topic="写周报")
        self.message("weekly", topic="写周报")
        (status,) = self.message("/status")
        self.assertIn("\n别处的任务：「写周报」（Codex，排队 1 项）", status.content)
        self.assertNotIn("](", status.content)

    def test_status_shows_the_disk_when_watched(self) -> None:
        from unittest import mock
        from coding_wand import diskspace
        self.message("/new claude proj")
        (status,) = self.message("/status")
        self.assertNotIn("磁盘", status.content)
        with mock.patch.object(diskspace, "free_bytes", return_value=1 * 1024 ** 3):
            (status,) = self.message("/status")
        self.assertIn("\n⚠️ 磁盘：剩 1.0 GB", status.content)

    def test_status_trusts_what_the_cli_reported_over_the_config(self) -> None:
        import json
        self.message("/new claude proj")
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        log = Path(self.temporary.name) / "turn.jsonl"
        log.write_text(json.dumps({"type": "system", "subtype": "init", "permissionMode": "acceptEdits"}) + "\n", encoding="utf-8")
        turn, _ = self.state.enqueue_turn(session_id=session["id"], source_message_id=9, prompt="x")
        self.state.claim_next_turn(1)
        self.state.update_turn(turn["id"], raw_log_path=str(log))
        self.state.finish_turn(turn["id"], "done", final_text="ok")
        (status,) = self.message("/status")
        self.assertIn("权限：auto · 分类器代答不询问（启动配置）⚠️ CLI 最近报告 acceptEdits，以它为准", status.content)

    def test_status_counts_the_rules_shared_with_the_ide(self) -> None:
        import json as _json
        home = self.settings.claude_home
        home.mkdir(parents=True, exist_ok=True)
        (home / "settings.json").write_text(
            _json.dumps({"permissions": {"allow": ["Bash(sed:*)", "Bash(ls)"], "deny": ["Bash(rm:*)"]}}),
            encoding="utf-8",
        )
        self.message("/new claude proj")
        (status,) = self.message("/status")
        self.assertIn("规则：允许 2 条、拒绝 1 条（来自 VS Code 共用的用户设置", status.content)
        (home / "settings.json").write_text("{}", encoding="utf-8")
        (plain,) = self.message("/status")
        self.assertNotIn("规则：", plain.content)

    def test_status_names_the_codex_permission_shape_too(self) -> None:
        self.message("/new codex proj")
        (status,) = self.message("/status")
        self.assertIn("权限：approvalPolicy never · sandbox danger-full-access（不询问）", status.content)

    def test_effort_routes_to_the_backend_and_clears_locally(self) -> None:
        self.assertEqual(self.message("/effort"), (Reply(STREAM, "Task one", UNBOUND_TEXT),))
        self.message("/new claude proj")
        (shown,) = self.message("/effort")
        self.assertEqual((type(shown).__name__, shown.kind, shown.value), ("CatalogRequested", "effort", None))
        (set_action,) = self.message("/effort XHIGH")
        self.assertEqual((set_action.kind, set_action.value), ("effort", "xhigh"))
        (bad,) = self.message("/effort 不对")
        self.assertIn("格式不正确", bad.content)
        self.state.update_session(
            self.state.resolve_session(stream_id=STREAM, topic="Task one")["id"], effort_override="max"
        )
        (cleared,) = self.message("/effort auto")
        self.assertEqual((type(cleared).__name__, cleared.kind, cleared.value), ("CatalogRequested", "effort", "auto"))
        self.assertEqual(self.state.resolve_session(stream_id=STREAM, topic="Task one")["effort_override"], "max")

    def test_compact_takes_an_optional_one_off_model(self) -> None:
        self.ingress.resolve_model = resolve_from(CATALOGUE)
        self.message("/new claude proj")
        self.state.update_session(
            self.state.resolve_session(stream_id=STREAM, topic="Task one")["id"],
            cli_session_id="12345678-1234-4123-8123-123456789abc",
        )
        (plain,) = self.message("/compact")
        self.assertEqual((plain.turn["prompt"], plain.turn["model_override"]), (COMPACT_PROMPT, None))
        told, cheap = self.message("/compact SONNET force")
        self.assertIn("第 2 项", told.content)
        self.assertEqual(cheap.turn["model_override"], "claude-sonnet-5-5[1m]")
        _told, full = self.message("/compact claude-opus-5 确定")
        self.assertEqual(full.turn["model_override"], "claude-opus-5")
        (again,) = self.message("/compact claude-opus-5 确定")
        self.assertIn("同样的压缩已经在排队", again.content)

        _told, haiku = self.message("/compact haiku force")
        self.assertEqual(haiku.turn["model_override"], "claude-haiku-5-5[1m]")
        sid = self.state.resolve_session(stream_id=STREAM, topic="Task one")["id"]
        self.state.update_session(sid, context_used=350_000)
        (small,) = self.message("/compact claude-haiku-4-5-20251001 force")
        self.assertIn("上下文窗口是 200,000 token，本会话现在已有 350,000 token，装不下", small.content)
        self.state.update_session(sid, context_used=120_000)
        _told, fits = self.message("/compact claude-haiku-4-5-20251001 force")
        self.assertEqual(fits.turn["model_override"], "claude-haiku-4-5-20251001")
        (nonsense,) = self.message("/compact 随便什么")
        self.assertIn("目录里没有 `随便什么`", nonsense.content)
        self.assertIn("用法：`/compact`", nonsense.content)

        def unreadable(backend: str, name: str) -> str | None:
            raise OSError("network down")
        self.ingress.resolve_model = unreadable
        (blind,) = self.message("/compact sonnet force")
        self.assertIn("查不到 claude 的模型目录", blind.content)

    def test_compact_offers_the_codex_catalogue_on_a_codex_session(self) -> None:
        self.ingress.resolve_model = resolve_from(CATALOGUE)
        self.message("/new codex proj")
        self.state.update_session(
            self.state.resolve_session(stream_id=STREAM, topic="Task one")["id"],
            cli_session_id="018f0001-1111-2222-3333-444455556666",
        )
        (cheap,) = self.message("/compact luna force")
        self.assertEqual(cheap.turn["model_override"], "gpt-6-luna")
        _told, exact = self.message("/compact gpt-5.6-luna force")
        self.assertEqual(exact.turn["model_override"], "gpt-5.6-luna")
        (future,) = self.message("/compact gpt-7-nova force")
        self.assertIn("目录里没有 `gpt-7-nova`", future.content)
        (wrong,) = self.message("/compact sonnet")
        self.assertIn("`luna` / `sol`", wrong.content)
        self.assertIn("线程就会记住它", wrong.content)

    def test_swapping_the_model_on_a_warm_cache_asks_first(self) -> None:
        self.ingress.resolve_model = resolve_from(CATALOGUE)
        import sqlite3

        self.message("/new claude proj")
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        self.state.update_session(
            session["id"], cli_session_id="12345678-1234-4123-8123-123456789abc"
        )
        self.state.enqueue_turn(
            session_id=session["id"], source_message_id=8001, prompt="刚聊过"
        )

        (warned,) = self.message("/compact sonnet")
        self.assertIn("缓存可能还热着", warned.content)
        self.assertIn("缓存保证留 60 分钟", warned.content)
        self.assertIn("force", warned.content)
        self.assertIsInstance(self.message("/compact")[-1], TurnQueued)

        with sqlite3.connect(self.state.path) as connection:
            connection.execute(
                "UPDATE turns SET queued_at = ?, finished_at = ?",
                ("2026-09-01T00:00:00.000+00:00", "2026-09-01T00:00:00.000+00:00"),
            )
        cold = self.message("/compact sonnet")[-1]
        self.assertEqual(cold.turn["model_override"], "claude-sonnet-5-5[1m]")

    def test_a_codex_or_agy_session_used_outside_the_bot_is_warm_too(self) -> None:
        import time as clock
        self.ingress.resolve_model = resolve_from(CATALOGUE)
        thread = "018f0001-1111-2222-3333-444455556666"
        self.message("/new codex proj")
        self.state.update_session(self.state.resolve_session(stream_id=STREAM, topic="Task one")["id"],
                                  cli_session_id=thread)
        rollout = self.settings.codex_home / "sessions" / "2026" / "10" / "27" / f"rollout-2026-10-27T10-00-00-{thread}.jsonl"
        rollout.parent.mkdir(parents=True)
        rollout.write_text("{}\n", encoding="utf-8")
        (warned,) = self.message("/compact luna")
        self.assertIn("缓存可能还热着", warned.content)
        self.assertIn("缓存保证留 30 分钟", warned.content)
        stale = clock.time() - 40 * 60
        os.utime(rollout, (stale, stale))
        self.assertIsInstance(self.message("/compact luna")[-1], TurnQueued)

        self.ingress.resolve_model = None
        conversation = "5b1f0c9e-2d3a-4b5c-8d7e-9f0a1b2c3d4e"
        self.message("/new agy proj", topic="Other")
        self.state.update_session(self.state.resolve_session(stream_id=STREAM, topic="Other")["id"],
                                  cli_session_id=conversation)
        self.agy_conversation(conversation, ["{}"])
        (warned,) = self.message("/compact gemini-3.8-flash", topic="Other")
        self.assertIn("缓存可能还热着", warned.content)

    def test_a_session_does_not_queue_without_limit(self) -> None:
        from coding_wand import ingress as ingress_module

        self.addCleanup(setattr, ingress_module, "MAX_QUEUED", ingress_module.MAX_QUEUED)
        ingress_module.MAX_QUEUED = 2
        self.message("/new claude proj")
        self.state.update_session(
            self.state.resolve_session(stream_id=STREAM, topic="Task one")["id"],
            cli_session_id="12345678-1234-4123-8123-123456789abc",
        )
        self.message("/compact")
        self.message("一")
        (refused,) = self.message("二")
        self.assertIn("已经有 2 项在排队，这条没有收下", refused.content)

    def test_a_message_refused_at_the_queue_cap_leaves_no_attachment_behind(self) -> None:
        from coding_wand import ingress as ingress_module

        self.addCleanup(setattr, ingress_module, "MAX_QUEUED", ingress_module.MAX_QUEUED)
        ingress_module.MAX_QUEUED = 2
        self.message("/new claude proj")
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        self.state.update_session(session["id"], cli_session_id="12345678-1234-4123-8123-123456789abc")
        self.message("/compact")
        self.message("一")
        (refused,) = self.message("二 [a.png](/user_uploads/2/ab/x/a.png)")
        self.assertIn("这条没有收下", refused.content)
        self.assertEqual(self.state.pending_attachments(session["id"]), [])
        self.state.claim_next_turn(1)
        (merged,) = self.message("三 [b.png](/user_uploads/2/cd/y/b.png)")
        self.assertIn("这条已并进去", merged.content)
        self.assertEqual([p["original_name"] for p in self.state.pending_attachments(session["id"])], ["b.png"])

    def test_a_queued_task_cannot_start_without_its_files(self) -> None:
        self.message("/new claude proj")
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        real = self.state.enqueue_turn
        consumed: list[list[str]] = []

        def enqueue_and_claim_at_once(**kwargs):
            result = real(**kwargs)
            claimed = self.state.claim_next_turn(1)
            consumed.append([r["original_name"] for r in self.state.consume_attachments(session["id"], claimed["id"])])
            return result

        self.state.enqueue_turn = enqueue_and_claim_at_once
        self.message("看 [a.png](/user_uploads/2/ab/x/a.png) [b.txt](/user_uploads/2/cd/y/b.txt)")
        self.assertEqual(consumed, [["a.png", "b.txt"]])
        self.assertEqual(self.state.pending_attachments(session["id"]), [])

    def test_a_merged_message_cannot_miss_the_start_of_the_task_it_joins(self) -> None:
        self.message("/new claude proj")
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        self.state.update_session(session["id"], cli_session_id="12345678-1234-4123-8123-123456789abc")
        self.message("/compact")
        self.message("一")
        self.state.claim_next_turn(1)
        real = self.state.merge_into_queued_turn
        consumed: list[list[str]] = []

        def merge_and_claim_at_once(**kwargs):
            result = real(**kwargs)
            running = self.state.get_running_turn(session["id"])
            self.state.finish_turn(running["id"], "done")
            claimed = self.state.claim_next_turn(1)
            consumed.append([r["original_name"] for r in self.state.consume_attachments(session["id"], claimed["id"])])
            return result

        self.state.merge_into_queued_turn = merge_and_claim_at_once
        (merged,) = self.message("二 [a.png](/user_uploads/2/ab/x/a.png)")
        self.assertIn("这条已并进去", merged.content)
        self.assertEqual(consumed, [["a.png"]])
        self.assertEqual(self.state.pending_attachments(session["id"]), [])

    def test_a_turn_waiting_for_a_free_slot_says_so(self) -> None:
        self.message("/new claude proj", topic="A")
        self.message("长任务", topic="A")
        self.state.claim_next_turn(self.settings.max_concurrent_turns)
        self.message("/new claude proj", topic="B")
        (reply, queued) = self.message("另一件事", topic="B")
        self.assertEqual(reply.content, "现在已有 1 个任务在跑（最多同时 1 个），这条排着，有空位自动开始。")
        self.assertEqual(queued.turn["prompt"], "另一件事")

    def test_keepalive_is_off_by_default_and_the_budget_is_optional(self) -> None:
        self.assertEqual(self.message("/keepalive"), (Reply(STREAM, "Task one", UNBOUND_TEXT),))
        (created,) = self.message("/new claude proj")
        self.assertIn("/keepalive on", created.content)
        self.assertIn("/compact sonnet", created.content)

        (status,) = self.message("/keepalive")
        self.assertIn("未开启（新会话默认就是关的）", status.content)
        self.assertEqual(
            self.state.resolve_session(stream_id=STREAM, topic="Task one")["keepalive_on"], 0
        )
        self.assertIn("保温：关", self.message("/status")[0].content)

        (on,) = self.message("/keepalive on")
        self.assertIn("不设上限", on.content)
        self.assertIn("下次保温：", on.content)
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        self.assertEqual((session["keepalive_on"], session["keepalive_hours"]), (1, None))
        self.ingress.settings = replace(self.settings, keepalive_default_hours=8.0)
        (capped,) = self.message("/keepalive on")
        self.assertIn("按默认 8 小时", capped.content)
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        self.assertEqual(session["keepalive_hours"], 8.0)
        self.ingress.settings = self.settings
        self.assertIn("下次保温：", self.message("/keepalive")[0].content)
        self.assertIn("保温：开", self.message("/status")[0].content)

        (off,) = self.message("/keepalive off")
        self.assertIn("保温已关闭", off.content)
        self.assertEqual(
            self.state.resolve_session(stream_id=STREAM, topic="Task one")["keepalive_on"], 0
        )

        (short,) = self.message("/keepalive on 3")
        self.assertIn("3 小时后自动停", short.content)
        self.assertIn("自动停止：", self.message("/keepalive status")[0].content)
        (clamped,) = self.message("/keepalive on 99999")
        self.assertIn(f"{keepalive.MAX_HOURS:g} 小时后自动停", clamped.content)
        (bad,) = self.message("/keepalive on 一会儿")
        self.assertIn("要是个数字", bad.content)

    def test_keepalive_on_for_a_long_idle_session_says_nothing_comes_until_the_next_turn(self) -> None:
        self.message("/new claude proj")
        with self.state.connect() as connection:
            connection.execute(
                "UPDATE sessions SET created_at = '2026-09-01T00:00:00+00:00' WHERE current_topic = 'Task one'"
            )
        (on,) = self.message("/keepalive on")
        self.assertIn("缓存已过期", on.content)
        self.assertIn("再说一句话", on.content)
        self.assertNotIn("下次保温：", on.content)
        self.assertIn("缓存已过期", self.message("/keepalive status")[0].content)

    def test_switching_the_claude_account_says_which_warm_caches_it_leaves_behind(self) -> None:
        accounts = self.settings.claude_accounts_dir
        accounts.mkdir(parents=True, exist_ok=True)
        (accounts / "b.token").write_text("sk-ant-oat01-b\n")
        self.message("/new claude proj")
        self.message("/keepalive on")
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        turn, _ = self.state.enqueue_turn(session_id=session["id"], source_message_id=777, prompt="hi")
        self.state.claim_next_turn(3)
        self.state.update_turn(turn["id"], account="login")
        self.state.finish_turn(turn["id"], "done")
        self.state.update_turn(turn["id"], actual_model="claude-opus-5")
        self.state.update_session(session["id"], cli_session_id="5d1a3e57-1111-4222-8333-944455556666")
        (reply,) = self.message("/account b")
        self.assertIn("1 个开着保温的 Claude 会话的缓存在别的账号上", reply.content)
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        self.assertIsNone(session["keepalive_paused"])
        (again,) = self.message("/account b")
        self.assertNotIn("别的账号", again.content)
        (back,) = self.message("/account login")
        self.assertNotIn("别的账号", back.content)

    def test_keepalive_status_shows_a_pause_and_on_clears_it(self) -> None:
        self.message("/new claude proj")
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        self.state.update_session(session["id"], keepalive_on=1, keepalive_paused="压缩后缓存要重建", keepalive_misses=1)
        (reply,) = self.message("/keepalive status")
        self.assertIn("已暂停（压缩后缓存要重建）", reply.content)
        self.assertIn("自动恢复", reply.content)
        self.message("/keepalive on")
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        self.assertEqual((session["keepalive_paused"], session["keepalive_misses"]), (None, 0))

    def test_keepalive_is_not_offered_on_antigravity(self) -> None:
        self.message("/new agy proj")
        why = self.message("/keepalive on")[0].content
        self.assertIn("Gemini）的上下文缓存只保留几分钟（5～10 分钟左右）", why)
        self.assertIn("这个后端不提供保温", why)
        for command in ("/keepalive", "/keepalive on", "/keepalive on 3", "/keepalive status", "/keepalive off"):
            (reply,) = self.message(command)
            self.assertEqual(reply.content, why, command)
            session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
            self.assertEqual((session["keepalive_on"], session["keepalive_hours"]), (0, None), command)
        status = self.message("/status")[0].content
        self.assertIn("保温：不提供", status)
        self.assertNotIn("/keepalive on", status)
        self.message("/new claude proj", topic="B")
        (on,) = self.message("/keepalive on", topic="B")
        self.assertIn("保温已开启", on.content)
        self.assertIsNone(keepalive.unavailable("claude"))
        self.assertIsNone(keepalive.unavailable("codex"))

    def test_codex_keepalive_runs_on_its_own_shorter_cadence(self) -> None:
        self.message("/new codex proj")
        (reply,) = self.message("/keepalive on")
        self.assertIn("空闲满 25 分钟", reply.content)
        self.assertEqual(
            self.state.resolve_session(stream_id=STREAM, topic="Task one")["keepalive_on"], 1
        )

    def test_restart_is_a_global_command(self) -> None:
        (action,) = self.message("/restart")
        self.assertEqual(type(action).__name__, "RestartRequested")
        self.assertEqual((action.stream_id, action.topic), (STREAM, "Task one"))

    def test_fork_works_on_both_backends_and_needs_a_native_session(self) -> None:
        self.assertEqual(self.message("/fork"), (Reply(STREAM, "Task one", UNBOUND_TEXT),))
        self.message("/new claude proj")
        (reply,) = self.message("/fork")
        self.assertIn("还没有原生线程", reply.content)
        claude = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        self.state.update_session(claude["id"], cli_session_id="12345678-1234-4123-8123-123456789abc")
        (action,) = self.message("/fork")
        self.assertEqual(type(action).__name__, "ForkRequested")
        self.message("/new codex proj", topic="Codex one")
        (reply,) = self.message("/fork", topic="Codex one")
        self.assertIn("还没有原生线程", reply.content)
        session = self.state.resolve_session(stream_id=STREAM, topic="Codex one")
        self.state.update_session(session["id"], cli_session_id="01900003-0000-7000-8000-000000000011")
        (action,) = self.message("/fork", topic="Codex one")
        self.assertEqual(type(action).__name__, "ForkRequested")
        self.assertEqual(action.session["id"], session["id"])

    def test_stop_cancels_queued_turns_when_nothing_runs(self) -> None:
        self.message("/new claude proj")
        self.state.update_session(
            self.state.resolve_session(stream_id=STREAM, topic="Task one")["id"],
            cli_session_id="12345678-1234-4123-8123-123456789abc",
        )
        (first,) = self.message("/compact")
        (second,) = self.message("task two")
        (stop,) = self.message("/stop")
        self.assertIsInstance(stop, StopRequested)
        self.assertIsNone(stop.turn)
        self.assertEqual([t["id"] for t in stop.cancelled], [first.turn["id"], second.turn["id"]])
        self.assertIsNone(self.state.claim_next_turn(1))
        self.assertEqual(
            self.message("/stop"), (Reply(STREAM, "Task one", "当前没有运行中或排队中的任务。"),)
        )

    def test_a_follow_up_joins_the_task_that_has_not_started_yet(self) -> None:
        self.message("/new claude proj")
        (queued,) = self.message("first task")
        (merged,) = self.message("more details")
        self.assertIn("这条已并进去", merged.content)
        turns = self.state.list_turns(queued.session["id"])
        self.assertEqual(len(turns), 1)
        self.assertEqual(turns[0]["prompt"], "first task\n\nmore details")
        self.assertEqual(self.message("more details", message_id=self.last_message_id),
                         (Ignored("input already merged"),))
        self.assertEqual(self.state.get_turn(queued.turn["id"])["prompt"], "first task\n\nmore details")
        self.state.claim_next_turn(1)
        (live,) = self.message("and one more")
        self.assertIsInstance(live, TurnInput)
        self.assertEqual(self.state.get_turn(queued.turn["id"])["prompt"], "first task\n\nmore details")

    def test_follow_up_during_running_turn_becomes_turn_input(self) -> None:
        self.message("/new claude proj")
        (queued,) = self.message("first task")
        self.state.claim_next_turn(1)

        (follow_up,) = self.message("more details")
        self.assertIsInstance(follow_up, TurnInput)
        self.assertEqual(follow_up.turn["id"], queued.turn["id"])
        self.assertEqual(follow_up.input["text"], "more details")
        self.assertEqual(follow_up.input["status"], "reserved")
        self.assertEqual(
            self.message("more details", message_id=self.last_message_id),
            (Ignored("input already recorded"),),
        )
        self.assertEqual(len(self.state.list_turns(queued.session["id"])), 1)

    def test_a_tick_queued_behind_the_running_task_does_not_keep_a_follow_up_from_it(self) -> None:
        self.message("/new claude proj")
        (queued,) = self.message("first task")
        self.state.claim_next_turn(1)
        self.state.enqueue_turn(session_id=queued.session["id"], source_message_id=-77, prompt="tick", kind="tick")

        (follow_up,) = self.message("more details")
        self.assertIsInstance(follow_up, TurnInput)
        self.assertEqual(follow_up.turn["id"], queued.turn["id"])
        self.state.enqueue_turn(session_id=queued.session["id"], source_message_id=-78, prompt="another task")
        actions = self.message("and this")
        self.assertFalse(any(isinstance(action, TurnInput) for action in actions), actions)

    def test_follow_up_during_compaction_is_queued_not_fed(self) -> None:
        self.message("/new claude proj")
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        self.state.update_session(session["id"], cli_session_id="11111111-2222-4333-8444-555555555555")
        (compact,) = self.message("/compact")
        self.assertIsInstance(compact, TurnQueued)
        self.state.claim_next_turn(1)

        reply, queued = self.message("next task")
        self.assertIsInstance(reply, Reply)
        self.assertIn("压缩完成后执行", reply.content)
        self.assertIsInstance(queued, TurnQueued)
        self.assertEqual(queued.turn["status"], "queued")
        self.assertEqual(queued.turn["prompt"], "next task")
        turns = self.state.list_turns(session["id"])
        self.assertEqual([t["prompt"] for t in turns], ["/compact", "next task"])
        self.assertIsNone(self.state.claim_next_turn(1))

    def test_uploads_are_recorded_and_wait_for_text(self) -> None:
        self.message("/new claude proj")
        session = self.state.resolve_session(stream_id=STREAM, topic="task one")
        (reply,) = self.message("[shot.png](/user_uploads/2/ab/xYz/shot.png)")
        self.assertIsInstance(reply, Reply)
        self.assertIn("已收到附件 shot.png；2 分钟内没有文字就单独作为一条任务交给 Claude Code", reply.content)
        pending = self.state.pending_attachments(session["id"])
        self.assertEqual([(p["original_name"], p["remote_path"], p["status"]) for p in pending],
                         [("shot.png", "/user_uploads/2/ab/xYz/shot.png", "pending")])
        self.assertTrue(pending[0]["local_path"].startswith(str(self.settings.attachments_dir / "inbound" / session["id"])))
        self.assertEqual(self.state.session_for_message(self.last_message_id)["id"], session["id"])
        self.assertEqual(len(self.state.list_turns(session["id"])), 0)
        (status,) = self.message("/status")
        self.assertIn("待送附件：1 个（shot.png）", status.content)

        (queued,) = self.message("看图修 bug [log.txt](/user_uploads/2/cd/Q/log.txt)")
        self.assertIsInstance(queued, TurnQueued)
        self.assertEqual(queued.turn["prompt"], "看图修 bug")
        self.assertEqual([p["original_name"] for p in self.state.pending_attachments(session["id"])], ["shot.png", "log.txt"])

    def test_absolute_links_to_our_own_server_are_uploads_too(self) -> None:
        self.ingress.server_url = "https://chat.example.test"
        self.message("/new claude proj")
        session = self.state.resolve_session(stream_id=STREAM, topic="task one")
        (reply,) = self.message("https://Chat.Example.test/user_uploads/2/ab/x/%E5%9B%BE.png")
        self.assertIn("已收到附件 图.png；", reply.content)
        (queued,) = self.message(
            "对比 [a.txt](http://chat.example.test/user_uploads/2/cd/y/a.txt) 和 [b.txt](/user_uploads/2/ef/z/b.txt)，"
            "再看 https://chat.example.test/user_uploads/2/cd/y/a.txt 与 https://other.example.test/user_uploads/2/gh/w/c.txt"
        )
        self.assertEqual(queued.turn["prompt"], "对比  和 ，再看  与 https://other.example.test/user_uploads/2/gh/w/c.txt")
        pending = self.state.pending_attachments(session["id"])
        self.assertEqual([(p["original_name"], p["remote_path"]) for p in pending], [
            ("图.png", "/user_uploads/2/ab/x/%E5%9B%BE.png"),
            ("a.txt", "/user_uploads/2/cd/y/a.txt"),
            ("b.txt", "/user_uploads/2/ef/z/b.txt"),
        ])

    def test_attachments_alone_during_a_running_task_go_to_it(self) -> None:
        self.message("/new claude proj")
        (queued,) = self.message("first task")
        self.state.claim_next_turn(1)
        (live,) = self.message("[shot.png](/user_uploads/2/ab/xYz/shot.png)")
        self.assertIsInstance(live, TurnInput)
        self.assertEqual(live.turn["id"], queued.turn["id"])
        self.assertEqual(live.input["text"], "（这条消息只有附件，没有文字。）")
        self.assertEqual([p["original_name"] for p in self.state.pending_attachments(queued.session["id"])], ["shot.png"])
        self.assertEqual(self.message("[shot.png](/user_uploads/2/ab/xYz/shot.png)", message_id=self.last_message_id),
                         (Ignored("input already recorded"),))
        cli_id = "11111111-2222-4333-8444-555555555556"
        self.state.update_session(queued.session["id"], cli_session_id=cli_id)
        writer = TranscriptWriter(self.settings.claude_home / "projects" / "-x" / f"{cli_id}.jsonl")
        writer.user("hi"); writer.answer("hello")
        _told, compacting = self.message("/compact")
        self.assertIsInstance(compacting, TurnQueued)
        (reply,) = self.message("[more.png](/user_uploads/2/ab/xYz/more.png)")
        self.assertIsInstance(reply, Reply)
        self.assertIn("已收到附件 more.png，会随下一条开始的任务一起交给 Claude Code。", reply.content)
        self.assertEqual(len(self.state.list_turns(queued.session["id"])), 2)

    def test_send_validates_path_and_returns_action(self) -> None:
        self.message("/new claude proj")
        (reply,) = self.message("/send")
        self.assertIn("用法", reply.content)
        (reply,) = self.message("/send nope.txt")
        self.assertIn("文件不存在", reply.content)
        (reply,) = self.message("/send ../escape/secret.txt")
        self.assertIn("只能发送", reply.content)
        (reply,) = self.message("/send /etc/passwd")
        self.assertIn("只能发送", reply.content)
        target = self.workspace / "proj" / "out.txt"
        target.write_text("data")
        (action,) = self.message("/send out.txt")
        self.assertIsInstance(action, SendFile)
        self.assertEqual(action.path, self.real("proj", "out.txt"))
        self.assertEqual(action.caption, "`out.txt`（4 B）")
        (action,) = self.message(f"/send `{target}`")
        self.assertIsInstance(action, SendFile)

    def test_send_reads_the_upload_limit_set_at_startup(self) -> None:
        from coding_wand import attachments
        self.addCleanup(setattr, attachments, "MAX_UPLOAD_BYTES", attachments.MAX_UPLOAD_BYTES)
        attachments.MAX_UPLOAD_BYTES = 1024 * 1024
        self.message("/new claude proj")
        (self.workspace / "proj" / "big.bin").write_bytes(b"\0" * (2 * 1024 * 1024))
        (reply,) = self.message("/send big.bin")
        self.assertIn("文件过大（2.0 MB），单个上限 1 MB。", reply.content)

    def test_parity_commands(self) -> None:
        self.assertEqual(self.message("/usage", message_id=7001), (UsageRequested(STREAM, "Task one", message_id=7001),))
        self.message("/new claude proj")
        session = self.state.resolve_session(stream_id=STREAM, topic="task one")
        (reply,) = self.message("/context")
        self.assertIn("尚无上下文数据", reply.content)
        self.state.update_session(session["id"], context_used=150_000, context_window=200_000,
                                  context_at="2026-09-07T00:00:00+00:00")
        (reply,) = self.message("/context")
        self.assertIn("150,000 / 167,000 tokens（已用 89.8%，剩余 17,000）", reply.content)
        self.assertIn("建议现在 `/compact`", reply.content)
        (status,) = self.message("/status")
        self.assertIn("上下文：150,000 / 167,000 tokens（89.8%）", status.content)

        (reply,) = self.message("/compact")
        self.assertIn("无需压缩", reply.content)
        cli_id = "11111111-2222-4333-8444-555555555555"
        self.state.update_session(session["id"], cli_session_id=cli_id)
        writer = TranscriptWriter(self.settings.claude_home / "projects" / "-x" / f"{cli_id}.jsonl")
        writer.user("hi"); writer.answer("hello")
        (queued,) = self.message("/compact")
        self.assertIsInstance(queued, TurnQueued)
        self.assertEqual(queued.turn["prompt"], COMPACT_PROMPT)
        self.state.claim_next_turn(1)
        told, queued = self.message("/compact sonnet force")
        self.assertIn("压缩排在它们后面", told.content)
        self.assertIsInstance(queued, TurnQueued)

        (reply,) = self.message("/rename   新的  名字 ")
        self.assertEqual(reply.content, "会话已改名为「新的 名字」。")
        self.assertEqual(self.state.get_session(session["id"])["display_name"], "新的 名字")
        last = writer.path.read_text(encoding="utf-8").splitlines()[-1]
        self.assertIn('"type": "custom-title"', last)
        self.assertIn('"customTitle": "新的 名字"', last)
        (status,) = self.message("/status")
        self.assertTrue(status.content.startswith("名称：新的 名字\n"))

        (reply,) = self.message("/discard")
        self.assertEqual(reply.content, "没有待送的附件。")
        self.message("[a.png](/user_uploads/2/ab/x/a.png)")
        (reply,) = self.message("/discard")
        self.assertEqual(reply.content, "已放弃 1 个待送附件；文件仍保留在服务器。")
        self.assertEqual(self.state.pending_attachments(session["id"]), [])

        (closed,) = self.message("/close")
        self.assertIsInstance(closed, CloseRequested)
        self.assertEqual(closed.running_turn["prompt"], COMPACT_PROMPT)
        self.assertEqual(self.message("/status"), (Reply(STREAM, "Task one", UNBOUND_TEXT),))
        self.assertEqual(self.state.get_session(session["id"])["status"], "stopped")
        (reply,) = self.message("/new claude proj")
        self.assertIn("已新建 claude 会话", reply.content)

    def test_model_command_sets_and_clears_override(self) -> None:
        self.assertEqual(self.message("/model"), (Reply(STREAM, "Task one", UNBOUND_TEXT),))
        self.message("/new claude proj")
        (shown,) = self.message("/model")
        self.assertEqual((type(shown).__name__, shown.kind, shown.value), ("CatalogRequested", "model", None))
        (set_action,) = self.message("/model claude-opus-5[1m]")
        self.assertEqual((set_action.kind, set_action.value), ("model", "claude-opus-5[1m]"))
        self.assertIsNone(
            self.state.resolve_session(stream_id=STREAM, topic="Task one")["model_override"],
        )
        (bad,) = self.message("/model ../etc")
        self.assertIn("格式不正确", bad.content)
        (cleared,) = self.message("/model AUTO")
        self.assertEqual((type(cleared).__name__, cleared.kind, cleared.value), ("CatalogRequested", "model", "auto"))


    def native_session(self, cwd: str, title: str, *, turns: int = 1) -> TranscriptWriter:
        import re, uuid
        slug = re.sub(r"[^A-Za-z0-9]", "-", cwd)
        writer = TranscriptWriter(self.settings.claude_home / "projects" / slug / f"{uuid.uuid4()}.jsonl", cwd=cwd)
        writer.title(title)
        for index in range(turns):
            writer.user(f"IDE 问题 {index}")
            writer.answer(f"IDE 回答 {index}", model="claude-opus-5[1m]")
        return writer

    def test_sessions_lists_workspace_transcripts_newest_first(self) -> None:
        old = self.native_session(self.real("proj"), "旧会话")
        import time
        time.sleep(0.01)
        new = self.native_session(self.real(), "新会话", turns=2)
        self.native_session(str(Path(self.temporary.name) / "outside"), "外部会话")
        import os
        os.link(old.path, self.settings.claude_home / "projects" / old.path.parent.name.replace("-proj", "") / old.path.name)
        (reply,) = self.message("/sessions claude 5")
        self.assertIn("最近 2 个 Claude Code 会话", reply.content)
        self.assertEqual(reply.content.count(old.session_id), 1)
        self.assertLess(reply.content.index(new.session_id), reply.content.index(old.session_id))
        self.assertIn("新会话", reply.content)
        self.assertNotIn("外部会话", reply.content)
        self.assertIn("2 轮", reply.content)
        (none,) = self.message("/sessions codex")
        self.assertIn("没有找到 Codex 会话", none.content)
        (usage,) = self.message("/sessions gemini")
        self.assertIn("用法", usage.content)

    def test_sessions_says_wand_of_the_bots_own_records_and_nothing_of_what_they_are_called(self) -> None:
        for number, entrypoint in enumerate(("coding-wand", "coding-wand-console", "claude-vscode")):
            writer = self.native_session(self.real("proj"), f"会话{number}")
            writer.path.write_text(writer.path.read_text(encoding="utf-8").replace('"claude-vscode"', f'"{entrypoint}"')
                                   .replace('"cli"', f'"{entrypoint}"'), encoding="utf-8")
        (reply,) = self.message("/sessions claude 5")
        self.assertEqual((reply.content.count(" · Wand · "), reply.content.count(" · VS Code · ")), (2, 1), reply.content)
        self.assertNotIn("coding-wand", reply.content)

    def test_sessions_leaves_a_workers_session_out_and_attach_by_its_id_still_takes_it(self) -> None:
        from coding_wand import workers
        mine = self.native_session(self.real("proj"), "我的会话")
        slug = mine.path.parent
        worker = TranscriptWriter(slug / "0b7c5c1e-1111-4222-8333-444455556666.jsonl", cwd=self.real("proj"))
        worker.user(workers.first_frame(asker="甲", number=1, brief="/a/brief.md", report="/a/report.md"))
        worker.answer("写好了。", model="claude-opus-5[1m]")
        (reply,) = self.message("/sessions claude 5")
        self.assertIn(mine.session_id, reply.content)
        self.assertNotIn(worker.session_id, reply.content)
        self.message(f"/attach claude {worker.session_id}", topic="点名要它")
        self.assertEqual(self.state.resolve_session(stream_id=STREAM, topic="点名要它")["cli_session_id"], worker.session_id)

    def test_sessions_lists_the_others_when_one_record_cannot_be_read(self) -> None:
        from unittest import mock
        from coding_wand import ingress as ingress_module
        good = self.native_session(self.real(), "好会话")
        odd = self.native_session(self.real(), "怪会话")
        odd._write({"type": "assistant", "parentUuid": {}})
        (reply,) = self.message("/sessions claude 5")
        self.assertIn(good.session_id, reply.content)
        self.assertIn(odd.session_id, reply.content)
        real = ingress_module.read_transcript

        def reader(path: Path):
            if path.stem == odd.session_id:
                raise TypeError("a shape no reader knows")
            return real(path)

        with mock.patch.object(ingress_module, "read_transcript", side_effect=reader), \
                self.assertLogs(ingress_module.log, "WARNING"):
            (reply,) = self.message("/sessions claude 5")
        self.assertIn(good.session_id, reply.content)
        self.assertNotIn(odd.session_id, reply.content)

    def test_recap_shows_recent_turns_without_moving_the_cursor(self) -> None:
        self.message("/new claude proj")
        (reply,) = self.message("/recap")
        self.assertIn("还没有原生对话记录", reply.content)
        session = self.state.resolve_session(stream_id=STREAM, topic="task one")
        cli_id = "11111111-2222-4333-8444-555555555555"
        self.state.update_session(session["id"], cli_session_id=cli_id, sync_cursor="x")
        writer = TranscriptWriter(self.settings.claude_home / "projects" / "-x" / f"{cli_id}.jsonl")
        for i in range(3):
            writer.user(f"问题{i}"); writer.answer(f"回答{i} " + "长" * 2000)
        writer.user("进行中的问题")
        (reply,) = self.message("/recap 2")
        self.assertTrue(reply.content.startswith("最近 2 轮回顾（共 3 轮完成，另有 1 轮进行中）："))
        self.assertIn("**你**：问题1", reply.content)
        self.assertIn("**你**：问题2", reply.content)
        self.assertNotIn("问题0", reply.content)
        self.assertIn("…（共 2004 字）", reply.content)
        self.assertEqual(self.state.get_session(session["id"])["sync_cursor"], "x")
        (reply,) = self.message("/recap 9")
        self.assertTrue(reply.content.startswith("最近 3 轮回顾"))

    def test_recap_reads_an_unchanged_record_once_and_a_changed_one_anew(self) -> None:
        from unittest import mock
        from coding_wand import native_sync
        self.message("/new claude proj")
        session = self.state.resolve_session(stream_id=STREAM, topic="task one")
        cli_id = "21111111-2222-4333-8444-555555555555"
        self.state.update_session(session["id"], cli_session_id=cli_id)
        writer = TranscriptWriter(self.settings.claude_home / "projects" / "-x" / f"{cli_id}.jsonl")
        writer.user("问题0"); writer.answer("回答0")
        with mock.patch.object(native_sync, "read_transcript", wraps=native_sync.read_transcript) as reads:
            (first,) = self.message("/recap")
            (again,) = self.message("/recap")
            self.assertEqual(reads.call_count, 1)
            self.assertEqual(first.content, again.content)
            writer.user("问题1"); writer.answer("回答1")
            (changed,) = self.message("/recap")
            self.assertEqual(reads.call_count, 2)
        self.assertIn("**你**：问题1", changed.content)

    def test_diff_takes_minus_n_as_rewind_does_and_nothing_else(self) -> None:
        from coding_wand.ingress import HELP_TEXT, DiffRequested
        (unbound,) = self.message("/diff")
        self.assertIn("未绑定会话", unbound.content)
        self.message("/new claude proj")
        (last,) = self.message("/diff")
        self.assertIsInstance(last, DiffRequested)
        self.assertEqual(last.back, 0)
        (earlier,) = self.message("/diff -2")
        self.assertEqual(earlier.back, 2)
        for wrong in ("/diff 预览", "/diff notes.txt", "/diff -1 -2"):
            (usage,) = self.message(wrong)
            self.assertIn("用法：`/diff`", usage.content, wrong)
        self.assertIn("- `/diff [-N]`：", HELP_TEXT)

    def test_help_names_the_workers_account_in_the_form_the_command_takes(self) -> None:
        from coding_wand.ingress import HELP_TEXT
        (line,) = [entry for entry in HELP_TEXT.splitlines() if entry.startswith("- `/account [标签]`")]
        self.assertIn("`/account worker <标签>`", line)
        self.assertIn("`/account worker off`", line)
        with i18n.use("en"):
            (english,) = [entry for entry in tr(HELP_TEXT).splitlines() if entry.startswith("- `/account [label]`")]
        self.assertIn("`/account worker <label>`", english)
        self.assertIn("`/account worker off`", english)
        (off,) = self.message("/account worker off")
        self.assertTrue(off.content.startswith("已取消 worker 的账号指定"), off.content)
        (usage,) = self.message("/account worker")
        self.assertIn("`/account worker <标签>` 指定，`/account worker off` 取消", usage.content)

    def test_attach_binds_existing_session_at_its_tip(self) -> None:
        writer = self.native_session(self.real("proj"), "要绑定的会话", turns=2)
        (bad,) = self.message("/attach claude not-a-uuid")
        self.assertIn("格式不正确", bad.content)
        (missing,) = self.message("/attach claude 00000000-0000-0000-0000-000000000000")
        self.assertIn("没有找到", missing.content)

        (reply,) = self.message(f"/attach claude {writer.session_id.upper()}")
        self.assertIn("已接上 Claude Code 会话「要绑定的会话」", reply.content)
        self.assertIn("**你**：IDE 问题 1", reply.content)
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        self.assertEqual(session["cli_session_id"], writer.session_id)
        self.assertEqual(session["cwd"], self.real("proj"))
        self.assertEqual(session["display_name"], "要绑定的会话")
        self.assertEqual(session["last_model"], "claude-opus-5[1m]")
        self.assertTrue(session["sync_cursor"])

        (again,) = self.message(f"/attach claude {writer.session_id}", topic="Other")
        self.assertIn("已绑定到话题「Task one」", again.content)
        (queued,) = self.message("继续做")
        self.assertIsInstance(queued, TurnQueued)

        outside = self.native_session(str(Path(self.temporary.name) / "outside"), "外部")
        (refused,) = self.message(f"/attach claude {outside.session_id}", topic="Third")
        self.assertIn("不在允许的工作区内", refused.content)

    ATTACH_HINT = "*之后在这里发的话会接着这个会话；在 VS Code、终端或另一端接着聊的内容也会同步到这里。更早的内容用 `/recap 3` 回看。*"

    def test_attach_shows_the_last_exchange_somebody_typed_and_counts_no_tick(self) -> None:
        writer = self.native_session(self.real("proj"), "保温过的会话", turns=2)
        for _ in range(3):
            writer.user(keepalive.PROMPT, entrypoint="coding-wand")
            tip = writer.answer("在", entrypoint="coding-wand")
        (reply,) = self.message(f"/attach claude {writer.session_id}")
        self.assertEqual(reply.content, "\n\n".join((
            f"已接上 Claude Code 会话「保温过的会话」，共 2 轮，目录 `{self.real('proj')}`。",
            "> **你**：IDE 问题 1\n> **Claude Code**：IDE 回答 1",
            self.ATTACH_HINT,
        )))
        self.assertEqual(self.state.resolve_session(stream_id=STREAM, topic="Task one")["sync_cursor"], tip)
        (recap,) = self.message("/recap")
        self.assertIn("共 2 轮完成", recap.content)

    def test_attach_to_a_record_of_ticks_only_has_no_exchange_to_show(self) -> None:
        writer = self.native_session(self.real("proj"), "只有保温", turns=0)
        writer.user(keepalive.PROMPT, entrypoint="coding-wand")
        tip = writer.answer("在", entrypoint="coding-wand")
        (reply,) = self.message(f"/attach claude {writer.session_id}")
        self.assertIn("共 0 轮，", reply.content)
        self.assertIn(f"\n\n（尚无完成的对话）\n\n{self.ATTACH_HINT}", reply.content)
        self.assertNotIn("保温 tick", reply.content)
        self.assertEqual(self.state.resolve_session(stream_id=STREAM, topic="Task one")["sync_cursor"], tip)

    def test_attach_does_not_show_a_background_tasks_notification_as_the_persons_words(self) -> None:
        writer = self.native_session(self.real("proj"), "后台任务", turns=1)
        writer._write({"type": "user", "isSidechain": False, "entrypoint": "claude-vscode", "cwd": writer.cwd,
                       "origin": {"kind": "task-notification"},
                       "message": {"role": "user", "content": "<task-notification><task-id>x1</task-id></task-notification>"}})
        tip = writer.answer("后台任务跑完了")
        writer.user("还没答的")
        (reply,) = self.message(f"/attach claude {writer.session_id}")
        self.assertIn("\n\n> **你**：IDE 问题 0\n> **Claude Code**：IDE 回答 0\n\n", reply.content)
        self.assertTrue(reply.content.endswith(f"\n\n{self.ATTACH_HINT}\n\n注意：该会话在 VS Code 侧似乎还有一轮未结束。"), reply.content)
        self.assertEqual(self.state.resolve_session(stream_id=STREAM, topic="Task one")["sync_cursor"], tip)

    def test_attach_names_the_other_side_when_another_bot_has_a_turn_open(self) -> None:
        writer = self.native_session(self.real("proj"), "两边都接", turns=1)
        writer.user("魔杖里还没答的", entrypoint="coding-wand-console")
        (reply,) = self.message(f"/attach claude {writer.session_id}")
        self.assertTrue(reply.content.endswith(f"\n\n{self.ATTACH_HINT}\n\n注意：该会话在另一端似乎还有一轮未结束。"), reply.content)

    def test_account_lists_and_switches_the_bot_login(self) -> None:
        import os
        accounts = self.settings.claude_accounts_dir
        accounts.mkdir()
        (accounts / "b.token").write_text("sk-ant-oat01-test\n")
        os.chmod(accounts / "b.token", 0o600)
        (shown,) = self.message("/account", topic="")
        self.assertIn("- `login`（当前）：尚未观测", shown.content)
        self.assertIn("- `b`：尚未观测", shown.content)
        (bad,) = self.message("/account nope")
        self.assertIn("没有这个账号；可用：`login`、`b`", bad.content)
        (switched,) = self.message("/account B")
        self.assertIn("下一条 Claude 任务起使用账号 `b`", switched.content)
        self.assertEqual((self.settings.state_dir / "claude-account").read_text(), "b\n")
        self.state.record_usage(model="claude-fable-5-1", account="b", windows={
            "five_hour": {"utilization": 0.42, "resetsAt": 1788738000}, "seven_day": {"utilization": 0.07},
        })
        (shown,) = self.message("/account")
        self.assertIn("- `b`（当前）：5 小时 42%、7 天 7%（观测 ", shown.content)
        self.assertIn("- `login`：尚未观测", shown.content)
        (accounts / "b.token").unlink()
        (shown,) = self.message("/account")
        self.assertIn("- `b`（当前）（令牌文件读不到）", shown.content)
        self.assertIn("⚠️ 当前账号 `b` 的令牌文件读不到，下一条 Claude 任务会直接失败", shown.content)
        (back,) = self.message("/account login")
        self.assertIn("使用账号 `login`", back.content)
        self.assertNotIn("个 Claude 任务在跑", back.content)

    def test_switching_the_account_names_the_turn_that_keeps_the_old_one(self) -> None:
        import os
        accounts = self.settings.claude_accounts_dir
        accounts.mkdir()
        (accounts / "b.token").write_text("sk-ant-oat01-test\n")
        os.chmod(accounts / "b.token", 0o600)
        session = self.state.create_session(
            owner_user_id=USER, stream_id=STREAM, topic="Task one",
            created_by_message_id=1, backend="claude", cwd=str(self.real("proj")),
            display_name="项目甲",
        )
        turn, _ = self.state.enqueue_turn(session_id=session["id"], source_message_id=2, prompt="跑")
        self.state.claim_next_turn(2)
        (switched,) = self.message("/account b")
        self.assertIn("1 个 Claude 任务在跑（`项目甲`），它会在账号 `login` 上跑完", switched.content)
        self.state.finish_turn(turn["id"], "done", final_text="ok")
        (again,) = self.message("/account login")
        self.assertNotIn("个 Claude 任务在跑", again.content)

    def test_switching_the_account_names_the_account_each_running_turn_started_with(self) -> None:
        import os
        accounts = self.settings.claude_accounts_dir
        accounts.mkdir()
        for label in ("a", "b", "c"):
            (accounts / f"{label}.token").write_text("sk-ant-oat01-test\n")
            os.chmod(accounts / f"{label}.token", 0o600)
        self.message("/account b")
        turns = []
        for topic, name in (("Task one", "主会话"), ("🧰 零活", "零活")):
            session = self.state.create_session(
                owner_user_id=USER, stream_id=STREAM, topic=topic,
                created_by_message_id=len(turns) + 1, backend="claude", cwd=str(self.real("proj")), display_name=name,
            )
            turn, _ = self.state.enqueue_turn(session_id=session["id"], source_message_id=len(turns) + 10, prompt="跑")
            turns.append(turn)
        self.state.claim_next_turn(2)
        self.state.claim_next_turn(2)
        self.state.update_turn(turns[1]["id"], account="a")
        (switched,) = self.message("/account c")
        self.assertIn("2 个 Claude 任务在跑（`主会话`（账号 `b`）、`零活`（账号 `a`）），各自在括号里的账号上跑完", switched.content)
        self.state.finish_turn(turns[0]["id"], "done", final_text="ok")
        (again,) = self.message("/account b")
        self.assertIn("1 个 Claude 任务在跑（`零活`），它会在账号 `a` 上跑完", again.content)

    def test_closed_session_can_be_attached_again(self) -> None:
        writer = self.native_session(self.real("proj"), "关掉再接上", turns=1)
        (reply,) = self.message(f"/attach claude {writer.session_id}")
        self.assertIn("已接上 Claude Code 会话「关掉再接上」", reply.content)
        first = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        (closed,) = self.message("/close")
        self.assertIsInstance(closed, CloseRequested)
        (reply,) = self.message(f"/attach claude {writer.session_id}")
        self.assertIn("已接上 Claude Code 会话「关掉再接上」", reply.content)
        second = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(second["cli_session_id"], writer.session_id)
        self.assertEqual(self.state.get_session(first["id"])["status"], "stopped")
        self.message("/close")
        (reply,) = self.message(f"/attach claude {writer.session_id}", topic="Other")
        self.assertIn("已接上 Claude Code 会话「关掉再接上」", reply.content)
        self.assertEqual(self.message("/status"), (Reply(STREAM, "Task one", UNBOUND_TEXT),))
        (dup,) = self.message(f"/attach claude {writer.session_id}", topic="Third")
        self.assertIn("已绑定到话题「Other」", dup.content)


    def test_rename_follows_creation_message_and_ignores_other_edits(self) -> None:
        self.message("/new claude proj")
        creation_id = self.last_message_id
        session_id = self.state.resolve_session(stream_id=STREAM, topic="Task one")["id"]

        self.assertEqual(
            self.update([creation_id], actor=BOT, subject="Nope"),
            (Ignored("actor is not allowlisted"),),
        )
        self.assertEqual(
            self.update([creation_id], content="edited"), (Ignored("content edit"),)
        )
        self.assertEqual(
            self.update([9999], subject="Other"), (Ignored("no bound message moved"),)
        )

        self.assertEqual(
            self.update([creation_id, 555], subject="Renamed"),
            (SessionRebound(session_id, STREAM, "Renamed"), Reply(STREAM, "Renamed", "会话已改名为「Renamed」。")),
        )
        self.assertEqual(self.state.get_session(session_id)["display_name"], "Renamed")
        self.assertIsNone(self.state.resolve_session(stream_id=STREAM, topic="Task one"))
        self.assertEqual(
            self.state.resolve_session(stream_id=STREAM, topic="renamed")["id"], session_id
        )
        (queued,) = self.message("continue", topic="Renamed")
        self.assertEqual(queued.session["id"], session_id)

    def test_resolving_a_topic_keeps_the_name_and_a_codex_rename_reaches_the_thread(self) -> None:
        self.message("/new codex", topic="整理")
        creation_id = self.last_message_id
        session_id = self.state.resolve_session(stream_id=STREAM, topic="整理")["id"]
        self.assertEqual(self.update([creation_id], subject="✔ 整理"), (SessionRebound(session_id, STREAM, "✔ 整理"),))
        self.assertEqual(self.state.get_session(session_id)["display_name"], "整理")
        self.state.update_session(session_id, cli_session_id="thread-1")
        rebound, renamed = self.update([creation_id], subject="✔ 小助手")
        self.assertEqual(rebound, SessionRebound(session_id, STREAM, "✔ 小助手"))
        self.assertIsInstance(renamed, RenameRequested)
        self.assertEqual((renamed.name, renamed.session["current_topic"]), ("小助手", "✔ 小助手"))
        self.assertEqual(self.state.get_session(session_id)["display_name"], "小助手")

    def test_resolving_a_topic_leaves_a_custom_session_name_alone(self) -> None:
        self.message("/new claude proj", topic="整理")
        creation_id = self.last_message_id
        session_id = self.state.resolve_session(stream_id=STREAM, topic="整理")["id"]
        self.message("/rename foo", topic="整理")
        self.assertEqual(self.state.get_session(session_id)["display_name"], "foo")
        self.assertEqual(self.update([creation_id], subject="✔ 整理"), (SessionRebound(session_id, STREAM, "✔ 整理"),))
        self.assertEqual(self.state.get_session(session_id)["display_name"], "foo")
        self.assertEqual(self.update([creation_id], subject="整理"), (SessionRebound(session_id, STREAM, "整理"),))
        self.assertEqual(self.state.get_session(session_id)["display_name"], "foo")
        self.update([creation_id], subject="小助手")
        self.assertEqual(self.state.get_session(session_id)["display_name"], "小助手")

    def test_stream_move_keeps_topic_and_conflicts_are_reported(self) -> None:
        self.message("/new claude proj", topic="A")
        creation_a = self.last_message_id
        self.message("/new codex", topic="B")
        self.ingress.policy = AccessPolicy(self.settings.allowed_user_ids, frozenset({STREAM, 7}))
        self.ingress.private_stream_ids = frozenset({STREAM, 7})

        (moved,) = self.update([creation_a], new_stream=7)
        self.assertEqual(moved, SessionRebound(moved.session_id, 7, "A"))
        self.assertEqual(self.state.get_session(moved.session_id)["stream_id"], 7)

        (conflict,) = self.update([creation_a], stream=7, new_stream=STREAM, subject="B")
        self.assertEqual(conflict.stream_id, STREAM)
        self.assertEqual(conflict.topic, "B")
        self.assertIn("已绑定另一会话", conflict.content)
        self.assertEqual(self.state.get_session(moved.session_id)["current_topic"], "A")

    def test_a_move_into_a_channel_the_bot_does_not_serve_is_not_followed(self) -> None:
        self.message("/new claude proj", topic="A")
        creation = self.last_message_id
        session_id = self.state.resolve_session(stream_id=STREAM, topic="A")["id"]
        self.ingress.policy = AccessPolicy(self.settings.allowed_user_ids, frozenset({STREAM, 7}))
        self.ingress.private_stream_ids = frozenset({STREAM, 6})
        for stream, reason in ((6, "channel is not allowlisted"), (7, "channel is not private")):
            with self.assertLogs("coding_wand.ingress", "WARNING"):
                self.assertEqual(self.update([creation], new_stream=stream, subject="B"), (Ignored(reason),))
            session = self.state.get_session(session_id)
            self.assertEqual((session["stream_id"], session["current_topic"]), (STREAM, "A"))
        self.assertEqual(self.update([creation], subject="B")[0], SessionRebound(session_id, STREAM, "B"))


    def agy_conversation(self, conversation_id: str, lines: list[str], *, mtime: float | None = None) -> Path:
        path = self.settings.antigravity_home / "brain" / conversation_id / ".system_generated" / "logs" / "transcript_full.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def test_new_takes_the_alias_and_leaves_the_conversation_id_to_the_runner(self) -> None:
        (reply,) = self.message("/new agy proj")
        self.assertIn("已新建 antigravity 会话", reply.content)
        self.assertIn("`/compact gemini-4-hydrogen`", reply.content)
        self.assertIn("这个后端不提供保温", reply.content)
        self.assertNotIn("25 分钟", reply.content)
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        self.assertEqual((session["backend"], session["cwd"], session["cli_session_id"]), ("antigravity", self.real("proj"), None))
        (reply,) = self.message("/new Antigravity", topic="Other")
        self.assertIn("已新建 antigravity 会话", reply.content)
        (usage,) = self.message("/new gemini", topic="Third")
        self.assertIn("用法：`/new <claude|codex|antigravity> [目录]`（`agy` 是 antigravity 的简写）", usage.content)

    def test_help_and_the_unbound_hint_name_all_three_backends(self) -> None:
        (shown,) = self.message("/help")
        for piece in ("`/new <claude|codex|antigravity> [目录]`", "`agy` 是 antigravity 的简写",
                      "`/attach <claude|codex|antigravity> <session-id>`", "Antigravity 会话不能分叉", "Antigravity 会话不能回退",
                      "（Claude、Antigravity；Codex 不分模式）", "只有 Claude 会话有文件备份", "`/upgrade [claude|codex|antigravity] [版本]`",
                      "`/usage reset` 在 Codex 触顶时", "Bot 跑 Claude 任务用的订阅账号", "Codex 25 分钟",
                      "Antigravity 不提供保温", "Antigravity 只改 Bot 这边的名字"):
            self.assertIn(piece, shown.content)
        self.assertIn("<claude|codex|antigravity>", UNBOUND_TEXT)
        with i18n.use("en"):
            english = tr(HELP_TEXT)
        for piece in ("`/new <claude|codex|antigravity> [dir]`", "`agy` is short for antigravity", "Antigravity sessions can't fork",
                      "(Claude and Antigravity; Codex has no modes)", "`/upgrade [claude|codex|antigravity] [version]`",
                      "It doesn't work with Antigravity, whose cache", "For Antigravity, only the Bot's name for it changes"):
            self.assertIn(piece, english)
        self.assertNotIn("Antigravity 25", english)

    def test_a_backend_this_host_does_not_run_is_refused_up_front(self) -> None:
        self.ingress = Ingress(
            settings=self.settings, state=self.state,
            policy=AccessPolicy(self.settings.allowed_user_ids, self.settings.allowed_stream_ids),
            private_stream_ids=frozenset({STREAM}), bot_user_ids=frozenset({BOT}),
            available_backends=frozenset({"antigravity", "codex"}),
        )
        refusal = "这台机器没有启用 Claude Code，可用的是：`codex` / `antigravity`。"
        (reply,) = self.message("/new claude proj")
        self.assertEqual(reply.content, refusal)
        self.assertIsNone(self.state.resolve_session(stream_id=STREAM, topic="Task one"))
        (reply,) = self.message("/attach claude 11111111-1111-4111-8111-111111111111")
        self.assertEqual(reply.content, refusal)
        (reply,) = self.message("/sessions claude", topic="")
        self.assertEqual(reply.content, refusal)
        (reply,) = self.message("/new")
        self.assertEqual(reply.content, "用法：`/new <codex|antigravity> [目录]`")
        (reply,) = self.message("hello")
        self.assertEqual(reply.content, tr(UNBOUND_TEXT) + "\n这台机器能用的后端：`codex` / `antigravity`。")
        (reply,) = self.message("/help")
        self.assertEqual(reply.content, tr(HELP_TEXT) + "\n这台机器能用的后端：`codex` / `antigravity`。")
        (reply,) = self.message("/account", topic="")
        self.assertEqual(reply.content, "这台机器没有启用 Claude Code；`/account` 只管 Claude 的订阅账号。")
        (reply,) = self.message("/account b", topic="")
        self.assertEqual(reply.content, "这台机器没有启用 Claude Code；`/account` 只管 Claude 的订阅账号。")
        (reply,) = self.message("/new codex proj")
        self.assertIn("已新建 codex 会话", reply.content)
        self.ingress.available_backends = ("claude",)
        (reply,) = self.message("/new agy", topic="Other")
        self.assertEqual(reply.content, "这台机器没有启用 Antigravity，可用的是：`claude`。")
        with i18n.use("en"):
            self.assertEqual(tr("这台机器没有启用 {label}，可用的是：{backends}。", label="Codex", backends="`claude`"),
                             "Codex isn't enabled on this machine. You can use: `claude`.")
        self.ingress.available_backends = ("claude", "codex", "antigravity")
        (reply,) = self.message("/help")
        self.assertEqual(reply.content, tr(HELP_TEXT))

    def test_sessions_lists_conversations_newest_first_without_a_directory_filter(self) -> None:
        (none,) = self.message("/sessions antigravity", topic="")
        self.assertEqual(none.content, "工作区内没有找到 Antigravity 会话。")
        old = "aaaaaaaa-1111-4111-8111-111111111111"
        new = "bbbbbbbb-2222-4222-8222-222222222222"
        self.agy_conversation(old, [agy_user(0, "旧对话的第一句"), agy_step(1, "PLANNER_RESPONSE", "好")], mtime=1_700_000_000)
        self.agy_conversation(new, [agy_user(0, "新对话的第一句"), agy_step(1, "PLANNER_RESPONSE", "好"),
                                    agy_user(2, "再来"), agy_step(3, "PLANNER_RESPONSE", "好的")], mtime=1_700_000_100)
        (reply,) = self.message("/sessions agy", topic="")
        self.assertTrue(reply.content.startswith("最近 2 个 Antigravity 会话（用 `/attach antigravity <session-id>` 绑定）："), reply.content)
        self.assertLess(reply.content.index(new), reply.content.index(old))
        self.assertIn(f"- `{new}`\n  新对话的第一句 · ", reply.content)
        self.assertIn(" · 2 轮", reply.content)
        self.assertNotIn("``", reply.content)
        (one,) = self.message("/sessions antigravity 1", topic="")
        self.assertIn("最近 1 个 Antigravity 会话", one.content)
        self.assertNotIn(old, one.content)
        self.message(f"/attach agy {new}")
        (marked,) = self.message("/sessions antigravity", topic="")
        self.assertIn(f"- `{new}`\n  新对话的第一句 · ", marked.content)
        self.assertIn(" · 2 轮 · 已绑定话题「Task one」", marked.content)

    def test_attach_checks_the_id_and_binds_at_the_workspace_root(self) -> None:
        cid = "0a1b2c3d-1111-4222-8333-444455556666"
        (bad,) = self.message("/attach antigravity not-a-uuid")
        self.assertIn("用 `/sessions antigravity` 查看", bad.content)
        (missing,) = self.message(f"/attach agy {cid}")
        self.assertEqual(missing.content, "没有找到这个 Antigravity 会话。")
        self.agy_conversation(cid, [agy_user(0, "Reply with exactly: pong"), agy_step(1, "PLANNER_RESPONSE", "pong"),
                                    agy_user(2, "再说一遍"), agy_step(3, "PLANNER_RESPONSE", "pong")])
        (reply,) = self.message(f"/attach AGY {cid.upper()}")
        self.assertIn(f"已接上 Antigravity 会话「Reply with exactly: pong」，共 2 轮，目录 `{self.real()}`。（记录里没有工作目录，按工作区根目录绑定；", reply.content)
        self.assertIn("\n\n> **你**：再说一遍\n> **Antigravity**：pong\n\n*", reply.content)
        self.assertNotIn("还有一轮未结束", reply.content)
        self.assertIn("模型：记录里没有，下一轮用 Antigravity 自己的默认模型；要换，先发 `/model <名字>`。", reply.content)
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        self.assertEqual((session["backend"], session["cwd"], session["cli_session_id"]), ("antigravity", self.real(), cid))
        self.assertEqual((session["display_name"], session["sync_cursor"], session["last_model"]), ("Reply with exactly: pong", "step-2", None))
        (again,) = self.message(f"/attach antigravity {cid}", topic="Other")
        self.assertIn("已绑定到话题「Task one」", again.content)
        (queued,) = self.message("继续")
        self.assertIsInstance(queued, TurnQueued)
        open_id = "0a1b2c3d-7777-4888-8999-aaaabbbbcccc"
        self.agy_conversation(open_id, [agy_user(0, "第一问"), agy_step(1, "PLANNER_RESPONSE", "答"), agy_user(2, "还没答的")])
        (flagged,) = self.message(f"/attach agy {open_id}", topic="Third")
        self.assertIn("共 2 轮", flagged.content)
        self.assertIn("注意：该会话在终端侧似乎还有一轮未结束。", flagged.content)
        self.assertNotIn("VS Code 侧", flagged.content)

    def test_status_shows_the_hook_mode_and_what_the_cli_reported(self) -> None:
        import json
        self.message("/new antigravity proj")
        (status,) = self.message("/status")
        self.assertIn("后端：antigravity", status.content)
        self.assertIn("权限：钩子 auto · 一律放行，不询问（只受 agy 自己 settings.json 的 deny 规则约束）（Bot 经 PreToolUse 钩子代答；本会话还没跑过任务，CLI 未报告）", status.content)
        self.assertNotIn("分类器", status.content)
        self.assertIn("保温：不提供", status.content)
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        log = Path(self.temporary.name) / "agy-turn.jsonl"
        log.write_text(json.dumps({"argv": ["agy", "--output-format", "stream-json"], "cwd": self.real("proj")}) + "\n"
                       + json.dumps({"event": "init", "conversation_id": "x", "init": {"cwd": self.real("proj"), "tools": [], "permission_mode": "request-review"}}) + "\n",
                       encoding="utf-8")
        turn, _ = self.state.enqueue_turn(session_id=session["id"], source_message_id=9, prompt="x")
        self.state.claim_next_turn(1)
        self.state.update_turn(turn["id"], raw_log_path=str(log))
        self.state.finish_turn(turn["id"], "done", final_text="ok")
        (status,) = self.message("/status")
        self.assertIn("权限：钩子 auto · 一律放行，不询问（只受 agy 自己 settings.json 的 deny 规则约束）（Bot 经 PreToolUse 钩子代答；CLI 自己的模式 request-review）", status.content)
        acp_log = Path(self.temporary.name) / "agy-acp-turn.jsonl"
        acp_log.write_text("".join(json.dumps(line) + "\n" for line in (
            {"argv": ["agy", "acp"], "cwd": self.real("proj")},
            {"sent": {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}}},
            {"received": {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": 1, "agentCapabilities": {}}}},
            {"sent": {"jsonrpc": "2.0", "id": 2, "method": "session/resume", "params": {"sessionId": "x", "cwd": self.real("proj")}}},
            {"received": {"jsonrpc": "2.0", "id": 2, "result": {
                "sessionId": "x", "modes": {"currentModeId": "default", "availableModes": [{"id": "default", "name": "Default"}]}}}},
        )), encoding="utf-8")
        turn, _ = self.state.enqueue_turn(session_id=session["id"], source_message_id=19, prompt="y")
        self.state.claim_next_turn(1)
        self.state.update_turn(turn["id"], raw_log_path=str(acp_log))
        self.state.finish_turn(turn["id"], "done", final_text="ok")
        (status,) = self.message("/status")
        self.assertIn("（Bot 经 PreToolUse 钩子代答；CLI 自己的模式 default）", status.content)
        self.message("/new claude proj", topic="Other")
        other = self.state.resolve_session(stream_id=STREAM, topic="Other")
        claude_log = Path(self.temporary.name) / "claude-turn.jsonl"
        claude_log.write_text(json.dumps({"type": "system", "subtype": "init", "permissionMode": "acceptEdits"}) + "\n", encoding="utf-8")
        turn, _ = self.state.enqueue_turn(session_id=other["id"], source_message_id=10, prompt="y")
        self.state.claim_next_turn(1)
        self.state.update_turn(turn["id"], raw_log_path=str(claude_log))
        self.state.finish_turn(turn["id"], "done", final_text="ok")
        (status,) = self.message("/status", topic="Other")
        self.assertIn("⚠️ CLI 最近报告 acceptEdits", status.content)

    def test_permission_switches_the_hook_mode_and_codex_stays_refused(self) -> None:
        self.message("/new agy proj")
        (shown,) = self.message("/permission")
        self.assertIn("本会话权限：auto（一律放行，不询问（只受 agy 自己 settings.json 的 deny 规则约束））。", shown.content)
        self.assertNotIn("分类器", shown.content)
        self.assertIn("Claude 和 Antigravity 会话可用；Codex 会话不分模式。", shown.content)
        (switched,) = self.message("/permission 手动")
        self.assertIn("好的，本会话从下一轮起用 manual：", switched.content)
        self.assertNotIn("读不到原来的缓存", switched.content)
        self.assertEqual(self.state.resolve_session(stream_id=STREAM, topic="Task one")["permission_mode"], "manual")
        (same,) = self.message("/permission manual")
        self.assertIn("已经是 manual", same.content)
        (status,) = self.message("/status")
        self.assertIn("权限：钩子 manual · 命令和改文件先在本话题问你（Bot 经 PreToolUse 钩子代答；", status.content)
        self.message("/new codex proj", topic="Other")
        (refused,) = self.message("/permission manual", topic="Other")
        self.assertIn("Codex 会话不分模式", refused.content)
        self.message("/new claude proj", topic="Third")
        (claude,) = self.message("/permission manual", topic="Third")
        self.assertIn("切换后的第一轮读不到原来的缓存", claude.content)
        self.message("/permission auto", topic="Third")
        (claude_auto,) = self.message("/permission", topic="Third")
        self.assertIn("本会话权限：auto（分类器代答，不询问）。", claude_auto.content)

    def test_context_counts_to_the_usable_window(self) -> None:
        self.message("/new claude proj")
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        self.state.update_session(session["id"], context_used=380_000, context_window=1_000_000, autocompact=400_000,
                                  context_at="2030-01-02T00:00:00+00:00")
        (reply,) = self.message("/context")
        self.assertIn("上下文：380,000 / 400,000 tokens（已用 95.0%，剩余 20,000）", reply.content)
        self.assertIn("自动压缩线：`/autocompact` 设的 40 万（模型窗口 1,000,000）", reply.content)
        self.assertIn("建议：建议现在 `/compact`", reply.content)
        (status,) = self.message("/status")
        self.assertIn("上下文：380,000 / 400,000 tokens（95.0%）", status.content)
        self.assertIn("自动压缩：约 40 万 tokens（`/autocompact` 设的）", status.content)
        self.state.update_session(session["id"], context_used=410_000)
        (over,) = self.message("/context")
        self.assertIn("（已用 102.5%，剩余 0）", over.content)
        self.assertIn("建议：下一轮开始时会先自动压缩", over.content)
        self.state.update_session(session["id"], autocompact=None)
        (plain,) = self.message("/context")
        self.assertIn("上下文：410,000 / 967,000 tokens（已用 42.4%，剩余 557,000）", plain.content)
        self.assertIn("自动压缩线：后端默认（模型窗口 1,000,000）", plain.content)
        self.assertIn("建议：暂不需要压缩", plain.content)
        self.assertNotIn("/autocompact", plain.content)
        (status,) = self.message("/status")
        self.assertIn("自动压缩：后端默认，在 967,000 tokens（`/autocompact` 可改）", status.content)

        self.message("/new codex", topic="Codex one")
        codex = self.state.resolve_session(stream_id=STREAM, topic="Codex one")
        self.state.update_session(codex["id"], context_used=208_275, context_window=258_400,
                                  context_at="2030-01-02T00:00:00+00:00")
        (reply,) = self.message("/context", topic="Codex one")
        self.assertIn("上下文：208,275 / 244,800 tokens（已用 85.1%，剩余 36,525）", reply.content)
        self.assertIn("自动压缩线：后端默认（模型窗口 272,000）", reply.content)
        self.assertIn("建议：建议现在 `/compact`", reply.content)
        (status,) = self.message("/status", topic="Codex one")
        self.assertIn("上下文：208,275 / 244,800 tokens（85.1%）", status.content)
        self.state.update_session(codex["id"], autocompact=400_000)
        (reply,) = self.message("/context", topic="Codex one")
        self.assertIn("/ 244,800 tokens", reply.content)
        self.assertIn("自动压缩线：后端默认，`/autocompact` 设的 40 万 超过了它（模型窗口 272,000）", reply.content)
        (status,) = self.message("/status", topic="Codex one")
        self.assertIn("自动压缩：在 244,800 tokens（后端默认；`/autocompact` 设的 40 万 超过了它）", status.content)
        self.state.update_session(codex["id"], context_used=150_000, autocompact=200_000)
        (reply,) = self.message("/context", topic="Codex one")
        self.assertIn("上下文：150,000 / 200,000 tokens（已用 75.0%，剩余 50,000）", reply.content)
        self.assertIn("建议：可以考虑 `/compact`", reply.content)

        self.message("/new agy proj", topic="Agy one")
        agy = self.state.resolve_session(stream_id=STREAM, topic="Agy one")
        self.state.update_session(agy["id"], context_used=513_257, context_window=1_048_576, autocompact=200_000,
                                  context_at="2030-01-02T00:00:00+00:00")
        (reply,) = self.message("/context", topic="Agy one")
        self.assertIn("上下文：513,257 / 1,048,576 tokens（已用 48.9%，剩余 535,319）", reply.content)
        self.assertIn("分母是模型窗口，自动压缩线未知（由 Antigravity 自己定）", reply.content)
        self.assertIn("建议：暂不需要压缩", reply.content)
        self.assertNotIn("/autocompact", reply.content)
        (status,) = self.message("/status", topic="Agy one")
        self.assertIn("上下文：513,257 / 1,048,576 tokens（48.9%，模型窗口，压缩线未知）", status.content)
        self.assertIn("自动压缩：由 Antigravity 自己定，位置未知", status.content)
        self.state.update_session(agy["id"], context_used=362_000, context_limit=512_000)
        (reply,) = self.message("/context", topic="Agy one")
        self.assertIn("上下文：362,000 / 512,000 tokens（已用 70.7%，剩余 150,000）", reply.content)
        self.assertIn("自动压缩线：后端默认（模型窗口 1,048,576）", reply.content)
        self.assertIn("建议：可以考虑 `/compact`", reply.content)
        self.assertNotIn("/autocompact", reply.content)
        (status,) = self.message("/status", topic="Agy one")
        self.assertIn("上下文：362,000 / 512,000 tokens（70.7%）", status.content)
        self.assertIn("自动压缩：后端默认，在 512,000 tokens", status.content)
        self.assertNotIn("可改", status.content)

    def test_context_without_a_window_shows_the_count_only(self) -> None:
        self.message("/new agy proj")
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        (none,) = self.message("/context")
        self.assertIn("尚无上下文数据", none.content)
        self.state.update_session(session["id"], context_used=20_861, context_window=None, context_at="2026-10-23T06:00:00+00:00")
        (reply,) = self.message("/context")
        self.assertIn("上下文：已用 20,861 tokens（后端没有报告窗口大小，算不出百分比）", reply.content)
        self.assertIn("观测时间：", reply.content)
        self.assertNotIn("%", reply.content)
        (status,) = self.message("/status")
        self.assertIn("上下文：已用 20,861 tokens，观测于 ", status.content)
        self.assertNotIn("%", status.content.split("上下文：")[1].splitlines()[0])

    def test_sessions_antigravity_skips_side_question_conversations(self) -> None:
        from coding_wand.codex_runner import SIDE_PROMPT, SIDE_PROMPT_EN
        real = "aaaaaaaa-1111-4111-8111-111111111111"
        side = "bbbbbbbb-2222-4222-8222-222222222222"
        side_en = "cccccccc-3333-4333-8333-333333333333"
        self.agy_conversation(real, [agy_user(0, "正经对话"), agy_step(1, "PLANNER_RESPONSE", "好")], mtime=1_700_000_000)
        self.agy_conversation(side, [agy_user(0, SIDE_PROMPT + "（以下是该会话记录最后 40 行的节选，只供参考。）\n\n…\n\n旁问的问题"),
                                     agy_step(1, "PLANNER_RESPONSE", "旁答")], mtime=1_700_000_100)
        self.agy_conversation(side_en, [agy_user(0, SIDE_PROMPT_EN + "the question"),
                                        agy_step(1, "PLANNER_RESPONSE", "an answer")], mtime=1_700_000_050)
        (reply,) = self.message("/sessions antigravity", topic="")
        self.assertIn("最近 1 个 Antigravity 会话", reply.content)
        self.assertIn(real, reply.content)
        self.assertNotIn(side, reply.content)
        self.assertNotIn(side_en, reply.content)
        (one,) = self.message("/sessions agy 1", topic="")
        self.assertIn(real, one.content)

    def test_restore_and_autocompact_are_refused_with_the_product_name(self) -> None:
        self.message("/new antigravity proj")
        (restore,) = self.message("/restore -1")
        self.assertEqual(restore.content, "Antigravity 没有文件备份，`/restore` 只对 Claude 会话有用。")
        for text in ("/autocompact", "/autocompact 40万", "/autocompact auto"):
            (reply,) = self.message(text)
            self.assertIn("Antigravity 没有这个开关", reply.content)
        self.assertIsNone(self.state.resolve_session(stream_id=STREAM, topic="Task one")["autocompact"])
        self.message("/new codex proj", topic="Other")
        (codex,) = self.message("/restore -1", topic="Other")
        self.assertIn("Codex 没有文件备份", codex.content)

    def test_upgrade_takes_the_alias(self) -> None:
        (requested,) = self.message("/upgrade agy", topic="")
        self.assertIsInstance(requested, UpgradeRequested)
        self.assertEqual((requested.backend, requested.version), ("antigravity", None))
        (requested,) = self.message("/upgrade Antigravity 1.4.7", topic="")
        self.assertEqual((requested.backend, requested.version), ("antigravity", "1.4.7"))
        (usage,) = self.message("/upgrade gemini", topic="")
        self.assertIn("`/upgrade antigravity`（也认 `agy`）", usage.content)

    def test_recap_rename_and_attachments_use_the_product_name(self) -> None:
        cid = "0a1b2c3d-1111-4222-8333-444455556666"
        self.agy_conversation(cid, [agy_user(0, "Reply with exactly: pong"), agy_step(1, "PLANNER_RESPONSE", "pong")])
        self.message("/new agy proj")
        (none,) = self.message("/recap")
        self.assertIn("还没有原生对话记录", none.content)
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        self.state.update_session(session["id"], cli_session_id=cid, sync_cursor="step-1")
        (recap,) = self.message("/recap")
        self.assertIn("**你**：Reply with exactly: pong\n**Antigravity**：pong", recap.content)
        (renamed,) = self.message("/rename 新名字")
        self.assertEqual(renamed.content, "会话已改名为「新名字」；Antigravity 的对话本身不能改名，`agy` 那边仍叫原来的名字。")
        self.assertEqual(self.state.get_session(session["id"])["display_name"], "新名字")
        (ack,) = self.message("[shot.png](/user_uploads/2/ab/xYz/shot.png)")
        self.assertIn("已收到附件 shot.png；2 分钟内没有文字就单独作为一条任务交给 Antigravity，要说明的话现在发文字即可。", ack.content)
        (status,) = self.message("/status")
        self.assertIn("待送附件：1 个（shot.png），随下一条文字交给 Antigravity，2 分钟没有文字就自成一条任务", status.content)

    def test_account_leaves_antigravity_windows_out(self) -> None:
        self.state.record_usage(model=None, account="antigravity", windows={"antigravity_gemini-5h": {"utilization": 0.5}})
        self.state.record_usage(model=None, account="codex", windows={"codex_five_hour": {"utilization": 0.5}})
        (shown,) = self.message("/account", topic="")
        self.assertIn("- `login`（当前）：尚未观测", shown.content)
        self.assertNotIn("antigravity", shown.content)


class BranchArgsTests(unittest.TestCase):
    def test_minus_n_and_preview_are_read_in_any_order(self) -> None:
        from coding_wand.ingress import branch_args
        self.assertEqual(branch_args(" -2 新话题 预览"), (2, True, "新话题"))
        self.assertEqual(branch_args("预览 -3"), (3, True, ""))
        self.assertEqual(branch_args("--dry-run -1 x y"), (1, True, "x y"))
        self.assertEqual(branch_args("新话题"), (0, False, "新话题"))


class SettingLineTests(unittest.TestCase):
    def test_cases(self) -> None:
        from coding_wand.ingress import _setting_line

        self.assertEqual(_setting_line("模型", "claude-opus-5-5[1m]", "claude-opus-5-5", running=False),
                         "模型：claude-opus-5-5[1m]（固定），最近完成的一轮实际相同")
        self.assertEqual(_setting_line("模型", None, "claude-opus-5-5", running=False),
                         "模型：默认；最近完成的一轮实际 claude-opus-5-5")
        self.assertEqual(_setting_line("模型", "sonnet", "claude-opus-5-5", running=True),
                         "模型：下一轮 sonnet（固定）；上一轮（本轮还在跑）实际 claude-opus-5-5")
        self.assertEqual(_setting_line("Effort", "high", "xhigh", running=False),
                         "Effort：下一轮 high（固定）；最近完成的一轮实际 xhigh")
        self.assertEqual(_setting_line("模型", "haiku", None, running=False),
                         "模型：haiku（固定）；最近完成的一轮尚无实际记录")


class ResolveWorkspaceQuotingTests(unittest.TestCase):
    def test_quotes_and_blanks_around_the_path_are_dropped_like_send_does(self) -> None:
        from coding_wand.ingress import WorkspaceError, resolve_workspace
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(os.path.realpath(temporary))
            (root / "proj").mkdir()
            plain = resolve_workspace((root,), str(root / "proj"))
            self.assertEqual(plain, root / "proj")
            for wrapped in (f'"{plain}"', f"'{plain}'", f"`{plain}`", f'  "{plain}" \n', "  proj  ", '"proj"'):
                with self.subTest(wrapped=wrapped):
                    self.assertEqual(resolve_workspace((root,), wrapped), plain)
            self.assertEqual(resolve_workspace((root,), '""'), root)
            self.assertEqual(resolve_workspace((root,), '"proj'), plain)
            (root / "it's").mkdir()
            self.assertEqual(resolve_workspace((root,), "it's"), root / "it's")
            self.assertEqual(resolve_workspace((root,), '"it\'s"'), root / "it's")
            with self.assertRaises(WorkspaceError):
                resolve_workspace((root,), '"nowhere"')


class OpenPlacesTests(unittest.TestCase):

    NOW = 1_800_000_000.0

    def row(self, topic: str, *, stream: int = STREAM, backend: str = "claude", running: int = 0,
            queued: int = 0, minutes: float | None = None, kind: str | None = None) -> dict:
        from datetime import datetime, timezone
        started = (datetime.fromtimestamp(self.NOW - minutes * 60, timezone.utc).isoformat()
                   if minutes is not None else None)
        return {"session_id": topic, "stream_id": stream, "current_topic": topic, "backend": backend,
                "running": running, "queued": queued, "started_at": started,
                "running_kind": kind if running else None}

    def say(self, rows: list, topic: str = "别处", stream_name: str = "") -> str:
        from coding_wand.ingress import open_places
        return open_places(rows, stream_id=STREAM, topic=topic, stream_name=stream_name, now=self.NOW)

    def test_with_the_stream_name_the_topics_are_links_and_this_topic_is_not(self) -> None:
        rows = [self.row("重构登录", queued=1), self.row("写周报", backend="codex", queued=1),
                self.row("x", stream=STREAM + 1, queued=1)]
        self.assertEqual(
            self.say(rows, topic="写周报", stream_name="项目 私有"),
            f"[「重构登录」](/#narrow/channel/{STREAM}-.E9.A1.B9.E7.9B.AE-.E7.A7.81.E6.9C.89"
            "/topic/.E9.87.8D.E6.9E.84.E7.99.BB.E5.BD.95)（Claude Code，排队 1 项）；"
            "本话题（Codex，排队 1 项）；另有 1 个在别的频道",
        )
        with i18n.use("en"):
            said = self.say(rows[:1], stream_name="project-private")
        self.assertTrue(said.startswith(f"[“重构登录”](/#narrow/channel/{STREAM}-project-private/topic/"), said)
        self.assertTrue(said.endswith(") (Claude Code, 1 queued)"), said)

    def test_brackets_in_a_linked_name_are_full_width_in_the_text_only(self) -> None:
        said = self.say([self.row("[草稿] 写周报]", queued=1)], stream_name="project-private")
        self.assertEqual(
            said,
            f"[「［草稿］ 写周报］」](/#narrow/channel/{STREAM}-project-private"
            "/topic/.5B.E8.8D.89.E7.A8.BF.5D.20.E5.86.99.E5.91.A8.E6.8A.A5.5D)（Claude Code，排队 1 项）",
        )
        said = self.say([self.row("a`b", queued=1), self.row("cost $$", queued=1)], stream_name="project-private")
        self.assertNotIn("`", said)
        self.assertNotIn("$$", said)
        self.assertIn("[「a\uff40b」](", said)
        self.assertIn("[「cost $\u200b$」](", said)
        self.assertIn("/topic/a.60b)", said)
        self.assertIn("/topic/cost.20.24.24)", said)
        said = self.say([self.row("@**all**", queued=1)], stream_name="project-private")
        self.assertTrue(said.startswith("[「@\u200b**all**」](/#narrow/channel/"), said)
        self.assertIn("/topic/.40.2A.2Aall.2A.2A)", said)

    def test_names_this_streams_topics_with_backend_and_state(self) -> None:
        rows = [self.row("重构登录", running=1, queued=2, minutes=12, kind="task"),
                self.row("写周报", backend="codex", queued=1)]
        self.assertEqual(self.say(rows), "「重构登录」（Claude Code，运行约 12 分钟，另排队 2 项）；「写周报」（Codex，排队 1 项）")
        self.assertEqual(self.say(rows, topic="写周报"),
                         "「重构登录」（Claude Code，运行约 12 分钟，另排队 2 项）；本话题（Codex，排队 1 项）")
        self.assertEqual(self.say([]), "")

    def test_a_tick_or_a_compaction_is_labelled_as_such(self) -> None:
        self.assertEqual(self.say([self.row("重构登录", running=1, minutes=0.5, kind="tick")]),
                         "「重构登录」（Claude Code，保温约 1 分钟）")
        self.assertEqual(self.say([self.row("重构登录", backend="antigravity", running=1, minutes=3, kind="compact")]),
                         "「重构登录」（Antigravity，压缩约 3 分钟）")

    def test_other_streams_are_counted_not_named(self) -> None:
        rows = [self.row("重构登录", queued=1), self.row("秘密", stream=STREAM + 1, queued=1),
                self.row("另一个", stream=STREAM + 2, running=1, minutes=1)]
        said = self.say(rows)
        self.assertEqual(said, "「重构登录」（Claude Code，排队 1 项）；另有 2 个在别的频道")
        self.assertEqual(self.say(rows[1:]), "2 个在别的频道")

    def test_at_most_five_places_then_how_many_more(self) -> None:
        rows = [self.row(f"话题{n}", queued=1) for n in range(7)] + [self.row("外", stream=STREAM + 1, queued=1)]
        said = self.say(rows)
        for n in range(5):
            self.assertIn(f"「话题{n}」", said)
        self.assertNotIn("话题5", said)
        self.assertTrue(said.endswith("；还有 2 个话题；另有 1 个在别的频道"), said)

    def test_english(self) -> None:
        rows = [self.row("重构登录", running=1, queued=2, minutes=12, kind="task"),
                self.row("写周报", backend="codex", queued=1), self.row("x", stream=STREAM + 1, queued=1)]
        with i18n.use("en"):
            said = self.say(rows, topic="写周报")
        self.assertEqual(said, "“重构登录” (Claude Code, running for about 12 min, 2 more queued); "
                               "this topic (Codex, 1 queued); 1 more in other channels")

    def test_the_askers_topic_is_matched_as_sessions_are_and_a_mention_in_a_name_stays_text(self) -> None:
        self.assertEqual(self.say([self.row("Login Refactor", queued=1)], topic="login refactor"),
                         "本话题（Claude Code，排队 1 项）")
        said = self.say([self.row("release @**all** now", queued=1), self.row("ping @*team*", queued=1)])
        self.assertNotIn("@*", said)
        self.assertIn("「release @\u200b**all** now」", said)
        self.assertIn("「ping @\u200b*team*」", said)


if __name__ == "__main__":
    unittest.main()
