#!/usr/bin/env python3
"""Does a real Claude Code re-inject file-change reminders on resume, and does our seeding stop it?

  .venv/bin/python tools/probe_reminders.py [--claude PATH]

Runs the Bot's own ClaudeRunner against the real CLI, with an isolated
CLAUDE_CONFIG_DIR/HOME, a fake API key and a Messages API served on
127.0.0.1 by this script: no credentials, no model call, nothing spent.
For each diff shape (plain, truncated, multi-hunk, multi-hunk too big to show):

  1. one turn Writes a file, then a Bash step changes it -> the CLI's reminder;
  2. two resumes with seeding switched off must each add one more copy
     (if they do not, the CLI stopped repeating and the check proves nothing);
  3. two resumes with seeding must add none;
  4. a real change made after that must still be reported, once.

Exit 1 if any expectation fails. Part of docs/CLI-UPGRADE.md.
"""
from __future__ import annotations

import argparse
import http.server
import itertools
import json
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from coding_wand import claude_runner
from coding_wand.claude_runner import ClaudeRunner

_ids = itertools.count(1)


class FakeMessages(http.server.BaseHTTPRequestHandler):

    requests: list[dict] = []
    input_tokens = 10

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
        type(self).requests.append(body)
        users = [m for m in body.get("messages") or [] if m.get("role") == "user"]

        def text(message: dict) -> str:
            content = message.get("content") or ""
            if isinstance(content, str):
                return content
            return " ".join(part.get("text") or "" for part in content if isinstance(part, dict))

        script_at = next((i for i in range(len(users) - 1, -1, -1) if "SCRIPT=" in text(users[i])), None)
        block: dict = {"type": "text", "text": "ok"}
        if script_at is not None:
            steps = json.loads(text(users[script_at]).split("SCRIPT=", 1)[1].split("\n")[0])
            done = len(users) - 1 - script_at
            if done < len(steps):
                name, arguments = steps[done]
                block = {"type": "tool_use", "id": f"toolu_{next(_ids)}", "name": name, "input": arguments}
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()

        def event(name: str, data: dict) -> None:
            self.wfile.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode())

        event("message_start", {"type": "message_start", "message": {
            "id": f"msg_{next(_ids)}", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": type(self).input_tokens, "output_tokens": 1}}})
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


def lines(count: int, prefix: str = "line") -> str:
    return "".join(f"{prefix} {i}\n" for i in range(1, count + 1))


def multi_hunk(count: int, every: int) -> str:
    out = []
    for i in range(1, count + 1):
        if i % every == 0:
            continue
        out.append(f"line {i} CHANGED\n" if i % every == 3 else f"line {i}\n")
        if i % every == 5:
            out.append(f"inserted after {i}\n")
    return "".join(out)


SCENARIOS = {
    "plain": (lines(30), lines(30).replace("line 5\n", "line 5 CHANGED\n"), "full"),
    "truncated": (lines(30), lines(600, "big line"), "truncated"),
    "multi-hunk": (lines(60), multi_hunk(60, 17), "full"),
    "multi-hunk, not shown": (lines(1500), multi_hunk(1500, 7), "hidden"),
}


def reminders(transcript: Path | None, target: str) -> tuple[int, str | None]:
    count, shape = 0, None
    for raw in transcript.open("rb") if transcript else ():
        record = json.loads(raw)
        attachment = record.get("attachment") if isinstance(record, dict) else None
        if isinstance(attachment, dict) and attachment.get("type") == "edited_text_file" and attachment.get("filename") == target:
            count += 1
            if shape is None:
                snippet = str(attachment.get("snippet") or "")
                shape = "hidden" if not snippet else "truncated" if "lines truncated]" in snippet else "full"
    return count, shape


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--claude", default=os.path.realpath(os.path.expanduser("~/.local/bin/claude")))
    args = parser.parse_args()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeMessages)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = Path(tempfile.mkdtemp(prefix="zcb-reminders-"))
    config, work = root / "cfg", root / "work"
    for path in (config, work, root / "home", root / "logs"):
        path.mkdir()
    runner = ClaudeRunner(
        claude_bin=args.claude, projects_dir=config / "projects", logs_dir=root / "logs",
        allowed_dirs=(str(work),), allowed_tools=("Bash", "Write", "Read", "Edit"),
        permission_mode="acceptEdits", setting_sources="", idle_timeout=60, total_timeout=120,
        base_env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(root / "home")},
    )
    plain_env = runner.build_env
    runner.build_env = lambda: {**plain_env(), "CLAUDE_CONFIG_DIR": str(config),
                                "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}",
                                "ANTHROPIC_API_KEY": "sk-ant-fake-local-probe",
                                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
    seeding = claude_runner.read_state_seeds
    failures = 0
    try:
        for index, (name, (original, changed, expected)) in enumerate(SCENARIOS.items()):
            session = f"00000000-0000-4000-8000-{index:012d}"
            target = str(work / f"file{index}.txt")
            replacement = root / f"new{index}.txt"
            replacement.write_text(changed)
            script = [["Write", {"file_path": target, "content": original}],
                      ["Bash", {"command": f"cp {replacement} {target}", "description": "change it outside the CLI"}]]

            def turn(prompt: str, seed: bool = True) -> None:
                claude_runner.read_state_seeds = seeding if seed else (lambda *a, **k: [])
                result = runner.run_turn(turn_id=f"probe-{next(_ids)}", cwd=str(work), prompt=prompt,
                                         cli_session_id=session, model="claude-opus-5-5")
                claude_runner.read_state_seeds = seeding
                if result.status != "done":
                    raise RuntimeError(f"{name}: turn {result.status}: {(result.error or '')[:300]}")

            def count() -> tuple[int, str | None]:
                return reminders(runner.transcript_path(session), target)

            turn("SCRIPT=" + json.dumps(script))
            first, shape = count()
            turn("control 1", seed=False)
            turn("control 2", seed=False)
            control, _ = count()
            turn("seeded 1")
            turn("seeded 2")
            seeded, _ = count()
            with open(target, "a") as handle:
                handle.write("a real change afterwards\n")
            os.utime(target)
            turn("after a real change")
            turn("after a real change, again")
            after, _ = count()
            dedups = control == first
            ok = (first == 1 and (control == first + 2 or dedups) and seeded == first and after == seeded + 1
                  and shape == expected)
            failures += not ok
            print(f"{'OK  ' if ok else 'FAIL'} {name:24} shape={shape!s:9} reminders: "
                  f"first {first}, +2 unseeded -> {control}{' (CLI dedups itself)' if dedups else ''}, +2 seeded -> {seeded}, real change -> {after}")
    finally:
        claude_runner.read_state_seeds = seeding
        server.shutdown()
        shutil.rmtree(root, ignore_errors=True)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
