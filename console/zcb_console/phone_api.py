
from __future__ import annotations

import json
import logging
import ntpath
import posixpath
import re
import time
from typing import Any

from . import __version__, texts
from .actions import buttons_for, clean_directory, inside
from .config import BACKENDS
from .errors import Refused
from .link import LinkError
from .release import UNFINISHED, is_commit
from .server import (
    API_HEADERS, BASE_HEADERS, PAGE_CSP, App, BaseRequestHandler, HttpError, Request, Response, dumps, json_response,
    send_upload, static_file,
)
from .uploads import PART_BYTES, UploadError, clean_name, speed

log = logging.getLogger("zcb_console")

AUTH_PATH = re.compile(r"/auth(?:/.*)?")
AUTH_MAX_BODY = 64 * 1024


class PhoneHandler(BaseRequestHandler):
    behind_entrance = True

    def error_payload(self, error: HttpError) -> dict[str, Any]:
        return {"error": error.message, "code": error.code, **error.extra}

    def before(self, request: Request) -> None:
        if AUTH_PATH.fullmatch(request.path):
            parts = request.path.split("/")[1:]
            if "%" in request.path or "" in parts[:-1] or any(part in (".", "..") for part in parts):
                raise HttpError(404, "NOT_FOUND", texts.NOT_FOUND, close=True)
            return
        if request.path.startswith(("/c/", "/user_uploads/")):
            if any(site.strip().lower() not in ("same-origin", "none")
                   for site in request.headers.get_all("Sec-Fetch-Site") or []):
                raise HttpError(403, "BAD_ORIGIN", texts.BAD_ORIGIN)
        if request.method not in ("GET", "HEAD"):
            if request.headers.get("X-ZCB") != "1":
                raise HttpError(403, "BAD_ORIGIN", texts.BAD_ORIGIN)
            origin = request.headers.get("Origin")
            if origin is not None and origin != self.app.config.public_origin:
                raise HttpError(403, "BAD_ORIGIN", texts.BAD_ORIGIN)


def require(app: App, request: Request) -> tuple[Any, dict[str, Any]]:
    identity = app.auth.check(request.headers)
    if identity is None:
        raise HttpError(401, "LOGIN", texts.LOGIN)
    if getattr(identity, "set_cookie", None):
        request.handler.extra_headers.append(("Set-Cookie", identity.set_cookie))
    person = app.store.person_by_auth(identity.user_id)
    if person is None:
        raise HttpError(403, "FORBIDDEN", texts.NO_PERSON)
    if bool(person["owner"]) != (identity.role == "owner"):
        app.store.set_owner(person["id"], identity.role == "owner")
        person["owner"] = 1 if identity.role == "owner" else 0
    return identity, person


def _owner_only(identity: Any) -> None:
    if identity.role != "owner":
        raise HttpError(403, "FORBIDDEN", texts.OWNER_ONLY)


def _audit(app: App, request: Request, identity: Any, action: str, detail: str) -> None:
    try:
        app.auth.audit(identity, action, detail, app.client_address(request))
    except Exception:
        log.exception("could not write the audit line for %s", action)


def _json_body(app: App, request: Request) -> dict[str, Any]:
    raw = request.body(app.config.max_body_bytes)
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        raise HttpError(400, "BAD_REQUEST", texts.BAD_JSON) from None
    if not isinstance(data, dict):
        raise HttpError(400, "BAD_REQUEST", texts.NOT_AN_OBJECT)
    return data


def _call(func, *args, **kwargs):
    try:
        return func(*args, **kwargs)
    except Refused as error:
        raise HttpError(error.status, error.code, error.message) from None


def _int_param(request: Request, name: str, default: int | None) -> int | None:
    raw = request.query.get(name)
    if raw is None or raw == "":
        return default
    if not re.fullmatch(r"[0-9]{1,15}", raw):
        raise HttpError(400, "BAD_REQUEST", texts.NOT_A_NUMBER.format(name=name))
    return int(raw)


