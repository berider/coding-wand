#!/usr/bin/env python3
"""Does `/permission manual` work on the real Claude Code, at no cost?

  .venv/bin/python tools/probe_permission.py [--claude PATH]

The Bot's own ClaudeRunner against the real CLI, with an isolated config, a
fake API key and the Messages API served on 127.0.0.1 (probe_reminders'
FakeMessages): no credentials, no model call, nothing spent. A turn runs with
`permission_mode="manual"`; its `can_use_tool` requests are answered through
`answer_permission`, as the topic's 允许 / 拒绝 would. Checks:

  1. asked: a Bash command waits for an answer (the turn is not cut off by
     the idle watchdog meanwhile); allowed, it runs;
  2. denied: refused with a note, the command does not run and the note
     reaches the model;
  3. not asked: reading a file goes through without a request;
  4. reported: the CLI reports `default` for manual, which the Bot treats as
     the same mode;
  5. nobody: a turn without `on_permission` (a tick) is refused at once;
  6. prefix: the same session resumed in manual after auto sends other tool
     definitions — why keepalive pauses on a switch (executor.cache_change).
     If this one fails, the CLI made the switch cache-safe and that pause can go.
  7. remember: 永久允许 sends the CLI's own `addRules`/`localSettings`
     suggestion back as `updatedPermissions`; the CLI writes it into
     `<cwd>/.claude/settings.local.json` and the next turn runs the same
     command without asking.

Exit 1 if any check fails. Run after a CLI upgrade (docs/CLI-UPGRADE.md).
"""
from __future__ import annotations

