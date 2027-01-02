
from __future__ import annotations

import re
import time
from typing import Any

from zcb_console import cards as service_cards

ASK_FOOTER = "*在本话题直接回复：任务还在跑就交给它，已经结束就作为下一轮发给它。*"
TOOL = "工具"


def ask_text(label: str, items: list[tuple[str, str | None]], ref: str | None = None) -> str:
    blocks = [f"**❓ 待你处理 · {label}**（{len(items)} 件）"]
    for number, (text, where) in enumerate(items, 1):
        blocks.append(f"**{number}.** {text}" + (f"\n*（{where}）*" if where else ""))
    blocks.append(ASK_FOOTER + (f" *回合 {ref}*" if ref else ""))
    return "\n\n".join(blocks)


def tell_text(number: int, to: str, text: str, state: str = "waiting", machine: str = "") -> str:
    said = "等你同意"
    if state.startswith("sent "):
        said = "已发送 · " + state[len("sent "):]
    elif state.startswith("not_sent "):
        said = "没有发：" + state[len("not_sent "):]
    fence = "`" * max(3, max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)
    on = f"（机器「{machine}」）" if machine else ""
    card = f"**\U0001f4e8 第 {number} 条 · 转给「{to}」{on}**（{said}）\n\n{fence}\n{text}\n{fence}"
    if said == "等你同意":
        how = f"要发，请点这张卡片上的「发送」（打 `/tell ok {number}` 发不了）；" if machine else f"`/tell ok {number}` 发送，"
        card += f"\n\n{how}`/tell no {number}` 不发；24 小时内没有回复就不发。"
    return card


def pointer_text(count: int) -> str:
    return f"*❓ 「待你处理」已更新为下面那张（共 {count} 件）。*"


def progress_text(label: str, entries: list[tuple[str, str]], ref: str, *, running: bool = True,
                  meta: str | None = None) -> str:
    blocks = [f"**{label} · 本轮进度**"]
    if meta:
        blocks.append(f"*{meta}*")
    tools: list[tuple[int, str]] = []

    def fold() -> str:
        names: dict[str, int] = {}
        for _number, text in tools:
            name = text.split(" ", 1)[0]
            names[name] = names.get(name, 0) + 1
        title = "、".join(f"{name} {count}" for name, count in names.items())
        return (f"```spoiler \U0001f527 工具 ×{len(tools)}（{title}）\n"
                + "\n\n".join(f"**{number}.** {text}" for number, text in tools) + "\n```")

    for number, (kind, text) in enumerate(entries, 1):
        if kind == TOOL:
            tools.append((number, text))
            continue
        if tools:
            blocks.append(fold())
            tools = []
        blocks.append(f"**{number}. {kind}**\n{text}")
    if tools:
        blocks.append(fold())
        if running:
            blocks.append(f"*最近：* {tools[-1][1]}")
    if meta and entries:
        blocks.append(f"*{meta}*")
    closing = "任务仍在运行。" if running else "进度记录已结束，结果见后续消息。"
    blocks.append(f"*已记录 {len(entries)} 条事件。{closing} · 回合 {ref}*")
    return "\n\n".join(blocks)


def card_of(store: Any, message: dict) -> dict | None:
    if message["kind"] == "progress":
        return service_cards.parse_progress(message["content"])
    if message["kind"] == "tell":
        card = service_cards.parse_tell(message["content"])
        return {**card, "delivered": True} if card is not None and message.get("delivered") else card
    if message["kind"] != "ask":
        return None
    card = service_cards.parse_ask(message["content"])
    if card is None:
        return None
    said: dict[int, tuple[int, str]] = {}
    if card["ref"]:
        for other in store.messages:
            if other["conversation"] == message["conversation"] and other["kind"] == "progress":
                parsed = service_cards.parse_progress(other["content"])
                if parsed["ref"] == card["ref"]:
                    for entry in parsed["entries"]:
                        said[entry["n"]] = (other["id"], entry["text"])
    for item in card["items"]:
        where, text = said.get(item["entry"], (None, ""))
        if item.get("background") is None:
            item["background"] = service_cards.background(text) if text else None
        item["message"] = where
    return card


def stored(store: Any, message: dict) -> None:
    if message["from"] == "bot" and message["kind"] in ("", "ask", "ask_old", "tell"):
        message["kind"] = service_cards.ask_kind(message["content"])
    card = card_of(store, message) if message["from"] == "bot" else None
    if card is None:
        message.pop("card", None)
    else:
        message["card"] = card


