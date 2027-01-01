
from __future__ import annotations

import argparse
import logging
import os
import secrets
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import texts
from .actions import clean_directory
from .config import CONFIG_NAME, STREAM_ID, Config, ConfigError, normalize_origin
from .errors import Refused
from .hub import AWAY_SECONDS
from .server import serve
from .store import Store, sha256_hex


def _new_file() -> int:
    return os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)


def own_paths() -> str:
    return "windows" if os.name == "nt" else "posix"


def _write_secret(path: Path, text: str) -> None:
    fd = os.open(path, _new_file(), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def cmd_init(args: argparse.Namespace) -> int:
    directory = Path(args.dir).resolve()
    if (directory / CONFIG_NAME).exists():
        print(f"{directory} is already set up", file=sys.stderr)
        return 1
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    origin = normalize_origin(args.public_origin)
    name = args.app_name if args.app_name is not None else texts.table(args.language)["APP_NAME"]
    config = Config(public_origin=origin, app_name=name, phone_port=args.phone_port, bot_port=args.bot_port,
                    bot_host=args.bot_host, bot_name=args.bot_name, dir=directory, language=args.language,
                    bot_email=f"console-bot@{urlsplit(origin).hostname}", local_bot=not args.no_local_bot)
    config.validate()
    config.uploads_dir.mkdir(mode=0o700, exist_ok=True)
    key = secrets.token_hex(24)
    store = Store(config.db_path, machine_one=texts.table(config.language)["MACHINE_ONE"])
    try:
        store.set_meta("bot_email", config.bot_email)
        if config.local_bot:
            store.set_meta("bot_key_hash", sha256_hex(key))
        store.set_machine_paths(1, args.paths)
    finally:
        store.close()
    os.chmod(config.db_path, 0o600)
    if config.local_bot:
        _write_secret(config.keyfile_path,
                      f"[api]\nemail={config.bot_email}\nkey={key}\nsite=http://{config.bot_host}:{config.bot_port}\n")
    config.save()
    print(f"set up {directory}")
    if config.local_bot:
        print("For the Bot's own config.env (its instance for the console):")
        print(f"  WAND_KEYFILE={config.keyfile_path}")
        print(f"  WAND_ALLOWED_STREAM_IDS={STREAM_ID}")
        print("  WAND_ALLOWED_USER_IDS=<the ids `add-person` gives, from 10>")
        print("  WAND_NATIVE_SLASH and WAND_CONSOLE_LINK: on (the /bot commands, the link to this service)")
    else:
        print("No Bot of its own. For the Bots elsewhere: remote_bot_port in config.json (the way in for them),")
        print("  add-machine NAME --keyfile FILE, then add-person --login NAME --machine NAME --root DIR")
    print(f"The login module's database (python -m zcb_auth --db ...): {config.auth_db_path}")
    return 0


def _open(args: argparse.Namespace) -> tuple[Config, Store]:
    config = Config.load(Path(args.dir))
    return config, Store(config.db_path)


def _login(config: Config, login: str, role: str | None) -> tuple[int, str]:
    from zcb_auth.__main__ import main as auth_admin
    from zcb_auth.store import Store as AuthStore

    def existing() -> dict | None:
        if not config.auth_db_path.exists():
            return None
        auth = AuthStore(str(config.auth_db_path))
        try:
            return auth.user(login)
        finally:
            auth.close()

    user = existing()
    if user is None:
        code = auth_admin(["--db", str(config.auth_db_path), "--app-name", config.app_name,
                           "--language", config.language, "add-user", login,
                           "--role", role or "member"])
        user = existing() if code == 0 else None
        if user is None:
            raise ConfigError(f"the login {login!r} could not be made (see above)")
    elif role is not None and role != user["role"]:
        raise ConfigError(f"the login {login!r} exists with the role {user['role']}; --role is for a login that is made")
    return int(user["id"]), str(user["role"])


def _role(config: Config, auth_user: int) -> str | None:
    from zcb_auth.store import Store as AuthStore

    if not config.auth_db_path.exists():
        return None
    auth = AuthStore(str(config.auth_db_path))
    try:
        return next((str(user["role"]) for user in auth.users() if user["id"] == auth_user), None)
    finally:
        auth.close()


def cmd_add_person(args: argparse.Namespace) -> int:
    config, store = _open(args)
    try:
        if (args.auth_user is None) == (args.login is None):
            raise ConfigError("say who: --login NAME (made if there is no such login) or --auth-user N")
        name = " ".join((args.name if args.name is not None else args.login or "").split())
        if not 1 <= len(name) <= 40 or any(ord(c) < 32 or c == "\x7f" for c in name):
            raise ConfigError("a name (--name) is 1 to 40 printable characters")
        if args.auth_user is not None and args.auth_user < 1:
            raise ConfigError("--auth-user is the login module's user id, a positive number")
        if args.auth_user is not None and args.role is not None:
            raise ConfigError("--role goes with --login (a login that is made); the role of an existing one is the login module's")
        if args.machine is None and not config.local_bot:
            raise ConfigError("this console has no Bot of its own (local_bot is false), so a person's roots are on another "
                              "machine: add-person ... --machine NAME --root DIR (list-machines; add-machine makes one)")
        machine = _machine(config, store, args.machine) if args.machine is not None else None
        if machine is None and not args.root:
            raise ConfigError("at least one --root (with --machine NAME, none is: the person has no root there)")
        paths = (machine if machine is not None else store.machine(1) or {}).get("paths", "posix")
        if machine is not None and machine["removed"] is not None:
            raise ConfigError(f"the machine {machine['name']!r} was removed")
        roots = []
        for root in args.root:
            cleaned = clean_directory(root, paths)
            if cleaned is None or (paths == "posix" and cleaned != root):
                raise ConfigError(f"a root is an absolute directory, normalised (no .., no trailing /): {root!r}"
                                  if paths == "posix" else f"a root on a Windows machine is a drive path (C:\\…): {root!r}")
            roots.append(cleaned)
        auth_user, role = (args.auth_user, _role(config, args.auth_user)) if args.login is None \
            else _login(config, args.login, args.role)
        person = store.set_person(auth_user, name, list(dict.fromkeys(roots)),
                                  machine["id"] if machine is not None else 1)
        if role is not None:
            store.set_owner(person["id"], role == "owner")
            person["owner"] = 1 if role == "owner" else 0
        if machine is not None:
            print(f"person {person['id']}: {person['name']}, login user {person['auth_user_id']}, on machine "
                  f"{machine['name']}: roots {', '.join(store.roots(person['id'], machine['id'])) or '(none)'}")
        else:
            print(f"person {person['id']}: {person['name']}, login user {person['auth_user_id']}, "
                  f"roots {', '.join(person['roots'])}")
        print(f"For the Bot's own config.env: {person['id']} must be in WAND_ALLOWED_USER_IDS, "
              "and the roots under its WAND_WORKSPACE_ROOTS. If a line there still begins with ZCB_, change that one and "
              "don't add a second")
        return 0
    finally:
        store.close()


def cmd_list_people(args: argparse.Namespace) -> int:
    _, store = _open(args)
    try:
        machines = {row["id"]: row for row in store.machines()}
        for person in store.people():
            print(f"{person['id']:>3}  {person['name']}  login user {person['auth_user_id']}  "
                  f"roots {', '.join(person['roots'])}")
            for machine_id in store.machines_of(person["id"]):
                if machine_id != 1 and machine_id in machines:
                    print(f"     on {machines[machine_id]['name']}: roots "
                          f"{', '.join(store.roots(person['id'], machine_id)) or '(none)'}")
        return 0
    finally:
        store.close()


MACHINE_NAME_MOST = 20


def _machine(config: Config, store: Store, name: str) -> dict:
    machine = store.machine_by_name(name)
    if machine is None or (machine["id"] == 1 and not config.local_bot):
        raise ConfigError(f"there is no machine called {name!r} (list-machines)")
    return machine


def _machine_name(raw: str) -> str:
    from .chat import clean_title

    try:
        name = clean_title(raw)
    except Refused as exc:
        raise ConfigError(f"a machine's name: {exc.message}") from None
    if len(name) > MACHINE_NAME_MOST:
        raise ConfigError(f"a machine's name is 1 to {MACHINE_NAME_MOST} characters")
    return name


def cmd_add_machine(args: argparse.Namespace) -> int:
    config, store = _open(args)
    try:
        name = _machine_name(args.name)
        target = Path(args.keyfile)
        holder = store.machine_by_name(name)
        if holder is not None and holder["removed"] is None:
            raise ConfigError(f"the name {name!r} is taken")
        key = secrets.token_hex(24)
        host = urlsplit(config.public_origin).hostname
        try:
            fd = os.open(target, _new_file(), 0o600)
        except FileExistsError:
            raise ConfigError(f"{target} exists already; name a file that is not there") from None
        except OSError as exc:
            raise ConfigError(f"cannot write {target}: {exc.strerror}") from None
        try:
            try:
                machine = store.add_machine(name, lambda n: f"console-bot-{n}@{host}", sha256_hex(key), args.paths)
            except ValueError as exc:
                raise ConfigError(f"the name {name!r} is taken" if str(exc) == "taken"
                                  else "there are nine machines already (ids 1 to 9)") from None
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                fd = -1
                handle.write(f"[api]\nemail={machine['email']}\nkey={key}\nsite={config.public_origin}\n")
        except BaseException:
            if fd >= 0:
                os.close(fd)
            target.unlink(missing_ok=True)
            raise
        print(f"machine {machine['id']}: {machine['name']} ({machine['paths']} paths); its keyfile: {target}")
        print("On that machine, the Bot as it installs there, with this keyfile and in its config.env:")
        print("  WAND_CONSOLE_LINK=1")
        print("  WAND_NATIVE_SLASH=1")
        print(f"  WAND_ALLOWED_STREAM_IDS={STREAM_ID}")
        print("  WAND_MAX_UPLOAD_MB=50")
        print("  WAND_ALLOWED_USER_IDS and WAND_OWNER_USER_ID: the ids list-people shows; WAND_WORKSPACE_ROOTS: its own")
        print(f"Then give people roots there: add-person ... --machine {machine['name']} --root DIR")
        return 0
    finally:
        store.close()


def cmd_rename_machine(args: argparse.Namespace) -> int:
    config, store = _open(args)
    try:
        machine = _machine(config, store, args.name)
        new = _machine_name(args.new)
        try:
            store.rename_machine(machine["id"], new)
        except ValueError:
            raise ConfigError(f"the name {new!r} is taken") from None
        print(f"machine {machine['id']}: {new}")
        return 0
    finally:
        store.close()


def cmd_remove_machine(args: argparse.Namespace) -> int:
    config, store = _open(args)
    try:
        machine = _machine(config, store, args.name)
        if machine["id"] == 1:
            raise ConfigError("machine 1 is the Bot on this machine; it cannot be removed")
        if machine["removed"] is not None:
            print(f"machine {machine['id']}: {machine['name']} was removed already")
            return 0
        store.remove_machine(machine["id"])
        print(f"machine {machine['id']}: {machine['name']} removed; its key opens nothing, its conversations stay")
        return 0
    finally:
        store.close()


def cmd_list_machines(args: argparse.Namespace) -> int:
    config, store = _open(args)
    try:
        now = time.time()
        for machine in store.machines():
            if machine["id"] == 1 and not config.local_bot:
                continue
            seen = machine["seen"]
            connected = machine["removed"] is None and seen is not None and now - seen <= AWAY_SECONDS + 10
            when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(seen)) if seen else "never"
            removed = time.strftime("removed %Y-%m-%d %H:%M", time.localtime(machine["removed"])) \
                if machine["removed"] is not None else ""
            print(f"{machine['id']:>2}  {machine['name']}  {machine['paths']}  "
                  f"{'connected' if connected else 'away'}  last seen {when}  {removed}".rstrip())
        return 0
    finally:
        store.close()


