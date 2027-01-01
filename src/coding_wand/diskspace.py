from __future__ import annotations

import errno
import shutil
import sqlite3
from pathlib import Path

from .i18n import tr

LOW_FREE_BYTES = 2 * 1024 ** 3
NOTICE_INTERVAL_SECONDS = 3600.0
WATCH_PATH: Path | None = None


def free_bytes(path: Path | None = None) -> int | None:
    target = path or WATCH_PATH
    if target is None:
        return None
    try:
        return shutil.disk_usage(str(target)).free
    except OSError:
        return None


def gb_text(count: int) -> str:
    return f"{count / 1024 ** 3:.1f} GB"


def warning(path: Path | None = None) -> str | None:
    free = free_bytes(path)
    if free is None or free >= LOW_FREE_BYTES:
        return None
    return tr('磁盘剩 {free}', free=gb_text(free))


def status_line(path: Path | None = None) -> str | None:
    free = free_bytes(path)
    if free is None:
        return None
    line = tr('磁盘：剩 {free}', free=gb_text(free))
    return f"⚠️ {line}" if free < LOW_FREE_BYTES else line


def is_disk_full(exc: BaseException) -> bool:
    if isinstance(exc, sqlite3.OperationalError):
        return "disk is full" in str(exc).lower()
    if isinstance(exc, OSError):
        return exc.errno == errno.ENOSPC
    return False


def full_notice(path: Path | None = None) -> str:
    free = free_bytes(path)
    left = tr('（剩 {free}）', free=gb_text(free)) if free is not None else ""
    return tr('⚠️ 磁盘满了{left}，我收不进消息、开不了任务；清出空间后自动恢复。', left=left)


def recovered_notice(path: Path | None = None) -> str:
    free = free_bytes(path)
    left = tr('（剩 {free}）', free=gb_text(free)) if free is not None else ""
    return tr('✅ 磁盘有空间了{left}，恢复正常。', left=left)
