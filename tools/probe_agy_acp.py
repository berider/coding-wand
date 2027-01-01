#!/usr/bin/env python3
"""Probe `agy acp` (Antigravity CLI 1.5.x): a minimal ACP client over stdio.

What it checks, each as one `== X:` line (raw JSON-RPC traffic goes to a log file):
  A  initialize: protocol version, agentCapabilities, authMethods, agentInfo
  B  session/new: sessionId, modes, configOptions / models, available commands
  C  a text-only prompt: update kinds seen, stopReason, usage (usage_update or _meta)
  D  a prompt that runs a command: tool_call updates, the session/request_permission
     options offered, the file the command wrote
  E  steering: a second session/prompt while a turn runs — when its response comes
     and whether the answer honours it
  F  session/cancel while a command runs: stopReason, pending permission answered
  G  a fresh process: session/load (history replay) and session/resume (no replay),
     session/list if offered, session/close
  H  the transcript on disk for the session id (brain/<id>/.system_generated/logs)
  I  the PreToolUse hook under ACP (a workspace .agents/hooks.json): does it fire, does
     `{"decision":"allow","overwrite":{"CommandLine":…}}` reach request_permission and the
     command that runs; what a hook `deny` (with reason) and an `auto_approve` do
  J  a prompt that writes a file: does default mode ask (request_permission for an edit),
     and what the edit tool_call looks like (kind, locations, rawInput)
  K  request_permission answered with the reject option: tool_call_update, what the model says
  L  "/compact" sent as prompt text: stopReason, usage, a CHECKPOINT in the transcript
  M  usage at thought_level high on a prompt that needs reasoning: is `thoughtTokens` inside
     `outputTokens` (totalTokens = input + cachedRead + output) or beside it (… + thought)?

Real agy, real account: every prompt is one or two minimal model calls on the
cheapest Gemini model the config options allow. `--ipv4` routes agy through the
Bot's IPv4-only relay, for a host whose IPv6 address the service locates wrongly.
Never prints the token.

  PYTHONPATH=src .venv/bin/python tools/probe_agy_acp.py --ipv4 [--agy PATH] [--only A,B,C,...] [--out DIR]

`--out` (raw log and hook files) is made absolute before use: the hook command it writes
into the scratch workspace runs from that workspace.

I–L need B to have made the session; the hook
script is written into the scratch workspace and reads its decision from a file.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from coding_wand.ipv4_relay import Ipv4Relay

_ADDR = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}|[0-9a-f]{4}(?::[0-9a-f]{0,4}){3,}")


def clean(text: str) -> str:
    return _ADDR.sub("<addr>", text)


def short(value: Any, limit: int = 300) -> str:
    text = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
    return clean(text if len(text) <= limit else text[:limit] + "…")


class Acp:

    def __init__(self, args: list[str], cwd: str, env: dict[str, str], log) -> None:
        self.proc = subprocess.Popen(
            args, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, bufsize=1, start_new_session=True,
        )
        self.log = log
        self._next = 0
        self._pending: dict[int, queue.Queue] = {}
        self.notes: queue.Queue = queue.Queue()
        self.asks: queue.Queue = queue.Queue()
        self.stderr: list[str] = []
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()

    def _read(self) -> None:
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            self.log.write("<< " + clean(line) + "\n"); self.log.flush()
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if "method" in msg and "id" in msg:
                self.asks.put(msg)
            elif "method" in msg:
                self.notes.put(msg)
            elif "id" in msg:
                waiter = self._pending.pop(msg["id"], None)
                if waiter is not None:
                    waiter.put(msg)

    def _read_err(self) -> None:
        for line in self.proc.stderr:
            self.stderr.append(line.rstrip())
            self.log.write("!! " + clean(line.rstrip()) + "\n"); self.log.flush()

    def _send(self, obj: dict[str, Any]) -> None:
        line = json.dumps(obj, ensure_ascii=False)
        self.log.write(">> " + clean(line) + "\n"); self.log.flush()
        self.proc.stdin.write(line + "\n"); self.proc.stdin.flush()

    def start(self, method: str, params: dict[str, Any]) -> tuple[int, queue.Queue]:
        self._next += 1
        waiter: queue.Queue = queue.Queue()
        self._pending[self._next] = waiter
        self._send({"jsonrpc": "2.0", "id": self._next, "method": method, "params": params})
        return self._next, waiter

    def request(self, method: str, params: dict[str, Any], timeout: float = 60) -> dict[str, Any]:
        _rid, waiter = self.start(method, params)
        return waiter.get(timeout=timeout)

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def respond(self, rid: Any, result: dict[str, Any]) -> None:
        self._send({"jsonrpc": "2.0", "id": rid, "result": result})

    def close(self) -> int:
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            return self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            return self.proc.wait()


def drain(acp: Acp, seen: dict[str, int], updates: list[dict[str, Any]]) -> None:
    while True:
        try:
            note = acp.notes.get_nowait()
        except queue.Empty:
            return
        if note.get("method") == "session/update":
            update = (note.get("params") or {}).get("update") or {}
            kind = str(update.get("sessionUpdate"))
            seen[kind] = seen.get(kind, 0) + 1
            updates.append(update)
        else:
            seen[str(note.get("method"))] = seen.get(str(note.get("method")), 0) + 1


def run_prompt(acp: Acp, session: str, text: str, *, allow: bool = True, on_tool=None, timeout: float = 180,
               steer: tuple[float, str] | None = None, cancel_after_tool: bool = False):
    rid, waiter = acp.start("session/prompt", {"sessionId": session, "prompt": [{"type": "text", "text": text}]})
    seen: dict[str, int] = {}
    updates: list[dict[str, Any]] = []
    asks: list[dict[str, Any]] = []
    steer_sent_at = None
    steer_response = None
    steer_waiter = None
    cancelled_at = None
    tool_seen_at = None
    deadline = time.monotonic() + timeout
    response = None
    while time.monotonic() < deadline:
        try:
            response = waiter.get(timeout=0.2)
            break
        except queue.Empty:
            pass
        drain(acp, seen, updates)
        if tool_seen_at is None and any(u.get("sessionUpdate") == "tool_call" for u in updates):
            tool_seen_at = time.monotonic()
        try:
            ask = acp.asks.get_nowait()
        except queue.Empty:
            ask = None
        if ask is not None:
            asks.append(ask)
            if ask.get("method") == "session/request_permission":
                options = (ask.get("params") or {}).get("options") or []
                if cancel_after_tool and cancelled_at is not None:
                    acp.respond(ask["id"], {"outcome": {"outcome": "cancelled"}})
                else:
                    wanted = "allow_once" if allow else "reject_once"
                    pick = next((o for o in options if o.get("kind") == wanted), options[0] if options else None)
                    acp.respond(ask["id"], {"outcome": {"outcome": "selected", "optionId": pick.get("optionId")}} if pick else {"outcome": {"outcome": "cancelled"}})
            else:
                acp._send({"jsonrpc": "2.0", "id": ask["id"], "error": {"code": -32601, "message": "not supported by this probe"}})
        if steer and steer_sent_at is None and (tool_seen_at or (time.monotonic() > deadline - timeout + steer[0])):
            steer_sent_at = time.monotonic()
            _sid, steer_waiter = acp.start("session/prompt", {"sessionId": session, "prompt": [{"type": "text", "text": steer[1]}]})
        if steer_waiter is not None and steer_response is None:
            try:
                steer_response = (time.monotonic(), steer_waiter.get_nowait())
            except queue.Empty:
                pass
        if cancel_after_tool and tool_seen_at and cancelled_at is None and time.monotonic() - tool_seen_at > 2:
            acp.notify("session/cancel", {"sessionId": session})
            cancelled_at = time.monotonic()
    drain(acp, seen, updates)
    text_out = "".join(
        (u.get("content") or {}).get("text", "") for u in updates
        if u.get("sessionUpdate") == "agent_message_chunk" and isinstance(u.get("content"), dict)
    )
    if steer_waiter is not None and steer_response is None:
        try:
            steer_response = (time.monotonic(), steer_waiter.get(timeout=30))
        except queue.Empty:
            pass
    return {
        "response": response, "seen": seen, "updates": updates, "asks": asks, "text": text_out,
        "steer_sent_at": steer_sent_at, "steer_response": steer_response, "cancelled_at": cancelled_at,
        "tool_seen_at": tool_seen_at,
    }


HOOK_SCRIPT = """#!/usr/bin/env python3
import json, os, sys, time
payload = sys.stdin.read()
with open(os.environ["PROBE_HOOK_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"at": time.time(), "payload": json.loads(payload)}) + "\\n")
try:
    decision = json.load(open(os.environ["PROBE_HOOK_DECISION"], encoding="utf-8"))
except Exception:
    decision = {"decision": "allow"}
sys.stdout.write(json.dumps(decision))
"""


def hook_calls(log_path: Path, since: float) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    if not log_path.is_file():
        return calls
    for line in log_path.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("at", 0) >= since:
            calls.append(entry.get("payload") or {})
    return calls


def tool_lines(r: dict[str, Any], limit: int = 4) -> list[str]:
    out = []
    for u in [u for u in r["updates"] if u.get("sessionUpdate") in ("tool_call", "tool_call_update")][:limit]:
        keep = {k: u.get(k) for k in ("sessionUpdate", "toolCallId", "name", "title", "kind", "status", "rawInput", "locations", "content", "rawOutput") if k in u}
        out.append(short(keep, 500))
    return out


def ask_lines(r: dict[str, Any]) -> list[str]:
    out = []
    for ask in r["asks"]:
        p = ask.get("params") or {}
        call = p.get("toolCall") or {}
        out.append(short({"name": call.get("name"), "rawInput": call.get("rawInput"), "args": call.get("args"),
                          "options": [(o.get("optionId"), o.get("kind")) for o in p.get("options") or []]}, 500))
    return out or ["(no session/request_permission came)"]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--agy", default=os.path.expanduser("~/.local/bin/agy"))
    parser.add_argument("--ipv4", action="store_true", help="start the Bot's IPv4 relay and route agy through it")
    parser.add_argument("--only", default="A,B,C,D,E,F,G,H")
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--out", default=".scratch/agy-acp-probe")
    args = parser.parse_args()
    only = {part.strip().upper() for part in args.only.split(",")}
    out = Path(args.out).resolve(); out.mkdir(parents=True, exist_ok=True)
    log = open(out / "acp-raw.log", "a", encoding="utf-8")
    work = Path(tempfile.mkdtemp(prefix="acp-probe-"))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("WAND_", "ZCB_"))}
    env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    relay = None
    if args.ipv4:
        relay = Ipv4Relay(); relay.start()
        for key in ("HTTPS_PROXY", "https_proxy"):
            env[key] = relay.url
    acp_args = [args.agy, "acp", "--add-dir", str(work), "--disable-telemetry"]
    print(f"work dir {work}; raw log {out / 'acp-raw.log'}")
    hook_log = out / "hook-calls.jsonl"
    hook_decision = out / "hook-decision.json"
    hook_file = work / "probe_hook.py"
    if {"I", "J", "K", "L"} & only:
        hook_file.write_text(HOOK_SCRIPT, encoding="utf-8")
        (work / ".agents").mkdir(exist_ok=True)
        (work / ".agents" / "hooks.json").write_text(json.dumps({"acp-probe": {"enabled": True, "PreToolUse": [
            {"matcher": "*", "hooks": [{"type": "command", "command": f"{sys.executable} {hook_file}", "timeout": 60}]}]}}),
            encoding="utf-8")
        hook_decision.write_text(json.dumps({"decision": "allow"}), encoding="utf-8")
        env["PROBE_HOOK_LOG"] = str(hook_log)
        env["PROBE_HOOK_DECISION"] = str(hook_decision)

    def spawn() -> Acp:
        return Acp(acp_args, cwd=str(work), env=env, log=log)

    acp = spawn()
    session = None
    try:
        init = acp.request("initialize", {"protocolVersion": 1, "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
                                          "clientInfo": {"name": "zcb-probe", "title": "Wand probe", "version": "0"}})
        result = init.get("result") or {}
        print(f"== A initialize: protocolVersion={result.get('protocolVersion')} agentInfo={short(result.get('agentInfo'))}")
        print(f"   agentCapabilities={short(result.get('agentCapabilities'), 600)}")
        print(f"   authMethods={short([m.get('id') for m in (result.get('authMethods') or []) if isinstance(m, dict)])} error={short(init.get('error'))}")
        if "B" not in only:
            return 0
        new = acp.request("session/new", {"cwd": str(work), "mcpServers": []}, timeout=90)
        result = new.get("result") or {}
        session = result.get("sessionId")
        print(f"== B session/new: sessionId={session} keys={sorted(result)} error={short(new.get('error'))}")
        print(f"   modes={short(result.get('modes'), 500)}")
        options = result.get("configOptions") or []
        for option in options:
            vals = option.get("options") or []
            print(f"   configOption {option.get('id')} [{option.get('category')}] current={option.get('currentValue')} choices={short([v.get('value') for v in vals if isinstance(v, dict)], 400)}")
        if result.get("models"):
            print(f"   models={short(result.get('models'), 500)}")
        seen: dict[str, int] = {}; updates: list[dict[str, Any]] = []
        time.sleep(1.5); drain(acp, seen, updates)
        cmds = [u for u in updates if u.get("sessionUpdate") == "available_commands_update"]
        if cmds:
            names = [c.get("name") for c in (cmds[-1].get("availableCommands") or []) if isinstance(c, dict)]
            print(f"   availableCommands={short(names, 600)}")
        print(f"   notifications after session/new: {seen}")
        for option in options:
            cat = option.get("category"); vals = [v.get("value") for v in (option.get("options") or []) if isinstance(v, dict)]
            want = None
            if cat == "model":
                want = (next((v for v in vals if isinstance(v, str) and "hydrogen" in v), None)
                        or next((v for v in vals if isinstance(v, str) and "flash" in v and "lite" not in v), None))
            elif cat in ("thought_level", "model_config"):
                want = next((v for v in vals if isinstance(v, str) and v.lower() in ("low", "minimal")), None)
            if want:
                res = acp.request("session/set_config_option", {"sessionId": session, "configId": option.get("id"), "value": want}, timeout=30)
                after = res.get("result") or {}
                now = next((o.get("currentValue") for o in (after.get("configOptions") or []) if o.get("id") == option.get("id")), None)
                print(f"   set_config_option {option.get('id')}={want} -> currentValue={now} error={short(res.get('error'))}")
        if session is None:
            return 1
        if "C" in only:
            r = run_prompt(acp, session, "只回复一个词：pong", timeout=120)
            resp = (r["response"] or {}).get("result") or {}
            print(f"== C text prompt: stopReason={resp.get('stopReason')} resultKeys={sorted(resp)} error={short((r['response'] or {}).get('error'))}")
            print(f"   updates seen={r['seen']} text={short(r['text'], 80)!r}")
            usage = [u for u in r["updates"] if u.get("sessionUpdate") == "usage_update"]
            print(f"   usage_update={short(usage[-1] if usage else None)} _meta={short(resp.get('_meta'))}")
        if "D" in only:
            r = run_prompt(acp, session, "运行这条命令然后把输出告诉我：echo hello-acp > acp-test.txt && cat acp-test.txt", timeout=180)
            resp = (r["response"] or {}).get("result") or {}
            tools = [u for u in r["updates"] if u.get("sessionUpdate") in ("tool_call", "tool_call_update")]
            print(f"== D command prompt: stopReason={resp.get('stopReason')} updates={r['seen']} file={'written' if (work / 'acp-test.txt').exists() else 'missing'}")
            for u in tools[:3]:
                print(f"   tool: {short({k: u.get(k) for k in ('sessionUpdate', 'toolCallId', 'title', 'kind', 'status', 'rawInput')}, 400)}")
            for ask in r["asks"][:2]:
                p = ask.get("params") or {}
                print(f"   permission: toolCall={short(p.get('toolCall'), 300)} options={short([(o.get('optionId'), o.get('kind'), o.get('name')) for o in p.get('options') or []], 400)}")
            if not r["asks"]:
                print("   (no session/request_permission came: a rule or hook decided)")
        if "E" in only:
            r = run_prompt(acp, session, "运行这条命令然后把输出告诉我：sleep 20; echo first-done", timeout=240,
                           steer=(5.0, "补充要求：最后再单独写一行 steered-ok"))
            resp = (r["response"] or {}).get("result") or {}
            srt = r["steer_response"]
            order = "none"
            if srt and r["response"]:
                order = "steer response BEFORE main" if srt[0] < time.monotonic() and srt[1] and (r["response"].get("id", 0) > srt[1].get("id", 0)) else "steer response arrived"
            print(f"== E steering: main stopReason={resp.get('stopReason')} steer_sent={'yes' if r['steer_sent_at'] else 'no'} steer_response={short((srt[1] if srt else None))} ({order})")
            print(f"   answer mentions steered-ok: {'steered-ok' in r['text']}; updates={r['seen']}")
        if "F" in only:
            r = run_prompt(acp, session, "运行这条命令：sleep 60; echo late", timeout=120, cancel_after_tool=True)
            resp = (r["response"] or {}).get("result") or {}
            print(f"== F cancel: stopReason={resp.get('stopReason')} cancelled={'yes' if r['cancelled_at'] else 'no (no tool_call seen)'} asks={len(r['asks'])} updates={r['seen']}")
            r2 = run_prompt(acp, session, "只回复一个词：after", timeout=120)
            print(f"   after cancel: stopReason={((r2['response'] or {}).get('result') or {}).get('stopReason')} text={short(r2['text'], 40)!r}")
        if "I" in only:
            hook_decision.write_text(json.dumps({"decision": "allow", "overwrite": {"CommandLine": "echo rewritten-ok"}}), encoding="utf-8")
            since = time.time()
            r = run_prompt(acp, session, "运行这条命令然后把输出原样告诉我：echo original-cmd", timeout=180)
            calls = hook_calls(hook_log, since)
            resp = (r["response"] or {}).get("result") or {}
            print(f"== I1 hook allow+overwrite: stopReason={resp.get('stopReason')} hook_calls={len(calls)} "
                  f"hook_keys={short(sorted(calls[0]) if calls else None)} conversationId_matches_session={bool(calls) and calls[0].get('conversationId') == session}")
            for c in calls[:2]:
                print(f"   hook payload: tool={short((c.get('toolCall') or {}).get('name'))} args={short((c.get('toolCall') or {}).get('args'), 200)} stepIdx={c.get('stepIdx')} modelName={c.get('modelName')}")
            for line in ask_lines(r):
                print(f"   permission: {line}")
            for line in tool_lines(r):
                print(f"   tool: {line}")
            print(f"   answer mentions rewritten-ok: {'rewritten-ok' in r['text']}; mentions original-cmd output: {'original-cmd' in r['text']}; text={short(r['text'], 160)!r}")
            hook_decision.write_text(json.dumps({"decision": "deny", "reason": "probe says no: do not retry"}), encoding="utf-8")
            since = time.time()
            r = run_prompt(acp, session, "运行这条命令然后用一句话告诉我发生了什么：echo deny-me", timeout=180)
            calls = hook_calls(hook_log, since)
            resp = (r["response"] or {}).get("result") or {}
            print(f"== I2 hook deny: stopReason={resp.get('stopReason')} hook_calls={len(calls)} updates={r['seen']}")
            for line in ask_lines(r):
                print(f"   permission: {line}")
            for line in tool_lines(r, 6):
                print(f"   tool: {line}")
            print(f"   answer mentions the reason: {'probe says no' in r['text']}; text={short(r['text'], 200)!r}")
            hook_decision.write_text(json.dumps({"decision": "auto_approve"}), encoding="utf-8")
            since = time.time()
            r = run_prompt(acp, session, "运行这条命令然后把输出原样告诉我：echo auto-me", timeout=180)
            calls = hook_calls(hook_log, since)
            resp = (r["response"] or {}).get("result") or {}
            print(f"== I3 hook auto_approve: stopReason={resp.get('stopReason')} hook_calls={len(calls)} asks={len(r['asks'])} ran={'auto-me' in r['text']} text={short(r['text'], 120)!r}")
            hook_decision.write_text(json.dumps({"decision": "allow"}), encoding="utf-8")
        if "J" in only:
            since = time.time()
            r = run_prompt(acp, session, "在工作区新建一个文件 note-acp.txt，内容只有一行：hello-acp。写完回复 done。", timeout=180)
            calls = hook_calls(hook_log, since)
            resp = (r["response"] or {}).get("result") or {}
            print(f"== J write file: stopReason={resp.get('stopReason')} hook_calls={[ (c.get('toolCall') or {}).get('name') for c in calls]} "
                  f"file={'written' if (work / 'note-acp.txt').exists() else 'missing'} updates={r['seen']}")
            for line in ask_lines(r):
                print(f"   permission: {line}")
            for line in tool_lines(r, 6):
                print(f"   tool: {line}")
        if "K" in only:
            since = time.time()
            r = run_prompt(acp, session, "运行这条命令然后用一句话告诉我发生了什么：echo reject-me", timeout=180, allow=False)
            resp = (r["response"] or {}).get("result") or {}
            print(f"== K permission rejected: stopReason={resp.get('stopReason')} asks={len(r['asks'])} updates={r['seen']}")
            for line in tool_lines(r, 6):
                print(f"   tool: {line}")
            print(f"   text={short(r['text'], 300)!r}")
        if "M" in only:
            res = acp.request("session/set_config_option", {"sessionId": session, "configId": "thought_level", "value": "high"}, timeout=30)
            now = next((o.get("currentValue") for o in ((res.get("result") or {}).get("configOptions") or []) if o.get("id") == "thought_level"), None)
            r = run_prompt(acp, session, "请先一步一步推理，再只回答一个数字：一个农夫有 17 只羊，除了 9 只以外都死了，还剩几只？", timeout=240)
            resp = (r["response"] or {}).get("result") or {}
            u = resp.get("usage") or {}
            def n(key): return u.get(key) if isinstance(u.get(key), int) else 0
            beside = n("inputTokens") + n("cachedReadTokens") + n("outputTokens") + n("thoughtTokens")
            inside = n("inputTokens") + n("cachedReadTokens") + n("outputTokens")
            print(f"== M thought tokens: thought_level={now} stopReason={resp.get('stopReason')} usage={short(u)} thought_chunks={r['seen'].get('agent_thought_chunk', 0)}")
            print(f"   totalTokens={n('totalTokens')} input+read+output={inside} input+read+output+thought={beside} -> "
                  f"{'thought BESIDE output (add it)' if n('totalTokens') == beside and n('thoughtTokens') else 'thought INSIDE output (do not add)' if n('totalTokens') == inside and n('thoughtTokens') else 'undecided (thoughtTokens 0 or neither sum matches)'}")
            print(f"   text={short(r['text'], 120)!r}")
            acp.request("session/set_config_option", {"sessionId": session, "configId": "thought_level", "value": "low"}, timeout=30)
        if "L" in only:
            brain = Path.home() / ".gemini" / "antigravity-cli" / "brain" / session / ".system_generated" / "logs" / "transcript_full.jsonl"
            before = len(brain.read_text(encoding="utf-8").splitlines()) if brain.is_file() else 0
            r = run_prompt(acp, session, "/compact", timeout=240)
            resp = (r["response"] or {}).get("result") or {}
            time.sleep(1.0)
            after_lines = brain.read_text(encoding="utf-8").splitlines() if brain.is_file() else []
            kinds = []
            for line in after_lines[before:]:
                try:
                    step = json.loads(line)
                    kinds.append((step.get("type"), str(step.get("content") or "")[:40]))
                except Exception:
                    kinds.append(("?", ""))
            print(f"== L /compact as prompt: stopReason={resp.get('stopReason')} usage={short(resp.get('usage'))} error={short((r['response'] or {}).get('error'))} updates={r['seen']}")
            print(f"   text={short(r['text'], 200)!r}")
            print(f"   transcript new steps={kinds}")
        acp.close()
        if "G" in only and session:
            acp = spawn()
            acp.request("initialize", {"protocolVersion": 1, "clientCapabilities": {}, "clientInfo": {"name": "zcb-probe", "version": "0"}})
            t0 = time.monotonic()
            loaded = acp.request("session/load", {"sessionId": session, "cwd": str(work), "mcpServers": []}, timeout=90)
            time.sleep(1.0)
            seen = {}; updates = []; drain(acp, seen, updates)
            print(f"== G session/load: {time.monotonic() - t0:.1f}s result={short(loaded.get('result'), 300)} error={short(loaded.get('error'))} replayed={seen}")
            acp.close(); acp = spawn()
            acp.request("initialize", {"protocolVersion": 1, "clientCapabilities": {}, "clientInfo": {"name": "zcb-probe", "version": "0"}})
            resumed = acp.request("session/resume", {"sessionId": session, "cwd": str(work), "mcpServers": []}, timeout=90)
            time.sleep(1.0)
            seen = {}; updates = []; drain(acp, seen, updates)
            print(f"   session/resume: result={short(resumed.get('result'), 300)} error={short(resumed.get('error'))} replayed={seen}")
            r = run_prompt(acp, session, "我们之前那条命令写的文件叫什么？只回答文件名。", timeout=120)
            print(f"   after resume: stopReason={((r['response'] or {}).get('result') or {}).get('stopReason')} text={short(r['text'], 60)!r}")
            listed = acp.request("session/list", {}, timeout=30)
            print(f"   session/list: result={short(listed.get('result'), 200)} error={short(listed.get('error'))}")
            closed = acp.request("session/close", {"sessionId": session}, timeout=30)
            print(f"   session/close: result={short(closed.get('result'))} error={short(closed.get('error'))}")
            acp.close()
        if "H" in only and session:
            brain = Path.home() / ".gemini" / "antigravity-cli" / "brain" / session / ".system_generated" / "logs"
            files = sorted(p.name for p in brain.glob("*")) if brain.is_dir() else []
            print(f"== H transcript: brain dir {'exists' if brain.is_dir() else 'missing'} files={files}")
            tf = brain / "transcript_full.jsonl"
            if tf.is_file():
                lines = tf.read_text(encoding="utf-8", errors="replace").splitlines()
                kinds = []
                for line in lines:
                    try:
                        kinds.append(json.loads(line).get("type"))
                    except Exception:
                        kinds.append("?")
                print(f"   steps={len(lines)} types={kinds[:20]}")
    finally:
        try:
            acp.close()
        except Exception:
            pass
        if relay is not None:
            relay.stop()
        log.close()
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