def open_count(store: Any, conv_id: int) -> int:
    newest, answered = None, False
    for message in store.messages:
        if message["conversation"] != conv_id:
            continue
        if message["kind"] == "ask":
            newest, answered = message, False
        elif message["from"] == "me" and message["kind"] == "":
            answered = True
    return 0 if newest is None or answered else len(newest.get("card", {}).get("items", []))


def recount(store: Any, conv: dict) -> bool:
    count = open_count(store, conv["id"])
    moved = conv.get("asks_open", 0) != count
    conv["asks_open"] = count
    return moved


def follow(store: Any, message: dict) -> None:
    if message["kind"] != "progress":
        return
    asks = [m for m in store.messages if m["conversation"] == message["conversation"] and m["kind"] == "ask"]
    if not asks:
        return
    card = card_of(store, asks[-1])
    if card is not None and card != asks[-1].get("card"):
        asks[-1]["card"] = card
        store.publish("update", {"id": asks[-1]["id"], "conversation": asks[-1]["conversation"],
                                 "content": asks[-1]["content"], "edited": asks[-1]["edited"], "kind": "ask",
                                 "uploads": [], "card": card})


def install(store_class: Any) -> None:
    add_conv, add_message, post, edit, publish = (store_class.add_conv, store_class.add_message, store_class.post,
                                                  store_class.edit, store_class.publish)

    def add_conv_(self: Any, *args: Any, **kwargs: Any) -> dict:
        conv = add_conv(self, *args, **kwargs)
        conv.setdefault("asks_open", 0)
        return conv

    def add_message_(self: Any, conv: int, *args: Any, **kwargs: Any) -> dict:
        message = add_message(self, conv, *args, **kwargs)
        stored(self, message)
        if conv in self.convs:
            self.asks_moved = recount(self, self.convs[conv])
        return message

    def post_(self: Any, conv_id: int, *args: Any, **kwargs: Any) -> dict:
        with self.lock:
            conv = self.convs[conv_id]
            unread = conv["unread"]
            message = post(self, conv_id, *args, **kwargs)
            if self.asks_moved and conv["unread"] == unread:
                self.conv_changed(conv)
            follow(self, message)
            return message

    def edit_(self: Any, message: dict, content: str) -> None:
        with self.lock:
            message["content"] = content
            stored(self, message)
            edit(self, message, content)
            follow(self, message)
            if recount(self, self.convs[message["conversation"]]):
                self.conv_changed(self.convs[message["conversation"]])

    def publish_(self: Any, kind: str, data: dict) -> None:
        if kind in ("message", "update"):
            with self.lock:
                message = next((m for m in self.messages if m["id"] == data.get("id")), None)
            if message is not None:
                data = {key: value for key, value in data.items() if key != "card"}
                data["kind"] = message["kind"]
                if "card" in message:
                    data["card"] = message["card"]
        elif kind == "conversation":
            data = {"asks_open": 0, **data}
        publish(self, kind, data)

    store_class.add_conv, store_class.add_message, store_class.post = add_conv_, add_message_, post_
    store_class.edit, store_class.publish = edit_, publish_
    store_class.asks_moved = False


def _where(number: int, at: str) -> str:
    return f"进度第 {number} 条 · {at}"


ONE_SAID = (
    "测试全过（212 项）。迁移 `0042_add_region` 会给 `orders` 表加一列并回填：表里现在有 380 万行，回填大约要 6 分钟，"
    "这段时间里这张表的写入会变慢。\n\n"
    "变更说明按提交记录写好了，在 `CHANGELOG.md` 的 2.4.0 一节。\n\n"
    "❓ 迁移要不要放到今晚低峰再跑？回「今晚跑」或「现在跑」"
)

THREE_SAID_A = (
    "看完了导出模块，动手前有两件事要你定。\n\n"
    "现在的导出是一次把全表读进内存，10 万行以上就会超时。改成分批以后，文件格式有三种做法：CSV 最快；"
    "XLSX 能保留格式，但要多装一个库；两种都出，导出时间翻倍。\n\n"
    "❓ 导出格式用哪种？\n- 只出 CSV\n- 只出 XLSX\n- 两种都出\n\n"
    "另外，旧接口 `/export/all` 还有两个脚本在调用。\n\n"
    "❓ 旧接口要不要保留一个版本？回「保留」或「直接删」"
)
THREE_SAID_B = (
    "分批读取写好了，本地 50 万行用时 41 秒。\n\n"
    "❓ 定时任务里那一份要一起改吗？要改的话，请告诉我它在哪台机器上。"
)

