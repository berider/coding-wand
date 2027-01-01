
from __future__ import annotations

import json
import logging
import os
import tempfile
import unittest
from pathlib import Path

from tests.helpers import BotQueue, Instance
from zcb_console.buttons import MAX_FILE_BYTES, ButtonsError, CustomButtons, check

GOOD = [
    {"label": "跑测试", "text": "把测试跑一遍，失败的逐条说明原因。"},
    {"label": "上下文", "text": "/context", "backends": ["claude", "antigravity"]},
    {"label": "状态", "text": "/bot status", "confirm": True},
    {"label": "两行", "text": "第一行\n第二行", "backends": ["codex"]},
]


class CheckTests(unittest.TestCase):
    def test_a_good_file_and_what_is_filled_in(self) -> None:
        rows = check(GOOD)
        self.assertEqual(rows[0], {"label": "跑测试", "text": GOOD[0]["text"], "confirm": False,
                                   "backends": ["claude", "codex", "antigravity"]})
        self.assertEqual((rows[1]["backends"], rows[2]["confirm"], rows[3]["text"]),
                         (["claude", "antigravity"], True, "第一行\n第二行"))
        self.assertEqual(check([]), [])
        self.assertEqual(len(check([{"label": "x" * 20, "text": "y" * 4000}] * 40)), 40)
        self.assertEqual(check([{"label": " 留白 ", "text": "a\r\nb"}])[0], {
            "label": "留白", "text": "a\nb", "confirm": False, "backends": ["claude", "codex", "antigravity"]})
        self.assertEqual(check([{"label": "👩‍💻 写", "text": "写代码 👩‍💻"}])[0]["label"], "👩‍💻 写")

    def test_one_entry_that_does_not_pass_fails_the_file_and_is_named(self) -> None:
        ok = {"label": "好的", "text": "好"}
        for data, why in (
                ({"label": "x", "text": "y"}, "must be a JSON list"),
                ("buttons", "must be a JSON list"),
                ([ok] * 41, "41 buttons; at most 40"),
                ([ok, "text"], "entry 2: not an object"),
                ([ok, {**ok, "backend": ["claude"]}], "entry 2: unknown key(s) backend"),
                ([{**ok, "run\nfake log line": 1}], "entry 1: unknown key(s) run?fake?log?line"),
                ([{"text": "y"}], "entry 1: label"),
                ([ok, ok, {**ok, "label": ""}], "entry 3: label"),
                ([{**ok, "label": "   "}], "entry 1: label"),
                ([{**ok, "label": "x" * 21}], "entry 1: label"),
                ([{**ok, "label": "两\n行"}], "entry 1: label"),
                ([{**ok, "label": "a\u2028b"}], "entry 1: label"),
                ([{**ok, "label": 5}], "entry 1: label"),
                ([{"label": "x"}], "entry 1: text must be a string"),
                ([{**ok, "text": ["a"]}], "entry 1: text must be a string"),
                ([{**ok, "text": " \n "}], "entry 1: text must be 1 to 4000"),
                ([{**ok, "text": "y" * 4001}], "entry 1: text must be 1 to 4000"),
                ([{**ok, "text": "响铃\x07"}], "entry 1: text must hold no control"),
                ([{**ok, "text": "a\tb"}], "entry 1: text must hold no control"),
                ([{**ok, "text": "a\rb"}], "entry 1: text must hold no control"),
                ([{**ok, "text": "a\x1b[2Jb"}], "entry 1: text must hold no control"),
                ([{**ok, "text": "half \ud83d"}], "entry 1: text must hold no control"),
                ([{**ok, "confirm": "yes"}], "entry 1: confirm"),
                ([{**ok, "confirm": 1}], "entry 1: confirm"),
                ([{**ok, "backends": "claude"}], "entry 1: backends"),
                ([{**ok, "backends": []}], "entry 1: backends"),
                ([{**ok, "backends": ["claude", "gpt"]}], "entry 1: backends"),
                ([{**ok, "backends": [["claude"]]}], "entry 1: backends")):
            with self.assertRaises(ButtonsError) as caught:
                check(data)
            self.assertIn(why, str(caught.exception), data if len(str(data)) < 200 else why)
            self.assertNotIn("好", str(caught.exception))
            self.assertNotIn("\n", str(caught.exception))


class FileTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="zcbb-")
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "buttons.json"
        self.buttons = CustomButtons(self.path)
        self.tick = 0

    def write(self, data, raw: bytes | None = None) -> None:
        self.path.write_bytes(raw if raw is not None else json.dumps(data, ensure_ascii=False).encode("utf-8"))
        self.tick += 1
        os.utime(self.path, ns=(10**18 + self.tick, 10**18 + self.tick))

    def test_no_file_is_no_buttons_and_no_complaint(self) -> None:
        with self.assertNoLogs("zcb_console", logging.WARNING):
            self.assertEqual(self.buttons.rows(), [])
            self.assertEqual(self.buttons.for_conversation("claude", owner=True), [])

    def test_read_when_asked_and_again_when_the_file_changed(self) -> None:
        self.write(GOOD)
        self.assertEqual([row["label"] for row in self.buttons.rows()], ["跑测试", "上下文", "状态", "两行"])
        reads = []
        original = self.buttons._read
        self.buttons._read = lambda: reads.append(1) or original()
        self.buttons.rows()
        self.buttons.rows()
        self.assertEqual(reads, [])
        self.write(GOOD[:1])
        self.assertEqual([row["label"] for row in self.buttons.rows()], ["跑测试"])
        self.assertEqual(reads, [1])
        self.path.unlink()
        self.assertEqual(self.buttons.rows(), [])
        self.write(GOOD[:2])
        self.assertEqual(len(self.buttons.rows()), 2)

    def test_a_file_that_does_not_pass_gives_none_and_one_line_in_the_log(self) -> None:
        self.write(GOOD)
        self.assertEqual(len(self.buttons.rows()), 4)
        self.write(GOOD + [{"label": "坏的", "text": "秘密的提示词", "backends": ["gpt"]}])
        with self.assertLogs("zcb_console", logging.WARNING) as logs:
            self.assertEqual(self.buttons.rows(), [])
        self.assertEqual(len(logs.output), 1)
        self.assertIn("buttons.json gives no custom buttons: entry 5: backends", logs.output[0])
        self.assertNotIn("秘密", logs.output[0])
        with self.assertNoLogs("zcb_console", logging.WARNING):
            self.assertEqual(self.buttons.rows(), [])
            self.assertEqual(self.buttons.for_conversation("claude", owner=True), [])
        self.write(GOOD)
        self.assertEqual(len(self.buttons.rows()), 4)

    def test_whatever_is_in_its_place_never_raises(self) -> None:
        for raw, why in ((b"{not json", "not valid JSON"), (b"\xff\xfe\x00", "not valid JSON"), (b"", "not valid JSON"),
                         (b"[" * 100000, "nested too deep"), (b"null", "must be a JSON list"),
                         (b"[" + b" " * MAX_FILE_BYTES + b"]", "larger than")):
            self.write(None, raw)
            with self.assertLogs("zcb_console", logging.WARNING) as logs:
                self.assertEqual(self.buttons.rows(), [], raw[:20])
            self.assertIn(why, logs.output[0], raw[:20])
        self.path.unlink()
        self.path.mkdir()
        with self.assertLogs("zcb_console", logging.WARNING) as logs:
            self.assertEqual(self.buttons.rows(), [])
        self.assertIn("IsADirectoryError", logs.output[0])

    def test_by_backend_and_a_command_of_the_owners_only_for_the_owner(self) -> None:
        self.write(GOOD)
        def labels(backend, owner):
            return [row["label"] for row in self.buttons.for_conversation(backend, owner=owner)]

        self.assertEqual(labels("claude", True), ["跑测试", "上下文", "状态"])
        self.assertEqual(labels("codex", True), ["跑测试", "状态", "两行"])
        self.assertEqual(labels("antigravity", False), ["跑测试", "上下文"])
        self.assertEqual(labels("codex", False), ["跑测试", "两行"])
        self.assertEqual(labels(None, True), [])
        self.assertEqual(self.buttons.for_conversation("codex", owner=True)[1],
                         {"label": "状态", "text": "/bot status", "confirm": True})

    def test_a_member_is_shown_what_the_buttons_table_lets_him_type(self) -> None:
        his = ["把测试跑一遍", "/bot stop", "/zcb stop", "/stop", "  /ZCB  Diff -1", "/context", "/compact 只留结论", "/cost", "/clear",
               "/permission manual", "/bot permission auto", "说一下 /bot find 是做什么的", "第一行\n/bot find x",
               "/srv/work/usage 里有什么", "/usage-credits"]
        owners = ["/bot status", "/status", "/usage", "/USAGE", "/find 密码", "  /ZCB find 密码", "/bot restart", "/restart",
                  "/new claude /srv/work/x", "/bot rename 别的", "/bot", "/bot nosuch", "/bot /find x",
                  "/zcb status"]
        mixed = [text for pair in zip(his, owners) for text in pair] + his[len(owners):]
        self.assertEqual(sorted(mixed), sorted(his + owners))
        with self.assertNoLogs("zcb_console", logging.WARNING):
            self.write([{"label": f"按钮 {number}", "text": text} for number, text in enumerate(mixed)])
            shown = [row["text"] for row in self.buttons.for_conversation("claude", owner=False)]
            everything = [row["text"] for row in self.buttons.for_conversation("claude", owner=True)]
        self.assertEqual(shown, [text for text in mixed if text in his])
        self.assertEqual(everything, mixed)


class RouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.instance = Instance()
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.ada = self.instance.person("Ada", 1, role="owner")
        self.ben = self.instance.person("Ben", 2)
        self.bot = BotQueue(self.app)
        self.file = self.instance.dir / "buttons.json"

    def custom(self, phone, cid: int) -> list[dict]:
        status, data = phone.json("GET", f"/c/buttons?conversation={cid}")
        self.assertEqual(status, 200, data)
        return data["custom"]

    def test_the_file_is_in_the_instance_directory_and_needs_no_restart(self) -> None:
        self.assertEqual(self.app.buttons.path, self.app.config.dir / "buttons.json")
        hers = self.ada.new("/srv/work/ada", backend="claude")["id"]
        his = self.ben.new("/srv/work/ben", backend="codex")["id"]
        self.assertEqual((self.custom(self.ada, hers), self.custom(self.ben, his)), ([], []))
        self.file.write_text(json.dumps(GOOD, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(self.custom(self.ada, hers), [
            {"label": "跑测试", "text": GOOD[0]["text"], "confirm": False},
            {"label": "上下文", "text": "/context", "confirm": False},
            {"label": "状态", "text": "/bot status", "confirm": True}])
        self.assertEqual([row["label"] for row in self.custom(self.ben, his)], ["跑测试", "两行"])
        self.file.write_text("[{\"label\": \"x\"}]", encoding="utf-8")
        with self.assertLogs("zcb_console", logging.WARNING):
            status, data = self.ada.json("GET", f"/c/buttons?conversation={hers}")
        self.assertEqual((status, data["custom"], data["builtin"][0]["name"]), (200, [], "stop"))

    def test_a_button_is_sent_like_anything_typed_and_has_no_right_that_typing_has_not(self) -> None:
        self.file.write_text(json.dumps(GOOD + [{"label": "重启", "text": "/bot restart"},
                                                {"label": "找", "text": "  /ZCB find 密码"}], ensure_ascii=False),
                             encoding="utf-8")
        hers = self.ada.new("/srv/work/ada", backend="codex")["id"]
        his = self.ben.new("/srv/work/ben", backend="codex")["id"]
        self.bot.messages()
        for row in self.custom(self.ada, hers)[:3]:
            status, data = self.ada.send(hers, row["text"])
            self.assertEqual(status, 200, row)
        self.assertEqual([content for _, content in self.bot.lines()],
                         [GOOD[0]["text"], "/bot status", "第一行\n第二行"])
        self.assertEqual({(m["kind"], m["action"]) for m in self.ada.messages(hers)[1:]}, {("", None)})
        self.assertEqual(self.ada.send(hers, "/bot restart")[1]["code"], "REVERIFY")
        self.assertEqual([row["label"] for row in self.custom(self.ben, his)], ["跑测试", "两行"])
        for text in ("/bot restart", "  /ZCB find 密码", "/find 密码", "/usage"):
            status, data = self.ben.send(his, text)
            self.assertEqual((status, data["code"]), (403, "FORBIDDEN"), text)
        self.assertEqual(self.bot.lines(), [])
        self.assertEqual(self.ben.send(his, "/bot stop")[0], 200)
        self.assertEqual(self.bot.lines(), [(self.instance.topic(his), "/bot stop")])

    def test_a_member_is_shown_a_button_exactly_when_they_may_send_its_text(self) -> None:
        file = [{"label": f"按钮 {number}", "text": text} for number, text in enumerate((
            "把测试跑一遍", "/bot stop", "/bot status", "/stop", "/usage", "/context", "/find 密码", "/cost", "/bot",
            "/bot nosuch", "/new claude /srv/work/ben", "/bot diff -1", "  /ZCB  Sessions claude", "/permission manual",
            "/bot restart", "/compact 只留结论", "/Rename 别的", "/bot /find x"))]
        self.file.write_text(json.dumps(file, ensure_ascii=False), encoding="utf-8")
        his = self.ben.new("/srv/work/ben", backend="claude")["id"]
        hers = self.ada.new("/srv/work/ada", backend="claude")["id"]
        self.bot.messages()
        shown = [row["text"] for row in self.custom(self.ben, his)]
        refused = []
        for row in file:
            status, data = self.ben.send(his, row["text"])
            self.assertIn((status, data.get("code")), ((200, None), (403, "FORBIDDEN"), (403, "REVERIFY")), row)
            if data.get("code") == "FORBIDDEN":
                refused.append(row["text"])
        self.assertEqual(shown, [row["text"] for row in file if row["text"] not in refused])
        self.assertEqual(refused, ["/bot status", "/usage", "/find 密码", "/bot", "/bot nosuch", "/new claude /srv/work/ben",
                                   "  /ZCB  Sessions claude", "/bot restart", "/Rename 别的", "/bot /find x"])
        self.assertIn("/permission manual", shown)
        self.assertEqual([row["text"] for row in self.custom(self.ada, hers)], [row["text"] for row in file])


if __name__ == "__main__":
    unittest.main()
