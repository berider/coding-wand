from __future__ import annotations

import collections
import hashlib
import json
import logging
import math
import os
import re
import secrets
import shutil
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
import threading
import time
from datetime import datetime, timedelta, timezone
import uuid
from pathlib import Path
from collections.abc import Iterable, Sequence
from typing import Any, Callable, Iterator

from .accounts import LOGIN, AccountTokenMissing, config_dir, effective_account, list_accounts, read_token
from .accounts import WorkerAccountMissing, resolve_worker, worker_account
from . import work_spool, workers as workers_module
from . import diskspace, housekeeping, spool as spool_module
from .attachments import UPLOAD_TOKEN, AttachmentFetcher, link_uploads, linked_paths, plan_uploads, upload_markup
from .codex_runner import account_status as codex_account_status, is_rate_limited as codex_is_rate_limited
from .antigravity_runner import USAGE_WINDOW_LABELS as ANTIGRAVITY_WINDOW_LABELS, USAGE_WINDOW_PREFIX as ANTIGRAVITY_WINDOW_PREFIX
from .backends import label as backend_label
from .context_view import ContextView, card_text as context_card_text, session_view, short_tokens
from .model_catalog import (
    CODEX_EFFORTS_NOT_OFFERED, ORCHESTRATOR_HINT, ModelInfo, agy_base, family_words, find as catalog_find, orchestrates,
    parse_official_models,
)
from .claude_runner import (
    SAY_RULE,
    SAY_WHY,
    answer_how,
    MCP_CHECK,
    PERMISSION_TIMEOUT_SECONDS,
    conversation_tip,
    cost_baseline,
    expose_transcript_to_root,
    init_event,
    still_continues,
    ENTRYPOINT, ClaudeRunner, FileRewind, PermissionAsk, SideAnswer, TurnCallbacks, TurnResult, TurnStatus_,
    disallowed_tools, display_path, same_permission_mode,
)
from .native_sync import (
    own_entrypoints,
    snapshot_of,
    agy_turn_is_own,
    chain_turns, codex_thread_names, codex_turn_is_own, find_codex_rollout, read_codex_rollout, read_transcript,
    write_custom_title,
)
from .config import Settings
from . import attachments as attachments_module, extra_mcp, keepalive, memory_watch, pending_restart, search
from . import versions as cli_versions
from .ingress import (
    ATTACHMENT_GRACE_SECONDS,
    ATTACHMENTS_ONLY_TEXT,
    Action,
    CatalogRequested,
    CloseRequested,
    DiffRequested,
    FilesRequested,
    FindRequested,
    ForkRequested,
    Ignored,
    RenameRequested,
    RewindRequested,
    RestoreRequested,
    UpgradeRequested,
    Reply,
    RestartRequested,
    SendFile,
    SessionRebound,
    SideQuestion,
    StopRequested,
    TurnInput,
    TurnQueued,
    UsageRequested,
    open_places,
)
from .outbox import DurableOutbox, OutboxDispatcher
from . import files_index, say_spool, send_spool, turn_diff, usage_spool
from .native_slash import carried_out, unwrapped
from .progress import ASK_MARK, AskCard, ProgressReporter, elapsed_text as _elapsed_text
from .state import StateConflict, StateStore, epoch_of, utc_now
from .transport import ChatTransport
from .transport_server import edit_limit_minutes, edit_limit_passed, given_up, is_refusal
from . import usage_api
from . import tell, tell_spool
from . import board_spool, boards
from .ingress import BoardRequested, TellRequested
from . import i18n
from .i18n import N_, tr


log = logging.getLogger(__name__)


REPOSITORY = Path(__file__).resolve().parents[2]


