
from __future__ import annotations

import base64
import email.message
import json
import socket
import time
import unittest

import re
from pathlib import Path

from tests.fake_auth import COOKIE
from tests.helpers import EventStream, Instance, Phone, raw_exchange
from zcb_console import phone_api
from zcb_console.server import API_CSP, API_HEADERS, BASE_HEADERS, PAGE_CSP, Response, log_safe_target
from zcb_console.uploads import PERMISSIONS_POLICY, UPLOAD_HEADERS

POWERS = ("accelerometer=(), camera=(), clipboard-read=(), clipboard-write=(self), display-capture=(), geolocation=(), "
          "gyroscope=(), magnetometer=(), microphone=(self), midi=(), payment=(), usb=()")
AUTH_POWERS = POWERS.replace("microphone=(self)", "microphone=()")
BASE = {"x-content-type-options": "nosniff", "referrer-policy": "no-referrer", "x-frame-options": "DENY",
        "cross-origin-opener-policy": "same-origin", "cross-origin-resource-policy": "same-origin",
        "permissions-policy": POWERS}
CONSOLE = Path(__file__).resolve().parents[1]
UPLOAD_CSP = "sandbox; default-src 'none'; frame-ancestors 'none'"


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.instance = Instance()
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.port = self.instance.phone_port
        self.ada = self.instance.person("Ada", 1, role="owner")

    def cookie_line(self) -> bytes:
        return f"Cookie: {COOKIE}={self.ada.cookie}\r\n".encode()


