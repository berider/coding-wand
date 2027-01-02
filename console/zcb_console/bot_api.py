
from __future__ import annotations

import base64
import binascii
import json
import re
import select
import logging
import socket
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs

from . import multipart, topics
from .actions import turn_files
from .chat import MAX_BOARD_CHARS
from .config import BOARD_STREAM_ID, BOARD_STREAM_NAME, BOT_USER_ID, MAX_TOPIC_LENGTH, STREAM_ID, STREAM_NAME
from .errors import Refused
from .link import MAX_ANSWER_BYTES
from .server import App, BaseRequestHandler, HttpError, Request, Response, json_response, send_upload
from .uploads import UploadError

SERVER_VERSION = "10.0-console"
FEATURE_LEVEL = 300
MAX_NUM = 5000
MAX_ANSWER_CHARS = 2_000_000
MAX_POLL_BODY = 4096

log = logging.getLogger("zcb_console")


MAX_MACHINE_REQUESTS = 32
WARNING_SECONDS = 60.0
_now = time.monotonic


def _warn(app: App, what: str, machine: int, message: str, *args: Any) -> None:
    with app.machine_requests_lock:
        said, since = app.warned.get((what, machine), (None, 0))
        now = _now()
        if said is not None and now - said < WARNING_SECONDS:
            app.warned[(what, machine)] = (said, since + 1)
            return
        app.warned[(what, machine)] = (now, 0)
    log.warning(message + (" (%d more since the last such line)" if since else ""), *args, *((since,) if since else ()))


