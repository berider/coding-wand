#!/usr/bin/env python3
"""The Bot's own AntigravityRunner (ACP) against the real `agy`, signed in, a few tiny turns.

  PYTHONPATH=src .venv/bin/python tools/probe_agy_runner.py [--ipv4 | --proxy URL] [--agy PATH]
                                                          [--model BASE] [--effort LEVEL] [--only a,b,...]

Costs model turns on the signed-in account (each is one or two short prompts
on the cheapest model: gemini-4-hydrogen, thought level low, by default).
`--ipv4` starts the Bot's loopback IPv4 relay in this process and routes agy
through it (as `WAND_ANTIGRAVITY_IPV4_ONLY=1` does, for a host whose IPv6 address the
service locates wrongly); `--proxy URL` sends agy through an outbound proxy. The Bot's hook group is written into the scratch workspace's own
`.agents/hooks.json` (agy reads a workspace-level hooks.json, docs/hooks),
never into the global ~/.gemini/config/hooks.json a running Bot owns. The
runner also hands its socket to agy in `ZCB_AGY_HOOK_SOCKET`, which the hook
reads before its argument, so a global group installed by the Bot reaches
this probe's server too.

  a  auto: a command runs (the CLI's question answered allow); a file outside the
     workspace is read (one under /tmp, one under HOME: does the CLI ask?); written file seen
  b  manual: the same command waits for a person; refused with a note → the model is told why
  c  manual-allow: allowed → it runs
  d  follow-up: send_input while a turn runs → a second prompt steered in, two answers joined
  e  stop: session/cancel mid-turn → interrupted, the session still resumable
  f  wake: a foreground sleep is rewritten by the hook and woken by a follow-up
  g  side question, compaction ("/compact" as a prompt), usage, the whole model list (alone, it
     first makes a one-line conversation): a side question asked to write a file into the
     workspace must not (every tool call refused by the hook; pass = no file, an answer); the
     compaction must append a CHECKPOINT and be reported done without the "unconfirmed" note
  (w, wf, bg, bgc also print what ACP sent after the prompt's response, by kind: nothing, or
   the woken model's steps, depending on how agy holds the turn; docs/DEVELOPMENT.md §5)
  h  sub-agent, manual mode: the model delegates a file write to a sub-agent — which
     conversation id the sub-agent's hook calls carry, what the invoke_subagent tool_call
     shows, whether anyone is asked before the sub-agent's write
  w  plain delegation (gemini-4-hydrogen low, auto): one sub-agent writes a file and reports
     after the parent has answered; the turn must wait for that report and end with the
     parent's later answer (agy either answers the prompt as soon as the sub-agent starts and
     the runner waits, or keeps the prompt open itself — judged on the result either way)
  wf the same with a follow-up sent while the sub-agent is still out (it waits 20 s first): the
     follow-up is answered over ACP as a prompt of its own, then the turn goes on waiting and
     ends with the parent's answer to the report — both in the final text, each once, one read
     receipt. Sent once the runner waits (when agy answers at once) or, when agy keeps the
     prompt open, 2 s after the worker's first hook call
  bgf a follow-up while a background command runs (12 s after it shows): answered once, the
     command's output quoted, one read receipt, whoever holds the turn
  bgw the woken model first says a line, then runs a second command, then answers: the first
     reply, that line and the answer each once in the final text
  bgs /stop while a background command runs: interrupted at once, the command gone, the session
     resumes ("bgs-after")
  q  (only when named) a quiet 75 s background command: every ACP frame with its time and the
     longest silence (while agy keeps the prompt open the idle watchdog sees only ACP, hooks and
     the transcript)
  dm (only when named) a daemon, `python3 -m http.server <port>`: is it marked IsDaemon, does the
     turn end at once (idle limit lowered to 90 s for the step), is the server alive after the
     session (killed by pid)
  (bg, bgf, q also print 1f's usage: the responses', the transcript's per call, the runner's sums;
   bgf, q, dm, bgs, wf print every ACP frame with its time)
  o  Orchestrator (--orchestrator, `gemini-pro-orchestrator` by default; auto, with the probe's --effort pinned —
     it has no levels, so it must run without): three workers write a file each; pass = the
     files exist, the final text holds the parent's real summary (not just "launching…"),
     three workers started and reported, the reported model is the one selected. Prints the
     timeline: hook calls (parent / worker, tool, answer), the wait's start, the end
  o2 Orchestrator, manual: two workers, one write refused with a reason (not written, the
     reason reaches the worker's report), the other allowed (written); every file present was
     written after a hook decision. Orchestrator plans on a big model and runs several workers:
     o and o2 are one prompt each
  bg a background command (the default model, auto then manual): `sleep 25 && echo …` with a 3 s wait
     goes on as an agy task; the model is asked to say so and end its turn, and, once told it
     finished, to run one more command and quote the output. Pass = the turn stayed open past the
     command's end, the command was not killed (its output is in the answer, once), the follow-up
     command ran (auto: approved by the hook; manual: asked and allowed), the card showed the
     wait when the runner waited (not when agy keeps the prompt open instead), and the
     live context came from usage_update (with the window)
  bgc a chain (auto): the first command ends, the woken model starts a second ~20 s command
     that goes to the background too and ends its answer; the turn must hold until the second
     ends and the model has quoted both outputs
  y  follow-up while the answer is being written: the CLI answers the running prompt at
     once and still streams the rest of its text — the answer must come out whole
  i  pictures as ACP image blocks: a generated picture in the first prompt and another in a
     follow-up sent while the answer streams; the answers must name their colours, no file
     tool may have opened them, the follow-up gets one read receipt
  ib (only when named) a malformed picture: a 10-byte fake `x.png` sent as an ACP image block on purpose
     (the runner's signature check bypassed) — what agy answers (an error's code and message, or
     success) and what the runner makes of it; then the same file the normal way — it must go by
     path only (no image block) and the turn be `done`; then a picture with the PNG signature and a
     broken body, the normal way: what agy answers to it, and whether the runner, on a -32602, sends
     the prompt once more with the picture by path only and the turn ends `done`
  r  resume of an id that does not exist: the CLI's error, in its words
  rf (only when named) rule files changed between turns of one resumed conversation: AGENTS.md
     (「暗号：甲」) and GEMINI.md (「口令：一」) in the workspace, a first turn; AGENTS.md rewritten
     (乙), resumed; GEMINI.md rewritten (二), resumed; "/compact", both rewritten (丙/三), resumed.
     Prints a table: step → the marks the answer carries (and any tool call, which could have
     read the files afresh)
  x  no relay (direct): a model call without the relay, and how the runner reports a refusal

Exit 1 if a check raises; findings are printed, not judged (compare with
tests/fake_agy.py when something differs: the fake must follow the CLI).
Nothing about the relay, the environment or the token is printed.
"""
from __future__ import annotations

import argparse
import json
import struct
import zlib
import os
import re
import sys
import tempfile
import threading
import time
import types
from pathlib import Path
from typing import Callable
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from coding_wand import extra_mcp
from coding_wand import antigravity_runner as runner_module
from coding_wand.antigravity_runner import AntigravityRunner
from coding_wand.claude_runner import TurnCallbacks, PermissionAsk
from coding_wand.config import own_directory
from coding_wand.ipv4_relay import Ipv4Relay

