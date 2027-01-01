
from __future__ import annotations

import json
import locale
import os
import signal
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable

if __package__:
    from . import spool

SEND_ENV = "ZCB_SEND_DIR"
LANGUAGE_ENV = "ZCB_LANGUAGE"
COMMAND = "agent-board"
ASK, TAKEN, ANSWER, PARTIAL = ".board", ".board-taken", ".board-answer", ".board-tmp"
MAX_CHARS = 8000
MAX_BYTES = 256 * 1024
TAKE_SECONDS = 20.0
DONE_SECONDS = 60.0
POLL_SECONDS = 0.1
READ_SECONDS = 1.0
WAIT_SECONDS = 90
MAX_WAIT_SECONDS = 540
ASK_AGAIN_SECONDS = 5.0
STALE_SECONDS = 600.0
NOTHING, AGAIN = "nothing", "again"

OUTSIDE = "{command}：只能在 Bot 跑的任务里用（没有 {env}）。"
NOT_TAKEN = "{command}：Bot 没有及时接收，什么都没做。"
NO_ANSWER = "{command}：Bot 接收了，但没有及时回话。如果是在发消息，发没发出去不确定，`{command} last` 看得到它在不在。"
EN = {
    OUTSIDE: "{command}: only in a task the Bot runs ({env} is not set).",
    NOT_TAKEN: "{command}: the Bot did not take the request in time; nothing was done.",
    NO_ANSWER: "{command}: the Bot took the request and did not answer in time. If this was a post, it may or may not be "
               "there: `{command} last` shows it.",
}


def say(template: str, **params: object) -> str:
    if os.environ.get(LANGUAGE_ENV) == "en":
        template = EN.get(template, template)
    return template.format(command=COMMAND, **params)


def _text(value: str) -> str:
    return os.fsencode(value).decode("utf-8", "replace")


def _stdin_text(data: bytes, *, windows: bool = os.name == "nt") -> str:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode(locale.getencoding() if windows else "utf-8", "replace")
    return text.replace("\r\n", "\n")


def _number(word: str) -> int | None:
    return int(word) if word.isascii() and word.isdecimal() and len(word) <= 9 else None


def parse(args: list[str]) -> dict[str, Any] | None:
    verb, rest = args[0], args[1:]
    if verb == "list":
        return {"verb": verb} if not rest else None
    if verb == "post":
        board: str | None = None
        to: list[str] = []
        while rest:
            if rest[0] == "--to":
                if len(rest) == 1:
                    return None
                to.append(_text(rest[1]))
                rest = rest[2:]
            elif rest[0].startswith("--to="):
                to.append(_text(rest[0][len("--to="):]))
                rest = rest[1:]
            elif board is None:
                board, rest = _text(rest[0]), rest[1:]
            else:
                break
        if board is None:
            return None
        return {"verb": verb, "board": board, "to": [] if any(word.partition("=")[0] == "--to" for word in rest) else to,
                "text": _text(" ".join(rest)) if rest and rest != ["-"] else None}
    if verb == "read":
        return {"verb": verb, "board": _text(rest[0])} if len(rest) == 1 else None
    if verb in ("wait", "last") and 1 <= len(rest) <= 2:
        number = _number(rest[1]) if len(rest) == 2 else None
        if number is None and len(rest) == 2:
            return None
        return {"verb": verb, "board": _text(rest[0]), "number": number}
    return None


def ask(folder: Path, request: dict[str, Any], *, take: float = TAKE_SECONDS, done: float = DONE_SECONDS) -> tuple[bool, str, str, str]:
    folder.mkdir(parents=True, exist_ok=True)
    stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}-{time.monotonic_ns() % 1_000_000}"
    asked = folder / f"{stamp}{ASK}"
    partial = folder / f"{stamp}{PARTIAL}"
    answer = asked.with_suffix(ANSWER)
    try:
        partial.write_text(json.dumps({**request, "created": time.time()}, ensure_ascii=False), encoding="utf-8")
        os.replace(partial, asked)
        started = time.monotonic()
        taken = False
        while True:
            if answer.is_file():
                return _said(answer)
            waited = time.monotonic() - started
            if not taken and waited >= take:
                try:
                    asked.unlink()
                except FileNotFoundError:
                    taken = True
                else:
                    return False, say(NOT_TAKEN), AGAIN, ""
            if taken and waited >= take + done:
                return False, say(NO_ANSWER), AGAIN, ""
            time.sleep(POLL_SECONDS)
    finally:
        for leftover in (partial, asked, asked.with_suffix(TAKEN), answer):
            try:
                leftover.unlink()
            except OSError:
                pass


