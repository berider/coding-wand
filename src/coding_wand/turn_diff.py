
from __future__ import annotations

import difflib
import fnmatch
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, Iterator

from .claude_runner import display_path
from .i18n import tr

LIMIT_BYTES = 20 * 1024 * 1024
DIFF_MAX_LINES = 5000
CLAUDE_EDIT_TOOLS = ("Edit", "Write")
CLAUDE_OTHER_EDIT_TOOLS = ("MultiEdit", "NotebookEdit")
SECRET_NAMES = (
    ".env", ".env.*", "*.env", ".envrc", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore",
    "*.token", "token.json", "id_rsa*", "id_ed25519*", "id_ecdsa*", ".netrc", ".npmrc", ".pypirc",
    ".pgpass", ".git-credentials", ".credentials.json", "credentials", "credentials.json",
    "credentials.yaml", "credentials.yml", "credentials.ini", "credentials.toml", "*credentials*.json",
    "service-account*.json", "auth.json", "secrets.json", "secrets.yaml", "secrets.yml", "secrets.toml",
    "secrets.env", "kubeconfig", "rclone.conf", "*cookie*.txt", "*cookie*.json", "*keyfile*",
)
SECRET_EXAMPLES = (".example", ".sample", ".template", ".dist")


def looks_secret(path: str) -> bool:
    name = path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].lower()
    if name.endswith(SECRET_EXAMPLES):
        return False
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in SECRET_NAMES)


_CONTROL = re.compile(r"[\x00-\x1f\x7f\u0085\u2028\u2029]")


def shown_path(path: str) -> str:
    return _CONTROL.sub(" ", path).replace("`", "ˋ")[:240] or "file"


@dataclass
class FileChange:

    path: str
    added: int | None = 0
    removed: int | None = 0
    exact: bool = False
    text: str = ""
    fragments: list[str] = field(default_factory=list)
    sub_edits: int = 0
    withheld: bool = False
    too_big: bool = False


@dataclass
class TurnDiff:
    files: list[FileChange] = field(default_factory=list)
    skipped: int = 0
    too_large: bool = False
    commands: int = 0

    @property
    def added(self) -> int:
        return sum(change.added or 0 for change in self.files)

    @property
    def removed(self) -> int:
        return sum(change.removed or 0 for change in self.files)

    def text(self) -> str:
        parts = [change.text for change in self.files if change.text]
        fragments = [piece for change in self.files for piece in change.fragments]
        if fragments:
            parts.append("# " + tr("以下是子 agent 改动的片段：只有改前、改后的文字，不知道在文件的哪一行。") + "\n")
            parts.extend(fragments)
        return "".join(parts)


class TooLarge(Exception):
    pass


def read_turn_diff(path: Path, backend: str, cwd: str, *, limit: int = LIMIT_BYTES) -> TurnDiff:
    reader = {"codex": _Codex, "antigravity": _Agy}.get(backend, _Claude)(cwd, limit)
    with open(path, "rb") as handle:
        try:
            for line in _lines(handle, limit, reader.MARKERS):
                if line is None:
                    raise TooLarge
                if not any(marker in line for marker in reader.MARKERS):
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict):
                    try:
                        reader.take(record)
                    except TooLarge:
                        raise
                    except Exception:
                        reader.skipped += 1
        except TooLarge:
            return TurnDiff(skipped=reader.skipped, too_large=True, commands=reader.command_count())
    return reader.result()


def _lines(handle: BinaryIO, limit: int, markers: tuple[bytes, ...]) -> Iterator[bytes | None]:
    while True:
        line = handle.readline(limit + 1)
        if not line:
            return
        if len(line) <= limit or line.endswith(b"\n"):
            yield line
            continue
        relevant = any(marker in line for marker in markers)
        tail = line[-64:]
        while True:
            piece = handle.readline(1 << 20)
            if not piece:
                break
            relevant = relevant or any(marker in tail + piece for marker in markers)
            tail = piece[-64:]
            if piece.endswith(b"\n"):
                break
        yield None if relevant else b""


