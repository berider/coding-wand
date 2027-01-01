
from __future__ import annotations

import unittest
from unittest import mock
from urllib.parse import quote

from tests.helpers import Instance, Phone
from zcb_console import chat, search, store
from zcb_console.uploads import Stored

CARD = "**Claude Code · 本轮进度**\n\n**1. 状态**\n在找 needle 这个词\n\n*已记录 1 条事件。任务仍在运行。 · 回合 1a2b3c4d*"
ASK = "**❓ 待你处理 · Claude Code**（1 件）\n\n**1.** needle 要不要留着？回「留」或「不留」\n*（进度第 2 条 · 20:55）*\n\n*回合 1a2b3c4d*"


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.instance = Instance()
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.ada = self.instance.person("Ada", 1, role="owner", roots=("/srv/work/ada",))
        self.ben = self.instance.person("Ben", 2)
        self.one = self.ada.new("/srv/work/ada", title="甲")["id"]
        self.two = self.ada.new("/srv/work/ada", title="乙")["id"]
        self.his = self.ben.new("/srv/work/ben", title="甲")["id"]

    def say(self, phone: Phone, conversation: int, text: str) -> int:
        status, data = phone.send(conversation, text)
        self.assertEqual(status, 200, data)
        return data["id"]

    def bot(self, conversation: int, text: str) -> int:
        return self.app.chat.bot_send(self.instance.topic(conversation), text)

    def find(self, phone: Phone, q: str, extra: str = "") -> dict:
        status, data = phone.json("GET", f"/c/search?q={quote(q)}{extra}")
        self.assertEqual(status, 200, data)
        return data

    def ids(self, phone: Phone, q: str, extra: str = "") -> list[int]:
        return [hit["message"] for hit in self.find(phone, q, extra)["hits"]]

    def code(self, answer: tuple[int, dict]) -> tuple[int, str]:
        return answer[0], answer[1]["code"]


