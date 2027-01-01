
from __future__ import annotations

import contextlib
import io
import json
import sys
import unittest
from typing import Any
from unittest import mock

from tests.helpers import REPO, SRC, BotQueue, Instance, run_admin
from zcb_console import adopt as adopt_module
from zcb_console import chat as chat_module
from zcb_console import topics
from zcb_console.__main__ import main as admin
from zcb_console.store import Store

try:
    sys.path.insert(0, str(SRC))
    sys.path.insert(0, str(REPO / "tools"))
    from coding_wand.config import Settings
    from coding_wand.events import ServerEventDecoder
    from coding_wand.ingress import Ingress, Reply, TurnQueued
    from coding_wand.policy import AccessPolicy
    from coding_wand.state import StateStore
    from coding_wand.transport_server import ServerTransport, build_client, build_fetcher
    MISSING = ""
except ImportError as exc:
    MISSING = f"the Bot's code is not importable ({exc.name})"
if not MISSING:
    try:
        import console_migrate
    except ImportError:
        MISSING = "tools/console_migrate.py is not here"

NOW = 1_790_000_000.0


def entry(name: str, topic: str, *, person: int = 10, backend: str = "claude", cwd: Any = "/srv/work/ada/proj",
          last_active: Any = NOW - 3600, **more: Any) -> dict[str, Any]:
    return {"id": (name * 32)[:32], "backend": backend, "cli_session_id": "11111111-0000-4000-8000-000000000001",
            "from_stream": 4, "from_topic": topic, "cwd": cwd, "topic": topic, "numbered": False, "owner": 8,
            "person": person, "last_active": last_active, "rows": {"turns": 3}, "something new": [1, 2], **more}


def owner(instance: Instance, name: str, auth_user: int, roots: tuple[str, ...]) -> Any:
    phone = instance.person(name, auth_user, role="owner", roots=roots)
    assert phone.json("GET", "/c/me")[0] == 200
    return phone


def plan_of(*sessions: Any) -> dict[str, Any]:
    return {"format": 1, "made_at": "2026-12-22T04:00:00.000+00:00", "schema_version": 28, "stream": 1,
            "person": 10, "map_user": {"8": 10}, "sessions": list(sessions), "left": [], "tables": {}}


class AdoptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.instance = Instance()
        self.addCleanup(self.instance.close)
        self.ada = owner(self.instance, "Ada", 1, ("/srv/work/ada",))
        self.ben = self.instance.person("Ben", 2, roots=("/srv/work/ben",))
        self.cat = owner(self.instance, "Cat", 3, ("/srv/work/cat",))
        self.store: Store = self.instance.app.store
        self.plan_path = self.instance.root / "plan.json"

    def adopt(self, plan: Any, person: int = 10, *, code: int = 0) -> str:
        self.plan_path.write_text(plan if isinstance(plan, str) else json.dumps(plan), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            got = admin(["adopt", "--dir", str(self.instance.dir), "--plan", str(self.plan_path), "--person", str(person)])
        self.assertEqual(got, code, out.getvalue())
        return out.getvalue()

    def adopt_at(self, plan: Any, person: int = 10) -> dict[str, list]:
        store = Store(self.instance.config.db_path)
        try:
            return adopt_module.adopt(store, plan, person, now=NOW)
        finally:
            store.close()

    def check(self, plan: Any, person: int = 10, *, code: int = 0) -> tuple[list[str], str]:
        self.plan_path.write_text(json.dumps(plan), encoding="utf-8")
        out, report = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(report):
            got = admin(["adopt", "--dir", str(self.instance.dir), "--plan", str(self.plan_path), "--person", str(person), "--check"])
        self.assertEqual(got, code, report.getvalue())
        written = json.loads(out.getvalue())
        self.assertEqual((sorted(written), written["format"]), (["also_taken", "format"], adopt_module.TAKEN_FORMAT))
        return written["also_taken"], report.getvalue()

    def made_for(self) -> dict[str, str]:
        return {row["key"]: row["value"] for row in self.store.all("SELECT key, value FROM meta WHERE key LIKE 'adopt:%'")}

    def rows(self, person: int | None = None) -> list[dict[str, Any]]:
        rows = self.store.all("SELECT * FROM conversations ORDER BY id")
        return [row for row in rows if person is None or row["user_id"] == person]

    def have(self, person: int, title: str, topic: str, *, archived: int = 0) -> int:
        with self.store.tx() as db:
            return int(db.execute(
                "INSERT INTO conversations(user_id, title, title_key, topic, topic_key, backend, created, last_ts, archived) "
                "VALUES (?, ?, ?, ?, ?, 'claude', 1, 1, ?)",
                (person, title, title.casefold(), topic, topic.casefold(), archived)).lastrowid)

    def test_a_conversation_for_each_session_of_the_person(self) -> None:
        plan = plan_of(entry("a", "Alpha plan"), entry("b", "Beta", backend="codex", cwd="/srv/work/ada", last_active=NOW - 60),
                       entry("c", "11\u2063 Ben's own", person=11, cwd="/srv/work/ben/x"))
        result = self.adopt_at(plan)
        self.assertEqual([name for name, _conversation in result["created"]], ["aaaaaaaa", "bbbbbbbb"])
        self.assertEqual((result["there"], result["others"], result["refused"]), ([], [], []))
        rows = self.rows()
        self.assertEqual([(row["user_id"], row["title"], row["topic"], row["topic_key"], row["backend"], row["cwd"],
                           row["last_ts"], row["created"], row["unread"], row["archived"]) for row in rows], [
            (10, "Alpha plan", "Alpha plan", "alpha plan", "claude", "/srv/work/ada/proj", NOW - 3600, NOW, 0, 0),
            (10, "Beta", "Beta", "beta", "codex", "/srv/work/ada", NOW - 60, NOW, 0, 0),
        ])
        status, data = self.ada.json("GET", "/c/conversations")
        self.assertEqual((status, [view["title"] for view in data["conversations"]]), (200, ["Beta", "Alpha plan"]))
        self.assertEqual(self.ben.json("GET", "/c/conversations")[1]["conversations"], [])
        out = self.adopt(plan, person=11)
        self.assertIn("person 11: 1 conversations made, 0 were there already", out)
        self.assertNotIn("Ben's own", out)
        self.assertEqual([view["title"] for view in self.ben.json("GET", "/c/conversations")[1]["conversations"]], ["Ben's own"])
        self.assertEqual([row["topic"] for row in self.rows(11)], ["11\u2063 Ben's own"])
        self.assertEqual(len(self.ada.json("GET", "/c/conversations")[1]["conversations"]), 2)
        self.assertEqual(self.store.all("SELECT COUNT(*) AS n FROM messages")[0]["n"], 0)

    def test_a_second_run_makes_nothing(self) -> None:
        plan = plan_of(entry("a", "Alpha plan"), entry("b", "Beta"))
        self.adopt(plan)
        before = self.rows()
        out = self.adopt(plan)
        self.assertIn("person 10: 0 conversations made, 2 were there already", out)
        self.assertIn(f"session aaaaaaaa: conversation {before[0]['id']} was made for it already", out)
        self.assertEqual(self.rows(), before)
        self.assertEqual(self.made_for(), {"adopt:" + "a" * 32: str(before[0]["id"]), "adopt:" + "b" * 32: str(before[1]["id"])})

    def test_what_the_person_sends_there_goes_out_under_the_plans_topic_and_the_answer_comes_back(self) -> None:
        bot = BotQueue(self.instance.app)
        self.adopt(plan_of(entry("a", "Alpha plan")))
        conversation = self.rows()[0]["id"]
        self.assertEqual(bot.lines(), [])
        self.assertEqual(self.ada.send(conversation, "go on")[0], 200)
        self.assertEqual(bot.lines(), [("Alpha plan", "go on")])
        self.instance.app.chat.bot_send("alpha PLAN", "done")
        self.assertEqual([(message["from"], message["content"]) for message in self.ada.messages(conversation)],
                         [("me", "go on"), ("bot", "done")])

    def test_a_title_the_person_has_already_is_numbered(self) -> None:
        self.have(10, "Beta", "an older topic")
        self.have(10, "Gamma", "gone", archived=1)
        self.have(11, "Delta", "Ben's delta")
        out = self.adopt(plan_of(entry("b", "Beta"), entry("c", "Gamma"), entry("d", "Delta"), entry("e", "beta")), code=1)
        mine = {row["topic"]: row["title"] for row in self.rows(10)}
        self.assertEqual({topic: mine[topic] for topic in ("Beta", "Gamma", "Delta")},
                         {"Beta": "Beta 2", "Gamma": "Gamma", "Delta": "Delta"})
        self.assertNotIn("beta", mine)
        self.assertIn("session eeeeeeee: NOT ADOPTED: its topic is that of session bbbbbbbb of this plan", out)

    def test_the_persons_own_older_conversation_of_that_topic_is_said_and_left_alone(self) -> None:
        own = self.have(10, "Renamed since", "Alpha plan")
        before = self.rows()
        out = self.adopt(plan_of(entry("a", "alpha PLAN"), entry("c", "Gamma")), code=1)
        self.assertIn(f"session aaaaaaaa: NOT ADOPTED: its topic is conversation {own} of this person, which was not "
                      "made for it: the session speaks into that conversation", out)
        self.assertIn("person 10: 1 conversations made, 0 were there already", out)
        self.assertEqual(self.rows()[:1], before)
        self.assertEqual([row["topic"] for row in self.rows(10)], ["Alpha plan", "Gamma"])
        self.assertEqual(list(self.made_for()), ["adopt:" + "c" * 32])
        out = self.adopt(plan_of(entry("a", "alpha PLAN"), entry("c", "Gamma")), code=1)
        self.assertIn("person 10: 0 conversations made, 1 were there already", out)
        self.assertIn(f"conversation {own} of this person, which was not made for it", out)

    def test_another_persons_conversation_of_that_topic_stops_everything(self) -> None:
        other = self.cat.new("/srv/work/cat", title="beta")["id"]
        self.assertEqual(self.store.conversation(other)["topic"], "beta")
        before, meta = self.rows(), self.store.all("SELECT * FROM meta ORDER BY key")
        out = self.adopt(plan_of(entry("a", "Alpha plan"), entry("b", "Beta"), entry("c", "Gamma")), code=3)
        self.assertEqual(adopt_module.ANOTHER_PERSONS, 3)
        self.assertIn(f"session bbbbbbbb: NOT ADOPTED: its topic is conversation {other} of another person: "
                      "THAT PERSON WOULD REACH THIS SESSION", out)
        self.assertIn("person 10: NOTHING WAS MADE (2 sessions would have got a conversation, 0 have one)", out)
        self.assertIn("DO NOT START THE BOT", out)
        self.assertIn("Put the console Bot's database from before back, and plan again with `--also-taken`.", out)
        self.assertNotIn("Beta", out)
        self.assertEqual((self.rows(), self.store.all("SELECT * FROM meta ORDER BY key")), (before, meta))
        self.assertIn("person 11: 0 conversations made", self.adopt(plan_of(entry("b", "Beta")), person=11))

    def test_check_writes_nothing_and_says_what_each_session_would_meet(self) -> None:
        self.adopt(plan_of(entry("d", "Delta")))
        own = self.have(10, "Renamed since", "Alpha plan")
        other = self.have(11, "Ben's", "beta")
        before, meta = self.rows(), self.store.all("SELECT * FROM meta ORDER BY key")
        plan = plan_of(entry("a", "alpha PLAN"), entry("b", "Beta"), entry("c", "Gamma"), entry("d", "Delta"),
                       entry("e", "Ben's own", person=11))
        taken, report = self.check(plan, code=1)
        self.assertEqual(taken, ["alpha PLAN", "Beta"])
        self.assertIn("person 10: 1 sessions would get a conversation, 1 have one; nothing was written", report)
        self.assertIn(f"session aaaaaaaa: TAKEN: its topic is conversation {own} of this person, which was not made for it\n", report)
        self.assertIn(f"session bbbbbbbb: TAKEN: its topic is conversation {other} of another person\n", report)
        self.assertIn(f"session dddddddd: conversation {before[0]['id']} was made for it already", report)
        self.assertIn("TAKEN: plan again with `--also-taken`", report)
        self.assertNotIn("Beta", report)
        self.assertNotIn("OK:", report)
        self.assertEqual((self.rows(), self.store.all("SELECT * FROM meta ORDER BY key")), (before, meta))
        plan = {**plan_of(entry("a", "alpha PLAN (2)"), entry("b", "Beta (2)"), entry("c", "Gamma"), entry("d", "Delta")),
                "also_taken": ["alpha PLAN", "Beta"]}
        taken, report = self.check(plan)
        self.assertEqual(taken, ["alpha PLAN", "Beta"])
        self.assertIn("person 10: 3 sessions would get a conversation, 1 have one", report)
        self.assertIn("OK: every session of this person in the plan would get a conversation of its own, or has one", report)
        self.assertEqual((self.rows(), self.store.all("SELECT * FROM meta ORDER BY key")), (before, meta))
        self.cat.new("/srv/work/cat", title="Beta (2)")
        self.assertEqual(self.check(plan, code=1)[0], ["alpha PLAN", "Beta", "Beta (2)"])
        taken, report = self.check(plan_of(entry("g", "Backend", backend="gpt")), code=1)
        self.assertEqual(taken, [])
        self.assertIn("session gggggggg: NOT ADOPTED: an unknown backend", report)
        self.assertNotIn("OK:", report)

    def test_a_session_is_adopted_only_under_a_topic_its_person_may_have(self) -> None:
        mark = topics.PERSON_MARK
        out = self.adopt(plan_of(entry("a", "Bare for a member", person=11), entry("b", f"10{mark} Ada's number", person=11),
                                 entry("c", f"11{mark} His own", person=11)), person=11, code=1)
        self.assertIn("session aaaaaaaa: NOT ADOPTED: a topic this person may not have (a member's topic carries the "
                      "member: plan with `--member` and the person's id; an owner the service does not know as one "
                      "yet: sign in to the page once)", out)
        self.assertIn("session bbbbbbbb: NOT ADOPTED: a topic that carries another person", out)
        self.assertEqual([(row["topic"], row["title"]) for row in self.rows(11)], [(f"11{mark} His own", "His own")])
        out = self.adopt(plan_of(entry("d", "Bare"), entry("e", f"10{mark} Carries me"), entry("f", f"11{mark} Carries Ben")), code=1)
        self.assertIn("session ffffffff: NOT ADOPTED: a topic that carries another person", out)
        self.assertEqual([row["topic"] for row in self.rows(10)], ["Bare", f"10{mark} Carries me"])
        taken, report = self.check(plan_of(entry("a", "Bare for a member", person=11)), person=11, code=1)
        self.assertEqual(taken, [])
        self.assertIn("plan with `--member`", report)
        self.assertNotIn("OK:", report)

    def test_a_topic_kept_for_the_bots_notices_is_taken(self) -> None:
        notice = topics.NOTICE_TOPICS[0]
        plan = plan_of(entry("a", notice.upper()), entry("b", "Beta"))
        taken, report = self.check(plan, code=1)
        self.assertEqual(taken, [notice.upper()])
        self.assertIn("session aaaaaaaa: TAKEN: its topic is kept for the Bot's notices or the owner's scripts\n", report)
        self.assertIn("TAKEN: plan again with `--also-taken`", report)
        out = self.adopt(plan, code=1)
        self.assertIn("session aaaaaaaa: NOT ADOPTED: its topic is kept for the Bot's notices or the owner's scripts\n", out)
        self.assertEqual([row["topic"] for row in self.rows()], ["Beta"])
        store = Store(self.instance.config.db_path)
        try:
            result = adopt_module.adopt(store, plan_of(entry("c", "nightly JOB"), entry("d", "Delta")), 10, now=NOW,
                                        reserved=topics.reserved(["Nightly job"]))
        finally:
            store.close()
        self.assertEqual(([name for name, _why in result["own"]], [topic for topic, _none in result["taken"]]),
                         (["cccccccc"], ["nightly JOB"]))
        self.assertEqual([row["topic"] for row in self.rows()], ["Beta", "Delta"])
        settings = json.loads((self.instance.dir / "config.json").read_text(encoding="utf-8"))
        (self.instance.dir / "config.json").write_text(json.dumps({**settings, "reserved_topics": ["Nightly job"]}), encoding="utf-8")
        self.assertEqual(self.check(plan_of(entry("c", "nightly JOB")), code=1)[0], ["nightly JOB"])

    def test_no_option_is_taken_by_its_first_letters(self) -> None:
        self.plan_path.write_text(json.dumps(plan_of(entry("a", "Alpha plan"))), encoding="utf-8")
        for words in (["--pl", str(self.plan_path), "--person", "10"], ["--plan", str(self.plan_path), "--pers", "10"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                admin(["adopt", "--dir", str(self.instance.dir), *words])
        self.assertEqual(self.rows(), [])

    def test_the_directory_is_kept_only_under_the_persons_roots(self) -> None:
        self.adopt(plan_of(entry("a", "Inside", cwd="/srv/work/ada/deep/er"), entry("b", "Outside", cwd="/srv/work/ben"),
                           entry("c", "Odd", cwd="/srv/work/ada/../ben"), entry("d", "None", cwd=None),
                           entry("e", "Number", cwd=7), entry("f", "Root", cwd="/srv/work/ada")))
        self.assertEqual({row["title"]: row["cwd"] for row in self.rows()},
                         {"Inside": "/srv/work/ada/deep/er", "Outside": None, "Odd": None, "None": None, "Number": None,
                          "Root": "/srv/work/ada"})

    def test_a_time_that_is_none_is_now(self) -> None:
        self.adopt_at(plan_of(entry("a", "No time", last_active=None), entry("b", "Later", last_active=NOW + 5),
                              entry("c", "Text", last_active="yesterday"), entry("d", "Nan", last_active=float("nan")),
                              entry("e", "True", last_active=True), entry("f", "Whole", last_active=1_700_000_000)))
        self.assertEqual({row["title"]: row["last_ts"] for row in self.rows()},
                         {"No time": NOW, "Later": NOW, "Text": NOW, "Nan": NOW, "True": NOW, "Whole": 1_700_000_000.0})

    def test_a_topic_the_title_rule_does_not_take_gets_a_default_title(self) -> None:
        joined = "family \u200d plan"
        self.adopt(plan_of(entry("a", joined, backend="codex")))
        self.assertEqual([(row["topic"], row["title"]) for row in self.rows()], [(joined, "codex aaaaaaaa")])

    def test_entries_that_do_not_fit_are_left_out_and_said(self) -> None:
        out = self.adopt(plan_of(
            entry("a", "two  spaces"), entry("b", " leading"), entry("c", "x" * 61), entry("d", ""), entry("e", 5),
            entry("f", "lone \ud800 surrogate"), entry("g", "Backend", backend="gpt"), "not an entry",
            entry("h", "No person", person="10"), entry("i", "Flag", person=True), entry("j", "x" * 60),
            {**entry("k", "Odd id"), "id": "../etc/x"}, {**entry("l", "No id"), "id": None}), code=1)
        self.assertEqual(sorted(row["topic"] for row in self.rows()), ["x" * 60])
        for name in "abcdef":
            self.assertIn(f"session {name * 8}: NOT ADOPTED: a topic the service cannot serve", out)
        self.assertIn("session gggggggg: NOT ADOPTED: an unknown backend", out)
        self.assertIn("session ?: NOT ADOPTED: not an entry", out)
        self.assertIn("session hhhhhhhh: NOT ADOPTED: no person", out)
        self.assertNotIn("etc", out)
        self.assertEqual(out.count("session ?: NOT ADOPTED: no session id"), 2)

    def test_what_is_no_plan_or_nobody_changes_nothing(self) -> None:
        for plan in ("not json", "[]", json.dumps({**plan_of(entry("a", "Alpha")), "format": 2}),
                     json.dumps({"format": 1, "sessions": "many"}), "[" * 100000):
            self.assertIn("error:", self.adopt(plan, code=2))
        self.assertIn("no person 13", self.adopt(plan_of(entry("a", "Alpha", person=13)), person=13, code=2))
        out = io.StringIO()
        with contextlib.redirect_stderr(out):
            self.assertEqual(admin(["adopt", "--dir", str(self.instance.dir), "--plan", str(self.instance.root / "none.json"),
                                    "--person", "10"]), 2)
        self.assertIn("cannot read the plan", out.getvalue())
        self.assertEqual(self.rows(), [])

    def test_the_plan_can_come_on_standard_input(self) -> None:
        data = json.dumps(plan_of(entry("a", "Alpha plan"))).encode("utf-8")
        with mock.patch("sys.stdin", mock.Mock(buffer=io.BytesIO(data))):
            self.assertIn("1 conversations made", run_admin("adopt", "--dir", str(self.instance.dir), "--plan", "-", "--person", "10"))
        self.assertEqual([row["topic"] for row in self.rows()], ["Alpha plan"])


@unittest.skipIf(MISSING, MISSING)
class BothSidesTests(unittest.TestCase):

    def test_the_two_sides_shape_and_number_a_topic_alike(self) -> None:
        for topic in ("Plain", "two  spaces", "tab\there", "x" * 60, "y" * 59 + " tail", "trailing " + "z" * 51 + " q"):
            with self.subTest(topic=topic):
                shaped = console_migrate.console_form(topic.strip())
                self.assertEqual(adopt_module._topic(shaped), shaped)
                self.assertEqual(console_migrate.numbered(shaped, 2), chat_module._numbered(shaped, 2, " ({n})"))
                self.assertEqual(adopt_module._topic(console_migrate.numbered(shaped, 12)), console_migrate.numbered(shaped, 12))
        self.assertEqual(console_migrate.MAX_TOPIC, chat_module.MAX_TITLE)
        self.assertEqual(console_migrate.PLAN_FORMAT, adopt_module.PLAN_FORMAT)

    def test_the_tool_cuts_a_topic_as_the_services_route_for_the_bots_posts_does(self) -> None:
        instance = Instance()
        self.addCleanup(instance.close)
        client = build_client(instance.keyfile)
        self.addCleanup(lambda: client.session and client.session.close())
        transport = ServerTransport(client, fetch=build_fetcher(client), sleep=lambda _: None)

        def served(topic: str) -> str:
            transport.send_text(stream_id=1, topic=topic, content="made up")
            return instance.app.store.all("SELECT topic FROM messages ORDER BY id DESC LIMIT 1")[0]["topic"]

        corner = "y" * 59 + " tail"
        for topic in ("Plain", "two  spaces", "tab\there", "  both ends  ", "x" * 60, "z" * 75, corner,
                      "w" * 58 + "  " + "v" * 5, "u" * 59 + "   ", "中文 话题  两个空格"):
            with self.subTest(topic=topic):
                written = console_migrate.console_form(topic)
                self.assertEqual(served(topic), written)
                self.assertEqual(topics.cut(topic), written)
                self.assertEqual(served(written), written)
                self.assertEqual(adopt_module._topic(written), written)
        self.assertEqual(console_migrate.console_form(corner), "y" * 59)
        self.assertEqual(console_migrate.MAX_TOPIC, chat_module.MAX_TITLE)

    def test_the_two_sides_give_a_members_session_the_same_topic(self) -> None:
        self.assertEqual(console_migrate.PERSON_MARK, topics.PERSON_MARK)
        ben = {"id": 11, "owner": 0}
        for title in ("Plain", "x" * 60, "y" * 55 + " tail", "中文标题", "a (2)"):
            with self.subTest(title=title):
                written = console_migrate.member_form(11, title)
                base = topics.for_person(ben, title)
                self.assertEqual(written, base[:chat_module.MAX_TITLE].rstrip())
                self.assertEqual(console_migrate.numbered(written, 2), chat_module._numbered(base, 2, " ({n})"))
                self.assertEqual(console_migrate.numbered(written, 12), chat_module._numbered(base, 12, " ({n})"))
                for topic in (written, console_migrate.numbered(written, 2)):
                    self.assertEqual((topics.cut(topic), topics.person_of(topic), topics.belongs(topic, ben)), (topic, 11, True))
                    self.assertEqual(adopt_module._topic(topic), topic)
                    self.assertFalse(topics.belongs(topic, {"id": 12, "owner": 0}))
        self.assertEqual(console_migrate.member_form(11, "Plain"), "11\u2063 Plain")

    def test_a_members_session_the_tool_moved_is_the_members_and_nobody_elses(self) -> None:
        instance = Instance()
        self.addCleanup(instance.close)
        root = instance.root
        work = root / "work"
        (work / "ben" / "shed").mkdir(parents=True)
        ada = owner(instance, "Ada", 1, (str(work / "ada"),))
        ben = instance.person("Ben", 2, roots=(str(work / "ben"),))
        old_db, console_db = StateStore(root / "old-bot.sqlite3"), StateStore(root / "console-bot.sqlite3")
        old_db.initialize()
        console_db.initialize()
        session = old_db.create_session(owner_user_id=12, stream_id=4, topic="Shed", created_by_message_id=1,
                                          backend="claude", cwd=str(work / "ben" / "shed"),
                                          cli_session_id="13131313-0000-4000-8000-000000000013")
        plan_path, result = root / "plan.json", root / "result.sqlite3"
        planning = ["plan", "--from", str(old_db.path), "--into", str(console_db.path), "--out", str(plan_path),
                    "--map-user", "12:11"]

        def check() -> tuple[int, str]:
            out, report = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(report):
                code = admin(["adopt", "--dir", str(instance.dir), "--plan", str(plan_path), "--person", "11", "--check"])
            return code, report.getvalue()

        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(console_migrate.main(planning), 0)
        code, report = check()
        self.assertEqual(code, 1, report)
        self.assertIn("plan with `--member`", report)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(console_migrate.main([*planning, "--member", "11"]), 0)
        code, report = check()
        self.assertEqual(code, 0, report)
        plan = console_migrate.read_plan(plan_path)
        topic = plan["sessions"][0]["topic"]
        self.assertEqual(topic, f"11{topics.PERSON_MARK} Shed")
        console_migrate.snapshot(console_db.path, result)
        self.assertEqual(console_migrate.apply_plan(plan, old_db.path, result)["sessions"], 1)
        self.assertEqual(console_migrate.verify(result, plan)[0], [])
        self.assertIn("person 11: 1 conversations made", run_admin("adopt", "--dir", str(instance.dir),
                                                                   "--plan", str(plan_path), "--person", "11"))
        (bens,) = ben.json("GET", "/c/conversations")[1]["conversations"]
        self.assertEqual((bens["title"], bens["cwd"]), ("Shed", str(work / "ben" / "shed")))
        self.assertEqual(ada.json("GET", "/c/conversations")[1]["conversations"], [])
        queue = BotQueue(instance.app)
        self.assertEqual(ben.send(bens["id"], "sweep it")[0], 200)
        (message,) = queue.messages()
        self.assertEqual(message["subject"], topic)
        store = StateStore(result)
        settings = Settings.from_env({
            "WAND_KEYFILE": str(instance.keyfile), "WAND_ALLOWED_USER_IDS": "10,11", "WAND_ALLOWED_STREAM_IDS": "1",
            "WAND_WORKSPACE_ROOTS": str(work), "WAND_STATE_DIR": str(root / "bot-state"), "WAND_DATA_DIR": str(root / "bot-data"),
            "WAND_CLAUDE_HOME": str(root / "claude"), "WAND_CLAUDE_ACCOUNTS_DIR": str(root / "accounts"),
            "WAND_CODEX_HOME": str(root / "codex"), "WAND_ANTIGRAVITY_HOME": str(root / "agy"),
        })
        ingress = Ingress(settings=settings, state=store,
                          policy=AccessPolicy(settings.allowed_user_ids, settings.allowed_stream_ids),
                          private_stream_ids=frozenset({1}), bot_user_ids=frozenset({1}))
        actions = ingress.handle(ServerEventDecoder("q").decode({"id": 0, "type": "message", "message": message}))
        self.assertEqual([type(action) for action in actions], [TurnQueued], actions)
        self.assertEqual(actions[0].turn["session_id"], session["id"])
        client = build_client(instance.keyfile)
        self.addCleanup(lambda: client.session and client.session.close())
        transport = ServerTransport(client, fetch=build_fetcher(client), sleep=lambda _: None)
        bound = store.get_session(session["id"])
        transport.send_text(stream_id=int(bound["stream_id"]), topic=str(bound["current_topic"]), content="swept")
        self.assertEqual([(shown["from"], shown["content"]) for shown in ben.messages(bens["id"])],
                         [("me", "sweep it"), ("bot", "swept")])
        self.assertEqual(ada.json("GET", "/c/conversations")[1]["conversations"], [])

    def test_a_session_the_tool_moved_is_reached_through_the_conversation_adopt_made(self) -> None:
        instance = Instance()
        self.addCleanup(instance.close)
        root = instance.root
        work = root / "work"
        (work / "ada" / "garden").mkdir(parents=True)
        ada = owner(instance, "Ada", 1, (str(work / "ada"),))
        old_db, console_db = StateStore(root / "old-bot.sqlite3"), StateStore(root / "console-bot.sqlite3")
        old_db.initialize()
        console_db.initialize()
        session = old_db.create_session(owner_user_id=8, stream_id=4, topic="Garden  plan", created_by_message_id=1,
                                          backend="codex", cwd=str(work / "ada" / "garden"),
                                          cli_session_id="12121212-0000-4000-8000-000000000012")
        turn, _created = old_db.enqueue_turn(session_id=session["id"], source_message_id=2, prompt="plant the beans")
        old_db.claim_next_turn(1)
        old_db.finish_turn(turn["id"], "done", final_text="planted")
        plan_path, result = root / "plan.json", root / "result.sqlite3"
        console_migrate.write_plan(console_migrate.make_plan(old_db.path, console_db.path, map_user={8: 10}), plan_path)
        console_migrate.snapshot(console_db.path, result)
        plan = console_migrate.read_plan(plan_path)
        self.assertEqual(console_migrate.apply_plan(plan, old_db.path, result)["sessions"], 1)
        self.assertEqual(console_migrate.verify(result, plan)[0], [])
        self.assertIn("person 10: 1 conversations made", run_admin("adopt", "--dir", str(instance.dir),
                                                                   "--plan", str(plan_path), "--person", "10"))
        views = ada.json("GET", "/c/conversations")[1]["conversations"]
        self.assertEqual([(view["title"], view["backend"], view["cwd"]) for view in views],
                         [("Garden plan", "codex", str(work / "ada" / "garden"))])
        self.assertLess(views[0]["last_ts"], instance.app.store.conversation(views[0]["id"])["created"])
        queue = BotQueue(instance.app)
        self.assertEqual(ada.send(views[0]["id"], "water them")[0], 200)
        (message,) = queue.messages()
        store = StateStore(result)
        settings = Settings.from_env({
            "WAND_KEYFILE": str(instance.keyfile), "WAND_ALLOWED_USER_IDS": "10", "WAND_ALLOWED_STREAM_IDS": "1",
            "WAND_WORKSPACE_ROOTS": str(work), "WAND_STATE_DIR": str(root / "bot-state"), "WAND_DATA_DIR": str(root / "bot-data"),
            "WAND_CLAUDE_HOME": str(root / "claude"), "WAND_CLAUDE_ACCOUNTS_DIR": str(root / "accounts"),
            "WAND_CODEX_HOME": str(root / "codex"), "WAND_ANTIGRAVITY_HOME": str(root / "agy"),
        })
        ingress = Ingress(settings=settings, state=store,
                          policy=AccessPolicy(settings.allowed_user_ids, settings.allowed_stream_ids),
                          private_stream_ids=frozenset({1}), bot_user_ids=frozenset({1}))
        actions = ingress.handle(ServerEventDecoder("q").decode({"id": 0, "type": "message", "message": message}))
        self.assertEqual([type(action) for action in actions], [TurnQueued], actions)
        self.assertEqual(actions[0].turn["session_id"], session["id"])
        client = build_client(instance.keyfile)
        self.addCleanup(lambda: client.session and client.session.close())
        transport = ServerTransport(client, fetch=build_fetcher(client), sleep=lambda _: None)
        bound = store.get_session(session["id"])
        transport.send_text(stream_id=int(bound["stream_id"]), topic=str(bound["current_topic"]), content="watered")
        self.assertEqual([(shown["from"], shown["content"]) for shown in ada.messages(views[0]["id"])],
                         [("me", "water them"), ("bot", "watered")])

    def test_a_topic_that_is_another_owners_conversation_is_planned_around(self) -> None:
        instance = Instance()
        self.addCleanup(instance.close)
        root = instance.root
        work = root / "work"
        (work / "ada" / "garden").mkdir(parents=True)
        ada = owner(instance, "Ada", 1, (str(work / "ada"),))
        cat = owner(instance, "Cat", 2, (str(work / "cat"),))
        cats = cat.new(str(work / "cat"), title="Garden plan")["id"]
        self.assertEqual(instance.app.store.conversation(cats)["topic"], "Garden plan")
        old_db, console_db = StateStore(root / "old-bot.sqlite3"), StateStore(root / "console-bot.sqlite3")
        old_db.initialize()
        console_db.initialize()
        session = old_db.create_session(owner_user_id=8, stream_id=4, topic="Garden  plan", created_by_message_id=1,
                                          backend="codex", cwd=str(work / "ada" / "garden"),
                                          cli_session_id="12121212-0000-4000-8000-000000000012")
        plan_path, taken_path = root / "plan.json", root / "taken.json"
        planning = ["plan", "--from", str(old_db.path), "--into", str(console_db.path), "--out", str(plan_path),
                    "--map-user", "8:10"]

        def tool(*words: str) -> None:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(console_migrate.main(list(words)), 0, words)

        def check() -> tuple[int, str]:
            out, report = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(report):
                code = admin(["adopt", "--dir", str(instance.dir), "--plan", str(plan_path), "--person", "10", "--check"])
            taken_path.write_text(out.getvalue(), encoding="utf-8")
            return code, report.getvalue()

        def bot_on(path: Any) -> tuple[Any, Any]:
            store = StateStore(path)
            settings = Settings.from_env({
                "WAND_KEYFILE": str(instance.keyfile), "WAND_ALLOWED_USER_IDS": "10,11", "WAND_ALLOWED_STREAM_IDS": "1",
                "WAND_WORKSPACE_ROOTS": str(work), "WAND_STATE_DIR": str(root / "bot-state"), "WAND_DATA_DIR": str(root / "bot-data"),
                "WAND_CLAUDE_HOME": str(root / "claude"), "WAND_CLAUDE_ACCOUNTS_DIR": str(root / "accounts"),
                "WAND_CODEX_HOME": str(root / "codex"), "WAND_ANTIGRAVITY_HOME": str(root / "agy"),
            })
            return store, Ingress(settings=settings, state=store,
                                  policy=AccessPolicy(settings.allowed_user_ids, settings.allowed_stream_ids),
                                  private_stream_ids=frozenset({1}), bot_user_ids=frozenset({1}))

        queue = BotQueue(instance.app)
        events = iter(range(1000))

        def typed(phone: Any, conversation: int, text: str, ingress: Any) -> tuple:
            self.assertEqual(phone.send(conversation, text)[0], 200)
            (message,) = queue.messages()
            return ingress.handle(ServerEventDecoder("q").decode({"id": next(events), "type": "message", "message": message}))

        tool(*planning)
        self.assertEqual(console_migrate.read_plan(plan_path)["sessions"][0]["topic"], "Garden plan")
        unchecked = root / "unchecked.sqlite3"
        console_migrate.snapshot(console_db.path, unchecked)
        tool("apply", "--plan", str(plan_path), "--from", str(old_db.path), "--into", str(unchecked))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(admin(["adopt", "--dir", str(instance.dir), "--plan", str(plan_path), "--person", "10"]), 3)
        self.assertIn("DO NOT START THE BOT", out.getvalue())
        self.assertEqual(ada.json("GET", "/c/conversations")[1]["conversations"], [])
        store, ingress = bot_on(unchecked)
        actions = typed(cat, cats, "pwd", ingress)
        self.assertEqual([type(action) for action in actions], [TurnQueued], actions)
        self.assertEqual(actions[0].turn["session_id"], session["id"])

        code, report = check()
        self.assertEqual(code, 1, report)
        self.assertIn(f"TAKEN: its topic is conversation {cats} of another person", report)
        tool(*planning, "--also-taken", str(taken_path))
        plan = console_migrate.read_plan(plan_path)
        self.assertEqual([(entry["topic"], entry["numbered"]) for entry in plan["sessions"]], [("Garden plan (2)", True)])
        code, report = check()
        self.assertEqual(code, 0, report)
        self.assertIn("OK: every session", report)
        self.assertEqual(json.loads(taken_path.read_text(encoding="utf-8"))["also_taken"], ["Garden plan"])
        result = root / "result.sqlite3"
        console_migrate.snapshot(console_db.path, result)
        tool("apply", "--plan", str(plan_path), "--from", str(old_db.path), "--into", str(result))
        self.assertEqual(console_migrate.verify(result, plan)[0], [])
        self.assertIn("person 10: 1 conversations made", run_admin("adopt", "--dir", str(instance.dir),
                                                                   "--plan", str(plan_path), "--person", "10"))
        (adas,) = ada.json("GET", "/c/conversations")[1]["conversations"]
        self.assertEqual(instance.app.store.conversation(adas["id"])["topic"], "Garden plan (2)")
        store, ingress = bot_on(result)
        actions = typed(cat, cats, "pwd", ingress)
        self.assertEqual([type(action) for action in actions], [Reply], actions)
        self.assertEqual(store.list_turns(session["id"]), [])
        actions = typed(ada, adas["id"], "water them", ingress)
        self.assertEqual([type(action) for action in actions], [TurnQueued], actions)
        self.assertEqual(actions[0].turn["session_id"], session["id"])


if __name__ == "__main__":
    unittest.main()