class _Reader:
    MARKERS: tuple[bytes, ...] = ()

    def __init__(self, cwd: str, limit: int) -> None:
        self.cwd, self.limit = cwd, limit
        self.skipped = 0
        self.held = 0
        self.commands: set[str] = set()
        self.files: dict[str, FileChange] = {}

    def hold(self, before: int, after: int) -> None:
        self.held += after - before
        if self.held > self.limit:
            raise TooLarge

    def key(self, raw: str) -> str:
        return os.path.normpath(os.path.join(self.cwd, raw))

    def entry(self, raw: str, shown: str | None = None) -> FileChange:
        if raw not in self.files:
            self.files[raw] = FileChange(shown_path(shown if shown is not None else display_path(raw, self.cwd) or raw),
                                         withheld=looks_secret(raw))
        return self.files[raw]

    def command_count(self) -> int:
        return len(self.commands)

    def take(self, record: dict[str, Any]) -> None:
        raise NotImplementedError

    def result(self) -> TurnDiff:
        return TurnDiff(files=[_finish(change) for change in self.files.values()], skipped=self.skipped,
                        commands=self.command_count())


def _finish(change: FileChange) -> FileChange:
    if change.withheld and (change.text or change.fragments):
        change.text = (f"--- a/{change.path}\n+++ b/{change.path}\n# "
                       + tr("内容不显示：文件名看起来是存放凭据的文件。") + "\n")
        change.fragments = []
    return change


class _Codex(_Reader):
    MARKERS = (b"turn/diff/updated", b"commandExecution")

    def __init__(self, cwd: str, limit: int) -> None:
        super().__init__(cwd, limit)
        self.diffs: dict[tuple[Any, Any], str] = {}

    def take(self, record: dict[str, Any]) -> None:
        method = record.get("method")
        params = record.get("params")
        if not isinstance(params, dict):
            return
        if method == "turn/diff/updated":
            diff = params.get("diff")
            if not isinstance(diff, str):
                self.skipped += 1
                return
            key = (params.get("threadId"), params.get("turnId"))
            self.hold(len(self.diffs.get(key, "")), len(diff))
            self.diffs[key] = diff
        elif method == "item/completed":
            item = params.get("item")
            if isinstance(item, dict) and item.get("type") == "commandExecution":
                self.commands.add(str(item.get("id") or len(self.commands)))

    def result(self) -> TurnDiff:
        for diff in self.diffs.values():
            for raw, added, removed, text in split_git_diff(diff):
                change = self.entry(raw, raw)
                change.exact, change.added, change.removed, change.text = True, added, removed, text
        return super().result()


_GIT_HEADER = re.compile(r"^diff --git a/(.*) b/(.*)$")


def split_git_diff(diff: str) -> list[tuple[str, int, int, str]]:
    sections: list[list[str]] = []
    for line in split_lines(diff):
        if line.startswith("diff --git ") or not sections:
            sections.append([])
        sections[-1].append(line)
    changes = []
    for lines in sections:
        if not "".join(lines).strip():
            continue
        path, added, removed, in_hunk = "", 0, 0, False
        for line in lines:
            if line.startswith("@@"):
                in_hunk = True
            elif in_hunk and line.startswith("+"):
                added += 1
            elif in_hunk and line.startswith("-"):
                removed += 1
            elif not in_hunk and line.startswith("+++ ") and not line.startswith("+++ /dev/null"):
                path = _strip_prefix(line[4:].rstrip("\r\n"), "b/")
            elif not in_hunk and line.startswith("--- ") and not path and not line.startswith("--- /dev/null"):
                path = _strip_prefix(line[4:].rstrip("\r\n"), "a/")
        if not path and (match := _GIT_HEADER.match(lines[0].rstrip("\r\n"))):
            path = match.group(2)
        text = "".join(lines)
        changes.append((path or "file", added, removed, text if text.endswith("\n") else text + "\n"))
    return changes


def _strip_prefix(value: str, prefix: str) -> str:
    return value[len(prefix):] if value.startswith(prefix) else value


@dataclass
class _States:
    before: str | None
    after: str


