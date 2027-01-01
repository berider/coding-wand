
from __future__ import annotations

import contextvars
from contextlib import contextmanager
from typing import Any, Callable, Iterator

LANGUAGES = ("zh", "en")
DEFAULT = "zh"

_current: contextvars.ContextVar[str | None] = contextvars.ContextVar("zcb_language", default=None)


def set_default(language: str) -> None:
    global DEFAULT
    DEFAULT = language if language in LANGUAGES else "zh"


def current() -> str:
    return _current.get() or DEFAULT


def normalize(value: Any) -> str:
    return value if value in LANGUAGES else DEFAULT


@contextmanager
def use(language: str | None) -> Iterator[None]:
    token = _current.set(normalize(language))
    try:
        yield
    finally:
        _current.reset(token)


MARKED: set[str] = set()


def N_(template: str) -> str:
    MARKED.add(template)
    return template


_rewrite: Callable[[str], str] | None = None


def set_rewrite(rewrite: Callable[[str], str] | None) -> None:
    global _rewrite
    _rewrite = rewrite


def tr(template: str, /, **params: Any) -> str:
    if current() == "en":
        from .i18n_en import EN

        template = EN.get(template, template)
    if _rewrite is not None:
        template = _rewrite(template)
    return template.format(**params) if params else template