LONG_SAID = (
    "登录回调偶发失败的原因找到了，不是网络，是我们自己的两处问题叠在一起。\n\n"
    "**现象**\n\n"
    "- 失败都发生在整点前后一分钟内；\n"
    "- 同一个用户重试一次就成功；\n"
    "- 日志里对应的是 `state mismatch`，不是超时。\n\n"
    "**原因**\n\n"
    "1. 回调校验用的 `state` 存在进程内存里，而服务有两个进程，请求落到另一个进程就对不上；\n"
    "2. 整点有一个定时任务会重启其中一个进程，重启后内存里的 `state` 全丢。\n\n"
    "平时两个进程轮流接请求，有一半的回调本来就会落到“另一个”进程上，但登录页和回调之间通常只隔一两秒，"
    "负载均衡的会话保持正好把它们送到同一个进程，所以看不出来；整点重启打破了会话保持，问题才露出来。\n\n"
    "我在本地用两个进程复现了：\n\n"
    "```text\n"
    "$ ./repro.sh --workers 2 --restart-at 5\n"
    "attempt 1  ok\n"
    "attempt 2  ok\n"
    "attempt 3  FAIL state mismatch (worker 2 has no state for 9f2c…)\n"
    "attempt 4  ok\n"
    "```\n\n"
    "两种修法：\n\n"
    "| 修法 | 改动 | 风险 |\n|:---|:---|:---|\n"
    "| 把 `state` 放进签名的 cookie | 约 40 行，不加依赖 | cookie 被禁用的浏览器登录不了（现在也一样） |\n"
    "| 把 `state` 放进 Redis | 约 25 行，多一个依赖 | Redis 挂了就全站登录不了 |\n\n"
    "我倾向第一种：不多依赖一个服务，而且回调本来就带着 cookie。\n\n"
    "❓ 用哪种修法？回「签名 cookie」或「放进 Redis」"
)

EIGHT_SAID = (
    "发布窗口我列了下周能用的八个时段，都避开了周三的大促和周五下午的封版。每个时段后面写了当时值班的人。\n\n"
    "❓ 2.4.0 放在哪个时段发布？\n"
    "- 周一 10:00–11:00（值班：小周）\n"
    "- 周一 15:00–16:00（值班：小周）\n"
    "- 周二 10:00–11:00（值班：阿宁）\n"
    "- 周二 22:00–23:00，夜间低峰，回滚最从容，但只有一个人值班（值班：阿宁）\n"
    "- 周四 10:00–11:00（值班：老贺）\n"
    "- 周四 15:00–16:00（值班：老贺）\n"
    "- 周五 10:00–11:00，离封版只有四小时（值班：老贺）\n"
    "- 都不合适，再往后排一周"
)

FIVE_SAID = (
    "年终清理我先只看不动，列出来的五类都要你点头才删。\n\n"
    "❓ 一年没人登录的 37 个测试账号，删吗？回「删」或「留着」\n\n"
    "❓ `tmp-` 开头的 12 个存储桶（合计 210 GB），删吗？回「删」或「留着」\n\n"
    "❓ 旧的 CI 缓存保留多久？\n- 30 天\n- 90 天\n- 全删\n\n"
    "❓ 归档分支 `release/2022.*` 要不要打成标签再删？回「打标签再删」或「不动」\n\n"
    "❓ 还有哪些你知道该清、但我没列出来的？直接写给我。"
)


def _conversation(store: Any, title: str, backend: str, cwd: str, *, busy: bool, minutes_ago: float) -> dict:
    conv = store.add_conv(title, backend, cwd, store.clock.now() - minutes_ago * 60, busy=busy, unread=True)
    conv["asks_open"] = 0
    return conv


def _turn(store: Any, conv: dict, label: str, asked: str, entries: list[tuple[str, str]], ref: str, at: str,
          items: list[tuple[str, int]], *, running: bool = True) -> dict:
    start = conv["last_ts"] - 240
    store.add_message(conv["id"], "me", asked, start, reactions=["eyes" if running else "check"])
    progress = store.add_message(conv["id"], "bot", progress_text(label, entries, ref, running=running,
                                 meta="模型 opus-5 · 权限 auto · 上下文 52k/167k（31%）"), start + 30, kind="progress")
    ask = store.add_message(conv["id"], "bot", ask_text(label, [(text, _where(number, at)) for text, number in items], ref),
                            conv["last_ts"])
    return {"conversation": conv["id"], "progress": progress["id"], "ask": ask["id"]}


def _items(said: str) -> list[str]:
    return service_cards.split_asked(said)[0]


