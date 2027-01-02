from __future__ import annotations
from .i18n import tr
from .transport import PARTIAL_SUFFIX, BotIdentity, Elsewhere, Topic, upload_path_is_safe

import base64
import io
import json
import logging
import re
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urljoin, urlparse


log = logging.getLogger(__name__)

TUS_THRESHOLD_BYTES = 20 * 1024 * 1024
TUS_CHUNK_BYTES = 8 * 1024 * 1024

UPLOAD_BYTES_PER_SECOND = 2_000
UPLOAD_MIN_SECONDS = 60.0
UPLOAD_MAX_SECONDS = 30 * 60.0
LINE_RETRY_SECONDS = (2.0, 10.0)

DEFAULT_MAX_MESSAGE_LENGTH = 10000
DEFAULT_MAX_TOPIC_LENGTH = 60
EVENT_TYPES = ("message", "update_message")
CLIENT_CAPABILITIES = {
    "notification_settings_null": True,
    "bulk_message_deletion": True,
    "empty_topic_name": True,
}
IDLE_QUEUE_TIMEOUT_SECONDS = 3600
CLIENT_NAME = "CodingWand/0.1"


class ServerApi(Protocol):

    def register(
        self, event_types: Iterable[str] | None = None, narrow: list | None = None, **kwargs: Any
    ) -> dict[str, Any]: ...

    def get_events(self, **request: Any) -> dict[str, Any]: ...

    def deregister(self, queue_id: str, timeout: float | None = None) -> dict[str, Any]: ...

    def get_messages(self, message_filters: dict[str, Any]) -> dict[str, Any]: ...

    def send_message(self, message_data: dict[str, Any]) -> dict[str, Any]: ...

    def update_message(self, message_data: dict[str, Any]) -> dict[str, Any]: ...

    def send_once(self, message_data: dict[str, Any]) -> dict[str, Any]: ...

    def upload_file(self, file: Any) -> dict[str, Any]: ...

    def add_reaction(self, reaction_data: dict[str, Any]) -> dict[str, Any]: ...

    def remove_reaction(self, reaction_data: dict[str, Any]) -> dict[str, Any]: ...

    def get_profile(self, request: dict[str, Any] | None = None) -> dict[str, Any]: ...

    def get_subscriptions(self, request: dict[str, Any] | None = None) -> dict[str, Any]: ...

    def get_stream_topics(self, stream_id: int) -> dict[str, Any]: ...

    def call_endpoint(self, url: str, method: str = "POST", request: dict[str, Any] | None = None) -> dict[str, Any]: ...


class ServerApiError(RuntimeError):
    def __init__(self, code: str, msg: str, status: int | None = None) -> None:
        super().__init__(f"{code}: {msg}")
        self.code = code
        self.msg = msg
        self.status = status


class QueueExpired(ServerApiError):
    pass


RETRYABLE_CODES = frozenset({
    "http-error", "connection-error", "RATE_LIMIT_HIT",
    "UNAUTHORIZED", "INVALID_API_KEY", "USER_DEACTIVATED", "REALM_DEACTIVATED",
})


REFUSAL_RETRY_SECONDS = (5.0, 15.0)


def is_refusal(error: BaseException) -> bool:
    if not isinstance(error, ServerApiError) or isinstance(error, QueueExpired) or error.code in RETRYABLE_CODES:
        return False
    return error.status is None or error.status < 500


def line_failed(error: BaseException) -> bool:
    if isinstance(error, ServerApiError):
        return error.status is not None and error.status >= 500
    return isinstance(error, OSError)


def given_up(error: BaseException) -> bool:
    status = error.status if isinstance(error, ServerApiError) else None
    return is_refusal(error) or (status is not None and 300 <= status < 500 and status not in (401, 429))


def upload_seconds(size: int) -> float:
    return min(max(size / UPLOAD_BYTES_PER_SECOND, UPLOAD_MIN_SECONDS), UPLOAD_MAX_SECONDS)


