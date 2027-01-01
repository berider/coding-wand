
from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable

_found: dict[tuple[str, str, str], Path] = {}
_lock = threading.Lock()


def _remembered(key: tuple[str, str, str], search: Callable[[], Path | None]) -> Path | None:
    with _lock:
        hit = _found.get(key)
    if hit is not None and hit.is_file():
        return hit
    path = search()
    with _lock:
        if path is not None:
            _found[key] = path
        else:
            _found.pop(key, None)
    return path


def forget() -> None:
    with _lock:
        _found.clear()


def find_transcript(projects_dir: Path, cli_session_id: str) -> Path | None:
    def search() -> Path | None:
        matches = sorted(Path(projects_dir).glob(f"*/{cli_session_id}.jsonl"))
        return matches[0] if matches else None

    return _remembered(("claude", str(projects_dir), cli_session_id), search)


def find_codex_rollout(codex_home: Path, thread_id: str) -> Path | None:
    sessions = Path(codex_home) / "sessions"

    def search() -> Path | None:
        if not sessions.is_dir():
            return None
        matches = sorted(sessions.rglob(f"rollout-*-{thread_id}.jsonl"))
        return matches[-1] if matches else None

    return _remembered(("codex", str(codex_home), thread_id), search)


def list_codex_rollouts(codex_home: Path, limit: int = 10) -> list[Path]:
    sessions = Path(codex_home) / "sessions"
    if not sessions.is_dir():
        return []
    paths = [p for p in sessions.rglob("rollout-*.jsonl") if p.is_file()]
    paths.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return paths[:limit]


AGY_TRANSCRIPT_NAMES = ("transcript_full.jsonl", "transcript.jsonl")


def _agy_transcript_in(conversation_dir: Path) -> Path | None:
    logs = conversation_dir / ".system_generated" / "logs"
    for name in AGY_TRANSCRIPT_NAMES:
        if (logs / name).is_file():
            return logs / name
    return None


def find_agy_transcript(agy_home: Path, conversation_id: str) -> Path | None:
    conversation_dir = Path(agy_home) / "brain" / conversation_id

    def search() -> Path | None:
        return _agy_transcript_in(conversation_dir) if conversation_dir.is_dir() else None

    return _remembered(("antigravity", str(agy_home), conversation_id), search)


def list_agy_conversations(agy_home: Path, limit: int = 10) -> list[tuple[str, Path]]:
    brain = Path(agy_home) / "brain"
    if not brain.is_dir():
        return []
    found: list[tuple[str, Path]] = []
    for entry in brain.iterdir():
        if not entry.is_dir():
            continue
        path = _agy_transcript_in(entry)
        if path is not None:
            found.append((entry.name, path))
    found.sort(key=lambda item: item[1].stat().st_mtime, reverse=True)
    return found[:limit]