def _said(answer: Path) -> tuple[bool, str, str, str]:
    raw = answer.read_text(encoding="utf-8")
    try:
        data = json.loads(raw)
        return data.get("ok") is True, str(data.get("text") or "").rstrip("\n"), str(data.get("state") or ""), str(data.get("turn") or "")
    except (ValueError, AttributeError):
        return False, raw.rstrip("\n"), "", ""


def wait(put: Callable[[dict[str, Any]], tuple[bool, str, str, str]], board: str, seconds: float, *,
         clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> tuple[bool, str]:
    started, turn = clock(), ""
    while True:
        waited = clock() - started
        last = waited >= seconds
        done, text, state, answered_in = put({"verb": "read", "board": board, "waited": int(waited), "turn": turn, "waits": not last})
        turn = turn or answered_in
        left = seconds - (clock() - started)
        if state not in (NOTHING, AGAIN) or last or (left <= 0 and state == AGAIN):
            return done, text
        sleep(min(ASK_AGAIN_SECONDS, max(left, 0)))


def main(argv: list[str] | None = None, *, take: float = TAKE_SECONDS, done: float = DONE_SECONDS) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    folder = os.environ.get(SEND_ENV)
    if not folder:
        print(say(OUTSIDE, env=SEND_ENV), file=sys.stderr)
        return 2

    def put(request: dict[str, Any]) -> tuple[bool, str, str, str]:
        return ask(Path(folder), request, take=take, done=done)

    helping = bool(args) and (args[0] in ("-h", "--help") or args[1:] in (["-h"], ["--help"]))
    request = None if helping or not args else parse(args)
    if request is not None and request["verb"] == "post" and request["text"] is None:
        if sys.stdin is None or sys.stdin.isatty():
            request = None
        else:
            raw = getattr(sys.stdin, "buffer", None)
            request["text"] = _stdin_text(raw.read(MAX_BYTES + 1)) if raw is not None else sys.stdin.read(MAX_BYTES + 1)
    if request is None:
        answered, text, *_ = put({"verb": "help"})
        print(text, file=sys.stdout if answered else sys.stderr)
        return (0 if helping else 2) if answered else 1
    if request["verb"] == "wait":
        seconds = WAIT_SECONDS if request["number"] is None else min(request["number"], MAX_WAIT_SECONDS)
        answered, text = wait(put, request["board"], seconds)
    else:
        if request["verb"] == "post":
            request["text"] = request["text"].strip()[:2 * MAX_CHARS + 1]
        answered, text, *_ = put(request)
    print(text, file=sys.stdout if answered else sys.stderr)
    return 0 if answered else 1


def requests(root: Path) -> list[Path]:
    return spool.waiting(root, ASK)


def take(request: Path) -> tuple[Path, dict[str, Any] | None] | None:
    taken = request.with_suffix(TAKEN)
    try:
        os.replace(request, taken)
    except OSError:
        return None
    data = spool.read(taken, MAX_BYTES)
    try:
        said = json.loads(data.decode("utf-8")) if data is not None else None
    except ValueError:
        said = None
    return taken, said if isinstance(said, dict) else None


def answer(taken: Path, ok: bool, text: str, state: str = "", turn: str = "") -> bool:
    if not os.path.lexists(taken):
        return False
    partial = taken.parent / f".{uuid.uuid4().hex}{PARTIAL}"
    try:
        handle = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
        try:
            os.write(handle, json.dumps({"ok": bool(ok), "text": text, "state": state, "turn": turn}, ensure_ascii=False).encode("utf-8"))
        finally:
            os.close(handle)
        os.replace(partial, taken.with_suffix(ANSWER))
    except OSError:
        drop(partial)
        return False
    drop(taken)
    return True


def was_read(taken: Path, seconds: float = READ_SECONDS) -> bool:
    deadline = time.monotonic() + seconds
    while os.path.lexists(taken.with_suffix(ANSWER)):
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_SECONDS / 2)
    return True


def drop(path: Path) -> bool:
    return spool.drop(path)


def sweep(root: Path, *, now: float | None = None) -> int:
    return spool.sweep(root, (ASK, TAKEN, ANSWER, PARTIAL), STALE_SECONDS, now=now)


def install(bin_dir: Path, python: str = sys.executable) -> Path:
    return spool.install(bin_dir, COMMAND, Path(__file__), python=python)


if __name__ == "__main__":
    for name in ("SIGTERM", "SIGHUP"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: sys.exit(143))
    sys.exit(main())
