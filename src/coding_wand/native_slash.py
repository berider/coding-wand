
from __future__ import annotations

import functools
import re
from typing import Any, Callable, Iterable

from .i18n import N_, tr

RESERVED = "bot"
RESERVED_SPELLINGS = (RESERVED, "zcb")

_NAME = re.compile(r"/([A-Za-z0-9_][A-Za-z0-9_:-]*)\Z")


def command_name(text: str) -> str | None:
    words = text.split(None, 1)
    found = _NAME.match(words[0]) if words else None
    return found.group(1) if found else None


def unwrapped(text: str) -> str | None:
    words = text.split(None, 1)
    if not words or words[0].lower() not in {"/" + name for name in RESERVED_SPELLINGS}:
        return None
    return "/" + (words[1] if len(words) > 1 else "")


CARRIED_OUT: dict[str, tuple[str, ...]] = {
    "claude": ("compact", "review"),
    "codex": ("compact", "review"),
    "antigravity": ("compact",),
}
_CARRIED_OUT_TEXT = {
    "compact": (N_("压缩会话上下文；带模型名时只这一次用那个模型压"), N_("[模型]")),
    "review": (N_("Codex 自带的代码审查，作为本会话的一轮"), N_("[base <分支> | commit <提交> | 说明]")),
}


def entry(name: Any, description: Any = "", hint: Any = "") -> dict[str, str] | None:
    if not isinstance(name, str) or not name.strip():
        return None
    return {
        "name": name.strip().lstrip("/"),
        "description": description.strip() if isinstance(description, str) else "",
        "hint": hint.strip() if isinstance(hint, str) else "",
    }


NOT_OFFERED_READ_FROM = "Claude Code 2.1.353"
NOT_OFFERED: dict[str, str] = {
    "workflow-launch-exec": "says of itself: server-launched sessions only",
    "heapdump": "named by the trial as not for a person (it says no more)",
    "auto-mode-setup": "takes a wizard's arguments, not a person's",
    "agents": "says of itself: (removed)",
    "extra-usage": "says of itself: renamed to /usage-credits",
}
INTERNAL_PREFIX = "__"


def offered(listed: Iterable[Any], bots_own: Iterable[str]) -> list[dict[str, Any]]:
    own = {name.lower() for name in bots_own} | set(RESERVED_SPELLINGS)
    return [
        item for item in listed
        if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"].strip()
        and item.get("terminal") is not True
        and item["name"].strip().lower() not in own
        and item["name"].strip() not in NOT_OFFERED and not item["name"].strip().startswith(INTERNAL_PREFIX)
    ]


def carried_out(backend: str) -> list[dict[str, str]]:
    return [
        {"name": name, "description": tr(_CARRIED_OUT_TEXT[name][0]), "hint": tr(_CARRIED_OUT_TEXT[name][1])}
        for name in CARRIED_OUT.get(backend, ())
    ]


def zcb_hints(names: Iterable[str]) -> Callable[[str], str]:
    pattern = re.compile(
        r"(?<![\w/.:-])(?<!-p )/(" + "|".join(sorted((re.escape(name) for name in names), key=len, reverse=True))
        + r")(?![\w/-])"
    )

    @functools.lru_cache(maxsize=4096)
    def rewrite(template: str) -> str:
        return pattern.sub(rf"/{RESERVED} \1", template)

    return rewrite
