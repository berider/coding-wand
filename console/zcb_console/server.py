
from __future__ import annotations

import html
import ipaddress
import json
import logging
import os
import re
import signal
import stat
import threading
import time
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlsplit

from . import texts
from .buttons import CustomButtons
from .chat import Chat
from .config import Config
from .hub import Hub
from .link import Link
from .release import Release
from .store import Store
from .uploads import (
    CHUNK, ISOLATION_HEADERS, UPLOAD_HEADERS, UploadStore, byte_range, content_disposition, content_type_for,
)

log = logging.getLogger("zcb_console")

BASE_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("X-Frame-Options", "DENY"),
    *ISOLATION_HEADERS,
)
PAGE_CSP = ("default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; style-src 'self'; "
            "script-src 'self'; connect-src 'self'; frame-src 'none'; object-src 'none'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'self'")
API_CSP = "default-src 'none'; frame-ancestors 'none'"
API_HEADERS = (*BASE_HEADERS, ("Content-Security-Policy", API_CSP), ("Cache-Control", "no-store"))
STATIC_HEADERS = (*BASE_HEADERS, ("Content-Security-Policy", PAGE_CSP), ("Cache-Control", "no-cache"))
STATIC_TYPES = {
    ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
    ".json": "application/json", ".webmanifest": "application/manifest+json",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
    ".webp": "image/webp", ".svg": "image/svg+xml", ".ico": "image/x-icon",
    ".woff2": "font/woff2", ".woff": "font/woff", ".txt": "text/plain; charset=utf-8",
    ".bcmap": "application/octet-stream",
}
_CONTENT_LENGTH = re.compile(r"[0-9]{1,15}")