class BotHandler(BaseRequestHandler):
    machine: dict[str, Any] | None = None
    counted: int | None = None

    def after(self) -> None:
        if self.counted is not None:
            with self.app.machine_requests_lock:
                left = self.app.machine_requests.get(self.counted, 1) - 1
                if left > 0:
                    self.app.machine_requests[self.counted] = left
                else:
                    self.app.machine_requests.pop(self.counted, None)
            self.counted = None

    def error_payload(self, error: HttpError) -> dict[str, Any]:
        if self.machine is not None and (error.status in (403, 404) or error.code == "BAD_EVENT_QUEUE_ID"
                                         or error.message == "Invalid message(s)"):
            log.info("bot listener: refused %s of machine %d (%s): %s", error.code, self.machine["id"],
                     self.machine["name"], error.message)
        return {"result": "error", "msg": error.message, "code": error.code, **error.extra}

    def before(self, request: Request) -> None:
        self.machine = None
        header = request.headers.get("Authorization") or ""
        scheme, _, encoded = header.partition(" ")
        if scheme.lower() != "basic" or not encoded.strip():
            raise HttpError(401, "UNAUTHORIZED", "Not logged in: API authentication or user session required",
                            headers=(("WWW-Authenticate", 'Basic realm="bot"'),), close=True)
        try:
            decoded = base64.b64decode(encoded.strip(), validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            decoded = ""
        email, _, key = decoded.partition(":")
        machine = self.app.store.machine_by_credentials(email, key)
        if machine is None:
            named = next((row for row in self.app.store.machines() if row["email"] == email), None)
            if named is not None:
                _warn(self.app, "wrong key", named["id"], "bot listener: a wrong or revoked key for machine %d (%s)%s",
                      named["id"], named["name"], " (removed)" if named["removed"] is not None else "")
            raise HttpError(401, "INVALID_API_KEY", "Invalid API key",
                            headers=(("WWW-Authenticate", 'Basic realm="bot"'),), close=True)
        if self.behind_entrance and machine["id"] == BOT_USER_ID:
            _warn(self.app, "way in", BOT_USER_ID, "bot listener: machine 1's key at the way in for machines elsewhere, refused")
            raise HttpError(401, "INVALID_API_KEY", "Invalid API key",
                            headers=(("WWW-Authenticate", 'Basic realm="bot"'),), close=True)
        with self.app.machine_requests_lock:
            held = self.app.machine_requests.get(machine["id"], 0)
            if held >= MAX_MACHINE_REQUESTS:
                busy = True
            else:
                busy = False
                self.app.machine_requests[machine["id"]] = held + 1
                self.counted = machine["id"]
        if busy:
            _warn(self.app, "busy", machine["id"], "bot listener: machine %d (%s) has %d requests in hand already, refused",
                  machine["id"], machine["name"], held)
            raise HttpError(429, "TOO_MANY", "Too many requests in hand", close=True)
        self.machine = machine
        request.machine = machine["id"]


def ok(**fields: Any) -> Response:
    return json_response({"result": "success", "msg": "", **fields})


def bad(message: str, code: str = "BAD_REQUEST", status: int = 400, **extra: Any) -> HttpError:
    return HttpError(status, code, message, extra=extra)


def params(app: App, request: Request) -> dict[str, str]:
    values = dict(request.query)
    if request.method != "GET":
        raw = request.body(app.config.max_bot_body_bytes)
        if raw:
            content_type = (request.headers.get("Content-Type") or "").lower()
            if "application/x-www-form-urlencoded" not in content_type:
                raise bad("Unsupported body")
            try:
                form = parse_qs(raw.decode("utf-8"), keep_blank_values=True, strict_parsing=False)
            except UnicodeDecodeError:
                raise bad("Body is not UTF-8") from None
            values.update({k: v[-1] for k, v in form.items()})
    return values


def _json_value(raw: str | None) -> Any:
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        return raw


def _int(raw: str | None, name: str, default: int | None = None) -> int:
    value = _json_value(raw)
    if value is None and default is not None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise bad(f"Invalid {name}")
    return value


def _bool(raw: str | None, default: bool) -> bool:
    value = _json_value(raw)
    return value if isinstance(value, bool) else default


def _id(value: Any) -> int:
    if isinstance(value, str) and value.isascii() and value.isdigit():
        value = int(value[:20])
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 2**62 else -1


def server_settings(app: App, request: Request) -> Response:
    return ok(server_version=SERVER_VERSION, server_feature_level=FEATURE_LEVEL, server_merge_base=SERVER_VERSION,
              push_notifications_enabled=False, realm_uri=app.config.public_origin,
              realm_url=app.config.public_origin, realm_name=STREAM_NAME, authentication_methods={})


def profile(app: App, request: Request) -> Response:
    machine = app.store.machine(request.machine)
    return ok(user_id=request.machine, full_name=app.config.bot_name,
              email=machine["email"] if machine else app.config.bot_email,
              is_bot=True, is_admin=False, is_owner=False, is_guest=False, role=400, is_active=True,
              timezone="", date_joined="2030-01-01T00:00:00+00:00", avatar_url=None, max_message_id=0)


def subscriptions(app: App, request: Request) -> Response:
    return ok(subscriptions=[{
        "stream_id": stream_id, "name": name, "description": "", "invite_only": True,
        "is_web_public": False, "is_muted": False, "in_home_view": True, "color": "#76ce90",
        "history_public_to_subscribers": True, "date_created": 1893456000,
    } for stream_id, name in ((STREAM_ID, STREAM_NAME), (BOARD_STREAM_ID, BOARD_STREAM_NAME))],
        tells_across=True)


def board_topics(app: App, request: Request) -> Response:
    return ok(topics=[{"name": board["title"], "max_id": board["max_id"], "id": board["id"]} for board in app.store.boards()])


def tell_targets(app: App, request: Request) -> Response:
    values = params(app, request)
    topic = values.get("topic")
    if topic is None:
        raise bad("Missing topic", "REQUEST_VARIABLE_MISSING", var_name="topic")
    return ok(targets=app.chat.tell_targets(topics.cut(topic), request.machine, values.get("name")))


def register(app: App, request: Request) -> Response:
    params(app, request)
    queue = app.hub.register(request.machine)
    return ok(queue_id=queue.queue_id, last_event_id=-1,
              max_message_length=app.config.max_message_chars, max_topic_length=MAX_TOPIC_LENGTH,
              max_stream_name_length=60, max_stream_description_length=1024,
              event_queue_longpoll_timeout_seconds=int(app.config.longpoll_seconds) + 10,
              server_version=SERVER_VERSION, server_feature_level=FEATURE_LEVEL, server_merge_base=SERVER_VERSION,
              realm_allow_message_editing=True, realm_message_content_edit_limit_seconds=None,
              max_message_id=_max_message_id(app, request.machine))


def _max_message_id(app: App, machine: int) -> int:
    row = app.store.one("SELECT COALESCE(MAX(id), -1) AS n FROM messages WHERE machine_id = ?", machine)
    return int(row["n"]) if row else -1


def get_events(app: App, request: Request) -> Response:
    values = params(app, request)
    queue_id = values.get("queue_id") or ""
    last_event_id = _int(values.get("last_event_id"), "last_event_id", -1)
    block = not _bool(values.get("dont_block"), False)
    events = app.hub.poll(queue_id, last_event_id, block=block, timeout=app.config.longpoll_seconds,
                          gone=_left(request), machine=request.machine, most_chars=MAX_ANSWER_CHARS)
    if events is None:
        raise bad(f"Bad event queue ID: {queue_id}", "BAD_EVENT_QUEUE_ID", queue_id=queue_id)
    return ok(events=events, queue_id=queue_id)


def delete_queue(app: App, request: Request) -> Response:
    values = params(app, request)
    queue_id = values.get("queue_id") or ""
    if not app.hub.deregister(queue_id, request.machine):
        raise bad(f"Bad event queue ID: {queue_id}", "BAD_EVENT_QUEUE_ID", queue_id=queue_id)
    return ok()


def _names_boards(target: Any) -> bool:
    return target in (BOARD_STREAM_ID, str(BOARD_STREAM_ID), BOARD_STREAM_NAME)


def _board_narrow(app: App, raw: str | None) -> tuple[bool, dict[str, Any] | None]:
    narrow = _json_value(raw) if raw else []
    terms = [(term.get("operator"), term.get("operand"), bool(term.get("negated"))) if isinstance(term, dict)
             else (term[0], term[1], False) if isinstance(term, list) and len(term) == 2 else (None, None, False)
             for term in (narrow if isinstance(narrow, list) else [])]
    channels = [term for term in terms if term[0] in ("channel", "stream") and _names_boards(term[1])]
    if not channels:
        return False, None
    wanted = [term[1] for term in terms if term[0] in ("topic", "subject") and isinstance(term[1], str)]
    if len(terms) != 2 or len(wanted) != 1 or any(negated for _, _, negated in terms):
        raise bad("Only a board of this channel can be read: a channel and a topic", "BAD_NARROW")
    return True, next(iter(app.store.boards(topics.cut(wanted[0]))), None)


def _narrow_sql(app: App, raw: str | None, machine: int) -> tuple[str, list[Any]]:
    narrow = _json_value(raw) if raw else []
    if not isinstance(narrow, list):
        raise bad("Invalid narrow", "BAD_NARROW")
    clauses: list[str] = ["machine_id = ?"]
    args: list[Any] = [machine]
    for term in narrow:
        if isinstance(term, list) and len(term) == 2:
            operator, operand, negated = term[0], term[1], False
        elif isinstance(term, dict):
            operator, operand, negated = term.get("operator"), term.get("operand"), bool(term.get("negated"))
        else:
            raise bad("Invalid narrow", "BAD_NARROW")
        if negated:
            raise bad("Negated narrows are not supported here", "BAD_NARROW")
        if operator in ("channel", "stream"):
            if operand not in (STREAM_ID, str(STREAM_ID), STREAM_NAME):
                clauses.append("0")
        elif operator in ("topic", "subject"):
            if not isinstance(operand, str):
                raise bad("Invalid narrow", "BAD_NARROW")
            clauses.append("topic_key = ?")
            args.append(operand.casefold())
        elif operator in ("sender", "sender_id"):
            if isinstance(operand, str) and not operand.isdigit():
                own = app.store.machine(machine)
                sender = machine if own is not None and operand == own["email"] else _person_by_email(operand)
            else:
                sender = _id(operand)
            clauses.append("sender_id = ?")
            args.append(sender)
        elif operator == "has":
            if operand == "attachment":
                clauses.append("has_attachment = 1")
            else:
                raise bad(f"Invalid narrow operand: has:{operand}", "BAD_NARROW")
        elif operator == "id":
            clauses.append("id = ?")
            args.append(_id(operand))
        else:
            raise bad(f"Invalid narrow operator: {operator}", "BAD_NARROW")
    return " AND ".join(clauses), args


def _person_by_email(email: str) -> int:
    match = re.fullmatch(r"user(\d{1,15})@.*", email)
    return int(match.group(1)) if match else -1


def get_messages(app: App, request: Request) -> Response:
    values = params(app, request)
    anchor_value = _json_value(values.get("anchor", "newest"))
    newest = anchor_value == "newest"
    if newest:
        anchor = 2**62
    elif anchor_value in ("oldest", "first_unread"):
        anchor = 0
    elif isinstance(anchor_value, int) and not isinstance(anchor_value, bool) and abs(anchor_value) < 2**62:
        anchor = anchor_value
    else:
        raise bad("Invalid anchor")
    include_anchor = _bool(values.get("include_anchor"), True)
    num_before = _int(values.get("num_before"), "num_before", 0)
    num_after = _int(values.get("num_after"), "num_after", 0)
    if not 0 <= num_before <= MAX_NUM or not 0 <= num_after <= MAX_NUM:
        raise bad(f"Too many messages requested (maximum {MAX_NUM}).")
    of_boards, board = _board_narrow(app, values.get("narrow"))
    if of_boards:
        where, args = "conversation_id = ?", [board["id"] if board is not None else -1]
    else:
        where, args = _narrow_sql(app, values.get("narrow"), request.machine)
    store = app.store

    def side(compare: str, order: str, most: int) -> list[dict[str, Any]]:
        sizes = store.all(f"SELECT id, LENGTH(content) AS n FROM messages WHERE {where} AND id {compare} ? "
                          f"ORDER BY id {order} LIMIT ?", *args, anchor, most) if most else []
        fits, total = 0, 0
        for size in sizes:
            if fits and total + size["n"] > MAX_ANSWER_CHARS:
                break
            fits, total = fits + 1, total + size["n"]
        return store.all(f"SELECT * FROM messages WHERE {where} AND id {compare} ? ORDER BY id {order} LIMIT ?",
                         *args, anchor, fits) if fits else []

    before = side("<", "DESC", num_before)
    at = store.all(f"SELECT * FROM messages WHERE {where} AND id = ?", *args, anchor) if include_anchor else []
    after = side(">", "ASC", num_after)
    older = store.one(f"SELECT COUNT(*) AS n FROM messages WHERE {where} AND id < ?", *args, anchor)["n"]
    newer = store.one(f"SELECT COUNT(*) AS n FROM messages WHERE {where} AND id > ?", *args, anchor)["n"]
    rows = list(reversed(before)) + at + after
    return ok(messages=[app.chat.server_message(row, board) for row in rows],
              anchor=anchor, found_anchor=bool(at), found_oldest=older <= len(before),
              found_newest=newest or newer <= len(after), history_limited=False)


def _chat(func, *args, **kwargs):
    try:
        return func(*args, **kwargs)
    except Refused as error:
        raise bad(error.message, error.code, error.status) from None


def send_message(app: App, request: Request) -> Response:
    values = params(app, request)
    kind = values.get("type", "stream")
    if kind not in ("stream", "channel"):
        raise bad("Only channel messages are supported here")
    target = _json_value(values.get("to"))
    if isinstance(target, list) and len(target) == 1:
        target = target[0]
    to_board = _names_boards(target)
    if not to_board and target not in (STREAM_ID, str(STREAM_ID), STREAM_NAME):
        raise bad("Invalid channel ID", "STREAM_DOES_NOT_EXIST")
    topic = values.get("topic", values.get("subject"))
    if topic is None:
        raise bad("Missing topic", "REQUEST_VARIABLE_MISSING", var_name="topic")
    topic = topics.cut(topic)
    content = values.get("content")
    if content is None or not content.strip():
        raise bad("Message must not be empty")
    if len(content) > (MAX_BOARD_CHARS if to_board else app.config.max_message_chars):
        raise bad("Message is too long")
    if to_board:
        return ok(id=_chat(app.chat.board_send, topic, content, request.machine))
    message_id = _chat(app.chat.bot_send, topic, content, request.machine,
                       turn_files(_json_value(values.get("files"))))
    return ok(id=message_id)


def update_message(app: App, request: Request, message_id: str) -> Response:
    values = params(app, request)
    if values.get("topic") is not None or values.get("stream_id") is not None:
        raise bad("Moving messages is not supported here")
    content = values.get("content")
    if content is None:
        return ok()
    if len(content) > app.config.max_message_chars:
        raise bad("Message is too long")
    _chat(app.chat.bot_edit, int(message_id), content, request.machine)
    return ok()


def reaction(app: App, request: Request, message_id: str) -> Response:
    values = params(app, request)
    name = values.get("emoji_name")
    if not name or len(name) > 60 or not re.fullmatch(r"[\w+\-]+", name):
        raise bad("Invalid emoji name")
    _chat(app.chat.bot_react, int(message_id), name, remove=request.method == "DELETE", machine=request.machine)
    return ok()


def upload_file(app: App, request: Request) -> Response:
    length = request.length()
    if length is None:
        raise bad("Content-Length required", status=411)
    overhead = 64 * 1024
    if length > app.config.max_upload_bytes + overhead:
        raise bad(f"File too large (max {app.config.max_upload_bytes} bytes)")
    try:
        boundary = multipart.boundary_of(request.headers.get("Content-Type") or "")
        app.uploads.reserve(min(length, app.config.max_upload_bytes), request.machine)
    except multipart.MultipartError as error:
        raise bad(str(error)) from None
    except UploadError as error:
        raise bad("Upload would exceed your organization's upload quota." if error.code == "STORAGE_FULL"
                  else "File too large") from None
    parsed = None
    try:
        parsed = multipart.parse(request.handler.rfile, length, boundary,
                                 max_file_bytes=app.config.max_upload_bytes, open_temp=app.uploads.temp_file)
        request.mark_consumed()
        if len(parsed.files) != 1:
            raise bad("You must specify a file" if not parsed.files else "You may only upload one file at a time")
        part = parsed.files[0]
        if part.size == 0:
            raise bad("The file arrived empty (0 bytes); nothing was stored")
        stored = app.uploads.adopt(part.path, part.filename, request.machine)
    except multipart.MultipartError as error:
        raise bad(f"Invalid upload: {error}") from None
    except BaseException:
        if parsed is not None:
            for part in parsed.files:
                part.path.unlink(missing_ok=True)
        raise
    finally:
        app.uploads.release(min(length, app.config.max_upload_bytes), request.machine)
    return ok(uri=stored.url, url=stored.url, filename=stored.name)


def user_upload(app: App, request: Request) -> None:
    row = app.uploads.lookup(request.path)
    if row is None or not app.store.machine_may_read_upload(request.machine, row):
        raise bad("File not found", "NOT_FOUND", 404)
    send_upload(request.handler, app, row)
    return None


def _link_fields(request: Request, limit: int) -> dict[str, Any]:
    if (request.length() or 0) > limit:
        request.discard(4 * limit)
        raise bad(f"Body too large (max {limit} bytes)", "TOO_LARGE", 413)
    raw = request.body(limit)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise bad("Body is not UTF-8") from None
    if "application/x-www-form-urlencoded" in (request.headers.get("Content-Type") or "").lower():
        return {key: _json_value(values[-1]) for key, values in parse_qs(text, keep_blank_values=True).items()}
    try:
        data = json.loads(text) if text.strip() else {}
    except (ValueError, RecursionError):
        raise bad("Body is not valid JSON") from None
    if not isinstance(data, dict):
        raise bad("Body must be a JSON object")
    return data


def _left(request: Request) -> Callable[[], bool]:
    connection = request.handler.connection

    def gone() -> bool:
        try:
            if not select.select([connection], [], [], 0)[0]:
                return False
            return connection.recv(1, socket.MSG_PEEK) == b""
        except ValueError:
            return False
        except OSError:
            return True

    return gone


def link_poll(app: App, request: Request) -> Response:
    wait = _link_fields(request, MAX_POLL_BODY).get("wait", 25)
    if isinstance(wait, bool) or not isinstance(wait, (int, float)):
        wait = 25
    return ok(queries=app.link_for(request.machine).poll(float(wait), _left(request)))


def link_answer(app: App, request: Request) -> Response:
    fields = _link_fields(request, MAX_ANSWER_BYTES)
    app.link_for(request.machine).answer(fields.get("id"), {"ok": fields.get("ok") is True, "data": fields.get("data"),
                                       "code": fields.get("code"), "msg": fields.get("msg")})
    return ok()


ROUTES = [
    ("GET", re.compile(r"/api/v1/server_settings"), server_settings),
    ("GET", re.compile(r"/api/v1/users/me"), profile),
    ("GET", re.compile(r"/api/v1/users/me/subscriptions"), subscriptions),
    ("GET", re.compile(rf"/api/v1/users/me/{BOARD_STREAM_ID}/topics"), board_topics),
    ("GET", re.compile(r"/api/v1/zcb/tell/targets"), tell_targets),
    ("POST", re.compile(r"/api/v1/register"), register),
    ("GET", re.compile(r"/api/v1/events"), get_events),
    ("DELETE", re.compile(r"/api/v1/events"), delete_queue),
    ("GET", re.compile(r"/api/v1/messages"), get_messages),
    ("POST", re.compile(r"/api/v1/messages"), send_message),
    ("PATCH", re.compile(r"/api/v1/messages/(\d{1,15})"), update_message),
    ("POST", re.compile(r"/api/v1/messages/(\d{1,15})/reactions"), reaction),
    ("DELETE", re.compile(r"/api/v1/messages/(\d{1,15})/reactions"), reaction),
    ("POST", re.compile(r"/api/v1/user_uploads"), upload_file),
    ("POST", re.compile(r"/api/v1/zcb/link/poll"), link_poll),
    ("POST", re.compile(r"/api/v1/zcb/link/answer"), link_answer),
    ("GET", re.compile(r"/user_uploads/.+"), user_upload),
]
BotHandler.routes = ROUTES
