
from __future__ import annotations

import time
from typing import Any
from unittest import mock

from test_tell import A, B, MEMBER, TellCase
from coding_wand import tell
from coding_wand.ingress import TELL_USAGE
from coding_wand.transport import Elsewhere
from coding_wand.transport_server import ServerTransport

HOME = {"title": "家里的活", "machine": "家里", "backend": "codex"}
ODD = {"title": "方案（一）", "machine": "office (2)", "backend": "claude"}


class AcrossCase(TellCase):

    def setUp(self) -> None:
        super().setUp()
        self.elsewhere: list[dict[str, Any]] = [HOME, ODD]
        self.asked: list[dict[str, Any]] = []
        self.broken: Any = None
        self.api.call_endpoint = self.service
        self.tells.console = True
        self.transport.tells_across = True
        self.open_sessions(A, B)

    def service(self, url: str, method: str = "POST", request: dict[str, Any] | None = None) -> dict[str, Any]:
        self.assertEqual((url, method), ("zcb/tell/targets", "GET"))
        self.asked.append(dict(request or {}))
        if isinstance(self.broken, Exception):
            raise self.broken
        if self.broken is not None:
            return self.broken
        named = (request or {}).get("name")
        return {"result": "success", "msg": "", "targets": [
            one for one in self.elsewhere if named is None or tell.name_key(one["title"]) == tell.name_key(named)]}

    def to_home(self, text: str = "接口改好了") -> int:
        return self.propose(text, to=HOME["title"])

    def sent_line(self, number: int, card: int | None = None, **more: Any) -> tuple:
        card = self.tells.proposals.get(number)["card"]["message_id"] if card is None else card
        return self.deliver(f"/tell sent {number} @{card}", **more)


