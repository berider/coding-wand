from __future__ import annotations

import logging
import queue
import re
import threading
import time
from collections import Counter
from collections.abc import Callable, Collection
from dataclasses import dataclass

from .claude_runner import TaskItem
from .transport import ChatTransport
from .transport_server import server_markdown
from .turn_diff import fence as fence_around
from . import i18n
from .i18n import N_, tr


log = logging.getLogger(__name__)

FLUSH_SECONDS = 5.0
THINKING_SECONDS = 15.0
MAX_CHARS = 9000
LATEST_CHARS = 200
RUNNING_FOOTER = N_("任务仍在运行。")
CLOSED_FOOTER = N_("进度记录已结束，结果见后续消息。")
CONTINUED_FOOTER = N_("本条已满，后续进度见下一条进度消息。")
STATUS, PROGRESS, TOOL = N_("状态"), N_("进度"), N_("工具")
_TOOL_NAME = re.compile(r"\*\*([^*\n]+)\*\*")


def elapsed_text(seconds: float) -> str:
    if seconds < 90:
        return f"{int(seconds)}s"
    minutes = max(1, round(seconds / 60))
    if minutes < 60:
        return tr('约 {p1} 分钟', p1=minutes)
    hours, minutes = divmod(minutes, 60)
    if not minutes:
        return tr('约 {hours} 小时', hours=hours)
    return tr('约 {hours} 小时 {minutes} 分钟', hours=hours, minutes=minutes)


@dataclass(frozen=True, slots=True)
class _Tasks:
    items: tuple[TaskItem, ...]


@dataclass(frozen=True, slots=True)
class _Meta:
    text: str


@dataclass(frozen=True, slots=True)
class _Thinking:
    tokens: int | None
    over: bool = False


