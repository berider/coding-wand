
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

if __package__:
    from . import spool

SEND_ENV = "ZCB_SEND_DIR"
LANGUAGE_ENV = "ZCB_LANGUAGE"
COMMAND = "agent-usage"
FORMER = "zcb-usage"
CALLED = str(sys._xoptions.get("called", COMMAND))
ASK, TAKEN, ANSWER, PARTIAL = ".usage-ask", ".usage-taken", ".usage-answer", ".usage-tmp"
WAIT_SECONDS = 100.0
POLL_SECONDS = 0.2
STALE_SECONDS = WAIT_SECONDS + 20.0

USAGE = (
    "用法：{called}（不带参数）\n"
    "向 Bot 问订阅额度此刻用了多少（各账号的 5 小时、每周窗口，和别的后端的额度），结果只打印出来，不发给用户。"
    "只能在 Bot 跑的任务里用。"
)
OUTSIDE = "{called}：没有 {env}，只能在 Bot 跑的任务里用。"
NO_ANSWER = "{called}：Bot 在 {seconds} 秒内没有答复，这次没查到。可以稍后再试。"
EN = {
    USAGE: (
        "Usage: {called} (no arguments)\n"
        "Asks the Bot how much of the subscription quota is used right now (each account's 5-hour and weekly windows, and "
        "the other backends' quota). The result is only printed, not sent to the user. Works only in a task the Bot runs."
    ),
    OUTSIDE: "{called}: {env} is not set. This works only in a task the Bot runs.",
    NO_ANSWER: "{called}: the Bot did not answer within {seconds} seconds; nothing was read this time. Try again later.",
}


def say(template: str, **params: object) -> str:
    if os.environ.get(LANGUAGE_ENV) == "en":
        template = EN.get(template, template)
    return template.format(called=CALLED, **params)


def main(argv: list[str] | None = None, *, wait: float = WAIT_SECONDS) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args:
        print(say(USAGE))
        return 0 if args[0] in ("-h", "--help") else 2
    folder = os.environ.get(SEND_ENV)
    if not folder:
        print(say(OUTSIDE, env=SEND_ENV), file=sys.stderr)
        return 2
    spool = Path(folder)
    spool.mkdir(parents=True, exist_ok=True)
    stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}-{time.monotonic_ns() % 1_000_000}"
    ask = spool / f"{stamp}{ASK}"
    partial = spool / f"{stamp}{PARTIAL}"
    partial.write_text(json.dumps({"created": time.time()}), encoding="utf-8")
    os.replace(partial, ask)
    answer = ask.with_suffix(ANSWER)
    deadline = time.monotonic() + wait
    try:
        while True:
            if answer.is_file():
                print(answer.read_text(encoding="utf-8").rstrip("\n"))
                return 0
            if time.monotonic() >= deadline:
                break
            time.sleep(POLL_SECONDS)
        print(say(NO_ANSWER, seconds=int(wait)), file=sys.stderr)
        return 1
    finally:
        for leftover in (ask, ask.with_suffix(TAKEN), answer):
            try:
                leftover.unlink()
            except OSError:
                pass


def asks(root: Path) -> list[Path]:
    return spool.waiting(root, ASK)


def take(ask: Path) -> Path | None:
    taken = ask.with_suffix(TAKEN)
    try:
        os.replace(ask, taken)
    except OSError:
        return None
    if not spool.plain(taken):
        drop(taken)
        return None
    return taken


def answer(taken: Path, text: str) -> bool:
    if not spool.plain(taken):
        return False
    import tempfile
    handle, partial = tempfile.mkstemp(dir=taken.parent, prefix=".bot-", suffix=PARTIAL)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(partial, taken.with_suffix(ANSWER))
    except BaseException:
        drop(Path(partial))
        raise
    drop(taken)
    return True


def drop(taken: Path) -> bool:
    return spool.drop(taken)


def sweep(root: Path, *, now: float | None = None) -> int:
    return spool.sweep(root, (ASK, TAKEN, ANSWER, PARTIAL), STALE_SECONDS, now=now)


def install(bin_dir: Path, python: str = sys.executable) -> Path:
    return spool.install(bin_dir, COMMAND, Path(__file__), former=FORMER, python=python)


if __name__ == "__main__":
    sys.exit(main())
