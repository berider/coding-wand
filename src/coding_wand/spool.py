
from __future__ import annotations

import os
import stat
import sys
import time
from pathlib import Path


def folders(root: Path) -> list[Path]:
    try:
        with os.scandir(root) as entries:
            return [Path(entry.path) for entry in entries if entry.is_dir(follow_symlinks=False)]
    except OSError:
        return []


def waiting(root: Path, suffix: str) -> list[Path]:
    return sorted((path for folder in folders(root) for path in folder.glob(f"*{suffix}")), key=lambda path: path.name)


def plain(path: Path) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def read(path: Path, limit: int) -> bytes | None:
    try:
        handle = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    except OSError:
        return None
    try:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            return None
        data = os.read(handle, limit + 1)
    except OSError:
        return None
    finally:
        os.close(handle)
    return data if len(data) <= limit else None


def drop(path: Path) -> bool:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        try:
            path.rmdir()
        except OSError:
            return False
    return True


def sweep(root: Path, suffixes: tuple[str, ...], seconds: float, *, now: float | None = None) -> int:
    cutoff = (time.time() if now is None else now) - seconds
    removed = 0
    for folder in folders(root):
        try:
            with os.scandir(folder) as entries:
                stale = [Path(entry.path) for entry in entries
                         if os.path.splitext(entry.name)[1] in suffixes
                         and entry.stat(follow_symlinks=False).st_mtime < cutoff]
        except OSError:
            continue
        removed += sum(drop(path) for path in stale)
    return removed


PYTHON_ENV = "ZCB_PYTHON"
COMMANDS_ENV = "ZCB_COMMANDS_DIR"


def wrapper_env(*, windows: bool = os.name == "nt", python: str = sys.executable) -> dict[str, str]:
    if not windows:
        return {}
    return {PYTHON_ENV: python, COMMANDS_ENV: str(Path(__file__).resolve().parent)}


def _called(command: str, former: bool) -> str:
    return f"-X called={command} " if former else ""


def cmd_wrapper(command: str, module: str, *, former: bool = False) -> str:
    lines = (
        f"@if not defined {PYTHON_ENV} goto missing",
        f'@"%{PYTHON_ENV}%" -X utf8 {_called(command, former)}-I "%{COMMANDS_ENV}%\\{module}" %*',
        "@exit /b %ERRORLEVEL%",
        ":missing",
        f"@echo {command}: only in a task the Bot runs ^({PYTHON_ENV} is not set^). 1>&2",
        "@exit /b 2",
    )
    return "\r\n".join(lines) + "\r\n"


def _put(path: Path, text: str, mode: int) -> None:
    if path.is_file() and path.read_bytes() == text.encode("ascii" if path.suffix == ".cmd" else "utf-8"):
        return
    partial = path.parent / f".{path.name}.tmp"
    partial.write_bytes(text.encode("ascii" if path.suffix == ".cmd" else "utf-8"))
    partial.chmod(mode)
    os.replace(partial, path)


def install(bin_dir: Path, command: str, script: Path, *, former: str | None = None, python: str = sys.executable,
            windows: bool = os.name == "nt") -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    utf8 = "-X utf8 " if windows else ""
    for name in (command, former):
        if name is None:
            continue
        called = _called(name, name == former)
        _put(bin_dir / name, f'#!/bin/sh\nexec "{python}" {utf8}{called}-I "{script.resolve()}" "$@"\n', 0o755)
        if windows:
            _put(bin_dir / f"{name}.cmd", cmd_wrapper(name, script.name, former=name == former), 0o755)
    return bin_dir / command
