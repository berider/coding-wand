
from __future__ import annotations

import sqlite3
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

from zcb_console.store import SCHEMA, Store, sha256_hex

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "before_machines.sql"


class MigrationTests(unittest.TestCase):

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "console.sqlite3"
        old = sqlite3.connect(self.path)
        old.executescript(FIXTURE.read_text(encoding="utf-8"))
        old.close()

    def test_a_file_of_before_opens_and_keeps_everything(self) -> None:
        before = sqlite3.connect(self.path)
        counts = {table: before.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                  for table in ("people", "conversations", "messages", "reactions", "uploads", "upload_links")}
        meta = dict(before.execute("SELECT key, value FROM meta").fetchall())
        cursor = before.execute("SELECT * FROM conversations ORDER BY id")
        had = [column[0] for column in cursor.description]
        rows = cursor.fetchall()
        before.close()
        store = Store(self.path)
        self.addCleanup(store.close)
        for table, count in counts.items():
            self.assertEqual(store.one(f"SELECT COUNT(*) AS n FROM {table}")["n"], count, table)
        self.assertEqual({key: store.meta(key) for key in meta}, meta)
        after = store.all("SELECT * FROM conversations ORDER BY id")
        self.assertEqual([tuple(row[name] for name in had) for row in after], [tuple(row) for row in rows])
        self.assertEqual({row["taken_out"] for row in after}, {None})
        self.assertEqual({row["machine_id"] for row in after}, {1})
        self.assertEqual({row["machine_id"] for row in store.all("SELECT machine_id FROM messages")}, {1})
        self.assertEqual({row["machine_id"] for row in store.all("SELECT machine_id FROM uploads")}, {1})
        self.assertTrue(store.check_bot_credentials("console-bot@console.example.test", "k" * 48))
        one = store.machine(1)
        self.assertEqual((one["name"], one["email"], one["paths"], one["removed"]),
                         ("本机", "console-bot@console.example.test", "posix", None))
        self.assertEqual(store.roots(10, 1), ["/srv/work/ada", "/srv/shared"])
        self.assertEqual(store.person(11)["roots"], ["/srv/work/ben"])
        self.assertEqual(store.roots(10, 2), [])
        with store.tx() as db:
            new = db.execute("INSERT INTO conversations(user_id, title, title_key, topic, topic_key, created, last_ts) "
                             "VALUES (10, 'x', 'x', 'x', 'x', 0, 0)").lastrowid
        self.assertEqual(new, 5)

    def test_topics_are_unique_per_machine(self) -> None:
        store = Store(self.path)
        self.addCleanup(store.close)

        def add(machine: int, topic: str) -> None:
            with store.tx() as db:
                db.execute("INSERT INTO conversations(user_id, title, title_key, topic, topic_key, created, last_ts, "
                           "machine_id) VALUES (10, ?, ?, ?, ?, 0, 0, ?)", (topic, topic.casefold(), topic,
                                                                            topic.casefold(), machine))

        add(2, "甲")
        with self.assertRaises(sqlite3.IntegrityError):
            add(1, "甲")
        with self.assertRaises(sqlite3.IntegrityError):
            add(2, "甲")
        self.assertEqual(store.conversation_by_topic("甲")["machine_id"], 1)
        self.assertEqual(store.conversation_by_topic("甲", 2)["machine_id"], 2)
        self.assertIsNone(store.conversation_by_topic("乙", 2))

    def test_two_opening_it_at_once_change_it_once(self) -> None:
        other = sqlite3.connect(self.path, isolation_level=None, timeout=10)
        self.addCleanup(other.close)
        other.execute("PRAGMA journal_mode=WAL")
        other.executescript(SCHEMA)
        other.execute("BEGIN IMMEDIATE")
        opened: dict[str, object] = {}

        def open_it() -> None:
            try:
                opened["store"] = Store(self.path)
            except Exception as error:
                opened["error"] = error

        thread = threading.Thread(target=open_it)
        thread.start()
        time.sleep(0.5)
        other.execute("ALTER TABLE messages ADD COLUMN machine_id INTEGER NOT NULL DEFAULT 1")
        other.execute("COMMIT")
        thread.join(timeout=30)
        self.assertNotIn("error", opened, opened.get("error"))
        store = opened["store"]
        self.addCleanup(store.close)
        self.assertEqual({row["machine_id"] for row in store.all("SELECT machine_id FROM conversations")}, {1})

    def test_opened_twice_is_opened_once(self) -> None:
        Store(self.path).close()
        store = Store(self.path)
        self.addCleanup(store.close)
        self.assertEqual(len(store.machines()), 1)
        self.assertEqual(store.roots(10, 1), ["/srv/work/ada", "/srv/shared"])


class MachineRowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "db.sqlite3")
        self.addCleanup(self.store.close)
        self.store.set_meta("bot_email", "bot@example.test")
        self.store.set_meta("bot_key_hash", sha256_hex("k" * 48))

    def add(self, name: str, key: str) -> dict:
        return self.store.add_machine(name, lambda n: f"bot{n}@example.test", sha256_hex(key), "posix")

    def test_a_key_is_one_machines(self) -> None:
        home = self.add("家里", "h" * 48)
        self.assertEqual((home["id"], home["email"]), (2, "bot2@example.test"))
        self.assertEqual(self.store.machine_by_credentials("bot@example.test", "k" * 48)["id"], 1)
        self.assertEqual(self.store.machine_by_credentials("bot2@example.test", "h" * 48)["id"], 2)
        self.assertIsNone(self.store.machine_by_credentials("bot2@example.test", "k" * 48))
        self.assertIsNone(self.store.machine_by_credentials("bot@example.test", "h" * 48))
        self.store.remove_machine(2)
        self.assertIsNone(self.store.machine_by_credentials("bot2@example.test", "h" * 48))
        self.assertIsNotNone(self.store.machine(2)["removed"])

    def test_ids_are_never_given_again_and_nine_at_most(self) -> None:
        for n in range(2, 10):
            self.assertEqual(self.add(f"m{n}", str(n) * 48)["id"], n)
        with self.assertRaisesRegex(ValueError, "full"):
            self.add("m10", "x" * 48)
        self.store.remove_machine(9)
        with self.assertRaisesRegex(ValueError, "full"):
            self.add("m11", "x" * 48)
        with self.assertRaisesRegex(ValueError, "taken"):
            self.store.rename_machine(2, "M3")

    def test_roots_per_machine(self) -> None:
        ada = self.store.set_person(7, "Ada", ["/srv/work/ada"])
        self.store.set_person(7, "Ada", ["C:\\code"], machine_id=2)
        self.assertEqual(self.store.person(ada["id"])["roots"], ["/srv/work/ada"])
        self.assertEqual(self.store.roots(ada["id"], 2), ["C:\\code"])
        self.store.set_person(7, "Ada", [], machine_id=2)
        self.assertEqual(self.store.roots(ada["id"], 2), [])
        self.assertEqual(self.store.machines_of(ada["id"]), [1])


if __name__ == "__main__":
    unittest.main()


import base64
import http.client
import json
import uuid
from urllib.parse import quote, urlencode

from tests.helpers import Instance


