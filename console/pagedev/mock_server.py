"""A development mock of the console's page API (its routes under /c/ and /auth/), standard library only.

Serves the real page from ../zcb_console/static with the response headers the service sends, so that a
Content-Security-Policy violation shows up while developing, and implements the first step's routes in memory.
Nothing is written to disk. Everything in it is made up: the person, the conversations, the directories, the
commands. It repeats the service's shapes by hand: where it and the real service disagree, the service is right.

    python -I console/pagedev/mock_server.py [--port 0] [--step 1.2] [--ping 20] [--now EPOCH] [--language en]

Prints one line "PORT <n>" once it listens on 127.0.0.1. There is no login: everybody is the same person, until
the 401 knob is turned. /auth/ is a stub page.

The canned Bot does what the real one was seen to do (console/together/page_e2e.cjs runs the page against it): after
a send it marks the message (hourglass, then eyes, each swap passing through no mark at all; the conversation is
busy), posts a progress card (kind "progress") and edits it several times (from its first edit on with the line of
model and context, under the header and again above the closing line), then closes the card, marks the message
done (check), posts the answer, and the conversation is idle. A `conversation` event goes out when `busy` or
`unread` changed, not with every message. A message sent while it works is marked as read into the turn (book). A
conversation made with POST /c/new has no commands (`source: "none"`) until its first turn has ended: a CLI reports
its commands with a session's first turn, and the real Bot has none before. What it
answers depends on the text: "样例" -> a long answer with code, a table, maths, a spoiler and a diff inside a
spoiler; "xss" -> hostile Markdown; anything else -> a short echo. POST /c/stop ends the script: the Bot says at
once that it sent the interrupt, the card is closed, the message marked stopped, and the Bot says that the turn
was interrupted. Not copied from the real Bot: the answer's own frame (its "📬 回复「…」" line and the line of model,
time and cost under it), and the 1.5 s the real service waits before it says that a conversation is idle.

--now: the mock's clock starts at that epoch second and runs on from there (the browser tests pin the page's
clock to the same moment); without it, the real time.

Development-only routes (not the service's; POST with X-ZCB: 1, JSON in and out):
    POST /__mock/set {step?, login_gone?, bot_away?, refuse_stream?, member?, slow_sessions?, fresh?, verify?, language?}
                          seed: "readme" starts the mock over (as /__mock/reset) with the English seed of
                          mock_readme.py (the public README's pictures; its own person, machines and
                          conversations) instead of the usual one, before the other knobs of the same call;
                          "design": the seed of mock_design.py (the pictures of the page's design), the same way;
                          readme_answer: (readme seed only) its turn at work ends, mock_readme.py says how
                          language: "zh" or "en", GET /c/me's `app.language` (null: absent, as a service before
                          the setting; --language sets it at the start), and the language the canned Bot's turn
                          (its card, its answer, its "interrupted") is written in; what is seeded stays Chinese
                          member: the person is a member, not the owner (GET /c/me, the buttons, typed commands
                          of the Bot's);
                          slow_sessions: the next first page of GET /c/sessions is empty with `has_more` (the Bot
                          is still reading records);
                          fresh: whether a TOTP code was given in the last five minutes (a row marked `fresh`
                          answers 403 REVERIFY without); verify: how POST /auth/verify answers a code: "ok" (the
                          default: 123456 is the right code, any other is 403 BAD_CODE), "locked" (429) or "gone"
                          (401: the session ended at its fifth wrong code)
                          step: seconds between the Bot's steps; login_gone: every /c/ route answers 401 LOGIN;
                          bot_away: the Bot is not connected, as the service says it:
                          GET /c/me says `bot.connected: false`, a `bot` event goes to every stream when the knob
                          changes, the routes through the link answer 502 BOT_AWAY, and what is posted for the Bot
                          is stored and answered with `bot_away: true`; turned off again, the Bot reads what
                          waited; refuse_stream: /c/events answers 503 (and the open streams are closed) until it
                          is turned off again
                          uploads (the service's routes and codes): upload_chunk: the part
                          size POST /c/upload/start asks for (the service's 256 KiB by default); upload_delay:
                          seconds every upload request waits before it is answered (to see the progress, or to
                          take a file off meanwhile); fail_parts: how many of the next parts break (their bytes
                          are thrown away and the answer is 500); upload_refuse: the next uploads are refused
                          with that status (507: the storage is full; 0: not any more); max_upload_bytes: the
                          largest file (GET /c/me's limit; a larger one is 413); me_cut: the next this many GET /c/me
                          answer 200 with a body cut off (the service stopping while it answered)
                          usage_pending: how many of the next answers of GET /c/usage say `pending` (the Bot is
                          still reading; the text is the reading before, or none)
                          session_days: in how many days this device's session ends, as GET /auth/state says it
                          (`session_ends`; a correct code on POST /auth/verify makes it 90); null: the state does
                          not say (a login module from before the field); device_age_days: how long ago the
                          device was enrolled (`created` of the current device in GET /auth/state)
    POST /__mock/drop     close every open event stream once (the page reconnects)
    POST /__mock/say {conversation, content, kind?, files?}    post a message of the Bot; answers {"id"}; files:
                          those of its turn, [{name?, path?}], as the Bot names them beside an answer
    POST /__mock/edit {id, content}                    edit a message of the Bot
    POST /__mock/react {id, reactions}                 set the marks on a message
    POST /__mock/conversation {id, title?, busy?, unread?, archived?, bound?, line?}
                          change a conversation, send its event; `bound` (whether the Bot has a session for it)
                          and `line` (its creation line; null: made before lines were kept) are the mock's own
                          and send none
    POST /__mock/buttons {custom: [...]}               the owner's own buttons (buttons.json), as
                          [{label, text, confirm?, backends?}]
    POST /__mock/absent {dirs: [...]}                  the directories that do not exist on the mock's machine: a
                          session there cannot be made (the Bot says so, and the conversation stays unbound)
    POST /__mock/device {name}                         a device was enrolled for the person: the `device` event
    POST /__mock/file {name, text?, size?, made?}      a file of the Bot's (its upload, with `text` as its
                          content, `size` bytes of filler, or a real one of the kind `made`, mock_files.py;
                          `pages` for a PDF); answers
                          its view, whose `url` a message can link
    POST /__mock/release {installed?, repo?, previous?, release?, refuse?, down?, new_build?, slow?, lose?,
                          version_slow?}
                          a new version from the page: what GET /c/version answers
                          (`installed`, `repo` as the Bot's answer, `previous`); `release`: null, or fields merged
                          into the current release (a state set by a test: asked -> running -> done ...; while it
                          is asked or running `repo` is {"state": "busy"}); `refuse`: {status, code, error} for the
                          next POST /c/release; `down`: the service is away (every route but /__mock/ answers
                          nginx's 502, the event streams are closed); `new_build`: the files are a new version's
                          (index.html's root element carries data-build="new", config.js sets
                          globalThis.__mockBuild, sw.js differs by a comment). POST /c/release {commit, code} takes
                          a commit the mock handed out as `repo.head` or `previous`, with the code in the same
                          request (123456; checked after every other refusal, as `verify` says: 403 REVERIFY for a
                          wrong one, 429 locked, 401 gone), as the service does; `slow`: seconds it takes, after
                          it took the release, before it answers (a post on its way); `lose`: the next POST
                          /c/release that takes the release is answered nginx's 502 (its answer lost);
                          `version_slow`: seconds GET /c/version waits after it read the release, before it answers
                          (as the service waits on the Bot: an answer on its way while a post is made)
    POST /__mock/machine {id, name?, away?, removed?, paths?}
                          several machines: machine 1 (本机) is there from the start; another
                          id (2 to 9) adds a machine of that name (`paths`: "posix", the default, or "windows"),
                          or changes one: a new one, a new name or `removed` sends the `machines` event (the list
                          as in GET /c/me), `away` sends the `bot` event {machine, connected} (machine 1's `away`
                          is the `bot_away` knob). A machine elsewhere offers its own made-up roots, directories and
                          sessions (a windows one with drive paths); `machine=ID` on GET /c/choices, /c/dirs,
                          /c/sessions, /c/usage and `machine` on POST /c/new, /c/attach name it (absent: 1), an
                          unknown one is 404 NOT_FOUND, a removed one 409 MACHINE_REMOVED; a conversation's routes
                          go to its machine, POST /c/send, /c/action, /c/retry and /c/fork into one of a removed
                          machine are 409 MACHINE_REMOVED, and what asks its Bot (info, commands, history) too
                          A board is made with the service's own POST /c/board/new; what
                          an agent posts there is /__mock/say with `kind` "board" and the content as the service
                          hands it over: the machine's name in front, then the author's line. None is seeded: the
                          page of a service without boards is what every other suite sees.
    POST /__mock/reset    everything back to the start (the knobs too)
    GET  /__mock/state    counters: {"commands": times /c/commands was asked, "read": [...], "sent": [...],
                          "stops": [...], "me": times /c/me was asked, "stream_opens": event streams opened so far,
                          "retries": [...], "info": times /c/info was asked, "actions": the lines POST /c/action
                          posted, "codes": the codes POST /auth/verify was given, "sessions": what GET
                          /c/sessions was asked, "new": the bodies of POST /c/new, "streams": open event streams,
                          "uploads": [{name, size, route: "whole" | "parts", parts}] as they finished,
                          "upload_cancels": how many unfinished uploads the page had dropped, "parts_broken": parts
                          that broke on purpose, "sent_uploads": the `uploads` of each POST /c/send that had any,
                          "history": what GET /c/history was asked ({conversation, before}), "usage": times GET
                          /c/usage was asked, "auth_state": times GET /auth/state was asked, "version": times GET
                          /c/version was asked, "releases": the commits POST /c/release took, "release_codes": the
                          codes POST /c/release was given}
"""

from __future__ import annotations

import argparse
import json
import posixpath
import queue
import re
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

STATIC = (Path(__file__).resolve().parent.parent / "zcb_console" / "static").resolve()

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from zcb_console import actions as service_actions
from zcb_console import cards as service_cards
from zcb_console import texts as service_texts
from zcb_console import uploads as service_uploads
from zcb_console import search as service_search
from zcb_console.chat import MAX_PINNED
from zcb_console.errors import Refused
from zcb_console.server import named_in

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mock_asks
import mock_design
import mock_files
import mock_readme

CSP = ("default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; style-src 'self'; "
       "script-src 'self'; connect-src 'self'; frame-src 'none'; object-src 'none'; frame-ancestors 'none'; "
       "base-uri 'none'; form-action 'self'")

BACKENDS = {"claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity"}
WORKSPACE_ROOT = "/srv/projects/"
ABSENT = "/srv/projects/not-there-yet"
MAX_MESSAGE_CHARS = 20000
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_BODY = 256 * 1024
TITLE_MAX = 60
REL_INSTALLED = "3f2a9c1e" + "0" * 32
REL_HEAD = "9e8d7c6b" + "1" * 32
REL_PREVIOUS = "1a2b3c4d" + "2" * 32
REL_COMMITS = [
    {"id": REL_HEAD, "subject": "页面：版本一行可以发布新版本", "when": 0},
    {"id": "7d6c5b4a" + "3" * 32, "subject": "<img src=x onerror=alert(1)> **不是** Markdown", "when": 0},
    {"id": "5c4b3a29" + "4" * 32, "subject": "服务：读根的状态文件", "when": 0},
]
RELEASE_OFFER_SECONDS = 15 * 60
NOTICES_TEXT = "这里是 Bot 的通知（版本变化、登录到期之类），不是会话，不能在这里发消息或操作"

CHOICES = {
    "backends": [
        {"id": "claude", "models": [
            {"id": "opus-5", "label": "Opus 5", "efforts": ["low", "medium", "high", "xhigh"]},
            {"id": "sonnet-5", "label": "Sonnet 5", "efforts": ["low", "medium", "high"]},
            {"id": "haiku-5", "label": "Haiku 5", "efforts": []},
        ]},
        {"id": "codex", "models": [
            {"id": "gpt-6-codex", "label": "GPT-6 Codex", "efforts": ["minimal", "low", "medium", "high"]},
        ]},
        {"id": "antigravity", "models": []},
    ],
    "workspace_roots": ["/srv/projects"],
    "recent_dirs": ["/srv/projects/harbor-api", "/srv/projects/night-jobs", "/srv/projects/weekly-report",
                    "/srv/projects/a-directory-with-quite-a-long-name/packages/console-page", "/srv/projects/sandbox"],
}

DIR_TREE = {
    "/srv/projects": ["a-directory-with-quite-a-long-name", "archive-2025", "docs-site", "export-tool", "harbor-api",
                      "media-lab", "night-jobs", "sandbox", "weekly-report", ".shared"],
    "/srv/projects/harbor-api": ["deploy", "harbor", "migrations", "tests", ".github"],
    "/srv/projects/harbor-api/harbor": ["auth", "upload", "store"],
    "/srv/projects/a-directory-with-quite-a-long-name": ["packages"],
    "/srv/projects/a-directory-with-quite-a-long-name/packages": ["console-page", "console-service"],
}


MACHINE_REMOVED_TEXT = "这台机器已经移除"
BOARD_TEXT = service_texts.BOARD
OTHER_CHOICES = {
    "posix": {"workspace_roots": ["/home/dev/work"], "recent_dirs": ["/home/dev/work/garden-site", "/home/dev/work/photo-sorter"]},
    "windows": {"workspace_roots": ["D:\\Work"], "recent_dirs": ["D:\\Work\\ledger-app"]},
}
OTHER_TREE = {
    "posix": {"/home/dev/work": ["garden-site", "photo-sorter", "scripts"], "/home/dev/work/garden-site": ["src", "public"]},
    "windows": {"D:\\Work": ["ledger-app", "printer-tools"], "D:\\Work\\ledger-app": ["src", "tests"]},
}
OTHER_SESSIONS = {
    "posix": [("claude", "0b1c2d3e-0001-4000-8000-00000000b001", "花园网站改版", "/home/dev/work/garden-site", 0.4)],
    "windows": [("codex", "0c1d2e3f-0001-4000-8000-00000000c001", "账本导出 Excel", "D:\\Work\\ledger-app", 1.5)],
}