class LookingTests(AcrossCase):
    def test_the_list_has_both_kinds_the_others_with_their_machine(self) -> None:
        self.assertEqual(self.ask(A, {"list": True}),
                         (True, f"{B}\tClaude Code\n家里的活\tCodex\t机器「家里」\n方案［一］\tClaude Code\t机器「office [2]」"))
        self.assertEqual(self.asked, [{"topic": A}])
        self.deliver("/language en", topic=A)
        self.assertIn("家里的活\tCodex\ton “家里”", self.ask(A, {"list": True})[1])

    def test_a_session_here_is_told_as_ever_whether_or_not_the_service_answers(self) -> None:
        for broken in (OSError("gone"), {"result": "error", "code": "NOT_FOUND", "msg": "Not found"}):
            self.broken = broken
            self.deliver(f"/tell no {self.propose(to=B)}")
        self.broken, self.asked = None, []
        number = self.propose(to=B)
        self.assertEqual(self.asked, [{"topic": A, "name": B}])
        record = self.tells.proposals.get(number)
        self.assertEqual(record["to_session"], self.session(B)["id"])
        self.assertNotIn("to_machine", record)
        self.assertTrue(self.card(number).startswith(f"**📨 第 {number} 条 · 转给「前端」**（等你同意）"))
        self.assertEqual(self.ask(A, {"to": A, "text": "x"})[1], "「后端 接口」就是这个会话自己，没有提出。")
        before = len(self.turns(B))
        self.deliver(f"/tell ok {number}")
        self.assertEqual((self.state_of(number), len(self.turns(B))), ("sent", before + 1))

    def test_a_name_that_is_here_and_elsewhere_is_refused_and_said_where(self) -> None:
        self.elsewhere.append({"title": B, "machine": "家里", "backend": "claude"})
        self.assertEqual(self.ask(A, {"to": B, "text": "x"}), (
            False, "叫「前端」的会话不止一个：这台机器上有（可能在归档里），机器「家里」上也有，分不清发给哪一个，没有提出；请用户先把其中一个改名。"))
        self.deliver("/language en", topic=A)
        self.assertEqual(self.ask(A, {"to": B, "text": "x"})[1],
                         "More than one session is called “前端”: there is one on this machine (it may be archived) and one on “家里”, so "
                         "there is no telling which one is meant; nothing was proposed. Ask the user to rename one of them first.")
        self.assertEqual(self.tells.proposals.open(), [])

    def test_a_worker_tells_sessions_of_its_own_machine_alone(self) -> None:
        self.executor.workers.register.add(asker=str(self.session(B)["id"]), session=str(self.session(A)["id"]), name="x")
        self.assertEqual(self.ask(A, {"list": True}), (True, f"{B}\tClaude Code"))
        self.assertEqual(self.ask(A, {"to": "家里的活", "text": "x"}), (
            False, "这台机器上没有叫「家里的活」的会话，没有提出。worker 只能给同一台机器上的会话带话；要带给别的机器上的会话，写进报告，让派出你的那个会话去提。"))
        self.assertTrue(self.ask(A, {"to": B, "text": "x"})[0])
        self.assertEqual(self.asked, [])
        self.assertIn("\t机器「家里」", self.ask(B, {"list": True})[1])
        self.deliver("/language en", topic=A)
        self.assertIn("A worker can only tell sessions on its own machine.", self.ask(A, {"to": "家里的活", "text": "x"})[1])

    def test_a_text_for_another_machine_carries_no_file(self) -> None:
        link = "看图 [a.png](/user_uploads/2/ab/0123456789abcdef0123/a.png)"
        for text in (link, "/USER_uploads 不算，/user_uploads/2/AB/0123456789abcdef0123 算", "%2Fuser_uploads%2F2%2Fab%2F0123456789abcdef0123%2Fa.png"):
            done, said = self.ask(A, {"to": "家里的活", "text": text})
            self.assertEqual((done, said), (False, "文字里有上传文件的链接。给别的机器上的会话带话不能带文件，没有提出：请去掉链接，写明文件在哪台机器的什么位置，"
                                                  "或者请用户用消息菜单里的「转发到…」自己转过去。"), text)
        self.assertTrue(self.ask(A, {"to": B, "text": link})[0])
        self.assertTrue(self.ask(A, {"to": "家里的活", "text": "路由是 /user_uploads/，文件在家里的 /srv/a.png"})[0])

    def test_a_proposal_for_another_machine_is_a_card_and_a_file_that_names_it(self) -> None:
        done, said = self.ask(A, {"to": "家里的活", "text": "接口改好了"})
        self.assertEqual((done, said), (True, "已提出，编号 1：用户同意后才会发给「家里的活」（机器「家里」）。不用等，接着做你的事；"
                                              "用户不同意、或 24 小时没有处理，就不发。"))
        self.assertEqual(self.asked, [{"topic": A, "name": "家里的活"}])
        self.assertEqual(self.card(1), "**📨 第 1 条 · 转给「家里的活」（机器「家里」）**（等你同意）\n\n```\n接口改好了\n```\n\n"
                                       "要发，请点这张卡片上的「发送」（打 `/tell ok 1` 发不了）；`/tell no 1` 不发；24 小时内没有回复就不发。")
        record = self.tells.proposals.get(1)
        self.assertEqual((record["to_session"], record["to_name"], record["to_machine"]), ("", "家里的活", "家里"))
        self.assertNotIn("to_topic", record)
        for to in ("方案（一）", "方案［一］"):
            number = self.propose(to=to)
            self.assertIn("转给「方案［一］」（机器「office [2]」）**", self.card(number))
        self.assertEqual(self.ask(A, {"to": "家里的活", "text": "第四条"})[0], False)

    def test_in_english(self) -> None:
        self.deliver("/language en", topic=A)
        done, said = self.ask(A, {"to": "家里的活", "text": "done"})
        self.assertEqual((done, said), (True, "Proposed as number 1: it goes to “家里的活” on “家里” only once the user agrees. Do not wait "
                                              "for it, go on with your work; if the user declines, or does not answer within 24 hours, "
                                              "it is not sent."))
        self.assertEqual(self.card(1), "**📨 No. 1 · for “家里的活” on “家里”** (waiting for your OK)\n\n```\ndone\n```\n\n"
                                       "To send it, press “Send” on this card (typing `/tell ok 1` won't); `/tell no 1` does not send it; "
                                       "without an answer within 24 hours it is not sent.")

    def test_a_name_nobody_has_is_refused_with_both_kinds(self) -> None:
        self.assertEqual(self.ask(A, {"to": "前段", "text": "x"}), (
            False, "没有叫「前段」的会话，没有提出。能发给：「前端」、「家里的活」（机器「家里」）、「方案［一］」（机器「office [2]」）。"))
        self.assertEqual(self.asked, [{"topic": A, "name": "前段"}, {"topic": A}])
        self.elsewhere += [{"title": "重（名）", "machine": "家里", "backend": "claude"}, {"title": "重［名］", "machine": "家里", "backend": "claude"}]
        self.assertEqual(self.ask(A, {"to": "重（名）", "text": "x"})[1],
                         "叫「重［名］」的会话有 2 个，分不清发给哪一个，没有提出；请用户先把其中一个改名。")
        self.assertEqual(self.tells.proposals.open(), [])

    def test_a_service_that_cannot_be_asked(self) -> None:
        for broken, why in ((OSError("http://192.0.2.1/ is not there"), "OSError"),
                            ({"result": "error", "code": "NOT_FOUND", "msg": "Not found"}, "NOT_FOUND: Not found")):
            self.broken = broken
            done, said = self.ask(A, {"list": True})
            self.assertEqual((done, said), (True, f"{B}\tClaude Code\n（别的机器上的会话现在读不到：{why}）"))
            self.assertEqual(self.ask(A, {"to": "家里的活", "text": "x"}), (
                False, f"这台机器上没有叫「家里的活」的会话，别的机器上有没有现在查不到（{why}），没有提出；稍后再试。"))
        self.assertTrue(self.ask(A, {"to": B, "text": "x"})[0])

    def test_a_member_asks_nobody(self) -> None:
        self.deliver("/new claude proj", topic="别人的", sender=MEMBER)
        self.deliver("hello", topic="别人的", sender=MEMBER)
        self.run_until_idle()
        for request in ({"list": True}, {"to": "家里的活", "text": "x"}):
            self.assertIn("不是这台 Bot 的机主的", self.ask("别人的", request)[1])
        self.assertEqual(self.asked, [])


