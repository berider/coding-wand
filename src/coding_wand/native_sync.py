from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Iterable, Iterator

from .claude_runner import (
    COMPACT_PROMPT, ENTRYPOINT, LOCAL_RESUME_COMMAND, is_api_error_message, is_bot_entrypoint, is_compaction, printed_text,
)
from .antigravity_runner import PICTURES_ATTACHED_HEADER, PICTURES_HEADER
from .attachments import names_for_blocks
from .clock import epoch_of
from .i18n_en import EN
from .backends import label as backend_label
from .native_slash import command_name
from .records import (
    find_agy_transcript,
    find_codex_rollout,
    find_transcript,
    list_agy_conversations,
    list_codex_rollouts,
)
from .state import StateStore
from .transport import ChatTransport
from .keepalive import is_tick
from . import i18n
from .i18n import tr


log = logging.getLogger(__name__)

INTERRUPT_MARKER = "[Request interrupted"
COMPACT_SUMMARY_PREFIX = "This session is being continued from a previous conversation"
TIP_EMPTY = ""
STALE_TURN_SECONDS = 30 * 60
_INJECTED_TAGS = (
    "command-name", "command-message", "command-args",
    "local-command-stdout", "local-command-stderr", "local-command-caveat",
    "system-reminder", "ide_selection", "ide_opened_file",
)
_INJECTED_BLOCK = re.compile(
    r"<(" + "|".join(_INJECTED_TAGS) + r")\b[^>]*>.*?</\1>", re.DOTALL
)
_CLI_ORIGINS = frozenset({"task-notification", "peer"})


_REVIEW_COMMANDS = frozenset({"/code-review", "/review"})


def command_output(event: dict[str, Any], opened_with: str, sent_by: Any = None) -> str | None:
    if event.get("type") != "system" or event.get("subtype") != "local_command":
        return None
    words = opened_with.split(None, 1)
    if not words:
        return None
    if words[0] not in _REVIEW_COMMANDS and not (
            is_bot_entrypoint(sent_by) and words[0] != COMPACT_PROMPT and command_name(words[0]) is not None):
        return None
    return printed_text(event.get("content"))


def _unended(current: dict[str, Any]) -> str:
    return "interrupted" if current.get("expanded") else "completed"


def _string(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _cli_made(event: dict[str, Any]) -> bool:
    origin = event.get("origin")
    return isinstance(origin, dict) and _string(origin.get("kind")) in _CLI_ORIGINS


_BOTS_OWN_CALLS = frozenset({LOCAL_RESUME_COMMAND, COMPACT_PROMPT})
_COMMAND_NAME = re.compile(r"<command-name>\s*(/[^\s<]+)\s*</command-name>")
_COMMAND_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.DOTALL)


def sent_command(event: dict[str, Any]) -> str | None:
    if not is_bot_entrypoint(event.get("entrypoint")):
        return None
    line: str | None = None
    if event.get("type") == "user":
        if event.get("isMeta") is True or event.get("isCompactSummary") is True \
                or event.get("isVisibleInTranscriptOnly") is True or _cli_made(event):
            return None
        message = event.get("message") if isinstance(event.get("message"), dict) else {}
        text = _text_parts(message.get("content"))
        found = _COMMAND_NAME.search(text) if text else None
        if found is None or typed_text(text):
            return None
        args = _COMMAND_ARGS.search(text)
        line = f"{found.group(1)} {args.group(1).strip()}".strip() if args else found.group(1)
    elif event.get("type") == "system" and event.get("subtype") == "local_command":
        content = event.get("content")
        if isinstance(content, str):
            line = content.strip()
    words = line.split(None, 1) if line else []
    if not words or command_name(words[0]) is None or words[0] in _BOTS_OWN_CALLS:
        return None
    return line


_DELIVERY_NOTE = re.compile(
    r"(?<!\s)\s*+(?:（Bot 附注，不是用户写的：.*）|\(Note from the Bot, not written by the user:.*\))\s*\Z", re.DOTALL
)


_NOTE_LINE = re.compile(
    r"^[ \t]*(?:（Bot 附注，不是用户写的：[^\n]*）|\(Note from the Bot, not written by the user:[^\n]*\))[ \t]*(?:\n|\Z)",
    re.MULTILINE,
)


_AGY_PICTURE_HEADERS = (PICTURES_ATTACHED_HEADER, EN[PICTURES_ATTACHED_HEADER], PICTURES_HEADER, EN[PICTURES_HEADER])
_AGY_PICTURES = re.compile(
    r"(?<!\s)(?:\s*+(?:" + "|".join(re.escape(header) for header in _AGY_PICTURE_HEADERS) + r")\n(?:- [^\n]*+\n?)+)+\Z"
)


def typed_text(text: str) -> str:
    return _DELIVERY_NOTE.sub("", _NOTE_LINE.sub("", _INJECTED_BLOCK.sub("", _AGY_PICTURES.sub("", text)))).strip()


_BOT_NOTES = ("（Bot 附注，不是用户写的：", "(Note from the Bot, not written by the user:")
_WORKER_FRAME = re.compile(
    r"这是一个 worker 会话：会话「|This is a worker session: the agent of the session “"
    r"|会话「.*?」的 agent 给你（它的 worker \d+）|The agent of the session “.*?” has left you \(its worker \d+\)")
