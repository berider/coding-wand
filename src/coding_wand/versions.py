from __future__ import annotations
from .i18n import N_, tr

import json
import logging
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Mapping, NamedTuple

log = logging.getLogger(__name__)

SNAPSHOT_NAME = "cli-versions.json"
PROBE_TIMEOUT = 15.0
AGY_NO_AUTO_UPDATE = {"AGY_CLI_DISABLE_AUTO_UPDATE": "true"}
CLAUDE_NO_AUTO_UPDATE = {"DISABLE_AUTOUPDATER": "1"}


class VersionChange(NamedTuple):
    name: str
    before: str | None
    after: str | None


def build_of(binary: str | Path | None) -> str | None:
    if not binary:
        return None
    found = shutil.which(str(binary)) or str(binary)
    try:
        real = os.path.realpath(found)
        info = os.stat(real)
    except OSError:
        return None
    return f"{real}|{info.st_size}|{info.st_mtime_ns}"


def build_label(build: str) -> str:
    path = build.split("|", 1)[0]
    found = re.findall(r"\d+\.\d+\.\d+", path)
    return found[-1] if found else Path(path).name


IDE_BUNDLED = {
    "openai.chatgpt": (N_("Codex（VS Code 扩展内置）"), ("bin/*/codex",)),
    "anthropic.claude-code": (N_("Claude Code（VS Code 扩展内置）"), ("resources/native-binary/claude",)),
}


def ide_bundled_binaries(vscode_dir: Path | None = None) -> dict[str, str]:
    base = Path(vscode_dir) if vscode_dir else Path.home() / ".vscode-server"
    try:
        entries = json.loads((base / "extensions" / "extensions.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    found: dict[str, str] = {}
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        ident = (entry.get("identifier") or {}).get("id")
        if ident not in IDE_BUNDLED:
            continue
        location = entry.get("location") if isinstance(entry.get("location"), dict) else {}
        root = location.get("fsPath") or location.get("path")
        if not root and isinstance(entry.get("relativeLocation"), str):
            root = str(base / "extensions" / entry["relativeLocation"])
        if not root:
            continue
        label, patterns = IDE_BUNDLED[ident]
        for pattern in patterns:
            candidates = sorted(Path(root).glob(pattern))
            if candidates:
                found[label] = str(candidates[0])
                break
    return found


def probe(binary: str | None, timeout: float = PROBE_TIMEOUT) -> str | None:
    if not binary:
        return None
    try:
        result = subprocess.run(
            [binary, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, check=False, env={**os.environ, **AGY_NO_AUTO_UPDATE},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("could not ask %s for its version: %s", binary, exc)
        return None
    line = (result.stdout or result.stderr or "").strip().splitlines()
    if not line or result.returncode != 0:
        log.warning("%s --version exited %s: %r", binary, result.returncode, line[:1])
        return None
    return line[0].strip()


def read_snapshot(path: Path) -> dict[str, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    versions = data.get("versions") if isinstance(data, dict) else None
    if not isinstance(versions, dict):
        return {}
    return {str(k): str(v) for k, v in versions.items() if isinstance(v, str)}


def write_snapshot(path: Path, versions: Mapping[str, str]) -> None:
    payload: dict[str, Any] = {
        "versions": {k: v for k, v in versions.items()},
        "observed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def compare(previous: Mapping[str, str], current: Mapping[str, str | None]) -> list[VersionChange]:
    changes: list[VersionChange] = []
    for name, before in sorted(previous.items()):
        after = current.get(name)
        if after is not None and after != before:
            changes.append(VersionChange(name, before, after))
    return changes


def format_notice(changes: list[VersionChange], current: Mapping[str, str | None]) -> str:
    lines = [tr("⚠️ 后端 CLI 版本变了，行为可能跟着变：")]
    for change in changes:
        lines.append(tr('- {name}：`{before}` → `{after}`', name=tr(change.name), before=change.before, after=change.after))
    others = [f"{tr(name)} `{version}`" for name, version in sorted(current.items()) if version and not any(c.name == name for c in changes)]
    if others:
        lines.append(tr("未变：") + tr("、").join(others))
    lines.append(
        tr("建议跑一遍离线测试（`PYTHONPATH=src .venv/bin/python -m unittest discover -s tests`），"
        "如果测试挂了，先别把新版当可用。")
    )
    return "\n".join(lines)


def check(state_dir: Path, binaries: Mapping[str, str | None]) -> tuple[list[VersionChange], dict[str, str]]:
    path = Path(state_dir) / SNAPSHOT_NAME
    current = {name: probe(binary) for name, binary in binaries.items()}
    answered = {name: version for name, version in current.items() if version}
    previous = read_snapshot(path)
    changes = compare(previous, current)
    if answered and answered != previous:
        write_snapshot(path, {**previous, **answered})
    for name, version in sorted(answered.items()):
        log.info("%s version: %s", name, version)
    return changes, answered
