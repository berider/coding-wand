
from __future__ import annotations

import socket
import threading
import time
import unittest

from tests.fake_auth import COOKIE
from tests.helpers import EventStream, Instance
from zcb_console import chat as chat_module
from zcb_console import hub as hub_module
from zcb_console.config import BOT_USER_ID
from zcb_console.hub import Hub

CARD = "**Claude Code · 本轮进度**\n\n**1. 状态**\n开始了\n\n*已记录 1 条事件。任务仍在运行。 · 回合 1a2b3c4d*"


class EventTests(unittest.TestCase):
    def setUp(self) -> None:
        self.instance = Instance()
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.ada = self.instance.person("Ada", 1, role="owner")
        self.ben = self.instance.person("Ben", 2)

    def stream(self, phone) -> EventStream:
        stream = EventStream(phone)
        self.addCleanup(stream.close)
        self.assertEqual(stream.response.status, 200)
        self.assertEqual(stream.line(), b": connected\n")
        self.assertEqual(stream.line(), b"\n")
        return stream

    def test_the_four_kinds(self) -> None:
        self.addCleanup(setattr, chat_module, "BUSY_SETTLE_SECONDS", chat_module.BUSY_SETTLE_SECONDS)
        chat_module.BUSY_SETTLE_SECONDS = 0.05
        stream = self.stream(self.ada)
        self.assertEqual(stream.headers["content-type"], "text/event-stream; charset=utf-8")
        self.assertEqual(stream.headers["cache-control"], "no-store")
        self.assertEqual(stream.headers["x-accel-buffering"], "no")
        view = self.ada.new("/srv/work/ada/proj")
        self.assertEqual(stream.next(), ("conversation", view))
        name, line = stream.next()
        self.assertEqual((name, line["kind"], line["action"], line["content"], line["conversation"]),
                         ("message", "action", "new", "/bot new claude /srv/work/ada/proj", view["id"]))
        mine = self.ada.send(view["id"], "你好", client_id="c-1")[1]["id"]
        self.assertEqual(stream.next(), ("message", self.ada.messages(view["id"])[-1]))
        card = self.app.chat.bot_send("proj", CARD)
        name, shown = stream.next()
        self.assertEqual((name, shown["id"], shown["from"], shown["kind"]), ("message", card, "bot", "progress"))
        self.app.chat.bot_edit(card, CARD.replace("开始了", "读文件"))
        name, update = stream.next()
        self.assertEqual(name, "update")
        self.assertEqual(set(update), {"id", "conversation", "content", "edited", "kind", "uploads",
                                       "card"})
        self.assertEqual((update["id"], update["conversation"], update["kind"], update["uploads"]),
                         (card, view["id"], "progress", []))
        self.assertIn("读文件", update["content"])
        self.assertIsInstance(update["edited"], float)
        self.app.chat.bot_react(mine, "eyes", remove=False)
        self.assertEqual(stream.next(), ("reactions", {"id": mine, "conversation": view["id"], "reactions": ["eyes"]}))
        name, busy = stream.next()
        self.assertEqual((name, busy["id"], busy["busy"]), ("conversation", view["id"], True))
        self.app.chat.bot_react(mine, "eyes", remove=True)
        self.app.chat.bot_react(mine, "check", remove=False)
        seen = [stream.next() for _ in range(3)]
        self.assertEqual([data for name, data in seen if name == "reactions"],
                         [{"id": mine, "conversation": view["id"], "reactions": []},
                          {"id": mine, "conversation": view["id"], "reactions": ["check"]}])
        self.assertEqual([data["busy"] for name, data in seen if name == "conversation"], [False])
        answer = self.app.chat.bot_send("proj", "做完了")
        self.assertEqual(stream.next()[1]["id"], answer)
        self.assertEqual(stream.until("conversation")["unread"], True)
        self.ada.json("POST", "/c/read", {"conversation": view["id"]})
        self.assertEqual(stream.next()[1]["unread"], False)
        self.ada.json("POST", "/c/rename", {"conversation": view["id"], "title": "新名字"})
        self.assertEqual(stream.next()[1]["title"], "新名字")
        self.assertEqual(stream.next()[1]["action"], "rename")
        self.ada.json("POST", "/c/archive", {"conversation": view["id"], "archived": True})
        name, archived = stream.next()
        self.assertEqual((name, archived["archived"], archived["title"]), ("conversation", True, "新名字"))

    def test_busy_swapping_marks_does_not_flicker(self) -> None:
        self.addCleanup(setattr, chat_module, "BUSY_SETTLE_SECONDS", chat_module.BUSY_SETTLE_SECONDS)
        chat_module.BUSY_SETTLE_SECONDS = 0.2
        view = self.ada.new("/srv/work/ada/proj")
        mine = self.ada.send(view["id"], "干活")[1]["id"]
        stream = self.stream(self.ada)
        self.app.chat.bot_react(mine, "hourglass", remove=False)
        self.assertEqual(stream.until("conversation")["busy"], True)
        self.app.chat.bot_react(mine, "hourglass", remove=True)
        self.app.chat.bot_react(mine, "eyes", remove=False)
        time.sleep(0.3)
        marker = self.ada.send(view["id"], "还在跑吗")[1]["id"]
        seen = []
        while (event := stream.next()) != ("message", self.ada.messages(view["id"])[-1]):
            seen.append(event)
        self.assertEqual(event[1]["id"], marker)
        self.assertEqual([name for name, _ in seen], ["reactions", "reactions"])
        self.app.chat.bot_react(mine, "eyes", remove=True)
        self.app.chat.bot_react(mine, "check", remove=False)
        self.assertEqual(stream.until("conversation")["busy"], False)

    def test_a_comment_line_keeps_an_idle_stream_open(self) -> None:
        self.app.config.ping_seconds = 0.05
        stream = self.stream(self.ada)
        self.assertEqual([stream.line() for _ in range(4)], [b": ping\n", b"\n", b": ping\n", b"\n"])

    def test_an_open_stream_leaves_the_daily_renewal_to_a_request_that_can_carry_the_cookie(self) -> None:
        self.app.config.ping_seconds = 0.05
        stream = self.stream(self.ada)
        self.instance.auth.due.add(self.ada.cookie)
        self.assertEqual([stream.line() for _ in range(6)], [b": ping\n", b"\n"] * 3)
        self.assertIn(self.ada.cookie, self.ada.request("GET", "/c/me")[1].get("set-cookie", ""))

    def test_nobody_gets_another_persons_events(self) -> None:
        hers = self.ada.new("/srv/work/ada/proj")
        his = self.ben.new("/srv/work/ben", title="他的")
        bens = self.stream(self.ben)
        second = self.instance.device("Ada", 1, role="owner")
        adas, other = self.stream(self.ada), self.stream(second)
        mine = self.ada.send(hers["id"], "私密")[1]["id"]
        card = self.app.chat.bot_send("proj", CARD)
        self.app.chat.bot_edit(card, CARD + "\n更多")
        self.app.chat.bot_react(mine, "eyes", remove=False)
        self.app.chat.bot_send("proj", "只给 Ada 的回答")
        self.ada.json("POST", "/c/rename", {"conversation": hers["id"], "title": "秘密项目"})
        self.ada.json("POST", "/c/archive", {"conversation": hers["id"], "archived": True})
        self.ada.new("/srv/work/ada/another")
        marker = self.ben.send(his["id"], "Ben 自己的")[1]["id"]
        name, first = bens.next()
        self.assertEqual((name, first["id"], first["conversation"]), ("message", marker, his["id"]))
        for stream in (adas, other):
            self.assertEqual(stream.until("message")["content"], "私密")
            self.assertEqual(stream.until("update")["id"], card)
            self.assertEqual(stream.until("reactions")["id"], mine)

    def test_a_device_enrolled_is_told_to_every_page_of_its_person_and_to_nobody_else(self) -> None:
        self.assertEqual(self.app.auth.on_enrolled, self.app.device_enrolled)
        his = self.ben.new("/srv/work/ben", title="他的")
        bens = self.stream(self.ben)
        second = self.instance.device("Ada", 1, role="owner")
        adas, other = self.stream(self.ada), self.stream(second)
        before = time.time()
        self.app.auth.on_enrolled(1, 7, "陌生的手机")
        self.app.auth.on_enrolled(99, 8, "不是这里的人")
        for stream in (adas, other):
            name, data = stream.next()
            self.assertEqual((name, set(data)), ("device", {"what", "device", "ts"}))
            self.assertEqual((data["what"], data["device"]), ("enrolled", {"id": 7, "name": "陌生的手机"}))
            self.assertTrue(before <= data["ts"] <= time.time())
        marker = self.ben.send(his["id"], "Ben 自己的")[1]["id"]
        name, first = bens.next()
        self.assertEqual((name, first["id"]), ("message", marker))

    def test_a_session_that_ends_has_its_streams_closed(self) -> None:
        view = self.ada.new("/srv/work/ada/proj")
        second = self.instance.device("Ada", 1, role="owner")
        ending, staying = self.stream(self.ada), self.stream(second)
        started = time.monotonic()
        self.instance.auth.end(self.ada.cookie)
        self.assertIsNone(ending.next())
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(self.ada.json("GET", "/c/me")[0], 401)
        second.send(view["id"], "还在")
        self.assertEqual(staying.next()[1]["content"], "还在")

    def test_a_session_gone_without_a_word_ends_the_stream_at_its_next_write(self) -> None:
        view = self.ada.new("/srv/work/ada/proj")
        stream = self.stream(self.ada)
        second = self.instance.device("Ada", 1, role="owner")
        del self.instance.auth.sessions[self.ada.cookie]
        second.send(view["id"], "这条不该再送到")
        self.assertIsNone(stream.next())

    def test_a_dropped_stream_frees_its_thread(self) -> None:
        self.app.config.ping_seconds = 0.05
        before = threading.active_count()
        sock = socket.create_connection(("127.0.0.1", self.instance.phone_port), timeout=5)
        sock.sendall(f"GET /c/events HTTP/1.1\r\nHost: x\r\nCookie: {COOKIE}={self.ada.cookie}\r\n\r\n".encode())
        self.assertIn(b"200", sock.recv(100))
        self.assertEqual(len([s for s in self.app.hub.subscribers if s.alive]), 1)
        sock.close()
        deadline = time.monotonic() + 5
        while (self.app.hub.subscribers or threading.active_count() > before) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.app.hub.subscribers, [])
        self.assertLessEqual(threading.active_count(), before)


