
from __future__ import annotations

import json
import locale
import os
import stat
import sys
import time
import uuid
from pathlib import Path

if __package__:
    from . import spool

SEND_ENV = "ZCB_SEND_DIR"
LANGUAGE_ENV = "ZCB_LANGUAGE"
COMMAND = "agent-say"
FORMER = "zcb-say"
CALLED = str(sys._xoptions.get("called", COMMAND))
ASK, TAKEN, ANSWER, PARTIAL = ".say", ".say-taken", ".say-answer", ".say-tmp"
TAKE_SECONDS = 20.0
DONE_SECONDS = 60.0
POLL_SECONDS = 0.1
MAX_CHARS = 20_000
MAX_BYTES = 6 * MAX_CHARS + 1024
STALE_SECONDS = TAKE_SECONDS + DONE_SECONDS + 20.0

USAGE = (
    "用法：{called} 文字…   或者   {called} <<'EOF'（多行、带引号或反引号的文字从标准输入给）\n"
    "PowerShell 没有 <<'EOF'，多行用管道：@'（换行）多行文字（换行）'@ | {called}"
    "（Windows PowerShell 5.1 先运行 $OutputEncoding = [Text.UTF8Encoding]::new()，不然中文会变成问号）\n"
    "把任务中途要对用户说的话交给 Bot：和你中途写的正文一样处理（显示在进度里；以「答：」开头的作为对用户中途消息的回答"
    "单独发出；❓ 开头的行进「待你处理」卡片）。工具调用前的长正文可能显示不出来，这条命令不会。只能在 Bot 跑的任务里用。"
)
HANDED = "已交给 Bot，用户看得到了（以「答：」开头的作为中途回答单独发出，❓ 开头的行进「待你处理」卡片）。"
OUTSIDE = "{called}：没有 {env}，只能在 Bot 跑的任务里用。"
NOTHING = "{called}：没有要说的话，什么都没发。"
TOO_LONG = "{called}：太长了（{count} 个字），最多 {limit} 个字，什么都没发。分几次说，或者写进文件用 agent-send 发。"
REFUSED = "{called}：{refusal}"
NOT_TAKEN = "{called}：Bot 在 {seconds} 秒内没有接收，这段话没有发出去。可以稍后再试，短的也可以直接写成正文。"
NO_ANSWER = "已交给 Bot（它接收了，但 {seconds} 秒内没有回话；不用重发）。"
EN = {
    USAGE: (
        "Usage: {called} text…   or   {called} <<'EOF' (several lines, or a text with quotes or backticks, on standard input)\n"
        "PowerShell has no <<'EOF'; pipe the lines in: @'(new line)the lines(new line)'@ | {called}"
        " (on Windows PowerShell 5.1 run $OutputEncoding = [Text.UTF8Encoding]::new() first, or characters outside ASCII turn into question marks)\n"
        "Hands the Bot something to tell the user in the middle of a task. It is treated like text you write mid-task: shown in "
        'the progress; a text that begins with "Answer:" is sent on its own as the answer to a message the user sent mid-task; '
        'lines that begin with ❓ go on the "Waiting on you" card. A long text before a tool call may not be shown; this command '
        "always is. Works only in a task the Bot runs."
    ),
    HANDED: 'Handed to the Bot; the user can see it now (a text that begins with "Answer:" is sent on its own as a mid-task '
            'answer; lines that begin with ❓ go on the "Waiting on you" card).',
    OUTSIDE: "{called}: {env} is not set. This works only in a task the Bot runs.",
    NOTHING: "{called}: there is no text; nothing was sent.",
    TOO_LONG: "{called}: too long ({count} characters). {limit} characters at most; nothing was sent. "
              "Say it in parts, or write it to a file and send that with agent-send.",
    REFUSED: "{called}: {refusal}",
    NOT_TAKEN: "{called}: the Bot did not take the text within {seconds} seconds; it was not sent. "
               "Try again later; a short one can also go into your reply as plain text.",
    NO_ANSWER: "Handed to the Bot (it took the text but did not answer within {seconds} seconds; no need to send it again).",
}


def say(template: str, **params: object) -> str:
    if os.environ.get(LANGUAGE_ENV) == "en":
        template = EN.get(template, template)
    return template.format(called=CALLED, **params)


