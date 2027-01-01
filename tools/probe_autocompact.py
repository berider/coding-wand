#!/usr/bin/env python3
"""Does `/autocompact` (`--autocompact`) work on the real Claude Code, at no cost?

  .venv/bin/python tools/probe_autocompact.py [--claude PATH]

The Bot's own ClaudeRunner against the real CLI, with an isolated config, a
fake API key and the Messages API served on 127.0.0.1 (probe_reminders'
FakeMessages): no credentials, no model call, nothing spent. Checks:

  1. prefix: the first request with `/autocompact 40万` (launched as
     `--autocompact 433000`: the CLI compacts CLAUDE_COMPACT_RESERVE before the
     value, tools/probe_context_usage.py) has the same system prompt, tools,
     model, thinking, effort and context management as one without — so
     setting it costs the prompt cache nothing;
  2. compacts: once an answer reports 450k of context, the next turn with the
     setting starts with a compaction (compact_boundary, an extra request);
  3. default: the same session size without the flag does not compact.

Exit 1 if any check fails. Run after a CLI upgrade (docs/CLI-UPGRADE.md).
"""
from __future__ import annotations

import argparse
import http.server
import os
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from coding_wand.claude_runner import ClaudeRunner
from probe_reminders import FakeMessages

PREFIX_FIELDS = ("system", "tools", "model", "thinking", "output_config", "tool_choice", "context_management")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--claude", default=os.path.realpath(os.path.expanduser("~/.local/bin/claude")))
    args = parser.parse_args()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeMessages)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = Path(tempfile.mkdtemp(prefix="zcb-autocompact-"))
    config, work = root / "cfg", root / "work"
    for path in (config, work, root / "home", root / "logs"):
        path.mkdir()
    runner = ClaudeRunner(
        claude_bin=args.claude, projects_dir=config / "projects", logs_dir=root / "logs",
        allowed_dirs=(str(work),), allowed_tools=("Bash",), permission_mode="acceptEdits",
        setting_sources="", idle_timeout=60, total_timeout=600,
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

    def turn(session: int, turn_id: str, prompt: str, autocompact: int | None):
        FakeMessages.requests.clear()
        result = runner.run_turn(turn_id=turn_id, cwd=str(work), prompt=prompt, model="claude-opus-5-5",
                                 cli_session_id=f"00000000-0000-4000-8000-{session:012d}", autocompact=autocompact)
        raw = (root / "logs" / f"{turn_id}.jsonl").read_text(encoding="utf-8")
        return result, raw, list(FakeMessages.requests)

    _, _, plain = turn(601, "plain-1", "say ok", None)
    _, _, flagged = turn(602, "flag-1", "say ok", 400_000)
    first = [next((body for body in bodies if body.get("messages")), {}) for bodies in (plain, flagged)]
    check(all(body.get("system") and body.get("tools") for body in first), "prefix: both requests were seen")
    same = {field: first[0].get(field) == first[1].get(field) for field in PREFIX_FIELDS}
    check(all(same.values()), f"prefix: identical with and without the flag {same}")

    FakeMessages.input_tokens = 450_000
    try:
        for session, label, window in ((602, "flag", 400_000), (601, "plain", None)):
            turn(session, f"{label}-2", "say ok again", window)
            result, raw, bodies = turn(session, f"{label}-3", "third", window)
            compacted = '"compact_boundary"' in raw
            if window:
                check(result.status == "done" and compacted and len(bodies) >= 2,
                      f"compacts: past 400k the next turn compacted first ({len(bodies)} requests)")
            else:
                check(result.status == "done" and not compacted and len(bodies) == 1,
                      f"default: at 450k without the flag nothing was compacted ({len(bodies)} request)")
    finally:
        FakeMessages.input_tokens = 10

    server.shutdown()
    print(f"{len(failures)} failure(s); work dir {root}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
