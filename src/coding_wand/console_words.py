
from __future__ import annotations

import functools
import re

FORK, NEW_CHAT, RESUME = ("分叉", "Fork"), ("新建会话", "New chat"), ("接着已有的会话", "Resume a session")

LEFT: frozenset[str] = frozenset({
    "另有 {count} 个在别的频道",
    "{count} 个在别的频道",
    "没有派出：worker 的话题要开在机主设的 worker 频道（id {stream}，`WAND_WORKER_STREAM_ID`）里，但 Bot 在那里发不了消息（{error}）。"
    "什么都没做。只有机主能处理：确认这个频道还在、Bot 订阅了它；请把这句话告诉他。",
    "没有派出：worker 的话题要开在机主设的 worker 频道（id {stream}，`WAND_WORKER_STREAM_ID`）里，但 Bot 没有在听这个频道"
    "（在那里的话题里说话、`/stop` 它都收不到）。什么都没做。只有机主能处理：确认这个频道是私有频道、Bot 订阅了它，"
    "然后重启 Bot（Bot 只在启动时读一次自己订阅的频道）；请把这句话告诉他。",
    "派出它的话题在另一个频道：[打开「{topic}」]({link})。",
    "[「{topic}」]({link})（{details}）",
    "这台 Bot 没有留言板：`WAND_BOARD_STREAM_ID` 没有设置，或者那不是 Bot 已订阅的私有频道（每十分钟看一次）。",
    "在留言板的频道里开一个话题，就是一个留言板。",
    "请在一个具名话题中使用 Bot；空话题不会绑定会话（只有 `/help`、`/sessions`、`/usage`、`/account`、`/find`、`/language`、`/upgrade` 可在这里用）。",
    "该话题已绑定另一会话；被移动的会话仍绑定在原话题。",
})

_RESUME_ZH = f"「{NEW_CHAT[0]}」的「{RESUME[0]}」"
_RESUME_EN = f"“{RESUME[1]}” in “{NEW_CHAT[1]}”"

WHOLE: dict[str, tuple[str | None, str | None]] = {
    "已解除本话题与会话的绑定": ("本会话已经不再连着 CLI 的会话", None),
    "在任一具名话题发 `/attach {backend} {cli_id}` 可重新绑定": (
        f"机主可以在{_RESUME_ZH}里把它接回来（`{{cli_id}}`）",
        f"choose it under {_RESUME_EN} (`{{cli_id}}`; the owner's to do)"),
    "可在别的话题用 `/attach` 重新绑定": (
        f"机主可以在{_RESUME_ZH}里把它接回来",
        f"choose it under {_RESUME_EN} (the owner's to do)"),
    "该会话已绑定到话题「{current_topic}」。": ("这个 CLI 会话已经接在会话「{current_topic}」上。", None),
    "当前话题已绑定会话，用 `/status` 查看；要开新会话请新开话题。": (
        "当前会话已经接着一个 CLI 会话，用 `/status` 查看；要另开一个，请新建会话。", None),
    "当前话题未绑定会话。用 `/new <claude|codex|antigravity> [目录]` 新建，或 `/sessions <claude|codex|antigravity>` 后 "
    "`/attach <claude|codex|antigravity> <session-id>` 绑定已有会话；`/help` 查看全部命令。": (
        "当前会话还没有接上 CLI 的会话。用 `/new <claude|codex|antigravity> [目录]` 新建，或 `/sessions <claude|codex|antigravity>` 后 "
        "`/attach <claude|codex|antigravity> <session-id>` 接上已有的；`/help` 查看全部命令。", None),
    "话题「{topic}」已经绑定了会话，换个名字。": ("会话「{topic}」已经接着一个 CLI 会话，换个名字。", None),
    "话题「{topic}」已经有会话或有过一个 worker，换个名字（`--name`）。": (
        "名字「{topic}」已经有会话在用，或者有过一个 worker，换个名字（`--name`）。", None),
    "已分叉到新话题「{topic}」，新{what}也叫「{topic}」；本话题和原{what}都不变。": (
        "已分叉到新会话「{topic}」，那边的{what}也叫「{topic}」；这里和原{what}都不变。", None),
    "🍴 从话题「{source}」（会话「{name}」）分叉而来。这个话题跟分叉出的新{what}「{topic}」，原话题不受影响。": (
        "🍴 从会话「{source}」（CLI 会话「{name}」）分叉而来。这里接着分叉出的新{what}「{topic}」，原来那个会话不受影响。", None),
    "这个话题是会话「{asker}」派出的 worker：跑在机主给 worker 指定的账号上（最近一轮：`{account}`），只通过文件交接。"
    "任务说明 `{brief}`，报告 `{report}`。你可以像对别的会话一样在这里看进度、`/stop`、直接跟它说话。": (
        "这是会话「{asker}」派出的 worker：跑在机主给 worker 指定的账号上（最近一轮：`{account}`），只通过文件交接。"
        "任务说明 `{brief}`，报告 `{report}`。你可以像对别的会话一样在这里看进度、`/stop`、直接跟它说话。", None),
    "没有找到同时含 {quoted} 的消息（扫了本频道 {scanned} 条）。\n`/find` 只搜发出命令的这个频道，搜不到私信和别的频道。": (
        "没有找到同时含 {quoted} 的消息（扫了这台机器各个会话里的 {scanned} 条）。",
        "No message in this machine's chats contains {quoted} (scanned {scanned})."),
    "在本频道 {scanned} 条消息里找到 **{p2}** 条含 {quoted}": (
        "在这台机器各个会话的 {scanned} 条消息里找到 **{p2}** 条含 {quoted}", None),
    "原会话要接着用：新建一个话题，在那里发 `/attach claude {source_id}`。": (
        f"原会话要接着用：在{_RESUME_ZH}里选它（`{{source_id}}`，机主才能接）。",
        f"To carry on with the original session, choose it under {_RESUME_EN} (`{{source_id}}`; the owner's to do)."),
    "原线程要接着用：新建一个话题，在那里发 `/attach codex {source_id}`。": (
        f"原线程要接着用：在{_RESUME_ZH}里选它（`{{source_id}}`，机主才能接）。",
        f"To carry on with the original thread, choose it under {_RESUME_EN} (`{{source_id}}`; the owner's to do)."),
}

