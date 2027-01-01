
from __future__ import annotations

import re
import subprocess

from together.harness import Authenticator, Browser, PairCase
from together.pair import CONSOLE


class Enrolment(PairCase):
    PEOPLE = (("ada", "owner"), ("ben", "member"), ("cai", "member"))
    BACKENDS = ("claude",)

    def test_a_link_and_a_code_give_the_session(self) -> None:
        stranger = Browser(self.pair)
        status, answer = stranger.json("GET", "/c/me")
        self.assertEqual((status, answer["code"]), (401, "LOGIN"))
        link = self.pair.link("ada")
        self.assertTrue(link.startswith(self.pair.origin + "/auth/enroll#"), link)
        browser = Browser(self.pair)
        status, headers, _ = browser.request("GET", "/auth/enroll")
        self.assertEqual(status, 200)
        self.assertIn("script-src 'self'", headers["content-security-policy"])
        status, answer = browser.enrol(link, self.codes["ada"].code(), "ada 的手机")
        self.assertEqual(status, 200, self.explain(str(answer)))
        self.assertEqual(answer["user"], {"id": self.people["ada"].auth_user, "name": "ada", "role": "owner"})
        self.assertEqual(list(browser.cookies), ["zcba"])
        me = browser.get("/c/me")
        self.assertEqual(me["user"], {"id": self.people["ada"].auth_user, "name": "ada", "role": "owner"})
        self.assertEqual(me["device"]["name"], "ada 的手机")
        self.assertEqual(me["app"]["name"], "我的魔杖")
        self.assertIn("enroll", self.pair.auth_admin("audit"))

        made = browser.post("/auth/link", {})
        self.assertTrue(made["url"].startswith(self.pair.origin + "/auth/enroll#"), made)
        events = self.events(browser)
        second = Browser(self.pair)
        status, answer = second.enrol(made["url"], self.codes["ada"].code(), "ada 的电脑")
        self.assertEqual(status, 200, self.explain(str(answer)))
        self.assertEqual(second.get("/c/me")["device"]["name"], "ada 的电脑")
        devices = browser.get("/auth/state")["devices"]
        self.assertEqual(sorted(device["name"] for device in devices), ["ada 的手机", "ada 的电脑"])
        told = self.wait_for("the `device` event on the first device's page", lambda: events.all("device"), 10)
        self.assertEqual([(event["what"], event["device"]) for event in told],
                         [("enrolled", {"id": next(d["id"] for d in devices if not d["current"]), "name": "ada 的电脑"})])
        log = self.pair.service_log.read_text(encoding="utf-8", errors="replace")
        for name, peer in (("ada 的手机", browser.peer), ("ada 的电脑", second.peer)):
            self.assertRegex(log, rf"WARNING zcb_auth: a device was enrolled for ada: device \d+ \({name}\), from {peer}\n")
        other = next(device["id"] for device in devices if not device["current"])
        self.assertEqual(browser.json("POST", "/auth/revoke", {"device_id": other})[0], 200)
        self.assertEqual(second.json("GET", "/c/me")[0], 401)
        self.assertEqual(browser.json("GET", "/c/me")[0], 200)

    def test_a_wrong_code_does_not_get_in_and_a_link_is_good_once(self) -> None:
        link = self.pair.link("ben")
        browser = Browser(self.pair)
        status, refused = browser.enrol(link, self.codes["ben"].wrong_code())
        self.assertEqual((status, refused["code"]), (403, "DENIED"))
        self.assertEqual(browser.cookies, {})
        self.assertEqual(browser.json("GET", "/c/me")[0], 401)
        self.assertIn(f"WARNING zcb_auth: an enrolment was refused (ben: wrong-code), from {browser.peer}\n",
                      self.pair.service_log.read_text(encoding="utf-8", errors="replace"))
        status, answer = browser.enrol(link, self.codes["ben"].code())
        self.assertEqual(status, 200, self.explain(str(answer)))
        self.assertEqual(browser.get("/c/me")["user"]["role"], "member")
        again = Browser(self.pair)
        status, answer = again.enrol(link, self.codes["ben"].code())
        self.assertEqual((status, answer), (403, refused))
        self.assertEqual(again.cookies, {})

    def test_a_link_older_than_ten_minutes_is_dead(self) -> None:
        made = subprocess.run(
            [self.pair.python, "-c",
             "import sys, time; from zcb_auth.__main__ import main; "
             "sys.exit(main(sys.argv[1:], now=lambda: time.time() - 601))",
             "--db", str(self.pair.auth_db), "link", "cai"],
            env=self.pair._tool_env() | {"PYTHONPATH": str(CONSOLE)}, capture_output=True, text=True, timeout=60)
        self.assertEqual(made.returncode, 0, made.stderr)
        link = made.stdout.strip().splitlines()[-1]
        browser = Browser(self.pair)
        status, answer = browser.enrol(link, self.codes["cai"].code())
        self.assertEqual((status, answer["code"]), (403, "DENIED"), self.explain(str(answer)))
        self.assertEqual(browser.cookies, {})
        status, answer = browser.enrol(self.pair.link("cai"), self.codes["cai"].code())
        self.assertEqual(status, 200, self.explain(str(answer)))

    def test_a_login_user_who_is_no_person_of_the_console_gets_nothing(self) -> None:
        printed = self.pair.auth_admin("add-user", "dee")
        code = Authenticator(re.search(r"secret=([A-Z2-7]+)", printed).group(1)).code()
        browser = Browser(self.pair)
        status, answer = browser.enrol(self.pair.link("dee"), code)
        self.assertEqual(status, 200, self.explain(str(answer)))
        for path in ("/c/me", "/c/conversations", "/c/choices", "/c/events"):
            status, answer = browser.json("GET", path)
            self.assertEqual((path, status, answer["code"]), (path, 403, "FORBIDDEN"))
