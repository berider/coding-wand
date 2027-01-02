from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import time

from . import keepalive, pending_restart, search
from . import diskspace
from .accounts import LOGIN, active_account, effective_account, list_accounts, read_token, set_active_account
from .accounts import set_worker_account, worker_account
from . import attachments as attachments_module
from .attachments import extract_uploads, format_size, plan_local_paths
from .backends import BACKENDS, label as backend_label, normalize as normalize_backend
from .config import Settings
from .context_view import AUTOCOMPACT, DEFAULT, ContextView, session_view, usable_limit
from .events import DecodedEvent, MessageUpdateEvent, StreamMessageEvent
from .claude_runner import compact_prompt, expose_transcript_to_root, same_permission_mode
from .codex_runner import SIDE_PROMPT, SIDE_PROMPT_EN, review_target
from .native_sync import (
    COMPACT_PROMPT,
    TIP_EMPTY,
    codex_thread_names,
    find_agy_transcript,
    find_codex_rollout,
    find_transcript,
    list_agy_conversations,
    list_codex_rollouts,
    read_agy_transcript,
    read_codex_rollout,
    read_transcript,
    snapshot_of,
    write_custom_title,
)
from .model_catalog import ORCHESTRATOR_HINT, orchestrates
from .native_slash import CARRIED_OUT, command_name, unwrapped
from .policy import AccessPolicy, IncomingScope
from .state import StateConflict, StateStore, epoch_of
from .transport_server import DEFAULT_MAX_TOPIC_LENGTH
from . import i18n
from .i18n import N_, tr
from .workers import FIRST_FRAME_MARK

log = logging.getLogger(__name__)

SESSION_ID_PATTERN = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
MODEL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-\[\]]{0,63}$")
EFFORT_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
HELP_TEXT = N_(
    "可用命令：\n"
    "- `/new <claude|codex|antigravity> [目录]`：在当前话题新建会话（`agy` 是 antigravity 的简写）；目录相对工作区根，省略则用根目录\n"
    "- `/sessions <claude|codex|antigravity> [数量]`：列出 VS Code/CLI 里最近的原生会话\n"
    "- `/attach <claude|codex|antigravity> <session-id>`：把当前话题绑定到已有会话，之后两边可接着聊\n"
    "- `/status`：查看当前话题的会话与任务状态\n"
    "- `/model [模型名|auto]`：查看后端真实的模型目录，或固定本会话后续任务使用的模型；只写 `fable` / `opus` / `sonnet` / `haiku` 取该系列最新一代，名字后的 `[1m]` 可省略\n"
    "- `/effort [等级|auto]`：查看或固定本会话的 Effort（思考强度）；候选按后端目录里当前模型列出的来（目录里不带档位的模型，如 Haiku 4.5，没有可设的；Codex 部分模型多一档 `ultra`）\n"
    "- `/send <文件路径>`：把工作区里的文件发到本话题（相对会话目录或绝对路径）\n"
    "- `/discard`：放弃尚未交给任务的附件（文件仍保留在服务器）\n"
    "- `/context`：查看上下文占用与压缩建议\n"
    "- `/autocompact [大小|auto]`：查看或设定本会话上下文到多大就自动压缩，如 `/autocompact 40万`；`auto` 恢复默认\n"
    "- `/compact [模型]`：压缩会话上下文。**带模型名就只用那个模型压这一次**，压完自动还原，"
    "不改会话本身的模型设置。压缩要整段读一遍上下文，**缓存已冷**时是最贵的一轮，换便宜模型能省很多；"
    "缓存还热时换反而更贵，刚聊过就换会先提醒你。代价是那份摘要就是本会话以后的全部记忆，"
    "事情做完了用 `sonnet`，做到一半用 `opus`/`fable`\n"
    "- `/review [目标]`：让 CLI 做它自带的代码审查，作为本会话的一轮，像任务一样排队、`/stop` 能停，结果就是这一轮的回答。Codex：不带参数审还没提交的改动，`base <分支>` 和那个分支比，`commit <提交>` 审那个提交，别的文字照你的说明审；审查从空白上下文开始。Claude Code：原样交给它自己的 `/review`，目标用文字写，如 `/review base main`。Antigravity 没有自带审查，只回一句说明\n"
    "- `/keepalive [on [小时]|off|status]`：**新会话默认关闭**，要用得自己开。开了之后会话空闲一段时间"
    "（Claude 50 分钟、Codex 25 分钟，按各自的缓存寿命定）就自动发一条最小请求续住上下文缓存，"
    "回来时读缓存而不是重写缓存；它以普通任务的形式进队列，"
    "每次花多少你都看得见。**上下文越大越值得开**，压缩过的小会话基本没必要。Antigravity 不提供保温（缓存只留几分钟），在它的会话里发只回说明\n"
    "- `/usage`：查看各账号的订阅额度窗口（任何话题可用）；`/usage reset` 在 Codex 触顶时兑换 1 张限额重置券\n"
    "- `/account [标签]`：查看或切换 Bot 跑 Claude 任务用的订阅账号（任何话题可用；`login` 是 CLI 自己的登录）；`/account worker <标签>` 指定 worker（agent 用 `agent-work` 派出的会话）用的账号，`/account worker off` 取消\n"
    "- `/find <词>`：在本频道里做纯字符串搜索（任何话题可用；多个词空格分开表示都要出现）\n"
    "- `/files [词]`：列出本话题里 Bot 发过的文件，新的在前、每次 30 个，点名字直接打开；接着再发一次同样的命令往下列 30 个；"
    "带词只列名字含它的，如 `/files 报告`、`/files pdf`\n"
    "- `/restart`：重启 Bot 进程以加载新代码（任何具名话题可用；有任务在跑时改为排队，全部结束后自动重启，`/restart cancel` 取消）\n"
    "- `/upgrade [claude|codex|antigravity] [版本]`：不带参数时从 git 远端更新 Bot 自己（空闲时自动重启）；带后端名时让 Bot 自己升级这个 CLI（任何话题可用；有任务在跑时拒绝），升完报告新旧版本和参数审计；之后新起的任务就用新版本\n"
    "- `/recap [n]`：回看该会话最近 n 轮（默认 1，最多 5）的问与答，不影响同步\n"
    "- `/rename <新名称>`：改会话名称（Claude、Codex 在 VS Code 列表里同步可见；Antigravity 只改 Bot 这边的名字，`agy` 里仍是原名）\n"
    "- `/fork [-N] [新话题名] [预览]`：分叉出一条支线，`-N` 表示往前 N 轮（保温不算）开始分。带名字：支线开在这个新话题里、也叫这个名字，本话题不变；不带：本话题改跟支线（名字不变），原会话改名「原名 原始」，到别的话题 `/attach` 接回（Codex 线程被 VS Code 占用时也用它绕开；Antigravity 会话不能分叉）\n- `/rewind -N [预览]`：本话题往前退 N 轮（保温不算），从那里接着聊；Claude 会话连同那几轮里用写文件、改文件工具改过的文件一起恢复（Codex 只退对话）。后面加「预览」只显示退到哪里、丢掉哪几轮、会恢复哪些文件，不执行（Antigravity 会话不能回退）\n"
    "- `/diff [-N]`：看最近一轮任务用编辑工具改了哪些文件、各加减几行（`-N` 往前数本话题里 Bot 跑过的第 N 个任务，保温和压缩不算）；不花额度。用命令改的文件不在内\n"
    "- `/permission [auto|manual]`：查看或切换本会话的权限（Claude、Antigravity；Codex 不分模式）：manual 时跑命令、改文件前先在话题里问你，回复 `允许`、`永久允许`（本项目以后不再问这条命令）或 `拒绝`\n"
    "- `/restore -N [预览]`：只把最近 N 轮里改过的文件恢复到那轮开始前，对话不变（只有 Claude 会话有文件备份；恢复前先把现有内容备份）\n"
    "- `/btw <问题>`：旁问。拿当前对话的副本回答一个问题，任务在跑也不打断；问答不进会话记录\n"
    "- `/stop`：中断正在运行的任务并取消排队中的任务，保留会话上下文；`/close`：解除本话题绑定，原生会话保留\n"
    "- `/queue [cancel <序号>]`：查看本会话排队中的任务，或取消其中一项；忙时发的消息和 `/compact` 都会排队，重启不丢\n"
    "- `/tell [ok|no <编号>]`：会话之间转交消息。一个会话的 agent 想给你的另一个会话带话时（它运行 `agent-tell`），Bot 在本话题发一张卡片：发给谁、全文、编号；"
    "`/tell ok <编号>` 同意发送那一条，`/tell no <编号>` 不发，不带参数列出在等你同意的。你同意之前什么都不会送过去，24 小时没回复就不发（任何具名话题可用）\n"
    "- `/board [名字|leave 名字]`：留言板，几个会话的 agent 互相留言的地方。`/board <名字>` 把本会话放进去，它的 agent 才能看、能发；"
    "`/board leave <名字>` 移出；不带参数列出有哪些、本会话在哪些里（只有机主能用）\n"
    "- `/language [zh|en]`：查看或切换本会话 Bot 自己说话用的语言（默认按部署的 `WAND_DEFAULT_LANGUAGE`，没设是英文；模型的回答不受影响；任何话题可用）\n"
    "- `/help`：显示本说明\n"
    "绑定后直接发送文字即为任务；任务运行中再发文字会追加到当前任务（正在保温、压缩或审查，或前面已有排队时改为排队）。"
    "消息里附带的图片/文件会下载到本机并连同文字交给模型；单独发的附件等 2 分钟文字，没来就自成一条任务；任务进行中发的直接交给它。"
)
RESOLVED_PREFIX = "✔ "
UNBOUND_TEXT = N_(
    "当前话题未绑定会话。用 `/new <claude|codex|antigravity> [目录]` 新建，或 `/sessions <claude|codex|antigravity>` 后 "
    "`/attach <claude|codex|antigravity> <session-id>` 绑定已有会话；`/help` 查看全部命令。"
)
EMPTY_TOPIC_TEXT = N_("请在一个具名话题中使用 Bot；空话题不会绑定会话（只有 `/help`、`/sessions`、`/usage`、`/account`、`/find`、`/language`、`/upgrade` 可在这里用）。")
TOPIC_FREE_COMMANDS = frozenset({"/help", "/sessions", "/usage", "/account", "/find", "/language", "/upgrade"})
BOT_COMMANDS = frozenset({
    "help", "language", "new", "sessions", "attach", "status", "model", "effort", "autocompact", "btw",
    "permission", "keepalive", "stop", "queue", "fork", "rewind", "restore", "diff", "send", "usage",
    "account", "find", "files", "restart", "upgrade", "context", "recap", "compact", "review", "rename",
    "close", "discard", "tell", "board",
})
BOT_COMMAND, CLI_COMMAND, PLAIN_TEXT = "bot", "cli", "text"
CODEX_COMMAND_TEXT = N_(
    "Codex 的 `/{name}` 在这里用不了：Codex 的协议没有把输入的命令传过去的通道。这里能用的 Codex 命令：{commands}。"
)


