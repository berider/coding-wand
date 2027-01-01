
from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Mapping
from typing import Any

from .i18n import tr

CLAUDE_COMPACT_RESERVE = 33_000

CODEX_REPORTED_PERCENT = 95
CODEX_COMPACT_PERCENT = 90

DEFAULT, AUTOCOMPACT, WINDOW = "default", "autocompact", "window"

REPORTED_LINE_BACKENDS = frozenset({"antigravity"})

_FROM_SESSION: Any = object()


def _positive(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


@dataclass(frozen=True)
class ContextView:
    used: int
    window: int | None
    limit: int | None
    origin: str | None
    backend: str = ""

    @property
    def denominator(self) -> int | None:
        return self.limit if self.limit is not None else self.window

    @property
    def percent(self) -> float | None:
        denominator = self.denominator
        return self.used * 100 / denominator if denominator else None

    @property
    def left(self) -> int | None:
        denominator = self.denominator
        return max(denominator - self.used, 0) if denominator else None

    @property
    def model_window(self) -> int | None:
        if self.window is None:
            return None
        return self.window * 100 // CODEX_REPORTED_PERCENT if self.backend == "codex" else self.window


def usable_limit(backend: str, window: Any, autocompact: Any, reported: Any = None) -> tuple[int | None, str | None]:
    window = _positive(window)
    setting = _positive(autocompact)
    if backend in REPORTED_LINE_BACKENDS:
        line = _positive(reported)
        if line is not None and (window is None or line <= window):
            return line, DEFAULT
        return None, None
    if window is None:
        return None, None
    if backend == "claude":
        line = window - CLAUDE_COMPACT_RESERVE
    elif backend == "codex":
        line = window * CODEX_COMPACT_PERCENT // CODEX_REPORTED_PERCENT
    else:
        return None, None
    if line <= 0:
        return None, None
    if setting is not None and setting < line:
        return setting, AUTOCOMPACT
    return line, DEFAULT


def context_view(backend: str, used: Any, window: Any, autocompact: Any = None,
                 reported: Any = None) -> ContextView | None:
    used = used if isinstance(used, int) and not isinstance(used, bool) and used >= 0 else None
    if used is None:
        return None
    window = _positive(window)
    limit, origin = usable_limit(backend, window, autocompact, reported)
    if limit is None and window is not None:
        origin = WINDOW
    return ContextView(used=used, window=window, limit=limit, origin=origin, backend=backend)


def session_view(session: Mapping[str, Any], used: Any = None, window: Any = None,
                 limit: Any = _FROM_SESSION) -> ContextView | None:
    if used is None:
        used, window = session.get("context_used"), session.get("context_window")
    elif window is None:
        window = session.get("context_window")
    if limit is _FROM_SESSION:
        limit = session.get("context_limit")
    return context_view(str(session.get("backend") or ""), used, window, session.get("autocompact"), limit)


def short_tokens(value: int) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if value >= 1_000:
        return f"{value / 1_000:.0f}k"
    return str(value)


def card_text(view: ContextView) -> str:
    denominator = view.denominator
    if not denominator:
        return short_tokens(view.used)
    if view.limit is None:
        return tr('{used}/{window} 窗口（{percent:.0f}%）', used=short_tokens(view.used),
                  window=short_tokens(denominator), percent=view.percent)
    return tr('{tokens}/{tokens_}（{p3:.0f}%）', tokens=short_tokens(view.used), tokens_=short_tokens(denominator),
              p3=view.percent)
