from __future__ import annotations

import json
import logging
import os
import queue
import re
import shlex
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence, TextIO

from .claude_runner import (
    _call_all,
    _reached,
    _watch_read,
    COMPACT_PROMPT,
    child_env,
    exited_by_itself,
    SIDE_QUESTION_SECONDS,
    SideAnswer,
    TaskItem,
    TurnCallbacks,
    TurnResult,
    TurnStatus_,
    _close_pipes,
    _end_group,
    _terminate,
    watch_commands,
    display_path,
    joined_error,
    plain_question,
    silent_exit_error,
    spawn_kwargs,
    TurnClocks,
    timeout_reason,
    TOTAL_LIMIT,
    turn_env,
)
from .model_catalog import ModelInfo, parse_codex_models
from .pricing import Pricing, add_counts, codex_turn
from .records import find_codex_rollout
from .shell_agents import ShellAgents
from . import extra_mcp
from . import i18n
from . import task_commands
from .i18n import N_, tr


log = logging.getLogger(__name__)

CLIENT_INFO = {"name": "coding_wand", "title": "Wand", "version": "0.1.0"}
SIDE_PROMPT = (
    "（旁问：这是一次性副本，问完就丢，不会进主线。只根据已有的上下文简短回答，"
    "不要调用工具、不要改文件、不要接着做主线的任务。）\n\n"
)
SIDE_PROMPT_EN = (
    "(Side question: this is a one-off copy, discarded afterwards, never part of the main line. Answer briefly "
    "from the context you already have; do not call tools, do not change files, do not carry on with the main task.)\n\n"
)


def side_prompt(language: str) -> str:
    return SIDE_PROMPT_EN if language == "en" else SIDE_PROMPT


REVIEW_COMMAND = "/review"


def review_target(text: str) -> dict[str, Any] | None:
    words = text.strip().split(None, 1)
    if not words or words[0].lower() != REVIEW_COMMAND:
        return None
    rest = words[1].strip() if len(words) > 1 else ""
    if not rest:
        return {"type": "uncommittedChanges"}
    head, value = (rest.split(None, 1) + [""])[:2]
    value = value.strip()
    if head.lower() in ("base", "commit"):
        if not value:
            return None
        if len(value.split()) == 1:
            return {"type": "baseBranch", "branch": value} if head.lower() == "base" else {"type": "commit", "sha": value}
    return {"type": "custom", "instructions": rest}


PLAN_STATUS = {"pending": "pending", "inProgress": "in_progress", "in_progress": "in_progress", "completed": "completed"}
STOP_GRACE_SECONDS = 10.0


class RpcError(RuntimeError):
    pass


class _AppServer:

    def __init__(self, args: list[str], *, cwd: str, env: dict[str, str], raw: TextIO | None = None) -> None:
        self.process = subprocess.Popen(
            args,
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            **spawn_kwargs(),
        )
        watch_commands(self.process)
        self._raw = raw
        self._lock = threading.Lock()
        self._next_id = 1
        self._pending: dict[int, queue.Queue[dict[str, Any]]] = {}
        self.events: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self.stderr_tail: list[str] = []
        self.output_ended = False
        self._abandoned = False
        threading.Thread(target=self._read, daemon=True, name="codex-reader").start()
        threading.Thread(target=self._drain_stderr, daemon=True, name="codex-stderr").start()

    def _read(self) -> None:
        assert self.process.stdout is not None
        try:
            for line in self.process.stdout:
                if self._abandoned:
                    continue
                if self._raw is not None:
                    self._raw.write(line)
                    self._raw.flush()
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                message_id = message.get("id")
                if isinstance(message_id, int) and "method" not in message:
                    with self._lock:
                        waiter = self._pending.pop(message_id, None)
                    if waiter is not None:
                        waiter.put(message)
                        continue
                self.events.put(message)
        except (OSError, ValueError):
            pass
        finally:
            self.output_ended = True
            with self._lock:
                pending = list(self._pending.items())
                self._pending.clear()
            for _request_id, waiter in pending:
                waiter.put({"error": {"code": -32000, "message": "app-server exited"}})
            self.events.put(None)

    def _drain_stderr(self) -> None:
        assert self.process.stderr is not None
        try:
            for chunk in self.process.stderr:
                self.stderr_tail.append(chunk)
                if len(self.stderr_tail) > 200:
                    del self.stderr_tail[0]
        except (OSError, ValueError):
            pass

    def _write(self, payload: dict[str, Any]) -> None:
        stdin = self.process.stdin
        if stdin is None:
            raise RpcError("app-server stdin is closed")
        try:
            with self._lock:
                stdin.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
                stdin.flush()
        except (OSError, ValueError) as exc:
            raise RpcError(f"app-server stdin: {exc}") from exc

    def notify(self, method: str, params: dict[str, Any] | None) -> None:
        self._write({"method": method, "params": params if params is not None else {}})

    def request(self, method: str, params: dict[str, Any] | None, timeout: float = 30.0) -> dict[str, Any]:
        with self._lock:
            request_id = self._next_id
            self._next_id += 1
            waiter: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
            self._pending[request_id] = waiter
        try:
            self._write({"method": method, "id": request_id, "params": params})
        except RpcError:
            with self._lock:
                self._pending.pop(request_id, None)
            raise
        try:
            response = waiter.get(timeout=timeout)
        except queue.Empty:
            with self._lock:
                self._pending.pop(request_id, None)
            raise RpcError(f"{method}: no response within {int(timeout)}s") from None
        error = response.get("error")
        if error is not None:
            detail = error.get("message") if isinstance(error, dict) else str(error)
            raise RpcError(f"{method}: {detail}")
        result = response.get("result")
        return result if isinstance(result, dict) else {}

    def respond_error(self, request_id: Any, message: str) -> None:
        self._write({"id": request_id, "error": {"code": -32601, "message": message}})

    def respond(self, request_id: Any, result: dict[str, Any]) -> None:
        self._write({"id": request_id, "result": result})

    def initialize(self) -> dict[str, Any]:
        result = self.request("initialize", {"clientInfo": CLIENT_INFO, "capabilities": {"experimentalApi": True}})
        self.notify("initialized", {})
        return result

    def close(self) -> None:
        try:
            if self.process.stdin is not None:
                self.process.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            _terminate(self.process)
        else:
            _end_group(self.process)
        self._abandoned = True
        _close_pipes(self.process)


