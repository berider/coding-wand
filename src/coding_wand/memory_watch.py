
from __future__ import annotations

import re
from pathlib import Path

OOM_KILL = re.compile(r"oom-kill:.*task_memcg=([^,]*),task=(.*),pid=(\d+),uid=\d+")
KILLED = re.compile(r"Killed process (\d+) \(.*\)(?:.*?anon-rss:(\d+)kB)?")


def own_cgroup(proc: Path = Path("/proc"), mount: Path = Path("/sys/fs/cgroup")) -> tuple[str, Path] | None:
    try:
        lines = (proc / "self" / "cgroup").read_text(encoding="ascii", errors="replace").splitlines()
    except OSError:
        return None
    for line in lines:
        if not line.startswith("0::"):
            continue
        name = line[3:].strip()
        events = mount / name.lstrip("/") / "memory.events"
        return (name, events) if name.endswith(".service") and events.is_file() else None
    return None


def oom_kills(events: Path) -> int | None:
    try:
        text = events.read_text(encoding="ascii", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        words = line.split()
        if len(words) == 2 and words[0] == "oom_kill" and words[1].isdigit():
            return int(words[1])
    return None


def killed(journal: str, cgroup: str) -> list[tuple[int, str, int | None]]:
    sizes = {int(match.group(1)): int(match.group(2)) * 1024 for match in KILLED.finditer(journal) if match.group(2)}
    return [(int(match.group(3)), match.group(2), sizes.get(int(match.group(3))))
            for match in OOM_KILL.finditer(journal) if match.group(1) == cgroup]
