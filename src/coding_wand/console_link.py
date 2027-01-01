
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping
from urllib.parse import urljoin

from . import keepalive
from .accounts import active_account
from .backends import BACKENDS, hears_audio, normalize as normalize_backend
from .config import Settings
from .context_view import session_view
from .ingress import AGY_DEFAULT_PERMISSION_MODE, BOT_COMMANDS, SESSION_ID_PATTERN, not_for_attaching
from .model_catalog import ModelInfo
from .native_slash import offered
from .native_sync import (
    codex_thread_names,
    read_agy_transcript,
    read_codex_rollout,
    read_transcript,
    snapshot_of,
    transcript_marker,
)
from .records import find_agy_transcript, find_codex_rollout, find_transcript, list_agy_conversations, list_codex_rollouts
from .state import StateStore
from .tell import UNSEEN

log = logging.getLogger(__name__)

POLL_ROUTE = "/api/v1/zcb/link/poll"
ANSWER_ROUTE = "/api/v1/zcb/link/answer"
POLL_WAIT = 25
POLL_SLACK = 15.0
CONNECT_TIMEOUT = 10.0
ANSWER_TIMEOUT = 100.0
BACKOFF = (1.0, 15.0)
QUIET_SECONDS = 1.0
MAX_ANSWER_BYTES = 1024 * 1024
PAGE_BYTES = 512 * 1024
TEXT_CHARS = 30_000
CUT_MARK = "\u2026"

TOPIC_CHARS = 200
QUERY_CHARS = 200
BACKEND_CHARS = 40
CURSOR_CHARS = 12
HISTORY_DEFAULT, HISTORY_MAX = 20, 50
SESSIONS_DEFAULT, SESSIONS_MAX = 30, 50
TITLE_CHARS = 120
SCAN_SECONDS = 6.0
LISTED_KEPT = 20_000
COMMANDS_MAX = 300
COMMAND_CHARS = {"name": 100, "description": 300, "hint": 200}
RECENT_DIRS = 10
CATALOG_SECONDS = 600.0
CATALOG_WAIT = 6.0
USAGE_WAIT = 6.0
DIRS_MAX = 500
DIRS_LOOKED_AT = 20_000
PATH_CHARS = 1000
ROOTS_MAX = 50
REPO_NEWS_SECONDS = 4.0
GIT_FLOOR_SECONDS = 0.1
GIT_OUTPUT_BYTES = 1024 * 1024
NEWS_COMMITS = 30
SUBJECT_CHARS = 200


class BadArgs(ValueError):
    pass


class Unavailable(Exception):
    pass


class NoLink(Exception):
    pass


class PollFailed(Exception):
    pass


def _encode(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False).encode("utf-8", errors="replace")


def _text(args: Mapping[str, Any], name: str, *, limit: int, optional: bool = False) -> str | None:
    value = args.get(name)
    if value is None and optional:
        return None
    if not isinstance(value, str):
        raise BadArgs(f"{name} must be a string")
    if len(value) > limit:
        raise BadArgs(f"{name} is longer than {limit} characters")
    return value


def _number(args: Mapping[str, Any], name: str, *, default: int, low: int, high: int) -> int:
    value = args.get(name)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise BadArgs(f"{name} must be an integer")
    return max(low, min(value, high))


def _topic(args: Mapping[str, Any]) -> str:
    topic = (_text(args, "topic", limit=TOPIC_CHARS) or "").strip()
    if not topic:
        raise BadArgs("topic must not be empty")
    return topic


def bound_session(state: StateStore, settings: Settings, topic: str) -> dict[str, Any] | None:
    for stream_id in sorted(settings.allowed_stream_ids):
        session = state.resolve_session(stream_id=stream_id, topic=topic)
        if session is not None:
            return session
    return None


def record_path(settings: Settings, session: Mapping[str, Any]) -> Path | None:
    cli_id = session.get("cli_session_id")
    if not cli_id:
        return None
    backend = str(session.get("backend") or "")
    if backend == "codex":
        return find_codex_rollout(settings.codex_home, str(cli_id))
    if backend == "antigravity":
        return find_agy_transcript(settings.antigravity_home, str(cli_id))
    return find_transcript(settings.claude_home / "projects", str(cli_id))


