
from __future__ import annotations

import base64
import http.client
import json
import re
from urllib.parse import quote, urlencode

from together.harness import PairCase
from together.pair import OtherMachine, free_port, reached


class TwoMachines(PairCase):
    BACKENDS = ("claude",)
    SERVICE_SETTINGS = {**PairCase.SERVICE_SETTINGS}

    @classmethod
    def setUpClass(cls) -> None:
        cls.SERVICE_SETTINGS = {**PairCase.SERVICE_SETTINGS, "remote_bot_port": free_port()}
        super().setUpClass()
        cls.other = OtherMachine(cls.pair, "家里")
        cls.other.setup()
        cls.addClassCleanup(cls.other.stop_bot)
        for directory in ("proj", "only-at-home"):
            (cls.other.work / "ada" / directory).mkdir(parents=True)
        cls.other.give_roots(cls.people["ada"], [str(cls.other.work / "ada")])
        cls.other.start_bot()

    def machines(self) -> dict[int, dict]:
        return {m["id"]: m for m in self.browser("ada").get("/c/me")["machines"]}

    def on(self, machine: int, cwd: str, title: str) -> int:
        ada = self.browser("ada")
        status, made = ada.json("POST", "/c/new", {"backend": "claude", "cwd": cwd, "title": title, "machine": machine})
        self.assertEqual(status, 200, self.explain(f"new on machine {machine}: {made}"))
        self.assertEqual(made["conversation"]["machine"], machine)
        self.bot_message(ada, made["conversation"]["id"], "已新建")
        return made["conversation"]["id"]

    def test_a_conversation_is_answered_only_by_its_machines_bot(self) -> None:
        ada = self.browser("ada")
        self.wait_for("both machines connected", lambda: all(m["connected"] for m in self.machines().values()))
        there = self.on(self.other.machine_id, str(self.other.work / "ada" / "proj"), "同名")
        self.assertEqual(ada.post("/c/rename", {"conversation": there, "title": "同名 家里"})["conversation"]["title"],
                         "同名 家里")
        here = self.on(1, self.project("ada"), "同名")
        self.assertNotEqual(here, there)
        _, said_here = self.ask(ada, here, "这句只给本机")
        _, said_there = self.ask(ada, there, "这句只给家里")
        self.assertIn("这句只给本机", said_here["content"])
        self.assertIn("这句只给家里", said_there["content"])
        self.assertTrue(reached(self.pair.home, "这句只给本机"))
        self.assertFalse(reached(self.pair.home, "这句只给家里"), "machine 1's CLI was given machine 2's words")
        self.assertTrue(reached(self.other.home, "这句只给家里"))
        self.assertFalse(reached(self.other.home, "这句只给本机"), "machine 2's CLI was given machine 1's words")
        self.assertEqual([t["user"] for t in ada.get(f"/c/history?conversation={here}")["turns"]], ["这句只给本机"])
        self.assertEqual([t["user"] for t in ada.get(f"/c/history?conversation={there}")["turns"]], ["这句只给家里"])
        info = ada.get(f"/c/info?conversation={there}")
        self.assertEqual(info.get("cwd"), str(self.other.work / "ada" / "proj"))

    def test_the_directory_picker_lists_each_machines_own(self) -> None:
        ada = self.browser("ada")
        self.wait_for("both machines connected", lambda: all(m["connected"] for m in self.machines().values()))
        home = ada.get(f"/c/dirs?machine={self.other.machine_id}&path={quote(str(self.other.work / 'ada'))}")
        self.assertEqual(sorted(home["dirs"]), ["only-at-home", "proj"])
        here = ada.get(f"/c/dirs?path={quote(str(self.pair.work / 'ada'))}")
        self.assertEqual(here["dirs"], ["proj"])
        status, data = ada.json("GET", f"/c/dirs?machine={self.other.machine_id}&path={quote(str(self.pair.work / 'ada'))}")
        self.assertEqual(status, 403, data)

    def test_machine_twos_key_gets_nothing_of_machine_ones(self) -> None:
        ada = self.browser("ada")
        here = self.on(1, self.project("ada"), "只在本机")
        secret = f"本机的秘密 {here}"
        self.ask(ada, here, secret)
        upload = ada.upload("本机.txt", b"machine one only")
        ada.send(here, f"[本机.txt]({upload['url']})")
        rc = (self.other.bot_dir / "keyfile").read_text()
        email, key = re.search(r"email=(.*)", rc).group(1).strip(), re.search(r"key=(.*)", rc).group(1).strip()
        auth = "Basic " + base64.b64encode(f"{email}:{key}".encode()).decode()

        def get(path: str) -> tuple[int, bytes]:
            conn = http.client.HTTPConnection("127.0.0.1", self.other.bot_port, timeout=30)
            try:
                conn.request("GET", path, headers={"Authorization": auth})
                response = conn.getresponse()
                return response.status, response.read()
            finally:
                conn.close()

        status, body = get("/api/v1/messages?" + urlencode({"anchor": "newest", "num_before": 5000, "num_after": 0,
                                                             "narrow": "[]"}))
        self.assertEqual(status, 200)
        self.assertNotIn(secret, body.decode("utf-8"))
        self.assertNotIn("只在本机", body.decode("utf-8"))
        status, body = get("/api/v1/messages?" + urlencode({"anchor": "newest", "num_before": 50, "num_after": 0,
                                                             "narrow": json.dumps([["topic", "只在本机"]])}))
        self.assertEqual((status, json.loads(body)["messages"]), (200, []))
        self.assertEqual(get(upload["url"])[0], 404)

    def test_zz_stopping_one_leaves_the_other_connected(self) -> None:
        self.wait_for("both machines connected", lambda: all(m["connected"] for m in self.machines().values()))
        self.other.stop_bot()
        try:
            self.wait_for("machine 2 away", lambda: not self.machines()[self.other.machine_id]["connected"])
            self.assertTrue(self.machines()[1]["connected"])
            self.assertEqual(self.browser("ada").get("/c/me")["bot"], {"connected": True})
        finally:
            self.other.start_bot()
        self.wait_for("machine 2 back", lambda: self.machines()[self.other.machine_id]["connected"])
