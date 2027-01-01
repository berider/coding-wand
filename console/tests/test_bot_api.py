
from __future__ import annotations

import base64
import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import SRC, Instance, Phone

try:
    sys.path.insert(0, str(SRC))
    from coding_wand.config import Settings
    from coding_wand.events import StreamMessageEvent, ServerEventDecoder
    from coding_wand.ingress import Ingress
    from coding_wand.listener import Listener
    from coding_wand.policy import AccessPolicy
    from coding_wand.state import StateStore
    from coding_wand.transport_server import (
        QueueExpired, ServerApiError, ServerTransport, build_client, build_fetcher, is_refusal,
    )
    MISSING = ""
except ImportError as exc:
    MISSING = f"the Bot's code is not importable ({exc.name})"

try:
    from coding_wand.console_link import ConsoleLink
except ImportError:
    ConsoleLink = None
NATIVE_SLASH = not MISSING and "native_slash" in getattr(Settings, "__dataclass_fields__", {})

CARD = "**Claude Code · 本轮进度**\n\n**1. 状态**\n开始了\n\n*已记录 1 条事件。任务仍在运行。 · 回合 1a2b3c4d*"


class Base(unittest.TestCase):
    BUILTIN = False

    def setUp(self) -> None:
        self.instance = Instance(longpoll_seconds=1.0)
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.work = self.instance.root / "work"
        (self.work / "ada" / "proj").mkdir(parents=True)
        self.ada = self.instance.person("Ada", 1, role="owner", roots=(str(self.work / "ada"),))
        self.ben = self.instance.person("Ben", 2, roots=(str(self.work / "ben"),))
        self.client = build_client(self.instance.keyfile, builtin=self.BUILTIN)
        self.addCleanup(lambda: self.client.session and self.client.session.close())
        self.transport = ServerTransport(self.client, fetch=build_fetcher(self.client), sleep=lambda _: None)

    def raw(self, method: str, path: str, auth: str | None, body: bytes | None = None,
            headers: dict[str, str] | None = None) -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", self.instance.bot_port, timeout=10)
        sent = dict(headers or {})
        if auth:
            sent["Authorization"] = "Basic " + base64.b64encode(auth.encode()).decode()
        try:
            conn.request(method, path, body=body, headers=sent)
            response = conn.getresponse()
            return response.status, json.loads(response.read() or b"null")
        finally:
            conn.close()