def _inside(roots: Iterable[Path], cwd: str) -> bool:
    real = Path(os.path.realpath(cwd))
    return any(real == base or real.is_relative_to(base) for base in (Path(os.path.realpath(root)) for root in roots))


_listed: dict[str, tuple[str, dict[str, Any] | None]] = {}
_listed_lock = threading.Lock()


def _candidates(settings: Settings, backends: Iterable[str]) -> list[tuple[float, str, Path]]:
    found: list[tuple[float, str, Path]] = []
    if "claude" in backends:
        newest: dict[str, tuple[float, Path]] = {}
        for path in (settings.claude_home / "projects").glob("*/*.jsonl"):
            if not SESSION_ID_PATTERN.match(path.stem) or path.is_symlink():
                continue
            try:
                modified = path.stat().st_mtime
            except OSError:
                continue
            if path.stem not in newest or modified > newest[path.stem][0]:
                newest[path.stem] = (modified, path)
        found += [(modified, "claude", path) for modified, path in newest.values()]
    others: list[tuple[str, Path]] = []
    if "codex" in backends:
        others += [("codex", path) for path in list_codex_rollouts(settings.codex_home, limit=LISTED_KEPT)]
    if "antigravity" in backends:
        others += [("antigravity", path)
                   for _id, path in list_agy_conversations(settings.antigravity_home, limit=LISTED_KEPT)]
    for backend, path in others:
        try:
            found.append((path.stat().st_mtime, backend, path))
        except OSError:
            continue
    found.sort(key=lambda item: item[0], reverse=True)
    return found


def _listing(backend: str, path: Path, settings: Settings) -> dict[str, Any] | None:
    if backend == "codex":
        snapshot = read_codex_rollout(path)
    elif backend == "antigravity":
        snapshot = read_agy_transcript(path)
    else:
        snapshot = read_transcript(path)
    if snapshot.subthread:
        return None
    if not_for_attaching(backend, snapshot):
        return None
    if snapshot.cwd:
        if not _inside(settings.workspace_roots, snapshot.cwd):
            return None
    elif backend != "antigravity":
        return None
    return {"backend": backend, "session_id": snapshot.session_id, "title": snapshot.title,
            "cwd": snapshot.cwd or None, "last_ts": snapshot.mtime}


