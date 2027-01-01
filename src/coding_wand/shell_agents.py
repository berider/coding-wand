
from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass, field

from .i18n import tr

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _Program:
    kind: str
    subcommands: frozenset[str] = frozenset()
    flags: frozenset[str] = frozenset()
    always: bool = False
    valued: frozenset[str] = frozenset()


PROGRAMS: dict[str, _Program] = {
    "codex": _Program("codex", subcommands=frozenset({"exec", "e"}), valued=frozenset({
        "-c", "--config", "-m", "--model", "-p", "--profile", "-s", "--sandbox", "-a", "--ask-for-approval",
        "-C", "--cd", "-i", "--image", "--enable", "--disable", "--add-dir", "--local-provider"})),
    "agy": _Program("antigravity", flags=frozenset({"-p", "--print"})),
    "claude": _Program("claude", flags=frozenset({"-p", "--print"})),
    "agy_headless.py": _Program("antigravity", always=True),
}
KINDS = ("codex", "antigravity", "claude")
LABELS = {"codex": "Codex", "antigravity": "Antigravity", "claude": "Claude"}
_ONLY_ASKING = frozenset({"-h", "--help", "-V", "--version"})

_WRAPPERS: dict[str, tuple[frozenset[str], int]] = {
    "nohup": (frozenset(), 0),
    "setsid": (frozenset(), 0),
    "timeout": (frozenset({"-s", "--signal", "-k", "--kill-after"}), 1),
    "env": (frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}), 0),
    "nice": (frozenset({"-n", "--adjustment"}), 0),
    "exec": (frozenset({"-a"}), 0),
    "command": (frozenset(), 0),
    "time": (frozenset({"-f", "--format", "-o", "--output"}), 0),
    "stdbuf": (frozenset({"-i", "-o", "-e"}), 0),
    "flock": (frozenset({"-w", "--timeout", "-E", "--conflict-exit-code"}), 1),
}
_RESERVED = frozenset({"!", "{", "}", "if", "then", "else", "elif", "fi", "do", "done", "while", "until"})
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
_PYTHON = re.compile(r"python(?:\d+(?:\.\d+)?)?$")
_PYTHON_VALUED = frozenset({"-X", "-W", "--check-hash-based-pycs"})
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_MAX_DEPTH = 6


def started(command: object) -> list[tuple[str, bool]]:
    if not isinstance(command, str) or not command.strip():
        return []
    return _Scanner(command, 0).run()


