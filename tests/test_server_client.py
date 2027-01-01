
from __future__ import annotations

import base64
import contextlib
import errno
import http.client
import http.server
import io
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from collections import deque
from pathlib import Path
from typing import Any
from unittest import mock

from test_console_link import beyond_reach
from coding_wand import __main__ as main_module
from coding_wand import i18n, server_client
from coding_wand import transport_server as tz
from coding_wand.config import KeyfileError

EMAIL, KEY = "wand-bot@example.test", "made-up-key-0123456789"
OK = {"result": "success", "msg": ""}
CUT = "cut"
EARLY = "early"
REFUSED = f"ConnectionRefusedError: [Errno {errno.ECONNREFUSED}] {os.strerror(errno.ECONNREFUSED)}"
PROXY_NAMES = ("http_proxy", "https_proxy", "all_proxy", "no_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")


def file_in(body: bytes) -> tuple[str, bytes]:
    boundary = body[:body.index(b"\r\n")]
    head, _, rest = body.partition(b"\r\n\r\n")
    return head[len(boundary) + 2:].decode(), rest[:rest.rindex(b"\r\n" + boundary)]


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args: object) -> None:
        pass

    def _serve(self) -> None:
        stand = self.server
        with stand.changed:
            early = stand.script.popleft() if stand.script and isinstance(stand.script[0], tuple) and stand.script[0][0] == EARLY else None
        if early is not None:
            with stand.changed:
                stand.requests.append({"method": self.command, "path": self.path, "body": b"", "connection": id(self.connection),
                                       "headers": {k.lower(): v for k, v in self.headers.items()}})
                stand.changed.notify_all()
            self.send_response(early[1])
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(early[2])))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(early[2])
            self.close_connection = True
            return
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        with stand.changed:
            stand.requests.append({
                "method": self.command, "path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": body, "connection": id(self.connection),
            })
            step = stand.script.popleft() if stand.script else OK
            stand.changed.notify_all()
        if isinstance(step, tuple) and step[0] == "hold":
            stand.release.wait(step[1])
            step = step[2]
        if step == CUT:
            self.close_connection = True
            with contextlib.suppress(OSError):
                self.connection.shutdown(socket.SHUT_RDWR)
            return
        status, data, headers = (200, json.dumps(step).encode(), {}) if isinstance(step, (dict, list)) else step
        self.send_response(status)
        for name, value in {"Content-Type": "application/json", **headers}.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        if headers.get("Connection") == "close":
            self.close_connection = True

    do_GET = do_POST = do_PATCH = do_DELETE = _serve


class Stand(http.server.ThreadingHTTPServer):

    daemon_threads = True

    def __init__(self, context: ssl.SSLContext | None = None) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.socket = beyond_reach(self.socket)
        if context is not None:
            self.socket = context.wrap_socket(self.socket, server_side=True)
        self.script: deque = deque()
        self.requests: list[dict[str, Any]] = []
        self.changed = threading.Condition()
        self.release = threading.Event()
        self.thread = threading.Thread(target=self.serve_forever, args=(0.02,), daemon=True, name="stand")
        self.thread.start()

    def handle_error(self, *args: object) -> None:
        pass

    @property
    def port(self) -> int:
        return self.server_address[1]

    def stop(self) -> None:
        self.release.set()
        self.shutdown()
        self.server_close()
        self.thread.join(10)

    def asked(self) -> list[tuple[str, str]]:
        return [(request["method"], request["path"]) for request in self.requests]


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.stand = Stand()
        self.addCleanup(self.stand.stop)
        self.sleeps: list[float] = []
        self.client = self.make()

    def make(self, site: str | None = None, **more: Any) -> server_client.Client:
        client = server_client.Client(email=EMAIL, api_key=KEY, site=site or f"http://127.0.0.1:{self.stand.port}",
                                      sleep=self.sleeps.append, **more)
        self.addCleanup(client.session.close)
        return client

    def form(self, request: dict[str, Any]) -> dict[str, str]:
        return dict(urllib.parse.parse_qsl(request["body"].decode(), keep_blank_values=True))

    def query(self, request: dict[str, Any]) -> dict[str, str]:
        return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(request["path"]).query, keep_blank_values=True))


def every_call(client: Any) -> list[dict[str, Any]]:
    handle = io.BytesIO(b"made-up bytes")
    handle.name = "notes.txt"
    return [
        client.register(event_types=["message", "update_message"], narrow=[], apply_markdown=False,
                        client_gravatar=True, client_capabilities={"empty_topic_name": True},
                        idle_queue_timeout=3600, fetch_event_types=["realm"]),
        client.register(event_types=["realm"], fetch_event_types=["realm"]),
        client.get_events(queue_id="q:1", last_event_id=-1, dont_block=False),
        client.deregister("q:1"),
        client.get_messages({"anchor": "newest", "include_anchor": True, "num_before": 5, "num_after": 0,
                             "narrow": [{"operator": "channel", "operand": 4}, {"operator": "topic", "operand": "接口 & 页面"}],
                             "apply_markdown": False, "client_gravatar": True}),
        client.send_message({"type": "stream", "to": 4, "topic": "接口", "content": "改好了 100% a+b=c&d"}),
        client.update_message({"message_id": 17, "content": "第二版"}),
        client.send_once({"type": "stream", "to": 4, "topic": "接口", "content": "只发一次"}),
        client.upload_file(handle),
        client.add_reaction({"message_id": 17, "emoji_name": "eyes"}),
        client.remove_reaction({"message_id": 17, "emoji_name": "eyes"}),
        client.get_profile(),
        client.get_subscriptions(),
        client.get_stream_topics(4),
    ]