import argparse
import http.server
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from coding_wand.claude_runner import ClaudeRunner, TurnCallbacks, same_permission_mode
from probe_reminders import FakeMessages


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--claude", default=os.path.realpath(os.path.expanduser("~/.local/bin/claude")))
    args = parser.parse_args()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeMessages)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = Path(tempfile.mkdtemp(prefix="zcb-permission-"))
    config, work = root / "cfg", root / "work"
    for path in (config, work, root / "home", root / "logs"):
        path.mkdir()
    (work / "notes.txt").write_text("hello\n")
    runner = ClaudeRunner(
        claude_bin=args.claude, projects_dir=config / "projects", logs_dir=root / "logs",
        allowed_dirs=(str(work),), setting_sources="", idle_timeout=3, total_timeout=600,
        base_env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(root / "home")},
    )
    plain_env = runner.build_env
    runner.build_env = lambda: {**plain_env(), "CLAUDE_CONFIG_DIR": str(config),
                                "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}",
                                "ANTHROPIC_API_KEY": "sk-ant-fake-local-probe",
                                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
    failures: list[str] = []

    def check(ok: bool, what: str) -> None:
        print(("OK   " if ok else "FAIL ") + what)
        if not ok:
            failures.append(what)

    made, refused = work / "made", work / "refused"
    script = "SCRIPT=" + json.dumps([
        ["Bash", {"command": f"touch {made}", "description": "make it"}],
        ["Read", {"file_path": str(work / "notes.txt")}],
        ["Bash", {"command": f"touch {refused}", "description": "make the other"}],
    ])
    asks: list = []

    def on_permission(ask) -> None:
        asks.append(ask)
        def answer() -> None:
            time.sleep(4)
            allow = len(asks) == 1
            runner.answer_permission("perm-1", ask.request_id, allow=allow,
                                     note="" if allow else "The user declined this action and said: NOTE-4717")
        threading.Thread(target=answer, daemon=True).start()

    FakeMessages.requests.clear()
    result = runner.run_turn(turn_id="perm-1", cwd=str(work), prompt=script, model="claude-opus-5-5",
                             cli_session_id="00000000-0000-4000-8000-000000000901", permission_mode="manual",
                             callbacks=TurnCallbacks(on_permission=on_permission))
    check(result.status == "done", f"asked: the turn finished ({result.status}: {result.error})")
    check([ask.tool_name for ask in asks] == ["Bash", "Bash"], f"asked: two Bash requests, the Read went through ({[a.tool_name for a in asks]})")
    check(made.exists(), "asked: the allowed command ran after a 4 s wait (no idle cut-off)")
    check(not refused.exists(), "denied: the refused command did not run")
    check(any("NOTE-4717" in json.dumps(body.get("messages")) for body in FakeMessages.requests), "denied: the note reached the model")
    init = json.loads((root / "logs" / "perm-1.jsonl").read_text(encoding="utf-8").splitlines()[0])
    reported = init.get("permissionMode")
    check(reported == "default" and same_permission_mode("manual", reported), f"reported: CLI says {reported!r} for manual")

    other = work / "tick-made"
    tick = runner.run_turn(turn_id="perm-2", cwd=str(work), model="claude-opus-5-5",
                           prompt="SCRIPT=" + json.dumps([["Bash", {"command": f"touch {other}", "description": "x"}]]),
                           cli_session_id="00000000-0000-4000-8000-000000000902", permission_mode="manual")
    check(tick.status == "done" and not other.exists(), f"nobody: refused at once, nothing ran ({tick.status})")

    firsts = []
    for index, permission in enumerate(("auto", "manual")):
        FakeMessages.requests.clear()
        runner.run_turn(turn_id=f"perm-3{index}", cwd=str(work), prompt=f"say ok {index}", model="claude-opus-5-5",
                        cli_session_id="00000000-0000-4000-8000-000000000903", permission_mode=permission)
        firsts.append(next((body for body in FakeMessages.requests if body.get("messages")), {}))
    tools = [{tool.get("name"): json.dumps(tool, sort_keys=True) for tool in body.get("tools") or []} for body in firsts]
    changed = sorted(name for name in set(tools[0]) | set(tools[1]) if tools[0].get(name) != tools[1].get(name))
    check(bool(changed) and firsts[0].get("system") == firsts[1].get("system"),
          f"prefix: auto -> manual changes tool definitions {changed} (system unchanged), so keepalive pauses on a switch")

    runner.setting_sources = "user,project,local"
    kept = work / "kept"
    remembered: list = []

    def remember(ask) -> None:
        remembered.append(ask)
        threading.Thread(target=lambda: (time.sleep(1), runner.answer_permission("perm-4", ask.request_id, allow=True, remember=True)),
                         daemon=True).start()

    runner.run_turn(turn_id="perm-4", cwd=str(work), model="claude-opus-5-5",
                    prompt="SCRIPT=" + json.dumps([["Bash", {"command": f"touch {kept}", "description": "keep"}]]),
                    cli_session_id="00000000-0000-4000-8000-000000000904", permission_mode="manual",
                    callbacks=TurnCallbacks(on_permission=remember))
    local = work / ".claude" / "settings.local.json"
    rules = json.loads(local.read_text(encoding="utf-8")).get("permissions", {}).get("allow", []) if local.exists() else []
    check(remembered and remembered[0].rule_names() == [f"Bash(touch {kept})"] and f"Bash(touch {kept})" in rules,
          f"remember: the suggestion {remembered[0].rule_names() if remembered else []} is in {local.name} after 永久允许 ({rules})")
    kept.unlink(missing_ok=True)
    asked_again: list = []

    def asked_anyway(ask) -> None:
        asked_again.append(ask)
        threading.Thread(target=lambda: runner.answer_permission("perm-5", ask.request_id, allow=False), daemon=True).start()

    runner.run_turn(turn_id="perm-5", cwd=str(work), model="claude-opus-5-5",
                    prompt="SCRIPT=" + json.dumps([["Bash", {"command": f"touch {kept}", "description": "keep"}]]),
                    cli_session_id="00000000-0000-4000-8000-000000000904", permission_mode="manual",
                    callbacks=TurnCallbacks(on_permission=asked_anyway))
    check(not asked_again and kept.exists(), f"remember: the next turn ran the same command without asking ({len(asked_again)} asks)")

    server.shutdown()
    print(f"{len(failures)} failure(s); work dir {root}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
