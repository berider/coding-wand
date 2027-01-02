
from __future__ import annotations

import ntpath
import posixpath
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from . import texts
from .config import BACKENDS
from .errors import Refused

PREFIXES = ("/bot", "/zcb")

MAX_ARGS = 500
MAX_CWD = 1000
_SESSION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
_MODEL_NAME = r"[A-Za-z0-9][A-Za-z0-9._\-\[\]]{0,63}"
_MODEL = re.compile(_MODEL_NAME)


@dataclass(frozen=True)
class Action:
    line: str
    args: str = "none"
    fresh: bool = False
    owner: bool = False
    group: str = "session"
    shape: str = ""
    confirm: bool = False
    backends: tuple[str, ...] = BACKENDS


_BACK = r"-[0-9]{1,3}"
_PREVIEW = r"(?:预览|preview)"
_BACKEND = r"(?:claude|codex|antigravity|agy)"

ACTIONS: dict[str, Action] = {
    "stop": Action("/bot stop"),
    "status": Action("/bot status", owner=True),
    "model": Action("/bot model", args="optional", shape=_MODEL_NAME),
    "effort": Action("/bot effort", args="optional", shape=r"[A-Za-z][A-Za-z0-9_-]{0,31}"),
    "permission": Action("/bot permission", args="optional", fresh=True, backends=("claude", "antigravity"),
                         shape=r"auto|manual|ask|自动|手动|询问"),
    "keepalive": Action("/bot keepalive", args="optional", backends=("claude", "codex"),
                        shape=r"(?:on|开)(?: [0-9]{1,3}(?:\.[0-9]{1,2})?)?|off|关|status|状态"),
    "queue": Action("/bot queue", args="optional", shape=r"cancel [0-9]{1,3}"),
    "btw": Action("/bot btw", args="required"),
    "review": Action("/bot review", args="optional", backends=("claude", "codex")),
    "language": Action("/bot language", args="optional", shape=r"zh|cn|chinese|中文|en|english|英文"),
    "close": Action("/bot close", confirm=True),
    "tell": Action("/bot tell", args="optional", owner=True, shape=r"(?:ok|no) [0-9]{1,9}(?: @[0-9]{1,18})?"),
    "board": Action("/bot board", args="optional", owner=True),
    "context": Action("/bot context", group="context"),
    "compact": Action("/bot compact", args="optional", group="context", confirm=True,
                      shape=_MODEL_NAME + r"(?: (?:force|确定|确认))?"),
    "autocompact": Action("/bot autocompact", args="optional", group="context", backends=("claude", "codex"),
                          shape=r"[0-9]+(?:\.[0-9]+)? ?(?:万|w|k|m)?|auto|default|off|默认|关"),
    "recap": Action("/bot recap", args="optional", group="context", shape=r"[1-5]"),
    "rewind": Action("/bot rewind", args="required", group="context", backends=("claude", "codex"), confirm=True,
                     shape=_BACK + r"(?: " + _PREVIEW + r")?"),
    "diff": Action("/bot diff", args="optional", group="files", shape=_BACK),
    "restore": Action("/bot restore", args="required", group="files", backends=("claude",), confirm=True,
                      shape=_BACK + r"(?: " + _PREVIEW + r")?"),
    "files": Action("/bot files", args="optional", group="files"),
    "send": Action("/bot send", args="required", owner=True, group="files"),
    "discard": Action("/bot discard", owner=True, group="files", confirm=True),
    "usage": Action("/bot usage", owner=True, group="instance"),
    "account": Action("/bot account", args="optional", fresh=True, owner=True, group="instance",
                      shape=r"(?:worker )?[A-Za-z0-9][A-Za-z0-9._-]{0,63}"),
    "sessions": Action("/bot sessions", args="required", owner=True, group="instance",
                       shape=_BACKEND + r"(?: [0-9]{1,2})?"),
    "find": Action("/bot find", args="required", owner=True, group="instance"),
    "restart": Action("/bot restart", args="optional", fresh=True, owner=True, group="instance", shape=r"cancel|取消"),
    "upgrade": Action("/bot upgrade", args="optional", fresh=True, owner=True, group="instance",
                      shape=_BACKEND + r"(?: [A-Za-z0-9][A-Za-z0-9._+-]{0,39})?"),
    "help": Action("/bot help", group="instance"),
}
GROUPS = ("session", "context", "files", "instance")
TELL_PRESSED = re.compile(r" @([0-9]{1,18})$")