def scene(store: Any, name: str) -> dict:
    if name == "one":
        conv = _conversation(store, "发版前检查", "claude", "/srv/projects/harbor-api", busy=True, minutes_ago=1)
        entries = [("状态", "已交给 Claude Code。"), (TOOL, "Bash `pytest -q`"),
                   (TOOL, "Read `migrations/0042_add_region.py`"), (TOOL, "Bash `git log v2.3.0..HEAD --oneline`"),
                   ("进度", ONE_SAID)]
        return _turn(store, conv, "Claude Code", "发 2.4.0 之前帮我过一遍：测试、迁移、变更说明。", entries, "c7d2",
                     "14:29", [(_items(ONE_SAID)[0], 5)])
    if name == "three":
        conv = _conversation(store, "订单导出改造", "codex", "/srv/projects/export-tool", busy=True, minutes_ago=2)
        entries = [("状态", "已交给 Codex。"), (TOOL, "Read `export_tool/dump.py`"), (TOOL, "Grep `/export/all`"),
                   ("进度", THREE_SAID_A), (TOOL, "Edit `export_tool/dump.py`"),
                   (TOOL, "Bash `python bench.py --rows 500000`"), ("进度", THREE_SAID_B)]
        first = _items(THREE_SAID_A)
        return _turn(store, conv, "Codex", "导出一到十万行就超时，改成分批的。", entries, "e19a", "14:28",
                     [(first[0], 4), (first[1], 4), (_items(THREE_SAID_B)[0], 7)])
    if name == "long":
        conv = _conversation(store, "排查登录回调", "claude", "/srv/projects/harbor-api", busy=True, minutes_ago=3)
        entries = [("状态", "已交给 Claude Code。"), (TOOL, "Grep `state mismatch` in `logs/`"),
                   (TOOL, "Read `harbor/auth/callback.py`"), (TOOL, "Bash `./repro.sh --workers 2 --restart-at 5`"),
                   ("进度", LONG_SAID)]
        return _turn(store, conv, "Claude Code", "登录回调偶尔失败，查一下原因。", entries, "4b0e", "14:27",
                     [(_items(LONG_SAID)[0], 5)])
    if name == "eight":
        conv = _conversation(store, "选发布窗口", "claude", "/srv/projects/harbor-api", busy=False, minutes_ago=4)
        entries = [("状态", "已交给 Claude Code。"), (TOOL, "Read `ops/calendar.md`"), ("进度", EIGHT_SAID)]
        return _turn(store, conv, "Claude Code", "下周哪天能发 2.4.0？", entries, "a8f1", "14:26",
                     [(_items(EIGHT_SAID)[0], 3)], running=False)
    if name == "five":
        conv = _conversation(store, "年终清理", "codex", "/srv/projects/night-jobs", busy=True, minutes_ago=5)
        entries = [("状态", "已交给 Codex。"), (TOOL, "Bash `./inventory.sh --dry-run`"), ("进度", FIVE_SAID)]
        return _turn(store, conv, "Codex", "年底了，看看有什么可以清掉的，先别动。", entries, "5d3c", "14:25",
                     [(item, 3) for item in _items(FIVE_SAID)])
    if name == "answered":
        conv = _conversation(store, "已经回答过的", "claude", "/srv/projects/sandbox", busy=False, minutes_ago=6)
        entries = [("状态", "已交给 Claude Code。"), ("进度", "目录是空的。\n\n❓ 要不要先建一个 `README.md`？回「建」或「不用」")]
        made = _turn(store, conv, "Claude Code", "看看这个目录。", entries, "77aa", "14:20",
                     [("❓ 要不要先建一个 `README.md`？回「建」或「不用」", 2)], running=False)
        conv["last_ts"] += 30
        made["answer"] = store.add_message(conv["id"], "me", "建", conv["last_ts"], reactions=["check"])["id"]
        conv["unread"] = False
        return made
    if name == "far":
        conv = _conversation(store, "很长的一轮", "claude", "/srv/projects/media-lab", busy=True, minutes_ago=7)
        said = "先把 120 张图过一遍。\n\n❓ 压缩质量用 80 还是 90？回「80」或「90」"
        start = conv["last_ts"] - 900
        store.add_message(conv["id"], "me", "把图片都压一遍。", start, reactions=["eyes"])
        progress = store.add_message(conv["id"], "bot", progress_text("Claude Code", [("状态", "已交给 Claude Code。"), ("进度", said)],
                                                                    "9e41"), start + 20, kind="progress")
        for number in range(1, 61):
            store.add_message(conv["id"], "bot", f"第 {number} 张处理完了：`photo-{number:03d}.jpg`，小了 {30 + number % 40}%。",
                              start + 30 + number * 10)
        ask = store.add_message(conv["id"], "bot", ask_text("Claude Code", [(_items(said)[0], _where(2, "14:14"))], "9e41"),
                                conv["last_ts"])
        return {"conversation": conv["id"], "progress": progress["id"], "ask": ask["id"]}
    if name == "buried":
        conv = _conversation(store, "卡片在很上面", "codex", "/srv/projects/night-jobs", busy=True, minutes_ago=8)
        start = conv["last_ts"] - 900
        store.add_message(conv["id"], "me", "把夜间任务挨个跑一遍。", start, reactions=["eyes"])
        ask = store.add_message(conv["id"], "bot", ask_text("Codex", [("❓ 失败的任务要不要自动重试？回「重试」或「不重试」", "14:13")], "2c6b"),
                                start + 20)
        for number in range(1, 61):
            store.add_message(conv["id"], "bot", f"第 {number} 个任务跑完了，用时 {20 + number % 7} 秒。", start + 30 + number * 10)
        return {"conversation": conv["id"], "ask": ask["id"]}
    raise KeyError(name)