def _stdin_text(data: bytes, *, windows: bool = os.name == "nt") -> str:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode(locale.getencoding() if windows else "utf-8", "replace")
    return text.replace("\r\n", "\n")


def main(argv: list[str] | None = None, *, take: float = TAKE_SECONDS, done: float = DONE_SECONDS) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args in (["-h"], ["--help"]):
        print(say(USAGE))
        return 0
    folder = os.environ.get(SEND_ENV)
    if not folder:
        print(say(OUTSIDE, env=SEND_ENV), file=sys.stderr)
        return 2
    if args and args != ["-"]:
        text = os.fsencode(" ".join(args)).decode("utf-8", "replace")
    elif sys.stdin is None or sys.stdin.isatty():
        print(say(USAGE))
        return 2
    else:
        raw = getattr(sys.stdin, "buffer", None)
        text = _stdin_text(raw.read()) if raw is not None else sys.stdin.read()
    text = text.strip()
    if not text:
        print(say(NOTHING), file=sys.stderr)
        return 2
    if len(text) > MAX_CHARS:
        print(say(TOO_LONG, count=len(text), limit=MAX_CHARS), file=sys.stderr)
        return 1
    spool = Path(folder)
    spool.mkdir(parents=True, exist_ok=True)
    stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}-{time.monotonic_ns() % 1_000_000}"
    ask = spool / f"{stamp}{ASK}"
    partial = spool / f"{stamp}{PARTIAL}"
    partial.write_text(json.dumps({"text": text, "created": time.time()}, ensure_ascii=False), encoding="utf-8")
    os.replace(partial, ask)
    answer = ask.with_suffix(ANSWER)
    started = time.monotonic()
    taken = False
    try:
        while True:
            if answer.is_file():
                refusal = answer.read_text(encoding="utf-8").strip()
                if refusal:
                    print(say(REFUSED, refusal=refusal), file=sys.stderr)
                    return 1
                print(say(HANDED))
                return 0
            waited = time.monotonic() - started
            if not taken and waited >= take:
                try:
                    ask.unlink()
                except FileNotFoundError:
                    taken = True
                else:
                    print(say(NOT_TAKEN, seconds=int(take)), file=sys.stderr)
                    return 1
            if taken and waited >= take + done:
                print(say(NO_ANSWER, seconds=int(done)))
                return 0
            time.sleep(POLL_SECONDS)
    finally:
        for leftover in (ask, ask.with_suffix(TAKEN), answer):
            try:
                leftover.unlink()
            except OSError:
                pass


def requests(root: Path) -> list[Path]:
    return spool.waiting(root, ASK)


def _read(path: Path) -> tuple[str | None, bool]:
    try:
        info = os.lstat(path)
    except OSError:
        return None, False
    if stat.S_ISREG(info.st_mode) and info.st_size > MAX_BYTES:
        return None, True
    data = spool.read(path, MAX_BYTES)
    try:
        text = json.loads(data.decode("utf-8")).get("text") if data is not None else None
    except (ValueError, AttributeError):
        return None, False
    if not isinstance(text, str) or not text.strip():
        return None, False
    return (None, True) if len(text) > MAX_CHARS else (text, False)


def take(request: Path) -> tuple[Path, str | None, bool] | None:
    taken = request.with_suffix(TAKEN)
    try:
        os.replace(request, taken)
    except OSError:
        return None
    if not spool.plain(taken):
        spool.drop(taken)
        return None
    return (taken, *_read(taken))


def answer(taken: Path, refusal: str = "") -> bool:
    if not spool.plain(taken):
        return False
    partial = taken.parent / f".{uuid.uuid4().hex}{PARTIAL}"
    try:
        handle = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
        try:
            os.write(handle, refusal.encode("utf-8"))
        finally:
            os.close(handle)
        os.replace(partial, taken.with_suffix(ANSWER))
    except OSError:
        try:
            os.unlink(partial)
        except OSError:
            pass
        return False
    try:
        taken.unlink()
    except OSError:
        pass
    return True


def sweep(root: Path, *, now: float | None = None) -> int:
    return spool.sweep(root, (ASK, TAKEN, ANSWER, PARTIAL), STALE_SECONDS, now=now)


def install(bin_dir: Path, python: str = sys.executable) -> Path:
    return spool.install(bin_dir, COMMAND, Path(__file__), former=FORMER, python=python)


if __name__ == "__main__":
    sys.exit(main())
