
from __future__ import annotations
from .clock import epoch_of
from . import context_view
from .i18n import N_, tr

import os
import re
import sys
import hashlib
import json
from datetime import datetime
from pathlib import Path
from collections.abc import Mapping, Sequence
from typing import Any

HOUR = 3600.0

WINDOW = {
    "claude": (HOUR, 600.0),
    "codex": (1800.0, 300.0),
    "antigravity": (600.0, 300.0),
}
DEFAULT_WINDOW = (HOUR, 600.0)

UNAVAILABLE: dict[str, str] = {
    "antigravity": N_(
        "Antigravity（Gemini）的上下文缓存只保留几分钟（5～10 分钟左右），要保住就得每几分钟发一次，"
        "比回来时重读一遍还贵，所以这个后端不提供保温。"
    ),
}

ANCHOR_SLACK_SECONDS = 300.0

MAX_HOURS = 720.0

MIN_HIT_RATIO = 0.8

MAX_MISSES = 2

RETRY_DELAY = 60.0
RETRY_MARGIN = 60.0
_OVERLOADED = re.compile(r"\b529\b|overloaded", re.IGNORECASE)


def overloaded(status: int | None, error: str | None) -> bool:
    if status is not None:
        return status == 529
    return bool(_OVERLOADED.search(error or ""))


def retry_fits(anchor: float | None, failed_at: float, ttl: float, scan: float = 0.0) -> bool:
    return anchor is not None and failed_at + RETRY_DELAY + scan + RETRY_MARGIN <= anchor + ttl


PROMPT = "保温 tick：不要做任何事，不要调用任何工具，只回复一个字「在」。"


def is_tick(user_text: str) -> bool:
    return user_text.strip() == PROMPT


def window(backend: str) -> tuple[float, float]:
    return WINDOW.get(backend, DEFAULT_WINDOW)


def unavailable(backend: str | None) -> str | None:
    text = UNAVAILABLE.get(str(backend or ""))
    return tr(text) if text else None


def anchor(started_at: float | None, ended_at: float | None) -> float | None:
    if ended_at is None:
        return started_at
    if started_at is None:
        return ended_at
    return max(started_at, ended_at - ANCHOR_SLACK_SECONDS)


def tick_due_at(backend: str, last_turn_at: float) -> float:
    ttl, margin = window(backend)
    return last_turn_at + ttl - margin


def due(backend: str, last_turn_at: float, now: float) -> bool:
    ttl, margin = window(backend)
    return ttl - margin <= now - last_turn_at < ttl


def expires_at(last_prompt_at: float, hours: float) -> float:
    return last_prompt_at + hours * HOUR


def clamp_hours(hours: float) -> float:
    return min(max(hours, 0.5), MAX_HOURS)


def miss(
    *, read: int | None, written: int | None, ttl: str | None, total: int | None = None
) -> tuple[str, bool] | None:
    if ttl == "5m":
        return (tr("缓存写入落在 5 分钟档（账号可能进入超额），这个周期的保温接不上"), True)
    if read is None:
        return (tr("这一轮读不到缓存用量，无法确认保温有效"), True)
    if total:
        ratio = read / total
        if ratio < MIN_HIT_RATIO:
            return (tr('缓存命中率只有 {p1:.0f}%（读 {read:,} / 输入合计 {total:,}）', p1=ratio * 100, read=read, total=total), False)
    elif written is not None and read < written:
        return (tr('缓存没命中（读 {read:,}，新写 {written:,}）', read=read, written=written), False)
    return None


def resumable(*, read: int | None, written: int | None, ttl: str | None) -> bool:
    return (read is not None or written is not None) and ttl != "5m"


CURRENCY = "$"


def money(value: float) -> str:
    return f"{CURRENCY}{value:.2f}" if abs(value) >= 0.01 else f"{CURRENCY}{value:.4f}"


_epoch = epoch_of


CARD_SHOWN = 3
CARD_MAX_CHARS = 8000


def _card_clock(stamp: str | None) -> str:
    started = _epoch(stamp)
    return datetime.fromtimestamp(started).astimezone().strftime("%m-%d %H:%M") if started is not None else "?"


def card_line(index: int, tick: Mapping[str, Any]) -> str:
    ref = tr(' · 回合 {ref}', ref=str(tick["id"])[:8]) if tick.get("id") else ""
    return _card_line(index, tick) + ref


