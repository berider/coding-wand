
from __future__ import annotations

import email.message
import json
import logging
import os
import re
import secrets
import sqlite3
import tempfile
import unittest
from typing import Any
from unittest import mock

from zcb_auth import Auth, AuthResponse, Identity, totp
from zcb_auth.auth import SECURITY_HEADERS
from zcb_auth import texts
from zcb_auth.store import DEVICE_FAILS, FRESH_SECONDS, LINK_SECONDS, RENEW_EVERY, SESSION_SECONDS, sha256_hex

ORIGIN = "https://console.example.test"
START = 1_800_000_000.0
PEER = "198.51.100.7"
AS_A_PAGE: Any = object()
logging.getLogger("zcb_auth").setLevel(logging.ERROR)


class Clock:
    def __init__(self) -> None:
        self.time = START

    def __call__(self) -> float:
        return self.time

    def tick(self, seconds: float) -> None:
        self.time += seconds


class Browser:

    def __init__(self, auth: Auth, *, peer: str = PEER, agent: str = "TestBrowser/1.0") -> None:
        self.auth = auth
        self.peer = peer
        self.agent = agent
        self.cookie: str | None = None
        self.last: AuthResponse | None = None

    def headers(self, **extra: str) -> dict[str, str]:
        headers = {"User-Agent": self.agent, **extra}
        if self.cookie is not None:
            headers["Cookie"] = self.cookie
        return headers

    def _take(self, response: AuthResponse) -> AuthResponse:
        self.last = response
        for key, value in response.headers:
            if key == "Set-Cookie":
                pair = value.split(";")[0]
                self.cookie = None if pair.endswith("=") or "Max-Age=0" in value else pair
        return response

    def get(self, path: str) -> AuthResponse:
        return self._take(self.auth.handle("GET", path, "", self.headers(), b"", self.peer))

    def get_json(self, path: str) -> tuple[int, dict[str, Any]]:
        response = self.get(path)
        return response.status, json.loads(response.body)

    def post(self, path: str, data: Any = None, *, raw: Any = None,
             headers: Any = AS_A_PAGE) -> tuple[int, dict[str, Any]]:
        if headers is AS_A_PAGE:
            headers = self.headers(**{"X-ZCB": "1", "Origin": ORIGIN})
        body = raw if raw is not None else b"" if data is None else json.dumps(data).encode("utf-8")
        response = self._take(self.auth.handle("POST", path, "", headers, body, self.peer))
        return response.status, json.loads(response.body)

    def identity(self) -> Identity | None:
        return self.auth.check(self.headers())

    def value(self) -> str:
        assert self.cookie is not None
        return self.cookie.partition("=")[2]


