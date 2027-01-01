
from __future__ import annotations

import base64
import http.client
import json
import re
import socket
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from unittest import mock
from urllib.parse import urlencode

from tests.helpers import REPO, SRC, Instance
from zcb_console import link as link_module
from zcb_console.link import AWAY_SECONDS, MAX_ANSWER_BYTES, Link, LinkError


class LinkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = 1000.0
        self.link = Link(clock=lambda: self.now)
        self.pool = ThreadPoolExecutor(max_workers=8)
        self.addCleanup(self.pool.shutdown, wait=False)
        self.addCleanup(self.link.close)

    def ask(self, op: str = "choices", args: dict | None = None, timeout: float = 5.0):
        return self.pool.submit(self.link.ask, op, args or {}, timeout)

    def polled(self, wait: float = 2.0) -> list[dict]:
        deadline = time.monotonic() + wait
        while True:
            queries = self.link.poll(0.05)
            if queries or time.monotonic() > deadline:
                return queries

    def code_of(self, future) -> str:
        with self.assertRaises(LinkError) as caught:
            future.result(timeout=10)
        return caught.exception.code

    def test_ask_poll_answer(self) -> None:
        self.link.poll(0)
        future = self.ask("session.info", {"topic": "项目甲"})
        queries = self.polled()
        self.assertEqual([(q["op"], q["args"]) for q in queries], [("session.info", {"topic": "项目甲"})])
        self.assertEqual(set(queries[0]), {"id", "op", "args"})
        self.assertRegex(queries[0]["id"], r"^q[0-9a-f]{16}$")
        self.assertEqual(self.link.poll(0), [])
        self.assertTrue(self.link.answer(queries[0]["id"], {"ok": True, "data": {"bound": True}}))
        self.assertEqual(future.result(timeout=5), {"bound": True})
        self.assertEqual(self.link.pending, {})

    def test_each_asker_gets_its_own_answer(self) -> None:
        self.link.poll(0)
        futures = {n: self.ask("history.read", {"n": n}) for n in range(5)}
        seen: list[dict] = []
        deadline = time.monotonic() + 5
        while len(seen) < 5 and time.monotonic() < deadline:
            seen += self.link.poll(0.05)
        self.assertEqual(sorted(q["args"]["n"] for q in seen), [0, 1, 2, 3, 4])
        for query in reversed(seen):
            self.link.answer(query["id"], {"ok": True, "data": {"n": query["args"]["n"] * 10}})
        self.assertEqual({n: future.result(timeout=5)["n"] for n, future in futures.items()}, {n: n * 10 for n in range(5)})

    def test_away_at_once_when_nothing_polled_lately(self) -> None:
        started = time.monotonic()
        with self.assertRaises(LinkError) as caught:
            self.link.ask("choices", {})
        self.assertEqual(caught.exception.code, "BOT_AWAY")
        self.assertFalse(self.link.connected())
        self.link.poll(0)
        self.assertTrue(self.link.connected())
        self.now += AWAY_SECONDS
        self.assertTrue(self.link.connected())
        self.now += 0.5
        self.assertFalse(self.link.connected())
        with self.assertRaises(LinkError) as caught:
            self.link.ask("choices", {})
        self.assertEqual(caught.exception.code, "BOT_AWAY")
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(self.link.pending, {})

    def test_a_poll_that_is_waiting_counts_as_there(self) -> None:
        waiting = self.pool.submit(self.link.poll, 5.0)
        deadline = time.monotonic() + 5
        while not self.link.connected() and time.monotonic() < deadline:
            time.sleep(0.005)
        self.now += 10 * AWAY_SECONDS
        self.assertTrue(self.link.connected())
        future = self.ask()
        queries = waiting.result(timeout=5)
        self.assertEqual(len(queries), 1)
        self.link.answer(queries[0]["id"], {"ok": True, "data": {}})
        self.assertEqual(future.result(timeout=5), {})

    def test_timeout_and_the_late_answer_is_dropped(self) -> None:
        self.link.poll(0)
        future = self.ask(timeout=0.5)
        queries = self.polled()
        self.assertEqual(self.code_of(future), "TIMEOUT")
        self.assertEqual(self.link.pending, {})
        self.assertFalse(self.link.answer(queries[0]["id"], {"ok": True, "data": {"late": True}}))
        future = self.ask()
        fresh = self.polled()
        self.assertNotEqual(fresh[0]["id"], queries[0]["id"])
        self.link.answer(fresh[0]["id"], {"ok": True, "data": {"late": False}})
        self.assertEqual(future.result(timeout=5), {"late": False})

    def test_each_kind_of_question_has_its_time(self) -> None:
        bot = (SRC / "coding_wand" / "console_link.py").read_text(encoding="utf-8")
        named = re.findall(r'^            "([a-z]+\.?[a-z]*)": ', bot[bot.index("self.operations"):], re.MULTILINE)
        self.assertEqual(sorted(named), sorted(link_module.ASK_SECONDS))
        site = (REPO / "deploy" / "console" / "nginx-site.conf.in").read_text(encoding="utf-8")
        nginx = float(re.search(r"^    proxy_read_timeout (\d+)s;", site, re.MULTILINE).group(1))
        self.assertLess(max(link_module.ASK_SECONDS.values()), nginx - 10)
        self.link.poll(0)
        with mock.patch.dict(link_module.ASK_SECONDS, {"choices": 0.1, "history.read": 0.6}):
            for op, seconds in (("choices", 0.1), ("history.read", 0.6)):
                started = time.monotonic()
                with self.assertRaises(LinkError) as caught:
                    self.link.ask(op, {})
                self.assertEqual(caught.exception.code, "TIMEOUT")
                self.assertGreaterEqual(time.monotonic() - started, seconds)
                self.assertLess(time.monotonic() - started, 5)

    def test_a_bot_that_stops_while_somebody_waits_is_away_before_the_time_is_up(self) -> None:
        self.link.poll(0)
        started = time.monotonic()
        future = self.ask("history.read", timeout=60)
        self.assertEqual(len(self.polled()), 1)
        self.now += AWAY_SECONDS - 1
        time.sleep(link_module.LOOK_SECONDS + 0.3)
        self.assertFalse(future.done())
        self.now += 2
        self.assertEqual(self.code_of(future), "BOT_AWAY")
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(self.link.pending, {})

    def test_an_answer_counts_once(self) -> None:
        self.link.poll(0)
        future = self.ask()
        query = self.polled()[0]
        self.assertTrue(self.link.answer(query["id"], {"ok": True, "data": {"n": 1}}))
        self.assertFalse(self.link.answer(query["id"], {"ok": True, "data": {"n": 2}}))
        self.assertEqual(future.result(timeout=5), {"n": 1})
        for unknown in ("q0000000000000000", "", None, 5, ["q"], {"id": 1}):
            self.assertFalse(self.link.answer(unknown, {"ok": True, "data": {}}))

    def test_the_bots_refusal_and_a_malformed_answer(self) -> None:
        self.link.poll(0)
        for answer, code, msg in (
                ({"ok": False, "code": "UNKNOWN_OP", "msg": "no such operation"}, "UNKNOWN_OP", "no such operation"),
                ({"ok": False}, "ERROR", ""),
                ({"ok": False, "code": 5, "msg": ["x"]}, "5", "['x']"),
                ({"ok": True, "data": [1, 2]}, "BAD_ANSWER", "data is not an object"),
                ({"ok": True}, "BAD_ANSWER", "data is not an object"),
                ({"ok": "true", "data": {}}, "ERROR", ""),
                ({"ok": False, "code": "X" * 500, "msg": "m" * 5000}, "X" * 60, "m" * 500)):
            future = self.ask()
            self.link.answer(self.polled()[0]["id"], answer)
            with self.assertRaises(LinkError) as caught:
                future.result(timeout=5)
            self.assertEqual((caught.exception.code, caught.exception.msg), (code, msg), answer)

    def test_no_more_than_the_cap_wait_at_once(self) -> None:
        self.addCleanup(setattr, link_module, "MAX_PENDING", link_module.MAX_PENDING)
        link_module.MAX_PENDING = 3
        self.link.poll(0)
        futures = [self.ask(timeout=5) for _ in range(3)]
        deadline = time.monotonic() + 5
        while len(self.link.pending) < 3 and time.monotonic() < deadline:
            time.sleep(0.005)
        with self.assertRaises(LinkError) as caught:
            self.link.ask("choices", {})
        self.assertEqual(caught.exception.code, "TOO_MANY")
        for query in self.polled():
            self.link.answer(query["id"], {"ok": True, "data": {}})
        self.assertEqual([future.result(timeout=5) for future in futures], [{}, {}, {}])

    def test_one_person_has_a_share_of_those_that_wait(self) -> None:
        self.assertEqual((link_module.MAX_PENDING, link_module.MAX_PENDING_EACH), (64, 8))
        self.addCleanup(setattr, link_module, "MAX_PENDING_EACH", link_module.MAX_PENDING_EACH)
        link_module.MAX_PENDING_EACH = 3
        self.link.poll(0)
        futures = [self.pool.submit(lambda: self.link.ask("history.read", {}, 5.0, who=11)) for _ in range(3)]
        deadline = time.monotonic() + 5
        while len(self.link.pending) < 3 and time.monotonic() < deadline:
            time.sleep(0.005)
        with self.assertRaises(LinkError) as caught:
            self.link.ask("history.read", {}, who=11)
        self.assertEqual(caught.exception.code, "TOO_MANY")
        futures += [self.pool.submit(lambda: self.link.ask("session.info", {}, 5.0, who=10)),
                    self.pool.submit(lambda: self.link.ask("choices", {}, 5.0))]
        while len(self.link.pending) < 5 and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertEqual(sorted(str(query.who) for query in self.link.pending.values()), ["10", "11", "11", "11", "None"])
        answered = 0
        while answered < 5 and time.monotonic() < deadline:
            for query in self.link.poll(0.05):
                self.link.answer(query["id"], {"ok": True, "data": {}})
                answered += 1
        self.assertEqual([future.result(timeout=5) for future in futures], [{}] * 5)
        again = self.pool.submit(lambda: self.link.ask("history.read", {}, 5.0, who=11))
        for query in self.polled():
            self.link.answer(query["id"], {"ok": True, "data": {}})
        self.assertEqual(again.result(timeout=5), {})

    def test_a_poll_whose_bot_has_left_takes_nothing(self) -> None:
        left: list[bool] = []
        abandoned = self.pool.submit(self.link.poll, 25, lambda: bool(left))
        deadline = time.monotonic() + 5
        while self.link._polling == 0 and time.monotonic() < deadline:
            time.sleep(0.005)
        left.append(True)
        future = self.ask("session.info", {"topic": "项目甲"})
        self.assertEqual(abandoned.result(timeout=5), [])
        queries = self.polled()
        self.assertEqual([q["op"] for q in queries], ["session.info"])
        self.link.answer(queries[0]["id"], {"ok": True, "data": {"bound": True}})
        self.assertEqual(future.result(timeout=5), {"bound": True})

    def test_a_poll_that_was_left_ends_by_itself(self) -> None:
        left: list[bool] = []
        abandoned = self.pool.submit(self.link.poll, 25, lambda: bool(left))
        while self.link._polling == 0:
            time.sleep(0.005)
        left.append(True)
        started = time.monotonic()
        self.assertEqual(abandoned.result(timeout=5), [])
        self.assertLess(time.monotonic() - started, link_module.LOOK_SECONDS + 1.5)
        self.assertEqual(self.link._polling, 0)

    def test_close_lets_everybody_go(self) -> None:
        self.link.poll(0)
        asking = self.ask(timeout=30)
        deadline = time.monotonic() + 5
        while not self.link.pending and time.monotonic() < deadline:
            time.sleep(0.005)
        polling = self.pool.submit(self.link.poll, 30.0)
        time.sleep(0.05)
        started = time.monotonic()
        self.link.close()
        polling.result(timeout=5)
        self.assertEqual(self.code_of(asking), "BOT_AWAY")
        self.assertLess(time.monotonic() - started, 2)
        with self.assertRaises(LinkError):
            self.link.ask("choices", {})