def _limit_param(request: Request, default: int, most: int = 100) -> int:
    limit = _int_param(request, "limit", default)
    if limit is None or not 1 <= limit <= most:
        raise HttpError(400, "BAD_REQUEST", texts.BAD_LIMIT.format(most=most))
    return limit


def _conversation(app: App, person: dict[str, Any], request: Request) -> dict[str, Any]:
    conversation_id = _int_param(request, "conversation", None)
    if conversation_id is None:
        raise HttpError(400, "BAD_REQUEST", texts.BAD_FIELD.format(name="conversation"))
    return _call(app.chat.mine, person, conversation_id)


def _machine(app: App, person: dict[str, Any], request: Request, *, root: bool = True) -> dict[str, Any]:
    return _call(app.chat.machine_of, person, _int_param(request, "machine", 1), root=root)


def _topic(app: App, person: dict[str, Any], request: Request) -> tuple[str, int]:
    conversation = _call(app.chat.live, _call(app.chat.theirs, _conversation(app, person, request)))
    return conversation["topic"], conversation["machine_id"]


def me(app: App, request: Request) -> Response:
    identity, person = require(app, request)
    return json_response({
        "user": {"id": identity.user_id, "name": identity.user_name, "role": identity.role},
        "person": {"id": person["id"]},
        "device": {"id": identity.device_id, "name": identity.device_name},
        "app": {"name": app.config.app_name, "version": __version__, "language": app.config.language},
        "limits": {"max_upload_bytes": app.config.max_upload_bytes, "max_message_chars": app.config.max_message_chars},
        "bot": {"connected": app.bot_connected()},
        "machines": app.machines_view(person["id"]),
    })


def conversations(app: App, request: Request) -> Response:
    _, person = require(app, request)
    archived = request.query.get("archived") == "1"
    return json_response({"conversations": app.chat.conversation_views(person["id"], archived=archived)})


def _made(app: App, conversation: dict[str, Any]) -> Response:
    answer: dict[str, Any] = {"conversation": app.chat.conversation_view(conversation)}
    if not app.bot_connected(conversation["machine_id"]):
        answer["bot_away"] = True
    return json_response(answer)


def new(app: App, request: Request) -> Response:
    identity, person = require(app, request)
    data = _json_body(app, request)
    conversation = _call(app.chat.new, person, data.get("backend"), data.get("cwd"), data.get("title"),
                         data.get("model"), data.get("effort"), data.get("machine"))
    _audit(app, request, identity, "new", f"conversation={conversation['id']} backend={conversation['backend']}")
    return _made(app, conversation)


def attach(app: App, request: Request) -> Response:
    identity, person = require(app, request)
    _owner_only(identity)
    data = _json_body(app, request)
    conversation = _call(app.chat.attach, person, data.get("backend"), data.get("session_id"), data.get("title"),
                         data.get("machine"))
    _audit(app, request, identity, "attach", f"conversation={conversation['id']} backend={conversation['backend']}")
    return _made(app, conversation)


def board_new(app: App, request: Request) -> Response:
    identity, person = require(app, request)
    _owner_only(identity)
    conversation = _call(app.chat.board_new, person, _json_body(app, request).get("title"))
    _audit(app, request, identity, "board", f"conversation={conversation['id']}")
    return json_response({"conversation": app.chat.conversation_view(conversation)})


def rename(app: App, request: Request) -> Response:
    identity, person = require(app, request)
    data = _json_body(app, request)
    conversation = _call(app.chat.rename, person, data.get("conversation"), data.get("title"))
    _audit(app, request, identity, "rename", f"conversation={conversation['id']}")
    return json_response({"conversation": app.chat.conversation_view(conversation)})


def archive(app: App, request: Request) -> Response:
    identity, person = require(app, request)
    data = _json_body(app, request)
    conversation = _call(app.chat.archive, person, data.get("conversation"), data.get("archived"))
    _audit(app, request, identity, "archive", f"conversation={conversation['id']} archived={conversation['archived']}")
    return json_response({"conversation": app.chat.conversation_view(conversation)})