EDIT_LIMIT_SLACK_SECONDS = 60


def edit_limit_of(realm: Mapping[str, Any]) -> int | None:
    if realm.get("realm_allow_message_editing") is False:
        return 0
    limit = realm.get("realm_message_content_edit_limit_seconds")
    if isinstance(limit, (int, float)) and not isinstance(limit, bool) and limit > 0:
        return int(limit)
    return None


def edit_limit_minutes(limit: int) -> int:
    return max(1, round(limit / 60))


def edit_limit_note(limit: int) -> str:
    minutes = edit_limit_minutes(limit)
    what = ("The server does not allow editing messages in this organization: a progress card cannot be updated in place, "
            "and a new one is posted every few updates"
            if limit <= 0 else
            f"The server allows editing a message for {minutes} minutes only: a card older than that cannot be updated, "
            "so progress goes on in a new card and the old one stays as it was")
    return what + ' (to change it: Organization settings → Organization permissions → "Time limit for editing messages": no limit)'


def edit_limit_passed(error: BaseException, age_seconds: float, limit: int | None) -> bool:
    return is_refusal(error) and limit is not None and age_seconds >= limit - EDIT_LIMIT_SLACK_SECONDS


@dataclass(frozen=True, slots=True)
class QueueRegistration:
    queue_id: str
    last_event_id: int
    longpoll_timeout: int
    max_message_length: int
    max_topic_length: int


def _fence_marker(line: str) -> str | None:
    stripped = line.lstrip()
    if not stripped.startswith(("```", "~~~")):
        return None
    char = stripped[0]
    return stripped[: len(stripped) - len(stripped.lstrip(char))]


def _closes(found: str | None, marker: str) -> bool:
    return found is not None and found[0] == marker[0] and len(found) >= len(marker)


def lift_fences(content: str) -> str:
    out: list[str] = []
    marker: str | None = None
    indent = 0
    for line in content.split("\n"):
        found = _fence_marker(line)
        if marker is None:
            if found is not None:
                marker = found
                indent = len(line) - len(line.lstrip())
                line = line.lstrip()
        elif _closes(found, marker):
            marker = None
            line = line.lstrip() if indent else line
        elif indent and line[:indent].strip() == "":
            line = line[indent:]
        out.append(line)
    return "\n".join(out)


SERVER_BLOCKS = frozenset({"quote", "quoted", "spoiler", "math", "latex", "tex"})
_FENCE_LANGUAGE = re.compile(r"^(\s*(?:`{3,}|~{3,})[ ]*\{?\.?)([A-Za-z0-9_+\-./#]+)(.*)$")


def _known_languages() -> frozenset[str] | None:
    try:
        from pygments.lexers._mapping import LEXERS
    except Exception:
        return None
    return frozenset(alias for entry in LEXERS.values() for alias in entry[2])


KNOWN_LANGUAGES = _known_languages()


def plain_fences(content: str, known: frozenset[str] | None = KNOWN_LANGUAGES) -> str:
    if known is None:
        return content
    out: list[str] = []
    marker: str | None = None
    for line in content.split("\n"):
        found = _fence_marker(line)
        if marker is None:
            match = _FENCE_LANGUAGE.match(line) if found is not None else None
            if found is not None and not (found[0] == "`" and "`" in line.lstrip()[len(found):]):
                marker = found
                if match and match.group(2).lower() not in known | SERVER_BLOCKS:
                    line = match.group(1) + "text" + match.group(3)
        elif _closes(found, marker):
            marker = None
        out.append(line)
    return "\n".join(out)


def server_markdown(content: str) -> str:
    return plain_fences(lift_fences(content))