class Framing(Base):

    def smuggled(self) -> bytes:
        return b"GET /c/me HTTP/1.1\r\nHost: x\r\n" + self.cookie_line() + b"\r\n"

    def test_get_with_a_body_is_refused_and_closed(self) -> None:
        inner = self.smuggled()
        outer = b"GET /static/nothing HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n" % len(inner) + inner
        answer = raw_exchange(self.port, outer)
        self.assertTrue(answer.startswith(b"HTTP/1.1 400"), answer[:60])
        self.assertEqual(answer.count(b"HTTP/1.1 "), 1, answer)
        self.assertNotIn(b'"user"', answer)

    def test_unread_body_of_any_method_closes(self) -> None:
        inner = self.smuggled()
        for line in (b"POST /c/nothing HTTP/1.1", b"DELETE /c/me HTTP/1.1", b"POST /c/me HTTP/1.1", b"PATCH /c/send HTTP/1.1",
                     b"POST /c/attach HTTP/1.1"):
            outer = line + b"\r\nHost: x\r\nX-ZCB: 1\r\nContent-Length: %d\r\n\r\n" % len(inner) + inner
            answer = raw_exchange(self.port, outer)
            self.assertEqual(answer.count(b"HTTP/1.1 "), 1, (line, answer))
            self.assertIn(b"Connection: close", answer)

    def test_bad_lengths(self) -> None:
        for headers in (b"Content-Length: 5\r\nContent-Length: 5\r\n", "Content-Length: ²\r\n".encode(),
                        b"Content-Length: " + b"9" * 40 + b"\r\n", b"Content-Length: -1\r\n",
                        b"Content-Length: 0x10\r\n", b"Transfer-Encoding: chunked\r\n",
                        b"Transfer-Encoding: identity\r\nContent-Length: 2\r\n"):
            for path in (b"/c/send", b"/auth/verify"):
                answer = raw_exchange(self.port, b"POST " + path + b" HTTP/1.1\r\nHost: x\r\nX-ZCB: 1\r\n" + headers + b"\r\n{}")
                self.assertTrue(answer.startswith(b"HTTP/1.1 400"), (headers, answer[:80]))
                self.assertEqual(answer.count(b"HTTP/1.1 "), 1)
                self.assertIn(b'"code": "BAD_REQUEST"', answer)
        self.assertEqual(self.instance.auth.handled, [])
        self.assertEqual(self.ada.json("GET", "/c/me")[0], 200)

    def test_keep_alive_still_works_without_a_body(self) -> None:
        two = (b"GET /c/me HTTP/1.1\r\nHost: x\r\n" + self.cookie_line() + b"\r\n") * 2
        self.assertEqual(raw_exchange(self.port, two).count(b"HTTP/1.1 200"), 2)

    def test_stdlib_errors_are_json(self) -> None:
        for raw in (b"GARBAGE\r\n\r\n", b"HEAD / HTTP/1.1\r\nHost: x\r\n\r\n",
                    b"OPTIONS / HTTP/1.1\r\nHost: x\r\n\r\n", b"GET /" + b"a" * 70000 + b" HTTP/1.1\r\n\r\n",
                    b"GET / HTTP/1.1\r\n" + b"X-A: b\r\n" * 120 + b"\r\n", b"TRACE /c/me HTTP/1.1\r\nHost: x\r\n\r\n",
                    b"CONNECT example.test:443 HTTP/1.1\r\n\r\n"):
            answer = raw_exchange(self.port, raw)
            head = answer.split(b"\r\n\r\n", 1)[0].lower()
            self.assertTrue(answer.startswith(b"HTTP/1."), answer[:60])
            self.assertNotIn(b"text/html", head, raw[:20])
            for key, value in {**BASE, "content-security-policy": API_CSP, "cache-control": "no-store"}.items():
                self.assertIn(f"{key}: {value}".encode().lower(), head, (raw[:20], key))
            if not raw.startswith(b"HEAD"):
                self.assertIn(b'"code"', answer, raw[:20])

    def test_what_a_parser_or_the_database_would_choke_on_is_a_bad_request(self) -> None:
        cid = self.ada.new("/srv/work/ada")["id"]
        lone = "\\ud800"
        for raw in (b"[" * 100000, b'{"conversation": ' * 10000, b"\xff\xfe", b"null", b'"text"',
                    f'{{"conversation": {cid}, "content": "{lone}"}}'.encode(),
                    f'{{"conversation": {cid}, "content": "x", "client_id": "{lone}"}}'.encode()):
            status, data = self.ada.json("POST", "/c/send", raw=raw, headers={"Content-Type": "application/json"})
            self.assertEqual((status, data["code"]), (400, "BAD_REQUEST"), raw[:40])
        for path, body in (("/c/rename", f'{{"conversation": {cid}, "title": "{lone}"}}'),
                           ("/c/new", f'{{"backend": "claude", "cwd": "/srv/work/ada/{lone}"}}'),
                           ("/c/new", f'{{"backend": "claude", "cwd": "/srv/work/ada", "title": "a{lone}"}}'),
                           ("/c/action", f'{{"conversation": {cid}, "action": "stop", "args": "{lone}"}}')):
            status, data = self.ada.json("POST", path, raw=body.encode(), headers={"Content-Type": "application/json"})
            self.assertEqual((status, data["code"]), (400, "BAD_REQUEST"), body)
        self.assertEqual(len(self.ada.messages(cid)), 1)