class EveryCall(Case):
    def test_each_call_asks_what_the_server_expects_and_gives_its_answer_back(self) -> None:
        answers = [{**OK, "n": number} for number in range(14)]
        self.stand.script.extend(answers)
        self.assertEqual(every_call(self.client), answers)
        requests = self.stand.requests
        self.assertEqual([(r["method"], r["path"].split("?")[0]) for r in requests], [
            ("POST", "/api/v1/register"), ("POST", "/api/v1/register"), ("GET", "/api/v1/events"),
            ("DELETE", "/api/v1/events"), ("GET", "/api/v1/messages"), ("POST", "/api/v1/messages"),
            ("PATCH", "/api/v1/messages/17"), ("POST", "/api/v1/messages"), ("POST", "/api/v1/user_uploads"),
            ("POST", "/api/v1/messages/17/reactions"), ("DELETE", "/api/v1/messages/17/reactions"),
            ("GET", "/api/v1/users/me"), ("GET", "/api/v1/users/me/subscriptions"), ("GET", "/api/v1/users/me/4/topics"),
        ])
        sign_in = "Basic " + base64.b64encode(f"{EMAIL}:{KEY}".encode()).decode()
        for request in requests:
            self.assertEqual(request["headers"]["authorization"], sign_in)
            self.assertTrue(request["headers"]["user-agent"].startswith(tz.CLIENT_NAME + " ("), request["headers"]["user-agent"])
        self.assertEqual(self.form(requests[0]), {
            "event_types": '["message", "update_message"]', "narrow": "[]", "apply_markdown": "false",
            "client_gravatar": "true", "client_capabilities": '{"empty_topic_name": true}',
            "idle_queue_timeout": "3600", "fetch_event_types": '["realm"]'})
        self.assertEqual(self.form(requests[1]), {"event_types": '["realm"]', "narrow": "[]", "fetch_event_types": '["realm"]'})
        self.assertEqual((self.query(requests[2]), requests[2]["body"]),
                         ({"queue_id": "q:1", "last_event_id": "-1", "dont_block": "false"}, b""))
        self.assertEqual(self.form(requests[3]), {"queue_id": "q:1"})
        self.assertEqual(self.query(requests[4]), {
            "anchor": "newest", "include_anchor": "true", "num_before": "5", "num_after": "0",
            "narrow": json.dumps([{"operator": "channel", "operand": 4}, {"operator": "topic", "operand": "接口 & 页面"}]),
            "apply_markdown": "false", "client_gravatar": "true"})
        self.assertEqual(self.form(requests[5]), {"type": "stream", "to": "4", "topic": "接口", "content": "改好了 100% a+b=c&d"})
        self.assertEqual(requests[5]["headers"]["content-type"], "application/x-www-form-urlencoded")
        self.assertEqual(self.form(requests[6]), {"message_id": "17", "content": "第二版"})
        self.assertEqual(self.form(requests[7]), {"type": "stream", "to": "4", "topic": "接口", "content": "只发一次"})
        self.assertEqual(file_in(requests[8]["body"])[1], b"made-up bytes")
        self.assertEqual(self.form(requests[9]), {"message_id": "17", "emoji_name": "eyes"})
        self.assertEqual(self.form(requests[10]), {"message_id": "17", "emoji_name": "eyes"})
        for request in requests[11:]:
            self.assertEqual((urllib.parse.urlsplit(request["path"]).query, request["body"]), ("", b""))
        self.assertEqual(len({request["connection"] for request in requests}), 1, "one connection, kept open")

    def test_nothing_is_asked_when_the_client_is_made(self) -> None:
        self.make()
        self.assertEqual(self.stand.requests, [])


