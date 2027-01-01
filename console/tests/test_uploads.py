
from __future__ import annotations

import json
import os
import socket
import time
import unittest

from tests.fake_auth import COOKIE
from tests.helpers import Instance, Phone
from zcb_console import server
from zcb_console.config import BOT_USER_ID
from zcb_console.uploads import DONE_SECONDS, MAX_UNFINISHED, PART_BYTES, RESUME_SECONDS, UploadError


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.instance = Instance()
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.ming = self.instance.person("小明", 1, role="owner")
        self.hong = self.instance.person("小红", 2)
        self.ming_id = 10
        self.tmp = self.instance.dir / "uploads" / ".tmp"

    def fetch(self, url: str) -> bytes:
        status, _, body = self.ming.request("GET", url)
        self.assertEqual(status, 200)
        return body


class PlainUploadTests(Base):
    def test_upload_and_how_it_is_served(self) -> None:
        status, up = self.ming.upload("../照片.PNG", b"\x89PNG fake")
        self.assertEqual(status, 200, up)
        self.assertEqual(set(up), {"id", "name", "size", "type", "url", "image"})
        self.assertEqual((up["name"], up["size"], up["type"], up["image"]), ("照片.PNG", 9, "image/png", True))
        self.assertIsInstance(up["id"], int)
        status, headers, body = self.ming.request("GET", up["url"])
        self.assertEqual((status, body), (200, b"\x89PNG fake"))
        self.assertEqual(headers["content-type"], "image/png")
        self.assertTrue(headers["content-disposition"].startswith("inline"))
        self.assertEqual(headers["x-content-type-options"], "nosniff")
        self.assertEqual(headers["content-security-policy"], "sandbox; default-src 'none'; frame-ancestors 'none'")
        self.assertEqual(headers["cache-control"], "private, no-store")
        self.assertEqual(headers["x-frame-options"], "DENY")
        self.assertEqual(headers["referrer-policy"], "no-referrer")
        self.assertEqual(headers["accept-ranges"], "bytes")
        self.assertIn((1, "upload", f"upload={up['id']} bytes=9", "127.0.0.1"), self.instance.auth.audits)

    def test_the_view_says_which_upload_is_a_picture(self) -> None:
        for name, image in (("a.png", True), ("b.JPG", True), ("c.jpeg", True), ("d.gif", True), ("e.webp", True),
                            ("voice.webm", False), ("song.mp3", False), ("drawing.svg", False), ("scan.bmp", False),
                            ("photo.heic", False), ("page.png.html", False), ("png", False), ("notes.txt", False)):
            status, up = self.ming.upload(name, b"bytes")
            self.assertEqual((status, up["image"]), (200, image), name)
            _, headers, _ = self.ming.request("GET", up["url"])
            self.assertEqual(headers["content-type"].startswith("image/") and headers["content-disposition"].startswith("inline"),
                             image, name)
        cid = self.ming.new("/srv/work/小明")["id"]
        status, sent = self.ming.json("POST", "/c/send", {"conversation": cid, "content": "看图", "uploads": [up["id"]]})
        self.assertEqual(status, 200, sent)
        picture = self.ming.upload("f.png", b"png")[1]
        self.ming.json("POST", "/c/send", {"conversation": cid, "content": "", "uploads": [picture["id"]]})
        shown = [m["uploads"] for m in self.ming.messages(cid)[-2:]]
        self.assertEqual([[u["image"] for u in uploads] for uploads in shown], [[False], [True]])
        self.assertEqual(shown[1], [picture])
        status, started = self.ming.json("POST", "/c/upload/start", {"name": "g.gif", "size": 3})
        status, done = self.ming.json("PUT", f"/c/upload/part?id={started['id']}&offset=0", raw=b"gif",
                                      headers={"Content-Type": "application/octet-stream"})
        self.assertEqual((status, done["done"], done["image"], done["type"]), (200, True, True, "image/gif"))

    def test_an_upload_is_never_served_as_active_content(self) -> None:
        for name in ("page.html", "page.HTM", "drawing.svg", "script.js", "app.xhtml", "picture.png.html", "data.xml",
                     "noextension", "doc.pdf"):
            status, up = self.ming.upload(name, b"<script>alert(1)</script>")
            self.assertEqual(status, 200, up)
            status, headers, _ = self.ming.request("GET", up["url"])
            self.assertEqual((status, headers["content-type"]), (200, "application/octet-stream"), name)
            self.assertTrue(headers["content-disposition"].startswith("attachment;"), name)
            self.assertEqual(headers["x-content-type-options"], "nosniff")
            self.assertIn("sandbox", headers["content-security-policy"])

    def test_ranges(self) -> None:
        _, up = self.ming.upload("声音.mp3", b"0123456789")
        for header, expected in (("bytes=0-3", (206, "bytes 0-3/10", b"0123")), ("bytes=4-", (206, "bytes 4-9/10", b"456789")),
                                 ("bytes=-3", (206, "bytes 7-9/10", b"789")), ("bytes=8-99", (206, "bytes 8-9/10", b"89"))):
            status, headers, body = self.ming.request("GET", up["url"], headers={"Range": header})
            self.assertEqual((status, headers["content-range"], body), expected, header)
            self.assertEqual(headers["content-type"], "audio/mpeg")
        for header in ("bytes=10-", "bytes=-0"):
            status, headers, body = self.ming.request("GET", up["url"], headers={"Range": header})
            self.assertEqual((status, headers["content-range"]), (416, "bytes */10"), header)
            self.assertEqual(json.loads(body)["code"], "RANGE_NOT_SATISFIABLE")
        for header in ("bytes=0-1,3-4", "lines=0-1", "bytes=5-2", "bytes=x"):
            status, _, body = self.ming.request("GET", up["url"], headers={"Range": header})
            self.assertEqual((status, body), (200, b"0123456789"), header)

    def test_download_parameter(self) -> None:
        _, picture = self.ming.upload("画.png", b"\x89PNG fake")
        status, headers, body = self.ming.request("GET", picture["url"] + "?download=1")
        self.assertEqual((status, body), (200, b"\x89PNG fake"))
        self.assertTrue(headers["content-disposition"].startswith("attachment;"))
        self.assertEqual(headers["content-type"], "image/png")
        status, headers, _ = self.ming.request("GET", picture["url"] + "?download=1", headers={"Range": "bytes=0-3"})
        self.assertEqual((status, headers["content-range"]), (206, "bytes 0-3/9"))
        self.assertEqual(self.hong.request("GET", picture["url"] + "?download=1")[0], 404)
        self.assertEqual(Phone(self.instance.phone_port).request("GET", picture["url"] + "?download=1")[0], 401)

    def test_upload_limits(self) -> None:
        self.app.uploads.max_file_bytes = 100
        status, data = self.ming.upload("big.bin", b"x" * 101)
        self.assertEqual((status, data["code"]), (413, "TOO_LARGE"))
        self.app.uploads.max_file_bytes = 1000
        self.app.uploads.max_total_bytes = 150
        self.assertEqual(self.ming.upload("a.bin", b"x" * 100)[0], 200)
        status, data = self.ming.upload("b.bin", b"x" * 100)
        self.assertEqual((status, data["code"]), (507, "STORAGE_FULL"))
        status, data = self.ming.json("PUT", "/c/upload", raw=b"x")
        self.assertEqual((status, data["code"]), (400, "BAD_REQUEST"))
        self.assertEqual(self.ming.json("PUT", "/c/upload?name=" + "n" * 1001, raw=b"x")[0], 400)
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_person_quota_and_rate(self) -> None:
        self.app.uploads.max_person_bytes = 100
        self.assertEqual(self.ming.upload("a.bin", b"x" * 80)[0], 200)
        status, data = self.ming.upload("b.bin", b"x" * 30)
        self.assertEqual((status, data["code"]), (507, "STORAGE_FULL"))
        self.assertEqual(self.hong.upload("c.bin", b"x" * 30)[0], 200)
        temp, handle = self.app.uploads.temp_file()
        with handle:
            handle.write(b"y" * 200)
        self.app.uploads.adopt(temp, "bot.bin", BOT_USER_ID)
        self.app.config.uploads_per_minute = 2
        self.app.uploads.max_person_bytes = 10 ** 6
        statuses = [self.ming.upload(f"r{i}.bin", b"r") for i in range(3)]
        self.assertEqual((statuses[-1][0], statuses[-1][1]["code"]), (429, "TOO_MANY"))

    def test_upload_needs_content_length(self) -> None:
        sock = socket.create_connection(("127.0.0.1", self.instance.phone_port), timeout=10)
        try:
            sock.sendall(f"PUT /c/upload?name=a HTTP/1.1\r\nHost: x\r\nX-ZCB: 1\r\nCookie: {COOKIE}={self.ming.cookie}\r\n"
                         "Transfer-Encoding: chunked\r\n\r\n1\r\nx\r\n0\r\n\r\n".encode())
            answer = sock.recv(4096)
        finally:
            sock.close()
        self.assertTrue(answer.startswith(b"HTTP/1.1 400"), answer[:40])
        self.assertIn(b"Connection: close", answer)

    def test_upload_paths_refused(self) -> None:
        _, up = self.ming.upload("n.txt", b"n")
        (self.instance.dir / "uploads" / "secret.txt").write_text("no")
        for bad in (up["url"].rsplit("/", 1)[0] + "/other.txt", up["url"].replace("/2/", "/3/"),
                    "/user_uploads/2/../../config.json", "/user_uploads/2/ab/..%2F..%2Fconfig.json/x",
                    "/user_uploads/2/secret.txt", "/user_uploads/../config.json", "/user_uploads/2/.tmp/x/y",
                    "/user_uploads//etc/passwd", "/user_uploads/2/" + up["url"].split("/")[3] + "/../secret.txt"):
            status, _, body = self.ming.request("GET", bad)
            self.assertEqual(status, 404, bad)
            self.assertNotIn(b"no", body.replace(b"not", b""), bad)

    def test_a_link_in_place_of_a_stored_file_is_not_followed(self) -> None:
        _, up = self.ming.upload("n.txt", b"n")
        stored = self.app.uploads.file_path(self.app.store.upload(up["id"])["path_id"])
        outside = self.instance.root / "outside.txt"
        outside.write_text("never")
        stored.unlink()
        stored.symlink_to(outside)
        self.assertEqual(self.ming.request("GET", up["url"])[0], 404)

    def test_failed_adopt_leaves_nothing(self) -> None:
        original = self.app.store.tx

        def broken():
            raise OSError("disk full")
        self.app.store.tx = broken
        try:
            with self.assertLogs("zcb_console", "ERROR"):
                status, data = self.ming.upload("a.txt", b"abc")
        finally:
            self.app.store.tx = original
        self.assertEqual((status, data["code"]), (500, "INTERNAL"))
        self.assertEqual([p for p in (self.instance.dir / "uploads").rglob("*") if p.is_file()], [])

    def test_temp_cleared_at_start(self) -> None:
        leftover = self.tmp / "up-left"
        leftover.write_bytes(b"x")
        self.instance.make_app().store.close()
        self.assertFalse(leftover.exists())


