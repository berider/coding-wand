
from __future__ import annotations

import re
import unicodedata
from typing import Any

from .uploads import referenced_path_ids

ASK_MARK = "\u2753"


_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_ASK_LINE = re.compile(r"^\s*(?:[-*+>]\s*|\d+[.)]\s+)?\u2753\ufe0f?")


def _closes(line: str, fence: str) -> bool:
    run = line.strip()
    return len(run) >= len(fence) and set(run) == {fence[0]}


class _Fences:

    def __init__(self, track: bool = True) -> None:
        self.track = track
        self.open: str | None = None

    def feed(self, line: str) -> bool:
        if not self.track:
            return False
        match = _FENCE.match(line)
        if self.open is None:
            if match is None:
                return False
            self.open = match.group(1)
            return True
        if _closes(line, self.open):
            self.open = None
        return True


_ASK_HEAD = re.compile(r"\*\*\u2753 (?:待你处理|Waiting on you) · (?P<label>.+)\*\*(?:（(?P<zh>\d{1,9}) 件）| \((?P<en>\d{1,9})\))")
_ASK_POINTER = re.compile(r"\*\u2753 (?:「待你处理」已更新为下面那张（共 \d+ 件）。"
                          r"|This \"Waiting on you\" card has a newer copy below \(\d+ in all\)\.)\*")
_ASK_ITEM = re.compile(r"\*\*(\d{1,9})\.\*\* ?(.*)")
_ASK_REF = re.compile(r" \*(?:回合|turn) ([^\s*]+)\*$")
_WHERE = re.compile(
    r"\*[（(](?:(?:(?:进度第 (?P<zh>\d{1,9}) 条|progress entry (?P<en>\d{1,9})) · )?(?P<at>\d{1,2}:\d{2}))?"
    r"(?:(?: · |(?<=[（(]))(?:背景见第 (?P<under_zh>\d{1,9}) 件|background under item (?P<under_en>\d{1,9})"
    r"|(?P<left>背景留在进度卡，这里放不下|background left on the progress card: no room here)))?[）)]\*")
_BACKGROUND_FOLD = re.compile(r"(`{3,})spoiler (?:背景|Background)")


def is_ask_pointer(content: str) -> bool:
    return _ASK_POINTER.fullmatch(content.strip()) is not None


def ask_kind(content: str) -> str:
    if content.startswith("**" + TELL_MARK):
        return "tell" if parse_tell(content) is not None else ""
    if content.startswith("**" + ASK_MARK):
        return "ask" if parse_ask(content) is not None else ""
    return "ask_old" if content.startswith("*" + ASK_MARK) and is_ask_pointer(content) else ""


def _ask_items(lines: list[str], track: bool) -> list[list[str]]:
    items: list[list[str]] = []
    fences = _Fences(track)
    blank = True
    for line in lines:
        match = _ASK_ITEM.fullmatch(line) if blank and fences.open is None else None
        if match is not None and int(match.group(1)) == len(items) + 1:
            items.append([match.group(2)])
            fences = _Fences(track)
        elif items:
            items[-1].append(line)
            fences.feed(line)
        blank = not line.strip()
    return items


def parse_ask(content: str) -> dict[str, Any] | None:
    lines = content.split("\n")
    head = _ASK_HEAD.fullmatch(lines[0].strip())
    if head is None:
        return None
    body = lines[1:]
    while body and not body[-1].strip():
        body.pop()
    ref = None
    if (len(body) >= 2 and not body[-2].strip() and body[-1].startswith("*") and not body[-1].startswith("**")
            and _WHERE.fullmatch(body[-1].strip()) is None):
        found = _ASK_REF.search(body[-1])
        ref = found.group(1) if found else None
        body = body[:-2]
    raw = _ask_items(body, True)
    count = int(head.group("zh") or head.group("en"))
    if len(raw) != count:
        loose = _ask_items(body, False)
        if len(loose) == count:
            raw = loose
    if not raw:
        return None
    items = []
    under: dict[int, int] = {}
    for number, item_lines in enumerate(raw, 1):
        item_lines, background = _without_fold(item_lines)
        entry = at = None
        where = _WHERE.fullmatch(item_lines[-1].strip()) if len(item_lines) > 1 else None
        if where is not None and (where.group("at") or where.group("under_zh") or where.group("under_en")
                                  or where.group("left")):
            entry = int(where.group("zh") or where.group("en") or 0) or None
            at = where.group("at")
            under[number] = int(where.group("under_zh") or where.group("under_en") or 0)
            item_lines = item_lines[:-1]
        text = "\n".join(item_lines).strip()
        if text.startswith(ASK_MARK):
            text = text[len(ASK_MARK):].lstrip("\ufe0f ")
        options, text = options_of(text)
        items.append({"n": number, "text": text, "entry": entry, "at": at, "options": options,
                      "background": background})
    for item in items:
        holder = under.get(item["n"], 0)
        if item["background"] is None and 0 < holder <= len(items):
            item["background"] = items[holder - 1]["background"]
    return {"label": head.group("label"), "ref": ref, "items": items}


