
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def epoch_of(iso: Any) -> float | None:
    if not iso:
        return None
    try:
        stamp = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).timestamp()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")