class NeverSentTests(Base):

    def setUp(self) -> None:
        super().setUp()
        self.now = time.time()
        self.app.chat.clock = lambda: self.now
        self.cid = self.ming.new("/srv/work/小明")["id"]

    def round_after(self, days: float) -> None:
        self.now += days * 86400
        self.app._janitor_round(server.RETIRE_ROUNDS)

    def there(self, up: dict) -> bool:
        row = self.app.store.upload(up["id"])
        return row is not None and self.app.uploads.file_path(row["path_id"]).exists()

    def test_its_room_is_free_again_after_seven_days(self) -> None:
        self.app.uploads.max_person_bytes = 100
        up = self.ming.upload("没发出去.bin", b"x" * 99)[1]
        path = self.app.uploads.file_path(self.app.store.upload(up["id"])["path_id"])
        self.round_after(6.9)
        self.assertTrue(self.there(up))
        self.assertEqual(self.ming.upload("b.bin", b"xx")[0], 507)
        with self.assertLogs("zcb_console", level="INFO") as logs:
            self.round_after(0.2)
        self.assertIn("1 uploads that were never sent removed", "\n".join(logs.output))
        self.assertFalse(path.exists())
        self.assertEqual(self.ming.request("GET", up["url"])[0], 404)
        self.assertEqual(self.app.store.upload_bytes_of(self.ming_id), 0)
        self.assertEqual(self.ming.upload("b.bin", b"xx")[0], 200)
        self.assertEqual(self.ming.json("POST", "/c/send", {"conversation": self.cid, "content": "看", "uploads": [up["id"]]})[0], 404)

    def test_what_any_message_names_stays_however_old(self) -> None:
        sent, typed, elsewhere = (self.ming.upload(f"{name}.txt", name.encode())[1] for name in ("sent", "typed", "elsewhere"))
        self.assertEqual(self.ming.json("POST", "/c/send", {"conversation": self.cid, "content": "", "uploads": [sent["id"]]})[0], 200)
        self.assertEqual(self.ming.send(self.cid, f"见 {typed['url']}")[0], 200)
        self.app.store.set_owner(self.ming_id, False)
        named = self.app.chat.bot_send("没有这个会话", f"[x]({elsewhere['url']})")
        self.assertIsNone(self.app.store.message(named)["conversation_id"])
        path, handle = self.app.uploads.temp_file()
        with handle:
            handle.write(b"report")
        bots = self.app.uploads.adopt(path, "报告.md", BOT_USER_ID)
        self.ming.json("POST", "/c/archive", {"conversation": self.cid, "archived": True})
        self.round_after(400)
        self.assertEqual([self.there(up) for up in (sent, typed, elsewhere, {"id": bots.id})], [True] * 4)


