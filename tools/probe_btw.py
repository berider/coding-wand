#!/usr/bin/env python3
"""Does `/btw` (the `side_question` control request) work on the real Claude Code, at no cost?

  .venv/bin/python tools/probe_btw.py [--claude PATH]

The Bot's own ClaudeRunner against the real CLI, with an isolated config, a
fake API key and the Messages API served on 127.0.0.1 (probe_reminders'
FakeMessages): no credentials, no model call, nothing spent. Checks:

  1. idle: a process started only for the question answers it and exits; the
     session file gains no user or assistant record, only the CLI's own
     bookkeeping; the request has the turn's system prompt and tools, so it
     reads the same cache;
  2. running: asked while a `sleep` runs, the answer comes within seconds, the
     sleep is not cut short and the turn finishes as usual.

Exit 1 if any check fails. Run after a CLI upgrade (docs/CLI-UPGRADE.md).
"""
from __future__ import annotations

import argparse
import http.server
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from coding_wand.claude_runner import ClaudeRunner
from probe_reminders import FakeMessages


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--claude", default=os.path.realpath(os.path.expanduser("~/.local/bin/claude")))
    args = parser.parse_args()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeMessages)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = Path(tempfile.mkdtemp(prefix="zcb-btw-"))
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
    session = "00000000-0000-4000-8000-000000000701"
    model = "claude-opus-5-5"

    def check(ok: bool, what: str) -> None:
        print(("OK   " if ok else "FAIL ") + what)
        if not ok:
            failures.append(what)

    FakeMessages.requests.clear()
    first = runner.run_turn(turn_id="btw-1", cwd=str(work), prompt="remember PELICAN", model=model, cli_session_id=session)
    check(first.status == "done", "setup: a first turn ran")
    turn_request = next((body for body in FakeMessages.requests if body.get("messages")), {})
    transcript = runner.transcript_path(session)
    before = transcript.read_text(encoding="utf-8") if transcript else ""

    FakeMessages.requests.clear()
    started = time.monotonic()
    answer = runner.side_question(question="BTW-4714 which word?", cli_session_id=session, cwd=str(work), model=model)
    check(answer.text == "ok" and answer.error is None, f"idle: answered ({answer}) in {time.monotonic() - started:.1f} s")
    added = transcript.read_text(encoding="utf-8")[len(before):] if transcript else ""
    kinds = sorted({json.loads(line).get("type") for line in added.splitlines() if line.strip()})
    check(not {"user", "assistant"} & set(kinds) and "BTW-4714" not in added, f"idle: the session gained only {kinds}")
    side_request = next((body for body in FakeMessages.requests if "BTW-4714" in json.dumps(body.get("messages"))), {})
    check(bool(side_request), "idle: the question went out")
    same = {field: side_request.get(field) == turn_request.get(field) for field in ("system", "tools", "model")}
    check(all(same.values()), f"idle: same system prompt, tools and model as the turn {same}")

    marker = work / "after-sleep"
    holder: list = []
    script = "SCRIPT=" + json.dumps([["Bash", {"command": f"sleep 6 && touch {marker}", "description": "wait"}]])
    thread = threading.Thread(target=lambda: holder.append(runner.run_turn(
        turn_id="btw-2", cwd=str(work), prompt=script, model=model, cli_session_id=session)))
    thread.start()
    raw = root / "logs" / "btw-2.jsonl"
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline and not (raw.exists() and '"tool_use"' in raw.read_text(encoding="utf-8")):
        time.sleep(0.05)
    time.sleep(1.0)
    started = time.monotonic()
    answer = runner.side_question(question="BTW-4715 how far?", cli_session_id=session, cwd=str(work),
                                  turn_id="btw-2", model=model)
    took = time.monotonic() - started
    check(answer.text == "ok" and took < 4, f"running: answered in {took:.1f} s while the sleep ran ({answer})")
    check(runner.is_active("btw-2"), "running: the turn was still going when the answer came")
    thread.join(60)
    result = holder[0] if holder else None
    check(result is not None and result.status == "done" and marker.exists(),
          f"running: the turn finished as usual ({result and result.status}, sleep ran to its end: {marker.exists()})")

    server.shutdown()
    print(f"{len(failures)} failure(s); work dir {root}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
