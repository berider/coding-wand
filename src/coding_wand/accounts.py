
from __future__ import annotations
from .i18n import tr

import logging
import os
import re
import stat
from pathlib import Path

log = logging.getLogger(__name__)

LOGIN = "login"
TOKEN_SUFFIX = ".token"
CREDENTIALS = ".credentials.json"
ACTIVE_FILE = "claude-account"
TOKEN_ENV = "CLAUDE_CODE_OAUTH_TOKEN"
LABEL_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


def list_accounts(accounts_dir: Path) -> list[str]:
    labels = [LOGIN]
    try:
        entries = sorted(Path(accounts_dir).iterdir())
    except OSError:
        return labels
    for path in entries:
        if path.name.endswith(TOKEN_SUFFIX) and path.is_file():
            label = path.name[: -len(TOKEN_SUFFIX)]
        elif path.is_dir() and (path / CREDENTIALS).is_file():
            label = path.name
        else:
            continue
        if label != LOGIN and LABEL_PATTERN.match(label) and label not in labels:
            labels.append(label)
    return labels


def config_dir(accounts_dir: Path, label: str, *, claude_home: Path | None = None) -> Path | None:
    home = Path(claude_home) if label == LOGIN and claude_home else None
    if home is None:
        if label == LOGIN or not LABEL_PATTERN.match(label):
            return None
        home = Path(accounts_dir) / label
    return home if (home / CREDENTIALS).is_file() else None


def read_token(accounts_dir: Path, label: str) -> str | None:
    if label == LOGIN or not LABEL_PATTERN.match(label):
        return None
    path = Path(accounts_dir) / f"{label}{TOKEN_SUFFIX}"
    try:
        mode = path.stat().st_mode
        token = path.read_text(encoding="utf-8-sig").strip()
    except OSError:
        return None
    if os.name != "nt" and mode & (stat.S_IRWXG | stat.S_IRWXO):
        log.warning("token file %s is readable by group/others; chmod 600 it", path)
    return token or None


def active_account(state_dir: Path) -> str:
    try:
        label = (Path(state_dir) / ACTIVE_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return LOGIN
    return label if LABEL_PATTERN.match(label) else LOGIN


def set_active_account(state_dir: Path, label: str) -> None:
    if not LABEL_PATTERN.match(label):
        raise ValueError(f"bad account label: {label!r}")
    path = Path(state_dir) / ACTIVE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(label + "\n", encoding="utf-8")
    os.replace(tmp, path)


class AccountTokenMissing(RuntimeError):

    def __init__(self, label: str) -> None:
        super().__init__(
            tr('账号 `{label}` 的令牌文件读不到（`<claude-accounts>/{label}{TOKEN_SUFFIX}`，权限 600），本轮没有运行。补好文件，或用 `/account <标签>` 换个账号后重发；`/account` 会显示完整路径。', label=label, TOKEN_SUFFIX=TOKEN_SUFFIX)
        )
        self.label = label


WORKER_FILE = "claude-worker-account"


def worker_account(state_dir: Path) -> str | None:
    try:
        label = (Path(state_dir) / WORKER_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return label if LABEL_PATTERN.match(label) else None


def set_worker_account(state_dir: Path, label: str | None) -> None:
    path = Path(state_dir) / WORKER_FILE
    if label is None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return
    if not LABEL_PATTERN.match(label):
        raise ValueError(f"bad account label: {label!r}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(label + "\n", encoding="utf-8")
    os.replace(tmp, path)


class WorkerAccountMissing(RuntimeError):

    def __init__(self, label: str | None) -> None:
        super().__init__(
            tr('这是一个 worker 会话，机主现在没有给 worker 指定账号，本轮没有运行（不会改用主会话的账号）。机主用 `/account worker <标签>` 指定后重发即可。')
            if label is None else
            tr('这是一个 worker 会话，机主给 worker 指定的账号 `{label}` 的令牌文件读不到（`<claude-accounts>/{label}{TOKEN_SUFFIX}`，权限 600），本轮没有运行（不会改用主会话的账号）。补好文件，或由机主用 `/account worker <标签>` 换一个后重发。', label=label, TOKEN_SUFFIX=TOKEN_SUFFIX)
        )
        self.label = label


def resolve_worker(state_dir: Path, accounts_dir: Path) -> tuple[str, str | None]:
    label = worker_account(state_dir)
    if label is None:
        raise WorkerAccountMissing(None)
    if label == LOGIN:
        return LOGIN, None
    token = read_token(accounts_dir, label)
    if token is None:
        raise WorkerAccountMissing(label)
    return label, token


def effective_account(state_dir: Path, accounts_dir: Path) -> str:
    return resolve(state_dir, accounts_dir)[0]


def resolve(state_dir: Path, accounts_dir: Path) -> tuple[str, str | None]:
    label = active_account(state_dir)
    if label == LOGIN:
        return LOGIN, None
    token = read_token(accounts_dir, label)
    if token is None:
        log.warning("Claude account %r has no readable token file; turns will fail", label)
    return label, token
