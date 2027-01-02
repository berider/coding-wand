"""What the Bot needs from a chat service: the contract every IM implementation fills.

Everything outside `transport_server.py`, `listener.py`, `events.py` and `search.py`
talks to the IM through `ChatTransport` only (docs/DEVELOPMENT.md). An IM can carry
this Bot if it has threads or topics inside a channel, lets a bot edit its own
messages, has emoji reactions, file upload and download, and an event stream
the Bot can read without exposing a public endpoint.

Names follow the chat server's (stream = channel, topic = the thread inside it, message
ids are integers); another IM maps its own ids onto them.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple, Protocol
from urllib.parse import unquote

UPLOADS_PREFIX = "/user_uploads/"
PARTIAL_SUFFIX = "~zcb-part"
_ENCODED_SEPARATOR = re.compile(r"%(2f|5c)", re.IGNORECASE)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def upload_path_is_safe(path: str) -> bool:
    """True if `path` names a file under /user_uploads/ and nothing else, however decoded.

    Judged at every level of percent-decoding until it stops changing (an HTTP
    library or a proxy on the way may decode once more): every level must
    start with /user_uploads/, have no `.` or `..` segment (also not before a
    `;`, which some servers read as a parameter separator), no backslash, no
    control character, and no encoded `/` or `\\`. A path still changing after
    a few rounds is refused.
    """
    current = path
    for _ in range(4):
        if (not current.startswith(UPLOADS_PREFIX) or "\\" in current or _CONTROL.search(current)
                or _ENCODED_SEPARATOR.search(current)
                or any(segment.split(";", 1)[0] in (".", "..") for segment in current.split("/"))):
            return False
        decoded = unquote(current)
        if decoded == current:
            return True
        current = decoded
    return False


@dataclass(frozen=True, slots=True)
class BotIdentity:
    user_id: int
    full_name: str
    is_bot: bool


class Topic(NamedTuple):
    name: str
    newest: int
    id: int | None = None


class Elsewhere(NamedTuple):
    """A session on another machine of the same console that a text may be proposed for (tell.py)."""

    name: str
    machine: str
    backend: str


class ChatTransport(Protocol):
    """The operations the executor, progress cards, attachments, boards and native sync use."""

    max_message_length: int
    max_topic_length: int

    def identity(self) -> BotIdentity:
        """Who the credentials belong to; the Bot refuses to run as a human account."""

    def private_stream_ids(self) -> frozenset[int]:
        """Channels that are private and the Bot is in, verified with the server."""

    def send(self, *, stream_id: int, topic: str, content: str) -> int:
        """Post one message as it is; returns its id (the progress card edits it later)."""

    def send_text(self, *, stream_id: int, topic: str, content: str) -> list[int]:
        """Post text of any length, split as the server requires; returns the ids."""

    def send_or_attach(self, *, stream_id: int, topic: str, content: str,
                       files: list[dict[str, str]] | None = None) -> list[int]:
        """send_text, except that text the server refuses outright goes up as a file.

        `files`: the turn's files, for the console alone (executor.turn_files); given only by a Bot
        whose server is one (Settings.console_link)."""

    def edit(self, *, message_id: int, content: str) -> None:
        """Replace the content of a message the Bot posted."""

    def react(self, message_id: int, emoji_name: str, *, remove: bool = False) -> bool:
        """Add or remove a status emoji; never raises (a lost reaction is not an error)."""

    def upload(self, path: Path) -> tuple[str, str]:
        """Upload a local file; returns (url, filename) for a Markdown link."""

    def upload_text(self, name: str, text: str) -> tuple[str, str]:
        """Upload text as a file named `name` without writing it to disk."""

    def download(self, remote_path: str, target: Path, *, max_bytes: int) -> int:
        """Fetch an upload the Bot may read into `target`; returns its size."""

    def own_upload_messages(self, *, stream_id: int, topic: str, batch_size: int = 1000) -> Iterator[dict[str, Any]]:
        """The Bot's own messages in one topic that carry an upload, newest first (`/files`)."""

    def messages_after(
        self, *, stream_ids: Any, anchor: int, batch_size: int = 200
    ) -> Iterator[dict[str, Any]]:
        """Channel messages with id > anchor, oldest first (catch-up after a restart)."""

    def tell_targets(self, *, topic: str, name: str | None = None) -> list[Elsewhere]:
        """What the session in `topic` may propose a text for on the other machines of its console, or those
        of that name; for `agent-tell` alone, and only where the server said that it does this (`tells_across`)."""

    def topics(self, stream_id: int) -> list[Topic]:
        """A channel's topics; for boards alone."""

    def topic_messages(self, *, stream_id: int, topic: str, after: int | None = None,
                       limit: int) -> tuple[list[dict[str, Any]], bool]:
        """At most `limit` messages of one topic, oldest first: those with id > `after`, or with None the
        newest. And whether there are more beyond them (newer ones, or with None older ones); for boards alone."""
