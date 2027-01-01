
from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import stat
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from . import totp

log = logging.getLogger("zcb_auth")

LINK_SECONDS = 600
LINK_FAILS = 5
SESSION_SECONDS = 30 * 86400
SESSION_CODE_SECONDS = 90 * 86400
RENEW_EVERY = 86400
TOUCH_EVERY = 60
FRESH_SECONDS = 300
DEVICE_FAILS = 5
PERSON_FAILS = 10
PERSON_LOCK_SECONDS = 900
DEAD_LINK_KEPT = 86400
AUDIT_KEEP_SECONDS = 180 * 86400
AUDIT_KEEP_ROWS = 200_000
AUDIT_PRUNE_EVERY = 86400

SCHEMA_VERSION = 1
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL,                      -- 'owner' | 'member'
    totp_secret TEXT NOT NULL,               -- base32; a code cannot be checked without it
    totp_step INTEGER NOT NULL DEFAULT 0,    -- the last time step accepted: a code is good once
    fails INTEGER NOT NULL DEFAULT 0,        -- wrong codes in a row
    locked_until REAL NOT NULL DEFAULT 0,    -- no code of theirs is taken before this time
    locked INTEGER NOT NULL DEFAULT 0,       -- 1: shut out by the command line, until `unlock`
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS devices (         -- an enrolled device and its one session
    id INTEGER PRIMARY KEY AUTOINCREMENT,    -- never given twice
    user_id INTEGER NOT NULL REFERENCES users(id),
    cookie_hash TEXT NOT NULL UNIQUE,        -- SHA-256 of the cookie
    session_id TEXT NOT NULL UNIQUE,         -- random, unrelated to the cookie: for the host and its logs
    name TEXT NOT NULL,
    user_agent TEXT NOT NULL,
    created REAL NOT NULL,
    last_used REAL NOT NULL,
    cookie_set REAL NOT NULL,                -- when the cookie was last set; the 30 days run from here
    expires REAL NOT NULL,
    verified REAL NOT NULL,                  -- the last correct code on this session (`fresh`)
    fails INTEGER NOT NULL DEFAULT 0         -- wrong codes in a row on this session
);
CREATE INDEX IF NOT EXISTS devices_user ON devices(user_id);
CREATE TABLE IF NOT EXISTS links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash TEXT NOT NULL UNIQUE,         -- SHA-256 of the token in the link
    user_id INTEGER NOT NULL REFERENCES users(id),
    created REAL NOT NULL,
    expires REAL NOT NULL,
    fails INTEGER NOT NULL DEFAULT 0,
    used REAL,                               -- when it enrolled a device; NULL: not yet
    over_noted INTEGER NOT NULL DEFAULT 0    -- 1: a try after it was used, dead or past its time is in the audit log
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    user_id INTEGER,                         -- who did it, or whose link it was; NULL: nobody we know
    user_name TEXT,
    device_id INTEGER,                       -- the device it was done from
    peer TEXT NOT NULL DEFAULT '',           -- the address, or 'cli'
    action TEXT NOT NULL,
    detail TEXT
);
"""

ADDED_COLUMNS = (
    ("links", "over_noted", "INTEGER NOT NULL DEFAULT 0"),
)

Who = tuple[int | None, str | None, int | None] | None


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class Store:
    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = os.fspath(path)
        os.close(os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600))
        if stat.S_IMODE(os.stat(self.path).st_mode) & 0o077:
            os.chmod(self.path, 0o600)
        self.lock = threading.RLock()
        self.live: set[str] = set()
        self.db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=5.0)
        self.db.row_factory = sqlite3.Row
        with self.lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        version = int(self.meta("schema_version") or 0)
        if version > SCHEMA_VERSION:
            self.db.close()
            raise RuntimeError(f"{self.path}: schema version {version} is newer than this code's ({SCHEMA_VERSION})")
        with self.lock:
            self.db.executescript(SCHEMA)
        with self.tx() as db:
            for table, column, declared in ADDED_COLUMNS:
                if column not in {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declared}")
        self.set_meta("schema_version", str(SCHEMA_VERSION))
        self._audit_pruned: float | None = None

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

    def _all(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        with self.lock:
            return [dict(row) for row in self.db.execute(sql, args).fetchall()]

    def _one(self, sql: str, *args: Any) -> dict[str, Any] | None:
        rows = self._all(sql, *args)
        return rows[0] if rows else None


    def meta(self, key: str) -> str | None:
        row = self._one("SELECT value FROM meta WHERE key = ?", key)
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self.tx() as db:
            db.execute("INSERT INTO meta(key, value) VALUES (?, ?) "
                       "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


    @staticmethod
    def _audit(db: sqlite3.Connection, now: float, action: str, *, who: Who = None, peer: str = "",
               detail: str | None = None) -> None:
        user_id, user_name, device_id = who or (None, None, None)
        db.execute("INSERT INTO audit(ts, user_id, user_name, device_id, peer, action, detail) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?)", (now, user_id, user_name, device_id, peer, action, detail))

    def audit(self, now: float, action: str, *, who: Who = None, peer: str = "", detail: str | None = None) -> None:
        with self.tx() as db:
            self._audit(db, now, action, who=who, peer=peer, detail=detail)

    def audit_tail(self, count: int) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM audit ORDER BY id DESC LIMIT ?", count)[::-1]


    def add_user(self, name: str, role: str, secret: str, now: float, *, peer: str = "cli") -> int | None:
        with self.tx() as db:
            if db.execute("SELECT 1 FROM users WHERE name = ?", (name,)).fetchone() is not None:
                return None
            user_id = db.execute("INSERT INTO users(name, role, totp_secret, created) VALUES (?, ?, ?, ?)",
                                 (name, role, secret, now)).lastrowid
            self._audit(db, now, "add-user", who=(user_id, name, None), peer=peer, detail=role)
            return user_id

    def user(self, name: str) -> dict[str, Any] | None:
        return self._one("SELECT id, name, role, locked, locked_until FROM users WHERE name = ?", name)

    def users(self) -> list[dict[str, Any]]:
        return self._all("SELECT u.id, u.name, u.role, u.locked, u.locked_until, u.created, "
                         "(SELECT COUNT(*) FROM devices d WHERE d.user_id = u.id) AS devices "
                         "FROM users u ORDER BY u.id")

    def reset_totp(self, name: str, secret: str, now: float, *, peer: str = "cli") -> list[str] | None:
        with self.tx() as db:
            user = db.execute("SELECT id FROM users WHERE name = ?", (name,)).fetchone()
            if user is None:
                return None
            db.execute("UPDATE users SET totp_secret = ?, totp_step = 0, fails = 0, locked_until = 0 WHERE id = ?",
                       (secret, user["id"]))
            ended = self._end_all(db, user["id"], now)
            self._audit(db, now, "reset-totp", who=(user["id"], name, None), peer=peer,
                        detail=f"{len(ended)} devices signed out")
            return ended

    def set_locked(self, name: str, locked: bool, now: float, *, peer: str = "cli") -> list[str] | None:
        with self.tx() as db:
            user = db.execute("SELECT id FROM users WHERE name = ?", (name,)).fetchone()
            if user is None:
                return None
            if locked:
                db.execute("UPDATE users SET locked = 1 WHERE id = ?", (user["id"],))
                ended = self._end_all(db, user["id"], now)
            else:
                db.execute("UPDATE users SET locked = 0, locked_until = 0, fails = 0 WHERE id = ?", (user["id"],))
                ended = []
            self._audit(db, now, "lock" if locked else "unlock", who=(user["id"], name, None), peer=peer)
            return ended

    def _person_failed(self, db: sqlite3.Connection, user_id: int, user_name: str, fails_before: int, now: float,
                       peer: str) -> bool:
        if fails_before + 1 < PERSON_FAILS:
            db.execute("UPDATE users SET fails = ? WHERE id = ?", (fails_before + 1, user_id))
            return False
        db.execute("UPDATE users SET fails = 0, locked_until = ? WHERE id = ?", (now + PERSON_LOCK_SECONDS, user_id))
        self._audit(db, now, "locked", who=(user_id, user_name, None), peer=peer,
                    detail=f"{PERSON_FAILS} wrong codes in a row; no code taken for {PERSON_LOCK_SECONDS} s")
        return True

    @staticmethod
    def _say_paused(user_name: str, peer: str) -> None:
        log.warning("%d wrong codes in a row for %s: no code of theirs is taken for %d s (the last from %s)",
                    PERSON_FAILS, user_name, PERSON_LOCK_SECONDS, peer or "?")


    @staticmethod
    def _expire_links(db: sqlite3.Connection, user_id: int | None, now: float) -> None:
        if user_id is None:
            db.execute("UPDATE links SET expires = ? WHERE used IS NULL AND expires > ?", (now, now))
        else:
            db.execute("UPDATE links SET expires = ? WHERE user_id = ? AND used IS NULL AND expires > ?",
                       (now, user_id, now))

    def make_link(self, user_id: int, token_hash: str, now: float, *, device_id: int | None = None,
                  peer: str = "cli") -> bool:
        with self.tx() as db:
            user = db.execute("SELECT name, locked FROM users WHERE id = ?", (user_id,)).fetchone()
            if user is None or user["locked"]:
                return False
            self._expire_links(db, user_id, now)
            db.execute("INSERT INTO links(token_hash, user_id, created, expires) VALUES (?, ?, ?, ?)",
                       (token_hash, user_id, now, now + LINK_SECONDS))
            self._audit(db, now, "link", who=(user_id, user["name"], device_id), peer=peer)
            return True


    def session(self, cookie_hash: str, now: float, *, renew: bool = True) -> dict[str, Any] | None:
        with self.lock:
            found = self.db.execute(
                "SELECT d.id, d.user_id, d.session_id, d.name, d.last_used, d.cookie_set, d.expires, d.verified, "
                "u.name AS user_name, u.role FROM devices d JOIN users u ON u.id = d.user_id "
                "WHERE d.cookie_hash = ? AND u.locked = 0", (cookie_hash,)).fetchone()
            if found is None or found["expires"] <= now:
                return None
            row = dict(found)
            row["renewed"] = False
            self.live.add(row["session_id"])
            try:
                if renew and now - row["cookie_set"] >= RENEW_EVERY:
                    self.db.execute("UPDATE devices SET last_used = ?, cookie_set = ?, expires = ? WHERE id = ?",
                                    (now, now, min(now + SESSION_SECONDS, row["verified"] + SESSION_CODE_SECONDS),
                                     row["id"]))
                    row["renewed"] = True
                elif now - row["last_used"] >= TOUCH_EVERY:
                    self.db.execute("UPDATE devices SET last_used = ? WHERE id = ?", (now, row["id"]))
            except sqlite3.OperationalError:
                pass
            return row

    def enroll(self, token_hash: str, code: object, cookie_hash: str, session_id: str, device_name: str,
               user_agent: str, peer: str, now: float, spare_secret: str) -> tuple[dict[str, Any] | None, str]:
        device: dict[str, Any] | None = None
        note = ""
        paused = False
        with self.lock:
            with self.tx() as db:
                link = db.execute("SELECT * FROM links WHERE token_hash = ?", (token_hash,)).fetchone()
                user = (db.execute("SELECT * FROM users WHERE id = ?", (link["user_id"],)).fetchone()
                        if link is not None else None)
                step = totp.verify(user["totp_secret"] if user is not None else spare_secret, code, now,
                                   user["totp_step"] if user is not None else 0)
                if link is None or user is None:
                    return None, ""
                who = (user["id"], user["name"], None)
                over = ("link-used" if link["used"] is not None else "link-dead" if link["fails"] >= LINK_FAILS
                        else "link-expired" if link["expires"] <= now else None)
                locked = bool(user["locked"]) or user["locked_until"] > now
                if over is not None:
                    if not link["over_noted"]:
                        self._audit(db, now, "enroll-refused", who=who, peer=peer, detail=over)
                        db.execute("UPDATE links SET over_noted = 1 WHERE id = ?", (link["id"],))
                    note = f"{user['name']}: {over}"
                elif locked or step is None:
                    fails = link["fails"] + 1
                    db.execute("UPDATE links SET fails = ? WHERE id = ?", (fails, link["id"]))
                    detail = "person-locked" if locked else "wrong-code"
                    if fails >= LINK_FAILS:
                        detail += "; link dead"
                    self._audit(db, now, "enroll-refused", who=who, peer=peer, detail=detail)
                    note = f"{user['name']}: {detail}"
                    if not locked:
                        paused = self._person_failed(db, user["id"], user["name"], user["fails"], now, peer)
                else:
                    db.execute("UPDATE links SET used = ? WHERE id = ?", (now, link["id"]))
                    db.execute("UPDATE users SET totp_step = ?, fails = 0 WHERE id = ?", (step, user["id"]))
                    device_id = db.execute(
                        "INSERT INTO devices(user_id, cookie_hash, session_id, name, user_agent, created, last_used, "
                        "cookie_set, expires, verified) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (user["id"], cookie_hash, session_id, device_name, user_agent, now, now, now,
                         now + SESSION_SECONDS, now)).lastrowid
                    self._audit(db, now, "enroll", who=(user["id"], user["name"], device_id), peer=peer,
                                detail=device_name)
                    device = {"id": device_id, "name": device_name, "user_id": user["id"], "user_name": user["name"],
                              "role": user["role"]}
            if device is not None:
                self.live.add(session_id)
        if paused:
            self._say_paused(user["name"], peer)
        return device, note

    def verify(self, device_id: int, code: object, peer: str, now: float) -> tuple[str, list[str]]:
        paused = out = False
        ended: list[str] = []
        with self.tx() as db:
            row = db.execute(
                "SELECT d.id, d.name, d.fails, u.id AS user_id, u.name AS user_name, u.totp_secret, u.totp_step, "
                "u.fails AS user_fails, u.locked, u.locked_until FROM devices d JOIN users u ON u.id = d.user_id "
                "WHERE d.id = ?", (device_id,)).fetchone()
            if row is None or row["locked"]:
                return "gone", []
            if row["locked_until"] > now:
                return "locked", []
            who = (row["user_id"], row["user_name"], row["id"])
            step = totp.verify(row["totp_secret"], code, now, row["totp_step"])
            if step is not None:
                db.execute("UPDATE users SET totp_step = ?, fails = 0 WHERE id = ?", (step, row["user_id"]))
                db.execute("UPDATE devices SET verified = ?, fails = 0, expires = cookie_set + ? WHERE id = ?",
                           (now, SESSION_SECONDS, row["id"]))
                self._audit(db, now, "verify", who=who, peer=peer)
                return "ok", []
            self._audit(db, now, "code-wrong", who=who, peer=peer)
            paused = self._person_failed(db, row["user_id"], row["user_name"], row["user_fails"], now, peer)
            if row["fails"] + 1 < DEVICE_FAILS:
                db.execute("UPDATE devices SET fails = ? WHERE id = ?", (row["fails"] + 1, row["id"]))
            else:
                out = True
                ended = self._end(db, [row["id"]])
                self._audit(db, now, "device-out", who=who, peer=peer, detail=f"{DEVICE_FAILS} wrong codes in a row")
        if paused:
            self._say_paused(row["user_name"], peer)
        if out:
            log.warning("device %d of %s was signed out: %d wrong codes in a row on it (the last from %s)",
                        row["id"], row["user_name"], DEVICE_FAILS, peer or "?")
        return ("gone", ended) if out else ("wrong", [])

    def session_ends(self, device_id: int) -> float | None:
        row = self._one("SELECT verified FROM devices WHERE id = ?", device_id)
        return float(row["verified"]) + SESSION_CODE_SECONDS if row else None

    def devices(self, user_id: int | None = None) -> list[dict[str, Any]]:
        sql = ("SELECT d.id, d.user_id, u.name AS user_name, d.name, d.user_agent, d.created, d.last_used, d.expires "
               "FROM devices d JOIN users u ON u.id = d.user_id")
        if user_id is None:
            return self._all(sql + " ORDER BY d.user_id, d.id")
        return self._all(sql + " WHERE d.user_id = ? ORDER BY d.id", user_id)

    def _end(self, db: sqlite3.Connection, device_ids: list[int]) -> list[str]:
        ended = []
        for device_id in device_ids:
            row = db.execute("SELECT session_id FROM devices WHERE id = ?", (device_id,)).fetchone()
            if row is not None:
                db.execute("DELETE FROM devices WHERE id = ?", (device_id,))
                self.live.discard(row["session_id"])
                ended.append(row["session_id"])
        return ended

    def _end_all(self, db: sqlite3.Connection, user_id: int | None, now: float) -> list[str]:
        if user_id is None:
            ids = [row["id"] for row in db.execute("SELECT id FROM devices").fetchall()]
        else:
            ids = [row["id"] for row in db.execute("SELECT id FROM devices WHERE user_id = ?", (user_id,)).fetchall()]
        self._expire_links(db, user_id, now)
        return self._end(db, ids)

    def revoke(self, device_id: int, now: float, *, only_user: int | None = None, who: Who = None,
               peer: str = "cli", action: str = "revoke") -> list[str]:
        with self.tx() as db:
            row = db.execute("SELECT d.id, d.name, d.user_id, u.name AS user_name FROM devices d "
                             "JOIN users u ON u.id = d.user_id WHERE d.id = ?", (device_id,)).fetchone()
            if row is None or (only_user is not None and row["user_id"] != only_user):
                return []
            ended = self._end(db, [row["id"]])
            self._audit(db, now, action, who=who, peer=peer,
                        detail=f"device {row['id']} of {row['user_name']}: {row['name']}")
            return ended

    def logout_all(self, user_id: int | None, now: float, *, who: Who = None, peer: str = "cli") -> list[str]:
        with self.tx() as db:
            ended = self._end_all(db, user_id, now)
            self._audit(db, now, "logout-all", who=who, peer=peer,
                        detail=f"{len(ended)} devices" + (" of everybody" if user_id is None else ""))
            return ended

    def sweep(self, now: float) -> list[str]:
        aged = beyond = 0
        with self.tx() as db:
            if self._audit_pruned is None or not 0 <= now - self._audit_pruned < AUDIT_PRUNE_EVERY:
                self._audit_pruned = now
                aged = db.execute("DELETE FROM audit WHERE ts < ?", (now - AUDIT_KEEP_SECONDS,)).rowcount
                edge = db.execute("SELECT id FROM audit ORDER BY id DESC LIMIT 1 OFFSET ?", (AUDIT_KEEP_ROWS,)).fetchone()
                if edge is not None:
                    beyond = db.execute("DELETE FROM audit WHERE id <= ?", (edge["id"],)).rowcount
            expired = [row["id"] for row in db.execute("SELECT id FROM devices WHERE expires <= ?", (now,)).fetchall()]
            ended = self._end(db, expired)
            if ended:
                self._audit(db, now, "expired", peer="sweep",
                            detail=f"{len(ended)} sessions unused for {SESSION_SECONDS // 86400} days, or "
                                   f"{SESSION_CODE_SECONDS // 86400} days after their last code")
            db.execute("DELETE FROM links WHERE expires <= ?", (now - DEAD_LINK_KEPT,))
            alive = {row["session_id"] for row in db.execute("SELECT session_id FROM devices").fetchall()}
            vanished = self.live - alive
            self.live &= alive
        if aged or beyond:
            log.log(logging.WARNING if beyond else logging.INFO,
                    "the audit log was pruned: %d rows older than %d days, %d rows beyond the newest %d",
                    aged, AUDIT_KEEP_SECONDS // 86400, beyond, AUDIT_KEEP_ROWS)
        return ended + sorted(vanished)
