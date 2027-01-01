#!/usr/bin/env python3
"""Do `/rewind -N` and `/fork -N` drop the right turns on the real Claude Code, at no cost?

  .venv/bin/python tools/probe_rewind.py [--claude PATH]

The Bot's own ClaudeRunner against the real CLI, with an isolated config, a
fake API key and the Messages API served on 127.0.0.1 (probe_reminders'
FakeMessages): no credentials, no model call, nothing spent. Checks:

  1. rewind: after turns A, B, C, keeping A (`--resume-session-at`, no fork),
     the next turn's request carries A and the new prompt but not B or C, and
     the conversation chain reads A, D;
  2. fork: a fork kept up to A (`--fork-session --resume-session-at`) carries A
     and its own prompt, not what the source said after A; the source is intact;
  3. neither step reached the model (the runner refuses if one did).

Exit 1 if any check fails. Run after a CLI upgrade (docs/CLI-UPGRADE.md).
"""
from __future__ import annotations

import argparse
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from coding_wand.claude_runner import ClaudeRunner
from coding_wand.native_sync import chain_turns
from probe_reminders import FakeMessages


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--claude", default=os.path.realpath(os.path.expanduser("~/.local/bin/claude")))
    args = parser.parse_args()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeMessages)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = Path(tempfile.mkdtemp(prefix="zcb-rewind-"))
    config, work = root / "cfg", root / "work"
    for path in (config, work, root / "home", root / "logs"):
        path.mkdir()
    runner = ClaudeRunner(
        claude_bin=args.claude, projects_dir=config / "projects", logs_dir=root / "logs",
        allowed_dirs=(str(work),), allowed_tools=("Bash",), permission_mode="acceptEdits",
        setting_sources="", idle_timeout=60, total_timeout=120,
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

    counter = iter(range(1, 100))

    def turn(session: str, prompt: str) -> str:
        FakeMessages.requests.clear()
        result = runner.run_turn(turn_id=f"probe-{next(counter)}", cwd=str(work), prompt=prompt,
                                 cli_session_id=session, model="claude-opus-5-5")
        if result.status != "done":
            raise RuntimeError(f"turn {prompt!r}: {result.status} {(result.error or '')[:300]}")
        return json.dumps([body.get("messages") for body in FakeMessages.requests], ensure_ascii=False)

    try:
        source = "00000000-0000-4000-8000-000000000001"
        for word in ("ALPHA-1", "BRAVO-2", "CHARLIE-3"):
            turn(source, word)
        turns = chain_turns(runner.transcript_path(source)) or []
        check([t.user_text for t in turns] == ["ALPHA-1", "BRAVO-2", "CHARLIE-3"], f"three turns on the chain: {[t.user_text for t in turns]}")
        keep = turns[0].last

        requests_before = len(FakeMessages.requests)
        runner.rewind(source, str(work), keep)
        check(len(FakeMessages.requests) == requests_before, "rewind: no request reached the API")
        sent = turn(source, "DELTA-4")
        check("ALPHA-1" in sent and "DELTA-4" in sent, "rewind: the next request carries the kept turn and the new prompt")
        check("BRAVO-2" not in sent and "CHARLIE-3" not in sent, "rewind: the dropped turns are not sent")
        after = [t.user_text for t in chain_turns(runner.transcript_path(source)) or []]
        check(after == ["ALPHA-1", "DELTA-4"], f"rewind: the chain reads {after}")

        forked = runner.fork_thread(source, str(work), keep_until=keep)
        check(forked != source, "fork: a new session id")
        sent = turn(forked, "ECHO-5")
        check("ALPHA-1" in sent and "ECHO-5" in sent, "fork: its request carries the kept turn and its own prompt")
        check("DELTA-4" not in sent, "fork: what the source said after the cut is not sent")
        check([t.user_text for t in chain_turns(runner.transcript_path(source)) or []] == ["ALPHA-1", "DELTA-4"],
              "fork: the source is unchanged")
    except Exception as exc:
        check(False, f"probe aborted: {exc}")
    finally:
        server.shutdown()
        shutil.rmtree(root, ignore_errors=True)
    print(f"{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