class BotClient:

    def __init__(self, port: int, email: str, key: str) -> None:
        self.port, self.email, self.key = port, email, key

    def call(self, method: str, path: str, params: dict | None = None, *, body: bytes | None = None,
             headers: dict | None = None) -> tuple[int, dict]:
        sent = {"Authorization": "Basic " + base64.b64encode(f"{self.email}:{self.key}".encode()).decode(),
                **(headers or {})}
        values = {k: v if isinstance(v, str) else json.dumps(v) for k, v in (params or {}).items()}
        if method == "GET" and values:
            path += "?" + urlencode(values)
        elif values:
            body = urlencode(values).encode()
            sent["Content-Type"] = "application/x-www-form-urlencoded"
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=body, headers=sent)
            response = conn.getresponse()
            raw = response.read()
            try:
                return response.status, json.loads(raw or b"null")
            except ValueError:
                return response.status, {"raw": raw}
        finally:
            conn.close()

    def messages(self, narrow: list | None = None, **extra) -> list[dict]:
        status, data = self.call("GET", "/api/v1/messages", {"anchor": "newest", "num_before": 1000, "num_after": 0,
                                                             "narrow": narrow or [], **extra})
        assert status == 200, (status, data)
        return data["messages"]

    def send(self, topic: str, content: str) -> int:
        status, data = self.call("POST", "/api/v1/messages", {"type": "stream", "to": "console", "topic": topic,
                                                              "content": content})
        assert status == 200, (status, data)
        return data["id"]

    def upload(self, name: str, data: bytes) -> str:
        boundary = uuid.uuid4().hex
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n"
                f"Content-Type: application/octet-stream\r\n\r\n").encode() + data + f"\r\n--{boundary}--\r\n".encode()
        status, answer = self.call("POST", "/api/v1/user_uploads", body=body,
                                   headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        assert status == 200, (status, answer)
        return answer["uri"]


class TwoMachinesBase(unittest.TestCase):

    KEY2 = "2" * 48

    def setUp(self) -> None:
        self.instance = Instance(longpoll_seconds=0.2)
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.store = self.app.store
        email, key = self.instance.bot_key()
        self.one = BotClient(self.instance.bot_port, email, key)
        machine = self.store.add_machine("家里", lambda n: f"console-bot-{n}@console.example.test",
                                         sha256_hex(self.KEY2), "posix")
        self.two = BotClient(self.instance.bot_port, machine["email"], self.KEY2)
        self.ada_phone = self.instance.person("Ada", 1, role="owner", roots=("/srv/work/ada",))
        self.ada = self.store.person_by_auth(1)
        self.store.set_person(1, "Ada", ["/srv/home/ada"], machine_id=2)
        self.c1 = self.ada_phone.new("/srv/work/ada", title="proj")
        self.c2 = self.app.chat._create(self.ada, title="proj 2", default="", backend="claude", cwd="/srv/home/ada",
                                        machine=2)
        self.assertEqual(self.instance.topic(self.c1["id"]), "proj")


class TwoMachines(TwoMachinesBase):
    def test_machine_two_reads_nothing_of_machine_ones(self) -> None:
        ones = self.one.send("proj", "机器一的回答")
        with self.app.store.tx() as db:
            db.execute("UPDATE conversations SET topic = 'proj', topic_key = 'proj' WHERE id = ?", (self.c2["id"],))
        twos = self.two.send("proj", "机器二的回答")
        self.assertEqual(self.store.message(ones)["conversation_id"], self.c1["id"])
        self.assertEqual(self.store.message(twos)["conversation_id"], self.c2["id"])
        mine = {m["id"] for m in self.two.messages()}
        self.assertEqual(mine, {twos})
        for narrow in ([["topic", "proj"]], [["id", ones]], [{"operator": "id", "operand": str(ones)}],
                       [["sender", self.one.email]], [["sender_id", 1]], [["channel", "console"]],
                       [["has", "attachment"]]):
            self.assertNotIn(ones, {m["id"] for m in self.two.messages(narrow)}, narrow)
        status, data = self.two.call("GET", "/api/v1/messages", {"anchor": ones, "num_before": 0, "num_after": 0,
                                                                 "narrow": []})
        self.assertEqual((status, data["messages"], data["found_anchor"]), (200, [], False))
        self.assertNotIn(twos, {m["id"] for m in self.one.messages()})
        self.assertIn(ones, {m["id"] for m in self.one.messages()})
        self.assertEqual(self.two.call("GET", "/api/v1/users/me")[1]["user_id"], 2)
        self.assertEqual(self.one.call("GET", "/api/v1/users/me")[1]["user_id"], 1)

    def test_machine_two_edits_and_marks_nothing_of_machine_ones(self) -> None:
        ones = self.one.send("proj", "机器一")
        person = self.ada_phone.send(self.c1["id"], "Ada 对机器一说")[1]["id"]
        with self.assertLogs("zcb_console", "INFO") as logged:
            self.two.call("PATCH", f"/api/v1/messages/{ones}", {"content": "改了"})
        self.assertTrue(any("machine 2 (家里)" in line and "Invalid message(s)" in line for line in logged.output),
                        logged.output)
        for target in (ones, person):
            status, data = self.two.call("PATCH", f"/api/v1/messages/{target}", {"content": "改了"})
            self.assertEqual((status, data["msg"]), (400, "Invalid message(s)"))
            for method in ("POST", "DELETE"):
                status, data = self.two.call(method, f"/api/v1/messages/{target}/reactions", {"emoji_name": "eyes"})
                self.assertEqual((status, data["msg"]), (400, "Invalid message(s)"))
        self.assertEqual(self.store.message(ones)["content"], "机器一")
        self.assertEqual(self.store.reactions(person), [])
        self.assertEqual(self.one.call("POST", f"/api/v1/messages/{person}/reactions", {"emoji_name": "eyes"})[0], 200)
        self.assertEqual(self.store.busy_conversations(self.ada["id"]), {self.c1["id"]})
        two_person = self.app.chat._store(topic=self.c2["topic"], conversation=self.store.conversation(self.c2["id"]),
                                          sender_id=self.ada["id"], content="对机器二说")["id"]
        self.assertEqual(self.store.message(two_person)["machine_id"], 2)
        self.assertEqual(self.two.call("POST", f"/api/v1/messages/{two_person}/reactions",
                                       {"emoji_name": "hourglass"})[0], 200)
        self.assertEqual(self.store.busy_conversations(self.ada["id"]), {self.c1["id"], self.c2["id"]})
        status, _ = self.one.call("POST", f"/api/v1/messages/{two_person}/reactions", {"emoji_name": "check"})
        self.assertEqual(status, 400)

    def test_events_go_to_the_conversations_machine_only(self) -> None:
        q1 = self.one.call("POST", "/api/v1/register", {"event_types": ["message"]})[1]["queue_id"]
        q2 = self.two.call("POST", "/api/v1/register", {"event_types": ["message"]})[1]["queue_id"]
        self.ada_phone.send(self.c1["id"], "给机器一")
        self.app.chat._store(topic=self.c2["topic"], conversation=self.store.conversation(self.c2["id"]),
                             sender_id=self.ada["id"], content="给机器二")

        def contents(client: BotClient, queue: str) -> list[str]:
            status, data = client.call("GET", "/api/v1/events", {"queue_id": queue, "last_event_id": -1,
                                                                 "dont_block": True})
            self.assertEqual(status, 200, data)
            return [event["message"]["content"] for event in data["events"] if event["type"] == "message"]

        self.assertEqual(contents(self.one, q1), ["给机器一"])
        self.assertEqual(contents(self.two, q2), ["给机器二"])
        status, data = self.two.call("GET", "/api/v1/events", {"queue_id": q1, "last_event_id": -1, "dont_block": True})
        self.assertEqual((status, data["code"]), (400, "BAD_EVENT_QUEUE_ID"))
        status, data = self.two.call("DELETE", "/api/v1/events", {"queue_id": q1})
        self.assertEqual((status, data["code"]), (400, "BAD_EVENT_QUEUE_ID"))
        self.assertIn(q1, self.app.hub.queues)

    def test_a_topic_of_one_name_on_both_stays_two(self) -> None:
        twos = self.two.send("proj", "机器二的通知")
        row = self.store.message(twos)
        self.assertNotEqual(row["conversation_id"], self.c1["id"])
        self.assertEqual(row["machine_id"], 2)
        self.assertNotIn(twos, {m["id"] for m in self.ada_phone.messages(self.c1["id"])})
        n1 = self.one.send("CLI 版本变化", "claude 9")
        n2 = self.two.send("CLI 版本变化", "claude 8")
        self.assertEqual(self.store.message(n1)["machine_id"], 1)
        self.assertEqual(self.store.message(n2)["machine_id"], 2)
        self.assertEqual([m["content"] for m in self.two.messages([["topic", "CLI 版本变化"]])], ["claude 8"])

    def test_downloads_are_held_to_the_machine(self) -> None:
        url1 = self.one.upload("一.txt", b"machine one")
        url2 = self.two.upload("二.txt", b"machine two")
        self.assertEqual(self.two.call("GET", url2)[0], 200)
        self.assertEqual(self.two.call("GET", url1)[0], 404)
        self.assertEqual(self.one.call("GET", url2)[0], 404)
        self.one.send("proj", f"[一.txt]({url1})")
        self.assertEqual(self.two.call("GET", url1)[0], 404)
        self.two.send(self.c2["topic"], f"偷 [一.txt]({url1})")
        self.assertEqual(self.two.call("GET", url1)[0], 404)
        status, uploaded = self.ada_phone.upload("给二.txt", b"for two")
        self.assertEqual(status, 200)
        self.app.chat._store(topic=self.c2["topic"], conversation=self.store.conversation(self.c2["id"]),
                             sender_id=self.ada["id"], content=f"[给二.txt]({uploaded['url']})")
        self.assertEqual(self.two.call("GET", uploaded["url"])[0], 200)
        self.assertEqual(self.one.call("GET", uploaded["url"])[0], 404)
        self.assertEqual(self.store.upload_by_path(url2.split("/", 3)[3].rsplit("/", 1)[0])["machine_id"], 2)

    def test_each_machines_bot_share(self) -> None:
        self.assertEqual(self.app.uploads.bot_share(), self.app.uploads.max_bot_bytes // 2)

    def test_a_removed_machines_key_opens_nothing(self) -> None:
        self.assertEqual(self.two.call("GET", "/api/v1/users/me")[0], 200)
        self.store.remove_machine(2)
        status, data = self.two.call("GET", "/api/v1/users/me")
        self.assertEqual((status, data["code"]), (401, "INVALID_API_KEY"))
        self.assertEqual(self.one.call("GET", "/api/v1/users/me")[0], 200)
        wrong = BotClient(self.instance.bot_port, self.two.email, self.one.key)
        self.assertEqual(wrong.call("GET", "/api/v1/users/me")[0], 401)


import concurrent.futures

from tests.helpers import EventStream


class LinkAndPresence(TwoMachinesBase):
    def poll(self, client: BotClient, wait: float = 2.0) -> list[dict]:
        status, data = client.call("POST", "/api/v1/zcb/link/poll", body=json.dumps({"wait": wait}).encode(),
                                   headers={"Content-Type": "application/json"})
        self.assertEqual(status, 200, data)
        return data["queries"]

    def answer(self, client: BotClient, query_id: str, data: dict) -> None:
        status, _ = client.call("POST", "/api/v1/zcb/link/answer",
                                body=json.dumps({"id": query_id, "ok": True, "data": data}).encode(),
                                headers={"Content-Type": "application/json"})
        self.assertEqual(status, 200)

    def test_a_query_goes_to_the_conversations_machine(self) -> None:
        self.poll(self.one, 0)
        self.poll(self.two, 0)
        pool = concurrent.futures.ThreadPoolExecutor(2)
        self.addCleanup(pool.shutdown)
        asked = pool.submit(self.ada_phone.json, "GET", f"/c/info?conversation={self.c2['id']}")
        self.assertEqual(self.poll(self.one, 0.3), [])
        queries = self.poll(self.two)
        self.assertEqual([(q["op"], q["args"]) for q in queries], [("session.info", {"topic": self.c2["topic"]})])
        self.answer(self.one, queries[0]["id"], {"bound": True, "from": "machine one"})
        self.answer(self.two, queries[0]["id"], {"bound": True, "from": "machine two"})
        status, data = asked.result(10)
        self.assertEqual((status, data["from"]), (200, "machine two"))
        asked = pool.submit(self.ada_phone.json, "GET", f"/c/info?conversation={self.c1['id']}")
        queries = self.poll(self.one)
        self.assertEqual([q["args"] for q in queries], [{"topic": "proj"}])
        self.answer(self.one, queries[0]["id"], {"from": "machine one"})
        self.assertEqual(asked.result(10)[1]["from"], "machine one")

    def test_presence_is_per_machine(self) -> None:
        self.poll(self.two, 0)
        self.assertTrue(self.app.bot_connected(2))
        self.assertFalse(self.app.bot_connected(1))
        status, data = self.ada_phone.json("GET", "/c/me")
        self.assertFalse(data["bot"]["connected"])
        status, sent = self.ada_phone.send(self.c1["id"], "等机器一")
        self.assertEqual((status, sent.get("bot_away")), (200, True))
        self.assertTrue(self.store.message(sent["id"])["away"])
        stream = EventStream(self.ada_phone)
        self.addCleanup(stream.close)
        self.poll(self.one, 0)
        told = stream.until("bot")
        if told["machine"] == 2:
            told = stream.until("bot")
        self.assertEqual(told, {"machine": 1, "connected": True})
        self.assertFalse(self.store.message(sent["id"])["away"])

    def test_machine_twos_presence_goes_to_those_who_have_it(self) -> None:
        ben = self.instance.person("Ben", 2, roots=("/srv/work/ben",))
        hers, his = EventStream(self.ada_phone), EventStream(ben)
        self.addCleanup(hers.close)
        self.addCleanup(his.close)
        self.poll(self.two, 0)
        self.assertEqual(hers.until("bot"), {"machine": 2, "connected": True})
        self.poll(self.one, 0)
        self.assertEqual(his.until("bot"), {"machine": 1, "connected": True})

    def test_a_root_given_on_a_machine_is_told_to_that_person_and_nobody_else(self) -> None:
        ben = self.instance.person("Ben", 2, roots=("/srv/work/ben",))
        hers, his = EventStream(self.ada_phone), EventStream(ben)
        self.addCleanup(hers.close)
        self.addCleanup(his.close)
        published: list[tuple[int, str]] = []
        real = self.app.hub.publish_phone

        def publish(user_id, name, data):
            published.append((user_id, name))
            return real(user_id, name, data)

        deadline = time.monotonic() + 5
        while len(self.app.hub.users()) < 2:
            self.assertLess(time.monotonic(), deadline, self.app.hub.users())
            time.sleep(0.01)
        time.sleep(0.2)
        ben_id = self.store.person_by_auth(2)["id"]
        with mock.patch.object(self.app.hub, "publish_phone", publish):
            self.store.set_person(2, "Ben", ["/srv/home/ben"], machine_id=2)
            told = his.until("machines")
            self.assertEqual([(m["id"], m["name"]) for m in told], [(1, "本机"), (2, "家里")])
            time.sleep(0.3)
        self.assertEqual([item for item in published if item[1] == "machines"], [(ben_id, "machines")], published)

    def test_a_removed_machine_ends_its_queues_and_link(self) -> None:
        queue = self.two.call("POST", "/api/v1/register", {})[1]["queue_id"]
        self.poll(self.two, 0)
        stream = EventStream(self.ada_phone)
        self.addCleanup(stream.close)
        self.store.remove_machine(2)
        told = stream.until("machines")
        self.assertEqual(told[1]["removed"], True)
        deadline = time.monotonic() + 5
        while queue in self.app.hub.queues and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertNotIn(queue, self.app.hub.queues)
        self.assertTrue(self.app.link_for(2).closed)
        self.assertFalse(self.app.bot_connected(2))


import threading


class MachineLinkBot:

    def __init__(self, app, machine: int, answer) -> None:
        self.link = app.link_for(machine)
        self.answer, self.asked = answer, []
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self.stop.is_set():
            for query in self.link.poll(0.05):
                self.asked.append((query["op"], query["args"]))
                self.link.answer(query["id"], self.answer(query["op"], query["args"]))

    def __enter__(self):
        self.thread.start()
        deadline = time.monotonic() + 5
        while not self.link.connected():
            assert time.monotonic() < deadline, "the link's poll never started"
            time.sleep(0.005)
        return self

    def __exit__(self, *exc) -> None:
        self.stop.set()
        self.thread.join(timeout=5)


def ok(data: dict) -> dict:
    return {"ok": True, "data": data}


class PageRoutes(TwoMachinesBase):
    def setUp(self) -> None:
        super().setUp()
        self.ben = self.instance.person("Ben", 2, roots=("/srv/work/ben",))

    def test_me_lists_the_machines_the_person_has(self) -> None:
        status, data = self.ada_phone.json("GET", "/c/me")
        self.assertEqual(data["machines"], [{"id": 1, "name": "本机", "connected": False, "removed": False},
                                            {"id": 2, "name": "家里", "connected": False, "removed": False}])
        self.assertEqual([m["id"] for m in self.ben.json("GET", "/c/me")[1]["machines"]], [1])
        with MachineLinkBot(self.app, 2, lambda op, args: ok({})):
            self.assertEqual(self.ada_phone.json("GET", "/c/me")[1]["machines"][1]["connected"], True)
            self.assertEqual(self.ada_phone.json("GET", "/c/me")[1]["bot"], {"connected": False})
        self.store.remove_machine(2)
        self.assertEqual(self.ada_phone.json("GET", "/c/me")[1]["machines"][1]["removed"], True)

    def test_new_and_attach_on_a_machine(self) -> None:
        queue = self.two.call("POST", "/api/v1/register", {})[1]["queue_id"]
        status, data = self.ada_phone.json("POST", "/c/new", {"backend": "claude", "cwd": "/srv/home/ada/x", "machine": 2})
        self.assertEqual(status, 200, data)
        self.assertEqual((data["conversation"]["machine"], data.get("bot_away")), (2, True))
        self.assertEqual(data["conversation"]["title"], "x")
        events = self.two.call("GET", "/api/v1/events", {"queue_id": queue, "last_event_id": -1, "dont_block": True})[1]
        self.assertEqual([e["message"]["content"] for e in events["events"] if e["type"] == "message"],
                         ["/bot new claude /srv/home/ada/x"])
        status, data = self.ada_phone.json("POST", "/c/new", {"backend": "claude", "cwd": "/srv/work/ada", "machine": 2})
        self.assertEqual((status, data["code"]), (403, "FORBIDDEN"))
        status, data = self.ada_phone.json("POST", "/c/attach", {"backend": "claude", "session_id": "12345678-1234-1234-1234-123456789abc",
                                                                 "machine": 2})
        self.assertEqual(status, 200, data)
        self.assertEqual(data["conversation"]["machine"], 2)
        for who, machine, code in ((self.ben, 2, (404, "NOT_FOUND")), (self.ada_phone, 3, (404, "NOT_FOUND")),
                                   (self.ada_phone, "2", (400, "BAD_REQUEST"))):
            status, data = who.json("POST", "/c/new", {"backend": "claude", "cwd": "/srv/home/ada", "machine": machine})
            self.assertEqual((status, data["code"]), code)
        self.store.remove_machine(2)
        status, data = self.ada_phone.json("POST", "/c/new", {"backend": "claude", "cwd": "/srv/home/ada", "machine": 2})
        self.assertEqual((status, data["code"]), (409, "MACHINE_REMOVED"))

    def test_the_forms_queries_go_to_the_machine_named(self) -> None:
        def two(op: str, args: dict) -> dict:
            if op == "choices":
                return ok({"workspace_roots": ["/srv/home"], "recent_dirs": ["/srv/home/ada/r", "/srv/work/ada"]})
            if op == "dirs.list":
                return ok({"allowed": True, "found": True, "dirs": ["a", "b"]})
            if op == "sessions.list":
                return ok({"sessions": [{"topic": self.c2["topic"]}, {"topic": "proj"}]})
            return ok({"text": "机器二的额度", "at": 1.0})

        with MachineLinkBot(self.app, 2, two) as bot:
            status, data = self.ada_phone.json("GET", "/c/choices?machine=2")
            self.assertEqual((status, data["workspace_roots"], data["recent_dirs"]),
                             (200, ["/srv/home/ada"], ["/srv/home/ada/r"]))
            status, data = self.ada_phone.json("GET", "/c/dirs?machine=2&path=/srv/home/ada")
            self.assertEqual((status, data["dirs"]), (200, ["a", "b"]))
            status, data = self.ada_phone.json("GET", "/c/sessions?machine=2")
            self.assertEqual([s["conversation"] for s in data["sessions"]], [self.c2["id"], None])
            status, data = self.ada_phone.json("GET", "/c/usage?machine=2")
            self.assertEqual((status, data["text"]), (200, "机器二的额度"))
            self.assertEqual([op for op, _ in bot.asked], ["choices", "dirs.list", "sessions.list", "usage.read"])
            self.assertEqual(bot.asked[1][1], {"path": "/srv/home/ada", "roots": ["/srv/home/ada"]})
            for path in ("/c/choices", "/c/usage", "/c/sessions", "/c/dirs?path=/srv/work/ada"):
                status, data = self.ada_phone.json("GET", path)
                self.assertEqual((status, data["code"]), (502, "BOT_AWAY"), path)
        for path, code in (("/c/choices?machine=2", (404, "NOT_FOUND")), ("/c/dirs?machine=2&path=/srv/home", (404, "NOT_FOUND")),
                           ("/c/usage?machine=2", (403, "FORBIDDEN")), ("/c/sessions?machine=2", (403, "FORBIDDEN"))):
            status, data = self.ben.json("GET", path)
            self.assertEqual((status, data["code"]), code, path)
        self.assertEqual(self.ada_phone.json("GET", "/c/usage?machine=7")[1]["code"], "NOT_FOUND")
        self.store.remove_machine(2)
        for path in ("/c/choices?machine=2", "/c/usage?machine=2", "/c/sessions?machine=2",
                     "/c/dirs?machine=2&path=/srv/home/ada"):
            status, data = self.ada_phone.json("GET", path)
            self.assertEqual((status, data["code"]), (409, "MACHINE_REMOVED"), path)

    def test_a_removed_machines_conversation_is_read_and_not_written(self) -> None:
        with self.store.tx() as db:
            db.execute("UPDATE conversations SET line = '/bot new claude /srv/home/ada' WHERE id = ?", (self.c2["id"],))
        self.two.send(self.c2["topic"], "机器二说过的话")
        self.store.remove_machine(2)
        c2 = self.c2["id"]
        for path, body in (("/c/send", {"conversation": c2, "content": "还在吗"}),
                           ("/c/action", {"conversation": c2, "action": "stop"}),
                           ("/c/stop", {"conversation": c2}),
                           ("/c/retry", {"conversation": c2}),
                           ("/c/fork", {"conversation": c2})):
            status, data = self.ada_phone.json("POST", path, body)
            self.assertEqual((status, data["code"]), (409, "MACHINE_REMOVED"), path)
        for path in ("/c/info", "/c/commands", "/c/history"):
            status, data = self.ada_phone.json("GET", f"{path}?conversation={c2}")
            self.assertEqual((status, data["code"]), (409, "MACHINE_REMOVED"), path)
        self.assertEqual([m["content"] for m in self.ada_phone.messages(c2)], ["机器二说过的话"])
        self.assertEqual(self.ada_phone.json("GET", "/c/search?q=" + quote("机器二"))[1]["hits"][0]["conversation"], c2)
        status, data = self.ada_phone.json("POST", "/c/rename", {"conversation": c2, "title": "旧机器"})
        self.assertEqual((status, data["conversation"]["title"]), (200, "旧机器"))
        self.assertEqual(self.ada_phone.messages(c2)[-1]["content"], "机器二说过的话")
        for path, body in (("/c/pin", {"conversation": c2, "pinned": True}),
                           ("/c/archive", {"conversation": c2, "archived": True})):
            self.assertEqual(self.ada_phone.json("POST", path, body)[0], 200, path)

    def test_a_branch_is_on_its_sources_machine(self) -> None:
        with MachineLinkBot(self.app, 2, lambda op, args: ok({"bound": True, "session_id": "s", "state": "idle"})) as bot:
            status, data = self.ada_phone.json("POST", "/c/fork", {"conversation": self.c2["id"], "title": "支线"})
        self.assertEqual(status, 200, data)
        self.assertEqual(data["conversation"]["machine"], 2)
        self.assertEqual(bot.asked, [("session.info", {"topic": self.c2["topic"]})])
        self.assertEqual(self.store.message(self.store.page(self.c2["id"], None, 1)[0][0]["id"])["machine_id"], 2)

    def test_another_machines_notice_carries_its_name(self) -> None:
        self.one.send("CLI 版本变化", "claude 9")
        self.two.send("CLI 版本变化", "claude 8")
        notices = self.store.one("SELECT conversation_id FROM messages WHERE machine_id = 2")["conversation_id"]
        shown = [m["content"] for m in self.ada_phone.messages(notices)]
        self.assertEqual(shown, ["**CLI 版本变化**\n\nclaude 9", "【家里】 **CLI 版本变化**\n\nclaude 8"])
        self.assertEqual(self.store.message(self.store.page(notices, None, 1)[0][0]["id"])["content"], "claude 8")

    def test_a_notice_is_never_an_ask_or_tell_card(self) -> None:
        ask = "**❓ 待你处理 · Claude**（1 件）\n\n**1.** ❓ Proceed?\n- Yes\n- No\n*（12:00）*"
        tell = "**📨 第 1 条 · 转给「main」**（已发送 · 12:00）\n\n```\ntext\n```"
        sent = [self.two.send("别处", ask), self.one.send("别处", tell), self.two.send("别处二", "先是普通的一句")]
        status, _ = self.two.call("PATCH", f"/api/v1/messages/{sent[2]}", {"content": ask})
        self.assertEqual(status, 200)
        notices = self.store.message(sent[0])["conversation_id"]
        self.assertEqual([self.store.message(i)["kind"] for i in sent], ["", "", ""])
        shown = {m["id"]: m for m in self.ada_phone.messages(notices)}
        self.assertTrue(shown[sent[0]]["content"].startswith("【家里】 **别处**"), shown[sent[0]])
        self.assertTrue(shown[sent[2]]["content"].startswith("【家里】 **别处二**"), shown[sent[2]])
        view = next(c for c in self.ada_phone.json("GET", "/c/conversations")[1]["conversations"] if c["id"] == notices)
        self.assertFalse(view.get("asks_open"), view)


class WindowsPaths(unittest.TestCase):

    def setUp(self) -> None:
        self.instance = Instance()
        self.addCleanup(self.instance.close)
        self.app, self.store = self.instance.app, self.instance.app.store
        self.store.add_machine("公司", lambda n: f"bot{n}@example.test", sha256_hex("w" * 48), "windows")
        self.ada = self.instance.person("Ada", 1, role="owner")
        self.store.set_person(1, "Ada", ["C:\\Code"], machine_id=2)

    def test_a_drive_path_either_slash_any_case(self) -> None:
        status, data = self.ada.json("POST", "/c/new", {"backend": "claude", "cwd": "c:/code/proj/../app/", "machine": 2})
        self.assertEqual(status, 200, data)
        self.assertEqual((data["conversation"]["cwd"], data["conversation"]["title"]), ("c:\\code\\app", "app"))
        self.assertEqual(self.store.message(self.store.page(data["conversation"]["id"], None, 1)[0][0]["id"])["content"],
                         "/bot new claude c:\\code\\app")
        for cwd in ("D:\\Code", "C:\\Codex", "/srv/work/ada", "\\\\server\\share", "C:", "C:code"):
            status, data = self.ada.json("POST", "/c/new", {"backend": "claude", "cwd": cwd, "machine": 2})
            self.assertIn(status, (400, 403), cwd)
        status, data = self.ada.json("POST", "/c/new", {"backend": "claude", "cwd": "C:\\Code", "machine": 1})
        self.assertEqual(status, 400)

    def test_compared_and_held_as_windows_does(self) -> None:
        from zcb_console.actions import clean_directory, inside

        self.assertTrue(inside("c:\\work\\STRASSE\\x", ["C:\\Work\\strasse"], "windows"))
        self.assertFalse(inside("C:\\work\\strasse", ["C:\\work\\straße"], "windows"))
        self.assertTrue(inside("C:\\work\\STRAßE", ["C:\\work\\straße"], "windows"))
        for bad in ("C:\\code\\a:stream", "C:\\code\\a<b", "C:\\code\\a>b", 'C:\\code\\a"b', "C:\\code\\a|b",
                    "C:\\code\\a?b", "C:\\code\\a*b", "C:\\code\\CON", "C:\\code\\con.txt", "C:\\nul\\x",
                    "C:\\code\\Com1", "C:\\code\\LPT9.tar.gz", "C:\\code\\aux"):
            self.assertIsNone(clean_directory(bad, "windows"), bad)
        for good in ("C:\\code\\console", "C:\\code\\com10", "C:\\code\\conx", "C:\\code\\lpt", "D:\\"):
            self.assertEqual(clean_directory(good, "windows"), good)
        status, data = self.ada.json("POST", "/c/new", {"backend": "claude", "cwd": "C:\\Code\\CON", "machine": 2})
        self.assertEqual(status, 400, data)

    def test_a_windows_part_ending_in_a_space_or_a_dot_is_refused(self) -> None:
        from zcb_console.actions import clean_directory

        for bad in ("C:\\code\\a\\.. \\x", "C:\\code\\a\\..\u0020", "C:\\code\\proj.", "C:\\code\\proj \\x",
                    "C:/code/a/. /x", "C:\\code\\...\\x"):
            self.assertIsNone(clean_directory(bad, "windows"), bad)
        for good in ("C:\\code\\my proj", "C:\\code\\.git", "C:\\code\\v1.2\\x", "C:\\"):
            self.assertEqual(clean_directory(good, "windows"), good)
        status, data = self.ada.json("POST", "/c/new", {"backend": "claude", "cwd": "C:\\Code\\a\\.. \\x",
                                                        "machine": 2})
        self.assertEqual(status, 400, data)

    def test_the_directories_under_a_windows_root(self) -> None:
        with MachineLinkBot(self.app, 2, lambda op, args: ok({"allowed": True, "found": True,
                                                             "dirs": ["src", "a\\b", "a/b", "docs"]})) as bot:
            status, data = self.ada.json("GET", "/c/dirs?machine=2&path=" + quote("C:/CODE"))
        self.assertEqual((status, data["path"], data["dirs"]), (200, "C:\\CODE", ["src", "docs"]))
        self.assertEqual(bot.asked, [("dirs.list", {"path": "C:\\CODE", "roots": ["C:\\Code"]})])


import os
import socket
import re
import stat

from tests.helpers import ORIGIN, free_port, run_admin
from zcb_console.config import Config, ConfigError


class Administration(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.dir = str(self.root / "instance")
        run_admin("init", "--dir", self.dir, "--public-origin", ORIGIN, "--phone-port", "0", "--bot-port", "0",
                  "--language", "zh")

    def admin(self, *argv: str) -> str:
        return run_admin(*argv[:1], "--dir", self.dir, *argv[1:])

    def failing(self, *argv: str) -> str:
        with self.assertRaises(AssertionError) as caught:
            self.admin(*argv)
        return str(caught.exception)

    def test_add_machine_writes_a_keyfile_and_prints_no_key(self) -> None:
        target = self.root / "home.keyfile"
        said = self.admin("add-machine", "家里", "--keyfile", str(target))
        self.assertIn("machine 2: 家里 (posix paths)", said)
        text = target.read_text()
        key = re.search(r"key=(\S+)", text).group(1)
        self.assertEqual(stat.S_IMODE(os.stat(target).st_mode), 0o600)
        self.assertIn(f"site={ORIGIN}\n", text)
        self.assertIn("email=console-bot-2@console.example.test\n", text)
        self.assertNotIn(key, said)
        store = Store(Path(self.dir) / "console.sqlite3")
        self.addCleanup(store.close)
        self.assertEqual(store.machine_by_credentials("console-bot-2@console.example.test", key)["id"], 2)
        self.assertIn("taken", self.failing("add-machine", "家里", "--keyfile", str(self.root / "x")))
        self.assertIn("exists already", self.failing("add-machine", "公司", "--keyfile", str(target)))
        self.assertIn("1 to 20", self.failing("add-machine", "x" * 21, "--keyfile", str(self.root / "y")))
        self.assertFalse((self.root / "x").exists() or (self.root / "y").exists())
        self.assertEqual(len(store.machines()), 2)
        windows = self.admin("add-machine", "公司", "--keyfile", str(self.root / "w"), "--paths", "windows")
        self.assertIn("machine 3: 公司 (windows paths)", windows)

    def test_a_tenth_machine_is_refused(self) -> None:
        for n in range(2, 10):
            self.admin("add-machine", f"m{n}", "--keyfile", str(self.root / f"m{n}"))
        self.assertIn("nine machines", self.failing("add-machine", "m10", "--keyfile", str(self.root / "m10")))
        self.assertFalse((self.root / "m10").exists())

    def test_rename_remove_list(self) -> None:
        self.admin("add-machine", "家里", "--keyfile", str(self.root / "h"))
        self.assertIn("machine 2: 老家", self.admin("rename-machine", "家里", "老家"))
        self.assertIn("taken", self.failing("rename-machine", "老家", "本机"))
        self.assertIn("cannot be removed", self.failing("remove-machine", "本机"))
        self.assertIn("no machine called", self.failing("remove-machine", "nowhere"))
        self.assertIn("removed", self.admin("remove-machine", "老家"))
        listing = self.admin("list-machines").splitlines()
        self.assertRegex(listing[0], r"^ 1  本机  posix  away  last seen never$")
        self.assertRegex(listing[1], r"^ 2  老家  posix  away  last seen never  removed \d{4}-")
        self.assertIn("machine 3:", self.admin("add-machine", "新家", "--keyfile", str(self.root / "n")))

    def test_add_person_on_a_machine(self) -> None:
        self.admin("add-machine", "公司", "--keyfile", str(self.root / "w"), "--paths", "windows")
        self.admin("add-person", "--auth-user", "1", "--name", "Ada", "--root", "/srv/work/ada")
        said = self.admin("add-person", "--auth-user", "1", "--name", "Ada", "--machine", "公司",
                          "--root", "c:/Code", "--root", "D:\\work\\")
        self.assertIn("on machine 公司: roots c:\\Code, D:\\work", said)
        self.assertIn("For the Bot's own config.env: 10 must be in WAND_ALLOWED_USER_IDS, and the roots under its "
                      "WAND_WORKSPACE_ROOTS.", said)
        self.assertNotIn("ZCB_", said)
        listing = self.admin("list-people")
        self.assertIn(" 10  Ada  login user 1  roots /srv/work/ada", listing)
        self.assertIn("on 公司: roots c:\\Code, D:\\work", listing)
        self.assertIn("drive path", self.failing("add-person", "--auth-user", "1", "--name", "Ada", "--machine", "公司",
                                                 "--root", "/srv/x"))
        self.assertIn("at least one --root", self.failing("add-person", "--auth-user", "1", "--name", "Ada"))
        none = self.admin("add-person", "--auth-user", "1", "--name", "Ada", "--machine", "公司")
        self.assertIn("roots (none)", none)
        store = Store(Path(self.dir) / "console.sqlite3")
        self.addCleanup(store.close)
        self.assertEqual((store.roots(10, 2), store.person(10)["roots"]), ([], ["/srv/work/ada"]))


class NoLocalBotAdministration(unittest.TestCase):

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.dir = str(self.root / "instance")
        self.said = run_admin("init", "--dir", self.dir, "--public-origin", ORIGIN, "--language", "zh", "--no-local-bot")

    admin = Administration.admin
    failing = Administration.failing

    def test_init_makes_no_key_and_every_other_instance_has_a_bot(self) -> None:
        self.assertIs(Config.load(Path(self.dir)).local_bot, False)
        self.assertFalse((Path(self.dir) / "keyfile").exists())
        self.assertNotIn("WAND_KEYFILE", self.said)
        self.assertIn("add-machine NAME", self.said)
        store = Store(Path(self.dir) / "console.sqlite3")
        self.addCleanup(store.close)
        self.assertEqual((store.machine(1)["key_hash"], store.meta("bot_key_hash")), ("", None))
        self.assertIsNone(store.machine_by_credentials("console-bot@console.example.test", ""))
        self.assertIs(Config(public_origin=ORIGIN).local_bot, True)
        path = Path(self.dir) / "config.json"
        said = json.loads(path.read_text(encoding="utf-8"))
        del said["local_bot"]
        path.write_text(json.dumps(said), encoding="utf-8")
        self.assertIs(Config.load(Path(self.dir)).local_bot, True)
        for bad in ("no", 0, None):
            path.write_text(json.dumps({**said, "local_bot": bad}), encoding="utf-8")
            with self.assertRaisesRegex(ConfigError, "local_bot must be true or false"):
                Config.load(Path(self.dir))

    def test_roots_need_a_machine(self) -> None:
        for argv in (("--login", "ada", "--role", "owner"), ("--login", "ada", "--root", "/srv/work"),
                     ("--auth-user", "1", "--name", "Ada", "--root", "/srv/work")):
            said = self.failing("add-person", *argv)
            self.assertIn("no Bot of its own", said)
            self.assertIn("--machine NAME --root DIR", said)
        self.assertFalse((Path(self.dir) / "auth.sqlite3").exists())
        self.assertIn("no machine called", self.failing("add-person", "--auth-user", "1", "--name", "Ada",
                                                        "--machine", "本机", "--root", "/srv/work"))
        self.assertEqual(self.admin("list-people"), "")
        self.admin("add-machine", "家里", "--keyfile", str(self.root / "h"))
        self.assertIn("on machine 家里: roots /srv/home/ada", self.admin(
            "add-person", "--auth-user", "1", "--name", "Ada", "--machine", "家里", "--root", "/srv/home/ada"))

    def test_machine_one_is_neither_listed_nor_changed(self) -> None:
        self.assertEqual(self.admin("list-machines"), "")
        self.admin("add-machine", "家里", "--keyfile", str(self.root / "h"))
        (line,) = self.admin("list-machines").splitlines()
        self.assertRegex(line, r"^ 2  家里  posix")
        self.assertIn("no machine called", self.failing("rename-machine", "本机", "别处"))
        self.assertIn("no machine called", self.failing("remove-machine", "本机"))

    def test_adopt_is_refused_before_the_plan_is_read(self) -> None:
        said = self.failing("adopt", "--plan", str(self.root / "no-such-plan"), "--person", "10")
        self.assertIn("no Bot of its own", said)
        self.assertIn("from the page", said)


class NoLocalBot(unittest.TestCase):

    KEY = "r" * 48

    def setUp(self) -> None:
        self.instance = Instance(local_bot=False, remote_bot_port=free_port())
        port = self.instance.app.remote_port
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.app.store.add_machine("家里", lambda n: f"b{n}@example.test", sha256_hex(self.KEY), "posix")
        self.bot = BotClient(port, "b2@example.test", self.KEY)
        run_admin("add-person", "--dir", str(self.instance.dir), "--auth-user", "1", "--name", "Ada",
                  "--machine", "家里", "--root", "/srv/home/ada")
        self.ada = self.instance.device("Ada", 1, role="owner")
        self.assertEqual(self.machines(), [2])

    def machines(self) -> list[int]:
        status, data = self.ada.json("GET", "/c/me")
        self.assertEqual(status, 200, data)
        return [machine["id"] for machine in data["machines"]]

    def test_no_listener_of_its_own(self) -> None:
        self.assertEqual(self.instance.bot_port, 0)
        self.assertEqual([server.server_address[1] for server in self.app.servers],
                         [self.instance.phone_port, self.app.remote_port])
        self.assertEqual(self.bot.call("GET", "/api/v1/users/me")[1]["user_id"], 2)
        for email in ("", self.instance.config.bot_email):
            self.assertEqual(BotClient(self.bot.port, email, "").call("GET", "/api/v1/users/me")[0], 401)

    def test_a_notice_brings_no_machine_one(self) -> None:
        events = EventStream(self.ada)
        self.addCleanup(events.close)
        self.bot.send("Bot 更新", "claude 2.9.9")
        (notices,) = self.ada.json("GET", "/c/conversations")[1]["conversations"]
        self.assertEqual((notices["title"], notices["machine"]), ("通知", 1))
        self.assertEqual(self.machines(), [2])
        self.app.store.rename_machine(2, "老家")
        self.assertEqual([machine["id"] for machine in events.until("machines")], [2])

    def test_machine_one_is_no_machine_to_any_route(self) -> None:
        with mock.patch.object(self.app.link, "ask", side_effect=AssertionError("machine 1 was asked")):
            for path in ("/c/choices", "/c/dirs?path=/srv/home/ada", "/c/sessions", "/c/usage"):
                for given in ("", "machine=1"):
                    whole = path + (("&" if "?" in path else "?") + given if given else "")
                    status, data = self.ada.json("GET", whole)
                    self.assertEqual((status, data["code"]), (404, "NOT_FOUND"), whole)
            for more in ({}, {"machine": 1}):
                status, data = self.ada.json("POST", "/c/new", {"backend": "claude", "cwd": "/srv/home/ada", **more})
                self.assertEqual((status, data["code"]), (404, "NOT_FOUND"))
                status, data = self.ada.json("POST", "/c/attach", {
                    "backend": "claude", "session_id": "12345678-1234-1234-1234-123456789abc", **more})
                self.assertEqual((status, data["code"]), (404, "NOT_FOUND"))
        self.assertEqual(self.ada.json("GET", "/c/conversations")[1]["conversations"], [])
        with MachineLinkBot(self.app, 2, lambda op, args: ok({"workspace_roots": ["/srv/home"]})):
            status, data = self.ada.json("GET", "/c/choices?machine=2")
        self.assertEqual((status, data["workspace_roots"]), (200, ["/srv/home/ada"]))
        self.assertEqual(self.ada.new("/srv/home/ada", machine=2)["machine"], 2)

    def test_the_version_row_asks_nobody_and_offers_nothing(self) -> None:
        installed, before = "1a" * 20, "3c" * 20
        self.instance.version_path.write_text(installed, encoding="utf-8")
        self.instance.status_path.write_text(json.dumps({
            "format": 1, "nonce": "5e" * 16, "commit": installed, "state": "done", "previous": before, "asked_at": 1_799_999_990,
            "started_at": 1_800_000_000, "finished_at": 1_800_000_060, "went_back": None, "tail": ""}), encoding="utf-8")
        self.assertEqual(self.app.release.view()["previous"], before)
        with mock.patch.object(self.app.link, "ask", side_effect=AssertionError("machine 1 was asked")):
            status, data = self.ada.json("GET", "/c/version")
        self.assertEqual((status, data["installed"], data["repo"], data["previous"]),
                         (200, installed, {"state": "none"}, None))
        self.instance.auth.codes["123456"] = "ok"
        status, data = self.ada.json("POST", "/c/release", {"commit": before, "code": "123456"})
        self.assertEqual((status, data["code"]), (400, "NOT_OFFERED"))
        self.assertIn("123456", self.instance.auth.codes)

    def test_a_person_with_no_machine_yet(self) -> None:
        run_admin("add-person", "--dir", str(self.instance.dir), "--auth-user", "1", "--name", "Ada", "--machine", "家里")
        self.assertEqual(self.machines(), [])


class RemoteListener(unittest.TestCase):
    def test_off_by_default_and_a_port_must_be_one(self) -> None:
        self.assertEqual(Config(public_origin=ORIGIN).remote_bot_port, 0)
        for bad in (-1, 70000, "8392", True):
            config = Config(public_origin=ORIGIN, remote_bot_port=bad)
            with self.assertRaises(ConfigError):
                config.validate()
        instance = Instance()
        self.addCleanup(instance.close)
        self.assertIsNone(instance.app.remote_port)
        self.assertEqual(len(instance.app.servers), 2)

    def test_the_third_listener_serves_the_bot_routes_with_the_same_keys(self) -> None:
        instance = Instance(remote_bot_port=free_port())
        port = instance.app.remote_port
        self.addCleanup(instance.close)
        self.assertEqual(instance.config.remote_bot_port, port)
        instance.app.store.add_machine("家里", lambda n: f"b{n}@example.test", sha256_hex("r" * 48), "posix")
        remote = BotClient(port, "b2@example.test", "r" * 48)
        self.assertEqual(remote.call("GET", "/api/v1/users/me")[1]["user_id"], 2)
        self.assertEqual(remote.call("POST", "/api/v1/register", {})[0], 200)
        self.assertEqual(BotClient(port, "b2@example.test", "x" * 48).call("GET", "/api/v1/users/me")[0], 401)
        self.assertEqual(remote.call("GET", "/c/me")[0], 404)
        self.assertEqual(BotClient(instance.bot_port, "b2@example.test", "r" * 48).call("GET", "/api/v1/users/me")[1]["user_id"], 2)

    def test_a_port_taken_in_between_does_not_fail_a_test(self) -> None:
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            taken.listen()
            port = taken.getsockname()[1]
            instance = Instance(remote_bot_port=port)
            self.addCleanup(instance.close)
            self.assertNotIn(instance.app.remote_port, (None, port))
            self.assertEqual(len(instance.app.servers), 3)

    def test_the_hubs_own_bot_never_comes_in_through_the_third_listener(self) -> None:
        instance = Instance(remote_bot_port=free_port())
        port = instance.app.remote_port
        self.addCleanup(instance.close)
        email, key = instance.bot_key()
        here = BotClient(instance.bot_port, email, key)
        address = here.upload("本机.txt", b"machine one only")
        self.assertEqual(here.call("GET", "/api/v1/users/me")[1]["user_id"], 1)
        outside = BotClient(port, email, key)
        with self.assertLogs("zcb_console", "WARNING") as logged:
            for method, path, params in (("GET", "/api/v1/users/me", None), ("POST", "/api/v1/register", {}),
                                         ("GET", "/api/v1/messages", {"anchor": "newest", "num_before": 5,
                                                                      "num_after": 0, "narrow": []}),
                                         ("GET", address, None), ("POST", "/api/v1/zcb/link/poll", {})):
                status, data = outside.call(method, path, params)
                self.assertEqual((path, status, data.get("code")), (path, 401, "INVALID_API_KEY"))
        self.assertEqual(len(logged.output), 1, "once a minute")
        self.assertIn("machine 1's key at the way in", logged.output[0])
        self.assertEqual(here.call("GET", address)[0], 200)


    def test_one_machine_holds_so_many_requests_and_no_more(self) -> None:
        from zcb_console import bot_api

        instance = Instance(remote_bot_port=free_port())
        port = instance.app.remote_port
        self.addCleanup(instance.close)
        self.assertEqual(bot_api.MAX_MACHINE_REQUESTS, 32)
        instance.app.store.add_machine("家里", lambda n: f"b{n}@example.test", sha256_hex("r" * 48), "posix")
        two = BotClient(port, "b2@example.test", "r" * 48)
        original = bot_api.MAX_MACHINE_REQUESTS
        bot_api.MAX_MACHINE_REQUESTS = 2
        self.addCleanup(setattr, bot_api, "MAX_MACHINE_REQUESTS", original)
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            held = [pool.submit(two.call, "POST", "/api/v1/zcb/link/poll", body=b'{"wait": 3}',
                                headers={"Content-Type": "application/json"}) for _ in range(2)]
            deadline = time.monotonic() + 5
            while instance.app.machine_requests.get(2, 0) < 2:
                self.assertLess(time.monotonic(), deadline, instance.app.machine_requests)
                time.sleep(0.01)
            status, data = two.call("GET", "/api/v1/users/me")
            self.assertEqual((status, data.get("code")), (429, "TOO_MANY"))
            email, key = instance.bot_key()
            self.assertEqual(BotClient(instance.bot_port, email, key).call("GET", "/api/v1/users/me")[0], 200)
            self.assertEqual([f.result()[0] for f in held], [200, 200])
        self.assertEqual(two.call("GET", "/api/v1/users/me")[0], 200)
        deadline = time.monotonic() + 5
        while instance.app.machine_requests and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(instance.app.machine_requests, {})

    def test_a_wrong_key_is_written_down_once_a_minute(self) -> None:
        from zcb_console import bot_api

        instance = Instance(remote_bot_port=free_port())
        port = instance.app.remote_port
        self.addCleanup(instance.close)
        clock = [1000.0]
        original = bot_api._now
        bot_api._now = lambda: clock[0]
        self.addCleanup(setattr, bot_api, "_now", original)
        email, _ = instance.bot_key()
        wrong = BotClient(port, email, "x" * 48)
        with self.assertLogs("zcb_console", "WARNING") as logged:
            for _ in range(5):
                self.assertEqual(wrong.call("GET", "/api/v1/users/me")[0], 401)
            clock[0] += 61
            self.assertEqual(wrong.call("GET", "/api/v1/users/me")[0], 401)
        lines = [line for line in logged.output if "wrong or revoked key" in line]
        self.assertEqual(len(lines), 2, logged.output)
        self.assertIn("(4 more since the last such line)", lines[1])

    def test_no_key_keeps_no_place(self) -> None:
        from zcb_console.server import NEXT_REQUEST_SECONDS

        instance = Instance(remote_bot_port=free_port())
        port = instance.app.remote_port
        self.addCleanup(instance.close)
        handlers = {server.server_address[1]: server.RequestHandlerClass for server in instance.app.servers}
        self.assertEqual(handlers[port].idle_timeout, NEXT_REQUEST_SECONDS)
        for listener in (port, instance.bot_port):
            for headers in (b"", b"Authorization: Basic " + base64.b64encode(b"nobody@example.test:x") + b"\r\n"):
                sock = socket.create_connection(("127.0.0.1", listener), timeout=10)
                self.addCleanup(sock.close)
                sock.sendall(b"GET /api/v1/events HTTP/1.1\r\nHost: x\r\n" + headers + b"\r\n")
                data = b""
                while chunk := sock.recv(65536):
                    data += chunk
                self.assertTrue(data.startswith(b"HTTP/1.1 401"), data[:100])
