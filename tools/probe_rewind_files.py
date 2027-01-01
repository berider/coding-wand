#!/usr/bin/env python3
"""Does `/rewind` put files back on the real Claude Code, at no cost?

  .venv/bin/python tools/probe_rewind_files.py [--claude PATH]

The Bot's own ClaudeRunner against the real CLI, with an isolated config, a
fake API key and the Messages API served on 127.0.0.1 (probe_reminders'
FakeMessages): no credentials, no model call, nothing spent. Every Bot turn
runs with CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING; `rewind_files` is sent to
a resumed process of its own. Checks:

  1. prefix: the backups change nothing in the request (system, tools, model,
     thinking, effort, context management);
  2. preview: a dry run to the second turn names the file it changed and the
     one it created, with line counts, and touches neither;
  3. restore: the real run puts the changed file back and deletes the new one,
     without a single API request;
  4. no backup: a turn from before backups were on says so (canRewind false).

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
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from coding_wand import claude_runner
from coding_wand.claude_runner import ClaudeRunner
from coding_wand.native_sync import chain_turns
from probe_reminders import FakeMessages

PREFIX_FIELDS = ("system", "tools", "model", "thinking", "output_config", "context_management")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--claude", default=os.path.realpath(os.path.expanduser("~/.local/bin/claude")))
    args = parser.parse_args()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeMessages)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = Path(tempfile.mkdtemp(prefix="zcb-rewind-files-"))
    config, work = root / "cfg", root / "work"
    for path in (config, work, root / "home", root / "logs"):
        path.mkdir()
    runner = ClaudeRunner(
        claude_bin=args.claude, projects_dir=config / "projects", logs_dir=root / "logs",
        allowed_dirs=(str(work),), allowed_tools=("Bash", "Write", "Edit", "Read"), permission_mode="acceptEdits",
        setting_sources="", idle_timeout=60, total_timeout=600,
        base_env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(root / "home")},
    )
    plain_env = runner.build_env
    runner.build_env = lambda: {**plain_env(), "CLAUDE_CONFIG_DIR": str(config),
                                "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}",
                                "ANTHROPIC_API_KEY": "sk-ant-fake-local-probe",
                                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
    failures: list[str] = []
    model = "claude-opus-5-5"

    def check(ok: bool, what: str) -> None:
        print(("OK   " if ok else "FAIL ") + what)
        if not ok:
            failures.append(what)

    def turn(session: int, turn_id: str, prompt: str):
        return runner.run_turn(turn_id=turn_id, cwd=str(work), prompt=prompt, model=model,
                               cli_session_id=f"00000000-0000-4000-8000-{session:012d}")

    def script(*steps) -> str:
        return "SCRIPT=" + json.dumps(list(steps))

    original = claude_runner.FILE_CHECKPOINTS_ENV
    claude_runner.FILE_CHECKPOINTS_ENV = "ZCB_PROBE_NO_CHECKPOINTS"
    FakeMessages.requests.clear()
    turn(800, "off-1", "say ok")
    without = next((body for body in FakeMessages.requests if body.get("messages")), {})
    claude_runner.FILE_CHECKPOINTS_ENV = original
    FakeMessages.requests.clear()
    turn(801, "on-1", "say ok")
    with_backups = next((body for body in FakeMessages.requests if body.get("messages")), {})
    same = {field: without.get(field) == with_backups.get(field) for field in PREFIX_FIELDS}
    check(bool(without.get("system")) and all(same.values()), f"prefix: identical with and without backups {same}")

    a, b = work / "a.txt", work / "b.txt"
    session = "00000000-0000-4000-8000-000000000802"
    turn(802, "w-1", script(["Write", {"file_path": str(a), "content": "v1\n"}]))
    turn(802, "w-2", script(["Edit", {"file_path": str(a), "old_string": "v1", "new_string": "v2"}],
                            ["Write", {"file_path": str(b), "content": "new\n"}]))
    check(a.read_text() == "v2\n" and b.exists(), "setup: the second turn changed a.txt and created b.txt")
    turns = chain_turns(runner.transcript_path(session)) or []
    point = turns[1].prompt if len(turns) > 1 else ""
    preview = runner.rewind_files(session, str(work), point, dry_run=True)
    check(preview.possible and sorted(preview.files) == sorted([str(a), str(b)]) and preview.insertions is not None,
          f"preview: names both files with line counts ({preview})")
    check(a.read_text() == "v2\n" and b.exists(), "preview: nothing touched")
    FakeMessages.requests.clear()
    done = runner.rewind_files(session, str(work), point, dry_run=False)
    check(done.possible and a.read_text() == "v1\n" and not b.exists(), f"restore: a.txt is v1 again, b.txt gone ({done})")
    check(not FakeMessages.requests, f"restore: no API request ({len(FakeMessages.requests)})")

    claude_runner.FILE_CHECKPOINTS_ENV = "ZCB_PROBE_NO_CHECKPOINTS"
    turn(803, "old-1", script(["Write", {"file_path": str(work / "c.txt"), "content": "x\n"}]))
    claude_runner.FILE_CHECKPOINTS_ENV = original
    old = chain_turns(runner.transcript_path("00000000-0000-4000-8000-000000000803")) or []
    none = runner.rewind_files("00000000-0000-4000-8000-000000000803", str(work), old[0].prompt if old else "", dry_run=True)
    check(not none.possible and (work / "c.txt").exists(), f"no backup: said so, file left alone ({none})")

    server.shutdown()
    print(f"{len(failures)} failure(s); work dir {root}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