PHRASES_ZH: tuple[tuple[str, str], ...] = (
    ("在当前话题新建会话", "在当前会话里新开一个 CLI 会话"),
    ("把当前话题绑定到已有会话", "把当前会话接到已有的 CLI 会话上"),
    ("查看当前话题的会话与任务状态", "查看当前会话和它的任务状态"),
    ("`/fork [-N] [新话题名] [预览]`", "`/fork [-N] [预览]`"),
    ("带名字：支线开在这个新话题里、也叫这个名字，本话题不变；不带：本话题改跟支线（名字不变），原会话改名「原名 原始」，到别的话题 `/attach` 接回",
     f"本会话改跟支线（名字不变），原会话改名「原名 原始」，在{_RESUME_ZH}里接回；要把支线开成一个新会话，用会话菜单里的「{FORK[0]}」"),
    ("要接回去在另一个话题发 `/attach {backend} {old}`", f"要接回去，在{_RESUME_ZH}里选它（`{{old}}`，机主才能接）"),
    ("请新开一个会话（在新话题发 `/new antigravity [目录]`）", "请新建一个 Antigravity 会话"),
)
PHRASES_EN: tuple[tuple[str, str], ...] = (
    ("`/fork [-N] [new topic] [preview]`", "`/fork [-N] [preview]`"),
    ("With a name, the branch opens in a new topic of that name, and this topic doesn't change. Without one, this topic follows "
     "the branch and keeps its name, and the original is renamed “name (original)”. To carry on with the original, use `/attach` "
     "in another topic.",
     f"This chat follows the branch and keeps its name, and the original is renamed “name (original)”. To carry on with the "
     f"original, choose it under {_RESUME_EN}. To branch into a new chat instead, use “{FORK[1]}” in the chat's menu."),
    ("To go back to it, send `/attach {backend} {old}` in another topic.",
     f"To go back to it, choose it under {_RESUME_EN} (`{{old}}`; the owner's to do)."),
    ("so start a new one: send `/new antigravity [dir]` in a new topic.", "so start a new Antigravity chat."),
)

_WORDS_ZH = (("具名话题", "会话"), ("本频道", "这台机器的各个会话"), ("话题", "会话"))
_WORDS_EN = re.compile(r"\{[^{}]*\}|\btopic with a name\b|\bthis channel\b|\b[Tt]opics?\b")
_EN = {"topic with a name": "chat", "this channel": "this machine's chats",
       "topic": "chat", "topics": "chats", "Topic": "Chat", "Topics": "Chats"}


def _whole() -> dict[str, str]:
    from .i18n_en import EN

    found: dict[str, str] = {}
    for template, (chinese, english) in WHOLE.items():
        if chinese is not None:
            found[template] = chinese
        if english is not None and template in EN:
            found[EN[template]] = english
    return found


def _left() -> frozenset[str]:
    from .i18n_en import EN

    return LEFT | frozenset(EN[template] for template in LEFT if template in EN)


@functools.lru_cache(maxsize=None)
def _tables() -> tuple[dict[str, str], frozenset[str]]:
    return _whole(), _left()


@functools.lru_cache(maxsize=4096)
def rewrite(template: str) -> str:
    whole, left = _tables()
    if template in left:
        return template
    if template in whole:
        return whole[template]
    for old, new in PHRASES_ZH + PHRASES_EN:
        template = template.replace(old, new)
    for old, new in _WORDS_ZH:
        template = template.replace(old, new)
    return _WORDS_EN.sub(lambda found: _EN.get(found.group(0), found.group(0)), template)
