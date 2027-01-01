
from __future__ import annotations

import contextlib
import http.client
import io
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from zcb_auth import Auth, totp
from zcb_auth.__main__ import main

from .test_auth import Clock


class Handler(BaseHTTPRequestHandler):

    protocol_version = "HTTP/1.1"
    auth: Auth

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def answer(self) -> None:
        path, _, query = self.path.partition("?")
        length = int(self.headers.get("Content-Length") or 0)
        if length > Auth.MAX_BODY:
            status, headers, body = 413, [("Content-Type", "application/json")], b'{"code": "TOO_LARGE"}'
            self.close_connection = True
        elif path == "/auth" or path.startswith("/auth/"):
            status, headers, body = self.auth.handle(self.command, path, query, self.headers, self.rfile.read(length),
                                                     self.client_address[0])
        else:
            self.rfile.read(length)
            identity = self.auth.check(self.headers)
            headers = [("Content-Type", "application/json")]
            if identity is None:
                status, body = 401, b'{"code": "LOGIN"}'
            else:
                status = 200
                body = json.dumps({"user": identity.user_name, "session": identity.session_id}).encode("utf-8")
                if identity.set_cookie:
                    headers.append(("Set-Cookie", identity.set_cookie))
        self.send_response(status)
        for key, value in headers:
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = answer


class InAHost(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="zcb-auth-test-")
        self.addCleanup(tmp.cleanup)
        self.clock = Clock()
        self.ended: list[str] = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), type("BoundHandler", (Handler,), {}))
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.origin = f"http://127.0.0.1:{self.port}"
        self.auth = Auth(os.path.join(tmp.name, "auth.db"), origin=self.origin, app_name="测试台", insecure_cookies=True,
                         on_session_end=self.ended.append, now=self.clock)
        self.auth._sleep = lambda seconds: None
        self.server.RequestHandlerClass.auth = self.auth
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        self.addCleanup(self.auth.close)
        self.addCleanup(thread.join, 10)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method: str, path: str, data: Any = None, cookie: str | None = None,
                **headers: str) -> tuple[int, dict[str, str], bytes]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            if cookie:
                headers["Cookie"] = cookie
            body = None if data is None else json.dumps(data).encode("utf-8")
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            return response.status, {key.lower(): value for key, value in response.getheaders()}, response.read()
        finally:
            connection.close()

    def test_a_device_s_life_over_http_with_many_requests_at_once(self) -> None:
        secret = totp.new_secret()
        self.auth.store.add_user("ada", "owner", secret, self.clock())
        page = {"X-ZCB": "1", "Origin": self.origin}

        status, headers, body = self.request("GET", "/auth/")
        self.assertEqual((status, headers["content-type"], headers["x-frame-options"]),
                         (200, "text/html; charset=utf-8", "DENY"))
        self.assertIn(b'data-t="closedTitle"', body)
        self.assertEqual(self.request("GET", "/c/me")[0], 401)

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(["--db", self.auth.store.path, "link", "ada"], now=self.clock), 0)
        url = out.getvalue().split()[-1]
        self.assertTrue(url.startswith(self.origin + "/auth/enroll#"), url)
        enrol = {"token": url.partition("#")[2], "code": totp.code_at(secret, self.clock()), "device_name": "电脑"}
        self.assertEqual(self.request("POST", "/auth/enroll", enrol)[0], 403)
        elsewhere = {"X-ZCB": "1", "Origin": "http://evil.example.test"}
        self.assertEqual(self.request("POST", "/auth/enroll", enrol, **elsewhere)[0], 403)
        self.assertEqual(self.request("POST", "/auth/enroll", {"pad": "x" * Auth.MAX_BODY}, **page)[0], 413)
        status, headers, body = self.request("POST", "/auth/enroll", enrol, **page)
        self.assertEqual(status, 200, body)
        cookie = headers["set-cookie"].split(";")[0]
        self.assertTrue(cookie.startswith("zcba="))
        self.assertEqual(headers["cache-control"], "no-store")

        status, headers, body = self.request("GET", "/c/me", cookie=cookie)
        session = json.loads(body)["session"]
        self.assertEqual((status, json.loads(body)["user"]), (200, "ada"))
        self.assertIn(b"/auth/static/devices.js", self.request("GET", "/auth/", cookie=cookie)[2])
        self.assertEqual(self.request("GET", "/auth/static/devices.js")[1]["content-type"],
                         "text/javascript; charset=utf-8")

        results: list[int] = []
        start = threading.Barrier(12)

        def many(number: int) -> None:
            start.wait()
            for round_ in range(15):
                if number % 3 == 0:
                    results.append(self.request("POST", "/auth/enroll", {"token": "x", "code": "000000"},
                                                **page, **{"User-Agent": f"stranger {number}"})[0])
                elif number % 3 == 1:
                    results.append(self.request("GET", "/auth/state", cookie=cookie)[0])
                else:
                    results.append(self.request("GET", "/c/me", cookie=cookie)[0])
                    self.auth.sweep()

        threads = [threading.Thread(target=many, args=(number,)) for number in range(12)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual(len(results), 12 * 15, "requests that did not come back")
        self.assertEqual(sorted(set(results)), [200, 403, 429])
        self.assertEqual((results.count(403), results.count(429), results.count(200)), (10, 50, 120))

        self.clock.tick(86400)
        self.assertEqual(self.request("GET", "/c/me", cookie=cookie)[1].get("set-cookie", "").split(";")[0], cookie)
        self.assertNotIn("set-cookie", self.request("GET", "/c/me", cookie=cookie)[1])
        status, headers, body = self.request("POST", "/auth/logout", cookie=cookie, **page)
        self.assertEqual((status, headers["set-cookie"].split(";")[0]), (200, "zcba="))
        self.assertEqual(self.ended, [session])
        self.assertEqual(self.request("GET", "/c/me", cookie=cookie)[0], 401)


if __name__ == "__main__":
    unittest.main()
