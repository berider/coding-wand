#!/usr/bin/env python3
"""Does `/stop` end a Claude turn cleanly on the real CLI, at no cost?

  .venv/bin/python tools/probe_stop.py [--claude PATH]

The Bot's own ClaudeRunner against the real CLI, with an isolated config, a
fake API key and the Messages API served on 127.0.0.1 (probe_reminders'
FakeMessages): no credentials, no model call, nothing spent. `stop` sends the
`interrupt` control request (cancel_queued) and kills only after a grace
period. Checks:

  1. stopped: a `sleep 20 && touch …` (under the ~25 s at which some CLI versions
     block a foreground sleep) is cut short within seconds, nothing
     after it runs, the turn ends `interrupted`, and the CLI wrote the end of
     the turn into the session ("[Request interrupted by user…");
  2. queued: a message sent while the tool runs does not start another turn;
  3. carries on: the next turn on that session runs and its request holds the
     interrupted turn.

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


def text_of(body: dict) -> str:
    return json.dumps(body.get("messages") or [], ensure_ascii=False)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--claude", default=os.path.realpath(os.path.expanduser("~/.local/bin/claude")))
    args = parser.parse_args()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeMessages)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = Path(tempfile.mkdtemp(prefix="zcb-stop-"))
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
    session = "00000000-0000-4000-8000-000000000501"

    def check(ok: bool, what: str) -> None:
        print(("OK   " if ok else "FAIL ") + what)
        if not ok:
            failures.append(what)

    def turn(turn_id: str, prompt: str, during=None):
        holder: list = []
        thread = threading.Thread(target=lambda: holder.append(runner.run_turn(
            turn_id=turn_id, cwd=str(work), prompt=prompt, model="claude-opus-5-5", cli_session_id=session)))
        thread.start()
        if during is not None:
            during(turn_id)
        thread.join(120)
        return holder[0] if holder else None

    marker = work / "after-sleep"
    stopped_at: list[float] = []

    def stop_it(turn_id: str) -> None:
        raw = root / "logs" / f"{turn_id}.jsonl"
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not (raw.exists() and '"tool_use"' in raw.read_text(encoding="utf-8")):
            time.sleep(0.05)
        time.sleep(1.0)
        runner.send_input(turn_id, "QUEUED-4713")
        time.sleep(0.3)
        stopped_at.append(time.monotonic())
        check(runner.stop(turn_id), "stopped: stop accepted")

    FakeMessages.requests.clear()
    script = "SCRIPT=" + json.dumps([["Bash", {"command": f"sleep 20 && touch {marker}", "description": "wait"}]])
    result = turn("stop-1", script, during=stop_it)
    took = time.monotonic() - stopped_at[0] if stopped_at else 999
    check(result is not None and result.status == "interrupted", f"stopped: turn interrupted ({result and result.status})")
    check(took < 5, f"stopped: ended {took:.1f} s after the stop, well inside the grace period")
    check(not marker.exists(), "stopped: nothing after the sleep ran")
    transcript = runner.transcript_path(session)
    recorded = transcript.read_text(encoding="utf-8") if transcript else ""
    check("[Request interrupted by user" in recorded, "stopped: the session records the interrupted turn")
    check(not any("QUEUED-4713" in text_of(body) for body in FakeMessages.requests),
          "queued: the message sent meanwhile started no turn")

    FakeMessages.requests.clear()
    result = turn("stop-2", "say ok")
    check(result is not None and result.status == "done", f"carries on: the next turn ran ({result and result.status})")
    check(any("Request interrupted by user" in text_of(body) for body in FakeMessages.requests),
          "carries on: its request holds the interrupted turn")

    server.shutdown()
    print(f"{len(failures)} failure(s); work dir {root}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
