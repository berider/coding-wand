#!/usr/bin/env python3
"""Can the Bot make a running Claude Code step make way for a person's message, on the real CLI?

  .venv/bin/python tools/probe_yield.py [--claude PATH] [--case NAME ...] [--dump DIR]

The real CLI with an isolated config, a fake API key and the Messages API served on 127.0.0.1
by this script (a scripted model in the style of probe_reminders' FakeMessages): no credentials,
no model call, nothing spent. The CLI is launched with the Bot's own argv and env
(ClaudeRunner.build_args / _env_for_account) and driven over stdin/stdout directly, so control
requests the runner does not send yet can be tried; the same `initialize` (a PreToolUse hook on
Bash, answered "let it through") is sent as in a Bot turn. A message is written as the Bot writes
it (_InputChannel.encode) a few seconds into a foreground step. Cases:

  launch      init: the disallowed timer tools are not offered; capabilities as listed
  sleep30     for the record: a plain foreground `sleep 30; echo done`
  bash        baseline: a message during a foreground Bash waits for the command's end
  bash-bg     + control request background_tasks with the Bash call's tool_use_id
  bash-bg-early + the same 1.5 s into the command, before the CLI announces the task
  bash-bg-all + background_tasks without tool_use_id (Ctrl+B semantics)
  agent       baseline: a message during a foreground Agent (run_in_background false) waits
  agent-bg    + background_tasks with the Agent call's tool_use_id
  agent-bg-all + background_tasks without tool_use_id
  bash-now    the message sent with priority "now" instead, no control request
  agent-now   the same over a foreground Agent
  slow-now    priority "now" while the model is in the middle of an answer
  bash-sendnow / agent-sendnow  a plain message, then control request interrupt with send_now true
  idle-bg     background_tasks with nothing in the foreground (after the result; during an answer)
  runner-auto ClaudeRunner.run_turn + send_input with no request of ours: the runner asks by itself
              (Bash 5 s in, Bash 1 s in before task_started, Agent 5 s in)

What the CLI does (re-run after an upgrade): background_tasks {"subtype": "background_tasks", "tool_use_id": id}
moves a foreground Bash or Agent at once (response {"backgrounded": true}, task_updated
is_backgrounded true); the message is taken in within 0.1 s; the moved work later ends with a
task_notification and a further segment (init, model call, result with origin task-notification).
Without tool_use_id it also moves a sub-agent's own foreground Bash, which the sub-agent is told
dies with its final answer. Before task_started (about 3 s into a Bash command) it finds nothing
({"backgrounded": false}). Priority "now" moves nothing: it ends the turn after the running tool
(a foreground Agent is killed then, its report lost) or cuts an answer short. interrupt send_now
stops the running tool and ends the segment with an error result (is_error true).

Checks pinned (exit 1 if one fails; re-run after a CLI upgrade):
  * launch: none of ScheduleWakeup/CronCreate/CronDelete/CronList in init.tools;
  * bash: a plain message is echoed only after the command's end (the reason for all this);
  * bash-bg / agent-bg: background_tasks with the tool_use_id is answered success, the task is
    patched is_backgrounded true, the message is echoed within 5 s and a model request carries it,
    the moved task later reports with a task_notification and a further result, and the process
    exits 0 once stdin is closed after that; agent-bg: the sub-agent's own command ran on and its
    report came as the agent's notification;
  * bash-bg-early: before task_started the request is answered success, backgrounded false;
  * slow-plain: a plain message during an answer waits for it and the answer is kept whole;
  * idle-bg: background_tasks with nothing to move is answered success and changes nothing;
  * runner-auto: the runner itself asks once and the CLI moves the step (Bash, Bash before its
    task_started, Agent); run_turn ends `done`, the message read within seconds, after the moved
    step's report.
Everything else is printed for the record. With --dump each case's raw stream is kept as JSONL.
"""
from __future__ import annotations

import argparse
import http.server
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from coding_wand.claude_runner import ClaudeRunner, _InputChannel

TIMERS = ("ScheduleWakeup", "CronCreate", "CronDelete", "CronList")
LONG = 30
LONG_COMMAND = f"for i in $(seq {LONG}); do sleep 1; done; echo done-loop"
_ids = itertools.count(1)


