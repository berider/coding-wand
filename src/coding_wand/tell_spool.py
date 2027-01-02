
from __future__ import annotations

import json
import locale
import os
import stat
import sys
import time
import uuid
from pathlib import Path
from typing import Any

if __package__:
    from . import spool

SEND_ENV = "ZCB_SEND_DIR"
LANGUAGE_ENV = "ZCB_LANGUAGE"
COMMAND = "agent-tell"
FORMER = "zcb-tell"
CALLED = str(sys._xoptions.get("called", COMMAND))
ASK, TAKEN, ANSWER, PARTIAL = ".tell", ".tell-taken", ".tell-answer", ".tell-tmp"
MAX_CHARS = 8000
MAX_BYTES = 256 * 1024
TAKE_SECONDS = 20.0
DONE_SECONDS = 60.0
POLL_SECONDS = 0.1
STALE_SECONDS = 600.0

USAGE = (
    "用法：{called} --list                 列出能发给哪些会话（每行一个：名称、它的 CLI；在别的机器上的还有机器名）\n"
    "      {called} '会话名' 文字…         把这段文字提给那个会话\n"
    "      {called} '会话名' <<'EOF'       多行、带引号或反引号的文字从标准输入给\n"
    "      PowerShell 没有 <<'EOF'：@'（换行）多行文字（换行）'@ | {called} '会话名'\n"
    "把一段话提给机主的另一个会话（那边的 agent 会把它当作一条新消息来处理）。这条命令只是提出：机主"
    "同意了这一条，Bot 才会送过去；命令马上返回，不用等。只能在 Bot 跑的任务里用。"
)
OUTSIDE = "{called}：没有 {env}，只能在 Bot 跑的任务里用。"
NOTHING = "{called}：没有要发的文字，什么都没提出。"
TOO_LONG = "{called}：文字有 {count} 个字，超过 {limit} 个字的上限，没有提出；缩短后再试。"
NOT_TAKEN = "{called}：Bot 在 {seconds} 秒内没有接收，什么都没提出。可以稍后再试。"
NO_ANSWER = "{called}：Bot 接收了这条请求，但 {seconds} 秒内没有回话；提没提出不确定，不要重发，机主看得到在等他同意的那几条。"
EN = {
    USAGE: (
        "Usage: {called} --list                    the sessions that can be told, one per line: the name, its CLI, and the machine if it is another one\n"
        "       {called} '<session>' text…         propose this text for that session\n"
        "       {called} '<session>' <<'EOF'       several lines, or a text with quotes or backticks, on standard input\n"
        "       PowerShell has no <<'EOF': @'(new line)the lines(new line)'@ | {called} '<session>'\n"
        "Proposes a text for another session of the owner's (the agent there handles it as a new message). This command "
        "only proposes: the Bot passes the text on once the owner has agreed to this one. The command returns at once; "
        "do not wait. Works only in a task the Bot runs."
    ),
    OUTSIDE: "{called}: {env} is not set. This works only in a task the Bot runs.",
    NOTHING: "{called}: there is no text; nothing was proposed.",
    TOO_LONG: "{called}: the text has {count} characters, over the limit of {limit}; it was not proposed. Shorten it and try again.",
    NOT_TAKEN: "{called}: the Bot did not take the request within {seconds} seconds; nothing was proposed. Try again later.",
    NO_ANSWER: "{called}: the Bot took the request but did not answer within {seconds} seconds. It may or may not have been "
               "proposed; do not send it again. The owner can see the ones waiting for their OK.",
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
    if not args or args in (["-h"], ["--help"]):
        print(say(USAGE))
        return 0 if args else 2
    folder = os.environ.get(SEND_ENV)
    if not folder:
        print(say(OUTSIDE, env=SEND_ENV), file=sys.stderr)
        return 2
    if args == ["--list"]:
        request: dict[str, Any] = {"list": True}
    elif args[0].startswith("--") and args[0] != "--":
        print(say(USAGE))
        return 2
    elif args[0] == "--" and len(args) < 2:
        print(say(USAGE))
        return 2
    else:
        if args[0] == "--":
            args = args[1:]
        name = os.fsencode(args[0]).decode("utf-8", "replace")
        if len(args) > 1 and args[1:] != ["-"]:
            text = os.fsencode(" ".join(args[1:])).decode("utf-8", "replace")
        elif sys.stdin is None or sys.stdin.isatty():
            print(say(USAGE))
            return 2
        else:
            raw = getattr(sys.stdin, "buffer", None)
            text = _stdin_text(raw.read(MAX_BYTES + 1)) if raw is not None else sys.stdin.read(MAX_BYTES + 1)
        if not text.strip():
            print(say(NOTHING), file=sys.stderr)
            return 2
        if len(text.strip()) > MAX_CHARS:
            print(say(TOO_LONG, count=len(text.strip()), limit=MAX_CHARS), file=sys.stderr)
            return 1
        request = {"to": name, "text": text}
    spool = Path(folder)
    spool.mkdir(parents=True, exist_ok=True)
    stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}-{time.monotonic_ns() % 1_000_000}"
    ask = spool / f"{stamp}{ASK}"
    partial = spool / f"{stamp}{PARTIAL}"
    partial.write_text(json.dumps({**request, "created": time.time()}, ensure_ascii=False), encoding="utf-8")
    os.replace(partial, ask)
    answer = ask.with_suffix(ANSWER)
    started = time.monotonic()
    taken = False
    try:
        while True:
            if answer.is_file():
                ok, said = _said(answer)
                print(said, file=sys.stdout if ok else sys.stderr)
                return 0 if ok else 1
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
                print(say(NO_ANSWER, seconds=int(done)), file=sys.stderr)
                return 1
            time.sleep(POLL_SECONDS)
    finally:
        for leftover in (ask, ask.with_suffix(TAKEN), answer):
            try:
                leftover.unlink()
            except OSError:
                pass


