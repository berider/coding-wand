#!/usr/bin/env python3
"""Several follow-ups waiting in Claude Code's hands: does the model get them together or one by one?

  .venv/bin/python tools/probe_followups.py [--claude PATH]

The Bot's own ClaudeRunner against the real CLI, with an isolated config, a fake
API key and the Messages API served on 127.0.0.1: no credentials, no model call,
nothing spent. Three follow-ups are written to the CLI while the model cannot
read them, and the requests the CLI then sends are looked at:

  tool   the model is waiting for a tool (`sleep 6`); the follow-ups come 0.7 s apart
  burst  the same, the three written with no pause (what a drained hold looks like)
  reply  the model is still writing its answer (the fake API takes 6 s), no tool

For each request after the wait: which of the three it carries (reported, not
judged: together or one by one is the CLI's business). Two things are checked,
because the Bot counts the CLI's echoes to know what was read: every follow-up is
reported read, and the turn ends with the last answer instead of waiting for
echoes that are not coming (in `reply` the CLI puts the three into one user
message and echoes it once; ClaudeRunner counts its text parts).

Exit 1 if a check fails. Run after a CLI upgrade (docs/CLI-UPGRADE.md).
"""
from __future__ import annotations

import argparse
import http.server
import itertools
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from coding_wand.claude_runner import ClaudeRunner

_ids = itertools.count(1)
MARKS = ("FOLLOWUP-ONE-4711", "FOLLOWUP-TWO-4712", "FOLLOWUP-THREE-4713")