_PASSED_ON = re.compile(
    r"（Bot 转交：下面是会话「([^」]*)」的 agent [^\n]*）\n\n"
    r"|\(Passed on by the Bot: what follows was written to you by the agent of the session “([^”]*)”[^\n]*\)\n\n")


def noted_by_a_bot(raw: str) -> bool:
    return any(note in raw for note in _BOT_NOTES)


@dataclass(frozen=True, slots=True)
class NativeTurn:
    turn_id: str
    user_text: str
    assistant_text: str
    status: str
    entrypoint: str | None
    model: str | None
    extra: int = 0
    context: int | None = None
    start_id: str | None = None
    bot: bool = False
    machine: str = ""

    def opening(self) -> tuple[str | None, str | None]:
        if self.machine:
            return self.user_text.removeprefix(self.machine).strip() or None, None
        if self.extra == 0 and _WORKER_FRAME.match(self.user_text):
            return None, None
        passed = _PASSED_ON.match(self.user_text)
        if passed:
            return self.user_text[passed.end():], passed.group(1) or passed.group(2) or ""
        return names_for_blocks(self.user_text) if self.bot else self.user_text, None

    @property
    def housekeeping(self) -> bool:
        return is_tick(self.user_text) or (self.opening()[0] is None and not self.assistant_text)


@dataclass(frozen=True, slots=True)
class ContextUsage:

    used: int
    window: int | None
    at: str


@dataclass(frozen=True, slots=True)
class Compaction:

    uuid: str
    trigger: str
    pre_tokens: int | None
    post_tokens: int | None
    at: str
    turn_id: str | None = None


@dataclass(frozen=True, slots=True)
class TranscriptSnapshot:
    session_id: str
    cwd: str
    title: str
    turns: tuple[NativeTurn, ...]
    marker: str
    last_model: str | None
    mtime: float
    last_effort: str | None = None
    subthread: bool = False
    originator: str | None = None
    compactions: tuple[Compaction, ...] = ()
    context: ContextUsage | None = None

    @property
    def running(self) -> NativeTurn | None:
        return self.turns[-1] if self.turns and self.turns[-1].status == "running" else None


def _text_parts(content: Any) -> str | None:
    if isinstance(content, str):
        text = content.strip()
        return text or None
    if not isinstance(content, list):
        return None
    parts = [
        item["text"]
        for item in content
        if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)
    ]
    text = "\n".join(part for part in parts if part).strip()
    return text or None


def _timestamp(event: dict[str, Any]) -> float | None:
    return epoch_of(event.get("timestamp"))


def transcript_marker(path: Path) -> str:
    stat = path.stat()
    return f"{stat.st_mtime_ns}:{stat.st_size}"


_snapshots: dict[str, tuple[str, "TranscriptSnapshot"]] = {}
_snapshots_lock = threading.Lock()
SNAPSHOTS_KEPT = 64


def snapshot_of(path: Path, backend: str) -> "TranscriptSnapshot":
    marker, key = transcript_marker(path), str(path)
    with _snapshots_lock:
        cached = _snapshots.get(key)
    if cached is not None and cached[0] == marker:
        return cached[1]
    if backend == "codex":
        snapshot = read_codex_rollout(path)
    elif backend == "antigravity":
        snapshot = read_agy_transcript(path)
    else:
        snapshot = read_transcript(path)
    with _snapshots_lock:
        _snapshots[key] = (marker, snapshot)
        while len(_snapshots) > SNAPSHOTS_KEPT:
            _snapshots.pop(next(iter(_snapshots)))
    return snapshot


@dataclass(frozen=True, slots=True)
class ChainTurn:

    prompt: str
    last: str
    user_text: str
    assistant_text: str
    at: str
    tick: bool
    extra: int = 0
    context: int | None = None


