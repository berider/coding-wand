
from __future__ import annotations

import base64
import http.client
import json
import unittest
from typing import Any
from urllib.parse import urlencode

from tests.helpers import Instance
from zcb_console import actions
from zcb_console.chat import RECENT_FILES

SHEET = {"name": "周报/总表.png", "path": "/srv/work/ann/周报/总表.png"}
NOTES = {"path": "/srv/work/ann/notes.md"}


class ReadingTests(unittest.TestCase):
    def test_what_a_press_can_carry_is_kept_and_nothing_else(self) -> None:
        self.assertEqual(actions.turn_files([SHEET, NOTES]), [SHEET, NOTES])
        for path in ("notes.md", "", "/srv/a\nb", "/srv/a ", "/srv/a`", "/srv/a'", '/srv/a"', "/srv/" + "x" * 500, 5, None):
            self.assertEqual(actions.turn_files([{"name": "a", "path": path}]), [{"name": "a"}], path)
            self.assertEqual(actions.turn_files([{"path": path}]), [], path)
        for path in ("/srv/a  b.md", "C:\\code\\总表.png", "/srv/it's.md"):
            (kept,) = actions.turn_files([{"path": path}])
            self.assertEqual(actions.action_line("send", kept["path"])[1], f"/bot send {path}")

    def test_a_field_of_another_shape_is_nothing(self) -> None:
        for value in (None, "x", 5, {"name": "a"}, [], [None, "a", []], [{"name": ""}], [{"name": "x" * 301}]):
            self.assertEqual(actions.turn_files(value), [], value)
        self.assertEqual(len(actions.turn_files([NOTES] * 500)), actions.MAX_TURN_FILES)


class TurnFilesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.inst = Instance()
        self.addCleanup(self.inst.close)
        self.ann = self.inst.person("Ann", 1, role="owner")
        self.conv = self.ann.new("/srv/work/ann", title="proj")["id"]

    def post(self, topic: str, content: str, files: Any = None) -> int:
        email, key = self.inst.bot_key()
        form = {"type": "stream", "to": "1", "topic": topic, "content": content}
        if files is not None:
            form["files"] = files if isinstance(files, str) else json.dumps(files, ensure_ascii=False)
        conn = http.client.HTTPConnection("127.0.0.1", self.inst.bot_port, timeout=10)
        self.addCleanup(conn.close)
        conn.request("POST", "/api/v1/messages", body=urlencode(form), headers={
            "Authorization": "Basic " + base64.b64encode(f"{email}:{key}".encode()).decode(),
            "Content-Type": "application/x-www-form-urlencoded"})
        response = conn.getresponse()
        data = json.loads(response.read())
        self.assertEqual(response.status, 200, data)
        return data["id"]

    def view(self, phone, conversation: int, message: int) -> dict[str, Any]:
        return next(one for one in phone.messages(conversation) if one["id"] == message)

    def offered(self, phone, conversation: int) -> Any:
        status, data = phone.json("GET", f"/c/buttons?conversation={conversation}")
        self.assertEqual(status, 200, data)
        return next((row["files"] for row in data["builtin"] if row["name"] == "send"), None)

    def test_the_owner_is_given_them_with_the_message_and_as_a_list(self) -> None:
        self.assertEqual(self.offered(self.ann, self.conv), [])
        message = self.post("proj", "写好了。\n\n本轮新建文件：`周报/总表.png`", [SHEET, NOTES])
        self.assertEqual(self.view(self.ann, self.conv, message)["files"], [SHEET, NOTES])
        plain = self.post("proj", "没有文件。")
        self.assertNotIn("files", self.view(self.ann, self.conv, plain))
        self.assertEqual(self.offered(self.ann, self.conv), [SHEET["path"], NOTES["path"]])
        self.post("proj", "再来", [{"name": "b.md", "path": "/srv/work/ann/b.md"}, {"name": "gone.md"}, NOTES])
        self.assertEqual(self.offered(self.ann, self.conv), ["/srv/work/ann/b.md", NOTES["path"], SHEET["path"]])
        status, _ = self.ann.json("POST", "/c/action", {"conversation": self.conv, "action": "send", "args": SHEET["path"]})
        self.assertEqual(status, 200)
        self.assertEqual(self.inst.app.store.all("SELECT content FROM messages ORDER BY id DESC LIMIT 1"),
                         [{"content": f"/bot send {SHEET['path']}"}])

    def test_an_edit_of_the_message_keeps_them(self) -> None:
        message = self.post("proj", "一", [SHEET])
        self.inst.app.chat.bot_edit(message, "二")
        view = self.view(self.ann, self.conv, message)
        self.assertEqual((view["content"], view["files"]), ("二", [SHEET]))

    def test_the_list_is_bounded_and_another_conversations_files_are_not_in_it(self) -> None:
        other = self.ann.new("/srv/work/ann", title="other")["id"]
        self.post("other", "别处", [{"path": "/srv/work/ann/other.md"}])
        self.post("proj", "多", [{"path": f"/srv/work/ann/{number}.md"} for number in range(RECENT_FILES + 20)])
        self.assertEqual(self.offered(self.ann, self.conv), [f"/srv/work/ann/{number}.md" for number in range(RECENT_FILES)])
        self.assertEqual(self.offered(self.ann, other), ["/srv/work/ann/other.md"])

    def test_a_member_is_shown_neither(self) -> None:
        ben = self.inst.person("Ben", 2)
        conversation = ben.new("/srv/work/ben", title="ben")["id"]
        message = self.post(self.inst.topic(conversation), "写好了", [{"name": "a.md", "path": "/srv/work/ben/a.md"}])
        self.assertNotIn("files", self.view(ben, conversation, message))
        self.assertIsNone(self.offered(ben, conversation))

    def test_a_field_nobody_can_read_never_costs_the_answer(self) -> None:
        for files in ("[", '{"a": 1}', "5", "[[]]", "[" * 2000):
            message = self.post("proj", "答复", files)
            self.assertNotIn("files", self.view(self.ann, self.conv, message), files)

    def test_a_notice_keeps_none(self) -> None:
        message = self.post("nobody's topic", "通知", [SHEET])
        self.assertIsNone(self.inst.app.store.message(message)["files"])


if __name__ == "__main__":
    unittest.main()