class ProgressReporter:

    _STOP = object()

    def __init__(
        self,
        transport: ChatTransport,
        *,
        stream_id: int,
        topic: str,
        label: str,
        on_message_id: Callable[[int], None] | None = None,
        flush_seconds: float = FLUSH_SECONDS,
        thinking_seconds: float = THINKING_SECONDS,
        max_chars: int = MAX_CHARS,
        links: Callable[[str], str] | None = None,
        ref: str | None = None,
        on_edit_refused: Callable[[float, Exception], bool] | None = None,
        workers: Callable[[], str | None] | None = None,
    ) -> None:
        self.transport = transport
        self.workers = workers
        self._workers_line: str | None = None
        self.stream_id = stream_id
        self.on_edit_refused = on_edit_refused
        self.topic = topic
        self.label = label
        self.on_message_id = on_message_id
        self.flush_seconds = flush_seconds
        self.thinking_seconds = thinking_seconds
        self.max_chars = max_chars
        self.links = links
        self.ref = ref
        self._queue: queue.Queue[object] = queue.Queue()
        self._closed = threading.Event()
        self._last_entry: tuple[str, str] | None = None
        self._queued = 0
        self._count_lock = threading.Lock()
        self._entries: list[tuple[str, str]] = []
        self._start_index = 1
        self._event_count = 0
        self._tasks: tuple[TaskItem, ...] | None = None
        self._meta: str | None = None
        self._started: float | None = None
        self._elapsed: float | None = None
        self._thinking: _Thinking | None = None
        self._thinking_queued = False
        self._message_id: int | None = None
        self._last_sent: str | None = None
        self._steady = False
        self._sent_at = 0.0
        self._delivered = False
        self._failures = 0
        self.message_ids: list[int] = []
        self._language = i18n.current()
        self._thread = threading.Thread(target=self._run, daemon=True, name="progress")
        self._thread.start()


    def note(self, text: str) -> int | None:
        return self._put(STATUS, text)

    def progress(self, text: str) -> int | None:
        return self._put(PROGRESS, text)

    def activity(self, text: str) -> int | None:
        return self._put(TOOL, text)

    def tasks(self, items: tuple[TaskItem, ...]) -> None:
        if not self._closed.is_set():
            self._queue.put_nowait(_Tasks(items))

    def thinking(self, tokens: int | None = None) -> None:
        with self._count_lock:
            if self._closed.is_set():
                return
            over = tokens == 0
            self._thinking_queued = not over
            self._queue.put_nowait(_Thinking(None, over=True) if over
                                   else _Thinking(tokens if isinstance(tokens, int) and tokens > 0 else None))

    def meta(self, text: str) -> None:
        if text.strip() and not self._closed.is_set():
            self._queue.put_nowait(_Meta(text.strip()))

    def _put(self, kind: str, text: str) -> int | None:
        text = text.strip()
        entry = (kind, text)
        with self._count_lock:
            if not text or self._closed.is_set():
                return None
            thought, self._thinking_queued = self._thinking_queued, False
            if entry == self._last_entry:
                if thought:
                    self._queue.put_nowait(_Thinking(None, over=True))
                return self._queued
            self._last_entry = entry
            self._queued += 1
            self._queue.put_nowait(entry)
            return self._queued

    def start_clock(self, started: float) -> None:
        self._started = started

    def close(self, timeout: float = 15.0, *, elapsed: float | None = None) -> None:
        if self._closed.is_set():
            return
        if elapsed is not None:
            self._elapsed = elapsed
        self._closed.set()
        self._queue.put_nowait(self._STOP)
        self._thread.join(timeout=timeout)


    def _run(self) -> None:
        with i18n.use(self._language):
            self._run_in()

    def _run_in(self) -> None:
        pending: list[object] = []
        deadline: float | None = None
        while True:
            timeout = None if deadline is None else max(0.0, deadline - time.monotonic())
            try:
                item = self._queue.get(timeout=timeout)
            except queue.Empty:
                self._flush(pending)
                pending, deadline = [], None
                continue
            if item is self._STOP:
                self._flush(pending, final=True)
                return
            pending.append(item)
            if isinstance(item, _Thinking):
                if deadline is None:
                    deadline = time.monotonic() + self.thinking_seconds
            elif not self._delivered:
                self._flush(pending)
                pending, deadline = [], None
            else:
                soon = time.monotonic() + self.flush_seconds
                deadline = soon if deadline is None else min(deadline, soon)

    def _flush(self, pending: list[object], *, final: bool = False) -> None:
        dirty = final
        thought_before = self._thinking
        if self.workers is not None:
            try:
                line = self.workers()
            except Exception:
                log.exception("progress card: the workers' line could not be read; left out")
                line = None
            if line != self._workers_line:
                self._workers_line = line
                dirty = True
        for item in pending:
            if isinstance(item, _Tasks):
                before, self._tasks = self._tasks, item.items
                if self._entries and len(self._render(self._entries)) > self.max_chars:
                    self._tasks = before
                    self._continue()
                    self._tasks = item.items
                dirty = True
                continue
            if isinstance(item, _Meta):
                if item.text != self._meta:
                    self._meta = item.text
                    dirty = True
                continue
            if isinstance(item, _Thinking):
                self._thinking = None if item.over else item
                continue
            self._thinking = None
            kind, text = item
            if self.links is not None:
                try:
                    text = self.links(text)
                except Exception:
                    log.exception("progress links failed; text kept as written")
            if kind == TOOL:
                text = " ".join(text.split())
            if self._entries and len(self._render([*self._entries, (kind, text)])) > self.max_chars:
                self._continue()
            self._entries.append((kind, self._fit(kind, text)))
            self._event_count += 1
            dirty = True
        if not (self._entries or self._tasks is not None or self._meta or final):
            return
        if dirty:
            self._deliver(footer=CLOSED_FOOTER if final else RUNNING_FOOTER)
        elif self._thinking != thought_before and self._steady:
            self._deliver(footer=RUNNING_FOOTER, thinking_only=True)

    def _leave(self) -> None:
        self._message_id = None
        self._last_sent = None
        self._steady = False

    def _continue(self) -> None:
        self._deliver(footer=CONTINUED_FOOTER)
        self._leave()
        self._start_index = self._event_count + 1
        self._entries = []

    def _fit(self, kind: str, text: str) -> str:
        over = len(self._render([*self._entries, (kind, text)])) - self.max_chars
        if over <= 0:
            return text
        note = tr("…（过长，已截断，共 {count} 字）", count=len(text))
        cut = _cut_outside_link(text, max(0, len(text) - over - len(note) - 1)).rstrip()
        opened = _open_fence(cut)
        if opened:
            cut += "\n" + opened
        return f"{cut}\n{note}"

    def _deliver(self, *, footer: str, thinking_only: bool = False) -> None:
        plain = self._render(self._entries, footer=footer, clock=False)
        if self._message_id is not None and plain == self._last_sent:
            return
        text = self._render(self._entries, footer=footer)
        try:
            if self._message_id is None:
                message_id = self.transport.send(stream_id=self.stream_id, topic=self.topic, content=text)
                self._message_id = message_id
                self._sent_at = time.monotonic()
                self.message_ids.append(message_id)
                if self.on_message_id:
                    self.on_message_id(message_id)
            else:
                self.transport.edit(message_id=self._message_id, content=text)
            self._last_sent = plain
            self._steady = True
            self._delivered = True
            self._failures = 0
        except Exception as exc:
            self._steady = False
            if thinking_only:
                log.warning("progress card %s: the thinking line's edit failed (%s: %s); left to the next entry",
                            self._message_id, type(exc).__name__, exc)
                return
            past_limit = False
            if self._message_id is not None and self.on_edit_refused is not None:
                try:
                    past_limit = bool(self.on_edit_refused(time.monotonic() - self._sent_at, exc))
                except Exception:
                    log.exception("on_edit_refused failed")
            if past_limit:
                log.warning("progress card %s is past the server's edit limit; continuing in a new message", self._message_id)
                self._leave()
                self._failures = 0
                self._deliver(footer=footer)
                return
            self._failures += 1
            log.exception("progress delivery failed (%d in a row)", self._failures)
            if self._failures >= 3 and self._message_id is not None:
                self._leave()
                self._failures = 0

    def _render(self, entries: list[tuple[str, str]], *, footer: str = RUNNING_FOOTER, clock: bool = True) -> str:
        running = footer == RUNNING_FOOTER
        ran = self._clock(closed=footer == CLOSED_FOOTER) if clock else ""
        meta = f"*{self._meta}{ran}*" if self._meta else ""
        footer = tr(footer)
        workers = f"*{self._workers_line}*" if self._workers_line else ""
        stay = "\n".join(part for part in (meta, workers) if part)
        below = bool(entries) or self._tasks is not None
        blocks = [tr('**{label} · 本轮进度**', label=self.label)]
        if meta:
            blocks.append(meta if below else stay)
        tools: list[tuple[int, str]] = []
        for number, (kind, text) in enumerate(entries, self._start_index):
            if kind == TOOL:
                tools.append((number, text))
                continue
            if tools:
                blocks.append(self._render_tools(tools))
                tools = []
            blocks.append(f"**{number}. {tr(kind)}**\n{text}")
        if tools:
            blocks.append(self._render_tools(tools))
            if running:
                latest = " ".join(tools[-1][1].split())
                if len(latest) > LATEST_CHARS:
                    latest = _cut_outside_link(latest, LATEST_CHARS).rstrip() + "…"
                blocks.append(tr("*最近：* {text}", text=latest))
        if running and self._thinking is not None:
            tokens = self._thinking.tokens
            blocks.append(tr("*思考中，约 {tokens} token*", tokens=f"{tokens:,}") if tokens else tr("*思考中…*"))
        if self._tasks is not None:
            blocks.append(self._render_tasks(self._tasks))
        if stay and (below or not meta):
            blocks.append(stay)
        total = self._event_count + max(0, len(entries) - len(self._entries))
        closing = tr('已记录 {total} 条事件。{footer}', total=total, footer=footer) if total else footer
        if self.ref:
            closing += tr(' · 回合 {ref}', ref=self.ref)
        blocks.append(f"*{closing}*")
        return "\n\n".join(blocks)

    def _clock(self, *, closed: bool) -> str:
        if closed and self._elapsed is not None:
            return " · " + tr('用时 {elapsed_text}', elapsed_text=elapsed_text(self._elapsed))
        if self._started is None:
            return ""
        seconds = max(0.0, time.monotonic() - self._started)
        if closed:
            return " · " + tr('用时 {elapsed_text}', elapsed_text=elapsed_text(seconds))
        return " · " + tr('已运行 {elapsed_text}', elapsed_text=elapsed_text(seconds))

    @staticmethod
    def _render_tools(tools: list[tuple[int, str]]) -> str:
        counts = Counter(match.group(1) if (match := _TOOL_NAME.match(text)) else None for _number, text in tools)
        others = counts.pop(None, 0)
        names = [f"{name} {count}" for name, count in counts.most_common()]
        if others and names:
            names.append(tr("其他 {count}", count=others))
        title = (tr("🔧 工具 ×{count}（{names}）", count=len(tools), names=tr("、").join(names)) if names
                 else tr("🔧 工具 ×{count}", count=len(tools)))
        title = title.replace("`", "").replace("~", "")
        lines = [f"**{number}.** {' '.join(text.split())}" for number, text in tools]
        return "```spoiler " + title + "\n" + "\n\n".join(lines) + "\n```"

    @staticmethod
    def _render_tasks(tasks: tuple[TaskItem, ...]) -> str:
        if not tasks:
            return tr("**任务清单**\n✅ 当前任务清单已清空。")
        icons = {"completed": "✅", "in_progress": "🔄", "pending": "⬜"}
        lines = [tr("**任务清单**")]
        for task in tasks:
            content = " ".join(task.content.split())[:500]
            if task.status == "completed":
                content = f"~~{content}~~"
            lines.append(f"{icons.get(task.status, '⬜')} {content}")
        return "\n".join(lines)