class TodaysTests(AcrossCase):

    def test_nobody_is_asked_and_nothing_else_is_said(self) -> None:
        for console, said in ((True, False), (False, True), (False, False)):
            self.tells.console, self.transport.tells_across = console, said
            self.assertEqual(self.ask(A, {"list": True}), (True, f"{B}\tClaude Code"))
            self.assertEqual(self.ask(A, {"to": "家里的活", "text": "x"}), (False, "没有叫「家里的活」的会话，没有提出。能发给：「前端」。"))
        self.assertEqual(self.asked, [])

    def test_the_bot_learns_it_with_the_channels_and_looks_again(self) -> None:
        answer: dict[str, Any] = {"result": "success", "msg": "", "subscriptions": [{"stream_id": 2, "invite_only": True}]}
        transport = ServerTransport(self.api, sleep=lambda _: None)
        with mock.patch.object(self.api, "get_subscriptions", side_effect=lambda: dict(answer)) as asked:
            for value, learnt in ((None, False), ("yes", False), (1, False), (True, True), (None, False)):
                answer.pop("tells_across", None)
                if value is not None:
                    answer["tells_across"] = value
                self.assertEqual(transport.private_stream_ids(), frozenset({2}))
                self.assertIs(transport.tells_across, learnt)
            asked.reset_mock()
            self.transport.tells_across = False
            self.executor.boards.stream_id = 2

            def due(seconds: float) -> None:
                self.executor._boards_looked = time.monotonic() - seconds
                self.executor.boards_due()
                self.executor._board_thread and self.executor._board_thread.join(30)
            due(self.executor.BOARDS_LOOK_SECONDS - 5)
            self.assertEqual(asked.call_count, 0)
            due(self.executor.BOARDS_LOOK_SECONDS + 1)
            self.assertEqual((asked.call_count, self.tells.across), (1, False))
            answer["tells_across"] = True
            due(self.executor.BOARDS_LOOK_SECONDS + 1)
            self.assertEqual((asked.call_count, self.tells.across), (2, True))
            due(self.executor.BOARDS_LOOK_SECONDS + 1)
            self.assertEqual(asked.call_count, 2)
            self.tells.console, self.transport.tells_across = False, False
            due(self.executor.BOARDS_LOOK_SECONDS + 1)
            self.assertEqual(asked.call_count, 2)

    def test_the_transport_reads_what_the_service_answers(self) -> None:
        self.assertEqual(self.transport.tell_targets(topic=A), [Elsewhere("家里的活", "家里", "codex"), Elsewhere("方案（一）", "office (2)", "claude")])