def note_codex_usage(threads: dict[str, list[dict[str, Any]]], params: dict[str, Any], thread_id: str, turn_id: str) -> None:
    raw = params.get("tokenUsage")
    other = params.get("threadId")
    if not isinstance(raw, dict) or not isinstance(raw.get("total"), dict) or not isinstance(other, str):
        return
    total = raw["total"]
    last = raw.get("last") if isinstance(raw.get("last"), dict) else {}
    entry = threads.get(other)
    if entry is not None:
        entry[2] = total
        return
    turn = params.get("turnId")
    if other == thread_id and isinstance(turn, str) and turn != turn_id:
        threads[other] = [total, {}, total]
    else:
        threads[other] = [total, last, total]


def plain_answers(params: Mapping[str, Any], language: str) -> dict[str, Any] | None:
    raw = params.get("questions")
    if not isinstance(raw, list) or not raw:
        return None
    ids: list[str] = []
    secret = False
    for item in raw:
        if not isinstance(item, Mapping) or not isinstance(item.get("id"), str) or not item["id"]:
            return None
        ids.append(item["id"])
        secret = secret or item.get("isSecret") is True
    note = plain_question(language, secret=secret)
    return {"answers": {key: {"answers": [note]} for key in ids}}


def _belongs_to(params: dict[str, Any], thread_id: str, turn_id: str) -> bool:
    other_thread = params.get("threadId")
    if isinstance(other_thread, str) and other_thread != thread_id:
        return False
    if not turn_id:
        return True
    turn = params.get("turn")
    named = params.get("turnId") if "turnId" in params else (turn.get("id") if isinstance(turn, dict) else None)
    return not (isinstance(named, str) and named != turn_id)


def _params(event: dict[str, Any]) -> dict[str, Any]:
    params = event.get("params")
    return params if isinstance(params, dict) else {}


def _item(event: dict[str, Any]) -> dict[str, Any] | None:
    item = _params(event).get("item")
    return item if isinstance(item, dict) else None


def item_activity(event: dict[str, Any], cwd: str) -> str | None:
    if event.get("method") != "item/started":
        return None
    item = _item(event)
    if item is None:
        return None
    kind = item.get("type")
    if kind in {"agentMessage", "reasoning", "userMessage", "plan"}:
        return None
    if kind == "commandExecution":
        command = item.get("command")
        text = " ".join(command) if isinstance(command, list) else str(command or "")
        text = " ".join(text.split())[:160]
        return f"**Command** · {text or tr('正在执行命令')}"
    if kind == "fileChange":
        changes = item.get("changes")
        names = []
        if isinstance(changes, list):
            for change in changes[:3]:
                path = change.get("path") if isinstance(change, dict) else None
                shown = display_path(path, cwd)
                if shown:
                    names.append(f"`{shown}`")
        return "**File change** · " + (tr('正在修改 {p1}', p1=tr('、').join(names)) if names else tr("正在修改文件"))
    if kind == "webSearch":
        query = item.get("query")
        return f"**Web search** · {str(query)[:160]}" if isinstance(query, str) and query.strip() else tr("**Web search** · 正在搜索网页")
    if kind == "contextCompaction":
        return tr("**Compact** · 正在压缩上下文")
    if kind == "enteredReviewMode":
        what = " ".join(str(item.get("review") or "").split())[:160]
        return f"**Review** · {what}" if what else tr("**Review** · 正在审查")
    if kind == "exitedReviewMode":
        return None
    if kind in {"mcpToolCall", "dynamicToolCall"}:
        return tr("**Tool** · 正在调用工具")
    if kind == "imageGeneration":
        return tr("**Image** · 正在生成图片")
    return tr('**{p1}** · 正在执行', p1=str(kind)[:40])


def note_shell_call(agents: ShellAgents, event: dict[str, Any]) -> None:
    method = event.get("method")
    item = _item(event)
    if item is None or item.get("type") != "commandExecution" or not isinstance(item.get("id"), str):
        return
    if method == "item/started":
        agents.call(item["id"], shell_script(item.get("command")))
    elif method == "item/completed":
        if item.get("status") == "declined":
            agents.denied(item["id"])
        else:
            agents.result(item["id"])


def says(item: Mapping[str, Any] | None) -> bool:
    if not isinstance(item, Mapping) or item.get("type") != "commandExecution":
        return False
    return task_commands.says(shell_script(item.get("command")))


def says_among_others(item: Mapping[str, Any] | None) -> bool:
    if not isinstance(item, Mapping) or item.get("type") != "commandExecution":
        return False
    script = shell_script(item.get("command"))
    return task_commands.speaks(script) and not task_commands.says(script)


_SHELLS = frozenset({"sh", "bash", "zsh", "dash"})


def shell_script(command: Any) -> Any:
    words = command
    if isinstance(command, str):
        try:
            words = shlex.split(command)
        except ValueError:
            return command
    if (isinstance(words, list) and len(words) == 3 and all(isinstance(word, str) for word in words)
            and words[0].rsplit("/", 1)[-1] in _SHELLS and words[1] in ("-lc", "-c")):
        return words[2]
    return " ".join(map(str, command)) if isinstance(command, list) else command