def _without_fold(lines: list[str]) -> tuple[list[str], str | None]:
    end = len(lines)
    while end and not lines[end - 1].strip():
        end -= 1
    lines = lines[:end]
    if len(lines) > 2 and re.fullmatch(r"`{3,}", lines[-1]):
        for index in range(len(lines) - 2, 0, -1):
            opening = _BACKGROUND_FOLD.fullmatch(lines[index])
            if opening is not None and opening.group(1) == lines[-1] and not lines[index - 1].strip():
                kept = lines[:index]
                while kept and not kept[-1].strip():
                    kept.pop()
                return kept, "\n".join(lines[index + 1:-1]).strip("\n") or None
    return lines, None


TELL_MARK = "\U0001f4e8"
_TELL_HEAD = re.compile(
    r"\*\*\U0001f4e8 (?:第 (?P<zh>\d{1,9}) 条 · 转给「(?P<zh_name>.+)」\*\*（(?P<zh_state>.+)）"
    r"|No\. (?P<en>\d{1,9}) · for “(?P<en_name>.+)”\*\* \((?P<en_state>.+)\))")
_TELL_HEAD_ACROSS = re.compile(
    r"\*\*\U0001f4e8 (?:第 (?P<zh>\d{1,9}) 条 · 转给「(?P<zh_name>[^「」]+)」（机器「(?P<zh_machine>[^「」]+)」）\*\*（(?P<zh_state>.+)）"
    r"|No\. (?P<en>\d{1,9}) · for “(?P<en_name>[^“”]+)” on “(?P<en_machine>[^“”]+)”\*\* \((?P<en_state>.+)\))")
TELL_HEAD_MOST = 1000
_TELL_WAITING = ("等你同意", "waiting for your OK")
_TELL_SENT = re.compile(r"(?:已发送|sent) · (\d{1,2}:\d{2})")
_TELL_NOT_SENT = re.compile(r"(?:没有发：|not sent: )(.+)")
_TELL_HOW = re.compile(
    r"`/tell ok (\d{1,9})` (?:发送，`/tell no \1` 不发；\d+ 小时内没有回复就不发。"
    r"|sends it, `/tell no \1` does not; without an answer within \d+ hours it is not sent\.)")
_TELL_HOW_ACROSS = re.compile(
    r"(?:要发，请点这张卡片上的「发送」（打 `/tell ok (?P<zh>\d{1,9})` 发不了）；`/tell no (?P=zh)` 不发；\d+ 小时内没有回复就不发。"
    r"|To send it, press “Send” on this card \(typing `/tell ok (?P<en>\d{1,9})` won't\); `/tell no (?P=en)` does not send it; "
    r"without an answer within \d+ hours it is not sent\.)")
TELL_SECONDS = 24 * 3600
TELL_TEXT_MOST = 8000
_UNSEEN = ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp")
_BLANK = frozenset((
    0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, *range(0x180B, 0x1810), 0x2065, 0x2800, 0x3164, *range(0xFE00, 0xFE0F), 0xFFA0,
    *range(0xFFF0, 0xFFF9), *range(0xE0100, 0xE01F0)))
_EMOJI_SELECTOR = "\ufe0f"
_MARKS_MOST = 2

_OWN_MARKS = {0x300C: 0x300E, 0x300D: 0x300F, 0x201C: 0x2018, 0x201D: 0x2019, 0xFF08: 0xFF3B, 0xFF09: 0xFF3D,
              ord("("): "[", ord(")"): "]", ord("*"): 0xFF0A, ord("`"): "'"}


