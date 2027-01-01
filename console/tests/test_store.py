
from __future__ import annotations

import contextlib
import io
import ast
import json
import os
import stat
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import ORIGIN, run_admin
from zcb_console import __main__ as admin_module
from zcb_console.config import Config, ConfigError, normalize_origin
from zcb_console.store import Store, sha256_hex
from zcb_console.uploads import clean_name, content_type_for, parse_url, referenced_path_ids, upload_view, url_for


class StoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "db.sqlite3")
        self.addCleanup(self.store.close)

    def conversation(self, person_id: int, title: str) -> int:
        with self.store.tx() as db:
            cursor = db.execute(
                "INSERT INTO conversations(user_id, title, title_key, topic, topic_key, backend, created, last_ts) "
                "VALUES (?, ?, ?, ?, ?, 'claude', 0, 0)", (person_id, title, title.casefold(), title, title.casefold()))
            return int(cursor.lastrowid)

    def test_people_get_ids_from_ten_and_keep_them(self) -> None:
        ada = self.store.set_person(7, "Ada", ["/srv/work/ada"])
        ben = self.store.set_person(3, "Ben", ["/srv/work/ben", "/srv/shared"])
        self.assertEqual((ada["id"], ada["auth_user_id"], ada["roots"]), (10, 7, ["/srv/work/ada"]))
        self.assertEqual((ben["id"], ben["roots"]), (11, ["/srv/work/ben", "/srv/shared"]))
        again = self.store.set_person(7, "Ada L", ["/srv/work/ada2"])
        self.assertEqual((again["id"], again["name"], again["roots"]), (10, "Ada L", ["/srv/work/ada2"]))
        self.assertEqual([p["id"] for p in self.store.people()], [10, 11])
        self.assertEqual(self.store.person_by_auth(3)["name"], "Ben")
        self.assertIsNone(self.store.person_by_auth(99))
        self.assertIsNone(self.store.person(1))

    def test_bot_credentials(self) -> None:
        self.store.set_meta("bot_email", "bot@example.test")
        self.store.set_meta("bot_key_hash", sha256_hex("k" * 48))
        self.assertTrue(self.store.check_bot_credentials("bot@example.test", "k" * 48))
        self.assertFalse(self.store.check_bot_credentials("bot@example.test", "k" * 47))
        self.assertFalse(self.store.check_bot_credentials("other@example.test", "k" * 48))
        raw = Path(self.tmp.name, "db.sqlite3").read_bytes()
        self.assertNotIn(b"k" * 48, raw)

    def test_the_ownership_check(self) -> None:
        self.store.set_person(1, "Ada", ["/srv/work/ada"])
        self.store.set_person(2, "Ben", ["/srv/work/ben"])
        hers = self.conversation(10, "甲")
        self.assertEqual(self.store.conversation_of(10, hers)["title"], "甲")
        self.assertIsNone(self.store.conversation_of(11, hers))
        self.assertIsNone(self.store.conversation_of(10, hers + 1))
        self.assertEqual([c["id"] for c in self.store.conversations_of(10)], [hers])
        self.assertEqual(self.store.conversations_of(11), [])

    def test_upload_read_rule(self) -> None:
        self.store.set_person(1, "Ada", ["/srv/work/ada"])
        self.store.set_person(2, "Ben", ["/srv/work/ben"])
        hers = self.conversation(10, "甲")
        with self.store.tx() as db:
            db.execute("INSERT INTO uploads(path_id, name, size, owner_id, created) VALUES ('ab/xxxxxxxxxxxxxxxxxxxx', 'f', 1, 1, 0)")
        upload = self.store.upload_by_path("ab/xxxxxxxxxxxxxxxxxxxx")
        self.assertFalse(self.store.may_read_upload(10, upload))
        with self.store.tx() as db:
            db.execute("INSERT INTO upload_links(upload_id, conversation_id) VALUES (?, ?)", (upload["id"], hers))
        self.assertTrue(self.store.may_read_upload(10, upload))
        self.assertFalse(self.store.may_read_upload(11, upload))
        with self.store.tx() as db:
            db.execute("UPDATE uploads SET owner_id = 11")
            db.execute("DELETE FROM upload_links")
        upload = self.store.upload_by_path("ab/xxxxxxxxxxxxxxxxxxxx")
        self.assertTrue(self.store.may_read_upload(11, upload))
        self.assertFalse(self.store.may_read_upload(10, upload))

    def test_busy_is_the_bots_marks_on_the_persons_own_messages(self) -> None:
        self.store.set_person(1, "Ada", ["/srv/work/ada"])
        hers, other = self.conversation(10, "甲"), self.conversation(10, "乙")
        with self.store.tx() as db:
            for message_id, conversation, sender in ((1, hers, 10), (2, hers, 1), (3, other, 10)):
                db.execute("INSERT INTO messages(id, conversation_id, topic, topic_key, sender_id, content, ts) "
                           "VALUES (?, ?, 't', 't', ?, 'x', 0)", (message_id, conversation, sender))

        def mark(message_id: int, name: str, user_id: int = 1) -> None:
            with self.store.tx() as db:
                db.execute("INSERT INTO reactions(message_id, user_id, emoji_name, ts) VALUES (?, ?, ?, 0)",
                           (message_id, user_id, name))

        self.assertEqual(self.store.busy_conversations(10), set())
        mark(2, "eyes")
        mark(1, "eyes", user_id=10)
        self.assertEqual(self.store.busy_conversations(10), set())
        mark(1, "hourglass")
        mark(3, "eyes")
        self.assertEqual(self.store.busy_conversations(10), {hers, other})
        mark(1, "check")
        self.assertEqual(self.store.busy_conversations(10), {other})
        self.assertEqual(self.store.reaction_names(1), ["check", "eyes", "hourglass"])