def split_message(content: str, limit: int = DEFAULT_MAX_MESSAGE_LENGTH) -> list[str]:
    if limit < 16:
        raise ValueError("limit is too small to hold a fenced chunk")
    if len(content) <= limit:
        return [content]

    chunks: list[str] = []
    current: list[str] = []
    size = 0
    fence: str | None = None
    marker: str | None = None
    header: list[str] | None = None
    previous = ""
    fresh = True

    def flush() -> None:
        nonlocal current, size
        if not current:
            return
        text = "\n".join(current)
        if marker is not None:
            text += "\n" + marker
        chunks.append(text)
        current = []
        size = 0

    for line in content.split("\n"):
        found = _fence_marker(line)
        opens = marker is None and found is not None and not (found[0] == "`" and "`" in line.lstrip()[len(found):])
        closes = marker is not None and _closes(found, marker) and line.strip() == found
        after = found if opens else None if closes else marker
        capacity = max(1, limit - 1 - len(after or "```"))
        starts_table = fence is None and _TABLE_DELIMITER.match(line) and _TABLE_ROW.match(previous)
        if fence is not None or not (_TABLE_ROW.match(line) or starts_table):
            header = None
        rest, first = line, True
        while True:
            room = capacity - size - (1 if current else 0)
            if len(rest) > room and not fresh:
                carry = [current.pop()] if starts_table and first and current else []
                flush()
                if closes:
                    break
                again = [fence] if fence is not None else list(header) if header is not None else []
                current = again + carry if len("\n".join(again + carry)) < capacity - 1 else carry
                size = len("\n".join(current))
                fresh = True
                continue
            whole = limit - size - (1 if current else 0) - (1 + len(after) if after else 0)
            if first and len(line) <= capacity and len(line) <= whole:
                room = whole
            if len(rest) > room and room < 1:
                flush()
                fresh = True
                continue
            piece, rest = rest[:room], rest[room:]
            size += len(piece) + (1 if current else 0)
            current.append(piece)
            fresh = first = False
            if not rest:
                break
        if starts_table:
            header = [previous, line]
        if opens or closes:
            fence, marker = (line, found) if opens else (None, None)
        previous = line
    flush()
    return chunks


_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_DELIMITER = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")


