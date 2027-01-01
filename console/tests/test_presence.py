
from __future__ import annotations

import base64
import http.client
import socket
import threading
import time
import unittest

from tests.helpers import BotQueue, EventStream, Instance, LinkBot
from zcb_console.hub import AWAY_SECONDS, Hub


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.instance = Instance()
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.clock = Clock()
        self.app.hub.clock = self.app.link.clock = self.clock
        self.ada = self.instance.person("Ada", 1, role="owner")
        self.ben = self.instance.person("Ben", 2)

    def connected(self, phone=None) -> bool:
        status, data = (phone or self.ada).json("GET", "/c/me")
        self.assertEqual(status, 200, data)
        return data["bot"]["connected"]


class ConnectedTests(Base):
    def test_the_event_poll_makes_the_bot_there_for_forty_seconds(self) -> None:
        self.assertFalse(self.connected())
        queue = BotQueue(self.app)
        self.assertFalse(self.connected())
        queue.messages()
        self.assertTrue(self.connected())
        self.assertTrue(self.connected(self.ben))
        self.clock.now += AWAY_SECONDS
        self.assertTrue(self.connected())
        self.clock.now += 1.5
        self.assertFalse(self.connected())
        queue.messages()
        self.assertTrue(self.connected())

    def test_a_poll_that_is_waiting_counts_however_long_it_waits(self) -> None:
        queue = self.app.hub.register()
        held = threading.Thread(target=self.app.hub.poll, args=(queue.queue_id, -1),
                                kwargs={"block": True, "timeout": 5}, daemon=True)
        held.start()
        deadline = time.monotonic() + 5
        while not queue.polling:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.005)
        self.clock.now += 10 * AWAY_SECONDS
        self.assertTrue(self.connected())
        self.app.hub.deregister(queue.queue_id)
        held.join(5)
        self.assertTrue(self.connected())
        self.clock.now += AWAY_SECONDS + 1
        self.assertFalse(self.connected())

    def test_the_links_poll_alone_is_enough(self) -> None:
        with LinkBot(self.app, lambda op, args: None):
            self.assertTrue(self.connected())
        self.assertTrue(self.connected())
        self.clock.now += AWAY_SECONDS + 1
        self.assertFalse(self.connected())

    def test_a_poll_for_a_queue_that_is_gone_is_still_the_bot(self) -> None:
        self.assertIsNone(self.app.hub.poll("no-such-queue", -1, block=False, timeout=0))
        self.assertTrue(self.connected())

    def test_an_event_poll_whose_bot_has_left_ends_and_is_not_counted(self) -> None:
        hub = Hub(clock=self.clock)
        queue = hub.register()
        left = threading.Event()
        done: list = []
        held = threading.Thread(target=lambda: done.append(hub.poll(queue.queue_id, -1, block=True, timeout=30,
                                                                    gone=left.is_set)), daemon=True)
        held.start()
        deadline = time.monotonic() + 5
        while not queue.polling:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.005)
        self.clock.now += 10 * AWAY_SECONDS
        self.assertTrue(hub.bot_connected())
        left.set()
        held.join(5)
        self.assertFalse(held.is_alive(), "a poll whose Bot left was held on")
        self.assertFalse(hub.bot_connected())

    def test_the_bot_listener_notices_a_closed_connection(self) -> None:
        email, key = self.instance.bot_key()
        basic = "Basic " + base64.b64encode(f"{email}:{key}".encode()).decode()
        self.app.config.longpoll_seconds = 30.0
        queue = self.app.hub.register()
        conn = http.client.HTTPConnection("127.0.0.1", self.instance.bot_port, timeout=10)
        conn.request("GET", f"/api/v1/events?queue_id={queue.queue_id}&last_event_id=-1", headers={"Authorization": basic})
        deadline = time.monotonic() + 5
        while not queue.polling:
            self.assertLess(time.monotonic(), deadline, "the poll never arrived")
            time.sleep(0.005)
        conn.sock.shutdown(socket.SHUT_RDWR)
        conn.close()
        deadline = time.monotonic() + 5
        while queue.polling:
            self.assertLess(time.monotonic(), deadline, "the poll of a closed connection was held on")
            time.sleep(0.02)


class EventTests(Base):
    def test_every_stream_is_told_when_it_changes_and_not_for_one_missed_poll(self) -> None:
        hers, his = EventStream(self.ada), EventStream(self.ben)
        self.addCleanup(hers.close)
        self.addCleanup(his.close)
        queue = BotQueue(self.app)
        queue.messages()
        self.assertEqual(hers.until("bot"), {"machine": 1, "connected": True})
        self.assertEqual(his.until("bot"), {"machine": 1, "connected": True})
        self.clock.now += AWAY_SECONDS - 1
        time.sleep(0.2)
        queue.messages()
        self.clock.now += AWAY_SECONDS - 1
        time.sleep(0.2)
        conversation = self.ada.new("/srv/work/ada")
        self.assertEqual(hers.next()[0], "conversation")
        self.clock.now += 2
        self.assertEqual(hers.until("bot"), {"machine": 1, "connected": False})
        self.assertEqual(his.next(), ("bot", {"machine": 1, "connected": False}))
        self.assertFalse(self.connected())
        queue.messages()
        self.assertEqual(hers.until("bot"), {"machine": 1, "connected": True})
        self.assertEqual(conversation["busy"], False)


