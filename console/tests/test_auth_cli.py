
from __future__ import annotations

import contextlib
import io
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock
from urllib.parse import parse_qs, unquote, urlsplit

import zcb_auth
from zcb_auth import Auth, texts, totp
from zcb_auth.__main__ import main
from zcb_auth.store import LINK_FAILS, PERSON_FAILS

from .test_auth import ORIGIN, Browser, Clock

FAKE_QRENCODE = """#!{python}
import pathlib, sys
here = pathlib.Path(__file__).parent
(here / "argv.txt").write_text("\\n".join(sys.argv[1:]))
(here / "stdin.txt").write_bytes(sys.stdin.buffer.read())
if (here / "broken").exists():
    sys.exit(1)
print("[a QR code would be here]")
"""


class Cli(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="zcb-auth-test-")
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.db = str(self.dir / "auth.db")
        self.clock = Clock()
        self.ended: list[str] = []
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        patch = mock.patch.dict(os.environ, {"PATH": str(self.bin)})
        patch.start()
        self.addCleanup(patch.stop)

    def run_cli(self, *argv: str, db: str | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--db", db or self.db, *argv], now=self.clock)
        return code, out.getvalue(), err.getvalue()

    def ok(self, *argv: str) -> str:
        code, out, err = self.run_cli(*argv)
        self.assertEqual((code, err), (0, ""), out)
        return out

    def add(self, name: str = "ada", *more: str) -> str:
        return re.search(r"^密钥：([A-Z2-7]{32})$", self.ok("add-user", name, *more), re.MULTILINE).group(1)

    def auth(self) -> Auth:
        auth = Auth(self.db, origin=ORIGIN, app_name="测试台", on_session_end=self.ended.append, now=self.clock)
        auth._sleep = lambda seconds: None
        self.addCleanup(auth.close)
        return auth

    def enrol(self, auth: Auth, name: str, secret: str, device: str = "电脑") -> Browser:
        token = self.ok("link", name).strip().rpartition("#")[2]
        browser = Browser(auth)
        status, data = browser.post("/auth/enroll", {"token": token, "code": totp.code_at(secret, self.clock()),
                                                     "device_name": device})
        self.assertEqual(status, 200, data)
        self.clock.tick(30)
        return browser


    def test_add_user_prints_the_secret_and_its_address_once(self) -> None:
        out = self.ok("add-user", "ada", "--role", "owner")
        self.assertEqual(stat.S_IMODE(os.stat(self.db).st_mode), 0o600)
        secret = re.search(r"^密钥：([A-Z2-7]{32})$", out, re.MULTILINE).group(1)
        uri = urlsplit(re.search(r"^地址：(otpauth://\S+)$", out, re.MULTILINE).group(1))
        self.assertEqual((uri.scheme, uri.netloc, unquote(uri.path)), ("otpauth", "totp", "/Wand:ada"))
        self.assertEqual(parse_qs(uri.query), {"secret": [secret], "issuer": ["Wand"], "algorithm": ["SHA1"],
                                               "digits": ["6"], "period": ["30"]})
        self.assertIn(texts.CLI_NO_QR, out)
        self.assertEqual(out.count(secret), 2)
        auth = self.auth()
        browser = self.enrol(auth, "ada", secret)
        self.assertEqual((browser.identity().user_name, browser.identity().role), ("ada", "owner"))
        for argv in (["list-users"], ["devices"], ["audit"], ["link", "ada"], ["devices", "ada"]):
            self.assertNotIn(secret, self.ok(*argv), argv)

    def test_the_authenticator_s_entry_is_named_after_the_app(self) -> None:
        out = self.ok("--app-name", "我的 魔杖", "add-user", "阿达")
        self.assertIn("otpauth://totp/%E6%88%91%E7%9A%84%20%E9%AD%94%E6%9D%96:%E9%98%BF%E8%BE%BE?", out)
        self.auth().close()
        self.assertIn("otpauth://totp/%E6%B5%8B%E8%AF%95%E5%8F%B0:bob?", self.ok("add-user", "bob"))

    def test_roles(self) -> None:
        self.add("ada", "--role", "owner")
        self.add("bob")
        self.assertRegex(self.ok("list-users"), r"1  ada  owner  正常  0  .*\n2  bob  member  正常  0  ")
        code, out, err = self.run_cli("add-user", "eve", "--role", "admin")
        self.assertEqual(code, 2)

    def test_names(self) -> None:
        self.add("ada")
        code, out, err = self.run_cli("add-user", "ada")
        self.assertEqual((code, out, err.strip()), (1, "", texts.CLI_NAME_TAKEN.format(name="ada")))
        other = str(self.dir / "other.db")
        for name in ("", "a b", "a:b", "a/b", "x" * 33, "a\nb", "a\x1b[2J", "../etc"):
            code, out, err = self.run_cli("add-user", name, db=other)
            self.assertEqual((code, out), (2, ""), name)
        self.assertFalse(os.path.exists(other))
        self.add("小明_2.b-c")

    def test_a_mistyped_path_makes_no_file(self) -> None:
        missing = str(self.dir / "typo.db")
        for argv in (["list-users"], ["link", "ada"], ["devices"], ["revoke", "1"], ["logout-all"], ["lock", "ada"],
                     ["unlock", "ada"], ["reset-totp", "ada"], ["audit"]):
            code, out, err = self.run_cli(*argv, db=missing)
            self.assertEqual((code, out, err.strip()), (1, "", texts.CLI_NO_DB.format(path=missing)), argv)
        self.assertFalse(os.path.exists(missing))

    def test_usage_errors(self) -> None:
        for argv in ([], ["nonsense"], ["revoke", "abc"], ["link"], ["audit", "--tail", "many"], ["lock"]):
            code, out, err = self.run_cli(*argv)
            self.assertEqual((code, out), (2, ""), argv)
        self.add()
        for argv in (["link", "nobody"], ["devices", "nobody"], ["logout-all", "nobody"], ["lock", "nobody"],
                     ["unlock", "nobody"], ["reset-totp", "nobody"]):
            code, out, err = self.run_cli(*argv)
            self.assertEqual((code, out, err.strip()), (1, "", texts.CLI_NO_USER.format(name="nobody")), argv)
        code, out, err = self.run_cli("revoke", "7")
        self.assertEqual((code, err.strip()), (1, texts.CLI_NO_DEVICE.format(id=7)))

    def test_reset_totp_gives_a_new_secret_and_signs_the_person_out(self) -> None:
        old = self.add()
        auth = self.auth()
        browser = self.enrol(auth, "ada", old)
        waiting = self.ok("link", "ada").strip().rpartition("#")[2]
        out = self.ok("reset-totp", "ada")
        new = re.search(r"^密钥：([A-Z2-7]{32})$", out, re.MULTILINE).group(1)
        self.assertNotEqual(new, old)
        self.assertIn(texts.CLI_RESET.format(name="ada", count=1), out)
        self.assertIn(f"otpauth://totp/%E6%B5%8B%E8%AF%95%E5%8F%B0:ada?secret={new}&", out)
        self.assertIsNone(browser.identity())
        stranger = Browser(auth)
        self.assertEqual(stranger.post("/auth/enroll", {"token": waiting, "code": totp.code_at(new, self.clock())})[0], 403)
        self.enrol(auth, "ada", new)


    def fake_qrencode(self) -> None:
        script = self.bin / "qrencode"
        script.write_text(FAKE_QRENCODE.format(python=sys.executable), encoding="utf-8")
        script.chmod(0o700)

    def test_qr_code_when_qrencode_is_installed_with_the_address_on_its_standard_input(self) -> None:
        self.fake_qrencode()
        out = self.ok("add-user", "ada")
        self.assertIn("[a QR code would be here]", out)
        self.assertNotIn(texts.CLI_NO_QR, out)
        uri = re.search(r"^地址：(otpauth://\S+)$", out, re.MULTILINE).group(1)
        self.assertEqual((self.bin / "stdin.txt").read_text(), uri)
        argv = (self.bin / "argv.txt").read_text()
        self.assertEqual(argv.split("\n"), ["-t", "ANSIUTF8", "-o", "-"])
        self.assertIn("[a QR code would be here]", self.ok("reset-totp", "ada"))
        (self.bin / "argv.txt").unlink()
        self.ok("--origin", ORIGIN, "link", "ada")
        self.assertFalse((self.bin / "argv.txt").exists())

    def test_a_qrencode_that_fails_is_no_qr_code(self) -> None:
        self.fake_qrencode()
        (self.bin / "broken").touch()
        out = self.ok("add-user", "ada")
        self.assertIn(texts.CLI_NO_QR, out)
        self.assertRegex(out, r"密钥：[A-Z2-7]{32}")


    def test_link_needs_to_know_the_site_s_address(self) -> None:
        self.add()
        code, out, err = self.run_cli("link", "ada")
        self.assertEqual((code, out, err.strip()), (1, "", texts.CLI_NO_ORIGIN))
        for bad in ("console.example.test", "https://console.example.test/path", "ftp://x.example.test", "https://"):
            code, out, err = self.run_cli("--origin", bad, "link", "ada")
            self.assertEqual((code, out, err.strip()), (1, "", texts.CLI_BAD_ORIGIN), bad)
        self.assertEqual(self.ok("audit").count("link"), 0)
        out = self.ok("--origin", "https://Other.Example.test:443/", "link", "ada")
        self.assertRegex(out.splitlines()[-1], r"\Ahttps://other\.example\.test/auth/enroll#[A-Za-z0-9_-]{43}\Z")
        self.assertIn("10 分钟", out)
        self.auth().close()
        self.assertRegex(self.ok("link", "ada").splitlines()[-1],
                         r"\Ahttps://console\.example\.test/auth/enroll#[A-Za-z0-9_-]{43}\Z")

    def test_a_link_from_the_command_line_enrols_once_and_a_newer_one_replaces_it(self) -> None:
        secret = self.add()
        auth = self.auth()
        first = self.ok("link", "ada").strip().rpartition("#")[2]
        second = self.ok("link", "ada").strip().rpartition("#")[2]
        code = totp.code_at(secret, self.clock())
        self.assertEqual(Browser(auth).post("/auth/enroll", {"token": first, "code": code})[0], 403)
        self.assertEqual(Browser(auth).post("/auth/enroll", {"token": second, "code": code})[0], 200)
        self.clock.tick(30)
        code = totp.code_at(secret, self.clock())
        self.assertEqual(Browser(auth).post("/auth/enroll", {"token": second, "code": code})[0], 403)


    def test_devices_revoke_and_logout_all(self) -> None:
        ada, bob = self.add("ada", "--role", "owner"), self.add("bob")
        auth = self.auth()
        self.assertEqual(self.ok("devices").strip(), texts.CLI_NO_DEVICES)
        laptop, phone = self.enrol(auth, "ada", ada, "书房电脑"), self.enrol(auth, "ada", ada, "手机")
        bobs = self.enrol(auth, "bob", bob, "bob 的平板")
        sessions = [browser.identity().session_id for browser in (laptop, phone, bobs)]
        out = self.ok("devices")
        self.assertEqual(out.splitlines()[0], texts.CLI_DEVICES_HEAD)
        self.assertRegex(out, r"(?m)^1  ada  书房电脑  \d{4}-\d\d-\d\d \d\d:\d\d  .*TestBrowser/1\.0$")
        self.assertRegex(out, r"(?m)^3  bob  bob 的平板  ")
        self.assertEqual(len(self.ok("devices", "ada").splitlines()), 3)
        self.assertRegex(self.ok("list-users"), r"1  ada  owner  正常  2  .*\n2  bob  member  正常  1  ")

        self.assertEqual(self.ok("revoke", "2").strip(), texts.CLI_REVOKED.format(id=2))
        self.assertIsNone(phone.identity())
        self.assertIsNotNone(laptop.identity())
        self.assertEqual(self.ended, [])
        auth.sweep()
        self.assertEqual(self.ended, [sessions[1]])
        self.assertEqual(self.run_cli("revoke", "2")[0], 1)

        self.assertEqual(self.ok("logout-all", "ada").strip(), texts.CLI_LOGGED_OUT.format(count=1))
        self.assertIsNone(laptop.identity())
        self.assertIsNotNone(bobs.identity())
        again = self.enrol(auth, "ada", ada)
        self.assertEqual(self.ok("logout-all").strip(), texts.CLI_LOGGED_OUT.format(count=2))
        self.assertIsNone(bobs.identity())
        self.assertIsNone(again.identity())
        auth.sweep()
        self.assertEqual(len(self.ended), 4)
        self.assertEqual(len(set(self.ended)), 4)

    def test_lock_and_unlock(self) -> None:
        secret = self.add()
        auth = self.auth()
        browser = self.enrol(auth, "ada", secret)
        self.assertEqual(self.ok("lock", "ada").strip(), texts.CLI_LOCKED.format(name="ada", count=1))
        self.assertIsNone(browser.identity())
        self.assertRegex(self.ok("list-users"), r"1  ada  member  已锁定  0  ")
        code, out, err = self.run_cli("link", "ada")
        self.assertEqual((code, out, err.strip()), (1, "", texts.CLI_USER_LOCKED.format(name="ada")))
        self.assertEqual(self.ok("unlock", "ada").strip(), texts.CLI_UNLOCKED.format(name="ada"))
        self.enrol(auth, "ada", secret)

    def test_unlock_also_ends_the_pause_wrong_codes_made(self) -> None:
        secret = self.add()
        auth = self.auth()
        wrong = next(code for code in ("000000", "111111", "222222", "333333")
                     if code not in {totp.code_at(secret, self.clock() + 30 * steps) for steps in (-1, 0, 1)})
        for number in range(PERSON_FAILS):
            if number % LINK_FAILS == 0:
                token = self.ok("link", "ada").strip().rpartition("#")[2]
            Browser(auth, peer=f"203.0.113.{number}").post("/auth/enroll", {"token": token, "code": wrong})
        self.assertRegex(self.ok("list-users"), r"1  ada  member  验证码暂停到 \d{4}-\d\d-\d\d \d\d:\d\d  0  ")
        self.assertIn("locked（验证码连错，暂停）", self.ok("audit"))
        self.ok("unlock", "ada")
        self.assertRegex(self.ok("list-users"), r"1  ada  member  正常  0  ")
        self.enrol(auth, "ada", secret)


    def test_audit_shows_what_happened_and_no_secret(self) -> None:
        self.assertEqual(self.run_cli("audit")[0], 1)
        secret = self.add()
        self.assertEqual(len(self.ok("audit").splitlines()), 2)
        auth = self.auth()
        link_out = self.ok("link", "ada")
        token = link_out.strip().rpartition("#")[2]
        browser = Browser(auth)
        code = totp.code_at(secret, self.clock())
        self.assertEqual(browser.post("/auth/enroll", {"token": token, "code": code, "device_name": "电脑"})[0], 200)
        new = re.search(r"密钥：(\S+)", self.ok("reset-totp", "ada")).group(1)
        self.ok("lock", "ada")
        self.ok("unlock", "ada")
        self.ok("logout-all")
        out = self.ok("audit")
        lines = out.splitlines()
        self.assertEqual(lines[0], texts.CLI_AUDIT_HEAD)
        self.assertEqual([re.split(r"  ", line)[4] for line in lines[1:]],
                         ["add-user（添加了人）", "link（生成了链接）", "enroll（登记了设备）", "reset-totp（更换验证器密钥）",
                          "lock（锁定）", "unlock（解锁）", "logout-all（全部设备下线）"])
        self.assertRegex(lines[1], r"\A\d{4}-\d\d-\d\d \d\d:\d\d  ada  -  cli  add-user（添加了人）  member\Z")
        self.assertRegex(lines[3], r"  ada  1  198\.51\.100\.7  enroll（登记了设备）  电脑\Z")
        for hidden in (secret, new, token, code, browser.last and dict(browser.last.headers)["Set-Cookie"].split(";")[0]):
            self.assertNotIn(hidden, out)
        self.assertEqual(self.ok("audit", "--tail", "2").splitlines()[1:], lines[-2:])
        self.assertEqual(len(self.ok("audit", "--tail", "0").splitlines()), 2)

    def test_nothing_from_the_file_can_move_the_terminal_s_cursor(self) -> None:
        self.add()
        auth = self.auth()
        auth.store.db.execute("INSERT INTO devices(user_id, cookie_hash, session_id, name, user_agent, created, last_used, "
                              "cookie_set, expires, verified) VALUES (1, 'h', 's', ?, ?, 0, 0, 0, 0, 0)",
                              ("name\x1b[2J\r\nfake line", "agent\x07\x1b]0;title\x07"))
        auth.store.db.execute("INSERT INTO audit(ts, user_name, peer, action, detail) VALUES (0, ?, ?, ?, ?)",
                              ("who\x1b[1m", "peer\x1b[1m", "act\x1b[1m", "detail\r\x1b[2K"))
        for argv in (["devices"], ["audit"], ["list-users"]):
            out = self.ok(*argv)
            self.assertEqual([char for char in out if not char.isprintable() and char != "\n"], [], argv)
        self.assertIn("name?[2J??fake line", self.ok("devices"))
        self.assertIn(texts.CLI_EXPIRED, self.ok("devices"))


    def test_run_as_a_module(self) -> None:
        self.add()
        env: dict[str, Any] = {"PYTHONPATH": str(Path(zcb_auth.__file__).parent.parent), "PATH": str(self.bin)}
        done = subprocess.run([sys.executable, "-m", "zcb_auth", "--db", self.db, "list-users"], env=env,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        self.assertRegex(done.stdout, r"1  ada  member  正常  0  ")
        done = subprocess.run([sys.executable, "-m", "zcb_auth", "--db", self.db, "link", "nobody"], env=env,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout.strip(), done.stderr.strip()),
                         (1, "", texts.CLI_NO_USER.format(name="nobody")))


if __name__ == "__main__":
    unittest.main()