class UploadNameTests(unittest.TestCase):
    def test_clean_name(self) -> None:
        self.assertEqual(clean_name("../../etc/passwd"), "passwd")
        self.assertEqual(clean_name("a\\b\\c.txt"), "c.txt")
        self.assertEqual(clean_name(".."), "file")
        self.assertEqual(clean_name("x[1]%2f.png"), "x_1__2f.png")
        self.assertEqual(clean_name("便条\n.txt"), "便条_.txt")
        self.assertLessEqual(len(clean_name("a" * 300 + ".txt")), 100)
        self.assertTrue(clean_name("a" * 300 + ".txt").endswith(".txt"))
        self.assertEqual(clean_name("invoice\u202egnp.exe"), "invoicegnp.exe")
        self.assertEqual(clean_name("a\u200bb\ufeff.txt"), "ab.txt")

    def test_url_round_trip(self) -> None:
        url = url_for("ab/RhCteeTQ8QkJPLaI9hbCkGeR", "便条 (1).txt")
        self.assertTrue(url.startswith("/user_uploads/2/ab/RhCteeTQ8QkJPLaI9hbCkGeR/"))
        self.assertNotIn("(", url)
        self.assertEqual(parse_url(url), ("ab/RhCteeTQ8QkJPLaI9hbCkGeR", "便条 (1).txt"))
        self.assertEqual(parse_url("http://127.0.0.1:9/" + url[1:]), parse_url(url))
        self.assertIsNone(parse_url("/user_uploads/3/ab/RhCteeTQ8QkJPLaI9hbCkGeR/x"))
        self.assertIsNone(parse_url("/user_uploads/2/ab/RhCteeTQ8QkJPLaI9hbCkGeR/%2E%2E"))
        self.assertIsNone(parse_url("/user_uploads/2/ab/../x/y"))
        self.assertIsNone(parse_url("javascript:/user_uploads/2/ab/RhCteeTQ8QkJPLaI9hbCkGeR/x"))

    def test_references_however_encoded(self) -> None:
        pid = "ab/RhCteeTQ8QkJPLaI9hbCkGeR"
        for text in (f"[x](/user_uploads/2/{pid}/x.pdf)", f"see http://h:1/user_uploads/2/{pid}/x",
                     "/user_uploads/2/ab/%52hCteeTQ8QkJPLaI9hbCkGeR/x", "%2Fuser_uploads%2F2%2Fab%2FRhCteeTQ8QkJPLaI9hbCkGeR",
                     f"<//user_uploads//2/{pid}/a b.pdf>", "/user_uploads/2/AB/RhCteeTQ8QkJPLaI9hbCkGeR/x"):
            self.assertIn(pid, referenced_path_ids(text), text)
        self.assertEqual(referenced_path_ids("no links here"), [])
        other = "cd/ZZZteeTQ8QkJPLaI9hbCkGeR"
        self.assertEqual(referenced_path_ids(f"/user_uploads/2/{other}/b /user_uploads/2/{pid}/a /user_uploads/2/{other}/b"),
                         [other, pid])

    def test_only_pictures_and_sounds_inline(self) -> None:
        self.assertEqual(content_type_for("a.PNG"), ("image/png", True))
        self.assertEqual(content_type_for("a.webp"), ("image/webp", True))
        self.assertEqual(content_type_for("a.m4a"), ("audio/mp4", True))
        for name in ("a.svg", "a.html", "a.htm", "a.js", "a", "a.pdf", "a.xhtml", "a.png.html"):
            self.assertEqual(content_type_for(name), ("application/octet-stream", False), name)
        self.assertEqual(upload_view({"id": 4, "path_id": "ab/" + "A" * 24, "name": "图 1.png", "size": 9}),
                         {"id": 4, "name": "图 1.png", "size": 9, "type": "image/png",
                          "url": "/user_uploads/2/ab/" + "A" * 24 + "/%E5%9B%BE%201.png", "image": True})


