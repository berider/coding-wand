
from __future__ import annotations

from typing import Any

import mock_asks

WHO = {"app": "Wand", "user": "Sam", "device": "Phone · Chrome", "other_device": "Desk PC · Firefox"}
MACHINE_ONE = "workstation"
MACHINE_TWO = "laptop"

WORKING = "Split the upload module"
ASKED = "Split `harbor/upload.py` into a parser and a store. Keep the public API as it is, and run the tests."
ANSWER = "\n\n".join([
    "The parser is split out and every test passes.",
    "- `harbor/upload/parse.py` reads the request and checks the three limits (size, type, name);\n"
    "- `harbor/upload/store.py` writes the file and does nothing else;\n"
    "- `handle_upload()` keeps its signature, so no caller changes.",
    "| | before | after |\n|---|---:|---:|\n| lines in `upload.py` | 418 | 96 |\n| tests | 203 | 212 |",
    "Moving the checks out of `views.py` is next. Shall I go on in this turn?",
])

RELEASE = "Release checklist for 2.4"
RELEASE_SAID = ("Tests pass (212) and the changelog is written. Two things before I tag:\n\n"
                "❓ Tag this one 2.4.0, or 2.4.0-rc1 first? Reply \"2.4.0\" or \"rc1\"\n\n"
                "❓ Migration 0042 rewrites the orders table (about 3 minutes). Reply \"with the deploy\" or \"tonight\"")
NIGHTLY = "Nightly sync timeout"
NIGHTLY_SAID = ("The 02:10 sync waits on a lock the backup holds until 02:40.\n\n"
                "❓ Move the backup to 03:00, or let the sync retry? Reply \"move the backup\" or \"retry\"")

ASK_FOOTER = ("*Reply in this topic. If the task is still running, your answer goes to it. If it has finished, your answer becomes "
              "the next turn.*")


def _ask(label: str, items: list[tuple[str, int, str]], ref: str) -> str:
    blocks = [f"**❓ Waiting on you · {label}** ({len(items)})"]
    for number, (text, entry, at) in enumerate(items, 1):
        blocks.append(f"**{number}.** {text}\n*(progress entry {entry} · {at})*")
    blocks.append(ASK_FOOTER + f" *turn {ref}*")
    return "\n\n".join(blocks)


def _waiting_turn(m: Any, store: Any, conv: dict, asked: str, label: str, tools: list[str], said: str, ref: str,
                  at: str) -> None:
    start = conv["last_ts"] - 240
    store.add_message(conv["id"], "me", asked, start, reactions=["check"])
    entries = [("工具", text) for text in tools] + [("进度", said)]
    meta = "model opus-5 · permission auto · context 52k/167k (31%)" if label == "Claude Code" else \
        "model gpt-6-codex · permission auto · context 38k/258k (15%)"
    store.add_message(conv["id"], "bot", m.card(label, entries, running=False, meta=meta, english=True),
                      start + 30, kind="progress")
    items = [(text, len(entries), at) for text in mock_asks._items(said)]
    store.add_message(conv["id"], "bot", _ask(label, items, ref), conv["last_ts"])


