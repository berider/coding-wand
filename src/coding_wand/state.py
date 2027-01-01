from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Literal, Mapping, Sequence

from .clock import epoch_of, utc_now
from .keepalive import PROMPT as TICK_PROMPT


TerminalTurnStatus = Literal["done", "failed", "interrupted"]
TurnKind = Literal["task", "compact", "tick", "review", "command"]


class StateError(RuntimeError):
    pass


class StateConflict(StateError):
    pass


class InvalidTransition(StateError):
    pass


PLACES_NOT_FOR_WORKERS = 2


def worker_places(max_concurrent_turns: int) -> int:
    return max(1, max_concurrent_turns - PLACES_NOT_FOR_WORKERS)


def _command_list(text: Any) -> list[dict[str, Any]]:
    try:
        stored = json.loads(text)
    except (TypeError, ValueError):
        return []
    return [
        {"name": item["name"], "description": str(item.get("description") or ""), "hint": str(item.get("hint") or ""),
         **({"terminal": True} if item.get("terminal") is True else {})}
        for item in (stored if isinstance(stored, list) else [])
        if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"]
    ]


def _has_column(connection: sqlite3.Connection, table: str, column: str) -> bool:
    return any(row[1] == column for row in connection.execute(f"PRAGMA table_info({table})"))


LANGUAGE_DDL = """
CREATE TABLE IF NOT EXISTS language_prefs (
    scope TEXT PRIMARY KEY,
    language TEXT NOT NULL CHECK (language IN ('zh', 'en')),
    updated_at TEXT NOT NULL
);
"""

NATIVE_COMMANDS_DDL = """
CREATE TABLE IF NOT EXISTS native_commands (
    session_id TEXT PRIMARY KEY,
    backend TEXT NOT NULL,
    commands_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

COMPACTIONS_DDL = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS compactions (
    uuid TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    trigger TEXT NOT NULL,
    pre_tokens INTEGER,
    post_tokens INTEGER,
    at TEXT
);
CREATE INDEX IF NOT EXISTS compactions_session ON compactions(session_id);
"""


class _ClosingConnection(sqlite3.Connection):

    def __exit__(self, *exc: Any) -> Any:
        try:
            return super().__exit__(*exc)
        finally:
            self.close()


