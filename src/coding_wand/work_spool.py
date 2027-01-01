
from __future__ import annotations

import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any

if __package__:
    from . import spool

SEND_ENV = "ZCB_SEND_DIR"
LANGUAGE_ENV = "ZCB_LANGUAGE"
COMMAND = "agent-work"
FORMER = "zcb-work"
CALLED = str(sys._xoptions.get("called", COMMAND))
ASK, TAKEN, ANSWER, PARTIAL = ".work", ".work-taken", ".work-answer", ".work-tmp"
STATUS_PREFIX, STATUS_SUFFIX = "work-", ".status"
MAX_BYTES = 64 * 1024
MAX_FILE_BYTES = 256 * 1024
TAKE_SECONDS = 20.0
DONE_SECONDS = 90.0
POLL_SECONDS = 0.1
WAIT_POLL_SECONDS = 1.0
LAST_TEXT_CHARS = 2000
STALE_SECONDS = 600.0
RUNNING = "running"
STATE_WORDS = {
    "running": "还在运行",
    "done": "已完成",
    "failed": "失败",
    "stopped": "被人停止",
    "full": "停下了：它的账号额度已满",
}
FIELDS = {
    "start": ("brief", "name", "cwd", "model", "effort", "report"),
    "list": (),
    "send": ("number", "file"),
    "stop": ("number",),
}

USAGE = (
    "用法：{called} start <任务说明文件> [--name 名称] [--cwd 目录] [--model 模型] [--effort 档位] [--report 报告文件]\n"
    "      {called} wait <编号>|--any [--timeout 秒]   等它这一轮结束，打印状态、报告在不在、最后一条消息的开头\n"
    "      {called} list                              本会话派出的 worker\n"
    "      {called} send <编号> <文件>                 再给它一份指示（比如「收尾」「继续」），内容写在文件里\n"
    "      {called} stop <编号>                        停下它正在跑的这一轮\n"
    "把一件活交给一个 worker 会话去做：它跑在机主给 worker 指定的另一个 Claude 账号上，不占本会话账号的用量。"
    "交接只通过文件：它只看得到任务说明文件，看不到这里的对话，做完把报告写进报告文件。"
    "用哪个账号只由机主决定（`/account worker <标签>`），这条命令没有选账号的参数。只能在 Bot 跑的任务里用。"
)
NO_ACCOUNT = "{called}：没有选账号的参数。worker 用哪个账号只由机主用 `/account worker <标签>` 指定。"
OUTSIDE = "{called}：没有 {env}，只能在 Bot 跑的任务里用。"
NOT_TAKEN = "{called}：Bot 在 {seconds} 秒内没有接收，什么都没做。可以稍后再试。"
NO_ANSWER = "{called}：Bot 接收了这条请求，但 {seconds} 秒内没有回话；做没做成不确定，先用 `{called} list` 看一下，不要直接重发。"
UNKNOWN_STATE = "状态未知"
WORKER = "worker {number}（{name}）：{state}"
ACCOUNT = "，账号 {account}"
REASON = "原因：{reason}"
REPORT_THERE = "报告：{report}（文件已在）"
REPORT_NOT_YET = "报告：{report}（文件还不在）"
LAST = "它最后一条消息：\n{text}"
LAST_CUT = "它最后一条消息（前 {chars} 个字）：\n{text}"
NONE_YET = "{called}：本会话还没有派出过 worker。"
OTHERS = "其余：{others}"
OTHER = "worker {number} {state}"
SEMICOLON = "；"
NO_SUCH = "{called}：本会话没有 worker {number}（`{called} list` 看有哪些）。"
STILL = "（等了 {seconds} 秒，还没有结束；可以再等。）"
EN = {
    "还在运行": "still running",
    "已完成": "done",
    "失败": "failed",
    "被人停止": "stopped by somebody",
    "停下了：它的账号额度已满": "stopped: its account has used up its quota",
    USAGE: (
        "Usage: {called} start <brief-file> [--name name] [--cwd directory] [--model model] [--effort level] [--report report-file]\n"
        "       {called} wait <number>|--any [--timeout seconds]   wait until its turn has ended; prints its state, whether "
        "the report is there, and the beginning of its last message\n"
        "       {called} list                                      the workers this session has started\n"
        "       {called} send <number> <file>                      one more instruction for it (\"wrap up\", \"go on\"), written in the file\n"
        "       {called} stop <number>                             stop the turn it is running\n"
        "Hands a piece of work to a worker session. It runs on another Claude account, the one the owner has designated for "
        "workers, and spends none of this session's account. Everything passes through files: the worker sees only the brief "
        "file and nothing of this conversation, and writes its report into the report file when it is done. "
        "Which account is the owner's choice alone (`/account worker <label>`); this command has no option for it. "
        "Works only in a task the Bot runs."
    ),
    NO_ACCOUNT: "{called}: there is no option that chooses an account. Which account workers use is designated by the owner "
                "alone, with `/account worker <label>`.",
    OUTSIDE: "{called}: {env} is not set. This works only in a task the Bot runs.",
    NOT_TAKEN: "{called}: the Bot did not take the request within {seconds} seconds; nothing was done. Try again later.",
    NO_ANSWER: "{called}: the Bot took the request but did not answer within {seconds} seconds. It may or may not have been "
               "done: look with `{called} list` first, and do not just send it again.",
    UNKNOWN_STATE: "state unknown",
    WORKER: "worker {number} ({name}): {state}",
    ACCOUNT: ", account {account}",
    REASON: "Reason: {reason}",
    REPORT_THERE: "Report: {report} (the file is there)",
    REPORT_NOT_YET: "Report: {report} (the file is not there yet)",
    LAST: "Its last message:\n{text}",
    LAST_CUT: "Its last message (the first {chars} characters):\n{text}",
    NONE_YET: "{called}: this session has not started a worker yet.",
    OTHERS: "The others: {others}",
    OTHER: "worker {number} {state}",
    SEMICOLON: "; ",
    NO_SUCH: "{called}: this session has no worker {number} (`{called} list` shows which there are).",
    STILL: "(Waited {seconds} seconds and it has not ended; you can wait again.)",
}