def pin(app: App, request: Request) -> Response:
    identity, person = require(app, request)
    data = _json_body(app, request)
    conversation = _call(app.chat.pin, person, data.get("conversation"), data.get("pinned"))
    _audit(app, request, identity, "pin",
           f"conversation={conversation['id']} pinned={0 if conversation['pinned'] is None else 1}")
    return json_response({"conversation": app.chat.conversation_view(conversation)})


def read(app: App, request: Request) -> Response:
    _, person = require(app, request)
    _call(app.chat.read, person, _json_body(app, request).get("conversation"))
    return json_response({})


def messages(app: App, request: Request) -> Response:
    _, person = require(app, request)
    conversation = _conversation(app, person, request)
    places = {name: _int_param(request, name, None) for name in ("before", "after", "around")}
    if sum(value is not None for value in places.values()) > 1:
        raise HttpError(400, "BAD_REQUEST", texts.ONE_PLACE)
    found = app.store.window(conversation["id"], _limit_param(request, 50), **places)
    if found is None:
        raise HttpError(404, "NOT_FOUND", texts.NO_MESSAGE)
    rows, has_more, has_newer = found
    return json_response({"messages": [app.chat.message_view(row, person["id"]) for row in rows],
                          "has_more": has_more, "has_newer": has_newer})


def search(app: App, request: Request) -> Response:
    _, person = require(app, request)
    return json_response(_call(app.chat.search, person, request.query.get("q"),
                               _int_param(request, "conversation", None), _int_param(request, "before", None),
                               archived=request.query.get("archived") == "1", kind=request.query.get("kind", "messages")))


def search_file(app: App, request: Request) -> Response:
    _, person = require(app, request)
    conversation, upload_id = _int_param(request, "conversation", None), _int_param(request, "upload", None)
    if conversation is None or upload_id is None:
        raise HttpError(400, "BAD_REQUEST",
                        texts.BAD_FIELD.format(name="conversation" if conversation is None else "upload"))
    return json_response({"message": _call(app.chat.file_message, person, conversation, upload_id)})


def _posted(app: App, message_id: int, machine: int | None = None) -> Response:
    if machine is None:
        row = app.store.message(message_id)
        machine = row["machine_id"] if row is not None else 1
    return json_response({"id": message_id} if app.bot_connected(machine) else {"id": message_id, "bot_away": True})


def send(app: App, request: Request) -> Response:
    identity, person = require(app, request)
    data = _json_body(app, request)
    message_id = _call(app.chat.send, person, data.get("conversation"), data.get("content"), data.get("client_id"),
                       data.get("uploads"), fresh=identity.fresh is True, owner=identity.role == "owner")
    _audit(app, request, identity, "send", f"conversation={data.get('conversation')} message={message_id}")
    return _posted(app, message_id)


def _act(app: App, request: Request, identity: Any, person: dict[str, Any], conversation_id: Any, name: Any,
         args: Any) -> Response:
    message_id = _call(app.chat.action, person, conversation_id, name, args, fresh=identity.fresh is True,
                       owner=identity.role == "owner")
    _audit(app, request, identity, "action", f"{name} conversation={conversation_id} message={message_id}")
    return _posted(app, message_id)


def action(app: App, request: Request) -> Response:
    identity, person = require(app, request)
    data = _json_body(app, request)
    return _act(app, request, identity, person, data.get("conversation"), data.get("action"), data.get("args"))


def stop(app: App, request: Request) -> Response:
    identity, person = require(app, request)
    return _act(app, request, identity, person, _json_body(app, request).get("conversation"), "stop", None)


def buttons(app: App, request: Request) -> Response:
    identity, person = require(app, request)
    conversation = _conversation(app, person, request)
    owner = identity.role == "owner"
    builtin = buttons_for(conversation["backend"], owner=owner)
    for row in builtin:
        if row["name"] == "send":
            row["files"] = app.chat.recent_files(conversation["id"])
        elif row["name"] == "board":
            row["boards"] = [{"id": board["id"], "title": board["title"]} for board in app.store.boards()]
    builtin = [row for row in builtin if row.get("boards") != []]
    return json_response({"builtin": builtin,
                          "custom": app.buttons.for_conversation(conversation["backend"], owner=owner)})


