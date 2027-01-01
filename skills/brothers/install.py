#!/usr/bin/env python3
"""Put the brothers skill where the three CLIs look for skills, then say what is still missing.

  python3 skills/brothers/install.py            link this directory (it then follows `git pull`)
  python3 skills/brothers/install.py --copy     copy it instead
  python3 skills/brothers/install.py --remove   take away what this script put there

Run it as the user who runs the Bot and is signed in to the CLIs, never as root. Nothing it did not
make itself is overwritten or removed.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
NAME = "brothers"
DIRECTORIES = {"claude": "~/.claude/skills", "codex": "~/.agents/skills", "agy": "~/.gemini/config/skills"}
COPIED = ("SKILL.md", "members.json", "scripts/panel.py", "scripts/panel_runtime.py")
MARK = ".copied-by-install"

def made_here(place: Path) -> bool:
    if place.is_symlink():
        return place.resolve() == SOURCE
    return (place / MARK).is_file()


def taken(place: Path) -> bool:
    return place.is_symlink() or place.exists()


def remove(place: Path) -> None:
    place.unlink() if place.is_symlink() else shutil.rmtree(place)


def put(place: Path, copy: bool) -> None:
    place.parent.mkdir(parents=True, exist_ok=True)
    if taken(place):
        remove(place)
    if not copy:
        place.symlink_to(SOURCE, target_is_directory=True)
        return
    place.mkdir()
    (place / MARK).write_text("")
    for name in COPIED:
        (place / name).parent.mkdir(exist_ok=True)
        shutil.copyfile(SOURCE / name, place / name)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    how = parser.add_mutually_exclusive_group()
    how.add_argument("--copy", action="store_true", help="copy the skill instead of linking to this checkout")
    how.add_argument("--remove", action="store_true", help="remove what this script installed, and do nothing else")
    for key, default in DIRECTORIES.items():
        parser.add_argument(f"--{key}-dir", default=default, metavar="DIR", help=f"{key}'s directory of skills (default {default})")
    args = parser.parse_args()
    if os.name != "posix":
        sys.exit("Linux or macOS. On Windows, run it inside WSL.")
    if os.geteuid() == 0:
        sys.exit("Not as root: run it as the user who runs the Bot and is signed in to the CLIs.")
    places = {key: Path(getattr(args, f"{key}_dir")).expanduser().absolute() / NAME for key in DIRECTORIES}
    foreign = [place for place in places.values() if taken(place) and not made_here(place)]

    if args.remove:
        for key, place in places.items():
            if place in foreign:
                print(f"{key}: left alone, not made by this script: {place}")
            elif taken(place):
                remove(place)
                print(f"{key}: removed {place}")
            else:
                print(f"{key}: nothing at {place}")
        return 0

    if foreign:
        sys.exit("Nothing was changed. These are there already and were not made by this script:\n  "
                 + "\n  ".join(map(str, foreign)) + "\nMove them away, or name another directory (see --help).")
    for key, place in places.items():
        put(place, args.copy)
        print(f"{key}: {'copied to' if args.copy else 'linked at'} {place}")

    print("\nWhat a discussion needs (nothing is sent to a model):", flush=True)
    return 0 if subprocess.run([sys.executable, "-I", str(SOURCE / "scripts" / "panel.py"), "doctor",
                                "--members", str(SOURCE / "members.json")], check=False).returncode == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