ASK_MARK = "\u2753"
_ASK_LINE = re.compile(r"^\s*(?:[-*+>]\s*|\d+[.)]\s+)?\u2753\ufe0f?")
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
ASK_ITEM_CHARS = 2000
ASK_BACKGROUND_CHARS = 1500
_LIST_LINE = re.compile(r" {0,3}(?:[-*+]|\d{1,2}[.)])\s+\S")


def asked_items(text: str) -> list[str]:
    return asked_parts(text)[0]


def asked_parts(text: str) -> tuple[list[str], str]:
    items: list[str] = []
    rest: list[str] = []
    current: list[str] | None = None
    fence: str | None = None

    def done() -> None:
        if not current:
            return
        item = "\n".join(current).strip()
        if item == ASK_MARK:
            return
        if len(item) > ASK_ITEM_CHARS:
            item = _cut_outside_link(item, ASK_ITEM_CHARS) + "…"
            opened = _open_fence(item)
            if opened:
                item += "\n" + opened
        items.append(item)

    for line in text.splitlines():
        match = _FENCE.match(line)
        if fence is not None or match:
            if fence is None:
                fence = match.group(1)
            elif _closes(line, fence):
                fence = None
            if current is not None:
                current.append(line.rstrip())
            else:
                rest.append(line)
            continue
        mark = _ASK_LINE.match(line)
        if mark:
            done()
            current = [ASK_MARK + " " + line[mark.end():].strip()]
        elif current is not None and line.strip():
            current.append(line.rstrip())
        else:
            if current is not None:
                done()
                current = None
            if line.strip():
                rest.append(line)
            elif rest and rest[-1].strip():
                rest.append("")
    done()
    return items, "\n".join(rest).strip()


