"""The two files of a release: the request the service leaves for root, and
the status root keeps of what became of it. release.sh runs this as root (`python3 -I`), with the lock held:

    python3 -I release_files.py stale STATUS
    python3 -I release_files.py begin STATUS --commit SHA
    python3 -I release_files.py begin STATUS --request VAR REQUEST UID [--installed SHA] [--why-not SENTENCE]
    python3 -I release_files.py end STATUS done --old SHA --output FILE
    python3 -I release_files.py end STATUS failed --went-back yes|no --output FILE
    python3 -I release_files.py end STATUS failed|refused [--output FILE | --say SENTENCE]

STATUS is root's status file. Every command writes it whole, under a new name that is then moved into
place, so a reader never sees half of one.

`begin` writes the status `running`. With --commit it is for the admin command: that version. With
--request it takes the request up first: REQUEST is the one file of the service's that root ever reads,
three names below VAR (root's directory), and UID is the service's user's number. The way down from VAR
is held by descriptors and no link is followed; the directories must be the service's user's; the entry is taken away
before its content is looked at, whatever it is; and what was read is a request only when it is a regular
file of that user's with no other name, at most 4096 bytes, and holds exactly what the service writes.
What can be neither unlinked nor removed as an empty directory (a directory with something in it) is
moved aside under another name in the same directory, and refused: the request's own name is free again
either way, and the path unit, which starts the release unit for as long as that name is there, has
nothing to start it for. A
request that passes: the status `running` with its nonce, and its commit, alone, on standard output. One
that does not: the status `refused` with the sentence that says why, with its nonce and its commit
(where the commit matched its pattern), the sentence on standard error, exit 4; one whose nonce did not
match its pattern (or that could not be read) names no request, and writes no status at all. Nothing else of the
request is ever printed, kept or handed on: the nonce stays in the status file, which `end` writes anew.

With --request, a request that passes is still refused, as a refusal is, when --why-not names a reason
this installation cannot take any request up (release.sh: no version installed, no record of the words),
or when its commit is the --installed version: the page never asks for that, and an installation of the
installed version again is the admin command's, from a terminal; root does not start the installer for it.

`run` is a count of the runs root began: `begin` writes one more than the status had whenever it starts a
run (--commit, or a request taken up); a refusal, `stale` and `end` carry it as it was; a status without it
counts as 0. The service tells by it that another run began after a request's, without comparing two
clocks.

`stale` turns a status `running` into `failed`: the caller holds the lock, so a run that still says
`running` is one that died. `end` says how this run ended; the status must be the `running` that `begin`
wrote. `previous` and `asked_at` are kept from one status to the next: `previous` changes only with a
`done` whose version is another than the one before (--old), `asked_at` only when a request is taken up
for a run, so it is always the last such request's time (information: no rule rests on it).

A request is used once: its entry is removed before it is read, and one whose nonce root has seen before is
refused as taken up before, and writes no status at all, whatever else is wrong with it: a refused status
under that nonce would replace the real end of that release. The nonces root has seen are kept in the status
under `seen`: every nonce of a request that matched its pattern, taken up or refused, with the second it was
seen: the last SEEN_KEPT of them, whatever their age, in the order they were written (the newest last), the
oldest going first. Every command carries them from one status to the next, so a terminal's run (whose
status has no nonce) and a refused request do not make root forget the last one taken up. A status written
before this key existed counts its one nonce. Not by its time: after a clock that was ahead and was set
right, a rule "later than the last one" would refuse every request until time caught up. The age window
stays. Not by age either: the service reads "root has seen this nonce" to know that a request of its own was
taken up after root's status was replaced, and a nonce that aged out of the list would turn that into
"nobody took it up". A request
older than its window is refused by its age anyway (`judged`).

Exit 0; 4 when there is no request or it was refused (said on standard error); 2 when called wrongly;
3 when the request could neither be taken away nor moved aside, the status could not be written, or
anything else went wrong (1 would be Python's own word for that): release.sh then ends with a failure.
Standard library only.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import stat
import sys
import tempfile
import time

MAX_REQUEST_BYTES = 4096
MAX_AGE_SECONDS = 600
MAX_AHEAD_SECONDS = 60
SEEN_KEPT = 240
TAIL_CHARACTERS = 4000
COMMIT = re.compile(r"[0-9a-f]{40}")
NONCE = re.compile(r"[0-9a-f]{32}")
KEYS = {"format", "commit", "nonce", "asked_at", "person"}
NO_VERSION = "0" * 40
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
STALE = ("The run that was installing this version ended without saying how. It was killed, or the machine "
         "went down. To see which version is in place now: cat {program}/app/VERSION.")


class Refused(Exception):

    def __init__(self, why: str, nonce: str | None = None, commit: str | None = None) -> None:
        super().__init__(why)
        self.nonce, self.commit = nonce, commit


class Nothing(Exception):
    pass


class Failed(Exception):
    pass


class Pairs(list):
    pass


def remove(name: str, directory: int, shown: str) -> str | None:
    for take_away in (os.unlink, os.rmdir):
        try:
            take_away(name, dir_fd=directory)
        except FileNotFoundError:
            return None
        except OSError:
            continue
        return None
    aside = f"{name}.moved-aside-by-root.{secrets.token_hex(8)}"
    try:
        os.rename(name, aside, src_dir_fd=directory, dst_dir_fd=directory)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise Failed(f"{shown} could neither be taken away nor moved aside ({type(error).__name__})") from None
    return aside


def take(var: str, names: list[str], uid: int) -> bytes:
    service_name, release_name, file_name = names
    try:
        top = os.open(var, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError as error:
        raise Failed(f"{var} cannot be opened as a directory ({type(error).__name__})") from None
    held = os.fstat(top)
    if held.st_uid != os.geteuid() or held.st_mode & 0o022:
        raise Failed(f"{var} is not root's own directory that nobody else can write")
    try:
        service = os.open(service_name, DIRECTORY, dir_fd=top)
    except OSError as error:
        raise Failed(f"{var}/{service_name} cannot be opened as a directory, and a link is not followed "
                     f"({type(error).__name__}): no request is taken from there") from None
    if os.fstat(service).st_uid != uid:
        raise Failed(f"{var}/{service_name} is not the service's user's directory: no request is taken from there")
    try:
        release = os.open(release_name, DIRECTORY, dir_fd=service)
    except FileNotFoundError:
        raise Nothing from None
    except OSError:
        aside = remove(release_name, service, f"{var}/{service_name}/{release_name}")
        raise Refused(f"`{release_name}` in the service's directory was no directory (a link is not "
                      "followed); it was " + ("taken away" if aside is None else f"moved aside as `{aside}`")) from None
    theirs = os.fstat(release).st_uid == uid
    try:
        handle = os.open(file_name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC,
                         dir_fd=release)
    except FileNotFoundError:
        raise Nothing from None
    except OSError:
        handle = None
    aside = remove(file_name, release, f"{var}/{service_name}/{release_name}/{file_name}")
    if aside is not None:
        raise Refused("what lay under the request's name could not be taken away (a directory that is not empty); "
                      f"it was moved aside in the same directory as `{aside}`")
    if not theirs:
        raise Refused(f"the directory `{release_name}` was not the service's user's")
    if handle is None:
        raise Refused("the request could not be opened as a file (a link is not followed)")
    found = os.fstat(handle)
    if not stat.S_ISREG(found.st_mode):
        raise Refused("the request was not a regular file")
    if found.st_uid != uid:
        raise Refused("the request was not the service's user's file")
    if found.st_nlink != 0:
        raise Refused("the request's file had a second name")
    if found.st_size > MAX_REQUEST_BYTES:
        raise Refused(f"the request was longer than {MAX_REQUEST_BYTES} bytes")
    data = b""
    while len(data) <= MAX_REQUEST_BYTES:
        more = os.read(handle, MAX_REQUEST_BYTES + 1 - len(data))
        if not more:
            break
        data += more
    if len(data) > MAX_REQUEST_BYTES:
        raise Refused(f"the request was longer than {MAX_REQUEST_BYTES} bytes")
    return data


def judged(data: bytes, now: int, seen: dict) -> tuple[str, str, int]:
    try:
        request = json.loads(data.decode("utf-8"), object_pairs_hook=Pairs)
    except (ValueError, RecursionError):
        raise Refused("the request was not JSON in UTF-8") from None
    if type(request) is not Pairs:
        raise Refused("the request was not a JSON object")
    fields = dict(request)
    nonce, commit = fields.get("nonce"), fields.get("commit")
    nonce = nonce if isinstance(nonce, str) and NONCE.fullmatch(nonce) else None
    commit = commit if isinstance(commit, str) and COMMIT.fullmatch(commit) else None

    def refused(why: str) -> Refused:
        return Refused(why, nonce, commit)

    if len(request) != len(KEYS) or set(fields) != KEYS:
        raise refused("the request did not have exactly its five keys")
    if type(fields["format"]) is not int or fields["format"] != 1:
        raise refused("the request's format was not 1")
    if commit is None:
        raise refused("the request's commit was not the 40 digits of a commit's name")
    if nonce is None:
        raise refused("the request's nonce was not 32 hexadecimal digits")
    asked_at, person = fields["asked_at"], fields["person"]
    if type(asked_at) is not int:
        raise refused("the request's time of asking was not a whole number of seconds")
    if type(person) is not int or person < 1:
        raise refused("the request's person was not a person's number")
    if now - asked_at > MAX_AGE_SECONDS:
        raise refused(f"the request was asked more than {MAX_AGE_SECONDS} seconds ago")
    if asked_at - now > MAX_AHEAD_SECONDS:
        raise refused(f"the request's time of asking was more than {MAX_AHEAD_SECONDS} seconds ahead of this "
                      "machine's clock")
    if nonce in seen:
        raise refused("the request was taken up before (root has seen its nonce)")
    return commit, nonce, asked_at


def read_status(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as handle:
            found = json.load(handle)
    except (OSError, ValueError, RecursionError):
        return {}
    return found if isinstance(found, dict) else {}


def seen_of(found: dict, now: int) -> dict:
    listed = found.get("seen")
    if not isinstance(listed, dict):
        nonce, started_at = found.get("nonce"), found.get("started_at")
        listed = {nonce: started_at if type(started_at) is int else now} if isinstance(nonce, str) else {}
    kept = [(nonce, at) for nonce, at in listed.items()
            if isinstance(nonce, str) and NONCE.fullmatch(nonce) and type(at) is int]
    return dict(kept[-SEEN_KEPT:])


def noted(seen: dict, nonce: str | None, now: int) -> dict:
    if nonce is None:
        return seen
    seen = {key: at for key, at in seen.items() if key != nonce}
    seen[nonce] = now
    return dict(list(seen.items())[-SEEN_KEPT:])


def as_written(found: dict, now: int) -> dict:
    def one(key: str, good) -> object:
        value = found.get(key)
        return value if good(value) else None

    def whole(value: object) -> bool:
        return type(value) is int

    def version(value: object) -> bool:
        return isinstance(value, str) and COMMIT.fullmatch(value) is not None

    return {
        "format": 1,
        "nonce": one("nonce", lambda value: isinstance(value, str) and NONCE.fullmatch(value) is not None),
        "commit": one("commit", version) or NO_VERSION,
        "state": None,
        "previous": one("previous", version),
        "asked_at": one("asked_at", whole),
        "started_at": one("started_at", whole) or now,
        "finished_at": one("finished_at", whole),
        "went_back": one("went_back", lambda value: isinstance(value, bool)),
        "tail": found.get("tail") if isinstance(found.get("tail"), str) else "",
        "seen": seen_of(found, now),
        "run": one("run", lambda value: type(value) is int and value >= 0) or 0,
    }


def write_status(path: str, status: dict) -> None:
    name = None
    try:
        handle, name = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".release.", suffix=".tmp")
        with os.fdopen(handle, "w", encoding="ascii") as out:
            json.dump(status, out, indent=1)
            out.write("\n")
            out.flush()
            os.fchmod(out.fileno(), 0o644)
            os.fsync(out.fileno())
        os.replace(name, path)
    except OSError as error:
        if name is not None:
            try:
                os.unlink(name)
            except OSError:
                pass
        raise Failed(f"the status {path} could not be written ({type(error).__name__})") from None


def tail_of(path: str) -> str:
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - 4 * TAIL_CHARACTERS - 1))
            return handle.read().decode("utf-8", "replace")[-TAIL_CHARACTERS:]
    except OSError as error:
        return f"(what the installer printed could not be read: {type(error).__name__})"


def stale(path: str, now: int) -> int:
    found = read_status(path)
    if found.get("state") == "running":
        status = as_written(found, now)
        status.update(state="failed", finished_at=now, went_back=None,
                      tail=STALE.format(program=os.path.dirname(path)))
        write_status(path, status)
        print("The status said that an update was running, but none is. It now says failed.", file=sys.stderr)
    return 0


def begin(path: str, now: int, *, commit: str | None = None, var: str = "", names: list[str] | None = None,
          uid: int = -1, installed: str | None = None, why_not: str | None = None) -> int:
    kept = as_written(read_status(path), now)
    status = {**kept, "nonce": None, "commit": commit, "state": "running", "started_at": now,
              "finished_at": None, "went_back": None, "tail": "", "run": kept["run"] + 1}
    if names is not None:
        try:
            status["commit"], status["nonce"], status["asked_at"] = judged(take(var, names, uid), now,
                                                                           kept["seen"])
            if why_not is not None:
                raise Refused(why_not, status["nonce"], status["commit"])
            if status["commit"] == installed:
                raise Refused("the request was for the version that is installed already. To install it again, use a "
                              "terminal: sudo console-admin install", status["nonce"], status["commit"])
        except Nothing:
            print("There's no request.", file=sys.stderr)
            return 4
        except Refused as refused:
            if refused.nonce is not None and refused.nonce in kept["seen"]:
                print("Refused: root has seen the request's nonce before; the status is left as it was.",
                      file=sys.stderr)
                return 4
            if refused.nonce is None:
                print(f"Refused: {refused}. It names no request (no nonce of its pattern): the status is left "
                      "as it was.", file=sys.stderr)
                return 4
            status.update(nonce=refused.nonce, commit=refused.commit or NO_VERSION, state="refused", run=kept["run"],
                          asked_at=kept["asked_at"],
                          finished_at=now, tail=f"Refused: {refused}.", seen=noted(kept["seen"], refused.nonce, now))
            write_status(path, status)
            print(f"Refused: {refused}.", file=sys.stderr)
            return 4
    status["seen"] = noted(kept["seen"], status["nonce"], now)
    write_status(path, status)
    if names is not None:
        print(status["commit"])
    return 0


def end(path: str, now: int, state: str, *, went_back: bool | None, old: str | None, tail: str) -> int:
    found = read_status(path)
    if found.get("state") != "running":
        raise Failed(f"the status {path} does not say that this run is running: it is not written over")
    status = as_written(found, now)
    if state == "done" and old is not None and old != status["commit"]:
        status["previous"] = old
    status.update(state=state, finished_at=now, went_back=went_back, tail=tail)
    write_status(path, status)
    return 0


def version(word: str) -> str:
    if not COMMIT.fullmatch(word):
        raise argparse.ArgumentTypeError("not the 40 digits of a commit's name")
    return word


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="release_files.py", allow_abbrev=False, add_help=False)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("stale", "begin", "end"):
        command = commands.add_parser(name, allow_abbrev=False, add_help=False)
        command.add_argument("status")
        if name == "begin":
            what = command.add_mutually_exclusive_group(required=True)
            what.add_argument("--commit", type=version)
            what.add_argument("--request", nargs=3, metavar=("VAR", "REQUEST", "UID"))
            command.add_argument("--installed", type=version)
            command.add_argument("--why-not")
        elif name == "end":
            command.add_argument("state", choices=("done", "failed", "refused"))
            command.add_argument("--went-back", choices=("yes", "no"))
            command.add_argument("--old", type=version)
            said = command.add_mutually_exclusive_group()
            said.add_argument("--output")
            said.add_argument("--say")
    args = parser.parse_args(argv)
    if not os.path.isabs(args.status):
        parser.error("STATUS is an absolute path")
    now = int(time.time())
    try:
        if args.command == "stale":
            return stale(args.status, now)
        if args.command == "end":
            tail = args.say if args.say is not None else tail_of(args.output) if args.output is not None else ""
            went_back = None if args.went_back is None else args.went_back == "yes"
            return end(args.status, now, args.state, went_back=went_back, old=args.old, tail=tail)
        if args.commit is not None:
            return begin(args.status, now, commit=args.commit)
        var, request, uid = args.request
        names = request[len(var) + 1:].split("/") if request.startswith(var + "/") else []
        if (not os.path.isabs(var) or len(names) != 3 or any(name in ("", ".", "..") for name in names)
                or not uid.isascii() or not uid.isdigit()):
            parser.error("--request takes root's directory, the request's path three names below it, and a user's number")
        return begin(args.status, now, var=var, names=names, uid=int(uid), installed=args.installed,
                     why_not=args.why_not)
    except Failed as failed:
        print(f"Failed: {failed}.", file=sys.stderr)
        return 3
    except Exception as error:
        print(f"Failed: {type(error).__name__} in release_files.py {args.command}.", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