class _Scanner:

    def __init__(self, text: str, depth: int) -> None:
        self.text = text
        self.depth = depth
        self.at = 0
        self.word: list[str] | None = None
        self.words: list[str] = []
        self.skip_next = False
        self.heredocs: list[tuple[str, bool]] = []
        self.nested: list[tuple[str, bool]] = []
        self.frames: list[tuple[list[tuple[str, bool]], list[tuple[str, bool]]]] = [([], [])]

    def run(self) -> list[tuple[str, bool]]:
        text = self.text
        while self.at < len(text):
            char = text[self.at]
            if char in " \t":
                self._end_word()
            elif char == "\n":
                self._end_command()
                self._separator(background=False)
                self.at += 1
                self._skip_heredocs()
                continue
            elif char == "#" and self.word is None:
                end = text.find("\n", self.at)
                self.at = len(text) if end == -1 else end
                continue
            elif char == "\\":
                if text.startswith("\n", self.at + 1):
                    self.at += 2
                    continue
                self._add(text[self.at + 1:self.at + 2])
                self.at += 2
                continue
            elif char == "'":
                end = text.find("'", self.at + 1)
                end = len(text) if end == -1 else end
                self._add(text[self.at + 1:end])
                self.at = end + 1
                continue
            elif char == '"':
                self._double_quoted()
                continue
            elif char == "`":
                end = self._closing_backtick(self.at + 1)
                self._substitution(text[self.at + 1:end])
                self._add("`…`")
                self.at = end + 1
                continue
            elif char == "$" and text.startswith("$(", self.at):
                end = _matching_paren(text, self.at + 2)
                self._substitution(text[self.at + 2:end])
                self._add("$(…)")
                self.at = end + 1
                continue
            elif char in "<>" and text.startswith("(", self.at + 1):
                end = _matching_paren(text, self.at + 2)
                self._substitution(text[self.at + 2:end])
                self._add("<(…)")
                self.at = end + 1
                continue
            elif char in "<>" or char == "&" and text.startswith(">", self.at + 1):
                self._redirection()
                continue
            elif char in ";&|":
                operator = char
                if text.startswith(char * 2, self.at) or text.startswith("|&", self.at):
                    operator = text[self.at:self.at + 2]
                self._end_command()
                if operator in (";", ";;"):
                    self._separator(background=False)
                elif operator == "&":
                    self._separator(background=True)
                self.at += len(operator)
                continue
            elif char == "(" and self.word is None:
                self._end_command()
                self.frames.append(([], []))
            elif char == ")":
                self._end_command()
                if len(self.frames) > 1:
                    done, open_ = self.frames.pop()
                    self.frames[-1][1].extend(done + open_)
            else:
                self._add(char)
            self.at += 1
        self._end_command()
        found: list[tuple[str, bool]] = []
        for done, open_ in self.frames:
            found += done + open_
        return found


    def _add(self, piece: str) -> None:
        if self.word is None:
            self.word = []
        self.word.append(piece)

    def _end_word(self) -> None:
        if self.word is None:
            return
        word = "".join(self.word)
        self.word = None
        if self.skip_next:
            self.skip_next = False
        else:
            self.words.append(word)

    def _double_quoted(self) -> None:
        text = self.text
        self._add("")
        at = self.at + 1
        while at < len(text) and text[at] != '"':
            if text[at] == "\\" and at + 1 < len(text):
                self._add(text[at + 1] if text[at + 1] in '$`"\\' else text[at:at + 2])
                at += 2
            elif text.startswith("$(", at):
                end = _matching_paren(text, at + 2)
                self._substitution(text[at + 2:end])
                self._add("$(…)")
                at = end + 1
            elif text[at] == "`":
                end = self._closing_backtick(at + 1)
                self._substitution(text[at + 1:end])
                self._add("`…`")
                at = end + 1
            else:
                self._add(text[at])
                at += 1
        self.at = at + 1

    def _closing_backtick(self, at: int) -> int:
        while at < len(self.text) and self.text[at] != "`":
            at += 2 if self.text[at] == "\\" else 1
        return min(at, len(self.text))

    def _substitution(self, script: str) -> None:
        if self.depth < _MAX_DEPTH:
            self.nested += _Scanner(script, self.depth + 1).run()

    def _redirection(self) -> None:
        text = self.text
        if self.word is not None and "".join(self.word).isdigit():
            self.word = None
        else:
            self._end_word()
        match = re.match(r"<<<|<<-|<<|<>|<&|>>|>&|>\||&>>|&>|<|>", text[self.at:])
        operator = match.group(0) if match else text[self.at]
        self.at += len(operator)
        if operator in ("<<", "<<-"):
            while self.at < len(text) and text[self.at] in " \t":
                self.at += 1
            start = self.at
            while self.at < len(text) and text[self.at] not in " \t\n;&|<>()":
                self.at += 1
            word = re.sub(r"""['"\\]""", "", text[start:self.at])
            if word:
                self.heredocs.append((word, operator == "<<-"))
            return
        self.skip_next = True

    def _skip_heredocs(self) -> None:
        text = self.text
        while self.heredocs:
            word, tabs = self.heredocs.pop(0)
            while self.at < len(text):
                end = text.find("\n", self.at)
                end = len(text) if end == -1 else end
                line = text[self.at:end]
                self.at = min(end + 1, len(text))
                if (line.lstrip("\t") if tabs else line) == word:
                    break


    def _end_command(self) -> None:
        self._end_word()
        self.skip_next = False
        found = self.nested + _programs(self.words, self.depth)
        self.frames[-1][1].extend(found)
        self.words, self.nested = [], []

    def _separator(self, *, background: bool) -> None:
        done, open_ = self.frames[-1]
        done.extend((kind, detached or background) for kind, detached in open_)
        open_.clear()


def _matching_paren(text: str, at: int) -> int:
    depth, quote = 1, ""
    while at < len(text):
        char = text[at]
        if quote:
            if char == "\\" and quote == '"':
                at += 1
            elif char == quote:
                quote = ""
        elif char == "\\":
            at += 1
        elif char in "'\"":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return at
        at += 1
    return len(text)


def _name(word: str) -> str:
    return word.rstrip("/").rsplit("/", 1)[-1]


def _after_options(words: list[str], at: int, valued: frozenset[str]) -> int:
    while at < len(words) and words[at].startswith("-") and words[at] != "-":
        if words[at] == "--":
            return at + 1
        at += 2 if words[at] in valued else 1
    return at


