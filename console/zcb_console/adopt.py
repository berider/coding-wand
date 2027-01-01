
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from typing import Any

from . import topics
from .actions import clean_directory, inside
from .chat import Chat, _numbered, clean_title
from .config import BACKENDS, Config, ConfigError
from .errors import Refused
from .store import Store

PLAN_FORMAT = 1
TAKEN_FORMAT = 1
MAX_PLAN_BYTES = 16 * 1024 * 1024
MADE_FOR = "adopt:"
ANOTHER_PERSONS = 3


def _short(value: Any) -> str:
    text = value[:8] if isinstance(value, str) else ""
    return text if text.isalnum() and text.isascii() else "?"


def _topic(value: Any) -> str | None:
    if not isinstance(value, str) or not value or topics.cut(value) != value:
        return None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return value


def _session(value: Any) -> str | None:
    if isinstance(value, str) and 1 <= len(value) <= 64 and value.isascii() and value.replace("-", "").isalnum():
        return value
    return None


def _title(db: Any, person_id: int, topic: str, default: str) -> str:
    if topics.person_of(topic) is not None:
        topic = topic.split(topics.PERSON_MARK, 1)[1]
    try:
        base = clean_title(topic)
    except Refused:
        base = default
    for n in range(1, 10000):
        title = base if n == 1 else _numbered(base, n, " {n}")
        if not Chat._title_taken(db, person_id, title):
            return title
    raise RuntimeError("no free title")


