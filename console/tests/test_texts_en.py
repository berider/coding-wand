
from __future__ import annotations

import contextlib
import io
import json
import re
import string
import tempfile
import unittest
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import zcb_auth
import zcb_auth.texts_en
import zcb_console.texts_en
from tests import test_asks, test_tell_card, test_workers
from tests.helpers import ORIGIN, Instance, run_admin
from zcb_auth import Auth, texts as auth_texts
from zcb_auth.__main__ import main as auth_main
from zcb_console import texts
from zcb_console.config import Config, ConfigError
from zcb_console.server import busy_answer
from zcb_console.store import Store

from .test_auth import Browser

CHINESE = re.compile(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]")
CHINESE_ON_PURPOSE = {"BAD_FORK_TITLE"}


def placeholders(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name is not None}


def flat(table: dict) -> dict[str, str]:
    out = {}
    for name, value in table.items():
        if isinstance(value, dict):
            for key, inner in value.items():
                for i, text in enumerate(inner if isinstance(inner, tuple) else (inner,)):
                    out[f"{name}[{key}][{i}]"] = text
        else:
            out[name] = value
    return out


def js_table(source: str, name: str) -> dict[str, str]:
    body = source[source.index(f"const {name} = {{"):]
    body = body[:body.index("\n};")]
    return dict(re.findall(r'^  ([A-Za-z]+): "((?:[^"\\]|\\.)*)",$', body, re.MULTILINE))


class Tables(unittest.TestCase):
    def check(self, zh: dict, en: dict) -> None:
        zh, en = flat(zh), flat(en)
        self.assertEqual(sorted(zh), sorted(en), "the same names")
        for name, text in en.items():
            with self.subTest(name=name):
                self.assertIsInstance(text, str)
                self.assertEqual(placeholders(text), placeholders(zh[name]), "the same placeholders")
                self.assertEqual(bool(text.strip()), bool(zh[name].strip()), "empty where the Chinese is")
                if name.split("[")[0] not in CHINESE_ON_PURPOSE:
                    self.assertIsNone(CHINESE.search(text), f"Chinese left in {text!r}")

    def test_the_services_two_tables_are_alike(self) -> None:
        self.assertGreater(len(flat(texts.table("zh"))), 100)
        self.check(texts.table("zh"), texts.table("en"))
        extra = {name for name in vars(zcb_console.texts_en) if name.isupper()} - set(texts.table("zh"))
        self.assertEqual(extra, set())

    def test_the_login_modules_two_tables_are_alike(self) -> None:
        self.check(auth_texts.table("zh"), auth_texts.table("en"))
        extra = {name for name in vars(zcb_auth.texts_en) if name.isupper()} - set(auth_texts.table("zh"))
        self.assertEqual(extra, set())
        for name, text in flat(auth_texts.table("en")).items():
            self.assertNotIn("enrol", text.lower(), name)

    def test_the_login_pages_two_tables_are_alike(self) -> None:
        source = (Path(zcb_auth.__file__).parent / "static" / "texts.js").read_text(encoding="utf-8")
        zh, en = js_table(source, "ZH"), js_table(source, "EN")
        self.assertGreater(len(zh), 30)
        self.assertEqual(len(zh), source[source.index("const ZH"):source.index("const EN")].count('",\n'))
        self.check(zh, en)

    def test_a_release_code_is_refused_in_the_login_modules_words_in_both(self) -> None:
        for language in texts.LANGUAGES:
            self.assertEqual(texts.table(language)["CODE_WRONG"], auth_texts.table(language)["BAD_CODE"])
            self.assertEqual(texts.table(language)["CODE_LOCKED"], auth_texts.table(language)["LOCKED"])

    def test_use_switches_and_switches_back(self) -> None:
        self.addCleanup(texts.use, "zh")
        texts.use("en")
        self.assertEqual((texts.LANGUAGE, texts.NOT_FOUND, texts.BUTTONS["stop"][0]), ("en", "No such address", "Stop"))
        self.assertIn(b'"error": "The server is busy', busy_answer())
        texts.use("zh")
        self.assertEqual((texts.LANGUAGE, texts.NOT_FOUND, texts.BUTTONS["stop"][0]), ("zh", "没有这个地址", "停止"))
        with self.assertRaises(ValueError):
            texts.use("fr")
        self.assertEqual(texts.LANGUAGE, "zh")


