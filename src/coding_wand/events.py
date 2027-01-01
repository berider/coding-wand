from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .policy import IncomingScope


class EventDecodeError(ValueError):
    pass


def _positive_int(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise EventDecodeError(f"{field} must be a positive integer")
    return value


def _text(value: object, field: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise EventDecodeError(f"{field} must be a string")
    cleaned = value.strip()
    if not cleaned and not allow_empty:
        raise EventDecodeError(f"{field} must not be empty")
    return cleaned


@dataclass(frozen=True, slots=True)
class StreamMessageEvent:
    event_key: str
    message_id: int
    sender_id: int
    stream_id: int
    stream_name: str
    topic: str
    content: str

    def policy_scope(
        self,
        *,
        private_stream_ids: frozenset[int],
        bot_user_ids: frozenset[int],
    ) -> IncomingScope:
        return IncomingScope(
            sender_id=self.sender_id,
            stream_id=self.stream_id,
            is_private_stream=self.stream_id in private_stream_ids,
            sender_is_bot=self.sender_id in bot_user_ids,
        )


@dataclass(frozen=True, slots=True)
class MessageUpdateEvent:
    event_key: str
    actor_user_id: int
    message_ids: tuple[int, ...]
    original_stream_id: int | None
    new_stream_id: int | None
    topic: str | None

    @property
    def changes_topic_route(self) -> bool:
        return self.new_stream_id is not None or self.topic is not None


DecodedEvent = StreamMessageEvent | MessageUpdateEvent


class ServerEventDecoder:

    def __init__(self, queue_id: str) -> None:
        self.queue_id = _text(queue_id, "queue_id")

    def decode(self, event: Mapping[str, Any]) -> DecodedEvent | None:
        event_type = event.get("type")
        if event_type == "message":
            return self._message(event)
        if event_type == "update_message":
            return self._message_update(event)
        return None

    def _event_key(self, event: Mapping[str, Any]) -> str:
        event_id = event.get("id")
        if isinstance(event_id, bool) or not isinstance(event_id, int) or event_id < 0:
            raise EventDecodeError("event.id must be a non-negative integer")
        return f"{self.queue_id}:{event_id}"

    def _message(
        self, event: Mapping[str, Any]
    ) -> StreamMessageEvent | None:
        message = event.get("message")
        if not isinstance(message, Mapping):
            raise EventDecodeError("message event must contain a message object")
        if message.get("type") != "stream":
            return None
        return StreamMessageEvent(
            event_key=self._event_key(event),
            message_id=_positive_int(message.get("id"), "message.id"),
            sender_id=_positive_int(message.get("sender_id"), "message.sender_id"),
            stream_id=_positive_int(message.get("stream_id"), "message.stream_id"),
            stream_name=_text(
                message.get("display_recipient"), "message.display_recipient"
            ),
            topic=_text(message.get("subject"), "message.subject", allow_empty=True),
            content=_text(
                message.get("content"), "message.content", allow_empty=True
            ),
        )

    def _message_update(
        self, event: Mapping[str, Any]
    ) -> MessageUpdateEvent | None:
        if event.get("rendering_only") is True:
            return None
        raw_ids = event.get("message_ids")
        if raw_ids is None:
            raw_ids = [event.get("message_id")]
        if not isinstance(raw_ids, list):
            raise EventDecodeError("update_message.message_ids must be a list")
        message_ids: list[int] = []
        seen: set[int] = set()
        for raw_id in raw_ids:
            message_id = _positive_int(raw_id, "update_message.message_id")
            if message_id not in seen:
                seen.add(message_id)
                message_ids.append(message_id)
        if not message_ids:
            raise EventDecodeError("update_message must reference a message")

        original_stream_value = event.get("stream_id")
        original_stream_id = (
            None
            if original_stream_value is None
            else _positive_int(
                original_stream_value, "update_message.stream_id"
            )
        )
        new_stream_value = event.get("new_stream_id")
        new_stream_id = (
            None
            if new_stream_value is None
            else _positive_int(new_stream_value, "update_message.new_stream_id")
        )
        topic_value = event.get("subject")
        topic = (
            None
            if topic_value is None
            else _text(topic_value, "update_message.subject")
        )
        return MessageUpdateEvent(
            event_key=self._event_key(event),
            actor_user_id=_positive_int(
                event.get("user_id"), "update_message.user_id"
            ),
            message_ids=tuple(message_ids),
            original_stream_id=original_stream_id,
            new_stream_id=new_stream_id,
            topic=topic,
        )
