#!/usr/bin/env python3
"""Check the CLIs the Bot is about to run against what the Bot's code uses.

  .venv/bin/python tools/audit_cli.py [--claude PATH] [--codex PATH] [--agy PATH]

Claude: every `--flag` literal in claude_runner.py must appear in `claude --help`.
Codex: every `x/y` method literal in codex_runner.py must appear in the JSON
schema the binary itself generates (`app-server generate-json-schema
--experimental`), and `excludeTurns` must still be a resume parameter; its
app-server must still start with the `-c` overrides the runner passes (each
Codex call under a temporary CODEX_HOME), and its catalogue's model ids are
printed.
Antigravity: every `--flag` literal in antigravity_runner.py must appear in
`agy --help`, and the subcommands the Bot runs (`models`, `update`) must still
be listed there. `agy` is skipped when it is not installed (it is optional).
Offline, no model call, no credentials. Exit 1 on anything missing. Run it
before switching the Bot to a new CLI (docs/CLI-UPGRADE.md).
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "coding_wand"


NOT_CLAUDE_FLAGS = {"--quiet", "--silent"}


def claude_flags_used() -> set[str]:
    return set(re.findall(r'"(--[a-z][a-z-]*)"', (SRC / "claude_runner.py").read_text(encoding="utf-8"))) - NOT_CLAUDE_FLAGS


def codex_methods_used() -> set[str]:
    found = set(re.findall(r'"([a-zA-Z]+/[a-zA-Z][a-zA-Z/]*)"', (SRC / "codex_runner.py").read_text(encoding="utf-8")))
    return {m for m in found if not m.startswith("/")}


HIDDEN_CLAUDE_FLAGS = {"--resume-session-at"}


def audit_claude(binary: str) -> list[str]:
    help_text = subprocess.run([binary, "--help"], capture_output=True, text=True, timeout=60).stdout
    offered = set(re.findall(r"(--[a-z][a-z-]*)", help_text))
    missing = [flag for flag in claude_flags_used() if flag not in offered]
    if any(flag in HIDDEN_CLAUDE_FLAGS for flag in missing):
        content = Path(os.path.realpath(binary)).read_bytes()
        missing = [flag for flag in missing if flag not in HIDDEN_CLAUDE_FLAGS or flag.encode() + b" <" not in content]
    return sorted(missing)


def agy_flags_used() -> set[str]:
    return set(re.findall(r'"(--[a-z][a-z-]*)"', (SRC / "antigravity_runner.py").read_text(encoding="utf-8")))


AGY_SUBCOMMANDS = ("models", "update", "acp")


def audit_agy(binary: str) -> list[str]:
    env = {**os.environ, "AGY_CLI_DISABLE_AUTO_UPDATE": "true"}
    shown = subprocess.run([binary, "--help"], capture_output=True, text=True, timeout=60, env=env)
    help_text = shown.stdout + shown.stderr
    acp = subprocess.run([binary, "acp", "--help"], capture_output=True, text=True, timeout=60, env=env)
    offered = set(re.findall(r"(--[a-z][a-z-]*)", help_text + acp.stdout + acp.stderr))
    missing = sorted(flag for flag in agy_flags_used() if flag not in offered)
    missing += [f"subcommand {name}" for name in AGY_SUBCOMMANDS if not re.search(rf"^\s*{name}\b", help_text, re.M)]
    return missing


def audit_codex(binary: str) -> list[str]:
    with tempfile.TemporaryDirectory(prefix="zcb-schema-") as out, tempfile.TemporaryDirectory(prefix="zcb-audit-") as scratch:
        home = Path(scratch) / "codex-home"
        home.mkdir()
        subprocess.run(
            [binary, "app-server", "generate-json-schema", "--out", out, "--experimental"],
            capture_output=True, text=True, timeout=120, check=True, env={**os.environ, "CODEX_HOME": str(home)},
        )
        blob = "\n".join(p.read_text(encoding="utf-8") for p in Path(out).glob("*.json"))
        missing = sorted(m for m in codex_methods_used() if f'"{m}"' not in blob)
        if "excludeTurns" not in blob:
            missing.append("thread/resume.excludeTurns")
        if "beforeTurnId" not in blob:
            missing.append("thread/fork.beforeTurnId")
        missing += audit_codex_overrides(binary, home, Path(scratch))
    return missing


AUTOCOMPACT_SAMPLE = 400_000


def audit_codex_overrides(binary: str, home: Path, scratch: Path) -> list[str]:
    sys.path.insert(0, str(SRC.parent))
    from coding_wand.codex_runner import CodexRunner

    key = scratch / "extra-mcp-key"
    key.write_text("not-a-key\n", encoding="utf-8")

    def runner(with_key: bool) -> CodexRunner:
        return CodexRunner(codex_bin=binary, codex_home=home, logs_dir=scratch,
                           base_env={**os.environ, "CODEX_HOME": str(home)}, extra_mcp_key=key if with_key else None)

    failed, models = _start_app_server(runner(True), home, AUTOCOMPACT_SAMPLE)
    if failed is None:
        print("Codex catalogue (no login): " + (", ".join(models) if isinstance(models, list) else f"unavailable ({models})"))
        return []
    alone = [_start_app_server(runner(True), home, None)[0], _start_app_server(runner(False), home, AUTOCOMPACT_SAMPLE)[0]]
    return [entry for entry in alone if entry] or [failed]


def _start_app_server(runner, home: Path, autocompact: int | None) -> tuple[str | None, list[str] | str]:
    from coding_wand.codex_runner import RpcError
    from coding_wand.model_catalog import parse_codex_models

    server = runner._spawn(str(home), autocompact=autocompact)
    args = list(server.process.args)
    keys = ", ".join(args[i + 1].split("=", 1)[0] for i, arg in enumerate(args[:-1]) if arg == "-c")
    try:
        try:
            server.initialize()
        except RpcError as exc:
            try:
                server.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            for _ in range(20):
                if server.stderr_tail:
                    break
                time.sleep(0.05)
            said = next((line.strip() for line in server.stderr_tail if line.strip()), "") or str(exc)
            return f"app-server -c {keys or '(none)'}: {said}", ""
        ids: list[str] = []
        cursor = None
        try:
            while True:
                params = {"includeHidden": False, **({"cursor": cursor} if cursor else {})}
                result = server.request("model/list", params)
                data = result.get("data")
                ids += [entry.value for entry in parse_codex_models(data if isinstance(data, list) else ())]
                cursor = result.get("nextCursor")
                if not isinstance(cursor, str) or not cursor:
                    return None, ids
        except RpcError as exc:
            return None, str(exc)
    finally:
        server.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--claude", default=str(Path.home() / ".local/bin/claude"))
    parser.add_argument("--codex", default=str(Path.home() / ".local/bin/codex"))
    parser.add_argument("--agy", default=str(Path.home() / ".local/bin/agy"))
    args = parser.parse_args()
    status = 0
    verdicts: list[str] = []
    try:
        for name, binary, audit, used_fn in (
            ("Claude", args.claude, audit_claude, claude_flags_used),
            ("Codex", args.codex, audit_codex, codex_methods_used),
            ("Antigravity", args.agy, audit_agy, agy_flags_used),
        ):
            if not os.access(binary, os.X_OK):
                verdicts.append(f"{name}: not installed, skipped")
                continue
            env = {**os.environ, "AGY_CLI_DISABLE_AUTO_UPDATE": "true"}
            version = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=60, env=env).stdout.strip()
            missing = audit(binary)
            used = len(used_fn())
            verdicts.append(f"{name} {version}: {used} used, {len(missing)} missing" + (f" -> {missing}" if missing else ""))
            status |= 1 if missing else 0
    finally:
        print("\n".join(verdicts), flush=True)
    return status


if __name__ == "__main__":
    sys.exit(main())
