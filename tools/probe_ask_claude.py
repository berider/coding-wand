#!/usr/bin/env python3
"""Claude Code's AskUserQuestion over the Bot's stdio protocol: who sees it, how to answer it.

  .venv/bin/python tools/probe_ask_claude.py [--claude PATH] [--only A,B,...] [--out DIR]

The real CLI with the Bot's own command line (`ClaudeRunner.build_args`), an
isolated config, a fake API key and the Messages API served on 127.0.0.1: no
credentials, no model call, nothing spent. The fake model calls
AskUserQuestion with scripted questions; the probe answers the CLI's control
requests and reports what reached the client and what the model then saw as
the tool result (the next request's `tool_result`). Reported, not judged:

  A  auto (the Bot's default command line): offered? asked? tool result?
  B  acceptEdits, the same
  C  manual: one question, answered with `answers` keyed by the question text
  D  manual: two questions, multiSelect as a list, the other one free text
  E  manual: multiSelect joined with ", "; also `response` (a general reply)
  F  manual: refused (deny with a message)
  G  manual: /stop (interrupt) while the question is open, then a next turn
  H  auto plus `--permission-prompt-tool stdio`: is it asked then?
  I  auto, a PreToolUse hook on AskUserQuestion answers it (updatedInput)
  J  manual: a sub-agent (Agent tool) tries AskUserQuestion
  K  manual, the Bot's command line exactly as it is: AskUserQuestion is in its --disallowedTools,
     so expect it absent from init.tools and the request, and no control request (if it were offered,
     allowing the input unchanged would tell the model "The user did not answer")
  L  manual: question left open 75 s: does the CLI give up by itself?
  M  manual: a free-text answer that is none of the labels
  N  manual: multiSelect answered with labels only, as a list
  O  manual: answers keyed by the header instead of the question text
  P  manual: allowed with an empty `answers`
  R  plan, S  dontAsk: offered? asked?

C-P (except K) take the denial out of the command line, to keep measuring how the CLI asks and how
an answer reaches the model, should the Bot ever offer the tool again.

Raw events and requests go to --out (default .scratch/ask-probe-claude).
Run after a CLI upgrade.

"""
from __future__ import annotations

import argparse
import http.server
import itertools
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from coding_wand.claude_runner import ClaudeRunner

_ids = itertools.count(1)

Q1 = {"question": "Which colour should the button be?", "header": "Colour", "multiSelect": False,
      "options": [{"label": "Red", "description": "warm"}, {"label": "Blue", "description": "calm"}]}
Q2 = {"question": "Which sections should I include?", "header": "Sections", "multiSelect": True,
      "options": [{"label": "Intro", "description": "opening"}, {"label": "Summary", "description": "closing"},
                  {"label": "Appendix", "description": "extra"}]}


def ask(*questions: dict) -> list:
    return ["AskUserQuestion", {"questions": list(questions)}]


class Fake(http.server.BaseHTTPRequestHandler):

    requests: list[dict] = []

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


def tool_results(requests: list[dict]) -> list:
    seen: list = []
    for body in requests:
        for message in body.get("messages") or []:
            content = message.get("content")
            for part in content if isinstance(content, list) else ():
                if isinstance(part, dict) and part.get("type") == "tool_result" and part not in seen:
                    seen.append(part)
    return seen


