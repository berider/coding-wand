
from __future__ import annotations

BACKENDS: tuple[str, ...] = ("claude", "codex", "antigravity")
DEFAULT_BACKEND = "claude"
ALIASES: dict[str, str] = {"agy": "antigravity"}
LABELS: dict[str, str] = {"claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity"}
HEARS_AUDIO: frozenset[str] = frozenset({"antigravity"})


def normalize(name: str | None) -> str | None:
    if name is None:
        return None
    key = name.strip().lower()
    key = ALIASES.get(key, key)
    return key if key in BACKENDS else None


def hears_audio(backend: str | None) -> bool:
    return backend in HEARS_AUDIO


def label(backend: str | None) -> str:
    text = (backend or "").strip()
    if not text:
        return LABELS[DEFAULT_BACKEND]
    known = normalize(text)
    return LABELS[known] if known is not None else text.capitalize()