class Fake(http.server.BaseHTTPRequestHandler):

    mode = "tool"
    seconds = 6
    seen: list[tuple[float, dict]] = []

    def log_message(self, *args: object) -> None:
        pass

    def _json(self, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        self._json({"data": []})

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        if not self.path.startswith("/v1/messages") or "count_tokens" in self.path:
            return self._json({"input_tokens": 1})
        if not body.get("stream"):
            return self._json({"id": "msg_x", "type": "message", "role": "assistant", "model": "claude-haiku-4-5",
                               "content": [{"type": "text", "text": "title"}], "stop_reason": "end_turn",
                               "usage": {"input_tokens": 1, "output_tokens": 1}})
        cls = type(self)
        cls.seen.append((time.monotonic(), body))
        first = len(cls.seen) == 1
        block: dict = {"type": "text", "text": "ok"}
        if first and cls.mode == "tool":
            block = {"type": "tool_use", "id": f"toolu_{next(_ids)}", "name": "Bash",
                     "input": {"command": f"sleep {cls.seconds}", "description": "wait"}}
        if first and cls.mode == "reply":
            time.sleep(cls.seconds)
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()

        def event(name: str, data: dict) -> None:
            self.wfile.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode())

        event("message_start", {"type": "message_start", "message": {
            "id": f"msg_{next(_ids)}", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 1}}})
        if block["type"] == "text":
            event("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})
            event("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "ok"}})
        else:
            event("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {**block, "input": {}}})
            event("content_block_delta", {"type": "content_block_delta", "index": 0,
                                          "delta": {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}})
        event("content_block_stop", {"type": "content_block_stop", "index": 0})
        event("message_delta", {"type": "message_delta", "delta": {
            "stop_reason": "end_turn" if block["type"] == "text" else "tool_use", "stop_sequence": None},
            "usage": {"output_tokens": 5}})
        event("message_stop", {"type": "message_stop"})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--claude", default=os.path.realpath(os.path.expanduser("~/.local/bin/claude")))
    args = parser.parse_args()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = Path(tempfile.mkdtemp(prefix="zcb-followups-"))
    config, work = root / "cfg", root / "work"
    for path in (config, work, root / "home", root / "logs"):
        path.mkdir()
    runner = ClaudeRunner(
        claude_bin=args.claude, projects_dir=config / "projects", logs_dir=root / "logs",
        allowed_dirs=(str(work),), allowed_tools=("Bash",), permission_mode="acceptEdits",
        setting_sources="", idle_timeout=60, total_timeout=600.0,
        base_env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(root / "home")},
    )
    plain_env = runner.build_env
    runner.build_env = lambda: {**plain_env(), "CLAUDE_CONFIG_DIR": str(config),
                                "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}",
                                "ANTHROPIC_API_KEY": "sk-ant-fake-local-probe",
                                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
    verdicts: list[str] = []
    failures: list[str] = []

    def check(ok: bool, what: str) -> None:
        print(("OK   " if ok else "FAIL ") + what)
        if not ok:
            failures.append(what)

    def scenario(number: int, name: str, mode: str, gap: float) -> None:
        Fake.mode, Fake.seen = mode, []
        turn_id = f"probe-{number}"
        sent: list[float] = []
        read: dict[str, float] = {}
        holder: list = []
        thread = threading.Thread(target=lambda: holder.append(runner.run_turn(
            turn_id=turn_id, cwd=str(work), prompt="start the work", model="claude-opus-5-5",
            cli_session_id=f"00000000-0000-4000-8000-{number:012d}", wake_waits=False)))
        began = time.monotonic()
        thread.start()
        raw = root / "logs" / f"{turn_id}.jsonl"
        deadline = time.monotonic() + 60
        if mode == "tool":
            while time.monotonic() < deadline and not (raw.exists() and '"tool_use"' in raw.read_text(encoding="utf-8")):
                time.sleep(0.05)
        else:
            while time.monotonic() < deadline and not Fake.seen:
                time.sleep(0.05)
        time.sleep(0.5)
        for mark in MARKS:
            sent.append(time.monotonic())
            taken = runner.send_input(turn_id, mark, on_read=lambda mark=mark: read.setdefault(mark, time.monotonic()))
            if not taken:
                print(f"  {name}: the CLI did not take {mark}")
            if gap:
                time.sleep(gap)
        thread.join(300)
        took = time.monotonic() - began
        result = holder[0] if holder else None
        start = Fake.seen[0][0] if Fake.seen else 0.0
        last = Fake.seen[-1][0] - start if Fake.seen else 0.0
        print(f"== {name}: turn {result.status if result else 'did not end'}, {len(Fake.seen)} request(s); "
              f"ended {took - last - (start - began):.1f}s after the last request")
        carried_first: list[str] | None = None
        previous: set[str] = set()
        for index, (when, body) in enumerate(Fake.seen, 1):
            text = json.dumps(body.get("messages") or [], ensure_ascii=False)
            have = {mark for mark in MARKS if mark in text}
            new = [mark.split("-")[1] for mark in MARKS if mark in have and mark not in previous]
            print(f"  request {index} at +{when - start:4.1f}s: {len(body.get('messages') or [])} messages; new follow-ups in it: {new or '-'}")
            if carried_first is None and new:
                carried_first = new
            previous = have
        for mark, at in zip(MARKS, sent):
            when = read.get(mark)
            print(f"  {mark.split('-')[1]:5s} written at +{at - start:4.1f}s, read by the CLI at " + (f"+{when - start:4.1f}s" if when else "never"))
        check(all(mark in read for mark in MARKS), f"{name}: every follow-up was reported read ({len(read)} of {len(MARKS)})")
        check(result is not None and result.status == "done" and took - last - (start - began) < 5,
              f"{name}: the turn ended with the last answer ({took - last - (start - began):.1f}s after the last request)")
        if carried_first is None:
            verdicts.append(f"{name}: no request carried a follow-up")
        elif len(carried_first) == len(MARKS):
            verdicts.append(f"{name}: all {len(MARKS)} reached the model together, in one request")
        else:
            verdicts.append(f"{name}: the first request after the wait carried {len(carried_first)} of {len(MARKS)} ({'+'.join(carried_first)})")

    scenario(1, "tool", "tool", 0.7)
    scenario(2, "burst", "tool", 0.0)
    scenario(3, "reply", "reply", 0.7)
    server.shutdown()
    print("\n".join(["-- seen:"] + verdicts))
    print(f"{len(failures)} failure(s); work dir {root}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