def _upload_error(error: UploadError) -> HttpError:
    return HttpError(error.status, error.code, error.message, extra=error.extra)


def upload(app: App, request: Request) -> Response:
    identity, person = require(app, request)
    name = request.query.get("name", "")
    if not name or len(name.encode("utf-8", "replace")) > 1000:
        raise HttpError(400, "BAD_REQUEST", texts.NO_FILE_NAME)
    length = request.length()
    if length is None:
        raise HttpError(411, "LENGTH_REQUIRED", texts.LENGTH_REQUIRED)
    try:
        with app.uploads.receiving(person["id"]):
            stored = _receive(app, request, person, name, length)
    except UploadError as error:
        raise _upload_error(error) from None
    _audit(app, request, identity, "upload", f"upload={stored.id} bytes={stored.size}")
    return json_response(stored.view())


def _too_slow(reader: Any, error: UploadError) -> UploadError:
    return UploadError(408, "TOO_SLOW", texts.UPLOAD_TOO_SLOW) if reader.late else error


def _receive(app: App, request: Request, person: dict[str, Any], name: str, length: int) -> Any:
    app.uploads.rate_check(person["id"], app.config.uploads_per_minute)
    app.uploads.reserve(length, person["id"])
    reader = app.uploads.body(request.handler, length)
    began = time.monotonic()
    try:
        try:
            temp = app.uploads.write_stream(reader, length)
        except (UploadError, OSError) as error:
            seconds = time.monotonic() - began
            log.info("upload broke%s: person %d, %d of %d bytes in %.1f s (%s)", " (too slow)" if reader.late else "",
                     person["id"], reader.count, length, seconds, speed(reader.count, seconds))
            if isinstance(error, UploadError):
                raise _too_slow(reader, error) from None
            raise
        request.mark_consumed()
        seconds = time.monotonic() - began
        stored = app.uploads.adopt(temp, clean_name(name), person["id"])
        log.info("upload: person %d, %d bytes in %.1f s (%s)", person["id"], length, seconds, speed(length, seconds))
        return stored
    finally:
        app.uploads.release(length, person["id"])


def upload_start(app: App, request: Request) -> Response:
    _, person = require(app, request)
    data = _json_body(app, request)
    name, size = data.get("name"), data.get("size")
    try:
        if not isinstance(name, str) or not name or len(name.encode("utf-8")) > 1000:
            raise HttpError(400, "BAD_REQUEST", texts.NO_FILE_NAME)
    except UnicodeEncodeError:
        raise HttpError(400, "BAD_REQUEST", texts.BAD_FILE_NAME) from None
    if type(size) is not int or size < 1:
        raise HttpError(400, "BAD_REQUEST", texts.BAD_FILE_SIZE)
    try:
        record = app.uploads.start(person["id"], name, size, app.config.uploads_per_minute)
    except UploadError as error:
        raise _upload_error(error) from None
    return json_response({"id": record.id, "offset": 0, "size": size, "chunk": PART_BYTES})


def upload_part(app: App, request: Request) -> Response:
    identity, person = require(app, request)
    length = request.length()
    if length is None:
        raise HttpError(411, "LENGTH_REQUIRED", texts.LENGTH_REQUIRED)
    reader = app.uploads.body(request.handler, length)
    try:
        with app.uploads.receiving(person["id"]):
            begun = app.uploads.begin_part(person["id"], request.query.get("id", ""), request.query.get("offset", ""),
                                           length, reader.stop)
            if isinstance(begun, dict):
                return json_response(begun)
            record, token = begun
            answer = app.uploads.write_part(record, token, reader, length)
    except UploadError as error:
        raise _upload_error(_too_slow(reader, error)) from None
    request.mark_consumed()
    if answer.get("done"):
        _audit(app, request, identity, "upload", f"upload={answer['id']} bytes={answer['size']}")
    return json_response(answer)


