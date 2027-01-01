#!/usr/bin/env python3
"""Does a message wake a long foreground `sleep` on the real Claude Code, at no cost?

  .venv/bin/python tools/probe_wake_waits.py [--claude PATH]

The Bot's own ClaudeRunner against the real CLI, with an isolated config, a
fake API key and the Messages API served on 127.0.0.1 (probe_reminders'
FakeMessages): no credentials, no model call, nothing spent. Checks:

  1. long sleep: `sleep 120 && touch …`. Some CLI versions refuse a long
     foreground sleep before our callback, others run it. The probe tells which the CLI does and checks that case. Refused: the
     turn goes on, the model is told to use Monitor / an until-loop, nothing after the
     sleep ran. Runs: our callback takes it over, a message a few seconds in ends it
     within seconds, what follows the sleep does not run, the next request carries the
     message, it is reported read once, the turn ends done; also printed (not judged):
     whether the CLI moved our rewritten command to the background on the message;
  2. run out: a wait that reaches its end (threshold lowered to 2 s) carries
     on as written: its suffix ran; 2b. the same at the real threshold, a 61 s
     plain sleep (only where the CLI runs long sleeps; adds about a minute);
  3. short: a sleep under the threshold runs as written;
  4. polling: an `until [ -f … ]; do sleep 30; done && …` loop is rewritten,
     a message ends it within seconds and skips what follows, and when the
     condition holds it ends then and what follows runs;
  5. read receipt: a message sent during a short sleep is reported read only
     once the CLI takes it in, after the sleep;
  6. prefix: the first request of a turn with the callback registered has the
     same system prompt, tools, model, thinking and effort as one without —
     registering it must not cost the prompt cache anything.

Exit 1 if any check fails. Run after a CLI upgrade (docs/CLI-UPGRADE.md).
"""
from __future__ import annotations

import argparse
import http.server
import json
import os
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from coding_wand import claude_runner
from coding_wand.claude_runner import ClaudeRunner
from probe_reminders import FakeMessages

PREFIX_FIELDS = ("system", "tools", "model", "thinking", "output_config", "tool_choice")