def _said(answer: Path) -> tuple[bool, str]:
    raw = answer.read_text(encoding="utf-8")
    try:
        data = json.loads(raw)
        return data.get("ok") is True, str(data.get("text") or "").rstrip("\n")
    except (ValueError, AttributeError):
        return False, raw.rstrip("\n")


def _folders(root: Path) -> list[Path]:
    try:
        with os.scandir(root) as entries:
            return [Path(entry.path) for entry in entries if entry.is_dir(follow_symlinks=False)]
    except OSError:
        return []


def requests(root: Path) -> list[Path]:
    return sorted((ask for folder in _folders(root) for ask in folder.glob(f"*{ASK}")), key=lambda path: path.name)


def _read(path: Path) -> dict[str, Any] | None:
    try:
        handle = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    except OSError:
        return None
    try:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            return None
        data = os.read(handle, MAX_BYTES + 1)
    except OSError:
        return None
    finally:
        os.close(handle)
    try:
        said = json.loads(data.decode("utf-8"))
    except ValueError:
        return None
    return said if isinstance(said, dict) else None


def take(request: Path) -> tuple[Path, dict[str, Any] | None] | None:
    taken = request.with_suffix(TAKEN)
    try:
        os.replace(request, taken)
    except OSError:
        return None
    return taken, _read(taken)


def answer(taken: Path, ok: bool, text: str) -> bool:
    if not os.path.lexists(taken):
        return False
    partial = taken.parent / f".{uuid.uuid4().hex}{PARTIAL}"
    try:
        handle = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
        try:
            os.write(handle, json.dumps({"ok": bool(ok), "text": text}, ensure_ascii=False).encode("utf-8"))
        finally:
            os.close(handle)
        os.replace(partial, taken.with_suffix(ANSWER))
    except OSError:
        drop(partial)
        return False
    drop(taken)
    return True


def drop(path: Path) -> bool:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        try:
            path.rmdir()
        except OSError:
            return False
    return True


def sweep(root: Path, *, now: float | None = None) -> int:
    cutoff = (time.time() if now is None else now) - STALE_SECONDS
    removed = 0
    for folder in _folders(root):
        try:
            with os.scandir(folder) as entries:
                stale = [Path(entry.path) for entry in entries
                         if os.path.splitext(entry.name)[1] in (ASK, TAKEN, ANSWER, PARTIAL)
                         and entry.stat(follow_symlinks=False).st_mtime < cutoff]
        except OSError:
            continue
        removed += sum(drop(path) for path in stale)
    return removed


def install(bin_dir: Path, python: str = sys.executable) -> Path:
    return spool.install(bin_dir, COMMAND, Path(__file__), former=FORMER, python=python)


if __name__ == "__main__":
    sys.exit(main())