def upload_state(app: App, request: Request) -> Response:
    _, person = require(app, request)
    try:
        return json_response(app.uploads.state(person["id"], request.query.get("id", "")))
    except UploadError as error:
        raise _upload_error(error) from None


def upload_cancel(app: App, request: Request) -> Response:
    _, person = require(app, request)
    upload_id = _json_body(app, request).get("id")
    if isinstance(upload_id, str):
        app.uploads.cancel(person["id"], upload_id)
    return json_response({})


def user_upload(app: App, request: Request) -> None:
    _, person = require(app, request)
    row = app.uploads.lookup(request.path)
    if row is None or not app.store.may_read_upload(person["id"], row):
        raise HttpError(404, "NOT_FOUND", texts.NO_FILE)
    send_upload(request.handler, app, row, download=request.query.get("download") == "1")
    return None


def events(app: App, request: Request) -> None:
    identity, person = require(app, request)
    handler = request.handler
    sub = app.hub.subscribe(person["id"], identity.session_id)
    session, role = identity.session_id, identity.role
    handler.close_connection = True
    try:
        handler.send_response(200)
        for key, value in (("Content-Type", "text/event-stream; charset=utf-8"), *API_HEADERS,
                           ("X-Accel-Buffering", "no"), *handler.extra_headers, ("Connection", "close")):
            handler.send_header(key, value)
        handler.end_headers()
        handler.wfile.write(b": connected\n\n")
        handler.wfile.flush()
        while True:
            batch = app.hub.next_events(sub, app.config.ping_seconds)
            if batch is None:
                break
            current = app.auth.check(request.headers, renew=False)
            if current is None or current.session_id != session:
                break
            if current.role != role:
                break
            out = b"".join(b"event: " + name.encode("ascii") + b"\ndata: " + dumps(data) + b"\n\n"
                           for name, data in batch) or b": ping\n\n"
            handler.wfile.write(out)
            handler.wfile.flush()
    except OSError:
        pass
    finally:
        app.hub.unsubscribe(sub)
    return None


def _ask(app: App, person: dict[str, Any], op: str, args: dict[str, Any], machine: int = 1) -> dict[str, Any]:
    try:
        return app.link_for(machine).ask(op, args, who=person["id"])
    except LinkError as error:
        if error.code == "BOT_AWAY":
            raise HttpError(502, "BOT_AWAY", texts.BOT_AWAY) from None
        if error.code == "TIMEOUT":
            raise HttpError(502, "BOT_TIMEOUT", texts.BOT_TIMEOUT) from None
        if error.code == "TOO_MANY":
            raise HttpError(429, "TOO_MANY", texts.TOO_MANY_QUERIES) from None
        log.warning("the Bot answered %s with %s", op, error.code)
        raise HttpError(502, "BOT_ERROR", error.msg or texts.BOT_ERROR) from None


def commands(app: App, request: Request) -> Response:
    _, person = require(app, request)
    topic, machine = _topic(app, person, request)
    data = _ask(app, person, "commands.list", {"topic": topic}, machine)
    if isinstance(data.get("commands"), list) and data["commands"]:
        data["empty"] = None
    else:
        data["empty"] = "none_to_offer" if data.get("source") in ("cli", "table") else "not_reported"
    return json_response(data)


def info(app: App, request: Request) -> Response:
    identity, person = require(app, request)
    topic, machine = _topic(app, person, request)
    data = _ask(app, person, "session.info", {"topic": topic}, machine)
    if identity.role != "owner":
        data.pop("account", None)
    return json_response(data)


def history(app: App, request: Request) -> Response:
    _, person = require(app, request)
    topic, machine = _topic(app, person, request)
    before = request.query.get("before") or None
    if before is not None and len(before) > 500:
        raise HttpError(400, "BAD_REQUEST", texts.BAD_FIELD.format(name="before"))
    return json_response(_ask(app, person, "history.read", {"topic": topic, "before": before,
                                                            "limit": _limit_param(request, 20)}, machine))


