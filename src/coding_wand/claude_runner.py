from __future__ import annotations

import json
import logging
import math
import os
import queue
import re
import shlex
import signal
import subprocess
import stat
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Literal, Sequence, TextIO

from .accounts import LOGIN, TOKEN_ENV, AccountTokenMissing
from .clock import epoch_of
from .context_view import CLAUDE_COMPACT_RESERVE
from .config import (
    CLAUDE_PERMISSION_MODES, DEFAULT_CLAUDE_ALLOWED_TOOLS, DEFAULT_CLAUDE_PERMISSION_MODE, DEFAULT_CLAUDE_SETTING_SOURCES,
)
from .model_catalog import ModelInfo, find as catalog_find, parse_claude_models
from .native_slash import entry as command_entry
from .pricing import Pricing, add_counts, anthropic_turn, merge_usage
from .records import find_transcript
from .shell_agents import ShellAgents, ShellAgentSummary
from .versions import CLAUDE_NO_AUTO_UPDATE
from . import extra_mcp
from . import i18n
from . import say_spool, task_commands
from .i18n import N_, tr


log = logging.getLogger(__name__)

ENTRYPOINT = "coding-wand"
CONSOLE_ENTRYPOINT = ENTRYPOINT + "-console"


def is_bot_entrypoint(value: Any) -> bool:
    return isinstance(value, str) and (value == ENTRYPOINT or value.startswith(ENTRYPOINT + "-"))


COMPACT_PROMPT = "/compact"
LOCAL_RESUME_COMMAND = "/usage"


def compact_prompt(instructions: str = "") -> str:
    instructions = instructions.strip()
    return f"{COMPACT_PROMPT} {instructions}" if instructions else COMPACT_PROMPT


def is_compaction(prompt: str) -> bool:
    words = prompt.split(None, 1)
    return bool(words) and words[0] == COMPACT_PROMPT
DEFAULT_ALLOWED_TOOLS = DEFAULT_CLAUDE_ALLOWED_TOOLS
DEFAULT_PERMISSION_MODE = DEFAULT_CLAUDE_PERMISSION_MODE
PERMISSION_MODES = CLAUDE_PERMISSION_MODES
MANUAL_ALLOWED_TOOLS = ("Read", "Glob", "Grep", "TodoWrite", "WebSearch", "WebFetch")
UNAVAILABLE_TOOLS = ("ScheduleWakeup", "CronCreate", "CronDelete", "CronList")
HOST_UNAVAILABLE_TOOLS = ("AskUserQuestion",)


def disallowed_tools(mode: str | None) -> tuple[str, ...]:
    return (*UNAVAILABLE_TOOLS, *(HOST_UNAVAILABLE_TOOLS if mode == "manual" else ()))
PERMISSION_TIMEOUT_SECONDS = 30 * 60.0
DENIED_BY_USER = "The user declined this action. Do not retry it as is; ask them or choose another way."
NOBODY_TO_ASK = "Nobody can approve actions in this run (a keepalive or compaction turn); do not use tools here."
NOBODY_ANSWERED = (
    f"The user did not answer this permission request within {int(PERMISSION_TIMEOUT_SECONDS // 60)} minutes, "
    "so it was declined. Carry on without it, or stop and ask them."
)

PLAIN_QUESTION = {
    "zh": "Bot 不显示结构化的问题，这个问题用户看不到。请在正文里另起一行、以 ❓ 开头直接问用户，"
          "先接着做不依赖答案的部分；用户的下一条消息就是回答。",
    "en": "The Bot does not show structured questions, so the user cannot see this one. Ask the user in "
          "plain text on a line of its own that begins with ❓, and go on with whatever does not depend on "
          "the answer; their next message is the answer.",
}
SECRET_QUESTION = {
    "zh": "这个问题要用户提供密码之类的机密。Bot 不在聊天里收机密，所以没有给用户看。请不靠它继续，"
          "或者在正文里告诉用户需要他自己去设置什么。",
    "en": "This question asks the user for a secret such as a password. The Bot does not take secrets "
          "through the chat, so it was not shown to the user. Do without it, or tell the user in plain "
          "text what they need to set up themselves.",
}


def plain_question(language: str, *, secret: bool = False) -> str:
    notes = SECRET_QUESTION if secret else PLAIN_QUESTION
    return notes["en" if language == "en" else "zh"]


def same_permission_mode(asked: str | None, reported: str | None) -> bool:
    names = {"manual": "default"}
    return names.get(asked or "", asked) == names.get(reported or "", reported)


DEFAULT_SETTING_SOURCES = DEFAULT_CLAUDE_SETTING_SOURCES
ENV_PASSTHROUGH = (
    "PATH", "LANG", "LC_ALL", "TZ", "SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS",
    "http_proxy", "https_proxy", "no_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY",
    "SSL_CERT_DIR",
)
WINDOWS_ENV = (
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "USERPROFILE", "HOMEDRIVE", "HOMEPATH",
    "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "TEMP", "TMP", "USERNAME", "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE", "PROCESSOR_IDENTIFIER", "PROCESSOR_LEVEL", "PROCESSOR_REVISION",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)",
    "ALLUSERSPROFILE", "PUBLIC", "OS", "PSMODULEPATH", "COMPUTERNAME", "USERDOMAIN",
    "CLAUDE_CODE_GIT_BASH_PATH",
)
MACOS_ENV = ("TMPDIR",)


def child_env(base: Mapping[str, str]) -> dict[str, str]:
    wanted = ENV_PASSTHROUGH + (WINDOWS_ENV if os.name == "nt" else ()) + (
        MACOS_ENV if sys.platform == "darwin" else ())
    if os.name == "nt":
        by_upper = {key.upper(): key for key in base}
        env = {by_upper[key.upper()]: base[by_upper[key.upper()]] for key in wanted if key.upper() in by_upper}
    else:
        env = {key: base[key] for key in wanted if key in base}
    env["HOME"] = base.get("HOME", str(Path.home()))
    if os.name != "nt":
        env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    for key in ("USER", "LOGNAME"):
        if key in base:
            env[key] = base[key]
    env["TERM"] = "dumb"
    return env


TOTAL_LIMIT = "turn exceeded the total time limit"
MCP_STARTUP_MS = 90_000
MCP_READY_SECONDS = MCP_STARTUP_MS / 1000 + 10
MCP_CHECK = N_("保温前检查：")


class McpNotReady(Exception):
    pass
_IDLE_LIMIT = re.compile(r"no output from (.+) for (\d+) seconds")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


class TurnClock:

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self.restart()

    def restart(self) -> None:
        self.ends = time.monotonic() + self.seconds

    def remaining(self) -> float:
        return self.ends - time.monotonic()


class TurnClocks:

    def __init__(self) -> None:
        self._clocks: dict[str, TurnClock] = {}

    def start(self, turn_id: str, seconds: float) -> TurnClock:
        clock = self._clocks[turn_id] = TurnClock(seconds)
        return clock

    def restart(self, turn_id: str) -> None:
        clock = self._clocks.get(turn_id)
        if clock is not None:
            clock.restart()

    def end(self, turn_id: str) -> None:
        self._clocks.pop(turn_id, None)


def timeout_reason(exc: TimeoutError, total_seconds: float) -> str:
    idle = _IDLE_LIMIT.fullmatch(str(exc))
    if idle:
        return tr("{agent} 已经 {minutes} 分钟没有任何输出，Bot 判它卡住，停下了这一轮。"
                  "改过的文件和会话都还在；在本话题发一句「继续」，它会接着做。",
                  agent=idle.group(1), minutes=f"{int(idle.group(2)) / 60:g}")
    if str(exc) != TOTAL_LIMIT:
        return str(exc)
    return tr("这一轮跑满了单轮 {hours} 小时的上限，Bot 把它停下了（是时间到了，不是因为没有输出被判卡住；"
              "时间从这一轮开始算，中途你在本话题发过消息，就从最后一条重新算起）。"
              "改过的文件和会话都还在；在本话题发一句「继续」，它会接着做。", hours=f"{total_seconds / 3600:g}")


def follow_up_notice(unread: int, unanswered: int) -> str | None:
    parts: list[str] = []
    if unread > 0:
        parts.append(tr("有 {count} 条追加消息 CLI 没有读到就结束了（没有 📖 的那几条），需要的话请再发一次。", count=unread))
    if unanswered > 0:
        parts.append(tr("有 {count} 条追加消息 CLI 读到了，但没答完就结束了，需要的话请再发一次。", count=unanswered))
    return " ".join(parts) or None


def joined_error(head: list[str | None], tail: str, limit: int = 8000) -> str | None:
    first = "\n".join(part for part in head if part)[:limit]
    tail = re.sub(r"\n\s*\n", "\n", _ANSI.sub("", tail or "")).strip()
    room = limit - len(first) - 2
    rest = tail[-room:] if tail and room > 0 else ""
    if rest and len(rest) < len(tail) and "\n" in rest:
        rest = rest[rest.index("\n") + 1:]
    return "\n\n".join(part for part in (first, rest) if part) or None


def exit_status_text(code: int | None) -> str:
    if code is None:
        return tr("未知")
    if code < 0 and os.name != "nt":
        try:
            return f"{code} ({signal.Signals(-code).name})"
        except ValueError:
            pass
    if code < 0 or code > 255:
        return f"{code} (0x{code & 0xFFFFFFFF:08X})"
    return str(code)


def silent_exit_error(program: str, binary: str, code: int | None, turn_id: str, *, started: bool = False) -> str:
    status = exit_status_text(code)
    log.warning("turn %s: %s (%s) exited with status %s and no result, nothing on stderr", turn_id, program, binary, status)
    if started:
        return tr("{program} 没有给出结果就退出了（退出码 {code}）。", program=program, code=status)
    command = binary
    if " " in binary:
        command = f'& "{binary}"' if os.name == "nt" else f'"{binary}"'
    return tr("{program} 没有给出结果就退出了（退出码 {code}）。请在终端里运行 `{command} --version`，看它能不能正常启动。",
              program=program, code=status, command=command)


STOP_SIGNAL_STATUSES = frozenset(
    -int(getattr(signal, name)) for name in ("SIGTERM", "SIGINT", "SIGHUP") if hasattr(signal, name))


def exited_by_itself(process: subprocess.Popen[str], output_ended: bool) -> bool:
    if process.poll() is not None:
        return True
    if not output_ended:
        return False
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        return False
    return True


def turn_env(env: Mapping[str, str], extra: Mapping[str, str] | None) -> dict[str, str]:
    env = dict(env)
    for key, value in (extra or {}).items():
        if key == "PATH_PREPEND":
            env["PATH"] = value + os.pathsep + env["PATH"] if env.get("PATH") else value
        else:
            env[key] = value
    return env


def spawn_kwargs() -> dict[str, Any]:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {"start_new_session": True}

TurnStatus = Literal["done", "failed", "interrupted"]


@dataclass(frozen=True, slots=True)
class TaskItem:
    task_id: str
    content: str
    status: str


@dataclass(frozen=True, slots=True)
class PermissionAsk:

    request_id: str
    tool_name: str
    tool_input: Mapping[str, Any]
    description: str = ""
    tool_use_id: str = ""
    suggestions: tuple[Mapping[str, Any], ...] = ()

    def rule_names(self) -> list[str]:
        names: list[str] = []
        for item in self.suggestions:
            for rule in item.get("rules") if isinstance(item.get("rules"), list) else ():
                if isinstance(rule, Mapping) and isinstance(rule.get("toolName"), str):
                    content = rule.get("ruleContent")
                    names.append(f"{rule['toolName']}({content})" if isinstance(content, str) and content else rule["toolName"])
        return names


def permission_rules(suggestions: Any) -> tuple[Mapping[str, Any], ...]:
    kept: list[Mapping[str, Any]] = []
    for item in suggestions if isinstance(suggestions, list) else ():
        if not isinstance(item, Mapping) or item.get("type") != "addRules" or item.get("behavior") != "allow":
            continue
        if item.get("destination") != "localSettings" or not isinstance(item.get("rules"), list) or not item["rules"]:
            continue
        kept.append(dict(item))
    return tuple(kept)


@dataclass(frozen=True, slots=True)
class SideAnswer:

    text: str | None
    error: str | None = None
    cost_usd: float | None = None


@dataclass(frozen=True, slots=True)
class FileRewind:

    possible: bool
    why: str = ""
    files: tuple[str, ...] = ()
    insertions: int | None = None
    deletions: int | None = None
    skipped: int = 0


@dataclass(frozen=True, slots=True)
class TurnResult:
    status: TurnStatus
    final_text: str | None
    error: str | None
    cli_session_id: str | None
    actual_model: str | None
    raw_log_path: str
    context_used_tokens: int | None = None
    context_window_tokens: int | None = None
    context_limit_tokens: int | None = None
    cost_usd: float | None = None
    cost_local: bool = False
    cost_unpriced: tuple[str, ...] = ()
    cost_total_usd: float | None = None
    written_files: tuple[str, ...] = ()
    changed_files: tuple[str, ...] = ()
    effort: str | None = None
    rate_limits: dict[str, dict[str, Any]] | None = None
    native_turn_id: str | None = None
    account: str | None = None
    rate_limit_state: dict[str, Any] | None = None
    stop_requested: bool = False
    num_turns: int | None = None
    subagents: SubagentSummary | None = None
    fallback: str | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    cache_input_tokens: int | None = None
    cache_ttl: str | None = None
    auto_compactions: int = 0
    compaction_note: str | None = None
    api_error_status: int | None = None
    model_replied: bool = False
    commands: tuple[dict[str, str], ...] | None = None
    session_reset: bool = False
    unreadable_history: bool = False


@dataclass(frozen=True, slots=True)
class SubagentSummary:

    total: int
    running: int
    completed: int
    failed: int
    stopped: int
    models: tuple[str, ...]
    forks: int = 0
    reported: int = 0
    unreported: int = 0
    roles: tuple[str, ...] = ()

    def text(self) -> str:
        parts = [tr('其中 fork {forks}', forks=self.forks)] if self.forks else []
        parts += [f"{label} {n}" for label, n in (
            (tr("运行"), self.running), (tr("完成"), self.completed), (tr("已汇报"), self.reported),
            (tr("未汇报"), self.unreported), (tr("失败"), self.failed), (tr("停止"), self.stopped),
        ) if n]
        if self.roles:
            parts.append(tr("、").join(self.roles))
        if self.models:
            parts.append(tr("、").join(self.models))
        return tr('子 agent {total}（{p2}）', total=self.total, p2=' · '.join(parts)) if parts else tr('子 agent {total}', total=self.total)


@dataclass(frozen=True, slots=True)
class TurnStatus_:

    requested_model: str | None = None
    actual_model: str | None = None
    requested_permission_mode: str | None = None
    permission_mode: str | None = None
    thinking: bool = False
    context_used_tokens: int | None = None
    context_window_tokens: int | None = None
    context_limit_tokens: int | None = None
    subagents: SubagentSummary | None = None
    fallback: str | None = None
    shell_agents: ShellAgentSummary | None = None


@dataclass(slots=True)
class TurnCallbacks:
    on_started: Callable[[int], None] | None = None
    on_progress: Callable[[str], None] | None = None
    on_update: Callable[[str], None] | None = None
    on_aside: Callable[[str], None] | None = None
    on_activity: Callable[[str], None] | None = None
    on_step: Callable[[], None] | None = None
    on_thinking: Callable[[int | None], None] | None = None
    on_tasks: Callable[[tuple[TaskItem, ...]], None] | None = None
    on_status: Callable[[TurnStatus_], None] | None = None
    on_ask: Callable[[str, tuple[tuple[str, tuple[str, ...]], ...]], None] | None = None
    on_permission: Callable[[PermissionAsk], None] | None = None
    on_permission_expired: Callable[[PermissionAsk], None] | None = None
    on_permission_withdrawn: Callable[[PermissionAsk], None] | None = None
    on_native_turn: Callable[[str], None] | None = None


