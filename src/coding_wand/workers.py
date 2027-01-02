
from __future__ import annotations

import json
import logging
import os
import re
import stat
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable, Mapping

from . import work_spool
from .accounts import WorkerAccountMissing, resolve_worker, worker_account
from . import i18n
from .i18n import N_, tr
from .policy import owner_of
from .state import worker_places

log = logging.getLogger(__name__)

REGISTER = "register.json"
MAX_OPEN = 20
RUNNING, DONE, FAILED, STOPPED, FULL = "running", "done", "failed", "stopped", "full"
ENDED = (DONE, FAILED, STOPPED, FULL)
WORKER, ORDINARY = "worker", "ordinary"


class RegisterUnreadable(RuntimeError):

    def __init__(self, path: Path, why: str = "") -> None:
        super().__init__(tr("Bot 读不到 worker 登记表（`{path}`），分不清这个会话是不是 worker，本轮没有运行（不会改用主会话的账号）。"
                            "请机主检查这个文件（它应当是 Bot 写的 JSON），修好后重发即可。", path=path))
        self.path = path
        self.why = why


class Register:

    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)
        self.path = self.folder / REGISTER
        self._lock = threading.RLock()
        self._unreadable = False

    def _load(self) -> list[dict[str, Any]]:
        with self._lock:
            try:
                rows = self._read()
            except RegisterUnreadable as exc:
                if not self._unreadable:
                    log.warning("workers: the register %s cannot be read (%s)", self.path, exc.why)
                self._unreadable = True
                raise
            if self._unreadable:
                log.warning("workers: the register %s reads again", self.path)
            self._unreadable = False
            return rows

    def _read(self) -> list[dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as exc:
            raise RegisterUnreadable(self.path, type(exc).__name__) from exc
        rows = data.get("workers") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise RegisterUnreadable(self.path, "not the shape the Bot writes")
        return [dict(row) for row in rows if isinstance(row, dict)]

    def _save(self, rows: list[dict[str, Any]]) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        partial = self.path.with_name(REGISTER + ".tmp")
        partial.write_text(json.dumps({"version": 1, "workers": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(partial, self.path)

    def all(self) -> list[dict[str, Any]]:
        with self._lock:
            return self._load()

    def of_session(self, session_id: str) -> dict[str, Any] | None:
        for row in self.all():
            if str(row.get("session")) == str(session_id):
                return row
        return None

    def of_asker(self, asker_id: str) -> list[dict[str, Any]]:
        rows = [row for row in self.all() if str(row.get("asker")) == str(asker_id)]
        return sorted(rows, key=lambda row: int(row.get("number") or 0))

    def add(self, *, asker: str, session: str, **fields: Any) -> dict[str, Any]:
        with self._lock:
            rows = self._load()
            number = 1 + max((int(row.get("number") or 0) for row in rows if str(row.get("asker")) == str(asker)), default=0)
            record = {"asker": str(asker), "number": number, "session": str(session), "state": RUNNING, **fields}
            rows.append(record)
            self._save(rows)
            return record

    def update(self, session_id: str, **fields: Any) -> dict[str, Any] | None:
        with self._lock:
            rows = self._load()
            for row in rows:
                if str(row.get("session")) == str(session_id):
                    row.update(fields)
                    self._save(rows)
                    return dict(row)
        return None


_UNSAFE = ("Cc", "Cf", "Cs", "Zl", "Zp")


def _plain(text: str) -> bool:
    return bool(text) and not any(unicodedata.category(char) in _UNSAFE for char in text)


NAME_MARKS = "".join(map(chr, (0x300C, 0x300D, 0x201C, 0x201D, 0xFF08, 0xFF09))) + "()"


def _unmarked(name: str) -> str:
    return "".join(char for char in " ".join(name.split())
                   if unicodedata.category(char) not in _UNSAFE and char not in NAME_MARKS)


MAX_PATH_CHARS = 1000
TOPIC_PREFIX = "\U0001f9f0 "


def is_worker_topic(topic: str) -> bool:
    from .ingress import RESOLVED_PREFIX

    return topic.removeprefix(RESOLVED_PREFIX).startswith(TOPIC_PREFIX)


MAX_NAME_CHARS = 60 - len(TOPIC_PREFIX)
MODEL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\[\]-]{0,79}$")
EFFORT_PATTERN = re.compile(r"^[a-z]{1,16}$")
LAST_TEXT_CHARS = 4000
REASON_CHARS = 500
SETTLE_SECONDS = 15.0


def account_full(result: Any) -> bool:
    status = getattr(result, "status", None)
    if status not in ("failed", "interrupted") or getattr(result, "stop_requested", False):
        return False
    said = getattr(result, "rate_limit_state", None)
    rejected = isinstance(said, dict) and said.get("status") == "rejected"
    return rejected or (status == "failed" and getattr(result, "api_error_status", None) == 429)


def name_of(session: Mapping[str, Any]) -> str:
    return str(session.get("display_name") or session.get("current_topic") or "")


FIRST_FRAME_MARK = ("这是一个 worker 会话：会话「", "This is a worker session: the agent of the session “")


def first_frame(*, asker: str, number: int, brief: str, report: str) -> str:
    return tr(
        "这是一个 worker 会话：会话「{asker}」的 agent 通过 Bot 把一件活交给了你（你是它的 worker {number}）。"
        "那个会话里的对话你一概看不到，要做什么全写在任务说明文件里。\n"
        "任务说明（先完整读一遍，再照做）：{brief}\n"
        "做完后把报告写进这个文件：{report}\n"
        "对方只读这份报告文件，不读你在这里的回复；收到「收尾」的指示时，也先把做到哪了写进报告再停。\n"
        "你不能再派 worker：`agent-work` 在 worker 会话里一律被 Bot 拒绝。",
        asker=asker, number=number, brief=brief, report=report,
    )


def next_frame(*, asker: str, number: int, file: str, report: str) -> str:
    return tr(
        "会话「{asker}」的 agent 给你（它的 worker {number}）又留了一份指示，写在这个文件里，读它并照做：{file}\n"
        "报告仍然写进：{report}",
        asker=asker, number=number, file=file, report=report,
    )


OFFER = {
    "zh": ("该花另一个账号的活，运行 `agent-work start <任务说明文件>` 交给 worker（`agent-work --help` 看用法）："
           "它跑在机主指定给 worker 的账号上，看不到这段对话，只靠文件交接、写报告；在后台用 `agent-work wait <编号>` 等它。"
           "要这段对话上下文的活仍用 CLI 自己的子 agent。"),
    "en": (" Work that should spend the other account: `agent-work start <brief-file>` hands it to a worker (`agent-work --help` "
           "for the rest) on the account the owner designated for workers; it sees nothing of this conversation, hands over "
           "by files only and writes a report; wait with `agent-work wait <N>` in the background. Work needing this "
           "conversation's context stays with the CLI's own sub-agents."),
}


def with_offer(prompt: str, language: str) -> str:
    which = "en" if language == "en" else "zh"
    closing = ")" if which == "en" else chr(0xFF09)
    return prompt[:-1] + OFFER[which] + closing if prompt.endswith(closing) else prompt


def card_text(*, number: Any, topic: str, state: str, asker: str, account: str, brief: str, report: str,
              link: str | None = None) -> str:
    head = tr("**🧰 worker {number} · 来自「{topic}」 · {state}**", number=number, topic=topic,
              state=tr(STATE_NAMES.get(state, state)))
    body = tr("这个话题是会话「{asker}」派出的 worker：跑在机主给 worker 指定的账号上（最近一轮：`{account}`），只通过文件交接。"
              "任务说明 `{brief}`，报告 `{report}`。你可以像对别的会话一样在这里看进度、`/stop`、直接跟它说话。",
              asker=asker, account=account, brief=brief, report=report)
    if link:
        body += tr("派出它的话题在另一个频道：[打开「{topic}」]({link})。", topic=topic, link=link)
    return head + "\n" + body


def asking_link(*, asker_stream: Any, asker_topic: str, worker_stream: Any) -> str | None:
    from .search import topic_link

    try:
        if int(asker_stream) == int(worker_stream):
            return None
        return topic_link(stream_id=int(asker_stream), stream_name="", topic=asker_topic)
    except (TypeError, ValueError):
        return None


def _clock(epoch: float) -> str:
    return time.strftime("%m-%d %H:%M", time.localtime(epoch))


def _quoted(text: str) -> str:
    return "\n".join("> " + line for line in text.split("\n"))


class Workers:

    def __init__(self, *, register: Register, state: Any, transport: Any, settings: Any,
                 send_root: Callable[[], Path | None]) -> None:
        self.register = register
        self.state = state
        self.transport = transport
        self.settings = settings
        self.send_root = send_root
        self.owner_id = owner_of(settings.allowed_user_ids, getattr(settings, "owner_user_id", None))
        self.route: Callable[..., tuple[Any, ...]] | None = None
        self.stop_route: Callable[..., tuple[Any, ...]] | None = None
        self.listening: frozenset[int] | None = None
        self.perform: Callable[[Any], None] | None = None
        self.check_settings: Callable[[str | None, str | None], tuple[dict[str, Any] | None, str]] | None = None


    def refusal(self, session: Mapping[str, Any]) -> str | None:
        if self.owner_id is None or int(session.get("owner_user_id") or 0) != self.owner_id:
            return tr("`agent-work` 只在机主自己的会话里可用，这个会话不是。")
        try:
            if self.register.of_session(str(session["id"])) is not None:
                return tr("这是一个 worker 会话，worker 不能再派 worker（只有一层）。")
        except RegisterUnreadable:
            return unreadable_refusal()
        return None

    def account_rule(self, session: Mapping[str, Any]) -> str:
        try:
            return WORKER if self.register.of_session(str(session["id"])) is not None else ORDINARY
        except RegisterUnreadable:
            if is_worker_topic(str(session.get("current_topic") or "")):
                raise
            return ORDINARY

    def is_worker(self, session: Mapping[str, Any]) -> bool:
        try:
            return self.account_rule(session) == WORKER
        except RegisterUnreadable:
            return True

    def sessions(self) -> frozenset[str]:
        try:
            return frozenset(str(row.get("session")) for row in self.register.all())
        except RegisterUnreadable:
            return frozenset()

    def waiting_line(self, session: Mapping[str, Any]) -> str | None:
        mine = self.sessions()
        if str(session["id"]) not in mine:
            return None
        limit = int(self.settings.max_concurrent_turns)
        share = worker_places(limit)
        running = [str(row["session_id"]) for row in self.state.open_turn_places()
                   if row.get("running") and row.get("running_kind") != "tick"]
        ours = sum(1 for session_id in running if session_id in mine)
        if len(running) < limit and ours < share:
            return None
        return tr("这是 worker 的任务：worker 的任务最多同时跑 {share} 个（Bot 一共同时跑 {cap} 个），别的会话的任务先开始。"
                  "现在有 {busy} 个任务在跑，其中 worker 的 {ours} 个；这条排着，轮到时自动开始。",
                  share=share, cap=limit, busy=len(running), ours=ours)

    def offered(self, session: Mapping[str, Any]) -> bool:
        return self.refusal(session) is None and worker_account(self.settings.state_dir) is not None

    def _account(self) -> tuple[str | None, str]:
        try:
            return resolve_worker(self.settings.state_dir, self.settings.claude_accounts_dir)[0], ""
        except WorkerAccountMissing as exc:
            if exc.label is None:
                return None, tr("机主没有给 worker 指定账号，什么都没做。只有机主能指定：他在话题里发 `/account worker <标签>`。你不能代他指定，请把这句话告诉他。")
            return None, tr("机主给 worker 指定的账号 `{label}` 的令牌文件读不到，什么都没做。只有机主能处理：补好令牌文件，或发 `/account worker <标签>` 换一个。请把这句话告诉他。", label=exc.label)


    def request(self, session: Mapping[str, Any], data: Any, *, live: bool) -> tuple[bool, str]:
        refusal = self.refusal(session)
        if refusal:
            return False, refusal
        if not live:
            return False, tr("这个会话现在没有在跑的任务，`agent-work` 的请求没有受理。")
        if not isinstance(data, dict) or data.get("verb") not in work_spool.FIELDS:
            return False, tr("这条请求读不出来（不是 `agent-work` 写的格式），什么都没做。")
        verb = str(data["verb"])
        unknown = sorted(str(key) for key in data if key not in (*work_spool.FIELDS[verb], "verb", "created"))
        if unknown:
            return False, tr("请求里有 `agent-work` 不认的字段（{fields}），整条没有受理。worker 用哪个账号只由机主用 `/account worker <标签>` 指定，请求里写什么都不算。",
                             fields=tr("、").join(f"`{key[:40]}`" for key in unknown[:5]))
        try:
            if verb == "list":
                return True, self._list(session)
            if verb == "start":
                return self._start(session, data)
            record = self._mine(session, data.get("number"))
            if record is None:
                return False, tr("本会话没有 worker {number}；`agent-work list` 看有哪些。", number=str(data.get("number"))[:12])
            return self._send(session, record, data) if verb == "send" else self._stop(record)
        except RegisterUnreadable:
            return False, unreadable_refusal()

    def _mine(self, session: Mapping[str, Any], number: Any) -> dict[str, Any] | None:
        if not isinstance(number, int) or isinstance(number, bool):
            return None
        return next((row for row in self.register.of_asker(str(session["id"])) if row.get("number") == number), None)

    @staticmethod
    def _file(path: Any, what: str) -> tuple[str | None, str]:
        if not isinstance(path, str) or not os.path.isabs(path) or len(path) > MAX_PATH_CHARS or not _plain(path):
            return None, tr("{what}的路径不能用（要绝对路径，不含换行和控制字符，最长 {limit} 个字）。", what=what, limit=MAX_PATH_CHARS)
        try:
            info = os.lstat(path)
        except OSError:
            return None, tr("{what} `{path}` 不存在或读不到。", what=what, path=path)
        if not stat.S_ISREG(info.st_mode):
            return None, tr("{what} `{path}` 不是一个普通文件（目录、链接都不行）。", what=what, path=path)
        if info.st_size > work_spool.MAX_FILE_BYTES:
            return None, tr("{what} `{path}` 有 {size} KB，超过 {limit} KB 的上限。", what=what, path=path,
                            size=info.st_size // 1024, limit=work_spool.MAX_FILE_BYTES // 1024)
        return path, ""

    def _list(self, session: Mapping[str, Any]) -> str:
        rows = self.register.of_asker(str(session["id"]))
        if not rows:
            return tr("本会话还没有派出过 worker。")
        return "\n".join(
            tr("worker {number}「{name}」：{state}，账号 {account}，{when}", number=row.get("number"), name=row.get("name") or "",
               state=tr(STATE_NAMES.get(str(row.get("state")), str(row.get("state")))), account=row.get("account") or tr("未知"),
               when=time.strftime("%m-%d %H:%M", time.localtime(float(row.get("updated_at") or 0))))
            for row in rows
        )

    def _start(self, session: Mapping[str, Any], data: Mapping[str, Any]) -> tuple[bool, str]:
        from .ingress import WorkspaceError, resolve_workspace

        label, why = self._account()
        if label is None:
            return False, why
        brief, why = self._file(data.get("brief"), tr("任务说明文件"))
        if brief is None:
            return False, why
        try:
            cwd = resolve_workspace(self.settings.workspace_roots, str(data.get("cwd") or session["cwd"]))
        except WorkspaceError as exc:
            return False, tr("目录 `{cwd}` 不能用：{exc}。", cwd=str(data.get("cwd") or session["cwd"])[:200], exc=exc)
        model, effort = data.get("model"), data.get("effort")
        if model is not None and not (isinstance(model, str) and MODEL_PATTERN.match(model)):
            return False, tr("模型名格式不对。")
        if effort is not None and not (isinstance(effort, str) and EFFORT_PATTERN.match(effort)):
            return False, tr("Effort 档位格式不对。")
        changes: dict[str, Any] | None = {}
        if model is not None or effort is not None:
            if self.check_settings is None:
                return False, tr("这台 Bot 现在校验不了模型和档位，没有派出；去掉 --model / --effort 就用默认的。")
            changes, why = self.check_settings(model, effort)
            if changes is None:
                return False, why
        mine = self.register.of_asker(str(session["id"]))
        if sum(1 for row in mine if row.get("state") == RUNNING) >= MAX_OPEN:
            return False, tr("本会话已有 {limit} 个 worker 还没结束，没有再派；等一个结束（`agent-work wait --any`）或停掉一个。", limit=MAX_OPEN)
        number = 1 + max((int(row.get("number") or 0) for row in mine), default=0)
        asker = _unmarked(name_of(session))
        suffix = f" · w{number}"
        name = data.get("name")
        if name is None:
            name = asker[:MAX_NAME_CHARS - len(suffix)] + suffix
        elif not isinstance(name, str) or not name.strip() or len(name.strip()) > MAX_NAME_CHARS or not _plain(name):
            return False, tr("名称不能用（不能为空，最长 {limit} 个字，不含换行）。", limit=MAX_NAME_CHARS)
        name = " ".join(name.split())
        if any(char in NAME_MARKS for char in name):
            return False, tr("名称里不能有这几个符号：{marks}（它会写进 Bot 自己说的话里，这些符号会把那句话截断），也不能换行。",
                             marks=" ".join(NAME_MARKS))
        if name.startswith(TOPIC_PREFIX.strip()):
            return False, tr("名称不能以「{mark}」开头：Bot 会自己把它加在 worker 的话题名前面。", mark=TOPIC_PREFIX.strip())
        topic = TOPIC_PREFIX + name
        stream_id = int(getattr(self.settings, "worker_stream_id", None) or session["stream_id"])
        if stream_id != int(session["stream_id"]) and self.listening is not None and stream_id not in self.listening:
            return False, tr("没有派出：worker 的话题要开在机主设的 worker 频道（id {stream}，`WAND_WORKER_STREAM_ID`）里，"
                             "但 Bot 没有在听这个频道（在那里的话题里说话、`/stop` 它都收不到）。什么都没做。只有机主能处理："
                             "确认这个频道是私有频道、Bot 订阅了它，然后重启 Bot（Bot 只在启动时读一次自己订阅的频道）；请把这句话告诉他。",
                             stream=stream_id)
        if (self.state.resolve_session(stream_id=stream_id, topic=topic) is not None
                or any(str(row.get("topic") or "").casefold() == topic.casefold() for row in self.register.all())):
            return False, tr("话题「{topic}」已经有会话或有过一个 worker，换个名字（`--name`）。", topic=topic)
        report = data.get("report")
        if report is None:
            stem = os.path.splitext(os.path.basename(brief))[0]
            report = os.path.join(os.path.dirname(brief), f"{stem}.w{number}.report.md")
        if (not isinstance(report, str) or not os.path.isabs(report) or len(report) > MAX_PATH_CHARS or not _plain(report)
                or report == brief or os.path.isdir(report) or not os.path.isdir(os.path.dirname(report))):
            return False, tr("报告文件的路径不能用（要绝对路径，所在目录已存在，不是目录，也不是任务说明文件本身）。")
        if self.route is None or self.perform is None:
            return False, tr("这台 Bot 现在派不出 worker。")
        frame = first_frame(asker=asker, number=number, brief=brief, report=report)
        asking_topic = " ".join(str(session["current_topic"]).split())
        intro = card_text(number=number, topic=asking_topic, state=RUNNING, asker=asker, account=label, brief=brief, report=report,
                          link=asking_link(asker_stream=session["stream_id"], asker_topic=asking_topic, worker_stream=stream_id))
        try:
            ids = self.transport.send_text(stream_id=stream_id, topic=topic, content=intro)
        except Exception as exc:
            log.exception("agent-work: worker %s of session %s was not started: no card in channel %s", number, session["id"], stream_id)
            error = f"{type(exc).__name__}: {exc}"[:300]
            if stream_id != int(session["stream_id"]):
                return False, tr("没有派出：worker 的话题要开在机主设的 worker 频道（id {stream}，`WAND_WORKER_STREAM_ID`）里，"
                                 "但 Bot 在那里发不了消息（{error}）。什么都没做。只有机主能处理：确认这个频道还在、Bot 订阅了它；请把这句话告诉他。",
                                 stream=stream_id, error=error)
            return False, tr("没有派出：{error}", error=error)
        created: dict[str, Any] | None = None
        try:
            created = self.state.create_session(
                owner_user_id=int(session["owner_user_id"]), stream_id=stream_id, topic=topic,
                created_by_message_id=int(ids[0]), backend="claude", cwd=str(cwd), display_name=name,
            )
            if changes:
                self.state.update_session(str(created["id"]), **changes)
            language = self.state.session_language(session)
            if language:
                self.state.set_language(language, session_id=str(created["id"]))
            now = time.time()
            record = self.register.add(asker=str(session["id"]), session=str(created["id"]), name=name, brief=brief,
                                       report=report, account=label, started_at=now, updated_at=now,
                                       card=int(ids[0]), asker_name=asker, asker_topic=asking_topic, topic=topic)
            self.publish(record)
            self._hand(created, tr("📄 Bot 交给这个 worker 的第一条消息："), frame)
        except Exception as exc:
            log.exception("agent-work: worker %s of session %s was not started", number, session["id"])
            note = str(exc) if isinstance(exc, NotTaken) else f"{type(exc).__name__}: {exc}"[:300]
            if created is not None:
                try:
                    self._ended(str(created["id"]), FAILED, reason=note)
                except RegisterUnreadable:
                    pass
            if isinstance(exc, RegisterUnreadable):
                return False, unreadable_refusal()
            return False, tr("没有派出：{error}", error=note)
        return True, tr("已派出 worker {number}：话题「{topic}」，账号 `{label}`。报告会写到 `{report}`。\n"
                        "等它：在后台运行 `agent-work wait {number}`（它这一轮结束时命令返回，等的时候不占用量）。",
                        number=number, topic=topic, label=label, report=report)

    def _hand(self, worker_session: Mapping[str, Any], heading: str, frame: str) -> None:
        assert self.route is not None and self.perform is not None
        message_id = int(self.transport.send(stream_id=int(worker_session["stream_id"]), topic=str(worker_session["current_topic"]),
                                             content=heading + "\n\n" + _quoted(frame)))
        actions = self.route(worker_session, message_id=message_id, text=frame)
        if self.state.session_for_message(message_id) is None:
            for refusal in actions:
                self._perform(refusal)
            raise NotTaken(tr("worker 的会话没有收下这条消息"))
        for step in actions:
            self._perform(step)

    def _perform(self, action: Any) -> None:
        try:
            assert self.perform is not None
            self.perform(action)
        except Exception:
            log.exception("agent-work: %s for a worker's message failed", type(action).__name__)

    def _send(self, session: Mapping[str, Any], record: Mapping[str, Any], data: Mapping[str, Any]) -> tuple[bool, str]:
        number = int(record["number"])
        label, why = self._account()
        if label is None:
            return False, why
        file, why = self._file(data.get("file"), tr("指示文件"))
        if file is None:
            return False, why
        worker_session = self.state.get_session(str(record["session"]))
        if worker_session is None or worker_session.get("status") not in (None, "active") or self.route is None or self.perform is None:
            return False, tr("worker {number} 的会话已经不在了（被关闭或解绑），没有送出。", number=number)
        frame = next_frame(asker=str(record.get("asker_name") or ""), number=number, file=file, report=str(record.get("report") or ""))
        try:
            self.publish(self.register.update(str(record["session"]), state=RUNNING, reason=None, updated_at=time.time()) or record)
            self._hand(worker_session, tr("📄 会话「{asker}」的 agent 给这个 worker 的又一份指示：", asker=str(record.get("asker_name") or "")), frame)
        except Exception as exc:
            log.exception("agent-work: nothing was sent to worker %s of session %s", number, session["id"])
            self.reconcile(settle=0.0)
            return False, tr("没有送出：{error}", error=str(exc) if isinstance(exc, NotTaken) else f"{type(exc).__name__}: {exc}"[:300])
        return True, tr("已把 `{file}` 交给 worker {number}（它在忙就排在后面，账号按机主现在指定的 `{label}`）。等它：`agent-work wait {number}`。",
                        file=file, number=number, label=label)

    def _stop(self, record: Mapping[str, Any]) -> tuple[bool, str]:
        number = int(record["number"])
        worker_session = self.state.get_session(str(record["session"]))
        if worker_session is None or self.stop_route is None or self.perform is None:
            return False, tr("worker {number} 的会话已经不在了，没有什么可停的。", number=number)
        actions = self.stop_route(worker_session)
        stopping = any(type(action).__name__ == "StopRequested" for action in actions)
        for step in actions if stopping else ():
            self._perform(step)
        if not stopping:
            return False, tr("worker {number} 现在没有在跑或在排队的回合。", number=number)
        return True, tr("已让 worker {number} 停下（和在它的话题里发 `/stop` 一样）；`agent-work wait {number}` 看它停下后的状态。", number=number)

    def card_line(self, asker_id: str, since: float) -> str | None:
        try:
            rows = self.register.of_asker(str(asker_id))
        except RegisterUnreadable:
            return None
        counts = dict.fromkeys(CARD_STATES, 0)
        for row in rows:
            state = str(row.get("state"))
            try:
                ended_now = float(row.get("updated_at") or 0) >= since
            except (TypeError, ValueError):
                ended_now = False
            if state in counts and (state == RUNNING or ended_now):
                counts[state] += 1
        total = sum(counts.values())
        if not total:
            return None
        states = " · ".join(f"{tr(CARD_STATES[state])} {count}" for state, count in counts.items() if count)
        return tr("worker {total}（{states}）", total=total, states=states)


    def publish(self, record: Mapping[str, Any]) -> None:
        root = self.send_root()
        if root is None:
            return
        status = {key: record.get(key) for key in ("number", "name", "state", "account", "reason", "report", "last_text", "updated_at")}
        if not work_spool.write_status(root, str(record["asker"]), status):
            log.warning("agent-work: the status of worker %s of session %s was not written", record.get("number"), record.get("asker"))

    def _ended(self, session_id: str, state: str, **fields: Any) -> dict[str, Any] | None:
        before = self.register.of_session(session_id) or {}
        record = self.register.update(session_id, state=state, updated_at=time.time(), **fields)
        if record is not None:
            self.publish(record)
            if (before.get("state"), before.get("account")) != (record.get("state"), record.get("account")):
                self._card(record)
        return record

    def _card(self, record: Mapping[str, Any]) -> None:
        if not isinstance(record.get("card"), int):
            return
        asker = self.state.get_session(str(record.get("asker"))) or {}
        worker = self.state.get_session(str(record.get("session")))
        try:
            topic = " ".join(str(asker.get("current_topic") or record.get("asker_topic") or "").split())
            with i18n.use(self.state.session_language(worker)):
                content = card_text(
                    number=record.get("number"), state=str(record.get("state")),
                    topic=topic, asker=str(record.get("asker_name") or ""), account=str(record.get("account") or ""),
                    brief=str(record.get("brief") or ""), report=str(record.get("report") or ""),
                    link=asking_link(asker_stream=asker.get("stream_id"), asker_topic=topic,
                                     worker_stream=(worker or {}).get("stream_id")) if asker and worker else None)
            self.transport.edit(message_id=int(record["card"]), content=content)
        except Exception as exc:
            log.warning("agent-work: the card of worker %s of session %s was not updated: %s", record.get("number"), record.get("asker"), exc)

    def turn_started(self, session_id: str, account: str | None) -> None:
        record = self.register.of_session(session_id)
        if record is not None and (record.get("state") != RUNNING or record.get("account") != account):
            self._ended(session_id, RUNNING, account=account or record.get("account"), reason=None)

    def turn_ended(self, session: Mapping[str, Any], turn: Mapping[str, Any], result: Any) -> None:
        session_id = str(session["id"])
        record = self.register.of_session(session_id)
        if record is None or (turn.get("kind") or "task") in ("tick", "compact"):
            return
        status = getattr(result, "status", None)
        full = account_full(result)
        state = DONE if status == "done" else FULL if full else STOPPED if status == "interrupted" else FAILED
        fields: dict[str, Any] = {"account": getattr(result, "account", None) or record.get("account"),
                                  "last_text": str(getattr(result, "final_text", None) or "")[:LAST_TEXT_CHARS],
                                  "reason": None}
        if state in (FAILED, FULL):
            fields["reason"] = str(getattr(result, "error", None) or "").strip().partition("\n\n")[0][:REASON_CHARS]
        said = getattr(result, "rate_limit_state", None)
        fields["limit"] = dict(said) if state == FULL and isinstance(said, dict) else None
        others = [row for row in self.state.list_turns(session_id)
                  if row.get("id") != turn.get("id") and row.get("status") in ("queued", "running")]
        if others and state != FULL:
            state = RUNNING
        record = self._ended(session_id, state, **fields)
        if state == FULL and record is not None:
            self._notice(record)

    def _notice(self, record: Mapping[str, Any]) -> None:
        asker = self.state.get_session(str(record["asker"]))
        if asker is None:
            return
        account = str(record.get("account") or "")
        resets = ""
        now = time.time()
        said = record.get("limit") if isinstance(record.get("limit"), dict) else {}
        when = said.get("resets_at")
        if isinstance(when, int) and when > now:
            kind = str(said.get("type") or "")
            resets = (tr("（`{kind}` 这个限额，{when} 重置）", kind=kind[:40], when=_clock(when)) if kind
                      else tr("（{when} 重置）", when=_clock(when)))
        else:
            windows = [row for row in self.state.usage_windows()
                       if str(row.get("account") or "") == account and isinstance(row.get("resets_at"), int) and row["resets_at"] > now]
            if windows:
                fullest = max(windows, key=lambda row: float(row.get("utilization") or 0))
                resets = tr("（Bot 上次读到它用得最满的窗口在 {when} 重置）", when=_clock(fullest["resets_at"]))
        text = tr(
            "⛔ worker {number}（话题「{name}」）停下了：它跑的账号 `{account}` 额度已满{resets}。Bot 不会自己换账号、重试或续跑。\n"
            "你可以：① 发 `/account worker <标签>` 给 worker 指定另一个账号；② 然后让它接着做：在它的话题里直接发一句，"
            "或让本会话的 agent 运行 `agent-work send {number} <文件>`。",
            number=record.get("number"), name=record.get("topic") or record.get("name") or "", account=account, resets=resets,
        )
        try:
            self.transport.send_text(stream_id=int(asker["stream_id"]), topic=str(asker["current_topic"]), content=text)
        except Exception:
            log.exception("agent-work: the notice for worker %s of session %s was not posted", record.get("number"), record.get("asker"))

    def reconcile(self, *, settle: float = SETTLE_SECONDS) -> int:
        changed = 0
        now = time.time()
        try:
            records = self.register.all()
        except RegisterUnreadable:
            return 0
        for record in records:
            if record.get("state") != RUNNING or now - float(record.get("updated_at") or 0) < settle:
                continue
            turns = [row for row in self.state.list_turns(str(record.get("session")))
                     if (row.get("kind") or "task") not in ("tick", "compact")]
            if not turns or any(row.get("status") in ("queued", "running") for row in turns):
                continue
            last = turns[-1]
            status = str(last.get("status"))
            state = DONE if status == "done" else FAILED if status == "failed" else STOPPED
            self._ended(str(record["session"]), state,
                        last_text=str(last.get("final_text") or "")[:LAST_TEXT_CHARS],
                        reason=str(last.get("error") or "").strip().partition("\n\n")[0][:REASON_CHARS] if state == FAILED else None)
            changed += 1
        return changed


def unreadable_refusal() -> str:
    return tr("Bot 读不到 worker 登记表，`agent-work` 的请求没有受理，登记表没有改动。只有机主能处理：请把这句话告诉他。")


class NotTaken(Exception):
    pass


STATE_NAMES = {RUNNING: N_("还在运行"), DONE: N_("已完成"), FAILED: N_("失败"), STOPPED: N_("被人停止"),
               FULL: N_("停下了：账号额度已满")}
CARD_STATES = {RUNNING: N_("运行"), DONE: N_("完成"), STOPPED: N_("停止"), FULL: N_("额度满"), FAILED: N_("失败")}