def retry(app: App, request: Request) -> Response:
    identity, person = require(app, request)
    conversation, _ = _call(app.chat.creation_line, person, _json_body(app, request).get("conversation"))
    if _ask(app, person, "session.info", {"topic": conversation["topic"]}, conversation["machine_id"]).get("bound") is True:
        raise HttpError(409, "BOUND", texts.BOUND)
    message_id = _call(app.chat.retry, person, conversation["id"])
    _audit(app, request, identity, "retry", f"conversation={conversation['id']} message={message_id}")
    return _posted(app, message_id, conversation["machine_id"])


def fork(app: App, request: Request) -> Response:
    identity, person = require(app, request)
    data = _json_body(app, request)
    source, _, _ = _call(app.chat.fork_source, person, data.get("conversation"), data.get("title"), data.get("back"))
    told = _ask(app, person, "session.info", {"topic": source["topic"]}, source["machine_id"])
    if told.get("bound") is not True or not told.get("session_id"):
        raise HttpError(409, "UNBOUND", texts.FORK_UNBOUND)
    if told.get("state") == "running":
        raise HttpError(409, "RUNNING", texts.FORK_RUNNING)
    branch = _call(app.chat.fork, person, source["id"], data.get("title"), data.get("back"))
    _audit(app, request, identity, "fork", f"conversation={source['id']} branch={branch['id']}")
    return json_response({"conversation": app.chat.conversation_view(branch)})


def sessions(app: App, request: Request) -> Response:
    identity, person = require(app, request)
    _owner_only(identity)
    backend = request.query.get("backend") or None
    query = request.query.get("q", "")
    if backend not in (None, *BACKENDS):
        raise HttpError(400, "BAD_REQUEST", texts.BAD_BACKEND)
    if len(query) > 200:
        raise HttpError(400, "BAD_REQUEST", texts.BAD_FIELD.format(name="q"))
    machine = _machine(app, person, request, root=False)["id"]
    data = _ask(app, person, "sessions.list", {"backend": backend, "query": query, "limit": _limit_param(request, 30),
                                               "offset": _int_param(request, "offset", 0)}, machine)
    for session in data.get("sessions") if isinstance(data.get("sessions"), list) else []:
        if isinstance(session, dict):
            topic = session.get("topic")
            bound = app.store.conversation_by_topic(topic, machine) if isinstance(topic, str) else None
            mine = bound is not None and app.store.conversation_of(person["id"], bound["id"]) is not None
            session["conversation"] = bound["id"] if mine else None
            session["bound"] = isinstance(topic, str) and bool(topic)
    return json_response(data)


def usage(app: App, request: Request) -> Response:
    identity, person = require(app, request)
    _owner_only(identity)
    data = _ask(app, person, "usage.read", {}, _machine(app, person, request, root=False)["id"])
    text, at = data.get("text"), data.get("at")
    return json_response({
        "text": text if isinstance(text, str) else "",
        "at": at if isinstance(at, (int, float)) and not isinstance(at, bool) else None,
        "pending": data.get("pending") is True,
    })


def choices(app: App, request: Request) -> Response:
    _, person = require(app, request)
    machine = _machine(app, person, request)
    data = _ask(app, person, "choices", {}, machine["id"])
    roots, paths = app.store.roots(person["id"], machine["id"]), machine["paths"]
    bots = [path for path in data.get("workspace_roots") if isinstance(path, str)] \
        if isinstance(data.get("workspace_roots"), list) else []
    usable = [path for path in bots if inside(path, roots, paths)] + [root for root in roots if inside(root, bots, paths)]
    data["workspace_roots"] = list(dict.fromkeys(usable))
    recent = data.get("recent_dirs") if isinstance(data.get("recent_dirs"), list) else []
    data["recent_dirs"] = [path for path in recent if isinstance(path, str) and inside(path, roots, paths)]
    return json_response(data)


