
from __future__ import annotations

import http.server
import json
import socket
import tempfile
import threading
import time
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from coding_wand import transport_server as tz

SLOW = 200_000
PICTURE = bytes(range(256)) * 1200


def _file_in(body: bytes) -> bytes:
    boundary = body[:body.index(b"\r\n")]
    part = body[body.index(b'filename="'):]
    return part[part.index(b"\r\n\r\n") + 4:part.index(b"\r\n" + boundary)]


class _Line(http.server.BaseHTTPRequestHandler):

    def _next(self) -> str:
        self.server.tries += 1
        return self.server.script.pop(0) if self.server.script else "ok"

    def _cut(self) -> None:
        self.close_connection = True
        self.connection.shutdown(socket.SHUT_RDWR)

    def _answer(self, status: int, body: bytes, kind: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        if 300 <= status < 400:
            self.send_header("Location", "/user_uploads/elsewhere")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if not self.path.startswith("/user_uploads/"):
            self._answer(200, b'{"result": "success", "msg": "", "server_version": "10.0", "server_feature_level": 300}')
            return
        what = self._next()
        if what == "drop":
            self.send_response(200)
            self.send_header("Content-Length", str(len(PICTURE)))
            self.end_headers()
            self.wfile.write(PICTURE[:100_000])
            self._cut()
        elif what == "ok":
            self._answer(200, PICTURE, "image/png")
        else:
            self._answer(int(what), b"no")

    def do_POST(self) -> None:
        what = self._next()
        if what == "drop":
            self.rfile.read(1000)
            self._cut()
            return
        if what == "stall":
            self.server.go.wait(30)
            self.close_connection = True
            return
        left, parts = int(self.headers["Content-Length"]), []
        while left:
            part = self.rfile.read(min(left, 10_000))
            if not part:
                return
            left -= len(part)
            parts.append(part)
            if what == "slow":
                time.sleep(len(part) / SLOW)
        self.server.bodies.append(b"".join(parts))
        if what == "lost":
            self._cut()
            return
        if what in ("ok", "slow"):
            self.server.stored = _file_in(self.server.bodies[-1])
            self._answer(200, json.dumps({"result": "success", "msg": "", "url": "/user_uploads/1/ab/p.png",
                                          "filename": "p.png"}).encode())
        elif what == "413 json":
            self._answer(413, b'{"result": "error", "msg": "File too large", "code": "BAD_REQUEST"}')
        else:
            self._answer(int(what), b"<html>not json</html>")

    def log_message(self, *args: object) -> None:
        pass


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, *args: object) -> None:
        pass


