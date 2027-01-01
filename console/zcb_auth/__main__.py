
from __future__ import annotations

import argparse
import os
import secrets
import shutil
import subprocess
import sys
import time
from collections.abc import Callable

from . import texts, totp
from .auth import normal_origin
from .store import LINK_SECONDS, Store, sha256_hex


class Failed(Exception):
    pass


def _when(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "-"


def _plain(value: object) -> str:
    return "".join(char if char.isprintable() else "?" for char in str(value if value is not None else ""))


def _new_name(name: str) -> str:
    if not 0 < len(name) <= 32 or not all(char.isalnum() or char in "_-." for char in name):
        raise argparse.ArgumentTypeError(texts.CLI_BAD_NAME)
    return name


def _qr(uri: str) -> str | None:
    binary = shutil.which("qrencode")
    if binary is None:
        return None
    try:
        done = subprocess.run([binary, "-t", "ANSIUTF8", "-o", "-"], input=uri.encode("utf-8"), capture_output=True,
                              timeout=10, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.decode("utf-8", "replace")


def _show_secret(store: Store, args: argparse.Namespace, secret: str) -> None:
    uri = totp.otpauth_uri(secret, args.name, args.app_name or store.meta("app_name") or "Wand")
    print(texts.CLI_SECRET_INTRO)
    print(texts.CLI_URI.format(uri=uri))
    print(texts.CLI_SECRET.format(secret=secret))
    print(_qr(uri) or texts.CLI_NO_QR)


def _user(store: Store, name: str) -> dict:
    user = store.user(name)
    if user is None:
        raise Failed(texts.CLI_NO_USER.format(name=name))
    return user


def add_user(store: Store, args: argparse.Namespace, now: float) -> None:
    secret = totp.new_secret()
    if store.add_user(args.name, args.role, secret, now) is None:
        raise Failed(texts.CLI_NAME_TAKEN.format(name=args.name))
    print(texts.CLI_ADDED.format(name=args.name, role=args.role))
    _show_secret(store, args, secret)


def reset_totp(store: Store, args: argparse.Namespace, now: float) -> None:
    secret = totp.new_secret()
    ended = store.reset_totp(args.name, secret, now)
    if ended is None:
        raise Failed(texts.CLI_NO_USER.format(name=args.name))
    print(texts.CLI_RESET.format(name=args.name, count=len(ended)))
    _show_secret(store, args, secret)


def link(store: Store, args: argparse.Namespace, now: float) -> None:
    user = _user(store, args.name)
    origin = args.origin or store.meta("origin")
    if not origin:
        raise Failed(texts.CLI_NO_ORIGIN)
    try:
        origin = normal_origin(origin, allow_http=True)
    except ValueError:
        raise Failed(texts.CLI_BAD_ORIGIN) from None
    token = secrets.token_urlsafe(32)
    if not store.make_link(user["id"], sha256_hex(token), now):
        raise Failed(texts.CLI_USER_LOCKED.format(name=args.name))
    print(texts.CLI_LINK.format(name=args.name, minutes=LINK_SECONDS // 60))
    print(f"{origin}/auth/enroll#{token}")


def list_users(store: Store, args: argparse.Namespace, now: float) -> None:
    users = store.users()
    print(texts.CLI_USERS_HEAD if users else texts.CLI_NOBODY)
    for user in users:
        state = (texts.CLI_STATE_LOCKED if user["locked"]
                 else texts.CLI_STATE_WAIT.format(time=_when(user["locked_until"])) if user["locked_until"] > now
                 else texts.CLI_STATE_OK)
        print(f"{user['id']}  {_plain(user['name'])}  {user['role']}  {state}  {user['devices']}  "
              f"{_when(user['created'])}")


def devices(store: Store, args: argparse.Namespace, now: float) -> None:
    rows = store.devices(_user(store, args.name)["id"] if args.name else None)
    print(texts.CLI_DEVICES_HEAD if rows else texts.CLI_NO_DEVICES)
    for row in rows:
        expires = _when(row["expires"]) + (texts.CLI_EXPIRED if row["expires"] <= now else "")
        print(f"{row['id']}  {_plain(row['user_name'])}  {_plain(row['name'])}  {_when(row['created'])}  "
              f"{_when(row['last_used'])}  {expires}  {_plain(row['user_agent'])}")


def revoke(store: Store, args: argparse.Namespace, now: float) -> None:
    if not store.revoke(args.device_id, now):
        raise Failed(texts.CLI_NO_DEVICE.format(id=args.device_id))
    print(texts.CLI_REVOKED.format(id=args.device_id))


def logout_all(store: Store, args: argparse.Namespace, now: float) -> None:
    ended = store.logout_all(_user(store, args.name)["id"] if args.name else None, now)
    print(texts.CLI_LOGGED_OUT.format(count=len(ended)))


def lock(store: Store, args: argparse.Namespace, now: float) -> None:
    ended = store.set_locked(args.name, True, now)
    if ended is None:
        raise Failed(texts.CLI_NO_USER.format(name=args.name))
    print(texts.CLI_LOCKED.format(name=args.name, count=len(ended)))


def unlock(store: Store, args: argparse.Namespace, now: float) -> None:
    if store.set_locked(args.name, False, now) is None:
        raise Failed(texts.CLI_NO_USER.format(name=args.name))
    print(texts.CLI_UNLOCKED.format(name=args.name))


def audit(store: Store, args: argparse.Namespace, now: float) -> None:
    rows = store.audit_tail(max(1, min(args.tail, 100000)))
    print(texts.CLI_AUDIT_HEAD if rows else texts.CLI_NO_AUDIT)
    for row in rows:
        action = texts.ACTIONS.get(row["action"])
        print(f"{_when(row['ts'])}  {_plain(row['user_name'] or '-')}  {row['device_id'] or '-'}  "
              f"{_plain(row['peer'] or '-')}  {_plain(row['action'])}{texts.CLI_ACTION.format(action=action) if action else ''}  "
              f"{_plain(row['detail'] or '')}")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m zcb_auth",
                                     description="The console's login: people, devices, links.")
    parser.add_argument("--db", required=True, help="the login database file")
    parser.add_argument("--origin", help="the site's address for `link` (default: the one the service stored)")
    parser.add_argument("--app-name", help="the name an authenticator app shows (default: the one the service stored)")
    parser.add_argument("--language", choices=texts.LANGUAGES,
                        help="the language of what the commands print (default: the one the service stored, else zh)")
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name: str, func: Callable[..., None], text: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=text)
        sub.set_defaults(func=func)
        return sub

    sub = command("add-user", add_user, "add a person; prints their TOTP secret once")
    sub.add_argument("name", type=_new_name)
    sub.add_argument("--role", choices=("owner", "member"), default="member")
    command("reset-totp", reset_totp, "a new TOTP secret for a person; signs their devices out").add_argument("name")
    command("link", link, "print a one-time link with which the person enrols a device").add_argument("name")
    command("list-users", list_users, "the people")
    command("devices", devices, "the enrolled devices, of one person or of all").add_argument("name", nargs="?")
    command("revoke", revoke, "sign one device out").add_argument("device_id", type=int)
    command("logout-all", logout_all, "sign out every device, of one person or of all").add_argument("name", nargs="?")
    command("lock", lock, "shut a person out until `unlock`").add_argument("name")
    command("unlock", unlock, "let a person in again").add_argument("name")
    command("audit", audit, "the audit log's last lines").add_argument("--tail", type=int, default=50)
    return parser


def main(argv: list[str] | None = None, now: Callable[[], float] = time.time) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as stop:
        return stop.code if isinstance(stop.code, int) else 2
    previous = texts.LANGUAGE
    try:
        return _run(args, now, previous)
    finally:
        texts.use(previous)


def _run(args: argparse.Namespace, now: Callable[[], float], previous: str) -> int:
    texts.use(args.language or previous)
    if args.command != "add-user" and not os.path.exists(args.db):
        print(texts.CLI_NO_DB.format(path=args.db), file=sys.stderr)
        return 1
    store = Store(args.db)
    try:
        if args.language is None:
            stored = store.meta("language")
            if stored in texts.LANGUAGES:
                texts.use(stored)
        args.func(store, args, now())
    except Failed as error:
        print(error, file=sys.stderr)
        return 1
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