NO_ROW: dict[str, str] = {
    "new": "POST /c/new makes the conversation and posts it",
    "attach": "POST /c/attach makes the conversation and posts it",
    "rename": "POST /c/rename changes the title and posts it, so the two names stay one",
    "fork": "POST /c/fork makes the branch's conversation and posts it",
}


UNSAFE = ("Cc", "Cf", "Cs", "Zl", "Zp")


def _plain(text: str) -> bool:
    return text == text.strip() and not any(unicodedata.category(char) in UNSAFE for char in text)


def action_line(name: Any, args: Any) -> tuple[Action, str]:
    action = ACTIONS.get(name) if isinstance(name, str) else None
    if action is None:
        raise Refused(400, "BAD_REQUEST", texts.NO_ACTION)
    if args is None:
        args = ""
    if not isinstance(args, str):
        raise Refused(400, "BAD_REQUEST", texts.BAD_ARGS)
    args = args.strip()
    if len(args) > MAX_ARGS or not _plain(args) or (args and action.args == "none") \
            or (not args and action.args == "required"):
        raise Refused(400, "BAD_REQUEST", texts.BAD_ARGS)
    if args and action.shape:
        args = " ".join(args.split())
        if re.fullmatch(action.shape, args, re.IGNORECASE) is None:
            raise Refused(400, "BAD_REQUEST", texts.BAD_ARGS)
    return action, f"{action.line} {args}" if args else action.line


MAX_TURN_FILES = 200
MAX_FILE_NAME = 300


def turn_files(value: Any) -> list[dict[str, str]]:
    files = []
    for entry in value[:MAX_TURN_FILES] if isinstance(value, list) else []:
        if not isinstance(entry, dict):
            continue
        name, path = entry.get("name"), entry.get("path")
        kept = {"name": name} if isinstance(name, str) and 0 < len(name) <= MAX_FILE_NAME else {}
        if isinstance(path, str) and _sendable(path):
            kept["path"] = path
        if kept:
            files.append(kept)
    return files


def _sendable(path: str) -> bool:
    return (path.startswith("/") or _DRIVE.match(path) is not None) and len(path) <= MAX_ARGS \
        and _plain(path) and path[-1] not in "`\"'"


def buttons_for(backend: str | None, *, owner: bool) -> list[dict[str, Any]]:
    rows = []
    for name, action in ACTIONS.items():
        if backend not in action.backends or (action.owner and not owner):
            continue
        label, hint = texts.BUTTONS[name]
        rows.append({"name": name, "label": label, "args": action.args, "hint": hint, "fresh": action.fresh,
                     "group": action.group, "confirm": action.confirm})
    return rows


def typed_command(content: str) -> list[str] | None:
    words = [word.lower() for word in content.split()]
    return words[1:] if words and words[0] in PREFIXES else None


def typed_needs(content: str) -> tuple[bool, bool]:
    words = content.split()
    if not words:
        return False, False
    word = words[0].lower()
    if word in PREFIXES:
        name = words[1].lower().lstrip("/") if len(words) > 1 else ""
    else:
        name = word[1:] if word.startswith("/") else ""
        if name not in ACTIONS and name not in NO_ROW:
            return False, False
    row = ACTIONS.get(name)
    return (True, False) if row is None else (row.owner, row.fresh)


def inside(path: str, roots: list[str], paths: str = "posix") -> bool:
    if paths == "windows":
        path = path.lower()
        return any(path == root.lower() or path.startswith(root.lower().rstrip("\\") + "\\") for root in roots)
    return any(path == root or path.startswith(root.rstrip("/") + "/") for root in roots)


