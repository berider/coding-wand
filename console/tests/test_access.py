
from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import BotQueue, Instance, LinkBot, Phone
from zcb_console import actions, texts
from zcb_console.actions import ACTIONS, NO_ROW
from zcb_console.config import BOT_USER_ID
from zcb_console.store import Store


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.instance = Instance()
        self.addCleanup(self.instance.close)
        self.app = self.instance.app
        self.owner = self.instance.person("Ada", 1, role="owner")
        self.member = self.instance.person("Ben", 2)

    def world(self, phone: Phone, cwd: str, title: str) -> dict:
        conversation = phone.new(cwd, title=title)
        _, own = phone.upload("私人.txt", b"private bytes")
        message = phone.send(conversation["id"], "私密的话", client_id="same-id", uploads=[own["id"]])[1]["id"]
        temp, handle = self.app.uploads.temp_file()
        with handle:
            handle.write(b"the Bot's file")
        bots = self.app.uploads.adopt(temp, "结果.txt", BOT_USER_ID)
        self.app.chat.bot_send(self.instance.topic(conversation["id"]), f"做好了 [结果.txt]({bots.url})")
        _, unsent = phone.upload("没发的.txt", b"never sent")
        resumable = phone.json("POST", "/c/upload/start", {"name": "大文件.bin", "size": 10})[1]["id"]
        phone.json("PUT", f"/c/upload/part?id={resumable}&offset=0", raw=b"abc")
        return {"conversation": conversation["id"], "message": message, "own": own, "bots": bots.view(), "unsent": unsent,
                "resumable": resumable, "title": title}

    def snapshot(self) -> list:
        store = self.app.store
        return [store.all("SELECT id, user_id, title, unread, archived FROM conversations ORDER BY id"),
                store.all("SELECT id, conversation_id, sender_id, content FROM messages ORDER BY id"),
                store.all("SELECT * FROM upload_links ORDER BY upload_id, conversation_id"),
                {key: (r.owner_id, r.offset) for key, r in self.app.uploads._resumable.items()}]


