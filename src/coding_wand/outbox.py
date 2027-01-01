from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Protocol

from .state import InvalidTransition, StateConflict, StateStore


OutboxOperation = Literal["send_message", "update_message", "upload_file"]
DispatchResult = Literal["idle", "sent", "retry"]


class OutboundTransport(Protocol):
    def execute(self, operation: OutboxOperation, payload: dict[str, Any], attempts: int = 1) -> str | None:
        pass


def _instant(value: datetime | None = None) -> datetime:
    current = value or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise ValueError("outbox timestamps must be timezone-aware")
    return current.astimezone(timezone.utc)


def _stamp(value: datetime | None = None) -> str:
    return _instant(value).isoformat(timespec="milliseconds")


def _safe_error(error: Exception) -> str:
    text = " ".join(str(error).split())
    text = re.sub(r"https?://\S+", "[URL]", text)
    return (text or error.__class__.__name__)[:1000]


def _with_files(row: str) -> str:
    return f"({row}.operation = 'upload_file' OR json_extract({row}.payload_json, '$.uploads') IS NOT NULL)"


def _lane(files: bool | None) -> str:
    if files is None:
        return ""
    return f""" AND {"" if files else "NOT "}{_with_files("outbox")} AND NOT EXISTS (
        SELECT 1 FROM outbox AS earlier
        WHERE earlier.id < outbox.id AND earlier.status IN ('pending', 'sending')
          AND json_extract(earlier.payload_json, '$.stream_id') = json_extract(outbox.payload_json, '$.stream_id')
          AND json_extract(earlier.payload_json, '$.topic') = json_extract(outbox.payload_json, '$.topic'))"""


