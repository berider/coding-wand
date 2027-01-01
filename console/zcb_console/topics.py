
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from .config import MAX_TOPIC_LENGTH

PERSON_MARK = "\u2063"
_PERSON = re.compile(r"([1-9][0-9]{0,14})" + PERSON_MARK)

NOTICE_TOPICS = (
    "CLI 版本变化", "CLI version changes",
    "账号登录到期", "Account login expiry",
    "备份提醒", "Backup alerts",
    "内存提醒", "Memory alerts",
)


def cut(topic: str) -> str:
    return " ".join(topic.split())[:MAX_TOPIC_LENGTH].rstrip()


def person_of(topic: str) -> int | None:
    found = _PERSON.match(topic)
    return int(found.group(1)) if found else None


def for_person(person: Mapping[str, Any], title: str) -> str:
    return title if person["owner"] else f"{person['id']}{PERSON_MARK} {title}"


def belongs(topic: str, person: Mapping[str, Any]) -> bool:
    carried = person_of(topic)
    return carried == person["id"] if carried is not None else bool(person["owner"])


def reserved(extra: Iterable[str] = ()) -> frozenset[str]:
    return frozenset(cut(topic).casefold() for topic in (*NOTICE_TOPICS, *extra))