class SlowLine(unittest.TestCase):
    BUILTIN = False

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.server = _Server(("127.0.0.1", 0), _Line)
        self.server.script, self.server.bodies, self.server.tries = [], [], 0
        self.server.stored = None
        self.server.go = threading.Event()
        self.addCleanup(self.server.go.set)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        rc = self.root / "rc"
        rc.write_text("[api]\nemail=bot@example.test\nkey=made-up-key\n"
                      f"site=http://127.0.0.1:{self.server.server_address[1]}\n")
        client = tz.build_client(rc, builtin=self.BUILTIN)
        self.addCleanup(lambda: client.session and client.session.close())
        self.sleeps: list[float] = []
        self.transport = tz.ServerTransport(client, sleep=self.sleeps.append, fetch=tz.build_fetcher(client))
        self.picture = self.root / "p.png"
        self.picture.write_bytes(PICTURE)

    def scale(self, **values: float) -> None:
        for name, value in values.items():
            patcher = mock.patch.object(tz, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)


    def test_a_file_whose_first_request_broke_is_stored_whole(self) -> None:
        for trouble in ("lost", "502"):
            with self.subTest(trouble):
                self.server.script, self.server.stored = [trouble], None
                url, _ = self.transport.upload(self.picture)
                self.assertEqual(url, "/user_uploads/1/ab/p.png")
                self.assertEqual(len(self.server.stored), len(PICTURE), "bytes of the stored file")
                self.assertEqual(self.server.stored, PICTURE)

    def test_the_time_an_upload_gets(self) -> None:
        self.assertEqual([tz.upload_seconds(size) for size in (0, 100_000, 1_000_000, 50_000_000)],
                         [60.0, 60.0, 500.0, 1800.0])

    def test_a_file_on_a_slow_line_arrives_in_the_time_its_size_gives(self) -> None:
        self.scale(UPLOAD_MIN_SECONDS=0.5, UPLOAD_BYTES_PER_SECOND=50_000)
        self.server.script = ["slow"]
        self.assertEqual(self.transport.upload(self.picture), ("/user_uploads/1/ab/p.png", "p.png"))
        self.assertEqual((self.server.tries, self.sleeps), (1, []))
        self.assertIn(PICTURE, self.server.bodies[0])

    def test_a_post_sent_once_is_not_there_twice_when_its_answer_was_lost(self) -> None:
        for trouble, raised in (("lost", OSError), ("502", tz.ServerApiError)):
            self.server.script, self.server.tries, self.server.bodies = [trouble], 0, []
            with self.assertRaises(raised) as failed:
                self.transport.send_once(stream_id=2, topic="接口", content="改好了")
            self.assertFalse(tz.is_refusal(failed.exception), trouble)
            self.assertEqual((self.server.tries, self.sleeps), (1, []), trouble)
            self.assertEqual(urllib.parse.parse_qs(self.server.bodies[0].decode()),
                             {"type": ["stream"], "to": ["2"], "topic": ["接口"], "content": ["改好了"]})

    def test_one_that_used_up_its_time_is_not_tried_again_at_once(self) -> None:
        self.scale(UPLOAD_MIN_SECONDS=0.5, UPLOAD_MAX_SECONDS=0.5)
        large = self.root / "large.bin"
        large.write_bytes(bytes(16_000_000))
        for trouble, path in (("slow", self.picture),
                              ("stall", large)):
            self.server.script, self.server.tries = [trouble], 0
            with self.assertRaises(tz.ServerApiError) as raised:
                self.transport.upload(path)
            self.assertEqual((self.server.tries, self.sleeps), (1, []), trouble)
            self.assertIn("used up its", str(raised.exception))
            self.assertFalse(tz.given_up(raised.exception), trouble)

    def test_an_upload_that_is_cut_once_arrives_whole_on_the_second_try(self) -> None:
        for trouble in ("drop", "lost", "502"):
            self.server.script, self.server.tries, self.server.bodies = [trouble], 0, []
            self.sleeps.clear()
            with self.assertLogs(tz.log, "WARNING"):
                self.assertEqual(self.transport.upload(self.picture)[0], "/user_uploads/1/ab/p.png")
            self.assertEqual((self.server.tries, self.sleeps), (2, [2.0]), trouble)
            self.assertIn(PICTURE, self.server.bodies[-1], "the file from its beginning, not what was left to read")

    def test_three_tries_and_no_more(self) -> None:
        self.server.script = ["503"] * 5
        with self.assertRaises(tz.ServerApiError) as raised, self.assertLogs(tz.log, "WARNING"):
            self.transport.upload(self.picture)
        self.assertEqual((raised.exception.status, self.server.tries), (503, 3))

    def test_a_refusal_is_not_tried_again(self) -> None:
        for answer in ("413", "413 json", "400", "301", "308"):
            self.server.script, self.server.tries = [answer], 0
            with self.assertRaises(tz.ServerApiError) as raised:
                self.transport.upload(self.picture)
            self.assertEqual((raised.exception.status, self.server.tries), (int(answer[:3]), 1), answer)
            self.assertTrue(tz.given_up(raised.exception), "nor by the outbox")
            if "json" not in answer:
                self.assertIn(f"HTTP {answer}", str(raised.exception), "what the log says")
        self.assertEqual(self.sleeps, [])


    def test_a_download_that_is_cut_once_arrives(self) -> None:
        for trouble in ("drop", "502"):
            self.server.script, self.server.tries = [trouble], 0
            self.sleeps.clear()
            target = self.root / "in" / f"{trouble}.png"
            with self.assertLogs(tz.log, "WARNING"):
                size = self.transport.download("/user_uploads/1/ab/p.png", target, max_bytes=1_000_000)
            self.assertEqual((size, self.server.tries, self.sleeps), (len(PICTURE), 2, [2.0]), trouble)
            self.assertEqual(target.read_bytes(), PICTURE)

    def test_a_download_gives_up_after_three_and_not_there_or_too_large_at_once(self) -> None:
        target = self.root / "in" / "p.png"
        for script, tries, limit in ((["drop"] * 5, 3, 1_000_000), (["404"], 1, 1_000_000), ([], 1, 1000)):
            self.server.script, self.server.tries = list(script), 0
            with self.assertRaises((OSError, tz.ServerApiError)):
                self.transport.download("/user_uploads/1/ab/p.png", target, max_bytes=limit)
            self.assertEqual(self.server.tries, tries, script)
            self.assertEqual(list(target.parent.iterdir()), [], "nothing half-written stays")


class SlowLineOwnClient(SlowLine):
    BUILTIN = True


if __name__ == "__main__":
    unittest.main()
