#!/usr/bin/env python3
"""Does Claude Code still compact CLAUDE_COMPACT_RESERVE before its window, at no cost?

  .venv/bin/python tools/probe_context_usage.py [--claude PATH]

The Bot shows a session's context over the *usable* window — where the CLI
compacts by itself (context_view.py) — and passes `/autocompact N` as
`--autocompact N + CLAUDE_COMPACT_RESERVE` so the CLI compacts at N. Both rest
on one measured number. This asks the real CLI with the `get_context_usage`
control request (`detail: summary`), with an isolated config, a fake API key
and the Messages API served on 127.0.0.1 (probe_reminders' FakeMessages): no
credentials, no model call, nothing spent. For a 1M model and a 200k model,
without and with `/autocompact` as the Bot launches it, checks:

  1. reserve: rawMaxTokens - autoCompactThreshold == CLAUDE_COMPACT_RESERVE;
  2. autocompact: the threshold is min(N, window - reserve), i.e. where the
     Bot's display puts 100 % (context_view.usable_limit);
  3. free: answering the request made no API call at all.

Exit 1 if any check fails. Run after a CLI upgrade (docs/CLI-UPGRADE.md).
"""
from __future__ import annotations

import argparse
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from coding_wand.claude_runner import ClaudeRunner
from coding_wand.context_view import CLAUDE_COMPACT_RESERVE, usable_limit
from probe_reminders import FakeMessages

MODELS = (("claude-opus-5-5[1m]", 1_000_000), ("claude-haiku-4-5-20251001", 200_000))


class Counted(FakeMessages):

    calls = 0

    def do_POST(self) -> None:
        type(self).calls += 1
        super().do_POST()

    def do_GET(self) -> None:
        type(self).calls += 1
        super().do_GET()


def ask(runner: ClaudeRunner, cwd: str, session: str, model: str, autocompact: int | None) -> tuple[dict | None, int]:
    _label, env = runner._env_for_account()
    args = runner.build_args(cli_session_id=session, resume=True, display_name=None, model=model, autocompact=autocompact)
    process = subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, text=True, bufsize=1)
    assert process.stdin is not None and process.stdout is not None
    found: dict | None = None
    time.sleep(3)
    before = Counted.calls
    process.stdin.write(json.dumps({"type": "control_request", "request_id": "ctx-1",
                                    "request": {"subtype": "get_context_usage", "detail": "summary"}}) + "\n")
    process.stdin.flush()
    deadline = time.monotonic() + 60
    for line in process.stdout:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        response = event.get("response") if isinstance(event, dict) else None
        if event.get("type") == "control_response" and isinstance(response, dict) and response.get("request_id") == "ctx-1":
            found = response
            break
        if time.monotonic() > deadline:
            break
    calls = Counted.calls - before
    process.stdin.close()
    try:
        process.wait(30)
    except subprocess.TimeoutExpired:
        process.kill()
    return found, calls


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--claude", default=os.path.realpath(os.path.expanduser("~/.local/bin/claude")))
    args = parser.parse_args()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Counted)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = Path(tempfile.mkdtemp(prefix="zcb-context-usage-"))
    config, work = root / "cfg", root / "work"
    for path in (config, work, root / "home", root / "logs"):
        path.mkdir()
    runner = ClaudeRunner(
        claude_bin=args.claude, projects_dir=config / "projects", logs_dir=root / "logs",
        allowed_dirs=(str(work),), allowed_tools=("Bash",), permission_mode="acceptEdits",
        setting_sources="", idle_timeout=60, total_timeout=600,
        base_env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(root / "home")},
    )
    plain_env = runner.build_env
    runner.build_env = lambda: {**plain_env(), "CLAUDE_CONFIG_DIR": str(config),
                                "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}",
                                "ANTHROPIC_API_KEY": "sk-ant-fake-local-probe",
                                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
    failures: list[str] = []

    def check(ok: bool, what: str) -> None:
        print(("OK   " if ok else "FAIL ") + what)
        if not ok:
            failures.append(what)

    FakeMessages.input_tokens = 50_000
    for number, (model, window) in enumerate(MODELS):
        session = f"00000000-0000-4000-8000-{801 + number:012d}"
        first = runner.run_turn(turn_id=f"ctx-{number}", cwd=str(work), prompt="say ok", model=model, cli_session_id=session)
        check(first.status == "done", f"{model}: a first turn ran")
        for setting in (None, 400_000, 1_000_000):
            answer, calls = ask(runner, str(work), session, model, setting)
            body = (answer or {}).get("response") if (answer or {}).get("subtype") == "success" else None
            label = f"{model}, /autocompact {setting or 'unset'}"
            if not isinstance(body, dict):
                check(False, f"{label}: get_context_usage answered ({answer})")
                continue
            raw, threshold = body.get("rawMaxTokens"), body.get("autoCompactThreshold")
            if setting is None:
                check(raw == window and isinstance(threshold, int) and raw - threshold == CLAUDE_COMPACT_RESERVE,
                      f"{label}: reserve {raw} - {threshold} == {CLAUDE_COMPACT_RESERVE}")
            expected, _origin = usable_limit("claude", window, setting)
            check(threshold == expected, f"{label}: compacts at {threshold}, the display's 100 % is {expected}")
            check(calls == 0, f"{label}: no API call ({calls})")
    FakeMessages.input_tokens = 10

    server.shutdown()
    print(f"{len(failures)} failure(s); work dir {root}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
