
from __future__ import annotations

import time
import uuid

from together.harness import PairCase


class BotAway(PairCase):
    def test_the_page_is_told_when_the_bot_goes_and_when_it_is_back(self) -> None:
        ada = self.browser("ada")
        cid = self.conversation(ada, "ada", "claude", "不在")
        events = self.events(ada)
        self.assertEqual(ada.get("/c/me")["bot"], {"connected": True})
        time.sleep(1.5)
        base = len(events.all("bot"))
        self.assertEqual(events.all("bot"), [{"machine": 1, "connected": True}][:base])
        self.pair.stop_bot()
        stopped = time.monotonic()
        pressed = ada.post("/c/action", {"conversation": cid, "action": "status"})
        self.assertEqual(list(pressed), ["id"])
        self.assertEqual(ada.get("/c/me")["bot"], {"connected": True})
        self.assertEqual(events.all("bot")[base:], [])
        told = self.wait_for("the `bot` event after 40 s without the Bot", lambda: events.all("bot")[base:], timeout=80)
        self.assertEqual(told, [{"machine": 1, "connected": False}])
        self.assertGreater(time.monotonic() - stopped, 30, "told before the 40 s were over")
        self.assertEqual(ada.get("/c/me")["bot"], {"connected": False})
        sent = ada.post("/c/send", {"conversation": cid, "content": "Bot 不在时发的", "client_id": str(uuid.uuid4())})
        self.assertIs(sent.get("bot_away"), True)
        self.assertIs(ada.post("/c/stop", {"conversation": cid}).get("bot_away"), True)
        self.assertIs(self.message(ada, cid, sent["id"]).get("bot_away"), True)
        status, made = ada.json("POST", "/c/new", {"backend": "claude", "cwd": self.project("ada"), "title": "不在时建的"})
        self.assertEqual((status, made.get("bot_away")), (200, True))
        self.assertEqual([m.get("bot_away") for m in ada.messages(made["conversation"]["id"])], [True])
        self.pair.start_bot()
        self.wait_for("the `bot` event of its return", lambda: events.all("bot")[base + 1:], timeout=30)
        self.assertEqual(events.all("bot")[base:], [{"machine": 1, "connected": False}, {"machine": 1, "connected": True}])
        self.assertEqual(ada.get("/c/me")["bot"], {"connected": True})
        self.bot_message(ada, cid, "后端：claude", after=pressed["id"])
        self.settled(ada, cid, sent["id"])
        self.assertNotIn("bot_away", ada.post("/c/stop", {"conversation": cid}))
        self.assertNotIn("bot_away", self.message(ada, cid, sent["id"]))
        self.bot_message(ada, made["conversation"]["id"], "已新建")
        self.assertNotIn("bot_away", ada.messages(made["conversation"]["id"])[0])