def windows_dir(path: str) -> str | None:
    if not re.fullmatch(r"[A-Za-z]:[\\/].*", path or ""):
        return None
    parts = [p for p in re.split(r"[\\/]+", path[3:]) if p not in ("", ".")]
    if ".." in parts:
        return None
    return path[0].upper() + ":\\" + "\\".join(parts)


def dir_exists(path: str) -> bool:
    if path in DIR_TREE:
        return True
    parent, _, name = path.rpartition("/")
    return name in DIR_TREE.get(parent or "/", [])


SESSIONS = [
    ("claude", "0a1b2c3d-0001-4000-8000-00000000a001", "终端里开的：调试登录回调", "/srv/projects/harbor-api", 0.2, None),
    ("codex", "0a1b2c3d-0002-4000-8000-00000000a002", "排查夜间任务超时", "/srv/projects/night-jobs", 0.3, 2),
    ("claude", "0a1b2c3d-0003-4000-8000-00000000a003", "重构上传模块", "/srv/projects/harbor-api", 0.5, 1),
    ("antigravity", "0a1b2c3d-0004-4000-8000-00000000a004", "IDE 里的会话：整理周报模板", None, 1.0, None),
    ("codex", "0a1b2c3d-0005-4000-8000-00000000a005", "给 CSV 导出加单元测试", "/srv/projects/export-tool", 2.0, None),
    ("claude", "0a1b2c3d-0006-4000-8000-00000000a006", "", "/srv/projects/sandbox", 3.0, None),
    ("claude", "0a1b2c3d-0007-4000-8000-00000000a007",
     "一个标题特别特别长的会话，长到一行肯定放不下，用来看列表里怎么截断，也看接上以后标题会不会超过六十个字的上限所以再多写一点", "/srv/projects/media-lab", 5.0, None),
    ("codex", "0a1b2c3d-0008-4000-8000-00000000a008", "别人会话占着的那个", "/srv/projects/night-jobs", 6.0, 0),
] + [("claude", f"0a1b2c3d-00{n:02d}-4000-8000-00000000a0{n:02d}", f"更早的会话 {n}", "/srv/projects/archive-2025", 20.0 + n, None)
     for n in range(10, 45)]

COMMANDS = {
    "claude": ("cli", [
        ("config", "打开设置，可以直接给一项赋值", "[键=值]"),
        ("cost", "这个会话花了多少", ""),
        ("clear", "清空对话，从头开始", ""),
        ("code-review", "审查当前改动", "[PR 号或分支]"),
        ("init", "为这个项目写一份 CLAUDE.md", ""),
        ("memory", "编辑记忆文件", ""),
        ("mcp", "看已经接上的 MCP 服务", "[list]"),
        ("release-notes", "看这个版本改了什么", ""),
        ("security-review", "对待提交的改动做安全审查", ""),
        ("reconfig-notes", "一个名字里带 config 的自定义命令", "<文件>"),
        ("statusline", "设置状态栏", ""),
        ("todos", "列出当前的任务清单", ""),
    ]),
    "codex": ("table", [
        ("compact", "压缩上下文", ""),
        ("review", "审查当前改动", "[说明]"),
        ("diff", "看这一轮改了什么", ""),
    ]),
    "antigravity": ("cli", [
        ("plan", "先写计划，不动文件", "<要做的事>"),
        ("tools", "列出可用的工具", ""),
        ("undo", "撤销上一步改动", ""),
    ]),
}


def is_bots_command(name: str) -> bool:
    return name in service_actions.ACTIONS or name in service_actions.NO_ROW


def message_view(message: dict) -> dict:
    view = dict(message)
    if message["kind"] == "progress":
        view["card"] = service_cards.parse_progress(message["content"])
    return view


RECORD_TURNS = {1: 45, 3: 3}
ATTACHED_TURNS = 12


def record_turn(n: int) -> dict:
    turn = {"ts": None, "user": f"记录里的第 {n} 问：`store.py` 的第 {n * 7} 行为什么要加锁？",
            "answer": f"记录里的第 {n} 答：因为清理和写盘会同时动同一个目录。\n\n- 先拿锁；\n- 再写；\n- 写完放锁。"}
    if n % 10 == 3:
        turn["answer"] = "这一轮改了入口：\n\n```python\ndef handle(request):\n    return store.write(request.body)\n```"
    if n == 40:
        turn["answer"] = ("很长的一段输出，" * 40) + "…"
        turn["cut"] = True
    if n == 44:
        turn["user"] = "<img src=x onerror=\"window.__xss=21\"> 记录里的坏内容"
        turn["answer"] = "<script>window.__xss=22</script> [点我](javascript:window.__xss=23)"
    return turn


USAGE_TEXT = "\n".join([
    "**订阅用量**（现在读到的）",
    "",
    "| 账号 | 5 小时窗口 | 每周窗口 | 重置 |",
    "|---|---:|---:|---|",
    "| Claude a | 41% | 63% | 今天 18:00 |",
    "| Claude b | 3% | 12% | 明天 02:00 |",
    "| Codex | 27% | 35% | 周四 |",
    "| Antigravity | 8% | 20% | 周一 |",
    "",
    "*上下文较大的会话在窗口重置后第一次回答会慢一些。*",
])


class Clock:

    def __init__(self, start: float | None) -> None:
        self.start = start
        self.origin = time.monotonic()

    def now(self) -> float:
        if self.start is None:
            return time.time()
        return self.start + (time.monotonic() - self.origin)


RICH_ANSWER = "\n\n".join([
    "## 上传模块的重构方案",
    "先说结论：把 `upload.py` 拆成三层，**解析**、**校验**、**落盘**，各自能单独测。改动不大，但要分三步合入，"
    "每一步都保持旧接口可用，这样线上不用停。",
    "### 1. 现状",
    "| 文件 | 行数 | 职责 | 问题 |\n|:---|---:|:---|:---|\n"
    "| `upload.py` | 612 | 解析、校验、落盘全在一起 | 改一处要跑全部测试 |\n"
    "| `limits.py` | 88 | 大小与类型上限 | 上限散落在三处，改的时候容易漏 |\n"
    "| `store.py` | 240 | 写盘与清理 | 清理和写盘抢同一把锁 |",
    "### 2. 新的入口",
    "```python\n"
    "def handle_upload(request: Request, store: Store) -> UploadResult:\n"
    "    \"\"\"Parse, check and store one upload; raises UploadError with a message for the person.\"\"\"\n"
    "    part = parse_multipart(request.headers, request.body, max_bytes=LIMITS.max_upload_bytes)\n"
    "    check_name(part.filename)\n"
    "    check_type(part.content_type, sniff(part.head))\n"
    "    return store.write(part.stream, name=part.filename, owner=request.identity.user_id)\n"
    "```",
    "写盘失败时按指数退避重试，第 $n$ 次等待 $t_n = \\min(t_{\\max},\\, t_0 \\cdot 2^{n})$，总等待上限是：",
    "$$\nT = \\sum_{n=0}^{N-1} \\min\\left(t_{\\max},\\, t_0 \\cdot 2^{n}\\right)\n$$",
    "取 $t_0 = 0.5$ 秒、$t_{\\max} = 8$ 秒、$N = 6$ 时，$T = 23.5$ 秒，比现在固定重试 3 次、每次 10 秒要短。",
    "### 3. 测试和改动",
    "````spoiler 测试输出（38 项通过）\n"
    "```text\n"
    "tests/test_parse.py ............                                   [ 31%]\n"
    "tests/test_check.py ..............                                 [ 68%]\n"
    "tests/test_store.py ............                                   [100%]\n"
    "\n"
    "38 passed in 2.41s\n"
    "```\n"
    "其中 `test_store.py` 新增了磁盘满和中途断开两种情形。\n"
    "````",
    "````spoiler 改动内容（14 行）\n"
    "```diff\n"
    "--- a/harbor/upload.py\n"
    "+++ b/harbor/upload.py\n"
    "@@ -41,9 +41,10 @@ def handle_upload(request, store):\n"
    "-    raw = request.body\n"
    "-    name, data = _split(raw)\n"
    "-    if len(data) > 50 * 1024 * 1024:\n"
    "-        raise UploadError(\"too large\")\n"
    "+    part = parse_multipart(request.headers, request.body, max_bytes=LIMITS.max_upload_bytes)\n"
    "+    check_name(part.filename)\n"
    "+    check_type(part.content_type, sniff(part.head))\n"
    "     return store.write(part.stream, name=part.filename, owner=request.identity.user_id)\n"
    "```\n"
    "````",
    "> 注意：`store.write` 现在不再吞掉 `OSError`，调用方要自己处理磁盘满的情况。",
    "接下来的顺序：",
    "1. 先合入解析层，旧的 `_split` 留一个版本；\n2. 再迁移校验，把三处上限收到 `limits.py`；\n"
    "3. 最后换掉落盘，并删除旧的 `save_file`。",
    "更细的取舍写在[设计笔记](https://example.test/notes/upload-split)里。",
])

XSS_SAMPLE = "\n\n".join([
    "恶意内容测试：",
    "<img src=x onerror=\"window.__xss=1\">",
    "<script>window.__xss=2</script>",
    "[点我](javascript:window.__xss=3)",
    "<svg onload=\"window.__xss=4\"></svg>",
    "<iframe src=\"https://example.test/\"></iframe>",
    "[数据链接](data:text/html,<script>window.__xss=5</script>)",
    "<p style=\"color:red\" onclick=\"window.__xss=6\">带样式和事件的段落</p>",
    "```spoiler <img src=x onerror=\"window.__xss=7\">标题\n内容 <b onmouseover=\"window.__xss=8\">粗体</b>\n```",
    "![外站图片](https://example.test/tracker.png)",
    "[相对链接](/c/stop) 和 [协议相对](//example.test/x) 和 [登录页](/auth/)",
    "<a href=\"https://example.test\" target=\"_self\">原始 a 标签</a>",
    "危险的式子：$\\href{javascript:window.__xss=9}{点}$ 和 $\\url{https://example.test/}$",
    "正常的链接还能用：[示例网站](https://example.test/page)",
])


def card(label: str, entries: list[tuple[str, str]], *, running: bool, tasks: list[tuple[str, str]] | None = None,
         thinking: int | None = None, footer: str | None = None, meta: str | None = None, english: bool = False) -> str:
    w = CARD_EN if english else CARD_ZH
    blocks = [w["head"].format(label=label)]
    if meta:
        blocks.append(f"*{meta}*")
    tools: list[tuple[int, str]] = []

    def fold() -> str:
        counts: dict[str, int] = {}
        for _number, text in tools:
            name = text.split(" ", 1)[0]
            counts[name] = counts.get(name, 0) + 1
        names = w["comma"].join(f"{name} {count}" for name, count in counts.items())
        lines = "\n\n".join(f"**{number}.** {text}" for number, text in tools)
        return "```spoiler " + w["tools"].format(count=len(tools), names=names) + f"\n{lines}\n```"

    for number, (kind, text) in enumerate(entries, 1):
        if kind == "工具":
            tools.append((number, text))
            continue
        if tools:
            blocks.append(fold())
            tools = []
        blocks.append(f"**{number}. {w.get(kind, kind)}**\n{text}")
    if tools:
        blocks.append(fold())
        if running:
            blocks.append(w["latest"].format(text=tools[-1][1]))
    if running and thinking is not None:
        blocks.append(w["thinking"].format(tokens=f"{thinking:,}"))
    if tasks is not None:
        icons = {"completed": "✅", "in_progress": "🔄", "pending": "⬜"}
        lines = [w["tasks"]]
        for status, text in tasks:
            lines.append(f"{icons[status]} " + (f"~~{text}~~" if status == "completed" else text))
        blocks.append("\n".join(lines))
    if meta and (entries or tasks is not None):
        blocks.append(f"*{meta}*")
    closing = footer or (w["running"] if running else w["closed"])
    blocks.append("*" + w["recorded"].format(total=len(entries), footer=closing) + w["turn"].format(ref="a41c") + "*")
    return "\n\n".join(blocks)


CARD_ZH = {"head": "**{label} · 本轮进度**", "comma": "、", "tools": "🔧 工具 ×{count}（{names}）",
           "latest": "*最近：* {text}", "thinking": "*思考中，约 {tokens} token*", "tasks": "**任务清单**",
           "running": "任务仍在运行。", "closed": "进度记录已结束，结果见后续消息。",
           "recorded": "已记录 {total} 条事件。{footer}", "turn": " · 回合 {ref}"}
CARD_EN = {"head": "**{label} · progress**", "comma": ", ", "tools": "🔧 Tools ×{count} ({names})",
           "latest": "*Latest:* {text}", "thinking": "*Thinking, about {tokens} tokens*", "tasks": "**Task list**",
           "running": "The task is still running.",
           "closed": "That's the end of the log. The result is in the next message.",
           "recorded": "Events logged: {total}. {footer}", "turn": " · turn {ref}", "进度": "Progress"}

TURN_ENTRIES = [
    ("工具", "Read `harbor/upload.py`"),
    ("工具", "Grep `save_file` in `harbor/`"),
    ("工具", "Read `harbor/store.py`"),
    ("进度", "先看清现有的入口和三处上限，再决定怎么拆。"),
    ("工具", "Bash `pytest tests/test_upload.py -q`"),
    ("工具", "Edit `harbor/upload.py`"),
    ("进度", "解析层已经拆出来，测试通过；接着迁移校验。"),
    ("工具", "Bash `pytest tests -q`"),
]
TURN_TASKS = [("读现有代码", "拆出解析层", "迁移校验")]
TURN_EN = {"先看清现有的入口和三处上限，再决定怎么拆。": "First the entry points and the three limits, then how to split it.",
           "解析层已经拆出来，测试通过；接着迁移校验。": "The parser is split out and the tests pass; moving the checks next.",
           "读现有代码": "Read the code", "拆出解析层": "Split out the parser", "迁移校验": "Move the checks"}
TURN_META = "模型 opus-5 · 权限 auto · 思考 开 · 上下文 41k/167k（24%） · 保温 关"
TURN_META_EN = "model opus-5 · permission auto · thinking on · context 41k/167k (24%) · keepalive off"
TURN_STEPS = [
    (1, 0, None),
    (3, 0, 640),
    (4, 1, None),
    (6, 1, 1280),
    (8, 2, None),
]