class _Whole(_Reader):

    def __init__(self, cwd: str, limit: int) -> None:
        super().__init__(cwd, limit)
        self.states: dict[str, _States] = {}
        self.broken: set[str] = set()

    def change(self, raw: str, before: str | None, after: str) -> None:
        self.entry(raw)
        known = self.states.get(raw)
        if known is None:
            self.hold(0, len(before or "") + len(after))
            self.states[raw] = _States(before, after)
        else:
            self.hold(len(known.after), len(after))
            known.after = after

    def result(self) -> TurnDiff:
        for raw, states in self.states.items():
            if raw in self.broken:
                continue
            change = self.files[raw]
            fragments = (change.added, change.removed)
            if max(len(split_lines(states.before or "")), len(split_lines(states.after))) > DIFF_MAX_LINES:
                change.exact, change.too_big, change.added, change.removed = True, True, None, None
                continue
            text, added, removed = file_diff(change.path, states.before, states.after)
            if text:
                change.exact, change.text, change.added, change.removed = True, text, added, removed
            elif not change.sub_edits:
                del self.files[raw]
            else:
                change.added, change.removed = fragments
        for raw in self.broken:
            if raw in self.files and not self.files[raw].exact and not self.files[raw].sub_edits:
                del self.files[raw]
        return super().result()


class _Agy(_Whole):
    MARKERS = (b'"diff"', b'"edit"', b'"execute"')

    def take(self, record: dict[str, Any]) -> None:
        if "sent" in record:
            return
        message = record.get("received", record)
        if not isinstance(message, dict) or message.get("method") != "session/update":
            return
        params = message.get("params")
        update = params.get("update") if isinstance(params, dict) else None
        if not isinstance(update, dict) or update.get("sessionUpdate") not in ("tool_call_update", "tool_call"):
            return
        if update.get("status") != "completed":
            return
        if update.get("kind") == "execute" and update.get("name") != "call_mcp_tool":
            self.commands.add(str(update.get("toolCallId") or len(self.commands)))
        blocks = [block for block in update.get("content") or [] if isinstance(block, dict) and block.get("type") == "diff"]
        if not blocks:
            if update.get("kind") == "edit":
                self.skipped += 1
            return
        for block in blocks:
            path, new, old = block.get("path"), block.get("newText"), block.get("oldText")
            if not isinstance(path, str) or not path or not isinstance(new, str) or not (old is None or isinstance(old, str)):
                self.skipped += 1
                continue
            self.change(self.key(path), old, new)