class ServerTransport:

    def __init__(
        self,
        api: ServerApi,
        *,
        sleep: Callable[[float], None] = time.sleep,
        max_rate_limit_retries: int = 5,
        fetch: Callable[[str], Iterable[bytes]] | None = None,
    ) -> None:
        self.api = api
        self._own_id: int | None = None
        self._sleep = sleep
        self._fetch = fetch
        self.max_rate_limit_retries = max_rate_limit_retries
        self.max_message_length = DEFAULT_MAX_MESSAGE_LENGTH
        self.max_topic_length = DEFAULT_MAX_TOPIC_LENGTH
        self.edit_limit: int | None = None
        self.tells_across = False

    @property
    def server_url(self) -> str | None:
        base = getattr(self.api, "base_url", None)
        if not base:
            return None
        parts = urlparse(str(base))
        return f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else None

    def _call(self, name: str, call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        attempts = 0
        while True:
            result = call()
            if result.get("result") == "success":
                return result
            code = str(result.get("code") or result.get("result") or "UNKNOWN")
            msg = str(result.get("msg", ""))
            if code == "RATE_LIMIT_HIT" and attempts < self.max_rate_limit_retries:
                attempts += 1
                try:
                    delay = float(result.get("retry-after", 1.0))
                except (TypeError, ValueError):
                    delay = 1.0
                delay = min(max(delay, 0.1), 60.0)
                log.warning("%s hit the rate limit; sleeping %.1fs", name, delay)
                self._sleep(delay)
                continue
            if code == "BAD_EVENT_QUEUE_ID":
                raise QueueExpired(code, msg)
            raise ServerApiError(code, msg, result.get("status_code"))

    def _over_the_line(self, what: str, attempt: Callable[[], Any]) -> Any:
        for pause in (*LINE_RETRY_SECONDS, None):
            try:
                return attempt()
            except Exception as exc:
                if pause is None or not line_failed(exc):
                    raise
                log.warning("%s failed (%s); trying again in %ss", what, type(exc).__name__, pause)
            self._sleep(pause)


    def identity(self) -> BotIdentity:
        profile = self._call("get_profile", self.api.get_profile)
        return BotIdentity(
            user_id=int(profile["user_id"]),
            full_name=str(profile.get("full_name", "")),
            is_bot=bool(profile.get("is_bot", False)),
        )

    def private_stream_ids(self) -> frozenset[int]:
        result = self._call("get_subscriptions", self.api.get_subscriptions)
        self.tells_across = result.get("tells_across") is True
        return frozenset(
            int(sub["stream_id"])
            for sub in result.get("subscriptions", [])
            if sub.get("invite_only") is True
        )


    def register_queue(self) -> QueueRegistration:
        result = self._call(
            "register",
            lambda: self.api.register(
                event_types=list(EVENT_TYPES),
                narrow=[],
                apply_markdown=False,
                client_gravatar=True,
                client_capabilities=CLIENT_CAPABILITIES,
                idle_queue_timeout=IDLE_QUEUE_TIMEOUT_SECONDS,
                fetch_event_types=["realm"],
            ),
        )
        self.max_message_length = int(
            result.get("max_message_length", DEFAULT_MAX_MESSAGE_LENGTH)
        )
        self.max_topic_length = int(result.get("max_topic_length", DEFAULT_MAX_TOPIC_LENGTH))
        self._note_edit_limit(result)
        return QueueRegistration(
            queue_id=str(result["queue_id"]),
            last_event_id=int(result["last_event_id"]),
            longpoll_timeout=int(result.get("event_queue_longpoll_timeout_seconds", 90)),
            max_message_length=self.max_message_length,
            max_topic_length=self.max_topic_length,
        )

    def _note_edit_limit(self, result: Mapping[str, Any]) -> None:
        if "realm_message_content_edit_limit_seconds" in result or "realm_allow_message_editing" in result:
            self.edit_limit = edit_limit_of(result)

    def read_edit_limit(self) -> int | None:
        result = self._call("register", lambda: self.api.register(
            event_types=["realm"], fetch_event_types=["realm"]))
        self._note_edit_limit(result)
        if result.get("queue_id"):
            self.deregister(str(result["queue_id"]))
        return self.edit_limit

    def poll(self, queue_id: str, last_event_id: int) -> list[dict[str, Any]]:
        result = self._call(
            "get_events",
            lambda: self.api.get_events(
                queue_id=queue_id, last_event_id=last_event_id, dont_block=False
            ),
        )
        return list(result.get("events", []))

    def deregister(self, queue_id: str) -> None:
        try:
            self._call("deregister", lambda: self.api.deregister(queue_id))
        except ServerApiError as exc:
            log.info("deregister of %s failed: %s", queue_id, exc.code)

    def messages_after(
        self, *, stream_ids: Iterable[int], anchor: int, batch_size: int = 200
    ) -> Iterator[dict[str, Any]]:
        for stream_id in sorted(set(stream_ids)):
            cursor = anchor
            while True:
                filters = {
                    "anchor": cursor,
                    "include_anchor": False,
                    "num_before": 0,
                    "num_after": batch_size,
                    "narrow": [{"operator": "channel", "operand": stream_id}],
                    "apply_markdown": False,
                    "client_gravatar": True,
                }
                result = self._call(
                    "get_messages", lambda: self.api.get_messages(filters)
                )
                messages = list(result.get("messages", []))
                yield from messages
                if not messages or result.get("found_newest", True):
                    break
                cursor = int(messages[-1]["id"])

    def tell_targets(self, *, topic: str, name: str | None = None) -> list[Elsewhere]:
        request = {"topic": topic} if name is None else {"topic": topic, "name": name}
        result = self._call("tell_targets", lambda: self.api.call_endpoint(url="zcb/tell/targets", method="GET", request=request))
        return [Elsewhere(str(target["title"]), str(target["machine"]), str(target.get("backend") or ""))
                for target in result.get("targets", [])]

    def topics(self, stream_id: int) -> list[Topic]:
        result = self._call("get_stream_topics", lambda: self.api.get_stream_topics(stream_id))
        return [Topic(str(topic["name"]), int(topic.get("max_id") or 0), topic["id"] if isinstance(topic.get("id"), int) else None)
                for topic in result.get("topics", []) if topic.get("name")]

    def topic_messages(self, *, stream_id: int, topic: str, after: int | None = None,
                       limit: int) -> tuple[list[dict[str, Any]], bool]:
        newest = after is None
        filters = {
            "anchor": "newest" if newest else after,
            "include_anchor": newest,
            "num_before": limit if newest else 0,
            "num_after": 0 if newest else limit,
            "narrow": [{"operator": "channel", "operand": stream_id}, {"operator": "topic", "operand": topic}],
            "apply_markdown": False,
            "client_gravatar": True,
        }
        result = self._call("get_messages", lambda: self.api.get_messages(filters))
        messages = list(result.get("messages", []))
        return messages, not result.get("found_oldest" if newest else "found_newest", True)

    def own_user_id(self) -> int:
        if self._own_id is None:
            self._own_id = self.identity().user_id
        return self._own_id

    def own_upload_messages(self, *, stream_id: int, topic: str, batch_size: int = 1000) -> Iterator[dict[str, Any]]:
        anchor: int | str = "newest"
        while True:
            filters = {
                "anchor": anchor,
                "include_anchor": anchor == "newest",
                "num_before": batch_size,
                "num_after": 0,
                "narrow": [
                    {"operator": "channel", "operand": stream_id},
                    {"operator": "topic", "operand": topic},
                    {"operator": "sender", "operand": self.own_user_id()},
                    {"operator": "has", "operand": "attachment"},
                ],
                "apply_markdown": False,
                "client_gravatar": True,
            }
            result = self._call("get_messages", lambda: self.api.get_messages(filters))
            messages = list(result.get("messages", []))
            yield from reversed(messages)
            if not messages or result.get("found_oldest", True):
                break
            anchor = int(messages[0]["id"])


    def send(self, *, stream_id: int, topic: str, content: str) -> int:
        return self._post(stream_id=stream_id, topic=topic, content=server_markdown(content))

    def send_once(self, *, stream_id: int, topic: str, content: str) -> int:
        message = {"type": "stream", "to": stream_id, "topic": topic, "content": server_markdown(content)}
        return int(self._call("send_message", lambda: self.api.send_once(message))["id"])

    def _post(self, *, stream_id: int, topic: str, content: str, files: list[dict[str, str]] | None = None) -> int:
        message = {"type": "stream", "to": stream_id, "topic": topic, "content": content}
        if files:
            message["files"] = json.dumps(files, ensure_ascii=False)
        result = self._call("send_message", lambda: self.api.send_message(message))
        return int(result["id"])

    def send_text(self, *, stream_id: int, topic: str, content: str,
                  files: list[dict[str, str]] | None = None) -> list[int]:
        chunks = split_message(server_markdown(content), self.max_message_length)
        return [
            self._post(stream_id=stream_id, topic=topic, content=chunk, files=files if number == len(chunks) else None)
            for number, chunk in enumerate(chunks, 1)
        ]

    def send_or_attach(self, *, stream_id: int, topic: str, content: str,
                       files: list[dict[str, str]] | None = None) -> list[int]:
        for pause in (*REFUSAL_RETRY_SECONDS, None):
            try:
                return self.send_text(stream_id=stream_id, topic=topic, content=content, files=files)
            except Exception as exc:
                if not is_refusal(exc):
                    raise
                why = str(exc)[:300]
            if pause is not None:
                log.warning("the server refused a message to %r (%s); trying again in %ss", topic, why, pause)
                self._sleep(pause)
        log.warning("the server refused a message to %r (%s); posting it as a file", topic, why)
        try:
            url, name = self.upload_text("message.md", content)
            text = tr('⚠️ 服务器拒收了这条消息（{why}），全文作为文件附上：[{name}]({url})', why=why, name=name, url=url)
        except Exception:
            log.exception("posting the refused message as a file failed")
            text = tr('⚠️ 服务器拒收了这条消息（{why}），全文没能送达。', why=why)
        return self.send_text(stream_id=stream_id, topic=topic, content=text)

    def edit(self, *, message_id: int, content: str) -> None:
        content = server_markdown(content)
        if len(content) > self.max_message_length:
            marker = tr("\n…（已截断）")
            content = content[: self.max_message_length - len(marker)].rstrip() + marker
        self._call(
            "update_message",
            lambda: self.api.update_message({"message_id": message_id, "content": content}),
        )

    def react(self, message_id: int, emoji_name: str, *, remove: bool = False) -> bool:
        if int(message_id) <= 0:
            return False
        payload = {"message_id": int(message_id), "emoji_name": emoji_name}
        try:
            if remove:
                self._call("remove_reaction", lambda: self.api.remove_reaction(payload))
            else:
                self._call("add_reaction", lambda: self.api.add_reaction(payload))
        except ServerApiError as exc:
            if exc.code == "BAD_REQUEST" and "already" in exc.msg.lower():
                return True
            log.info("reaction %s%s on %s failed: %s", "-" if remove else "+", emoji_name, message_id, exc)
            return False
        return True

    def upload(self, path: Path) -> tuple[str, str]:
        if path.stat().st_size > TUS_THRESHOLD_BYTES:
            try:
                return self._upload_tus(path, path.name)
            except ServerApiError as exc:
                if exc.status not in (404, 405, 501):
                    raise
                log.info("tus upload unavailable (%s); trying the plain endpoint", exc.status)
        with path.open("rb") as handle:
            return self._upload(handle, path.name)

    def upload_text(self, name: str, text: str) -> tuple[str, str]:
        handle = io.BytesIO(text.encode("utf-8"))
        handle.name = name
        return self._upload(handle, name)

    def _upload(self, handle: Any, name: str) -> tuple[str, str]:
        def attempt() -> dict[str, Any]:
            handle.seek(0)
            return self.api.upload_file(handle)

        result = self._over_the_line("upload", lambda: self._call("upload_file", attempt))
        url = result.get("url") or result.get("uri")
        if not url:
            raise ServerApiError("BAD_UPLOAD_RESPONSE", "upload response lacks url")
        return str(url), str(result.get("filename") or name)

    def _upload_tus(self, path: Path, name: str) -> tuple[str, str]:
        client = self.api
        client.ensure_session()
        base = urljoin(client.base_url, "/")
        endpoint = urljoin(base, "api/v1/tus/")
        auth = (client.email, client.api_key)
        size = path.stat().st_size

        def request(method: str, url: str, headers: dict[str, str], data: Any = b"") -> Any:
            if urlparse(url).netloc != urlparse(base).netloc or urlparse(url).scheme != urlparse(base).scheme:
                raise ServerApiError("TUS_BAD_LOCATION", "tus redirected off the server")
            response = client.session.request(
                method, url, auth=auth, headers=headers, data=data,
                timeout=(10, 180), allow_redirects=False,
            )
            if response.status_code >= 400:
                raise ServerApiError(f"TUS_{response.status_code}", response.text[:200], response.status_code)
            return response

        metadata = {key: base64.b64encode(value.encode()).decode()
                    for key, value in {"filename": name, "name": name}.items()}
        created = request("POST", endpoint, {
            "Tus-Resumable": "1.0.0", "Upload-Length": str(size), "Content-Length": "0",
            "Upload-Metadata": ",".join(f"{key} {value}" for key, value in metadata.items()),
        })
        location = urljoin(endpoint, created.headers["Location"])
        if not urlparse(location).path.startswith("/api/v1/tus/"):
            raise ServerApiError("TUS_BAD_LOCATION", "tus upload location is not under /api/v1/tus/")

        offset, url = 0, ""
        with path.open("rb") as handle:
            while offset < size:
                handle.seek(offset)
                chunk = handle.read(min(TUS_CHUNK_BYTES, size - offset))
                patched = request("PATCH", location, {
                    "Tus-Resumable": "1.0.0", "Upload-Offset": str(offset),
                    "Content-Type": "application/offset+octet-stream",
                }, data=chunk)
                moved = int(patched.headers.get("Upload-Offset", offset + len(chunk)))
                if moved != offset + len(chunk):
                    raise ServerApiError("TUS_OFFSET", "tus server moved to an unexpected offset")
                offset = moved
                if offset >= size:
                    url = patched.json().get("url", "")
        if not str(url).startswith("/user_uploads/"):
            raise ServerApiError("TUS_NO_URL", "tus upload returned no result url")
        return str(url), name

    def download(self, remote_path: str, target: Path, *, max_bytes: int) -> int:
        if self._fetch is None:
            raise ServerApiError("NO_DOWNLOADER", "transport has no download channel")
        if not upload_path_is_safe(remote_path):
            raise ServerApiError("BAD_UPLOAD_PATH", f"refusing to fetch {remote_path!r}")
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + PARTIAL_SUFFIX)

        def attempt() -> int:
            size = 0
            with partial.open("wb") as handle:
                for chunk in self._fetch(remote_path):
                    size += len(chunk)
                    if size > max_bytes:
                        raise ServerApiError(
                            "UPLOAD_TOO_LARGE", f"{remote_path} exceeds {max_bytes} bytes"
                        )
                    handle.write(chunk)
            return size

        try:
            size = self._over_the_line("download", attempt)
            partial.replace(target)
        finally:
            partial.unlink(missing_ok=True)
        return size


