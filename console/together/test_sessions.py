
from __future__ import annotations

from together.harness import Browser, Events, PairCase


class SessionsEnd(PairCase):
    PEOPLE = (("ada", "owner"), ("ben", "member"))
    BACKENDS = ("claude",)
    SERVICE_SETTINGS = {**PairCase.SERVICE_SETTINGS, "ping_seconds": 2.0}

    def test_a_device_removed_from_the_page_loses_its_stream_at_once(self) -> None:
        first = self.enrolled("ada", "第一台")
        second = Browser(self.pair)
        status, answer = second.enrol(first.post("/auth/link", {})["url"], self.codes["ada"].code(), "第二台")
        self.assertEqual(status, 200, self.explain(str(answer)))
        stream, kept = Events(second), Events(first)
        self.addCleanup(stream.close)
        self.addCleanup(kept.close)
        other = next(d["id"] for d in first.get("/auth/state")["devices"] if not d["current"])
        self.assertEqual(first.json("POST", "/auth/revoke", {"device_id": other})[0], 200)
        self.assertTrue(stream.ended.wait(1.5), self.explain("the removed device's stream stayed open"))
        self.assertEqual(second.json("GET", "/c/conversations")[0], 401)
        self.assertFalse(kept.ended.is_set())
        self.assertEqual(first.json("POST", "/auth/logout", {})[0], 200)
        self.assertTrue(kept.ended.wait(1.5), self.explain("the stream of a session that signed out stayed open"))
        self.assertEqual(first.json("GET", "/c/me")[0], 401)

    def test_a_person_shut_out_from_the_command_line_loses_the_stream_by_the_next_ping(self) -> None:
        ben = self.enrolled("ben")
        stream = Events(ben)
        self.addCleanup(stream.close)
        cid = self.conversation(ben, "ben", "claude", "被请出去")
        self.pair.auth_admin("lock", "ben")
        self.assertEqual(ben.json("GET", "/c/me")[0], 401)
        self.assertTrue(stream.ended.wait(10), self.explain("the stream outlived the session by more than a ping"))
        status, _ = ben.json("POST", "/c/send", {"conversation": cid, "content": "还能发吗"})
        self.assertEqual(status, 401)
        self.pair.auth_admin("unlock", "ben")
        again = self.enrolled("ben")
        self.assertEqual([c["id"] for c in again.get("/c/conversations")["conversations"]], [cid])