def name_key(value: str) -> str:
    return " ".join(value.split()).translate(_OWN_MARKS)


def all_seen(text: str) -> bool:
    base, marks = "", 0
    for char in text:
        category = unicodedata.category(char)
        if char in "\n\t":
            base, marks = "", 0
        elif category in _UNSEEN or ord(char) in _BLANK:
            return False
        elif category not in ("Mn", "Me"):
            base, marks = category, 0
        else:
            marks += 1
            seen = base[:1] in tuple("LNPS")
            if (char == _EMOJI_SELECTOR and not (seen and marks == 1)) or marks > _MARKS_MOST or not (seen or base == "Mc"):
                return False
    return True


_TELL_FENCE = re.compile(r"`{3,}")


def _tell_text(rest: list[str]) -> str | None:
    if rest and _TELL_FENCE.fullmatch(rest[0]):
        fence = rest[0]
        if fence not in rest[1:]:
            return None
        end = rest.index(fence, 1)
        text = "\n".join(rest[1:end])
        longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
        if end == 1 or len(fence) != max(3, longest + 1):
            return None
        del rest[:end + 1]
        return text
    quoted = []
    while rest and (rest[0] == ">" or rest[0].startswith("> ")):
        quoted.append(rest.pop(0)[2:])
    return "\n".join(quoted) if quoted else None


def parse_tell(content: str) -> dict[str, Any] | None:
    lines = content.split("\n")
    if len(lines[0]) > TELL_HEAD_MOST:
        return None
    if len(lines) < 3 or lines[1] != "":
        return None
    return _tell_data(lines, _TELL_HEAD_ACROSS.fullmatch(lines[0]), True) or _tell_data(lines, _TELL_HEAD.fullmatch(lines[0]), False)


def _tell_data(lines: list[str], head: re.Match[str] | None, across: bool) -> dict[str, Any] | None:
    if head is None:
        return None
    number = int(head.group("zh") or head.group("en"))
    said = head.group("zh_state") or head.group("en_state")
    to, machine = head.group("zh_name") or head.group("en_name"), None
    rest = lines[2:]
    fenced = _TELL_FENCE.fullmatch(rest[0]) is not None
    text = _tell_text(rest)
    if text is None:
        return None
    if across:
        machine = head.group("zh_machine") or head.group("en_machine")
        if not fenced or len(text) > TELL_TEXT_MOST or not all_seen(text) or referenced_path_ids(text) \
                or name_key(to) != to or name_key(machine) != machine:
            return None
    at = why = None
    if said in _TELL_WAITING:
        pattern = _TELL_HOW_ACROSS if across else _TELL_HOW
        how = pattern.fullmatch(rest[1]) if len(rest) == 2 and rest[0] == "" else None
        if how is None or int(next(filter(None, how.groups()))) != number:
            return None
        state = "waiting"
    elif rest:
        return None
    elif (sent := _TELL_SENT.fullmatch(said)) is not None:
        state, at = "sent", sent.group(1)
    elif (unsent := _TELL_NOT_SENT.fullmatch(said)) is not None:
        state, why = "not_sent", unsent.group(1)
    else:
        return None
    return {"number": number, "to": to, "state": state, "at": at, "why": why, "text": text,
            **({} if machine is None else {"machine": machine})}


def tell_field(row: Any) -> dict[str, Any]:
    card = parse_tell(row["content"]) if row["kind"] == "tell" else None
    return {} if card is None else {"card": {**card, **({} if row["delivered"] is None else {"delivered": True})}}


MIN_LIST_OPTIONS = 2
MAX_OPTIONS = 8
MAX_OPTION_CHARS = 80

_LIST_LINE = re.compile(r" {0,3}(?:[-*+]|\d{1,2}[.)])\s+(\S.*)")

_QUOTED = (r"(?:「([^「」\n]+)」|『([^『』\n]+)』|\u201c([^\u201c\u201d\n]+)\u201d|\"([^\"\n]+)\""
           r"|(?<![A-Za-z])'([^'\n]+)'(?![A-Za-z]))")
