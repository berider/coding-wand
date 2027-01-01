from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class IncomingScope:
    sender_id: int
    stream_id: int | None
    is_private_stream: bool
    sender_is_bot: bool = False


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    allowed: bool
    reason: str


@dataclass(frozen=True, slots=True)
class AccessPolicy:

    allowed_user_ids: frozenset[int]
    allowed_stream_ids: frozenset[int]

    def evaluate(self, scope: IncomingScope) -> PolicyDecision:
        if scope.sender_is_bot:
            return PolicyDecision(False, "bot sender")
        if scope.sender_id not in self.allowed_user_ids:
            return PolicyDecision(False, "sender is not allowlisted")
        if scope.stream_id is None:
            return PolicyDecision(False, "direct messages are disabled")
        if not scope.is_private_stream:
            return PolicyDecision(False, "channel is not private")
        if scope.stream_id not in self.allowed_stream_ids:
            return PolicyDecision(False, "channel is not allowlisted")
        return PolicyDecision(True, "allowed private channel")


def owner_of(allowed_user_ids: Iterable[int], named: int | None = None) -> int | None:
    ids = sorted(int(value) for value in allowed_user_ids)
    if named is not None:
        return int(named) if int(named) in ids else None
    return ids[0] if ids else None