@unittest.skipIf(MISSING, MISSING)
class BotApiTests(Base):
    def test_identity_and_channel(self) -> None:
        identity = self.transport.identity()
        self.assertEqual((identity.user_id, identity.is_bot), (1, True))
        self.assertEqual(self.transport.private_stream_ids(), frozenset({1, 2}))
        self.assertEqual(self.transport.server_url, f"http://127.0.0.1:{self.instance.bot_port}")

    def test_only_the_bots_key_opens_anything(self) -> None:
        email, key = self.instance.bot_key()
        for method, path in (("GET", "/api/v1/users/me"), ("GET", "/api/v1/server_settings"), ("GET", "/api/v1/messages"),
                             ("GET", "/user_uploads/2/ab/x/y"), ("GET", "/c/me"), ("GET", "/nothing"), ("GET", "/"),
                             ("POST", "/api/v1/zcb/link/poll"), ("POST", "/api/v1/zcb/link/answer"),
                             ("POST", "/api/v1/messages"), ("POST", "/api/v1/register")):
            status, data = self.raw(method, path, None)
            self.assertEqual((status, data["result"], data["code"]), (401, "error", "UNAUTHORIZED"), path)
            for wrong in (f"{email}:{key[:-1]}x", f"{email}:", f"x{email}:{key}", f":{key}", "nonsense", f"{email}:{key}x"):
                status, data = self.raw(method, path, wrong)
                self.assertEqual((status, data["code"]), (401, "INVALID_API_KEY"), (path, wrong[:8]))
        status, data = self.raw("GET", "/api/v1/messages", None, headers={"Cookie": f"zcba={self.ada.cookie}"})
        self.assertEqual((status, data["code"]), (401, "UNAUTHORIZED"))
        for method, path in (("GET", "/c/me"), ("GET", "/"), ("GET", "/static/app.js"), ("GET", "/auth/"),
                             ("POST", "/c/send"), ("POST", "/api/v1/tus/")):
            self.assertEqual(self.raw(method, path, f"{email}:{key}")[0], 404, path)

    def test_queue_events_and_heartbeat(self) -> None:
        registration = self.transport.register_queue()
        self.assertEqual((registration.last_event_id, registration.max_topic_length), (-1, 60))
        self.assertEqual(registration.max_message_length, 20000)
        self.assertIsNone(self.transport.edit_limit)
        started = time.monotonic()
        events = self.transport.poll(registration.queue_id, registration.last_event_id)
        self.assertEqual([e["type"] for e in events], ["heartbeat"])
        self.assertGreaterEqual(time.monotonic() - started, 0.9)
        self.app.config.longpoll_seconds = 30.0
        threading.Timer(0.2, lambda: self.ada.new(str(self.work / "ada" / "proj"), title="项目甲")).start()
        started = time.monotonic()
        got = self.transport.poll(registration.queue_id, events[0]["id"])
        self.assertLess(time.monotonic() - started, 15)
        last, events = got[-1]["id"], [e for e in got if e["type"] == "message"]
        self.assertEqual(len(events), 1, got)
        self.ada.send(1, "醒醒")
        events += [e for e in self.transport.poll(registration.queue_id, last) if e["type"] == "message"]
        decoder = ServerEventDecoder(registration.queue_id)
        decoded = [decoder.decode(e) for e in events]
        self.assertTrue(all(isinstance(d, StreamMessageEvent) for d in decoded))
        self.assertEqual([d.content for d in decoded], [f"/bot new claude {self.work / 'ada' / 'proj'}", "醒醒"])
        self.assertEqual({(d.sender_id, d.stream_id, d.stream_name, d.topic) for d in decoded},
                         {(10, 1, "console", "项目甲")})
        ids = [e["id"] for e in events]
        self.assertEqual(ids, sorted(ids))
        self.transport.deregister(registration.queue_id)
        with self.assertRaises(QueueExpired):
            self.transport.poll(registration.queue_id, ids[-1])

    def test_reading_the_edit_limit_leaves_no_queue_behind(self) -> None:
        self.assertIsNone(self.transport.read_edit_limit())
        self.assertEqual(self.app.hub.queues, {})

    def test_idle_queue_is_dropped(self) -> None:
        registration = self.transport.register_queue()
        self.app.hub.queue_idle_seconds = 0.0
        time.sleep(0.05)
        self.app.hub.expire()
        with self.assertRaises(QueueExpired):
            self.transport.poll(registration.queue_id, -1)

    def test_send_edit_react_and_what_the_page_sees(self) -> None:
        cid = self.ada.new(str(self.work / "ada" / "proj"), title="项目甲")["id"]
        mine = self.ada.send(cid, "问题")[1]["id"]

        def busy() -> bool:
            return self.ada.json("GET", "/c/conversations")[1]["conversations"][0]["busy"]

        self.transport.send_text(stream_id=1, topic="项目甲", content="已新建 claude 会话。")
        card = self.transport.send(stream_id=1, topic="项目甲", content=CARD)
        self.transport.edit(message_id=card, content=CARD.replace("开始了", "读文件"))
        self.assertTrue(self.transport.react(mine, "hourglass"))
        self.assertTrue(self.transport.react(mine, "hourglass"))
        self.assertTrue(busy())
        self.transport.react(mine, "hourglass", remove=True)
        self.transport.react(mine, "check")
        self.assertFalse(busy())
        self.assertFalse(self.transport.react(mine, "eyes", remove=True))
        self.assertFalse(self.transport.react(999, "eyes"))
        page = self.ada.messages(cid)[1:]
        self.assertEqual([(m["from"], m["kind"], m["reactions"]) for m in page],
                         [("me", "", ["check"]), ("bot", "", []), ("bot", "progress", [])])
        self.assertIn("读文件", page[2]["content"])
        self.assertIsNotNone(page[2]["edited"])
        with self.assertRaises(ServerApiError):
            self.transport.send(stream_id=2, topic="x", content="y")
        with self.assertRaises(ServerApiError):
            self.transport.send(stream_id=3, topic="x", content="y")
        with self.assertRaises(ServerApiError):
            self.transport.edit(message_id=mine, content="篡改")
        with self.assertRaises(ServerApiError):
            self.transport.edit(message_id=999, content="没有这条")
        self.assertEqual(self.client.update_message({"message_id": card, "topic": "elsewhere"})["result"], "error")
        self.assertEqual(self.client.send_message({"type": "private", "to": [10], "content": "x"})["result"], "error")
        self.assertEqual(self.client.send_message({"type": "stream", "to": 1, "topic": "项目甲", "content": " "})["result"], "error")
        self.assertEqual(self.client.send_message({"type": "stream", "to": 1, "topic": "项目甲", "content": "x" * 20001})["result"], "error")
        self.assertEqual(self.ada.messages(cid)[1]["content"], "问题")
        self.transport.register_queue()
        ids = self.transport.send_text(stream_id=1, topic="项目甲", content="\n".join(["一行文字 " * 20] * 400))
        self.assertGreater(len(ids), 1)
        self.assertEqual([m["id"] for m in self.ada.messages(cid)[-len(ids):]], ids)
        self.transport.send(stream_id=1, topic="CLI 版本变化", content="版本")
        self.assertEqual(self.ben.json("GET", "/c/conversations")[1], {"conversations": []})

    def test_upload_and_download_and_backfill(self) -> None:
        cid = self.ada.new(str(self.work / "ada" / "proj"), title="项目甲")["id"]
        _, hers = self.ada.upload("便条.txt", "附件内容 2030-01-02\n".encode())
        self.ada.send(cid, "请看附件", uploads=[hers["id"]])
        with tempfile.TemporaryDirectory() as tmp:
            fetched = Path(tmp) / "note.txt"
            self.assertEqual(self.transport.download(hers["url"], fetched, max_bytes=10**6), hers["size"])
            self.assertEqual(fetched.read_text(encoding="utf-8"), "附件内容 2030-01-02\n")
            source = Path(tmp) / "报告 2030.md"
            source.write_text("# 报告\n" * 1000, encoding="utf-8")
            url, name = self.transport.upload(source)
            self.assertTrue(url.startswith("/user_uploads/2/"))
            self.assertEqual(name, "报告 2030.md")
            target = Path(tmp) / "back.md"
            self.assertEqual(self.transport.download(url, target, max_bytes=10**6), source.stat().st_size)
            self.assertEqual(target.read_bytes(), source.read_bytes())
            with self.assertRaises(ServerApiError):
                self.transport.download(url.rsplit("/", 1)[0] + "/other.md", target, max_bytes=10**6)
            text_url, _ = self.transport.upload_text("message.md", "全文")
        self.transport.send(stream_id=1, topic="项目甲", content="ok")
        answer = self.transport.send(stream_id=1, topic="项目甲", content=f"[报告 2030.md]({url})")
        self.assertEqual(self.ada.request("GET", url)[0], 200)
        self.assertEqual(self.ben.request("GET", url)[0], 404)
        self.assertEqual(self.ada.request("GET", text_url)[0], 404)
        all_ids = [m["id"] for m in self.transport.messages_after(stream_ids=[1], anchor=0, batch_size=2)]
        self.assertEqual(all_ids, sorted(all_ids))
        self.assertEqual(len(all_ids), 4)
        self.assertEqual([m["id"] for m in self.transport.messages_after(stream_ids=[1], anchor=all_ids[1])],
                         all_ids[2:])
        own = [m["id"] for m in self.transport.own_upload_messages(stream_id=1, topic="项目甲")]
        self.assertEqual(own, [answer])

    def test_upload_limit_is_a_refusal_not_a_retry(self) -> None:
        self.app.uploads.max_total_bytes = 10
        with self.assertRaises(ServerApiError) as caught:
            self.transport.upload_text("big.txt", "x" * 100)
        self.assertEqual(caught.exception.code, "BAD_REQUEST")
        self.assertEqual([p for p in (self.instance.dir / "uploads").rglob("*") if p.is_file()], [])

    def test_an_empty_file_from_a_bot_is_refused_and_leaves_nothing(self) -> None:
        for client in (self.client, build_client(self.instance.keyfile, builtin=self.BUILTIN)):
            self.addCleanup(lambda client=client: client.session and client.session.close())
            tries = []
            request = client.session.request
            with mock.patch.object(client.session, "request", lambda *a, **k: tries.append(1) or request(*a, **k)):
                with self.assertRaises(ServerApiError) as caught:
                    ServerTransport(client, sleep=lambda _: None).upload_text("空.txt", "")
            self.assertEqual((caught.exception.code, len(tries)), ("BAD_REQUEST", 1), "never a 5xx: that is sent again")
            self.assertIn("arrived empty", caught.exception.msg)
            self.assertTrue(is_refusal(caught.exception))
        self.assertEqual([p for p in (self.instance.dir / "uploads").rglob("*") if p.is_file()], [])
        self.assertEqual((self.app.uploads._reserved, self.app.uploads._reserved_by), (0, {}))
        self.assertEqual(self.app.store.db.execute("SELECT count(*) FROM uploads").fetchone()[0], 0)
        self.transport.upload_text("一字.txt", "x")

    def test_the_bot_has_a_share_of_the_uploads_and_no_more(self) -> None:
        self.assertEqual(self.app.uploads.max_bot_bytes, self.app.config.max_total_upload_bytes // 2)
        self.app.uploads.max_bot_bytes = 1000
        self.transport.upload_text("一.txt", "x" * 600)
        with self.assertRaises(ServerApiError) as caught:
            self.transport.upload_text("二.txt", "y" * 600)
        self.assertEqual(caught.exception.code, "BAD_REQUEST")
        self.assertEqual(self.app.uploads._reserved_by, {})
        self.assertEqual(self.ada.upload("机主的.txt", b"z" * 600)[0], 200)
        self.transport.upload_text("三.txt", "y" * 20)

    def test_one_answer_of_get_messages_is_bounded_and_says_that_it_was_cut(self) -> None:
        from zcb_console import bot_api
        self.assertEqual(bot_api.MAX_ANSWER_CHARS, 2_000_000)
        self.addCleanup(setattr, bot_api, "MAX_ANSWER_CHARS", bot_api.MAX_ANSWER_CHARS)
        bot_api.MAX_ANSWER_CHARS = 2500
        sent = [self.transport.send(stream_id=1, topic="长话题", content=f"{n}" * 1000) for n in range(1, 8)]
        ask = {"narrow": [{"operator": "topic", "operand": "长话题"}], "apply_markdown": False}
        newer = self.client.get_messages({**ask, "anchor": 0, "num_before": 0, "num_after": 5000})
        self.assertEqual(([m["id"] for m in newer["messages"]], newer["found_newest"]), (sent[:2], False))
        older = self.client.get_messages({**ask, "anchor": "newest", "num_before": 5000, "num_after": 0})
        self.assertEqual(([m["id"] for m in older["messages"]], older["found_oldest"]), (sent[-2:], False))
        both = self.client.get_messages({**ask, "anchor": sent[3], "num_before": 5000, "num_after": 5000})
        self.assertEqual(([m["id"] for m in both["messages"]], both["found_oldest"], both["found_newest"]),
                         (sent[1:6], False, False))
        bot_api.MAX_ANSWER_CHARS = 10
        one = self.client.get_messages({**ask, "anchor": sent[0], "include_anchor": False, "num_before": 0, "num_after": 9})
        self.assertEqual(([m["id"] for m in one["messages"]], one["found_newest"]), (sent[1:2], False))
        bot_api.MAX_ANSWER_CHARS = 2500
        self.assertEqual([m["id"] for m in self.transport.messages_after(stream_ids=[1], anchor=0)], sent)
        last = self.client.get_messages({**ask, "anchor": sent[-2], "num_before": 0, "num_after": 5})
        self.assertEqual(([m["id"] for m in last["messages"]], last["found_newest"]), (sent[-2:], True))

    def test_connection_reset_during_a_bot_upload_frees_its_reservation(self) -> None:
        from zcb_console import bot_api

        self.app.uploads.reserve(25, 1)
        request = mock.Mock(machine=1, headers={"Content-Type": "multipart/form-data; boundary=part"})
        request.length.return_value = 1000
        request.handler.rfile.read.side_effect = [
            b'--part\r\nContent-Disposition: form-data; name="f"; filename="a.txt"\r\n\r\npartial data',
            ConnectionResetError(),
        ]
        with self.assertRaises(ConnectionResetError):
            bot_api.upload_file(self.app, request)
        self.assertEqual(list(self.app.uploads.tmp.iterdir()), [])
        self.assertEqual((self.app.uploads._reserved, self.app.uploads._reserved_by), (25, {1: 25}))

    def test_failed_bot_upload_leaves_nothing(self) -> None:
        import io
        original = self.app.uploads.adopt

        def broken(*args, **kwargs):
            raise RuntimeError("database is locked")
        self.app.uploads.adopt = broken
        client = build_client(self.instance.keyfile, builtin=self.BUILTIN)
        client.retry_on_errors = False
        self.addCleanup(lambda: client.session and client.session.close())
        try:
            handle = io.BytesIO(b"bot file")
            handle.name = "b.txt"
            with self.assertLogs("zcb_console", "ERROR"):
                result = client.upload_file(handle)
        finally:
            self.app.uploads.adopt = original
        self.assertEqual(result["result"], "error")
        self.assertEqual([p for p in (self.instance.dir / "uploads").rglob("*") if p.is_file()], [])

    def test_get_messages_narrows(self) -> None:
        cid = self.ada.new(str(self.work / "ada" / "proj"), title="项目甲")["id"]
        self.ada.send(cid, "一")
        result = self.client.get_messages({"anchor": "newest", "num_before": 10, "num_after": 0,
                                           "narrow": [{"operator": "sender", "operand": 10}]})
        self.assertEqual([m["content"] for m in result["messages"]], [f"/bot new claude {self.work / 'ada' / 'proj'}", "一"])
        self.assertTrue(result["found_oldest"] and result["found_newest"])
        for narrow in ([{"operator": "sender", "operand": 10**30}], [{"operator": "id", "operand": "9" * 40}]):
            result = self.client.get_messages({"anchor": "newest", "num_before": 10, "num_after": 0, "narrow": narrow})
            self.assertEqual((result["result"], result["messages"]), ("success", []), narrow)
        result = self.client.get_messages({"anchor": "newest", "num_before": 10, "num_after": 0,
                                           "narrow": [{"operator": "is", "operand": "starred"}]})
        self.assertEqual((result["result"], result["code"]), ("error", "BAD_NARROW"))
        result = self.client.get_messages({"anchor": 10**30, "num_before": 1, "num_after": 0})
        self.assertEqual(result["result"], "error")


@unittest.skipIf(MISSING, MISSING)
class TheBotsOwnListener(Base):

    def setUp(self) -> None:
        super().setUp()
        self.app.config.longpoll_seconds = 0.1
        self.state = StateStore(self.instance.root / "bot-state.sqlite3")
        self.state.initialize()
        self.listener = self.bot()

    def settings(self, **more: str) -> "Settings":
        root = self.instance.root
        return Settings.from_env({
            "WAND_KEYFILE": str(self.instance.keyfile),
            "WAND_ALLOWED_USER_IDS": "10",
            "WAND_ALLOWED_STREAM_IDS": "1",
            "WAND_WORKSPACE_ROOTS": str(self.work),
            "WAND_STATE_DIR": str(root / "bot-state"),
            "WAND_DATA_DIR": str(root / "bot-data"),
            "WAND_CLAUDE_HOME": str(root / "claude"),
            "WAND_CLAUDE_ACCOUNTS_DIR": str(root / "accounts"),
            "WAND_CODEX_HOME": str(root / "codex"),
            **more,
        })

    def bot(self, **more: str) -> "Listener":
        settings = self.settings(**more)
        identity = self.transport.identity()
        streams = settings.allowed_stream_ids & self.transport.private_stream_ids()
        return Listener(
            transport=self.transport, state=self.state, stream_ids=streams,
            ingress=Ingress(settings=settings, state=self.state,
                            policy=AccessPolicy(settings.allowed_user_ids, settings.allowed_stream_ids),
                            private_stream_ids=streams, bot_user_ids=frozenset({identity.user_id}),
                            server_url=self.transport.server_url))

    def bot_texts(self, phone: Phone, cid: int) -> list[str]:
        return [m["content"] for m in phone.messages(cid) if m["from"] == "bot"]

    def test_a_session_is_bound_to_the_conversations_topic_and_answers_land_in_it(self) -> None:
        self.listener.step()
        directory = self.work / "ada" / "proj"
        cid = self.ada.new(str(directory), title="项目甲")["id"]
        self.ada.send(cid, f"/new claude {directory}")
        self.assertEqual(self.listener.step(), 2)
        session = self.state.resolve_session(stream_id=1, topic="项目甲")
        self.assertIsNotNone(session, self.bot_texts(self.ada, cid))
        self.assertEqual((session["backend"], session["cwd"], session["owner_user_id"]), ("claude", str(directory), 10))
        self.assertIn(f"已新建 claude 会话，目录 `{directory}`", self.bot_texts(self.ada, cid)[-1])
        task = self.ada.send(cid, "把登录改好")[1]["id"]
        self.listener.step()
        queued = self.state.queued_turns(session["id"])
        self.assertEqual([(turn["source_message_id"], turn["prompt"]) for turn in queued], [(task, "把登录改好")])
        other = self.ben.new(str(self.work / "ben"), title="Ben 的")["id"]
        self.ben.send(other, "/help")
        self.listener.step()
        self.assertEqual(self.bot_texts(self.ben, other), [])
        self.ada.json("POST", "/c/rename", {"conversation": cid, "title": "登录重构"})
        self.ada.send(cid, "/status")
        self.listener.step()
        self.assertEqual(self.state.resolve_session(stream_id=1, topic="项目甲")["id"], session["id"])
        self.assertNotIn("未绑定", self.bot_texts(self.ada, cid)[-1])

    def test_what_a_person_writes_or_presses_in_the_console_reaches_the_running_turns_clock(self) -> None:
        listener = self.bot(WAND_NATIVE_SLASH="1")
        wrote: list[str] = []
        listener.ingress.person_wrote = lambda session: wrote.append(session["id"])
        listener.step()
        cid = self.ada.new(str(self.work / "ada" / "proj"), title="项目甲")["id"]
        listener.step()
        session = self.state.resolve_session(stream_id=1, topic="项目甲")
        self.assertEqual(wrote, [])
        self.ada.send(cid, "把登录改好")
        listener.step()
        self.assertEqual(wrote, [session["id"]])
        self.assertEqual(self.ada.json("POST", "/c/rename", {"conversation": cid, "title": "登录重构"})[0], 200)
        listener.step()
        self.assertEqual(wrote, [session["id"]] * 2)
        self.transport.send_text(stream_id=1, topic="项目甲", content="在做了")
        other = self.ben.new(str(self.work / "ben"), title="Ben 的")["id"]
        self.ben.send(other, "你好")
        listener.step()
        self.assertEqual(wrote, [session["id"]] * 2)

    def test_messages_sent_while_the_queue_was_lost_are_backfilled(self) -> None:
        self.listener.step()
        cid = self.ada.new(str(self.work / "ada" / "proj"), title="项目甲")["id"]
        self.listener.step()
        answered = len(self.bot_texts(self.ada, cid))
        self.app.hub.deregister(self.listener.queue_id)
        self.ada.send(cid, "/help")
        self.listener.step()
        texts = self.bot_texts(self.ada, cid)
        self.assertEqual(len(texts), answered + 1, texts)
        self.assertIn("/new", texts[-1])
        self.assertEqual(len(self.app.hub.queues), 1)

    @unittest.skipUnless(NATIVE_SLASH, "this tree's Bot has no WAND_NATIVE_SLASH yet")
    def test_with_native_slash_the_services_own_lines_drive_the_bot(self) -> None:
        listener = self.bot(WAND_NATIVE_SLASH="1")
        listener.step()
        directory = self.work / "ada" / "我的 项目 (v2)"
        directory.mkdir()
        cid = self.ada.new(str(directory), title="项目甲")["id"]
        listener.step()
        session = self.state.resolve_session(stream_id=1, topic="项目甲")
        self.assertIsNotNone(session, self.bot_texts(self.ada, cid))
        self.assertEqual((session["backend"], session["cwd"]), ("claude", str(directory)))
        for path, body in (("/c/stop", {"conversation": cid}), ("/c/rename", {"conversation": cid, "title": "登录 重构"})):
            self.assertEqual(self.ada.json("POST", path, body)[0], 200)
            listener.step()
        self.assertEqual(self.state.resolve_session(stream_id=1, topic="项目甲")["display_name"], "登录 重构")
        self.ada.send(cid, "把登录改好")
        listener.step()
        self.assertEqual([turn["prompt"] for turn in self.state.queued_turns(session["id"])], ["把登录改好"])
        page = self.ada.messages(cid)
        self.assertEqual([m["action"] for m in page if m["kind"] == "action"], ["new", "stop", "rename"])
        self.assertEqual(len([m for m in page if m["from"] == "bot"]), 3, page)
        self.assertFalse([m["content"] for m in page if m["from"] == "bot" and "未知命令" in m["content"]])

    @unittest.skipUnless(ConsoleLink, "this tree's Bot has no console_link yet")
    def test_the_bots_end_of_the_link_answers_the_five_routes(self) -> None:
        cid = self.ada.new(str(self.work / "ada" / "proj"), title="项目甲")["id"]
        self.assertEqual(self.ada.json("GET", "/c/choices")[1]["code"], "BOT_AWAY")
        link = ConsoleLink(settings=self.settings(WAND_CONSOLE_LINK="1"), client=self.client, state=self.state,
                           runners={}, wait=2)
        link.start()
        self.addCleanup(link.shutdown)
        deadline = time.monotonic() + 10
        while not self.app.link.connected():
            self.assertLess(time.monotonic(), deadline, "the Bot's link never polled")
            time.sleep(0.02)
        status, choices = self.ada.json("GET", "/c/choices")
        self.assertEqual((status, choices["workspace_roots"]), (200, [str(self.work / "ada")]), choices)
        status, info = self.ada.json("GET", f"/c/info?conversation={cid}")
        self.assertEqual((status, info["bound"]), (200, False), info)
        self.assertEqual(self.ada.json("GET", f"/c/commands?conversation={cid}"), (200, {"commands": [], "source": "none", "empty": "not_reported"}))
        status, history = self.ada.json("GET", f"/c/history?conversation={cid}")
        self.assertEqual((status, history["turns"]), (200, []), history)
        status, sessions = self.ada.json("GET", "/c/sessions?backend=codex&q=x")
        self.assertEqual((status, sessions["sessions"]), (200, []), sessions)

    @unittest.skipUnless(ConsoleLink, "this tree's Bot has no console_link yet")
    def test_the_version_row_from_the_bots_repository_to_the_file_root_reads(self) -> None:
        if shutil.which("git") is None:
            self.skipTest("no git on this machine")
        repo, home = self.instance.root / "checkout", self.instance.root / "home"
        home.mkdir()
        environment = {"HOME": str(home), "PATH": os.environ.get("PATH", os.defpath), "GIT_CONFIG_NOSYSTEM": "1",
                       "GIT_AUTHOR_NAME": "Made Up", "GIT_AUTHOR_EMAIL": "made-up@example.invalid",
                       "GIT_COMMITTER_NAME": "Made Up", "GIT_COMMITTER_EMAIL": "made-up@example.invalid"}

        def git(*words: str) -> str:
            done = subprocess.run(["git", *words], cwd=repo if repo.exists() else self.instance.root, env=environment,
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
            self.assertEqual(done.returncode, 0, (words, done.stderr))
            return done.stdout.strip()

        git("init", "-q", str(repo))
        git("symbolic-ref", "HEAD", "refs/heads/main")
        git("commit", "-q", "--allow-empty", "-m", "装在机器上的那一版")
        installed = git("rev-parse", "HEAD")
        git("commit", "-q", "--allow-empty", "-m", "修登录页\n\n正文不是标题。")
        head = git("rev-parse", "HEAD")
        self.instance.version_path.write_text(installed + "\n", encoding="ascii")
        link = ConsoleLink(settings=self.settings(WAND_CONSOLE_LINK="1", WAND_CONSOLE_REPO=str(repo)), client=self.client,
                           state=self.state, runners={}, wait=2)
        if "repo.news" not in link.operations:
            self.skipTest("this tree's Bot has no repo.news yet")
        patch = mock.patch.dict(os.environ, {"HOME": str(home)})
        patch.start()
        self.addCleanup(patch.stop)
        link.start()
        self.addCleanup(link.shutdown)
        deadline = time.monotonic() + 10
        while not self.app.link.connected():
            self.assertLess(time.monotonic(), deadline, "the Bot's link never polled")
            time.sleep(0.02)
        status, told = self.ada.json("GET", "/c/version")
        self.assertEqual((status, told["installed"], told["previous"], told["release"]), (200, installed, None, None), told)
        self.assertEqual((told["repo"]["state"], told["repo"]["head"], told["repo"]["ahead"], told["repo"]["more"]),
                         ("ok", head, 1, False), told)
        self.assertEqual([(commit["id"], commit["subject"]) for commit in told["repo"]["commits"]], [(head, "修登录页")])
        self.instance.auth.codes["135790"] = "ok"
        self.assertEqual(self.ada.json("POST", "/c/release", {"commit": installed, "code": "135790"})[1]["code"], "NOT_OFFERED")
        self.assertEqual(self.ada.json("POST", "/c/release", {"commit": head, "code": "135790"}), (200, {"ok": True}))
        request = json.loads((self.instance.dir / "release" / "request.json").read_text(encoding="ascii"))
        self.assertEqual((request["format"], request["commit"]), (1, head))
        status, told = self.ada.json("GET", "/c/version")
        self.assertEqual((told["repo"], told["release"]["state"], told["release"]["commit"]), ({"state": "busy"}, "asked", head))


@unittest.skipIf(MISSING, MISSING)
class BotApiTestsOwnClient(BotApiTests):
    BUILTIN = True


@unittest.skipIf(MISSING, MISSING)
class TheBotsOwnListenerOwnClient(TheBotsOwnListener):
    BUILTIN = True


if __name__ == "__main__":
    unittest.main()
