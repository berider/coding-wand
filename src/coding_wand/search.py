
from __future__ import annotations
from .i18n import N_, tr

from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import quote

SNIPPET_RADIUS = 60
MAX_HITS = 15
USAGE_TEXT = N_(
    "`/find <词>`：在**本频道**里做**纯字符串**匹配（中英文一样准）。\n"
    "多个词用空格分开表示「都要出现」，例如 `/find 备份 失败`。大小写不敏感。"
)


def terms_of(query: str) -> list[str]:
    return [term for term in query.split() if term]


HASH_REPLACEMENTS = {"%": ".", "(": ".28", ")": ".29", ".": ".2E"}


def encode_hash_component(text: str) -> str:
    return "".join(HASH_REPLACEMENTS.get(char, char) for char in quote(text, safe=""))


def encode_channel(stream_id: int, stream_name: str) -> str:
    return f"{stream_id}-{encode_hash_component(stream_name.replace(' ', '-'))}"


def topic_link(*, stream_id: int, stream_name: str, topic: str) -> str:
    return f"/#narrow/channel/{encode_channel(stream_id, stream_name)}/topic/{encode_hash_component(topic)}"


def message_link(*, stream_id: int, stream_name: str, topic: str, message_id: int) -> str:
    return f"{topic_link(stream_id=stream_id, stream_name=stream_name, topic=topic)}/near/{message_id}"


def is_search_traffic(content: str) -> bool:
    flat = " ".join(content.split())
    return (
        flat == "/find" or flat.startswith("/find ")
        or (flat.startswith("在本频道 ") and "条消息里找到" in flat)
        or flat.startswith("没有找到同时含 ")
        or (flat.startswith("Found ") and " messages in this channel containing " in flat)
        or flat.startswith("No message in this channel contains ")
        or (flat.startswith("在这台机器各个会话的 ") and "条消息里找到" in flat)
        or (flat.startswith("Found ") and " messages in this machine's chats containing " in flat)
        or flat.startswith("No message in this machine's chats contains ")
    )


def hit(content: str, terms: Sequence[str]) -> bool:
    if not terms:
        return False
    lowered = content.lower()
    return all(term.lower() in lowered for term in terms)


def snippet(content: str, terms: Sequence[str], radius: int = SNIPPET_RADIUS) -> str:
    flat = " ".join(content.split())
    lowered = flat.lower()
    starts = [lowered.find(term.lower()) for term in terms]
    at = min((start for start in starts if start >= 0), default=-1)
    if at < 0:
        head = flat[: radius * 2]
        return head + ("…" if len(flat) > len(head) else "")
    start, end = max(0, at - radius), min(len(flat), at + radius)
    return ("…" if start else "") + flat[start:end] + ("…" if end < len(flat) else "")


@dataclass(frozen=True, slots=True)
class Hit:
    message_id: int
    stream_id: int
    stream_name: str
    topic: str
    sender: str
    at: str
    text: str


def render(query: str, hits: Sequence[Hit], *, scanned: int, limit: int = MAX_HITS, links: bool = True) -> str:
    if not hits:
        return (
            tr('没有找到同时含 {quoted} 的消息（扫了本频道 {scanned} 条）。\n`/find` 只搜发出命令的这个频道，搜不到私信和别的频道。', quoted=_quoted(query), scanned=scanned)
        )
    shown = list(hits)[:limit]
    head = tr('在本频道 {scanned} 条消息里找到 **{p2}** 条含 {quoted}', scanned=scanned, p2=len(hits), quoted=_quoted(query))
    head += tr('，按时间倒序显示最近 {p1} 条：', p1=len(shown)) if len(hits) > len(shown) else tr("：")
    lines = [head]
    group: str | None = None
    for item in shown:
        if item.topic != group:
            group = item.topic
            lines.append(f"\n**{item.topic}**")
        if not links:
            lines.append(f"- {item.at} · {item.sender} · {item.text}")
            continue
        link = message_link(
            stream_id=item.stream_id, stream_name=item.stream_name,
            topic=item.topic, message_id=item.message_id,
        )
        lines.append(f"- {item.at} · {item.sender} · {item.text} [→]({link})")
    return "\n".join(lines)


def _quoted(query: str) -> str:
    return tr("「") + tr("」「").join(terms_of(query)) + tr("」")
