
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import quote

from together.harness import PairCase


class More(PairCase):
    PEOPLE = (("ada", "owner"), ("ben", "member"))

    def refused(self, browser, method: str, path: str, body=None) -> tuple[int, str]:
        status, answer = browser.json(method, path, body)
        return status, answer["code"]

    def test_search_and_the_page_around_a_hit(self) -> None:
        ada, ben = self.browser("ada"), self.browser("ben")
        hers = self.conversation(ada, "ada", "claude", "找东西")
        his = self.conversation(ben, "ben", "claude", "找东西")
        sent, answer = self.ask(ada, hers, "记一下暗号 tool 紫藤花")
        _, his_answer = self.ask(ben, his, "记一下暗号 tool 白玉兰")
        found = ada.get(f"/c/search?q={quote('紫藤花')}")
        self.assertEqual((found["has_more"], found["cut"]), (False, False))
        hits = found["hits"]
        self.assertEqual([hit["message"] for hit in hits], sorted((hit["message"] for hit in hits), reverse=True))
        self.assertLessEqual({answer["id"], sent}, {hit["message"] for hit in hits}, hits)
        self.assertEqual({(hit["title"], hit["conversation"], hit["match"]) for hit in hits}, {("找东西", hers, "紫藤花")})
        self.assertEqual(next(hit["from"] for hit in hits if hit["message"] == sent), "me")
        self.assertTrue(all(self.message(ada, hers, hit["message"])["kind"] != "progress" for hit in hits))
        self.assertEqual(ada.get(f"/c/search?q={quote('白玉兰')}")["hits"], [])
        self.assertEqual(ben.get(f"/c/search?q={quote('紫藤花')}")["hits"], [])
        self.assertEqual({hit["conversation"] for hit in ben.get(f"/c/search?q={quote('暗号')}")["hits"]}, {his})
        self.assertEqual(self.refused(ben, "GET", f"/c/search?q=x&conversation={hers}"), (404, "NOT_FOUND"))
        page = ada.get(f"/c/messages?conversation={hers}&around={sent}&limit=3")
        self.assertEqual(([m["id"] for m in page["messages"]][1], page["has_more"]), (sent, True))
        self.assertEqual(self.refused(ada, "GET", f"/c/messages?conversation={hers}&around={his_answer['id']}"),
                         (404, "NOT_FOUND"))
        self.assertEqual(self.refused(ben, "GET", f"/c/messages?conversation={hers}&around={sent}"), (404, "NOT_FOUND"))
        after = ada.get(f"/c/messages?conversation={hers}&after={sent}&limit=100")
        self.assertEqual((after["messages"][-1]["id"], after["has_newer"]), (ada.messages(hers)[-1]["id"], False))

    def test_pinning_is_each_persons_own(self) -> None:
        ada, ben = self.browser("ada"), self.browser("ben")
        hers = self.conversation(ada, "ada", "claude", "要置顶的")
        events = self.events(ada)
        his_events = self.events(ben)
        self.assertEqual(self.refused(ben, "POST", "/c/pin", {"conversation": hers, "pinned": True}), (404, "NOT_FOUND"))
        view = ada.post("/c/pin", {"conversation": hers, "pinned": True})["conversation"]
        self.assertEqual((view["pinned"], ada.conversation(hers)["pinned"]), (True, True))
        self.wait_for("the event of the pin", lambda: [e for e in events.all("conversation") if e["id"] == hers and e["pinned"]])
        self.assertEqual(self.refused(ben, "POST", "/c/pin", {"conversation": hers, "pinned": False}), (404, "NOT_FOUND"))
        self.assertTrue(ada.conversation(hers)["pinned"])
        self.assertEqual([e for e in his_events.all("conversation") if e["id"] == hers], [])
        _, answer = self.ask(ada, hers, "置顶以后还能用吗")
        self.assertIn("完成：置顶以后还能用吗", answer["content"])
        self.assertEqual(ada.post("/c/archive", {"conversation": hers, "archived": True})["conversation"]["pinned"], False)

    def test_the_directories_under_a_root_are_read_by_the_bot(self) -> None:
        ada, ben = self.browser("ada"), self.browser("ben")
        root = self.pair.work / "ben"
        for name in ("乙 项目", "alpha", ".cache"):
            (root / name).mkdir(exist_ok=True)
        (root / "notes.txt").write_text("a file is no directory\n", encoding="utf-8")
        link, inner = root / "到别人那里", root / "回自己这里"
        for made, target in ((link, self.pair.work / "ada"), (inner, root / "alpha")):
            if not made.is_symlink():
                os.symlink(target, made)
        listed = ben.get(f"/c/dirs?path={quote(str(root))}")
        self.assertEqual(listed, {"path": str(root), "dirs": ["alpha", "proj", "乙 项目", "回自己这里", ".cache"], "cut": False})
        self.assertEqual(ben.get(f"/c/dirs?path={quote(str(root / 'alpha'))}")["dirs"], [])
        made = ben.new(str(root / "乙 项目"), "claude", title="列出来的目录")
        self.bot_message(ben, made["id"], "已新建")
        for path in (str(self.pair.work / "ada"), str(self.pair.work), "/"):
            self.assertEqual(self.refused(ben, "GET", f"/c/dirs?path={quote(path)}"), (403, "FORBIDDEN"), path)
        self.assertEqual(self.refused(ben, "GET", f"/c/dirs?path={quote(str(root) + '/../ada')}"), (400, "BAD_REQUEST"))
        self.assertEqual(self.refused(ben, "GET", f"/c/dirs?path={quote(str(link))}"), (403, "FORBIDDEN"))
        self.assertEqual(self.refused(ben, "GET", f"/c/dirs?path={quote(str(link / 'proj'))}"), (403, "FORBIDDEN"))
        self.assertEqual(self.refused(ben, "GET", f"/c/dirs?path={quote(str(root / 'gone'))}"), (404, "NOT_FOUND"))
        self.assertEqual(self.refused(ben, "GET", f"/c/dirs?path={quote(str(root / 'notes.txt'))}"), (404, "NOT_FOUND"))
        self.assertIn("proj", ada.get(f"/c/dirs?path={quote(str(self.pair.work / 'ada'))}")["dirs"])
        self.assertEqual(self.refused(ada, "GET", f"/c/dirs?path={quote(str(root))}"), (403, "FORBIDDEN"))

    def test_ten_thousand_directories_are_cut(self) -> None:
        ada = self.browser("ada")
        big = self.pair.work / "ada" / "big"
        big.mkdir(exist_ok=True)
        for number in range(10_000):
            (big / f"d{number:05d}").mkdir(exist_ok=True)
        listed = ada.get(f"/c/dirs?path={quote(str(big))}")
        self.assertEqual((len(listed["dirs"]), listed["dirs"][0], listed["dirs"][-1], listed["cut"]),
                         (500, "d00000", "d00499", True))

    def test_an_effort_with_a_new_conversation(self) -> None:
        ada = self.browser("ada")
        made = ada.new(self.project("ada"), "claude", title="带强度的", effort="high")
        cid = made["id"]
        self.bot_message(ada, cid, "已新建")
        lines = [(m["action"], m["content"]) for m in ada.messages(cid) if m["kind"] == "action"]
        self.assertEqual(lines, [("new", f"/bot new claude {self.project('ada')}"), ("effort", "/bot effort high")])
        self.wait_for("the session's effort", lambda: ada.get(f"/c/info?conversation={cid}")["effort"] == "high")

    def test_a_branch_gets_a_conversation_of_its_own(self) -> None:
        ada, ben = self.browser("ada"), self.browser("ben")
        his = self.conversation(ben, "ben", "claude", "主线")
        before = [c["id"] for c in ben.get("/c/conversations")["conversations"]]
        self.assertEqual(self.refused(ben, "POST", "/c/fork", {"conversation": his}), (409, "UNBOUND"))
        self.assertEqual([c["id"] for c in ben.get("/c/conversations")["conversations"]], before)
        self.ask(ben, his, "主线的第一句 tool")
        self.assertEqual(self.refused(ada, "POST", "/c/fork", {"conversation": his}), (404, "NOT_FOUND"))
        self.assertEqual(self.refused(ben, "POST", "/c/fork", {"conversation": his, "title": "看看 preview"}),
                         (400, "BAD_REQUEST"))
        branch = ben.post("/c/fork", {"conversation": his, "title": "支线"})["conversation"]
        self.assertEqual((branch["title"], branch["backend"], branch["cwd"]), ("支线", "claude", self.project("ben")))
        intro = self.bot_message(ben, branch["id"], "分叉")
        self.assertIn("🍴", intro["content"])
        self.bot_message(ben, his, "已分叉到新会话")
        info, source = ben.get(f"/c/info?conversation={branch['id']}"), ben.get(f"/c/info?conversation={his}")
        self.assertEqual((info["bound"], info["cwd"]), (True, self.project("ben")))
        self.assertNotEqual(info["session_id"], source["session_id"])
        _, answer = self.ask(ben, branch["id"], "支线上接着说")
        self.assertIn("完成：支线上接着说", answer["content"])
        self.assertNotIn(branch["id"], [c["id"] for c in ada.get("/c/conversations")["conversations"]])
        self.assertEqual(self.refused(ada, "GET", f"/c/messages?conversation={branch['id']}"), (404, "NOT_FOUND"))
        self.assertFalse([c for c in ada.get("/c/conversations")["conversations"] if c["backend"] is None])

    def test_an_uploads_view_says_whether_it_is_a_picture(self) -> None:
        ada = self.browser("ada")
        self.assertIs(ada.upload("照片.png", b"\x89PNG made up")["image"], True)
        self.assertIs(ada.upload("便条.txt", b"made up")["image"], False)
        rows = {row["name"]: row["confirm"] for row in ada.get(
            f"/c/buttons?conversation={self.conversation(ada, 'ada', 'claude', '看按钮')}")["builtin"]}
        self.assertEqual([name for name, confirm in rows.items() if confirm],
                         ["close", "compact", "rewind", "restore", "discard"])