class SecondPersonTests(Base):
    def knock(self, intruder: Phone, own: dict, theirs: dict) -> None:
        cid = theirs["conversation"]
        before = self.snapshot()
        audits = len(self.instance.auth.audits)
        bot = BotQueue(self.app)
        missing = intruder.request("GET", "/c/messages?conversation=987654")

        def same_as_missing(answer: tuple, what: str) -> None:
            self.assertEqual((answer[0], json.loads(answer[2])), (404, json.loads(missing[2])), what)

        with LinkBot(self.app, lambda op, args: {"ok": True, "data": {"leak": args}}) as link:
            for path in (f"/c/messages?conversation={cid}", f"/c/messages?conversation={cid}&before={theirs['message'] + 1}",
                         f"/c/commands?conversation={cid}", f"/c/info?conversation={cid}", f"/c/history?conversation={cid}",
                         f"/c/buttons?conversation={cid}"):
                same_as_missing(intruder.request("GET", path), path)
            self.assertEqual(link.asked, [], "a query about somebody else's conversation reached the Bot")
        for path, body in (("/c/send", {"conversation": cid, "content": "混进来"}),
                           ("/c/send", {"conversation": cid, "content": "混进来", "client_id": "same-id"}),
                           ("/c/action", {"conversation": cid, "action": "stop"}),
                           ("/c/action", {"conversation": cid, "action": "close"}),
                           ("/c/action", {"conversation": cid, "action": "model", "args": "opus"}),
                           ("/c/action", {"conversation": cid, "action": "find", "args": "私密"}),
                           ("/c/action", {"conversation": cid, "action": "restart"}),
                           ("/c/stop", {"conversation": cid}),
                           ("/c/retry", {"conversation": cid}),
                           ("/c/rename", {"conversation": cid, "title": "被改了"}),
                           ("/c/archive", {"conversation": cid, "archived": True}),
                           ("/c/read", {"conversation": cid})):
            same_as_missing(intruder.request("POST", path, body), path)
        for upload in (theirs["own"], theirs["unsent"], theirs["bots"]):
            for url in (upload["url"], upload["url"] + "?download=1"):
                status, _, body = intruder.request("GET", url)
                self.assertEqual((status, json.loads(body)["code"]), (404, "NOT_FOUND"), url)
            for body in ({"uploads": [upload["id"]], "content": "看"}, {"uploads": [upload["url"]], "content": "看"},
                         {"content": f"看 [x]({upload['url']})"}, {"content": "看 " + upload["url"]},
                         {"content": "看 " + upload["url"].replace("/user_uploads", "%2Fuser_uploads")},
                         {"content": "看 https://console.example.test" + upload["url"]}):
                status, data = intruder.json("POST", "/c/send", {"conversation": own["conversation"], **body})
                self.assertEqual((status, data["code"]), (404, "NOT_FOUND"), body)
        rid = theirs["resumable"]
        self.assertEqual(intruder.json("GET", f"/c/upload/state?id={rid}")[1]["code"], "NO_UPLOAD")
        self.assertEqual(intruder.json("PUT", f"/c/upload/part?id={rid}&offset=3", raw=b"zzz")[1]["code"], "NO_UPLOAD")
        self.assertEqual(intruder.json("POST", "/c/upload/cancel", {"id": rid}), (200, {}))
        listed = intruder.json("GET", "/c/conversations")[1]["conversations"] + \
            intruder.json("GET", "/c/conversations?archived=1")[1]["conversations"]
        self.assertEqual([c["id"] for c in listed], [own["conversation"]])
        page = intruder.json("GET", f"/c/messages?conversation={own['conversation']}&before={10**9}")[1]["messages"]
        self.assertTrue(page and all(m["conversation"] == own["conversation"] for m in page))
        self.assertNotIn(theirs["message"], [m["id"] for m in page])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(bot.messages(), [])
        self.assertEqual(len(self.instance.auth.audits), audits)
        self.assertEqual(intruder.send(own["conversation"], "x", client_id="same-id")[1]["id"], own["message"])

    def test_a_member_at_the_owners_and_the_owner_at_a_members(self) -> None:
        hers = self.world(self.owner, "/srv/work/ada/proj", "机主的项目")
        his = self.world(self.member, "/srv/work/ben", "成员的项目")
        self.knock(self.member, his, hers)
        self.knock(self.owner, hers, his)
        for phone, mine in ((self.owner, hers), (self.member, his)):
            self.assertEqual([m["content"].split("\n")[0] for m in phone.messages(mine["conversation"])][1:3],
                             ["私密的话", "做好了 [结果.txt](" + mine["bots"]["url"] + ")"])
            for upload in (mine["own"], mine["unsent"], mine["bots"]):
                self.assertEqual(phone.request("GET", upload["url"])[0], 200)
            self.assertEqual(phone.json("GET", f"/c/upload/state?id={mine['resumable']}")[1], {"offset": 3, "size": 10})

    def test_guessing_ids_finds_only_ones_own(self) -> None:
        hers = self.world(self.owner, "/srv/work/ada/proj", "机主的项目")
        his = self.world(self.member, "/srv/work/ben", "成员的项目")
        found = [cid for cid in range(0, 12) if self.member.json("GET", f"/c/messages?conversation={cid}")[0] == 200]
        self.assertEqual(found, [his["conversation"]])
        self.assertNotIn(hers["conversation"], found)

    def test_the_bot_cannot_hand_one_persons_file_to_another(self) -> None:
        hers = self.world(self.owner, "/srv/work/ada/proj", "机主的项目")
        his = self.world(self.member, "/srv/work/ben", "成员的项目")
        his_topic = self.instance.topic(his["conversation"])
        self.app.chat.bot_send(his_topic, f"给你 [私人.txt]({hers['own']['url']}) 和 [没发的.txt]({hers['unsent']['url']})")
        shown = self.member.messages(his["conversation"])[-1]
        self.assertEqual(shown["uploads"], [])
        for upload in (hers["own"], hers["unsent"]):
            self.assertEqual(self.member.request("GET", upload["url"])[0], 404)
        self.app.chat.bot_send(his_topic, f"还有 [结果.txt]({hers['bots']['url']})")
        self.assertEqual(self.member.messages(his["conversation"])[-1]["uploads"], [])
        self.assertEqual(self.member.request("GET", hers["bots"]["url"])[0], 404)
        self.app.chat.bot_edit(shown["id"], f"改成 [结果.txt]({hers['bots']['url']})")
        self.assertEqual(self.member.request("GET", hers["bots"]["url"])[0], 404)
        self.assertEqual(self.owner.request("GET", hers["bots"]["url"])[0], 200)
        again = self.owner.new("/srv/work/ada/proj", title="另一个")
        self.app.chat.bot_send("另一个", f"[结果.txt]({hers['bots']['url']})")
        self.assertEqual(self.owner.messages(again["id"])[-1]["uploads"], [hers["bots"]])

    def test_a_member_sees_no_sessions_and_attaches_none(self) -> None:
        with LinkBot(self.app, lambda op, args: {"ok": True, "data": {"sessions": [{"topic": "机主的项目"}]}}) as link:
            self.assertEqual(self.member.json("GET", "/c/sessions")[1]["code"], "FORBIDDEN")
            self.assertEqual(self.member.json("GET", "/c/usage")[1]["code"], "FORBIDDEN")
            self.assertEqual(self.member.json("POST", "/c/attach", {"backend": "claude", "session_id": "0a1b2c3d-1111-2222-3333-444455556666"})[1]["code"],
                             "FORBIDDEN")
            self.assertEqual(link.asked, [])

    def test_a_member_cannot_open_a_session_outside_their_roots(self) -> None:
        for cwd in ("/srv/work/ada", "/srv/work/ada/proj", "/srv/work", "/", "/srv/work/ben/../ada", "/srv/work/benjamin"):
            status, data = self.member.json("POST", "/c/new", {"backend": "claude", "cwd": cwd})
            self.assertIn((status, data["code"]), ((403, "FORBIDDEN"), (400, "BAD_REQUEST")), cwd)
        self.assertEqual(self.member.json("GET", "/c/conversations")[1], {"conversations": []})


