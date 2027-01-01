
from __future__ import annotations

import http.client
import json
import os
import stat
import threading
import time
import unittest
from typing import Any
from unittest import mock

from tests.helpers import ORIGIN, Instance, LinkBot, Phone, run_admin
from zcb_auth import Auth, totp
from zcb_auth import texts as auth_texts
from zcb_auth.store import sha256_hex
from zcb_console import phone_api, release, texts
from zcb_console.link import ASK_SECONDS
from zcb_console.release import Release
from zcb_console.server import App

INSTALLED = "1a" * 20
HEAD = "2b" * 20
PREVIOUS = "3c" * 20
NEVER = "4d" * 20
NONCE = "5e" * 16
NOW = 1_800_000_000


class Base(unittest.TestCase):
    BOT = False

    def setUp(self) -> None:
        self.instance = Instance()
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.auth = self.instance.auth
        self.now = float(NOW)
        self.app.release.clock = lambda: self.now
        self.ada = self.instance.person("Ada", 1, role="owner")
        self.ben = self.instance.person("Ben", 2)
        self.dir = self.instance.dir / "release"
        self.install(INSTALLED)
        self.news: dict[str, Any] = {"state": "ok", "branch": "main", "head": HEAD, "ahead": 1, "more": False,
                                     "commits": [{"id": HEAD, "subject": "修登录页", "when": NOW - 3600}]}
        self._codes = iter(range(100000, 1000000))
        self.there: LinkBot | None = None
        if self.BOT:
            self.there = self.bot()
            self.there.__enter__()
            self.addCleanup(self.there.__exit__, None, None, None)


    def install(self, text: str | None) -> None:
        if text is None:
            self.instance.version_path.unlink(missing_ok=True)
        else:
            self.instance.version_path.write_text(text, encoding="utf-8")

    def root_says(self, **fields: Any) -> None:
        status = {"format": 1, "nonce": NONCE, "commit": HEAD, "state": "done", "previous": None, "asked_at": NOW - 50,
                  "started_at": NOW - 49, "finished_at": NOW - 9, "went_back": None, "tail": ""}
        status.update(fields)
        request = self.file("request.json")
        if request is not None and request["nonce"] == status["nonce"]:
            self.root_took()
        self.instance.status_path.write_text(json.dumps(status), encoding="utf-8")

    def root_took(self) -> None:
        (self.dir / "request.json").unlink()

    def good_code(self, said: str = "ok") -> str:
        code = str(next(self._codes))
        self.auth.codes[code] = said
        return code

    def bot(self) -> LinkBot:
        return LinkBot(self.app, lambda op, args: {"ok": True, "data": dict(self.news)})


    def version(self, phone: Phone | None = None) -> dict[str, Any]:
        status, data = (phone or self.ada).json("GET", "/c/version")
        self.assertEqual(status, 200, data)
        return data

    def offered(self) -> dict[str, Any]:
        if self.there is not None:
            return self.version()
        with self.bot():
            return self.version()

    def ask(self, commit: Any = HEAD, phone: Phone | None = None, code: Any = None) -> tuple[int, Any]:
        body = {"commit": commit, "code": self.good_code() if code is None else code}
        status, data = (phone or self.ada).json("POST", "/c/release", body)
        return (status, data) if status == 200 else (status, data["code"])

    def file(self, name: str) -> dict[str, Any] | None:
        path = self.dir / name
        return json.loads(path.read_text(encoding="ascii")) if path.exists() else None

    def asked(self) -> dict[str, Any]:
        self.offered()
        self.assertEqual(self.ask(), (200, {"ok": True}))
        return self.file("asked.json")


class VersionTests(Base):
    def test_what_the_owner_is_told(self) -> None:
        with self.bot() as bot:
            self.assertEqual(self.version(), {"installed": INSTALLED, "repo": self.news, "previous": None, "release": None})
        self.assertEqual(bot.asked, [("repo.news", {"installed": INSTALLED})])
        self.assertFalse(self.dir.exists())

    def test_a_member_is_told_nothing_and_asks_for_nothing(self) -> None:
        code = self.good_code()
        self.root_says(previous=PREVIOUS)
        with self.bot() as bot:
            for method, path, body in (("GET", "/c/version", None), ("POST", "/c/release", {"commit": HEAD, "code": code}),
                                       ("POST", "/c/release", {"commit": PREVIOUS, "code": code})):
                self.assertEqual(self.ben.json(method, path, body), (403, {"error": texts.OWNER_ONLY, "code": "FORBIDDEN"}))
            self.assertEqual(bot.asked, [])
            self.assertEqual(self.ask(HEAD), (400, "NOT_OFFERED"))
        self.assertFalse(self.dir.exists())
        self.assertEqual(self.auth.audits, [])
        self.assertEqual(self.auth.verified, [])

    def test_in_a_checkout_nothing_is_installed(self) -> None:
        self.install(None)
        with self.bot() as bot:
            self.assertEqual(self.version()["installed"], None)
            self.assertEqual(bot.asked, [("repo.news", {"installed": None})])
            self.assertEqual(self.ask(HEAD), (409, "NOT_INSTALLED"))
        self.assertFalse(self.dir.exists())

    def test_version_is_one_line_of_forty_hex_or_nothing(self) -> None:
        for text in (INSTALLED, INSTALLED + "\n"):
            self.install(text)
            self.assertEqual(self.app.release.installed(), INSTALLED, repr(text))
        for text in ("", "\n", INSTALLED[:39], INSTALLED + "0", INSTALLED.upper(), INSTALLED + "\n\n", " " + INSTALLED,
                     INSTALLED + "\n" + HEAD + "\n", INSTALLED + "\r\n", "g" * 40, "v1.2.3\n", "\x00" * 40):
            self.install(text)
            self.assertIsNone(self.app.release.installed(), repr(text))
        self.install(None)
        self.instance.version_path.write_bytes(b"\xff" * 40)
        self.assertIsNone(self.app.release.installed())
        self.instance.version_path.unlink()
        self.instance.version_path.mkdir()
        self.assertIsNone(self.app.release.installed())

    def test_the_bot_away_silent_or_not_to_be_understood(self) -> None:
        self.assertEqual(self.version()["repo"], {"state": "bot_away"})
        with LinkBot(self.app, lambda op, args: None), mock.patch.dict(ASK_SECONDS, {"repo.news": 0.2}):
            self.assertEqual(self.version()["repo"], {"state": "bot_timeout"})
        refusal = {"ok": False, "code": "UNKNOWN_OP", "msg": "the Bot has no such operation"}
        with LinkBot(self.app, lambda op, args: refusal), self.assertLogs("zcb_console", "WARNING"):
            self.assertEqual(self.version()["repo"], {"state": "error"})
        with mock.patch.object(self.app.link, "ask", side_effect=phone_api.LinkError("TOO_MANY")), \
                self.assertNoLogs("zcb_console", "WARNING"):
            self.assertEqual(self.version()["repo"], {"state": "error"})
        for head in (None, "main", HEAD[:39], HEAD.upper(), 7, [HEAD]):
            self.news["head"] = head
            self.assertEqual(self.offered()["repo"], {"state": "error"}, head)
            self.assertEqual(self.app.release._offered, {})
        for state in ("not_set", "unreadable"):
            self.news = {"state": state}
            self.assertEqual(self.offered()["repo"], {"state": state})

    def test_previous_is_roots_word_whatever_the_request(self) -> None:
        self.root_says(nonce=None, previous=PREVIOUS)
        told = self.offered()
        self.assertEqual((told["previous"], told["release"]), (PREVIOUS, None))
        self.assertEqual(self.ask(PREVIOUS), (200, {"ok": True}))
        self.assertEqual(self.file("request.json")["commit"], PREVIOUS)