def _open_fence(text: str) -> str | None:
    fence: str | None = None
    for line in text.splitlines():
        match = _FENCE.match(line)
        if not match:
            continue
        if fence is None:
            run = match.group(1)
            if run[0] == "`" and "`" in line.strip()[len(run):]:
                continue
            fence = run
        elif _closes(line, fence):
            fence = None
    return fence


def _closes(line: str, fence: str) -> bool:
    run = line.strip()
    return len(run) >= len(fence) and set(run) == {fence[0]}


def _cut_outside_link(text: str, limit: int) -> str:
    cut = text[:limit]
    opening = cut.rfind("[")
    if opening != -1 and "](" in cut[opening:] and ")" not in cut[cut.index("](", opening) + 2:]:
        return cut[:opening].rstrip()
    if opening != -1 and "]" not in cut[opening:]:
        return cut[:opening].rstrip()
    return cut


def _said(item: str, answer: str) -> bool:
    body = " ".join(item.removeprefix(ASK_MARK).split())
    return bool(body) and body in " ".join(answer.split())


def _fold(title: str, text: str) -> str:
    text = server_markdown(text)
    opened = _open_fence(text)
    if opened:
        text += "\n" + opened
    fence = fence_around(text)
    return f"{fence}spoiler {title}\n{text}\n{fence}"


