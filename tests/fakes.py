
from __future__ import annotations

import hashlib
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


WRAPPERS = HERE / ".fake-bin" / hashlib.sha256(os.fsencode(sys.executable)).hexdigest()[:12]


def fake_bin(script: str) -> str:
    path = HERE / script
    if os.name != "nt":
        return _sh_wrapper(path)
    shim = path.with_suffix(".cmd")
    shim.write_text(f'@echo off\r\n"{sys.executable}" -X utf8 "{path}" %*\r\n', encoding="oem", newline="")
    return str(shim)


def _sh_wrapper(script: Path) -> str:
    WRAPPERS.mkdir(parents=True, exist_ok=True)
    target = WRAPPERS / script.stem
    text = f"#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(script))} \"$@\"\n"
    try:
        if target.read_text(encoding="utf-8") == text and os.access(target, os.X_OK):
            return str(target)
    except OSError:
        pass
    partial = WRAPPERS / f".{script.stem}.{os.getpid()}.tmp"
    partial.write_text(text, encoding="utf-8")
    partial.chmod(0o755)
    os.replace(partial, target)
    return str(target)


def alive(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        if os.name == "nt" or Path("/proc/self/stat").exists():
            return False
        return _alive_without_proc(pid)
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


def _alive_without_proc(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    try:
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True,
                               timeout=5, check=False).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return True
    return bool(state) and not state.startswith("Z")


def gone_within(pid: int, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    return not alive(pid)


def hold_pipes() -> None:
    target = os.environ.get("FAKE_PIPE_HOLDER")
    if not target:
        return
    if os.environ.get("FAKE_PIPE_HOLDER_WRITES"):
        args = [sys.executable, "-c", "import time\nfor i in range(150):\n    print('leftover', i, flush=True)\n    time.sleep(0.2)"]
    else:
        args = ["sleep", "30"]
    holder = subprocess.Popen(args, stdin=subprocess.DEVNULL, start_new_session=True)
    with open(target, "a", encoding="utf-8") as pids:
        pids.write(f"{holder.pid}\n")
