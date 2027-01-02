
from __future__ import annotations

import json
import logging
import os
import re
import shlex
import stat
import threading
import time
import unicodedata
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from . import i18n
from .backends import label as backend_label
from .i18n import tr
from .attachments import names_upload
from .ingress import MAX_QUEUED, TELL_USAGE, TellRequested
from .policy import owner_of
from .transport import Elsewhere
from .transport_server import ServerApiError
from .turn_diff import fence as fence_around

log = logging.getLogger(__name__)

LIMIT_CHARS = 8000
MAX_WAITING = 3
EXPIRY_SECONDS = 24 * 3600
SWEEP_SECONDS = 60.0
MAX_RECORD_BYTES = 1024 * 1024
CARD_ROOM = 700

WAITING, SENDING, SENT = "waiting", "sending", "sent"
DECLINED, EXPIRED, GONE, FAILED, UNSURE = "declined", "expired", "gone", "failed", "unsure"

OFFER = {
    "zh": "给另一个会话的 agent 带话，运行 `agent-tell '会话名' 文字…`（`agent-tell --list` 列出对象）：只是提出，用户同意后才送，不用等。",
    "en": (" To pass a text to another session's agent, run `agent-tell '<session name>' <text>…` (`agent-tell --list` names "
           "them): only proposed, delivered once the user agrees; do not wait."),
}
PASSED_ON = {
    "zh": ("（Bot 转交：下面是会话「{name}」的 agent 写给你的话，用户看过、同意后才转给你，不是用户本人写的。"
           "要回话，运行 `agent-tell {quoted} 你的话…`，同样要用户同意后才会送到。）\n\n"),
    "en": ("(Passed on by the Bot: what follows was written to you by the agent of the session “{name}”. The user read it "
           "and agreed to pass it on; the user did not write it. To answer, run `agent-tell {quoted} <your text>…`, which "
           "again is delivered only after the user agrees.)\n\n"),
}

_LINE_BREAKS = re.compile("\r\n|[\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]")
UNSEEN = ("Cc", "Cf", "Cs", "Co", "Cn")
BLANK = frozenset((
    0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, *range(0x180B, 0x1810), 0x2065, 0x2800, 0x3164, *range(0xFE00, 0xFE0F), 0xFFA0,
    *range(0xFFF0, 0xFFF9), *range(0xE0100, 0xE01F0)))
EMOJI_SELECTOR = "\ufe0f"
MARKS_MOST = 2


class NotTaken(Exception):
    pass


_OWN_MARKS = {0x300C: 0x300E, 0x300D: 0x300F, 0x201C: 0x2018, 0x201D: 0x2019, 0xFF08: 0xFF3B, 0xFF09: 0xFF3D,
              ord("("): "[", ord(")"): "]", ord("*"): 0xFF0A, ord("`"): "'"}


def name_key(value: Any) -> str:
    return " ".join(str(value or "").split()).translate(_OWN_MARKS)


def name_of(session: Mapping[str, Any]) -> str:
    return name_key(session.get("display_name")) or name_key(session.get("current_topic"))


def clean_text(text: str) -> str:
    return _LINE_BREAKS.sub("\n", text).strip()


def unseen(text: str) -> tuple[str, int, int] | None:
    for number, line in enumerate(text.split("\n"), start=1):
        base, marks = "", 0
        for char in line:
            category = unicodedata.category(char)
            if char != "\t" and category in UNSEEN:
                return category, ord(char), number
            if ord(char) in BLANK:
                return "blank", ord(char), number
            if category not in ("Mn", "Me"):
                base, marks = category, 0
                continue
            marks += 1
            seen = base[:1] in tuple("LNPS")
            if char == EMOJI_SELECTOR and not (seen and marks == 1):
                return "blank", ord(char), number
            if marks > MARKS_MOST or not (seen or base == "Mc"):
                return "mark", ord(char), number
    return None


def unseen_kind(category: str) -> str:
    return {"blank": tr("不显示的字符（变体选择符、空白字母一类）"), "mark": tr("前面没有字的组合符号，或者连着两个以上"),
            "Cc": tr("控制字符"), "Cf": tr("格式字符（零宽字符、方向控制、标签字符、表情里的连接符一类）"),
            "Cs": tr("落单的代理码位"), "Co": tr("私用区字符")}.get(category) or tr("没有分配的码位")