class DecidingTests(AcrossCase):
    def quiet(self, before: int) -> None:
        self.assertEqual(len(self.turns(B)), before)
        self.assertEqual([c for c in self.sends() if c.startswith("**📨 来自")], [])

    def test_a_typed_ok_sends_nothing_and_says_where_to_agree(self) -> None:
        number, before = self.to_home(), len(self.turns(B))
        card = self.tells.proposals.get(number)["card"]["message_id"]
        for typed in (f"/tell ok {number}", f"/tell ok {number} @{card}"):
            self.deliver(typed, topic=B)
            self.assertEqual(self.sends()[-1], f"第 {number} 条是转给另一台机器的，打 `/tell ok` 发不了，还在等你：请到会话「后端 接口」里，"
                                               f"点它那张卡片上的「发送」。不想发就用 `/tell no {number}`。")
            self.assertEqual(self.state_of(number), "waiting")
        self.quiet(before)
        self.deliver("/tell")
        self.assertRegex(self.sends()[-1], r"\n- 第 1 条 · 「后端 接口」→「家里的活」（机器「家里」，要在卡片上点「发送」） · \d\d:\d\d · 接口改好了$")

    def test_no_and_a_day_without_an_answer_close_it_as_ever(self) -> None:
        first, second = self.to_home(), self.to_home("第二条")
        self.deliver(f"/tell no {first}")
        self.assertEqual(self.card(first), f"**📨 第 {first} 条 · 转给「家里的活」（机器「家里」）**（没有发：你选了不发）\n\n```\n接口改好了\n```")
        self.now += tell.EXPIRY_SECONDS
        self.assertEqual(self.tells.sweep(), 1)
        self.assertIn("（机器「家里」）**（没有发：24 小时没有回复）", self.card(second))

    def test_the_services_word_closes_it_as_sent(self) -> None:
        number, before, posted = self.to_home(), len(self.turns(B)), len(self.sends())
        self.sent_line(number)
        self.assertEqual(self.state_of(number), "sent")
        self.assertEqual(self.card(number), f"**📨 第 {number} 条 · 转给「家里的活」（机器「家里」）**（已发送 · {tell.clock(self.now)}）\n\n```\n接口改好了\n```")
        self.assertEqual(self.sends()[posted:], [])
        self.quiet(before)
        self.deliver(f"/tell no {number}")
        self.assertIn("已经处理过了（已发送", self.sends()[-1])
        self.assertEqual(self.state_of(number), "sent")

    def test_what_happened_is_said_though_the_bot_had_closed_it_meanwhile(self) -> None:
        late, declined = self.to_home(), self.to_home("第二条")
        self.deliver(f"/tell no {declined}")
        self.now += tell.EXPIRY_SECONDS + 60
        self.tells.sweep()
        self.assertEqual((self.state_of(late), self.state_of(declined)), ("expired", "declined"))
        for number in (late, declined):
            self.sent_line(number)
            self.assertEqual(self.state_of(number), "sent")
            self.assertIn("**（已发送 · ", self.card(number))

    def test_the_word_is_taken_from_the_owner_with_the_cards_id_and_for_such_a_proposal_alone(self) -> None:
        there, here, before = self.to_home(), self.propose(), len(self.turns(B))
        card = self.tells.proposals.get(there)["card"]["message_id"]
        other = self.tells.proposals.get(here)["card"]["message_id"]
        self.sent_line(there, sender=MEMBER)
        self.assertEqual(self.sends()[-1], "只有机主可以查看和决定转交的消息。")
        self.sent_line(there, card=other)
        self.assertIn(f"这次点的不是第 {there} 条自己的卡片", self.sends()[-1])
        for typed in (f"/tell sent {there}", "/tell sent", f"/tell sent {there} {card}", f"/tell sent {here} @{other}"):
            self.deliver(typed)
            self.assertEqual(self.sends()[-1], TELL_USAGE, typed)
        self.assertEqual((self.state_of(there), self.state_of(here)), ("waiting", "waiting"))
        self.quiet(before)

    def test_an_older_bots_reading_of_the_file_delivers_nothing(self) -> None:
        number, before = self.to_home(), len(self.turns(B))
        record = self.tells.proposals.get(number)
        self.assertEqual(self.tells._changed(record, self.state.get_session(record["to_session"])), "「家里的活」已经关闭或解除了绑定")
        self.quiet(before)


class UnseenTests(TellCase):
    def test_signs_nobody_sees_are_refused_within_one_machine_too(self) -> None:
        self.open_sessions(A, B)
        said = "文字第 1 行有一个显示不出来的字符（{kind}，U+{code}），没有提出：卡片上看不见的字，用户没法同意；去掉后再试。"
        for text, kind, code in (("好的" + "".join(chr(0xE0100 + ord(c)) for c in "run it"), "不显示的字符（变体选择符、空白字母一类）", "E0172"),
                                 ("好\ufe0f\ufe0f", "不显示的字符（变体选择符、空白字母一类）", "FE0F"),
                                 ("好\u0301\u0301\u0301", "前面没有字的组合符号，或者连着两个以上", "0301")):
            self.assertEqual(self.ask(A, {"to": B, "text": text}), (False, said.format(kind=kind, code=code)))
        self.assertTrue(self.ask(A, {"to": B, "text": "⚠️ ❤️ 1️⃣ Việt (e\u0323\u0302)"})[0])
        self.assertEqual(tell.unseen("一\n二\u3164"), ("blank", 0x3164, 2))


del TellCase