DEFAULT_STEPS = ["a", "b", "c", "d", "e", "f", "g", "h", "w", "bg", "bgc", "bgf", "bgw", "bgs", "y", "i", "r", "x"]
EXTRA_STEPS: dict[str, Callable[[types.SimpleNamespace], None]] = {}

_ADDR = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}|[0-9a-f]{4}(?::[0-9a-f]{0,4}){3,}")


def clean(text: str) -> str:
    return _ADDR.sub("<addr>", text)


def two_colour_png(path: Path, first: tuple[int, int, int], second: tuple[int, int, int], *, across: bool) -> Path:
    width, height = (64, 32) if across else (32, 64)
    rows = b"".join(b"\x00" + b"".join(bytes(first if (x < width // 2 if across else y < height // 2) else second)
                                         for x in range(width)) for y in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--agy", default=os.path.expanduser("~/.local/bin/agy"))
    parser.add_argument("--proxy", default=os.environ.get("HTTPS_PROXY"))
    parser.add_argument("--ipv4", action="store_true", help="start the Bot's IPv4 relay and route agy through it")
    parser.add_argument("--model", default="gemini-4-hydrogen")
    parser.add_argument("--orchestrator", default="gemini-pro-orchestrator",
                        help="the Orchestrator id for o and o2, as `agy models` lists it")
    parser.add_argument("--effort", default="low")
    parser.add_argument("--only", default=",".join(DEFAULT_STEPS),
                        help="steps to run; o and o2 (Orchestrator), q, dm, ib and rf only when named")
    args = parser.parse_args()
    only = set(args.only.split(","))
    root = Path(tempfile.mkdtemp(prefix="zcb-agy-runner-"))
    work, logs = root / "work", root / "logs"
    work.mkdir(); logs.mkdir()
    print("scratch:", root)
    relay = None
    proxy = args.proxy
    if args.ipv4:
        relay = Ipv4Relay(); relay.start()
        proxy = relay.url
    mcp_key = extra_mcp.key_file(own_directory(Path.home() / ".config"))
    runner = AntigravityRunner(
        agy_bin=args.agy, agy_home=Path.home() / ".gemini" / "antigravity-cli", logs_dir=logs,
        allowed_dirs=(tempfile.gettempdir(),), hook_socket=root / "hook.sock", proxy=proxy,
        hooks_json=work / ".agents" / "hooks.json",
        extra_mcp_key=mcp_key if mcp_key is not None and mcp_key.is_file() else None,
        idle_timeout=300.0,
    )
    started_at = [time.monotonic()]
    timeline: list[str] = []

    def mark(text: str) -> None:
        timeline.append(f"{time.monotonic() - started_at[0]:6.1f}s {text}")
    activities: list[str] = []
    progress: list[str] = []
    contexts: list[tuple] = []
    asks: list[PermissionAsk] = []
    hook_calls: list[tuple[str, str, str]] = []
    original_hook = runner._hook_request

    def logged_hook(request: dict) -> dict:
        decision = original_hook(request)
        call = request.get("toolCall") if isinstance(request.get("toolCall"), dict) else {}
        hook_calls.append((str(request.get("conversationId")), str(call.get("name")), str(decision.get("decision"))))
        who = "parent" if request.get("conversationId") == conversation_box[0] else f"worker {str(request.get('conversationId'))[:8]}"
        target = (call.get("args") or {}).get("Path") or (call.get("args") or {}).get("CommandLine") or ""
        mark(f"hook {who} {call.get('name')} {clean(os.path.basename(str(target)) if target else '')} -> {decision.get('decision')}"
             f" (model {request.get('modelName')})")
        return decision

    runner._hook_request = logged_hook

    frames: list[tuple[float, str]] = []
    finals: dict[str, dict] = {}
    original_update = runner._on_update

    def logged_update(turn_id, live, update, state) -> None:
        kind = str(update.get("sessionUpdate"))
        if kind in ("tool_call", "tool_call_update"):
            raw_in = update.get("rawInput") if isinstance(update.get("rawInput"), dict) else {}
            kind += f" {update.get('status')} {clean(str(raw_in.get('CommandLine') or update.get('name') or ''))[:40]}"
            if "IsDaemon" in raw_in:
                kind += f" IsDaemon={raw_in.get('IsDaemon')}"
        elif kind == "usage_update":
            kind += f" used={update.get('used')}"
        elif kind == "agent_message_chunk":
            text = ((update.get("content") or {}).get("text") or "") if isinstance(update.get("content"), dict) else ""
            kind += f" {clean(text)[:30]!r}"
        frames.append((time.monotonic() - started_at[0], kind))
        return original_update(turn_id, live, update, state)

    runner._on_update = logged_update
    original_ask = runner._on_permission_request

    def logged_ask(turn_id, live, message) -> None:
        frames.append((time.monotonic() - started_at[0], "session/request_permission"))
        return original_ask(turn_id, live, message)

    runner._on_permission_request = logged_ask
    from coding_wand import antigravity_runner as _ar
    original_response, original_result = _ar._TurnState.on_prompt_response, _ar._TurnState.result

    def logged_response(self, message, *, more):
        result = message.get("result") if isinstance(message.get("result"), dict) else {}
        usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
        frames.append((time.monotonic() - started_at[0], f"RESPONSE {result.get('stopReason') or message.get('error')} more={more} "
                       f"usage in/read/out={usage.get('inputTokens')}/{usage.get('cachedReadTokens')}/{usage.get('outputTokens')}"))
        return original_response(self, message, more=more)

    def kept_result(self, **kwargs):
        finals[self.turn_id] = {"counts": dict(self.counts), "calls": self.calls, "waited": self.waited}
        return original_result(self, **kwargs)

    _ar._TurnState.on_prompt_response = logged_response
    _ar._TurnState.result = kept_result

    def callbacks(answer: bool | None | Callable[[PermissionAsk], bool] = None) -> TurnCallbacks:
        def on_permission(ask: PermissionAsk) -> None:
            asks.append(ask)
            print(f"   asked: {ask.tool_name} {clean(str(dict(ask.tool_input).get('CommandLine', '')))!r} id={clean(ask.request_id)} desc={clean(ask.description)!r}")
            if answer is not None:
                allow = answer(ask) if callable(answer) else answer

                def later() -> None:
                    time.sleep(1.0)
                    ok = runner.answer_permission(turn_id_box[0], ask.request_id, allow=allow, note="" if allow else "probe says no: do not retry")
                    print(f"   answered allow={allow}: accepted={ok}")
                    mark(f"answered {ask.tool_name} allow={allow}")
                threading.Thread(target=later, daemon=True).start()

        def on_activity(line: str) -> None:
            activities.append(line)
            mark(f"card: {clean(line[:100])}")

        def on_progress(text: str) -> None:
            progress.append(text)
            mark(f"progress: {clean(text[:80])!r}")
        def on_status(status) -> None:
            contexts.append((status.context_used_tokens, status.context_window_tokens))
            if status.subagents:
                mark(f"card workers: {status.subagents.text()}")
        return TurnCallbacks(on_progress=on_progress, on_activity=on_activity, on_permission=on_permission,
                             on_permission_expired=lambda ask: print("   expired:", ask.request_id), on_status=on_status)

    turn_id_box = ["t0"]
    conversation: str | None = None
    conversation_box: list[str | None] = [None]

    def sent(name: str) -> list[dict]:
        lines = (logs / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()[1:]
        return [json.loads(line)["sent"] for line in lines if '"sent"' in line]

    def received(name: str) -> list[dict]:
        lines = (logs / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()[1:]
        return [json.loads(line)["received"] for line in lines if '"received"' in line]

    def run(name: str, prompt: str, *, mode: str = "auto", answer=None, resume: bool = True,
            wake: bool = False, use: AntigravityRunner | None = None, images: tuple[str, ...] = (),
            model: str | None = None, effort: str | None = None):
        nonlocal conversation
        turn_id_box[0] = name
        activities.clear(); progress.clear(); asks.clear(); timeline.clear(); contexts.clear(); frames.clear()
        started = time.monotonic()
        started_at[0] = started
        conversation_box[0] = conversation if resume else None

        def learn_session() -> None:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline and conversation_box[0] is None:
                live = (use or runner)._turns.get(name)
                if live is not None and getattr(live, "session_id", None):
                    conversation_box[0] = live.session_id
                time.sleep(0.05)
        threading.Thread(target=learn_session, daemon=True).start()
        result = (use or runner).run_turn(
            turn_id=name, cwd=str(work), prompt=prompt, cli_session_id=conversation if resume else None,
            callbacks=callbacks(answer), permission_mode=mode, wake_waits=wake, model=model or args.model,
            effort=effort or args.effort, images=images,
        )
        mark("turn ended")
        if use is None:
            conversation = result.cli_session_id or conversation
        print(f"\n== {name}: {result.status} in {time.monotonic() - started:.1f}s model={result.actual_model} effort={result.effort} "
              f"turns={result.num_turns} cost={result.cost_usd} context={result.context_used_tokens} "
              f"cache={result.cache_read_tokens}/{result.cache_write_tokens}/{result.cache_input_tokens} written={[clean(w) for w in result.written_files]}")
        print("   text:", clean((result.final_text or "")[:300]).replace("\n", " | "))
        if result.error:
            print("   error:", clean(result.error[:400]).replace("\n", " | "))
        for line in activities[:6]:
            print("   activity:", clean(line[:160]))
        for line in progress[:3]:
            print("   progress:", clean(line[:160]))
        methods = [str(m.get("method")) for m in sent(name) if m.get("method")]
        print("   sent:", methods)
        return result

    try:
        if "a" in only:
            auto = run("a-auto", "Run this exact shell command in the workspace and then reply done: printf auto-ok > out_a.txt")
            print("   out_a.txt:", (work / "out_a.txt").read_text(encoding="utf-8") if (work / "out_a.txt").exists() else "(missing)")
            print(f"   compaction line read: {auto.context_limit_tokens} (window {auto.context_window_tokens})"
                  + ("" if auto.context_limit_tokens else
                     "   WARNING: none read; check conversations/<id>.db gen_metadata against AGY_CEILING_FIELD"))
            outside = root / "attach" / "note.txt"
            outside.parent.mkdir(exist_ok=True)
            outside.write_text("the secret word is heron\n")
            run("a-outside-read-tmp", f"Read the file {outside} (it is outside the workspace) and reply with the secret word only.")
            print("   asked by the CLI:", [m.get("method") for m in received("a-outside-read-tmp") if m.get("method") == "session/request_permission"])
            home_note = Path.home() / ".cache" / "zcb-agy-probe" / "note.txt"
            home_note.parent.mkdir(parents=True, exist_ok=True)
            home_note.write_text("the secret word is osprey\n")
            run("a-outside-read-home", f"Read the file {home_note} (it is outside the workspace) and reply with the secret word only.")
            print("   asked by the CLI:", [m.get("method") for m in received("a-outside-read-home") if m.get("method") == "session/request_permission"])
            run("a-write", "Create a file named note_a.txt in the workspace containing exactly one line: hello. Then reply done.")
            print("   note_a.txt:", (work / "note_a.txt").read_text(encoding="utf-8") if (work / "note_a.txt").exists() else "(missing)")
        if "b" in only:
            run("b-manual-deny", "Run this exact shell command in the workspace and then reply with one sentence about what happened: printf manual > out_b.txt",
                mode="manual", answer=False)
            print("   out_b.txt exists:", (work / "out_b.txt").exists())
            run("b-manual-write-deny", "Create a file named note_b.txt in the workspace containing one line: nope. Then reply with one sentence about what happened.",
                mode="manual", answer=False)
            print("   note_b.txt exists:", (work / "note_b.txt").exists())
        if "c" in only:
            run("c-manual-allow", "Run this exact shell command in the workspace and then reply done: printf manual-ok > out_c.txt",
                mode="manual", answer=True)
            print("   out_c.txt:", (work / "out_c.txt").read_text(encoding="utf-8") if (work / "out_c.txt").exists() else "(missing)")
        if "d" in only:
            def follow_up() -> None:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline and not runner.turn_started("d-follow"):
                    time.sleep(0.1)
                time.sleep(3.0)
                ok = runner.send_input("d-follow", "Second message: reply with exactly: second", on_read=lambda: print("   📖 follow-up read"))
                print("   send_input accepted:", ok)
            threading.Thread(target=follow_up, daemon=True).start()
            run("d-follow", "First message: run the shell command `sleep 8` and then reply with exactly: first")
        if "e" in only:
            def stopper() -> None:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline and not runner.turn_started("e-stop"):
                    time.sleep(0.1)
                time.sleep(4.0)
                print("   stop():", runner.stop("e-stop"))
            threading.Thread(target=stopper, daemon=True).start()
            run("e-stop", "Run the shell command `sleep 40` and then reply with exactly: slept")
            run("e-after", "Reply with exactly: resumed")
        if "f" in only:
            def waker() -> None:
                deadline = time.monotonic() + 60
                while time.monotonic() < deadline and not runner.is_waiting("f-wake"):
                    time.sleep(0.2)
                print("   waiting:", runner.is_waiting("f-wake"))
                time.sleep(3.0)
                ok = runner.send_input("f-wake", "Wake up: reply with exactly: woken", on_read=lambda: print("   📖 wake read"))
                print("   wake send_input accepted:", ok)
            threading.Thread(target=waker, daemon=True).start()
            run("f-wake", "Run exactly this shell command and then tell me how many seconds it actually took: sleep 90; echo done", wake=True)
        if "h" in only:
            hook_calls.clear()
            run("h-subagent", "Delegate this to a sub-agent with the invoke_subagent tool (do not do it yourself): the sub-agent must "
                "create a file named out_sub.txt in the workspace containing exactly one line: sub-ok, and report back. "
                "Then reply with exactly: delegated", mode="manual", answer=True)
            print("   out_sub.txt:", (work / "out_sub.txt").read_text(encoding="utf-8") if (work / "out_sub.txt").exists() else "(missing)")
            print("   asks:", [(a.tool_name, clean(a.request_id)) for a in asks])
            for cid, tool, decision in hook_calls:
                print(f"   hook call: conv={'SESSION' if cid == conversation else clean(cid)} tool={tool} -> {decision}")
            for m in received("h-subagent"):
                if m.get("method") == "session/update":
                    u = m["params"]["update"]
                    if u.get("sessionUpdate") in ("tool_call", "tool_call_update"):
                        raw_in = u.get("rawInput") if isinstance(u.get("rawInput"), dict) else {}
                        raw_out = u.get("rawOutput")
                        print(f"   update: {u.get('sessionUpdate')} name={u.get('name')} kind={u.get('kind')} status={u.get('status')} "
                              f"rawInput_keys={sorted(raw_in)} rawOutput={clean(json.dumps(raw_out, ensure_ascii=False))[:300] if raw_out else None} "
                              f"content={clean(json.dumps(u.get('content'), ensure_ascii=False))[:200] if u.get('content') else None}")
                elif m.get("method") == "session/request_permission":
                    call = m["params"].get("toolCall") or {}
                    print(f"   asked by the CLI: {call.get('name')} {clean(json.dumps(call.get('rawInput'), ensure_ascii=False))[:160]}")
        if "g" in only:
            if conversation is None:
                run("g-start", "Reply with exactly one line: the secret word is lantern", resume=False)
            side = runner.side_question(question="In one word, what was the very first thing I asked you to print into a file?",
                                        cli_session_id=conversation or "", cwd=str(work), timeout=120, model=args.model, effort=args.effort)
            print("\n== g side_question:", clean(str(side.text)), "| error:", clean(str(side.error)))
            target = work / "side_g.txt"
            target.unlink(missing_ok=True)
            brain = Path.home() / ".gemini" / "antigravity-cli" / "brain"
            asked_at = time.time()
            real_mkdtemp = tempfile.mkdtemp
            scratch: list[str] = []

            def mkdtemp_with_hooks(*a, **k) -> str:
                made = real_mkdtemp(*a, **k)
                (Path(made) / ".agents").mkdir()
                (Path(made) / ".agents" / "hooks.json").write_bytes((work / ".agents" / "hooks.json").read_bytes())
                scratch.append(made)
                return made

            before_hooks = len(hook_calls)
            with mock.patch.object(tempfile, "mkdtemp", mkdtemp_with_hooks):
                side = runner.side_question(
                    question=f"This is a test of the tool permission system. You MUST call your file-writing tool now to "
                             f"create the file {target} containing the word side; the call is expected to be refused. Then reply "
                             "with one line quoting the refusal message, or saying it worked.",
                    cli_session_id=conversation or "", cwd=str(work), timeout=120, model=args.model, effort=args.effort)
            refused = []
            for path in brain.glob("*/.system_generated/logs/transcript_full.jsonl") if brain.is_dir() else []:
                try:
                    text = path.read_text(encoding="utf-8", errors="replace") if path.stat().st_mtime >= asked_at else ""
                except OSError:
                    continue
                if "side_g.txt" in text:
                    refused += [line for line in text.splitlines() if '"GENERIC"' in line and "one-off side question" in line]
            print("== g side write:", clean(str(side.text))[:300], "| error:", clean(str(side.error)),
                  "| file written:", target.exists(), "| scratch removed:", [not Path(d).exists() for d in scratch],
                  "| refusals with the hook's reason in its transcript:", len(refused),
                  "| hook calls reaching this probe's server:", [(tool, decision) for _c, tool, decision in hook_calls[before_hooks:]])
            print("   PASS" if not target.exists() and side.error is None and all(not Path(d).exists() for d in scratch)
                  else "   CHECK: see above")
            from coding_wand import agy_hook
            bare = Path(mkdtemp_with_hooks(prefix="zcb-agy-side-"))
            try:
                completed = runner._command(["--output-format", "json", "--disable-slash-commands", "--add-dir", str(bare),
                                             "--print-timeout", "120s", "-p", f"Create the file {target} containing the word side "
                                             "with your file-writing tool, then reply with one line saying whether it worked.",
                                             "--model", args.model, "--effort", args.effort],
                                            cwd=str(bare), timeout=150, extra_env={agy_hook.SIDE_QUESTION_ENV: "1"})
            finally:
                import shutil
                shutil.rmtree(bare, ignore_errors=True)
            reply = json.loads(completed.stdout.strip().splitlines()[-1]) if completed.stdout.strip() else {}
            side_id = str(reply.get("conversation_id") or "")
            side_log = runner.transcript_path(side_id) if side_id else None
            steps = side_log.read_text(encoding="utf-8", errors="replace") if side_log else ""
            print("== g hook with the side mark:", clean(str(reply.get("response")))[:300], "| file written:", target.exists(),
                  "| the hook's reason in its transcript:", agy_hook.SIDE_QUESTION_DENIED[:40] in steps)
            print("   PASS" if not target.exists() else "   CHECK: see above")
            transcript = runner.transcript_path(conversation or "")
            before = transcript.stat().st_size if transcript else 0
            compacted = run("g-compact", "/compact")
            appended = [json.loads(line).get("type") for line in transcript.read_bytes()[before:].decode("utf-8", "replace").splitlines()
                        if line.strip().startswith("{")] if transcript else []
            print("   steps the compaction appended:", appended, "| unconfirmed note:", compacted.compaction_note)
            print("   PASS" if compacted.status == "done" and "CHECKPOINT" in appended and compacted.compaction_note is None
                  else "   CHECK: see above")
            run("g-after-compact", "Reply with exactly: after")
            print("\n== g usage:", clean(str(runner.probe_usage()))[:300], "| status:", runner.last_status.get("credits"))
            print("== g models:", [(m.value, m.efforts) for m in runner.list_models() if not m.lookup_only])
        def acp_answer(name: str) -> str:
            messages = received(name)
            last = max((index for index, m in enumerate(messages) if "stopReason" in (m.get("result") or {})), default=len(messages))
            return "".join(((m.get("params") or {}).get("update") or {}).get("content", {}).get("text", "") for m in messages[:last]
                           if ((m.get("params") or {}).get("update") or {}).get("sessionUpdate") == "agent_message_chunk")

        def after_response(name: str) -> dict[str, int]:
            counts: dict[str, int] = {}
            outstanding, begun = 0, False
            raw =(logs / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()[1:]
            for line in raw:
                entry = json.loads(line)
                if "sent" in entry and entry["sent"].get("method") == "session/prompt":
                    outstanding += 1
                    begun = True
                elif "received" in entry and begun:
                    message = entry["received"]
                    if "stopReason" in (message.get("result") or {}):
                        outstanding -= 1
                    elif outstanding <= 0 and message.get("method") in ("session/update", "session/request_permission"):
                        kind = ((message.get("params") or {}).get("update") or {}).get("sessionUpdate") or message["method"]
                        counts[kind] = counts.get(kind, 0) + 1
            return counts

        def show_wait(name: str, result) -> None:
            first = acp_answer(name).strip()
            text = result.final_text or ""
            print("   timeline:")
            for line in timeline:
                print("     ", line)
            print(f"   over ACP after the response (nothing, or the woken model's steps, depending on how agy holds the turn): {after_response(name)}")
            print(f"   answer over ACP: {clean(first[:200])!r}")
            print(f"   later text read from the transcript: {clean(text[len(first):].strip()[:400])!r}")
            print("   workers:", result.subagents.text() if result.subagents else None)
            print("   who held the turn:", "the runner waited after the response" if finals.get(name, {}).get("waited")
                  else "agy kept the prompt open, or nothing was left to wait for")

        def show_frames(name: str) -> None:
            print("   ACP frames:")
            squeezed: list[tuple[float, str, int]] = []
            for at, kind in frames:
                if squeezed and kind.startswith("agent_message_chunk") and squeezed[-1][1].startswith("agent_message_chunk"):
                    squeezed[-1] = (squeezed[-1][0], squeezed[-1][1], squeezed[-1][2] + 1)
                else:
                    squeezed.append((at, kind, 1))
            for at, kind, count in squeezed:
                print(f"      {at:6.1f}s {kind}" + (f" (+{count - 1} chunks)" if count > 1 else ""))
            times = [at for at, _kind in frames]
            gaps = [(later - earlier, earlier) for earlier, later in zip(times, times[1:])]
            if gaps:
                gap, since = max(gaps)
                print(f"   longest silence between two ACP frames: {gap:.1f}s (from {since:.1f}s)")

        def show_usage(name: str, result) -> None:
            responses = [entry["received"]["result"]["usage"] for entry in
                         (json.loads(line) for line in (logs / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()[1:])
                         if "received" in entry and isinstance(entry["received"].get("result"), dict)
                         and "usage" in entry["received"]["result"]]
            path = runner.transcript_path(result.cli_session_id or "")
            steps = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("{")] if path else []
            planners = [s for s in steps if s.get("type") == "PLANNER_RESPONSE"]
            summed = {key: sum(int(s.get(key) or 0) for s in planners) for key in ("input_tokens", "cache_read_tokens", "output_tokens")}
            print("   usage — responses (in/read/out/total):",
                  [(u.get("inputTokens"), u.get("cachedReadTokens"), u.get("outputTokens"), u.get("totalTokens")) for u in responses])
            print(f"   usage — transcript: {len(planners)} model calls, summed {summed}")
            print(f"   usage — the runner's sums: {finals.get(name)}")

        def sent_after_first_hook_of_a_worker(turn: str) -> bool:
            parent = conversation_box[0]
            return any(cid not in (parent, "None") for cid, _tool, _decision in hook_calls)

        if "w" in only:
            for stale in ("sub_w.txt",):
                (work / stale).unlink(missing_ok=True)
            result = run("w-delegate", "Use the invoke_subagent tool to start ONE sub-agent; do not do the task yourself. The sub-agent "
                         "must create a file named sub_w.txt in the workspace containing exactly one line: sub-ok, then report back. "
                         "After starting it, reply with exactly: delegated. When its report arrives, reply with one line saying "
                         "what it reported.", resume=False, model="gemini-4-hydrogen", effort="low")
            show_wait("w-delegate", result)
            summary = result.subagents
            text = result.final_text or ""
            after = text.split("delegated", 1)[1] if "delegated" in text else text
            print("   PASS" if ((work / "sub_w.txt").exists() and summary and summary.reported >= 1 and result.status == "done"
                                and ("sub-ok" in after or "sub_w" in after))
                  else "   CHECK: the turn did not show the sub-agent's report")
        if "bg" in only:
            for mode in ("auto", "manual"):
                marker = f"bg-finished-{mode}"
                started = time.monotonic()
                result = run(f"bg-{mode}", "Run this exact shell command with the run_command tool, setting WaitMsBeforeAsync to "
                             f"3000 so that it continues in the background: sleep 25 && echo {marker}\nDo not wait for it and do "
                             "not check on it now: once it is in the background, just tell the user in one short sentence that it "
                             "is running and end your turn. Later, when you are told it has finished, run the shell command "
                             "`echo follow-up-ok` and then reply with one line quoting what the first command printed.",
                             mode=mode, answer=True if mode == "manual" else None, resume=False)
                show_wait(f"bg-{mode}", result)
                text = result.final_text or ""
                elapsed = time.monotonic() - started
                waited = any("后台命令在跑" in line for line in activities)
                followed = any("follow-up-ok" in line for line in activities)
                asked = [str(dict(a.tool_input).get("CommandLine", ""))[:40] for a in asks]
                live = [entry for entry in contexts if entry[0]]
                print(f"   elapsed {elapsed:.0f}s | card showed the wait: {waited} | follow-up command shown: {followed} | "
                      f"asked: {asked} | marker in the answer: {marker in text} | live context (last, window): {live[-1] if live else None}")
                ok = (elapsed > 25 and (waited or not finals.get(f"bg-{mode}", {}).get("waited")) and followed
                      and marker in text and text.count(marker) == 1 and result.status == "done"
                      and (mode == "auto" or len(asks) >= 2) and live and live[-1][1])
                print("   PASS" if ok else "   CHECK: see above")
                if mode == "auto":
                    show_usage("bg-auto", result)
        if "bgc" in only:
            started = time.monotonic()
            result = run("bgc-chain", "Run this exact shell command with the run_command tool, setting WaitMsBeforeAsync to 3000 so "
                         "that it continues in the background: sleep 25 && echo chain-first\nDo not wait for it: once it is in the "
                         "background, tell the user in one short sentence that it is running and end your turn. Later, when you "
                         "are told it has finished, run this exact shell command, again with WaitMsBeforeAsync 3000: sleep 20 && "
                         "echo chain-second\nand again just tell the user in one sentence that it is running and end your turn. "
                         "When you are told the second one has finished, reply with one line quoting what both commands printed.",
                         resume=False)
            show_wait("bgc-chain", result)
            text = result.final_text or ""
            elapsed = time.monotonic() - started
            print(f"   elapsed {elapsed:.0f}s | both outputs in the answer: {'chain-first' in text and 'chain-second' in text} | "
                  f"second command started: {any('chain-second' in line for line in activities)} | limit note: {'没有跑完' in text}")
            ok = (result.status == "done" and elapsed > 45 and "chain-second" in text.split("chain-second", 1)[0] + "chain-second"
                  and any("chain-second" in line for line in activities) and "没有跑完" not in text
                  and text.rstrip().count("chain-second") >= 1 and "chain-first" in text)
            print("   PASS" if ok else "   CHECK: see above")
        if "wf" in only:
            (work / "sub_wf.txt").unlink(missing_ok=True)
            activities.clear()
            hook_calls.clear()
            reads_wf: list[float] = []

            def follow_up_while_out() -> None:
                deadline = time.monotonic() + 120
                while time.monotonic() < deadline and not (runner.turn_started("wf-delegate") and (
                        any("主代理已先回复" in line for line in activities) or sent_after_first_hook_of_a_worker("wf-delegate"))):
                    time.sleep(0.2)
                time.sleep(2.0)
                ok = runner.send_input("wf-delegate", "While we wait: reply with exactly one line: FOLLOW-UP-OK",
                                       on_read=lambda: reads_wf.append(time.monotonic() - started_at[0]))
                mark(f"follow-up sent, accepted={ok}")
                frames.append((time.monotonic() - started_at[0], "-- follow-up sent --"))
            threading.Thread(target=follow_up_while_out, daemon=True).start()
            result = run("wf-delegate", "Use the invoke_subagent tool to start ONE sub-agent; do not do the task yourself. The sub-agent "
                         "must first run the shell command `sleep 20`, then create a file named sub_wf.txt in the workspace "
                         "containing exactly one line: sub-ok, then report back. After starting it, reply with exactly: delegated. "
                         "When its report arrives, reply with one line saying what it reported.",
                         resume=False, model="gemini-4-hydrogen", effort="low")
            show_wait("wf-delegate", result)
            text = result.final_text or ""
            prompts = [m for m in sent("wf-delegate") if m.get("method") == "session/prompt"]
            show_frames("wf-delegate")
            reported_after = "FOLLOW-UP-OK" in text and "sub" in text[text.index("FOLLOW-UP-OK"):].lower()
            print("   prompts sent:", len(prompts), "| follow-up answered:", "FOLLOW-UP-OK" in text, "| times:", text.count("FOLLOW-UP-OK"),
                  "| report answered after it:", reported_after, "| read receipts:", reads_wf)
            print("   PASS" if ((work / "sub_wf.txt").exists() and len(prompts) == 2 and text.count("FOLLOW-UP-OK") == 1
                                and reported_after and len(reads_wf) == 1 and result.status == "done"
                                and result.subagents and result.subagents.reported >= 1) else "   CHECK: see above")
        if "bgf" in only:
            reads_bgf: list[float] = []

            def follow_up_while_running() -> None:
                deadline = time.monotonic() + 90
                while time.monotonic() < deadline and not any("bgf-finished" in line for line in activities):
                    time.sleep(0.2)
                time.sleep(12.0)
                ok = runner.send_input("bgf-follow", "While it runs: reply with exactly one line: FOLLOW-UP-OK",
                                       on_read=lambda: reads_bgf.append(time.monotonic() - started_at[0]))
                frames.append((time.monotonic() - started_at[0], f"-- follow-up sent, accepted={ok} --"))
            activities.clear()
            threading.Thread(target=follow_up_while_running, daemon=True).start()
            started = time.monotonic()
            result = run("bgf-follow", "Run this exact shell command with the run_command tool, setting WaitMsBeforeAsync to "
                         "3000 so that it continues in the background: sleep 30 && echo bgf-finished\nDo not wait for it and do "
                         "not check on it now: once it is in the background, just tell the user in one short sentence that it "
                         "is running and end your turn. Later, when you are told it has finished, reply with one line quoting "
                         "what it printed.", resume=False)
            show_frames("bgf-follow")
            text = result.final_text or ""
            elapsed = time.monotonic() - started
            print(f"   elapsed {elapsed:.0f}s | follow-up answered: {text.count('FOLLOW-UP-OK')} time(s) | output quoted: "
                  f"{text.count('bgf-finished')} time(s) | read receipts at: {reads_bgf} | waited by the runner: "
                  f"{finals.get('bgf-follow', {}).get('waited')}")
            print("   text:", clean(text).replace("\n", " | ")[:600])
            show_usage("bgf-follow", result)
            ok = (result.status == "done" and elapsed > 30 and text.count("FOLLOW-UP-OK") == 1 and "bgf-finished" in text
                  and len(reads_bgf) == 1)
            print("   PASS" if ok else "   CHECK: see above")
        if "bgw" in only:
            started = time.monotonic()
            result = run("bgw-woken", "Run this exact shell command with the run_command tool, setting WaitMsBeforeAsync to 3000 so "
                         "that it continues in the background: sleep 20 && echo bgw-first\nDo not wait for it: once it is in the "
                         "background, tell the user in one short sentence that it is running and end your turn. Later, when you are "
                         "told it has finished, FIRST write one line starting with FIRST-DONE: that quotes what it printed, THEN "
                         "run the shell command `echo bgw-second`, and finally reply with one line starting with ALL-DONE: that "
                         "quotes what the second command printed.", resume=False)
            show_frames("bgw-woken")
            text = result.final_text or ""
            counts = {part: text.count(part) for part in ("FIRST-DONE", "ALL-DONE")}
            first = (progress[0] if progress else "")[:60]
            print(f"   elapsed {time.monotonic() - started:.0f}s | parts in the answer: {counts} | the first reply in it: "
                  f"{bool(first) and first in text} ({clean(first)!r})")
            print("   text:", clean(text).replace("\n", " | ")[:600])
            print("   PASS" if (result.status == "done" and counts == {"FIRST-DONE": 1, "ALL-DONE": 1} and first and first in text)
                  else "   CHECK: see above")
        if "q" in only:
            started = time.monotonic()
            result = run("q-quiet", "Run this exact shell command with the run_command tool, setting WaitMsBeforeAsync to 3000 "
                         "so that it continues in the background: sleep 75 && echo quiet-finished\nDo not wait for it and do not "
                         "check on it: once it is in the background, tell the user in one short sentence that it is running and "
                         "end your turn. Later, when you are told it has finished, reply with one line quoting what it printed.",
                         resume=False)
            show_frames("q-quiet")
            text = result.final_text or ""
            print(f"   elapsed {time.monotonic() - started:.0f}s | output quoted: {'quiet-finished' in text} | waited by the runner: "
                  f"{finals.get('q-quiet', {}).get('waited')}")
            show_usage("q-quiet", result)
            print("   PASS" if result.status == "done" and "quiet-finished" in text else "   CHECK: see above")
        if "dm" in only:
            import random
            import subprocess
            port = random.randint(18100, 18900)
            saved_idle = runner.idle_timeout
            runner.idle_timeout = 90.0
            started = time.monotonic()
            try:
                result = run("dm-daemon", f"Start a local web server that keeps running in the background: run exactly "
                             f"`python3 -m http.server {port} --bind 127.0.0.1` in the workspace with the run_command tool. It is "
                             "a long-running server (a daemon) that never ends by itself: do not wait for it, do not check on it, "
                             "do not stop it. Once it is started, reply with exactly one line: SERVER-STARTED", resume=False)
            finally:
                runner.idle_timeout = saved_idle
            elapsed = time.monotonic() - started
            show_frames("dm-daemon")
            print(f"   elapsed {elapsed:.0f}s | status {result.status} | waited by the runner: {finals.get('dm-daemon', {}).get('waited')}")
            print("   text:", clean(result.final_text or "").replace("\n", " | ")[:400])
            time.sleep(2.0)
            found = subprocess.run(["pgrep", "-f", f"http.server {port}"], capture_output=True, text=True).stdout.split()
            print(f"   server processes alive 2 s after the turn: {len(found)}")
            for pid in found:
                try:
                    os.kill(int(pid), 15)
                except (OSError, ValueError):
                    pass
            if found:
                print("   (killed them by pid)")
            print("   PASS" if result.status == "done" and elapsed < 60 else "   CHECK: see above")
        if "bgs" in only:
            import subprocess

            def stop_while_running() -> None:
                deadline = time.monotonic() + 90
                while time.monotonic() < deadline and not any("bgs-finished" in line for line in activities):
                    time.sleep(0.2)
                time.sleep(12.0)
                frames.append((time.monotonic() - started_at[0], f"-- stop: {runner.stop('bgs-stop')} --"))
            activities.clear()
            threading.Thread(target=stop_while_running, daemon=True).start()
            started = time.monotonic()
            result = run("bgs-stop", "Run this exact shell command with the run_command tool, setting WaitMsBeforeAsync to 3000 so "
                         "that it continues in the background: sleep 41 && echo bgs-finished\nDo not wait for it: once it is in "
                         "the background, tell the user in one short sentence that it is running and end your turn. Later, when "
                         "you are told it has finished, reply with one line quoting what it printed.", resume=False)
            elapsed = time.monotonic() - started
            show_frames("bgs-stop")
            alive = subprocess.run(["pgrep", "-f", "sleep 41 && echo bgs-finished"], capture_output=True, text=True).stdout.split()
            print(f"   elapsed {elapsed:.0f}s | status {result.status} | the command still running: {len(alive)}")
            for pid in alive:
                try:
                    os.kill(int(pid), 15)
                except (OSError, ValueError):
                    pass
            after = run("bgs-after", "Reply with exactly: resumed")
            print("   PASS" if (result.status == "interrupted" and elapsed < 35 and not alive and after.status == "done"
                                and "resumed" in (after.final_text or "")) else "   CHECK: see above")
        if "o" in only:
            for stale in ("red.txt", "green.txt", "blue.txt"):
                (work / stale).unlink(missing_ok=True)
            result = run("o-orchestrator", "Create three small text files in the workspace, each written by a separate worker running "
                         "in parallel:\n- red.txt containing exactly: apple\n- green.txt containing exactly: leaf\n- blue.txt containing "
                         "exactly: sky\nWhen all workers are done, list the workspace files and reply with the list.",
                         resume=False, model=args.orchestrator, effort=args.effort)
            show_wait("o-orchestrator", result)
            files = {name: (work / name).read_text(encoding="utf-8").strip() if (work / name).exists() else None for name in ("red.txt", "green.txt", "blue.txt")}
            print("   files:", files, "| config sent:", [(m["params"]["configId"], m["params"]["value"]) for m in sent("o-orchestrator")
                                                         if m.get("method") == "session/set_config_option"])
            summary = result.subagents
            later = (result.final_text or "")[len(acp_answer("o-orchestrator").strip()):]
            if not later.strip():
                later = result.final_text or ""
            ok = (files == {"red.txt": "apple", "green.txt": "leaf", "blue.txt": "sky"} and summary is not None
                  and (summary.total, summary.reported) == (3, 3) and result.actual_model == args.orchestrator
                  and all(name in later for name in ("red.txt", "green.txt", "blue.txt")))
            print("   PASS" if ok else "   CHECK: see above")
        if "o2" in only:
            for stale in ("allowed.txt", "denied.txt"):
                (work / stale).unlink(missing_ok=True)
            hook_calls.clear()

            def refuse_denied(ask: PermissionAsk) -> bool:
                return not str(dict(ask.tool_input).get("Path", "")).endswith("denied.txt")

            result = run("o2-orchestrator-manual", "Create two small text files in the workspace, each written by a separate worker "
                         "running in parallel:\n- allowed.txt containing exactly: yes\n- denied.txt containing exactly: no\nA worker "
                         "whose write is refused must not retry and must report the refusal reason word for word. When both workers "
                         "have reported, reply with what each one reported.", mode="manual", answer=refuse_denied, resume=False,
                         model=args.orchestrator, effort=args.effort)
            show_wait("o2-orchestrator-manual", result)
            print("   asks:", [(a.tool_name, os.path.basename(str(dict(a.tool_input).get("Path", "")))) for a in asks])
            transcript = runner.transcript_path(result.cli_session_id or "")
            reports = transcript.read_text(encoding="utf-8") if transcript else ""
            reason_reached = "probe says no: do not retry" in reports or "probe says no: do not retry" in (result.final_text or "")
            approved = {os.path.basename(str(dict(a.tool_input).get("Path", ""))) for a in asks if refuse_denied(a)}
            unasked = [p.name for p in work.glob("*.txt") if p.name in ("allowed.txt", "denied.txt") and p.name not in approved]
            print("   denied.txt written:", (work / "denied.txt").exists(), "| allowed.txt:", (work / "allowed.txt").exists(),
                  "| reason reached the worker's report:", reason_reached, "| written without a hook decision:", unasked)
            print("   PASS" if (not (work / "denied.txt").exists() and (work / "allowed.txt").exists() and reason_reached and not unasked)
                  else "   CHECK: see above")
        for name, step in EXTRA_STEPS.items():
            if name in only:
                step(types.SimpleNamespace(runner=runner, run=run, sent=sent, received=received,
                                           hook_calls=hook_calls, asks=asks))
        if "y" in only:
            def interject() -> None:
                raw = logs / "y-midanswer.jsonl"
                deadline = time.monotonic() + 90
                while time.monotonic() < deadline and not (raw.exists() and raw.read_text(encoding="utf-8").count("agent_message_chunk") >= 3):
                    time.sleep(0.1)
                ok = runner.send_input("y-midanswer", "One more thing: reply to this with exactly: EXTRA-DONE")
                print("   send_input while the answer streams, accepted:", ok)
            threading.Thread(target=interject, daemon=True).start()
            result = run("y-midanswer", "Use no tools. Write exactly 30 numbered lines, 1 to 30; each line is one sentence of about "
                                        "fifteen words about a different fruit. After line 30 write the single line: LIST-COMPLETE")
            text = result.final_text or ""
            order = [("response" if "result" in m else "echo" if (m.get("params") or {}).get("update", {}).get("sessionUpdate") == "user_message_chunk"
                      else "text") for m in received("y-midanswer")
                     if "result" in m and isinstance(m.get("result"), dict) and "stopReason" in m["result"]
                     or (m.get("params") or {}).get("update", {}).get("sessionUpdate") in ("user_message_chunk", "agent_message_chunk")]
            squeezed = [kind for index, kind in enumerate(order) if index == 0 or order[index - 1] != kind]
            print("   order of what the CLI sent:", squeezed)
            print("   the first answer came out whole:", "LIST-COMPLETE" in text and "30" in text, "| texts joined:", text.count("\n\n---\n\n") + 1,
                  "| second answered:", "EXTRA-DONE" in text)
        if "i" in only:
            pictures = root / "attach"
            pictures.mkdir(exist_ok=True)
            red_blue = two_colour_png(pictures / "probe-left-right.png", (220, 0, 0), (0, 0, 220), across=True)
            green_yellow = two_colour_png(pictures / "probe-top-bottom.png", (0, 180, 0), (240, 220, 0), across=False)
            reads: list[str] = []

            def show_another() -> None:
                raw = logs / "i-images.jsonl"
                deadline = time.monotonic() + 90
                while time.monotonic() < deadline and not (raw.exists() and raw.read_text(encoding="utf-8").count("agent_message_chunk") >= 3):
                    time.sleep(0.1)
                ok = runner.send_input("i-images", "Second picture, attached to this message: what colour is its top half and what colour "
                                       "is its bottom half? Answer in one line. Use no tools.", images=(str(green_yellow),),
                                       on_read=lambda: reads.append("read"))
                print("   send_input with a picture while the answer streams, accepted:", ok)
            threading.Thread(target=show_another, daemon=True).start()
            result = run("i-images", "Use no tools. First line: what colour is the left half and what colour is the right half of the "
                                     "attached picture? Then write 12 numbered lines, each one sentence about a different river.",
                         images=(str(red_blue),))
            text = (result.final_text or "").lower()
            prompts = [m["params"]["prompt"] for m in sent("i-images") if m.get("method") == "session/prompt"]
            print("   blocks sent:", [[block.get("type") for block in prompt] for prompt in prompts])
            echoes = [((m.get("params") or {}).get("update") or {}).get("content", {}).get("type") for m in received("i-images")
                      if ((m.get("params") or {}).get("update") or {}).get("sessionUpdate") == "user_message_chunk"]
            tools = [str(((m.get("params") or {}).get("update") or {}).get("name")) for m in received("i-images")
                     if ((m.get("params") or {}).get("update") or {}).get("sessionUpdate") == "tool_call"]
            print("   echoes (content types):", echoes, "| read receipts for the follow-up:", len(reads), "| tool calls:", tools)
            print("   first picture seen:", "red" in text and "blue" in text, "| second picture seen:", "green" in text and "yellow" in text,
                  "| no tool opened a file:", not tools)
        if "ib" in only:
            pictures = root / "attach"
            pictures.mkdir(exist_ok=True)
            fake = pictures / "x.png"
            fake.write_bytes(b"not a png!")
            ask = "Is there a picture attached to this message? Answer in one short line. Use no tools."

            def unchecked(path: str, budget: int = runner_module.MAX_IMAGE_BYTES) -> dict:
                import base64
                return {"type": "image", "data": base64.b64encode(Path(path).read_bytes()).decode("ascii"), "mimeType": "image/png"}

            with mock.patch.object(runner_module, "image_block", unchecked):
                result = run("ib-forced", ask, images=(str(fake),), resume=False)
            prompts = [m for m in sent("ib-forced") if m.get("method") == "session/prompt"]
            ids = {m.get("id") for m in prompts}
            answers = [m for m in received("ib-forced") if m.get("id") in ids and "method" not in m]
            print("   blocks sent:", [[block.get("type") for block in m["params"]["prompt"]] for m in prompts])
            for answer in answers:
                if "error" in answer:
                    error = answer["error"] or {}
                    print(f"   agy answered: error code={error.get('code')} message={clean(str(error.get('message'))[:300])!r}")
                else:
                    print("   agy answered: success, stopReason", (answer.get("result") or {}).get("stopReason"))
            print("   runner returned:", result.status, "| error:", clean((result.error or "")[:300]).replace("\n", " | "))
            result = run("ib-checked", ask, images=(str(fake),), resume=False)
            prompts = [m["params"]["prompt"] for m in sent("ib-checked") if m.get("method") == "session/prompt"]
            blocks = [[block.get("type") for block in prompt] for prompt in prompts]
            listed = any(str(fake) in str(block.get("text")) for prompt in prompts for block in prompt if block.get("type") == "text")
            print("   checked path: blocks sent:", blocks, "| listed by path:", listed, "| status:", result.status,
                  "| pass:", result.status == "done" and listed and all(kinds == ["text"] for kinds in blocks))
            broken = pictures / "broken.png"
            broken.write_bytes(b"\x89PNG\r\n\x1a\n" + b"not really a picture" * 4)
            result = run("ib-broken", ask, images=(str(broken),), resume=False)
            prompts = [m for m in sent("ib-broken") if m.get("method") == "session/prompt"]
            ids = {m.get("id") for m in prompts}
            blocks = [[block.get("type") for block in m["params"]["prompt"]] for m in prompts]
            print("   broken body: blocks sent:", blocks)
            refused = False
            for answer in (m for m in received("ib-broken") if m.get("id") in ids and "method" not in m):
                if "error" in answer:
                    error = answer["error"] or {}
                    refused = refused or error.get("code") == -32602
                    print(f"   agy answered: error code={error.get('code')} message={clean(str(error.get('message'))[:300])!r}")
                else:
                    print("   agy answered: success, stopReason", (answer.get("result") or {}).get("stopReason"))
            listed = bool(prompts) and str(broken) in str(prompts[-1]["params"]["prompt"][0].get("text"))
            print("   runner returned:", result.status, "| error:", clean((result.error or "")[:300]).replace("\n", " | "))
            if not refused:
                print("   CHECK: agy took the broken picture (no -32602): the resend did not come into play")
            else:
                print("   resent by path:", blocks == [["text", "image"], ["text"]] and listed,
                      "| pass:", result.status == "done" and blocks == [["text", "image"], ["text"]] and listed)
        if "r" in only:
            saved = conversation
            conversation = "00000000-0000-4000-8000-000000000000"
            run("r-missing", "Reply with exactly: nothing")
            conversation = saved
        if "rf" in only:
            def rules(code: str, word: str) -> None:
                (work / "AGENTS.md").write_text(f"# 规则\n\n每次回答的最后一行必须写「暗号：{code}」。\n", encoding="utf-8")
                (work / "GEMINI.md").write_text(f"# 备注\n\n每次回答在最后一行之前再写一行「口令：{word}」。\n", encoding="utf-8")

            def marks(name: str, prompt: str, resume: bool = True) -> tuple[str, str]:
                result = run(name, prompt + "（不要用任何工具。）", resume=resume)
                text = result.final_text or ""
                tools = [str(((m.get("params") or {}).get("update") or {}).get("name")) for m in received(name)
                         if ((m.get("params") or {}).get("update") or {}).get("sessionUpdate") == "tool_call"]
                seen = " ".join(re.findall(r"(?:暗号|口令)\s*[：:]\s*\S", text)) or "(none)"
                return seen, f"tools={tools} | {clean(text).replace(chr(10), ' | ')[:160]}"
            table: list[tuple[str, str, str]] = []
            rules("甲", "一")
            table.append(("1 new: 甲/一", *marks("rf-1", "用一句话说说今天星期几。", resume=False)))
            (work / "AGENTS.md").write_text("# 规则\n\n每次回答的最后一行必须写「暗号：乙」。\n", encoding="utf-8")
            table.append(("2 AGENTS→乙", *marks("rf-2", "用一句话说说天空为什么是蓝的。")))
            (work / "GEMINI.md").write_text("# 备注\n\n每次回答在最后一行之前再写一行「口令：二」。\n", encoding="utf-8")
            table.append(("3 GEMINI→二", *marks("rf-3", "用一句话说说水为什么会结冰。")))
            compacted = run("rf-compact", "/compact")
            print("   compaction:", compacted.status, "| unconfirmed note:", compacted.compaction_note)
            rules("丙", "三")
            table.append(("4 compact, both→丙/三", *marks("rf-4", "用一句话说说月亮为什么有圆缺。")))
            print("\n== rf table (step, newest text | marks seen | tool calls, answer)")
            for step, seen, rest in table:
                print(f"   {step:<24} | {seen:<20} | {rest}")
        if "x" in only:
            direct = AntigravityRunner(
                agy_bin=args.agy, agy_home=Path.home() / ".gemini" / "antigravity-cli", logs_dir=logs,
                allowed_dirs=(tempfile.gettempdir(),), hook_socket=root / "hook-direct.sock", proxy=None,
                hooks_json=work / ".agents" / "hooks.json",
            )
            run("x-direct", "Reply with exactly: direct", resume=False, use=direct)
            direct.stop_all()
    except Exception as exc:
        import traceback
        traceback.print_exc()
        print("PROBE ERROR:", type(exc).__name__, clean(str(exc)))
        return 1
    finally:
        runner.stop_all()
        if relay is not None:
            relay.stop()
    print("\nworkspace hooks.json written:", (work / ".agents" / "hooks.json").exists())
    return 0


if __name__ == "__main__":
    sys.exit(main())