class LinkRouteTests(unittest.TestCase):

    def setUp(self) -> None:
        self.instance = Instance()
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        email, key = self.instance.bot_key()
        self.basic = "Basic " + base64.b64encode(f"{email}:{key}".encode()).decode()
        self.pool = ThreadPoolExecutor(max_workers=4)
        self.addCleanup(self.pool.shutdown, wait=False)

    def post(self, route: str, payload: Any, *, form: bool = False, raw: bytes | None = None,
             auth: bool = True) -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", self.instance.bot_port, timeout=10)
        if raw is not None:
            body, content_type = raw, "application/json"
        elif form:
            body = urlencode({k: v if isinstance(v, str) else json.dumps(v) for k, v in payload.items()}).encode()
            content_type = "application/x-www-form-urlencoded"
        else:
            body, content_type = json.dumps(payload).encode(), "application/json"
        headers = {"Content-Type": content_type, **({"Authorization": self.basic} if auth else {})}
        try:
            conn.request("POST", f"/api/v1/zcb/link/{route}", body=body, headers=headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def poll_until(self, **kwargs: Any) -> list[dict]:
        deadline = time.monotonic() + 5
        while True:
            status, data = self.post("poll", {"wait": 0.05}, **kwargs)
            self.assertEqual((status, data["result"]), (200, "success"), data)
            if data["queries"] or time.monotonic() > deadline:
                return data["queries"]

    def test_poll_and_answer_in_both_encodings(self) -> None:
        for form in (False, True):
            self.assertEqual(self.post("poll", {"wait": 0}, form=form), (200, {"result": "success", "msg": "", "queries": []}))
            future = self.pool.submit(self.app.link.ask, "commands.list", {"topic": "项目甲"}, 5.0)
            queries = self.poll_until(form=form)
            self.assertEqual([(q["op"], q["args"]) for q in queries], [("commands.list", {"topic": "项目甲"})])
            data = {"commands": [{"name": "compact", "description": "压缩", "hint": ""}], "source": "cli"}
            self.assertEqual(self.post("answer", {"id": queries[0]["id"], "ok": True, "data": data}, form=form),
                             (200, {"result": "success", "msg": ""}))
            self.assertEqual(future.result(timeout=5), data)
            future = self.pool.submit(self.app.link.ask, "nonsense", {}, 5.0)
            query = self.poll_until(form=form)[0]
            self.post("answer", {"id": query["id"], "ok": False, "code": "UNKNOWN_OP", "msg": "不认识 nonsense"}, form=form)
            with self.assertRaises(LinkError) as caught:
                future.result(timeout=5)
            self.assertEqual((caught.exception.code, caught.exception.msg), ("UNKNOWN_OP", "不认识 nonsense"))

    def test_a_poll_waits_for_a_query_and_is_woken_by_one(self) -> None:
        started = time.monotonic()
        self.assertEqual(self.post("poll", {"wait": 0.3})[1]["queries"], [])
        self.assertGreaterEqual(time.monotonic() - started, 0.25)
        waiting = self.pool.submit(self.post, "poll", {"wait": 25})
        deadline = time.monotonic() + 5
        while self.app.link._polling == 0 and time.monotonic() < deadline:
            time.sleep(0.005)
        started = time.monotonic()
        future = self.pool.submit(self.app.link.ask, "choices", {}, 5.0)
        status, data = waiting.result(timeout=5)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual((status, [q["op"] for q in data["queries"]]), (200, ["choices"]))
        self.post("answer", {"id": data["queries"][0]["id"], "ok": True, "data": {}})
        self.assertEqual(future.result(timeout=5), {})

    def test_a_poll_whose_connection_was_closed_is_handed_nothing(self) -> None:
        body = json.dumps({"wait": 25}).encode()
        abandoned = socket.create_connection(("127.0.0.1", self.instance.bot_port), timeout=5)
        abandoned.sendall(b"POST /api/v1/zcb/link/poll HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                          + f"Authorization: {self.basic}\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
        deadline = time.monotonic() + 5
        while self.app.link._polling == 0 and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertEqual(self.app.link._polling, 1)
        abandoned.close()
        future = self.pool.submit(self.app.link.ask, "session.info", {"topic": "项目甲"}, 8.0)
        time.sleep(0.3)
        queries = self.poll_until()
        self.assertEqual([q["op"] for q in queries], ["session.info"], "the query went to the poll nobody reads")
        self.post("answer", {"id": queries[0]["id"], "ok": True, "data": {"bound": True}})
        self.assertEqual(future.result(timeout=5), {"bound": True})

    def test_a_poll_whose_client_still_waits_is_handed_the_query(self) -> None:
        waiting = self.pool.submit(self.post, "poll", {"wait": 25})
        deadline = time.monotonic() + 5
        while self.app.link._polling == 0 and time.monotonic() < deadline:
            time.sleep(0.005)
        time.sleep(link_module.LOOK_SECONDS + 0.3)
        future = self.pool.submit(self.app.link.ask, "choices", {}, 5.0)
        status, data = waiting.result(timeout=5)
        self.assertEqual((status, [q["op"] for q in data["queries"]]), (200, ["choices"]))
        self.post("answer", {"id": data["queries"][0]["id"], "ok": True, "data": {}})
        self.assertEqual(future.result(timeout=5), {})

    def test_a_late_or_unknown_answer_is_dropped_without_a_word(self) -> None:
        self.post("poll", {"wait": 0})
        future = self.pool.submit(self.app.link.ask, "choices", {}, 0.5)
        query = self.poll_until()[0]
        with self.assertRaises(LinkError) as caught:
            future.result(timeout=5)
        self.assertEqual(caught.exception.code, "TIMEOUT")
        for payload in ({"id": query["id"], "ok": True, "data": {"late": True}}, {"id": "q-never-asked", "ok": True, "data": {}},
                        {"ok": True, "data": {}}, {"id": 7, "ok": True}, {}):
            self.assertEqual(self.post("answer", payload), (200, {"result": "success", "msg": ""}), payload)
        self.assertEqual(self.app.link.pending, {})

    def test_an_oversized_answer_is_refused_and_the_asker_times_out(self) -> None:
        self.post("poll", {"wait": 0})
        future = self.pool.submit(self.app.link.ask, "history.read", {"topic": "项目甲"}, 1.0)
        query = self.poll_until()[0]
        answer = {"id": query["id"], "ok": True, "data": {"turns": [{"user": "x", "answer": "长" * (MAX_ANSWER_BYTES // 3)}]}}
        self.assertGreater(len(json.dumps(answer).encode()), MAX_ANSWER_BYTES)
        status, data = self.post("answer", answer)
        self.assertEqual((status, data["result"], data["code"]), (413, "error", "TOO_LARGE"))
        with self.assertRaises(LinkError) as caught:
            future.result(timeout=5)
        self.assertEqual(caught.exception.code, "TIMEOUT")
        future = self.pool.submit(self.app.link.ask, "history.read", {"topic": "项目甲"}, 5.0)
        query = self.poll_until()[0]
        envelope = len(json.dumps({"id": query["id"], "ok": True, "data": {"text": ""}}).encode())
        answer = {"id": query["id"], "ok": True, "data": {"text": "a" * (MAX_ANSWER_BYTES - envelope)}}
        self.assertEqual(len(json.dumps(answer).encode()), MAX_ANSWER_BYTES)
        self.assertEqual(self.post("answer", answer)[0], 200)
        self.assertEqual(len(future.result(timeout=5)["text"]), MAX_ANSWER_BYTES - envelope)

    def test_malformed_bodies_and_no_key(self) -> None:
        for raw in (b"[1, 2]", b"{", b"\xff\xfe", b'"text"', b"[" * 3000):
            for route in ("poll", "answer"):
                status, data = self.post(route, None, raw=raw)
                self.assertEqual((status, data["result"], data["code"]), (400, "error", "BAD_REQUEST"), (route, raw[:10]))
        self.assertEqual(self.post("poll", None, raw=b"x" * 5000)[0], 413)
        for route in ("poll", "answer"):
            status, data = self.post(route, {"wait": 0}, auth=False)
            self.assertEqual((status, data["code"]), (401, "UNAUTHORIZED"))
        self.assertEqual(self.post("poll", {"wait": -5}), (200, {"result": "success", "msg": "", "queries": []}))
        self.app.link.close()
        started = time.monotonic()
        self.assertEqual(self.post("poll", None, raw=b""), (200, {"result": "success", "msg": "", "queries": []}))
        for wait in ("soon", None, True, [1], 10**9):
            self.assertEqual(self.post("poll", {"wait": wait})[0], 200, wait)
        self.assertLess(time.monotonic() - started, 5)

    def test_polling_is_what_makes_the_bot_there(self) -> None:
        self.assertFalse(self.app.link.connected())
        self.post("poll", {"wait": 0})
        self.assertTrue(self.app.link.connected())
        self.app.link._seen -= AWAY_SECONDS + 1
        self.assertFalse(self.app.link.connected())
        self.post("answer", {"id": "q-unknown", "ok": True, "data": {}})
        self.assertTrue(self.app.link.connected())


if __name__ == "__main__":
    unittest.main()