ACCOUNT_WINDOW_SHORT = {"five_hour": N_("5 小时"), "seven_day": N_("7 天"), "seven_day_overage_included": N_("7 天专属")}
TRIGGER_NAMES = {"manual": N_("手动"), "auto": N_("自动"), "unknown": N_("来源不明")}
_COMPACT_WHY = N_(
    "压缩要把整段上下文读一遍，**缓存已冷**时是最贵的一轮，所以换个便宜模型能省不少——"
    "**代价是那份摘要就是这个会话以后的全部记忆**。事情已经做完、不需要它记太多，用便宜的；"
    "事情做到一半还要接着干，用强的。\n"
    "缓存还热着时换模型反而更贵（缓存按模型分，换了就得整段冷读），所以刚聊过就换会先收到提醒，"
    "确定要换加一个 `force`。"
)
COMPACT_USAGE_FOR = {
    "claude": (
        N_("用法：`/compact`（用本会话当前的模型）或 `/compact <模型>`（只这一次换模型压缩，"
           "不影响会话的模型设置）。模型名同 `/model` 的列表，也可以只写 `haiku` / `sonnet` / `opus` / `fable`，"
           "取该系列最新一代。\n"),
        _COMPACT_WHY,
    ),
    "codex": (
        N_("用法：`/compact`（用本会话当前的模型）或 `/compact <模型>`（只这一次换模型压缩）。"
           "模型名同 `/model` 的列表，也可以只写 `luna` / `sol` / `astra` 这样的系列名，取该系列最新一代。\n"),
        _COMPACT_WHY,
        N_("\nCodex 和 Claude 有一点不同：**用某个模型跑过一轮，线程就会记住它**。"
           "所以 Bot 压缩前先读出线程原来的模型，压完立刻用 `thread/settings/update` 写回去（跨进程持久）；"
           "只有写回失败时才退一步，把原模型记成本会话的固定模型，由下一条任务写回。"),
    ),
    "antigravity": (
        N_("用法：`/compact`（用本会话当前的模型）或 `/compact <模型>`（只这一次换模型压缩，"
           "不影响会话的模型设置）。模型名同 `/model` 的列表，写不带档位的基本名，如 `/compact gemini-4-hydrogen`；"
           "档位沿用本会话的 `/effort` 设置。\n"),
        _COMPACT_WHY,
    ),
}
NEW_SESSION_TIP = {
    "claude": N_(
        "*省钱的两条，用到时再想起来就行：*\n"
        "*· `/keepalive on` —— 上下文养大之后，中途离开一两小时还想接着聊时开；**默认是关的**。*\n"
        "*· `/compact sonnet` —— 换个便宜模型压缩这一次，压完自动还原。*"
    ),
    "codex": N_(
        "*省钱的一条，用到时再想起来就行：*\n"
        "*· `/keepalive on` —— 中途离开半小时还想接着聊时开；**默认是关的**，Codex 每 25 分钟一次。*"
    ),
    "antigravity": N_(
        "*省钱的一条，用到时再想起来就行：*\n"
        "*· `/compact gemini-4-hydrogen` —— 换个便宜模型压缩这一次，压完自动还原。"
        "Antigravity 的缓存只保留几分钟，这个后端不提供保温。*"
    ),
}
COMPACT_INSTRUCTIONS_USAGE = {
    "claude": N_(
        "\n还可以 `/compact <说明>`：说明原样交给 Claude Code 自己的 `/compact`，告诉它摘要里要留什么"
        "（如 `/compact 只留结论和没做完的事`），用本会话当前的模型压。第一个词是模型名时仍按模型处理；"
        "只有一个词、又像模型名的，目录里查不到就不压，不会当成说明。"
    ),
    "codex": N_("\nCodex 的压缩不接受说明：`/compact` 后面只能是模型名。"),
    "antigravity": N_("\nAntigravity 的压缩不接受说明：`/compact` 后面只能是模型名。"),
}
COMPACT_NO_INSTRUCTIONS_TEXT = N_(
    "{agent} 的压缩不接受说明，这次没有压缩。`/compact` 后面只能是模型名；不带参数就用本会话当前的模型压。"
)
COMPACT_FORCE_WORDS = frozenset({"force", "确定", "确认"})
COMPACT_WARM_TEXT = N_(
    "⚠️ 这个会话 {minutes} 分钟前还有活动，**缓存可能还热着**，现在换模型压缩多半更贵。\n"
    "缓存是按模型分的：换模型等于把热缓存丢掉，整段上下文要按新模型冷读一遍；"
    "而用当前模型压，读的是已经热着的那份。**换便宜模型只有在缓存已经冷掉时才省钱。**\n"
    "这个后端的缓存保证留 {ttl} 分钟，空闲超过它再换才划算——热不热我只能从时间推，不去探测（探测本身就会把冷的弄热）。\n"
    "· 就用当前模型压：`/compact`\n"
    "· 确定要换：`/compact <模型> force`"
)

ATTACHMENTS_ONLY_TEXT = N_("（这条消息只有附件，没有文字。）")
ATTACHMENT_GRACE_SECONDS = 120
MAX_QUEUED = 100


def _queue_label(turn: dict[str, Any]) -> str:
    kind = _turn_kind(turn)
    if kind == "compact":
        model = turn.get("model_override")
        return tr("压缩上下文（用 `{model}`）", model=model) if model else tr("压缩上下文")
    if kind == "tick":
        return tr("保温")
    text = " ".join(str(turn.get("prompt") or "").split())
    return tr("「{text}」", text=text[:40] + "…" if len(text) > 40 else text)


_LINK_TEXT = str.maketrans({ord("["): 0xFF3B, ord("]"): 0xFF3D, ord("`"): 0xFF40})


MAX_PLACES = 5


def open_places(
    rows: list[dict[str, Any]], *, stream_id: int, topic: str, stream_name: str = "", now: float | None = None
) -> str:
    now = time.time() if now is None else now
    here = [row for row in rows if int(row["stream_id"]) == int(stream_id)]
    elsewhere = len(rows) - len(here)
    places = []
    for row in here[:MAX_PLACES]:
        details = [backend_label(str(row.get("backend") or ""))]
        running, queued = int(row.get("running") or 0), int(row.get("queued") or 0)
        if running:
            kind = str(row.get("running_kind") or "task")
            label = tr("保温") if kind == "tick" else tr("压缩") if kind == "compact" else tr("运行")
            started = epoch_of(row.get("started_at"))
            details.append(label if started is None else tr(
                '{label}约 {minutes} 分钟', label=label, minutes=max(1, round(max(0.0, now - started) / 60))))
        if queued:
            details.append(tr('另排队 {count} 项', count=queued) if running else tr('排队 {count} 项', count=queued))
        said = tr("，").join(details)
        name = str(row.get("current_topic") or "")
        if name.casefold() == topic.casefold():
            places.append(tr('本话题（{details}）', details=said))
        else:
            shown = name.replace("@*", "@\u200b*")
            if stream_name:
                link = search.topic_link(stream_id=int(stream_id), stream_name=stream_name, topic=name)
                places.append(tr('[「{topic}」]({link})（{details}）', link=link, details=said,
                                 topic=shown.translate(_LINK_TEXT).replace("$$", "$\u200b$")))
            else:
                places.append(tr('「{topic}」（{details}）', topic=shown, details=said))
    if len(here) > MAX_PLACES:
        places.append(tr('还有 {count} 个话题', count=len(here) - MAX_PLACES))
    if elsewhere:
        places.append(tr('另有 {count} 个在别的频道', count=elsewhere) if places
                      else tr('{count} 个在别的频道', count=elsewhere))
    return tr("；").join(places)


def _turn_kind(turn: dict[str, Any] | None) -> str | None:
    if turn is None:
        return None
    return str(turn.get("kind") or "task")


LANGUAGE_ALIASES = {"zh": "zh", "cn": "zh", "chinese": "zh", "中文": "zh", "en": "en", "english": "en", "英文": "en"}
LANGUAGE_NAMES = {"zh": N_("中文"), "en": N_("英文")}
ALREADY_BOUND_TEXT = N_("当前话题已绑定会话，用 `/status` 查看；要开新会话请新开话题。")
UNKNOWN_COMMAND_TEXT = N_("未知命令，`/help` 查看可用命令。")
TELL_USAGE = N_(
    "用法：`/tell` 查看在等你同意的转交消息；`/tell ok <编号>` 发送那一条，`/tell no <编号>` 不发。一次只决定一条。"
)
REVIEW_USAGE = N_(
    "用法：`/review`（审查还没提交的改动）、`/review base <分支>`（和这个分支比）、`/review commit <提交>`（审查这个提交），"
    "或 `/review <说明>`（照你的说明审查）。"
)
REVIEW_NONE_TEXT = N_(
    "{agent} 没有 Bot 能启动的自带审查；可以直接用文字让它审查，例如「审查一下还没提交的改动」。"
)
PERMISSION_ALIASES = {"auto": "auto", "自动": "auto", "manual": "manual", "手动": "manual", "ask": "manual", "询问": "manual"}
PERMISSION_MEANING = {
    "auto": N_("分类器代答，不询问"),
    "manual": N_("跑命令、改文件之前先在本话题问你，回复 `允许` 或 `拒绝`；读文件、搜索不问"),
}
AGY_AUTO_MEANING = N_("一律放行，不询问（只受 agy 自己 settings.json 的 deny 规则约束）")
PERMISSION_MEANING_FOR = {
    "claude": PERMISSION_MEANING,
    "antigravity": {"auto": AGY_AUTO_MEANING, "manual": PERMISSION_MEANING["manual"]},
}
SIDE_QUESTION_MARK = (SIDE_PROMPT[:10], SIDE_PROMPT_EN[:10])


def not_for_attaching(backend: str, snapshot: Any) -> bool:
    first = snapshot.turns[0].user_text if snapshot.turns else ""
    return first.startswith(FIRST_FRAME_MARK) or (backend == "antigravity" and first.startswith(SIDE_QUESTION_MARK))


PERMISSION_USAGE = N_(
    "用法：`/permission manual`（也认「手动」）让模型动手前先问你；`/permission auto`（「自动」）恢复不询问。"
    "只管本会话，从下一轮起生效，正在跑的任务不受影响。Claude 和 Antigravity 会话可用；Codex 会话不分模式。"
)
AGY_DEFAULT_PERMISSION_MODE = "auto"
OBSERVED_MODE_LINES = 12
BTW_USAGE = N_(
    "用法：`/btw <问题>`。拿当前对话的一份副本回答一个问题，任务在跑也不打断它；"
    "问答不进会话记录，模型之后不会记得。"
)
AUTOCOMPACT_MIN, AUTOCOMPACT_MAX = 100_000, 1_000_000
AUTOCOMPACT_RESET = frozenset({"auto", "default", "off", "默认", "关"})
AUTOCOMPACT_USAGE = N_(
    "用法：`/autocompact 40万`（也认 `400k`、`400000`），范围 10 万～100 万；`/autocompact auto` 恢复后端默认"
    "（Claude 1M 模型约 96.7 万，Codex 按模型定）。门槛越低，每轮读的缓存越少、保温也越便宜；"
    "代价是压缩会丢细节，压缩本身也要整段读一遍。保温和 `/compact` 不受它影响。"
)


def parse_tokens(text: str) -> int | None:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(\u4e07|w|k|m)?\s*(?:tokens?)?\s*", text.strip().lower())
    if match is None:
        return None
    number, unit = float(match.group(1)), match.group(2)
    scale = {"万": 10_000, "w": 10_000, "k": 1_000, "m": 1_000_000}.get(unit or "", 1_000 if 100 <= number <= 1000 else 1)
    return round(number * scale)


def _compact_line(view: ContextView, session: dict[str, Any]) -> str:
    if view.limit is None:
        return tr("分母是模型窗口，自动压缩线未知（由 Antigravity 自己定）")
    if view.backend == "antigravity":
        return tr("自动压缩线：后端默认（模型窗口 {window:,}）", window=view.model_window)
    if view.origin == AUTOCOMPACT:
        return tr("自动压缩线：`/autocompact` 设的 {size}（模型窗口 {window:,}）", size=token_size(view.limit),
                  window=view.model_window)
    setting = session.get("autocompact")
    if isinstance(setting, int) and setting > 0:
        return tr("自动压缩线：后端默认，`/autocompact` 设的 {size} 超过了它（模型窗口 {window:,}）",
                  size=token_size(setting), window=view.model_window)
    return tr("自动压缩线：后端默认（模型窗口 {window:,}）", window=view.model_window)


def _status_compact_line(session: dict[str, Any]) -> str:
    backend = str(session.get("backend") or "")
    if backend == "antigravity":
        limit, _ = usable_limit(backend, session.get("context_window"), None, session.get("context_limit"))
        if limit is not None:
            return tr("自动压缩：后端默认，在 {limit:,} tokens", limit=limit)
        return tr("自动压缩：由 Antigravity 自己定，位置未知")
    setting = session.get("autocompact")
    setting = setting if isinstance(setting, int) and not isinstance(setting, bool) and setting > 0 else None
    limit, origin = usable_limit(backend, session.get("context_window"), setting)
    if limit is not None and origin == DEFAULT:
        if setting is not None:
            return tr("自动压缩：在 {limit:,} tokens（后端默认；`/autocompact` 设的 {size} 超过了它）",
                      limit=limit, size=token_size(setting))
        return tr("自动压缩：后端默认，在 {limit:,} tokens（`/autocompact` 可改）", limit=limit)
    if setting is not None:
        return tr("自动压缩：约 {size} tokens（`/autocompact` 设的）", size=token_size(setting))
    return tr("自动压缩：后端默认（`/autocompact` 可改）")


def token_size(tokens: int) -> str:
    return tr("{n} 万", n=f"{tokens / 10_000:g}") if i18n.current() == "zh" else f"{tokens // 1000:,}k"


@dataclass(frozen=True, slots=True)
class Reply:
    stream_id: int
    topic: str
    content: str


@dataclass(frozen=True, slots=True)
class TurnQueued:
    session: dict[str, Any]
    turn: dict[str, Any]


@dataclass(frozen=True, slots=True)
class TurnInput:

    session: dict[str, Any]
    turn: dict[str, Any]
    input: dict[str, Any]


@dataclass(frozen=True, slots=True)
class StopRequested:
    session: dict[str, Any]
    turn: dict[str, Any] | None
    cancelled: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class SessionRebound:
    session_id: str
    stream_id: int
    topic: str


@dataclass(frozen=True, slots=True)
class SendFile:

    session: dict[str, Any]
    path: str
    caption: str


@dataclass(frozen=True, slots=True)
class UsageRequested:

    stream_id: int
    topic: str
    reset: bool = False
    message_id: int = 0


@dataclass(frozen=True, slots=True)
class CatalogRequested:

    session: dict[str, Any]
    kind: str
    value: str | None = None


@dataclass(frozen=True, slots=True)
class FindRequested:

    stream_id: int
    topic: str
    query: str


@dataclass(frozen=True, slots=True)
class FilesRequested:

    stream_id: int
    topic: str
    query: str


@dataclass(frozen=True, slots=True)
class RestartRequested:

    stream_id: int
    topic: str
    cancel: bool = False
    stream_name: str = ""


@dataclass(frozen=True, slots=True)
class RenameRequested:

    session: dict[str, Any]
    name: str


@dataclass(frozen=True, slots=True)
class ForkRequested:

    session: dict[str, Any]
    topic: str | None = None
    back: int = 0
    dry_run: bool = False


