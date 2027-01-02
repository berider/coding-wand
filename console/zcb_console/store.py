
from __future__ import annotations

import hashlib
import hmac
import json
import re
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import texts
from .config import BOARD_MACHINE, FIRST_PERSON_ID

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS people (              -- one row per login-module user who may use the console
    id INTEGER PRIMARY KEY,                      -- the user id the Bot sees, from 10; never given again
    auth_user_id INTEGER NOT NULL UNIQUE,        -- the login module's user (Identity.user_id)
    name TEXT NOT NULL,                          -- what the Bot sees as the sender's name
    roots TEXT NOT NULL,                         -- JSON list: the directories the person may open sessions in
    created REAL NOT NULL,
    owner INTEGER NOT NULL DEFAULT 0             -- the login module said "owner" of them when they last asked for anything
);
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,                    -- its owner, people.id
    title TEXT NOT NULL,                         -- what the person sees and may change
    title_key TEXT NOT NULL,                     -- the title casefolded: unique among the owner's that are not archived
    topic TEXT NOT NULL,                         -- what the Bot knows it by, fixed when it is made
    topic_key TEXT NOT NULL,                     -- the topic casefolded, as the Bot keys its sessions
    backend TEXT,
    cwd TEXT,                                    -- NULL: an attached session (only the Bot knows its directory)
    created REAL NOT NULL,
    last_ts REAL NOT NULL,                       -- when a message was last stored in it
    unread INTEGER NOT NULL DEFAULT 0,
    archived INTEGER NOT NULL DEFAULT 0,
    line TEXT,                                   -- the `/bot new …` or `/bot attach …` line it was made with (POST /c/retry)
    pinned REAL,                                 -- when its person pinned it (POST /c/pin); NULL: not pinned
    machine_id INTEGER NOT NULL DEFAULT 1,       -- the machine whose Bot has its session, for good; 0: a board
    taken_out REAL,                              -- when its person last took it out of the archive; NULL: never
    UNIQUE (machine_id, topic_key)               -- a conversation's key is (machine, topic), as each Bot keys by topic
);
CREATE INDEX IF NOT EXISTS conversations_user ON conversations(user_id, archived, last_ts);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER,                     -- NULL: the Bot wrote into a topic that is no conversation
    topic TEXT NOT NULL,
    topic_key TEXT NOT NULL,
    sender_id INTEGER NOT NULL,
    content TEXT NOT NULL,
    ts REAL NOT NULL,
    edited REAL,
    kind TEXT NOT NULL DEFAULT '',               -- '' | 'progress' (the Bot's card) | 'action' (a line the service posted)
                                                 -- | 'ask' (the Bot's 「待你处理」 card) | 'ask_old' (an older copy of it)
                                                 -- | 'board' (what a machine's Bot posted into a board: plain text)
    action TEXT,                                 -- kind 'action': its name
    client_id TEXT,
    has_attachment INTEGER NOT NULL DEFAULT 0,
    away INTEGER NOT NULL DEFAULT 0,             -- a person's message stored while the Bot was away, until it is back
    files TEXT,                                  -- a Bot's answer: the files of its turn, JSON (actions.turn_files)
    delivered INTEGER,                           -- the card of a proposal for another machine: the message it was passed
                                                 -- on as (Chat._tell_across); NULL: it was not
    UNIQUE (sender_id, client_id)
);
CREATE INDEX IF NOT EXISTS messages_conversation ON messages(conversation_id, id);
CREATE INDEX IF NOT EXISTS messages_topic ON messages(topic_key, id);
CREATE INDEX IF NOT EXISTS messages_asks ON messages(conversation_id, id) WHERE kind = 'ask';   -- asks.py
CREATE TABLE IF NOT EXISTS reactions (
    message_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    emoji_name TEXT NOT NULL,
    ts REAL NOT NULL,
    PRIMARY KEY (message_id, user_id, emoji_name)
);
CREATE TABLE IF NOT EXISTS uploads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path_id TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    size INTEGER NOT NULL,
    owner_id INTEGER NOT NULL,
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS machines (            -- a Bot somewhere that connects out to this service
    id INTEGER PRIMARY KEY,                      -- the Bot's own user id: 1 is this machine's, 2 to 9 others
    name TEXT NOT NULL,                          -- what the page shows
    name_key TEXT NOT NULL UNIQUE,               -- the name casefolded
    email TEXT NOT NULL,
    key_hash TEXT NOT NULL,                      -- SHA-256 of its API key; '' opens nothing
    paths TEXT NOT NULL DEFAULT 'posix',         -- 'posix' | 'windows': how its directories are written
    created REAL NOT NULL,
    removed REAL,                                -- when it was removed; its id is never given again
    seen REAL                                    -- when the service last saw its Bot there (list-machines)
);
CREATE TABLE IF NOT EXISTS roots (               -- the directories a person may open sessions in, per machine
    person_id INTEGER NOT NULL,
    machine_id INTEGER NOT NULL,
    path TEXT NOT NULL,
    PRIMARY KEY (person_id, machine_id, path)
);
CREATE TABLE IF NOT EXISTS upload_links (        -- which conversations' messages link an upload
    upload_id INTEGER NOT NULL,
    conversation_id INTEGER NOT NULL,
    PRIMARY KEY (upload_id, conversation_id)
);
CREATE TABLE IF NOT EXISTS gone_uploads (        -- files whose rows were deleted (with a conversation, or never sent),
    path_id TEXT PRIMARY KEY                     -- until they are off the disk too (UploadStore.remove_gone)
);
"""

ADDED_COLUMNS = (
    ("people", "owner", "INTEGER NOT NULL DEFAULT 0"),
    ("conversations", "line", "TEXT"),
    ("conversations", "pinned", "REAL"),
    ("messages", "away", "INTEGER NOT NULL DEFAULT 0"),
    ("messages", "machine_id", "INTEGER NOT NULL DEFAULT 1"),
    ("uploads", "machine_id", "INTEGER NOT NULL DEFAULT 1"),
    ("messages", "files", "TEXT"),
    ("conversations", "taken_out", "REAL"),
    ("messages", "delivered", "INTEGER"),
)
ADDED_INDEXES = """
CREATE INDEX IF NOT EXISTS messages_away ON messages(id) WHERE away = 1;
CREATE INDEX IF NOT EXISTS messages_machine ON messages(machine_id, id);
CREATE INDEX IF NOT EXISTS messages_files ON messages(conversation_id, id) WHERE files IS NOT NULL;
"""
MAX_MACHINES = 9
ROOTS_SEEDED = "roots_seeded"

BUSY_REACTIONS = ("hourglass", "eyes")
ENDED_REACTIONS = ("check", "cross_mark", "stop_button")

SEARCHED_KINDS = ("", "ask", "tell", "board")
SEARCH_STEPS = 2000
_now = time.monotonic


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class Store:
    def __init__(self, path: Path, *, machine_one: str | None = None) -> None:
        self.path = Path(path)
        self._machine_one_name = machine_one
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None, timeout=10.0)
        self.db.row_factory = sqlite3.Row
        with self.lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA busy_timeout=10000")
            self.db.executescript(SCHEMA)
            with self.tx() as db:
                for table, column, declared in ADDED_COLUMNS:
                    if column not in {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declared}")
                self._per_machine_topics(db)
            self.db.executescript(ADDED_INDEXES)
            self._machine_one()

    def _per_machine_topics(self, db: sqlite3.Connection) -> None:
        columns = [row["name"] for row in db.execute("PRAGMA table_info(conversations)")]
        if "machine_id" in columns:
            return
        table = re.search(r"CREATE TABLE IF NOT EXISTS conversations \((.*?)\n\);", SCHEMA, re.S)
        assert table is not None
        kept = ", ".join(columns)
        sequence = db.execute("SELECT seq FROM sqlite_sequence WHERE name = 'conversations'").fetchone()
        db.execute(f"CREATE TABLE conversations_new ({table.group(1)}\n)")
        db.execute(f"INSERT INTO conversations_new({kept}, machine_id) SELECT {kept}, 1 FROM conversations")
        db.execute("DROP TABLE conversations")
        db.execute("ALTER TABLE conversations_new RENAME TO conversations")
        db.execute("CREATE INDEX IF NOT EXISTS conversations_user ON conversations(user_id, archived, last_ts)")
        if sequence is not None:
            db.execute("UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = 'conversations'", (sequence["seq"],))
            if db.execute("SELECT changes()").fetchone()[0] == 0:
                db.execute("INSERT INTO sqlite_sequence(name, seq) VALUES ('conversations', ?)", (sequence["seq"],))

    def _machine_one(self) -> None:
        name = self._machine_one_name or texts.MACHINE_ONE
        with self.tx() as db:
            if db.execute("SELECT 1 FROM machines WHERE id = 1").fetchone() is None:
                pair = dict(db.execute("SELECT key, value FROM meta WHERE key IN ('bot_email', 'bot_key_hash')").fetchall())
                db.execute("INSERT INTO machines(id, name, name_key, email, key_hash, created) VALUES (1, ?, ?, ?, ?, ?)",
                           (name, name.casefold(), pair.get("bot_email", ""),
                            pair.get("bot_key_hash", ""), time.time()))
            if db.execute("SELECT 1 FROM meta WHERE key = ?", (ROOTS_SEEDED,)).fetchone() is None:
                for row in db.execute("SELECT id, roots FROM people").fetchall():
                    for path in self._json_roots(row["roots"]):
                        db.execute("INSERT OR IGNORE INTO roots(person_id, machine_id, path) VALUES (?, 1, ?)",
                                   (row["id"], path))
                db.execute("INSERT INTO meta(key, value) VALUES (?, '1')", (ROOTS_SEEDED,))

    @staticmethod
    def _json_roots(raw: str) -> list[str]:
        try:
            roots = json.loads(raw)
        except ValueError:
            return []
        return [root for root in roots if isinstance(root, str)] if isinstance(roots, list) else []

    def close(self) -> None:
        with self.lock:
            self.db.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield self.db
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            self.db.execute("COMMIT")

    def one(self, sql: str, *args: Any) -> dict[str, Any] | None:
        with self.lock:
            row = self.db.execute(sql, args).fetchone()
        return dict(row) if row is not None else None

    def all(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        with self.lock:
            return [dict(row) for row in self.db.execute(sql, args).fetchall()]


    def meta(self, key: str) -> str | None:
        row = self.one("SELECT value FROM meta WHERE key = ?", key)
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self.tx() as db:
            db.execute("INSERT INTO meta(key, value) VALUES (?, ?) "
                       "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
            if key in ("bot_email", "bot_key_hash"):
                db.execute(f"UPDATE machines SET {'email' if key == 'bot_email' else 'key_hash'} = ? WHERE id = 1",
                           (value,))

    def check_bot_credentials(self, email: str, api_key: str) -> bool:
        return self.machine_by_credentials(email, api_key) is not None

    def machine_by_credentials(self, email: str, api_key: str) -> dict[str, Any] | None:
        given_hash = sha256_hex(api_key).encode()
        found = None
        for row in self.all("SELECT * FROM machines ORDER BY id"):
            email_ok = hmac.compare_digest(email.encode("utf-8"), row["email"].encode("utf-8"))
            key_ok = hmac.compare_digest(given_hash, row["key_hash"].encode())
            if bool(row["key_hash"]) and email_ok and key_ok and row["removed"] is None:
                found = row
        return found


    def machines(self) -> list[dict[str, Any]]:
        return self.all("SELECT * FROM machines ORDER BY id")

    def machines_reader(self) -> Any:
        reader = sqlite3.connect(str(self.path), isolation_level=None, timeout=10.0, check_same_thread=False)
        reader.row_factory = sqlite3.Row
        reader.execute("PRAGMA query_only=ON")

        class Reader:
            def __call__(self) -> list[dict[str, Any]]:
                return [dict(row) for row in reader.execute("SELECT * FROM machines ORDER BY id")]

            def machines_of(self, person_id: int) -> list[int]:
                rows = reader.execute("SELECT machine_id FROM roots WHERE person_id = ? UNION "
                                      "SELECT machine_id FROM conversations WHERE user_id = ? ORDER BY 1",
                                      (person_id, person_id))
                return [row["machine_id"] for row in rows]

            def close(self) -> None:
                reader.close()

        return Reader()

    def machine(self, machine_id: int) -> dict[str, Any] | None:
        return self.one("SELECT * FROM machines WHERE id = ?", machine_id)

    def machine_by_name(self, name: str) -> dict[str, Any] | None:
        return self.one("SELECT * FROM machines WHERE name_key = ?", name.casefold())

    def add_machine(self, name: str, email_of: Any, key_hash: str, paths: str) -> dict[str, Any]:
        with self.tx() as db:
            holder = db.execute("SELECT id, removed FROM machines WHERE name_key = ?", (name.casefold(),)).fetchone()
            if holder is not None and holder["removed"] is None:
                raise ValueError("taken")
            last = db.execute("SELECT COALESCE(MAX(id), 1) FROM machines").fetchone()[0]
            machine_id = int(last) + 1
            if machine_id > MAX_MACHINES:
                raise ValueError("full")
            if holder is not None:
                db.execute("UPDATE machines SET name_key = ? WHERE id = ?",
                           (f"{name.casefold()}\x00{holder['id']}", holder["id"]))
            db.execute("INSERT INTO machines(id, name, name_key, email, key_hash, paths, created) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (machine_id, name, name.casefold(), email_of(machine_id), key_hash, paths, time.time()))
        return self.machine(machine_id)

    def set_machine_paths(self, machine_id: int, paths: str) -> None:
        with self.tx() as db:
            db.execute("UPDATE machines SET paths = ? WHERE id = ?", (paths, machine_id))

    def rename_machine(self, machine_id: int, name: str) -> None:
        with self.tx() as db:
            if db.execute("SELECT 1 FROM machines WHERE name_key = ? AND id != ?", (name.casefold(), machine_id)).fetchone():
                raise ValueError("taken")
            db.execute("UPDATE machines SET name = ?, name_key = ? WHERE id = ?", (name, name.casefold(), machine_id))

    def remove_machine(self, machine_id: int) -> None:
        with self.tx() as db:
            db.execute("UPDATE machines SET removed = ?, key_hash = '' WHERE id = ? AND removed IS NULL",
                       (time.time(), machine_id))

    def machine_seen(self, machine_id: int, when: float) -> None:
        with self.tx() as db:
            db.execute("UPDATE machines SET seen = ? WHERE id = ?", (when, machine_id))

    def roots(self, person_id: int, machine_id: int) -> list[str]:
        return [row["path"] for row in self.all("SELECT path FROM roots WHERE person_id = ? AND machine_id = ? "
                                                "ORDER BY rowid", person_id, machine_id)]

    def machines_of(self, person_id: int) -> list[int]:
        rows = self.all("SELECT machine_id FROM roots WHERE person_id = ? UNION "
                        "SELECT machine_id FROM conversations WHERE user_id = ? ORDER BY 1", person_id, person_id)
        return [row["machine_id"] for row in rows]


    def _person(self, row: dict[str, Any] | None) -> dict[str, Any] | None:
        if row is None:
            return None
        row["roots"] = self.roots(row["id"], 1)
        return row

    def set_person(self, auth_user_id: int, name: str, roots: list[str], machine_id: int = 1) -> dict[str, Any]:
        with self.tx() as db:
            row = db.execute("SELECT id FROM people WHERE auth_user_id = ?", (auth_user_id,)).fetchone()
            if row is not None:
                person_id = row["id"]
                db.execute("UPDATE people SET name = ? WHERE id = ?", (name, person_id))
            else:
                last = db.execute("SELECT COALESCE(MAX(id), ?) FROM people", (FIRST_PERSON_ID - 1,)).fetchone()[0]
                person_id = int(last) + 1
                db.execute("INSERT INTO people(id, auth_user_id, name, roots, created) VALUES (?, ?, ?, '[]', ?)",
                           (person_id, auth_user_id, name, time.time()))
            if machine_id == 1:
                db.execute("UPDATE people SET roots = ? WHERE id = ?", (json.dumps(roots), person_id))
            db.execute("DELETE FROM roots WHERE person_id = ? AND machine_id = ?", (person_id, machine_id))
            for path in dict.fromkeys(roots):
                db.execute("INSERT INTO roots(person_id, machine_id, path) VALUES (?, ?, ?)", (person_id, machine_id, path))
        return self.person_by_auth(auth_user_id)

    def person(self, person_id: int) -> dict[str, Any] | None:
        return self._person(self.one("SELECT * FROM people WHERE id = ?", person_id))

    def person_by_auth(self, auth_user_id: int) -> dict[str, Any] | None:
        return self._person(self.one("SELECT * FROM people WHERE auth_user_id = ?", auth_user_id))

    def set_owner(self, person_id: int, owner: bool) -> None:
        with self.tx() as db:
            db.execute("UPDATE people SET owner = ? WHERE id = ?", (1 if owner else 0, person_id))

    def first_owner(self) -> dict[str, Any] | None:
        return self._person(self.one("SELECT * FROM people WHERE owner = 1 ORDER BY id LIMIT 1"))

    def people(self) -> list[dict[str, Any]]:
        return [self._person(row) for row in self.all("SELECT * FROM people ORDER BY id")]


    def conversation_of(self, person_id: int, conversation_id: int) -> dict[str, Any] | None:
        return self.one("SELECT * FROM conversations WHERE id = ? AND user_id = ?", conversation_id, person_id)

    def may_read_upload(self, person_id: int, upload: dict[str, Any]) -> bool:
        if upload["owner_id"] == person_id:
            return True
        linked = self.all("SELECT conversation_id FROM upload_links WHERE upload_id = ?", upload["id"])
        return any(self.conversation_of(person_id, row["conversation_id"]) is not None for row in linked)

    def machine_may_read_upload(self, machine_id: int, upload: dict[str, Any]) -> bool:
        if upload["owner_id"] == machine_id:
            return True
        return self.one("SELECT 1 AS found FROM upload_links l JOIN conversations c ON c.id = l.conversation_id "
                        "WHERE l.upload_id = ? AND c.machine_id = ? LIMIT 1", upload["id"], machine_id) is not None


    def conversation(self, conversation_id: int) -> dict[str, Any] | None:
        return self.one("SELECT * FROM conversations WHERE id = ?", conversation_id)

    def conversation_by_topic(self, topic: str, machine_id: int = 1) -> dict[str, Any] | None:
        return self.one("SELECT * FROM conversations WHERE machine_id = ? AND topic_key = ?", machine_id,
                        topic.casefold())

    def conversations_of(self, person_id: int, *, archived: bool = False) -> list[dict[str, Any]]:
        return self.all("SELECT * FROM conversations WHERE user_id = ? AND archived = ? ORDER BY last_ts DESC, id DESC",
                        person_id, 1 if archived else 0)

    def boards(self, title: str | None = None) -> list[dict[str, Any]]:
        named = "" if title is None else "AND c.title_key = ? "
        return self.all("SELECT c.*, COALESCE((SELECT MAX(m.id) FROM messages m WHERE m.conversation_id = c.id), 0) AS max_id "
                        "FROM conversations c JOIN people p ON p.id = c.user_id "
                        f"WHERE c.machine_id = ? AND c.archived = 0 AND p.owner = 1 {named}ORDER BY c.title_key, c.id",
                        BOARD_MACHINE, *(() if title is None else (title.casefold(),)))

    def busy_conversations(self, person_id: int) -> set[int]:
        marks = ",".join("?" * len(BUSY_REACTIONS))
        ended = ",".join("?" * len(ENDED_REACTIONS))
        rows = self.all(
            f"SELECT DISTINCT m.conversation_id AS id FROM reactions r JOIN messages m ON m.id = r.message_id "
            f"JOIN conversations c ON c.id = m.conversation_id "
            f"WHERE c.user_id = ? AND m.sender_id = c.user_id AND r.user_id = c.machine_id AND r.emoji_name IN ({marks}) "
            f"AND NOT EXISTS (SELECT 1 FROM machines x WHERE x.id = c.machine_id AND x.removed IS NOT NULL) "
            f"AND NOT EXISTS (SELECT 1 FROM reactions e WHERE e.message_id = r.message_id AND e.user_id = r.user_id "
            f"AND e.emoji_name IN ({ended}))",
            person_id, *BUSY_REACTIONS, *ENDED_REACTIONS)
        return {row["id"] for row in rows}

    def delete_conversation(self, conversation_id: int) -> None:
        only_here = ("FROM uploads WHERE id IN (SELECT upload_id FROM upload_links WHERE conversation_id = ?) "
                     "AND NOT EXISTS (SELECT 1 FROM upload_links o WHERE o.upload_id = uploads.id AND o.conversation_id != ?)")
        with self.tx() as db:
            db.execute(f"INSERT OR IGNORE INTO gone_uploads(path_id) SELECT path_id {only_here}",
                       (conversation_id, conversation_id))
            db.execute(f"DELETE {only_here}", (conversation_id, conversation_id))
            db.execute("DELETE FROM upload_links WHERE conversation_id = ?", (conversation_id,))
            db.execute("DELETE FROM reactions WHERE message_id IN (SELECT id FROM messages WHERE conversation_id = ?)",
                       (conversation_id,))
            db.execute("DELETE FROM messages WHERE conversation_id = ?", (conversation_id,))
            db.execute("DELETE FROM meta WHERE key LIKE 'adopt:%' AND value = ?", (str(conversation_id),))
            db.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))

    def drop_unsent_uploads(self, before: float) -> int:
        dropped = 0
        with self.tx() as db:
            for row in db.execute("SELECT id, path_id FROM uploads u WHERE owner_id >= ? AND created < ? AND NOT EXISTS "
                                  "(SELECT 1 FROM upload_links l WHERE l.upload_id = u.id)",
                                  (FIRST_PERSON_ID, before)).fetchall():
                if db.execute("SELECT 1 FROM messages WHERE instr(content, ?) > 0 LIMIT 1",
                              (row["path_id"].rsplit("/", 1)[-1],)).fetchone() is not None:
                    continue
                db.execute("INSERT OR IGNORE INTO gone_uploads(path_id) VALUES (?)", (row["path_id"],))
                db.execute("DELETE FROM uploads WHERE id = ?", (row["id"],))
                dropped += 1
        return dropped

    def gone_uploads(self) -> list[str]:
        return [row["path_id"] for row in self.all("SELECT path_id FROM gone_uploads ORDER BY path_id")]

    def forget_gone_upload(self, path_id: str) -> None:
        with self.tx() as db:
            db.execute("DELETE FROM gone_uploads WHERE path_id = ?", (path_id,))


    def message(self, message_id: int) -> dict[str, Any] | None:
        return self.one("SELECT * FROM messages WHERE id = ?", message_id)

    def message_by_client_id(self, sender_id: int, client_id: str) -> dict[str, Any] | None:
        return self.one("SELECT * FROM messages WHERE sender_id = ? AND client_id = ?", sender_id, client_id)

    def reactions(self, message_id: int) -> list[dict[str, Any]]:
        return self.all("SELECT * FROM reactions WHERE message_id = ? ORDER BY ts, emoji_name", message_id)

    def reaction_names(self, message_id: int) -> list[str]:
        return list(dict.fromkeys(row["emoji_name"] for row in self.reactions(message_id)))

    def page(self, conversation_id: int, before: int | None, limit: int) -> tuple[list[dict[str, Any]], bool]:
        bound = before if before is not None else 2**62
        rows = self.all("SELECT * FROM messages WHERE conversation_id = ? AND id < ? ORDER BY id DESC LIMIT ?",
                        conversation_id, bound, limit + 1)
        has_more = len(rows) > limit
        rows = rows[:limit]
        rows.reverse()
        return rows, has_more

    def window(self, conversation_id: int, limit: int, *, before: int | None = None, after: int | None = None,
               around: int | None = None) -> tuple[list[dict[str, Any]], bool, bool] | None:
        def some(sql: str, *args: Any) -> list[dict[str, Any]]:
            return self.all(f"SELECT * FROM messages WHERE conversation_id = ? AND {sql}", conversation_id, *args)

        def any_of(sql: str, bound: int) -> bool:
            return self.one(f"SELECT 1 AS found FROM messages WHERE conversation_id = ? AND {sql} LIMIT 1",
                            conversation_id, bound) is not None

        with self.lock:
            if around is not None:
                if not any_of("id = ?", around):
                    return None
                ahead = (limit - 1) // 2
                behind = limit - 1 - ahead
                older = some("id < ? ORDER BY id DESC LIMIT ?", around, ahead + 1)
                newer = some("id >= ? ORDER BY id LIMIT ?", around, behind + 2)
                return older[:ahead][::-1] + newer[:behind + 1], len(older) > ahead, len(newer) > behind + 1
            if after is not None:
                rows = some("id > ? ORDER BY id LIMIT ?", after, limit + 1)
                return rows[:limit], any_of("id <= ?", after), len(rows) > limit
            rows, has_more = self.page(conversation_id, before, limit)
            return rows, has_more, before is not None and any_of("id >= ?", before)

    @staticmethod
    def _holds(column: str, words: list[str]) -> tuple[str, list[str]]:
        return (f" AND {column} LIKE ? ESCAPE '\\'" * len(words),
                ["%" + re.sub(r"([\\%_])", r"\\\1", word) + "%" for word in words])

    @staticmethod
    def _where(person_id: int, conversation_id: int | None, archived: bool) -> tuple[str, list[int]]:
        if conversation_id is not None:
            return "c.user_id = ? AND c.id = ?", [person_id, conversation_id]
        return "c.user_id = ?" + ("" if archived else " AND c.archived = 0"), [person_id]

    def search(self, person_id: int, words: list[str], *, conversation_id: int | None, before: int | None,
               limit: int, seconds: float, archived: bool = False) -> tuple[list[dict[str, Any]], bool]:
        holds, patterns = self._holds("m.content", words)
        where, args = self._where(person_id, conversation_id, archived)
        kinds = ",".join("?" * len(SEARCHED_KINDS))
        if conversation_id is None:
            tables = "messages m NOT INDEXED CROSS JOIN conversations c ON c.id = m.conversation_id"
        else:
            tables = "conversations c CROSS JOIN messages m ON m.conversation_id = c.id"
        sql = (f"SELECT m.id, m.conversation_id, m.sender_id, m.ts, m.content, c.title FROM {tables} "
               f"WHERE {where} AND m.id < ? AND m.kind IN ({kinds}){holds} "
               f"ORDER BY m.id DESC LIMIT ?")
        return self._read_for(seconds, sql, *args, before if before is not None else 2**62, *SEARCHED_KINDS,
                              *patterns, limit)

    def search_files(self, person_id: int, words: list[str], *, conversation_id: int | None, before: int | None,
                     limit: int, seconds: float, archived: bool = False) -> tuple[list[dict[str, Any]], bool]:
        holds, patterns = self._holds("u.name", words)
        where, args = self._where(person_id, conversation_id, archived)
        sql = ("SELECT u.id, u.path_id, u.name, u.size, u.owner_id, u.created, t.id AS conversation_id, t.title "
               "FROM uploads u NOT INDEXED CROSS JOIN conversations t ON t.id = ("
               "SELECT c.id FROM upload_links l CROSS JOIN conversations c ON c.id = l.conversation_id "
               f"WHERE l.upload_id = u.id AND {where} ORDER BY l.rowid LIMIT 1) "
               f"WHERE u.id < ?{holds} ORDER BY u.id DESC LIMIT ?")
        return self._read_for(seconds, sql, *args, before if before is not None else 2**62, *patterns, limit)

    def message_linking(self, conversation_id: int, upload: dict[str, Any], seconds: float) -> int | None:
        kinds = ",".join("?" * len(SEARCHED_KINDS))
        rows, _ = self._read_for(seconds, f"SELECT id FROM messages WHERE conversation_id = ? AND kind IN ({kinds}) "
                                          f"AND instr(content, ?) > 0 ORDER BY id LIMIT 1",
                                 conversation_id, *SEARCHED_KINDS, upload["path_id"].rsplit("/", 1)[-1])
        return int(rows[0]["id"]) if rows else None

    def _read_for(self, seconds: float, sql: str, *args: Any) -> tuple[list[dict[str, Any]], bool]:
        deadline = _now() + seconds
        reader = sqlite3.connect(str(self.path), isolation_level=None, timeout=10.0)
        try:
            reader.row_factory = sqlite3.Row
            reader.execute("PRAGMA query_only=ON")
            reader.set_progress_handler(lambda: _now() > deadline, SEARCH_STEPS)
            rows: list[dict[str, Any]] = []
            try:
                for row in reader.execute(sql, args):
                    rows.append(dict(row))
            except sqlite3.OperationalError:
                if _now() <= deadline:
                    raise
                return rows, True
            return rows, False
        finally:
            reader.close()


    def upload(self, upload_id: int) -> dict[str, Any] | None:
        return self.one("SELECT * FROM uploads WHERE id = ?", upload_id)

    def linked_upload(self, upload_id: int, conversation_id: int) -> dict[str, Any] | None:
        return self.one("SELECT u.* FROM uploads u JOIN upload_links l ON l.upload_id = u.id "
                        "WHERE u.id = ? AND l.conversation_id = ?", upload_id, conversation_id)

    def upload_by_path(self, path_id: str) -> dict[str, Any] | None:
        return self.one("SELECT * FROM uploads WHERE path_id = ?", path_id)

    def total_upload_bytes(self) -> int:
        row = self.one("SELECT COALESCE(SUM(size), 0) AS n FROM uploads")
        return int(row["n"]) if row else 0

    def upload_bytes_of(self, owner_id: int) -> int:
        row = self.one("SELECT COALESCE(SUM(size), 0) AS n FROM uploads WHERE owner_id = ?", owner_id)
        return int(row["n"]) if row else 0
