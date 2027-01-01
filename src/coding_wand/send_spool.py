
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Iterator

if __package__:
    from . import spool

SEND_ENV = "ZCB_SEND_DIR"
ROOTS_ENV = "ZCB_SEND_ROOTS"
MAX_ENV = "ZCB_SEND_MAX_BYTES"
LANGUAGE_ENV = "ZCB_LANGUAGE"
PATH_PREPEND = "PATH_PREPEND"
COMMAND = "agent-send"
FORMER = "zcb-send"
CALLED = str(sys._xoptions.get("called", COMMAND))
READY, QUEUED, ORPHAN = ".json", ".queued", ".orphan"
MANIFEST_MAX_BYTES = 1024 * 1024

USAGE = (
    "用法：{called} 文件 [文件…] [--note 一句说明]（--note 放最后，后面的字都算说明）\n"
    "把已经做完的文件马上发给用户（不用等这一轮结束）。只能在 Bot 跑的任务里用，只发工作区里的文件。"
)
OUTSIDE = "{called}：没有 {env}，只能在 Bot 跑的任务里用。"
MISSING = "{called}：不是文件或不存在，一个都没发：{paths}"
NOT_WITHIN = "{called}：只发工作区里的文件，这些不在，一个都没发：{paths}"
TOO_BIG = "{called}：超过单个文件 {megabytes} MB 的上传上限，一个都没发：{paths}。拆小或压缩后再发。"
HANDED = "已交给 Bot：{names}。它会马上作为单独的消息发给用户，不用等这一轮结束；这些文件之后再改，发出去的仍是现在这一版。"
COMMA = "、"
EN = {
    USAGE: (
        "Usage: {called} file [file…] [--note a line of explanation] (--note goes last: every word after it is the note)\n"
        "Sends finished files to the user at once (without waiting for the turn to end). "
        "Works only in a task the Bot runs, and only for files in the workspace."
    ),
    OUTSIDE: "{called}: {env} is not set. This works only in a task the Bot runs.",
    MISSING: "{called}: not a file, or not there; nothing was sent: {paths}",
    NOT_WITHIN: "{called}: only files in the workspace are sent, and these are not in it; nothing was sent: {paths}",
    TOO_BIG: "{called}: over the upload limit of {megabytes} MB for one file; nothing was sent: {paths}. "
             "Split or compress them and send again.",
    HANDED: "Handed to the Bot: {names}. It sends them to the user at once as a message of their own, without waiting for "
            "the turn to end. If you change these files later, what was sent is still the version of now.",
    COMMA: ", ",
}


def say(template: str, **params: object) -> str:
    if os.environ.get(LANGUAGE_ENV) == "en":
        template = EN.get(template, template)
    return template.format(called=CALLED, **params)


def within(path: str, roots: list[str]) -> bool:
    real = Path(os.path.realpath(path))
    for root in roots:
        try:
            real.relative_to(os.path.realpath(root))
            return True
        except ValueError:
            continue
    return False


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    note = ""
    if "--note" in args:
        at = args.index("--note")
        note = " ".join(args[at + 1:]).strip()
        del args[at:]
    if not args or args[0] in ("-h", "--help"):
        print(say(USAGE))
        return 0 if args else 2
    folder = os.environ.get(SEND_ENV)
    if not folder:
        print(say(OUTSIDE, env=SEND_ENV), file=sys.stderr)
        return 2
    missing = [path for path in args if not os.path.isfile(path)]
    if missing:
        print(say(MISSING, paths=say(COMMA).join(missing)), file=sys.stderr)
        return 1
    roots = [root for root in os.environ.get(ROOTS_ENV, "").split(os.pathsep) if root]
    outside = [path for path in args if roots and not within(path, roots)]
    if outside:
        print(say(NOT_WITHIN, paths=say(COMMA).join(outside)), file=sys.stderr)
        return 1
    limit = int(os.environ.get(MAX_ENV) or 0)
    too_big = [path for path in args if limit and os.path.getsize(path) > limit]
    if too_big:
        print(say(TOO_BIG, megabytes=limit // (1024 * 1024), paths=say(COMMA).join(too_big)), file=sys.stderr)
        return 1
    stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}-{time.monotonic_ns() % 1_000_000}"
    spool = Path(folder)
    snapshot_dir = spool / stamp
    snapshot_dir.mkdir(parents=True, exist_ok=False)
    files: list[dict[str, Any]] = []
    for index, path in enumerate(args):
        source = os.path.realpath(path)
        info = os.stat(source)
        name = Path(source).name
        target = snapshot_dir / str(index) / name
        target.parent.mkdir()
        shutil.copy2(source, target)
        files.append({"source": source, "snapshot": str(target), "name": name,
                      "size": info.st_size, "mtime_ns": info.st_mtime_ns})
    manifest = {"files": files, "note": note, "created": time.time()}
    partial = spool / f"{stamp}.tmp"
    partial.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    os.replace(partial, spool / f"{stamp}{READY}")
    print(say(HANDED, names=say(COMMA).join(item["name"] for item in files)))
    return 0


def ready(root: Path) -> list[Path]:
    return spool.waiting(root, READY)


def load(manifest: Path) -> dict[str, Any]:
    data = spool.read(manifest, MANIFEST_MAX_BYTES)
    if data is None:
        raise ValueError(f"{manifest.name}: not a regular file of at most {MANIFEST_MAX_BYTES} bytes")
    loaded = json.loads(data.decode("utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError(f"{manifest.name}: not a manifest")
    return loaded


def mark(manifest: Path, suffix: str) -> Path:
    target = manifest.with_suffix(suffix)
    os.replace(manifest, target)
    return target


def fingerprint(path: str | Path) -> tuple[str, int, int] | None:
    try:
        info = os.stat(path)
    except OSError:
        return None
    return os.path.realpath(path), info.st_size, info.st_mtime_ns


def sent_since(folder: Path, since: float) -> set[tuple[str, int, int]]:
    sent: set[tuple[str, int, int]] = set()
    for manifest in folder.glob(f"*{QUEUED}") if folder.is_dir() else ():
        try:
            data = load(manifest)
            if float(data.get("created") or 0) < since:
                continue
            marks = [(str(item["source"]), int(item["size"]), int(item["mtime_ns"])) for item in data.get("files") or ()]
        except (OSError, ValueError, TypeError, KeyError):
            continue
        sent.update(marks)
    return sent


def install(bin_dir: Path, python: str = sys.executable) -> Path:
    return spool.install(bin_dir, COMMAND, Path(__file__), former=FORMER, python=python)


def _entries(root: Path) -> Iterator[Path]:
    for folder in spool.folders(root):
        try:
            entries = list(folder.iterdir())
        except OSError:
            continue
        yield from entries


def prune(root: Path, days: int, *, now: float | None = None) -> int:
    if days <= 0 or not root.is_dir():
        return 0
    cutoff = (time.time() if now is None else now) - days * 86400
    removed = 0
    for entry in _entries(root):
        try:
            if entry.stat().st_mtime >= cutoff or entry.suffix == READY:
                continue
            if entry.is_dir():
                if any(entry.with_suffix(suffix).exists() for suffix in (READY, QUEUED, ORPHAN)):
                    continue
                shutil.rmtree(entry, ignore_errors=True)
            else:
                if entry.suffix in (QUEUED, ORPHAN):
                    shutil.rmtree(entry.with_suffix(""), ignore_errors=True)
                entry.unlink()
            removed += 1
        except OSError:
            continue
    return removed


if __name__ == "__main__":
    sys.exit(main())