class Session:

    def __init__(self, runner: ClaudeRunner, env: dict, cwd: Path, mode: str, extra: list[str], out: Path, name: str,
                 model: str = "claude-opus-5-5", bot_line: bool = True):
        args = runner.build_args(cli_session_id=str(uuid.uuid4()), resume=False, display_name=None,
                                 model=model, permission_mode=mode)
        if not bot_line:
            args = [arg for arg in args if arg != "AskUserQuestion"]
        args.extend(extra)
        (out / f"{name}.args.json").write_text(json.dumps(args[1:], indent=1))
        self.process = subprocess.Popen(args, cwd=str(cwd), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True, encoding="utf-8")
        self.events: list[dict] = []
        self.log = (out / f"{name}.events.jsonl").open("w", encoding="utf-8")
        self.lock = threading.Lock()
        threading.Thread(target=lambda: self.process.stderr.read(), daemon=True).start()

    def write(self, obj: dict) -> None:
        with self.lock:
            assert self.process.stdin is not None
            self.process.stdin.write(json.dumps(obj) + "\n")
            self.process.stdin.flush()

    def user(self, text: str) -> None:
        self.write({"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]},
                    "parent_tool_use_id": None})

    def control(self, request: dict) -> None:
        self.write({"type": "control_request", "request_id": uuid.uuid4().hex, "request": request})

    def respond(self, request_id: str, response: dict) -> None:
        self.write({"type": "control_response",
                    "response": {"subtype": "success", "request_id": request_id, "response": response}})

    def until_result(self, on_control, timeout: float = 120) -> dict | None:
        assert self.process.stdout is not None
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            line = self.process.stdout.readline()
            if not line:
                return None
            try:
                event = json.loads(line)
            except ValueError:
                continue
            self.events.append(event)
            self.log.write(json.dumps(event) + "\n")
            self.log.flush()
            if event.get("type") == "control_request":
                answer = on_control(event)
                if answer is not None:
                    self.respond(event["request_id"], answer)
            if event.get("type") == "result":
                return event
        return None

    def close(self) -> None:
        try:
            assert self.process.stdin is not None
            self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            self.process.kill()
        self.log.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--claude", default=os.path.realpath(os.path.expanduser("~/.local/bin/claude")))
    parser.add_argument("--only", default="A,B,C,D,E,F,G,H,I,J,K,L,M,N,O,P,R,S")
    parser.add_argument("--out", default=str(ROOT / ".scratch" / "ask-probe-claude"))
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = Path(tempfile.mkdtemp(prefix="zcb-ask-claude-"))
    config, work = root / "cfg", root / "work"
    for path in (config, work, root / "home", root / "logs"):
        path.mkdir()
    runner = ClaudeRunner(
        claude_bin=args.claude, projects_dir=config / "projects", logs_dir=root / "logs",
        allowed_dirs=(str(work),), setting_sources="", idle_timeout=3, total_timeout=600,
        base_env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(root / "home")},
    )
    env = {**runner.build_env(), "CLAUDE_CONFIG_DIR": str(config),
           "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}",
           "ANTHROPIC_API_KEY": "sk-ant-fake-local-probe",
           "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
    only = set(args.only.split(","))
    summary: dict = {}

    def run(name: str, mode: str, steps: list, answer, *, extra: list[str] | None = None, hooks: dict | None = None,
            then: str | None = None, interrupt: bool = False, hold: float = 0) -> None:
        if name not in only:
            return
        Fake.requests.clear()
        session = Session(runner, env, work, mode, extra or [], out, name, bot_line=name in "ABKRS")
        session.control({"subtype": "initialize", **({"hooks": hooks} if hooks else {})})
        session.user("SCRIPT=" + json.dumps(steps))
        controls: list[dict] = []

        def on_control(event: dict):
            request = event.get("request") or {}
            controls.append(request)
            if request.get("subtype") in ("can_use_tool", "hook_callback"):
                if interrupt:
                    session.control({"subtype": "interrupt"})
                    return None
                if hold:
                    time.sleep(hold)
                return answer(request)
            return {}

        result = session.until_result(on_control)
        record: dict = {"mode": mode}
        init = next((e for e in session.events if e.get("type") == "system" and e.get("subtype") == "init"), {})
        record["permissionMode_reported"] = init.get("permissionMode")
        record["AskUserQuestion_in_init_tools"] = "AskUserQuestion" in (init.get("tools") or [])
        record["control_requests"] = [{k: v for k, v in c.items() if k != "permission_suggestions"} for c in controls]
        record["result"] = {k: (result or {}).get(k) for k in ("subtype", "is_error", "result", "permission_denials")}
        if then:
            session.user(then)
            second = session.until_result(lambda e: {})
            record["next_turn_result"] = {k: (second or {}).get(k) for k in ("subtype", "is_error", "result")}
        record["tool_results_seen_by_model"] = tool_results(Fake.requests)
        record["model_requests"] = len(Fake.requests)
        if Fake.requests:
            tools = [t.get("name") for t in Fake.requests[0].get("tools") or []]
            record["AskUserQuestion_in_request_tools"] = "AskUserQuestion" in tools
            first = [json.dumps((b.get("messages") or [{}])[0]) for b in Fake.requests]
            subs = [b for b, text in zip(Fake.requests, first) if "SUBAGENT" in text and "subagent_type" not in text]
            if subs:
                record["subagent_request_tools_has_AskUserQuestion"] = "AskUserQuestion" in [
                    t.get("name") for t in subs[0].get("tools") or []]
        session.close()
        (out / f"{name}.requests.json").write_text(json.dumps(Fake.requests, indent=1)[:2_000_000])
        summary[name] = record
        print(f"== {name} ({mode})\n" + json.dumps(record, indent=1, ensure_ascii=False)[:6000], flush=True)

    def answers(values: dict, **more):
        return lambda request: {"behavior": "allow", "updatedInput": {
            "questions": request["input"].get("questions", []), "answers": values, **more}}

    unchanged = lambda request: {"behavior": "allow", "updatedInput": request["input"]}
    run("A", "auto", [ask(Q1)], unchanged)
    run("B", "acceptEdits", [ask(Q1)], unchanged)
    run("C", "manual", [ask(Q1)], answers({Q1["question"]: "Blue"}))
    run("D", "manual", [ask(Q1, Q2)], answers({Q1["question"]: "Green, with white text",
                                                Q2["question"]: ["Intro", "Appendix"]}))
    run("E", "manual", [ask(Q2)], answers({Q2["question"]: "Intro, Summary"}, response="RESPONSE-TEXT-4721"))
    run("F", "manual", [ask(Q1)], lambda request: {"behavior": "deny", "message": "DENY-NOTE-4722"})
    run("G", "manual", [ask(Q1)], unchanged, interrupt=True, then="NEXT-TURN-4723")
    run("H", "auto", [ask(Q1)], answers({Q1["question"]: "Red"}), extra=["--permission-prompt-tool", "stdio"])
    run("I", "auto", [ask(Q1)],
        lambda request: {"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "allow",
            "updatedInput": {"questions": request["input"]["tool_input"]["questions"],
                             "answers": {Q1["question"]: "HOOK-ANSWER-4724"}}}}
        if request.get("subtype") == "hook_callback" else {"behavior": "allow", "updatedInput": request["input"]},
        hooks={"PreToolUse": [{"matcher": "AskUserQuestion", "hookCallbackIds": ["ask-hook"]}]})
    run("J", "manual", [["Agent", {"description": "ask", "subagent_type": "general-purpose",
                                   "prompt": "SUBAGENT SCRIPT=" + json.dumps([ask(Q1)])}]],
        answers({Q1["question"]: "Red"}))
    run("K", "manual", [ask(Q1)], unchanged)
    run("L", "manual", [ask(Q1)], answers({Q1["question"]: "Red"}), hold=75)
    run("M", "manual", [ask(Q1)], answers({Q1["question"]: "Purple"}))
    run("N", "manual", [ask(Q2)], answers({Q2["question"]: ["Intro", "Summary"]}))
    run("O", "manual", [ask(Q1)], answers({Q1["header"]: "Blue"}))
    run("P", "manual", [ask(Q1)], answers({}))
    run("R", "plan", [ask(Q1)], answers({Q1["question"]: "Blue"}))
    run("S", "dontAsk", [ask(Q1)], answers({Q1["question"]: "Blue"}))
    kept = out / "summary.json"
    earlier = json.loads(kept.read_text()) if kept.is_file() else {}
    kept.write_text(json.dumps({**earlier, **summary}, indent=1, ensure_ascii=False))
    server.shutdown()
    print(f"work dir {root}; captures in {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