def _programs(words: list[str], depth: int) -> list[tuple[str, bool]]:
    at = 0
    while at < len(words):
        word = words[at]
        name = _name(word)
        if word in _RESERVED or _ASSIGNMENT.match(word):
            at += 1
            continue
        if name in _WRAPPERS:
            valued, positional = _WRAPPERS[name]
            at = _after_options(words, at + 1, valued) + positional
            if name == "env":
                while at < len(words) and _ASSIGNMENT.match(words[at]):
                    at += 1
            continue
        if name in _SHELLS:
            return _shell(words, at + 1, depth)
        if _PYTHON.match(name):
            at = _after_options(words, at + 1, _PYTHON_VALUED)
            if at < len(words) and words[at - 1] in ("-c", "-m"):
                return []
            name = _name(words[at]) if at < len(words) else ""
            program = PROGRAMS.get(name)
            return [(program.kind, False)] if program is not None and program.always else []
        program = PROGRAMS.get(name)
        if program is None:
            return []
        rest = words[at + 1:]
        if _ONLY_ASKING.intersection(rest):
            return []
        if program.always:
            return [(program.kind, False)]
        if program.subcommands:
            first = _after_options(rest, 0, program.valued)
            return [(program.kind, False)] if first < len(rest) and rest[first] in program.subcommands else []
        arguments = rest[:rest.index("--")] if "--" in rest else rest
        return [(program.kind, False)] if program.flags.intersection(arguments) else []
    return []


def _shell(words: list[str], at: int, depth: int) -> list[tuple[str, bool]]:
    script = False
    while at < len(words) and words[at][:1] in "-+" and words[at] not in ("-", "--"):
        option = words[at]
        if option in ("-o", "+o", "-O", "+O"):
            at += 1
        elif not option.startswith("--") and "c" in option[1:]:
            script = True
        at += 1
    if not script or at >= len(words) or depth >= _MAX_DEPTH:
        return []
    return _Scanner(words[at], depth + 1).run()


@dataclass(frozen=True, slots=True)
class ShellAgentSummary:

    counts: tuple[tuple[str, int], ...]
    running: int = 0
    detached: int = 0

    @property
    def total(self) -> int:
        return sum(count for _kind, count in self.counts)

    def text(self) -> str:
        kinds = " · ".join(f"{LABELS[kind]} {count}" for kind, count in self.counts)
        states = [tr("运行 {count}", count=self.running)] if self.running else []
        if self.detached:
            states.append(tr("已脱离 {count} 不跟踪", count=self.detached))
        if states:
            return tr("其他 CLI {total}（{kinds}；{states}）", total=self.total, kinds=kinds, states=" · ".join(states))
        return tr("其他 CLI {total}（{kinds}）", total=self.total, kinds=kinds)


@dataclass
class _Call:
    found: list[tuple[str, bool]]
    open: bool = True
    background: bool = False
    task: str | None = None


@dataclass
class ShellAgents:

    calls: dict[str, _Call] = field(default_factory=dict)
    tasks: dict[str, str] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def call(self, call_id: str, command: object, *, background: bool = False) -> None:
        with self.lock:
            if call_id in self.calls:
                return
        try:
            found = started(command)
        except Exception:
            log.exception("shell_agents: a command line could not be read; not counted")
            found = []
        with self.lock:
            if found and call_id not in self.calls:
                self.calls[call_id] = _Call(found, background=background)

    def known(self, call_id: str) -> bool:
        with self.lock:
            return call_id in self.calls

    def result(self, call_id: str, *, task: str | None = None) -> None:
        with self.lock:
            entry = self.calls.get(call_id)
            if entry is None:
                return
            if task:
                self._bind(entry, call_id, task)
            if not entry.background:
                entry.open = False

    def task(self, call_id: str, task: str, *, background: bool) -> None:
        with self.lock:
            entry = self.calls.get(call_id)
            if entry is not None:
                self._bind(entry, call_id, task)
                entry.background = entry.background or background

    def moved(self, task: str) -> None:
        with self.lock:
            entry = self.calls.get(self.tasks.get(task, ""))
            if entry is not None:
                entry.background = True

    def task_ended(self, task: str) -> None:
        with self.lock:
            entry = self.calls.get(self.tasks.get(task, ""))
            if entry is not None:
                entry.open = False

    def denied(self, call_id: str) -> None:
        with self.lock:
            self.calls.pop(call_id, None)

    def _bind(self, entry: _Call, call_id: str, task: str) -> None:
        entry.task = task
        self.tasks[task] = call_id

    def summary(self) -> ShellAgentSummary | None:
        with self.lock:
            counts = dict.fromkeys(KINDS, 0)
            running = detached = 0
            for entry in self.calls.values():
                for kind, alone in entry.found:
                    counts[kind] += 1
                    if alone:
                        detached += 1
                    elif entry.open:
                        running += 1
        shown = tuple((kind, count) for kind, count in counts.items() if count)
        return ShellAgentSummary(shown, running=running, detached=detached) if shown else None
