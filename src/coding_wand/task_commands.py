
from __future__ import annotations

import re

from . import say_spool, send_spool, usage_spool

NAMES = {name: module.COMMAND for module in (say_spool, send_spool, usage_spool) for name in (module.COMMAND, module.FORMER)}
_HEREDOC = re.compile(r"""<<(-?)[ \t]*(?:'(\w+)'|"(\w+)")""")
_WORD_ENDS = ("", " ", "\t", "\n")
_BLANKS = " \t\n"


def lone_call(command: object) -> str | None:
    if not isinstance(command, str) or "\r" in command or "\x00" in command:
        return None
    line = command.strip(_BLANKS)
    typed = next((name for name in NAMES
                  if line == name or line.startswith(name) and line[len(name)] in " \t<"), None)
    if typed is None:
        return None
    name = NAMES[typed]
    rest, quote, heredoc = line[len(typed):], "", None
    at = 0
    while at < len(rest):
        char = rest[at]
        if quote == "'":
            quote = "" if char == "'" else quote
        elif char == "\\":
            at += 1
        elif char in "`$":
            return None
        elif quote == '"':
            quote = "" if char == '"' else quote
        elif char in "'\"":
            quote = char
        elif char == "\n":
            return name if heredoc is not None and _body_is_the_rest(rest[at + 1:], *heredoc) else None
        elif char == "<" and name == say_spool.COMMAND and heredoc is None:
            if rest.startswith("<<<", at):
                at += 2
            else:
                found = _HEREDOC.match(rest, at)
                if found is None or rest[found.end():found.end() + 1] not in _WORD_ENDS:
                    return None
                heredoc = (found[2] or found[3], bool(found[1]))
                at = found.end() - 1
        elif char in ";&|()<>#":
            return None
        at += 1
    return None if quote else name


def _body_is_the_rest(text: str, word: str, tabs: bool) -> bool:
    lines = text.split("\n")
    for index, line in enumerate(lines):
        if (line.lstrip("\t") if tabs else line) == word:
            return not "".join(lines[index + 1:]).strip(_BLANKS)
    return True


def says(command: object) -> bool:
    return lone_call(command) == say_spool.COMMAND


_SPEAKS = re.compile(
    r"(?:^|[;&|\n({]|\b(?:then|do|else)[ \t])[ \t]*(?:\w+=\S*[ \t]+)*(?:[^\s;&|()<>'\"`$]*/)?"
    + f"(?:{re.escape(say_spool.COMMAND)}|{re.escape(say_spool.FORMER)})" + r"(?=$|[ \t\n<>;&|)])"
)


def speaks(command: object) -> bool:
    return isinstance(command, str) and _SPEAKS.search(command) is not None