class TypedCommands(Base):

    def setUp(self) -> None:
        super().setUp()
        self.app.config.messages_per_minute = 10_000
        self.hers = self.owner.new("/srv/work/ada/proj", title="机主的")["id"]
        self.his = self.member.new("/srv/work/ben", title="成员的")["id"]
        self.bot = BotQueue(self.app)
        self.bot.messages()

    def fresh(self, phone: Phone, value: bool) -> None:
        self.instance.auth.sessions[phone.cookie].fresh = value

    def typed(self, phone: Phone, cid: int, text: str) -> tuple[int, str]:
        status, data = phone.send(cid, text)
        reached = [content for _, content in self.bot.lines()]
        self.assertEqual(reached, [text.rstrip()] if status == 200 else [], text)
        return status, "" if status == 200 else data["code"]

    @staticmethod
    def ways(name: str) -> tuple[str, ...]:
        return (f"/{name}", f"/bot {name}", f"/{name.upper()} x", f"  /BOT\t{name.capitalize()}  x y", f"/{name}\n第二行",
                f"/bot\n{name}", f"/zcb {name}", f"  /ZCB\t{name.capitalize()}  x y", f"/zcb\n{name}")

    def test_the_table_decides_row_by_row_for_a_member_and_for_the_owner(self) -> None:
        expected = {name: (row.owner, row.fresh) for name, row in ACTIONS.items()}
        expected.update({name: (True, False) for name in NO_ROW})
        for name, (owners, fresh) in expected.items():
            for text in self.ways(name):
                for phone, cid, is_owner in ((self.member, self.his, False), (self.owner, self.hers, True)):
                    for has_fresh in (False, True):
                        self.fresh(phone, has_fresh)
                        want = ((403, "FORBIDDEN") if owners and not is_owner
                                else (403, "REVERIFY") if fresh and not has_fresh else (200, ""))
                        if actions.typed_fork_names(text):
                            want = (400, "BAD_REQUEST")
                        self.assertEqual(self.typed(phone, cid, text), want, (text, is_owner, has_fresh))

    def test_what_a_member_may_and_may_not_type_by_name(self) -> None:
        self.fresh(self.member, True)
        for text in ("/find 密码", "/bot find 密码", "/sessions claude", "/usage", "/Usage reset", "/send /srv/work/ada/x",
                     "/account b", "/restart", "/upgrade claude", "/bot restart",
                     "/new claude /srv/work/ada", "/bot new claude /srv/work/ada",
                     "/attach claude 0a1b2c3d-1111-2222-3333-444455556666", "/rename 别的名字", "/fork", "/fork -2 预览",
                     "/bot", "/bot nosuch", "/bot /find x", "/zcb", "/zcb nosuch", "/zcb /find x"):
            status, data = self.member.send(self.his, text)
            self.assertEqual((status, data.get("code"), data.get("error")), (403, "FORBIDDEN", texts.OWNER_ONLY), text)
        self.assertEqual(self.bot.lines(), [])
        self.fresh(self.member, False)
        for text in ("/stop", "/bot stop", "/model opus", "/effort high", "/compact", "/compact 只留结论", "/review 看看",
                     "/diff -1", "/rewind -1 预览", "/btw 这是做什么的", "/queue", "/help", "/language en", "/close"):
            self.assertEqual(self.typed(self.member, self.his, text), (200, ""), text)
        self.assertEqual(self.typed(self.member, self.his, "/permission manual"), (403, "REVERIFY"))
        self.assertEqual(self.typed(self.member, self.his, "/bot permission manual"), (403, "REVERIFY"))
        self.fresh(self.member, True)
        self.assertEqual(self.typed(self.member, self.his, "/permission manual"), (200, ""))

    def test_the_owner_types_everything_the_instances_with_a_fresh_code(self) -> None:
        for text in ("/find 密码", "/sessions claude", "/usage reset", "/new claude /srv/work/ada", "/bot fork", "/bot",
                     "/bot nosuch", "/rename 新名字"):
            self.assertEqual(self.typed(self.owner, self.hers, text), (200, ""), text)
        for text in ("/restart", "/bot restart", "/upgrade claude", "/account b", "/permission auto", "/Restart cancel"):
            self.assertEqual(self.typed(self.owner, self.hers, text), (403, "REVERIFY"), text)
        self.fresh(self.owner, True)
        for text in ("/restart", "/bot upgrade claude", "/account b", "/permission auto"):
            self.assertEqual(self.typed(self.owner, self.hers, text), (200, ""), text)

    def test_a_typed_fork_with_a_name_is_refused_to_everybody_with_the_menus_way(self) -> None:
        self.fresh(self.owner, True)
        for phone, cid in ((self.owner, self.hers), (self.member, self.his)):
            for text in ("/fork 支线", "/bot fork 支线", "/Fork -2 换个 做法", "/bot /fork 支线 预览", "/fork -2 -3"):
                status, data = phone.send(cid, text)
                self.assertEqual((status, data.get("code"), data.get("error")), (400, "BAD_REQUEST", texts.FORK_IN_MENU), text)
        self.assertEqual(self.bot.lines(), [])
        self.assertIn("「分叉」", texts.FORK_IN_MENU)
        for text in ("/fork", "/bot fork -2", "/fork 预览", "/fork -2 preview", "说说 /fork 支线 是做什么的", "/forks 支线"):
            self.assertEqual(self.typed(self.owner, self.hers, text), (200, ""), text)
        self.assertEqual(actions.typed_fork_names(""), False)

    def test_a_file_sent_with_a_bare_fork_is_no_name_for_the_branch(self) -> None:
        import sys

        src = str(Path(__file__).resolve().parents[2] / "src")
        if src not in sys.path:
            sys.path.insert(0, src)
        from coding_wand import ingress

        status, done = self.owner.upload("a.txt", b"made up")
        self.assertEqual(status, 200, done)
        with mock.patch.object(type(self.instance.app.chat), "_rate_check", side_effect=AssertionError("counted")):
            for text in ("/fork", "/bot fork -2", "/fork 预览"):
                status, data = self.owner.send(self.hers, text, uploads=[done["id"]])
                self.assertEqual((status, data.get("code"), data.get("error")), (400, "BAD_REQUEST", texts.FORK_IN_MENU), text)
        self.assertEqual(self.bot.lines(), [])
        self.assertEqual(self.owner.send(self.hers, "看看这个", uploads=[done["id"]])[0], 200)
        ((_, stored),) = self.bot.lines()
        self.assertTrue(stored.startswith("看看这个\n[a.txt](/user_uploads/"), stored)
        self.assertTrue(ingress.branch_args("\n" + stored.split("\n", 1)[1])[2].startswith("[a.txt](/user_uploads/"))

    def test_what_is_no_command_of_the_bots_is_anybodys_to_send(self) -> None:
        for text in ("你好", "说说 /find 密码", "说说 /bot find", "/srv/work/ben/file.py 里有什么", "/", "//find x", "/ find x",
                     "/clear", "/cost", "/init", "/code-review", "/findx 密码", "/find-all", "/restart.sh", "/new/claude",
                     "/botx find", "bot find 密码", "/bots", "/zcbx find", "zcb find 密码", "/usage-credits", "/permissions", "> /restart", "`/restart`"):
            self.assertEqual(self.typed(self.member, self.his, text), (200, ""), text)

    def test_a_refused_line_leaves_nothing(self) -> None:
        before = self.app.store.all("SELECT id FROM messages ORDER BY id")
        audits = len(self.instance.auth.audits)
        for text in ("/find 密码", "/bot sessions claude", "/new claude /srv/work/ada", "/permission auto"):
            self.assertEqual(self.member.send(self.his, text, client_id=f"c-{text}")[0], 403, text)
        self.assertEqual(self.app.store.all("SELECT id FROM messages ORDER BY id"), before)
        self.assertEqual(len(self.instance.auth.audits), audits)
        self.assertEqual(self.bot.lines(), [])