class Setting(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="zcbc-lang-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_init_makes_an_english_instance_unless_told_otherwise_and_names_it_and_machine_one_in_it(self) -> None:
        for args, language, machine, name in (((), "en", "local", "Wand"), (("--language", "zh"), "zh", "本机", "我的魔杖"),
                                              (("--language", "en"), "en", "local", "Wand"),
                                              (("--app-name", "Workbench"), "en", "local", "Workbench")):
            directory = self.root / f"i{len(list(self.root.iterdir()))}"
            run_admin("init", "--dir", str(directory), "--public-origin", ORIGIN, *args)
            self.assertEqual(json.loads((directory / "config.json").read_text())["language"], language)
            self.assertEqual(Config.load(directory).language, language)
            self.assertEqual(Config.load(directory).app_name, name)
            store = Store(directory / "console.sqlite3")
            self.addCleanup(store.close)
            self.assertEqual(store.one("SELECT name FROM machines WHERE id = 1")["name"], machine)
        self.assertEqual(texts.LANGUAGE, "zh", "init leaves the process's language alone")

    def test_a_file_without_the_setting_is_chinese_and_a_language_nobody_knows_stops_the_start(self) -> None:
        directory = self.root / "old"
        run_admin("init", "--dir", str(directory), "--public-origin", ORIGIN)
        path = directory / "config.json"
        data = json.loads(path.read_text())
        del data["language"]
        path.write_text(json.dumps(data))
        self.assertEqual(Config.load(directory).language, "zh")
        data["language"] = "fr"
        path.write_text(json.dumps(data))
        with self.assertRaisesRegex(ConfigError, "language"):
            Config.load(directory)


class EnglishInstance(unittest.TestCase):
    def setUp(self) -> None:
        self.addCleanup(texts.use, "zh")
        self.instance = Instance(language="en")
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.ada = self.instance.person("Ada", 1, role="owner")

    def test_me_says_the_language_and_the_refusals_are_english(self) -> None:
        status, me = self.ada.json("GET", "/c/me")
        self.assertEqual((status, me["app"]["language"]), (200, "en"))
        self.assertEqual(self.ada.json("GET", "/c/nowhere"), (404, {"error": "No such address", "code": "NOT_FOUND"}))
        status, answer = self.ada.json("POST", "/c/new", {"backend": "nobody", "cwd": "/srv/work/ada"})
        self.assertEqual((status, answer["error"]), (400, "No such backend"))

    def test_the_buttons_and_the_titles_the_service_makes_are_english(self) -> None:
        conversation = self.ada.new("/srv/work/ada")["id"]
        rows = {row["name"]: row for row in self.ada.json("GET", f"/c/buttons?conversation={conversation}")[1]["builtin"]}
        self.assertEqual((rows["stop"]["label"], rows["model"]["hint"]),
                         ("Stop", "a model's name, or auto; leave empty to see the list"))
        self.app.chat.bot_send("CLI version changes", "Claude Code 2.1.353 → 2.1.354")
        titles = [view["title"] for view in self.ada.json("GET", "/c/conversations")[1]["conversations"]]
        self.assertEqual(sorted(titles), ["Bot news", "ada"])
        self.assertEqual(self.app.store.one("SELECT name FROM machines WHERE id = 1")["name"], "local")

    def test_the_tab_and_the_home_screen_have_the_instances_own_name(self) -> None:
        from zcb_console.server import static_file
        for language, name, title, short in (("en", "Wand", "Wand", "Wand"), ("zh", "我的魔杖", "我的魔杖", "魔杖"),
                                             ("en", 'Tom & "Ann"', "Tom &amp; &quot;Ann&quot;", 'Tom & "Ann"'),
                                             ("zh", "工作台", "工作台", "工作台")):
            config = self.app.config
            app = SimpleNamespace(static_dir=config.static_dir, config=SimpleNamespace(language=language, app_name=name))
            page = static_file(app, "index.html").body.decode("utf-8")
            self.assertIn(f"<title>{title}</title>", page)
            manifest = json.loads(static_file(app, "manifest.webmanifest").body)
            self.assertEqual((manifest["name"], manifest["short_name"], manifest["lang"]),
                             (name, short, "en" if language == "en" else "zh-CN"))
            if language == "en":
                self.assertIsNone(CHINESE.search(page))

    def test_a_chinese_instance_says_chinese(self) -> None:
        other = Instance()
        self.addCleanup(other.close)
        ben = other.person("Ben", 2)
        self.assertEqual(ben.json("GET", "/c/me")[1]["app"]["language"], "zh")
        self.assertEqual(ben.json("GET", "/c/nowhere")[1]["error"], "没有这个地址")


class LoginModule(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="zcb-auth-lang-")
        self.addCleanup(tmp.cleanup)
        self.db = str(Path(tmp.name) / "auth.db")
        self.addCleanup(auth_texts.use, "zh")

    def auth(self, **options) -> Auth:
        auth = Auth(self.db, origin=ORIGIN, app_name="Wand", **options)
        self.addCleanup(auth.close)
        return auth

    def cli(self, *argv: str) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            auth_main(["--db", self.db, *argv])
        return out.getvalue()

    def test_the_pages_and_the_answers_are_in_the_instances_language(self) -> None:
        for language, lang, refused, noscript in (("en", "en", "This device isn't set up yet", "needs JavaScript."),
                                                  ("zh", "zh-CN", "这台设备还没有登记", "需要 JavaScript")):
            browser = Browser(self.auth(language=language))
            page = browser.get("/auth/").body.decode("utf-8")
            self.assertIn(f'<html lang="{lang}">', page)
            self.assertNotIn("{{", page)
            enroll = browser.get("/auth/enroll").body.decode("utf-8")
            self.assertIn(noscript, enroll)
            self.assertIn(refused, json.loads(browser.get("/auth/state").body)["error"])

    def test_the_command_line_speaks_the_stored_language_or_the_one_it_is_given(self) -> None:
        self.assertIn("Added ada (owner).", self.cli("--language", "en", "add-user", "ada", "--role", "owner"))
        self.assertEqual(auth_texts.LANGUAGE, "zh", "the process's language is left as it was")
        self.assertIn("编号  名字", self.cli("list-users"))
        self.auth(language="en")
        auth_texts.use("zh")
        self.assertIn("id  name  role", self.cli("list-users"))
        self.assertIn("编号  名字", self.cli("--language", "zh", "list-users"))
        self.assertIn("(person added)", self.cli("audit"))


def english(instance_class):
    return partial(instance_class, language="en")


class EnglishServiceChineseCards(test_asks.AskTests):

    def setUp(self) -> None:
        self.addCleanup(texts.use, "zh")
        patch = mock.patch.object(test_asks, "Instance", english(Instance))
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()
        self.assertEqual(self.app.config.language, "en")


class EnglishServiceTellCards(test_tell_card.TellInTheServiceTests):
    def setUp(self) -> None:
        self.addCleanup(texts.use, "zh")
        patch = mock.patch.object(test_tell_card, "Instance", english(Instance))
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()
        self.assertEqual(self.instance.config.language, "en")


class EnglishServiceWorkerCards(test_workers.ConversationTests):
    def setUp(self) -> None:
        self.addCleanup(texts.use, "zh")
        patch = mock.patch.object(test_workers, "Instance", english(Instance))
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()
        self.assertEqual(self.app.config.language, "en")

    def test_a_card_for_nobodys_topic_and_one_in_a_topic_the_bot_wrote_into_stay_notices(self) -> None:
        self.skipTest("names the service's own Chinese title")


if __name__ == "__main__":
    unittest.main()
