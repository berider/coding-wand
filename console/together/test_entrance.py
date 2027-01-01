
from __future__ import annotations

import http.client
import json
import re
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from together.pair import REPO
from together.stack import MACHINES_PREFIX, PASS_EXACT, PASS_PREFIX, Entrance, passes, to_machines

TEMPLATE = REPO / "deploy" / "console" / "nginx-site.conf.in"


def proxied(machines: bool) -> tuple[set[str], set[str]]:
    keep, drop = ("@MACHINES@", "@NO_MACHINES@") if machines else ("@NO_MACHINES@", "@MACHINES@")
    template = "".join(line.removeprefix(keep) for line in TEMPLATE.read_text(encoding="utf-8").splitlines(keepends=True)
                       if not line.startswith(drop))
    exact, prefix = set(), set()
    for found in re.finditer(r"^\s*location\s+(=\s+)?(\S+)\s*\{([^}]*)\}", template, re.MULTILINE):
        if "proxy_pass" in found.group(3):
            (exact if found.group(1) else prefix).add(found.group(2))
    return exact, prefix


class _Upstream(BaseHTTPRequestHandler):

    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        pass

    def _serve(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode("utf-8") if length else ""
        if self.path == "/c/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            self.server.go_on.wait(30)
            self.wfile.write(b": ping\n\n")
            self.close_connection = True
            return
        said = json.dumps({"method": self.command, "path": self.path, "body": body, "port": self.server.server_address[1],
                           "headers": {name.lower(): value for name, value in self.headers.items()}}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Set-Cookie", "one=1; Path=/")
        self.send_header("Set-Cookie", "two=2; Path=/")
        self.send_header("Content-Length", str(len(said)))
        self.end_headers()
        self.wfile.write(said)

    do_GET = do_POST = do_PUT = _serve


class EntranceRules(unittest.TestCase):
    def test_it_passes_what_the_nginx_template_proxies_and_nothing_else(self) -> None:
        exact, prefix = proxied(machines=False)
        self.assertTrue(exact and prefix, "no proxied location found in the template")
        for path in exact:
            self.assertTrue(passes(path), path)
        for path in prefix:
            self.assertTrue(passes(path) or passes(path + "/x"), path)
        self.assertLessEqual(set(PASS_EXACT), exact)
        self.assertLessEqual(set(PASS_PREFIX), prefix)
        for path in ("/favicon.ico", "/index.html", "/robots.txt", "/api/v1/messages", "/c", "/static", "/authx",
                     "/user_uploads", "/sw.js.map", "/apple-touch-icon.png", "/.well-known/x", "//", "/c../x"):
            self.assertFalse(passes(path), path)

    def test_with_machines_the_bots_api_goes_to_the_third_listener(self) -> None:
        exact, prefix = proxied(machines=True)
        plain_exact, plain_prefix = proxied(machines=False)
        self.assertEqual(prefix - plain_prefix, set(MACHINES_PREFIX))
        self.assertEqual(plain_prefix - prefix, set())
        self.assertTrue(all(path.startswith(MACHINES_PREFIX) for path in exact - plain_exact), exact - plain_exact)
        for path in exact - plain_exact:
            self.assertTrue(to_machines(path, None), path)
        self.assertTrue(to_machines("/user_uploads/1/ab/x.txt", "Basic bWFkZTp1cA=="))
        self.assertFalse(to_machines("/user_uploads/1/ab/x.txt", None), "the page's downloads stay with the phone listener")
        self.assertFalse(to_machines("/c/me", "Basic bWFkZTp1cA=="))


class EntranceForwards(unittest.TestCase):
    def setUp(self) -> None:
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
        self.upstream.daemon_threads = True
        self.upstream.go_on = threading.Event()
        self.entrance = Entrance(self.upstream.server_address[1])
        for server in (self.upstream, self.entrance):
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        self.addCleanup(self.upstream.go_on.set)

    def ask(self, method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None):
        connection = http.client.HTTPConnection("127.0.0.1", self.entrance.server_address[1], timeout=30)
        self.addCleanup(connection.close)
        connection.request(method, path, body=body, headers=headers or {})
        return connection.getresponse()

    def test_a_passed_request_arrives_with_nginxs_headers_and_its_answer_comes_back_whole(self) -> None:
        answer = self.ask("POST", "/c/send?x=1", b'{"a": 1}', {"X-Real-IP": "203.0.113.9", "X-Forwarded-For": "203.0.113.9",
                                                             "Cookie": "zcba=made-up", "X-ZCB": "1"})
        self.assertEqual(answer.status, 200)
        self.assertEqual(answer.headers.get_all("Set-Cookie"), ["one=1; Path=/", "two=2; Path=/"])
        seen = json.loads(answer.read())
        self.assertEqual((seen["method"], seen["path"], seen["body"]), ("POST", "/c/send?x=1", '{"a": 1}'))
        self.assertEqual(seen["headers"]["x-real-ip"], "127.0.0.1")
        self.assertNotIn("x-forwarded-for", seen["headers"])
        self.assertEqual(seen["headers"]["host"], self.entrance.origin.partition("://")[2])
        self.assertEqual((seen["headers"]["cookie"], seen["headers"]["x-zcb"]), ("zcba=made-up", "1"))
        self.assertEqual(self.entrance.report(), {"refused": [], "passed": 1})

    def test_any_other_path_is_404_here_and_never_reaches_the_service(self) -> None:
        for method, path in (("GET", "/favicon.ico"), ("POST", "/api/v1/zcb/link/poll"), ("GET", "/c")):
            answer = self.ask(method, path, b"{}" if method == "POST" else None)
            self.assertEqual((path, answer.status), (path, 404))
            self.assertIn(b"404 Not Found", answer.read())
        self.assertEqual(self.entrance.report(), {"refused": [["GET", "/favicon.ico"], ["POST", "/api/v1/zcb/link/poll"],
                                                              ["GET", "/c"]], "passed": 0})
        self.assertEqual(self.entrance.report(), {"refused": [], "passed": 0})

    def test_an_answer_is_handed_on_as_it_arrives(self) -> None:
        answer = self.ask("GET", "/c/events")
        self.assertEqual(answer.status, 200)
        self.assertEqual(answer.fp.readline(), b": connected\n")
        self.assertFalse(self.upstream.go_on.is_set())
        self.upstream.go_on.set()
        self.assertEqual(answer.read(), b"\n: ping\n\n")

    def test_with_machines_the_bots_requests_go_to_the_third_listener(self) -> None:
        third = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
        third.daemon_threads = True
        threading.Thread(target=third.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(third.server_close)
        self.addCleanup(third.shutdown)
        self.entrance.machines_port = third.server_address[1]
        basic = {"Authorization": "Basic bWFkZTp1cA=="}
        for path, headers, port in (("/api/v1/users/me", {}, third), ("/user_uploads/1/ab/x.txt", basic, third),
                                    ("/user_uploads/1/ab/x.txt", {}, self.upstream), ("/c/me", basic, self.upstream)):
            answer = self.ask("GET", path, None, headers)
            self.assertEqual((path, answer.status), (path, 200))
            seen = json.loads(answer.read())
            self.assertEqual((path, seen["port"]), (path, port.server_address[1]), "the listener that answered")
            self.assertEqual(seen["headers"]["host"], self.entrance.origin.partition("://")[2])
        self.assertEqual(self.entrance.report(), {"refused": [], "passed": 4})

    def test_no_service_is_a_502(self) -> None:
        self.upstream.shutdown()
        self.upstream.server_close()
        answer = self.ask("GET", "/c/me")
        self.assertEqual(answer.status, 502)
        self.assertIn(b"502 Bad Gateway", answer.read())


if __name__ == "__main__":
    unittest.main()