def _current_commit() -> str:
    import subprocess

    try:
        result = subprocess.run(
            ["git", "-C", str(REPOSITORY), "log", "-1", "--format=%h %s"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=False,
        )
        head = result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        head = ""
    return head[:120] if head else tr("（读不到当前提交）")


def _find_uv() -> str | None:
    found = shutil.which("uv")
    if found:
        return found
    name = "uv.exe" if os.name == "nt" else "uv"
    for candidate in (Path.home() / ".local" / "bin" / name, Path(sys.executable).parent / name):
        if candidate.is_file():
            return str(candidate)
    return None


UPLOAD_ROW_TRIES = 3


class ServerOutboundTransport:

    def __init__(self, transport: ChatTransport) -> None:
        self.transport = transport
        self._uploaded: dict[tuple[str, int, int], tuple[str, str]] = {}
        self._upload_locks: dict[tuple[str, int, int], threading.Lock] = {}
        self._upload_guard = threading.Lock()

    def _upload_once(self, path: str) -> tuple[str, str]:
        info = os.stat(path)
        key = (os.path.realpath(path), info.st_size, info.st_mtime_ns)
        with self._upload_guard:
            lock = self._upload_locks.setdefault(key, threading.Lock())
        with lock:
            if key not in self._uploaded:
                self._uploaded[key] = self.transport.upload(Path(path))
            return self._uploaded[key]

    def execute(self, operation: str, payload: dict[str, Any], attempts: int = 1) -> str | None:
        if operation == "send_message":
            with i18n.use(payload.get("language")):
                content = str(payload["content"])
                if payload.get("uploads"):
                    content = self.fill_uploads(content, payload["uploads"])
                ids = self.transport.send_or_attach(
                    stream_id=int(payload["stream_id"]),
                    topic=str(payload["topic"]),
                    content=content,
                    **({"files": payload["files"]} if payload.get("files") else {}),
                )
            return str(ids[-1]) if ids else None
        if operation == "update_message":
            try:
                self.transport.edit(message_id=int(payload["message_id"]), content=str(payload["content"]))
            except Exception as exc:
                if not is_refusal(exc):
                    raise
                log.warning("the server refused to edit message %s (%s); left as it is", payload["message_id"], exc)
            return str(payload["message_id"])
        if operation == "upload_file":
            with i18n.use(payload.get("language")):
                return self._upload_batch(payload, attempts)
        raise ValueError(f"unsupported outbox operation: {operation}")

    def fill_uploads(self, content: str, paths: list[str]) -> str:
        for index, path in enumerate(paths):
            token = UPLOAD_TOKEN.format(index=index)
            try:
                url, _ = self._upload_once(str(path))
            except FileNotFoundError:
                why = tr("文件已不在，未上传")
            except Exception as exc:
                log.exception("upload of linked file %s failed", path)
                if getattr(exc, "status", None) == 413:
                    why = tr("服务器拒收，文件超过服务器的上传上限；拆小再发")
                else:
                    why = tr("上传失败；可用 `/send` 取")
            else:
                content = content.replace(f"]({token})", f"]({url})")
                continue
            content = re.sub(
                r"!?\[([^\]\n]*)\]\(" + re.escape(token) + r"\)",
                lambda match: tr('{label}（{why}）', label=match.group(1), why=why),
                content,
            )
        return content

    def _upload_batch(self, payload: dict[str, Any], attempts: int = 1) -> str | None:
        parts = []
        aliases = payload.get("aliases") or [None] * len(payload["paths"])
        for path, caption, alias in zip(payload["paths"], payload["captions"], aliases):
            within = payload.get("within")
            if within and not send_spool.within(str(path), [within] if isinstance(within, str) else list(within)):
                parts.append(tr('{caption}：不在发件目录里，未上传', caption=caption) if isinstance(within, str)
                             else tr('{caption}：不在工作区，未上传', caption=caption))
                continue
            if not os.path.isfile(path):
                parts.append(tr('{caption}：文件已不在，未上传', caption=caption))
                continue
            try:
                url, name = self._upload_once(str(path))
            except Exception as exc:
                if given_up(exc):
                    parts.append(tr('{caption}：服务器拒收（{why}），未上传', caption=caption, why=str(exc)[:200]))
                    continue
                if attempts < UPLOAD_ROW_TRIES:
                    raise
                log.warning("upload of %s given up after %s tries of its row: %s", path, attempts, exc)
                parts.append(tr('{label}（{why}）', label=caption, why=tr("上传失败；可用 `/send` 取")))
                continue
            if alias:
                with self._upload_guard:
                    self._uploaded[(str(alias[0]), int(alias[1]), int(alias[2]))] = (url, name)
            parts.append(f"{caption}\n{upload_markup(path, url, name)}")
        ids = self.transport.send_or_attach(
            stream_id=int(payload["stream_id"]), topic=str(payload["topic"]), content="\n\n".join(parts),
        )
        return str(ids[-1]) if ids else None


CLI_BINARY_ATTRIBUTE = {"claude": "claude_bin", "codex": "codex_bin", "antigravity": "agy_bin"}
WAKEABLE_BACKENDS = frozenset({"claude", "antigravity"})
NATIVE_IMAGE_BACKENDS = frozenset({"codex", "antigravity"})
PERMISSION_MODE_BACKENDS = frozenset({"claude", "antigravity"})
AGY_RELAY_ENV = "ZCB_AGY_RELAY"
PRODUCT_ACCOUNTS = frozenset({"codex", "antigravity"})
KEEPALIVE_SCAN_SECONDS = 30.0
OTHER_BOT_WAIT_SECONDS = 30.0
OTHER_BOT_POLL_SECONDS = 1.0


DRY_RUN_NOTE = N_("*只是预览，没有执行。去掉「预览」再发一次就执行。*")


@dataclass(frozen=True)
class _Turn:

    prompt: str
    last: str
    user_text: str
    assistant_text: str
    at: str
    status: str
    extra: int = 0
    context: int | None = None


@dataclass
class _Unanswered:

    typed: list[str] = field(default_factory=list)
    answered: list[str] = field(default_factory=list)
    posted: list[str] = field(default_factory=list)
    fresh: bool = True
    reminders: int = 0
    reminding: bool = False


@dataclass(frozen=True)
class _Cut:
    kept: _Turn | None
    dropped: list[_Turn]
    point: str | None


def _context_after_cut(cut: "_Cut", window: Any) -> dict[str, Any]:
    if not cut.dropped:
        return {}
    if cut.kept is not None and isinstance(cut.kept.context, int):
        fields: dict[str, Any] = {"context_used": cut.kept.context, "context_at": utc_now()}
        if isinstance(window, int) and not isinstance(window, bool) and window > 0:
            fields["context_window"] = window
        return fields
    return {"context_used": None, "context_at": None}


def _extra_note(turn: "_Turn") -> str:
    return tr('（含 {count} 条追加消息）', count=turn.extra) if turn.extra else ""


class _Named:

    def __init__(self, ok: bool, why: str = "") -> None:
        self.ok, self.why = ok, why

    def __bool__(self) -> bool:
        return self.ok


def _tick_source() -> int:
    return -(uuid.uuid4().int >> 76)


class _Quiet:

    def note(self, text: str) -> None: ...
    def progress(self, text: str) -> None: ...
    def activity(self, text: str) -> None: ...
    def thinking(self, tokens: int | None = None) -> None: ...
    def tasks(self, items: Any) -> None: ...
    def meta(self, text: str) -> None: ...
    def start_clock(self, started: float) -> None: ...
    def close(self, timeout: float = 15.0, *, elapsed: float | None = None) -> None: ...


TICK_LAPSED_TEXT = N_(
    "🌡️ 这条保温在队里等过了缓存寿命，没有发请求——过期后再发只会整段重写。"
    "你下次开口时缓存自然重建，保温继续。"
)
REACTION_QUEUED = "hourglass"
REACTION_RUNNING = "eyes"
REACTION_OUTCOME = {"done": "check", "failed": "cross_mark", "interrupted": "stop_button"}
UNFINISHED = N_("Bot 内部出错，这一轮没有正常收尾（详见日志）。")
REACTION_READ = "book"
BOT_TOOLS_SETTING = "bot:tools"
BOT_DIRS_SETTING = "bot:add-dir"


class TurnExecutor:

    def __init__(
        self,
        *,
        settings: Settings,
        state: StateStore,
        transport: ChatTransport,
        runner: ClaudeRunner | None = None,
        poll_seconds: float = 2.0,
        attachments: AttachmentFetcher | None = None,
        codex_runner: Any | None = None,
        antigravity_runner: Any | None = None,
        send_root: Path | None = None,
        send_bin: Path | None = None,
    ) -> None:
        self.settings = settings
        self.send_root = send_root
        self.send_bin = send_bin
        self._send_lock = threading.Lock()
        self._usage_slots = threading.BoundedSemaphore(self.USAGE_ANSWERS_AT_ONCE)
        self._say_slots = threading.BoundedSemaphore(self.SAYS_AT_ONCE)
        self.usage_answer: Callable[[], str] | None = None
        self._says: dict[str, Callable[[str], bool]] = {}
        self.state = state
        self.transport = transport
        self.runner = runner
        self.runners: dict[str, Any] = {}
        if runner is not None:
            self.runners["claude"] = runner
        if codex_runner is not None:
            self.runners["codex"] = codex_runner
        if antigravity_runner is not None:
            self.runners["antigravity"] = antigravity_runner
        self.poll_seconds = poll_seconds
        self.attachments = attachments
        self.outbox = DurableOutbox(state)
        self.outbound = ServerOutboundTransport(transport)
        self.dispatcher = OutboxDispatcher(self.outbox, self.outbound)
        self.worker_id = f"zcb-{os.getpid()}"
        self._wake = threading.Event()
        self._login_checked: float | None = None
        self._units_checked: float | None = None
        self.memory_cgroup: tuple[str, Path] | None = None
        self._oom_kills: int | None = None
        self._oom_seen: set[int] = set()
        self._oom_unnamed: tuple[int, float] = (0, 0.0)
        self._memory_checked: float | None = None
        self._stop = threading.Event()
        self._workers: dict[str, threading.Thread] = {}
        self._record_locks: dict[str, int] = {}
        self._lock = threading.Lock()
        self._held: dict[str, int] = {}
        self._claim_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._files_thread: threading.Thread | None = None
        self._files_wake = threading.Event()
        self.request_restart: Callable[[], None] | None = None
        self.restart_idle_seconds = pending_restart.IDLE_SECONDS
        self._idle_since: float | None = None
        self._started_at = time.time()
        self._keepalive_checked = 0.0
        self.attachment_grace_seconds = ATTACHMENT_GRACE_SECONDS
        self._asked: dict[str, tuple[str, ...]] = {}
        self.boards_told: set[str] = set()
        self._read_unanswered: dict[str, _Unanswered] = {}
        self._midturn_posted: dict[str, list[str]] = {}
        self._cards: dict[str, AskCard] = {}
        self._permission_items: dict[str, dict[str, str]] = {}
        self.turn_ending: list[Callable[[str], None]] = []
        self.stopped_early: set[str] = set()
        self.finishing: set[str] = set()
        self._edit_limit_told = False
        self._edit_limit_lock = threading.Lock()
        self.workers = workers_module.Workers(
            register=workers_module.Register(settings.state_dir / "workers"), state=state, transport=transport,
            settings=settings, send_root=lambda: self.send_root,
        )
        self._work_thread: threading.Thread | None = None
        self.tells = tell.Tells(
            folder=settings.state_dir / "tell", state=state, transport=transport,
            owner_id=tell.owner_of(settings.allowed_user_ids, settings.owner_user_id),
            stream_ids=settings.allowed_stream_ids, console=settings.console_link, is_worker=self.workers.is_worker,
        )
        self._tell_thread: threading.Thread | None = None
        self.boards = boards.Boards(
            folder=settings.state_dir / "boards", state=state, transport=transport,
            owner_id=tell.owner_of(settings.allowed_user_ids, settings.owner_user_id), console=settings.console_link,
            configured=settings.board_stream_id,
            asker_of=lambda session_id: str((self.workers.register.of_session(session_id) or {}).get("asker") or "") or None,
        )
        self._board_thread: threading.Thread | None = None
        self._boards_looked = time.monotonic()


    def start(self) -> None:
        if self._thread is None:
            self._files_thread = threading.Thread(target=self._files_loop, daemon=True, name="outbox-files")
            self._files_thread.start()
            self._thread = threading.Thread(target=self._loop, daemon=True, name="executor")
            self._thread.start()

    def shutdown(self, timeout: float = 10.0) -> None:
        self._stop.set()
        self.wake()
        deadline = time.monotonic() + timeout
        for thread in (self._thread, self._files_thread):
            if thread is not None:
                thread.join(timeout=max(0.0, deadline - time.monotonic()))

    def _files_loop(self) -> None:
        while not self._stop.is_set():
            self._files_wake.clear()
            try:
                while (not self._stop.is_set()
                       and self.dispatcher.dispatch_once(lease_owner=self.worker_id, files=True) != "idle"):
                    self._wake.set()
            except Exception:
                log.exception("sending files failed")
            self._files_wake.wait(self.poll_seconds)

    def wake(self) -> None:
        self._wake.set()
        self._files_wake.set()

    def _upload_roots(self) -> tuple[Path, ...]:
        return (*self.settings.workspace_roots, self.settings.attachments_dir)

    def _send_refusal(self, manifest: Path, data: dict[str, Any], session: dict[str, Any] | None,
                      files: list[dict[str, Any]]) -> str | None:
        if session is None or not files:
            return "no such session, or no files"
        if not self._turn_live(session):
            return "no turn of the session is running or has just ended"
        snapshots = manifest.with_suffix("")
        roots = [str(root) for root in self._upload_roots()]
        for item in files:
            if not send_spool.within(str(item.get("snapshot") or ""), [str(snapshots)]):
                return f"snapshot outside its own directory: {item.get('snapshot')}"
            if not send_spool.within(str(item.get("source") or ""), roots):
                return f"source outside the workspace: {item.get('source')}"
        return None

    def _turn_live(self, session: Mapping[str, Any]) -> bool:
        now = time.time()
        return any(
            turn.get("status") == "running"
            or (epoch_of(turn.get("finished_at")) or 0) >= now - SEND_GRACE_SECONDS
            for turn in self.state.list_turns(str(session["id"]))
        )

    USAGE_ANSWERS_AT_ONCE = 4

    def _task_live(self, session: Mapping[str, Any]) -> bool:
        now = time.time()
        return any(
            (turn.get("kind") or "task") not in ("tick", "compact")
            and (turn.get("status") == "running"
                 or (epoch_of(turn.get("finished_at")) or 0) >= now - SEND_GRACE_SECONDS)
            for turn in self.state.list_turns(str(session["id"]))
        )

    def answer_usage_asks(self) -> int:
        if self.send_root is None or self.send_bin is None:
            return 0
        usage_spool.sweep(self.send_root)
        started = 0
        for ask in usage_spool.asks(self.send_root):
            if not self._usage_slots.acquire(blocking=False):
                break
            handed = False
            try:
                handed = self._start_usage_answer(ask)
            except Exception:
                log.exception("agent-usage question %s could not be taken up", ask)
            finally:
                if not handed:
                    self._usage_slots.release()
            started += handed
        return started

    def _start_usage_answer(self, ask: Path) -> bool:
        taken = usage_spool.take(ask)
        if taken is None:
            return False
        try:
            session = self.state.get_session(taken.parent.name)
            if session is None:
                log.warning("agent-usage question %s dropped: no such session", taken)
                usage_spool.drop(taken)
                return False
            threading.Thread(
                target=self._usage_thread, args=(taken, session), name="agent-usage", daemon=True,
            ).start()
        except Exception:
            usage_spool.drop(taken)
            raise
        return True

    def _usage_thread(self, taken: Path, session: Mapping[str, Any]) -> None:
        try:
            self._answer_usage(taken, session)
        finally:
            self._usage_slots.release()

    def _answer_usage(self, taken: Path, session: Mapping[str, Any]) -> None:
        try:
            with i18n.use(self.state.session_language(session)):
                if not self._task_live(session):
                    text = tr("`agent-usage` 只在这个会话的任务进行中能用。")
                elif self.usage_answer is None:
                    text = tr("这台 Bot 现在查不了额度。")
                elif not taken.exists():
                    return
                else:
                    try:
                        text = self.usage_answer()
                    except Exception as exc:
                        log.exception("agent-usage question %s could not be answered", taken)
                        text = tr('查额度时出错：{name}: {exc}', name=type(exc).__name__, exc=exc)[:500]
            usage_spool.answer(taken, text)
        except Exception:
            log.exception("agent-usage question %s was not answered", taken)
            usage_spool.drop(taken)

    SAYS_AT_ONCE = 8

    def take_says(self) -> int:
        if self.send_root is None or self.send_bin is None:
            return 0
        say_spool.sweep(self.send_root)
        started = 0
        for request in say_spool.requests(self.send_root):
            if not self._say_slots.acquire(blocking=False):
                break
            handed = False
            try:
                handed = self._start_say(request)
            except Exception:
                log.exception("agent-say text %s could not be taken up", request)
            finally:
                if not handed:
                    self._say_slots.release()
            started += handed
        return started

    def _start_say(self, request: Path) -> bool:
        claimed = say_spool.take(request)
        if claimed is None:
            return False
        try:
            threading.Thread(target=self._say_thread, args=claimed, name="agent-say", daemon=True).start()
        except Exception as exc:
            self._tell_say(claimed[0], self._say_failure(claimed[0], exc))
            raise
        return True

    def _say_thread(self, taken: Path, text: str | None, too_long: bool) -> None:
        try:
            self._say(taken, text, too_long)
        finally:
            self._say_slots.release()

    def _say(self, taken: Path, text: str | None, too_long: bool = False) -> None:
        refusal = ""
        try:
            session_id = taken.parent.name
            with self._lock:
                said = self._says.get(session_id)
            if text is None or said is None or not said(text):
                session = self.state.get_session(session_id)
                with i18n.use(self.state.session_language(session) if session is not None else None):
                    refusal = (tr("太长了：最多 {limit} 个字，什么都没发。分几次说，或者写进文件用 `agent-send` 发。",
                                  limit=say_spool.MAX_CHARS) if too_long
                               else tr("没有读到要说的话，什么都没发。") if text is None
                               else tr("`agent-say` 只在这个会话的任务进行中能用；这段话没有发出去。"))
        except Exception as exc:
            log.exception("agent-say text %s could not be passed on", taken)
            refusal = self._say_failure(taken, exc)
        self._tell_say(taken, refusal)

    def _say_failure(self, taken: Path, exc: Exception) -> str:
        try:
            session = self.state.get_session(taken.parent.name)
            language = self.state.session_language(session) if session is not None else None
        except Exception:
            language = None
        with i18n.use(language):
            return tr("Bot 处理这段话时出错，可能没有发出去：{name}: {exc}", name=type(exc).__name__, exc=exc)[:500]

    @staticmethod
    def _tell_say(taken: Path, refusal: str) -> None:
        try:
            say_spool.answer(taken, refusal)
        except OSError:
            log.exception("agent-say text %s: the command could not be told", taken)

    def deliver_sends(self) -> int:
        if self.send_root is None or self.send_bin is None:
            return 0
        queued = 0
        with self._send_lock:
            for manifest in send_spool.ready(self.send_root):
                try:
                    data = send_spool.load(manifest)
                    session = self.state.get_session(manifest.parent.name)
                    files = [item for item in data.get("files") or () if isinstance(item, dict)]
                    refused = self._send_refusal(manifest, data, session, files)
                    if refused:
                        log.warning("agent-send manifest %s not sent: %s", manifest, refused)
                        send_spool.mark(manifest, send_spool.ORPHAN)
                        continue
                    assert session is not None
                    language = self.state.session_language(session)
                    with i18n.use(language):
                        note = str(data.get("note") or "").strip()
                        captions = [tr("📎 `{name}`（任务中途发来）", name=item["name"]) for item in files]
                        if note:
                            captions[0] = f"{note}\n{captions[0]}"
                    self.outbox.enqueue(
                        idempotency_key=f"send:{session['id']}:{manifest.stem}",
                        operation="upload_file",
                        payload={
                            "stream_id": int(session["stream_id"]),
                            "topic": str(session["current_topic"]),
                            "paths": [str(item["snapshot"]) for item in files],
                            "captions": captions,
                            "language": language,
                            "aliases": [[str(item["source"]), int(item["size"]), int(item["mtime_ns"])] for item in files],
                            "within": str(manifest.with_suffix("")),
                        },
                    )
                    send_spool.mark(manifest, send_spool.QUEUED)
                    queued += 1
                except Exception:
                    log.exception("agent-send manifest %s could not be queued", manifest)
                    try:
                        send_spool.mark(manifest, send_spool.ORPHAN)
                    except OSError:
                        pass
        if queued:
            self.wake()
        return queued

    WORK_REQUESTS_AT_ONCE = 20

    def works_due(self) -> int:
        if self.send_root is None or self.send_bin is None:
            return 0
        work_spool.sweep(self.send_root)
        if self._work_thread is not None and self._work_thread.is_alive():
            return 0
        self.workers.reconcile()
        claimed = []
        for request in work_spool.requests(self.send_root)[:self.WORK_REQUESTS_AT_ONCE]:
            taken = work_spool.take(request)
            if taken is not None:
                claimed.append(taken)
        if claimed:
            self._work_thread = threading.Thread(target=self._work_requests, args=(claimed,), name="agent-work", daemon=True)
            self._work_thread.start()
        return len(claimed)

    def _work_requests(self, claimed: list[tuple[Path, Any]]) -> None:
        for taken, data in claimed:
            done, text = False, ""
            try:
                session = self.state.get_session(taken.parent.name)
                if session is None:
                    log.warning("agent-work request %s dropped: no such session", taken)
                    work_spool.drop(taken)
                    continue
                with i18n.use(self.state.session_language(session)):
                    try:
                        done, text = self.workers.request(session, data, live=self._tell_live(session))
                    except Exception as exc:
                        log.exception("agent-work request %s could not be handled", taken)
                        text = tr("Bot 处理这条请求时出错，可能没有做成：{name}: {exc}", name=type(exc).__name__, exc=exc)[:500]
                work_spool.answer(taken, done, text)
            except Exception:
                log.exception("agent-work request %s was not answered", taken)
                work_spool.drop(taken)

    TELL_REQUESTS_AT_ONCE = 20

    def tells_due(self) -> int:
        self.tells.sweep_due()
        if self.send_root is None or self.send_bin is None:
            return 0
        tell_spool.sweep(self.send_root)
        if self._tell_thread is not None and self._tell_thread.is_alive():
            return 0
        claimed = []
        for request in tell_spool.requests(self.send_root)[:self.TELL_REQUESTS_AT_ONCE]:
            taken = tell_spool.take(request)
            if taken is not None:
                claimed.append(taken)
        if claimed:
            self._tell_thread = threading.Thread(target=self._tell_requests, args=(claimed,), name="agent-tell", daemon=True)
            self._tell_thread.start()
        return len(claimed)

    def _tell_requests(self, claimed: list[tuple[Path, Any]]) -> None:
        for taken, data in claimed:
            done, text = False, ""
            try:
                session = self.state.get_session(taken.parent.name)
                if session is None:
                    log.warning("agent-tell request %s dropped: no such session", taken)
                    tell_spool.drop(taken)
                    continue
                with i18n.use(self.state.session_language(session)):
                    try:
                        done, text = self.tells.request(session, data, live=self._tell_live(session))
                    except Exception as exc:
                        log.exception("agent-tell request %s could not be handled", taken)
                        text = tr("Bot 处理这条请求时出错，可能没有提出：{name}: {exc}", name=type(exc).__name__, exc=exc)[:500]
                tell_spool.answer(taken, done, text)
            except Exception:
                log.exception("agent-tell request %s was not answered", taken)
                tell_spool.drop(taken)

    BOARD_REQUESTS_AT_ONCE = 20
    BOARDS_LOOK_SECONDS = 600.0

    def boards_due(self) -> int:
        if self.send_root is None or self.send_bin is None:
            return 0
        board_spool.sweep(self.send_root)
        if self._board_thread is not None and self._board_thread.is_alive():
            return 0
        if (((self.boards.stream_id is None and self.boards.configured is not None) or (self.tells.console and not self.tells.across))
                and time.monotonic() - self._boards_looked >= self.BOARDS_LOOK_SECONDS):
            self._boards_looked = time.monotonic()
            self._board_thread = threading.Thread(target=self._look_for_boards, name="agent-board-look", daemon=True)
            self._board_thread.start()
            return 0
        claimed = []
        for request in board_spool.requests(self.send_root)[:self.BOARD_REQUESTS_AT_ONCE]:
            taken = board_spool.take(request)
            if taken is not None:
                claimed.append(taken)
        if claimed:
            self._board_thread = threading.Thread(target=self._board_requests, args=(claimed,), name="agent-board", daemon=True)
            self._board_thread.start()
        return len(claimed)

    def _look_for_boards(self) -> None:
        try:
            had = self.boards.stream_id
            if self.boards.look(self.transport.private_stream_ids()) and had is None:
                log.info("boards: channel %s is there now", self.boards.stream_id)
        except Exception as exc:
            log.info("boards: the subscriptions could not be read (%s)", type(exc).__name__)

    def _board_requests(self, claimed: list[tuple[Path, Any]]) -> None:
        for taken, data in claimed:
            try:
                session = self.state.get_session(taken.parent.name)
                if session is None:
                    log.warning("board request %s dropped: no such session", taken)
                    board_spool.drop(taken)
                    continue
                with i18n.use(self.state.session_language(session)):
                    try:
                        reply = self.boards.request(session, data)
                    except Exception as exc:
                        log.exception("board request %s could not be handled", taken)
                        reply = boards.Reply(False, tr("Bot 处理这条请求时出错，可能没有做成：{name}: {exc}", name=type(exc).__name__, exc=exc)[:500])
                if (board_spool.answer(taken, reply.ok, reply.text, reply.state, reply.turn)
                        and reply.keep is not None and board_spool.was_read(taken)):
                    reply.keep()
            except Exception:
                log.exception("board request %s was not answered", taken)
                board_spool.drop(taken)

    def _tell_live(self, session: Mapping[str, Any]) -> bool:
        now = time.time()
        return any(
            (turn.get("kind") or "task") not in ("tick", "compact")
            and (turn.get("status") == "running"
                 or (epoch_of(turn.get("finished_at")) or 0) >= now - SEND_GRACE_SECONDS)
            for turn in self.state.list_turns(str(session["id"]))
        )

    def wait_idle(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                if not any(thread.is_alive() for thread in self._workers.values()):
                    return True
            time.sleep(0.05)
        return False

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            try:
                self.deliver_sends()
                self.answer_usage_asks()
                self.take_says()
                self.run_once()
                self.keepalive_due()
                self.attachments_due()
                self.tells_due()
                self.works_due()
                self.boards_due()
                self.login_expiry_due()
                self.units_due()
                self.memory_due()
                housekeeping.due()
                self.restart_if_armed_and_idle()
            except Exception:
                log.exception("executor cycle failed")
            self._wake.wait(self.poll_seconds)

    def run_once(self) -> None:
        while True:
            with self._claim_lock:
                turn = self.state.claim_next_turn(self.settings.max_concurrent_turns, except_sessions=self.held_sessions(),
                                                  worker_sessions=self.workers.sessions())
            if turn is None:
                break
            thread = threading.Thread(
                target=self._run_turn, args=(turn,), daemon=True, name=f"turn-{turn['id'][:8]}"
            )
            with self._lock:
                self._workers[turn["id"]] = thread
            thread.start()
        files = None if self._files_thread is None else False
        while self.dispatcher.dispatch_once(lease_owner=self.worker_id, files=files) != "idle":
            self._files_wake.set()

    @contextmanager
    def hold(self, session_id: str) -> Iterator[None]:
        self.hold_begin(session_id)
        try:
            yield
        finally:
            self.hold_end(session_id)

    def hold_begin(self, session_id: str) -> None:
        with self._claim_lock, self._lock:
            self._held[session_id] = self._held.get(session_id, 0) + 1

    def hold_end(self, session_id: str) -> None:
        with self._lock:
            if self._held.get(session_id, 0) <= 1:
                self._held.pop(session_id, None)
            else:
                self._held[session_id] -= 1
        self.wake()

    def uploading(self) -> bool:
        return self.outbox.sending(self.worker_id)

    def held_sessions(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._held)

    def restart_if_armed_and_idle(self) -> bool:
        marker = pending_restart.read(self.settings.state_dir)
        if marker is None or self.request_restart is None:
            self._idle_since = None
            return False
        if marker.get("fired_at") is not None:
            self._report_completed_restart(marker)
            self._idle_since = None
            return False
        armed_at = marker.get("armed_at")
        if isinstance(armed_at, (int, float)) and armed_at < self._started_at:
            log.info("dropping a restart marker armed before this process started")
            pending_restart.clear(self.settings.state_dir)
            self._idle_since = None
            return False
        if self.state.count_open_turns() or self.held_sessions() or self.uploading():
            self._idle_since = None
            return False
        now = time.monotonic()
        if self._idle_since is None:
            self._idle_since = now
            return False
        if now - self._idle_since < self.restart_idle_seconds:
            return False
        reason = str(marker.get("reason") or "").strip()
        stream_id = marker.get("stream_id")
        if isinstance(stream_id, int):
            with i18n.use(self.state.topic_language(stream_id, str(marker.get("topic") or ""))):
                notice = tr("所有任务已结束，正在重启以加载新代码")
                notice += tr('（{reason}）。', reason=reason) if reason else tr("。")
                notice += tr("约 1 分钟内恢复；期间发的消息会在恢复后处理。")
            try:
                self.transport.send_text(
                    stream_id=stream_id, topic=str(marker.get("topic") or ""), content=notice
                )
            except Exception:
                log.exception("could not announce the pending restart")
        if self.state.count_open_turns() or self.held_sessions() or self.uploading():
            log.info("a turn, a command or a file arrived while announcing the restart; waiting again")
            self._idle_since = None
            return False
        pending_restart.mark_fired(self.settings.state_dir)
        log.info("pending restart firing after %.0fs idle: %s", self.restart_idle_seconds, reason)
        self.request_restart()
        return True

    def _report_completed_restart(self, marker: dict[str, Any]) -> None:
        stream_id = marker.get("stream_id")
        if isinstance(stream_id, int):
            reason = str(marker.get("reason") or "").strip()
            fired_at = marker.get("fired_at")
            took = ""
            with i18n.use(self.state.topic_language(stream_id, str(marker.get("topic") or ""))):
                if isinstance(fired_at, (int, float)):
                    took = tr('，用时 {p1} 秒', p1=max(0, int(time.time() - fired_at)))
                notice = tr('✅ 重启完成{took}，现在运行 {current_commit}。', took=took, current_commit=_current_commit())
                if reason:
                    notice += tr('\n*本次重启的原因：{reason}*', reason=reason)
            try:
                self.transport.send_text(
                    stream_id=stream_id, topic=str(marker.get("topic") or ""), content=notice
                )
            except Exception:
                log.exception("could not confirm the completed restart")
        pending_restart.clear(self.settings.state_dir)


    def attachments_due(self) -> None:
        before = (datetime.now(timezone.utc) - timedelta(seconds=self.attachment_grace_seconds)).isoformat(timespec="milliseconds")
        try:
            stale = self.state.stale_attachment_sessions(before)
        except Exception:
            log.exception("could not list the waiting attachments")
            return
        for session_id, message_id in stale:
            if self.state.count_open_turns(session_id):
                continue
            session = self.state.get_session(session_id)
            if session is None:
                continue
            with i18n.use(self.state.session_language(session)):
                prompt = tr(ATTACHMENTS_ONLY_TEXT)
            try:
                _turn, created = self.state.enqueue_turn(session_id=session_id, source_message_id=message_id, prompt=prompt)
            except StateConflict:
                continue
            if created:
                log.info("session %s: attachments of message %s waited %ss for a text; running them as a task",
                         session_id, message_id, self.attachment_grace_seconds)
                self.wake()

    def login_expiry_due(self, *, now: float | None = None) -> None:
        if "claude" not in self.runners:
            return
        clock = time.monotonic()
        if self._login_checked is not None and clock - self._login_checked < LOGIN_CHECK_SECONDS:
            return
        self._login_checked = clock
        moment = time.time() if now is None else now
        settings = self.settings
        try:
            labels = list_accounts(settings.claude_accounts_dir)
        except Exception:
            log.exception("could not list the Claude accounts")
            return
        for label in labels:
            try:
                home = config_dir(settings.claude_accounts_dir, label, claude_home=settings.claude_home)
                expires = usage_api.login_expiry(home) if home is not None else None
                if expires is None or not 0 < expires - moment <= LOGIN_NOTICE_SECONDS:
                    continue
                key = f"login-expiry:{label}:{int(expires)}"
                if self.outbox.exists(key):
                    continue
                stream = settings.notice_stream_id
                topic = LOGIN_TOPICS[settings.default_language]
                with i18n.use(self.state.topic_language(stream, topic)):
                    content = login_expiry_notice(label, home, expires, moment)
                self.outbox.enqueue(
                    idempotency_key=key, operation="send_message",
                    payload={"stream_id": stream, "topic": topic, "content": content},
                )
            except Exception:
                log.exception("could not check when the login of account %s ends", label)

    def units_due(self) -> None:
        units = self.settings.watch_units
        if not units:
            return
        clock = time.monotonic()
        if self._units_checked is not None and clock - self._units_checked < UNIT_CHECK_SECONDS:
            return
        self._units_checked = clock
        for unit in units:
            try:
                self._unit_check(unit)
            except Exception:
                log.exception("could not check unit %s", unit)

    def memory_due(self) -> None:
        if self.memory_cgroup is None:
            return
        cgroup, events = self.memory_cgroup
        clock = time.monotonic()
        if self._memory_checked is not None and clock - self._memory_checked < MEMORY_CHECK_SECONDS:
            return
        self._memory_checked = clock
        count = memory_watch.oom_kills(events)
        if count is None:
            return
        before, self._oom_kills = self._oom_kills, count
        if before is not None and count <= before:
            return
        journal = systemd_output(["journalctl", "-k", "--since", f"-{MEMORY_JOURNAL_SECONDS:.0f}s", "-o", "cat", "--no-pager",
                                  "--grep", "oom-kill:|Killed process"])
        fresh = [item for item in memory_watch.killed(journal or "", cgroup) if item[0] not in self._oom_seen]
        if before is None:
            self._oom_seen.update(pid for pid, _name, _size in fresh)
            return
        owed, until = self._oom_unnamed
        late = min(owed, len(fresh)) if clock < until else 0
        named = fresh[late:late + count - before]
        self._oom_seen.update(pid for pid, _name, _size in fresh[:late] + named)
        owed = (owed - late if clock < until else 0) + (count - before - len(named))
        self._oom_unnamed = (owed, clock + MEMORY_JOURNAL_SECONDS if count - before > len(named) else until)
        log.warning("the OOM killer ended %d process(es) of the Bot's cgroup", count - before)
        stream = self.settings.notice_stream_id
        topic = MEMORY_TOPICS[self.settings.default_language]
        with i18n.use(self.state.topic_language(stream, topic)):
            if named:
                parts = []
                for _pid, name, size in named:
                    name = name.replace("`", "'")
                    parts.append(tr("`{name}`（内存里约 {size}）", name=name, size=memory_size(size)) if size and size >= 1 << 20
                                 else f"`{name}`")
                content = tr("⚠️ 内存不够用了，系统杀掉了 Bot 名下占内存最多的进程：{what}。", what=tr("、").join(parts))
            else:
                content = tr("⚠️ 内存不够用了，系统杀掉了 Bot 名下 {count} 个进程。", count=count - before)
            content += tr("被杀的如果是某一轮正在跑的命令，那条命令会以 Killed（退出码 137）结束；如果是 CLI 本身，那一轮会报错中断。"
                          "要处理很大的数据，请让模型分块做，不要一次全读进内存。")
        self.outbox.enqueue(
            idempotency_key=f"oom-kill:{self._started_at:.0f}:{count}", operation="send_message",
            payload={"stream_id": stream, "topic": topic, "content": content},
        )

    def _unit_check(self, unit: str) -> None:
        shown = systemd_output(["systemctl", "show", unit, "--property=" + ",".join(UNIT_PROPERTIES)])
        if shown is None:
            return
        props = dict(line.split("=", 1) for line in shown.splitlines() if "=" in line)
        if props.get("LoadState") != "loaded" or props.get("ActiveState") not in ("inactive", "failed"):
            return
        result = props.get("Result", "")
        if not result or result in ("success", "exec-condition"):
            return
        run = props.get("InvocationID") or props.get("ExecMainExitTimestamp") or props.get("InactiveEnterTimestamp") or ""
        ended = props.get("InactiveEnterTimestamp") or props.get("ExecMainExitTimestamp") or ""
        if not run:
            return
        key = f"unit-failed:{unit}:{run}"
        if self.outbox.exists(key):
            return
        if props.get("InvocationID"):
            argv = ["journalctl", f"_SYSTEMD_INVOCATION_ID={props['InvocationID']}", "-o", "cat", "-n", "6", "--no-pager"]
        else:
            argv = ["journalctl", "-u", unit, "-o", "cat", "-n", "6", "--no-pager"]
        lines = journal_excerpt(systemd_output(argv) or "")
        status = props.get("ExecMainStatus", "")
        stream = self.settings.notice_stream_id
        topic = UNIT_TOPICS[self.settings.default_language]
        with i18n.use(self.state.topic_language(stream, topic)):
            if result == "exit-code" and status == "0":
                content = tr("⚠️ `{unit}` 上一次运行失败（{result}）：主进程正常结束，之后的步骤失败，结束于 {ended}。",
                             unit=unit, result=result, ended=ended or "?")
            elif result == "exit-code":
                content = tr(
                    "⚠️ `{unit}` 上一次运行失败（{result}，退出码 {status}），结束于 {ended}。",
                    unit=unit, result=result, status=status or "?", ended=ended or "?",
                )
            else:
                content = tr("⚠️ `{unit}` 上一次运行失败（{result}），结束于 {ended}。",
                             unit=unit, result=result, ended=ended or "?")
            if lines:
                content += "\n" + tr("日志最后几行：") + "\n```text\n" + lines + "\n```"
        self.outbox.enqueue(
            idempotency_key=key, operation="send_message",
            payload={"stream_id": stream, "topic": topic, "content": content},
        )


    def keepalive_due(self) -> None:
        now = time.monotonic()
        if now - self._keepalive_checked < KEEPALIVE_SCAN_SECONDS:
            return
        self._keepalive_checked = now
        try:
            sessions = self.state.keepalive_sessions()
        except Exception:
            log.exception("could not list the keepalive sessions")
            return
        wall = time.time()
        for session in sessions:
            try:
                with i18n.use(self.state.session_language(session)):
                    self._keepalive_session(session, wall)
            except Exception:
                log.exception("keepalive check failed for session %s", session.get("id"))

    def _keepalive_session(self, session: dict[str, Any], now: float) -> None:
        session_id = str(session["id"])
        backend = str(session.get("backend") or "claude")
        if session_id in self.held_sessions():
            return
        if keepalive.unavailable(backend):
            self.state.update_session(session_id, keepalive_on=0)
            return
        last_turn = keepalive.anchor(
            epoch_of(session.get("last_turn_started")), epoch_of(session.get("last_turn_at"))
        ) or _newest(session.get("created_at")) or now
        retry = self._pending_retry(session)
        if retry is not None:
            failed, after = retry
            if any(turn.get("status") in ("queued", "running") for turn in after):
                return
            if after or now + keepalive.RETRY_MARGIN > last_turn + keepalive.window(backend)[0]:
                self.keepalive_pause(session, tr('保温请求未完成（{status}）', status=failed.get("status")))
                return
            if now < _retry_at(failed):
                return
        elif not keepalive.due(backend, last_turn, now):
            return
        hours = session.get("keepalive_hours")
        if isinstance(hours, (int, float)):
            last_prompt = _newest(session.get("last_prompt_at"), session.get("created_at")) or now
            if now >= keepalive.expires_at(last_prompt, float(hours)):
                self.keepalive_off(
                    session, tr('已保温满 {p1:g} 小时（`/keepalive on {p1:g}` 设的上限），自动停止。', p1=float(hours))
                )
                return
        if self.state.count_open_turns(session_id):
            return
        runner = self.runner_for(session)
        cli_session_id = str(session.get("cli_session_id") or "")
        if runner is None or runner.transcript_path(cli_session_id) is None:
            return
        if self._ide_turn_in_progress(session, cli_session_id) is not None:
            log.info("keepalive %s: VS Code is in this session; waiting", session_id)
            return
        free, descriptor = record_lock(runner.transcript_path(cli_session_id))
        if descriptor is not None:
            os.close(descriptor)
        if not free:
            log.info("keepalive %s: another Bot is in this session; waiting", session_id)
            return
        changed = self.cache_change(session)
        if changed:
            log.info("keepalive %s: not ticking: %s", session_id, changed)
            self.keepalive_pause(session, changed)
            return
        try:
            new_card = self._tick_card(session)
        except Exception:
            log.exception("could not post the keepalive card for %s", session_id)
            return
        if new_card is None:
            return
        _turn, created = self.state.enqueue_turn(
            session_id=session_id, source_message_id=_tick_source(), prompt=keepalive.PROMPT, kind="tick",
        )
        if created:
            log.info("keepalive %s: queued after %.0fs idle", session_id, now - last_turn)
            if not new_card:
                self.redraw_card(session_id)
            self.wake()

    def _pending_retry(
        self, view: dict[str, Any], *, settled: bool = False,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
        if view.get("last_turn_order") is None:
            return None
        later = self.state.turns_after(str(view["id"]), view.get("last_turn_order"))
        for index, turn in enumerate(later):
            if turn.get("kind") == "tick" and turn.get("status") == "failed" and _retry_at(turn) is not None:
                if not settled and _runtime(turn.get("runtime")).get("retry_settled"):
                    continue
                return turn, later[index + 1:]
        return None

    def _settle_retry(self, session_id: str) -> None:
        retry = self._pending_retry(self.state.keepalive_view(session_id) or {})
        if retry is None:
            return
        runtime = _runtime(retry[0].get("runtime"))
        runtime["retry_settled"] = True
        self.state.update_turn(str(retry[0]["id"]), runtime=json.dumps(runtime))

    def _overload_retry(self, session: dict[str, Any], turn_id: str, result: TurnResult) -> float | None:
        if str(session.get("backend") or "claude") != "claude" or result.status != "failed":
            return None
        if not keepalive.overloaded(result.api_error_status, result.error):
            return None
        if result.model_replied or result.written_files or result.cache_read_tokens or result.cache_write_tokens:
            return None
        session_id = str(session["id"])
        view = self.state.keepalive_view(session_id) or {}
        if view.get("last_turn_order") is None:
            return None
        later = self.state.turns_after(session_id, view.get("last_turn_order"))
        if any(t.get("kind") == "tick" and t.get("status") == "failed" and t.get("id") != turn_id for t in later):
            return None
        anchor = keepalive.anchor(epoch_of(view.get("last_turn_started")), epoch_of(view.get("last_turn_at")))
        now = time.time()
        if not keepalive.retry_fits(anchor, now, keepalive.window("claude")[0], scan=KEEPALIVE_SCAN_SECONDS):
            return None
        retry_at = now + keepalive.RETRY_DELAY
        runtime = _runtime((self.state.get_turn(turn_id) or {}).get("runtime"))
        runtime["retry_at"] = retry_at
        self.state.update_turn(turn_id, runtime=json.dumps(runtime))
        return retry_at

    def _tick_card(self, session: dict[str, Any]) -> bool | None:
        session_id = str(session["id"])
        card, since = session.get("keepalive_card"), session.get("keepalive_card_at")
        last_prompt = session.get("last_prompt_at")
        if card and since and not (last_prompt and str(last_prompt) >= str(since)):
            text = keepalive.card_text(self.state.card_ticks(session_id, str(since)))
            if len(text) < keepalive.CARD_MAX_CHARS:
                return False
        since = utc_now()
        ids = self.transport.send_text(
            stream_id=int(session["stream_id"]), topic=str(session["current_topic"]),
            content=keepalive.card_text([{"status": "queued", "queued_at": since}]),
        )
        if not ids:
            return None
        self.state.update_session(session_id, keepalive_card=int(ids[-1]), keepalive_card_at=since)
        return True

    def _edit_refused(self, age: float, exc: Exception, *, turn_id: str, stream_id: int, topic: str) -> bool:
        limit = getattr(self.transport, "edit_limit", None)
        if not edit_limit_passed(exc, age, limit):
            return False
        with self._edit_limit_lock:
            told, self._edit_limit_told = self._edit_limit_told, True
        if told:
            return bool(limit)
        return bool(limit)

    def redraw_card(self, session_id: str, *, key: str | None = None) -> None:
        session = self.state.get_session(session_id)
        if session is None or not session.get("keepalive_card") or not session.get("keepalive_card_at"):
            return
        with i18n.use(self.state.session_language(session)):
            content = keepalive.card_text(self.state.card_ticks(session_id, str(session["keepalive_card_at"])),
                                          context=session_view(session))
        if key:
            self.outbox.enqueue(
                idempotency_key=key, operation="update_message",
                payload={"message_id": int(session["keepalive_card"]), "content": content},
            )
            return
        try:
            self.transport.edit(message_id=int(session["keepalive_card"]), content=content)
        except Exception as exc:
            if not is_refusal(exc):
                log.exception("could not redraw the keepalive card for %s", session_id)
                return
            log.warning("the server refused to edit message %s (%s); left as it is", session["keepalive_card"], exc)

    def _tick_blocked(self, session: dict[str, Any], turn_id: str | None = None) -> str | None:
        view = self.state.keepalive_view(str(session["id"])) or session
        if view.get("keepalive_paused"):
            return tr('🌡️ 保温已暂停（{keepalive_paused}），这条没有发。', keepalive_paused=view['keepalive_paused'])
        anchor = keepalive.anchor(
            epoch_of(view.get("last_turn_started")), epoch_of(view.get("last_turn_at"))
        )
        ttl, _margin = keepalive.window(str(view.get("backend") or "claude"))
        if anchor is not None and time.time() - anchor >= ttl:
            return tr(TICK_LAPSED_TEXT)
        retry = self._pending_retry(view) if turn_id and anchor is not None else None
        if retry is not None and any(turn.get("id") == turn_id for turn in retry[1]):
            if time.time() + keepalive.RETRY_MARGIN > anchor + ttl:
                return tr(TICK_LAPSED_TEXT)
        changed = self.cache_change(view)
        if changed:
            self.keepalive_pause(view, changed)
            return tr('🌡️ {reason}，这条保温没有发。', reason=changed)
        return None

    def cache_change(self, view: dict[str, Any]) -> str | None:
        backend = str(view.get("backend") or "claude")
        runtime = _runtime(view.get("last_turn_runtime"))
        if view.get("compacted_since"):
            return tr("压缩过，缓存要等下一条任务重建")
        expected, was = self.model_for(view, resume=True), view.get("last_turn_model")
        if expected and was and not _same_model_on(backend, str(expected), str(was)):
            return tr('模型已从 `{was}` 改为 `{expected}`', was=was, expected=expected)
        ran, pinned = view.get("last_turn_effort"), view.get("effort_override")
        if ran and pinned and ran != pinned and runtime.get("per_turn_effort") is not True:
            return tr('Effort 已从 `{ran}` 改为 `{pinned}`', ran=ran, pinned=pinned)
        if backend == "claude":
            was_account, account = view.get("last_turn_account"), self.claude_account()
            try:
                worker = bool(view.get("id")) and self.workers.account_rule(view) == workers_module.WORKER
            except workers_module.RegisterUnreadable:
                worker, account = False, was_account
            if worker:
                account = worker_account(self.settings.state_dir) or was_account
            if was_account and was_account != account:
                return tr('Claude 账号已从 `{was}` 换成 `{now}`，缓存按账号分', was=was_account, now=account)
        elif backend == "antigravity":
            was_account, account = view.get("last_turn_account"), getattr(self.runners.get(backend), "last_account", None)
            if was_account and account and was_account != account:
                return tr('{agent} 账号已从 `{was}` 换成 `{now}`，缓存按账号分',
                          agent=backend_label(backend), was=was_account, now=account)
        was_build, build = view.get("last_turn_cli"), cli_versions.build_of(self.cli_binary(backend))
        if was_build and build and was_build != build:
            agent = backend_label(backend)
            before, after = cli_versions.build_label(was_build), cli_versions.build_label(build)
            if before == after:
                return tr('{agent} 的程序文件换过了，提示前缀会变', agent=agent)
            return tr('{agent} 从 {before} 升级到 {after}，提示前缀会变', agent=agent, before=before, after=after)
        if backend == "claude":
            default_mode = self.settings.claude_permission_mode
            ran_mode = runtime.get("permission_mode") or default_mode
            now_mode = view.get("permission_mode") or default_mode
            if not same_permission_mode(str(ran_mode), str(now_mode)):
                return tr('权限模式已从 `{was}` 改为 `{now}`，请求里的工具说明会变', was=ran_mode, now=now_mode)
            recorded = runtime.get("settings")
            now = self.cache_settings(str(view.get("cwd") or ""), str(now_mode)) if isinstance(recorded, dict) else None
            if isinstance(recorded, dict) and now is not None:
                for key in (BOT_TOOLS_SETTING, BOT_DIRS_SETTING):
                    if key not in recorded:
                        now.pop(key, None)
                names = keepalive.changed_settings(recorded, now)
                if names:
                    return tr('设置 {names} 改过了，请求内容会变', names=tr("、").join(f"`{name}`" for name in names))
            tip = runtime.get("tip")
            runner = self.runners.get("claude")
            if isinstance(tip, str) and runner is not None:
                path = runner.transcript_path(str(view.get("cli_session_id") or ""))
                if still_continues(path, tip) is False:
                    return tr("会话历史在别处被回退、分叉或压缩过，缓存的前缀对不上了")
        return None

    def cache_settings(self, cwd: str, permission_mode: str | None = None) -> dict[str, str] | None:
        fingerprint = keepalive.settings_fingerprint(
            cwd, self.settings.claude_home, permission_mode=self.settings.claude_permission_mode,
        )
        offered = extra_mcp.offered(getattr(self.runners.get("claude"), "extra_mcp_key", None))
        if fingerprint is not None and offered:
            fingerprint[f"mcp:{extra_mcp.server_name()}"] = extra_mcp.request_digest()
        if fingerprint is not None and self.runners.get("claude") is not None:
            denied = disallowed_tools(permission_mode or self.settings.claude_permission_mode)
            fingerprint[BOT_TOOLS_SETTING] = hashlib.sha256(json.dumps(sorted(denied)).encode()).hexdigest()[:16]
            dirs = json.dumps([str(path) for path in getattr(self.runners.get("claude"), "allowed_dirs", ())])
            fingerprint[BOT_DIRS_SETTING] = hashlib.sha256(dirs.encode()).hexdigest()[:16]
        return fingerprint

    def claude_account(self) -> str:
        return effective_account(self.settings.state_dir, self.settings.claude_accounts_dir)

    def cli_binary(self, backend: str) -> str | None:
        runner = self.runners.get(backend)
        attribute = CLI_BINARY_ATTRIBUTE.get(backend)
        return getattr(runner, attribute, None) if attribute else None

    def keepalive_pause(self, session: dict[str, Any], reason: str, *, after: str = "") -> None:
        try:
            self.state.update_session(str(session["id"]), keepalive_paused=reason)
            self._settle_retry(str(session["id"]))
        except Exception:
            log.exception("could not pause keepalive for %s", session.get("id"))
        with i18n.use(self.state.session_language(session)):
            content = tr('🌡️ {reason}，保温暂停。你下一条任务完成后自动恢复；`/keepalive off` 可关闭。', reason=reason)
        payload = {"stream_id": int(session["stream_id"]), "topic": str(session["current_topic"]), "content": content}
        if after:
            self.outbox.enqueue(
                idempotency_key=f"keepalive-pause:{after}", operation="send_message", payload=payload
            )
            return
        try:
            self.transport.send_text(**payload)
        except Exception:
            log.exception("could not announce the keepalive pause")

    def keepalive_off(self, session: dict[str, Any], text: str, *, after: str = "") -> None:
        try:
            self.state.update_session(str(session["id"]), keepalive_on=0)
        except Exception:
            log.exception("could not switch keepalive off for %s", session.get("id"))
        with i18n.use(self.state.session_language(session)):
            content = tr('🌡️ {text}\n*需要时 `/keepalive on` 重新打开。*', text=text)
        payload = {"stream_id": int(session["stream_id"]), "topic": str(session["current_topic"]), "content": content}
        if after:
            self.outbox.enqueue(
                idempotency_key=f"keepalive-off:{after}", operation="send_message", payload=payload
            )
            return
        try:
            self.transport.send_text(**payload)
        except Exception:
            log.exception("could not announce the keepalive change")


    def person_wrote(self, session: dict[str, Any]) -> None:
        turn = self.state.get_running_turn(str(session["id"]))
        runner = self.runner_for(session)
        if turn is not None and runner is not None:
            runner.restart_clock(str(turn["id"]))

    def runner_for(self, session: dict[str, Any]) -> Any | None:
        return self.runners.get(str(session.get("backend") or "claude"))

    def model_for(self, session: dict[str, Any], *, resume: bool) -> str | None:
        backend = str(session.get("backend") or "claude")
        if backend == "codex":
            return session.get("model_override")
        pinned = session.get("model_override") or (session.get("last_model") if resume else None)
        if backend == "antigravity":
            return pinned
        return pinned or self.settings.claude_model

    def _run_turn(self, turn: dict[str, Any]) -> None:
        try:
            language = self.state.session_language(self.state.get_session(turn["session_id"]))
        except Exception:
            language = None
        with i18n.use(language):
            self._run_turn_in(turn)

    def _run_turn_in(self, turn: dict[str, Any]) -> None:
        turn_id = turn["id"]
        result: TurnResult | None = None
        try:
            session = self.state.get_session(turn["session_id"])
            assert session is not None
            backend = str(session.get("backend") or "claude")
            runner = self.runner_for(session)
            if runner is None:
                self._record(
                    turn_id, session["id"],
                    TurnResult(status="failed", final_text=None,
                               error=tr('{backend} 后端未配置（本机没有可执行的 {backend} CLI），此任务未执行。', backend=backend),
                               cli_session_id=session.get("cli_session_id"), actual_model=None, raw_log_path=""),
                )
                return
            cli_session_id = session["cli_session_id"]
            if not cli_session_id and backend == "claude":
                cli_session_id = str(uuid.uuid4())
                self.state.update_session(session["id"], cli_session_id=cli_session_id)
            compacting = turn.get("kind") == "compact"
            keeping_warm = turn.get("kind") == "tick"
            reviewing = turn.get("kind") == "review"
            commanding = turn.get("kind") == "command"
            bare = reviewing or commanding
            agent = backend_label(backend)
            self.transport.react(int(turn["source_message_id"]), REACTION_QUEUED, remove=True)
            self.transport.react(int(turn["source_message_id"]), REACTION_RUNNING)
            card_since = time.time()
            reporter = _Quiet() if keeping_warm else ProgressReporter(
                self.transport,
                stream_id=int(session["stream_id"]),
                topic=str(session["current_topic"]),
                label=(tr('{agent} · 压缩上下文', agent=agent) if compacting
                       else tr('{agent} · 代码审查', agent=agent) if reviewing else agent),
                on_message_id=lambda message_id: self.state.update_turn(
                    turn_id, progress_message_id=message_id
                ),
                links=lambda text: self._progress_links(text, str(session["cwd"]), card_since),
                ref=turn_id[:8],
                on_edit_refused=lambda age, exc: self._edit_refused(
                    age, exc, turn_id=turn_id, stream_id=int(session["stream_id"]), topic=str(session["current_topic"])),
                workers=lambda: self.workers.card_line(str(session["id"]), card_since),
            )
            if not keeping_warm and not compacting:
                self._cards[turn_id] = AskCard(
                    self.transport,
                    stream_id=int(session["stream_id"]),
                    topic=str(session["current_topic"]),
                    label=agent,
                    links=lambda text: self._progress_links(text, str(session["cwd"]), card_since),
                    ref=turn_id[:8],
                )
            card = self._cards.get(turn_id)
            blocked = self._tick_blocked(session, turn_id) if keeping_warm else None
            if blocked:
                reporter.close()
                self._record(turn_id, session["id"], TurnResult(
                    status="done", final_text=blocked, error=None,
                    cli_session_id=cli_session_id, actual_model=None, raw_log_path="",
                ))
                log.info("keepalive %s: tick not sent: %s", session["id"], blocked)
                return
            busy, other_bot = self._take_record(turn_id, session, cli_session_id) if cli_session_id else (None, False)
            if other_bot and not keeping_warm:
                reporter.note(tr("另一端正在用这个会话，先等它结束，最多等 {seconds} 秒…", seconds=round(OTHER_BOT_WAIT_SECONDS)))
                deadline = time.monotonic() + OTHER_BOT_WAIT_SECONDS
                while other_bot and turn_id not in self.stopped_early and time.monotonic() < deadline:
                    if self._stop.wait(OTHER_BOT_POLL_SECONDS):
                        reporter.close()
                        return
                    busy, other_bot = self._take_record(turn_id, session, cli_session_id)
                if other_bot and turn_id in self.stopped_early:
                    reporter.close()
                    self._record(turn_id, session["id"], TurnResult(
                        status="interrupted", final_text=None, error=None,
                        cli_session_id=cli_session_id, actual_model=None, raw_log_path="",
                    ))
                    return
            if other_bot and keeping_warm:
                reporter.close()
                self._record(turn_id, session["id"], TurnResult(
                    status="done", final_text=tr("🌡️ 另一端正在用这个会话，这条保温没有发。"), error=None,
                    cli_session_id=cli_session_id, actual_model=None, raw_log_path="",
                ))
                return
            if busy is not None or other_bot:
                reporter.close()
                self._record(
                    turn_id,
                    session["id"],
                    TurnResult(
                        status="failed",
                        final_text=None,
                        error=(
                            tr('另一端正在用同一个会话，那边的任务还没结束；为避免两边同时写入，本任务未执行，等它结束后重发即可。')
                            if other_bot else
                            tr('终端侧正在同一会话中对话（{busy} 秒前仍有活动），为避免两边同时写入，本任务未执行；等它结束后重发即可。', busy=busy)
                            if backend == "antigravity" else
                            tr('VS Code 侧正在同一会话中对话（{busy} 秒前仍有活动），为避免两边同时写入，本任务未执行；等它结束后重发即可。', busy=busy)
                        ),
                        cli_session_id=cli_session_id,
                        actual_model=None,
                        raw_log_path="",
                    ),
                )
                return
            turn_account: tuple[str, str | None] | None = None
            if backend == "claude":
                try:
                    if self.workers.account_rule(session) == workers_module.WORKER:
                        turn_account = resolve_worker(self.settings.state_dir, self.settings.claude_accounts_dir)
                        self.workers.turn_started(str(session["id"]), turn_account[0])
                except (WorkerAccountMissing, workers_module.RegisterUnreadable) as exc:
                    reporter.close()
                    self._record(turn_id, session["id"], TurnResult(
                        status="failed", final_text=None, error=str(exc),
                        cli_session_id=cli_session_id, actual_model=None, raw_log_path="",
                    ))
                    return
            reporter.note(tr("正在压缩会话上下文…") if compacting else tr('任务已启动，等待 {agent} 响应…', agent=agent))
            prompt = turn["prompt"]
            attachments = (
                [] if compacting or keeping_warm or bare or turn_id in self.stopped_early
                else self.state.consume_attachments(session["id"], turn_id)
            )
            if attachments:
                attachments, block = self.fetch_attachments(attachments, backend)
                prompt += block
            if not compacting and not keeping_warm and not bare:
                prompt += delivery_note(i18n.current(), send=self.send_root is not None and self.send_bin is not None)
                reporter.note(AttachmentFetcher.notice(attachments))
                if self.send_root is not None and self.send_bin is not None and self.workers.offered(session):
                    prompt = workers_module.with_offer(prompt, i18n.current())
                if self.send_root is not None and self.send_bin is not None and self.tells.may_tell(session):
                    prompt = tell.with_offer(prompt, i18n.current())
                if self.send_root is not None and self.send_bin is not None and self.boards.offered(session):
                    prompt = boards.with_offer(prompt, i18n.current())
                    self.boards_told.add(turn_id)
            resume = bool(cli_session_id) and runner.transcript_path(cli_session_id) is not None
            once = turn.get("model_override")
            restore_model: str | None = None
            if once and backend == "codex":
                try:
                    restore_model = runner.thread_model(str(cli_session_id), str(session["cwd"]))
                    if not restore_model:
                        raise RuntimeError(tr("线程没有报告模型"))
                except Exception as exc:
                    reporter.close()
                    self._record(turn_id, session["id"], TurnResult(
                        status="failed", final_text=None,
                        error=(tr('读不到线程当前的模型（{name}: {exc}），压缩没有执行——否则临时模型会留在线程上改不回来。', name=type(exc).__name__, exc=exc)),
                        cli_session_id=cli_session_id, actual_model=None, raw_log_path="",
                    ))
                    return
            model = once or self.model_for(session, resume=resume)
            pinned = bool(session.get("model_override"))
            warm = _warm_label(session)
            effort_hint = session.get("effort_override") or session.get("last_effort")
            anchors = self.state.keepalive_view(session["id"]) or {}
            last_done = epoch_of(anchors.get("last_turn_at"))
            idle = time.time() - last_done if last_done else None
            baseline = (
                cost_baseline(runner.transcript_path(cli_session_id))
                if backend == "claude" and cli_session_id else None
            )
            seen: dict[str, Any] = {}

            def on_status(status: Any) -> None:
                if backend == "antigravity" and status.requested_permission_mode:
                    status = replace(status, permission_mode=status.requested_permission_mode)
                seen["status"] = status
                reporter.meta(self._meta_line(
                    status, effort=effort_hint, pinned=pinned,
                    account=turn_account[0] if turn_account else getattr(runner, "last_account", None),
                    warm=warm, session=session,
                ))

            session_mode = session.get("permission_mode") or self.settings.claude_permission_mode
            self.state.update_turn(
                turn_id, cli_build=cli_versions.build_of(self.cli_binary(backend)),
                effort=session.get("effort_override"),
                account=(turn_account[0] if turn_account else self.claude_account()) if backend == "claude" else None,
                runtime=json.dumps({"settings": self.cache_settings(str(session["cwd"]), session_mode),
                                    "permission_mode": session_mode})
                if backend == "claude" else None,
            )

            def card_where(number: int | None) -> str:
                at = time.strftime("%H:%M")
                return tr("进度第 {number} 条 · {at}", number=number, at=at) if number else at

            commands = self.send_root is not None and self.send_bin is not None and not compacting and not keeping_warm

            def on_progress(text: str, *, update: bool = False, aside: bool = False, said: bool = False) -> None:
                marked, text = answer_mark(text)
                if not text:
                    return
                where = card_where(reporter.progress(text))
                if card is not None:
                    card.collect(text, where=where)
                if aside:
                    return
                with self._lock:
                    read = self._answered(turn_id, marked or update and not commands)
                    lone = marked and said and not read
                    state = self._read_unanswered.get(turn_id)
                    if lone and state is not None:
                        read = list(state.answered)
                        if text.strip() in state.posted:
                            read, lone = [], False
                    if (read or lone) and state is not None:
                        state.posted.append(text.strip())
                if read or lone:
                    try:
                        self.transport.send_text(
                            stream_id=int(session["stream_id"]), topic=str(session["current_topic"]),
                            content=midturn_header(read) + self._progress_links(text, str(session["cwd"]), card_since),
                        )
                        self._midturn_posted.setdefault(turn_id, []).append(text)
                    except Exception:
                        log.exception("turn %s: could not post the mid-turn answer", turn_id)

            def on_ask(text: str, questions: tuple[tuple[str, tuple[str, ...]], ...]) -> None:
                if not questions:
                    on_progress(text)
                    return
                with self._lock:
                    state = self._read_unanswered.get(turn_id)
                    if state is not None and state.typed:
                        state.fresh = False
                        state.reminders = REMINDERS
                self._asked[turn_id] = questions[0][1] if len(questions) == 1 else ()
                if card is not None:
                    items = ask_items(agent, questions)
                    card.add(items, where=card_where(reporter.progress("\n\n".join(items))))
                    return
                try:
                    self.transport.send_text(
                        stream_id=int(session["stream_id"]), topic=str(session["current_topic"]),
                        content=self._progress_links(ask_message(agent, questions), str(session["cwd"]), card_since),
                    )
                    reporter.activity(tr("**Question** · 已单独发给你"))
                except Exception:
                    log.exception("turn %s: could not post the model's question", turn_id)

            language = i18n.current()
            say_lock = threading.Lock()
            say_open = True

            def on_say(text: str) -> bool:
                with say_lock:
                    if not say_open:
                        return False
                    with i18n.use(language):
                        on_progress(text, said=True)
                    return True

            def on_step() -> None:
                with self._lock:
                    state = self._read_unanswered.get(turn_id)
                    if state is None or not state.typed:
                        return
                    state.fresh = False
                    if (state.reminding or state.reminders >= REMINDERS or compacting or keeping_warm
                            or turn_id in self.stopped_early or turn_id in self.finishing):
                        return
                    state.reminders += 1
                    state.reminding = True
                threading.Thread(target=self._remind, args=(runner, turn_id, language), daemon=True,
                                 name=f"remind-{turn_id[:8]}").start()

            def on_permission(ask: PermissionAsk) -> None:
                waiting = len(runner.pending_permissions(turn_id)) - 1
                with i18n.use(language):
                    content = permission_message(ask, str(session["cwd"]), waiting, agent=agent)
                    if card is not None and getattr(self.settings, "console_link", False):
                        item = permission_item(content, ask)
                        self._permission_items.setdefault(turn_id, {})[item] = ask.request_id
                        card.add([item])
                    else:
                        self.transport.send_text(
                            stream_id=int(session["stream_id"]), topic=str(session["current_topic"]), content=content)
                    reporter.activity(tr("**Permission** · 等你回复 `允许` 或 `拒绝`"))

            def on_permission_expired(ask: PermissionAsk) -> None:
                with i18n.use(language):
                    self.transport.send_text(
                        stream_id=int(session["stream_id"]), topic=str(session["current_topic"]),
                        content=tr("⌛ {minutes} 分钟没有回复，这个权限请求（{what}）已按拒绝处理，任务接着往下走。",
                                   minutes=int(PERMISSION_TIMEOUT_SECONDS // 60), what=permission_subject(ask, str(session["cwd"]))),
                    )

            def on_permission_withdrawn(ask: PermissionAsk) -> None:
                with i18n.use(language):
                    self.transport.send_text(
                        stream_id=int(session["stream_id"]), topic=str(session["current_topic"]),
                        content=tr("{agent} 撤回了这个权限请求（{what}），不用再回复了。",
                                   agent=agent, what=permission_subject(ask, str(session["cwd"]))),
                    )

            asking = {} if compacting or keeping_warm else {
                "on_permission": on_permission, "on_permission_expired": on_permission_expired,
                "on_permission_withdrawn": on_permission_withdrawn}
            extra: dict[str, Any] = (
                {"wake_waits": True} if backend in WAKEABLE_BACKENDS and not compacting and not keeping_warm else {}
            )
            if backend in NATIVE_IMAGE_BACKENDS and AttachmentFetcher.pictures(attachments):
                extra["images"] = AttachmentFetcher.pictures(attachments)
            if reviewing and backend == "codex":
                extra["review"] = True
            if commanding and backend == "claude":
                extra["command"] = True
            if session.get("autocompact") and not compacting and not keeping_warm:
                extra["autocompact"] = int(session["autocompact"])
            if keeping_warm and backend == "claude":
                extra["mcp_ready"] = True
            if backend in PERMISSION_MODE_BACKENDS and session.get("permission_mode"):
                extra["permission_mode"] = str(session["permission_mode"])
            if commands:
                extra["extra_env"] = {
                    send_spool.SEND_ENV: str(self.send_root / str(session["id"])),
                    send_spool.PATH_PREPEND: str(self.send_bin),
                    send_spool.ROOTS_ENV: os.pathsep.join(str(root) for root in self._upload_roots()),
                    send_spool.MAX_ENV: str(attachments_module.MAX_UPLOAD_BYTES),
                    send_spool.LANGUAGE_ENV: i18n.current(),
                    **spool_module.wrapper_env(),
                }
                agy_proxy = getattr(self.runners.get("antigravity"), "proxy", None)
                if agy_proxy and "@" not in agy_proxy:
                    extra["extra_env"][AGY_RELAY_ENV] = agy_proxy
            if turn_account is not None:
                extra["account"] = turn_account
            if "extra_env" in extra:
                with self._lock:
                    self._says[str(session["id"])] = on_say
            started = time.monotonic()
            started_wall = time.time()
            reporter.start_clock(started)

            def attempt(resume_id: str | None) -> TurnResult:
                try:
                    return runner.run_turn(
                        turn_id=turn_id,
                        cwd=session["cwd"],
                        prompt=prompt,
                        cli_session_id=resume_id,
                        display_name=session.get("display_name") or session["current_topic"],
                        model=model,
                        effort=session.get("effort_override"),
                        callbacks=TurnCallbacks(
                            on_progress=on_progress,
                            on_update=None if compacting else lambda text: on_progress(text, update=True),
                            on_aside=lambda text: on_progress(text, aside=True),
                            on_activity=reporter.activity,
                            on_step=on_step,
                            on_thinking=None if compacting else reporter.thinking,
                            on_tasks=reporter.tasks,
                            on_status=on_status,
                            on_ask=on_ask,
                            on_native_turn=lambda native: self.state.update_turn(turn_id, native_turn_id=native),
                            **asking,
                        ),
                        **extra,
                    )
                except Exception as exc:
                    log.exception("runner crashed for turn %s", turn_id)
                    return TurnResult(
                        status="failed",
                        final_text=None,
                        error=str(exc) if isinstance(exc, AccountTokenMissing) else f"{type(exc).__name__}: {exc}",
                        cli_session_id=resume_id,
                        actual_model=None,
                        raw_log_path="",
                    )

            try:
                if turn_id in self.stopped_early:
                    self.state.release_attachments(turn_id)
                    result = TurnResult(status="interrupted", final_text=None, error=None,
                                        cli_session_id=cli_session_id, actual_model=None, raw_log_path="")
                else:
                    result = attempt(cli_session_id)
                if not compacting and not commanding and prompt_was_swallowed(result):
                    log.warning("turn %s: the prompt never reached the model; running it again", turn_id)
                    reporter.note(tr("后端没有收到本轮提示（后台任务通知占用了这一轮），正在重跑。"))
                    retry = attempt(result.cli_session_id or cli_session_id)
                    if retry.final_text:
                        retry = replace(retry, final_text=tr(SWALLOWED_NOTICE) + retry.final_text)
                    if result.auto_compactions:
                        retry = replace(retry, auto_compactions=retry.auto_compactions + result.auto_compactions)
                    result = retry
            finally:
                with self._lock:
                    self._says.pop(str(session["id"]), None)
                with say_lock:
                    say_open = False
                self.finishing.add(turn_id)
                elapsed = time.monotonic() - started
                reporter.close(elapsed=elapsed)
                if card is not None:
                    card.close(timeout=120)
            if result.cli_session_id and result.cli_session_id != cli_session_id:
                self.state.update_session(session["id"], cli_session_id=result.cli_session_id)
            restored_to: str | None = None
            if restore_model:
                try:
                    runner.set_thread_model(
                        str(result.cli_session_id or cli_session_id), str(session["cwd"]), restore_model
                    )
                    restored_to, restore_model = restore_model, None
                except Exception:
                    log.exception("could not write the thread model back for turn %s", turn_id)
            self._record(
                turn_id, session["id"], result, elapsed=elapsed,
                compacting=compacting, keeping_warm=keeping_warm, restore_model=restore_model,
                restored_to=restored_to, status=seen.get("status"), idle=idle,
                cost_baseline=baseline, started_wall=started_wall,
                left_session=str(cli_session_id) if result.session_reset and cli_session_id else None,
            )
        except Exception:
            log.exception("turn %s could not be finalized", turn_id)
            try:
                if (self.state.get_turn(turn_id) or {}).get("status") == "running":
                    self.state.finish_turn(turn_id, "failed",
                                           error=(result.error if result is not None and result.error
                                                  else tr(UNFINISHED)),
                                           final_text=result.final_text if result is not None else None)
                self._answer_unsent(turn_id)
            except Exception:
                log.exception("turn %s: could not even mark it failed", turn_id)
        finally:
            self._release_record(turn_id)
            with self._lock:
                self._workers.pop(turn_id, None)
                self._read_unanswered.pop(turn_id, None)
            self._midturn_posted.pop(turn_id, None)
            self._asked.pop(turn_id, None)
            self.boards_told.discard(turn_id)
            self._cards.pop(turn_id, None)
            self._permission_items.pop(turn_id, None)
            self.stopped_early.discard(turn_id)
            self.finishing.discard(turn_id)
            self.wake()

    def fetch_attachments(self, rows: list[dict[str, Any]], backend: str | None) -> tuple[list[dict[str, Any]], str]:
        if self.attachments is None:
            return rows, ""
        rows = self.attachments.fetch(rows)
        return rows, AttachmentFetcher.prompt_block(rows, i18n.current(), backend)

    def _take_record(self, turn_id: str, session: dict[str, Any], cli_session_id: str) -> tuple[int | None, bool]:
        free, descriptor = record_lock(self.runner_for(session).transcript_path(cli_session_id))
        if descriptor is not None:
            self._record_locks[turn_id] = descriptor
        if not free:
            return None, True
        busy, other_bot = self._other_turn_in_progress(session, cli_session_id) or (None, False)
        return (None, False) if other_bot and descriptor is not None else (busy, other_bot)

    def _release_record(self, turn_id: str) -> None:
        descriptor = self._record_locks.pop(turn_id, None)
        if descriptor is not None:
            os.close(descriptor)

    def _ide_turn_in_progress(
        self, session: dict[str, Any], cli_session_id: str, recent_seconds: float = 60.0
    ) -> int | None:
        other = self._other_turn_in_progress(session, cli_session_id, recent_seconds)
        return other[0] if other is not None else None

    def _other_turn_in_progress(
        self, session: dict[str, Any], cli_session_id: str, recent_seconds: float = 60.0
    ) -> tuple[int, bool] | None:
        backend = str(session.get("backend") or "claude")
        runner = self.runners.get(backend)
        path = runner.transcript_path(cli_session_id) if runner is not None else None
        if path is None:
            return None
        try:
            snapshot = snapshot_of(path, backend)
        except OSError:
            return None
        except Exception:
            log.warning("could not read %s to see whether another client's turn is open", path, exc_info=True)
            return None
        running = snapshot.running
        if running is None:
            return None
        if backend == "codex":
            own = codex_turn_is_own(running, self.state.list_turns(session["id"]))
        elif backend == "antigravity":
            prompts: list[str] = []
            for row in self.state.list_turns(session["id"]):
                prompts.append(str(row.get("prompt") or ""))
                prompts.extend(str(item.get("text") or "") for item in self.state.turn_inputs_for(str(row["id"])))
            own = agy_turn_is_own(running, prompts)
        else:
            own = running.entrypoint in own_entrypoints(getattr(runner, "entrypoint", ENTRYPOINT))
        if own:
            return None
        age = time.time() - snapshot.mtime
        return (int(age), running.bot) if age < recent_seconds else None

    def permission_item_request(self, turn_id: str, number: int) -> str | None:
        card = self._cards.get(turn_id)
        items = list(card.items) if card is not None else []
        if not 1 <= number <= len(items):
            return None
        return self._permission_items.get(turn_id, {}).get(items[number - 1])

    def note_read(self, turn_id: str, typed: str) -> None:
        with self._lock:
            if turn_id in self._workers:
                state = self._read_unanswered.setdefault(turn_id, _Unanswered())
                state.typed.append(typed)
                state.fresh = True
                state.reminders = 0

    def _answered(self, turn_id: str, marked: bool) -> list[str]:
        state = self._read_unanswered.get(turn_id)
        if state is None or not state.typed or not (marked or state.fresh):
            return []
        read, state.typed, state.fresh, state.reminders = state.typed, [], False, 0
        state.answered, state.posted = read, []
        return read

    def _reminder_read(self, turn_id: str) -> None:
        with self._lock:
            state = self._read_unanswered.get(turn_id)
            if state is not None:
                state.reminding = False

    def _remind(self, runner: Any, turn_id: str, language: str | None) -> None:
        taken = False
        try:
            note = unanswered_note(language or "zh", send=self.send_root is not None and self.send_bin is not None)
            taken = bool(runner.send_input(turn_id, note, on_read=lambda: self._reminder_read(turn_id), nudge=True))
            if not taken:
                log.info("turn %s: the reminder to answer was not taken (the turn is ending)", turn_id)
        except Exception:
            log.exception("turn %s: could not remind the model to answer", turn_id)
        if not taken:
            self._reminder_read(turn_id)

    def _progress_links(self, text: str, cwd: str, since: float) -> str:
        if "](" not in text:
            return text
        text, paths, _ = link_uploads(
            text, written=claimed_files(text, cwd, since), cwd=cwd, roots=(*self.settings.workspace_roots, self.settings.attachments_dir),
        )
        return self.outbound.fill_uploads(text, paths) if paths else text

    @staticmethod
    def _meta_line(
        status: TurnStatus_, *, effort: str | None = None, pinned: bool = False, account: str | None = None,
        warm: str | None = None, session: dict[str, Any] | None = None,
    ) -> str:
        model = status.actual_model or status.requested_model
        if status.requested_model and status.actual_model and status.requested_model != status.actual_model:
            model = tr('{actual_model}（请求 {requested_model}）', actual_model=status.actual_model, requested_model=status.requested_model)
        context = None
        if status.context_used_tokens is not None:
            limit = getattr(status, "context_limit_tokens", None)
            context = (session_view(session or {}, status.context_used_tokens, status.context_window_tokens, limit)
                       if limit is not None else
                       session_view(session or {}, status.context_used_tokens, status.context_window_tokens))
        return " · ".join(_footer_parts(
            model=model, pinned=pinned, effort=effort, status=status,
            subagents=getattr(status, "subagents", None), fallback=getattr(status, "fallback", None),
            context=context, warm=warm, account=account, shell_agents=getattr(status, "shell_agents", None),
        ))

    def _answer_unsent(self, turn_id: str) -> None:
        turn = self.state.get_turn(turn_id)
        if turn is None or turn.get("kind") == "tick" or self.outbox.exists(f"final:{turn_id}"):
            return
        session = self.state.get_session(str(turn["session_id"]))
        if session is None:
            return
        content = tr("⚠️ Bot 内部出错，这一轮没有正常收尾（详见日志）。")
        stored = str(turn.get("final_text") or turn.get("error") or "").strip()
        if stored and stored != tr(UNFINISHED):
            content += tr("\n\n这一轮留下的回复：\n\n{stored}", stored=stored)
        self.outbox.enqueue(
            idempotency_key=f"final:{turn_id}", operation="send_message",
            payload={"stream_id": int(session["stream_id"]), "topic": str(session["current_topic"]),
                     "content": content, "language": i18n.current()},
        )

    def _record(self, turn_id: str, session_id: str, result: TurnResult, **options: Any) -> None:
        self._release_record(turn_id)
        with self.hold(session_id):
            self._record_held(turn_id, session_id, result, **options)
        try:
            session = self.state.get_session(session_id)
            if session is not None and self.workers.account_rule(session) == workers_module.WORKER:
                turn = self.state.get_turn(turn_id)
                if turn is not None:
                    with i18n.use(self.state.session_language(session)):
                        self.workers.turn_ended(session, turn, result)
        except workers_module.RegisterUnreadable:
            pass
        except Exception:
            log.exception("agent-work: turn %s of a worker was not noted", turn_id)

    def _record_held(
        self,
        turn_id: str,
        session_id: str,
        result: TurnResult,
        *,
        elapsed: float | None = None,
        compacting: bool = False,
        keeping_warm: bool = False,
        restore_model: str | None = None,
        restored_to: str | None = None,
        status: Any = None,
        idle: float | None = None,
        cost_baseline: float | None = None,
        started_wall: float | None = None,
        left_session: str | None = None,
    ) -> None:
        self.deliver_sends()
        for hook in self.turn_ending:
            try:
                hook(turn_id)
            except Exception:
                log.exception("turn %s: a turn-ending hook failed", turn_id)
        turn = self.state.get_turn(turn_id)
        if turn is not None:
            message_id = int(turn["source_message_id"])
            self.transport.react(message_id, REACTION_RUNNING, remove=True)
            self.transport.react(message_id, REACTION_OUTCOME.get(result.status, "cross_mark"))
        is_tick = keeping_warm or bool(turn is not None and turn.get("kind") == "tick")
        alone = bool(turn is not None and turn.get("kind") == "command" and result.num_turns == 0)
        if alone and result.actual_model:
            result = replace(result, actual_model=None)
        session = self.state.get_session(session_id)
        if self.settings.native_slash and session is not None:
            commands = carried_out("codex") if session["backend"] == "codex" else result.commands
            if commands is not None:
                try:
                    self.state.record_native_commands(session_id, str(session["backend"]), commands)
                except Exception:
                    log.exception("turn %s: could not keep the CLI's command list", turn_id)
        claude_runner = self.runners.get("claude")
        if (
            session is not None and session["backend"] == "claude" and session.get("cli_session_id")
            and claude_runner is not None
        ):
            expose_transcript_to_root(
                claude_runner.projects_dir, str(session["cwd"]), self.settings.workspace_roots,
                str(session["cli_session_id"]),
            )
        fields: dict[str, Any] = {}
        if started_wall and result.status == "done" and not keeping_warm and not compacting and session is not None:
            extra = [
                p for p in claimed_files(result.final_text or "", str(session["cwd"]), started_wall)
                if p not in result.written_files
            ]
            if extra:
                result = replace(result, written_files=tuple(result.written_files) + tuple(extra))
        if result.cost_local:
            if result.cost_usd is not None:
                fields["cost_usd"] = result.cost_usd
            if result.cost_total_usd is not None:
                fields["cost_total_usd"] = result.cost_total_usd
        elif result.cost_usd is not None:
            reported = result.cost_usd
            previous = cost_baseline
            if previous is None:
                previous = self.state.last_cost_total(session_id, before_turn=turn_id)
            spent = reported - previous if previous is not None and reported >= previous else reported
            fields["cost_usd"] = spent
            keep = alone and not result.session_reset and previous is not None and reported < previous
            fields["cost_total_usd"] = previous if keep else reported
            result = replace(result, cost_usd=spent)
        if result.raw_log_path:
            fields["raw_log_path"] = result.raw_log_path
        if result.actual_model:
            fields["actual_model"] = result.actual_model
        if result.native_turn_id:
            fields["native_turn_id"] = result.native_turn_id
        if result.cache_write_tokens is not None:
            fields["cache_write_tokens"] = result.cache_write_tokens
        if result.cache_read_tokens is not None:
            fields["cache_read_tokens"] = result.cache_read_tokens
        if result.cache_input_tokens is not None:
            fields["cache_input_tokens"] = result.cache_input_tokens
        if result.account and result.account != "codex":
            fields["account"] = result.account
        if result.effort:
            fields["effort"] = result.effort
        if (
            result.actual_model and turn is not None and session is not None
            and session["backend"] == "claude" and claude_runner is not None
        ):
            runtime = _runtime(turn.get("runtime"))
            init = init_event(result.raw_log_path)
            if init is not None and isinstance(init.get("per_turn_effort_active"), bool):
                runtime["per_turn_effort"] = init["per_turn_effort_active"]
            tip = conversation_tip(claude_runner.transcript_path(str(session.get("cli_session_id") or "")))
            if tip:
                runtime["tip"] = tip
            fields["runtime"] = json.dumps(runtime)
        if fields:
            self.state.update_turn(turn_id, **fields)
        session_fields: dict[str, Any] = {}
        once = bool(turn and turn.get("model_override"))
        if result.actual_model and not once:
            session_fields["last_model"] = result.actual_model
        if restore_model:
            session_fields["model_override"] = restore_model
        if result.effort:
            session_fields["last_effort"] = result.effort
        if result.context_used_tokens is not None and not compacting:
            session_fields.update(
                context_used=result.context_used_tokens,
                context_window=result.context_window_tokens,
                context_at=utc_now(),
            )
            if session is not None and session["backend"] == "antigravity":
                session_fields["context_limit"] = result.context_limit_tokens
        if session_fields:
            self.state.update_session(session_id, **session_fields)
        if result.rate_limits:
            self.state.record_usage(
                model=result.actual_model, windows=result.rate_limits, account=result.account or LOGIN
            )
        session = self.state.get_session(session_id)
        assert session is not None
        headline: str | None = None
        note = ""
        pause: str | None = None
        if keeping_warm:
            retry_at = self._overload_retry(session, turn_id, result)
            if retry_at is None:
                pause = self._keepalive_verdict(session, result, turn_id=turn_id)
            else:
                said = tr('服务过载（529），约 {seconds} 秒后再试一次；这次再不成才暂停',
                          seconds=round(keepalive.RETRY_DELAY))
                result = replace(result, error=said + ("\n" + result.error if result.error else ""))
                log.info("keepalive %s: tick overloaded; one retry at %.0f", session_id, retry_at)
        elif once:
            headline = self._one_off_model_note(session, turn, restore_model, restored_to)
        warm = bool(session.get("keepalive_on"))
        if (
            warm and session.get("keepalive_paused") and not keeping_warm and not compacting
            and result.status == "done"
            and keepalive.resumable(
                read=result.cache_read_tokens, written=result.cache_write_tokens, ttl=result.cache_ttl
            )
        ):
            self.state.update_session(session_id, keepalive_paused=None, keepalive_misses=0)
            session["keepalive_paused"] = None
            note = tr("\n\n🌡️ 保温已恢复：这一轮重建了缓存。")
        linked: list[str] = []
        used = 0
        with self._lock:
            read_any = turn_id in self._read_unanswered
        if read_any and result.final_text:
            result = replace(result, final_text=unmarked_answer(result.final_text))
        typed_answer = result.final_text
        posted = self._midturn_posted.get(turn_id)
        if posted and result.final_text and not is_tick and not compacting:
            result = replace(result, final_text=without_repeats(result.final_text, posted))
        if result.final_text and result.status == "done" and not is_tick and not compacting:
            text, linked, used = link_uploads(
                result.final_text, written=result.written_files, cwd=str(session["cwd"]),
                roots=(*self.settings.workspace_roots, self.settings.attachments_dir),
            )
            result = replace(result, final_text=text)
        sent = (send_spool.sent_since(self.send_root / session_id, started_wall)
                if self.send_root is not None and started_wall is not None else set())
        batches, skipped = plan_uploads(
            [path for path in result.written_files
             if os.path.realpath(path) not in linked and send_spool.fingerprint(path) not in sent], used=used,
            roots=self._upload_roots(),
        )
        if skipped:
            cwd = str(session["cwd"])
            listed = tr("、").join(tr('`{display_path}`（{why}）', display_path=display_path(path, cwd), why=why) for path, why in skipped)
            reasons, outside = {why for _path, why in skipped}, tr("不在工作区内")
            limit = attachments_module.MAX_UPLOAD_BYTES
            fetchable = any(why not in (outside, tr("空文件")) and 0 < _size_or_none(path, limit + 1) <= limit
                            for path, why in skipped)
            note = (tr('\n\n未贴出的图片：{listed}。不会自动补发。', listed=listed)
                    + (tr('单个 {mb} MB 以内的可用 `/send <路径>` 取。', mb=limit // (1024 * 1024))
                       if fetchable else "")
                    + (tr("工作区外的要先复制到工作区，才能用 `/send` 取。") if outside in reasons else "")
                    + note)
        header = ""
        if not is_tick and not compacting and not once:
            header = result_header(str((turn or {}).get("prompt") or ""))
        card = self._cards.get(turn_id) if not is_tick and not compacting else None
        recap = card.recap(typed_answer, over=self._permission_items.get(turn_id, {})) if card is not None else ""
        if recap and result.status == "done":
            note, recap = note + recap, ""
        self.state.finish_turn(turn_id, result.status, final_text=typed_answer, error=result.error)
        if is_tick:
            self.redraw_card(session_id, key=f"final:{turn_id}")
        else:
            content = self._final_content(
                result, elapsed, cwd=str(session["cwd"]), compacting=compacting, headline=headline,
                note=note, header=header, status=status, idle=idle, warm=_warm_label(session), ref=turn_id[:8],
                session=session, alone=alone, left_session=left_session,
            ) + recap
            payload = {
                "stream_id": int(session["stream_id"]),
                "topic": str(session["current_topic"]),
                "content": content,
            }
            payload["language"] = i18n.current()
            if linked:
                payload["uploads"] = linked
            if getattr(self.settings, "console_link", False) and not compacting:
                files = turn_files(result, str(session["cwd"]), self._upload_roots())
                if files:
                    payload["files"] = files
            self.outbox.enqueue(idempotency_key=f"final:{turn_id}", operation="send_message", payload=payload)
        if pause:
            self.keepalive_pause(session, pause, after=turn_id)
        for index, batch in enumerate(batches):
            self.outbox.enqueue(
                idempotency_key=f"upload:{turn_id}:batch{index}",
                operation="upload_file",
                payload={
                    "stream_id": int(session["stream_id"]),
                    "topic": str(session["current_topic"]),
                    "paths": batch,
                    "captions": [f"`{display_path(path, str(session['cwd']))}`" for path in batch],
                    "language": i18n.current(),
                    "within": [str(root) for root in self._upload_roots()],
                },
            )

    @staticmethod
    def _one_off_model_note(
        session: dict[str, Any], turn: dict[str, Any] | None, restore_model: str | None = None,
        restored_to: str | None = None,
    ) -> str:
        used = (turn or {}).get("model_override")
        if restored_to:
            return (tr('\n本轮单独用了 `{used}`，线程模型已写回 `{restored_to}`，会话设置未变。', used=used, restored_to=restored_to))
        if restore_model:
            return (tr('\n本轮单独用了 `{used}`。Codex 的线程会记住跑过的模型，**写回 `{restore_model}` 失败**，所以已把它固定为本会话的模型，**下一条任务会把线程写回去**；在那之前用 VS Code 打开会看到前者。不想固定就 `/model auto`。', used=used, restore_model=restore_model))
        resumes = session.get("model_override") or session.get("last_model") or tr("会话默认模型")
        return tr('\n本轮单独用了 `{used}`，会话仍然是 `{resumes}`。', used=used, resumes=resumes)

    def _keepalive_verdict(self, session: dict[str, Any], result: TurnResult, *, turn_id: str | None = None) -> str | None:
        if result.status != "done":
            why = (result.error or "").strip().split("\n", 1)[0]
            if why.startswith(tr(MCP_CHECK)):
                reason = why[:300]
            else:
                reason = tr('保温请求未完成（{status}）', status=result.status)
            retried = self._pending_retry(self.state.keepalive_view(str(session["id"])) or {}, settled=True)
            if retried is not None and retried[1] and retried[1][0].get("id") == turn_id:
                reason += tr('；529 过载后已重试过一次')
            return reason
        if result.num_turns and result.num_turns > 1:
            return tr('保温回复不是最小应答（跑了 {num_turns} 轮，多半调用了工具）', num_turns=result.num_turns)
        expected = self.model_for(session, resume=True)
        if expected and result.actual_model and not _same_model_on(
            str(session.get("backend") or "claude"), str(expected), result.actual_model
        ):
            return tr('保温实际跑在 `{actual_model}`，不是会话的 `{expected}`', actual_model=result.actual_model, expected=expected)
        verdict = keepalive.miss(
            read=result.cache_read_tokens, written=result.cache_write_tokens,
            ttl=result.cache_ttl, total=result.cache_input_tokens,
        )
        session_id = str(session["id"])
        if verdict is None:
            if session.get("keepalive_misses"):
                self.state.update_session(session_id, keepalive_misses=0)
            return None
        reason, hard = verdict
        misses = int(session.get("keepalive_misses") or 0) + 1
        if hard:
            return reason
        if misses >= keepalive.MAX_MISSES:
            return tr('{reason}；连续 {misses} 次', reason=reason, misses=misses)
        self.state.update_session(session_id, keepalive_misses=misses)
        return None

    @staticmethod
    def _final_content(
        result: TurnResult, elapsed: float | None = None, cwd: str = "", compacting: bool = False,
        headline: str | None = None, note: str = "", header: str = "",
        status: Any = None, idle: float | None = None, warm: str | None = None, ref: str = "",
        session: dict[str, Any] | None = None, alone: bool = False, left_session: str | None = None,
    ) -> str:
        unreadable = "\n\n" + tr(UNREADABLE_HISTORY) if result.unreadable_history else ""
        if result.status == "done":
            footer_parts = _footer_parts(
                model=result.actual_model, effort=result.effort, status=status,
                subagents=result.subagents, fallback=result.fallback, idle=idle, elapsed=elapsed,
                context=None if compacting or result.context_used_tokens is None else session_view(
                    session or {}, result.context_used_tokens, result.context_window_tokens,
                    result.context_limit_tokens),
                cost=result.cost_usd, cache_read=result.cache_read_tokens, warm=warm or None,
                account=result.account, unpriced=result.cost_unpriced,
                compactions=0 if compacting else result.auto_compactions,
            )
            if ref:
                footer_parts.append(tr('回合 {ref}', ref=ref))
            footer = f"{FOOTER_RULE}*{' · '.join(footer_parts)}*" if footer_parts else ""
            if compacting:
                text = result.compaction_note or tr("✅ 会话上下文已压缩；下一条任务从摘要继续。")
                if headline:
                    text += headline
                return text + footer
            files = ""
            if result.written_files:
                shown = [shown_name(path, cwd) for path in result.written_files]
                files = tr("\n\n本轮新建文件：") + tr("、").join(f"`{name}`" for name in shown)
            if result.final_text:
                return header + result.final_text + unreadable + files + note + footer
            if result.session_reset:
                backend = str((session or {}).get("backend") or "claude")
                return header + (tr(
                    "🆕 这条命令让 CLI 开了一个新会话：上下文从头开始。之前的对话记录还在，要接回去在另一个话题发 "
                    "`/attach {backend} {old}`。", backend=backend, old=left_session,
                ) if left_session else tr(
                    "🆕 这条命令让 CLI 开了一个新会话：上下文从头开始。之前的对话记录还在，`/sessions {backend}` 里能找到。",
                    backend=backend,
                )) + files + note + footer
            if not compacting and not alone and result.num_turns == 0:
                return header + tr("⚠️ 后端两次都没有收到这条提示（后台任务通知占用了回合），请重发。") + note + footer
            return header + tr("（本轮没有文字输出。）") + files + note + footer
        if result.status == "interrupted":
            text = tr("⏹️ 任务已中断，会话上下文保留。")
            return f"{text}\n\n{result.final_text}" if result.final_text else text
        error = (result.error or tr("未知错误")).strip()
        reason, _, detail = error.partition("\n\n")
        if not detail and "\n" in reason or len(reason) > 600:
            reason, detail = "", error
        if len(detail) > 2000:
            detail = detail[:2000] + "…"
        where = " · ".join(
            part
            for part in (
                tr('模型 {actual_model}', actual_model=result.actual_model) if result.actual_model else "",
                tr('账号 {account}', account=result.account) if result.account and result.account not in PRODUCT_ACCOUNTS else "",
                tr('回合 {ref}', ref=ref) if ref else "",
            )
            if part
        )
        text = tr("❌ 任务失败：{reason}", reason=reason)
        if detail:
            text += f"\n```\n{detail}\n```"
        text += unreadable
        return text + (f"{FOOTER_RULE}*{where}*" if where else "")


def _footer_parts(
    *, model: str | None = None, pinned: bool = False, effort: str | None = None, status: Any = None,
    subagents: Any = None, fallback: str | None = None, idle: float | None = None,
    elapsed: float | None = None, context: ContextView | None = None,
    cost: float | None = None, cache_read: int | None = None, warm: str | None = None,
    account: str | None = None, unpriced: tuple[str, ...] = (), compactions: int = 0,
    shell_agents: Any = None,
) -> list[str]:
    parts: list[str] = []
    if model:
        parts.append(tr('模型 {model}', model=model) + (tr("（固定）") if pinned else ""))
    if effort:
        parts.append(f"Effort {effort}")
    mode = getattr(status, "permission_mode", None)
    if mode:
        requested = getattr(status, "requested_permission_mode", None)
        if requested and not same_permission_mode(requested, mode):
            parts.append(tr('权限 {permission_mode}（请求 {requested} 未生效）', permission_mode=mode, requested=requested))
        else:
            parts.append(tr('权限 {permission_mode}', permission_mode=requested or mode))
    if status is not None:
        parts.append(tr("思考 开") if getattr(status, "thinking", False) else tr("思考 关"))
    if subagents:
        parts.append(subagents.text())
    if shell_agents:
        parts.append(shell_agents.text())
    if fallback:
        parts.append(f"⚠️ {fallback}")
    if idle is not None and idle >= 60:
        parts.append(tr('闲置 {elapsed_text}', elapsed_text=_elapsed_text(idle)))
    if elapsed is not None:
        parts.append(tr('用时 {elapsed_text}', elapsed_text=_elapsed_text(elapsed)))
    if context is not None:
        parts.append(tr("上下文 ") + context_card_text(context))
    if compactions:
        parts.append(tr('本轮自动压缩 {count} 次', count=compactions))
    if cost is not None:
        parts.append(tr('本轮估算 {money}', money=_money(cost))
                     + (tr('（未含 {models} 的部分）', models=tr("、").join(unpriced)) if unpriced else ""))
    elif cache_read is not None:
        parts.append(tr('缓存命中 {tokens}', tokens=_tokens(cache_read)))
    if warm:
        parts.append(tr('保温 {warm}', warm=warm))
    if account and account not in PRODUCT_ACCOUNTS:
        parts.append(tr('账号 {account}', account=account))
    low = diskspace.warning()
    if low:
        parts.append(f"⚠️ {low}")
    return parts


_tokens = short_tokens


USAGE_WINDOW_NAMES = {
    "five_hour": N_("Claude 5 小时窗口"), "seven_day": N_("Claude 7 天窗口（全部模型）"),
    "seven_day_overage_included": N_("Claude 7 天窗口（{family} 专属）"),
    "codex_5h": N_("Codex 5 小时窗口"), "codex_7d": N_("Codex 周窗口"),
    "extra_usage": N_("额外用量（按月付费）"),
}
USAGE_WINDOW_NAMES.update(ANTIGRAVITY_WINDOW_LABELS)
USAGE_FRESH_SECONDS = 10 * 60
USAGE_JUST_NOW_SECONDS = 90
LIVE_USAGE_PREFIXES = ("codex", ANTIGRAVITY_WINDOW_PREFIX)


DIRECTORY_LOCK_SECONDS = 90.0
DIRECTORY_LOCK_POLL_SECONDS = 0.2


@contextmanager
def directory_lock(path: Path) -> Iterator[bool]:
    try:
        import fcntl
        descriptor = os.open(path, os.O_RDONLY)
    except (ImportError, OSError):
        yield True
        return
    try:
        held, deadline = True, time.monotonic() + DIRECTORY_LOCK_SECONDS
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    held = False
                    break
                time.sleep(DIRECTORY_LOCK_POLL_SECONDS)
            except OSError:
                break
            else:
                break
        yield held
    finally:
        os.close(descriptor)


def record_lock(path: Path | None) -> tuple[bool, int | None]:
    if path is None:
        return True, None
    try:
        import fcntl
        descriptor = os.open(path, os.O_RDONLY)
    except (ImportError, OSError):
        return True, None
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(descriptor)
        return not isinstance(exc, BlockingIOError), None
    return True, descriptor


def usage_is_fresh(rows: list[dict[str, Any]], *, active: str, now: float) -> bool:
    mine = [
        row
        for row in rows
        if not str(row["name"]).startswith(LIVE_USAGE_PREFIXES)
        and str(row.get("account") or LOGIN) == active
    ]
    newest = max((epoch_of(row.get("observed_at")) or 0.0 for row in mine), default=0.0)
    return now - newest < USAGE_FRESH_SECONDS


SWALLOWED_NOTICE = N_("*（后端没有收到上一次提示，已自动重跑。）*\n\n")


def prompt_was_swallowed(result: TurnResult) -> bool:
    return (
        result.status == "done"
        and result.num_turns == 0
        and not (result.final_text or "").strip()
    )


def _model_family(model: Any) -> str:
    if not model:
        return tr("该模型")
    parts = [p for p in str(model).lower().split("-") if p and not p.isdigit()]
    if parts and parts[0] == "claude":
        parts = parts[1:]
    return parts[0].capitalize() if parts else str(model)


_COUNTDOWN = {
    "reset": (N_("重置时间未知"), N_("已重置"), N_("{days} 天 {hours} 小时后重置"),
              N_("{hours} 小时 {minutes} 分后重置"), N_("{minutes} 分钟后重置")),
    "expire": (N_("过期时间未知"), N_("已过期"), N_("{days} 天 {hours} 小时后过期"),
               N_("{hours} 小时 {minutes} 分后过期"), N_("{minutes} 分钟后过期")),
}


def _countdown(when: Any, now: float, kind: str = "reset") -> str:
    unknown, done, in_days, in_hours, in_minutes = _COUNTDOWN[kind]
    if not isinstance(when, int):
        return tr(unknown)
    left = int(when - now)
    if left <= 0:
        return tr(done)
    days, rest = divmod(left, 86400)
    hours, minutes = divmod(rest // 60, 60)
    if days:
        return tr(in_days, days=days, hours=hours)
    if hours:
        return tr(in_hours, hours=hours, minutes=minutes)
    return tr(in_minutes, minutes=max(minutes, 1))


def _codex_status_lines(status: dict[str, Any] | None, now: float) -> list[str]:
    if not status:
        return []
    facts = [tr('套餐 {plan}', plan=status['plan'])] if status.get("plan") else []
    reached = status.get("reached")
    facts.append(tr("已触顶") if reached else tr("未触顶"))
    if reached and reached != "rate_limit_reached":
        facts[-1] = tr('已触顶（{reached}）', reached=reached)
    if status.get("ordinary_usage_allowed") is False and not reached:
        facts[-1] = tr("已触顶（普通用量已暂停，窗口满而 reachedType 为空）")
    if status.get("monthly_limit"):
        used = status.get("monthly_used") or 0.0
        left = status.get("monthly_remaining_percent")
        facts.append(
            tr('月度额度 {used:,.0f} / {monthly_limit:,.0f}', used=used, monthly_limit=status['monthly_limit'])
            + (tr('（剩 {left:.0f}%）', left=left) if isinstance(left, (int, float)) else "")
        )
    if status.get("spend_control_reached"):
        facts.append(tr("已达支出上限"))
    if status.get("credits_unlimited"):
        facts.append(tr("额外 credits 不限"))
    elif isinstance(status.get("credits_balance"), (int, float)):
        facts.append(tr('额外 credits {credits_balance}', credits_balance=status['credits_balance']))
    else:
        facts.append(tr("无额外 credits"))
    lines = ["- " + " · ".join(facts)] if facts else []
    count = status.get("reset_credits")
    if not isinstance(count, int):
        return lines
    if count <= 0:
        return lines + [tr("- 限额重置券：无")]
    what = tr("（每张可同时重置 5 小时和周窗口）") if status.get("reset_credits_are_full") else ""
    expiries = status.get("reset_credit_expiries") or []
    soonest = tr('，最近一张 {countdown}', countdown=_countdown(expiries[0], now, "expire")) if expiries else ""
    partial = "" if len(expiries) >= count else tr('（服务端只给了 {p1} 张的明细）', p1=len(expiries)) if expiries else ""
    return lines + [tr('- 限额重置券：{count} 张{what}{soonest}{partial}', count=count, what=what, soonest=soonest, partial=partial)]


def _antigravity_status_lines(status: dict[str, Any] | None) -> list[str]:
    if not status:
        return []
    lines = [
        tr('- {group}：{description}', group=group["name"], description=group["description"])
        for group in status.get("groups") or ()
        if isinstance(group, dict) and group.get("name") and group.get("description")
    ]
    credits = status.get("credits")
    if isinstance(credits, (int, float)) and not isinstance(credits, bool):
        lines.append(tr('- 剩余 credits {credits:g}', credits=credits))
    return lines


def _ago(iso: str | None, now: float) -> str:
    seen = epoch_of(iso)
    if seen is None:
        return tr("时间未知")
    gap = int(now - seen)
    if gap < USAGE_JUST_NOW_SECONDS:
        return tr("刚刚")
    if gap < 3600:
        return tr('{p1} 分钟前', p1=gap // 60)
    if gap < 48 * 3600:
        return tr('{p1} 小时前', p1=gap // 3600)
    return tr('{p1} 天前', p1=gap // 86400)


def format_usage(
    rows: list[dict[str, Any]],
    *,
    source: str,
    active: str = LOGIN,
    known: Sequence[str] = (),
    codex_status: dict[str, Any] | None = None,
    antigravity_status: dict[str, Any] | None = None,
    now: float | None = None,
    login_expiries: dict[str, float] | None = None,
    claude: bool = True,
    aged: bool = False,
    notice: str = "",
    others: Sequence[str] = ("codex", "antigravity"),
) -> str:
    moment = time.time() if now is None else now

    named = (antigravity_status or {}).get("labels") if isinstance(antigravity_status, dict) else None

    def bullet(row: dict[str, Any]) -> str:
        line = figure(row)
        seen = epoch_of(row.get("observed_at"))
        if not aged or (seen is not None and moment - seen < USAGE_JUST_NOW_SECONDS):
            return line
        return line + tr('（{ago}的读数，不是现在的）', ago=_ago(row.get("observed_at"), moment))

    def figure(row: dict[str, Any]) -> str:
        if str(row["name"]) in USAGE_WINDOW_NAMES:
            label = tr(USAGE_WINDOW_NAMES[str(row["name"])])
        elif isinstance(named, dict) and isinstance(named.get(str(row["name"])), dict):
            own = named[str(row["name"])]
            label = (tr('Antigravity {label}（{group}）', label=own.get("label"), group=own.get("group"))
                     if own.get("group") else tr('Antigravity {label}', label=own.get("label")))
        else:
            label = str(row["name"]).replace("_", " ")
        if str(row["name"]) == "extra_usage":
            used = float(row["utilization"])
            spent = row.get("model") or f"{used * 100:.0f}%"
            return tr('- {label}：{spent}', label=label, spent=spent) + (tr("（已用尽，任务会直接失败）") if used >= 1 else "")
        name = label.format(family=_model_family(row.get("model")))
        resets = row.get("resets_at")
        if isinstance(resets, int) and resets <= moment:
            return tr('- {name}：窗口已重置，等下次任务刷新', name=name)
        used = float(row["utilization"])
        if not used and resets is None:
            return tr('- {name}：未开始计时', name=name)
        return tr('- {name}：已用 {p2:.0f}%，{countdown}', name=name, p2=used * 100, countdown=_countdown(resets, moment))

    codex_rows = [r for r in rows if str(r["name"]).startswith("codex")]
    antigravity_rows = [r for r in rows if str(r["name"]).startswith(ANTIGRAVITY_WINDOW_PREFIX)]
    by_account: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if not str(row["name"]).startswith(LIVE_USAGE_PREFIXES):
            by_account.setdefault(str(row.get("account") or LOGIN), []).append(row)
    labels = (set(by_account) | {str(label) for label in known} | {active}) if claude else set()
    if labels - {LOGIN} and active != LOGIN:
        labels.discard(LOGIN)
    accounts = sorted(labels, key=lambda a: (a != active, a))
    headed = accounts not in ([], [LOGIN]) or active != LOGIN or not claude
    blocks: list[str] = []
    for account in accounts:
        mine = sorted(by_account.get(account, ()), key=lambda r: str(r["name"]))
        body = [bullet(r) for r in mine] or [tr("- 暂无数据（这个账号还没跑过任务）")]
        expires = (login_expiries or {}).get(account)
        when = _login_when(expires) if expires is not None else None
        if when is not None:
            body.append(tr('- 登录到期：{when}', when=when) if expires > moment else
                        tr('- 登录已于 {when} 到期，要重新 `claude auth login`', when=when))
        if not headed:
            blocks.append("\n".join(body))
            continue
        seen = max((str(r.get("observed_at") or "") for r in mine), default="")
        head = tr('**Claude 账号 `{account}`**', account=account) + (tr("（当前）") if account == active else "")
        blocks.append("\n".join([head + (tr(' · 观测于 {ago}', ago=_ago(seen, moment)) if seen else "")] + body))
    if codex_rows:
        body = [bullet(r) for r in sorted(codex_rows, key=lambda r: str(r["name"]))]
        body.extend(_codex_status_lines(codex_status, moment))
        seen = max((str(r.get("observed_at") or "") for r in codex_rows), default="")
        head = tr('**Codex** · 观测于 {ago}', ago=_ago(seen, moment)) if seen else "**Codex**"
        blocks.append("\n".join(([head] if headed else []) + body))
    if antigravity_rows:
        body = [bullet(r) for r in sorted(antigravity_rows, key=lambda r: str(r["name"]))]
        body.extend(_antigravity_status_lines(antigravity_status))
        seen = max((str(r.get("observed_at") or "") for r in antigravity_rows), default="")
        head = tr('**Antigravity** · 观测于 {ago}', ago=_ago(seen, moment)) if seen else "**Antigravity**"
        blocks.append("\n".join([head] + body))
    first = [tr('订阅额度（{source}）：', source=source)] + ([notice] if notice else [])
    notes = []
    if claude:
        notes.append(tr("Claude 的数字来自该账号最近一次任务返回的 rate_limit 事件，当前账号在探测时会刷新，"
                        "其他账号要等它当过当前账号；「某模型专属」是该模型单独计的周窗口，跑过它之后才出现"))
    if "codex" in others:
        notes.append(tr("Codex 每次都实时读 `account/rateLimits/read`（只读，从不消耗重置券）"))
    if "antigravity" in others:
        notes.append(tr("Antigravity 每次都实时读 `agy -p /usage`（不占额度）"))
    return "\n\n".join(first + blocks + ([tr("*{notes}。*", notes=tr("；").join(notes))] if notes else []))


@dataclass(frozen=True)
class UsageReading:

    started: float
    ended: float
    active: str
    live: bool
    claude_read: bool
    failures: tuple[Callable[[], str], ...]


LOGIN_NOTICE_SECONDS = 24 * 3600.0
LOGIN_CHECK_SECONDS = 600.0
LOGIN_TOPICS = {"zh": "账号登录到期", "en": "Account login expiry"}


def _login_when(expires: float) -> str | None:
    try:
        return datetime.fromtimestamp(expires).astimezone().strftime("%m-%d %H:%M %Z")
    except (ValueError, OverflowError, OSError):
        return None


def login_expiries(accounts_dir: Path, labels: Sequence[str], claude_home: Path | None) -> dict[str, float]:
    found: dict[str, float] = {}
    for label in labels:
        try:
            home = config_dir(accounts_dir, label, claude_home=claude_home)
            expires = usage_api.login_expiry(home) if home is not None else None
        except Exception:
            log.exception("could not read when the login of account %s ends", label)
            continue
        if expires is not None:
            found[label] = expires
    return found


def login_expiry_notice(label: str, home: Path, expires: float, now: float) -> str:
    when = _login_when(expires) or "?"
    hours = max(1, math.ceil((expires - now) / 3600.0))
    if label == LOGIN:
        return tr(
            "🔑 Claude 的登录（`login`）将在 {when} 到期，还剩不到 {hours} 小时。到期后用它跑的任务和 `/usage` 都会失败。"
            "请重新登录：`claude auth login`。", when=when, hours=hours,
        )
    return tr(
        "🔑 Claude 账号 `{label}` 的登录将在 {when} 到期，还剩不到 {hours} 小时。到期后 `/usage` 读不到这个账号的额度；"
        "任务走长期令牌，不受影响。请重新登录：`CLAUDE_CONFIG_DIR={home} claude auth login`。",
        label=label, when=when, hours=hours, home=home,
    )


UNIT_CHECK_SECONDS = 600.0
UNIT_COMMAND_SECONDS = 5.0
UNIT_TOPICS = {"zh": "备份提醒", "en": "Backup alerts"}
MEMORY_CHECK_SECONDS = 10.0
MEMORY_JOURNAL_SECONDS = 300.0
MEMORY_TOPICS = {"zh": "内存提醒", "en": "Memory alerts"}
UNIT_PROPERTIES = ("LoadState", "ActiveState", "Result", "ExecMainStatus", "InvocationID",
                   "ExecMainExitTimestamp", "InactiveEnterTimestamp")
_IPV4 = re.compile(r"(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?!\w)")
_IPV6 = re.compile(r"(?<![\w:])[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?![\w:])")


def memory_size(size: int) -> str:
    return f"{size / (1 << 30):.1f} GB" if size >= 1 << 30 else f"{round(size / (1 << 20))} MB"


def systemd_output(argv: list[str]) -> str | None:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, errors="replace",
                              timeout=UNIT_COMMAND_SECONDS, check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("%s: %s", argv[0], type(exc).__name__)
        return None
    if done.returncode != 0:
        log.debug("%s exited %s", argv[0], done.returncode)
        return None
    return done.stdout


_USERINFO = re.compile(r"\b(https?://)[^\s/]+@|\b([a-z][a-z0-9+.-]*://)[^\s/:@]+:[^\s/]*@", re.IGNORECASE)


def without_userinfo(text: str) -> str:
    return _USERINFO.sub(lambda found: found.group(1) or found.group(2), text)


def journal_excerpt(text: str, *, line_cap: int = 300, total_cap: int = 1500) -> str:
    def unaddressed(line: str) -> str:
        line = _IPV4.sub("‹address›", line)
        return _IPV6.sub(lambda m: "‹address›" if "::" in m.group() or m.group().count(":") >= 3 else m.group(), line)

    lines = [unaddressed(line)[:line_cap].replace("```", "'''") for line in text.splitlines() if line.strip()]
    while lines and len("\n".join(lines)) > total_cap:
        lines.pop(0)
    return "\n".join(lines)


REMINDERS = 3
SEND_GRACE_SECONDS = 60.0
HOLD_POLL_SECONDS = 0.25
HOLD_LIMIT_SECONDS = 300.0
SLOW_ACTIONS = (UsageRequested, FindRequested, FilesRequested, CatalogRequested, ForkRequested, RewindRequested, RestoreRequested, RenameRequested, SendFile, UpgradeRequested, DiffRequested, BoardRequested)
HOLDING_ACTIONS = (ForkRequested, RewindRequested, RestoreRequested, RenameRequested)
UPGRADE_HOLD = "upgrade"
SEND_HOLD = "send"


def holds_session(action: Action) -> bool:
    if isinstance(action, HOLDING_ACTIONS) or (isinstance(action, BoardRequested) and action.verb is not None):
        return True
    return isinstance(action, CatalogRequested) and action.value is not None


class ExecutorActionHandler:

    def __init__(
        self,
        *,
        executor: TurnExecutor,
        transport: ChatTransport,
        state: StateStore,
        request_restart: Callable[[], None] | None = None,
    ) -> None:
        self.executor = executor
        self.transport = transport
        self.state = state
        self.request_restart = request_restart
        self._catalogs: dict[str, tuple[float, list[ModelInfo]]] = {}
        self._usage_now_lock = threading.Lock()
        self._usage_now_last: UsageReading | None = None
        self._refresh_locks: dict[str, threading.Lock] = {}
        self._refresh_guard = threading.Lock()
        executor.usage_answer = self.usage_now
        self._slow_queues: dict[str, collections.deque[tuple[Action, str | None, bool]]] = {}
        self._slow_guard = threading.Lock()
        self.inline = False
        self._files_at: dict[tuple[int, str], tuple[str, int]] = {}
        self._held: dict[str, list[tuple[TurnInput, str, str, list[str], Callable[[], None]]]] = {}
        self._held_lock = threading.Lock()
        self._held_done: dict[str, threading.Event] = {}
        self._held_closing: set[str] = set()
        self._held_stopped: set[str] = set()
        self._draining: set[str] = set()
        self._held_queued: dict[str, str] = {}
        executor.turn_ending.append(self._release_held)
        executor.workers.perform = self
        executor.workers.check_settings = self.worker_settings
        executor.tells.perform = self

    def __call__(self, action: Action) -> None:
        if not isinstance(action, FilesRequested):
            where = self._topic_of(action)
            if where is not None:
                self._files_at.pop(where, None)
        language = self._language_for(action)
        if isinstance(action, SLOW_ACTIONS) and not self.inline:
            session = getattr(action, "session", None)
            session_id = str(session["id"]) if isinstance(session, dict) else ""
            holding = bool(session_id) and holds_session(action)
            if holding:
                self.executor.hold_begin(session_id)
            with self._slow_guard:
                waiting = self._slow_queues.get(session_id)
                if waiting is not None:
                    waiting.append((action, language, holding))
                    return
                self._slow_queues[session_id] = collections.deque([(action, language, holding)])
            try:
                threading.Thread(
                    target=self._slowly, args=(session_id,), daemon=True,
                    name=f"action-{type(action).__name__}",
                ).start()
            except BaseException:
                with self._slow_guard:
                    self._slow_queues.pop(session_id, None)
                if holding:
                    self.executor.hold_end(session_id)
                raise
            return
        with i18n.use(language):
            self._handle(action)

    def _slowly(self, session_id: str) -> None:
        while True:
            with self._slow_guard:
                waiting = self._slow_queues[session_id]
                if not waiting:
                    del self._slow_queues[session_id]
                    return
                action, language, holding = waiting.popleft()
            try:
                session = getattr(action, "session", None)
                if isinstance(session, dict):
                    action = replace(action, session=self.state.get_session(str(session["id"])) or session)
                with i18n.use(language):
                    self._handle(action)
            except Exception:
                log.exception("action %s failed", type(action).__name__)
            finally:
                if holding:
                    self.executor.hold_end(session_id)

    @staticmethod
    def _topic_of(action: Action) -> tuple[int, str] | None:
        session = getattr(action, "session", None)
        if isinstance(session, dict) and session.get("stream_id") is not None:
            return int(session["stream_id"]), str(session.get("current_topic") or "").casefold()
        stream_id, topic = getattr(action, "stream_id", None), getattr(action, "topic", None)
        if isinstance(stream_id, int) and isinstance(topic, str):
            return stream_id, topic.casefold()
        return None

    def _language_for(self, action: Action) -> str | None:
        session = getattr(action, "session", None)
        if isinstance(session, dict):
            return self.state.session_language(session)
        stream_id, topic = getattr(action, "stream_id", None), getattr(action, "topic", None)
        if isinstance(stream_id, int) and isinstance(topic, str):
            return self.state.topic_language(stream_id, topic)
        return None

    def _handle(self, action: Action) -> None:
        if isinstance(action, Reply):
            self.transport.send_text(stream_id=action.stream_id, topic=action.topic, content=action.content)
        elif isinstance(action, TurnQueued):
            message_id = int(action.turn["source_message_id"])
            self.transport.react(message_id, REACTION_QUEUED)
            current = self.state.get_turn(str(action.turn["id"]))
            if current is not None and current.get("status") != "queued":
                self.transport.react(message_id, REACTION_QUEUED, remove=True)
            self.executor.wake()
        elif isinstance(action, TurnInput):
            self._turn_input(action)
        elif isinstance(action, StopRequested):
            for turn in action.cancelled:
                message_id = int(turn["source_message_id"])
                self.transport.react(message_id, REACTION_QUEUED, remove=True)
                self.transport.react(message_id, REACTION_OUTCOME["interrupted"])
            parts: list[str] = []
            if action.turn is not None:
                how, dropped = self._stop_turn(action.session, str(action.turn["id"]))
                parts.append({
                    "stopped": tr("已发送中断信号，等待任务收尾。"),
                    "early": tr("任务还在启动，已安排它一启动就中断。"),
                }.get(how, tr("任务已经结束，无需中断。")))
                if dropped:
                    parts.append(tr("还没交给它的 {count} 条追加消息一并取消。", count=dropped))
            if action.cancelled:
                parts.append(tr('已取消 {p1} 个排队中的任务。', p1=len(action.cancelled)))
            self._reply(action.session, " ".join(parts))
            if any(turn.get("kind") == "tick" for turn in action.cancelled):
                self.executor.redraw_card(str(action.session["id"]))
        elif isinstance(action, SendFile):
            with self.executor.hold(SEND_HOLD):
                self._send_file(action)
        elif isinstance(action, UsageRequested):
            self._usage(action)
        elif isinstance(action, FilesRequested):
            self._files(action)
        elif isinstance(action, FindRequested):
            self._find(action)
        elif isinstance(action, RestartRequested):
            self._restart(action)
        elif isinstance(action, UpgradeRequested):
            with self.executor.hold(UPGRADE_HOLD):
                self._upgrade(action)
        elif isinstance(action, CloseRequested):
            stopped = False
            if action.running_turn is not None:
                how, _dropped = self._stop_turn(action.session, str(action.running_turn["id"]))
                stopped = how in ("stopped", "early")
            cli_id = action.session.get("cli_session_id")
            reattach = (
                tr('在任一具名话题发 `/attach {backend} {cli_id}` 可重新绑定', backend=action.session['backend'], cli_id=cli_id)
                if cli_id else tr("可在别的话题用 `/attach` 重新绑定")
            )
            self._reply(
                action.session,
                tr("已解除本话题与会话的绑定")
                + (tr("，运行中的任务已中断") if stopped else "")
                + tr('；原生会话与消息都保留，{reattach}，本话题可 `/new`。', reattach=reattach),
            )
        elif isinstance(action, CatalogRequested):
            self._catalog_request(action)
        elif isinstance(action, SideQuestion):
            threading.Thread(
                target=self._side_question, args=(action, i18n.current()), daemon=True,
                name=f"btw-{action.message_id}",
            ).start()
        elif isinstance(action, ForkRequested):
            self._fork(action)
        elif isinstance(action, RewindRequested):
            self._rewind(action)
        elif isinstance(action, RestoreRequested):
            self._restore(action)
        elif isinstance(action, DiffRequested):
            self._diff(action)
        elif isinstance(action, RenameRequested):
            backend = str(action.session.get("backend") or "codex")
            if backend == "antigravity":
                log.info("session %s renamed to %r; Antigravity keeps no conversation name", action.session.get("id"), action.name)
                self._reply(action.session, tr('会话已改名为「{name}」。', name=action.name))
                return
            runner = self.executor.runners.get("codex")
            try:
                if runner is None:
                    raise RuntimeError(tr("Codex 后端未配置"))
                runner.set_thread_name(str(action.session["cli_session_id"]), action.name)
            except Exception as exc:
                self._reply(action.session, tr('已改名为「{name}」，但同步到 Codex 失败：{exc}', name=action.name, exc=exc)[:800])
            else:
                self._reply(action.session, tr('会话已改名为「{name}」。', name=action.name))
        elif isinstance(action, SessionRebound):
            log.info("session %s now at stream %s topic %r", action.session_id, action.stream_id, action.topic)
        elif isinstance(action, TellRequested):
            self.executor.tells.decide(action)
        elif isinstance(action, BoardRequested):
            self._reply(action.session, self.executor.boards.put(
                action.session, sender_id=action.sender_id, verb=action.verb, name=action.name))
        elif isinstance(action, Ignored):
            (log.debug if action.reason == "bot sender" else log.info)("ignored: %s", action.reason)

    def _find(self, action: FindRequested) -> None:
        terms = search.terms_of(action.query)
        hits: list[search.Hit] = []
        scanned = 0
        for message in self.transport.messages_after(stream_ids=[action.stream_id], anchor=0):
            scanned += 1
            content = str(message.get("content") or "")
            typed = (unwrapped(content.strip()) if self.executor.settings.native_slash else None) or content
            if search.is_search_traffic(typed) or not search.hit(content, terms):
                continue
            hits.append(search.Hit(
                message_id=int(message["id"]),
                stream_id=int(message.get("stream_id") or 0),
                stream_name=str(message.get("display_recipient") or ""),
                topic=str(message.get("subject") or ""),
                sender=str(message.get("sender_full_name") or ""),
                at=time.strftime("%m-%d %H:%M", time.localtime(int(message.get("timestamp") or 0))),
                text=search.snippet(content, terms),
            ))
        hits.reverse()
        self.transport.send_text(
            stream_id=action.stream_id, topic=action.topic,
            content=search.render(action.query, hits, scanned=scanned, links=not self.executor.settings.console_link),
        )

    def _files(self, action: FilesRequested) -> None:
        where = (action.stream_id, action.topic.casefold())
        words, start = self._files_at.get(where, (None, 0))
        start = start if words == action.query else 0
        try:
            files = files_index.sent_files(
                self.transport.own_upload_messages(stream_id=action.stream_id, topic=action.topic)
            )
        except Exception as exc:
            log.warning("/files in %s failed: %s", action.topic, exc)
            self.transport.send_text(stream_id=action.stream_id, topic=action.topic,
                                     content=tr("读不到本话题的文件记录：{name}: {exc}", name=type(exc).__name__, exc=exc)[:500])
            return
        if action.query:
            files = files_index.matching(files, action.query)
        self.transport.send_text(stream_id=action.stream_id, topic=action.topic,
                                 content=files_index.render(files, query=action.query, start=start))
        following = start + files_index.PAGE
        if following < len(files):
            self._files_at[where] = (action.query, following)
        else:
            self._files_at.pop(where, None)

    def _upgrade(self, action: UpgradeRequested) -> None:
        say = lambda text: self.transport.send_text(stream_id=action.stream_id, topic=action.topic, content=text)
        open_turns, where = self._open_turns(action.stream_id, action.topic, action.stream_name)
        if open_turns:
            say(tr('有 {count} 个任务在运行或排队，等它们结束后再 `/upgrade`。', count=open_turns) + where)
            return
        if action.backend == "self":
            self._self_update(action, say)
            return
        binary = self.executor.cli_binary(action.backend)
        if not binary:
            say(tr('{backend} 后端未配置。', backend=action.backend))
            return
        before = cli_versions.probe(binary) or tr("未知")
        command = [binary, "install", *( [action.version] if action.version else [])] if action.backend == "claude" else [binary, "update"]
        say(tr('开始升级 {backend}（当前 {before}）：`{command}`，最多等 15 分钟。', backend=action.backend, before=before, command=" ".join(command)))
        env = self.executor.runners[action.backend].build_env() if action.backend in self.executor.runners else None
        for key in cli_versions.CLAUDE_NO_AUTO_UPDATE if env is not None else ():
            env.pop(key, None)
        try:
            done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900,
                                  env=env)
        except Exception as exc:
            say(tr('升级命令没能跑完：{exc}', exc=f"{type(exc).__name__}: {exc}")[:1500])
            return
        tail = "\n".join((done.stdout + done.stderr).strip().splitlines()[-6:])
        if done.returncode != 0:
            say(tr('升级失败（退出码 {code}）：\n```text\n{tail}\n```', code=done.returncode, tail=tail[:1200]))
            return
        after = cli_versions.probe(binary) or tr("未知")
        audit = self._audit_cli(
            self.executor.cli_binary("claude"),
            self.executor.cli_binary("codex"),
            self.executor.cli_binary("antigravity"),
        )
        lines = [tr('✅ {backend} 升级完成：{before} → {after}。', backend=action.backend, before=before, after=after)]
        if before == after:
            lines.append(tr("版本号没变：已经是最新，或安装器选了同一版本。"))
        lines.append(audit)
        lines.append(tr("新起的任务从现在起用新版本；开着保温的会话到点会暂停一次，各自下一条任务后恢复。"))
        say("\n".join(lines))

    def _self_update(self, action: UpgradeRequested, say: Any) -> None:
        repo = REPOSITORY
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C")

        def git(*args: str, timeout: float = 120.0) -> subprocess.CompletedProcess[str]:
            done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=timeout, check=False, env=env)
            done.stdout, done.stderr = without_userinfo(done.stdout or ""), without_userinfo(done.stderr or "")
            return done

        told = say

        def say(text: str) -> None:
            told(without_userinfo(text))

        if not (repo / ".git").exists():
            say(tr("这份安装不是 git 检出，无法自升级；请按安装说明手工更新。"))
            return
        remote = git("remote", "get-url", "origin")
        if remote.returncode != 0:
            say(tr("这份检出没有 `origin` 远端，无法自升级。"))
            return
        if ("GIT_SSH_COMMAND" not in env and "GIT_SSH" not in env
                and not git("config", "--get", "core.sshCommand").stdout.strip()):
            env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes"
        dirty = git("status", "--porcelain", "--untracked-files=no").stdout.strip()
        if dirty:
            say(tr("已跟踪的文件有未提交的改动，先处理再 `/upgrade`：\n```text\n{tail}\n```", tail=dirty[:800]))
            return
        before = git("rev-parse", "--short", "HEAD").stdout.strip()
        before_full = git("rev-parse", "HEAD").stdout.strip()
        branch = git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip() or "main"
        if branch == "HEAD":
            say(tr("这份检出不在任何分支上（detached HEAD），不知道该跟哪个分支；先 `git checkout <分支>` 再 `/upgrade`。"))
            return
        say(tr("开始从 `{remote}` 更新 Bot 自己（当前 {before}，分支 {branch}）。", remote=remote.stdout.strip(), before=before, branch=branch))
        try:
            fetched = git("fetch", "--quiet", "origin", timeout=300.0)
        except subprocess.SubprocessError as exc:
            say(tr("取不到远端（退出码 {code}）：\n```text\n{tail}\n```", code="-", tail=f"{type(exc).__name__}: {exc}"[:600]))
            return
        if fetched.returncode != 0:
            say(tr("取不到远端（退出码 {code}）：\n```text\n{tail}\n```", code=fetched.returncode, tail=(fetched.stderr or fetched.stdout)[-800:]))
            return
        upstream = git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
        target = upstream.stdout.strip() if upstream.returncode == 0 and upstream.stdout.strip() else f"origin/{branch}"
        merged = git("merge", "--ff-only", target)
        if merged.returncode != 0:
            tail = (merged.stderr or merged.stdout)[-800:]
            if "not something we can merge" in merged.stderr + merged.stdout:
                say(tr("远端没有 `{target}`，不知道该从哪里更新；用 `git branch --set-upstream-to=origin/<分支>` 指定这个分支要跟的远端分支，再 `/upgrade`。", target=target))
            elif "would be overwritten" in merged.stderr + merged.stdout:
                say(tr("无法快进合并——新版本要写的文件，这里已有同名的未跟踪文件；先把它挪开再 `/upgrade`：\n```text\n{tail}\n```", tail=tail))
            else:
                say(tr("无法快进合并——本地有自己的提交，或分支已分叉：\n```text\n{tail}\n```", tail=tail))
            return
        after = git("rev-parse", "--short", "HEAD").stdout.strip()
        if after == before:
            say(tr("已经是最新（{before}）。", before=before))
            return
        changed = git("diff", "--name-only", f"{before}..{after}").stdout.split()
        note = ""
        if "pyproject.toml" in changed:
            uv = _find_uv()
            command = ([uv, "pip", "install", "--python", sys.executable, "-e", str(repo)] if uv
                       else [sys.executable, "-m", "pip", "install", "-e", str(repo)])
            try:
                done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600, check=False)
                code: Any = done.returncode
                failure = (done.stderr or done.stdout)[-600:]
            except (OSError, subprocess.SubprocessError) as exc:
                code, failure = "-", f"{type(exc).__name__}: {exc}"[:600]
            if code != 0:
                hint = "" if uv else tr("\n没找到 uv，所以改用了 `python -m pip`；用 `uv venv` 建的环境里没有 pip，这条路走不通：装上 uv（或在这个环境里装 pip）后再 `/upgrade`。")
                try:
                    reset = git("reset", "--hard", before_full)
                    reset_failure = "" if reset.returncode == 0 else (reset.stderr or reset.stdout)[-300:]
                except subprocess.SubprocessError as exc:
                    reset_failure = f"{type(exc).__name__}: {exc}"[:300]
                if not reset_failure:
                    say(tr("⚠️ 依赖重装失败（退出码 {code}），已退回 {before}，Bot 继续用原来的版本，没有安排重启：\n```text\n{tail}\n```",
                           code=code, before=before, tail=failure) + hint)
                else:
                    say(tr("⚠️ 依赖重装失败（退出码 {code}），退回 {before} 也失败了：现在检出停在新版本 {after}，依赖还是旧的，没有安排重启。"
                           "请手工处理（重装依赖，或 `git reset --hard {before}`）：\n```text\n{tail}\n```",
                           code=code, before=before, after=after, tail=f"{failure}\n{reset_failure}") + hint)
                return
            note = tr("依赖已重新安装。")
        pending_restart.arm(self.executor.settings.state_dir, reason=tr("通过 /upgrade 更新到 {after}", after=after),
                            stream_id=action.stream_id, topic=action.topic)
        say(tr("✅ Bot 已更新：{before} → {after}（{count} 个文件变动）。{note}空闲时自动重启，重启完成会在这里报到。",
               before=before, after=after, count=len(changed), note=note))

    @staticmethod
    def _audit_cli(claude_bin: str | None, codex_bin: str | None, agy_bin: str | None = None) -> str:
        script = REPOSITORY / "tools" / "audit_cli.py"
        if not script.is_file():
            return tr("参数审计跳过（这份安装没有 tools/audit_cli.py）。")
        args = [sys.executable, str(script)]
        if claude_bin:
            args += ["--claude", claude_bin]
        if codex_bin:
            args += ["--codex", codex_bin]
        if agy_bin:
            args += ["--agy", agy_bin]
        try:
            done = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
        except Exception as exc:
            return tr('参数审计没能跑完：{exc}', exc=f"{type(exc).__name__}: {exc}")[:500]
        verdict = "\n".join((done.stdout + done.stderr).strip().splitlines()[-3:])
        return (tr("参数审计通过：") if done.returncode == 0 else tr("⚠️ 参数审计有缺失，先别把新版当可用：")) + "\n```text\n" + verdict[:800] + "\n```"

    def _open_turns(self, stream_id: int, topic: str, stream_name: str = "") -> tuple[int, str]:
        rows = self.state.open_turn_places()
        if self.executor.settings.console_link:
            stream_name = ""
        places = open_places(rows, stream_id=stream_id, topic=topic, stream_name=stream_name)
        return (sum(int(row["running"] or 0) + int(row["queued"] or 0) for row in rows),
                tr('任务所在：{places}。', places=places) if places else "")

    def _restart(self, action: RestartRequested) -> None:
        state_dir = self.executor.settings.state_dir
        if action.cancel:
            text = tr("已取消待重启。") if pending_restart.clear(state_dir) else tr("当前没有待重启的安排。")
            self.transport.send_text(stream_id=action.stream_id, topic=action.topic, content=text)
            return
        open_turns, where = self._open_turns(action.stream_id, action.topic, action.stream_name)
        held = bool(self.executor.held_sessions())
        busy = bool(open_turns or held or self.executor.uploading())
        if self.request_restart is None:
            text = tr("当前进程不是以服务方式运行，无法自我重启。")
        elif busy:
            pending_restart.arm(
                state_dir, reason=tr("用户通过 /restart 安排"),
                stream_id=action.stream_id, topic=action.topic,
            )
            idle = int(self.executor.restart_idle_seconds)
            if open_turns:
                text = (tr('已安排：{open_turns} 个任务还在运行或排队，全部结束并连续空闲 {idle} 秒后自动重启。期间再有任务会重新计时。`/restart cancel` 取消。', open_turns=open_turns, idle=idle)
                        + where)
            elif not held:
                text = tr('已安排：还有文件在上传，传完并连续空闲 {idle} 秒后自动重启。期间再有任务会重新计时。`/restart cancel` 取消。', idle=idle)
            else:
                text = tr('已安排：还有命令（如 `/model`、`/rewind`）在处理，处理完并连续空闲 {idle} 秒后自动重启。期间再有任务会重新计时。`/restart cancel` 取消。', idle=idle)
        else:
            pending_restart.arm(state_dir, reason=tr("用户通过 /restart 安排"), stream_id=action.stream_id, topic=action.topic)
            pending_restart.mark_fired(state_dir)
            text = tr("收到，Bot 正在重启以加载新代码，约 1 分钟内恢复；期间发的消息会在恢复后处理。")
        self.transport.send_text(stream_id=action.stream_id, topic=action.topic, content=text)
        if not busy and self.request_restart is not None:
            self.request_restart()

    def _usage_from_api(
        self, failures: list[Callable[[], str]], active: str, *, fresh: frozenset[str] = frozenset()
    ) -> set[str]:
        settings = self.executor.settings
        answered: set[str] = set()
        labels = [
            label for label in list_accounts(settings.claude_accounts_dir) if label not in fresh
        ]
        if active != LOGIN and len(labels) > 1:
            labels = [label for label in labels if label != LOGIN]
        for label in labels:
            token, home = self._account_token(label)
            if home is not None and not usage_api.login_token(home):
                failures.append(lambda label=label: tr('账号 {label} 的登录已失效（凭据已被 CLI 清空），请重跑一次 `claude auth login`', label=label))
                continue
            if not token:
                continue
            try:
                windows = usage_api.fetch_windows(token)
            except Exception as exc:
                retry = self._retry_after_refresh(label, home, exc)
                if retry is None:
                    self._note_usage_failure(failures, label, active, exc)
                    continue
                windows = retry
            if windows:
                self.state.record_usage(model=None, windows=windows, account=label)
                answered.add(label)
        return answered

    def _note_usage_failure(
        self, failures: list[Callable[[], str]], label: str, active: str, exc: Exception
    ) -> None:
        code = getattr(exc, "code", None)
        if code == 403:
            log.info("usage API not permitted for account %s (setup-token scope)", label)
            return
        log.warning("usage API failed for account %s: %s", label, exc)
        if code == 401:
            failures.append(lambda: tr('账号 {label} 的登录已过期，请重跑一次 `claude auth login`', label=label))
        elif label == active:
            name, said = type(exc).__name__, str(exc)
            failures.append(lambda: tr('账号 {label}: {name}: {exc}', label=label, name=name, exc=said)[:200])

    def _retry_after_refresh(
        self, label: str, home: Path | None, exc: Exception
    ) -> dict[str, dict[str, Any]] | None:
        if home is None or getattr(exc, "code", None) != 401:
            return None
        self._refresh_account(label, home, seen_expiry=usage_api.token_expiry(home))
        token = usage_api.login_token(home)
        if not token:
            return None
        try:
            return usage_api.fetch_windows(token)
        except Exception as second:
            log.warning("usage API still failing for account %s after refresh: %s", label, second)
            return None

    def _refresh_account(self, label: str, home: Path, *, seen_expiry: float | None) -> None:
        runner = self.executor.runners.get("claude")
        if not hasattr(runner, "refresh_credentials"):
            return
        with self._refresh_guard:
            lock = self._refresh_locks.setdefault(label, threading.Lock())
        with lock, directory_lock(home) as held:
            if (usage_api.token_expiry(home) or 0) > (seen_expiry or 0):
                return
            if not held:
                log.warning("could not refresh credentials for account %s: another process kept its "
                            "login directory for %.0f s", label, DIRECTORY_LOCK_SECONDS)
                return
            try:
                runner.refresh_credentials(home)
            except Exception as exc:
                log.warning("could not refresh credentials for account %s: %s", label, exc)

    def _account_token(self, label: str) -> tuple[str | None, Path | None]:
        settings = self.executor.settings
        home = config_dir(settings.claude_accounts_dir, label, claude_home=settings.claude_home)
        if home is None:
            return read_token(settings.claude_accounts_dir, label), None
        expiry = usage_api.token_expiry(home)
        if expiry is not None and expiry <= time.time() + 60:
            self._refresh_account(label, home, seen_expiry=expiry)
        token = usage_api.login_token(home) or read_token(settings.claude_accounts_dir, label)
        return token, home

    RESET_OUTCOMES = {
        "reset": N_("✅ 已兑换 1 张限额重置券，窗口已重置。"),
        "alreadyRedeemed": N_("这条 `/usage reset` 之前已经生效过（幂等键相同），没有再消耗一张。"),
        "nothingToReset": N_("服务端说当前没有可重置的窗口，**没有消耗重置券**。"),
        "noCredit": N_("账户没有可用的重置券，**什么也没消耗**。"),
    }

    def _consume_reset_credit(self, action: UsageRequested) -> str | None:
        runner = self.executor.runners.get("codex")
        if runner is None or not hasattr(runner, "consume_reset_credit"):
            self._say(action, tr("Codex 后端未配置，无法兑换重置券。"))
            return None
        try:
            payload = runner.read_rate_limits()
        except Exception as exc:
            log.warning("codex rate limit read failed before reset: %s", exc)
            self._say(action, tr('查不到 Codex 当前额度，没有动重置券：{name}: {exc}', name=type(exc).__name__, exc=exc)[:500])
            return None
        status = codex_account_status(payload)
        if not codex_is_rate_limited(payload):
            self._say(action, tr("Codex 还没触顶，重置券留着——触顶后再发 `/usage reset`。"))
            return None
        if not status.get("reset_credits"):
            self._say(action, tr("Codex 已触顶，但账户没有可用的重置券。"))
            return None
        key = uuid.uuid5(uuid.NAMESPACE_URL, f"coding-wand/usage-reset/{action.message_id}")
        try:
            outcome = runner.consume_reset_credit(str(key))
        except Exception as exc:
            log.warning("codex reset credit consume failed: %s", exc)
            self._say(action, tr('兑换请求失败：{name}: {exc}', name=type(exc).__name__, exc=exc)[:500])
            return None
        log.info("codex reset credit consume outcome=%s key=%s", outcome, key)
        known = self.RESET_OUTCOMES.get(outcome)
        return (tr(known) if known else tr('服务端返回了没见过的结果 `{outcome}`。', outcome=outcome)) + "\n\n"

    def _say(self, action: UsageRequested, text: str) -> None:
        self.transport.send_text(stream_id=action.stream_id, topic=action.topic, content=text)

    def _usage(self, action: UsageRequested) -> None:
        prefix = ""
        if action.reset:
            line = self._consume_reset_credit(action)
            if line is None:
                return
            prefix = line
        self.transport.send_text(
            stream_id=action.stream_id, topic=action.topic, content=self._usage_text(prefix=prefix))

    USAGE_NOW_REUSE_SECONDS = 60.0

    def usage_now(self) -> str:
        settings = self.executor.settings
        with self._usage_now_lock:
            last = self._usage_now_last
            active = effective_account(settings.state_dir, settings.claude_accounts_dir)
            if last is None or last.active != active or time.time() - last.ended >= self.USAGE_NOW_REUSE_SECONDS:
                last = self._usage_now_last = self._usage_read(live=True)
            return self._usage_said(last)

    def _usage_text(self, *, prefix: str = "") -> str:
        return self._usage_said(self._usage_read(), prefix=prefix)

    def _usage_read(self, *, live: bool = False) -> UsageReading:
        settings = self.executor.settings
        has_claude = "claude" in self.executor.runners
        active = effective_account(settings.state_dir, settings.claude_accounts_dir)
        rows = self.state.usage_windows()
        now = time.time()
        failures: list[Callable[[], str]] = []
        claude_fresh = has_claude and usage_is_fresh(rows, active=active, now=now)
        fresh = frozenset() if live else frozenset(
            label for label in list_accounts(settings.claude_accounts_dir)
            if usage_is_fresh(rows, active=label, now=now)
        )
        answered = (self._usage_from_api(failures, active, fresh=fresh)
                    if settings.subscription_api and has_claude else set())
        claude_read = bool(answered)
        for backend, runner in self.executor.runners.items():
            if backend == "claude" and (live or claude_fresh or active in answered or not settings.subscription_api):
                continue
            try:
                model, windows = runner.probe_usage()
            except Exception as exc:
                log.warning("%s usage probe failed: %s", backend, exc)
                if backend == "antigravity":
                    said = " ".join(str(exc).split())[:200]
                    failures.append(lambda said=said: tr('Antigravity 未登录或不可用：{exc}', exc=said))
                else:
                    said = f"{backend}: {type(exc).__name__}: {exc}"[:300]
                    failures.append(lambda said=said: said)
            else:
                if backend == "antigravity":
                    _remember_bucket_names(runner, windows)
                    status = getattr(runner, "last_status", None)
                    listed = status.get("listed") if isinstance(status, dict) else None
                    self.state.forget_usage_windows(
                        prefix=ANTIGRAVITY_WINDOW_PREFIX,
                        keep={*windows, *(listed if isinstance(listed, list) else ())})
                self.state.record_usage(
                    model=model, windows=windows, account=getattr(runner, "last_account", LOGIN)
                )
                claude_read = claude_read or (backend == "claude" and bool(windows))
        return UsageReading(started=now, ended=time.time(), active=active, live=live,
                            claude_read=claude_read, failures=tuple(failures))

    def _usage_said(self, reading: UsageReading, *, prefix: str = "") -> str:
        settings = self.executor.settings
        has_claude = "claude" in self.executor.runners
        rows = self.state.usage_windows()
        if not has_claude:
            rows = [r for r in rows if str(r["name"]).startswith(LIVE_USAGE_PREFIXES)]
        failures = [failure() for failure in reading.failures]
        notice = ""
        if reading.live and has_claude and not settings.subscription_api:
            notice = tr("这台 Bot 没有开 `WAND_SUBSCRIPTION_API`，任务进行中读不到 Claude 的额度：下面 Claude 的数字"
                        "是最近一个回合结束时报的，正在跑的这一轮用掉的不在里面。")
        if not rows:
            why = [*failures, *([notice] if notice else [])]
            return tr("暂时查不到额度：\n") + "\n".join(why or [tr("还没有任何读数：这台 Bot 上还没有回合报过额度。")])[:1500]
        if failures:
            source = tr("部分刚刚探测，") + tr("；").join(failures)
        elif has_claude and not reading.claude_read:
            others = [name for backend, name in (("codex", "Codex"), ("antigravity", "Antigravity"))
                      if backend in self.executor.runners]
            source = (tr("Claude 沿用最近观测，Codex 和 Antigravity 实时") if len(others) == 2
                      else tr("Claude 沿用最近观测，{other} 实时", other=others[0]) if others
                      else tr("Claude 沿用最近观测"))
        else:
            source = tr("刚刚探测")
        return prefix + format_usage(
            rows,
            source=source,
            active=reading.active,
            known=list_accounts(settings.claude_accounts_dir),
            codex_status=getattr(self.executor.runners.get("codex"), "last_status", None),
            antigravity_status=getattr(self.executor.runners.get("antigravity"), "last_status", None),
            now=reading.started,
            login_expiries=login_expiries(
                settings.claude_accounts_dir,
                sorted(set(list_accounts(settings.claude_accounts_dir)) | {reading.active}), settings.claude_home,
            ) if has_claude else None,
            claude=has_claude,
            aged=reading.live,
            notice=notice,
            others=[backend for backend in ("codex", "antigravity") if backend in self.executor.runners],
        )

    CATALOG_CACHE_SECONDS = 60

    def _catalog(self, backend: str) -> list[ModelInfo]:
        cached = self._catalogs.get(backend)
        if cached and time.time() - cached[0] < self.CATALOG_CACHE_SECONDS:
            return cached[1]
        runner = self.executor.runners.get(backend)
        if runner is None or not hasattr(runner, "list_models"):
            raise RuntimeError(tr('{backend} 后端未配置', backend=backend))
        catalogue = self._official_catalog() if backend == "claude" else None
        if catalogue is None:
            catalogue = runner.list_models()
        self._catalogs[backend] = (time.time(), catalogue)
        return catalogue

    def resolve_model(self, backend: str, name: str) -> tuple[str, int | None] | None:
        entry = catalog_find(self._catalog(backend), name)
        return None if entry is None else (_spelling(name, entry), entry.context_window)

    def worker_settings(self, model: str | None, effort: str | None) -> tuple[dict[str, Any] | None, str]:
        try:
            catalogue = self._catalog("claude")
        except Exception as exc:
            return None, tr("读不到 Claude 的模型目录，校验不了 --model / --effort，没有派出：{name}: {exc}", name=type(exc).__name__, exc=exc)[:400]
        changes: dict[str, Any] = {}
        if model is not None:
            entry = catalog_find(catalogue, model)
            if entry is None:
                return None, tr('目录里没有 `{value}`。可选：', value=model) + tr("、").join(f"`{item.value}`" for item in catalogue if not item.lookup_only)
            changes["model_override"] = _spelling(model, entry)
        else:
            entry = next((item for item in catalogue if item.is_default), None)
        if effort is not None:
            if entry is None or not entry.supports(effort):
                levels = tr("、").join(f"`{level}`" for level in entry.efforts) if entry is not None and entry.efforts else tr("（该模型不支持 Effort）")
                return None, tr('{display} 不支持 `{value}`。可选：{levels}', display=entry.display if entry is not None else tr("默认模型"), value=effort, levels=levels)
            changes["effort_override"] = effort
        return changes, ""

    def _official_catalog(self) -> list[ModelInfo] | None:
        settings = self.executor.settings
        if not settings.subscription_api:
            return None
        label = effective_account(settings.state_dir, settings.claude_accounts_dir)
        items: list[dict[str, Any]] | None = None
        turn_token = read_token(settings.claude_accounts_dir, label)
        if turn_token:
            try:
                items = usage_api.fetch_models(turn_token)
            except Exception as exc:
                log.warning("official model catalogue not read with the turn token of %s (%s)", label, exc)
                if getattr(exc, "code", None) is None:
                    return None
        if items is None:
            token, home = self._account_token(label)
            if not token or token == turn_token:
                return None
            try:
                items = usage_api.fetch_models(token)
            except Exception as exc:
                if home is not None and getattr(exc, "code", None) == 401:
                    self._refresh_account(label, home, seen_expiry=usage_api.token_expiry(home))
                    fresh = usage_api.login_token(home)
                    if fresh:
                        try:
                            items = usage_api.fetch_models(fresh)
                        except Exception as second:
                            log.warning("official model catalogue still failing for %s: %s", label, second)
                if items is None:
                    log.warning("official model catalogue unavailable for %s (%s); using the CLI's list", label, exc)
                    return None
        catalogue = parse_official_models(items)
        return catalogue or None

    def _catalog_request(self, action: CatalogRequested) -> None:
        session = action.session
        if action.value == "auto":
            if action.kind == "model":
                self.state.update_session(session["id"], model_override=None)
                self._reply(session, tr("已清除模型覆盖，下一条任务起使用默认模型。"))
            else:
                self.state.update_session(session["id"], effort_override=None)
                self._reply(session, tr("已清除 Effort 覆盖，下一条任务起用后端默认值。"))
            return
        backend = str(session["backend"])
        try:
            catalogue = self._catalog(backend)
        except Exception as exc:
            log.warning("could not read the %s model catalogue: %s", backend, exc)
            text = tr('查不到 {backend} 的模型目录（{name}: {exc}）。', backend=backend, name=type(exc).__name__, exc=exc)[:500]
            if action.value is not None:
                text += tr("设置没有改。")
            self._reply(session, text)
            return
        if action.kind == "model":
            self._model_catalog(session, catalogue, action.value)
        else:
            self._effort_catalog(session, catalogue, action.value)

    def _current_model(self, session: dict[str, Any]) -> str | None:
        return (
            session.get("model_override")
            or session.get("last_model")
            or (self.executor.settings.claude_model if session["backend"] == "claude" else None)
        )

    def _model_catalog(
        self, session: dict[str, Any], catalogue: list[ModelInfo], value: str | None
    ) -> None:
        if value is None:
            lines = [tr("后端当前提供的模型（`/model <名称>` 固定本会话，`/model auto` 清除）：")]
            for entry in (item for item in catalogue if not item.lookup_only):
                efforts = f" · Effort {'/'.join(entry.efforts)}" if entry.efforts else tr(" · 不支持 Effort")
                resolved = f" → `{entry.resolved}`" if entry.resolved else ""
                lines.append(
                    tr('- `{value}`{resolved}：{display}{efforts}', value=entry.value, resolved=resolved, display=entry.display, efforts=efforts)
                    + (tr("（默认）") if entry.is_default else "")
                    + (tr("（{hint}）", hint=tr(ORCHESTRATOR_HINT)) if session["backend"] == "antigravity" and orchestrates(entry.value) else "")
                )
            hint = _family_hint(str(session["backend"]), catalogue)
            if hint:
                lines.append(hint)
            if any(item.lookup_only for item in catalogue):
                lines.append(tr("也可以写带档位的全名（如 `{example}`），等于同时选模型和 Effort。",
                                example=next(item.value for item in catalogue if item.lookup_only)))
            lines.append(
                tr('当前覆盖：{p1} · 最近实际：{p2}', p1=session.get('model_override') or tr('无（默认）'), p2=session.get('last_model') or tr('尚未观察到'))
            )
            self._reply(session, "\n".join(lines))
            return
        entry = catalog_find(catalogue, value)
        if entry is None:
            hint = _family_hint(str(session["backend"]), catalogue)
            self._reply(
                session,
                tr('目录里没有 `{value}`。可选：', value=value) + tr("、").join(f"`{item.value}`" for item in catalogue if not item.lookup_only)
                + ("\n" + hint if hint else ""),
            )
            return
        chosen = _spelling(value, entry)
        changes: dict[str, Any] = {"model_override": chosen}
        note = ""
        pinned = session.get("effort_override")
        level = (chosen[len(agy_base(chosen)) + 1:]
                 if session["backend"] == "antigravity" and entry.lookup_only else "")
        if level and pinned and pinned != level:
            changes["effort_override"] = level
            note = tr("\n这个名字自带档位：本会话原先固定的 Effort `{old}` 已改为 `{new}`。", old=pinned, new=level)
        self.state.update_session(session["id"], **changes)
        self._reply(
            session,
            tr('下一条任务起使用模型 `{chosen}`（{display}）；正在运行的任务不受影响，排队中的任务会用新模型。', chosen=chosen, display=entry.display)
            + note + self._warm_note(str(session["id"])),
        )

    def _effort_catalog(
        self, session: dict[str, Any], catalogue: list[ModelInfo], value: str | None
    ) -> None:
        model = self._current_model(session)
        entry = catalog_find(catalogue, model) if model else None
        if entry is None and not model:
            entry = next((item for item in catalogue if item.is_default), None)
        current = session.get("effort_override")
        if value is None:
            if entry is None:
                self._reply(
                    session,
                    tr('当前模型 {p1} 不在后端目录里，查不到它支持的 Effort 等级。当前设置：{p2}。', p1=model or tr('未知'), p2=current or tr('无（后端默认）')),
                )
                return
            levels = tr("、").join(f"`{level}`" for level in entry.efforts) or tr("（该模型不支持 Effort）")
            self._reply(
                session,
                tr('{display} 支持的 Effort：{levels}\n当前设置：{p3} · 最近实际：{p4}\n`/effort <等级>` 固定本会话，`/effort auto` 清除。', display=entry.display, levels=levels, p3=current or tr('无（后端默认）'), p4=session.get('last_effort') or tr('尚未观察到')),
            )
            return
        if entry is None:
            self._reply(session, tr('当前模型 {p1} 不在后端目录里，无法校验 Effort；先用 `/model` 选一个。', p1=model or tr('未知')))
            return
        if not entry.efforts and session["backend"] == "antigravity":
            self._reply(session, tr('{display} 不分档位，没有 Effort 可设；已固定的 Effort 在它上面不起作用，换回别的模型时照旧生效。', display=entry.display))
            return
        if not entry.supports(value):
            levels = tr("、").join(f"`{level}`" for level in entry.efforts) or tr("（该模型不支持 Effort）")
            text = tr('{display} 不支持 `{value}`。可选：{levels}', display=entry.display, value=value, levels=levels)
            if (session["backend"] == "codex" and value in CODEX_EFFORTS_NOT_OFFERED
                    and not self.executor.settings.native_slash):
                text += tr("\n`{value}` 这个 Bot 暂不提供：一次请求可以跑到 24 小时，这里一轮 15 分钟没有输出或总共 12 小时就会结束，这样的任务怎么收尾、怎么报告还没设计。", value=value)
            self._reply(session, text)
            return
        self.state.update_session(session["id"], effort_override=value)
        self._reply(
            session,
            tr('下一条任务起使用 Effort `{value}`；正在运行的任务不受影响，排队中的任务会用新设置。', value=value)
            + self._warm_note(str(session["id"])),
        )

    def _warm_note(self, session_id: str) -> str:
        view = self.state.keepalive_view(session_id)
        if (not view or not view.get("keepalive_on") or view.get("keepalive_paused")
                or keepalive.unavailable(view.get("backend"))):
            return ""
        changed = self.executor.cache_change(view)
        return tr('\n🌡️ 保温：{reason}，下一条任务完成之前不发保温。', reason=changed) if changed else ""

    def _fork(self, action: ForkRequested) -> None:
        session = action.session
        backend = str(session["backend"])
        runner = self.executor.runners.get(backend)
        refusal = _history_edit_refusal(backend)
        if refusal:
            self._reply(session, refusal)
            return
        if runner is None or not hasattr(runner, "fork_thread"):
            self._reply(session, tr('{backend} 后端未配置或不支持分叉。', backend=backend))
            return
        source_id = str(session["cli_session_id"])
        name = str(session.get("display_name") or source_id[:8])
        what = tr("线程") if backend == "codex" else tr("会话")
        cut = self._cut(session, runner, action.back)
        if isinstance(cut, str):
            self._reply(session, cut)
            return
        shown = self._cut_lines(cut, backend)
        if action.dry_run:
            where = (tr('支线会开在新话题「{topic}」，也叫这个名字；本话题不变。', topic=action.topic) if action.topic
                     else tr('本话题会改跟支线（名字仍叫「{name}」），原{what}会改名为「{name} 原始」。', name=name, what=what))
            self._reply(session, "\n\n".join([*shown, where, tr(DRY_RUN_NOTE)]))
            return
        new_name = action.topic or name
        try:
            if backend == "codex":
                new_id = runner.fork_thread(source_id, str(session["cwd"]), new_name, before_turn=cut.point)
            else:
                new_id = runner.fork_thread(source_id, str(session["cwd"]), new_name, keep_until=cut.point)
        except Exception as exc:
            self._reply(session, tr('分叉失败：{exc}', exc=exc)[:1500])
            return
        if backend == "claude":
            write_custom_title(runner.transcript_path(new_id), new_id, new_name)
        if action.topic:
            self._fork_to_topic(action, new_id, name, what, shown, cut)
            return
        original = tr('{name} 原始', name=name)
        renamed = self._name_native(backend, runner, source_id, original)
        self.state.update_session(
            session["id"], cli_session_id=new_id, display_name=name, sync_cursor=None, sync_marker=None,
            **_context_after_cut(cut, session.get("context_window")),
        )
        lines = [tr('已分叉出新{what} `{new_id}`，本话题改跟分叉，名字仍叫「{name}」。', name=name, what=what, new_id=new_id)]
        lines.extend(shown)
        if renamed:
            lines.append(tr('原{what}改名为「{original}」，内容不变。', what=what, original=original))
        else:
            lines.append(tr('原{what}没能改名（{why}），仍叫「{name}」。', what=what, why=renamed.why, name=name))
        if backend == "codex":
            lines.append(tr('原线程要接着用：新建一个话题，在那里发 `/attach codex {source_id}`。', source_id=source_id))
        else:
            lines.append(tr('原会话要接着用：新建一个话题，在那里发 `/attach claude {source_id}`。', source_id=source_id))
        self._reply(session, "\n\n".join(lines))

    def _fork_to_topic(self, action: ForkRequested, new_id: str, name: str, what: str, shown: list[str],
                       cut: "_Cut") -> None:
        session, topic = action.session, str(action.topic)
        stream_id = int(session["stream_id"])
        intro = "\n\n".join([
            tr('🍴 从话题「{source}」（会话「{name}」）分叉而来。这个话题跟分叉出的新{what}「{topic}」，原话题不受影响。',
               source=session["current_topic"], name=name, what=what, topic=topic),
            *shown,
        ])
        try:
            ids = self.transport.send_text(stream_id=stream_id, topic=topic, content=intro)
            created = self.state.create_session(
                owner_user_id=int(session["owner_user_id"]), stream_id=stream_id, topic=topic,
                created_by_message_id=int(ids[0]), backend=str(session["backend"]),
                cwd=str(session["cwd"]), cli_session_id=new_id, display_name=topic,
            )
        except Exception as exc:
            log.warning("fork into topic %r failed: %s", topic, exc)
            self._reply(session, tr('已分叉出新{what} `{new_id}`，但没能绑到话题「{topic}」：{exc}。可以在别的话题发 `/attach {backend} {new_id}`。',
                                    what=what, new_id=new_id, topic=topic, exc=str(exc)[:300], backend=session["backend"]))
            return
        keys = ("model_override", "effort_override", "permission_mode", "autocompact", "last_model", "last_effort",
                "context_limit")
        if not action.back:
            keys += ("context_used", "context_window", "context_at")
        pins = {key: session[key] for key in keys if session.get(key)}
        if action.back:
            pins.update(_context_after_cut(cut, session.get("context_window")))
        if pins:
            self.state.update_session(str(created["id"]), **pins)
        language = self.state.session_language(session)
        if language:
            self.state.set_language(language, session_id=str(created["id"]))
        self._reply(session, tr('已分叉到新话题「{topic}」，新{what}也叫「{topic}」；本话题和原{what}都不变。', topic=topic, what=what))

    def _rewind(self, action: RewindRequested) -> None:
        session = action.session
        backend = str(session["backend"])
        runner = self.executor.runners.get(backend)
        refusal = _history_edit_refusal(backend)
        if refusal:
            self._reply(session, refusal)
            return
        if runner is None:
            self._reply(session, tr('{backend} 后端未配置。', backend=backend))
            return
        cut = self._cut(session, runner, action.back)
        if isinstance(cut, str):
            self._reply(session, cut)
            return
        shown = self._cut_lines(cut, backend)
        native, cwd = str(session["cli_session_id"]), str(session["cwd"])
        files: FileRewind | str | None = None
        if backend == "claude" and cut.dropped:
            try:
                files = runner.rewind_files(native, cwd, cut.dropped[0].prompt, dry_run=True)
            except Exception as exc:
                files = str(exc)[:500]
        if action.dry_run:
            self._reply(session, "\n\n".join([*shown, *self._files_lines(files, cwd, done=False), tr(DRY_RUN_NOTE)]))
            return
        name = str(session.get("display_name") or native[:8])
        lines = [tr('已回退 {count} 轮：本话题从下面保留的这一轮接着往下聊。', count=len(cut.dropped)), *shown]
        backup: Path | None = None
        if isinstance(files, FileRewind) and files.possible and files.files:
            try:
                backup = self._backup_files(files.files, cwd, native)
                restored = runner.rewind_files(native, cwd, cut.dropped[0].prompt, dry_run=False)
            except Exception as exc:
                self._reply(session, tr('文件恢复失败，对话也没有回退：{exc}', exc=exc)[:1500])
                return
            if not restored.possible:
                self._reply(session, tr('文件恢复失败，对话也没有回退：{exc}', exc=restored.why or "canRewind false")[:1500])
                return
            files = replace(files, skipped=restored.skipped)
        try:
            if backend == "codex":
                new_id = runner.fork_thread(native, cwd, name, before_turn=cut.point)
                before = tr('{name} 回退前', name=name)
                renamed = self._name_native(backend, runner, native, before)
                self.state.update_session(session["id"], cli_session_id=new_id, sync_cursor=None, sync_marker=None,
                                          **_context_after_cut(cut, session.get("context_window")))
                lines.append(tr('Codex 不能原地回退：做法是从那一轮之前分出新线程 `{new_id}`，本话题改跟它。', new_id=new_id)
                             + (tr('原线程改名为「{before}」，内容都还在。', before=before) if renamed else
                                tr('原线程没能改名（{why}），内容都还在。', why=renamed.why)))
            else:
                runner.rewind(native, cwd, str(cut.point))
                self.state.update_session(session["id"], sync_cursor=None, sync_marker=None,
                                          **_context_after_cut(cut, session.get("context_window")))
                lines.append(tr("丢掉的几轮还留在会话记录里，没有删除。"))
        except Exception as exc:
            self._reply(session, tr('回退失败：{exc}', exc=exc)[:1500]
                        + (tr("（文件已经恢复了。）") if isinstance(files, FileRewind) and files.possible and files.files else ""))
            return
        if backend == "codex":
            lines.append(tr("那几轮里改过的文件不会自动复原（Codex 没有文件备份）。"))
        else:
            lines.extend(self._files_lines(files, cwd, done=True))
            if backup is not None:
                lines.append(tr('恢复前的内容备份在 `{path}`。', path=backup))
        self._reply(session, "\n\n".join(lines))

    def _restore(self, action: RestoreRequested) -> None:
        session = action.session
        refusal = _history_edit_refusal(str(session["backend"]))
        if refusal:
            self._reply(session, refusal)
            return
        runner = self.executor.runners.get("claude")
        if runner is None:
            self._reply(session, tr('{backend} 后端未配置。', backend="claude"))
            return
        cut = self._cut(session, runner, action.back)
        if isinstance(cut, str):
            self._reply(session, cut)
            return
        from .ingress import recap_block

        native, cwd = str(session["cli_session_id"]), str(session["cwd"])
        first = cut.dropped[0]
        head = tr("**文件恢复到这一轮开始前**（对话不变）") + _extra_note(first) + "\n" + recap_block(first, "Claude Code")
        if len(cut.dropped) > 1:
            head += "\n" + tr('连同之后的 {count} 轮一起。', count=len(cut.dropped) - 1)
        files: FileRewind | str
        try:
            files = runner.rewind_files(native, cwd, first.prompt, dry_run=True)
        except Exception as exc:
            files = str(exc)[:500]
        if action.dry_run or not (isinstance(files, FileRewind) and files.possible and files.files):
            self._reply(session, "\n\n".join([head, *self._files_lines(files, cwd, done=False), *([tr(DRY_RUN_NOTE)] if action.dry_run else [])]))
            return
        try:
            backup = self._backup_files(files.files, cwd, native)
            restored = runner.rewind_files(native, cwd, first.prompt, dry_run=False)
        except Exception as exc:
            self._reply(session, tr('文件恢复失败：{exc}', exc=exc)[:1500])
            return
        if not restored.possible:
            self._reply(session, tr('文件恢复失败：{exc}', exc=restored.why or "canRewind false")[:1500])
            return
        lines = [head, *self._files_lines(replace(files, skipped=restored.skipped), cwd, done=True)]
        if backup is not None:
            lines.append(tr('恢复前的内容备份在 `{path}`。', path=backup))
        self._reply(session, "\n\n".join(lines))

    def _diff(self, action: DiffRequested) -> None:
        from .ingress import recap_block

        session = action.session
        backend, cwd = str(session["backend"]), str(session["cwd"])
        turns = [turn for turn in self.state.list_turns(str(session["id"]))
                 if (turn.get("kind") or "task") in ("task", "review", "command") and turn.get("started_at")
                 and turn.get("status") in ("done", "failed", "interrupted")]
        if not turns:
            self._reply(session, tr("这个会话还没有跑完的任务。"))
            return
        if action.back > len(turns) - 1:
            self._reply(session, tr("往前最多能看 {limit} 轮（保温和压缩不算）。", limit=len(turns) - 1))
            return
        row = turns[-1 - action.back]
        turn = _Turn("", "", str(row.get("prompt") or ""), str(row.get("final_text") or row.get("error") or ""),
                     str(row.get("started_at") or ""), str(row.get("status")), len(self.state.turn_inputs_for(str(row["id"]))))
        when = (tr("（{clock}）", clock=keepalive._card_clock(turn.at)) if turn.at else "") + _extra_note(turn)

        def title(what: str) -> str:
            return tr("**这一轮的改动**{when}：{what}", when=when, what=what)

        named = "\n" + recap_block(turn, backend_label(backend))
        logs = Path(self.executor.settings.data_dir) / "turn-logs"
        path = Path(str(row.get("raw_log_path") or "")) if row.get("raw_log_path") else logs / f"{row['id']}.jsonl"
        try:
            diff = turn_diff.read_turn_diff(path, backend, cwd)
        except FileNotFoundError:
            days = self.executor.settings.turn_log_days
            gone = (tr("这一轮的原始记录已经不在了（只保留 {days} 天），列不出改动。", days=days) if days
                    else tr("这一轮的原始记录找不到了，列不出改动。"))
            self._reply(session, title(gone) + named)
            return
        except OSError as exc:
            self._reply(session, title(tr("这一轮的原始记录读不了（{error}），列不出改动。", error=type(exc).__name__)) + named)
            return
        notes = []
        if diff.skipped:
            notes.append(tr("{count} 处改动的记录看不懂，没有列出。", count=diff.skipped))
        if diff.commands:
            notes.append(tr("这一轮还跑了 {count} 条命令，命令改的文件不在内；要看全部改动，可以让模型跑 `git diff`。",
                            count=diff.commands))
        else:
            notes.append(tr("列的是编辑工具做的改动。"))
        if diff.too_large:
            head = tr("编辑工具留下的改动记录超过 {mb} MB，太大了，没有列出。", mb=turn_diff.LIMIT_BYTES // (1024 * 1024))
            self._reply(session, "\n\n".join([title(head) + named, " ".join(notes)]))
            return
        files = diff.files
        if not files:
            self._reply(session, "\n\n".join([title(tr("没有用编辑工具改过文件。")) + named, " ".join(notes)]))
            return
        if any(change.sub_edits for change in files):
            notes.insert(0, tr("子 agent 的改动只有片段（改前改后的那几行，没有行号）；只有子 agent 改过的文件，行数按片段算，"
                               "子 agent 写整个文件时按全文算。"))
        head = tr("{files} 个文件，+{added} −{removed} 行", files=len(files), added=diff.added, removed=diff.removed)
        listed = [self._diff_line(change) for change in files[:DIFF_FILES_SHOWN]]
        if len(files) > DIFF_FILES_SHOWN:
            listed.append(tr("……另有 {count} 个文件没有列出", count=len(files) - DIFF_FILES_SHOWN))
        text = diff.text()
        front, back = [title(head) + named, "\n".join(listed)], " ".join(notes)
        if text:
            inline = self._diff_inline(text)
            whole = "\n\n".join([*front, inline, back])
            if len(text) <= DIFF_INLINE_CHARS and len(whole) <= self.transport.max_message_length - DIFF_MESSAGE_MARGIN:
                self._reply(session, whole)
                return
            front.append(self._diff_upload(text, str(row["id"])))
        self._reply(session, "\n\n".join([*front, back]))

    @staticmethod
    def _diff_line(change: "turn_diff.FileChange") -> str:
        if change.too_big:
            return f"`{change.path}`" + tr("（文件太大，未对比）")
        line = f"`{change.path}` +{change.added} −{change.removed}"
        if not change.exact:
            line += tr("（子 agent 改的，按片段计）")
        elif change.sub_edits:
            line += tr("（另有子 agent 改了 {count} 处）", count=change.sub_edits)
        if change.withheld:
            line += tr("（内容不显示）")
        return line

    @staticmethod
    def _diff_inline(text: str) -> str:
        inner = turn_diff.fence(text)
        outer = "`" * (len(inner) + 1)
        title = tr("改动内容（{count} 行）", count=text.count("\n"))
        return f"{outer}spoiler {title}\n{inner}diff\n{text}{inner}\n{outer}"

    def _diff_upload(self, text: str, turn_id: str) -> str:
        data = text.encode("utf-8")
        if len(data) > DIFF_UPLOAD_BYTES:
            return tr("改动内容有 {size}，太大，不上传，只列文件。", size=attachments_module.format_size(len(data)))
        name = f"diff-{turn_id[:8]}.txt"
        try:
            url, uploaded = self.transport.upload_text(name, text)
        except Exception as exc:
            log.warning("upload of %s failed: %s", name, exc)
            return tr("改动内容上传失败（{error}），只列文件。", error=type(exc).__name__)
        return tr("改动内容较长，放在文件里：{link}", link=upload_markup(name, url, uploaded))

    def _backup_files(self, files: "tuple[str, ...]", cwd: str, native: str) -> Path | None:
        dest = Path(self.executor.settings.state_dir) / "file-restores" / f"{time.strftime('%Y%m%d-%H%M%S')}-{native[:8]}"
        copied = 0
        for path in files:
            source = Path(path)
            if source.is_symlink() or not source.is_file():
                continue
            relative = source.relative_to(cwd) if source.is_relative_to(cwd) else Path(*source.parts[1:])
            target = dest / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            copied += 1
        return dest if copied else None

    @staticmethod
    def _files_lines(files: "FileRewind | str | None", cwd: str, *, done: bool) -> list[str]:
        if files is None:
            return []
        if isinstance(files, str):
            return [tr("**文件**：查不到备份（{why}），不会动文件。", why=files)]
        if not files.possible:
            return [tr("**文件**：那几轮没有文件备份（比如是在 Bot 之外跑的，或早于备份功能），不会动文件。")]
        if not files.files:
            return [tr("**文件**：那几轮没有用写文件、改文件工具改过文件，不用恢复。")]
        names = [f"`{display_path(path, cwd) or path}`" for path in files.files[:FILES_SHOWN]]
        more = tr("等 {count} 个", count=len(files.files)) if len(files.files) > FILES_SHOWN else ""
        lines_changed = (tr("（+{insertions} −{deletions} 行）", insertions=files.insertions, deletions=files.deletions)
                         if files.insertions is not None and files.deletions is not None else "")
        head = (tr("**文件已恢复**到那一轮开始前：{count} 个{lines}", count=len(files.files), lines=lines_changed) if done
                else tr("**文件会恢复**到那一轮开始前：{count} 个{lines}", count=len(files.files), lines=lines_changed))
        tail = tr("新建的会删掉，改过的会改回去。用命令行（shell）改的文件不在备份里，不会恢复。")
        if done and files.skipped:
            tail += tr("有 {count} 个是链接或别的特殊文件，没有动。", count=files.skipped)
        return [head + "\n" + tr("、").join(names) + more + "\n" + tail]

    def _cut(self, session: dict[str, Any], runner: Any, back: int) -> "_Cut | str":
        backend, native = str(session["backend"]), str(session["cli_session_id"])
        refusal = _history_edit_refusal(backend)
        if refusal:
            return refusal
        if backend == "codex":
            path = find_codex_rollout(runner.codex_home, native)
            snapshot = read_codex_rollout(path) if path else None
            if snapshot is None:
                return tr("读不到这个线程的记录。")
            turns = [_Turn(t.start_id or t.turn_id, t.turn_id, t.user_text.split("\n\n")[0] if t.extra else t.user_text,
                           t.assistant_text, "", t.status, t.extra, t.context)
                     for t in snapshot.turns if t.status != "running" and not keepalive.is_tick(t.user_text)]
        else:
            chain = chain_turns(runner.transcript_path(native))
            if chain is None:
                return tr("读不到这个会话的记录。")
            turns = [_Turn(t.prompt, t.last, t.user_text, t.assistant_text, t.at, "completed", t.extra, t.context)
                     for t in chain if not t.tick]
        if back == 0:
            return _Cut(turns[-1] if turns else None, [], None)
        if back > len(turns) - 1:
            return tr('往前最多能退 {limit} 轮：至少要留下一轮，再往前的已被压缩进摘要（保温不算）。', limit=max(0, len(turns) - 1))
        kept, dropped = turns[-1 - back], turns[-back:]
        point = dropped[0].prompt if backend == "codex" else kept.last
        if backend == "codex" and point.startswith("line-"):
            return tr("这个线程的记录里没有回合编号，没法从中间分出来。")
        return _Cut(kept, dropped, point)

    def _cut_lines(self, cut: "_Cut", backend: str) -> list[str]:
        from .ingress import RECAP_CHARS, recap_block

        agent = backend_label(backend)
        if cut.kept is None:
            return [tr("（原会话尚无完成的对话）")]
        when = tr('（{clock}）', clock=keepalive._card_clock(cut.kept.at)) if cut.kept.at else ""
        blocks = [tr('**保留到这一轮**{when}', when=when) + _extra_note(cut.kept) + "\n" + recap_block(cut.kept, agent)]
        if cut.dropped:
            items = [tr('**将丢掉的 {count} 轮**：', count=len(cut.dropped))]
            for turn in cut.dropped:
                head = " ".join(turn.user_text.split())
                head = head[:RECAP_CHARS] + ("…" if len(head) > RECAP_CHARS else "")
                items.append((tr('• {clock} 「{head}」', clock=keepalive._card_clock(turn.at), head=head) if turn.at
                              else tr('• 「{head}」', head=head)) + _extra_note(turn))
            blocks.append("\n".join(items))
        return blocks

    def _name_native(self, backend: str, runner: Any, native_id: str, name: str) -> "_Named":
        try:
            if backend == "codex":
                runner.set_thread_name(native_id, name)
                return _Named(True)
            if backend == "antigravity":
                return _Named(False, tr("{agent} 没有可改的会话名", agent=backend_label(backend)))
            if write_custom_title(runner.transcript_path(native_id), native_id, name):
                return _Named(True)
            return _Named(False, tr("读不到会话文件"))
        except Exception as exc:
            return _Named(False, str(exc)[:200])

    def _side_question(self, action: SideQuestion, language: str) -> None:
        with i18n.use(language):
            session = action.session
            runner = self.executor.runner_for(session)
            agent = backend_label(session.get("backend"))
            self.transport.react(action.message_id, REACTION_RUNNING)
            asked = time.time()
            try:
                if runner is None:
                    raise RuntimeError(tr("后端未配置"))
                on_account: dict[str, Any] = {}
                if session.get("backend") == "claude" and self.executor.workers.account_rule(session) == workers_module.WORKER:
                    on_account["account"] = resolve_worker(self.executor.settings.state_dir, self.executor.settings.claude_accounts_dir)
                answer = runner.side_question(
                    question=action.question, cli_session_id=str(session["cli_session_id"]), cwd=str(session["cwd"]),
                    turn_id=action.turn["id"] if action.turn else None,
                    model=self.executor.model_for(session, resume=True), effort=session.get("effort_override"),
                    **on_account,
                )
            except (WorkerAccountMissing, workers_module.RegisterUnreadable) as exc:
                answer = SideAnswer(None, str(exc))
            except Exception as exc:
                log.exception("side question in session %s failed", session["id"])
                answer = SideAnswer(None, f"{type(exc).__name__}: {exc}")
            flat = " ".join(action.question.split())
            head = flat if len(flat) <= RESULT_HEADER_CHARS else flat[:RESULT_HEADER_CHARS] + "…"
            if answer.text:
                note = tr("问答不进会话记录，{agent} 之后不会记得。", agent=agent)
                if answer.cost_usd is not None:
                    note += tr("花费约 {money}。", money=_money(answer.cost_usd))
                text = tr("💭 **旁问「{head}」**\n\n{answer}\n\n*{note}*", head=head,
                          answer=self.executor._progress_links(answer.text, str(session["cwd"]), asked), note=note)
            else:
                text = tr("💭 **旁问「{head}」没有答上**：{error}", head=head, error=(answer.error or "")[:1500])
            delivered = True
            try:
                self.transport.send_or_attach(
                    stream_id=int(session["stream_id"]), topic=str(session["current_topic"]), content=text,
                )
            except Exception:
                log.exception("side question in session %s: the answer could not be posted", session["id"])
                delivered = False
            self.transport.react(action.message_id, REACTION_RUNNING, remove=True)
            self.transport.react(action.message_id, REACTION_OUTCOME["done" if answer.text and delivered else "failed"])

    def _send_file(self, action: SendFile) -> None:
        try:
            url, name = self.transport.upload(Path(action.path))
        except Exception as exc:
            log.warning("upload of %s failed: %s", action.path, exc)
            self._reply(action.session, tr('上传失败：{name}: {exc}', name=type(exc).__name__, exc=exc)[:1000])
            return
        self._reply(action.session, f"{action.caption}\n{upload_markup(action.path, url, name)}")

    def _permission_answered(self, session: dict[str, Any], runner: Any, turn_id: str, ask: PermissionAsk, *,
                             allow: bool, note: str, remember: bool) -> str | None:
        answered = runner.answer_permission(
            turn_id, ask.request_id, allow=allow, remember=remember,
            note=f"The user declined this action and said: {note}" if note else "",
        )
        what = permission_subject(ask, str(session["cwd"]))
        if not answered:
            return None
        if remember and ask.suggestions:
            return tr("已允许并记住：{what}。规则 {rules} 写进了本项目的 `.claude/settings.local.json`，这个目录下以后不再问。",
                      what=what, rules=tr("、").join(f"`{rule}`" for rule in ask.rule_names()))
        if remember and session.get("backend", "claude") == "claude":
            return tr("已允许：{what}。这个请求没有可记住的规则（Claude 只对命令给规则），只放行这一次。", what=what)
        if remember:
            return tr("已允许：{what}。这个请求没有可记住的规则，只放行这一次。", what=what)
        return tr("已允许：{what}。", what=what) if allow else tr("已拒绝：{what}。", what=what)

    def _permission_picks(self, action: TurnInput, runner: Any, pending: list[PermissionAsk]) -> tuple[str, bool]:
        turn_id = action.turn["id"]
        kept: list[str] = []
        said: list[str] = []
        for line in str(action.input["text"]).split("\n"):
            found = NUMBERED_CHOICE.fullmatch(line)
            request_id = self.executor.permission_item_request(turn_id, int(found.group(1))) if found else None
            remember = request_id is not None and permission_remember(found.group(2))
            verdict = (True, "") if remember else (permission_verdict(found.group(2)) if request_id is not None else None)
            if verdict is None:
                kept.append(line)
                continue
            ask = next((one for one in pending if one.request_id == request_id), None)
            sentence = None if ask is None or runner is None else self._permission_answered(
                action.session, runner, turn_id, ask, allow=verdict[0], note=verdict[1], remember=remember)
            said.append(sentence or tr("这个权限请求已经结束了（超时，或任务已停）。"))
        if said:
            left = getattr(runner, "pending_permissions", lambda _turn: [])(turn_id) if runner is not None else []
            if left:
                said.append(tr("还有 {count} 个权限请求在等。", count=len(left)))
            self._reply(action.session, "\n".join(said))
        return "\n".join(kept).strip(), bool(said)

    def _turn_input(self, action: TurnInput) -> None:
        turn_id = action.turn["id"]
        row = action.input
        runner = self.executor.runner_for(action.session)
        pending = getattr(runner, "pending_permissions", lambda _turn: [])(turn_id) if runner is not None else []
        rest, picked = self._permission_picks(action, runner, list(pending))
        if picked:
            if not rest:
                self.state.finish_turn_input(row["id"])
                return
            row = {**dict(row), "text": rest}
            action = replace(action, input=row)
            pending = getattr(runner, "pending_permissions", lambda _turn: [])(turn_id) if runner is not None else []
        remember = bool(pending) and permission_remember(str(row["text"]))
        verdict = (True, "") if remember else (permission_verdict(str(row["text"])) if pending else None)
        if verdict is not None:
            allow, note = verdict
            text = self._permission_answered(action.session, runner, turn_id, pending[0], allow=allow, note=note, remember=remember)
            self.state.finish_turn_input(row["id"])
            if text is None:
                self._reply(action.session, tr("这个权限请求已经结束了（超时，或任务已停）。"))
                return
            if len(pending) > 1:
                text += tr("还有 {count} 个权限请求在等。", count=len(pending) - 1)
            self._reply(action.session, text)
            return
        text = answer_text(str(row["text"]), self.executor._asked.get(turn_id, ()))
        attachments = self.state.consume_attachments(action.session["id"], turn_id)
        note = ""
        if attachments:
            attachments, block = self.executor.fetch_attachments(attachments, action.session.get("backend"))
            text += block
            note = tr("；") + AttachmentFetcher.notice(attachments)
        waiting = bool(runner is not None and getattr(runner, "is_waiting", lambda _turn: False)(turn_id))
        pictures = AttachmentFetcher.pictures(attachments) if action.session.get("backend") in NATIVE_IMAGE_BACKENDS else []
        source = int(row["source_message_id"])
        typed = str(row["text"])

        def on_read() -> None:
            self.executor.note_read(turn_id, typed)
            self.transport.react(source, REACTION_READ)

        with self._held_lock:
            behind = bool(self._held.get(turn_id))
            stopping = turn_id in self._held_stopped or turn_id in self.executor.stopped_early
        if stopping:
            self._queue_input(action, text)
            return
        if behind:
            self._hold(action, text, note, pictures, on_read)
            return
        started = self._taking_input(runner, turn_id)
        if self._send_input(runner, turn_id, text, pictures, on_read):
            self._delivered(action, note, waiting=waiting, pending=bool(pending), moved=self._made_way(runner, turn_id))
            return
        if not started and self._still_running(turn_id):
            self._hold(action, text, note, pictures, on_read)
            return
        self._queue_input(action, text)

    @staticmethod
    def _made_way(runner: Any, turn_id: str) -> bool:
        return bool(getattr(runner, "made_way", lambda _turn: False)(turn_id))

    @staticmethod
    def _taking_input(runner: Any, turn_id: str) -> bool:
        started = getattr(runner, "turn_started", None)
        return True if started is None else bool(started(turn_id))

    def _send_input(self, runner: Any, turn_id: str, text: str, pictures: list[str], on_read: Callable[[], None]) -> bool:
        if runner is None:
            return False
        commands = self.executor.send_root is not None and self.executor.send_bin is not None
        text += followup_note(i18n.current(), send=commands, moves=callable(getattr(runner, "made_way", None)))
        session = (self.state.get_session(str((self.state.get_turn(turn_id) or {}).get("session_id") or ""))
                   if commands and turn_id not in self.executor.boards_told else None)
        telling = session is not None and self.executor.boards.offered(session)
        if telling:
            text = boards.with_offer(text, i18n.current())
        sent = bool(runner.send_input(turn_id, text, images=pictures, on_read=on_read) if pictures
                    else runner.send_input(turn_id, text, on_read=on_read))
        if sent and telling:
            self.executor.boards_told.add(turn_id)
        return sent

    def _still_running(self, turn_id: str) -> bool:
        return (self.state.get_turn(turn_id) or {}).get("status") == "running"

    def _delivered(self, action: TurnInput, note: str, *, waiting: bool, pending: bool, moved: bool = False) -> None:
        self.state.finish_turn_input(action.input["id"])
        if waiting:
            reply = tr('已收到{note}；它正在 sleep 等待，已叫醒它先读这条，读到时这条消息上会出现 📖。', note=note)
        elif moved:
            reply = tr('已收到{note}；已通知 Claude Code 把正在跑的那一步放到后台继续，好先读这条，读到时这条消息上会出现 📖。', note=note)
        else:
            reply = tr('已收到{note}，交给当前任务；模型做完手头这一步后读到，读到时这条消息上会出现 📖。', note=note)
        if pending and moved:
            reply += tr("另有权限请求在等你回复（`允许` 或 `拒绝`）。")
        elif pending:
            reply += tr("它正在等你回复权限请求（`允许` 或 `拒绝`），回复之前读不到这条。")
        self._reply(action.session, reply)

    def _hold(self, action: TurnInput, text: str, note: str, pictures: list[str], on_read: Callable[[], None]) -> None:
        turn_id = str(action.turn["id"])
        self.transport.react(int(action.input["source_message_id"]), REACTION_QUEUED)
        with self._held_lock:
            self._held.setdefault(turn_id, []).append((action, text, note, pictures, on_read))
            if turn_id in self._draining:
                return
            self._draining.add(turn_id)
            self._held_done[turn_id] = threading.Event()
        threading.Thread(
            target=self._drain_held, args=(turn_id, i18n.current()), daemon=True, name=f"held-{turn_id[:8]}",
        ).start()

    def _drain_held(self, turn_id: str, language: str | None) -> None:
        since = time.monotonic()
        with i18n.use(language):
            while True:
                with self._held_lock:
                    held = self._held.get(turn_id)
                    if not held:
                        self._held.pop(turn_id, None)
                        self._held_closing.discard(turn_id)
                        self._held_stopped.discard(turn_id)
                        self._held_queued.pop(turn_id, None)
                        self._draining.discard(turn_id)
                        self._held_done.pop(turn_id).set()
                        return
                    action, text, note, pictures, on_read = held[0]
                    stopped, closing = turn_id in self._held_stopped, turn_id in self._held_closing
                try:
                    runner = self.executor.runner_for(action.session)
                    started = self._taking_input(runner, turn_id)
                    if stopped:
                        self._drop_held(action)
                    elif self._send_input(runner, turn_id, text, pictures, on_read):
                        self.transport.react(int(action.input["source_message_id"]), REACTION_QUEUED, remove=True)
                        waiting = bool(getattr(runner, "is_waiting", lambda _turn: False)(turn_id))
                        pending = bool(getattr(runner, "pending_permissions", lambda _turn: [])(turn_id))
                        self._delivered(action, note, waiting=waiting, pending=pending, moved=self._made_way(runner, turn_id))
                    elif (not started and not closing and time.monotonic() - since < HOLD_LIMIT_SECONDS
                          and self._still_running(turn_id)):
                        time.sleep(HOLD_POLL_SECONDS)
                        continue
                    else:
                        self._drop_or_queue(action, text, turn_id, ending=closing)
                except Exception:
                    log.exception("turn %s: a held follow-up could not be delivered; queueing it", turn_id)
                    try:
                        if self.state.turn_input_status(int(action.input["id"])) == "reserved":
                            self._queue_held(action, text, turn_id)
                    except Exception:
                        log.exception("turn %s: nor queued", turn_id)
                with self._held_lock:
                    held.pop(0)

    def _stop_turn(self, session: dict[str, Any], turn_id: str) -> tuple[str, int]:
        dropped = self._stop_held(turn_id)
        runner = self.executor.runner_for(session)
        if runner is None:
            return "ended", dropped
        if runner.stop(turn_id):
            return "stopped", dropped
        if turn_id in self.executor.finishing or not self._still_running(turn_id):
            return "ended", dropped
        if turn_id not in self.executor.stopped_early:
            self.executor.stopped_early.add(turn_id)
            threading.Thread(target=self._stop_once_started, args=(runner, turn_id), daemon=True,
                             name=f"stop-{turn_id[:8]}").start()
        return "early", dropped

    def _stop_once_started(self, runner: Any, turn_id: str) -> None:
        since = time.monotonic()
        try:
            while self._still_running(turn_id):
                if runner.stop(turn_id):
                    return
                time.sleep(HOLD_POLL_SECONDS if time.monotonic() - since < 60 else 1.0)
            self.executor.stopped_early.discard(turn_id)
        except Exception:
            log.exception("turn %s: stop after start failed", turn_id)
            self.executor.stopped_early.discard(turn_id)

    def _drop_or_queue(self, action: TurnInput, text: str, turn_id: str, *, ending: bool = False) -> None:
        with self._held_lock:
            stopped = turn_id in self._held_stopped
        if stopped:
            self._drop_held(action)
        else:
            self._queue_held(action, text, turn_id, ending=ending)

    def _queue_held(self, action: TurnInput, text: str, turn_id: str, *, ending: bool = False) -> None:
        with self._held_lock:
            task = self._held_queued.get(turn_id)
        if task and self.state.append_to_queued_turn(task, text):
            self.state.finish_turn_input(action.input["id"], error="joined the task queued after the turn")
            self.transport.react(int(action.input["source_message_id"]), REACTION_QUEUED, remove=True)
            self._reply_quietly(action.session, tr(
                "上一条还在排队、没开始，这条已并进去，开始时一起处理；`/queue cancel 1` 会连同它一起取消。"
            ))
            return
        queued = self._queue_input(action, text, ending=ending)
        with self._held_lock:
            self._held_queued[turn_id] = queued

    def _release_held(self, turn_id: str, timeout: float = 5.0) -> None:
        with self._held_lock:
            if not self._held.get(turn_id):
                return
            self._held_closing.add(turn_id)
            done = self._held_done[turn_id]
        done.wait(timeout)

    def _stop_held(self, turn_id: str) -> int:
        with self._held_lock:
            count = len(self._held.get(turn_id) or ())
            if count:
                self._held_stopped.add(turn_id)
        return count

    def _drop_held(self, action: TurnInput) -> None:
        self.state.finish_turn_input(action.input["id"], error="stopped before the turn took it")
        message_id = int(action.input["source_message_id"])
        self.transport.react(message_id, REACTION_QUEUED, remove=True)
        self.transport.react(message_id, REACTION_OUTCOME["interrupted"])

    def _queue_input(self, action: TurnInput, text: str, *, ending: bool = False) -> str | None:
        row = action.input
        self.state.finish_turn_input(row["id"], error="turn no longer accepts input")
        turn, created = self.state.enqueue_turn(
            session_id=action.session["id"],
            source_message_id=int(row["source_message_id"]),
            prompt=text,
        )
        if created:
            self.executor.wake()
            self._reply_quietly(action.session, tr("当前任务已不再接收追加消息，这条已作为新任务排在它后面。")
                      if not ending and self._still_running(str(action.turn["id"]))
                      else tr("当前任务刚结束，这条已作为新任务排队。"))
        return str(turn["id"])

    def _reply_quietly(self, session: dict[str, Any], text: str) -> None:
        try:
            self._reply(session, text)
        except Exception:
            log.exception("could not post: %s", text[:80])

    def _reply(self, session: dict[str, Any], text: str) -> None:
        self.transport.send_text(
            stream_id=int(session["stream_id"]), topic=str(session["current_topic"]), content=text
        )


RESULT_HEADER_CHARS = 30
FILES_SHOWN = 10
DIFF_FILES_SHOWN = 30
DIFF_INLINE_CHARS = 6000
DIFF_MESSAGE_MARGIN = 500
DIFF_UPLOAD_BYTES = 5 * 1024 * 1024


def claimed_files(text: str, cwd: str, since: float) -> list[str]:
    cutoff = since - 0.1
    found: list[str] = []
    for path in sorted(linked_paths(text, cwd)):
        try:
            if os.path.isfile(path) and os.stat(path).st_mtime >= cutoff:
                found.append(path)
        except OSError:
            continue
    return found


def shown_name(path: str, cwd: str) -> str:
    return display_path(path, cwd) or Path(path).name


TURN_FILES = 100
TURN_FILES_CHARS = 30_000


def turn_files(result: TurnResult, cwd: str, roots: Iterable[Path]) -> list[dict[str, str]]:
    within = [str(root) for root in roots]

    def sendable(path: str) -> dict[str, str]:
        return {"path": path} if send_spool.within(path, within) and os.path.isfile(path) else {}

    found = [{"name": shown_name(path, cwd), **sendable(path)} for path in result.written_files]
    found += [entry for path in result.changed_files if path not in result.written_files and (entry := sendable(path))]
    kept: list[dict[str, str]] = []
    room = TURN_FILES_CHARS
    for entry in found[:TURN_FILES]:
        room -= sum(map(len, entry.values()))
        if room < 0:
            break
        kept.append(entry)
    return kept if any("path" in entry for entry in kept) else []


def interrupted_notice(state: StateStore, session: dict[str, Any], turn_id: str) -> str:
    with i18n.use(state.session_language(session)):
        content = tr("⏹️ 上一次运行中 Bot 重启，此任务被中断；会话上下文保留，可直接重发。")
        added = state.turn_inputs_for(turn_id)
        if added:
            quoted = tr("、").join(
                tr("「{text}」", text=" ".join(str(row["text"]).split())[:30]) for row in added
            )
            content += tr("\n这一轮运行中你还追加过 {count} 条：{quoted}；它们是否被处理无法确认，Bot 不会自动重放，需要的话一并重发。",
                          count=len(added), quoted=quoted)
    return content


def result_header(prompt: str) -> str:
    excerpt = header_excerpt(prompt)
    return tr('📬 **回复「{excerpt}」**\n\n', excerpt=excerpt) if excerpt else tr("📬 **回复**\n\n")


def header_excerpt(prompt: str) -> str:
    lines = [line.strip() for line in prompt.splitlines()]
    first = next((line for line in lines if line and line != "!"), "")
    excerpt = " ".join(first.split())
    if len(excerpt) > RESULT_HEADER_CHARS:
        excerpt = excerpt[:RESULT_HEADER_CHARS].rstrip() + "…"
    return excerpt


ANSWER_SEPARATOR = "\n\n---\n\n"
FOOTER_RULE = "\n\n---\n\n"


def without_repeats(final_text: str, posted: list[str]) -> str:
    pointer = tr("（这一段已在上面的「💬 中途回答」里发过。）")
    padded = ANSWER_SEPARATOR + final_text.strip() + ANSWER_SEPARATOR
    for said in posted:
        if said.strip():
            padded = padded.replace(ANSWER_SEPARATOR + said.strip() + ANSWER_SEPARATOR,
                                    ANSWER_SEPARATOR + pointer + ANSWER_SEPARATOR, 1)
    shown = padded[len(ANSWER_SEPARATOR):-len(ANSWER_SEPARATOR)]
    if all(part.strip() == pointer for part in shown.split(ANSWER_SEPARATOR)):
        return final_text
    return shown


_ANSWER_QUOTES = "「」『』“”\"\"‘’''"
_CLOSING_QUOTE = dict(zip(_ANSWER_QUOTES[0::2], _ANSWER_QUOTES[1::2]))
_ANSWER_MARK = re.compile(
    r"\s*(?:>[ \t]*)?(?P<open>[*_]{1,3})?(?P<quote>[" + re.escape(_ANSWER_QUOTES[0::2]) + r"])?(?:" + "答" + r"|(?i:answer))"
    r"(?P<shut>[*_]{1,3})?[ \t]*[" + "：:" + "]")


def answer_mark(text: str) -> tuple[bool, str]:
    found = _ANSWER_MARK.match(text)
    if not found:
        return False, text
    opened, quote, shut = found["open"] or "", found["quote"], found["shut"]
    closer = opened[::-1]
    if shut and shut != closer:
        return False, text
    rest = text[found.end():]
    if quote:
        if not rest.startswith(_CLOSING_QUOTE[quote]):
            return False, text
        rest = rest[1:]
    if opened and not shut:
        if rest.startswith(closer):
            rest = rest[len(closer):]
        else:
            return True, opened + rest.lstrip()
    return True, rest.lstrip()


def unmarked_answer(final_text: str) -> str:
    return ANSWER_SEPARATOR.join(answer_mark(part)[1] for part in final_text.split(ANSWER_SEPARATOR))


def midturn_header(typed: list[str]) -> str:
    excerpt = header_excerpt(typed[-1]) if typed else ""
    if not excerpt:
        return tr("💬 **中途回答**\n\n")
    if len(typed) > 1:
        return tr('💬 **中途回答「{excerpt}」等 {count} 条**\n\n', excerpt=excerpt, count=len(typed))
    return tr('💬 **中途回答「{excerpt}」**\n\n', excerpt=excerpt)


def _size_or_none(path: str, default: int) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return default


def _warm_label(session: dict[str, Any]) -> str:
    if keepalive.unavailable(session.get("backend")):
        return tr("关")
    if session.get("keepalive_paused"):
        return tr("暂停")
    return tr("开") if session.get("keepalive_on") else tr("关")


DESCRIPTION_LANGUAGE = {
    "zh": "工具调用里给用户看的说明（如 Bash 的 description）和进度说明用中文写。",
    "en": "Write user-facing tool-call descriptions (such as Bash's description) and progress notes in English.",
}


SEND_OFFER = {
    "zh": "中途交文件用 `agent-send 文件路径…`，Bot 马上单独发出。",
    "en": "To give a file mid-task, run `agent-send <path>…`; the Bot posts it at once, on its own. ",
}
USAGE_OFFER = {
    "zh": "查此刻各账号额度（5 小时、每周窗口），运行 `agent-usage`。",
    "en": "Each account's usage now (5-hour and weekly windows): run `agent-usage`. ",
}
SEND_FOLLOWUP = {
    "zh": "要文件就用 `agent-send 文件路径` 当场发。",
    "en": " If it asks for a file, send it at once with `agent-send <path>`.",
}
MOVED_FOLLOWUP = {
    "zh": "前台命令或子 agent 要是刚被转到了后台，是 Bot 为让你先读这条转的，不是用户手动转的；它会跑完并通知你。",
    "en": (" A foreground command or sub-agent just moved to the background: the Bot moved it so you read this now, not"
           " the user; it carries on and you are notified."),
}


MIDTURN_HOW = {
    "zh": "要在调用下一个工具前写成正文，写在思考里用户看不到；",
    "en": "must be visible text before the next tool call; thinking is never shown. ",
}
MIDTURN_HOW_SAY = {
    "zh": f"要在调用下一个工具前交出，写在思考里用户看不到：{SAY_RULE['zh'].format(command='`agent-say 文字…`')}，算作正文；{SAY_WHY['zh']}。",
    "en": ("must reach the user before the next tool call; thinking is never shown: "
           + SAY_RULE["en"].format(command="`agent-say <text>…`") + ", counted as text; " + SAY_WHY["en"] + ". "),
}
DELIVERY_ANSWER_SAY = {
    "zh": "这样回复，以「答：」开头（问话就答，吩咐就确认一句）",
    "en": 'reply that way, beginning with "Answer:" (answer a question, acknowledge an instruction in one line)',
}


def delivery_note(language: str, *, send: bool = False) -> str:
    descriptions = DESCRIPTION_LANGUAGE.get(language, DESCRIPTION_LANGUAGE["zh"])
    which = "en" if language == "en" else "zh"
    offer = SEND_OFFER[which] + USAGE_OFFER[which] if send else ""
    how = (MIDTURN_HOW_SAY if send else MIDTURN_HOW)[which]
    answer = DELIVERY_ANSWER_SAY[which] if send else answer_how(which)
    if language == "en":
        return (
            "\n\n(Note from the Bot, not written by the user: in your last reply, account for every request one by one: "
            "results for what is done, what blocks what is not, background tasks' outcome; never just 'see above'. "
            "Deliver files by linking, in Markdown, the path of each file created this turn; the Bot uploads it. "
            f"What the user must see mid-turn (an address, a QR code link, a question) {how}"
            f"Each thing they must answer or do: its own line beginning with ❓, saying what to do and how to reply; options "
            f"directly under it, no blank line between, one per line as `- option`, short, at most five or six; what they need "
            f"to know goes in the same message, before the question. Raise it when it comes up, not at the end; ordinary progress "
            f"carries no ❓; the Bot gathers these into a separate card. "
            f"For each message the user sends mid-task, first {answer}, then go on. {offer}{descriptions})"
        )
    return (
        "\n\n（Bot 附注，不是用户写的：最后一条回复逐项交代每个要求：做完的给结果，没做完的说卡在哪，含后台任务；不要只写「见上文」。"
        "交付文件用 Markdown 链接写本轮新建文件的路径，Bot 会上传。"
        f"中途要用户看到的（地址、二维码链接、问题）{how}"
        f"要他回答或动手的，每件另起一行、以「❓」开头，写明做什么、怎么回复；选项紧接其下、不空行，每项一行写成 `- 选项`，"
        f"短、最多五六个；他要知道的背景写在同一条正文里、问题之前。出现就提，别留到最后；普通进度不加「❓」；这些进「待你处理」卡片。"
        f"中途用户发来的每条消息，先{answer}，再接着做。"
        f"{offer}{descriptions}）"
    )


def followup_note(language: str, *, send: bool = False, moves: bool = False) -> str:
    offer = SEND_FOLLOWUP["en" if language == "en" else "zh"] if send else ""
    if moves:
        offer = MOVED_FOLLOWUP["en" if language == "en" else "zh"] + offer
    if language == "en":
        return ("\n\n(Note from the Bot, not written by the user: sent while the task runs. "
                f"First {answer_how('en', send)}, then go on.{offer})")
    return f"\n\n（Bot 附注，不是用户写的：任务中途发来的。请先{answer_how('zh', send)}，再接着做。{offer}）"


UNANSWERED_NOTE = {
    "zh": f"（Bot 附注，不是用户写的：你读到了用户刚才的消息，还没用正文回复。请现在{answer_how('zh')}，再接着做。）",
    "en": ("(Note from the Bot, not written by the user: you have read the user's latest message but not replied in "
           f"visible text. Now {answer_how('en')}, then go on.)"),
}
UNANSWERED_NOTE_SAY = {
    "zh": ("（Bot 附注，不是用户写的：你读到了用户刚才的消息，Bot 还没收到你的回复；要是写过，那段正文没有显示出来。"
           "请现在运行 `agent-say '答：…'` 回复它（问话就答，吩咐就确认一句；多行用 `agent-say <<'EOF'`），再接着做。）"),
    "en": ("(Note from the Bot, not written by the user: you have read the user's latest message, but the Bot has no reply "
           "to it; if you wrote one, it was not shown. Now run `agent-say 'Answer: …'` to reply (answer a question, "
           "acknowledge an instruction in one line; several lines: `agent-say <<'EOF'`), then go on.)"),
}


def unanswered_note(language: str, *, send: bool = False) -> str:
    return (UNANSWERED_NOTE_SAY if send else UNANSWERED_NOTE)["en" if language == "en" else "zh"]


def ask_items(agent: str, questions: tuple[tuple[str, tuple[str, ...]], ...]) -> list[str]:
    how = tr("回复编号或直接写你的答案") if len(questions) == 1 and questions[0][1] else tr("直接回复你的答案")
    note = tr("*{how}；{agent} 不停下来等，没有回答就按自己的判断往下做。*", how=how, agent=agent)
    return [
        "\n".join([f"{ASK_MARK} {title.removeprefix(ASK_MARK).lstrip(chr(0xFE0F) + ' ')}",
                   *(f"{number}. {option}" for number, option in enumerate(options, 1)), note])
        for title, options in questions
    ]


def ask_message(agent: str, questions: tuple[tuple[str, tuple[str, ...]], ...]) -> str:
    blocks = []
    for title, options in questions:
        lines = [title, *(f"{number}. {option}" for number, option in enumerate(options, 1))]
        blocks.append("\n".join(lines))
    how = tr("回复编号或直接写你的答案") if len(questions) == 1 and questions[0][1] else tr("直接回复你的答案")
    return tr(
        '❓ **{agent} 在任务中途问你**（它不停下来等，没有回答就按自己的判断往下做）\n\n{body}\n\n'
        '*在本话题{how}：任务还在跑就交给它，已经结束就作为下一轮发给它。*',
        agent=agent, body="\n\n".join(blocks), how=how,
    )


ANSWER_TRIM = " ,:.;!" + "".join(map(chr, (0xFF0C, 0xFF1A, 0x3002, 0xFF1B, 0xFF01)))
PERMISSION_ALLOW = frozenset({"允许", "同意", "可以", "批准", "好", "行", "ok", "yes", "y", "allow", "approve"})
PERMISSION_DENY = ("拒绝", "不同意", "不可以", "不行", "不要", "deny", "no")
PERMISSION_REMEMBER = frozenset({"永久允许", "总是允许", "一直允许", "以后都允许", "以后不用问", "always", "always allow", "allow always", "don't ask again"})


def permission_remember(text: str) -> bool:
    return text.strip().rstrip(ANSWER_TRIM).lower() in PERMISSION_REMEMBER


def permission_verdict(text: str) -> tuple[bool, str] | None:
    stripped = text.strip()
    if stripped.rstrip(ANSWER_TRIM).lower() in PERMISSION_ALLOW:
        return True, ""
    lowered = stripped.lower()
    for word in PERMISSION_DENY:
        if lowered.startswith(word):
            rest = stripped[len(word):]
            if word.isascii() and rest[:1].isalpha():
                continue
            return False, rest.strip(ANSWER_TRIM)
    return None


PERMISSION_COMMAND_KEYS = ("command", "CommandLine")
PERMISSION_PATH_KEYS = ("file_path", "Path", "TargetFile", "AbsolutePath")


def _permission_detail(tool_input: dict[str, Any]) -> tuple[str | None, str | None]:
    command = next((tool_input[key] for key in PERMISSION_COMMAND_KEYS if isinstance(tool_input.get(key), str)), None)
    path = next((tool_input[key] for key in PERMISSION_PATH_KEYS if isinstance(tool_input.get(key), str)), None)
    return command, path


def permission_subject(ask: PermissionAsk, cwd: str) -> str:
    command, path = _permission_detail(ask.tool_input)
    if command is not None:
        detail = " ".join(command.split())
    elif path is not None:
        detail = display_path(path, cwd) or path
    else:
        detail = ""
    detail = detail[:120] + ("…" if len(detail) > 120 else "")
    return f"{ask.tool_name} `{detail}`" if detail else ask.tool_name


NUMBERED_CHOICE = re.compile(r"[ \t]*([0-9]{1,3})\.[ \t]+(\S.*?)[ \t]*")


def permission_item(content: str, ask: PermissionAsk) -> str:
    head, _, rest = content.partition("\n")
    choices = [tr("允许"), *([tr("永久允许")] if ask.rule_names() else []), tr("拒绝")]
    return (f"{ASK_MARK} {head} `#{secrets.token_hex(4)}`\n{rest}\n"
            + "\n".join(f"- {choice}" for choice in choices))


def permission_message(ask: PermissionAsk, cwd: str, waiting: int, *, agent: str = "Claude Code") -> str:
    tool_input = ask.tool_input
    command, path = _permission_detail(tool_input)
    if command is not None:
        body = "```text\n" + command[:1500] + "\n```"
    elif path is not None:
        body = "`" + (display_path(path, cwd) or path) + "`"
    else:
        body = "```text\n" + json.dumps(dict(tool_input), ensure_ascii=False)[:1500] + "\n```"
    head = tr("🔐 **{agent} 请求权限：{tool}**", agent=agent, tool=ask.tool_name)
    if ask.description and ask.description != ask.tool_name:
        head += f" · {ask.description[:200]}"
    rules = ask.rule_names()
    if rules:
        tail = tr("回复 `允许`、`永久允许`（本项目以后不再问 {rules}）或 `拒绝`；拒绝后面可以接一句话，告诉它为什么、该怎么做。{minutes} 分钟没回复按拒绝处理。",
                  rules=tr("、").join(f"`{rule}`" for rule in rules), minutes=int(PERMISSION_TIMEOUT_SECONDS // 60))
    else:
        tail = tr("回复 `允许` 或 `拒绝`；拒绝后面可以接一句话，告诉它为什么、该怎么做。{minutes} 分钟没回复按拒绝处理。",
                  minutes=int(PERMISSION_TIMEOUT_SECONDS // 60))
    if waiting:
        tail += tr("前面还有 {count} 个在等，回复按先后顺序处理。", count=waiting)
    return f"{head}\n{body}\n*{tail}*"


def answer_text(text: str, options: tuple[str, ...]) -> str:
    number = text.strip()
    if re.fullmatch(r"[0-9]{1,3}", number) and 1 <= int(number) <= len(options):
        return f"{int(number)} ({options[int(number) - 1]})"
    return text


def _spelling(value: str, entry: ModelInfo) -> str:
    if entry.resolved and value.lower() == entry.resolved.lower():
        return entry.resolved
    return entry.value


def _family_hint(backend: str, catalogue: list[ModelInfo]) -> str:
    if backend == "claude":
        return tr("也可以只写 `fable` / `opus` / `sonnet` / `haiku`，取该系列最新一代。")
    words = family_words(catalogue) if backend == "codex" else []
    return tr("也可以只写 {words}，取该系列最新一代。", words=" / ".join(f"`{word}`" for word in words)) if words else ""


def _same_model(expected: str, actual: str) -> bool:
    left, right = (name.split("[", 1)[0].strip().lower() for name in (expected, actual))
    if left == right:
        return True
    if "-" not in left or "-" not in right:
        alias, full = (left, right) if "-" not in left else (right, left)
        return alias in full
    return False


def _same_model_on(backend: str, expected: str, actual: str) -> bool:
    if backend == "antigravity":
        expected, actual = agy_base(expected), agy_base(actual)
    return _same_model(expected, actual)


_money = keepalive.money


def _remember_bucket_names(runner: Any, windows: dict[str, dict[str, Any]]) -> None:
    status = getattr(runner, "last_status", None)
    if not isinstance(status, dict):
        return
    names = status.get("labels")
    if not isinstance(names, dict):
        names = status["labels"] = {}
    for name, info in windows.items():
        if isinstance(info, dict) and info.get("label"):
            names[name] = {"label": str(info["label"]), "group": str(info.get("group") or "")}


UNREADABLE_HISTORY = N_(
    "⚠️ 这个会话的历史里有一个文件或一段录音，模型打不开。它会随每一轮重新发给模型，所以在这个会话里接着发什么，都会同样失败。"
    "Antigravity 的会话不能用 `/rewind` 或 `/fork` 回到那条消息之前，请新开一个会话（在新话题发 `/new antigravity [目录]`）。"
)


def _history_edit_refusal(backend: str) -> str | None:
    if backend == "antigravity":
        return tr('{agent} 不支持分叉、回退和文件恢复：它没有复制或截断会话的接口，也没有文件备份。',
                  agent=backend_label(backend))
    return None


def _runtime(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        try:
            loaded = json.loads(value)
        except ValueError:
            return {}
        return loaded if isinstance(loaded, dict) else {}
    return {}


def _retry_at(turn: dict[str, Any]) -> float | None:
    value = _runtime(turn.get("runtime")).get("retry_at")
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _newest(*stamps: Any) -> float | None:
    moments = [moment for moment in (epoch_of(stamp) for stamp in stamps) if moment is not None]
    return max(moments) if moments else None