AUTH_ICON = "/static/icons/icon-48.png"


def login_module(config: Config, insecure_cookies: bool, on_session_end):
    from zcb_auth import Auth

    if insecure_cookies and config.public_origin.startswith("https://"):
        raise ConfigError("--insecure-cookies is for a plain http origin (local tests); this instance's is https")
    try:
        return Auth(str(config.auth_db_path), origin=config.public_origin, app_name=config.app_name,
                    insecure_cookies=insecure_cookies, on_session_end=on_session_end, icon=AUTH_ICON,
                    language=config.language)
    except (ValueError, RuntimeError) as exc:
        raise ConfigError(f"the login module does not start: {exc}") from exc


def cmd_serve(args: argparse.Namespace) -> int:
    config = Config.load(Path(args.dir))
    return serve(config, lambda on_session_end: login_module(config, args.insecure_cookies, on_session_end))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="zcb_console")
    parser.add_argument("-v", "--verbose", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True)
    where = {"default": os.environ.get("WAND_CONSOLE_DIR") or os.environ.get("ZCB_CONSOLE_DIR"),
             "help": "the instance directory (default $WAND_CONSOLE_DIR)"}
    init = commands.add_parser("init", help="create the database, uploads directory, bot account and keyfile")
    init.add_argument("--dir", **where)
    init.add_argument("--public-origin", required=True, help="https://host[:port], what the browser calls the console")
    init.add_argument("--app-name", help="the name the page and the login show (default: Wand, or 我的魔杖 "
                                             "with --language zh)")
    init.add_argument("--language", choices=("en", "zh"), default="en",
                      help="the language of the page, the login and the service's texts, for everybody (default en)")
    init.add_argument("--bot-host", default="127.0.0.1",
                      help="the loopback address the bot listener binds (default 127.0.0.1). An address of its own, "
                           "127.0.0.42 say, lets a service manager allow the Bot that one address and no other "
                           "loopback service")
    init.add_argument("--phone-port", type=int, default=8390)
    init.add_argument("--bot-port", type=int, default=8391)
    init.add_argument("--bot-name", default="Bot")
    init.add_argument("--paths", choices=("posix", "windows"), default=own_paths(),
                      help="how this machine's directories are written (default: this system's, here "
                           f"{own_paths()}); a console made on Windows has Windows paths for its own Bot")
    init.add_argument("--no-local-bot", action="store_true",
                      help="this console has no Bot of its own: every Bot joins from another machine (add-machine)")
    serving = commands.add_parser("serve", help="run the listeners")
    serving.add_argument("--dir", **where)
    serving.add_argument("--insecure-cookies", action="store_true",
                         help="the login cookie without Secure and __Host- (local tests over plain http)")
    add = commands.add_parser("add-person", help="let a login-module user use the console: a name and roots")
    add.add_argument("--dir", **where)
    add.add_argument("--login", help="the person's login name; the login is made, and its TOTP secret printed once, "
                                     "when there is none of that name")
    add.add_argument("--role", choices=("owner", "member"), help="with --login: the role of a login that is made (default member)")
    add.add_argument("--auth-user", type=int, help="instead of --login: the id of an existing login in the login module")
    add.add_argument("--name", help="what the Bot sees as the sender's name (default with --login: the login name)")
    add.add_argument("--root", action="append", default=[],
                     help="a directory the person may open sessions in or below; may be given several times")
    add.add_argument("--machine", help="the roots are on this machine (add-machine), not on this one; given again, "
                                       "they replace that machine's; with no --root, the person has none there")
    listing = commands.add_parser("list-people", help="ids, names, login users and roots")
    listing.add_argument("--dir", **where)
    machine_add = commands.add_parser("add-machine", help="a Bot elsewhere: an id, a key, and a keyfile for it")
    machine_add.add_argument("--dir", **where)
    machine_add.add_argument("name", help="what the page calls it, 1 to 20 characters")
    machine_add.add_argument("--keyfile", required=True, help="the file to write its keyfile to (0600; not there yet)")
    machine_add.add_argument("--paths", choices=("posix", "windows"), default="posix",
                             help="how its directories are written (default posix)")
    machine_rename = commands.add_parser("rename-machine", help="a new name for a machine")
    machine_rename.add_argument("--dir", **where)
    machine_rename.add_argument("name")
    machine_rename.add_argument("new")
    machine_remove = commands.add_parser("remove-machine", help="its key stops working; its conversations stay")
    machine_remove.add_argument("--dir", **where)
    machine_remove.add_argument("name")
    machine_list = commands.add_parser("list-machines", help="id, name, paths, connected, last seen, removed")
    machine_list.add_argument("--dir", **where)
    from . import adopt
    adopt.add_parser(commands, where)
    args = parser.parse_args(argv)
    if not args.dir:
        parser.error("say which instance: --dir DIR or $WAND_CONSOLE_DIR")
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        if args.command == "adopt":
            return adopt.command(args)
        return {"init": cmd_init, "serve": cmd_serve, "add-person": cmd_add_person,
                "list-people": cmd_list_people, "add-machine": cmd_add_machine, "rename-machine": cmd_rename_machine,
                "remove-machine": cmd_remove_machine, "list-machines": cmd_list_machines}[args.command](args)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
