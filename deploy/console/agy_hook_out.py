"""Take the console Bot's group out of Antigravity's hooks file. uninstall.sh runs this as the Bot's user,
with the Bot's own interpreter, before the program is deleted:

    <python> -I - APP_SRC SOCKET < agy_hook_out.py

Why: every Bot instance of a user keeps a group of its own in ~/.gemini/config/hooks.json, and agy runs
every group's hook for every tool call of every session of that user. The console Bot's group names its
interpreter and its copy of agy_hook.py under the program directory, which the uninstaller removes. Left
in the file, it would be started, and fail, for every call the user's other Bot and terminal make.

What is taken out is the Bot's own decision (agy_hook.remove_hook: the group of the instance whose socket
is SOCKET, and the old shared name when it names that socket; nothing else in the file).

Said in one line and left alone, with exit status 0: no program tree at APP_SRC; a tree whose Bot has no
such function (a version pinned before the groups were one per instance); no hooks file, or one that is
no JSON object. Anything else is exit status 1; the uninstaller says so and goes on.
"""
from __future__ import annotations

import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("usage: <python> -I - APP_SRC SOCKET < agy_hook_out.py", file=sys.stderr)
        return 2
    source, socket_file = Path(argv[1]), Path(argv[2])
    if not (source / "coding_wand" / "agy_hook.py").is_file():
        print(f"There's no program at {source}, so Antigravity's hooks file wasn't changed.")
        return 0
    sys.path.insert(0, str(source))
    try:
        from coding_wand import agy_hook
    except Exception as exc:
        print(f"The Bot's hook module doesn't load ({type(exc).__name__}), so Antigravity's hooks file wasn't changed.")
        return 1
    hooks = Path.home() / ".gemini" / "config" / "hooks.json"
    remove = getattr(agy_hook, "remove_hook", None)
    if remove is None:
        print(f"This version of the Bot can't take its group out, and it may share that group with another Bot, so "
              f"{hooks} wasn't changed.")
        return 0
    try:
        changed = remove(hooks, socket_file)
    except Exception as exc:
        print(f"The group of the console's Bot could not be taken out of {hooks} ({type(exc).__name__}).")
        return 1
    if changed:
        print(f"The group of the console's Bot was taken out of {hooks}. No other group was changed.")
    else:
        print(f"There's nothing of the console's Bot in {hooks}, so it wasn't changed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