def turn_card(label: str, step: int, *, running: bool, footer: str | None = None, english: bool = False) -> str:
    shown, done, thinking = TURN_STEPS[step]
    say = (lambda text: TURN_EN.get(text, text)) if english else (lambda text: text)
    tasks = []
    for i, text in enumerate(TURN_TASKS[0]):
        tasks.append(("completed" if i < done else "in_progress" if i == done else "pending", say(text)))
    meta = None if running and step == 0 else TURN_META_EN if english else TURN_META
    entries = [(kind, say(text)) for kind, text in TURN_ENTRIES[:shown]]
    return card(label, entries, running=running, tasks=tasks if shown >= 3 else None,
                thinking=thinking, footer=footer, meta=meta, english=english)


def answer_for(text: str, english: bool = False) -> str:
    lower = text.lower()
    if "xss" in lower:
        return XSS_SAMPLE
    if "样例" in text:
        return RICH_ANSWER
    quoted = "\n".join("> " + line for line in text.strip().splitlines()[:5])
    if english:
        return f"Got it:\n\n{quoted}\n\nThis is the mock's answer."
    return f"收到：\n\n{quoted}\n\n这是模拟的回答。"


class Store:
    def __init__(self, clock: Clock) -> None:
        self.lock = threading.RLock()
        self.clock = clock
        self.streams: list[queue.Queue] = []
        self.epoch = 0
        self.reset()


    def reset(self, seed: str = "default") -> None:
        with self.lock:
            self.epoch += 1
            self.seed_name = seed
            self.who = dict(mock_readme.WHO) if seed == "readme" else {
                "app": "我的魔杖", "user": "阿澄", "device": "手机 Chrome", "other_device": "书房的电脑"}
            self.clock.origin = time.monotonic()
            self.step = DEFAULT_STEP
            self.login_gone = False
            self.bot_away = False
            self.machines: dict[int, dict] = {1: {"id": 1, "name": "本机", "away": False, "removed": False, "paths": "posix"}}
            self.refuse_stream = False
            self.convs: dict[int, dict] = {}
            self.messages: list[dict] = []
            self.next_message = 1
            self.next_conv = 1
            self.turns: dict[int, threading.Event] = {}
            self.client_ids: dict[tuple[int, str], int] = {}
            self.silent: set[int] = set()
            self.waiting: list[tuple[int, dict, str]] = []
            self.sessions: dict[int, dict] = {}
            self.absent: set[str] = {ABSENT}
            self.unmade: list[int] = []
            self.member = False
            self.language = DEFAULT_LANGUAGE
            self.search_cut = False
            self.dirs_cut = False
            self.slow_sessions = False
            self.me_cut = 0
            self.fresh = False
            self.verify = "ok"
            self.custom: list[dict] = [
                {"label": "跑测试", "text": "跑一遍测试，把失败的列出来。", "confirm": False},
                {"label": "提交并推送", "text": "把现在的改动提交，然后推到远端。\n提交信息用中文，一句话说清改了什么。",
                 "confirm": True},
                {"label": "看用量", "text": "/bot usage", "confirm": False},
                {"label": "只给 Codex", "text": "用 codex 的方式再检查一遍。", "confirm": False, "backends": ["codex"]},
            ]
            self.uploads: dict[int, dict] = {}
            self.resumable: dict[str, dict] = {}
            self.next_upload = 1
            self.upload_chunk = service_uploads.PART_BYTES
            self.upload_delay = 0.0
            self.fail_parts = 0
            self.upload_refuse = 0
            self.max_upload_bytes = MAX_UPLOAD_BYTES
            self.usage_pending = 0
            self.usage_read = False
            self.session_days: float | None = 60.0
            self.device_age_days = 5.0
            now = self.clock.now()
            self.rel_installed: str | None = REL_INSTALLED
            self.rel_repo: dict = {"state": "ok", "branch": "main", "head": REL_HEAD, "ahead": 3,
                                   "commits": [dict(c, when=now - 3600 * (i + 1)) for i, c in enumerate(REL_COMMITS)],
                                   "more": False}
            self.rel_previous: str | None = None
            self.rel_release: dict | None = None
            self.rel_offered: dict[str, float] = {}
            self.rel_refuse: dict | None = None
            self.rel_slow = 0.0
            self.rel_lose = False
            self.rel_version_slow = 0.0
            self.down = False
            self.new_build = False
            self.counters = {"commands": 0, "read": [], "sent": [], "stops": [], "me": 0, "stream_opens": 0,
                             "retries": [], "info": 0, "actions": [], "codes": [], "sessions": [], "new": [],
                             "uploads": [], "upload_cancels": 0, "parts_broken": 0, "sent_uploads": [],
                             "history": [], "usage": 0, "auth_state": 0, "version": 0, "releases": [],
                             "release_codes": []}
            if seed == "readme":
                mock_readme.seed(sys.modules[__name__], self)
            elif seed == "design":
                mock_design.seed(sys.modules[__name__], self)
            else:
                self.seed()
                if SEED_WORKERS:
                    self.many_workers(next(iter(self.convs)), SEED_WORKERS)

    def app_name(self) -> str:
        return "Wand" if self.language == "en" else self.who["app"]

    def away(self, machine: int) -> bool:
        if machine == 1:
            return self.bot_away
        return bool(self.machines.get(machine, {}).get("away"))

    def machines_view(self) -> list[dict]:
        return [{"id": m["id"], "name": m["name"], "connected": not self.away(m["id"]), "removed": m["removed"]}
                for _, m in sorted(self.machines.items())]

    def add_conv(self, title: str, backend: str | None, cwd: str | None, last_ts: float, *, busy: bool = False,
                 unread: bool = False, machine: int = 1) -> dict:
        conv = {"id": self.next_conv, "machine": machine, "title": title, "backend": backend, "cwd": cwd, "busy": busy,
                "unread": unread, "last_ts": last_ts, "archived": False, "asks_open": 0,
                "pinned": False, "pinned_ts": None, "worker": None}
        self.next_conv += 1
        self.convs[conv["id"]] = conv
        self.sessions[conv["id"]] = {"bound": backend is not None, "line": None,
                                     "session_id": f"00000000-0000-4000-8000-{conv['id']:012d}" if backend else None,
                                     "model": {"claude": "opus-5", "codex": "gpt-6-codex"}.get(backend or ""),
                                     "effort": "high" if backend == "claude" else None}
        return conv

    def store_upload(self, name: str, data: bytes, owner: str) -> dict:
        with self.lock:
            number = self.next_upload
            self.next_upload += 1
            path_id = f"{number % 256:02x}/mockfile{number:012d}"
            row = {"id": number, "name": service_uploads.clean_name(name), "size": len(data), "path_id": path_id,
                   "data": data, "owner": owner, "created": self.clock.now()}
            self.uploads[number] = row
            return row

    def uploads_of(self, content: str) -> list[dict]:
        if "user_uploads" not in content:
            return []
        by_path = {row["path_id"]: row for row in self.uploads.values()}
        return [service_uploads.upload_view(by_path[path_id])
                for path_id in service_uploads.referenced_path_ids(content) if path_id in by_path]

    def add_message(self, conv: int, sender: str, content: str, ts: float, *, kind: str = "",
                    action: str | None = None, client_id: str | None = None,
                    reactions: list[str] | None = None, files: list[dict] | None = None) -> dict:
        message = {"id": self.next_message, "conversation": conv, "from": sender, "kind": kind, "content": content,
                   "ts": ts, "edited": None, "client_id": client_id, "action": action,
                   "reactions": list(reactions or []), "uploads": self.uploads_of(content)}
        if files:
            message["files"] = service_actions.turn_files(files)
        self.next_message += 1
        self.messages.append(message)
        return message

    def worker(self, of, number: int, state: str, busy=None, title=None) -> dict:
        conv = next((c for c in self.convs.values() if c["worker"] and c["worker"]["of"] == of
                     and c["worker"]["number"] == number), None)
        if conv is None:
            parent = self.convs.get(of)
            title = str(title or f"{parent['title'] if parent else '?'} · w{number}")
            conv = self.add_conv(title, parent["backend"] if parent else "claude", None, self.clock.now(),
                                 busy=bool(busy))
            self.add_message(conv["id"], "bot", f"**🧰 worker {number} · 来自「{parent['title'] if parent else '?'}」 · "
                             f"{state}**\n\n账号 b · 简报和报告在工作目录里。", conv["last_ts"])
        conv["worker"] = {"of": of, "number": number, "state": state}
        if busy is not None:
            conv["busy"] = bool(busy)
        return conv

    MANY_WORKERS = [("done", False, False, 0), ("running", True, False, 0), ("done", False, True, 0),
                    ("stopped", False, False, 0), ("running", True, False, 1), ("failed", False, True, 0),
                    ("done", False, False, 0), ("full", False, True, 0), ("running", True, False, 0),
                    ("done", False, False, 0), ("stopped", False, False, 0), ("done", False, False, 0)]

    def many_workers(self, of, count: int) -> list[dict]:
        start = 1 + max([c["worker"]["number"] for c in self.convs.values() if c["worker"] and c["worker"]["of"] == of]
                        or [0])
        made = []
        for i in range(count):
            state, busy, unread, asks = self.MANY_WORKERS[i % len(self.MANY_WORKERS)]
            conv = self.worker(of, start + i, state, busy)
            conv["unread"], conv["asks_open"] = unread, asks
            conv["last_ts"] -= (count - i) * 60.0
            made.append(conv)
        return made

    def seed(self) -> None:
        now = self.clock.now()
        minute, hour, day = 60.0, 3600.0, 86400.0

        one = self.add_conv("重构上传模块", "claude", "/srv/projects/harbor-api", now - 25 * minute)
        start = one["last_ts"] - 70 * 3 * minute
        for n in range(1, 66):
            at = start + (n - 1) * 3 * minute
            self.add_message(one["id"], "me", f"第 {n} 问：`upload.py` 的第 {n * 9} 行是做什么的？", at,
                             reactions=["check"])
            self.add_message(one["id"], "bot", f"第 {n} 答：那一行在处理第 {n} 种边界情况。\n\n"
                             f"- 先检查长度；\n- 再检查类型；\n- 都通过才写盘。\n\n这一段可以原样保留。", at + minute)
        ask = self.add_message(one["id"], "me", "给我一个重构方案的样例，带上测试和改动。", one["last_ts"] - 6 * minute,
                               reactions=["check"])
        self.add_message(one["id"], "bot", turn_card("Claude Code", 4, running=False), ask["ts"] + minute, kind="progress")
        self.add_message(one["id"], "bot", RICH_ANSWER, one["last_ts"])

        two = self.add_conv("排查夜间任务超时", "codex", "/srv/projects/night-jobs", now - 2 * minute, busy=True)
        self.add_message(two["id"], "me", "昨晚 02:10 的同步任务超时了，帮我看看日志。", now - 3 * minute,
                         reactions=["eyes"])
        self.add_message(two["id"], "bot", turn_card("Codex", 3, running=True), now - 2 * minute, kind="progress")

        three = self.add_conv("周报数据核对", "antigravity", "/srv/projects/weekly-report", now - 3 * hour, unread=True)
        self.add_message(three["id"], "me", "核对一下第 51 周的三张表，数字对不上的列出来。", three["last_ts"] - 4 * minute,
                         reactions=["check"])
        self.add_message(three["id"], "bot", "核对完了，有两处对不上：\n\n| 表 | 项目 | 周报 | 明细 |\n|---|---|---:|---:|\n"
                         "| 销量 | 华东 | 1,284 | 1,248 |\n| 退货 | 华南 | 37 | 73 |\n\n两处都像是数字抄反了。",
                         three["last_ts"])

        four = self.add_conv("试试新命令", "claude", "/srv/projects/sandbox", now - 17 * hour)
        self.add_message(four["id"], "me", "你好", four["last_ts"] - minute, reactions=["check"])
        self.add_message(four["id"], "bot", "你好，这个目录是空的，想从哪里开始？", four["last_ts"])

        five = self.add_conv("给导出加上进度条", "codex", "/srv/projects/export-tool", now - 4 * day)
        first = self.add_message(five["id"], "me", "给 `export` 命令加一个进度条。", five["last_ts"] - 9 * minute,
                                 reactions=["stop_button"])
        self.add_message(five["id"], "bot", turn_card("Codex", 2, running=False),
                         first["ts"] + minute, kind="progress")
        self.add_message(five["id"], "me", "/bot stop", first["ts"] + 2 * minute, kind="action", action="stop")
        self.add_message(five["id"], "bot", "已发送中断信号，等待任务收尾。", first["ts"] + 2 * minute + 1)
        self.add_message(five["id"], "bot", "⏹️ 任务已中断，会话上下文保留。", first["ts"] + 2 * minute + 5)
        self.add_message(five["id"], "me", "换个做法：只在终端里显示百分比。", five["last_ts"] - 2 * minute,
                         reactions=["cross_mark", "thumbs_up"])
        self.add_message(five["id"], "bot", "这一轮失败了：`export_tool/cli.py` 里没有找到入口函数。", five["last_ts"])

        self.add_conv("把配置迁到 TOML", "claude", "/srv/projects/harbor-api", now - 1 * day - 2 * hour)
        self.add_conv("README 英文版润色", "antigravity", "/srv/projects/docs-site", now - 3 * day)
        self.add_conv("数据库迁移脚本 0042", "codex", "/srv/projects/harbor-api", now - 6 * day)
        self.add_conv("图片压缩质量对比", "claude", "/srv/projects/media-lab", now - 13 * day)
        self.add_conv("定时备份为什么慢", "codex", "/srv/projects/night-jobs", now - 22 * day)
        notices = self.add_conv("通知", None, None, now - 40 * day)
        self.add_message(notices["id"], "bot", "**CLI 版本**\n\nClaude Code 已从 2.1.352 升到 2.1.353，下一轮开始用新版本。",
                         notices["last_ts"] - 9 * day)
        self.add_message(notices["id"], "bot", "**登录提醒**\n\n账号 a 的登录还有 5 天到期，到期前请续一次登录：\n\n"
                         "1. 在服务器上运行续登录的命令；\n2. 按提示在浏览器里确认。", notices["last_ts"] - 2 * day)
        self.add_message(notices["id"], "bot", "**备份**\n\n昨晚的备份完成：`state.sqlite3` 等 3 个文件，共 41 MB。",
                         notices["last_ts"])
        self.add_conv("去年的年终整理", "claude", "/srv/projects/archive-2025", now - 357 * day)
        for conv in self.convs.values():
            if not any(m["conversation"] == conv["id"] for m in self.messages):
                self.add_message(conv["id"], "me", f"开始：{conv['title']}", conv["last_ts"] - 60, reactions=["check"])
                self.add_message(conv["id"], "bot", f"好的，关于“{conv['title']}”，先从现状说起。", conv["last_ts"])


    def publish(self, kind: str, data: dict) -> None:
        with self.lock:
            for q in list(self.streams):
                q.put((kind, data))

    def drop_streams(self) -> int:
        with self.lock:
            for q in self.streams:
                q.put(None)
            return len(self.streams)

    def conv_changed(self, conv: dict) -> None:
        self.publish("conversation", dict(conv))

    def put_into_board(self, conv: dict, args: str) -> str:
        within = self.sessions[conv["id"]].setdefault("boards", set())
        boards = [c for c in self.convs.values() if c.get("board") and not c["archived"]]
        if not args:
            return "\n".join(["有这些留言板："] + [f"- {c['title']}" + ("（本会话在里面）" if c["id"] in within else "") for c in boards])
        leaving = args.startswith("leave ")
        name = args.removeprefix("leave ").strip()
        board = next((c for c in boards if c["title"].casefold() == name.casefold()), None)
        if board is None:
            return f"没有叫「{name}」的留言板，什么都没做。"
        (within.discard if leaving else within.add)(board["id"])
        what = "移出了" if leaving else "放进了"
        self.post(board["id"], "bot", f"【{self.machines[conv['machine']]['name']}】 **「{conv['title']}」** · {BACKENDS[conv['backend']]} → all\n\n（机主把这个会话{what}留言板。）", kind="board")
        return f"已把本会话{'移出' if leaving else '放进'}「{board['title']}」。"

    def post(self, conv_id: int, sender: str, content: str, **extra) -> dict:
        with self.lock:
            conv = self.convs[conv_id]
            message = self.add_message(conv_id, sender, content, self.clock.now(), **extra)
            if sender == "me" and self.away(conv["machine"]):
                message["bot_away"] = True
            self.publish("message", message_view(message))
            conv["last_ts"] = message["ts"]
            if sender == "bot" and message["kind"] != "progress" and not conv["unread"]:
                conv["unread"] = True
                self.conv_changed(conv)
            return message

    def edit(self, message: dict, content: str) -> None:
        with self.lock:
            message["content"] = content
            message["uploads"] = self.uploads_of(content)
            message["edited"] = self.clock.now()
            view = message_view(message)
            self.publish("update", {key: view[key] for key in ("id", "conversation", "content", "edited", "kind",
                                                               "uploads", "card") if key in view})

    def react(self, message: dict, reactions: list[str]) -> None:
        with self.lock:
            message["reactions"] = list(reactions)
            self.publish("reactions", {"id": message["id"], "conversation": message["conversation"],
                                       "reactions": list(reactions)})

    def set_busy(self, conv_id: int, busy: bool) -> None:
        with self.lock:
            conv = self.convs[conv_id]
            if conv["busy"] != busy:
                conv["busy"] = busy
                self.conv_changed(conv)