def say(template: str, **params: object) -> str:
    if os.environ.get(LANGUAGE_ENV) == "en":
        template = EN.get(template, template)
    return template.format(called=CALLED, **params)


def _state(state: object) -> str:
    return say(STATE_WORDS[state]) if state in STATE_WORDS else str(state)


def _text(value: str) -> str:
    return os.fsencode(value).decode("utf-8", "replace")


def parse(args: list[str]) -> tuple[dict[str, Any] | None, str]:
    verb, rest = args[0], args[1:]
    if verb == "list":
        return ({"verb": "list"}, "") if not rest else (None, USAGE)
    if verb in ("send", "stop"):
        wanted = 2 if verb == "send" else 1
        if len(rest) != wanted or not rest[0].isascii() or not rest[0].isdecimal():
            return None, USAGE
        request: dict[str, Any] = {"verb": verb, "number": int(rest[0])}
        if verb == "send":
            request["file"] = os.path.abspath(_text(rest[1]))
        return request, ""
    if verb != "start":
        return None, USAGE
    request = {"verb": "start"}
    options = {"--name": "name", "--cwd": "cwd", "--model": "model", "--effort": "effort", "--report": "report"}
    index = 0
    while index < len(rest):
        word = rest[index]
        if word in options:
            if index + 1 >= len(rest):
                return None, USAGE
            request[options[word]] = _text(rest[index + 1])
            index += 2
        elif word.startswith("--"):
            return None, NO_ACCOUNT if "account" in word.lower() else USAGE
        elif "brief" in request:
            return None, USAGE
        else:
            request["brief"] = os.path.abspath(_text(word))
            index += 1
    if "brief" not in request:
        return None, USAGE
    for key in ("cwd", "report"):
        if key in request:
            request[key] = os.path.abspath(request[key])
    return request, ""


def main(argv: list[str] | None = None, *, take: float = TAKE_SECONDS, done: float = DONE_SECONDS) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args in (["-h"], ["--help"]):
        print(say(USAGE))
        return 0 if args else 2
    folder = os.environ.get(SEND_ENV)
    if not folder:
        print(say(OUTSIDE, env=SEND_ENV), file=sys.stderr)
        return 2
    spool = Path(folder)
    if args[0] == "wait":
        return wait(spool, args[1:])
    request, why = parse(args)
    if request is None:
        print(say(why), file=sys.stderr if why != USAGE else sys.stdout)
        return 2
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


def status_path(spool: Path, number: int) -> Path:
    return Path(spool) / f"{STATUS_PREFIX}{int(number)}{STATUS_SUFFIX}"


