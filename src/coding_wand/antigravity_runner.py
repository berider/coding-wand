
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import queue
import re
import shutil
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence, TextIO

from . import agy_hook, extra_mcp, i18n, say_spool, task_commands
from .acp_client import AcpClient, AcpError, error_text
from .claude_runner import (
    _call_all,
    _reached,
    _watch_read,
    COMPACT_PROMPT,
    DENIED_BY_USER,
    NOBODY_ANSWERED,
    NOBODY_TO_ASK,
    PERMISSION_TIMEOUT_SECONDS,
    PermissionAsk,
    SIDE_QUESTION_SECONDS,
    SideAnswer,
    SubagentSummary,
    TaskItem,
    TurnCallbacks,
    TurnResult,
    TurnStatus_,
    WAKE_SETTLE_SECONDS,
    _end_group,
    _terminate,
    child_env,
    commands_of,
    watch_commands,
    display_path,
    follow_up_notice,
    spawn_kwargs,
    wakeable_wait,
    turn_env,
    joined_error,
    exited_by_itself,
    silent_exit_error,
    TurnClocks,
    timeout_reason,
    TOTAL_LIMIT,
)
from .codex_runner import side_prompt
from .i18n import N_, tr
from .shell_agents import ShellAgents
from .model_catalog import AGY_EFFORT_SUFFIX, ModelInfo, agy_base, find, parse_agy_models
from .native_slash import entry as command_entry
from .pricing import Pricing
from .versions import AGY_NO_AUTO_UPDATE

log = logging.getLogger(__name__)

PERMISSION_MODES = ("auto", "manual")
STOP_GRACE_SECONDS = 10.0
CLOSE_GRACE_SECONDS = 15.0
SETUP_TIMEOUT_SECONDS = 90.0
CONFIG_TIMEOUT_SECONDS = 30.0
CLOSE_REQUEST_SECONDS = 5.0
METADATA_TIMEOUT_SECONDS = 60.0
PRINT_TIMEOUT_SLACK_SECONDS = 30.0
SIDE_EXCERPT_ENTRIES = 40
SIDE_EXCERPT_CHARS = 24_000
SIDE_ARGUMENT_BYTES = 120_000
MODEL_OPTION = "model"
LEVEL_OPTION = "thought_level"

USAGE_WINDOW_PREFIX = "antigravity_"
USAGE_WINDOW_LABELS: dict[str, str] = {
    f"{USAGE_WINDOW_PREFIX}gemini-5h": N_("Antigravity Gemini 5 小时窗口"),
    f"{USAGE_WINDOW_PREFIX}gemini-weekly": N_("Antigravity Gemini 周窗口"),
    f"{USAGE_WINDOW_PREFIX}3p-5h": N_("Antigravity Claude/GPT 5 小时窗口"),
    f"{USAGE_WINDOW_PREFIX}3p-weekly": N_("Antigravity Claude/GPT 周窗口"),
    f"{USAGE_WINDOW_PREFIX}gemini-argon-wtu-weekly": N_("Antigravity Argon 周窗口"),
}

MANUAL_READ_ONLY_TOOLS = frozenset({
    "view_file", "read_file", "list_dir", "find_by_name", "grep_search", "search_web", "read_url_content",
    "list_permissions", "command_status", "wait", "wait_5_seconds",
    "invoke_subagent", "manage_subagents", "send_message",
    "exit_plan_mode", "enter_plan_mode",
    "swarm", "post_message", "read_board", "swarm_wait",
})
WRITE_TOOLS = frozenset({"write_to_file", "write_file", "replace_file_content", "multi_replace_file_content", "sed_file",
                         "notebook_edit", "edit_file"})
READ_TOOLS = frozenset({"view_file", "read_file", "list_dir", "grep_search", "find_by_name"})
PATH_KEYS = ("Path", "AbsolutePath", "TargetFile", "DirectoryPath", "SearchPath", "SearchDirectory", "FilePath", "path")
QUERY_KEYS = ("Query", "Pattern", "Url", "query", "url")
STOP_REASONS = {"end_turn": "done", "max_tokens": "done", "max_turn_requests": "done", "cancelled": "interrupted",
                "refusal": "failed"}
TOOL_DONE_STATES = ("completed", "failed")
STOPPED_BY_USER = "The user stopped this run; do not continue."
WORKER_TURN_ENDED = "The run that started this worker has ended; stop here and do not retry."

WAIT_POLL_SECONDS = 1.0
REPORT_SETTLE_SECONDS = 60.0
ENDED_WORKER_GRACE_SECONDS = 600.0
ACP_SETTLE_SECONDS = 10.0
WORKER_CONFIRM_SECONDS = 3.0
WORKER_CONFIRM_POLL = 0.5
SENT_MARKER = "zcb_prompt_sent"
_WORKER_ID = re.compile(r'"conversationId"\s*:\s*"([^"\s]+)"')
_SWARM_ADDED = re.compile(r'"name"\s*:\s*"([^"]+)"[^{}]*?"conversation_id"\s*:\s*"([^"\s]+)"')
_SWARM_HELPERS = re.compile(r"^(narrator|monitor)(-\d+)?$")


def worker_starts(name: str, args: Mapping[str, Any]) -> tuple[int, list[str]]:
    if name == "invoke_subagent":
        role = args.get("Role")
        return 1, [role.strip()] if isinstance(role, str) and role.strip() else []
    if name == "swarm" and args.get("action") == "add":
        member = args.get("name")
        member = member.strip() if isinstance(member, str) else ""
        if _SWARM_HELPERS.match(member):
            return 0, []
        copies = args.get("n")
        tasks = args.get("tasks")
        count = (copies if isinstance(copies, int) and not isinstance(copies, bool) and copies > 0
                 else len(tasks) if isinstance(tasks, list) and tasks else 1)
        return count, [member] if member else []
    return 0, []


def is_report(tool_name: str, args: Mapping[str, Any], parent: str | None) -> bool:
    if tool_name == "send_message":
        return args.get("Recipient") in (None, "", parent)
    if tool_name == "post_message":
        return any(isinstance(value, str) and "@coordinator" in value for value in args.values())
    return False


_MESSAGE_SENDER = re.compile(r"\[Message\][^\n]*?\bsender=([^\s\]]+)")
_MESSAGE_TIME = re.compile(r"\[Message\][^\n]*?\btimestamp=(\S+)")
_BACKGROUND_TASK = re.compile(r"background task\b[^\n]*?\btask id\b:?\s*\"?([^\s\"]+)", re.IGNORECASE)
_TASK_HEAD_LINES = 3


_TASK_DESCRIPTION = re.compile(r"^Task Description: (.+)$", re.MULTILINE)


def task_started(content: str, session: str | None) -> str | None:
    lines = [line for line in content.splitlines()[:_TASK_HEAD_LINES] if line[:1].isalpha()]
    match = next((found for found in map(_BACKGROUND_TASK.search, lines) if found), None)
    if match is None:
        return None
    task = match.group(1).rstrip(".,;:")
    owner, _, number = task.rpartition("/task-")
    if not owner or not number.isdigit() or (session and owner != session):
        return None
    return task


def resolve_model(catalogue: Sequence[ModelInfo], model: str | None, effort: str | None) -> tuple[str | None, str | None]:
    level = (effort or "").strip().lower() or None
    if model is None:
        if level is None:
            return None, None
        entry = next((item for item in catalogue if item.is_default and item.efforts), None) or (catalogue[0] if catalogue else None)
        if entry is None or not entry.efforts:
            raise ValueError(tr("Antigravity 的默认模型不分档位，请先 `/model` 选一个模型。"))
        if level not in entry.efforts:
            raise ValueError(tr("模型 `{model}` 没有 `{effort}` 档，可选：{levels}。",
                                model=entry.value, effort=level, levels=tr("、").join(entry.efforts)))
        return None, level
    wanted = model.strip()
    entry = find(catalogue, wanted)
    if entry is None:
        raise ValueError(tr("Antigravity 没有名为 `{model}` 的模型；`/model` 可看目录。", model=wanted))
    match = AGY_EFFORT_SUFFIX.search(entry.value)
    listed = match.group(1) if match else None
    base_name = entry.value[: match.start()] if match else entry.value
    base = next((item for item in catalogue if item.value == base_name and item.efforts), None)
    level = level or listed
    if base is None:
        if level and level != listed:
            log.info("model %s has no thinking levels; running it without effort %s", entry.value, level)
        return entry.value, None
    if level is not None and level not in base.efforts:
        raise ValueError(tr("模型 `{model}` 没有 `{effort}` 档，可选：{levels}。",
                            model=base.value, effort=level, levels=tr("、").join(base.efforts)))
    return base.value, level


def split_model(model: str | None, effort: str | None) -> tuple[str | None, str | None]:
    level = (effort or "").strip().lower() or None
    if model is None or not model.strip():
        return None, level
    wanted = model.strip()
    match = AGY_EFFORT_SUFFIX.search(wanted)
    if match:
        return wanted[: match.start()], level or match.group(1)
    return wanted, level


def spelled_model(base: str | None, level: str | None) -> str | None:
    if base is None:
        return None
    if not level or AGY_EFFORT_SUFFIX.search(base):
        return base
    return f"{base}-{level}"


def _epoch(value: Any) -> int | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return int(moment.timestamp())


def usage_windows(payload: Any) -> dict[str, dict[str, Any]]:
    windows: dict[str, dict[str, Any]] = {}
    for group, bucket in _usage_buckets(payload):
        remaining = bucket.get("remaining_fraction")
        if isinstance(remaining, bool) or not isinstance(remaining, (int, float)):
            continue
        resets = _epoch(bucket.get("reset_time"))
        windows[f"{USAGE_WINDOW_PREFIX}{bucket['id']}"] = {
            "utilization": min(max(1.0 - float(remaining), 0.0), 1.0),
            "resetsAt": resets if resets is not None and resets > 0 else None,
            "label": str(bucket.get("name") or bucket["id"]),
            "group": str(group.get("name") or ""),
        }
    return windows


def _usage_buckets(payload: Any) -> list[tuple[Mapping[str, Any], Mapping[str, Any]]]:
    command = payload.get("command") if isinstance(payload, Mapping) else None
    data = command.get("data") if isinstance(command, Mapping) else None
    groups = data.get("groups") if isinstance(data, Mapping) else None
    found = []
    for group in groups if isinstance(groups, list) else ():
        buckets = group.get("buckets") if isinstance(group, Mapping) else None
        for bucket in buckets if isinstance(buckets, list) else ():
            if isinstance(bucket, Mapping) and isinstance(bucket.get("id"), str) and bucket["id"]:
                found.append((group, bucket))
    return found


def usage_bucket_names(payload: Any) -> list[str]:
    return [f"{USAGE_WINDOW_PREFIX}{bucket['id']}" for _group, bucket in _usage_buckets(payload)]


def mcp_servers(key: Path | None) -> list[dict[str, Any]]:
    mcp = extra_mcp.declaration(key)
    if mcp is None:
        return []
    return [{"name": extra_mcp.server_name(), "command": mcp["command"], "args": list(mcp["args"]),
             "env": [{"name": name, "value": value} for name, value in mcp["env"].items()]}]


