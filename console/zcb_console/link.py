
from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .hub import AWAY_SECONDS

MAX_WAIT_SECONDS = 30.0
MAX_PENDING = 64
MAX_PENDING_EACH = 8
ASK_SECONDS = {
    "session.info": 30.0,
    "commands.list": 30.0,
    "sessions.list": 30.0,
    "choices": 30.0,
    "dirs.list": 30.0,
    "usage.read": 30.0,
    "history.read": 100.0,
    "repo.news": 15.0,
}
OTHER_SECONDS = 30.0
MAX_ANSWER_BYTES = 1024 * 1024
LOOK_SECONDS = 1.0


class LinkError(Exception):

    def __init__(self, code: str, msg: str = "") -> None:
        super().__init__(f"{code}: {msg}" if msg else code)
        self.code = code
        self.msg = msg


@dataclass
class _Query:
    id: str
    op: str
    args: dict[str, Any]
    who: int | None = None
    taken: bool = False
    answer: dict[str, Any] | None = None
    done: bool = False


class Link:
    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.cond = threading.Condition()
        self.pending: dict[str, _Query] = {}
        self._polling = 0
        self._seen: float | None = None
        self.closed = False

    def close(self) -> None:
        with self.cond:
            self.closed = True
            self.cond.notify_all()

    def connected(self) -> bool:
        with self.cond:
            return self._connected()

    def _connected(self) -> bool:
        if self.closed:
            return False
        return self._polling > 0 or (self._seen is not None and self.clock() - self._seen <= AWAY_SECONDS)


    def ask(self, op: str, args: dict[str, Any], timeout: float | None = None, *,
            who: int | None = None) -> dict[str, Any]:
        deadline = time.monotonic() + (ASK_SECONDS.get(op, OTHER_SECONDS) if timeout is None else timeout)
        with self.cond:
            if not self._connected():
                raise LinkError("BOT_AWAY")
            if len(self.pending) >= MAX_PENDING or (who is not None and sum(
                    1 for waiting in self.pending.values() if waiting.who == who) >= MAX_PENDING_EACH):
                raise LinkError("TOO_MANY")
            query = _Query(id="q" + secrets.token_hex(8), op=op, args=args, who=who)
            self.pending[query.id] = query
            self.cond.notify_all()
            try:
                while not query.done and not self.closed:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        break
                    if not self._connected():
                        raise LinkError("BOT_AWAY")
                    self.cond.wait(min(left, LOOK_SECONDS))
            finally:
                self.pending.pop(query.id, None)
            answer = query.answer
        if answer is None:
            raise LinkError("BOT_AWAY" if self.closed else "TIMEOUT")
        if answer.get("ok") is not True:
            raise LinkError(str(answer.get("code") or "ERROR")[:60], str(answer.get("msg") or "")[:500])
        data = answer.get("data")
        if not isinstance(data, dict):
            raise LinkError("BAD_ANSWER", "data is not an object")
        return data


    def poll(self, wait: float, gone: Callable[[], bool] | None = None) -> list[dict[str, Any]]:
        deadline = time.monotonic() + max(0.0, min(wait, MAX_WAIT_SECONDS))
        with self.cond:
            self._polling += 1
            try:
                while True:
                    if gone is not None and gone():
                        return []
                    fresh = [query for query in self.pending.values() if not query.taken]
                    left = deadline - time.monotonic()
                    if fresh or left <= 0 or self.closed:
                        break
                    self.cond.wait(left if gone is None else min(left, LOOK_SECONDS))
                for query in fresh:
                    query.taken = True
                return [{"id": query.id, "op": query.op, "args": query.args} for query in fresh]
            finally:
                self._polling -= 1
                self._seen = self.clock()

    def answer(self, query_id: Any, answer: dict[str, Any]) -> bool:
        with self.cond:
            self._seen = self.clock()
            query = self.pending.get(query_id) if isinstance(query_id, str) else None
            if query is None or query.done:
                return False
            query.answer = answer
            query.done = True
            self.cond.notify_all()
            return True