def agent_text(event: dict[str, Any]) -> tuple[str, str | None] | None:
    if event.get("method") != "item/completed":
        return None
    item = _item(event)
    if item is None or item.get("type") != "agentMessage":
        return None
    text = item.get("text")
    if not isinstance(text, str) or not text.strip():
        return None
    phase = item.get("phase")
    return text.strip(), phase if isinstance(phase, str) else None


def _effort_of(record: dict[str, Any]) -> str | None:
    for key in ("effort", "reasoningEffort"):
        if isinstance(record.get(key), str) and record[key]:
            return record[key]
    return None


def async_message(event: dict[str, Any]) -> tuple[str, tuple[tuple[str, tuple[str, ...]], ...]] | None:
    if event.get("method") != "item/completed":
        return None
    item = _item(event)
    if item is None or item.get("type") != "agentMessage" or item.get("delivery") != "async":
        return None
    questions = []
    for question in item.get("questions") or ():
        if not isinstance(question, dict) or not isinstance(question.get("title"), str) or not question["title"].strip():
            continue
        options = question.get("options") if isinstance(question.get("options"), list) else ()
        questions.append((question["title"].strip(), tuple(str(o).strip() for o in options if str(o).strip())))
    text = item.get("text") if isinstance(item.get("text"), str) else ""
    if not text.strip() and not questions:
        return None
    return text.strip(), tuple(questions)


def added_files(event: dict[str, Any], cwd: str, kind_wanted: str = "add") -> list[str]:
    if event.get("method") != "item/completed":
        return []
    item = _item(event)
    if item is None:
        return []
    paths: list[str] = []
    if item.get("type") == "fileChange" and isinstance(item.get("changes"), list):
        for change in item["changes"]:
            if not isinstance(change, dict):
                continue
            kind = change.get("kind")
            kind_type = kind.get("type") if isinstance(kind, dict) else kind
            path = change.get("path")
            if kind_type == kind_wanted and isinstance(path, str) and path.strip():
                paths.append(path)
    if kind_wanted == "add" and item.get("type") == "imageGeneration" and isinstance(item.get("savedPath"), str):
        if not item.get("failure") and item.get("status", "completed") == "completed":
            paths.append(item["savedPath"])
    return [p if os.path.isabs(p) else os.path.join(cwd, p) for p in paths]


RESUME_OPTIONS = {"excludeTurns": True}


def token_usage(event: dict[str, Any]) -> tuple[int | None, int | None] | None:
    if event.get("method") != "thread/tokenUsage/updated":
        return None
    usage = _params(event).get("tokenUsage")
    if not isinstance(usage, dict):
        return None
    last = usage.get("last")
    used = last.get("totalTokens") if isinstance(last, dict) else None
    window = usage.get("modelContextWindow")
    return (
        used if isinstance(used, int) and used >= 0 else None,
        window if isinstance(window, int) and window > 0 else None,
    )


def cache_usage(event: dict[str, Any]) -> tuple[int, int | None, int | None] | None:
    if event.get("method") != "thread/tokenUsage/updated":
        return None
    usage = _params(event).get("tokenUsage")
    last = usage.get("last") if isinstance(usage, dict) else None
    if not isinstance(last, dict):
        return None
    cached = last.get("cachedInputTokens")
    if not isinstance(cached, int) or cached < 0:
        return None
    written = last.get("cacheWriteInputTokens")
    total = last.get("inputTokens")
    return (
        cached,
        written if isinstance(written, int) and written > 0 else None,
        total if isinstance(total, int) and total > 0 else None,
    )


def plan_items(event: dict[str, Any]) -> tuple[TaskItem, ...] | None:
    if event.get("method") != "turn/plan/updated":
        return None
    plan = _params(event).get("plan")
    if not isinstance(plan, list):
        return None
    items = []
    for index, step in enumerate(plan):
        if not isinstance(step, dict):
            continue
        text = step.get("step")
        if not isinstance(text, str) or not text.strip():
            continue
        items.append(TaskItem(task_id=str(index), content=text.strip(), status=PLAN_STATUS.get(str(step.get("status")), "pending")))
    return tuple(items)


def rate_limit_windows(payload: Any) -> dict[str, dict[str, Any]]:
    limits = payload.get("rateLimits") if isinstance(payload, dict) else None
    if not isinstance(limits, dict):
        return {}
    windows: dict[str, dict[str, Any]] = {}
    for key in ("primary", "secondary"):
        window = limits.get(key)
        if not isinstance(window, dict) or not isinstance(window.get("usedPercent"), (int, float)):
            continue
        minutes = window.get("windowDurationMins")
        if minutes == 300:
            name = "codex_5h"
        elif minutes == 10080:
            name = "codex_7d"
        else:
            name = f"codex_{minutes}m" if isinstance(minutes, int) else f"codex_{key}"
        windows[name] = {"utilization": float(window["usedPercent"]) / 100.0, "resetsAt": window.get("resetsAt")}
    return windows


def is_rate_limited(payload: Any) -> bool:
    limits = payload.get("rateLimits") if isinstance(payload, dict) else None
    if not isinstance(limits, dict):
        return False
    if limits.get("rateLimitReachedType"):
        return True
    if payload.get("ordinaryUsageAllowed") is False:
        return True
    return any(
        isinstance(window, dict) and isinstance(window.get("usedPercent"), (int, float))
        and float(window["usedPercent"]) >= 100
        for window in (limits.get("primary"), limits.get("secondary"))
    )