class SearchTests(Base):
    def test_a_hit_and_what_it_says(self) -> None:
        mine = self.say(self.ada, self.one, "先看一下 部署脚本 在哪里")
        theirs = self.bot(self.two, "找到了：\n\n部署脚本\t在 `tools/` 下面，一共三个。")
        data = self.find(self.ada, "部署脚本")
        self.assertEqual((data["has_more"], data["cut"]), (False, False))
        first, second = data["hits"]
        row = self.app.store.message(theirs)
        self.assertEqual(first, {"conversation": self.two, "title": "乙", "message": theirs, "ts": row["ts"], "from": "bot",
                                 "before": "找到了： ", "match": "部署脚本", "after": " 在 `tools/` 下面，一共三个。",
                                 "parts": ["找到了： ", "部署脚本", " 在 `tools/` 下面，一共三个。"]})
        self.assertEqual((second["conversation"], second["title"], second["message"], second["from"]),
                         (self.one, "甲", mine, "me"))
        self.assertEqual((second["before"], second["match"], second["after"]), ("先看一下 ", "部署脚本", " 在哪里"))

    def test_newest_first_in_pages_of_thirty(self) -> None:
        self.app.config.messages_per_minute = 1000
        sent = [self.say(self.ada, self.one if i % 2 else self.two, f"第 {i} 条 marker") for i in range(29)]
        sent += [self.bot(self.one, f"回答 {i} marker") for i in range(6)]
        first = self.find(self.ada, "marker")
        self.assertEqual(([hit["message"] for hit in first["hits"]], first["has_more"]), (sent[::-1][:30], True))
        rest = self.find(self.ada, "marker", f"&before={first['hits'][-1]['message']}")
        self.assertEqual(([hit["message"] for hit in rest["hits"]], rest["has_more"]), (sent[::-1][30:], False))
        self.assertEqual(search.PAGE, 30)

    def test_one_person_never_finds_the_others(self) -> None:
        hers = self.say(self.ada, self.one, "ada 的秘密 secret-word")
        self.bot(self.one, "收到 secret-word")
        own = self.say(self.ben, self.his, "ben 自己的 secret-word")
        self.assertEqual(self.ids(self.ben, "secret-word"), [own])
        self.assertEqual(self.ids(self.ben, "ada 的秘密"), [])
        self.assertEqual(self.ids(self.ben, "secret-word", f"&before={hers + 1}"), [])
        self.assertEqual(self.code(self.ben.json("GET", f"/c/search?q=secret-word&conversation={self.one}")),
                         (404, "NOT_FOUND"))
        self.assertEqual(self.app.store.search(11, ["secret-word"], conversation_id=self.one, before=None, limit=31,
                                               seconds=5), ([], False))
        self.assertEqual(len(self.ids(self.ada, "secret-word")), 2)

    def test_a_plain_substring(self) -> None:
        chinese = self.say(self.ada, self.one, "把会话置顶功能做完")
        latin = self.say(self.ada, self.one, "Check the README File")
        percent = self.say(self.ada, self.one, "完成了 100% 的工作_量 a\\b")
        other = self.say(self.ada, self.one, "完成了 1000 的工作量 axb")
        self.assertEqual(self.ids(self.ada, "话置顶功"), [chinese])
        self.assertEqual(self.ids(self.ada, "readme file"), [latin])
        self.assertEqual(self.ids(self.ada, "README FILE"), [latin])
        self.assertEqual(self.find(self.ada, '"readme file"')["hits"][0]["match"], "README File")
        self.assertEqual(self.ids(self.ada, "100%"), [percent])
        self.assertEqual(self.ids(self.ada, "工作_量"), [percent])
        self.assertEqual(self.ids(self.ada, "a\\b"), [percent])
        self.assertEqual(self.ids(self.ada, "%"), [percent])
        self.assertEqual(self.ids(self.ada, "_"), [percent])
        self.assertEqual(self.ids(self.ada, "  工作量  "), [other])
        self.assertEqual(self.ids(self.ada, "没有这个词"), [])

    def test_every_word_in_any_order(self) -> None:
        both = self.say(self.ada, self.one, "先跑测试，再把 Harbor 的部署脚本改了")
        self.say(self.ada, self.one, "只有部署脚本")
        self.say(self.ada, self.two, "只有 harbor")
        turned = self.bot(self.two, "部署脚本在 harbor/tools 里")
        self.assertEqual(self.ids(self.ada, "harbor 部署脚本"), [turned, both])
        self.assertEqual(self.ids(self.ada, "部署脚本\u3000HARBOR"), [turned, both])
        self.assertEqual(self.ids(self.ada, "harbor 部署脚本 测试"), [both])
        self.assertEqual(self.ids(self.ada, "harbor 部署脚本 没有"), [])
        self.assertEqual(self.ids(self.ada, '"harbor 的部署"'), [both])
        self.assertEqual(self.ids(self.ada, "\u201charbor 的部署\u201d 测试"), [both])
        self.assertEqual(self.ids(self.ada, '"的部署 harbor"'), [])
        hit = self.find(self.ada, "脚本 harbor 测试")["hits"][0]
        self.assertEqual((hit["before"], hit["match"], hit["after"]), ("先跑", "测试", "，再把 Harbor 的部署脚本改了"))
        self.assertEqual(hit["parts"], ["先跑", "测试", "，再把 ", "Harbor", " 的部署", "脚本", "改了"])

    def test_six_words_at_most(self) -> None:
        said = self.say(self.ada, self.one, "a1 b2 c3 d4 e5 f6 g7")
        self.assertEqual(self.ids(self.ada, "a1 b2 c3 d4 e5 f6"), [said])
        self.assertEqual(self.ids(self.ada, "a1 b2 c3 d4 e5 f6 A1"), [said])
        status, data = self.ada.json("GET", "/c/search?q=" + quote("a1 b2 c3 d4 e5 f6 g7"))
        self.assertEqual((status, data["code"]), (400, "BAD_REQUEST"))
        self.assertIn("6", data["error"])
        self.assertEqual(self.ids(self.ada, '"a1 b2 c3 d4 e5 f6 g7"'), [said])

    def test_what_is_searched(self) -> None:
        said = self.say(self.ada, self.one, "needle 在哪")
        self.bot(self.one, CARD)
        ask = self.bot(self.one, ASK)
        answer = self.bot(self.one, "needle 在第三行")
        self.assertEqual(self.app.store.message(ask)["kind"], "ask")
        self.assertEqual(self.ids(self.ada, "needle"), [answer, ask, said])
        self.assertEqual(self.ada.json("POST", "/c/action", {"conversation": self.one, "action": "btw",
                                                             "args": "needle?"})[0], 200)
        self.assertEqual(self.ids(self.ada, "/bot"), [])
        self.assertEqual(self.ids(self.ada, "needle"), [answer, ask, said])

    def test_one_conversation_and_the_archive(self) -> None:
        first = self.say(self.ada, self.one, "common 一")
        second = self.say(self.ada, self.two, "common 二")
        self.assertEqual(self.ids(self.ada, "common", f"&conversation={self.one}"), [first])
        self.assertEqual(self.ada.json("POST", "/c/archive", {"conversation": self.two, "archived": True})[0], 200)
        self.assertEqual(self.ids(self.ada, "common"), [first])
        self.assertEqual(self.ids(self.ada, "common", f"&conversation={self.two}"), [second])

    def test_the_archived_ones_too_when_asked(self) -> None:
        first = self.say(self.ada, self.one, "common 一")
        second = self.say(self.ada, self.two, "common 二")
        self.say(self.ben, self.his, "common ben")
        self.assertEqual(self.ada.json("POST", "/c/archive", {"conversation": self.two, "archived": True})[0], 200)
        self.assertEqual(self.ids(self.ada, "common", "&archived=1"), [second, first])
        self.assertEqual(self.ids(self.ada, "common", "&archived=0"), [first])
        self.assertEqual(self.ids(self.ada, "common", f"&archived=1&conversation={self.one}"), [first])
        self.assertEqual(self.ids(self.ada, "common", "&kind=messages"), [first])

    def test_a_long_message_is_cut_on_both_sides(self) -> None:
        self.say(self.ada, self.one, "前" * 200 + "\n\nNeedle\n" + "后" * 200)
        hit = self.find(self.ada, "needle")["hits"][0]
        self.assertEqual(hit["before"], "…" + "前" * (search.BEFORE_CHARS - 2) + " ")
        self.assertEqual(hit["match"], "Needle")
        self.assertEqual(hit["after"], " " + "后" * (search.AFTER_CHARS - 1) + "…")

    def test_refusals(self) -> None:
        for query in ("", "q=", "q=%20%20", "q=" + "x" * 101, "q=a%00b", "q=a%0Ab", "q=x&before=y",
                      "q=x&conversation=y", "q=x&conversation=0", "q=x&kind=people", "q=x&kind="):
            self.assertEqual(self.code(self.ada.json("GET", f"/c/search?{query}")), (400, "BAD_REQUEST"), query)
        self.assertEqual(self.find(self.ada, "x" * 100)["hits"], [])
        self.assertEqual(self.code(self.ada.json("GET", "/c/search?q=x&conversation=999")), (404, "NOT_FOUND"))
        self.assertEqual(self.code(Phone(self.instance.phone_port).json("GET", "/c/search?q=x")), (401, "LOGIN"))

    def test_so_many_a_minute_each(self) -> None:
        with mock.patch.object(chat, "SEARCHES_PER_MINUTE", 3):
            for _ in range(3):
                self.find(self.ada, "x")
            self.assertEqual(self.code(self.ada.json("GET", "/c/search?q=x")), (429, "TOO_MANY"))
            self.find(self.ben, "x")
            self.assertEqual(self.ada.send(self.one, "还能发")[0], 200)

    def test_a_search_does_not_wait_for_the_writer(self) -> None:
        self.say(self.ada, self.one, "needle")
        with self.app.store.tx():
            self.assertEqual(len(self.app.store.search(10, ["needle"], conversation_id=None, before=None, limit=5,
                                                       seconds=5)[0]), 1)

    def fill(self, messages: int) -> None:
        with self.app.store.tx() as db:
            db.executemany("INSERT INTO messages(conversation_id, topic, topic_key, sender_id, content, ts) "
                           "VALUES (?, 't', 't', 1, ?, 1.0)", [(self.one, f"填充 {n}") for n in range(messages)])

    def test_a_search_that_reads_too_long_is_ended_and_says_so(self) -> None:
        self.fill(20_000)
        found = [self.say(self.ada, self.one, f"needle {n}") for n in range(3)][::-1]
        whole = self.find(self.ada, "needle")
        self.assertEqual(([hit["message"] for hit in whole["hits"]], whole["has_more"], whole["cut"]), (found, False, False))
        looks = []

        def clock() -> float:
            looks.append(1)
            return 0.0 if len(looks) <= 3 else 100.0

        with mock.patch.object(store, "_now", clock):
            cut = self.find(self.ada, "needle")
        got = [hit["message"] for hit in cut["hits"]]
        self.assertEqual((cut["has_more"], cut["cut"]), (False, True))
        self.assertLess(len(looks), 20, "the reading went on after its deadline")
        self.assertEqual(got, found[:len(got)])
        self.assertGreaterEqual(len(got), 2)
        rest = self.find(self.ada, "needle", f"&before={got[-1]}")
        self.assertEqual(([hit["message"] for hit in rest["hits"]], rest["cut"]), (found[len(got):], False))
        with mock.patch.object(chat, "SEARCH_SECONDS", -1.0), mock.patch.object(store, "SEARCH_STEPS", 1):
            self.assertEqual(self.find(self.ada, "needle"), {"hits": [], "has_more": False, "cut": True})
        self.assertEqual(self.find(self.ada, "needle"), whole)
        self.assertEqual(chat.SEARCH_SECONDS, 2.0)

    def test_a_few_of_one_persons_at_once(self) -> None:
        self.find(self.ada, "x")
        turn = self.app.chat._searching[10]
        for _ in range(chat.SEARCHES_AT_ONCE):
            self.assertTrue(turn.acquire(blocking=False))
        try:
            with mock.patch.object(chat, "SEARCH_SECONDS", 0.05):
                self.assertEqual(self.code(self.ada.json("GET", "/c/search?q=x")), (429, "TOO_MANY"))
                self.assertEqual(self.find(self.ben, "x")["cut"], False)
        finally:
            for _ in range(chat.SEARCHES_AT_ONCE):
                turn.release()
        self.assertEqual(self.find(self.ada, "x")["cut"], False)
        self.assertEqual(chat.SEARCHES_AT_ONCE, 2)