class _Claude(_Whole):
    MARKERS = (b'"tool_use',)

    def __init__(self, cwd: str, limit: int) -> None:
        super().__init__(cwd, limit)
        self.uses: dict[str, tuple[str, dict[str, Any], bool]] = {}

    def take(self, record: dict[str, Any]) -> None:
        message = record.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            return
        sub = isinstance(record.get("parent_tool_use_id"), str)
        for item in content:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "tool_use" and item.get("name") == "Bash":
                self.commands.add(str(item.get("id")))
            elif item.get("type") == "tool_use" and item.get("name") in (*CLAUDE_EDIT_TOOLS, *CLAUDE_OTHER_EDIT_TOOLS):
                inputs = item.get("input") if isinstance(item.get("input"), dict) else {}
                kept = inputs if sub and item.get("name") in CLAUDE_EDIT_TOOLS else {}
                self.hold(0, _size(kept))
                self.uses[str(item.get("id"))] = (str(item["name"]), kept, sub)
            elif item.get("type") == "tool_result" and str(item.get("tool_use_id")) in self.uses:
                name, inputs, from_sub = self.uses.pop(str(item.get("tool_use_id")))
                self.hold(_size(inputs), 0)
                if item.get("is_error"):
                    continue
                outcome = record.get("tool_use_result")
                if name not in CLAUDE_EDIT_TOOLS:
                    self.skipped += 1
                elif isinstance(outcome, dict):
                    self.take_result(name, outcome)
                elif from_sub and outcome is None:
                    self.take_fragment(name, inputs)
                elif not isinstance(outcome, str):
                    self.skipped += 1

    def take_result(self, name: str, outcome: dict[str, Any]) -> None:
        path = outcome.get("filePath")
        original = outcome.get("originalFile")
        if not isinstance(path, str) or not path:
            self.skipped += 1
            return
        raw = self.key(path)
        if name == "Write":
            after = outcome.get("content")
            before = None if outcome.get("type") == "create" else original
            if not isinstance(after, str) or not (before is None or isinstance(before, str)):
                after = None
        else:
            before = original
            after = apply_patch(original, outcome.get("structuredPatch")) if isinstance(original, str) else None
        if after is None:
            self.skipped += 1
            self.entry(raw)
            self.broken.add(raw)
            return
        self.change(raw, before if isinstance(before, str) else None, after)

    def take_fragment(self, name: str, inputs: dict[str, Any]) -> None:
        path = inputs.get("file_path")
        if not isinstance(path, str) or not path:
            self.skipped += 1
            return
        if name == "Write":
            new, old = inputs.get("content"), ""
            header = tr("子 agent 写入的全文，原内容未知")
        else:
            new, old = inputs.get("new_string"), inputs.get("old_string")
            header = tr("子 agent 的修改，位置未知")
        if not isinstance(new, str) or not isinstance(old, str):
            self.skipped += 1
            return
        change = self.entry(self.key(path))
        minus, plus = [line.rstrip("\n") for line in split_lines(old)], [line.rstrip("\n") for line in split_lines(new)]
        body = "".join(f"-{line}\n" for line in minus) + "".join(f"+{line}\n" for line in plus)
        text = f"--- a/{change.path}\n+++ b/{change.path}\n@@ {header} @@\n{body}"
        self.hold(0, len(text))
        change.fragments.append(text)
        change.sub_edits += 1
        change.added = (change.added or 0) + len(plus)
        change.removed = (change.removed or 0) + len(minus)


def _size(values: dict[str, Any]) -> int:
    return sum(len(value) for value in values.values() if isinstance(value, str))


_LINE = re.compile(r"[^\n]*\n|[^\n]+\Z")


def split_lines(text: str) -> list[str]:
    return _LINE.findall(text)


def apply_patch(original: str, hunks: Any) -> str | None:
    if not isinstance(hunks, list):
        return None
    lines = split_lines(original)
    eol = "\r\n" if lines and lines[0].endswith("\r\n") else "\n"
    out: list[str] = []
    position = 0
    for hunk in hunks:
        if not isinstance(hunk, dict):
            return None
        start, body = hunk.get("oldStart"), hunk.get("lines")
        if not isinstance(start, int) or not isinstance(body, list):
            return None
        index = max(start - 1, 0)
        if index < position or index > len(lines):
            return None
        out.extend(lines[position:index])
        position = index
        for number, line in enumerate(body):
            if not isinstance(line, str) or not line:
                return None
            tag, text = line[0], line[1:]
            if tag == "\\":
                continue
            bare = number + 1 < len(body) and isinstance(body[number + 1], str) and body[number + 1].startswith("\\")
            if tag in " -":
                if position >= len(lines):
                    return None
                old = lines[position]
                stripped = old[:-2] if old.endswith("\r\n") else old[:-1] if old.endswith("\n") else old
                if text not in (stripped, stripped + "\r"):
                    return None
                if tag == " ":
                    out.append(old)
                position += 1
            elif tag == "+":
                out.append(text if bare else text + ("\n" if text.endswith("\r") else eol))
            else:
                return None
    out.extend(lines[position:])
    return "".join(out)


def file_diff(shown: str, before: str | None, after: str) -> tuple[str, int, int]:
    if before == after:
        return "", 0, 0
    old, new = split_lines(before or ""), split_lines(after)
    lines = list(difflib.unified_diff(old, new, "/dev/null" if before is None else f"a/{shown}", f"b/{shown}"))
    text = "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in lines)
    added = sum(1 for line in lines[2:] if line.startswith("+"))
    removed = sum(1 for line in lines[2:] if line.startswith("-"))
    return text, added, removed


def fence(text: str) -> str:
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)