def _text(message: dict) -> str:
    content = message.get("content") or ""
    if isinstance(content, str):
        return content
    return " ".join(part.get("text") or "" for part in content if isinstance(part, dict))


class Model(http.server.BaseHTTPRequestHandler):

    requests: list[dict] = []
    t0 = 0.0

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
        messages = body.get("messages") or []
        at = next((i for i in range(len(messages) - 1, -1, -1)
                   if messages[i].get("role") == "user" and "SCRIPT=" in _text(messages[i])), None)
        step: list = ["TEXT", "ok"]
        if at is not None:
            steps = json.loads(_text(messages[at]).split("SCRIPT=", 1)[1].split("\n")[0])
            done = sum(1 for m in messages[at + 1:] if m.get("role") == "assistant")
            if done < len(steps):
                step = steps[done]
        own = _text(messages[at]) if at is not None else ""
        sub = own.find("SUB-AGENT SCRIPT=") >= 0 and own.find("SUB-AGENT SCRIPT=") + len("SUB-AGENT ") == own.find("SCRIPT=")
        type(self).requests.append({"t": time.monotonic() - type(self).t0, "sub": sub, "step": step[0],
                                    "messages": messages, "tools": body.get("tools")})
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()

        def event(name: str, data: dict) -> None:
            self.wfile.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode())
            self.wfile.flush()

        event("message_start", {"type": "message_start", "message": {
            "id": f"msg_{next(_ids)}", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 1}}})
        tool = step[0] in ("Bash", "Agent")
        if tool:
            block = {"type": "tool_use", "id": f"toolu_probe{next(_ids)}", "name": step[0], "input": {}}
            event("content_block_start", {"type": "content_block_start", "index": 0, "content_block": block})
            event("content_block_delta", {"type": "content_block_delta", "index": 0,
                                          "delta": {"type": "input_json_delta", "partial_json": json.dumps(step[1])}})
        else:
            event("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})
            if step[0] == "SLOW":
                event("content_block_delta", {"type": "content_block_delta", "index": 0,
                                              "delta": {"type": "text_delta", "text": "SLOW-FIRST-HALF "}})
                time.sleep(float(step[1]))
                event("content_block_delta", {"type": "content_block_delta", "index": 0,
                                              "delta": {"type": "text_delta", "text": "SLOW-SECOND-HALF"}})
            else:
                event("content_block_delta", {"type": "content_block_delta", "index": 0,
                                              "delta": {"type": "text_delta", "text": str(step[1])}})
        event("content_block_stop", {"type": "content_block_stop", "index": 0})
        event("message_delta", {"type": "message_delta", "delta": {
            "stop_reason": "tool_use" if tool else "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 5}})
        event("message_stop", {"type": "message_stop"})


class Cli:

    def __init__(self, argv: list[str], env: dict[str, str], cwd: str) -> None:
        self.t0 = time.monotonic()
        self.process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, text=True, encoding="utf-8", bufsize=1,
                                        start_new_session=True)
        self.events: list[tuple[float, dict]] = []
        self.sent: list[tuple[float, str]] = []
        self._cond = threading.Condition()
        self._lock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()
        self.write({"type": "control_request", "request_id": "init-1", "request": {
            "subtype": "initialize", "hooks": {"PreToolUse": [{"matcher": "Bash", "hookCallbackIds": ["probe-hook"]}]}}})

    def now(self) -> float:
        return time.monotonic() - self.t0

    def write(self, obj: dict | str) -> None:
        line = obj if isinstance(obj, str) else json.dumps(obj, separators=(",", ":"))
        with self._lock:
            self.sent.append((self.now(), line.strip()))
            try:
                self.process.stdin.write(line if line.endswith("\n") else line + "\n")
                self.process.stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                pass

    def user(self, text: str, priority: str | None = None) -> None:
        line = _InputChannel.encode(text)
        if priority:
            body = json.loads(line)
            body["priority"] = priority
            line = json.dumps(body, ensure_ascii=False, separators=(",", ":")) + "\n"
        self.write(line)

    def control(self, request: dict) -> str:
        request_id = f"req-{next(_ids)}"
        self.write({"type": "control_request", "request_id": request_id, "request": request})
        return request_id

    def _read(self) -> None:
        for line in self.process.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("type") == "control_request" and (event.get("request") or {}).get("subtype") == "hook_callback":
                self.write({"type": "control_response", "response": {
                    "subtype": "success", "request_id": event.get("request_id"), "response": {}}})
            with self._cond:
                self.events.append((self.now(), event))
                self._cond.notify_all()
        with self._cond:
            self._cond.notify_all()

    def wait(self, pred: Callable[[dict], bool], timeout: float, after: int = 0) -> tuple[float, dict] | None:
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                for t, event in self.events[after:]:
                    if pred(event):
                        return t, event
                left = deadline - time.monotonic()
                if left <= 0 or self.process.poll() is not None:
                    return None
                self._cond.wait(min(left, 0.5))

    def finish(self, quiet: float = 3.0, timeout: float = 20.0) -> int | None:
        while True:
            last = self.events[-1][0] if self.events else 0
            if self.now() - last >= quiet:
                break
            time.sleep(0.2)
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            return self.process.wait(timeout)
        except subprocess.TimeoutExpired:
            self.kill()
            return None

    def kill(self) -> None:
        if self.process.poll() is None:
            try:
                os.killpg(self.process.pid, 9)
            except OSError:
                pass
            self.process.wait(5)


def is_(kind: str, subtype: str | None = None, **fields: Any) -> Callable[[dict], bool]:
    def pred(event: dict) -> bool:
        if event.get("type") != kind or (subtype is not None and event.get("subtype") != subtype):
            return False
        return all(event.get(k) == v for k, v in fields.items())
    return pred


def echo_of(marker: str) -> Callable[[dict], bool]:
    return lambda e: e.get("type") == "user" and e.get("isReplay") is True and marker in json.dumps(e.get("message"), ensure_ascii=False)


def root_tool_use(name: str) -> Callable[[dict], bool]:
    def pred(event: dict) -> bool:
        if event.get("type") != "assistant" or event.get("parent_tool_use_id"):
            return False
        return any(b.get("type") == "tool_use" and b.get("name") == name for b in (event.get("message") or {}).get("content") or [])
    return pred


def tool_id(event: dict) -> str:
    return next(b["id"] for b in event["message"]["content"] if b.get("type") == "tool_use")


def short(event: dict) -> dict:
    out: dict[str, Any] = {"type": event.get("type")}
    for key in ("subtype", "task_id", "tool_use_id", "task_type", "is_backgrounded", "patch", "status", "origin",
                "isReplay", "isSynthetic", "priority", "parent_tool_use_id", "queued_turn_count", "terminal_reason",
                "is_error", "num_turns", "handback", "summary", "request_id"):
        if key in event and event[key] is not None:
            out[key] = event[key]
    if event.get("type") in ("user", "assistant"):
        parts = []
        for block in (event.get("message") or {}).get("content") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":
                parts.append("text:" + block["text"][:160])
            elif block.get("type") == "tool_use":
                parts.append(f"tool_use:{block.get('name')}:{block.get('id')}")
            elif block.get("type") == "tool_result":
                content = block.get("content")
                content = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
                parts.append(f"tool_result:{block.get('tool_use_id')}:{content[:400]}")
        content = (event.get("message") or {}).get("content")
        if isinstance(content, str):
            parts.append("text:" + content[:160])
        out["content"] = parts
    if event.get("type") == "result":
        out["result"] = str(event.get("result") or "")[:160]
    if event.get("type") == "control_response":
        response = event.get("response") or {}
        out["response"] = "(initialize answered)" if response.get("request_id") == "init-1" else response
    if event.get("type") == "system" and event.get("subtype") == "background_tasks_changed":
        out["tasks"] = event.get("tasks") or event.get("background_tasks")
    if event.get("type") == "system" and event.get("subtype") == "init":
        out = {"type": "system", "subtype": "init"}
    if event.get("type") == "control_request":
        out["request"] = (event.get("request") or {}).get("subtype")
    return out


NOISE = {"stream_event", "rate_limit_event"}


def timeline(cli: Cli, t_step: float, since: int = 0) -> list[str]:
    lines = []
    for t, event in cli.events[since:]:
        if event.get("type") in NOISE or (event.get("type") == "system" and event.get("subtype") in ("status", "hook_started", "hook_response")):
            continue
        if event.get("type") == "control_request" and (event.get("request") or {}).get("subtype") == "hook_callback":
            continue
        lines.append(f"  {t - t_step:7.2f}  {json.dumps(short(event), ensure_ascii=False)[:900]}")
    return lines


def model_requests(t_cli0: float, t_step: float) -> list[str]:
    out = []
    for r in Model.requests:
        last = r["messages"][-1] if r["messages"] else {}
        content = last.get("content")
        content = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
        out.append(f"  {r['t'] - (t_cli0 - Model.t0) - t_step:7.2f}  {'sub ' if r['sub'] else 'root'} -> {r['step']:5}  last user: {content[:700]}")
    return out


class Probe:
    def __init__(self, claude: str, dump: Path | None) -> None:
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Model)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.root = Path(tempfile.mkdtemp(prefix="zcb-yield-"))
        self.config, self.work = self.root / "cfg", self.root / "work"
        for path in (self.config, self.work, self.root / "home", self.root / "logs"):
            path.mkdir()
        self.runner = ClaudeRunner(
            claude_bin=claude, projects_dir=self.config / "projects", logs_dir=self.root / "logs",
            allowed_dirs=(str(self.work),), allowed_tools=("Bash", "Agent", "Read"), permission_mode="acceptEdits",
            setting_sources="", idle_timeout=120, total_timeout=600,
            base_env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(self.root / "home")},
        )
        plain_env = self.runner.build_env
        port = self.server.server_port
        self.runner.build_env = lambda: {**plain_env(), "CLAUDE_CONFIG_DIR": str(self.config),
                                         "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}",
                                         "ANTHROPIC_API_KEY": "sk-ant-fake-local-probe",
                                         "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
        self.dump = dump
        self.failures: list[str] = []
        self.sessions = itertools.count(1)
        self.clis: list[Cli] = []

    def check(self, ok: bool, what: str) -> None:
        print(("OK   " if ok else "FAIL ") + what, flush=True)
        if not ok:
            self.failures.append(what)

    def start(self, prompt: str) -> Cli:
        session = f"00000000-0000-4000-8000-{900 + next(self.sessions):012d}"
        argv = self.runner.build_args(cli_session_id=session, resume=False, display_name=None, model="claude-opus-5-5")
        _label, env = self.runner._env_for_account()
        Model.requests.clear()
        Model.t0 = time.monotonic()
        cli = Cli(argv, env, str(self.work))
        self.clis.append(cli)
        cli.user(prompt)
        return cli

    def report(self, name: str, cli: Cli, t_step: float) -> None:
        print(f"--- {name}: events (s from the step's tool_use) ---")
        print("\n".join(timeline(cli, t_step)))
        print(f"--- {name}: writes to stdin ---")
        for t, line in cli.sent:
            if '"hook_callback"' in line or '"request_id":"init-1"' in line or line.startswith('{"type":"control_response"'):
                continue
            print(f"  {t - t_step:7.2f}  {line[:300]}")
        print(f"--- {name}: model requests ---")
        print("\n".join(model_requests(cli.t0, t_step)))
        if self.dump:
            self.dump.mkdir(parents=True, exist_ok=True)
            with (self.dump / f"{name}.jsonl").open("w", encoding="utf-8") as out:
                for t, event in cli.events:
                    out.write(json.dumps({"t": round(t - t_step, 3), "event": event}, ensure_ascii=False) + "\n")
            with (self.dump / f"{name}-requests.json").open("w", encoding="utf-8") as out:
                json.dump([{**{k: v for k, v in r.items() if k != "tools"}, "t": round(r["t"] - (cli.t0 - Model.t0) - t_step, 3)} for r in Model.requests],
                          out, ensure_ascii=False, indent=1)

    @staticmethod
    def bash_script(command: str = LONG_COMMAND) -> str:
        return "SCRIPT=" + json.dumps([["Bash", {"command": command, "description": "a long step"}]])

    @staticmethod
    def agent_script() -> str:
        sub = "SUB-AGENT SCRIPT=" + json.dumps([["Bash", {"command": LONG_COMMAND, "description": "a long step"}],
                                                 ["TEXT", "SUB-AGENT-REPORT"]])
        return "SCRIPT=" + json.dumps([["Agent", {"description": "a long job", "prompt": sub,
                                                   "subagent_type": "general-purpose", "run_in_background": False}]])

    def case_launch(self) -> None:
        cli = self.start("say ok")
        got = cli.wait(is_("system", "init"), 60)
        init = got[1] if got else {}
        tools = init.get("tools") or []
        print("init.tools:", tools)
        print("init.capabilities:", init.get("capabilities"))
        print("argv:", " ".join(a for a in cli.process.args[1:] if not a.startswith("/")))
        self.check(bool(init), "launch: the CLI started and sent system/init")
        self.check(not set(TIMERS) & set(tools), f"launch: no timer tool offered ({sorted(set(TIMERS) & set(tools))})")
        result = cli.wait(is_("result"), 60)
        self.check(bool(result) and result[1].get("subtype") == "success", "launch: a normal result")
        print("tools in the request:", [t.get("name") for t in (Model.requests[0].get("tools") or [])] if Model.requests else None)
        code = cli.finish(quiet=1)
        self.check(code == 0, f"launch: exit {code}")

    def _foreground(self, name: str, kind: str, *, message: str, action: Callable[[Cli, str], None] | None,
                    priority: str | None = None, send_after: float = 3.0, action_after: float = 2.0,
                    follow: float = LONG + 30) -> dict:
        cli = self.start(self.bash_script() if kind == "Bash" else self.agent_script())
        got = cli.wait(root_tool_use(kind), 60)
        if not got:
            self.check(False, f"{name}: the model's {kind} call came")
            cli.kill()
            return {}
        t_step, event = got
        use_id = tool_id(event)
        if kind == "Agent":
            cli.wait(lambda e: e.get("type") == "assistant" and e.get("parent_tool_use_id") == use_id, 30)
        time.sleep(max(0.0, t_step + send_after - cli.now()))
        cli.user(message, priority=priority)
        t_sent = cli.now() - t_step
        if action is not None:
            time.sleep(action_after)
            action(cli, use_id)
        t_action = cli.now() - t_step if action is not None else None
        echo = cli.wait(echo_of(message), follow)
        started = cli.wait(lambda e: e.get("type") == "system" and e.get("subtype") == "task_started"
                           and e.get("tool_use_id") == use_id, 1)
        task = started[1].get("task_id") if started else None
        done = cli.wait(lambda e: e.get("type") == "system" and e.get("subtype") == "task_notification"
                        and (task is None or e.get("task_id") == task), max(0.0, t_step + follow - cli.now()))
        if done:
            cli.wait(is_("result"), 30, after=next(i for i, (t, _) in enumerate(cli.events) if t >= done[0]))
        code = cli.finish()
        self.report(name, cli, t_step)
        carried = next((r["t"] - (cli.t0 - Model.t0) - t_step for r in Model.requests if not r["sub"]
                        and message in json.dumps(r["messages"][-1:], ensure_ascii=False)), None)
        times = {"sent": t_sent, "action": t_action, "echo": echo and echo[0] - t_step,
                 "to_model": carried, "task_done": done and done[0] - t_step, "exit": code, "cli": cli,
                 "use_id": use_id, "task": task, "t_step": t_step}
        print(f"=== {name}: sent {t_sent:.1f}, action {t_action}, echoed {times['echo']}, "
              f"to the model {carried}, task reported {times['task_done']}, exit {code}")
        return times

    def bg(self, with_id: bool) -> Callable[[Cli, str], None]:
        def act(cli: Cli, use_id: str) -> None:
            cli.control({"subtype": "background_tasks", **({"tool_use_id": use_id} if with_id else {})})
        return act

    def _moved(self, name: str, times: dict, *, pin: bool) -> None:
        cli: Cli | None = times.get("cli")
        if cli is None:
            return
        response = next((e for _, e in cli.events if e.get("type") == "control_response"
                         and (e.get("response") or {}).get("request_id", "").startswith("req-")), None)
        print(f"=== {name}: control_response {json.dumps(response, ensure_ascii=False)}")
        patched = any(e.get("type") == "system" and e.get("subtype") == "task_updated"
                      and (e.get("patch") or {}).get("is_backgrounded") is True for _, e in cli.events)
        results = [e for _, e in cli.events if e.get("type") == "result"]
        if not pin:
            return
        ok = bool(response) and (response.get("response") or {}).get("subtype") == "success"
        self.check(ok, f"{name}: background_tasks answered success")
        self.check(patched, f"{name}: the task was patched is_backgrounded true")
        quick = times["echo"] is not None and times["echo"] - times["action"] < 5
        self.check(quick, f"{name}: the message was echoed within 5 s of the request ({times['echo']})")
        self.check(times["to_model"] is not None and times["to_model"] - times["action"] < 8,
                   f"{name}: a model request carried it soon after ({times['to_model']})")
        self.check(times["task_done"] is not None, f"{name}: the moved task reported its end later ({times['task_done']})")
        self.check(len(results) >= 2, f"{name}: a further result after that ({len(results)} results)")
        self.check(times["exit"] == 0, f"{name}: exit 0 once stdin was closed ({times['exit']})")

    def case_bash(self) -> None:
        times = self._foreground("bash", "Bash", message="FOLLOWUP-BASH-1", action=None)
        self.check(times.get("echo") is not None and times["echo"] > LONG - 2,
                   f"bash: the message waited for the command's end (echoed at {times.get('echo')})")

    def case_bash_bg(self) -> None:
        self._moved("bash-bg", self._foreground("bash-bg", "Bash", message="FOLLOWUP-BASH-2", action=self.bg(True)), pin=True)

    def case_bash_bg_early(self) -> None:
        times = self._foreground("bash-bg-early", "Bash", message="FOLLOWUP-BASH-4", action=self.bg(True),
                                 send_after=1.0, action_after=0.5)
        self._moved("bash-bg-early", times, pin=False)
        cli = times.get("cli")
        response = next((e.get("response") or {} for _, e in cli.events if e.get("type") == "control_response"
                         and (e.get("response") or {}).get("request_id", "").startswith("req-")), {}) if cli else {}
        self.check(response.get("subtype") == "success" and (response.get("response") or {}).get("backgrounded") is False,
                   f"bash-bg-early: before task_started the request finds nothing to move ({response.get('response')})")

    def case_bash_bg_all(self) -> None:
        self._moved("bash-bg-all", self._foreground("bash-bg-all", "Bash", message="FOLLOWUP-BASH-3", action=self.bg(False)), pin=False)

    def case_agent(self) -> None:
        self._foreground("agent", "Agent", message="FOLLOWUP-AGENT-1", action=None)

    def case_agent_bg(self) -> None:
        times = self._foreground("agent-bg", "Agent", message="FOLLOWUP-AGENT-2", action=self.bg(True))
        self._moved("agent-bg", times, pin=True)
        cli = times.get("cli")
        notes = [e for _, e in cli.events if e.get("subtype") == "task_notification"] if cli else []
        own = [e.get("status") for e in notes if e.get("owned_by_subagent")]
        agent = [e for e in notes if e.get("tool_use_id") == times.get("use_id")]
        self.check(own == ["completed"] and len(agent) == 1 and agent[0].get("status") == "completed"
                   and agent[0].get("summary") == "SUB-AGENT-REPORT",
                   f"agent-bg: the sub-agent's own command ran on and its report came as the agent's notification "
                   f"(sub-agent tasks {own}, agent {[(e.get('status'), e.get('summary')) for e in agent]})")

    def case_sleep30(self) -> None:
        cli = self.start(self.bash_script("sleep 30; echo done"))
        got = cli.wait(root_tool_use("Bash"), 60)
        t_step = got[0] if got else 0.0
        cli.wait(is_("result"), 60)
        code = cli.finish(quiet=2)
        self.report("sleep30", cli, t_step)
        print(f"=== sleep30: exit {code}")

    def case_agent_bg_all(self) -> None:
        self._moved("agent-bg-all", self._foreground("agent-bg-all", "Agent", message="FOLLOWUP-AGENT-3", action=self.bg(False)), pin=False)

    def case_bash_now(self) -> None:
        self._foreground("bash-now", "Bash", message="FOLLOWUP-NOW-1", action=None, priority="now")

    def case_agent_now(self) -> None:
        self._foreground("agent-now", "Agent", message="FOLLOWUP-NOW-2", action=None, priority="now")

    def case_bash_sendnow(self) -> None:
        def act(cli: Cli, _use_id: str) -> None:
            cli.control({"subtype": "interrupt", "send_now": True})
        self._moved("bash-sendnow", self._foreground("bash-sendnow", "Bash", message="FOLLOWUP-SENDNOW-1", action=act,
                                                     action_after=1.0), pin=False)

    def case_agent_sendnow(self) -> None:
        def act(cli: Cli, _use_id: str) -> None:
            cli.control({"subtype": "interrupt", "send_now": True})
        self._moved("agent-sendnow", self._foreground("agent-sendnow", "Agent", message="FOLLOWUP-SENDNOW-2", action=act,
                                                      action_after=1.0), pin=False)

    def case_slow_now(self) -> None:
        for name, priority, send_now in (("slow-plain", None, False), ("slow-now", "now", False),
                                         ("slow-sendnow", None, True)):
            cli = self.start("SCRIPT=" + json.dumps([["SLOW", 8]]))
            deadline = time.monotonic() + 60
            while not any(r["step"] == "SLOW" for r in Model.requests) and time.monotonic() < deadline:
                time.sleep(0.05)
            t_step = cli.now()
            time.sleep(2)
            marker = f"FOLLOWUP-{name.upper()}"
            cli.user(marker, priority=priority)
            if send_now:
                time.sleep(0.5)
                cli.control({"subtype": "interrupt", "send_now": True})
            echo = cli.wait(echo_of(marker), 40)
            if echo:
                cli.wait(is_("result"), 30, after=next(i for i, (t, _) in enumerate(cli.events) if t >= echo[0]))
            code = cli.finish(quiet=3)
            self.report(name, cli, t_step)
            texts = [b.get("text") for _, e in cli.events if e.get("type") == "assistant" and not e.get("parent_tool_use_id")
                     for b in (e.get("message") or {}).get("content") or [] if b.get("type") == "text"]
            results = [(e.get("subtype"), e.get("terminal_reason"), e.get("result")) for _, e in cli.events if e.get("type") == "result"]
            print(f"=== {name}: echoed {echo and round(echo[0] - t_step, 2)}, root texts {texts}, results {results}, exit {code}")
            if name == "slow-plain":
                self.check(bool(echo) and echo[0] - t_step > 7 and "SLOW-FIRST-HALF SLOW-SECOND-HALF" in texts,
                           f"slow-plain: a plain message waits for the answer, which is kept whole ({texts})")

    def case_idle_bg(self) -> None:
        cli = self.start("say ok")
        cli.wait(is_("result"), 60)
        t = cli.now()
        rid = cli.control({"subtype": "background_tasks"})
        a = cli.wait(lambda e: e.get("type") == "control_response" and (e.get("response") or {}).get("request_id") == rid, 10)
        rid2 = cli.control({"subtype": "background_tasks", "tool_use_id": "toolu_nothing"})
        b = cli.wait(lambda e: e.get("type") == "control_response" and (e.get("response") or {}).get("request_id") == rid2, 10)
        code = cli.finish(quiet=2)
        self.report("idle-bg-after", cli, t)
        print(f"=== idle-bg-after: without id {json.dumps(a and a[1], ensure_ascii=False)}")
        print(f"=== idle-bg-after: unknown id {json.dumps(b and b[1], ensure_ascii=False)}, exit {code}")
        ok = bool(a) and (a[1].get("response") or {}).get("subtype") == "success"
        self.check(ok, "idle-bg: background_tasks with nothing in the foreground is answered success")
        self.check(code == 0 and len([1 for _, e in cli.events if e.get("type") == "result"]) == 1,
                   f"idle-bg: and changes nothing (one result, exit {code})")
        cli = self.start("SCRIPT=" + json.dumps([["SLOW", 6]]))
        deadline = time.monotonic() + 30
        while not Model.requests and time.monotonic() < deadline:
            time.sleep(0.1)
        time.sleep(2)
        t = cli.now()
        rid = cli.control({"subtype": "background_tasks"})
        a = cli.wait(lambda e: e.get("type") == "control_response" and (e.get("response") or {}).get("request_id") == rid, 10)
        cli.wait(is_("result"), 30)
        code = cli.finish(quiet=2)
        self.report("idle-bg-answering", cli, t)
        texts = [b.get("text") for _, e in cli.events if e.get("type") == "assistant"
                 for b in (e.get("message") or {}).get("content") or [] if b.get("type") == "text"]
        print(f"=== idle-bg-answering: {json.dumps(a and a[1], ensure_ascii=False)}; answer {texts}; exit {code}")

    def case_runner_auto(self) -> None:
        self._runner("runner-auto-bash", "Bash", 5.0)
        self._runner("runner-auto-bash-early", "Bash", 1.0)
        self._runner("runner-auto-agent", "Agent", 5.0)

    def _runner(self, name: str, kind: str, after: float) -> None:
        runner = self.runner
        turn_id = f"yield-{name}"
        session = f"00000000-0000-4000-8000-{900 + next(self.sessions):012d}"
        holder: list = []
        read_at: list[float] = []
        Model.requests.clear()
        Model.t0 = time.monotonic()
        thread = threading.Thread(target=lambda: holder.append(runner.run_turn(
            turn_id=turn_id, cwd=str(self.work), prompt=self.bash_script() if kind == "Bash" else self.agent_script(),
            model="claude-opus-5-5", cli_session_id=session, wake_waits=True)))
        start = time.monotonic()
        thread.start()
        raw = self.root / "logs" / f"{turn_id}.jsonl"

        def events() -> list[dict]:
            out = []
            for line in (raw.read_text(encoding="utf-8").splitlines() if raw.exists() else []):
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
            return out

        deadline = time.monotonic() + 60
        while not any(root_tool_use(kind)(event) for event in events()) and time.monotonic() < deadline:
            time.sleep(0.05)
        t_step = time.monotonic()
        time.sleep(after)
        runner.send_input(turn_id, f"FOLLOWUP-{name.upper()}", on_read=lambda: read_at.append(time.monotonic() - t_step))
        asked_at_once = runner.made_way(turn_id)
        thread.join(LONG + 120)
        result = holder[0] if holder else None
        took = time.monotonic() - start
        moved = [event for event in events() if event.get("type") == "control_response"
                 and ((event.get("response") or {}).get("response") or {}).get("backgrounded") is True]
        print(f"=== {name}: sent {after:.0f} s in; asked from send_input {asked_at_once}; read at {read_at}; "
              f"status {result and result.status}; took {took:.1f} s; answer {result and (result.final_text or '')[:200]!r}")
        print(f"--- {name}: raw log (order only) ---\n" + "\n".join(
            "  " + json.dumps(short(event), ensure_ascii=False)[:600] for event in events()
            if event.get("type") not in NOISE and event.get("subtype") not in ("status", "hook_started", "hook_response")))
        self.check(len(moved) == 1, f"{name}: the runner asked once and the CLI moved the step ({len(moved)})")
        self.check(result is not None and result.status == "done", f"{name}: run_turn ended done ({result and result.status})")
        self.check(bool(read_at) and read_at[0] < after + 5, f"{name}: the message was read within seconds ({read_at})")
        self.check(took > LONG, f"{name}: the turn waited for the moved step's report ({took:.1f} s)")

    def close(self) -> None:
        for cli in self.clis:
            cli.kill()
        self.server.shutdown()
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(Path(tempfile.gettempdir()) / f"claude-{os.getuid()}" / re.sub(r"[^A-Za-z0-9]", "-", str(self.work)),
                      ignore_errors=True)


CASES = ["launch", "sleep30", "bash", "bash-bg", "bash-bg-early", "bash-bg-all", "agent", "agent-bg", "agent-bg-all", "bash-now", "agent-now",
         "slow-now", "bash-sendnow", "agent-sendnow", "idle-bg", "runner-auto"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--claude", default=os.path.realpath(os.path.expanduser("~/.local/bin/claude")))
    parser.add_argument("--case", action="append", choices=CASES, help="run only these (default: all)")
    parser.add_argument("--dump", type=Path, help="keep each case's raw stream here")
    args = parser.parse_args()
    probe = Probe(args.claude, args.dump)
    try:
        for name in args.case or CASES:
            print(f"\n##### {name}", flush=True)
            getattr(probe, "case_" + name.replace("-", "_"))()
    finally:
        probe.close()
    print(f"\n{len(probe.failures)} failure(s)")
    for what in probe.failures:
        print("  " + what)
    return 1 if probe.failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
