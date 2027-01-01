
from __future__ import annotations

import itertools
import json
import os
import secrets
import sqlite3
import stat
import threading
from typing import Any
from unittest import mock

from zcb_auth import Auth, auth as auth_module, texts, totp
from zcb_auth.auth import ADDRESS_FAILS, ADDRESS_WINDOW
from zcb_auth import store as store_module
from zcb_auth.store import (
    AUDIT_KEEP_ROWS, AUDIT_KEEP_SECONDS, AUDIT_PRUNE_EVERY, DEAD_LINK_KEPT, DEVICE_FAILS, FRESH_SECONDS, LINK_FAILS,
    LINK_SECONDS, PERSON_FAILS, PERSON_LOCK_SECONDS, RENEW_EVERY, SCHEMA, SCHEMA_VERSION, SESSION_CODE_SECONDS,
    SESSION_SECONDS, Store, sha256_hex,
)

from .test_auth import ORIGIN, PEER, AuthCase, Browser

DENIED = (403, {"error": texts.DENIED, "code": "DENIED"})
BAD_CODE = (403, {"error": texts.BAD_CODE, "code": "BAD_CODE"})
REVERIFY = (403, {"error": texts.REVERIFY, "code": "REVERIFY"})


class Case(AuthCase):
    def setUp(self) -> None:
        super().setUp()
        self.add_user()
        self._peers = itertools.count(1)

    def attempt(self, token: Any, code: Any, *, peer: str | None = None, **more: Any) -> tuple[int, dict[str, Any]]:
        peer = peer or f"203.0.113.{next(self._peers)}"
        return Browser(self.auth, peer=peer).post("/auth/enroll", {"token": token, "code": code, **more})

    def person(self, name: str = "ada") -> dict[str, Any]:
        return self.rows("SELECT fails, locked_until, locked, totp_step FROM users WHERE name = ?", name)[0]

    def count(self, table: str) -> int:
        return self.rows(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"]

    def refusals(self) -> list[str]:
        return [row["detail"] for row in self.rows("SELECT detail FROM audit WHERE action = 'enroll-refused' ORDER BY id")]


class LeakedLink(Case):
    def test_useless_without_the_code_and_dead_after_five_wrong_ones(self) -> None:
        token = self.link()
        for _ in range(LINK_FAILS):
            self.assertEqual(self.attempt(token, self.wrong_code()), DENIED)
        self.assertEqual(self.attempt(token, self.code()), DENIED)
        self.assertEqual(self.count("devices"), 0)
        self.assertEqual(self.refusals(), ["wrong-code"] * 4 + ["wrong-code; link dead", "link-dead"])
        self.assertEqual(self.person()["fails"], LINK_FAILS)
        self.assertEqual(self.person()["locked_until"], 0)
        self.assertEqual(self.attempt(self.link(), self.code())[0], 200)

    def test_good_for_ten_minutes(self) -> None:
        in_time = self.link()
        self.clock.tick(LINK_SECONDS - 1)
        self.assertEqual(self.attempt(in_time, self.code())[0], 200)
        late = self.link()
        self.clock.tick(LINK_SECONDS)
        self.assertEqual(self.attempt(late, self.code()), DENIED)
        self.assertEqual(self.refusals(), ["link-expired"])
        self.assertEqual(self.count("devices"), 1)

    def test_good_for_one_enrolment(self) -> None:
        token = self.link()
        self.assertEqual(self.attempt(token, self.code())[0], 200)
        self.clock.tick(30)
        self.assertEqual(self.attempt(token, self.code()), DENIED)
        self.assertEqual(self.refusals(), ["link-used"])
        self.assertEqual(self.count("devices"), 1)

    def test_a_link_past_its_time_is_kept_for_a_day_and_then_forgotten(self) -> None:
        token = self.link()
        self.clock.tick(LINK_SECONDS + DEAD_LINK_KEPT - 1)
        self.auth.sweep()
        self.assertEqual(self.attempt(token, self.code()), DENIED)
        self.assertEqual(self.refusals(), ["link-expired"])
        self.clock.tick(1)
        self.auth.sweep()
        self.assertEqual(self.count("links"), 0)
        self.assertEqual(self.attempt(token, self.code()), DENIED)
        self.assertEqual(self.refusals(), ["link-expired"])

    def test_a_link_that_is_over_writes_one_row_however_often_it_is_tried(self) -> None:
        used, dead, late = self.link(), None, None
        self.assertEqual(self.attempt(used, self.code())[0], 200)
        self.clock.tick(30)
        dead = self.link()
        for _ in range(LINK_FAILS):
            self.assertEqual(self.attempt(dead, self.wrong_code()), DENIED)
        late = self.link()
        self.clock.tick(LINK_SECONDS)
        before = self.count("audit")
        with self.assertLogs("zcb_auth", "WARNING") as logs:
            for number in range(200):
                peer = f"2001:db8:{number:x}::1"
                for token in (used, dead, late):
                    self.assertEqual(self.attempt(token, self.code(), peer=peer), DENIED)
        self.assertEqual(self.refusals()[-3:], ["link-used", "link-dead", "link-expired"])
        self.assertEqual(self.count("audit"), before + 3)
        self.assertEqual(len(logs.records), 600)
        self.assertEqual(logs.records[-1].getMessage(),
                         "an enrolment was refused (ada: link-expired), from 2001:db8:c7::1")

    def test_requests_racing_with_one_link_make_one_session(self) -> None:
        for _ in range(4):
            token, code = self.link(), self.code()
            self.assertEqual(sorted(self.race([(token, code)] * 8)), [200] + [403] * 7)
            self.clock.tick(30)
        self.assertEqual(self.count("devices"), 4)

    def test_racing_with_three_codes_that_are_all_good(self) -> None:
        token = self.link()
        codes = [self.code(steps=steps) for steps in (-1, 0, 1)]
        self.assertEqual(sorted(self.race([(token, code) for code in codes])), [200, 403, 403])
        self.assertEqual(self.count("devices"), 1)

    def race(self, attempts: list[tuple[str, str]]) -> list[int]:
        start = threading.Barrier(len(attempts))
        results: list[int] = []

        def one(number: int, token: str, code: str) -> None:
            browser = Browser(self.auth, peer=f"203.0.113.{100 + number}")
            start.wait()
            results.append(browser.post("/auth/enroll", {"token": token, "code": code})[0])

        threads = [threading.Thread(target=one, args=(number, *attempt)) for number, attempt in enumerate(attempts)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(len(results), len(attempts), "a request did not come back")
        return results

    def test_a_link_is_for_its_own_person(self) -> None:
        self.add_user("bob", "member")
        self.assertEqual(self.attempt(self.link("bob"), self.code("ada")), DENIED)
        self.assertEqual(self.person("ada")["fails"], 0)
        self.assertEqual(self.person("bob")["fails"], 1)


class LeakedCode(Case):
    def test_useless_without_a_link_or_a_session(self) -> None:
        before = self.rows("SELECT * FROM audit")
        self.assertEqual(self.attempt(secrets.token_urlsafe(32), self.code()), DENIED)
        stranger = Browser(self.auth)
        self.assertEqual(stranger.post("/auth/verify", {"code": self.code()})[1]["code"], "LOGIN")
        self.assertEqual(self.count("devices"), 0)
        self.assertEqual(self.rows("SELECT * FROM audit"), before)
        self.assertEqual(self.person()["totp_step"], 0)
        self.assertEqual(self.attempt(self.link(), self.code())[0], 200)

    def test_good_once(self) -> None:
        browser = Browser(self.auth)
        code = self.code()
        self.assertEqual(browser.post("/auth/enroll", {"token": self.link(), "code": code})[0], 200)
        self.assertEqual(browser.post("/auth/verify", {"code": code}), BAD_CODE)
        self.assertEqual(self.attempt(self.link(), code), DENIED)
        self.clock.tick(30)
        earlier, later = self.code(), self.code(steps=1)
        self.assertEqual(browser.post("/auth/verify", {"code": later})[0], 200)
        self.assertEqual(browser.post("/auth/verify", {"code": later}), BAD_CODE)
        self.assertEqual(browser.post("/auth/verify", {"code": earlier}), BAD_CODE)
        self.assertEqual(self.attempt(self.link(), earlier), DENIED)


class Refusals(Case):

    def scenarios(self) -> list[tuple[str, Any, Any]]:
        found: list[tuple[str, Any, Any]] = []

        def person(name: str) -> str:
            self.add_user(name, "member")
            return name

        name = person("unknown")
        found.append(("a link nobody made", secrets.token_urlsafe(32), self.code(name)))
        for label, token in (("no token", None), ("an empty token", ""), ("a short token", "abc"), ("a number", 5),
                             ("a list", ["x"]), ("a token too long", "A" * 44), ("lone surrogates", "\ud800" * 43),
                             ("not ASCII", "é" * 43), ("a token with a line break", "A" * 42 + "\n")):
            found.append((label, token, self.code(name)))
        name = person("wrong")
        found.append(("a wrong code", self.link(name), self.wrong_code(name)))
        for label, code in (("no code", None), ("a code as a number", int(self.code(name))), ("a short code", "12345"),
                            ("a code with a space", self.code(name) + " "), ("a list as code", [self.code(name)])):
            found.append((label, self.link(name), code))
        name = person("replayed")
        code = self.code(name)
        self.assertEqual(self.attempt(self.link(name), code)[0], 200)
        found.append(("a code that was used", self.link(name), code))
        name = person("expired")
        token = self.link(name)
        self.clock.tick(LINK_SECONDS)
        found.append(("a link past its time", token, self.code(name)))
        name = person("used")
        token = self.link(name)
        self.assertEqual(self.attempt(token, self.code(name))[0], 200)
        found.append(("a link that was used", token, self.code(name, steps=1)))
        name = person("dead")
        token = self.link(name)
        for _ in range(LINK_FAILS):
            self.attempt(token, self.wrong_code(name))
        found.append(("a dead link", token, self.code(name)))
        name = person("paused")
        for _ in range(PERSON_FAILS // LINK_FAILS):
            token = self.link(name)
            for _ in range(LINK_FAILS):
                self.attempt(token, self.wrong_code(name))
        self.assertGreater(self.person(name)["locked_until"], self.clock())
        found.append(("a person whose codes are paused", self.link(name), self.code(name)))
        name = person("shut")
        token = self.link(name)
        self.auth.store.db.execute("UPDATE users SET locked = 1 WHERE name = ?", (name,))
        found.append(("a person who is shut out", token, self.code(name)))
        return found

    def test_the_same_answer(self) -> None:
        answers = {}
        for label, token, code in self.scenarios():
            browser = Browser(self.auth, peer=f"203.0.113.{next(self._peers)}")
            raw = json.dumps({"token": token, "code": code, "device_name": label}).encode("utf-8")
            status, data = browser.post("/auth/enroll", raw=raw)
            self.assertIsNone(browser.cookie, label)
            answers[label] = (browser.last.status, browser.last.headers, browser.last.body)
        self.assertGreater(len(answers), 20)
        first = answers["a link nobody made"]
        self.assertEqual((first[0], json.loads(first[2])), DENIED)
        for label, answer in answers.items():
            self.assertEqual(answer, first, label)

    def test_after_the_same_time(self) -> None:
        reads = itertools.count()
        self.auth._monotonic = lambda: next(reads) * 0.010
        scenarios = self.scenarios()
        self.slept.clear()
        for label, token, code in scenarios:
            self.assertEqual(self.attempt(token, code), DENIED, label)
        self.assertEqual(len(self.slept), len(scenarios))
        for slept in self.slept:
            self.assertAlmostEqual(slept, Auth.REFUSE_SECONDS - 0.010)
        self.slept.clear()
        self.assertEqual(self.attempt(self.link(), self.code())[0], 200)
        self.auth._monotonic = lambda: next(reads) * 1.0
        self.assertEqual(self.attempt(self.link(), self.wrong_code()), DENIED)
        self.assertEqual(self.slept, [])
        self.assertEqual(Auth.REFUSE_SECONDS, 0.25)

    def test_a_code_is_checked_even_when_the_link_is_nobody_s(self) -> None:
        with mock.patch.object(totp, "verify", wraps=totp.verify) as verify:
            self.attempt(secrets.token_urlsafe(32), self.code())
            self.attempt(None, None)
            self.attempt(self.link(), self.wrong_code())
        secrets_checked = [call.args[0] for call in verify.call_args_list]
        self.assertEqual(secrets_checked, [self.auth._spare_secret, self.auth._spare_secret, self.secrets["ada"]])
        self.assertRegex(self.auth._spare_secret, r"\A[A-Z2-7]{32}\Z")
        self.assertNotIn(self.auth._spare_secret, self.secrets.values())


class Strangers(Case):
    def everything(self) -> list[Any]:
        return [self.rows(f"SELECT * FROM {table} ORDER BY 1") for table in ("meta", "users", "devices", "links", "audit")]

    def test_a_stranger_changes_nothing_in_the_file_and_locks_nobody(self) -> None:
        browser = self.enrolled()
        pending = self.link()
        before = self.everything()
        junk_cookie = "__Host-zcba=" + secrets.token_urlsafe(32)
        with self.assertLogs("zcb_auth", "INFO"):
            for number in range(300):
                stranger = Browser(self.auth, peer=f"203.0.{number // 200}.{number % 200}", agent="x" * 500)
                stranger.cookie = junk_cookie if number % 2 else None
                self.assertEqual(stranger.post("/auth/enroll", {"token": secrets.token_urlsafe(32), "code": self.code(),
                                                               "device_name": "y" * 500}), DENIED)
                for path in ("/auth/verify", "/auth/link", "/auth/revoke", "/auth/logout-all"):
                    status, data = stranger.post(path, {"code": self.code(), "device_id": 1})
                    self.assertEqual((status, data["code"]), (401, "LOGIN"))
                self.assertEqual(stranger.post("/auth/logout")[0], 200)
                self.assertEqual(stranger.get("/auth/state").status, 401)
        self.assertEqual(self.everything(), before)
        self.assertEqual((self.person()["fails"], self.person()["locked_until"], self.person()["locked"]), (0, 0, 0))
        self.assertEqual(browser.post("/auth/verify", {"code": self.code()})[0], 200)
        self.clock.tick(30)
        self.assertEqual(self.attempt(pending, self.code(), peer="192.0.2.1")[0], 200)


class Locks(Case):
    def test_ten_wrong_codes_in_a_row_pause_the_person_s_codes_for_a_quarter_of_an_hour(self) -> None:
        browser = self.enrolled()
        for _ in range(PERSON_FAILS // LINK_FAILS):
            token = self.link()
            for _ in range(LINK_FAILS):
                self.assertEqual(self.attempt(token, self.wrong_code()), DENIED)
        self.assertEqual((self.person()["fails"], self.person()["locked_until"]), (0, self.clock() + PERSON_LOCK_SECONDS))
        self.assertEqual(self.rows("SELECT user_name, detail FROM audit WHERE action = 'locked'"),
                         [{"user_name": "ada", "detail": "10 wrong codes in a row; no code taken for 900 s"}])
        paused = (429, {"error": texts.LOCKED, "code": "TOO_MANY"})
        self.assertEqual(self.attempt(self.link(), self.code()), DENIED)
        self.assertEqual(browser.post("/auth/verify", {"code": self.code()}), paused)
        self.assertEqual(browser.post("/auth/verify", {"code": self.wrong_code()}), paused)
        self.assertEqual(self.refusals()[-1], "person-locked")
        self.assertEqual(self.person()["fails"], 0)
        self.assertEqual(self.rows("SELECT fails FROM devices"), [{"fails": 0}])
        self.assertIsNotNone(browser.identity())
        self.assertEqual(browser.get_json("/auth/state")[0], 200)
        self.clock.tick(PERSON_LOCK_SECONDS - 1)
        self.assertEqual(browser.post("/auth/verify", {"code": self.code()}), paused)
        self.clock.tick(1)
        self.assertEqual(browser.post("/auth/verify", {"code": self.code()})[0], 200)
        self.clock.tick(30)
        self.assertEqual(self.attempt(self.link(), self.code())[0], 200)

    def test_a_right_code_ends_the_run(self) -> None:
        browser = self.enrolled()
        token = self.link()
        for _ in range(LINK_FAILS):
            self.attempt(token, self.wrong_code())
        for _ in range(DEVICE_FAILS - 1):
            self.assertEqual(browser.post("/auth/verify", {"code": self.wrong_code()}), BAD_CODE)
        self.assertEqual(self.person()["fails"], PERSON_FAILS - 1)
        self.assertEqual(browser.post("/auth/verify", {"code": self.code()})[0], 200)
        self.assertEqual(self.person()["fails"], 0)
        self.assertEqual(self.rows("SELECT fails FROM devices"), [{"fails": 0}])
        for _ in range(DEVICE_FAILS - 1):
            self.assertEqual(browser.post("/auth/verify", {"code": self.wrong_code()}), BAD_CODE)
        self.assertEqual(self.person()["locked_until"], 0)
        self.assertIsNotNone(browser.identity())

    def test_five_wrong_codes_in_a_row_end_the_session_they_were_typed_on(self) -> None:
        stolen, own = self.enrolled(device="被偷的"), self.enrolled(device="自己的")
        session, cookie = stolen.identity().session_id, stolen.cookie
        for _ in range(DEVICE_FAILS - 1):
            self.assertEqual(stolen.post("/auth/verify", {"code": self.wrong_code()}), BAD_CODE)
        self.assertEqual(self.ended, [])
        self.assertEqual(stolen.post("/auth/verify", {"code": self.wrong_code()}),
                         (401, {"error": texts.LOGIN, "code": "LOGIN"}))
        self.assertEqual(dict(stolen.last.headers)["Set-Cookie"].split("; ")[0], "__Host-zcba=")
        self.assertEqual(self.ended, [session])
        self.assertIsNone(self.auth.check({"Cookie": cookie}))
        self.assertEqual(self.rows("SELECT action FROM audit ORDER BY id DESC LIMIT 2"),
                         [{"action": "device-out"}, {"action": "code-wrong"}])
        self.assertEqual((self.person()["fails"], self.person()["locked_until"]), (DEVICE_FAILS, 0))
        self.assertLess(DEVICE_FAILS, PERSON_FAILS)
        self.assertEqual(own.post("/auth/verify", {"code": self.code()})[0], 200)

    def test_shut_out_by_the_command_line(self) -> None:
        browser = self.enrolled()
        waiting = self.link()
        self.auth.store.db.execute("UPDATE users SET locked = 1")
        self.assertIsNone(browser.identity())
        self.assertEqual(browser.get_json("/auth/state")[0], 401)
        self.assertEqual(browser.post("/auth/verify", {"code": self.code()})[0], 401)
        self.auth.store.db.execute("UPDATE users SET locked = 0")
        session = browser.identity().session_id
        self.assertEqual(self.auth.store.set_locked("ada", True, self.clock()), [session])
        self.assertEqual(self.count("devices"), 0)
        self.assertEqual(self.attempt(waiting, self.code()), DENIED)
        self.assertFalse(self.auth.store.make_link(1, sha256_hex(secrets.token_urlsafe(32)), self.clock()))
        self.assertEqual(self.auth.store.set_locked("ada", False, self.clock()), [])
        self.assertEqual(self.attempt(self.link(), self.code())[0], 200)
        self.assertIsNone(self.auth.store.set_locked("nobody", True, self.clock()))

    def test_a_new_secret_starts_the_person_over(self) -> None:
        browser = self.enrolled()
        session, waiting, old = browser.identity().session_id, self.link(), self.secrets["ada"]
        self.secrets["ada"] = totp.new_secret()
        self.assertEqual(self.auth.store.reset_totp("ada", self.secrets["ada"], self.clock()), [session])
        self.assertIsNone(browser.identity())
        self.assertEqual(self.attempt(waiting, self.code()), DENIED)
        self.assertEqual(self.attempt(self.link(), totp.code_at(old, self.clock())), DENIED)
        self.assertEqual(self.attempt(self.link(), self.code())[0], 200)


class Journal(Case):

    def warnings(self, logs: Any) -> list[str]:
        self.assertEqual({record.levelname for record in logs.records}, {"WARNING"})
        return [record.getMessage() for record in logs.records]

    def test_a_device_enrolled_is_a_line_and_the_host_is_told_after_the_commit(self) -> None:
        seen: list[tuple[Any, ...]] = []
        self.auth.on_enrolled = lambda user_id, device_id, name: seen.append(
            (user_id, device_id, name, self.rows("SELECT id, name FROM devices")))
        with self.assertLogs("zcb_auth", "WARNING") as logs:
            status, _ = Browser(self.auth, peer="198.51.100.9").post(
                "/auth/enroll", {"token": self.link(), "code": self.code(), "device_name": "陌生的手机"})
        self.assertEqual(status, 200)
        self.assertEqual(self.warnings(logs), ["a device was enrolled for ada: device 1 (陌生的手机), from 198.51.100.9"])
        self.assertEqual(seen, [(1, 1, "陌生的手机", [{"id": 1, "name": "陌生的手机"}])])

    def test_the_host_is_not_told_of_a_refusal_and_its_bug_undoes_nothing(self) -> None:
        told: list[Any] = []

        def broken(*args: Any) -> None:
            told.append(args)
            raise RuntimeError("the host's bug")
        self.auth.on_enrolled = broken
        with self.assertLogs("zcb_auth", "WARNING"):
            self.assertEqual(self.attempt(self.link(), self.wrong_code()), DENIED)
        self.assertEqual(told, [])
        browser = Browser(self.auth)
        with self.assertLogs("zcb_auth", "ERROR") as logs:
            self.assertEqual(browser.post("/auth/enroll", {"token": self.link(), "code": self.code()})[0], 200)
        self.assertEqual(len(told), 1)
        self.assertIn("on_enrolled failed for device 1", logs.output[0])
        self.assertIsNotNone(browser.identity())
        self.auth.on_enrolled = None
        self.clock.tick(30)
        self.assertEqual(Browser(self.auth).post("/auth/enroll", {"token": self.link(), "code": self.code()})[0], 200)

    def test_a_refused_enrolment_is_a_line_that_says_whose_link_and_why(self) -> None:
        token = self.link()
        with self.assertLogs("zcb_auth", "WARNING") as logs:
            self.assertEqual(self.attempt(secrets.token_urlsafe(32), self.code(), peer="203.0.113.5"), DENIED)
            self.assertEqual(self.attempt("not a token", self.code(), peer="203.0.113.5"), DENIED)
            self.assertEqual(self.attempt(token, self.wrong_code(), peer="2001:db8::7"), DENIED)
            self.assertEqual(self.attempt(token, self.code(), peer="203.0.113.6")[0], 200)
            self.assertEqual(self.attempt(token, self.code(steps=1), peer="203.0.113.6"), DENIED)
        self.assertEqual(self.warnings(logs), [
            "an enrolment was refused (no link of ours), from 203.0.113.5",
            "an enrolment was refused (no link of ours), from 203.0.113.5",
            "an enrolment was refused (ada: wrong-code), from 2001:db8::7",
            "a device was enrolled for ada: device 1 (未命名设备), from 203.0.113.6",
            "an enrolment was refused (ada: link-used), from 203.0.113.6"])

    def test_a_persons_codes_paused_and_a_session_ended_by_wrong_codes_are_lines(self) -> None:
        browser = self.enrolled()
        token = self.link()
        with self.assertLogs("zcb_auth", "WARNING") as logs:
            for _ in range(LINK_FAILS):
                self.assertEqual(self.attempt(token, self.wrong_code()), DENIED)
            for _ in range(DEVICE_FAILS - 1):
                self.assertEqual(browser.post("/auth/verify", {"code": self.wrong_code()}), BAD_CODE)
            self.assertEqual(browser.post("/auth/verify", {"code": self.wrong_code()})[0], 401)
        said = self.warnings(logs)
        self.assertEqual(said[:LINK_FAILS], ["an enrolment was refused (ada: wrong-code), from 203.0.113.%d" % n
                                             for n in range(1, LINK_FAILS)]
                         + ["an enrolment was refused (ada: wrong-code; link dead), from 203.0.113.5"])
        self.assertEqual(said[LINK_FAILS:], [
            f"{PERSON_FAILS} wrong codes in a row for ada: no code of theirs is taken for {PERSON_LOCK_SECONDS} s "
            f"(the last from {PEER})",
            f"device 1 of ada was signed out: {DEVICE_FAILS} wrong codes in a row on it (the last from {PEER})"])
        self.assertEqual(len(self.ended), 1)

    def test_the_pause_made_by_a_link_s_wrong_codes_is_a_line_too(self) -> None:
        self.auth.store.db.execute("UPDATE users SET fails = ?", (PERSON_FAILS - 1,))
        with self.assertLogs("zcb_auth", "WARNING") as logs:
            self.assertEqual(self.attempt(self.link(), self.wrong_code(), peer="203.0.113.77"), DENIED)
        self.assertEqual(self.warnings(logs), [
            f"{PERSON_FAILS} wrong codes in a row for ada: no code of theirs is taken for {PERSON_LOCK_SECONDS} s "
            "(the last from 203.0.113.77)",
            "an enrolment was refused (ada: wrong-code), from 203.0.113.77"])
        self.assertGreater(self.person()["locked_until"], self.clock())


class Addresses(Case):
    def test_ten_refusals_and_an_address_is_not_heard_for_ten_minutes(self) -> None:
        enrolled = self.enrolled()
        for _ in range(ADDRESS_FAILS):
            self.assertEqual(self.attempt(secrets.token_urlsafe(32), "000000", peer=PEER), DENIED)
        token, slept = self.link(), len(self.slept)
        too_many = (429, {"error": texts.TOO_MANY, "code": "TOO_MANY"})
        self.assertEqual(self.attempt(token, self.code(), peer=PEER), too_many)
        self.assertEqual(self.rows("SELECT fails, used FROM links ORDER BY id DESC LIMIT 1"), [{"fails": 0, "used": None}])
        self.assertEqual(len(self.slept), slept)
        self.assertIsNotNone(enrolled.identity())
        self.assertEqual(enrolled.post("/auth/verify", {"code": self.code()})[0], 200)
        self.clock.tick(30)
        self.assertEqual(self.attempt(token, self.code(), peer="192.0.2.77")[0], 200)
        self.clock.tick(ADDRESS_WINDOW - 30)
        self.assertEqual(self.attempt(self.link(), self.code(), peer=PEER), too_many)
        self.clock.tick(1)
        self.assertEqual(self.attempt(self.link(), self.code(), peer=PEER)[0], 200)

    def test_ipv6_by_its_64(self) -> None:
        for number in range(ADDRESS_FAILS):
            self.assertEqual(self.attempt("x", "000000", peer=f"2001:db8:1:2::{number + 1:x}"), DENIED)
        self.assertEqual(self.attempt("x", "000000", peer="2001:db8:1:2:ffff:ffff:ffff:ffff")[0], 429)
        self.assertEqual(self.attempt("x", "000000", peer="2001:db8:1:3::1"), DENIED)
        for _ in range(ADDRESS_FAILS):
            self.attempt("x", "000000", peer="::ffff:198.51.100.9")
        self.assertEqual(self.attempt("x", "000000", peer="198.51.100.9")[0], 429)

    def test_the_memory_of_addresses_is_bounded(self) -> None:
        failures = self.auth._addresses.failures
        with mock.patch.object(auth_module, "ADDRESS_KEYS", 5):
            for number in range(40):
                self.attempt("x", "000000", peer=f"203.0.113.{number}")
            self.assertEqual(list(failures), [f"203.0.113.{number}" for number in range(35, 40)])
            self.auth._addresses.blocked("192.0.2.200", self.clock())
            self.assertEqual(len(failures), 5)
        for _ in range(50):
            self.attempt("x", "000000", peer="203.0.113.39")
        self.assertEqual(len(failures["203.0.113.39"]), ADDRESS_FAILS)


class StolenCookie(Case):
    def test_what_makes_new_access_or_removes_another_device_needs_a_fresh_code(self) -> None:
        own, phone = self.enrolled(device="自己的"), self.enrolled(device="手机")
        thief = Browser(self.auth, peer="203.0.113.50")
        thief.cookie = phone.cookie
        self.clock.tick(FRESH_SECONDS)
        self.assertEqual(thief.identity().device_name, "手机")
        self.assertFalse(thief.identity().fresh)
        before = (self.count("links"), self.count("devices"))
        self.assertEqual(thief.post("/auth/link"), REVERIFY)
        self.assertEqual(thief.post("/auth/logout-all"), REVERIFY)
        self.assertEqual(thief.post("/auth/revoke", {"device_id": 1}), REVERIFY)
        self.assertEqual(thief.post("/auth/revoke", {"device_id": 4711}), REVERIFY)
        self.assertEqual((self.count("links"), self.count("devices")), before)
        self.assertEqual(self.ended, [])
        self.assertEqual([d["name"] for d in own.get_json("/auth/state")[1]["devices"]], ["自己的", "手机"])
        session = thief.identity().session_id
        self.assertEqual(own.post("/auth/revoke", {"device_id": 2}), REVERIFY)
        self.assertEqual(own.post("/auth/verify", {"code": self.code()})[0], 200)
        self.assertEqual(own.post("/auth/revoke", {"device_id": 2}), (200, {}))
        self.assertEqual(self.ended, [session])
        self.assertIsNone(thief.identity())
        self.assertEqual(thief.post("/auth/link")[0], 401)


    def test_a_session_ends_ninety_days_after_its_last_code_however_much_it_is_used(self) -> None:
        self.assertEqual((SESSION_SECONDS, SESSION_CODE_SECONDS), (30 * 86400, 90 * 86400))
        self.clock.time = 1_800_000_000.0
        browser = Browser(self.auth)
        self.assertEqual(browser.post("/auth/enroll", {"token": self.link(), "code": self.code()})[0], 200)
        enrolled = self.clock()
        session = browser.identity().session_id
        for day in range(1, 90):
            self.clock.time = enrolled + day * 86400
            self.assertIsNotNone(browser.identity(), day)
        self.clock.time = enrolled + SESSION_CODE_SECONDS - 1
        self.assertIsNotNone(browser.identity())
        self.clock.time = enrolled + SESSION_CODE_SECONDS
        self.assertIsNone(browser.identity())
        self.assertEqual(browser.get_json("/auth/state")[0], 401)
        self.assertEqual(self.ended, [])
        self.auth.sweep()
        self.assertEqual(self.ended, [session])
        self.assertEqual(self.count("devices"), 0)
        last = self.rows("SELECT action, detail FROM audit ORDER BY id DESC LIMIT 1")[0]
        self.assertEqual((last["action"], last["detail"]),
                         ("expired", "1 sessions unused for 30 days, or 90 days after their last code"))
        old = browser.value()
        self.assertEqual(browser.post("/auth/enroll", {"token": self.link(), "code": self.code()})[0], 200)
        self.assertNotEqual(browser.value(), old)
        self.assertIsNotNone(browser.identity())

    def test_the_state_says_when_the_session_ends_and_a_code_moves_it(self) -> None:
        self.clock.time = 1_800_000_000.0
        browser = Browser(self.auth)
        self.assertEqual(browser.post("/auth/enroll", {"token": self.link(), "code": self.code()})[0], 200)
        enrolled = self.clock()
        self.assertEqual(browser.get_json("/auth/state")[1]["session_ends"], enrolled + SESSION_CODE_SECONDS)
        for day in range(1, 60):
            self.clock.time = enrolled + day * 86400
            self.assertEqual(browser.get_json("/auth/state")[1]["session_ends"], enrolled + SESSION_CODE_SECONDS, day)
        self.clock.time = given = enrolled + 60 * 86400
        self.assertEqual(browser.post("/auth/verify", {"code": self.code()})[0], 200)
        ends = browser.get_json("/auth/state")[1]["session_ends"]
        self.assertEqual(ends, given + SESSION_CODE_SECONDS)
        for day in range(61, 150):
            self.clock.time = enrolled + day * 86400
            self.assertEqual(browser.get_json("/auth/state")[0], 200, day)
        self.clock.time = ends - 1
        self.assertEqual(browser.get_json("/auth/state")[1]["session_ends"], ends)
        self.clock.time = ends
        self.assertEqual(browser.get_json("/auth/state")[0], 401)

    def test_a_code_starts_the_ninety_days_again_and_the_thirty_still_slide(self) -> None:
        self.clock.time = 1_800_000_000.0
        browser = Browser(self.auth)
        self.assertEqual(browser.post("/auth/enroll", {"token": self.link(), "code": self.code()})[0], 200)
        enrolled = self.clock()
        for day in range(1, 90):
            self.clock.time = enrolled + day * 86400
            self.assertIsNotNone(browser.identity(), day)
        self.assertEqual(self.rows("SELECT expires FROM devices"), [{"expires": enrolled + SESSION_CODE_SECONDS}])
        self.clock.time = given = enrolled + 89 * 86400 + 43200
        self.assertEqual(browser.post("/auth/verify", {"code": self.code()})[0], 200)
        self.clock.time = enrolled + SESSION_CODE_SECONDS + 3600
        self.assertIsNotNone(browser.identity())
        for day in range(1, 90):
            self.clock.time = given + day * 86400
            self.assertIsNotNone(browser.identity(), day)
        self.clock.time = given + SESSION_CODE_SECONDS
        self.assertIsNone(browser.identity())
        other = self.enrolled(device="另一台")
        self.clock.tick(RENEW_EVERY)
        self.assertIsNotNone(other.identity())
        self.clock.tick(SESSION_SECONDS)
        self.assertIsNone(other.identity())


class PlantedCookie(Case):
    def test_a_cookie_that_was_planted_is_never_adopted(self) -> None:
        planted = secrets.token_urlsafe(32)
        victim = Browser(self.auth)
        victim.cookie = "__Host-zcba=" + planted
        self.assertEqual(victim.post("/auth/enroll", {"token": self.link(), "code": self.code()})[0], 200)
        self.assertNotEqual(victim.value(), planted)
        self.assertIsNone(self.auth.check({"Cookie": "__Host-zcba=" + planted}))
        self.assertEqual(self.rows("SELECT cookie_hash FROM devices"), [{"cookie_hash": sha256_hex(victim.value())}])

    def test_an_attacker_s_own_session_planted_before_the_enrolment_is_replaced(self) -> None:
        self.add_user("mallory", "member")
        attacker = self.enrolled("mallory")
        victim = Browser(self.auth)
        victim.cookie = attacker.cookie
        self.assertEqual(victim.post("/auth/enroll", {"token": self.link(), "code": self.code()})[0], 200)
        self.assertNotEqual(victim.cookie, attacker.cookie)
        self.assertEqual(victim.identity().user_name, "ada")
        self.assertEqual(attacker.identity().user_name, "mallory")
        self.assertEqual(self.count("devices"), 2)

    def test_no_route_takes_a_session_from_anything_but_the_cookie(self) -> None:
        browser = self.enrolled()
        value = browser.value()
        for headers in ({"Authorization": "Bearer " + value}, {"X-Session": value}, {"Cookie": "session=" + value},
                        {"Cookie": "__Host-zcba2=" + value}, {"Cookie": "x__Host-zcba=" + value}):
            self.assertIsNone(self.auth.check(headers), headers)
        stranger = Browser(self.auth)
        self.assertEqual(stranger.post("/auth/link", {"cookie": value, "session": value, "token": value})[0], 401)


class AuditLog(Case):

    def fill(self, count: int, ts: float, action: str = "send") -> None:
        with self.auth.store.tx() as db:
            db.executemany("INSERT INTO audit(ts, user_id, user_name, peer, action) VALUES (?, 1, 'ada', ?, ?)",
                           [(ts, PEER, action)] * count)

    def test_rows_older_than_half_a_year_go(self) -> None:
        self.assertEqual((AUDIT_KEEP_SECONDS, AUDIT_KEEP_ROWS, AUDIT_PRUNE_EVERY), (180 * 86400, 200_000, 86400))
        self.auth.sweep()
        start = self.clock()
        self.fill(5, start, "old")
        self.clock.tick(86400)
        self.fill(3, self.clock(), "younger")
        self.clock.time = start + AUDIT_KEEP_SECONDS
        with self.assertNoLogs("zcb_auth", "INFO"):
            self.auth.sweep()
        self.assertEqual(self.actions().count("old"), 5)
        self.clock.tick(AUDIT_PRUNE_EVERY - 1)
        with self.assertNoLogs("zcb_auth", "INFO"):
            self.auth.sweep()
        self.assertEqual(self.actions().count("old"), 5)
        self.clock.tick(1)
        with self.assertLogs("zcb_auth", "INFO") as logs:
            self.auth.sweep()
        self.assertEqual([(record.levelname, record.getMessage()) for record in logs.records], [
            ("INFO", "the audit log was pruned: 6 rows older than 180 days, 0 rows beyond the newest 200000")])
        self.assertEqual(self.actions(), ["younger"] * 3)

    def test_the_oldest_rows_beyond_the_size_go_and_that_is_a_warning(self) -> None:
        with mock.patch.object(store_module, "AUDIT_KEEP_ROWS", 50):
            self.fill(40, self.clock(), "early")
            self.fill(40, self.clock(), "late")
            with self.assertLogs("zcb_auth", "INFO") as logs:
                self.auth.sweep()
            self.assertEqual([(record.levelname, record.getMessage()) for record in logs.records], [
                ("WARNING", "the audit log was pruned: 0 rows older than 180 days, 31 rows beyond the newest 50")])
            self.assertEqual(self.actions(), ["early"] * 10 + ["late"] * 40)
            self.fill(200, self.clock(), "flood")
            with self.assertNoLogs("zcb_auth", "INFO"):
                self.auth.sweep()
            self.assertEqual(self.count("audit"), 250)
            self.clock.tick(AUDIT_PRUNE_EVERY)
            with self.assertLogs("zcb_auth", "WARNING"):
                self.auth.sweep()
            self.assertEqual(self.actions(), ["flood"] * 50)
            self.clock.tick(-10 * 86400)
            self.fill(5, self.clock(), "after")
            with self.assertLogs("zcb_auth", "WARNING"):
                self.auth.sweep()
            self.assertEqual(self.count("audit"), 50)

    def test_a_file_from_before_the_column_gets_it_and_keeps_its_version(self) -> None:
        path = os.path.join(self.dir, "older.db")
        older = sqlite3.connect(path)
        older.executescript(SCHEMA.replace(
            "    used REAL,                               -- when it enrolled a device; NULL: not yet\n"
            "    over_noted INTEGER NOT NULL DEFAULT 0    -- 1: a try after it was used, dead or past its time is in the audit log\n",
            "    used REAL\n"))
        older.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        older.execute("INSERT INTO meta VALUES ('schema_version', '1')")
        older.execute("INSERT INTO users(name, role, totp_secret, created) VALUES ('ada', 'owner', ?, 0)", (self.secrets["ada"],))
        older.execute("INSERT INTO links(token_hash, user_id, created, expires, used) VALUES (?, 1, 0, 600, 5)",
                      (sha256_hex("A" * 43),))
        older.commit()
        self.assertNotIn("over_noted", [row[1] for row in older.execute("PRAGMA table_info(links)")])
        older.close()
        auth = Auth(path, origin=ORIGIN, app_name="x", now=self.clock)
        self.addCleanup(auth.close)
        auth._sleep = lambda seconds: None
        with self.assertLogs("zcb_auth", "WARNING"):
            for number in range(3):
                status, _ = Browser(auth, peer=f"203.0.113.{number + 1}").post("/auth/enroll", {"token": "A" * 43, "code": "000000"})
                self.assertEqual(status, 403)
        check = sqlite3.connect(path)
        self.addCleanup(check.close)
        self.assertEqual(check.execute("SELECT over_noted FROM links").fetchall(), [(1,)])
        self.assertEqual(check.execute("SELECT COUNT(*) FROM audit WHERE action = 'enroll-refused'").fetchall(), [(1,)])
        self.assertEqual(check.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchall(), [("1",)])
        self.assertEqual(SCHEMA_VERSION, 1)


class Secrets(Case):
    def test_no_token_code_secret_or_cookie_in_a_log_line_or_the_audit_log(self) -> None:
        hidden: list[str] = [self.secrets["ada"], self.auth._spare_secret]
        with self.assertLogs("zcb_auth", "DEBUG") as logs:
            token = self.link()
            hidden += [token, self.wrong_code(), self.code()]
            first = Browser(self.auth)
            self.assertEqual(first.post("/auth/enroll", {"token": token, "code": self.wrong_code()}), DENIED)
            self.assertEqual(first.post("/auth/enroll", {"token": token, "code": self.code(), "device_name": "电脑"})[0], 200)
            hidden += [first.value(), sha256_hex(first.value())[:20]]
            self.clock.tick(30)
            self.assertEqual(first.post("/auth/verify", {"code": self.wrong_code()}), BAD_CODE)
            hidden.append(self.code())
            self.assertEqual(first.post("/auth/verify", {"code": self.code()})[0], 200)
            made = first.post("/auth/link")[1]["url"].partition("#")[2]
            hidden.append(made)
            self.clock.tick(30)
            second = Browser(self.auth, peer="192.0.2.8")
            hidden.append(self.code())
            self.assertEqual(second.post("/auth/enroll", {"token": made, "code": self.code(), "device_name": "手机"})[0], 200)
            hidden.append(second.value())
            self.assertEqual(second.post("/auth/enroll", {"token": made, "code": self.code()}), DENIED)
            self.auth.audit(first.identity(), "host-action", "something the host did", peer=PEER)
            self.assertEqual(first.post("/auth/revoke", {"device_id": 2})[0], 200)
            self.assertEqual(first.post("/auth/logout-all")[0], 200)
            self.auth.sweep()
        audit = self.rows("SELECT user_name, peer, action, detail FROM audit ORDER BY id")
        self.assertGreater(len(audit), 10)
        written = "\n".join(logs.output) + "\n" + json.dumps(audit, ensure_ascii=False)
        for secret in hidden:
            self.assertNotIn(secret, written)
        self.assertIn("an enrolment was refused (ada: wrong-code), from 198.51.100.7", written)

    def test_the_file_holds_only_hashes_of_cookies_and_links(self) -> None:
        browser = self.enrolled()
        waiting = self.link()
        used = self.rows("SELECT token_hash FROM links WHERE used IS NOT NULL")[0]["token_hash"]
        self.auth.store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        blob = b""
        for name in sorted(os.listdir(self.dir)):
            with open(os.path.join(self.dir, name), "rb") as handle:
                blob += handle.read()
        self.assertNotIn(browser.value().encode(), blob)
        self.assertNotIn(waiting.encode(), blob)
        for digest in (sha256_hex(browser.value()), sha256_hex(waiting), used):
            self.assertIn(digest.encode(), blob)
        self.assertIsNone(self.auth.check({"Cookie": "__Host-zcba=" + sha256_hex(browser.value())[:43]}))
        self.assertEqual(self.attempt(sha256_hex(waiting)[:43], self.code()), DENIED)
        self.assertEqual(self.attempt(sha256_hex(waiting), self.code()), DENIED)
        self.assertNotIn(browser.identity().session_id, browser.value())

    def test_made_for_its_owner_only(self) -> None:
        self.enrolled()
        for name in os.listdir(self.dir):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.dir, name)).st_mode), 0o600, name)
        made = os.path.join(self.dir, "made.db")
        with mock.patch("os.chmod") as chmod:
            Store(made).close()
        chmod.assert_not_called()
        self.assertEqual(stat.S_IMODE(os.stat(made).st_mode), 0o600)
        loose = os.path.join(self.dir, "loose.db")
        with open(loose, "w", encoding="utf-8"):
            pass
        os.chmod(loose, 0o644)
        Store(loose).close()
        self.assertEqual(stat.S_IMODE(os.stat(loose).st_mode), 0o600)

    def test_a_schema_version_for_later_and_a_newer_file_is_refused(self) -> None:
        browser = self.enrolled()
        self.assertEqual(self.rows("SELECT value FROM meta WHERE key = 'schema_version'"), [{"value": str(SCHEMA_VERSION)}])
        self.auth.close()
        again = self.make_auth()
        self.assertEqual(again.check(browser.headers()).user_name, "ada")
        again.store.set_meta("schema_version", str(SCHEMA_VERSION + 1))
        again.close()
        with self.assertRaises(RuntimeError):
            Store(self.db)
        with self.assertRaises(RuntimeError):
            Auth(self.db, origin=ORIGIN, app_name="x")


