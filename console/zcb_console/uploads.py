
from __future__ import annotations

import logging
import os
import re
import secrets
import socket
import threading
import time
import unicodedata
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import quote, unquote

from . import texts
from .config import FIRST_PERSON_ID, REALM_ID
from .store import Store

PREFIX = "/user_uploads/"
INLINE_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
    ".webm": "audio/webm", ".m4a": "audio/mp4", ".ogg": "audio/ogg", ".mp3": "audio/mpeg", ".wav": "audio/wav",
    ".aac": "audio/aac",
}
PERMISSIONS_POLICY = ("accelerometer=(), camera=(), clipboard-read=(), clipboard-write=(self), display-capture=(), "
                      "geolocation=(), gyroscope=(), magnetometer=(), microphone=(self), midi=(), payment=(), usb=()")
ISOLATION_HEADERS = (
    ("Cross-Origin-Opener-Policy", "same-origin"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
    ("Permissions-Policy", PERMISSIONS_POLICY),
)
UPLOAD_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    ("Content-Security-Policy", "sandbox; default-src 'none'; frame-ancestors 'none'"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    *ISOLATION_HEADERS,
    ("Cache-Control", "private, no-store"),
)
_PATH = re.compile(r"^/user_uploads/(\d+)/([0-9a-f]{2})/([A-Za-z0-9_-]{16,64})/([^/]+)$")
_REFERENCE = re.compile(r"/user_uploads/+(\d+)/+([0-9a-fA-F]{2})/+([A-Za-z0-9_-]{16,64})")
_BAD_NAME_CHARS = re.compile(r"[\x00-\x1f\x7f/\\\[\]%<>\"`|*?:]")
CHUNK = 64 * 1024
PART_BYTES = 256 * 1024
MAX_UNFINISHED = 10
RESUME_SECONDS = 1800
DONE_SECONDS = RESUME_SECONDS
MAX_RECEIVING = 4
FLOOR_BYTES_PER_SECOND = 4 * 1024
GRACE_SECONDS = 30.0

log = logging.getLogger("zcb_console")


class UploadError(Exception):
    def __init__(self, status: int, code: str, message: str, *, extra: dict | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra or {}


def speed(count: int, seconds: float) -> str:
    return f"{count / 1024 / max(seconds, 0.001):.0f} KB/s"


class Body:

    def __init__(self, source: BinaryIO, connection: Any, length: int, *, idle: float | None, floor: float,
                 grace: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.source = source
        self.connection = connection
        self.idle = idle
        self.clock = clock
        self.deadline = clock() + grace + length / floor
        self.count = 0
        self.late = False

    def read1(self, size: int) -> bytes:
        left = self.deadline - self.clock()
        if left <= 0:
            self.late = True
            return b""
        self.connection.settimeout(left if self.idle is None else min(self.idle, left))
        try:
            data = self.source.read1(size)
        except TimeoutError:
            if self.clock() < self.deadline:
                raise
            self.late = True
            return b""
        finally:
            self.connection.settimeout(self.idle)
        self.count += len(data)
        return data

    read = read1

    def stop(self) -> None:
        try:
            self.connection.shutdown(socket.SHUT_RD)
        except OSError:
            pass


def _no_upload() -> UploadError:
    return UploadError(404, "NO_UPLOAD", texts.UPLOAD_GONE)


def clean_name(raw: str) -> str:
    name = unicodedata.normalize("NFC", raw or "")
    name = "".join(c for c in name if unicodedata.category(c) != "Cf")
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = _BAD_NAME_CHARS.sub("_", name).strip().strip(".")
    name = " ".join(name.split())
    if len(name) > 100:
        stem, dot, ext = name.rpartition(".")
        name = (stem[: 100 - len(ext) - 1] + "." + ext) if dot and len(ext) <= 10 else name[:100]
    return name or "file"


def url_for(path_id: str, name: str) -> str:
    return f"{PREFIX}{REALM_ID}/{path_id}/{quote(name, safe='')}"


def parse_url(url: str) -> tuple[str, str] | None:
    if not isinstance(url, str) or len(url) > 1000:
        return None
    start = url.find(PREFIX)
    if start < 0 or (start > 0 and not re.match(r"^https?://[^/]+$", url[:start])):
        return None
    path = url[start:].split("?", 1)[0].split("#", 1)[0]
    match = _PATH.match(path)
    if not match or int(match.group(1)) != REALM_ID:
        return None
    name = unquote(match.group(4))
    if name in (".", "..") or "/" in name or "\\" in name:
        return None
    return f"{match.group(2)}/{match.group(3)}", name


def referenced_path_ids(text: str) -> list[str]:
    found: dict[str, None] = {}
    current = text
    for _ in range(5):
        for match in _REFERENCE.finditer(current):
            if int(match.group(1)) == REALM_ID:
                found.setdefault(f"{match.group(2).lower()}/{match.group(3)}")
        decoded = unquote(current)
        if decoded == current:
            break
        current = decoded
    return list(found)


def content_type_for(name: str) -> tuple[str, bool]:
    ext = os.path.splitext(name.lower())[1]
    if ext in INLINE_TYPES:
        return INLINE_TYPES[ext], True
    return "application/octet-stream", False


def upload_view(row: dict[str, Any]) -> dict[str, Any]:
    content_type, inline = content_type_for(row["name"])
    return {"id": row["id"], "name": row["name"], "size": row["size"], "type": content_type,
            "url": url_for(row["path_id"], row["name"]), "image": inline and content_type.startswith("image/")}


_RANGE = re.compile(r"bytes=([0-9]{0,15})-([0-9]{0,15})", re.IGNORECASE)


def byte_range(headers: list[str], size: int) -> tuple[int, int] | None | bool:
    if len(headers) != 1:
        return None
    match = _RANGE.fullmatch(headers[0].strip())
    if not match or not (match.group(1) or match.group(2)):
        return None
    first, last = match.group(1), match.group(2)
    if not first:
        count = int(last)
        if count == 0 or size == 0:
            return False
        return max(0, size - count), size - 1
    start = int(first)
    if last and int(last) < start:
        return None
    if start >= size:
        return False
    return start, min(int(last), size - 1) if last else size - 1


def content_disposition(name: str, inline: bool) -> str:
    ascii_name = name.encode("ascii", "replace").decode("ascii").replace("?", "_").replace('"', "_")
    kind = "inline" if inline else "attachment"
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name, safe='')}"


@dataclass(frozen=True)
class Stored:
    id: int
    path_id: str
    name: str
    size: int

    @property
    def url(self) -> str:
        return url_for(self.path_id, self.name)

    def view(self) -> dict[str, Any]:
        return upload_view({"id": self.id, "path_id": self.path_id, "name": self.name, "size": self.size})


@dataclass(eq=False)
class Resumable:
    id: str
    owner_id: int
    name: str
    size: int
    path: Path
    started: float
    touched: float
    offset: int = 0
    writer: object | None = None
    stop: Callable[[], None] | None = None
    reserved: bool = True
    parts: int = 0
    broke: int = 0
    receiving: float = 0.0
    done: dict | None = None
    done_at: float = 0.0

    @property
    def tag(self) -> str:
        return f"upload {self.id[:8]}"


class UploadStore:

    def __init__(self, store: Store, root: Path, *, max_file_bytes: int, max_total_bytes: int,
                 max_person_bytes: int | None = None) -> None:
        self.store = store
        self.root = Path(root)
        self.tmp = self.root / ".tmp"
        self.tmp.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        self.max_file_bytes = max_file_bytes
        self.max_total_bytes = max_total_bytes
        self.max_person_bytes = max_person_bytes if max_person_bytes is not None else max_total_bytes // 4
        self.max_bot_bytes = max_total_bytes // 2
        self._reserved = 0
        self._reserved_by: dict[int, int] = {}
        self._recent: dict[int, deque] = {}
        self._lock = threading.Lock()
        self._resumable: dict[str, Resumable] = {}
        self._resume_lock = threading.Lock()
        self.clock = time.monotonic
        self._receiving: dict[int, int] = {}
        self.max_receiving = MAX_RECEIVING
        self.floor = float(FLOOR_BYTES_PER_SECOND)
        self.grace = GRACE_SECONDS

    def clear_temp(self) -> None:
        for path in self.tmp.iterdir():
            if path.is_file() or path.is_symlink():
                path.unlink(missing_ok=True)

    def rate_check(self, owner_id: int, per_minute: int) -> None:
        now = time.monotonic()
        with self._lock:
            recent = self._recent.setdefault(owner_id, deque())
            while recent and now - recent[0] > 60:
                recent.popleft()
            if len(recent) >= per_minute:
                raise UploadError(429, "TOO_MANY", texts.UPLOAD_TOO_OFTEN)
            recent.append(now)

    @contextmanager
    def receiving(self, owner_id: int) -> Iterator[None]:
        with self._lock:
            if self._receiving.get(owner_id, 0) >= self.max_receiving:
                raise UploadError(429, "TOO_MANY", texts.UPLOADS_AT_ONCE.format(most=self.max_receiving))
            self._receiving[owner_id] = self._receiving.get(owner_id, 0) + 1
        try:
            yield
        finally:
            with self._lock:
                left = self._receiving.get(owner_id, 0) - 1
                if left > 0:
                    self._receiving[owner_id] = left
                else:
                    self._receiving.pop(owner_id, None)

    def body(self, handler: Any, length: int) -> Body:
        return Body(handler.rfile, handler.connection, length, idle=handler.timeout, floor=self.floor, grace=self.grace)

    def file_path(self, path_id: str) -> Path:
        hex_part, random_part = path_id.split("/", 1)
        if not re.fullmatch(r"[0-9a-f]{2}", hex_part) or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", random_part):
            raise ValueError("bad path id")
        return self.root / hex_part / random_part

    def reserve(self, size: int, owner_id: int | None = None) -> None:
        if size > self.max_file_bytes:
            raise UploadError(413, "TOO_LARGE", texts.FILE_TOO_LARGE)
        with self._lock:
            if self.store.total_upload_bytes() + self._reserved + size > self.max_total_bytes:
                raise UploadError(507, "STORAGE_FULL", texts.STORAGE_FULL)
            if owner_id is not None:
                mine = self.store.upload_bytes_of(owner_id) + self._reserved_by.get(owner_id, 0)
                if mine + size > (self.bot_share() if owner_id < FIRST_PERSON_ID else self.max_person_bytes):
                    raise UploadError(507, "STORAGE_FULL", texts.STORAGE_FULL_PERSON)
                self._reserved_by[owner_id] = self._reserved_by.get(owner_id, 0) + size
            self._reserved += size

    def bot_share(self) -> int:
        row = self.store.one("SELECT COUNT(*) AS n FROM machines WHERE removed IS NULL")
        return self.max_bot_bytes // max(1, int(row["n"]) if row else 1)

    def release(self, size: int, owner_id: int | None = None) -> None:
        with self._lock:
            self._reserved = max(0, self._reserved - size)
            if owner_id is not None:
                left = self._reserved_by.get(owner_id, 0) - size
                if left > 0:
                    self._reserved_by[owner_id] = left
                else:
                    self._reserved_by.pop(owner_id, None)

    def temp_file(self) -> tuple[Path, BinaryIO]:
        path = self.tmp / f"up-{secrets.token_hex(12)}"
        handle = open(path, "xb")
        os.chmod(path, 0o600)
        return path, handle

    def write_stream(self, source: Any, length: int) -> Path:
        path, handle = self.temp_file()
        remaining = length
        try:
            with handle:
                while remaining > 0:
                    chunk = source.read(min(CHUNK, remaining))
                    if not chunk:
                        raise UploadError(400, "BAD_REQUEST", texts.UPLOAD_BROKEN)
                    handle.write(chunk)
                    remaining -= len(chunk)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return path

    def adopt(self, temp_path: Path, name: str, owner_id: int) -> Stored:
        target: Path | None = None
        try:
            name = clean_name(name)
            size = temp_path.stat().st_size
            for _ in range(5):
                path_id = f"{secrets.token_hex(1)}/{secrets.token_urlsafe(18)}"
                if not self.file_path(path_id).exists():
                    break
            else:
                raise UploadError(500, "INTERNAL", texts.NO_ROOM_FOR_NAME)
            candidate = self.file_path(path_id)
            candidate.parent.mkdir(mode=0o700, exist_ok=True)
            os.replace(temp_path, candidate)
            target = candidate
            with self.store.tx() as db:
                cursor = db.execute("INSERT INTO uploads(path_id, name, size, owner_id, created, machine_id) "
                                    "VALUES (?, ?, ?, ?, ?, ?)", (path_id, name, size, owner_id, time.time(),
                                                                  owner_id if owner_id < FIRST_PERSON_ID else 1))
                upload_id = int(cursor.lastrowid)
        except BaseException:
            temp_path.unlink(missing_ok=True)
            if target is not None:
                target.unlink(missing_ok=True)
            raise
        return Stored(id=upload_id, path_id=path_id, name=name, size=size)

    def remove_gone(self) -> int:
        removed = 0
        for path_id in self.store.gone_uploads():
            try:
                self.file_path(path_id).unlink(missing_ok=True)
            except ValueError:
                pass
            except OSError as exc:
                log.warning("a deleted conversation's file could not be removed (tried again next round): %s",
                            type(exc).__name__)
                continue
            self.store.forget_gone_upload(path_id)
            removed += 1
        return removed

    def lookup(self, url_path: str) -> dict | None:
        parsed = parse_url(url_path)
        if parsed is None:
            return None
        path_id, name = parsed
        row = self.store.upload_by_path(path_id)
        if row is None or row["name"] != name:
            return None
        return row


    def start(self, owner_id: int, name: str, size: int, per_minute: int) -> Resumable:
        self.expire()
        name = clean_name(name)
        with self._resume_lock:
            unfinished = [r for r in self._resumable.values() if r.owner_id == owner_id and r.done is None]
            oldest = None
            if len(unfinished) >= MAX_UNFINISHED:
                idle = [r for r in unfinished if r.writer is None]
                if not idle:
                    raise UploadError(429, "TOO_MANY", texts.TOO_MANY_UNFINISHED)
                oldest = min(idle, key=lambda r: r.touched)
            self.rate_check(owner_id, per_minute)
            if oldest is not None:
                self._drop(oldest, "dropped", ", making room for a new one")
            self.reserve(size, owner_id)
            try:
                path, handle = self.temp_file()
                handle.close()
            except BaseException:
                self.release(size, owner_id)
                raise
            now = self.clock()
            record = Resumable(secrets.token_urlsafe(18), owner_id, name, size, path, now, now)
            self._resumable[record.id] = record
        return record

    def _mine(self, owner_id: int, upload_id: str) -> Resumable:
        record = self._resumable.get(upload_id)
        if record is None or record.owner_id != owner_id:
            raise _no_upload()
        return record

    def state(self, owner_id: int, upload_id: str) -> dict:
        with self._resume_lock:
            record = self._mine(owner_id, upload_id)
            if record.done is not None:
                return record.done
            record.touched = self.clock()
            return {"offset": record.offset, "size": record.size}

    def begin_part(self, owner_id: int, upload_id: str, offset: str, length: int,
                   stop: Callable[[], None] | None = None) -> dict | tuple[Resumable, object]:
        with self._resume_lock:
            record = self._mine(owner_id, upload_id)
            if record.done is not None:
                return record.done
            if not re.fullmatch(r"[0-9]{1,15}", offset) or int(offset) != record.offset:
                raise UploadError(409, "OFFSET", texts.BAD_OFFSET, extra={"offset": record.offset})
            if length < 1 or record.offset + length > record.size:
                raise UploadError(400, "BAD_REQUEST", texts.BAD_PART_LENGTH)
            token = object()
            if record.writer is not None and record.stop is not None:
                record.stop()
            record.writer, record.stop = token, stop
            record.parts += 1
            record.touched = self.clock()
            return record, token

    def write_part(self, record: Resumable, token: object, source: Any, length: int) -> dict:
        received = 0
        began = mark = self.clock()
        while True:
            try:
                block = source.read1(min(CHUNK, length - received))
            except OSError:
                block = b""
            now = self.clock()
            with self._resume_lock:
                if self._resumable.get(record.id) is not record:
                    raise _no_upload()
                record.receiving += now - mark
                mark = now
                if record.writer is not token or not block:
                    record.broke += 1
                    log.info("%s part broke: person %d, %d of %d bytes in %.1f s; at %d of %d", record.tag,
                             record.owner_id, received, length, now - began, record.offset, record.size)
                    if record.writer is not token:
                        raise UploadError(409, "OFFSET", texts.BAD_OFFSET, extra={"offset": record.offset})
                    record.writer = record.stop = None
                    raise UploadError(400, "BAD_REQUEST", texts.UPLOAD_BROKEN)
                try:
                    with open(os.open(record.path, os.O_WRONLY | os.O_APPEND | getattr(os, "O_BINARY", 0)), "ab") as handle:
                        handle.write(block)
                except OSError:
                    self._drop(record, "dropped", ", storing failed")
                    raise UploadError(500, "INTERNAL", texts.SAVE_FAILED) from None
                record.offset += len(block)
                record.touched = now
                received += len(block)
                if record.offset == record.size:
                    return self._finish(record)
                if received == length:
                    record.writer = record.stop = None
                    return {"offset": record.offset}

    def _finish(self, record: Resumable) -> dict:
        record.writer = record.stop = None
        try:
            stored = self.adopt(record.path, record.name, record.owner_id)
        except BaseException:
            self._drop(record, "dropped", ", storing failed")
            raise
        self._release_once(record)
        record.done = {"done": True, **stored.view()}
        record.done_at = now = self.clock()
        log.info("%s done: person %d, %d bytes, %d parts (%d broke), %.1f s since its start, %.1f s receiving (%s)",
                 record.tag, record.owner_id, record.size, record.parts, record.broke, now - record.started,
                 record.receiving, speed(record.size, record.receiving))
        return record.done

    def cancel(self, owner_id: int, upload_id: str) -> None:
        with self._resume_lock:
            record = self._resumable.get(upload_id)
            if record is not None and record.owner_id == owner_id and record.done is None:
                self._drop(record, "cancelled")

    def expire(self) -> None:
        now = self.clock()
        with self._resume_lock:
            for record in list(self._resumable.values()):
                if record.done is not None:
                    if now - record.done_at > DONE_SECONDS:
                        del self._resumable[record.id]
                elif now - record.touched > RESUME_SECONDS:
                    self._drop(record, "dropped", f", untouched for {now - record.touched:.0f} s")

    def _drop(self, record: Resumable, word: str, why: str = "") -> None:
        self._resumable.pop(record.id, None)
        if record.writer is not None and record.stop is not None:
            record.stop()
        record.writer = record.stop = None
        record.path.unlink(missing_ok=True)
        self._release_once(record)
        log.info("%s %s: person %d, at %d of %d%s", record.tag, word, record.owner_id, record.offset, record.size, why)

    def _release_once(self, record: Resumable) -> None:
        if record.reserved:
            record.reserved = False
            self.release(record.size, record.owner_id)
