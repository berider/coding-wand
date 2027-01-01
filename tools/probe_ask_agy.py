#!/usr/bin/env python3
"""Antigravity `agy acp`: what reaches an ACP client when the model asks the user a question.

  PYTHONPATH=src .venv/bin/python tools/probe_ask_agy.py --ipv4 [--agy PATH] [--only none,accept,...] [--out DIR]

Real agy, real account, the cheapest model the config options offer at the lowest thought level;
auto-update off and the Bot's IPv4 relay as in tools/probe_agy_acp.py (whose client it reuses).
The model is told to ask one question with its own question tool. Reported, not judged:

  init     `initialize` with and without `clientCapabilities.elicitation.form`: agentCapabilities, agentInfo
  none     no elicitation capability (the Bot's initialize today): which requests / updates come
  accept   elicitation announced: the `elicitation/create` request, answered accept with content
  multi    two questions, one multi-select: the requested schema, answered accept
  decline  answered `{"action": "decline"}`
  cancel   answered `{"action": "cancel"}`
  error    answered with a JSON-RPC error (what the Bot answers any unknown request with)
  stop     `session/cancel` while the request is open (no answer): stopReason, what follows
  hold     left open 75 s, then accepted: does agy give up first?
  chat     no elicitation capability, then a second prompt "2": does it answer the question left pending?
  multi2   two questions answered by key: q1 "1", q2 ["1", "3"]
  other    q1 "2" and q1_other "Purple" together: which wins?

Raw JSON-RPC (addresses masked) goes to --out/acp-raw.log; a summary to --out/summary.json.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from probe_agy_acp import Acp, drain, short
from coding_wand.acp_client import CLIENT_CAPABILITIES
from coding_wand.ipv4_relay import Ipv4Relay

ONE = ("Use your tool for asking the user a question (not plain text) right now, before anything else: ask "
       "\"Which colour should the button be?\" with the options Red and Blue. After I answer, reply with "
       "exactly what the tool returned to you, verbatim, and nothing else. If you have no such tool, reply NO-TOOL.")
TWO = ("Use your tool for asking the user questions (not plain text) right now, asking two questions at once: "
       "(1) \"Which colour?\" with options Red and Blue; (2) \"Which sections?\" with options Intro, Summary, "
       "Appendix, where several may be chosen. After I answer, reply with exactly what the tool returned to you, "
       "verbatim, and nothing else.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--agy", default=os.path.expanduser("~/.local/bin/agy"))
    parser.add_argument("--ipv4", action="store_true")
    parser.add_argument("--only", default="init,none,accept,multi,decline,cancel,error,stop,hold,chat,multi2,other")
    parser.add_argument("--out", default=".scratch/ask-probe-agy")
    args = parser.parse_args()
    only = set(args.only.split(","))
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    log = open(out / "acp-raw.log", "a", encoding="utf-8")
    work = Path(tempfile.mkdtemp(prefix="zcb-ask-agy-"))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("WAND_", "ZCB_"))}
    env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    relay = None
    if args.ipv4:
        relay = Ipv4Relay()
        relay.start()
        for key in ("HTTPS_PROXY", "https_proxy"):
            env[key] = relay.url
    acp_args = [args.agy, "acp", "--add-dir", str(work), "--disable-telemetry"]
    summary: dict[str, Any] = {}
    with_form = {**CLIENT_CAPABILITIES, "elicitation": {"form": {}}}

    def spawn(caps: dict) -> tuple[Acp, dict]:
        acp = Acp(acp_args, cwd=str(work), env=env, log=log)
        init = acp.request("initialize", {"protocolVersion": 1, "clientCapabilities": caps,
                                          "clientInfo": {"name": "zcb-probe", "version": "0"}})
        return acp, init.get("result") or {}

    def new_session(acp: Acp) -> str:
        result = acp.request("session/new", {"cwd": str(work), "mcpServers": []}, timeout=90).get("result") or {}
        session = result["sessionId"]
        for option in result.get("configOptions") or []:
            values = [v.get("value") for v in option.get("options") or [] if isinstance(v, dict)]
            want = None
            if option.get("category") == "model":
                want = next((v for v in values if isinstance(v, str) and "hydrogen" in v), None)
            elif option.get("category") in ("thought_level", "model_config"):
                want = next((v for v in values if isinstance(v, str) and v.lower() in ("low", "minimal")), None)
            if want:
                acp.request("session/set_config_option", {"sessionId": session, "configId": option.get("id"), "value": want}, timeout=30)
        return session

    def prompt(acp: Acp, session: str, text: str, answer, *, stop: bool = False, hold: float = 0) -> dict:
        rid, waiter = acp.start("session/prompt", {"sessionId": session, "prompt": [{"type": "text", "text": text}]})
        seen: dict[str, int] = {}
        updates: list = []
        asks: list = []
        response = None
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            try:
                response = waiter.get(timeout=0.2)
                break
            except queue.Empty:
                pass
            drain(acp, seen, updates)
            try:
                ask = acp.asks.get_nowait()
            except queue.Empty:
                continue
            asks.append({"method": ask.get("method"), "params": ask.get("params"), "at": round(time.monotonic(), 1)})
            if ask.get("method") == "session/request_permission":
                options = (ask.get("params") or {}).get("options") or []
                pick = next((o for o in options if o.get("kind") == "allow_once"), options[0] if options else None)
                acp.respond(ask["id"], {"outcome": {"outcome": "selected", "optionId": pick.get("optionId")}}
                            if pick else {"outcome": {"outcome": "cancelled"}})
                continue
            if stop:
                acp.notify("session/cancel", {"sessionId": session})
                continue
            if hold:
                time.sleep(hold)
            reply = answer(ask.get("params") or {})
            if reply == "error":
                acp._send({"jsonrpc": "2.0", "id": ask["id"],
                           "error": {"code": -32601, "message": f"{ask.get('method')} is not supported by this client"}})
            else:
                acp.respond(ask["id"], reply)
        drain(acp, seen, updates)
        text_out = "".join((u.get("content") or {}).get("text", "") for u in updates
                           if u.get("sessionUpdate") == "agent_message_chunk" and isinstance(u.get("content"), dict))
        tools = [{k: u.get(k) for k in ("sessionUpdate", "toolCallId", "title", "kind", "status", "rawInput", "rawOutput", "content")
                  if k in u} for u in updates if u.get("sessionUpdate") in ("tool_call", "tool_call_update")]
        return {"response": response, "updates_seen": seen, "asks": asks, "tool_updates": tools[:12], "text": text_out}

    def accept_first(values: dict):
        def reply(params: dict) -> dict:
            props = list(((params.get("requestedSchema") or {}).get("properties") or {}).items())
            content = {}
            for index, (key, schema) in enumerate(props):
                value = values.get(index)
                if value is None:
                    continue
                content[key] = value(schema) if callable(value) else value
            return {"action": "accept", "content": content}
        return reply

    def first_option(schema: dict):
        options = schema.get("enum") or [o.get("const") for o in schema.get("oneOf") or []]
        return options[-1] if options else "Blue"

    def two_options(schema: dict):
        items = schema.get("items") or {}
        options = items.get("enum") or [o.get("const") for o in items.get("anyOf") or []]
        return options[:2] if schema.get("type") == "array" else first_option(schema)

    def run(name: str, caps: dict, text: str, answer, *, then: str | None = None, **kw) -> None:
        if name not in only:
            return
        acp, init = spawn(caps)
        try:
            session = new_session(acp)
            record = prompt(acp, session, text, answer, **kw)
            if then:
                record["then"] = prompt(acp, session, then, answer)
            record["agentInfo"] = init.get("agentInfo")
        except Exception as exc:
            record = {"exception": repr(exc)}
        finally:
            acp.close()
        summary[name] = record
        print(f"== {name}\n" + short(record, 6000), flush=True)

    try:
        if "init" in only:
            for label, caps in (("bot", CLIENT_CAPABILITIES), ("form", with_form)):
                acp, init = spawn(caps)
                acp.close()
                summary[f"init-{label}"] = {"agentInfo": init.get("agentInfo"), "agentCapabilities": init.get("agentCapabilities")}
                print(f"== init {label}: " + short(summary[f"init-{label}"], 1500), flush=True)
        run("none", CLIENT_CAPABILITIES, ONE, lambda params: "error")
        run("accept", with_form, ONE, accept_first({0: first_option}))
        run("multi", with_form, TWO, accept_first({0: "Green with white text", 1: two_options}))
        run("decline", with_form, ONE, lambda params: {"action": "decline"})
        run("cancel", with_form, ONE, lambda params: {"action": "cancel"})
        run("error", with_form, ONE, lambda params: "error")
        run("stop", with_form, ONE, None, stop=True)
        run("hold", with_form, ONE, accept_first({0: first_option}), hold=75)
        run("chat", CLIENT_CAPABILITIES, ONE, lambda params: "error", then="2")
        run("multi2", with_form, TWO, lambda params: {"action": "accept", "content": {"q1": "1", "q2": ["1", "3"]}})
        run("other", with_form, ONE, lambda params: {"action": "accept", "content": {"q1": "2", "q1_other": "Purple"}})
    finally:
        if relay is not None:
            relay.stop()
        kept = out / "summary.json"
        earlier = json.loads(kept.read_text()) if kept.is_file() else {}
        kept.write_text(json.dumps({**earlier, **summary}, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