@dataclass(frozen=True, slots=True)
class RewindRequested:

    session: dict[str, Any]
    back: int
    dry_run: bool = False


@dataclass(frozen=True, slots=True)
class DiffRequested:

    session: dict[str, Any]
    back: int = 0


@dataclass(frozen=True, slots=True)
class RestoreRequested:

    session: dict[str, Any]
    back: int
    dry_run: bool = False


@dataclass(frozen=True, slots=True)
class UpgradeRequested:

    stream_id: int
    topic: str
    backend: str
    version: str | None = None
    stream_name: str = ""


@dataclass(frozen=True, slots=True)
class CloseRequested:

    session: dict[str, Any]
    running_turn: dict[str, Any] | None


@dataclass(frozen=True, slots=True)
class Ignored:
    reason: str


@dataclass(frozen=True, slots=True)
class SideQuestion:

    session: dict[str, Any]
    question: str
    message_id: int
    turn: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class TellRequested:

    stream_id: int
    topic: str
    sender_id: int
    message_id: int
    verb: str | None = None
    number: int | None = None
    card: int | None = None


@dataclass(frozen=True, slots=True)
class BoardRequested:

    session: dict[str, Any]
    sender_id: int
    verb: str | None = None
    name: str = ""


Action = (
    Reply | TurnQueued | TurnInput | StopRequested | SessionRebound | SendFile
    | UsageRequested | RestartRequested | UpgradeRequested | CloseRequested | RenameRequested | ForkRequested | RewindRequested | RestoreRequested
    | CatalogRequested | FindRequested | FilesRequested | SideQuestion | Ignored | TellRequested | BoardRequested
)


class WorkspaceError(ValueError):
    pass


def resolve_workspace(roots: tuple[Path, ...], raw: str | None) -> Path:
    real_roots = [Path(os.path.realpath(root)) for root in roots]
    if raw is not None:
        raw = raw.strip().strip("`\"'")
    if raw is None or not raw.strip():
        candidate = real_roots[0]
    else:
        requested = Path(raw.strip())
        if not requested.is_absolute():
            requested = real_roots[0] / requested
        candidate = Path(os.path.realpath(requested))
    if not any(candidate == root or candidate.is_relative_to(root) for root in real_roots):
        raise WorkspaceError(tr("目录不在允许的工作区内"))
    if not candidate.is_dir():
        raise WorkspaceError(tr("目录不存在"))
    return candidate


def _setting_line(label: str, configured: Any, actual: Any, *, running: bool) -> str:
    source = tr("上一轮（本轮还在跑）") if running else tr("最近完成的一轮")
    setting = tr('{configured}（固定）', configured=configured) if configured else tr("默认")
    if not actual:
        return tr('{label}：{setting}；{source}尚无实际记录', label=label, setting=setting, source=source)
    if configured and str(configured).split("[", 1)[0].strip().lower() == str(actual).split("[", 1)[0].strip().lower():
        return tr('{label}：{setting}，{source}实际相同', label=label, setting=setting, source=source)
    return tr('{label}：{p2}{setting}；{source}实际 {actual}', label=label, p2=tr('下一轮 ') if configured else '', setting=setting, source=source, actual=actual)

