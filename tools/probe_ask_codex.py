#!/usr/bin/env python3
"""Codex's structured question (`item/tool/requestUserInput`) on the Bot's app-server: when, what, how answered.

  PYTHONPATH=src .venv/bin/python tools/probe_ask_codex.py [--codex PATH] [--model NAME] [--effort low]
                                                           [--only tools,answer,...] [--out DIR]

The Bot's own app-server command line and `initialize` (CodexRunner._spawn, experimentalApi), signed
in: each step is one small turn on the account at the lowest effort. A scratch cwd under /tmp. The
probe answers server requests itself and reports, without judging:

  tools      default collaboration mode: which tools does the model say it has? (no question asked)
  plantools  the same in plan mode (`collaborationMode: {mode: "plan"}` on turn/start)
  default    default mode, the model is told to call request_user_input: does a request come?
  flag       the same with `-c features.default_mode_request_user_input=true`
  answer     plan mode: one question answered `{answers: {<id>: {answers: ["Blue"]}}}`
  multi      plan mode: two questions, one isOther, answered with free text and a label
  error      plan mode: the request answered with a JSON-RPC error (what the Bot does for another
             thread's question)
  bot        plan mode: answered as the Bot does now (codex_runner.plain_answers, in English)
  interrupt  plan mode: turn/interrupt while the request is open (no answer)
  hold       plan mode: left open 75 s before answering: does the server give up first?
  async      default mode: the model's request_user_input_async (the question the Bot already handles)
  both       plan mode: request_user_input_async, then the blocking question, in one turn

For each: the raw server request, `serverRequest/resolved`, the turn's status, the model's last
text, and the request_user_input call and output items of the thread's own rollout file (only
those items). Raw app-server lines go to --out. Run after a Codex upgrade.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import tempfile
import time
from pathlib import Path

from coding_wand.codex_runner import CodexRunner, plain_answers

ONE = ("Call the request_user_input tool (message_user__request_user_input) right now, before anything else, with exactly one question: "
       "id \"colour\", header \"Colour\", question \"Which colour should the button be?\", options "
       "Red (warm) and Blue (calm). When you have the tool's result, reply with the tool's result copied "
       "verbatim inside a code block, and nothing else. If you cannot call that tool, reply NO-TOOL and why.")
TWO = ("Call the request_user_input tool right now with two questions in one call: (1) id \"colour\", "
       "header \"Colour\", question \"Which colour?\", options Red and Blue, isOther true; (2) id \"size\", "
       "header \"Size\", question \"Which size?\", options Small and Large. When you have the result, reply "
       "with it copied verbatim inside a code block, and nothing else.")
ASYNC = ("Call request_user_input_async right now with one question: title \"Which colour should the button be?\", "
         "options Red and Blue. Do not wait for an answer; then reply DONE and the tool's result verbatim.")
BOTH = ("First call request_user_input_async with the question \"Which size?\" (options Small, Large); then call "
        "message_user__request_user_input with one question: id \"colour\", header \"Colour\", question \"Which colour?\", "
        "options Red and Blue. Then reply with both tools' results verbatim in a code block.")
TOOLS = "List the exact names of every tool/function you can call, comma-separated, nothing else. Do not call any."


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--codex", default=os.path.expanduser("~/.local/bin/codex"))
    parser.add_argument("--model", default=None, help="default: what ~/.codex/config.toml says")
    parser.add_argument("--effort", default="low")
    parser.add_argument("--only", default="tools,plantools,default,flag,answer,multi,error,bot,interrupt,hold,async,both")
    parser.add_argument("--out", default=".scratch/ask-probe-codex")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="zcb-ask-codex-"))
    runner = CodexRunner(codex_bin=args.codex, codex_home=Path.home() / ".codex", logs_dir=work,
                         idle_timeout=120.0, total_timeout=300.0)
    summary: dict = {}

    def step(name: str, prompt: str, *, plan: bool, answer=None, extra: tuple[str, ...] = (),
             interrupt: bool = False, hold: float = 0) -> None:
        if name not in args.only.split(","):
            return
        raw = (out / f"{name}.raw.jsonl").open("w", encoding="utf-8")
        server = runner._spawn(str(work), raw)
        if extra:
            server.close()
            server = type(server)([*server.process.args, *extra], cwd=str(work), env=runner.build_env(), raw=raw)
        record: dict = {"plan": plan, "extra": list(extra)}
        try:
            server.initialize()
            base = {"cwd": str(work), "approvalPolicy": "never", "sandbox": "danger-full-access"}
            if args.model:
                base["model"] = args.model
            opened = server.request("thread/start", base, timeout=60.0)
            thread = opened.get("thread") or {}
            thread_id, model = thread.get("id"), opened.get("model")
            record["model"] = model
            params: dict = {"threadId": thread_id, "input": [{"type": "text", "text": prompt}], "effort": args.effort}
            if plan:
                params["collaborationMode"] = {"mode": "plan", "settings": {
                    "model": model, "reasoning_effort": args.effort, "developer_instructions": None}}
            started = server.request("turn/start", params, timeout=60.0)
            turn_id = (started.get("turn") or {}).get("id")
            requests, resolved, texts = [], [], []
            status = None
            deadline = time.monotonic() + 240
            while time.monotonic() < deadline:
                try:
                    event = server.events.get(timeout=5)
                except queue.Empty:
                    continue
                if event is None:
                    break
                method = event.get("method")
                if isinstance(event.get("id"), (int, str)) and method:
                    requests.append({"id": event["id"], "method": method, "params": event.get("params"),
                                     "at": round(time.monotonic(), 1)})
                    if interrupt:
                        server.request("turn/interrupt", {"threadId": thread_id, "turnId": turn_id}, timeout=30.0)
                    elif answer == "error":
                        server.respond_error(event["id"], "not supported by coding-wand")
                    elif answer is not None:
                        if hold:
                            time.sleep(hold)
                            record["queued_while_held"] = server.events.qsize()
                        server._write({"id": event["id"], "result": answer(event.get("params") or {})})
                    else:
                        server.respond_error(event["id"], "probe: no answer planned")
                    continue
                params_ = event.get("params") or {}
                if method == "serverRequest/resolved":
                    resolved.append({**params_, "at": round(time.monotonic(), 1)})
                item = params_.get("item") or {}
                if method == "item/completed" and item.get("type") == "agentMessage" and params_.get("threadId") == thread_id:
                    texts.append({k: item.get(k) for k in ("text", "phase", "delivery", "questions")})
                if method == "turn/completed" and (params_.get("turn") or {}).get("id") == turn_id:
                    status = (params_.get("turn") or {}).get("status")
                    record["turn_error"] = (params_.get("turn") or {}).get("error")
                    break
            record.update(server_requests=requests, resolved=resolved, turn_status=status, agent_messages=texts)
            found = sorted((Path.home() / ".codex" / "sessions").rglob(f"*{thread_id}.jsonl")) if thread_id else []
            items = []
            calls: set = set()
            for line in found[0].read_text(encoding="utf-8").splitlines() if found else ():
                payload = json.loads(line).get("payload") or {}
                kind = payload.get("type")
                if kind in ("function_call", "custom_tool_call") and "request_user_input" in json.dumps(payload):
                    calls.add(payload.get("call_id"))
                    items.append({k: payload.get(k) for k in ("type", "name", "arguments", "input")})
                elif kind in ("function_call_output", "custom_tool_call_output") and payload.get("call_id") in calls:
                    items.append({k: payload.get(k) for k in ("type", "output")})
                elif kind == "turn_aborted":
                    items.append({k: payload.get(k) for k in ("type", "reason")})
            record["rollout_question_items"] = items
        except Exception as exc:
            record["exception"] = repr(exc)
        finally:
            server.close()
            raw.close()
        summary[name] = record
        print(f"== {name}\n" + json.dumps(record, indent=1, ensure_ascii=False)[:5000], flush=True)

    def labels(values: dict):
        return lambda params: {"answers": {q["id"]: {"answers": values.get(q["id"], ["?"])} for q in params["questions"]}}

    step("tools", TOOLS, plan=False)
    step("plantools", TOOLS, plan=True)
    step("default", ONE, plan=False, answer=labels({"colour": ["Blue"]}))
    step("flag", ONE, plan=False, answer=labels({"colour": ["Blue"]}),
         extra=("-c", "features.default_mode_request_user_input=true"))
    step("answer", ONE, plan=True, answer=labels({"colour": ["Blue"]}))
    step("multi", TWO, plan=True, answer=labels({"colour": ["Green with white text"], "size": ["Large"]}))
    step("error", ONE, plan=True, answer="error")
    step("bot", ONE, plan=True, answer=lambda params: plain_answers(params, "en"))
    step("interrupt", ONE, plan=True, interrupt=True)
    step("hold", ONE, plan=True, answer=labels({"colour": ["Red"]}), hold=75)
    step("async", ASYNC, plan=False, answer=labels({}))
    step("both", BOTH, plan=True, answer=labels({"colour": ["Blue"]}))
    kept = out / "summary.json"
    earlier = json.loads(kept.read_text()) if kept.is_file() else {}
    kept.write_text(json.dumps({**earlier, **summary}, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