def _cut_background(text: str, where: str | None) -> str:
    if len(text) <= ASK_BACKGROUND_CHARS:
        return text
    cut = _cut_outside_link(text, ASK_BACKGROUND_CHARS).rstrip() + "…"
    opened = _open_fence(cut)
    if opened:
        cut += "\n" + opened
    note = (tr("*（背景过长，已截断；全文在本轮进度卡，{where}）*", where=where) if where
            else tr("*（背景过长，已截断；全文在本轮进度卡）*"))
    return f"{cut}\n\n{note}"


ASK_CARD_FOOTER = N_("*在本话题直接回复：任务还在跑就交给它，已经结束就作为下一轮发给它。*")


class AskCard:

    _STOP = object()

    def __init__(
        self,
        transport: ChatTransport,
        *,
        stream_id: int,
        topic: str,
        label: str,
        links: Callable[[str], str] | None = None,
        ref: str | None = None,
        max_chars: int = MAX_CHARS,
    ) -> None:
        self.transport = transport
        self.stream_id = stream_id
        self.topic = topic
        self.label = label
        self.links = links
        self.ref = ref
        self.max_chars = max_chars
        self.items: list[str] = []
        self._shown: dict[int, str] = {}
        self._where: dict[int, str] = {}
        self._background: dict[int, str] = {}
        self._background_under: dict[int, int] = {}
        self._folds: dict[int, str] = {}
        self._message_ids: list[int] = []
        self._lock = threading.Lock()
        self._queue: queue.Queue[object] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._language = i18n.current()

    def collect(self, text: str, *, where: str | None = None) -> None:
        items, rest = asked_parts(text)
        self.add(items, where=where, background=rest)

    def add(self, items: list[str], *, where: str | None = None, background: str = "") -> None:
        with self._lock:
            fresh = [item for item in dict.fromkeys(items) if item not in self.items]
            if not fresh:
                return
            first = len(self.items)
            if where:
                for offset in range(len(fresh)):
                    self._where[first + offset] = where
            self.items.extend(fresh)
            if background.strip():
                last = len(self.items) - 1
                self._background[last] = background.strip()
                self._background_under.update(dict.fromkeys(range(first, last), last))
            self._queue.put_nowait(len(fresh))
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, daemon=True, name="ask-card")
                self._thread.start()

    def close(self, timeout: float = 15.0) -> None:
        with self._lock:
            thread = self._thread
        if thread is None:
            return
        self._queue.put_nowait(self._STOP)
        thread.join(timeout=timeout)

    def recap(self, answer: str | None, *, over: Collection[str] = ()) -> str:
        with self._lock:
            kept = [index for index, item in enumerate(self.items) if item not in over and not _said(item, answer or "")]
            left = [self._placed(index, self._shown.get(index) or self.items[index]) for index in kept]
            posted = bool(self._message_ids) and all(index in self._shown for index in kept)
        if not left:
            return ""
        title = (tr("\n\n**❓ 本轮中途问过你的事**（汇总在上面的「待你处理」卡片）\n\n") if posted
                 else tr("\n\n**❓ 本轮中途问过你的事**\n\n"))
        return title + "\n\n".join(left)

    def _run(self) -> None:
        with i18n.use(self._language):
            stopping = False
            while True:
                stopping = self._queue.get() is self._STOP or stopping
                while True:
                    try:
                        stopping = self._queue.get_nowait() is self._STOP or stopping
                    except queue.Empty:
                        break
                self._post()
                if stopping:
                    with self._lock:
                        if self._queue.empty():
                            self._thread = None
                            return

    def _placed(self, index: int, item: str, note: str = "") -> str:
        where = " · ".join(part for part in (self._where.get(index), note) if part)
        if not where:
            return item
        gap = "\n" if _LIST_LINE.match(item.rsplit("\n", 1)[-1]) else ""
        return item + gap + tr("\n*（{where}）*", where=where)

    def _linked(self, text: str) -> str:
        if self.links is None:
            return text
        try:
            return self.links(text)
        except Exception:
            log.exception("ask card links failed; text kept as written")
            return text

    def _post(self) -> None:
        with self._lock:
            pending = [(index, item, self._background.get(index), self._where.get(index))
                       for index, item in enumerate(self.items) if index not in self._shown]
        if not pending:
            return
        fresh: dict[int, str] = {}
        folds: dict[int, str] = {}
        for index, item, background, where in pending:
            fresh[index] = self._linked(item)
            if background:
                folds[index] = self._linked(_cut_background(background, where))
        with self._lock:
            shown_now = {**self._shown, **fresh}
            content = self._render(shown_now, {**self._folds, **folds})
            previous, count = self._message_ids, len(shown_now)
        try:
            message_ids = self.transport.send_text(stream_id=self.stream_id, topic=self.topic, content=content)
        except Exception:
            log.exception("could not post the ask card")
            return
        with self._lock:
            self._shown.update(fresh)
            self._folds.update(folds)
            self._message_ids = message_ids
        pointer = tr("*❓ 「待你处理」已更新为下面那张（共 {count} 件）。*", count=count)
        for message_id in previous:
            try:
                self.transport.edit(message_id=message_id, content=pointer)
            except Exception:
                log.exception("could not point the old ask card at the new one")

    def _limit(self) -> int:
        most = getattr(self.transport, "max_message_length", None)
        return min(self.max_chars, most) if isinstance(most, int) and 0 < most else self.max_chars

    def _render(self, shown: dict[int, str], folds: dict[int, str]) -> str:
        kept = dict(folds)
        limit = self._limit()
        while True:
            content = self._draw(shown, kept)
            if len(content) <= limit or not kept:
                return content
            del kept[min(kept)]

    def _draw(self, shown: dict[int, str], folds: dict[int, str]) -> str:
        numbers = {index: number for number, index in enumerate(sorted(shown), 1)}
        lines = [tr("**❓ 待你处理 · {label}**（{count} 件）", label=self.label, count=len(shown))]
        for index, number in numbers.items():
            under = index if index in self._background else self._background_under.get(index)
            if under is None or under not in numbers:
                note = ""
            elif under not in folds:
                note = tr("背景留在进度卡，这里放不下")
            else:
                note = tr("背景见第 {number} 件", number=numbers[under]) if under != index else ""
            block = f"**{number}.** " + self._placed(index, shown[index], note)
            if index in folds:
                block += "\n\n" + _fold(tr("背景"), folds[index])
            lines.append(block)
        closing = tr(ASK_CARD_FOOTER)
        if self.ref:
            closing += tr(" *回合 {ref}*", ref=self.ref)
        lines.append(closing)
        return "\n\n".join(lines)