class DurableOutbox:

    def __init__(self, state: StateStore) -> None:
        self.state = state

    def enqueue(
        self,
        *,
        idempotency_key: str,
        operation: OutboxOperation,
        payload: dict[str, Any],
        now: datetime | None = None,
    ) -> tuple[dict[str, Any], bool]:
        key = idempotency_key.strip()
        if not key:
            raise ValueError("idempotency_key must not be empty")
        if operation not in ("send_message", "update_message", "upload_file"):
            raise ValueError("unsupported outbox operation")
        payload_json = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        timestamp = _stamp(now)
        with self.state.transaction() as connection:
            existing = connection.execute(
                "SELECT * FROM outbox WHERE idempotency_key = ?", (key,)
            ).fetchone()
            if existing is not None:
                values = dict(existing)
                if (
                    values["operation"] != operation
                    or values["payload_json"] != payload_json
                ):
                    raise StateConflict(
                        "outbox idempotency key is already used for different data"
                    )
                return values, False
            connection.execute(
                """INSERT INTO outbox (
                       idempotency_key, operation, payload_json,
                       available_at, created_at, updated_at
                   ) VALUES (?, ?, ?, ?, ?, ?)""",
                (key, operation, payload_json, timestamp, timestamp, timestamp),
            )
            row = connection.execute(
                "SELECT * FROM outbox WHERE idempotency_key = ?", (key,)
            ).fetchone()
            assert row is not None
            return dict(row), True

    def exists(self, idempotency_key: str) -> bool:
        with self.state.connect() as connection:
            return connection.execute(
                "SELECT 1 FROM outbox WHERE idempotency_key = ?", (idempotency_key.strip(),)
            ).fetchone() is not None

    def sending(self, lease_owner: str) -> bool:
        with self.state.connect() as connection:
            return connection.execute(
                "SELECT 1 FROM outbox WHERE status = 'sending' AND lease_owner = ? LIMIT 1", (lease_owner,)
            ).fetchone() is not None

    def claim(
        self,
        *,
        lease_owner: str,
        lease_seconds: int = 60,
        now: datetime | None = None,
        files: bool | None = None,
    ) -> dict[str, Any] | None:
        owner = lease_owner.strip()
        if not owner:
            raise ValueError("lease_owner must not be empty")
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        instant = _instant(now)
        timestamp = _stamp(instant)
        lease_until = _stamp(instant + timedelta(seconds=lease_seconds))
        with self.state.transaction() as connection:
            row = connection.execute(
                f"""SELECT * FROM outbox
                   WHERE ((status = 'pending' AND available_at <= ?)
                      OR (status = 'sending' AND lease_until <= ?))
                      {_lane(files)}
                   ORDER BY id
                   LIMIT 1""",
                (timestamp, timestamp),
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                """UPDATE outbox
                   SET status = 'sending', attempts = attempts + 1,
                       lease_owner = ?, lease_until = ?, updated_at = ?
                   WHERE id = ?""",
                (owner, lease_until, timestamp, row["id"]),
            )
            claimed = connection.execute(
                "SELECT * FROM outbox WHERE id = ?", (row["id"],)
            ).fetchone()
            assert claimed is not None
            values = dict(claimed)
            values["payload"] = json.loads(values["payload_json"])
            return values

    def complete(
        self,
        item_id: int,
        *,
        lease_owner: str,
        external_message_id: str | None = None,
        now: datetime | None = None,
    ) -> None:
        timestamp = _stamp(now)
        with self.state.transaction() as connection:
            updated = connection.execute(
                """UPDATE outbox
                   SET status = 'sent', external_message_id = ?,
                       lease_owner = NULL, lease_until = NULL,
                       updated_at = ?, sent_at = ?
                   WHERE id = ? AND status = 'sending' AND lease_owner = ?""",
                (
                    external_message_id,
                    timestamp,
                    timestamp,
                    item_id,
                    lease_owner,
                ),
            )
            if updated.rowcount != 1:
                raise InvalidTransition(
                    "only the current outbox lease owner can complete an item"
                )

    def retry(
        self,
        item_id: int,
        *,
        lease_owner: str,
        error: Exception,
        delay_seconds: int = 5,
        max_delay_seconds: int = 300,
        now: datetime | None = None,
    ) -> None:
        if delay_seconds < 0:
            raise ValueError("delay_seconds must not be negative")
        if max_delay_seconds < delay_seconds:
            raise ValueError("max_delay_seconds must not be below delay_seconds")
        instant = _instant(now)
        timestamp = _stamp(instant)
        with self.state.transaction() as connection:
            current = connection.execute(
                """SELECT attempts FROM outbox
                   WHERE id = ? AND status = 'sending' AND lease_owner = ?""",
                (item_id, lease_owner),
            ).fetchone()
            if current is None:
                raise InvalidTransition(
                    "only the current outbox lease owner can retry an item"
                )
            attempts = max(int(current["attempts"]), 1)
            delay = min(delay_seconds * 2 ** (attempts - 1), max_delay_seconds)
            available_at = _stamp(instant + timedelta(seconds=delay))
            updated = connection.execute(
                """UPDATE outbox
                   SET status = 'pending', available_at = ?,
                       lease_owner = NULL, lease_until = NULL,
                       last_error = ?, updated_at = ?
                   WHERE id = ? AND status = 'sending' AND lease_owner = ?""",
                (
                    available_at,
                    _safe_error(error),
                    timestamp,
                    item_id,
                    lease_owner,
                ),
            )
            if updated.rowcount != 1:
                raise InvalidTransition(
                    "only the current outbox lease owner can retry an item"
                )

    def get(self, item_id: int) -> dict[str, Any] | None:
        with self.state.connect() as connection:
            row = connection.execute(
                "SELECT * FROM outbox WHERE id = ?", (item_id,)
            ).fetchone()
            return dict(row) if row is not None else None


class OutboxDispatcher:
    def __init__(
        self,
        outbox: DurableOutbox,
        transport: OutboundTransport,
        *,
        retry_seconds: int = 5,
    ) -> None:
        self.outbox = outbox
        self.transport = transport
        self.retry_seconds = retry_seconds

    def dispatch_once(
        self, *, lease_owner: str, now: datetime | None = None, files: bool | None = None
    ) -> DispatchResult:
        item = self.outbox.claim(lease_owner=lease_owner, now=now, files=files)
        if item is None:
            return "idle"
        try:
            external_id = self.transport.execute(
                item["operation"], item["payload"], attempts=int(item["attempts"])
            )
        except Exception as exc:
            self.outbox.retry(
                item["id"],
                lease_owner=lease_owner,
                error=exc,
                delay_seconds=self.retry_seconds,
                now=now,
            )
            return "retry"
        self.outbox.complete(
            item["id"],
            lease_owner=lease_owner,
            external_message_id=external_id,
            now=now,
        )
        return "sent"