def fenced(text: str) -> str:
    fence = fence_around(text)
    return f"{fence}\n{text}\n{fence}"


def machine_of(record: Mapping[str, Any]) -> str:
    return name_key(record.get("to_machine"))


def clock(when: Any) -> str:
    return time.strftime("%H:%M", time.localtime(float(when or 0)))


def with_offer(prompt: str, language: str, offer: Mapping[str, str] = OFFER) -> str:
    which = "en" if language == "en" else "zh"
    closing = ")" if which == "en" else chr(0xFF09)
    return prompt[:-1] + offer[which] + closing if prompt.endswith(closing) else prompt


def prompt_text(record: Mapping[str, Any], language: str) -> str:
    which = "en" if language == "en" else "zh"
    name = name_key(record["from_name"])
    return PASSED_ON[which].format(name=name, quoted=shlex.quote(name)) + str(record["text"])


def write_whole(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    partial = path.parent / f".{uuid.uuid4().hex}.tmp"
    handle = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
    try:
        try:
            os.write(handle, text.encode("utf-8"))
        finally:
            os.close(handle)
        os.replace(partial, path)
    except BaseException:
        try:
            os.unlink(partial)
        except OSError:
            pass
        raise


class Proposals:

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.closed = folder / "closed"

    def _write(self, path: Path, text: str) -> None:
        write_whole(path, text)

    @staticmethod
    def _read(path: Path) -> dict[str, Any] | None:
        try:
            handle = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
        except OSError:
            return None
        try:
            info = os.fstat(handle)
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_RECORD_BYTES:
                return None
            data = os.read(handle, MAX_RECORD_BYTES + 1)
        except OSError:
            return None
        finally:
            os.close(handle)
        try:
            record = json.loads(data.decode("utf-8"))
        except ValueError:
            return None
        if not isinstance(record, dict) or str(record.get("number")) != path.stem:
            return None
        if not all(isinstance(record.get(key), str) for key in ("state", "text", "from_session", "to_session", "from_name", "to_name")):
            return None
        if any(isinstance(record.get(key), bool) or not isinstance(record.get(key), int) for key in ("number", "owner")):
            return None
        return record

    @staticmethod
    def _numbers(folder: Path) -> list[int]:
        try:
            return sorted(int(path.stem) for path in folder.glob("*.json") if path.stem.isascii() and path.stem.isdigit())
        except OSError:
            return []

    def new_number(self) -> int:
        last = 0
        try:
            last = int((self.folder / "counter").read_text(encoding="ascii").strip() or 0)
        except (OSError, ValueError):
            pass
        number = max([last, *self._numbers(self.folder), *self._numbers(self.closed)]) + 1
        self._write(self.folder / "counter", str(number))
        return number

    def save(self, record: Mapping[str, Any]) -> None:
        self._write(self.folder / f"{int(record['number'])}.json", json.dumps(dict(record), ensure_ascii=False))

    def close(self, record: Mapping[str, Any]) -> None:
        number = int(record["number"])
        self._write(self.closed / f"{number}.json", json.dumps(dict(record), ensure_ascii=False))
        try:
            os.unlink(self.folder / f"{number}.json")
        except OSError:
            pass

    def get(self, number: int) -> dict[str, Any] | None:
        return self._read(self.closed / f"{int(number)}.json") or self._read(self.folder / f"{int(number)}.json")

    def open(self) -> list[dict[str, Any]]:
        records = []
        for number in self._numbers(self.folder):
            if os.path.lexists(self.closed / f"{number}.json"):
                continue
            record = self._read(self.folder / f"{number}.json")
            if record is not None:
                records.append(record)
        return records


class Tells:

    def __init__(self, *, folder: Path, state: Any, transport: Any, owner_id: int | None,
                 stream_ids: Iterable[int], clock: Callable[[], float] = time.time, console: bool = False,
                 is_worker: Callable[[Mapping[str, Any]], bool] = lambda _: False) -> None:
        self.proposals = Proposals(folder)
        self.state = state
        self.transport = transport
        self.owner_id = owner_id
        self.stream_ids = frozenset(int(stream) for stream in stream_ids)
        self.clock = clock
        self.console = console
        self.is_worker = is_worker
        self.route: Callable[..., tuple[Any, ...]] | None = None
        self.perform: Callable[[Any], None] | None = None
        self._lock = threading.RLock()
        self._sending: set[int] = set()
        self._swept: float | None = None


    def may_tell(self, session: Mapping[str, Any]) -> bool:
        return self.owner_id is not None and int(session.get("owner_user_id") or 0) == self.owner_id

    def _bound(self, session: Mapping[str, Any]) -> bool:
        topic = str(session.get("current_topic") or "")
        if session.get("status") != "active" or not topic.strip() or int(session.get("stream_id") or 0) not in self.stream_ids:
            return False
        found = self.state.resolve_session(stream_id=int(session["stream_id"]), topic=topic)
        return found is not None and found["id"] == session["id"]

    def _open_sessions(self) -> list[dict[str, Any]]:
        with self.state.connect() as connection:
            rows = [dict(row) for row in connection.execute(
                "SELECT * FROM sessions WHERE status = 'active' ORDER BY created_at, id")]
        return [row for row in rows if self._bound(row)]

    def others(self, session: Mapping[str, Any]) -> list[dict[str, Any]]:
        return [row for row in self._open_sessions()
                if int(row["owner_user_id"]) == self.owner_id and row["id"] != session["id"]]

    @property
    def across(self) -> bool:
        return self.console and getattr(self.transport, "tells_across", False) is True

    def _elsewhere(self, session: Mapping[str, Any], name: str | None = None) -> list[Elsewhere]:
        found = [Elsewhere(name_key(one.name), name_key(one.machine), one.backend)
                 for one in self.transport.tell_targets(topic=str(session["current_topic"]), name=name)]
        return [one for one in found if one.name and one.machine and name in (None, one.name)]

    @staticmethod
    def _unread(exc: Exception) -> str:
        log.warning("agent-tell: the sessions on other machines could not be read: %s", type(exc).__name__)
        return str(exc)[:200] if isinstance(exc, ServerApiError) else type(exc).__name__


    def request(self, session: Mapping[str, Any], data: Any, *, live: bool) -> tuple[bool, str]:
        with self._lock:
            if not live:
                return False, tr("`agent-tell` 只在这个会话的任务进行中能用。")
            if not self.may_tell(session):
                return False, tr("这个会话不是这台 Bot 的机主的，用不了 `agent-tell`：转交一条消息花的是机主的额度。")
            if not isinstance(data, Mapping):
                return False, tr("没有读到请求的内容，什么都没提出。")
            if data.get("list") is True:
                names = [f"{name_of(row)}\t{backend_label(str(row.get('backend') or ''))}" for row in self.others(session)]
                if self.across and not self.is_worker(session):
                    try:
                        names += [f"{one.name}\t{backend_label(one.backend)}\t{tr('机器「{machine}」', machine=one.machine)}"
                                  for one in self._elsewhere(session)]
                    except Exception as exc:
                        names.append(tr("（别的机器上的会话现在读不到：{error}）", error=self._unread(exc)))
                return True, "\n".join(names) if names else tr("用户现在没有别的可以接收的会话。")
            return self._propose(session, data.get("to"), data.get("text"))

    def _propose(self, session: Mapping[str, Any], to: Any, text: Any) -> tuple[bool, str]:
        if not isinstance(to, str) or not isinstance(text, str):
            return False, tr("没有读到请求的内容，什么都没提出。")
        wanted, text = name_key(to), clean_text(text)
        if not text:
            return False, tr("没有要发的文字，什么都没提出。")
        hidden = unseen(text)
        if hidden is not None:
            return False, tr("文字第 {line} 行有一个显示不出来的字符（{kind}，U+{code}），没有提出：卡片上看不见的字，用户没法同意；去掉后再试。",
                             line=hidden[2], kind=unseen_kind(hidden[0]), code=f"{hidden[1]:04X}")
        if len(text) > LIMIT_CHARS:
            return False, tr("文字有 {count} 个字，超过 {limit} 个字的上限，没有提出；缩短后再试。", count=len(text), limit=LIMIT_CHARS)
        sessions = self._open_sessions()
        mine = [row for row in sessions if int(row["owner_user_id"]) == self.owner_id and name_of(row) == wanted]
        if len(mine) > 1:
            return False, tr("叫「{name}」的会话有 {count} 个，分不清发给哪一个，没有提出；请用户先把其中一个改名。",
                             name=wanted, count=len(mine))
        if mine and mine[0]["id"] == session["id"]:
            return False, tr("「{name}」就是这个会话自己，没有提出。", name=wanted)
        there: list[Elsewhere] = []
        offered: list[Elsewhere] = []
        if self.across and self.is_worker(session):
            if not mine:
                return False, tr("这台机器上没有叫「{name}」的会话，没有提出。worker 只能给同一台机器上的会话带话；要带给别的机器上的会话，"
                                 "写进报告，让派出你的那个会话去提。", name=wanted)
        elif self.across:
            try:
                there = self._elsewhere(session, wanted) if wanted else []
                offered = [] if there or mine else self._elsewhere(session)
            except Exception as exc:
                why = self._unread(exc)
                if not mine:
                    return False, tr("这台机器上没有叫「{name}」的会话，别的机器上有没有现在查不到（{error}），没有提出；稍后再试。",
                                     name=wanted, error=why)
            if mine and there:
                return False, tr("叫「{name}」的会话不止一个：这台机器上有（可能在归档里），机器「{machine}」上也有，分不清发给哪一个，没有提出；"
                                 "请用户先把其中一个改名。", name=wanted, machine=there[0].machine)
            if len(there) > 1:
                return False, tr("叫「{name}」的会话有 {count} 个，分不清发给哪一个，没有提出；请用户先把其中一个改名。",
                                 name=wanted, count=len(there))
        if not mine and not there:
            if wanted and any(name_of(row) == wanted for row in sessions):
                return False, tr("「{name}」不是这个用户的会话，不能发，没有提出。", name=wanted)
            names = tr("、").join([*(tr("「{name}」", name=name_of(row)) for row in self.others(session)),
                                  *(tr("「{name}」（机器「{machine}」）", name=one.name, machine=one.machine) for one in offered)])
            return False, (tr("没有叫「{name}」的会话，没有提出。", name=wanted)
                           + (tr("能发给：{names}。", names=names) if names else tr("用户现在没有别的可以接收的会话。")))
        if there and names_upload(text, getattr(self.transport, "server_url", None)):
            return False, tr("文字里有上传文件的链接。给别的机器上的会话带话不能带文件，没有提出：请去掉链接，写明文件在哪台机器的什么位置，"
                             "或者请用户用消息菜单里的「转发到…」自己转过去。")
        self.sweep()
        waiting = [record for record in self.proposals.open() if record["from_session"] == session["id"]]
        if len(waiting) >= MAX_WAITING:
            return False, tr("这个会话已经有 {count} 条在等用户同意（最多 {limit} 条），这条没有提出；等用户处理了再提。",
                             count=len(waiting), limit=MAX_WAITING)
        record: dict[str, Any] = {
            "number": 0, "state": WAITING, "owner": int(self.owner_id or 0), "text": text, "created": self.clock(),
            "from_session": str(session["id"]), "from_name": name_of(session),
            "language": i18n.current(),
        }
        if mine:
            target = mine[0]
            record.update(to_session=str(target["id"]), to_name=name_of(target),
                          to_stream=int(target["stream_id"]), to_topic=str(target["current_topic"]))
        else:
            record.update(to_session="", to_name=there[0].name, to_machine=there[0].machine)
        limit = int(getattr(self.transport, "max_message_length", 0) or 10000)
        longest = len(fenced(text)) + len(record["from_name"]) + len(record["to_name"]) + len(machine_of(record)) + CARD_ROOM
        if longest > limit:
            return False, tr("这段文字做成卡片后放不进一条消息（{size} 个字，一条消息最多 {limit}），没有提出；缩短后再试。",
                             size=longest, limit=limit)
        record["number"] = self.proposals.new_number()
        stream_id, topic = int(session["stream_id"]), str(session["current_topic"])
        try:
            message_id = int(self.transport.send(stream_id=stream_id, topic=topic, content=self.card_text(record)))
        except Exception as exc:
            log.warning("agent-tell: the card of proposal %s could not be posted: %s", record["number"], exc)
            return False, tr("Bot 现在发不出卡片（{error}），没有提出；稍后再试。", error=f"{type(exc).__name__}: {exc}"[:200])
        record["card"] = {"stream_id": stream_id, "topic": topic, "message_id": message_id}
        try:
            self.proposals.save(record)
        except Exception as exc:
            log.exception("agent-tell: proposal %s could not be written", record["number"])
            self._edit(record, self.card_text({**record, "state": FAILED, "note": tr("Bot 没能记下这一条")}))
            return False, tr("Bot 没能记下这一条（{error}），没有提出。", error=f"{type(exc).__name__}: {exc}"[:200])
        if machine_of(record):
            return True, tr("已提出，编号 {number}：用户同意后才会发给「{name}」（机器「{machine}」）。不用等，接着做你的事；"
                            "用户不同意、或 {hours} 小时没有处理，就不发。", number=record["number"], name=record["to_name"],
                            machine=machine_of(record), hours=EXPIRY_SECONDS // 3600)
        return True, tr("已提出，编号 {number}：用户同意后才会发给「{name}」。不用等，接着做你的事；用户不同意、或 {hours} 小时没有处理，就不发。",
                        number=record["number"], name=record["to_name"], hours=EXPIRY_SECONDS // 3600)


    def why(self, record: Mapping[str, Any]) -> str:
        state = record.get("state")
        if state == DECLINED:
            return tr("你选了不发")
        if state == EXPIRED:
            return tr("{hours} 小时没有回复", hours=EXPIRY_SECONDS // 3600)
        if state == UNSURE:
            return tr("发送途中 Bot 重启了，是否送到不确定，没有再发")
        return str(record.get("note") or "") or tr("没有发出去")

    def card_text(self, record: Mapping[str, Any]) -> str:
        number, name, state = record["number"], name_key(record["to_name"]), record.get("state")
        if machine_of(record):
            return self._card_elsewhere(record, number, name, machine_of(record))
        if state in (WAITING, SENDING):
            return "\n\n".join((
                tr("**📨 第 {number} 条 · 转给「{name}」**（等你同意）", number=number, name=name),
                fenced(str(record["text"])),
                tr("`/tell ok {number}` 发送，`/tell no {number}` 不发；{hours} 小时内没有回复就不发。",
                   number=number, hours=EXPIRY_SECONDS // 3600),
            ))
        if state == SENT:
            head = tr("**📨 第 {number} 条 · 转给「{name}」**（已发送 · {time}）", number=number, name=name, time=clock(record.get("closed")))
        else:
            head = tr("**📨 第 {number} 条 · 转给「{name}」**（没有发：{why}）", number=number, name=name, why=self.why(record))
        return head + "\n\n" + fenced(str(record["text"]))

    def _card_elsewhere(self, record: Mapping[str, Any], number: int, name: str, machine: str) -> str:
        state, text = record.get("state"), fenced(str(record["text"]))
        if state == WAITING:
            return "\n\n".join((
                tr("**📨 第 {number} 条 · 转给「{name}」（机器「{machine}」）**（等你同意）", number=number, name=name, machine=machine),
                text,
                tr("要发，请点这张卡片上的「发送」（打 `/tell ok {number}` 发不了）；`/tell no {number}` 不发；{hours} 小时内没有回复就不发。",
                   number=number, hours=EXPIRY_SECONDS // 3600),
            ))
        if state == SENT:
            head = tr("**📨 第 {number} 条 · 转给「{name}」（机器「{machine}」）**（已发送 · {time}）", number=number, name=name,
                      machine=machine, time=clock(record.get("closed")))
        else:
            head = tr("**📨 第 {number} 条 · 转给「{name}」（机器「{machine}」）**（没有发：{why}）", number=number, name=name,
                      machine=machine, why=self.why(record))
        return head + "\n\n" + text

    def told_card(self, record: Mapping[str, Any]) -> str:
        return tr("**📨 来自「{name}」**（经你同意转交 · 第 {number} 条）", name=name_key(record["from_name"]), number=record["number"]) \
            + "\n\n" + fenced(str(record["text"]))

    def _language(self, record: Mapping[str, Any]) -> str | None:
        session = self.state.get_session(str(record.get("from_session") or ""))
        return self.state.session_language(session) if session is not None else record.get("language")

    def _edit(self, record: Mapping[str, Any], content: str) -> int | None:
        card = record.get("card") if isinstance(record.get("card"), Mapping) else None
        if card is None:
            return None
        try:
            self.transport.edit(message_id=int(card["message_id"]), content=content)
            return None
        except Exception as exc:
            log.info("agent-tell: the card of proposal %s could not be edited (%s); posting it again", record.get("number"), exc)
        try:
            return int(self.transport.send(stream_id=int(card["stream_id"]), topic=str(card["topic"]), content=content))
        except Exception:
            log.exception("agent-tell: nor could the card of proposal %s be posted again", record.get("number"))
            return None

    @staticmethod
    def own_cards(record: Mapping[str, Any]) -> set[int]:
        card = record.get("card") if isinstance(record.get("card"), Mapping) else {}
        ids = [card.get("message_id"), *(record.get("cards") if isinstance(record.get("cards"), list) else [])]
        return {int(value) for value in ids if isinstance(value, int) and not isinstance(value, bool)}

    def _close(self, record: Mapping[str, Any], state: str, **more: Any) -> dict[str, Any]:
        closed = {**record, **more, "state": state, "closed": self.clock()}
        self.proposals.close(closed)
        with i18n.use(self._language(closed)):
            again = self._edit(closed, self.card_text(closed))
        if again is not None:
            closed["cards"] = [*(closed.get("cards") if isinstance(closed.get("cards"), list) else []), again]
            self.proposals.close(closed)
        return closed


    def decide(self, action: TellRequested) -> None:
        with self._lock:
            said = self._decide(action)
        if said:
            self.transport.send_text(stream_id=action.stream_id, topic=action.topic, content=said)

    def _decide(self, action: TellRequested) -> str:
        if self.owner_id is None or action.sender_id != self.owner_id:
            return tr("只有机主可以查看和决定转交的消息。")
        self.sweep()
        if action.verb is None or action.number is None:
            return self._waiting_text()
        number = int(action.number)
        record = self.proposals.get(number)
        if record is None or int(record["owner"]) != action.sender_id:
            return tr("没有第 {number} 条转交消息；`/tell` 查看在等你同意的。", number=number)
        if action.card is not None and action.card not in self.own_cards(record):
            return tr("这次点的不是第 {number} 条自己的卡片，什么都没决定。真的那张是 Bot 发的、带这个编号的卡片，在上面或下面；"
                      "要发的是那张卡片上引用的文字。", number=number)
        if action.verb == "sent":
            return self._sent_elsewhere(record, action)
        if record["state"] == SENDING:
            return tr("第 {number} 条正在发送。", number=number)
        if record["state"] != WAITING:
            if record.get("decided_by") == action.message_id:
                return ""
            what = (tr("已发送 · {time}", time=clock(record.get("closed"))) if record["state"] == SENT
                    else tr("没有发：{why}", why=self.why(record)))
            return tr("第 {number} 条已经处理过了（{what}），这次什么都没发。", number=number, what=what)
        if action.verb != "ok":
            self._close(record, DECLINED, decided_by=action.message_id)
            return ""
        if machine_of(record):
            return tr("第 {number} 条是转给另一台机器的，打 `/tell ok` 发不了，还在等你：请到会话「{sender}」里，点它那张卡片上的「发送」。"
                      "不想发就用 `/tell no {number}`。", number=number, sender=name_key(record["from_name"]))
        return self._deliver(record, action)

    def _sent_elsewhere(self, record: Mapping[str, Any], action: TellRequested) -> str:
        if not machine_of(record) or action.card is None:
            return tr(TELL_USAGE)
        if record["state"] != SENT:
            self._close(record, SENT, decided_by=action.message_id)
        return ""

    def _waiting_text(self) -> str:
        waiting = [record for record in self.proposals.open() if record["state"] == WAITING and int(record["owner"]) == self.owner_id]
        if not waiting:
            return tr("没有在等你同意的转交消息。")
        lines = [tr("在等你同意的转交消息（`/tell ok <编号>` 发送，`/tell no <编号>` 不发；全文在各自的卡片上）：")]
        for record in waiting:
            flat = " ".join(str(record["text"]).split())
            if machine_of(record):
                lines.append(tr("- 第 {number} 条 · 「{sender}」→「{name}」（机器「{machine}」，要在卡片上点「发送」） · {time} · {excerpt}",
                                number=record["number"], sender=record["from_name"], name=record["to_name"],
                                machine=machine_of(record), time=clock(record.get("created")),
                                excerpt=flat[:60] + ("…" if len(flat) > 60 else "")))
                continue
            lines.append(tr("- 第 {number} 条 · 「{sender}」→「{name}」 · {time} · {excerpt}", number=record["number"],
                            sender=record["from_name"], name=record["to_name"], time=clock(record.get("created")),
                            excerpt=flat[:60] + ("…" if len(flat) > 60 else "")))
        return "\n".join(lines)

    def _changed(self, record: Mapping[str, Any], target: Mapping[str, Any] | None) -> str | None:
        name = name_key(record["to_name"])
        if target is None or not self._bound(target):
            return tr("「{name}」已经关闭或解除了绑定", name=name)
        if int(target["owner_user_id"]) != int(record["owner"]):
            return tr("「{name}」已经不是你的会话", name=name)
        if (int(target["stream_id"]), str(target["current_topic"]).casefold()) != (int(record.get("to_stream") or 0), str(record.get("to_topic") or "").casefold()):
            return tr("「{name}」已经换了话题", name=name)
        if name_of(target) != name:
            return tr("「{name}」已经改名为「{now}」", name=name, now=name_of(target))
        if len(self.state.queued_turns(str(target["id"]))) >= MAX_QUEUED:
            return tr("「{name}」排队的任务已满，收不下", name=name)
        return None

    def _deliver(self, record: dict[str, Any], action: TellRequested) -> str:
        number = int(record["number"])
        target = self.state.get_session(str(record["to_session"]))
        why = self._changed(record, target)
        if why is None and (self.route is None or self.perform is None):
            why = tr("这台 Bot 现在送不了转交的消息")
        if why is not None:
            self._close(record, GONE, decided_by=action.message_id, note=why)
            return tr("第 {number} 条没有发：{why}。", number=number, why=why)
        assert target is not None and self.route is not None and self.perform is not None
        record = {**record, "state": SENDING, "decided_by": action.message_id}
        self._sending.add(number)
        message_id: int | None = None
        try:
            self.proposals.save(record)
            with i18n.use(self.state.session_language(target)):
                card = self.told_card(record)
                prompt = prompt_text(record, i18n.current())
            message_id = int(self.transport.send(stream_id=int(target["stream_id"]), topic=str(target["current_topic"]), content=card))
            actions = self.route(target, message_id=message_id, text=prompt)
            if self.state.session_for_message(message_id) is None:
                for refusal in actions:
                    self._perform(refusal)
                raise NotTaken(tr("「{name}」没有收下这条消息", name=record["to_name"]))
        except Exception as exc:
            log.exception("agent-tell: proposal %s was not delivered", number)
            note = str(exc) if isinstance(exc, NotTaken) else f"{type(exc).__name__}: {exc}"[:300]
            if message_id is not None:
                self._retract(target, message_id, card, note)
            self._close(record, FAILED, note=note)
            return tr("第 {number} 条没有发出去：{error}", number=number, error=note)
        finally:
            self._sending.discard(number)
        self._close(record, SENT, delivered=message_id)
        for step in actions:
            self._perform(step)
        return ""

    def _perform(self, action: Any) -> None:
        try:
            assert self.perform is not None
            self.perform(action)
        except Exception:
            log.exception("agent-tell: %s for a delivered message failed", type(action).__name__)

    def _retract(self, target: Mapping[str, Any], message_id: int, card: str, note: str) -> None:
        try:
            with i18n.use(self.state.session_language(target)):
                self.transport.edit(message_id=message_id, content=card + "\n\n" + tr("*⚠️ 没有送到这个会话：{error}*", error=note))
        except Exception:
            log.exception("agent-tell: the card of an undelivered message could not be corrected")


    def sweep(self) -> int:
        closed = 0
        with self._lock:
            now = self.clock()
            for record in self.proposals.open():
                if record["state"] == SENDING and int(record["number"]) not in self._sending:
                    self._close(record, UNSURE)
                elif record["state"] == WAITING and now - float(record.get("created") or 0) >= EXPIRY_SECONDS:
                    self._close(record, EXPIRED)
                else:
                    continue
                closed += 1
        return closed

    def sweep_due(self) -> int:
        now = time.monotonic()
        if self._swept is not None and now - self._swept < SWEEP_SECONDS:
            return 0
        self._swept = now
        return self.sweep()
