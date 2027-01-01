
from __future__ import annotations

from typing import Any

import mock_asks

MACHINE_ONE = "工作站"
MACHINE_TWO = "笔记本"

MAIN = "重构上传模块，拆成解析和落盘两层"
RELEASE = "2.4 发布前检查"
RELEASE_SAID = ("测试全过（212 项），变更记录写好了。打标签之前有两件事要你定：\n\n"
                "❓ 这一版直接打 2.4.0，还是先出 2.4.0-rc1？回复「2.4.0」或「rc1」\n\n"
                "❓ 迁移 0042 要重写订单表，大约 3 分钟。回复「随发布一起跑」或「今晚单独跑」")

FOOTER = ("模型 opus-5 · Effort high · 权限 auto · 思考 开 · 用时 6 分 12 秒 · 上下文 52k/167k（31%） · "
          "本轮估算 $0.84 · 账号 b · 回合 a41c")

ANSWER = "\n\n".join([
    "上限散在三处，我把它们收到一起，`upload.py` 只留入口：",
    "- `parse.py` 读请求，检查大小、类型和文件名；\n- `store.py` 只负责落盘，失败时按指数退避重试；\n"
    "- `handle_upload()` 的签名不变，调用方**一行都不用改**。",
    "新的入口是这样：",
    "```python\n"
    "def handle_upload(request: Request, store: Store) -> UploadResult:\n"
    "    \"\"\"Parse, check and store one upload.\"\"\"\n"
    "    part = parse_multipart(\n"
    "        request.headers,\n"
    "        request.body,\n"
    "        max_bytes=LIMITS.max_upload_bytes,\n"
    "    )\n"
    "    check_name(part.filename)\n"
    "    check_type(part.content_type, sniff(part.head))\n"
    "    owner = request.identity.user_id\n"
    "    return store.write(part.stream, name=part.filename, owner=owner)\n"
    "```",
    "| 文件 | 改动前 | 改动后 | 测试 |\n|:---|---:|---:|---:|\n| `upload.py` | 418 行 | 96 行 | 12 项 |\n"
    "| `parse.py` | – | 184 行 | 21 项 |\n| `store.py` | 240 行 | 131 行 | 14 项 |",
    "> 注意：`store.write` 不再吞掉 `OSError`，磁盘满的时候调用方会收到异常。",
    "下一步是把 `views.py` 里的检查也搬过来，要我在这一轮接着做吗？",
])

NOTICE = "**CLI 版本**\n\nClaude Code 已从 2.1.352 升到 2.1.353，下一轮开始用新版本。"


def answer(text: str) -> str:
    return f"{text}\n\n---\n\n*{FOOTER}*"


def seed(m: Any, store: Any) -> None:
    now = store.clock.now()
    minute, hour, day = 60.0, 3600.0, 86400.0
    store.machines[1]["name"] = MACHINE_ONE
    store.machines[2] = {"id": 2, "name": MACHINE_TWO, "away": False, "removed": False, "paths": "posix"}

    main = store.add_conv(MAIN, "claude", "/srv/projects/harbor-api", now - 1 * minute, busy=True)
    main["pinned"], main["pinned_ts"] = True, now - 2 * day
    store.add_message(main["id"], "me", "先读一遍上传的代码，告诉我大小上限是在哪里检查的。", now - 42 * minute, reactions=["check"])
    store.add_message(main["id"], "bot", answer("读完了。上传代码都在 `harbor/upload.py`，约 400 行；上限在三个地方各查了一次，"
                                                "数字还不一样。"), now - 40 * minute)
    store.add_message(main["id"], "me", "把它拆成解析和落盘两层，公开接口保持不变，跑一遍测试，最后列个改动前后的表。",
                      now - 21 * minute, reactions=["check"])
    store.add_message(main["id"], "bot", m.turn_card("Claude Code", 4, running=False), now - 20 * minute, kind="progress")
    store.add_message(main["id"], "bot", answer(ANSWER), now - 14 * minute)
    store.add_message(main["id"], "me", "接着做。顺便把 `views.py` 的单元测试补上。", now - 3 * minute, reactions=["eyes"])
    store.add_message(main["id"], "bot", m.turn_card("Claude Code", 3, running=True), now - 1 * minute, kind="progress")
    worker = store.add_conv("代码审查 · w1", "claude", "/srv/projects/harbor-api", now - 2 * minute, busy=True)
    worker["worker"] = {"of": main["id"], "number": 1, "state": "running"}

    release = store.add_conv(RELEASE, "claude", "/srv/projects/harbor-api", now - 9 * minute, unread=True)
    entries = [("工具", "Bash `pytest -q`"), ("工具", "Read `migrations/0042_orders_region.py`"),
               ("工具", "Edit `CHANGELOG.md`"), ("进度", RELEASE_SAID)]
    store.add_message(release["id"], "me", "发 2.4 之前：跑测试，检查迁移，写变更记录。", now - 13 * minute, reactions=["check"])
    store.add_message(release["id"], "bot", mock_asks.progress_text("Claude Code", entries, "a41c", running=False),
                      now - 12 * minute, kind="progress")
    items = [(text, f"进度第 {len(entries)} 条 · 14:21") for text in mock_asks._items(RELEASE_SAID)]
    store.add_message(release["id"], "bot", mock_asks.ask_text("Claude Code", items, "a41c"), release["last_ts"])

    nightly = store.add_conv("夜间同步 02:10 超时", "codex", "/srv/projects/night-jobs", now - 48 * minute, unread=True)
    store.add_message(nightly["id"], "bot", answer("02:10 的同步在等备份的锁，备份到 02:40 才放。"), nightly["last_ts"])
    store.add_conv("花园网站：加一个相册页", "claude", "/home/dev/work/garden-site", now - 3 * hour, machine=2)
    store.add_conv("第 51 周周报数据核对", "antigravity", "/srv/projects/weekly-report", now - 5 * hour)
    store.add_conv("把配置迁到 TOML", "claude", "/srv/projects/harbor-api", now - 1 * day - 2 * hour)
    store.add_conv("CSV 导出：补单元测试", "codex", "/srv/projects/export-tool", now - 2 * day)
    store.add_conv("照片按拍摄日期归档", "antigravity", "/home/dev/work/photo-sorter", now - 4 * day, machine=2)
    store.add_conv("README 英文版润色", "antigravity", "/srv/projects/docs-site", now - 6 * day)
    store.add_conv("图片压缩：质量 80 还是 90", "claude", "/srv/projects/media-lab", now - 13 * day)
    notices = store.add_conv("通知", None, None, now - 19 * day)
    store.add_message(notices["id"], "bot", NOTICE, notices["last_ts"])
    for conv in store.convs.values():
        if not any(message["conversation"] == conv["id"] for message in store.messages):
            store.add_message(conv["id"], "me", f"开始：{conv['title']}", conv["last_ts"] - 60, reactions=["check"])
            store.add_message(conv["id"], "bot", answer(f"好的，关于“{conv['title']}”，先从现状说起。"), conv["last_ts"])