class Ingress:

    def __init__(
        self,
        *,
        settings: Settings,
        state: StateStore,
        policy: AccessPolicy,
        private_stream_ids: frozenset[int],
        bot_user_ids: frozenset[int],
        resolve_model: Callable[[str, str], tuple[str, int | None] | None] | None = None,
        server_url: str | None = None,
        available_backends: frozenset[str] | None = None,
    ) -> None:
        self.settings = settings
        self.available_backends = tuple(
            b for b in BACKENDS if available_backends is None or b in available_backends
        )
        self.server_url = server_url
        self.state = state
        self.policy = policy
        self.private_stream_ids = private_stream_ids
        self.bot_user_ids = bot_user_ids
        self.resolve_model = resolve_model
        self.worker_wait: Callable[[dict[str, Any]], str | None] | None = None
        self.person_wrote: Callable[[dict[str, Any]], None] | None = None

    def handle(self, event: DecodedEvent) -> tuple[Action, ...]:
        if isinstance(event, StreamMessageEvent):
            return self._handle_message(event)
        return self._handle_update(event)


    def _guarded(self, event_key: str, event_type: str, message_id: int | None, work):
        if not self.state.reserve_inbound_event(
            event_id=event_key, event_type=event_type, message_id=message_id
        ):
            return (Ignored("duplicate event"),)
        try:
            actions = work()
        except Exception as exc:
            self.state.finish_inbound_event(
                event_key, error=f"{type(exc).__name__}: {exc}"[:500]
            )
            raise
        self.state.finish_inbound_event(event_key)
        return actions


    def _handle_message(self, event: StreamMessageEvent) -> tuple[Action, ...]:
        if event.sender_id in self.bot_user_ids:
            return (Ignored("bot sender"),)
        return self._guarded(
            event.event_key, "message", event.message_id, lambda: self._route(event)
        )

    def _route(self, event: StreamMessageEvent) -> tuple[Action, ...]:
        self.state.record_seen_message(event.message_id)
        decision = self.policy.evaluate(
            event.policy_scope(
                private_stream_ids=self.private_stream_ids,
                bot_user_ids=self.bot_user_ids,
            )
        )
        if not decision.allowed:
            return (Ignored(decision.reason),)
        session = self.state.resolve_session(
            stream_id=event.stream_id, topic=event.topic, message_id=event.message_id
        ) if event.topic else None
        language = (self.state.session_language(session) if session is not None
                    else self.state.topic_language(event.stream_id, event.topic))
        with i18n.use(language):
            actions = self._route_bound(event, session)
        if session is not None and self.person_wrote is not None and not any(isinstance(a, Ignored) for a in actions):
            try:
                self.person_wrote(session)
            except Exception:
                log.exception("the running turn of session %s could not be told of a person's message", session["id"])
        return actions

    def _in_language_of(self, session: dict[str, Any], render: Callable[[], str]) -> str:
        with i18n.use(self.state.session_language(session)):
            return render()

    def _route_bound(self, event: StreamMessageEvent, session: dict[str, Any] | None) -> tuple[Action, ...]:
        if not event.topic:
            text = event.content.strip()
            if text.startswith("/"):
                what, line = self._slash(text)
                if what == BOT_COMMAND and line.split(None, 1)[0].lower() in TOPIC_FREE_COMMANDS:
                    return self._command(event, None, line)
            return (self._reply(event, tr(EMPTY_TOPIC_TEXT)),)

        text = event.content.strip()
        if text.startswith("/"):
            what, line = self._slash(text)
            if what == BOT_COMMAND:
                return self._command(event, session, line)
            if what == CLI_COMMAND:
                return self._native(event, session, line)
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        links, text = extract_uploads(text, self.server_url)
        if not text:
            if not links:
                return (Ignored("empty content"),)
            self._record_uploads(session, event, links)
            self._bind(session, event)
            names = tr("、").join(link.name for link in links[:5]) + ("…" if len(links) > 5 else "")
            agent = backend_label(session["backend"])
            running = self.state.get_running_turn(session["id"])
            if _turn_kind(running) == "task" and not self.state.queued_turns(session["id"]):
                row, created = self.state.reserve_turn_input(
                    turn_id=running["id"], source_message_id=event.message_id, text=tr(ATTACHMENTS_ONLY_TEXT)
                )
                if not created:
                    return (Ignored("input already recorded"),)
                return (TurnInput(session=session, turn=running, input=row),)
            if self.state.queued_turns(session["id"]):
                return (self._reply(event, tr('已收到附件 {names}，会随下一条开始的任务一起交给 {agent}。', names=names, agent=agent)),)
            return (self._reply(event, tr(
                '已收到附件 {names}；{minutes} 分钟内没有文字就单独作为一条任务交给 {agent}，要说明的话现在发文字即可。',
                names=names, minutes=ATTACHMENT_GRACE_SECONDS // 60, agent=agent,
            )),)

        running = self.state.get_running_turn(session["id"])
        waiting = self.state.queued_turns(session["id"])
        kind = _turn_kind(running)
        if kind == "task" and not [turn for turn in waiting if _turn_kind(turn) != "tick"]:
            row, created = self.state.reserve_turn_input(
                turn_id=running["id"], source_message_id=event.message_id, text=text
            )
            if not created:
                return (Ignored("input already recorded"),)
            self._record_uploads(session, event, links)
            self._bind(session, event)
            return (TurnInput(session=session, turn=running, input=row),)

        if len(waiting) == 1 and _turn_kind(waiting[0]) == "task":
            merged = self.state.merge_into_queued_turn(
                turn_id=str(waiting[0]["id"]), source_message_id=event.message_id, text=text,
                attachments=self._uploads(session, event, links),
            )
            if merged is not None:
                if not merged[1]:
                    return (Ignored("input already merged"),)
                self._bind(session, event)
                return (self._reply(event, tr(
                    "上一条还在排队、没开始，这条已并进去，开始时一起处理；`/queue cancel 1` 会连同它一起取消。"
                )),)
        if len(waiting) >= MAX_QUEUED:
            return (self._reply(event, tr(
                "这个会话已经有 {count} 项在排队，这条没有收下；`/queue` 查看，`/queue cancel <序号>` 取消。", count=len(waiting)
            )),)
        turn, created = self.state.enqueue_turn(
            session_id=session["id"], source_message_id=event.message_id, prompt=text,
            attachments=self._uploads(session, event, links),
        )
        if not created:
            return (Ignored("turn already queued for message"),)
        self._bind(session, event)
        queued = TurnQueued(session=session, turn=turn)
        if kind == "compact":
            return (self._reply(event, tr("正在压缩上下文，这条排在压缩完成后执行。")), queued)
        if kind == "review":
            return (self._reply(event, tr("正在审查，这条不追加到审查里，排在审查完成后执行。")), queued)
        if kind == "tick":
            return (self._reply(event, tr("🌡️ 保温请求正在跑，这条排在它后面，几秒后开始。")), queued)
        if kind == "task" and waiting:
            return (self._reply(event, tr(
                "前面还有 {count} 项在排队，这条排在它们后面，不追加到当前任务；`/queue` 查看。", count=len(waiting)
            )), queued)
        try:
            waits = self.worker_wait(session) if self.worker_wait is not None else None
        except Exception:
            log.exception("the workers' sentence for a queued turn of session %s could not be made", session["id"])
            waits = None
        if waits:
            return (self._reply(event, waits), queued)
        busy = sum(1 for row in self.state.running_turns() if row.get("kind") != "tick")
        if busy >= self.settings.max_concurrent_turns:
            return (self._reply(event, tr(
                "现在已有 {busy} 个任务在跑（最多同时 {cap} 个），这条排着，有空位自动开始。",
                busy=busy, cap=self.settings.max_concurrent_turns,
            )), queued)
        return (queued,)

    def _slash(self, text: str) -> tuple[str, str]:
        if not self.settings.native_slash:
            return BOT_COMMAND, text
        line = unwrapped(text)
        if line is not None:
            return BOT_COMMAND, line
        name = command_name(text)
        if name is None:
            return PLAIN_TEXT, text
        if name.lower() in BOT_COMMANDS:
            return BOT_COMMAND, text
        return CLI_COMMAND, text

    def _native(self, event: StreamMessageEvent, session: dict[str, Any] | None, text: str) -> tuple[Action, ...]:
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        backend = str(session.get("backend") or "claude")
        if backend == "codex":
            return (self._reply(event, tr(
                CODEX_COMMAND_TEXT, name=command_name(text),
                commands=tr("、").join(f"`/{name}`" for name in CARRIED_OUT["codex"]),
            )),)
        waiting = self.state.queued_turns(session["id"])
        if len(waiting) >= MAX_QUEUED:
            return (self._reply(event, tr(
                "这个会话已经有 {count} 项在排队，这条没有收下；`/queue` 查看，`/queue cancel <序号>` 取消。", count=len(waiting)
            )),)
        behind = self.state.get_running_turn(session["id"]) is not None or bool(waiting)
        turn, created = self.state.enqueue_turn(
            session_id=session["id"], source_message_id=event.message_id, prompt=text, kind="command",
        )
        if not created:
            return (Ignored("command already queued for message"),)
        self._bind(session, event)
        queued = TurnQueued(session=session, turn=turn)
        if behind:
            return (self._reply(event, tr(
                "有任务在跑或在排队，`/{name}` 排在它们后面：命令不能中途交给正在跑的任务，轮到时自动执行；`/queue` 查看。",
                name=command_name(text),
            )), queued)
        return (queued,)

    def _uploads(self, session: dict[str, Any], event: StreamMessageEvent, links: list) -> list[dict[str, Any]]:
        paths = plan_local_paths(
            self.settings.attachments_dir, session["id"], event.message_id, links
        )
        return [
            dict(session_id=session["id"], message_id=event.message_id, original_name=link.name[:200],
                 local_path=str(path), remote_path=link.remote_path)
            for link, path in zip(links, paths)
        ]

    def _record_uploads(self, session: dict[str, Any], event: StreamMessageEvent, links: list) -> None:
        for row in self._uploads(session, event, links):
            self.state.add_attachment(**row)

    def _bind(self, session: dict[str, Any], event: StreamMessageEvent) -> None:
        self.state.bind_message(
            session_id=session["id"],
            message_id=event.message_id,
            stream_id=event.stream_id,
            topic=event.topic,
        )

    def _command(
        self,
        event: StreamMessageEvent,
        session: dict[str, Any] | None,
        text: str,
    ) -> tuple[Action, ...]:
        parts = text.split(None, 2)
        name = parts[0].lower()
        if name == "/help":
            return (self._reply(event, tr(HELP_TEXT) + self._available_note()),)
        if name == "/language":
            return self._language(event, session, parts)
        if name == "/new":
            return self._new(event, session, parts)
        if name == "/sessions":
            return self._sessions(event, parts)
        if name == "/attach":
            return self._attach(event, session, parts)
        if name == "/status":
            return self._status(event, session)
        if name == "/model":
            return self._model(event, session, parts)
        if name == "/effort":
            return self._effort(event, session, parts)
        if name == "/autocompact":
            return self._autocompact(event, session, parts)
        if name == "/btw":
            return self._btw(event, session, text)
        if name == "/permission":
            return self._permission(event, session, parts)
        if name == "/keepalive":
            return self._keepalive(event, session, parts)
        if name == "/stop":
            return self._stop(event, session)
        if name == "/queue":
            return self._queue(event, session, parts)
        if name == "/fork":
            return self._fork(event, session, text)
        if name == "/rewind":
            return self._rewind(event, session, text)
        if name == "/restore":
            return self._restore(event, session, text)
        if name == "/diff":
            return self._diff(event, session, text)
        if name == "/send":
            return self._send(event, session, text)
        if name == "/usage":
            argument = parts[1].lower() if len(parts) > 1 else ""
            if argument and argument != "reset":
                return (self._reply(event, tr("`/usage` 只接受一个参数 `reset`（兑换 Codex 限额重置券）。")),)
            return (UsageRequested(
                stream_id=event.stream_id, topic=event.topic,
                reset=argument == "reset", message_id=event.message_id,
            ),)
        if name == "/account":
            return self._account(event, parts)
        if name == "/find":
            query = text[len(name):].strip()
            if not query:
                return (self._reply(event, tr(search.USAGE_TEXT)),)
            return (FindRequested(
                stream_id=event.stream_id, topic=event.topic, query=query,
            ),)
        if name == "/files":
            return (FilesRequested(stream_id=event.stream_id, topic=event.topic, query=text[len(name):].strip()),)
        if name == "/restart":
            argument = parts[1].lower() if len(parts) > 1 else ""
            if argument and argument not in {"cancel", "取消"}:
                return (self._reply(event, tr("`/restart` 只接受一个参数 `cancel`（取消已安排的重启）。")),)
            return (RestartRequested(
                stream_id=event.stream_id, topic=event.topic, cancel=bool(argument),
                stream_name=event.stream_name,
            ),)
        if name == "/upgrade":
            backend = (normalize_backend(parts[1]) or parts[1].lower()) if len(parts) > 1 else "self"
            if backend not in {*BACKENDS, "self"} or len(parts) > 3 or (backend == "self" and len(parts) > 1):
                return (self._reply(event, tr("用法：`/upgrade`（从 git 远端更新 Bot 自己，空闲时自动重启）、`/upgrade claude [版本]`、`/upgrade codex`、`/upgrade antigravity`（也认 `agy`）。")),)
            return (UpgradeRequested(
                stream_id=event.stream_id, topic=event.topic, backend=backend,
                version=parts[2].strip() if len(parts) > 2 else None, stream_name=event.stream_name,
            ),)
        if name == "/context":
            return self._context(event, session)
        if name == "/recap":
            return self._recap(event, session, parts)
        if name == "/compact":
            return self._compact(event, session, text)
        if name == "/review":
            return self._review(event, session, text)
        if name == "/rename":
            return self._rename(event, session, text)
        if name == "/close":
            return self._close(event, session)
        if name == "/discard":
            return self._discard(event, session)
        if name == "/tell":
            return self._tell(event, text)
        if name == "/board":
            return self._board(event, session, text)
        return (self._reply(event, tr(UNKNOWN_COMMAND_TEXT)),)

    def _context(
        self, event: StreamMessageEvent, session: dict[str, Any] | None
    ) -> tuple[Action, ...]:
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        view = session_view(session)
        if view is None:
            return (self._reply(event, tr("尚无上下文数据；完成一次任务后再看。")),)
        observed = tr('观测时间：{p1}', p1=_local_time(session.get('context_at')) or tr('未知'))
        if view.denominator is None:
            return (self._reply(event, "\n".join([
                tr('上下文：已用 {used:,} tokens（后端没有报告窗口大小，算不出百分比）', used=view.used),
                observed,
            ])),)
        share = view.percent or 0.0
        advice = (tr("下一轮开始时会先自动压缩") if share >= 100 and view.limit is not None
                  else tr("建议现在 `/compact`") if share >= 85
                  else tr("可以考虑 `/compact`") if share >= 70 else tr("暂不需要压缩"))
        return (self._reply(event, "\n".join([
            tr('上下文：{used:,} / {window:,} tokens（已用 {percent:.1f}%，剩余 {p4:,}）', used=view.used,
               window=view.denominator, percent=share, p4=view.left),
            _compact_line(view, session),
            observed,
            tr('建议：{advice}', advice=advice),
        ])),)

    def _snapshot_for(self, session: dict[str, Any]):
        path = self._native_path(session)
        if path is None:
            return None
        return snapshot_of(path, str(session["backend"]))

    def _native_path(self, session: dict[str, Any]) -> Path | None:
        cli_id = session.get("cli_session_id")
        if not cli_id:
            return None
        if session["backend"] == "codex":
            return find_codex_rollout(self.settings.codex_home, str(cli_id))
        if session["backend"] == "antigravity":
            return find_agy_transcript(self.settings.antigravity_home, str(cli_id))
        return find_transcript(self._projects_dir(), str(cli_id))

    def _recap(
        self, event: StreamMessageEvent, session: dict[str, Any] | None, parts: list[str]
    ) -> tuple[Action, ...]:
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        try:
            count = max(1, min(int(parts[1]), 5)) if len(parts) > 1 else 1
        except ValueError:
            return (self._reply(event, tr("用法：`/recap [1-5]`")),)
        snapshot = self._snapshot_for(session)
        if snapshot is None:
            return (self._reply(event, tr("该会话还没有原生对话记录。")),)
        terminal = [
            t for t in snapshot.turns
            if t.status != "running" and not keepalive.is_tick(t.user_text)
        ]
        if not terminal:
            return (self._reply(event, tr("该会话还没有完成的轮次。")),)
        agent = backend_label(session["backend"])
        chosen = terminal[-count:]
        blocks = [tr('最近 {p1} 轮回顾（共 {p2} 轮完成', p1=len(chosen), p2=len(terminal))
                  + (tr("，另有 1 轮进行中") if snapshot.running else "") + tr("）：")]
        for turn in chosen:
            blocks.append(recap_block(turn, agent))
        return (self._reply(event, "\n\n".join(blocks)),)

    def _compact(
        self, event: StreamMessageEvent, session: dict[str, Any] | None, text: str
    ) -> tuple[Action, ...]:
        parts = text.split(None, 2)
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        if not session.get("cli_session_id"):
            return (self._reply(event, tr("会话还没有任何对话，无需压缩。")),)
        busy = self.state.get_running_turn(session["id"]) is not None
        waiting = self.state.queued_turns(session["id"])
        if len(waiting) >= MAX_QUEUED:
            return (self._reply(event, tr(
                "这个会话已经有 {count} 项在排队，这条没有收下；`/queue` 查看，`/queue cancel <序号>` 取消。", count=len(waiting)
            )),)
        model: str | None = None
        prompt = COMPACT_PROMPT
        if len(parts) > 1:
            name = parts[1].strip()
            backend = str(session["backend"])
            usage = "".join(tr(part) for part in COMPACT_USAGE_FOR[backend])
            if self.settings.native_slash:
                usage += tr(COMPACT_INSTRUCTIONS_USAGE[backend])
            window: int | None = None
            if self.resolve_model is None:
                model = name if MODEL_PATTERN.match(name) else None
            elif MODEL_PATTERN.match(name) or not self.settings.native_slash:
                try:
                    found = self.resolve_model(backend, name)
                except Exception as exc:
                    return (self._reply(event, tr('查不到 {backend} 的模型目录（{name}: {exc}）。', backend=session["backend"], name=type(exc).__name__, exc=exc)[:500]),)
                model, window = found if found else (None, None)
            if model is None:
                instructions = self._compact_instructions(text)
                if instructions is None:
                    return (self._reply(event, tr("目录里没有 `{value}`。", value=name) + "\n" + usage),)
                if backend != "claude":
                    return (self._reply(event, tr(COMPACT_NO_INSTRUCTIONS_TEXT, agent=backend_label(backend))),)
                prompt = compact_prompt(instructions)
            else:
                used = session.get("context_used")
                if window and isinstance(used, int) and used >= window:
                    return (self._reply(event, tr(
                        "`{model}` 的上下文窗口是 {window} token，本会话现在已有 {used} token，装不下，没有排上；换个窗口更大的模型。",
                        model=model, window=f"{window:,}", used=f"{used:,}",
                    )),)
                forced = len(parts) > 2 and parts[2].strip().lower() in COMPACT_FORCE_WORDS
                warm = self._maybe_warm(session)
                if warm is not None and not forced:
                    ttl = int(keepalive.window(str(session.get("backend") or "claude"))[0] // 60)
                    return (self._reply(event, tr(COMPACT_WARM_TEXT, minutes=warm, ttl=ttl)),)
        last = waiting[-1] if waiting else None
        if (last is not None and _turn_kind(last) == "compact" and last.get("model_override") == model
                and str(last.get("prompt") or "").strip() == prompt):
            return (self._reply(event, tr("同样的压缩已经在排队（第 {position} 项），不再重复排。", position=len(waiting))),)
        turn, created = self.state.enqueue_turn(
            session_id=session["id"], source_message_id=event.message_id,
            prompt=prompt, model_override=model, kind="compact",
        )
        if not created:
            return (Ignored("compact already queued for message"),)
        self._bind(session, event)
        queued = TurnQueued(session=session, turn=turn)
        if busy or waiting:
            return (self._reply(event, tr(
                "有任务在跑或在排队，压缩排在它们后面（第 {position} 项），轮到时自动执行；`/queue` 查看。",
                position=len(waiting) + 1,
            )), queued)
        return (queued,)

    def _compact_instructions(self, text: str) -> str | None:
        if not self.settings.native_slash:
            return None
        said = text.split(None, 1)[1].strip()
        words = said.split()
        if MODEL_PATTERN.match(words[0]) and (
                len(words) == 1 or len(words) == 2 and words[1].lower() in COMPACT_FORCE_WORDS):
            return None
        return said

    def _review(self, event: StreamMessageEvent, session: dict[str, Any] | None, text: str) -> tuple[Action, ...]:
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        backend = str(session.get("backend") or "claude")
        if backend not in ("codex", "claude"):
            return (self._reply(event, tr(REVIEW_NONE_TEXT, agent=backend_label(backend))),)
        prompt = " ".join(["/review", *text.split(None, 1)[1:]]).strip()
        if backend == "codex" and review_target(prompt) is None:
            return (self._reply(event, tr(REVIEW_USAGE)),)
        waiting = self.state.queued_turns(session["id"])
        if len(waiting) >= MAX_QUEUED:
            return (self._reply(event, tr(
                "这个会话已经有 {count} 项在排队，这条没有收下；`/queue` 查看，`/queue cancel <序号>` 取消。", count=len(waiting)
            )),)
        busy = self.state.get_running_turn(session["id"]) is not None
        turn, created = self.state.enqueue_turn(
            session_id=session["id"], source_message_id=event.message_id, prompt=prompt, kind="review",
        )
        if not created:
            return (Ignored("review already queued for message"),)
        self._bind(session, event)
        queued = TurnQueued(session=session, turn=turn)
        if busy or waiting:
            return (self._reply(event, tr(
                "有任务在跑或在排队，审查排在它们后面（第 {position} 项），轮到时自动开始；`/queue` 查看。",
                position=len(waiting) + 1,
            )), queued)
        return (queued,)

    def _maybe_warm(self, session: dict[str, Any]) -> int | None:
        view = self.state.keepalive_view(session["id"]) or session
        touched = keepalive.anchor(
            epoch_of(view.get("last_turn_started")), epoch_of(view.get("last_turn_at"))
        ) or 0.0
        touched = max(touched, epoch_of(view.get("last_prompt_at")) or 0.0)
        path = self._native_path(session)
        try:
            touched = max(touched, path.stat().st_mtime) if path else touched
        except OSError:
            pass
        if not touched:
            return None
        idle = time.time() - touched
        ttl, _margin = keepalive.window(str(session.get('backend') or 'claude'))
        return int(idle / 60) if idle < ttl else None

    def _rename(
        self, event: StreamMessageEvent, session: dict[str, Any] | None, text: str
    ) -> tuple[Action, ...]:
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        name = " ".join(text[len("/rename"):].split())
        if not name:
            return (self._reply(event, tr("用法：`/rename <新名称>`")),)
        return self._name_session(session, name[:120])

    def _name_session(self, session: dict[str, Any], name: str) -> tuple[Action, ...]:
        said = Reply(int(session["stream_id"]), str(session["current_topic"]), tr('会话已改名为「{name}」。', name=name))
        if session["backend"] == "antigravity":
            self.state.update_session(session["id"], display_name=name)
            return (Reply(int(session["stream_id"]), str(session["current_topic"]),
                          tr('会话已改名为「{name}」；Antigravity 的对话本身不能改名，`agy` 那边仍叫原来的名字。', name=name)),)
        if session["backend"] == "codex":
            self.state.update_session(session["id"], display_name=name)
            if not session.get("cli_session_id"):
                return (said,)
            return (RenameRequested(session=session, name=name),)
        if session["backend"] == "claude" and session.get("cli_session_id"):
            native = str(session["cli_session_id"])
            write_custom_title(find_transcript(self._projects_dir(), native), native, name)
        self.state.update_session(session["id"], display_name=name)
        return (said,)

    def _fork(
        self, event: StreamMessageEvent, session: dict[str, Any] | None, text: str
    ) -> tuple[Action, ...]:
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        if not session.get("cli_session_id"):
            return (self._reply(event, tr("会话还没有原生线程，先发一条任务再分叉。")),)
        if self.state.get_running_turn(session["id"]) is not None:
            return (self._reply(event, tr("有任务正在运行，等它结束后再 `/fork`。")),)
        back, dry_run, topic = branch_args(text[len("/fork"):])
        if topic:
            if len(topic) > DEFAULT_MAX_TOPIC_LENGTH:
                return (self._reply(event, tr('话题名最长 {limit} 个字。', limit=DEFAULT_MAX_TOPIC_LENGTH)),)
            if topic.casefold() == event.topic.casefold() or self.state.resolve_session(
                stream_id=event.stream_id, topic=topic
            ) is not None:
                return (self._reply(event, tr('话题「{topic}」已经绑定了会话，换个名字。', topic=topic)),)
        return (ForkRequested(session=session, topic=topic or None, back=back, dry_run=dry_run),)

    def _rewind(
        self, event: StreamMessageEvent, session: dict[str, Any] | None, text: str
    ) -> tuple[Action, ...]:
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        back, dry_run, rest = branch_args(text[len("/rewind"):])
        if back < 1 or rest:
            return (self._reply(event, tr("用法：`/rewind -N [预览]`，比如 `/rewind -2` 往前退 2 轮（保温不算）；后面加「预览」只看不改。")),)
        if not session.get("cli_session_id"):
            return (self._reply(event, tr("会话还没有原生线程，没有可回退的。")),)
        if self.state.get_running_turn(session["id"]) is not None:
            return (self._reply(event, tr("有任务正在运行，等它结束后再 `/rewind`。")),)
        return (RewindRequested(session=session, back=back, dry_run=dry_run),)

    def _restore(
        self, event: StreamMessageEvent, session: dict[str, Any] | None, text: str
    ) -> tuple[Action, ...]:
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        back, dry_run, rest = branch_args(text[len("/restore"):])
        if back < 1 or rest:
            return (self._reply(event, tr("用法：`/restore -N [预览]`，比如 `/restore -1` 把最近 1 轮里改过的文件恢复到那轮开始前，对话不变；后面加「预览」只看不改。")),)
        if session["backend"] != "claude":
            return (self._reply(event, tr("{label} 没有文件备份，`/restore` 只对 Claude 会话有用。", label=backend_label(session["backend"]))),)
        if not session.get("cli_session_id"):
            return (self._reply(event, tr("会话还没有原生线程，没有可恢复的。")),)
        if self.state.get_running_turn(session["id"]) is not None:
            return (self._reply(event, tr("有任务正在运行，等它结束后再 `/restore`。")),)
        return (RestoreRequested(session=session, back=back, dry_run=dry_run),)

    def _diff(
        self, event: StreamMessageEvent, session: dict[str, Any] | None, text: str
    ) -> tuple[Action, ...]:
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        back, dry_run, rest = branch_args(text[len("/diff"):])
        if dry_run or rest:
            return (self._reply(event, tr("用法：`/diff` 看最近一轮任务用编辑工具改了什么；`/diff -N` 往前数本话题里 Bot 跑过的第 N 个任务（保温和压缩不算）。")),)
        return (DiffRequested(session=session, back=back),)

    def _close(
        self, event: StreamMessageEvent, session: dict[str, Any] | None
    ) -> tuple[Action, ...]:
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        running = self.state.close_session(session["id"])
        return (CloseRequested(session=session, running_turn=running),)

    def _discard(
        self, event: StreamMessageEvent, session: dict[str, Any] | None
    ) -> tuple[Action, ...]:
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        count = self.state.discard_attachments(session["id"])
        if not count:
            return (self._reply(event, tr("没有待送的附件。")),)
        return (self._reply(event, tr('已放弃 {count} 个待送附件；文件仍保留在服务器。', count=count)),)

    def _send(
        self,
        event: StreamMessageEvent,
        session: dict[str, Any] | None,
        text: str,
    ) -> tuple[Action, ...]:
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        raw = text[len("/send"):].strip().strip("`\"'")
        if not raw:
            return (self._reply(event, tr("用法：`/send <文件路径>`（相对会话目录或绝对路径）")),)
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = Path(str(session["cwd"])) / candidate
        real = os.path.realpath(candidate)
        if not self._inside_roots(real, extra=(self.settings.attachments_dir,)):
            return (self._reply(event, tr("只能发送工作区或附件目录里的文件。")),)
        if not os.path.isfile(real):
            return (self._reply(event, tr('文件不存在：`{p1}`', p1=raw[:200])),)
        size = os.path.getsize(real)
        limit = attachments_module.MAX_UPLOAD_BYTES
        if size > limit:
            return (self._reply(event, tr('文件过大（{format_size}），单个上限 {p2} MB。', format_size=format_size(size), p2=limit // (1024 * 1024))),)
        try:
            shown = str(Path(real).relative_to(os.path.realpath(session["cwd"])))
        except ValueError:
            shown = Path(real).name
        return (SendFile(session=session, path=real, caption=tr('`{shown}`（{format_size}）', shown=shown, format_size=format_size(size))),)

    def _model(
        self,
        event: StreamMessageEvent,
        session: dict[str, Any] | None,
        parts: list[str],
    ) -> tuple[Action, ...]:
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        if len(parts) < 2:
            return (CatalogRequested(session=session, kind="model"),)
        value = parts[1].strip()
        if value.lower() == "auto":
            return (CatalogRequested(session=session, kind="model", value="auto"),)
        if not MODEL_PATTERN.match(value):
            return (self._reply(event, tr("模型名格式不正确。")),)
        return (CatalogRequested(session=session, kind="model", value=value),)

    def _effort(
        self,
        event: StreamMessageEvent,
        session: dict[str, Any] | None,
        parts: list[str],
    ) -> tuple[Action, ...]:
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        if len(parts) < 2:
            return (CatalogRequested(session=session, kind="effort"),)
        value = parts[1].strip().lower()
        if value == "auto":
            return (CatalogRequested(session=session, kind="effort", value="auto"),)
        if not EFFORT_PATTERN.match(value):
            return (self._reply(event, tr("Effort 名格式不正确。")),)
        return (CatalogRequested(session=session, kind="effort", value=value),)

    def _autocompact(
        self, event: StreamMessageEvent, session: dict[str, Any] | None, parts: list[str]
    ) -> tuple[Action, ...]:
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        if session["backend"] == "antigravity":
            return (self._reply(event, tr("Antigravity 没有这个开关：什么时候自动压缩由 agy 自己定，`/compact` 仍可手动压。")),)
        used = session.get("context_used") if isinstance(session.get("context_used"), int) else None
        if len(parts) < 2:
            current = session.get("autocompact")
            lines = [tr("自动压缩：本会话上下文到约 {size} tokens 就自动压缩。", size=token_size(int(current)))
                     if current else tr("自动压缩：用后端默认。")]
            if used is not None:
                lines.append(tr("现在上下文约 {size} tokens。", size=token_size(used)))
            lines.append(tr(AUTOCOMPACT_USAGE))
            return (self._reply(event, "\n".join(lines)),)
        value = " ".join(parts[1:]).strip()
        if value.lower() in AUTOCOMPACT_RESET:
            self.state.update_session(session["id"], autocompact=None)
            return (self._reply(event, tr("好的，本会话恢复后端默认的自动压缩门槛，从下一轮起生效。")),)
        tokens = parse_tokens(value)
        if tokens is None or not AUTOCOMPACT_MIN <= tokens <= AUTOCOMPACT_MAX:
            return (self._reply(event, tr("看不懂「{value}」，或不在 10 万～100 万之间。", value=value[:40]) + "\n" + tr(AUTOCOMPACT_USAGE)),)
        self.state.update_session(session["id"], autocompact=tokens)
        text = tr("好的，本会话从下一轮起，上下文到约 {size} tokens 就自动压缩。", size=token_size(tokens))
        if used is not None and used >= tokens:
            text += tr("现在已经有约 {size}，所以下一轮开始时会先压缩一次（要整段读一遍上下文）。", size=token_size(used))
        return (self._reply(event, text),)

    def _keepalive(
        self,
        event: StreamMessageEvent,
        session: dict[str, Any] | None,
        parts: list[str],
    ) -> tuple[Action, ...]:
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        why_not = keepalive.unavailable(session.get("backend"))
        if why_not:
            return (self._reply(event, why_not),)
        argument = parts[1].lower() if len(parts) > 1 else ""
        if argument in {"", "status", "状态"}:
            return (self._reply(event, self._keepalive_status(session)),)
        if argument in {"off", "关"}:
            self.state.update_session(
                session["id"], keepalive_on=0, keepalive_hours=None, keepalive_paused=None, keepalive_misses=0
            )
            return (self._reply(event, tr("保温已关闭，本会话不再自动续缓存。")),)
        if argument not in {"on", "开"}:
            return (self._reply(event, tr("用法：`/keepalive on [小时]`、`/keepalive off`、`/keepalive status`。")),)
        hours: float | None = None
        defaulted = False
        if len(parts) > 2:
            try:
                hours = keepalive.clamp_hours(float(parts[2].strip()))
            except ValueError:
                return (self._reply(event, tr("小时数要是个数字，例如 `/keepalive on 3`。")),)
        elif self.settings.keepalive_default_hours > 0:
            hours = keepalive.clamp_hours(self.settings.keepalive_default_hours)
            defaulted = True
        self.state.update_session(
            session["id"], keepalive_on=1, keepalive_hours=hours, keepalive_paused=None, keepalive_misses=0
        )
        ttl, margin = keepalive.window(session["backend"])
        minutes = int((ttl - margin) / 60)
        if defaulted:
            limit = tr('没写小时数，按默认 {hours:g} 小时：你最后一次发言起 {hours:g} 小时后自动停；要更久就写 `/keepalive on 24`。', hours=hours)
        elif hours is not None:
            limit = tr('你最后一次发言起 {hours:g} 小时后自动停。', hours=hours)
        else:
            limit = tr("不设上限，一直开着，直到你 `/keepalive off`。")
        row = self.state.keepalive_view(session["id"]) or session
        return (self._reply(event, "\n".join([
            tr('保温已开启。空闲满 {minutes} 分钟就发一条最小请求续住上下文缓存，以任务的形式进队列——你能看见它跑、也能看见每次花了多少。', minutes=minutes),
            self._keepalive_next(row, time.time()),
            limit + tr("连续两次没命中，或模型、Effort、账号、CLI 变了、压缩过，到点时会暂停，你下一条任务完成后自动恢复。"),
        ])),)

    @staticmethod
    def _keepalive_next(row: dict[str, Any], now: float) -> str:
        backend = str(row.get("backend") or "claude")
        ttl, _margin = keepalive.window(backend)
        last_turn = keepalive.anchor(
            epoch_of(row.get("last_turn_started")), epoch_of(row.get("last_turn_at"))
        ) or epoch_of(row.get("created_at")) or now
        if now - last_turn < ttl:
            return tr('下次保温：{clock}', clock=_clock(keepalive.tick_due_at(backend, last_turn), now))
        return (tr('缓存已过期（空闲超过 {p1} 分钟），现在没有可保的东西；下次保温等你再说一句话、那轮完成之后重新开始。', p1=int(ttl / 60)))

    def _keepalive_status(self, session: dict[str, Any]) -> str:
        row = self.state.keepalive_view(session["id"]) or session
        ticks, spent = self.state.keepalive_totals(session["id"])
        streak, streak_cost, since, until, written, unknown = self.state.keepalive_streak(session["id"])
        history = []
        if streak:
            resting = not row.get("keepalive_on") or bool(row.get("keepalive_paused"))
            history.append(keepalive.streak_text(
                streak, streak_cost, since, until, past=resting, written=written, unknown=unknown
            ))
        if ticks:
            history.append(tr('本会话累计 {ticks} 次、{money}。', ticks=ticks, money=keepalive.money(spent)))
        if not row.get("keepalive_on"):
            return "\n".join([
                tr("保温：未开启（新会话默认就是关的）。"),
                tr('开启后，会话空闲满 {p1} 分钟会自动发一条最小请求续住上下文缓存，让你回来时读缓存而不是重写缓存。上下文越大越值——压缩过的小会话没什么可保的。`/keepalive on` 开启。', p1=int((keepalive.window(row.get('backend') or 'claude')[0] - keepalive.window(row.get('backend') or 'claude')[1]) / 60)),
                *history,
            ])
        if row.get("keepalive_paused"):
            return "\n".join([
                tr('保温：已暂停（{keepalive_paused}）。', keepalive_paused=row['keepalive_paused']),
                tr("你下一条任务完成后自动恢复；`/keepalive on` 可立即清除暂停，`/keepalive off` 关闭。"),
                *history,
            ])
        now = time.time()
        lines = [tr("保温：已开启。"), self._keepalive_next(row, now)]
        if row.get("keepalive_misses"):
            lines.append(tr('上次保温未命中（{keepalive_misses}/{MAX_MISSES}），再一次就暂停。', keepalive_misses=row['keepalive_misses'], MAX_MISSES=keepalive.MAX_MISSES))
        hours = row.get("keepalive_hours")
        if isinstance(hours, (int, float)):
            last_prompt = epoch_of(row.get("last_prompt_at")) or epoch_of(row.get("created_at")) or now
            lines.append(tr('自动停止：{clock}（`/keepalive on {p2:g}` 设的上限，从你最后一次发言算起）', clock=_clock(keepalive.expires_at(last_prompt, float(hours)), now), p2=float(hours)))
        return "\n".join(lines + history)

    def _new(
        self,
        event: StreamMessageEvent,
        session: dict[str, Any] | None,
        parts: list[str],
    ) -> tuple[Action, ...]:
        if session is not None:
            if session["created_by_message_id"] == event.message_id:
                return (Ignored("replayed creation message"),)
            return (self._reply(event, tr(ALREADY_BOUND_TEXT)),)
        backend = normalize_backend(parts[1]) if len(parts) > 1 else None
        if backend is None:
            if len(self.available_backends) < len(BACKENDS):
                return (self._reply(event, tr("用法：`/new <{backends}> [目录]`",
                                              backends="|".join(self.available_backends))),)
            return (self._reply(event, tr("用法：`/new <claude|codex|antigravity> [目录]`（`agy` 是 antigravity 的简写）")),)
        if backend not in self.available_backends:
            return (self._reply(event, self._not_enabled_text(backend)),)
        try:
            cwd = resolve_workspace(
                self.settings.workspace_roots, parts[2] if len(parts) > 2 else None
            )
        except WorkspaceError as exc:
            return (self._reply(event, tr('无法新建会话：{exc}', exc=exc)),)
        try:
            self.state.create_session(
                owner_user_id=event.sender_id,
                stream_id=event.stream_id,
                topic=event.topic,
                created_by_message_id=event.message_id,
                backend=backend,
                cwd=str(cwd),
            )
        except StateConflict:
            return (self._reply(event, tr(ALREADY_BOUND_TEXT)),)
        return (
            self._reply(
                event,
                tr('已新建 {backend} 会话，目录 `{cwd}`。直接发送文字开始任务。\n', backend=backend, cwd=cwd)
                + tr(NEW_SESSION_TIP.get(backend, "")),
            ),
        )

    def _projects_dir(self) -> Path:
        return self.settings.claude_home / "projects"

    def _inside_roots(self, cwd: str, extra: tuple[Path, ...] = ()) -> bool:
        try:
            real = Path(os.path.realpath(cwd))
        except OSError:
            return False
        return any(
            real == Path(os.path.realpath(root)) or real.is_relative_to(Path(os.path.realpath(root)))
            for root in (*self.settings.workspace_roots, *extra)
        )

    def _sessions(self, event: StreamMessageEvent, parts: list[str]) -> tuple[Action, ...]:
        backend = normalize_backend(parts[1]) if len(parts) > 1 else None
        if backend is None:
            return (self._reply(event, tr("用法：`/sessions <claude|codex|antigravity> [数量]`")),)
        if backend not in self.available_backends:
            return (self._reply(event, self._not_enabled_text(backend)),)
        try:
            limit = max(1, min(int(parts[2]), 30)) if len(parts) > 2 else 10
        except ValueError:
            return (self._reply(event, tr("数量必须是数字。")),)
        if backend == "codex":
            candidates = list_codex_rollouts(self.settings.codex_home, limit=max(limit * 3, 30))
            names = codex_thread_names(self.settings.codex_home)
            reader = lambda path: read_codex_rollout(path, names=names)
        elif backend == "antigravity":
            candidates = [path for _id, path in list_agy_conversations(self.settings.antigravity_home, limit=max(limit * 3, 30))]
            reader = read_agy_transcript
        else:
            newest_first = sorted(
                (p for p in self._projects_dir().glob("*/*.jsonl") if SESSION_ID_PATTERN.match(p.stem) and not p.is_symlink()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            seen: set[str] = set()
            candidates = [p for p in newest_first if not (p.stem in seen or seen.add(p.stem))]
            reader = read_transcript
        lines: list[str] = []
        for path in candidates:
            if len(lines) >= limit:
                break
            try:
                snapshot = reader(path)
            except OSError:
                continue
            except Exception:
                log.warning("/sessions: left out %s, its record could not be read", path, exc_info=True)
                continue
            if snapshot.subthread:
                continue
            if not_for_attaching(backend, snapshot):
                continue
            if snapshot.cwd:
                if not self._inside_roots(snapshot.cwd):
                    continue
            elif backend != "antigravity":
                continue
            bound = self.state.session_for_cli_id(snapshot.session_id)
            marker = tr(' · 已绑定话题「{current_topic}」', current_topic=bound['current_topic']) if bound else ""
            when = time.strftime("%m-%d %H:%M", time.localtime(snapshot.mtime))
            if not snapshot.cwd:
                lines.append(tr('- `{session_id}`\n  {p2} · {when} · {p6} 轮{marker}', session_id=snapshot.session_id,
                                p2=snapshot.title[:60], when=when, p6=len(snapshot.turns), marker=marker))
                continue
            source = snapshot.originator or (snapshot.turns[-1].entrypoint if snapshot.turns else None)
            source_label = {
                "claude-vscode": "VS Code", "cli": "CLI", "codex_vscode": "VS Code", "codex_cli_rs": "CLI",
                "coding_wand": "Wand", "coding-wand": "Wand", "coding-wand-console": "Wand",
            }.get(source or "", source or "?")
            lines.append(
                tr('- `{session_id}`\n  {p2} · {when} · {source_label} · `{cwd}` · {p6} 轮{marker}', session_id=snapshot.session_id, p2=snapshot.title[:60], when=when, source_label=source_label, cwd=snapshot.cwd, p6=len(snapshot.turns), marker=marker)
            )
        label = backend_label(backend)
        if not lines:
            return (self._reply(event, tr('工作区内没有找到 {label} 会话。', label=label)),)
        lines.insert(0, tr('最近 {p1} 个 {label} 会话（用 `/attach {backend} <session-id>` 绑定）：', p1=len(lines), label=label, backend=backend))
        return (self._reply(event, "\n".join(lines)),)

    def _attach(
        self,
        event: StreamMessageEvent,
        session: dict[str, Any] | None,
        parts: list[str],
    ) -> tuple[Action, ...]:
        if session is not None:
            if session["created_by_message_id"] == event.message_id:
                return (Ignored("replayed creation message"),)
            return (self._reply(event, tr(ALREADY_BOUND_TEXT)),)
        backend = normalize_backend(parts[1]) if len(parts) > 2 else None
        if backend is None:
            return (self._reply(event, tr("用法：`/attach <claude|codex|antigravity> <session-id>`")),)
        if backend not in self.available_backends:
            return (self._reply(event, self._not_enabled_text(backend)),)
        label = backend_label(backend)
        cli_session_id = parts[2].strip()
        if not SESSION_ID_PATTERN.match(cli_session_id):
            return (self._reply(event, tr('session-id 格式不正确，应为 UUID；用 `/sessions {backend}` 查看。', backend=backend)),)
        cli_session_id = cli_session_id.lower()
        if backend == "codex":
            path = find_codex_rollout(self.settings.codex_home, cli_session_id)
        elif backend == "antigravity":
            path = find_agy_transcript(self.settings.antigravity_home, cli_session_id)
        else:
            path = find_transcript(self._projects_dir(), cli_session_id)
        if path is None:
            return (self._reply(event, tr('没有找到这个 {label} 会话。', label=label)),)
        bound = self.state.session_for_cli_id(cli_session_id)
        if bound is not None:
            return (self._reply(event, tr('该会话已绑定到话题「{current_topic}」。', current_topic=bound['current_topic'])),)
        if backend == "codex":
            snapshot = read_codex_rollout(path, names=codex_thread_names(self.settings.codex_home))
        elif backend == "antigravity":
            snapshot = read_agy_transcript(path)
        else:
            snapshot = read_transcript(path)
        if snapshot.subthread:
            return (self._reply(event, tr("这是 Codex 的子线程（审阅/子 agent），不能绑定；请选主线程。")),)
        cwd_note = ""
        if snapshot.cwd:
            if not self._inside_roots(snapshot.cwd) or not Path(snapshot.cwd).is_dir():
                return (self._reply(event, tr("该会话的工作目录不在允许的工作区内，不能绑定。")),)
            cwd = snapshot.cwd
        elif backend == "antigravity":
            cwd = str(resolve_workspace(self.settings.workspace_roots, None))
            cwd_note = tr("（记录里没有工作目录，按工作区根目录绑定；要用别的目录，`/close` 后在新话题 `/new antigravity <目录>` 重开。）")
        else:
            return (self._reply(event, tr("该会话的工作目录不在允许的工作区内，不能绑定。")),)
        terminal = [t for t in snapshot.turns if t.status != "running"]
        try:
            created = self.state.create_session(
                owner_user_id=event.sender_id,
                stream_id=event.stream_id,
                topic=event.topic,
                created_by_message_id=event.message_id,
                backend=backend,
                cwd=cwd,
                cli_session_id=cli_session_id,
                display_name=snapshot.title[:120],
            )
        except StateConflict:
            return (self._reply(event, tr(ALREADY_BOUND_TEXT)),)
        self.state.update_session(
            created["id"],
            sync_cursor=terminal[-1].turn_id if terminal else TIP_EMPTY,
            last_model=snapshot.last_model,
            last_effort=snapshot.last_effort,
        )
        if backend == "claude":
            expose_transcript_to_root(self._projects_dir(), cwd, self.settings.workspace_roots, cli_session_id)
        counted = [t for t in snapshot.turns if not keepalive.is_tick(t.user_text)]
        typed = [t for t in counted if t.status != "running" and not t.machine]
        blocks = [
            tr('已接上 {label} 会话「{title}」，共 {n} 轮，目录 `{cwd}`。', label=label, title=snapshot.title[:60], n=len(counted), cwd=cwd) + cwd_note,
            "> " + recap_block(typed[-1], label).replace("\n", "\n> ") if typed else tr("（尚无完成的对话）"),
            tr("*之后在这里发的话会接着这个会话；在 VS Code、终端或另一端接着聊的内容也会同步到这里。更早的内容用 `/recap 3` 回看。*"),
        ]
        if backend == "antigravity" and not snapshot.last_model:
            blocks.append(tr("模型：记录里没有，下一轮用 Antigravity 自己的默认模型；要换，先发 `/model <名字>`。"))
        if snapshot.running:
            blocks.append(tr("注意：该会话在另一端似乎还有一轮未结束。") if snapshot.running.bot
                          else tr("注意：该会话在终端侧似乎还有一轮未结束。") if backend == "antigravity"
                          else tr("注意：该会话在 VS Code 侧似乎还有一轮未结束。"))
        return (self._reply(event, "\n\n".join(blocks)),)

    def _account(self, event: StreamMessageEvent, parts: list[str]) -> tuple[Action, ...]:
        if "claude" not in self.available_backends:
            return (self._reply(event, tr("这台机器没有启用 Claude Code；`/account` 只管 Claude 的订阅账号。")),)
        accounts_dir = self.settings.claude_accounts_dir
        labels = list_accounts(accounts_dir)
        active = effective_account(self.settings.state_dir, accounts_dir)
        if active not in labels:
            labels.append(active)
        if len(parts) >= 2 and parts[1].strip().lower() == "worker" and (len(parts) > 2 or "worker" not in labels):
            return self._account_worker(event, parts, labels, active)
        if len(parts) < 2:
            rows = [r for r in self.state.usage_windows() if not str(r["name"]).startswith(("codex", "antigravity"))]
            lines = [tr("Bot 跑 Claude 任务用的账号（`/account <标签>` 切换，下一条 Claude 任务起生效；VS Code 的登录不受影响）：")]
            for label in labels:
                mark = tr("（当前）") if label == active else ""
                if label != LOGIN and read_token(accounts_dir, label) is None:
                    mark += tr("（令牌文件读不到）")
                mine = sorted((r for r in rows if (r.get("account") or LOGIN) == label), key=lambda r: str(r["name"]))
                if mine:
                    seen = max(str(r["observed_at"]) for r in mine)
                    usage = tr("、").join(
                        f"{tr(ACCOUNT_WINDOW_SHORT.get(str(r['name']), str(r['name'])))} {float(r['utilization']) * 100:.0f}%"
                        for r in mine
                    ) + tr('（观测 {p1}）', p1=_local_time(seen) or tr('未知'))
                else:
                    usage = tr("尚未观测")
                lines.append(tr('- `{label}`{mark}：{usage}', label=label, mark=mark, usage=usage))
            if active != LOGIN and read_token(accounts_dir, active) is None:
                lines.append(
                    tr('⚠️ 当前账号 `{active}` 的令牌文件读不到，下一条 Claude 任务会直接失败。补好 `{p2}`，或 `/account <标签>` 换一个。', active=active, p2=accounts_dir / (active + '.token'))
                )
            lines.append(tr('`login` 是 CLI 自己的登录；其余来自 `{accounts_dir}/<标签>.token`（权限 600）。', accounts_dir=accounts_dir))
            lines.append(self._worker_line(active))
            return (self._reply(event, "\n".join(lines)),)
        label = parts[1].strip().lower()
        if label not in labels:
            return (self._reply(event, tr("没有这个账号；可用：") + tr("、").join(f"`{item}`" for item in labels)),)
        if label != LOGIN and read_token(accounts_dir, label) is None:
            return (self._reply(event, tr('账号 `{label}` 的令牌文件读不到：应为 `{p2}`，权限 600。', label=label, p2=accounts_dir / (label + '.token'))),)
        before = effective_account(self.settings.state_dir, accounts_dir)
        set_active_account(self.settings.state_dir, label)
        text = (
            tr('下一条 Claude 任务起使用账号 `{label}`；正在运行的任务不受影响，排队中的任务会用新账号。VS Code 的登录不变。', label=label)
        )
        if label != before:
            elsewhere = [
                row for row in self.state.keepalive_sessions()
                if row["backend"] == "claude" and row.get("last_turn_account") not in (None, label)
            ]
            if elsewhere:
                text += tr('\n🌡️ {count} 个开着保温的 Claude 会话的缓存在别的账号上，各自下一条任务完成之前不发保温。', count=len(elsewhere))
        running = [row for row in self.state.running_turns() if str(row.get("backend")) == "claude"]
        if running:
            on = [str(row.get("account") or active) for row in running]
            if len(set(on)) == 1:
                names = tr("、").join(f"`{row['display_name'] or row['current_topic']}`" for row in running[:3])
                text += (
                    tr('\n⚠️ 现在有 {p1} 个 Claude 任务在跑（{names}），它会在账号 `{active}` 上跑完——账号是每轮任务启动时定的，一轮里发多少条消息都不会重新决定。', p1=len(running), names=names, active=on[0])
                )
            else:
                names = tr("、").join(tr("`{name}`（账号 `{account}`）", name=row['display_name'] or row['current_topic'], account=account)
                                     for row, account in zip(running[:3], on))
                text += (
                    tr('\n⚠️ 现在有 {p1} 个 Claude 任务在跑（{names}），各自在括号里的账号上跑完——账号是每轮任务启动时定的，一轮里发多少条消息都不会重新决定。', p1=len(running), names=names)
                )
        return (self._reply(event, text),)

    def _worker_line(self, active: str) -> str:
        label = worker_account(self.settings.state_dir)
        if label is None:
            return tr("没有给 worker 指定账号，`agent-work` 因此拒绝派出 worker；用 `/account worker <标签>` 指定（只有这条命令能指定，agent 选不了）。")
        text = tr("worker 用的账号：`{label}`（`/account worker <标签>` 换，`/account worker off` 取消；每个 worker 回合启动时读一次）。", label=label)
        if label != LOGIN and read_token(self.settings.claude_accounts_dir, label) is None:
            text += tr("⚠️ 它的令牌文件读不到，worker 的回合不会运行（也不会改用主会话的账号）。")
        elif label == active:
            text += tr("它和主会话是同一个账号：worker 只是另开一个会话，不另省这个账号的用量。")
        return text

    def _account_worker(
        self, event: StreamMessageEvent, parts: list[str], labels: list[str], active: str,
    ) -> tuple[Action, ...]:
        if len(parts) != 3 or len(parts[2].split()) != 1:
            return (self._reply(event, self._worker_line(active) + tr("\n用法：`/account worker <标签>` 指定，`/account worker off` 取消。")),)
        accounts_dir = self.settings.claude_accounts_dir
        label = parts[2].strip().lower()
        if label == "off":
            set_worker_account(self.settings.state_dir, None)
            return (self._reply(event, tr("已取消 worker 的账号指定：`agent-work start` 会拒绝；已有的 worker 再有新回合也不会运行（不会改用主会话的账号）。正在运行的 worker 回合不受影响。")),)
        if label not in labels:
            return (self._reply(event, tr("没有这个账号；可用：") + tr("、").join(f"`{item}`" for item in labels)),)
        if label != LOGIN and read_token(accounts_dir, label) is None:
            return (self._reply(event, tr('账号 `{label}` 的令牌文件读不到：应为 `{p2}`，权限 600。', label=label, p2=accounts_dir / (label + '.token'))),)
        set_worker_account(self.settings.state_dir, label)
        text = tr("worker 的下一个回合起使用账号 `{label}`；正在运行的 worker 回合在原来的账号上跑完。主会话的账号不变（`{active}`）。", label=label, active=active)
        if label == active:
            text += tr("\n这和主会话是同一个账号：worker 只是另开一个会话，不另省这个账号的用量。")
        return (self._reply(event, text),)

    def _queue(
        self, event: StreamMessageEvent, session: dict[str, Any] | None, parts: list[str]
    ) -> tuple[Action, ...]:
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        waiting = self.state.queued_turns(session["id"])
        if len(parts) > 1 and parts[1].strip().lower() == "cancel":
            number = parts[2].strip() if len(parts) > 2 else ""
            if not number.isdigit() or not 1 <= int(number) <= len(waiting):
                return (self._reply(event, tr(
                    "用法：`/queue cancel <序号>`，序号见 `/queue`（现在排队 {count} 项）。", count=len(waiting)
                )),)
            cancelled = self.state.cancel_queued_turn(str(waiting[int(number) - 1]["id"]))
            if cancelled is None:
                return (self._reply(event, tr("这一项刚开始运行，取消不了了；要中断它用 `/stop`。")),)
            return (StopRequested(session=session, turn=None, cancelled=(cancelled,)),)
        if len(parts) > 1:
            return (self._reply(event, tr("用法：`/queue` 或 `/queue cancel <序号>`。")),)
        running = self.state.get_running_turn(session["id"])
        if running is None and not waiting:
            return (self._reply(event, tr("本会话没有运行中或排队中的任务。")),)
        lines = []
        if running is not None:
            lines.append(tr("运行中：{what}", what=_queue_label(running)))
        if waiting:
            lines.append(tr("排队 {count} 项，按顺序执行：", count=len(waiting)))
            lines.extend(
                tr("{number}. {what} · {when}", number=index, what=_queue_label(turn),
                   when=_local_time(turn.get("queued_at")) or "?")
                for index, turn in enumerate(waiting, start=1)
            )
            lines.append(tr("`/queue cancel <序号>` 取消一项；`/stop` 取消全部并中断当前任务。"))
        return (self._reply(event, "\n".join(lines)),)

    def _language(
        self, event: StreamMessageEvent, session: dict[str, Any] | None, parts: list[str]
    ) -> tuple[Action, ...]:
        where = tr("本会话") if session is not None else tr("本话题")
        if len(parts) < 2:
            return (self._reply(event, tr(
                "{where}的 Bot 消息现在用{name}。`/language zh` 切到中文，`/language en` 切到英文；"
                "只影响 Bot 自己说的话，模型的回答不翻译。",
                where=where, name=tr(LANGUAGE_NAMES[i18n.current()]),
            )),)
        language = LANGUAGE_ALIASES.get(parts[1].strip().lower())
        if language is None:
            return (self._reply(event, tr("用法：`/language zh` 或 `/language en`。")),)
        if session is not None:
            self.state.set_language(language, session_id=session["id"])
        else:
            self.state.set_language(language, stream_id=event.stream_id, topic=event.topic)
        with i18n.use(language):
            where = tr("本会话") if session is not None else tr("本话题")
            text = tr("好的，{where}的 Bot 消息之后都用{name}。", where=where, name=tr(LANGUAGE_NAMES[language]))
            if session is None and event.topic:
                text += tr("之后在这里 `/new` 或 `/attach` 的会话沿用这个设置。")
        return (self._reply(event, text),)

    def _status(
        self, event: StreamMessageEvent, session: dict[str, Any] | None
    ) -> tuple[Action, ...]:
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        turns = self.state.list_turns(session["id"])
        counts = {status: 0 for status in ("queued", "running", "done", "failed", "interrupted")}
        for turn in turns:
            counts[turn["status"]] = counts.get(turn["status"], 0) + 1
        running = bool(counts["running"])
        lines = [
            tr('后端：{backend}', backend=session['backend']),
            tr('目录：`{cwd}`', cwd=session['cwd']),
            tr('原生会话：{p1}', p1=session['cli_session_id'] or tr('首个任务时创建')),
            _setting_line(tr("模型"), session.get("model_override"), session.get("last_model"),
                          running=running)
            + (tr("（{hint}）", hint=tr(ORCHESTRATOR_HINT))
               if session["backend"] == "antigravity" and orchestrates(session.get("model_override") or session.get("last_model")) else ""),
            tr('权限：{p1}', p1=self._permission_text(session)),
            tr('会话状态：{status}', status=session['status']),
            tr("任务：运行中 {running}，排队 {queued}，完成 {done}，失败 {failed}，中断 {interrupted}").format(
                **counts
            ),
        ]
        others = [row for row in self.state.open_turn_places() if row["session_id"] != session["id"]]
        if others:
            lines.append(tr('别处的任务：{places}', places=open_places(
                others, stream_id=event.stream_id, topic=event.topic,
                stream_name="" if self.settings.console_link else event.stream_name)))
        counts = self.state.compaction_counts(session["id"])
        shown = [(tr(TRIGGER_NAMES.get(name, name)), n) for name, n in counts.items()
                 if name != "last_at" and isinstance(n, int) and n]
        if shown:
            when = _local_time(counts.get("last_at"))
            lines.append(
                tr("压缩：") + tr("、").join(tr('{label} {n} 次', label=label, n=n) for label, n in shown)
                + (tr('（最近 {when}）', when=when) if when else "")
            )
        if session.get("effort_override") or session.get("last_effort"):
            lines.insert(4, _setting_line("Effort", session.get("effort_override"), session.get("last_effort"),
                                          running=running))
        view = session_view(session)
        seen = _local_time(session.get('context_at')) or tr('未知')
        if view is not None and view.limit is not None:
            lines.append(tr('上下文：{used:,} / {window:,} tokens（{p3:.1f}%），观测于 {p4}', used=view.used,
                            window=view.limit, p3=view.percent, p4=seen))
        elif view is not None and view.window is not None:
            lines.append(tr('上下文：{used:,} / {window:,} tokens（{p3:.1f}%，模型窗口，压缩线未知），观测于 {p4}',
                            used=view.used, window=view.window, p3=view.percent, p4=seen))
        elif view is not None:
            lines.append(tr('上下文：已用 {used:,} tokens，观测于 {p4}', used=view.used, p4=seen))
        ttl, margin = keepalive.window(session["backend"])
        minutes = int((ttl - margin) / 60)
        if keepalive.unavailable(session["backend"]):
            lines.append(tr("保温：") + tr("不提供") + tr('（{hint}）', hint=tr("`/keepalive`")))
        else:
            lines.append(
                tr("保温：") + (
                    tr('暂停（{keepalive_paused}）', keepalive_paused=session['keepalive_paused']) if session.get("keepalive_paused")
                    else tr("开") if session.get("keepalive_on") else tr("关")
                )
                + tr('（`/keepalive on` 开，空闲 {minutes} 分钟一次，新会话默认关）', minutes=minutes)
            )
        lines.append(_status_compact_line(session))
        disk = diskspace.status_line()
        if disk:
            lines.append(disk)
        if session.get("display_name"):
            lines.insert(0, tr('名称：{display_name}', display_name=session['display_name']))
        pending = self.state.pending_attachments(session["id"])
        if pending:
            names = tr("、").join(row["original_name"] for row in pending)
            agent = backend_label(session["backend"])
            lines.append(tr('待送附件：{p1} 个（{names}），随下一条文字交给 {agent}，2 分钟没有文字就自成一条任务', p1=len(pending), names=names, agent=agent))
        return (self._reply(event, "\n".join(lines)),)

    def _observed_permission_mode(self, session_id: str) -> str | None:
        for turn in reversed(self.state.list_turns(session_id)[-5:]):
            path = str(turn.get("raw_log_path") or "")
            if not path:
                continue
            try:
                with open(path, encoding="utf-8") as handle:
                    head = [handle.readline() for _ in range(OBSERVED_MODE_LINES)]
            except OSError:
                continue
            for line in head:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                mode = event.get("permissionMode")
                if event.get("event") == "init" and isinstance(event.get("init"), dict):
                    mode = event["init"].get("permission_mode")
                received = event.get("received")
                result = received.get("result") if isinstance(received, dict) else None
                modes = result.get("modes") if isinstance(result, dict) else None
                if isinstance(modes, dict):
                    mode = modes.get("currentModeId")
                if isinstance(mode, str) and mode:
                    return mode
        return None

    def _permission_text(self, session: dict[str, Any]) -> str:
        if str(session["backend"]) == "codex":
            return tr("approvalPolicy never · sandbox danger-full-access（不询问）")
        if str(session["backend"]) == "antigravity":
            mode = session.get("permission_mode") or AGY_DEFAULT_PERMISSION_MODE
            meaning = tr(AGY_AUTO_MEANING) if mode == "auto" else tr("命令和改文件先在本话题问你")
            observed = self._observed_permission_mode(str(session["id"]))
            if observed is None:
                return tr('钩子 {mode} · {meaning}（Bot 经 PreToolUse 钩子代答；本会话还没跑过任务，CLI 未报告）', mode=mode, meaning=meaning)
            return tr('钩子 {mode} · {meaning}（Bot 经 PreToolUse 钩子代答；CLI 自己的模式 {observed}）', mode=mode, meaning=meaning, observed=observed)
        mode = session.get("permission_mode") or self.settings.claude_permission_mode
        meaning = (
            tr("分类器代答不询问") if mode == "auto"
            else tr("命令和改文件先在本话题问你") if mode == "manual" else tr("需要有人回答的步骤会被直接拒绝")
        )
        observed = self._observed_permission_mode(str(session["id"]))
        if observed is None:
            text = tr('{mode} · {meaning}（启动配置；本会话还没跑过任务，CLI 未报告）', mode=mode, meaning=meaning)
        elif not same_permission_mode(mode, observed):
            text = tr('{mode} · {meaning}（启动配置）⚠️ CLI 最近报告 {observed}，以它为准', mode=mode, meaning=meaning, observed=observed)
        else:
            text = tr('{mode} · {meaning}（启动配置与 CLI 最近报告一致）', mode=mode, meaning=meaning)
        return text + self._shared_rules_note()

    def _shared_rules_note(self) -> str:
        try:
            settings = json.loads(
                (self.settings.claude_home / "settings.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return ""
        block = settings.get("permissions") if isinstance(settings, dict) else None
        if not isinstance(block, dict):
            return ""
        counts = [
            (name, len(block[key]))
            for key, name in (("allow", tr("允许")), ("deny", tr("拒绝")), ("ask", tr("询问")))
            if isinstance(block.get(key), list) and block[key]
        ]
        if not counts:
            return ""
        listed = tr("、").join(tr('{name} {n} 条', name=name, n=n) for name, n in counts)
        return tr('\n\u3000\u3000规则：{listed}（来自 VS Code 共用的用户设置，在那里放宽也会放宽 Bot）', listed=listed)

    def _permission(
        self, event: StreamMessageEvent, session: dict[str, Any] | None, parts: list[str]
    ) -> tuple[Action, ...]:
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        if session["backend"] == "codex":
            return (self._reply(event, tr("Codex 会话不分模式：Bot 给 Codex 固定不询问（approvalPolicy never），`/permission` 只管 Claude 和 Antigravity 会话。")),)
        default = AGY_DEFAULT_PERMISSION_MODE if session["backend"] == "antigravity" else self.settings.claude_permission_mode
        current = session.get("permission_mode") or default
        meanings = PERMISSION_MEANING_FOR.get(str(session["backend"]), PERMISSION_MEANING)
        if len(parts) < 2:
            meaning = tr(meanings[current]) if current in meanings else ""
            return (self._reply(event, tr("本会话权限：{mode}（{meaning}）。", mode=current, meaning=meaning)
                                + "\n" + tr(PERMISSION_USAGE)),)
        mode = PERMISSION_ALIASES.get(parts[1].strip().lower())
        if mode is None:
            return (self._reply(event, tr(PERMISSION_USAGE)),)
        if mode == current:
            return (self._reply(event, tr("本会话已经是 {mode} 了。", mode=mode)),)
        self.state.update_session(session["id"], permission_mode=mode)
        text = tr("好的，本会话从下一轮起用 {mode}：{meaning}。正在跑的任务不受影响。",
                  mode=mode, meaning=tr(meanings[mode]))
        if session["backend"] == "claude":
            text += tr("切换后的第一轮读不到原来的缓存，要按当时的上下文整段重写一次；开着保温的，保温先暂停，你下一条任务之后自动恢复。")
        return (self._reply(event, text),)

    def _btw(self, event: StreamMessageEvent, session: dict[str, Any] | None, text: str) -> tuple[Action, ...]:
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        question = text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else ""
        if not question:
            return (self._reply(event, tr(BTW_USAGE)),)
        if not session.get("cli_session_id"):
            return (self._reply(event, tr("这个会话还没跑过任务，没有可以旁问的内容。")),)
        running = self.state.get_running_turn(session["id"])
        return (SideQuestion(session=session, question=question, message_id=event.message_id,
                             turn=running if running and (running.get("kind") or "task") == "task" else None),)

    def _stop(
        self, event: StreamMessageEvent, session: dict[str, Any] | None
    ) -> tuple[Action, ...]:
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        running = self.state.get_running_turn(session["id"])
        cancelled = tuple(self.state.cancel_queued_turns(session["id"]))
        if running is None and not cancelled:
            return (self._reply(event, tr("当前没有运行中或排队中的任务。")),)
        return (StopRequested(session=session, turn=running, cancelled=cancelled),)

    def _available_note(self) -> str:
        if len(self.available_backends) == len(BACKENDS):
            return ""
        return "\n" + tr("这台机器能用的后端：{backends}。", backends=self._backend_list())

    def _backend_list(self) -> str:
        return " / ".join(f"`{b}`" for b in self.available_backends)

    def _unbound_text(self) -> str:
        return tr(UNBOUND_TEXT) + self._available_note()

    def _not_enabled_text(self, backend: str) -> str:
        return tr("这台机器没有启用 {label}，可用的是：{backends}。", label=backend_label(backend), backends=self._backend_list())

    @staticmethod
    def _reply(event: StreamMessageEvent, content: str) -> Reply:
        return Reply(stream_id=event.stream_id, topic=event.topic, content=content)


    def _tell(self, event: StreamMessageEvent, text: str) -> tuple[Action, ...]:
        words = text.split()[1:]
        if not words:
            return (TellRequested(stream_id=event.stream_id, topic=event.topic, sender_id=event.sender_id,
                                  message_id=event.message_id),)
        verb = words[0].lower()
        pressed = re.fullmatch(r"@([0-9]{1,18})", words[2]) if len(words) == 3 else None
        if (verb not in ("ok", "no", "sent") or len(words) not in (2, 3) or re.fullmatch(r"[0-9]{1,9}", words[1]) is None
                or (pressed is None and (len(words) == 3 or verb == "sent"))):
            return (self._reply(event, tr(TELL_USAGE)),)
        return (TellRequested(stream_id=event.stream_id, topic=event.topic, sender_id=event.sender_id,
                              message_id=event.message_id, verb=verb, number=int(words[1]),
                              card=int(pressed.group(1)) if pressed else None),)

    def _board(self, event: StreamMessageEvent, session: dict[str, Any] | None, text: str) -> tuple[Action, ...]:
        if session is None:
            return (self._reply(event, self._unbound_text()),)
        words = text.split()[1:]
        if not words:
            return (BoardRequested(session=session, sender_id=event.sender_id),)
        leaving = words[0].lower() == "leave"
        if leaving and len(words) == 1:
            return (self._reply(event, tr("用法：`/board` 看有哪些留言板；`/board <名字>` 把本会话放进去；`/board leave <名字>` 移出。")),)
        return (BoardRequested(session=session, sender_id=event.sender_id, verb="leave" if leaving else "join",
                               name=" ".join(words[1:] if leaving else words)),)

    def told(self, session: dict[str, Any], *, message_id: int, text: str) -> tuple[Action, ...]:
        if text.lstrip().startswith("/"):
            raise ValueError("a passed-on text never begins as a command")
        event = StreamMessageEvent(
            event_key=f"tell:{message_id}", message_id=message_id, sender_id=int(session["owner_user_id"]),
            stream_id=int(session["stream_id"]), stream_name="", topic=str(session["current_topic"]), content=text,
        )
        with i18n.use(self.state.session_language(session)):
            return self._route_bound(event, session)

    def worker_message(self, session: dict[str, Any], *, message_id: int, text: str) -> tuple[Action, ...]:
        return self.told(session, message_id=message_id, text=text)

    def worker_stop(self, session: dict[str, Any]) -> tuple[Action, ...]:
        event = StreamMessageEvent(
            event_key=f"work-stop:{session['id']}:{time.time_ns()}", message_id=0, sender_id=int(session["owner_user_id"]),
            stream_id=int(session["stream_id"]), stream_name="", topic=str(session["current_topic"]), content="/stop",
        )
        with i18n.use(self.state.session_language(session)):
            return self._stop(event, session)


    def _handle_update(self, event: MessageUpdateEvent) -> tuple[Action, ...]:
        if event.actor_user_id not in self.policy.allowed_user_ids:
            return (Ignored("actor is not allowlisted"),)
        if not event.changes_topic_route:
            return (Ignored("content edit"),)
        target_stream = event.new_stream_id or event.original_stream_id
        if target_stream is None:
            return (Ignored("update without stream"),)
        return self._guarded(
            event.event_key,
            "update_message",
            None,
            lambda: self._follow_move(event, target_stream),
        )

    def _follow_move(
        self, event: MessageUpdateEvent, target_stream: int
    ) -> tuple[Action, ...]:
        sessions: dict[str, dict[str, Any]] = {}
        for message_id in event.message_ids:
            session = self.state.session_for_message(message_id)
            if session is not None:
                sessions.setdefault(session["id"], session)
        if not sessions:
            return (Ignored("no bound message moved"),)
        decision = self.policy.evaluate(IncomingScope(
            sender_id=event.actor_user_id, stream_id=target_stream,
            is_private_stream=target_stream in self.private_stream_ids,
            sender_is_bot=event.actor_user_id in self.bot_user_ids,
        ))
        if not decision.allowed:
            log.warning("not following sessions %s into stream %s: %s", sorted(sessions), target_stream, decision.reason)
            return (Ignored(decision.reason),)

        actions: list[Action] = []
        for session in sessions.values():
            topic = event.topic if event.topic is not None else session["current_topic"]
            try:
                self.state.rebind_session_topic(
                    session_id=session["id"], stream_id=target_stream, topic=topic
                )
            except StateConflict:
                actions.append(
                    Reply(
                        stream_id=target_stream,
                        topic=topic,
                        content=self._in_language_of(session, lambda: tr("该话题已绑定另一会话；被移动的会话仍绑定在原话题。")),
                    )
                )
                continue
            actions.append(
                SessionRebound(session_id=session["id"], stream_id=target_stream, topic=topic)
            )
            name = (event.topic or "").removeprefix(RESOLVED_PREFIX).strip()[:120]
            before = str(session["current_topic"]).removeprefix(RESOLVED_PREFIX).strip()[:120]
            if name and name != before and name != session.get("display_name"):
                moved = {**session, "stream_id": target_stream, "current_topic": topic}
                with i18n.use(self.state.session_language(session)):
                    actions.extend(self._name_session(moved, name))
        return tuple(actions)


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rstrip() + tr('…（共 {p1} 字）', p1=len(text))


DRY_RUN_WORDS = frozenset({"预览", "preview", "-preview", "dryrun", "-dryrun", "--dryrun", "dry-run", "-dry-run", "--dry-run"})


def branch_args(rest: str) -> tuple[int, bool, str]:
    back, dry_run, words = 0, False, []
    for word in rest.split():
        if not back and re.fullmatch(r"-\d{1,3}", word):
            back = int(word[1:])
        elif word.lower() in DRY_RUN_WORDS:
            dry_run = True
        else:
            words.append(word)
    return back, dry_run, " ".join(words)


RECAP_CHARS = 100


def recap_block(turn: Any, agent: str) -> str:
    label = {"failed": tr("（出错）"), "interrupted": tr("（已中断）")}.get(turn.status, "")
    you = _clip(" ".join(turn.user_text.split()), RECAP_CHARS) or tr('（无文字）')
    them = _clip(" ".join(turn.assistant_text.split()), RECAP_CHARS) or tr('（无文字回复）')
    return tr('**你**：{you}\n**{agent}{label}**：{them}', you=you, agent=agent, label=label, them=them)


def _clock(when: float, now: float) -> str:
    stamp = time.strftime("%m-%d %H:%M", time.localtime(when))
    minutes = int(round((when - now) / 60))
    if minutes <= 0:
        return tr('{stamp}（随时）', stamp=stamp)
    if minutes < 60:
        return tr('{stamp}（约 {minutes} 分钟后）', stamp=stamp, minutes=minutes)
    return tr('{stamp}（约 {p2:.1f} 小时后）', stamp=stamp, p2=minutes / 60)


def _local_time(iso: Any) -> str | None:
    from datetime import datetime

    moment = epoch_of(iso) if isinstance(iso, str) else None
    return datetime.fromtimestamp(moment).strftime("%m-%d %H:%M") if moment is not None else None