DEFAULT_STEP = 1.2
DEFAULT_LANGUAGE: str | None = None
SEED_WORKERS = 0
STORE: Store
PING = 20.0

mock_asks.install(Store)


def bot_turn(conv_id: int, source: dict, text: str, stop: threading.Event, epoch: int) -> None:
    label = BACKENDS.get(STORE.convs[conv_id]["backend"], "Claude")
    english = STORE.language == "en"
    progress: dict | None = None
    shown = 0

    def wait(parts: float = 1.0) -> bool:
        return stop.wait(STORE.step * parts) or STORE.epoch != epoch

    try:
        STORE.react(source, ["hourglass"])
        STORE.set_busy(conv_id, True)
        if wait(0.5):
            return
        STORE.react(source, [])
        STORE.react(source, ["eyes"])
        progress = STORE.post(conv_id, "bot", turn_card(label, 0, running=True, english=english), kind="progress")
        for step in range(1, len(TURN_STEPS)):
            if wait():
                return
            shown = step
            STORE.edit(progress, turn_card(label, step, running=True, english=english))
        if wait():
            return
        with STORE.lock:
            STORE.silent.discard(conv_id)
        STORE.edit(progress, turn_card(label, shown, running=False, english=english))
        STORE.react(source, [])
        STORE.react(source, ["check"])
        STORE.post(conv_id, "bot", answer_for(text, english))
    finally:
        if STORE.epoch == epoch:
            if stop.is_set():
                if progress is not None:
                    STORE.edit(progress, turn_card(label, shown, running=False, english=english))
                STORE.react(source, [])
                STORE.react(source, ["stop_button"])
                STORE.post(conv_id, "bot", "⏹️ Stopped. The session keeps its context." if english
                           else "⏹️ 任务已中断，会话上下文保留。")
            with STORE.lock:
                if STORE.turns.get(conv_id) is stop:
                    del STORE.turns[conv_id]
            STORE.set_busy(conv_id, False)


def make_session(conv_id: int) -> None:
    conv, session = STORE.convs[conv_id], STORE.sessions[conv_id]
    if conv["cwd"] in STORE.absent:
        session["bound"] = False
        STORE.post(conv_id, "bot", f"无法新建会话：目录不存在：{conv['cwd']}")
        return
    session.update(bound=True, session_id=f"00000000-0000-4000-8000-{conv_id:012d}")
    STORE.post(conv_id, "bot", f"已新建 {conv['backend']} 会话，目录 `{conv['cwd']}`。直接发送文字开始任务。\n"
               "*省钱的一条，用到时再想起来就行：*\n"
               "*· `/bot compact sonnet` —— 换个便宜模型压缩这一次，压完自动还原。*")


def take(conv_id: int, message: dict, text: str) -> None:
    conv = STORE.convs[conv_id]
    if conv_id not in STORE.turns and not conv["busy"]:
        stop = threading.Event()
        STORE.turns[conv_id] = stop
        threading.Thread(target=bot_turn, args=(conv_id, message, text, stop, STORE.epoch), daemon=True).start()
        return
    epoch = STORE.epoch

    def read_in() -> None:
        if STORE.epoch == epoch:
            STORE.react(message, ["book"])

    timer = threading.Timer(STORE.step * 0.5, read_in)
    timer.daemon = True
    timer.start()


def set_bot_away(away: bool, machine: int = 1) -> None:
    with STORE.lock:
        if STORE.away(machine) == away:
            return
        if machine == 1:
            STORE.bot_away = away
        else:
            STORE.machines[machine]["away"] = away
        def mine(conv_id: int) -> bool:
            return conv_id in STORE.convs and STORE.convs[conv_id]["machine"] == machine
        if not away:
            for message in STORE.messages:
                if mine(message["conversation"]):
                    message.pop("bot_away", None)
        STORE.publish("bot", {"machine": machine, "connected": not away})
        if not away:
            unmade = [c for c in STORE.unmade if mine(c)]
            STORE.unmade = [c for c in STORE.unmade if c not in unmade]
            for conv_id in unmade:
                make_session(conv_id)
            waiting = [w for w in STORE.waiting if mine(w[0])]
            STORE.waiting = [w for w in STORE.waiting if not mine(w[0])]
            for conv_id, message, text in waiting:
                take(conv_id, message, text)


def stop_seeded(conv_id: int) -> None:
    with STORE.lock:
        mine = [m for m in STORE.messages if m["conversation"] == conv_id]
        cards = [m for m in mine if m["kind"] == "progress"]
        asked = [m for m in mine if m["from"] == "me" and m["kind"] == ""]
    if cards:
        closed = cards[-1]["content"].rsplit("\n\n", 1)[0]
        STORE.edit(cards[-1], closed + "\n\n*已记录 4 条事件。进度记录已结束，结果见后续消息。 · 回合 a41c*")
    if asked:
        STORE.react(asked[-1], [])
        STORE.react(asked[-1], ["stop_button"])
    STORE.post(conv_id, "bot", "⏹️ 任务已中断，会话上下文保留。")
    STORE.set_busy(conv_id, False)