def read_status(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def statuses(spool: Path) -> list[dict[str, Any]]:
    found = []
    for path in Path(spool).glob(f"{STATUS_PREFIX}*{STATUS_SUFFIX}"):
        data = read_status(path)
        if data is not None and isinstance(data.get("number"), int):
            found.append(data)
    return sorted(found, key=lambda data: data["number"])


def describe(status: dict[str, Any]) -> str:
    state = str(status.get("state") or "")
    line = say(WORKER, number=status.get("number"), name=status.get("name") or "",
               state=_state(state) if state else say(UNKNOWN_STATE))
    if status.get("account"):
        line += say(ACCOUNT, account=status["account"])
    lines = [line]
    if status.get("reason"):
        lines.append(say(REASON, reason=status["reason"]))
    report = str(status.get("report") or "")
    if report:
        lines.append(say(REPORT_THERE if os.path.isfile(report) else REPORT_NOT_YET, report=report))
    last = str(status.get("last_text") or "")
    if last:
        cut = last[:LAST_TEXT_CHARS]
        lines.append(say(LAST_CUT, chars=LAST_TEXT_CHARS, text=cut) if len(last) > len(cut) else say(LAST, text=cut))
    return "\n".join(lines)


def wait(spool: Path, args: list[str], *, poll: float = WAIT_POLL_SECONDS,
         clock: Any = time.monotonic, sleep: Any = time.sleep) -> int:
    timeout: float | None = None
    target: str | None = None
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--timeout" and index + 1 < len(args):
            try:
                timeout = float(args[index + 1])
            except ValueError:
                print(say(USAGE))
                return 2
            index += 2
        elif target is None and (word == "--any" or (word.isascii() and word.isdecimal())):
            target = word
            index += 1
        else:
            print(say(USAGE))
            return 2
    if target is None or (timeout is not None and timeout < 0):
        print(say(USAGE))
        return 2
    started = clock()
    watched: set[int] | None = None
    while True:
        if target == "--any":
            known = statuses(spool)
            if not known:
                print(say(NONE_YET), file=sys.stderr)
                return 2
            running = {status["number"] for status in known if status.get("state") == RUNNING}
            if watched is None:
                watched = running
            ended = [status for status in known if status["number"] in watched - running] if watched else known
            if ended:
                print("\n\n".join(describe(status) for status in ended))
                others = [status for status in known if status not in ended]
                if others:
                    print(say(OTHERS, others=say(SEMICOLON).join(
                        say(OTHER, number=status["number"], state=_state(str(status.get("state")))) for status in others)))
                return 0
            still = [status for status in known if status["number"] in running]
        else:
            status = read_status(status_path(spool, int(target)))
            if status is None:
                print(say(NO_SUCH, number=target), file=sys.stderr)
                return 2
            if status.get("state") != RUNNING:
                print(describe(status))
                return 0
            still = [status]
        if timeout is not None and clock() - started >= timeout:
            print("\n\n".join(describe(status) for status in still))
            print(say(STILL, seconds=int(timeout)))
            return 3
        sleep(poll)


def requests(root: Path) -> list[Path]:
    return spool.waiting(root, ASK)


def _read(path: Path) -> dict[str, Any] | None:
    data = spool.read(path, MAX_BYTES)
    if data is None:
        return None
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


def _write_new(folder: Path, final: Path, payload: dict[str, Any]) -> bool:
    partial = folder / f".{uuid.uuid4().hex}{PARTIAL}"
    try:
        handle = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
        try:
            os.write(handle, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        finally:
            os.close(handle)
        os.replace(partial, final)
    except OSError:
        drop(partial)
        return False
    return True


def answer(taken: Path, ok: bool, text: str) -> bool:
    if not os.path.lexists(taken):
        return False
    if not _write_new(taken.parent, taken.with_suffix(ANSWER), {"ok": bool(ok), "text": text}):
        return False
    drop(taken)
    return True


def write_status(root: Path, asker_id: str, status: dict[str, Any]) -> bool:
    folder = Path(root) / str(asker_id)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False
    if folder not in spool.folders(Path(root)):
        return False
    return _write_new(folder, status_path(folder, int(status["number"])), status)


def drop(path: Path) -> bool:
    return spool.drop(path)


def sweep(root: Path, *, now: float | None = None) -> int:
    return spool.sweep(root, (ASK, TAKEN, ANSWER, PARTIAL), STALE_SECONDS, now=now)


def install(bin_dir: Path, python: str = sys.executable) -> Path:
    return spool.install(bin_dir, COMMAND, Path(__file__), former=FORMER, python=python)


if __name__ == "__main__":
    sys.exit(main())