class OneFunctionDecides(Base):

    def test_every_route_asks_the_one_check(self) -> None:
        mine = self.world(self.owner, "/srv/work/ada/proj", "机主的项目")
        cid = mine["conversation"]
        before = self.snapshot()
        with mock.patch.object(Store, "conversation_of", return_value=None) as check, \
                LinkBot(self.app, lambda op, args: {"ok": True, "data": {"sessions": [{"topic": "机主的项目"}]}}) as link:
            for path in (f"/c/messages?conversation={cid}", f"/c/commands?conversation={cid}", f"/c/info?conversation={cid}",
                         f"/c/history?conversation={cid}", f"/c/buttons?conversation={cid}"):
                self.assertEqual(self.owner.json("GET", path)[0], 404, path)
            for path, body in (("/c/send", {"conversation": cid, "content": "x"}), ("/c/action", {"conversation": cid, "action": "stop"}),
                               ("/c/stop", {"conversation": cid}), ("/c/retry", {"conversation": cid}),
                               ("/c/rename", {"conversation": cid, "title": "y"}),
                               ("/c/archive", {"conversation": cid, "archived": True}), ("/c/read", {"conversation": cid})):
                self.assertEqual(self.owner.json("POST", path, body)[0], 404, path)
            self.assertEqual(self.owner.request("GET", mine["bots"]["url"])[0], 404)
            self.assertEqual(self.owner.request("GET", mine["own"]["url"])[0], 200)
            self.assertEqual(self.owner.json("GET", "/c/sessions")[1],
                             {"sessions": [{"topic": "机主的项目", "conversation": None, "bound": True}]})
            self.assertEqual(link.asked, [("sessions.list", {"backend": None, "query": "", "limit": 30, "offset": 0})])
            self.assertGreaterEqual(check.call_count, 12)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.owner.json("GET", f"/c/messages?conversation={cid}")[0], 200)


if __name__ == "__main__":
    unittest.main()