class FileTests(Base):

    def file(self, phone: Phone, conversation: int, *names: str, text: str = "") -> list[int]:
        ids = []
        for name in names:
            status, data = phone.upload(name, b"x" * (len(ids) + 1))
            self.assertEqual(status, 200, data)
            ids.append(data["id"])
        status, data = phone.send(conversation, text, uploads=ids)
        self.assertEqual(status, 200, data)
        return ids

    def bot_file(self, name: str, data: bytes = b"made") -> Stored:
        path, handle = self.app.uploads.temp_file()
        with handle:
            handle.write(data)
        return self.app.uploads.adopt(path, name, 1)

    def names(self, phone: Phone, q: str = "", extra: str = "") -> list[str]:
        return [hit["upload"]["name"] for hit in self.find(phone, q, "&kind=files" + extra)["hits"]]

    def place(self, phone: Phone, conversation: int, upload: int) -> tuple[int, dict]:
        return phone.json("GET", f"/c/search/file?conversation={conversation}&upload={upload}")

    def test_a_file_hit_and_the_message_it_was_sent_with(self) -> None:
        self.say(self.ada, self.one, "先说一句")
        (mine,) = self.file(self.ada, self.one, "季度报表.pdf", text="看看这个")
        sent = self.ada.messages(self.one)[-1]["id"]
        made = self.bot_file("报表 汇总.png", b"four")
        said = self.bot(self.two, f"做好了：[报表 汇总.png]({made.url})")
        self.bot(self.two, f"再说一遍 {made.url}")
        data = self.find(self.ada, "报表", "&kind=files")
        self.assertEqual((data["has_more"], data["cut"]), (False, False))
        first, second = data["hits"]
        self.assertEqual(first, {"conversation": self.two, "title": "乙", "ts": self.app.store.upload(made.id)["created"],
                                 "from": "bot", "upload": made.view()})
        self.assertEqual((first["upload"]["size"], first["upload"]["image"]), (4, True))
        self.assertEqual((second["conversation"], second["from"], second["upload"]["id"]), (self.one, "me", mine))
        self.assertEqual(self.ada.request("GET", second["upload"]["url"])[::2], (200, b"x"))
        self.assertEqual(self.place(self.ada, self.two, made.id), (200, {"message": said}))
        self.assertEqual(self.place(self.ada, self.one, mine), (200, {"message": sent}))
        self.assertEqual(self.ada.json("GET", f"/c/messages?conversation={self.one}&around={sent}")[0], 200)

    def test_by_every_word_of_the_name_or_all_without_a_text(self) -> None:
        self.file(self.ada, self.one, "Report 2026 final.pdf", "report-2025.pdf")
        self.file(self.ada, self.two, "照片.jpg", text="report 只在话里")
        self.assertEqual(self.names(self.ada), ["照片.jpg", "report-2025.pdf", "Report 2026 final.pdf"])
        self.assertEqual(self.names(self.ada, "  "), self.names(self.ada))
        self.assertEqual(self.names(self.ada, "report"), ["report-2025.pdf", "Report 2026 final.pdf"])
        self.assertEqual(self.names(self.ada, "FINAL report"), ["Report 2026 final.pdf"])
        self.assertEqual(self.names(self.ada, '"2026 final"'), ["Report 2026 final.pdf"])
        self.assertEqual(self.names(self.ada, "%"), [])
        status, data = self.ada.json("GET", "/c/search?kind=files")
        self.assertEqual((status, len(data["hits"])), (200, 3))

    def test_where(self) -> None:
        self.file(self.ada, self.one, "one.txt")
        both = self.file(self.ada, self.two, "two.txt")[0]
        self.assertEqual(self.names(self.ada, "", f"&conversation={self.one}"), ["one.txt"])
        self.assertEqual(self.ada.json("POST", "/c/archive", {"conversation": self.two, "archived": True})[0], 200)
        self.assertEqual(self.names(self.ada), ["one.txt"])
        self.assertEqual(self.names(self.ada, "", "&archived=1"), ["two.txt", "one.txt"])
        self.assertEqual(self.names(self.ada, "", f"&conversation={self.two}"), ["two.txt"])
        address = self.find(self.ada, "two", "&kind=files&archived=1")["hits"][0]["upload"]["url"]
        self.say(self.ada, self.one, "见 " + address)
        self.assertEqual(self.names(self.ada), ["two.txt", "one.txt"])
        hits = self.find(self.ada, "two", "&kind=files&archived=1")["hits"]
        self.assertEqual([(hit["upload"]["id"], hit["conversation"]) for hit in hits], [(both, self.two)])

    def test_what_was_never_sent_or_whose_conversation_is_gone(self) -> None:
        self.assertEqual(self.ada.upload("只传了没发.txt", b"x")[0], 200)
        self.assertEqual(self.names(self.ada), [])
        shared = self.file(self.ada, self.one, "这里的.txt", "两处的.txt")[1]
        self.app.store.db.execute("INSERT INTO upload_links(upload_id, conversation_id) VALUES (?, ?)", (shared, self.two))
        self.app.store.delete_conversation(self.one)
        self.assertEqual(self.names(self.ada), ["两处的.txt"])
        self.app.store.delete_conversation(self.two)
        self.assertEqual(self.names(self.ada), [])

    def test_one_person_never_finds_the_others(self) -> None:
        (hers,) = self.file(self.ada, self.one, "secret.txt")
        (own,) = self.file(self.ben, self.his, "secret of ben.txt")
        self.assertEqual(self.names(self.ben, "secret", "&archived=1"), ["secret of ben.txt"])
        self.assertEqual(self.names(self.ada, "secret", "&archived=1"), ["secret.txt"])
        self.assertEqual(self.code(self.ben.json("GET", f"/c/search?kind=files&conversation={self.one}")), (404, "NOT_FOUND"))
        self.assertEqual(self.app.store.search_files(11, [], conversation_id=self.one, before=None, limit=31, seconds=5),
                         ([], False))
        for conversation, upload in ((self.one, hers), (self.his, hers), (self.his, 99999), (99999, own)):
            self.assertEqual(self.code(self.place(self.ben, conversation, upload)), (404, "NOT_FOUND"))

    def test_the_message_that_links_it_is_gone(self) -> None:
        made = self.bot_file("draft.txt")
        said = self.bot(self.one, f"[draft.txt]({made.url})")
        self.app.chat.bot_edit(said, "撤下了")
        self.assertEqual(self.names(self.ada), ["draft.txt"])
        self.assertEqual(self.place(self.ada, self.one, made.id), (200, {"message": None}))

    def test_pages_the_deadline_and_the_limits(self) -> None:
        links = []
        for n in range(33):
            links.append(self.bot_file(f"{n}.txt").url)
        self.bot(self.one, " ".join(links))
        first = self.find(self.ada, "", "&kind=files")
        self.assertEqual(([hit["upload"]["name"] for hit in first["hits"]], first["has_more"]),
                         ([f"{n}.txt" for n in range(32, 2, -1)], True))
        rest = self.find(self.ada, "", f"&kind=files&before={first['hits'][-1]['upload']['id']}")
        self.assertEqual(([hit["upload"]["name"] for hit in rest["hits"]], rest["has_more"]), (["2.txt", "1.txt", "0.txt"], False))
        with mock.patch.object(chat, "SEARCH_SECONDS", -1.0), mock.patch.object(store, "SEARCH_STEPS", 1):
            self.assertEqual(self.find(self.ada, "", "&kind=files"), {"hits": [], "has_more": False, "cut": True})
        (own,) = self.file(self.ben, self.his, "b.txt")
        with mock.patch.object(chat, "SEARCHES_PER_MINUTE", 3):
            self.find(self.ben, "x")
            self.find(self.ben, "", "&kind=files")
            self.assertEqual(self.place(self.ben, self.his, own)[0], 200)
            self.assertEqual(self.code(self.ben.json("GET", "/c/search?kind=files")), (429, "TOO_MANY"))
            self.assertEqual(self.code(self.place(self.ben, self.his, own)), (429, "TOO_MANY"))

    def test_refusals(self) -> None:
        for query in ("kind=files&q=" + "x" * 101, "kind=files&q=a%00b", "kind=files&q=a+b+c+d+e+f+g", "kind=files&before=y"):
            self.assertEqual(self.code(self.ada.json("GET", f"/c/search?{query}")), (400, "BAD_REQUEST"), query)
        for query in ("", f"conversation={self.one}", "upload=1", "conversation=0&upload=1", "conversation=x&upload=1"):
            self.assertEqual(self.code(self.ada.json("GET", f"/c/search/file?{query}")), (400, "BAD_REQUEST"), query)
        nobody = Phone(self.instance.phone_port)
        self.assertEqual(self.code(nobody.json("GET", "/c/search?kind=files")), (401, "LOGIN"))
        self.assertEqual(self.code(nobody.json("GET", f"/c/search/file?conversation={self.one}&upload=1")), (401, "LOGIN"))


