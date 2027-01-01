#!/usr/bin/env python3
"""The console to try by hand: the service and a Bot of its own, started together on this machine.

    python console/together/local.py DIR --fake-cli        the Bot's test fakes as the three CLIs
    python console/together/local.py DIR [--bot-env FILE]  the real CLIs, as a Bot of this user uses them

Everything is kept in DIR (made if it is not there; started again on the same DIR, it goes on where it
was). The page and the Bot speak one language, --language en|zh (default en, as an installed console;
with --fake-cli zh, the language the fakes were written for). Both listeners bind 127.0.0.1 only, both processes run as whoever started this, and both are
stopped when this is interrupted (Ctrl-C) or told to end (SIGTERM). The first start adds one person,
the owner, and prints their TOTP secret once; every start prints a one-time link to enrol a browser.

Without --fake-cli the Bot runs real `claude` and `codex` turns in the directories given with --root:
that spends the account's quota and can change files there, like any Bot of this user. `agy` is left
out unless --with-antigravity is given: a Bot adds a group of its own, named after its state directory,
to the user's one ~/.gemini/config/hooks.json (agy_hook.py), and nothing takes that group out when this
stops. Another Bot's group is left as it is; agy then runs both groups' hooks for every tool call. To
leave the file as it was, copy it before and put the copy back after.
"""

from __future__ import annotations

import argparse
import signal
import sys
import threading
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from together.pair import CONSOLE, Pair, PairError, tail

RESTART_EXIT_STATUS = 75


def say(text: str = "") -> None:
    print(text, flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="local.py", description=__doc__.split("\n\n")[0])
    parser.add_argument("dir", help="where everything is kept")
    parser.add_argument("--fake-cli", action="store_true", help="the Bot's test fakes instead of the real CLIs")
    parser.add_argument("--name", default="owner", help="the person the first start adds (default: owner)")
    parser.add_argument("--root", action="append", default=[],
                        help="a directory that person may open sessions in (first start only; default DIR/work)")
    parser.add_argument("--language", choices=("en", "zh"),
                        help="the language of the page and of the Bot's words (first start only: DIR keeps its own; "
                             "default en, with --fake-cli zh)")
    parser.add_argument("--bot-env", help="a config.env the Bot reads first (its CLI settings); the console's own "
                                          "settings win over it. Real CLIs only; the file is not copied or shown")
    parser.add_argument("--with-antigravity", action="store_true",
                        help="real CLIs: run agy too (adds this instance's group to the user's agy hooks file and leaves it there)")
    args = parser.parse_args(argv)
    if args.fake_cli and (args.bot_env or args.with_antigravity):
        parser.error("--bot-env and --with-antigravity are for the real CLIs")
    for root in args.root:
        if not Path(root).is_absolute() or not Path(root).is_dir():
            parser.error(f"--root must be an existing absolute directory: {root}")

    backends = ("claude", "codex", "antigravity") if args.fake_cli or args.with_antigravity else ("claude", "codex")
    language = args.language or ("zh" if args.fake_cli else "en")
    pair = Pair(Path(args.dir), fake_cli=args.fake_cli, backends=backends, language=language, app_name=None,
                bot_env_file=Path(args.bot_env).resolve() if args.bot_env else None)
    ending = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: ending.set())
    signal.signal(signal.SIGTERM, lambda *_: ending.set())
    tools = f"PYTHONPATH={CONSOLE} {pair.python}"
    try:
        pair.setup()
        if not pair.people_ids():
            person = pair.add_person(args.name, "owner", [str(Path(root).resolve()) for root in args.root] or None)
            say(person.printed.rstrip())
            say("No phone at hand? The current code (the secret goes in on standard input):")
            say(f"  {tools} -c 'import sys, time; from zcb_auth import totp; "
                "print(totp.code_at(sys.stdin.readline().strip(), time.time()))'")
            say()
        name = pair.auth_admin("list-users").splitlines()[1].split()[1]
        pair.start_service()
        pair.start_bot()
        say(f"The console is at {pair.origin}/ (this machine only; from another one: "
            f"ssh -L {pair.phone_port}:127.0.0.1:{pair.phone_port} <this machine>, the same port on both ends).")
        say(f"CLIs: {'the fakes of tests/' if args.fake_cli else 'the real ones'} ({', '.join(backends)}). "
            f"Logs: {pair.service_log} and {pair.bot_log}")
        say(f"To enrol a browser as {name}, open this within ten minutes and give the code of the authenticator:")
        say(f"  {pair.link(name)}")
        say("Another link, or another person:")
        say(f"  {tools} -m zcb_auth --db {pair.auth_db} link {name}")
        say(f"  {tools} -m zcb_auth --db {pair.auth_db} add-user NAME   then list-users for the id, and")
        say(f"  {tools} -m zcb_console add-person --dir {pair.console_dir} --auth-user ID --name NAME --root DIR")
        say("  (a new person needs the Bot started again: stop this and start it on the same directory)")
        say("Running. Ctrl-C stops both.")
        while not ending.wait(0.5):
            if pair.bot is not None and pair.bot.poll() == RESTART_EXIT_STATUS:
                say("The Bot asked to be started again (/bot restart); starting it.")
                pair.start_bot()
            elif pair.bot is None or pair.bot.poll() is not None or pair.service is None or pair.service.poll() is not None:
                say("One of the two has ended by itself:\n" + pair.logs(1500))
                return 1
        return 0
    except PairError as error:
        say(f"error: {error}")
        return 1
    finally:
        pair.stop()
        say("Stopped.")


if __name__ == "__main__":
    sys.exit(main())
