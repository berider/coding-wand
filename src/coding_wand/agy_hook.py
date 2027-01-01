
from __future__ import annotations

import errno
import json
import logging
import os
import shlex
import shutil
import socket
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

SOCKET_ENV = "ZCB_AGY_HOOK_SOCKET"
SIDE_QUESTION_ENV = "ZCB_AGY_SIDE_QUESTION"
SIDE_QUESTION_DENIED = ("This is a one-off side question: answer only from the conversation excerpt you were given. "
                        "No tool may run here; do not retry.")
GROUP = "coding-wand"
LOCK_WAIT_SECONDS = 5.0
REPLY_WAIT_SECONDS = 30 * 60 + 60
FALLBACK: dict[str, Any] = {"decision": "allow"}
MAX_REQUEST_BYTES = 32 << 20
MAX_REPLY_BYTES = 32 << 20


def socket_path(argv: list[str]) -> str | None:
    named = os.environ.get(SOCKET_ENV, "").strip()
    if named:
        return named
    return argv[0].strip() if argv and argv[0].strip() else None


def ask(path: str, request: str, timeout: float = REPLY_WAIT_SECONDS) -> dict[str, Any]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(10.0)
        connection.connect(path)
        connection.sendall(request.rstrip("\n").encode("utf-8") + b"\n")
        connection.settimeout(timeout)
        chunks: list[bytes] = []
        size = 0
        while True:
            chunk = connection.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
            if b"\n" in chunk or size > MAX_REPLY_BYTES:
                break
    reply = json.loads(b"".join(chunks).split(b"\n", 1)[0].decode("utf-8"))
    if not isinstance(reply, dict) or not isinstance(reply.get("decision"), str):
        raise ValueError("reply is not a decision")
    return reply


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    request = sys.stdin.read()
    path = socket_path(argv)
    reply = FALLBACK
    if os.environ.get(SIDE_QUESTION_ENV):
        reply = {"decision": "deny", "reason": SIDE_QUESTION_DENIED}
    elif path is None:
        print("coding-wand hook: no socket named; leaving the decision to agy", file=sys.stderr)
    else:
        try:
            reply = ask(path, request)
        except Exception as exc:
            print(f"coding-wand hook: {type(exc).__name__}: {exc}; leaving the decision to agy", file=sys.stderr)
    sys.stdout.write(json.dumps(reply, ensure_ascii=False))
    sys.stdout.flush()
    return 0


def group_name(socket_file: Path | str) -> str:
    import hashlib
    return f"{GROUP}-{hashlib.sha256(os.fsencode(os.path.realpath(socket_file))).hexdigest()[:8]}"


def hooks_entry(python: str, socket_file: Path) -> dict[str, Any]:
    command = " ".join(shlex.quote(str(part)) for part in (python, Path(__file__).resolve(), socket_file))
    return {group_name(socket_file): {"enabled": True, "PreToolUse": [
        {"matcher": "*", "hooks": [{"type": "command", "command": command, "timeout": REPLY_WAIT_SECONDS + 60}]},
    ]}}


def _commands(group: Any) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for matchers in group.values() if isinstance(group, dict) else ():
        for matcher in matchers if isinstance(matchers, list) else ():
            hooks = matcher.get("hooks") if isinstance(matcher, dict) else None
            for hook in hooks if isinstance(hooks, list) else ():
                command = hook.get("command") if isinstance(hook, dict) else None
                try:
                    words = shlex.split(command) if isinstance(command, str) else []
                except ValueError:
                    continue
                if len(words) >= 2 and Path(words[-2]).name == Path(__file__).name:
                    found.append((words[-2], words[-1]))
    return found


def _sockets(group: Any) -> set[str]:
    return {os.path.realpath(socket_file) for _script, socket_file in _commands(group)}


def _without_legacy(groups: dict[str, Any], sockets: set[str]) -> dict[str, Any]:
    if GROUP in groups and sockets & _sockets(groups[GROUP]):
        return {name: group for name, group in groups.items() if name != GROUP}
    return groups