class StateStore:

    SCHEMA_VERSION = 28

    SESSION_FIELDS = frozenset(
        {
            "cli_session_id", "display_name", "model_override", "last_model", "status",
            "sync_cursor", "sync_marker", "last_effort", "effort_override",
            "context_used", "context_window", "context_at", "keepalive_on", "keepalive_hours",
            "keepalive_paused", "keepalive_misses", "keepalive_card", "keepalive_card_at", "autocompact", "permission_mode",
            "context_limit",
        }
    )
    TURN_FIELDS = frozenset(
        {"progress_message_id", "raw_log_path", "actual_model", "native_turn_id", "cost_usd",
         "cost_total_usd", "model_override", "cache_write_tokens", "cache_read_tokens", "cache_input_tokens",
         "account", "cli_build", "effort", "runtime"}
    )

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.path,
            timeout=30,
            isolation_level=None,
            factory=_ClosingConnection,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        connection.execute("PRAGMA journal_mode = WAL")
        return connection

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
            except Exception:
                connection.rollback()
                raise
            else:
                connection.commit()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version > self.SCHEMA_VERSION:
                raise StateError(
                    f"database schema {version} is newer than supported "
                    f"{self.SCHEMA_VERSION}"
                )
            if version == self.SCHEMA_VERSION:
                return
            if version == 1:
                connection.executescript(
                    """
                    BEGIN IMMEDIATE;
                    CREATE TABLE topic_bindings (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        stream_id INTEGER NOT NULL,
                        topic_key TEXT NOT NULL,
                        topic_display TEXT NOT NULL,
                        session_id TEXT NOT NULL REFERENCES sessions(id),
                        active INTEGER NOT NULL DEFAULT 1,
                        bound_at TEXT NOT NULL,
                        retired_at TEXT
                    );
                    CREATE UNIQUE INDEX one_active_session_per_topic
                        ON topic_bindings(stream_id, topic_key)
                        WHERE active = 1;
                    CREATE UNIQUE INDEX one_active_topic_per_session
                        ON topic_bindings(session_id) WHERE active = 1;
                    CREATE TABLE message_bindings (
                        message_id INTEGER PRIMARY KEY,
                        session_id TEXT NOT NULL REFERENCES sessions(id),
                        stream_id INTEGER NOT NULL,
                        topic_display TEXT NOT NULL,
                        bound_at TEXT NOT NULL
                    );
                    INSERT INTO topic_bindings (
                        stream_id, topic_key, topic_display,
                        session_id, bound_at
                    )
                    SELECT stream_id, lower(trim(current_topic)), current_topic,
                           id, updated_at
                    FROM sessions;
                    INSERT INTO message_bindings (
                        message_id, session_id, stream_id,
                        topic_display, bound_at
                    )
                    SELECT created_by_message_id, id, stream_id,
                           current_topic, created_at
                    FROM sessions;
                    ALTER TABLE sessions ADD COLUMN status TEXT NOT NULL DEFAULT 'active';
                    PRAGMA user_version = 2;
                    COMMIT;
                    """
                )
                version = 2
            if version == 2:
                connection.executescript(
                    """
                    BEGIN IMMEDIATE;
                    CREATE TABLE outbox (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        idempotency_key TEXT NOT NULL UNIQUE,
                        operation TEXT NOT NULL CHECK (
                            operation IN ('send_message', 'update_message', 'upload_file')
                        ),
                        payload_json TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'pending'
                            CHECK (status IN ('pending', 'sending', 'sent')),
                        attempts INTEGER NOT NULL DEFAULT 0,
                        available_at TEXT NOT NULL,
                        lease_owner TEXT,
                        lease_until TEXT,
                        external_message_id TEXT,
                        last_error TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        sent_at TEXT
                    );
                    CREATE INDEX outbox_ready
                        ON outbox(status, available_at, id);
                    PRAGMA user_version = 3;
                    COMMIT;
                    """
                )
                version = 3
            if version == 3:
                connection.executescript(
                    """
                    BEGIN IMMEDIATE;
                    CREATE TABLE listener_cursor (
                        id INTEGER PRIMARY KEY CHECK (id = 1),
                        queue_id TEXT,
                        last_event_id INTEGER,
                        last_message_id INTEGER,
                        updated_at TEXT NOT NULL
                    );
                    PRAGMA user_version = 4;
                    COMMIT;
                    """
                )
                version = 4
            if version == 4:
                connection.executescript(
                    """
                    BEGIN IMMEDIATE;
                    ALTER TABLE sessions ADD COLUMN display_name TEXT;
                    ALTER TABLE sessions ADD COLUMN model_override TEXT;
                    ALTER TABLE sessions ADD COLUMN last_model TEXT;
                    ALTER TABLE turns ADD COLUMN progress_message_id INTEGER;
                    ALTER TABLE turns ADD COLUMN raw_log_path TEXT;
                    ALTER TABLE turns ADD COLUMN actual_model TEXT;
                    CREATE TABLE turn_inputs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        turn_id TEXT NOT NULL REFERENCES turns(id),
                        source_message_id INTEGER NOT NULL UNIQUE,
                        text TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'reserved'
                            CHECK (status IN ('reserved', 'sent', 'failed')),
                        error TEXT,
                        created_at TEXT NOT NULL,
                        delivered_at TEXT
                    );
                    CREATE INDEX turn_inputs_turn ON turn_inputs(turn_id, id);
                    PRAGMA user_version = 5;
                    COMMIT;
                    """
                )
                version = 5
            if version == 5:
                connection.executescript(
                    """
                    BEGIN IMMEDIATE;
                    ALTER TABLE sessions ADD COLUMN sync_cursor TEXT;
                    ALTER TABLE sessions ADD COLUMN sync_marker TEXT;
                    CREATE TABLE attachments (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        session_id TEXT NOT NULL REFERENCES sessions(id),
                        message_id INTEGER NOT NULL,
                        original_name TEXT NOT NULL,
                        local_path TEXT NOT NULL UNIQUE,
                        size_bytes INTEGER NOT NULL,
                        consumed_by_turn TEXT,
                        created_at TEXT NOT NULL
                    );
                    CREATE INDEX attachments_pending
                        ON attachments(session_id, consumed_by_turn, id);
                    PRAGMA user_version = 6;
                    COMMIT;
                    """
                )
                version = 6
            if version == 6:
                connection.executescript(
                    """
                    BEGIN IMMEDIATE;
                    ALTER TABLE attachments ADD COLUMN remote_path TEXT;
                    ALTER TABLE attachments ADD COLUMN status TEXT NOT NULL DEFAULT 'pending';
                    ALTER TABLE attachments ADD COLUMN error TEXT;
                    PRAGMA user_version = 7;
                    COMMIT;
                    """
                )
                version = 7
            if version == 7:
                connection.executescript(
                    """
                    BEGIN IMMEDIATE;
                    ALTER TABLE sessions ADD COLUMN last_effort TEXT;
                    ALTER TABLE sessions ADD COLUMN context_used INTEGER;
                    ALTER TABLE sessions ADD COLUMN context_window INTEGER;
                    ALTER TABLE sessions ADD COLUMN context_at TEXT;
                    CREATE TABLE usage_windows (
                        name TEXT PRIMARY KEY,
                        utilization REAL NOT NULL,
                        resets_at INTEGER,
                        model TEXT,
                        observed_at TEXT NOT NULL
                    );
                    PRAGMA user_version = 8;
                    COMMIT;
                    """
                )
                version = 8
            if version == 8:
                connection.executescript(
                    """
                    BEGIN IMMEDIATE;
                    ALTER TABLE turns ADD COLUMN native_turn_id TEXT;
                    PRAGMA user_version = 9;
                    COMMIT;
                    """
                )
                version = 9
            if version == 9:
                connection.executescript(
                    """
                    BEGIN IMMEDIATE;
                    CREATE TABLE usage_windows_v10 (
                        account TEXT NOT NULL,
                        name TEXT NOT NULL,
                        utilization REAL NOT NULL,
                        resets_at INTEGER,
                        model TEXT,
                        observed_at TEXT NOT NULL,
                        PRIMARY KEY (account, name)
                    );
                    INSERT INTO usage_windows_v10 (account, name, utilization, resets_at, model, observed_at)
                        SELECT CASE WHEN name LIKE 'codex%' THEN 'codex' ELSE 'login' END,
                               name, utilization, resets_at, model, observed_at
                        FROM usage_windows;
                    DROP TABLE usage_windows;
                    ALTER TABLE usage_windows_v10 RENAME TO usage_windows;
                    PRAGMA user_version = 10;
                    COMMIT;
                    """
                )
                version = 10
            if version == 10:
                connection.executescript(COMPACTIONS_DDL + "PRAGMA user_version = 11;\nCOMMIT;\n")
                version = 11
            if version == 11:
                add = "" if _has_column(connection, "sessions", "effort_override") else (
                    "ALTER TABLE sessions ADD COLUMN effort_override TEXT;"
                )
                connection.executescript(
                    f"BEGIN IMMEDIATE;\n{add}\nPRAGMA user_version = 12;\nCOMMIT;\n"
                )
                version = 12
            if version == 12:
                adds = "\n".join(
                    f"ALTER TABLE sessions ADD COLUMN {column};"
                    for column in (
                        "keepalive_hours REAL",
                        "keepalive_at TEXT",
                        "keepalive_ticks INTEGER NOT NULL DEFAULT 0",
                        "keepalive_note TEXT",
                    )
                    if not _has_column(connection, "sessions", column.split()[0])
                )
                connection.executescript(
                    f"BEGIN IMMEDIATE;\n{adds}\nPRAGMA user_version = 13;\nCOMMIT;\n"
                )
                version = 13
            if version == 13:
                statements = [
                    f"ALTER TABLE sessions ADD COLUMN {column};"
                    for column in ("keepalive_off INTEGER NOT NULL DEFAULT 0",)
                    if not _has_column(connection, "sessions", column.split()[0])
                ]
                if not _has_column(connection, "turns", "cost_usd"):
                    statements.append("ALTER TABLE turns ADD COLUMN cost_usd REAL;")
                statements += [
                    f"ALTER TABLE sessions DROP COLUMN {column};"
                    for column in ("keepalive_at", "keepalive_ticks", "keepalive_note")
                    if _has_column(connection, "sessions", column)
                ]
                connection.executescript(
                    "BEGIN IMMEDIATE;\n" + "\n".join(statements)
                    + "\nPRAGMA user_version = 14;\nCOMMIT;\n"
                )
                version = 14
            if version == 14:
                statements = [
                    f"ALTER TABLE {table} ADD COLUMN {column};"
                    for table, column in (
                        ("sessions", "keepalive_on INTEGER NOT NULL DEFAULT 0"),
                        ("turns", "model_override TEXT"),
                    )
                    if not _has_column(connection, table, column.split()[0])
                ]
                if _has_column(connection, "sessions", "keepalive_off"):
                    statements.append(
                        "UPDATE sessions SET keepalive_on = 1 - keepalive_off;"
                    )
                    statements.append("ALTER TABLE sessions DROP COLUMN keepalive_off;")
                connection.executescript(
                    "BEGIN IMMEDIATE;\n" + "\n".join(statements)
                    + "\nPRAGMA user_version = 15;\nCOMMIT;\n"
                )
                version = 15
            if version == 15:
                adds = "\n".join(
                    f"ALTER TABLE sessions ADD COLUMN {column};"
                    for column in ("keepalive_paused TEXT", "keepalive_misses INTEGER NOT NULL DEFAULT 0")
                    if not _has_column(connection, "sessions", column.split()[0])
                )
                connection.executescript(
                    f"BEGIN IMMEDIATE;\n{adds}\nPRAGMA user_version = 16;\nCOMMIT;\n"
                )
                version = 16
            if version == 16:
                adds = ("ALTER TABLE turns ADD COLUMN cost_total_usd REAL;"
                        if not _has_column(connection, "turns", "cost_total_usd") else "")
                connection.executescript(
                    f"BEGIN IMMEDIATE;\n{adds}\nPRAGMA user_version = 17;\nCOMMIT;\n"
                )
                version = 17
            if version == 17:
                connection.executescript(
                    "BEGIN IMMEDIATE;\n" + LANGUAGE_DDL + "PRAGMA user_version = 18;\nCOMMIT;\n"
                )
                version = 18
            if version == 18:
                adds = ("ALTER TABLE turns ADD COLUMN cache_write_tokens INTEGER;"
                        if not _has_column(connection, "turns", "cache_write_tokens") else "")
                connection.executescript(
                    f"BEGIN IMMEDIATE;\n{adds}\nPRAGMA user_version = 19;\nCOMMIT;\n"
                )
                version = 19
            if version == 19:
                adds = "".join(
                    f"ALTER TABLE turns ADD COLUMN {column};"
                    for column in ("kind TEXT NOT NULL DEFAULT 'task'", "account TEXT", "cli_build TEXT", "effort TEXT")
                    if not _has_column(connection, "turns", column.split()[0])
                )
                tick = TICK_PROMPT.replace("'", "''")
                connection.executescript(
                    f"BEGIN IMMEDIATE;\n{adds}\n"
                    "UPDATE turns SET kind = 'compact' WHERE prompt = '/compact';\n"
                    f"UPDATE turns SET kind = 'tick' WHERE prompt = '{tick}';\n"
                    "PRAGMA user_version = 20;\nCOMMIT;\n"
                )
                version = 20
            if version == 20:
                adds = ("ALTER TABLE turns ADD COLUMN runtime TEXT;"
                        if not _has_column(connection, "turns", "runtime") else "")
                connection.executescript(
                    f"BEGIN IMMEDIATE;\n{adds}\nPRAGMA user_version = 21;\nCOMMIT;\n"
                )
                version = 21
            if version == 21:
                adds = "".join(
                    f"ALTER TABLE {table} ADD COLUMN {column};"
                    for table, column in (("sessions", "keepalive_card INTEGER"), ("sessions", "keepalive_card_at TEXT"),
                                          ("turns", "cache_read_tokens INTEGER"))
                    if not _has_column(connection, table, column.split()[0])
                )
                connection.executescript(
                    f"BEGIN IMMEDIATE;\n{adds}\nPRAGMA user_version = 22;\nCOMMIT;\n"
                )
                version = 22
            if version == 22:
                adds = ("ALTER TABLE sessions ADD COLUMN autocompact INTEGER;"
                        if not _has_column(connection, "sessions", "autocompact") else "")
                connection.executescript(
                    f"BEGIN IMMEDIATE;\n{adds}\nPRAGMA user_version = 23;\nCOMMIT;\n"
                )
                version = 23
            if version == 23:
                adds = ("ALTER TABLE sessions ADD COLUMN permission_mode TEXT;"
                        if not _has_column(connection, "sessions", "permission_mode") else "")
                connection.executescript(
                    f"BEGIN IMMEDIATE;\n{adds}\nPRAGMA user_version = 24;\nCOMMIT;\n"
                )
                version = 24
            if version == 24:
                columns = ", ".join(row[1] for row in connection.execute("PRAGMA table_info(sessions)"))
                connection.execute("PRAGMA foreign_keys = OFF")
                connection.executescript(
                    f"""
                    BEGIN IMMEDIATE;
                    CREATE TABLE sessions_v25 (
                        id TEXT PRIMARY KEY,
                        owner_user_id INTEGER NOT NULL,
                        stream_id INTEGER NOT NULL,
                        current_topic TEXT NOT NULL,
                        created_by_message_id INTEGER NOT NULL UNIQUE,
                        backend TEXT NOT NULL CHECK (backend IN ('claude', 'codex', 'antigravity')),
                        cli_session_id TEXT,
                        cwd TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'active'
                            CHECK (status IN ('active', 'stopped', 'blocked')),
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        display_name TEXT,
                        model_override TEXT,
                        last_model TEXT,
                        sync_cursor TEXT,
                        sync_marker TEXT,
                        last_effort TEXT,
                        effort_override TEXT,
                        context_used INTEGER,
                        context_window INTEGER,
                        context_at TEXT,
                        keepalive_on INTEGER NOT NULL DEFAULT 0,
                        keepalive_hours REAL,
                        keepalive_paused TEXT,
                        keepalive_misses INTEGER NOT NULL DEFAULT 0,
                        keepalive_card INTEGER,
                        keepalive_card_at TEXT,
                        autocompact INTEGER,
                        permission_mode TEXT,
                        context_limit INTEGER   -- v27's column: a store rewound from a newer schema carries it
                    );
                    INSERT INTO sessions_v25 ({columns}) SELECT {columns} FROM sessions;
                    DROP TABLE sessions;
                    ALTER TABLE sessions_v25 RENAME TO sessions;
                    PRAGMA user_version = 25;
                    """
                )
                orphans = [row for row in connection.execute("PRAGMA foreign_key_check") if row[2] == "sessions"]
                if orphans:
                    connection.execute("ROLLBACK")
                    connection.execute("PRAGMA foreign_keys = ON")
                    raise StateError(
                        f"rebuilding sessions would orphan {len(orphans)} rows; database left at schema 24"
                    )
                connection.execute("COMMIT")
                connection.execute("PRAGMA foreign_keys = ON")
                version = 25
            if version == 25:
                adds = ("ALTER TABLE turns ADD COLUMN cache_input_tokens INTEGER;"
                        if not _has_column(connection, "turns", "cache_input_tokens") else "")
                connection.executescript(
                    f"BEGIN IMMEDIATE;\n{adds}\nPRAGMA user_version = 26;\nCOMMIT;\n"
                )
                version = 26
            if version == 26:
                adds = ("ALTER TABLE sessions ADD COLUMN context_limit INTEGER;"
                        if not _has_column(connection, "sessions", "context_limit") else "")
                connection.executescript(
                    f"BEGIN IMMEDIATE;\n{adds}\nPRAGMA user_version = 27;\nCOMMIT;\n"
                )
                version = 27
            if version == 27:
                connection.executescript(
                    "BEGIN IMMEDIATE;\n" + NATIVE_COMMANDS_DDL + "PRAGMA user_version = 28;\nCOMMIT;\n"
                )
                return
            connection.executescript(
                """
                BEGIN IMMEDIATE;
                CREATE TABLE sessions (
                    id TEXT PRIMARY KEY,
                    owner_user_id INTEGER NOT NULL,
                    stream_id INTEGER NOT NULL,
                    current_topic TEXT NOT NULL,
                    created_by_message_id INTEGER NOT NULL UNIQUE,
                    backend TEXT NOT NULL CHECK (backend IN ('claude', 'codex', 'antigravity')),
                    cli_session_id TEXT,
                    cwd TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active'
                        CHECK (status IN ('active', 'stopped', 'blocked')),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    display_name TEXT,
                    model_override TEXT,
                    last_model TEXT,
                    sync_cursor TEXT,
                    sync_marker TEXT,
                    last_effort TEXT,
                    effort_override TEXT,
                    context_used INTEGER,
                    context_window INTEGER,
                    context_at TEXT,
                    keepalive_on INTEGER NOT NULL DEFAULT 0,
                    keepalive_hours REAL,
                    keepalive_paused TEXT,
                    keepalive_misses INTEGER NOT NULL DEFAULT 0,
                    keepalive_card INTEGER,
                    keepalive_card_at TEXT,
                    autocompact INTEGER,
                    permission_mode TEXT,
                    context_limit INTEGER
                );

                CREATE TABLE turns (
                    queue_order INTEGER PRIMARY KEY AUTOINCREMENT,
                    id TEXT NOT NULL UNIQUE,
                    session_id TEXT NOT NULL REFERENCES sessions(id),
                    source_message_id INTEGER NOT NULL UNIQUE,
                    prompt TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued'
                        CHECK (status IN (
                            'queued', 'running', 'done', 'failed', 'interrupted'
                        )),
                    final_text TEXT,
                    error TEXT,
                    queued_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    progress_message_id INTEGER,
                    raw_log_path TEXT,
                    actual_model TEXT,
                    native_turn_id TEXT,
                    cost_usd REAL,
                    cost_total_usd REAL,
                    model_override TEXT,
                    cache_write_tokens INTEGER,
                    cache_read_tokens INTEGER,
                    cache_input_tokens INTEGER,
                    kind TEXT NOT NULL DEFAULT 'task',
                    account TEXT,
                    cli_build TEXT,
                    effort TEXT,
                    runtime TEXT
                );
                CREATE TABLE turn_inputs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    turn_id TEXT NOT NULL REFERENCES turns(id),
                    source_message_id INTEGER NOT NULL UNIQUE,
                    text TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'reserved'
                        CHECK (status IN ('reserved', 'sent', 'failed')),
                    error TEXT,
                    created_at TEXT NOT NULL,
                    delivered_at TEXT
                );
                CREATE INDEX turn_inputs_turn ON turn_inputs(turn_id, id);
                CREATE UNIQUE INDEX one_running_turn_per_session
                    ON turns(session_id) WHERE status = 'running';
                CREATE INDEX turns_status_order
                    ON turns(status, queue_order);

                CREATE TABLE inbound_events (
                    event_id TEXT PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    message_id INTEGER,
                    status TEXT NOT NULL DEFAULT 'reserved'
                        CHECK (status IN ('reserved', 'processed', 'failed')),
                    error TEXT,
                    received_at TEXT NOT NULL,
                    finished_at TEXT
                );
                CREATE TABLE topic_bindings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    stream_id INTEGER NOT NULL,
                    topic_key TEXT NOT NULL,
                    topic_display TEXT NOT NULL,
                    session_id TEXT NOT NULL REFERENCES sessions(id),
                    active INTEGER NOT NULL DEFAULT 1,
                    bound_at TEXT NOT NULL,
                    retired_at TEXT
                );
                CREATE UNIQUE INDEX one_active_session_per_topic
                    ON topic_bindings(stream_id, topic_key)
                    WHERE active = 1;
                CREATE UNIQUE INDEX one_active_topic_per_session
                    ON topic_bindings(session_id) WHERE active = 1;

                CREATE TABLE message_bindings (
                    message_id INTEGER PRIMARY KEY,
                    session_id TEXT NOT NULL REFERENCES sessions(id),
                    stream_id INTEGER NOT NULL,
                    topic_display TEXT NOT NULL,
                    bound_at TEXT NOT NULL
                );

                CREATE TABLE outbox (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    operation TEXT NOT NULL CHECK (
                        operation IN ('send_message', 'update_message', 'upload_file')
                    ),
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'sending', 'sent')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    available_at TEXT NOT NULL,
                    lease_owner TEXT,
                    lease_until TEXT,
                    external_message_id TEXT,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    sent_at TEXT
                );
                CREATE INDEX outbox_ready
                    ON outbox(status, available_at, id);

                CREATE TABLE attachments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL REFERENCES sessions(id),
                    message_id INTEGER NOT NULL,
                    original_name TEXT NOT NULL,
                    local_path TEXT NOT NULL UNIQUE,
                    size_bytes INTEGER NOT NULL,
                    consumed_by_turn TEXT,
                    created_at TEXT NOT NULL,
                    remote_path TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    error TEXT
                );
                CREATE INDEX attachments_pending
                    ON attachments(session_id, consumed_by_turn, id);

                CREATE TABLE listener_cursor (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    queue_id TEXT,
                    last_event_id INTEGER,
                    last_message_id INTEGER,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE usage_windows (
                    account TEXT NOT NULL,
                    name TEXT NOT NULL,
                    utilization REAL NOT NULL,
                    resets_at INTEGER,
                    model TEXT,
                    observed_at TEXT NOT NULL,
                    PRIMARY KEY (account, name)
                );

                CREATE TABLE compactions (
                    uuid TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    trigger TEXT NOT NULL,
                    pre_tokens INTEGER,
                    post_tokens INTEGER,
                    at TEXT
                );
                CREATE INDEX compactions_session ON compactions(session_id);
                """
                + LANGUAGE_DDL + NATIVE_COMMANDS_DDL + "PRAGMA user_version = 28;\nCOMMIT;\n"
            )

    @staticmethod
    def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row is not None else None

    @staticmethod
    def _topic(topic: str) -> tuple[str, str]:
        display = topic.strip()
        if not display:
            raise ValueError("topic must not be empty")
        return display, display.casefold()


    def create_session(
        self,
        *,
        owner_user_id: int,
        stream_id: int,
        topic: str,
        created_by_message_id: int,
        backend: Literal["claude", "codex", "antigravity"],
        cwd: str,
        cli_session_id: str | None = None,
        display_name: str | None = None,
    ) -> dict[str, Any]:
        topic, topic_key = self._topic(topic)
        session_id = uuid.uuid4().hex
        now = utc_now()
        with self.transaction() as connection:
            existing = connection.execute(
                "SELECT * FROM sessions WHERE created_by_message_id = ?",
                (created_by_message_id,),
            ).fetchone()
            if existing is not None:
                values = dict(existing)
                expected = {
                    "owner_user_id": owner_user_id,
                    "backend": backend,
                    "cwd": cwd,
                }
                if any(values[key] != value for key, value in expected.items()):
                    raise StateConflict(
                        "creation message is already bound to different session data"
                    )
                return values
            occupied = connection.execute(
                """
                SELECT session_id FROM topic_bindings
                WHERE stream_id = ? AND topic_key = ? AND active = 1
                """,
                (stream_id, topic_key),
            ).fetchone()
            if occupied is not None:
                raise StateConflict("topic is already bound to another session")
            connection.execute(
                """
                INSERT INTO sessions (
                    id, owner_user_id, stream_id, current_topic,
                    created_by_message_id, backend, cwd, created_at, updated_at,
                    cli_session_id, display_name
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    owner_user_id,
                    stream_id,
                    topic,
                    created_by_message_id,
                    backend,
                    cwd,
                    now,
                    now,
                    cli_session_id,
                    display_name or topic,
                ),
            )
            connection.execute(
                """
                INSERT INTO topic_bindings (
                    stream_id, topic_key, topic_display, session_id, bound_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (stream_id, topic_key, topic, session_id, now),
            )
            connection.execute(
                """INSERT INTO message_bindings
                   (message_id, session_id, stream_id, topic_display, bound_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (created_by_message_id, session_id, stream_id, topic, now),
            )
            row = connection.execute(
                "SELECT * FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
            assert row is not None
            return dict(row)

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            return self._row(
                connection.execute(
                    "SELECT * FROM sessions WHERE id = ?", (session_id,)
                ).fetchone()
            )
    def resolve_session(
        self,
        *,
        stream_id: int,
        topic: str,
        message_id: int | None = None,
    ) -> dict[str, Any] | None:
        _, topic_key = self._topic(topic)
        with self.connect() as connection:
            if message_id is not None:
                row = connection.execute(
                    """
                    SELECT sessions.*
                    FROM message_bindings
                    JOIN sessions ON sessions.id = message_bindings.session_id
                    WHERE message_bindings.message_id = ? AND sessions.status = 'active'
                    """,
                    (message_id,),
                ).fetchone()
                if row is not None:
                    return dict(row)
            return self._row(
                connection.execute(
                    """
                    SELECT sessions.*
                    FROM topic_bindings
                    JOIN sessions ON sessions.id = topic_bindings.session_id
                    WHERE topic_bindings.stream_id = ?
                      AND topic_bindings.topic_key = ?
                      AND topic_bindings.active = 1
                    """,
                    (stream_id, topic_key),
                ).fetchone()
            )

    def _update_columns(
        self,
        table: str,
        key_column: str,
        key: str,
        allowed: frozenset[str],
        fields: dict[str, Any],
    ) -> None:
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"cannot update {table} columns: {sorted(unknown)}")
        if not fields:
            return
        assignments = ", ".join(f"{name} = ?" for name in fields)
        values = list(fields.values())
        if table == "sessions":
            assignments += ", updated_at = ?"
            values.append(utc_now())
        with self.transaction() as connection:
            updated = connection.execute(
                f"UPDATE {table} SET {assignments} WHERE {key_column} = ?",
                (*values, key),
            )
            if updated.rowcount != 1:
                raise StateError(f"unknown {table} row: {key}")

    def update_session(self, session_id: str, **fields: Any) -> None:
        self._update_columns("sessions", "id", session_id, self.SESSION_FIELDS, fields)

    def update_session_if_unchanged(
        self, session_id: str, *, cli_session_id: str | None, **fields: Any
    ) -> bool:
        unknown = set(fields) - self.SESSION_FIELDS
        if unknown:
            raise ValueError(f"cannot update sessions columns: {sorted(unknown)}")
        if not fields:
            return True
        assignments = ", ".join(f"{name} = ?" for name in fields) + ", updated_at = ?"
        values = [*fields.values(), utc_now()]
        clause = "cli_session_id IS ?" if cli_session_id is None else "cli_session_id = ?"
        with self.transaction() as connection:
            updated = connection.execute(
                f"UPDATE sessions SET {assignments} WHERE id = ? AND {clause}",
                (*values, session_id, cli_session_id),
            )
        return updated.rowcount == 1

    def update_turn(self, turn_id: str, **fields: Any) -> None:
        self._update_columns("turns", "id", turn_id, self.TURN_FIELDS, fields)

    def session_for_message(self, message_id: int) -> dict[str, Any] | None:
        with self.connect() as connection:
            return self._row(
                connection.execute(
                    """
                    SELECT sessions.*
                    FROM message_bindings
                    JOIN sessions ON sessions.id = message_bindings.session_id
                    WHERE message_bindings.message_id = ? AND sessions.status = 'active'
                    """,
                    (message_id,),
                ).fetchone()
            )

    def bind_message(
        self,
        *,
        session_id: str,
        message_id: int,
        stream_id: int,
        topic: str,
    ) -> None:
        topic, _ = self._topic(topic)
        with self.transaction() as connection:
            existing = connection.execute(
                "SELECT * FROM message_bindings WHERE message_id = ?",
                (message_id,),
            ).fetchone()
            if existing is not None:
                if existing["session_id"] != session_id:
                    raise StateConflict(
                        "message is already bound to another session"
                    )
                connection.execute(
                    """
                    UPDATE message_bindings
                    SET stream_id = ?, topic_display = ?
                    WHERE message_id = ?
                    """,
                    (stream_id, topic, message_id),
                )
                return
            connection.execute(
                """INSERT INTO message_bindings
                   (message_id, session_id, stream_id, topic_display, bound_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (message_id, session_id, stream_id, topic, utc_now()),
            )

    def rebind_session_topic(
        self, *, session_id: str, stream_id: int, topic: str
    ) -> None:
        topic, topic_key = self._topic(topic)
        now = utc_now()
        with self.transaction() as connection:
            session = connection.execute(
                "SELECT id FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
            if session is None:
                raise StateError(f"unknown session: {session_id}")
            occupied = connection.execute(
                """SELECT session_id FROM topic_bindings
                   WHERE stream_id = ? AND topic_key = ? AND active = 1""",
                (stream_id, topic_key),
            ).fetchone()
            if occupied is not None and occupied["session_id"] != session_id:
                raise StateConflict("topic is already bound to another session")
            connection.execute(
                """UPDATE topic_bindings
                   SET active = 0, retired_at = ?
                   WHERE session_id = ? AND active = 1
                     AND NOT (stream_id = ? AND topic_key = ?)""",
                (now, session_id, stream_id, topic_key),
            )
            if occupied is None:
                connection.execute(
                    """INSERT INTO topic_bindings
                       (stream_id, topic_key, topic_display, session_id, bound_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (stream_id, topic_key, topic, session_id, now),
                )
            else:
                connection.execute(
                    """UPDATE topic_bindings
                       SET topic_display = ?
                       WHERE stream_id = ? AND topic_key = ? AND active = 1""",
                    (topic, stream_id, topic_key),
                )
            connection.execute(
                """UPDATE sessions
                   SET stream_id = ?, current_topic = ?, updated_at = ?
                   WHERE id = ?""",
                (stream_id, topic, now, session_id),
            )


    def enqueue_turn(
        self,
        *,
        session_id: str,
        source_message_id: int,
        prompt: str,
        model_override: str | None = None,
        kind: TurnKind = "task",
        attachments: Sequence[dict[str, Any]] = (),
    ) -> tuple[dict[str, Any], bool]:
        if not prompt.strip():
            raise ValueError("prompt must not be empty")
        turn_id = uuid.uuid4().hex
        now = utc_now()
        with self.transaction() as connection:
            existing = connection.execute(
                "SELECT * FROM turns WHERE source_message_id = ?",
                (source_message_id,),
            ).fetchone()
            if existing is not None:
                values = dict(existing)
                if values["session_id"] != session_id or values["prompt"] != prompt:
                    raise StateConflict(
                        "source message is already bound to different turn data"
                    )
                return values, False
            connection.execute(
                """
                INSERT INTO turns (
                    id, session_id, source_message_id, prompt, queued_at, model_override, kind
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (turn_id, session_id, source_message_id, prompt, now, model_override, kind),
            )
            self._insert_attachments(connection, attachments)
            row = connection.execute(
                "SELECT * FROM turns WHERE id = ?", (turn_id,)
            ).fetchone()
            assert row is not None
            return dict(row), True

    def claim_next_turn(
        self, max_concurrent_turns: int, *, except_sessions: Sequence[str] = (),
        worker_sessions: Iterable[str] = (),
    ) -> dict[str, Any] | None:
        if not 1 <= max_concurrent_turns <= 8:
            raise ValueError("max_concurrent_turns must be between 1 and 8")
        held = tuple(str(session_id) for session_id in except_sessions)
        skip = f"AND candidate.session_id NOT IN ({','.join('?' * len(held))})" if held else ""
        workers = frozenset(str(session_id) for session_id in worker_sessions)
        with self.transaction() as connection:
            running = [
                str(row[0]) for row in connection.execute(
                    "SELECT session_id FROM turns WHERE status = 'running' AND kind <> 'tick'"
                )
            ]
            full = len(running) >= max_concurrent_turns

            def first(blocked: bool, among: str = "", sessions: tuple[str, ...] = ()) -> sqlite3.Row | None:
                return connection.execute(
                    """
                    SELECT candidate.*
                    FROM turns AS candidate
                    WHERE candidate.status = 'queued'
                      AND (? = 0 OR candidate.kind = 'tick')
                      AND NOT EXISTS (
                          SELECT 1
                          FROM turns AS active
                          WHERE active.session_id = candidate.session_id
                            AND active.status = 'running'
                      )
                    """ + skip + among + """
                    ORDER BY candidate.queue_order
                    LIMIT 1
                    """,
                    (int(blocked), *held, *sessions),
                ).fetchone()

            waiting = tuple(sorted(workers.intersection(
                str(row[0]) for row in connection.execute("SELECT DISTINCT session_id FROM turns WHERE status = 'queued'")
            ))) if workers else ()
            if not waiting:
                row = first(full)
            else:
                marks = ",".join("?" * len(waiting))
                row = first(full, f" AND candidate.session_id NOT IN ({marks})", waiting)
                if row is None:
                    share_taken = sum(1 for session_id in running if session_id in workers) >= worker_places(max_concurrent_turns)
                    row = first(full or share_taken, f" AND candidate.session_id IN ({marks})", waiting)
            if row is None:
                return None
            now = utc_now()
            updated = connection.execute(
                """
                UPDATE turns
                SET status = 'running', started_at = ?
                WHERE id = ? AND status = 'queued'
                """,
                (now, row["id"]),
            )
            if updated.rowcount != 1:
                raise InvalidTransition("queued turn could not be claimed")
            return self._row(
                connection.execute(
                    "SELECT * FROM turns WHERE id = ?", (row["id"],)
                ).fetchone()
            )

    def finish_turn(
        self,
        turn_id: str,
        status: TerminalTurnStatus,
        *,
        final_text: str | None = None,
        error: str | None = None,
    ) -> None:
        if status not in ("done", "failed", "interrupted"):
            raise ValueError("invalid terminal turn status")
        with self.transaction() as connection:
            updated = connection.execute(
                """
                UPDATE turns
                SET status = ?, final_text = ?, error = ?, finished_at = ?
                WHERE id = ? AND status = 'running'
                """,
                (status, final_text, error, utc_now(), turn_id),
            )
            if updated.rowcount != 1:
                raise InvalidTransition("only a running turn can be finished")

    def recover_running_turns(
        self, reason: str = "bot restarted while turn was running"
    ) -> tuple[str, ...]:
        with self.transaction() as connection:
            rows = connection.execute(
                "SELECT id FROM turns WHERE status = 'running' ORDER BY queue_order"
            ).fetchall()
            ids = tuple(str(row["id"]) for row in rows)
            if ids:
                connection.execute(
                    """
                    UPDATE turns
                    SET status = 'interrupted', error = ?, finished_at = ?
                    WHERE status = 'running'
                    """,
                    (reason, utc_now()),
                )
            return ids

    def get_turn(self, turn_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            return self._row(
                connection.execute(
                    "SELECT * FROM turns WHERE id = ?", (turn_id,)
                ).fetchone()
            )

    def reserve_turn_input(
        self, *, turn_id: str, source_message_id: int, text: str
    ) -> tuple[dict[str, Any], bool]:
        if not text.strip():
            raise ValueError("turn input must not be empty")
        with self.transaction() as connection:
            existing = connection.execute(
                "SELECT * FROM turn_inputs WHERE source_message_id = ?",
                (source_message_id,),
            ).fetchone()
            if existing is not None:
                return dict(existing), False
            connection.execute(
                """INSERT INTO turn_inputs (turn_id, source_message_id, text, created_at)
                   VALUES (?, ?, ?, ?)""",
                (turn_id, source_message_id, text, utc_now()),
            )
            row = connection.execute(
                "SELECT * FROM turn_inputs WHERE source_message_id = ?",
                (source_message_id,),
            ).fetchone()
            assert row is not None
            return dict(row), True

    def merge_into_queued_turn(
        self, *, turn_id: str, source_message_id: int, text: str,
        attachments: Sequence[dict[str, Any]] = (),
    ) -> tuple[dict[str, Any], bool] | None:
        if not text.strip():
            raise ValueError("turn input must not be empty")
        with self.transaction() as connection:
            existing = connection.execute(
                "SELECT * FROM turn_inputs WHERE source_message_id = ?", (source_message_id,)
            ).fetchone()
            if existing is not None:
                return dict(existing), False
            if connection.execute(
                "SELECT 1 FROM turns WHERE source_message_id = ?", (source_message_id,)
            ).fetchone() is not None:
                return None
            updated = connection.execute(
                "UPDATE turns SET prompt = prompt || ? WHERE id = ? AND status = 'queued'",
                ("\n\n" + text, turn_id),
            )
            if updated.rowcount != 1:
                return None
            self._insert_attachments(connection, attachments)
            now = utc_now()
            connection.execute(
                """INSERT INTO turn_inputs (turn_id, source_message_id, text, status, created_at, delivered_at)
                   VALUES (?, ?, ?, 'sent', ?, ?)""",
                (turn_id, source_message_id, text, now, now),
            )
            row = connection.execute(
                "SELECT * FROM turn_inputs WHERE source_message_id = ?", (source_message_id,)
            ).fetchone()
            assert row is not None
            return dict(row), True

    def append_to_queued_turn(self, turn_id: str, text: str) -> bool:
        if not text.strip():
            raise ValueError("text must not be empty")
        with self.transaction() as connection:
            updated = connection.execute(
                "UPDATE turns SET prompt = prompt || ? WHERE id = ? AND status = 'queued'",
                ("\n\n" + text, turn_id),
            )
            return updated.rowcount == 1

    def turn_inputs_for(self, turn_id: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT * FROM turn_inputs WHERE turn_id = ? AND status != 'failed' ORDER BY id", (turn_id,)
            )]

    def last_word(self, session_id: str) -> int | None:
        with self.connect() as connection:
            row = connection.execute(
                """SELECT max(message_id) FROM inbound_events WHERE event_type = 'message' AND message_id IN (
                       SELECT source_message_id FROM turns WHERE session_id = ?
                       UNION SELECT input.source_message_id FROM turn_inputs input JOIN turns ON turns.id = input.turn_id
                             WHERE turns.session_id = ?)""",
                (session_id, session_id),
            ).fetchone()
        return int(row[0]) if row and row[0] is not None else None

    def turn_input_status(self, input_id: int) -> str | None:
        with self.connect() as connection:
            row = connection.execute("SELECT status FROM turn_inputs WHERE id = ?", (input_id,)).fetchone()
        return str(row[0]) if row else None

    def finish_turn_input(self, input_id: int, *, error: str | None = None) -> None:
        status = "failed" if error else "sent"
        with self.transaction() as connection:
            updated = connection.execute(
                """UPDATE turn_inputs
                   SET status = ?, error = ?, delivered_at = ?
                   WHERE id = ? AND status = 'reserved'""",
                (status, error, utc_now(), input_id),
            )
            if updated.rowcount != 1:
                raise InvalidTransition("only a reserved turn input can be finished")

    def session_for_cli_id(self, cli_session_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            return self._row(
                connection.execute(
                    "SELECT * FROM sessions WHERE cli_session_id = ? AND status = 'active'",
                    (cli_session_id,),
                ).fetchone()
            )

    def list_sync_sessions(self) -> list[dict[str, Any]]:
        with self.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    """SELECT * FROM sessions
                       WHERE status = 'active' AND cli_session_id IS NOT NULL
                       ORDER BY updated_at"""
                )
            ]

    _KEEPALIVE_ANCHORS = """
        SELECT sessions.*,
               COALESCE(anchor.finished_at, anchor.started_at, anchor.queued_at) AS last_turn_at,
               anchor.started_at AS last_turn_started,
               anchor.actual_model AS last_turn_model,
               anchor.account AS last_turn_account,
               anchor.cli_build AS last_turn_cli,
               anchor.effort AS last_turn_effort,
               anchor.runtime AS last_turn_runtime,
               anchor.queue_order AS last_turn_order,
               (EXISTS (SELECT 1 FROM turns AS later
                         WHERE later.session_id = sessions.id AND later.kind = 'compact'
                           AND later.status = 'done' AND later.queue_order > anchor.queue_order)
                OR EXISTS (SELECT 1 FROM compactions AS native
                            WHERE native.session_id = sessions.id
                              AND native.at > COALESCE(anchor.finished_at, anchor.started_at))
               ) AS compacted_since,
               (SELECT MAX(queued_at)
                  FROM turns WHERE turns.session_id = sessions.id
                   AND turns.kind <> 'tick') AS last_prompt_at
        FROM sessions
        LEFT JOIN turns AS anchor ON anchor.id = (
            SELECT id FROM turns WHERE turns.session_id = sessions.id
               AND turns.status = 'done' AND turns.actual_model IS NOT NULL
               AND turns.kind NOT IN ('compact', 'review')
             ORDER BY COALESCE(finished_at, started_at, queued_at) DESC
             LIMIT 1)
    """

    def keepalive_sessions(self) -> list[dict[str, Any]]:
        with self.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    self._KEEPALIVE_ANCHORS
                    + " WHERE sessions.status = 'active' AND keepalive_on = 1"
                    + " AND keepalive_paused IS NULL AND cli_session_id IS NOT NULL"
                    + " ORDER BY sessions.id"
                )
            ]

    def keepalive_view(self, session_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            return self._row(
                connection.execute(
                    self._KEEPALIVE_ANCHORS + " WHERE sessions.id = ?", (session_id,)
                ).fetchone()
            )

    def turns_after(self, session_id: str, queue_order: int | None) -> list[dict[str, Any]]:
        with self.connect() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT * FROM turns WHERE session_id = ? AND queue_order > ? ORDER BY queue_order",
                (session_id, int(queue_order or 0)),
            )]

    def last_cost_total(self, session_id: str, *, before_turn: str) -> float | None:
        with self.connect() as connection:
            row = connection.execute(
                """SELECT t.cost_total_usd FROM turns t
                   WHERE t.session_id = ? AND t.id != ? AND t.cost_total_usd IS NOT NULL
                   ORDER BY t.queue_order DESC LIMIT 1""",
                (session_id, before_turn),
            ).fetchone()
        return float(row[0]) if row and row[0] is not None else None

    def keepalive_totals(self, session_id: str) -> tuple[int, float]:
        with self.connect() as connection:
            row = connection.execute(
                """SELECT COUNT(*), COALESCE(SUM(cost_usd), 0) FROM turns
                   WHERE session_id = ? AND kind = 'tick' AND status = 'done'
                     AND actual_model IS NOT NULL""",
                (session_id,),
            ).fetchone()
        return (int(row[0]), float(row[1])) if row else (0, 0.0)


    @classmethod
    def _topic_scope(cls, stream_id: int, topic: str) -> str:
        return f"topic:{int(stream_id)}:{topic.strip().casefold()}"

    def set_language(
        self, language: str, *, session_id: str | None = None,
        stream_id: int | None = None, topic: str | None = None,
    ) -> None:
        scope = f"session:{session_id}" if session_id else self._topic_scope(int(stream_id or 0), topic or "")
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO language_prefs (scope, language, updated_at) VALUES (?, ?, ?)
                   ON CONFLICT(scope) DO UPDATE SET language = excluded.language, updated_at = excluded.updated_at""",
                (scope, language, utc_now()),
            )

    def _language_of(self, *scopes: str) -> str | None:
        with self.connect() as connection:
            for scope in scopes:
                row = connection.execute("SELECT language FROM language_prefs WHERE scope = ?", (scope,)).fetchone()
                if row is not None:
                    return str(row[0])
        return None

    def session_language(self, session: Mapping[str, Any] | None) -> str | None:
        if not session:
            return None
        return self._language_of(
            f"session:{session['id']}",
            self._topic_scope(int(session["stream_id"]), str(session.get("current_topic") or "")),
        )

    def topic_language(self, stream_id: int, topic: str) -> str | None:
        session = self.resolve_session(stream_id=stream_id, topic=topic) if topic.strip() else None
        if session is not None:
            return self.session_language(session)
        return self._language_of(self._topic_scope(stream_id, topic))

    def card_ticks(self, session_id: str, since: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    """SELECT id, status, queued_at, started_at, finished_at, cost_usd, cache_read_tokens,
                              cache_write_tokens, cache_input_tokens, actual_model, final_text, error
                       FROM turns WHERE session_id = ? AND kind = 'tick' AND queued_at >= ?
                       ORDER BY queue_order""",
                    (session_id, since),
                )
            ]

    def keepalive_streak(
        self, session_id: str
    ) -> tuple[int, float, str | None, str | None, int, int]:
        with self.connect() as connection:
            row = connection.execute(
                """SELECT COUNT(*), COALESCE(SUM(cost_usd), 0),
                          COALESCE((
                              SELECT finished_at FROM turns
                              WHERE session_id = :sid AND kind <> 'tick' AND started_at IS NOT NULL
                              ORDER BY queue_order DESC LIMIT 1
                          ), MIN(started_at)),
                          MAX(finished_at),
                          COALESCE(SUM(cache_write_tokens), 0),
                          COALESCE(SUM(cache_write_tokens IS NULL), 0) FROM turns
                   WHERE session_id = :sid AND kind = 'tick' AND status = 'done'
                     AND actual_model IS NOT NULL
                     AND queue_order > COALESCE((
                         SELECT MAX(queue_order) FROM turns
                         WHERE session_id = :sid AND kind <> 'tick' AND started_at IS NOT NULL
                     ), 0)""",
                {"sid": session_id},
            ).fetchone()
        return (int(row[0]), float(row[1]), row[2], row[3], int(row[4]), int(row[5])) if row else (0, 0.0, None, None, 0, 0)

    @staticmethod
    def _insert_attachments(connection: sqlite3.Connection, attachments: Sequence[dict[str, Any]]) -> None:
        now = utc_now()
        for row in attachments:
            connection.execute(
                """INSERT OR IGNORE INTO attachments
                   (session_id, message_id, original_name, local_path, size_bytes, created_at,
                    remote_path, status)
                   VALUES (?, ?, ?, ?, 0, ?, ?, 'pending')""",
                (row["session_id"], row["message_id"], row["original_name"], row["local_path"],
                 now, row.get("remote_path")),
            )

    def add_attachment(
        self,
        *,
        session_id: str,
        message_id: int,
        original_name: str,
        local_path: str,
        size_bytes: int = 0,
        remote_path: str | None = None,
        status: str = "pending",
    ) -> dict[str, Any]:
        with self.transaction() as connection:
            existing = connection.execute(
                "SELECT * FROM attachments WHERE local_path = ?", (local_path,)
            ).fetchone()
            if existing is not None:
                return dict(existing)
            connection.execute(
                """INSERT INTO attachments
                   (session_id, message_id, original_name, local_path, size_bytes, created_at,
                    remote_path, status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    session_id, message_id, original_name, local_path, size_bytes, utc_now(),
                    remote_path, status,
                ),
            )
            row = connection.execute(
                "SELECT * FROM attachments WHERE local_path = ?", (local_path,)
            ).fetchone()
            assert row is not None
            return dict(row)

    def close_session(self, session_id: str) -> dict[str, Any] | None:
        now = utc_now()
        with self.transaction() as connection:
            running = self._row(
                connection.execute(
                    "SELECT * FROM turns WHERE session_id = ? AND status = 'running'", (session_id,)
                ).fetchone()
            )
            connection.execute(
                """UPDATE turns SET status = 'interrupted', error = 'session closed', finished_at = ?
                   WHERE session_id = ? AND status = 'queued'""",
                (now, session_id),
            )
            connection.execute(
                "UPDATE topic_bindings SET active = 0, retired_at = ? WHERE session_id = ? AND active = 1",
                (now, session_id),
            )
            connection.execute(
                "UPDATE sessions SET status = 'stopped', updated_at = ? WHERE id = ?", (now, session_id)
            )
        return running

    def cancel_queued_turns(self, session_id: str) -> list[dict[str, Any]]:
        now = utc_now()
        with self.transaction() as connection:
            rows = [
                self._row(row)
                for row in connection.execute(
                    "SELECT * FROM turns WHERE session_id = ? AND status = 'queued' ORDER BY rowid",
                    (session_id,),
                ).fetchall()
            ]
            connection.execute(
                """UPDATE turns SET status = 'interrupted', error = 'cancelled by /stop', finished_at = ?
                   WHERE session_id = ? AND status = 'queued'""",
                (now, session_id),
            )
        return [row for row in rows if row is not None]

    def cancel_queued_turn(self, turn_id: str) -> dict[str, Any] | None:
        with self.transaction() as connection:
            row = self._row(connection.execute(
                "SELECT * FROM turns WHERE id = ? AND status = 'queued'", (turn_id,)
            ).fetchone())
            if row is not None:
                connection.execute(
                    """UPDATE turns SET status = 'interrupted', error = 'cancelled by /queue cancel', finished_at = ?
                       WHERE id = ? AND status = 'queued'""",
                    (utc_now(), turn_id),
                )
        return row

    def discard_attachments(self, session_id: str) -> int:
        with self.transaction() as connection:
            cursor = connection.execute(
                """UPDATE attachments SET consumed_by_turn = 'discarded'
                   WHERE session_id = ? AND consumed_by_turn IS NULL""",
                (session_id,),
            )
            return cursor.rowcount

    def record_usage(
        self, *, model: str | None, windows: dict[str, dict[str, Any]], account: str = "login"
    ) -> None:
        now = utc_now()
        with self.transaction() as connection:
            for name, info in windows.items():
                utilization = info.get("utilization")
                if not isinstance(utilization, (int, float)):
                    continue
                resets = info.get("resetsAt")
                connection.execute(
                    """INSERT INTO usage_windows (account, name, utilization, resets_at, model, observed_at)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(account, name) DO UPDATE SET utilization = excluded.utilization,
                           resets_at = excluded.resets_at, model = excluded.model,
                           observed_at = excluded.observed_at""",
                    (account, name, float(utilization),
                     int(resets) if isinstance(resets, (int, float)) else None,
                     info.get("model") or model, now),
                )


    def native_commands(self, session_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT backend, commands_json, updated_at FROM native_commands WHERE session_id = ?", (session_id,)
            ).fetchone()
        if row is None:
            return None
        return {"backend": str(row["backend"]), "commands": _command_list(row["commands_json"]),
                "updated_at": str(row["updated_at"])}

    def record_native_commands(self, session_id: str, backend: str, commands: Sequence[Mapping[str, Any]]) -> bool:
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT backend, commands_json FROM native_commands WHERE session_id = ?", (session_id,)
            ).fetchone()
            known = {entry["name"]: entry for entry in _command_list(row["commands_json"])} if row is not None else {}
            entries = []
            for command in commands:
                name = str(command.get("name") or "").strip()
                if not name:
                    continue
                description, hint = str(command.get("description") or ""), str(command.get("hint") or "")
                if not description and not hint and name in known:
                    description, hint = known[name]["description"], known[name]["hint"]
                entries.append({"name": name, "description": description, "hint": hint,
                                **({"terminal": True} if command.get("terminal") is True else {})})
            text = json.dumps(entries, ensure_ascii=False, separators=(",", ":"))
            if row is not None and row["backend"] == backend and row["commands_json"] == text:
                return False
            connection.execute(
                """INSERT INTO native_commands (session_id, backend, commands_json, updated_at) VALUES (?, ?, ?, ?)
                   ON CONFLICT(session_id) DO UPDATE SET backend = excluded.backend,
                       commands_json = excluded.commands_json, updated_at = excluded.updated_at""",
                (session_id, backend, text, utc_now()),
            )
            return True

    def record_compactions(self, session_id: str, rows: Any) -> int:
        added = 0
        with self.transaction() as connection:
            for row in rows:
                cursor = connection.execute(
                    """INSERT OR IGNORE INTO compactions
                       (uuid, session_id, trigger, pre_tokens, post_tokens, at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (row.uuid, session_id, row.trigger, row.pre_tokens, row.post_tokens, row.at),
                )
                added += cursor.rowcount or 0
        return added

    def compaction_counts(self, session_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT trigger, COUNT(*) AS n, MAX(at) AS last_at FROM compactions "
                "WHERE session_id = ? GROUP BY trigger",
                (session_id,),
            ).fetchall()
        counts: dict[str, Any] = {str(r["trigger"]): int(r["n"]) for r in rows}
        counts["last_at"] = max((str(r["last_at"]) for r in rows if r["last_at"]), default=None)
        return counts

    def usage_windows(self) -> list[dict[str, Any]]:
        with self.connect() as connection:
            return [dict(row) for row in connection.execute("SELECT * FROM usage_windows ORDER BY account, name")]

    def forget_usage_windows(self, *, prefix: str, keep: Any) -> int:
        kept = {str(name) for name in keep}
        with self.transaction() as connection:
            names = [str(row["name"]) for row in connection.execute("SELECT DISTINCT name FROM usage_windows")]
            gone = [name for name in names if name.startswith(prefix) and name not in kept]
            for name in gone:
                connection.execute("DELETE FROM usage_windows WHERE name = ?", (name,))
        return len(gone)

    def mark_attachment(
        self,
        attachment_id: int,
        *,
        status: str,
        size_bytes: int | None = None,
        error: str | None = None,
        local_path: str | None = None,
    ) -> dict[str, Any]:
        with self.transaction() as connection:
            connection.execute(
                """UPDATE attachments
                   SET status = ?, error = ?, size_bytes = COALESCE(?, size_bytes),
                       local_path = COALESCE(?, local_path)
                   WHERE id = ?""",
                (status, error, size_bytes, local_path, attachment_id),
            )
            row = connection.execute(
                "SELECT * FROM attachments WHERE id = ?", (attachment_id,)
            ).fetchone()
            if row is None:
                raise StateError(f"attachment {attachment_id} does not exist")
            return dict(row)

    def pending_attachments(self, session_id: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    """SELECT * FROM attachments
                       WHERE session_id = ? AND consumed_by_turn IS NULL ORDER BY id""",
                    (session_id,),
                )
            ]

    def stale_attachment_sessions(self, before: str) -> list[tuple[str, int]]:
        with self.connect() as connection:
            return [
                (str(row[0]), int(row[1]))
                for row in connection.execute(
                    """SELECT attachments.session_id, MAX(attachments.message_id)
                       FROM attachments JOIN sessions ON sessions.id = attachments.session_id
                       WHERE attachments.consumed_by_turn IS NULL AND sessions.status = 'active'
                       GROUP BY attachments.session_id HAVING MAX(attachments.created_at) < ?""",
                    (before,),
                )
            ]

    def consume_attachments(self, session_id: str, turn_id: str) -> list[dict[str, Any]]:
        with self.transaction() as connection:
            rows = [
                dict(row)
                for row in connection.execute(
                    """SELECT * FROM attachments
                       WHERE session_id = ? AND consumed_by_turn IS NULL ORDER BY id""",
                    (session_id,),
                )
            ]
            if rows:
                connection.execute(
                    """UPDATE attachments SET consumed_by_turn = ?
                       WHERE session_id = ? AND consumed_by_turn IS NULL""",
                    (turn_id, session_id),
                )
            return rows

    def release_attachments(self, turn_id: str) -> int:
        with self.transaction() as connection:
            return connection.execute(
                "UPDATE attachments SET consumed_by_turn = NULL WHERE consumed_by_turn = ?", (turn_id,)
            ).rowcount

    def count_open_turns(self, session_id: str | None = None) -> int:
        clause = "" if session_id is None else " AND session_id = ?"
        with self.connect() as connection:
            row = connection.execute(
                f"SELECT COUNT(*) FROM turns WHERE status IN ('running', 'queued'){clause}",
                () if session_id is None else (session_id,),
            ).fetchone()
        return int(row[0]) if row else 0

    def open_turn_places(self) -> list[dict[str, Any]]:
        with self.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    """SELECT s.id AS session_id, s.stream_id, s.current_topic, s.backend,
                              SUM(t.status = 'running') AS running,
                              SUM(t.status = 'queued') AS queued,
                              MAX(CASE WHEN t.status = 'running' THEN t.started_at END) AS started_at,
                              MAX(CASE WHEN t.status = 'running' THEN t.kind END) AS running_kind
                       FROM turns t JOIN sessions s ON s.id = t.session_id
                       WHERE t.status IN ('running', 'queued')
                       GROUP BY s.id
                       ORDER BY SUM(t.status = 'running') DESC, MIN(t.queue_order)"""
                ).fetchall()
            ]

    def queued_turns(self, session_id: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT * FROM turns WHERE session_id = ? AND status = 'queued' ORDER BY queue_order",
                (session_id,),
            )]

    def get_running_turn(self, session_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            return self._row(
                connection.execute(
                    """SELECT * FROM turns
                       WHERE session_id = ? AND status = 'running'""",
                    (session_id,),
                ).fetchone()
            )

    def running_turns(self) -> list[dict[str, Any]]:
        with self.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    """SELECT s.display_name, s.current_topic, s.backend, t.kind, t.account
                       FROM turns t JOIN sessions s ON s.id = t.session_id
                       WHERE t.status = 'running' ORDER BY t.queue_order"""
                ).fetchall()
            ]

    def list_turns(self, session_id: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    "SELECT * FROM turns WHERE session_id = ? ORDER BY queue_order",
                    (session_id,),
                )
            ]

    def reserve_inbound_event(
        self,
        *,
        event_id: str,
        event_type: str,
        message_id: int | None = None,
    ) -> bool:
        if not event_id or not event_type:
            raise ValueError("event_id and event_type must not be empty")
        with self.transaction() as connection:
            inserted = connection.execute(
                """
                INSERT INTO inbound_events (
                    event_id, event_type, message_id, received_at
                ) VALUES (?, ?, ?, ?)
                ON CONFLICT(event_id) DO UPDATE SET
                    status = 'reserved', error = NULL, finished_at = NULL,
                    received_at = excluded.received_at
                WHERE inbound_events.status IN ('failed', 'reserved')
                """,
                (event_id, event_type, message_id, utc_now()),
            )
            return inserted.rowcount == 1

    def save_queue_cursor(
        self, *, queue_id: str | None, last_event_id: int | None
    ) -> None:
        with self.transaction() as connection:
            connection.execute(
                """
                INSERT INTO listener_cursor (id, queue_id, last_event_id, updated_at)
                VALUES (1, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    queue_id = excluded.queue_id,
                    last_event_id = excluded.last_event_id,
                    updated_at = excluded.updated_at
                """,
                (queue_id, last_event_id, utc_now()),
            )

    def record_seen_message(self, message_id: int) -> None:
        with self.transaction() as connection:
            connection.execute(
                """
                INSERT INTO listener_cursor (id, last_message_id, updated_at)
                VALUES (1, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    last_message_id = max(
                        coalesce(last_message_id, 0), excluded.last_message_id
                    ),
                    updated_at = excluded.updated_at
                """,
                (message_id, utc_now()),
            )

    def load_cursor(self) -> dict[str, Any]:
        with self.connect() as connection:
            row = self._row(
                connection.execute(
                    "SELECT * FROM listener_cursor WHERE id = 1"
                ).fetchone()
            )
        return row or {
            "id": 1,
            "queue_id": None,
            "last_event_id": None,
            "last_message_id": None,
            "updated_at": None,
        }

    def finish_inbound_event(
        self, event_id: str, *, error: str | None = None
    ) -> None:
        status = "failed" if error else "processed"
        with self.transaction() as connection:
            updated = connection.execute(
                """
                UPDATE inbound_events
                SET status = ?, error = ?, finished_at = ?
                WHERE event_id = ? AND status = 'reserved'
                """,
                (status, error, utc_now(), event_id),
            )
            if updated.rowcount != 1:
                raise InvalidTransition("only a reserved event can be finished")