def _card_line(index: int, tick: Mapping[str, Any]) -> str:
    when = _card_clock(tick.get("started_at") or tick.get("queued_at"))
    status = tick.get("status")
    if status in ("queued", "running"):
        return tr('{index}. {when} · 进行中…', index=index, when=when)
    if status == "failed":
        error = " ".join(str(tick.get("error") or tr("未知错误")).split())[:120]
        return tr('{index}. {when} · ❌ 失败：{error}', index=index, when=when, error=error)
    if status == "interrupted":
        return tr('{index}. {when} · ⏹️ 中断', index=index, when=when)
    read, written, cost = tick.get("cache_read_tokens"), tick.get("cache_write_tokens"), tick.get("cost_usd")
    total = tick.get("cache_input_tokens")
    if read is None:
        if not tick.get("actual_model"):
            note = str(tick.get("final_text") or "").strip().removeprefix("🌡️").strip()
            return tr('{index}. {when} · {note}', index=index, when=when, note=note[:200] or tr("没有发"))
        return tr('{index}. {when} · 完成，但读不到缓存用量', index=index, when=when)
    spent = money(float(cost)) if cost is not None else "—"
    if written is None and total:
        line = tr('{index}. {when} · 命中 {read} · 未缓存 {uncached} · {money}', index=index, when=when,
                  read=f"{read:,}", uncached=f"{max(0, total - read):,}", money=spent)
    elif written is None:
        line = tr('{index}. {when} · 命中 {read} · {money}', index=index, when=when, read=f"{read:,}", money=spent)
    else:
        line = tr('{index}. {when} · 命中 {read} · 新写 {written} · {money}', index=index, when=when,
                  read=f"{read:,}", written=f"{written:,}", money=spent)
    verdict = miss(read=read, written=written, ttl=None, total=total)
    return line + (tr(' · ⚠️ {reason}', reason=verdict[0]) if verdict else "")


def context_share(view: Any) -> str:
    if view is None:
        return ""
    return tr(' · 上下文 {context}', context=context_view.card_text(view))


def card_text(ticks: Sequence[Mapping[str, Any]], context: "context_view.ContextView | None" = None) -> str:
    count = len(ticks)
    first = ticks[0].get("started_at") or ticks[0].get("queued_at") if ticks else None
    last = ticks[-1].get("started_at") or ticks[-1].get("queued_at") if ticks else None
    when = _card_clock(first)
    started, ended = _epoch(first), _epoch(last)
    if count > 1 and started is not None and ended is not None:
        seconds = max(0.0, ended - started)
        span = tr('（约 {p1:.1f} 小时）', p1=seconds / 3600) if seconds >= 3600 else tr('（约 {p1} 分钟）', p1=max(1, round(seconds / 60)))
        end = _card_clock(last)
        when = f"{when} → {end[6:] if end[:5] == when[:5] else end}{span}"
    sent = [tick for tick in ticks if tick.get("cache_read_tokens") is not None]
    totals = ""
    if sent:
        read = f"{sum(int(t['cache_read_tokens']) for t in sent):,}"
        spent = (money(sum(float(t['cost_usd']) for t in sent if t.get('cost_usd') is not None))
                 if any(t.get('cost_usd') is not None for t in sent) else "—")
        writes = [int(t["cache_write_tokens"]) for t in sent if t.get("cache_write_tokens") is not None]
        uncached = [max(0, int(t["cache_input_tokens"]) - int(t["cache_read_tokens"]))
                    for t in sent if t.get("cache_write_tokens") is None and t.get("cache_input_tokens")]
        if writes:
            totals = tr(' · 命中合计 {read} · 新写合计 {written} · 合计 {money}',
                        read=read, written=f"{sum(writes):,}", money=spent)
        elif uncached:
            totals = tr(' · 命中合计 {read} · 未缓存合计 {uncached} · 合计 {money}',
                        read=read, uncached=f"{sum(uncached):,}", money=spent)
        else:
            totals = tr(' · 命中合计 {read} · 合计 {money}', read=read, money=spent)
    totals += context_share(context)
    blocks = [tr('🌡️ **保温** · 共 {count} 次 · {when}{totals}', count=count, when=when, totals=totals)]
    lines = [card_line(index, tick) for index, tick in enumerate(ticks, 1)]
    earlier, shown = lines[:-CARD_SHOWN], lines[-CARD_SHOWN:]
    if earlier:
        blocks.append("```spoiler " + tr('更早的 {count} 次', count=len(earlier)) + "\n" + "\n".join(earlier) + "\n```")
    if shown:
        blocks.append("\n".join(shown))
    blocks.append(tr("`/keepalive off` 可关闭。"))
    return "\n\n".join(blocks)