class AskTests(Base):
    BOT = True

    def test_the_request_is_one_file_of_five_keys(self) -> None:
        self.offered()
        self.now += 12.7
        self.assertEqual(self.ask(), (200, {"ok": True}))
        request = self.file("request.json")
        person = self.app.store.person_by_auth(1)["id"]
        self.assertEqual(sorted(request), ["asked_at", "commit", "format", "nonce", "person"])
        self.assertEqual((request["format"], request["commit"], request["asked_at"], request["person"]),
                         (1, HEAD, NOW + 12, person))
        self.assertIs(type(request["asked_at"]), int)
        self.assertRegex(request["nonce"], r"\A[0-9a-f]{32}\Z")
        path = self.dir / "request.json"
        found, above = os.lstat(path), os.lstat(self.dir)
        self.assertTrue(stat.S_ISREG(found.st_mode) and stat.S_ISDIR(above.st_mode))
        self.assertEqual((stat.S_IMODE(found.st_mode), stat.S_IMODE(above.st_mode)), (0o600, 0o700))
        self.assertEqual((found.st_uid, above.st_uid, found.st_nlink), (os.getuid(), os.getuid(), 1))
        self.assertLessEqual(found.st_size, 4096)
        self.assertEqual(path.read_bytes()[-1:], b"\n")
        self.assertEqual(self.file("asked.json"), {"nonce": request["nonce"], "commit": HEAD, "asked_at": NOW + 12,
                                                   "person": person, "base_run": 0, "expired": False})
        self.assertEqual(stat.S_IMODE(os.lstat(self.dir / "asked.json").st_mode), 0o600)
        self.assertEqual(sorted(os.listdir(self.dir)), ["asked.json", "request.json"])

    def test_a_nonce_is_new_every_time(self) -> None:
        first = self.asked()["nonce"]
        self.root_says(nonce=first, state="refused", tail="made up")
        self.assertNotEqual(self.asked()["nonce"], first)

    def test_the_audit_line_says_who_and_which_commit(self) -> None:
        self.offered()
        self.assertEqual(self.ask(), (200, {"ok": True}))
        self.assertEqual(self.auth.audits, [(1, "release", f"commit={HEAD}", "127.0.0.1")])
        self.assertEqual(self.ask(), (409, "IN_PROGRESS"))
        self.assertEqual(self.ask(NEVER), (400, "NOT_OFFERED"))
        self.root_says(nonce=self.file("asked.json")["nonce"], state="refused")
        self.assertEqual(self.ask(code="000000"), (403, "REVERIFY"))
        self.assertEqual(len(self.auth.audits), 1)
        self.assertNotIn("000000", repr(self.auth.audits))

    def test_the_code_goes_with_the_request(self) -> None:
        self.offered()
        identity = self.auth.sessions[self.ada.cookie]
        identity.fresh = True
        for body in ({"commit": HEAD}, {"commit": HEAD, "code": None}):
            self.assertEqual(self.ada.json("POST", "/c/release", body),
                             (400, {"error": texts.BAD_FIELD.format(name="code"), "code": "BAD_REQUEST"}), body)
        for code in (123456, 123456.0, True, ["123456"], "", "12345", "1234567", "12345a", " 123456", "123456 ",
                     "123456\n", "12 3456", "１２３４５６", "١٢٣٤٥٦", "-12345", "+12345"):
            self.assertEqual(self.ask(code=code), (400, "BAD_REQUEST"), repr(code))
        self.assertEqual(self.auth.verified, [])
        self.assertFalse(self.dir.exists())
        self.assertEqual(self.ada.json("POST", "/c/release", {"commit": HEAD, "code": "000000"}),
                         (403, {"error": texts.CODE_WRONG, "code": "REVERIFY"}))
        self.assertEqual(self.auth.verified, [(identity.session_id, "000000", "127.0.0.1")])
        self.assertFalse(self.dir.exists())
        self.assertEqual(self.auth.audits, [])
        self.assertEqual(self.ada.json("POST", "/c/release", {"commit": HEAD, "code": self.good_code("locked")}),
                         (429, {"error": texts.CODE_LOCKED, "code": "TOO_MANY"}))
        self.assertEqual(self.ada.json("POST", "/c/release", {"commit": HEAD, "code": self.good_code("gone")}),
                         (401, {"error": texts.LOGIN, "code": "LOGIN"}))
        self.assertEqual(self.ask(code=self.good_code("something newer")), (403, "REVERIFY"))
        self.assertFalse(self.dir.exists())
        self.assertEqual(self.ask(), (200, {"ok": True}))

    def test_the_code_that_ends_the_session_clears_its_cookie(self) -> None:
        self.offered()
        identity = self.auth.sessions[self.ada.cookie]
        identity.set_cookie = "zcba=renewed; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000"
        conn = http.client.HTTPConnection("127.0.0.1", self.instance.phone_port, timeout=30)
        try:
            conn.request("POST", "/c/release", body=json.dumps({"commit": HEAD, "code": self.good_code("gone")}),
                         headers={"Cookie": f"zcba={self.ada.cookie}", "X-ZCB": "1", "Origin": ORIGIN,
                                  "Content-Type": "application/json"})
            answer = conn.getresponse()
            body = json.loads(answer.read())
            cookies = [value for key, value in answer.getheaders() if key.lower() == "set-cookie"]
        finally:
            conn.close()
        self.assertEqual((answer.status, body["code"]), (401, "LOGIN"))
        self.assertEqual(cookies, ["zcba=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"])
        status, headers, _ = self.ada.request("POST", "/c/release", {"commit": HEAD, "code": "000000"})
        self.assertEqual((status, headers["set-cookie"]), (403, identity.set_cookie))

    def test_one_code_one_request(self) -> None:
        self.offered()
        code = self.good_code()
        self.assertEqual(self.ask(code=code), (200, {"ok": True}))
        self.root_says(nonce=self.file("asked.json")["nonce"], state="refused")
        self.assertEqual(self.ask(code=code), (403, "REVERIFY"))
        self.assertEqual(len(self.auth.verified), 2)

    def test_the_order_of_the_refusals_and_none_uses_the_code_up(self) -> None:
        code = self.good_code()
        self.install(None)
        for body, field in (({"commit": "main", "code": "x"}, "commit"), ({"commit": HEAD, "code": "x"}, "code")):
            self.assertEqual(self.ada.json("POST", "/c/release", body),
                             (400, {"error": texts.BAD_FIELD.format(name=field), "code": "BAD_REQUEST"}), body)
        for wrong in ("000000", code):
            self.assertEqual(self.ask(code=wrong), (409, "NOT_INSTALLED"))
            self.install(INSTALLED)
            self.assertEqual(self.ask(NEVER, code=wrong), (400, "NOT_OFFERED"))
            self.assertEqual(self.ask(code=wrong), (400, "NOT_OFFERED"))
            self.install(None)
        self.assertEqual(self.auth.verified, [])
        self.install(INSTALLED)
        self.asked()
        verified = len(self.auth.verified)
        self.assertEqual(self.ask(code="000000"), (409, "IN_PROGRESS"))
        self.assertEqual(self.ask(code=code), (409, "IN_PROGRESS"))
        self.assertEqual(len(self.auth.verified), verified)
        self.assertEqual(self.auth.codes.get(code), "ok")
        self.root_says(nonce=self.file("asked.json")["nonce"], state="done")
        self.assertEqual(self.ask(code=code), (200, {"ok": True}))

    def test_an_id_that_was_never_offered(self) -> None:
        self.assertEqual(self.ask(HEAD), (400, "NOT_OFFERED"))
        self.root_says(nonce=None, previous=PREVIOUS)
        self.offered()
        self.assertEqual(self.ada.json("POST", "/c/release", {"commit": NEVER, "code": self.good_code()}),
                         (400, {"error": texts.NOT_OFFERED, "code": "NOT_OFFERED"}))
        self.news["commits"].append({"id": NEVER, "subject": "更早的一个", "when": NOW - 7200})
        self.offered()
        self.assertEqual(self.ask(NEVER), (400, "NOT_OFFERED"))
        self.assertFalse(self.dir.exists())
        for commit in (HEAD, PREVIOUS):
            self.assertEqual(self.ask(commit)[0], 200, commit)
            self.root_says(nonce=self.file("asked.json")["nonce"], state="refused", previous=PREVIOUS)

    def test_an_id_offered_sixteen_minutes_ago(self) -> None:
        self.offered()
        self.now += 16 * 60
        self.assertEqual(self.ask(), (400, "NOT_OFFERED"))
        self.now -= 60 + 1
        self.assertEqual(self.ask(), (200, {"ok": True}))
        self.assertEqual(release.OFFER_SECONDS, 900)

    def test_an_offer_does_not_outlast_a_clock_set_back_or_a_restart(self) -> None:
        self.offered()
        for back in (0.2, 1, release.CLOCK_BACK_SECONDS):
            self.now = NOW - back
            self.app.release.offer()
            self.assertIn(HEAD, self.app.release._offered, back)
        self.now = NOW - release.CLOCK_BACK_SECONDS - 0.5
        self.assertEqual(self.ask(), (400, "NOT_OFFERED"))
        self.now = NOW - 0.2
        self.assertEqual(self.ask()[0], 200)
        self.root_says(nonce=self.file("asked.json")["nonce"], state="refused")
        self.offered()
        self.now -= release.CLOCK_BACK_SECONDS + 0.5
        self.app.release.offer()
        self.assertNotIn(HEAD, self.app.release._offered)
        self.now = NOW
        self.offered()
        second = Release(self.dir, version_path=self.instance.version_path, status_path=self.instance.status_path,
                         clock=lambda: self.now)
        with self.assertRaises(release.Refused) as refused:
            second.ask(HEAD, 10, lambda: None)
        self.assertEqual(refused.exception.code, "NOT_OFFERED")
        self.assertEqual(self.ask(), (200, {"ok": True}))

    def test_the_installed_version_is_not_asked_for(self) -> None:
        self.news.update(head=INSTALLED, ahead=0, commits=[])
        self.root_says(nonce=None, previous=INSTALLED)
        told = self.offered()
        self.assertEqual((told["repo"]["head"], told["previous"]), (INSTALLED, INSTALLED))
        self.assertEqual(self.ask(INSTALLED), (400, "NOT_OFFERED"))
        self.assertFalse(self.dir.exists())

    def test_a_commit_that_is_no_commit_id(self) -> None:
        self.offered()
        for commit in (None, "", "main", HEAD[:39], HEAD + "0", HEAD.upper(), HEAD + "\n", " " + HEAD, "../" + HEAD[3:],
                       7, True, [HEAD], {"id": HEAD}):
            self.assertEqual(self.ask(commit), (400, "BAD_REQUEST"), repr(commit))
        for raw in (b"", b"[]", b'"' + HEAD.encode() + b'"', b"{", b"null"):
            status, data = self.ada.json("POST", "/c/release", raw=raw, headers={"Content-Type": "application/json"})
            self.assertEqual((status, data["code"]), (400, "BAD_REQUEST"), raw)
        self.assertFalse(self.dir.exists())

    def test_a_request_in_progress(self) -> None:
        asked = self.asked()
        self.assertEqual(self.ada.json("POST", "/c/release", {"commit": HEAD, "code": self.good_code()}),
                         (409, {"error": texts.RELEASE_IN_PROGRESS, "code": "IN_PROGRESS"}))
        self.root_says(nonce=asked["nonce"], state="running", finished_at=None)
        self.assertEqual(self.ask(), (409, "IN_PROGRESS"))
        self.assertEqual(self.file("asked.json"), asked)
        for state in ("done", "failed", "refused"):
            self.root_says(nonce=asked["nonce"], state=state)
            self.assertEqual(self.ask()[0], 200, state)
            self.assertNotEqual(self.file("asked.json")["nonce"], asked["nonce"])
            asked = self.file("asked.json")
        self.now += release.RELEASE_WAIT_SECONDS - 1
        self.assertEqual(self.ask(), (409, "IN_PROGRESS"))
        self.now += 1
        self.assertEqual(self.ask(), (200, {"ok": True}))

    def test_asked_is_written_before_the_request(self) -> None:
        self.offered()
        written: list[str] = []
        write = Release._write

        def watched(this: Release, path: Any, data: dict[str, Any]) -> None:
            if path.name == "request.json":
                self.assertEqual(self.file("asked.json")["nonce"], data["nonce"])
            written.append(path.name)
            write(this, path, data)

        with mock.patch.object(Release, "_write", watched):
            self.assertEqual(self.ask(), (200, {"ok": True}))
        self.assertEqual(written, ["asked.json", "request.json"])

    def test_a_request_that_cannot_be_written_is_not_remembered(self) -> None:
        self.offered()
        write = Release._write

        def broken(this: Release, path: Any, data: dict[str, Any]) -> None:
            if path.name == "request.json":
                raise OSError(28, "No space left on device")
            write(this, path, data)

        with mock.patch.object(Release, "_write", broken), self.assertLogs("zcb_console", "ERROR"):
            status, data = self.ada.json("POST", "/c/release", {"commit": HEAD, "code": self.good_code()})
        self.assertEqual((status, data["code"]), (500, "INTERNAL"))
        self.assertEqual(os.listdir(self.dir), [])
        self.assertEqual(self.version()["release"], None)
        self.assertEqual(self.auth.audits, [])
        self.assertEqual(self.ask(), (200, {"ok": True}))

    def test_a_file_that_cannot_be_moved_into_place_leaves_nothing_behind(self) -> None:
        self.offered()
        with mock.patch.object(release.os, "replace", side_effect=OSError(13, "Permission denied")), \
                self.assertLogs("zcb_console", "ERROR"):
            self.assertEqual(self.ask(), (500, "INTERNAL"))
        self.assertEqual(os.listdir(self.dir), [])

    def test_two_requests_at_once_one_wins(self) -> None:
        self.root_says(nonce=None, previous=PREVIOUS)
        self.offered()
        inside, second_came = threading.Event(), threading.Event()
        write, ask = Release._write, Release.ask
        calls = []

        def slow(this: Release, path: Any, data: dict[str, Any]) -> None:
            if not inside.is_set():
                inside.set()
                second_came.wait(10)
                time.sleep(0.3)
            write(this, path, data)

        def counted(this: Release, commit: Any, person_id: int, take_code: Any) -> str:
            calls.append(commit)
            if len(calls) == 2:
                second_came.set()
            return ask(this, commit, person_id, take_code)

        answers: dict[str, tuple[int, Any]] = {}
        with mock.patch.object(Release, "_write", slow), mock.patch.object(Release, "ask", counted):
            code = self.good_code()
            first = threading.Thread(target=lambda: answers.update(first=self.ask(HEAD, code=code)))
            first.start()
            self.assertTrue(inside.wait(10))
            second = threading.Thread(target=lambda: answers.update(second=self.ask(PREVIOUS, code=code)))
            second.start()
            first.join(20)
            second.join(20)
        self.assertEqual(answers, {"first": (200, {"ok": True}), "second": (409, "IN_PROGRESS")})
        self.assertEqual((self.file("request.json")["commit"], self.file("asked.json")["commit"]), (HEAD, HEAD))
        self.assertEqual(self.file("request.json")["nonce"], self.file("asked.json")["nonce"])
        self.assertEqual(len(self.auth.audits), 1)
        self.assertEqual([code for _, code, _ in self.auth.verified], [code])

    def test_offers_are_forgotten_in_time_and_beyond_a_number(self) -> None:
        offers = self.app.release
        ids = [f"{number:040x}" for number in range(release.OFFERS_KEPT + 10)]
        offers.offer(*ids[:5], None, "main", 7, HEAD.upper())
        self.assertEqual(list(offers._offered), ids[:5])
        self.now += release.OFFER_SECONDS - 1
        offers.offer(ids[0])
        self.now += 1
        offers.offer(*ids[5:])
        self.assertEqual(list(offers._offered), ids[-release.OFFERS_KEPT:])
        self.assertLessEqual(len(offers._offered), release.OFFERS_KEPT)
        self.now += release.OFFER_SECONDS
        offers.offer()
        self.assertEqual(offers._offered, {})