def seed(m: Any, store: Any) -> None:
    now = store.clock.now()
    minute, hour, day = 60.0, 3600.0, 86400.0
    store.machines[1]["name"] = MACHINE_ONE
    store.machines[2] = {"id": 2, "name": MACHINE_TWO, "away": False, "removed": False, "paths": "posix"}

    work = store.add_conv(WORKING, "claude", "/srv/projects/harbor-api", now - 2 * minute, busy=True)
    store.add_message(work["id"], "me", "Read the upload code first and tell me where the limits are checked.",
                      now - 42 * minute, reactions=["check"])
    store.add_message(work["id"], "bot", "Read. The upload code is in `harbor/upload.py`, about 400 lines; the "
                      "limits are checked in three places.", now - 40 * minute)
    store.add_message(work["id"], "me", ASKED, now - 3 * minute, reactions=["eyes"])
    store.add_message(work["id"], "bot", m.turn_card("Claude Code", 3, running=True, english=True), now - 2 * minute,
                      kind="progress")
    worker = store.add_conv("Code review", "claude", "/srv/projects/harbor-api", now - 1 * minute,
                            busy=True)
    worker["worker"] = {"of": work["id"], "number": 1, "state": "running"}
    store.add_message(worker["id"], "bot", f"**🧰 worker 1 · from \"{WORKING}\" · running**\n\nThe brief and the "
                      "report are in the working directory.", worker["last_ts"])

    release = store.add_conv(RELEASE, "claude", "/srv/projects/harbor-api", now - 9 * minute, unread=True)
    _waiting_turn(m, store, release, "Before 2.4: run the tests, check the migrations, write the changelog.",
                  "Claude Code", ["Bash `pytest -q`", "Read `migrations/0042_orders_region.py`",
                                  "Bash `git log v2.3.0..HEAD --oneline`", "Edit `CHANGELOG.md`"],
                  RELEASE_SAID, "a41c", "14:17")
    nightly = store.add_conv(NIGHTLY, "codex", "/srv/projects/night-jobs", now - 48 * minute, unread=True)
    _waiting_turn(m, store, nightly, "Last night's 02:10 sync timed out. Look at the logs and tell me why.",
                  "Codex", ["Bash `journalctl -u night-sync --since 01:50`", "Read `jobs/sync.py`"],
                  NIGHTLY_SAID, "a41c", "13:38")

    garden = store.add_conv("Garden site: a gallery page", "claude", "/home/dev/work/garden-site", now - 3 * hour,
                            machine=2)
    store.add_message(garden["id"], "me", "Add a gallery page with the photos in `public/garden/`.",
                      garden["last_ts"] - 5 * minute, reactions=["check"])
    store.add_message(garden["id"], "bot", "The gallery is at `/gallery`: 24 photos in a grid, loaded lazily.",
                      garden["last_ts"])
    store.add_conv("Sort photos by date", "antigravity", "/home/dev/work/photo-sorter", now - 1 * day - 2 * hour,
                   machine=2)
    store.add_conv("Weekly report numbers", "antigravity", "/srv/projects/weekly-report", now - 2 * day)
    store.add_conv("Move the config to TOML", "claude", "/srv/projects/harbor-api", now - 3 * day)
    store.add_conv("CSV export: unit tests", "codex", "/srv/projects/export-tool", now - 6 * day)
    notices = store.add_conv("Bot news", None, None, now - 9 * day)
    store.add_message(notices["id"], "bot", "**CLI version**\n\nClaude Code went from 2.1.352 to 2.1.353; the next "
                      "turn uses it.", notices["last_ts"])
    store.add_conv("Images: quality 80 or 90", "claude", "/srv/projects/media-lab", now - 13 * day)
    for conv in store.convs.values():
        if not any(message["conversation"] == conv["id"] for message in store.messages):
            store.add_message(conv["id"], "me", f"Start: {conv['title']}", conv["last_ts"] - 60, reactions=["check"])
            store.add_message(conv["id"], "bot", f"All right: \"{conv['title']}\". First, where things stand.",
                              conv["last_ts"])


def finish(m: Any, store: Any) -> None:
    with store.lock:
        work = next(c for c in store.convs.values() if c["title"] == WORKING)
        mine = [message for message in store.messages if message["conversation"] == work["id"]]
        card = [message for message in mine if message["kind"] == "progress"][-1]
        asked = [message for message in mine if message["from"] == "me"][-1]
    store.edit(card, m.turn_card("Claude Code", 4, running=False, english=True))
    store.react(asked, [])
    store.react(asked, ["check"])
    store.post(work["id"], "bot", ANSWER)
    store.set_busy(work["id"], False)