class HeldConnectionTests(Base):

    def slow(self, phone: Phone, name: str, length: int = 2000, sent: bytes = b"x", path: str | None = None) -> socket.socket:
        sock = socket.create_connection(("127.0.0.1", self.instance.phone_port), timeout=10)
        self.addCleanup(sock.close)
        sock.sendall(f"PUT {path or '/c/upload?name=' + name} HTTP/1.1\r\nHost: x\r\nX-ZCB: 1\r\n"
                     f"Cookie: {COOKIE}={phone.cookie}\r\nContent-Length: {length}\r\n\r\n".encode() + sent)
        return sock

    def receiving(self, person: int, count: int) -> None:
        deadline = time.monotonic() + 10
        while self.app.uploads._receiving.get(person, 0) != count:
            self.assertLess(time.monotonic(), deadline, f"never {count} bodies in hand: {self.app.uploads._receiving}")
            time.sleep(0.01)

    @staticmethod
    def answer(sock: socket.socket) -> tuple[int, dict]:
        raw = b""
        try:
            while chunk := sock.recv(65536):
                raw += chunk
        except ConnectionResetError:
            if not raw:
                raise
        head, _, body = raw.partition(b"\r\n\r\n")
        return int(head.split()[1]), json.loads(body)

    def test_four_bodies_of_one_person_at_once_and_the_fifth_is_refused(self) -> None:
        held = [self.slow(self.hong, f"slow{n}.bin") for n in range(4)]
        self.receiving(11, 4)
        status, data = self.hong.upload("第五个.txt", b"hello")
        self.assertEqual((status, data["code"]), (429, "TOO_MANY"))
        self.assertIn("4", data["error"])
        started = self.hong.json("POST", "/c/upload/start", {"name": "大.bin", "size": 10})[1]["id"]
        status, data = self.hong.json("PUT", f"/c/upload/part?id={started}&offset=0", raw=b"abc")
        self.assertEqual((status, data["code"]), (429, "TOO_MANY"))
        self.assertEqual(self.hong.json("GET", f"/c/upload/state?id={started}")[1], {"offset": 0, "size": 10})
        self.assertEqual(self.ming.upload("机主的.txt", b"hello")[0], 200)
        self.assertEqual(self.hong.json("GET", "/c/me")[0], 200)
        held[0].close()
        self.receiving(11, 3)
        self.assertEqual(self.hong.upload("第五个.txt", b"hello")[0], 200)
        for sock in held[1:]:
            sock.close()
        self.receiving(11, 0)
        self.assertEqual(self.app.uploads._reserved_by, {11: 10})

    def test_a_body_that_comes_a_byte_at_a_time_ends_at_its_deadline(self) -> None:
        self.app.uploads.grace, self.app.uploads.floor = 0.3, 10_000.0
        began = time.monotonic()
        sock = self.slow(self.hong, "滴.bin")
        answered: list = []
        try:
            for _ in range(200):
                sock.sendall(b"x")
                time.sleep(0.02)
                if self.app.uploads._receiving.get(11, 0) == 0 and time.monotonic() - began > 0.3:
                    break
            answered.append(self.answer(sock))
        except OSError:
            pass
        self.assertLess(time.monotonic() - began, 8.0)
        if answered:
            self.assertEqual((answered[0][0], answered[0][1]["code"]), (408, "TOO_SLOW"))
        self.receiving(11, 0)
        self.assertEqual((self.app.uploads._reserved_by, list(self.tmp.iterdir())), ({}, []))
        self.assertEqual(self.app.store.all("SELECT id FROM uploads"), [])

    def test_a_body_that_goes_silent_ends_at_its_deadline_and_says_so(self) -> None:
        self.app.uploads.grace, self.app.uploads.floor = 0.3, 10_000.0
        began = time.monotonic()
        with self.assertLogs("zcb_console", level="INFO") as logs:
            status, data = self.answer(self.slow(self.hong, "静.bin"))
        self.assertEqual((status, data["code"]), (408, "TOO_SLOW"))
        self.assertTrue(0.4 < time.monotonic() - began < 8.0, time.monotonic() - began)
        self.assertTrue(any("upload broke (too slow): person 11, 1 of 2000 bytes" in line for line in logs.output), logs.output)
        self.assertEqual(self.hong.upload("快.bin", b"y" * 2000)[0], 200)

    def test_a_part_cut_by_its_deadline_keeps_what_arrived(self) -> None:
        self.app.uploads.grace, self.app.uploads.floor = 0.3, 10_000.0
        started = self.hong.json("POST", "/c/upload/start", {"name": "大.bin", "size": 3000})[1]["id"]
        status, data = self.answer(self.slow(self.hong, "", sent=b"a" * 700, path=f"/c/upload/part?id={started}&offset=0"))
        self.assertEqual((status, data["code"]), (408, "TOO_SLOW"))
        self.assertEqual(self.hong.json("GET", f"/c/upload/state?id={started}")[1], {"offset": 700, "size": 3000})
        status, done = self.hong.json("PUT", f"/c/upload/part?id={started}&offset=700", raw=b"b" * 2300)
        self.assertEqual((status, done["done"], done["size"]), (200, True, 3000))

    def test_the_deadline_is_from_the_bodys_length(self) -> None:
        from zcb_console.uploads import FLOOR_BYTES_PER_SECOND, GRACE_SECONDS, MAX_RECEIVING, Body
        self.assertEqual((MAX_RECEIVING, FLOOR_BYTES_PER_SECOND, GRACE_SECONDS), (4, 4096, 30.0))
        now = [1000.0]
        body = Body(None, None, PART_BYTES, idle=120, floor=FLOOR_BYTES_PER_SECOND, grace=GRACE_SECONDS, clock=lambda: now[0])
        self.assertEqual(body.deadline, 1000.0 + 30 + 64)
        now[0] = 1094.0
        self.assertEqual((body.read1(10), body.late), (b"", True))