def chain_turns(path: Path | None) -> list[ChainTurn] | None:
    import json

    if path is None:
        return None
    info: dict[str, tuple[str | None, str, str, bool, str, int | None]] = {}
    boundaries: set[str] = set()
    outputs: dict[str, dict[str, Any]] = {}
    senders: dict[str, Any] = {}
    tip: str | None = None
    try:
        with path.open("rb") as handle:
            for raw in handle:
                try:
                    event = json.loads(raw)
                except ValueError:
                    continue
                uid = event.get("uuid") if isinstance(event, dict) else None
                if not isinstance(uid, str) or event.get("isSidechain") is True:
                    continue
                kind = event.get("type")
                parent = event.get("parentUuid") if isinstance(event.get("parentUuid"), str) else None
                message = event.get("message") if isinstance(event.get("message"), dict) else {}
                role, text, closes = "other", "", False
                context: int | None = None
                if kind == "system" and event.get("subtype") == "compact_boundary":
                    boundaries.add(uid)
                elif kind == "system" and event.get("subtype") == "turn_duration":
                    closes = True
                elif kind == "system" and event.get("subtype") == "local_command":
                    role = "output"
                    outputs[uid] = event
                    sent = sent_command(event)
                    if sent is not None:
                        role, text = "command", sent
                        senders[uid] = event.get("entrypoint")
                elif kind == "user" and not (event.get("isMeta") is True or event.get("isCompactSummary") is True
                                             or event.get("isVisibleInTranscriptOnly") is True or _cli_made(event)):
                    typed = _text_parts(message.get("content"))
                    typed = typed_text(typed) if typed else ""
                    sent = sent_command(event)
                    if sent is not None:
                        role, text = "command", sent
                        senders[uid] = event.get("entrypoint")
                    elif typed and not typed.startswith((COMPACT_SUMMARY_PREFIX, INTERRUPT_MARKER)):
                        role, text = "prompt", typed
                        senders[uid] = event.get("entrypoint")
                elif kind == "assistant":
                    role, text = "answer", _text_parts(message.get("content")) or ""
                    closes = bool(text) and _string(message.get("stop_reason")) in {"end_turn", "stop_sequence"}
                    usage = message.get("usage") if isinstance(message.get("usage"), dict) else {}
                    context = sum(
                        value for value in (usage.get(key) for key in (
                            "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
                        if isinstance(value, int) and not isinstance(value, bool) and value >= 0
                    ) or None
                info[uid] = (parent, role, text, closes, str(event.get("timestamp") or ""), context)
                if kind in ("user", "assistant", "attachment", "system"):
                    tip = uid
    except OSError:
        return None
    chain: list[str] = []
    seen: set[str] = set()
    cursor = tip
    while cursor is not None and cursor not in seen and cursor in info:
        seen.add(cursor)
        if cursor in boundaries:
            break
        chain.append(cursor)
        cursor = info[cursor][0]
    chain.reverse()
    turns: list[ChainTurn] = []
    current: dict[str, Any] | None = None
    closed = True
    of_command = False
    for uid in chain:
        _parent, role, text, closes, at, context = info[uid]
        if role in ("prompt", "command") and (current is None or closed or of_command):
            if current is not None:
                turns.append(ChainTurn(**current))
            current = {"prompt": uid, "last": uid, "user_text": text, "assistant_text": "", "at": at,
                       "tick": is_tick(text), "extra": 0, "context": None}
            closed, of_command = False, role == "command"
            continue
        if current is None:
            continue
        if role == "command":
            role = "output" if uid in outputs else "other"
        if role == "prompt":
            current["extra"] += 1
        current["last"] = uid
        if role == "answer" and text:
            current["assistant_text"] = text
        if role == "answer" and context is not None:
            current["context"] = context
        if role == "output" and not closed and current["extra"] == 0:
            answer = command_output(outputs[uid], current["user_text"], senders.get(current["prompt"]))
            if answer is not None:
                current["assistant_text"] = answer
                closed = True
        if closes:
            closed = True
    if current is not None:
        turns.append(ChainTurn(**current))
    return turns


def write_custom_title(path: Path | None, session_id: str, name: str) -> bool:
    import json

    if path is None:
        return False
    record = {"type": "custom-title", "sessionId": session_id, "customTitle": name}
    try:
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        return False
    return True


def read_transcript(path: Path) -> TranscriptSnapshot:
    import json

    turns: list[NativeTurn] = []
    current: dict[str, Any] | None = None
    meta_uuids: set[str] = set()
    summary_uuids: set[str] = set()
    compactions: list[Compaction] = []
    title = ""
    has_custom_title = False
    cwd = ""
    last_model: str | None = None
    last_effort: str | None = None
    stat = path.stat()

    with path.open("r", encoding="utf-8", errors="replace") as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if kind == "custom-title" and isinstance(event.get("customTitle"), str):
                title = event["customTitle"].strip()
                has_custom_title = True
                continue
            if kind == "ai-title" and not has_custom_title and isinstance(event.get("aiTitle"), str):
                title = event["aiTitle"].strip()
                continue
            if event.get("isSidechain") is True:
                continue
            if not cwd and isinstance(event.get("cwd"), str):
                cwd = event["cwd"]
            if kind == "user" and (
                event.get("isMeta") is True
                or event.get("isCompactSummary") is True
                or event.get("isVisibleInTranscriptOnly") is True
            ):
                if (current is not None and current.get("command") and not current.get("expanded")
                        and event.get("isCompactSummary") is not True):
                    current["expanded"] = True
                elif isinstance(event.get("uuid"), str):
                    (summary_uuids if event.get("isCompactSummary") is True else meta_uuids).add(event["uuid"])
                continue
            if kind == "system" and event.get("subtype") == "compact_boundary":
                meta = event.get("compactMetadata")
                if isinstance(event.get("uuid"), str):
                    meta = meta if isinstance(meta, dict) else {}
                    compactions.append(
                        Compaction(
                            uuid=event["uuid"],
                            trigger=str(meta.get("trigger") or "unknown"),
                            pre_tokens=meta.get("preTokens") if isinstance(meta.get("preTokens"), int) else None,
                            post_tokens=meta.get("postTokens") if isinstance(meta.get("postTokens"), int) else None,
                            at=str(event.get("timestamp") or ""),
                        )
                    )
                continue
            if kind == "assistant" and _string(event.get("parentUuid")) in meta_uuids:
                continue
            if kind == "assistant" and _string(event.get("parentUuid")) in summary_uuids and current is None:
                continue

            sent = sent_command(event)
            if sent is not None and (current is None or current.get("command")):
                if current is not None:
                    turns.append(_finish(current, _unended(current)))
                current = {
                    "id": event.get("uuid") or f"line-{len(turns)}",
                    "users": [sent],
                    "assistant": [],
                    "entrypoint": _string(event.get("entrypoint")),
                    "model": None,
                    "error": None,
                    "last_ts": _timestamp(event),
                    "command": True,
                }
                continue

            message = event.get("message") if isinstance(event.get("message"), dict) else {}
            if kind == "user":
                text = _text_parts(message.get("content"))
                text = typed_text(text) if text else None
                if not text:
                    continue
                if text.startswith(COMPACT_SUMMARY_PREFIX):
                    if isinstance(event.get("uuid"), str):
                        summary_uuids.add(event["uuid"])
                    continue
                if text.startswith(INTERRUPT_MARKER):
                    if current is not None:
                        turns.append(_finish(current, "interrupted"))
                        current = None
                    continue
                stamp = _timestamp(event)
                if current is not None:
                    same_client = current["entrypoint"] == event.get("entrypoint")
                    last = current.get("last_ts")
                    fresh = stamp is None or last is None or stamp - last < STALE_TURN_SECONDS
                    if same_client and fresh:
                        current["last_ts"] = stamp or last
                        if _cli_made(event):
                            continue
                        if not current.get("command"):
                            current["users"].append(text)
                            continue
                        turns.append(_finish(current, _unended(current)))
                    else:
                        turns.append(_finish(current, "interrupted"))
                    current = None
                current = {
                    "id": event.get("uuid") or f"line-{len(turns)}",
                    "users": [text],
                    "assistant": [],
                    "entrypoint": _string(event.get("entrypoint")),
                    "model": None,
                    "error": None,
                    "last_ts": stamp,
                    "machine": text if _cli_made(event) else "",
                }
                continue

            if kind == "assistant":
                if current is not None:
                    current["last_ts"] = _timestamp(event) or current.get("last_ts")
                    current["expanded"] = True
                model = message.get("model")
                if isinstance(model, str) and model and model != "<synthetic>":
                    last_model = model
                    if current is not None:
                        current["model"] = model
                effort = event.get("effort")
                if isinstance(effort, str) and effort:
                    last_effort = effort
                text = _text_parts(message.get("content"))
                if current is None:
                    continue
                if text:
                    current["assistant"].append(text)
                if is_api_error_message(event):
                    current["error"] = text or "API error"
                if text and _string(message.get("stop_reason")) in {"end_turn", "stop_sequence"}:
                    current["assistant"] = [text]
                    current["id"] = event.get("uuid") or current["id"]
                    turns.append(_finish(current, "failed" if current["error"] else "completed"))
                    current = None
                continue

            if current is not None and len(current["users"]) == 1:
                answer = command_output(event, current["users"][0], current["entrypoint"])
                if answer is not None:
                    current["assistant"] = [answer] if answer else []
                    current["id"] = event.get("uuid") or current["id"]
                    turns.append(_finish(current, "completed"))
                    current = None
                    continue

            if kind == "system" and event.get("subtype") == "turn_duration" and current is not None:
                current["id"] = event.get("uuid") or current["id"]
                turns.append(_finish(current, "failed" if current["error"] else "completed"))
                current = None

    if current is not None:
        turns.append(_finish(current, "running"))
    return TranscriptSnapshot(
        session_id=path.stem,
        cwd=cwd,
        title=title or (turns[0].user_text[:80] if turns else path.stem),
        turns=tuple(turns),
        marker=f"{stat.st_mtime_ns}:{stat.st_size}",
        last_model=last_model,
        mtime=stat.st_mtime,
        last_effort=last_effort,
        compactions=tuple(compactions),
    )


def own_entrypoints(name: str) -> frozenset[str]:
    return frozenset({name, name.replace("-", "_")})


def _label_codex_compactions(
    compactions: tuple[Compaction, ...], own_rows: list[dict[str, Any]]
) -> tuple[Compaction, ...]:
    by_turn = {
        str(row["native_turn_id"]): str(row.get("prompt") or "")
        for row in own_rows
        if row.get("native_turn_id")
    }
    labelled = []
    for item in compactions:
        prompt = by_turn.get(item.turn_id or "")
        trigger = item.trigger
        if prompt is not None:
            trigger = "manual" if is_compaction(prompt) else "auto"
        labelled.append(replace(item, trigger=trigger))
    return tuple(labelled)


def _context_fields(
    session: dict[str, Any], *, used: Any, window: Any, at: str
) -> dict[str, Any]:
    if not isinstance(used, int) or isinstance(used, bool) or used < 0:
        return {}
    moment = epoch_of(at)
    seen = epoch_of(session.get("context_at"))
    if moment is None or (seen is not None and moment <= seen):
        return {}
    fields: dict[str, Any] = {"context_used": used, "context_at": at}
    if isinstance(window, int) and not isinstance(window, bool) and window > 0:
        fields["context_window"] = window
    return fields


def _context_after_compaction(
    session: dict[str, Any], compactions: tuple[Compaction, ...]
) -> dict[str, Any]:
    newest = max(
        (c for c in compactions if isinstance(c.post_tokens, int) and c.at),
        key=lambda c: c.at,
        default=None,
    )
    if newest is None:
        return {}
    return _context_fields(session, used=newest.post_tokens, window=None, at=newest.at)


def _finish(current: dict[str, Any], status: str) -> NativeTurn:
    return NativeTurn(
        turn_id=str(current["id"]),
        user_text="\n\n".join(current["users"]).strip(),
        assistant_text="\n\n".join(current["assistant"]).strip(),
        status=status,
        entrypoint=current.get("entrypoint"),
        model=current.get("model"),
        extra=max(0, len(current["users"]) - 1),
        context=current.get("context"),
        start_id=current["start"] if current.get("start") and current["start"] != str(current["id"]) else None,
        bot=bool(current.get("bot")) or is_bot_entrypoint(current.get("entrypoint")),
        machine=current.get("machine") or "",
    )


def codex_thread_names(codex_home: Path) -> dict[str, str]:
    import json

    names: dict[str, str] = {}
    index = Path(codex_home) / "session_index.jsonl"
    try:
        with index.open("r", encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict) and isinstance(record.get("id"), str) and isinstance(record.get("thread_name"), str):
                    names[record["id"]] = record["thread_name"].strip()
    except OSError:
        pass
    return names


def _item_text(item: dict[str, Any]) -> str:
    content = item.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "".join(part.get("text", "") for part in content if isinstance(part, dict) and isinstance(part.get("text"), str))


FORK_DEPTH = 64


def _rollout_records(path: Path) -> Iterator[tuple[int, dict[str, Any]]]:
    import json

    offset = 0
    with path.open("rb") as stream:
        for raw in stream:
            start, offset = offset, offset + len(raw)
            try:
                event = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if isinstance(event, dict):
                yield start, event


def _before(record: dict[str, Any], start: int, end_ordinal: int | None, end_byte: int | None) -> bool:
    ordinal = record.get("ordinal")
    if isinstance(ordinal, int) and not isinstance(ordinal, bool):
        return end_ordinal is None or ordinal < end_ordinal
    return end_byte is None or start < end_byte


def _rollout_of(path: Path, thread_id: str) -> Path | None:
    for parent in list(path.parents)[:5]:
        if parent.name == "sessions":
            return find_codex_rollout(parent.parent, thread_id)
    matches = sorted(path.parent.glob(f"rollout-*-{thread_id}.jsonl"))
    return matches[-1] if matches else None


def _whole(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def codex_records(path: Path, *, end_ordinal: int | None = None, end_byte: int | None = None,
                  _seen: tuple[Path, ...] = ()) -> Iterator[dict[str, Any]]:
    own = _rollout_records(path)
    head = next(own, None)
    if head is None:
        return
    start, first = head
    payload = first.get("payload") if first.get("type") == "session_meta" else None
    if payload is None and not _before(first, start, end_ordinal, end_byte):
        return
    yield first
    base = payload.get("history_base") if isinstance(payload, dict) else None
    if isinstance(base, dict) and isinstance(base.get("thread_id"), str) and base["thread_id"] and len(_seen) < FORK_DEPTH:
        parent = _rollout_of(path, base["thread_id"])
        if parent is not None and parent != path and parent not in _seen:
            upto = _whole(base.get("end_ordinal_exclusive"))
            if upto is not None and end_ordinal is not None:
                upto = min(upto, end_ordinal)
            try:
                for record in codex_records(parent, end_ordinal=upto if upto is not None else end_ordinal,
                                            end_byte=_whole(base.get("end_byte_offset")), _seen=(*_seen, path)):
                    if record.get("type") != "session_meta":
                        yield record
            except OSError as exc:
                log.info("codex rollout %s: its history base could not be read (%s)", path.name, exc)
    for start, record in own:
        if not _before(record, start, end_ordinal, end_byte):
            return
        yield record


def read_codex_rollout(path: Path, *, names: dict[str, str] | None = None) -> TranscriptSnapshot:
    turns: list[NativeTurn] = []
    current: dict[str, Any] | None = None
    session_id = ""
    cwd = ""
    originator: str | None = None
    last_model: str | None = None
    last_effort: str | None = None
    pending_turn_id: str | None = None
    compactions: list[Compaction] = []
    context: ContextUsage | None = None
    subthread = False
    stat = path.stat()
    for event in codex_records(path):
        kind = event.get("type")
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        if kind == "session_meta":
            session_id = str(payload.get("id") or payload.get("session_id") or session_id)
            cwd = str(payload.get("cwd") or cwd)
            if isinstance(payload.get("originator"), str):
                originator = payload["originator"]
            thread_source = payload.get("thread_source")
            if payload.get("parent_thread_id") or (isinstance(thread_source, str) and thread_source != "user"):
                subthread = True
            continue
        if kind == "turn_context" and isinstance(payload.get("model"), str):
            last_model = payload["model"]
            continue
        if kind != "event_msg":
            continue
        sub = _string(payload.get("type"))
        if sub == "token_count":
            info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
            last = info.get("last_token_usage") if isinstance(info.get("last_token_usage"), dict) else {}
            used = last.get("total_tokens")
            window = info.get("model_context_window")
            if isinstance(used, int) and not isinstance(used, bool) and used >= 0:
                context = ContextUsage(
                    used=used,
                    window=window if isinstance(window, int) and window > 0 else None,
                    at=str(event.get("timestamp") or ""),
                )
                if current is not None:
                    current["context"] = used
            continue
        if sub == "thread_settings_applied":
            settings = payload.get("thread_settings")
            if isinstance(settings, dict):
                if isinstance(settings.get("model"), str):
                    last_model = settings["model"]
                if isinstance(settings.get("reasoning_effort"), str):
                    last_effort = settings["reasoning_effort"]
            continue
        user_text: str | None = None
        raw = ""
        if sub == "user_message":
            raw = str(payload.get("message") or "")
            user_text = typed_text(raw)
        elif sub == "item_completed":
            item = payload.get("item") if isinstance(payload.get("item"), dict) else {}
            if str(item.get("type", "")).lower() == "contextcompaction":
                item_id = item.get("id")
                if item_id:
                    compactions.append(
                        Compaction(
                            uuid=f"{session_id or path.stem}:{item_id}",
                            trigger="unknown",
                            pre_tokens=None,
                            post_tokens=None,
                            at=str(event.get("timestamp") or ""),
                            turn_id=str(payload.get("turn_id") or "") or None,
                        )
                    )
                continue
            if item.get("type") == "UserMessage":
                raw = _item_text(item)
                user_text = typed_text(raw)
            elif item.get("type") == "AgentMessage" and current is not None:
                text = _item_text(item).strip()
                if text:
                    if item.get("phase") == "final_answer" and item.get("delivery") != "async":
                        current["answers"].append(text)
                    current["assistant"].append(text)
                continue
            else:
                continue
        if user_text is not None:
            text = user_text
            if not text:
                continue
            if current is not None and text in current["users"]:
                continue
            same_turn = current is not None and isinstance(payload.get("turn_id"), str) and payload["turn_id"] == current["id"]
            if current is not None and current["answers"] and not same_turn:
                turns.append(_finish(current, "completed"))
                current = None
            if current is None:
                current = {"id": pending_turn_id or str(payload.get("client_id") or f"line-{len(turns)}"),
                           "start": pending_turn_id,
                           "users": [text], "assistant": [], "answers": [], "entrypoint": None,
                           "model": last_model, "error": None, "bot": noted_by_a_bot(raw)}
                pending_turn_id = None
            else:
                current["users"].append(text)
            continue
        if sub == "task_started" and isinstance(payload.get("turn_id"), str):
            if current is not None and not current["answers"]:
                current["id"] = payload["turn_id"]
                current["start"] = payload["turn_id"]
            else:
                pending_turn_id = payload["turn_id"]
            continue
        if sub == "agent_message" and current is not None:
            text = str(payload.get("message") or "").strip()
            if text:
                if payload.get("phase") == "final_answer" and payload.get("delivery") != "async":
                    current["answers"].append(text)
                current["assistant"].append(text)
            continue
        if sub == "task_complete" and current is not None:
            current["id"] = str(payload.get("turn_id") or current["id"])
            last = payload.get("last_agent_message")
            final = current["answers"][-1] if current["answers"] else (str(last).strip() if isinstance(last, str) and last.strip() else None)
            current["assistant"] = [final] if final else current["assistant"][-1:]
            current["model"] = last_model
            turns.append(_finish(current, "completed"))
            current = None
            continue
        if sub in {"turn_aborted", "task_aborted", "task_cancelled"} and current is not None:
            if isinstance(payload.get("turn_id"), str):
                current["id"] = payload["turn_id"]
            current["assistant"] = current["assistant"][-1:]
            turns.append(_finish(current, "interrupted"))
            current = None
    if current is not None:
        turns.append(_finish(current, "running"))
    title = (names or {}).get(session_id) or (turns[0].user_text[:80] if turns else session_id)
    return TranscriptSnapshot(
        session_id=session_id or "-".join(path.stem.split("-")[-5:]),
        cwd=cwd,
        title=title,
        turns=tuple(turns),
        marker=f"{stat.st_mtime_ns}:{stat.st_size}",
        last_model=last_model,
        mtime=stat.st_mtime,
        last_effort=last_effort,
        compactions=tuple(compactions),
        context=context,
        subthread=subthread,
        originator=originator,
    )


def _matches_own_prompt(user_text: str, own_prompts: set[str]) -> bool:
    text = user_text.strip()
    return any(text == prompt or text.startswith(prompt + "\n") for prompt in own_prompts if prompt)


def codex_turn_is_own(turn: NativeTurn, own_turns: Iterable[dict[str, Any]]) -> bool:
    rows = list(own_turns)
    if turn.turn_id in {str(row["native_turn_id"]) for row in rows if row.get("native_turn_id")}:
        return True
    prompts = {str(row["prompt"]).strip() for row in rows if not row.get("native_turn_id")}
    return _matches_own_prompt(turn.user_text, prompts)


_AGY_REQUEST = re.compile(r"<USER_REQUEST>\n?(.*?)\n?</USER_REQUEST>", re.DOTALL)
_AGY_COMPACTION_PREFIX = "# Resuming from a compaction"


def _agy_request(content: Any) -> str:
    if not isinstance(content, str):
        return ""
    match = _AGY_REQUEST.search(content)
    return match.group(1) if match else content


def _agy_request_text(content: Any) -> str:
    return typed_text(_agy_request(content))


def _only_bot_notes(request: str) -> bool:
    return bool(request.strip()) and not _NOTE_LINE.sub("", request).strip()


def read_agy_transcript(path: Path) -> TranscriptSnapshot:
    import json

    turns: list[NativeTurn] = []
    current: dict[str, Any] | None = None
    compactions: list[Compaction] = []
    command_open = False
    last_status = "DONE"
    stat = path.stat()
    in_brain = path.parent.name == "logs" and path.parent.parent.name == ".system_generated"
    session_id = path.parent.parent.parent.name if in_brain else path.stem

    def close(status: str) -> None:
        nonlocal current
        if current is not None:
            if current["assistant_steps"] or not current["command"]:
                turns.append(_finish(current, status))
            current = None

    with path.open("r", encoding="utf-8", errors="replace") as stream:
        for number, line in enumerate(stream):
            try:
                step = json.loads(line)
            except ValueError:
                continue
            if not isinstance(step, dict):
                continue
            index = step.get("step_index") if isinstance(step.get("step_index"), int) else number
            kind, source = step.get("type"), step.get("source")
            last_status = str(step.get("status") or "DONE")
            if kind == "USER_INPUT":
                if _only_bot_notes(_agy_request(step.get("content"))):
                    continue
                close("completed" if current and current["assistant_steps"] else "interrupted")
                text = _agy_request_text(step.get("content"))
                command_open = text.startswith("/")
                name = command_name(text) if command_open else None
                if not text or (name or "").lower() == "compact":
                    continue
                current = {"id": f"step-{index}", "users": [text], "assistant": [], "assistant_steps": 0,
                           "answered": False, "entrypoint": None, "model": None, "command": name is not None,
                           "bot": noted_by_a_bot(_agy_request(step.get("content")))}
                continue
            if kind == "CHECKPOINT" and str(step.get("content") or "").startswith(_AGY_COMPACTION_PREFIX):
                compactions.append(Compaction(
                    uuid=f"{session_id}:step-{index}",
                    trigger="manual" if command_open else "auto",
                    pre_tokens=None, post_tokens=None, at=str(step.get("created_at") or ""),
                ))
                continue
            if current is None or source != "MODEL":
                continue
            if kind == "PLANNER_RESPONSE":
                current["assistant_steps"] += 1
                current["answered"] = not step.get("tool_calls")
                text = step.get("content")
                if isinstance(text, str) and text.strip():
                    current["assistant"] = [text.strip()]
            elif kind == "GENERIC":
                current["answered"] = False

    if current is not None:
        close("completed" if current["answered"] and last_status == "DONE" else "running")
    return TranscriptSnapshot(
        session_id=session_id,
        cwd="",
        title=turns[0].user_text[:80] if turns else session_id,
        turns=tuple(turns),
        marker=f"{stat.st_mtime_ns}:{stat.st_size}",
        last_model=None,
        mtime=stat.st_mtime,
        compactions=tuple(compactions),
    )


def agy_turn_is_own(turn: NativeTurn, own_prompts: Iterable[str]) -> bool:
    return _matches_own_prompt(turn.user_text, {str(p).strip() for p in own_prompts})


class NativeSyncer:

    def __init__(
        self,
        *,
        state: StateStore,
        transport: ChatTransport,
        projects_dir: Path,
        own_entrypoint: str = ENTRYPOINT,
        poll_seconds: float = 3.0,
        codex_home: Path | None = None,
        antigravity_home: Path | None = None,
    ) -> None:
        self.state = state
        self.transport = transport
        self.projects_dir = Path(projects_dir)
        self.codex_home = Path(codex_home) if codex_home else None
        self.antigravity_home = Path(antigravity_home) if antigravity_home else None
        self.own_entrypoint = own_entrypoint
        self.own_entrypoints = own_entrypoints(own_entrypoint)
        self.poll_seconds = poll_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._failures: dict[str, float] = {}
        self._reread_all = True

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, daemon=True, name="native-sync")
            self._thread.start()

    def shutdown(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def _loop(self) -> None:
        while not self._stop.wait(self.poll_seconds):
            try:
                self.sync_once()
            except Exception:
                log.exception("native sync cycle failed")

    def sync_once(self) -> int:
        published = 0
        force_reread, self._reread_all = self._reread_all, False
        for session in self.state.list_sync_sessions():
            retry_at = self._failures.get(session["id"], 0.0)
            if time.monotonic() < retry_at:
                continue
            try:
                published += self.sync_session(session, force_reread=force_reread)
                self._failures.pop(session["id"], None)
            except Exception:
                log.exception("native sync failed for session %s", session["id"])
                self._failures[session["id"]] = time.monotonic() + 60.0
        return published

    def sync_session(self, session: dict[str, Any], force_reread: bool = False) -> int:
        if self.state.get_running_turn(session["id"]) is not None:
            return 0
        backend = str(session.get("backend") or "claude")
        if backend == "codex":
            if self.codex_home is None:
                return 0
            path = find_codex_rollout(self.codex_home, str(session["cli_session_id"]))
        elif backend == "antigravity":
            if self.antigravity_home is None:
                return 0
            path = find_agy_transcript(self.antigravity_home, str(session["cli_session_id"]))
        else:
            path = find_transcript(self.projects_dir, str(session["cli_session_id"]))
        if path is None:
            return 0
        marker = transcript_marker(path)
        if marker == session.get("sync_marker") and not force_reread:
            return 0
        snapshot = snapshot_of(path, backend)
        if backend == "codex":
            own_rows = self.state.list_turns(session["id"])
            is_own = lambda turn: codex_turn_is_own(turn, own_rows)
            boundaries = _label_codex_compactions(snapshot.compactions, own_rows)
        elif backend == "antigravity":
            own_prompts = self._agy_own_prompts(session)
            is_own = lambda turn: agy_turn_is_own(turn, own_prompts)
            boundaries = snapshot.compactions
        else:
            is_own = lambda turn: turn.entrypoint in self.own_entrypoints
            boundaries = snapshot.compactions
        self.state.record_compactions(session["id"], boundaries)
        terminal = [turn for turn in snapshot.turns if turn.status != "running"]
        ids = [turn.turn_id for turn in terminal]
        cursor = session.get("sync_cursor")
        if snapshot.context is not None:
            fields: dict[str, Any] = _context_fields(
                session, used=snapshot.context.used,
                window=snapshot.context.window, at=snapshot.context.at,
            )
        else:
            fields = _context_after_compaction(session, boundaries)
        if cursor is None:
            pending: list[NativeTurn] = []
            new_cursor = ids[-1] if ids else TIP_EMPTY
        elif cursor == TIP_EMPTY:
            pending = terminal
            new_cursor = cursor
        elif cursor in ids:
            pending = terminal[ids.index(cursor) + 1 :]
            new_cursor = cursor
        else:
            log.info("session %s: sync cursor lost (compacted transcript?); resetting to tip", session["id"])
            pending = []
            new_cursor = ids[-1] if ids else TIP_EMPTY

        published = 0
        for turn in pending:
            if is_own(turn) or turn.housekeeping:
                new_cursor = turn.turn_id
                continue
            try:
                self._publish(session, turn)
            except Exception:
                log.exception("could not mirror native turn %s", turn.turn_id)
                if new_cursor != cursor:
                    fields["sync_cursor"] = new_cursor
                self._write_back(session, fields)
                return published
            published += 1
            new_cursor = turn.turn_id
            if turn.model:
                fields["last_model"] = turn.model
        if new_cursor != cursor:
            fields["sync_cursor"] = new_cursor
        if snapshot.last_effort and snapshot.last_effort != session.get("last_effort"):
            fields["last_effort"] = snapshot.last_effort
        fields["sync_marker"] = marker
        self._write_back(session, fields)
        return published

    def _agy_own_prompts(self, session: dict[str, Any]) -> list[str]:
        prompts: list[str] = []
        for row in self.state.list_turns(session["id"]):
            prompts.append(str(row.get("prompt") or ""))
            prompts.extend(str(item.get("text") or "") for item in self.state.turn_inputs_for(str(row["id"])))
        return prompts

    def _write_back(self, session: dict[str, Any], fields: dict[str, Any]) -> None:
        if not fields:
            return
        if not self.state.update_session_if_unchanged(
            session["id"], cli_session_id=session.get("cli_session_id"), **fields
        ):
            log.info(
                "session %s changed native session while syncing; dropping stale cursor",
                session["id"],
            )

    def _publish(self, session: dict[str, Any], turn: NativeTurn) -> None:
        with i18n.use(self.state.session_language(session)):
            self._publish_in(session, turn)

    def _publish_in(self, session: dict[str, Any], turn: NativeTurn) -> None:
        label = {"completed": "", "failed": tr("（出错）"), "interrupted": tr("（已中断）")}.get(turn.status, "")
        backend = str(session.get("backend") or "")
        agent = backend_label(backend)
        answer = turn.assistant_text or tr("（无文字回复）")
        opened, passed_on_from = turn.opening()
        words = opened or tr("（无文字）")
        if turn.bot:
            you = tr('**另一端 · 你**\n{p1}', p1=words)
            said = tr('**另一端 · {agent}{label}**\n{answer}', agent=agent, label=label, answer=answer)
        elif backend == "antigravity":
            you = tr('**终端侧 · 你**\n{p1}', p1=words)
            said = tr('**终端侧 · {agent}{label}**\n{answer}', agent=agent, label=label, answer=answer)
        else:
            you = tr('**VS Code 侧 · 你**\n{p1}', p1=words)
            said = tr('**VS Code 侧 · {agent}{label}**\n{answer}', agent=agent, label=label, answer=answer)
        if passed_on_from is not None:
            you = tr('**另一端 · 会话「{name}」的 agent 转来**\n{p1}', name=passed_on_from, p1=words)
        blocks = [said] if opened is None else [you, said]
        if turn.model:
            blocks.append(tr('*模型 {model}*', model=turn.model))
        self.transport.send_or_attach(
            stream_id=int(session["stream_id"]),
            topic=str(session["current_topic"]),
            content="\n\n".join(blocks),
        )