_DRIVE = re.compile(r"[A-Za-z]:\\")
_WINDOWS_REFUSED = re.compile(r'[<>:"|?*]')
_WINDOWS_DEVICE = re.compile(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?")


def clean_directory(value: Any, paths: str = "posix") -> str | None:
    if paths == "windows":
        if not isinstance(value, str) or len(value) > MAX_CWD:
            return None
        value = ntpath.normpath(value.replace("/", "\\"))
        if not _DRIVE.match(value) or not _plain(value) or value[-1] in "`\"'":
            return None
        parts = value[3:].split("\\")
        if _WINDOWS_REFUSED.search(value[2:]) or any(_WINDOWS_DEVICE.fullmatch(part) for part in parts):
            return None
        if any(part != part.rstrip(". ") for part in parts):
            return None
        return value
    if not isinstance(value, str) or not value.startswith("/") or value.startswith("//") or len(value) > MAX_CWD:
        return None
    if posixpath.normpath(value) != value or not _plain(value) or value[-1] in "`\"'":
        return None
    return value


def base_name(directory: str, paths: str = "posix") -> str:
    return (ntpath if paths == "windows" else posixpath).basename(directory) or directory


def backend_of(value: Any) -> str:
    if value not in BACKENDS:
        raise Refused(400, "BAD_REQUEST", texts.BAD_BACKEND)
    return value


def new_line(backend: str, cwd: Any, roots: list[str], paths: str = "posix") -> tuple[str, str]:
    directory = clean_directory(cwd, paths)
    if directory is None:
        raise Refused(400, "BAD_REQUEST", texts.BAD_CWD)
    if not inside(directory, roots, paths):
        raise Refused(403, "FORBIDDEN", texts.CWD_OUTSIDE)
    return directory, f"/bot new {backend} {directory}"


def directory_of(line: str) -> str | None:
    found = re.fullmatch(r"(?:" + "|".join(PREFIXES) + r") new \S+ (.+)", line)
    return found.group(1) if found else None


def attach_line(backend: str, session_id: Any) -> str:
    if not isinstance(session_id, str) or not _SESSION_ID.fullmatch(session_id):
        raise Refused(400, "BAD_REQUEST", texts.BAD_SESSION_ID)
    return f"/bot attach {backend} {session_id.lower()}"


def attaches(line: str) -> bool:
    return line.startswith(tuple(f"{prefix} attach " for prefix in PREFIXES))


def model_line(model: Any) -> str:
    if not isinstance(model, str) or not _MODEL.fullmatch(model):
        raise Refused(400, "BAD_REQUEST", texts.BAD_MODEL)
    return f"/bot model {model}"


def effort_line(effort: Any) -> str:
    if not isinstance(effort, str) or not re.fullmatch(ACTIONS["effort"].shape, effort):
        raise Refused(400, "BAD_REQUEST", texts.BAD_EFFORT)
    return f"/bot effort {effort}"


_FORK_FLAGS = frozenset({"预览", "preview", "-preview", "dryrun", "-dryrun", "--dryrun", "dry-run", "-dry-run",
                         "--dry-run"})
_FORK_BACK = re.compile(r"-\d{1,3}")
MAX_FORK_BACK = 999


def fork_topic(topic: str) -> None:
    if any(_FORK_BACK.fullmatch(word) or word.lower() in _FORK_FLAGS for word in topic.split()):
        raise Refused(400, "BAD_REQUEST", texts.BAD_FORK_TITLE)


def fork_back(back: Any) -> int:
    if back is None:
        return 0
    if isinstance(back, bool) or not isinstance(back, int) or not 0 <= back <= MAX_FORK_BACK:
        raise Refused(400, "BAD_REQUEST", texts.BAD_BACK.format(most=MAX_FORK_BACK))
    return back


def typed_fork_names(content: str) -> bool:
    words = content.split()
    if not words:
        return False
    word = words[0].lower()
    if word in PREFIXES:
        name, rest = (words[1].lower().lstrip("/") if len(words) > 1 else ""), words[2:]
    else:
        name, rest = (word[1:] if word.startswith("/") else ""), words[1:]
    if name != "fork":
        return False
    back = False
    for word in rest:
        if not back and _FORK_BACK.fullmatch(word):
            back = True
        elif word.lower() not in _FORK_FLAGS:
            return True
    return False


def fork_line(topic: str, back: int) -> str:
    return f"/bot fork -{back} {topic}" if back else f"/bot fork {topic}"


def tell_sent_line(number: int, card: int) -> str:
    return f"/bot tell sent {number} @{card}"


def rename_line(title: str) -> str:
    return f"/bot rename {title}"