def _without_retired(groups: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    written = {socket_file for group in entry.values() for _script, socket_file in _commands(group)}

    def retired(name: str, group: Any) -> bool:
        if name in entry or not (name == GROUP or name.startswith(GROUP + "-")):
            return False
        return any(socket_file in written or not os.path.exists(script) for script, socket_file in _commands(group))

    return {name: group for name, group in groups.items() if not retired(name, group)}


def install_hook(hooks_json: Path, entry: dict[str, Any], *, repair: bool = True) -> bool:
    hooks_json = Path(hooks_json)
    own = set().union(*(_sockets(group) for group in entry.values()))

    def merged(groups: dict[str, Any] | None) -> dict[str, Any]:
        return _without_retired(_without_legacy({**(groups or {}), **entry}, own), entry)

    def leave(problem: str) -> bool:
        log.warning("hooks.json %s %s as a turn starts; left as it is, this instance's group is not checked "
                    "(it is written again when the Bot starts)", hooks_json, problem)
        return False
    current, _raw, problem = _read(hooks_json)
    if problem and not repair:
        return leave(problem)
    if current is not None and merged(current) == current:
        return False
    hooks_json.parent.mkdir(parents=True, exist_ok=True)
    with _Exclusive(hooks_json.parent):
        current, raw, problem = _read(hooks_json)
        if problem and not repair:
            return leave(problem)
        if problem:
            backup = _back_up(hooks_json)
            log.warning("hooks.json %s %s; its content is kept at %s and our group alone is written",
                        hooks_json, problem, backup or "(no backup could be made)")
        if current == merged(current) and raw.strip():
            return False
        _write(hooks_json, merged(current))
    return True


def remove_hook(hooks_json: Path, socket_file: Path) -> bool:
    hooks_json = Path(hooks_json)
    if not hooks_json.parent.is_dir():
        return False
    with _Exclusive(hooks_json.parent):
        current, _raw, _problem = _read(hooks_json)
        if current is None:
            return False
        kept = _without_legacy({name: group for name, group in current.items() if name != group_name(socket_file)},
                               {os.path.realpath(socket_file)})
        if kept == current:
            return False
        _write(hooks_json, kept)
    return True


def _read(hooks_json: Path) -> tuple[dict[str, Any] | None, str, str | None]:
    try:
        raw = hooks_json.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, "", None
    except (OSError, UnicodeDecodeError) as exc:
        return None, "", f"cannot be read ({exc})"
    if not raw.strip():
        return None, raw, None
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        return None, raw, f"is not JSON ({exc})"
    if isinstance(parsed, dict):
        return parsed, raw, None
    return None, raw, "is not an object"


def _write(hooks_json: Path, groups: dict[str, Any]) -> None:
    fd, temporary = tempfile.mkstemp(prefix=".hooks-", suffix=".json", dir=str(hooks_json.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(groups, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temporary, hooks_json)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


class _Exclusive:

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.descriptor: int | None = None

    def __enter__(self) -> None:
        try:
            import fcntl
            self.descriptor = os.open(self.directory, os.O_RDONLY)
        except (ImportError, OSError):
            return
        deadline = time.monotonic() + LOCK_WAIT_SECONDS
        while True:
            try:
                fcntl.flock(self.descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except OSError as exc:
                if exc.errno not in (errno.EAGAIN, errno.EACCES) or time.monotonic() >= deadline:
                    return
                time.sleep(0.05)

    def __exit__(self, *_exc: Any) -> None:
        if self.descriptor is not None:
            os.close(self.descriptor)
            self.descriptor = None


def _back_up(hooks_json: Path) -> Path | None:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = hooks_json.with_name(f"{hooks_json.name}.bak-{stamp}")
    for attempt in range(1, 100):
        if not backup.exists():
            break
        backup = hooks_json.with_name(f"{hooks_json.name}.bak-{stamp}-{attempt}")
    try:
        shutil.copy2(hooks_json, backup)
    except OSError as exc:
        log.warning("hooks.json %s could not be backed up: %s", hooks_json, exc)
        return None
    return backup


if __name__ == "__main__":
    raise SystemExit(main())