class ConfigTests(unittest.TestCase):
    def test_origin_default_ports(self) -> None:
        self.assertEqual(normalize_origin("https://Console.Example.test:443"), "https://console.example.test")
        self.assertEqual(normalize_origin("http://console.example.test:80/"), "http://console.example.test")
        self.assertEqual(normalize_origin("https://console.example.test:8443"), "https://console.example.test:8443")
        for bad in ("https://console.example.test:99999", "ftp://console.example.test", "https://a@b.test",
                    "https://console.example.test/path"):
            with self.assertRaises(ConfigError, msg=bad):
                normalize_origin(bad)

    def test_unknown_settings_and_listeners_off_loopback_are_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "inst"
            run_admin("init", "--dir", str(directory), "--public-origin", ORIGIN)
            path = directory / "config.json"
            good = json.loads(path.read_text(encoding="utf-8"))
            for change in ({"max_mesage_chars": 5}, {"bot_host": "0.0.0.0"}, {"phone_host": "192.0.2.7"},
                           {"bot_host": "::1"}, {"max_connections": 0}, {"ping_seconds": True}):
                path.write_text(json.dumps({**good, **change}), encoding="utf-8")
                with self.assertRaises(ConfigError, msg=change):
                    Config.load(directory)
            path.write_text(json.dumps(good), encoding="utf-8")
            self.assertEqual(Config.load(directory).public_origin, ORIGIN)