class Handler(BaseHTTPRequestHandler):
    server_version = "mock"
    sys_version = ""
    verbose = False

    def log_message(self, fmt: str, *args) -> None:
        if self.verbose:
            sys.stderr.write("%s\n" % (fmt % args))


    def common_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", CSP)

    def send_json(self, status: int, data: dict) -> None:
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.common_headers()
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def error(self, status: int, code: str, text: str) -> None:
        self.send_json(status, {"error": text, "code": code})

    def posted(self, message: dict) -> None:
        away = STORE.away(STORE.convs[message["conversation"]]["machine"])
        self.send_json(200, {"id": message["id"], "bot_away": True} if away else {"id": message["id"]})

    def machine(self, raw: object) -> int | None:
        if raw is None or raw == "":
            return 1
        try:
            machine = int(raw)
        except (TypeError, ValueError):
            machine = 0
        if machine not in STORE.machines:
            self.error(404, "NOT_FOUND", "没有这台机器。")
            return None
        if STORE.machines[machine]["removed"]:
            self.error(409, "MACHINE_REMOVED", MACHINE_REMOVED_TEXT)
            return None
        return machine

    def other_dir(self, machine: int, path: str) -> str | None:
        paths = STORE.machines[machine]["paths"]
        if paths == "windows":
            clean = windows_dir(path)
            if clean is None:
                self.error(400, "BAD_REQUEST", service_texts.BAD_CWD)
                return None
            inside = any(clean.casefold() == root.casefold() or clean.casefold().startswith(root.casefold() + "\\")
                         for root in OTHER_CHOICES["windows"]["workspace_roots"])
        else:
            clean = path
            if not path.startswith("/") or path.startswith("//") or path != posixpath.normpath(path):
                self.error(400, "BAD_REQUEST", service_texts.BAD_CWD)
                return None
            inside = any((path + "/").startswith(root + "/") for root in OTHER_CHOICES["posix"]["workspace_roots"])
        if not inside:
            self.error(403, "FORBIDDEN", service_texts.CWD_OUTSIDE)
            return None
        return clean

    def no_session(self, conv: dict) -> bool:
        if conv["backend"] is None:
            self.error(409, *(("BOARD", BOARD_TEXT) if conv.get("board") else ("NOTICES", NOTICES_TEXT)))
        return conv["backend"] is None

    def is_board(self, conv: dict) -> bool:
        return bool(conv.get("board")) and self.no_session(conv)

    def removed(self, conv: dict) -> bool:
        if STORE.machines.get(conv["machine"], {}).get("removed"):
            self.error(409, "MACHINE_REMOVED", MACHINE_REMOVED_TEXT)
            return True
        return False

    def send_page(self, body: bytes, kind: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.common_headers()
        self.end_headers()
        self.wfile.write(body)


    def drain(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if 0 < length <= MAX_BODY:
            self.rfile.read(length)

    def read_json(self) -> dict | None:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            self.error(413, "TOO_LARGE", "请求太大了。")
            return None
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except ValueError:
            self.error(400, "BAD_REQUEST", "请求不是 JSON。")
            return None
        if not isinstance(data, dict):
            self.error(400, "BAD_REQUEST", "请求不是 JSON 对象。")
            return None
        return data

    def query(self) -> dict[str, str]:
        parsed = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        return {key: values[0] for key, values in parsed.items()}

    def conversation(self, raw: object) -> dict | None:
        try:
            conv_id = int(raw)
        except (TypeError, ValueError):
            self.error(400, "BAD_REQUEST", "缺少会话。")
            return None
        conv = STORE.convs.get(conv_id)
        if conv is not None and conv.get("board") and STORE.member:
            conv = None
        if conv is None:
            self.error(404, "NOT_FOUND", "没有这个会话。")
        return conv


    def away(self, path: str) -> bool:
        if not STORE.down or path.startswith("/__mock/"):
            return False
        self.drain()
        body = b"<html><body><h1>502 Bad Gateway</h1></body></html>"
        self.send_response(502)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        return True

    def do_GET(self) -> None:
        path = urllib.parse.urlsplit(self.path).path
        if self.away(path):
            return
        if path == "/__mock/state":
            with STORE.lock:
                return self.send_json(200, dict(STORE.counters, streams=len(STORE.streams)))
        if path.startswith("/c/"):
            return self.api("GET", path)
        if path.startswith("/user_uploads/"):
            return self.user_upload(path)
        if path == "/auth/state":
            return self.auth_state()
        if path == "/auth" or path.startswith("/auth/"):
            return self.send_page(b"<!doctype html><meta charset=\"utf-8\"><title>login stub</title>"
                                  b"<p id=\"stub\">login stub</p>", "text/html; charset=utf-8")
        return self.serve_static(path)

    def do_PUT(self) -> None:
        self.do_POST()

    def do_POST(self) -> None:
        path = urllib.parse.urlsplit(self.path).path
        if self.away(path):
            return
        origin = self.headers.get("Origin")
        if self.headers.get("X-ZCB") != "1" or (origin is not None and origin != "http://" + self.headers.get("Host", "")):
            self.drain()
            return self.error(403, "BAD_ORIGIN", "请求被拒绝，请刷新页面再试。")
        if self.command == "PUT":
            if STORE.login_gone:
                return self.refuse_body(401, "LOGIN", "请重新登录。")
            if path == "/c/upload":
                return self.upload_whole()
            if path == "/c/upload/part":
                return self.upload_part()
            return self.refuse_body(404, "NOT_FOUND", "没有这个地址。")
        if path.startswith("/__mock/"):
            return self.mock(path)
        if path.startswith("/c/"):
            return self.api("POST", path)
        if path == "/auth/verify":
            return self.verify()
        self.drain()
        self.error(404, "NOT_FOUND", "没有这个地址。")

    def auth_state(self) -> None:
        with STORE.lock:
            STORE.counters["auth_state"] += 1
            if STORE.login_gone:
                return self.error(401, "LOGIN", "这台设备还没有登记，或者登记已经失效")
            now = STORE.clock.now()
            created = now - STORE.device_age_days * 86400
            who = STORE.who
            data = {"app": {"name": STORE.app_name()},
                    "user": {"id": 10, "name": who["user"], "role": "member" if STORE.member else "owner"},
                    "device": {"id": 3, "name": who["device"]}, "fresh": STORE.fresh,
                    "devices": [{"id": 3, "name": who["device"], "created": created, "last_used": now, "current": True},
                                {"id": 2, "name": who["other_device"], "created": now - 200 * 86400, "last_used": now - 3600,
                                 "current": False}]}
            if STORE.session_days is not None:
                data["session_ends"] = now + STORE.session_days * 86400
        self.send_json(200, data)

    def verify(self) -> None:
        data = self.read_json()
        if data is None:
            return
        with STORE.lock:
            STORE.counters["codes"].append(data.get("code"))
            mode = STORE.verify
            if STORE.login_gone or mode == "gone":
                return self.error(401, "LOGIN", "这台设备还没有登记，或者登记已经失效")
            if mode == "locked":
                return self.error(429, "TOO_MANY", "验证码错的次数太多，请过一刻钟再试")
            if data.get("code") != "123456":
                return self.error(403, "BAD_CODE", "验证码不对。连续错 5 次，这台设备会被下线。")
            STORE.fresh = True
            if STORE.session_days is not None:
                STORE.session_days = 90.0
        self.send_json(200, {"fresh": True, "fresh_seconds": 300})

    def api(self, method: str, path: str) -> None:
        if STORE.login_gone:
            if method == "POST":
                self.drain()
            return self.error(401, "LOGIN", "请重新登录。")
        routes = {
            ("GET", "/c/me"): self.me,
            ("GET", "/c/conversations"): self.conversations,
            ("GET", "/c/messages"): self.list_messages,
            ("GET", "/c/search"): self.search,
            ("GET", "/c/search/file"): self.search_file,
            ("GET", "/c/commands"): self.commands,
            ("GET", "/c/events"): self.events,
            ("POST", "/c/new"): self.new,
            ("POST", "/c/board/new"): self.board_new,
            ("POST", "/c/send"): self.send,
            ("POST", "/c/stop"): self.stop,
            ("POST", "/c/action"): self.action,
            ("POST", "/c/read"): self.read,
            ("GET", "/c/info"): self.info,
            ("POST", "/c/retry"): self.retry,
            ("POST", "/c/archive"): self.archive,
            ("POST", "/c/pin"): self.pin,
            ("POST", "/c/fork"): self.fork,
            ("GET", "/c/dirs"): self.dirs,
            ("POST", "/c/rename"): self.rename,
            ("GET", "/c/buttons"): self.buttons,
            ("GET", "/c/choices"): self.choices,
            ("GET", "/c/sessions"): self.sessions,
            ("POST", "/c/attach"): self.attach,
            ("GET", "/c/history"): self.history,
            ("GET", "/c/usage"): self.usage,
            ("GET", "/c/version"): self.version,
            ("POST", "/c/release"): self.release,
            ("POST", "/c/upload/start"): self.upload_start,
            ("GET", "/c/upload/state"): self.upload_state,
            ("POST", "/c/upload/cancel"): self.upload_cancel,
        }
        handler = routes.get((method, path))
        if handler is None:
            if method == "POST":
                self.drain()
            return self.error(404, "NOT_FOUND", "没有这个地址。")
        handler()


    def me(self) -> None:
        with STORE.lock:
            STORE.counters["me"] += 1
            connected = not STORE.bot_away
            machines = STORE.machines_view()
            cut = STORE.me_cut > 0
            STORE.me_cut = max(0, STORE.me_cut - 1)
        if cut:
            body = b'{"user": {"id": 10, "na'
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.common_headers()
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_json(200, {
            "user": {"id": 10, "name": STORE.who["user"], "role": "member" if STORE.member else "owner"},
            "person": {"id": 10},
            "device": {"id": 3, "name": STORE.who["device"]},
            "app": dict({"name": STORE.app_name(), "version": "0.1.0-mock"},
                        **({"language": STORE.language} if STORE.language else {})),
            "limits": {"max_upload_bytes": STORE.max_upload_bytes, "max_message_chars": MAX_MESSAGE_CHARS},
            "bot": {"connected": connected},
            "machines": machines,
        })

    def conversations(self) -> None:
        archived = self.query().get("archived") == "1"
        with STORE.lock:
            found = [dict(c) for c in STORE.convs.values()
                     if c["archived"] == archived and not (c.get("board") and STORE.member)]
        found.sort(key=lambda c: (c["last_ts"], c["id"]), reverse=True)
        self.send_json(200, {"conversations": found})

    def fork(self) -> None:
        data = self.read_json()
        if data is None:
            return
        conv = self.conversation(data.get("conversation"))
        if conv is None:
            return
        if self.no_session(conv):
            return
        title = data.get("title")
        if title is not None and (not isinstance(title, str) or not title.strip() or len(title) > TITLE_MAX):
            return self.error(400, "BAD_REQUEST", service_texts.BAD_FIELD.format(name="title"))
        if isinstance(title, str) and any(re.fullmatch(r"预览|preview|dry-?run|-\d{1,3}", w, re.IGNORECASE) for w in title.split()):
            return self.error(400, "BAD_REQUEST", service_texts.BAD_FORK_TITLE)
        back = data.get("back", 0)
        if not isinstance(back, int) or isinstance(back, bool) or not 0 <= back <= 999:
            return self.error(400, "BAD_REQUEST", service_texts.BAD_FIELD.format(name="back"))
        if conv["backend"] == "antigravity":
            return self.error(409, "NO_FORK", service_texts.NO_FORK)
        if self.removed(conv):
            return
        with STORE.lock:
            name = title.strip() if isinstance(title, str) else service_texts.FORK_TITLE.format(title=conv["title"])
            taken = {c["title"].casefold() for c in STORE.convs.values() if not c["archived"]}
            if isinstance(title, str) and name.casefold() in taken:
                return self.error(400, "BAD_REQUEST", "已经有同名的会话")
            if STORE.away(conv["machine"]):
                return self.error(502, "BOT_AWAY", "Bot 没有连上，请稍后再试")
            if conv["busy"]:
                return self.error(409, "RUNNING", service_texts.FORK_RUNNING)
            base, n = name, 2
            while name.casefold() in taken:
                name, n = f"{base} {n}", n + 1
            branch = STORE.add_conv(name, conv["backend"], conv["cwd"], STORE.clock.now(), machine=conv["machine"])
            STORE.conv_changed(branch)
            STORE.post(conv["id"], "me", f"/bot fork {name}", kind="action", action="fork")
            STORE.post(branch["id"], "bot", f"🍴 从「{conv['title']}」分出来的新会话，接着原来的上下文。")
            STORE.post(conv["id"], "bot", f"🍴 已分出新会话「{name}」。")
            self.send_json(200, {"conversation": dict(branch)})

    def list_messages(self) -> None:
        query = self.query()
        conv = self.conversation(query.get("conversation"))
        if conv is None:
            return
        given = [key for key in ("before", "after", "around") if key in query]
        try:
            limit = min(100, max(1, int(query.get("limit", "50"))))
            at = int(query[given[0]]) if given else None
        except ValueError:
            return self.error(400, "BAD_REQUEST", "参数不对。")
        if len(given) > 1:
            return self.error(400, "BAD_REQUEST", "参数不对。")
        with STORE.lock:
            items = [m for m in STORE.messages if m["conversation"] == conv["id"]]
            if not given:
                page = items[-limit:]
            elif given[0] == "before":
                older = [m for m in items if m["id"] < at]
                page = older[-limit:]
            elif given[0] == "after":
                page = [m for m in items if m["id"] > at][:limit]
            else:
                where = next((i for i, m in enumerate(items) if m["id"] == at), None)
                if where is None:
                    return self.error(404, "NOT_FOUND", "没有这条消息。")
                start = max(0, where - (limit - 1) // 2)
                page = items[start:start + limit]
            has_more = bool(page) and any(m["id"] < page[0]["id"] for m in items)
            has_newer = bool(page) and any(m["id"] > page[-1]["id"] for m in items)
            self.send_json(200, {"messages": [message_view(m) for m in page], "has_more": has_more,
                                 "has_newer": has_newer})

    def search(self) -> None:
        query = self.query()
        needle = (query.get("q") or "").strip()
        files, archived = query.get("kind") == "files", query.get("archived") == "1"
        if not (0 if files else 1) <= len(needle) <= service_search.MAX_NEEDLE or any(ord(c) < 32 or ord(c) == 127 for c in needle):
            return self.error(400, "BAD_REQUEST", "要找的字要有 1 到 100 个。")
        try:
            before = int(query["before"]) if "before" in query else None
            conv_id = int(query["conversation"]) if "conversation" in query else None
        except ValueError:
            return self.error(400, "BAD_REQUEST", "参数不对。")
        if conv_id is not None and self.conversation(str(conv_id)) is None:
            return
        words = service_search.split_words(needle)
        if len(words) > service_search.MAX_WORDS:
            return self.error(400, "BAD_REQUEST", service_texts.TOO_MANY_WORDS.format(most=service_search.MAX_WORDS))

        def holds(text: str) -> bool:
            folded = text.translate(service_search._FOLD)
            return all(word.translate(service_search._FOLD) in folded for word in words)

        def looked_in(conv: dict | None) -> bool:
            return conv is not None and (conv["id"] == conv_id if conv_id is not None else archived or not conv["archived"])

        if files:
            with STORE.lock:
                found = {}
                for m in STORE.messages:
                    conv = STORE.convs.get(m["conversation"])
                    for view in STORE.uploads_of(m["content"]) if looked_in(conv) else ():
                        found.setdefault(view["id"], (view, conv))
                listed = [found[number] for number in sorted(found, reverse=True)
                          if holds(found[number][0]["name"]) and (before is None or number < before)]
                hits = [{"conversation": conv["id"], "title": conv["title"], "upload": view,
                         "ts": STORE.uploads[view["id"]]["created"],
                         "from": "me" if STORE.uploads[view["id"]]["owner"] == "me" else "bot"}
                        for view, conv in listed[:service_search.PAGE]]
                return self.send_json(200, {"hits": hits, "has_more": len(listed) > service_search.PAGE,
                                            "cut": STORE.search_cut})
        with STORE.lock:
            rows = []
            for m in reversed(STORE.messages):
                conv = STORE.convs.get(m["conversation"])
                if not looked_in(conv):
                    continue
                if m["kind"] not in ("", "ask", "tell", "board") or (before is not None and m["id"] >= before):
                    continue
                if holds(m["content"]):
                    rows.append((m, conv))
                if len(rows) > service_search.PAGE:
                    break
            cut = STORE.search_cut
        hits = []
        for m, conv in rows[:service_search.PAGE]:
            hits.append({"conversation": conv["id"], "title": conv["title"], "message": m["id"], "ts": m["ts"],
                         "from": "me" if m["from"] == "me" else "bot", **service_search.piece(m["content"], words)})
        self.send_json(200, {"hits": hits, "has_more": len(rows) > service_search.PAGE, "cut": cut})

    def search_file(self) -> None:
        query = self.query()
        conv = self.conversation(query.get("conversation"))
        if conv is None:
            return
        with STORE.lock:
            found = next((m["id"] for m in STORE.messages if m["conversation"] == conv["id"]
                          and any(str(view["id"]) == query.get("upload") for view in STORE.uploads_of(m["content"]))), None)
        self.send_json(200, {"message": found})

    def commands(self) -> None:
        conv = self.conversation(self.query().get("conversation"))
        if conv is None:
            return
        if self.is_board(conv):
            return
        with STORE.lock:
            STORE.counters["commands"] += 1
        if not self.link(conv["machine"]):
            return
        with STORE.lock:
            silent = conv["id"] in STORE.silent
        if conv["id"] == 4 or silent or conv["backend"] not in COMMANDS:
            return self.send_json(200, {"commands": [], "source": "none", "empty": "not_reported"})
        source, items = COMMANDS[conv["backend"]]
        offered = [{"name": name, "description": description, "hint": hint}
                   for name, description, hint in items if not is_bots_command(name)]
        self.send_json(200, {"commands": offered, "empty": None if offered else "none_to_offer",
                             "source": source})

    def new(self) -> None:
        data = self.read_json()
        if data is None:
            return
        backend, cwd, title = data.get("backend"), data.get("cwd"), data.get("title")
        machine = self.machine(data.get("machine"))
        if machine is None:
            return
        if backend not in BACKENDS:
            return self.error(400, "BAD_REQUEST", "没有这个 CLI。")
        model_line = None
        if data.get("model") not in (None, ""):
            try:
                model_line = service_actions.model_line(data["model"])
            except Refused as refused:
                return self.error(refused.status, refused.code, refused.message)
        effort = data.get("effort")
        if effort not in (None, "") and (not isinstance(effort, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", effort)):
            return self.error(400, "BAD_REQUEST", service_texts.BAD_FIELD.format(name="effort"))
        if machine != 1:
            cwd = self.other_dir(machine, cwd) if isinstance(cwd, str) else None
            if cwd is None:
                if not isinstance(data.get("cwd"), str):
                    self.error(400, "BAD_REQUEST", "目录必须是规范的绝对路径")
                return
        elif not isinstance(cwd, str) or not cwd.startswith("/") or cwd.startswith("//") or cwd != posixpath.normpath(cwd):
            return self.error(400, "BAD_REQUEST", "目录必须是规范的绝对路径")
        elif not (cwd + "/").startswith(WORKSPACE_ROOT):
            return self.error(403, "FORBIDDEN", "这个目录不在你可以使用的范围内")
        if title is not None and (not isinstance(title, str) or len(title) > TITLE_MAX):
            return self.error(400, "BAD_REQUEST", "标题太长了。")
        with STORE.lock:
            taken = {c["title"].casefold() for c in STORE.convs.values() if not c["archived"]}
            name = (title or "").strip()
            if name and name.casefold() in taken:
                return self.error(400, "BAD_REQUEST", "已经有同名的会话")
            if not name:
                base = re.split(r"[\\/]", cwd)[-1] or backend
                name = next(n for n in (base if i == 1 else f"{base} {i}" for i in range(1, 10000))
                            if n.casefold() not in taken)
            conv = STORE.add_conv(name, backend, cwd.rstrip("/") or "/", STORE.clock.now(), machine=machine)
            away = STORE.away(machine)
            STORE.silent.add(conv["id"])
            STORE.conv_changed(conv)
            line = f"/bot new {backend} {conv['cwd']}"
            STORE.sessions[conv["id"]].update(bound=False, line=line, session_id=None)
            STORE.counters["new"].append({key: data[key] for key in ("backend", "cwd", "title", "model", "effort", "machine") if key in data})
            STORE.post(conv["id"], "me", line, kind="action", action="new")
            if away:
                STORE.unmade.append(conv["id"])
            else:
                make_session(conv["id"])
            if model_line is not None:
                STORE.post(conv["id"], "me", model_line, kind="action", action="model")
                STORE.sessions[conv["id"]]["model"] = data["model"]
                if not away and STORE.sessions[conv["id"]]["bound"]:
                    STORE.post(conv["id"], "bot", f"（模拟的 Bot）收到命令 `model {data['model']}`。")
            if effort:
                STORE.post(conv["id"], "me", f"/bot effort {effort}", kind="action", action="effort")
                STORE.sessions[conv["id"]]["effort"] = effort
            answer = {"conversation": dict(conv)}
            if away:
                answer["bot_away"] = True
            self.send_json(200, answer)

    def board_new(self) -> None:
        data = self.read_json()
        if data is None:
            return
        if STORE.member:
            return self.error(403, "FORBIDDEN", service_texts.OWNER_ONLY)
        title = " ".join(data["title"].split()) if isinstance(data.get("title"), str) else ""
        if not 1 <= len(title) <= TITLE_MAX:
            return self.error(400, "BAD_REQUEST", f"标题须为 1 到 {TITLE_MAX} 个字，不能换行")
        if title.split()[0].lower() == "leave":
            return self.error(400, "BAD_REQUEST", service_texts.BOARD_TITLE)
        with STORE.lock:
            if any(not c["archived"] and c["title"].casefold() == title.casefold() for c in STORE.convs.values()):
                return self.error(400, "BAD_REQUEST", "已经有同名的会话")
            conv = STORE.add_conv(title, None, None, STORE.clock.now(), machine=0)
            conv["board"] = True
            STORE.conv_changed(conv)
            self.send_json(200, {"conversation": dict(conv)})

    def send(self) -> None:
        data = self.read_json()
        if data is None:
            return
        conv = self.conversation(data.get("conversation"))
        if conv is None:
            return
        content, client_id, uploads = data.get("content"), data.get("client_id"), data.get("uploads") or []
        if content is None:
            content = ""
        if not isinstance(uploads, list) or not all(type(item) is int for item in uploads):
            return self.error(400, "BAD_REQUEST", service_texts.BAD_UPLOADS)
        if not isinstance(content, str) or not isinstance(client_id, str) or not client_id or \
                not (content.strip() or uploads):
            return self.error(400, "BAD_REQUEST", "消息是空的。")
        if len(content) > MAX_MESSAGE_CHARS:
            return self.error(413, "TOO_LARGE", f"消息太长（最多 {MAX_MESSAGE_CHARS} 字）")
        if self.no_session(conv):
            return
        if self.removed(conv):
            return
        with STORE.lock:
            known = STORE.client_ids.get((conv["id"], client_id))
            if known is not None:
                return self.send_json(200, {"id": known})
            owners, needs_fresh = service_actions.typed_needs(content)
            if owners and STORE.member:
                return self.error(403, "FORBIDDEN", service_texts.OWNER_ONLY)
            if needs_fresh and not STORE.fresh:
                return self.error(403, "REVERIFY", service_texts.REVERIFY)
            attached = [STORE.uploads.get(item) for item in dict.fromkeys(uploads)]
            if any(row is None or row["owner"] != "me" for row in attached):
                return self.error(404, "NOT_FOUND", service_texts.NO_UPLOAD_TO_SEND)
            lines = [content.rstrip()] if content.strip() else []
            lines += [f"[{row['name']}]({service_uploads.url_for(row['path_id'], row['name'])})" for row in attached]
            if uploads:
                STORE.counters["sent_uploads"].append(list(uploads))
            content = "\n".join(lines)
            message = STORE.post(conv["id"], "me", content, client_id=client_id)
            STORE.client_ids[(conv["id"], client_id)] = message["id"]
            STORE.counters["sent"].append(content)
            if STORE.away(conv["machine"]):
                STORE.waiting.append((conv["id"], message, content))
            else:
                take(conv["id"], message, content)
            self.posted(message)

    def do_stop(self, conv: dict) -> dict:
        with STORE.lock:
            STORE.counters["stops"].append(conv["id"])
            message = STORE.post(conv["id"], "me", "/bot stop", kind="action", action="stop")
            if STORE.away(conv["machine"]):
                return message
            turn = STORE.turns.get(conv["id"])
            seeded = turn is None and conv["busy"]
        if turn is not None or seeded:
            STORE.post(conv["id"], "bot", "已发送中断信号，等待任务收尾。")
        if turn is not None:
            turn.set()
        elif seeded:
            threading.Thread(target=stop_seeded, args=(conv["id"],), daemon=True).start()
        else:
            STORE.post(conv["id"], "bot", "现在没有在运行的任务。")
        return message

    def stop(self) -> None:
        data = self.read_json()
        if data is None:
            return
        conv = self.conversation(data.get("conversation"))
        if conv is None:
            return
        if self.no_session(conv):
            return
        self.posted(self.do_stop(conv))

    def action(self) -> None:
        data = self.read_json()
        if data is None:
            return
        conv = self.conversation(data.get("conversation"))
        if conv is None:
            return
        if self.no_session(conv):
            return
        if self.removed(conv):
            return
        name = data.get("action")
        try:
            row, line = service_actions.action_line(name, data.get("args"))
        except Refused as refused:
            return self.error(refused.status, refused.code, refused.message)
        with STORE.lock:
            if row.owner and STORE.member:
                return self.error(403, "FORBIDDEN", service_texts.OWNER_ONLY)
            if row.fresh and not STORE.fresh:
                return self.error(403, "REVERIFY", service_texts.REVERIFY)
            if name == "tell" and not mock_asks.tell_press(STORE, conv["id"], line):
                return self.error(400, "BAD_REQUEST", service_texts.BAD_ARGS)
            STORE.counters["actions"].append(line)
            if name == "stop":
                return self.posted(self.do_stop(conv))
            message = STORE.post(conv["id"], "me", line, kind="action", action=name)
            if name == "tell":
                mock_asks.tell_deliver(STORE, conv["id"], line)
            if not STORE.away(conv["machine"]):
                if name == "tell":
                    mock_asks.tell_decide(STORE, conv["id"], line)
                elif name == "board":
                    STORE.post(conv["id"], "bot", STORE.put_into_board(conv, line[len("/bot board"):].strip()))
                elif name == "close":
                    STORE.sessions[conv["id"]]["bound"] = False
                    STORE.post(conv["id"], "bot", "已解除当前话题与会话的绑定。")
                else:
                    STORE.post(conv["id"], "bot", f"（模拟的 Bot）收到命令 `{line[len('/bot '):]}`。")
        self.posted(message)

    def dirs(self) -> None:
        path = self.query().get("path") or ""
        machine = self.machine(self.query().get("machine"))
        if machine is None:
            return
        if machine != 1:
            clean = self.other_dir(machine, path)
            if clean is None or not self.link(machine):
                return
            tree = OTHER_TREE[STORE.machines[machine]["paths"]]
            key = next((k for k in tree if k.casefold() == clean.casefold()), None)
            parent = next((k for k in tree if any(k + sep + n == clean for sep in "/\\" for n in tree[k])), None)
            if key is None and parent is None:
                return self.error(404, "NOT_FOUND", service_texts.NO_DIRECTORY)
            return self.send_json(200, {"path": key or clean, "dirs": sorted(tree.get(key or clean, [])), "cut": False})
        if (not path.startswith("/") or path.startswith("//") or path != posixpath.normpath(path) or len(path) > 1000
                or (path != "/" and path.endswith("/"))):
            return self.error(400, "BAD_REQUEST", service_texts.BAD_CWD)
        if not (path + "/").startswith(WORKSPACE_ROOT) and path + "/" != WORKSPACE_ROOT:
            return self.error(403, "FORBIDDEN", service_texts.CWD_OUTSIDE)
        with STORE.lock:
            away, cut = STORE.bot_away, STORE.dirs_cut
        if away:
            return self.error(502, "BOT_AWAY", "Bot 没有连上，请稍后再试")
        if not dir_exists(path):
            return self.error(404, "NOT_FOUND", service_texts.NO_DIRECTORY)
        names = sorted(DIR_TREE.get(path, []), key=lambda n: (n.startswith("."), n.casefold()))
        self.send_json(200, {"path": path, "dirs": names, "cut": cut})

    def choices(self) -> None:
        machine = self.machine(self.query().get("machine"))
        if machine is None or not self.link(machine):
            return
        if machine == 1:
            return self.send_json(200, CHOICES)
        self.send_json(200, dict(CHOICES, **OTHER_CHOICES[STORE.machines[machine]["paths"]]))

    def sessions(self) -> None:
        query = self.query()
        if STORE.member:
            return self.error(403, "FORBIDDEN", service_texts.OWNER_ONLY)
        backend, words = query.get("backend") or None, query.get("q", "")
        if backend not in (None, *BACKENDS):
            return self.error(400, "BAD_REQUEST", service_texts.BAD_BACKEND)
        try:
            limit, offset = int(query.get("limit", "30")), int(query.get("offset", "0"))
        except ValueError:
            return self.error(400, "BAD_REQUEST", "参数不对。")
        machine = self.machine(query.get("machine"))
        if machine is None or not self.link(machine):
            return
        if machine != 1:
            now = STORE.clock.now()
            found = [{"backend": kind, "session_id": sid, "title": title, "cwd": cwd, "last_ts": now - days * 86400,
                      "topic": None, "conversation": None, "bound": False}
                     for kind, sid, title, cwd, days in OTHER_SESSIONS[STORE.machines[machine]["paths"]]
                     if (backend is None or kind == backend) and words.lower() in (title + "\n" + cwd).lower()]
            with STORE.lock:
                STORE.counters["sessions"].append({"q": words, "backend": backend, "offset": offset, "machine": machine})
            return self.send_json(200, {"sessions": found[offset:offset + limit], "has_more": False})
        with STORE.lock:
            STORE.counters["sessions"].append({"q": words, "backend": backend, "offset": offset})
            now = STORE.clock.now()
            taken = {s["session_id"]: conv_id for conv_id, s in STORE.sessions.items() if s.get("attached")}
            found = []
            for kind, session_id, title, cwd, days, conv_id in SESSIONS:
                if backend is not None and kind != backend:
                    continue
                if words.lower() not in (title + "\n" + (cwd or "")).lower():
                    continue
                mine = taken.get(session_id, conv_id)
                found.append({"backend": kind, "session_id": session_id, "title": title, "cwd": cwd,
                              "last_ts": now - days * 86400, "topic": None if mine is None else f"话题 {mine}",
                              "conversation": mine or None, "bound": mine is not None})
            slow = STORE.slow_sessions and offset == 0
            page = [] if slow else found[offset:offset + limit]
            STORE.slow_sessions = False
            self.send_json(200, {"sessions": page, "has_more": slow or offset + len(page) < len(found)})

    def attach(self) -> None:
        data = self.read_json()
        if data is None:
            return
        if STORE.member:
            return self.error(403, "FORBIDDEN", service_texts.OWNER_ONLY)
        machine = self.machine(data.get("machine"))
        if machine is None:
            return
        backend, session_id, title = data.get("backend"), data.get("session_id"), data.get("title")
        try:
            service_actions.backend_of(backend)
            line = service_actions.attach_line(backend, session_id)
        except Refused as refused:
            return self.error(refused.status, refused.code, refused.message)
        if title is not None and (not isinstance(title, str) or not 1 <= len(" ".join(title.split())) <= TITLE_MAX):
            return self.error(400, "BAD_REQUEST", f"标题须为 1 到 {TITLE_MAX} 个字，不能换行")
        with STORE.lock:
            taken = {c["title"].casefold() for c in STORE.convs.values() if not c["archived"]}
            name = " ".join(title.split()) if title else ""
            if name and name.casefold() in taken:
                return self.error(400, "BAD_REQUEST", "已经有同名的会话")
            if not name:
                base = f"{backend} {session_id[:8].lower()}"
                name = next(n for n in (base if i == 1 else f"{base} {i}" for i in range(1, 10000))
                            if n.casefold() not in taken)
            known = next((s for s in SESSIONS if s[1] == session_id.lower() and s[0] == backend), None)
            if machine != 1:
                other = next((s for s in OTHER_SESSIONS[STORE.machines[machine]["paths"]]
                              if s[1] == session_id.lower() and s[0] == backend), None)
                known = other + (None,) if other else None
            holder = next((c for c, s in STORE.sessions.items() if s.get("attached") and s["session_id"] == session_id.lower()),
                          known[5] if known else None)
            conv = STORE.add_conv(name, backend, None, STORE.clock.now(), machine=machine)
            STORE.conv_changed(conv)
            STORE.sessions[conv["id"]].update(bound=False, line=line, session_id=None)
            STORE.post(conv["id"], "me", line, kind="action", action="attach")
            away = STORE.away(machine)
            if away:
                pass
            elif known is None:
                STORE.post(conv["id"], "bot", "没有找到这个会话。")
            elif holder is not None:
                STORE.post(conv["id"], "bot", f"该会话已绑定到话题「话题 {holder}」。")
            else:
                STORE.sessions[conv["id"]].update(bound=True, session_id=session_id.lower(), attached=True)
                STORE.post(conv["id"], "bot", f"已接上 {BACKENDS[backend]} 会话「{known[2][:60]}」，共 12 轮，目录 `{known[3]}`。")
            self.send_json(200, {"conversation": dict(conv), **({"bot_away": True} if away else {})})

    def history(self) -> None:
        query = self.query()
        conv = self.conversation(query.get("conversation"))
        if conv is None or self.is_board(conv):
            return
        before = query.get("before") or None
        try:
            limit = min(50, max(1, int(query.get("limit", "20"))))
        except ValueError:
            return self.error(400, "BAD_REQUEST", "参数不对。")
        if before is not None and len(before) > 500:
            return self.error(400, "BAD_REQUEST", service_texts.BAD_FIELD.format(name="before"))
        if not self.link(conv["machine"]):
            return
        if before is not None and not (before.isascii() and before.isdigit()):
            return self.error(502, "BOT_ERROR", "before is not a cursor of this operation")
        with STORE.lock:
            STORE.counters["history"].append({"conversation": conv["id"], "before": before})
            session = STORE.sessions[conv["id"]]
            total = 0 if not session["bound"] else ATTACHED_TURNS if session.get("attached") else RECORD_TURNS.get(conv["id"], 0)
        start = total if before is None else min(int(before), total)
        first = max(0, start - limit)
        self.send_json(200, {"turns": [record_turn(n) for n in range(first + 1, start + 1)],
                             "before": str(first) if first > 0 else None})

    def usage(self) -> None:
        if STORE.member:
            return self.error(403, "FORBIDDEN", service_texts.OWNER_ONLY)
        machine = self.machine(self.query().get("machine"))
        if machine is None or not self.link(machine):
            return
        if machine != 1:
            text = f"**{STORE.machines[machine]['name']}** 的用量\n\n| 账号 | 5 小时窗口 |\n|---|---:|\n| a | 12% |"
            return self.send_json(200, {"text": text, "at": STORE.clock.now(), "pending": False})
        with STORE.lock:
            STORE.counters["usage"] += 1
            if STORE.usage_pending > 0:
                STORE.usage_pending -= 1
                had = STORE.usage_read
                return self.send_json(200, {"text": USAGE_TEXT if had else "", "at": STORE.clock.now() - 600 if had else None,
                                            "pending": True})
            STORE.usage_read = True
            self.send_json(200, {"text": USAGE_TEXT, "at": STORE.clock.now(), "pending": False})

    def version(self) -> None:
        if STORE.member:
            return self.error(403, "FORBIDDEN", service_texts.OWNER_ONLY)
        with STORE.lock:
            STORE.counters["version"] += 1
            release = STORE.rel_release
            waiting = bool(release) and release.get("state") in ("asked", "running")
            if waiting:
                repo: dict = {"state": "busy"}
            elif STORE.bot_away:
                repo = {"state": "bot_away"}
            else:
                repo = STORE.rel_repo
            now = STORE.clock.now()
            for commit in (repo.get("head"), STORE.rel_previous):
                if isinstance(commit, str):
                    STORE.rel_offered[commit] = now
            data = {"installed": STORE.rel_installed, "repo": repo, "previous": STORE.rel_previous,
                    "release": dict(release) if release else None}
            slow = STORE.rel_version_slow
        if slow:
            time.sleep(slow)
        self.send_json(200, data)

    def release(self) -> None:
        data = self.read_json()
        if data is None:
            return
        with STORE.lock:
            if STORE.member:
                return self.error(403, "FORBIDDEN", service_texts.OWNER_ONLY)
            commit, code = data.get("commit"), data.get("code")
            if not (isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit)):
                return self.error(400, "BAD_REQUEST", service_texts.BAD_FIELD.format(name="commit"))
            if not (isinstance(code, str) and re.fullmatch(r"[0-9]{6}", code)):
                return self.error(400, "BAD_REQUEST", service_texts.BAD_FIELD.format(name="code"))
            STORE.counters["release_codes"].append(code)
            now = STORE.clock.now()
            if STORE.rel_installed is None:
                return self.error(409, "NOT_INSTALLED", "这不是安装好的版本，不能从页面发布。")
            offered = STORE.rel_offered.get(commit)
            if offered is None or now - offered > RELEASE_OFFER_SECONDS or commit == STORE.rel_installed:
                return self.error(400, "NOT_OFFERED", "这个版本不是页面刚才给出的，请刷新后再试。")
            release = STORE.rel_release
            if release and release.get("state") in ("asked", "running"):
                return self.error(409, "IN_PROGRESS", "已经有一次发布在进行。")
            if STORE.rel_refuse:
                refuse, STORE.rel_refuse = STORE.rel_refuse, None
                return self.error(int(refuse.get("status", 409)), str(refuse.get("code", "IN_PROGRESS")),
                                  str(refuse.get("error", "")))
            if STORE.verify == "gone":
                return self.error(401, "LOGIN", service_texts.LOGIN)
            if STORE.verify == "locked":
                return self.error(429, "TOO_MANY", service_texts.CODE_LOCKED)
            if code != "123456":
                return self.error(403, "REVERIFY", service_texts.CODE_WRONG)
            STORE.rel_release = {"commit": commit, "state": "asked", "asked_at": int(now), "finished_at": None,
                                 "went_back": None, "tail": ""}
            STORE.counters["releases"].append(commit)
            slow = STORE.rel_slow
            lose, STORE.rel_lose = STORE.rel_lose, False
        if slow:
            time.sleep(slow)
        if lose:
            body = b"<html><body><h1>502 Bad Gateway</h1></body></html>"
            self.send_response(502)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_json(200, {"ok": True})


    def refuse_body(self, status: int, code: str, text: str, **extra) -> None:
        self.close_connection = True
        body = json.dumps({"error": text, "code": code, **extra}, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.common_headers()
        self.end_headers()
        self.wfile.write(body)

    def upload_checks(self, size: int) -> bool:
        if STORE.upload_refuse == 507:
            self.refuse_body(507, "STORAGE_FULL", service_texts.STORAGE_FULL)
            return False
        if STORE.upload_refuse:
            self.refuse_body(STORE.upload_refuse, "INTERNAL", service_texts.SAVE_FAILED)
            return False
        if size > STORE.max_upload_bytes:
            self.refuse_body(413, "TOO_LARGE", service_texts.FILE_TOO_LARGE)
            return False
        return True

    def upload_whole(self) -> None:
        name = self.query().get("name", "")
        length = self.headers.get("Content-Length")
        if not name:
            return self.refuse_body(400, "BAD_REQUEST", service_texts.NO_FILE_NAME)
        if length is None:
            return self.refuse_body(411, "LENGTH_REQUIRED", service_texts.LENGTH_REQUIRED)
        if not self.upload_checks(int(length)):
            return
        data = self.rfile.read(int(length))
        if STORE.upload_delay:
            time.sleep(STORE.upload_delay)
        row = STORE.store_upload(name, data, "me")
        with STORE.lock:
            STORE.counters["uploads"].append({"name": row["name"], "size": row["size"], "route": "whole", "parts": 1})
        self.send_json(200, service_uploads.upload_view(row))

    def upload_start(self) -> None:
        data = self.read_json()
        if data is None:
            return
        name, size = data.get("name"), data.get("size")
        if not isinstance(name, str) or not name:
            return self.error(400, "BAD_REQUEST", service_texts.NO_FILE_NAME)
        if type(size) is not int or size < 1:
            return self.error(400, "BAD_REQUEST", service_texts.BAD_FILE_SIZE)
        with STORE.lock:
            if STORE.upload_refuse == 507:
                return self.error(507, "STORAGE_FULL", service_texts.STORAGE_FULL)
            if STORE.upload_refuse:
                return self.error(STORE.upload_refuse, "INTERNAL", service_texts.SAVE_FAILED)
            if size > STORE.max_upload_bytes:
                return self.error(413, "TOO_LARGE", service_texts.FILE_TOO_LARGE)
            handle = f"mock-upload-{len(STORE.resumable) + 1}-{STORE.epoch}"
            STORE.resumable[handle] = {"name": name, "size": size, "data": b"", "done": None, "parts": 0}
            chunk = STORE.upload_chunk
        self.send_json(200, {"id": handle, "offset": 0, "size": size, "chunk": chunk})

    def upload_part(self) -> None:
        query = self.query()
        length = int(self.headers.get("Content-Length") or 0)
        with STORE.lock:
            record = STORE.resumable.get(query.get("id", ""))
            if record is None:
                return self.refuse_body(404, "NO_UPLOAD", service_texts.UPLOAD_GONE)
            if record["done"] is not None:
                self.drain()
                return self.send_json(200, record["done"])
            if query.get("offset") != str(len(record["data"])):
                return self.refuse_body(409, "OFFSET", service_texts.BAD_OFFSET, offset=len(record["data"]))
            if length < 1 or len(record["data"]) + length > record["size"]:
                return self.refuse_body(400, "BAD_REQUEST", service_texts.BAD_PART_LENGTH)
            broken = STORE.fail_parts > 0
            if broken:
                STORE.fail_parts -= 1
                STORE.counters["parts_broken"] += 1
        body = self.rfile.read(length)
        if STORE.upload_delay:
            time.sleep(STORE.upload_delay)
        if broken:
            return self.error(500, "INTERNAL", service_texts.SAVE_FAILED)
        with STORE.lock:
            if STORE.resumable.get(query.get("id", "")) is not record:
                return self.error(404, "NO_UPLOAD", service_texts.UPLOAD_GONE)
            record["data"] += body
            record["parts"] += 1
            if len(record["data"]) < record["size"]:
                return self.send_json(200, {"offset": len(record["data"])})
            row = STORE.store_upload(record["name"], record["data"], "me")
            record["done"] = {"done": True, **service_uploads.upload_view(row)}
            STORE.counters["uploads"].append({"name": row["name"], "size": row["size"], "route": "parts",
                                              "parts": record["parts"]})
            self.send_json(200, record["done"])

    def upload_state(self) -> None:
        with STORE.lock:
            record = STORE.resumable.get(self.query().get("id", ""))
            if record is None:
                return self.error(404, "NO_UPLOAD", service_texts.UPLOAD_GONE)
            if record["done"] is not None:
                return self.send_json(200, record["done"])
            self.send_json(200, {"offset": len(record["data"]), "size": record["size"]})

    def upload_cancel(self) -> None:
        data = self.read_json()
        if data is None:
            return
        with STORE.lock:
            record = STORE.resumable.get(data.get("id")) if isinstance(data.get("id"), str) else None
            if record is not None and record["done"] is None:
                del STORE.resumable[data["id"]]
                STORE.counters["upload_cancels"] += 1
        self.send_json(200, {})

    def user_upload(self, path: str) -> None:
        parsed = service_uploads.parse_url(path)
        with STORE.lock:
            row = next((r for r in STORE.uploads.values() if parsed and r["path_id"] == parsed[0]), None)
        if STORE.login_gone:
            return self.error(401, "LOGIN", "请重新登录。")
        if row is None:
            return self.error(404, "NOT_FOUND", service_texts.NO_FILE)
        content_type, inline = service_uploads.content_type_for(row["name"])
        inline = inline and self.query().get("download") != "1"
        quoted = urllib.parse.quote(row["name"], safe="")
        data = row["data"]
        span = service_uploads.byte_range(self.headers.get_all("Range") or [], len(data))
        if span is False:
            return self.error(416, "RANGE_NOT_SATISFIABLE", service_texts.BAD_RANGE)
        first, last = span or (0, len(data) - 1)
        self.send_response(206 if span else 200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Disposition", f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quoted}")
        self.send_header("Accept-Ranges", "bytes")
        if span:
            self.send_header("Content-Range", f"bytes {first}-{last}/{len(data)}")
        self.send_header("Content-Length", str(last - first + 1))
        for key, value in service_uploads.UPLOAD_HEADERS:
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data[first:last + 1])

    def buttons(self) -> None:
        raw = self.query().get("conversation")
        if raw is None:
            return self.error(400, "BAD_REQUEST", "conversation 无效")
        conv = self.conversation(raw)
        if conv is None:
            return
        with STORE.lock:
            owner = not STORE.member
            custom = []
            for button in STORE.custom if conv["backend"] is not None else []:
                if conv["backend"] not in button.get("backends", service_actions.BACKENDS):
                    continue
                if not owner and service_actions.typed_command(button["text"]) is not None:
                    continue
                custom.append({"label": button["label"], "text": button["text"], "confirm": bool(button.get("confirm"))})
            builtin = service_actions.buttons_for(conv["backend"], owner=owner)
            for row in builtin:
                if row["name"] == "send":
                    row["files"] = list(dict.fromkeys(
                        file["path"] for m in reversed(STORE.messages) if m["conversation"] == conv["id"]
                        for file in m.get("files", []) if "path" in file))[:60]
                elif row["name"] == "board":
                    row["boards"] = [{"id": c["id"], "title": c["title"]} for c in STORE.convs.values() if c.get("board") and not c["archived"]]
            builtin = [row for row in builtin if row.get("boards") != []]
        self.send_json(200, {"builtin": builtin, "custom": custom})

    def link(self, machine: int = 1) -> bool:
        if STORE.machines.get(machine, {}).get("removed"):
            self.error(409, "MACHINE_REMOVED", MACHINE_REMOVED_TEXT)
            return False
        if STORE.away(machine):
            self.error(502, "BOT_AWAY", "Bot 没有连上，请稍后再试")
            return False
        return True

    def info(self) -> None:
        conv = self.conversation(self.query().get("conversation"))
        if conv is None or self.is_board(conv) or not self.link(conv["machine"]):
            return
        with STORE.lock:
            STORE.counters["info"] += 1
            session = dict(STORE.sessions[conv["id"]])
            queued = sum(1 for c, _m, _t in STORE.waiting if c == conv["id"])
        if not session["bound"]:
            keys = ("backend", "session_id", "cwd", "model", "effort", "permission", "keepalive", "context",
                    "account", "state")
            return self.send_json(200, {"bound": False, **dict.fromkeys(keys), "queued": 0})
        backend = conv["backend"]
        self.send_json(200, {
            "bound": True, "backend": backend, "session_id": session["session_id"], "cwd": conv["cwd"],
            "model": session["model"], "effort": session["effort"],
            "permission": None if backend == "codex" else "auto",
            "keepalive": "unavailable" if backend == "antigravity" else "off",
            "context": {"used": 41200, "limit": 167000} if backend == "claude" else
                       {"used": 8800, "limit": None} if backend == "codex" else None,
            "account": "a" if backend == "claude" else backend,
            "state": "running" if conv["busy"] else "idle", "queued": queued,
            **({"hears_audio": True} if backend == "antigravity" else {}),
            **({} if STORE.member else {"boards": sorted(session.get("boards", ()))}),
        })

    def retry(self) -> None:
        data = self.read_json()
        if data is None:
            return
        conv = self.conversation(data.get("conversation"))
        if conv is None:
            return
        if self.no_session(conv):
            return
        if self.removed(conv):
            return
        with STORE.lock:
            session = STORE.sessions[conv["id"]]
            if not session["line"]:
                return self.error(409, "NO_LINE", "这个会话是早先建的，没有留下建会话用的那条命令，不能重试；可以把它归档，再新建一个")
            if not self.link(conv["machine"]):
                return
            if session["bound"]:
                return self.error(409, "BOUND", "这个会话已经有 Bot 的会话了，不用重试")
            message = STORE.post(conv["id"], "me", session["line"], kind="action",
                                 action="attach" if session["line"].startswith("/bot attach ") else "new")
            STORE.counters["retries"].append(conv["id"])
            make_session(conv["id"])
        self.posted(message)

    def rename(self) -> None:
        data = self.read_json()
        if data is None:
            return
        conv = self.conversation(data.get("conversation"))
        if conv is None:
            return
        title = " ".join(data["title"].split()) if isinstance(data.get("title"), str) else ""
        if not 1 <= len(title) <= TITLE_MAX:
            return self.error(400, "BAD_REQUEST", f"标题须为 1 到 {TITLE_MAX} 个字，不能换行")
        if conv["backend"] is None and not conv.get("board"):
            return self.error(409, "NOTICES", NOTICES_TEXT)
        with STORE.lock:
            if title != conv["title"]:
                if any(c is not conv and not c["archived"] and c["title"].casefold() == title.casefold()
                       for c in STORE.convs.values()):
                    return self.error(400, "BAD_REQUEST", "已经有同名的会话")
                conv["title"] = title
                STORE.conv_changed(conv)
                if conv.get("board"):
                    return self.send_json(200, {"conversation": dict(conv)})
                STORE.post(conv["id"], "me", f"/bot rename {title}", kind="action", action="rename")
                if not STORE.away(conv["machine"]) and STORE.sessions[conv["id"]]["bound"]:
                    STORE.post(conv["id"], "bot", f"会话已改名为「{title}」。")
            self.send_json(200, {"conversation": dict(conv)})

    def archive(self) -> None:
        data = self.read_json()
        if data is None:
            return
        conv = self.conversation(data.get("conversation"))
        if conv is None:
            return
        if not isinstance(data.get("archived"), bool):
            return self.error(400, "BAD_REQUEST", "archived 无效")
        with STORE.lock:
            if conv["archived"] and not data["archived"] and conv["title"].casefold() in {
                    c["title"].casefold() for c in STORE.convs.values() if not c["archived"]}:
                return self.error(400, "BAD_REQUEST", service_texts.TITLE_TAKEN_OUT)
            if conv["archived"] != data["archived"]:
                conv["archived"] = data["archived"]
                if conv["archived"]:
                    conv["pinned"], conv["pinned_ts"] = False, None
                STORE.conv_changed(conv)
            self.send_json(200, {"conversation": dict(conv)})

    def pin(self) -> None:
        data = self.read_json()
        if data is None:
            return
        if not isinstance(data.get("pinned"), bool):
            return self.error(400, "BAD_REQUEST", service_texts.BAD_FIELD.format(name="pinned"))
        conv = self.conversation(data.get("conversation"))
        if conv is None:
            return
        with STORE.lock:
            if conv["pinned"] != data["pinned"]:
                if data["pinned"]:
                    if conv["archived"]:
                        return self.error(409, "ARCHIVED", service_texts.PIN_ARCHIVED)
                    if sum(1 for c in STORE.convs.values() if c["pinned"]) >= MAX_PINNED:
                        return self.error(409, "PIN_LIMIT", service_texts.PIN_LIMIT.format(most=MAX_PINNED))
                conv["pinned"] = data["pinned"]
                conv["pinned_ts"] = STORE.clock.now() if data["pinned"] else None
                STORE.conv_changed(conv)
            self.send_json(200, {"conversation": dict(conv)})

    def read(self) -> None:
        data = self.read_json()
        if data is None:
            return
        conv = self.conversation(data.get("conversation"))
        if conv is None:
            return
        with STORE.lock:
            STORE.counters["read"].append(conv["id"])
            if conv["unread"]:
                conv["unread"] = False
                STORE.conv_changed(conv)
        self.send_json(200, {})

    def events(self) -> None:
        with STORE.lock:
            if STORE.refuse_stream:
                return self.error(503, "INTERNAL", "事件流暂时不可用。")
            q: queue.Queue = queue.Queue()
            STORE.streams.append(q)
            STORE.counters["stream_opens"] += 1
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.common_headers()
            self.end_headers()
            self.wfile.write(b": hello\n\n")
            self.wfile.flush()
            while True:
                try:
                    item = q.get(timeout=PING)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                if item is None:
                    break
                kind, data = item
                self.wfile.write(f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            with STORE.lock:
                if q in STORE.streams:
                    STORE.streams.remove(q)
            self.close_connection = True


    def mock(self, path: str) -> None:
        data = self.read_json()
        if data is None:
            return
        if path == "/__mock/set":
            if data.get("seed") not in (None, "default", "readme", "design"):
                return self.error(400, "BAD_REQUEST", "seed: \"default\", \"readme\" or \"design\"")
            if data.get("readme_answer"):
                if STORE.seed_name != "readme":
                    return self.error(409, "CONFLICT", "readme_answer needs the readme seed")
                mock_readme.finish(sys.modules[__name__], STORE)
            with STORE.lock:
                if "seed" in data:
                    for turn in STORE.turns.values():
                        turn.set()
                    STORE.reset(seed=data["seed"] or "default")
                if "step" in data:
                    STORE.step = float(data["step"])
                for knob in ("login_gone", "refuse_stream", "member", "fresh", "slow_sessions", "search_cut", "dirs_cut"):
                    if knob in data:
                        setattr(STORE, knob, bool(data[knob]))
                if "verify" in data:
                    STORE.verify = str(data["verify"])
                for knob in ("upload_chunk", "fail_parts", "upload_refuse", "max_upload_bytes"):
                    if knob in data:
                        setattr(STORE, knob, int(data[knob]))
                if "upload_delay" in data:
                    STORE.upload_delay = float(data["upload_delay"])
                if "language" in data:
                    STORE.language = data["language"] if data["language"] in ("zh", "en") else None
                if "me_cut" in data:
                    STORE.me_cut = int(data["me_cut"])
                if "usage_pending" in data:
                    STORE.usage_pending = int(data["usage_pending"])
                if "session_days" in data:
                    STORE.session_days = None if data["session_days"] is None else float(data["session_days"])
                if "device_age_days" in data:
                    STORE.device_age_days = float(data["device_age_days"])
                if "bot_away" in data:
                    set_bot_away(bool(data["bot_away"]))
                if data.get("refuse_stream"):
                    STORE.drop_streams()
            return self.send_json(200, {})
        if path == "/__mock/drop":
            return self.send_json(200, {"dropped": STORE.drop_streams()})
        if path == "/__mock/release":
            with STORE.lock:
                for key, attr in (("installed", "rel_installed"), ("repo", "rel_repo"), ("previous", "rel_previous"),
                                  ("refuse", "rel_refuse"), ("new_build", "new_build"), ("slow", "rel_slow"),
                                  ("lose", "rel_lose"), ("version_slow", "rel_version_slow")):
                    if key in data:
                        setattr(STORE, attr, data[key])
                if "release" in data:
                    given = data["release"]
                    STORE.rel_release = None if given is None else dict(STORE.rel_release or {}, **given)
                if "down" in data:
                    STORE.down = bool(data["down"])
                    if STORE.down:
                        STORE.drop_streams()
            return self.send_json(200, {})
        if path == "/__mock/reset":
            with STORE.lock:
                for turn in STORE.turns.values():
                    turn.set()
                STORE.reset()
            return self.send_json(200, {})
        if path == "/__mock/asks":
            try:
                return self.send_json(200, mock_asks.route(STORE, data))
            except (KeyError, TypeError, ValueError) as exc:
                return self.error(400, "BAD_REQUEST", f"mock_asks: {exc!r}")
        if path == "/__mock/worker":
            with STORE.lock:
                conv = STORE.worker(data.get("of"), int(data.get("number", 1)), str(data.get("state", "")),
                                    data.get("busy"), data.get("title"))
                STORE.conv_changed(conv)
            return self.send_json(200, {"id": conv["id"]})
        if path == "/__mock/workers":
            with STORE.lock:
                made = STORE.many_workers(data.get("of"), int(data.get("count", 12)))
                for conv in made:
                    STORE.conv_changed(conv)
            return self.send_json(200, {"ids": [conv["id"] for conv in made]})
        if path == "/__mock/say":
            conv = self.conversation(data.get("conversation"))
            if conv is None:
                return
            message = STORE.post(conv["id"], "bot", str(data.get("content", "")), kind=str(data.get("kind", "")),
                                 files=data.get("files"))
            return self.send_json(200, {"id": message["id"]})
        if path in ("/__mock/edit", "/__mock/react"):
            with STORE.lock:
                message = next((m for m in STORE.messages if m["id"] == data.get("id")), None)
            if message is None:
                return self.error(404, "NOT_FOUND", "没有这条消息。")
            if path == "/__mock/edit":
                STORE.edit(message, str(data.get("content", "")))
            else:
                STORE.react(message, [str(name) for name in data.get("reactions", [])])
            return self.send_json(200, {})
        if path == "/__mock/conversation":
            conv = self.conversation(data.get("id"))
            if conv is None:
                return
            with STORE.lock:
                for key in ("bound", "line"):
                    if key in data:
                        STORE.sessions[conv["id"]][key] = data[key]
                changed = [key for key in ("title", "busy", "unread", "archived", "asks_open") if key in data]
                for key in changed:
                    conv[key] = data[key]
                if changed:
                    STORE.conv_changed(conv)
            return self.send_json(200, {})
        if path == "/__mock/buttons":
            with STORE.lock:
                STORE.custom = [dict(item) for item in data.get("custom", [])]
            return self.send_json(200, {})
        if path == "/__mock/device":
            STORE.publish("device", {"what": "enrolled", "device": {"id": 9, "name": str(data.get("name", ""))},
                                     "ts": STORE.clock.now()})
            return self.send_json(200, {})
        if path == "/__mock/file":
            text = data.get("text")
            content = text.encode() if isinstance(text, str) else bytes(int(data.get("size", 0)))
            if "made" in data:
                content = mock_files.make(data)
                if content is None:
                    return self.error(400, "BAD_REQUEST", "made: one of " + ", ".join(mock_files.MADE))
            row = STORE.store_upload(str(data.get("name", "file")), content, "bot")
            return self.send_json(200, service_uploads.upload_view(row))
        if path == "/__mock/machine":
            with STORE.lock:
                machine_id = int(data.get("id", 0))
                if not 1 <= machine_id <= 9:
                    return self.error(400, "BAD_REQUEST", "机器的 id 是 1 到 9。")
                machine = STORE.machines.get(machine_id)
                listed = machine is None
                if machine is None:
                    machine = STORE.machines[machine_id] = {"id": machine_id, "name": f"机器 {machine_id}", "away": False,
                                                            "removed": False, "paths": "posix"}
                if "paths" in data:
                    machine["paths"] = "windows" if data["paths"] == "windows" else "posix"
                for key in ("name", "removed"):
                    if key in data and data[key] != machine[key]:
                        machine[key] = str(data[key]) if key == "name" else bool(data[key])
                        listed = True
                if listed:
                    STORE.publish("machines", {"machines": STORE.machines_view()})
                if "away" in data:
                    set_bot_away(bool(data["away"]), machine_id)
            return self.send_json(200, {"machines": STORE.machines_view()})
        if path == "/__mock/absent":
            with STORE.lock:
                STORE.absent = {str(item) for item in data.get("dirs", [])}
            return self.send_json(200, {})
        self.error(404, "NOT_FOUND", "没有这个地址。")


    def serve_static(self, path: str) -> None:
        if path == "/":
            rel = "index.html"
        elif path in ("/sw.js", "/manifest.webmanifest"):
            rel = path[1:]
        elif path.startswith("/static/"):
            rel = urllib.parse.unquote(path[len("/static/"):])
        else:
            return self.error(404, "NOT_FOUND", "没有这个地址。")
        target = (STATIC / rel).resolve()
        if STATIC not in target.parents or not target.is_file():
            return self.error(404, "NOT_FOUND", "没有这个地址。")
        types = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8", ".png": "image/png", ".svg": "image/svg+xml",
                 ".md": "text/plain; charset=utf-8", ".txt": "text/plain; charset=utf-8",
                 ".webmanifest": "application/manifest+json", ".woff2": "font/woff2"}
        body = named_in(STORE.language or "zh", STORE.app_name(), rel, target.read_bytes())
        if STORE.new_build:
            if rel == "index.html":
                body = body.replace(b"<html ", b'<html data-build="new" ', 1)
            elif rel == "js/config.js":
                body += b"\nglobalThis.__mockBuild = 'new';\n"
            elif rel == "sw.js":
                body += b"\n// mock: a new build\n"
        self.send_page(body, types.get(target.suffix, "application/octet-stream"))


def main() -> None:
    global STORE, PING, DEFAULT_STEP, DEFAULT_LANGUAGE, SEED_WORKERS
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=0, help="0 picks a free port")
    parser.add_argument("--step", type=float, default=1.2, help="seconds between the Bot's steps")
    parser.add_argument("--ping", type=float, default=20.0, help="seconds between the event stream's comment lines")
    parser.add_argument("--now", type=float, default=None, help="the mock's clock starts at this epoch second")
    parser.add_argument("--language", choices=("zh", "en"), default=None,
                        help="GET /c/me's app.language and the canned Bot's words (absent: as a service before the setting)")
    parser.add_argument("--workers", type=int, default=0,
                        help="the first conversation has this many workers, in mixed states (the list's fold)")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    PING, DEFAULT_STEP, DEFAULT_LANGUAGE, SEED_WORKERS = args.ping, args.step, args.language, args.workers
    Handler.verbose = args.verbose
    STORE = Store(Clock(args.now))
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.daemon_threads = True
    print(f"PORT {server.server_address[1]}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