class UploadResumeTests(Base):
    def start(self, size: object, name: str = "作业.png", phone: Phone | None = None) -> tuple[int, dict]:
        return (phone or self.ming).json("POST", "/c/upload/start", {"name": name, "size": size})

    def started(self, size: int, name: str = "作业.png") -> str:
        status, data = self.start(size, name)
        self.assertEqual(status, 200, data)
        return data["id"]

    def part(self, upload_id: str, offset: object, data: bytes, phone: Phone | None = None) -> tuple[int, dict]:
        return (phone or self.ming).json("PUT", f"/c/upload/part?id={upload_id}&offset={offset}", raw=data,
                                         headers={"Content-Type": "application/octet-stream"})

    def state(self, upload_id: str, phone: Phone | None = None) -> tuple[int, dict]:
        return (phone or self.ming).json("GET", f"/c/upload/state?id={upload_id}")

    def raw_part(self, upload_id: str, offset: int, length: int, sent: bytes) -> socket.socket:
        sock = socket.create_connection(("127.0.0.1", self.instance.phone_port), timeout=10)
        sock.sendall(f"PUT /c/upload/part?id={upload_id}&offset={offset} HTTP/1.1\r\nHost: x\r\nX-ZCB: 1\r\n"
                     f"Cookie: {COOKIE}={self.ming.cookie}\r\nContent-Length: {length}\r\n\r\n".encode() + sent)
        return sock

    @staticmethod
    def answer_of(sock: socket.socket, *, cut: bool = True) -> tuple[int, dict]:
        if cut:
            sock.shutdown(socket.SHUT_WR)
        raw = b""
        while chunk := sock.recv(65536):
            raw += chunk
        sock.close()
        head, _, body = raw.partition(b"\r\n\r\n")
        return int(head.split()[1]), json.loads(body)

    def wait_offset(self, upload_id: str, offset: int) -> None:
        deadline = time.monotonic() + 10
        while self.state(upload_id)[1].get("offset") != offset:
            self.assertLess(time.monotonic(), deadline, "the server never got the bytes")
            time.sleep(0.02)

    def stored_rows(self) -> list[dict]:
        return self.app.store.all("SELECT path_id FROM uploads WHERE owner_id = ?", self.ming_id)

    def reserved(self) -> int:
        return self.app.uploads._reserved_by.get(self.ming_id, 0)


    def test_parts_make_the_file(self) -> None:
        data = os.urandom(2500)
        status, started = self.start(len(data), "../照片.PNG")
        self.assertEqual(status, 200)
        self.assertEqual((started["offset"], started["size"], started["chunk"]), (0, 2500, PART_BYTES))
        self.assertEqual(self.reserved(), 2500)
        upload_id = started["id"]
        self.assertEqual(self.part(upload_id, 0, data[:1000]), (200, {"offset": 1000}))
        self.assertEqual(self.state(upload_id), (200, {"offset": 1000, "size": 2500}))
        self.assertEqual(self.part(upload_id, 1000, data[1000:2000]), (200, {"offset": 2000}))
        status, done = self.part(upload_id, 2000, data[2000:])
        self.assertEqual(status, 200)
        self.assertEqual(set(done), {"done", "id", "name", "size", "type", "url", "image"})
        self.assertEqual((done["done"], done["name"], done["size"], done["type"]), (True, "照片.PNG", 2500, "image/png"))
        self.assertEqual(self.fetch(done["url"]), data)
        self.assertEqual(self.reserved(), 0)
        self.assertEqual(list(self.tmp.iterdir()), [])
        self.assertIn((1, "upload", f"upload={done['id']} bytes=2500", "127.0.0.1"), self.instance.auth.audits)
        conversation = self.ming.new("/srv/work/小明")
        self.assertEqual(self.ming.send(conversation["id"], "看", uploads=[done["id"]])[0], 200)
        self.assertEqual(self.ming.messages(conversation["id"])[-1]["uploads"],
                         [{key: done[key] for key in ("id", "name", "size", "type", "url", "image")}])

    def test_finished_answer_is_repeated_and_nothing_stored_twice(self) -> None:
        data = b"0123456789"
        upload_id = self.started(10)
        self.part(upload_id, 0, data[:4])
        status, done = self.part(upload_id, 4, data[4:])
        self.assertEqual(status, 200)
        self.assertEqual(self.state(upload_id), (200, done))
        self.assertEqual(self.part(upload_id, 4, data[4:]), (200, done))
        self.assertEqual(self.part(upload_id, 0, data), (200, done))
        self.assertEqual(len(self.stored_rows()), 1)
        self.assertEqual(len([a for a in self.instance.auth.audits if a[1] == "upload"]), 1)
        self.assertEqual(self.ming.json("POST", "/c/upload/cancel", {"id": upload_id}), (200, {}))
        self.assertEqual(self.fetch(done["url"]), data)


    def test_cut_part_keeps_what_arrived_and_continues(self) -> None:
        data = os.urandom(3000)
        upload_id = self.started(len(data))
        status, answer = self.answer_of(self.raw_part(upload_id, 0, 2000, data[:700]))
        self.assertEqual((status, answer["code"]), (400, "BAD_REQUEST"))
        self.assertEqual(self.state(upload_id), (200, {"offset": 700, "size": 3000}))
        self.assertEqual(self.part(upload_id, 700, data[700:2000]), (200, {"offset": 2000}))
        status, done = self.part(upload_id, 2000, data[2000:])
        self.assertTrue(done["done"])
        self.assertEqual(self.fetch(done["url"]), data)
        self.assertEqual(self.reserved(), 0)

    def test_take_over_while_the_first_is_blocked_in_read(self) -> None:
        data = os.urandom(3000)
        upload_id = self.started(len(data))
        stalled = self.raw_part(upload_id, 0, 2000, data[:500])
        self.wait_offset(upload_id, 500)
        self.assertEqual(self.part(upload_id, 500, data[500:1200]), (200, {"offset": 1200}))
        status, answer = self.answer_of(stalled, cut=False)
        self.assertEqual((status, answer["code"]), (409, "OFFSET"))
        self.assertIn(answer["offset"], (500, 1200))
        self.assertEqual(self.state(upload_id)[1]["offset"], 1200)
        self.assertEqual(self.app.uploads._receiving, {})
        status, done = self.part(upload_id, 1200, data[1200:])
        self.assertEqual(self.fetch(done["url"]), data)

    def test_take_over_that_finishes_before_the_first_wakes(self) -> None:
        data = os.urandom(3000)
        upload_id = self.started(len(data))
        stalled = self.raw_part(upload_id, 0, 2000, data[:500])
        self.wait_offset(upload_id, 500)
        status, done = self.part(upload_id, 500, data[500:])
        self.assertTrue(done["done"])
        status, answer = self.answer_of(stalled, cut=False)
        self.assertEqual((status, answer["code"]), (409, "OFFSET"))
        self.assertIn(answer["offset"], (500, 3000))
        self.assertEqual(self.fetch(done["url"]), data)
        self.assertEqual(len(self.stored_rows()), 1)
        self.assertEqual(self.reserved(), 0)
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_a_dropped_uploads_reader_ends_at_once(self) -> None:
        upload_id = self.started(3000)
        stalled = self.raw_part(upload_id, 0, 2000, b"x" * 500)
        self.wait_offset(upload_id, 500)
        self.assertEqual(self.ming.json("POST", "/c/upload/cancel", {"id": upload_id}), (200, {}))
        status, answer = self.answer_of(stalled, cut=False)
        self.assertEqual((status, answer["code"]), (404, "NO_UPLOAD"))
        self.assertEqual((self.app.uploads._receiving, self.reserved(), list(self.tmp.iterdir())), ({}, 0, []))


    def test_wrong_offset_is_409_and_writes_nothing(self) -> None:
        upload_id = self.started(10)
        self.part(upload_id, 0, b"abcde")
        temp = self.app.uploads._resumable[upload_id].path
        for offset in (0, 3, 6, "x", "", "-1", "%EF%BC%95"):
            status, answer = self.part(upload_id, offset, b"zz")
            self.assertEqual((status, answer["code"], answer["offset"]), (409, "OFFSET", 5), offset)
        self.assertEqual(self.state(upload_id)[1]["offset"], 5)
        self.assertEqual(temp.stat().st_size, 5)

    def test_part_past_the_size_and_empty_part(self) -> None:
        upload_id = self.started(10)
        self.part(upload_id, 0, b"abcde")
        self.assertEqual(self.part(upload_id, 5, b"x" * 6)[1]["code"], "BAD_REQUEST")
        self.assertEqual(self.part(upload_id, 5, b"")[0], 400)
        self.assertEqual(self.state(upload_id)[1]["offset"], 5)

    def test_part_needs_content_length(self) -> None:
        upload_id = self.started(10)
        sock = socket.create_connection(("127.0.0.1", self.instance.phone_port), timeout=10)
        sock.sendall(f"PUT /c/upload/part?id={upload_id}&offset=0 HTTP/1.1\r\nHost: x\r\nX-ZCB: 1\r\n"
                     f"Cookie: {COOKIE}={self.ming.cookie}\r\n\r\n".encode())
        status, answer = self.answer_of(sock)
        self.assertEqual((status, answer["code"]), (411, "LENGTH_REQUIRED"))

    def test_unknown_and_other_peoples_ids(self) -> None:
        upload_id = self.started(10)
        self.part(upload_id, 0, b"abc")
        for phone, some_id in ((self.ming, "nope"), (self.ming, ""), (self.hong, upload_id)):
            self.assertEqual(self.part(some_id, 3, b"x", phone=phone)[1]["code"], "NO_UPLOAD")
            self.assertEqual(self.part(some_id, 3, b"x", phone=phone)[0], 404)
            self.assertEqual(self.state(some_id, phone=phone)[0], 404)
            self.assertEqual(phone.json("POST", "/c/upload/cancel", {"id": some_id}), (200, {}))
        self.assertEqual(self.ming.json("POST", "/c/upload/cancel", {"id": ["not", "a", "string"]}), (200, {}))
        self.assertEqual(self.state(upload_id), (200, {"offset": 3, "size": 10}))

    def test_bad_start(self) -> None:
        for size in (0, -1, True, False, "10", 1.5, None):
            status, answer = self.start(size)
            self.assertEqual((status, answer["code"]), (400, "BAD_REQUEST"), size)
        for name in ("", None, 5, "名" * 400):
            status, answer = self.ming.json("POST", "/c/upload/start", {"name": name, "size": 5})
            self.assertEqual(status, 400, name)
        self.assertEqual(self.ming.json("POST", "/c/upload/start", {"size": 5})[0], 400)
        status, _, _ = self.ming.request("POST", "/c/upload/start", raw=b'{"name": "\\ud800", "size": 5}')
        self.assertEqual(status, 400)
        self.assertEqual(self.app.uploads._resumable, {})
        self.app.uploads.max_file_bytes = 100
        self.assertEqual(self.start(101)[1]["code"], "TOO_LARGE")

    def test_header_and_session(self) -> None:
        upload_id = self.started(10)
        for method, path, body in (("POST", "/c/upload/start", {"name": "a", "size": 1}),
                                   ("PUT", f"/c/upload/part?id={upload_id}&offset=0", None),
                                   ("POST", "/c/upload/cancel", {"id": upload_id})):
            status, answer = self.ming.json(method, path, body, raw=b"x" if body is None else None, xzcb=False)
            self.assertEqual((status, answer["code"]), (403, "BAD_ORIGIN"), path)
        anon = Phone(self.instance.phone_port)
        for method, path, body in (("POST", "/c/upload/start", {"name": "a", "size": 1}),
                                   ("PUT", f"/c/upload/part?id={upload_id}&offset=0", None),
                                   ("GET", f"/c/upload/state?id={upload_id}", None),
                                   ("POST", "/c/upload/cancel", {"id": upload_id})):
            status, answer = anon.json(method, path, body, raw=b"x" if method == "PUT" else None)
            self.assertEqual((status, answer["code"]), (401, "LOGIN"), path)
        self.assertEqual(self.state(upload_id), (200, {"offset": 0, "size": 10}))


    def test_cancel_removes_the_temp_file_and_frees_the_room(self) -> None:
        upload_id = self.started(10)
        self.part(upload_id, 0, b"abc")
        self.assertEqual(len(list(self.tmp.iterdir())), 1)
        self.assertEqual(self.reserved(), 10)
        self.assertEqual(self.ming.json("POST", "/c/upload/cancel", {"id": upload_id}), (200, {}))
        self.assertEqual(list(self.tmp.iterdir()), [])
        self.assertEqual((self.reserved(), self.app.uploads._reserved), (0, 0))
        self.assertEqual(self.part(upload_id, 3, b"d")[1]["code"], "NO_UPLOAD")
        self.assertEqual(self.state(upload_id)[0], 404)
        self.ming.json("POST", "/c/upload/cancel", {"id": upload_id})
        self.assertEqual(self.app.uploads._reserved, 0)

    def test_unfinished_uploads_count_against_the_quota(self) -> None:
        self.app.uploads.max_person_bytes = 1000
        first = self.started(600)
        status, answer = self.start(500)
        self.assertEqual((status, answer["code"]), (507, "STORAGE_FULL"))
        self.app.uploads.max_person_bytes = 10 ** 9
        self.app.uploads.max_total_bytes = 1000
        self.assertEqual(self.start(500, phone=self.hong)[1]["code"], "STORAGE_FULL")
        self.app.uploads.max_total_bytes = 10 ** 9
        self.app.uploads.max_person_bytes = 1000
        self.ming.json("POST", "/c/upload/cancel", {"id": first})
        self.assertEqual(self.start(500)[0], 200)

    def test_storing_fails(self) -> None:
        upload_id = self.started(4)
        self.part(upload_id, 0, b"ab")

        def failing(temp, name, owner_id):
            temp.unlink()
            raise UploadError(500, "INTERNAL", "无法分配文件名")
        self.app.uploads.adopt = failing
        self.assertEqual(self.part(upload_id, 2, b"cd")[1]["code"], "INTERNAL")
        self.assertEqual(self.state(upload_id)[0], 404)
        self.assertEqual(list(self.tmp.iterdir()), [])
        self.assertEqual(self.app.uploads._reserved, 0)

    def test_eleventh_unfinished_drops_the_oldest_idle_one(self) -> None:
        now = [1000.0]
        self.app.uploads.clock = lambda: now[0]
        ids = []
        for _ in range(MAX_UNFINISHED):
            ids.append(self.started(10))
            self.part(ids[-1], 0, b"abc")
            now[0] += 1
        self.assertEqual(self.reserved(), 10 * MAX_UNFINISHED)
        self.app.uploads._resumable[ids[0]].writer = object()
        with self.assertLogs("zcb_console", "INFO") as logs:
            status, answer = self.start(10)
        self.assertEqual(status, 200, answer)
        self.assertIn(f"upload {ids[1][:8]} dropped: person {self.ming_id}, at 3 of 10, making room for a new one",
                      "\n".join(logs.output))
        self.assertEqual(self.state(ids[1])[0], 404)
        self.assertEqual(self.part(ids[1], 3, b"d")[1]["code"], "NO_UPLOAD")
        self.assertEqual(self.state(ids[0])[1], {"offset": 3, "size": 10})
        self.assertEqual(self.reserved(), 10 * MAX_UNFINISHED, "the dropped one's room freed once, the new one's taken")
        self.assertEqual(len(list(self.tmp.iterdir())), MAX_UNFINISHED)
        self.ming.json("POST", "/c/upload/cancel", {"id": ids[1]})
        self.assertEqual(self.reserved(), 10 * MAX_UNFINISHED, "nothing more released")
        for record in self.app.uploads._resumable.values():
            record.writer = object()
        status, answer = self.start(1)
        self.assertEqual((status, answer["code"]), (429, "TOO_MANY"))
        self.assertEqual(len(self.app.uploads._resumable), MAX_UNFINISHED)
        self.assertEqual(self.start(1, phone=self.hong)[0], 200)

    def test_expiry(self) -> None:
        now = [1000.0]
        self.app.uploads.clock = lambda: now[0]
        untouched = self.started(10)
        self.part(untouched, 0, b"abc")
        finished = self.started(2)
        _, done = self.part(finished, 0, b"ok")
        self.assertEqual(DONE_SECONDS, RESUME_SECONDS, "a finished answer lives as long as a page may resume")
        now[0] += DONE_SECONDS - 1
        self.app.uploads.expire()
        self.assertEqual(self.state(finished), (200, done))
        self.assertEqual(self.state(untouched)[0], 200)
        now[0] += 2
        self.app.uploads.expire()
        self.assertEqual(self.state(finished)[0], 404)
        self.assertEqual(self.fetch(done["url"]), b"ok")
        self.assertEqual(self.state(untouched)[0], 200)
        now[0] += RESUME_SECONDS - 1
        self.app.uploads.expire()
        self.assertEqual(self.state(untouched)[0], 200)
        now[0] += RESUME_SECONDS + 1
        with self.assertLogs("zcb_console", "INFO") as logs:
            self.app.uploads.expire()
        self.assertIn(f"upload {untouched[:8]} dropped: person {self.ming_id}, at 3 of 10, untouched for 1801 s",
                      logs.output[-1])
        self.assertEqual(self.state(untouched)[0], 404)
        self.assertEqual(list(self.tmp.iterdir()), [])
        self.assertEqual(self.app.uploads._reserved, 0)


    def test_log_lines(self) -> None:
        name = "小明的秘密日记.png"
        with self.assertLogs("zcb_console", "INFO") as logs:
            self.assertEqual(self.ming.upload(name, b"x" * 1500)[0], 200)
            upload_id = self.started(3000, name)
            self.answer_of(self.raw_part(upload_id, 0, 2000, b"y" * 700))
            self.part(upload_id, 700, b"y" * 1300)
            self.part(upload_id, 2000, b"y" * 1000)
            cancelled = self.started(50, name)
            self.ming.json("POST", "/c/upload/cancel", {"id": cancelled})
            sock = socket.create_connection(("127.0.0.1", self.instance.phone_port), timeout=10)
            sock.sendall(f"PUT /c/upload?name=a.png HTTP/1.1\r\nHost: x\r\nX-ZCB: 1\r\nCookie: {COOKIE}={self.ming.cookie}"
                         f"\r\nContent-Length: 1000\r\n\r\n".encode() + b"z" * 400)
            self.answer_of(sock)
        lines = [r.getMessage() for r in logs.records if r.getMessage().startswith("upload")]
        person = f"person {self.ming_id}"
        tag = f"upload {upload_id[:8]}"
        self.assertRegex(lines[0], rf"^upload: {person}, 1500 bytes in [0-9.]+ s \([0-9]+ KB/s\)$")
        self.assertRegex(lines[1], rf"^{tag} part broke: {person}, 700 of 2000 bytes in [0-9.]+ s; at 700 of 3000$")
        self.assertRegex(lines[2], rf"^{tag} done: {person}, 3000 bytes, 3 parts \(1 broke\), [0-9.]+ s since its "
                                   rf"start, [0-9.]+ s receiving \([0-9]+ KB/s\)$")
        self.assertEqual(lines[3], f"upload {cancelled[:8]} cancelled: {person}, at 0 of 50")
        self.assertRegex(lines[4], rf"^upload broke: {person}, 400 of 1000 bytes in [0-9.]+ s \([0-9]+ KB/s\)$")
        self.assertEqual(len(lines), 5)
        for line in lines:
            self.assertNotIn("秘密", line)
            self.assertNotIn(".png", line)
            self.assertNotIn("127.0.0.1", line)

    def test_access_log_keeps_no_file_names_or_search_words(self) -> None:
        with self.assertLogs("zcb_console", "INFO") as logs:
            status, stored = self.ming.upload("secretdiary.png", b"x" * 10)
            self.assertEqual(status, 200)
            self.assertEqual(self.ming.request("GET", stored["url"])[0], 200)
            self.assertEqual(self.ming.request("GET", stored["url"] + "?download=1")[0], 200)
            self.assertEqual(self.ming.json("GET", "/c/sessions?q=secretword&backend=claude")[0], 502)
            self.assertEqual(self.ming.json("GET", "/c/sessions?q=%E7%A7%98%E5%AF%86")[0], 502)
        access = [r.getMessage() for r in logs.records if '"' in r.getMessage()]
        realm = stored["url"].split("/")[2]
        self.assertEqual([line.split(" ", 1)[1] for line in access], [
            '"PUT /c/upload?… HTTP/1.1" 200 -',
            f'"GET /user_uploads/{realm}/… HTTP/1.1" 200 -',
            f'"GET /user_uploads/{realm}/…?… HTTP/1.1" 200 -',
            '"GET /c/sessions?… HTTP/1.1" 502 -',
            '"GET /c/sessions?… HTTP/1.1" 502 -'])
        everything = "\n".join(r.getMessage() for r in logs.records)
        for private in ("secret", "%E7%A7%98", stored["url"].split("/")[4]):
            self.assertNotIn(private, everything)


if __name__ == "__main__":
    unittest.main()
