
from __future__ import annotations

import re
from pathlib import Path

from together.harness import Browser, PairCase

PNG = b"\x89PNG\r\n\x1a\n"


class Files(PairCase):
    PEOPLE = (("ada", "owner"), ("ben", "member"))

    def an_upload_reaches_the_cli(self, backend: str) -> None:
        ada = self.browser("ada")
        payload = f"附件内容 2031-02-03 给 {backend}\n".encode("utf-8")
        upload = ada.upload("便条 1.txt", payload)
        self.assertEqual((upload["name"], upload["size"]), ("便条 1.txt", len(payload)))
        cid = self.conversation(ada, "ada", backend, f"附件 {backend}")
        sent, answer = self.ask(ada, cid, "请看附件", uploads=[upload["id"]])
        mine = self.message(ada, cid, sent)
        self.assertEqual(mine["content"], f"请看附件\n[便条 1.txt]({upload['url']})")
        self.assertEqual(mine["uploads"], [upload])
        told = re.search(r"- (/\S.*?)（原名 便条 1\.txt，", answer["content"])
        self.assertIsNotNone(told, self.explain(f"no attachment in the prompt: {answer['content'][:400]}"))
        self.assertEqual(Path(told.group(1)).read_bytes(), payload)
        self.assertTrue(told.group(1).startswith(str(self.pair.bot_dir / "data" / "attachments")), told.group(1))

    def test_an_upload_reaches_claude(self) -> None:
        self.an_upload_reaches_the_cli("claude")

    def test_an_upload_reaches_codex(self) -> None:
        self.an_upload_reaches_the_cli("codex")

    def test_an_upload_reaches_antigravity(self) -> None:
        self.an_upload_reaches_the_cli("antigravity")

    def fetched_by_its_owner_only(self, owner: Browser, other: Browser, upload: dict, content: bytes) -> None:
        status, headers, body = owner.request("GET", upload["url"])
        self.assertEqual((status, body), (200, content))
        self.assertIn("sandbox", headers["content-security-policy"])
        self.assertEqual(headers["x-content-type-options"], "nosniff")
        status, answer = other.json("GET", upload["url"])
        self.assertEqual((status, answer["code"]), (404, "NOT_FOUND"))
        self.assertEqual(Browser(self.pair).json("GET", upload["url"])[0], 401)

    def test_a_file_the_turn_produces_is_its_conversations_owners(self) -> None:
        ada, ben = self.browser("ada"), self.browser("ben")
        cid = self.conversation(ada, "ada", "claude", "产出")
        sent, _ = self.ask(ada, cid, "write image please")
        post = self.wait_for("the produced file in the conversation", lambda: next(
            (m for m in ada.messages(cid) if m["id"] > sent and m["from"] == "bot" and m["uploads"]), None))
        self.assertEqual([(u["name"], u["type"], u["size"]) for u in post["uploads"]], [("plot.png", "image/png", len(PNG))])
        self.assertIn(f"![plot.png]({post['uploads'][0]['url']})", post["content"])
        self.fetched_by_its_owner_only(ada, ben, post["uploads"][0], PNG)
        sent, _ = self.ask(ada, cid, "agent-send it now")
        handed = self.wait_for("the file handed over mid-turn", lambda: next(
            (m for m in ada.messages(cid) if m["id"] > sent and m["from"] == "bot" and m["uploads"]), None))
        self.assertEqual(handed["uploads"][0]["name"], "clip.png")
        self.fetched_by_its_owner_only(ada, ben, handed["uploads"][0], PNG + b"clip")

        theirs = self.conversation(ben, "ben", "claude", "别人的")
        before = len(ben.messages(theirs))
        url = post["uploads"][0]["url"]
        for body in ({"content": "看这个", "uploads": [post["uploads"][0]["id"]]}, {"content": "看这个", "uploads": [url]},
                     {"content": f"看这个 [x]({url})"}, {"content": f"![]({self.pair.origin}{url})"}):
            status, answer = ben.json("POST", "/c/send", {"conversation": theirs, **body})
            self.assertEqual((body, status, answer["code"]), (body, 404, "NOT_FOUND"))
        self.assertEqual(len(ben.messages(theirs)), before)
        note = ben.upload("ben.txt", b"made up, ben's")
        self.fetched_by_its_owner_only(ben, ada, note, b"made up, ben's")