def session_params(base: Mapping[str, Any], servers: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    params: dict[str, Any] = {**base, "mcpServers": list(servers)}
    names = [str(server["name"]) for server in servers if isinstance(server, Mapping) and server.get("name")]
    if names:
        params["_meta"] = {"antigravity": {"eagerMcpServers": names}}
    return params


_MCP_SERVER_KEYS = frozenset({"server", "servername"})
_MCP_TOOL_KEYS = frozenset({"tool", "toolname"})
_MCP_ARGUMENT_KEYS = frozenset({"arguments", "args"})


def _mcp_parts(args: Mapping[str, Any]) -> tuple[set[Any], set[Any], Mapping[str, Any] | None]:
    servers: set[Any] = set()
    tools: set[Any] = set()
    inner: Mapping[str, Any] | None = None
    for key, value in args.items():
        name = re.sub(r"[^a-z]", "", key.lower()) if isinstance(key, str) else ""
        if name in _MCP_SERVER_KEYS:
            servers.add(value if isinstance(value, str) else None)
        elif name in _MCP_TOOL_KEYS:
            tools.add(value if isinstance(value, str) else None)
        elif name in _MCP_ARGUMENT_KEYS and inner is None and isinstance(value, Mapping):
            inner = value
    return servers, tools, inner


def _is_extra_mcp_call(args: Mapping[str, Any]) -> bool:
    name = extra_mcp.server_name()
    if name is None:
        return False
    servers, tools, _inner = _mcp_parts(args)
    return (servers == {name} and len(tools) == 1
            and (tools <= set(extra_mcp.tool_names()) or tools <= extra_mcp.agy_tool_names()))


def says(update: Mapping[str, Any]) -> bool:
    return task_commands.says(tool_input_of(update).get("CommandLine"))


def says_among_others(update: Mapping[str, Any]) -> bool:
    line = tool_input_of(update).get("CommandLine")
    return task_commands.speaks(line) and not task_commands.says(line)


def free_in_manual(tool_name: str, args: Mapping[str, Any]) -> bool:
    return (tool_name in MANUAL_READ_ONLY_TOOLS or tool_name in extra_mcp.agy_tool_names()
            or (tool_name == "call_mcp_tool" and _is_extra_mcp_call(args)))


def decide(tool_name: str, args: Mapping[str, Any], *, mode: str, wake_file: str | None = None,
           language: str = "zh", say: bool = False) -> dict[str, Any]:
    if mode == "auto":
        command = args.get("CommandLine")
        if tool_name == "run_command" and wake_file and isinstance(command, str):
            rewritten = wakeable_wait(command, wake_file, language=language, say=say)
            if rewritten is not None:
                return {"decision": "allow", "overwrite": {"CommandLine": rewritten}}
        return {"decision": "allow"}
    if free_in_manual(tool_name, args):
        return {"decision": "auto_approve"}
    if say and tool_name == "run_command" and task_commands.lone_call(args.get("CommandLine")):
        return {"decision": "auto_approve"}
    return {"decision": "ask"}


def _one_line(value: Any, limit: int) -> str:
    compact = " ".join(str(value).split()).replace("`", "ˋ")
    return compact if len(compact) <= limit else compact[: limit - 1] + "…"


def _is_write_tool(name: str) -> bool:
    return name in WRITE_TOOLS or (not name.startswith("browser_") and any(word in name for word in ("write", "edit", "replace")))


def _tool_path(args: Mapping[str, Any]) -> str | None:
    for key in PATH_KEYS:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def _tool_query(args: Mapping[str, Any]) -> str | None:
    for key in QUERY_KEYS:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def tool_name_of(call: Mapping[str, Any]) -> str:
    name = call.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    title = call.get("title")
    return title.strip() if isinstance(title, str) and title.strip() else "tool"


def tool_input_of(call: Mapping[str, Any]) -> Mapping[str, Any]:
    for key in ("rawInput", "args"):
        value = call.get(key)
        if isinstance(value, Mapping):
            return value
    return {}


def _locations(call: Mapping[str, Any]) -> list[str]:
    found: list[str] = []
    for item in call.get("locations") if isinstance(call.get("locations"), list) else ():
        path = item.get("path") if isinstance(item, Mapping) else None
        if isinstance(path, str) and path.strip():
            found.append(path)
    return found


def is_command(call: Mapping[str, Any]) -> bool:
    return tool_name_of(call) == "run_command" or (call.get("kind") == "execute" and tool_name_of(call) != "call_mcp_tool")


def tool_activity(call: Mapping[str, Any], cwd: str) -> str | None:
    name = tool_name_of(call)
    args = tool_input_of(call)
    kind = str(call.get("kind") or "")
    path = _tool_path(args) or next(iter(_locations(call)), None)
    shown = display_path(path, cwd)
    if name == "call_mcp_tool":
        return _mcp_activity(args)
    if name == "run_command" or kind == "execute":
        command = args.get("CommandLine")
        detail = _one_line(command, 180) if isinstance(command, str) and command.strip() else tr("正在执行命令")
    elif name in READ_TOOLS or kind in ("read", "search"):
        query = _tool_query(args)
        if shown:
            detail = tr('正在读取 `{path}`', path=shown)
        elif query:
            detail = tr('正在搜索 `{query}`', query=_one_line(query, 120))
        else:
            detail = tr("正在搜索文件")
    elif _is_write_tool(name) or kind == "edit":
        detail = tr('正在写入 `{path}`', path=shown) if shown else tr("正在写入文件")
    elif name in {"search_web", "read_url_content"} or name in extra_mcp.agy_tool_names() or kind == "fetch":
        query = _tool_query(args)
        detail = tr('正在查询网页 `{query}`', query=_one_line(query, 120)) if query else tr("正在查询网页")
    else:
        detail = tr("正在调用工具")
    return f"**{_one_line(name, 80)}** · {detail}"


def _mcp_activity(args: Mapping[str, Any]) -> str:
    servers, tools, inner = _mcp_parts(args)
    if _is_extra_mcp_call(args):
        (tool,) = tools
        prefix = f"mcp_{extra_mcp.server_name()}_"
        own = tool[len(prefix):] if tool in extra_mcp.agy_tool_names() else tool
        query = _tool_query(inner) if inner is not None else None
        detail = tr('正在查询网页 `{query}`', query=_one_line(query, 120)) if query else tr("正在查询网页")
        return f"**{_one_line(own, 80)}** · {detail}"
    server = next(iter(servers)) if len(servers) == 1 else None
    tool = next(iter(tools)) if len(tools) == 1 else None
    if isinstance(server, str) and server.strip() and isinstance(tool, str) and tool.strip():
        detail = tr("正在调用 MCP 工具 `{server}` · `{tool}`", server=_one_line(server, 60), tool=_one_line(tool, 60))
    elif isinstance(server, str) and server.strip():
        detail = tr("正在调用 MCP 工具 `{server}`", server=_one_line(server, 60))
    else:
        detail = tr("正在调用 MCP 工具")
    return f"**call_mcp_tool** · {detail}"


def written_file(call: Mapping[str, Any], cwd: str) -> str | None:
    if call.get("status") != "completed":
        return None
    name = tool_name_of(call)
    if not (_is_write_tool(name) or call.get("kind") == "edit"):
        return None
    path = _tool_path(tool_input_of(call)) or next(iter(_locations(call)), None)
    if path is None:
        return None
    return path if os.path.isabs(path) else os.path.join(cwd, path)


def tool_output_text(call: Mapping[str, Any]) -> str:
    parts: list[str] = []
    for block in call.get("content") if isinstance(call.get("content"), list) else ():
        if not isinstance(block, Mapping):
            continue
        inner = block.get("content") if isinstance(block.get("content"), Mapping) else block
        text = inner.get("text")
        if isinstance(text, str) and text.strip():
            parts.append(text.strip())
    if parts:
        return "\n".join(parts)
    raw = call.get("rawOutput")
    if isinstance(raw, Mapping):
        for key in ("output", "error", "message"):
            value = raw.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    elif isinstance(raw, str) and raw.strip():
        return raw.strip()
    return ""


def short_error(stderr_lines: Sequence[str]) -> str | None:
    plain: list[str] = []
    for line in stderr_lines:
        text = line.strip()
        if text.startswith("AGY_ERROR:"):
            try:
                payload = json.loads(text[len("AGY_ERROR:"):])
            except ValueError:
                continue
            if isinstance(payload, dict) and isinstance(payload.get("short_error"), str) and payload["short_error"].strip():
                return payload["short_error"].strip()
        elif text.startswith("error:"):
            plain.append(text[len("error:"):].strip())
    return plain[-1] if plain else None


_UNREADABLE = r"⚠\ufe0f?\s*INVALID_ARGUMENT\b[^\n]*Unable to process input"
UNREADABLE_ANSWER = re.compile(rf"\A{_UNREADABLE}|\n{_UNREADABLE}[^\n]*\Z")


def unreadable_history(status: str, answers: Sequence[str], error: str | None) -> bool:
    if status == "failed":
        return "INVALID_ARGUMENT" in (error or "") and "Unable to process input" in (error or "")
    return status == "done" and any(UNREADABLE_ANSWER.search(answer.strip()) for answer in answers)


def usage_counts(usage: Any) -> dict[str, int]:
    if not isinstance(usage, Mapping):
        return {}

    def count(key: str) -> int:
        value = usage.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0

    return {
        "input_tokens": count("inputTokens"),
        "cache_read": count("cachedReadTokens"),
        "cache_write": count("cachedWriteTokens"),
        "output_tokens": count("outputTokens"),
    }


def config_value(options: Any, option_id: str) -> str | None:
    for option in options if isinstance(options, list) else ():
        if isinstance(option, Mapping) and option.get("id") == option_id:
            value = option.get("currentValue")
            return value if isinstance(value, str) and value.strip() else None
    return None


def config_choices(options: Any, option_id: str) -> list[str]:
    for option in options if isinstance(options, list) else ():
        if isinstance(option, Mapping) and option.get("id") == option_id:
            return [item["value"] for item in (option.get("options") if isinstance(option.get("options"), list) else ())
                    if isinstance(item, Mapping) and isinstance(item.get("value"), str)]
    return []


def config_settings(options: Any, base: str | None, level: str | None) -> list[tuple[str, str]]:
    settings: list[tuple[str, str]] = []
    choices = config_choices(options, MODEL_OPTION)
    if base:
        if choices and base not in choices:
            full = spelled_model(base, level) if level else next((choice for choice in choices if choice.startswith(base + "-")), None)
            if full in choices:
                return [(MODEL_OPTION, full)]
        settings.append((MODEL_OPTION, base))
    if level:
        settings.append((LEVEL_OPTION, level))
    return settings


def plan_items(update: Mapping[str, Any]) -> tuple[TaskItem, ...]:
    items: list[TaskItem] = []
    for index, entry in enumerate(update.get("entries") if isinstance(update.get("entries"), list) else ()):
        if not isinstance(entry, Mapping):
            continue
        content = entry.get("content")
        if not isinstance(content, str) or not content.strip():
            continue
        items.append(TaskItem(task_id=str(index), content=content.strip(), status=str(entry.get("status") or "pending")))
    return tuple(items)


PICTURES_HEADER = N_("随消息附带的图片（按路径读取）：")
PICTURES_ATTACHED_HEADER = N_("随消息附带的图片（已作为图片直接附上，不必再打开；路径供引用或改动文件时用）：")
IMAGE_MIME_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
                    ".webp": "image/webp"}
MAX_IMAGE_BYTES = 20 * 1024 * 1024