class AdminTests(unittest.TestCase):
    def test_init_add_person_list_people(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "inst"
            out = run_admin("init", "--dir", str(directory), "--public-origin", ORIGIN + "/")
            self.assertIn("WAND_ALLOWED_STREAM_IDS=1", out)
            self.assertIn("WAND_NATIVE_SLASH", out)
            rc = directory / "keyfile"
            self.assertEqual(stat.S_IMODE(rc.stat().st_mode), 0o600)
            text = rc.read_text()
            self.assertIn("site=http://127.0.0.1:8391", text)
            key = text.split("key=")[1].split()[0]
            self.assertEqual(len(key), 48)
            self.assertNotIn(key, out)
            self.assertNotIn(key.encode(), (directory / "console.sqlite3").read_bytes())
            self.assertEqual(os.stat(directory).st_mode & 0o077, 0)
            self.assertEqual(stat.S_IMODE((directory / "console.sqlite3").stat().st_mode), 0o600)
            self.assertTrue((directory / "uploads").is_dir())
            config = Config.load(directory)
            self.assertEqual((config.public_origin, config.app_name), (ORIGIN, "Wand"))
            state = ("--dir", str(directory))
            out = run_admin("add-person", *state, "--auth-user", "1", "--name", "Ada", "--root", "/srv/work/ada")
            self.assertIn("person 10: Ada", out)
            self.assertIn("WAND_ALLOWED_USER_IDS", out)
            run_admin("add-person", *state, "--auth-user", "5", "--name", " Ben  B ", "--root", "/srv/work/ben",
                      "--root", "/srv/shared", "--root", "/srv/shared")
            run_admin("add-person", *state, "--auth-user", "1", "--name", "Ada", "--root", "/srv/work/a2")
            listing = run_admin("list-people", *state).splitlines()
            self.assertEqual(listing, [" 10  Ada  login user 1  roots /srv/work/a2",
                                       " 11  Ben B  login user 5  roots /srv/work/ben, /srv/shared"])
            for bad in ("relative/dir", "/srv/work/../etc", "/srv/work/", "//srv", "/srv/a\nb", ""):
                with self.assertRaises(AssertionError, msg=bad):
                    run_admin("add-person", *state, "--auth-user", "9", "--name", "Cy", "--root", bad)
            with self.assertRaises(AssertionError):
                run_admin("add-person", *state, "--auth-user", "0", "--name", "Cy", "--root", "/srv/c")
            with self.assertRaises(AssertionError):
                run_admin("add-person", *state, "--auth-user", "9", "--name", "\x07", "--root", "/srv/c")
            with self.assertRaises(AssertionError):
                run_admin("init", "--dir", str(directory), "--public-origin", ORIGIN)
            self.assertEqual(rc.read_text(), text)

    def add_person(self, directory: Path, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = admin_module.main(["add-person", "--dir", str(directory), *argv])
        return code, out.getvalue()

    def test_a_person_in_one_command_makes_the_login_too(self) -> None:
        from zcb_auth.__main__ import main as auth_admin
        from zcb_auth.store import Store as AuthStore

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "inst"
            run_admin("init", "--dir", str(directory), "--public-origin", "https://c.example.test")
            auth_db = directory / "auth.sqlite3"

            def logins() -> list[tuple[str, str]]:
                if not auth_db.exists():
                    return []
                auth = AuthStore(str(auth_db))
                try:
                    return [(user["name"], user["role"]) for user in auth.users()]
                finally:
                    auth.close()

            for argv in (("--login", "ada", "--root", "relative/dir"), ("--login", "ada", "--name", "", "--root", "/srv/a"),
                         ("--root", "/srv/a"), ("--login", "ada", "--auth-user", "1", "--root", "/srv/a"),
                         ("--auth-user", "1", "--role", "owner", "--name", "Ada", "--root", "/srv/a"),
                         ("--auth-user", "1", "--root", "/srv/a")):
                code, said = self.add_person(directory, *argv)
                self.assertEqual((code, logins()), (2, []), (argv, said))
            code, said = self.add_person(directory, "--login", "bad name!", "--root", "/srv/a")
            self.assertEqual((code, logins()), (2, []), said)

            code, said = self.add_person(directory, "--login", "ada", "--role", "owner", "--name", "Ada L.", "--root", "/srv/work/ada")
            self.assertEqual(code, 0, said)
            self.assertEqual(said.count("otpauth://"), 1)
            self.assertIn("person 10: Ada L., login user 1, roots /srv/work/ada", said)
            self.assertEqual(logins(), [("ada", "owner")])
            store = Store(directory / "console.sqlite3")
            self.addCleanup(store.close)
            self.assertEqual((store.person(10)["auth_user_id"], store.person(10)["owner"]), (1, 1))
            self.assertEqual(store.first_owner()["id"], 10)

            code, said = self.add_person(directory, "--login", "ada", "--root", "/srv/work/ada", "--root", "/srv/shared")
            self.assertEqual((code, "otpauth://" in said, "secret" in said.lower()), (0, False, False), said)
            self.assertIn("person 10: ada, login user 1, roots /srv/work/ada, /srv/shared", said)
            self.assertEqual(logins(), [("ada", "owner")])
            code, said = self.add_person(directory, "--login", "ada", "--role", "member", "--root", "/srv/work/ada")
            self.assertEqual((code, logins()), (2, [("ada", "owner")]), said)
            code, said = self.add_person(directory, "--login", "ben", "--root", "/srv/work/ben")
            self.assertEqual((code, logins()[1], store.person(11)["owner"]), (0, ("ben", "member"), 0), said)
            self.assertIn("person 11: ben, login user 2", said)
            code, said = self.add_person(directory, "--auth-user", "2", "--name", "Ben", "--root", "/srv/work/ben")
            self.assertEqual((code, "person 11: Ben, login user 2" in said), (0, True), said)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(auth_admin(["--db", str(auth_db), "add-user", "cy", "--role", "owner"]), 0)
            code, said = self.add_person(directory, "--auth-user", "3", "--name", "Cy", "--root", "/srv/work/cy")
            self.assertEqual((code, store.person(12)["owner"], store.person(11)["owner"]), (0, 1, 0), said)

    def test_the_bot_listener_can_have_a_loopback_address_of_its_own(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "inst"
            run_admin("init", "--dir", str(directory), "--public-origin", ORIGIN, "--bot-port", "18999",
                      "--bot-host", "127.0.0.42")
            self.assertIn("site=http://127.0.0.42:18999", (directory / "keyfile").read_text(encoding="utf-8"))
            for bad in ("0.0.0.0", "192.0.2.7", "::1", "localhost", ""):
                with self.assertRaises(AssertionError, msg=bad):
                    run_admin("init", "--dir", str(Path(tmp) / f"bad{len(bad)}"), "--public-origin", ORIGIN, "--bot-host", bad)

    def test_serve_builds_the_login_module_as_the_contract_says(self) -> None:
        package = Path(admin_module.__file__).parent
        for path in package.glob("*.py"):
            for node in ast.parse(path.read_text(encoding="utf-8")).body:
                names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else \
                    [node.module or ""] if isinstance(node, ast.ImportFrom) else []
                self.assertFalse([name for name in names if name.split(".")[0] == "zcb_auth"], path.name)
        made: dict = {}

        class Auth:
            def __init__(self, db_path, **kwargs):
                made.update(db_path=db_path, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "inst"
            run_admin("init", "--dir", str(directory), "--public-origin", "http://127.0.0.1:8390", "--app-name", "测试台")
            with mock.patch.dict(sys.modules, {"zcb_auth": types.SimpleNamespace(Auth=Auth)}), \
                    mock.patch.object(admin_module, "serve", lambda config, make_auth: make_auth("the hub's end_streams") and 0):
                run_admin("serve", "--dir", str(directory), "--insecure-cookies")
        self.assertEqual(made, {"db_path": str(directory.resolve() / "auth.sqlite3"), "origin": "http://127.0.0.1:8390",
                                "app_name": "测试台", "insecure_cookies": True, "on_session_end": "the hub's end_streams",
                                "icon": "/static/icons/icon-48.png", "language": "en"})

    def test_insecure_cookies_with_an_https_origin_do_not_start(self) -> None:
        made: list = []
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "inst"
            run_admin("init", "--dir", str(directory), "--public-origin", ORIGIN)
            with mock.patch.dict(sys.modules, {"zcb_auth": types.SimpleNamespace(Auth=lambda *a, **k: made.append(k) or object())}), \
                    mock.patch.object(admin_module, "serve", lambda config, make_auth: make_auth(None) and 0):
                with self.assertRaises(AssertionError) as caught:
                    run_admin("serve", "--dir", str(directory), "--insecure-cookies")
                self.assertIn("exited 2", str(caught.exception))
                self.assertIn("--insecure-cookies is for a plain http origin", str(caught.exception))
                self.assertEqual(made, [])
                run_admin("serve", "--dir", str(directory))
        self.assertEqual([kwargs["insecure_cookies"] for kwargs in made], [False])

    def test_a_login_module_that_refuses_to_start_is_an_error_message_not_a_traceback(self) -> None:
        def refusing(db_path, **kwargs):
            raise ValueError("origin must be https")

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "inst"
            run_admin("init", "--dir", str(directory), "--public-origin", ORIGIN)
            with mock.patch.dict(sys.modules, {"zcb_auth": types.SimpleNamespace(Auth=refusing)}), \
                    mock.patch.object(admin_module, "serve", lambda config, make_auth: make_auth(None) and 0):
                with self.assertRaises(AssertionError) as caught:
                    run_admin("serve", "--dir", str(directory))
        self.assertIn("exited 2", str(caught.exception))
        self.assertIn("error: the login module does not start: origin must be https", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