class HubTests(unittest.TestCase):
    def test_streams_per_session_and_per_person(self) -> None:
        hub = Hub(max_streams_per_user=4, max_streams_per_session=3)
        subs = [hub.subscribe(10, "s1") for _ in range(4)]
        self.assertEqual([s.alive for s in subs], [False, True, True, True])
        other = hub.subscribe(10, "s2")
        self.assertEqual([s.alive for s in subs] + [other.alive], [False, True, True, True, True])
        hub.subscribe(10, "s4")
        self.assertEqual([s.alive for s in subs] + [other.alive], [False, False, True, True, True])
        self.assertTrue(hub.subscribe(11, "s3").alive)
        hub.end_streams("s1")
        self.assertEqual([s.alive for s in subs], [False] * 4)
        self.assertIsNone(hub.next_events(subs[3], 0.01))
        self.assertEqual(hub.next_events(other, 0.01), [])

    def test_a_stream_that_does_not_drain_is_ended(self) -> None:
        self.addCleanup(setattr, hub_module, "MAX_SUBSCRIBER_EVENTS", hub_module.MAX_SUBSCRIBER_EVENTS)
        hub_module.MAX_SUBSCRIBER_EVENTS = 5
        hub = Hub()
        slow, quick = hub.subscribe(10, "s1"), hub.subscribe(10, "s2")
        for n in range(5):
            hub.publish_phone(10, "message", {"id": n})
        self.assertEqual(len(hub.next_events(quick, 0.01)), 5)
        hub.publish_phone(10, "message", {"id": 5})
        self.assertIsNone(hub.next_events(slow, 0.01))
        self.assertEqual(hub.next_events(quick, 0.01), [("message", {"id": 5})])

    def test_the_bot_has_a_few_queues_and_the_one_unused_longest_goes(self) -> None:
        self.assertEqual(hub_module.MAX_QUEUES, 4)
        hub = Hub()
        queues = [hub.register() for _ in range(4)]
        for age, queue in zip((40, 10, 30, 20), queues):
            queue.last_used = time.monotonic() - age
        queues[0].polling = 1
        fifth = hub.register()
        self.assertEqual(set(hub.queues), {queues[0].queue_id, queues[1].queue_id, queues[3].queue_id, fifth.queue_id})
        self.assertFalse(queues[2].alive)
        for _ in range(20):
            hub.register()
        self.assertEqual(len(hub.queues), 4)
        self.assertIn(queues[0].queue_id, hub.queues)
        for queue in hub.queues.values():
            queue.polling = 1
        hub.register()
        self.assertEqual(len(hub.queues), 4)

    def test_the_bots_queue_overflows_into_a_new_registration(self) -> None:
        self.addCleanup(setattr, hub_module, "MAX_QUEUE_EVENTS", hub_module.MAX_QUEUE_EVENTS)
        hub_module.MAX_QUEUE_EVENTS = 3
        hub = Hub()
        queue = hub.register()
        for n in range(4):
            hub.publish_bot({"type": "message", "message": {"id": n, "sender_id": BOT_USER_ID}})
        self.assertIsNone(hub.poll(queue.queue_id, -1, block=False, timeout=0))
        fresh = hub.register()
        self.assertEqual([e["type"] for e in hub.poll(fresh.queue_id, -1, block=False, timeout=0)], ["heartbeat"])


if __name__ == "__main__":
    unittest.main()