class Failures(Case):
    def answered(self) -> None:
        self.assertEqual(self.client.get_profile(), OK)
        del self.stand.requests[:]

    def test_a_server_never_reached_is_unrecoverable_and_not_tried_again(self) -> None:
        self.stand.script.append(CUT)
        with self.assertRaises(server_client.UnrecoverableNetworkError) as raised:
            self.client.get_profile()
        self.assertNotIn("127.0.0.1", str(raised.exception))
        self.assertEqual((len(self.stand.requests), self.sleeps), (1, []))
        listening = socket.create_server(("127.0.0.1", 0))
        port = listening.getsockname()[1]
        listening.close()
        with self.assertRaises(server_client.UnrecoverableNetworkError) as raised:
            self.make(f"http://127.0.0.1:{port}").get_profile()
        self.assertEqual(str(raised.exception), f"no connection: {REFUSED}")

    def test_the_reason_is_in_the_words_of_tls_or_the_system_and_never_holds_an_address(self) -> None:
        why = server_client._why
        self.assertEqual(why(ConnectionRefusedError(errno.ECONNREFUSED, os.strerror(errno.ECONNREFUSED))), REFUSED)
        self.assertEqual(why(socket.gaierror(socket.EAI_NONAME, "Name or service not known")),
                         f"gaierror: [Errno {socket.EAI_NONAME}] Name or service not known")
        self.assertEqual(why(FileNotFoundError(errno.ENOENT, "No such file or directory", "/made/up/bundle.pem")),
                         f"FileNotFoundError: [Errno {errno.ENOENT}] No such file or directory")
        unknown = ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] made up (_ssl.c:1)")
        unknown.verify_message = "unable to get local issuer certificate"
        self.assertEqual(why(unknown), "certificate verify failed: unable to get local issuer certificate")
        other = ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] made up (_ssl.c:1)")
        other.verify_message = "Hostname mismatch, certificate is not valid for 'chat.example.test'."
        self.assertEqual(why(other), "certificate verify failed: Hostname mismatch")
        plain = ssl.SSLError(1, "[SSL: WRONG_VERSION_NUMBER] wrong version number (_ssl.c:1)")
        plain.reason = "WRONG_VERSION_NUMBER"
        self.assertEqual(why(plain), "WRONG_VERSION_NUMBER")
        self.assertEqual(why(OSError("Tunnel connection failed: 407 Proxy Authentication Required")),
                         "Tunnel connection failed: 407 Proxy Authentication Required")
        self.assertEqual(why(OSError("made up, with http://ada:secret@proxy.example.test:3128 in it")), "OSError")
        self.assertEqual(why(http.client.BadStatusLine("made up")), "BadStatusLine")

    def test_connect_says_the_reason_under_its_line_for_a_server_that_is_not_there(self) -> None:
        listening = socket.create_server(("127.0.0.1", 0))
        port = listening.getsockname()[1]
        listening.close()
        rc = self.root / "rc"
        rc.write_text(f"[api]\nemail={EMAIL}\nkey={KEY}\nsite=http://127.0.0.1:{port}\n")
        errors = io.StringIO()
        settings = mock.Mock(keyfile_path=rc, builtin_client=True)
        with contextlib.redirect_stderr(errors), i18n.use("en"), self.assertRaises(SystemExit) as raised:
            main_module.connect(settings)
        self.assertEqual(raised.exception.code, 1)
        self.assertEqual(errors.getvalue().strip().splitlines(), [f"Can't reach http://127.0.0.1:{port}. Check site= in the keyfile",
                                                                  f"Reason: no connection: {REFUSED}"])

    def test_a_lost_connection_is_asked_again_a_second_apart(self) -> None:
        self.answered()
        self.stand.script.extend([CUT, CUT, {**OK, "id": 5}])
        self.assertEqual(self.client.send_message({"type": "stream", "to": 4, "topic": "t", "content": "x"}), {**OK, "id": 5})
        self.assertEqual((len(self.stand.requests), self.sleeps), (3, [1.0, 1.0]))
        self.assertEqual(self.form(self.stand.requests[-1]), {"type": "stream", "to": "4", "topic": "t", "content": "x"})

    def test_ten_times_and_then_the_error_is_the_line_s(self) -> None:
        self.answered()
        self.stand.script.extend([CUT] * 20)
        with self.assertRaises(server_client.ConnectionError) as raised:
            self.client.get_profile()
        self.assertIsInstance(raised.exception, OSError)
        self.assertTrue(tz.line_failed(raised.exception))
        self.assertEqual((len(self.stand.requests), len(self.sleeps)), (11, 10))

    def test_a_5xx_is_asked_again_and_the_last_one_comes_back(self) -> None:
        self.stand.script.extend([(502, b"<html>bad gateway</html>", {}), {**OK, "user_id": 9}])
        self.assertEqual(self.client.get_profile(), {**OK, "user_id": 9})
        self.assertEqual((len(self.stand.requests), self.sleeps), (2, [1.0]))
        del self.stand.requests[:], self.sleeps[:]
        self.stand.script.extend([(503, b"<html>away</html>", {})] * 11)
        self.assertEqual(self.client.get_profile(),
                         {"result": "http-error", "msg": "Unexpected error from the server", "status_code": 503})
        self.assertEqual((len(self.stand.requests), len(self.sleeps)), (11, 10))
        del self.stand.requests[:], self.sleeps[:]
        refused = {"result": "error", "msg": "made up", "code": "INTERNAL"}
        self.stand.script.extend([(500, json.dumps(refused).encode(), {})] * 11)
        self.assertEqual(self.client.get_profile(), {**refused, "status_code": 500})
        self.client.retry_on_errors = False
        self.stand.script.append((500, json.dumps(refused).encode(), {}))
        self.assertEqual(self.client.get_profile(), {**refused, "status_code": 500})
        self.assertEqual(len(self.stand.requests), 12)

    def test_a_request_out_of_time_is_not_asked_again(self) -> None:
        self.answered()
        self.stand.script.append(("hold", 20, OK))
        with mock.patch.object(server_client, "REQUEST_SECONDS", 0.3), self.assertRaises(server_client.ReadTimeout) as raised:
            self.client.send_message({"type": "stream", "to": 4, "topic": "t", "content": "x"})
        self.assertIsInstance(raised.exception, OSError)
        self.assertEqual((len(self.stand.requests), self.sleeps), (1, []))
        self.stand.release.set()
        self.stand.release.clear()
        self.stand.script.append(("hold", 20, OK))
        began = time.monotonic()
        with self.assertRaises(server_client.Timeout):
            self.client.deregister("q:1", timeout=0.2)
        self.assertLess(time.monotonic() - began, 5)

    def test_a_429_comes_back_with_its_wait_and_the_transport_does_the_waiting(self) -> None:
        limited = {"result": "error", "msg": "API usage exceeded rate limit", "code": "RATE_LIMIT_HIT", "retry-after": 2.5}
        self.stand.script.append((429, json.dumps(limited).encode(), {"Retry-After": "3"}))
        self.assertEqual(self.client.get_profile(), {**limited, "status_code": 429})
        self.assertEqual((len(self.stand.requests), self.sleeps), (1, []))
        waits: list[float] = []
        transport = tz.ServerTransport(self.client, sleep=waits.append)
        self.stand.script.extend([(429, json.dumps(limited).encode(), {}), {**OK, "id": 31}])
        with self.assertLogs(tz.log, "WARNING"):
            self.assertEqual(transport.send(stream_id=4, topic="t", content="x"), 31)
        self.assertEqual(waits, [2.5])

    def test_the_server_s_trouble_with_its_own_json_is_no_refusal(self) -> None:
        transport = tz.ServerTransport(self.client, sleep=self.sleeps.append)
        self.client.retry_on_errors = False
        for status, code in ((500, "INTERNAL"), (503, "BUSY")):
            self.stand.script.append((status, json.dumps({"result": "error", "msg": "made up", "code": code}).encode(), {}))
            with self.assertRaises(tz.ServerApiError) as raised:
                transport.edit(message_id=17, content="第二版")
            self.assertEqual((raised.exception.code, raised.exception.status), (code, status))
            self.assertFalse(tz.is_refusal(raised.exception), code)
            self.assertTrue(tz.line_failed(raised.exception), code)
        self.stand.script.append((429, json.dumps({"result": "error", "msg": "Too many posts to the boards; wait a minute",
                                                   "code": "TOO_MANY"}).encode(), {}))
        with self.assertRaises(tz.ServerApiError) as raised:
            transport.send(stream_id=4, topic="t", content="x")
        self.assertEqual((raised.exception.code, raised.exception.status, tz.is_refusal(raised.exception)),
                         ("TOO_MANY", 429, True))
        self.assertEqual(self.sleeps, [])
        for status, code in ((400, "BAD_REQUEST"), (404, "NOT_FOUND"), (403, "FORBIDDEN")):
            self.stand.script.append((status, json.dumps({"result": "error", "msg": "made up", "code": code}).encode(), {}))
            with self.assertRaises(tz.ServerApiError) as raised:
                transport.edit(message_id=17, content="第二版")
            self.assertEqual((raised.exception.status, tz.is_refusal(raised.exception), tz.line_failed(raised.exception)),
                             (status, True, False), code)
        self.assertTrue(tz.is_refusal(tz.ServerApiError("INTERNAL", "made up")))
        self.assertFalse(tz.is_refusal(tz.ServerApiError("RATE_LIMIT_HIT", "made up", 429)))
        self.assertFalse(tz.is_refusal(tz.ServerApiError("INVALID_API_KEY", "made up", 401)))

    def test_a_redirect_is_not_followed(self) -> None:
        for status in (301, 302, 307, 308):
            del self.stand.requests[:]
            self.stand.script.append((status, b"<html>moved</html>", {"Location": "/api/v1/elsewhere", "Content-Type": "text/html"}))
            answer = self.client.send_message({"type": "stream", "to": 4, "topic": "t", "content": "x"})
            self.assertEqual(answer, {"result": "http-error", "msg": "Unexpected error from the server", "status_code": status})
            self.assertEqual(self.stand.asked(), [("POST", "/api/v1/messages")])
        with self.assertRaises(tz.ServerApiError) as raised:
            self.stand.script.append((301, b"", {"Location": "/api/v1/elsewhere"}))
            tz.ServerTransport(self.client).identity()
        self.assertEqual((raised.exception.code, raised.exception.status), ("http-error", 301))

    def test_an_answer_that_is_no_json_object(self) -> None:
        for body in (b"<html>hello</html>", b"", b"[1, 2]", b"\xff\xfe"):
            self.stand.script.append((200, body, {}))
            self.assertEqual(self.client.get_profile(),
                             {"result": "http-error", "msg": "Unexpected error from the server", "status_code": 200}, body)
        refused = {"result": "error", "msg": "Invalid API key", "code": "INVALID_API_KEY"}
        self.stand.script.extend([(401, json.dumps(refused).encode(), {})] * 2)
        self.assertEqual(self.client.get_profile(), {**refused, "status_code": 401})
        self.assertEqual(self.client.send_once({"type": "stream", "to": 4, "topic": "t", "content": "x"}),
                         {**refused, "status_code": 401})
        self.assertEqual(self.sleeps, [])

    def test_send_once_is_one_try_whatever_happens(self) -> None:
        self.answered()
        for step, raised in ((CUT, OSError), ((502, b"<html></html>", {}), None)):
            del self.stand.requests[:]
            self.stand.script.append(step)
            message = {"type": "stream", "to": 4, "topic": "t", "content": "x"}
            if raised:
                with self.assertRaises(raised):
                    self.client.send_once(message)
            else:
                self.assertEqual(self.client.send_once(message)["status_code"], 502)
            self.assertEqual((len(self.stand.requests), self.sleeps), (1, []))

    def test_a_connection_the_server_closed_meanwhile_is_not_used_again(self) -> None:
        self.stand.script.append((200, json.dumps(OK).encode(), {"Connection": "close"}))
        self.assertEqual(self.client.get_profile(), OK)
        self.assertEqual(self.client.get_profile(), OK)
        self.assertEqual(self.client.get_profile(), OK)
        connections = [request["connection"] for request in self.stand.requests]
        self.assertEqual(self.sleeps, [], "no try was lost on a closed connection")
        self.assertEqual(len(self.stand.requests), 3)
        self.assertEqual(connections[1], connections[2], "and the next one is kept")
        self.stand.script.append(CUT)
        with self.assertRaises(OSError):
            self.client.send_once({"type": "stream", "to": 4, "topic": "t", "content": "x"})
        self.assertEqual(self.client.get_profile(), OK)
        self.assertEqual(self.sleeps, [])


