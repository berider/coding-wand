
from __future__ import annotations

import unittest
from urllib.parse import quote

from tests.helpers import Instance, LinkBot, Phone
from zcb_console import phone_api


class DirsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.instance = Instance()
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.ada = self.instance.person("Ada", 1, role="owner", roots=("/srv/work/ada", "/srv/shared"))
        self.ben = self.instance.person("Ben", 2)
        self.answer = {"allowed": True, "found": True, "dirs": ["alpha", "beta"], "cut": False}

    def bot(self) -> LinkBot:
        return LinkBot(self.app, lambda op, args: {"ok": True, "data": dict(self.answer)})

    def ask(self, phone: Phone, path: str) -> tuple[int, dict]:
        return phone.json("GET", f"/c/dirs?path={quote(path)}")

    def code(self, answer: tuple[int, dict]) -> tuple[int, str]:
        return answer[0], answer[1]["code"]

    def test_the_bot_is_asked_for_the_person(self) -> None:
        with self.bot() as bot:
            self.assertEqual(self.ask(self.ada, "/srv/work/ada/proj"),
                             (200, {"path": "/srv/work/ada/proj", "dirs": ["alpha", "beta"], "cut": False}))
            self.assertEqual(self.ask(self.ben, "/srv/work/ben")[0], 200)
            self.assertEqual(bot.asked, [
                ("dirs.list", {"path": "/srv/work/ada/proj", "roots": ["/srv/work/ada", "/srv/shared"]}),
                ("dirs.list", {"path": "/srv/work/ben", "roots": ["/srv/work/ben"]})])

    def test_a_path_that_is_not_one(self) -> None:
        with self.bot() as bot:
            for path in ("/srv/work/ada/..", "/srv/work/ada/../ben", "/srv/work/ada/proj/../../ben", "proj", "",
                         "//srv/work/ada", "/srv/work/ada/", "/srv/work/ada/./x", "/srv/work/ada/a\nb", "/srv/work/ada/x'",
                         "/srv/work/ada/" + "x" * 1000):
                self.assertEqual(self.code(self.ask(self.ada, path)), (400, "BAD_REQUEST"), path)
            self.assertEqual(self.code(self.ada.json("GET", "/c/dirs")), (400, "BAD_REQUEST"))
            self.assertEqual(bot.asked, [])

    def test_outside_the_persons_roots_the_bot_is_not_asked(self) -> None:
        with self.bot() as bot:
            for phone, path in ((self.ada, "/etc"), (self.ada, "/srv/work"), (self.ada, "/srv/work/adam"), (self.ada, "/"),
                                (self.ben, "/srv/work/ada"), (self.ben, "/srv/work/ada/proj"), (self.ben, "/srv/shared"),
                                (self.ben, "/srv/work")):
                self.assertEqual(self.code(self.ask(phone, path)), (403, "FORBIDDEN"), path)
            self.assertEqual(bot.asked, [])

    def test_what_the_bot_found(self) -> None:
        with self.bot():
            self.answer = {"allowed": False, "found": False, "dirs": [], "cut": False}
            self.assertEqual(self.code(self.ask(self.ben, "/srv/work/ben/link-to-ada")), (403, "FORBIDDEN"))
            self.answer = {"allowed": True, "found": False, "dirs": [], "cut": False}
            self.assertEqual(self.code(self.ask(self.ben, "/srv/work/ben/gone")), (404, "NOT_FOUND"))
            self.answer = {"dirs": ["alpha"]}
            self.assertEqual(self.code(self.ask(self.ben, "/srv/work/ben")), (403, "FORBIDDEN"))
            self.answer = {"allowed": True, "found": True, "dirs": "alpha", "cut": "yes"}
            self.assertEqual(self.ask(self.ben, "/srv/work/ben"), (200, {"path": "/srv/work/ben", "dirs": [], "cut": False}))

    def test_ten_thousand_names_are_cut_and_only_usable_ones_pass(self) -> None:
        with self.bot():
            self.answer = {"allowed": True, "found": True, "dirs": [f"d{n:05d}" for n in range(10_000)], "cut": False}
            status, data = self.ask(self.ada, "/srv/shared")
            self.assertEqual((status, len(data["dirs"]), data["dirs"][-1], data["cut"]), (200, phone_api.DIRS_MAX, "d00499", True))
            self.answer = {"allowed": True, "found": True, "dirs": ["ok", "中文 目录", ".git"], "cut": True}
            self.assertEqual(self.ask(self.ada, "/srv/shared")[1], {"path": "/srv/shared", "dirs": ["ok", "中文 目录", ".git"],
                                                                     "cut": True})
            self.answer = {"allowed": True, "found": True, "cut": False,
                           "dirs": ["ok", "..", ".", "", "a/b", "/etc", "line\nbreak", "quote'", "space at the end ", 7, None, ["x"],
                                    "x" * 1000, "also-ok"]}
            self.assertEqual(self.ask(self.ada, "/srv/shared")[1]["dirs"], ["ok", "also-ok"])
            for name in self.ask(self.ada, "/srv/shared")[1]["dirs"]:
                status, data = self.ada.json("POST", "/c/new", {"backend": "claude", "cwd": f"/srv/shared/{name}"})
                self.assertEqual(status, 200, data)

    def test_without_the_bot(self) -> None:
        self.assertEqual(self.code(self.ask(self.ada, "/srv/shared")), (502, "BOT_AWAY"))
        with LinkBot(self.app, lambda op, args: {"ok": False, "code": "UNKNOWN_OP", "msg": "the Bot has no such operation"}):
            self.assertEqual(self.ask(self.ada, "/srv/shared"),
                             (502, {"error": "the Bot has no such operation", "code": "BOT_ERROR"}))
        self.assertEqual(self.code(Phone(self.instance.phone_port).json("GET", "/c/dirs?path=/srv/shared")), (401, "LOGIN"))


if __name__ == "__main__":
    unittest.main()