class AnswerTests(Base):
    def test_what_is_posted_while_the_bot_is_away_says_so(self) -> None:
        cid = self.ada.new("/srv/work/ada")["id"]
        status, sent = self.ada.send(cid, "Bot 不在的时候发的")
        self.assertEqual((status, sent), (200, {"id": sent["id"], "bot_away": True}))
        for path, body in (("/c/action", {"conversation": cid, "action": "status"}), ("/c/stop", {"conversation": cid})):
            status, pressed = self.ada.json("POST", path, body)
            self.assertEqual((status, pressed.get("bot_away")), (200, True), path)
        queue = BotQueue(self.app)
        self.assertEqual(len(self.ada.messages(cid)), 4)
        status, sent = self.ada.send(cid, "Bot 在的时候发的")
        self.assertEqual(queue.lines(), [("ada", "Bot 在的时候发的")])
        status, again = self.ada.send(cid, "又一条")
        self.assertEqual((status, again), (200, {"id": again["id"]}))
        self.assertEqual(self.ada.json("POST", "/c/stop", {"conversation": cid})[1].keys(), {"id"})
        self.clock.now += AWAY_SECONDS + 1
        self.assertTrue(self.ada.send(cid, "又不在了")[1]["bot_away"])


class WaitingTests(Base):

    SESSION = "0a1b2c3d-1111-2222-3333-444455556666"

    def waiting(self, phone, cid) -> list[tuple[str, bool]]:
        return [(m["content"], m.get("bot_away", False)) for m in phone.messages(cid)]

    def test_a_message_stored_while_the_bot_is_away_waits_until_it_is_back(self) -> None:
        stream = EventStream(self.ada)
        self.addCleanup(stream.close)
        status, made = self.ada.json("POST", "/c/new", {"backend": "claude", "cwd": "/srv/work/ada"})
        self.assertEqual((status, made["bot_away"], set(made)), (200, True, {"conversation", "bot_away"}))
        cid = made["conversation"]["id"]
        sent = self.ada.send(cid, "Bot 不在的时候发的")[1]["id"]
        self.assertEqual([stream.until("message")["bot_away"] for _ in range(2)], [True, True])
        self.assertEqual(self.waiting(self.ada, cid), [("/bot new claude /srv/work/ada", True), ("Bot 不在的时候发的", True)])
        queue = BotQueue(self.app)
        queue.messages()
        self.assertEqual(stream.until("bot"), {"machine": 1, "connected": True})
        self.assertEqual(self.waiting(self.ada, cid), [("/bot new claude /srv/work/ada", False), ("Bot 不在的时候发的", False)])
        self.assertNotIn("bot_away", self.ada.messages(cid)[0])
        self.app.chat.bot_send(self.instance.topic(cid), "已新建")
        self.ada.send(cid, "Bot 在的时候发的")
        self.assertEqual([waits for _, waits in self.waiting(self.ada, cid)], [False] * 4)
        self.clock.now += AWAY_SECONDS + 1
        self.assertEqual(stream.until("bot"), {"machine": 1, "connected": False})
        later = self.ada.send(cid, "又不在了")[1]["id"]
        self.assertEqual([waits for _, waits in self.waiting(self.ada, cid)], [False] * 4 + [True])
        self.assertEqual([row["id"] for row in self.app.store.all("SELECT id FROM messages WHERE away = 1")], [later])
        self.assertNotEqual(sent, later)

    def test_new_and_attach_say_it_and_do_not_when_the_bot_is_there(self) -> None:
        status, made = self.ada.json("POST", "/c/attach", {"backend": "claude", "session_id": self.SESSION})
        self.assertEqual((status, made["bot_away"]), (200, True))
        self.assertEqual(self.waiting(self.ada, made["conversation"]["id"]), [(f"/bot attach claude {self.SESSION}", True)])
        BotQueue(self.app).messages()
        for path, body in (("/c/new", {"backend": "claude", "cwd": "/srv/work/ada", "title": "在的时候"}),
                           ("/c/attach", {"backend": "codex", "session_id": self.SESSION})):
            status, made = self.ada.json("POST", path, body)
            self.assertEqual((status, set(made)), (200, {"conversation"}), path)
            self.assertEqual([waits for _, waits in self.waiting(self.ada, made["conversation"]["id"])], [False])

    def test_each_persons_own_messages(self) -> None:
        hers = self.ada.new("/srv/work/ada")["id"]
        his = self.ben.new("/srv/work/ben")["id"]
        self.ben.send(his, "ben 的")
        self.assertEqual(self.waiting(self.ada, hers), [("/bot new claude /srv/work/ada", True)])
        self.assertEqual(self.waiting(self.ben, his), [("/bot new claude /srv/work/ben", True), ("ben 的", True)])
        self.assertEqual(self.ada.json("GET", f"/c/messages?conversation={his}")[0], 404)

    def test_the_marks_of_before_a_restart_go_when_the_bot_is_first_seen(self) -> None:
        cid = self.ada.new("/srv/work/ada")["id"]
        self.assertEqual(self.waiting(self.ada, cid), [("/bot new claude /srv/work/ada", True)])
        stream = EventStream(self.ada)
        self.addCleanup(stream.close)
        with LinkBot(self.app, lambda op, args: None):
            self.assertEqual(stream.until("bot"), {"machine": 1, "connected": True})
            self.assertEqual(self.app.store.all("SELECT id FROM messages WHERE away = 1"), [])


if __name__ == "__main__":
    unittest.main()