DIRS_MAX = 500


def dirs(app: App, request: Request) -> Response:
    _, person = require(app, request)
    machine = _machine(app, person, request)
    roots, paths = app.store.roots(person["id"], machine["id"]), machine["paths"]
    path = clean_directory(request.query.get("path"), paths)
    if path is None:
        raise HttpError(400, "BAD_REQUEST", texts.BAD_CWD)
    if not inside(path, roots, paths):
        raise HttpError(403, "FORBIDDEN", texts.CWD_OUTSIDE)
    data = _ask(app, person, "dirs.list", {"path": path, "roots": roots}, machine["id"])
    if data.get("allowed") is not True:
        raise HttpError(403, "FORBIDDEN", texts.CWD_OUTSIDE)
    if data.get("found") is not True:
        raise HttpError(404, "NOT_FOUND", texts.NO_DIRECTORY)
    listed = data.get("dirs") if isinstance(data.get("dirs"), list) else []
    join = ntpath.join if paths == "windows" else posixpath.join
    names = [name for name in listed if isinstance(name, str) and name not in ("", ".", "..") and "/" not in name
             and not (paths == "windows" and "\\" in name) and clean_directory(join(path, name), paths) == join(path, name)]
    return json_response({"path": path, "dirs": names[:DIRS_MAX],
                          "cut": data.get("cut") is True or len(names) > DIRS_MAX})


CODE = re.compile(r"[0-9]{6}")


def _repo_news(app: App, person: dict[str, Any], installed: str | None) -> dict[str, Any]:
    try:
        data = app.link_for(1).ask("repo.news", {"installed": installed}, who=person["id"])
    except LinkError as error:
        if error.code in ("BOT_AWAY", "TIMEOUT"):
            return {"state": "bot_away" if error.code == "BOT_AWAY" else "bot_timeout"}
        if error.code != "TOO_MANY":
            log.warning("the Bot answered repo.news with %s", error.code)
        return {"state": "error"}
    if data.get("state") == "ok" and not is_commit(data.get("head")):
        return {"state": "error"}
    return data


def version(app: App, request: Request) -> Response:
    identity, person = require(app, request)
    _owner_only(identity)
    told = app.release.view()
    if not app.config.local_bot:
        return json_response({"installed": told["installed"], "repo": {"state": "none"}, "previous": None,
                              "release": told["release"]})
    if told["release"] is not None and told["release"]["state"] in UNFINISHED:
        repo: dict[str, Any] = {"state": "busy"}
    else:
        repo = _repo_news(app, person, told["installed"])
    app.release.offer(repo.get("head") if repo.get("state") == "ok" else None, told["previous"])
    return json_response({"installed": told["installed"], "repo": repo, "previous": told["previous"],
                          "release": told["release"]})


def _cookie_cleared(auth: Any) -> tuple[str, str]:
    secure = "" if auth.insecure_cookies else " Secure;"
    return ("Set-Cookie", f"{auth.cookie_name}=; HttpOnly;{secure} SameSite=Strict; Path=/; Max-Age=0")


def release(app: App, request: Request) -> Response:
    identity, person = require(app, request)
    _owner_only(identity)
    data = _json_body(app, request)
    commit, code = data.get("commit"), data.get("code")
    if not is_commit(commit):
        raise HttpError(400, "BAD_REQUEST", texts.BAD_FIELD.format(name="commit"))
    if not (isinstance(code, str) and CODE.fullmatch(code)):
        raise HttpError(400, "BAD_REQUEST", texts.BAD_FIELD.format(name="code"))

    def take_code() -> None:
        said = app.auth.verify(identity, code, app.client_address(request))
        if said == "ok":
            return
        if said == "locked":
            raise Refused(429, "TOO_MANY", texts.CODE_LOCKED)
        if said == "gone":
            request.handler.extra_headers[:] = [
                *(header for header in request.handler.extra_headers if header[0].lower() != "set-cookie"),
                _cookie_cleared(app.auth)]
            raise Refused(401, "LOGIN", texts.LOGIN)
        raise Refused(403, "REVERIFY", texts.CODE_WRONG)

    _call(app.release.ask, commit, person["id"], take_code)
    _audit(app, request, identity, "release", f"commit={commit}")
    return json_response({"ok": True})


