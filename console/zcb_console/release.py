
from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import secrets
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import texts
from .errors import Refused

log = logging.getLogger("zcb_console")

RELEASE_WAIT_SECONDS = 600
RELEASE_RUN_SECONDS = 3600
CLOCK_BACK_SECONDS = 60
OFFER_SECONDS = 15 * 60
OFFERS_KEPT = 64
FILE_BYTES = 64 * 1024
TAIL_CHARS = 4000
ROOT_STATES = ("running", "done", "failed", "refused")
ENDED = ("done", "failed", "refused", "expired")
UNFINISHED = ("asked", "running")

COMMIT = re.compile(r"[0-9a-f]{40}")
NONCE = re.compile(r"[0-9a-f]{32}")
_VERSION = re.compile(rb"([0-9a-f]{40})\n?")

_PACKAGE = Path(__file__).resolve().parent
VERSION_PATH = _PACKAGE.parents[1] / "VERSION"
STATUS_PATH = _PACKAGE.parents[2] / "release.json"


def is_commit(value: Any) -> bool:
    return isinstance(value, str) and COMMIT.fullmatch(value) is not None


def _is_nonce(value: Any) -> bool:
    return isinstance(value, str) and NONCE.fullmatch(value) is not None


def _is_time(value: Any) -> bool:
    return type(value) in (int, float) and 0 <= value < 2 ** 53


def _is_count(value: Any) -> bool:
    return type(value) is int and value >= 0


def _read_object(path: Path) -> dict[str, Any] | None:
    try:
        with open(path, "rb") as handle:
            raw = handle.read(FILE_BYTES + 1)
        if len(raw) > FILE_BYTES:
            return None
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