def project_slug(cwd: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", str(Path(cwd)))


def expose_transcript_to_root(
    projects_dir: Path, cwd: str, roots: Sequence[Path], cli_session_id: str
) -> Path | None:
    try:
        cwd_path = Path(cwd)
        root = next((r for r in roots if cwd_path == Path(r) or Path(r) in cwd_path.parents), None)
        if root is None or cwd_path == Path(root):
            return None
        source = projects_dir / project_slug(str(cwd_path)) / f"{cli_session_id}.jsonl"
        if not source.is_file():
            return None
        root_dir = projects_dir / project_slug(str(root))
        root_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        for entry in root_dir.iterdir():
            if entry.is_symlink() and not entry.exists():
                entry.unlink()
        alias = root_dir / source.name
        if alias.is_symlink():
            if alias.resolve() != source.resolve():
                return None
            alias.unlink()
        elif alias.exists():
            return alias if os.path.samefile(alias, source) else None
        try:
            os.link(source, alias)
        except OSError as exc:
            log.warning("hard link for %s failed (%s); falling back to a symlink", cli_session_id, exc)
            alias.symlink_to(source.resolve())
        return alias
    except OSError as exc:
        log.warning("could not expose transcript %s to the root project: %s", cli_session_id, exc)
        return None


class TaskTracker:

    _CREATED = re.compile(r"Task\s+#([^\s]+)\s+created", re.IGNORECASE)

    def __init__(self) -> None:
        self._tasks: dict[str, TaskItem] = {}
        self._pending: dict[str, str] = {}
        self._seen = False

    @property
    def snapshot(self) -> tuple[TaskItem, ...] | None:
        return tuple(self._tasks.values()) if self._seen else None

    def consume(self, event: Mapping[str, Any]) -> tuple[TaskItem, ...] | None:
        before = self._visible(self.snapshot)
        if event.get("isSidechain") is True:
            return None
        if event.get("type") == "assistant":
            for item in _content_items(event):
                if item.get("type") == "tool_use":
                    self._tool_use(item)
        elif event.get("type") == "user":
            self._tool_results(event)
        after = self.snapshot
        return after if self._visible(after) != before else None

    def _tool_use(self, item: Mapping[str, Any]) -> None:
        name = item.get("name")
        inputs = item.get("input") if isinstance(item.get("input"), dict) else {}
        if name == "TodoWrite":
            todos = inputs.get("todos")
            if not isinstance(todos, list):
                return
            replacement: dict[str, TaskItem] = {}
            for index, raw in enumerate(todos, 1):
                if not isinstance(raw, dict):
                    continue
                content = _clean(raw.get("content"))
                status = _status(raw.get("status"))
                if content and status:
                    replacement[f"todo:{index}"] = TaskItem(f"todo:{index}", content, status)
            self._tasks = replacement
            self._pending.clear()
            self._seen = True
        elif name == "TaskCreate":
            content = _clean(inputs.get("subject"))
            tool_id = item.get("id")
            if content and isinstance(tool_id, str):
                temporary = f"pending:{tool_id}"
                self._tasks[temporary] = TaskItem(temporary, content, "pending")
                self._pending[tool_id] = temporary
                self._seen = True
        elif name == "TaskUpdate":
            task_id = _clean(inputs.get("taskId"))
            if not task_id:
                return
            if inputs.get("status") == "deleted":
                self._tasks.pop(task_id, None)
            else:
                existing = self._tasks.get(task_id)
                content = _clean(inputs.get("subject")) or (
                    existing.content if existing else tr('任务 #{task_id}', task_id=task_id)
                )
                status = _status(inputs.get("status")) or (
                    existing.status if existing else "pending"
                )
                self._tasks[task_id] = TaskItem(task_id, content, status)
            self._seen = True

    def _tool_results(self, event: Mapping[str, Any]) -> None:
        for item in _content_items(event):
            if item.get("type") != "tool_result":
                continue
            tool_id = item.get("tool_use_id")
            temporary = self._pending.pop(tool_id, None) if isinstance(tool_id, str) else None
            if temporary is None:
                continue
            if item.get("is_error") is True:
                self._tasks.pop(temporary, None)
                continue
            task = self._tasks.get(temporary)
            result = item.get("content")
            match = self._CREATED.search(result) if isinstance(result, str) else None
            if task is None or match is None:
                continue
            task_id = match.group(1).rstrip(":")
            self._tasks = {
                (task_id if key == temporary else key): (
                    TaskItem(task_id, task.content, task.status) if key == temporary else value
                )
                for key, value in self._tasks.items()
            }

    @staticmethod
    def _visible(tasks: tuple[TaskItem, ...] | None) -> tuple[tuple[str, str], ...] | None:
        return None if tasks is None else tuple((t.content, t.status) for t in tasks)


def _content_items(event: Mapping[str, Any]) -> list[dict[str, Any]]:
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return [item for item in content if isinstance(item, dict)] if isinstance(content, list) else []


def _clean(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split()).strip()
    return value or None


def _status(value: Any) -> str | None:
    return value if value in {"pending", "in_progress", "completed"} else None


def _one_line(value: str, limit: int) -> str:
    compact = " ".join(value.split()).replace("`", "ˋ")
    return compact if len(compact) <= limit else compact[: limit - 1] + "…"


def display_path(value: Any, cwd: str) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = Path(value)
    try:
        display = str(candidate.resolve().relative_to(Path(cwd).resolve()))
    except (OSError, ValueError):
        display = candidate.name or "file"
    return display.replace("`", "ˋ")[:240]


EDIT_TOOLS = ("Edit", "MultiEdit", "NotebookEdit")


def written_paths(event: Mapping[str, Any], cwd: str, tools: tuple[str, ...] = ("Write",)) -> list[str]:
    if event.get("type") != "assistant":
        return []
    paths: list[str] = []
    for item in _content_items(event):
        if item.get("type") != "tool_use" or item.get("name") not in tools:
            continue
        inputs = item.get("input") if isinstance(item.get("input"), dict) else {}
        raw = inputs.get("file_path") or inputs.get("notebook_path")
        if isinstance(raw, str) and raw.strip():
            candidate = Path(raw)
            if not candidate.is_absolute():
                candidate = Path(cwd) / candidate
            paths.append(str(candidate))
    return paths


RUNNING_TASK_STATUS = {"running", "in_progress", "started", "pending", "queued"}


FALLBACK_LABELS = {
    "model_refusal_fallback": N_("安全降级"),
    "model_refusal_no_fallback": N_("拒绝且无降级"),
    "model_fallback": N_("可用性降级"),
    "model_consent_fallback": N_("需确认的降级"),
}
FALLBACK_SCOPES = {"session": N_("本会话"), "local": N_("仅本条")}


@dataclass(frozen=True, slots=True)
class CompactBoundary:

    uuid: str | None
    trigger: str
    pre_tokens: int | None
    post_tokens: int | None


def _agreed(values: Sequence[Any]) -> Any:
    seen = {value for value in values if value is not None}
    return seen.pop() if len(seen) == 1 else None


def compact_boundary(event: Mapping[str, Any]) -> CompactBoundary | None:
    if event.get("type") != "system" or event.get("subtype") != "compact_boundary":
        return None
    if event.get("parent_tool_use_id"):
        return None
    metas = [meta for meta in (event.get("compact_metadata"), event.get("compactMetadata")) if isinstance(meta, Mapping)]

    def number(*keys: str) -> int | None:
        found = [
            meta.get(key) for meta in metas for key in keys
            if isinstance(meta.get(key), int) and not isinstance(meta.get(key), bool) and meta.get(key) >= 0
        ]
        return _agreed(found)

    trigger = _agreed([meta.get("trigger") for meta in metas if isinstance(meta.get("trigger"), str)])
    return CompactBoundary(
        uuid=event["uuid"] if isinstance(event.get("uuid"), str) and event["uuid"] else None,
        trigger=trigger if trigger in ("auto", "manual") else "unknown",
        pre_tokens=number("pre_tokens", "preTokens"),
        post_tokens=number("post_tokens", "postTokens"),
    )


def _short_tokens(value: int) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if value >= 1_000:
        return f"{value / 1_000:.0f}k"
    return str(value)


def compaction_activity(boundary: CompactBoundary) -> str:
    if boundary.pre_tokens is not None and boundary.post_tokens is not None:
        return tr("**Compact** · 已自动压缩上下文（{before} → {after}）",
                  before=_short_tokens(boundary.pre_tokens), after=_short_tokens(boundary.post_tokens))
    if boundary.pre_tokens is not None:
        return tr("**Compact** · 已自动压缩上下文（压缩前 {before}）", before=_short_tokens(boundary.pre_tokens))
    if boundary.post_tokens is not None:
        return tr("**Compact** · 已自动压缩上下文（压缩后 {after}）", after=_short_tokens(boundary.post_tokens))
    return tr("**Compact** · 已自动压缩上下文")


def fallback_note(event: Mapping[str, Any]) -> str | None:
    if event.get("type") != "system":
        return None
    subtype = str(event.get("subtype") or "")
    if subtype not in FALLBACK_LABELS:
        return None
    original = event.get("original_model") or event.get("fromModel")
    target = event.get("fallback_model") or event.get("toModel")
    label = tr(FALLBACK_LABELS[subtype])
    scope = tr(FALLBACK_SCOPES.get(str(event.get("scope") or ""), ""))
    detail = " · ".join(part for part in (label, scope) if part)
    if isinstance(original, str) and isinstance(target, str) and target:
        return tr('模型降级 {original} → {target}（{detail}）', original=original, target=target, detail=detail)
    if isinstance(original, str):
        return tr('模型降级 {original}（{detail}）', original=original, detail=detail)
    return tr('模型降级（{detail}）', detail=detail)


COST_STATE_TAIL_BYTES = 4_000_000
SEED_LIMIT = 200


WAIT_HOOK_ID = "zcb_wait"
WAKE_MIN_SECONDS = 60.0
WAIT_WOKEN_EXIT = 75
WAKE_SETTLE_SECONDS = 0.5
SAY_RULE = {
    "zh": "不超过 40 个字的一句话可写成正文；更长、分段或带 ❓ 的，运行 {command} 交给 Bot（多行用 `agent-say <<'EOF'`）",
    "en": ("one sentence of at most 20 words may be visible text; anything longer, in paragraphs or with a ❓ goes to the "
           "Bot through {command} (several lines: `agent-say <<'EOF'`)"),
}
SAY_WHY = {
    "zh": "工具调用前的长正文可能显示不出来",
    "en": "long text before a tool call may not be shown",
}
ANSWER_HOW = {
    "zh": "用一句不超过 40 个字、以「答：」开头的正文回复它（问话就答，吩咐就确认一句；写在思考里的用户看不到）",
    "en": ("reply in one sentence of at most 20 words of visible text beginning with \"Answer:\" (answer a question, "
           "acknowledge an instruction in one line; thinking is never shown)"),
}
ANSWER_HOW_SAY = {
    "zh": "以「答：」开头回复它（问话就答，吩咐就确认一句）：" + SAY_RULE["zh"].format(command="`agent-say '答：…'`"),
    "en": ("reply to it beginning with \"Answer:\" (answer a question, acknowledge an instruction in one line): "
           + SAY_RULE["en"].format(command="`agent-say 'Answer: …'`")),
}


def answer_how(language: str, say: bool = False) -> str:
    return (ANSWER_HOW_SAY if say else ANSWER_HOW)["en" if language == "en" else "zh"]


def wait_woken(language: str, say: bool = False) -> str:
    if language == "en":
        return ("(Bot: a new message came in during the wait, so this wait was ended early; the rest of this command "
                "did not run, and if it was waiting for a condition, that is not confirmed either. Read the new message first "
                f"and {answer_how('en', say)}, then decide whether to keep waiting.)")
    return ("（Bot：等待期间来了新消息，已提前结束这次等待；这条命令后面的部分没有执行，"
            f"如果在等某个条件，它也还没确认满足。请先读新消息并{answer_how('zh', say)}，再决定要不要接着等。）")


WAIT_WOKEN, WAIT_WOKEN_EN = wait_woken("zh"), wait_woken("en")


_SLEEP_UNITS = {"": 1.0, "s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}
_SLEEP_TOKEN = re.compile(r"^(?:(\d+(?:\.\d*)?|\.\d+)([smhd]?)|(inf|infinity))$", re.IGNORECASE)
_LEADING_SLEEP = re.compile(r"\s*sleep((?:[ \t]+[^\s;&|]+)+)[ \t]*(.*)\Z", re.DOTALL)
_LONE_AMPERSAND = re.compile(r"(?<![&>])&(?![&>])")
_FOLLOWS = ("&&", "||", ";", "\n")


def foreground_sleep_seconds(command: str) -> float | None:
    match = _LEADING_SLEEP.match(command)
    if not match:
        return None
    tail = match.group(2)
    if tail and not tail.startswith(_FOLLOWS) or _LONE_AMPERSAND.search(tail):
        return None
    total = 0.0
    for argument in match.group(1).split():
        token = _SLEEP_TOKEN.match(argument)
        if not token:
            return None
        if token.group(3):
            total = float("inf")
        else:
            total += float(token.group(1)) * _SLEEP_UNITS[token.group(2).lower()]
    return total if total >= WAKE_MIN_SECONDS else None


_ASSIGNMENT = r"[A-Za-z_][A-Za-z0-9_]*=(?:'[^']*'|\"[^\"$`\\]*\"|[^\s;&|$`'\"()<>]+)"
_POLL_LOOP = re.compile(
    r"\s*(?P<assigns>(?:" + _ASSIGNMENT + r"\s*;\s*)*)"
    r"(?P<keyword>until|while)\s+(?P<negated>!\s+)?(?P<check>[^;\n]+?)\s*;\s*do\s+sleep\s+(?P<every>[^\s;]+)\s*;\s*done",
    re.DOTALL,
)
_POLL_WRAPPED = re.compile(
    r"\s*(?:timeout\s+(?P<limit>[0-9][^\s]*)\s+)?(?:bash|sh)\s+-c\s+"
    r"(?:'(?P<single>[^']*)'|\"(?P<double>(?:\\.|[^\"\\])*)\")(?P<rest>.*)\Z",
    re.DOTALL,
)
_DEV_NULL = frozenset({"2>/dev/null", ">/dev/null", "1>/dev/null", "&>/dev/null", "2>&1"})
_TEST_FLAGS = frozenset({"-e", "-f", "-s", "-d", "-r", "-w", "-x", "-L", "-h", "-p", "-S"})
_CHECKPOINT = (
    'w=$1; ticks=$2; mode=$3; check=$4\n'
    'while :; do\n'
    '  if [ "$mode" = sleep ]; then\n'
    '    if [ "$check" -ge 0 ] && [ "$SECONDS" -ge "$check" ]; then exit 0; fi\n'
    '  else\n'
    '    if eval "$check"; then met=1; else met=0; fi\n'
    '    if [ "$mode" = until ] && [ "$met" = 1 ]; then exit 0; fi\n'
    '    if [ "$mode" = while ] && [ "$met" = 0 ]; then exit 0; fi\n'
    '  fi\n'
    '  i=0\n'
    '  while [ "$i" -lt "$ticks" ]; do\n'
    f'    if [ -e "$w" ]; then exit {WAIT_WOKEN_EXIT}; fi\n'
    '    sleep 0.2; i=$((i+1))\n'
    '  done\n'
    'done'
)


def _seconds(token: str) -> float | None:
    match = _SLEEP_TOKEN.match(token)
    if not match or match.group(3):
        return None
    value = float(match.group(1)) * _SLEEP_UNITS[match.group(2).lower()]
    return value if value < float("inf") else None


_QUOTED = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"")


def _read_only_check(check: str, names: set[str]) -> bool:
    if "`" in check or "$(" in check:
        return False
    if any(name not in names for name in re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", check)):
        return False
    try:
        words = shlex.split(check)
    except ValueError:
        return False
    bare = _QUOTED.sub("", check)
    for form in sorted(_DEV_NULL, key=len, reverse=True):
        bare = bare.replace(form, " ")
    if any(ch in bare for ch in "|&;<>"):
        return False
    words = [word for word in words if word not in _DEV_NULL]
    if not words:
        return False
    head, args = words[0], words[1:]
    if head in ("grep", "egrep", "fgrep", "rg"):
        quiet = any(word in ("--quiet", "--silent") or (word.startswith("-") and not word.startswith("--") and "q" in word)
                    for word in args)
        operands = [word for word in args if not word.startswith("-")]
        return quiet and len(operands) >= 2
    if head in ("test", "["):
        if head == "[":
            if not args or args[-1] != "]":
                return False
            args = args[:-1]
        if args[:1] == ["!"]:
            args = args[1:]
        return len(args) == 2 and args[0] in _TEST_FLAGS
    if head == "kill":
        return len(args) == 2 and args[0] == "-0" and (args[1].isdigit() and int(args[1]) > 0 or args[1].startswith("$"))
    return False


def _checkpoint(
    wake_file: str, ticks: int, mode: str, check: str, rest: str, *, limit: str | None = None, outer: str = "",
    language: str = "zh", say: bool = False,
) -> str:
    run = f"bash -c {shlex.quote(_CHECKPOINT)} zcb-wait {shlex.quote(wake_file)} {ticks} {mode} {shlex.quote(check)}"
    if limit is not None:
        run = f"timeout {shlex.quote(limit)} {run}"
    return (
        f"{outer}zcb_rc=0; {run} || zcb_rc=$?\n"
        f'if [ "$zcb_rc" = {WAIT_WOKEN_EXIT} ]; then echo {shlex.quote(wait_woken(language, say))}; (exit {WAIT_WOKEN_EXIT}); '
        f'else (exit "$zcb_rc"){rest}\nfi'
    )


def wakeable_wait(command: str, wake_file: str, *, language: str = "zh", say: bool = False) -> str | None:
    seconds = foreground_sleep_seconds(command)
    if seconds is not None:
        rest = _LEADING_SLEEP.match(command).group(2)
        length = -1 if seconds == float("inf") else math.ceil(seconds)
        return _checkpoint(wake_file, 1, "sleep", str(length), f" {rest}" if rest else "", language=language, say=say)
    limit: str | None = None
    rest = ""
    wrapped = _POLL_WRAPPED.match(command)
    if wrapped:
        inner = wrapped.group("single")
        if inner is None:
            inner = wrapped.group("double")
            if re.search(r"(?<!\\)\$", inner):
                return None
            inner = re.sub(r"\\([\"\\$`])", r"\1", inner)
        loop = _POLL_LOOP.fullmatch(inner.strip())
        limit, rest = wrapped.group("limit"), wrapped.group("rest")
    else:
        loop = _POLL_LOOP.match(command)
        rest = command[loop.end():] if loop else ""
    if loop is None:
        return None
    if rest.strip() and not rest.lstrip(" \t").startswith(_FOLLOWS) or _LONE_AMPERSAND.search(rest):
        return None
    if limit is not None and (_seconds(limit) or 0) < WAKE_MIN_SECONDS:
        return None
    every = _seconds(loop.group("every"))
    assigns = loop.group("assigns").strip()
    names = set(re.findall(r"([A-Za-z_][A-Za-z0-9_]*)=", assigns))
    if every is None or not _read_only_check(loop.group("check"), names):
        return None
    mode = "until" if (loop.group("keyword") == "until") != bool(loop.group("negated")) else "while"
    check = f"{assigns} {loop.group('check')}".strip()
    outer = f"{assigns} " if assigns and not wrapped else ""
    return _checkpoint(wake_file, max(1, int(-(-every // 0.2))), mode, check, rest, limit=limit, outer=outer,
                       language=language, say=say)


def _scan_chain(
    transcript: Path | None,
) -> tuple[str | None, dict[str, str | None], set[str], list[tuple[str, str, float]]] | None:
    if transcript is None or not transcript.is_file():
        return None
    parents: dict[str, str | None] = {}
    boundaries: set[str] = set()
    reminders: list[tuple[str, str, float]] = []
    tip: str | None = None
    try:
        with transcript.open("rb") as handle:
            for raw in handle:
                try:
                    record = json.loads(raw)
                except ValueError:
                    continue
                uid = record.get("uuid") if isinstance(record, dict) else None
                if not isinstance(uid, str):
                    continue
                parent = record.get("parentUuid")
                parents[uid] = parent if isinstance(parent, str) else None
                kind = record.get("type")
                if kind == "system" and record.get("subtype") == "compact_boundary":
                    boundaries.add(uid)
                if kind in ("user", "assistant", "attachment", "system") and not record.get("isSidechain"):
                    tip = uid
                attachment = record.get("attachment")
                if isinstance(attachment, dict) and attachment.get("type") == "edited_text_file":
                    name, when = attachment.get("filename"), epoch_of(record.get("timestamp"))
                    if isinstance(name, str) and os.path.isabs(name) and when is not None:
                        reminders.append((uid, name, when))
    except OSError:
        return None
    return tip, parents, boundaries, reminders


def _walk(tip: str | None, parents: Mapping[str, str | None], boundaries: set[str]) -> set[str]:
    chain: set[str] = set()
    cursor = tip
    while cursor is not None and cursor not in chain:
        chain.add(cursor)
        if cursor in boundaries:
            break
        cursor = parents.get(cursor)
    return chain


def conversation_tip(transcript: Path | None) -> str | None:
    scanned = _scan_chain(transcript)
    return scanned[0] if scanned else None


def still_continues(transcript: Path | None, tip: str) -> bool | None:
    scanned = _scan_chain(transcript)
    if scanned is None:
        return None
    current, parents, boundaries, _reminders = scanned
    return tip in _walk(current, parents, boundaries)


def init_event(raw_log: str | Path | None, *, lines: int = SEED_LIMIT + 50) -> dict[str, Any] | None:
    if not raw_log:
        return None
    try:
        with open(raw_log, encoding="utf-8") as handle:
            for _ in range(lines):
                line = handle.readline()
                if not line:
                    break
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                if event.get("type") in ("assistant", "result"):
                    break
                if event.get("type") == "system" and event.get("subtype") == "init":
                    return event
    except OSError:
        return None
    return None


def read_state_seeds(transcript: Path | None, *, limit: int = SEED_LIMIT) -> list[tuple[str, int]]:
    scanned = _scan_chain(transcript)
    if scanned is None:
        return []
    tip, parents, boundaries, reminders = scanned
    chain = _walk(tip, parents, boundaries)
    latest: dict[str, float] = {}
    for uid, name, when in reminders:
        if uid in chain:
            latest[name] = max(when, latest.get(name, 0.0))
    seeds: list[tuple[str, int]] = []
    for name, when in latest.items():
        try:
            info = os.stat(name)
        except OSError:
            continue
        if not stat.S_ISREG(info.st_mode):
            continue
        mtime_ms = info.st_mtime_ns // 1_000_000
        if max(mtime_ms, info.st_ctime_ns // 1_000_000) <= when * 1000:
            seeds.append((name, mtime_ms))
    return seeds[-limit:]


def cost_baseline(transcript: Path | None, *, tail_bytes: int = COST_STATE_TAIL_BYTES) -> float | None:
    if transcript is None or not transcript.is_file():
        return None
    try:
        with transcript.open("rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            handle.seek(max(0, size - tail_bytes))
            chunk = handle.read()
    except OSError:
        return None
    lines = chunk.split(b"\n")
    baseline: float | None = None
    for raw in lines[1:] if size > tail_bytes else lines:
        if not raw.strip():
            continue
        try:
            record = json.loads(raw)
        except ValueError:
            continue
        kind = record.get("type") if isinstance(record, dict) else None
        if kind == "cost-state":
            total = record.get("totalCostUSD")
            baseline = float(total) if isinstance(total, (int, float)) and total >= 0 else None
        elif kind in ("user", "assistant"):
            baseline = None
    return baseline


AGENT_TOOLS = {"Agent", "Task"}
_ENDED = {"completed": "completed", "failed": "failed", "error": "failed", "stopped": "stopped",
          "cancelled": "stopped", "killed": "stopped"}


class _Subagents:

    def __init__(self) -> None:
        self._agents: dict[str, dict[str, Any]] = {}
        self._by_task: dict[str, str] = {}

    def _entry(self, tool_use_id: str) -> dict[str, Any]:
        return self._agents.setdefault(tool_use_id, {"status": "running", "requested": None, "actual": None, "fork": False})

    def consume(self, event: Mapping[str, Any]) -> SubagentSummary | None:
        before = self.summary()
        parent = event.get("parent_tool_use_id")
        kind = event.get("type")
        if isinstance(parent, str):
            entry = self._agents.get(parent)
            if entry is None:
                owner = self._by_task.get(event.get("agent_id"))
                entry = self._agents.get(owner) if owner else None
            model = (event.get("message") or {}).get("model") if kind == "assistant" else None
            if entry is not None and isinstance(model, str) and model:
                entry["actual"] = model
        elif kind == "assistant":
            for item in _content_items(event):
                if item.get("type") == "tool_use" and item.get("name") in AGENT_TOOLS and isinstance(item.get("id"), str):
                    entry = self._entry(item["id"])
                    if (item.get("input") or {}).get("subagent_type") == "fork":
                        entry["fork"] = True
                    requested = (item.get("input") or {}).get("model")
                    if isinstance(requested, str) and requested:
                        entry["requested"] = requested
        elif kind == "system":
            task_id, tool_use_id = event.get("task_id"), event.get("tool_use_id")
            if event.get("subtype") == "task_started" and event.get("task_type") == "local_agent":
                if isinstance(tool_use_id, str):
                    self._entry(tool_use_id)
                    if isinstance(task_id, str):
                        self._by_task[task_id] = tool_use_id
            elif event.get("subtype") == "task_notification" and isinstance(task_id, str):
                owner = self._by_task.get(task_id)
                status = str(event.get("status") or "")
                if owner and status not in RUNNING_TASK_STATUS:
                    self._agents[owner]["status"] = _ENDED.get(status, "completed")
        elif kind == "user":
            outcome = event.get("tool_use_result") if isinstance(event.get("tool_use_result"), dict) else {}
            for item in _content_items(event):
                if item.get("type") != "tool_result" or item.get("tool_use_id") not in self._agents:
                    continue
                entry = self._agents[item["tool_use_id"]]
                resolved = outcome.get("resolvedModel")
                if isinstance(resolved, str) and resolved and not entry["actual"]:
                    entry["requested"] = resolved
                if outcome.get("status") == "async_launched":
                    continue
                entry["status"] = "failed" if item.get("is_error") is True else "completed"
        after = self.summary()
        return after if after != before else None

    def summary(self) -> SubagentSummary | None:
        if not self._agents:
            return None
        counts = {"running": 0, "completed": 0, "failed": 0, "stopped": 0}
        models: list[str] = []
        for entry in self._agents.values():
            counts[entry["status"]] += 1
            model = entry["actual"] or entry["requested"]
            if model and model not in models:
                models.append(model)
        forks = sum(1 for entry in self._agents.values() if entry["fork"])
        return SubagentSummary(total=len(self._agents), models=tuple(models), forks=forks, **counts)


def note_shell_calls(agents: ShellAgents, event: Mapping[str, Any]) -> None:
    kind = event.get("type")
    if kind == "assistant":
        for item in _content_items(event):
            if item.get("type") == "tool_use" and item.get("name") == "Bash" and isinstance(item.get("id"), str):
                arguments = item.get("input") if isinstance(item.get("input"), dict) else {}
                agents.call(item["id"], arguments.get("command"), background=arguments.get("run_in_background") is True)
    elif kind == "user":
        outcome = event.get("tool_use_result") if isinstance(event.get("tool_use_result"), dict) else {}
        task = outcome.get("backgroundTaskId")
        for item in _content_items(event):
            if item.get("type") == "tool_result" and isinstance(item.get("tool_use_id"), str):
                agents.result(item["tool_use_id"], task=task if isinstance(task, str) and task else None)
    elif kind == "system":
        task_id, tool_use_id = event.get("task_id"), event.get("tool_use_id")
        if not isinstance(task_id, str) or not task_id:
            return
        subtype = event.get("subtype")
        if subtype == "task_started" and isinstance(tool_use_id, str):
            agents.task(tool_use_id, task_id, background=event.get("is_backgrounded") is True)
        elif subtype == "task_updated":
            patch = event.get("patch")
            if isinstance(patch, dict) and patch.get("is_backgrounded") is True:
                agents.moved(task_id)
        elif subtype == "task_notification" and event.get("status") not in RUNNING_TASK_STATUS:
            agents.task_ended(task_id)
    elif kind == "result":
        denials = event.get("permission_denials")
        for denial in denials if isinstance(denials, list) else ():
            if isinstance(denial, dict) and isinstance(denial.get("tool_use_id"), str):
                agents.denied(denial["tool_use_id"])


def background_task(event: Mapping[str, Any]) -> tuple[str, bool] | None:
    if event.get("type") != "system":
        return None
    task_id = event.get("task_id")
    if not isinstance(task_id, str) or not task_id:
        return None
    if event.get("subtype") == "task_started":
        outlives_turn = (
            event.get("is_backgrounded") is True or event.get("task_type") == "local_workflow"
        )
        return (task_id, True) if outlives_turn else None
    if event.get("subtype") == "task_updated":
        patch = event.get("patch")
        moved = (
            isinstance(patch, dict) and patch.get("is_backgrounded") is True
            and patch.get("status", "running") in RUNNING_TASK_STATUS
        )
        return (task_id, True) if moved else None
    if event.get("subtype") == "task_notification":
        return task_id, event.get("status") in RUNNING_TASK_STATUS
    return None


YIELDING_TASK_TYPES = frozenset({"local_bash", "local_agent"})


def foreground_step(event: Mapping[str, Any], root_tool_uses: set[str]) -> tuple[str, str] | None:
    if event.get("type") != "system" or event.get("subtype") != "task_started":
        return None
    if event.get("is_backgrounded") is not False or event.get("task_type") not in YIELDING_TASK_TYPES:
        return None
    if event.get("owned_by_subagent") is True or event.get("parent_task_id"):
        return None
    tool_use_id, task_id = event.get("tool_use_id"), event.get("task_id")
    if not isinstance(tool_use_id, str) or tool_use_id not in root_tool_uses or not isinstance(task_id, str) or not task_id:
        return None
    return tool_use_id, task_id


def step_left_foreground(event: Mapping[str, Any]) -> str | None:
    if event.get("type") != "system" or not isinstance(event.get("task_id"), str):
        return None
    if event.get("subtype") == "task_notification":
        return event["task_id"]
    patch = event.get("patch")
    if event.get("subtype") == "task_updated" and isinstance(patch, dict) and patch.get("is_backgrounded") is True:
        return event["task_id"]
    return None


ANNOUNCED_GRACE_SECONDS = 20.0


class AnnouncedWork:

    def __init__(self) -> None:
        self.handbacks: set[str] = set()
        self.wakes: set[str] = set()
        self._messages: dict[str, bool] = {}
        self._nested: set[str] = set()

    def pending(self) -> bool:
        return bool(self.handbacks or self.wakes)

    def forget(self) -> None:
        self.handbacks.clear()
        self.wakes.clear()

    def consume(self, event: Mapping[str, Any], background: set[str]) -> None:
        kind, subtype = event.get("type"), event.get("subtype")
        main = not isinstance(event.get("parent_tool_use_id"), str)
        if kind == "system" and subtype == "task_started":
            task_id, call = event.get("task_id"), event.get("tool_use_id")
            if not isinstance(task_id, str):
                return
            if event.get("owned_by_subagent") is True:
                self._nested.add(task_id)
            if isinstance(call, str) and call in self._messages:
                self._messages[call] = True
            self.wakes.discard(task_id)
        elif kind == "system" and subtype == "task_notification":
            task_id = event.get("task_id")
            if (isinstance(task_id, str) and task_id in background and task_id not in self._nested
                    and event.get("handback") == "send" and event.get("status") not in RUNNING_TASK_STATUS):
                self.handbacks.add(task_id)
        elif kind == "user" and event.get("isReplay") is True:
            origin = event.get("origin")
            if isinstance(origin, dict) and origin.get("kind") == "peer":
                for name in ("senderTaskId", "from"):
                    if isinstance(origin.get(name), str):
                        self.handbacks.discard(origin[name])
        elif kind == "assistant" and main:
            for item in _content_items(event):
                if item.get("type") == "tool_use" and item.get("name") == "SendMessage" and isinstance(item.get("id"), str):
                    self._messages[item["id"]] = False
        elif kind == "user" and main:
            detail = event.get("tool_use_result")
            for item in _content_items(event):
                call = item.get("tool_use_id")
                if (item.get("type") != "tool_result" or not isinstance(call, str) or call not in self._messages
                        or item.get("is_error") is True):
                    continue
                revived = detail.get("revivedAgentId") if isinstance(detail, dict) else None
                if isinstance(revived, str) and revived and detail.get("success") is not False and not self._messages[call]:
                    self.wakes.add(revived)


class StaleTaskResults:

    def __init__(self) -> None:
        self._started: set[str] = set()
        self._echoed = False
        self._pending = 0

    def consume(self, event: Mapping[str, Any]) -> bool:
        kind = event.get("type")
        if kind == "user":
            self._echoed = True
            self._pending = 0
            return False
        if kind == "system":
            task_id = event.get("task_id")
            if isinstance(task_id, str) and task_id:
                if event.get("subtype") == "task_started":
                    self._started.add(task_id)
                elif (event.get("subtype") == "task_notification" and not self._echoed
                      and task_id not in self._started):
                    self._pending += 1
            return False
        if kind == "result" and self._pending and _empty_result(event):
            self._pending -= 1
            return True
        return False


def _empty_result(event: Mapping[str, Any]) -> bool:
    usage = event.get("usage") if isinstance(event.get("usage"), dict) else {}
    return (
        event.get("is_error") is not True
        and event.get("num_turns") == 0
        and not event.get("duration_api_ms")
        and not any(usage.get(key) for key in (
            "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
    )


LOCAL_OUTPUT_SUBTYPES = ("local_command", "local_command_output")
_LOCAL_OUTPUT = re.compile(r"<local-command-(?:stdout|stderr)>(.*?)</local-command-(?:stdout|stderr)>", re.DOTALL)


def printed_text(content: Any) -> str:
    if not isinstance(content, str):
        return ""
    found = _LOCAL_OUTPUT.findall(content)
    return "\n".join(part.strip() for part in found).strip() if found else content.strip()


def initialize_commands(event: Mapping[str, Any]) -> list[Any] | None:
    response = event.get("response") if isinstance(event.get("response"), dict) else {}
    answer = response.get("response") if response.get("subtype") == "success" else None
    commands = answer.get("commands") if isinstance(answer, dict) else None
    return commands if isinstance(commands, list) else None


def slash_commands(named: Any, described: Any, terminal: Any = None) -> tuple[dict[str, Any], ...] | None:
    only_terminal = {name.strip().lstrip("/") for name in (terminal if isinstance(terminal, list) else ())
                     if isinstance(name, str)}
    details = {
        item["name"]: item for item in (described if isinstance(described, list) else ())
        if isinstance(item, Mapping) and isinstance(item.get("name"), str)
    }
    if not isinstance(named, list) and not details:
        return None

    def shown(item: Mapping[str, Any]) -> Any:
        menu = item.get("menuDescription")
        return menu if isinstance(menu, str) and menu.strip() else item.get("description")

    names = named if isinstance(named, list) else list(details)
    entries = (command_entry(name, shown(details.get(name, {})), details.get(name, {}).get("argumentHint"))
               for name in names if isinstance(name, str))
    return tuple({**item, "terminal": True} if item["name"] in only_terminal else item
                 for item in entries if item is not None)


def progress_update(event: Mapping[str, Any]) -> str | None:
    parts = [
        item["thinking"].strip() for item in _content_items(event)
        if item.get("type") == "thinking" and isinstance(item.get("thinking"), str) and item["thinking"].strip()
    ] if event.get("type") == "assistant" else []
    return "\n\n".join(parts) or None


def assistant_text(event: Mapping[str, Any]) -> str | None:
    if event.get("type") == "result" and isinstance(event.get("result"), str):
        return event["result"].strip() or None
    if event.get("type") != "assistant":
        return None
    message = event.get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    if isinstance(content, str):
        return content.strip() or None
    parts = [
        item["text"]
        for item in _content_items(event)
        if item.get("type") == "text" and isinstance(item.get("text"), str)
    ]
    text = "\n".join(part for part in parts if part).strip()
    return text or None


def has_tool_use(event: Mapping[str, Any]) -> bool:
    return event.get("type") == "assistant" and any(
        item.get("type") == "tool_use" for item in _content_items(event)
    )


def says(event: Mapping[str, Any]) -> bool:
    return event.get("type") == "assistant" and any(
        item.get("type") == "tool_use" and item.get("name") == "Bash" and isinstance(item.get("input"), dict)
        and task_commands.says(item["input"].get("command"))
        for item in _content_items(event)
    )


def says_among_others(event: Mapping[str, Any]) -> list[str]:
    if event.get("type") != "assistant":
        return []
    return [
        item["id"] for item in _content_items(event)
        if item.get("type") == "tool_use" and item.get("name") == "Bash" and isinstance(item.get("id"), str)
        and isinstance(item.get("input"), dict) and task_commands.speaks(item["input"].get("command"))
        and not task_commands.says(item["input"].get("command"))
    ]


def tool_activities(event: Mapping[str, Any], cwd: str) -> list[str]:
    if event.get("type") != "assistant":
        return []
    activities: list[str] = []
    for item in _content_items(event):
        if item.get("type") != "tool_use":
            continue
        raw_name = item.get("name")
        name = _one_line(raw_name, 80) if isinstance(raw_name, str) else "Tool"
        inputs = item.get("input") if isinstance(item.get("input"), dict) else {}
        path = display_path(inputs.get("file_path"), cwd)
        if name in {"TodoWrite", "TaskCreate", "TaskUpdate"}:
            continue
        if name == "Read":
            detail = tr('正在读取 `{path}`', path=path) if path else tr("正在读取文件")
        elif name in {"Edit", "MultiEdit"}:
            detail = tr('正在修改 `{path}`', path=path) if path else tr("正在修改文件")
        elif name == "Write":
            detail = tr('正在写入 `{path}`', path=path) if path else tr("正在写入文件")
        elif name in {"Glob", "Grep"}:
            detail = tr("正在搜索文件")
        elif name == "Bash":
            description = inputs.get("description")
            detail = (
                _one_line(description, 180)
                if isinstance(description, str) and description.strip()
                else tr("正在执行命令")
            )
        elif name in {"WebSearch", "WebFetch"}:
            detail = tr("正在查询网页")
        else:
            detail = tr("正在调用工具")
        activities.append(f"**{name}** · {detail}")
    return activities


def actual_model(event: Mapping[str, Any]) -> str | None:
    if event.get("type") == "assistant":
        message = event.get("message")
        model = message.get("model") if isinstance(message, dict) else None
        if isinstance(model, str) and model and model != "<synthetic>":
            return model
    if event.get("type") == "result":
        usage = event.get("modelUsage")
        if isinstance(usage, dict) and len(usage) == 1:
            model = next(iter(usage))
            if isinstance(model, str) and model:
                return model
    return None


def context_usage(event: Mapping[str, Any], model: str | None = None) -> tuple[int | None, int | None] | None:
    usage: dict[str, Any] | None = None
    if event.get("type") == "assistant":
        message = event.get("message")
        candidate = message.get("usage") if isinstance(message, dict) else None
        usage = candidate if isinstance(candidate, dict) else None
    used: int | None = None
    if usage is not None:
        values = [
            usage.get(key)
            for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        ]
        total = sum(v for v in values if isinstance(v, int) and v >= 0)
        used = total if total > 0 else None
    window: int | None = None
    model_usage = event.get("modelUsage")
    if isinstance(model_usage, dict):
        windows = {
            str(name): v["contextWindow"]
            for name, v in model_usage.items()
            if isinstance(v, dict) and isinstance(v.get("contextWindow"), int) and v["contextWindow"] > 0
        }
        own = [size for name, size in windows.items()
               if model and (name == model or name.split("[", 1)[0] == model.split("[", 1)[0])]
        if own:
            window = max(own)
        elif windows:
            window = max(windows.values())
    return (used, window) if used is not None or window is not None else None


def cache_usage(event: Mapping[str, Any]) -> tuple[int, int, int, str | None] | None:
    if event.get("type") != "assistant":
        return None
    message = event.get("message")
    usage = message.get("usage") if isinstance(message, dict) else None
    if not isinstance(usage, dict):
        return None
    read = usage.get("cache_read_input_tokens")
    written = usage.get("cache_creation_input_tokens")
    if not isinstance(read, int) or not isinstance(written, int):
        return None
    fresh = usage.get("input_tokens")
    total = read + written + (fresh if isinstance(fresh, int) and fresh > 0 else 0)
    buckets = usage.get("cache_creation")
    ttl: str | None = None
    if isinstance(buckets, dict):
        hour = buckets.get("ephemeral_1h_input_tokens")
        minutes = buckets.get("ephemeral_5m_input_tokens")
        if isinstance(hour, int) and hour > 0:
            ttl = "1h"
        elif isinstance(minutes, int) and minutes > 0:
            ttl = "5m"
    return read, written, total, ttl


def rate_limit_windows(event: Mapping[str, Any]) -> dict[str, dict[str, Any]] | None:
    if event.get("type") != "rate_limit_event":
        return None
    info = event.get("rate_limit_info")
    windows = info.get("unifiedWindows") if isinstance(info, dict) else None
    if not isinstance(windows, dict):
        return None
    return {
        str(name): dict(value)
        for name, value in windows.items()
        if isinstance(value, dict) and isinstance(value.get("utilization"), (int, float))
    } or None


def rate_limit_state(event: Mapping[str, Any]) -> dict[str, Any] | None:
    if event.get("type") != "rate_limit_event":
        return None
    info = event.get("rate_limit_info")
    if not isinstance(info, dict) or not isinstance(info.get("status"), str):
        return None
    kind, resets = info.get("rateLimitType"), info.get("resetsAt")
    return {
        "status": info["status"],
        "type": kind if isinstance(kind, str) else None,
        "resets_at": int(resets) if isinstance(resets, (int, float)) and not isinstance(resets, bool) else None,
    }


_EFFORT = re.compile(rb'"effort":\s*"([a-z]+)"')


def transcript_effort(path: Path, tail_bytes: int = 262144) -> str | None:
    try:
        with path.open("rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            handle.seek(max(0, size - tail_bytes))
            found = _EFFORT.findall(handle.read())
    except OSError:
        return None
    return found[-1].decode() if found else None


def is_api_error_message(event: Mapping[str, Any]) -> bool:
    return event.get("is_api_error_message") is True or event.get("isApiErrorMessage") is True


def api_error_status(event: Mapping[str, Any]) -> int | None:
    for key in ("api_error_status", "apiErrorStatus"):
        value = event.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def event_error(event: Mapping[str, Any]) -> str | None:
    if is_api_error_message(event):
        text = assistant_text(event)
        if text:
            return text
    error = event.get("error")
    if isinstance(error, str) and error.strip():
        return error.strip()
    if isinstance(error, dict):
        for key in ("message", "error", "type"):
            value = error.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    if event.get("type") == "result" and event.get("is_error") is True:
        result = event.get("result")
        if isinstance(result, str) and result.strip():
            return result.strip()
    if event.get("type") == "error":
        message = event.get("message")
        if isinstance(message, str) and message.strip():
            return message.strip()
    return None


class _LineReader:

    def __init__(self, stream: TextIO) -> None:
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._ended = False
        self.abandoned = False
        threading.Thread(target=self._pump, args=(stream,), daemon=True).start()

    def _pump(self, stream: TextIO) -> None:
        try:
            for line in stream:
                if not self.abandoned:
                    self._queue.put(line)
        except (OSError, ValueError):
            pass
        finally:
            self._queue.put(None)

    def lines(
        self, idle_timeout: float, left: Callable[[], float], paused: Callable[[], bool] | None = None,
        until: Callable[[], float | None] | None = None,
    ) -> Iterator[str]:
        while True:
            now = time.monotonic()
            remaining = left()
            if remaining <= 0:
                raise TimeoutError(TOTAL_LIMIT)
            due = until() if until is not None else None
            if due is not None and now >= due:
                yield ""
                continue
            wait = min(idle_timeout, remaining) if due is None else min(idle_timeout, remaining, due - now)
            try:
                line = self._queue.get(timeout=wait)
            except queue.Empty:
                if due is not None and time.monotonic() >= due:
                    continue
                if paused is not None and paused() or remaining < idle_timeout:
                    continue
                raise TimeoutError(
                    f"no output from Claude for {int(idle_timeout)} seconds"
                ) from None
            if line is None:
                self._ended = True
                return
            yield line

    def rest(self, timeout: float = 2.0, total: float = 5.0) -> Iterator[str]:
        end = time.monotonic() + total
        while not self._ended:
            wait = min(timeout, end - time.monotonic())
            if wait <= 0:
                return
            try:
                line = self._queue.get(timeout=wait)
            except queue.Empty:
                return
            if line is None:
                self._ended = True
                return
            yield line


class _InputChannel:

    def __init__(self, process: subprocess.Popen[str]) -> None:
        self.process = process
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._lock = threading.RLock()
        self._closed = False
        self._failed = False
        self.message_count = 0
        self.last_sent = 0
        self._enqueued = 0
        self._written = 0
        self._progress = threading.Condition()
        self._writer = threading.Thread(target=self._pump, daemon=True)
        self._writer.start()

    @staticmethod
    def encode(text: str) -> str:
        return json.dumps(
            {
                "type": "user",
                "message": {"role": "user", "content": [{"type": "text", "text": text}]},
                "parent_tool_use_id": None,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ) + "\n"

    def control(self, request: Mapping[str, Any], request_id: str | None = None) -> bool:
        with self._lock:
            if self._closed or self._failed or self.process.poll() is not None:
                return False
            self._enqueued += 1
            self._queue.put(json.dumps(
                {"type": "control_request", "request_id": request_id or uuid.uuid4().hex, "request": dict(request)},
                ensure_ascii=False, separators=(",", ":"),
            ) + "\n")
            return True

    def respond(self, request_id: Any, response: Mapping[str, Any]) -> bool:
        with self._lock:
            if self._closed or self._failed or self.process.poll() is not None:
                return False
            self._enqueued += 1
            self._queue.put(json.dumps(
                {"type": "control_response",
                 "response": {"subtype": "success", "request_id": request_id, "response": dict(response)}},
                ensure_ascii=False, separators=(",", ":"),
            ) + "\n")
            return True

    def send(self, text: str) -> int:
        with self._lock:
            if self._closed or self._failed or self.process.poll() is not None:
                return 0
            self.message_count += 1
            self._enqueued += 1
            self.last_sent = self._enqueued
            self._queue.put(self.encode(text))
            return self._enqueued

    def wait_written(self, position: int, timeout: float) -> bool:
        with self._progress:
            return self._progress.wait_for(lambda: self._written >= position, timeout=timeout)

    def drained(self, replayed: int, queued_turn_count: int | None, results: int) -> bool:
        with self._lock:
            if queued_turn_count is not None:
                return queued_turn_count == 0 and replayed >= self.message_count
            return results >= self.message_count

    def close_if_drained(self, replayed: int, queued_turn_count: int | None, results: int) -> bool:
        with self._lock:
            if not self.drained(replayed, queued_turn_count, results):
                return False
            self._close_locked()
            return True

    def close(self) -> None:
        with self._lock:
            self._close_locked()

    def _close_locked(self) -> None:
        if not self._closed:
            self._closed = True
            self._queue.put(None)

    def join(self, timeout: float = 5) -> None:
        self._writer.join(timeout=timeout)

    def _pump(self) -> None:
        stdin = self.process.stdin
        assert stdin is not None
        try:
            while True:
                payload = self._queue.get()
                if payload is None:
                    break
                stdin.write(payload)
                stdin.flush()
                with self._progress:
                    self._written += 1
                    self._progress.notify_all()
        except (BrokenPipeError, OSError, ValueError):
            with self._lock:
                self._failed = True
        finally:
            try:
                stdin.close()
            except (OSError, ValueError):
                pass


FILE_CHECKPOINTS_ENV = "CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING"
STOP_GRACE_SECONDS = 10.0
SIDE_QUESTION_SECONDS = 600.0


def _echoed_messages(event: Mapping[str, Any]) -> int:
    if "origin" in event or event.get("isSynthetic") is True:
        return 0
    return max(1, sum(1 for item in _content_items(event) if item.get("type") == "text"))


def _watch_read(
    hooks: dict[str, list[tuple[int, Callable[[], None]]]], counts: dict[str, int], turn_id: str, number: int,
    on_read: Callable[[], None],
) -> None:
    if counts.get(turn_id, 0) >= number:
        threading.Thread(target=_call_all, args=([on_read], turn_id), daemon=True).start()
    else:
        hooks.setdefault(turn_id, []).append((number, on_read))


def _reached(
    hooks: dict[str, list[tuple[int, Callable[[], None]]]], counts: dict[str, int], turn_id: str, count: int,
) -> list[Callable[[], None]]:
    counts[turn_id] = count
    waiting = hooks.get(turn_id, [])
    hooks[turn_id] = [(number, call) for number, call in waiting if number > count]
    return [call for number, call in waiting if number <= count]


def _call_all(calls: list[Callable[[], None]], turn_id: str) -> None:
    for call in calls:
        try:
            call()
        except Exception:
            log.exception("turn %s: read receipt failed", turn_id)


def _side_answer(event: Mapping[str, Any]) -> SideAnswer:
    response = event.get("response") if isinstance(event.get("response"), dict) else {}
    if response.get("subtype") == "error":
        return SideAnswer(None, str(response.get("error") or tr("CLI 报错，没有给出原因")))
    body = response.get("response") if isinstance(response.get("response"), dict) else {}
    text = body.get("response")
    if not isinstance(text, str) or not text.strip():
        return SideAnswer(None, tr("CLI 没有给出回答。"))
    return SideAnswer(text.strip())


def _terminate(process: subprocess.Popen[Any]) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
        return
    deadline = time.monotonic() + 5
    commands = commands_of(process)
    try:
        os.killpg(process.pid, signal.SIGTERM)
        signal_sessions(commands, signal.SIGTERM)
        process.wait(timeout=5)
        while (_group_alive(process.pid) or signal_sessions(commands, 0)) and time.monotonic() < deadline:
            time.sleep(0.05)
        if not _group_alive(process.pid) and not signal_sessions(commands, 0):
            return
    except (ProcessLookupError, subprocess.TimeoutExpired):
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    signal_sessions(commands, signal.SIGKILL)
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except OSError:
        return False
    return True


PROC = "/proc"
PS = "ps"
PS_TIMEOUT_SECONDS = 2.0


def _ps_table() -> list[tuple[int, int, str]] | None:
    if os.name == "nt":
        return None
    try:
        listing = subprocess.run(
            [PS, "-A", "-o", "pid=", "-o", "ppid=", "-o", "stat="],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
            timeout=PS_TIMEOUT_SECONDS, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if listing.returncode != 0:
        return None
    table: list[tuple[int, int, str]] = []
    for line in listing.stdout.splitlines():
        fields = line.split()
        if len(fields) >= 3 and fields[0].isdigit() and fields[1].isdigit():
            table.append((int(fields[0]), int(fields[1]), fields[2]))
    return table or None


def _session_of(pid: int) -> int | None:
    try:
        return os.getsid(pid)
    except OSError:
        return None


def command_children(pid: int) -> set[int] | None:
    try:
        entries = os.listdir(PROC)
    except OSError:
        table = _ps_table()
        if table is None:
            return None
        return {child for child, parent, state in table
                if parent == pid and not state.startswith("Z") and _session_of(child) == child}
    found: set[int] = set()
    readable = False
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            with open(f"{PROC}/{entry}/stat", encoding="ascii", errors="replace") as handle:
                stat = handle.read()
        except OSError:
            continue
        readable = True
        fields = stat.rpartition(")")[2].split()
        if len(fields) >= 4 and fields[0] != "Z" and fields[1] == str(pid) and fields[3] == entry:
            found.add(int(entry))
    return found if readable else None


def signal_sessions(sessions: set[int], signum: int) -> int:
    if not sessions:
        return 0
    try:
        entries = os.listdir(PROC)
    except OSError:
        return _signal_sessions_ps(sessions, signum)
    count = 0
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            with open(f"{PROC}/{entry}/stat", encoding="ascii", errors="replace") as handle:
                fields = handle.read().rpartition(")")[2].split()
        except OSError:
            continue
        if len(fields) < 4 or fields[0] == "Z" or not fields[3].isdigit() or int(fields[3]) not in sessions:
            continue
        try:
            os.kill(int(entry), signum)
        except (ProcessLookupError, PermissionError):
            continue
        count += 1
    return count


def _signal_sessions_ps(sessions: set[int], signum: int) -> int:
    count = 0
    for pid, _, state in _ps_table() or ():
        if state.startswith("Z") or _session_of(pid) not in sessions:
            continue
        try:
            os.kill(pid, signum)
        except (ProcessLookupError, PermissionError):
            continue
        count += 1
    return count


def end_commands(sessions: set[int], grace: float = 2.0) -> int:
    left = signal_sessions(sessions, signal.SIGTERM)
    if not left:
        return 0
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline and signal_sessions(sessions, 0):
        time.sleep(0.05)
    signal_sessions(sessions, signal.SIGKILL)
    return left


COMMAND_WATCH_SECONDS = 3.0


class _CommandWatch:

    def __init__(self, process: subprocess.Popen[Any]) -> None:
        self.process = process
        self.last: set[int] = set()
        self._stop = threading.Event()
        if os.name != "nt" and command_children(process.pid) is not None:
            threading.Thread(target=self._loop, daemon=True, name=f"commands-{process.pid}").start()

    def _loop(self) -> None:
        while self.process.poll() is None and not self._stop.wait(COMMAND_WATCH_SECONDS):
            self.note()

    def note(self) -> None:
        found = command_children(self.process.pid)
        if found is not None and self.process.poll() is None:
            self.last = found

    def stop(self) -> None:
        self._stop.set()


def watch_commands(process: subprocess.Popen[Any]) -> None:
    setattr(process, "_zcb_commands", _CommandWatch(process))


def commands_of(process: subprocess.Popen[Any]) -> set[int]:
    watch = getattr(process, "_zcb_commands", None)
    if watch is None:
        return command_children(process.pid) or set()
    watch.note()
    return set(watch.last)


def _end_group(process: subprocess.Popen[Any]) -> None:
    if os.name == "nt" or process.poll() is None:
        return
    if _group_alive(process.pid):
        _terminate(process)
        return
    left = end_commands(commands_of(process))
    if left:
        log.warning("pid %s exited and left %d process(es) of its commands running; ended", process.pid, left)


def _close_pipes(process: subprocess.Popen[Any], grace: float = 1.0) -> None:
    def close(stream: Any) -> None:
        try:
            stream.close()
        except (OSError, ValueError):
            pass

    closers = []
    for stream in (process.stdout, process.stderr):
        if stream is not None:
            closer = threading.Thread(target=close, args=(stream,), daemon=True, name=f"close-pipe-{process.pid}")
            closer.start()
            closers.append(closer)
    deadline = time.monotonic() + grace
    for closer in closers:
        closer.join(timeout=max(0.0, deadline - time.monotonic()))
    if any(closer.is_alive() for closer in closers):
        log.info("pid %s: a process outside its group still holds its output; not waiting for it", process.pid)


class ClaudeRunner:

    def __init__(
        self,
        *,
        claude_bin: str,
        projects_dir: Path,
        logs_dir: Path,
        allowed_dirs: tuple[str, ...],
        allowed_tools: tuple[str, ...] = DEFAULT_ALLOWED_TOOLS,
        permission_mode: str = DEFAULT_PERMISSION_MODE,
        setting_sources: str = DEFAULT_SETTING_SOURCES,
        idle_timeout: float = 900.0,
        total_timeout: float = 12 * 3600.0,
        base_env: Mapping[str, str] | None = None,
        account: Callable[[], tuple[str, str | None]] | None = None,
        extra_mcp_key: Path | None = None,
        pricing: Pricing | None = None,
        entrypoint: str = ENTRYPOINT,
    ) -> None:
        self.entrypoint = entrypoint
        if permission_mode not in PERMISSION_MODES:
            raise ValueError(f"unsupported permission mode: {permission_mode}")
        self.claude_bin = claude_bin
        self.projects_dir = Path(projects_dir)
        self.logs_dir = Path(logs_dir)
        self.allowed_dirs = tuple(dict.fromkeys(allowed_dirs))
        self.allowed_tools = tuple(dict.fromkeys(allowed_tools))
        self.permission_mode = permission_mode
        self.setting_sources = setting_sources
        self.extra_mcp_key = extra_mcp_key
        self.pricing = pricing
        self._account = account or (lambda: (LOGIN, None))
        self.last_account = LOGIN
        self.idle_timeout = idle_timeout
        self.total_timeout = total_timeout
        self._base_env = dict(os.environ if base_env is None else base_env)
        self._lock = threading.RLock()
        self._processes: dict[str, subprocess.Popen[str]] = {}
        self._inputs: dict[str, _InputChannel] = {}
        self._clocks = TurnClocks()
        self._waits: dict[str, dict[str, Path]] = {}
        self._stop_requested: set[str] = set()
        self._permissions: dict[str, dict[str, tuple[PermissionAsk, threading.Timer, TurnCallbacks]]] = {}
        self._read_hooks: dict[str, list[tuple[int, Callable[[], None]]]] = {}
        self._read_count: dict[str, int] = {}
        self._side_waiters: dict[str, tuple[str, queue.Queue[dict[str, Any]]]] = {}
        self._foreground: dict[str, dict[str, str]] = {}
        self._shell: dict[str, ShellAgents] = {}
        self._moves_asked: dict[str, set[str]] = {}
        self._move_requests: dict[str, str] = {}
        self._made_way: dict[str, bool] = {}
        self._moves_refused: set[str] = set()
        self._nudges: dict[str, set[int]] = {}


    def transcript_path(self, cli_session_id: str) -> Path | None:
        return find_transcript(self.projects_dir, cli_session_id)

    def build_env(self) -> dict[str, str]:
        env = child_env(self._base_env)
        env["CLAUDE_CODE_ENTRYPOINT"] = self.entrypoint
        env["MCP_TIMEOUT"] = str(MCP_STARTUP_MS)
        for key, value in CLAUDE_NO_AUTO_UPDATE.items():
            env[key] = self._base_env.get(key, value)
        return env

    def _env_for_account(self, account: tuple[str, str | None] | None = None) -> tuple[str, dict[str, str]]:
        label, token = account if account is not None else self._account()
        env = self.build_env()
        env[FILE_CHECKPOINTS_ENV] = "1"
        if token:
            env[TOKEN_ENV] = token
        elif label != LOGIN:
            raise AccountTokenMissing(label)
        else:
            env.pop(TOKEN_ENV, None)
        if account is None:
            self.last_account = label
        return label, env

    def fork_thread(
        self, session_id: str, cwd: str, name: str | None = None, *, keep_until: str | None = None,
        timeout: float = 120.0,
    ) -> str:
        new_id = self._local_resume(session_id, cwd, ["--fork-session"], keep_until, timeout)
        if new_id is None or new_id == session_id:
            raise RuntimeError(tr("claude --fork-session 没有报出新会话"))
        return new_id

    def rewind(self, session_id: str, cwd: str, keep_until: str, *, timeout: float = 120.0) -> None:
        self._local_resume(session_id, cwd, [], keep_until, timeout)

    def _local_resume(
        self, session_id: str, cwd: str, extra: list[str], keep_until: str | None, timeout: float,
    ) -> str | None:
        args = [
            self.claude_bin, "--resume", session_id, *extra,
            *(["--resume-session-at", keep_until] if keep_until else []),
            "--print", LOCAL_RESUME_COMMAND, "--output-format", "stream-json", "--verbose",
            "--tools", "", "--setting-sources", self.setting_sources,
        ]
        _label, env = self._env_for_account()
        completed = subprocess.run(
            args, cwd=cwd, env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, stdin=subprocess.DEVNULL,
        )
        reported: str | None = None
        turns: Any = None
        for line in completed.stdout.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("type") == "system" and event.get("subtype") == "init":
                value = event.get("session_id")
                reported = value if isinstance(value, str) and value else reported
            elif event.get("type") == "result":
                turns = event.get("num_turns")
        if reported is None:
            raise RuntimeError(
                (completed.stderr or completed.stdout or "claude --resume reported no session").strip()[:500]
            )
        if turns:
            raise RuntimeError(
                tr('分叉时后端跑了 {turns} 轮（本应 0 轮，只复制会话）。已不切换绑定，请检查 Claude Code 版本行为。', turns=turns)
            )
        return reported

    def list_models(self, *, timeout: float = 60.0) -> list[ModelInfo]:
        args = [
            self.claude_bin, "--print", "--input-format", "stream-json",
            "--output-format", "stream-json", "--verbose", "--tools", "",
            "--no-session-persistence", "--setting-sources", self.setting_sources,
        ]
        _label, env = self._env_for_account()
        completed = subprocess.run(
            args, cwd=str(self.logs_dir if self.logs_dir.is_dir() else Path.home()), env=env,
            input='{"type":"control_request","request_id":"1","request":{"subtype":"initialize"}}\n',
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
        for line in completed.stdout.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("type") != "control_response":
                continue
            response = event.get("response")
            inner = response.get("response") if isinstance(response, dict) else None
            catalogue = parse_claude_models(inner)
            if catalogue:
                return catalogue
        raise RuntimeError(
            (completed.stderr or completed.stdout or "claude reported no model catalogue").strip()[:500]
        )

    def refresh_credentials(self, config_dir: Path, *, timeout: float = 60.0) -> None:
        env = self.build_env()
        env["CLAUDE_CONFIG_DIR"] = str(config_dir)
        env.pop(TOKEN_ENV, None)
        subprocess.run(
            [self.claude_bin, "--print", "/usage", "--tools", "", "--no-session-persistence",
             "--setting-sources", self.setting_sources],
            cwd=str(self.logs_dir if self.logs_dir.is_dir() else Path.home()),
            env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, stdin=subprocess.DEVNULL,
        )

    def build_args(
        self,
        *,
        cli_session_id: str,
        resume: bool,
        display_name: str | None,
        model: str | None,
        effort: str | None = None,
        autocompact: int | None = None,
        permission_mode: str | None = None,
    ) -> list[str]:
        mode = permission_mode or self.permission_mode
        args = [self.claude_bin]
        args.extend(["--resume", cli_session_id] if resume else ["--session-id", cli_session_id])
        if display_name and not resume:
            args.extend(["--name", display_name[:120]])
        if self.allowed_dirs:
            args.extend(["--add-dir", *self.allowed_dirs])
        tools = list(self.allowed_tools)
        mcp = extra_mcp.declaration(self.extra_mcp_key)
        if mcp is not None:
            args.extend(["--mcp-config", json.dumps({"mcpServers": {extra_mcp.server_name(): {"type": "stdio", **mcp}}})])
            tools.extend(extra_mcp.claude_tool_names())
        if mode == "manual":
            tools = [name for name in tools if name in MANUAL_ALLOWED_TOOLS or extra_mcp.is_claude_tool(name)]
            args.extend(["--permission-prompt-tool", "stdio"])
        if tools:
            args.extend(["--allowedTools", *tools])
        args.extend(["--disallowedTools", *disallowed_tools(mode)])
        if model:
            args.extend(["--model", model])
        if effort:
            args.extend(["--effort", effort])
        if autocompact:
            args.extend(["--autocompact", str(int(autocompact) + CLAUDE_COMPACT_RESERVE)])
        args.extend(
            [
                "--print",
                "--output-format", "stream-json",
                "--input-format", "stream-json",
                "--replay-user-messages",
                "--verbose",
                "--setting-sources", self.setting_sources,
                "--permission-mode", mode,
            ]
        )
        return args


    def restart_clock(self, turn_id: str) -> None:
        self._clocks.restart(turn_id)

    def is_active(self, turn_id: str) -> bool:
        with self._lock:
            process = self._processes.get(turn_id)
        return process is not None and process.poll() is None

    def send_input(
        self, turn_id: str, text: str, on_read: Callable[[], None] | None = None, *, nudge: bool = False,
    ) -> bool:
        with self._lock:
            if turn_id in self._stop_requested:
                return False
            channel = self._inputs.get(turn_id)
            position = channel.send(text) if channel is not None else 0
            if position and on_read is not None and channel is not None:
                _watch_read(self._read_hooks, self._read_count, turn_id, channel.message_count, on_read)
            if position and nudge and channel is not None:
                self._nudges.setdefault(turn_id, set()).add(channel.message_count)
            elif position and channel is not None:
                steps = list(self._foreground.get(turn_id, {}))
                self._make_way(turn_id, channel, steps)
                asked = self._moves_asked.get(turn_id, set())
                self._made_way[turn_id] = turn_id not in self._moves_refused and any(step in asked for step in steps)
        with self._lock:
            waiting = bool(self._waits.get(turn_id))
        if position and waiting and channel is not None:
            threading.Thread(
                target=self._wake, args=(turn_id, channel, position), daemon=True, name=f"wake-{turn_id[:8]}",
            ).start()
        return bool(position)

    def _wake(self, turn_id: str, channel: _InputChannel, position: int) -> None:
        channel.wait_written(position, timeout=5.0)
        time.sleep(WAKE_SETTLE_SECONDS)
        with self._lock:
            for wake_file in self._waits.get(turn_id, {}).values():
                try:
                    wake_file.touch()
                except OSError:
                    log.exception("turn %s: could not end a wait", turn_id)

    def _end_wait(self, turn_id: str, tool_use_id: Any = None) -> None:
        with self._lock:
            waits = self._waits.get(turn_id, {})
            ended = list(waits) if tool_use_id is None else [tool_use_id] if tool_use_id in waits else []
            for key in ended:
                waits.pop(key).unlink(missing_ok=True)
            if not waits:
                self._waits.pop(turn_id, None)

    def is_waiting(self, turn_id: str) -> bool:
        with self._lock:
            return bool(self._waits.get(turn_id))

    def made_way(self, turn_id: str) -> bool:
        with self._lock:
            return self._made_way.get(turn_id, False)

    def _followup_unread(self, turn_id: str, channel: _InputChannel, replayed: int) -> bool:
        with self._lock:
            nudges = self._nudges.get(turn_id, set())
            return any(number not in nudges for number in range(replayed + 1, channel.message_count + 1))

    def _make_way(self, turn_id: str, channel: _InputChannel, tool_use_ids: list[str]) -> int:
        sent = 0
        with self._lock:
            if turn_id in self._moves_refused:
                return 0
            asked = self._moves_asked.setdefault(turn_id, set())
            waits = self._waits.get(turn_id, {})
            for tool_use_id in tool_use_ids:
                if tool_use_id in asked or tool_use_id in waits:
                    continue
                request_id = uuid.uuid4().hex
                if not channel.control({"subtype": "background_tasks", "tool_use_id": tool_use_id}, request_id=request_id):
                    break
                asked.add(tool_use_id)
                self._move_requests[request_id] = turn_id
                sent += 1
                log.info("turn %s: asked Claude to move step %s to the background for a follow-up", turn_id, tool_use_id)
        return sent

    def _step_over(self, turn_id: str, *, tool_use_id: Any = None, task_id: str | None = None) -> None:
        with self._lock:
            steps = self._foreground.get(turn_id)
            for key, value in list((steps or {}).items()):
                if key == tool_use_id or task_id is not None and value == task_id:
                    del steps[key]

    def _move_answered(self, turn_id: str, event: Mapping[str, Any]) -> bool:
        response = event.get("response") if isinstance(event.get("response"), dict) else {}
        request_id = response.get("request_id")
        with self._lock:
            asked_for = self._move_requests.pop(str(request_id), None) if request_id else None
        if asked_for is None:
            return False
        if response.get("subtype") == "success":
            body = response.get("response") if isinstance(response.get("response"), dict) else {}
            log.info("turn %s: background_tasks answered: %s", turn_id,
                     "step moved" if body.get("backgrounded") is True else "nothing moved")
            return True
        with self._lock:
            first = asked_for not in self._moves_refused
            self._moves_refused.add(asked_for)
        if first:
            log.warning("turn %s: Claude Code refused background_tasks (%s); follow-ups wait for the running "
                        "step for the rest of this turn", turn_id, str(response.get("error") or response.get("subtype"))[:200])
        return True

    def turn_started(self, turn_id: str) -> bool:
        with self._lock:
            return turn_id in self._inputs

    def stop(self, turn_id: str) -> bool:
        with self._lock:
            process = self._processes.get(turn_id)
            channel = self._inputs.get(turn_id)
        if process is None or process.poll() is not None:
            return False
        with self._lock:
            self._stop_requested.add(turn_id)
        if channel is not None and channel.control({"subtype": "interrupt", "cancel_queued": True}):
            threading.Thread(
                target=self._force_stop, args=(process,), daemon=True, name=f"stop-{turn_id[:8]}",
            ).start()
            return True
        _terminate(process)
        return True

    @staticmethod
    def _force_stop(process: subprocess.Popen[Any]) -> None:
        try:
            process.wait(timeout=STOP_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            _terminate(process)

    def stop_all(self) -> int:
        with self._lock:
            turn_ids = list(self._processes)
        return sum(1 for turn_id in turn_ids if self.stop(turn_id))


    def side_question(
        self, *, question: str, cli_session_id: str, cwd: str, turn_id: str | None = None,
        model: str | None = None, effort: str | None = None, timeout: float = SIDE_QUESTION_SECONDS,
        account: tuple[str, str | None] | None = None,
    ) -> SideAnswer:
        request_id = uuid.uuid4().hex
        request = {"subtype": "side_question", "question": question}
        with self._lock:
            channel = self._inputs.get(turn_id) if turn_id else None
        if channel is not None and turn_id:
            waiter: queue.Queue[dict[str, Any]] = queue.Queue()
            with self._lock:
                self._side_waiters[request_id] = (turn_id, waiter)
            try:
                if channel.control(request, request_id=request_id):
                    try:
                        event = waiter.get(timeout=timeout)
                    except queue.Empty:
                        return SideAnswer(None, tr("{seconds} 秒内没有答复。", seconds=int(timeout)))
                    if not event.get("retry"):
                        return _side_answer(event)
            finally:
                with self._lock:
                    self._side_waiters.pop(request_id, None)
        transcript = self.transcript_path(cli_session_id)
        if transcript is None:
            return SideAnswer(None, tr("这个会话还没有记录，先跑一轮再旁问。"))
        before = cost_baseline(transcript)
        event, why = self._control_once(cli_session_id, cwd, request, model=model, effort=effort, timeout=timeout, log_name="btw",
                                        account=account)
        answer = _side_answer(event) if event is not None else SideAnswer(None, why)
        after = cost_baseline(transcript)
        if self.pricing is None and answer.text is not None and before is not None and after is not None and after >= before:
            answer = replace(answer, cost_usd=after - before)
        return answer

    def _control_once(
        self, cli_session_id: str, cwd: str, request: Mapping[str, Any], *, model: str | None = None,
        effort: str | None = None, timeout: float = 120.0, log_name: str = "control",
        account: tuple[str, str | None] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        request_id = uuid.uuid4().hex
        _account, env = self._env_for_account(account)
        args = self.build_args(cli_session_id=cli_session_id, resume=True, display_name=None, model=model, effort=effort)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        stderr_tail: list[str] = []
        found: dict[str, Any] | None = None
        why = ""
        with (self.logs_dir / f"{log_name}-{request_id}.jsonl").open("w", encoding="utf-8") as raw:
            process = subprocess.Popen(
                args, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", bufsize=1, **spawn_kwargs(),
            )
            assert process.stderr is not None and process.stdout is not None and process.stdin is not None
            threading.Thread(target=self._drain_stderr, args=(process.stderr, stderr_tail), daemon=True).start()
            reader = _LineReader(process.stdout)
            try:
                process.stdin.write(json.dumps({"type": "control_request", "request_id": request_id, "request": dict(request)},
                                               ensure_ascii=False) + "\n")
                process.stdin.flush()
                for line in reader.lines(timeout, TurnClock(timeout).remaining):
                    raw.write(line)
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    response = event.get("response") if isinstance(event, dict) else None
                    if event.get("type") == "control_response" and isinstance(response, dict) and response.get("request_id") == request_id:
                        found = event
                        break
            except TimeoutError:
                why = tr("{seconds} 秒内没有答复。", seconds=int(timeout))
            except (OSError, ValueError) as exc:
                why = f"{type(exc).__name__}: {exc}"
            finally:
                try:
                    process.stdin.close()
                except (OSError, ValueError):
                    pass
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    _terminate(process)
                else:
                    _end_group(process)
                reader.abandoned = True
                _close_pipes(process)
        if found is None and not why:
            why = "".join(stderr_tail).strip()[-1000:] or tr("CLI 没有答复就退出了。")
        return found, why

    def rewind_files(self, cli_session_id: str, cwd: str, user_message_id: str, *, dry_run: bool) -> FileRewind:
        event, why = self._control_once(
            cli_session_id, cwd, {"subtype": "rewind_files", "user_message_id": user_message_id, "dry_run": dry_run},
            log_name="rewind-files",
        )
        if event is None:
            raise RuntimeError(why)
        response = event.get("response") if isinstance(event.get("response"), dict) else {}
        if response.get("subtype") == "error":
            raise RuntimeError(str(response.get("error") or tr("CLI 报错，没有给出原因")))
        body = response.get("response") if isinstance(response.get("response"), dict) else {}
        files = body.get("filesChanged")
        return FileRewind(
            possible=body.get("canRewind") is True,
            why=str(body.get("error") or ""),
            files=tuple(str(path) for path in files) if isinstance(files, list) else (),
            insertions=body.get("insertions") if isinstance(body.get("insertions"), int) else None,
            deletions=body.get("deletions") if isinstance(body.get("deletions"), int) else None,
            skipped=body.get("skippedLinks") if isinstance(body.get("skippedLinks"), int) else 0,
        )

    def _await_mcp(self, turn_id: str, channel: "_InputChannel", reader: "_LineReader", raw: TextIO) -> None:
        deadline = time.monotonic() + MCP_READY_SECONDS
        reconnected = False
        status, error = "", ""
        name = extra_mcp.server_name()
        while time.monotonic() < deadline:
            self._check_not_stopped(turn_id)
            request_id = uuid.uuid4().hex
            answer = (self._control_answer(reader, raw, request_id, deadline)
                      if channel.control({"subtype": "mcp_status"}, request_id) else None)
            if answer is None:
                self._check_not_stopped(turn_id)
                raise McpNotReady(tr(MCP_CHECK) + tr("CLI 没有回答 MCP 状态查询（多半已经退出），这次没发"))
            servers = (answer.get("response") or {}).get("mcpServers") if answer.get("subtype") == "success" else None
            if not isinstance(servers, list):
                log.warning("turn %s: mcp_status not answered as expected; the tick goes unchecked: %s", turn_id, answer)
                break
            mine = next((server for server in servers if isinstance(server, dict)
                         and server.get("name") == name), None)
            status = str((mine or {}).get("status") or "missing")
            error = str((mine or {}).get("error") or "")
            if status == "connected":
                break
            if status == "pending":
                time.sleep(1.0)
                continue
            if reconnected:
                break
            reconnected = True
            request_id = uuid.uuid4().hex
            channel.control({"subtype": "mcp_reconnect", "serverName": name}, request_id)
            self._control_answer(reader, raw, request_id, time.monotonic() + MCP_READY_SECONDS)
            deadline = time.monotonic() + MCP_READY_SECONDS
        else:
            status = status or "pending"
        self._check_not_stopped(turn_id)
        if status in ("", "connected"):
            return
        raise McpNotReady(tr(MCP_CHECK) + tr("Bot 的 MCP 服务 {name} 没连上（{status}{error}），没有它的工具，请求会把整段缓存重写，这次没发",
                                             name=name, status=status,
                                             error=tr("：{why}", why=error[:200]) if error else ""))

    def _check_not_stopped(self, turn_id: str) -> None:
        with self._lock:
            stopped = turn_id in self._stop_requested
        if stopped:
            raise McpNotReady(tr(MCP_CHECK) + tr("等待期间收到停止，这次没发"))

    @staticmethod
    def _control_answer(reader: "_LineReader", raw: TextIO, request_id: str, deadline: float) -> dict[str, Any] | None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        try:
            for line in reader.lines(remaining, TurnClock(remaining).remaining):
                raw.write(line)
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                answer = event.get("response") if isinstance(event, dict) and event.get("type") == "control_response" else None
                if isinstance(answer, dict) and answer.get("request_id") == request_id:
                    return answer
        except TimeoutError:
            return None
        return None

    def _side_answered(self, event: Mapping[str, Any]) -> None:
        response = event.get("response")
        request_id = response.get("request_id") if isinstance(response, dict) else None
        with self._lock:
            entry = self._side_waiters.pop(str(request_id), None) if request_id else None
        if entry is not None:
            entry[1].put(dict(event))


    def _permission_asked(
        self, turn_id: str, channel: _InputChannel, event: Mapping[str, Any], callbacks: TurnCallbacks,
        *, commands: bool = False,
    ) -> None:
        request = event.get("request") if isinstance(event.get("request"), dict) else {}
        request_id = str(event.get("request_id") or "")
        if request.get("tool_name") in HOST_UNAVAILABLE_TOOLS:
            channel.respond(request_id, {"behavior": "deny", "message": plain_question(i18n.current())})
            return
        tool_input = request.get("input") if isinstance(request.get("input"), dict) else {}
        if commands and request.get("tool_name") == "Bash" and task_commands.lone_call(tool_input.get("command")):
            channel.respond(request_id, {"behavior": "allow", "updatedInput": dict(tool_input)})
            return
        ask = PermissionAsk(
            request_id=request_id, tool_name=str(request.get("tool_name") or "?"), tool_input=tool_input,
            description=str(request.get("description") or ""), tool_use_id=str(request.get("tool_use_id") or ""),
            suggestions=permission_rules(request.get("permission_suggestions")),
        )
        if callbacks.on_permission is None:
            self._shell_denied(turn_id, ask.tool_use_id)
            channel.respond(request_id, {"behavior": "deny", "message": NOBODY_TO_ASK})
            return
        timer = threading.Timer(PERMISSION_TIMEOUT_SECONDS, self._permission_expired, args=(turn_id, request_id))
        timer.daemon = True
        with self._lock:
            self._permissions.setdefault(turn_id, {})[request_id] = (ask, timer, callbacks)
        timer.start()
        try:
            callbacks.on_permission(ask)
        except Exception:
            log.exception("turn %s: could not announce a permission request; refusing it", turn_id)
            self.answer_permission(turn_id, request_id, allow=False, note=NOBODY_TO_ASK)

    def _shell_denied(self, turn_id: str, tool_use_id: str) -> None:
        with self._lock:
            agents = self._shell.get(turn_id)
        if agents is not None and tool_use_id:
            agents.denied(tool_use_id)

    def pending_permissions(self, turn_id: str) -> list[PermissionAsk]:
        with self._lock:
            return [ask for ask, _timer, _callbacks in self._permissions.get(turn_id, {}).values()]

    def answer_permission(self, turn_id: str, request_id: str, *, allow: bool, note: str = "", remember: bool = False) -> bool:
        with self._lock:
            entry = self._permissions.get(turn_id, {}).pop(request_id, None)
            channel = self._inputs.get(turn_id)
        if entry is None or channel is None:
            return False
        ask, timer, _callbacks = entry
        timer.cancel()
        if not allow:
            self._shell_denied(turn_id, ask.tool_use_id)
        body: dict[str, Any] = (
            {"behavior": "allow", "updatedInput": dict(ask.tool_input)} if allow
            else {"behavior": "deny", "message": note or DENIED_BY_USER}
        )
        if allow and remember and ask.suggestions:
            body["updatedPermissions"] = [dict(item) for item in ask.suggestions]
        return channel.respond(request_id, body)

    def _permission_expired(self, turn_id: str, request_id: str) -> None:
        with self._lock:
            entry = self._permissions.get(turn_id, {}).get(request_id)
        if entry is None:
            return
        ask, _timer, callbacks = entry
        if self.answer_permission(turn_id, request_id, allow=False, note=NOBODY_ANSWERED) and callbacks.on_permission_expired:
            try:
                callbacks.on_permission_expired(ask)
            except Exception:
                log.exception("turn %s: could not say a permission request expired", turn_id)

    def _request_withdrawn(self, turn_id: str, request_id: str) -> None:
        with self._lock:
            entry = self._permissions.get(turn_id, {}).pop(request_id, None)
            stopping = turn_id in self._stop_requested
        if entry is None:
            return
        ask, timer, callbacks = entry
        timer.cancel()
        log.info("turn %s: the CLI withdrew request %s", turn_id, request_id)
        if callbacks.on_permission_withdrawn and not stopping:
            try:
                callbacks.on_permission_withdrawn(ask)
            except Exception:
                log.exception("turn %s: could not say a permission request was withdrawn", turn_id)


    def _hook_callback(
        self, turn_id: str, channel: _InputChannel, event: Mapping[str, Any], main_bash: Mapping[str, str],
        replayed: int, *, say: bool = False,
    ) -> None:
        request = event.get("request") if isinstance(event.get("request"), dict) else {}
        request_id = event.get("request_id")
        if request.get("subtype") != "hook_callback":
            log.warning("turn %s: unexpected control request %r from Claude", turn_id, request.get("subtype"))
            channel.respond(request_id, {})
            return
        data = request.get("input") if isinstance(request.get("input"), dict) else {}
        arguments = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
        command = str(arguments.get("command") or "")
        tool_use_id = request.get("tool_use_id") or data.get("tool_use_id")
        if (
            request.get("callback_id") == WAIT_HOOK_ID and data.get("tool_name") == "Bash"
            and not data.get("agent_id") and not arguments.get("run_in_background")
            and isinstance(tool_use_id, str) and main_bash.get(tool_use_id) == command
        ):
            wake_file = self.logs_dir.parent / "wake" / f"{turn_id}-{tool_use_id}"
            rewritten = wakeable_wait(command, str(wake_file), language=i18n.current(), say=say)
            if rewritten is not None:
                wake_file.parent.mkdir(parents=True, exist_ok=True)
                wake_file.unlink(missing_ok=True)
                with self._lock:
                    self._waits.setdefault(turn_id, {})[tool_use_id] = wake_file
                log.info("turn %s: wait `%s` will end on a new message", turn_id, command[:80])
                channel.respond(request_id, {"hookSpecificOutput": {
                    "hookEventName": "PreToolUse", "updatedInput": {**arguments, "command": rewritten},
                }})
                if channel.message_count > replayed:
                    threading.Thread(
                        target=self._wake, args=(turn_id, channel, channel.last_sent), daemon=True,
                        name=f"wake-{turn_id[:8]}",
                    ).start()
                return
        channel.respond(request_id, {})


    def run_turn(
        self,
        *,
        turn_id: str,
        cwd: str,
        prompt: str,
        cli_session_id: str,
        display_name: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        callbacks: TurnCallbacks | None = None,
        wake_waits: bool = False,
        autocompact: int | None = None,
        permission_mode: str | None = None,
        extra_env: Mapping[str, str] | None = None,
        mcp_ready: bool = False,
        command: bool = False,
        account: tuple[str, str | None] | None = None,
    ) -> TurnResult:
        callbacks = callbacks or TurnCallbacks()
        mode = permission_mode or self.permission_mode
        resume = self.transcript_path(cli_session_id) is not None
        args = self.build_args(
            cli_session_id=cli_session_id, resume=resume, display_name=display_name,
            model=model, effort=effort, autocompact=autocompact, permission_mode=mode,
        )
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        raw_path = self.logs_dir / f"{turn_id}.jsonl"

        observed_session: str | None = None
        observed_model: str | None = None
        requested_model: str | None = None
        effective_mode: str | None = None
        thinking_seen = False
        status_snapshot = TurnStatus_()
        subagents = _Subagents()
        subagent_summary: SubagentSummary | None = None
        shell = ShellAgents()
        with self._lock:
            self._shell[turn_id] = shell
        fallback_seen: str | None = None
        compact_failure: str | None = None
        boundaries_seen: set[str] = set()
        compacting = is_compaction(prompt)
        auto_compactions = 0
        last_text: str | None = None
        pending_progress: str | None = None
        pending_update: str | None = None
        said_in: str | None = None
        step_owed: str | None = None
        steps_at_result: set[str] = set()
        completed_texts: list[str] = []
        errors: list[str] = []
        stderr_tail: list[str] = []
        replayed = 0
        replayed_at_result = 0
        results = 0
        result_seen = False
        result_error = False
        background: set[str] = set()
        announced = AnnouncedWork()
        hold_until: float | None = None
        held_queued: int | None = None
        segment_open = False
        stopped = False
        context_used: int | None = None
        context_window: int | None = None
        cache: tuple[int, int, int, str | None] | None = None
        cost: float | None = None
        turn_usage: dict[str, Any] | None = None
        subagent_usage: dict[str, tuple[str | None, dict[str, Any]]] = {}
        tasks = TaskTracker()
        stale = StaleTaskResults()
        written: list[str] = []
        edited: list[str] = []
        rate_limits: dict[str, dict[str, Any]] | None = None
        limit_state: dict[str, Any] | None = None
        stop_asked = False
        num_turns: int | None = None
        error_status: int | None = None
        model_replied = False
        process: subprocess.Popen[str] | None = None
        exit_code: int | None = None
        channel: _InputChannel | None = None
        early: _LineReader | None = None
        reader: _LineReader | None = None
        failure: str | None = None
        timed_out = False
        wait_said = False
        awaiting_background = False
        printed_alone = False
        named: Any = None
        terminal: Any = None
        described: Any = None
        session_reset = False
        account, env = self._env_for_account(account)
        env = turn_env(env, extra_env)
        seeds = read_state_seeds(self.transcript_path(cli_session_id)) if resume else []
        if seeds:
            log.info("turn %s: seeding read state for %d already-reported file(s)", turn_id, len(seeds))

        try:
            with raw_path.open("w", encoding="utf-8") as raw:
                process = subprocess.Popen(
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
                watch_commands(process)
                channel = _InputChannel(process)
                assert process.stderr is not None
                threading.Thread(
                    target=self._drain_stderr, args=(process.stderr, stderr_tail), daemon=True
                ).start()
                if wake_waits:
                    channel.control({"subtype": "initialize", "hooks": {"PreToolUse": [{
                        "matcher": "Bash", "hookCallbackIds": [WAIT_HOOK_ID],
                    }]}})
                if mcp_ready and extra_mcp.offered(self.extra_mcp_key):
                    with self._lock:
                        self._processes[turn_id] = process
                        self._inputs[turn_id] = channel
                    if not wake_waits:
                        channel.control({"subtype": "initialize"})
                    assert process.stdout is not None
                    early = _LineReader(process.stdout)
                    self._await_mcp(turn_id, channel, early, raw)
                for path, mtime in seeds:
                    channel.control({"subtype": "seed_read_state", "path": path, "mtime": mtime})
                if not channel.send(prompt):
                    raise RuntimeError("Claude closed its input before the first message")
                with self._lock:
                    self._processes[turn_id] = process
                    self._inputs[turn_id] = channel
                if callbacks.on_started:
                    callbacks.on_started(process.pid)

                assert process.stdout is not None
                reader = early if mcp_ready and early is not None else _LineReader(process.stdout)
                clock = self._clocks.start(turn_id, self.total_timeout)
                main_bash: dict[str, str] = {}
                root_tool_uses: set[str] = set()

                def background_running() -> bool:
                    if not (awaiting_background and background):
                        return False
                    try:
                        alive = bool(command_children(process.pid))
                    except Exception:
                        log.exception("turn %s: could not list the CLI's children", turn_id)
                        return False
                    if alive:
                        log.info("turn %s: quiet at a result, %d background task(s) open and a command of the CLI "
                                 "still running; not counted as stuck", turn_id, len(background))
                    return alive

                for line in reader.lines(self.idle_timeout, clock.remaining,
                                         paused=lambda: (self.is_waiting(turn_id) or bool(self.pending_permissions(turn_id))
                                                         or background_running()),
                                         until=lambda: hold_until):
                    if not line:
                        if segment_open:
                            hold_until = None
                            continue
                        log.info("turn %s: announced work did not arrive within %.0f s; ending the turn",
                                 turn_id, ANNOUNCED_GRACE_SECONDS)
                        hold_until = None
                        announced.forget()
                        if not background and channel.close_if_drained(replayed, held_queued, results):
                            break
                        continue
                    raw.write(line)
                    raw.flush()
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    if step_owed is not None and not (
                        event.get("type") == "assistant" and not isinstance(event.get("parent_tool_use_id"), str)
                        and isinstance(event.get("message"), dict) and event["message"].get("id") == step_owed
                    ):
                        step_owed = None
                        if callbacks.on_step:
                            callbacks.on_step()
                    if event.get("type") == "control_response":
                        listed = initialize_commands(event)
                        if listed is not None:
                            described = listed
                        if not self._move_answered(turn_id, event):
                            self._side_answered(event)
                        continue
                    if event.get("type") == "control_request" and (event.get("request") or {}).get("subtype") == "can_use_tool":
                        self._permission_asked(turn_id, channel, event, callbacks,
                                               commands=say_spool.SEND_ENV in (extra_env or {}))
                        continue
                    if event.get("type") == "control_cancel_request":
                        self._request_withdrawn(turn_id, str(event.get("request_id") or ""))
                        continue
                    if event.get("type") == "control_request":
                        try:
                            self._hook_callback(turn_id, channel, event, main_bash, replayed,
                                                say=say_spool.SEND_ENV in (extra_env or {}))
                        except Exception:
                            log.exception("turn %s: could not judge a hook request; letting it through", turn_id)
                            channel.respond(event.get("request_id"), {})
                        continue
                    from_subagent = isinstance(event.get("parent_tool_use_id"), str)
                    if not from_subagent and stale.consume(event):
                        log.info("turn %s: an empty result for the previous process's task, not this turn's", turn_id)
                        continue
                    if (
                        event.get("type") == "system" and event.get("subtype") == "thinking_tokens"
                        and not from_subagent and callbacks.on_thinking
                    ):
                        tokens = event.get("estimated_tokens")
                        callbacks.on_thinking(tokens if isinstance(tokens, int) and not isinstance(tokens, bool) and tokens > 0 else None)
                    if not from_subagent and (
                        event.get("type") in ("assistant", "user")
                        or event.get("type") == "system" and event.get("subtype") == "init"
                    ):
                        awaiting_background = False
                    if not from_subagent and (
                        event.get("type") == "assistant"
                        or event.get("type") == "system" and event.get("subtype") == "init"
                        or event.get("type") == "user" and event.get("isReplay") is True and _echoed_messages(event) > 0
                    ):
                        segment_open = True
                    if from_subagent and event.get("type") == "assistant":
                        message = event.get("message")
                        if isinstance(message, dict) and isinstance(message.get("usage"), dict) and isinstance(message.get("id"), str):
                            subagent_usage[message["id"]] = (actual_model(event), message["usage"])
                    if not from_subagent and event.get("type") == "assistant":
                        for item in _content_items(event):
                            arguments = item.get("input")
                            if item.get("type") == "tool_use" and isinstance(item.get("id"), str):
                                root_tool_uses.add(item["id"])
                            if item.get("type") == "tool_use" and item.get("name") == "Bash" and isinstance(arguments, dict):
                                main_bash[str(item.get("id"))] = str(arguments.get("command") or "")
                    changed = subagents.consume(event)
                    if changed is not None:
                        subagent_summary = changed
                    note_shell_calls(shell, event)
                    noted = fallback_note(event)
                    if noted:
                        fallback_seen = noted
                    if (
                        event.get("type") == "system" and event.get("subtype") == "status"
                        and event.get("compact_result") == "failed" and not from_subagent
                    ):
                        compact_failure = str(event.get("compact_error") or tr("压缩失败，CLI 没有给出原因"))
                    boundary = compact_boundary(event)
                    if (
                        boundary is not None and not compacting and boundary.trigger != "manual"
                        and boundary.uuid not in boundaries_seen
                    ):
                        if boundary.uuid:
                            boundaries_seen.add(boundary.uuid)
                        auto_compactions += 1
                        if callbacks.on_activity:
                            callbacks.on_activity(compaction_activity(boundary))

                    if event.get("type") == "user" and event.get("isReplay") is True:
                        replayed = min(replayed + _echoed_messages(event), channel.message_count)
                        with self._lock:
                            due = _reached(self._read_hooks, self._read_count, turn_id, replayed)
                        if due and pending_update and callbacks.on_update:
                            callbacks.on_update(pending_update)
                            pending_update = None
                        if due and pending_progress and callbacks.on_progress:
                            callbacks.on_progress(pending_progress)
                            pending_progress = None
                        _call_all(due, turn_id)
                    if event.get("type") == "user" and not from_subagent:
                        for item in _content_items(event):
                            if item.get("type") == "tool_result":
                                self._end_wait(turn_id, item.get("tool_use_id"))
                                self._step_over(turn_id, tool_use_id=item.get("tool_use_id"))
                                if isinstance(item.get("tool_use_id"), str) and item["tool_use_id"] in steps_at_result:
                                    steps_at_result.discard(item["tool_use_id"])
                                    if callbacks.on_step:
                                        callbacks.on_step()
                    step = foreground_step(event, root_tool_uses)
                    if step is not None:
                        with self._lock:
                            self._foreground.setdefault(turn_id, {})[step[0]] = step[1]
                        if self._followup_unread(turn_id, channel, replayed):
                            self._make_way(turn_id, channel, [step[0]])
                    left = step_left_foreground(event)
                    if left is not None:
                        self._step_over(turn_id, task_id=left)
                    if event.get("type") == "system" and isinstance(event.get("session_id"), str):
                        observed_session = event["session_id"]
                    if event.get("type") == "conversation_reset" and not from_subagent:
                        session_reset = True
                    if event.get("type") == "system" and event.get("subtype") == "init":
                        if isinstance(event.get("slash_commands"), list):
                            named = event["slash_commands"]
                        if isinstance(event.get("terminal_slash_commands"), list):
                            terminal = event["terminal_slash_commands"]
                        if isinstance(event.get("model"), str):
                            requested_model = event["model"]
                        reported = event.get("permissionMode")
                        if isinstance(reported, str):
                            effective_mode = reported
                            if not same_permission_mode(mode, reported):
                                log.warning(
                                    "turn %s: requested permission mode %s, Claude runs with %s",
                                    turn_id, mode, reported,
                                )
                    if not from_subagent and event.get("type") == "assistant" and any(
                        item.get("type") in {"thinking", "redacted_thinking"}
                        for item in _content_items(event)
                    ):
                        thinking_seen = True
                    error = None if from_subagent else event_error(event)
                    if error and error not in errors:
                        errors.append(error)
                    model_seen = None if from_subagent else actual_model(event)
                    if model_seen:
                        observed_model = model_seen
                    if not from_subagent and event.get("type") == "assistant":
                        if is_api_error_message(event):
                            error_status = api_error_status(event) if error_status is None else error_status
                        elif model_seen:
                            model_replied = True
                    if cache is None and not from_subagent:
                        cache = cache_usage(event)
                    usage = None if from_subagent else context_usage(event, observed_model)
                    if usage:
                        used, window = usage
                        context_used = used if used is not None else context_used
                        context_window = window if window is not None else context_window
                    if callbacks.on_status:
                        current = TurnStatus_(
                            requested_model=requested_model,
                            actual_model=observed_model,
                            requested_permission_mode=mode,
                            permission_mode=effective_mode,
                            thinking=thinking_seen,
                            context_used_tokens=context_used,
                            context_window_tokens=context_window,
                            subagents=subagent_summary,
                            fallback=fallback_seen,
                            shell_agents=shell.summary(),
                        )
                        if current != status_snapshot:
                            status_snapshot = current
                            callbacks.on_status(current)

                    if (command and not from_subagent and event.get("type") == "system"
                            and event.get("subtype") in LOCAL_OUTPUT_SUBTYPES):
                        printed_alone = True
                        last_text = printed_text(event.get("content")) or last_text
                        channel.close()
                    speaks = not from_subagent and says(event)
                    aside = callbacks.on_aside or callbacks.on_progress
                    if pending_update and not from_subagent and event.get("type") in ("assistant", "user", "result"):
                        if speaks and aside:
                            aside(pending_update)
                        elif callbacks.on_update:
                            callbacks.on_update(pending_update)
                        pending_update = None
                    update = None if from_subagent else progress_update(event)
                    if update and callbacks.on_update:
                        if pending_progress and callbacks.on_progress:
                            callbacks.on_progress(pending_progress)
                            pending_progress = None
                        pending_update = update
                        if has_tool_use(event):
                            (aside if speaks and aside else callbacks.on_update)(pending_update)
                            pending_update = None
                    text = None if from_subagent else assistant_text(event)
                    if text:
                        last_text = text
                        if event.get("type") == "assistant":
                            if callbacks.on_thinking:
                                callbacks.on_thinking(0)
                            if pending_progress and pending_progress != text and callbacks.on_progress:
                                callbacks.on_progress(pending_progress)
                            pending_progress = text
                    if pending_progress and has_tool_use(event) and callbacks.on_progress:
                        (aside if speaks and aside else callbacks.on_progress)(pending_progress)
                        pending_progress = None
                    if not from_subagent and has_tool_use(event):
                        reply = event["message"].get("id") if isinstance(event.get("message"), dict) else None
                        among = says_among_others(event)
                        if says(event) or among:
                            said_in = reply if isinstance(reply, str) else None
                            if step_owed is not None and step_owed == said_in:
                                step_owed = None
                            steps_at_result.update(among)
                        elif isinstance(reply, str) and reply == said_in:
                            pass
                        elif isinstance(reply, str):
                            step_owed = reply
                        elif callbacks.on_step:
                            callbacks.on_step()
                    if callbacks.on_activity:
                        for activity in tool_activities(event, cwd):
                            callbacks.on_activity(activity)
                    for path in written_paths(event, cwd):
                        if path not in written:
                            written.append(path)
                    for path in written_paths(event, cwd, EDIT_TOOLS):
                        if path not in edited:
                            edited.append(path)
                    windows = rate_limit_windows(event)
                    if windows:
                        rate_limits = windows
                    if not from_subagent and rate_limit_state(event) is not None:
                        limit_state = rate_limit_state(event)
                    announced.consume(event, background)
                    if hold_until is not None and not announced.pending():
                        hold_until = None
                    tracked = background_task(event)
                    if tracked is not None:
                        task_id, still_running = tracked
                        if still_running:
                            background.add(task_id)
                        else:
                            background.discard(task_id)
                    task_snapshot = None if from_subagent else tasks.consume(event)
                    if task_snapshot is not None and callbacks.on_tasks:
                        callbacks.on_tasks(task_snapshot)

                    if event.get("type") == "result":
                        result_seen = True
                        segment_open = False
                        results += 1
                        replayed_at_result = replayed
                        if isinstance(event.get("total_cost_usd"), (int, float)):
                            cost = float(event["total_cost_usd"])
                        if isinstance(event.get("usage"), dict):
                            turn_usage = merge_usage(turn_usage, event["usage"])
                        if last_text and (not completed_texts or completed_texts[-1] != last_text):
                            completed_texts.append(last_text)
                        if event.get("is_error") is True or turn_id in self._stop_requested:
                            result_error = event.get("is_error") is True
                            if result_error and api_error_status(event) is not None:
                                error_status = api_error_status(event)
                            channel.close()
                            break
                        origin = event.get("origin")
                        notice = (
                            isinstance(origin, dict) and origin.get("kind") == "task-notification"
                            and _empty_result(event)
                        )
                        if isinstance(event.get("num_turns"), int) and not (notice and num_turns is not None):
                            num_turns = event["num_turns"]
                        if event.get("num_turns") == 0 and not notice:
                            channel.close()
                            break
                        queued = event.get("queued_turn_count")
                        queued = queued if isinstance(queued, int) else None
                        if not background and announced.pending() and channel.drained(replayed, queued, results):
                            if hold_until is None:
                                hold_until = time.monotonic() + ANNOUNCED_GRACE_SECONDS
                            held_queued = queued
                        elif not background and channel.close_if_drained(replayed, queued, results):
                            break
                        awaiting_background = bool(background)
                        if background and not wait_said and callbacks.on_activity:
                            wait_said = True
                            callbacks.on_activity(tr(
                                "模型已回复；还有 {count} 个后台任务没报结束，这一轮先不收尾。"
                                "不想等就发 /stop，已有的回答照样会发出来。", count=len(background)))
                        if last_text and callbacks.on_progress:
                            callbacks.on_progress(last_text)
                        last_text = None
                        pending_progress = None
                exit_code, reaped = self._reap(process)
                for line in reader.rest():
                    raw.write(line)
                    try:
                        late = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(late, dict) and late.get("type") == "control_response":
                        self._side_answered(late)
                with self._lock:
                    stop_requested = turn_id in self._stop_requested
                printed_alone = printed_alone and not result_seen
                stopped = not (result_seen or printed_alone) and (stop_requested or reaped or exit_code in STOP_SIGNAL_STATUSES)
        except McpNotReady as exc:
            failure = str(exc)
        except TimeoutError as exc:
            failure = timeout_reason(exc, self.total_timeout)
            timed_out = True
            if background:
                failure += " " + tr("停下时还有 {count} 个后台任务没有报结束；CLI 退出时会把它自己起的后台任务一起停掉。",
                                    count=len(background))
        except Exception as exc:
            failure = f"{type(exc).__name__}: {exc}"
        finally:
            if channel is not None:
                channel.close()
            if process is not None and process.poll() is None:
                _terminate(process)
            elif process is not None:
                _end_group(process)
            if channel is not None:
                channel.join(timeout=5)
            for pump in (early, reader):
                if pump is not None:
                    pump.abandoned = True
            if process is not None:
                _close_pipes(process)
            self._end_wait(turn_id)
            self._clocks.end(turn_id)
            with self._lock:
                self._processes.pop(turn_id, None)
                self._inputs.pop(turn_id, None)
                if not stopped and turn_id in self._stop_requested:
                    stopped = True
                stop_asked = turn_id in self._stop_requested
                self._stop_requested.discard(turn_id)
                orphans = [waiter for asked_of, waiter in self._side_waiters.values() if asked_of == turn_id]
                self._read_hooks.pop(turn_id, None)
                self._read_count.pop(turn_id, None)
                self._foreground.pop(turn_id, None)
                self._shell.pop(turn_id, None)
                self._moves_asked.pop(turn_id, None)
                self._made_way.pop(turn_id, None)
                self._moves_refused.discard(turn_id)
                nudged = self._nudges.pop(turn_id, set())
                for request_id in [key for key, asked_for in self._move_requests.items() if asked_for == turn_id]:
                    del self._move_requests[request_id]
                unanswered = self._permissions.pop(turn_id, {})
            for _ask, timer, _callbacks in unanswered.values():
                timer.cancel()
            for waiter in orphans:
                waiter.put({"retry": True})

        if pending_update and callbacks.on_update:
            try:
                callbacks.on_update(pending_update)
            except Exception:
                log.exception("turn %s: could not show the last progress update", turn_id)

        final_text = "\n\n---\n\n".join(completed_texts) if completed_texts else last_text
        stderr_text = "".join(stderr_tail).strip()
        error_text = joined_error([failure, *errors], stderr_text)

        if failure and not result_seen:
            status: TurnStatus = "interrupted" if stopped else "failed"
        elif stopped:
            status = "interrupted"
        elif result_error or not (result_seen or printed_alone):
            status = "failed"
        else:
            status = "done"
        if printed_alone and num_turns is None:
            num_turns = 0
        if status == "failed" and not result_seen and not error_text:
            failure = error_text = silent_exit_error("Claude Code", self.claude_bin, exit_code, turn_id,
                                                     started=observed_session is not None)
        notice: str | None = None
        if channel is not None and status in ("done", "failed"):
            unread_count = sum(1 for number in range(max(replayed, 1) + 1, channel.message_count + 1) if number not in nudged)
            unanswered_count = sum(1 for number in range(max(replayed_at_result, 1) + 1, replayed + 1)
                                   if number not in nudged) if status == "done" else 0
            notice = follow_up_notice(unread_count, unanswered_count)
        if status == "done" and (timed_out and failure or notice):
            warning = " ".join(part for part in (failure, notice) if part)
            final_text = (final_text + "\n\n---\n\n" if final_text else "") + "⚠️ " + warning
        if status == "failed" and notice:
            error_text = joined_error([failure, *errors, notice], stderr_text)
        if status == "done":
            error_text = None
        if status == "done" and compact_failure and not num_turns:
            status, error_text = "failed", compact_failure
        transcript = self.transcript_path(observed_session or cli_session_id)
        local_cost: float | None = None
        unpriced: list[str] = []
        reported_total = cost
        if self.pricing is not None:
            by_model: dict[str | None, dict[str, int]] = {}
            ttl = cache[3] if cache else None
            if turn_usage is not None:
                by_model[observed_model] = anthropic_turn(turn_usage, ttl)
            for model, usage in subagent_usage.values():
                key = model or observed_model
                by_model[key] = add_counts(by_model.get(key), anthropic_turn(usage, ttl))
            priced: list[float] = []
            for model, counts in by_model.items():
                if not any(counts.values()):
                    continue
                value = self.pricing.cost(model, **counts)
                if value is None:
                    unpriced.append(model or "?")
                else:
                    priced.append(value)
            if priced:
                local_cost = sum(priced)
            else:
                unpriced = []
            cost = local_cost
        return TurnResult(
            status=status,
            final_text=final_text,
            error=error_text,
            cli_session_id=observed_session or cli_session_id,
            actual_model=observed_model,
            raw_log_path=str(raw_path),
            context_used_tokens=context_used,
            context_window_tokens=context_window,
            cost_usd=cost,
            cost_local=self.pricing is not None,
            cost_unpriced=tuple(unpriced),
            cost_total_usd=reported_total,
            written_files=tuple(written),
            changed_files=tuple(path for path in edited if path not in written),
            effort=transcript_effort(transcript) if transcript else None,
            rate_limits=rate_limits,
            rate_limit_state=limit_state,
            stop_requested=stop_asked,
            account=account,
            num_turns=num_turns,
            subagents=subagent_summary,
            fallback=fallback_seen,
            cache_read_tokens=cache[0] if cache else None,
            cache_write_tokens=cache[1] if cache else None,
            cache_input_tokens=cache[2] if cache else None,
            cache_ttl=cache[3] if cache else None,
            auto_compactions=auto_compactions,
            api_error_status=error_status if status == "failed" else None,
            model_replied=model_replied,
            commands=slash_commands(named, described, terminal),
            session_reset=session_reset,
        )


    def probe_usage(self, *, model: str | None = None, timeout: float = 90.0) -> tuple[str | None, dict[str, dict[str, Any]]]:
        if model is None:
            try:
                entry = catalog_find(self.list_models(), "haiku")
            except Exception as exc:
                log.warning("probe_usage: could not read the model list (%s); using the dated haiku id", exc)
                entry = None
            model = entry.value if entry is not None else "claude-haiku-4-5-20251001"
        args = [
            self.claude_bin, "--print", "OK",
            "--model", model,
            "--output-format", "stream-json", "--verbose",
            "--tools", "",
            "--no-session-persistence",
            "--max-budget-usd", "0.05",
            "--setting-sources", self.setting_sources,
        ]
        _label, env = self._env_for_account()
        env["CLAUDE_CODE_ENTRYPOINT"] = "sdk-cli"
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        completed = subprocess.run(
            args, cwd=str(self.logs_dir), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, stdin=subprocess.DEVNULL,
        )
        windows: dict[str, dict[str, Any]] = {}
        seen_model: str | None = None
        for line in completed.stdout.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            found = rate_limit_windows(event)
            if found:
                windows = found
            observed = actual_model(event)
            if observed:
                seen_model = observed
        if not windows:
            detail = (completed.stderr or completed.stdout or "").strip()[-500:]
            raise RuntimeError(f"probe returned no rate_limit_event (exit {completed.returncode}): {detail}")
        return seen_model or model, windows

    @staticmethod
    def _drain_stderr(stream: TextIO, chunks: list[str], cap: int = 64_000) -> None:
        total = 0
        try:
            for chunk in stream:
                chunks.append(chunk)
                total += len(chunk)
                while total > cap and len(chunks) > 1:
                    total -= len(chunks.pop(0))
        except (OSError, ValueError):
            pass

    @staticmethod
    def _reap(process: subprocess.Popen[str]) -> tuple[int | None, bool]:
        try:
            return process.wait(timeout=10), False
        except subprocess.TimeoutExpired:
            _terminate(process)
            return process.poll(), True
