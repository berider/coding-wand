
from __future__ import annotations

import re
import string
from typing import Any

MAX_NEEDLE = 100
MAX_WORDS = 6
PAGE = 30
BEFORE_CHARS = 30
AFTER_CHARS = 90
CUT = "\u2026"

_FOLD = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)
_WORD = re.compile(r'"([^"]*[^"\s][^"]*)"|\u201c([^\u201c\u201d]*[^\u201c\u201d\s][^\u201c\u201d]*)\u201d|(\S+)')


def split_words(text: str) -> list[str]:
    found: dict[str, str] = {}
    for quoted, curly, plain in _WORD.findall(text):
        word = quoted or curly or plain
        found.setdefault(word.translate(_FOLD), word)
    return list(found.values())


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def piece(content: str, words: list[str]) -> dict[str, Any]:
    folded, wanted = content.translate(_FOLD), [word.translate(_FOLD) for word in words]
    at, length = min(((folded.find(word), -len(word)) for word in wanted if word in folded), default=(0, 0))
    end = at - length
    start, stop = max(0, at - BEFORE_CHARS), min(len(content), end + AFTER_CHARS)
    ahead, behind = CUT if start > 0 else "", CUT if stop < len(content) else ""

    places = []
    for word in wanted:
        place = folded.find(word, start, stop)
        while place >= 0:
            places.append((place, place + len(word)))
            place = folded.find(word, place + 1, stop)
    edges = [start]
    for left, right in sorted(places):
        if len(edges) > 1 and left <= edges[-1]:
            edges[-1] = max(edges[-1], right)
        else:
            edges += [left, right]
    edges.append(stop)
    parts = [_flat(content[left:right]) for left, right in zip(edges, edges[1:])]
    parts[0] = ahead + parts[0].lstrip()
    parts[-1] = parts[-1].rstrip() + behind
    return {"before": ahead + _flat(content[start:at]).lstrip(), "match": _flat(content[at:end]),
            "after": _flat(content[end:stop]).rstrip() + behind, "parts": parts}