class Limits(Base):
    def test_a_full_listener_says_so_once_a_minute(self) -> None:
        self.app.stop()
        self.instance.config.max_connections = 2
        app = self.instance.make_app()
        phone_port, _ = app.start()
        self.addCleanup(app.stop)
        server = app.servers[0]
        now = [1000.0]
        server.clock = lambda: now[0]
        idle = [socket.create_connection(("127.0.0.1", phone_port), timeout=5) for _ in range(2)]
        self.addCleanup(lambda: [sock.close() for sock in idle])
        time.sleep(0.3)
        with self.assertLogs("zcb_console", level="WARNING") as logs:
            for _ in range(5):
                self.assertTrue(raw_exchange(phone_port, b"GET / HTTP/1.1\r\nHost: x\r\n\r\n").startswith(b"HTTP/1.1 503"))
            now[0] += 61
            self.assertTrue(raw_exchange(phone_port, b"GET / HTTP/1.1\r\nHost: x\r\n\r\n").startswith(b"HTTP/1.1 503"))
        lines = [line.split(":", 2)[2] for line in logs.output]
        self.assertEqual(lines, ["PhoneHandler: all 2 connections are in use; 1 refused with 503 BUSY",
                                 "PhoneHandler: all 2 connections are in use; 5 refused with 503 BUSY"])

    def test_connection_cap(self) -> None:
        self.app.stop()
        self.instance.config.max_connections = 2
        app = self.instance.make_app()
        phone_port, _ = app.start()
        self.addCleanup(app.stop)
        idle = [socket.create_connection(("127.0.0.1", phone_port), timeout=5) for _ in range(2)]
        time.sleep(0.3)
        answer = raw_exchange(phone_port, b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
        self.assertTrue(answer.startswith(b"HTTP/1.1 503"), answer[:60])
        self.assertIn(b'"code": "BUSY"', answer)
        head = answer.split(b"\r\n\r\n", 1)[0].lower()
        for key, value in {**BASE, "content-security-policy": API_CSP, "cache-control": "no-store"}.items():
            self.assertIn(f"{key}: {value}".encode().lower(), head, key)
        self.assertEqual(head.count(b"\r\n"), 4 + len(API_HEADERS), "each header once")
        for sock in idle:
            sock.close()
        time.sleep(0.3)
        self.assertTrue(raw_exchange(phone_port, b"GET /c/me HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
                        .startswith(b"HTTP/1.1 401"))


    def kept(self, slots: int = 4, wait: float | None = 0.3) -> tuple[int, int]:
        self.app.stop()
        self.instance.config.max_connections = slots
        (self.instance.static / "small.js").write_bytes(b"// made up\n" * 200)
        app = self.instance.make_app()
        if wait is not None:
            app.next_request_seconds = wait
        ports = app.start()
        self.addCleanup(app.stop)
        self.kept_auth = app.auth
        return ports

    def asked(self, port: int, request: bytes = b"GET /static/small.js HTTP/1.1\r\nHost: x\r\n\r\n") -> socket.socket:
        sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        self.addCleanup(sock.close)
        sock.sendall(request)
        self.assertTrue(self.answer(sock).startswith(b"HTTP/1.1 200"))
        return sock

    def answer(self, sock: socket.socket) -> bytes:
        data = b""
        while b"\r\n\r\n" not in data:
            more = sock.recv(65536)
            self.assertTrue(more, data[:200])
            data += more
        head, _, body = data.partition(b"\r\n\r\n")
        length = int(re.search(rb"(?i)content-length: (\d+)", head).group(1))
        while len(body) < length:
            more = sock.recv(65536)
            self.assertTrue(more, head)
            body += more
        return data

    def test_an_answered_connection_does_not_keep_its_place_for_long(self) -> None:
        from zcb_console.server import NEXT_REQUEST_SECONDS, BaseRequestHandler

        self.assertEqual(NEXT_REQUEST_SECONDS, 5.0)
        self.assertEqual(self.app.servers[0].RequestHandlerClass.idle_timeout, NEXT_REQUEST_SECONDS)
        self.assertGreaterEqual(BaseRequestHandler.timeout, 60, "a request in progress keeps the long one")
        phone_port, _ = self.kept(slots=4, wait=0.3)
        held = [self.asked(phone_port) for _ in range(4)]
        deadline = time.monotonic() + 20
        for sock in held:
            sock.settimeout(max(0.1, deadline - time.monotonic()))
            self.assertEqual(sock.recv(100), b"", "the connection was not closed")
        self.assertLess(time.monotonic(), deadline)
        answer = raw_exchange(phone_port, b"GET /static/small.js HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        self.assertTrue(answer.startswith(b"HTTP/1.1 200"), answer[:60])

    def test_only_the_wait_for_the_next_request_is_short(self) -> None:
        phone_port, bot_port = self.kept(slots=8, wait=0.3)
        request = b"GET /static/small.js HTTP/1.1\r\nHost: x\r\n\r\n"
        first = socket.create_connection(("127.0.0.1", phone_port), timeout=10)
        self.addCleanup(first.close)
        time.sleep(1.0)
        first.sendall(request)
        self.assertTrue(self.answer(first).startswith(b"HTTP/1.1 200"))
        again = self.asked(phone_port)
        again.sendall(request[:20])
        time.sleep(1.0)
        again.sendall(request[20:])
        self.assertTrue(self.answer(again).startswith(b"HTTP/1.1 200"))
        self.assertEqual(raw_exchange(phone_port, request * 2).count(b"HTTP/1.1 200"), 2)
        self.assertIsNone(self.app.servers[1].RequestHandlerClass.idle_timeout)
        email, key = self.instance.bot_key()
        basic = base64.b64encode(f"{email}:{key}".encode()).decode()
        bot = (f"GET /api/v1/users/me HTTP/1.1\r\nHost: x\r\nAuthorization: Basic {basic}\r\n\r\n").encode()
        kept = self.asked(bot_port, bot)
        time.sleep(1.0)
        kept.sendall(bot)
        self.assertTrue(self.answer(kept).startswith(b"HTTP/1.1 200"))

    def test_a_slow_body_under_auth_holds_no_connection(self) -> None:
        phone_port, _ = self.kept(slots=4, wait=None)
        handled = self.kept_auth.handled

        def slow(line: bytes) -> socket.socket:
            sock = socket.create_connection(("127.0.0.1", phone_port), timeout=10)
            self.addCleanup(sock.close)
            sock.sendall(line + b" HTTP/1.1\r\nHost: x\r\nX-ZCB: 1\r\nContent-Length: 900\r\n\r\nx")
            return sock

        def whole(sock: socket.socket) -> bytes:
            data = b""
            while True:
                try:
                    more = sock.recv(65536)
                except socket.timeout:
                    self.fail(f"the connection was kept waiting for the body; so far: {data[:200]!r}")
                if not more:
                    return data
                data += more

        for path in (b"/auth/../c/upload/x", b"/auth/../c/upload/part", b"/auth/./enroll", b"/auth//enroll",
                     b"/auth/enroll/..", b"/auth/enrol%6c", b"/auth/%2e%2e/c/upload", b"/auth/.", b"/auth//"):
            held = [slow(b"POST " + path) for _ in range(4)]
            for sock in held:
                answer = whole(sock)
                self.assertTrue(answer.startswith(b"HTTP/1.1 404"), (path, answer[:80]))
                self.assertIn(b"Connection: close", answer)
            self.assertEqual(handled, [], path)
            answer = raw_exchange(phone_port, b"GET /static/small.js HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
            self.assertTrue(answer.startswith(b"HTTP/1.1 200"), (path, answer[:60]))
        for line in (b"POST /auth/nothing", b"POST /auth/state", b"POST /auth/", b"POST /auth", b"PUT /auth/enroll",
                     b"DELETE /auth/verify", b"POST /auth/static/enroll.js", b"POST /auth/enroll/"):
            del handled[:]
            held = [slow(line) for _ in range(4)]
            for sock in held:
                answer = whole(sock)
                self.assertTrue(answer.startswith(b"HTTP/1.1 200"), (line, answer[:80]))
                self.assertIn(b"Connection: close", answer)
            method, _, path = line.decode().partition(" ")
            self.assertEqual([(call["method"], call["path"], call["body"]) for call in handled], [(method, path, b"")] * 4)
            answer = raw_exchange(phone_port, b"GET /static/small.js HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
            self.assertTrue(answer.startswith(b"HTTP/1.1 200"), (line, answer[:60]))
        del handled[:]
        body = b'{"code": "123456"}'
        request = b"POST /auth/verify HTTP/1.1\r\nHost: x\r\nX-ZCB: 1\r\nContent-Length: %d\r\n\r\n" % len(body) + body
        self.assertEqual(raw_exchange(phone_port, request * 2).count(b"HTTP/1.1 200"), 2)
        self.assertEqual([call["body"] for call in handled], [body] * 2)
        self.assertEqual(self.kept_auth.BODY_PATHS, {"/auth/enroll", "/auth/verify", "/auth/link", "/auth/revoke",
                                                     "/auth/logout", "/auth/logout-all"})

    def test_client_address_header_rule(self) -> None:
        class Fake:
            def __init__(self, peer: str, headers: dict[str, str]) -> None:
                self.peer = peer
                self.headers = email.message.Message()
                for key, value in headers.items():
                    self.headers[key] = value

        app = self.app
        self.assertEqual(app.client_address(Fake("127.0.0.1", {"X-Real-IP": "198.51.100.1"})), "198.51.100.1")
        self.assertEqual(app.client_address(Fake("203.0.113.5", {"X-Real-IP": "198.51.100.1"})), "203.0.113.5")
        self.assertEqual(app.client_address(Fake("127.0.0.1", {"X-Forwarded-For": "198.51.100.1"})), "127.0.0.1")
        self.assertEqual(app.client_address(Fake("127.0.0.1", {"X-Real-IP": "not an ip"})), "127.0.0.1")
        app.config.client_ip_header = ""
        self.assertEqual(app.client_address(Fake("127.0.0.1", {"X-Real-IP": "198.51.100.1"})), "127.0.0.1")

    def test_the_audit_line_names_the_client_as_nginx_names_it(self) -> None:
        conversation = self.ada.new("/srv/work/ada")
        self.ada.json("POST", "/c/stop", {"conversation": conversation["id"]}, headers={"X-Real-IP": "198.51.100.9"})
        self.assertEqual(self.instance.auth.audits[-1][0::3], (1, "198.51.100.9"))

    def test_the_access_log_keeps_nothing_private_of_the_request_line(self) -> None:
        self.assertEqual(log_safe_target("/c/sessions?q=secret"), "/c/sessions?…")
        self.assertEqual(log_safe_target("/user_uploads/2/ab/RhCteeTQ8QkJPLaI9hbCkGeR/diary.png?download=1"), "/user_uploads/2/…?…")
        self.assertEqual(log_safe_target("/c/me"), "/c/me")
        self.assertEqual(log_safe_target("/static/" + "a" * 192), "/static/" + "a" * 192)
        self.assertEqual(log_safe_target("/static/" + "a" * 8000 + "?q=1"), "/static/" + "a" * 192 + "…?…")
        self.assertEqual(log_safe_target("/user_uploads/2/" + "a" * 8000), "/user_uploads/2/…")

    def test_a_file_name_no_disk_takes_is_not_found(self) -> None:
        anon = Phone(self.port)
        with self.assertLogs("zcb_console", "INFO") as logs:
            for name in ("a" * 300, "js/" + "b" * 300 + ".js", "%E4%B8%AD" * 90 + ".css", "a/" * 3000 + "a.js"):
                status, _, body = anon.request("GET", "/static/" + name)
                self.assertEqual((status, json.loads(body)["code"]), (404, "NOT_FOUND"), name[:20])
            time.sleep(0.2)
        self.assertEqual([record.levelname for record in logs.records], ["INFO"] * 4, logs.output)
        self.assertEqual(logs.records[0].getMessage(), '127.0.0.1 "GET /static/' + "a" * 192 + '… HTTP/1.1" 404 -')
        self.assertLess(max(len(record.getMessage()) for record in logs.records), 260)

    def test_the_access_log_names_the_client_as_nginx_names_it(self) -> None:
        def lines(send) -> list[str]:
            with self.assertLogs("zcb_console", "INFO") as logs:
                send()
                time.sleep(0.2)
            return [record.getMessage() for record in logs.records]

        anon = Phone(self.port)
        said = lines(lambda: anon.request("GET", "/c/me?probe=made-up-secret", headers={"X-Real-IP": "198.51.100.9"}))
        self.assertEqual(said, ['198.51.100.9 "GET /c/me?… HTTP/1.1" 401 -'])
        said = lines(lambda: self.ada.request("POST", "/auth/verify", {"code": "123456"},
                                              headers={"X-Real-IP": "2001:db8::7"}))
        self.assertEqual(said, ['2001:db8::7 "POST /auth/verify HTTP/1.1" 200 -'])
        self.assertNotIn(self.ada.cookie, " ".join(said))
        for value in ("not an address", '198.51.100.9" 200 "GET /forged', "198.51.100.9, 203.0.113.1"):
            said = lines(lambda: anon.request("GET", "/c/me", headers={"X-Real-IP": value}))
            self.assertEqual(said, ['127.0.0.1 "GET /c/me HTTP/1.1" 401 -'], value)
        said = lines(lambda: raw_exchange(self.port, b"GARBAGE\r\n\r\n"))
        self.assertEqual(len(said), 1, said)
        self.assertTrue(said[0].startswith("127.0.0.1 "), said)
        email_, key = self.instance.bot_key()
        basic = {"Authorization": "Basic " + base64.b64encode(f"{email_}:{key}".encode()).decode(),
                 "X-Real-IP": "198.51.100.9"}
        said = lines(lambda: Phone(self.instance.bot_port).request("GET", "/api/v1/users/me", headers=basic))
        self.assertEqual(said, ['127.0.0.1 "GET /api/v1/users/me HTTP/1.1" 200 -'])

    def test_the_janitor_does_the_login_modules_housekeeping(self) -> None:
        app = self.instance.make_app()
        self.addCleanup(app.stop)
        app.janitor_seconds = 0.001
        calls = []

        def sweep() -> None:
            calls.append(len(calls))
            if len(calls) == 1:
                raise RuntimeError("the login module's database is locked")
        app.auth.sweep = sweep
        with self.assertLogs("zcb_console", "ERROR"):
            app.start()
            deadline = time.monotonic() + 5
            while len(calls) < 2 and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertGreaterEqual(len(calls), 2)


class HeadersOnEveryAnswer(Base):

    def check(self, headers: dict[str, str], policy: str, what: str, cache: str | None = "no-store") -> None:
        for key, value in BASE.items():
            self.assertEqual(headers.get(key), value, (what, key))
        self.assertEqual(headers.get("content-security-policy"), policy, what)
        if cache is not None:
            self.assertEqual(headers.get("cache-control"), cache, what)

    def test_one_list_for_both_listeners_the_uploads_and_the_login_module(self) -> None:
        from zcb_auth.auth import PERMISSIONS_POLICY as AUTH_POLICY, SECURITY_HEADERS

        self.assertEqual({key.lower(): value for key, value in BASE_HEADERS}, BASE)
        for name, headers in (("an upload", UPLOAD_HEADERS), ("the login module", SECURITY_HEADERS), ("the API", API_HEADERS)):
            wanted = set(BASE_HEADERS)
            if headers is SECURITY_HEADERS:
                wanted = {(key, AUTH_POWERS if key == "Permissions-Policy" else value) for key, value in wanted}
            self.assertLessEqual(wanted, set(headers), name)
            self.assertEqual(len({key.lower() for key, _ in headers}), len(headers), f"{name}: a header twice")
        self.assertEqual((PERMISSIONS_POLICY, AUTH_POLICY), (POWERS, AUTH_POWERS))

    def test_the_page_is_allowed_the_powers_its_scripts_use_and_no_other(self) -> None:
        uses = {
            r"navigator\.clipboard\.writeText|execCommand\(.copy.\)": ("clipboard-write",),
            r"navigator\.clipboard\.read": ("clipboard-read",),
            r"getUserMedia": ("microphone", "camera"),
            r"getDisplayMedia": ("display-capture",),
            r"navigator\.geolocation": ("geolocation",),
            r"requestMIDIAccess": ("midi",),
            r"PaymentRequest": ("payment",),
            r"navigator\.usb": ("usb",),
            r"DeviceMotionEvent|DeviceOrientationEvent|new Accelerometer|new Gyroscope|new Magnetometer":
                ("accelerometer", "gyroscope", "magnetometer"),
        }
        allowed = {feature for feature, who in re.findall(r"([a-z-]+)=\(([^)]*)\)", POWERS) if who == "self"}
        self.assertEqual({who for _, who in re.findall(r"([a-z-]+)=\(([^)]*)\)", POWERS)}, {"", "self"})
        scripts = [path for folder in ("zcb_console/static/js", "zcb_console/static", "zcb_auth/static")
                   for path in (CONSOLE / folder).glob("*.js")]
        self.assertGreater(len(scripts), 20)
        text = "\n".join(path.read_text(encoding="utf-8") for path in scripts)
        needed = set()
        for pattern, powers in uses.items():
            if re.search(pattern, text):
                self.assertTrue(set(powers) & allowed, f"a script uses {pattern}: allow one of {powers} in PERMISSIONS_POLICY")
                needed |= set(powers) & allowed
        self.assertEqual(allowed, needed, "a power the header allows that no script of the pages uses")

    def test_an_answer_that_names_no_header_gets_them_where_every_answer_passes(self) -> None:
        bare = ("GET", re.compile(r"/c/bare"), lambda app, request: Response(200, b"x", [("Content-Type", "text/plain")]))
        own = ("GET", re.compile(r"/c/own"), lambda app, request: Response(200, b"x", [
            ("Content-Type", "text/plain"), ("Cache-Control", "max-age=5"), ("content-security-policy", "default-src 'self'")]))
        phone_api.ROUTES[:0] = [bare, own]
        self.addCleanup(lambda: [phone_api.ROUTES.remove(route) for route in (bare, own)])
        status, headers, body = Phone(self.port).request("GET", "/c/bare")
        self.assertEqual((status, body), (200, b"x"))
        self.check(headers, API_CSP, "a bare answer")
        connection = raw_exchange(self.port, b"GET /c/own HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        head = connection.split(b"\r\n\r\n", 1)[0].decode().lower()
        self.assertEqual(re.findall(r"(?m)^cache-control: (.*)\r$", head + "\r"), ["max-age=5"])
        self.assertEqual(re.findall(r"(?m)^content-security-policy: (.*)\r$", head + "\r"), ["default-src 'self'"])
        for key, value in BASE.items():
            self.assertEqual(head.count(f"\r\n{key}: "), 1, key)

    def test_the_page_policy_loads_nothing_from_elsewhere_and_no_inline_script(self) -> None:
        directives = dict(part.strip().split(" ", 1) for part in PAGE_CSP.split(";"))
        self.assertEqual(directives["default-src"], "'self'")
        self.assertEqual(directives["script-src"], "'self'")
        self.assertEqual(directives["style-src"], "'self'")
        self.assertEqual(directives["connect-src"], "'self'")
        self.assertEqual((directives["frame-ancestors"], directives["frame-src"], directives["object-src"], directives["base-uri"]),
                         ("'none'", "'none'", "'none'", "'none'"))
        for value in directives.values():
            for word in value.split():
                self.assertIn(word, ("'self'", "'none'", "blob:", "data:"), value)
        self.assertNotIn("data:", directives["script-src"] + directives["connect-src"] + directives["default-src"])

    def test_every_kind_of_answer(self) -> None:
        static = self.instance.static
        (static / "index.html").write_text("<!doctype html>")
        (static / "sw.js").write_text("// sw")
        (static / "app.css").write_text("body{}")
        conversation = self.ada.new("/srv/work/ada")
        _, up = self.ada.upload("a.html", b"<script>alert(1)</script>")
        anon = Phone(self.port)
        for phone, method, path, body, status in (
                (self.ada, "GET", "/c/me", None, 200),
                (self.ada, "GET", "/c/conversations", None, 200),
                (self.ada, "GET", f"/c/buttons?conversation={conversation['id']}", None, 200),
                (self.ada, "POST", "/c/send", {"conversation": conversation["id"], "content": "x"}, 200),
                (self.ada, "POST", "/c/send", {"conversation": conversation["id"]}, 400),
                (anon, "GET", "/c/me", None, 401),
                (self.ada, "POST", "/c/new", {"backend": "claude", "cwd": "/etc"}, 403),
                (self.ada, "GET", "/c/messages?conversation=999", None, 404),
                (self.ada, "GET", "/nothing/here", None, 404),
                (self.ada, "DELETE", "/c/me", None, 405),
                (self.ada, "GET", "/c/choices", None, 502),
                (self.ada, "GET", "/c/upload/state?id=nope", None, 404),
                (self.ada, "GET", "/api/v1/users/me", None, 404)):
            got, headers, _ = phone.request(method, path, body)
            self.assertEqual(got, status, path)
            self.check(headers, API_CSP, f"{method} {path}")
            self.assertEqual(headers["content-type"], "application/json; charset=utf-8", path)
        status, headers, _ = self.ada.request("POST", "/c/send", raw=b"x" * (256 * 1024 + 1))
        self.assertEqual(status, 413)
        self.check(headers, API_CSP, "413")
        self.app.chat.conversation_views = lambda *args, **kwargs: 1 / 0
        with self.assertLogs("zcb_console", "ERROR"):
            status, headers, body = self.ada.request("GET", "/c/conversations")
        self.assertEqual((status, json.loads(body)), (500, {"error": "服务器内部错误", "code": "INTERNAL"}))
        self.check(headers, API_CSP, "500")
        for path in ("/", "/sw.js", "/static/app.css"):
            status, headers, _ = anon.request("GET", path)
            self.assertEqual(status, 200, path)
            self.check(headers, PAGE_CSP, path, cache="no-cache")
        status, headers, _ = anon.request("GET", "/static/missing.js")
        self.assertEqual(status, 404)
        self.check(headers, API_CSP, "static 404")
        for extra, status in (({}, 200), ({"Range": "bytes=0-3"}, 206), ({"Range": "bytes=999-"}, 416)):
            got, headers, _ = self.ada.request("GET", up["url"], headers=extra)
            self.assertEqual(got, status)
            self.check(headers, API_CSP if status == 416 else UPLOAD_CSP, f"upload {status}",
                       cache="no-store" if status == 416 else "private, no-store")
        stream = EventStream(self.ada)
        self.addCleanup(stream.close)
        self.check(stream.headers, API_CSP, "events")
        status, headers, _ = anon.request("GET", "/auth/")
        self.assertEqual(status, 200)
        self.check(headers, PAGE_CSP, "/auth/")


class NoWayThrough(Base):

    def test_the_bots_routes_do_not_exist_on_the_phone_listener(self) -> None:
        email_, key = self.instance.bot_key()
        basic = {"Authorization": "Basic " + base64.b64encode(f"{email_}:{key}".encode()).decode()}
        for method, path in (("GET", "/api/v1/users/me"), ("GET", "/api/v1/messages"), ("POST", "/api/v1/messages"),
                             ("POST", "/api/v1/register"), ("GET", "/api/v1/events"), ("POST", "/api/v1/user_uploads"),
                             ("POST", "/api/v1/zcb/link/poll"), ("POST", "/api/v1/zcb/link/answer"),
                             ("GET", "/api/v1/server_settings"), ("PATCH", "/api/v1/messages/1")):
            for phone in (self.ada, Phone(self.port)):
                status, data = phone.json(method, path, {} if method != "GET" else None, headers=basic)
                self.assertEqual((status, data["code"]), (404, "NOT_FOUND"), path)
        _, up = self.ada.upload("a.txt", b"a")
        self.assertEqual(Phone(self.port).request("GET", up["url"], headers=basic)[0], 401)

    def test_both_listeners_bind_loopback(self) -> None:
        for server in self.app.servers:
            self.assertEqual(server.server_address[0], "127.0.0.1")


if __name__ == "__main__":
    unittest.main()