class Release:

    def __init__(self, directory: Path, *, version_path: Path | None = None, status_path: Path | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self.dir = Path(directory)
        self.request_path = self.dir / "request.json"
        self.asked_path = self.dir / "asked.json"
        self.version_path = Path(version_path) if version_path is not None else VERSION_PATH
        self.status_path = Path(status_path) if status_path is not None else STATUS_PATH
        self.clock = clock
        self.lock = threading.Lock()
        self._offered: dict[str, float] = {}


    def installed(self) -> str | None:
        try:
            with open(self.version_path, "rb") as handle:
                found = _VERSION.fullmatch(handle.read(64))
        except OSError:
            return None
        return found.group(1).decode("ascii") if found else None

    def _status(self) -> dict[str, Any] | None:
        data = _read_object(self.status_path)
        if data is None or type(data.get("format")) is not int or data["format"] != 1:
            return None
        nonce, state, previous, commit = data.get("nonce"), data.get("state"), data.get("previous"), data.get("commit")
        started_at, finished_at = data.get("started_at"), data.get("finished_at")
        went_back, tail, run = data.get("went_back"), data.get("tail"), data.get("run", 0)
        tail = "" if tail is None else tail
        if not ((nonce is None or _is_nonce(nonce))
                and isinstance(state, str) and state in ROOT_STATES
                and (previous is None or is_commit(previous))
                and (commit is None or is_commit(commit))
                and (started_at is None or _is_time(started_at))
                and (finished_at is None or _is_time(finished_at))
                and (went_back is None or isinstance(went_back, bool))
                and isinstance(tail, str)
                and _is_count(run)):
            return None
        seen = data.get("seen")
        return {"nonce": nonce, "state": state, "previous": previous, "started_at": started_at,
                "finished_at": finished_at, "went_back": went_back, "tail": tail[-TAIL_CHARS:],
                "commit": commit, "run": run,
                "seen": {key for key in seen if _is_nonce(key)} if isinstance(seen, dict) else set()}

    def _asked(self) -> dict[str, Any] | None:
        data = _read_object(self.asked_path)
        if data is None or not (_is_nonce(data.get("nonce")) and is_commit(data.get("commit"))
                                and type(data.get("asked_at")) is int and _is_time(data["asked_at"])
                                and _is_count(data.get("base_run", 0))
                                and isinstance(data.get("expired", False), bool)):
            return None
        asked = {"nonce": data["nonce"], "commit": data["commit"], "asked_at": data["asked_at"],
                 "person": data.get("person"), "base_run": data.get("base_run", 0),
                 "expired": data.get("expired", False), "ended": None}
        if "state" in data:
            state, finished_at, went_back, tail = (data.get(key) for key in ("state", "finished_at", "went_back", "tail"))
            run = data.get("run", 0)
            if not (state in ENDED and (finished_at is None or _is_time(finished_at))
                    and (went_back is None or isinstance(went_back, bool)) and isinstance(tail, str)
                    and _is_count(run)):
                return None
            asked["ended"] = {"state": state, "finished_at": finished_at, "went_back": went_back,
                              "tail": tail[-TAIL_CHARS:], "run": run}
        return asked

    def _write_asked(self, asked: dict[str, Any]) -> None:
        data = {key: asked[key] for key in ("nonce", "commit", "asked_at", "person", "base_run", "expired")}
        if asked["ended"] is not None:
            data.update(asked["ended"])
        try:
            self._write(self.asked_path, data)
        except OSError:
            log.exception("could not write %s", self.asked_path)

    def _in_window(self, asked: dict[str, Any]) -> bool:
        return -CLOCK_BACK_SECONDS <= self.clock() - asked["asked_at"] < RELEASE_WAIT_SECONDS

    def _release(self, status: dict[str, Any] | None, installed: str | None) -> dict[str, Any] | None:
        asked = self._asked()
        root_run = status["run"] if status is not None else 0
        lying = asked is not None and os.path.lexists(self.request_path)
        if lying and not self._in_window(asked):
            try:
                os.unlink(self.request_path)
                removed = True
            except OSError:
                removed = False
            lying = False
            if removed and not asked["expired"]:
                asked["expired"] = True
                self._write_asked(asked)
        if lying:
            return self._told(asked, state="asked")
        if asked is not None and self._mine(status, asked):
            if status["state"] != "running":
                return self._record(asked, self._words(status), root_run)
            if self._live(status):
                return self._told(asked, **self._words(status))
            if asked["ended"] is not None:
                return self._told(asked, **asked["ended"])
            lost = texts.RELEASE_RUN_LOST_INSTALLED if installed == asked["commit"] else texts.RELEASE_RUN_LOST
            return self._told(asked, state="failed", tail=lost)
        if status is not None and status["state"] == "running" and self._live(status):
            return {"commit": status["commit"], "state": "running", "asked_at": None, "finished_at": None,
                    "went_back": None, "tail": ""}
        if asked is None:
            return None
        if asked["ended"] is not None:
            return None if root_run > asked["ended"]["run"] else self._told(asked, **asked["ended"])
        expired = {"state": "expired", "finished_at": None, "went_back": None, "tail": ""}
        if asked["expired"]:
            return self._record(asked, expired, root_run)
        if installed is not None and installed == asked["commit"]:
            return self._record(asked, {"state": "done", "finished_at": None, "went_back": None, "tail": ""}, root_run)
        if status is not None and asked["nonce"] in status["seen"]:
            try:
                os.unlink(self.asked_path)
            except FileNotFoundError:
                pass
            except OSError:
                log.exception("could not remove %s", self.asked_path)
            return None
        if not self._in_window(asked):
            return self._record(asked, expired, root_run)
        return self._told(asked, state="asked")

    @staticmethod
    def _words(status: dict[str, Any]) -> dict[str, Any]:
        return {key: status[key] for key in ("state", "finished_at", "went_back", "tail")}

    @staticmethod
    def _told(asked: dict[str, Any], *, state: str, finished_at: float | None = None, went_back: bool | None = None,
              tail: str = "", run: int = 0) -> dict[str, Any]:
        return {"commit": asked["commit"], "state": state, "asked_at": asked["asked_at"], "finished_at": finished_at,
                "went_back": went_back, "tail": tail}

    def _record(self, asked: dict[str, Any], ended: dict[str, Any], run: int) -> dict[str, Any]:
        if asked["ended"] != {**ended, "run": run}:
            asked["ended"] = {**ended, "run": run}
            self._write_asked(asked)
        return self._told(asked, **asked["ended"])

    @staticmethod
    def _mine(status: dict[str, Any] | None, asked: dict[str, Any]) -> bool:
        if status is None or status["nonce"] != asked["nonce"]:
            return False
        return status["commit"] == asked["commit"] or (status["state"] == "refused" and status["commit"] == "0" * 40)

    def _live(self, status: dict[str, Any]) -> bool:
        started_at = status["started_at"]
        return started_at is not None and -CLOCK_BACK_SECONDS <= self.clock() - started_at < RELEASE_RUN_SECONDS

    def view(self) -> dict[str, Any]:
        with self.lock:
            status, installed = self._status(), self.installed()
            return {"installed": installed, "previous": status["previous"] if status else None,
                    "release": self._release(status, installed)}


    def offer(self, *commits: Any) -> None:
        now = self.clock()
        with self.lock:
            for commit in commits:
                if is_commit(commit):
                    self._offered.pop(commit, None)
                    self._offered[commit] = now
            for commit in [commit for commit, at in self._offered.items() if not -CLOCK_BACK_SECONDS <= now - at < OFFER_SECONDS]:
                del self._offered[commit]
            while len(self._offered) > OFFERS_KEPT:
                del self._offered[next(iter(self._offered))]


    def ask(self, commit: Any, person_id: int, take_code: Callable[[], None]) -> str:
        if not is_commit(commit):
            raise Refused(400, "BAD_REQUEST", texts.BAD_FIELD.format(name="commit"))
        with self.lock:
            installed = self.installed()
            if installed is None:
                raise Refused(409, "NOT_INSTALLED", texts.NOT_INSTALLED)
            now = self.clock()
            offered = self._offered.get(commit)
            if commit == installed or offered is None or not -CLOCK_BACK_SECONDS <= now - offered < OFFER_SECONDS:
                raise Refused(400, "NOT_OFFERED", texts.NOT_OFFERED)
            status = self._status()
            release = self._release(status, installed)
            if release is not None and release["state"] in UNFINISHED:
                raise Refused(409, "IN_PROGRESS", texts.RELEASE_IN_PROGRESS)
            take_code()
            nonce, asked_at = secrets.token_hex(16), int(now)
            self._write(self.asked_path, {"nonce": nonce, "commit": commit, "asked_at": asked_at, "person": person_id,
                                          "base_run": status["run"] if status is not None else 0, "expired": False})
            try:
                self._write(self.request_path, {"format": 1, "commit": commit, "nonce": nonce, "asked_at": asked_at,
                                                "person": person_id})
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(self.asked_path)
                raise
        return commit

    def _write(self, path: Path, data: dict[str, Any]) -> None:
        with contextlib.suppress(FileExistsError):
            os.mkdir(self.dir, 0o700)
        handle, name = tempfile.mkstemp(dir=self.dir, prefix=".new-")
        try:
            with os.fdopen(handle, "wb") as out:
                out.write(json.dumps(data).encode("ascii") + b"\n")
                out.flush()
                os.fsync(out.fileno())
            os.replace(name, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(name)
            raise