class WindowTests(Base):
    def setUp(self) -> None:
        super().setUp()
        self.all = [m["id"] for m in self.ada.messages(self.one)] + [self.say(self.ada, self.one, f"m{i}") for i in range(8)]

    def page(self, query: str, phone: Phone | None = None) -> tuple[list[int], bool, bool]:
        status, data = (phone or self.ada).json("GET", f"/c/messages?conversation={self.one}&{query}")
        self.assertEqual(status, 200, data)
        return [m["id"] for m in data["messages"]], data["has_more"], data["has_newer"]

    def test_around_a_message(self) -> None:
        ids = self.all
        self.assertEqual(self.page(f"around={ids[4]}&limit=5"), (ids[2:7], True, True))
        self.assertEqual(self.page(f"around={ids[4]}&limit=4"), (ids[3:7], True, True))
        self.assertEqual(self.page(f"around={ids[0]}&limit=5"), (ids[0:3], False, True))
        self.assertEqual(self.page(f"around={ids[8]}&limit=5"), (ids[6:9], True, False))
        self.assertEqual(self.page(f"around={ids[4]}&limit=100"), (ids, False, False))
        self.assertEqual(self.page(f"around={ids[4]}&limit=1"), (ids[4:5], True, True))

    def test_after_a_message(self) -> None:
        ids = self.all
        self.assertEqual(self.page(f"after={ids[4]}&limit=3"), (ids[5:8], True, True))
        self.assertEqual(self.page(f"after={ids[6]}&limit=3"), (ids[7:9], True, False))
        self.assertEqual(self.page(f"after={ids[8]}&limit=3"), ([], True, False))
        self.assertEqual(self.page("after=0&limit=3"), (ids[0:3], False, True))

    def test_the_pages_there_were_say_has_newer_too(self) -> None:
        ids = self.all
        self.assertEqual(self.page("limit=3"), (ids[6:9], True, False))
        self.assertEqual(self.page(f"before={ids[6]}&limit=3"), (ids[3:6], True, True))
        self.assertEqual(self.page(f"before={ids[1]}&limit=3"), (ids[0:1], False, True))

    def test_refusals(self) -> None:
        ids = self.all
        for query in (f"before={ids[3]}&after={ids[1]}", f"around={ids[3]}&before={ids[5]}", f"around={ids[3]}&after=1",
                      "around=x", "after=-1"):
            self.assertEqual(self.code(self.ada.json("GET", f"/c/messages?conversation={self.one}&{query}")),
                             (400, "BAD_REQUEST"), query)
        other = self.say(self.ada, self.two, "别处的")
        his = self.say(self.ben, self.his, "ben 的")
        for message in (other, his, 99999):
            self.assertEqual(self.code(self.ada.json("GET", f"/c/messages?conversation={self.one}&around={message}")),
                             (404, "NOT_FOUND"), message)
        for query in (f"around={ids[3]}", f"after={ids[3]}"):
            self.assertEqual(self.code(self.ben.json("GET", f"/c/messages?conversation={self.one}&{query}")),
                             (404, "NOT_FOUND"), query)


