
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import EventStream, Instance
from zcb_console import chat
from zcb_console.store import Store


class PinTests(unittest.TestCase):
    def setUp(self) -> None:
        self.instance = Instance()
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.auth = self.instance.auth
        self.ada = self.instance.person("Ada", 1, role="owner", roots=("/srv/work/ada",))
        self.ben = self.instance.person("Ben", 2)
        self.one = self.ada.new("/srv/work/ada", title="甲")["id"]
        self.two = self.ada.new("/srv/work/ada", title="乙")["id"]
        self.his = self.ben.new("/srv/work/ben", title="甲")["id"]

    def pin(self, phone, conversation, pinned=True):
        return phone.json("POST", "/c/pin", {"conversation": conversation, "pinned": pinned})

    def view(self, phone, conversation, archived=""):
        rows = phone.json("GET", f"/c/conversations{archived}")[1]["conversations"]
        return next(row for row in rows if row["id"] == conversation)

    def code(self, answer):
        return answer[0], answer[1]["code"]

    def test_pin_and_take_it_off(self) -> None:
        self.assertEqual((self.view(self.ada, self.one)["pinned"], self.view(self.ada, self.one)["pinned_ts"]), (False, None))
        stream = EventStream(self.ada)
        self.addCleanup(stream.close)
        status, data = self.pin(self.ada, self.one)
        self.assertEqual((status, data["conversation"]["id"], data["conversation"]["pinned"]), (200, self.one, True))
        self.assertIsInstance(data["conversation"]["pinned_ts"], float)
        self.assertEqual(stream.until("conversation"), data["conversation"])
        self.assertEqual(self.auth.audits[-1], (1, "pin", f"conversation={self.one} pinned=1", "127.0.0.1"))
        self.assertEqual(self.view(self.ada, self.one), data["conversation"])
        self.assertEqual(self.view(self.ada, self.two)["pinned"], False)
        self.assertEqual(self.pin(self.ada, self.one)[1], data)
        later = self.pin(self.ada, self.two)[1]["conversation"]
        self.assertGreater(later["pinned_ts"], data["conversation"]["pinned_ts"])
        self.assertEqual([c["id"] for c in self.ada.json("GET", "/c/conversations")[1]["conversations"]],
                         [self.two, self.one])
        status, data = self.pin(self.ada, self.one, False)
        self.assertEqual((status, data["conversation"]["pinned"], data["conversation"]["pinned_ts"]), (200, False, None))
        self.assertEqual(stream.until("conversation")["id"], self.two)
        self.assertEqual(stream.until("conversation"), data["conversation"])
        self.assertEqual(self.auth.audits[-1], (1, "pin", f"conversation={self.one} pinned=0", "127.0.0.1"))

    def test_one_persons_own_only(self) -> None:
        self.assertEqual(self.code(self.pin(self.ben, self.one)), (404, "NOT_FOUND"))
        self.assertEqual(self.view(self.ada, self.one)["pinned"], False)
        self.assertEqual(self.pin(self.ada, self.one)[0], 200)
        self.assertEqual(self.code(self.pin(self.ben, self.one, False)), (404, "NOT_FOUND"))
        self.assertEqual(self.view(self.ada, self.one)["pinned"], True)
        self.assertEqual(self.view(self.ben, self.his)["pinned"], False)

    def test_at_most_so_many_each(self) -> None:
        with mock.patch.object(chat, "MAX_PINNED", 2):
            third = self.ada.new("/srv/work/ada", title="丙")["id"]
            self.assertEqual(self.pin(self.ada, self.one)[0], 200)
            self.assertEqual(self.pin(self.ada, self.two)[0], 200)
            status, data = self.pin(self.ada, third)
            self.assertEqual((status, data["code"]), (409, "PIN_LIMIT"))
            self.assertIn("2", data["error"])
            self.assertEqual(self.view(self.ada, third)["pinned"], False)
            self.assertEqual(self.pin(self.ada, self.one)[0], 200)
            self.assertEqual(self.pin(self.ben, self.his)[0], 200)
            self.assertEqual(self.pin(self.ada, self.two, False)[0], 200)
            self.assertEqual(self.pin(self.ada, third)[0], 200)
        self.assertEqual(chat.MAX_PINNED, 30)

    def test_the_archive_takes_the_pin_off(self) -> None:
        self.assertEqual(self.pin(self.ada, self.one)[0], 200)
        status, data = self.ada.json("POST", "/c/archive", {"conversation": self.one, "archived": True})
        self.assertEqual((status, data["conversation"]["archived"], data["conversation"]["pinned"]), (200, True, False))
        self.assertEqual(self.code(self.pin(self.ada, self.one)), (409, "ARCHIVED"))
        self.assertEqual(self.pin(self.ada, self.one, False)[0], 200)
        status, data = self.ada.json("POST", "/c/archive", {"conversation": self.one, "archived": False})
        self.assertEqual((status, data["conversation"]["pinned"]), (200, False))
        self.assertEqual(self.pin(self.ada, self.two)[0], 200)
        self.ada.json("POST", "/c/archive", {"conversation": self.one, "archived": True})
        self.ada.json("POST", "/c/archive", {"conversation": self.one, "archived": False})
        self.assertEqual(self.view(self.ada, self.two)["pinned"], True)

    def test_refusals(self) -> None:
        for pinned in ("true", 1, 0, None, [True]):
            self.assertEqual(self.code(self.pin(self.ada, self.one, pinned)), (400, "BAD_REQUEST"), pinned)
        self.assertEqual(self.code(self.ada.json("POST", "/c/pin", {"conversation": self.one})), (400, "BAD_REQUEST"))
        for conversation in ("1", None, True, 0, -1):
            self.assertEqual(self.code(self.pin(self.ada, conversation)), (400, "BAD_REQUEST"), conversation)
        self.assertEqual(self.code(self.pin(self.ada, 999)), (404, "NOT_FOUND"))
        self.assertEqual(self.code(self.ada.json("POST", "/c/pin", {"conversation": self.one, "pinned": True}, xzcb=False)),
                         (403, "BAD_ORIGIN"))
        self.assertEqual(self.code(self.ada.json("GET", f"/c/pin?conversation={self.one}&pinned=true")),
                         (405, "METHOD_NOT_ALLOWED"))
        self.assertEqual(self.view(self.ada, self.one)["pinned"], False)

    def test_the_notices_can_be_pinned(self) -> None:
        self.app.chat.bot_send("CLI 版本变化", "claude 9.9.9")
        notices = next(c for c in self.ada.json("GET", "/c/conversations")[1]["conversations"] if c["backend"] is None)
        status, data = self.pin(self.ada, notices["id"])
        self.assertEqual((status, data["conversation"]["pinned"]), (200, True))


class OldFileTests(unittest.TestCase):
    def test_a_file_made_before_these_columns_gets_them(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zcbc-") as tmp:
            path = Path(tmp) / "console.sqlite3"
            store = Store(path)
            store.close()
            db = sqlite3.connect(path)
            db.execute("ALTER TABLE conversations DROP COLUMN pinned")
            db.execute("DROP INDEX messages_away")
            db.execute("ALTER TABLE messages DROP COLUMN away")
            db.execute("INSERT INTO messages(conversation_id, topic, topic_key, sender_id, content, ts) "
                       "VALUES (1, 'old', 'old', 10, 'said before', 1)")
            db.execute("INSERT INTO conversations(user_id, title, title_key, topic, topic_key, created, last_ts) "
                       "VALUES (10, 'old', 'old', 'old', 'old', 1, 1)")
            db.commit()
            db.close()
            store = Store(path)
            self.addCleanup(store.close)
            self.assertIsNone(store.conversation(1)["pinned"])
            self.assertEqual(store.message(1)["away"], 0)
            self.assertEqual([row["name"] for row in store.all("PRAGMA index_list(messages)") if row["name"] == "messages_away"],
                             ["messages_away"])


if __name__ == "__main__":
    unittest.main()