class LongPoll(Case):
    def test_a_long_poll_that_is_cut_is_asked_again_without_waiting(self) -> None:
        self.assertEqual(self.client.get_profile(), OK)
        events = {**OK, "events": [{"id": 4, "type": "message"}]}
        self.stand.script.extend([CUT, events])
        transport = tz.ServerTransport(self.client)
        self.assertEqual(transport.poll("q:1", 3), [{"id": 4, "type": "message"}])
        first, second = self.stand.requests[1:]
        self.assertEqual(self.query(first), {"queue_id": "q:1", "last_event_id": "3", "dont_block": "false"})
        self.assertEqual(self.query(second), {"queue_id": "q:1", "last_event_id": "3", "dont_block": "true"})
        self.assertEqual(self.sleeps, [1.0])

    def test_a_long_poll_out_of_time_comes_back_to_whoever_asked(self) -> None:
        self.stand.script.append(("hold", 20, OK))
        with mock.patch.object(server_client, "LONGPOLL_SECONDS", 0.3), self.assertRaises(server_client.ReadTimeout):
            self.client.get_events(queue_id="q:1", last_event_id=3)
        self.assertEqual((len(self.stand.requests), self.sleeps), (1, []))

    def test_the_listener_stops_while_the_server_does_not_answer(self) -> None:
        from coding_wand.listener import Listener
        transport = tz.ServerTransport(self.client)
        listener = Listener.__new__(Listener)
        listener.step = lambda: transport.poll("q:1", 3)
        listener._disk_trouble = lambda exc: None
        self.stand.script.extend([("hold", 20, OK)] * 50)
        stop = threading.Event()
        with mock.patch.object(server_client, "LONGPOLL_SECONDS", 0.2), self.assertLogs("coding_wand.listener", "ERROR"):
            thread = threading.Thread(target=lambda: listener.run(stop=stop), daemon=True)
            thread.start()
            with self.stand.changed:
                self.assertTrue(self.stand.changed.wait_for(lambda: len(self.stand.requests) >= 2, 20), "asked again by the loop")
            stop.set()
            thread.join(10)
            self.assertFalse(thread.is_alive(), f"polls: {len(self.stand.requests)}")

    def test_a_long_poll_has_ninety_seconds_and_a_call_fifteen(self) -> None:
        seen: list[Any] = []
        request = self.client.session.request
        with mock.patch.object(self.client.session, "request", lambda *a, **k: seen.append(k["timeout"]) or request(*a, **k)):
            self.client.get_events(queue_id="q:1", last_event_id=3)
            self.client.get_profile()
            self.client.deregister("q:1", timeout=4)
        self.assertEqual(seen, [90.0, 15.0, 4])

    def test_the_queue_the_server_no_longer_knows(self) -> None:
        gone = {"result": "error", "msg": "Bad event queue ID: q:1", "code": "BAD_EVENT_QUEUE_ID", "queue_id": "q:1"}
        self.stand.script.append((400, json.dumps(gone).encode(), {}))
        with self.assertRaises(tz.QueueExpired):
            tz.ServerTransport(self.client).poll("q:1", 3)