class WithTheLoginModule(unittest.TestCase):

    def setUp(self) -> None:
        self.now = float(NOW)
        clock = lambda: self.now
        made: list[Auth] = []

        class Real(Instance):
            def make_app(inner) -> App:
                def auth(on_session_end: Any) -> Auth:
                    made.append(Auth(str(inner.config.auth_db_path), origin=ORIGIN, app_name="测试台",
                                     on_session_end=on_session_end, now=clock))
                    return made[-1]
                app = App(inner.config, auth, static_dir=inner.static, version_path=inner.version_path,
                          status_path=inner.status_path)
                app.poll_interval = 0.01
                return app

        self.instance = Real()
        self.addCleanup(self.instance.close)
        self.addCleanup(lambda: [auth.close() for auth in made])
        self.app = self.instance.app
        self.app.release.clock = clock
        self.instance.version_path.write_text(INSTALLED, encoding="utf-8")
        self.dir = self.instance.dir / "release"
        self.secret = totp.new_secret()
        store = self.app.auth.store
        user = store.add_user("ada", "owner", self.secret, self.now)
        token = "made-up-link-" + "x" * 30
        self.assertTrue(store.make_link(user, sha256_hex(token), self.now))
        run_admin("add-person", "--dir", str(self.instance.dir), "--auth-user", str(user), "--name", "Ada",
                  "--root", "/srv/work/ada")
        self.phone = Phone(self.instance.phone_port)
        status, headers, body = self.phone.request("POST", "/auth/enroll", {"token": token, "code": self.code()})
        self.assertEqual(status, 200, body)
        self.cookie = headers["set-cookie"].split(";")[0]
        self.app.release.offer(HEAD, PREVIOUS)
        self.next_code()

    def code(self) -> str:
        return totp.code_at(self.secret, self.now)

    def next_code(self) -> str:
        self.now += 30
        return self.code()

    def wrong(self) -> str:
        valid = {totp.code_at(self.secret, self.now + 30 * steps) for steps in (-1, 0, 1)}
        return next(code for code in ("000000", "111111", "222222", "333333") if code not in valid)

    def post(self, path: str, body: Any) -> tuple[int, Any]:
        status, _, payload = self.phone.request("POST", path, body, headers={"Cookie": self.cookie})
        return status, json.loads(payload)

    def release(self, commit: str, code: str) -> tuple[int, Any]:
        status, data = self.post("/c/release", {"commit": commit, "code": code})
        return (status, data) if status == 200 else (status, data["code"])

    def finished(self) -> None:
        nonce = json.loads((self.dir / "asked.json").read_text(encoding="ascii"))["nonce"]
        (self.dir / "request.json").unlink()
        self.instance.status_path.write_text(json.dumps({"format": 1, "nonce": nonce, "commit": "0" * 40, "state": "refused"}),
                                             encoding="utf-8")

    def verifications(self) -> int:
        return sum(1 for row in self.app.auth.store.audit_tail(1000) if row["action"] == "verify")

    def test_the_sentences_are_the_login_modules(self) -> None:
        self.assertEqual((texts.CODE_WRONG, texts.CODE_LOCKED), (auth_texts.BAD_CODE, auth_texts.LOCKED))

    def test_a_code_given_to_verify_a_second_before_opens_nothing(self) -> None:
        code = self.code()
        self.assertEqual(self.post("/auth/verify", {"code": code})[0], 200)
        self.now += 1
        self.assertEqual(self.post("/c/release", {"commit": HEAD, "code": code}),
                         (403, {"error": texts.CODE_WRONG, "code": "REVERIFY"}))
        self.assertFalse(self.dir.exists())
        self.assertEqual(self.release(HEAD, self.next_code()), (200, {"ok": True}))

    def test_one_code_cannot_release_twice(self) -> None:
        code = self.code()
        self.assertEqual(self.release(HEAD, code), (200, {"ok": True}))
        self.finished()
        self.now += 1
        self.assertEqual(self.release(PREVIOUS, code), (403, "REVERIFY"))
        self.assertEqual(self.post("/auth/verify", {"code": code})[0], 403)
        self.assertEqual(json.loads((self.dir / "asked.json").read_text(encoding="ascii"))["commit"], HEAD)

    def test_a_refusal_that_comes_anyway_leaves_the_code_unused(self) -> None:
        code = self.code()
        self.assertEqual(self.release(NEVER, code), (400, "NOT_OFFERED"))
        self.assertEqual(self.post("/auth/verify", {"code": code})[0], 200)
        self.assertEqual(self.release(HEAD, self.next_code()), (200, {"ok": True}))
        code = self.next_code()
        self.assertEqual(self.release(PREVIOUS, code), (409, "IN_PROGRESS"))
        self.assertEqual(self.post("/auth/verify", {"code": code})[0], 200)
        for _ in range(6):
            self.assertEqual(self.release(PREVIOUS, self.wrong()), (409, "IN_PROGRESS"))
        self.assertEqual(len(self.app.auth.store.devices()), 1)
        self.assertEqual(self.post("/auth/verify", {"code": self.next_code()})[0], 200)

    def test_wrong_codes_count_as_on_verify(self) -> None:
        wrong = self.wrong()
        for _ in range(4):
            self.assertEqual(self.release(HEAD, wrong), (403, "REVERIFY"))
        status, headers, body = self.phone.request("POST", "/c/release", {"commit": HEAD, "code": wrong},
                                                   headers={"Cookie": self.cookie})
        self.assertEqual((status, json.loads(body)), (401, {"error": texts.LOGIN, "code": "LOGIN"}))
        self.assertEqual(headers["set-cookie"], self.app.auth._gone()[1])
        self.assertIn("Max-Age=0", headers["set-cookie"])
        self.assertEqual(self.app.auth.store.devices(), [])
        self.assertFalse(self.dir.exists())

    def test_two_posts_at_once_with_the_same_code(self) -> None:
        code, before = self.code(), self.verifications()
        start = threading.Barrier(2)
        answers: list[tuple[int, Any]] = []

        def post(commit: str) -> None:
            start.wait(10)
            answers.append(self.release(commit, code))

        threads = [threading.Thread(target=post, args=(commit,)) for commit in (HEAD, PREVIOUS)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(sorted(answers, key=repr), [(200, {"ok": True}), (409, "IN_PROGRESS")], answers)
        self.assertEqual(sorted(os.listdir(self.dir)), ["asked.json", "request.json"])
        self.assertEqual(self.verifications(), before + 1)

class StateTests(Base):

    BOT = True

    def release(self) -> dict[str, Any] | None:
        return self.version()["release"]

    def test_nothing_was_asked(self) -> None:
        self.assertIsNone(self.release())
        self.root_says(state="done")
        self.assertIsNone(self.release())

    def test_asked_and_running_and_the_bot_is_left_alone(self) -> None:
        asked = self.asked()
        waiting = {"commit": HEAD, "state": "asked", "asked_at": NOW, "finished_at": None, "went_back": None, "tail": ""}
        self.there.asked.clear()
        self.now += 30
        self.assertEqual(self.version(), {"installed": INSTALLED, "repo": {"state": "busy"}, "previous": None,
                                          "release": waiting})
        self.root_says(nonce=asked["nonce"], state="running", finished_at=None, tail="正在装…")
        self.assertEqual(self.version(), {"installed": INSTALLED, "repo": {"state": "busy"}, "previous": None,
                                          "release": {**waiting, "state": "running", "tail": "正在装…"}})
        self.assertEqual(self.there.asked, [])
        self.assertEqual(self.app.release._offered, {HEAD: NOW})
        self.root_says(nonce=asked["nonce"], state="done", previous=INSTALLED)
        self.assertEqual(self.version()["repo"], self.news)
        self.assertEqual(self.there.asked, [("repo.news", {"installed": INSTALLED})])

    def test_done_failed_and_refused_are_roots_words(self) -> None:
        asked = self.asked()
        self.install(HEAD + "\n")
        self.root_says(nonce=asked["nonce"], state="done", previous=INSTALLED, finished_at=NOW + 95, tail="装好了\n")
        told = self.version()
        self.assertEqual((told["installed"], told["previous"]), (HEAD, INSTALLED))
        self.assertEqual(told["release"], {"commit": HEAD, "state": "done", "asked_at": NOW, "finished_at": NOW + 95,
                                           "went_back": None, "tail": "装好了\n"})
        self.install(INSTALLED)
        for went_back in (True, False, None):
            asked = self.asked()
            self.root_says(nonce=asked["nonce"], state="failed", went_back=went_back, tail="第 7 步没有做成")
            found = self.release()
            self.assertEqual((found["state"], found["went_back"], found["tail"]), ("failed", went_back, "第 7 步没有做成"))
        asked = self.asked()
        self.root_says(nonce=asked["nonce"], state="refused", finished_at=NOW + 1, tail="请求太旧了")
        self.assertEqual(self.release(), {"commit": HEAD, "state": "refused", "asked_at": NOW, "finished_at": NOW + 1,
                                          "went_back": None, "tail": "请求太旧了"})
        self.now += 5 * 86400
        self.assertEqual(self.release()["state"], "refused")

    def test_a_status_of_another_request_is_not_this_ones(self) -> None:
        self.asked()
        for nonce in (NONCE, None):
            self.root_says(nonce=nonce, state="failed", previous=PREVIOUS, tail="别人的输出")
            told = self.version()
            self.assertEqual((told["release"]["state"], told["release"]["tail"], told["previous"]), ("asked", "", PREVIOUS))

    def test_expired_after_ten_minutes_and_the_request_is_removed(self) -> None:
        self.asked()
        self.now += release.RELEASE_WAIT_SECONDS - 0.5
        self.assertEqual(self.release()["state"], "asked")
        self.assertTrue((self.dir / "request.json").exists())
        self.now += 0.5
        self.assertEqual(self.release(), {"commit": HEAD, "state": "expired", "asked_at": NOW, "finished_at": None,
                                          "went_back": None, "tail": ""})
        self.assertEqual(os.listdir(self.dir), ["asked.json"])
        self.assertEqual(self.release()["state"], "expired")
        self.assertEqual(release.RELEASE_WAIT_SECONDS, 600)
        self.root_says(nonce=self.file("asked.json")["nonce"], state="running", finished_at=None)
        self.assertEqual(self.release()["state"], "running")

    def test_a_request_root_took_up_is_not_removed_when_time_passes(self) -> None:
        asked = self.asked()
        self.root_says(nonce=asked["nonce"], state="running", finished_at=None)
        self.now += 3 * release.RELEASE_WAIT_SECONDS
        self.assertEqual(self.release()["state"], "running")
        self.assertFalse(self.file("asked.json")["expired"])

    def test_a_running_with_no_run_behind_it_is_failed_and_in_nobodys_way(self) -> None:
        asked = self.asked()
        began = NOW + 2
        self.root_says(nonce=asked["nonce"], state="running", started_at=began, finished_at=None, previous=PREVIOUS,
                       tail="正在装…")
        self.there.asked.clear()
        self.now = began + 59 * 60
        told = self.version()
        self.assertEqual((told["release"]["state"], told["release"]["tail"], told["repo"]), ("running", "正在装…", {"state": "busy"}))
        self.assertEqual(self.ask(PREVIOUS), (409, "IN_PROGRESS"))
        self.now = began + release.RELEASE_RUN_SECONDS - 0.5
        self.assertEqual(self.release()["state"], "running")
        self.assertEqual(self.there.asked, [])
        for late in (release.RELEASE_RUN_SECONDS, 61 * 60, 30 * 86400):
            self.now = began + late
            told = self.version()
            self.assertEqual(told["release"], {"commit": HEAD, "state": "failed", "asked_at": NOW, "finished_at": None,
                                               "went_back": None, "tail": texts.RELEASE_RUN_LOST}, late)
            self.assertEqual((told["repo"], told["previous"]), (self.news, PREVIOUS))
        self.assertEqual(release.RELEASE_RUN_SECONDS, 3600)
        self.assertEqual(self.ask(), (200, {"ok": True}))
        again = self.file("asked.json")
        self.assertNotEqual(again["nonce"], asked["nonce"])
        self.assertEqual((self.file("request.json")["nonce"], self.release()["state"]), (again["nonce"], "asked"))

    def test_a_running_that_names_no_start_or_one_ahead_of_the_clock_is_stale(self) -> None:
        asked = self.asked()
        self.root_took()
        path = self.instance.status_path
        for status in ({"format": 1, "nonce": asked["nonce"], "commit": HEAD, "state": "running"},
                       {"format": 1, "nonce": asked["nonce"], "commit": HEAD, "state": "running", "started_at": None},
                       {"format": 1, "nonce": asked["nonce"], "commit": HEAD, "state": "running", "started_at": NOW + 60.5},
                       {"format": 1, "nonce": asked["nonce"], "commit": HEAD, "state": "running", "started_at": NOW + 86400}):
            path.write_text(json.dumps(status), encoding="utf-8")
            found = self.release()
            self.assertEqual((found["state"], found["tail"], found["went_back"], found["finished_at"]),
                             ("failed", texts.RELEASE_RUN_LOST, None, None), status)
        self.root_says(nonce=asked["nonce"], state="running", started_at=NOW, finished_at=None)
        self.assertEqual(self.release()["state"], "running")
        self.now = NOW - release.CLOCK_BACK_SECONDS
        self.assertEqual(self.release()["state"], "running")
        self.now = NOW - release.CLOCK_BACK_SECONDS - 0.5
        self.assertEqual(self.release()["state"], "failed")
        self.assertEqual(self.ask()[0], 200)
        self.now = NOW + 30 * 86400
        for state in ("done", "failed", "refused"):
            self.root_says(nonce=self.file("asked.json")["nonce"], state=state, started_at=None, tail="root 的话")
            self.assertEqual((self.release()["state"], self.release()["tail"]), (state, "root 的话"))
            self.asked()
        self.now += release.RELEASE_WAIT_SECONDS
        self.root_says(nonce=NONCE, state="running", started_at=None, finished_at=None)
        self.assertEqual(self.release()["state"], "expired")

    def test_a_clock_set_back_a_little_keeps_the_request(self) -> None:
        self.asked()
        self.assertEqual(release.CLOCK_BACK_SECONDS, 60)
        for back in (0.01, 1, 59.9, 60):
            self.now = NOW - back
            self.assertEqual(self.release()["state"], "asked", back)
            self.assertTrue((self.dir / "request.json").exists())
        self.now = NOW - 60.5
        self.assertEqual(self.release()["state"], "expired")
        self.assertFalse((self.dir / "request.json").exists())

    def test_a_clock_set_back_keeps_no_request_waiting(self) -> None:
        self.asked()
        self.now -= 3600
        self.assertEqual(self.release()["state"], "expired")
        self.assertFalse((self.dir / "request.json").exists())

    def test_a_restart_between_asking_and_roots_done(self) -> None:
        asked = self.asked()
        second = self.instance.make_app()
        self.addCleanup(second.stop)
        second.release.clock = lambda: self.now
        port, _ = second.start()
        phone = Phone(port)
        phone.cookie = second.auth.login(1, "Ada", "owner")
        self.assertEqual(self.version(phone)["release"]["state"], "asked")
        self.install(HEAD + "\n")
        self.root_says(nonce=asked["nonce"], state="done", previous=INSTALLED, finished_at=NOW + 80)
        self.now += 2 * release.RELEASE_WAIT_SECONDS
        told = self.version(phone)
        self.assertEqual((told["installed"], told["previous"]), (HEAD, INSTALLED))
        self.assertEqual(told["release"], {"commit": HEAD, "state": "done", "asked_at": NOW, "finished_at": NOW + 80,
                                           "went_back": None, "tail": ""})
        second.auth.codes["246802"] = "ok"
        self.assertEqual(self.ask(INSTALLED, phone, "246802"), (200, {"ok": True}))
        self.assertEqual((self.file("request.json")["commit"], self.version(phone)["release"]["state"]),
                         (INSTALLED, "asked"))

    def test_a_status_file_that_is_not_as_described_is_none(self) -> None:
        asked = self.asked()
        mine = {"nonce": asked["nonce"], "state": "running", "started_at": NOW, "finished_at": None, "previous": PREVIOUS,
                "tail": "不该显示的输出"}
        self.root_says(**mine)
        self.assertEqual((self.version()["previous"], self.release()["state"]), (PREVIOUS, "running"))
        path = self.instance.status_path
        good = path.read_text(encoding="utf-8")

        def none(why: str) -> None:
            told = self.version()
            self.assertEqual((told["previous"], told["release"]["state"], told["release"]["tail"]), (None, "asked", ""), why)

        for name, value in (("format", 2), ("format", "1"), ("format", True), ("format", 1.0), ("format", None),
                            ("nonce", asked["nonce"][:31]), ("nonce", asked["nonce"].upper()), ("nonce", 5),
                            ("nonce", [asked["nonce"]]), ("state", "installing"), ("state", None), ("state", ["failed"]),
                            ("state", 1), ("state", "failed "), ("commit", "main"), ("commit", HEAD.upper()),
                            ("commit", 7), ("previous", "main"), ("previous", PREVIOUS[:39]), ("previous", 3),
                            ("finished_at", "soon"), ("finished_at", -1), ("finished_at", True), ("finished_at", -0.5),
                            ("finished_at", 2 ** 60), ("finished_at", float("nan")), ("finished_at", float("inf")),
                            ("finished_at", [NOW]), ("started_at", "then"), ("started_at", -1), ("started_at", True),
                            ("started_at", float("nan")), ("started_at", {"at": NOW}),
                            ("went_back", "yes"), ("went_back", 1), ("went_back", 0), ("tail", 5), ("tail", ["x"]),
                            ("run", -1), ("run", True), ("run", 1.0), ("run", "3"), ("run", None), ("run", 2 ** 70 * -1)):
            self.root_says(**{**mine, name: value})
            none(f"{name}={value!r}")
        for raw in (b"", b"not json", b"[]", b'"done"', b"null", b"7", good.encode()[:-1], b"\xff\xfe" + good.encode(),
                    b"[" * 30000, b'{"format": 1, "nonce": NaN}', good.encode() + b" " * (64 * 1024)):
            path.write_bytes(raw)
            none(repr(raw[:20]))
        path.unlink()
        none("no file")
        path.mkdir()
        none("a directory")
        path.rmdir()
        path.write_bytes(good.encode() + b" " * (64 * 1024 - len(good.encode())))
        self.assertEqual(self.release()["state"], "running")
        self.assertEqual(release.FILE_BYTES, 64 * 1024)

    def test_what_a_status_file_may_leave_out_or_add(self) -> None:
        asked = self.asked()
        self.root_took()
        path = self.instance.status_path
        path.write_text(json.dumps({"format": 1, "nonce": asked["nonce"], "commit": HEAD, "state": "done"}), encoding="utf-8")
        self.assertEqual(self.release(), {"commit": HEAD, "state": "done", "asked_at": NOW, "finished_at": None,
                                          "went_back": None, "tail": ""})
        asked = self.asked()
        self.root_says(nonce=asked["nonce"], state="refused", asked_at="?", started_at=None, later={"x": 1})
        self.assertEqual(self.release()["state"], "refused")
        asked = self.asked()
        self.root_says(nonce=asked["nonce"], state="done", finished_at=NOW + 80.25, tail=None)
        self.assertEqual(self.release(), {"commit": HEAD, "state": "done", "asked_at": NOW, "finished_at": NOW + 80.25,
                                          "went_back": None, "tail": ""})
        asked = self.asked()
        self.root_says(nonce=asked["nonce"], state="failed", tail="头" + "x" * 5000 + "尾")
        tail = self.release()["tail"]
        self.assertEqual((len(tail), tail[-1], "头" in tail), (4000, "尾", False))
        self.assertEqual(self.file("asked.json")["tail"], tail)
        self.assertEqual(release.TAIL_CHARS, 4000)
        asked = self.asked()
        self.root_took()
        for seen in (None, [asked["nonce"]], asked["nonce"], {"x": 1, asked["nonce"].upper(): 1, 7: 2}):
            self.root_says(nonce=None, state="done", seen=seen, previous=PREVIOUS)
            self.assertEqual((self.version()["previous"], self.release()["state"]), (PREVIOUS, "asked"), seen)
        self.root_says(nonce=None, state="done", seen={"x": [], asked["nonce"]: "whenever"}, previous=PREVIOUS)
        self.assertIsNone(self.release())

    def test_an_end_once_seen_stays(self) -> None:
        for end in ({"state": "done", "went_back": None, "tail": "装好了"},
                    {"state": "failed", "went_back": True, "tail": "没装上，回去了"},
                    {"state": "failed", "went_back": False, "tail": "回不去了"},
                    {"state": "failed", "went_back": None, "tail": "同一个版本"},
                    {"state": "refused", "went_back": None, "tail": "请求太旧了"}):
            asked = self.asked()
            finished = self.now + 90.5
            self.root_says(nonce=asked["nonce"], finished_at=finished, **end)
            seen = {"commit": HEAD, "asked_at": int(self.now), "finished_at": finished, **end}
            self.assertEqual(self.release(), seen)
            self.assertEqual(self.file("asked.json"), {**asked, "finished_at": finished, **end, "run": 0})
            with mock.patch.object(Release, "_write", side_effect=AssertionError("rewritten")):
                self.assertEqual(self.release(), seen)
            self.root_says(nonce=asked["nonce"], state="running", started_at=None, finished_at=None)
            self.assertEqual(self.release(), seen, end)
            self.root_says(nonce=None, state="done", started_at=finished, tail="终端里的")
            self.now += 2 * release.RELEASE_WAIT_SECONDS
            self.assertEqual(self.release(), seen, end)
            self.assertEqual(self.ask(code="000000"), (403, "REVERIFY"))

    def test_an_expired_is_kept_and_a_lost_run_is_not(self) -> None:
        asked = self.asked()
        self.now += release.RELEASE_WAIT_SECONDS
        self.assertEqual(self.release()["state"], "expired")
        self.assertEqual(self.file("asked.json"), {**asked, "expired": True, "state": "expired", "finished_at": None,
                                                   "went_back": None, "tail": "", "run": 0})
        self.root_says(nonce=asked["nonce"], state="done", tail="还是装上了")
        self.assertEqual((self.release()["state"], self.release()["tail"]), ("done", "还是装上了"))
        asked = self.asked()
        self.root_says(nonce=asked["nonce"], state="running", started_at=self.now - release.RELEASE_RUN_SECONDS,
                       finished_at=None)
        self.assertEqual((self.release()["state"], self.release()["tail"]), ("failed", texts.RELEASE_RUN_LOST))
        self.assertEqual(self.file("asked.json"), asked)
        self.root_says(nonce=asked["nonce"], state="failed", went_back=True, tail="root 补上的话")
        self.assertEqual((self.release()["state"], self.release()["went_back"]), ("failed", True))

    def test_an_end_that_cannot_be_kept_is_shown_all_the_same(self) -> None:
        asked = self.asked()
        self.root_says(nonce=asked["nonce"], state="done", tail="装好了")
        with mock.patch.object(Release, "_write", side_effect=OSError(28, "No space left on device")), \
                self.assertLogs("zcb_console", "ERROR"):
            self.assertEqual((self.release()["state"], self.release()["tail"]), ("done", "装好了"))
        self.assertEqual(self.file("asked.json"), asked)
        self.assertEqual(self.release()["state"], "done")
        self.assertEqual(self.file("asked.json")["state"], "done")

    def test_an_asked_file_that_is_not_ours_is_as_none(self) -> None:
        asked = self.asked()
        self.root_says(nonce=asked["nonce"], state="running", started_at=None, finished_at=None)
        path = self.dir / "asked.json"
        for name, value in (("nonce", "x"), ("nonce", None), ("commit", "main"), ("commit", None), ("asked_at", "now"),
                            ("asked_at", 1.5), ("asked_at", True), ("asked_at", -1), ("base_run", -1), ("base_run", True),
                            ("base_run", 1.0), ("base_run", None), ("expired", 1), ("expired", None)):
            path.write_text(json.dumps({**asked, name: value}), encoding="ascii")
            self.assertIsNone(self.release(), f"{name}={value!r}")
        for raw in (b"", b"[]", b"{", b"x" * (64 * 1024 + 1)):
            path.write_bytes(raw)
            self.assertIsNone(self.release(), raw[:10])
        end = {"state": "done", "finished_at": NOW, "went_back": None, "tail": ""}
        for name, value in (("state", "running"), ("state", "asked"), ("state", None), ("finished_at", "then"),
                            ("finished_at", -1), ("went_back", 1), ("tail", None), ("tail", 5), ("run", -1), ("run", False),
                            ("run", "2")):
            path.write_text(json.dumps({**asked, **end, name: value}), encoding="ascii")
            self.assertIsNone(self.release(), f"{name}={value!r}")
        path.write_text(json.dumps(asked), encoding="ascii")
        self.assertEqual((self.release()["state"], self.release()["tail"]), ("failed", texts.RELEASE_RUN_LOST))
        old = {key: asked[key] for key in ("nonce", "commit", "asked_at", "person")}
        path.write_text(json.dumps(old), encoding="ascii")
        self.assertEqual(self.release()["state"], "failed")
        path.write_text(json.dumps({**old, **end}), encoding="ascii")
        self.root_says(nonce=None, state="done")
        self.assertEqual(self.release()["state"], "done")
        self.root_says(nonce=None, state="done", run=1)
        self.assertIsNone(self.release())


    def test_a_run_from_a_terminal_that_is_at_work_is_shown_and_blocks(self) -> None:
        self.app.release.offer(HEAD)
        for commit, shown in ((PREVIOUS, PREVIOUS), (None, None), ("0" * 40, "0" * 40)):
            self.root_says(nonce=None, commit=commit, state="running", started_at=NOW - 5, finished_at=None,
                           tail="终端里的")
            self.there.asked.clear()
            told = self.version()
            self.assertEqual(told["release"], {"commit": shown, "state": "running", "asked_at": None,
                                               "finished_at": None, "went_back": None, "tail": ""}, commit)
            self.assertEqual((told["repo"], self.there.asked), ({"state": "busy"}, []))
            self.assertEqual(self.ask(code="000000"), (409, "IN_PROGRESS"))
        self.root_says(nonce=NONCE, state="running", started_at=NOW - 5, finished_at=None)
        self.assertEqual(self.release()["state"], "running")
        for started_at in (None, NOW - release.RELEASE_RUN_SECONDS, NOW + 3600):
            self.root_says(nonce=None, state="running", started_at=started_at, finished_at=None)
            self.assertIsNone(self.release(), started_at)
        self.assertEqual(self.ask(), (200, {"ok": True}))
        asked = self.file("asked.json")
        self.root_says(nonce=asked["nonce"], state="done", tail="装好了")
        self.assertEqual(self.release()["state"], "done")
        self.root_says(nonce=None, state="running", started_at=NOW, finished_at=None)
        self.assertEqual((self.release()["state"], self.release()["asked_at"]), ("running", None))
        self.assertEqual(self.ask(code="000000"), (409, "IN_PROGRESS"))


class RuleTests(Base):

    BOT = True
    OURS = "6f" * 16
    BASE = 5
    OLD_END = {"state": "failed", "finished_at": NOW + 70, "went_back": True, "tail": "旧的结局"}

    COLUMNS = (None, ("mine", "running", True), ("mine", "running", False), ("mine", "done", None),
               ("mine", "failed", None), ("mine", "refused", None), ("nonce", "done", None),
               ("other", "running", True), ("other", "running", False), ("other", "done", None),
               ("other", "failed", None), ("other", "refused", None))
    ROWS = {
        "no request":                  (None, False, 30, False, False),
        "file, in the window":         ("asked", True, 30, False, False),
        "file, out of the window":     ("asked", True, 600, False, False),
        "gone, seen, in the window":   ("asked", False, 30, True, False),
        "gone, seen, out":             ("asked", False, 700, True, False),
        "gone, not seen, in":          ("asked", False, 30, False, False),
        "gone, removed by the service": ("asked", False, 30, False, True),
        "gone, not seen, out":         ("asked", False, 700, False, False),
        "an end recorded":             ("end", False, 30, False, False),
        "an expired recorded":         ("expired", False, 30, False, True),
    }
    CELLS = {
        "no request": ("N O N N N N N O N N N N",) * 4,
        "file, in the window": ("A A A A A A A A A A A A",) * 4,
        "file, out of the window": ("E R L D F X E O E E E E",) * 4,
        "gone, seen, in the window": ("A R L D F X N O N N N N",) * 2 + ("D R L D F X D O D D D D",) * 2,
        "gone, seen, out": ("E R L D F X N O N N N N",) * 2 + ("D R L D F X D O D D D D",) * 2,
        "gone, not seen, in": ("A R L D F X A O A A A A",) * 2 + ("D R L D F X D O D D D D",) * 2,
        "gone, removed by the service": ("E R L D F X E O E E E E",) * 4,
        "gone, not seen, out": ("E R L D F X E O E E E E",) * 2 + ("D R L D F X D O D D D D",) * 2,
        "an end recorded": ("K R K D F X K O K K K K", "K R K D F X N O N N N N") * 2,
        "an expired recorded": ("P R P D F X P O P P P P", "P R P D F X N O N N N N") * 2,
    }
    STATES = {"A": "asked", "R": "running", "O": "running", "L": "failed", "D": "done", "F": "failed",
              "X": "refused", "E": "expired", "K": "failed", "P": "expired"}
    RECORDED = {"an end recorded": ("failed", BASE), "an expired recorded": ("expired", BASE)}

    def put(self, name: str, column: Any, above: bool, installed: bool) -> None:
        kind, lying, since, seen, expired = self.ROWS[name]
        for left in ("asked.json", "request.json"):
            (self.dir / left).unlink(missing_ok=True)
        self.instance.status_path.unlink(missing_ok=True)
        self.dir.mkdir(mode=0o700, exist_ok=True)
        self.now = NOW + since
        self.install(HEAD if installed else INSTALLED)
        if kind is not None:
            asked = {"nonce": self.OURS, "commit": HEAD, "asked_at": NOW, "person": 1, "base_run": self.BASE,
                     "expired": expired}
            if kind == "end":
                asked.update(self.OLD_END, run=self.BASE)
            elif kind == "expired":
                asked.update(state="expired", finished_at=None, went_back=None, tail="", run=self.BASE)
            (self.dir / "asked.json").write_text(json.dumps(asked), encoding="ascii")
        if lying:
            (self.dir / "request.json").write_text(json.dumps({"format": 1, "commit": HEAD, "nonce": self.OURS,
                                                               "asked_at": NOW, "person": 1}), encoding="ascii")
        if column is not None:
            whose, state, live = column
            started = self.now - 10 if live is not False else self.now - release.RELEASE_RUN_SECONDS
            status = {"format": 1, "nonce": NONCE if whose == "other" else self.OURS, "state": state,
                      "commit": PREVIOUS if whose == "nonce" else "0" * 40 if state == "refused" else HEAD,
                      "previous": INSTALLED, "started_at": started,
                      "finished_at": None if state == "running" else self.now - 5, "went_back": None,
                      "tail": f"root: {state}", "run": self.BASE + above,
                      "seen": {self.OURS: NOW + 1} if seen else {NONCE: NOW + 1}}
            self.instance.status_path.write_text(json.dumps(status), encoding="utf-8")

    def test_the_table(self) -> None:
        self.assertEqual(set(self.CELLS), set(self.ROWS))
        checked = 0
        for name, lines in self.CELLS.items():
            for (installed, above), line in zip(((False, 0), (False, 1), (True, 0), (True, 1)), lines, strict=True):
                for column, token in zip(self.COLUMNS, line.split(), strict=True):
                    where = f"{name} / {column} / run {'above' if above else 'equal'} / " \
                            f"{'installed' if installed else 'not installed'}"
                    self.put(name, column, above, installed)
                    root_run = self.BASE + above if column is not None else 0
                    told = self.release_now()
                    if token == "N":
                        self.assertIsNone(told, where)
                    else:
                        self.assertIsNotNone(told, where)
                        self.assertEqual(told["state"], self.STATES[token], where)
                        self.assertEqual(told["commit"], HEAD, where)
                        self.assertEqual(told["asked_at"], None if token == "O" else NOW, where)
                        lost = texts.RELEASE_RUN_LOST_INSTALLED if installed else texts.RELEASE_RUN_LOST
                        tail = {"A": "", "E": "", "P": "", "O": "", "L": lost, "K": self.OLD_END["tail"],
                                "D": "" if column is None or column[0] != "mine" else "root: done"}
                        self.assertEqual(told["tail"], tail.get(token, f"root: {told['state']}"), where)
                    self.assertEqual((self.dir / "request.json").exists(), token == "A" and self.ROWS[name][1], where)
                    kept = self.file("asked.json")
                    if token == "N" and self.ROWS[name][0] == "asked":
                        self.assertIsNone(kept, where)
                    if token in "DFXE":
                        self.assertEqual((kept["state"], kept["run"]), (self.STATES[token], root_run), where)
                    elif kept is not None:
                        self.assertEqual((kept.get("state"), kept.get("run")), self.RECORDED.get(name, (None, None)), where)
                    if kept is not None:
                        self.assertEqual(kept["expired"], self.ROWS[name][4] or name == "file, out of the window", where)
                    self.app.release.offer(NEVER)
                    taken = self.ask(NEVER, code=self.good_code())
                    self.assertEqual(taken, (409, "IN_PROGRESS") if token in "ARO" else (200, {"ok": True}), where)
                    if taken[0] == 200:
                        self.assertEqual(self.file("asked.json")["base_run"], root_run, where)
                    checked += 1
        self.assertEqual(checked, len(self.ROWS) * len(self.COLUMNS) * 4)

    def release_now(self) -> dict[str, Any] | None:
        return self.version()["release"]


    def status(self, **fields: Any) -> None:
        status = {"format": 1, "nonce": None, "commit": HEAD, "state": "running", "previous": INSTALLED,
                  "started_at": int(self.now), "finished_at": None, "went_back": None, "tail": "", "run": 0, "seen": {}}
        status.update(fields)
        self.instance.status_path.write_text(json.dumps(status), encoding="utf-8")

    def test_s1_a_terminal_installs_the_requested_version_while_the_request_waits(self) -> None:
        self.status(state="done", run=3, started_at=NOW - 900)
        asked = self.asked()
        self.assertEqual(asked["base_run"], 3)
        self.status(state="running", run=4)
        self.assertEqual(self.release_now()["state"], "asked")
        self.install(HEAD)
        self.now += 20
        self.assertEqual(self.release_now()["state"], "asked")
        self.app.release.offer(PREVIOUS)
        self.assertEqual(self.ask(PREVIOUS), (409, "IN_PROGRESS"))
        self.status(state="done", run=4, finished_at=int(self.now))
        self.assertEqual(self.release_now()["state"], "asked")
        self.assertTrue((self.dir / "request.json").exists())
        self.root_took()
        self.assertEqual(self.release_now()["state"], "done")
        self.assertEqual(self.file("asked.json")["run"], 4)
        self.status(nonce=asked["nonce"], state="running", run=5, seen={asked["nonce"]: int(self.now)})
        self.assertEqual(self.release_now()["state"], "running")
        self.assertEqual(self.ask(PREVIOUS), (409, "IN_PROGRESS"))
        self.status(nonce=asked["nonce"], state="failed", went_back=True, run=5, tail="第 7 步没有做成",
                    finished_at=int(self.now) + 60, seen={asked["nonce"]: int(self.now)})
        self.install(INSTALLED)
        told = self.release_now()
        self.assertEqual((told["state"], told["went_back"], told["tail"]), ("failed", True, "第 7 步没有做成"))
        kept = self.file("asked.json")
        self.assertEqual((kept["state"], kept["went_back"], kept["run"]), ("failed", True, 5))

    def test_s1_a_request_root_never_takes_while_the_terminal_installs_its_version(self) -> None:
        asked = self.asked()
        self.status(state="running", run=1)
        self.install(HEAD)
        self.status(state="done", run=1, finished_at=int(self.now) + 30)
        self.now += 300
        self.assertEqual(self.release_now()["state"], "asked")
        self.app.release.offer(PREVIOUS)
        self.assertEqual(self.ask(PREVIOUS), (409, "IN_PROGRESS"))
        self.now = NOW + release.RELEASE_WAIT_SECONDS
        told = self.release_now()
        self.assertEqual((told["state"], told["asked_at"]), ("expired", NOW))
        self.assertFalse((self.dir / "request.json").exists())
        kept = self.file("asked.json")
        self.assertEqual((kept["expired"], kept["state"], kept["run"], kept["nonce"]), (True, "expired", 1, asked["nonce"]))
        self.status(state="done", run=2)
        self.assertIsNone(self.release_now())

    def test_an_expired_request_is_an_end_like_the_others(self) -> None:
        self.status(state="done", run=2, started_at=NOW - 900)
        self.asked()
        self.now = NOW + release.RELEASE_WAIT_SECONDS
        self.assertEqual(self.release_now()["state"], "expired")
        kept = self.file("asked.json")
        self.assertEqual((kept["expired"], kept["state"], kept["run"]), (True, "expired", 2))
        self.status(state="running", run=3)
        self.install(HEAD)
        self.assertEqual(self.release_now()["state"], "running")
        self.status(state="done", run=3, finished_at=int(self.now) + 60)
        self.assertIsNone(self.release_now())
        self.assertEqual(self.file("asked.json")["state"], "expired")
        self.install(INSTALLED)
        self.assertIsNone(self.release_now())

    def test_a_request_root_has_seen_stays_nothing_when_root_forgets_its_nonce(self) -> None:
        asked = self.asked()
        self.root_took()
        self.status(nonce=asked["nonce"], state="running", run=1, seen={asked["nonce"]: NOW})
        self.status(commit=PREVIOUS, state="done", run=2, finished_at=NOW + 60, seen={asked["nonce"]: NOW})
        self.now = NOW + 120
        self.assertIsNone(self.release_now())
        self.assertIsNone(self.file("asked.json"))
        self.now = NOW + 2 * release.RELEASE_WAIT_SECONDS
        self.status(commit=PREVIOUS, state="done", run=2, finished_at=NOW + 60, seen={})
        self.assertIsNone(self.release_now())
        self.app.release.offer(HEAD)
        self.assertEqual(self.ask(), (200, {"ok": True}))

    def test_a_request_that_cannot_be_forgotten_is_nothing_this_time(self) -> None:
        asked = self.asked()
        self.root_took()
        self.status(commit=PREVIOUS, state="done", run=1, seen={asked["nonce"]: NOW})
        with mock.patch.object(release.os, "unlink", side_effect=PermissionError("made up")), \
                self.assertLogs("zcb_console", "ERROR"):
            self.assertIsNone(self.release_now())
        self.assertEqual(self.file("asked.json"), asked)

    def test_a_file_root_takes_in_the_moment_it_is_removed_is_not_expired(self) -> None:
        self.asked()
        self.now = NOW + release.RELEASE_WAIT_SECONDS
        self.install(HEAD)
        real = os.unlink

        def taken(path: Any, *args: Any, **kwargs: Any) -> None:
            real(path, *args, **kwargs)
            raise FileNotFoundError(path)

        with mock.patch.object(release.os, "unlink", taken):
            told = self.release_now()
        self.assertEqual(told["state"], "done")
        kept = self.file("asked.json")
        self.assertEqual((kept["expired"], kept["state"]), (False, "done"))

    def test_s2_a_request_expires_while_another_run_is_at_work(self) -> None:
        self.now = NOW - 5
        self.offered()
        self.now = NOW
        self.assertEqual(self.ask(), (200, {"ok": True}))
        self.status(commit=NEVER, state="running", run=1, started_at=NOW)
        self.now = NOW + release.RELEASE_WAIT_SECONDS - 1
        self.assertEqual(self.release_now()["state"], "asked")
        self.now = NOW + release.RELEASE_WAIT_SECONDS + 1
        told = self.version()
        self.assertEqual((told["release"]["state"], told["release"]["commit"], told["release"]["asked_at"]),
                         ("running", NEVER, None))
        self.assertEqual(told["repo"], {"state": "busy"})
        self.assertFalse((self.dir / "request.json").exists())
        self.assertTrue(self.file("asked.json")["expired"])
        self.assertEqual(self.ask(HEAD, code="000000"), (409, "IN_PROGRESS"))
        self.status(commit=NEVER, state="done", run=1, started_at=NOW, finished_at=NOW + 900)
        self.assertEqual(self.release_now()["state"], "expired")
        self.assertEqual(self.ask(), (200, {"ok": True}))


if __name__ == "__main__":
    unittest.main()