def image_kind(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def image_block(path: str, budget: int = MAX_IMAGE_BYTES) -> dict[str, Any] | None:
    if Path(path).suffix.lower() not in IMAGE_MIME_TYPES:
        return None
    limit = min(budget, MAX_IMAGE_BYTES)
    try:
        info = os.stat(path)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
            return None
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return None
            data = handle.read(limit + 1)
    except OSError:
        return None
    mime = image_kind(data)
    if not data or len(data) > limit or mime is None:
        return None
    return {"type": "image", "data": base64.b64encode(data).decode("ascii"), "mimeType": mime}


def available_commands(update: Mapping[str, Any]) -> tuple[dict[str, str], ...] | None:
    listed = update.get("availableCommands")
    if not isinstance(listed, list):
        return None
    entries = []
    for item in listed:
        if not isinstance(item, Mapping):
            continue
        takes = item.get("input")
        made = command_entry(item.get("name"), item.get("description"), takes.get("hint") if isinstance(takes, Mapping) else None)
        if made is not None:
            entries.append(made)
    return tuple(entries)


def _picture_list(header: str, paths: Sequence[str]) -> str:
    return tr(header) + "\n" + "\n".join(f"- {path}" for path in paths)


def prompt_text(text: str, images: Sequence[str] = (), attached: Sequence[str] = ()) -> str:
    if not images:
        return text
    shown = [path for path in images if path in attached]
    by_path = [path for path in images if path not in attached]
    lists = ([_picture_list(PICTURES_ATTACHED_HEADER, shown)] if shown else []) + (
        [_picture_list(PICTURES_HEADER, by_path)] if by_path else [])
    return text.rstrip() + "\n\n" + "\n\n".join(lists)


def prompt_blocks(text: str, images: Sequence[str] = (), *, image_ok: bool = False) -> list[dict[str, Any]]:
    attached: list[str] = []
    blocks: list[dict[str, Any]] = []
    budget = MAX_IMAGE_BYTES
    for path in dict.fromkeys(images) if image_ok else ():
        block = image_block(path, budget)
        if block is not None:
            attached.append(path)
            blocks.append(block)
            budget -= len(block["data"]) * 3 // 4
    return [{"type": "text", "text": prompt_text(text, images, attached)}, *blocks]


def by_path(text: str, images: Sequence[str]) -> list[dict[str, Any]]:
    return [{"type": "text", "text": prompt_text(text, images)}]


def user_line(text: str, images: Sequence[str] = ()) -> dict[str, Any]:
    return {"event": "user", "message": {"content": prompt_text(text, images)}}


class HookServer:

    def __init__(self, path: Path, handler: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        self.path = Path(path)
        self._handler = handler
        self._socket: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._closed = False

    def start(self) -> None:
        if self._socket is not None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.unlink(missing_ok=True)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            listener.bind(str(self.path))
            os.chmod(self.path, 0o600)
            listener.listen(16)
        except OSError:
            listener.close()
            raise
        self._socket = listener
        self._thread = threading.Thread(target=self._serve, args=(listener,), daemon=True, name="agy-hook-server")
        self._thread.start()

    def _serve(self, listener: socket.socket) -> None:
        while not self._closed:
            try:
                connection, _address = listener.accept()
            except OSError:
                return
            threading.Thread(target=self._answer, args=(connection,), daemon=True, name="agy-hook").start()

    def _answer(self, connection: socket.socket) -> None:
        reply: dict[str, Any] = dict(agy_hook.FALLBACK)
        with connection:
            try:
                connection.settimeout(10.0)
                chunks: list[bytes] = []
                size = 0
                while b"\n" not in (chunks[-1] if chunks else b"") and size < agy_hook.MAX_REQUEST_BYTES:
                    chunk = connection.recv(65536)
                    if not chunk:
                        break
                    chunks.append(chunk)
                    size += len(chunk)
                request = json.loads(b"".join(chunks).split(b"\n", 1)[0].decode("utf-8"))
                if isinstance(request, dict):
                    reply = self._handler(request)
            except (OSError, ValueError):
                log.info("agy hook: unreadable request; answering allow")
            except Exception:
                log.exception("agy hook: handler failed; answering allow")
            try:
                connection.settimeout(10.0)
                connection.sendall(json.dumps(reply, ensure_ascii=False).encode("utf-8") + b"\n")
            except OSError:
                log.info("agy hook: client went away before the answer")

    def close(self) -> None:
        self._closed = True
        if self._socket is not None:
            try:
                self._socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self._socket.close()
            except OSError:
                pass
            self._socket = None
        self.path.unlink(missing_ok=True)


@dataclass
class _Pending:

    ask: PermissionAsk
    answer: Callable[[bool, str], None]
    timer: threading.Timer
    callbacks: TurnCallbacks


@dataclass
class _Live:

    process: subprocess.Popen[str]
    cwd: str
    permission_mode: str
    callbacks: TurnCallbacks
    wake_waits: bool
    client: AcpClient | None = None
    session_id: str | None = None
    subagent_ids: list[str] = field(default_factory=list)
    started: bool = False
    image_ok: bool = False
    outstanding: list[int] = field(default_factory=list)
    messages: int = 0
    closed: bool = False
    stop_requested: bool = False
    observed_model: str | None = None
    refused: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    refused_ids: set[str] = field(default_factory=set)
    hook_waiters: dict[str, list["queue.Queue[dict[str, Any]]"]] = field(default_factory=dict)
    hook_verdicts: dict[str, dict[str, Any]] = field(default_factory=dict)
    hook_calls: dict[str, str] = field(default_factory=dict)
    waits_made: int = 0
    wait_files: dict[tuple[str, Any, str], Path] = field(default_factory=dict)
    woken_for: int = 0
    reported: dict[str, float] = field(default_factory=dict)
    reported_at: dict[str, float] = field(default_factory=dict)
    confirmed: set[str] = field(default_factory=set)
    busy_since: float = 0.0
    worker_models: list[str] = field(default_factory=list)
    last_hook: float = 0.0
    after_response: bool = False
    echoed: int = 0
    taken: int = 0
    unread: list[int] = field(default_factory=list)
    prompt_numbers: dict[Any, int] = field(default_factory=dict)
    nudges: set[int] = field(default_factory=set)
    text_only: dict[Any, list[dict[str, Any]]] = field(default_factory=dict)
    transcript: Path | None = None
    transcript_start: int = 0
    spawn_seen: bool = False
    unrelated: set[str] = field(default_factory=set)
    language: str = "zh"
    say: bool = False


class AntigravityRunner:

    last_account = "antigravity"

    def __init__(
        self,
        *,
        agy_bin: str,
        agy_home: Path,
        logs_dir: Path,
        allowed_dirs: Sequence[str] = (),
        idle_timeout: float = 900.0,
        total_timeout: float = 12 * 3600.0,
        base_env: dict[str, str] | None = None,
        extra_mcp_key: Path | None = None,
        pricing: Pricing | None = None,
        permission_mode: str = "auto",
        hook_socket: Path | None = None,
        hooks_json: Path | None = None,
        proxy: str | None = None,
    ) -> None:
        if permission_mode not in PERMISSION_MODES:
            raise ValueError(f"permission_mode must be one of {PERMISSION_MODES}, not {permission_mode!r}")
        self.agy_bin = agy_bin
        self.agy_home = Path(agy_home)
        self.logs_dir = Path(logs_dir)
        self.allowed_dirs = tuple(allowed_dirs)
        self.idle_timeout = idle_timeout
        self.total_timeout = total_timeout
        self._base_env = dict(os.environ if base_env is None else base_env)
        self.extra_mcp_key = extra_mcp_key
        self.pricing = pricing
        self.permission_mode = permission_mode
        self.proxy = proxy
        self.hook_socket = Path(hook_socket) if hook_socket is not None else self.logs_dir.parent / "agy-hook.sock"
        self.hooks_json = Path(hooks_json) if hooks_json is not None else Path.home() / ".gemini" / "config" / "hooks.json"
        self.last_status: dict[str, Any] = {}
        self._lock = threading.RLock()
        self._turns: dict[str, _Live] = {}
        self._clocks = TurnClocks()
        self._conversations: dict[str, str] = {}
        self._ended_workers: dict[str, tuple[float, str | None]] = {}
        self._permissions: dict[str, dict[str, _Pending]] = {}
        self._waits: dict[str, dict[str, Path]] = {}
        self._read_hooks: dict[str, list[tuple[int, Callable[[], None]]]] = {}
        self._read_count: dict[str, int] = {}
        self._hook_server: HookServer | None = None
        self._hook_failed = False
        self._catalogue: list[ModelInfo] | None = None
        self._install_hook(starting=True)


    def _install_hook(self, *, starting: bool = False) -> None:
        try:
            if agy_hook.install_hook(self.hooks_json, agy_hook.hooks_entry(sys.executable, self.hook_socket),
                                     repair=starting):
                log.info("agy PreToolUse hook written to %s (group %s)", self.hooks_json,
                         agy_hook.group_name(self.hook_socket))
        except Exception as exc:
            log.warning("could not write the agy hook into %s: %s: %s", self.hooks_json, type(exc).__name__, exc)

    def build_env(self) -> dict[str, str]:
        env = child_env(self._base_env)
        env.update(AGY_NO_AUTO_UPDATE)
        for key in ("GEMINI_API_KEY", "GOOGLE_GEMINI_BASE_URL"):
            if self._base_env.get(key):
                env[key] = self._base_env[key]
        env[agy_hook.SOCKET_ENV] = str(self.hook_socket)
        if self.proxy:
            for key in ("HTTPS_PROXY", "https_proxy"):
                env[key] = self.proxy
            for key in ("NO_PROXY", "no_proxy"):
                env[key] = "localhost,127.0.0.1,::1"
        return env

    def transcript_path(self, cli_session_id: str) -> Path | None:
        if not cli_session_id:
            return None
        logs = self.agy_home / "brain" / cli_session_id / ".system_generated" / "logs"
        for name in ("transcript_full.jsonl", "transcript.jsonl"):
            if (logs / name).is_file():
                return logs / name
        conversations = self.agy_home / "conversations"
        if conversations.is_dir():
            for path in sorted(conversations.iterdir()):
                if cli_session_id in path.name and path.is_file():
                    return path
        return None

    def conversation_db(self, conversation: str) -> Path | None:
        return self.agy_home / "conversations" / f"{conversation}.db" if conversation else None

    def _brain_transcript(self, conversation: str) -> Path:
        logs = self.agy_home / "brain" / conversation / ".system_generated" / "logs"
        full = logs / "transcript_full.jsonl"
        return full if full.exists() or not (logs / "transcript.jsonl").exists() else logs / "transcript.jsonl"

    def build_args(self, cwd: str) -> list[str]:
        return [self.agy_bin, "acp", "--add-dir", cwd, "--disable-telemetry"]


    def list_models(self, turn_id: str | None = None) -> list[ModelInfo]:
        try:
            completed = self._command(["models"], cwd=str(Path.home()), timeout=METADATA_TIMEOUT_SECONDS, turn_id=turn_id)
        except subprocess.SubprocessError as exc:
            raise RuntimeError(f"agy models: {type(exc).__name__}: {exc}") from exc
        if completed.returncode != 0:
            raise RuntimeError(f"agy models exited {completed.returncode}: {completed.stderr.strip()[-500:]}")
        catalogue = parse_agy_models(completed.stdout)
        if not catalogue:
            raise RuntimeError("agy models listed nothing")
        with self._lock:
            self._catalogue = catalogue
        return catalogue

    def _resolve(self, model: str | None, effort: str | None, *, turn_id: str | None = None) -> tuple[str | None, str | None]:
        if model is None and not effort:
            return None, None
        with self._lock:
            catalogue = self._catalogue
        if catalogue is None:
            try:
                catalogue = self.list_models(turn_id)
            except InterruptedError:
                raise
            except (RuntimeError, OSError) as exc:
                log.warning("agy models unavailable (%s); running `%s`/`%s` unchecked", exc, model, effort)
                return split_model(model, effort)
        try:
            return resolve_model(catalogue, model, effort)
        except ValueError:
            try:
                catalogue = self.list_models(turn_id)
            except InterruptedError:
                raise
            except (RuntimeError, OSError) as exc:
                log.info("agy models could not be refreshed (%s); the catalogue in hand decides", exc)
                raise ValueError(tr("Antigravity 没有名为 `{model}` 的模型；`/model` 可看目录。", model=str(model or effort))) from None
            return resolve_model(catalogue, model, effort)


    def restart_clock(self, turn_id: str) -> None:
        self._clocks.restart(turn_id)

    def is_active(self, turn_id: str) -> bool:
        with self._lock:
            live = self._turns.get(turn_id)
        return live is not None and live.process.poll() is None

    def turn_started(self, turn_id: str) -> bool:
        with self._lock:
            live = self._turns.get(turn_id)
        return bool(live and live.started)

    def is_waiting(self, turn_id: str) -> bool:
        with self._lock:
            return bool(self._waits.get(turn_id))

    def pending_permissions(self, turn_id: str) -> list[PermissionAsk]:
        with self._lock:
            return [entry.ask for entry in self._permissions.get(turn_id, {}).values()]

    def send_input(
        self, turn_id: str, text: str, images: Sequence[str] = (), on_read: Callable[[], None] | None = None,
        *, nudge: bool = False,
    ) -> bool:
        with self._lock:
            live = self._turns.get(turn_id)
            image_ok = bool(live and live.image_ok)
        prompt = prompt_blocks(text, images, image_ok=image_ok)
        with self._lock:
            live = self._turns.get(turn_id)
            if (live is None or live.client is None or not live.started or live.stop_requested or live.closed
                    or live.process.poll() is not None):
                return False
            live.messages += 1
            number = live.messages
            if on_read is not None:
                _watch_read(self._read_hooks, self._read_count, turn_id, number, on_read)
            try:
                request_id = live.client.start("session/prompt", {
                    "sessionId": live.session_id, "prompt": prompt})
            except AcpError:
                live.messages -= 1
                self._read_hooks[turn_id] = [(n, call) for n, call in self._read_hooks.get(turn_id, []) if n != number]
                return False
            if len(prompt) > 1:
                live.text_only[request_id] = by_path(text, images)
            if not live.outstanding:
                live.busy_since = time.time()
            live.outstanding.append(request_id)
            live.prompt_numbers[request_id] = number
            if nudge:
                live.nudges.add(number)
            live.client.events.put({SENT_MARKER: number})
            waiting = bool(self._waits.get(turn_id))
        if waiting:
            threading.Thread(target=self._wake, args=(turn_id,), daemon=True, name=f"wake-{turn_id[:8]}").start()
        return True

    def _wake(self, turn_id: str) -> None:
        time.sleep(WAKE_SETTLE_SECONDS)
        with self._lock:
            for wake_file in self._waits.get(turn_id, {}).values():
                try:
                    wake_file.touch()
                except OSError:
                    log.exception("turn %s: could not end a wait", turn_id)

    def _end_waits(self, turn_id: str, key: str | None = None) -> None:
        with self._lock:
            waits = self._waits.get(turn_id, {})
            for ended in list(waits) if key is None else ([key] if key in waits else []):
                waits.pop(ended).unlink(missing_ok=True)
            if not waits:
                self._waits.pop(turn_id, None)

    def stop(self, turn_id: str) -> bool:
        with self._lock:
            live = self._turns.get(turn_id)
            if live is None or live.process.poll() is not None:
                return False
            live.stop_requested = True
        process = live.process
        if live.client is None or live.session_id is None:
            self._release_pending(turn_id, stopping=True)
            self._interrupt(process)
            return True
        try:
            live.client.notify("session/cancel", {"sessionId": live.session_id})
        except AcpError:
            self._release_pending(turn_id, stopping=True)
            _terminate(process)
            return True
        self._release_pending(turn_id, stopping=True)
        threading.Thread(target=self._kill_after_grace, args=(process,), daemon=True, name=f"stop-{turn_id[:8]}").start()
        return True

    @staticmethod
    def _interrupt(process: subprocess.Popen[str]) -> None:
        try:
            if os.name == "nt":
                process.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                os.killpg(process.pid, signal.SIGINT)
        except (ProcessLookupError, OSError, AttributeError):
            _terminate(process)
            return
        threading.Thread(target=AntigravityRunner._kill_after_grace, args=(process,), daemon=True).start()

    @staticmethod
    def _kill_after_grace(process: subprocess.Popen[str]) -> None:
        try:
            process.wait(timeout=STOP_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            _terminate(process)

    def stop_all(self) -> int:
        with self._lock:
            turn_ids = list(self._turns)
        return sum(1 for turn_id in turn_ids if self.stop(turn_id))


    def _ensure_hook_server(self) -> None:
        with self._lock:
            if self._hook_server is not None or self._hook_failed:
                return
            server = HookServer(self.hook_socket, self._hook_request)
            try:
                server.start()
            except (OSError, AttributeError) as exc:
                self._hook_failed = True
                log.warning("agy hook server could not listen on %s (%s); tool calls are decided through ACP alone",
                            self.hook_socket, exc)
                return
            self._hook_server = server

    def _hook_request(self, request: Mapping[str, Any]) -> dict[str, Any]:
        conversation = request.get("conversationId")
        call = request.get("toolCall") if isinstance(request.get("toolCall"), Mapping) else {}
        tool_name = str(call.get("name") or "")
        args = call.get("args") if isinstance(call.get("args"), Mapping) else {}
        step = request.get("stepIdx")
        recipient = args.get("Recipient") if tool_name == "send_message" else None
        with self._lock:
            now = time.monotonic()
            for ended, (until, _parent) in list(self._ended_workers.items()):
                if until <= now:
                    del self._ended_workers[ended]
            turn_id = self._conversations.get(str(conversation)) if isinstance(conversation, str) else None
            live = self._turns.get(turn_id) if turn_id else None
            if live is None and isinstance(conversation, str) and conversation in self._ended_workers:
                log.info("agy hook: %s from a worker of an ended turn (%s); refused", tool_name, conversation[:8])
                return {"decision": "deny", "reason": WORKER_TURN_ENDED}
            if live is None and isinstance(conversation, str) and conversation:
                how = "its report's recipient"
                turn_id = self._conversations.get(recipient) if isinstance(recipient, str) and recipient else None
                if turn_id is None or turn_id not in self._turns:
                    how = "same workspace"
                    turn_id = self._turn_for_workspace(request.get("workspacePaths"))
                live = self._turns.get(turn_id) if turn_id else None
                if live is not None and turn_id is not None:
                    self._conversations[conversation] = turn_id
                    live.subagent_ids.append(conversation)
                    if how != "same workspace":
                        live.confirmed.add(conversation)
                    log.info("turn %s: conversation %s adopted as a sub-agent's (%s)", turn_id, conversation[:8], how)
            if live is not None:
                live.last_hook = now
                model_name = request.get("modelName")
                model_name = model_name.strip() if isinstance(model_name, str) else ""
                if conversation != live.session_id:
                    if model_name and model_name not in live.worker_models:
                        live.worker_models.append(model_name)
                    if is_report(tool_name, args, live.session_id):
                        live.reported[str(conversation)] = now
                        live.reported_at[str(conversation)] = time.time()
                        live.confirmed.add(str(conversation))
                elif model_name:
                    live.observed_model = model_name
                after_response = live.after_response
        if live is None or turn_id is None:
            return dict(agy_hook.FALLBACK)
        worker = (live.permission_mode == "auto" and not after_response and isinstance(conversation, str)
                  and conversation != live.session_id and self._is_worker(live, conversation))
        wake_file = None
        if (live.wake_waits and live.permission_mode == "auto" and tool_name == "run_command" and not after_response
                and not worker):
            call = (str(conversation), step, str(args.get("CommandLine"))) if step is not None else None
            with self._lock:
                wake_file = live.wait_files.get(call) if call is not None else None
                if wake_file is None:
                    live.waits_made += 1
                    wake_file = self.logs_dir.parent / "wake" / f"{turn_id}-{step}-{live.waits_made}"
                    if call is not None:
                        live.wait_files[call] = wake_file
        decision = decide(tool_name, args, mode=live.permission_mode, wake_file=str(wake_file) if wake_file else None,
                          language=live.language, say=live.say)
        if decision.get("overwrite") and wake_file is not None:
            wake_file.parent.mkdir(parents=True, exist_ok=True)
            wake_now = False
            with self._lock:
                if self._turns.get(turn_id) is not live or live.stop_requested:
                    return {"decision": "deny", "reason": NOBODY_ANSWERED}
                waits = self._waits.setdefault(turn_id, {})
                again = waits.get(str(args.get("CommandLine"))) == wake_file
                if not again:
                    wake_file.unlink(missing_ok=True)
                    waits[str(args.get("CommandLine"))] = wake_file
                    queued = max((live.prompt_numbers.get(request, 0) for request in live.outstanding[1:]), default=0)
                    wake_now = queued > live.woken_for
                    if wake_now:
                        live.woken_for = queued
            if not again:
                log.info("turn %s: wait `%s` will end on a new message", turn_id, str(args.get("CommandLine"))[:80])
            if wake_now:
                threading.Thread(target=self._wake, args=(turn_id,), daemon=True, name=f"wake-{turn_id[:8]}").start()
        if (after_response or worker) and decision == {"decision": "allow"}:
            return {"decision": "auto_approve"}
        if decision.get("decision") != "ask":
            return decision
        request_id = f"{conversation}:{step}"
        asked = json.dumps([tool_name, args], sort_keys=True, default=str, ensure_ascii=False)
        waiter: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
        with self._lock:
            if live.hook_calls.setdefault(request_id, asked) != asked:
                request_id = f"{request_id}:{hashlib.sha256(asked.encode()).hexdigest()[:8]}"
                live.hook_calls.setdefault(request_id, asked)
            verdict = live.hook_verdicts.get(request_id)
            if verdict is not None:
                return dict(verdict)
            waiters = live.hook_waiters.setdefault(request_id, [])
            first = not waiters
            waiters.append(waiter)

        def deliver(reply: dict[str, Any]) -> None:
            with self._lock:
                live.hook_verdicts[request_id] = reply
                targets = live.hook_waiters.pop(request_id, [])
            for target in targets:
                try:
                    target.put_nowait(reply)
                except queue.Full:
                    pass

        if first:
            def answer(allow: bool, note: str) -> None:
                reply = {"decision": "auto_approve"} if allow else {"decision": "deny", "reason": note or DENIED_BY_USER}
                if not allow:
                    with self._lock:
                        live.refused.append((tool_name, dict(args)))
                deliver(reply)

            if not self._ask_person(turn_id, live, request_id, tool_name, args, answer):
                deliver({"decision": "deny", "reason": NOBODY_TO_ASK if live.callbacks.on_permission is None else NOBODY_ANSWERED})
        try:
            return waiter.get(timeout=PERMISSION_TIMEOUT_SECONDS + 60)
        except queue.Empty:
            with self._lock:
                self._permissions.get(turn_id, {}).pop(request_id, None)
                live.hook_waiters.pop(request_id, None)
            return {"decision": "deny", "reason": NOBODY_ANSWERED}

    def _is_worker(self, live: _Live, conversation: str) -> bool:
        with self._lock:
            if conversation in live.confirmed:
                return True
            spawned = live.spawn_seen
            retries = spawned and conversation not in live.unrelated
        deadline = time.monotonic() + (WORKER_CONFIRM_SECONDS if retries else 0.0)
        while True:
            named = self._named_by_parent(live)
            if named is None:
                return spawned
            if conversation in named:
                with self._lock:
                    live.confirmed.add(conversation)
                return True
            if time.monotonic() >= deadline:
                break
            time.sleep(WORKER_CONFIRM_POLL)
        with self._lock:
            live.unrelated.add(conversation)
        return False

    @staticmethod
    def _named_by_parent(live: _Live) -> set[str] | None:
        if live.transcript is None:
            return None
        try:
            with live.transcript.open("rb") as handle:
                handle.seek(live.transcript_start)
                data = handle.read()
        except OSError:
            return None
        steps: list[dict[str, Any]] = []
        lines = 0
        for line in data.split(b"\n"):
            if not line.strip():
                continue
            lines += 1
            try:
                step = json.loads(line.decode("utf-8", errors="replace"))
            except ValueError:
                continue
            if isinstance(step, dict) and isinstance(step.get("type"), str):
                steps.append(step)
        if lines and not steps:
            return None
        view = parent_view(steps, live.session_id)
        return {*view.created, *view.helpers}

    def _turn_for_workspace(self, paths: Any) -> str | None:
        wanted = set()
        for path in paths if isinstance(paths, list) else ():
            if isinstance(path, str) and path.strip():
                try:
                    wanted.add(os.path.realpath(path))
                except OSError:
                    continue
        if not wanted:
            return None
        candidates = [(turn_id, live) for turn_id, live in self._turns.items()
                      if live.client is not None and live.session_id and not live.stop_requested
                      and os.path.realpath(live.cwd) in wanted]
        for turn_id, live in candidates:
            if live.permission_mode == "manual":
                return turn_id
        return candidates[0][0] if candidates else None

    def _ask_person(
        self, turn_id: str, live: _Live, request_id: str, tool_name: str, args: Mapping[str, Any],
        answer: Callable[[bool, str], None],
    ) -> bool:
        callbacks = live.callbacks
        summary = args.get("toolSummary")
        description = (_one_line(summary, 200) if isinstance(summary, str) and summary.strip()
                       else tool_activity({"name": tool_name, "rawInput": args}, live.cwd) or tool_name)
        ask = PermissionAsk(request_id=request_id, tool_name=tool_name, tool_input=dict(args), description=description)
        if callbacks.on_permission is None:
            return False
        timer = threading.Timer(PERMISSION_TIMEOUT_SECONDS, self._permission_expired, args=(turn_id, request_id))
        timer.daemon = True
        with self._lock:
            if self._turns.get(turn_id) is not live or live.stop_requested:
                return False
            self._permissions.setdefault(turn_id, {})[request_id] = _Pending(ask, answer, timer, callbacks)
        timer.start()
        try:
            callbacks.on_permission(ask)
        except Exception:
            log.exception("turn %s: could not announce a permission request; refusing it", turn_id)
            self.answer_permission(turn_id, request_id, allow=False, note=NOBODY_TO_ASK)
        return True

    def answer_permission(self, turn_id: str, request_id: str, *, allow: bool, note: str = "", remember: bool = False) -> bool:
        with self._lock:
            entry = self._permissions.get(turn_id, {}).pop(request_id, None)
        if entry is None:
            return False
        entry.timer.cancel()
        try:
            entry.answer(allow, note)
        except Exception:
            log.info("turn %s: permission answer %s could not be delivered", turn_id, request_id)
        return True

    def _permission_expired(self, turn_id: str, request_id: str) -> None:
        with self._lock:
            entry = self._permissions.get(turn_id, {}).get(request_id)
        if entry is None:
            return
        if self.answer_permission(turn_id, request_id, allow=False, note=NOBODY_ANSWERED) and entry.callbacks.on_permission_expired:
            try:
                entry.callbacks.on_permission_expired(entry.ask)
            except Exception:
                log.exception("turn %s: could not say a permission request expired", turn_id)

    def _release_pending(self, turn_id: str, *, stopping: bool) -> None:
        with self._lock:
            pending = self._permissions.pop(turn_id, {})
        for request_id, entry in pending.items():
            entry.timer.cancel()
            try:
                entry.answer(False, STOPPED_BY_USER if stopping else NOBODY_ANSWERED)
            except Exception:
                log.info("turn %s: pending permission %s could not be released", turn_id, request_id)
            log.info("turn %s: permission request %s %s", turn_id, request_id, "cancelled with /stop" if stopping else "refused with the turn's end")

    def _on_permission_request(self, turn_id: str, live: _Live, message: Mapping[str, Any]) -> None:
        client = live.client
        assert client is not None
        params = message.get("params") if isinstance(message.get("params"), Mapping) else {}
        call = params.get("toolCall") if isinstance(params.get("toolCall"), Mapping) else {}
        options = params.get("options") if isinstance(params.get("options"), list) else []
        request_id = message.get("id")

        def option(kind: str, fallback: str) -> str | None:
            for item in options:
                if isinstance(item, Mapping) and item.get("kind") == kind and isinstance(item.get("optionId"), str):
                    return item["optionId"]
            for item in options:
                if isinstance(item, Mapping) and item.get("optionId") == fallback:
                    return fallback
            family = kind.split("_", 1)[0]
            for item in options:
                if isinstance(item, Mapping) and str(item.get("kind") or "").startswith(family) and isinstance(item.get("optionId"), str):
                    return item["optionId"]
            return None

        allow_id, deny_id = option("allow_once", "allow"), option("reject_once", "deny")
        tool_name = tool_name_of(call)
        args = tool_input_of(call)
        call_id = str(call.get("toolCallId") or "")

        def reply(allow: bool, note: str = "") -> None:
            chosen = allow_id if allow else deny_id
            if not allow and call_id:
                with self._lock:
                    live.refused_ids.add(call_id)
            try:
                if live.stop_requested and not allow:
                    client.respond(request_id, {"outcome": {"outcome": "cancelled"}})
                elif chosen is not None:
                    client.respond(request_id, {"outcome": {"outcome": "selected", "optionId": chosen}})
                else:
                    kinds = [str(item.get("kind")) for item in options if isinstance(item, Mapping)]
                    log.warning("turn %s: permission question for %s offers no %s option (kinds %s); answered with an error",
                                turn_id, tool_name, "allow" if allow else "reject", kinds)
                    client.respond_error(request_id, f"no {'allow' if allow else 'reject'} option among {kinds}", code=-32602)
            except AcpError:
                log.info("turn %s: permission answer for %s not delivered (agent gone)", turn_id, call_id)

        if live.stop_requested:
            reply(False)
            return
        if live.permission_mode == "auto" or free_in_manual(tool_name, args):
            reply(True)
            return
        if not self._ask_person(turn_id, live, call_id or f"{live.session_id}:{request_id}", tool_name, args, reply):
            reply(False)

    def _reclaim_workers(self, session_id: str) -> None:
        for worker, (_until, parent) in list(self._ended_workers.items()):
            if parent == session_id:
                del self._ended_workers[worker]

    def _forget_turn(self, turn_id: str) -> _Live | None:
        with self._lock:
            live = self._turns.pop(turn_id, None)
            if live is not None:
                for conversation in [live.session_id, *live.subagent_ids]:
                    if conversation and self._conversations.get(conversation) == turn_id:
                        self._conversations.pop(conversation, None)
                until = time.monotonic() + ENDED_WORKER_GRACE_SECONDS
                for conversation in live.subagent_ids:
                    if conversation and conversation != live.session_id and conversation in live.confirmed:
                        self._ended_workers[conversation] = (until, live.session_id)
            for receipts in (self._read_hooks, self._read_count):
                receipts.pop(turn_id, None)
        self._release_pending(turn_id, stopping=False)
        self._end_waits(turn_id)
        return live


    def _spawn(self, args: list[str], cwd: str, turn_id: str, *, permission_mode: str, callbacks: TurnCallbacks,
               wake_waits: bool, raw: TextIO, extra_env: Mapping[str, str] | None = None) -> _Live:
        client = AcpClient(args, cwd=cwd, env=turn_env(self.build_env(), extra_env), raw=raw)
        watch_commands(client.process)
        live = _Live(process=client.process, cwd=cwd, permission_mode=permission_mode, callbacks=callbacks,
                     wake_waits=wake_waits, client=client, language=i18n.current(),
                     say=say_spool.SEND_ENV in (extra_env or {}))
        with self._lock:
            self._turns[turn_id] = live
        return live

    def _open_session(self, turn_id: str, live: _Live, cli_session_id: str | None, base: str | None, level: str | None,
                      state: "_TurnState") -> None:
        client = live.client
        assert client is not None
        initialized = client.initialize(timeout=SETUP_TIMEOUT_SECONDS)
        capabilities = initialized.get("agentCapabilities") if isinstance(initialized, Mapping) else None
        prompts = capabilities.get("promptCapabilities") if isinstance(capabilities, Mapping) else None
        live.image_ok = isinstance(prompts, Mapping) and prompts.get("image") is True
        if cli_session_id:
            opened = client.request("session/resume",
                                    session_params({"sessionId": cli_session_id, "cwd": live.cwd}, mcp_servers(self.extra_mcp_key)),
                                    timeout=SETUP_TIMEOUT_SECONDS)
        else:
            opened = client.request("session/new", session_params({"cwd": live.cwd}, mcp_servers(self.extra_mcp_key)),
                                    timeout=SETUP_TIMEOUT_SECONDS)
        session_id = opened.get("sessionId")
        if not isinstance(session_id, str) or not session_id.strip():
            raise AcpError("session/new returned no sessionId" if not cli_session_id else "session/resume returned no sessionId")
        with self._lock:
            live.session_id = session_id
            self._conversations[session_id] = turn_id
            self._reclaim_workers(session_id)
        state.on_session(opened)
        options = opened.get("configOptions")
        settings = config_settings(options, base, level)
        if settings and settings[0][0] == MODEL_OPTION and settings[0][1] != base:
            state.pinned_base, state.pinned_level = settings[0][1], None
        for option_id, value in settings:
            if option_id == LEVEL_OPTION and isinstance(options, list) and options and not any(
                    isinstance(option, Mapping) and option.get("id") == LEVEL_OPTION for option in options):
                log.info("turn %s: %s offers no thinking level; %s not set", turn_id, base, value)
                state.pinned_level = None
                continue
            changed = client.request("session/set_config_option", {"sessionId": session_id, "configId": option_id, "value": value},
                                     timeout=CONFIG_TIMEOUT_SECONDS)
            options = changed.get("configOptions") if isinstance(changed.get("configOptions"), list) else options
        state.on_config(options)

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
        wake_waits: bool = False,
        permission_mode: str | None = None,
        extra_env: Mapping[str, str] | None = None,
    ) -> TurnResult:
        callbacks = callbacks or TurnCallbacks()
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        raw_path = self.logs_dir / f"{turn_id}.jsonl"
        mode = permission_mode or self.permission_mode
        if mode not in PERMISSION_MODES:
            raise ValueError(f"permission_mode must be one of {PERMISSION_MODES}, not {mode!r}")
        compacting = prompt.strip() == COMPACT_PROMPT
        failed = dict(status="failed", final_text=None, cli_session_id=cli_session_id, actual_model=None,
                      raw_log_path=str(raw_path), account=self.last_account)
        if compacting and not cli_session_id:
            return TurnResult(error=tr("还没有会话可压缩。"), **failed)
        try:
            base, level = self._resolve(model, effort, turn_id=turn_id)
        except InterruptedError:
            return TurnResult(status="interrupted", final_text=None, error=None, cli_session_id=cli_session_id,
                              actual_model=None, raw_log_path=str(raw_path), num_turns=0, account=self.last_account)
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
            return TurnResult(error=str(exc), **failed)
        self._install_hook()
        self._ensure_hook_server()
        if self._hook_failed and mode == "manual" and callbacks.on_activity and not compacting:
            callbacks.on_activity(tr("⚠️ agy 的钩子服务没有起来，这一轮的 manual 只剩 agy 自己的询问：改工作区里的文件不会先问，拒绝也带不了理由。"))
        args = self.build_args(cwd)
        state = _TurnState(turn_id=turn_id, cwd=cwd, callbacks=callbacks, requested_model=model,
                           actual_model=spelled_model(base, level), requested_mode=mode, compacting=compacting,
                           pinned_base=base, pinned_level=level)
        live: _Live | None = None
        graceful = False
        raw = raw_path.open("w", encoding="utf-8")
        try:
            raw.write(json.dumps({"argv": args, "cwd": cwd}, ensure_ascii=False) + "\n")
            live = self._spawn(args, cwd, turn_id, permission_mode=mode, callbacks=callbacks,
                               wake_waits=wake_waits, raw=raw, extra_env=extra_env)
            if callbacks.on_started:
                callbacks.on_started(live.process.pid)
            self._open_session(turn_id, live, cli_session_id, base, level, state)
            state.tail = _TranscriptTail(self._brain_transcript(live.session_id or ""), session=live.session_id)
            state.conversation_db = self.conversation_db(live.session_id or "")
            with self._lock:
                live.transcript, live.transcript_start = state.tail.path, state.tail.offset
            state.report_status()
            blocks = [{"type": "text", "text": COMPACT_PROMPT}] if compacting else prompt_blocks(prompt, images, image_ok=live.image_ok)
            with self._lock:
                if live.stop_requested:
                    raise InterruptedError("stopped before the prompt")
                assert live.client is not None
                request_id = live.client.start("session/prompt", {"sessionId": live.session_id, "prompt": blocks})
                if len(blocks) > 1:
                    live.text_only[request_id] = by_path(prompt, images)
                live.outstanding.append(request_id)
                live.prompt_numbers[request_id] = 1
                live.messages = 1
                live.started = True
            graceful = self._loop(turn_id, live, state)
        except InterruptedError:
            graceful = True
        except TimeoutError as exc:
            state.failure = timeout_reason(exc, self.total_timeout)
        except AcpError as exc:
            state.failure = str(exc)
        except Exception as exc:
            state.failure = f"{type(exc).__name__}: {exc}"
        finally:
            try:
                ended_alone = bool(live and live.client and not state.responses
                                   and exited_by_itself(live.process, live.client.output_ended))
                exit_code = self._finish(live, graceful=graceful) if live is not None else None
                self._forget_turn(turn_id)
            finally:
                self._clocks.end(turn_id)
                raw.close()
        session_id = (live.session_id if live else None) or cli_session_id
        if compacting and live is not None:
            state.check_compaction()
        if live is not None:
            with self._lock:
                observed, workers = live.observed_model, list(live.worker_models)
                helpers = set(state.view.helpers) if state.view is not None else set()
                state.reported_count = len(set(live.reported) - helpers)
            if observed and (state.actual_model is None or agy_base(observed) == agy_base(state.actual_model)):
                state.actual_model = observed
            elif observed and observed not in workers:
                workers.append(observed)
            state.worker_models = workers
        unanswered = 0
        if live is not None:
            with self._lock:
                unanswered = 0 if live.stop_requested else sum(
                    1 for request_id in live.outstanding
                    if live.prompt_numbers.get(request_id, 0) > 1 and live.prompt_numbers[request_id] not in live.nudges)
        return state.result(
            unanswered=unanswered,
            raw_path=raw_path, cli_session_id=session_id,
            stop_requested=bool(live and live.stop_requested), exit_code=exit_code,
            binary=self.agy_bin, ended_alone=ended_alone, started=bool(live and live.session_id),
            stderr_tail=list(live.client.stderr_tail) if live and live.client else [], pricing=self.pricing,
            effort=state.pinned_level or (None if base else (level or effort)),
            transcript=self.transcript_path(session_id) if session_id else None,
        )

    def _loop(self, turn_id: str, live: _Live, state: "_TurnState") -> bool:
        client = live.client
        assert client is not None
        clock = self._clocks.start(turn_id, self.total_timeout)
        waiting = False
        while True:
            remaining = clock.remaining()
            if waiting:
                verdict = self._waiting(turn_id, live, state, remaining)
                if verdict is not None:
                    with self._lock:
                        if live.outstanding:
                            verdict = None
                        else:
                            live.closed = True
                    if verdict is not None:
                        return verdict
            elif remaining <= 0:
                ended = self._end_held(turn_id, live, state, tr("到了这一轮的总时限"), sent)
                if ended is True:
                    return True
                if ended is False:
                    raise TimeoutError(TOTAL_LIMIT)
            holding = not waiting and self._held_for(live, state)
            with self._lock:
                sent = live.messages
            try:
                message = client.events.get(timeout=max(0.01, min(WAIT_POLL_SECONDS if waiting or holding else self.idle_timeout, remaining)))
            except queue.Empty:
                if waiting:
                    continue
                if self.is_waiting(turn_id) or self.pending_permissions(turn_id) or remaining < self.idle_timeout:
                    continue
                if holding:
                    if self._quiet_while_held(live, state) < self.idle_timeout:
                        continue
                    ended = self._end_held(turn_id, live, state, tr("{seconds} 秒没有任何动静", seconds=int(self.idle_timeout)), sent)
                    if ended is True:
                        return True
                    if ended is None:
                        continue
                raise TimeoutError(f"no output from Antigravity for {int(self.idle_timeout)} seconds") from None
            if message is None:
                if waiting:
                    self._follow(turn_id, live, state)
                    state.end_wait(self._outstanding_workers(live, state), tr("agy 进程已退出"), self._outstanding_commands(state))
                return False
            if SENT_MARKER in message:
                state.on_prompt_sent()
                state.last_event = time.monotonic()
                with self._lock:
                    live.unread.append(int(message[SENT_MARKER]))
                continue
            state.last_event = time.monotonic()
            method = message.get("method")
            if method is not None and "id" in message:
                if method == "session/request_permission":
                    self._on_permission_request(turn_id, live, message)
                else:
                    client.respond_error(message["id"], f"{method} is not supported by this client")
                continue
            if method == "session/update":
                params = message.get("params") if isinstance(message.get("params"), Mapping) else {}
                update = params.get("update") if isinstance(params.get("update"), Mapping) else {}
                with self._lock:
                    first = 0
                    if live.unread and not live.echoed:
                        first = max(live.unread)
                        live.unread.clear()
                if first:
                    self._mark_read(turn_id, live, taken=first)
                self._on_update(turn_id, live, update, state)
                continue
            if method is not None:
                continue
            request_id = message.get("id")
            with self._lock:
                if request_id not in live.outstanding:
                    continue
                if self._resent_without_pictures(turn_id, live, request_id, message):
                    continue
                live.outstanding.remove(request_id)
                more = bool(live.outstanding)
                done = not more or live.stop_requested
                busy_since = live.busy_since
                number = live.prompt_numbers.pop(request_id, 0)
            if number:
                self._mark_read(turn_id, live, taken=number)
            if not more:
                state.cover(busy_since, time.time())
            state.on_prompt_response(message, more=more and not live.stop_requested)
            if done and not live.stop_requested and self._to_wait_for(turn_id, live, state):
                if not waiting:
                    waiting = True
                    with self._lock:
                        live.after_response = True
                    state.begin_wait(self._outstanding_workers(live, state), self._outstanding_commands(state))
                continue
            if done:
                with self._lock:
                    if live.outstanding and not live.stop_requested:
                        continue
                    live.closed = True
                return True

    def _reported(self, live: _Live, state: "_TurnState") -> set[str]:
        with self._lock:
            reported = set(live.reported)
        view = state.view
        if view is None:
            return reported
        if view.created:
            return reported & set(view.created)
        return reported - set(view.helpers)

    def _outstanding_workers(self, live: _Live, state: "_TurnState") -> int:
        return max(0, state.workers_started() - len(self._reported(live, state)))

    @staticmethod
    def _outstanding_commands(state: "_TurnState") -> int:
        pending = state.pending_commands()
        return len(state.held_commands()) if pending is None else pending

    def _held_for(self, live: _Live, state: "_TurnState") -> bool:
        return bool(state.open_commands()) or self._outstanding_workers(live, state) > 0

    def _quiet_while_held(self, live: _Live, state: "_TurnState") -> float:
        with self._lock:
            paths = ([state.tail.path] if state.tail is not None else []) + [
                self._brain_transcript(worker) for worker in live.subagent_ids]
        sizes: list[int] = []
        for path in paths:
            try:
                sizes.append(path.stat().st_size)
            except OSError:
                sizes.append(-1)
        now = time.monotonic()
        if sizes != state.held_sizes:
            state.held_sizes = sizes
            state.last_growth = now
        with self._lock:
            return now - max(state.last_event, live.last_hook, state.last_growth)

    def _end_held(self, turn_id: str, live: _Live, state: "_TurnState", reason: str, sent: int) -> bool | None:
        outstanding = self._outstanding_workers(live, state)
        commands = len(state.open_commands())
        if not (outstanding or commands):
            return False
        with self._lock:
            if live.messages != sent:
                return None
            live.closed = True
        log.info("turn %s: the prompt was held open for %d worker(s), %d command(s): %s", turn_id, outstanding, commands, reason)
        state.end_wait(outstanding, reason, commands)
        state.held_open = True
        if not state.responses and state.tail is not None:
            state.tail.read()
            view = state.tail.view()
            for planner in view.planners if view is not None else ():
                for key, value in planner.counts.items():
                    state.counts[key] = state.counts.get(key, 0) + value
        return True

    def _to_wait_for(self, turn_id: str, live: _Live, state: "_TurnState") -> bool:
        if not state.workers_started() and not state.held_commands():
            return False
        self._follow(turn_id, live, state)
        if self._outstanding_workers(live, state) or state.pending_commands() != 0:
            return True
        return state.view is not None and self._wait_verdict(live, state, quiet=0.0) is None

    def _waiting(self, turn_id: str, live: _Live, state: "_TurnState", remaining: float) -> bool | None:
        if live.stop_requested:
            state.wait_stopped = True
            return True
        self._follow(turn_id, live, state)
        now = time.monotonic()
        with self._lock:
            quiet_since = max(state.last_event, live.last_hook, state.last_growth)
            busy = bool(live.outstanding)
        quiet = now - quiet_since
        if busy:
            if remaining <= 0:
                raise TimeoutError(TOTAL_LIMIT)
            if quiet >= self.idle_timeout and not self.pending_permissions(turn_id) and not self.is_waiting(turn_id):
                raise TimeoutError(f"no output from Antigravity for {int(self.idle_timeout)} seconds")
            return None
        verdict = self._wait_verdict(live, state, quiet=quiet)
        if verdict is not None:
            log.info("turn %s: the wait ended (%s)", turn_id, verdict)
            state.degraded = state.degraded or "degraded" in verdict
            state.blind = state.blind or "blind" in verdict
            return True
        outstanding = self._outstanding_workers(live, state)
        commands = self._outstanding_commands(state)
        if remaining <= 0:
            state.end_wait(outstanding, tr("到了这一轮的总时限"), commands)
            return True
        if quiet >= self.idle_timeout and not self.pending_permissions(turn_id):
            state.end_wait(outstanding, tr("{seconds} 秒没有任何动静", seconds=int(self.idle_timeout)), commands)
            return True
        return None

    def _wait_verdict(self, live: _Live, state: "_TurnState", *, quiet: float) -> str | None:
        if self._outstanding_workers(live, state):
            return None
        commands = state.pending_commands()
        if commands:
            return None
        blind = commands is None
        if blind and not state.workers_started() and state.acp_settled() and quiet >= ACP_SETTLE_SECONDS:
            return "degraded-blind" if state.view is None else "blind"
        if blind:
            with self._lock:
                hooked = live.last_hook > state.wait_began > 0
            if not (hooked or (state.tail is not None and state.wait_began > 0
                               and state.tail.lines >= state.wait_lines + 2)):
                return None
        settled = quiet >= REPORT_SETTLE_SECONDS
        reported = self._reported(live, state)
        view = state.view
        if view is None:
            return ("degraded-blind" if blind else "degraded") if settled else None
        last = view.last_planner()
        if last is None or last.tools:
            return None
        ends = state.command_ends()
        if reported <= set(view.reports):
            marks = [view.reports[worker] for worker in reported] + ends
            answered = not marks or last.index > max(marks)
        elif ends and last.index <= max(ends):
            answered = False
        else:
            with self._lock:
                heard = [live.reported_at[worker] for worker in reported if worker in live.reported_at]
            answered = settled or bool(last.at is not None and heard and last.at > max(heard))
        if not answered:
            return None
        if blind:
            return "blind" if settled else None
        return "done"

    def _follow(self, turn_id: str, live: _Live, state: "_TurnState") -> bool:
        with self._lock:
            workers = list(live.subagent_ids)
            busy = bool(live.outstanding)
        tail = state.tail
        if tail is None:
            tail = state.tail = _TranscriptTail(self._brain_transcript(live.session_id or ""), from_start=True,
                                                session=live.session_id)
        sizes: list[tuple[str, int]] = []
        for conversation in workers:
            try:
                sizes.append((conversation, self._brain_transcript(conversation).stat().st_size))
            except OSError:
                sizes.append((conversation, -1))
        grown = tail.read() | (sizes != state.sizes)
        state.sizes = sizes
        view = tail.view()
        state.view = view
        if view is not None:
            with self._lock:
                for worker in (*view.created, *view.helpers):
                    if worker == live.session_id:
                        continue
                    owner = self._conversations.get(worker)
                    if owner != turn_id:
                        other = self._turns.get(owner) if owner else None
                        if other is not None:
                            other.subagent_ids = [w for w in other.subagent_ids if w != worker]
                            other.confirmed.discard(worker)
                            if worker in other.reported:
                                live.reported[worker] = other.reported.pop(worker)
                            if worker in other.reported_at:
                                live.reported_at[worker] = other.reported_at.pop(worker)
                        self._conversations[worker] = turn_id
                        if worker not in live.subagent_ids:
                            live.subagent_ids.append(worker)
                    live.confirmed.add(worker)
                for worker in view.direct:
                    live.reported.setdefault(worker, time.monotonic())
                    live.confirmed.add(worker)
            state.harvest(view, live_prompt=busy)
        if grown:
            state.last_growth = time.monotonic()
        state.reported_count = len(self._reported(live, state))
        with self._lock:
            state.worker_models = list(live.worker_models)
        state.report_status()
        return grown

    def _mark_read(self, turn_id: str, live: _Live, *, echo: bool = False, taken: int = 0) -> None:
        with self._lock:
            if echo:
                live.echoed += 1
            live.taken = max(live.taken, taken)
            count = max(live.echoed, live.taken)
            if count <= self._read_count.get(turn_id, 0):
                return
            due = _reached(self._read_hooks, self._read_count, turn_id, count)
        _call_all(due, turn_id)

    def _on_update(self, turn_id: str, live: _Live, update: Mapping[str, Any], state: "_TurnState") -> None:
        kind = update.get("sessionUpdate")
        if kind == "user_message_chunk":
            content = update.get("content")
            if isinstance(content, Mapping) and content.get("type") == "image":
                return
            state.on_user_message()
            self._mark_read(turn_id, live, echo=True)
            return
        if kind == "tool_call" and worker_starts(tool_name_of(update), tool_input_of(update))[0]:
            with self._lock:
                live.spawn_seen = True
        if kind == "tool_call_update" and update.get("status") in TOOL_DONE_STATES:
            command = tool_input_of(update).get("CommandLine")
            if isinstance(command, str):
                self._end_waits(turn_id, command)
            with self._lock:
                call_id = str(update.get("toolCallId") or "")
                refused: bool | None = True if call_id in live.refused_ids else (None if live.stop_requested else False)
                if refused is False:
                    name, args = tool_name_of(update), dict(tool_input_of(update))
                    for index, (held_name, held_args) in enumerate(live.refused):
                        if held_name != name:
                            continue
                        if name == "call_mcp_tool":
                            same = _mcp_parts(held_args) == _mcp_parts(args)
                        else:
                            same = all(held_args.get(key) == args.get(key) for key in ("CommandLine", "Path", "TargetFile")
                                       if key in held_args)
                        if same:
                            refused = True
                            del live.refused[index]
                            break
            state.on_update(update, refused=refused)
            return
        state.on_update(update)

    def _resent_without_pictures(self, turn_id: str, live: _Live, request_id: Any, message: Mapping[str, Any]) -> bool:
        fallback = live.text_only.pop(request_id, None)
        error = message.get("error")
        if (fallback is None or not isinstance(error, Mapping) or error.get("code") != -32602
                or live.stop_requested or live.client is None):
            return False
        log.warning("turn %s: agy refused a prompt with pictures (%s); sending it again with them by path",
                    turn_id, error_text(error)[:200])
        try:
            again = live.client.start("session/prompt", {"sessionId": live.session_id, "prompt": fallback})
        except AcpError:
            return False
        live.outstanding[live.outstanding.index(request_id)] = again
        live.prompt_numbers[again] = live.prompt_numbers.pop(request_id, 0)
        return True

    def _finish(self, live: _Live, *, graceful: bool) -> int | None:
        client = live.client
        if client is None:
            return live.process.returncode
        process = live.process
        commands_of(process)
        if graceful and live.session_id and process.poll() is None:
            try:
                client.request("session/close", {"sessionId": live.session_id}, timeout=CLOSE_REQUEST_SECONDS)
            except AcpError as exc:
                log.info("session/close: %s", exc)
        client.close_stdin()
        try:
            process.wait(timeout=CLOSE_GRACE_SECONDS if graceful else 0.2)
        except subprocess.TimeoutExpired:
            if graceful:
                log.warning("agy did not exit after the session was closed; terminating")
            _terminate(process)
        else:
            _end_group(process)
        time.sleep(0.05)
        client.release_pipes()
        return process.returncode


    def _command(self, args: Sequence[str], *, cwd: str, timeout: float, turn_id: str | None = None,
                 extra_env: Mapping[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        process = subprocess.Popen(
            [self.agy_bin, *args], cwd=cwd if Path(cwd).is_dir() else str(Path.home()),
            env={**self.build_env(), **(extra_env or {})},
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", **spawn_kwargs(),
        )
        live = None
        if turn_id is not None:
            live = _Live(process=process, cwd=cwd, permission_mode="auto", callbacks=TurnCallbacks(), wake_waits=False)
            with self._lock:
                self._turns[turn_id] = live
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _terminate(process)
            raise
        else:
            _end_group(process)
        finally:
            if turn_id is not None:
                with self._lock:
                    if self._turns.get(turn_id) is live:
                        self._turns.pop(turn_id, None)
        if live is not None and live.stop_requested:
            raise InterruptedError(f"agy {' '.join(args[:2])} stopped")
        return subprocess.CompletedProcess([self.agy_bin, *args], process.returncode, stdout, stderr)

    def _slash(self, command: str) -> dict[str, Any]:
        try:
            completed = self._command(["-p", command, "--output-format", "json"], cwd=str(Path.home()),
                                      timeout=METADATA_TIMEOUT_SECONDS)
        except subprocess.SubprocessError as exc:
            raise RuntimeError(f"agy -p {command} failed: {type(exc).__name__}: {exc}") from exc
        envelope = _last_json(completed.stdout)
        if completed.returncode != 0 or envelope.get("status") != "SUCCESS":
            raise RuntimeError(
                f"agy -p {command} failed: " + (short_error(completed.stderr.splitlines())
                                                or str(envelope.get("error") or completed.stderr.strip()[-500:]
                                                       or f"exit {completed.returncode}")))
        return envelope

    def probe_usage(self) -> tuple[str | None, dict[str, dict[str, Any]]]:
        envelope = self._slash("/usage")
        windows = usage_windows(envelope)
        if not windows:
            raise RuntimeError("Antigravity returned no usage windows")
        data = envelope["command"].get("data") if isinstance(envelope.get("command"), Mapping) else {}
        groups = data.get("groups") if isinstance(data, Mapping) else None
        status: dict[str, Any] = {
            "groups": [{"name": str(group.get("name") or ""), "description": str(group.get("description") or "")}
                       for group in (groups if isinstance(groups, list) else ()) if isinstance(group, Mapping)],
            "credits": None,
            "listed": usage_bucket_names(envelope),
        }
        try:
            credits = self._slash("/credits")
            detail = credits["command"].get("data") if isinstance(credits.get("command"), Mapping) else {}
            remaining = detail.get("remaining_credits") if isinstance(detail, Mapping) else None
            if isinstance(remaining, (int, float)) and not isinstance(remaining, bool):
                status["credits"] = remaining
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            log.info("agy /credits not read: %s", exc)
        self.last_status = status
        return None, windows

    def side_question(
        self, *, question: str, cli_session_id: str, cwd: str, turn_id: str | None = None,
        model: str | None = None, effort: str | None = None, timeout: float = SIDE_QUESTION_SECONDS,
    ) -> SideAnswer:
        try:
            base, level = self._resolve(model, effort)
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError, InterruptedError) as exc:
            return SideAnswer(None, str(exc))
        prefix = side_prompt(i18n.current())
        room = SIDE_ARGUMENT_BYTES - len((prefix + question).encode("utf-8")) - 400
        if room < 0:
            return SideAnswer(None, tr("旁问的问题太长（超过 {limit} 字节），请缩短后再问。", limit=SIDE_ARGUMENT_BYTES))
        excerpt, entries = _transcript_excerpt(self.transcript_path(cli_session_id), max_bytes=room)
        prompt = prefix
        if excerpt:
            prompt += (tr("（以下是该会话最近 {count} 条用户与模型文字的节选（不含工具输出），只供参考。）", count=entries)
                       + "\n\n" + excerpt + "\n\n")
        prompt += question
        self._install_hook()
        workspace = Path(tempfile.mkdtemp(prefix="zcb-agy-side-"))
        args = ["--output-format", "json", "--disable-slash-commands", "--add-dir", str(workspace),
                "--print-timeout", f"{int(timeout)}s", "-p", prompt]
        if base:
            args += ["--model", base]
        if level:
            args += ["--effort", level]
        try:
            completed = self._command(args, cwd=str(workspace), timeout=timeout + PRINT_TIMEOUT_SLACK_SECONDS,
                                      extra_env={agy_hook.SIDE_QUESTION_ENV: "1"})
        except subprocess.TimeoutExpired:
            return SideAnswer(None, tr("{seconds} 秒内没有答复。", seconds=int(timeout)))
        except (OSError, subprocess.SubprocessError) as exc:
            return SideAnswer(None, f"{type(exc).__name__}: {exc}")
        finally:
            shutil.rmtree(workspace, ignore_errors=True)
        envelope = _last_json(completed.stdout)
        answer = envelope.get("response")
        if completed.returncode == 0 and envelope.get("status") == "SUCCESS" and isinstance(answer, str) and answer.strip():
            return SideAnswer(answer.strip())
        return SideAnswer(None, (envelope.get("error") if isinstance(envelope.get("error"), str) and envelope["error"] else None)
                          or short_error(completed.stderr.splitlines()) or tr("CLI 没有给出回答。"))


def _last_json(text: str) -> dict[str, Any]:
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        if isinstance(payload, dict):
            return payload
    try:
        payload = json.loads(text)
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _transcript_excerpt(path: Path | None, entries: int = SIDE_EXCERPT_ENTRIES, chars: int = SIDE_EXCERPT_CHARS,
                        max_bytes: int | None = None) -> tuple[str, int]:
    if path is None:
        return "", 0
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return "", 0
    from .native_sync import _agy_request_text

    kept: list[str] = []
    char_budget = chars
    byte_budget = max_bytes if max_bytes is not None else 1 << 62
    for line in reversed(lines):
        if len(kept) >= entries or char_budget <= 0 or byte_budget <= 0:
            break
        try:
            step = json.loads(line)
        except ValueError:
            continue
        if not isinstance(step, dict) or step.get("status") not in (None, "DONE"):
            continue
        content = step.get("content")
        if step.get("type") == "USER_INPUT":
            text, label = _agy_request_text(content), tr("用户：")
            if text.startswith("/"):
                continue
        elif step.get("type") == "PLANNER_RESPONSE":
            text, label = (content.strip() if isinstance(content, str) else ""), tr("模型：")
        else:
            continue
        if not text:
            continue
        entry = label + text
        size = len(entry.encode("utf-8"))
        if len(entry) > char_budget or size > byte_budget:
            if kept:
                break
            entry = entry[:char_budget]
            entry = entry.encode("utf-8")[:byte_budget].decode("utf-8", errors="ignore")
            size = len(entry.encode("utf-8"))
        kept.append(entry)
        char_budget -= len(entry) + 2
        byte_budget -= size + 2
    return "\n\n".join(reversed(kept)), len(kept)


def context_from_transcript(path: Path | None) -> int | None:
    if path is None:
        return None
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            step = json.loads(line)
        except ValueError:
            continue
        if not isinstance(step, dict) or step.get("type") != "PLANNER_RESPONSE":
            continue
        sent = step.get("input_tokens")
        read = step.get("cache_read_tokens")
        total = (sent if isinstance(sent, int) else 0) + (read if isinstance(read, int) else 0)
        return total if total > 0 else None
    return None


AGY_CEILING_FIELD = (1, 9, 10, 4)
AGY_MODEL_FIELD = (1, 19)
AGY_CEILING_READS = 5


def _protobuf_value(data: bytes, path: Sequence[int]) -> int | bytes | None:
    found: int | bytes | None = None
    i, end = 0, len(data)
    try:
        while i < end:
            key, i = _varint(data, i)
            number, wire = key >> 3, key & 7
            if number == 0:
                return None
            if wire == 0:
                value, i = _varint(data, i)
                if number == path[0] and len(path) == 1:
                    found = value
            elif wire == 1:
                i += 8
            elif wire == 5:
                i += 4
            elif wire == 2:
                length, i = _varint(data, i)
                if i + length > end:
                    return None
                chunk = data[i:i + length]
                i += length
                if number == path[0]:
                    if len(path) == 1:
                        found = chunk
                    else:
                        inner = _protobuf_value(chunk, path[1:])
                        if inner is not None:
                            found = inner
            else:
                return None
        return found if i == end else None
    except (IndexError, ValueError):
        return None


def _varint(data: bytes, i: int) -> tuple[int, int]:
    shift = value = 0
    while True:
        byte = data[i]
        i += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, i
        shift += 7
        if shift > 63:
            raise ValueError("varint too long")


def context_limit_from_conversation(path: Path | None, window: int | None = None) -> int | None:
    if path is None:
        return None
    try:
        if not path.is_file():
            return None
        resolved = path.resolve()
        quiet = "" if resolved.with_name(resolved.name + "-wal").exists() else "&immutable=1"
        connection = sqlite3.connect(f"{resolved.as_uri()}?mode=ro{quiet}", uri=True, timeout=0.5)
        try:
            for (data,) in connection.execute("SELECT data FROM gen_metadata ORDER BY idx DESC LIMIT 50"):
                if not isinstance(data, bytes) or _protobuf_value(data, AGY_MODEL_FIELD) is None:
                    continue
                ceiling = _protobuf_value(data, AGY_CEILING_FIELD)
                if not isinstance(ceiling, int) or ceiling <= 0:
                    return None
                if isinstance(window, int) and window > 0 and ceiling > window:
                    return None
                return ceiling
        finally:
            connection.close()
    except (sqlite3.Error, OSError, ValueError):
        return None
    return None


@dataclass(frozen=True)
class _Planner:

    index: int
    text: str
    tools: tuple[Mapping[str, Any], ...]
    counts: Mapping[str, int]
    at: int | None = None
    ordinal: int = 0


@dataclass(frozen=True)
class _ParentView:

    planners: tuple[_Planner, ...]
    created: tuple[str, ...]
    reports: Mapping[str, int]
    helpers: tuple[str, ...] = ()
    direct: frozenset[str] = frozenset()
    tasks: tuple[tuple[str, int, int | None], ...] = ()
    daemons: Mapping[str, int] = field(default_factory=dict)
    ended: Mapping[str, tuple[int, int, int | None]] = field(default_factory=dict)
    inputs: tuple[int, ...] = ()

    def last_planner(self) -> _Planner | None:
        return self.planners[-1] if self.planners else None


def parent_view(steps: Sequence[Mapping[str, Any]], session: str | None = None) -> _ParentView:
    planners: list[_Planner] = []
    created: list[str] = []
    helpers: list[str] = []
    reports: dict[str, int] = {}
    direct: set[str] = set()
    tasks: list[tuple[str, int]] = []
    ended: dict[str, tuple[int, int]] = {}
    inputs: list[int] = []
    daemons: dict[str, int] = {}
    daemon_lines: set[str] = set()
    plain_lines: set[str] = set()
    for ordinal, step in enumerate(steps):
        raw_index = step.get("step_index")
        index = raw_index if isinstance(raw_index, int) and not isinstance(raw_index, bool) else ordinal
        kind = step.get("type")
        content = step.get("content") if isinstance(step.get("content"), str) else ""
        if kind == "USER_INPUT":
            inputs.append(ordinal)
        if kind == "PLANNER_RESPONSE":
            calls = step.get("tool_calls") if isinstance(step.get("tool_calls"), list) else []
            for call in calls:
                args = call.get("args") if isinstance(call, Mapping) and isinstance(call.get("args"), Mapping) else {}
                if isinstance(call, Mapping) and call.get("name") == "run_command" and isinstance(args.get("CommandLine"), str):
                    (daemon_lines if args.get("IsDaemon") is True else plain_lines).add(args["CommandLine"].strip())

            def count(key: str) -> int:
                value = step.get(key)
                return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0

            planners.append(_Planner(index=index, text=content.strip(),
                                     tools=tuple(call for call in calls if isinstance(call, Mapping)),
                                     counts={"input_tokens": count("input_tokens"), "cache_read": count("cache_read_tokens"),
                                             "output_tokens": count("output_tokens")},
                                     at=_epoch(step.get("created_at")), ordinal=ordinal))
        elif kind == "GENERIC" and "subagent" in content.lower():
            created += [found for found in _WORKER_ID.findall(content) if found not in created]
        elif kind == "GENERIC" and '"added"' in content:
            created += [found for member, found in _SWARM_ADDED.findall(content)
                        if found not in created and not _SWARM_HELPERS.match(member)]
            helpers += [found for member, found in _SWARM_ADDED.findall(content) if _SWARM_HELPERS.match(member)]
        elif kind == "SYSTEM_MESSAGE":
            stamp = _MESSAGE_TIME.search(content)
            when = _epoch(stamp.group(1)) if stamp else None
            for sender in _MESSAGE_SENDER.findall(content):
                if "/" in sender:
                    ended.setdefault(sender, (index, ordinal, when if when is not None else _epoch(step.get("created_at"))))
                    continue
                if sender == "system":
                    continue
                reports[sender] = index
                if "[swarm]" not in content:
                    direct.add(sender)
        if kind not in ("SYSTEM_MESSAGE", "PLANNER_RESPONSE", "USER_INPUT"):
            task = task_started(content, session)
            if task is not None and task not in (known for known, *_rest in tasks) and task not in daemons:
                described = _TASK_DESCRIPTION.search(content)
                line = described.group(1).strip() if described else None
                if line is not None and line in daemon_lines and line not in plain_lines:
                    daemons[task] = ordinal
                else:
                    tasks.append((task, ordinal, _epoch(step.get("created_at"))))
    return _ParentView(planners=tuple(planners), created=tuple(created), reports=reports, helpers=tuple(helpers),
                       direct=frozenset(direct), tasks=tuple(tasks), ended=ended, inputs=tuple(inputs), daemons=daemons)


class _TranscriptTail:

    def __init__(self, path: Path, *, from_start: bool = False, session: str | None = None) -> None:
        self.path = path
        self.session = session
        try:
            self.offset = 0 if from_start else path.stat().st_size
        except OSError:
            self.offset = 0
        self.partial = b""
        self.steps: list[dict[str, Any]] = []
        self.lines = 0
        self.found = False
        self.broken = False
        self._view: tuple[int, _ParentView] | None = None

    def read(self) -> bool:
        if self.broken:
            return False
        try:
            size = self.path.stat().st_size
        except OSError:
            return False
        self.found = True
        if size < self.offset:
            log.warning("agy transcript %s shrank (%d < %d); its steps are no longer followed", self.path, size, self.offset)
            self.broken = True
            return False
        if size == self.offset:
            return False
        try:
            with self.path.open("rb") as handle:
                handle.seek(self.offset)
                data = handle.read(size - self.offset)
        except OSError:
            return False
        self.offset += len(data)
        lines = (self.partial + data).split(b"\n")
        self.partial = lines.pop()
        for line in lines:
            if not line.strip():
                continue
            self.lines += 1
            try:
                step = json.loads(line.decode("utf-8", errors="replace"))
            except ValueError:
                continue
            if isinstance(step, dict) and isinstance(step.get("type"), str):
                self.steps.append(step)
        return True

    def view(self) -> _ParentView | None:
        if self.broken or not self.found or (self.lines and not self.steps):
            return None
        if self._view is None or self._view[0] != len(self.steps):
            self._view = (len(self.steps), parent_view(self.steps, self.session))
        return self._view[1]


def _same_text(text: str) -> str:
    return " ".join(text.split())


@dataclass
class _TurnState:

    turn_id: str
    cwd: str
    callbacks: TurnCallbacks
    requested_model: str | None
    actual_model: str | None
    requested_mode: str
    compacting: bool = False
    pinned_base: str | None = None
    pinned_level: str | None = None
    observed_mode: str | None = None
    current: list[str] = field(default_factory=list)
    pending: str | None = None
    last_block: str | None = None
    texts: list[str] = field(default_factory=list)
    tools: dict[str, dict[str, Any]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    written: list[str] = field(default_factory=list)
    stop_reasons: list[str] = field(default_factory=list)
    responses: int = 0
    context_used: int | None = None
    live_context: bool = False
    context_window: int | None = None
    conversation_db: Path | None = None
    context_limit: int | None = None
    limit_reads: int = 0
    first_usage: Mapping[str, Any] | None = None
    last_usage: Mapping[str, Any] | None = None
    counts: dict[str, int] = field(default_factory=dict)
    calls: int = 0
    calls_answered: int = 0
    spawned: int = 0
    since_tool: bool = False
    echoes: int = 0
    open_answer: bool = False
    calls_since_text: int = 0
    kept_answers: list[str] = field(default_factory=list)
    held_open: bool = False
    held_sizes: list[int] = field(default_factory=list)
    failure: str | None = None
    commands: tuple[dict[str, str], ...] | None = None
    snapshot: TurnStatus_ = field(default_factory=TurnStatus_)
    starts: dict[str, int] = field(default_factory=dict)
    spawn_failed: set[str] = field(default_factory=set)
    steps_at_end: set[str] = field(default_factory=set)
    roles: list[str] = field(default_factory=list)
    worker_models: list[str] = field(default_factory=list)
    reported_count: int = 0
    tail: _TranscriptTail | None = None
    covered: list[tuple[int, int, float]] = field(default_factory=list)
    covered_until: float = 0.0
    view: _ParentView | None = None
    sizes: list[tuple[str, int]] = field(default_factory=list)
    seen: set[str] = field(default_factory=set)
    harvested: set[int] = field(default_factory=set)
    late_texts: list[str] = field(default_factory=list)
    late_pending: str | None = None
    late_spawned: int = 0
    waited: bool = False
    thinking: bool = False
    wait_stopped: bool = False
    degraded: bool = False
    wait_note: str | None = None
    last_event: float = 0.0
    last_growth: float = 0.0
    wait_began: float = 0.0
    wait_lines: int = 0
    blind: bool = False
    answering: bool = True
    held: tuple[str, ...] | None = None
    post_updates: bool = False
    spare_text: list[str] = field(default_factory=list)
    spare_tools: dict[str, str] = field(default_factory=dict)
    spare_seq: int = 0
    spare_text_at: int = 0
    spare_tool_at: int = 0
    spare_usage_at: int = 0
    spare_spawned: bool = False
    spare_daemons: set[str] = field(default_factory=set)
    compaction_note: str | None = None
    shell: ShellAgents = field(default_factory=ShellAgents)

    def report_status(self) -> None:
        if not self.callbacks.on_status:
            return
        current = TurnStatus_(
            requested_model=self.requested_model, actual_model=self.actual_model,
            requested_permission_mode=self.requested_mode, permission_mode=self.observed_mode,
            thinking=True, context_used_tokens=self.context_used, context_window_tokens=self.context_window,
            context_limit_tokens=self.context_limit, subagents=self.subagents(),
            shell_agents=self.shell.summary(),
        )
        if current != self.snapshot:
            self.snapshot = current
            self.callbacks.on_status(current)

    def workers_started(self) -> int:
        named = len(self.view.created) if self.view is not None else 0
        failed = sum(self.starts.get(call_id, 0) for call_id in self.spawn_failed)
        return max(self.spawned - failed + self.late_spawned, named)

    def subagents(self, ended: str | None = None) -> SubagentSummary | None:
        total = max(self.workers_started(), self.reported_count)
        if not total and not self.spawned:
            return None
        reported = min(self.reported_count, total)
        running = total - reported
        stopped = unreported = 0
        if ended == "stopped":
            stopped, running = running, 0
        elif ended:
            unreported, running = running, 0
        return SubagentSummary(total=total, running=running, completed=0, failed=0, stopped=stopped,
                               models=tuple(self.worker_models), reported=reported, unreported=unreported,
                               roles=tuple(self.roles))

    def open_commands(self) -> list[str]:
        return [call_id for call_id, call in self.tools.items()
                if is_command(call) and call.get("status") not in TOOL_DONE_STATES and tool_input_of(call).get("IsDaemon") is not True]

    def held_commands(self) -> list[str]:
        if self.held is not None:
            return list(self.held)
        return self._held_now()

    def _held_now(self) -> list[str]:
        finished = bool(self.stop_reasons) and STOP_REASONS.get(self.stop_reasons[-1]) == "done"
        return self.open_commands() if finished else []

    def running_daemons(self) -> int:
        over_acp = sum(1 for call in self.tools.values() if tool_input_of(call).get("IsDaemon") is True
                       and call.get("status") not in TOOL_DONE_STATES)
        over_acp += sum(1 for call_id in self.spare_daemons if self.spare_tools.get(call_id) not in TOOL_DONE_STATES)
        view = self.view
        in_transcript = sum(1 for task in view.daemons if task not in view.ended) if view is not None else 0
        return max(over_acp, in_transcript)

    def acp_settled(self) -> bool:
        if not self.post_updates or self.answering or self.spare_spawned:
            return False
        if any(self.spare_tools.get(call_id) not in TOOL_DONE_STATES for call_id in self.held_commands()):
            return False
        if any(status not in TOOL_DONE_STATES for call_id, status in self.spare_tools.items() if call_id not in self.spare_daemons):
            return False
        return self.spare_tool_at < self.spare_text_at < self.spare_usage_at

    def spare_answer(self) -> str:
        return "".join(self.spare_text).strip()

    def on_prompt_sent(self) -> None:
        self.answering = True

    def _spare(self, update: Mapping[str, Any]) -> bool:
        kind = update.get("sessionUpdate")
        call_id = str(update.get("toolCallId") or "")
        if self.answering and not (kind == "tool_call_update" and call_id in self.spare_tools):
            return False
        self.post_updates = True
        self.spare_seq += 1
        if kind == "agent_message_chunk":
            content = update.get("content")
            text = content.get("text") if isinstance(content, Mapping) else None
            if isinstance(text, str) and text:
                self.spare_text.append(text)
                self.spare_text_at = self.spare_seq
            return True
        if kind == "tool_call" and worker_starts(tool_name_of(update), tool_input_of(update))[0]:
            self.spare_spawned = True
        if tool_input_of(update).get("IsDaemon") is True:
            self.spare_daemons.add(call_id)
        status = update.get("status")
        if isinstance(status, str) and status:
            self.spare_tools[call_id] = status
        else:
            self.spare_tools.setdefault(call_id, "in_progress")
        if status in TOOL_DONE_STATES:
            self.shell.result(call_id)
        self.spare_tool_at = self.spare_seq
        path = written_file(update, self.cwd)
        if path and path not in self.written:
            self.written.append(path)
        return True

    def _in_prompt(self, ordinal: int, at: int | None) -> bool:
        for first, upto, since, _until in self.covered:
            if first <= ordinal < upto:
                return not (since and at is not None and at < since)
        return False

    def _ended_in_prompt(self, at: int | None) -> bool:
        if at is None:
            return True
        return any(int(since) <= at <= int(until) for _first, _upto, since, until in self.covered)

    def pending_commands(self) -> int | None:
        held = len(self.held_commands())
        view = self.view
        if view is None:
            return None if held else 0
        if held and not view.tasks:
            return None
        lacking = post = late = 0
        for task, ordinal, at in view.tasks:
            end = view.ended.get(task)
            if self._in_prompt(ordinal, at):
                if end is None:
                    lacking += 1
                elif not self._ended_in_prompt(end[2]):
                    post += 1
            elif end is None:
                late += 1
        return max(0, min(held - post, lacking)) + late

    def command_ends(self) -> list[int]:
        if self.view is None:
            return []
        return [self.view.ended[task][0] for task, *_rest in self.view.tasks if task in self.view.ended]

    def begin_wait(self, outstanding: int, commands: int = 0) -> None:
        self.waited = True
        self.last_growth = self.wait_began = time.monotonic()
        self.wait_lines = self.tail.lines if self.tail is not None else 0
        if outstanding and self.callbacks.on_activity:
            self.callbacks.on_activity(tr("主代理已先回复；等 {count} 个 worker 汇报，再读它的总结……", count=outstanding))
        if commands and self.callbacks.on_activity:
            self.callbacks.on_activity(tr("模型已先回复；还有 {count} 个后台命令在跑，等它们跑完，再读模型接下来的回复……", count=commands))
        self.report_status()

    def end_wait(self, outstanding: int, reason: str, commands: int = 0) -> None:
        if outstanding and commands:
            self.wait_note = tr("（{reason}，还有 {count} 个 worker 没有汇报、{commands} 个后台命令没有跑完（已随会话一起停掉），这一轮先收尾。）",
                                reason=reason, count=outstanding, commands=commands)
        elif outstanding:
            self.wait_note = tr("（{reason}，还有 {count} 个 worker 没有汇报，这一轮先收尾。）", reason=reason, count=outstanding)
        elif commands:
            self.wait_note = tr("（{reason}，还有 {count} 个后台命令没有跑完，已随会话一起停掉，这一轮先收尾。）", reason=reason, count=commands)
        elif not self.wait_note:
            last = self.view.last_planner() if self.view is not None else None
            if last is None or last.tools:
                self.wait_note = tr("（{reason}，没等到主代理最后的总结，这一轮先收尾。）", reason=reason)

    def cover(self, since: float, until: float) -> None:
        first = self.covered[-1][1] if self.covered else 0
        if self.tail is not None and (self.workers_started() or self.open_commands()):
            self.tail.read()
        upto = len(self.tail.steps) if self.tail is not None else 0
        self.covered.append((first, max(first, upto), since, until))
        self.covered_until = until

    def _covered(self, planner: _Planner, inputs: Sequence[int] = ()) -> bool:
        for first, upto, since, until in self.covered:
            if first <= planner.ordinal < upto:
                if since:
                    boundary = next((ordinal for ordinal in inputs if first <= ordinal < upto), None)
                    if boundary is not None and planner.ordinal < boundary:
                        return False
                    if boundary is None and planner.at is not None and planner.at < int(since):
                        return False
                if planner.at is not None and (planner.at > int(until) or (
                        planner.at == int(until) and planner.text and _same_text(planner.text) not in self.seen)):
                    return False
                return True
        return bool(planner.text and _same_text(planner.text) in self.seen and planner.at is not None
                    and planner.at <= int(self.covered_until))

    def harvest(self, view: _ParentView, *, live_prompt: bool) -> None:
        if live_prompt or not self.covered:
            return
        for planner in view.planners:
            if planner.ordinal in self.harvested or self._covered(planner, view.inputs):
                continue
            self.harvested.add(planner.ordinal)
            self.calls += 1
            for key, value in planner.counts.items():
                self.counts[key] = self.counts.get(key, 0) + value
            if planner.text and not any(_same_text(planner.text) in block for block in self.seen):
                self.seen.add(_same_text(planner.text))
                if self.late_pending and self.callbacks.on_progress:
                    self.callbacks.on_progress(self.late_pending)
                self.late_pending = planner.text
                self.late_texts.append(planner.text)
            for call in planner.tools:
                name = str(call.get("name") or "tool")
                args = call.get("args") if isinstance(call.get("args"), Mapping) else {}
                count, roles = worker_starts(name, args)
                self.late_spawned += count
                self.roles += roles
                activity = tool_activity({"name": name, "rawInput": args}, self.cwd)
                if activity and self.callbacks.on_activity:
                    self.callbacks.on_activity(activity)

    def check_compaction(self) -> None:
        if self.tail is None or self.failure or not self.stop_reasons or any(
                STOP_REASONS.get(reason) != "done" for reason in self.stop_reasons):
            return
        self.tail.read()
        if not self.tail.found or self.tail.broken or not self.tail.steps:
            return
        if any(step.get("type") == "CHECKPOINT" for step in self.tail.steps):
            return
        self.compaction_note = tr("压缩回合正常结束，但 agy 的记录文件里没有新的压缩点（CHECKPOINT），没能确认会话已经压缩。")

    def on_session(self, opened: Mapping[str, Any]) -> None:
        modes = opened.get("modes")
        if isinstance(modes, Mapping) and isinstance(modes.get("currentModeId"), str):
            self.observed_mode = modes["currentModeId"]

    def on_config(self, options: Any) -> None:
        base = config_value(options, MODEL_OPTION)
        if self.pinned_base:
            self.actual_model = spelled_model(self.pinned_base, self.pinned_level)
        elif base:
            self.actual_model = base
        self.report_status()

    def on_update(self, update: Mapping[str, Any], *, refused: bool | None = False) -> None:
        kind = update.get("sessionUpdate")
        if kind in ("agent_message_chunk", "tool_call", "tool_call_update") and self._spare(update):
            return
        if self.thinking and (kind == "agent_message_chunk"
                              or kind == "tool_call_update" and update.get("status") in TOOL_DONE_STATES):
            self.thinking = False
            if self.callbacks.on_thinking:
                self.callbacks.on_thinking(0)
        if kind == "agent_message_chunk":
            content = update.get("content")
            text = content.get("text") if isinstance(content, Mapping) else None
            if isinstance(text, str) and text:
                if self.current and self.calls_since_text:
                    if self.open_answer:
                        self._close_answer(progress=True)
                    else:
                        self._keep_block()
                self.current.append(text)
                self.since_tool = True
                self.calls_since_text = 0
        elif kind == "tool_call":
            self._on_tool_call(update)
            if says_among_others(update) and update.get("toolCallId"):
                self.steps_at_end.add(str(update["toolCallId"]))
            elif self.callbacks.on_step and not says(update):
                self.callbacks.on_step()
        elif kind == "tool_call_update":
            self._on_tool_update(update, refused)
            if update.get("status") in TOOL_DONE_STATES and str(update.get("toolCallId") or "") in self.steps_at_end:
                self.steps_at_end.discard(str(update["toolCallId"]))
                if self.callbacks.on_step:
                    self.callbacks.on_step()
        elif kind == "agent_thought_chunk":
            if self.answering and self.callbacks.on_thinking:
                self.thinking = True
                self.callbacks.on_thinking(None)
        elif kind == "plan":
            if self.callbacks.on_tasks:
                self.callbacks.on_tasks(plan_items(update))
        elif kind == "config_option_update":
            self.on_config(update.get("configOptions"))
            return
        elif kind == "current_mode_update":
            mode = update.get("currentModeId")
            if isinstance(mode, str) and mode:
                self.observed_mode = mode
        elif kind == "available_commands_update":
            listed = available_commands(update)
            if listed is not None:
                self.commands = listed
        elif kind == "usage_update" and not self.compacting:
            if self.answering:
                self.calls_since_text += 1
            if not self.answering:
                self.spare_seq += 1
                self.spare_usage_at = self.spare_seq
            used, size = update.get("used"), update.get("size")
            if isinstance(used, int) and not isinstance(used, bool) and used > 0:
                self.context_used = used
                self.live_context = True
            if isinstance(size, int) and not isinstance(size, bool) and size > 0:
                self.context_window = size
            if (self.context_limit is None and self.limit_reads < AGY_CEILING_READS
                    and self.conversation_db is not None):
                self.limit_reads += 1
                self.context_limit = context_limit_from_conversation(self.conversation_db, self.context_window)
        self.report_status()

    def _keep_block(self) -> None:
        if self.pending and self.callbacks.on_progress:
            self.callbacks.on_progress(self.pending)
        self.pending = None
        self._flush_block()
        if self.last_block:
            self.kept_answers.append(self.last_block)
            self.last_block = None

    def _flush_block(self) -> None:
        text = "".join(self.current).strip()
        self.current = []
        if text:
            self.pending = text
            self.last_block = text
            self.seen.add(_same_text(text))

    def _on_tool_call(self, update: Mapping[str, Any]) -> None:
        call_id = str(update.get("toolCallId") or "")
        if call_id and call_id in self.tools:
            return
        self.tools[call_id or f"#{len(self.tools)}"] = dict(update)
        self.calls += 1
        if call_id and is_command(update):
            self.shell.call(call_id, tool_input_of(update).get("CommandLine"))
        count, roles = worker_starts(tool_name_of(update), tool_input_of(update))
        if count:
            self.spawned += count
            self.starts[call_id or f"#{len(self.tools)}"] = count
            self.roles += roles
        self.since_tool = False
        show = (self.callbacks.on_aside or self.callbacks.on_progress) if says(update) else self.callbacks.on_progress
        if self.open_answer:
            self._close_answer(progress=True, show=show)
        if self.current and (self.calls_since_text >= 2 or self.kept_answers):
            self._keep_block()
        self._flush_block()
        if self.pending and show:
            show(self.pending)
        self.pending = None
        activity = tool_activity(update, self.cwd)
        if activity and self.callbacks.on_activity:
            self.callbacks.on_activity(activity)

    def _on_tool_update(self, update: Mapping[str, Any], refused: bool | None) -> None:
        call_id = str(update.get("toolCallId") or "")
        known = self.tools.get(call_id)
        if known is None:
            self._on_tool_call(update)
            known = self.tools.get(call_id, {})
        merged = {**known, **{key: value for key, value in update.items() if value is not None}}
        self.tools[call_id] = merged
        status = update.get("status")
        if call_id and is_command(merged):
            self.shell.call(call_id, tool_input_of(merged).get("CommandLine"))
            if status == "failed" and refused:
                self.shell.denied(call_id)
            elif status in TOOL_DONE_STATES:
                self.shell.result(call_id)
        if status == "failed" and call_id in self.starts:
            self.spawn_failed.add(call_id)
        if status == "failed" and refused is not None:
            name = tool_name_of(merged)
            if refused:
                note = tr("工具 {tool} 已按拒绝处理", tool=name)
            else:
                message = tool_output_text(update) or tr("没有给出原因")
                note = tr("工具 {tool} 出错：{message}", tool=name, message=_one_line(message, 200))
            if note not in self.notes:
                self.notes.append(note)
                if self.callbacks.on_activity:
                    self.callbacks.on_activity(note)
        path = written_file(merged, self.cwd)
        if path and path not in self.written:
            self.written.append(path)

    def on_prompt_response(self, message: Mapping[str, Any], *, more: bool) -> None:
        self.responses += 1
        error = message.get("error")
        result = message.get("result") if isinstance(message.get("result"), Mapping) else {}
        if error is not None:
            text = error_text(error)
            if text and text not in self.errors:
                self.errors.append(text)
            reason = "error"
        else:
            reason = str(result.get("stopReason") or "")
            if not reason:
                self.errors.append(tr("Antigravity 结束了这一轮，但没有说明原因。"))
        self.stop_reasons.append(reason)
        if self.since_tool or reason not in ("cancelled", "error"):
            self.calls += 1
        if self.open_answer:
            self._close_answer(progress=more)
        if more and reason == "end_turn" and self.echoes <= self.responses and not (self.since_tool and self.calls_since_text):
            self.open_answer = True
        else:
            self._close_answer(progress=more)
        usage = result.get("usage")
        if isinstance(usage, Mapping):
            counts = usage_counts(usage)
            for key, value in counts.items():
                self.counts[key] = self.counts.get(key, 0) + value
            if self.first_usage is None:
                self.first_usage = usage
            self.last_usage = usage
            sent = counts["input_tokens"] + counts["cache_read"]
            if sent > 0 and not self.live_context and self.calls - self.calls_answered == 1:
                self.context_used = sent
        self.calls_answered = self.calls
        if not more:
            self.answering = False
            self.held = tuple(self._held_now())
        self.report_status()

    def _close_answer(self, *, progress: bool, show: Callable[[str], None] | None = None) -> None:
        self._flush_block()
        self.since_tool = False
        self.pending = None
        self.open_answer = False
        answer = "\n\n".join(part for part in [*self.kept_answers, self.last_block or ""] if part)
        self.kept_answers = []
        self.last_block = None
        if answer:
            self.texts.append(answer)
            show = show or self.callbacks.on_progress
            if progress and show:
                show(answer)

    def on_user_message(self) -> None:
        self.echoes += 1
        if self.open_answer:
            self._close_answer(progress=True)

    def result(self, *, raw_path: Path, cli_session_id: str | None, stop_requested: bool, exit_code: int | None,
               stderr_tail: Sequence[str], pricing: Pricing | None, effort: str | None,
               transcript: Path | None = None, unanswered: int = 0, binary: str = "agy",
               ended_alone: bool = False, started: bool = False) -> TurnResult:
        if self.open_answer or self.held_open:
            self._close_answer(progress=False)
        interrupted = "cancelled" in self.stop_reasons or self.wait_stopped
        if self.failure and stop_requested:
            status = "interrupted"
        elif self.failure:
            status = "failed"
        elif interrupted or (stop_requested and not self.responses):
            status = "interrupted"
        elif self.held_open and not self.errors:
            status = "done"
        elif self.errors or not self.responses or any(STOP_REASONS.get(reason) != "done" for reason in self.stop_reasons):
            status = "failed"
        else:
            status = "done"
        parts: list[str] = [self.failure or ""]
        found_gone = ""
        gone = not self.responses and status != "interrupted"
        if gone and not self.errors and not "".join(stderr_tail).strip() and (not self.failure or ended_alone):
            found_gone = self.failure or ""
            parts = [silent_exit_error("Antigravity", binary, exit_code, self.turn_id, started=started)]
        elif gone and not self.failure:
            parts.append(tr("Antigravity 没有给出结果就退出了（exit {code}）。", code=exit_code))
        parts += self.errors
        if "refusal" in self.stop_reasons:
            parts.append(tr("模型拒绝了这个请求（stopReason refusal）。"))
        unknown = [reason for reason in self.stop_reasons if reason not in STOP_REASONS and reason != "error"]
        if status == "failed" and unknown and not any(parts):
            parts.append(tr("Antigravity 结束了这一轮，但没有报告成功（状态：{status}），也没有给出原因。",
                            status=tr("、").join(dict.fromkeys(unknown))))
        brief = short_error(stderr_tail)
        if brief and brief not in parts:
            parts.append(brief)
        tail = "".join(stderr_tail).strip()
        tail = "\n".join(line for line in tail.splitlines()
                         if line.strip() and not (line.startswith("error: ") and line[len("error: "):].strip() in parts)).strip()
        error_text_ = joined_error(parts, found_gone or (tail[-4000:] if status != "done" else ""))
        final_text = "\n\n---\n\n".join(self.texts) if self.texts and not self.compacting else None
        if self.waited and not self.compacting:
            late = list(self.late_texts)
            workers, read = self.workers_started(), bool(late)
            unread = self.degraded or self.blind or self.view is None
            spare = self.spare_answer() if unread and not read else ""
            if spare:
                late.append(spare)
            elif workers and (self.degraded or (self.view is None and not read)):
                late.append(tr("（worker 的汇报和主代理之后的总结没能从 agy 的记录文件里读出来（找不到或格式变了），这里只有主代理先给的回复。）"))
            if not spare and (self.blind or (self.view is None and not workers)) and not read:
                late.append(tr("（后台命令跑完之后模型说的话没能从 agy 的记录文件里读出来（找不到或格式变了），这里只有它先给的回复。）"))
            if self.wait_note:
                late.append(self.wait_note)
            final_text = "\n\n".join(part for part in [final_text or "", *late] if part) or None
        elif self.held_open and self.wait_note:
            final_text = "\n\n".join(part for part in [final_text or "", self.wait_note] if part)
        daemons = self.running_daemons() if not self.compacting else 0
        if daemons:
            note = tr("（这一轮起的 {count} 个常驻命令（如服务）已随会话结束一起停掉。要它在这一轮之后继续跑，得让模型用脱离会话的方式起，比如 `nohup setsid … &`。）",
                      count=daemons)
            final_text = f"{final_text}\n\n{note}" if final_text else note
        if status == "done":
            error_text_ = None
            if "max_tokens" in self.stop_reasons:
                note = tr("（回答在输出上限处被截断。）")
                final_text = f"{final_text}\n\n{note}" if final_text else note
            note = follow_up_notice(0, unanswered)
            if note:
                final_text = f"{final_text}\n\n{note}" if final_text else note
        cost: float | None = None
        if pricing is not None and any(self.counts.values()):
            cost = pricing.cost(self.actual_model, **self.counts)
        level = AGY_EFFORT_SUFFIX.search(self.actual_model or "")
        context = context_from_transcript(transcript) if self.responses and not self.compacting else None
        limit = (context_limit_from_conversation(self.conversation_db, self.context_window)
                 if self.conversation_db is not None and not self.compacting else None)
        first = self.first_usage or {}
        cache_read = first.get("cachedReadTokens") if isinstance(first.get("cachedReadTokens"), int) else None
        written = first.get("cachedWriteTokens")
        cache_write = written if isinstance(written, int) and not isinstance(written, bool) and written > 0 else None
        sent = first.get("inputTokens") if isinstance(first.get("inputTokens"), int) else 0
        cache_input = (sent + (cache_read or 0)) if self.first_usage is not None and sent + (cache_read or 0) > 0 else None
        return TurnResult(
            status=status,
            final_text=final_text,
            error=error_text_,
            cli_session_id=cli_session_id,
            actual_model=self.actual_model,
            raw_log_path=str(raw_path),
            context_used_tokens=None if self.compacting else (context if context is not None else self.context_used),
            context_window_tokens=None if self.compacting else self.context_window,
            context_limit_tokens=limit,
            cost_usd=cost,
            cost_local=pricing is not None,
            written_files=tuple(self.written),
            effort=level.group(1) if level else (effort or None),
            account=AntigravityRunner.last_account,
            num_turns=0 if self.compacting else self.calls,
            unreadable_history=unreadable_history(status, [] if self.compacting else [*self.texts, *self.late_texts], error_text_),
            subagents=self.subagents({"done": "completed", "interrupted": "stopped"}.get(status, "failed")),
            cache_read_tokens=cache_read,
            cache_write_tokens=cache_write,
            cache_input_tokens=cache_input,
            compaction_note=self.compaction_note if status == "done" else None,
            commands=self.commands,
        )
