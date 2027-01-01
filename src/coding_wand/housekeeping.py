from __future__ import annotations

import logging
import os
import time
from pathlib import Path

log = logging.getLogger(__name__)

TURN_LOGS: Path | None = None
TURN_LOG_DAYS: int = 30
SEND_ROOT: Path | None = None
SEND_DAYS: int = 3
INTERVAL_SECONDS = 24 * 3600.0
_last_run: float | None = None


def prune_turn_logs(logs_dir: Path, days: int, *, now: float | None = None) -> tuple[int, int]:
    if days <= 0 or not logs_dir.is_dir():
        return 0, 0
    cutoff = (time.time() if now is None else now) - days * 86400
    count = size = 0
    for entry in os.scandir(logs_dir):
        try:
            if not entry.is_file(follow_symlinks=False):
                continue
            stat = entry.stat(follow_symlinks=False)
            if stat.st_mtime >= cutoff:
                continue
            os.unlink(entry.path)
        except OSError:
            continue
        count += 1
        size += stat.st_size
    return count, size


def due(*, clock: float | None = None) -> tuple[int, int] | None:
    global _last_run
    if TURN_LOGS is None:
        return None
    moment = time.monotonic() if clock is None else clock
    if _last_run is not None and moment - _last_run < INTERVAL_SECONDS:
        return None
    _last_run = moment
    removed, size = prune_turn_logs(TURN_LOGS, TURN_LOG_DAYS)
    if removed:
        log.info("turn logs: %d file(s) older than %d days removed (%.0f MB)", removed, TURN_LOG_DAYS, size / 1048576)
    if SEND_ROOT is not None:
        from . import send_spool
        sent = send_spool.prune(SEND_ROOT, SEND_DAYS)
        if sent:
            log.info("agent-send: %d sent snapshot(s) older than %d days removed", sent, SEND_DAYS)
    return removed, size
