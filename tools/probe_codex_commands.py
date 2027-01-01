#!/usr/bin/env python3
"""Where does the real Codex put the commands it runs, and do they end with a turn the Bot ends?

  PYTHONPATH=src .venv/bin/python tools/probe_codex_commands.py [--codex PATH] [--model NAME] [--only shape,kill,dies,stop]

The Bot's own CodexRunner against the real `codex app-server`, signed in: each step is one
small turn on the account (the model is asked to run one shell command and is cut off while
it runs). A scratch workspace under /tmp; the sandbox setting is the runner's own, as in every
Codex turn of the Bot.

  shape  while the command runs: its line of parents up to the app-server (pid, parent, process
         group, session), and whether `command_children` of the app-server finds it. That decides
         what reaches it: the app-server's process group is signalled as a whole (`killpg`), a
         direct child in a session of its own is found by `command_children`, anything else by
         neither.
  kill   the app-server is terminated while the command runs, as the Bot does on a time limit
         or an error (`_terminate`): is the command gone within 10 s?
  dies   the app-server alone is killed from outside (SIGKILL, as the kernel's OOM killer would):
         the runner sees it gone and closes (`_end_group`, with what `watch_commands` noted): is
         the command gone within 10 s?
  stop   `/stop` (`turn/interrupt`): is the command gone within 10 s, and the turn `interrupted`?

Exit 1 if a command outlives its turn. Run after a Codex upgrade (docs/CLI-UPGRADE.md).
"""

from __future__ import annotations

import argparse
import os
import signal
import tempfile
import threading
import time
from pathlib import Path

from coding_wand.claude_runner import TurnCallbacks, _terminate, command_children
from coding_wand.codex_runner import CodexRunner

SECONDS = {"shape": 61, "kill": 62, "dies": 63, "stop": 64}


def stat(pid: int) -> dict | None:
    try:
        fields = Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace").rpartition(")")[2].split()
        command = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace").strip()
    except OSError:
        return None
    return {"pid": pid, "state": fields[0], "ppid": int(fields[1]), "pgrp": int(fields[2]), "session": int(fields[3]),
            "command": command}


def find(marker: str) -> list[dict]:
    found = []
    for entry in os.listdir("/proc"):
        if entry.isdigit() and int(entry) != os.getpid():
            info = stat(int(entry))
            if info and info["state"] != "Z" and marker in info["command"] and "probe_codex_commands" not in info["command"] \
                    and "app-server" not in info["command"]:
                found.append(info)
    return sorted(found, key=lambda info: info["pid"])


def wait_for(check, seconds: float):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.2)
    return check()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--codex", default=os.path.expanduser("~/.local/bin/codex"))
    parser.add_argument("--model", default=None, help="default: what ~/.codex/config.toml says")
    parser.add_argument("--only", default="shape,kill,dies,stop")
    args = parser.parse_args()
    only = [name for name in args.only.split(",") if name]
    work = Path(tempfile.mkdtemp(prefix="zcb-codex-commands-"))
    (work / "ws").mkdir()
    runner = CodexRunner(codex_bin=args.codex, codex_home=Path.home() / ".codex", logs_dir=work / "logs",
                         idle_timeout=120.0, total_timeout=300.0)
    failures = 0

    def turn(name: str):
        marker = f"time.sleep({SECONDS[name]})"
        prompt = ("Run exactly this one shell command, wait for it to finish, and then reply with exactly: done\n\n"
                  f"python3 -c 'import time; time.sleep({SECONDS[name]})'")
        holder: dict = {}

        def run() -> None:
            holder["result"] = runner.run_turn(turn_id=f"probe-{name}", cwd=str(work / "ws"), prompt=prompt,
                                               cli_session_id=None, model=args.model, effort="low",
                                               callbacks=TurnCallbacks())

        thread = threading.Thread(target=run, daemon=True, name=f"turn-{name}")
        thread.start()
        seen = wait_for(lambda: find(marker), 90)
        return thread, holder, marker, seen

    def server_of(name: str):
        with runner._lock:
            server = runner._servers.get(f"probe-{name}")
        return server.process if server is not None else None

    def gone(marker: str) -> bool:
        return bool(wait_for(lambda: not find(marker), 10))

    def end(name: str, thread: threading.Thread, holder: dict, marker: str) -> None:
        thread.join(timeout=60)
        result = holder.get("result")
        print(f"   the turn: {getattr(result, 'status', 'still running')}"
              + (f" | {(result.error or '')[:110]}" if result is not None and result.error else ""))
        for left in find(marker):
            try:
                os.kill(left["pid"], signal.SIGKILL)
            except OSError:
                pass
        if thread.is_alive() and server_of(name) is not None:
            _terminate(server_of(name))

    for name in only:
        print(f"== {name}")
        thread, holder, marker, seen = turn(name)
        process = server_of(name)
        if not seen or process is None:
            print("   the command was never seen running (the model did not run it, or the turn failed first)")
            failures += 1
            end(name, thread, holder, marker)
            continue
        server = stat(process.pid) if name == "shape" else None
        if name == "shape" and server is None:
            print("   the app-server was gone before it could be looked at")
            failures += 1
        elif name == "shape":
            print(f"   app-server: pid {server['pid']} pgrp {server['pgrp']} session {server['session']}")
            for info in seen:
                chain, at = [], info
                while at and at["pid"] != process.pid and at["pid"] > 1 and len(chain) < 8:
                    words = at["command"].split()
                    chain.append(f"pid {at['pid']} ppid {at['ppid']} pgrp {at['pgrp']} session {at['session']} | "
                                 + " ".join([os.path.basename(words[0]), *words[1:]])[:60])
                    at = stat(at["ppid"])
                print("   command:    " + "\n               ".join(chain)
                      + ("" if at and at["pid"] == process.pid else "\n               (its line of parents does not reach the app-server)"))
            children = command_children(process.pid) or set()
            in_group = [info["pid"] for info in seen if info["pgrp"] == server["pgrp"]]
            in_sessions = [info["pid"] for info in seen if info["session"] in children]
            print(f"   command_children(app-server): {sorted(children)}")
            print(f"   in the app-server's process group (killpg reaches them): {in_group}")
            print(f"   in a session led by a direct child (signal_sessions reaches them): {in_sessions}")
            unreached = [info["pid"] for info in seen if info["pid"] not in in_group and info["pid"] not in in_sessions]
            print(f"   reached by neither: {unreached}")
            _terminate(process)
        elif name == "kill":
            _terminate(process)
            ok = gone(marker)
            print(f"   {'OK  ' if ok else 'FAIL'} after _terminate(app-server): the command is gone within 10 s: {ok}")
            failures += not ok
        elif name == "dies":
            time.sleep(4)
            os.kill(process.pid, signal.SIGKILL)
            ok = gone(marker)
            print(f"   {'OK  ' if ok else 'FAIL'} after the app-server alone was killed: the command is gone within 10 s: {ok}")
            failures += not ok
        elif name == "stop":
            print(f"   stop(): {runner.stop('probe-stop')}")
            ok = gone(marker)
            print(f"   {'OK  ' if ok else 'FAIL'} after /stop: the command is gone within 10 s: {ok}")
            failures += not ok
        end(name, thread, holder, marker)
    print(f"{failures} failure(s); work dir {work}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