def streak_text(
    ticks: int, spent: float, since: str | None, until: str | None, *, past: bool = False,
    written: int = 0, unknown: int | None = None,
) -> str:
    span = ""
    started, ended = _epoch(since), _epoch(until)
    if started is not None and ended is not None:
        seconds = max(0.0, ended - started)
        span = tr('（约 {p1:.1f} 小时）', p1=seconds / 3600) if seconds >= 3600 else tr('（约 {p1} 分钟）', p1=max(1, round(seconds / 60)))
    lead = tr("上一段连续保温") if past else tr("这次已连续保温")
    writes = ""
    missing = ticks if unknown is None else unknown
    if missing < ticks:
        writes = tr('，累计新写 {written} token', written=f"{written:,}")
        if missing:
            writes += tr('（{missing} 次没有记录）', missing=missing)
    return tr('{lead} {ticks} 次{span}，花了 {money}{writes}。', lead=lead, ticks=ticks, span=span, money=money(spent), writes=writes)


CACHE_SETTING_KEYS = (
    "alwaysThinkingEnabled",
    "fastMode", "fastModePerSessionOptIn",
    "outputStyle", "language", "agent", "includeGitInstructions", "claudeMd",
    "enabledPlugins", "enableArtifact", "enableWorkflows", "disableWorkflows",
    "disableClaudeAiConnectors", "disableAgentView",
    "enableAllProjectMcpServers", "enabledMcpjsonServers", "disabledMcpjsonServers",
    "allowedMcpServers", "deniedMcpServers",
)
CACHE_ENV_KEYS = ("MAX_THINKING_TOKENS", "CLAUDE_CODE_DISABLE_FAST_MODE", "CLAUDE_CODE_DISABLE_ADVISOR_TOOL")


def managed_settings_path(platform: str = sys.platform, environ: Mapping[str, str] = os.environ) -> Path:
    if platform == "win32":
        return Path(environ.get("ProgramFiles") or r"C:\Program Files") / "ClaudeCode" / "managed-settings.json"
    if platform == "darwin":
        return Path("/Library/Application Support/ClaudeCode/managed-settings.json")
    return Path("/etc/claude-code/managed-settings.json")


MANAGED_SETTINGS = managed_settings_path()


class _Unreadable(Exception):
    pass


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise _Unreadable(str(path)) from exc


def _digest(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def settings_fingerprint(
    cwd: str | Path, claude_home: str | Path, *, permission_mode: str | None = None,
    managed: Path = MANAGED_SETTINGS,
) -> dict[str, str] | None:
    try:
        return _settings_fingerprint(Path(cwd), Path(claude_home), permission_mode, managed)
    except _Unreadable:
        return None


def _settings_fingerprint(project: Path, home: Path, permission_mode: str | None, managed: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    sources = {
        "managed": managed, "user": home / "settings.json",
        "project": project / ".claude" / "settings.json", "local": project / ".claude" / "settings.local.json",
    }
    for scope, path in sources.items():
        data = _read_json(path)
        if not isinstance(data, dict):
            continue
        for key in CACHE_SETTING_KEYS:
            if key in data:
                found[f"{scope}:{key}"] = _digest(data[key])
        env = data.get("env")
        for key in CACHE_ENV_KEYS:
            if isinstance(env, dict) and key in env:
                found[f"{scope}:env.{key}"] = _digest(env[key])
        deny = (data.get("permissions") or {}).get("deny") if isinstance(data.get("permissions"), dict) else None
        whole = sorted(rule for rule in deny if isinstance(rule, str) and "(" not in rule) if isinstance(deny, list) else []
        if whole:
            found[f"{scope}:permissions.deny"] = _digest(whole)
    state = _read_json(home.parent / ".claude.json")
    if isinstance(state, dict):
        if state.get("mcpServers"):
            found["claude.json:mcpServers"] = _digest(state["mcpServers"])
        projects = state.get("projects")
        mine = projects.get(str(project)) if isinstance(projects, dict) else None
        if isinstance(mine, dict) and mine.get("mcpServers"):
            found["claude.json:project.mcpServers"] = _digest(mine["mcpServers"])
    servers = _read_json(project / ".mcp.json")
    if servers:
        found["project:.mcp.json"] = _digest(servers)
    if permission_mode:
        found["bot:permission-mode"] = _digest(permission_mode)
    return found


def changed_settings(before: dict[str, str], now: dict[str, str]) -> list[str]:
    keys = sorted(key for key in set(before) | set(now) if before.get(key) != now.get(key))
    return sorted({key.split(":", 1)[1] for key in keys})