class HostileText(Case):
    def test_what_a_browser_calls_itself_is_stored_as_data(self) -> None:
        cases = [("  my\tphone\r\n ", "my phone"), ("%s %d %(name)s {0} {name} %n", "%s %d %(name)s {0} {name} %n"),
                 ("a\x00b\x1b[2Jc\x7f", "a b [2Jc"), ("字" * 500, "字" * 40), ("invoice\u202egnp.exe", "invoice gnp.exe"),
                 ("\ud800abc\udfff", "abc"), ("<img src=x onerror=alert(1)>", "<img src=x onerror=alert(1)>"),
                 ("'; DROP TABLE devices; --", "'; DROP TABLE devices; --"), ("", texts.DEVICE_UNNAMED),
                 (" \t\n", texts.DEVICE_UNNAMED), (None, texts.DEVICE_UNNAMED), (5, texts.DEVICE_UNNAMED),
                 (["a"], texts.DEVICE_UNNAMED), ({"name": "a"}, texts.DEVICE_UNNAMED)]
        agent = "Mozilla/5.0 (%s; %d) " + "A" * 1000 + "\r\nX-Injected: 1\x1b[2J"
        browser = Browser(self.auth, agent=agent)
        for given, _ in cases:
            raw = json.dumps({"token": self.link(), "code": self.code(), "device_name": given}).encode("utf-8")
            self.assertEqual(browser.post("/auth/enroll", raw=raw)[0], 200, repr(given))
            self.clock.tick(30)
        status, state = browser.get_json("/auth/state")
        self.assertEqual(status, 200)
        self.assertEqual([device["name"] for device in state["devices"]], [stored for _, stored in cases])
        stored_agents = {row["user_agent"] for row in self.rows("SELECT user_agent FROM devices")}
        self.assertEqual(stored_agents, {("Mozilla/5.0 (%s; %d) " + "A" * 1000)[:200]})
        self.assertEqual(self.rows("SELECT detail FROM audit WHERE action = 'enroll' ORDER BY id")[1],
                         {"detail": "%s %d %(name)s {0} {name} %n"})
        self.assertEqual(self.count("devices"), len(cases))


