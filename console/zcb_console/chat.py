
from __future__ import annotations

import json
import re
import shlex
import threading
import time
import unicodedata
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import urlsplit

from . import actions, asks, cards, search, texts, topics
from .config import (
    BOARD_MACHINE, BOARD_STREAM_ID, BOARD_STREAM_NAME, BOT_USER_ID, FIRST_PERSON_ID, MAX_TOPIC_LENGTH, STREAM_ID, STREAM_NAME,
    Config,
)
from .errors import Refused
from .hub import Hub
from .store import Store
from .uploads import UploadStore, parse_url, referenced_path_ids, upload_view, url_for

MAX_UPLOADS_PER_MESSAGE = 20
MAX_CLIENT_ID = 100
MAX_TITLE = MAX_TOPIC_LENGTH
BUSY_SETTLE_SECONDS = 1.5
MAX_PINNED = 30
RECENT_FILES = 60
SEARCHES_PER_MINUTE = 60
SEARCH_SECONDS = 2.0
SEARCHES_AT_ONCE = 2
MAX_BOARD_CHARS = 10_000
BOARD_POSTS_PER_MINUTE = 30

_PROGRESS_HEAD = re.compile(r"\*\*.+ · (?:本轮进度|progress)\*\*")


WORKER_TOPIC = "\U0001f9f0 "
_WORKER_HEAD = re.compile(r"\*\*🧰 worker (?P<number>[0-9]{1,6}) · (?:来自「(?P<zh>.+)」|of “(?P<en>.+)”) · (?P<state>[^*]+)\*\*")
WORKER_HEAD_MOST = 200
_WORKER_STATES = {
    "还在运行": "running", "still running": "running",
    "已完成": "done", "done": "done",
    "失败": "failed", "failed": "failed",
    "被人停止": "stopped", "stopped by a person": "stopped",
    "停下了：账号额度已满": "full", "stopped: its account is full": "full",
}
WORKER_OVER = ("done", "stopped", "failed")
HOUR = 3600.0
DAY = 24 * HOUR
UNSENT_UPLOAD_DAYS = 7


def quiet_since(row: dict[str, Any]) -> float:
    return max(row["last_ts"], row["taken_out"] or 0.0)


def worker_card(content: str) -> dict[str, Any] | None:
    line = content.split("\n", 1)[0].strip()
    found = _WORKER_HEAD.fullmatch(line) if len(line) <= WORKER_HEAD_MOST else None
    if found is None:
        return None
    topic = found["zh"] if found["zh"] is not None else found["en"]
    return {"topic": topic, "number": int(found["number"]), "state": _WORKER_STATES.get(found["state"].strip(), "")}


_FIRST_BY_BOT = ("SELECT m.conversation_id AS id, m.content, c.machine_id FROM messages m "
                 "JOIN conversations c ON c.id = m.conversation_id "
                 "WHERE c.user_id = ? {one}AND m.sender_id = c.machine_id AND m.topic_key = c.topic_key "
                 "AND m.id = (SELECT MIN(id) FROM messages WHERE conversation_id = c.id)")

NOTICES_META = "notices_conversation"


def board_title(title: Any) -> str:
    title = clean_title(title)
    if title.split()[0].casefold() == "leave":
        raise Refused(400, "BAD_REQUEST", texts.BOARD_TITLE)
    return title


def is_board(conversation: dict[str, Any]) -> bool:
    return conversation["machine_id"] == BOARD_MACHINE


def is_progress_card(content: str) -> bool:
    return _PROGRESS_HEAD.fullmatch(content.split("\n", 1)[0].strip()) is not None


def clean_title(value: Any) -> str:
    title = " ".join(value.split()) if isinstance(value, str) else ""
    if not 1 <= len(title) <= MAX_TITLE or any(unicodedata.category(c) in actions.UNSAFE for c in title):
        raise Refused(400, "BAD_REQUEST", texts.BAD_TITLE.format(most=MAX_TITLE))
    if title.startswith(WORKER_TOPIC.strip()):
        raise Refused(400, "BAD_REQUEST", texts.WORKER_TITLE)
    return title