def account_status(payload: Any) -> dict[str, Any]:
    limits = payload.get("rateLimits") if isinstance(payload, dict) else None
    if not isinstance(limits, dict):
        return {}
    credits = limits.get("credits") if isinstance(limits.get("credits"), dict) else {}
    vouchers = payload.get("rateLimitResetCredits")
    details = vouchers.get("credits") if isinstance(vouchers, dict) else None
    available = [
        item for item in (details or [])
        if isinstance(item, dict) and item.get("status") == "available"
    ]
    count = vouchers.get("availableCount") if isinstance(vouchers, dict) else None
    balance = credits.get("balance")
    monthly = limits.get("individualLimit") if isinstance(limits.get("individualLimit"), dict) else {}

    def number(value: Any) -> float | None:
        try:
            return float(value) if value is not None and value != "" else None
        except (TypeError, ValueError):
            return None

    allowed = payload.get("ordinaryUsageAllowed")
    return {
        "plan": limits.get("planType"),
        "reached": limits.get("rateLimitReachedType"),
        "ordinary_usage_allowed": allowed if isinstance(allowed, bool) else None,
        "monthly_used": number(monthly.get("used")),
        "monthly_limit": number(monthly.get("limit")),
        "monthly_remaining_percent": number(monthly.get("remainingPercent")),
        "monthly_resets_at": monthly.get("resetsAt") if isinstance(monthly.get("resetsAt"), int) else None,
        "spend_control_reached": bool(limits.get("spendControlReached")),
        "credits_unlimited": bool(credits.get("unlimited")),
        "credits_balance": balance if isinstance(balance, (int, float)) else None,
        "reset_credits": count if isinstance(count, int) else len(available),
        "reset_credit_expiries": sorted(
            item["expiresAt"] for item in available if isinstance(item.get("expiresAt"), int)
        ),
        "reset_credits_are_full": bool(available)
        and all(item.get("resetType") == "codexRateLimits" for item in available),
    }


_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
BUSY_THREAD_HINT = N_(
    "该 Codex 线程正被另一个 Codex 进程占用（通常是 VS Code 里正打开着它）。"
    "重载 VS Code 窗口后重发任务；不方便的话在本话题发 `/fork`，从最新回合分叉出新线程继续。"
)


def friendly_error(text: str | None) -> str | None:
    if not text:
        return text
    text = _ANSI.sub("", text)
    if "already has an active writer" in text:
        text = tr(BUSY_THREAD_HINT) + "\n\n" + text
    return text


def turn_error(event: dict[str, Any]) -> str | None:
    turn = _params(event).get("turn")
    if not isinstance(turn, dict) or turn.get("status") == "completed":
        return None
    error = turn.get("error")
    if isinstance(error, dict) and isinstance(error.get("message"), str) and error["message"].strip():
        return error["message"].strip()
    if isinstance(error, str) and error.strip():
        return error.strip()
    return None


def mcp_overrides(key: Path | None) -> list[str]:
    mcp = extra_mcp.declaration(key)
    if mcp is None:
        return []
    prefix = f"mcp_servers.{extra_mcp.server_name()}"
    env = "{" + ", ".join(f"{key} = {json.dumps(value)}" for key, value in mcp["env"].items()) + "}"
    return ["-c", f"{prefix}.command={json.dumps(mcp['command'])}", "-c", f"{prefix}.args={json.dumps(mcp['args'])}",
            "-c", f"{prefix}.env={env}"]


def user_input(text: str, images: Sequence[str] = ()) -> list[dict[str, Any]]:
    return [{"type": "text", "text": text}, *({"type": "localImage", "path": path} for path in images)]