_NOT_QUOTED = r"(?<![「『\u201c\"'])"
_NOT_NEGATED = r"(?<!不用)(?<!不必)(?<!无需)(?<!不要)(?<![别不没未勿])"
_NOT_NEAR = r"(?<![别不没未勿])(?<![别不没未勿].)(?<![别不没未勿]..)"
_REPLY = (
    r"(?:" + _NOT_QUOTED + _NOT_NEGATED + r"(?:回复|回答|答复|回一句|回一声|回个|回我)"
    r"|(?:^|(?<=[\s，。；：、！？,.;:!?（(你您请就可再或要接需则时后都以话]))" + _NOT_NEAR + r"回"
    r"|(?i:(?<!n't )(?<!not )(?<!never )" + _NOT_QUOTED + r"\b(?:reply|answer|respond)(?:\s+with)?))"
)
_JOIN = r"\s*(?:[,，、/／]\s*(?:(?:或者|或|or\b)\s*)?|(?:或者|或|or\b)\s*)"
_REPLY_CHOICES = re.compile(_REPLY + r"\s*(?:[:：]\s*)?(" + _QUOTED + r"(?:" + _JOIN + _QUOTED + r")*)", re.MULTILINE)
_QUOTED_ONE = re.compile(_QUOTED)

_TICKS = re.compile(r"`+")
_PLAIN = (
    (re.compile(r"\[([^\[\]\n]+)\]\([^()\n]*\)"), r"\1"),
    (re.compile(r"\*\*(.+?)\*\*"), r"\1"),
    (re.compile(r"~~(.+?)~~"), r"\1"),
    (re.compile(r"(?<![\w*])\*([^*\s](?:[^*]*[^*\s])?)\*(?![\w*])"), r"\1"),
)


def _code_spans(line: str) -> list[tuple[int, int, str]]:
    runs = [(match.start(), match.end()) for match in _TICKS.finditer(line)]
    following: list[int | None] = [None] * len(runs)
    last: dict[int, int] = {}
    for index in range(len(runs) - 1, -1, -1):
        length = runs[index][1] - runs[index][0]
        following[index] = last.get(length)
        last[length] = index
    spans, index = [], 0
    while index < len(runs):
        closing = following[index]
        if closing is None:
            index += 1
            continue
        spans.append((runs[index][0], runs[closing][1], line[runs[index][1]:runs[closing][0]]))
        index = closing + 1
    return spans


def _without_code(line: str, instead: Any) -> str:
    pieces, at = [], 0
    for start, end, inside in _code_spans(line):
        pieces += [line[at:start], instead(start, end, inside)]
        at = end
    pieces.append(line[at:])
    return "".join(pieces)


def _plain(text: str) -> str:
    kept: list[str] = []

    def keep(start: int, end: int, inside: str) -> str:
        kept.append(inside.strip())
        return f"\x00{len(kept) - 1}\x00"

    text = _without_code(text.replace("\x00", ""), keep)
    for pattern, with_ in _PLAIN:
        text = pattern.sub(with_, text)
    text = re.sub(r"\x00(\d+)\x00", lambda match: kept[int(match.group(1))], text)
    return " ".join(text.split())


def _usable(options: list[str], least: int) -> bool:
    return (least <= len(options) <= MAX_OPTIONS
            and all(0 < len(option) <= MAX_OPTION_CHARS and not option.startswith("/") for option in options))


def options_of(text: str) -> tuple[list[str], str]:
    lines = text.split("\n")
    fences = _Fences()
    outside: list[int] = []
    for index, line in enumerate(lines):
        if not fences.feed(line):
            outside.append(index)
    listed = [(index, match.group(1)) for index in outside[1:] if (match := _LIST_LINE.fullmatch(lines[index]))]
    options = list(dict.fromkeys(_plain(option) for _index, option in listed))
    if listed and _usable(options, MIN_LIST_OPTIONS):
        taken = {index for index, _option in listed}
        return options, "\n".join(line for index, line in enumerate(lines) if index not in taken).strip()
    prose = "\n".join(_without_code(lines[index], lambda start, end, inside: " " * (end - start)) for index in outside)
    found = _REPLY_CHOICES.search(prose)
    if found is not None:
        options = list(dict.fromkeys(
            " ".join(next(group for group in match.groups() if group is not None).split())
            for match in _QUOTED_ONE.finditer(found.group(1))))
        if _usable(options, 1):
            return options, text
    return [], text