def index(app: App, request: Request) -> Response:
    return static_file(app, "index.html")


def static(app: App, request: Request, rest: str) -> Response:
    return static_file(app, rest)


def auth(app: App, request: Request) -> Response:
    body = b""
    if request.method == "POST" and request.path in getattr(app.auth, "BODY_PATHS", ()):
        body = request.body(getattr(app.auth, "MAX_BODY", AUTH_MAX_BODY))
    answer = app.auth.handle(request.method, request.path, request.query, request.headers, body,
                             app.client_address(request))
    given = answer.headers.items() if isinstance(answer.headers, dict) else answer.headers or []
    headers = [(str(key), str(value)) for key, value in given
               if str(key).lower() not in ("content-length", "connection") and not re.search(r"[\r\n\x00]", f"{key}{value}")]
    have = {key.lower() for key, _ in headers}
    headers += [(key, value) for key, value in (*BASE_HEADERS, ("Content-Security-Policy", PAGE_CSP),
                                                ("Cache-Control", "no-store")) if key.lower() not in have]
    content = answer.body or b""
    return Response(int(answer.status), content.encode("utf-8") if isinstance(content, str) else bytes(content), headers)


ROUTES = [
    ("GET", re.compile(r"/c/me"), me),
    ("GET", re.compile(r"/c/conversations"), conversations),
    ("POST", re.compile(r"/c/new"), new),
    ("POST", re.compile(r"/c/attach"), attach),
    ("POST", re.compile(r"/c/board/new"), board_new),
    ("POST", re.compile(r"/c/rename"), rename),
    ("POST", re.compile(r"/c/archive"), archive),
    ("POST", re.compile(r"/c/pin"), pin),
    ("POST", re.compile(r"/c/read"), read),
    ("GET", re.compile(r"/c/messages"), messages),
    ("GET", re.compile(r"/c/search"), search),
    ("GET", re.compile(r"/c/search/file"), search_file),
    ("POST", re.compile(r"/c/send"), send),
    ("POST", re.compile(r"/c/action"), action),
    ("POST", re.compile(r"/c/stop"), stop),
    ("GET", re.compile(r"/c/buttons"), buttons),
    ("POST", re.compile(r"/c/retry"), retry),
    ("POST", re.compile(r"/c/fork"), fork),
    ("PUT", re.compile(r"/c/upload"), upload),
    ("POST", re.compile(r"/c/upload/start"), upload_start),
    ("PUT", re.compile(r"/c/upload/part"), upload_part),
    ("GET", re.compile(r"/c/upload/state"), upload_state),
    ("POST", re.compile(r"/c/upload/cancel"), upload_cancel),
    ("GET", re.compile(r"/c/events"), events),
    ("GET", re.compile(r"/c/commands"), commands),
    ("GET", re.compile(r"/c/info"), info),
    ("GET", re.compile(r"/c/history"), history),
    ("GET", re.compile(r"/c/sessions"), sessions),
    ("GET", re.compile(r"/c/choices"), choices),
    ("GET", re.compile(r"/c/dirs"), dirs),
    ("GET", re.compile(r"/c/usage"), usage),
    ("GET", re.compile(r"/c/version"), version),
    ("POST", re.compile(r"/c/release"), release),
    ("GET", re.compile(r"/user_uploads/.+"), user_upload),
    ("GET", re.compile(r"/"), index),
    ("GET", re.compile(r"/static/(.+)"), static),
    ("GET", re.compile(r"/(sw\.js|manifest\.webmanifest)"), static),
    ("*", AUTH_PATH, auth),
]
PhoneHandler.routes = ROUTES
