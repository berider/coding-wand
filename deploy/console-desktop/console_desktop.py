#!/usr/bin/env python3
"""The console on one Windows PC or one Mac, run by its person as themselves: no root, no server, no nginx.

    python deploy/console-desktop/console_desktop.py [--instance DIR] COMMAND ...

  setup --origin https://NAME | --tailscale [--root DIR ...] [--from-env FILE | --no-env] [--phone-port N]
        [--bot-port N]              the instance directory, the service's `init` there, and the Bot's settings;
                                    --tailscale: the address is this computer's name in Tailscale
  add-person, list-people, rename-machine, remove-machine, list-machines, adopt
                                    `python -m zcb_console COMMAND --dir <instance>/service ...` (adopt's plan
                                    comes from a migration tool that is not part of this release)
  add-user, link, reset-totp, list-users, devices, revoke, logout-all, lock, unlock, audit
                                    `python -m zcb_auth --db <instance>/service/auth.sqlite3 COMMAND ...`
  buttons FILE | --show | --remove  your own buttons on the page (a JSON list of {label, text, confirm?, backends?})
  start | stop | status             the service and the Bot, each under a small supervisor of its own; status
                                    also says whether a Tailscale address leads here
  update                            after `git pull`: stop, install the packages if they changed, start
  run service | run bot             one supervisor in the foreground: what the login-start runs

Run it with the repository's own Python (`.venv\\Scripts\\python.exe` on Windows, `.venv/bin/python` on a
Mac): the Bot needs its packages. Nothing here prints a secret; a TOTP secret and a one-time link are
printed by the login module's own commands, on this terminal, for the person in front of it. What this is
and what it is not: console/DESKTOP.md.

Standard library only, the same file on both systems (and on Linux, where the tests run it).
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
CONSOLE = REPO / "console"

if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import tailnet

PEOPLE_FIRST, PEOPLE_LAST = 10, 29
RESTART = 75
RETRY_SECONDS = 10
LOG_ROTATE_BYTES = 5 * 1024 * 1024
STOP_WAIT = {"service": 40.0, "bot": 170.0}
POLL = 0.5
GIT_SECONDS = 20
COMMIT = re.compile(r"[0-9a-f]{40}")
RUNS_FROM = ("console", "src", "deploy/console-desktop", "pyproject.toml")

AUTH_COMMANDS = ("add-user", "link", "reset-totp", "list-users", "devices", "revoke", "logout-all", "lock",
                 "unlock", "audit")
CONSOLE_COMMANDS = ("add-person", "list-people", "rename-machine", "remove-machine", "list-machines", "adopt")
NO_ADD_MACHINE = ("add-machine is not offered on a desktop console: several machines need the hub on a Linux "
                  "server (docs/CONSOLE.md, section 6)")
OWN_KEYS = ("WAND_KEYFILE", "WAND_ALLOWED_USER_IDS", "WAND_ALLOWED_STREAM_IDS", "WAND_STATE_DIR", "WAND_DATA_DIR",
            "WAND_NATIVE_SLASH", "WAND_CONSOLE_LINK", "WAND_CONSOLE_REPO", "WAND_MAX_UPLOAD_MB", "WAND_OWNER_USER_ID",
            "WAND_BOARD_STREAM_ID", "WAND_WATCH_UNITS",
            )
PREFIX, OLD_PREFIX = "WAND_", "ZCB_"
COPIED_OTHERS = ("GEMINI_API_KEY", "GOOGLE_GEMINI_BASE_URL")


class Failed(Exception):
    pass


def default_instance(*, system: str = sys.platform, env: dict[str, str] | None = None,
                     home: Path | None = None) -> Path:
    env = os.environ if env is None else env
    home = Path.home() if home is None else home
    named = env.get("WAND_CONSOLE_HOME") or env.get("ZCB_CONSOLE_HOME")
    if named:
        return Path(named)
    if system == "win32":
        base = Path(env.get("LOCALAPPDATA") or home / "AppData" / "Local")
    elif system == "darwin":
        base = home / "Library" / "Application Support"
    else:
        base = Path(env.get("XDG_DATA_HOME") or home / ".local" / "share")
    before = base / "zcb-console"
    return before if os.path.isdir(before) else base / "coding-wand-console"


def bot_settings(home: Path) -> Path:
    return home / ".config" / "coding-wand" / "config.env"


class Layout:

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()
        self.service = self.root / "service"
        self.config = self.service / "config.json"
        self.auth_db = self.service / "auth.sqlite3"
        self.db = self.service / "console.sqlite3"
        self.etc = self.root / "etc"
        self.bot_env = self.etc / "bot.env"
        self.keyfile = self.etc / "keyfile"
        self.bot_state = self.root / "bot" / "state"
        self.bot_data = self.root / "bot" / "data"
        self.logs = self.root / "logs"
        self.run = self.root / "run"
        self.version = self.root / "VERSION"
        self.release_status = self.root / "release.json"

    def lock(self, part: str) -> Path:
        return self.run / f"{part}.lock"

    def pids(self, part: str) -> Path:
        return self.run / f"{part}.pid"

    def stop_file(self, part: str) -> Path:
        return self.run / f"{part}.stop"

    def set_up(self) -> bool:
        return self.config.is_file()


def venv_python(repo: Path = REPO, *, windows: bool = os.name == "nt") -> Path:
    return repo / ".venv" / ("Scripts/python.exe" if windows else "bin/python")


def _console_on_path() -> None:
    if str(CONSOLE) not in sys.path:
        sys.path.insert(0, str(CONSOLE))


def _private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def _assignments(text: str) -> list[tuple[str, str]]:
    found = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        body = line[len("export "):].lstrip() if line.startswith("export ") else line
        name, separator, _ = body.partition("=")
        name = name.strip()
        if separator and name and name.replace("_", "").isalnum():
            found.append((name, line))
    return found


def _new_name(name: str) -> str:
    return PREFIX + name[len(OLD_PREFIX):] if name.startswith(OLD_PREFIX) else name


def bot_env_text(layout: Layout, copied: str | None, roots: list[str], prices: Path | None,
                 language: str | None = None) -> tuple[str, int]:
    out = ["# The console's own Bot instance. Written by deploy/console-desktop/console_desktop.py setup.",
           "# First what it shares with an existing Bot instance of this user (copied from its config.env), then",
           "# what is this instance's own; where a name is given twice the later line holds."]
    taken = 0
    names: set[str] = set()
    for name, line in _assignments(copied or ""):
        name = _new_name(name)
        if (name.startswith(PREFIX) or name in COPIED_OTHERS) and name not in OWN_KEYS:
            out.append(line)
            names.add(name)
            taken += 1
    out.append("# This instance's own.")
    if roots:
        out.append("WAND_WORKSPACE_ROOTS=" + ",".join(roots))
    if prices is not None and "WAND_PRICES_FILE" not in names:
        out.append(f"WAND_PRICES_FILE={prices}")
    out += [f"WAND_KEYFILE={layout.keyfile}",
            "WAND_ALLOWED_STREAM_IDS=1",
            "WAND_ALLOWED_USER_IDS=" + ",".join(str(n) for n in range(PEOPLE_FIRST, PEOPLE_LAST + 1)),
            f"WAND_STATE_DIR={layout.bot_state}",
            f"WAND_DATA_DIR={layout.bot_data}",
            "WAND_NATIVE_SLASH=1",
            "WAND_CONSOLE_LINK=1",
            "WAND_MAX_UPLOAD_MB=50"]
    if language in ("en", "zh") and "WAND_DEFAULT_LANGUAGE" not in names:
        out.append(f"WAND_DEFAULT_LANGUAGE={language}")
    return "\n".join(out) + "\n", taken


def bot_speaks_the_pages_language(layout: Layout) -> bool:
    from zcb_console.config import Config

    try:
        text = layout.bot_env.read_text(encoding="utf-8-sig")
        if any(_new_name(name) == "WAND_DEFAULT_LANGUAGE" for name, _ in _assignments(text)):
            return False
        language = Config.load(layout.service).language
        if language not in ("en", "zh"):
            return False
        with open(layout.bot_env, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(("" if text.endswith("\n") or not text else "\n") + f"WAND_DEFAULT_LANGUAGE={language}\n")
        return True
    except (OSError, UnicodeDecodeError, ValueError):
        return False


def _write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def store_python_warning(*, windows: bool = os.name == "nt", base_prefix: str = sys.base_prefix) -> str | None:
    if windows and "windowsapps" in base_prefix.lower():
        return ("WARNING: this is the Microsoft Store's Python: what it writes under %LOCALAPPDATA% goes to its "
                "package folder, where the CLIs do not see it; make the .venv from a python.org Python instead")
    return None


def web_port(origin: str) -> int:
    return urlsplit(origin).port or 443


class Tailscale:

    def __init__(self, asked_port: int, phone_port: int) -> None:
        self.program = tailnet.find()
        if self.program is None:
            raise Failed(f"Tailscale is not found on this computer. Install it ({tailnet.DOWNLOAD_PAGE}), sign in, "
                         "then run `setup` again. Nothing was made")
        try:
            self.state = tailnet.state(self.program)
        except tailnet.Unreadable as exc:
            raise Failed(f"Tailscale is installed but does not answer ({exc}). Start it, then run `setup` again. "
                         "Nothing was made") from None
        trouble = tailnet.trouble(self.program, self.state)
        if trouble:
            raise Failed(f"Tailscale: {trouble}. Then run `setup` again. Nothing was made")
        if not self.state.name.endswith(".ts.net"):
            raise Failed(f"Tailscale gives this computer no name that ends in .ts.net. Switch on MagicDNS "
                         f"({tailnet.DNS_PAGE}), then run `setup` again. Nothing was made")
        self.taken = ""
        self.unknown = ""
        try:
            ports = tailnet.served(self.program)
        except tailnet.Unreadable as exc:
            ports, self.unknown = {}, str(exc)

        def elsewhere(port: int) -> str:
            there = ports.get(port)
            return "" if there is None or there.to("127.0.0.1", phone_port) else there.where()

        if asked_port:
            port = asked_port
            if elsewhere(port):
                raise Failed(f"port {port} of {self.state.name} already leads to {elsewhere(port)}. Name another one: "
                             "`setup --tailscale PORT`. Nothing was made")
        else:
            self.taken = elsewhere(443)
            port = 8443 if self.taken else 443
            if self.taken and elsewhere(8443):
                raise Failed(f"ports 443 and 8443 of {self.state.name} both lead elsewhere already ({self.taken}; "
                             f"{elsewhere(8443)}). Name another one: `setup --tailscale 8444`. Nothing was made")
        self.port = port
        self.origin = f"https://{self.state.name}" + ("" if port == 443 else f":{port}")
        self.serve = self.program.serve(port, phone_port)

    def say(self) -> None:
        machine = self.state.name.split(".")[0]
        print()
        print(f"Tailscale calls this computer {self.state.name}, so Wand's address is")
        print(f"  {self.origin}")
        if self.taken:
            print(f"  Port 443 of that name already leads to {self.taken}. Wand leaves it alone and takes port {self.port}.")
        print("  The name must not change. If it does, this address stops working and every device has to be set up "
              "again.")
        print("  Tailscale takes the name from this computer's own name, so renaming the computer changes it. To prevent "
              "that:")
        print(f"  {tailnet.MACHINES_PAGE} -> {machine} -> Edit machine name -> untick \"Auto-generate from OS hostname\".")
        print("  The name is also public from now on: certificates are listed in a public register.")
        for note in tailnet.switched_off(self.state):
            print(f"  NOTE: {note}")
        if self.state.key_end is not None:
            print(f"  NOTE: {key_sentence(self.state)}")
        if self.unknown:
            print(f"  WARNING: Tailscale did not say what this computer serves already ({self.unknown}). Before you run the "
                  f"`serve` command below, look: `{self.program.typed} serve status`. If {self.origin} is listed there, the "
                  "command would take it away from what it leads to now. Then do not run it: move the directory above "
                  "away and run `setup --tailscale 8443`.")
        print()


def key_sentence(state: tailnet.State) -> str:
    return (f"Tailscale signs this computer out on {state.key_end:%Y-%m-%d}. Before then, switch off key expiry for it: "
            f"{tailnet.MACHINES_PAGE}")


def cmd_setup(layout: Layout, args: argparse.Namespace) -> int:
    if sys.version_info < (3, 12):
        raise Failed("the console needs Python 3.12 or newer; run this with the repository's .venv Python")
    warning = store_python_warning()
    if warning:
        print(warning, file=sys.stderr)
    if layout.set_up():
        raise Failed(f"{layout.root} is set up already (its service/config.json is there). To begin anew, "
                     "move that directory away first")
    _console_on_path()
    from zcb_console.__main__ import main as console_main
    from zcb_console.actions import clean_directory
    from zcb_console.config import Config, ConfigError, normalize_origin

    tailscale = Tailscale(args.tailscale, args.phone_port) if args.tailscale is not None else None
    try:
        origin = normalize_origin(tailscale.origin if tailscale else args.origin)
    except ConfigError as exc:
        raise Failed(str(exc)) from None
    if not origin.startswith("https://"):
        raise Failed("the origin must be https://… (the name your phone opens; DESKTOP.md, \"From the phone\")")
    paths = "windows" if os.name == "nt" else "posix"
    roots = []
    for root in args.root:
        cleaned = clean_directory(root, paths)
        if cleaned is None or "," in cleaned or os.pathsep in cleaned:
            raise Failed(f"a root is an absolute directory without a comma or a {os.pathsep!r} in it: {root!r}")
        roots.append(cleaned)
    source = None if args.no_env else Path(args.from_env) if args.from_env else bot_settings(Path.home())
    copied = None
    if source is not None and (args.from_env or source.is_file()):
        try:
            copied = source.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise Failed(f"cannot read the settings to copy, {source} ({type(exc).__name__})") from None
    prices = source.parent / "prices.json" if source is not None and (source.parent / "prices.json").is_file() else None

    _private_dir(layout.root)
    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        code = console_main(["init", "--dir", str(layout.service), "--public-origin", origin,
                             "--phone-port", str(args.phone_port),
                             "--bot-port", str(args.bot_port), "--paths", paths,
                             *(["--language", args.language] if args.language else []),
                             *(["--app-name", args.app_name] if args.app_name is not None else [])])
    if code != 0:
        print(said.getvalue(), end="")
        return code
    print(f"set up {layout.root}")
    config = Config.load(layout.service)
    config.client_ip_header = "X-Forwarded-For" if tailscale else ""
    config.save()
    for directory in (layout.etc, layout.bot_state, layout.bot_data, layout.logs, layout.run):
        _private_dir(directory)
    os.replace(layout.service / "keyfile", layout.keyfile)
    text, taken = bot_env_text(layout, copied, roots, prices, config.language)
    _write_private(layout.bot_env, text)
    print()
    print(f"The console's Bot: settings in {layout.bot_env}, its key in {layout.keyfile} (never shown).")
    if copied is not None:
        print(f"  {taken} setting(s) taken from {source} (not shown; the console's own lines come after them).")
    else:
        print("  No existing Bot settings were copied: its CLIs are found as the Bot finds them by itself.")
    if not roots and not any(_new_name(name) == "WAND_WORKSPACE_ROOTS" for name, _ in _assignments(copied or "")):
        print("  No WAND_WORKSPACE_ROOTS: the Bot's default (a folder `code` in your home) holds.")
    if not venv_python().exists():
        print(f"  NOTE: no {venv_python()}: the Bot cannot start until the repository has its virtual environment.")
    if tailscale:
        tailscale.say()
    me = Path(sys.argv[0]).name
    print("Next:")
    print(f"  {me} add-person --login NAME --role owner --root DIR   (your login, once; prints a TOTP secret)")
    print(f"  {me} start")
    if tailscale:
        print("  then this command, which you run yourself, because it changes Tailscale's settings and Wand never does:")
        print(f"    {tailscale.serve}")
        print(f"  {me} status   (says whether {tailscale.origin} leads here)")
    print(f"  {me} link NAME                                          (a one-time link for your phone)")
    return 0


def cmd_buttons(layout: Layout, words: list[str]) -> int:
    if len(words) != 1:
        raise Failed("buttons takes one thing: a FILE, --show or --remove")
    _console_on_path()
    import tempfile

    from zcb_console import buttons

    target = layout.service / "buttons.json"

    def checked(raw: bytes) -> list[dict[str, Any]]:
        if len(raw) > buttons.MAX_FILE_BYTES:
            raise buttons.ButtonsError(f"larger than {buttons.MAX_FILE_BYTES} bytes")
        try:
            data = json.loads(raw.decode("utf-8"))
        except RecursionError:
            raise buttons.ButtonsError("nested too deep") from None
        except ValueError as exc:
            raise buttons.ButtonsError(f"not valid JSON in UTF-8 ({type(exc).__name__})") from None
        return buttons.check(data)

    if words[0] == "--show":
        try:
            raw = target.read_bytes()
        except FileNotFoundError:
            print(f"No buttons of your own are installed ({target} is not there).", file=sys.stderr)
            return 0
        out = getattr(sys.stdout, "buffer", None)
        if out is not None:
            sys.stdout.flush()
            out.write(raw)
            out.flush()
        else:
            sys.stdout.write(raw.decode("utf-8", "replace"))
        try:
            checked(raw)
        except buttons.ButtonsError as exc:
            raise Failed(f"This file does not pass, so the page shows no buttons of your own: {exc}") from None
        return 0
    if words[0] == "--remove":
        try:
            target.unlink()
        except FileNotFoundError:
            print("There were no buttons of your own.")
        else:
            print(f"Removed {target}. The page shows none of your own the next time it asks.")
        return 0
    if words[0].startswith("-"):
        raise Failed(f"buttons takes a FILE, --show or --remove, not {words[0]}")
    try:
        with open(words[0], "rb") as handle:
            raw = handle.read(buttons.MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise Failed(f"cannot read {words[0]} ({type(exc).__name__})") from None
    try:
        rows = checked(raw)
    except buttons.ButtonsError as exc:
        raise Failed(f"Not installed, nothing was changed. The file does not pass: {exc}") from None
    handle_fd, name = tempfile.mkstemp(dir=target.parent, prefix=".buttons-", suffix=".tmp")
    try:
        with os.fdopen(handle_fd, "wb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        if buttons.CustomButtons(Path(name)).rows() != rows:
            raise Failed("Not installed, nothing was changed. The service does not read this file as the check does.")
        buttons.put_in_place(Path(name), target)
    except OSError as exc:
        raise Failed(f"Not installed, nothing was changed. {target} cannot be written ({type(exc).__name__}).") from None
    finally:
        if os.path.exists(name):
            os.unlink(name)
    print(f"Installed: {len(rows)} button(s) in {target}. The page shows them the next time it asks; no restart.")
    return 0


def git(*args: str, repo: Path = REPO) -> str | None:
    try:
        done = subprocess.run(["git", "-C", str(repo), *args], stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=GIT_SECONDS, **_spawn_flags())
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else None


def checkout_head(repo: Path = REPO) -> str | None:
    out = git("rev-parse", "--verify", "--quiet", "HEAD^{commit}", repo=repo)
    return out.strip() if out is not None and COMMIT.fullmatch(out.strip()) else None


def checkout_changes(repo: Path = REPO) -> list[str] | None:
    out = git("status", "--porcelain=v1", "-z", "--untracked-files=no", "--", *RUNS_FROM, repo=repo)
    if out is None:
        return None
    names, fields = [], out.split("\0")
    while fields:
        field = fields.pop(0)
        if len(field) < 4:
            continue
        names.append(field[3:])
        if field[0] in "RC" and fields:
            fields.pop(0)
    return names


def recorded_version(layout: Layout) -> str | None:
    try:
        text = layout.version.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return text if COMMIT.fullmatch(text) else None


def record_version(layout: Layout, commit: str | None) -> None:
    if commit is None:
        layout.version.unlink(missing_ok=True)
        return
    temporary = layout.version.with_name("VERSION.tmp")
    temporary.write_text(commit + "\n", encoding="ascii", newline="\n")
    os.replace(temporary, layout.version)


def dependencies(text: str | None) -> list[str] | None:
    import tomllib
    try:
        found = tomllib.loads(text or "")["project"]["dependencies"]
    except (tomllib.TOMLDecodeError, KeyError, TypeError):
        return None
    return sorted(found) if isinstance(found, list) else None


def checkout_pyproject(repo: Path = REPO) -> str | None:
    try:
        return (repo / "pyproject.toml").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def install_command() -> list[str]:
    return ["uv", "pip", "install", "--python", str(venv_python()), "-e", "."]


def run_install() -> int:
    try:
        return subprocess.run(install_command(), cwd=REPO, stdin=subprocess.DEVNULL).returncode
    except OSError as exc:
        print(f"cannot run uv: {type(exc).__name__}", file=sys.stderr)
        return 127


def _short(commit: str | None) -> str:
    return commit[:12] if commit else "not known"


def pid_alive(pid: int, *, windows: bool = os.name == "nt") -> bool:
    if pid <= 0:
        return False
    if windows:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel32.OpenProcess(0x00100000 | 0x1000, False, pid)
        if not handle:
            return ctypes.get_last_error() == 5
        try:
            return kernel32.WaitForSingleObject(handle, 0) == 0x102
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def take_lock(path: Path) -> Any:
    handle = open(path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def supervisor_running(layout: Layout, part: str) -> bool:
    if not layout.lock(part).exists():
        return False
    handle = take_lock(layout.lock(part))
    if handle is None:
        return True
    handle.close()
    return False


def read_pids(layout: Layout, part: str) -> tuple[int, int]:
    try:
        first, second = layout.pids(part).read_text(encoding="ascii").split()[:2]
        return int(first), int(second)
    except (OSError, ValueError):
        return 0, 0


def _log(path: Path) -> Any:
    try:
        if path.stat().st_size > LOG_ROTATE_BYTES:
            os.replace(path, path.with_name(path.name + ".1"))
    except OSError:
        pass
    return open(path, "ab")


def _say(handle: Any, text: str) -> None:
    handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} supervisor: {text}\n".encode("utf-8"))
    handle.flush()


def child_command(layout: Layout, part: str, *, python: str = sys.executable) -> tuple[list[str], dict[str, str], Path]:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    if part == "service":
        return [python, str(Path(__file__).resolve()), "--instance", str(layout.root), "_service"], env, layout.root
    env["PYTHONPATH"] = str(REPO / "src")
    for name in OWN_KEYS:
        for prefix in (PREFIX, OLD_PREFIX):
            env.pop(prefix + name[len(PREFIX):], None)
    env["WAND_PARENT_PID"] = str(os.getpid())
    env["ZCB_PARENT_PID"] = env["WAND_PARENT_PID"]
    return [str(venv_python()), "-m", "coding_wand", "--env-file", str(layout.bot_env),
            "--log-file", str(layout.logs / "bot.log"), "listen"], env, REPO


def _spawn_flags() -> dict[str, Any]:
    return {"creationflags": 0x08000000} if os.name == "nt" else {}


def supervise(layout: Layout, part: str, *, stopping: threading.Event | None = None,
              command: Callable[[], tuple[list[str], dict[str, str], Path]] | None = None,
              retry_seconds: float = RETRY_SECONDS) -> int:
    _private_dir(layout.run)
    _private_dir(layout.logs)
    lock = take_lock(layout.lock(part))
    if lock is None:
        print(f"the {part} runs already (pid {read_pids(layout, part)[0] or '?'})")
        return 0
    stopping = stopping or threading.Event()
    command = command or (lambda: child_command(layout, part))
    stop_file = layout.stop_file(part)
    stop_file.unlink(missing_ok=True)

    def stop_asked() -> bool:
        if stop_file.exists():
            stopping.set()
        return stopping.is_set()

    log_path = layout.logs / ("service.log" if part == "service" else "bot-start.log")
    try:
        while not stop_asked():
            argv, env, cwd = command()
            log = _log(log_path)
            _say(log, f"starting the {part}")
            try:
                child = subprocess.Popen(argv, env=env, cwd=cwd, stdout=log, stderr=log, close_fds=True,
                                         stdin=subprocess.PIPE if part == "service" else subprocess.DEVNULL,
                                         **_spawn_flags())
            except OSError as exc:
                _say(log, f"the {part} could not be started: {type(exc).__name__}: {exc.strerror or exc}")
                code = -1
            else:
                layout.pids(part).write_text(f"{os.getpid()} {child.pid}\n", encoding="ascii")
                while child.poll() is None and not stop_asked():
                    stopping.wait(POLL)
                if child.poll() is None:
                    _say(log, f"stopping the {part}")
                    _end(child, part)
                    log.close()
                    break
                code = child.returncode
                _say(log, f"the {part} exited with {code}")
            log.close()
            if code == 0:
                break
            if code != RESTART:
                deadline = time.monotonic() + retry_seconds
                while time.monotonic() < deadline and not stop_asked():
                    stopping.wait(min(POLL, max(0.0, deadline - time.monotonic())))
    finally:
        stop_file.unlink(missing_ok=True)
        lock.close()
    return 0


def _end(child: subprocess.Popen, part: str) -> None:
    try:
        if part == "service":
            if child.stdin is not None:
                child.stdin.close()
        elif os.name != "nt":
            child.send_signal(signal.SIGTERM)
        else:
            return
        child.wait(STOP_WAIT[part])
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()
    except OSError:
        pass


def child_service(layout: Layout) -> int:
    _console_on_path()
    import logging

    from zcb_console.__main__ import login_module
    from zcb_console.config import Config, ConfigError
    from zcb_console.server import App

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log = logging.getLogger("zcb_console")
    done = threading.Event()

    def watch() -> None:
        try:
            while sys.stdin.buffer.read(4096):
                pass
        except (OSError, ValueError):
            pass
        log.info("the supervisor is gone or asks to stop")
        done.set()

    for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: done.set())
    try:
        config = Config.load(layout.service)
        record_version(layout, checkout_head())
        app = App(config, lambda on_session_end: login_module(config, False, on_session_end),
                  version_path=layout.version, status_path=layout.release_status)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    phone_port, bot_port = app.start()
    log.info("phone listener on %s:%d, bot listener on %s:%d", config.phone_host, phone_port, config.bot_host, bot_port)
    threading.Thread(target=watch, daemon=True, name="supervisor-watch").start()
    while not done.wait(1.0):
        pass
    log.info("stopping")
    app.stop()
    return 0


def _phone_port(layout: Layout) -> tuple[str, int]:
    data = json.loads(layout.config.read_text(encoding="utf-8"))
    return data.get("phone_host", "127.0.0.1"), int(data.get("phone_port", 8390))


def _answers(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def _bot_seen(layout: Layout) -> float | None:
    try:
        db = sqlite3.connect(f"file:{layout.db.as_posix()}?mode=ro", uri=True, timeout=2)
        try:
            row = db.execute("SELECT seen FROM machines WHERE id = 1").fetchone()
        finally:
            db.close()
    except sqlite3.Error:
        return None
    return float(row[0]) if row and row[0] is not None else None


def _detached(layout: Layout, part: str) -> None:
    flags: dict[str, Any] = {"creationflags": 0x00000200 | 0x08000000} if os.name == "nt" \
        else {"start_new_session": True}
    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--instance", str(layout.root), "run", part],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     cwd=layout.root, close_fds=True, **flags)


def _wait(check: Callable[[], bool], seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.2)
    return check()


def _need_setup(layout: Layout) -> None:
    if not layout.set_up():
        raise Failed(f"no console at {layout.root}: run `setup` first (or name it with --instance)")


def cmd_start(layout: Layout, *, wait_seconds: float = 30.0) -> int:
    _need_setup(layout)
    if not venv_python().exists():
        raise Failed(f"no {venv_python()}: make the repository's virtual environment first (uv venv .venv; uv pip install -e .)")
    _private_dir(layout.run)
    host, port = _phone_port(layout)
    for part in ("service", "bot"):
        if supervisor_running(layout, part):
            print(f"{part}: runs already")
            continue
        _detached(layout, part)
        if not _wait(lambda: supervisor_running(layout, part), wait_seconds):
            raise Failed(f"the {part} did not start; see {layout.logs}")
        if part == "service" and not _wait(lambda: _answers(host, port), wait_seconds):
            raise Failed(f"the service started but does not answer on {host}:{port}; see {layout.logs / 'service.log'}")
        print(f"{part}: started")
    print("The Bot connects to the service within a few seconds; `status` says when it has.")
    return 0


def cmd_stop(layout: Layout) -> int:
    _need_setup(layout)
    late = []
    for part in ("bot", "service"):
        if not supervisor_running(layout, part):
            print(f"{part}: not running")
            continue
        _, child = read_pids(layout, part)
        layout.stop_file(part).touch()
        if not _wait(lambda: not supervisor_running(layout, part), STOP_WAIT[part] + 10) \
                or not _wait(lambda: not pid_alive(child), STOP_WAIT[part]):
            late.append(part)
            print(f"{part}: still running (child pid {child}); see {layout.logs}")
        else:
            print(f"{part}: stopped")
    return 1 if late else 0


def tailscale_status(layout: Layout, origin: str) -> None:
    host, port = _phone_port(layout)
    name, web = urlsplit(origin).hostname or "", web_port(origin)
    print()
    print(f"address: {origin}, over Tailscale")
    program = tailnet.find()
    if program is None:
        print(f"tailscale: not found on this computer. Install it ({tailnet.DOWNLOAD_PAGE}) and sign in")
        return
    try:
        state = tailnet.state(program)
    except tailnet.Unreadable as exc:
        print(f"tailscale: installed, but it does not answer ({exc}). Start it")
        return
    trouble = tailnet.trouble(program, state)
    if trouble:
        print(f"tailscale: {trouble}")
        return
    serve = program.serve(web, port)
    unknown = ""
    try:
        ports = tailnet.served(program)
    except tailnet.Unreadable as exc:
        ports, unknown = {}, str(exc)
    public = sorted(number for number, there in ports.items() if there.funnel and there.to(host, port))
    for number in public:
        close = serve if number == web else program.command("funnel", f"--https={number}", "off")
        print(f"PUBLIC: Wand is open to the whole internet, on port {number} (Tailscale Funnel). To close it: `{close}`")
    print("tailscale: running")
    moved = bool(state.name) and state.name != name
    if not state.name:
        print("name: not known (Tailscale did not say)")
    elif not moved:
        print("name: as it was set up")
    else:
        print(f"name: this computer is now {state.name}; Wand was set up for {name}, which no longer leads here. "
              + _rename_back(program, state.name, name)
              + f" Or give Wand the new one: `stop`, change \"public_origin\" in {layout.config}, `start`, then `{serve}`; "
                "every device then has to be set up again")
    for note in tailnet.switched_off(state):
        print(f"NOTE: {note}")
    there = ports.get(web)
    ours = there is not None and there.to(host, port)
    if unknown:
        print(f"serve: not known, Tailscale did not say what it serves ({unknown}). `{program.typed} serve status` should "
              f"list {origin} with http://{host}:{port}")
    elif there is None:
        print(f"serve: Tailscale does not lead to Wand. Run: `{serve}`")
    elif not ours:
        print(f"serve: {origin} leads to {there.where()}, not to Wand (http://{host}:{port}). Wand does not replace it. If it "
              f"is there by mistake, this gives the address back to Wand and takes it from the other: `{serve}`")
    elif there.foreground:
        print("serve: leads to Wand, but only until the terminal it was started in closes. Stop it there (Ctrl+C), then "
              f"run: `{serve}`")
    elif not moved:
        print(f"serve: leads to Wand (http://{host}:{port})")
    if ours and not public:
        print("public: no, only your tailnet can reach it")
    if not state.key_known:
        print(f"key: Tailscale's end date for it is not readable. Look here: {tailnet.MACHINES_PAGE}")
    elif state.key_end is None:
        print("key: Tailscale names no end date")
    elif state.key_end - datetime.now(timezone.utc) < timedelta(days=tailnet.KEY_NOTICE_DAYS):
        print(f"key: {key_sentence(state)}")
    else:
        print(f"key: good until {state.key_end:%Y-%m-%d}. With key expiry switched off it would not end: {tailnet.MACHINES_PAGE}")
    if moved or not (unknown or ours):
        return
    print("page: ", end="", flush=True)
    print(tailnet.ask(origin, state.addresses))
    if tailnet.proxy_in_the_way(origin):
        print("NOTE: this computer uses a proxy, and *.ts.net is not among its exceptions: a browser here may not open the "
              "address. The phone is not affected")


def _rename_back(program: tailnet.Program, now: str, before: str) -> str:
    label, _, tail = before.partition(".")
    if now.partition(".")[2] != tail:
        return "It is in another tailnet: sign Tailscale in to the one it was in, if it still has that name."
    text = f"Rename it back: `{program.command('set', f'--hostname={label}')}`."
    if re.fullmatch(re.escape(label) + r"-\d+", now.partition(".")[0]):
        text = f"If {label} is an old entry of this same computer, remove that one first ({tailnet.MACHINES_PAGE}). {text}"
    return text


def cmd_status(layout: Layout, *, now: Callable[[], float] = time.time) -> int:
    _need_setup(layout)
    host, port = _phone_port(layout)
    running = {part: supervisor_running(layout, part) for part in ("service", "bot")}
    print(f"instance: {layout.root}")
    for part in ("service", "bot"):
        supervisor, child = read_pids(layout, part)
        if not running[part]:
            print(f"{part}: not running")
            continue
        line = f"{part}: running (supervisor pid {supervisor}, {part} pid {child})"
        if part == "service":
            line += f"; {host}:{port} " + ("answers" if _answers(host, port) else "does NOT answer")
        else:
            seen = _bot_seen(layout)
            line += "; " + ("not yet seen by the service" if seen is None
                            else f"last seen by the service {max(0, int(now() - seen))} s ago")
        print(line)
    version, head = recorded_version(layout), checkout_head()
    if version is None:
        print("version: not known (the service records it when it starts)")
    else:
        print(f"version: {_short(version)}" + ("" if running["service"] else " (the last one the service ran)"))
    if head is None:
        print("checkout: not a git checkout, or git is not found")
    elif head != version:
        print(f"checkout: at {_short(head)}: an update is waiting: run `update`")
    print(f"logs: {layout.logs}")
    origin = str(json.loads(layout.config.read_text(encoding="utf-8")).get("public_origin", ""))
    if tailnet.is_tailnet(origin):
        tailscale_status(layout, origin)
    return 0 if all(running.values()) else 3


def cmd_update(layout: Layout, *, wait_seconds: float = 60.0) -> int:
    _need_setup(layout)
    me = f"{Path(sys.argv[0]).name}"
    head = checkout_head()
    if head is None:
        raise Failed(f"{REPO} is not a git checkout, or git is not found: nothing was changed. To update by hand: "
                     f"`{me} stop`, put the new files in place, `{me} start` (and `{' '.join(install_command())}` "
                     "if the packages changed)")
    changes = checkout_changes()
    if changes is None:
        raise Failed("git cannot say whether the checkout has changes: nothing was changed")
    if changes:
        shown = "\n  ".join(changes[:20]) + ("\n  …" if len(changes) > 20 else "")
        raise Failed(f"the checkout has changes that are not committed in what the console runs from; nothing was "
                     f"changed. Commit them or undo them first:\n  {shown}")
    before = recorded_version(layout)
    running = all(supervisor_running(layout, part) for part in ("service", "bot"))
    if running and before == head:
        print(f"already runs {_short(head)}: nothing to do")
        return 0
    if before is None:
        install, why = True, "the version that ran is not known, so the packages are installed to be sure"
    else:
        old = dependencies(git("show", f"{before}:pyproject.toml"))
        new = dependencies(checkout_pyproject())
        install = old is None or new is None or old != new
        why = "the dependency list changed" if old is not None and new is not None \
            else "the dependency lists cannot be compared, so the packages are installed to be sure"
    if install and shutil.which("uv") is None:
        raise Failed(f"{why}, and the install step needs uv, which is not found: nothing was changed. Install uv "
                     f"(the project's WINDOWS.md, MACOS.md) and run `{me} update` again; or install the packages "
                     f"yourself in {REPO} (`{venv_python()} -m pip install -e .`), then `{me} stop` and `{me} start`")
    print(f"updating from {_short(before)} to {_short(head)}")
    if cmd_stop(layout) != 0:
        raise Failed(f"something did not stop, so nothing was started; see {layout.logs}. Try `{me} stop`, then "
                     f"`{me} update` again")
    if install:
        print(f"{why}: {' '.join(install_command())}")
        code = run_install()
        if code != 0:
            raise Failed(f"the install step failed (exit {code}); nothing was started. Run it yourself in {REPO}, "
                         f"then `{me} start`")
    if bot_speaks_the_pages_language(layout):
        print(f"The Bot's settings named no language: it now speaks the page's (a line WAND_DEFAULT_LANGUAGE in "
              f"{layout.bot_env}; change it there if you want another).")
    try:
        cmd_start(layout, wait_seconds=wait_seconds)
    except Failed as exc:
        print(f"The new version {_short(head)} did not come up: {exc}", file=sys.stderr)
        print(f"Nothing was undone. The logs: {layout.logs}", file=sys.stderr)
        if before is not None:
            print(f"To run the version that ran before: `git checkout {before}`, then `{me} update`", file=sys.stderr)
        return 1
    now = recorded_version(layout)
    if now != head:
        print(f"NOTE: the service did not record the version it started from ({_short(now)}); is git on its PATH?")
    print(f"now runs {_short(head)}")
    return 0


USAGE = "\n\n".join(__doc__.split("\n\n")[1:3])


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    instance = None
    if argv[:1] == ["--instance"] and len(argv) >= 2:
        instance, argv = argv[1], argv[2:]
    elif argv and argv[0].startswith("--instance="):
        instance, argv = argv[0].split("=", 1)[1], argv[1:]
    layout = Layout(Path(instance) if instance else default_instance())
    command, rest = (argv[0], argv[1:]) if argv else ("help", [])
    try:
        if command in ("help", "-h", "--help"):
            print(USAGE)
            return 0
        if command == "setup":
            parser = argparse.ArgumentParser(prog="console_desktop.py setup")
            address = parser.add_mutually_exclusive_group(required=True)
            address.add_argument("--origin", help="https://NAME: what the phone opens")
            address.add_argument("--tailscale", nargs="?", type=int, const=0, metavar="PORT",
                                 help="this computer's own name in Tailscale is what the phone opens; PORT: 443, or 8443 "
                                      "where 443 leads elsewhere, unless given")
            parser.add_argument("--root", action="append", default=[],
                                help="the Bot's WAND_WORKSPACE_ROOTS (when the copied settings have none)")
            parser.add_argument("--from-env", help="an existing Bot instance's config.env to take settings from "
                                                   "(default: ~/.config/coding-wand/config.env when it is there)")
            parser.add_argument("--no-env", action="store_true", help="take no settings from another instance")
            parser.add_argument("--app-name", help="the name the page and the login show (default: the service's)")
            parser.add_argument("--phone-port", type=int, default=8390)
            parser.add_argument("--bot-port", type=int, default=8391)
            parser.add_argument("--language", choices=("en", "zh"),
                                help="the language of the page and the service's texts (default: the service's, en)")
            args = parser.parse_args(rest)
            if args.tailscale is not None and not 0 <= args.tailscale <= 65535:
                parser.error("--tailscale takes a port number, or nothing")
            return cmd_setup(layout, args)
        if command == "add-machine":
            raise Failed(NO_ADD_MACHINE)
        if command in CONSOLE_COMMANDS:
            _need_setup(layout)
            _console_on_path()
            from zcb_console.__main__ import main as console_main
            code = console_main([command, "--dir", str(layout.service), *rest])
            if code == 0 and command == "add-person" and not any(w == "--machine" or w.startswith("--machine=") for w in rest):
                print(f"The console's Bot allows the ids {PEOPLE_FIRST} to {PEOPLE_LAST} (setup wrote them); a root "
                      f"outside its WAND_WORKSPACE_ROOTS ({layout.bot_env}) is refused by it.")
            return code
        if command in AUTH_COMMANDS:
            _need_setup(layout)
            _console_on_path()
            from zcb_auth.__main__ import main as auth_main
            return auth_main(["--db", str(layout.auth_db), command, *rest])
        if command == "buttons":
            _need_setup(layout)
            return cmd_buttons(layout, rest)
        if command == "start" and not rest:
            return cmd_start(layout)
        if command == "stop" and not rest:
            return cmd_stop(layout)
        if command == "status" and not rest:
            return cmd_status(layout)
        if command == "update" and not rest:
            return cmd_update(layout)
        if command == "run" and rest in (["service"], ["bot"]):
            _need_setup(layout)
            stopping = threading.Event()
            for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
                if hasattr(signal, name):
                    signal.signal(getattr(signal, name), lambda *_: stopping.set())
            return supervise(layout, rest[0], stopping=stopping)
        if command == "_service" and not rest:
            return child_service(layout)
        print(USAGE, file=sys.stderr)
        return 2
    except Failed as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