def split_asked(text: str) -> tuple[list[str], str]:
    items: list[str] = []
    rest: list[str] = []
    current: list[str] | None = None
    fence: str | None = None

    def done() -> None:
        item = "\n".join(current or []).strip()
        if item and item != ASK_MARK:
            items.append(item)

    for line in text.splitlines():
        match = _FENCE.match(line)
        if fence is not None or match:
            if fence is None:
                fence = match.group(1)
            elif _closes(line, fence):
                fence = None
            if current is None:
                rest.append(line)
            else:
                current.append(line.rstrip())
            continue
        mark = _ASK_LINE.match(line)
        if mark:
            done()
            current = [ASK_MARK + " " + line[mark.end():].strip()]
        elif current is not None and line.strip():
            current.append(line.rstrip())
        else:
            if current is not None:
                done()
                current = None
            if line.strip():
                rest.append(line)
            elif rest and rest[-1].strip():
                rest.append("")
    done()
    return items, "\n".join(rest).strip()


def background(entry_text: str) -> str | None:
    return split_asked(entry_text)[1] or None


_PROGRESS_LABEL = re.compile(r"\*\*(?P<label>.+) · (?:本轮进度|progress)\*\*")
_ENTRY_HEAD = re.compile(r"\*\*(\d{1,9})\. (状态|进度|Status|Progress)\*\*")
_ENTRY_KINDS = {"状态": "status", "Status": "status", "进度": "progress", "Progress": "progress"}
_TOOL_FOLD = re.compile(r"```spoiler \U0001f527 ")
_TOOL_LINE = re.compile(r"\*\*(\d{1,9})\.\*\* ")
_PROGRESS_REF = re.compile(r" · (?:回合|turn) ([^\s*]+)\*$")
_ONE_ITALIC_LINE = re.compile(r"\*(?!\*)[^\n]*\*")
_THINKING = re.compile(r"\*(?:思考中…|思考中，约 [\d,]+ token|Thinking…|Thinking, about [\d,]+ tokens)\*")
_LATEST = re.compile(r"\*(?:最近：|Latest:)\* ")
_TASKS = re.compile(r"\*\*(?:任务清单|Task list)\*\*(?:\n(?:\u2705|\U0001f504|\u2b1c) [^\n]*)+")


def _entries(lines: list[str]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    expected: int | None = None
    in_fold = False
    blank = True
    for line in lines:
        if in_fold:
            number = _TOOL_LINE.match(line)
            if number is not None:
                expected = int(number.group(1)) + 1
            elif line.strip() == "```":
                in_fold = False
            blank = not line.strip()
            continue
        if blank:
            head = _ENTRY_HEAD.fullmatch(line)
            if head is not None and expected in (None, int(head.group(1))):
                current = {"n": int(head.group(1)), "kind": _ENTRY_KINDS[head.group(2)], "lines": []}
                entries.append(current)
                expected = current["n"] + 1
                blank = False
                continue
            if _TOOL_FOLD.match(line):
                current, in_fold, blank = None, True, False
                continue
        if current is not None:
            current["lines"].append(line)
        blank = not line.strip()
    return entries


def parse_progress(content: str) -> dict[str, Any]:
    head, _, rest = content.partition("\n")
    label = _PROGRESS_LABEL.fullmatch(head.strip())
    blocks = rest.strip("\n").split("\n\n") if rest.strip() else []
    ref = None
    if blocks and _ONE_ITALIC_LINE.fullmatch(blocks[-1]):
        found = _PROGRESS_REF.search(blocks.pop())
        ref = found.group(1) if found else None
    if len(blocks) > 1 and blocks[-1] == blocks[0] and _ONE_ITALIC_LINE.fullmatch(blocks[-1]):
        blocks.pop()
    if blocks and _TASKS.fullmatch(blocks[-1]):
        blocks.pop()
    if blocks and _THINKING.fullmatch(blocks[-1]):
        blocks.pop()
    if blocks and _LATEST.match(blocks[-1]) and "\n" not in blocks[-1]:
        blocks.pop()
    if blocks and _ONE_ITALIC_LINE.fullmatch(blocks[0]):
        blocks.pop(0)
    entries = _entries("\n\n".join(blocks).split("\n"))
    return {
        "label": label.group("label") if label else "",
        "ref": ref,
        "entries": [{"n": entry["n"], "kind": entry["kind"], "text": "\n".join(entry["lines"]).strip("\n")}
                    for entry in entries],
    }