class PieceTests(unittest.TestCase):
    def piece(self, content: str, *words: str) -> tuple[str, str, str]:
        found = search.piece(content, list(words))
        self.assertEqual("".join(found["parts"]), found["before"] + found["match"] + found["after"])
        return found["before"], found["match"], found["after"]

    def test_the_piece(self) -> None:
        self.assertEqual(self.piece("abc Needle def", "needle"), ("abc ", "Needle", " def"))
        self.assertEqual(self.piece("Needle", "NEEDLE"), ("", "Needle", ""))
        self.assertEqual(self.piece("a\n\n  b needle\n\nc", "needle"), ("a b ", "needle", " c"))
        self.assertEqual(self.piece("İİİ straße X", "x"), ("İİİ straße ", "X", ""))
        self.assertEqual(self.piece("no such thing", "needle"), ("", "", "no such thing"))

    def test_every_word_that_stands_in_the_piece_is_marked(self) -> None:
        def parts(content: str, *words: str) -> list[str]:
            self.piece(content, *words)
            return search.piece(content, list(words))["parts"]

        self.assertEqual(parts("one Two one", "one", "two"), ["", "one", " ", "Two", " ", "one", ""])
        self.assertEqual(parts("abcd", "bc", "ab", "zz"), ["", "abc", "d"])
        self.assertEqual(self.piece("a needles b", "need", "needles"), ("a ", "needles", " b"))
        self.assertEqual(parts("a" + "-" * search.AFTER_CHARS + "far", "far", "a"), ["", "a", "-" * search.AFTER_CHARS + "…"])
        self.assertEqual(parts("a" + "-" * (search.AFTER_CHARS - 1) + "far", "far", "a"),
                         ["", "a", "-" * (search.AFTER_CHARS - 1) + "f…"])
        self.assertEqual(parts("x" * 40 + "b" + "y" * 100, "b"), ["…" + "x" * 30, "b", "y" * 90 + "…"])

    def test_the_words_of_a_text(self) -> None:
        for text, words in (("a", ["a"]), ("a  b\u3000c", ["a", "b", "c"]), ("a A b", ["a", "b"]),
                            ('"a b" c', ["a b", "c"]), ('say "a', ["say", '"a']), ('"', ['"']), ('""', ['""']),
                            ('x="a b"', ['x="a', 'b"']), ("\u201ca b\u201d", ["a b"]), ('" a"', [" a"])):
            self.assertEqual(search.split_words(text), words, text)


if __name__ == "__main__":
    unittest.main()