def adopt(store: Store, plan: Any, person_id: int, *, now: float | None = None, check: bool = False,
          reserved: frozenset[str] | None = None) -> dict[str, list[tuple[str, Any]]]:
    if not isinstance(plan, dict) or plan.get("format") != PLAN_FORMAT or not isinstance(plan.get("sessions"), list):
        raise ConfigError("not a plan: a plan is a JSON object with \"format\": 1 and a list \"sessions\"")
    person = store.person(person_id)
    if person is None:
        raise ConfigError(f"no person {person_id}: `list-people` shows who there is")
    now = time.time() if now is None else now
    reserved = topics.reserved() if reserved is None else reserved
    result: dict[str, list[tuple[str, Any]]] = {"created": [], "there": [], "own": [], "others": [], "refused": []}
    told = plan.get("also_taken")
    taken = [topic for topic in told if isinstance(topic, str)] if isinstance(told, list) else []
    with store.tx() as db:
        fresh: list[tuple[str, str, dict[str, Any]]] = []
        claimed: dict[str, str] = {}
        for entry in plan["sessions"]:
            if not isinstance(entry, dict):
                result["refused"].append(("?", "not an entry"))
                continue
            owner = entry.get("person")
            if not isinstance(owner, int):
                result["refused"].append((_short(entry.get("id")), "no person"))
                continue
            if owner != person_id:
                continue
            name, topic, backend = _short(entry.get("id")), _topic(entry.get("topic")), entry.get("backend")
            session = _session(entry.get("id"))
            if session is None:
                result["refused"].append((name, "no session id"))
                continue
            if topic is None:
                result["refused"].append((name, "a topic the service cannot serve"))
                continue
            if backend not in BACKENDS:
                result["refused"].append((name, "an unknown backend"))
                continue
            if not topics.belongs(topic, person):
                result["refused"].append((name, "a topic this person may not have (a member's topic carries the "
                                                "member: plan with `--member` and the person's id; an owner the "
                                                "service does not know as one yet: sign in to the page once)"
                                          if topics.person_of(topic) is None else
                                          "a topic that carries another person"))
                continue
            key = topic.casefold()
            if key in reserved:
                result["own"].append((name, "kept for the Bot's notices or the owner's scripts"))
                taken.append(topic)
                continue
            if key in claimed:
                result["own"].append((name, f"that of session {_short(claimed[key])} of this plan"))
                taken.append(topic)
                continue
            existing = db.execute("SELECT id, user_id FROM conversations WHERE machine_id = 1 AND topic_key = ?",
                                  (key,)).fetchone()
            if existing is None:
                claimed[key] = session
                fresh.append((session, topic, entry))
                continue
            made = db.execute("SELECT value FROM meta WHERE key = ?", (MADE_FOR + session,)).fetchone()
            if existing["user_id"] != person_id:
                result["others"].append((name, existing["id"]))
                taken.append(topic)
            elif made is not None and made["value"] == str(existing["id"]):
                result["there"].append((name, existing["id"]))
            else:
                result["own"].append((name, existing["id"]))
                taken.append(topic)
        for session, topic, entry in fresh:
            name, backend = _short(session), entry["backend"]
            if check or result["others"]:
                result["created"].append((name, None))
                continue
            cwd = clean_directory(entry.get("cwd"))
            if cwd is not None and not inside(cwd, person["roots"]):
                cwd = None
            last = entry.get("last_active")
            usable = isinstance(last, (int, float)) and not isinstance(last, bool) and math.isfinite(last) and 0 < last <= now
            title = _title(db, person_id, topic, f"{backend} {name}")
            cursor = db.execute(
                "INSERT INTO conversations(user_id, title, title_key, topic, topic_key, backend, cwd, created, last_ts) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (person_id, title, title.casefold(), topic, topic.casefold(), backend, cwd, now, float(last) if usable else now))
            db.execute("INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                       (MADE_FOR + session, str(int(cursor.lastrowid))))
            result["created"].append((name, int(cursor.lastrowid)))
    result["taken"] = [(topic, None) for topic in dict.fromkeys(taken)]
    return result


def add_parser(commands: Any, where: dict[str, Any]) -> None:
    parser = commands.add_parser("adopt", help="conversations for CLI sessions that a plan names",
                                 allow_abbrev=False)
    parser.add_argument("--dir", **where)
    parser.add_argument("--plan", required=True, help="the plan the migration tool wrote; - reads it from standard input")
    parser.add_argument("--person", type=int, required=True, help="whose conversations: an id from `list-people`")
    parser.add_argument("--check", action="store_true",
                        help="write nothing: say which sessions would get a conversation and whose topics are taken; "
                             "the taken topics go to standard output, for the migration tool to plan again with")


def command(args: argparse.Namespace) -> int:
    config = Config.load(args.dir)
    if not config.local_bot:
        raise ConfigError("this console has no Bot of its own (local_bot is false), and adopt makes conversations for "
                          "that Bot only; sessions of another machine are continued from the page: "
                          "New conversation, \"Resume a session\"")
    try:
        if args.plan == "-":
            raw = sys.stdin.buffer.read(MAX_PLAN_BYTES + 1)
        else:
            with open(args.plan, "rb") as handle:
                raw = handle.read(MAX_PLAN_BYTES + 1)
        if len(raw) > MAX_PLAN_BYTES:
            raise ConfigError("the plan is too large to be one")
        plan = json.loads(raw.decode("utf-8"))
    except OSError as exc:
        raise ConfigError(f"cannot read the plan: {exc.strerror or exc}") from exc
    except (ValueError, RecursionError) as exc:
        raise ConfigError("the plan is not JSON") from exc
    store = Store(config.db_path)
    try:
        result = adopt(store, plan, args.person, check=args.check, reserved=topics.reserved(config.reserved_topics))
    finally:
        store.close()
    stopped = bool(result["others"]) and not args.check
    out = sys.stderr if args.check else sys.stdout

    def say(line: str) -> None:
        print(line, file=out)

    made = len(result["created"])
    if args.check:
        say(f"person {args.person}: {made} sessions would get a conversation, {len(result['there'])} have one; nothing was written")
    elif stopped:
        say(f"person {args.person}: NOTHING WAS MADE ({made} sessions would have got a conversation, "
            f"{len(result['there'])} have one)")
    else:
        say(f"person {args.person}: {made} conversations made, {len(result['there'])} were there already")
    for name, conversation in result["created"]:
        if conversation is not None:
            say(f"  session {name}: conversation {conversation}")
    for name, conversation in result["there"]:
        say(f"  session {name}: conversation {conversation} was made for it already; left as it is")
    mark = "TAKEN" if args.check else "NOT ADOPTED"
    for name, conversation in result["own"]:
        which = conversation if isinstance(conversation, str) else f"conversation {conversation} of this person, which was not made for it"
        say(f"  session {name}: {mark}: its topic is {which}"
            + ("" if args.check or isinstance(conversation, str) else ": the session speaks into that conversation"))
    for name, conversation in result["others"]:
        say(f"  session {name}: {mark}: its topic is conversation {conversation} of another person"
            + ("" if args.check else ": THAT PERSON WOULD REACH THIS SESSION"))
    for name, why in result["refused"]:
        say(f"  session {name}: NOT ADOPTED: {why}")
    taken = [topic for topic, _none in result["taken"]]
    if args.check:
        json.dump({"format": TAKEN_FORMAT, "also_taken": taken}, sys.stdout, ensure_ascii=False)
        sys.stdout.write("\n")
        if result["own"] or result["others"]:
            say("TAKEN: plan again with `--also-taken` and what this wrote to standard output, and check again")
        elif not result["refused"]:
            say("OK: every session of this person in the plan would get a conversation of its own, or has one")
    elif stopped:
        say("DO NOT START THE BOT on the database this plan was applied to: a session's topic is another person's "
            "conversation, and that person would read and drive the session. Nothing was written here. Put the "
            "console Bot's database from before back, and plan again with `--also-taken`.")
    if stopped:
        return ANOTHER_PERSONS
    return 1 if result["own"] or result["others"] or result["refused"] else 0
