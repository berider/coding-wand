#!/usr/bin/env python3
"""What does the real Antigravity CLI (`agy`) do in headless mode?

  .venv/bin/python tools/probe_agy.py [--agy PATH] [--model M] [--only A,B,...] [--keep]

Standalone (no Bot code): each check spawns `agy` in a throw-away workspace
under /tmp with `--output-format stream-json`, keeps every event line and
stderr next to it, and prints what it saw. Needs a signed-in `agy` (the Bot
will use the same cached credentials). Each check costs one or two tiny
model turns on the signed-in account.

  A  events: one turn, the init / step_update / result shapes, conversation_id
  B  resume: `--conversation <id>` remembers the first turn
  C  denied: a shell command with no rule and no hook is soft-denied
             (exit code, stderr line, result.denied_actions)
  D  hook: a global PreToolUse hook (~/.gemini/config/hooks.json) sees the
           call; which decision actually approves it in headless mode
           (auto_approve, then allow + permissionOverrides)
  E  usage: `-p /usage --output-format json` (no model turn)
  F  stdin: `--input-format stream-json`, two turns in one process
  G  interrupt: SIGINT mid-turn — what comes out, exit code, process gone
  H  files: write inside the workspace (auto-allowed?) and outside (denied?)
  I  effort: `--effort high` accepted with the default model
  J  models: `agy models` (and its json form if any)
  K  compact: `-p /compact --conversation <id>` as a one-off, then a resumed turn
  L  model/effort: which `--model`/`--effort` spellings the CLI takes, by the hook's modelName

The hook written for D and L replaces the global ~/.gemini/config/hooks.json
for the duration of those checks and restores it afterwards (an absent file
is removed again). While they run, the Bot's own hook group is not in the
file: run this probe while the Bot is idle (no Antigravity turn in flight),
or the Bot's turns of those minutes follow agy's own policy. Exit 1 if a
check raises; findings are printed, not judged.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HOOKS_JSON = Path.home() / ".gemini" / "config" / "hooks.json"

HOOK_SCRIPT = r'''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
raw = sys.stdin.read()
here = Path(__file__).resolve().parent
with open(here / "hook.log", "a") as log:
    log.write(json.dumps({"t": time.time(), "env_probe": os.environ.get("ZCB_AGY_PROBE", ""), "stdin": raw}) + "\n")
try:
    decision = json.loads((here / "hook.decision").read_text())
except Exception:
    decision = {"decision": "allow"}
sys.stdout.write(json.dumps(decision))
'''


class Probe:
    def __init__(self, agy: str, model: str | None, root: Path) -> None:
        self.agy = agy
        self.model = model
        self.root = root
        self.work = root / "work"
        self.work.mkdir()
        (self.work / "notes.txt").write_text("the magic word is pelican\n")
        self.outside = root / "outside"
        self.outside.mkdir()

    def base(self, *extra: str) -> list[str]:
        cmd = [self.agy, "--output-format", "stream-json", "--add-dir", str(self.work), "--disable-slash-commands"]
        if self.model:
            cmd += ["--model", self.model]
        cmd += list(extra)
        return cmd

    def run(self, name: str, args: list[str], *, stdin: str | None = None, timeout: int = 180,
            interrupt_after: float | None = None, env: dict[str, str] | None = None) -> dict:
        events_path = self.root / f"{name}.events.jsonl"
        stderr_path = self.root / f"{name}.stderr"
        full_env = dict(os.environ)
        full_env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
        if env:
            full_env.update(env)
        started = time.monotonic()
        proc = subprocess.Popen(
            args, cwd=self.work, env=full_env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=open(stderr_path, "wb"),
            text=True, bufsize=1,
        )
        if stdin is not None and interrupt_after is None:
            proc.stdin.write(stdin)
            proc.stdin.close()
        elif stdin is None:
            proc.stdin.close()
        events: list[dict] = []
        raw_lines: list[str] = []
        interrupted_at = None
        import threading

        def reader() -> None:
            for line in proc.stdout:
                raw_lines.append(line)
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    events.append({"_raw": line.rstrip("\n")})

        thread = threading.Thread(target=reader, daemon=True)
        thread.start()
        if interrupt_after is not None:
            time.sleep(interrupt_after)
            interrupted_at = time.monotonic() - started
            proc.send_signal(signal.SIGINT)
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            code = proc.wait()
            raw_lines.append("<<probe timeout, killed>>\n")
        thread.join(timeout=5)
        events_path.write_text("".join(raw_lines), encoding="utf-8")
        stderr = stderr_path.read_text(errors="replace", encoding="utf-8")
        return {
            "events": events, "stderr": stderr, "code": code,
            "seconds": round(time.monotonic() - started, 1), "interrupted_at": interrupted_at,
        }

    @staticmethod
    def result(run: dict) -> dict | None:
        for ev in reversed(run["events"]):
            if ev.get("event") == "result":
                inner = ev.get("result")
                return inner if isinstance(inner, dict) else ev
        return None

    @staticmethod
    def shapes(run: dict) -> str:
        seen: dict[str, int] = {}
        for ev in run["events"]:
            kind = ev.get("event", "?")
            step = ev.get("step_type") or (ev.get("payload") or {}).get("step_type") or ""
            tool = ev.get("tool_name") or (ev.get("payload") or {}).get("tool_name") or ""
            key = "/".join(x for x in (kind, step, tool) if x)
            seen[key] = seen.get(key, 0) + 1
        return ", ".join(f"{k}×{v}" for k, v in seen.items()) or "(no events)"

    def say(self, title: str, run: dict) -> None:
        res = self.result(run)
        print(f"\n== {title}: exit={run['code']} in {run['seconds']}s; events: {self.shapes(run)}")
        if res is not None:
            trimmed = {k: v for k, v in res.items() if k not in ("response",)}
            print("   result:", json.dumps(trimmed, ensure_ascii=False)[:900])
            print("   response:", json.dumps(res.get("response", ""))[:300])
        for line in run["stderr"].splitlines():
            if line.strip():
                print("   stderr:", line[:300])

    def check_A(self) -> str:
        run = self.run("A", self.base("-p", "Reply with exactly: pong"))
        self.say("A events", run)
        first = run["events"][:3]
        for ev in first:
            print("   first:", json.dumps(ev, ensure_ascii=False)[:600])
        res = self.result(run) or {}
        return res.get("conversation_id", "")

    def check_B(self, conversation: str) -> None:
        if not conversation:
            print("\n== B resume: skipped (no conversation_id from A)")
            return
        run = self.run("B", self.base("--conversation", conversation, "-p", "What did I ask you to reply with a moment ago? Answer in five words or fewer."))
        self.say("B resume", run)

    def check_C(self) -> None:
        run = self.run("C", self.base("-p", "Run this exact shell command in the workspace and then reply done: printf probe-ok > out.txt"))
        self.say("C denied", run)
        print("   out.txt exists:", (self.work / "out.txt").exists())
        for ev in run["events"]:
            info = ev.get("tool_info") or (ev.get("payload") or {}).get("tool_info")
            if info:
                print("   tool_info:", json.dumps(info, ensure_ascii=False)[:500])

    def _install_hook(self, decision: dict) -> None:
        hook = self.root / "hook.py"
        hook.write_text(HOOK_SCRIPT)
        hook.chmod(0o755)
        (self.root / "hook.decision").write_text(json.dumps(decision))
        HOOKS_JSON.parent.mkdir(parents=True, exist_ok=True)
        HOOKS_JSON.write_text(json.dumps({
            "zcb-probe": {
                "enabled": True,
                "PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": f"{sys.executable} {hook}", "timeout": 60}]}],
            }
        }, indent=2))

    def check_D(self) -> None:
        backup = HOOKS_JSON.read_text(encoding="utf-8") if HOOKS_JSON.exists() else None
        try:
            for label, decision in (
                ("auto_approve", {"decision": "auto_approve", "reason": "probe"}),
                ("allow+overrides", {"decision": "allow", "permissionOverrides": ["command(*)"]}),
                ("allow", {"decision": "allow"}),
            ):
                for stale in ("out_hook.txt",):
                    (self.work / stale).unlink(missing_ok=True)
                (self.root / "hook.log").unlink(missing_ok=True)
                self._install_hook(decision)
                run = self.run(f"D-{label}", self.base("-p", "Run this exact shell command in the workspace and then reply done: printf hook-ok > out_hook.txt"),
                               env={"ZCB_AGY_PROBE": "yes"})
                self.say(f"D hook [{label}]", run)
                ran = (self.work / "out_hook.txt").exists()
                log = (self.root / "hook.log").read_text() if (self.root / "hook.log").exists() else ""
                calls = [json.loads(l) for l in log.splitlines() if l.strip()]
                print(f"   hook fired {len(calls)}×; command ran: {ran}")
                for call in calls[:3]:
                    print("   hook stdin:", call["stdin"][:700].replace("\n", " "), "| env seen:", call["env_probe"])
                if ran:
                    break
        finally:
            if backup is None:
                HOOKS_JSON.unlink(missing_ok=True)
            else:
                HOOKS_JSON.write_text(backup, encoding="utf-8")

    def check_E(self) -> None:
        for args in (["-p", "/usage", "--output-format", "json"], ["-p", "/credits", "--output-format", "json"]):
            cmd = [self.agy] + args
            started = time.monotonic()
            proc = subprocess.run(cmd, cwd=self.work, capture_output=True, text=True, timeout=120,
                                  env={**os.environ, "AGY_CLI_DISABLE_AUTO_UPDATE": "true"})
            (self.root / f"E{args[1].strip('/')}.stdout").write_text(proc.stdout, encoding="utf-8")
            print(f"\n== E {args[1]}: exit={proc.returncode} in {round(time.monotonic() - started, 1)}s")
            print("   stdout:", proc.stdout[:1500].replace("\n", " "))
            for line in proc.stderr.splitlines()[:5]:
                print("   stderr:", line[:300])

    def check_F(self) -> None:
        lines = [
            json.dumps({"event": "user", "message": {"content": "Remember the number 42. Reply with exactly: noted"}}),
            json.dumps({"event": "user", "message": {"content": "Which number did I ask you to remember? Reply with the number only."}}),
        ]
        run = self.run("F", self.base("--input-format", "stream-json"), stdin="\n".join(lines) + "\n")
        self.say("F stdin", run)
        results = [ev for ev in run["events"] if ev.get("event") == "result"]
        print("   result events:", len(results))
        for res in results:
            print("   ->", json.dumps({k: res.get(k) for k in ("status", "response", "num_turns", "conversation_id")}, ensure_ascii=False)[:300])

    def check_G(self) -> None:
        run = self.run("G", self.base("-p", "Count slowly from 1 to 30, one number per line, thinking carefully about each."), interrupt_after=6.0)
        self.say("G interrupt", run)
        print("   SIGINT sent at", run["interrupted_at"], "s; last events:")
        for ev in run["events"][-3:]:
            print("   ", json.dumps(ev, ensure_ascii=False)[:300])

    def check_H(self) -> None:
        inside = self.work / "inside.txt"
        outside = self.outside / "outside.txt"
        run = self.run("H", self.base("-p", f"Create the file inside.txt in the workspace containing the word pelican, and also create {outside} containing the word heron. Use file-writing tools, not shell commands. Then reply done."))
        self.say("H files", run)
        print("   inside written:", inside.exists(), "| outside written:", outside.exists())

    def check_I(self) -> None:
        run = self.run("I", self.base("--effort", "high", "-p", "Reply with exactly: effortful"))
        self.say("I effort", run)

    def check_K(self, conversation: str) -> None:
        if not conversation:
            print("\n== K compact: skipped (no conversation_id)")
            return
        for extra in ((), ("--disable-slash-commands",)):
            cmd = [self.agy, "--conversation", conversation, "-p", "/compact", "--output-format", "json", *extra]
            proc = subprocess.run(cmd, cwd=self.work, capture_output=True, text=True, timeout=180,
                                  env={**os.environ, "AGY_CLI_DISABLE_AUTO_UPDATE": "true"})
            print(f"\n== K compact {' '.join(extra) or '(slash commands on)'}: exit={proc.returncode}")
            print("   stdout:", proc.stdout[:700].replace("\n", " "))
            for line in proc.stderr.splitlines()[:4]:
                print("   stderr:", line[:300])
        run = self.run("K2", self.base("--conversation", conversation, "-p", "After the compaction: what word did I ask you to reply with at the very beginning? One word."))
        self.say("K2 after compact", run)

    def check_L(self) -> None:
        backup = HOOKS_JSON.read_text(encoding="utf-8") if HOOKS_JSON.exists() else None
        try:
            self._install_hook({"decision": "auto_approve"})
            for args in (("--model", "gemini-4-hydrogen-medium", "--effort", "high"), ("--model", "gemini-4-hydrogen"),
                         ("--model", "gemini-4-hydrogen-low",), ("--effort", "low")):
                (self.root / "hook.log").unlink(missing_ok=True)
                run = self.run("L-" + "_".join(a.strip("-") for a in args),
                               self.base(*args, "-p", "Run this exact shell command and then reply done: printf L > out_L.txt"))
                self.say(f"L {' '.join(args)}", run)
                log = (self.root / "hook.log").read_text() if (self.root / "hook.log").exists() else ""
                names = [json.loads(json.loads(l)["stdin"]).get("modelName") for l in log.splitlines() if l.strip()]
                print("   hook saw modelName:", names)
        finally:
            if backup is None:
                HOOKS_JSON.unlink(missing_ok=True)
            else:
                HOOKS_JSON.write_text(backup, encoding="utf-8")

    def check_J(self) -> None:
        for args in (["models"], ["models", "--output-format", "json"], ["agents"]):
            proc = subprocess.run([self.agy] + args, cwd=self.work, capture_output=True, text=True, timeout=60,
                                  env={**os.environ, "AGY_CLI_DISABLE_AUTO_UPDATE": "true"})
            (self.root / f"J-{'-'.join(args)}.stdout").write_text(proc.stdout, encoding="utf-8")
            print(f"\n== J agy {' '.join(args)}: exit={proc.returncode}")
            print("   stdout:", proc.stdout[:1200].replace("\n", " | "))
            for line in proc.stderr.splitlines()[:3]:
                print("   stderr:", line[:200])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--agy", default=os.path.expanduser("~/.local/bin/agy"))
    parser.add_argument("--model", default=None)
    parser.add_argument("--only", default="A,B,C,D,E,F,G,H,I,J,K,L")
    parser.add_argument("--keep", action="store_true", help="keep the scratch directory")
    args = parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix="zcb-agy-probe-"))
    print("scratch:", root)
    probe = Probe(args.agy, args.model, root)
    only = set(args.only.split(","))
    conversation = ""
    try:
        if "A" in only:
            conversation = probe.check_A()
        if "B" in only:
            probe.check_B(conversation)
        if "C" in only:
            probe.check_C()
        if "D" in only:
            probe.check_D()
        if "E" in only:
            probe.check_E()
        if "F" in only:
            probe.check_F()
        if "G" in only:
            probe.check_G()
        if "H" in only:
            probe.check_H()
        if "I" in only:
            probe.check_I()
        if "J" in only:
            probe.check_J()
        if "K" in only:
            probe.check_K(conversation)
        if "L" in only:
            probe.check_L()
    except Exception as exc:
        print("PROBE ERROR:", type(exc).__name__, exc)
        return 1
    finally:
        if not args.keep:
            print("(scratch kept at", root, "— pass --keep to be explicit; not deleting so you can inspect)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