def sessions_list(args: Mapping[str, Any], *, settings: Settings, state: StateStore, backends: Iterable[str],
                  clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    backends = tuple(backends)
    wanted = _text(args, "backend", limit=BACKEND_CHARS, optional=True)
    if wanted is not None and wanted.strip():
        backend = normalize_backend(wanted)
        if backend is None:
            raise BadArgs("backend is not one of " + ", ".join(BACKENDS))
        backends = tuple(name for name in backends if name == backend)
    query = (_text(args, "query", limit=QUERY_CHARS, optional=True) or "").strip().casefold()
    limit = _number(args, "limit", default=SESSIONS_DEFAULT, low=1, high=SESSIONS_MAX)
    offset = _number(args, "offset", default=0, low=0, high=10 ** 9)
    names = codex_thread_names(settings.codex_home) if "codex" in backends else {}
    deadline = clock() + SCAN_SECONDS
    sessions: list[dict[str, Any]] = []
    skipped, more = 0, False
    for _modified, backend, path in _candidates(settings, backends):
        key = str(path)
        try:
            marker = transcript_marker(path)
            kept = _listed.get(key)
            if kept is not None and kept[0] == marker:
                entry = kept[1]
            elif clock() >= deadline:
                more = True
                break
            else:
                entry = _listing(backend, path, settings)
                if len(_listed) >= LISTED_KEPT:
                    _listed.clear()
                _listed[key] = (marker, entry)
        except OSError:
            continue
        except Exception:
            log.warning("sessions.list: left out %s, its record could not be read", path, exc_info=True)
            continue
        if entry is None:
            continue
        title = (names.get(entry["session_id"]) if backend == "codex" else None) or entry["title"]
        if query and query not in title.casefold() and query not in (entry["cwd"] or "").casefold():
            continue
        if skipped < offset:
            skipped += 1
            continue
        if len(sessions) >= limit:
            more = True
            break
        bound = state.session_for_cli_id(entry["session_id"])
        in_console = bound is not None and int(bound["stream_id"]) in settings.allowed_stream_ids
        sessions.append({**entry, "title": title[:TITLE_CHARS],
                         "topic": str(bound["current_topic"]) if in_console else None})
    return {"sessions": sessions, "has_more": more}


def _cut(text: str) -> tuple[str, bool]:
    return (text, False) if len(text) <= TEXT_CHARS else (text[:TEXT_CHARS] + CUT_MARK, True)


def history_read(args: Mapping[str, Any], *, settings: Settings, state: StateStore) -> dict[str, Any]:
    topic = _topic(args)
    limit = _number(args, "limit", default=HISTORY_DEFAULT, low=1, high=HISTORY_MAX)
    before = _text(args, "before", limit=CURSOR_CHARS, optional=True)
    if before is not None and not (before.isascii() and before.isdigit()):
        raise BadArgs("before is not a cursor of this operation")
    session = bound_session(state, settings, topic)
    path = record_path(settings, session) if session is not None else None
    if session is None or path is None:
        return {"turns": [], "before": None}
    try:
        snapshot = snapshot_of(path, str(session["backend"]))
    except OSError:
        return {"turns": [], "before": None}
    turns = [turn for turn in snapshot.turns
             if turn.status != "running" and not keepalive.is_tick(turn.user_text)]
    start = len(turns) if before is None else min(int(before), len(turns))
    page: list[dict[str, Any]] = []
    size = 0
    while start > 0 and len(page) < limit:
        turn = turns[start - 1]
        user, user_cut = _cut(turn.user_text)
        answer, answer_cut = _cut(turn.assistant_text)
        entry: dict[str, Any] = {"ts": None, "user": user, "answer": answer}
        if user_cut or answer_cut:
            entry["cut"] = True
        weight = len(_encode(entry))
        if page and size + weight > PAGE_BYTES:
            break
        page.append(entry)
        size += weight
        start -= 1
    page.reverse()
    return {"turns": page, "before": str(start) if start > 0 else None}


_INFO_KEYS = ("backend", "session_id", "cwd", "model", "effort", "permission", "keepalive", "context", "account", "state")


def session_info(args: Mapping[str, Any], *, settings: Settings, state: StateStore,
                 boards: Callable[[Mapping[str, Any]], list[int] | None] = lambda _: None) -> dict[str, Any]:
    session = bound_session(state, settings, _topic(args))
    if session is None:
        return {"bound": False, **dict.fromkeys(_INFO_KEYS), "queued": 0}
    backend = str(session.get("backend") or "")
    if backend == "claude":
        permission = session.get("permission_mode") or settings.claude_permission_mode
    elif backend == "antigravity":
        permission = session.get("permission_mode") or AGY_DEFAULT_PERMISSION_MODE
    else:
        permission = None
    if backend in keepalive.UNAVAILABLE:
        warm = "unavailable"
    elif session.get("keepalive_paused"):
        warm = "paused"
    else:
        warm = "on" if session.get("keepalive_on") else "off"
    view = session_view(session)
    queued = len(state.queued_turns(str(session["id"])))
    running = state.get_running_turn(str(session["id"])) is not None
    return {
        "bound": True,
        "backend": backend,
        "session_id": session.get("cli_session_id"),
        "cwd": session.get("cwd"),
        "model": (session.get("model_override") or session.get("last_model")
                  or (settings.claude_model if backend == "claude" else None)),
        "effort": session.get("effort_override") or session.get("last_effort"),
        "permission": permission,
        "keepalive": warm,
        "context": {"used": view.used, "limit": view.limit} if view is not None else None,
        "account": active_account(settings.state_dir) if backend == "claude" else backend,
        "state": "running" if running else "queued" if queued else "idle",
        "queued": queued,
        **({"hears_audio": True} if hears_audio(backend) else {}),
        **({"boards": within} if (within := boards(session)) is not None else {}),
    }


def _native_commands(state: StateStore, session_id: str) -> tuple[str, Any] | None:
    try:
        with state.connect() as connection:
            row = connection.execute(
                "SELECT backend, commands_json FROM native_commands WHERE session_id = ?", (session_id,)
            ).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    try:
        return str(row["backend"] or ""), json.loads(row["commands_json"])
    except (TypeError, ValueError):
        return None


def commands_list(args: Mapping[str, Any], *, settings: Settings, state: StateStore) -> dict[str, Any]:
    session = bound_session(state, settings, _topic(args))
    found = _native_commands(state, str(session["id"])) if session is not None else None
    if session is None or found is None or not isinstance(found[1], list):
        return {"commands": [], "source": "none"}
    backend, listed = found[0] or str(session["backend"]), found[1]
    commands: list[dict[str, str]] = []
    for item in offered(listed, BOT_COMMANDS):
        if len(commands) >= COMMANDS_MAX:
            break
        commands.append({key: (item.get(key) if isinstance(item.get(key), str) else "")[:limit]
                         for key, limit in COMMAND_CHARS.items()})
    return {"commands": commands, "source": "table" if backend == "codex" else "cli"}


class Catalogs:

    def __init__(self, read: Callable[[str], list[ModelInfo]], *, keep: float = CATALOG_SECONDS,
                 wait: float = CATALOG_WAIT, clock: Callable[[], float] = time.monotonic) -> None:
        self.read = read
        self.keep = keep
        self.wait = wait
        self._clock = clock
        self._known: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        self._lock = threading.Lock()
        self._reader: threading.Thread | None = None

    def known(self, backends: Iterable[str]) -> dict[str, list[dict[str, Any]]]:
        backends = tuple(backends)
        with self._lock:
            now = self._clock()
            due = [name for name in backends if name not in self._known or now - self._known[name][0] >= self.keep]
            reader = self._reader
            if due and (reader is None or not reader.is_alive()):
                reader = self._reader = threading.Thread(
                    target=self._refresh, args=(due,), daemon=True, name="console-link-models")
                reader.start()
        if due and reader is not None:
            reader.join(self.wait)
        with self._lock:
            return {name: self._known[name][1] for name in backends if name in self._known}

    def _refresh(self, backends: list[str]) -> None:
        for backend in backends:
            try:
                models = [{"id": entry.value, "label": entry.display, "efforts": list(entry.efforts)}
                          for entry in self.read(backend) if not entry.lookup_only]
            except Exception as exc:
                log.warning("console link: the %s model list could not be read (%s)", backend, type(exc).__name__)
                continue
            with self._lock:
                self._known[backend] = (self._clock(), models)


def choices(args: Mapping[str, Any], *, settings: Settings, state: StateStore, backends: Iterable[str],
            models: Callable[[Iterable[str]], Mapping[str, list[dict[str, Any]]]]) -> dict[str, Any]:
    backends = tuple(backends)
    known = models(backends)
    recent: list[str] = []
    for session in reversed(state.list_sync_sessions()):
        cwd = str(session.get("cwd") or "")
        if cwd and cwd not in recent and _inside(settings.workspace_roots, cwd) and os.path.isdir(cwd):
            recent.append(cwd)
            if len(recent) >= RECENT_DIRS:
                break
    return {
        "backends": [{"id": backend, "models": list(known.get(backend, ()))} for backend in backends],
        "workspace_roots": [str(root) for root in settings.workspace_roots],
        "recent_dirs": recent,
    }


def dirs_list(args: Mapping[str, Any], *, settings: Settings) -> dict[str, Any]:
    path = _text(args, "path", limit=PATH_CHARS) or ""
    roots = args.get("roots")
    if not isinstance(roots, list) or len(roots) > ROOTS_MAX \
            or not all(isinstance(root, str) and os.path.isabs(root) and len(root) <= PATH_CHARS for root in roots):
        raise BadArgs("roots must be a list of absolute paths")
    if not os.path.isabs(path) or os.path.normpath(path) != path or "\x00" in path:
        raise BadArgs("path must be absolute and normalised")

    def allowed(where: str) -> bool:
        return _inside(settings.workspace_roots, where) and _inside(roots, where)

    answer: dict[str, Any] = {"allowed": allowed(path), "found": False, "dirs": [], "cut": False}
    if not answer["allowed"]:
        return answer
    names: list[str] = []
    looked = 0
    try:
        with os.scandir(path) as entries:
            for entry in entries:
                looked += 1
                if looked > DIRS_LOOKED_AT:
                    answer["cut"] = True
                    break
                try:
                    if not entry.is_dir() or (entry.is_symlink() and not allowed(entry.path)):
                        continue
                    entry.name.encode("utf-8")
                except (OSError, ValueError):
                    continue
                names.append(entry.name)
    except OSError:
        return answer
    names.sort(key=lambda name: (name.startswith("."), name.casefold(), name))
    answer.update(found=True, dirs=names[:DIRS_MAX], cut=answer["cut"] or len(names) > DIRS_MAX)
    return answer


GIT_WORDS = ("--no-pager", "-c", "core.fsmonitor=false")
GIT_ENVIRONMENT = {"GIT_NO_REPLACE_OBJECTS": "1", "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_LAZY_FETCH": "1",
                   "GIT_ALLOW_PROTOCOL": ""}
_COMMIT_ID = re.compile(r"[0-9a-f]{40}")
_MAIN = re.compile(r"refs/heads/main\x00commit\x00([0-9a-f]{40})\n")
_LISTED = re.compile(r"commit ([0-9a-f]{40})\n([0-9]*)\x00([^\x00]*)\x00\n")
_NOT_SHOWN = (*UNSEEN, "Zl", "Zp")


def _git(repo: Path, *words: str, deadline: float) -> tuple[int, str] | None:
    left = deadline - time.monotonic()
    if left <= 0:
        return None
    environment = {name: os.environ[name] for name in ("HOME", "PATH") if name in os.environ}
    environment.update(GIT_ENVIRONMENT)
    with tempfile.TemporaryFile() as printed:
        try:
            ended = subprocess.run(["git", *GIT_WORDS, *words], cwd=repo, env=environment, stdin=subprocess.DEVNULL,
                                   stdout=printed, stderr=subprocess.DEVNULL, timeout=max(left, GIT_FLOOR_SECONDS))
        except (OSError, subprocess.SubprocessError):
            return None
        printed.seek(0)
        data = printed.read(GIT_OUTPUT_BYTES + 1)
    if len(data) > GIT_OUTPUT_BYTES:
        return None
    return ended.returncode, data.decode("utf-8", errors="replace")


def _subject(text: str) -> str:
    shown = "".join(" " if unicodedata.category(char) in _NOT_SHOWN else char for char in text).strip()
    return shown if len(shown) <= SUBJECT_CHARS else shown[:SUBJECT_CHARS - 1] + CUT_MARK


def repo_news(args: Mapping[str, Any], *, settings: Settings) -> dict[str, Any]:
    installed = args.get("installed")
    if installed is not None and not (isinstance(installed, str) and _COMMIT_ID.fullmatch(installed)):
        raise BadArgs("installed must be a commit id (40 hex digits) or null")
    repo = settings.console_repo
    if repo is None or not repo.is_dir():
        return {"state": "not_set"}
    unreadable = {"state": "unreadable"}
    deadline = time.monotonic() + REPO_NEWS_SECONDS
    told = _git(repo, "for-each-ref", "--count=1", "--format=%(refname)%00%(objecttype)%00%(objectname)",
                "refs/heads/main", deadline=deadline)
    main = _MAIN.fullmatch(told[1]) if told is not None and told[0] == 0 else None
    if main is None:
        return unreadable
    head = main.group(1)
    since = head
    ahead = None
    if installed is not None:
        asked = _git(repo, "merge-base", "--is-ancestor", installed, head, deadline=deadline)
        if asked is None:
            return unreadable
        if asked[0] == 0:
            since = f"{installed}..{head}"
            counted = _git(repo, "rev-list", "--count", since, "--", deadline=deadline)
            if counted is None or counted[0] != 0 or not re.fullmatch(r"[0-9]{1,12}\n", counted[1]):
                return unreadable
            ahead = int(counted[1])
    listed = _git(repo, "rev-list", f"--max-count={NEWS_COMMITS + 1}", "--format=%ct%x00%s%x00", "--encoding=UTF-8",
                  since, "--", deadline=deadline)
    if listed is None or listed[0] != 0:
        return unreadable
    commits: list[dict[str, Any]] = []
    at = 0
    while at < len(listed[1]):
        commit = _LISTED.match(listed[1], at)
        if commit is None:
            return unreadable
        ident, when, subject = commit.groups()
        commits.append({"id": ident, "subject": _subject(subject), "when": int(when) if 0 < len(when) <= 12 else 0})
        at = commit.end()
    return {"state": "ok", "branch": "main", "head": head, "ahead": ahead, "commits": commits[:NEWS_COMMITS],
            "more": len(commits) > NEWS_COMMITS}


class UsageReader:

    def __init__(self, read: Callable[[], str] | None, *, wait: float = USAGE_WAIT,
                 clock: Callable[[], float] = time.time) -> None:
        self.read = read
        self.wait = wait
        self._clock = clock
        self._lock = threading.Lock()
        self._reader: threading.Thread | None = None
        self._last: tuple[float, str] | None = None
        self._failure: Exception | None = None

    def answer(self, args: Mapping[str, Any]) -> dict[str, Any]:
        if self.read is None:
            raise Unavailable("this Bot cannot read its usage")
        with self._lock:
            reader = self._reader
            if reader is None or not reader.is_alive():
                self._failure = None
                reader = self._reader = threading.Thread(target=self._refresh, daemon=True, name="console-link-usage")
                reader.start()
        reader.join(self.wait)
        with self._lock:
            pending = reader.is_alive()
            if not pending and self._failure is not None:
                raise self._failure
            at, text = self._last if self._last is not None else (None, "")
        return {"text": _cut(text)[0], "at": at, "pending": pending}

    def _refresh(self) -> None:
        try:
            text = str(self.read())
        except Exception as exc:
            with self._lock:
                self._failure = exc
            return
        with self._lock:
            self._last = (self._clock(), text)


class ConsoleLink:

    def __init__(self, *, settings: Settings, client: Any, state: StateStore, runners: Mapping[str, Any],
                 catalog: Callable[[str], list[ModelInfo]] | None = None,
                 usage: Callable[[], str] | None = None, wait: int = POLL_WAIT,
                 boards: Callable[[Mapping[str, Any]], list[int] | None] = lambda _: None,
                 backoff: tuple[float, float] = BACKOFF, quiet: float = QUIET_SECONDS,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.client = client
        self.wait = wait
        self.backoff = backoff
        self.quiet = quiet
        self._clock = clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        backends = tuple(name for name in BACKENDS if name in runners)

        def sessions(args: Mapping[str, Any]) -> dict[str, Any]:
            with _listed_lock:
                return sessions_list(args, settings=settings, state=state, backends=backends)

        self.catalogs = Catalogs(catalog or (lambda backend: runners[backend].list_models()), clock=clock)
        self.usage = UsageReader(usage)
        self.operations: dict[str, Callable[[Mapping[str, Any]], dict[str, Any]]] = {
            "sessions.list": sessions,
            "history.read": lambda args: history_read(args, settings=settings, state=state),
            "session.info": lambda args: session_info(args, settings=settings, state=state, boards=boards),
            "commands.list": lambda args: commands_list(args, settings=settings, state=state),
            "choices": lambda args: choices(args, settings=settings, state=state, backends=backends,
                                            models=self.catalogs.known),
            "usage.read": self.usage.answer,
            "dirs.list": lambda args: dirs_list(args, settings=settings),
            "repo.news": lambda args: repo_news(args, settings=settings),
        }

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, daemon=True, name="console-link")
            self._thread.start()

    def shutdown(self, timeout: float = 2.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)


    def answer(self, query: Mapping[str, Any]) -> dict[str, Any]:
        ident, op = query.get("id"), query.get("op")
        try:
            operation = self.operations.get(op) if isinstance(op, str) else None
            if operation is None:
                return {"id": ident, "ok": False, "code": "UNKNOWN_OP", "msg": "the Bot has no such operation"}
            args = query.get("args")
            if args is None:
                args = {}
            if not isinstance(args, dict):
                raise BadArgs("args must be an object")
            answer = {"id": ident, "ok": True, "data": operation(args)}
            if len(_encode(answer)) > MAX_ANSWER_BYTES:
                log.warning("console link: the answer to %s was over %d bytes and was not sent", op, MAX_ANSWER_BYTES)
                return {"id": ident, "ok": False, "code": "TOO_LARGE", "msg": "the answer is larger than the link carries"}
            return answer
        except BadArgs as exc:
            log.info("console link: %s refused: %s", op, exc)
            return {"id": ident, "ok": False, "code": "BAD_ARGS", "msg": str(exc)}
        except Unavailable as exc:
            return {"id": ident, "ok": False, "code": "UNAVAILABLE", "msg": str(exc)}
        except Exception as exc:
            log.exception("console link: %s failed", op)
            return {"id": ident, "ok": False, "code": "INTERNAL", "msg": type(exc).__name__}


    def _post(self, route: str, body: Mapping[str, Any], send_timeout: float, read_timeout: float) -> tuple[int, Any]:
        client = self.client
        client.ensure_session()
        response = client.session.post(
            urljoin(client.base_url, route), data=_encode(body), headers={"Content-Type": "application/json"},
            timeout=(send_timeout, read_timeout), allow_redirects=False,
        )
        try:
            return response.status_code, response.json()
        except ValueError:
            return response.status_code, None

    def _poll(self) -> list[Any]:
        status, body = self._post(POLL_ROUTE, {"wait": self.wait}, CONNECT_TIMEOUT, self.wait + POLL_SLACK)
        if status == 404:
            raise NoLink()
        if status != 200 or not isinstance(body, dict) or body.get("result") != "success":
            raise PollFailed(f"HTTP {status}")
        queries = body.get("queries")
        return queries if isinstance(queries, list) else []

    def _post_answer(self, answer: Mapping[str, Any]) -> tuple[int, Any]:
        from .server_client import ConnectionError as Broken

        began = self._clock()
        try:
            return self._post(ANSWER_ROUTE, answer, ANSWER_TIMEOUT, ANSWER_TIMEOUT)
        except Broken:
            left = ANSWER_TIMEOUT - (self._clock() - began)
            if left <= 0:
                raise
        return self._post(ANSWER_ROUTE, answer, left, ANSWER_TIMEOUT)

    def _handle(self, query: Any) -> None:
        ident = query.get("id") if isinstance(query, dict) else None
        if isinstance(ident, bool) or not isinstance(ident, (str, int)):
            log.warning("console link: a query without an id was dropped")
            return
        try:
            threading.Thread(target=self._deliver, args=(query,), daemon=True, name="console-link-answer").start()
        except RuntimeError:
            log.warning("console link: no thread could be started; %s is answered on the link's own", query.get("op"))
            self._deliver(query)

    def _deliver(self, query: Mapping[str, Any]) -> None:
        answer = self.answer(query)
        try:
            status, _body = self._post_answer(answer)
        except Exception as exc:
            log.warning("console link: an answer was not delivered (%s)", type(exc).__name__)
            return
        if status != 200:
            log.warning("console link: an answer was refused (HTTP %s)", status)

    def _loop(self) -> None:
        failures = 0
        while not self._stop.is_set():
            began = self._clock()
            try:
                queries = self._poll()
            except NoLink:
                log.warning("console link: the server has no %s (404), so it is not a console; "
                            "not asking again (WAND_CONSOLE_LINK is for the console's Bot only)", POLL_ROUTE)
                return
            except Exception as exc:
                failures += 1
                if failures == 1:
                    log.warning("console link: the poll failed (%s); trying again",
                                exc if isinstance(exc, PollFailed) else type(exc).__name__)
                self._stop.wait(min(self.backoff[1], self.backoff[0] * 2 ** min(failures - 1, 16)))
                continue
            if failures:
                log.info("console link: connected again after %d failed poll(s)", failures)
                failures = 0
            for query in queries:
                if self._stop.is_set():
                    return
                self._handle(query)
            if not queries and self._clock() - began < self.quiet:
                self._stop.wait(self.quiet)


def start(settings: Settings, **parts: Any) -> ConsoleLink | None:
    if not settings.console_link:
        return None
    link = ConsoleLink(settings=settings, **parts)
    link.start()
    log.info("console link: asking the server for the console's queries")
    return link
