
from __future__ import annotations

import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .attachments import UPLOAD_LINK
from .i18n import tr

PAGE = 30


@dataclass(frozen=True, slots=True)
class SentFile:
    name: str
    url: str
    message_id: int
    at: float


def sent_files(messages: Iterable[Mapping[str, Any]]) -> list[SentFile]:
    seen: set[str] = set()
    files: list[SentFile] = []
    for message in messages:
        for name, url in UPLOAD_LINK.findall(str(message.get("content") or "")):
            if url in seen:
                continue
            seen.add(url)
            files.append(SentFile(
                name=name.strip("`*_ ") or url.rsplit("/", 1)[-1],
                url=url, message_id=int(message.get("id") or 0), at=float(message.get("timestamp") or 0),
            ))
    return files


def matching(files: Sequence[SentFile], query: str) -> list[SentFile]:
    words = [word.lower() for word in query.split()]
    return [f for f in files if all(word in f.name.lower() or word in f.url.lower() for word in words)]


def unpreviewed(url: str) -> str:
    head, dot, extension = url.rpartition(".")
    return f"{head}%2E{extension}" if dot and "/" not in extension else url


def render(files: Sequence[SentFile], *, query: str, start: int, page: int = PAGE) -> str:
    shown = files[start:start + page]
    if not files:
        return (tr("本话题里没有 Bot 发过的、名字含「{query}」的文件。", query=query) if query
                else tr("本话题里还没有 Bot 发过的文件。"))
    if not shown:
        return tr("已经列完了（共 {total} 个）；再发一次同样的命令从头列。", total=len(files))
    end = start + len(shown)
    more = (tr("再发一次同样的命令看后 {count} 个", count=min(page, len(files) - end)) if end < len(files)
            else tr("已到最早的一个"))
    title = (tr("**📎 本话题 Bot 发过的、名字含「{query}」的文件**", query=query) if query
             else tr("**📎 本话题 Bot 发过的文件**"))
    lines = [title + tr("（第 {first}–{last} 个，共 {total} 个，新的在前；{more}）",
                        first=start + 1, last=end, total=len(files), more=more)]
    for number, item in enumerate(shown, start + 1):
        when = time.strftime("%m-%d %H:%M", time.localtime(item.at)) if item.at else ""
        lines.append(f"{number}. [{item.name}]({unpreviewed(item.url)})" + (f" · {when}" if when else ""))
    return "\n".join(lines)