class AuthCase(unittest.TestCase):

    APP = "测试台"

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="zcb-auth-test-")
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.db = os.path.join(self.dir, "auth.db")
        self.clock = Clock()
        self.ended: list[str] = []
        self.auth = self.make_auth()
        self.secrets: dict[str, str] = {}

    def make_auth(self, **options: Any) -> Auth:
        options.setdefault("origin", ORIGIN)
        options.setdefault("on_session_end", self.ended.append)
        auth = Auth(self.db, app_name=self.APP, now=self.clock, **options)
        self.addCleanup(auth.close)
        self.slept: list[float] = []
        auth._sleep = self.slept.append
        return auth

    def add_user(self, name: str = "ada", role: str = "owner") -> str:
        secret = totp.new_secret()
        self.assertIsNotNone(self.auth.store.add_user(name, role, secret, self.clock()))
        self.secrets[name] = secret
        return secret

    def code(self, name: str = "ada", steps: int = 0) -> str:
        return totp.code_at(self.secrets[name], self.clock() + 30 * steps)

    def wrong_code(self, name: str = "ada") -> str:
        valid = {self.code(name, steps) for steps in (-1, 0, 1)}
        return next(code for code in ("000000", "111111", "222222", "333333") if code not in valid)

    def link(self, name: str = "ada") -> str:
        token = secrets.token_urlsafe(32)
        self.assertTrue(self.auth.store.make_link(self.auth.store.user(name)["id"], sha256_hex(token), self.clock()))
        return token

    def enrolled(self, name: str = "ada", device: str = "书房电脑", **browser: Any) -> Browser:
        found = Browser(self.auth, **browser)
        status, data = found.post("/auth/enroll", {"token": self.link(name), "code": self.code(name),
                                                   "device_name": device})
        self.assertEqual(status, 200, data)
        self.clock.tick(30)
        return found

    def rows(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        db = sqlite3.connect(self.db)
        db.row_factory = sqlite3.Row
        try:
            return [dict(row) for row in db.execute(sql, args).fetchall()]
        finally:
            db.close()

    def actions(self) -> list[str]:
        return [row["action"] for row in self.rows("SELECT action FROM audit ORDER BY id")]


class Life(AuthCase):
    def test_enrolment_and_a_device_s_life(self) -> None:
        self.add_user("ada", "owner")
        first = Browser(self.auth)

        self.assertIsNone(first.identity())
        page = first.get("/auth/")
        self.assertEqual(page.status, 200)
        self.assertIn(b'data-t="closedTitle"', page.body)
        self.assertNotIn(b"<form", page.body)
        self.assertNotIn(b"<input", page.body)
        self.assertEqual(first.get_json("/auth/state"),
                         (401, {"error": "这台设备还没有登记，或者登记已经失效", "code": "LOGIN"}))
        self.assertEqual(first.post("/auth/link")[1]["code"], "LOGIN")

        page = first.get("/auth/enroll")
        self.assertEqual(page.status, 200)
        self.assertIn(b"/auth/static/enroll.js", page.body)
        self.assertIn(self.APP.encode("utf-8"), page.body)
        status, data = first.post("/auth/enroll", {"token": self.link(), "code": self.code(), "device_name": "书房电脑"})
        self.assertEqual(status, 200, data)
        self.assertEqual(data["user"], {"id": 1, "name": "ada", "role": "owner"})
        self.assertEqual(data["device"], {"id": 1, "name": "书房电脑"})
        cookie = dict(first.last.headers)["Set-Cookie"]
        name, _, value = cookie.split("; ")[0].partition("=")
        self.assertEqual(name, "__Host-zcba")
        self.assertRegex(value, r"\A[A-Za-z0-9_-]{43}\Z")
        self.assertEqual(cookie.split("; ")[1:], ["HttpOnly", "Secure", "SameSite=Strict", "Path=/",
                                                  f"Max-Age={SESSION_SECONDS}"])
        self.assertEqual(SESSION_SECONDS, 30 * 86400)

        identity = first.identity()
        self.assertEqual((identity.user_id, identity.user_name, identity.role), (1, "ada", "owner"))
        self.assertEqual((identity.device_id, identity.device_name), (1, "书房电脑"))
        self.assertRegex(identity.session_id, r"\A[0-9a-f]{16}\Z")
        self.assertNotIn(identity.session_id, value)
        self.assertTrue(identity.fresh)
        self.assertIsNone(identity.set_cookie)
        self.assertIn(b"/auth/static/devices.js", first.get("/auth/").body)

        status, state = first.get_json("/auth/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["app"], {"name": self.APP})
        self.assertEqual(state["user"], {"id": 1, "name": "ada", "role": "owner"})
        self.assertEqual(state["device"], {"id": 1, "name": "书房电脑"})
        self.assertEqual(state["devices"], [{"id": 1, "name": "书房电脑", "created": START, "last_used": START,
                                             "current": True}])

        self.clock.tick(FRESH_SECONDS)
        self.assertFalse(first.identity().fresh)
        self.assertEqual(first.post("/auth/link"), (403, {"error": "请输入验证器里的 6 位验证码", "code": "REVERIFY"}))
        self.assertEqual(first.post("/auth/verify", {"code": self.code()}), (200, {"fresh": True, "fresh_seconds": 300}))
        self.assertTrue(first.identity().fresh)
        status, made = first.post("/auth/link")
        self.assertEqual((status, made["expires_in"]), (200, LINK_SECONDS))
        self.assertRegex(made["url"], r"\Ahttps://console\.example\.test/auth/enroll#[A-Za-z0-9_-]{43}\Z")

        self.clock.tick(30)
        second = Browser(self.auth, agent="Phone/2.0")
        status, data = second.post("/auth/enroll", {"token": made["url"].partition("#")[2], "code": self.code(),
                                                    "device_name": "手机"})
        self.assertEqual((status, data["device"]), (200, {"id": 2, "name": "手机"}))
        self.assertEqual([(d["name"], d["current"]) for d in first.get_json("/auth/state")[1]["devices"]],
                         [("书房电脑", True), ("手机", False)])
        self.assertEqual([(d["name"], d["current"]) for d in second.get_json("/auth/state")[1]["devices"]],
                         [("书房电脑", False), ("手机", True)])

        second_session = second.identity().session_id
        self.assertEqual(self.ended, [])
        self.assertEqual(first.post("/auth/revoke", {"device_id": 2}), (200, {}))
        self.assertEqual(self.ended, [second_session])
        self.assertIsNone(second.identity())
        self.assertEqual(second.get_json("/auth/state")[0], 401)
        self.assertIn(b'data-t="closedTitle"', second.get("/auth/").body)

        first_session = first.identity().session_id
        self.assertEqual(first.post("/auth/logout"), (200, {}))
        self.assertEqual(dict(first.last.headers)["Set-Cookie"],
                         "__Host-zcba=; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=0")
        self.assertIsNone(first.cookie)
        self.assertEqual(self.ended, [second_session, first_session])
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM devices"), [{"n": 0}])

        self.assertEqual(self.actions(), ["add-user", "link", "enroll", "verify", "link", "enroll", "revoke", "logout"])
        enrol = self.rows("SELECT * FROM audit WHERE action = 'enroll' ORDER BY id")[1]
        self.assertEqual((enrol["ts"], enrol["user_name"], enrol["device_id"], enrol["peer"], enrol["detail"]),
                         (self.clock(), "ada", 2, PEER, "手机"))

    def test_everybody_signed_out(self) -> None:
        self.add_user()
        self.add_user("bob", "member")
        laptop, phone, other = self.enrolled(device="laptop"), self.enrolled(device="phone"), self.enrolled("bob")
        sessions = [laptop.identity().session_id, phone.identity().session_id]
        pending = self.link()
        self.clock.tick(FRESH_SECONDS)
        self.assertEqual(laptop.post("/auth/logout-all")[1]["code"], "REVERIFY")
        self.assertEqual(self.ended, [])
        self.assertEqual(laptop.post("/auth/verify", {"code": self.code()})[0], 200)
        self.assertEqual(laptop.post("/auth/logout-all"), (200, {}))
        self.assertIsNone(laptop.cookie)
        self.assertEqual(sorted(self.ended), sorted(sessions))
        self.assertIsNone(phone.identity())
        self.assertIsNotNone(other.identity())
        self.clock.tick(30)
        self.assertEqual(Browser(self.auth).post("/auth/enroll", {"token": pending, "code": self.code()})[0], 403)

    def test_a_new_link_ends_the_one_before(self) -> None:
        self.add_user()
        earlier, later = self.link(), self.link()
        self.assertEqual(Browser(self.auth).post("/auth/enroll", {"token": earlier, "code": self.code()})[0], 403)
        self.clock.tick(30)
        self.assertEqual(Browser(self.auth).post("/auth/enroll", {"token": later, "code": self.code()})[0], 200)

    def test_an_owner_manages_everybody_s_devices_and_a_member_only_their_own(self) -> None:
        self.add_user("ada", "owner")
        self.add_user("bob", "member")
        owner, member = self.enrolled("ada"), self.enrolled("bob", "bob 的电脑")
        members_phone = self.enrolled("bob", "bob 的手机")
        status, state = owner.get_json("/auth/state")
        self.assertEqual([d["id"] for d in state["devices"]], [1])
        self.assertEqual([(o["user"], [d["name"] for d in o["devices"]]) for o in state["others"]],
                         [({"id": 2, "name": "bob"}, ["bob 的电脑", "bob 的手机"])])
        status, state = member.get_json("/auth/state")
        self.assertNotIn("others", state)
        self.assertEqual([d["name"] for d in state["devices"]], ["bob 的电脑", "bob 的手机"])
        self.assertTrue(member.identity().fresh)
        refusal = (404, {"error": "没有这台设备", "code": "NOT_FOUND"})
        self.assertEqual(member.post("/auth/revoke", {"device_id": 1}), refusal)
        self.assertEqual(member.post("/auth/revoke", {"device_id": 99}), refusal)
        self.assertIsNotNone(owner.identity())
        self.assertEqual(member.post("/auth/revoke", {"device_id": 3}), (200, {}))
        self.assertIsNone(members_phone.identity())
        self.assertEqual(owner.post("/auth/revoke", {"device_id": 2}), (200, {}))
        self.assertIsNone(member.identity())
        self.assertEqual(self.rows("SELECT user_name, detail FROM audit WHERE action = 'revoke' ORDER BY id"),
                         [{"user_name": "bob", "detail": "device 3 of bob: bob 的手机"},
                          {"user_name": "ada", "detail": "device 2 of bob: bob 的电脑"}])

    def test_removing_this_device_is_signing_out(self) -> None:
        self.add_user()
        browser = self.enrolled()
        self.clock.tick(FRESH_SECONDS)
        self.assertEqual(browser.post("/auth/revoke", {"device_id": 1}), (200, {}))
        self.assertIsNone(browser.cookie)
        self.assertEqual(self.actions()[-1], "logout")
        self.assertEqual(Browser(self.auth).post("/auth/logout")[0], 200)

    def test_the_host_s_own_audit_lines(self) -> None:
        self.add_user()
        browser = self.enrolled()
        self.auth.audit(browser.identity(), "conversation-new", "claude in /srv/example", peer=PEER)
        self.auth.audit(None, "started")
        self.auth.audit(browser.identity(), "x" * 500, "line one\nline two\x1b[2J %s %d " + "y" * 1000, peer="p" * 500)
        with self.assertLogs("zcb_auth", "ERROR"):
            self.auth.audit(object(), None, object())
        rows = self.rows("SELECT * FROM audit ORDER BY id DESC LIMIT 3")[::-1]
        first, second = rows[0], rows[1]
        self.assertEqual((first["user_name"], first["device_id"], first["peer"], first["action"], first["detail"]),
                         ("ada", 1, PEER, "conversation-new", "claude in /srv/example"))
        self.assertEqual((second["user_id"], second["action"], second["detail"], second["peer"]),
                         (None, "started", None, ""))
        self.assertEqual((len(rows[2]["action"]), len(rows[2]["detail"]), len(rows[2]["peer"])), (64, 500, 64))
        self.assertTrue(rows[2]["detail"].startswith("line one line two [2J %s %d yyy"), rows[2]["detail"][:40])


class Check(AuthCase):
    def setUp(self) -> None:
        super().setUp()
        self.add_user()
        self.browser = self.enrolled()

    def test_never_raises_whatever_the_headers_are(self) -> None:
        class Hostile:
            def get_all(self, name: str) -> list[str]:
                raise RuntimeError("no headers for you")

        class Odd(dict):
            def items(self):
                raise RuntimeError("nor here")

        value = self.browser.value()
        for headers in (None, 5, "Cookie", [], {}, Hostile(), Odd(), {"Cookie": None}, {"Cookie": 5},
                        {"Cookie": value.encode()}, {"Cookie": ["__Host-zcba=" + value]}, {5: "x", None: "y"},
                        {"Cookie": "__Host-zcba"}, {"Cookie": "__Host-zcba="}, {"Cookie": "=;=;;; ;"},
                        {"Cookie": "__Host-zcba=" + "\udcff" * 43}, {"Cookie": "__Host-zcba=" + "é" * 43},
                        {"Cookie": "__Host-zcba=" + value + "\x00"}, {"Cookie": "__Host-zcba=" + value[:-1]},
                        {"Cookie": "__Host-zcba=" + value + "x"}, {"Cookie": "__Host-zcba=" + "A" * 43},
                        {"Cookie": "x" * 200000}, {"Cookie": "__Host-zcba=" + "a;" * 100000},
                        {"Cookie": "zcba=" + value}, {"Cookie": "__Host-zcba =" + value + "; __Host-zcba=" + value}):
            with self.subTest(headers=repr(headers)[:60]):
                self.assertIsNone(self.auth.check(headers))

    def test_the_shapes_of_headers_a_host_may_hand_over(self) -> None:
        value = self.browser.value()
        message = email.message.Message()
        message["Cookie"] = "theme=dark; __Host-zcba=" + value
        for headers in (message, {"Cookie": "__Host-zcba=" + value}, {"cookie": "__Host-zcba=" + value},
                        {"COOKIE": " other=1;  __Host-zcba=" + value + " ; more=2"}):
            self.assertEqual(self.auth.check(headers).user_name, "ada")

    def test_two_session_cookies_mean_none(self) -> None:
        value = self.browser.value()
        self.assertIsNone(self.auth.check({"Cookie": f"__Host-zcba={value}; __Host-zcba=planted"}))
        self.assertIsNone(self.auth.check({"Cookie": f"__Host-zcba=planted; __Host-zcba={value}"}))
        message = email.message.Message()
        message["Cookie"] = "__Host-zcba=" + value
        message["Cookie"] = "__Host-zcba=" + value
        self.assertIsNone(self.auth.check(message))

    def test_a_file_that_cannot_be_read_means_nobody(self) -> None:
        self.auth.store.db.close()
        with self.assertLogs("zcb_auth", "ERROR"):
            self.assertIsNone(self.browser.identity())

    def test_cheap_one_read_and_a_write_at_most_once_a_minute(self) -> None:
        statements: list[str] = []
        self.auth.store.db.set_trace_callback(statements.append)
        for _ in range(50):
            self.assertIsNotNone(self.browser.identity())
        self.assertEqual(len(statements), 50, statements[:3])
        self.assertTrue(all(statement.startswith("SELECT") for statement in statements))
        self.clock.tick(31)
        self.browser.identity()
        self.browser.identity()
        self.assertEqual([s.split()[0] for s in statements[50:]], ["SELECT", "UPDATE", "SELECT"])
        self.assertEqual(self.rows("SELECT last_used FROM devices"), [{"last_used": self.clock()}])

    def test_fresh_lasts_five_minutes_and_not_backwards(self) -> None:
        self.clock.tick(FRESH_SECONDS - 31)
        self.assertTrue(self.browser.identity().fresh)
        self.clock.tick(1)
        self.assertFalse(self.browser.identity().fresh)
        self.clock.tick(-400)
        self.assertFalse(self.browser.identity().fresh)

    def test_verified_ago_counts_from_the_last_correct_code_and_not_backwards(self) -> None:
        self.assertEqual(self.browser.identity().verified_ago, 30)
        self.clock.tick(29)
        self.assertEqual(self.browser.identity().verified_ago, 59)
        self.assertEqual(self.browser.post("/auth/verify", {"code": self.wrong_code()})[0], 403)
        self.assertEqual(self.browser.identity().verified_ago, 59)
        self.assertEqual(self.browser.post("/auth/verify", {"code": self.code()})[0], 200)
        self.assertEqual(self.browser.identity().verified_ago, 0)
        self.clock.tick(FRESH_SECONDS + 100)
        identity = self.browser.identity()
        self.assertEqual((identity.fresh, identity.verified_ago), (False, 400))
        self.clock.tick(-400.5)
        identity = self.browser.identity()
        self.assertEqual((identity.fresh, identity.verified_ago), (False, None))
        self.clock.tick(0.5)
        self.assertEqual(self.browser.identity().verified_ago, 0)

    def test_the_thirty_days_slide_once_a_day(self) -> None:
        value = self.browser.value()
        self.clock.time = START + RENEW_EVERY - 1
        self.assertIsNone(self.browser.identity().set_cookie)
        self.assertEqual(self.rows("SELECT expires FROM devices"), [{"expires": START + SESSION_SECONDS}])
        self.clock.tick(1)
        identity = self.browser.identity()
        self.assertEqual(identity.set_cookie,
                         f"__Host-zcba={value}; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age={SESSION_SECONDS}")
        self.assertEqual(self.rows("SELECT expires, cookie_set FROM devices"),
                         [{"expires": self.clock() + SESSION_SECONDS, "cookie_set": self.clock()}])
        self.assertIsNone(self.browser.identity().set_cookie)
        self.clock.tick(RENEW_EVERY)
        self.assertEqual(dict(self.browser.get("/auth/state").headers)["Set-Cookie"], identity.set_cookie)
        self.assertNotIn("Set-Cookie", dict(self.browser.get("/auth/state").headers))

    def test_a_check_that_cannot_hand_the_cookie_on_leaves_the_renewal_to_the_next_request(self) -> None:
        self.clock.tick(RENEW_EVERY)
        headers = self.browser.headers()
        self.assertIsNone(self.auth.check(headers, renew=False).set_cookie)
        self.assertEqual(self.rows("SELECT last_used, cookie_set FROM devices"),
                         [{"last_used": self.clock(), "cookie_set": START}])
        self.assertIsNotNone(self.browser.identity().set_cookie)
        self.clock.tick(SESSION_SECONDS)
        self.assertIsNone(self.auth.check(headers, renew=False), "it is held to the session's end all the same")

    def test_used_every_day_it_lives_on_and_unused_for_thirty_days_it_is_over(self) -> None:
        for _ in range(20):
            self.clock.tick(86400)
            self.assertIsNotNone(self.browser.identity())
        session = self.browser.identity().session_id
        self.clock.tick(SESSION_SECONDS - 1)
        self.assertIsNotNone(self.browser.identity())
        self.clock.tick(SESSION_SECONDS)
        self.assertIsNone(self.browser.identity())
        self.assertEqual(self.browser.get_json("/auth/state")[0], 401)
        self.assertEqual(self.ended, [])
        self.auth.sweep()
        self.auth.sweep()
        self.assertEqual(self.ended, [session])
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM devices"), [{"n": 0}])
        self.assertEqual(self.actions()[-1], "expired")

    def test_plain_cookie_name_only_without_secure_cookies(self) -> None:
        value = self.browser.value()
        self.assertIsNone(self.auth.check({"Cookie": "zcba=" + value}))
        self.auth.close()
        plain = self.make_auth(origin="http://127.0.0.1:8123", insecure_cookies=True)
        self.assertEqual(plain.check({"Cookie": "zcba=" + value}).user_name, "ada")
        self.assertIsNone(plain.check({"Cookie": "__Host-zcba=" + value}))
        browser = Browser(plain)
        status, _ = browser.post("/auth/enroll", {"token": self.link_of(plain), "code": self.code()},
                                 headers={"X-ZCB": "1", "Origin": "http://127.0.0.1:8123"})
        self.assertEqual(status, 200)
        self.assertEqual(dict(browser.last.headers)["Set-Cookie"].split("; ")[1:],
                         ["HttpOnly", "SameSite=Strict", "Path=/", f"Max-Age={SESSION_SECONDS}"])
        self.assertTrue(browser.cookie.startswith("zcba="))

    def link_of(self, auth: Auth) -> str:
        token = secrets.token_urlsafe(32)
        self.assertTrue(auth.store.make_link(1, sha256_hex(token), self.clock()))
        return token


class HostVerify(AuthCase):

    def setUp(self) -> None:
        super().setUp()
        self.add_user()
        self.browser = self.enrolled()

    def verify(self, code: object, browser: Browser | None = None) -> str:
        return self.auth.verify((browser or self.browser).identity(), code, "203.0.113.9")

    def test_a_code_is_good_once_whichever_way_it_came(self) -> None:
        code = self.code()
        self.assertEqual(self.verify(code), "ok")
        self.assertEqual(self.browser.identity().verified_ago, 0)
        self.assertEqual(self.verify(code), "wrong")
        self.assertEqual(self.browser.post("/auth/verify", {"code": code}),
                         (403, {"error": texts.BAD_CODE, "code": "BAD_CODE"}))
        self.clock.tick(30)
        code = self.code()
        self.assertEqual(self.browser.post("/auth/verify", {"code": code})[0], 200)
        self.assertEqual(self.verify(code), "wrong")
        self.assertEqual(self.rows("SELECT action, peer FROM audit WHERE action IN ('verify', 'code-wrong') ORDER BY id"),
                         [{"action": "verify", "peer": "203.0.113.9"}, {"action": "code-wrong", "peer": "203.0.113.9"},
                          {"action": "code-wrong", "peer": PEER}, {"action": "verify", "peer": PEER},
                          {"action": "code-wrong", "peer": "203.0.113.9"}])

    def test_wrong_codes_are_counted_with_the_routes_and_end_the_session(self) -> None:
        session, cookie = self.browser.identity().session_id, self.browser.cookie
        identity = self.browser.identity()
        for _ in range(2):
            self.assertEqual(self.browser.post("/auth/verify", {"code": self.wrong_code()})[0], 403)
        for code in [None, 123456, "12345"][:DEVICE_FAILS - 3]:
            self.assertEqual(self.verify(code), "wrong")
        self.assertEqual(self.ended, [])
        self.assertEqual(self.rows("SELECT fails FROM devices"), [{"fails": DEVICE_FAILS - 1}])
        self.assertEqual(self.auth.verify(identity, self.wrong_code()), "gone")
        self.assertEqual(self.ended, [session])
        self.assertIsNone(self.auth.check({"Cookie": cookie}))
        self.assertEqual(self.actions()[-2:], ["code-wrong", "device-out"])
        self.assertEqual(self.auth.verify(identity, self.code()), "gone")

    def test_a_correct_code_ends_the_count(self) -> None:
        for _ in range(DEVICE_FAILS - 1):
            self.assertEqual(self.verify(self.wrong_code()), "wrong")
        self.assertEqual(self.verify(self.code()), "ok")
        self.assertEqual(self.rows("SELECT fails FROM devices"), [{"fails": 0}])

    def test_locked_and_shut_out(self) -> None:
        self.auth.store.db.execute("UPDATE users SET locked_until = ?", (self.clock() + 60,))
        self.assertEqual(self.verify(self.code()), "locked")
        self.assertEqual(self.browser.post("/auth/verify", {"code": self.code()})[0], 429)
        self.assertEqual(self.rows("SELECT fails FROM devices"), [{"fails": 0}])
        identity = self.browser.identity()
        self.auth.store.db.execute("UPDATE users SET locked_until = 0, locked = 1")
        self.assertEqual(self.auth.verify(identity, self.code()), "gone")

    def test_the_route_is_this_function(self) -> None:
        device = self.browser.identity().device_id
        for word, answer in (("ok", (200, {"fresh": True, "fresh_seconds": FRESH_SECONDS})),
                             ("wrong", (403, {"error": texts.BAD_CODE, "code": "BAD_CODE"})),
                             ("locked", (429, {"error": texts.LOCKED, "code": "TOO_MANY"})),
                             ("gone", (401, {"error": texts.LOGIN, "code": "LOGIN"}))):
            with mock.patch.object(Auth, "verify", autospec=True, return_value=word) as called:
                self.assertEqual(self.browser.post("/auth/verify", {"code": "135790"}), answer, word)
            self.assertEqual(called.call_count, 1)
            this, identity, code, peer = called.call_args.args
            self.assertEqual((this, identity.device_id, code, peer), (self.auth, device, "135790", PEER))

class Origins(unittest.TestCase):
    def make(self, origin: str, **options: Any) -> Auth:
        tmp = tempfile.TemporaryDirectory(prefix="zcb-auth-test-")
        self.addCleanup(tmp.cleanup)
        auth = Auth(os.path.join(tmp.name, "auth.db"), origin=origin, app_name="x", **options)
        self.addCleanup(auth.close)
        return auth

    def test_as_a_browser_writes_it(self) -> None:
        self.assertEqual(self.make("https://Console.Example.test:443/").origin, "https://console.example.test")
        self.assertEqual(self.make("https://console.example.test:8443").origin, "https://console.example.test:8443")
        self.assertEqual(self.make("http://127.0.0.1:80", insecure_cookies=True).origin, "http://127.0.0.1")
        self.assertEqual(self.make("http://[::1]:8080", insecure_cookies=True).origin, "http://[::1]:8080")

    def test_what_is_not_an_origin_does_not_start(self) -> None:
        for origin in ("", "console.example.test", "https://", "https://console.example.test/console",
                       "https://console.example.test?x=1", "https://user@console.example.test", "ftp://console.example.test",
                       "https://console.example.test:99999", "https://console.example.test:port",
                       "http://console.example.test"):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                self.make(origin)


class Routes(AuthCase):
    def setUp(self) -> None:
        super().setUp()
        self.add_user()
        self.browser = self.enrolled()

    def assert_safe(self, response: AuthResponse) -> None:
        headers = dict(response.headers)
        self.assertEqual(len(headers), len(response.headers), "a header twice")
        for key, value in SECURITY_HEADERS:
            self.assertEqual(headers.get(key), value, key)
        self.assertNotIn("Content-Length", headers)
        self.assertIsInstance(response.body, bytes)

    def test_every_answer_carries_the_security_headers(self) -> None:
        self.assertEqual(dict(SECURITY_HEADERS), {
            "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                                       "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
            "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
            "Cache-Control": "no-store",
            "Cross-Origin-Opener-Policy": "same-origin", "Cross-Origin-Resource-Policy": "same-origin",
            "Permissions-Policy": "accelerometer=(), camera=(), clipboard-read=(), clipboard-write=(self), "
                                  "display-capture=(), geolocation=(), gyroscope=(), magnetometer=(), microphone=(), "
                                  "midi=(), payment=(), usb=()"})
        stranger = Browser(self.auth)
        for response, status, content_type in (
                (self.browser.get("/auth/"), 200, "text/html; charset=utf-8"),
                (stranger.get("/auth"), 200, "text/html; charset=utf-8"),
                (stranger.get("/auth/enroll"), 200, "text/html; charset=utf-8"),
                (stranger.get("/auth/static/auth.css"), 200, "text/css; charset=utf-8"),
                (stranger.get("/auth/static/enroll.js"), 200, "text/javascript; charset=utf-8"),
                (self.browser.get("/auth/state"), 200, "application/json; charset=utf-8"),
                (stranger.get("/auth/state"), 401, "application/json; charset=utf-8"),
                (stranger.get("/auth/nothing"), 404, "application/json; charset=utf-8"),
                (self.auth.handle("PUT", "/auth/state", "", {}, b"", PEER), 405, "application/json; charset=utf-8"),
                (self.auth.handle("POST", "/auth/logout", "", {}, b"", PEER), 403, "application/json; charset=utf-8"),
                (self.auth.handle("POST", "/auth/enroll", "", {"X-ZCB": "1"}, b"{}", PEER), 403,
                 "application/json; charset=utf-8")):
            with self.subTest(status=status, type=content_type):
                self.assertEqual((response.status, dict(response.headers)["Content-Type"]), (status, content_type))
                self.assert_safe(response)

    def test_a_bug_is_a_500_not_an_exception(self) -> None:
        def boom(identity: Any) -> AuthResponse:
            raise RuntimeError("a bug")

        self.auth._gets["/auth/state"] = boom
        with self.assertLogs("zcb_auth", "ERROR"):
            response = self.browser.get("/auth/state")
        self.assertEqual((response.status, json.loads(response.body)), (500, {"error": "服务器内部错误", "code": "INTERNAL"}))
        self.assert_safe(response)

    def test_unknown_addresses_and_methods(self) -> None:
        for path in ("/auth/nothing", "/auth/enroll/", "/auth//", "/auth/state/x", "/authx", "/", "", "/auth/static",
                     "/auth/static/", "/auth/static/nothing.js", "/auth/static/enroll.html", "/auth/static/devices.html",
                     "/auth/static/../auth.py", "/auth/static/../../zcb_auth/store.py", "/auth/static/%2e%2e/auth.py",
                     "/auth/static/..%2fauth.py", "/auth/static/./auth.css", "/auth/static//auth.css",
                     "/auth/static/auth.css/", "/auth/static/auth.css%00", "/auth/static/auth.css\x00.js",
                     "/auth/static//etc/passwd", "/auth/static/" + self.db, "/auth/static/..\\auth.py",
                     "/auth/../auth/state", "/AUTH/state"):
            for method in ("GET", "POST"):
                with self.subTest(path=path, method=method):
                    response = self.auth.handle(method, path, "", self.browser.headers(**{"X-ZCB": "1"}), b"", PEER)
                    self.assertEqual((response.status, json.loads(response.body)["code"]), (404, "NOT_FOUND"))
        for method, path in (("POST", "/auth/"), ("POST", "/auth/state"), ("GET", "/auth/verify"), ("GET", "/auth/link"),
                             ("GET", "/auth/logout"), ("GET", "/auth/logout-all"), ("GET", "/auth/revoke"),
                             ("PUT", "/auth/enroll"), ("DELETE", "/auth/state"), ("HEAD", "/auth/"),
                             ("OPTIONS", "/auth/enroll"), ("get", "/auth/"), ("POST", "/auth/static/auth.css")):
            with self.subTest(method=method, path=path):
                response = self.auth.handle(method, path, "", self.browser.headers(**{"X-ZCB": "1"}), b"", PEER)
                self.assertEqual((response.status, json.loads(response.body)["code"]), (405, "METHOD_NOT_ALLOWED"))
        self.assertIsNotNone(self.browser.identity())

    def test_only_the_module_s_own_files_are_served(self) -> None:
        names = sorted(name for name in os.listdir(os.path.join(os.path.dirname(totp.__file__), "static")))
        self.assertEqual(names, ["api.js", "auth.css", "closed.html", "closed.js", "devices.html", "devices.js",
                                 "enroll.html", "enroll.js", "texts.js"])
        for name in names:
            response = Browser(self.auth).get("/auth/static/" + name)
            self.assertEqual(response.status, 404 if name.endswith(".html") else 200, name)

    def test_state_changes_need_the_header_and_the_origin(self) -> None:
        cookie = self.browser.cookie
        good = {"Cookie": cookie, "X-ZCB": "1", "Origin": ORIGIN}
        twice = email.message.Message()
        for key, value in (*good.items(), ("Origin", ORIGIN)):
            twice[key] = value
        refused = (403, {"error": "请求来源不对", "code": "BAD_ORIGIN"})
        for path in ("/auth/enroll", "/auth/verify", "/auth/link", "/auth/revoke", "/auth/logout", "/auth/logout-all"):
            for headers in ({"Cookie": cookie}, {"Cookie": cookie, "Origin": ORIGIN}, {**good, "X-ZCB": "0"},
                            {**good, "X-ZCB": "true"}, {**good, "X-ZCB": " 1"}, {**good, "Origin": "null"},
                            {**good, "Origin": "https://evil.example.test"}, {**good, "Origin": ORIGIN + ".evil.test"},
                            {**good, "Origin": "http://console.example.test"}, {**good, "Origin": ORIGIN + "/"},
                            {**good, "Origin": ""}, twice, None, 5):
                with self.subTest(path=path, headers=repr(headers)[:80]):
                    self.assertEqual(self.browser.post(path, {"device_id": 1}, headers=headers), refused)
        self.assertIsNotNone(self.browser.identity())
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM devices"), [{"n": 1}])
        self.assertEqual(self.browser.post("/auth/verify", {"code": self.code()},
                                           headers={"cookie": cookie, "x-zcb": "1"})[0], 200)
        self.assertEqual(self.browser.post("/auth/logout", headers={"COOKIE": cookie, "X-Zcb": "1", "origin": ORIGIN})[0],
                         200)

    def test_reading_changes_nothing(self) -> None:
        def everything() -> list[Any]:
            return [self.rows(f"SELECT * FROM {table} ORDER BY 1")
                    for table in ("meta", "users", "devices", "links", "audit")]

        pending = self.link()
        before = everything()
        stranger = Browser(self.auth)
        for browser in (self.browser, stranger):
            for path in ("/auth", "/auth/", "/auth/enroll", "/auth/state", "/auth/static/auth.css", "/auth/verify",
                         "/auth/link", "/auth/revoke", "/auth/logout", "/auth/logout-all", "/auth/nothing"):
                browser.get(path)
                self.auth.handle("GET", path, "token=" + pending + "&code=" + self.code(), browser.headers(),
                                 json.dumps({"token": pending, "code": self.code(), "device_id": 1}).encode(), PEER)
        self.assertEqual(everything(), before)
        self.assertIsNone(stranger.cookie)

    def test_bodies_that_are_not_what_a_route_takes(self) -> None:
        deep = b"[" * 1500 + b"]" * 1500
        long_number = b'{"device_id": ' + b"9" * 4000 + b"}"
        for path in ("/auth/enroll", "/auth/verify", "/auth/link", "/auth/revoke", "/auth/logout", "/auth/logout-all"):
            for raw in (b"not json", b"[]", b'"text"', b"5", b"null", b"true", b"{", b"\xff\xfe{}", b"{}\x00",
                        b'{"a": 1}{"b": 2}', deep, b'{"a":' * 500, "{}", None, 5):
                with self.subTest(path=path, raw=repr(raw)[:30]):
                    headers = self.browser.headers(**{"X-ZCB": "1"})
                    response = self.auth.handle("POST", path, "", headers, raw, PEER)
                    self.assertEqual((response.status, json.loads(response.body)),
                                     (400, {"error": "请求不对", "code": "BAD_REQUEST"}))
            if path == "/auth/revoke":
                self.assertEqual(self.browser.post(path, raw=long_number)[0], 400)
            response = self.auth.handle("POST", path, "", self.browser.headers(**{"X-ZCB": "1"}),
                                        b" " * (Auth.MAX_BODY + 1), PEER)
            self.assertEqual((response.status, json.loads(response.body)), (413, {"error": "请求太大", "code": "TOO_LARGE"}))
        self.assertEqual(Auth.MAX_BODY, 4096)
        self.assertEqual(set(self.auth._posts), Auth.BODY_PATHS)
        self.assertIsNotNone(self.browser.identity())

    def test_fields_of_the_wrong_kind(self) -> None:
        for device_id in (None, "2", "1", 1.0, 2.5, True, False, [2], {"id": 2}, 0, -1, 2 ** 53, 2 ** 80, 1e999,
                          float("nan")):
            with self.subTest(device_id=repr(device_id)):
                status, data = self.browser.post("/auth/revoke", raw=json.dumps({"device_id": device_id}).encode())
                self.assertEqual((status, data["code"]), (400, "BAD_REQUEST"))
        self.assertEqual(self.browser.post("/auth/revoke", {})[0], 400)
        for code in (None, int(self.code()), [self.code()], {"code": self.code()}, True, "", "12345", self.code() + "0",
                     "\ud800" * 6, "0" * 3000):
            with self.subTest(code=repr(code)[:30]):
                status, data = self.browser.post("/auth/verify", raw=json.dumps({"code": code}).encode())
                if (status, data.get("code")) != (403, "BAD_CODE"):
                    self.assertEqual(status, 401, data)
                    self.browser = self.enrolled()
        self.assertEqual(self.browser.post("/auth/link", {"user": "bob", "user_id": 2, "token": "x" * 43})[0], 200)
        self.assertEqual(self.rows("SELECT user_id FROM links ORDER BY id DESC LIMIT 1"), [{"user_id": 1}])

    def test_arguments_a_host_should_never_pass_are_survived(self) -> None:
        for args in ((None, "/auth/", "", {}, b"", PEER), ("GET", None, "", {}, b"", PEER),
                     ("GET", b"/auth/", "", {}, b"", PEER), ("GET", "/auth/", None, None, None, None),
                     ("GET", "/auth/", {"a": ["b"]}, 5, b"", 5), ("POST", "/auth/enroll", "", None, b"{}", None),
                     ("POST", "/auth/enroll", "", {"X-ZCB": "1"}, b"{}", b"\xff"),
                     ("POST", "/auth/enroll", "", {"X-ZCB": "1"}, b"{}", "x" * 100000 + "\n\x1b[2J"),
                     ("POST", "/auth/enroll", "", {"X-ZCB": "1", "User-Agent": 5}, bytearray(b"{}"), "")):
            with self.subTest(args=repr(args)[:80]):
                response = self.auth.handle(*args)
                self.assertIsInstance(response, AuthResponse)
                self.assertIn(response.status, (200, 400, 403, 404, 405))

    def test_the_host_s_name_goes_into_the_pages_as_text(self) -> None:
        self.auth.close()
        auth = self.make_auth(app_name_override='<script>alert(1)</script>&"')
        for path in ("/auth/", "/auth/enroll"):
            body = Browser(auth).get(path).body.decode("utf-8")
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;&amp;&quot;", body)
            self.assertNotIn("<script>alert", body)
            self.assertNotIn("{{", body)

    def test_the_pages_name_the_host_s_icon_when_it_gave_one(self) -> None:
        signed_in = self.browser.headers()
        for headers in ({}, signed_in):
            body = self.auth.handle("GET", "/auth/", "", headers, b"", PEER).body.decode("utf-8")
            self.assertNotIn('rel="icon"', body)
            self.assertNotIn("{{", body)
        self.auth.close()
        auth = self.make_auth(icon="/static/icons/icon-192.png")
        pages = {"closed": auth.handle("GET", "/auth/", "", {}, b"", PEER),
                 "devices": auth.handle("GET", "/auth", "", signed_in, b"", PEER),
                 "enroll": auth.handle("GET", "/auth/enroll", "", {}, b"", PEER)}
        for name, response in pages.items():
            body = response.body.decode("utf-8")
            self.assertIn(f"/auth/static/{name}.js", body)
            self.assertEqual(re.findall(r"<link rel=\"icon\"[^>]*>", body),
                             ['<link rel="icon" href="/static/icons/icon-192.png">'], name)
            self.assertNotIn("{{", body)

    def test_an_icon_that_is_not_a_path_on_this_origin_does_not_start(self) -> None:
        other = os.path.join(self.dir, "other.db")
        for icon in ("", "icon.png", "//elsewhere.example/icon.png", "https://elsewhere.example/icon.png",
                     "javascript:alert(1)", "/a b.png", '/a".png', "/a<b>.png", "/icon.png?v=1", "/icon.png#x", 5):
            with self.subTest(icon=icon), self.assertRaises(ValueError):
                Auth(other, origin=ORIGIN, app_name="x", icon=icon)
        self.assertFalse(os.path.exists(other))

    def make_auth(self, app_name_override: str | None = None, **options: Any) -> Auth:
        if app_name_override is not None:
            self.APP = app_name_override
        return super().make_auth(**options)


if __name__ == "__main__":
    unittest.main()
