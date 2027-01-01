#!/usr/bin/env python3
"""Is a turn that waits for a background command still running left alone by the idle limit, on the real CLI?

  .venv/bin/python tools/probe_background_wait.py [--claude PATH] [--seconds N]

The Bot's own ClaudeRunner against the real CLI, with an isolated config, a fake API key and the
Messages API served on 127.0.0.1 (probe_reminders' FakeMessages): no credentials, no model call,
nothing spent. The scripted model starts a background Bash command that runs for N seconds (45 by
default) and answers; the CLI then says nothing until the command reports. The runner's idle limit
is set to a third of that. Checks:

  1. shape: while the command runs, the CLI has a live child in a session of its own
     (`command_children`), and no such child before the turn's first tool call;
  2. waited: the turn is not ended at the idle limit; it ends `done` after the command's report,
     with a second result, and nothing is said about a limit;
  3. as it was: with the process list taken away (as on a system without /proc) the same turn is
     ended at the idle limit, and the answer says so and names the background task; the command
     the CLI had started is gone a few seconds later (the CLI stops its background tasks as it
     exits; the Bot signals the CLI's own process group only, and the command is not in it).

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
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from coding_wand import claude_runner
from coding_wand.claude_runner import ClaudeRunner
from probe_reminders import FakeMessages


def session_alive(session: int) -> bool:
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat", encoding="ascii", errors="replace") as handle:
                fields = handle.read().rpartition(")")[2].split()
        except OSError:
            continue
        if len(fields) >= 4 and fields[0] != "Z" and fields[3] == str(session):
            return True
    return False


def main() -> int:
    children_of = claude_runner.command_children
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--claude", default=os.path.realpath(os.path.expanduser("~/.local/bin/claude")))
    parser.add_argument("--seconds", type=int, default=45, help="how long the background command runs")
    args = parser.parse_args()
    seconds = max(args.seconds, 30)
    idle = seconds / 3
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeMessages)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = Path(tempfile.mkdtemp(prefix="zcb-bgwait-"))
    config, work = root / "cfg", root / "work"
    for path in (config, work, root / "home", root / "logs"):
        path.mkdir()
    runner = ClaudeRunner(
        claude_bin=args.claude, projects_dir=config / "projects", logs_dir=root / "logs",
        allowed_dirs=(str(work),), allowed_tools=("Bash",), permission_mode="acceptEdits",
        setting_sources="", idle_timeout=idle, total_timeout=seconds * 4 + 120,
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

    def script(marker: Path) -> str:
        command = f"for i in $(seq {seconds}); do sleep 1; done; touch {marker}"
        return "SCRIPT=" + json.dumps([["Bash", {"command": command, "description": "wait", "run_in_background": True}]])

    def turn(turn_id: str, session: str, marker: Path, watch=None):
        holder: list = []
        pids: list[int] = []
        thread = threading.Thread(target=lambda: holder.append(runner.run_turn(
            turn_id=turn_id, cwd=str(work), prompt=script(marker), model="claude-opus-5-5", cli_session_id=session,
            callbacks=claude_runner.TurnCallbacks(on_started=pids.append))))
        started = time.monotonic()
        thread.start()
        if watch is not None:
            watch(turn_id, pids)
        thread.join(seconds * 4 + 180)
        return (holder[0] if holder else None), time.monotonic() - started

    def raw_of(turn_id: str) -> str:
        path = root / "logs" / f"{turn_id}.jsonl"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    seen: dict[str, object] = {}

    def watch(turn_id: str, pids: list[int]) -> None:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not pids:
            time.sleep(0.02)
        if not pids:
            return
        seen["before"] = children_of(pids[0])
        while time.monotonic() < deadline and '"type":"result"' not in raw_of(turn_id).replace('": "', '":"'):
            time.sleep(0.1)
        time.sleep(2.0)
        seen["during"] = children_of(pids[0])

    marker = work / "finished-1"
    result, took = turn("bg-1", "00000000-0000-4000-8000-000000000601", marker, watch)
    raw = raw_of("bg-1").replace('": "', '":"')
    check(seen.get("before") == set(), f"shape: no child in a session of its own before the first tool call ({seen.get('before')})")
    check(bool(seen.get("during")), f"shape: a live child in a session of its own while the command runs ({seen.get('during')})")
    check(result is not None and result.status == "done", f"waited: the turn ended done ({result and result.status}; {result and result.error})")
    check(took > seconds, f"waited: it took {took:.0f} s, longer than the command's {seconds} s (idle limit {idle:.0f} s)")
    check(raw.count('"type":"result"') >= 2, f"waited: a second result after the command's report ({raw.count(chr(34) + 'type' + chr(34) + ':' + chr(34) + 'result' + chr(34))})")
    check('"subtype":"task_notification"' in raw, "waited: the CLI reported the command's end")
    check(marker.exists(), "waited: the command ran to its end")
    check(result is not None and "⚠️" not in (result.final_text or ""), f"waited: nothing said about a limit ({result and result.final_text!r})")

    marker = work / "finished-2"
    seen.clear()
    with mock.patch.object(claude_runner, "command_children", return_value=None):
        result, took = turn("bg-2", "00000000-0000-4000-8000-000000000602", marker, watch)
    commands = set(seen.get("during") or ())
    text = (result.final_text or "") if result is not None else ""
    check(result is not None and result.status == "done", f"as it was: the turn ended done ({result and result.status})")
    check(took < seconds, f"as it was: ended after {took:.0f} s, before the command's {seconds} s")
    check("没有任何输出" in text and "1 个后台任务" in text, f"as it was: the answer says why and names the task ({text!r})")
    time.sleep(3)
    left = sorted(pid for pid in commands if session_alive(pid))
    check(bool(commands) and not left, f"as it was: the command the CLI had started is gone 3 s after the turn (seen {sorted(commands)}, left {left})")
    time.sleep(max(0.0, seconds - took))
    check(not marker.exists(), "as it was: and it did not run to its end")

    server.shutdown()
    print(f"{len(failures)} failure(s); work dir {root}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
