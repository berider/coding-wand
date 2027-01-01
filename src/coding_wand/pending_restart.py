
from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

FILENAME = "restart-pending.json"
IDLE_SECONDS = 60


def path_for(state_dir: Path) -> Path:
    return Path(state_dir) / FILENAME


def arm(state_dir: Path, *, reason: str, stream_id: int | None = None, topic: str = "") -> None:
    payload = {
        "reason": reason[:500],
        "stream_id": stream_id,
        "topic": topic[:200],
        "armed_at": time.time(),
    }
    _write(state_dir, payload)


def _write(state_dir: Path, payload: dict[str, Any]) -> None:
    marker = path_for(state_dir)
    marker.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=str(marker.parent), prefix=FILENAME, suffix=".part")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False)
        os.replace(temporary, marker)
    except OSError:
        Path(temporary).unlink(missing_ok=True)
        raise


def read(state_dir: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path_for(state_dir).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        log.warning("ignoring an unreadable restart marker: %s", exc)
        return None
    return payload if isinstance(payload, dict) else None


def mark_fired(state_dir: Path) -> None:
    marker = read(state_dir) or {}
    marker["fired_at"] = time.time()
    _write(state_dir, marker)


def clear(state_dir: Path) -> bool:
    try:
        path_for(state_dir).unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        log.warning("could not clear the restart marker: %s", exc)
        return False
