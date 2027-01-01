from __future__ import annotations

import logging
import time
import threading
from collections.abc import Callable
from typing import Any

from . import diskspace
from .events import EventDecodeError, ServerEventDecoder
from . import i18n
from .i18n import tr
from .ingress import Action, Ignored, Ingress, Reply
from .state import StateStore
from .transport_server import QueueExpired, ServerTransport


ROUTINE_IGNORES = frozenset({
    "duplicate event", "bot sender", "empty content", "input already recorded", "input already merged",
    "turn already queued for message", "compact already queued for message", "replayed creation message",
    "content edit", "update without stream", "no bound message moved",
})
log = logging.getLogger(__name__)

BACKFILL_QUEUE = "backfill"


INGRESS_ATTEMPTS = 3


class Listener:

    def __init__(
        self,
        *,
        transport: ServerTransport,
        state: StateStore,
        ingress: Ingress,
        stream_ids: frozenset[int],
        on_action: Callable[[Action], None] | None = None,
        from_start: bool = False,
    ) -> None:
        self.transport = transport
        self.state = state
        self.ingress = ingress
        self.stream_ids = stream_ids
        self.on_action = on_action or self._default_action
        self.from_start = from_start
        self.queue_id: str | None = None
        self.last_target: tuple[int, str] | None = None
        self._disk_full = False
        self._disk_full_told_at: float | None = None
        self.last_event_id = -1
        self._failures: dict[Any, int] = {}
        self._backfill_from: int | None = None
        self.decoder: ServerEventDecoder | None = None
        self.longpoll_timeout = 90


    def resume_or_register(self) -> None:
        cursor = self.state.load_cursor()
        if cursor["queue_id"]:
            self.queue_id = str(cursor["queue_id"])
            self.last_event_id = int(cursor["last_event_id"] or -1)
            self.decoder = ServerEventDecoder(self.queue_id)
            log.info("resuming event queue %s after event %s", self.queue_id, self.last_event_id)
            return
        self._register(backfill_after=cursor["last_message_id"])

    def _register(self, *, backfill_after: int | None) -> None:
        if backfill_after is None and self.from_start:
            backfill_after = 0
        registration = self.transport.register_queue()
        self.state.save_queue_cursor(
            queue_id=registration.queue_id, last_event_id=registration.last_event_id
        )
        self.queue_id = registration.queue_id
        self.last_event_id = registration.last_event_id
        self.longpoll_timeout = registration.longpoll_timeout
        self.decoder = ServerEventDecoder(registration.queue_id)
        log.info("registered event queue %s", registration.queue_id)
        if backfill_after is not None:
            self._backfill_from = int(backfill_after)
        self._catch_up()

    def _catch_up(self) -> None:
        if self._backfill_from is None:
            return
        handled = self._backfill(after=self._backfill_from)
        log.info("backfilled %d message(s) after id %s", handled, self._backfill_from)
        self._backfill_from = None

    def _backfill(self, *, after: int) -> int:
        decoder = ServerEventDecoder(BACKFILL_QUEUE)
        handled = 0
        for message in self.transport.messages_after(stream_ids=self.stream_ids, anchor=after):
            event = {"id": int(message["id"]), "type": "message", "message": message}
            for tries in range(1, INGRESS_ATTEMPTS + 1):
                failed = self._process(decoder, event)
                if failed is None:
                    break
                self._disk_trouble(failed)
                if diskspace.is_disk_full(failed):
                    raise failed
                if tries < INGRESS_ATTEMPTS:
                    time.sleep(tries)
            else:
                self._give_up(event, failed, INGRESS_ATTEMPTS)
            handled += 1
        return handled


    def step(self) -> int:
        if self.queue_id is None or self.decoder is None:
            self.resume_or_register()
        self._catch_up()
        assert self.queue_id is not None and self.decoder is not None
        try:
            events = self.transport.poll(self.queue_id, self.last_event_id)
        except QueueExpired:
            log.warning("event queue %s expired; re-registering", self.queue_id)
            last_message_id = self.state.load_cursor()["last_message_id"]
            self.queue_id = None
            self._register(backfill_after=last_message_id)
            return 0

        handled = 0
        for event in events:
            if event.get("type") != "heartbeat":
                failed = self._process(self.decoder, event)
                if failed is not None and self._again(event, failed):
                    raise failed
                if failed is None:
                    self._failures.pop((self.queue_id, event.get("id")), None)
                handled += 1
            event_id = event.get("id")
            if isinstance(event_id, int) and event_id > self.last_event_id:
                self.last_event_id = event_id
                self.state.save_queue_cursor(queue_id=self.queue_id, last_event_id=event_id)
                self._disk_recovered()
        return handled

    def run(self, *, stop: threading.Event, max_steps: int | None = None) -> None:
        steps = 0
        delay = 1.0
        while not stop.is_set():
            try:
                self.step()
                delay = 1.0
            except Exception as exc:
                log.exception("listener step failed; retrying in %.0fs", delay)
                self._disk_trouble(exc)
                stop.wait(delay)
                delay = min(delay * 2, 60.0)
            steps += 1
            if max_steps is not None and steps >= max_steps:
                break


    def _process(self, decoder: ServerEventDecoder, event: dict[str, Any]) -> Exception | None:
        try:
            decoded = decoder.decode(event)
        except EventDecodeError as exc:
            log.warning("dropping undecodable %s event: %s", event.get("type"), exc)
            return None
        if decoded is None:
            return None
        stream_id, topic = getattr(decoded, "stream_id", None), getattr(decoded, "topic", None)
        if isinstance(stream_id, int) and stream_id in self.stream_ids and isinstance(topic, str):
            self.last_target = (stream_id, topic)
        try:
            actions = self.ingress.handle(decoded)
        except Exception as exc:
            log.exception("ingress failed for event %s", event.get("id"))
            return exc
        for action in actions:
            try:
                self.on_action(action)
            except Exception as exc:
                log.exception("action %s failed", type(action).__name__)
                self._disk_trouble(exc)
        return None

    def _again(self, event: dict[str, Any], exc: Exception) -> bool:
        if diskspace.is_disk_full(exc):
            return True
        key = (self.queue_id, event.get("id"))
        tries = self._failures.get(key, 0) + 1
        if tries < INGRESS_ATTEMPTS:
            self._failures[key] = tries
            return True
        self._failures.pop(key, None)
        self._give_up(event, exc, tries)
        return False

    def _give_up(self, event: dict[str, Any], exc: BaseException | None, tries: int) -> None:
        message = event.get("message") if isinstance(event.get("message"), dict) else None
        stream_id = message.get("stream_id") if message else None
        if not isinstance(stream_id, int) or stream_id not in self.stream_ids:
            return
        topic = str(message.get("subject") or "")
        error = " ".join(f"{type(exc).__name__}: {exc}".split())[:300]
        try:
            with i18n.use(self.state.topic_language(stream_id, topic)):
                content = tr("⚠️ 刚才这条消息 Bot 处理时出错，试了 {tries} 次都没成功，已跳过：`{error}`。"
                             "如果没看到它开始执行，请重发。", tries=tries, error=error)
            self.transport.send_text(stream_id=stream_id, topic=topic, content=content)
        except Exception:
            log.exception("could not say that event %s was given up", event.get("id"))


    def _disk_trouble(self, exc: BaseException) -> None:
        if not diskspace.is_disk_full(exc):
            return
        self._disk_full = True
        now = time.time()
        if self._disk_full_told_at is not None and now - self._disk_full_told_at < diskspace.NOTICE_INTERVAL_SECONDS:
            return
        self._disk_full_told_at = now
        log.error("disk full: the state database cannot be written")
        if self.last_target is None:
            return
        try:
            self.transport.send_text(stream_id=self.last_target[0], topic=self.last_target[1], content=diskspace.full_notice())
        except Exception:
            log.exception("disk-full notice could not be sent")

    def _disk_recovered(self) -> None:
        if not self._disk_full:
            return
        self._disk_full = False
        self._disk_full_told_at = None
        log.info("disk space is back; the state database writes again")
        if self.last_target is None:
            return
        try:
            self.transport.send_text(stream_id=self.last_target[0], topic=self.last_target[1], content=diskspace.recovered_notice())
        except Exception:
            log.exception("disk-recovered notice could not be sent")

    def _default_action(self, action: Action) -> None:
        if isinstance(action, Reply):
            self.transport.send_text(
                stream_id=action.stream_id, topic=action.topic, content=action.content
            )
        elif isinstance(action, Ignored):
            level = logging.DEBUG if action.reason in ROUTINE_IGNORES else logging.INFO
            log.log(level, "ignored: %s", action.reason)
        else:
            log.info("%s recorded without an executor", type(action).__name__)