class HttpError(Exception):
    def __init__(self, status: int, code: str, message: str, *, extra: dict[str, Any] | None = None,
                 headers: tuple[tuple[str, str], ...] = (), close: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra or {}
        self.headers = headers
        self.close = close


@dataclass
class Response:
    status: int = 200
    body: bytes = b""
    headers: list[tuple[str, str]] = field(default_factory=list)


def dumps(data: Any) -> bytes:
    return json.dumps(data, ensure_ascii=False).encode("utf-8", "replace")


def json_response(data: Any, status: int = 200, headers: list[tuple[str, str]] | None = None) -> Response:
    return Response(status, dumps(data), [("Content-Type", "application/json; charset=utf-8"), *API_HEADERS,
                                          *(headers or [])])


class Request:
    def __init__(self, handler: BaseRequestHandler) -> None:
        self.handler = handler
        self.method = handler.command
        raw = handler.path
        if raw.startswith(("http://", "https://")):
            parts = urlsplit(raw)
            raw = parts.path + ("?" + parts.query if parts.query else "")
        self.path, _, query = raw.partition("?")
        self.query = {k: v[-1] for k, v in parse_qs(query, keep_blank_values=True).items()}
        self.headers = handler.headers
        self.peer = handler.client_address[0] if handler.client_address else ""
        self.consumed = False
        self.machine: int | None = None
        self._length = framing(handler)

    def length(self) -> int | None:
        return self._length

    def body(self, limit: int) -> bytes:
        length = self.length() or 0
        if length > limit:
            raise HttpError(413, "TOO_LARGE", texts.TOO_LARGE)
        data = self.handler.rfile.read(length) if length else b""
        if len(data) != length:
            raise HttpError(400, "BAD_REQUEST", texts.BODY_INCOMPLETE)
        self.consumed = True
        return data

    def mark_consumed(self) -> None:
        self.consumed = True

    def discard(self, most: int) -> None:
        left = self.length() or 0
        if left > most:
            return
        while left > 0:
            chunk = self.handler.rfile.read(min(CHUNK, left))
            if not chunk:
                return
            left -= len(chunk)
        self.consumed = True


Route = tuple[str, "re.Pattern[str]", Callable[..., Response | None]]


def announces_body(handler: BaseHTTPRequestHandler) -> bool:
    headers = handler.headers
    if headers is None:
        return False
    if headers.get_all("Transfer-Encoding"):
        return True
    return any(v.strip() not in ("", "0") for v in headers.get_all("Content-Length") or [])


def framing(handler: BaseHTTPRequestHandler) -> int | None:
    headers = handler.headers
    if headers.get_all("Transfer-Encoding"):
        raise HttpError(400, "BAD_REQUEST", texts.NO_TRANSFER_ENCODING, close=True)
    values = headers.get_all("Content-Length") or []
    if len(values) > 1:
        raise HttpError(400, "BAD_REQUEST", texts.LENGTH_TWICE, close=True)
    if not values:
        return None
    raw = values[0].strip(" \t")
    if not _CONTENT_LENGTH.fullmatch(raw):
        raise HttpError(400, "BAD_REQUEST", texts.LENGTH_INVALID, close=True)
    length = int(raw)
    if length and handler.command in ("GET", "HEAD"):
        raise HttpError(400, "BAD_REQUEST", texts.GET_WITH_BODY, close=True)
    return length


_UPLOAD_PATH = re.compile(r"(/user_uploads/[0-9]+/).+")
LOG_PATH_CHARS = 200


def log_safe_target(target: str) -> str:
    path, mark, _ = target.partition("?")
    upload = _UPLOAD_PATH.fullmatch(path)
    if upload:
        path = upload.group(1) + "…"
    elif len(path) > LOG_PATH_CHARS:
        path = path[:LOG_PATH_CHARS] + "…"
    return path + ("?…" if mark else "")


class BaseRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "zcb-console"
    sys_version = ""
    timeout = 120
    idle_timeout: float | None = None
    _answered = False
    routes: list[Route] = []
    app: App
    extra_headers: list[tuple[str, str]] = []

    behind_entrance = False

    def version_string(self) -> str:
        return self.server_version

    def send_response(self, code: int, message: str | None = None) -> None:
        self._named: set[str] = set()
        super().send_response(code, message)

    def send_header(self, keyword: str, value: str) -> None:
        if getattr(self, "_named", None) is not None:
            self._named.add(keyword.lower())
        super().send_header(keyword, value)

    def end_headers(self) -> None:
        named = getattr(self, "_named", None)
        if named is not None:
            for key, value in API_HEADERS:
                if key.lower() not in named:
                    super().send_header(key, value)
            self._named = None
        super().end_headers()

    def address_string(self) -> str:
        peer = self.client_address[0] if self.client_address else ""
        headers = getattr(self, "headers", None)
        if not self.behind_entrance or headers is None:
            return peer
        try:
            return self.app.client_address(SimpleNamespace(peer=peer, headers=headers))
        except Exception:
            return peer

    def log_message(self, format: str, *args: Any) -> None:
        log.info("%s %s", self.address_string(), format % args)

    def log_request(self, code: Any = "-", size: Any = "-") -> None:
        if isinstance(code, HTTPStatus):
            code = code.value
        method, _, rest = self.requestline.partition(" ")
        target, _, version = rest.partition(" ")
        line = " ".join(part for part in (method, log_safe_target(target), version) if part)
        self.log_message('"%s" %s %s', line, str(code), str(size))

    def error_payload(self, error: HttpError) -> dict[str, Any]:
        raise NotImplementedError

    def after(self) -> None:
        pass

    def before(self, request: Request) -> None:
        pass

    def _dispatch(self) -> None:
        try:
            self._dispatch_inner()
        except Exception:
            log.exception("request %s failed before it could be answered", self.command)
            self.close_connection = True

    def _dispatch_inner(self) -> None:
        request: Request | None = None
        body_announced = True
        self.extra_headers = []
        self._unread = lambda: body_announced and (request is None or not request.consumed)
        try:
            body_announced = announces_body(self)
            request = Request(self)
            self.before(request)
            allowed = False
            for method, pattern, func in self.routes:
                match = pattern.fullmatch(request.path)
                if match is None:
                    continue
                if method not in ("*", request.method):
                    allowed = True
                    continue
                response = func(self.app, request, *match.groups())
                if response is not None:
                    self.send(response)
                break
            else:
                if allowed:
                    raise HttpError(405, "METHOD_NOT_ALLOWED", texts.METHOD_NOT_ALLOWED)
                raise HttpError(404, "NOT_FOUND", texts.NOT_FOUND)
        except HttpError as error:
            if error.close:
                self.close_connection = True
            response = json_response(self.error_payload(error), error.status, list(error.headers))
            self._send_safely(response)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception:
            log.exception("request %s %s failed", self.command, getattr(request, "path", "?"))
            self.close_connection = True
            self._send_safely(json_response(self.error_payload(HttpError(500, "INTERNAL", texts.INTERNAL)), 500))
        finally:
            if body_announced and (request is None or not request.consumed):
                self.close_connection = True
            self.after()

    def _send_safely(self, response: Response) -> None:
        try:
            self.send(response)
        except OSError:
            self.close_connection = True

    def send(self, response: Response) -> None:
        if getattr(self, "_unread", lambda: False)():
            self.close_connection = True
        self.send_response(response.status)
        for key, value in (*response.headers, *self.extra_headers):
            self.send_header(key, value)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.send_header("Content-Length", str(len(response.body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(response.body)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _dispatch

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        self.close_connection = True
        if self.request_version == "HTTP/0.9":
            self.request_version = "HTTP/1.0"
        codes = {400: "BAD_REQUEST", 404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED", 408: "TIMEOUT",
                 414: "URI_TOO_LONG", 431: "HEADERS_TOO_LARGE", 501: "METHOD_NOT_ALLOWED",
                 505: "BAD_REQUEST"}
        status = code if 400 <= code < 600 else 400
        error = HttpError(status, codes.get(code, "BAD_REQUEST"), texts.BAD_REQUEST)
        try:
            payload = self.error_payload(error)
        except Exception:
            payload = {"error": error.message, "code": error.code}
        body = dumps(payload)
        try:
            self.send_response(status)
            for key, value in (("Content-Type", "application/json; charset=utf-8"), *API_HEADERS,
                               ("Connection", "close"), ("Content-Length", str(len(body)))):
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD" and status >= 200 and status not in (204, 304):
                self.wfile.write(body)
        except OSError:
            pass

    def handle_one_request(self) -> None:
        self.headers = None
        try:
            if self._answered and self.idle_timeout is not None and not self._next_request_began():
                self.close_connection = True
                return
            self._answered = True
            super().handle_one_request()
        except (ConnectionResetError, BrokenPipeError, TimeoutError):
            self.close_connection = True

    def _next_request_began(self) -> bool:
        self.connection.settimeout(self.idle_timeout)
        try:
            return bool(self.rfile.peek(1))
        except OSError:
            return False
        finally:
            self.connection.settimeout(self.timeout)


FULL_LINE_SECONDS = 60.0
NEXT_REQUEST_SECONDS = 5.0
SEEN_WRITE_SECONDS = 10.0
RETIRE_ROUNDS = 20


def busy_answer() -> bytes:
    body = json.dumps({"error": texts.BUSY, "code": "BUSY"}, ensure_ascii=False).encode("utf-8")
    return (b"HTTP/1.1 503 Service Unavailable\r\nContent-Type: application/json; charset=utf-8\r\n"
            + "".join(f"{key}: {value}\r\n" for key, value in API_HEADERS).encode("ascii")
            + b"Retry-After: 5\r\nConnection: close\r\nContent-Length: " + str(len(body)).encode()
            + b"\r\n\r\n" + body)


class Server(ThreadingHTTPServer):

    daemon_threads = True
    block_on_close = False
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(self, address: tuple[str, int], handler: type, max_connections: int = 256) -> None:
        super().__init__(address, handler)
        self.slots = threading.BoundedSemaphore(max_connections)
        self.max_connections = max_connections
        self.refused = 0
        self.refused_said: float | None = None
        self.clock = time.monotonic

    def _say_full(self) -> None:
        self.refused += 1
        now = self.clock()
        if self.refused_said is None or now - self.refused_said >= FULL_LINE_SECONDS:
            log.warning("%s: all %d connections are in use; %d refused with 503 BUSY", self.RequestHandlerClass.__name__,
                        self.max_connections, self.refused)
            self.refused, self.refused_said = 0, now

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self.slots.acquire(blocking=False):
            self._say_full()
            try:
                request.settimeout(2)
                request.sendall(busy_answer())
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class App:

    def __init__(self, config: Config, make_auth: Callable[[Callable[[str], None]], Any], *,
                 static_dir: Path | None = None, version_path: Path | None = None,
                 status_path: Path | None = None) -> None:
        self.config = config
        texts.use(config.language)
        self.static_dir = Path(static_dir) if static_dir is not None else config.static_dir
        self.store = Store(config.db_path)
        self.uploads = UploadStore(self.store, config.uploads_dir, max_file_bytes=config.max_upload_bytes,
                                   max_total_bytes=config.max_total_upload_bytes,
                                   max_person_bytes=config.person_upload_bytes)
        self.uploads.clear_temp()
        self.hub = Hub(queue_idle_seconds=config.queue_idle_seconds, max_streams_per_user=config.max_streams_per_user,
                       max_streams_per_session=config.max_streams_per_session)
        self.link = Link()
        self.links: dict[int, Link] = {1: self.link}
        self._links_lock = threading.Lock()
        self.release = Release(config.dir / "release", version_path=version_path, status_path=status_path)
        self.buttons = CustomButtons(config.buttons_path)
        self.chat = Chat(config, self.store, self.uploads, self.hub)
        self.chat.bot_connected = self.bot_connected
        self.auth = make_auth(self.hub.end_streams)
        self.auth.on_enrolled = self.device_enrolled
        self.servers: list[Server] = []
        self.threads: list[threading.Thread] = []
        self.stopping = threading.Event()
        self.poll_interval = 0.5
        self.janitor_seconds = 30.0
        self.next_request_seconds: float | None = NEXT_REQUEST_SECONDS
        self.remote_port: int | None = None
        self.machine_requests: dict[int, int] = {}
        self.machine_requests_lock = threading.Lock()
        self.warned: dict[tuple[str, int], tuple[float, int]] = {}
        self.presence_seconds = 1.0

    def bot_connected(self, machine: int = 1) -> bool:
        return self.hub.bot_connected(machine) or self.link_for(machine).connected()

    def link_for(self, machine: int) -> Link:
        with self._links_lock:
            link = self.links.get(machine)
            if link is None:
                link = self.links[machine] = Link(clock=lambda: self.link.clock())
                if self.stopping.is_set():
                    link.close()
            return link

    def end_machine(self, machine: int) -> None:
        self.hub.end_machine(machine)
        with self._links_lock:
            link = self.links.get(machine)
            if link is None:
                link = self.links[machine] = Link()
            link.close()

    def device_enrolled(self, auth_user_id: int, device_id: int, device_name: str) -> None:
        person = self.store.person_by_auth(auth_user_id)
        if person is not None:
            self.hub.publish_phone(person["id"], "device", {
                "what": "enrolled", "device": {"id": device_id, "name": device_name}, "ts": time.time()})

    def client_address(self, request: Any) -> str:
        peer = request.peer
        header = self.config.client_ip_header
        try:
            loopback = ipaddress.ip_address(peer).is_loopback
        except ValueError:
            loopback = False
        if not loopback or not header:
            return peer
        values = request.headers.get_all(header) or []
        if len(values) != 1:
            return peer
        try:
            return str(ipaddress.ip_address(values[0].strip()))
        except ValueError:
            return peer

    def start(self) -> tuple[int, int]:
        from . import bot_api, phone_api

        phone_handler = type("PhoneHandler", (phone_api.PhoneHandler,),
                             {"app": self, "idle_timeout": self.next_request_seconds})
        phone = Server((self.config.phone_host, self.config.phone_port), phone_handler,
                       self.config.max_connections)
        self.servers = [phone]
        named = [(phone, "phone")]
        bot_port = 0
        if self.config.local_bot:
            bot_handler = type("BotHandler", (bot_api.BotHandler,), {"app": self})
            bot = Server((self.config.bot_host, self.config.bot_port), bot_handler, self.config.max_connections)
            self.servers.append(bot)
            named.append((bot, "bot"))
            bot_port = bot.server_address[1]
        if self.config.remote_bot_port:
            remote_handler = type("RemoteBotHandler", (bot_api.BotHandler,), {"app": self, "behind_entrance": True,
                                                                         "idle_timeout": self.next_request_seconds})
            remote = Server((self.config.phone_host, self.config.remote_bot_port), remote_handler,
                            self.config.max_connections)
            self.servers.append(remote)
            named.append((remote, "remote-bot"))
            self.remote_port = remote.server_address[1]
        for server, name in named:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": self.poll_interval},
                                      name=f"listener-{name}", daemon=True)
            thread.start()
            self.threads.append(thread)
        janitor = threading.Thread(target=self._janitor, name="janitor", daemon=True)
        janitor.start()
        self.threads.append(janitor)
        presence = threading.Thread(target=self._presence, name="presence", daemon=True)
        presence.start()
        self.threads.append(presence)
        return phone.server_address[1], bot_port

    def _presence(self) -> None:
        told: dict[int, bool] = {}
        written: dict[int, float] = {}
        ended: set[int] = set()
        read_machines = self.store.machines_reader()
        try:
            self._presence_rounds(read_machines, told, written, ended)
        finally:
            read_machines.close()

    def _presence_rounds(self, read_machines: Any, told: dict[int, bool], written: dict[int, float],
                         ended: set[int]) -> None:
        shape: list[tuple[Any, ...]] | None = None
        held: dict[int, list[int]] = {}
        while True:
            try:
                machines = read_machines()
                now_shape = [(row["id"], row["name"], row["removed"] is not None) for row in machines]
                for row in machines:
                    if row["removed"] is not None and row["id"] not in ended:
                        ended.add(row["id"])
                        self.end_machine(row["id"])
                users = self.hub.users()
                now_held = {user_id: read_machines.machines_of(user_id) for user_id in users}
                for user_id in users:
                    if (shape is not None and now_shape != shape) or (user_id in held and held[user_id] != now_held[user_id]):
                        self.hub.publish_phone(user_id, "machines", self.machines_view(user_id))
                shape, held = now_shape, now_held
                for row in machines:
                    machine = row["id"]
                    now = row["removed"] is None and self.bot_connected(machine)
                    if machine not in told:
                        told[machine] = now
                        if now:
                            self.chat.bot_is_back(machine)
                    elif now != told[machine]:
                        told[machine] = now
                        log.info("the Bot of machine %d (%s) is %s", machine, row["name"], "connected" if now else "away")
                        if now:
                            self.chat.bot_is_back(machine)
                        self.publish_bot_presence(machine, now)
                    if now and time.time() - written.get(machine, 0.0) >= SEEN_WRITE_SECONDS:
                        written[machine] = time.time()
                        self.store.machine_seen(machine, written[machine])
            except Exception:
                if self.stopping.is_set():
                    return
                log.exception("the presence round failed")
            if self.stopping.wait(self.presence_seconds):
                return

    def publish_bot_presence(self, machine: int, connected: bool) -> None:
        data = {"machine": machine, "connected": connected}
        if machine == 1:
            self.hub.publish_all("bot", data)
            return
        for user_id in self.hub.users():
            if machine in self.store.machines_of(user_id):
                self.hub.publish_phone(user_id, "bot", data)

    def machines_view(self, person_id: int) -> list[dict[str, Any]]:
        rows = {row["id"]: row for row in self.store.machines() if row["id"] != 1 or self.config.local_bot}
        return [{"id": machine, "name": rows[machine]["name"],
                 "connected": rows[machine]["removed"] is None and self.bot_connected(machine),
                 "removed": rows[machine]["removed"] is not None}
                for machine in self.store.machines_of(person_id) if machine in rows]

    def _janitor(self) -> None:
        rounds = 0
        while not self.stopping.wait(self.janitor_seconds):
            rounds += 1
            self._janitor_round(rounds)

    def _janitor_round(self, rounds: int) -> None:
        self.hub.expire()
        self.uploads.expire()
        if rounds % 10 == 0:
            try:
                self.auth.sweep()
            except Exception:
                log.exception("the login module's sweep failed")
        if rounds % RETIRE_ROUNDS == 0:
            try:
                archived, deleted = self.chat.retire_workers()
                if archived or deleted:
                    log.info("workers' conversations: %d archived %s, %d deleted %s", len(archived), archived,
                             len(deleted), deleted)
                unsent = self.chat.drop_unsent_uploads()
                if unsent:
                    log.info("%d uploads that were never sent removed", unsent)
            except Exception:
                if not self.stopping.is_set():
                    log.exception("the workers' housekeeping failed")

    def stop(self) -> None:
        self.stopping.set()
        self.hub.close()
        with self._links_lock:
            for link in self.links.values():
                link.close()
        for server in self.servers:
            server.shutdown()
            server.server_close()
        self.chat.close()
        self.store.close()


def open_own_file(path: Path) -> Any:
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, os.O_RDONLY | nofollow | getattr(os, "O_BINARY", 0))
    except OSError:
        return None
    try:
        if not nofollow:
            seen = os.lstat(path)
            if not stat.S_ISREG(seen.st_mode) or not os.path.samestat(seen, os.fstat(fd)):
                os.close(fd)
                return None
        return open(fd, "rb")
    except OSError:
        os.close(fd)
        return None


def send_upload(handler: BaseRequestHandler, app: App, row: dict[str, Any], *, download: bool = False) -> None:
    path = app.uploads.file_path(row["path_id"])
    handle = open_own_file(path)
    if handle is None:
        raise HttpError(404, "NOT_FOUND", texts.NO_FILE)
    with handle:
        size = os.fstat(handle.fileno()).st_size
        span = byte_range(handler.headers.get_all("Range") or [], size)
        if span is False:
            raise HttpError(416, "RANGE_NOT_SATISFIABLE", texts.BAD_RANGE,
                            headers=(("Content-Range", f"bytes */{size}"),))
        first, last = span or (0, size - 1)
        content_type, inline = content_type_for(row["name"])
        handler.send_response(206 if span else 200)
        handler.send_header("Content-Type", content_type)
        handler.send_header("Content-Disposition", content_disposition(row["name"], inline and not download))
        handler.send_header("Accept-Ranges", "bytes")
        if span:
            handler.send_header("Content-Range", f"bytes {first}-{last}/{size}")
        handler.send_header("Content-Length", str(last - first + 1))
        for key, value in (*UPLOAD_HEADERS, *handler.extra_headers):
            handler.send_header(key, value)
        handler.end_headers()
        handle.seek(first)
        left = last - first + 1
        while left > 0 and (chunk := handle.read(min(CHUNK, left))):
            handler.wfile.write(chunk)
            left -= len(chunk)


FILES_NAME = "我的魔杖"


def named_in(language: str, app_name: str, rel: str, data: bytes) -> bytes:
    swaps: list[tuple[str, str]] = []
    if rel == "index.html":
        swaps.append((f"<title>{FILES_NAME}</title>", f"<title>{html.escape(app_name)}</title>"))
    elif rel == "manifest.webmanifest":
        name = json.dumps(app_name, ensure_ascii=False)
        swaps.append((f'"name": "{FILES_NAME}"', f'"name": {name}'))
        if app_name != FILES_NAME:
            swaps.append(('"short_name": "魔杖"', f'"short_name": {name}'))
        if language == "en":
            swaps.append(('"lang": "zh-CN"', '"lang": "en"'))
    for old, new in swaps:
        data = data.replace(old.encode("utf-8"), new.encode("utf-8"))
    return data


def static_file(app: App, raw_path: str) -> Response:
    root = Path(app.static_dir).resolve()
    rel = unquote(raw_path)
    segments = rel.split("/")
    if any(s in ("", ".", "..") or s.startswith(".") or "\\" in s or "\x00" in s for s in segments):
        raise HttpError(404, "NOT_FOUND", texts.NO_FILE)
    try:
        target = (root / rel).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise HttpError(404, "NOT_FOUND", texts.NO_FILE)
        content_type = STATIC_TYPES.get(target.suffix.lower())
        if content_type is None:
            raise HttpError(404, "NOT_FOUND", texts.NO_FILE)
        data = named_in(app.config.language, app.config.app_name, rel, target.read_bytes())
    except OSError:
        raise HttpError(404, "NOT_FOUND", texts.NO_FILE) from None
    return Response(200, data, [("Content-Type", content_type), *STATIC_HEADERS])


def serve(config: Config, make_auth: Callable[[Callable[[str], None]], Any]) -> int:
    app = App(config, make_auth)
    phone_port, bot_port = app.start()
    if config.local_bot:
        log.info("phone listener on %s:%d, bot listener on %s:%d", config.phone_host, phone_port, config.bot_host, bot_port)
    else:
        log.info("phone listener on %s:%d, no bot listener (local_bot is false)", config.phone_host, phone_port)
    if app.remote_port is not None:
        log.info("listener for Bots elsewhere on %s:%d", config.phone_host, app.remote_port)
    done = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: done.set())
    signal.signal(signal.SIGINT, lambda *_: done.set())
    done.wait()
    log.info("stopping")
    app.stop()
    return 0