def text_of(body: dict) -> str:
    return json.dumps(body.get("messages") or [], ensure_ascii=False)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--claude", default=os.path.realpath(os.path.expanduser("~/.local/bin/claude")))
    args = parser.parse_args()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeMessages)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = Path(tempfile.mkdtemp(prefix="zcb-wake-"))
    config, work = root / "cfg", root / "work"
    for path in (config, work, root / "home", root / "logs"):
        path.mkdir()
    runner = ClaudeRunner(
        claude_bin=args.claude, projects_dir=config / "projects", logs_dir=root / "logs",
        allowed_dirs=(str(work),), allowed_tools=("Bash",), permission_mode="acceptEdits",
        setting_sources="", idle_timeout=60, total_timeout=4 * 3600.0,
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

    def script(command: str) -> str:
        return "SCRIPT=" + json.dumps([["Bash", {"command": command, "description": "wait"}]])

    def turn(session: int, prompt: str, *, wake: bool, during=None):
        holder: list = []
        turn_id = f"probe-{session}"
        thread = threading.Thread(target=lambda: holder.append(runner.run_turn(
            turn_id=turn_id, cwd=str(work), prompt=prompt, model="claude-opus-5-5",
            cli_session_id=f"00000000-0000-4000-8000-{session:012d}", wake_waits=wake)))
        started = time.monotonic()
        thread.start()
        if during is not None:
            during(turn_id)
        thread.join(300)
        return holder[0] if holder else None, time.monotonic() - started

    waited: list[bool] = []
    sleep_read: list[float] = []

    def wake_sleep(turn_id: str) -> None:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if runner.is_waiting(turn_id):
                waited.append(True)
                time.sleep(3)
                runner.send_input(turn_id, "SLEEP-WAKE-4714", on_read=lambda: sleep_read.append(time.monotonic()))
                return
            time.sleep(0.05)

    FakeMessages.requests.clear()
    marker = work / "after-woken"
    result, took = turn(1, script(f"sleep 120 && touch {marker}"), wake=True, during=wake_sleep)
    refused = any("Blocked: sleep" in text_of(body) for body in FakeMessages.requests)
    print(f"     long sleep: the CLI {'refused it before our callback' if refused else 'ran it'}")
    check(result is not None and result.status == "done", f"long sleep: turn done ({result and result.status})")
    check(took < 40, f"long sleep: ended in {took:.1f} s, not 120")
    check(not marker.exists(), "long sleep: what came after the sleep did not run")
    if refused:
        check(not waited, "long sleep: never ours to watch (refused before the callback)")
    else:
        check(bool(waited), "long sleep: ours to watch (the callback rewrote it)")
        later = [body for body in FakeMessages.requests if "SLEEP-WAKE-4714" in text_of(body)]
        check(bool(later), "long sleep: a request after the wait carries the new message")
        check(any("已提前结束这次等待" in text_of(body) for body in later), "long sleep: …and what happened to the wait")
        check(len(sleep_read) == 1, f"long sleep: reported read once ({len(sleep_read)})")
        raw = (root / "logs" / "probe-1.jsonl").read_text(encoding="utf-8", errors="replace")
        events = [json.loads(line) for line in raw.splitlines() if line.startswith("{")]
        started = [e for e in events if e.get("type") == "system" and e.get("subtype") == "task_started"]
        moved = [e for e in events if e.get("type") == "system" and e.get("subtype") == "task_updated"
                 and (e.get("patch") or {}).get("is_backgrounded") is True]
        said_moved = any(e.get("type") == "user" and re.search(r"backgrounded by|moved to the background",
                                                                 json.dumps(e.get("message") or {}))
                         for e in events)
        print(f"     long sleep (report): task_started {[(e.get('task_type'), e.get('is_backgrounded')) for e in started]}, "
              f"moved to the background by the CLI: {'yes' if moved or said_moved else 'no'}")

    original = claude_runner.WAKE_MIN_SECONDS
    claude_runner.WAKE_MIN_SECONDS = 2.0
    FakeMessages.requests.clear()
    marker = work / "after-elapsed"
    result, took = turn(2, script(f"sleep 3; touch {marker}"), wake=True)
    claude_runner.WAKE_MIN_SECONDS = original
    check(result is not None and result.status == "done", "run out: turn done")
    check(marker.exists(), f"run out: the suffix ran as written ({took:.1f} s)")

    if not refused:
        marker = work / "after-natural"
        seconds = int(claude_runner.WAKE_MIN_SECONDS) + 1
        result, took = turn(9, script(f"sleep {seconds}; touch {marker}"), wake=True)
        check(result is not None and result.status == "done" and marker.exists() and took >= seconds - 1,
              f"run out (real threshold): a {seconds} s sleep ran to its end and the suffix ran ({took:.1f} s)")

    marker = work / "after-short"
    result, _took = turn(3, script(f"sleep 1 && touch {marker}"), wake=True)
    check(result is not None and result.status == "done" and marker.exists(), "short: a 1 s sleep ran as written")

    def wake_poll(turn_id: str) -> None:
        deadline = time.monotonic() + 60
        while not runner.is_waiting(turn_id) and time.monotonic() < deadline:
            time.sleep(0.05)
        check(runner.is_waiting(turn_id), "poll woken: the until-loop is watched for a new message")
        runner.send_input(turn_id, "POLL-WAKE-4712")

    FakeMessages.requests.clear()
    marker = work / "after-poll-woken"
    result, took = turn(6, script(f"until [ -f {work / 'never'} ]; do sleep 30; done && touch {marker}"),
                        wake=True, during=wake_poll)
    check(result is not None and result.status == "done", "poll woken: turn done")
    check(took < 40, f"poll woken: ended in {took:.1f} s, not at the next 30 s check")
    later = [body for body in FakeMessages.requests if "POLL-WAKE-4712" in text_of(body)]
    check(bool(later), "poll woken: a request after the wait carries the new message")
    check(any("已提前结束这次等待" in text_of(body) for body in later), "poll woken: …and what happened to the wait")
    check(not marker.exists(), "poll woken: what came after the loop did not run")

    ready, marker = work / "ready", work / "after-poll-met"
    threading.Timer(2.0, ready.touch).start()
    result, took = turn(7, script(f"until [ -f {ready} ]; do sleep 1; done && touch {marker}"), wake=True)
    check(result is not None and result.status == "done" and marker.exists(),
          f"poll met: the loop ended when the file appeared ({took:.1f} s) and the rest ran")

    read_at: list[float] = []
    sent_at: list[float] = []

    def follow_up(turn_id: str) -> None:
        deadline = time.monotonic() + 60
        raw = root / "logs" / f"{turn_id}.jsonl"
        while time.monotonic() < deadline and not (raw.exists() and '"tool_use"' in raw.read_text(encoding="utf-8")):
            time.sleep(0.05)
        time.sleep(0.5)
        sent_at.append(time.monotonic())
        runner.send_input(turn_id, "READ-4716", on_read=lambda: read_at.append(time.monotonic()))

    marker = work / "after-read"
    turn(8, script(f"sleep 4 && touch {marker}"), wake=True, during=follow_up)
    gap = read_at[0] - sent_at[0] if read_at and sent_at else None
    check(gap is not None and gap > 2.0 and marker.exists(),
          f"read: reported read {gap and round(gap, 1)} s after sending, once the 4 s sleep was over")

    firsts = []
    for session, wake in ((4, True), (5, False)):
        FakeMessages.requests.clear()
        turn(session, "say ok", wake=wake)
        firsts.append(next((body for body in FakeMessages.requests if body.get("messages")), {}))
    check(all(body.get("system") and body.get("tools") for body in firsts), "prefix: both requests were seen")
    same = {field: firsts[0].get(field) == firsts[1].get(field) for field in PREFIX_FIELDS}
    check(all(same.values()), f"prefix: identical with and without the callback {same}")

    server.shutdown()
    print(f"{len(failures)} failure(s); work dir {root}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
