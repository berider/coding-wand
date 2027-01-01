
from __future__ import annotations

import time

from together.harness import PairCase


ABOUT_NO_CONVERSATION = ("bot", "device")


class TwoPeople(PairCase):
    PEOPLE = (("ada", "owner"), ("ben", "member"))

    def test_one_never_sees_the_others(self) -> None:
        ada, ben = self.browser("ada"), self.browser("ben")
        bens_events = self.events(ben)
        adas_events = self.events(ada)
        hers = self.conversation(ada, "ada", "claude", "同名")
        his = self.conversation(ben, "ben", "claude", "同名")
        sent_hers = ada.send(hers, "ada 的秘密 tool 一")
        sent_his = ben.send(his, "ben 的秘密 tool 二")
        self.bot_message(ada, hers, "完成：ada 的秘密 tool 一", after=sent_hers)
        self.bot_message(ben, his, "完成：ben 的秘密 tool 二", after=sent_his)
        self.settled(ada, hers, sent_hers)
        self.settled(ben, his, sent_his)
        info_hers, info_his = ada.get(f"/c/info?conversation={hers}"), ben.get(f"/c/info?conversation={his}")
        self.assertNotEqual(info_hers["session_id"], info_his["session_id"])
        self.assertEqual((info_hers["cwd"], info_his["cwd"]), (self.project("ada"), self.project("ben")))
        self.assertEqual([t["user"] for t in ada.get(f"/c/history?conversation={hers}")["turns"]], ["ada 的秘密 tool 一"])
        self.assertEqual([t["user"] for t in ben.get(f"/c/history?conversation={his}")["turns"]], ["ben 的秘密 tool 二"])

        self.assertEqual([c["id"] for c in ada.get("/c/conversations")["conversations"]], [hers])
        self.assertEqual([c["id"] for c in ben.get("/c/conversations")["conversations"]], [his])
        self.assertFalse(any("ada" in m["content"] for m in ben.messages(his)))
        self.assertFalse(any("ben 的" in m["content"] for m in ada.messages(hers)))

        for path in (f"/c/messages?conversation={hers}", f"/c/info?conversation={hers}",
                     f"/c/history?conversation={hers}", f"/c/commands?conversation={hers}"):
            status, answer = ben.json("GET", path)
            self.assertEqual((path, status, answer["code"]), (path, 404, "NOT_FOUND"))
        before = len(ada.messages(hers))
        for path, body in (("/c/send", {"content": "混进来"}), ("/c/action", {"action": "stop"}), ("/c/stop", {}),
                           ("/c/rename", {"title": "改名"}), ("/c/archive", {"archived": True}), ("/c/read", {})):
            status, answer = ben.json("POST", path, {"conversation": hers, **body})
            self.assertEqual((path, status, answer["code"]), (path, 404, "NOT_FOUND"))
        self.assertEqual(len(ada.messages(hers)), before)
        self.assertEqual(ada.conversation(hers)["title"], "同名")

        self.assertEqual(ben.json("GET", "/c/sessions")[0:1] + (ben.json("GET", "/c/sessions")[1]["code"],),
                         (403, "FORBIDDEN"))
        status, answer = ben.json("POST", "/c/attach", {"backend": "claude", "session_id": info_hers["session_id"]})
        self.assertEqual((status, answer["code"]), (403, "FORBIDDEN"))
        choices = ben.get("/c/choices")
        self.assertEqual(choices["workspace_roots"], [str(self.pair.work / "ben")])
        self.assertEqual(choices["recent_dirs"], [self.project("ben")])
        status, answer = ben.json("POST", "/c/new", {"backend": "claude", "cwd": self.project("ada")})
        self.assertEqual((status, answer["code"]), (403, "FORBIDDEN"))
        self.assertEqual([c["id"] for c in ben.get("/c/conversations")["conversations"]], [his])

        listed = {s["session_id"]: s for s in ada.get("/c/sessions")["sessions"]}
        self.assertEqual(listed[info_hers["session_id"]]["conversation"], hers)
        self.assertIsNone(listed[info_his["session_id"]]["conversation"])

        time.sleep(2.0)
        for stream, own, foreign in ((bens_events, his, "ada 的秘密"), (adas_events, hers, "ben 的秘密")):
            with stream.lock:
                got = list(stream.events)
            self.assertTrue([name for name, _ in got if name in ("message", "conversation")], got)
            for name, data in got:
                self.assertNotIn(foreign, str(data), name)
                if name in ABOUT_NO_CONVERSATION:
                    self.assertNotIn("conversation", data, (name, data))
                else:
                    self.assertEqual(data["id"] if name == "conversation" else data.get("conversation"), own, (name, data))