SCENES = ("one", "three", "long", "eight", "five", "answered", "far", "buried")


TELL_TO = "前端联调"
TELL_SAID = "接口改好了：`/api/v2/orders` 多了 `region` 字段。\n\n请你那边：\n1. 下单页带上地区\n2. 列表按地区筛选"


def tell_scene(store: Any) -> dict:
    conv = _conversation(store, "后端接口", "claude", "/srv/projects/harbor-api", busy=False, minutes_ago=1)
    start = conv["last_ts"] - 120
    store.add_message(conv["id"], "me", "改完接口告诉前端那边。", start, reactions=["check"])
    store.add_message(conv["id"], "bot", "接口改好了，测试都过了。我请 Bot 把改动转给「前端联调」。", start + 60)
    card = store.add_message(conv["id"], "bot", tell_text(3, TELL_TO, TELL_SAID), conv["last_ts"])
    return {"conversation": conv["id"], "tell": card["id"]}


def tell_press(store: Any, conv_id: int, line: str) -> bool:
    words = line.split()
    if len(words) < 5 or not words[4].startswith("@"):
        return True
    card = next((m for m in store.messages if m["id"] == int(words[4][1:])), None)
    return card is not None and card["conversation"] == conv_id and card["kind"] == "tell"


def tell_deliver(store: Any, conv_id: int, line: str) -> None:
    words = line.split()
    for message in store.messages:
        card = message.get("card") if message["conversation"] == conv_id and message["kind"] == "tell" else None
        if card and "machine" in card and words[2:3] == ["ok"] and words[4:5] == [f"@{message['id']}"]:
            message["delivered"] = True
            message["card"] = card_of(store, message)
            store.publish("update", {key: message[key] for key in ("id", "conversation", "content", "edited", "kind", "card")})


def tell_decide(store: Any, conv_id: int, line: str) -> None:
    words = line.split()
    if len(words) < 4 or words[2] not in ("ok", "no"):
        return
    number = int(words[3])
    for message in store.messages:
        card = message.get("card") if message["conversation"] == conv_id and message["kind"] == "tell" else None
        if card and card["number"] == number and card["state"] == "waiting":
            at = time.strftime("%H:%M", time.localtime(store.clock.now()))
            state = "sent " + at if words[2] == "ok" else "not_sent 你选了不发"
            store.edit(message, tell_text(number, card["to"], card["text"], state, card.get("machine", "")))


def route(store: Any, data: dict) -> dict:
    if "ask" in data:
        ask = data["ask"]
        return {"content": ask_text(str(ask.get("label", "Claude Code")),
                                    [(str(text), where) for text, where in ask.get("items", [])], ask.get("ref"))}
    if "pointer" in data:
        return {"content": pointer_text(int(data["pointer"]))}
    if "progress" in data:
        progress = data["progress"]
        return {"content": progress_text(str(progress.get("label", "Claude Code")),
                                         [(str(kind), str(text)) for kind, text in progress.get("entries", [])],
                                         str(progress.get("ref", "0000")), running=bool(progress.get("running", True)))}
    names = SCENES if data.get("scene") == "all" else (str(data.get("scene")),)
    made = {}
    with store.lock:
        for name in names:
            made[name] = tell_scene(store) if name == "tell" else scene(store, name)
            conv = store.convs[made[name]["conversation"]]
            recount(store, conv)
            store.conv_changed(conv)
    return {"scenes": made}
