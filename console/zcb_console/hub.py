
from __future__ import annotations

import json
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

MAX_QUEUE_EVENTS = 5000
MAX_QUEUE_CHARS = 4_000_000
MAX_QUEUES = 4
MAX_SUBSCRIBER_EVENTS = 1000
AWAY_SECONDS = 40.0
LOOK_SECONDS = 1.0


@dataclass
class BotQueue:
    queue_id: str
    machine: int = 1
    events: deque = field(default_factory=deque)
    sizes: deque = field(default_factory=deque)
    chars: int = 0
    next_id: int = 0
    last_used: float = field(default_factory=time.monotonic)
    polling: int = 0
    alive: bool = True


@dataclass
class Subscriber:
    user_id: int
    session_id: str
    events: deque = field(default_factory=deque)
    alive: bool = True


class Hub:
    def __init__(self, *, queue_idle_seconds: float = 600.0, max_streams_per_user: int = 6,
                 max_streams_per_session: int = 3, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._bot_seen: dict[int, float] = {}
        self.cond = threading.Condition()
        self.queues: dict[str, BotQueue] = {}
        self.subscribers: list[Subscriber] = []
        self.queue_idle_seconds = queue_idle_seconds
        self.max_streams_per_user = max_streams_per_user
        self.max_streams_per_session = max_streams_per_session
        self.closed = False

    def close(self) -> None:
        with self.cond:
            self.closed = True
            for sub in self.subscribers:
                sub.alive = False
            self.cond.notify_all()


    def register(self, machine: int = 1) -> BotQueue:
        with self.cond:
            self._expire_locked()
            while len(mine := [queue for queue in self.queues.values() if queue.machine == machine]) >= MAX_QUEUES:
                oldest = min(mine, key=lambda queue: (queue.polling > 0, queue.last_used))
                oldest.alive = False
                del self.queues[oldest.queue_id]
                self.cond.notify_all()
            queue = BotQueue(queue_id=f"{int(time.time())}:{secrets.token_hex(8)}", machine=machine)
            self.queues[queue.queue_id] = queue
            return queue

    def deregister(self, queue_id: str, machine: int = 1) -> bool:
        with self.cond:
            queue = self.queues.get(queue_id)
            if queue is None or queue.machine != machine:
                return False
            del self.queues[queue_id]
            queue.alive = False
            self.cond.notify_all()
            return True

    def end_machine(self, machine: int) -> None:
        with self.cond:
            for queue_id, queue in list(self.queues.items()):
                if queue.machine == machine:
                    queue.alive = False
                    del self.queues[queue_id]
            self._bot_seen.pop(machine, None)
            self.cond.notify_all()

    def publish_bot(self, event: dict[str, Any], machine: int = 1) -> None:
        size = len(json.dumps(event, ensure_ascii=False)) + 16
        with self.cond:
            for queue in [queue for queue in self.queues.values() if queue.machine == machine]:
                if len(queue.events) >= MAX_QUEUE_EVENTS or queue.chars + size > MAX_QUEUE_CHARS:
                    queue.alive = False
                    del self.queues[queue.queue_id]
                    continue
                queue.events.append({**event, "id": queue.next_id})
                queue.sizes.append(size)
                queue.chars += size
                queue.next_id += 1
            self.cond.notify_all()

    def poll(self, queue_id: str, last_event_id: int, *, block: bool, timeout: float,
             gone: Callable[[], bool] | None = None, machine: int = 1,
             most_chars: int | None = None) -> list[dict[str, Any]] | None:
        deadline = time.monotonic() + timeout
        with self.cond:
            self._expire_locked()
            self._bot_seen[machine] = self.clock()
            queue = self.queues.get(queue_id)
            if queue is None or queue.machine != machine:
                return None
            queue.polling += 1
            try:
                while True:
                    while queue.events and queue.events[0]["id"] <= last_event_id:
                        queue.events.popleft()
                        queue.chars -= queue.sizes.popleft()
                    queue.last_used = time.monotonic()
                    if queue.events or not block or not queue.alive or self.closed:
                        break
                    left = deadline - time.monotonic()
                    if left <= 0 or (gone is not None and gone()):
                        break
                    self.cond.wait(left if gone is None else min(left, LOOK_SECONDS))
                if not queue.alive:
                    return None
                if queue.events:
                    if most_chars is None:
                        return list(queue.events)
                    handed, total = [], 0
                    for event, size in zip(queue.events, queue.sizes):
                        if handed and total + size > most_chars:
                            break
                        handed.append(event)
                        total += size
                    return handed
                heartbeat = {"type": "heartbeat", "id": queue.next_id}
                queue.next_id += 1
                return [heartbeat]
            finally:
                queue.polling -= 1
                queue.last_used = time.monotonic()
                if gone is None or not gone():
                    self._bot_seen[machine] = self.clock()

    def bot_connected(self, machine: int = 1) -> bool:
        with self.cond:
            if self.closed:
                return False
            if any(queue.polling for queue in self.queues.values() if queue.machine == machine):
                return True
            seen = self._bot_seen.get(machine)
            return seen is not None and self.clock() - seen <= AWAY_SECONDS

    def _expire_locked(self) -> None:
        now = time.monotonic()
        for queue_id, queue in list(self.queues.items()):
            if queue.polling == 0 and now - queue.last_used > self.queue_idle_seconds:
                queue.alive = False
                del self.queues[queue_id]

    def expire(self) -> None:
        with self.cond:
            self._expire_locked()


    def subscribe(self, user_id: int, session_id: str) -> Subscriber:
        with self.cond:
            same = [s for s in self.subscribers if s.session_id == session_id and s.alive]
            for old in same[: max(0, len(same) - self.max_streams_per_session + 1)]:
                old.alive = False
            mine = [s for s in self.subscribers if s.user_id == user_id and s.alive]
            for old in mine[: max(0, len(mine) - self.max_streams_per_user + 1)]:
                old.alive = False
            sub = Subscriber(user_id=user_id, session_id=session_id)
            self.subscribers = [s for s in self.subscribers if s.alive] + [sub]
            self.cond.notify_all()
            return sub

    def unsubscribe(self, sub: Subscriber) -> None:
        with self.cond:
            sub.alive = False
            self.subscribers = [s for s in self.subscribers if s is not sub and s.alive]

    def end_streams(self, session_id: str) -> None:
        with self.cond:
            for sub in self.subscribers:
                if sub.session_id == session_id:
                    sub.alive = False
            self.cond.notify_all()

    def publish_phone(self, user_id: int, name: str, data: Any) -> None:
        with self.cond:
            for sub in self.subscribers:
                if sub.user_id == user_id and sub.alive:
                    if len(sub.events) >= MAX_SUBSCRIBER_EVENTS:
                        sub.alive = False
                        continue
                    sub.events.append((name, data))
            self.cond.notify_all()

    def users(self) -> set[int]:
        with self.cond:
            return {sub.user_id for sub in self.subscribers if sub.alive}

    def publish_all(self, name: str, data: dict[str, Any]) -> None:
        with self.cond:
            for user_id in {sub.user_id for sub in self.subscribers if sub.alive}:
                self.publish_phone(user_id, name, data)

    def next_events(self, sub: Subscriber, timeout: float) -> list[tuple[str, dict[str, Any]]] | None:
        deadline = time.monotonic() + timeout
        with self.cond:
            while sub.alive and not self.closed and not sub.events:
                left = deadline - time.monotonic()
                if left <= 0:
                    return []
                self.cond.wait(left)
            if not sub.alive or self.closed:
                return None
            events = list(sub.events)
            sub.events.clear()
            return events