def _encodable(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _numbered(base: str, n: int, form: str) -> str:
    suffix = form.format(n=n)
    return base[: MAX_TITLE - len(suffix)].rstrip() + suffix


class Chat:
    def __init__(self, config: Config, store: Store, uploads: UploadStore, hub: Hub) -> None:
        self.config = config
        self.store = store
        self.uploads = uploads
        self.hub = hub
        self.lock = threading.RLock()
        self._sent: dict[int, deque] = {}
        self._searched: dict[int, deque] = {}
        self._board_posts: dict[int, deque] = {}
        self._searching: dict[int, threading.BoundedSemaphore] = {}
        self._busy: dict[int, bool] = {}
        self.clock: Callable[[], float] = time.time
        self.closed = False
        self.host = urlsplit(config.public_origin).hostname or "example.invalid"
        self._notices_id: int | None = int(store.meta(NOTICES_META) or 0) or None
        self.reserved = topics.reserved(config.reserved_topics)
        self.bot_connected: Callable[..., bool] = lambda machine=1: True

    def close(self) -> None:
        with self.lock:
            self.closed = True


    def conversation_view(self, row: dict[str, Any], busy: set[int] | None = None,
                          waiting: dict[int, int] | None = None,
                          workers: dict[int, dict[str, Any]] | None = None) -> dict[str, Any]:
        if busy is None:
            busy = self.store.busy_conversations(row["user_id"])
        if waiting is None:
            waiting = asks.open_counts(self.store, row["user_id"], row["id"])
        if workers is None:
            workers = self._workers(row["user_id"], row["id"])
        worker = workers.get(row["id"])
        if worker is not None and row["archived"] and self.config.worker_delete_days:
            worker = {**worker, "delete_ts": quiet_since(row) + self.config.worker_delete_days * DAY}
        return {"id": row["id"], "title": row["title"], "backend": row["backend"], "cwd": row["cwd"],
                "busy": row["id"] in busy, "unread": bool(row["unread"]), "last_ts": row["last_ts"],
                "archived": bool(row["archived"]), "asks_open": waiting.get(row["id"], 0),
                "pinned": row["pinned"] is not None, "pinned_ts": row["pinned"],
                "worker": worker,
                "machine": row["machine_id"],
                **({"board": True} if is_board(row) else {})}

    def conversation_views(self, person_id: int, *, archived: bool) -> list[dict[str, Any]]:
        busy = self.store.busy_conversations(person_id)
        waiting = asks.open_counts(self.store, person_id)
        workers = self._workers(person_id)
        return [self.conversation_view(row, busy, waiting, workers)
                for row in self.store.conversations_of(person_id, archived=archived)]

    def _workers(self, person_id: int, conversation_id: int | None = None) -> dict[int, dict[str, Any]]:
        if conversation_id is None:
            rows = self.store.all(_FIRST_BY_BOT.format(one=""), person_id)
        else:
            rows = self.store.all(_FIRST_BY_BOT.format(one="AND c.id = ? "), person_id, conversation_id)
        found = {}
        for row in rows:
            card = worker_card(row["content"])
            if card is None:
                continue
            asking = self.store.conversation_by_topic(card["topic"], row["machine_id"])
            found[row["id"]] = {"of": asking["id"] if asking is not None and asking["user_id"] == person_id else None,
                                "number": card["number"], "state": card["state"]}
        return found

    def _worker_conversation(self, topic: str, content: str, machine: int = 1) -> dict[str, Any] | None:
        card = worker_card(content)
        name = topic[len(WORKER_TOPIC):] if topic.startswith(WORKER_TOPIC) else ""
        if card is None or not name or name.startswith(WORKER_TOPIC.strip()) or topics.cut(topic) != topic \
                or topic.casefold() in self.reserved:
            return None
        asking = self.store.conversation_by_topic(card["topic"], machine)
        person = self.store.person(asking["user_id"]) if asking is not None and self._theirs(asking) else None
        if person is None or not topics.belongs(topic, person) \
                or self.store.one("SELECT 1 AS found FROM messages WHERE machine_id = ? AND topic_key = ? LIMIT 1",
                                  machine, topic.casefold()) is not None:
            return None
        return self._create(person, title=None, default=name, backend="claude", cwd=None, topic=topic, machine=machine)

    def retire_workers(self) -> tuple[list[int], list[int]]:
        now = self.clock()
        known: dict[int, dict[int, dict[str, Any]]] = {}

        def old_workers(archived: bool, before: float) -> list[int]:
            rows = self.store.all("SELECT id, user_id FROM conversations WHERE archived = ? AND last_ts < ? ORDER BY id",
                                  1 if archived else 0, before)
            found = []
            for row in rows:
                if row["user_id"] not in known:
                    known[row["user_id"]] = self._workers(row["user_id"])
                if row["id"] in known[row["user_id"]]:
                    found.append(row["id"])
            return found

        archived: list[int] = []
        deleted: list[int] = []
        try:
            if self.config.worker_archive_hours:
                for conversation_id in old_workers(False, now - self.config.worker_archive_hours * HOUR):
                    with self.lock:
                        row = self._retiring(conversation_id, now, delete=False)
                        person = self.store.person(row["user_id"]) if row is not None else None
                        if person is not None:
                            self.archive(person, conversation_id, True)
                            archived.append(conversation_id)
            if self.config.worker_delete_days:
                for conversation_id in old_workers(True, now - self.config.worker_delete_days * DAY):
                    with self.lock:
                        if self._retiring(conversation_id, now, delete=True) is not None:
                            self.store.delete_conversation(conversation_id)
                            self._busy.pop(conversation_id, None)
                            deleted.append(conversation_id)
        finally:
            if not self.closed:
                self.uploads.remove_gone()
        return archived, deleted

    def drop_unsent_uploads(self) -> int:
        with self.lock:
            dropped = 0 if self.closed else self.store.drop_unsent_uploads(self.clock() - UNSENT_UPLOAD_DAYS * DAY)
            if dropped:
                self.uploads.remove_gone()
        return dropped

    def _retiring(self, conversation_id: int, now: float, *, delete: bool) -> dict[str, Any] | None:
        row = None if self.closed else self.store.conversation(conversation_id)
        if row is None or row["id"] == self._notices_id:
            return None
        worker = self._workers(row["user_id"], row["id"]).get(row["id"])
        if worker is None:
            return None
        if delete:
            due = bool(row["archived"]) and quiet_since(row) < now - self.config.worker_delete_days * DAY \
                and (self._removed(row["machine_id"]) or self.store.one(
                    "SELECT 1 AS found FROM messages WHERE away = 1 AND conversation_id = ? LIMIT 1", row["id"]) is None)
        else:
            due = not row["archived"] and worker["state"] in WORKER_OVER \
                and quiet_since(row) < now - self.config.worker_archive_hours * HOUR
        return row if due else None

    def _uploads_of(self, content: str, owner_id: int) -> list[dict[str, Any]]:
        if "user_uploads" not in content:
            return []
        rows = (self.store.upload_by_path(path_id) for path_id in referenced_path_ids(content))
        return [upload_view(row) for row in rows if row is not None and self.store.may_read_upload(owner_id, row)]

    def message_view(self, row: dict[str, Any], owner_id: int) -> dict[str, Any]:
        return {
            "id": row["id"],
            "conversation": row["conversation_id"],
            "from": "me" if row["sender_id"] == owner_id else "bot",
            "kind": row["kind"],
            "content": self._shown(row),
            "ts": row["ts"],
            "edited": row["edited"],
            "client_id": row["client_id"],
            "action": row["action"],
            "reactions": self.store.reaction_names(row["id"]),
            "uploads": self._uploads_of(row["content"], owner_id),
            **self._files_field(row, owner_id),
            **({"bot_away": True} if row["away"] and not self.bot_connected(row["machine_id"])
               and not self._removed(row["machine_id"]) else {}),
            **asks.card_field(self.store, row),
            **cards.tell_field(row),
        }

    def _files_field(self, row: dict[str, Any], owner_id: int) -> dict[str, Any]:
        if row["files"] is None:
            return {}
        person = self.store.person(owner_id)
        return {"files": json.loads(row["files"])} if person is not None and person["owner"] else {}

    def recent_files(self, conversation_id: int) -> list[str]:
        paths: dict[str, None] = {}
        for row in self.store.all("SELECT files FROM messages WHERE conversation_id = ? AND files IS NOT NULL "
                                  "ORDER BY id DESC LIMIT ?", conversation_id, RECENT_FILES):
            paths.update(dict.fromkeys(entry["path"] for entry in json.loads(row["files"]) if "path" in entry))
        return list(paths)[:RECENT_FILES]

    def _removed(self, machine_id: int) -> bool:
        machine = self.store.machine(machine_id)
        return machine is not None and machine["removed"] is not None

    def _shown(self, row: dict[str, Any]) -> str:
        if row["kind"] == "board":
            return texts.NOTICE_OF_MACHINE.format(name=self._machine_name(row["sender_id"])) + row["content"]
        if row["conversation_id"] is not None and row["conversation_id"] == self._notices_id \
                and row["sender_id"] < FIRST_PERSON_ID:
            machine = self.store.machine(row["machine_id"]) if row["machine_id"] != BOT_USER_ID else None
            mark = texts.NOTICE_OF_MACHINE.format(name=machine["name"]) if machine is not None else ""
            return f"{mark}**{row['topic']}**\n\n{row['content']}"
        return row["content"]

    def _machine_name(self, machine_id: int) -> str:
        machine = self.store.machine(machine_id)
        return machine["name"] if machine is not None else self.config.bot_name

    def _email(self, user_id: int) -> str:
        if user_id == BOT_USER_ID:
            return self.config.bot_email
        if user_id < FIRST_PERSON_ID:
            machine = self.store.machine(user_id)
            return machine["email"] if machine else f"bot{user_id}@{self.host}"
        return f"user{user_id}@{self.host}"

    def _name(self, user_id: int) -> str:
        if user_id < FIRST_PERSON_ID:
            return self.config.bot_name
        row = self.store.person(user_id)
        return row["name"] if row else f"user{user_id}"

    def server_message(self, row: dict[str, Any], board: dict[str, Any] | None = None) -> dict[str, Any]:
        message = {
            "id": row["id"],
            "type": "stream",
            "stream_id": STREAM_ID,
            "display_recipient": STREAM_NAME,
            "recipient_id": STREAM_ID,
            "subject": row["topic"],
            "topic_links": [],
            "sender_id": row["sender_id"],
            "sender_full_name": self._name(row["sender_id"]),
            "sender_email": self._email(row["sender_id"]),
            "sender_realm_str": STREAM_NAME,
            "avatar_url": None,
            "client": "console",
            "content": row["content"],
            "content_type": "text/x-markdown",
            "timestamp": int(row["ts"]),
            "is_me_message": False,
            "submessages": [],
            "flags": ["read"],
            "reactions": [
                {"emoji_name": r["emoji_name"], "emoji_code": "", "reaction_type": "unicode_emoji",
                 "user_id": r["user_id"]}
                for r in self.store.reactions(row["id"])
            ],
        }
        if row["edited"] is not None:
            message["last_edit_timestamp"] = int(row["edited"])
        if board is not None:
            message.update(stream_id=BOARD_STREAM_ID, display_recipient=BOARD_STREAM_NAME, recipient_id=BOARD_STREAM_ID,
                           subject=board["title"], sender_full_name=self._machine_name(row["sender_id"]))
        return message


    def _publish_conversation(self, conversation_id: int) -> None:
        row = self.store.conversation(conversation_id)
        if row is not None:
            self.hub.publish_phone(row["user_id"], "conversation", self.conversation_view(row))

    def _publish_busy(self, conversation: dict[str, Any]) -> None:
        now = conversation["id"] in self.store.busy_conversations(conversation["user_id"])
        told = self._busy.get(conversation["id"])
        if told and not now:
            timer = threading.Timer(BUSY_SETTLE_SECONDS, self._settle_busy, args=(conversation["id"],))
            timer.daemon = True
            timer.start()
        elif told != now:
            self._busy[conversation["id"]] = now
            self._publish_conversation(conversation["id"])

    def _settle_busy(self, conversation_id: int) -> None:
        try:
            with self.lock:
                if self.closed:
                    return
                row = self.store.conversation(conversation_id)
                if row is None:
                    return
                now = conversation_id in self.store.busy_conversations(row["user_id"])
                if self._busy.get(conversation_id) != now:
                    self._busy[conversation_id] = now
                    self._publish_conversation(conversation_id)
        except Exception:
            pass


    def _link_uploads(self, db: Any, conversation: dict[str, Any] | None, sender_id: int, content: str) -> bool:
        ids = referenced_path_ids(content)
        if not ids:
            return False
        if conversation is None:
            return True
        owner = conversation["user_id"]
        for path_id in ids:
            row = db.execute("SELECT * FROM uploads WHERE path_id = ?", (path_id,)).fetchone()
            if row is None:
                continue
            row = dict(row)
            if sender_id < FIRST_PERSON_ID and row["owner_id"] == sender_id:
                allowed = db.execute(
                    "SELECT 1 FROM upload_links l JOIN conversations c ON c.id = l.conversation_id "
                    "WHERE l.upload_id = ? AND c.user_id != ? LIMIT 1", (row["id"], owner)).fetchone() is None
            else:
                allowed = self.store.may_read_upload(owner, row)
                if sender_id < FIRST_PERSON_ID:
                    allowed = allowed and self.store.machine_may_read_upload(sender_id, row)
            if allowed:
                db.execute("INSERT OR IGNORE INTO upload_links(upload_id, conversation_id) VALUES (?, ?)",
                           (row["id"], conversation["id"]))
        return True

    def _store(self, *, topic: str, conversation: dict[str, Any] | None, sender_id: int, content: str,
               kind: str = "", action: str | None = None, client_id: str | None = None,
               machine: int | None = None, files: list[dict[str, str]] | None = None) -> dict[str, Any]:
        if machine is None:
            machine = conversation["machine_id"] if conversation is not None else BOT_USER_ID
        away = self._waits(sender_id, machine)
        with self.store.tx() as db:
            message_id, unread = self._insert(db, topic=topic, conversation=conversation, sender_id=sender_id, content=content,
                                              kind=kind, action=action, client_id=client_id, machine=machine, files=files, away=away)
        return self._announce(message_id, conversation, machine, unread)

    def _waits(self, sender_id: int, machine: int) -> bool:
        return sender_id >= FIRST_PERSON_ID and not self.bot_connected(machine)

    def _insert(self, db: Any, *, topic: str, conversation: dict[str, Any] | None, sender_id: int, content: str, kind: str,
                machine: int, away: bool, action: str | None = None, client_id: str | None = None,
                files: list[dict[str, str]] | None = None, link: bool = True) -> tuple[int, bool]:
        unread = False
        now = self.clock()
        cursor = db.execute(
            "INSERT INTO messages(conversation_id, topic, topic_key, sender_id, content, ts, kind, action, "
            "client_id, away, machine_id, files) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (conversation["id"] if conversation else None, topic, topic.casefold(), sender_id, content, now,
             kind, action, client_id, 1 if away else 0, machine, json.dumps(files, ensure_ascii=False) if files else None))
        message_id = int(cursor.lastrowid)
        if link and self._link_uploads(db, conversation, sender_id, content):
            db.execute("UPDATE messages SET has_attachment = 1 WHERE id = ?", (message_id,))
        if conversation is not None:
            db.execute("UPDATE conversations SET last_ts = ? WHERE id = ?", (now, conversation["id"]))
            if sender_id < FIRST_PERSON_ID and kind != "progress":
                unread = db.execute("UPDATE conversations SET unread = 1 WHERE id = ? AND unread = 0",
                                    (conversation["id"],)).rowcount > 0
        return message_id, unread

    def _announce(self, message_id: int, conversation: dict[str, Any] | None, machine: int, unread: bool) -> dict[str, Any]:
        row = self.store.message(message_id)
        assert row is not None
        self.hub.publish_bot({"type": "message", "message": self.server_message(row), "flags": []}, machine)
        if conversation is not None:
            owner = conversation["user_id"]
            self.hub.publish_phone(owner, "message", self.message_view(row, owner))
            if unread or asks.changes_count(self.store, conversation, row):
                self._publish_conversation(conversation["id"])
        return row

    def _publish_update(self, row: dict[str, Any], conversation: dict[str, Any]) -> None:
        self.hub.publish_phone(conversation["user_id"], "update", {
            "id": row["id"], "conversation": conversation["id"], "content": self._shown(row),
            "edited": row["edited"], "kind": row["kind"],
            **asks.card_field(self.store, row),
            **cards.tell_field(row),
            "uploads": self._uploads_of(row["content"], conversation["user_id"])})

    def _say(self, conversation: dict[str, Any], line: str, action: str) -> int:
        row = self._store(topic=conversation["topic"], conversation=conversation, sender_id=conversation["user_id"],
                          content=line, kind="action", action=action)
        return int(row["id"])


    def _rate_check(self, person_id: int) -> None:
        self._rate(self._sent, person_id, self.config.messages_per_minute)

    @staticmethod
    def _rate(counted: dict[int, deque], person_id: int, most: int, refusal: str | None = None) -> None:
        now = time.monotonic()
        sent = counted.setdefault(person_id, deque())
        while sent and now - sent[0] > 60:
            sent.popleft()
        if len(sent) >= most:
            raise Refused(429, "TOO_MANY", refusal or texts.TOO_MANY)
        sent.append(now)

    def mine(self, person: dict[str, Any], conversation_id: Any) -> dict[str, Any]:
        if isinstance(conversation_id, bool) or not isinstance(conversation_id, int) or not 0 < conversation_id < 10**15:
            raise Refused(400, "BAD_REQUEST", texts.BAD_FIELD.format(name="conversation"))
        row = self.store.conversation_of(person["id"], conversation_id)
        if row is None:
            raise Refused(404, "NOT_FOUND", texts.NO_CONVERSATION)
        return row

    @staticmethod
    def _title_taken(db: Any, person_id: int, title: str, *, but: int = 0) -> bool:
        return db.execute("SELECT 1 FROM conversations WHERE user_id = ? AND archived = 0 AND title_key = ? AND id != ?",
                          (person_id, title.casefold(), but)).fetchone() is not None

    def _free_topic(self, db: Any, person: dict[str, Any], title: str, machine: int = 1) -> str:
        base = topics.for_person(person, title)
        if base.startswith(WORKER_TOPIC.strip()):
            raise Refused(400, "BAD_REQUEST", texts.WORKER_TITLE)
        for n in range(1, 10000):
            topic = base[:MAX_TITLE].rstrip() if n == 1 else _numbered(base, n, " ({n})")
            key = topic.casefold()
            if key not in self.reserved and db.execute(
                    "SELECT 1 FROM conversations WHERE machine_id = ? AND topic_key = ? UNION ALL "
                    "SELECT 1 FROM messages WHERE machine_id = ? AND topic_key = ? LIMIT 1",
                    (machine, key, machine, key)).fetchone() is None:
                return topic
        raise RuntimeError("no free topic")

    def _create(self, person: dict[str, Any], *, title: str | None, default: str, backend: str | None,
                cwd: str | None, line: str | None = None,
                check: Callable[[str], None] | None = None, topic: str | None = None,
                machine: int = 1) -> dict[str, Any]:
        now = time.time()
        with self.store.tx() as db:
            if title is None:
                base = " ".join(default.split())[:MAX_TITLE].rstrip() or backend or "?"
                title = next(candidate for candidate in (base if n == 1 else _numbered(base, n, " {n}")
                                                         for n in range(1, 10000))
                             if not self._title_taken(db, person["id"], candidate))
            elif self._title_taken(db, person["id"], title):
                raise Refused(400, "BAD_REQUEST", texts.TITLE_TAKEN)
            if topic is None:
                topic = self._free_topic(db, person, title, machine)
                if check is not None:
                    check(topic)
            cursor = db.execute(
                "INSERT INTO conversations(user_id, title, title_key, topic, topic_key, backend, cwd, created, last_ts, "
                "line, machine_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (person["id"], title, title.casefold(), topic, topic.casefold(), backend, cwd, now, now, line, machine))
            conversation_id = int(cursor.lastrowid)
        self._publish_conversation(conversation_id)
        conversation = self.store.conversation(conversation_id)
        assert conversation is not None
        return conversation

    def board_new(self, person: dict[str, Any], title: Any) -> dict[str, Any]:
        title = board_title(title)
        with self.lock:
            self._rate_check(person["id"])
            self._board_free(title)
            return self._create(person, title=title, default="", backend=None, cwd=None, machine=BOARD_MACHINE)

    def _board_free(self, title: str, *, but: int = 0) -> None:
        if any(board["id"] != but for board in self.store.boards(title)):
            raise Refused(400, "BAD_REQUEST", texts.TITLE_TAKEN)

    def board_send(self, title: str, content: str, machine: int) -> int:
        with self.lock:
            board = next(iter(self.store.boards(title)), None)
            if board is None:
                raise Refused(400, "BOARD_DOES_NOT_EXIST", "No such board")
            self._rate(self._board_posts, machine, BOARD_POSTS_PER_MINUTE, "Too many posts to the boards; wait a minute")
            row = self._store(topic=board["topic"], conversation=board, sender_id=machine, content=content, kind="board",
                              machine=BOARD_MACHINE)
            return int(row["id"])

    def machine_of(self, person: dict[str, Any], machine_id: Any, *, root: bool = True) -> dict[str, Any]:
        if machine_id is None:
            machine_id = BOT_USER_ID
        if isinstance(machine_id, bool) or not isinstance(machine_id, int) or not 0 < machine_id < 10**15:
            raise Refused(400, "BAD_REQUEST", texts.BAD_FIELD.format(name="machine"))
        machine = self.store.machine(machine_id) if machine_id != BOT_USER_ID or self.config.local_bot else None
        if machine is None or (root and not self.store.roots(person["id"], machine_id)):
            raise Refused(404, "NOT_FOUND", texts.NO_MACHINE)
        if machine["removed"] is not None:
            raise Refused(409, "MACHINE_REMOVED", texts.MACHINE_REMOVED)
        return machine

    def live(self, conversation: dict[str, Any]) -> dict[str, Any]:
        machine = self.store.machine(conversation["machine_id"])
        if machine is not None and machine["removed"] is not None:
            raise Refused(409, "MACHINE_REMOVED", texts.MACHINE_REMOVED)
        return conversation

    def _paths(self, conversation: dict[str, Any]) -> str:
        machine = self.store.machine(conversation["machine_id"])
        return machine["paths"] if machine is not None else "posix"

    def roots_for(self, person: dict[str, Any], conversation: dict[str, Any]) -> list[str]:
        return self.store.roots(person["id"], conversation["machine_id"])

    def new(self, person: dict[str, Any], backend: Any, cwd: Any, title: Any, model: Any,
            effort: Any = None, machine: Any = None) -> dict[str, Any]:
        backend = actions.backend_of(backend)
        where = self.machine_of(person, machine)
        directory, line = actions.new_line(backend, cwd, self.store.roots(person["id"], where["id"]), where["paths"])
        model_line = actions.model_line(model) if model not in (None, "") else None
        effort_line = actions.effort_line(effort) if effort not in (None, "") else None
        if title is not None:
            title = clean_title(title)
        with self.lock:
            self._rate_check(person["id"])
            conversation = self._create(person, title=title, default=actions.base_name(directory, where["paths"]),
                                        backend=backend, cwd=directory, line=line, machine=where["id"])
            self._say(conversation, line, "new")
            if model_line is not None:
                self._say(conversation, model_line, "model")
            if effort_line is not None:
                self._say(conversation, effort_line, "effort")
            return conversation

    def attach(self, person: dict[str, Any], backend: Any, session_id: Any, title: Any,
               machine: Any = None) -> dict[str, Any]:
        backend = actions.backend_of(backend)
        where = self.machine_of(person, machine)
        line = actions.attach_line(backend, session_id)
        if title is not None:
            title = clean_title(title)
        with self.lock:
            self._rate_check(person["id"])
            conversation = self._create(person, title=title, default=f"{backend} {session_id[:8].lower()}",
                                        backend=backend, cwd=None, line=line, machine=where["id"])
            self._say(conversation, line, "attach")
            return conversation

    def fork_source(self, person: dict[str, Any], conversation_id: Any, title: Any,
                    back: Any) -> tuple[dict[str, Any], str | None, int]:
        with self.lock:
            source = self.mine(person, conversation_id)
            self._writable(source)
            self.live(source)
            if title is not None:
                title = clean_title(title)
                actions.fork_topic(title)
            back = actions.fork_back(back)
            if source["backend"] not in ("claude", "codex"):
                raise Refused(409, "NO_FORK", texts.NO_FORK)
            if source["cwd"] is not None and not actions.inside(source["cwd"], self.roots_for(person, source),
                                                                self._paths(source)):
                raise Refused(403, "FORBIDDEN", texts.CWD_OUTSIDE)
            if title is not None:
                with self.store.tx() as db:
                    if self._title_taken(db, person["id"], title):
                        raise Refused(400, "BAD_REQUEST", texts.TITLE_TAKEN)
            return source, title, back

    def fork(self, person: dict[str, Any], conversation_id: Any, title: Any, back: Any) -> dict[str, Any]:
        with self.lock:
            source, title, back = self.fork_source(person, conversation_id, title, back)
            self._rate_check(person["id"])
            branch = self._create(person, title=title, default=texts.FORK_TITLE.format(title=source["title"]),
                                  backend=source["backend"], cwd=source["cwd"], check=actions.fork_topic,
                                  machine=source["machine_id"])
            self._say(source, actions.fork_line(branch["topic"], back), "fork")
            return branch

    def creation_line(self, person: dict[str, Any], conversation_id: Any) -> tuple[dict[str, Any], str]:
        with self.lock:
            conversation = self.mine(person, conversation_id)
            self._writable(conversation)
            self.live(conversation)
            if not conversation["line"]:
                raise Refused(409, "NO_LINE", texts.NO_LINE)
            directory = actions.directory_of(conversation["line"])
            if directory is not None and not actions.inside(directory, self.roots_for(person, conversation),
                                                            self._paths(conversation)):
                raise Refused(403, "FORBIDDEN", texts.CWD_OUTSIDE)
            return conversation, conversation["line"]

    def retry(self, person: dict[str, Any], conversation_id: Any) -> int:
        with self.lock:
            conversation, line = self.creation_line(person, conversation_id)
            self._rate_check(person["id"])
            return self._say(conversation, line, "attach" if actions.attaches(line) else "new")

    def rename(self, person: dict[str, Any], conversation_id: Any, title: Any) -> dict[str, Any]:
        title = clean_title(title)
        with self.lock:
            conversation = self.mine(person, conversation_id)
            board = is_board(conversation)
            if board:
                board_title(title)
            else:
                self._writable(conversation)
            if title == conversation["title"]:
                return conversation
            self._rate_check(person["id"])
            if board and not conversation["archived"]:
                self._board_free(title, but=conversation["id"])
            with self.store.tx() as db:
                if not conversation["archived"] and self._title_taken(db, person["id"], title, but=conversation["id"]):
                    raise Refused(400, "BAD_REQUEST", texts.TITLE_TAKEN)
                db.execute("UPDATE conversations SET title = ?, title_key = ? WHERE id = ?",
                           (title, title.casefold(), conversation["id"]))
            self._publish_conversation(conversation["id"])
            machine = self.store.machine(conversation["machine_id"])
            if not board and (machine is None or machine["removed"] is None):
                self._say(conversation, actions.rename_line(title), "rename")
            return self.store.conversation(conversation["id"])

    def archive(self, person: dict[str, Any], conversation_id: Any, archived: Any) -> dict[str, Any]:
        if not isinstance(archived, bool):
            raise Refused(400, "BAD_REQUEST", texts.BAD_FIELD.format(name="archived"))
        with self.lock:
            conversation = self.mine(person, conversation_id)
            if bool(conversation["archived"]) == archived:
                return conversation
            with self.store.tx() as db:
                if not archived and self._title_taken(db, person["id"], conversation["title"], but=conversation["id"]):
                    raise Refused(400, "BAD_REQUEST", texts.TITLE_TAKEN_OUT)
                if not archived and is_board(conversation):
                    self._board_free(conversation["title"])
                db.execute("UPDATE conversations SET archived = ?, pinned = CASE WHEN ? THEN NULL ELSE pinned END, "
                           "taken_out = CASE WHEN ? THEN taken_out ELSE ? END WHERE id = ?",
                           (1 if archived else 0, 1 if archived else 0, 1 if archived else 0, self.clock(),
                            conversation["id"]))
            self._publish_conversation(conversation["id"])
            return self.store.conversation(conversation["id"])

    def pin(self, person: dict[str, Any], conversation_id: Any, pinned: Any) -> dict[str, Any]:
        if not isinstance(pinned, bool):
            raise Refused(400, "BAD_REQUEST", texts.BAD_FIELD.format(name="pinned"))
        with self.lock:
            conversation = self.mine(person, conversation_id)
            if (conversation["pinned"] is not None) == pinned:
                return conversation
            with self.store.tx() as db:
                if pinned:
                    if conversation["archived"]:
                        raise Refused(409, "ARCHIVED", texts.PIN_ARCHIVED)
                    if db.execute("SELECT COUNT(*) FROM conversations WHERE user_id = ? AND pinned IS NOT NULL",
                                  (person["id"],)).fetchone()[0] >= MAX_PINNED:
                        raise Refused(409, "PIN_LIMIT", texts.PIN_LIMIT.format(most=MAX_PINNED))
                db.execute("UPDATE conversations SET pinned = ? WHERE id = ?",
                           (time.time() if pinned else None, conversation["id"]))
            self._publish_conversation(conversation["id"])
            return self.store.conversation(conversation["id"])

    def read(self, person: dict[str, Any], conversation_id: Any) -> None:
        with self.lock:
            conversation = self.mine(person, conversation_id)
            with self.store.tx() as db:
                changed = db.execute("UPDATE conversations SET unread = 0 WHERE id = ? AND unread = 1",
                                     (conversation["id"],)).rowcount
            if changed:
                self._publish_conversation(conversation["id"])

    @contextmanager
    def _searches(self, person: dict[str, Any], conversation_id: int | None) -> Iterator[None]:
        with self.lock:
            if conversation_id is not None:
                self.mine(person, conversation_id)
            self._rate(self._searched, person["id"], SEARCHES_PER_MINUTE)
            turn = self._searching.setdefault(person["id"], threading.BoundedSemaphore(SEARCHES_AT_ONCE))
        if not turn.acquire(timeout=SEARCH_SECONDS):
            raise Refused(429, "TOO_MANY", texts.TOO_MANY)
        try:
            yield
        finally:
            turn.release()

    def search(self, person: dict[str, Any], text: Any, conversation_id: int | None, before: int | None, *,
               archived: bool = False, kind: str = "messages") -> dict[str, Any]:
        if kind not in ("messages", "files"):
            raise Refused(400, "BAD_REQUEST", texts.BAD_FIELD.format(name="kind"))
        needle = text.strip() if isinstance(text, str) else ""
        if not (0 if kind == "files" else 1) <= len(needle) <= search.MAX_NEEDLE or not _encodable(needle) \
                or any(unicodedata.category(char) in ("Cc", "Cs") for char in needle):
            raise Refused(400, "BAD_REQUEST", texts.BAD_SEARCH.format(most=search.MAX_NEEDLE))
        words = search.split_words(needle)
        if len(words) > search.MAX_WORDS:
            raise Refused(400, "BAD_REQUEST", texts.TOO_MANY_WORDS.format(most=search.MAX_WORDS))
        find = self.store.search_files if kind == "files" else self.store.search
        with self._searches(person, conversation_id):
            rows, cut = find(person["id"], words, conversation_id=conversation_id, before=before,
                             limit=search.PAGE + 1, seconds=SEARCH_SECONDS, archived=archived)
        hits = []
        for row in rows[:search.PAGE]:
            hit = {"conversation": row["conversation_id"], "title": row["title"]}
            if kind == "files":
                hit.update({"upload": upload_view(row), "ts": row["created"],
                            "from": "me" if row["owner_id"] == person["id"] else "bot"})
            else:
                hit.update({"message": row["id"], "ts": row["ts"],
                            "from": "me" if row["sender_id"] == person["id"] else "bot",
                            **search.piece(row["content"], words)})
            hits.append(hit)
        return {"hits": hits, "has_more": len(rows) > search.PAGE, "cut": cut}

    def file_message(self, person: dict[str, Any], conversation_id: int, upload_id: int) -> int | None:
        with self._searches(person, conversation_id):
            upload = self.store.linked_upload(upload_id, conversation_id)
            if upload is None:
                raise Refused(404, "NOT_FOUND", texts.NO_FILE)
            return self.store.message_linking(conversation_id, upload, SEARCH_SECONDS)

    def _own_upload(self, person_id: int, item: Any) -> dict[str, Any] | None:
        if isinstance(item, int):
            row = self.store.upload(item) if 0 < item < 10**15 else None
        else:
            parsed = parse_url(item)
            row = self.uploads.lookup(url_for(*parsed)) if parsed else None
        return row if row is not None and row["owner_id"] == person_id else None

    def send(self, person: dict[str, Any], conversation_id: Any, content: Any, client_id: Any, uploads: Any, *,
             fresh: bool, owner: bool) -> int:
        if content is None:
            content = ""
        if not isinstance(content, str) or not _encodable(content):
            raise Refused(400, "BAD_REQUEST", texts.BAD_CONTENT)
        if client_id is not None and (not isinstance(client_id, str) or not 0 < len(client_id) <= MAX_CLIENT_ID
                                      or not _encodable(client_id)):
            raise Refused(400, "BAD_REQUEST", texts.BAD_CLIENT_ID)
        if uploads is None:
            uploads = []
        if not isinstance(uploads, list) or not all(type(item) in (int, str) for item in uploads):
            raise Refused(400, "BAD_REQUEST", texts.BAD_UPLOADS)
        if len(uploads) > MAX_UPLOADS_PER_MESSAGE:
            raise Refused(400, "BAD_REQUEST", texts.TOO_MANY_UPLOADS.format(most=MAX_UPLOADS_PER_MESSAGE))
        with self.lock:
            conversation = self.mine(person, conversation_id)
            self._writable(conversation)
            self.live(conversation)
            if client_id is not None:
                existing = self.store.message_by_client_id(person["id"], client_id)
                if existing is not None:
                    return int(existing["id"])
            if not content.strip() and not uploads:
                raise Refused(400, "BAD_REQUEST", texts.EMPTY)
            if len(content) > self.config.max_message_chars:
                raise Refused(413, "TOO_LARGE", texts.TOO_LONG.format(most=self.config.max_message_chars))
            attached = []
            for item in dict.fromkeys(uploads):
                row = self._own_upload(person["id"], item)
                if row is None:
                    raise Refused(404, "NOT_FOUND", texts.NO_UPLOAD_TO_SEND)
                attached.append(row)
            for path_id in referenced_path_ids(content):
                row = self.store.upload_by_path(path_id)
                if row is not None and not self.store.may_read_upload(person["id"], row):
                    raise Refused(404, "NOT_FOUND", texts.UPLOAD_NOT_YOURS)
            lines = [content.rstrip()] if content.strip() else []
            lines += [f"[{row['name']}]({url_for(row['path_id'], row['name'])})" for row in attached]
            if actions.typed_fork_names("\n".join(lines)):
                raise Refused(400, "BAD_REQUEST", texts.FORK_IN_MENU)
            owners, needs_fresh = actions.typed_needs(content)
            if owners and not owner:
                raise Refused(403, "FORBIDDEN", texts.OWNER_ONLY)
            if needs_fresh and not fresh:
                raise Refused(403, "REVERIFY", texts.REVERIFY)
            self._rate_check(person["id"])
            row = self._store(topic=conversation["topic"], conversation=conversation, sender_id=person["id"],
                              content="\n".join(lines), client_id=client_id)
            return int(row["id"])

    def action(self, person: dict[str, Any], conversation_id: Any, name: Any, args: Any, *, fresh: bool,
               owner: bool) -> int:
        with self.lock:
            conversation = self.mine(person, conversation_id)
            self._writable(conversation)
            self.live(conversation)
            action, line = actions.action_line(name, args)
            if action.owner and not owner:
                raise Refused(403, "FORBIDDEN", texts.OWNER_ONLY)
            if action.fresh and not fresh:
                raise Refused(403, "REVERIFY", texts.REVERIFY)
            pressed = actions.TELL_PRESSED.search(line) if name == "tell" else None
            if pressed is not None:
                card = self.store.message(int(pressed.group(1)))
                if card is None or card["conversation_id"] != conversation["id"] or card["kind"] != "tell":
                    raise Refused(400, "BAD_REQUEST", texts.BAD_ARGS)
                verb, number = line.split()[2:4]
                proposal = cards.parse_tell(card["content"])
                if verb.lower() == "ok" and proposal is not None and "machine" in proposal:
                    if proposal["number"] != int(number):
                        raise Refused(400, "BAD_REQUEST", texts.BAD_ARGS)
                    return self._tell_across(person, conversation, card, proposal)
            self._rate_check(person["id"])
            return self._say(conversation, line, name)


    def _tell_targets(self, person: dict[str, Any], machine: int) -> list[dict[str, Any]]:
        names = {row["id"]: row["name"] for row in self.store.machines() if row["removed"] is None and row["id"] != machine}
        workers = self._workers(person["id"])
        return [{**row, "machine_name": names[row["machine_id"]]} for row in self.store.conversations_of(person["id"])
                if row["machine_id"] in names and row["backend"] is not None and row["id"] != self._notices_id
                and row["id"] not in workers and not row["topic"].startswith(WORKER_TOPIC) and topics.belongs(row["topic"], person)]

    def _of_worker(self, conversation: dict[str, Any]) -> bool:
        return conversation["topic"].startswith(WORKER_TOPIC) or bool(self._workers(conversation["user_id"], conversation["id"]))

    def tell_targets(self, topic: str, machine: int, name: str | None = None) -> list[dict[str, str]]:
        with self.lock:
            asking = self.store.conversation_by_topic(topic, machine)
            person = self.store.person(asking["user_id"]) if asking is not None and self._theirs(asking) else None
            if person is None or not person["owner"] or asking["id"] == self._notices_id or self._of_worker(asking):
                return []
            return [{"title": row["title"], "machine": row["machine_name"], "backend": row["backend"]}
                    for row in self._tell_targets(person, machine)
                    if name is None or cards.name_key(row["title"]) == cards.name_key(name)]

    def _tell_across(self, person: dict[str, Any], conversation: dict[str, Any], card: dict[str, Any],
                     proposal: dict[str, Any]) -> int:
        if card["delivered"] is not None:
            raise Refused(409, "TELL_SENT", texts.TELL_SENT)
        if proposal["state"] != "waiting":
            raise Refused(409, "TELL_CLOSED", texts.TELL_CLOSED)
        if card["edited"] is not None:
            raise Refused(409, "TELL_EDITED", texts.TELL_EDITED)
        if self.clock() - card["ts"] >= cards.TELL_SECONDS:
            raise Refused(409, "TELL_EXPIRED", texts.TELL_EXPIRED)
        if self._of_worker(conversation):
            raise Refused(409, "TELL_WORKER", texts.TELL_WORKER)
        if not cards.all_seen(conversation["title"]):
            raise Refused(409, "TELL_TITLE", texts.TELL_TITLE)
        found = [row for row in self._tell_targets(person, conversation["machine_id"])
                 if (cards.name_key(row["title"]), cards.name_key(row["machine_name"])) == (proposal["to"], proposal["machine"])]
        if len(found) != 1:
            raise Refused(409, "TELL_NO_TARGET", texts.TELL_NO_TARGET.format(machine=proposal["machine"], to=proposal["to"]))
        target = found[0]
        self._rate_check(person["id"])
        name = cards.name_key(conversation["title"])
        content = texts.TELL_PASSED_ON.format(machine=cards.name_key(self._machine_name(conversation["machine_id"])), name=name,
                                              quoted=shlex.quote(name)) + "\n\n" + proposal["text"]
        line = actions.tell_sent_line(proposal["number"], card["id"])
        there, here = ({"topic": row["topic"], "conversation": row, "sender_id": person["id"], "machine": row["machine_id"],
                        "away": self._waits(person["id"], row["machine_id"])} for row in (target, conversation))
        with self.store.tx() as db:
            message_id, _ = self._insert(db, **there, content=content, kind="", link=False)
            db.execute("UPDATE messages SET delivered = ? WHERE id = ?", (message_id, card["id"]))
            line_id, _ = self._insert(db, **here, content=line, kind="action", action="tell")
        self._announce(message_id, target, target["machine_id"], False)
        self._announce(line_id, conversation, conversation["machine_id"], False)
        delivered = self.store.message(card["id"])
        assert delivered is not None
        self._publish_update(delivered, conversation)
        return line_id


    def bot_is_back(self, machine: int = 1) -> None:
        try:
            with self.lock:
                if not self.closed:
                    with self.store.tx() as db:
                        db.execute("UPDATE messages SET away = 0 WHERE away = 1 AND machine_id = ?", (machine,))
        except Exception:
            pass

    def _notices(self) -> dict[str, Any] | None:
        conversation = self.store.conversation(self._notices_id) if self._notices_id else None
        if conversation is not None:
            holder = self.store.person(conversation["user_id"])
            if holder is None or not holder["owner"]:
                conversation = None
        if conversation is None:
            owner = self.store.first_owner()
            if owner is None:
                return None
            conversation = self._create(owner, title=None, default=texts.NOTICES_TITLE, backend=None, cwd=None)
            self.store.set_meta(NOTICES_META, str(conversation["id"]))
            self._notices_id = conversation["id"]
        elif conversation["archived"]:
            with self.store.tx() as db:
                title = conversation["title"]
                if self._title_taken(db, conversation["user_id"], title, but=conversation["id"]):
                    title = next(candidate for candidate in (_numbered(title, n, " {n}") for n in range(2, 10000))
                                 if not self._title_taken(db, conversation["user_id"], candidate))
                db.execute("UPDATE conversations SET archived = 0, title = ?, title_key = ? WHERE id = ?",
                           (title, title.casefold(), conversation["id"]))
            self._publish_conversation(conversation["id"])
            conversation = self.store.conversation(conversation["id"])
        return conversation

    def _writable(self, conversation: dict[str, Any]) -> None:
        if conversation["id"] == self._notices_id:
            raise Refused(409, "NOTICES", texts.NOTICES)
        self.theirs(conversation)

    def _theirs(self, conversation: dict[str, Any]) -> bool:
        person = self.store.person(conversation["user_id"])
        return person is not None and topics.belongs(conversation["topic"], person)

    def theirs(self, conversation: dict[str, Any]) -> dict[str, Any]:
        if is_board(conversation):
            raise Refused(409, "BOARD", texts.BOARD)
        if not self._theirs(conversation):
            raise Refused(409, "OLD_TOPIC", texts.OLD_TOPIC)
        return conversation

    def bot_send(self, topic: str, content: str, machine: int = 1, files: list[dict[str, str]] | None = None) -> int:
        with self.lock:
            conversation = self.store.conversation_by_topic(topic, machine)
            if conversation is None:
                conversation = self._worker_conversation(topic, content, machine)
            if conversation is not None and not self._theirs(conversation):
                conversation = None
            if conversation is not None:
                topic = conversation["topic"]
            else:
                conversation, files = self._notices(), None
            row = self._store(topic=topic, conversation=conversation, sender_id=machine, content=content,
                              kind=self._kind(conversation, content), machine=machine, files=files)
            asks.follow(self, conversation, None, row)
            return int(row["id"])

    def _kind(self, conversation: dict[str, Any] | None, content: str) -> str:
        if is_progress_card(content):
            return "progress"
        if conversation is None or conversation["id"] == self._notices_id:
            return ""
        return cards.ask_kind(content)

    def bot_edit(self, message_id: int, content: str, machine: int = 1) -> None:
        with self.lock:
            row = self.store.message(message_id)
            if row is None or row["machine_id"] != machine:
                raise Refused(400, "BAD_REQUEST", "Invalid message(s)")
            if row["sender_id"] != machine:
                raise Refused(400, "BAD_REQUEST", "You don't have permission to edit this message")
            conversation = self.store.conversation(row["conversation_id"]) if row["conversation_id"] else None
            with self.store.tx() as db:
                linked = self._link_uploads(db, conversation, machine, content)
                db.execute("UPDATE messages SET content = ?, edited = ?, kind = ?, has_attachment = ? WHERE id = ?",
                           (content, time.time(), self._kind(conversation, content),
                            1 if (linked or row["has_attachment"]) else 0, message_id))
            if conversation is not None:
                before = row
                row = self.store.message(message_id)
                assert row is not None
                self._publish_update(row, conversation)
                asks.follow(self, conversation, before, row)
                if worker_card(before["content"]) is not None or worker_card(row["content"]) is not None:
                    self._publish_conversation(conversation["id"])

    def bot_react(self, message_id: int, emoji_name: str, *, remove: bool, machine: int = 1) -> None:
        with self.lock:
            row = self.store.message(message_id)
            if row is None or row["machine_id"] != machine:
                raise Refused(400, "BAD_REQUEST", "Invalid message(s)")
            with self.store.tx() as db:
                exists = db.execute("SELECT 1 FROM reactions WHERE message_id = ? AND user_id = ? AND emoji_name = ?",
                                    (message_id, machine, emoji_name)).fetchone()
                if remove:
                    if not exists:
                        raise Refused(400, "BAD_REQUEST", "Reaction doesn't exist.")
                    db.execute("DELETE FROM reactions WHERE message_id = ? AND user_id = ? AND emoji_name = ?",
                               (message_id, machine, emoji_name))
                else:
                    if exists:
                        raise Refused(400, "BAD_REQUEST", "Reaction already exists.")
                    db.execute("INSERT INTO reactions(message_id, user_id, emoji_name, ts) VALUES (?, ?, ?, ?)",
                               (message_id, machine, emoji_name, time.time()))
            conversation = self.store.conversation(row["conversation_id"]) if row["conversation_id"] else None
            if conversation is not None:
                self.hub.publish_phone(conversation["user_id"], "reactions", {
                    "id": message_id, "conversation": conversation["id"],
                    "reactions": self.store.reaction_names(message_id)})
                self._publish_busy(conversation)