def _loopback(base_url: str) -> bool:
    import ipaddress
    from urllib.parse import urlsplit

    try:
        host = urlsplit(base_url).hostname or ""
    except ValueError:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class OneTry:

    def send_once(self, message_data: dict[str, Any]) -> dict[str, Any]:
        self.ensure_session()
        return _answered(self.session.post(
            urljoin(self.base_url, "v1/messages"), timeout=15.0, allow_redirects=False,
            data={key: value if isinstance(value, str) else json.dumps(value) for key, value in message_data.items()},
        ))

    def upload_file(self, file: Any) -> dict[str, Any]:
        self.ensure_session()
        start = file.tell()
        size = file.seek(0, io.SEEK_END) - start
        file.seek(start)
        seconds, started = upload_seconds(size), time.monotonic()
        try:
            response = self.session.post(
                urljoin(self.base_url, "v1/user_uploads"), files=[("file", file)], timeout=seconds,
                allow_redirects=False,
            )
        except OSError:
            if time.monotonic() - started < seconds:
                raise
            return {"result": "connection-error", "msg": f"the upload used up its {seconds:.0f} s"}
        return _answered(response)


def _answered(response: Any) -> dict[str, Any]:
    try:
        answer = response.json()
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        answer = {"result": "http-error", "msg": f"Unexpected answer from the server (HTTP {response.status_code})"}
    if answer.get("result") != "success":
        answer["status_code"] = response.status_code
    return answer


def build_client(keyfile: Path, *, builtin: bool = False) -> Any:
    from . import server_client
    from .config import read_keyfile

    return server_client.from_keyfile(read_keyfile(keyfile))


def build_fetcher(client: Any) -> Callable[[str], Iterator[bytes]]:
    from urllib.parse import urljoin

    def fetch(remote_path: str) -> Iterator[bytes]:
        client.ensure_session()
        url = urljoin(client.base_url, remote_path)
        response = client.session.get(url, stream=True, timeout=(10, 120))
        try:
            if response.status_code != 200:
                raise ServerApiError(
                    f"HTTP_{response.status_code}", f"download failed for {remote_path}",
                    status=response.status_code,
                )
            yield from response.iter_content(chunk_size=65536)
        finally:
            response.close()

    return fetch