class CodexRunner:

    last_account = "codex"

    def __init__(
        self,
        *,
        codex_bin: str,
        codex_home: Path,
        logs_dir: Path,
        idle_timeout: float = 900.0,
        total_timeout: float = 12 * 3600.0,
        base_env: dict[str, str] | None = None,
        extra_mcp_key: Path | None = None,
        pricing: Pricing | None = None,
        every_effort: bool = False,
    ) -> None:
        self.codex_bin = codex_bin
        self.every_effort = every_effort
        self.extra_mcp_key = extra_mcp_key
        self.pricing = pricing
        self.codex_home = Path(codex_home)
        self.logs_dir = Path(logs_dir)
        self.idle_timeout = idle_timeout
        self.total_timeout = total_timeout
        self._base_env = dict(os.environ if base_env is None else base_env)
        self._lock = threading.RLock()
        self._servers: dict[str, _AppServer] = {}
        self._clocks = TurnClocks()
        self.last_status: dict[str, Any] = {}
        self._turns: dict[str, tuple[str, str]] = {}
        self._interrupt_ids: dict[str, str] = {}
        self._stop_requested: set[str] = set()
        self._read_hooks: dict[str, list[tuple[int, Callable[[], None]]]] = {}
        self._read_count: dict[str, int] = {}
        self._steers: dict[str, int] = {}
        self._steer_locks: dict[str, threading.Lock] = {}


    def build_env(self) -> dict[str, str]:
        env = child_env(self._base_env)
        if "CODEX_HOME" in self._base_env:
            env["CODEX_HOME"] = self._base_env["CODEX_HOME"]
        return env

    def transcript_path(self, cli_session_id: str) -> Path | None:
        return find_codex_rollout(self.codex_home, cli_session_id)

    def _spawn(self, cwd: str, raw: TextIO | None = None, *, autocompact: int | None = None,
               extra_env: Mapping[str, str] | None = None) -> _AppServer:
        args = [self.codex_bin, "app-server", "--stdio", *mcp_overrides(self.extra_mcp_key)]
        if autocompact:
            args += ["-c", f"model_auto_compact_token_limit={int(autocompact)}"]
        return _AppServer(args, cwd=cwd, env=turn_env(self.build_env(), extra_env), raw=raw)


    def restart_clock(self, turn_id: str) -> None:
        self._clocks.restart(turn_id)

    def is_active(self, turn_id: str) -> bool:
        with self._lock:
            server = self._servers.get(turn_id)
        return server is not None and server.process.poll() is None

    def turn_started(self, turn_id: str) -> bool:
        with self._lock:
            ids = self._turns.get(turn_id)
        return bool(ids and ids[1])

    def send_input(
        self, turn_id: str, text: str, images: Sequence[str] = (), on_read: Callable[[], None] | None = None,
        *, nudge: bool = False,
    ) -> bool:
        with self._lock:
            server = self._servers.get(turn_id)
            ids = self._turns.get(turn_id)
            stopping = turn_id in self._stop_requested
            steer_lock = self._steer_locks.setdefault(turn_id, threading.Lock()) if server is not None else None
        if server is None or steer_lock is None or not ids or not ids[1] or stopping or server.process.poll() is not None:
            return False
        thread_id, codex_turn_id = ids
        with steer_lock:
            try:
                result = server.request(
                    "turn/steer",
                    {"threadId": thread_id, "expectedTurnId": codex_turn_id, "input": user_input(text, images)},
                    timeout=10.0,
                )
            except RpcError as exc:
                log.warning("turn %s: steer rejected: %s", turn_id, exc)
                return False
            accepted = result.get("turnId") in (None, codex_turn_id)
            if accepted:
                with self._lock:
                    self._steers[turn_id] = self._steers.get(turn_id, 0) + 1
                    if on_read is not None:
                        _watch_read(self._read_hooks, self._read_count, turn_id, self._steers[turn_id] + 1, on_read)
        return accepted

    def stop(self, turn_id: str) -> bool:
        with self._lock:
            server = self._servers.get(turn_id)
            ids = self._turns.get(turn_id)
        if server is None or server.process.poll() is not None:
            return False
        with self._lock:
            self._stop_requested.add(turn_id)
            inner = self._interrupt_ids.get(turn_id)
        if ids is not None and ids[1]:
            thread_id, codex_turn_id = ids[0], inner or ids[1]
            try:
                server.request("turn/interrupt", {"threadId": thread_id, "turnId": codex_turn_id}, timeout=5.0)
            except RpcError as exc:
                log.info("turn %s: interrupt failed (%s); terminating", turn_id, exc)
            else:
                threading.Thread(target=self._force_stop, args=(server.process,), daemon=True,
                                 name=f"stop-{turn_id[:8]}").start()
                return True
        _terminate(server.process)
        return True

    @staticmethod
    def _force_stop(process: subprocess.Popen[str]) -> None:
        try:
            process.wait(timeout=STOP_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            _terminate(process)

    def stop_all(self) -> int:
        with self._lock:
            turn_ids = list(self._servers)
        return sum(1 for turn_id in turn_ids if self.stop(turn_id))


    def run_turn(
        self,
        *,
        turn_id: str,
        cwd: str,
        prompt: str,
        cli_session_id: str | None,
        display_name: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        callbacks: TurnCallbacks | None = None,
        images: Sequence[str] = (),
        autocompact: int | None = None,
        extra_env: Mapping[str, str] | None = None,
        review: bool = False,
    ) -> TurnResult:
        callbacks = callbacks or TurnCallbacks()
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        raw_path = self.logs_dir / f"{turn_id}.jsonl"
        compacting = prompt.strip() == COMPACT_PROMPT
        target = review_target(prompt) if review else None
        review_text: str | None = None
        review_returned: str | None = None
        thread_id = cli_session_id
        actual_model: str | None = None
        observed_effort: str | None = None
        final_text: str | None = None
        last_text: str | None = None
        commentary: str | None = None
        steps_at_end: set[str] = set()
        errors: list[str] = []
        written: list[str] = []
        edited: list[str] = []
        compactions_seen: set[str] = set()
        auto_compactions = 0
        context_used: int | None = None
        context_window: int | None = None
        cache: tuple[int, int | None, int | None] | None = None
        usage_threads: dict[str, list[dict[str, Any]]] = {}
        rate_limits: dict[str, dict[str, Any]] | None = None
        completed = False
        interrupted = False
        failure: str | None = None
        server: _AppServer | None = None
        ended_alone = False
        answered = False
        codex_turn_id = ""
        status_snapshot = TurnStatus_()
        shell = ShellAgents()

        def report_status() -> None:
            nonlocal status_snapshot
            if not callbacks.on_status:
                return
            current = TurnStatus_(
                requested_model=model, actual_model=actual_model,
                requested_permission_mode="never", permission_mode="never",
                thinking=True, context_used_tokens=context_used, context_window_tokens=context_window,
                shell_agents=shell.summary(),
            )
            if current != status_snapshot:
                status_snapshot = current
                callbacks.on_status(current)

        try:
            with raw_path.open("w", encoding="utf-8") as raw:
                server = self._spawn(cwd, raw, autocompact=autocompact, extra_env=extra_env)
                with self._lock:
                    self._servers[turn_id] = server
                if callbacks.on_started:
                    callbacks.on_started(server.process.pid)
                server.initialize()
                answered = True
                base = {"cwd": cwd, "approvalPolicy": "never", "sandbox": "danger-full-access"}
                if model:
                    base["model"] = model
                if thread_id:
                    opened = server.request(
                        "thread/resume", {"threadId": thread_id, **base, **RESUME_OPTIONS}, timeout=60.0
                    )
                else:
                    opened = server.request("thread/start", base, timeout=60.0)
                thread = opened.get("thread") if isinstance(opened.get("thread"), dict) else {}
                thread_id = thread.get("id") if isinstance(thread.get("id"), str) else thread_id
                if not thread_id:
                    raise RpcError("app-server did not return a thread id")
                actual_model = opened.get("model") if isinstance(opened.get("model"), str) else thread.get("model")
                if isinstance(_effort_of(opened), str):
                    observed_effort = _effort_of(opened)
                if display_name and not cli_session_id:
                    try:
                        server.request("thread/name/set", {"threadId": thread_id, "name": display_name[:120]}, timeout=10.0)
                    except RpcError as exc:
                        log.info("turn %s: could not name thread: %s", turn_id, exc)
                report_status()

                if compacting:
                    server.request("thread/compact/start", {"threadId": thread_id}, timeout=30.0)
                    codex_turn_id = ""
                elif review:
                    if target is None:
                        raise RpcError(tr("`{text}` 不是 Codex 审查认得的目标。", text=prompt.strip()[:200]))
                    started = server.request("review/start", {"threadId": thread_id, "target": target}, timeout=60.0)
                    turn = started.get("turn") if isinstance(started.get("turn"), dict) else {}
                    codex_turn_id = str(turn.get("id") or "")
                    if codex_turn_id and callbacks.on_native_turn:
                        callbacks.on_native_turn(codex_turn_id)
                else:
                    params: dict[str, Any] = {"threadId": thread_id, "input": user_input(prompt, images)}
                    if model:
                        params["model"] = model
                    if effort:
                        params["effort"] = effort
                    started = server.request("turn/start", params, timeout=60.0)
                    turn = started.get("turn") if isinstance(started.get("turn"), dict) else {}
                    codex_turn_id = str(turn.get("id") or "")
                with self._lock:
                    self._turns[turn_id] = (thread_id, codex_turn_id)

                clock = self._clocks.start(turn_id, self.total_timeout)
                idle_limit = None if effort == "persistent" else self.idle_timeout
                pending_progress: str | None = None
                while True:
                    remaining = clock.remaining()
                    if remaining <= 0:
                        raise TimeoutError(TOTAL_LIMIT)
                    try:
                        event = server.events.get(timeout=remaining if idle_limit is None else min(idle_limit, remaining))
                    except queue.Empty:
                        if idle_limit is None or remaining < idle_limit:
                            continue
                        raise TimeoutError(f"no output from Codex for {int(idle_limit)} seconds") from None
                    if event is None:
                        failure = failure or "Codex app-server exited unexpectedly"
                        break
                    method = event.get("method")
                    if isinstance(event.get("id"), (int, str)) and method:
                        asking = _params(event)
                        answer = (plain_answers(asking, i18n.current())
                                  if method == "item/tool/requestUserInput" and asking.get("threadId") == thread_id
                                  and _belongs_to(asking, thread_id, codex_turn_id) else None)
                        if answer is not None:
                            server.respond(event["id"], answer)
                        else:
                            server.respond_error(event["id"], "not supported by coding-wand")
                        continue
                    params = _params(event)
                    if method == "thread/tokenUsage/updated":
                        note_codex_usage(usage_threads, params, thread_id, codex_turn_id)
                    if review and method == "turn/started" and params.get("threadId") == thread_id:
                        inner = params.get("turn") if isinstance(params.get("turn"), dict) else {}
                        if (isinstance(inner.get("id"), str) and inner["id"] != codex_turn_id
                                and inner.get("rootTurnId") == codex_turn_id and codex_turn_id):
                            with self._lock:
                                self._interrupt_ids[turn_id] = inner["id"]
                    if not _belongs_to(params, thread_id, codex_turn_id):
                        continue
                    if method == "turn/started":
                        turn = params.get("turn")
                        if isinstance(turn, dict) and isinstance(turn.get("id"), str) and not codex_turn_id:
                            codex_turn_id = turn["id"]
                            with self._lock:
                                self._turns[turn_id] = (thread_id, codex_turn_id)
                    if method == "item/started" and (_item(event) or {}).get("type") == "userMessage":
                        with self._lock:
                            due = _reached(self._read_hooks, self._read_count, turn_id,
                                           self._read_count.get(turn_id, 0) + 1)
                        if commentary and callbacks.on_progress:
                            callbacks.on_progress(commentary)
                        commentary = None
                        if pending_progress and callbacks.on_progress:
                            callbacks.on_progress(pending_progress)
                            pending_progress = None
                        _call_all(due, turn_id)
                    if method == "error":
                        message = params.get("message") or params.get("error")
                        if isinstance(message, dict):
                            message = message.get("message")
                        if params.get("willRetry") is True:
                            log.info("turn %s: codex retrying (%s)", turn_id, message)
                        elif isinstance(message, str) and message.strip() and message.strip() not in errors:
                            errors.append(message.strip())
                    if method == "thread/settings/updated":
                        settings = params.get("threadSettings")
                        if isinstance(settings, dict):
                            if isinstance(settings.get("model"), str):
                                actual_model = settings["model"]
                            if isinstance(_effort_of(settings), str):
                                observed_effort = _effort_of(settings)
                    if method == "account/rateLimits/updated":
                        windows = rate_limit_windows(params)
                        if windows:
                            rate_limits = windows
                    usage = token_usage(event)
                    if usage:
                        used, window = usage
                        context_used = used if used is not None else context_used
                        context_window = window if window is not None else context_window
                    if cache is None:
                        cache = cache_usage(event)
                    note_shell_call(shell, event)
                    report_status()
                    asked = async_message(event)
                    text = None if asked else agent_text(event)
                    started = _item(event) if method == "item/started" else None
                    aside = (callbacks.on_aside or callbacks.on_progress) if says(started) else callbacks.on_progress
                    if commentary and (asked or text or started is not None or method == "turn/completed"):
                        if aside:
                            aside(commentary)
                        commentary = None
                    if asked:
                        if callbacks.on_ask:
                            callbacks.on_ask(*asked)
                    if text:
                        content, phase = text
                        if phase == "commentary":
                            commentary = content
                        elif phase is None and pending_progress:
                            if callbacks.on_progress:
                                callbacks.on_progress(content)
                        if phase != "commentary":
                            last_text = content
                            pending_progress = content
                    if review and method == "item/completed":
                        finished = _item(event) or {}
                        if finished.get("type") == "exitedReviewMode":
                            if isinstance(finished.get("review"), str):
                                review_text = finished["review"].strip() or None
                                review_returned = "text" if review_text else "empty"
                            else:
                                review_returned = "other"
                    if started is not None and started.get("type") == "contextCompaction" and not compacting:
                        item_id = started.get("id")
                        if not (isinstance(item_id, str) and item_id in compactions_seen):
                            if isinstance(item_id, str):
                                compactions_seen.add(item_id)
                            auto_compactions += 1
                    activity = item_activity(event, cwd)
                    if activity:
                        if pending_progress and aside:
                            aside(pending_progress)
                            pending_progress = None
                        if says_among_others(started) and isinstance((started or {}).get("id"), str):
                            steps_at_end.add(started["id"])
                        elif callbacks.on_step and (started or {}).get("type") != "contextCompaction" and not says(started):
                            callbacks.on_step()
                        if callbacks.on_activity:
                            callbacks.on_activity(activity)
                    ended = (_item(event) or {}).get("id") if method == "item/completed" and steps_at_end else None
                    if isinstance(ended, str) and ended in steps_at_end:
                        steps_at_end.discard(ended)
                        if callbacks.on_step:
                            callbacks.on_step()
                    tasks = plan_items(event)
                    if tasks is not None and callbacks.on_tasks:
                        callbacks.on_tasks(tasks)
                    for path in added_files(event, cwd):
                        if path not in written:
                            written.append(path)
                    for path in added_files(event, cwd, "update"):
                        if path not in edited:
                            edited.append(path)
                    if method == "thread/compacted" and compacting:
                        completed = True
                        break
                    if method == "turn/completed":
                        turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
                        status = turn.get("status")
                        if status == "interrupted":
                            interrupted = True
                        error = turn_error(event)
                        if error and error not in errors:
                            errors.append(error)
                        with self._lock:
                            stopping = turn_id in self._stop_requested
                        if status and status not in ("completed", "interrupted") and not errors and not stopping:
                            errors.append(tr("Codex 结束了这一轮，但没有报告成功（状态：{status}），也没有给出原因。",
                                             status=status))
                        completed = True
                        final_text = last_text
                        if review and (status == "interrupted" or stopping):
                            final_text = None
                        elif review:
                            final_text = review_text or last_text
                            if review_text is None and not errors:
                                errors.append(
                                    tr("Codex 的审查结束了，但交回的审查结果是空的。") if review_returned == "empty"
                                    else tr("Codex 的审查结束了，但交回的审查结果不是文字。") if review_returned == "other"
                                    else tr("Codex 的审查结束了，但没有交回审查结果（没有收到 exitedReviewMode）。"))
                        break
        except TimeoutError as exc:
            failure = timeout_reason(exc, self.total_timeout)
        except Exception as exc:
            failure = f"{type(exc).__name__}: {exc}"
        finally:
            if server is not None:
                ended_alone = not completed and exited_by_itself(server.process, server.output_ended)
                server.close()
            self._clocks.end(turn_id)
            with self._lock:
                self._servers.pop(turn_id, None)
                self._turns.pop(turn_id, None)
                self._interrupt_ids.pop(turn_id, None)
                stop_requested = turn_id in self._stop_requested
                self._stop_requested.discard(turn_id)
                for receipts in (self._read_hooks, self._read_count, self._steers, self._steer_locks):
                    receipts.pop(turn_id, None)

        if commentary and callbacks.on_progress:
            try:
                callbacks.on_progress(commentary)
            except Exception:
                log.exception("turn %s: could not show the last commentary", turn_id)

        stderr_text = "".join(server.stderr_tail).strip() if server is not None else ""
        stderr_text = "\n".join(
            line for line in stderr_text.splitlines() if "bubblewrap" not in line
        ).strip()
        if server is not None and ended_alone and not (errors or stderr_text or interrupted or stop_requested):
            silent = silent_exit_error("Codex", self.codex_bin, server.process.returncode, turn_id, started=answered)
            error_text = friendly_error(joined_error([silent], failure or ""))
        else:
            error_text = friendly_error(joined_error([failure, *errors], stderr_text))
        if interrupted or stop_requested:
            status: str = "interrupted"
        elif failure or errors or not completed:
            status = "failed"
        else:
            status = "done"
            error_text = None
        if compacting and status == "done":
            final_text = None
        local_cost: float | None = None
        if self.pricing is not None:
            counts = None
            for first_total, first_last, last_total in usage_threads.values():
                counts = add_counts(counts, codex_turn(first_total, first_last, last_total))
            if counts is not None and any(counts.values()):
                local_cost = self.pricing.cost(actual_model, **counts)
        return TurnResult(
            status=status,
            final_text=final_text,
            error=error_text,
            cli_session_id=thread_id,
            actual_model=actual_model,
            raw_log_path=str(raw_path),
            context_used_tokens=context_used,
            context_window_tokens=context_window,
            cost_usd=local_cost,
            cost_local=self.pricing is not None,
            written_files=tuple(written),
            changed_files=tuple(path for path in edited if path not in written),
            effort=observed_effort or effort,
            rate_limits=rate_limits,
            native_turn_id=codex_turn_id or None,
            account="codex",
            cache_read_tokens=cache[0] if cache else None,
            cache_write_tokens=cache[1] if cache else None,
            cache_input_tokens=cache[2] if cache else None,
            auto_compactions=auto_compactions,
        )

    def thread_model(self, thread_id: str, cwd: str, timeout: float = 60.0) -> str | None:
        server = self._spawn(cwd)
        try:
            server.initialize()
            opened = server.request(
                "thread/resume",
                {"threadId": thread_id, "cwd": cwd,
                 "approvalPolicy": "never", "sandbox": "danger-full-access", **RESUME_OPTIONS},
                timeout=timeout,
            )
        finally:
            server.close()
        thread = opened.get("thread") if isinstance(opened.get("thread"), dict) else {}
        model = opened.get("model") or thread.get("model")
        return model if isinstance(model, str) and model else None

    def set_thread_model(self, thread_id: str, cwd: str, model: str, timeout: float = 60.0) -> str:
        server = self._spawn(cwd)
        try:
            server.initialize()
            server.request(
                "thread/resume",
                {"threadId": thread_id, "cwd": cwd,
                 "approvalPolicy": "never", "sandbox": "danger-full-access", **RESUME_OPTIONS},
                timeout=timeout,
            )
            server.request("thread/settings/update", {"threadId": thread_id, "model": model}, timeout=timeout)
            read = server.request("thread/read", {"threadId": thread_id}, timeout=timeout)
        finally:
            server.close()
        thread = read.get("thread") if isinstance(read.get("thread"), dict) else {}
        now = read.get("model") or thread.get("model")
        if now != model:
            raise RpcError(f"thread/settings/update: thread still reports {now!r}, not {model!r}")
        return str(now)


    def _oneshot(self, method: str, params: dict[str, Any] | None, timeout: float = 30.0) -> dict[str, Any]:
        server = self._spawn(str(self.logs_dir if self.logs_dir.is_dir() else Path.home()))
        try:
            server.initialize()
            return server.request(method, params, timeout=timeout)
        finally:
            server.close()

    def read_rate_limits(self) -> dict[str, Any]:
        result = self._oneshot("account/rateLimits/read", None)
        self.last_status = account_status(result)
        return result

    def probe_usage(self) -> tuple[str | None, dict[str, dict[str, Any]]]:
        windows = rate_limit_windows(self.read_rate_limits())
        if not windows:
            raise RuntimeError("Codex returned no rate limit windows")
        return "codex", windows

    def list_models(self) -> list[ModelInfo]:
        catalogue: list[ModelInfo] = []
        cursor: str | None = None
        while True:
            params: dict[str, Any] = {"includeHidden": False}
            if cursor:
                params["cursor"] = cursor
            result = self._oneshot("model/list", params)
            data = result.get("data") if isinstance(result, dict) else None
            catalogue += parse_codex_models(data if isinstance(data, list) else (), every_level=self.every_effort)
            cursor = result.get("nextCursor") if isinstance(result, dict) else None
            if not isinstance(cursor, str) or not cursor:
                return catalogue

    def consume_reset_credit(self, idempotency_key: str, credit_id: str | None = None) -> str:
        params: dict[str, Any] = {"idempotencyKey": idempotency_key}
        if credit_id:
            params["creditId"] = credit_id
        result = self._oneshot("account/rateLimitResetCredit/consume", params)
        outcome = result.get("outcome") if isinstance(result, dict) else None
        return outcome if isinstance(outcome, str) else "unknown"

    def fork_thread(self, thread_id: str, cwd: str, name: str | None = None, *, before_turn: str | None = None) -> str:
        server = self._spawn(cwd if Path(cwd).is_dir() else str(Path.home()))
        try:
            server.initialize()
            params: dict[str, Any] = {"threadId": thread_id, "cwd": cwd, "approvalPolicy": "never",
                                      "sandbox": "danger-full-access", "excludeTurns": True}
            if before_turn:
                params["beforeTurnId"] = before_turn
            result = server.request("thread/fork", params, timeout=60.0)
            thread = result.get("thread") if isinstance(result.get("thread"), dict) else {}
            new_id = thread.get("id")
            if not isinstance(new_id, str) or not new_id:
                raise RuntimeError("thread/fork returned no thread id")
            if name:
                server.request("thread/name/set", {"threadId": new_id, "name": name[:120]}, timeout=15.0)
            return new_id
        finally:
            server.close()

    def side_question(
        self, *, question: str, cli_session_id: str, cwd: str, turn_id: str | None = None,
        model: str | None = None, effort: str | None = None, timeout: float = SIDE_QUESTION_SECONDS,
    ) -> SideAnswer:
        server = self._spawn(cwd if Path(cwd).is_dir() else str(Path.home()))
        try:
            server.initialize()
            forked = server.request("thread/fork", {
                "threadId": cli_session_id, "cwd": cwd, "approvalPolicy": "never", "sandbox": "read-only",
                "ephemeral": True, "excludeTurns": True,
            }, timeout=60.0)
            thread = forked.get("thread") if isinstance(forked.get("thread"), dict) else {}
            side_id = thread.get("id")
            if not isinstance(side_id, str) or not side_id:
                return SideAnswer(None, "thread/fork returned no thread id")
            params: dict[str, Any] = {"threadId": side_id, "input": user_input(side_prompt(i18n.current()) + question)}
            if model:
                params["model"] = model
            if effort:
                params["effort"] = effort
            started = server.request("turn/start", params, timeout=60.0)
            turn = started.get("turn") if isinstance(started.get("turn"), dict) else {}
            side_turn = str(turn.get("id") or "")
            answer: str | None = None
            deadline = time.monotonic() + timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return SideAnswer(None, tr("{seconds} 秒内没有答复。", seconds=int(timeout)))
                try:
                    event = server.events.get(timeout=remaining)
                except queue.Empty:
                    continue
                if event is None:
                    return SideAnswer(None, "Codex app-server exited")
                if isinstance(event.get("id"), (int, str)) and event.get("method"):
                    server.respond_error(event["id"], "not supported by coding-wand")
                    continue
                params = _params(event)
                if not _belongs_to(params, side_id, side_turn):
                    continue
                text = agent_text(event)
                if text and text[1] != "commentary":
                    answer = text[0]
                if event.get("method") == "turn/completed":
                    return SideAnswer(answer) if answer else SideAnswer(None, turn_error(event) or tr("CLI 没有给出回答。"))
        except RpcError as exc:
            return SideAnswer(None, friendly_error(str(exc)))
        finally:
            server.close()

    def set_thread_name(self, thread_id: str, name: str) -> None:
        self._oneshot("thread/name/set", {"threadId": thread_id, "name": name[:120]}, timeout=15.0)

