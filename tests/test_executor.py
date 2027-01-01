from __future__ import annotations

import re
import json
import os
import sys
import tempfile
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

from test_listener import BOT, STREAM, USER, message_event
from test_transport import FakeApi
from coding_wand.antigravity_runner import AntigravityRunner
from coding_wand.attachments import AttachmentFetcher
from coding_wand.native_sync import read_codex_rollout
from coding_wand.claude_runner import ClaudeRunner
from coding_wand.codex_runner import CodexRunner
from coding_wand.config import Settings
from coding_wand.events import ServerEventDecoder
from coding_wand import i18n, keepalive
from coding_wand.accounts import set_active_account
from coding_wand import versions as cli_versions
from coding_wand.executor import delivery_note, followup_note, turn_files, unanswered_note
from coding_wand.native_sync import typed_text

DELIVERY_NOTE = delivery_note("zh")
FOLLOWUP_NOTE = followup_note("zh", moves=True)
from coding_wand.executor import (
    REACTION_QUEUED, REACTION_RUNNING, _money,
    ExecutorActionHandler, TurnExecutor, ServerOutboundTransport, format_usage, usage_is_fresh,
)
from coding_wand.ingress import Ingress, RestoreRequested, UpgradeRequested
from coding_wand.search import topic_link
from coding_wand.policy import AccessPolicy
from coding_wand.outbox import DurableOutbox, OutboxDispatcher
from coding_wand.pricing import Price, Pricing
from coding_wand.state import StateStore
from coding_wand.transport_server import ServerApiError, ServerTransport


import fake_extra_mcp
from fakes import fake_bin

FAKE = Path(fake_bin("fake_claude.py"))
FAKE_CODEX = Path(fake_bin("fake_codex.py"))
FAKE_AGY = Path(fake_bin("fake_agy.py"))


class ExecutorTests(unittest.TestCase):
    def setUp(self) -> None:
        from coding_wand import claude_runner as _cr
        self.addCleanup(setattr, _cr, "STOP_GRACE_SECONDS", _cr.STOP_GRACE_SECONDS)
        _cr.STOP_GRACE_SECONDS = 0.2
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        workspace = root / "workspaces"
        (workspace / "proj").mkdir(parents=True)
        (workspace / "proj" / "README.md").write_text("hi")
        os.utime(workspace / "proj" / "README.md", (1_600_000_000, 1_600_000_000))
        self.settings = Settings.from_env(
            {
                "WAND_KEYFILE": str(root / "keyfile"),
                "WAND_ALLOWED_USER_IDS": str(USER),
                "WAND_SUBSCRIPTION_API": "1",
                "WAND_KEEPALIVE_DEFAULT_HOURS": "0",
                "WAND_ALLOWED_STREAM_IDS": str(STREAM),
                "WAND_WORKSPACE_ROOTS": str(workspace),
                "WAND_STATE_DIR": str(root / "state"),
                "WAND_DATA_DIR": str(root / "data"),
                "WAND_CLAUDE_HOME": str(root / "claude"),
                "WAND_CLAUDE_ACCOUNTS_DIR": str(root / "accounts"),
                "WAND_CODEX_HOME": str(root / "codex"),
                "WAND_CLAUDE_BIN": str(FAKE),
                "WAND_ANTIGRAVITY_HOME": str(root / "agy"),
                "WAND_ANTIGRAVITY_BIN": str(FAKE_AGY),
            }
        )
        (root / "agy").mkdir(exist_ok=True)
        self.state = StateStore(root / "state.sqlite3")
        self.state.initialize()
        self.api = FakeApi()
        self.uploads: dict[str, bytes] = {}

        def fetch(path: str):
            yield self.uploads[path]

        self.transport = ServerTransport(self.api, sleep=lambda _: None, fetch=fetch)
        projects = root / "claude" / "projects"
        self.runner = ClaudeRunner(
            claude_bin=str(FAKE),
            projects_dir=projects,
            logs_dir=root / "data" / "turn-logs",
            allowed_dirs=(str(workspace),),
            idle_timeout=5.0,
            total_timeout=30.0,
            base_env={
                "HOME": str(root),
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            },
        )
        original = self.runner.build_env

        def build_env() -> dict[str, str]:
            env = original()
            env["FAKE_CLAUDE_PROJECTS_DIR"] = str(projects)
            env["PYTHONPATH"] = os.pathsep.join(sys.path)
            return env

        self.runner.build_env = build_env
        codex_home = root / "codex"
        codex_home.mkdir(exist_ok=True)
        self.codex_runner = CodexRunner(
            codex_bin=str(FAKE_CODEX), codex_home=codex_home, logs_dir=root / "data" / "turn-logs",
            idle_timeout=5.0, total_timeout=30.0,
            base_env={"HOME": str(root), "PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        )
        codex_original = self.codex_runner.build_env

        def codex_env() -> dict[str, str]:
            env = codex_original()
            env["FAKE_CODEX_HOME"] = str(codex_home)
            env["PYTHONPATH"] = os.pathsep.join(sys.path)
            return env

        self.codex_runner.build_env = codex_env
        agy_home, agy_hooks = root / "agy", root / "agy-hooks.json"
        self.antigravity_runner = AntigravityRunner(
            agy_bin=str(FAKE_AGY), agy_home=agy_home, logs_dir=root / "data" / "turn-logs",
            allowed_dirs=(str(self.settings.attachments_dir),), idle_timeout=5.0, total_timeout=30.0,
            base_env={"HOME": str(root), "PATH": os.environ.get("PATH", "/usr/bin:/bin")},
            hook_socket=root / "state" / "agy-hook.sock", hooks_json=agy_hooks,
        )
        agy_original = self.antigravity_runner.build_env

        def agy_env() -> dict[str, str]:
            env = agy_original()
            env["FAKE_AGY_HOME"] = str(agy_home)
            env["FAKE_AGY_HOOKS_JSON"] = str(agy_hooks)
            env["PYTHONPATH"] = os.pathsep.join(sys.path)
            return env

        self.antigravity_runner.build_env = agy_env
        self.addCleanup(lambda: self.antigravity_runner._hook_server and self.antigravity_runner._hook_server.close())
        self.executor = TurnExecutor(
            settings=self.settings,
            state=self.state,
            transport=self.transport,
            runner=self.runner,
            attachments=AttachmentFetcher(state=self.state, transport=self.transport),
            codex_runner=self.codex_runner,
            antigravity_runner=self.antigravity_runner,
        )
        self.handler = ExecutorActionHandler(
            executor=self.executor, transport=self.transport, state=self.state
        )
        self.handler.inline = True
        self.ingress = Ingress(
            settings=self.settings,
            state=self.state,
            policy=AccessPolicy(self.settings.allowed_user_ids, self.settings.allowed_stream_ids),
            private_stream_ids=frozenset({STREAM}),
            bot_user_ids=frozenset({BOT}),
            resolve_model=self.handler.resolve_model,
        )
        self.decoder = ServerEventDecoder("q1")
        self.event_id = 0
        self.message_id = 100

    def deliver(self, content: str, *, topic: str = "Task one") -> tuple:
        self.event_id += 1
        self.message_id += 1
        actions = self.ingress.handle(
            self.decoder.decode(message_event(self.event_id, self.message_id, content, topic=topic))
        )
        for action in actions:
            self.handler(action)
        return actions

    def run_until_idle(self) -> None:
        self.executor.run_once()
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()

    def wait_active(self, turn_id: str) -> None:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self.runner.is_active(turn_id):
                return
            time.sleep(0.05)
        self.fail("turn did not start")

    def sends(self) -> list[str]:
        return [request["content"] for request in self.api.calls_to("send_message")]

    def session(self) -> dict:
        session = self.state.resolve_session(stream_id=STREAM, topic="Task one")
        assert session is not None
        return session

    def test_language_switches_the_bots_own_words_per_session(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("/language en")
        self.assertEqual(self.sends()[-1], "OK. From now on, the Bot speaks English in this session.")
        self.deliver("hello")
        self.run_until_idle()
        final = self.sends()[-1]
        self.assertTrue(final.startswith("📬 **Answer to “hello”**\n\n完成：hello"), final)
        self.assertIn("*model claude-opus-5 · Effort xhigh · permission auto · thinking on · took ", final)
        self.assertIn("keepalive off · account login · turn ", final)
        cards = [call["content"] for call in self.api.calls_to("update_message")]
        self.assertTrue(any("· progress**" in card for card in cards), cards[-1])
        (status,) = self.deliver("/status")
        self.assertIn("Backend: claude", status.content)
        self.assertIn("Model: default; the last finished turn used claude-opus-5", status.content)
        (asked,) = self.deliver("/language")
        self.assertTrue(asked.content.startswith("The Bot speaks English in this session right now."), asked.content)
        (other,) = self.deliver("/new claude proj", topic="Task two")
        self.assertTrue(other.content.startswith("已新建 claude 会话"), other.content)
        self.deliver("/language zh")
        self.assertEqual(self.sends()[-1], "好的，本会话的 Bot 消息之后都用中文。")

    def test_the_closed_card_says_the_same_duration_as_the_answers_footer_on_every_backend(self) -> None:
        for backend in ("claude", "codex", "agy"):
            with self.subTest(backend=backend):
                topic = f"Elapsed {backend}"
                self.deliver(f"/new {backend} proj", topic=topic)
                self.deliver("hello", topic=topic)
                self.run_until_idle()
                final = self.sends()[-1]
                took = re.search(r" · 用时 ([^·*]+?)(?: ·|\*)", final)
                self.assertIsNotNone(took, final)
                cards = [call["content"] for call in self.api.calls_to("update_message") + self.api.calls_to("send_message")
                         if "· 本轮进度**" in call["content"] and "进度记录已结束" in call["content"]]
                self.assertTrue(cards, backend)
                closed = cards[-1]
                meta = [line for line in closed.split("\n\n") if " · 用时 " in line]
                self.assertTrue(meta, closed)
                self.assertTrue(all(f" · 用时 {took.group(1)}*" in line for line in meta), (meta, took.group(1)))
                self.assertNotIn("已运行", closed)

    def test_language_set_in_an_unbound_topic_is_inherited_by_its_session(self) -> None:
        (reply,) = self.deliver("/language en", topic="Fresh")
        self.assertEqual(reply.content, "OK. From now on, the Bot speaks English in this topic."
                         " Sessions you start or attach here later with `/new` or `/attach` keep this setting.")
        (created,) = self.deliver("/new claude proj", topic="Fresh")
        self.assertTrue(created.content.startswith("Started a claude session in `"), created.content)
        (unbound,) = self.deliver("do work", topic="Elsewhere")
        self.assertTrue(unbound.content.startswith("当前话题未绑定会话"), unbound.content)

    def test_a_cli_upgrade_pauses_each_session_in_its_own_language(self) -> None:
        for topic in ("Task one", "Task two"):
            self.deliver("/new claude proj", topic=topic)
            self.deliver("hello there", topic=topic)
            self.run_until_idle()
            self.deliver("/keepalive on", topic=topic)
        self.deliver("/language en", topic="Task two")
        self.wide_window()
        self.cli_build("/home/u/.local/share/claude/versions/2.1.999|1|1")
        self.run_keepalive()
        reasons = {
            topic: self.state.resolve_session(stream_id=STREAM, topic=topic)["keepalive_paused"]
            for topic in ("Task one", "Task two")
        }
        self.assertIn("升级到 2.1.999，提示前缀会变", reasons["Task one"])
        self.assertIn("was upgraded from", reasons["Task two"])
        self.assertIn("to 2.1.999, which changes the start of the prompt", reasons["Task two"])

    def test_a_missing_account_token_fails_the_turn_instead_of_switching(self) -> None:
        self.deliver("/new claude proj")
        self.runner._account = lambda: ("b", None)
        (queued,) = self.deliver("hello there")
        self.run_until_idle()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "failed")
        failure = self.sends()[-1]
        self.assertIn("账号 `b` 的令牌文件读不到", failure)
        self.assertNotIn("AccountTokenMissing", failure)
        self.assertEqual(self.state.usage_windows(), [])

    def test_a_failed_turn_names_the_account_that_failed(self) -> None:
        self.deliver("/new claude proj")
        self.runner._account = lambda: ("b", "sk-ant-oat01-test")
        self.deliver("please fail")
        self.run_until_idle()
        failure = self.sends()[-1]
        self.assertIn("❌ 任务失败", failure)
        self.assertIn("账号 b", failure)

    def test_turns_run_under_the_selected_account_and_usage_is_kept_apart(self) -> None:
        self.deliver("/new claude proj")
        self.runner._account = lambda: ("b", "sk-ant-oat01-test")
        self.deliver("hello there")
        self.run_until_idle()
        final = self.sends()[-1]
        self.assertIn(" · 本轮估算 $0.01 · 保温 关 · 账号 b · 回合 ", final)
        self.assertEqual([(r["account"], r["name"]) for r in self.state.usage_windows()],
                         [("b", "five_hour"), ("b", "seven_day")])
        self.assertEqual(self.runner.last_account, "b")
        self.runner._account = lambda: ("login", None)
        self.deliver("again")
        self.run_until_idle()
        self.assertIn("本轮估算 $0.01 · 保温 关 · 账号 login · 回合 ", self.sends()[-1])
        self.assertEqual([(r["account"], r["name"]) for r in self.state.usage_windows()],
                         [("b", "five_hour"), ("b", "seven_day"), ("login", "five_hour"), ("login", "seven_day")])
        self.deliver("/usage")
        usage = self.sends()[-1]
        self.assertIn("**Claude 账号 `login`**（当前）", usage)
        self.assertIn("**Claude 账号 `b`**", usage)
        self.assertLess(usage.index("`login`"), usage.index("`b`"))

    def test_a_prompt_the_backend_swallowed_is_run_again(self) -> None:
        from coding_wand.executor import prompt_was_swallowed
        from coding_wand.claude_runner import TurnResult

        def result(**kw):
            base = dict(status="done", final_text=None, error=None, cli_session_id=None,
                        actual_model=None, raw_log_path="", num_turns=0)
            return TurnResult(**{**base, **kw})

        self.assertTrue(prompt_was_swallowed(result()))
        self.assertFalse(prompt_was_swallowed(result(final_text="答案")))
        self.assertFalse(prompt_was_swallowed(result(num_turns=1)))
        self.assertFalse(prompt_was_swallowed(result(num_turns=None)))
        self.assertFalse(prompt_was_swallowed(result(status="failed")))

        self.settings.state_dir.mkdir(parents=True, exist_ok=True)
        flag = self.settings.state_dir / "swallowed-once"
        original = self.runner.build_env
        self.runner.build_env = lambda: {**original(), "FAKE_CLAUDE_SWALLOW_FLAG": str(flag)}
        self.deliver("/new claude proj")
        self.deliver("swallow 这条会被吞一次")
        self.run_until_idle()
        final = self.sends()[-1]
        self.assertIn("后端没有收到上一次提示，已自动重跑", final)
        self.assertIn("完成：swallow 这条会被吞一次", final)
        self.assertEqual([t["status"] for t in self.state.list_turns(self.session()["id"])], ["done"])

    def test_a_re_run_keeps_the_first_attempts_compactions(self) -> None:
        self.settings.state_dir.mkdir(parents=True, exist_ok=True)
        flag = self.settings.state_dir / "swallowed-once"
        original = self.runner.build_env
        self.runner.build_env = lambda: {**original(), "FAKE_CLAUDE_SWALLOW_FLAG": str(flag)}
        self.deliver("/new claude proj")
        self.deliver("swallow midcompact snake")
        self.run_until_idle()
        final = self.sends()[-1]
        self.assertIn("后端没有收到上一次提示，已自动重跑", final)
        self.assertIn(" · 本轮自动压缩 2 次 · ", final)

    def test_a_crash_while_re_running_a_swallowed_prompt_still_ends_the_turn(self) -> None:
        self.settings.state_dir.mkdir(parents=True, exist_ok=True)
        flag = self.settings.state_dir / "swallowed-once"
        original_env = self.runner.build_env
        self.runner.build_env = lambda: {**original_env(), "FAKE_CLAUDE_SWALLOW_FLAG": str(flag)}
        real_run, calls = self.runner.run_turn, []

        def run_turn(**kwargs):
            calls.append(kwargs["turn_id"])
            if len(calls) == 2:
                raise RuntimeError("boom on the re-run")
            return real_run(**kwargs)

        self.runner.run_turn = run_turn
        self.deliver("/new claude proj")
        (queued,) = self.deliver("swallow 再吞一次")
        self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual((len(calls), turn["status"]), (2, "failed"))
        self.assertIn("RuntimeError: boom on the re-run", turn["error"])
        self.assertIsNone(self.state.get_running_turn(self.session()["id"]))

    def test_a_prompt_swallowed_twice_says_so_instead_of_going_quiet(self) -> None:
        from coding_wand.claude_runner import TurnResult
        from coding_wand.executor import TurnExecutor
        content = TurnExecutor._final_content(
            TurnResult(status="done", final_text=None, error=None, cli_session_id=None,
                       actual_model=None, raw_log_path="", num_turns=0),
            elapsed=1.0,
        )
        self.assertIn("后端两次都没有收到这条提示", content)
        self.assertIn("会话上下文已压缩", TurnExecutor._final_content(
            TurnResult(status="done", final_text=None, error=None, cli_session_id=None,
                       actual_model=None, raw_log_path="", num_turns=0),
            elapsed=1.0, compacting=True))
        unconfirmed = TurnExecutor._final_content(
            TurnResult(status="done", final_text=None, error=None, cli_session_id=None, actual_model=None,
                       raw_log_path="", num_turns=0, compaction_note="压缩回合正常结束，但没能确认。"),
            elapsed=1.0, compacting=True)
        self.assertTrue(unconfirmed.startswith("压缩回合正常结束，但没能确认。"), unconfirmed)
        self.assertNotIn("✅", unconfirmed)

    def test_a_queued_turn_picks_up_a_model_set_after_it_was_queued(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("do the thing")
        self.deliver("/model claude-haiku-4-5-20251001")
        self.run_until_idle()
        self.assertIn("*模型 claude-haiku-4-5-20251001", self.sends()[-1])

    def official_models(self, items, *, fail_first: Exception | None = None) -> list[str]:
        import json as _json
        from coding_wand import usage_api
        self.settings.claude_home.mkdir(parents=True, exist_ok=True)
        (self.settings.claude_home / ".credentials.json").write_text(
            _json.dumps({"claudeAiOauth": {"accessToken": "sk-ant-oat01-login", "expiresAt": 4102444800000}})
        )
        asked: list[str] = []
        state = {"fail": fail_first}

        def fake_fetch(token, **kw):
            asked.append(token)
            if state["fail"] is not None:
                exc, state["fail"] = state["fail"], None
                raise exc
            return items

        original = usage_api.fetch_models
        usage_api.fetch_models = fake_fetch
        self.addCleanup(setattr, usage_api, "fetch_models", original)
        return asked

    def test_claude_model_catalogue_prefers_anthropics_own_list(self) -> None:
        from test_model_catalog import OFFICIAL
        asked = self.official_models(OFFICIAL)
        self.deliver("/new claude proj")
        self.deliver("/model")
        listing = self.sends()[-1]
        self.assertIn("- `claude-fable-5-1[1m]` → `claude-fable-5-1`：Claude Fable 5.1 · 上下文 1M · Effort low/medium/high/xhigh/max", listing)
        self.assertIn("- `claude-haiku-4-5-20251001`：Claude Haiku 4.5 · 上下文 200k · 不支持 Effort", listing)
        self.assertNotIn("Default (recommended)", listing)
        self.assertIn("也可以只写 `fable`", listing)
        self.assertEqual(asked, ["sk-ant-oat01-login"])
        self.deliver("/model fable")
        self.assertEqual(self.session()["model_override"], "claude-fable-5-1[1m]")
        self.deliver("/model claude-opus-5")
        self.assertEqual(self.session()["model_override"], "claude-opus-5")
        self.deliver("/effort xhigh")
        self.assertIn("下一条任务起使用 Effort `xhigh`", self.sends()[-1])
        self.deliver("/model haiku")
        self.deliver("/effort low")
        self.assertIn("不支持 `low`", self.sends()[-1])

    def test_the_official_catalogue_renews_once_on_401_and_falls_back_to_the_cli(self) -> None:
        import urllib.error
        from test_model_catalog import OFFICIAL
        from coding_wand import usage_api
        asked = self.official_models(OFFICIAL, fail_first=urllib.error.HTTPError(usage_api.MODELS_URL, 401, "expired", {}, None))
        renewed: list[str] = []
        self.handler._refresh_account = lambda label, home, *, seen_expiry: renewed.append(label)
        self.deliver("/new claude proj")
        self.deliver("/model")
        self.assertIn("Claude Fable 5.1", self.sends()[-1])
        self.assertEqual((renewed, len(asked)), (["login"], 2))
        self.handler._catalogs.clear()
        usage_api.fetch_models = lambda token, **kw: (_ for _ in ()).throw(OSError("no network"))
        self.deliver("/model")
        self.assertIn("Default (recommended)", self.sends()[-1])

    def account_b(self, login: dict) -> None:
        import json as _json
        accounts = self.settings.claude_accounts_dir
        (accounts / "b").mkdir(parents=True, exist_ok=True)
        (accounts / "b.token").write_text("sk-ant-oat01-b\n")
        (accounts / "b" / ".credentials.json").write_text(_json.dumps({"claudeAiOauth": login}))
        set_active_account(self.settings.state_dir, "b")

    def test_the_official_catalogue_is_asked_with_the_token_that_runs_the_turns(self) -> None:
        from test_model_catalog import OFFICIAL
        asked = self.official_models(OFFICIAL)
        self.account_b({"accessToken": "sk-ant-oat01-b-login", "expiresAt": 1000})
        renewed: list[str] = []
        self.handler._refresh_account = lambda label, home, *, seen_expiry: renewed.append(label)
        self.deliver("/new claude proj")
        self.deliver("/model")
        self.assertIn("Claude Fable 5.1", self.sends()[-1])
        self.assertEqual((asked, renewed), (["sk-ant-oat01-b"], []))

    def test_the_official_catalogue_tries_the_login_when_the_turn_token_is_refused(self) -> None:
        import urllib.error
        from test_model_catalog import OFFICIAL
        from coding_wand import usage_api
        asked = self.official_models(OFFICIAL, fail_first=urllib.error.HTTPError(usage_api.MODELS_URL, 401, "revoked", {}, None))
        self.account_b({"accessToken": "sk-ant-oat01-b-login", "expiresAt": 4102444800000})
        renewed: list[str] = []
        self.handler._refresh_account = lambda label, home, *, seen_expiry: renewed.append(label)
        self.deliver("/new claude proj")
        self.deliver("/model")
        self.assertIn("Claude Fable 5.1", self.sends()[-1])
        self.assertEqual((asked, renewed), (["sk-ant-oat01-b", "sk-ant-oat01-b-login"], []))
        self.handler._catalogs.clear()
        del asked[:]
        usage_api.fetch_models = lambda token, **kw: asked.append(token) or (_ for _ in ()).throw(OSError("no network"))
        self.deliver("/model")
        self.assertIn("Default (recommended)", self.sends()[-1])
        self.assertEqual((asked, renewed), (["sk-ant-oat01-b"], []))
        self.handler._catalogs.clear()
        self.account_b({"accessToken": "", "expiresAt": 1000})
        del asked[:]
        refusal = urllib.error.HTTPError(usage_api.MODELS_URL, 401, "revoked", {}, None)
        usage_api.fetch_models = lambda token, **kw: asked.append(token) or (_ for _ in ()).throw(refusal)
        self.deliver("/model")
        self.assertIn("Default (recommended)", self.sends()[-1])
        self.assertEqual((asked, renewed), (["sk-ant-oat01-b"], ["b"]))

    def test_model_and_effort_come_from_the_backend_catalogue(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("/model")
        listing = self.sends()[-1]
        self.assertIn("- `default` → `claude-opus-5[1m]`：Default (recommended) · Effort low/medium/high/xhigh/max（默认）", listing)
        self.assertIn("- `haiku` → `claude-haiku-4-5-20251001`：Haiku · 不支持 Effort", listing)
        self.deliver("/model nope-5")
        self.assertIn("目录里没有 `nope-5`", self.sends()[-1])

        self.deliver("/effort")
        self.assertIn("支持的 Effort：`low`、`medium`、`high`、`xhigh`、`max`", self.sends()[-1])
        self.deliver("/effort ultra")
        self.assertIn("不支持 `ultra`", self.sends()[-1])
        self.deliver("/effort max")
        self.assertIn("下一条任务起使用 Effort `max`", self.sends()[-1])
        self.assertEqual(self.session()["effort_override"], "max")
        (queued,) = self.deliver("干活")
        self.run_until_idle()
        raw = Path(self.state.get_turn(queued.turn["id"])["raw_log_path"]).read_text(encoding="utf-8").splitlines()[0]
        self.assertIn('"--effort", "max"', raw)

        self.deliver("/model HAIKU")
        self.assertEqual(self.session()["model_override"], "haiku")
        from coding_wand.executor import _spelling
        from coding_wand.model_catalog import ModelInfo
        self.assertEqual(_spelling("GPT-6.1-Sol", ModelInfo(value="gpt-6.1-sol", display="GPT-6.1-Sol")), "gpt-6.1-sol")
        haiku = ModelInfo(value="haiku", display="Haiku", resolved="claude-haiku-4-5-20251001")
        self.assertEqual(_spelling("Claude-Haiku-4-5-20251001", haiku), "claude-haiku-4-5-20251001")
        self.deliver("/model haiku")
        self.deliver("/effort low")
        self.assertIn("不支持 `low`", self.sends()[-1])
        self.deliver("/effort auto")
        self.assertIsNone(self.session()["effort_override"])

    def test_codex_effort_levels_come_from_its_own_catalogue(self) -> None:
        self.deliver("/new codex proj")
        self.deliver("/model")
        self.assertIn("- `gpt-5.6-sol`：GPT-5.6-Sol · Effort low/medium/high/xhigh/max/ultra（默认）", self.sends()[-1])
        self.deliver("/model gpt-5.6-sol")
        self.deliver("/effort ultra")
        self.assertIn("下一条任务起使用 Effort `ultra`", self.sends()[-1])
        self.deliver("/model gpt-5.5")
        self.deliver("/effort ultra")
        self.assertIn("不支持 `ultra`", self.sends()[-1])
        self.assertNotIn("暂不提供", self.sends()[-1])

    def test_codex_model_hint_names_its_families_and_persistent_is_not_offered(self) -> None:
        from coding_wand.model_catalog import parse_codex_models
        levels = ("low", "medium", "high", "xhigh", "max", "ultra", "persistent")
        items = [{"id": model, "model": model, "displayName": model.upper(), "isDefault": model == "gpt-6.2-sol",
                  "supportedReasoningEfforts": [{"reasoningEffort": e} for e in (levels if model == "gpt-6.3-astra" else levels[:6])]}
                 for model in ("gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-terra", "gpt-6-luna", "gpt-6.3-astra")]
        self.executor.runners["codex"].list_models = lambda: parse_codex_models(items)
        self.deliver("/new codex proj")
        self.deliver("/model")
        listing = self.sends()[-1]
        self.assertIn("- `gpt-6.3-astra`：GPT-6.3-ASTRA · Effort low/medium/high/xhigh/max/ultra\n", listing)
        self.assertNotIn("persistent", listing)
        self.assertIn("也可以只写 `sol` / `astra` / `terra` / `luna`，取该系列最新一代。", listing)
        self.assertNotIn("`fable`", listing)
        self.deliver("/model gpt-7-nova")
        self.assertIn("目录里没有 `gpt-7-nova`", self.sends()[-1])
        self.assertIn("\n也可以只写 `sol` / `astra` / `terra` / `luna`", self.sends()[-1])
        self.deliver("/model astra")
        self.assertEqual(self.session()["model_override"], "gpt-6.3-astra")
        self.deliver("/effort persistent")
        refusal = self.sends()[-1]
        self.assertIn("不支持 `persistent`。可选：`low`、`medium`、`high`、`xhigh`、`max`、`ultra`", refusal)
        self.assertIn("`persistent` 这个 Bot 暂不提供", refusal)
        self.assertIsNone(self.session()["effort_override"])
        self.deliver("/effort ultra")
        self.assertEqual(self.session()["effort_override"], "ultra")

    def test_restart_waits_for_the_turns_instead_of_refusing(self) -> None:
        from coding_wand import pending_restart

        self.deliver("/new claude proj")
        self.deliver("sleep 3")
        self.executor.run_once()
        self.assertEqual(self.state.count_open_turns(), 1)
        self.handler.request_restart = lambda: None
        self.deliver("/restart")
        self.assertIn("已安排", self.sends()[-1])
        self.assertIn("/restart cancel", self.sends()[-1])
        marker = pending_restart.read(self.settings.state_dir)
        assert marker is not None
        self.assertEqual((marker["stream_id"], marker["topic"]), (STREAM, "Task one"))

        fired: list[int] = []
        self.executor.request_restart = lambda: fired.append(1)
        self.assertFalse(self.executor.restart_if_armed_and_idle())
        self.assertEqual(fired, [])

        self.run_until_idle()
        self.executor.restart_idle_seconds = 0
        self.assertFalse(self.executor.restart_if_armed_and_idle())
        self.assertTrue(self.executor.restart_if_armed_and_idle())
        self.assertEqual(fired, [1])
        receipt = pending_restart.read(self.settings.state_dir)
        assert receipt is not None
        self.assertIsNotNone(receipt.get("fired_at"))
        self.assertIn("所有任务已结束，正在重启", self.sends()[-1])

    def test_a_new_turn_during_the_wait_resets_the_clock(self) -> None:
        from coding_wand import pending_restart

        fired: list[int] = []
        self.executor.request_restart = lambda: fired.append(1)
        self.executor.restart_idle_seconds = 0
        pending_restart.arm(self.settings.state_dir, reason="测试", stream_id=STREAM, topic="Task one")
        self.deliver("/new claude proj")
        self.assertFalse(self.executor.restart_if_armed_and_idle())
        self.deliver("sleep 3")
        self.executor.run_once()
        self.assertFalse(self.executor.restart_if_armed_and_idle())
        self.run_until_idle()
        self.assertFalse(self.executor.restart_if_armed_and_idle())
        self.assertTrue(self.executor.restart_if_armed_and_idle())
        self.assertEqual(fired, [1])

    def test_coming_back_confirms_the_restart_and_names_the_commit(self) -> None:
        from coding_wand import pending_restart

        fired: list[int] = []
        self.executor.request_restart = lambda: fired.append(1)
        self.executor.restart_idle_seconds = 0
        pending_restart.arm(self.settings.state_dir, reason="加载 abc1234", stream_id=STREAM, topic="Task one")
        self.assertFalse(self.executor.restart_if_armed_and_idle())
        self.assertTrue(self.executor.restart_if_armed_and_idle())
        receipt = pending_restart.read(self.settings.state_dir)
        assert receipt is not None
        self.assertIsNotNone(receipt.get("fired_at"))

        after = TurnExecutor(
            settings=self.settings, state=self.state, transport=self.transport, runner=self.runner,
        )
        after.request_restart = lambda: fired.append(2)
        self.assertFalse(after.restart_if_armed_and_idle())
        self.assertEqual(fired, [1])
        confirmation = self.sends()[-1]
        self.assertIn("✅ 重启完成", confirmation)
        self.assertIn("加载 abc1234", confirmation)
        self.assertIsNone(pending_restart.read(self.settings.state_dir))
        self.assertFalse(after.restart_if_armed_and_idle())
        self.assertEqual(self.sends()[-1], confirmation)

    def test_a_marker_from_before_this_process_is_dropped_not_obeyed(self) -> None:
        from coding_wand import pending_restart

        fired: list[int] = []
        self.executor.request_restart = lambda: fired.append(1)
        self.executor.restart_idle_seconds = 0
        pending_restart.arm(self.settings.state_dir, reason="上一代进程留下的")
        self.executor._started_at = time.time() + 1
        self.assertFalse(self.executor.restart_if_armed_and_idle())
        self.assertEqual(fired, [])
        self.assertIsNone(pending_restart.read(self.settings.state_dir))


    def test_compact_on_another_model_leaves_the_session_where_it_was(self) -> None:
        self.deliver("/new claude proj")
        self.state.update_session(self.session()["id"], model_override="claude-fable-5-1")
        self.deliver("hello there")
        self.run_until_idle()
        self.assertEqual(self.session()["last_model"], "claude-fable-5-1")

        (queued,) = self.deliver("/compact sonnet force")
        self.assertEqual(queued.turn["model_override"], "sonnet")
        self.run_until_idle()
        session = self.session()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["actual_model"], "sonnet")
        self.assertEqual(session["model_override"], "claude-fable-5-1")
        self.assertEqual(session["last_model"], "claude-fable-5-1")
        card = self.sends()[-1]
        self.assertIn("会话上下文已压缩", card)
        self.assertIn("本轮单独用了 `sonnet`，会话仍然是 `claude-fable-5-1`", card)

        self.deliver("carry on")
        self.run_until_idle()
        self.assertEqual(self.session()["last_model"], "claude-fable-5-1")

    def test_a_plain_compact_still_uses_the_sessions_model(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("hello there")
        self.run_until_idle()
        (queued,) = self.deliver("/compact")
        self.assertIsNone(queued.turn["model_override"])
        self.run_until_idle()
        self.assertNotIn("本轮单独用了", self.sends()[-1])

    def test_a_codex_turn_reports_the_effort_it_ran_on(self) -> None:
        self.deliver("/new codex proj")
        self.deliver("/effort xhigh")
        (queued,) = self.deliver("干活")
        self.run_until_idle()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["effort"], "xhigh")
        self.assertIn("Effort xhigh", self.sends()[-1])
        self.assertEqual(self.session()["last_effort"], "xhigh")

    def test_a_codex_one_off_model_is_written_back_to_the_thread_at_once(self) -> None:
        self.deliver("/new codex proj")
        self.deliver("hello there")
        self.run_until_idle()
        session_id = self.session()["id"]
        cli_id, cwd = self.session()["cli_session_id"], self.session()["cwd"]
        self.assertEqual(self.codex_runner.thread_model(cli_id, cwd), "gpt-5.6-sol")

        (queued,) = self.deliver("/compact luna force")
        self.assertEqual(queued.turn["model_override"], "gpt-5.6-luna")
        self.run_until_idle()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "done")
        self.assertEqual(self.codex_runner.thread_model(cli_id, cwd), "gpt-5.6-sol")
        self.assertIsNone(self.state.get_session(session_id)["model_override"])
        card = self.sends()[-1]
        self.assertIn("本轮单独用了 `gpt-5.6-luna`", card)
        self.assertIn("线程模型已写回 `gpt-5.6-sol`", card)

    def test_a_codex_write_back_failure_falls_back_to_pinning(self) -> None:
        self.deliver("/new codex proj")
        self.deliver("hello there")
        self.run_until_idle()
        session_id = self.session()["id"]

        def refused(_tid, _cwd, _model):
            raise RuntimeError("no such method")

        self.codex_runner.set_thread_model = refused
        self.deliver("/compact luna force")
        self.run_until_idle()
        self.assertEqual(self.state.get_session(session_id)["model_override"], "gpt-5.6-sol")
        card = self.sends()[-1]
        self.assertIn("写回 `gpt-5.6-sol` 失败", card)
        self.assertIn("已把它固定为本会话的模型", card)

    def test_a_codex_compaction_refuses_when_the_thread_reports_no_model(self) -> None:
        self.deliver("/new codex proj")
        self.deliver("hello there")
        self.run_until_idle()
        self.codex_runner.thread_model = lambda _tid, _cwd: None
        (queued,) = self.deliver("/compact luna force")
        self.run_until_idle()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "failed")
        self.assertIn("读不到线程当前的模型", self.sends()[-1])

    def test_a_codex_compaction_refuses_when_the_thread_model_cannot_be_read(self) -> None:
        self.deliver("/new codex proj")
        self.deliver("hello there")
        self.run_until_idle()

        def unreadable(_tid, _cwd):
            raise RuntimeError("app-server exited")

        self.codex_runner.thread_model = unreadable
        (queued,) = self.deliver("/compact luna force")
        self.run_until_idle()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "failed")
        self.assertIn("读不到线程当前的模型", self.sends()[-1])
        self.assertIn("压缩没有执行", self.sends()[-1])


    def arm_keepalive(self, *, due: bool = True, **env: str) -> str:
        self.deliver("/new claude proj")
        self.deliver("hello there")
        self.run_until_idle()
        session_id = self.session()["id"]
        self.deliver("/keepalive on")
        if due:
            self.wide_window()
        if env:
            previous = self.runner.build_env
            self.runner.build_env = lambda: {**previous(), **env}
            self.addCleanup(setattr, self.runner, "build_env", previous)
        return session_id

    def patch_keepalive(self, **values: object) -> None:
        for name, value in values.items():
            self.addCleanup(setattr, keepalive, name, getattr(keepalive, name))
            setattr(keepalive, name, value)

    def wide_window(self) -> None:
        self.patch_keepalive(WINDOW={b: (ttl, ttl) for b, (ttl, _m) in keepalive.WINDOW.items()})

    def shut_window(self) -> None:
        self.patch_keepalive(WINDOW={b: (0.0, 0.0) for b in keepalive.WINDOW})

    def ticks_of(self, session_id: str) -> list[dict]:
        return [t for t in self.state.list_turns(session_id) if t["kind"] == "tick"]

    def tick_result(self) -> str:
        return self.api.calls_to("update_message")[-1]["content"]

    def run_keepalive(self) -> None:
        self.executor._keepalive_checked = 0.0
        self.executor.keepalive_due()
        self.run_until_idle()

    def test_the_ticks_of_one_idle_stretch_share_one_card(self) -> None:
        session_id = self.arm_keepalive(FAKE_CLAUDE_CACHE_TTL="1h", FAKE_CLAUDE_CACHE_WRITE="40")
        sends_before = len(self.sends())
        self.run_keepalive()
        ticks = self.ticks_of(session_id)
        self.assertEqual(len(ticks), 1)
        self.assertEqual(ticks[0]["status"], "done")
        self.assertNotIn("Bot 附注", ticks[0]["final_text"] or "")
        self.assertLess(int(ticks[0]["source_message_id"]), 0)
        new = self.sends()[sends_before:]
        self.assertEqual(len(new), 1, new)
        self.assertTrue(new[0].startswith("🌡️ **保温** · 共 1 次"), new[0])
        card_id = self.state.get_session(session_id)["keepalive_card"]
        self.assertEqual(self.api.calls_to("update_message")[-1]["message_id"], card_id)
        card = self.tick_result()
        self.assertIn(f" · 命中 2,998 · 新写 40 · $0.01 · 回合 {ticks[0]['id'][:8]}", card)
        self.assertIn("命中合计 2,998 · 新写合计 40 · 合计 $0.01", card)
        turn = self.state.get_turn(ticks[0]["id"])
        self.assertEqual((turn["cache_read_tokens"], turn["cache_write_tokens"]), (2998, 40))
        self.assertEqual([c for c in self.api.calls_to("add_reaction") if c["message_id"] <= 0], [])
        self.assertTrue(self.state.get_session(session_id)["keepalive_on"])

        self.run_keepalive()
        self.assertEqual(len(self.sends()), sends_before + 1)
        self.assertIn("🌡️ **保温** · 共 2 次", self.tick_result())
        self.assertEqual(self.api.calls_to("update_message")[-1]["message_id"], card_id)

        self.deliver("hello again")
        self.run_until_idle()
        self.wide_window()
        self.run_keepalive()
        self.assertNotEqual(self.state.get_session(session_id)["keepalive_card"], card_id)
        self.assertTrue(self.sends()[-1].startswith("🌡️ **保温** · 共 1 次"), self.sends()[-1])

    def test_a_card_folds_all_but_the_last_three_ticks(self) -> None:
        from coding_wand.keepalive import card_text
        tick = lambda h, **extra: {"status": "done", "started_at": f"2026-10-18T0{h}:00:00.000+00:00",
                                   "cache_read_tokens": 1000, "cache_write_tokens": 62, "cost_usd": 0.05,
                                   "actual_model": "m", **extra}
        ticks = [tick(h) for h in range(4)] + [
            {"status": "done", "started_at": "2026-10-18T05:00:00.000+00:00", "actual_model": None,
             "final_text": "🌡️ 保温已暂停（模型改了），这条没有发。"},
            {"status": "failed", "started_at": "2026-10-18T06:00:00.000+00:00", "error": "You've hit your limit"},
        ]
        text = card_text(ticks)
        self.assertIn("共 6 次", text)
        self.assertIn("命中合计 4,000 · 新写合计 248 · 合计 $0.20", text)
        self.assertIn("```spoiler 更早的 3 次\n1. ", text)
        self.assertIn("3. ", text.split("```spoiler")[1].split("```")[0])
        shown = text.split("```")[-1]
        self.assertIn("4. ", shown)
        self.assertIn("5. ", shown)
        self.assertIn("保温已暂停（模型改了），这条没有发。", shown)
        self.assertIn("6. ", shown)
        self.assertIn("❌ 失败：You've hit your limit", shown)
        from coding_wand.context_view import context_view
        self.assertIn("合计 $0.20 · 上下文 596k/967k（62%）", card_text(ticks, context=context_view("claude", 596_453, 1_000_000)))
        self.assertIn(" · 上下文 208k/245k（85%）", card_text(ticks, context=context_view("codex", 208_275, 258_400)))
        self.assertIn(" · 上下文 513k/1.0M 窗口（49%）", card_text(ticks, context=context_view("antigravity", 513_257, 1_048_576)))
        self.assertNotIn("上下文", card_text(ticks, context=context_view("claude", None, None)))

    def test_a_finishing_turn_reads_as_running_until_its_answer_is_queued(self) -> None:
        self.deliver("/new claude proj")
        (queued,) = self.deliver("hello")
        turn_id, session_id = queued.turn["id"], queued.turn["session_id"]
        seen: list[bool] = []
        react = self.executor.transport.react

        def watching(message_id: int, emoji_name: str, *, remove: bool = False) -> bool:
            if emoji_name == "check" and not remove:
                seen.append(self.state.get_running_turn(session_id) is not None)
                seen.append(self.state.count_open_turns() > 0)
            return react(message_id, emoji_name, remove=remove)

        from unittest import mock
        with mock.patch.object(self.executor.transport, "react", watching):
            self.run_until_idle()
        self.assertEqual(seen, [True, True])
        self.assertEqual(self.state.get_turn(turn_id)["status"], "done")
        self.assertNotIn(session_id, self.executor.held_sessions())

    def test_an_answer_lost_to_a_finishing_error_is_still_said(self) -> None:
        self.deliver("/new claude proj")
        (queued,) = self.deliver("hello")
        from unittest import mock
        with mock.patch.object(self.executor, "_final_content", side_effect=RuntimeError("boom")), \
                self.assertLogs("coding_wand.executor", level="ERROR"):
            self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "done")
        self.assertTrue(turn["final_text"])
        self.assertIn("没有正常收尾", self.sends()[-1])
        self.assertIn(turn["final_text"], self.sends()[-1])
        self.assertNotIn(queued.turn["session_id"], self.executor.held_sessions())

    def test_an_answer_is_kept_when_finishing_breaks_before_the_turn_is_recorded(self) -> None:
        self.deliver("/new claude proj")
        from unittest import mock
        from coding_wand import executor as executor_module
        breaking = (mock.patch.object(self.executor, "deliver_sends", side_effect=RuntimeError("boom")),
                    mock.patch.object(executor_module, "link_uploads", side_effect=RuntimeError("boom")))
        for patch, word in zip(breaking, ("hello", "again")):
            (queued,) = self.deliver(word)
            with patch, self.assertLogs("coding_wand.executor", level="ERROR"):
                self.run_until_idle()
            turn = self.state.get_turn(queued.turn["id"])
            self.assertEqual(turn["status"], "failed")
            self.assertIn(f"完成：{word}", turn["final_text"])
            self.assertIn("没有正常收尾", self.sends()[-1])
            self.assertIn(f"完成：{word}", self.sends()[-1])

    def test_the_footer_names_what_the_estimate_leaves_out(self) -> None:
        from coding_wand.executor import _footer_parts
        parts = _footer_parts(cost=0.5, unpriced=("claude-haiku-5-5",))
        self.assertIn("本轮估算 $0.50（未含 claude-haiku-5-5 的部分）", parts)
        self.assertIn("本轮估算 $0.50", _footer_parts(cost=0.5))
        self.assertNotIn("未含", " ".join(_footer_parts(cost=0.5)))

    def test_a_failed_turn_whose_finishing_breaks_keeps_its_own_reason(self) -> None:
        self.deliver("/new claude proj")
        (queued,) = self.deliver("hello")
        from unittest import mock
        from coding_wand.claude_runner import TurnResult
        failed = TurnResult(status="failed", final_text=None, error="API 配额用尽（真实原因）",
                            cli_session_id=None, actual_model=None, raw_log_path="")
        with mock.patch.object(self.runner, "run_turn", return_value=failed), \
                mock.patch.object(self.executor, "deliver_sends", side_effect=RuntimeError("boom")), \
                self.assertLogs("coding_wand.executor", level="ERROR"):
            self.run_until_idle()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["error"], "API 配额用尽（真实原因）")
        sent = self.sends()[-1]
        self.assertIn("没有正常收尾", sent)
        self.assertIn("API 配额用尽（真实原因）", sent)
        self.assertEqual(sent.count("没有正常收尾"), 1)

    def test_a_codex_tick_that_missed_shows_on_the_card_and_no_write_is_made_up(self) -> None:
        from coding_wand.keepalive import card_text
        tick = lambda h, read: {"status": "done", "started_at": f"2026-10-26T1{h}:00:00.000+00:00",
                                "cache_read_tokens": read, "cache_write_tokens": None, "cache_input_tokens": 310_059,
                                "cost_usd": None, "actual_model": "gpt-6.1-sol"}
        text = card_text([tick(0, 309_888), tick(1, 8_064), tick(2, 310_016)])
        self.assertNotIn("新写", text)
        self.assertIn("命中合计 627,968 · 未缓存合计 302,209 · 合计 —", text)
        lines = text.splitlines()
        self.assertIn("命中 8,064 · 未缓存 301,995 · — · ⚠️ 缓存命中率只有 3%（读 8,064 / 输入合计 310,059）",
                      next(l for l in lines if "命中 8,064" in l))
        self.assertIn("命中 309,888 · 未缓存 171 · —", next(l for l in lines if "命中 309,888" in l))
        self.assertNotIn("⚠️", next(l for l in lines if "命中 309,888" in l))
        self.assertNotIn("未缓存", card_text([{**tick(0, 309_888), "cache_input_tokens": None}]))

    def test_a_message_sent_during_a_tick_gets_its_own_turn_and_answer(self) -> None:
        session_id = self.arm_keepalive(FAKE_CLAUDE_CACHE_TTL="1h", FAKE_CLAUDE_TICK_SECONDS="1.5")
        self.executor._keepalive_checked = 0.0
        self.executor.keepalive_due()
        self.executor.run_once()
        (tick,) = self.ticks_of(session_id)
        self.wait_active(tick["id"])
        actions = self.deliver("明天的会议几点")
        self.assertTrue(any(type(a).__name__ == "TurnQueued" for a in actions), actions)
        self.run_until_idle()
        self.run_until_idle()
        answer = [s for s in self.sends() if s.startswith("📬 **回复「明天的会议几点」**")]
        self.assertEqual(len(answer), 1, self.sends()[-3:])
        self.assertIn("完成：明天的会议几点", answer[0])
        self.assertEqual(self.state.get_turn(tick["id"])["status"], "done")
        self.assertIsNone(self.state.get_session(session_id)["keepalive_paused"])

    def test_busy_commands_queue_in_order_and_queue_lists_and_cancels_them(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("hello")
        self.run_until_idle()
        (first,) = self.deliver("sleep 1.5 第一件")
        self.executor.run_once()
        self.wait_active(first.turn["id"])
        told, compact = self.deliver("/compact")
        self.assertIn("第 1 项", told.content)
        told, second = self.deliver("第二件")
        self.assertIn("前面还有 1 项在排队", told.content)
        self.assertEqual(type(second).__name__, "TurnQueued")
        (listing,) = self.deliver("/queue")
        self.assertIn("运行中：「sleep 1.5 第一件」", listing.content)
        self.assertIn("1. 压缩上下文 · ", listing.content)
        self.assertIn("2. 「第二件」 · ", listing.content)
        self.assertIn("用法", self.deliver("/queue cancel 9")[0].content)
        self.deliver("/queue cancel 1")
        self.assertEqual(self.sends()[-1], "已取消 1 个排队中的任务。")
        self.run_until_idle()
        self.run_until_idle()
        statuses = [self.state.get_turn(t.turn["id"])["status"] for t in (first, compact, second)]
        self.assertEqual(statuses, ["done", "interrupted", "done"])
        self.assertTrue(any(s.startswith("📬 **回复「第二件」**") for s in self.sends()))
        self.assertIn("没有运行中或排队中", self.deliver("/queue")[0].content)

    def test_a_restart_names_the_messages_added_to_the_cut_off_turn(self) -> None:
        from coding_wand.executor import interrupted_notice

        self.deliver("/new claude proj")
        (first,) = self.deliver("长任务")
        turn = self.state.claim_next_turn(3)
        self.assertEqual(turn["id"], first.turn["id"])
        self.state.reserve_turn_input(turn_id=turn["id"], source_message_id=9001, text="顺便  也看看\n日志")
        row, _ = self.state.reserve_turn_input(turn_id=turn["id"], source_message_id=9002, text="还有配置")
        self.state.finish_turn_input(row["id"])
        self.assertEqual(self.state.recover_running_turns(), (turn["id"],))
        notice = interrupted_notice(self.state, self.session(), turn["id"])
        self.assertTrue(notice.startswith("⏹️ 上一次运行中 Bot 重启，此任务被中断"), notice)
        self.assertIn("追加过 2 条：「顺便 也看看 日志」、「还有配置」", notice)
        self.assertEqual(self.state.queued_turns(self.session()["id"]), [])
        self.assertNotIn("追加过", interrupted_notice(self.state, self.session(), "no-such-turn"))

    def test_a_sub_cent_tick_is_not_rounded_away_to_nothing(self) -> None:
        self.assertEqual(_money(0.0042), "$0.0042")
        self.assertEqual(_money(0.0), "$0.0000")
        self.assertEqual(_money(0.01), "$0.01")
        self.assertEqual(_money(1.239), "$1.24")

    def test_a_recap_skips_the_ticks_and_shows_what_you_said(self) -> None:
        session_id = self.arm_keepalive()
        self.run_keepalive()
        self.assertEqual(len(self.ticks_of(session_id)), 1)
        (recap,) = self.deliver("/recap")
        self.assertIn("hello there", recap.content)
        self.assertNotIn("保温 tick", recap.content)

    def test_a_tick_that_waited_past_the_ttl_is_skipped_without_a_request(self) -> None:
        session_id = self.arm_keepalive()
        self.executor._keepalive_checked = 0.0
        self.executor.keepalive_due()
        self.assertEqual(len(self.ticks_of(session_id)), 1)
        self.shut_window()
        self.run_until_idle()
        (tick,) = self.ticks_of(session_id)
        self.assertEqual(tick["status"], "done")
        self.assertFalse(tick["raw_log_path"])
        self.assertIn("等过了缓存寿命", self.tick_result())
        self.assertEqual(self.state.get_session(session_id)["keepalive_on"], 1)
        self.assertEqual(self.state.keepalive_totals(session_id), (0, 0.0))

    def test_keepalive_stays_off_until_it_is_asked_for(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("hello there")
        self.run_until_idle()
        session_id = self.session()["id"]
        self.assertEqual(self.state.get_session(session_id)["keepalive_on"], 0)
        self.wide_window()
        self.run_keepalive()
        self.assertEqual(self.ticks_of(session_id), [])
        self.deliver("/keepalive on")
        self.run_keepalive()
        self.assertEqual(len(self.ticks_of(session_id)), 1)

    def test_the_progress_card_says_whether_the_session_is_kept_warm(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("hello there")
        self.run_until_idle()
        self.assertIn("· 保温 关", self.api.calls_to("update_message")[-1]["content"])
        self.deliver("/keepalive on")
        self.deliver("hello again")
        self.run_until_idle()
        self.assertIn("· 保温 开", self.api.calls_to("update_message")[-1]["content"])

    def argv_of(self, log: Path) -> list[str]:
        argv = json.loads(log.read_text(encoding="utf-8").splitlines()[0])["argv"]
        shape, skip = [], False
        for value in argv:
            if skip:
                skip = False
            elif value in {"--resume", "--session-id", "--name"}:
                skip = True
            else:
                shape.append(value)
        return shape

    def test_a_tick_asks_for_exactly_what_a_real_turn_would(self) -> None:
        self.arm_keepalive()
        self.deliver("second turn")
        self.run_until_idle()
        logs = self.settings.data_dir / "turn-logs"
        before = {path.name for path in logs.glob("*.jsonl")}
        real = max((logs / name for name in before), key=lambda path: path.stat().st_mtime)
        self.run_keepalive()
        tick = [path for path in logs.glob("*.jsonl") if path.name not in before]
        self.assertEqual(len(tick), 1)
        self.assertEqual(self.argv_of(tick[0]), self.argv_of(real))
        self.assertIn("--resume", json.loads(tick[0].read_text(encoding="utf-8").splitlines()[0])["argv"])

    def test_a_tick_is_not_sent_while_the_bots_mcp_server_is_down(self) -> None:
        fake_extra_mcp.install(self)
        self.runner.extra_mcp_key = fake_extra_mcp.key_in(Path(self.temporary.name))
        session_id = self.arm_keepalive(FAKE_CLAUDE_MCP="failed")
        self.run_keepalive()
        session = self.state.get_session(session_id)
        self.assertTrue(session["keepalive_paused"])
        said = "\n".join(self.sends() + [c["content"] for c in self.api.calls_to("update_message")])
        self.assertIn("🌡️ 保温前检查：Bot 的 MCP 服务 atlas 没连上（failed：ENOENT: no such file），"
                      "没有它的工具，请求会把整段缓存重写，这次没发，保温暂停。", said)
        (tick,) = [turn for turn in self.state.list_turns(session_id) if turn["kind"] == "tick"]
        self.assertEqual(tick["status"], "failed")
        self.assertIsNone(tick["cache_read_tokens"])

    def test_the_keepalive_fingerprint_takes_the_extra_mcp_servers_item_from_its_providers_digest(self) -> None:
        from dataclasses import replace as changed
        from unittest import mock
        bare = self.executor.cache_settings(self.temporary.name)
        self.assertFalse([name for name in bare if name.startswith("mcp:")], bare)
        fake_extra_mcp.install(self)
        self.assertEqual(self.executor.cache_settings(self.temporary.name), bare)
        key = fake_extra_mcp.key_in(Path(self.temporary.name))
        self.runner.extra_mcp_key = key
        before = self.executor.cache_settings(self.temporary.name)
        self.assertEqual(before["mcp:atlas"], fake_extra_mcp.DIGEST)
        self.assertEqual({name: value for name, value in before.items() if name != "mcp:atlas"}, bare)
        with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("the server's file is not read")):
            self.assertEqual(self.executor.cache_settings(self.temporary.name)["mcp:atlas"], before["mcp:atlas"])
        fake_extra_mcp.install(self, changed(fake_extra_mcp.PROVIDER, request_digest=lambda: "0123456789abcdef"))
        self.assertEqual(self.executor.cache_settings(self.temporary.name)["mcp:atlas"], "0123456789abcdef")
        fake_extra_mcp.install(self, None)
        self.assertEqual(self.executor.cache_settings(self.temporary.name), bare)
        fake_extra_mcp.install(self)
        key.unlink()
        self.assertEqual(self.executor.cache_settings(self.temporary.name), bare)

    def test_a_missed_cache_counts_once_and_pauses_on_the_second(self) -> None:
        session_id = self.arm_keepalive(
            FAKE_CLAUDE_CACHE_READ="0", FAKE_CLAUDE_CACHE_WRITE="84000", FAKE_CLAUDE_CACHE_TTL="1h"
        )
        self.run_keepalive()
        session = self.state.get_session(session_id)
        self.assertEqual((session["keepalive_on"], session["keepalive_paused"], session["keepalive_misses"]),
                         (1, None, 1))
        self.assertIn("⚠️ 缓存命中率只有 0%（读 0 / 输入合计 84,002）", self.tick_result())
        self.run_keepalive()
        session = self.state.get_session(session_id)
        self.assertEqual(session["keepalive_on"], 1)
        self.assertIn("连续 2 次", session["keepalive_paused"])
        self.assertEqual(len(self.ticks_of(session_id)), 2)
        self.assertIn("🌡️ **保温** · 共 2 次", self.tick_result())
        self.assertIn("保温暂停", self.sends()[-1])
        self.assertIn("命中率只有 0%", self.sends()[-1])
        self.run_keepalive()
        self.assertEqual(len(self.ticks_of(session_id)), 2)

    def test_the_five_minute_tier_pauses_at_once(self) -> None:
        session_id = self.arm_keepalive(FAKE_CLAUDE_CACHE_TTL="5m", FAKE_CLAUDE_CACHE_WRITE="900")
        self.run_keepalive()
        session = self.state.get_session(session_id)
        self.assertEqual(session["keepalive_on"], 1)
        self.assertIn("5 分钟档", session["keepalive_paused"])
        self.assertIn("保温暂停", self.sends()[-1])
        self.assertIn("命中 2,998 · 新写 900", self.tick_result())


    def overloaded(self, times: str = "1", shape: str | None = None, *, delay: float = 0.0) -> str:
        env = {"FAKE_CLAUDE_CACHE_TTL": "1h", "FAKE_CLAUDE_OVERLOAD": times}
        if shape:
            env["FAKE_CLAUDE_OVERLOAD_SHAPE"] = shape
        session_id = self.arm_keepalive(**env)
        self.patch_keepalive(RETRY_DELAY=delay)
        return session_id

    def anchor_of(self, session_id: str) -> tuple:
        view = self.state.keepalive_view(session_id)
        return view["last_turn_order"], view["last_turn_at"]

    def restart_executor(self) -> None:
        self.executor = TurnExecutor(
            settings=self.settings, state=self.state, transport=self.transport, runner=self.runner,
            attachments=AttachmentFetcher(state=self.state, transport=self.transport),
            codex_runner=self.codex_runner, antigravity_runner=self.antigravity_runner,
        )
        self.handler.executor = self.executor

    def test_an_overloaded_tick_is_retried_once_and_warming_goes_on(self) -> None:
        session_id = self.overloaded("1")
        anchor = self.anchor_of(session_id)
        sends_before = len(self.sends())
        self.run_keepalive()
        (failed,) = self.ticks_of(session_id)
        self.assertEqual(failed["status"], "failed")
        session = self.state.get_session(session_id)
        self.assertIsNone(session["keepalive_paused"])
        self.assertEqual(len(self.sends()), sends_before + 1)
        self.assertIn("❌ 失败：服务过载（529），约 0 秒后再试一次；这次再不成才暂停", self.tick_result())
        self.assertEqual(self.anchor_of(session_id), anchor)
        self.run_keepalive()
        failed_again, retried = self.ticks_of(session_id)
        self.assertEqual(retried["status"], "done")
        session = self.state.get_session(session_id)
        self.assertEqual((session["keepalive_paused"], session["keepalive_misses"]), (None, 0))
        self.assertEqual(self.state.keepalive_totals(session_id)[0], 1)
        self.assertEqual(self.state.keepalive_streak(session_id)[0], 1)
        self.assertEqual(self.anchor_of(session_id)[0], retried["queue_order"])
        card = self.tick_result()
        self.assertIn("🌡️ **保温** · 共 2 次", card)
        self.assertIn("命中 2,998", card)
        self.assertEqual(len(self.sends()), sends_before + 1)
        self.run_keepalive()
        self.assertEqual([t["status"] for t in self.ticks_of(session_id)], ["failed", "done", "done"])

    def test_a_retry_that_fails_too_pauses_and_says_it_retried(self) -> None:
        session_id = self.overloaded("5")
        self.run_keepalive()
        self.run_keepalive()
        self.assertEqual([t["status"] for t in self.ticks_of(session_id)], ["failed", "failed"])
        paused = self.state.get_session(session_id)["keepalive_paused"]
        self.assertEqual(paused, "保温请求未完成（failed）；529 过载后已重试过一次")
        self.assertIn("🌡️ 保温请求未完成（failed）；529 过载后已重试过一次，保温暂停。", self.sends()[-1])
        self.run_keepalive()
        self.run_keepalive()
        self.assertEqual(len(self.ticks_of(session_id)), 2)

    def test_a_restart_neither_loses_the_retry_nor_adds_one(self) -> None:
        session_id = self.overloaded("5")
        self.run_keepalive()
        self.restart_executor()
        self.run_keepalive()
        self.assertEqual(len(self.ticks_of(session_id)), 2)
        self.assertIn("重试过一次", self.state.get_session(session_id)["keepalive_paused"])
        self.restart_executor()
        self.run_keepalive()
        self.run_keepalive()
        self.assertEqual(len(self.ticks_of(session_id)), 2)
        self.deliver("/keepalive on")
        self.run_keepalive()
        ticks = self.ticks_of(session_id)
        self.assertEqual(len(ticks), 3)
        self.assertIsNone(json.loads(ticks[-1]["runtime"] or "{}").get("retry_at"))
        self.assertEqual(self.state.get_session(session_id)["keepalive_paused"], "保温请求未完成（failed）")
        self.run_keepalive()
        self.assertEqual(len(self.ticks_of(session_id)), 3)

    def keepalive_on_after_a_used_retry(self, times: str) -> tuple[str, int]:
        session_id = self.overloaded(times)
        self.run_keepalive()
        self.run_keepalive()
        self.assertIn("重试过一次", self.state.get_session(session_id)["keepalive_paused"])
        return session_id, len(self.sends())

    def test_keepalive_on_after_a_used_retry_on_a_lapsed_cache_stays_quiet(self) -> None:
        session_id, before = self.keepalive_on_after_a_used_retry("2")
        self.shut_window()
        self.deliver("/keepalive on")
        self.assertIn("缓存已过期", self.sends()[-1])
        self.run_keepalive()
        self.run_keepalive()
        self.assertEqual(len(self.sends()), before + 1)
        self.assertIsNone(self.state.get_session(session_id)["keepalive_paused"])
        self.assertEqual(len(self.ticks_of(session_id)), 2)

    def test_keepalive_on_after_a_used_retry_on_a_live_cache_ticks_as_usual(self) -> None:
        session_id, before = self.keepalive_on_after_a_used_retry("2")
        self.deliver("/keepalive on")
        self.run_keepalive()
        self.assertEqual([t["status"] for t in self.ticks_of(session_id)], ["failed", "failed", "done"])
        self.assertIsNone(self.state.get_session(session_id)["keepalive_paused"])
        self.assertFalse([s for s in self.sends()[before:] if "保温暂停" in s])

    def test_a_retry_promised_near_the_edge_is_one_that_can_still_go(self) -> None:
        from coding_wand.executor import KEEPALIVE_SCAN_SECONDS as scan
        edge = 3600 - keepalive.RETRY_DELAY - scan - keepalive.RETRY_MARGIN
        self.assertTrue(keepalive.retry_fits(0.0, edge, 3600, scan=scan))
        self.assertFalse(keepalive.retry_fits(0.0, edge + 1, 3600, scan=scan))
        self.assertTrue(keepalive.retry_fits(0.0, edge + 1, 3600))
        session_id = self.overloaded("5", delay=60.0)
        self.patch_keepalive(WINDOW=dict(keepalive.WINDOW, claude=(140.0, 140.0)))
        self.run_keepalive()
        (tick,) = self.ticks_of(session_id)
        self.assertIsNone(json.loads(tick["runtime"] or "{}").get("retry_at"))
        self.assertEqual(self.state.get_session(session_id)["keepalive_paused"], "保温请求未完成（failed）")

    def test_a_retry_held_up_until_too_close_to_the_end_is_not_sent(self) -> None:
        session_id = self.overloaded("5")
        self.run_keepalive()
        self.executor._keepalive_checked = 0.0
        self.executor.keepalive_due()
        self.patch_keepalive(RETRY_MARGIN=4000.0)
        self.run_until_idle()
        failed, skipped = self.ticks_of(session_id)
        self.assertEqual(skipped["status"], "done")
        self.assertFalse(skipped["raw_log_path"])
        self.assertIn("等过了缓存寿命", self.tick_result())
        self.run_keepalive()
        self.assertEqual(self.state.get_session(session_id)["keepalive_paused"], "保温请求未完成（failed）")
        self.assertEqual(len(self.ticks_of(session_id)), 2)

    def test_no_tick_is_planned_on_a_held_session(self) -> None:
        session_id = self.arm_keepalive()
        with self.executor.hold(session_id):
            self.executor._keepalive_checked = 0.0
            self.executor.keepalive_due()
            self.assertEqual(self.ticks_of(session_id), [])
        self.run_keepalive()
        self.assertEqual(len(self.ticks_of(session_id)), 1)

    def test_the_retry_waits_its_delay(self) -> None:
        session_id = self.overloaded("1", delay=60.0)
        self.run_keepalive()
        self.run_keepalive()
        self.assertEqual(len(self.ticks_of(session_id)), 1)
        self.assertIsNone(self.state.get_session(session_id)["keepalive_paused"])
        self.assertIn("约 60 秒后再试一次", self.tick_result())
        (failed,) = self.ticks_of(session_id)
        runtime = json.loads(failed["runtime"])
        self.assertAlmostEqual(runtime["retry_at"], time.time() + 60, delta=10)
        runtime["retry_at"] = time.time() - 1
        self.state.update_turn(failed["id"], runtime=json.dumps(runtime))
        self.run_keepalive()
        self.assertEqual([t["status"] for t in self.ticks_of(session_id)], ["failed", "done"])

    def test_a_real_turn_while_the_retry_waits_takes_its_place(self) -> None:
        session_id = self.overloaded("1", delay=60.0)
        self.run_keepalive()
        self.deliver("我回来了")
        self.run_until_idle()
        self.patch_keepalive(RETRY_DELAY=0.0, WINDOW=dict(keepalive.WINDOW, claude=(3600.0, 600.0)))
        self.run_keepalive()
        self.assertEqual(len(self.ticks_of(session_id)), 1)
        self.assertIsNone(self.state.get_session(session_id)["keepalive_paused"])

    def test_a_real_turn_that_fails_while_the_retry_waits_ends_in_the_old_pause(self) -> None:
        session_id = self.overloaded("1")
        self.run_keepalive()
        self.deliver("please fail")
        self.run_until_idle()
        self.run_keepalive()
        self.assertEqual(len(self.ticks_of(session_id)), 1)
        self.assertEqual(self.state.get_session(session_id)["keepalive_paused"], "保温请求未完成（failed）")

    def test_an_overloaded_tick_is_not_retried_unless_every_condition_holds(self) -> None:
        cases = {
            "429": ("429", {}),
            "replied": ("replied", {}),
            "cached": ("cached", {}),
            "no time": (None, {"RETRY_MARGIN": 4000.0}),
        }
        for name, (shape, patch) in cases.items():
            with self.subTest(name):
                self.setUp()
                session_id = self.overloaded("5", shape)
                if patch:
                    self.patch_keepalive(**patch)
                self.run_keepalive()
                (tick,) = self.ticks_of(session_id)
                self.assertEqual(tick["status"], "failed")
                self.assertIsNone(json.loads(tick["runtime"] or "{}").get("retry_at"))
                self.assertEqual(self.state.get_session(session_id)["keepalive_paused"], "保温请求未完成（failed）")
                self.assertIn("保温暂停", self.sends()[-1])
                self.run_keepalive()
                self.assertEqual(len(self.ticks_of(session_id)), 1)

    def test_only_words_saying_529_stand_in_for_a_missing_status(self) -> None:
        session_id = self.overloaded("1", "text")
        self.run_keepalive()
        self.run_keepalive()
        self.assertEqual([t["status"] for t in self.ticks_of(session_id)], ["failed", "done"])
        self.assertTrue(keepalive.overloaded(None, 'API Error: 529 {"type":"overloaded_error"}'))
        self.assertTrue(keepalive.overloaded(None, "Overloaded"))
        self.assertFalse(keepalive.overloaded(None, "API Error: 500 internal"))
        self.assertFalse(keepalive.overloaded(None, "read 15290 tokens"))
        self.assertFalse(keepalive.overloaded(503, "overloaded"))
        self.assertTrue(keepalive.overloaded(529, None))

    def test_a_second_failed_tick_since_the_anchor_is_not_retried(self) -> None:
        session_id = self.overloaded("5")
        earlier, _ = self.state.enqueue_turn(session_id=session_id, source_message_id=-77, prompt=keepalive.PROMPT, kind="tick")
        self.assertEqual(self.state.claim_next_turn(3)["id"], earlier["id"])
        self.state.finish_turn(earlier["id"], "failed", error="timeout")
        self.run_keepalive()
        ticks = self.ticks_of(session_id)
        self.assertEqual(len(ticks), 2)
        self.assertIsNone(json.loads(ticks[-1]["runtime"] or "{}").get("retry_at"))
        self.assertEqual(self.state.get_session(session_id)["keepalive_paused"], "保温请求未完成（failed）")

    def test_a_cache_change_before_the_retry_pauses_as_before(self) -> None:
        session_id = self.overloaded("1")
        self.run_keepalive()
        self.state.update_session(session_id, model_override="claude-sonnet-5")
        self.run_keepalive()
        self.assertEqual(len(self.ticks_of(session_id)), 1)
        self.assertIn("模型已从 `claude-opus-5` 改为 `claude-sonnet-5`", self.state.get_session(session_id)["keepalive_paused"])
        self.assertIn("保温暂停", self.sends()[-1])

    def test_a_task_the_api_refused_as_overloaded_is_not_retried(self) -> None:
        self.deliver("/new claude proj")
        previous = self.runner.build_env
        self.runner.build_env = lambda: {**previous(), "FAKE_CLAUDE_OVERLOAD": "1"}
        (queued,) = self.deliver("hello there")
        self.run_until_idle()
        self.run_until_idle()
        turns = self.state.list_turns(queued.turn["session_id"])
        self.assertEqual([(t["kind"], t["status"]) for t in turns], [("task", "failed")])
        self.assertIn("API Error: 529", self.sends()[-1])
        self.assertNotIn("再试一次", self.sends()[-1])

    def test_only_a_claude_tick_is_retried(self) -> None:
        from coding_wand.claude_runner import TurnResult
        refused = TurnResult(status="failed", final_text=None, error="API Error: 529 overloaded", cli_session_id=None,
                             actual_model=None, raw_log_path="", api_error_status=529)
        session_id = self.arm_keepalive()
        for backend in ("codex", "antigravity"):
            session = {**self.state.get_session(session_id), "backend": backend}
            self.assertIsNone(self.executor._overload_retry(session, "no-such-turn", refused))

    def test_a_failed_tick_that_named_a_model_is_not_the_anchor(self) -> None:
        session_id = self.arm_keepalive()
        before = self.anchor_of(session_id)
        tick, _ = self.state.enqueue_turn(session_id=session_id, source_message_id=-78, prompt=keepalive.PROMPT, kind="tick")
        self.state.claim_next_turn(3)
        self.state.update_turn(tick["id"], actual_model="claude-opus-5", cache_read_tokens=0, cache_write_tokens=0)
        self.state.finish_turn(tick["id"], "failed", error="API Error: 529")
        self.assertEqual(self.anchor_of(session_id), before)

    def test_a_model_fallback_is_shown_on_the_card_and_in_the_footer(self) -> None:
        self.deliver("/new claude proj")
        (queued,) = self.deliver("fallback please")
        self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "done", turn["error"])
        self.assertEqual(turn["actual_model"], "claude-opus-5-5")
        final = self.sends()[-1]
        self.assertIn(" · ⚠️ 模型降级 claude-opus-5 → claude-opus-5-5（安全降级 · 本会话） · ", final)
        cards = [call["content"] for call in self.api.calls_to("update_message")]
        self.assertTrue(any("⚠️ 模型降级 claude-opus-5 → claude-opus-5-5" in card for card in cards), cards[-1])

    def test_a_mid_turn_auto_compaction_is_said_on_the_card_and_in_the_footer(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("hello there")
        self.run_until_idle()
        self.assertNotIn("自动压缩", self.sends()[-1])
        before = len(self.sends())
        (queued,) = self.deliver("midcompact twice")
        self.run_until_idle()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "done")
        final = self.sends()[-1]
        self.assertIn(" · 本轮自动压缩 2 次 · ", final)
        self.assertEqual(sum("自动压缩" in sent for sent in self.sends()[before:]), 1)
        cards = [call["content"] for call in self.api.calls_to("update_message")]
        self.assertTrue(any("已自动压缩上下文（180k → 12k）" in card for card in cards), cards[-1])
        with i18n.use("en"):
            self.assertEqual(i18n.tr("本轮自动压缩 {count} 次", count=2), "auto-compactions this turn: 2")
        self.deliver("/compact")
        self.run_until_idle()
        self.assertIn("会话上下文已压缩", self.sends()[-1])
        self.assertNotIn("本轮自动压缩", self.sends()[-1])

    def test_a_codex_mid_turn_compaction_is_counted_in_the_footer(self) -> None:
        self.deliver("/new codex proj")
        self.deliver("midcompact please")
        self.run_until_idle()
        self.assertIn(" · 本轮自动压缩 1 次 · ", self.sends()[-1])
        self.deliver("/compact")
        self.run_until_idle()
        self.assertNotIn("本轮自动压缩", self.sends()[-1])

    def test_cost_baseline_reads_the_last_saved_total_unless_something_ran_after_it(self) -> None:
        import tempfile
        from coding_wand.claude_runner import cost_baseline
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp) / "s.jsonl"
            self.assertIsNone(cost_baseline(None))
            self.assertIsNone(cost_baseline(t))
            t.write_text('{"type":"user","message":{}}\n{"type":"cost-state","sessionId":"s","totalCostUSD":1.25}\n'
                         '{"type":"last-prompt","sessionId":"s"}\n')
            self.assertEqual(cost_baseline(t), 1.25)
            t.write_text(t.read_text() + '{"type":"assistant","message":{}}\n')
            self.assertIsNone(cost_baseline(t))
            t.write_text(t.read_text() + '{"type":"cost-state","sessionId":"s","totalCostUSD":2.5}\n')
            self.assertEqual(cost_baseline(t), 2.5)
            t.write_text('{"type":"assistant","message":{}}\n' * 3)
            self.assertIsNone(cost_baseline(t))

    def test_turn_cost_is_the_rise_over_the_previous_reported_total(self) -> None:
        self.deliver("/new claude proj")
        base_env = self.runner.build_env

        def reported(total: str):
            self.runner.build_env = lambda: {**base_env(), "FAKE_CLAUDE_COST_TOTAL": total}

        reported("0.50")
        (first,) = self.deliver("first")
        self.run_until_idle()
        self.assertIn("本轮估算 $0.50", self.sends()[-1])
        reported("0.80")
        (second,) = self.deliver("second")
        self.run_until_idle()
        self.assertIn("本轮估算 $0.30", self.sends()[-1])
        turn = self.state.get_turn(second.turn["id"])
        self.assertEqual((round(turn["cost_usd"], 2), round(turn["cost_total_usd"], 2)), (0.30, 0.80))
        reported("0.20")
        self.deliver("third")
        self.run_until_idle()
        self.assertIn("本轮估算 $0.20", self.sends()[-1])
        self.runner.build_env = base_env

    def test_result_header_names_the_prompt_and_skips_the_attachment_marker(self) -> None:
        from coding_wand.executor import result_header
        self.assertEqual(result_header("脚本都改完了，要不要再跑一遍"), "📬 **回复「脚本都改完了，要不要再跑一遍」**\n\n")
        self.assertEqual(result_header("!\n这张图是什么颜色？"), "📬 **回复「这张图是什么颜色？」**\n\n")
        self.assertEqual(result_header("!\n"), "📬 **回复**\n\n")
        long = "一" * 40
        self.assertEqual(result_header(long), "📬 **回复「" + "一" * 30 + "…」**\n\n")

    def test_a_real_turn_with_cache_evidence_resumes_a_paused_keepalive(self) -> None:
        session_id = self.arm_keepalive(FAKE_CLAUDE_CACHE_TTL="5m", FAKE_CLAUDE_CACHE_WRITE="900")
        self.run_keepalive()
        self.assertIsNotNone(self.state.get_session(session_id)["keepalive_paused"])
        self.deliver("still downgraded")
        self.run_until_idle()
        self.assertIsNotNone(self.state.get_session(session_id)["keepalive_paused"])
        self.assertNotIn("保温已恢复", self.sends()[-1])
        tiered = self.runner.build_env
        self.runner.build_env = lambda: {k: v for k, v in tiered().items() if k != "FAKE_CLAUDE_CACHE_TTL"}
        self.deliver("back on the hour tier")
        self.run_until_idle()
        session = self.state.get_session(session_id)
        self.assertEqual((session["keepalive_on"], session["keepalive_paused"], session["keepalive_misses"]),
                         (1, None, 0))
        final = self.sends()[-1]
        self.assertIn("保温已恢复", final)
        self.assertIn("back on the hour tier", final)
        self.assertTrue(final.startswith("📬 **回复「back on the hour tier」**"), final)
        self.assertLess(final.index("back on the hour tier", 10), final.index("保温已恢复"))
        self.assertIn("保温 开", final)
        self.assertNotIn("保温 暂停", final)

    def test_after_a_compaction_no_tick_goes_out_until_the_next_real_turn(self) -> None:
        session_id = self.arm_keepalive()
        self.deliver("/compact")
        self.run_until_idle()
        self.assertIsNone(self.state.get_session(session_id)["keepalive_paused"])
        self.run_keepalive()
        self.assertEqual(self.ticks_of(session_id), [])
        self.assertIn("压缩过", self.state.get_session(session_id)["keepalive_paused"])
        self.assertIn("保温暂停", self.sends()[-1])
        self.deliver("hello again")
        self.run_until_idle()
        self.assertIsNone(self.state.get_session(session_id)["keepalive_paused"])
        self.assertIn("保温已恢复", self.sends()[-1])
        self.run_keepalive()
        self.assertEqual(len(self.ticks_of(session_id)), 1)

    def test_changing_effort_holds_the_next_tick_back(self) -> None:
        self.deliver("/new codex proj")
        self.deliver("hello there")
        self.run_until_idle()
        session_id = self.session()["id"]
        self.deliver("/keepalive on")
        self.assertEqual(self.state.get_session(session_id)["last_effort"], "medium")
        self.deliver("/effort high")
        self.run_until_idle()
        self.assertIn("下一条任务完成之前不发保温", self.sends()[-1])
        self.assertIn("Effort 已从 `medium` 改为 `high`", self.sends()[-1])
        self.assertIsNone(self.state.get_session(session_id)["keepalive_paused"])
        self.wide_window()
        self.run_keepalive()
        self.assertEqual(self.ticks_of(session_id), [])
        self.assertIn("Effort 已从 `medium` 改为 `high`", self.state.get_session(session_id)["keepalive_paused"])

    def test_changing_the_model_and_back_before_the_tick_costs_nothing(self) -> None:
        session_id = self.arm_keepalive()
        self.state.update_session(session_id, model_override="claude-sonnet-5")
        self.state.update_session(session_id, model_override=None)
        self.run_keepalive()
        (tick,) = self.ticks_of(session_id)
        self.assertTrue(tick["raw_log_path"])
        self.assertIsNone(self.state.get_session(session_id)["keepalive_paused"])

    def test_a_tick_due_after_the_model_changed_is_not_posted(self) -> None:
        session_id = self.arm_keepalive()
        self.state.update_session(session_id, model_override="claude-sonnet-5")
        self.run_keepalive()
        self.assertEqual(self.ticks_of(session_id), [])
        paused = self.state.get_session(session_id)["keepalive_paused"]
        self.assertIn("模型已从 `claude-opus-5` 改为 `claude-sonnet-5`", paused)
        self.assertIn("保温暂停", self.sends()[-1])

    def test_a_tick_due_after_the_permission_mode_changed_is_not_posted(self) -> None:
        session_id = self.arm_keepalive()
        (switched,) = self.deliver("/permission manual")
        self.assertIn("切换后的第一轮读不到原来的缓存", switched.content)
        self.run_keepalive()
        self.assertEqual(self.ticks_of(session_id), [])
        self.assertIn("权限模式已从 `auto` 改为 `manual`", self.state.get_session(session_id)["keepalive_paused"])
        self.deliver("/permission auto")
        self.assertIsNone(self.executor.cache_change(self.state.keepalive_view(session_id)))
        self.deliver("/permission manual")
        self.deliver("in manual now")
        self.run_until_idle()
        self.assertIsNone(self.executor.cache_change(self.state.keepalive_view(session_id)))

    def test_a_tick_due_after_the_bots_own_tool_list_changed_is_not_posted(self) -> None:
        from unittest import mock
        from coding_wand import claude_runner as runner_module
        session_id = self.arm_keepalive()
        view = dict(self.state.keepalive_view(session_id))
        self.assertIn("bot:tools", json.loads(view["last_turn_runtime"])["settings"])
        self.assertIsNone(self.executor.cache_change(view))
        with mock.patch.object(runner_module, "UNAVAILABLE_TOOLS", ("ScheduleWakeup",)):
            self.assertEqual(self.executor.cache_change(view), "设置 `tools` 改过了，请求内容会变")
            runtime = json.loads(view["last_turn_runtime"])
            del runtime["settings"]["bot:tools"]
            self.assertIsNone(self.executor.cache_change({**view, "last_turn_runtime": json.dumps(runtime)}))
            self.run_keepalive()
            self.assertEqual(self.ticks_of(session_id), [])
            self.assertIn("设置 `tools` 改过了", self.state.get_session(session_id)["keepalive_paused"])
        self.assertIn("bot:add-dir", json.loads(view["last_turn_runtime"])["settings"])
        self.assertIsNone(self.executor.cache_change(view))
        with mock.patch.object(self.runner, "allowed_dirs", (*self.runner.allowed_dirs, "/somewhere/else")):
            self.assertEqual(self.executor.cache_change(view), "设置 `add-dir` 改过了，请求内容会变")
            runtime = json.loads(view["last_turn_runtime"])
            del runtime["settings"]["bot:add-dir"]
            self.assertIsNone(self.executor.cache_change({**view, "last_turn_runtime": json.dumps(runtime)}))

    def test_the_tool_list_in_the_fingerprint_is_the_one_the_sessions_mode_denies(self) -> None:
        self.assertEqual(self.executor.cache_settings(self.temporary.name, "auto")["bot:tools"], "0d5220d36604e6b6")
        self.assertEqual(self.executor.cache_settings(self.temporary.name, "manual")["bot:tools"], "cb102d60401ba436")
        self.assertEqual(self.executor.cache_settings(self.temporary.name)["bot:tools"],
                         self.executor.cache_settings(self.temporary.name, self.settings.claude_permission_mode)["bot:tools"])
        session_id = self.arm_keepalive()
        self.deliver("/permission manual")
        self.deliver("in manual now")
        self.run_until_idle()
        view = dict(self.state.keepalive_view(session_id))
        runtime = json.loads(view["last_turn_runtime"])
        self.assertEqual(runtime["settings"]["bot:tools"], "cb102d60401ba436")
        self.assertIsNone(self.executor.cache_change(view))
        runtime["settings"]["bot:tools"] = "0d5220d36604e6b6"
        self.assertEqual(self.executor.cache_change({**view, "last_turn_runtime": json.dumps(runtime)}),
                         "设置 `tools` 改过了，请求内容会变")

    def test_the_receipt_does_not_contradict_itself_when_a_step_made_way_and_a_permission_waits(self) -> None:
        from types import SimpleNamespace
        said: list[str] = []
        stub = SimpleNamespace(state=SimpleNamespace(finish_turn_input=lambda _id: None), _reply=lambda _session, text: said.append(text))
        action = SimpleNamespace(input={"id": 1}, session={})
        ExecutorActionHandler._delivered(stub, action, "", waiting=False, pending=True, moved=True)
        ExecutorActionHandler._delivered(stub, action, "", waiting=False, pending=True, moved=False)
        self.assertEqual(said[0], "已收到；已通知 Claude Code 把正在跑的那一步放到后台继续，好先读这条，读到时这条消息上会出现 📖。"
                                  "另有权限请求在等你回复（`允许` 或 `拒绝`）。")
        self.assertTrue(said[1].endswith("它正在等你回复权限请求（`允许` 或 `拒绝`），回复之前读不到这条。"), said[1])

    def test_a_tick_is_held_when_the_model_changed_after_it_queued(self) -> None:
        session_id = self.arm_keepalive()
        self.executor._keepalive_checked = 0.0
        self.executor.keepalive_due()
        self.state.update_session(session_id, model_override="claude-sonnet-5")
        self.run_until_idle()
        (tick,) = self.ticks_of(session_id)
        self.assertEqual(tick["status"], "done")
        self.assertFalse(tick["raw_log_path"])
        self.assertIn("模型已从 `claude-opus-5` 改为 `claude-sonnet-5`",
                      self.state.get_session(session_id)["keepalive_paused"])
        self.assertIn("这条保温没有发", self.tick_result())

    def test_a_cli_upgrade_holds_the_tick_of_a_session_last_warmed_on_the_old_one(self) -> None:
        session_id = self.arm_keepalive()
        self.cli_build("/home/u/.local/share/claude/versions/2.1.999|1|1")
        self.run_keepalive()
        self.assertEqual(self.ticks_of(session_id), [])
        paused = self.state.get_session(session_id)["keepalive_paused"]
        self.assertIn("Claude Code 从", paused)
        self.assertIn("升级到 2.1.999", paused)

    def test_a_session_that_already_ran_on_the_new_cli_keeps_warming(self) -> None:
        self.cli_build("/home/u/.local/share/claude/versions/2.1.999|1|1")
        session_id = self.arm_keepalive()
        self.run_keepalive()
        (tick,) = self.ticks_of(session_id)
        self.assertTrue(tick["raw_log_path"])
        self.assertIsNone(self.state.get_session(session_id)["keepalive_paused"])
        self.assertEqual(tick["cli_build"], "/home/u/.local/share/claude/versions/2.1.999|1|1")

    def test_switching_the_account_holds_ticks_of_caches_on_the_old_one(self) -> None:
        session_id = self.arm_keepalive()
        self.assertEqual(self.ticks_of(session_id), [])
        accounts = self.settings.claude_accounts_dir
        accounts.mkdir(parents=True, exist_ok=True)
        (accounts / "b.token").write_text("sk-ant-oat01-b\n")
        set_active_account(self.settings.state_dir, "b")
        self.run_keepalive()
        self.assertEqual(self.ticks_of(session_id), [])
        self.assertIn("Claude 账号已从 `login` 换成 `b`", self.state.get_session(session_id)["keepalive_paused"])

    def test_a_setting_that_changes_the_request_holds_the_tick_and_others_do_not(self) -> None:
        import json as _json
        session_id = self.arm_keepalive()
        self.settings.claude_home.mkdir(parents=True, exist_ok=True)
        user = self.settings.claude_home / "settings.json"
        user.write_text(_json.dumps({"theme": "light", "permissions": {"allow": ["Bash(ls:*)"]}}))
        self.run_keepalive()
        self.assertEqual(len(self.ticks_of(session_id)), 1)
        self.assertIsNone(self.state.get_session(session_id)["keepalive_paused"])
        user.write_text(_json.dumps({"alwaysThinkingEnabled": False}))
        self.run_keepalive()
        self.assertEqual(len(self.ticks_of(session_id)), 1)
        self.assertIn("`alwaysThinkingEnabled`", self.state.get_session(session_id)["keepalive_paused"])

    def test_effort_carried_per_message_keeps_the_prefix(self) -> None:
        session_id = self.arm_keepalive(FAKE_CLAUDE_PER_TURN_EFFORT="1")
        self.deliver("again")
        self.run_until_idle()
        self.state.update_session(session_id, effort_override="low")
        self.run_keepalive()
        (tick,) = self.ticks_of(session_id)
        self.assertTrue(tick["raw_log_path"])
        self.assertIsNone(self.state.get_session(session_id)["keepalive_paused"])

    def test_effort_sent_as_a_request_parameter_does_not(self) -> None:
        session_id = self.arm_keepalive(FAKE_CLAUDE_PER_TURN_EFFORT="0")
        self.deliver("again")
        self.run_until_idle()
        self.state.update_session(session_id, effort_override="low")
        self.run_keepalive()
        self.assertEqual(self.ticks_of(session_id), [])
        self.assertIn("Effort 已从 `xhigh` 改为 `low`", self.state.get_session(session_id)["keepalive_paused"])

    def test_a_compaction_the_cli_or_the_ide_did_holds_the_tick(self) -> None:
        from coding_wand.native_sync import Compaction
        session_id = self.arm_keepalive()
        self.state.record_compactions(session_id, [Compaction(
            uuid="b-auto", trigger="auto", pre_tokens=900_000, post_tokens=20_000,
            at="2999-01-01T00:00:00.000Z",
        )])
        self.run_keepalive()
        self.assertEqual(self.ticks_of(session_id), [])
        self.assertIn("压缩过", self.state.get_session(session_id)["keepalive_paused"])

    def test_a_history_rewound_elsewhere_holds_the_tick_and_one_extended_does_not(self) -> None:
        import json as _json
        session_id = self.arm_keepalive()
        session = self.state.get_session(session_id)
        path = self.runner.transcript_path(str(session["cli_session_id"]))
        tip = _json.loads(self.state.list_turns(session_id)[-1]["runtime"])["tip"]
        with path.open("a", encoding="utf-8") as handle:
            handle.write(_json.dumps({"type": "user", "uuid": "ide-1", "parentUuid": tip}) + "\n")
        self.run_keepalive()
        self.assertEqual(len(self.ticks_of(session_id)), 1)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(_json.dumps({"type": "user", "uuid": "ide-2", "parentUuid": None}) + "\n")
        self.run_keepalive()
        self.assertEqual(len(self.ticks_of(session_id)), 1)
        self.assertIn("回退、分叉或压缩", self.state.get_session(session_id)["keepalive_paused"])

    def test_state_records_without_a_uuid_appended_at_start_move_nothing(self) -> None:
        import json as _json
        from coding_wand.claude_runner import conversation_tip
        session_id = self.arm_keepalive()
        session = self.state.get_session(session_id)
        path = self.runner.transcript_path(str(session["cli_session_id"]))
        tip = _json.loads(self.state.list_turns(session_id)[-1]["runtime"])["tip"]
        native = str(session["cli_session_id"])
        with path.open("a", encoding="utf-8") as handle:
            for record in (
                {"type": "custom-title", "customTitle": "t", "sessionId": native},
                {"type": "agent-name", "agentName": "t", "sessionId": native},
                {"type": "atis-latch", "atis": "", "sessionId": native},
                {"type": "api-request-route", "provider": "p", "credential": "c", "sessionId": native},
                {"type": "isolation-latch", "side": "web", "sessionId": native},
            ):
                handle.write(_json.dumps(record) + "\n")
        self.assertEqual(conversation_tip(path), tip)
        self.run_keepalive()
        self.assertEqual(len(self.ticks_of(session_id)), 1)
        self.assertIsNone(self.state.get_session(session_id)["keepalive_paused"])

    def cli_build(self, build: str) -> None:
        self.addCleanup(setattr, cli_versions, "build_of", cli_versions.build_of)
        cli_versions.build_of = lambda binary: build

    def test_keepalive_on_clears_a_pause_but_not_the_anchor(self) -> None:
        session_id = self.arm_keepalive(FAKE_CLAUDE_CACHE_TTL="5m", FAKE_CLAUDE_CACHE_WRITE="900")
        self.run_keepalive()
        self.assertIsNotNone(self.state.get_session(session_id)["keepalive_paused"])
        self.deliver("/keepalive on")
        session = self.state.get_session(session_id)
        self.assertEqual((session["keepalive_on"], session["keepalive_paused"], session["keepalive_misses"]), (1, None, 0))

    def test_a_cache_that_already_lapsed_is_left_alone(self) -> None:
        session_id = self.arm_keepalive(due=False)
        self.shut_window()
        self.run_keepalive()
        self.assertEqual(self.ticks_of(session_id), [])
        self.assertEqual(self.state.get_session(session_id)["keepalive_on"], 1)

    def test_an_optional_budget_stops_it_and_says_which_limit(self) -> None:
        session_id = self.arm_keepalive()
        self.state.update_session(session_id, keepalive_hours=0.5)
        self.patch_keepalive(HOUR=0.0)
        self.run_keepalive()
        self.assertEqual(self.state.get_session(session_id)["keepalive_on"], 0)
        self.assertIn("已保温满 0.5 小时", self.sends()[-1])
        self.assertEqual(self.ticks_of(session_id), [])

    def test_a_tick_waits_for_this_sessions_own_turn_but_not_for_another(self) -> None:
        session_id = self.arm_keepalive()
        self.deliver("sleep 3")
        self.executor.run_once()
        self.assertEqual(self.state.count_open_turns(session_id), 1)
        self.executor._keepalive_checked = 0.0
        self.executor.keepalive_due()
        self.assertEqual(self.ticks_of(session_id), [])
        self.run_until_idle()
        self.run_keepalive()
        self.assertEqual(len(self.ticks_of(session_id)), 1)

    def test_a_busy_session_elsewhere_does_not_hold_up_the_tick(self) -> None:
        session_id = self.arm_keepalive()
        self.deliver("/new claude proj", topic="Other")
        self.deliver("sleep 3", topic="Other")
        self.executor.run_once()
        self.assertEqual(self.state.count_open_turns(), 1)
        self.assertEqual(self.state.count_open_turns(session_id), 0)
        self.run_keepalive()
        self.assertEqual(len(self.ticks_of(session_id)), 1)

    def test_a_tick_leaves_the_pending_attachments_for_the_user(self) -> None:
        session_id = self.arm_keepalive()
        self.state.add_attachment(
            session_id=session_id, message_id=9001, original_name="a.png",
            local_path=str(Path(self.temporary.name) / "a.png"),
        )
        self.run_keepalive()
        self.assertEqual(len(self.state.pending_attachments(session_id)), 1)

    def test_a_turn_arriving_while_announcing_calls_the_restart_off(self) -> None:
        from coding_wand import pending_restart

        fired: list[int] = []
        self.executor.request_restart = lambda: fired.append(1)
        self.executor.restart_idle_seconds = 0
        self.deliver("/new claude proj")
        pending_restart.arm(self.settings.state_dir, reason="测试", stream_id=STREAM, topic="Task one")
        self.assertFalse(self.executor.restart_if_armed_and_idle())

        real_send = self.transport.send_text

        def send_then_a_turn_arrives(**kwargs):
            result = real_send(**kwargs)
            self.deliver("sleep 3")
            return result

        self.transport.send_text = send_then_a_turn_arrives
        try:
            self.assertFalse(self.executor.restart_if_armed_and_idle())
        finally:
            self.transport.send_text = real_send
        self.assertEqual(fired, [])
        self.assertIsNotNone(pending_restart.read(self.settings.state_dir))
        self.run_until_idle()
        self.assertFalse(self.executor.restart_if_armed_and_idle())
        self.assertTrue(self.executor.restart_if_armed_and_idle())
        self.assertEqual(fired, [1])

    def test_restart_cancel_disarms_it(self) -> None:
        from coding_wand import pending_restart

        pending_restart.arm(self.settings.state_dir, reason="测试")
        self.handler.request_restart = lambda: None
        self.deliver("/restart cancel")
        self.assertIn("已取消待重启", self.sends()[-1])
        self.assertIsNone(pending_restart.read(self.settings.state_dir))
        self.deliver("/restart cancel")
        self.assertIn("没有待重启的安排", self.sends()[-1])
        self.deliver("/restart 乱七八糟")
        self.assertIn("只接受一个参数", self.sends()[-1])

    def test_find_scans_only_this_channel_and_links_each_hit(self) -> None:
        from test_transport import ok

        self.api.queue("get_messages", ok(found_newest=True, messages=[
            {"id": 900, "stream_id": STREAM, "display_recipient": "project-private",
             "subject": "运维", "sender_full_name": "Alice", "timestamp": 1789000000,
             "content": "昨天的备份失败了，要查一下"},
            {"id": 901, "stream_id": STREAM, "display_recipient": "project-private",
             "subject": "运维", "sender_full_name": "Coding Bot", "timestamp": 1789000100,
             "content": "备份成功，保留 7 份"},
            {"id": 902, "stream_id": STREAM, "display_recipient": "project-private",
             "subject": "运维", "sender_full_name": "Alice", "timestamp": 1789000200,
             "content": "/find 备份 失败"},
            {"id": 903, "stream_id": STREAM, "display_recipient": "project-private",
             "subject": "运维", "sender_full_name": "Coding Bot", "timestamp": 1789000300,
             "content": "在本频道 2 条消息里找到 **1** 条含 「备份」「失败」：\n\n**运维**\n- …备份失败…"},
        ]))
        self.deliver("/find 备份 失败")
        text = self.sends()[-1]
        self.assertIn("在本频道 4 条消息里找到 **1** 条含 「备份」「失败」", text)
        self.assertIn("**运维**", text)
        self.assertIn("/near/900)", text)
        self.assertNotIn("/near/901)", text)
        self.assertNotIn("/near/902)", text)
        self.assertNotIn("/near/903)", text)
        asked = [request for name, request in self.api.calls if name == "get_messages"]
        self.assertEqual([call["narrow"] for call in asked],
                         [[{"operator": "channel", "operand": STREAM}]])

    def test_find_without_a_word_explains_itself_instead_of_scanning(self) -> None:
        (reply,) = self.deliver("/find")
        self.assertIn("纯字符串", reply.content)
        self.assertNotIn("get_messages", [name for name, _ in self.api.calls])

    def test_codex_effort_reaches_the_turn_and_the_card_says_so_while_it_runs(self) -> None:
        self.deliver("/new codex proj")
        self.deliver("第一轮")
        self.run_until_idle()
        self.assertEqual(self.session()["last_effort"], "medium")
        self.deliver("/effort high")
        (queued,) = self.deliver("第二轮")
        self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "done", turn["error"])
        self.assertIn('"effort": "high"', Path(turn["raw_log_path"]).read_text(encoding="utf-8"))
        self.assertEqual(self.session()["last_effort"], "high")
        self.assertIn("· Effort high ·", self.sends()[-1])
        self.assertIn("Effort high", self.api.calls_to("update_message")[-1]["content"])

    def test_usage_refreshes_stale_accounts_over_the_api_while_the_active_one_is_fresh(self) -> None:
        import json as _json
        from coding_wand import usage_api
        accounts = self.settings.claude_accounts_dir
        accounts.mkdir(parents=True, exist_ok=True)
        (accounts / "b.token").write_text("sk-ant-oat01-b\n")
        self.settings.claude_home.mkdir(parents=True, exist_ok=True)
        (self.settings.claude_home / ".credentials.json").write_text(
            _json.dumps({"claudeAiOauth": {"accessToken": "sk-ant-oat01-login"}})
        )
        self.state.record_usage(model="claude-fable-5-1", windows={
            "five_hour": {"utilization": 0.1, "resets_at": None}}, account="login")
        self.state.record_usage(model=None, windows={
            "seven_day": {"utilization": 0.5, "resets_at": None}}, account="b")
        with self.state.connect() as connection:
            connection.execute(
                "UPDATE usage_windows SET observed_at = '2020-01-01T00:00:00+00:00' WHERE account = 'b'"
            )
        calls = []

        def opener(request, timeout):
            calls.append(request.headers["Authorization"].removeprefix("Bearer "))
            return _json.dumps({"limits": [{"kind": "session", "percent": 42, "resets_at": None}]}).encode()

        original = usage_api.fetch_windows
        usage_api.fetch_windows = lambda token, **kw: original(token, opener=opener)
        self.addCleanup(setattr, usage_api, "fetch_windows", original)
        probes = []
        self.runner.probe_usage = lambda **kw: probes.append(kw) or (None, {})
        self.addCleanup(delattr, self.runner, "probe_usage")

        self.deliver("/usage")
        self.assertEqual(calls, ["sk-ant-oat01-b"])
        self.assertEqual(probes, [])
        row = next(r for r in self.state.usage_windows()
                   if r["account"] == "b" and r["name"] == "five_hour")
        self.assertEqual(row["utilization"], 0.42)
        self.assertTrue(row["observed_at"] > "2026")

    def test_a_login_is_renewed_once_across_bot_processes(self) -> None:
        import json as _json
        import threading
        try:
            import fcntl
        except ImportError:
            self.skipTest("no flock on this system")
        from coding_wand.executor import directory_lock
        home = self.settings.claude_home
        home.mkdir(parents=True, exist_ok=True)
        credentials = home / ".credentials.json"
        credentials.write_text(_json.dumps({"claudeAiOauth": {"accessToken": "old", "expiresAt": 1000}}))
        renewed: list[Path] = []
        self.runner.refresh_credentials = lambda home, **kw: renewed.append(home)
        self.addCleanup(delattr, self.runner, "refresh_credentials")
        other = os.open(home, os.O_RDONLY)
        self.addCleanup(os.close, other)
        fcntl.flock(other, fcntl.LOCK_EX)
        worker = threading.Thread(target=self.handler._refresh_account, args=("login", home),
                                  kwargs={"seen_expiry": 1.0}, daemon=True)
        worker.start()
        worker.join(0.5)
        self.assertTrue(worker.is_alive(), "it did not wait for the other process")
        self.assertEqual(renewed, [])
        credentials.write_text(_json.dumps({"claudeAiOauth": {"accessToken": "new", "expiresAt": 4102444800000}}))
        fcntl.flock(other, fcntl.LOCK_UN)
        worker.join(20)
        self.assertFalse(worker.is_alive())
        self.assertEqual(renewed, [])
        self.handler._refresh_account("login", home, seen_expiry=4102444800.0)
        self.assertEqual(renewed, [home])
        with directory_lock(home / "missing"):
            pass

    def test_a_renewal_gives_up_on_a_login_directory_somebody_keeps(self) -> None:
        import json as _json
        try:
            import fcntl
        except ImportError:
            self.skipTest("no flock on this system")
        from coding_wand import executor as executor_module
        home = self.settings.claude_home
        home.mkdir(parents=True, exist_ok=True)
        (home / ".credentials.json").write_text(_json.dumps({"claudeAiOauth": {"accessToken": "old", "expiresAt": 1000}}))
        renewed: list[Path] = []
        self.runner.refresh_credentials = lambda home, **kw: renewed.append(home)
        self.addCleanup(delattr, self.runner, "refresh_credentials")
        other = os.open(home, os.O_RDONLY)
        self.addCleanup(os.close, other)
        fcntl.flock(other, fcntl.LOCK_EX)
        self.assertGreater(executor_module.DIRECTORY_LOCK_SECONDS, 60)
        self.addCleanup(setattr, executor_module, "DIRECTORY_LOCK_SECONDS", executor_module.DIRECTORY_LOCK_SECONDS)
        executor_module.DIRECTORY_LOCK_SECONDS = 0.5
        worker = threading.Thread(target=self.handler._refresh_account, args=("login", home),
                                  kwargs={"seen_expiry": 1.0}, daemon=True)
        started = time.monotonic()
        with self.assertLogs("coding_wand.executor", level="WARNING") as logged:
            worker.start()
            worker.join(30)
        self.assertFalse(worker.is_alive(), "still waiting for the directory")
        self.assertGreaterEqual(time.monotonic() - started, 0.5)
        self.assertEqual(renewed, [])
        self.assertEqual(len(logged.output), 1, logged.output)
        self.assertIn("could not refresh credentials for account login: another process kept its login directory",
                      logged.output[0])
        fcntl.flock(other, fcntl.LOCK_UN)
        self.handler._refresh_account("login", home, seen_expiry=1.0)
        self.assertEqual(renewed, [home])

    def test_where_the_directory_cannot_be_locked_a_login_is_still_renewed_and_only_once(self) -> None:
        import errno
        import json as _json
        from unittest import mock
        home = self.settings.claude_home
        home.mkdir(parents=True, exist_ok=True)
        credentials = home / ".credentials.json"
        entered, release, renewed = threading.Event(), threading.Event(), []

        def renew(home: Path, **_kw: Any) -> None:
            renewed.append(home)
            entered.set()
            release.wait(30)
            credentials.write_text(_json.dumps({"claudeAiOauth": {"accessToken": "new", "expiresAt": 4102444800000}}))

        self.runner.refresh_credentials = renew
        self.addCleanup(delattr, self.runner, "refresh_credentials")
        self.addCleanup(release.set)
        cases = {"no fcntl": mock.patch.dict(sys.modules, {"fcntl": None})}
        try:
            import fcntl
            cases["flock refused"] = mock.patch("fcntl.flock", side_effect=OSError(errno.EBADF, "Bad file descriptor"))
        except ImportError:
            pass
        for name, substituted in cases.items():
            with self.subTest(name), substituted:
                credentials.write_text(_json.dumps({"claudeAiOauth": {"accessToken": "old", "expiresAt": 1000}}))
                entered.clear(), release.clear(), renewed.clear()
                workers = [threading.Thread(target=self.handler._refresh_account, args=("login", home),
                                            kwargs={"seen_expiry": 1.0}, daemon=True) for _ in range(2)]
                workers[0].start()
                self.assertTrue(entered.wait(30), "the renewal did not run without the directory's lock")
                workers[1].start()
                workers[1].join(0.5)
                self.assertEqual(len(renewed), 1, "two renewals of one login at the same time")
                release.set()
                for worker in workers:
                    worker.join(30)
                    self.assertFalse(worker.is_alive())
                self.assertEqual(renewed, [home])

    def test_usage_prefers_the_api_and_falls_back_to_the_turn_probe(self) -> None:
        import json as _json
        from coding_wand import usage_api
        (self.settings.claude_home).mkdir(parents=True, exist_ok=True)
        (self.settings.claude_home / ".credentials.json").write_text(
            _json.dumps({"claudeAiOauth": {"accessToken": "sk-ant-oat01-login"}})
        )
        accounts = self.settings.claude_accounts_dir
        accounts.mkdir(parents=True, exist_ok=True)
        (accounts / "b.token").write_text("sk-ant-oat01-b\n")
        from datetime import datetime, timedelta, timezone
        soon = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
        bodies = {
            "sk-ant-oat01-login": {"limits": [
                {"kind": "weekly_all", "percent": 54, "resets_at": soon},
                {"kind": "weekly_scoped", "percent": 100, "resets_at": soon,
                 "scope": {"model": {"id": None, "display_name": "Fable"}}},
            ]},
            "sk-ant-oat01-b": {"limits": [{"kind": "session", "percent": 3, "resets_at": None}]},
        }
        calls = []

        def opener(request, timeout):
            token = request.headers["Authorization"].removeprefix("Bearer ")
            calls.append(token)
            return _json.dumps(bodies[token]).encode()

        original = usage_api.fetch_windows
        usage_api.fetch_windows = lambda token, **kw: original(token, opener=opener)
        self.addCleanup(setattr, usage_api, "fetch_windows", original)

        self.deliver("/usage")
        self.assertEqual(sorted(calls), ["sk-ant-oat01-b", "sk-ant-oat01-login"])
        self.assertEqual(
            [(r["account"], r["name"], r["utilization"], r["model"])
             for r in self.state.usage_windows() if r["account"] not in ("codex", "antigravity")],
            [("b", "five_hour", 0.03, None),
             ("login", "seven_day", 0.54, None),
             ("login", "seven_day_overage_included", 1.0, "Fable")],
        )
        usage = self.sends()[-1]
        self.assertIn("Claude 7 天窗口（Fable 专属）：已用 100%", usage)
        self.assertIn("Claude 账号 `b`", usage)

        from coding_wand.accounts import LOGIN, set_active_account

        set_active_account(self.settings.state_dir, "b")
        calls.clear()
        with self.state.connect() as connection:
            connection.execute("UPDATE usage_windows SET observed_at = '2020-01-01T00:00:00+00:00'")
        self.deliver("/usage")
        self.assertEqual(calls, ["sk-ant-oat01-b"])
        self.assertNotIn("`login`", self.sends()[-1])
        set_active_account(self.settings.state_dir, LOGIN)

        refreshes = []
        self.runner.refresh_credentials = lambda home, **kw: refreshes.append(home)
        attempts = []

        def once(token, **kw):
            attempts.append(token)
            if len(attempts) == 1:
                raise urllib.error.HTTPError(usage_api.USAGE_URL, 401, "expired", {}, None)
            return original(token, opener=opener)

        import urllib.error

        (accounts / "b").mkdir()
        (accounts / "b" / ".credentials.json").write_text(
            _json.dumps({"claudeAiOauth": {"accessToken": "sk-ant-oat01-b", "expiresAt": 4102444800000}})
        )
        usage_api.fetch_windows = once
        with self.state.connect() as connection:
            connection.execute("UPDATE usage_windows SET observed_at = '2020-01-01T00:00:00+00:00'")
        self.deliver("/usage")
        self.assertEqual(len(refreshes), 1, "one renewal after the 401")
        self.assertEqual(attempts[:2], ["sk-ant-oat01-login", "sk-ant-oat01-login"])
        self.assertIn("sk-ant-oat01-b", attempts[2:])
        self.assertNotIn("登录已过期", self.sends()[-1])

        kept = (accounts / "b" / ".credentials.json").read_text()
        (accounts / "b" / ".credentials.json").write_text(
            _json.dumps({"claudeAiOauth": {"accessToken": "", "refreshToken": "", "expiresAt": 0}})
        )
        attempts.clear()
        with self.state.connect() as connection:
            connection.execute("UPDATE usage_windows SET observed_at = '2020-01-01T00:00:00+00:00'")
        self.deliver("/usage")
        self.assertIn("账号 b 的登录已失效", self.sends()[-1])
        self.assertNotIn("sk-ant-oat01-b", attempts)
        (accounts / "b" / ".credentials.json").write_text(kept)
        del self.runner.refresh_credentials

        import urllib.error
        usage_api.fetch_windows = lambda token, **kw: (_ for _ in ()).throw(
            urllib.error.HTTPError(usage_api.USAGE_URL, 403, "scope", {}, None)
        )
        with self.state.connect() as connection:
            connection.execute("UPDATE usage_windows SET observed_at = '2020-01-01T00:00:00+00:00'")
        self.deliver("/usage")
        self.assertNotIn("403", self.sends()[-1])
        fresh = [r for r in self.state.usage_windows()
                 if r["account"] == "login" and r["observed_at"] > "2026"]
        self.assertTrue(fresh, "the probe should have refreshed the active account")

        usage_api.fetch_windows = lambda token, **kw: (_ for _ in ()).throw(OSError("no network"))
        self.state.record_usage(model=None, windows={}, account="login")
        with self.state.connect() as connection:
            connection.execute("UPDATE usage_windows SET observed_at = '2020-01-01T00:00:00+00:00'")
        self.deliver("/usage")
        self.assertIn("five_hour", [r["name"] for r in self.state.usage_windows()])
        self.assertIn("账号 login", self.sends()[-1] + "账号 login")

    def test_close_reply_names_the_reattach_command(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("/close")
        self.assertIn("可在别的话题用 `/attach` 重新绑定", self.sends()[-1])
        self.deliver("/new claude proj")
        cli_id = "6f1c2b3a-4d5e-4f60-8a9b-0c1d2e3f4a5b"
        self.state.update_session(self.session()["id"], cli_session_id=cli_id)
        self.deliver("/close")
        self.assertIn(f"`/attach claude {cli_id}`", self.sends()[-1])
        self.assertIsNone(self.state.resolve_session(stream_id=STREAM, topic="Task one"))

    def test_task_runs_reports_progress_and_delivers_result(self) -> None:
        self.deliver("/new claude proj")
        (queued,) = self.deliver("看看 tool 和 todo")
        turn_id = queued.turn["id"]

        self.run_until_idle()

        turn = self.state.get_turn(turn_id)
        self.assertEqual(turn["status"], "done")
        self.assertEqual(turn["final_text"], "完成：看看 tool 和 todo" + DELIVERY_NOTE)
        self.assertEqual(turn["actual_model"], "claude-opus-5")
        self.assertIsNotNone(turn["progress_message_id"])
        self.assertTrue(Path(turn["raw_log_path"]).exists())
        session = self.session()
        self.assertTrue(session["cli_session_id"])
        self.assertEqual(session["last_model"], "claude-opus-5")

        sends = self.sends()
        self.assertIn("已新建 claude 会话", sends[0])
        self.assertIn("任务已启动", sends[1])
        self.assertTrue(sends[-1].startswith("📬 **回复「看看 tool 和 todo」**\n\n完成：看看 tool 和 todo" + DELIVERY_NOTE + "\n\n---\n\n*模型 claude-opus-5 · Effort xhigh · 权限 auto · 思考 开 · 用时 "), sends[-1])
        self.assertIn("$0.01", sends[-1])
        self.assertIn("*模型 claude-opus-5 · 权限 auto · 思考 开 · 上下文 3k/167k（2%） · 保温 关 · 账号 login · 用时 ", self.api.calls_to("update_message")[-1]["content"])
        progress = self.api.calls_to("update_message")[-1]["content"]
        self.assertIn("**Read** · 正在读取 `README.md`", progress)
        self.assertIn("🔄 第二步", progress)
        self.assertIn("进度记录已结束", progress)
        self.assertEqual(self.executor.outbox.get(1)["status"], "sent")
        mid = queued.turn["source_message_id"]
        self.assertEqual(self.api.reactions(), [f"+hourglass:{mid}", f"-hourglass:{mid}", f"+eyes:{mid}", f"-eyes:{mid}", f"+check:{mid}"])

    def test_second_turn_resumes_and_model_override_applies(self) -> None:
        self.deliver("/new claude proj")
        (first_turn,) = self.deliver("第一轮")
        self.run_until_idle()
        first_id = self.session()["cli_session_id"]
        first_raw = Path(self.state.get_turn(first_turn.turn["id"])["raw_log_path"]).read_text(encoding="utf-8").splitlines()[0]
        self.assertNotIn('"--model"', first_raw)

        (pinned,) = self.deliver("第二轮，沿用模型")
        self.run_until_idle()
        pinned_raw = Path(self.state.get_turn(pinned.turn["id"])["raw_log_path"]).read_text(encoding="utf-8").splitlines()[0]
        self.assertIn('"--resume"', pinned_raw)
        self.assertIn('"--model", "claude-opus-5"', pinned_raw)

        self.deliver("/model haiku")
        self.assertIn("下一条任务起使用模型 `haiku`", self.sends()[-1])
        (queued,) = self.deliver("第二轮")
        self.run_until_idle()

        self.assertEqual(self.session()["cli_session_id"], first_id)
        raw = Path(self.state.get_turn(queued.turn["id"])["raw_log_path"]).read_text(encoding="utf-8").splitlines()[0]
        self.assertIn('"--resume"', raw)
        self.assertIn(f'"{first_id}"', raw)
        self.assertIn('"--model", "haiku"', raw)
        self.assertNotIn('"--name"', raw)
        (status,) = self.deliver("/status")
        self.assertIn("模型：haiku（固定），最近完成的一轮实际相同", status.content)

    def test_a_follow_up_wakes_a_long_sleep_and_says_so(self) -> None:
        self.deliver("/new claude proj")
        (queued,) = self.deliver("BASH: sleep 600")
        self.executor.run_once()
        turn_id = queued.turn["id"]
        deadline = time.monotonic() + 10
        while not self.runner.is_waiting(turn_id) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(self.runner.is_waiting(turn_id))
        self.deliver("先停一下，看这个")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        self.assertIn("已收到；它正在 sleep 等待，已叫醒它先读这条，读到时这条消息上会出现 📖。", self.sends())
        final = self.state.get_turn(turn_id)["final_text"]
        self.assertIn("bash updated rc=75", final)
        self.assertIn("先停一下，看这个", final)

    def test_a_follow_up_that_moves_a_running_step_says_so(self) -> None:
        started = Path(self.temporary.name) / "workspaces" / "proj" / "yield-started"
        for language, said in (("zh", "已收到；已通知 Claude Code 把正在跑的那一步放到后台继续，好先读这条，读到时这条消息上会出现 📖。"),
                               ("en", "Got it. The Bot has asked Claude Code to carry on with its current step in the background, "
                                      "so that it reads this first. You'll see 📖 on your message when it has.")):
            started.unlink(missing_ok=True)
            self.deliver("/new claude proj")
            self.deliver(f"/language {language}")
            (queued,) = self.deliver("YIELD bash secs=3")
            self.executor.run_once()
            deadline = time.monotonic() + 10
            while not started.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            (action,) = self.deliver("先看这个")
            self.assertTrue(self.executor.wait_idle(20))
            self.executor.run_once()
            self.assertIn(said, self.sends(), language)
            self.assertIn(f"+book:{action.input['source_message_id']}", self.api.reactions())
            turn = self.state.get_turn(queued.turn["id"])
            self.assertEqual(turn["status"], "done", language)
            self.assertIn("已读追加：先看这个", turn["final_text"])
            self.assertIn("后台步骤 by1 完成。", turn["final_text"])
            answer = next(m for m in self.sends() if m.startswith("💬") and "先看这个" in m)
            self.assertTrue(answer.endswith("已读追加：先看这个"), answer)
            final = next(m for m in reversed(self.sends()) if m.startswith("📬"))
            pointer = "（这一段已在上面的「💬 中途回答」里发过。）" if language == "zh" else "(You've already had this part above, as a “💬 Mid-turn answer”.)"
            self.assertIn(pointer + "\n\n---\n\n后台步骤 by1 完成。", final, language)
            self.assertNotIn("已读追加：先看这个", final, language)
            self.assertEqual(turn["final_text"], "已读追加：先看这个\n\n---\n\n后台步骤 by1 完成。")


    def midturn_posts(self) -> list[str]:
        return [content for content in self.sends() if content.startswith("💬")]

    def readmid(self, prompt: str, *follow_ups: str, language: str = "zh") -> str:
        ready = Path(self.temporary.name) / "workspaces" / "proj" / "readmid-ready"
        ready.unlink(missing_ok=True)
        self.deliver("/new claude proj")
        self.deliver(f"/language {language}")
        (queued,) = self.deliver(prompt)
        self.executor.run_once()
        deadline = time.monotonic() + 10
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        for text in follow_ups:
            (action,) = self.deliver(text)
            self.assertEqual(type(action).__name__, "TurnInput")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        return queued.turn["id"]

    def card_texts(self) -> str:
        return "\n".join(call["content"] for call in self.api.calls_to("update_message"))

    def test_the_text_after_a_follow_up_is_read_is_posted_on_its_own(self) -> None:
        turn_id = self.readmid("READMID", "现在进行到哪了")
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「现在进行到哪了」**\n\n现在进行到哪了"])
        card = self.card_texts()
        self.assertIn("现在进行到哪了", card)
        self.assertNotIn("答：", card)
        self.assertIn("先说一句。", card)
        turn = self.state.get_turn(turn_id)
        self.assertEqual(turn["status"], "done", turn["error"])
        self.assertEqual(turn["final_text"], "完成：READMID")
        self.assertTrue(self.sends()[-1].startswith("📬 **回复「READMID」**\n\n完成：READMID"), self.sends()[-1])
        self.assertEqual(self.executor._read_unanswered, {})

    def test_a_follow_up_answered_by_the_last_text_gets_no_mid_turn_message(self) -> None:
        turn_id = self.readmid("READMID end", "还要多久")
        self.assertEqual(self.midturn_posts(), [])
        self.assertEqual(self.state.get_turn(turn_id)["final_text"], "还要多久")
        (queued,) = self.deliver("sleep 1")
        self.executor.run_once()
        self.wait_active(queued.turn["id"])
        self.deliver("换个说法")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        self.assertEqual(self.midturn_posts(), [])
        self.assertIn("完成：换个说法", self.sends()[-1])

    def test_several_follow_ups_read_before_the_next_text_make_one_message(self) -> None:
        self.readmid("READMID two", "第一个问题", "第二个问题")
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「第二个问题」等 2 条**\n\n第二个问题"])

    def test_progress_without_a_follow_up_posts_nothing_extra(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("tool 和 progress link")
        self.run_until_idle()
        self.assertIn("先看一下文件。", self.card_texts())
        self.assertEqual(self.midturn_posts(), [])

    def test_a_mid_turn_answer_that_cannot_be_posted_leaves_the_turn_done(self) -> None:
        real_send = self.executor.transport.send_text

        def send_text(**kwargs):
            if str(kwargs.get("content", "")).startswith("💬"):
                raise RuntimeError("refused")
            return real_send(**kwargs)

        self.executor.transport.send_text = send_text
        with self.assertLogs("coding_wand.executor", level="ERROR") as logged:
            turn_id = self.readmid("READMID", "现在进行到哪了")
        self.assertIn("could not post the mid-turn answer", "\n".join(logged.output))
        turn = self.state.get_turn(turn_id)
        self.assertEqual(turn["status"], "done", turn["error"])
        self.assertEqual(turn["final_text"], "完成：READMID")
        self.assertIn("现在进行到哪了", self.card_texts())
        self.assertEqual(self.midturn_posts(), [])

    def test_the_mid_turn_answer_header_in_english(self) -> None:
        self.readmid("READMID", "where are we", language="en")
        self.assertEqual(self.midturn_posts(), ["💬 **Mid-turn answer to “where are we”**\n\nwhere are we"])
        from coding_wand.executor import midturn_header
        with i18n.use("en"):
            self.assertEqual(midturn_header(["a", "b c\nmore"]), "💬 **Mid-turn answer to “b c” and others (2 messages)**\n\n")
            self.assertEqual(midturn_header(["!"]), "💬 **Mid-turn answer**\n\n")
        with i18n.use("zh"):
            self.assertEqual(midturn_header(["!"]), "💬 **中途回答**\n\n")
            self.assertEqual(midturn_header(["一" * 40]), f"💬 **中途回答「{'一' * 30}…」**\n\n")

    def test_a_follow_up_read_but_never_answered_leaves_nothing_behind(self) -> None:
        turn_id = self.readmid("READMID end", "还要多久")
        self.assertEqual(self.executor._read_unanswered, {})
        self.executor.note_read(turn_id, "来晚了")
        self.assertEqual(self.executor._read_unanswered, {})
        self.deliver("tool")
        self.run_until_idle()
        self.assertEqual(self.midturn_posts(), [])


    def reminders(self) -> list[str]:
        log = Path(self.temporary.name) / "workspaces" / "proj" / "readmid-steers"
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []

    def test_an_unmarked_text_right_after_the_read_is_still_the_answer(self) -> None:
        self.readmid("READMID plain", "现在进行到哪了")
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「现在进行到哪了」**\n\n回：现在进行到哪了"])
        self.assertEqual(self.reminders(), [])

    def test_a_marked_answer_after_a_tool_call_is_posted_without_its_mark(self) -> None:
        turn_id = self.readmid("READMID late", "现在进行到哪了")
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「现在进行到哪了」**\n\n现在进行到哪了"])
        self.assertNotIn("答：", self.card_texts())
        self.assertEqual(self.reminders(), [unanswered_note("zh")])
        self.assertEqual(self.state.get_turn(turn_id)["final_text"], "完成：READMID late")

    def test_an_answer_lost_to_thinking_gets_one_reminder_and_no_wrong_post(self) -> None:
        turn_id = self.readmid("READMID think", "现在进行到哪了")
        self.assertIn("接着改代码。", self.card_texts())
        self.assertEqual(self.reminders(), [unanswered_note("zh")])
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「现在进行到哪了」**\n\n现在进行到哪了"])
        self.assert_reminder_is_the_bots(turn_id)

    def assert_reminder_is_the_bots(self, turn_id: str) -> None:
        self.assertFalse([m for m in self.sends() if "你读到了用户刚才的消息" in m or "you have read the user" in m])
        self.assertEqual(len([r for r in self.api.reactions() if r.startswith("+book:")]), 1)
        self.assertEqual(len(self.state.turn_inputs_for(turn_id)), 1)
        turn = self.state.get_turn(turn_id)
        self.assertEqual(turn["status"], "done", turn["error"])
        self.assertNotIn("⚠️", turn["final_text"])
        for language in ("zh", "en"):
            self.assertEqual(typed_text("A" + followup_note(language) + "\n\n" + unanswered_note(language)), "A")
            self.assertEqual(typed_text(unanswered_note(language)), "")

    def test_a_follow_up_never_answered_is_reminded_three_times_and_no_more_and_nothing_is_posted(self) -> None:
        from coding_wand import executor as executor_module
        self.assertEqual(executor_module.REMINDERS, 3)
        turn_id = self.readmid("READMID ignore", "顺便把日志也看一下")
        self.assertEqual(self.reminders(), [unanswered_note("zh")] * 3)
        self.assertIn("接着改代码。", self.card_texts())
        self.assertEqual(self.midturn_posts(), [])
        self.assert_reminder_is_the_bots(turn_id)


    def unanswered(self, turn_id: str = "t-remind"):
        self.executor._workers[turn_id] = threading.current_thread()
        self.addCleanup(self.executor._workers.pop, turn_id, None)
        self.addCleanup(self.executor._read_unanswered.pop, turn_id, None)
        self.executor.note_read(turn_id, "第一条")
        return self.executor._read_unanswered[turn_id]

    def test_a_new_follow_up_is_reminded_about_afresh(self) -> None:
        from coding_wand.executor import REMINDERS
        state = self.unanswered()
        state.reminders, state.fresh = REMINDERS, False
        self.executor.note_read("t-remind", "第二条")
        self.assertEqual((state.typed, state.reminders, state.fresh), (["第一条", "第二条"], 0, True))

    def test_a_reminder_that_was_not_taken_does_not_keep_the_next_one_back(self) -> None:
        state = self.unanswered()

        class Runner:
            def __init__(self, outcome: object) -> None:
                self.outcome, self.on_read = outcome, None

            def send_input(self, turn_id: str, note: str, *, on_read, nudge: bool) -> bool:
                self.on_read = on_read
                if isinstance(self.outcome, Exception):
                    raise self.outcome
                return bool(self.outcome)

        state.reminders, state.reminding = 1, True
        self.executor._remind(Runner(False), "t-remind", "zh")
        self.assertFalse(state.reminding)
        state.reminding = True
        with self.assertLogs("coding_wand.executor", level="ERROR"):
            self.executor._remind(Runner(RuntimeError("gone")), "t-remind", "zh")
        self.assertFalse(state.reminding)
        state.reminding = True
        taken = Runner(True)
        self.executor._remind(taken, "t-remind", "zh")
        self.assertTrue(state.reminding)
        taken.on_read()
        self.assertFalse(state.reminding)

    def test_a_question_of_the_models_own_ends_the_reminding_and_a_compaction_gets_no_progress_updates(self) -> None:
        from coding_wand.executor import REMINDERS
        seen: dict = {"on_update": []}
        real = self.runner.run_turn

        def run_turn(**kwargs):
            callbacks = kwargs["callbacks"]
            seen["on_update"].append(callbacks.on_update is not None)
            if "问一下" in kwargs["prompt"]:
                self.executor.note_read(kwargs["turn_id"], "顺便看下日志")
                callbacks.on_ask("要哪个？", (("要哪个？", ("甲", "乙")),))
                callbacks.on_step()
                state = self.executor._read_unanswered[kwargs["turn_id"]]
                seen["after_ask"] = (state.reminders, state.reminding, list(state.typed), state.fresh)
            return real(**kwargs)

        self.runner.run_turn = run_turn
        self.deliver("/new claude proj")
        self.deliver("问一下 hello")
        self.run_until_idle()
        self.assertEqual(seen["after_ask"], (REMINDERS, False, ["顺便看下日志"], False))
        self.deliver("/compact")
        self.run_until_idle()
        self.assertEqual(seen["on_update"], [True, False])

    def test_after_the_reminder_only_a_marked_text_is_the_answer(self) -> None:
        turn_id = self.readmid("READMID ignore chatty", "顺便把日志也看一下")
        self.assertEqual(self.reminders(), [unanswered_note("zh")] * 3)
        self.assertIn("接着改代码。", self.card_texts())
        self.assertEqual(self.midturn_posts(), [])
        self.assert_reminder_is_the_bots(turn_id)

    def test_the_answer_mark_and_the_reminder_in_english(self) -> None:
        turn_id = self.readmid("READMID think", "where are we", language="en")
        self.assertEqual(self.reminders(), [unanswered_note("en")])
        self.assertEqual(self.midturn_posts(), ["💬 **Mid-turn answer to “where are we”**\n\nwhere are we"])
        self.assert_reminder_is_the_bots(turn_id)


    def test_a_progress_update_answers_the_follow_up_without_a_mark_and_brings_no_reminder(self) -> None:
        turn_id = self.readmid("READMID update", "现在进行到哪了")
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「现在进行到哪了」**\n\n告诉用户：现在进行到哪了"])
        self.assertRegex(self.card_texts(), r"\*\*\d+\. 进度\*\*\n告诉用户：现在进行到哪了")
        self.assertEqual(self.reminders(), [])
        turn = self.state.get_turn(turn_id)
        self.assertEqual((turn["status"], turn["final_text"]), ("done", "完成：READMID update"), turn["error"])
        self.assertEqual(self.executor._read_unanswered, {})

    def test_without_agent_say_a_progress_update_after_the_model_went_on_still_answers_and_ends_the_reminding(self) -> None:
        turn_id = self.readmid("READMID update late", "现在进行到哪了")
        self.assertEqual(self.reminders(), [unanswered_note("zh")])
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「现在进行到哪了」**\n\n告诉用户：现在进行到哪了"])
        self.assertEqual(self.state.get_turn(turn_id)["final_text"], "完成：READMID update late")

    def test_with_agent_say_a_progress_update_answers_only_as_the_first_thing_after_the_read(self) -> None:
        self.offer_commands()
        turn_id = self.readmid("READMID update late", "现在进行到哪了")
        self.assertEqual(self.midturn_posts(), [])
        self.assertRegex(self.card_texts(), r"\*\*\d+\. 进度\*\*\n告诉用户：现在进行到哪了")
        self.assertEqual(self.reminders(), [unanswered_note("zh", send=True)] * 3)
        self.assertEqual(self.state.get_turn(turn_id)["final_text"], "完成：READMID update late")
        self.readmid("READMID update", "还要多久")
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「还要多久」**\n\n告诉用户：还要多久"])
        self.assertEqual(len(self.reminders()), 3)

    def test_a_question_line_in_a_progress_update_goes_on_the_card(self) -> None:
        self.readmid("READMID update ask", "现在进行到哪了")
        (card,) = [c for c in self.sends() if "待你处理 · Claude Code" in c]
        self.assertIn("**1.** ❓ 要不要顺便清缓存？", card)
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「现在进行到哪了」**\n\n告诉用户：现在进行到哪了\n❓ 要不要顺便清缓存？"])

    def test_a_sub_agents_thinking_text_is_not_shown_and_answers_nothing(self) -> None:
        self.readmid("READMID update child", "现在进行到哪了")
        self.assertNotIn("子 agent 自己的话", self.card_texts())
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「现在进行到哪了」**\n\n告诉用户：现在进行到哪了"])

    def test_a_progress_update_with_nobody_asking_is_progress_and_an_empty_block_is_nothing(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("please update mid-turn")
        self.run_until_idle()
        progress = next(c["content"] for c in reversed(self.api.calls_to("update_message")) if "本轮进度" in c["content"])
        self.assertRegex(progress, r"\*\*\d+\. 进度\*\*\n先跑一遍测试，看哪几个失败。")
        self.assertEqual(self.midturn_posts(), [])
        self.assertTrue(self.sends()[-1].startswith("📬 **回复「please update mid-turn」**\n\n完成：please update mid-turn"), self.sends()[-1])
        from coding_wand.claude_runner import progress_update

        def reply(*blocks: dict) -> dict:
            return {"type": "assistant", "message": {"content": list(blocks)}}
        self.assertIsNone(progress_update(reply({"type": "thinking", "thinking": "", "signature": "x"}, {"type": "text", "text": "正文"})))
        self.assertIsNone(progress_update(reply({"type": "thinking", "thinking": " \n", "signature": "x"})))
        self.assertIsNone(progress_update(reply({"type": "redacted_thinking", "data": "x"})))
        self.assertIsNone(progress_update({"type": "user", "message": {"content": [{"type": "thinking", "thinking": "不是模型的"}]}}))
        self.assertEqual(progress_update(reply({"type": "thinking", "thinking": " 甲 "}, {"type": "thinking", "thinking": "乙"})), "甲\n\n乙")


    def offer_commands(self) -> Path:
        from coding_wand.__main__ import _task_commands
        root = Path(self.temporary.name)
        self.executor.send_root = root / "send"
        self.executor.send_bin = _task_commands(root / "bin")
        stop = threading.Event()

        def look() -> None:
            while not stop.is_set():
                self.executor.take_says()
                stop.wait(0.02)

        thread = threading.Thread(target=look, daemon=True, name="test-spool")
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(stop.set)
        return root / "send"

    def said(self) -> list[list]:
        log = Path(self.temporary.name) / "workspaces" / "proj" / "readmid-says"
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []

    def test_what_agent_say_carries_answers_the_follow_up_as_a_text_does(self) -> None:
        from coding_wand import say_spool
        self.offer_commands()
        turn_id = self.readmid("READMID say", "现在进行到哪了")
        self.assertEqual(self.said(), [[0, say_spool.HANDED]])
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「现在进行到哪了」**\n\n现在进行到哪了"])
        card = self.card_texts()
        self.assertRegex(card, r"\*\*\d+\. 进度\*\*\n现在进行到哪了")
        self.assertNotIn("答：", card.replace("agent-say 答：", ""))
        self.assertEqual(self.reminders(), [])
        turn = self.state.get_turn(turn_id)
        self.assertEqual((turn["status"], turn["final_text"]), ("done", "完成：READMID say"), turn["error"])
        self.assertEqual(self.executor._says, {})
        self.assertEqual(self.executor._read_unanswered, {})

    def test_the_former_name_of_the_command_answers_and_brings_no_reminder_either(self) -> None:
        from coding_wand import say_spool
        self.offer_commands()
        turn_id = self.readmid("READMID say former", "现在进行到哪了")
        self.assertIn('"command": "zcb-say ', Path(self.state.get_turn(turn_id)["raw_log_path"]).read_text(encoding="utf-8"))
        self.assertEqual(self.said(), [[0, say_spool.HANDED]])
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「现在进行到哪了」**\n\n现在进行到哪了"])
        self.assertEqual(self.reminders(), [])

    def test_the_former_name_of_the_command_in_a_line_of_others_brings_no_reminder(self) -> None:
        self.offer_commands()
        self.readmid("READMID say former chained", "现在进行到哪了")
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「现在进行到哪了」**\n\n现在进行到哪了"])
        self.assertEqual(self.reminders(), [])

    def test_agent_say_takes_a_long_text_of_several_paragraphs_and_its_question_goes_on_the_card(self) -> None:
        self.offer_commands()
        self.readmid("READMID say long", "现在进行到哪了")
        whole = "现在进行到哪了\n\n第二段：`a*b` 和 $HOME 原样。\n\n❓ 要不要顺便清缓存？"
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「现在进行到哪了」**\n\n" + whole])
        (card,) = [c for c in self.sends() if "待你处理 · Claude Code" in c]
        self.assertIn("**1.** ❓ 要不要顺便清缓存？", card)
        self.assertRegex(card, r"清缓存？\n\*（进度第 \d+ 条 · \d\d:\d\d）\*")
        self.assertEqual(self.reminders(), [])
        self.assertEqual([code for code, _ in self.said()], [0])

    def test_agent_say_without_a_follow_up_is_progress_and_its_question_gets_the_card(self) -> None:
        self.offer_commands()
        self.deliver("/new claude proj")
        self.deliver("please say mid-turn")
        self.run_until_idle()
        self.assertEqual(self.midturn_posts(), [])
        (card,) = [c for c in self.sends() if "待你处理 · Claude Code" in c]
        self.assertIn("**1.** ❓ 要不要顺便清缓存？", card)
        progress = next(c["content"] for c in reversed(self.api.calls_to("update_message")) if "本轮进度" in c["content"])
        self.assertRegex(progress, r"\*\*\d+\. 进度\*\*\n在跑测试，还要两分钟。\n\n跑完再看日志。\n❓ 要不要顺便清缓存？")
        self.assertIn("❓ 要不要顺便清缓存？", self.sends()[-1])

    def test_an_unmarked_agent_say_right_after_the_read_is_the_answer_too(self) -> None:
        self.offer_commands()
        self.readmid("READMID say plain", "现在进行到哪了")
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「现在进行到哪了」**\n\n回：现在进行到哪了"])
        self.assertEqual(self.reminders(), [])

    def test_a_call_beside_agent_say_in_the_same_reply_brings_no_reminder(self) -> None:
        self.offer_commands()
        turn_id = self.readmid("READMID say beside", "现在进行到哪了")
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「现在进行到哪了」**\n\n现在进行到哪了"])
        self.assertEqual(self.reminders(), [])
        self.assertEqual(self.state.get_turn(turn_id)["final_text"], "完成：READMID say beside")

    def test_a_call_before_agent_say_in_the_same_reply_brings_no_reminder_either(self) -> None:
        self.offer_commands()
        turn_id = self.readmid("READMID say before", "现在进行到哪了")
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「现在进行到哪了」**\n\n现在进行到哪了"])
        self.assertEqual(self.reminders(), [])
        self.assertEqual(self.state.get_turn(turn_id)["final_text"], "完成：READMID say before")


    def assert_a_line_that_also_speaks_brings_no_reminder(self, shape: str, *, more: tuple[str, ...] = ()) -> None:
        from coding_wand import say_spool
        self.offer_commands()
        turn_id = self.readmid(f"READMID say {shape}", "现在进行到哪了")
        self.assertEqual(self.said(), [[0, say_spool.HANDED]] * (1 + len(more)))
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「现在进行到哪了」**\n\n" + text for text in ("现在进行到哪了", *more)])
        self.assertEqual(self.reminders(), [])
        self.assertEqual(self.state.get_turn(turn_id)["final_text"], f"完成：READMID say {shape}")
        self.assertEqual(self.executor._read_unanswered, {})

    def test_agent_say_from_a_here_document_with_further_lines_after_it_brings_no_reminder(self) -> None:
        self.assert_a_line_that_also_speaks_brings_no_reminder("chained")

    def test_two_agent_say_in_one_line_bring_no_reminder(self) -> None:
        self.assert_a_line_that_also_speaks_brings_no_reminder("twice", more=("再补充一句。",))

    def test_agent_say_at_the_end_of_a_line_of_other_commands_brings_no_reminder(self) -> None:
        self.assert_a_line_that_also_speaks_brings_no_reminder("after")

    def test_agent_say_with_its_output_sent_away_and_a_command_after_it_brings_no_reminder(self) -> None:
        self.assert_a_line_that_also_speaks_brings_no_reminder("quiet")

    def test_an_unmarked_agent_say_in_such_a_line_right_after_the_read_is_the_answer_too(self) -> None:
        self.offer_commands()
        turn_id = self.readmid("READMID say plain chained", "现在进行到哪了")
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「现在进行到哪了」**\n\n回：现在进行到哪了"])
        self.assertEqual(self.reminders(), [])
        self.assertEqual(self.state.get_turn(turn_id)["final_text"], "完成：READMID say plain chained")

    def test_a_line_that_names_agent_say_and_never_runs_it_still_brings_the_reminder(self) -> None:
        from coding_wand import say_spool
        self.offer_commands()
        turn_id = self.readmid("READMID say unsaid", "现在进行到哪了")
        self.assertEqual(self.reminders(), [unanswered_note("zh", send=True)])
        self.assertEqual(self.said(), [[0, say_spool.HANDED]])
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「现在进行到哪了」**\n\n现在进行到哪了"])
        self.assertEqual(self.state.get_turn(turn_id)["final_text"], "完成：READMID say unsaid")

    def test_the_answer_after_a_reminder_may_come_through_agent_say(self) -> None:
        self.offer_commands()
        turn_id = self.readmid("READMID say think", "现在进行到哪了")
        self.assertEqual(self.reminders(), [unanswered_note("zh", send=True)])
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「现在进行到哪了」**\n\n现在进行到哪了"])
        self.assert_reminder_is_the_bots(turn_id)

    def test_the_same_answer_again_through_agent_say_after_the_reminder_is_not_posted_twice(self) -> None:
        from coding_wand import say_spool
        self.offer_commands()
        turn_id = self.readmid("READMID say late", "现在进行到哪了")
        self.assertEqual(self.reminders(), [unanswered_note("zh", send=True)])
        self.assertEqual(self.said(), [[0, say_spool.HANDED]])
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「现在进行到哪了」**\n\n现在进行到哪了"])
        self.assertEqual(self.state.get_turn(turn_id)["status"], "done")

    def test_each_of_the_three_reminders_names_agent_say_where_it_is_offered(self) -> None:
        self.offer_commands()
        turn_id = self.readmid("READMID say swallowed", "现在进行到哪了")
        self.assertEqual(self.reminders(), [unanswered_note("zh", send=True)] * 3)
        self.assertIn("`agent-say '答：…'`", self.reminders()[0])
        self.assertEqual(self.midturn_posts(), [])
        self.assert_reminder_is_the_bots(turn_id)

    def test_the_final_reply_does_not_repeat_what_agent_say_posted(self) -> None:
        self.offer_commands()
        turn_id = self.readmid("READMID say again", "现在进行到哪了")
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「现在进行到哪了」**\n\n现在进行到哪了"])
        final = next(m for m in reversed(self.sends()) if m.startswith("📬"))
        self.assertIn("（这一段已在上面的「💬 中途回答」里发过。）\n\n---\n\n完成：READMID say again", final)
        self.assertEqual(self.state.get_turn(turn_id)["final_text"], "现在进行到哪了\n\n---\n\n完成：READMID say again")

    def test_agent_say_in_english(self) -> None:
        self.offer_commands()
        self.readmid("READMID say", "where are we", language="en")
        self.assertEqual(self.midturn_posts(), ["💬 **Mid-turn answer to “where are we”**\n\nwhere are we"])
        self.assertEqual(self.reminders(), [])


    def assert_the_sentence_before_agent_say_is_progress(self, words: str, sentence: str) -> None:
        from coding_wand import say_spool
        self.offer_commands()
        turn_id = self.readmid(f"READMID say {words}", "现在进行到哪了")
        self.assertEqual(self.said(), [[0, say_spool.HANDED]])
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「现在进行到哪了」**\n\n现在进行到哪了"])
        self.assertRegex(self.card_texts(), r"\*\*\d+\. 进度\*\*\n" + re.escape(sentence))
        self.assertEqual(self.reminders(), [])
        self.assertEqual(self.state.get_turn(turn_id)["final_text"], f"完成：READMID say {words}")

    def test_a_sentence_of_text_before_the_agent_say_call_is_progress_and_answers_nothing(self) -> None:
        self.assert_the_sentence_before_agent_say_is_progress("preface", "我用 agent-say 回复用户。")

    def test_a_progress_update_before_the_agent_say_call_is_progress_and_answers_nothing(self) -> None:
        self.assert_the_sentence_before_agent_say_is_progress("prefaceupdate", "准备回复用户的问题。")

    def test_a_marked_agent_say_is_a_message_of_its_own_also_with_no_follow_up_open(self) -> None:
        self.offer_commands()
        self.readmid("READMID say more", "现在进行到哪了")
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「现在进行到哪了」**\n\n现在进行到哪了",
                                                "💬 **中途回答「现在进行到哪了」**\n\n再补充一句。"])
        self.assertEqual([code for code, _ in self.said()], [0, 0])
        self.assertEqual(self.reminders(), [])
        self.deliver("please say mid-turn marked")
        self.run_until_idle()
        said = "在跑测试，还要两分钟。\n\n跑完再看日志。\n❓ 要不要顺便清缓存？"
        self.assertEqual(self.midturn_posts()[2:], ["💬 **中途回答**\n\n" + said])
        from coding_wand.executor import midturn_header
        with i18n.use("en"):
            self.assertEqual(midturn_header([]), "💬 **Mid-turn answer**\n\n")

    def say_request(self, spool: Path, name: str, content: str) -> str:
        from coding_wand import say_spool
        spool.mkdir(parents=True, exist_ok=True)
        (spool / f"{name}{say_spool.ASK}").write_text(content, encoding="utf-8")
        self.assertEqual(self.executor.take_says(), 1)
        answer, taken = spool / f"{name}{say_spool.ANSWER}", spool / f"{name}{say_spool.TAKEN}"
        deadline = time.monotonic() + 30
        while taken.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(sorted(path.name for path in spool.iterdir() if path.name.startswith(name)), [answer.name])
        return answer.read_text(encoding="utf-8")

    def test_agent_say_outside_a_running_turn_is_refused_and_nothing_is_posted(self) -> None:
        from coding_wand import say_spool
        root = Path(self.temporary.name)
        self.executor.send_root, self.executor.send_bin = root / "send", root / "bin"
        self.deliver("/new claude proj")
        self.deliver("hello")
        self.run_until_idle()
        spool = root / "send" / str(self.session()["id"])
        posted, edits = len(self.sends()), len(self.api.calls_to("update_message"))
        said = json.dumps({"text": "答：晚了"}, ensure_ascii=False)
        long = json.dumps({"text": "长" * (say_spool.MAX_CHARS + 1)}, ensure_ascii=False)
        self.assertEqual(self.say_request(spool, "long", long),
                         f"太长了：最多 {say_spool.MAX_CHARS} 个字，什么都没发。分几次说，或者写进文件用 `agent-send` 发。")
        self.assertEqual(self.say_request(spool, "late", said), "`agent-say` 只在这个会话的任务进行中能用；这段话没有发出去。")
        self.assertEqual(self.say_request(root / "send" / ("0" * 32), "stray", said),
                         "`agent-say` 只在这个会话的任务进行中能用；这段话没有发出去。")
        self.assertEqual(self.say_request(spool, "broken", "not json"), "没有读到要说的话，什么都没发。")
        self.deliver("/language en")
        posted += 1
        self.assertEqual(self.say_request(spool, "late2", said),
                         "`agent-say` works only while a task of this session is running; this text was not sent.")
        self.assertEqual(self.say_request(spool, "long2", long),
                         f"Too long: {say_spool.MAX_CHARS} characters at most; nothing was sent. Say it in parts, or write it to "
                         "a file and send that with `agent-send`.")
        self.assertEqual((len(self.sends()), len(self.api.calls_to("update_message"))), (posted, edits))
        self.executor._says[str(self.session()["id"])] = lambda text: 1 / 0
        self.addCleanup(self.executor._says.clear)
        with self.assertLogs("coding_wand.executor", level="ERROR"):
            self.assertIn("ZeroDivisionError", self.say_request(spool, "boom", said))
        (spool / f"left{say_spool.ASK}").write_text(said, encoding="utf-8")
        from unittest import mock
        from coding_wand import send_spool
        for there in ((root / "send", None), (None, root / "bin"), (None, None)):
            self.executor.send_root, self.executor.send_bin = there
            with mock.patch.object(say_spool, "requests", side_effect=AssertionError("scanned")), \
                    mock.patch.object(say_spool, "sweep", side_effect=AssertionError("swept")), \
                    mock.patch.object(send_spool, "ready", side_effect=AssertionError("scanned")):
                self.assertEqual(self.executor.take_says(), 0, there)
                self.assertEqual(self.executor.deliver_sends(), 0, there)
        self.assertEqual(say_spool.requests(root / "send"), [spool / f"left{say_spool.ASK}"])

    def test_one_agent_say_that_cannot_be_handed_on_is_told_so_and_stops_neither_the_rest_nor_the_cycle(self) -> None:
        from unittest import mock
        from coding_wand import say_spool
        root = Path(self.temporary.name)
        self.executor.send_root, self.executor.send_bin = root / "send", root / "bin"
        spool = root / "send" / "s1"
        spool.mkdir(parents=True)
        for index in range(3):
            (spool / f"r{index}{say_spool.ASK}").write_text(json.dumps({"text": "x"}), encoding="utf-8")
        real, calls = threading.Thread.start, []

        def start(thread: threading.Thread) -> None:
            if thread.name == "agent-say":
                calls.append(thread)
                if len(calls) == 2:
                    raise RuntimeError("can't start new thread")
            real(thread)

        with mock.patch.object(threading.Thread, "start", start), self.assertLogs("coding_wand.executor", level="ERROR") as logged:
            self.assertEqual(self.executor.take_says(), 2)
        self.assertIn("could not be taken up", "\n".join(logged.output))
        for thread in calls[:1] + calls[2:]:
            thread.join(30)
        names = lambda: sorted(path.name for path in spool.iterdir())
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and names() != [f"r{index}{say_spool.ANSWER}" for index in range(3)]:
            time.sleep(0.02)
        self.assertEqual(names(), [f"r{index}{say_spool.ANSWER}" for index in range(3)])
        self.assertIn("RuntimeError: can't start new thread", (spool / f"r1{say_spool.ANSWER}").read_text(encoding="utf-8"))
        self.assertIn("可能没有发出去", (spool / f"r1{say_spool.ANSWER}").read_text(encoding="utf-8"))
        self.assertEqual(self.executor._say_slots._value, self.executor.SAYS_AT_ONCE)

    def test_a_burst_of_agent_say_requests_is_taken_a_few_at_once(self) -> None:
        from unittest import mock
        from coding_wand import say_spool
        root = Path(self.temporary.name)
        self.executor.send_root, self.executor.send_bin = root / "send", root / "bin"
        spool = root / "send" / "s1"
        spool.mkdir(parents=True)
        for index in range(40):
            (spool / f"r{index:03}{say_spool.ASK}").write_text(json.dumps({"text": "x"}), encoding="utf-8")
        real, held = threading.Thread.start, []

        def start(thread: threading.Thread) -> None:
            if thread.name == "agent-say":
                held.append(thread)
            else:
                real(thread)

        with mock.patch.object(threading.Thread, "start", start):
            self.assertEqual(self.executor.take_says(), self.executor.SAYS_AT_ONCE)
            self.assertEqual(self.executor.take_says(), 0)
        self.assertEqual(len(held), self.executor.SAYS_AT_ONCE)
        self.assertEqual(len(say_spool.requests(root / "send")), 40 - self.executor.SAYS_AT_ONCE)
        self.assertEqual(say_spool.requests(root / "send")[0].name, f"r{self.executor.SAYS_AT_ONCE:03}{say_spool.ASK}")
        for thread in held:
            real(thread)
        for thread in held:
            thread.join(30)
        deadline = time.monotonic() + 30
        while say_spool.requests(root / "send") and time.monotonic() < deadline:
            self.executor.take_says()
            time.sleep(0.02)
        self.assertEqual(say_spool.requests(root / "send"), [])
        self.wait_for_no_say_threads()
        self.assertEqual(self.executor._say_slots._value, self.executor.SAYS_AT_ONCE)

    def wait_for_no_say_threads(self) -> None:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and any(thread.name == "agent-say" for thread in threading.enumerate()):
            time.sleep(0.02)

    def test_the_loop_sweeps_what_agent_say_left_behind(self) -> None:
        from coding_wand import say_spool
        root = Path(self.temporary.name)
        self.executor.send_root, self.executor.send_bin = root / "send", root / "bin"
        spool = root / "send" / "s1"
        spool.mkdir(parents=True)
        old = time.time() - say_spool.STALE_SECONDS - 5
        for name in (f"k{say_spool.ANSWER}", f"e{say_spool.ASK}", f"k2{say_spool.TAKEN}"):
            (spool / name).write_text("{}", encoding="utf-8")
            os.utime(spool / name, (old, old))
        (spool / f"fresh{say_spool.ANSWER}").write_text("", encoding="utf-8")
        self.assertEqual(self.executor.take_says(), 0)
        self.assertEqual([path.name for path in spool.iterdir()], [f"fresh{say_spool.ANSWER}"])

    def test_a_turn_that_is_given_no_commands_takes_no_agent_say(self) -> None:
        root = self.offer_commands()
        self.deliver("/new claude proj")
        self.deliver("hello")
        self.run_until_idle()
        seen: list[dict] = []
        real = self.runner.run_turn

        def run_turn(**kwargs):
            seen.append(dict(self.executor._says))
            return real(**kwargs)

        self.runner.run_turn = run_turn
        self.deliver("/compact")
        self.run_until_idle()
        self.deliver("hello again")
        self.run_until_idle()
        self.assertEqual([sorted(entry) for entry in seen], [[], [str(self.session()["id"])]])
        self.assertEqual(self.executor._says, {})
        posted = len(self.sends())
        (late,) = seen[1].values()
        self.assertFalse(late("答：太晚了"))
        self.assertEqual(len(self.sends()), posted)
        self.assertTrue(root.is_dir() or not root.exists())

    def test_the_loop_takes_what_agent_say_handed_over(self) -> None:
        from unittest import mock

        def stop_here() -> int:
            self.executor._stop.set()
            self.executor._wake.set()
            raise RuntimeError("enough")
        self.addCleanup(self.executor._stop.clear)
        with mock.patch.object(self.executor, "take_says", side_effect=stop_here) as step, \
                mock.patch.object(self.executor, "run_once", side_effect=stop_here), \
                self.assertLogs("coding_wand.executor", level="ERROR"):
            self.executor._loop()
        step.assert_called_once_with()

    def test_answer_marks(self) -> None:
        from coding_wand.executor import ANSWER_SEPARATOR as sep, answer_mark, unmarked_answer
        marked = [
            ("答：在跑测试", "在跑测试"),
            ("\n 答: 在跑测试", "在跑测试"),
            ("Answer: tests are running", "tests are running"),
            ("answer: running", "running"),
            ("ANSWER：running", "running"),
            ("Answer：running", "running"),
            ("答 ：在跑", "在跑"),
            ("答：", ""),
            ("**答：** 在跑测试", "在跑测试"),
            ("*Answer:* running", "running"),
            ("__答:__在跑", "在跑"),
            ("***答：*** 在跑", "在跑"),
            ("**Answer**: running", "running"),
            ("**答**：在跑", "在跑"),
            ("**_答：_** 在跑", "在跑"),
            ("**答：在跑测试**", "**在跑测试**"),
            ("**答：在跑测试。**还要十分钟", "**在跑测试。**还要十分钟"),
            ("_Answer: running_", "_running_"),
            ("*答：先 **这个** 再那个*", "*先 **这个** 再那个*"),
            ("**答：第一段**\n\n第二段 **粗**", "**第一段**\n\n第二段 **粗**"),
            ("**答：第一段\n\n第二段 **粗**", "**第一段\n\n第二段 **粗**"),
            ("**答：** **粗**开头", "**粗**开头"),
            ("_答：看 my_file 再说_", "_看 my_file 再说_"),
            ("*答：两件事\n* 甲\n* 乙", "*两件事\n* 甲\n* 乙"),
            ("**答：在搜 `src/**/*.py`，还没找到**", "**在搜 `src/**/*.py`，还没找到**"),
            ("**答：算 2**3 的值**", "**算 2**3 的值**"),
            ("*答：计算 2*3 等于 6", "*计算 2*3 等于 6"),
            ("**答： 在跑**", "**在跑**"),
            ("「答：」在跑", "在跑"),
            ("“Answer:” running", "running"),
            ('"Answer:" running', "running"),
            ("**「答：」** 在跑", "在跑"),
            ("> 答：在跑", "在跑"),
            ("> **答：** 在跑", "在跑"),
        ]
        for text, rest in marked:
            with self.subTest(text=text):
                self.assertEqual(answer_mark(text), (True, rest))
        for text in ("回答：不是标记", "解答：不是", "Answering: no", "Answers: no", "答案：不是", "Answer no colon",
                     "先说一句。答：不在开头", "Note. Answer: not at the start", "「答：没关上引号", "答**：没打开",
                     "**答__：不配对"):
            with self.subTest(text=text):
                self.assertEqual(answer_mark(text), (False, text))
        self.assertEqual(unmarked_answer("答：甲" + sep + "乙" + sep + "Answer: 丙"), "甲" + sep + "乙" + sep + "丙")
        self.assertIn("「答：」", followup_note("zh"))
        self.assertIn('"Answer:"', followup_note("en"))

    def test_a_tick_never_registers_the_wait(self) -> None:
        session_id = self.arm_keepalive()
        self.run_keepalive()
        (tick,) = self.ticks_of(session_id)
        with open(tick["raw_log_path"], encoding="utf-8") as handle:
            self.assertNotIn('"initialize"', handle.read())

    def test_the_note_asks_for_tool_descriptions_in_the_sessions_language(self) -> None:
        from coding_wand.executor import delivery_note
        self.assertIn("description）和进度说明用中文写", DELIVERY_NOTE)
        self.deliver("/new claude proj")
        self.deliver("/language en")
        (queued,) = self.deliver("hello")
        self.run_until_idle()
        final = self.state.get_turn(queued.turn["id"])["final_text"]
        self.assertEqual(final, "完成：hello" + delivery_note("en"))
        self.assertIn("progress notes in English", final)

    def not_ready_for(self, refusals: int) -> list[str]:
        real_send, real_started, refused = self.runner.send_input, self.runner.turn_started, []

        def send_input(turn_id, text, **kwargs):
            if len(refused) < refusals:
                refused.append(text)
                return False
            return real_send(turn_id, text, **kwargs)

        self.runner.send_input = send_input
        self.runner.turn_started = lambda turn_id: len(refused) >= refusals and real_started(turn_id)
        return refused

    def wait_held(self) -> None:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and self.handler._held:
            time.sleep(0.05)
        self.assertEqual(self.handler._held, {})

    def test_follow_ups_sent_while_the_turn_starts_up_wait_for_it_in_order(self) -> None:
        self.deliver("/new claude proj")
        (queued,) = self.deliver("sleep 1.5")
        self.executor.run_once()
        self.wait_active(queued.turn["id"])
        time.sleep(0.2)
        refused = self.not_ready_for(3)
        (first,) = self.deliver("追加一")
        (second,) = self.deliver("追加二")
        self.assertEqual([type(a).__name__ for a in (first, second)], ["TurnInput", "TurnInput"])
        self.assertIn(f"+hourglass:{first.input['source_message_id']}", self.api.reactions())
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        self.assertEqual(refused, ["追加一" + FOLLOWUP_NOTE] * 3)
        self.assertEqual(len([s for s in self.sends() if s.startswith("已收到")]), 2, self.sends())
        self.assertNotIn("当前任务刚结束，这条已作为新任务排队。", self.sends())
        self.assertIn(f"-hourglass:{first.input['source_message_id']}", self.api.reactions())
        turn = self.state.get_turn(queued.turn["id"])
        self.assertTrue(turn["final_text"].endswith(f"完成：追加一{FOLLOWUP_NOTE}\n\n---\n\n完成：追加二{FOLLOWUP_NOTE}"), turn["final_text"])
        self.assertEqual(len(self.state.list_turns(self.session()["id"])), 1)
        self.wait_held()

    def test_held_follow_ups_are_queued_before_the_turn_ends_so_a_later_one_merges_behind(self) -> None:
        self.deliver("/new claude proj")
        (queued,) = self.deliver("sleep 1")
        self.executor.run_once()
        self.wait_active(queued.turn["id"])
        self.not_ready_for(10**6)
        self.deliver("先发的")
        (second,) = self.deliver("再发的")
        real_reply = self.handler._reply

        def flaky_reply(session, text):
            if "已并进去" in text:
                raise RuntimeError("the server is away")
            real_reply(session, text)

        self.handler._reply = flaky_reply
        self.assertTrue(self.executor.wait_idle(20))
        self.assertIn("当前任务刚结束，这条已作为新任务排队。", self.sends())
        self.wait_held()
        self.handler._reply = real_reply
        self.assertIn(f"-hourglass:{second.input['source_message_id']}", self.api.reactions())
        self.deliver("后发的")
        turns = self.state.list_turns(self.session()["id"])
        self.assertEqual(len(turns), 2)
        self.assertEqual(turns[-1]["prompt"], "先发的\n\n再发的\n\n后发的")

    def test_stop_drops_held_follow_ups_and_a_refusing_live_turn_is_not_retried(self) -> None:
        self.deliver("/new claude proj")
        (queued,) = self.deliver("sleep 3")
        self.executor.run_once()
        self.wait_active(queued.turn["id"])
        self.not_ready_for(10**6)
        (held,) = self.deliver("顺便也跑一下测试")
        self.deliver("/stop")
        self.assertIn("还没交给它的 1 条追加消息一并取消。", self.sends()[-1])
        self.assertTrue(self.executor.wait_idle(20))
        self.wait_held()
        self.assertEqual([t["prompt"] for t in self.state.list_turns(self.session()["id"])], ["sleep 3"])
        self.assertIn(f"+stop_button:{held.input['source_message_id']}", self.api.reactions())
        self.assertEqual(self.handler._draining, set())
        (again,) = self.deliver("sleep 3")
        self.executor.run_once()
        self.wait_active(again.turn["id"])
        self.runner.send_input = lambda *_args, **_kwargs: False
        self.runner.turn_started = lambda _turn_id: True
        self.deliver("追加")
        self.assertEqual(self.handler._held, {})
        self.assertIn("当前任务已不再接收追加消息，这条已作为新任务排在它后面。", self.sends()[-1])

    def test_close_drops_held_follow_ups_and_stops_a_turn_not_up_yet(self) -> None:
        self.deliver("/new claude proj")
        (queued,) = self.deliver("sleep 3")
        self.executor.run_once()
        self.wait_active(queued.turn["id"])
        self.not_ready_for(10**6)
        self.deliver("顺便也跑一下测试")
        self.deliver("/close")
        self.assertIn("运行中的任务已中断", self.sends()[-1])
        self.assertTrue(self.executor.wait_idle(20))
        self.wait_held()
        self.executor.run_once()
        self.assertEqual([t["prompt"] for t in self.state.list_turns(queued.turn["session_id"])], ["sleep 3"])

    def test_a_message_after_stop_is_the_next_task_even_while_others_are_dropped(self) -> None:
        self.deliver("/new claude proj")
        entered, release, real = threading.Event(), threading.Event(), self.runner.run_turn

        def slow(*args, **kwargs):
            entered.set()
            release.wait(10)
            return real(*args, **kwargs)

        self.runner.run_turn = slow
        try:
            (queued,) = self.deliver("sleep 5")
            self.executor.run_once()
            self.assertTrue(entered.wait(10))
            self.deliver("停之前发的")
            self.deliver("/stop")
            self.deliver("停之后发的")
            release.set()
            self.assertTrue(self.executor.wait_idle(20))
            self.wait_held()
        finally:
            release.set()
            self.runner.run_turn = real
        prompts = [t["prompt"] for t in self.state.list_turns(self.session()["id"])]
        self.assertEqual(prompts, ["sleep 5", "停之后发的"])
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "interrupted")

    def test_stop_before_the_cli_is_up_stops_the_turn(self) -> None:
        self.deliver("/new claude proj")
        self.uploads["/user_uploads/2/ab/x/note.txt"] = b"text"
        for owner, name in ((self.executor, "model_for"), (self.runner, "run_turn")):
            entered, release, real = threading.Event(), threading.Event(), getattr(owner, name)

            def slow(*args, real=real, entered=entered, release=release, **kwargs):
                entered.set()
                release.wait(10)
                return real(*args, **kwargs)

            setattr(owner, name, slow)
            try:
                (queued,) = self.deliver("sleep 5 [note.txt](/user_uploads/2/ab/x/note.txt)")
                self.executor.run_once()
                self.assertTrue(entered.wait(10))
                started = time.monotonic()
                self.deliver("/stop")
                self.assertIn("任务还在启动，已安排它一启动就中断。", self.sends()[-1], name)
                release.set()
                self.assertTrue(self.executor.wait_idle(20))
                self.assertLess(time.monotonic() - started, 4.5, name)
                self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "interrupted", name)
                if name == "model_for":
                    self.assertEqual(len(self.state.pending_attachments(self.session()["id"])), 1)
                    self.state.discard_attachments(self.session()["id"])
            finally:
                release.set()
                setattr(owner, name, real)
        self.assertEqual(self.executor.stopped_early, set())

    def test_follow_up_while_running_joins_the_turn(self) -> None:
        self.deliver("/new claude proj")
        (queued,) = self.deliver("sleep 1.5")
        self.executor.run_once()
        self.wait_active(queued.turn["id"])
        time.sleep(0.2)

        (action,) = self.deliver("追加要求")
        self.assertEqual(type(action).__name__, "TurnInput")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()

        self.assertIn("已收到，交给当前任务；模型做完手头这一步后读到，读到时这条消息上会出现 📖。", self.sends())
        self.assertIn(f"+book:{action.input['source_message_id']}", self.api.reactions())
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["final_text"], "完成：sleep 1.5" + DELIVERY_NOTE + "\n\n---\n\n完成：追加要求" + FOLLOWUP_NOTE)
        self.assertEqual([row["text"] for row in self.state.turn_inputs_for(queued.turn["id"])], ["追加要求"])
        from coding_wand.native_sync import typed_text
        self.assertEqual(typed_text("追加要求" + FOLLOWUP_NOTE), "追加要求")
        self.assertEqual(typed_text("follow-up" + followup_note("en")), "follow-up")
        self.assertEqual(typed_text("follow-up" + followup_note("en", send=True, moves=True)), "follow-up")
        self.assertEqual(typed_text("追加要求" + followup_note("zh", send=True, moves=True)), "追加要求")
        self.assertIn("不是用户手动转的", FOLLOWUP_NOTE)
        self.assertNotIn("转到了后台", followup_note("zh"))
        self.assertEqual(len(self.state.list_turns(self.session()["id"])), 1)

    def test_a_login_about_to_end_is_announced_once_a_day_ahead(self) -> None:
        import json as _json
        from coding_wand import usage_api
        from coding_wand.executor import LOGIN_TOPICS
        accounts = self.settings.claude_accounts_dir
        topic = LOGIN_TOPICS[self.settings.default_language]
        now = 1_800_000_000.0

        def login(label: str, ends: float | None) -> None:
            home = self.settings.claude_home if label == "login" else accounts / label
            home.mkdir(parents=True, exist_ok=True)
            oauth: dict = {"accessToken": "sk-ant-oat01-x"}
            if ends is not None:
                oauth["refreshTokenExpiresAt"] = int(ends * 1000)
            (home / ".credentials.json").write_text(_json.dumps({"claudeAiOauth": oauth}))

        def look(at: float) -> list[str]:
            self.executor._login_checked = None
            with self.assertNoLogs("coding_wand.executor", level="ERROR"):
                self.executor.login_expiry_due(now=at)
            self.executor.run_once()
            return [r["content"] for r in self.api.calls_to("send_message") if r.get("topic") == topic]

        login("a", now + 23 * 3600)
        login("b", now + 25 * 3600)
        login("c", now - 60)
        login("login", None)
        import dataclasses
        self.assertGreater(STREAM, 1)
        self.executor.settings = dataclasses.replace(self.settings, allowed_stream_ids=frozenset({1, STREAM}), worker_stream_id=1)
        (said,) = look(now)
        self.assertEqual({r["to"] for r in self.api.calls_to("send_message") if r.get("topic") == topic}, {STREAM})
        self.assertIn("🔑 Claude 账号 `a` 的登录将在 ", said)
        self.assertIn("还剩不到 23 小时", said)
        self.assertIn(f"`CLAUDE_CONFIG_DIR={accounts / 'a'} claude auth login`", said)
        self.assertEqual(len(look(now + 600)), 1)
        self.assertEqual(len(look(now + 2 * 3600)), 2)
        login("a", now + 30 * 86400)
        self.assertEqual(len(look(now + 4 * 3600)), 2)
        self.assertEqual(len(look(now + 30 * 86400 - 3600)), 3)
        login("login", now + 30 * 86400 + 5 * 3600)
        own = look(now + 30 * 86400 - 3600)[-1]
        self.assertIn("🔑 Claude 的登录（`login`）将在 ", own)
        self.assertIn("还剩不到 6 小时", own)
        login("b", now + 60 * 86400)
        self.executor.login_expiry_due(now=now + 60 * 86400 - 60)
        self.executor.run_once()
        self.assertEqual(len([r for r in self.api.calls_to("send_message") if r.get("topic") == topic]), 4)
        for value in (None, True, 0, -5, "soon"):
            (accounts / "c" / ".credentials.json").write_text(_json.dumps({"claudeAiOauth": {"refreshTokenExpiresAt": value}}))
            self.assertIsNone(usage_api.login_expiry(accounts / "c"), value)
        self.assertIsNone(usage_api.login_expiry(accounts / "nobody"))

    def test_an_oom_kill_in_the_bots_cgroup_is_announced(self) -> None:
        from unittest import mock
        from coding_wand import executor as executor_module
        from coding_wand.executor import MEMORY_TOPICS
        topic = MEMORY_TOPICS[self.settings.default_language]
        events = Path(self.temporary.name) / "memory.events"
        ours = "/system.slice/coding-wand.service"

        def kill(pid: int, name: str, kilobytes: int, cgroup: str = ours) -> str:
            return (f"oom-kill:constraint=CONSTRAINT_MEMCG,nodemask=(null),cpuset=/,mems_allowed=0,oom_memcg={cgroup},"
                    f"task_memcg={cgroup},task={name},pid={pid},uid=1000\n"
                    f"Memory cgroup out of memory: Killed process {pid} ({name}) total-vm:9kB, anon-rss:{kilobytes}kB, file-rss:0kB\n")

        journal = kill(11, "node", 204800) + kill(12, "python3", 1468006) + kill(13, "sleep", 300, "/system.slice/other.service")
        calls: list[list[str]] = []

        def output(argv: list[str]) -> str | None:
            calls.append(argv)
            return journal

        def look(kills: int | None) -> list[str]:
            if kills is not None:
                events.write_text(f"low 0\nhigh 0\nmax 40\noom 9\noom_kill {kills}\noom_group_kill 0\n")
            self.executor._memory_checked = None
            with self.assertNoLogs("coding_wand.executor", level="ERROR"):
                self.executor.memory_due()
            self.executor.run_once()
            return [r["content"] for r in self.api.calls_to("send_message") if r.get("topic") == topic]

        with mock.patch.object(executor_module, "systemd_output", output):
            self.assertIsNone(self.executor.memory_cgroup)
            self.assertEqual(look(3), [])
            self.executor.memory_cgroup = (ours, events)
            before, journal = journal, kill(11, "node", 204800)
            self.assertEqual(look(3), [])
            self.assertEqual(look(3), [])
            self.assertEqual(len(calls), 1)
            journal = before
            (said,) = look(4)
            self.assertIn("`python3`", said)
            self.assertIn("1.4 GB", said)
            self.assertNotIn("`node`", said)
            self.assertNotIn("`sleep`", said)
            self.assertIn("137", said)
            self.assertEqual(calls[-1][:2], ["journalctl", "-k"])
            self.assertEqual(len(look(4)), 1)
            late = look(5)[-1]
            self.assertNotIn("`", late.split("。")[0])
            self.assertIn("1", late)
            journal += kill(20, "late", 9000) + kill(14, "git", 300) + kill(15, "chrome", 512000)
            both = look(7)[-1]
            self.assertIn("`git`、" if "内存" in both else "`git`, ", both)
            self.assertIn("`chrome`", both)
            self.assertIn("500 MB", both)
            self.assertNotIn("python3", both)
            self.assertNotIn("late", both)
            journal += kill(16, "first", 433444) + kill(17, "second", 204596)
            one = look(8)[-1]
            self.assertIn("`first`", one)
            self.assertIn("423 MB", one)
            self.assertNotIn("second", one)
            two = look(9)[-1]
            self.assertIn("`second`", two)
            self.assertNotIn("first", two)
            events.write_text("oom_kill 10\n")
            self.executor.memory_due()
            self.executor.run_once()
            self.assertEqual(len([r for r in self.api.calls_to("send_message") if r.get("topic") == topic]), 5)
            events.unlink()
            self.assertEqual(len(look(None)), 5)
            self.assertEqual(len(look(1)), 5)
            self.assertEqual(len(look(2)), 6)

    def test_a_failed_run_of_a_watched_unit_is_announced_once(self) -> None:
        import subprocess as _subprocess
        from unittest import mock
        from coding_wand import executor as executor_module
        from coding_wand.executor import UNIT_TOPICS
        topic = UNIT_TOPICS[self.settings.default_language]
        failed = {"LoadState": "loaded", "ActiveState": "failed", "Result": "exit-code", "ExecMainStatus": "1",
                  "InvocationID": "aaa", "ExecMainExitTimestamp": "Mon 2030-01-07 03:20:15 UTC",
                  "InactiveEnterTimestamp": "Mon 2030-01-07 03:20:15 UTC"}
        shown = {"backup.service": dict(failed)}
        journal = ("starting the nightly job\nsent to 203.0.113.7 and [2001:db8::5]:22 at 03:20:15, "
                   "mac fe80:0:0:0:200:f8ff:fe21:67cf\nupload to 198.51.100.9.\npeer 192.0.2.44.22 port, tool v1.2.3\n" + "x" * 900 + "\nno room on the target; job refused\n")
        calls: list[list[str]] = []

        def output(argv: list[str]) -> str | None:
            calls.append(argv)
            if argv[0] == "journalctl":
                return journal
            props = shown.get(argv[2])
            return None if props is None else "".join(f"{k}={v}\n" for k, v in props.items())

        def look() -> list[str]:
            self.executor._units_checked = None
            with self.assertNoLogs("coding_wand.executor", level="ERROR"):
                self.executor.units_due()
            self.executor.run_once()
            return [r["content"] for r in self.api.calls_to("send_message") if r.get("topic") == topic]

        with mock.patch.object(executor_module, "systemd_output", output):
            self.assertEqual(look(), [])
            self.assertEqual(calls, [])
            self.executor.settings = replace(self.executor.settings, watch_units=("backup.service", "gone.service"))
            (said,) = look()
            self.assertIn("`backup.service`", said)
            self.assertIn("exit-code", said)
            self.assertIn("1）" if "退出码" in said else "exit status 1", said)
            self.assertIn("Mon 2030-01-07 03:20:15 UTC", said)
            self.assertIn("no room on the target; job refused", said)
            self.assertNotIn("203.0.113.7", said)
            self.assertNotIn("2001:db8", said)
            self.assertNotIn("fe80", said)
            self.assertNotIn("198.51.100.9", said)
            self.assertNotIn("192.0.2.44", said)
            self.assertIn("upload to ‹address›.", said)
            self.assertIn("tool v1.2.3", said)
            self.assertIn("at 03:20:15", said)
            self.assertNotIn("x" * 301, said)
            self.assertIn(["journalctl", "_SYSTEMD_INVOCATION_ID=aaa", "-o", "cat", "-n", "6", "--no-pager"], calls)
            self.assertEqual(len(look()), 1)
            shown["backup.service"]["InvocationID"] = "bbb"
            count = len(calls)
            self.executor.units_due()
            self.assertEqual(len(calls), count)
            self.assertEqual(len(look()), 2)
            for state in ({"ActiveState": "activating", "InvocationID": "c1"},
                          {"ActiveState": "inactive", "Result": "success", "InvocationID": "c2"},
                          {"LoadState": "not-found", "InvocationID": "c3"},
                          {"ActiveState": "inactive", "Result": "exec-condition", "InvocationID": "c4"}):
                shown["backup.service"] = {**failed, **state}
                self.assertEqual(len(look()), 2, state)
            shown["backup.service"] = {**failed, "InvocationID": ""}
            self.assertEqual(len(look()), 3)
            self.assertIn(["journalctl", "-u", "backup.service", "-o", "cat", "-n", "6", "--no-pager"], calls)
            self.assertEqual(len(look()), 3)
            shown["backup.service"] = {**failed, "Result": "signal", "ExecMainStatus": "9", "InvocationID": "d1"}
            killed = look()[-1]
            self.assertIn("signal", killed)
            self.assertNotIn("退出码", killed)
            self.assertNotIn("exit code", killed)
            shown["backup.service"] = {**failed, "ExecMainStatus": "0", "InvocationID": "e1",
                                       "InactiveEnterTimestamp": "Mon 2030-01-07 05:41:02 UTC"}
            later = look()[-1]
            self.assertIn("Mon 2030-01-07 05:41:02 UTC", later)
            self.assertNotIn("2030-01-07 03:20:15", later)
            self.assertNotIn("退出码", later)
            self.assertNotIn("exit code", later)
            self.assertIn("之后的步骤失败" if "主进程" in later else "a later step failed", later)
            shown["backup.service"] = {**failed, "InvocationID": "e2", "InactiveEnterTimestamp": ""}
            self.assertIn("Mon 2030-01-07 03:20:15 UTC", look()[-1])
        self.executor.settings = replace(self.executor.settings, watch_units=("other.service",))
        for error in (FileNotFoundError("systemctl"), _subprocess.TimeoutExpired("systemctl", 5)):
            with mock.patch.object(executor_module.subprocess, "run", side_effect=error):
                self.assertEqual(len(look()), 6, error)
        self.assertIsNone(executor_module.systemd_output(["/nonexistent/systemctl", "show", "x"]))

    def test_attachment_during_running_turn_rides_with_the_follow_up(self) -> None:
        self.deliver("/new claude proj")
        (queued,) = self.deliver("sleep 1.5")
        self.executor.run_once()
        self.wait_active(queued.turn["id"])
        time.sleep(0.2)
        self.uploads["/user_uploads/2/ab/x/log.txt"] = b"trace"

        (action,) = self.deliver("[log.txt](/user_uploads/2/ab/x/log.txt)")
        self.assertEqual(type(action).__name__, "TurnInput")
        (action,) = self.deliver("看日志")
        self.assertEqual(type(action).__name__, "TurnInput")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()

        self.assertIn("已收到；已附上 1 个附件，交给当前任务；模型做完手头这一步后读到，读到时这条消息上会出现 📖。", self.sends())
        local = self.settings.attachments_dir / "inbound" / self.session()["id"] / "103" / "log.txt"
        self.assertEqual(local.read_bytes(), b"trace")
        turn = self.state.get_turn(queued.turn["id"])
        self.assertIn(f"完成：（这条消息只有附件，没有文字。）\n\n用户随消息发来的附件（已保存在本机，可直接读取）：\n- {local}（原名 log.txt，5 B）", turn["final_text"])
        self.assertIn("完成：看日志", turn["final_text"])
        self.assertEqual(self.state.pending_attachments(self.session()["id"]), [])

    def test_the_attachment_list_for_the_model_is_in_the_sessions_language(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("/language en")
        self.uploads["/user_uploads/2/ab/x/notes.txt"] = b"hello"
        self.deliver("read this [notes.txt](/user_uploads/2/ab/x/notes.txt)")
        message_id = self.message_id
        self.run_until_idle()
        (turn,) = self.state.list_turns(self.session()["id"])
        local = self.settings.attachments_dir / "inbound" / self.session()["id"] / str(message_id) / "notes.txt"
        final = self.state.get_turn(turn["id"])["final_text"]
        self.assertIn("完成：read this\n\nAttachments the user sent with the message (saved on this machine, readable directly):\n"
                      f"- {local} (originally notes.txt, 5 B)", final)
        self.assertNotIn("用户随消息发来的附件", final)

    def test_a_follow_up_with_an_absolute_link_to_our_server_brings_the_file(self) -> None:
        self.ingress.server_url = "https://chat.example.test"
        self.deliver("/new claude proj")
        (queued,) = self.deliver("sleep 1.5")
        self.executor.run_once()
        self.wait_active(queued.turn["id"])
        time.sleep(0.2)
        self.uploads["/user_uploads/2/ab/x/log.txt"] = b"trace"
        (action,) = self.deliver("看日志 https://chat.example.test/user_uploads/2/ab/x/log.txt")
        self.assertEqual(type(action).__name__, "TurnInput")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()

        local = self.settings.attachments_dir / "inbound" / self.session()["id"] / str(self.message_id) / "log.txt"
        self.assertEqual(local.read_bytes(), b"trace")
        turn = self.state.get_turn(queued.turn["id"])
        self.assertIn(f"完成：看日志\n\n用户随消息发来的附件（已保存在本机，可直接读取）：\n- {local}（原名 log.txt，5 B）", turn["final_text"])
        self.assertNotIn("chat.example.test", turn["final_text"])
        self.assertIn("已收到；已附上 1 个附件，交给当前任务；模型做完手头这一步后读到，读到时这条消息上会出现 📖。", self.sends())

    def test_an_absolute_link_alone_waits_and_a_refused_one_says_why(self) -> None:
        self.ingress.server_url = "https://chat.example.test"
        self.deliver("/new claude proj")
        self.uploads["/user_uploads/2/ab/x/a.png"] = b"\x89PNG fake"
        original = self.transport._fetch

        def fetch(path: str):
            if path == "/user_uploads/2/cd/y/secret.pdf":
                raise ServerApiError("HTTP_403", "forbidden", status=403)
            return original(path)

        self.transport._fetch = fetch
        (reply,) = self.deliver("[a.png](https://chat.example.test/user_uploads/2/ab/x/a.png)")
        self.assertIn("已收到附件 a.png；2 分钟内没有文字", reply.content)
        (queued,) = self.deliver("看看 [secret.pdf](https://chat.example.test/user_uploads/2/cd/y/secret.pdf)")
        self.assertEqual(queued.turn["prompt"], "看看")
        self.run_until_idle()

        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "done")
        self.assertIn("（原名 a.png，9 B）", turn["final_text"])
        self.assertIn("- secret.pdf：下载失败，无法读取（ServerApiError: HTTP_403", turn["final_text"])
        self.assertIn("已附上 1 个附件，1 个附件下载失败：服务器拒绝下载（Bot 没有这个文件的访问权限）",
                      self.api.calls_to("update_message")[-1]["content"])

    def test_attachments_alone_become_a_task_after_the_grace(self) -> None:
        self.deliver("/new claude proj")
        self.uploads["/user_uploads/2/ab/x/notes.txt"] = b"hello"
        (reply,) = self.deliver("[notes.txt](/user_uploads/2/ab/x/notes.txt)")
        self.assertIn("已收到附件 notes.txt；2 分钟内没有文字就单独作为一条任务交给 Claude Code，要说明的话现在发文字即可。", reply.content)
        message_id = self.message_id
        self.executor.attachments_due()
        self.assertEqual(self.state.list_turns(self.session()["id"]), [])
        with self.state.transaction() as connection:
            connection.execute("UPDATE attachments SET created_at = '2000-01-01T00:00:00.000+00:00'")
        self.executor.attachments_due()
        turns = self.state.list_turns(self.session()["id"])
        self.assertEqual([(t["prompt"], t["source_message_id"]) for t in turns], [("（这条消息只有附件，没有文字。）", message_id)])
        self.run_until_idle()
        turn = self.state.get_turn(turns[0]["id"])
        self.assertEqual(turn["status"], "done")
        local = self.settings.attachments_dir / "inbound" / self.session()["id"] / str(message_id) / "notes.txt"
        self.assertIn(f"完成：（这条消息只有附件，没有文字。）\n\n用户随消息发来的附件（已保存在本机，可直接读取）：\n- {local}（原名 notes.txt，5 B）", turn["final_text"])
        self.assertEqual(self.state.pending_attachments(self.session()["id"]), [])
        self.executor.attachments_due()
        self.assertEqual(len(self.state.list_turns(self.session()["id"])), 1)

    def test_stop_interrupts_and_failure_is_reported(self) -> None:
        self.deliver("/new claude proj")
        (queued,) = self.deliver("sleep 30")
        self.executor.run_once()
        self.wait_active(queued.turn["id"])
        time.sleep(0.2)
        (stop,) = self.deliver("/stop")
        self.assertEqual(type(stop).__name__, "StopRequested")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "interrupted")
        sends = self.sends()
        self.assertIn("已发送中断信号，等待任务收尾。", sends)
        self.assertTrue(any(s.startswith("⏹️ 任务已中断") for s in sends))

        (failed,) = self.deliver("please fail")
        self.run_until_idle()
        self.assertEqual(self.state.get_turn(failed.turn["id"])["status"], "failed")
        self.assertTrue(self.sends()[-1].startswith("❌ 任务失败"))
        self.assertIn("模拟失败", self.sends()[-1])

    def test_stop_cancels_queued_turn_before_it_runs(self) -> None:
        self.deliver("/new claude proj")
        (queued,) = self.deliver("later task")
        mid = queued.turn["source_message_id"]
        (stop,) = self.deliver("/stop")
        self.assertEqual(type(stop).__name__, "StopRequested")
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "interrupted")
        self.assertEqual(self.api.reactions()[-3:], [f"+hourglass:{mid}", f"-hourglass:{mid}", f"+stop_button:{mid}"])
        self.assertIn("已取消 1 个排队中的任务。", self.sends())
        self.executor.run_once()
        self.assertIsNone(self.state.get_running_turn(self.session()["id"]))

    def test_restart_arms_while_busy_and_exits_immediately_when_idle(self) -> None:
        from coding_wand import pending_restart

        calls: list[str] = []
        self.handler.request_restart = lambda: calls.append("restart")
        self.deliver("/new claude proj")
        self.deliver("sleep 30")
        self.deliver("/restart")
        self.assertIn("已安排：1 个任务还在运行或排队", self.sends()[-1])
        self.assertEqual(calls, [])
        self.assertIsNotNone(pending_restart.read(self.settings.state_dir))
        self.deliver("/stop")
        self.deliver("/restart")
        self.assertIn("正在重启", self.sends()[-1])
        self.assertEqual(calls, ["restart"])
        marker = pending_restart.read(self.settings.state_dir)
        self.assertIsNotNone(marker["fired_at"])
        self.assertEqual((marker["stream_id"], marker["topic"]), (STREAM, "Task one"))

    def test_subdirectory_session_is_exposed_in_the_root_project(self) -> None:
        from coding_wand.claude_runner import project_slug
        self.deliver("/new claude proj")
        self.deliver("你好")
        self.run_until_idle()
        session = self.session()
        root = self.settings.workspace_roots[0]
        alias = self.runner.projects_dir / project_slug(str(root)) / f"{session['cli_session_id']}.jsonl"
        real = self.runner.projects_dir / project_slug(session["cwd"]) / alias.name
        self.assertFalse(alias.is_symlink(), alias)
        self.assertTrue(alias.samefile(real), alias)

    def test_turn_is_refused_while_vscode_has_an_unfinished_turn(self) -> None:
        from test_native_sync import TranscriptWriter
        from coding_wand.claude_runner import project_slug
        self.deliver("/new claude proj")
        self.deliver("第一轮")
        self.run_until_idle()
        session = self.session()
        writer = TranscriptWriter(
            self.runner.projects_dir / project_slug(session["cwd"]) / f"{session['cli_session_id']}.jsonl",
            cwd=session["cwd"],
        )
        writer.user("VS Code 里还没答完的问题")

        (queued,) = self.deliver("第二轮")
        self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "failed")
        self.assertIn("VS Code 侧正在同一会话中对话", turn["error"])
        self.assertTrue(self.sends()[-1].startswith("❌ 任务失败"))

    def transcript(self) -> Path:
        path = self.runner.transcript_path(self.session()["cli_session_id"])
        assert path is not None
        return path

    def patch_other_bot(self, **values: float) -> None:
        from coding_wand import executor as executor_module
        for name, value in values.items():
            self.addCleanup(setattr, executor_module, name, getattr(executor_module, name))
            setattr(executor_module, name, value)

    def bound_session(self) -> Path:
        self.deliver("/new claude proj")
        self.deliver("第一轮")
        self.run_until_idle()
        return self.transcript()

    def edits(self) -> str:
        return "\n".join(call["content"] for call in self.api.calls_to("update_message") + self.api.calls_to("send_message"))

    def test_turn_is_refused_while_another_bot_runs_one_in_the_session(self) -> None:
        from unittest import mock
        from test_native_sync import TranscriptWriter
        from coding_wand import executor as executor_module
        writer = TranscriptWriter(self.bound_session(), cwd=self.session()["cwd"])
        writer.user("魔杖里还没答完的问题", entrypoint="coding-wand-console")
        self.patch_other_bot(OTHER_BOT_WAIT_SECONDS=0.3, OTHER_BOT_POLL_SECONDS=0.1)
        with mock.patch.object(executor_module, "record_lock", lambda path: (True, None)):
            (queued,) = self.deliver("第二轮")
            self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "failed")
        self.assertIn("另一端正在用同一个会话", turn["error"])

    @unittest.skipIf(os.name == "nt", "flock")
    def test_a_turn_another_bot_left_open_is_no_obstacle_once_the_lock_is_free(self) -> None:
        from test_native_sync import TranscriptWriter
        writer = TranscriptWriter(self.bound_session(), cwd=self.session()["cwd"])
        writer.user("魔杖里被杀掉的一轮", entrypoint="coding-wand-console")
        (queued,) = self.deliver("第二轮")
        self.run_until_idle()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "done")
        self.assertNotIn("先等它结束", self.edits())
        writer.user("VS Code 里还没答完的", entrypoint="claude-vscode")
        (queued,) = self.deliver("第三轮")
        self.run_until_idle()
        self.assertIn("VS Code 侧正在同一会话中对话", self.state.get_turn(queued.turn["id"])["error"])
        self.assertEqual(self.executor._record_locks, {})

    @unittest.skipIf(os.name == "nt", "flock")
    def test_a_task_waits_out_the_other_bots_tick(self) -> None:
        from coding_wand.executor import record_lock
        self.patch_other_bot(OTHER_BOT_POLL_SECONDS=0.2)
        _free, tick = record_lock(self.bound_session())
        threading.Timer(2.0, os.close, args=(tick,)).start()
        started = time.monotonic()
        (queued,) = self.deliver("第二轮")
        self.executor.run_once()
        time.sleep(0.5)
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "running")
        self.assertIn("另一端正在用这个会话，先等它结束，最多等 30 秒…", self.edits())
        self.assertTrue(self.executor.wait_idle(20))
        self.assertGreaterEqual(time.monotonic() - started, 1.9)
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "done")

    @unittest.skipIf(os.name == "nt", "flock")
    def test_stop_ends_the_wait_for_the_other_bot(self) -> None:
        from coding_wand.executor import record_lock
        self.patch_other_bot(OTHER_BOT_POLL_SECONDS=0.1)
        _free, other = record_lock(self.bound_session())
        self.addCleanup(os.close, other)
        (queued,) = self.deliver("第二轮")
        self.executor.run_once()
        time.sleep(0.3)
        self.deliver("/stop")
        self.assertTrue(self.executor.wait_idle(5))
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "interrupted")
        (queued,) = self.deliver("第三轮")
        self.executor.run_once()
        time.sleep(0.3)
        self.executor._stop.set()
        self.assertTrue(self.executor.wait_idle(5))
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "running")

    @unittest.skipIf(os.name == "nt", "flock")
    def test_the_record_is_held_while_a_turn_runs_and_a_held_one_refuses(self) -> None:
        from coding_wand.executor import record_lock
        path = self.bound_session()
        self.patch_other_bot(OTHER_BOT_WAIT_SECONDS=0.5, OTHER_BOT_POLL_SECONDS=0.1)
        free, other = record_lock(path)
        self.assertTrue(free)
        (queued,) = self.deliver("第二轮")
        self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "failed")
        self.assertIn("另一端正在用同一个会话", turn["error"])
        os.close(other)
        (queued,) = self.deliver("sleep 1.5")
        self.executor.run_once()
        self.wait_active(queued.turn["id"])
        self.assertEqual(record_lock(path), (False, None))
        self.assertTrue(self.executor.wait_idle(20))
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "done")
        free, mine = record_lock(path)
        self.assertTrue(free)
        os.close(mine)
        self.assertEqual(self.executor._record_locks, {})

    @unittest.skipIf(os.name == "nt", "flock")
    def test_no_tick_while_another_bot_is_in_the_session_and_no_pause_for_it(self) -> None:
        from unittest import mock
        from coding_wand import executor as executor_module
        session_id = self.arm_keepalive()
        free, other = executor_module.record_lock(self.transcript())
        self.assertTrue(free)
        self.run_keepalive()
        self.assertEqual(self.ticks_of(session_id), [])
        real, looks = executor_module.record_lock, []

        def first_free(path):
            looks.append(path)
            return (True, None) if len(looks) == 1 else real(path)

        with mock.patch.object(executor_module, "record_lock", first_free):
            self.run_keepalive()
        (tick,) = self.ticks_of(session_id)
        self.assertEqual((tick["status"], tick["actual_model"]), ("done", None))
        self.assertIn("另一端正在用这个会话", self.tick_result())
        self.assertIsNone(self.state.get_session(session_id)["keepalive_paused"])
        os.close(other)
        self.run_keepalive()
        self.assertEqual(len(self.ticks_of(session_id)), 2)
        self.assertIsNotNone(self.ticks_of(session_id)[-1]["actual_model"])

    def test_attachments_are_downloaded_and_handed_to_the_turn(self) -> None:
        self.deliver("/new claude proj")
        self.uploads["/user_uploads/2/ab/x/shot.png"] = b"\x89PNG fake"
        (reply,) = self.deliver("[shot.png](/user_uploads/2/ab/x/shot.png)")
        (queued,) = self.deliver("看看这张图")
        self.run_until_idle()

        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "done")
        local = self.settings.attachments_dir / "inbound" / self.session()["id"] / "102" / "shot.png"
        self.assertEqual(local.read_bytes(), b"\x89PNG fake")
        self.assertIn(f"看看这张图\n\n用户随消息发来的附件（已保存在本机，可直接读取）：\n- {local}（原名 shot.png，9 B）", turn["final_text"])
        self.assertEqual(self.state.pending_attachments(self.session()["id"]), [])
        self.assertIn("已附上 1 个附件", self.api.calls_to("update_message")[-1]["content"])

    def test_send_uploads_file_and_written_images_are_posted(self) -> None:
        self.deliver("/new claude proj")
        (queued,) = self.deliver("please write image")
        self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "done")
        sends = self.sends()
        self.assertIn("本轮新建文件：`out/plot.png`", sends[-2])
        self.assertEqual(sends[-1], "`out/plot.png`\n![x.txt](/user_uploads/1/ab/x.txt)")
        self.assertEqual(self.api.calls_to("upload_file"), [{"name": "plot.png"}])

        self.deliver("/send out/plot.png")
        self.assertEqual(self.sends()[-1], "`out/plot.png`（8 B）\n![x.txt](/user_uploads/1/ab/x.txt)")
        self.api.queue("upload_file", {"result": "error", "msg": "too big", "code": "BAD_REQUEST"})
        self.deliver("/send out/plot.png")
        self.assertIn("上传失败", self.sends()[-1])

    def test_only_the_consoles_answer_carries_the_turns_files(self) -> None:
        outside = Path(self.temporary.name) / "outside"
        self.deliver("/new claude proj")
        cwd = Path(self.session()["cwd"])
        attached = self.settings.attachments_dir / "made.txt"
        (cwd / "old.md").write_text("before")
        prompt = f"WRITE:{attached}=1 WRITE:docs/总表.md=2 WRITE:{outside}/leak.txt=3 EDIT:old.md EDIT:docs/总表.md EDIT:gone.md"
        self.deliver(prompt)
        self.run_until_idle()
        plain = self.api.calls_to("send_message")[-1]
        self.assertIn("本轮新建文件：`made.txt`、`docs/总表.md`、`leak.txt`", plain["content"])
        self.assertEqual(sorted(plain), ["content", "to", "topic", "type"])

        self.executor.settings = replace(self.executor.settings, console_link=True)
        self.deliver(prompt)
        self.run_until_idle()
        final = self.api.calls_to("send_message")[-1]
        self.assertIn("本轮新建文件：`made.txt`、`docs/总表.md`、`leak.txt`", final["content"])
        files = json.loads(final["files"])
        self.assertEqual(files, [
            {"name": "made.txt", "path": str(attached)},
            {"name": "docs/总表.md", "path": str(cwd / "docs/总表.md")},
            {"name": "leak.txt"},
            {"path": str(cwd / "old.md")},
        ])
        for path in (entry["path"] for entry in files if "path" in entry):
            (action,) = self.deliver(f"/send {path}")
            self.assertEqual((type(action).__name__, action.path), ("SendFile", os.path.realpath(path)))

    def test_a_turn_that_made_nothing_carries_no_files(self) -> None:
        self.executor.settings = replace(self.executor.settings, console_link=True)
        self.deliver("/new claude proj")
        self.deliver("你好")
        self.run_until_idle()
        self.assertNotIn("files", self.api.calls_to("send_message")[-1])

    def test_a_turn_of_very_many_files_carries_a_bounded_list_in_the_lines_order(self) -> None:
        root = Path(self.temporary.name).resolve() / "many"
        root.mkdir()
        paths = [str(root / f"{number:03d}-{'长' * 60}.md") for number in range(400)]
        for path in paths:
            Path(path).write_text("x")
        files = turn_files(SimpleNamespace(written_files=tuple(paths), changed_files=()), str(root), [root])
        self.assertLessEqual(len(files), 100)
        self.assertLessEqual(sum(len(value) for entry in files for value in entry.values()), 30_000)
        self.assertEqual([entry["path"] for entry in files], paths[:len(files)])
        self.assertGreater(len(files), 50)

    def test_a_written_image_outside_the_workspace_is_not_posted(self) -> None:
        outside = Path(self.temporary.name) / "outside"
        self.deliver("/new claude proj")
        (queued,) = self.deliver(f"WRITE:{outside}/leak.png=secret")
        self.run_until_idle()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "done")
        self.assertEqual(self.api.calls_to("upload_file"), [])
        final = next(text for text in self.sends() if text.startswith("📬"))
        self.assertIn("未贴出的图片：`leak.png`（不在工作区内）。不会自动补发。工作区外的要先复制到工作区，才能用 `/send` 取。", final)
        self.assertNotIn("`/send <路径>`", final)

    def test_a_written_image_swapped_for_a_link_elsewhere_is_not_posted(self) -> None:
        secret = Path(self.temporary.name) / "secret.png"
        secret.write_bytes(b"\x89PNG secret")
        original = self.executor.outbox.enqueue

        def enqueue(**kwargs):
            if kwargs["operation"] == "upload_file":
                for path in kwargs["payload"]["paths"]:
                    os.remove(path)
                    os.symlink(secret, path)
            return original(**kwargs)

        self.executor.outbox.enqueue = enqueue
        self.deliver("/new claude proj")
        self.deliver("please write image")
        self.run_until_idle()
        self.assertEqual(self.api.calls_to("upload_file"), [])
        self.assertEqual(self.sends()[-1], "`out/plot.png`：不在工作区，未上传")

    def test_every_written_image_is_posted_nine_to_a_message(self) -> None:
        from coding_wand import attachments as _module
        _default = _module.MAX_UPLOAD_BYTES
        _module.MAX_UPLOAD_BYTES = 30 * 1024 * 1024
        self.addCleanup(setattr, _module, "MAX_UPLOAD_BYTES", _default)
        self.deliver("/new claude proj")
        (queued,) = self.deliver("please write many images")
        self.run_until_idle()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "done")
        sends = self.sends()
        final = next(text for text in sends if text.startswith("📬"))
        for index in range(1, 13):
            self.assertIn(f"`shots/p{index:02d}.png`", final)
        self.assertIn("本轮新建文件：", final)
        self.assertIn("未贴出的图片：`shots/huge.png`（31.0 MB，超过单个 30 MB 上限）。不会自动补发。", final)
        self.assertNotIn("`/send <路径>`", final)
        self.assertNotIn("工作区外", final)
        batches = [text for text in sends if text.startswith("`shots/")]
        self.assertEqual([text.count("![") for text in batches], [9, 3])
        self.assertEqual(len(self.api.calls_to("upload_file")), 12)
        self.addCleanup(setattr, _module, "MAX_TURN_UPLOAD_BYTES", _module.MAX_TURN_UPLOAD_BYTES)
        _module.MAX_TURN_UPLOAD_BYTES = 1
        self.deliver("please write many images")
        self.run_until_idle()
        final = next(text for text in reversed(self.sends()) if text.startswith("📬"))
        self.assertIn("（本轮上传合计超过 0 MB）", final)
        self.assertIn("单个 30 MB 以内的可用 `/send <路径>` 取。", final)

    def test_only_a_linked_shell_file_is_this_turns_whoever_else_writes(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("please write quietly [b](out/b.png)")
        self.run_until_idle()
        final = next(text for text in reversed(self.sends()) if text.startswith("📬"))
        self.assertIn("[b](/user_uploads/1/ab/x.txt)", final)
        self.assertIn("本轮新建文件：`out/b.png`", final)
        self.assertNotIn("a.png", final)
        self.assertEqual(self.api.calls_to("upload_file"), [{"name": "b.png"}])

    def test_a_progress_link_to_a_local_file_goes_up_or_is_said_in_words(self) -> None:
        self.deliver("/new claude proj")
        old = Path(self.session()["cwd"]) / "notes.txt"
        old.write_text("old")
        os.utime(old, (1, 1))
        self.deliver("please progress link")
        self.run_until_idle()
        card = next(
            call["content"] for call in reversed(self.api.calls_to("update_message")) if "本轮进度" in call["content"]
        )
        self.assertIn("修好了：![截图](/user_uploads/1/ab/x.txt)，", card)
        self.assertIn("旧的见 说明（`notes.txt`，不是本轮新建的，未上传；可用 `/send notes.txt` 取）。", card)
        self.assertNotIn("/out/shot.png)", card)
        self.assertEqual(self.api.calls_to("upload_file"), [{"name": "shot.png"}])

    def test_what_the_model_asks_mid_turn_gets_its_own_card_and_comes_back_under_the_answer(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("please ask twice 选 A 还是 B？")
        self.run_until_idle()
        cards = [call["content"] for call in self.api.calls_to("send_message") if "待你处理 · Claude Code" in call["content"]]
        self.assertIn(len(cards), (1, 2))
        self.assertIn("**1.** ❓ 打开 https://example.com/login 登录，好了回我一句", cards[-1])
        self.assertIn("**2.** ❓ 选 A 还是 B？", cards[-1])
        if len(cards) == 2:
            self.assertIn("「待你处理」已更新为下面那张（共 2 件）", "\n".join(c["content"] for c in self.api.calls_to("update_message")))
        final = self.sends()[-1]
        self.assertIn("完成：please ask twice", final)
        recap = final[final.index("**❓ 本轮中途问过你的事**"):]
        self.assertIn("❓ 打开 https://example.com/login 登录", recap)
        self.assertNotIn("❓ 选 A 还是 B？", recap)
        self.assertLess(final.index("**❓ 本轮中途问过你的事**"), final.index("*模型 "))
        self.assertEqual(self.executor._cards, {})
        self.assertIn("以「❓」开头", DELIVERY_NOTE)
        for send in (False, True):
            note = delivery_note("zh", send=send)
            for wanted in ("选项紧接其下、不空行，每项一行写成 `- 选项`", "短、最多五六个",
                           "他要知道的背景写在同一条正文里、问题之前"):
                self.assertIn(wanted, note)
            self.assertNotIn("有选项就列出来", note)
            note = delivery_note("en", send=send)
            for wanted in ("options directly under it, no blank line between, one per line as `- option`",
                           "short, at most five or six",
                           "what they need to know goes in the same message, before the question"):
                self.assertIn(wanted, note)
            self.assertNotIn("list the options if there are any", note)
            self.assertNotIn("\n", note.strip())
        self.deliver("hello")
        self.run_until_idle()
        self.assertEqual(len([c for c in self.api.calls_to("send_message") if "待你处理 · " in c["content"]]), len(cards))
        self.assertNotIn("本轮中途问过你", self.sends()[-1])

    def test_a_mid_turn_answer_stays_in_the_progress_card_and_only_its_question_gets_a_card(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("please answer mid-turn")
        self.run_until_idle()
        sent = [c["content"] for c in self.api.calls_to("send_message")]
        (card,) = [c for c in sent if "待你处理 · Claude Code" in c]
        self.assertIn("**1.** ❓ 要不要顺便清缓存？", card)
        self.assertRegex(card, r"清缓存？\n\*（进度第 \d+ 条 · \d\d:\d\d）\*")
        self.assertIn("）*\n\n```spoiler 背景\n在跑测试，还要两分钟。\n\n跑完再看日志。\n```\n\n*在本话题直接回复", card)
        progress = next(c["content"] for c in reversed(self.api.calls_to("update_message")) if "本轮进度" in c["content"])
        self.assertRegex(progress, r"\*\*\d+\. 进度\*\*\n在跑测试，还要两分钟。\n\n跑完再看日志。\n❓ 要不要顺便清缓存？")
        self.assertIn("```spoiler 🔧 工具 ×", progress)
        final = self.sends()[-1]
        self.assertIn("❓ 要不要顺便清缓存？", final)
        self.assertNotIn("spoiler 背景", final)
        self.assertEqual(self.executor._cards, {})
        self.assertIn("「待你处理」卡片", DELIVERY_NOTE)
        self.assertNotIn("💬", DELIVERY_NOTE)

    def test_a_question_in_the_answer_gets_no_card(self) -> None:
        self.deliver("/new claude proj")
        (queued,) = self.deliver("sleep 1.5")
        self.executor.run_once()
        self.wait_active(queued.turn["id"])
        time.sleep(0.2)
        self.deliver("中途插一句\n\n❓ 先做哪个？")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        self.assertFalse([c for c in self.api.calls_to("send_message") if "待你处理 · " in c["content"]], self.sends())
        final = next(c for c in reversed(self.sends()) if "完成：中途插一句" in c)
        self.assertIn("❓ 先做哪个？", final)
        self.assertNotIn("本轮中途问过你", final)
        progress = next(c["content"] for c in reversed(self.api.calls_to("update_message")) if "本轮进度" in c["content"])
        self.assertIn("完成：sleep 1.5", progress)

    def test_a_link_to_a_file_the_turn_made_is_that_file(self) -> None:
        self.deliver("/new claude proj")
        cwd = Path(self.session()["cwd"])
        old = cwd / "notes.txt"
        old.write_text("old")
        os.utime(old, (1, 1))
        links = f"[工具包 `tool.cmd`]({cwd}/out/pack.zip)、[说明](notes.txt)、`[码](out/pack.zip)`、[站](https://example.com/a)"
        self.deliver(f"please write zip {links}")
        self.run_until_idle()
        final = self.sends()[-1]
        self.assertIn("完成：please write zip [工具包 `tool.cmd`](/user_uploads/1/ab/x.txt)、", final)
        self.assertIn("、说明（`notes.txt`，不是本轮新建的，未上传；可用 `/send notes.txt` 取）、", final)
        self.assertIn("、`[码](out/pack.zip)`、[站](https://example.com/a)", final)
        self.assertEqual(self.api.calls_to("upload_file"), [{"name": "pack.zip"}])

        self.api.queue("upload_file", {"result": "error", "msg": "too big", "code": "BAD_REQUEST"})
        self.deliver(f"please write zip {links}")
        self.run_until_idle()
        final = self.sends()[-1]
        self.assertIn("完成：please write zip 工具包 `tool.cmd`（上传失败；可用 `/send` 取）、", final)
        self.assertNotIn("zcb-upload", final)

        self.api.queue("upload_file", {"result": "http-error", "msg": "Unexpected error from the server", "status_code": 413})
        self.deliver(f"please write zip {links}")
        self.run_until_idle()
        final = self.sends()[-1]
        self.assertIn("工具包 `tool.cmd`（服务器拒收，文件超过服务器的上传上限；拆小再发）、", final)

    def test_cards_show_effort_context_and_usage_is_recorded(self) -> None:
        self.deliver("/new claude proj")
        (queued,) = self.deliver("hello there")
        self.run_until_idle()
        final = self.sends()[-1]
        self.assertIn("*模型 claude-opus-5 · Effort xhigh · 权限 auto · 思考 开 · 用时 ", final)
        self.assertIn(f" · 上下文 3k/167k（2%） · 本轮估算 $0.01 · 保温 关 · 账号 login · 回合 {queued.turn['id'][:8]}*", final)
        card = [c["content"] for c in self.api.calls_to("update_message") if "本轮进度" in c["content"]][-1]
        self.assertTrue(card.endswith(f"。 · 回合 {queued.turn['id'][:8]}*"), card[-80:])
        session = self.session()
        self.assertEqual((session["last_effort"], session["context_used"], session["context_window"]), ("xhigh", 3000, 200000))
        self.assertEqual([(r["name"], r["utilization"]) for r in self.state.usage_windows()],
                         [("five_hour", 0.15), ("seven_day", 0.14)])
        self.deliver("/usage")
        usage = self.sends()[-1]
        self.assertIn("订阅额度（", usage)
        self.assertRegex(usage, r"- Claude 5 小时窗口：已用 15%，[23] 小时 \d+ 分后重置")
        self.assertRegex(usage, r"- Claude 7 天窗口（全部模型）：已用 14%，[12] 天 \d+ 小时后重置")
        self.assertEqual(self.api.calls_to("upload_file"), [])
        self.deliver("second")
        self.run_until_idle()
        self.assertIn("· Effort xhigh · 权限 auto ·", self.api.calls_to("update_message")[-1]["content"])

    def test_compact_runs_as_a_special_turn(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("hello")
        self.run_until_idle()
        (queued,) = self.deliver("/compact")
        self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "done")
        sends = self.sends()
        self.assertTrue(sends[-1].startswith("✅ 会话上下文已压缩；下一条任务从摘要继续。\n\n---\n\n*模型 claude-opus-5"), sends[-1])
        self.assertIn("Claude Code · 压缩上下文", self.api.calls_to("update_message")[-1]["content"])
        self.assertEqual(self.session()["context_used"], 3000)

    def test_a_tasks_card_shows_the_models_thinking_and_a_compactions_does_not(self) -> None:
        handed: list[bool] = []
        run_turn = self.runner.run_turn

        def watched(**kwargs):
            handed.append(kwargs["callbacks"].on_thinking is not None)
            return run_turn(**kwargs)

        self.runner.run_turn = watched
        self.deliver("/new claude proj")
        self.deliver("hello")
        self.run_until_idle()
        self.deliver("/compact")
        self.run_until_idle()
        self.assertEqual(handed, [True, False])
        self.assertNotIn("思考中", self.api.calls_to("update_message")[-1]["content"])

    def test_a_refused_compaction_is_reported_as_failed(self) -> None:
        session_id = self.arm_keepalive(due=False)
        tiered = self.runner.build_env
        self.runner.build_env = lambda: {**tiered(), "FAKE_CLAUDE_COMPACT_FAIL": "1"}
        (queued,) = self.deliver("/compact")
        self.run_until_idle()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "failed")
        final = self.sends()[-1]
        self.assertNotIn("已压缩", final)
        self.assertIn("429", final)
        self.assertIsNone(self.state.get_session(session_id)["keepalive_paused"])

    def test_close_stops_running_turn_and_frees_topic(self) -> None:
        self.deliver("/new claude proj")
        (queued,) = self.deliver("sleep 5")
        self.executor.run_once()
        self.wait_active(queued.turn["id"])
        self.deliver("/close")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        self.assertIn("运行中的任务已中断", self.sends()[-2] + self.sends()[-1])
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "interrupted")
        (reply,) = self.deliver("/new claude proj")
        self.assertIn("已新建 claude 会话", reply.content)

    def test_subagent_tracker_follows_the_real_event_shapes(self) -> None:
        from coding_wand.claude_runner import _Subagents
        tracker = _Subagents()
        agent = lambda tid, model=None: {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": tid, "name": "Agent", "input": {"prompt": "x", "subagent_type": "general-purpose", **({"model": model} if model else {})}}]}}
        self.assertEqual(tracker.consume(agent("toolu_bg", "opus")).text(), "子 agent 1（运行 1 · opus）")
        tracker.consume({"type": "system", "subtype": "task_started", "task_id": "a33d", "tool_use_id": "toolu_bg", "task_type": "local_agent", "is_backgrounded": True})
        tracker.consume({"type": "user", "tool_use_result": {"isAsync": True, "status": "async_launched", "agentId": "a33d", "resolvedModel": "claude-opus-5"},
                         "message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_bg", "content": "launched"}]}})
        self.assertEqual(tracker.summary().text(), "子 agent 1（运行 1 · claude-opus-5）")
        tracker.consume({"type": "assistant", "parent_tool_use_id": "toolu_bg", "message": {"model": "claude-opus-5-5", "content": []}})
        self.assertEqual(tracker.summary().models, ("claude-opus-5-5",))
        tracker.consume(agent("toolu_fg"))
        tracker.consume({"type": "assistant", "parent_tool_use_id": "toolu_fg", "message": {"model": "claude-haiku-4-5", "content": []}})
        tracker.consume({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_fg", "content": "done"}]}})
        self.assertEqual(tracker.summary().text(), "子 agent 2（运行 1 · 完成 1 · claude-opus-5-5、claude-haiku-4-5）")
        tracker.consume({"type": "system", "subtype": "task_notification", "task_id": "a33d", "status": "stopped"})
        self.assertEqual(tracker.summary().text(), "子 agent 2（完成 1 · 停止 1 · claude-opus-5-5、claude-haiku-4-5）")
        tracker.consume({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "toolu_fork", "name": "Agent", "input": {"prompt": "x", "subagent_type": "fork"}}]}})
        tracker.consume({"type": "assistant", "parent_tool_use_id": "toolu_fork", "message": {"model": "claude-opus-5-5", "content": []}})
        tracker.consume({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_fork", "content": "done"}]}})
        self.assertEqual(tracker.summary().text(), "子 agent 3（其中 fork 1 · 完成 2 · 停止 1 · claude-opus-5-5、claude-haiku-4-5）")
        self.assertIsNone(tracker.consume({"type": "tool_progress", "tool_use_id": "toolu_sh-heartbeat-0", "tool_name": "Bash",
                                           "parent_tool_use_id": "toolu_sh", "elapsed_time_seconds": 30, "heartbeat": True}))
        self.assertEqual(tracker.summary().total, 3)
        self.assertIsNone(tracker.consume({"type": "system", "subtype": "task_started", "task_id": "b1", "tool_use_id": "toolu_sh", "task_type": "local_bash", "is_backgrounded": True}))
        self.assertIsNone(_Subagents().summary())

    def test_subagent_continued_with_send_message_keeps_its_model(self) -> None:
        from coding_wand.claude_runner import _Subagents
        tracker = _Subagents()
        tracker.consume({"type": "system", "subtype": "task_started", "task_id": "tx1", "tool_use_id": "toolu_send",
                         "task_type": "local_agent", "is_backgrounded": True})
        tracker.consume({"type": "assistant", "parent_tool_use_id": "toolu_old_agent", "agent_id": "tx1",
                         "message": {"model": "claude-sonnet-9", "content": []}})
        tracker.consume({"type": "system", "subtype": "task_notification", "task_id": "tx1", "status": "completed"})
        self.assertEqual(tracker.summary().text(), "子 agent 1（完成 1 · claude-sonnet-9）")

    def test_a_claude_sub_agent_does_not_lend_its_model_context_or_text_to_the_turn(self) -> None:
        self.deliver("/new claude proj")
        (queued,) = self.deliver("subagent task")
        self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "done", turn["error"])
        self.assertEqual(turn["final_text"], "完成：subagent task" + DELIVERY_NOTE)
        self.assertEqual(turn["actual_model"], "claude-opus-5")
        self.assertEqual(self.session()["last_model"], "claude-opus-5")
        self.assertLess(self.session()["context_used"], 10_000)
        cards = [call["content"] for call in self.api.calls_to("update_message")]
        self.assertFalse(any("模型 claude-haiku" in card for card in cards), cards[-1])
        self.assertTrue(any("子代理列目录" in card for card in cards))
        self.assertTrue(any("子 agent 1（" in card and "claude-haiku-4-5）" in card for card in cards), cards)
        self.assertIn(" · 子 agent 1（完成 1 · claude-haiku-4-5） · ", self.sends()[-1])

    def test_a_codex_sub_agent_does_not_end_or_answer_the_parent_turn(self) -> None:
        self.deliver("/new codex proj")
        (queued,) = self.deliver("subagent task")
        self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "done", turn["error"])
        self.assertEqual(turn["final_text"], "完成：subagent task" + DELIVERY_NOTE)
        self.assertNotIn("子任务摘要", turn["final_text"])
        log = Path(turn["raw_log_path"]).read_text(encoding="utf-8")
        ack = next(json.loads(line) for line in log.splitlines()
                   if '"turn"' in line and '"result"' in line and '"inProgress"' in line)
        self.assertEqual(turn["native_turn_id"], ack["result"]["turn"]["id"])
        self.assertNotIn("child.txt", self.sends()[-1])
        self.assertEqual(self.session()["context_used"], 14408)

    def test_codex_session_runs_steers_compacts_and_is_listed(self) -> None:
        (reply,) = self.deliver("/new codex proj")
        self.assertIn("已新建 codex 会话", reply.content)
        (queued,) = self.deliver("看看 tool 和 plan")
        self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "done", turn["error"])
        self.assertEqual(turn["final_text"], "完成：看看 tool 和 plan" + DELIVERY_NOTE)
        session = self.session()
        self.assertTrue(session["cli_session_id"])
        self.assertEqual((session["last_model"], session["last_effort"], session["context_used"], session["context_window"]),
                         ("gpt-5.6-sol", "medium", 14408, 258400))
        final = self.sends()[-1]
        self.assertIn("本轮新建文件：`notes.txt`", final)
        self.assertIn("*模型 gpt-5.6-sol · Effort medium · 权限 never · 思考 开 · 用时 ", final)
        progress = self.api.calls_to("update_message")[-1]["content"]
        self.assertIn("**Codex · 本轮进度**", progress)
        self.assertIn("**Command** · ls -la", progress)
        self.assertIn("🔄 改代码", progress)
        self.assertIn("先看看目录。", progress)
        self.assertEqual([(r["name"], r["utilization"]) for r in self.state.usage_windows()],
                         [("codex_5h", 0.12), ("codex_7d", 0.45)])
        rollout_path = self.codex_runner.transcript_path(session["cli_session_id"])
        self.assertIsNotNone(rollout_path)
        self.assertEqual(turn["native_turn_id"], read_codex_rollout(rollout_path).turns[0].turn_id)

        (queued2,) = self.deliver("sleep 4 请慢一点")
        self.executor.run_once()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not self.codex_runner.turn_started(queued2.turn["id"]):
            time.sleep(0.05)
        self.assertTrue(self.codex_runner.turn_started(queued2.turn["id"]), "codex turn did not start")
        (action,) = self.deliver("追加要求")
        self.assertEqual(type(action).__name__, "TurnInput")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        self.assertIn("已收到，交给当前任务；模型做完手头这一步后读到，读到时这条消息上会出现 📖。", self.sends())
        self.assertIn(f"+book:{action.input['source_message_id']}", self.api.reactions())
        self.assertIn("补充：追加要求", self.state.get_turn(queued2.turn["id"])["final_text"])
        raw = Path(self.state.get_turn(queued2.turn["id"])["raw_log_path"]).read_text(encoding="utf-8")
        self.assertNotIn("HISTORY-ECHO", raw)

        (status,) = self.deliver("/status")
        self.assertIn(f"原生会话：{session['cli_session_id']}", status.content)
        self.assertIn("Effort：默认；最近完成的一轮实际 medium", status.content)
        (listing,) = self.deliver("/sessions codex", topic="Other topic")
        self.assertIn(session["cli_session_id"], listing.content)
        self.assertIn("已绑定话题「Task one」", listing.content)
        (compact,) = self.deliver("/compact")
        self.run_until_idle()
        self.assertTrue(self.sends()[-1].startswith("✅ 会话上下文已压缩"), self.sends()[-1])
        self.deliver("/rename Codex 试验")
        self.assertEqual(self.sends()[-1], "会话已改名为「Codex 试验」。")
        self.assertIn('"thread_name": "Codex 试验"', (Path(self.temporary.name) / "codex" / "session_index.jsonl").read_text(encoding="utf-8"))
        self.assertEqual(self.session()["display_name"], "Codex 试验")

    def test_fork_branches_a_claude_session_and_leaves_the_original(self) -> None:
        self.deliver("/new claude proj")
        (queued,) = self.deliver("第一轮")
        self.run_until_idle()
        before = self.session()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "done")
        self.deliver("/fork")
        after = self.session()
        self.assertNotEqual(after["cli_session_id"], before["cli_session_id"])
        name = before["display_name"]
        self.assertEqual(after["display_name"], name)
        self.assertIsNone(after["sync_cursor"])
        reply = self.sends()[-1]
        self.assertIn("分叉出新会话", reply)
        self.assertIn("第一轮", reply)
        self.assertIn(f"原会话改名为「{name} 原始」", reply)
        self.assertIn(f"/attach claude {before['cli_session_id']}", reply)
        titles = lambda native: [json.loads(line).get("customTitle") for line in self.runner.transcript_path(native).read_text(encoding="utf-8").splitlines() if '"custom-title"' in line]
        self.assertEqual(titles(before["cli_session_id"])[-1], f"{name} 原始")
        self.assertEqual(titles(after["cli_session_id"])[-1], name)
        forked = self.runner.transcript_path(after["cli_session_id"])
        self.assertIsNotNone(forked)
        copied = [json.loads(line) for line in forked.read_text(encoding="utf-8").splitlines()]
        self.assertIn("第一轮", json.dumps(copied, ensure_ascii=False))
        self.assertIsNotNone(self.runner.transcript_path(before["cli_session_id"]))
        (queued2,) = self.deliver("第二轮")
        self.run_until_idle()
        self.assertEqual(self.state.get_turn(queued2.turn["id"])["status"], "done")
        self.assertEqual(self.session()["cli_session_id"], after["cli_session_id"])

    def test_fork_moves_the_topic_to_a_copied_codex_thread(self) -> None:
        self.deliver("/new codex proj")
        (queued,) = self.deliver("第一轮")
        self.run_until_idle()
        before = self.session()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "done")
        self.deliver("/fork")
        after = self.session()
        self.assertNotEqual(after["cli_session_id"], before["cli_session_id"])
        self.assertEqual(after["display_name"], before["display_name"])
        self.assertIsNone(after["sync_cursor"])
        reply = self.sends()[-1]
        self.assertIn("分叉出新线程", reply)
        self.assertIn("第一轮", reply)
        self.assertIn(f"原线程改名为「{before['display_name']} 原始」", reply)
        self.assertIn(f"/attach codex {before['cli_session_id']}", reply)
        forked = self.codex_runner.transcript_path(after["cli_session_id"])
        self.assertIsNotNone(forked)
        self.assertNotIn("第一轮", forked.read_text(encoding="utf-8"))
        self.assertEqual([turn.user_text for turn in read_codex_rollout(forked).turns], ["第一轮"])
        (queued2,) = self.deliver("第二轮")
        self.run_until_idle()
        self.assertEqual(self.state.get_turn(queued2.turn["id"])["status"], "done")
        self.assertEqual(self.session()["cli_session_id"], after["cli_session_id"])
        self.assertEqual([turn.user_text for turn in read_codex_rollout(forked).turns], ["第一轮", "第二轮"])

    def test_fork_into_a_new_topic_leaves_this_one_as_it_is(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("/model haiku")
        self.deliver("第一轮")
        self.run_until_idle()
        before = self.session()
        self.deliver("/fork Task one")
        self.assertIn("已经绑定了会话", self.sends()[-1])
        self.deliver("/fork 支线 A")
        self.assertEqual(self.session(), {**before, "updated_at": self.session()["updated_at"]})
        self.assertIn("已分叉到新话题「支线 A」", self.sends()[-1])
        intro = [c for c in self.api.calls_to("send_message") if c.get("topic") == "支线 A"]
        self.assertEqual(len(intro), 1)
        self.assertIn("从话题「Task one」", intro[0]["content"])
        self.assertIn("第一轮", intro[0]["content"])
        branch = self.state.resolve_session(stream_id=STREAM, topic="支线 A")
        self.assertEqual(branch["display_name"], "支线 A")
        self.assertNotEqual(branch["cli_session_id"], before["cli_session_id"])
        self.assertEqual(branch["model_override"], before["model_override"])
        (queued,) = self.deliver("第二轮", topic="支线 A")
        self.run_until_idle()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["session_id"], branch["id"])
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "done")

    def test_fork_into_a_new_topic_keeps_the_sessions_settings_but_not_keepalive(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("/permission manual")
        self.deliver("/autocompact 40万")
        self.deliver("第一轮")
        self.run_until_idle()
        self.state.update_session(self.session()["id"], keepalive_on=1, keepalive_hours=2.0)
        self.deliver("/fork 支线 A")
        branch = self.state.resolve_session(stream_id=STREAM, topic="支线 A")
        self.assertEqual(branch["permission_mode"], "manual")
        self.assertEqual(branch["autocompact"], 400_000)
        self.assertFalse(branch["keepalive_on"])
        self.assertIsNone(branch["keepalive_hours"])
        original = self.session()
        self.assertIsNone(original["model_override"])
        self.assertTrue(original["last_model"])
        self.assertEqual(branch["last_model"], original["last_model"])
        self.assertEqual(self.executor.model_for(branch, resume=True), original["last_model"])

    def test_a_branch_from_the_latest_turn_keeps_its_size_and_any_branch_its_effort(self) -> None:
        self.deliver("/new claude proj")
        for word in ("甲", "乙"):
            self.deliver(word)
            self.run_until_idle()
        figures = dict(last_effort="high", context_used=500_000, context_window=1_000_000,
                       context_at="2026-10-27T10:00:00.000+00:00")
        self.state.update_session(self.session()["id"], **figures)
        self.deliver("/fork 支线 A")
        branch = self.state.resolve_session(stream_id=STREAM, topic="支线 A")
        self.assertEqual({key: branch[key] for key in figures}, figures)
        self.deliver("/fork -1 支线 B")
        branch = self.state.resolve_session(stream_id=STREAM, topic="支线 B")
        self.assertEqual((branch["last_effort"], branch["context_used"], branch["context_window"]), ("high", 100, 1_000_000))
        self.assertGreater(str(branch["context_at"]), "2026-10-27T10:00:00.000+00:00")

    def test_a_cut_puts_the_context_count_back_to_the_kept_turn(self) -> None:
        self.deliver("/new claude proj")
        for word in ("第一轮", "第二轮", "第三轮"):
            self.deliver(word)
            self.run_until_idle()
        self.assertEqual(self.session()["context_used"], 3000)
        self.deliver("/rewind -2")
        self.assertIn("已回退 2 轮", self.sends()[-1])
        self.assertEqual(self.session()["context_used"], 100)
        self.deliver("/context")
        self.assertIn("上下文：100 / 167,000 tokens", self.sends()[-1])
        self.deliver("第四轮")
        self.run_until_idle()
        self.assertEqual(self.session()["context_used"], 3000)
        self.deliver("/fork -1")
        self.assertIn("已分叉出新会话", self.sends()[-1])
        self.assertEqual(self.session()["context_used"], 100)

    def test_a_codex_cut_takes_the_kept_turns_token_count(self) -> None:
        self.deliver("/new codex proj")
        for word in ("一", "二", "三"):
            self.deliver(word)
            self.run_until_idle()
        self.state.update_session(self.session()["id"], context_used=999_999, context_window=258_400,
                                  context_at="2026-10-29T10:00:00.000+00:00")
        self.deliver("/rewind -1")
        self.assertIn("已回退 1 轮", self.sends()[-1])
        self.assertEqual((self.session()["context_used"], self.session()["context_window"]), (200, 258_400))

    def test_rewind_previews_then_goes_back_and_the_next_turn_carries_on_from_there(self) -> None:
        from coding_wand.native_sync import chain_turns
        self.deliver("/new claude proj")
        for word in ("第一轮", "第二轮", "第三轮"):
            self.deliver(word)
            self.run_until_idle()
        native = self.session()["cli_session_id"]
        chain = lambda: [t.user_text for t in chain_turns(self.runner.transcript_path(native)) if not t.tick]
        self.deliver("/rewind -2 预览")
        preview = self.sends()[-1]
        self.assertIn("**保留到这一轮**", preview)
        self.assertIn("完成：第一轮", preview)
        self.assertIn("**将丢掉的 2 轮**", preview)
        self.assertIn("「第二轮」", preview)
        self.assertIn("「第三轮」", preview)
        self.assertIn("只是预览，没有执行", preview)
        self.assertEqual(chain(), ["第一轮", "第二轮", "第三轮"])
        self.deliver("/rewind -5")
        self.assertIn("往前最多能退 2 轮", self.sends()[-1])
        self.deliver("/rewind -2")
        self.assertIn("已回退 2 轮", self.sends()[-1])
        self.assertIn("**文件**：那几轮没有用写文件、改文件工具改过文件，不用恢复。", self.sends()[-1])
        self.assertEqual(self.session()["cli_session_id"], native)
        self.assertEqual(chain(), ["第一轮"])
        self.deliver("第四轮")
        self.run_until_idle()
        self.assertEqual(chain(), ["第一轮", "第四轮"])

    def test_a_claude_rewind_puts_back_the_files_those_turns_wrote(self) -> None:
        from coding_wand.native_sync import chain_turns
        proj = self.settings.workspace_roots[0] / "proj"
        self.deliver("/new claude proj")
        self.deliver("一 WRITE:a.txt=v1")
        self.run_until_idle()
        self.deliver("二 WRITE:a.txt=v2 WRITE:out/b.txt=new")
        self.run_until_idle()
        self.deliver("三")
        self.run_until_idle()
        self.assertEqual(((proj / "a.txt").read_text(), (proj / "out" / "b.txt").exists()), ("v2", True))
        self.deliver("/rewind -2 预览")
        preview = self.sends()[-1]
        self.assertIn("**文件会恢复**到那一轮开始前：2 个（+1 −2 行）\n`a.txt`、`out/b.txt`", preview)
        self.assertIn("用命令行（shell）改的文件不在备份里", preview)
        self.assertEqual((proj / "a.txt").read_text(), "v2")
        self.deliver("/rewind -2")
        done = self.sends()[-1]
        self.assertIn("已回退 2 轮", done)
        self.assertIn("**文件已恢复**到那一轮开始前：2 个", done)
        self.assertEqual(((proj / "a.txt").read_text(), (proj / "out" / "b.txt").exists()), ("v1", False))
        native = self.session()["cli_session_id"]
        self.assertEqual([t.user_text for t in chain_turns(self.runner.transcript_path(native))], ["一 WRITE:a.txt=v1"])

    def test_a_rewind_over_turns_from_before_backups_leaves_files_alone(self) -> None:
        proj = self.settings.workspace_roots[0] / "proj"
        self.deliver("/new claude proj")
        self.deliver("一")
        self.run_until_idle()
        from coding_wand import claude_runner
        self.addCleanup(setattr, claude_runner, "FILE_CHECKPOINTS_ENV", claude_runner.FILE_CHECKPOINTS_ENV)
        claude_runner.FILE_CHECKPOINTS_ENV = "ZCB_TEST_NO_CHECKPOINTS"
        self.deliver("二 WRITE:c.txt=x")
        self.run_until_idle()
        self.deliver("/rewind -1")
        done = self.sends()[-1]
        self.assertIn("已回退 1 轮", done)
        self.assertIn("**文件**：那几轮没有文件备份（比如是在 Bot 之外跑的，或早于备份功能），不会动文件。", done)
        self.assertTrue((proj / "c.txt").exists())

    def test_fork_back_into_a_new_topic_leaves_out_the_last_turns(self) -> None:
        from coding_wand.native_sync import chain_turns
        self.deliver("/new claude proj")
        for word in ("甲", "乙"):
            self.deliver(word)
            self.run_until_idle()
        self.deliver("/fork -1 支线 预览")
        self.assertIn("支线会开在新话题「支线」", self.sends()[-1])
        self.assertIsNone(self.state.resolve_session(stream_id=STREAM, topic="支线"))
        self.deliver("/fork -1 支线")
        branch = self.state.resolve_session(stream_id=STREAM, topic="支线")
        self.assertEqual([t.user_text for t in chain_turns(self.runner.transcript_path(branch["cli_session_id"]))], ["甲"])
        self.assertEqual(len(chain_turns(self.runner.transcript_path(self.session()["cli_session_id"]))), 2)

    def test_a_codex_rewind_moves_the_topic_to_a_thread_cut_before_the_dropped_turns(self) -> None:
        self.deliver("/new codex proj")
        for word in ("一", "二", "三"):
            self.deliver(word)
            self.run_until_idle()
        before = self.session()
        self.deliver("/rewind -1")
        reply = self.sends()[-1]
        self.assertIn("已回退 1 轮", reply)
        self.assertIn(f"原线程改名为「{before['display_name']} 回退前」", reply)
        after = self.session()
        self.assertNotEqual(after["cli_session_id"], before["cli_session_id"])
        self.assertEqual(after["display_name"], before["display_name"])
        self.assertIn("那几轮里改过的文件不会自动复原（Codex 没有文件备份）。", reply)
        kept = lambda: [turn.user_text for turn in
                        read_codex_rollout(self.codex_runner.transcript_path(self.session()["cli_session_id"])).turns]
        self.assertEqual(kept(), ["一", "二"])
        self.deliver("四")
        self.run_until_idle()
        self.assertEqual(kept(), ["一", "二", "四"])
        self.deliver("/recap 3")
        self.assertIn("共 3 轮完成", self.sends()[-1])
        self.deliver("/rewind -2")
        self.assertIn("已回退 2 轮", self.sends()[-1])
        self.assertEqual(kept(), ["一"])

    def test_a_codex_question_mid_turn_is_its_own_message_and_a_number_answers_it(self) -> None:
        self.deliver("/new codex proj")
        (queued,) = self.deliver("askme then sleep 4")
        self.executor.run_once()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not any("待你处理 · Codex" in s for s in self.sends()):
            time.sleep(0.05)
        (question,) = [s for s in self.sends() if "待你处理 · Codex" in s]
        self.assertIn("**1.** ❓ 用哪种风格？\n1. 简洁\n2. 详细\n*回复编号或直接写你的答案；Codex 不停下来等", question)
        self.assertFalse(any("在任务中途问你" in s for s in self.sends()))
        self.deliver("2")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        final = self.state.get_turn(queued.turn["id"])["final_text"]
        self.assertTrue(final.startswith("完成：askme then sleep 4"), final)
        self.assertIn("补充：2 (详细)", final)
        from coding_wand.executor import answer_text, ask_items, ask_message
        self.assertTrue(ask_items("Codex", (("❓️ 要不要继续？", ()),))[0].startswith("❓ 要不要继续？\n"))
        self.assertEqual([answer_text(t, ("a", "b")) for t in ("①", "²", "3", " 1 ")], ["①", "²", "3", "1 (a)"])
        self.assertIn("❓ **Codex 在任务中途问你**", ask_message("Codex", (("用哪种风格？", ("简洁", "详细")),)))
        self.assertIn("用哪种风格？\n1. 简洁\n2. 详细", ask_message("Codex", (("用哪种风格？", ("简洁", "详细")),)))
        progress = "\n".join(c["content"] for c in self.api.calls_to("update_message"))
        self.assertIn("**2. 进度**\n❓ 用哪种风格？\n1. 简洁\n2. 详细", progress)
        self.assertRegex(question, r"\*（进度第 2 条 · \d\d:\d\d）\*")
        posted = next(m for m in reversed(self.sends()) if "完成：askme then sleep 4" in m)
        self.assertIn("**❓ 本轮中途问过你的事**（汇总在上面的「待你处理」卡片）\n\n❓ 用哪种风格？", posted)
        self.assertEqual(self.executor._asked, {})

    def test_agent_send_posts_a_file_mid_turn_and_the_answer_does_not_post_it_again(self) -> None:
        from coding_wand import send_spool
        root = Path(self.temporary.name)
        self.executor.send_root = root / "send"
        self.executor.send_bin = send_spool.install(root / "bin").parent
        self.deliver("/new claude proj")
        cwd = Path(self.session()["cwd"])
        self.deliver(f"please agent-send it [clip]({cwd}/out/clip.png)")
        self.run_until_idle()
        sent = [c["content"] for c in self.api.calls_to("send_message")]
        (posted,) = [c for c in sent if "（任务中途发来）" in c]
        self.assertTrue(posted.startswith("第一张\n📎 `clip.png`（任务中途发来）\n![x.txt](/user_uploads/1/ab/x.txt)"), posted)
        final = next(c for c in reversed(sent) if "完成：please agent-send it" in c)
        self.assertLess(sent.index(posted), sent.index(final))
        self.assertIn("[clip](/user_uploads/1/ab/x.txt)", final)
        self.assertEqual(self.api.calls_to("upload_file"), [{"name": "clip.png"}])
        (manifest,) = (root / "send" / str(self.session()["id"])).glob("*.queued")
        self.assertEqual(send_spool.load(manifest)["files"][0]["name"], "clip.png")

    def test_a_turns_environment_carries_what_the_windows_cmd_wrappers_need(self) -> None:
        from unittest import mock
        from coding_wand import send_spool, spool as spool_module
        root = Path(self.temporary.name)
        self.executor.send_root = root / "send"
        self.executor.send_bin = send_spool.install(root / "bin").parent
        real_run, seen = self.runner.run_turn, []

        def run_turn(**kwargs):
            seen.append(dict(kwargs.get("extra_env") or {}))
            return real_run(**kwargs)

        self.runner.run_turn = run_turn
        self.deliver("/new claude proj")
        self.deliver("hello")
        self.run_until_idle()
        with mock.patch.object(spool_module, "wrapper_env", return_value={"ZCB_PYTHON": "py.exe", "ZCB_COMMANDS_DIR": "dir"}):
            self.deliver("again")
            self.run_until_idle()
        self.assertEqual(len(seen), 2, seen)
        self.assertNotIn("ZCB_PYTHON", seen[0])
        self.assertEqual((seen[1]["ZCB_PYTHON"], seen[1]["ZCB_COMMANDS_DIR"]), ("py.exe", "dir"))
        self.assertIn(send_spool.SEND_ENV, seen[1])

    def test_a_turns_environment_carries_the_language_the_commands_speak(self) -> None:
        from coding_wand import send_spool
        root = Path(self.temporary.name)
        self.executor.send_root = root / "send"
        self.executor.send_bin = send_spool.install(root / "bin").parent
        real_run, seen = self.runner.run_turn, []

        def run_turn(**kwargs):
            seen.append(dict(kwargs.get("extra_env") or {}))
            return real_run(**kwargs)

        self.runner.run_turn = run_turn
        self.deliver("/new claude proj")
        self.deliver("hello")
        self.run_until_idle()
        self.deliver("/language en")
        self.deliver("again")
        self.run_until_idle()
        self.assertEqual([env.get(send_spool.LANGUAGE_ENV) for env in seen], ["zh", "en"], seen)

    def test_a_turns_environment_carries_the_address_agy_goes_through_and_never_a_password(self) -> None:
        from types import SimpleNamespace
        from coding_wand import send_spool
        from coding_wand.executor import AGY_RELAY_ENV
        root = Path(self.temporary.name)
        self.executor.send_root = root / "send"
        self.executor.send_bin = send_spool.install(root / "bin").parent
        real_run, seen = self.runner.run_turn, []

        def run_turn(**kwargs):
            seen.append(dict(kwargs.get("extra_env") or {}))
            return real_run(**kwargs)

        self.runner.run_turn = run_turn
        self.deliver("/new claude proj")
        addresses = (None, "http://127.0.0.1:4321", "http://someone:secret@proxy.example.com:3128")
        for number, address in enumerate(addresses):
            self.executor.runners["antigravity"] = SimpleNamespace(proxy=address)
            self.deliver(f"hello {number}")
            self.run_until_idle()
        self.assertEqual([env.get(AGY_RELAY_ENV) for env in seen], [None, "http://127.0.0.1:4321", None])

    def test_the_bot_sends_nothing_from_outside_the_workspace_or_outside_a_turn(self) -> None:
        import json
        from coding_wand import send_spool
        root = Path(self.temporary.name)
        self.executor.send_root = root / "send"
        self.executor.send_bin = send_spool.install(root / "bin").parent
        self.deliver("/new claude proj")
        self.deliver("hello")
        self.run_until_idle()
        session = self.session()
        spool = root / "send" / str(session["id"])
        secret = root / "secret.txt"
        secret.write_text("no")

        def manifest(name: str, source: Path, created: float) -> Path:
            snapshots = spool / name
            (snapshots / "0").mkdir(parents=True)
            (snapshots / "0" / source.name).write_text("copy")
            info = source.stat()
            data = {"files": [{"source": str(source), "snapshot": str(snapshots / "0" / source.name), "name": source.name,
                               "size": info.st_size, "mtime_ns": info.st_mtime_ns}], "note": "", "created": created}
            (spool / f"{name}.json").write_text(json.dumps(data))
            return spool / f"{name}.json"

        outside = manifest("a", secret, time.time())
        self.assertEqual(self.executor.deliver_sends(), 0)
        self.assertTrue(outside.with_suffix(send_spool.ORPHAN).exists())
        os.mkfifo(spool / "fifo.json")
        done: list[int] = []
        with self.assertLogs("coding_wand.executor", level="ERROR"):
            step = threading.Thread(target=lambda: done.append(self.executor.deliver_sends()), daemon=True)
            step.start()
            step.join(10)
        self.assertEqual(done, [0], "the executor's loop waits on a FIFO in the spool")
        self.assertTrue((spool / "fifo.orphan").exists())
        elsewhere = root / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "notes.json").write_text("{}")
        (root / "send" / "linked").symlink_to(elsewhere, target_is_directory=True)
        self.assertEqual(self.executor.deliver_sends(), 0)
        self.assertEqual([path.name for path in elsewhere.iterdir()], ["notes.json"])
        from coding_wand import executor as executor_module
        inside = Path(session["cwd"]) / "ok.txt"
        inside.write_text("ok")
        idle = manifest("b", inside, time.time())
        saved, executor_module.SEND_GRACE_SECONDS = executor_module.SEND_GRACE_SECONDS, 0.0
        try:
            time.sleep(0.05)
            self.assertEqual(self.executor.deliver_sends(), 0)
        finally:
            executor_module.SEND_GRACE_SECONDS = saved
        self.assertTrue(idle.with_suffix(send_spool.ORPHAN).exists())
        self.executor.run_once()
        self.assertEqual(self.api.calls_to("upload_file"), [])
        snapshot = spool / "c" / "0" / "ok.txt"
        snapshot.parent.mkdir(parents=True)
        snapshot.symlink_to(secret)
        self.executor.outbox.enqueue(idempotency_key="send:test:c", operation="upload_file", payload={
            "stream_id": int(session["stream_id"]), "topic": str(session["current_topic"]), "paths": [str(snapshot)],
            "captions": ["📎 `ok.txt`"], "language": "zh", "within": str(spool / "c")})
        self.executor.run_once()
        self.assertEqual(self.api.calls_to("upload_file"), [])
        self.assertIn("📎 `ok.txt`：不在发件目录里，未上传", self.sends()[-1])

    def offer_usage(self) -> Path:
        from coding_wand import usage_spool
        root = Path(self.temporary.name)
        self.executor.send_root = root / "send"
        self.executor.send_bin = usage_spool.install(root / "bin").parent
        return root / "send"

    def usage_spool_of_a_session_just_run(self) -> Path:
        root = self.offer_usage()
        self.deliver("/new claude proj")
        self.deliver("hello")
        self.run_until_idle()
        spool = root / str(self.session()["id"])
        spool.mkdir(parents=True, exist_ok=True)
        return spool

    def login_answers_usage(self, calls: list[str]) -> None:
        import json as _json
        from coding_wand import usage_api
        self.settings.claude_home.mkdir(parents=True, exist_ok=True)
        (self.settings.claude_home / ".credentials.json").write_text(
            _json.dumps({"claudeAiOauth": {"accessToken": "sk-ant-oat01-login"}}))

        def opener(request, timeout):
            calls.append(request.headers["Authorization"].removeprefix("Bearer "))
            return _json.dumps({"limits": [{"kind": "session", "percent": 40 + len(calls), "resets_at": None}]}).encode()

        original = usage_api.fetch_windows
        usage_api.fetch_windows = lambda token, **kw: original(token, opener=opener)
        self.addCleanup(setattr, usage_api, "fetch_windows", original)

    def claude_reading(self, used: float, *, hours_ago: float = 0.0, account: str = "login") -> None:
        from datetime import datetime, timedelta, timezone
        self.state.record_usage(model="claude-fable-5", account=account,
                                windows={"five_hour": {"utilization": used, "resetsAt": int(time.time()) + 7200}})
        seen = (datetime.now(timezone.utc) - timedelta(hours=hours_ago, minutes=5 if hours_ago else 0)).isoformat()
        with self.state.connect() as connection:
            connection.execute("UPDATE usage_windows SET observed_at = ? WHERE account = ?", (seen, account))

    def usage_question(self, spool: Path, name: str) -> str | None:
        from coding_wand import usage_spool
        spool.mkdir(parents=True, exist_ok=True)
        (spool / f"{name}{usage_spool.ASK}").write_text("{}")
        started = self.executor.answer_usage_asks()
        answer, taken = spool / f"{name}{usage_spool.ANSWER}", spool / f"{name}{usage_spool.TAKEN}"
        deadline = time.monotonic() + 30
        while taken.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(taken.exists(), sorted(path.name for path in spool.iterdir()))
        self.assertEqual(started, 1 if answer.exists() else 0)
        return answer.read_text() if answer.exists() else None

    def test_a_running_tasks_usage_question_gets_a_live_read_and_nothing_is_posted(self) -> None:
        spool = self.usage_spool_of_a_session_just_run()
        calls: list[str] = []
        self.login_answers_usage(calls)
        self.state.record_usage(model=None, windows={"five_hour": {"utilization": 0.1, "resets_at": None}}, account="login")
        posted = len(self.sends())
        self.deliver("/usage")
        self.assertEqual(calls, [])
        self.assertIn("10%", self.sends()[-1])
        posted += 1

        first = self.usage_question(spool, "q1")
        self.assertEqual(calls, ["sk-ant-oat01-login"])
        assert first is not None
        self.assertIn("41%", first)
        self.assertNotIn("10%", first)
        self.assertTrue(first.startswith("订阅额度（刚刚探测）：\n\n- Claude 5 小时窗口：已用 41%，重置时间未知\n"), first)
        self.assertNotIn("读数", first)
        self.assertEqual(self.handler.USAGE_NOW_REUSE_SECONDS, 60.0)
        self.assertEqual(self.usage_question(spool, "q2"), first)
        self.assertEqual(len(calls), 1)
        self.handler.USAGE_NOW_REUSE_SECONDS = 0.0
        self.addCleanup(delattr, self.handler, "USAGE_NOW_REUSE_SECONDS")
        third = self.usage_question(spool, "q3")
        self.assertEqual(len(calls), 2)
        assert third is not None
        self.assertIn("42%", third)
        self.assertEqual(len(self.sends()), posted)
        self.assertEqual(sorted(path.suffix for path in spool.iterdir() if "usage" in path.suffix), [".usage-answer"] * 3)

    def test_a_usage_question_outside_a_turn_or_without_a_reader_reads_nothing(self) -> None:
        from coding_wand import executor as executor_module
        from coding_wand import usage_spool
        spool = self.usage_spool_of_a_session_just_run()
        asked: list[int] = []
        self.executor.usage_answer = lambda: str(asked.append(1) or "读到了")
        self.assertEqual(self.usage_question(spool, "live"), "读到了")
        with self.assertLogs("coding_wand.executor", level="WARNING") as logged:
            self.assertIsNone(self.usage_question(spool.parent / ("0" * 32), "stray"))
        self.assertIn("no such session", logged.output[0])
        def broken() -> str:
            raise RuntimeError("boom")
        self.executor.usage_answer = broken
        with self.assertLogs("coding_wand.executor", level="ERROR"):
            self.assertEqual(self.usage_question(spool, "broken"), "查额度时出错：RuntimeError: boom")
        self.executor.usage_answer = None
        self.assertEqual(self.usage_question(spool, "nobody"), "这台 Bot 现在查不了额度。")
        self.executor.usage_answer = lambda: str(asked.append(1) or "读到了")
        saved, executor_module.SEND_GRACE_SECONDS = executor_module.SEND_GRACE_SECONDS, 0.0
        try:
            time.sleep(0.05)
            self.assertEqual(self.usage_question(spool, "idle"), "`agent-usage` 只在这个会话的任务进行中能用。")
        finally:
            executor_module.SEND_GRACE_SECONDS = saved
        self.assertEqual(asked, [1])
        self.executor.send_bin = None
        written = spool / f"by-hand{usage_spool.ASK}"
        written.write_text("{}")
        self.assertEqual(self.executor.answer_usage_asks(), 0)
        self.assertEqual(usage_spool.asks(spool.parent), [written])
        self.executor.send_root, self.executor.send_bin = None, spool.parent.parent / "bin"
        self.assertEqual(self.executor.answer_usage_asks(), 0)
        self.assertEqual(asked, [1])

    def test_without_the_subscription_api_a_tasks_usage_answer_says_how_old_claudes_figures_are(self) -> None:
        from coding_wand import usage_api
        self.executor.settings = replace(self.executor.settings, subscription_api=False)
        calls: list[str] = []
        probes: list[dict] = []
        original = usage_api.fetch_windows
        usage_api.fetch_windows = lambda token, **kw: calls.append(token) or {}
        self.addCleanup(setattr, usage_api, "fetch_windows", original)
        self.runner.probe_usage = lambda **kw: probes.append(kw) or (None, {})
        self.addCleanup(delattr, self.runner, "probe_usage")
        self.claude_reading(0.12, hours_ago=3)

        answer = self.handler.usage_now()
        self.assertEqual((calls, probes), ([], []))
        lines = answer.split("\n")
        self.assertEqual(lines[0], "订阅额度（Claude 沿用最近观测，Codex 和 Antigravity 实时）：")
        self.assertEqual(lines[2], "这台 Bot 没有开 `WAND_SUBSCRIPTION_API`，任务进行中读不到 Claude 的额度：下面 Claude 的数字"
                                   "是最近一个回合结束时报的，正在跑的这一轮用掉的不在里面。")
        (claude,) = [line for line in lines if line.startswith("- Claude 5 小时窗口")]
        self.assertRegex(claude, r"^- Claude 5 小时窗口：已用 12%，1 小时 5\d 分后重置（3 小时前的读数，不是现在的）$")
        live = [line for line in lines if line.startswith(("- Codex ", "- Antigravity "))]
        self.assertGreaterEqual(len(live), 2, answer)
        self.assertFalse([line for line in live if "读数" in line], answer)
        with i18n.use("en"):
            english = self.handler.usage_now().split("\n")
        self.assertEqual(english[0], "Subscription usage (Claude from the latest observation, Codex and Antigravity live):")
        self.assertTrue(english[2].startswith("This Bot runs without `WAND_SUBSCRIPTION_API`, so it cannot read Claude's usage "
                                              "in the middle of a task: "), english[2])
        self.assertRegex(next(line for line in english if line.startswith("- Claude 5-hour window")),
                         r"^- Claude 5-hour window: 12% used, resets in 1 h 5\d min \(read 3 h ago, not now\)$")
        self.deliver("/usage")
        usage = self.sends()[-1]
        self.assertTrue(usage.startswith("订阅额度（Claude 沿用最近观测，Codex 和 Antigravity 实时）：\n\n- Claude 5 小时窗口：已用 12%，1 小时 5"), usage)
        self.assertNotIn("读数", usage)
        self.assertNotIn("WAND_SUBSCRIPTION_API", usage)
        self.assertEqual((calls, probes), ([], []))

    def test_a_task_never_starts_the_paid_probe_and_usage_keeps_its_rule(self) -> None:
        import urllib.error
        from coding_wand import usage_api
        self.settings.claude_home.mkdir(parents=True, exist_ok=True)
        (self.settings.claude_home / ".credentials.json").write_text('{"claudeAiOauth": {"accessToken": "sk-ant-oat01-login"}}')
        asked: list[str] = []

        def refused(token: str, **_kw: Any) -> dict:
            asked.append(token)
            raise urllib.error.HTTPError(usage_api.USAGE_URL, 403, "scope", {}, None)

        original = usage_api.fetch_windows
        usage_api.fetch_windows = refused
        self.addCleanup(setattr, usage_api, "fetch_windows", original)
        probes: list[dict] = []
        self.runner.probe_usage = lambda **kw: probes.append(kw) or (
            "claude-haiku-4-5", {"five_hour": {"utilization": 0.5, "resetsAt": int(time.time()) + 7200}})
        self.addCleanup(delattr, self.runner, "probe_usage")
        self.claude_reading(0.12, hours_ago=3)

        answer = self.handler.usage_now()
        self.assertEqual(asked, ["sk-ant-oat01-login"])
        self.assertEqual(probes, [])
        lines = answer.split("\n")
        self.assertNotIn("刚刚探测", lines[0])
        self.assertIn("- Claude 5 小时窗口：已用 12%", answer)
        self.assertIn("（3 小时前的读数，不是现在的）", next(line for line in lines if line.startswith("- Claude 5 小时窗口")))
        self.assertNotIn("WAND_SUBSCRIPTION_API", answer)
        self.deliver("/usage")
        self.assertEqual(len(probes), 1)
        self.assertTrue(self.sends()[-1].startswith("订阅额度（刚刚探测）：\n\n- Claude 5 小时窗口：已用 50%"), self.sends()[-1])
        self.deliver("/usage")
        self.handler._usage_now_last = None
        answer = self.handler.usage_now()
        self.assertEqual(len(probes), 1)
        claude = next(line for line in answer.split("\n") if line.startswith("- Claude 5 小时窗口"))
        self.assertIn("已用 50%", claude)
        self.assertNotIn("读数", claude)

    def test_a_figure_whose_reading_has_no_time_is_not_passed_off_as_just_read(self) -> None:
        row = {"name": "five_hour", "utilization": 0.1, "resets_at": None, "model": None, "account": "a"}
        with i18n.use("zh"):
            aged = format_usage([row], source="x", active="a", known=["a"], now=1788960000, aged=True)
            plain = format_usage([row], source="x", active="a", known=["a"], now=1788960000)
        self.assertIn("（时间未知的读数，不是现在的）", aged)
        self.assertNotIn("不是现在的", plain)

    def test_with_nothing_to_show_the_usage_answer_says_why_and_names_only_the_backends_that_are_here(self) -> None:
        self.executor.settings = replace(self.executor.settings, subscription_api=False)
        saved = dict(self.executor.runners)
        self.addCleanup(self.executor.runners.update, saved)
        for backend in ("codex", "antigravity"):
            self.executor.runners.pop(backend, None)
        fresh = self.handler.usage_now()
        self.assertTrue(fresh.startswith("暂时查不到额度：\n这台 Bot 没有开 `WAND_SUBSCRIPTION_API`"), fresh)
        self.assertEqual(self.handler._usage_text(), "暂时查不到额度：\n还没有任何读数：这台 Bot 上还没有回合报过额度。")
        with i18n.use("en"):
            self.assertEqual(self.handler._usage_text(),
                             "Usage is unavailable right now:\nNo reading yet: no turn on this Bot has reported its usage so far.")
        self.claude_reading(0.12, hours_ago=3)
        first = self.handler._usage_text().split("\n")[0]
        self.assertEqual(first, "订阅额度（Claude 沿用最近观测）：")
        with i18n.use("en"):
            self.assertEqual(self.handler._usage_text().split("\n")[0], "Subscription usage (Claude from the latest observation):")
        self.executor.runners["codex"] = saved["codex"]
        self.assertEqual(self.handler._usage_text().split("\n")[0], "订阅额度（Claude 沿用最近观测，Codex 实时）：")
        with i18n.use("en"):
            self.assertEqual(self.handler._usage_text().split("\n")[0],
                             "Subscription usage (Claude from the latest observation, Codex live):")

    def test_usage_questions_share_a_read_each_told_in_its_sessions_language(self) -> None:
        from coding_wand.accounts import LOGIN
        spool = self.usage_spool_of_a_session_just_run()
        self.deliver("/new claude proj", topic="Task two")
        self.deliver("/language en", topic="Task two")
        self.deliver("hello", topic="Task two")
        self.run_until_idle()
        other = self.state.resolve_session(stream_id=STREAM, topic="Task two")
        calls: list[str] = []
        self.login_answers_usage(calls)

        chinese = self.usage_question(spool, "q1")
        english = self.usage_question(spool.parent / str(other["id"]), "q1")
        assert chinese is not None and english is not None
        self.assertEqual(len(calls), 1)
        self.assertTrue(chinese.startswith("订阅额度（刚刚探测）：\n\n- Claude 5 小时窗口：已用 41%"), chinese)
        self.assertTrue(english.startswith("Subscription usage (just probed):\n\n- Claude 5-hour window: 41% used"), english)
        self.assertNotIn("订阅额度", english)
        self.assertEqual(self.usage_question(spool, "q2"), chinese)
        self.assertEqual(len(calls), 1)
        accounts = self.settings.claude_accounts_dir
        accounts.mkdir(parents=True, exist_ok=True)
        (accounts / "b.token").write_text("sk-ant-oat01-b\n")
        os.chmod(accounts / "b.token", 0o600)
        set_active_account(self.settings.state_dir, "b")
        self.addCleanup(set_active_account, self.settings.state_dir, LOGIN)
        switched = self.usage_question(spool, "q3")
        assert switched is not None
        self.assertGreater(len(calls), 1)
        self.assertIn("**Claude 账号 `b`**（当前）", switched)
        from coding_wand import executor as executor_module
        saved, executor_module.SEND_GRACE_SECONDS = executor_module.SEND_GRACE_SECONDS, 0.0
        try:
            time.sleep(0.05)
            self.assertEqual(self.usage_question(spool.parent / str(other["id"]), "idle"),
                             "`agent-usage` works only while a task of this session is running.")
        finally:
            executor_module.SEND_GRACE_SECONDS = saved

    def test_what_went_wrong_in_a_shared_read_is_told_in_each_askers_language(self) -> None:
        def unreachable(**_kw: Any) -> None:
            raise RuntimeError("no network")

        self.antigravity_runner.probe_usage = unreachable
        self.addCleanup(delattr, self.antigravity_runner, "probe_usage")
        reads: list[int] = []
        codex = self.codex_runner.probe_usage
        self.codex_runner.probe_usage = lambda **kw: reads.append(1) or codex(**kw)
        self.addCleanup(delattr, self.codex_runner, "probe_usage")
        with self.assertLogs("coding_wand.executor", level="WARNING"):
            chinese = self.handler.usage_now()
        with i18n.use("en"):
            english = self.handler.usage_now()
        self.assertEqual(len(reads), 1)
        self.assertEqual(chinese.split("\n")[0], "订阅额度（部分刚刚探测，Antigravity 未登录或不可用：no network）：")
        self.assertEqual(english.split("\n")[0],
                         "Subscription usage (partly just probed, Antigravity is not signed in or unavailable: no network):")

    def test_two_usage_questions_at_once_share_one_read(self) -> None:
        reading, release, reads = threading.Event(), threading.Event(), []

        def slow(**_kw: Any) -> tuple[None, dict]:
            reads.append(1)
            reading.set()
            release.wait(30)
            return None, {"codex_5h": {"utilization": 0.2, "resetsAt": None}}

        self.codex_runner.probe_usage = slow
        self.addCleanup(delattr, self.codex_runner, "probe_usage")
        self.addCleanup(release.set)
        answers: list[str] = []
        askers = [threading.Thread(target=lambda: answers.append(self.handler.usage_now()), daemon=True) for _ in range(2)]
        askers[0].start()
        self.assertTrue(reading.wait(30))
        askers[1].start()
        askers[1].join(0.5)
        self.assertEqual(len(reads), 1, "the second asker started a read of its own")
        release.set()
        for asker in askers:
            asker.join(30)
            self.assertFalse(asker.is_alive())
        self.assertEqual(len(reads), 1)
        self.assertEqual(len(answers), 2)
        self.assertEqual(answers[0], answers[1])
        self.assertIn("- Codex 5 小时窗口：已用 20%", answers[0])

    def test_usage_questions_are_answered_off_the_loop_a_few_at_once_and_a_bad_one_stops_nothing(self) -> None:
        import sqlite3
        from unittest import mock
        from coding_wand import usage_spool
        spool = self.usage_spool_of_a_session_just_run()
        reading, release, reads = threading.Event(), threading.Event(), []

        def slow() -> str:
            reads.append(1)
            reading.set()
            release.wait(30)
            return "读到了"

        self.executor.usage_answer = slow
        self.addCleanup(release.set)
        names = ["a-bad"] + [f"q{number}" for number in range(6)]
        for name in names:
            (spool / f"{name}{usage_spool.ASK}").write_text("{}")
        known, looked = self.state.get_session, []

        def stumble(session_id: str) -> Any:
            looked.append(session_id)
            if len(looked) == 1:
                raise sqlite3.OperationalError("database is locked")
            return known(session_id)

        cycle: list[int] = []
        with mock.patch.object(self.state, "get_session", side_effect=stumble), \
                self.assertLogs("coding_wand.executor", level="ERROR") as logged:
            step = threading.Thread(target=lambda: cycle.append(self.executor.answer_usage_asks()), daemon=True)
            step.start()
            step.join(20)
        self.assertEqual(cycle, [self.executor.USAGE_ANSWERS_AT_ONCE], "the loop's step waited for the read, or stopped at the bad question")
        self.assertEqual(self.executor.USAGE_ANSWERS_AT_ONCE, 4)
        self.assertIn("agent-usage question", logged.output[0])
        self.assertIn("a-bad", logged.output[0])
        self.assertTrue(reading.wait(30))
        left = sorted(path.name for path in spool.iterdir() if "usage" in path.suffix)
        self.assertEqual(left, [f"q{n}{usage_spool.TAKEN}" for n in range(4)] + [f"q{n}{usage_spool.ASK}" for n in (4, 5)])
        self.assertEqual(self.executor.answer_usage_asks(), 0)
        release.set()
        started, deadline = 0, time.monotonic() + 30
        while started < 2 and time.monotonic() < deadline:
            started += self.executor.answer_usage_asks()
            time.sleep(0.02)
        self.assertEqual(started, 2)
        answers = [spool / f"q{n}{usage_spool.ANSWER}" for n in range(6)]
        while not all(path.exists() for path in answers) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual([path.read_text(encoding="utf-8") for path in answers if path.exists()], ["读到了"] * 6)
        self.assertEqual(len(reads), 6)

    def test_no_usage_is_read_for_an_asker_that_has_left_and_what_it_left_is_swept(self) -> None:
        from coding_wand import usage_spool
        spool = self.usage_spool_of_a_session_just_run()
        reads: list[int] = []
        self.executor.usage_answer = lambda: str(reads.append(1) or "读到了")
        (spool / f"gone{usage_spool.ASK}").write_text("{}")
        taken = usage_spool.take(spool / f"gone{usage_spool.ASK}")
        assert taken is not None
        taken.unlink()
        self.executor._answer_usage(taken, self.session())
        self.assertEqual(reads, [])
        self.assertEqual([path.name for path in spool.iterdir()], [])
        long_ago = time.time() - usage_spool.STALE_SECONDS - 5
        for suffix in (usage_spool.ASK, usage_spool.ANSWER):
            (spool / f"killed{suffix}").write_text("{}")
            os.utime(spool / f"killed{suffix}", (long_ago, long_ago))
        self.assertEqual(self.executor.answer_usage_asks(), 0)
        self.assertEqual(reads, [])
        self.assertEqual([path.name for path in spool.iterdir()], [])
        self.assertEqual(self.usage_question(spool, "waiting"), "读到了")

    def test_a_keepalive_tick_or_a_compaction_is_not_a_task_that_may_ask_for_the_usage(self) -> None:
        from coding_wand import executor as executor_module
        refusal = "`agent-usage` 只在这个会话的任务进行中能用。"
        root = self.offer_usage()
        session_id = self.arm_keepalive(FAKE_CLAUDE_CACHE_TTL="1h", FAKE_CLAUDE_TICK_SECONDS="3")
        spool = root / str(session_id)
        reads: list[int] = []
        self.executor.usage_answer = lambda: str(reads.append(1) or "读到了")
        self.addCleanup(setattr, executor_module, "SEND_GRACE_SECONDS", executor_module.SEND_GRACE_SECONDS)
        executor_module.SEND_GRACE_SECONDS = 0.0
        self.executor._keepalive_checked = 0.0
        self.executor.keepalive_due()
        self.executor.run_once()
        self.addCleanup(self.executor.wait_idle, 20)
        (tick,) = self.ticks_of(session_id)
        self.wait_active(tick["id"])
        self.assertEqual(self.usage_question(spool, "during-a-tick"), refusal)
        self.assertEqual(self.state.get_turn(tick["id"])["status"], "running", "the tick ended before the question")
        self.assertTrue(self.executor._turn_live(self.session()))
        self.run_until_idle()
        executor_module.SEND_GRACE_SECONDS = 60.0
        for kind, expected in (("tick", refusal), ("compact", refusal), ("review", "读到了"), ("task", "读到了")):
            with self.state.connect() as connection:
                connection.execute("UPDATE turns SET kind = ? WHERE session_id = ?", (kind, session_id))
            self.assertEqual(self.usage_question(spool, f"after-a-{kind}"), expected, kind)
        self.assertEqual(reads, [1, 1])

    def test_a_cli_runs_agent_usage_in_its_turn_and_the_bot_answers_while_the_turn_runs(self) -> None:
        self.offer_usage()
        self.executor.usage_answer = lambda: "订阅额度（刚刚探测）：\n\n- Claude 5 小时窗口：已用 41%，重置时间未知"
        self.deliver("/new claude proj")
        (queued,) = self.deliver("please agent-usage it")
        self.executor.run_once()
        states: list[str] = []
        deadline = time.monotonic() + 60
        while not self.executor.wait_idle(0.05) and time.monotonic() < deadline:
            if self.executor.answer_usage_asks():
                states.append(self.state.get_turn(queued.turn["id"])["status"])
        self.executor.run_once()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "done", turn)
        self.assertEqual(states, ["running"], "the question was not taken while its turn ran")
        log_text = Path(turn["raw_log_path"]).read_text(encoding="utf-8")
        self.assertIn("订阅额度（刚刚探测）：\\n\\n- Claude 5 小时窗口：已用 41%，重置时间未知", log_text)
        self.assertFalse([s for s in self.sends() if "已用 41%" in s])
        self.assertEqual([path.name for path in (self.executor.send_root / str(self.session()["id"])).iterdir()
                          if "usage" in path.suffix], [])

    def test_a_usage_answer_that_cannot_be_written_takes_its_claimed_question_along(self) -> None:
        from coding_wand import usage_spool
        spool = self.usage_spool_of_a_session_just_run()
        self.executor.usage_answer = lambda: "读到了"
        (spool / f"q{usage_spool.ANSWER}").mkdir()
        with self.assertLogs("coding_wand.executor", level="ERROR") as logged:
            (spool / f"q{usage_spool.ASK}").write_text("{}")
            self.assertEqual(self.executor.answer_usage_asks(), 1)
            taken, deadline = spool / f"q{usage_spool.TAKEN}", time.monotonic() + 30
            while taken.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
        self.assertIn("was not answered", logged.output[0])
        self.assertEqual([path.name for path in spool.iterdir()], [f"q{usage_spool.ANSWER}"])

    def test_the_loop_takes_usage_questions(self) -> None:
        from unittest import mock

        def stop_here() -> int:
            self.executor._stop.set()
            self.executor._wake.set()
            raise RuntimeError("enough")
        self.addCleanup(self.executor._stop.clear)
        with mock.patch.object(self.executor, "answer_usage_asks", side_effect=stop_here) as step, \
                mock.patch.object(self.executor, "run_once", side_effect=stop_here), \
                self.assertLogs("coding_wand.executor", level="ERROR"):
            self.executor._loop()
        step.assert_called_once_with()

    def test_the_note_offers_agent_usage_beside_agent_send_and_only_there(self) -> None:
        for language in ("zh", "en"):
            self.assertNotIn("agent-usage", delivery_note(language))
            offered = delivery_note(language, send=True)
            self.assertIn("`agent-usage`", offered)
            self.assertLess(offered.index("agent-send"), offered.index("agent-usage"))
            self.assertNotIn("agent-usage", followup_note(language, send=True))

    def test_the_notes_send_the_longer_reply_through_agent_say_where_it_is_offered(self) -> None:
        from coding_wand.claude_runner import answer_how, wait_woken
        for language, bound, why, mark in (("zh", "不超过 40 个字", "工具调用前的长正文可能显示不出来", "「答：」"),
                                           ("en", "at most 20 words", "long text before a tool call may not be shown", '"Answer:"')):
            for note in (delivery_note(language, send=True), followup_note(language, send=True), wait_woken(language, True)):
                for part in ("`agent-say ", "`agent-say <<'EOF'`", bound, "❓", mark):
                    self.assertIn(part, note, (language, part))
            self.assertIn(why, delivery_note(language, send=True))
            for note in (followup_note(language, send=True), wait_woken(language, True)):
                self.assertIn(answer_how(language, True), note)
            for note in (delivery_note(language), followup_note(language), unanswered_note(language), wait_woken(language)):
                self.assertNotIn("agent-say", note, language)
                self.assertIn(answer_how(language), note)
            self.assertIn(bound, answer_how(language))
            self.assertIn(mark, answer_how(language))
            reminder = unanswered_note(language, send=True)
            self.assertIn("`agent-say '", reminder)
            self.assertNotIn(bound, reminder)
            self.assertIn("没有显示出来" if language == "zh" else "was not shown", reminder)
            self.assertEqual(typed_text("A" + followup_note(language, send=True, moves=True) + "\n" + reminder), "A")
            self.assertEqual(typed_text(reminder), "")
            self.assertEqual(typed_text("修 bug" + delivery_note(language, send=True)), "修 bug")

    def test_files_lists_thirty_and_the_same_command_again_goes_on(self) -> None:
        self.handler.inline = True
        page = [{"id": 900 - i, "timestamp": 1_761_280_000 - i,
                 "content": f"[report{i}.pdf](/user_uploads/2/aa/report{i}.pdf) [图表{i}.png](/user_uploads/2/bb/c{i}.png)"}
                for i in range(20)]
        page.reverse()
        for _ in range(4):
            self.api.queue("get_messages", {"result": "success", "msg": "", "messages": page, "found_oldest": True})
        self.deliver("/files")
        request = next(r for name, r in reversed(self.api.calls) if name == "get_messages")
        self.assertIn({"operator": "has", "operand": "attachment"}, request["narrow"])
        self.assertIn({"operator": "sender", "operand": 9}, request["narrow"])
        self.assertIn({"operator": "topic", "operand": "Task one"}, request["narrow"])
        first = self.sends()[-1]
        self.assertIn("（第 1–30 个，共 40 个，新的在前；再发一次同样的命令看后 10 个）", first)
        self.assertIn("1. [report0.pdf](/user_uploads/2/aa/report0%2Epdf)", first)
        self.deliver("/files")
        self.assertIn("（第 31–40 个，共 40 个，新的在前；已到最早的一个）", self.sends()[-1])
        self.deliver("/files")
        self.assertIn("（第 1–30 个，", self.sends()[-1])
        self.deliver("/files 图表")
        self.assertIn("名字含「图表」的文件**（第 1–20 个，共 20 个", self.sends()[-1])

    def test_anything_else_said_in_the_topic_starts_files_over(self) -> None:
        self.handler.inline = True
        self.deliver("/new claude proj")
        page = [{"id": 900 - i, "timestamp": 0, "content": f"[f{i}.txt](/user_uploads/2/aa/f{i}.txt)"} for i in range(45)]
        page.reverse()
        for _ in range(2):
            self.api.queue("get_messages", {"result": "success", "msg": "", "messages": page, "found_oldest": True})
        self.deliver("/files")
        self.deliver("/status")
        self.deliver("/files")
        self.assertIn("（第 1–30 个，共 45 个", self.sends()[-1])

    def test_a_codex_reply_it_went_on_from_is_progress(self) -> None:
        self.deliver("/new codex proj")
        self.deliver("reply then work")
        self.run_until_idle()
        progress = next(c["content"] for c in reversed(self.api.calls_to("update_message")) if "本轮进度" in c["content"])
        self.assertIn("**2. 进度**\n刚才在跑测试，跑到一半了。", progress)
        self.assertFalse(any("待你处理 · " in c["content"] for c in self.api.calls_to("send_message")))

    def test_a_codex_turn_at_its_total_limit_says_so(self) -> None:
        self.codex_runner.total_timeout = 1.5
        self.deliver("/new codex proj")
        (queued,) = self.deliver("sleep 4")
        self.executor.run_once()
        self.assertTrue(self.executor.wait_idle(20))
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "failed")
        self.assertTrue(turn["error"].startswith("这一轮跑满了单轮"), turn["error"])
        self.executor.run_once()
        failure = next(m for m in reversed(self.sends()) if m.startswith("❌"))
        self.assertTrue(failure.startswith("❌ 任务失败：这一轮跑满了单轮"), failure[:80])
        from coding_wand.claude_runner import TurnResult
        render = lambda error: self.executor._final_content(
            TurnResult(status="failed", final_text=None, error=error, cli_session_id=None, actual_model=None, raw_log_path=""),
            1.0, cwd="/tmp")
        self.assertEqual(render("原因一句。\n\n日志一行\n日志两行"), "❌ 任务失败：原因一句。\n```\n日志一行\n日志两行\n```")
        self.assertEqual(render("Traceback\n  line\nKeyError: x"), "❌ 任务失败：\n```\nTraceback\n  line\nKeyError: x\n```")
        self.assertEqual(render("RuntimeError: boom"), "❌ 任务失败：RuntimeError: boom")
        self.assertEqual(self.executor._final_content(
            TurnResult(status="failed", final_text=None, error="RuntimeError: boom", cli_session_id=None,
                       actual_model="opus-5", raw_log_path=""), 1.0, cwd="/tmp", ref="a41c"),
            "❌ 任务失败：RuntimeError: boom\n\n---\n\n*模型 opus-5 · 回合 a41c*")

    def test_a_message_after_a_codex_question_keeps_its_numbered_options(self) -> None:
        self.deliver("/new codex proj")
        (queued,) = self.deliver("askme tellme then sleep 4")
        self.executor.run_once()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not any("待你处理 · Codex" in s for s in self.sends()):
            time.sleep(0.05)
        time.sleep(0.5)
        self.deliver("2")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        self.assertIn("补充：2 (详细)", self.state.get_turn(queued.turn["id"])["final_text"])

    def test_what_codex_tells_the_user_mid_turn_is_progress_and_its_question_gets_the_card(self) -> None:
        self.deliver("/new codex proj")
        self.deliver("tellme then sleep 1")
        self.run_until_idle()
        sent = [c["content"] for c in self.api.calls_to("send_message")]
        self.assertFalse(any("待你处理 · " in c or "**Codex 在任务中途" in c for c in sent))
        progress = "\n".join(c["content"] for c in self.api.calls_to("update_message"))
        self.assertIn("**2. 进度**\n正在跑全量测试，大约还要 3 分钟。", progress)
        self.deliver("tellmarked then sleep 1")
        self.run_until_idle()
        sent = [c["content"] for c in self.api.calls_to("send_message")]
        (card,) = [c for c in sent if "待你处理 · Codex" in c]
        self.assertIn("**1.** ❓ 要不要先提交？", card)
        self.assertIn("```spoiler 背景\n测试跑到一半。\n```", card)

    def test_pictures_reach_codex_as_pictures_with_the_task_and_with_a_follow_up(self) -> None:
        self.deliver("/new codex proj")
        self.uploads["/user_uploads/2/ab/x/shot.png"] = b"\x89PNG fake"
        self.uploads["/user_uploads/2/ab/x/note.txt"] = b"text"
        self.deliver("[shot.png](/user_uploads/2/ab/x/shot.png) [note.txt](/user_uploads/2/ab/x/note.txt)")
        (queued,) = self.deliver("看看这张图 sleep 3")
        self.executor.run_once()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not self.codex_runner.turn_started(queued.turn["id"]):
            time.sleep(0.05)
        self.uploads["/user_uploads/2/ab/x/two.jpg"] = b"\xff\xd8 fake"
        self.deliver("[two.jpg](/user_uploads/2/ab/x/two.jpg)")
        self.deliver("还有这张")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        final = self.state.get_turn(queued.turn["id"])["final_text"]
        self.assertIn("[看图 shot.png]", final)
        self.assertNotIn("[看图 note.txt]", final)
        self.assertIn("note.txt", final)
        self.assertIn("还有这张", final)
        self.assertIn("[看图 two.jpg]", final)

    def test_autocompact_is_the_sessions_own_and_rides_on_each_turn_but_not_on_ticks(self) -> None:
        for backend, topic in (("claude", "Task one"), ("codex", "Task two")):
            self.deliver(f"/new {backend} proj", topic=topic)
            (shown,) = self.deliver("/autocompact", topic=topic)
            self.assertIn("自动压缩：用后端默认。", shown.content)
            from coding_wand.ingress import parse_tokens
            self.assertEqual([parse_tokens(t) for t in ("10.04万", "0.4M", "400", "1M")], [100_400, 400_000, 400_000, 1_000_000])
            (bad,) = self.deliver("/autocompact 5万", topic=topic)
            self.assertIn("不在 10 万～100 万之间", bad.content)
            (done,) = self.deliver("/autocompact 40万", topic=topic)
            self.assertEqual(done.content, "好的，本会话从下一轮起，上下文到约 40 万 tokens 就自动压缩。")
            (queued,) = self.deliver("干活", topic=topic)
            self.run_until_idle()
            launched = 433_000 if backend == "claude" else 400_000
            self.assertIn(f"[autocompact {launched}]", self.state.get_turn(queued.turn["id"])["final_text"])
            (status,) = self.deliver("/status", topic=topic)
            line = "167,000" if backend == "claude" else "244,800"
            self.assertIn(f"自动压缩：在 {line} tokens（后端默认；`/autocompact` 设的 40 万 超过了它）", status.content)
            self.deliver("/autocompact auto", topic=topic)
            (queued,) = self.deliver("再干", topic=topic)
            self.run_until_idle()
            self.assertNotIn("[autocompact", self.state.get_turn(queued.turn["id"])["final_text"])
        self.deliver("/autocompact 100k")
        self.state.update_session(self.session()["id"], context_used=150_000)
        (over,) = self.deliver("/autocompact 1M")
        self.assertNotIn("先压缩一次", over.content)
        (under,) = self.deliver("/autocompact 100000")
        self.assertIn("现在已经有约 15 万，所以下一轮开始时会先压缩一次", under.content)
        tick, _ = self.state.enqueue_turn(session_id=self.session()["id"], source_message_id=-77,
                                          prompt="保温 tick：只回复「在」", kind="tick")
        self.run_until_idle()
        ticked = self.state.get_turn(tick["id"])["final_text"] or ""
        self.assertTrue(ticked.startswith("完成：保温 tick"), ticked)
        self.assertNotIn("[autocompact", ticked)

    def wait_for_send(self, needle: str, timeout: float = 20) -> str:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            found = [text for text in self.sends() if needle in text]
            if found:
                return found[-1]
            time.sleep(0.05)
        self.fail(f"no message with {needle!r}: {self.sends()[-3:]}")

    def test_btw_answers_on_the_side_and_leaves_the_session_alone(self) -> None:
        self.deliver("/new claude proj")
        (usage,) = self.deliver("/btw")
        self.assertIn("用法：`/btw <问题>`", usage.content)
        (early,) = self.deliver("/btw 现在做到哪了")
        self.assertIn("还没跑过任务", early.content)
        self.deliver("第一轮")
        self.run_until_idle()
        native = self.session()["cli_session_id"]
        transcript = lambda: self.runner.transcript_path(native).read_text(encoding="utf-8")
        before = transcript()
        (asked,) = self.deliver("/btw 刚才那个参数是什么意思")
        self.assertEqual(type(asked).__name__, "SideQuestion")
        answer = self.wait_for_send("💭 **旁问「刚才那个参数是什么意思」**")
        self.assertIn("旁答：刚才那个参数是什么意思（模型 claude-opus-5）", answer)
        self.assertIn("问答不进会话记录，Claude Code 之后不会记得。花费约 $0.0020。", answer)
        self.assertNotIn("刚才那个参数", transcript()[len(before):])
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and self.api.reactions()[-1] != f"+check:{asked.message_id}":
            time.sleep(0.05)
        self.assertEqual(self.api.reactions()[-1], f"+check:{asked.message_id}")
        (queued,) = self.deliver("sleep 1.5")
        self.executor.run_once()
        self.wait_active(queued.turn["id"])
        (during,) = self.deliver("/btw 进度如何")
        self.assertEqual(during.turn["id"], queued.turn["id"])
        self.wait_for_send("💭 **旁问「进度如何」**")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "done")
        self.assertEqual(self.state.get_turn(queued.turn["id"])["final_text"], "完成：sleep 1.5" + DELIVERY_NOTE)

    def test_btw_on_codex_asks_a_throwaway_fork(self) -> None:
        self.deliver("/new codex proj")
        self.deliver("第一轮")
        self.run_until_idle()
        session = self.session()
        before = self.codex_runner.transcript_path(session["cli_session_id"]).read_text(encoding="utf-8")
        self.deliver("/btw 用的哪个库")
        answer = self.wait_for_send("💭 **旁问「用的哪个库」**")
        self.assertIn("完成：（旁问：这是一次性副本", answer)
        self.assertIn("用的哪个库", answer)
        self.assertNotIn("花费约", answer)
        self.assertEqual(self.codex_runner.transcript_path(session["cli_session_id"]).read_text(encoding="utf-8"), before)
        self.assertEqual(self.session()["cli_session_id"], session["cli_session_id"])
        rollouts = list((Path(self.temporary.name) / "codex" / "sessions").rglob("*.jsonl"))
        self.assertEqual(len(rollouts), 1)

    def test_btw_prefix_is_in_the_sessions_language(self) -> None:
        from coding_wand.codex_runner import SIDE_PROMPT_EN
        self.deliver("/new codex proj")
        self.deliver("/language en")
        self.deliver("first turn")
        self.run_until_idle()
        self.deliver("/btw which library")
        answer = self.wait_for_send("💭 **Side question")
        self.assertIn("完成：" + SIDE_PROMPT_EN.strip(), answer)
        self.assertNotIn("旁问：这是一次性副本", answer)

    def test_permission_manual_asks_in_the_topic_and_the_reply_answers(self) -> None:
        self.deliver("/new claude proj")
        (shown,) = self.deliver("/permission")
        self.assertIn("本会话权限：auto（分类器代答，不询问）。", shown.content)
        (done,) = self.deliver("/permission 手动")
        self.assertIn("好的，本会话从下一轮起用 manual", done.content)
        self.assertEqual(self.session()["permission_mode"], "manual")
        (queued,) = self.deliver("ASKPERM:make ASKPERM:rm")
        self.executor.run_once()
        first = self.wait_for_send("🔐 **Claude Code 请求权限：Bash** · 跑 make")
        self.assertIn("```text\nmake\n```", first)
        self.assertIn("回复 `允许`、`永久允许`（本项目以后不再问 `Bash(make)`）或 `拒绝`", first)
        (answer,) = self.deliver("允许")
        self.assertEqual(type(answer).__name__, "TurnInput")
        self.wait_for_send("已允许：Bash `make`。")
        self.wait_for_send("🔐 **Claude Code 请求权限：Bash** · 跑 rm")
        self.deliver("拒绝，先备份")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        self.assertIn("已拒绝：Bash `rm`。", self.sends())
        final = self.state.get_turn(queued.turn["id"])["final_text"]
        self.assertIn("[ran make]", final)
        self.assertIn("[refused rm: The user declined this action and said: 先备份]", final)
        args = json.loads(Path(self.state.get_turn(queued.turn["id"])["raw_log_path"]).read_text(encoding="utf-8").splitlines()[0])["argv"]
        self.assertEqual(args[args.index("--permission-mode") + 1], "manual")
        self.assertNotIn("Bash", args[args.index("--allowedTools") + 1:args.index("--allowedTools") + 8])
        self.deliver("/permission auto")
        (queued,) = self.deliver("ASKPERM:ls")
        self.run_until_idle()
        self.assertIn("[denied without asking: ls]", self.state.get_turn(queued.turn["id"])["final_text"])
        (codex,) = self.deliver("/new codex proj", topic="Task two")
        (refused,) = self.deliver("/permission manual", topic="Task two")
        self.assertIn("Codex 会话不分模式", refused.content)

    def console_ask_card(self, items: int, agent: str = "Claude Code") -> str:
        return self.wait_for_send(f"**\u2753 待你处理 · {agent}**（{items} 件）")

    def test_on_the_console_a_permission_question_is_an_item_of_the_card_and_its_number_answers_it(self) -> None:
        self.executor.settings = replace(self.executor.settings, console_link=True)
        self.deliver("/new claude proj")
        self.deliver("/permission manual")
        (queued,) = self.deliver("ASKPERM:make ASKPERM:rm")
        self.executor.run_once()
        card = self.console_ask_card(1)
        self.assertRegex(card, r"\*\*1\.\*\* \u2753 🔐 \*\*Claude Code 请求权限：Bash\*\* · 跑 make `#[0-9a-f]{8}`\n```text\nmake\n```\n")
        self.assertIn("\n- 允许\n- 永久允许\n- 拒绝", card)
        self.assertNotIn("🔐 **Claude Code 请求权限：Bash** · 跑 make\n", "\n".join(self.sends()))
        (answer,) = self.deliver("1. 允许")
        self.assertEqual(type(answer).__name__, "TurnInput")
        self.wait_for_send("已允许：Bash `make`。")
        card = self.console_ask_card(2)
        self.assertRegex(card, r"\*\*2\.\*\* \u2753 🔐 \*\*Claude Code 请求权限：Bash\*\* · 跑 rm `#[0-9a-f]{8}`")
        self.deliver("1. 允许")
        self.wait_for_send("这个权限请求已经结束了（超时，或任务已停）。\n还有 1 个权限请求在等。")
        self.assertNotIn("已允许：Bash `rm`。", self.sends())
        self.deliver("2. 拒绝")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        self.assertIn("已拒绝：Bash `rm`。", self.sends())
        final = self.state.get_turn(queued.turn["id"])["final_text"]
        self.assertIn("[ran make]", final)
        self.assertIn("[refused rm:", final)
        self.assertNotIn("本轮中途问过你的事", "\n".join(self.sends()))

    def test_on_the_console_the_typed_words_answer_as_ever_and_a_models_own_choice_answers_nothing(self) -> None:
        self.executor.settings = replace(self.executor.settings, console_link=True)
        self.deliver("/new claude proj")
        self.deliver("/permission manual")
        (queued,) = self.deliver("OWNCHOICE ASKPERM:make")
        self.executor.run_once()
        card = self.console_ask_card(2)
        self.assertIn("**1.** \u2753 可以继续吗？", card)
        self.assertRegex(card, r"\*\*2\.\*\* \u2753 🔐 \*\*Claude Code 请求权限：Bash\*\* · 跑 make")
        (pressed,) = self.deliver("1. 允许")
        self.assertEqual(type(pressed).__name__, "TurnInput")
        time.sleep(1.0)
        self.assertNotIn("已允许：Bash `make`。", self.sends())
        self.assertEqual(len(self.runner.pending_permissions(queued.turn["id"])), 1)
        self.deliver("允许")
        self.wait_for_send("已允许：Bash `make`。")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        self.assertIn("[ran make]", self.state.get_turn(queued.turn["id"])["final_text"])
        recap = next(s for s in reversed(self.sends()) if "本轮中途问过你的事" in s).partition("本轮中途问过你的事")[2]
        self.assertIn("\u2753 可以继续吗？", recap)
        self.assertNotIn("请求权限", recap)

    def test_on_the_console_the_choice_to_always_allow_keeps_the_rule(self) -> None:
        proj = self.settings.workspace_roots[0] / "proj"
        self.executor.settings = replace(self.executor.settings, console_link=True)
        self.deliver("/new claude proj")
        self.deliver("/permission manual")
        (queued,) = self.deliver("ASKPERM:make")
        self.executor.run_once()
        self.console_ask_card(1)
        self.deliver("1. 永久允许")
        self.wait_for_send("已允许并记住：Bash `make`。规则 `Bash(make)` 写进了本项目的 `.claude/settings.local.json`，这个目录下以后不再问。")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        self.assertIn("[ran make, remembered Bash(make)]", self.state.get_turn(queued.turn["id"])["final_text"])
        self.assertIn("Bash(make)", json.loads((proj / ".claude" / "settings.local.json").read_text())["permissions"]["allow"])

    def test_on_the_console_an_antigravity_permission_question_has_its_two_choices(self) -> None:
        self.executor.settings = replace(self.executor.settings, console_link=True)
        self.new_antigravity_session()
        self.deliver("/permission manual")
        (queued,) = self.deliver("tool hook")
        self.executor.run_once()
        card = self.console_ask_card(1, "Antigravity")
        self.assertRegex(card, r"\*\*1\.\*\* \u2753 🔐 \*\*Antigravity 请求权限：run_command\*\* · Run echo hi `#[0-9a-f]{8}`\n```text\necho hi\n```\n")
        self.assertIn("\n- 允许\n- 拒绝", card)
        self.assertNotIn("永久允许", card)
        self.assertEqual([s for s in self.sends() if s.startswith("🔐")], [])
        (answer,) = self.deliver("1. 拒绝，先别")
        self.assertEqual(type(answer).__name__, "TurnInput")
        self.wait_for_send("已拒绝：run_command `echo hi`。")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "done", turn["error"])
        self.assertIn("[tool denied: The user declined this action and said: 先别]", turn["final_text"])

    def test_off_the_console_the_permission_question_is_the_message_it_was(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("/permission manual")
        self.deliver("ASKPERM:make")
        self.executor.run_once()
        asked = self.wait_for_send("🔐 **Claude Code 请求权限：Bash** · 跑 make")
        self.assertNotIn("\n- 允许", asked)
        self.assertNotIn("待你处理", "\n".join(self.sends()))
        self.deliver("允许")
        self.wait_for_send("已允许：Bash `make`。")
        self.assertTrue(self.executor.wait_idle(20))

    def test_a_manual_session_is_not_asked_for_permission_to_be_answered(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("/permission manual")
        (queued,) = self.deliver("ASKPERM:{agent-say 好}")
        self.executor.run_once()
        self.assertIn("```text\nagent-say 好\n```", self.wait_for_send("🔐 **Claude Code 请求权限：Bash**"))
        self.deliver("拒绝")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        self.offer_commands()
        asked = len([s for s in self.sends() if "请求权限" in s])
        (queued,) = self.deliver("ASKPERM:{agent-say '答：在跑'} ASKPERM:{agent-usage} ASKPERM:{agent-send out/a.png --note 第一版} "
                                 "ASKPERM:{agent-say 好; make}")
        self.executor.run_once()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and len([s for s in self.sends() if "请求权限" in s]) == asked:
            time.sleep(0.05)
        self.assertIn("```text\nagent-say 好; make\n```", self.sends()[-1])
        self.deliver("拒绝")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        final = self.state.get_turn(queued.turn["id"])["final_text"]
        for command in ("agent-say '答：在跑'", "agent-usage", "agent-send out/a.png --note 第一版"):
            self.assertIn(f"[ran {command}]", final)
        self.assertIn("[refused agent-say 好; make: ", final)
        self.assertEqual(len([s for s in self.sends() if "请求权限" in s]), asked + 1)

    def test_permanent_allow_keeps_the_rule_in_the_project(self) -> None:
        proj = self.settings.workspace_roots[0] / "proj"
        self.deliver("/new claude proj")
        self.deliver("/permission manual")
        (queued,) = self.deliver("ASKPERM:make")
        self.executor.run_once()
        self.wait_for_send("🔐 **Claude Code 请求权限：Bash** · 跑 make")
        self.deliver("永久允许")
        self.wait_for_send("已允许并记住：Bash `make`。规则 `Bash(make)` 写进了本项目的 `.claude/settings.local.json`，这个目录下以后不再问。")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        self.assertIn("[ran make, remembered Bash(make)]", self.state.get_turn(queued.turn["id"])["final_text"])
        self.assertIn("Bash(make)", json.loads((proj / ".claude" / "settings.local.json").read_text())["permissions"]["allow"])
        (again,) = self.deliver("ASKPERM:make")
        self.run_until_idle()
        self.assertIn("[ran make (allowed by settings)]", self.state.get_turn(again.turn["id"])["final_text"])
        self.assertFalse(any("请求权限：Bash** · 跑 make" in s for s in self.sends()[-3:]))

    def test_restore_puts_files_back_and_leaves_the_conversation(self) -> None:
        from coding_wand.native_sync import chain_turns
        proj = self.settings.workspace_roots[0] / "proj"
        self.deliver("/new claude proj")
        self.deliver("一 WRITE:a.txt=v1")
        self.run_until_idle()
        self.deliver("二 WRITE:a.txt=v2 WRITE:out/b.txt=new")
        self.run_until_idle()
        (usage,) = self.deliver("/restore")
        self.assertIn("用法：`/restore -N [预览]`", usage.content)
        self.deliver("/restore -1 预览")
        preview = self.sends()[-1]
        self.assertIn("**文件恢复到这一轮开始前**（对话不变）\n**你**：二 WRITE:a.txt=v2 WRITE:out/b.txt=new", preview)
        self.assertIn("**文件会恢复**到那一轮开始前：2 个", preview)
        self.assertIn("只是预览", preview)
        self.assertEqual((proj / "a.txt").read_text(), "v2")
        self.deliver("/restore -1")
        done = self.sends()[-1]
        self.assertIn("**文件已恢复**到那一轮开始前：2 个", done)
        self.assertIn("恢复前的内容备份在 `", done)
        self.assertEqual(((proj / "a.txt").read_text(), (proj / "out" / "b.txt").exists()), ("v1", False))
        backup = Path(done.split("恢复前的内容备份在 `", 1)[1].split("`", 1)[0])
        self.assertEqual(((backup / "a.txt").read_text(), (backup / "out" / "b.txt").read_text()), ("v2", "new"))
        self.assertTrue(backup.is_relative_to(self.settings.state_dir))
        native = self.session()["cli_session_id"]
        self.assertEqual([t.user_text for t in chain_turns(self.runner.transcript_path(native))],
                         ["一 WRITE:a.txt=v1", "二 WRITE:a.txt=v2 WRITE:out/b.txt=new"])
        (codex,) = self.deliver("/new codex proj", topic="Task two")
        (refused,) = self.deliver("/restore -1", topic="Task two")
        self.assertIn("Codex 没有文件备份", refused.content)

    def test_a_permission_request_nobody_answers_is_denied_in_time(self) -> None:
        from coding_wand import claude_runner
        self.addCleanup(setattr, claude_runner, "PERMISSION_TIMEOUT_SECONDS", claude_runner.PERMISSION_TIMEOUT_SECONDS)
        claude_runner.PERMISSION_TIMEOUT_SECONDS = 0.5
        self.deliver("/new claude proj")
        self.deliver("/permission manual")
        (queued,) = self.deliver("ASKPERM:deploy")
        self.run_until_idle()
        self.assertTrue(any("⌛" in s and "Bash `deploy`" in s for s in self.sends()), self.sends()[-3:])
        self.assertIn("[refused deploy: The user did not answer", self.state.get_turn(queued.turn["id"])["final_text"])
        tick, _ = self.state.enqueue_turn(session_id=self.session()["id"], source_message_id=-78,
                                          prompt="保温 tick：ASKPERM:x", kind="tick")
        self.run_until_idle()
        self.assertIn("[refused x: Nobody can approve", self.state.get_turn(tick["id"])["final_text"])

    def test_a_permission_timeout_speaks_the_sessions_language_not_the_default(self) -> None:
        from coding_wand import claude_runner
        self.addCleanup(setattr, claude_runner, "PERMISSION_TIMEOUT_SECONDS", claude_runner.PERMISSION_TIMEOUT_SECONDS)
        claude_runner.PERMISSION_TIMEOUT_SECONDS = 0.5
        self.addCleanup(i18n.set_default, i18n.DEFAULT)
        i18n.set_default("en")
        self.deliver("/new claude proj")
        self.deliver("/language zh")
        self.deliver("/permission manual")
        self.deliver("ASKPERM:deploy")
        self.run_until_idle()
        notices = [s for s in self.sends() if s.startswith("⌛")]
        self.assertTrue(notices, self.sends()[-3:])
        self.assertIn("分钟没有回复", notices[-1])
        asked = [s for s in self.sends() if "deploy" in s and "🔐" in s]
        self.assertTrue(asked and "请求权限" in asked[-1], asked)

    def test_a_stray_ask_user_question_is_answered_with_the_sentence_not_shown_as_a_permission(self) -> None:
        from coding_wand.claude_runner import PLAIN_QUESTION
        self.deliver("/new claude proj")
        self.deliver("/permission manual")
        (queued,) = self.deliver("ASKQ")
        self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "done")
        self.assertIn("[ask deny: " + PLAIN_QUESTION["zh"] + "]", turn["final_text"])
        self.assertFalse(any("🔐" in s or "AskUserQuestion" in s for s in self.sends()), self.sends()[-3:])
        args = json.loads(Path(turn["raw_log_path"]).read_text(encoding="utf-8").splitlines()[0])["argv"]
        self.assertIn("AskUserQuestion", args[args.index("--disallowedTools") + 1:])
        self.deliver("/language en")
        (english,) = self.deliver("ASKQ")
        self.run_until_idle()
        self.assertIn("[ask deny: " + PLAIN_QUESTION["en"] + "]", self.state.get_turn(english.turn["id"])["final_text"])

    def test_a_permission_request_the_cli_withdraws_is_dropped(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("/permission manual")
        (queued,) = self.deliver("ASKPERM:withdrawn-x")
        self.run_until_idle()
        self.wait_for_send("Claude Code 撤回了这个权限请求（Bash `withdrawn-x`），不用再回复了。")
        self.assertIn("[withdrawn withdrawn-x]", self.state.get_turn(queued.turn["id"])["final_text"])
        self.assertEqual(self.runner.pending_permissions(queued.turn["id"]), [])
        (stopped,) = self.deliver("ASKPERM:deploy")
        self.executor.run_once()
        self.wait_for_send("🔐 **Claude Code 请求权限：Bash** · 跑 deploy")
        with self.assertLogs("coding_wand.claude_runner", "INFO") as logs:
            self.deliver("/stop")
            self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        self.assertEqual(self.state.get_turn(stopped.turn["id"])["status"], "interrupted")
        self.assertTrue(any("the CLI withdrew request" in line for line in logs.output), logs.output)
        self.assertFalse(any("撤回" in s and "deploy" in s for s in self.sends()), self.sends()[-3:])

    def test_usage_without_the_subscription_api_neither_calls_nor_probes(self) -> None:
        from coding_wand import usage_api

        self.executor.settings = replace(self.executor.settings, subscription_api=False)
        calls, probes = [], []
        original = usage_api.fetch_windows
        usage_api.fetch_windows = lambda token, **kw: calls.append(token) or {}
        self.addCleanup(setattr, usage_api, "fetch_windows", original)
        self.runner.probe_usage = lambda **kw: probes.append(kw) or (None, {})
        self.addCleanup(delattr, self.runner, "probe_usage")
        self.deliver("/new claude proj")
        self.deliver("/usage")
        self.assertEqual((calls, probes), ([], []))
        self.assertIn("暂无数据（这个账号还没跑过任务）", self.sends()[-1])
        self.assertIn("Codex 5 小时窗口", self.sends()[-1])
        self.assertIsNone(self.handler._official_catalog())

    def test_usage_names_the_day_each_claude_login_ends(self) -> None:
        import json as _json
        from datetime import datetime
        self.executor.settings = replace(self.executor.settings, subscription_api=False)
        self.runner.probe_usage = lambda **kw: (None, {})
        self.addCleanup(delattr, self.runner, "probe_usage")
        accounts = self.settings.claude_accounts_dir
        ends = time.time() + 20 * 86400
        for label, oauth in (("a", {"accessToken": "sk-ant-oat01-x", "refreshTokenExpiresAt": int(ends * 1000)}),
                             ("b", {"accessToken": "sk-ant-oat01-y"}),
                             ("c", {"accessToken": "sk-ant-oat01-z", "refreshTokenExpiresAt": int((time.time() - 3600) * 1000)})):
            (accounts / label).mkdir(parents=True, exist_ok=True)
            (accounts / label / ".credentials.json").write_text(_json.dumps({"claudeAiOauth": oauth}))
        (accounts / "d").mkdir()
        (accounts / "d" / ".credentials.json").write_text("{not json")
        for label in "abcd":
            self.state.record_usage(model=None, windows={"five_hour": {"utilization": 0.1, "resets_at": None}}, account=label)
        with self.assertNoLogs("coding_wand.executor", level="ERROR"):
            self.deliver("/usage")
        usage = self.sends()[-1]
        when = datetime.fromtimestamp(ends).astimezone().strftime("%m-%d %H:%M %Z")
        blocks = {block.split("`")[1]: block for block in usage.split("\n\n") if block.startswith("**Claude 账号")}
        self.assertIn(f"- 登录到期：{when}", blocks["a"])
        self.assertNotIn("登录", blocks["b"].split("\n", 1)[1])
        self.assertIn("- 登录已于 ", blocks["c"])
        self.assertIn("要重新 `claude auth login`", blocks["c"])
        self.assertNotIn("登录", blocks["d"].split("\n", 1)[1])

    def test_bare_upgrade_fast_forwards_the_checkout_and_arms_a_restart(self) -> None:
        import subprocess
        from coding_wand import executor as executor_module, pending_restart

        def git(repo: Path, *args: str) -> str:
            return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(repo), *args],
                                  capture_output=True, text=True, check=True).stdout.strip()

        with tempfile.TemporaryDirectory() as temporary:
            origin = Path(temporary) / "origin"
            origin.mkdir()
            git(origin, "init", "-q", "-b", "main")
            (origin / "README.md").write_text("one\n")
            git(origin, "add", "-A")
            git(origin, "commit", "-q", "-m", "one")
            clone = Path(temporary) / "clone"
            git(Path(temporary), "clone", "-q", str(origin), str(clone))
            (origin / "README.md").write_text("two\n")
            git(origin, "commit", "-q", "-am", "two")
            old = executor_module.REPOSITORY
            executor_module.REPOSITORY = clone
            try:
                self.deliver("/upgrade")
                self.assertIn("✅ Bot 已更新", self.sends()[-1])
                self.assertEqual(git(clone, "rev-parse", "HEAD"), git(origin, "rev-parse", "HEAD"))
                self.assertIsNotNone(pending_restart.read(self.settings.state_dir))
                self.deliver("/upgrade")
                self.assertIn("已经是最新", self.sends()[-1])
                executor_module.REPOSITORY = origin
                self.deliver("/upgrade")
                self.assertIn("没有 `origin` 远端", self.sends()[-1])
            finally:
                executor_module.REPOSITORY = old

    def _self_update_checkout(self, temporary: str, *, change: str = "README.md") -> tuple[Path, Path, Any]:
        import subprocess
        from coding_wand import executor as executor_module

        def git(repo: Path, *args: str) -> str:
            return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(repo), *args],
                                  capture_output=True, text=True, check=True).stdout.strip()

        origin = Path(temporary) / "origin"
        origin.mkdir()
        git(origin, "init", "-q", "-b", "main")
        (origin / "README.md").write_text("one\n", encoding="utf-8")
        (origin / "pyproject.toml").write_text("[project]\nname = \"demo\"\n", encoding="utf-8")
        git(origin, "add", "-A")
        git(origin, "commit", "-q", "-m", "one")
        clone = Path(temporary) / "clone"
        git(Path(temporary), "clone", "-q", str(origin), str(clone))
        with (origin / change).open("a", encoding="utf-8") as handle:
            handle.write("two\n")
        git(origin, "commit", "-q", "-am", "two")
        self.addCleanup(setattr, executor_module, "REPOSITORY", executor_module.REPOSITORY)
        executor_module.REPOSITORY = clone
        return origin, clone, git

    def test_bare_upgrade_follows_the_branchs_upstream_whatever_its_local_name(self) -> None:
        from coding_wand import pending_restart

        with tempfile.TemporaryDirectory() as temporary:
            origin, clone, git = self._self_update_checkout(temporary)
            git(clone, "checkout", "-q", "-b", "deploy", "--track", "origin/main")
            git(clone, "branch", "-q", "-D", "main")
            self.deliver("/upgrade")
            self.assertIn("✅ Bot 已更新", self.sends()[-1])
            self.assertEqual(git(clone, "rev-parse", "HEAD"), git(origin, "rev-parse", "HEAD"))
            self.assertIsNotNone(pending_restart.read(self.settings.state_dir))

    def test_bare_upgrade_without_an_upstream_falls_back_to_origin_and_says_when_that_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            origin, clone, git = self._self_update_checkout(temporary)
            git(clone, "branch", "-q", "--unset-upstream")
            self.deliver("/upgrade")
            self.assertIn("✅ Bot 已更新", self.sends()[-1])
            self.assertEqual(git(clone, "rev-parse", "HEAD"), git(origin, "rev-parse", "HEAD"))
            git(clone, "checkout", "-q", "-b", "local-only")
            self.deliver("/upgrade")
            self.assertIn("远端没有 `origin/local-only`", self.sends()[-1])
            self.assertNotIn("本地有自己的提交", self.sends()[-1])

    def test_bare_upgrade_never_shows_the_user_and_password_of_the_remotes_address(self) -> None:
        from coding_wand.executor import without_userinfo
        for text, shown in (
            ("https://ada:made-up-token@example.test/wand.git", "https://example.test/wand.git"),
            ("fatal: unable to access 'HTTP://ada@example.test:8443/w.git/': no", "fatal: unable to access 'HTTP://example.test:8443/w.git/': no"),
            ("ssh://ada:made-up@example.test/w.git and ssh://git@example.test/w.git", "ssh://example.test/w.git and ssh://git@example.test/w.git"),
            ("git@example.test:ada/wand.git", "git@example.test:ada/wand.git"),
            ("https://example.test/wand.git mail ada@example.test", "https://example.test/wand.git mail ada@example.test"),
        ):
            self.assertEqual(without_userinfo(text), shown)
        with tempfile.TemporaryDirectory() as temporary:
            _origin, clone, git = self._self_update_checkout(temporary)
            git(clone, "remote", "set-url", "origin", "https://ada:made-up-token@127.0.0.1:1/wand.git")
            before = len(self.sends())
            self.deliver("/upgrade")
            said = self.sends()[before:]
            self.assertIn("`https://127.0.0.1:1/wand.git`", said[0])
            self.assertIn("取不到远端", said[-1])
            for text in said:
                self.assertNotIn("made-up-token", text)
                self.assertNotIn("ada:", text)
                self.assertNotIn("ada@", text)

    def test_bare_upgrade_on_a_detached_head_says_so_and_moves_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            origin, clone, git = self._self_update_checkout(temporary)
            head = git(clone, "rev-parse", "HEAD")
            git(clone, "checkout", "-q", "--detach")
            self.deliver("/upgrade")
            self.assertIn("不在任何分支上（detached HEAD）", self.sends()[-1])
            self.assertEqual(git(clone, "rev-parse", "HEAD"), head)

    def test_bare_upgrade_ignores_untracked_files_but_not_tracked_changes(self) -> None:
        from coding_wand import pending_restart

        with tempfile.TemporaryDirectory() as temporary:
            origin, clone, git = self._self_update_checkout(temporary)
            (clone / "README.md").write_text("edited here\n", encoding="utf-8")
            self.deliver("/upgrade")
            self.assertIn("已跟踪的文件有未提交的改动", self.sends()[-1])
            self.assertIn("README.md", self.sends()[-1])
            git(clone, "checkout", "--", "README.md")
            (clone / ".claude").mkdir()
            (clone / ".claude" / "settings.local.json").write_text("{}\n", encoding="utf-8")
            (clone / "fake_tool.cmd").write_text("@echo off\n", encoding="utf-8")
            self.deliver("/upgrade")
            self.assertIn("✅ Bot 已更新", self.sends()[-1])
            self.assertEqual(git(clone, "rev-parse", "HEAD"), git(origin, "rev-parse", "HEAD"))
            self.assertTrue((clone / ".claude" / "settings.local.json").is_file())
            self.assertIsNotNone(pending_restart.read(self.settings.state_dir))

    def _git_envs(self) -> list[dict[str, str]]:
        import subprocess
        from unittest import mock

        envs: list[dict[str, str]] = []
        real = subprocess.run

        def run(command: Any, *args: Any, **kwargs: Any) -> Any:
            if isinstance(command, list) and command[:1] == ["git"] and kwargs.get("env") is not None:
                envs.append(dict(kwargs["env"]))
            return real(command, *args, **kwargs)

        patcher = mock.patch.object(subprocess, "run", run)
        patcher.start()
        self.addCleanup(patcher.stop)
        return envs

    def test_bare_upgrade_never_waits_for_a_prompt_and_keeps_the_users_ssh_command(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as temporary:
            _origin, clone, git = self._self_update_checkout(temporary)
            with mock.patch.dict(os.environ, {"GIT_SSH_COMMAND": "ssh -i /tmp/demo_key"}):
                envs = self._git_envs()
                self.deliver("/upgrade")
            self.assertIn("✅ Bot 已更新", self.sends()[-1])
            self.assertTrue(envs)
            self.assertTrue(all(env["GIT_TERMINAL_PROMPT"] == "0" for env in envs))
            self.assertTrue(all(env["GIT_SSH_COMMAND"] == "ssh -i /tmp/demo_key" for env in envs))

        with tempfile.TemporaryDirectory() as temporary:
            _origin, clone, git = self._self_update_checkout(temporary)
            with mock.patch.dict(os.environ):
                os.environ.pop("GIT_SSH_COMMAND", None)
                envs = self._git_envs()
                self.deliver("/upgrade")
                last_git_env = envs[-1]
            self.assertEqual(last_git_env["GIT_SSH_COMMAND"], "ssh -o BatchMode=yes")
            self.assertEqual(last_git_env["LC_ALL"], "C")
            git(clone, "config", "core.sshCommand", "ssh -i /tmp/demo_key")
            git(_origin, "commit", "-q", "--allow-empty", "-m", "three")
            with mock.patch.dict(os.environ):
                os.environ.pop("GIT_SSH_COMMAND", None)
                envs.clear()
                self.deliver("/upgrade")
            self.assertIn("✅ Bot 已更新", self.sends()[-1])
            self.assertTrue(envs and all("GIT_SSH_COMMAND" not in env for env in envs))

    def test_find_uv_looks_in_local_bin_and_next_to_python(self) -> None:
        from unittest import mock
        from coding_wand import executor as executor_module

        name = "uv.exe" if os.name == "nt" else "uv"
        with tempfile.TemporaryDirectory() as temporary:
            home, venv = Path(temporary) / "home", Path(temporary) / "venv" / "bin"
            venv.mkdir(parents=True)
            python = venv / "python"
            with mock.patch.object(executor_module.shutil, "which", lambda _name: None), \
                    mock.patch.object(executor_module.Path, "home", lambda: home), \
                    mock.patch.object(executor_module.sys, "executable", str(python)):
                self.assertIsNone(executor_module._find_uv())
                (venv / name).write_text("", encoding="utf-8")
                self.assertEqual(executor_module._find_uv(), str(venv / name))
                (home / ".local" / "bin").mkdir(parents=True)
                (home / ".local" / "bin" / name).write_text("", encoding="utf-8")
                self.assertEqual(executor_module._find_uv(), str(home / ".local" / "bin" / name))
            with mock.patch.object(executor_module.shutil, "which", lambda _name: "/opt/demo/uv"):
                self.assertEqual(executor_module._find_uv(), "/opt/demo/uv")

    def _fake_reinstall(self, returncode: int, during: Callable[[], None] | None = None) -> list[list[str]]:
        import subprocess
        from unittest import mock
        from coding_wand import executor as executor_module

        calls: list[list[str]] = []
        real = subprocess.run

        def run(command: Any, *args: Any, **kwargs: Any) -> Any:
            if isinstance(command, list) and command[:1] == ["/opt/demo/uv"]:
                calls.append(list(command))
                if during is not None:
                    during()
                return subprocess.CompletedProcess(command, returncode, stdout="", stderr="demo: no matching distribution\n")
            return real(command, *args, **kwargs)

        for patcher in (mock.patch.object(subprocess, "run", run),
                        mock.patch.object(executor_module, "_find_uv", lambda: "/opt/demo/uv")):
            patcher.start()
            self.addCleanup(patcher.stop)
        return calls

    def test_bare_upgrade_reinstalls_with_uv_when_dependencies_change(self) -> None:
        from coding_wand import pending_restart

        with tempfile.TemporaryDirectory() as temporary:
            origin, clone, git = self._self_update_checkout(temporary, change="pyproject.toml")
            calls = self._fake_reinstall(0)
            self.deliver("/upgrade")
            self.assertEqual([call[:3] for call in calls], [["/opt/demo/uv", "pip", "install"]])
            self.assertIn("依赖已重新安装。空闲时自动重启", self.sends()[-1])
            self.assertEqual(git(clone, "rev-parse", "HEAD"), git(origin, "rev-parse", "HEAD"))
            self.assertIsNotNone(pending_restart.read(self.settings.state_dir))

    def test_bare_upgrade_goes_back_when_the_reinstall_fails(self) -> None:
        from coding_wand import pending_restart

        with tempfile.TemporaryDirectory() as temporary:
            origin, clone, git = self._self_update_checkout(temporary, change="pyproject.toml")
            before = git(clone, "rev-parse", "HEAD")
            self._fake_reinstall(1)
            self.deliver("/upgrade")
            said = self.sends()[-1]
            self.assertIn("依赖重装失败（退出码 1），已退回", said)
            self.assertIn("没有安排重启", said)
            self.assertIn("no matching distribution", said)
            self.assertEqual(git(clone, "rev-parse", "HEAD"), before)
            self.assertEqual(git(clone, "status", "--porcelain"), "")
            self.assertIsNone(pending_restart.read(self.settings.state_dir))

    def test_a_failed_pip_fallback_says_a_uv_venv_has_no_pip(self) -> None:
        import subprocess
        import sys as _sys
        from unittest import mock
        from coding_wand import executor as executor_module

        real = subprocess.run
        calls: list[list[str]] = []

        def run(command: Any, *args: Any, **kwargs: Any) -> Any:
            if isinstance(command, list) and command[:3] == [_sys.executable, "-m", "pip"]:
                calls.append(list(command))
                return subprocess.CompletedProcess(command, 1, stdout="", stderr="No module named pip\n")
            return real(command, *args, **kwargs)

        with tempfile.TemporaryDirectory() as temporary, \
                mock.patch.object(subprocess, "run", run), mock.patch.object(executor_module, "_find_uv", lambda: None):
            origin, clone, git = self._self_update_checkout(temporary, change="pyproject.toml")
            before = git(clone, "rev-parse", "HEAD")
            self.deliver("/upgrade")
            said = self.sends()[-1]
            self.assertEqual(git(clone, "rev-parse", "HEAD"), before)
        self.assertEqual(len(calls), 1)
        self.assertIn("依赖重装失败（退出码 1），已退回", said)
        self.assertIn("用 `uv venv` 建的环境里没有 pip", said)

    def test_an_armed_restart_waits_for_an_upgrade_in_progress(self) -> None:
        from coding_wand import executor as executor_module, pending_restart

        fired: list[int] = []
        self.executor.request_restart = lambda: fired.append(1)
        self.executor.restart_idle_seconds = 0
        self.handler.request_restart = lambda: fired.append(2)
        pending_restart.arm(self.settings.state_dir, reason="测试", stream_id=STREAM, topic="Task one")
        seen: list[Any] = []

        def meanwhile() -> None:
            seen.append(self.executor.held_sessions())
            seen.append((self.executor.restart_if_armed_and_idle(), self.executor.restart_if_armed_and_idle()))
            self.deliver("/restart")
            seen.append(self.sends()[-1])

        with tempfile.TemporaryDirectory() as temporary:
            self._self_update_checkout(temporary, change="pyproject.toml")
            self._fake_reinstall(0, during=meanwhile)
            self.deliver("/upgrade")
            self.assertIn("✅ Bot 已更新", self.sends()[-1])
        held, (first, second), restart_said = seen
        self.assertEqual(held, (executor_module.UPGRADE_HOLD,))
        self.assertEqual((first, second, fired), (False, False, []))
        self.assertIn("还有命令（如 `/model`、`/rewind`）在处理", restart_said)
        self.assertEqual(self.executor.held_sessions(), ())
        self.assertFalse(self.executor.restart_if_armed_and_idle())
        self.assertTrue(self.executor.restart_if_armed_and_idle())
        self.assertEqual(fired, [1])

    def test_an_upgrade_lets_go_of_its_hold_when_it_fails_or_upgrades_a_cli(self) -> None:
        import subprocess
        from unittest import mock
        from coding_wand import executor as executor_module

        with tempfile.TemporaryDirectory() as temporary:
            self._self_update_checkout(temporary, change="pyproject.toml")
            real = subprocess.run

            def run(command: Any, *args: Any, **kwargs: Any) -> Any:
                if isinstance(command, list) and command[:1] == ["/opt/demo/uv"]:
                    raise RuntimeError("demo failure")
                return real(command, *args, **kwargs)

            with mock.patch.object(subprocess, "run", run), \
                    mock.patch.object(executor_module, "_find_uv", lambda: "/opt/demo/uv"):
                with self.assertRaises(RuntimeError):
                    self.deliver("/upgrade")
        self.assertEqual(self.executor.held_sessions(), ())
        seen: list[tuple[str, ...]] = []
        self.handler._audit_cli = lambda *bins: seen.append(self.executor.held_sessions()) or "参数审计通过："
        self.deliver("/upgrade claude")
        self.assertIn("✅ claude 升级完成", self.sends()[-1])
        self.assertEqual(seen, [(executor_module.UPGRADE_HOLD,)])
        self.assertEqual(self.executor.held_sessions(), ())

    def test_bare_upgrade_names_an_untracked_file_in_the_way(self) -> None:
        from coding_wand import pending_restart

        with tempfile.TemporaryDirectory() as temporary:
            origin, clone, git = self._self_update_checkout(temporary)
            (origin / "notes.txt").write_text("from upstream\n", encoding="utf-8")
            git(origin, "add", "notes.txt")
            git(origin, "commit", "-q", "-m", "three")
            (clone / "notes.txt").write_text("mine\n", encoding="utf-8")
            before = git(clone, "rev-parse", "HEAD")
            self.deliver("/upgrade")
            said = self.sends()[-1]
            self.assertIn("已有同名的未跟踪文件", said)
            self.assertIn("would be overwritten", said)
            self.assertNotIn("本地有自己的提交", said)
            self.assertEqual(git(clone, "rev-parse", "HEAD"), before)
            self.assertEqual((clone / "notes.txt").read_text(encoding="utf-8"), "mine\n")
            self.assertIsNone(pending_restart.read(self.settings.state_dir))

    def test_upgrade_runs_the_installer_and_reports_versions(self) -> None:
        self.handler._audit_cli = lambda *bins: "参数审计通过：\n```text\n0 missing\n```"
        (usage,) = self.deliver("/upgrade gemini")
        self.assertIn("用法：`/upgrade`（从 git 远端更新 Bot 自己", usage.content)
        self.deliver("/upgrade claude")
        self.assertIn("开始升级 claude（当前 2.1.999 (fake Claude Code)）", self.sends()[-2])
        self.assertIn("✅ claude 升级完成：2.1.999 (fake Claude Code) → 2.1.999 (fake Claude Code)。", self.sends()[-1])
        self.assertIn("版本号没变", self.sends()[-1])
        self.deliver("/upgrade codex")
        self.assertIn("✅ codex 升级完成：", self.sends()[-1])
        self.deliver("/new claude proj")
        self.deliver("sleep 30")
        self.deliver("/upgrade claude")
        self.assertIn("有 1 个任务在运行或排队，等它们结束后再 `/upgrade`。", self.sends()[-1])
        self.deliver("/stop")

    def _busy_elsewhere(self) -> None:
        self.deliver("/new claude proj", topic="重构登录")
        self.deliver("one", topic="重构登录")
        busy = self.state.resolve_session(stream_id=STREAM, topic="重构登录")
        self.state.enqueue_turn(session_id=busy["id"], source_message_id=9000, prompt="t", kind="tick")
        other = self.state.create_session(owner_user_id=USER, stream_id=STREAM + 1, topic="别的频道里的事",
                                          created_by_message_id=9001, backend="codex", cwd=busy["cwd"])
        self.state.enqueue_turn(session_id=other["id"], source_message_id=9002, prompt="x")

    def test_upgrade_refusal_says_where_the_open_turns_are(self) -> None:
        self._busy_elsewhere()
        self.deliver("/upgrade claude")
        said = self.sends()[-1]
        self.assertTrue(said.startswith("有 3 个任务在运行或排队，等它们结束后再 `/upgrade`。"), said)
        link = topic_link(stream_id=STREAM, stream_name="project-private", topic="重构登录")
        self.assertIn(f"[「重构登录」]({link})（Claude Code，排队 2 项）", said)
        self.assertIn("另有 1 个在别的频道", said)
        self.assertNotIn("别的频道里的事", said)
        self.deliver("/upgrade claude", topic="重构登录")
        self.assertIn("任务所在：本话题（Claude Code，排队 2 项）；另有 1 个在别的频道。", self.sends()[-1])

    def test_restart_while_busy_says_where(self) -> None:
        self.handler.request_restart = lambda: None
        self._busy_elsewhere()
        self.deliver("/restart")
        said = self.sends()[-1]
        self.assertIn("已安排：3 个任务还在运行或排队，全部结束并连续空闲", said)
        link = topic_link(stream_id=STREAM, stream_name="project-private", topic="重构登录")
        self.assertTrue(said.endswith(f"`/restart cancel` 取消。任务所在：[「重构登录」]({link})（Claude Code，排队 2 项）；另有 1 个在别的频道。"), said)
        self.deliver("/restart cancel")

    def test_for_a_console_the_busy_chats_are_titles_without_links(self) -> None:
        self.executor.settings = replace(self.executor.settings, console_link=True)
        self.handler.request_restart = lambda: None
        self._busy_elsewhere()
        self.deliver("/upgrade claude")
        said = self.sends()[-1]
        self.assertIn("任务所在：「重构登录」（Claude Code，排队 2 项）；另有 1 个在别的频道。", said)
        self.assertNotIn("](", said)
        self.deliver("/restart")
        said = self.sends()[-1]
        self.assertTrue(said.endswith("任务所在：「重构登录」（Claude Code，排队 2 项）；另有 1 个在别的频道。"), said)
        self.assertNotIn("](", said)
        self.deliver("/restart cancel")

    def test_for_a_console_find_lists_its_hits_without_links(self) -> None:
        from test_transport import ok

        self.executor.settings = replace(self.executor.settings, console_link=True)
        self.api.queue("get_messages", ok(found_newest=True, messages=[
            {"id": 900, "stream_id": STREAM, "display_recipient": "project-private",
             "subject": "运维", "sender_full_name": "Alice", "timestamp": 1789000000,
             "content": "昨天的备份失败了，要查一下"},
        ]))
        self.deliver("/find 备份 失败")
        text = self.sends()[-1]
        self.assertIn("**运维**\n- ", text)
        self.assertTrue(text.endswith("· Alice · 昨天的备份失败了，要查一下"), text)
        self.assertNotIn("](", text)
        self.assertNotIn("narrow", text)

    EDIT_REFUSED = {"result": "error", "code": "BAD_REQUEST", "msg": "The time limit for editing this message has passed"}


    def test_a_refused_keepalive_card_redraw_is_one_warning_line(self) -> None:
        self.deliver("/new claude proj")
        session_id = str(self.session()["id"])
        self.state.update_session(session_id, keepalive_card=777, keepalive_card_at="2026-01-01T00:00:00+00:00")
        self.api.queue("update_message", self.EDIT_REFUSED)
        with self.assertLogs("coding_wand.executor", "WARNING") as logged:
            self.executor.redraw_card(session_id)
        self.assertEqual(len(logged.records), 1)
        self.assertEqual((logged.records[0].levelname, logged.records[0].exc_info), ("WARNING", None))
        self.assertIn("refused to edit message 777", logged.output[0])
        self.api.queue("update_message", {"result": "error", "code": "http-error", "msg": "502"})
        with self.assertLogs("coding_wand.executor", "ERROR") as logged:
            self.executor.redraw_card(session_id)
        self.assertIsNotNone(logged.records[0].exc_info)

    def test_upgrade_claude_runs_without_the_turns_no_update_switch(self) -> None:
        self.handler._audit_cli = lambda *bins: "参数审计通过"
        log = Path(self.temporary.name) / "claude-env.jsonl"
        previous = self.runner.build_env
        self.runner.build_env = lambda: {**previous(), "FAKE_CLAUDE_ENV_LOG": str(log)}
        self.assertEqual(self.runner.build_env()["DISABLE_AUTOUPDATER"], "1")
        self.deliver("/upgrade claude")
        self.assertIn("✅ claude 升级完成", self.sends()[-1])
        seen = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        (install,) = [entry for entry in seen if entry["argv"][:1] == ["install"]]
        self.assertIsNone(install["DISABLE_AUTOUPDATER"])

    def test_slow_commands_do_not_block_the_listener(self) -> None:
        self.handler.inline = False
        self.deliver("/new claude proj")
        self.deliver("/new codex proj", topic="Task two")
        started, release = threading.Event(), threading.Event()
        real_catalog = self.handler._catalog

        def slow_catalog(backend):
            started.set()
            release.wait(10)
            return real_catalog(backend)

        self.handler._catalog = slow_catalog
        before = len(self.sends())
        self.deliver("/model")
        self.assertTrue(started.wait(5))
        self.deliver("/stop", topic="Task two")
        self.assertEqual(len(self.sends()), before + 1)
        self.assertNotIn("后端当前提供的模型", self.sends()[-1])
        release.set()
        self.wait_for_send("后端当前提供的模型")

    def test_a_turn_waits_while_a_slow_command_rewrites_its_session(self) -> None:
        self.handler.inline = False
        self.deliver("/new claude proj")
        for word in ("甲", "乙"):
            self.deliver(word)
            self.run_until_idle()
        entered, release = threading.Event(), threading.Event()
        real_rewind = self.runner.rewind

        def slow_rewind(*args, **kwargs):
            entered.set()
            release.wait(10)
            return real_rewind(*args, **kwargs)

        self.runner.rewind = slow_rewind
        self.deliver("/rewind -1")
        self.assertTrue(entered.wait(5))
        (queued,) = self.deliver("丙")
        self.executor.run_once()
        self.assertIsNone(self.state.get_running_turn(self.session()["id"]))
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "queued")
        release.set()
        self.wait_for_send("已回退 1 轮")
        self.run_until_idle()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "done")


    def gate_catalog(self, error: Exception | None = None) -> tuple[threading.Event, threading.Event]:
        entered, release = threading.Event(), threading.Event()
        real_catalog = self.handler._catalog

        def gated(backend):
            entered.set()
            self.assertTrue(release.wait(10))
            if error is not None:
                raise error
            return real_catalog(backend)

        self.handler._catalog = gated
        self.addCleanup(release.set)
        return entered, release

    def wait_unheld(self, session_id: str) -> None:
        deadline = time.monotonic() + 10
        while session_id in self.executor.held_sessions():
            if time.monotonic() > deadline:
                self.fail("the session is still held")
            time.sleep(0.02)

    def launch_line(self, turn_id: str) -> str:
        return Path(self.state.get_turn(turn_id)["raw_log_path"]).read_text(encoding="utf-8").splitlines()[0]

    def test_a_task_sent_right_after_model_runs_on_that_model(self) -> None:
        self.handler.inline = False
        self.deliver("/new claude proj")
        session_id = self.session()["id"]
        entered, release = self.gate_catalog()
        self.deliver("/model haiku")
        (queued,) = self.deliver("干活")
        self.executor.run_once()
        self.assertIsNone(self.state.get_running_turn(session_id))
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "queued")
        self.assertTrue(entered.wait(5))
        self.executor._wake.clear()
        release.set()
        self.wait_for_send("下一条任务起使用模型 `haiku`")
        self.wait_unheld(session_id)
        self.assertTrue(self.executor._wake.is_set())
        self.run_until_idle()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "done")
        self.assertIn('"--model", "haiku"', self.launch_line(queued.turn["id"]))

    def test_a_task_sent_right_after_effort_runs_with_that_effort(self) -> None:
        self.handler.inline = False
        self.deliver("/new claude proj")
        session_id = self.session()["id"]
        _, release = self.gate_catalog()
        self.deliver("/effort max")
        (queued,) = self.deliver("干活")
        self.executor.run_once()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "queued")
        release.set()
        self.wait_for_send("下一条任务起使用 Effort `max`")
        self.wait_unheld(session_id)
        self.run_until_idle()
        self.assertIn('"--effort", "max"', self.launch_line(queued.turn["id"]))

    def test_model_auto_after_model_x_wins(self) -> None:
        self.handler.inline = False
        self.deliver("/new claude proj")
        session_id = self.session()["id"]
        _, release = self.gate_catalog()
        self.deliver("/model haiku")
        self.deliver("/model auto")
        release.set()
        self.wait_for_send("下一条任务起使用模型 `haiku`")
        self.wait_for_send("已清除模型覆盖")
        self.wait_unheld(session_id)
        self.assertIsNone(self.session()["model_override"])
        sends = self.sends()
        self.assertLess(
            max(i for i, text in enumerate(sends) if "下一条任务起使用模型 `haiku`" in text),
            max(i for i, text in enumerate(sends) if "已清除模型覆盖" in text),
        )

    def test_effort_auto_after_effort_x_wins(self) -> None:
        self.handler.inline = False
        self.deliver("/new claude proj")
        session_id = self.session()["id"]
        _, release = self.gate_catalog()
        self.deliver("/effort max")
        self.deliver("/effort auto")
        release.set()
        self.wait_for_send("下一条任务起使用 Effort `max`")
        self.wait_for_send("已清除 Effort 覆盖")
        self.wait_unheld(session_id)
        self.assertIsNone(self.session()["effort_override"])

    def test_effort_is_checked_against_the_model_set_just_before_it(self) -> None:
        self.handler.inline = False
        self.deliver("/new claude proj")
        session_id = self.session()["id"]
        self.deliver("/model haiku")
        self.wait_for_send("下一条任务起使用模型 `haiku`")
        self.wait_unheld(session_id)
        _, release = self.gate_catalog()
        self.deliver("/model default")
        self.deliver("/effort low")
        release.set()
        self.wait_for_send("下一条任务起使用 Effort `low`")
        self.wait_unheld(session_id)
        self.assertEqual(self.session()["effort_override"], "low")
        self.assertFalse(any("不支持 `low`" in text for text in self.sends()))

    def test_a_slow_model_in_one_session_does_not_hold_another(self) -> None:
        self.handler.inline = False
        self.deliver("/new claude proj")
        self.deliver("/new claude proj", topic="Task two")
        entered, release = self.gate_catalog()
        self.deliver("/model haiku")
        self.assertTrue(entered.wait(5))
        (other,) = self.deliver("干活", topic="Task two")
        self.run_until_idle()
        self.assertEqual(self.state.get_turn(other.turn["id"])["status"], "done")
        self.assertIn(self.session()["id"], self.executor.held_sessions())
        release.set()
        self.wait_unheld(self.session()["id"])

    def test_a_failed_lookup_releases_the_task_on_the_saved_setting(self) -> None:
        self.handler.inline = False
        self.deliver("/new claude proj")
        session_id = self.session()["id"]
        _, release = self.gate_catalog(RuntimeError("offline"))
        self.deliver("/model haiku")
        (queued,) = self.deliver("干活")
        self.executor.run_once()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "queued")
        with self.assertLogs("coding_wand.executor", level="WARNING"):
            release.set()
            said = self.wait_for_send("查不到 claude 的模型目录")
        self.assertIn("设置没有改", said)
        self.wait_unheld(session_id)
        self.run_until_idle()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "done")
        self.assertNotIn('"--model"', self.launch_line(queued.turn["id"]))
        self.assertIsNone(self.session()["model_override"])

    def test_stop_answers_at_once_while_a_setting_is_looked_up(self) -> None:
        self.handler.inline = False
        self.deliver("/new claude proj")
        entered, release = self.gate_catalog()
        self.deliver("/model haiku")
        (queued,) = self.deliver("干活")
        self.assertTrue(entered.wait(5))
        started = time.monotonic()
        self.deliver("/stop")
        self.assertLess(time.monotonic() - started, 2)
        self.assertIn("已取消 1 个排队中的任务", self.sends()[-1])
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "interrupted")
        release.set()
        self.wait_for_send("下一条任务起使用模型 `haiku`")
        self.assertEqual(self.session()["model_override"], "haiku")

    def test_listing_models_holds_nothing(self) -> None:
        self.handler.inline = False
        self.deliver("/new claude proj")
        entered, release = self.gate_catalog()
        self.deliver("/model")
        self.assertTrue(entered.wait(5))
        self.assertEqual(self.executor.held_sessions(), ())
        (queued,) = self.deliver("干活")
        self.run_until_idle()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "done")
        release.set()
        self.wait_for_send("后端当前提供的模型")

    def test_a_task_right_after_rewind_waits_even_behind_another_command(self) -> None:
        self.handler.inline = False
        self.deliver("/new claude proj")
        for word in ("甲", "乙"):
            self.deliver(word)
            self.run_until_idle()
        session_id = self.session()["id"]
        entered, release = self.gate_catalog()
        self.deliver("/model")
        self.assertTrue(entered.wait(5))
        self.deliver("/rewind -1")
        (queued,) = self.deliver("丙")
        self.executor.run_once()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "queued")
        release.set()
        self.wait_for_send("已回退 1 轮")
        self.wait_unheld(session_id)
        self.run_until_idle()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "done")

    def test_a_fork_right_after_model_carries_the_new_model(self) -> None:
        self.handler.inline = False
        self.deliver("/new claude proj")
        self.deliver("第一轮")
        self.run_until_idle()
        session_id = self.session()["id"]
        _, release = self.gate_catalog()
        self.deliver("/model haiku")
        self.deliver("/fork 支线 A")
        release.set()
        self.wait_for_send("已分叉到新话题")
        self.wait_unheld(session_id)
        branch = self.state.resolve_session(stream_id=STREAM, topic="支线 A")
        self.assertEqual((self.session()["model_override"], branch["model_override"]), ("haiku", "haiku"))

    def test_commands_after_a_bare_fork_act_on_the_branch(self) -> None:
        self.handler.inline = False
        self.deliver("/new claude proj")
        for word in ("甲", "乙"):
            self.deliver(word)
            self.run_until_idle()
        session_id = self.session()["id"]
        rewound: list[str] = []
        real_rewind = self.runner.rewind

        def spy(native, cwd, point):
            rewound.append(native)
            return real_rewind(native, cwd, point)

        self.runner.rewind = spy
        entered, release = self.gate_catalog()
        self.deliver("/model")
        self.assertTrue(entered.wait(5))
        self.deliver("/fork")
        self.deliver("/rewind -1")
        self.deliver("/model haiku")
        (queued,) = self.deliver("丙")
        self.executor.run_once()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "queued")
        release.set()
        self.wait_for_send("下一条任务起使用模型 `haiku`")
        self.wait_unheld(session_id)
        branch = self.session()["cli_session_id"]
        self.assertEqual(rewound, [branch])
        self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual((turn["session_id"], turn["status"]), (session_id, "done"))
        self.assertIn('"--model", "haiku"', self.launch_line(queued.turn["id"]))

    def test_a_slow_command_that_cannot_get_a_thread_leaves_nothing_held(self) -> None:
        self.handler.inline = False
        self.deliver("/new claude proj")
        session_id = self.session()["id"]
        real_start = threading.Thread.start

        def refuse(thread):
            if thread.name.startswith("action-"):
                raise RuntimeError("can't start new thread")
            return real_start(thread)

        from unittest import mock
        with mock.patch.object(threading.Thread, "start", refuse), self.assertRaises(RuntimeError):
            self.deliver("/model haiku")
        self.assertEqual((self.executor.held_sessions(), self.handler._slow_queues), ((), {}))
        self.deliver("/model haiku")
        self.wait_for_send("下一条任务起使用模型 `haiku`")
        self.wait_unheld(session_id)

    def test_a_claim_in_flight_does_not_miss_a_hold_taken_meanwhile(self) -> None:
        self.handler.inline = False
        self.deliver("/new claude proj")
        _, release_catalog = self.gate_catalog()
        claiming, release_claim = threading.Event(), threading.Event()
        real_claim = self.state.claim_next_turn
        calls = []

        def paused_claim(*args, **kwargs):
            if not calls:
                calls.append(1)
                claiming.set()
                self.assertTrue(release_claim.wait(10))
            return real_claim(*args, **kwargs)

        self.state.claim_next_turn = paused_claim
        claimer = threading.Thread(target=self.executor.run_once)
        claimer.start()
        self.assertTrue(claiming.wait(5))
        sent: list = []
        listener = threading.Thread(target=lambda: (self.deliver("/model haiku"), sent.extend(self.deliver("干活"))))
        listener.start()
        time.sleep(0.3)
        release_claim.set()
        claimer.join(10)
        listener.join(10)
        (queued,) = sent
        self.executor.run_once()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "queued")
        release_catalog.set()
        self.wait_for_send("下一条任务起使用模型 `haiku`")
        self.wait_unheld(self.session()["id"])
        self.run_until_idle()
        self.assertIn('"--model", "haiku"', self.launch_line(queued.turn["id"]))

    def test_no_restart_while_a_command_holds_a_session(self) -> None:
        from coding_wand import pending_restart

        self.handler.inline = False
        fired: list[int] = []
        self.executor.request_restart = lambda: fired.append(1)
        self.executor.restart_idle_seconds = 0
        pending_restart.arm(self.settings.state_dir, reason="测试", stream_id=STREAM, topic="Task one")
        self.deliver("/new claude proj")
        self.assertFalse(self.executor.restart_if_armed_and_idle())
        _, release = self.gate_catalog()
        self.deliver("/model haiku")
        self.assertFalse(self.executor.restart_if_armed_and_idle())
        self.assertFalse(self.executor.restart_if_armed_and_idle())
        self.assertEqual(fired, [])
        release.set()
        self.wait_for_send("下一条任务起使用模型 `haiku`")
        self.wait_unheld(self.session()["id"])
        self.assertFalse(self.executor.restart_if_armed_and_idle())
        self.assertTrue(self.executor.restart_if_armed_and_idle())
        self.assertEqual(fired, [1])

    def test_restart_waits_for_a_command_still_at_work(self) -> None:
        self.handler.inline = False
        fired: list[int] = []
        self.handler.request_restart = lambda: fired.append(1)
        self.executor.request_restart = lambda: fired.append(2)
        self.executor.restart_idle_seconds = 0
        self.deliver("/new claude proj")
        _, release = self.gate_catalog()
        self.deliver("/model haiku")
        self.deliver("/restart")
        self.assertEqual(fired, [])
        self.assertIn("还有命令", self.sends()[-1])
        self.assertIn("/restart cancel", self.sends()[-1])
        release.set()
        self.wait_for_send("下一条任务起使用模型 `haiku`")
        self.wait_unheld(self.session()["id"])
        self.assertEqual(self.session()["model_override"], "haiku")
        self.assertFalse(self.executor.restart_if_armed_and_idle())
        self.assertTrue(self.executor.restart_if_armed_and_idle())
        self.assertEqual(fired, [2])

    def test_codex_retryable_errors_do_not_fail_a_completed_turn(self) -> None:
        self.deliver("/new codex proj")
        (queued,) = self.deliver("flaky but fine")
        self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual((turn["status"], turn["error"]), ("done", None))
        self.assertNotIn("任务失败", self.sends()[-1])
        self.assertEqual(self.api.reactions()[-1], f"+check:{queued.turn['source_message_id']}")

    def test_codex_failure_and_stop_are_reported(self) -> None:
        self.deliver("/new codex proj")
        (queued,) = self.deliver("please fail")
        self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "failed")
        self.assertIn("模拟失败：配额用尽", self.sends()[-1])
        self.assertEqual(self.api.reactions()[-1], f"+cross_mark:{queued.turn['source_message_id']}")
        (queued2,) = self.deliver("sleep 30 now")
        self.executor.run_once()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not self.codex_runner.turn_started(queued2.turn["id"]):
            time.sleep(0.05)
        self.assertTrue(
            self.codex_runner.turn_started(queued2.turn["id"]),
            f"codex turn did not start: {self.state.get_turn(queued2.turn['id'])} sends={self.sends()[-2:]}",
        )
        self.deliver("/stop")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        stopped_turn = self.state.get_turn(queued2.turn["id"])
        self.assertEqual(stopped_turn["status"], "interrupted", stopped_turn["error"])
        self.assertIn("⏹️ 任务已中断", self.sends()[-1])


    def reviews_sent_ids(self) -> list[str]:
        found = []
        for log in sorted((Path(self.temporary.name) / "data" / "turn-logs").glob("*.jsonl"), key=lambda p: p.stat().st_mtime):
            for line in log.read_text(encoding="utf-8").splitlines():
                if '"reviewThreadId"' in line:
                    found.append(json.loads(line)["result"]["turn"]["id"])
        return found

    def reviews_sent(self) -> list[dict]:
        path = Path(self.temporary.name) / "codex" / "reviews.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def test_codex_review_sends_each_target_and_answers_with_the_review_text(self) -> None:
        self.deliver("/new codex proj")
        (first,) = self.deliver("第一轮")
        self.run_until_idle()
        forms = [("/review", {"type": "uncommittedChanges"}),
                 ("/review base main", {"type": "baseBranch", "branch": "main"}),
                 ("/review commit 0a1b2c3", {"type": "commit", "sha": "0a1b2c3"}),
                 ("/review 只看错误处理\n和日志", {"type": "custom", "instructions": "只看错误处理\n和日志"})]
        turns = []
        for text, target in forms:
            (queued,) = self.deliver(text)
            self.run_until_idle()
            turn = self.state.get_turn(queued.turn["id"])
            turns.append(turn)
            self.assertEqual((turn["kind"], turn["status"]), ("review", "done"), turn["error"])
            self.assertEqual(self.reviews_sent()[-1]["target"], target)
            self.assertIsNone(self.reviews_sent()[-1]["delivery"])
            self.assertTrue(turn["final_text"].startswith("审查了 "), turn["final_text"])
            self.assertIn("Review comment:\n\n- [P1] 循环少算一项 — /work/lib.py:4-4", turn["final_text"])
            self.assertIn("- [P1] 循环少算一项", self.sends()[-1])
        self.assertEqual(turns[0]["prompt"], "/review")
        self.assertEqual(turns[3]["prompt"], "/review 只看错误处理\n和日志")
        session = self.session()
        self.assertEqual(len({r["threadId"] for r in self.reviews_sent()}), 1)
        self.assertEqual(self.reviews_sent()[0]["threadId"], session["cli_session_id"])
        cards = [call["content"] for call in self.api.calls_to("update_message")]
        self.assertTrue(any("**Codex · 代码审查 · 本轮进度**" in card and "**Review** · current changes" in card
                            for card in cards), cards[-1])
        rollout = read_codex_rollout(self.codex_runner.transcript_path(session["cli_session_id"]))
        self.assertEqual([t.turn_id for t in rollout.turns],
                         [self.state.get_turn(first.turn["id"])["native_turn_id"], *[t["native_turn_id"] for t in turns]])
        self.deliver("/diff -4")
        self.run_until_idle()
        self.assertIn("第一轮", self.sends()[-1])

    def test_codex_rewind_over_a_review_cuts_before_its_reviewer(self) -> None:
        self.deliver("/new codex proj")
        for text in ("第一轮", "/review", "第三轮"):
            self.deliver(text)
            self.run_until_idle()
        rollout = lambda: read_codex_rollout(self.codex_runner.transcript_path(self.session()["cli_session_id"]))
        self.assertEqual(len(rollout().turns), 3)
        self.assertIsNotNone(rollout().turns[1].start_id)
        self.deliver("/rewind -2 预览")
        self.assertIn("**将丢掉的 2 轮**", self.sends()[-1])
        self.deliver("/rewind -2")
        self.assertIn("已回退 2 轮", self.sends()[-1])
        kept = rollout().turns
        self.assertEqual(len(kept), 1, kept)
        self.assertTrue(kept[0].user_text.startswith("第一轮"), kept[0].user_text)

    def test_codex_review_is_stopped_by_its_inner_turn(self) -> None:
        self.deliver("/new codex proj")
        (queued,) = self.deliver("/review sleep 看仔细点")
        self.executor.run_once()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and queued.turn["id"] not in self.codex_runner._interrupt_ids:
            time.sleep(0.05)
        self.assertIn(queued.turn["id"], self.codex_runner._interrupt_ids, "the reviewer's turn never started")
        self.assertEqual(self.state.get_turn(queued.turn["id"])["native_turn_id"], self.reviews_sent_ids()[-1])
        self.deliver("/stop")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "interrupted", turn["error"])
        self.assertTrue(self.sends()[-1].startswith("⏹️ 任务已中断"), self.sends()[-1])
        self.assertNotIn("Reviewer failed", self.sends()[-1])
        self.assertNotIn("re-run /review", self.sends()[-1])
        raw = Path(turn["raw_log_path"]).read_text(encoding="utf-8")
        self.assertNotIn("expected active turn id", raw)
        self.assertIn('"status": "interrupted"', raw)

    def test_codex_review_refused_shows_codex_reason(self) -> None:
        self.deliver("/new codex proj")
        (queued,) = self.deliver("/review commit rpcfail")
        self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "failed")
        self.assertIn("review/start: 模拟拒绝：审查目标无效", self.sends()[-1])

    def test_codex_review_without_its_result_says_so(self) -> None:
        self.deliver("/new codex proj")
        for text, said in (("/review noexit", "Codex 的审查结束了，但没有交回审查结果（没有收到 exitedReviewMode）。"),
                           ("/review oddshape", "Codex 的审查结束了，但交回的审查结果不是文字。"),
                           ("/review emptyreview", "Codex 的审查结束了，但交回的审查结果是空的。")):
            (queued,) = self.deliver(text)
            self.run_until_idle()
            turn = self.state.get_turn(queued.turn["id"])
            self.assertEqual(turn["status"], "failed", text)
            self.assertIn(said, self.sends()[-1])

    def test_codex_review_waits_behind_a_running_task_and_takes_no_follow_up(self) -> None:
        self.deliver("/new codex proj")
        (task,) = self.deliver("sleep 3 先做这个")
        self.executor.run_once()
        self.wait_codex_started(task.turn["id"])
        reply, queued = self.deliver("/review base sleep-main")
        self.assertIn("有任务在跑或在排队，审查排在它们后面（第 1 项），轮到时自动开始", reply.content)
        self.assertEqual(type(queued).__name__, "TurnQueued")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        self.wait_codex_started(queued.turn["id"])
        reply2, later = self.deliver("然后改一下")
        self.assertEqual(reply2.content, "正在审查，这条不追加到审查里，排在审查完成后执行。")
        self.assertEqual(type(later).__name__, "TurnQueued")
        self.run_until_idle()
        self.run_until_idle()
        review = self.state.get_turn(queued.turn["id"])
        self.assertEqual(review["status"], "done", review["error"])
        self.assertEqual(self.state.get_turn(later.turn["id"])["status"], "done")
        self.assertEqual(self.state.get_turn(later.turn["id"])["prompt"], "然后改一下")

    def wait_codex_started(self, turn_id: str) -> None:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not self.codex_runner.turn_started(turn_id):
            time.sleep(0.05)
        self.assertTrue(self.codex_runner.turn_started(turn_id), "codex turn did not start")

    def test_review_in_an_antigravity_topic_is_one_sentence(self) -> None:
        session = self.new_antigravity_session(topic="Agy topic")
        (reply,) = self.deliver("/review base main", topic="Agy topic")
        self.assertEqual(reply.content, "Antigravity 没有 Bot 能启动的自带审查；可以直接用文字让它审查，例如「审查一下还没提交的改动」。")
        self.assertEqual(self.state.queued_turns(session["id"]), [])

    def test_claude_review_text_reaches_the_cli_bare_and_its_result_is_the_answer(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("第一轮")
        self.run_until_idle()
        for text in ("/review", "/review base main", "/review 只看错误处理\n和日志"):
            (queued,) = self.deliver(text)
            self.run_until_idle()
            turn = self.state.get_turn(queued.turn["id"])
            self.assertEqual((turn["kind"], turn["status"]), ("review", "done"), turn["error"])
            self.assertEqual(turn["prompt"], text)
            self.assertTrue(turn["final_text"].startswith("审查结果：收到「" + text + "」\n\n- [P1]"), turn["final_text"])
            self.assertIn("审查结果：收到「" + text + "」", self.sends()[-1])
        cards = [call["content"] for call in self.api.calls_to("update_message")]
        self.assertTrue(any("**Claude Code · 代码审查 · 本轮进度**" in card for card in cards), cards[-1])
        self.deliver("/diff -3")
        self.run_until_idle()
        self.assertIn("第一轮", self.sends()[-1])

    def test_claude_review_is_a_turn_of_its_own_for_recap_and_rewind(self) -> None:
        from coding_wand.native_sync import chain_turns
        self.deliver("/new claude proj")
        self.deliver("第一轮")
        self.run_until_idle()
        self.deliver("/review base main")
        self.run_until_idle()
        self.deliver("/recap")
        recap = self.sends()[-1]
        self.assertIn("/code-review base main", recap)
        self.assertIn("审查结果：收到「/review base main」", recap)
        self.assertNotIn("进行中", recap)
        self.deliver("第三轮")
        self.run_until_idle()
        native = self.session()["cli_session_id"]
        chain = lambda: [t.user_text for t in chain_turns(self.runner.transcript_path(native)) if not t.tick]
        self.assertEqual(chain(), ["第一轮", "/code-review base main", "第三轮"])
        self.deliver("/rewind -1 预览")
        preview = self.sends()[-1]
        self.assertIn("**将丢掉的 1 轮**", preview)
        self.assertIn("「第三轮」", preview)
        self.assertIn("审查结果：收到「/review base main」", preview)
        self.deliver("/rewind -1")
        self.assertIn("已回退 1 轮", self.sends()[-1])
        self.assertEqual(chain(), ["第一轮", "/code-review base main"])

    def test_claude_review_waits_behind_a_running_task_and_stops(self) -> None:
        self.deliver("/new claude proj")
        (task,) = self.deliver("sleep 2 先做这个")
        self.executor.run_once()
        self.wait_active(task.turn["id"])
        reply, queued = self.deliver("/review")
        self.assertIn("有任务在跑或在排队，审查排在它们后面（第 1 项），轮到时自动开始", reply.content)
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "done")
        (review,) = self.deliver("/review sleep 30")
        self.executor.run_once()
        self.wait_active(review.turn["id"])
        reply2, later = self.deliver("然后改一下")
        self.assertEqual(reply2.content, "正在审查，这条不追加到审查里，排在审查完成后执行。")
        self.deliver("/stop")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        self.assertEqual(self.state.get_turn(review.turn["id"])["status"], "interrupted")
        self.assertTrue(any(s.startswith("⏹️ 任务已中断") for s in self.sends()))
        self.assertEqual(self.state.get_turn(later.turn["id"])["status"], "interrupted")

    def test_claude_review_in_english(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("/language en")
        (queued,) = self.deliver("/review base main")
        self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "done", turn["error"])
        self.assertTrue(turn["final_text"].startswith("审查结果：收到「/review base main」"), turn["final_text"])
        cards = [call["content"] for call in self.api.calls_to("update_message")]
        self.assertTrue(any("**Claude Code · code review" in card for card in cards), cards[-1])

    def test_review_usage_and_english(self) -> None:
        self.deliver("/new codex proj")
        (reply,) = self.deliver("/review base")
        self.assertTrue(reply.content.startswith("用法：`/review`（审查还没提交的改动）"), reply.content)
        (reply,) = self.deliver("/review commit")
        self.assertTrue(reply.content.startswith("用法："), reply.content)
        (queued,) = self.deliver("/review commit messages and error paths")
        self.run_until_idle()
        self.assertEqual(self.reviews_sent()[-1]["target"], {"type": "custom", "instructions": "commit messages and error paths"})
        self.deliver("/language en")
        (reply,) = self.deliver("/review base")
        self.assertTrue(reply.content.startswith("Usage: `/review` (the uncommitted changes)"), reply.content)
        (queued,) = self.deliver("/review")
        self.run_until_idle()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "done")
        cards = [call["content"] for call in self.api.calls_to("update_message")]
        self.assertTrue(any("**Codex · code review" in card for card in cards), cards[-1])

    def test_codex_usage_probe_joins_usage_reply(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("/usage")
        usage = self.sends()[-1]
        self.assertIn("刚刚探测", usage)
        self.assertIn("- Claude 5 小时窗口：已用 15%", usage)
        self.assertRegex(usage, r"- Codex 5 小时窗口：已用 0%，[34] 小时 \d+ 分后重置")
        self.assertRegex(usage, r"- Codex 周窗口：已用 100%，[45] 天 \d+ 小时后重置")


    def new_antigravity_session(self, topic: str = "Task one") -> dict:
        self.message_id += 1
        self.state.create_session(
            owner_user_id=USER, stream_id=STREAM, topic=topic, created_by_message_id=self.message_id,
            backend="antigravity", cwd=str(self.settings.workspace_roots[0] / "proj"),
        )
        session = self.state.resolve_session(stream_id=STREAM, topic=topic)
        assert session is not None
        return session

    def wait_agy_started(self, turn_id: str) -> None:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not self.antigravity_runner.turn_started(turn_id):
            time.sleep(0.05)
        self.assertTrue(self.antigravity_runner.turn_started(turn_id), "agy turn did not start")

    def test_a_file_the_model_cannot_open_is_said_under_the_real_error(self) -> None:
        chinese = "\n\n⚠️ 这个会话的历史里有一个文件或一段录音，模型打不开。"
        english = "\n\n⚠️ This session's history has a file or a recording in it that the model can't open."

        def answers(*messages: str) -> list[str]:
            self.deliver("/close")
            self.new_antigravity_session()
            said = []
            for message in messages:
                self.deliver(message)
                self.run_until_idle()
                said.append(self.sends()[-1])
            return said

        for said, line in [(text, chinese) for text in answers("badmedia", "再说一遍") + answers("failedmedia")] + [
                (answers("/language en", "badmedia")[1], english)]:
            real, _, rest = said.partition(line)
            self.assertIn("INVALID_ARGUMENT (code 400): Unable to process input", real)
            self.assertIn("/new antigravity [", rest)
            self.assertEqual(real.count("```") % 2, 0, said)
        for said in answers("fail", "hello"):
            self.assertNotIn("打不开", said)

    def agy_argv(self, turn_id: str) -> list[str]:
        return json.loads(Path(self.state.get_turn(turn_id)["raw_log_path"]).read_text(encoding="utf-8").splitlines()[0])["argv"]

    def agy_sent(self, turn_id: str) -> list[dict]:
        lines = Path(self.state.get_turn(turn_id)["raw_log_path"]).read_text(encoding="utf-8").splitlines()[1:]
        return [json.loads(line)["sent"] for line in lines if '"sent"' in line]

    def agy_config(self, turn_id: str) -> list[tuple[str, str]]:
        return [(m["params"]["configId"], m["params"]["value"]) for m in self.agy_sent(turn_id)
                if m.get("method") == "session/set_config_option"]

    def agy_prompts(self, turn_id: str) -> list[str]:
        return ["".join(block.get("text", "") for block in m["params"]["prompt"]) for m in self.agy_sent(turn_id)
                if m.get("method") == "session/prompt"]

    def test_an_antigravity_turn_stores_the_line_it_read_and_clears_it_when_it_reads_none(self) -> None:
        from unittest import mock
        self.new_antigravity_session()
        with mock.patch("coding_wand.antigravity_runner.context_limit_from_conversation", return_value=512_000):
            self.deliver("看看 tool hook")
            self.run_until_idle()
        session = self.session()
        self.assertEqual((session["context_used"], session["context_limit"]), (1000, 512_000))
        self.assertIn(" · 上下文 1k/512k（0%） · ", self.sends()[-1])
        with mock.patch("coding_wand.antigravity_runner.context_limit_from_conversation", return_value=None):
            self.deliver("再来")
            self.run_until_idle()
        self.assertIsNone(self.session()["context_limit"])

    def test_an_antigravity_session_runs_a_turn_and_records_account_cost_and_model(self) -> None:
        self.new_antigravity_session()
        self.antigravity_runner.pricing = Pricing(models={"default": Price(input=10, output=50, cache_read=1, cache_write=12.5)})
        (queued,) = self.deliver("看看 tool hook")
        self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "done", turn["error"])
        self.assertIn("完成：看看 tool hook", turn["final_text"])
        self.assertIn("[tool ran: echo hi]", turn["final_text"])
        self.assertEqual((turn["account"], turn["actual_model"], turn["effort"]),
                         ("antigravity", "gemini-4-argon-medium", "medium"))
        self.assertEqual((turn["cache_read_tokens"], turn["cache_write_tokens"]), (800, None))
        self.assertAlmostEqual(turn["cost_usd"], (1200 * 10 + 800 * 1 + 50 * 50) / 1_000_000)
        session = self.session()
        self.assertTrue(session["cli_session_id"])
        self.assertEqual((session["last_model"], session["last_effort"], session["context_used"]),
                         ("gemini-4-argon-medium", "medium", 1000))
        self.assertIsNotNone(self.antigravity_runner.transcript_path(session["cli_session_id"]))
        final = self.sends()[-1]
        self.assertIn("*模型 gemini-4-argon-medium · Effort medium · 权限 auto · 思考 开 · 用时 ", final)
        self.assertIn(" · 本轮估算 $0.02 · 保温 关 · 回合 ", final)
        self.assertNotIn("账号", final)
        self.assertIn("**Antigravity · 本轮进度**", self.api.calls_to("update_message")[-1]["content"])
        self.assertEqual(self.state.usage_windows(), [])
        (again,) = self.deliver("再来")
        self.run_until_idle()
        self.assertEqual(self.agy_argv(again.turn["id"])[1:3], ["acp", "--add-dir"])
        resumed = next(m for m in self.agy_sent(again.turn["id"]) if m.get("method") == "session/resume")
        self.assertEqual(resumed["params"]["sessionId"], session["cli_session_id"])
        self.assertEqual(self.agy_config(again.turn["id"]), [("model", "gemini-4-argon"), ("thought_level", "medium")])
        self.assertEqual(self.session()["cli_session_id"], session["cli_session_id"])

    def test_usage_shows_the_antigravity_block_with_its_groups_and_credits(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("/usage")
        usage = self.sends()[-1]
        self.assertIn("刚刚探测", usage)
        self.assertIn("**Antigravity** · 观测于 刚刚", usage)
        self.assertIn("- Antigravity Gemini 5 小时窗口：", usage)
        self.assertIn("- Antigravity Gemini 周窗口：已用 0%", usage)
        self.assertIn("- Antigravity Argon 周窗口：已用 0%", usage)
        self.assertIn("- Gemini Models：Models within this group: Gemini Flash, Gemini Pro", usage)
        self.assertIn("- 剩余 credits 0", usage)
        self.assertIn("Antigravity 每次都实时读 `agy -p /usage`", usage)
        rows = {(r["account"], r["name"]) for r in self.state.usage_windows() if r["name"].startswith("antigravity_")}
        self.assertEqual(rows, {("antigravity", f"antigravity_{bucket}")
                                for bucket in ("gemini-5h", "gemini-weekly", "3p-5h", "3p-weekly", "gemini-argon-wtu-weekly")})
        self.assertFalse(usage_is_fresh([r for r in self.state.usage_windows() if r["name"].startswith("antigravity_")],
                                        active="login", now=time.time()))

    def test_usage_forgets_an_antigravity_window_the_read_no_longer_lists(self) -> None:
        self.deliver("/new claude proj")
        self.state.record_usage(model=None, account="antigravity",
                                windows={"antigravity_retired-weekly": {"utilization": 0.4, "resetsAt": 1}})
        self.state.record_usage(model=None, account="login",
                                windows={"seven_day": {"utilization": 0.2, "resetsAt": int(time.time()) + 3600}})
        self.deliver("/usage")
        usage = self.sends()[-1]
        self.assertNotIn("retired", usage)
        names = {row["name"] for row in self.state.usage_windows()}
        self.assertNotIn("antigravity_retired-weekly", names)
        self.assertIn("antigravity_gemini-weekly", names)
        self.assertIn("seven_day", names)
        self.state.record_usage(model=None, account="antigravity",
                                windows={"antigravity_retired-weekly": {"utilization": 0.4, "resetsAt": 1}})
        from unittest import mock
        with mock.patch.object(self.antigravity_runner, "probe_usage", side_effect=RuntimeError("no network")):
            self.deliver("/usage")
        self.assertIn("antigravity_retired-weekly", {row["name"] for row in self.state.usage_windows()})
        def read_without_one_figure():
            self.antigravity_runner.last_status = {"groups": [], "credits": None,
                                                   "listed": ["antigravity_gemini-5h", "antigravity_gemini-weekly"]}
            return None, {"antigravity_gemini-weekly": {"utilization": 0.5, "resetsAt": None}}
        with mock.patch.object(self.antigravity_runner, "probe_usage", side_effect=read_without_one_figure):
            self.deliver("/usage")
        names = {row["name"] for row in self.state.usage_windows()}
        self.assertIn("antigravity_gemini-5h", names)
        self.assertNotIn("antigravity_retired-weekly", names)
        self.assertNotIn("antigravity_3p-weekly", names)

    def test_an_antigravity_window_that_never_started_says_so(self) -> None:
        line = format_usage([{"account": "antigravity", "name": "antigravity_3p-5h", "utilization": 0.0, "resets_at": None,
                              "model": None, "observed_at": None}], source="x")
        self.assertIn("- Antigravity Claude/GPT 5 小时窗口：未开始计时", line)

    def test_upgrade_antigravity_runs_agy_update_and_the_audit_includes_agy(self) -> None:
        audited: list[tuple] = []
        self.handler._audit_cli = lambda *bins: audited.append(bins) or "参数审计通过：\n```text\n0 missing\n```"
        self.handler(UpgradeRequested(stream_id=STREAM, topic="Task one", backend="antigravity"))
        self.assertIn(f"开始升级 antigravity（当前 1.5.3）：`{FAKE_AGY} update`", self.sends()[-2])
        self.assertIn("✅ antigravity 升级完成：1.5.3 → 1.5.3。", self.sends()[-1])
        self.assertIn("版本号没变", self.sends()[-1])
        self.assertEqual(audited, [(str(FAKE), str(FAKE_CODEX), str(FAKE_AGY))])
        from coding_wand import executor as executor_module
        import subprocess
        seen: list[list[str]] = []
        original = executor_module.subprocess.run
        executor_module.subprocess.run = lambda args, **kwargs: (
            seen.append(list(args)) or subprocess.CompletedProcess(args, 0, "0 missing\n", ""))
        self.addCleanup(setattr, executor_module.subprocess, "run", original)
        verdict = ExecutorActionHandler._audit_cli(str(FAKE), str(FAKE_CODEX), str(FAKE_AGY))
        self.assertIn("参数审计通过", verdict)
        self.assertEqual(seen[0][seen[0].index("--agy") + 1], str(FAKE_AGY))
        self.assertEqual(seen[0][seen[0].index("--codex") + 1], str(FAKE_CODEX))
        ExecutorActionHandler._audit_cli(str(FAKE), None, None)
        self.assertNotIn("--agy", seen[1])

    def test_fork_rewind_and_restore_are_refused_on_an_antigravity_session(self) -> None:
        self.new_antigravity_session()
        self.deliver("第一轮")
        self.run_until_idle()
        before = self.session()
        refusal = "Antigravity 不支持分叉、回退和文件恢复：它没有复制或截断会话的接口，也没有文件备份。"
        for command in ("/fork", "/fork -1", "/fork 新话题", "/rewind -1", "/rewind -1 预览"):
            self.deliver(command)
            self.assertEqual(self.sends()[-1], refusal, command)
        self.handler(RestoreRequested(session=self.session(), back=1))
        self.assertEqual(self.sends()[-1], refusal)
        self.assertEqual(self.session()["cli_session_id"], before["cli_session_id"])
        self.assertIsNone(self.state.resolve_session(stream_id=STREAM, topic="新话题"))

    def test_a_manual_antigravity_session_is_not_asked_for_permission_to_be_answered(self) -> None:
        self.offer_commands()
        self.new_antigravity_session()
        self.deliver("/permission manual")
        (queued,) = self.deliver("tool zcbsay")
        self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "done", turn["error"])
        self.assertIn("tool ran: agent-say 答：在跑命令", turn["final_text"])
        self.assertEqual([s for s in self.sends() if "请求权限" in s], [])
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答**\n\n在跑命令"])
        self.assertIn("权限 manual", self.sends()[-1])

    def test_antigravity_permission_manual_asks_in_the_topic_and_a_refusal_reaches_the_tool(self) -> None:
        self.new_antigravity_session()
        (done,) = self.deliver("/permission manual")
        self.assertIn("好的，本会话从下一轮起用 manual", done.content)
        (queued,) = self.deliver("tool hook")
        self.executor.run_once()
        asked = self.wait_for_send("🔐 **Antigravity 请求权限：run_command** · Run echo hi")
        self.assertIn("```text\necho hi\n```", asked)
        self.assertIn("回复 `允许` 或 `拒绝`", asked)
        (answer,) = self.deliver("拒绝，先别")
        self.assertEqual(type(answer).__name__, "TurnInput")
        self.wait_for_send("已拒绝：run_command `echo hi`。")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "done", turn["error"])
        self.assertIn("[tool denied: The user declined this action and said: 先别]", turn["final_text"])
        self.assertNotIn("被拒绝的操作", turn["final_text"])
        self.assertIn("权限 manual", self.sends()[-1])
        (allowed,) = self.deliver("tool hook")
        self.executor.run_once()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and sum("🔐 **Antigravity 请求权限" in s for s in self.sends()) < 2:
            time.sleep(0.05)
        self.assertEqual(sum("🔐 **Antigravity 请求权限" in s for s in self.sends()), 2, self.sends()[-3:])
        self.deliver("允许")
        self.wait_for_send("已允许：run_command `echo hi`。")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        self.assertIn("[tool ran: echo hi]", self.state.get_turn(allowed.turn["id"])["final_text"])
        (forever,) = self.deliver("tool hook")
        self.executor.run_once()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and sum("🔐 **Antigravity 请求权限" in s for s in self.sends()) < 3:
            time.sleep(0.05)
        self.deliver("永久允许")
        reply = self.wait_for_send("已允许：run_command `echo hi`。这个请求没有可记住的规则，只放行这一次。")
        self.assertNotIn("Claude 只对命令给规则", reply)
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        self.assertIn("[tool ran: echo hi]", self.state.get_turn(forever.turn["id"])["final_text"])

    def test_compact_on_an_antigravity_session_completes(self) -> None:
        self.new_antigravity_session()
        self.deliver("记住 42")
        self.run_until_idle()
        (compact,) = self.deliver("/compact")
        self.run_until_idle()
        self.assertTrue(self.sends()[-1].startswith("✅ 会话上下文已压缩"), self.sends()[-1])
        self.assertEqual(self.state.get_turn(compact.turn["id"])["status"], "done")
        transcript = self.antigravity_runner.transcript_path(self.session()["cli_session_id"]).read_text(encoding="utf-8")
        self.assertIn('"type": "CHECKPOINT"', transcript)
        self.assertIn("# Resuming from a compaction", transcript)

    def test_a_message_mid_turn_is_handed_to_the_antigravity_turn(self) -> None:
        self.new_antigravity_session()
        (queued,) = self.deliver("sleep 3 请慢一点")
        self.executor.run_once()
        self.wait_agy_started(queued.turn["id"])
        (action,) = self.deliver("追加要求")
        self.assertEqual(type(action).__name__, "TurnInput")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        self.assertIn("已收到，交给当前任务；模型做完手头这一步后读到，读到时这条消息上会出现 📖。", self.sends())
        self.assertIn(f"+book:{action.input['source_message_id']}", self.api.reactions())
        final = self.state.get_turn(queued.turn["id"])["final_text"]
        self.assertTrue(final.startswith("完成：追加要求"), final)
        self.assertNotIn("完成：sleep 3", final)

    def test_antigravity_posts_the_text_after_a_follow_up_is_read(self) -> None:
        for echo in (True, False):
            if not echo:
                original = self.antigravity_runner.build_env
                self.antigravity_runner.build_env = lambda: {**original(), "FAKE_AGY_NO_ECHO": "1"}
            topic = f"agy {echo}"
            self.new_antigravity_session(topic)
            before = len(self.midturn_posts())
            (queued,) = self.deliver("sleep 2", topic=topic)
            self.executor.run_once()
            self.wait_agy_started(queued.turn["id"])
            self.deliver("write 一下", topic=topic)
            self.assertTrue(self.executor.wait_idle(20))
            self.executor.run_once()
            turn = self.state.get_turn(queued.turn["id"])
            self.assertEqual(turn["status"], "done", turn["error"])
            self.assertIn("完成：write 一下", turn["final_text"])
            self.assertEqual(self.midturn_posts()[before:], ["💬 **中途回答「write 一下」**\n\n看过了。"], echo)
            (queued,) = self.deliver("sleep 2", topic=topic)
            self.executor.run_once()
            self.wait_agy_started(queued.turn["id"])
            self.deliver("追加要求", topic=topic)
            self.assertTrue(self.executor.wait_idle(20))
            self.executor.run_once()
            self.assertTrue(self.state.get_turn(queued.turn["id"])["final_text"].startswith("完成：追加要求"))
            self.assertEqual(self.midturn_posts()[before + 1:], [], echo)

    def test_antigravity_is_reminded_once_and_its_marked_answer_posted(self) -> None:
        for echo in (True, False):
            if not echo:
                original = self.antigravity_runner.build_env
                self.antigravity_runner.build_env = lambda: {**original(), "FAKE_AGY_NO_ECHO": "1"}
            topic = f"agy remind {echo}"
            self.new_antigravity_session(topic)
            before, books = len(self.midturn_posts()), len([r for r in self.api.reactions() if r.startswith("+book:")])
            (queued,) = self.deliver("sleep 2", topic=topic)
            self.executor.run_once()
            self.wait_agy_started(queued.turn["id"])
            self.deliver("tool awaitnext 一下", topic=topic)
            self.assertTrue(self.executor.wait_idle(20))
            self.executor.run_once()
            turn = self.state.get_turn(queued.turn["id"])
            self.assertEqual(turn["status"], "done", turn["error"])
            self.assertTrue(turn["final_text"].endswith("完成：提醒之后"), turn["final_text"])
            self.assertNotIn("⚠️", turn["final_text"])
            self.assertEqual(self.midturn_posts()[before:], ["💬 **中途回答「tool awaitnext 一下」**\n\n在跑命令。"], echo)
            reminders = [m for m in self.agy_sent(queued.turn["id"]) if m.get("method") == "session/prompt"
                         and unanswered_note("zh") in json.dumps(m, ensure_ascii=False)]
            self.assertEqual(len(reminders), 1, echo)
            self.assertEqual(len([r for r in self.api.reactions() if r.startswith("+book:")]) - books, 1, echo)
            self.assertEqual(len(self.state.turn_inputs_for(queued.turn["id"])), 1)
            self.assertFalse([m for m in self.sends() if "你读到了用户刚才的消息" in m])

    def test_agent_say_works_on_codex_and_antigravity_and_is_no_step_that_brings_a_reminder(self) -> None:
        self.offer_commands()
        self.deliver("/new codex proj")
        (queued,) = self.deliver("steersay sleep 2")
        self.executor.run_once()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not self.codex_runner.turn_started(queued.turn["id"]):
            time.sleep(0.05)
        self.deliver("跑到哪了")
        self.assertTrue(self.executor.wait_idle(30))
        self.executor.run_once()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "done", turn["error"])
        self.assertIn("[say 0]", turn["final_text"])
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「跑到哪了」**\n\n跑到哪了"])
        self.assertNotIn("你读到了用户刚才的消息", turn["final_text"])
        for word in ("preface", "prefacefinal"):
            before = len(self.midturn_posts())
            (queued,) = self.deliver(f"steersay {word} sleep 2")
            self.executor.run_once()
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and not self.codex_runner.turn_started(queued.turn["id"]):
                time.sleep(0.05)
            self.deliver("现在呢")
            self.assertTrue(self.executor.wait_idle(30))
            self.executor.run_once()
            turn = self.state.get_turn(queued.turn["id"])
            self.assertEqual(turn["status"], "done", turn["error"])
            self.assertIn("[say 0]", turn["final_text"])
            self.assertEqual(self.midturn_posts()[before:], ["💬 **中途回答「现在呢」**\n\n现在呢"], word)
            self.assertIn("我用 agent-say 回复用户。", self.card_texts(), word)
        for echo in (True, False):
            if not echo:
                original = self.antigravity_runner.build_env
                self.antigravity_runner.build_env = lambda: {**original(), "FAKE_AGY_NO_ECHO": "1"}
            topic = f"agy say {echo}"
            self.new_antigravity_session(topic)
            before = len(self.midturn_posts())
            (queued,) = self.deliver("sleep 2", topic=topic)
            self.executor.run_once()
            self.wait_agy_started(queued.turn["id"])
            self.deliver("tool zcbsay 一下", topic=topic)
            self.assertTrue(self.executor.wait_idle(30))
            self.executor.run_once()
            turn = self.state.get_turn(queued.turn["id"])
            self.assertEqual(turn["status"], "done", turn["error"])
            self.assertIn("tool ran: agent-say 答：在跑命令", turn["final_text"])
            self.assertEqual(self.midturn_posts()[before:], ["💬 **中途回答「tool zcbsay 一下」**\n\n在跑命令"], echo)
            prompts = [m for m in self.agy_sent(queued.turn["id"]) if m.get("method") == "session/prompt"]
            self.assertEqual(len(prompts), 2, echo)
            (queued,) = self.deliver("sleep 2", topic=topic)
            self.executor.run_once()
            self.wait_agy_started(queued.turn["id"])
            self.deliver("tool zcbsay preface 一下", topic=topic)
            self.assertTrue(self.executor.wait_idle(30))
            self.executor.run_once()
            turn = self.state.get_turn(queued.turn["id"])
            self.assertEqual(turn["status"], "done", turn["error"])
            self.assertEqual(self.midturn_posts()[before + 1:], ["💬 **中途回答「tool zcbsay preface 一下」**\n\n在跑命令"], echo)
            self.assertIn("我用 agent-say 回复用户。", self.card_texts(), echo)

    def test_agent_say_among_other_commands_brings_no_reminder_on_codex(self) -> None:
        self.offer_commands()
        self.deliver("/new codex proj")
        (queued,) = self.deliver("steersay chained sleep 2")
        self.executor.run_once()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not self.codex_runner.turn_started(queued.turn["id"]):
            time.sleep(0.05)
        self.deliver("跑到哪了")
        self.assertTrue(self.executor.wait_idle(30))
        self.executor.run_once()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "done", turn["error"])
        self.assertIn("[say 0]", turn["final_text"])
        self.assertEqual(self.midturn_posts(), ["💬 **中途回答「跑到哪了」**\n\n跑到哪了"])
        self.assertNotIn("你读到了用户刚才的消息", turn["final_text"])

    def test_agent_say_among_other_commands_brings_no_reminder_on_antigravity(self) -> None:
        self.offer_commands()
        topic = "agy say chained"
        self.new_antigravity_session(topic)
        before = len(self.midturn_posts())
        (queued,) = self.deliver("sleep 2", topic=topic)
        self.executor.run_once()
        self.wait_agy_started(queued.turn["id"])
        self.deliver("tool zcbsay chained 一下", topic=topic)
        self.assertTrue(self.executor.wait_idle(30))
        self.executor.run_once()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "done", turn["error"])
        self.assertIn("tool ran: agent-say 答：在跑命令; true", turn["final_text"])
        self.assertEqual(self.midturn_posts()[before:], ["💬 **中途回答「tool zcbsay chained 一下」**\n\n在跑命令"])
        prompts = [m for m in self.agy_sent(queued.turn["id"]) if m.get("method") == "session/prompt"]
        self.assertEqual(len(prompts), 2)

    def test_the_final_reply_points_at_a_mid_turn_answer_instead_of_repeating_it(self) -> None:
        from coding_wand.executor import ANSWER_SEPARATOR as sep, without_repeats
        pointer = "（这一段已在上面的「💬 中途回答」里发过。）"
        with i18n.use("zh"):
            self.assertEqual(without_repeats("甲" + sep + "乙", ["甲"]), pointer + sep + "乙")
            self.assertEqual(without_repeats("甲" + sep + "乙" + sep + "丙", [" 乙\n"]), "甲" + sep + pointer + sep + "丙")
            self.assertEqual(without_repeats("甲" + sep + "甲" + sep + "乙", ["甲"]), pointer + sep + "甲" + sep + "乙")
            self.assertEqual(without_repeats("甲", ["甲"]), "甲")
            self.assertEqual(without_repeats("甲" + sep + "乙", ["甲", "乙"]), "甲" + sep + "乙")
            self.assertEqual(without_repeats("甲乙" + sep + "丙", ["甲"]), "甲乙" + sep + "丙")
            self.assertEqual(without_repeats("甲" + sep + "乙", ["别的", ""]), "甲" + sep + "乙")

    def test_after_a_question_no_unmarked_text_answers_the_steer(self) -> None:
        self.deliver("/new codex proj")
        (queued,) = self.deliver("steerwork steerask plain sleep 2")
        self.executor.run_once()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not self.codex_runner.turn_started(queued.turn["id"]):
            time.sleep(0.05)
        self.deliver("跑一下测试")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "done", turn["error"])
        self.assertIn("全跑还是只跑改过的？", "\n".join(self.sends()))
        self.assertIn("回：跑一下测试", self.card_texts())
        self.assertEqual(self.midturn_posts(), [])
        self.assertIn("补充：跑一下测试", turn["final_text"])
        self.assertNotIn("你读到了用户刚才的消息", turn["final_text"])

    def test_codex_posts_the_text_after_a_steer_is_read(self) -> None:
        self.deliver("/new codex proj")
        for prompt, said in (("steerwork sleep 2", ["💬 **中途回答「进度如何」**\n\n进度如何"]),
                             ("sleep 2", [])):
            before = len(self.midturn_posts())
            (queued,) = self.deliver(prompt)
            self.executor.run_once()
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and not self.codex_runner.turn_started(queued.turn["id"]):
                time.sleep(0.05)
            self.assertTrue(self.codex_runner.turn_started(queued.turn["id"]), "codex turn did not start")
            self.deliver("进度如何")
            self.assertTrue(self.executor.wait_idle(20))
            self.executor.run_once()
            turn = self.state.get_turn(queued.turn["id"])
            self.assertEqual(turn["status"], "done", turn["error"])
            self.assertIn("补充：进度如何", turn["final_text"])
            self.assertEqual(self.midturn_posts()[before:], said, prompt)
        self.assertIn("先说一句。", self.card_texts())

    def test_pictures_reach_antigravity_as_image_blocks(self) -> None:
        self.new_antigravity_session()
        self.uploads["/user_uploads/2/ab/x/shot.png"] = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
            b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef\x00\x00\x00\x00IEND\xaeB`\x82")
        self.deliver("[shot.png](/user_uploads/2/ab/x/shot.png)")
        (queued,) = self.deliver("看看这张图 sleep 2")
        self.executor.run_once()
        self.wait_agy_started(queued.turn["id"])
        self.uploads["/user_uploads/2/ab/x/two.jpg"] = b"\xff\xd8\xff fake"
        self.deliver("[two.jpg](/user_uploads/2/ab/x/two.jpg)")
        self.deliver("还有这张")
        self.assertTrue(self.executor.wait_idle(20))
        self.executor.run_once()
        transcript = self.antigravity_runner.transcript_path(self.session()["cli_session_id"]).read_text(encoding="utf-8")
        steps = [json.loads(line) for line in transcript.splitlines() if line.strip()]
        said = [step["content"] for step in steps if step.get("type") == "USER_INPUT"]
        self.assertEqual(len(said), 3, said)
        self.assertTrue(all("随消息附带的图片（已作为图片直接附上，不必再打开；路径供引用或改动文件时用）：" in text for text in said[:2]), said)
        self.assertEqual([bool(step.get("media")) for step in steps if step.get("type") == "USER_INPUT"], [True, True, False])
        self.assertIn("shot.png", said[0])
        self.assertNotIn("two.jpg", said[0])
        self.assertIn("（这条消息只有附件，没有文字。）", said[1])
        self.assertIn("two.jpg", said[1])
        self.assertIn("还有这张", said[2])
        self.assertNotIn("随消息附带的图片", said[2])

    def test_a_stored_keepalive_on_an_antigravity_session_gets_no_tick(self) -> None:
        self.new_antigravity_session()
        self.deliver("tool hook")
        self.run_until_idle()
        session_id = self.session()["id"]
        self.state.update_session(session_id, keepalive_on=1)
        sent = len(self.sends())
        self.wide_window()
        self.run_keepalive()
        self.assertEqual(self.ticks_of(session_id), [])
        self.assertEqual(self.state.get_session(session_id)["keepalive_on"], 0)
        self.assertEqual(len(self.sends()), sent)

    def test_a_keepalive_tick_on_an_antigravity_session_is_judged_by_its_hit_ratio(self) -> None:
        self.patch_keepalive(UNAVAILABLE={})
        self.new_antigravity_session()
        self.deliver("tool hook")
        self.run_until_idle()
        session_id = self.session()["id"]
        self.deliver("/keepalive on")
        self.wide_window()
        self.run_keepalive()
        ticks = self.ticks_of(session_id)
        self.assertEqual(len(ticks), 1)
        tick = self.state.get_turn(ticks[0]["id"])
        self.assertEqual(tick["status"], "done", tick["error"])
        self.assertEqual((tick["cache_read_tokens"], tick["cache_write_tokens"], tick["account"]), (800, None, "antigravity"))
        card = self.tick_result()
        self.assertIn("🌡️ **保温** · 共 1 次", card)
        self.assertIn("命中 800", card)
        self.assertEqual(tick["cache_input_tokens"], 1000)
        self.assertNotIn("新写", card)
        self.assertIn("命中 800 · 未缓存 200", card)
        session = self.state.get_session(session_id)
        self.assertTrue(session["keepalive_on"])
        self.assertIsNone(session["keepalive_paused"])
        self.assertEqual(self.agy_config(tick["id"]), [("model", "gemini-4-argon"), ("thought_level", "medium")])

    def test_effort_on_an_antigravity_session_takes_full_ids_and_the_catalogue_default(self) -> None:
        session = self.new_antigravity_session()
        self.deliver("/effort")
        self.assertIn("Gemini 4 Argon 支持的 Effort：`medium`、`high`、`low`", self.sends()[-1])
        self.deliver("/effort low")
        self.assertIn("下一条任务起使用 Effort `low`", self.sends()[-1])
        (first,) = self.deliver("你好")
        self.run_until_idle()
        self.assertEqual(self.agy_config(first.turn["id"]), [("thought_level", "low")])
        self.deliver("/effort auto")
        self.deliver("tool hook")
        self.run_until_idle()
        self.assertEqual(self.session()["last_model"], "gemini-4-argon-medium")
        self.deliver("/effort")
        self.assertIn("Gemini 4 Argon (Medium) 支持的 Effort：`medium`、`high`、`low`", self.sends()[-1])
        self.deliver("/effort high")
        self.assertIn("下一条任务起使用 Effort `high`", self.sends()[-1])
        (again,) = self.deliver("再来")
        self.run_until_idle()
        self.assertEqual(self.agy_config(again.turn["id"]), [("model", "gemini-4-argon"), ("thought_level", "high")])
        self.assertEqual(self.state.get_turn(again.turn["id"])["status"], "done")
        self.assertEqual(self.session()["last_model"], "gemini-4-argon-high")
        self.deliver("/effort xhigh")
        self.assertIn("Gemini 4 Argon (High) 不支持 `xhigh`。可选：`medium`、`high`、`low`", self.sends()[-1])
        self.deliver("/model gemini-3.8-flash-low")
        self.deliver("/effort high")
        self.assertIn("下一条任务起使用 Effort `high`", self.sends()[-1])
        self.assertEqual(self.state.get_session(session["id"])["effort_override"], "high")

    def test_orchestrator_runs_in_a_session_with_a_pinned_effort_and_keeps_its_own_name(self) -> None:
        session = self.new_antigravity_session()
        self.deliver("/effort high")
        self.deliver("/model")
        self.assertIn("- `gemini-pro-orchestrator-g1-pro`：Orchestrator (Argon) · 不支持 Effort（先做计划，再把活分给几个 worker", self.sends()[-1])
        self.deliver("/model gemini-pro-orchestrator-g1-pro")
        self.deliver("/effort low")
        self.assertIn("Orchestrator (Argon) 不分档位，没有 Effort 可设", self.sends()[-1])
        self.assertEqual(self.state.get_session(session["id"])["effort_override"], "high")
        (turn,) = self.deliver("workers 2")
        self.run_until_idle()
        record = self.state.get_turn(turn.turn["id"])
        self.assertEqual(record["status"], "done", record["error"])
        self.assertEqual(self.agy_config(turn.turn["id"]), [("model", "gemini-pro-orchestrator-g1-pro")])
        self.assertEqual(self.session()["last_model"], "gemini-pro-orchestrator-g1-pro")
        final = self.sends()[-1]
        self.assertIn("All 2 worker(s) reported", final)
        self.assertIn("子 agent 2（已汇报 2 · Writer 1、Writer 2 · gemini-flash-worker-agy）", final)
        self.deliver("/status")
        self.assertIn("（先做计划，再把活分给几个 worker 去做", self.sends()[-1])

    def test_compact_with_a_model_on_an_antigravity_session_passes_model_and_effort_to_agy(self) -> None:
        self.new_antigravity_session()
        self.deliver("记住 42")
        self.run_until_idle()
        self.deliver("/effort low")
        (compact,) = self.deliver("/compact gemini-3.8-flash force")
        self.run_until_idle()
        turn = self.state.get_turn(compact.turn["id"])
        self.assertEqual(turn["status"], "done", turn["error"])
        self.assertEqual(self.agy_prompts(compact.turn["id"]), ["/compact"])
        self.assertEqual(self.agy_config(compact.turn["id"]),
                         [("model", "gemini-3.8-flash"), ("thought_level", "low")])
        final = self.sends()[-1]
        self.assertTrue(final.startswith("✅ 会话上下文已压缩"), final)
        self.assertIn("本轮单独用了 `gemini-3.8-flash`", final)
        self.assertIsNone(self.session()["model_override"])
        (plain,) = self.deliver("/compact")
        self.run_until_idle()
        self.assertEqual(self.agy_config(plain.turn["id"])[0], ("model", "gemini-4-argon"))

    def test_usage_names_an_antigravity_probe_failure_in_one_line(self) -> None:
        import subprocess

        def not_signed_in():
            raise RuntimeError("agy -p /usage failed: Please sign in\n  visit https://accounts.example\n  to continue")

        self.antigravity_runner.probe_usage = not_signed_in
        self.deliver("/new claude proj")
        self.deliver("/usage")
        usage = self.sends()[-1]
        head = usage.splitlines()[0]
        self.assertIn("Antigravity 未登录或不可用：agy -p /usage failed: Please sign in visit https://accounts.example to continue", head)
        self.assertNotIn("RuntimeError", usage)
        self.assertNotIn("**Antigravity**", usage)
        self.assertIn("- Codex 5 小时窗口：", usage)

        def timed_out():
            raise subprocess.TimeoutExpired(cmd="agy -p /usage", timeout=60)

        self.antigravity_runner.probe_usage = timed_out
        self.deliver("/usage")
        self.assertIn("Antigravity 未登录或不可用：Command 'agy -p /usage' timed out after 60 seconds", self.sends()[-1].splitlines()[0])

    def test_antigravity_model_list_shows_bases_and_still_takes_a_full_id(self) -> None:
        self.new_antigravity_session()
        self.deliver("/model")
        listing = self.sends()[-1]
        self.assertIn("- `gemini-4-argon`：", listing)
        self.assertNotIn("- `gemini-4-argon-high`", listing)
        self.assertNotIn(" → ", listing)
        self.assertIn("也可以写带档位的全名（如 `gemini-4-argon-medium`），等于同时选模型和 Effort。", listing)
        self.deliver("/model gemini-4-argon-high")
        self.assertEqual(self.session()["model_override"], "gemini-4-argon-high")
        self.deliver("/model nope")
        self.assertNotIn("gemini-4-argon-high", self.sends()[-1])
        self.assertIn("`gemini-4-argon`", self.sends()[-1])

    def test_a_full_antigravity_id_replaces_an_effort_pinned_earlier(self) -> None:
        session = self.new_antigravity_session()
        self.deliver("/effort low")
        self.deliver("/model gemini-4-argon-high")
        reply = self.sends()[-1]
        self.assertIn("下一条任务起使用模型 `gemini-4-argon-high`", reply)
        self.assertIn("这个名字自带档位：本会话原先固定的 Effort `low` 已改为 `high`。", reply)
        self.assertEqual(self.state.get_session(session["id"])["effort_override"], "high")
        (turn,) = self.deliver("你好")
        self.run_until_idle()
        self.assertEqual(self.agy_config(turn.turn["id"]), [("model", "gemini-4-argon"), ("thought_level", "high")])
        self.deliver("/effort medium")
        (again,) = self.deliver("再来")
        self.run_until_idle()
        self.assertEqual(self.agy_config(again.turn["id"]), [("model", "gemini-4-argon"), ("thought_level", "medium")])
        self.deliver("/model gemini-4-argon-medium")
        self.assertNotIn("自带档位", self.sends()[-1])
        self.deliver("/model gemini-4-argon")
        self.assertNotIn("自带档位", self.sends()[-1])
        self.assertEqual(self.state.get_session(session["id"])["effort_override"], "medium")
        self.deliver("/effort auto")
        self.deliver("/model gemini-4-argon-low")
        self.assertNotIn("自带档位", self.sends()[-1])
        self.assertIsNone(self.state.get_session(session["id"])["effort_override"])

    def test_keepalive_on_an_antigravity_session_pinned_to_a_base_is_not_a_model_change(self) -> None:
        self.patch_keepalive(UNAVAILABLE={})
        self.new_antigravity_session()
        self.deliver("/model gemini-4-argon")
        self.deliver("tool hook")
        self.run_until_idle()
        session_id = self.session()["id"]
        self.assertEqual(self.session()["last_model"], "gemini-4-argon-medium")
        self.assertIsNone(self.executor.cache_change(self.state.keepalive_view(session_id)))
        self.deliver("/keepalive on")
        self.wide_window()
        self.run_keepalive()
        ticks = self.ticks_of(session_id)
        self.assertEqual(len(ticks), 1)
        tick = self.state.get_turn(ticks[0]["id"])
        self.assertEqual(tick["status"], "done", tick["error"])
        self.assertIsNone(self.state.get_session(session_id)["keepalive_paused"])
        self.assertNotIn("模型已从", "\n".join(self.sends()))
        self.assertNotIn("保温实际跑在", self.tick_result())
        self.deliver("/model gemini-3.8-flash")
        self.assertEqual(self.executor.cache_change(self.state.keepalive_view(session_id)),
                         "模型已从 `gemini-4-argon` 改为 `gemini-3.8-flash`")

    def test_a_keepalive_tick_that_ran_a_tool_pauses_an_antigravity_session(self) -> None:
        self.patch_keepalive(UNAVAILABLE={})
        self.new_antigravity_session()
        self.deliver("tool hook")
        self.run_until_idle()
        session_id = self.session()["id"]
        self.deliver("/keepalive on")
        self.wide_window()
        self.patch_keepalive(PROMPT="保温 tick：tool 只回复一个字「在」。")
        self.run_keepalive()
        ticks = self.ticks_of(session_id)
        self.assertEqual(len(ticks), 1)
        tick = self.state.get_turn(ticks[0]["id"])
        self.assertEqual(tick["status"], "done", tick["error"])
        paused = self.state.get_session(session_id)["keepalive_paused"] or ""
        self.assertRegex(paused, r"保温回复不是最小应答（跑了 [2-9] 轮，多半调用了工具）")

    def test_keepalive_ticks_an_antigravity_session_whose_turns_never_named_a_model(self) -> None:
        self.patch_keepalive(UNAVAILABLE={})
        self.new_antigravity_session()
        (queued,) = self.deliver("你好")
        self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "done", turn["error"])
        self.assertEqual(turn["actual_model"], "gemini-4-argon")
        session_id = self.session()["id"]
        self.deliver("/keepalive on")
        self.wide_window()
        self.run_keepalive()
        ticks = self.ticks_of(session_id)
        self.assertEqual(len(ticks), 1)
        tick = self.state.get_turn(ticks[0]["id"])
        self.assertEqual(tick["status"], "done", tick["error"])
        self.assertIsNone(self.state.get_session(session_id)["keepalive_paused"])

    def test_usage_keeps_the_names_agy_gives_its_buckets(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("/usage")
        names = self.antigravity_runner.last_status.get("labels")
        self.assertEqual(names["antigravity_gemini-5h"], {"label": "Five Hour Limit Remaining", "group": "Gemini Models"})
        self.assertEqual(names["antigravity_gemini-argon-wtu-weekly"], {"label": "Gemini 4 Argon Weekly Limit", "group": "Gemini 4 Argon"})

    def test_an_antigravity_turn_mid_tool_in_the_terminal_counts_as_in_progress(self) -> None:
        from test_native_sync import agy_step, agy_user
        session = self.new_antigravity_session()
        cid = "0a1b2c3d-1111-4222-8333-444455556666"
        path = Path(self.temporary.name) / "agy" / "brain" / cid / ".system_generated" / "logs" / "transcript_full.jsonl"
        path.parent.mkdir(parents=True)
        pending = [agy_user(0, "终端里让它跑个命令"),
                   agy_step(1, "PLANNER_RESPONSE", tool_calls=[{"name": "run_command", "args": {"CommandLine": "sleep 30"}}])]
        path.write_text("\n".join(pending) + "\n", encoding="utf-8")
        self.state.update_session(session["id"], cli_session_id=cid)
        age = self.executor._ide_turn_in_progress(self.session(), cid)
        self.assertIsInstance(age, int)
        self.assertLess(age, 60)
        (queued,) = self.deliver("再做点别的")
        self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual(turn["status"], "failed")
        self.assertIn("终端侧正在同一会话中对话", turn["error"])
        self.assertNotIn("VS Code", turn["error"])
        path.write_text("\n".join(pending + [agy_step(2, "GENERIC", "out"), agy_step(3, "PLANNER_RESPONSE", "好了")]) + "\n", encoding="utf-8")
        self.assertIsNone(self.executor._ide_turn_in_progress(self.session(), cid))

    def test_a_record_no_reader_can_read_does_not_stop_the_turn_from_starting(self) -> None:
        from unittest import mock
        from coding_wand import executor as executor_module
        session = self.new_antigravity_session()
        cid = "0a1b2c3d-1111-4222-8333-444455556667"
        path = Path(self.temporary.name) / "agy" / "brain" / cid / ".system_generated" / "logs" / "transcript_full.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text("{}\n", encoding="utf-8")
        self.state.update_session(session["id"], cli_session_id=cid)
        with mock.patch.object(executor_module, "snapshot_of", side_effect=TypeError("a shape no reader knows")), \
                self.assertLogs(executor_module.log, "WARNING"):
            self.assertIsNone(self.executor._ide_turn_in_progress(self.session(), cid))

    def test_usage_reset_spends_one_credit_only_when_a_window_is_exhausted(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("/usage")
        self.assertIn("- 限额重置券：3 张（每张可同时重置 5 小时和周窗口）", self.sends()[-1])
        self.assertIn("- Codex 周窗口：已用 100%", self.handler.usage_now())
        self.deliver("/usage reset")
        reply = self.sends()[-1]
        self.assertTrue(reply.startswith("✅ 已兑换 1 张限额重置券，窗口已重置。"), reply)
        self.assertIn("- Codex 周窗口：已用 0%", reply)
        self.assertIn("- 限额重置券：2 张", reply)
        asked = self.handler.usage_now()
        self.assertIn("- Codex 周窗口：已用 0%", asked)
        self.assertIn("- 限额重置券：2 张", asked)
        self.deliver("/usage reset")
        self.assertEqual(self.sends()[-1], "Codex 还没触顶，重置券留着——触顶后再发 `/usage reset`。")
        self.deliver("/usage credits")
        self.assertEqual(self.sends()[-1], "`/usage` 只接受一个参数 `reset`（兑换 Codex 限额重置券）。")

    def test_a_garbled_login_expiry_leaves_usage_and_its_reset_receipt_intact(self) -> None:
        import json as _json
        from coding_wand import usage_api
        self.deliver("/new claude proj")
        accounts = self.settings.claude_accounts_dir
        (accounts / "a").mkdir(parents=True, exist_ok=True)
        credentials = accounts / "a" / ".credentials.json"
        self.state.record_usage(model=None, windows={"five_hour": {"utilization": 0.1, "resets_at": None}}, account="a")
        for index, value in enumerate((float("nan"), float("inf"), 1e30)):
            with self.subTest(value=value):
                credentials.write_text(_json.dumps({"claudeAiOauth": {"accessToken": "sk-ant-oat01-x", "refreshTokenExpiresAt": value}}))
                self.assertIsNone(usage_api.login_expiry(accounts / "a"))
                before = len(self.sends())
                with self.assertNoLogs("coding_wand.executor", level="ERROR"):
                    self.deliver("/usage reset" if index == 0 else "/usage")
                    self.executor._login_checked = None
                    self.executor.login_expiry_due()
                self.assertEqual(len(self.sends()), before + 1)
                reply = self.sends()[-1]
                if index == 0:
                    self.assertTrue(reply.startswith("✅ 已兑换 1 张限额重置券，窗口已重置。"), reply)
                self.assertIn("Claude 账号 `a`", reply)
                self.assertNotIn("登录到期", reply)
                self.assertNotIn("登录已于", reply)
        credentials.write_text(_json.dumps({"claudeAiOauth": {"refreshTokenExpiresAt": 4102444801000}}))
        self.assertIsNone(usage_api.login_expiry(accounts / "a"))
        credentials.write_text(_json.dumps({"claudeAiOauth": {"refreshTokenExpiresAt": 4102444800000}}))
        self.assertEqual(usage_api.login_expiry(accounts / "a"), 4102444800.0)
        from coding_wand.executor import _login_when
        for value in (float("nan"), float("inf"), 1e30):
            self.assertIsNone(_login_when(value))
        self.assertNotIn("登录", format_usage([{"name": "five_hour", "utilization": 0.1, "resets_at": None, "model": None, "account": "a"}],
                                              source="x", active="a", login_expiries={"a": float("nan")}).split("\n\n")[1])

    def test_long_result_is_chunked_by_outbox_delivery(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("give me long output")
        self.run_until_idle()
        finals = [s for s in self.sends() if s.startswith("xxxx")]
        self.assertEqual(len(finals), 3)
        self.assertGreaterEqual(sum(len(s) for s in finals), 25000)


    def turn_with_log(self, prompt: str, records: list, *, topic: str = "Task one") -> dict:
        (queued,) = self.deliver(prompt, topic=topic)
        self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        assert turn is not None and turn["status"] == "done", turn
        Path(turn["raw_log_path"]).write_text(
            "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records), encoding="utf-8")
        return turn

    def claude_edit(self, name: str, before: str, after: str, *, use_id: str = "e1") -> list:
        path = str(Path(self.session()["cwd"]) / name)
        hunk = {"oldStart": 1, "oldLines": 1, "newStart": 1, "newLines": 1, "lines": [f"-{before}", f"+{after}"]}
        return [
            {"type": "assistant", "parent_tool_use_id": None, "message": {"content": [
                {"type": "tool_use", "id": use_id, "name": "Edit", "input": {"file_path": path}}]}},
            {"type": "user", "parent_tool_use_id": None, "message": {"content": [
                {"type": "tool_result", "tool_use_id": use_id, "content": "ok"}]},
             "tool_use_result": {"filePath": path, "originalFile": before + "\n", "oldString": before, "newString": after,
                                 "structuredPatch": [hunk], "userModified": False, "replaceAll": False}},
        ]

    @staticmethod
    def bash(use_id: str) -> dict:
        return {"type": "assistant", "parent_tool_use_id": None, "message": {"content": [
            {"type": "tool_use", "id": use_id, "name": "Bash", "input": {"command": "make"}}]}}

    @staticmethod
    def fenced_lines(message: str) -> tuple[list[str], list[str], bool]:
        inside, outside, stack = [], [], []
        for line in message.split("\n"):
            stripped = line.strip()
            run = len(stripped) - len(stripped.lstrip("`"))
            if stack and run >= stack[-1] and stripped == "`" * run:
                stack.pop()
                continue
            if run >= 3 and not line.startswith("    "):
                stack.append(run)
                continue
            (inside if stack else outside).append(line)
        return inside, outside, not stack

    def test_diff_lists_the_files_and_folds_the_diff_into_one_message(self) -> None:
        self.deliver("/new claude proj")
        records = self.claude_edit("notes.txt", "old line", "new ```fenced``` line")
        records[1]["tool_use_result"]["originalFile"] = " @**all** context\nold line\n"
        records[1]["tool_use_result"]["structuredPatch"][0].update(
            oldStart=1, oldLines=2, lines=["  @**all** context", "-old line", "+new ```fenced``` line"])
        self.turn_with_log("改一下笔记", [*records, self.bash("b1"), self.bash("b2")])
        before = len(self.sends())
        self.deliver("/diff")
        self.assertEqual(len(self.sends()), before + 1)
        reply = self.sends()[-1]
        self.assertTrue(reply.startswith("**这一轮的改动**（"), reply)
        self.assertIn("：1 个文件，+1 −1 行", reply.split("\n")[0])
        self.assertIn("**你**：改一下笔记", reply)
        self.assertIn("`notes.txt` +1 −1", reply)
        inside, outside, closed = self.fenced_lines(reply)
        self.assertTrue(closed)
        self.assertIn("+new ```fenced``` line", inside)
        self.assertIn("  @**all** context", inside)
        self.assertFalse(any("@**all**" in line for line in outside))
        self.assertEqual(sum(1 for line in reply.split("\n") if "spoiler" in line), 1)
        self.assertTrue(reply.endswith("这一轮还跑了 2 条命令，命令改的文件不在内；要看全部改动，可以让模型跑 `git diff`。"), reply)
        self.assertEqual(self.api.calls_to("upload_file"), [])

    def test_diff_minus_n_counts_the_tasks_that_ran(self) -> None:
        self.deliver("/new claude proj")
        self.turn_with_log("第一轮", self.claude_edit("a.txt", "one", "two"))
        self.turn_with_log("第二轮", [])
        self.turn_with_log("第三轮", [])
        self.deliver("没跑的一轮")
        self.deliver("/stop")
        self.deliver("/diff -2")
        reply = self.sends()[-1]
        self.assertIn("**你**：第一轮", reply)
        self.assertIn("`a.txt` +1 −1", reply)
        self.deliver("/diff")
        self.assertIn("**你**：第三轮", self.sends()[-1])
        self.assertIn("：没有用编辑工具改过文件。", self.sends()[-1])
        self.assertTrue(self.sends()[-1].endswith("列的是编辑工具做的改动。"), self.sends()[-1])
        self.deliver("/diff -3")
        self.assertEqual(self.sends()[-1], "往前最多能看 2 轮（保温和压缩不算）。")
        (usage,) = self.deliver("/diff 预览")
        self.assertIn("用法：`/diff`", usage.content)

    def test_diff_before_any_finished_task_and_after_the_log_is_pruned(self) -> None:
        (unbound,) = self.deliver("/diff")
        self.assertTrue(unbound.content.startswith("当前话题未绑定会话"), unbound.content)
        self.deliver("/new claude proj")
        self.deliver("/diff")
        self.assertEqual(self.sends()[-1], "这个会话还没有跑完的任务。")
        turn = self.turn_with_log("会被清掉的一轮", self.claude_edit("a.txt", "one", "two"))
        Path(turn["raw_log_path"]).unlink()
        self.deliver("/diff")
        reply = self.sends()[-1]
        self.assertIn("这一轮的原始记录已经不在了（只保留 30 天），列不出改动。", reply)
        self.assertIn("**你**：会被清掉的一轮", reply)

    def test_a_long_diff_goes_up_as_one_file(self) -> None:
        self.deliver("/new claude proj")
        turn = self.turn_with_log("写个长文件", self.claude_edit("long.txt", "x" * 4000, "y" * 4000))
        self.deliver("/diff")
        reply = self.sends()[-1]
        self.assertEqual(self.api.calls_to("upload_file"), [{"name": f"diff-{turn['id'][:8]}.txt"}])
        self.assertIn("改动内容较长，放在文件里：[x.txt](/user_uploads/1/ab/x.txt)", reply)
        self.assertIn("`long.txt` +1 −1", reply)
        self.assertNotIn("spoiler", reply)
        from coding_wand import executor
        self.addCleanup(setattr, executor, "DIFF_UPLOAD_BYTES", executor.DIFF_UPLOAD_BYTES)
        executor.DIFF_UPLOAD_BYTES = 2048
        self.deliver("/diff")
        self.assertIn("改动内容有 8 KB，太大，不上传，只列文件。", self.sends()[-1])
        self.assertEqual(len(self.api.calls_to("upload_file")), 1)

    def test_a_reply_that_would_not_fit_one_message_uploads_the_diff(self) -> None:
        self.deliver("/new claude proj")
        self.turn_with_log("改一点", self.claude_edit("mid.txt", "x" * 1200, "y" * 1200))
        self.deliver("/diff")
        self.assertIn("spoiler", self.sends()[-1])
        self.assertEqual(self.api.calls_to("upload_file"), [])
        self.addCleanup(setattr, self.transport, "max_message_length", self.transport.max_message_length)
        self.transport.max_message_length = 2800
        before = len(self.sends())
        self.deliver("/diff")
        self.assertEqual(len(self.sends()), before + 1)
        self.assertNotIn("spoiler", self.sends()[-1])
        self.assertEqual(len(self.api.calls_to("upload_file")), 1)

    def test_diff_never_sends_the_content_of_a_credentials_file(self) -> None:
        self.deliver("/new claude proj")
        secret = "SECRET-VALUE-2030"
        records = self.claude_edit(".env", "KEY=old", f"KEY={secret}")
        records += self.claude_edit("long.txt", "x" * 4000, "y" * 4000, use_id="e2")
        self.turn_with_log("改配置", records)
        uploaded: list[str] = []
        real_upload = self.transport.upload_text
        self.transport.upload_text = lambda name, text: (uploaded.append(text), real_upload(name, text))[1]
        self.deliver("/diff")
        reply = self.sends()[-1]
        self.assertIn("`.env` +1 −1（内容不显示）", reply)
        self.assertEqual(len(uploaded), 1)
        self.assertTrue(all(secret not in text for text in [*self.sends(), *uploaded]))

    def test_diff_answers_while_another_turn_runs(self) -> None:
        self.deliver("/new claude proj")
        self.turn_with_log("先改好", self.claude_edit("a.txt", "one", "two"))
        (running,) = self.deliver("sleep 3")
        self.executor.run_once()
        self.wait_active(running.turn["id"])
        self.deliver("/diff")
        reply = self.sends()[-1]
        self.assertIn("**你**：先改好", reply)
        self.assertIn("`a.txt` +1 −1", reply)
        self.run_until_idle()

    def test_diff_in_an_english_session(self) -> None:
        self.deliver("/new claude proj")
        self.deliver("/language en")
        self.turn_with_log("edit it", self.claude_edit("notes.txt", "old", "new"))
        self.deliver("/diff")
        reply = self.sends()[-1]
        self.assertTrue(reply.startswith("**Changes in this turn** ("), reply)
        self.assertIn(": files 1, lines +1 −1", reply.split("\n")[0])
        self.assertIn("The diff (5 lines)", reply)
        self.assertTrue(reply.endswith("These are the changes made with the edit tools."), reply)

    def test_diff_reads_each_back_ends_log(self) -> None:
        self.deliver("/new codex proj", topic="Codex")
        diff = "diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-one\n+ONE\n"
        self.turn_with_log("codex 改", [
            {"method": "turn/diff/updated", "params": {"threadId": "t", "turnId": "u", "diff": diff[:60]}},
            {"method": "turn/diff/updated", "params": {"threadId": "t", "turnId": "u", "diff": diff}},
            {"method": "item/completed", "params": {"item": {"type": "commandExecution", "id": "c1"}}},
        ], topic="Codex")
        self.deliver("/diff", topic="Codex")
        self.assertIn("`a.txt` +1 −1", self.sends()[-1])
        self.assertIn("-one\n+ONE\n", self.sends()[-1])
        self.assertIn("这一轮还跑了 1 条命令", self.sends()[-1])

        self.deliver("/new agy proj", topic="Agy")
        cwd = self.state.resolve_session(stream_id=STREAM, topic="Agy")["cwd"]
        self.turn_with_log("agy 改", [{"received": {"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": "s", "update": {"sessionUpdate": "tool_call_update", "toolCallId": "c", "status": "completed",
                                         "kind": "edit", "content": [{"type": "diff", "path": str(Path(cwd) / "b.txt"),
                                                                      "newText": "made\n"}]}}}}], topic="Agy")
        self.deliver("/diff", topic="Agy")
        self.assertIn("`b.txt` +1 −0", self.sends()[-1])
        self.assertIn("--- /dev/null\n+++ b/b.txt\n@@ -0,0 +1 @@\n+made\n", self.sends()[-1])

        self.deliver("/new claude proj")
        path = str(Path(self.session()["cwd"]) / "c.txt")
        records = []
        for n in range(2):
            records += [
                {"type": "assistant", "parent_tool_use_id": "agent", "message": {"content": [
                    {"type": "tool_use", "id": f"s{n}", "name": "Edit",
                     "input": {"file_path": path, "old_string": f"a{n}", "new_string": f"b{n}"}}]}},
                {"type": "user", "parent_tool_use_id": "agent", "message": {"content": [
                    {"type": "tool_result", "tool_use_id": f"s{n}", "content": "ok"}]}, "tool_use_result": None}]
        self.turn_with_log("子 agent 改", records)
        self.deliver("/diff")
        reply = self.sends()[-1]
        self.assertIn("：1 个文件，+2 −2 行", reply.split("\n")[0])
        self.assertIn("`c.txt` +2 −2（子 agent 改的，按片段计）", reply)
        self.assertIn("子 agent 的改动只有片段", reply)

class NoClaudeTests(unittest.TestCase):

    deliver = ExecutorTests.deliver
    run_until_idle = ExecutorTests.run_until_idle
    sends = ExecutorTests.sends
    session = ExecutorTests.session
    new_antigravity_session = ExecutorTests.new_antigravity_session

    def setUp(self) -> None:
        ExecutorTests.setUp(self)
        self.build(codex=True, antigravity=False)

    def build(self, *, codex: bool, antigravity: bool) -> None:
        self.executor = TurnExecutor(
            settings=self.settings, state=self.state, transport=self.transport,
            attachments=AttachmentFetcher(state=self.state, transport=self.transport),
            codex_runner=self.codex_runner if codex else None,
            antigravity_runner=self.antigravity_runner if antigravity else None,
        )
        self.handler.executor = self.executor
        self.ingress = Ingress(
            settings=self.settings, state=self.state,
            policy=AccessPolicy(self.settings.allowed_user_ids, self.settings.allowed_stream_ids),
            private_stream_ids=frozenset({STREAM}), bot_user_ids=frozenset({BOT}),
            resolve_model=self.handler.resolve_model, available_backends=frozenset(self.executor.runners),
        )

    def test_only_codex_runs_a_turn_and_claude_is_refused(self) -> None:
        self.assertNotIn("claude", self.executor.runners)
        self.deliver("/new claude proj")
        self.assertEqual(self.sends()[-1], "这台机器没有启用 Claude Code，可用的是：`codex`。")
        self.deliver("/new codex proj")
        (queued,) = self.deliver("hello")
        self.run_until_idle()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "done")

    def test_only_antigravity_runs_a_turn(self) -> None:
        self.build(codex=False, antigravity=True)
        self.deliver("/new codex proj")
        self.assertEqual(self.sends()[-1], "这台机器没有启用 Codex，可用的是：`antigravity`。")
        self.deliver("/new agy proj")
        (queued,) = self.deliver("看看 tool hook")
        self.run_until_idle()
        self.assertEqual(self.state.get_turn(queued.turn["id"])["status"], "done")

    def test_an_old_claude_session_fails_its_task_in_words(self) -> None:
        self.message_id += 1
        self.state.create_session(owner_user_id=USER, stream_id=STREAM, topic="Task one", created_by_message_id=self.message_id,
                                  backend="claude", cwd=str(self.settings.workspace_roots[0] / "proj"))
        (queued,) = self.deliver("hello")
        self.run_until_idle()
        turn = self.state.get_turn(queued.turn["id"])
        self.assertEqual((turn["status"], turn["error"]),
                         ("failed", "claude 后端未配置（本机没有可执行的 claude CLI），此任务未执行。"))

    def test_usage_has_no_claude_block_and_codex_has_its_header(self) -> None:
        self.state.record_usage(model=None, windows={"five_hour": {"utilization": 0.1, "resets_at": None}}, account="login")
        self.handler._usage_from_api = lambda *a, **k: self.fail("Claude's account API read without Claude")
        self.deliver("/usage")
        usage = self.sends()[-1]
        self.assertNotIn("Claude", usage)
        self.assertNotIn("暂无数据", usage)
        self.assertIn("\n\n**Codex**", usage)
        self.assertIn("- Codex 5 小时窗口：", usage)
        self.assertTrue(usage.endswith("\n\n*Codex 每次都实时读 `account/rateLimits/read`（只读，从不消耗重置券）。*"), usage)
        self.assertNotIn("Antigravity", usage)

    def test_upgrade_codex_audits_only_the_clis_that_are_here(self) -> None:
        audited: list[tuple] = []
        self.handler._audit_cli = lambda *bins: audited.append(bins) or "参数审计通过：\n```text\n0 missing\n```"
        from unittest import mock
        with mock.patch.dict(os.environ, {"FAKE_CODEX_HOME": str(self.settings.codex_home)}):
            self.handler(UpgradeRequested(stream_id=STREAM, topic="Task one", backend="codex"))
        self.assertIn("✅ codex 升级完成：codex-cli 0.999.0 (fake)", self.sends()[-1])
        self.assertEqual(audited, [(None, str(FAKE_CODEX), None)])
        from coding_wand import executor as executor_module
        import subprocess
        seen: list[list[str]] = []
        original = executor_module.subprocess.run
        executor_module.subprocess.run = lambda args, **kwargs: (
            seen.append(list(args)) or subprocess.CompletedProcess(args, 0, "0 missing\n", ""))
        self.addCleanup(setattr, executor_module.subprocess, "run", original)
        ExecutorActionHandler._audit_cli(None, str(FAKE_CODEX), None)
        self.assertNotIn("--claude", seen[0])
        self.assertEqual(seen[0][seen[0].index("--codex") + 1], str(FAKE_CODEX))

    def test_no_login_expiry_notice_without_claude(self) -> None:
        import json as _json
        home = self.settings.claude_home
        home.mkdir(parents=True, exist_ok=True)
        ends = time.time() + 3600
        (home / ".credentials.json").write_text(_json.dumps({"claudeAiOauth": {"refreshTokenExpiresAt": int(ends * 1000)}}))
        self.executor.login_expiry_due()
        self.executor.run_once()
        self.assertEqual(self.sends(), [])


class AuditCliSkipTests(unittest.TestCase):
    def test_a_cli_that_is_not_installed_is_skipped_not_failed(self) -> None:
        import subprocess
        script = Path(__file__).resolve().parent.parent / "tools" / "audit_cli.py"
        with tempfile.TemporaryDirectory() as temporary:
            missing = str(Path(temporary) / "missing")
            done = subprocess.run([sys.executable, str(script), "--claude", missing, "--codex", missing, "--agy", missing],
                                  capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.splitlines()[-3:], [
            "Claude: not installed, skipped", "Codex: not installed, skipped", "Antigravity: not installed, skipped"])


class RefusalTests(unittest.TestCase):

    REFUSED = {"result": "error", "msg": "Unable to render message", "code": "BAD_REQUEST"}

    def setUp(self) -> None:
        self.api = FakeApi()
        self.sleeps: list[float] = []
        self.out = ServerOutboundTransport(ServerTransport(self.api, sleep=self.sleeps.append))

    def sends(self) -> list[str]:
        return [request["content"] for request in self.api.calls_to("send_message")]

    def test_a_refusal_is_tried_again_before_anything_else(self) -> None:
        self.api.queue("send_message", self.REFUSED)
        self.out.execute("send_message", {"stream_id": STREAM, "topic": "t", "content": "长答案"})
        self.assertEqual(self.sends(), ["长答案", "长答案"])
        self.assertEqual(self.sleeps, [5.0])
        self.assertEqual(self.api.calls_to("upload_file"), [])

    def test_a_refused_result_goes_up_as_a_file(self) -> None:
        self.api.queue("send_message", self.REFUSED, self.REFUSED, self.REFUSED)
        self.out.execute("send_message", {"stream_id": STREAM, "topic": "t", "content": "长答案"})
        self.assertEqual(self.sends(), [
            "长答案", "长答案", "长答案",
            "⚠️ 服务器拒收了这条消息（BAD_REQUEST: Unable to render message），全文作为文件附上：[x.txt](/user_uploads/1/ab/x.txt)",
        ])
        self.assertEqual(self.sleeps, [5.0, 15.0])
        self.assertEqual(self.api.calls_to("upload_file"), [{"name": "message.md"}])

    def test_if_the_file_fails_too_the_topic_is_still_told(self) -> None:
        self.api.queue("send_message", self.REFUSED, self.REFUSED, self.REFUSED)
        self.api.queue("upload_file", self.REFUSED)
        self.out.execute("send_message", {"stream_id": STREAM, "topic": "t", "content": "长答案"})
        self.assertEqual(self.sends()[-1], "⚠️ 服务器拒收了这条消息（BAD_REQUEST: Unable to render message），全文没能送达。")

    def test_a_server_or_login_error_is_still_retried(self) -> None:
        for answer in ({"result": "http-error", "msg": "Unexpected error from the server", "status_code": 502},
                       {"result": "error", "msg": "Invalid API key", "code": "INVALID_API_KEY"}):
            self.api.queue("send_message", answer)
            with self.assertRaises(ServerApiError):
                self.out.execute("send_message", {"stream_id": STREAM, "topic": "t", "content": "答案"})
        self.assertEqual(self.api.calls_to("upload_file"), [])

    def test_a_refused_edit_or_picture_is_given_up(self) -> None:
        self.api.queue("update_message", self.REFUSED)
        self.assertEqual(self.out.execute("update_message", {"message_id": 7, "content": "x"}), "7")
        with tempfile.TemporaryDirectory() as folder:
            picture = Path(folder) / "a.png"
            picture.write_bytes(b"\x89PNG")
            self.api.queue("upload_file", self.REFUSED)
            self.out.execute("upload_file", {
                "stream_id": STREAM, "topic": "t", "paths": [str(picture)], "captions": ["`a.png`"],
            })
        self.assertEqual(self.sends(), ["`a.png`：服务器拒收（BAD_REQUEST: Unable to render message），未上传"])

    def test_each_way_an_upload_fails(self) -> None:
        html = {"result": "http-error", "msg": "Unexpected answer from the server"}
        empty = {"result": "error", "code": "BAD_REQUEST", "msg": "The file arrived empty (0 bytes); nothing was stored", "status_code": 400}
        ways = (([empty], True), ([{**html, "status_code": 413}], True), ([{**html, "status_code": 301}], True),
                ([{**html, "status_code": 502}] * 3, False),
                ([{"result": "connection-error", "msg": "the upload used up its 640 s"}], False))
        with tempfile.TemporaryDirectory() as folder:
            picture = Path(folder) / "a.png"
            picture.write_bytes(b"\x89PNG")
            for answers, never in ways:
                with self.subTest(answers[0]):
                    batch = {"stream_id": STREAM, "topic": "t", "paths": [str(picture)], "captions": ["`a.png`"]}
                    self.api.calls.clear()
                    self.api.queue("upload_file", *answers)
                    if never:
                        self.out.execute("upload_file", batch)
                        (said,) = self.sends()
                        self.assertTrue(said.startswith("`a.png`：服务器拒收（") and said.endswith("），未上传"), said)
                        self.assertIn(answers[0]["msg"], said)
                    else:
                        with self.assertRaises(ServerApiError):
                            self.out.execute("upload_file", batch)
                        self.assertEqual(self.sends(), [])
                    self.assertEqual(len(self.api.calls_to("upload_file")), len(answers))
                    self.api.calls.clear()
                    self.api.queue("upload_file", *answers)
                    with self.assertLogs("coding_wand.executor", "ERROR"):
                        self.out.execute("send_message", {
                            "stream_id": STREAM, "topic": "t", "content": "见 [图](zcb-upload:0)。", "uploads": [str(picture)]})
                    why = ("服务器拒收，文件超过服务器的上传上限；拆小再发" if answers[0].get("status_code") == 413
                           else "上传失败；可用 `/send` 取")
                    self.assertEqual(self.sends(), [f"见 图（{why}）。"])


    def test_a_picture_that_cannot_go_up_does_not_silence_its_topic(self) -> None:
        def day(status: int) -> tuple[list[str], int]:
            self.api.calls.clear()
            self.api.upload_file = lambda file: {"result": "http-error", "msg": "x", "status_code": status}
            with tempfile.TemporaryDirectory() as folder:
                picture = Path(folder) / "a.png"
                picture.write_bytes(b"\x89PNG")
                state = StateStore(Path(folder) / "state.sqlite3")
                state.initialize()
                outbox, now = DurableOutbox(state), datetime(2026, 9, 1, tzinfo=timezone.utc)
                dispatcher = OutboxDispatcher(outbox, self.out)
                outbox.enqueue(idempotency_key="picture", operation="upload_file", now=now, payload={
                    "stream_id": STREAM, "topic": "t", "paths": [str(picture)], "captions": ["`a.png`"]})
                outbox.enqueue(idempotency_key="answer", operation="send_message", now=now,
                               payload={"stream_id": STREAM, "topic": "t", "content": "the next answer"})
                for hour in range(24):
                    for files in (True, False):
                        dispatcher.dispatch_once(lease_owner="w", now=now + timedelta(hours=hour), files=files)
                return self.sends(), int(outbox.get(1)["attempts"])

        self.assertEqual(day(413), (["`a.png`：服务器拒收（http-error: x），未上传", "the next answer"], 1))
        for status in (401, 429, 502):
            self.assertEqual(day(status), (["`a.png`（上传失败；可用 `/send` 取）", "the next answer"], 3), status)

    def test_a_file_the_line_cannot_carry_is_given_up_on_its_row_s_third_try(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            big, small = Path(folder) / "big.pdf", Path(folder) / "small.png"
            big.write_bytes(b"%PDF made up")
            small.write_bytes(b"\x89PNG")
            answer = self.api.upload_file

            def upload_file(file):
                if file.name.endswith("big.pdf"):
                    return {"result": "connection-error", "msg": "the upload used up its 1800 s"}
                return answer(file)

            self.api.upload_file = upload_file
            state = StateStore(Path(folder) / "state.sqlite3")
            state.initialize()
            outbox, now = DurableOutbox(state), datetime(2026, 12, 26, tzinfo=timezone.utc)
            dispatcher = OutboxDispatcher(outbox, self.out)

            def put(key: str, operation: str, topic: str, **payload: object) -> None:
                outbox.enqueue(idempotency_key=key, operation=operation, now=now,
                               payload={"stream_id": STREAM, "topic": topic, **payload})

            put("upload:t1", "upload_file", "Ada", paths=[str(big), str(small)], captions=["`big.pdf`", "`small.png`"])
            put("final:t2", "send_message", "Ada", content="second answer")
            put("final:t3", "send_message", "Ben", content="another topic")
            said = []
            for hour in range(4):
                for files in (True, False):
                    while dispatcher.dispatch_once(lease_owner="w", now=now + timedelta(hours=hour), files=files) != "idle":
                        pass
                said.append(len(self.sends()))
            self.assertEqual(said, [1, 1, 3, 3], "Ben at once; Ada's two on the third try of her files")
            self.assertEqual(self.sends()[0], "another topic")
            self.assertIn("`big.pdf`（上传失败；可用 `/send` 取）", self.sends()[1])
            self.assertIn("(/user_uploads/", self.sends()[1], "the file that did go up is there")
            self.assertEqual(self.sends()[2], "second answer")

    def test_a_note_server_will_not_render_does_not_keep_its_file_from_going_out(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            picture = Path(folder) / "a.png"
            picture.write_bytes(b"\x89PNG")
            self.api.queue("send_message", self.REFUSED, self.REFUSED, self.REFUSED)
            self.out.execute("upload_file", {
                "stream_id": STREAM, "topic": "t", "paths": [str(picture)], "captions": ["a note\n`a.png`"]})
        self.assertIn("全文作为文件附上", self.sends()[-1])


class FileLaneTests(unittest.TestCase):

    deliver = ExecutorTests.deliver
    sends = ExecutorTests.sends

    def setUp(self) -> None:
        ExecutorTests.setUp(self)
        self.executor.poll_seconds = 0.1
        self.addCleanup(self.executor.shutdown)
        self.gate, self.began = threading.Event(), threading.Event()
        self.addCleanup(self.gate.set)
        self.sent_files: list[bytes] = []
        answer = self.api.upload_file

        def upload_file(file):
            self.began.set()
            self.assertTrue(self.gate.wait(60))
            self.sent_files.append(file.read())
            return answer(file)

        self.api.upload_file = upload_file
        self.picture = self.settings.workspace_roots[0] / "proj" / "p.png"
        self.picture.write_bytes(b"\x89PNG made up")

    def put(self, key: str, topic: str, content: str, *, linked: bool = False, **payload: object) -> None:
        self.executor.outbox.enqueue(idempotency_key=key, operation="send_message", payload={
            "stream_id": STREAM, "topic": topic, "content": content, **({"uploads": [str(self.picture)]} if linked else {}),
            **payload})
        self.executor.wake()

    def until(self, what: Callable[[], bool], why: str) -> None:
        deadline = time.monotonic() + 30
        while not what():
            self.assertLess(time.monotonic(), deadline, f"{why}; sent: {self.sends()}")
            time.sleep(0.02)

    def begin(self) -> None:
        self.executor.start()
        self.put("a1", "A", "see [p](zcb-upload:0)", linked=True)
        self.assertTrue(self.began.wait(30))

    def test_another_topic_waits_neither_with_its_answer_nor_with_its_task(self) -> None:
        self.deliver("/new claude proj")
        self.begin()
        self.put("a2", "A", "A's next answer")
        self.put("b1", "B", "B's answer")
        (queued,) = self.deliver("hello")
        self.until(lambda: "B's answer" in self.sends(), "B's answer")
        self.until(lambda: self.state.get_turn(queued.turn["id"])["status"] == "done", "the task ran to its end")
        self.assertFalse(self.gate.is_set())
        self.assertEqual([text for text in self.sends() if "A's" in text or "see" in text], [], "A keeps its order")
        self.gate.set()
        self.until(lambda: "A's next answer" in self.sends(), "A goes on")
        self.assertEqual([text for text in self.sends() if "A's" in text or "see" in text],
                         ["see [p](/user_uploads/1/ab/x.txt)", "A's next answer"])

    def test_an_armed_restart_and_the_command_wait_for_an_upload(self) -> None:
        from coding_wand import pending_restart

        fired: list[int] = []
        self.handler.request_restart = lambda: fired.append(1)
        self.deliver("/new claude proj")
        self.begin()
        self.assertTrue(self.executor.uploading())
        self.executor.restart_idle_seconds = 0
        self.deliver("/restart")
        self.assertIn("还有文件在上传", self.sends()[-1])
        self.assertIsNotNone(pending_restart.read(self.settings.state_dir))
        self.executor.request_restart = lambda: fired.append(2)
        time.sleep(1)
        self.assertEqual(fired, [])
        self.gate.set()
        self.until(lambda: fired == [2], "the restart, once the file is out")
        self.assertIn("see [p](/user_uploads/1/ab/x.txt)", self.sends())

    def test_a_send_at_its_upload_holds_a_restart(self) -> None:
        self.handler.inline = False
        self.deliver("/new claude proj")
        self.deliver("/send p.png")
        self.assertTrue(self.began.wait(30))
        self.assertTrue(self.executor.held_sessions())
        self.gate.set()
        self.until(lambda: not self.executor.held_sessions(), "the hold ends with the upload")

    def test_a_file_a_stop_cuts_is_sent_whole_by_the_next_process(self) -> None:
        self.begin()
        started = time.monotonic()
        self.executor.shutdown(timeout=0.5)
        self.assertLess(time.monotonic() - started, 5, "a stop does not wait for the upload")
        row = self.executor.outbox.get(1)
        self.assertEqual((row["status"], row["attempts"]), ("sending", 1))
        api, sent = FakeApi(), []
        answer = api.upload_file
        api.upload_file = lambda file: sent.append(file.read()) or answer(file)
        after = OutboxDispatcher(DurableOutbox(self.state), ServerOutboundTransport(ServerTransport(api, sleep=lambda _: None)))
        now = datetime.now(timezone.utc)
        self.assertEqual(after.dispatch_once(lease_owner="next", files=True, now=now), "idle", "the lease holds a minute")
        self.assertEqual(after.dispatch_once(lease_owner="next", files=True, now=now + timedelta(seconds=61)), "sent")
        self.assertEqual(sent, [self.picture.read_bytes()])
        self.assertEqual([call["content"] for call in api.calls_to("send_message")], ["see [p](/user_uploads/1/ab/x.txt)"])

    def test_the_answer_s_link_to_a_file_sent_before_it_is_one_upload(self) -> None:
        snapshot = self.settings.workspace_roots[0] / "snap.png"
        snapshot.write_bytes(self.picture.read_bytes())
        info = os.stat(self.picture)
        self.executor.start()
        self.executor.outbox.enqueue(idempotency_key="send", operation="upload_file", payload={
            "stream_id": STREAM, "topic": "A", "paths": [str(snapshot)], "captions": ["`p.png`"],
            "aliases": [[os.path.realpath(self.picture), info.st_size, info.st_mtime_ns]]})
        self.put("a1", "A", "see [p](zcb-upload:0)", linked=True)
        self.assertTrue(self.began.wait(30))
        self.gate.set()
        self.until(lambda: "see [p](/user_uploads/1/ab/x.txt)" in self.sends(), "the answer")
        self.assertEqual(len(self.sent_files), 1)


class FormatUsageTests(unittest.TestCase):
    def test_model_scoped_weekly_window_is_named_after_the_model(self) -> None:
        rows = [
            {"name": "five_hour", "utilization": 0.30, "resets_at": 1788969000, "model": "claude-haiku-4-5-20251001"},
            {"name": "seven_day", "utilization": 0.50, "resets_at": 1788976800, "model": "claude-haiku-4-5-20251001"},
            {"name": "seven_day_overage_included", "utilization": 0.80, "resets_at": 1788976800, "model": "claude-fable-5-1"},
            {"name": "codex_7d", "utilization": 0.06, "resets_at": 1789462800, "model": "codex"},
        ]
        text = format_usage(rows, source="刚刚探测", now=1788960000)
        self.assertIn("- Claude 7 天窗口（全部模型）：已用 50%", text)
        self.assertIn("- Claude 7 天窗口（Fable 专属）：已用 80%", text)
        self.assertNotIn("overage", text)
        self.assertLess(text.index("Fable 专属"), text.index("Codex 周窗口"))
        self.assertIn("Claude 7 天窗口（该模型 专属）", format_usage(
            [{"name": "seven_day_overage_included", "utilization": 0.5, "resets_at": None, "model": None}], source="x"))
        self.assertNotIn("Claude 账号", text)

    def test_a_login_expiry_is_a_line_of_its_accounts_block(self) -> None:
        from datetime import datetime
        rows = [{"name": "five_hour", "utilization": 0.3, "resets_at": None, "model": None, "account": "a"},
                {"name": "five_hour", "utilization": 0.2, "resets_at": None, "model": None, "account": "b"}]
        ends = 1788960000 + 5 * 86400
        when = datetime.fromtimestamp(ends).astimezone().strftime("%m-%d %H:%M %Z")
        text = format_usage(rows, source="x", active="a", known=["login", "a", "b"], now=1788960000,
                            login_expiries={"a": ends})
        a_block, b_block = (block for block in text.split("\n\n") if block.startswith("**Claude 账号"))
        self.assertTrue(a_block.endswith(f"- 登录到期：{when}"), a_block)
        self.assertNotIn("登录", b_block)
        flat = format_usage([{**rows[0], "account": "login"}], source="x", now=1788960000,
                            login_expiries={"login": ends})
        self.assertIn(f"已用 30%，重置时间未知\n- 登录到期：{when}", flat)
        self.assertNotIn("登录到期", format_usage(rows, source="x", now=1788960000))
        with i18n.use("en"):
            self.assertIn(f"- login expires: {when}", format_usage(rows, source="x", active="a", now=1788960000,
                                                                   login_expiries={"a": ends}))

    def test_the_footnote_explains_only_the_backends_this_bot_has(self) -> None:
        rows = [{"name": "five_hour", "utilization": 0.3, "resets_at": None, "model": None, "account": "login"}]
        claude = "*Claude 的数字来自该账号最近一次任务返回的 rate_limit 事件，"
        codex = "Codex 每次都实时读 `account/rateLimits/read`（只读，从不消耗重置券）"
        agy = "Antigravity 每次都实时读 `agy -p /usage`（不占额度）"
        alone = format_usage(rows, source="x", now=1788960000, others=()).split("\n\n")[-1]
        self.assertTrue(alone.startswith(claude) and alone.endswith("跑过它之后才出现。*"), alone)
        self.assertNotRegex(alone, "Codex|Antigravity")
        self.assertTrue(format_usage(rows, source="x", now=1788960000, others=["codex"]).endswith(f"才出现；{codex}。*"))
        self.assertTrue(format_usage(rows, source="x", now=1788960000).endswith(f"才出现；{codex}；{agy}。*"))
        self.assertTrue(format_usage(rows, source="x", now=1788960000, claude=False, others=["antigravity"]).endswith(f"\n\n*{agy}。*"))
        with i18n.use("en"):
            english = format_usage(rows, source="x", now=1788960000, others=["codex"]).split("\n\n")[-1]
        self.assertTrue(english.startswith("*Claude figures come from") and english.endswith(
            "once it has run; Codex is read live from `account/rateLimits/read` every time (read-only, never spends a reset voucher).*"), english)
        self.assertNotIn("Antigravity", english)

    def test_without_claude_there_is_no_claude_block_and_codex_is_headed(self) -> None:
        rows = [{"name": "five_hour", "utilization": 0.3, "resets_at": None, "model": None, "account": "login"},
                {"name": "codex_five_hour", "utilization": 0.1, "resets_at": None, "model": None, "observed_at": None},
                {"name": "antigravity_gemini-5h", "utilization": 0.2, "resets_at": None, "model": None, "observed_at": None}]
        text = format_usage(rows, source="x", known=["login", "a"], now=1788960000, claude=False)
        blocks = text.split("\n\n")
        self.assertEqual(blocks[0], "订阅额度（x）：")
        self.assertTrue(blocks[1].startswith("**Codex**\n"), blocks[1])
        self.assertTrue(blocks[2].startswith("**Antigravity**\n"), blocks[2])
        self.assertEqual(blocks[3], "*Codex 每次都实时读 `account/rateLimits/read`（只读，从不消耗重置券）；"
                                    "Antigravity 每次都实时读 `agy -p /usage`（不占额度）。*")
        self.assertEqual(len(blocks), 4)
        self.assertIn("- Claude 5 小时窗口", format_usage(rows, source="x", now=1788960000).split("\n\n")[1])

    def test_windows_count_down_instead_of_naming_an_instant(self) -> None:
        def line(resets_at: int | None, now: float) -> str:
            return format_usage(
                [{"name": "five_hour", "utilization": 0.4, "resets_at": resets_at, "model": None}],
                source="x", now=now,
            )

        self.assertIn("已用 40%，2 小时 30 分后重置", line(1788969000, 1788960000))
        self.assertIn("已用 40%，25 分钟后重置", line(1788969000, 1788967500))
        self.assertIn("已用 40%，1 分钟后重置", line(1788969000, 1788968999))
        self.assertIn("已用 40%，3 天 2 小时后重置", line(1788969000, 1788969000 - 3 * 86400 - 7200))
        self.assertIn("已用 40%，重置时间未知", line(None, 1788960000))
        self.assertIn("- Claude 5 小时窗口：未开始计时", format_usage(
            [{"name": "five_hour", "utilization": 0.0, "resets_at": None, "model": None}], source="x"))
        self.assertIn("- Claude 5 小时窗口：窗口已重置，等下次任务刷新", line(1788969000, 1788970000))

    def test_paid_spend_shows_money_not_a_countdown(self) -> None:
        rows = [{"name": "extra_usage", "utilization": 1.0, "resets_at": None, "model": "$5.25 / $5.00"}]
        text = format_usage(rows, source="x")
        self.assertIn("- 额外用量（按月付费）：$5.25 / $5.00（已用尽，任务会直接失败）", text)
        rows[0].update(utilization=0.3, model="$3.00 / $10.00")
        self.assertIn("- 额外用量（按月付费）：$3.00 / $10.00\n", format_usage(rows, source="x") + "\n")

    def test_accounts_are_grouped_and_the_login_duplicate_is_hidden(self) -> None:
        rows = [
            {"name": "five_hour", "utilization": 0.9, "resets_at": None, "model": None, "account": "login", "observed_at": "2026-09-10T10:00:00+00:00"},
            {"name": "five_hour", "utilization": 0.1, "resets_at": None, "model": "claude-opus-5", "account": "b", "observed_at": "2026-09-12T11:00:00+00:00"},
            {"name": "codex_5h", "utilization": 0.2, "resets_at": None, "model": "codex", "account": "codex", "observed_at": "2026-09-12T11:30:00+00:00"},
        ]
        now = 1789214400.0
        grouped = format_usage(rows, source="x", active="b", known=["login", "a", "b", "c"], now=now)
        self.assertLess(grouped.index("Claude 账号 `b`**（当前）"), grouped.index("Claude 账号 `a`"))
        self.assertNotIn("`login`", grouped)
        self.assertIn("**Claude 账号 `b`**（当前） · 观测于 1 小时前\n- Claude 5 小时窗口", grouped)
        self.assertIn("**Claude 账号 `c`**\n- 暂无数据（这个账号还没跑过任务）", grouped)
        self.assertIn("\n\n**Codex** · 观测于 30 分钟前\n- Codex 5 小时窗口", grouped)
        self.assertNotIn("重置\n**", grouped)
        self.assertIn("\n\n**Claude 账号 `a`**", grouped)
        self.assertIn("`login`", format_usage(rows, source="x", active="login", known=["login", "b"], now=now))

    def test_usage_is_fresh_looks_only_at_the_active_account(self) -> None:
        now = 1789214400.0
        rows = [
            {"name": "five_hour", "utilization": 0.1, "account": "a", "observed_at": "2026-09-12T11:59:00+00:00"},
            {"name": "five_hour", "utilization": 0.1, "account": "b", "observed_at": "2026-09-10T11:59:00+00:00"},
            {"name": "codex_5h", "utilization": 0.2, "account": "codex", "observed_at": "2026-09-12T11:58:00+00:00"},
        ]
        self.assertTrue(usage_is_fresh(rows, active="a", now=now))
        self.assertFalse(usage_is_fresh(rows, active="b", now=now))
        self.assertFalse(usage_is_fresh(rows, active="c", now=now))
        self.assertTrue(usage_is_fresh([r for r in rows if r["name"] == "five_hour" and r["account"] == "a"], active="a", now=now))

    def test_codex_block_carries_plan_throttle_state_and_reset_vouchers(self) -> None:
        from coding_wand.codex_runner import account_status

        now = 1789214400.0
        payload = {
            "rateLimits": {
                "primary": {"usedPercent": 31, "windowDurationMins": 300, "resetsAt": int(now) + 7200},
                "secondary": {"usedPercent": 34, "windowDurationMins": 10080, "resetsAt": int(now) + 5 * 86400},
                "credits": {"hasCredits": False, "unlimited": False, "balance": None},
                "spendControlReached": False, "planType": "team", "rateLimitReachedType": None,
            },
            "rateLimitResetCredits": {
                "availableCount": 3,
                "credits": [
                    {"id": "a", "resetType": "codexRateLimits", "status": "available", "expiresAt": int(now) + 7 * 86400},
                    {"id": "b", "resetType": "codexRateLimits", "status": "available", "expiresAt": int(now) + 20 * 86400},
                    {"id": "c", "resetType": "codexRateLimits", "status": "available", "expiresAt": int(now) + 21 * 86400},
                ],
            },
        }
        status = account_status(payload)
        self.assertEqual(status["plan"], "team")
        self.assertEqual(status["reset_credits"], 3)
        text = format_usage(
            [{"name": "codex_5h", "utilization": 0.31, "resets_at": int(now) + 7200, "model": "codex", "account": "codex"}],
            source="x", codex_status=status, now=now,
        )
        self.assertIn("- 套餐 team · 未触顶 · 无额外 credits", text)
        self.assertIn("- 限额重置券：3 张（每张可同时重置 5 小时和周窗口），最近一张 7 天 0 小时后过期", text)
        payload["rateLimits"]["rateLimitReachedType"] = "something_new"
        payload["rateLimits"]["credits"] = {"hasCredits": True, "unlimited": False, "balance": 12.5}
        payload["rateLimitResetCredits"] = {"availableCount": 0, "credits": []}
        lines = format_usage([{"name": "codex_5h", "utilization": 1.0, "resets_at": None, "account": "codex"}],
                             source="x", codex_status=account_status(payload), now=now)
        self.assertIn("- 套餐 team · 已触顶（something_new） · 额外 credits 12.5", lines)
        self.assertIn("- 限额重置券：无", lines)
        plain = format_usage([{"name": "codex_5h", "utilization": 0.3, "resets_at": None, "account": "codex"}],
                             source="x", codex_status=None, now=now)
        self.assertNotIn("套餐", plain)

    def test_antigravity_block_shows_each_groups_description_and_the_credits(self) -> None:
        now = 1789214400.0
        rows = [
            {"name": "antigravity_gemini-5h", "utilization": 0.25, "resets_at": int(now) + 3600, "account": "antigravity",
             "observed_at": "2026-09-12T11:59:30+00:00"},
            {"name": "antigravity_gemini-weekly", "utilization": 0.0, "resets_at": int(now) + 5 * 86400, "account": "antigravity"},
            {"name": "antigravity_new-bucket", "utilization": 0.5, "resets_at": None, "account": "antigravity"},
        ]
        status = {"groups": [{"name": "Gemini Models", "description": "Models within this group: Gemini Flash, Gemini Pro"},
                             {"name": "Nameless", "description": ""}], "credits": 12}
        text = format_usage(rows, source="x", antigravity_status=status, now=now)
        self.assertIn("**Antigravity** · 观测于 刚刚", text)
        self.assertIn("- Antigravity Gemini 5 小时窗口：已用 25%，1 小时 0 分后重置", text)
        self.assertIn("- Antigravity Gemini 周窗口：已用 0%，5 天 0 小时后重置", text)
        self.assertIn("- antigravity new-bucket：已用 50%", text)
        named = dict(status, labels={"antigravity_new-bucket": {"label": "New Bucket Remaining", "group": "Gemini Models"},
                                     "antigravity_gemini-5h": {"label": "Five Hour Limit Remaining", "group": "Gemini Models"}})
        shown = format_usage(rows, source="x", antigravity_status=named, now=now)
        self.assertIn("- Antigravity New Bucket Remaining（Gemini Models）：已用 50%", shown)
        self.assertIn("- Antigravity Gemini 5 小时窗口：已用 25%", shown)
        bare = dict(status, labels={"antigravity_new-bucket": {"label": "New Bucket Remaining", "group": ""}})
        self.assertIn("- Antigravity New Bucket Remaining：已用 50%", format_usage(rows, source="x", antigravity_status=bare, now=now))
        self.assertIn("- Gemini Models：Models within this group: Gemini Flash, Gemini Pro", text)
        self.assertNotIn("Nameless", text)
        self.assertIn("- 剩余 credits 12", text)
        self.assertNotIn("Claude 账号", text)
        plain = format_usage(rows[:1], source="x", antigravity_status=None, now=now)
        self.assertIn("**Antigravity**", plain)
        self.assertNotIn("credits", plain)


class QueuedMarkTests(unittest.TestCase):

    def handle(self, status: str | None):
        from unittest import mock

        from coding_wand.executor import REACTION_QUEUED, ExecutorActionHandler
        from coding_wand.ingress import TurnQueued

        handler = mock.Mock()
        handler.state.get_turn.return_value = None if status is None else {"id": "t1", "status": status}
        ExecutorActionHandler._handle(handler, TurnQueued(session={}, turn={"id": "t1", "source_message_id": 7}))
        handler.executor.wake.assert_called_once_with()
        return [call.args[1:] + tuple(sorted(call.kwargs.items())) for call in handler.transport.react.call_args_list
                if call.args[0] == 7], REACTION_QUEUED

    def test_a_mark_put_on_a_started_turn_is_taken_off_again(self) -> None:
        for status in ("running", "done", "failed", "interrupted"):
            calls, queued = self.handle(status)
            self.assertEqual(calls, [(queued,), (queued, ("remove", True))], status)

    def test_a_mark_on_a_waiting_turn_stays(self) -> None:
        for status in ("queued", None):
            calls, queued = self.handle(status)
            self.assertEqual(calls, [(queued,)], status)


if __name__ == "__main__":
    unittest.main()