class SessionEnd(Case):
    def test_told_after_the_commit_and_once_for_each_session(self) -> None:
        seen: list[tuple[str, int]] = []

        def ended(session_id: str) -> None:
            left = self.rows("SELECT COUNT(*) AS n FROM devices WHERE session_id = ?", session_id)[0]["n"]
            seen.append((session_id, left))

        self.auth.on_session_end = ended
        one, two, three, four, five = (self.enrolled(device=f"设备{number}") for number in range(1, 6))
        ids = [browser.identity().session_id for browser in (one, two, three, four, five)]
        self.assertEqual(len(set(ids)), 5)
        self.assertEqual(one.post("/auth/verify", {"code": self.code()})[0], 200)
        self.assertEqual(one.post("/auth/revoke", {"device_id": 2}), (200, {}))
        self.assertEqual(seen, [(ids[1], 0)])
        self.assertEqual(three.post("/auth/logout"), (200, {}))
        self.assertEqual(seen[1:], [(ids[2], 0)])
        for _ in range(DEVICE_FAILS):
            four.post("/auth/verify", {"code": self.wrong_code()})
        self.assertEqual(seen[2:], [(ids[3], 0)])
        self.assertEqual(one.post("/auth/logout-all"), (200, {}))
        self.assertEqual(sorted(seen[3:]), sorted([(ids[0], 0), (ids[4], 0)]))
        self.auth.sweep()
        self.assertEqual(len(seen), 5)

    def test_a_host_s_callback_that_raises_hides_nothing(self) -> None:
        told: list[str] = []

        def ended(session_id: str) -> None:
            told.append(session_id)
            raise RuntimeError("the host's bug")

        self.auth.on_session_end = ended
        one, two = self.enrolled(), self.enrolled()
        with self.assertLogs("zcb_auth", "ERROR"):
            self.assertEqual(one.post("/auth/logout-all"), (200, {}))
        self.assertEqual(len(told), 2)
        self.assertEqual(self.count("devices"), 0)
        self.assertIsNone(two.identity())

    def test_no_callback_is_fine(self) -> None:
        self.auth.on_session_end = None
        browser = self.enrolled()
        self.assertEqual(browser.post("/auth/logout"), (200, {}))

    def test_removals_racing_for_one_device_tell_once(self) -> None:
        owner, target = self.enrolled(), self.enrolled()
        session = target.identity().session_id
        start = threading.Barrier(8)
        results: list[int] = []

        def one() -> None:
            start.wait()
            results.append(owner.auth.handle("POST", "/auth/revoke", "", owner.headers(**{"X-ZCB": "1"}),
                                             b'{"device_id": 2}', PEER).status)

        threads = [threading.Thread(target=one) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(sorted(results), [200] + [404] * 7)
        self.assertEqual(self.ended, [session])

    def test_what_the_command_line_removed_is_noticed_at_the_next_sweep(self) -> None:
        removed, kept = self.enrolled(), self.enrolled()
        session = self.rows("SELECT session_id FROM devices WHERE id = 1")[0]["session_id"]
        other_process = Store(self.db)
        self.assertEqual(other_process.revoke(1, self.clock()), [session])
        self.assertIsNone(removed.identity())
        self.assertEqual(self.ended, [])
        self.auth.sweep()
        self.auth.sweep()
        self.assertEqual(self.ended, [session])
        self.assertIsNotNone(kept.identity())
        self.assertEqual(self.auth.store.live, {kept.identity().session_id})
        self.auth.close()
        restarted = self.make_auth()
        restarted.sweep()
        session = restarted.check(kept.headers()).session_id
        self.assertEqual(other_process.revoke(2, self.clock()), [session])
        other_process.close()
        restarted.sweep()
        restarted.sweep()
        self.assertEqual(self.ended[1:], [session])