class Files(Case):
    BYTES = bytes(range(256)) * 1200 + b"\r\n--not a boundary\r\n"

    def test_an_upload_arrives_byte_for_byte(self) -> None:
        path = self.root / "图 \"一\".png"
        path.write_bytes(self.BYTES)
        self.stand.script.append({**OK, "url": "/user_uploads/1/ab/p.png", "filename": "p.png"})
        transport = tz.ServerTransport(self.client, sleep=self.sleeps.append)
        self.assertEqual(transport.upload(path), ("/user_uploads/1/ab/p.png", "p.png"))
        request = self.stand.requests[0]
        head, stored = file_in(request["body"])
        self.assertEqual(len(stored), len(self.BYTES))
        self.assertEqual(stored, self.BYTES)
        self.assertIn('filename="图 %22一%22.png"', head)
        self.assertIn('form-data; name="file"; filename=', head)
        self.assertNotIn(self.root.name, request["body"][:2000].decode("utf-8", "replace"))
        self.assertEqual(int(request["headers"]["content-length"]), len(request["body"]))
        self.assertTrue(request["headers"]["content-type"].startswith("multipart/form-data; boundary="))

    def test_text_goes_up_as_a_file_and_a_file_is_sent_from_where_it_stands(self) -> None:
        transport = tz.ServerTransport(self.client)
        self.stand.script.append({**OK, "url": "/user_uploads/1/ab/message.md"})
        self.assertEqual(transport.upload_text("message.md", "全文 ✓"), ("/user_uploads/1/ab/message.md", "message.md"))
        head, stored = file_in(self.stand.requests[0]["body"])
        self.assertEqual((stored, 'filename="message.md"' in head), ("全文 ✓".encode(), True))
        handle = io.BytesIO(b"0123456789")
        handle.name = "rest.txt"
        handle.seek(4)
        self.client.upload_file(handle)
        self.assertEqual(file_in(self.stand.requests[1]["body"])[1], b"456789")

    def test_an_upload_is_one_try_and_the_transport_makes_the_others(self) -> None:
        path = self.root / "p.png"
        path.write_bytes(self.BYTES)
        self.assertEqual(self.client.get_profile(), OK)
        del self.stand.requests[:]
        self.stand.script.extend([CUT, (502, b"<html></html>", {}), {**OK, "url": "/user_uploads/1/ab/p.png"}])
        transport = tz.ServerTransport(self.client, sleep=self.sleeps.append)
        with self.assertLogs(tz.log, "WARNING"):
            self.assertEqual(transport.upload(path)[0], "/user_uploads/1/ab/p.png")
        self.assertEqual((len(self.stand.requests), self.sleeps), (3, [2.0, 10.0]))
        for request in self.stand.requests:
            self.assertEqual(file_in(request["body"])[1], self.BYTES, "the file from its beginning each time")

    @unittest.skipUnless(sys.platform == "linux", "what is left to read of a line the other end closed is the system's")
    def test_a_refusal_that_comes_before_the_upload_is_through_is_read(self) -> None:
        refusal = {"result": "error", "msg": "too large", "code": "BAD_REQUEST"}
        for _ in range(2):
            handle = io.BytesIO(bytes(32 * 1024 * 1024))
            handle.name = "big.bin"
            self.stand.script.append((EARLY, 413, json.dumps(refusal).encode()))
            self.assertEqual(self.client.upload_file(handle), {**refusal, "status_code": 413})
        self.assertEqual(len(self.stand.requests), 2)
        self.assertEqual(self.client.get_profile(), OK)

    def test_a_download_arrives_byte_for_byte_and_a_refusal_has_its_status(self) -> None:
        transport = tz.ServerTransport(self.client, fetch=tz.build_fetcher(self.client), sleep=self.sleeps.append)
        self.stand.script.append((200, self.BYTES, {"Content-Type": "image/png"}))
        target = self.root / "in" / "p.png"
        self.assertEqual(transport.download("/user_uploads/1/ab/p.png", target, max_bytes=10**6), len(self.BYTES))
        self.assertEqual(target.read_bytes(), self.BYTES)
        self.assertEqual(self.stand.asked(), [("GET", "/user_uploads/1/ab/p.png")])
        self.assertIn("authorization", self.stand.requests[0]["headers"])
        del self.stand.requests[:]
        for path in ("/user_uploads/1/ab/图 一.png", "/user_uploads/1/ab/%E5%9B%BE%20%E4%B8%80.png"):
            self.stand.script.append((200, b"made up", {}))
            self.assertEqual(transport.download(path, target, max_bytes=10**6), 7)
        self.assertEqual(self.stand.asked(), [("GET", "/user_uploads/1/ab/%E5%9B%BE%20%E4%B8%80.png")] * 2)
        for status in (404, 302):
            self.stand.script.append((status, b"no", {"Location": "/elsewhere"}))
            with self.assertRaises(tz.ServerApiError) as raised:
                transport.download("/user_uploads/1/ab/p.png", target, max_bytes=10**6)
            self.assertEqual(raised.exception.status, status)
        self.assertEqual(self.sleeps, [])

    def test_a_large_file_goes_up_in_pieces_through_the_same_session(self) -> None:
        path = self.root / "large.bin"
        path.write_bytes(self.BYTES)
        pieces = -(-len(self.BYTES) // 100_000)
        self.stand.script.append((201, b"", {"Location": "/api/v1/tus/made-up-id"}))
        self.stand.script.extend((204, b"", {"Upload-Offset": str(min(len(self.BYTES), 100_000 * number))})
                                 for number in range(1, pieces))
        self.stand.script.append((200, b'{"url": "/user_uploads/1/cd/large.bin"}', {"Upload-Offset": str(len(self.BYTES))}))
        with mock.patch.object(tz, "TUS_THRESHOLD_BYTES", 1000), mock.patch.object(tz, "TUS_CHUNK_BYTES", 100_000):
            self.assertEqual(tz.ServerTransport(self.client).upload(path), ("/user_uploads/1/cd/large.bin", "large.bin"))
        made, *patches = self.stand.requests
        self.assertEqual((made["method"], made["path"], made["headers"]["upload-length"], made["headers"]["content-length"]),
                         ("POST", "/api/v1/tus/", str(len(self.BYTES)), "0"))
        self.assertEqual({request["method"] for request in patches}, {"PATCH"})
        self.assertEqual(b"".join(request["body"] for request in patches), self.BYTES)
        self.assertEqual([request["headers"]["upload-offset"] for request in patches],
                         [str(100_000 * number) for number in range(pieces)])


class Proxies(Case):

    def setUp(self) -> None:
        super().setUp()
        self.proxy = Stand()
        self.addCleanup(self.proxy.stop)
        environment = {name: value for name, value in os.environ.items() if name not in PROXY_NAMES}
        environment["http_proxy"] = f"http://ada:made%20up@127.0.0.1:{self.proxy.port}"
        patcher = mock.patch.dict(os.environ, environment, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_loopback_site_goes_past_every_proxy(self) -> None:
        for site in (f"http://127.0.0.1:{self.stand.port}", f"http://localhost:{self.stand.port}", f"localhost:{self.stand.port}"):
            client = self.make(site)
            self.assertFalse(client.session.trust_env, site)
            self.assertEqual(client.get_profile(), OK, site)
            self.assertEqual(client.send_once({"type": "stream", "to": 4, "topic": "t", "content": "x"}), OK)
        self.assertEqual(len(self.stand.requests), 6)
        self.assertEqual(self.proxy.requests, [])
        for site in ("http://[::1]:8391", "http://127.0.0.42:8391", "http://127.0.0.2:8391", "http://LOCALHOST:8391"):
            self.assertFalse(self.make(site).session.trust_env, site)
        for site in ("http://128.0.0.1:8391", "https://localhost.example.test", "chat.example.test", "http://127.0.0.1.example.test"):
            self.assertTrue(self.make(site).session.trust_env, site)
        with self.assertRaises(server_client.UnrecoverableNetworkError):
            self.make("http://127.0.0.42:1").get_profile()
        self.assertEqual(self.proxy.requests, [])

    def test_any_other_site_goes_through_the_proxy_of_the_environment(self) -> None:
        client = self.make("http://chat.example.test:8080")
        self.proxy.script.append({**OK, "user_id": 9})
        self.assertEqual(client.get_profile(), {**OK, "user_id": 9})
        request = self.proxy.requests[0]
        self.assertEqual((request["method"], request["path"]), ("GET", "http://chat.example.test:8080/api/v1/users/me"))
        self.assertEqual(request["headers"]["host"], "chat.example.test:8080")
        self.assertEqual(request["headers"]["proxy-authorization"], "Basic " + base64.b64encode(b"ada:made up").decode())
        self.assertIn("authorization", request["headers"])
        self.assertEqual(self.stand.requests, [])

    def test_no_proxy_is_kept_and_a_proxy_of_another_kind_is_not_gone_around(self) -> None:
        went: list[tuple[str, int]] = []

        def connect(connection: Any) -> None:
            went.append((connection.host, connection.port))
            raise OSError("made up: no connection in this test")

        with mock.patch.object(server_client.http.client.HTTPConnection, "connect", connect):
            with self.assertRaises(server_client.UnrecoverableNetworkError):
                self.make("http://chat.example.test:8080").get_profile()
            with mock.patch.dict(os.environ, {"no_proxy": "example.test"}):
                with self.assertRaises(server_client.UnrecoverableNetworkError):
                    self.make("http://chat.example.test:8080").get_profile()
        self.assertEqual(went, [("127.0.0.1", self.proxy.port), ("chat.example.test", 8080)])
        self.assertEqual(self.proxy.requests, [])
        with mock.patch.dict(os.environ, {"http_proxy": f"socks5://127.0.0.1:{self.proxy.port}"}):
            with self.assertRaises(server_client.UnrecoverableNetworkError) as raised:
                self.make("http://chat.example.test:8080").get_profile()
        self.assertIn("proxy", str(raised.exception.__cause__))
        self.assertEqual(str(raised.exception), "a proxy is set that this client cannot use (socks5); it speaks to http:// proxies only")
        self.assertEqual(self.proxy.requests, [])


class KeyFile(Case):
    def build(self, text: str, bom: bool = False) -> Any:
        path = self.root / "rc"
        path.write_bytes((b"\xef\xbb\xbf" if bom else b"") + text.encode())
        client = tz.build_client(path, builtin=True)
        self.addCleanup(client.session.close)
        return client

    def test_the_key_file_with_and_without_a_byte_order_mark(self) -> None:
        text = f"[api]\nemail = {EMAIL}\nkey = {KEY}\nsite = http://127.0.0.1:{self.stand.port}\n"
        for bom in (False, True):
            client = self.build(text, bom)
            self.assertIsInstance(client, server_client.Client)
            self.assertEqual((client.email, client.api_key, client.base_url),
                             (EMAIL, KEY, f"http://127.0.0.1:{self.stand.port}/api/"))
            self.assertEqual(client.get_profile(), OK)
            self.assertEqual(tz.ServerTransport(client).server_url, f"http://127.0.0.1:{self.stand.port}")
        self.assertEqual(len(self.stand.requests), 2)

    def test_the_address_made_of_site(self) -> None:
        for site, address in (
            ("https://chat.example.test", "https://chat.example.test/api/"),
            ("https://chat.example.test/", "https://chat.example.test/api/"),
            ("https://chat.example.test/api", "https://chat.example.test/api/"),
            ("chat.example.test", "https://chat.example.test/api/"),
            ("localhost:9991", "http://localhost:9991/api/"),
            ("http://127.0.0.1:8391///", "http://127.0.0.1:8391/api/"),
            ("https://chat.example.test/wand", "https://chat.example.test/wand/api/"),
        ):
            self.assertEqual(self.build(f"[api]\nemail={EMAIL}\nkey={KEY}\nsite={site}\n").base_url, address, site)

    def test_what_is_wrong_in_the_file_is_said_without_a_value_of_it(self) -> None:
        base = f"[api]\nemail={EMAIL}\nkey={KEY}\nsite=https://chat.example.test\n"
        for more in ("insecure=maybe\n", "client_cert_key=/nonexistent/made-up.key\n", "cert_bundle=/nonexistent/made-up.pem\n"):
            with self.assertRaises(KeyfileError) as raised:
                self.build(base + more)
            self.assertNotIn("made-up", str(raised.exception))
            self.assertNotIn(KEY, str(raised.exception))
        with self.assertRaises(KeyfileError):
            self.build(f"[api]\nemail={EMAIL}\nsite=https://chat.example.test\n")
        with self.assertLogs(server_client.log, "WARNING"):
            self.build(base + "insecure=TRUE\n")


@unittest.skipUnless(shutil.which("openssl"), "no openssl to make a certificate with")
class Tls(Case):

    def setUp(self) -> None:
        super().setUp()
        self.cert, key = self.root / "cert.pem", self.root / "key.pem"
        made = subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=127.0.0.1",
             "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", str(key), "-out", str(self.cert)],
            capture_output=True, text=True, timeout=120)
        if made.returncode != 0:
            self.skipTest("openssl made no certificate")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.cert, key)
        self.secure = Stand(context)
        self.addCleanup(self.secure.stop)
        self.site = f"https://127.0.0.1:{self.secure.port}"

    def test_a_certificate_the_bundle_of_the_key_file_knows(self) -> None:
        client = self.make(self.site, cert_bundle=str(self.cert))
        self.secure.script.append({**OK, "user_id": 9})
        self.assertEqual(client.get_profile(), {**OK, "user_id": 9})
        self.assertEqual(client.send_message({"type": "stream", "to": 4, "topic": "t", "content": "x"}), OK)
        self.assertEqual(len({request["connection"] for request in self.secure.requests}), 1, "kept open")
        handle = io.BytesIO(Files.BYTES)
        handle.name = "p.png"
        self.assertEqual(client.upload_file(handle), OK)
        self.assertEqual(file_in(self.secure.requests[-1]["body"])[1], Files.BYTES)

    def test_a_certificate_nobody_knows_is_refused_unless_the_key_file_says_insecure(self) -> None:
        with self.assertRaises(server_client.UnrecoverableNetworkError) as raised:
            self.make(self.site).get_profile()
        self.assertRegex(str(raised.exception), r"^TLS failed: certificate verify failed: \w")
        self.assertNotIn("127.0.0.1", str(raised.exception))
        with self.assertRaises(server_client.SSLError):
            self.make(self.site).send_once({"type": "stream", "to": 4, "topic": "t", "content": "x"})
        self.assertEqual(self.secure.requests, [])
        with self.assertLogs(server_client.log, "WARNING"):
            client = self.make(self.site, insecure=True)
        self.assertEqual(client.get_profile(), OK)
        empty = self.root / "empty.pem"
        empty.write_text("made up\n")
        with self.assertRaises(server_client.UnrecoverableNetworkError) as raised:
            self.make(self.site, cert_bundle=str(empty)).get_profile()
        self.assertTrue(str(raised.exception).startswith("TLS could not be set up: "), raised.exception)
        self.assertNotIn(str(self.root), str(raised.exception))


if __name__ == "__main__":
    unittest.main()
