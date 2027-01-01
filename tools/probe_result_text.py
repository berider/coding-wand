#!/usr/bin/env python3
"""What is in a `result` event's text now, and what does our runner make of it — at no cost?

  .venv/bin/python tools/probe_result_text.py [--claude PATH] [--compare PATH]

The Bot's own ClaudeRunner against the real CLI, with an isolated config, a
fake API key and the Messages API served on 127.0.0.1 (probe_reminders'
FakeMessages, here answering with scripted multi-block replies): no
credentials, no model call, nothing spent.

Some Claude Code versions gave `claude -p` results holding only the last part of
Claude's answer, or nothing when the reply ended in thinking. Our runner takes the
`result` text as the answer of a segment (claude_runner.assistant_text) and
sends earlier texts as progress, so the shape of that text decides what the
person reads. Four replies:

  a. one message [text A, thinking, text B];
  b. [text A, thinking] (ends in thinking);
  c. [text P, Bash echo] -> tool result -> [text F];
  d. [text P, Bash echo] -> tool result -> [text A, thinking, text B].

Printed for each: the raw `result` text, the runner's final text and its
progress texts. Judged on the CLI under test (`--claude`): the final answer is
never empty when the last message had text; in c and d it does not contain P;
no text appears twice in it. With `--compare` the same replies run on a second
CLI too, and the differences are printed (not judged).

Exit 1 if any check fails. Run after a CLI upgrade (docs/CLI-UPGRADE.md).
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
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from coding_wand.claude_runner import ClaudeRunner, TurnCallbacks
from probe_reminders import FakeMessages

_ids = itertools.count(1)
A, B, P, F, THOUGHT = "ALPHA-7101 first part.", "BRAVO-7102 second part.", "PREFACE-7103 before the tool.", \
    "FINAL-7104 after the tool.", "THINK-7109 private reasoning."
TOOL = ["tool", "Bash", {"command": "echo probe-7105", "description": "echo"}]
CASES = {
    "a": [[["text", A], ["thinking", THOUGHT], ["text", B]]],
    "b": [[["text", A], ["thinking", THOUGHT]]],
    "c": [[["text", P], TOOL], [["text", F]]],
    "d": [[["text", P], TOOL], [["text", A], ["thinking", THOUGHT], ["text", B]]],
}
LAST_TEXTS = {"a": (A, B), "b": (A,), "c": (F,), "d": (A, B)}


class ScriptedMessages(FakeMessages):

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

        at = next((i for i in range(len(users) - 1, -1, -1) if "REPLIES=" in text(users[i])), None)
        blocks: list = [["text", "ok"]]
        if at is not None:
            replies = json.loads(text(users[at]).split("REPLIES=", 1)[1].split("\n")[0])
            done = len(users) - 1 - at
            if done < len(replies):
                blocks = replies[done]
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()

        def event(name: str, data: dict) -> None:
            self.wfile.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode())

        event("message_start", {"type": "message_start", "message": {
            "id": f"msg_r{next(_ids)}", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 1}}})
        for index, block in enumerate(blocks):
            kind = block[0]
            if kind == "text":
                event("content_block_start", {"type": "content_block_start", "index": index,
                                              "content_block": {"type": "text", "text": ""}})
                event("content_block_delta", {"type": "content_block_delta", "index": index,
                                              "delta": {"type": "text_delta", "text": block[1]}})
            elif kind == "thinking":
                event("content_block_start", {"type": "content_block_start", "index": index,
                                              "content_block": {"type": "thinking", "thinking": "", "signature": ""}})
                event("content_block_delta", {"type": "content_block_delta", "index": index,
                                              "delta": {"type": "thinking_delta", "thinking": block[1]}})
                event("content_block_delta", {"type": "content_block_delta", "index": index,
                                              "delta": {"type": "signature_delta", "signature": "fake-signature-7110"}})
            else:
                event("content_block_start", {"type": "content_block_start", "index": index, "content_block": {
                    "type": "tool_use", "id": f"toolu_r{next(_ids)}", "name": block[1], "input": {}}})
                event("content_block_delta", {"type": "content_block_delta", "index": index,
                                              "delta": {"type": "input_json_delta", "partial_json": json.dumps(block[2])}})
            event("content_block_stop", {"type": "content_block_stop", "index": index})
        tool = any(block[0] == "tool" for block in blocks)
        event("message_delta", {"type": "message_delta", "delta": {
            "stop_reason": "tool_use" if tool else "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 5}})
        event("message_stop", {"type": "message_stop"})


def run_cases(claude: str, port: int) -> dict[str, dict]:
    root = Path(tempfile.mkdtemp(prefix="zcb-result-text-"))
    config, work = root / "cfg", root / "work"
    for path in (config, work, root / "home", root / "logs"):
        path.mkdir()
    runner = ClaudeRunner(
        claude_bin=claude, projects_dir=config / "projects", logs_dir=root / "logs",
        allowed_dirs=(str(work),), allowed_tools=("Bash",), permission_mode="acceptEdits",
        setting_sources="", idle_timeout=60, total_timeout=600,
        base_env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(root / "home")},
    )
    plain_env = runner.build_env
    runner.build_env = lambda: {**plain_env(), "CLAUDE_CONFIG_DIR": str(config),
                                "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}",
                                "ANTHROPIC_API_KEY": "sk-ant-fake-local-probe",
                                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
    seen: dict[str, dict] = {}
    for number, (name, replies) in enumerate(CASES.items(), start=1):
        progress: list[str] = []
        turn_id = f"probe-result-{name}"
        result = runner.run_turn(
            turn_id=turn_id, cwd=str(work), prompt="REPLIES=" + json.dumps(replies), model="claude-opus-5-5",
            cli_session_id=f"00000000-0000-4000-8000-{7100 + number:012d}",
            callbacks=TurnCallbacks(on_progress=progress.append))
        raw_results = []
        for line in (root / "logs" / f"{turn_id}.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and event.get("type") == "result":
                raw_results.append(event.get("result"))
        seen[name] = {"status": result.status, "error": (result.error or "")[:300], "results": raw_results,
                      "final": result.final_text, "progress": progress}
    print(f"     work dir {root}")
    return seen


def show(label: str, seen: dict[str, dict]) -> None:
    for name, got in seen.items():
        print(f"  [{label}] {name}: status {got['status']}" + (f", error {got['error']!r}" if got["error"] else ""))
        print(f"      result text(s): {json.dumps(got['results'], ensure_ascii=False)}")
        print(f"      final:          {json.dumps(got['final'], ensure_ascii=False)}")
        print(f"      progress:       {json.dumps(got['progress'], ensure_ascii=False)}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--claude", default=os.path.realpath(os.path.expanduser("~/.local/bin/claude")))
    parser.add_argument("--compare", help="a second CLI to run the same replies on (printed, not judged)")
    args = parser.parse_args()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ScriptedMessages)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    failures: list[str] = []

    def check(ok: bool, what: str) -> None:
        print(("OK   " if ok else "FAIL ") + what)
        if not ok:
            failures.append(what)

    print(f"### under test: {args.claude}")
    tested = run_cases(args.claude, server.server_port)
    show("test", tested)
    for name, got in tested.items():
        final = got["final"] or ""
        check(got["status"] == "done", f"{name}: turn done ({got['status']})")
        check(bool(final.strip()), f"{name}: the final answer is not empty")
        check(all(part in final for part in LAST_TEXTS[name][-1:]), f"{name}: the final answer has the last text")
        if name in ("c", "d"):
            check(P not in final, f"{name}: the final answer leaves out the text before the tool")
        twice = [part for part in (A, B, P, F) if final.count(part) > 1]
        check(not twice, f"{name}: no text twice in the final answer {twice or ''}")
        check(THOUGHT not in final, f"{name}: no thinking in the final answer")
    if args.compare:
        print(f"### compared with: {args.compare}")
        other = run_cases(args.compare, server.server_port)
        show("compare", other)
        for name in CASES:
            for field in ("results", "final", "progress"):
                if tested[name][field] != other[name][field]:
                    print(f"  DIFF {name} {field}: test {json.dumps(tested[name][field], ensure_ascii=False)} "
                          f"vs compare {json.dumps(other[name][field], ensure_ascii=False)}")
    server.shutdown()
    print(f"{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
