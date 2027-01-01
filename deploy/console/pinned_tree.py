"""The pinned commit, held by its name and by nothing else. install.sh runs this as root (`python3 -I`).

    python3 -I pinned_tree.py COMMIT [--into DIR] [--need PATH]... PATH [PATH]... -- COMMAND [ARGUMENT]...

COMMAND is `git cat-file --batch` in the repository, run as the repository's owner. This program asks it for
objects by name and believes none of them: a commit, a tree or a file is taken only when its bytes, hashed the
way git names an object (SHA-1 of `<type> <length>\\0<content>`), give the name that was asked for. It starts
at COMMIT, the name the installer carries, and goes down: the commit names its tree, a tree names its entries.
So it does not matter which program answered, what the repository's attributes and filters say, or what is in
the repository's object files: whatever is not the reviewed
bytes has another name.

The PATHs (directories or files of the commit) are checked whole. With --into DIR they are also written, each
file from the very bytes that were hashed: DIR must not exist, it is made here, and a refusal takes it away
again. A regular file gets mode 0644, an executable one 0755, a directory 0755. A symbolic link, a submodule
or any other kind of entry among the PATHs is refused: nothing but files and directories is ever made. Every
--need PATH must be in the commit as well.

Exit 0 and one line on standard output (how much was checked); exit 1 and one sentence on standard error that
says which object or path it was; exit 2 when it was called wrongly. What COMMAND writes to its standard error
is not shown: it is another user's text. Standard library only, and nothing that only one system has.

A repository that names its objects by SHA-256 is refused in so many words: the installer carries a name of
40 digits, and such a repository answers with names of 64.
"""
from __future__ import annotations

import hashlib
import os
import re
import select
import shutil
import subprocess
import sys

MAX_OBJECT_BYTES = 64 * 1024 * 1024
ANSWER_SECONDS = 60
KINDS = (b"commit", b"tree", b"blob", b"tag")
DIRECTORY = b"40000"
FILE_MODES = {b"100644": 0o644, b"100755": 0o755}
OTHER_ENTRIES = {b"120000": "a symbolic link", b"160000": "a submodule"}


class Refused(Exception):
    pass


def shown(path: bytes) -> str:
    return "".join(char if char.isprintable() else "?" for char in path.decode("utf-8", "replace"))


class Objects:

    def __init__(self, command: list[str]) -> None:
        try:
            self.child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          stderr=subprocess.DEVNULL)
        except OSError as error:
            raise Refused(f"the repository can't be asked: {command[0]} doesn't start "
                          f"({type(error).__name__})") from None
        self.source, self.pending = self.child.stdout.fileno(), bytearray()

    def more(self) -> bool:
        try:
            ready, _, _ = select.select([self.source], [], [], ANSWER_SECONDS)
            data = os.read(self.source, 1 << 16) if ready else b""
        except OSError:
            data = b""
        self.pending.extend(data)
        return bool(data)

    def read(self, count: int) -> bytes:
        while len(self.pending) < count and self.more():
            pass
        data = bytes(self.pending[:count])
        del self.pending[:count]
        return data

    def get(self, name: str, kind: bytes, what: str) -> bytes:
        try:
            self.child.stdin.write(name.encode("ascii") + b"\n")
            self.child.stdin.flush()
        except OSError:
            pass
        while b"\n" not in self.pending and len(self.pending) < 256 and self.more():
            pass
        header = self.read(self.pending.find(b"\n") + 1)
        fields = header.split()
        if len(fields) == 2 and fields[1] == b"missing":
            raise Refused(f"the repository has no object {name} ({what})")
        if len(fields) == 3 and len(fields[0]) == 64:
            raise Refused(f"the repository names its objects by SHA-256 (asked for {what}, {name}, it answered "
                          "with a name of 64 digits). This installer only takes a version by its SHA-1 name")
        if len(fields) != 3 or fields[1] not in KINDS or not fields[2].isdigit() or len(fields[2]) > 15:
            raise Refused(f"the repository didn't answer as `git cat-file --batch` does for object {name} ({what})")
        size = int(fields[2])
        if size > MAX_OBJECT_BYTES:
            raise Refused(f"object {name} ({what}) is said to be {size} bytes, and "
                          f"more than {MAX_OBJECT_BYTES} isn't accepted")
        content = self.read(size)
        if len(content) != size:
            raise Refused(f"the repository's answer for object {name} ({what}) is cut off")
        found = hashlib.sha1(fields[1] + b" %d\0" % size + content).hexdigest()
        if found != name:
            raise Refused(f"object {name} ({what}) doesn't match its name: what the repository handed out is "
                          f"another object, {found}")
        if fields[1] != kind:
            raise Refused(f"object {name} ({what}) is a {fields[1].decode('ascii')}, not a {kind.decode('ascii')}")
        if self.read(1) != b"\n":
            raise Refused(f"the repository's answer for object {name} ({what}) is cut off")
        return content

    def close(self) -> None:
        for pipe in (self.child.stdin, self.child.stdout):
            try:
                pipe.close()
            except OSError:
                pass
        try:
            self.child.wait(10)
        except subprocess.TimeoutExpired:
            self.child.kill()
            self.child.wait()


class Version:

    def __init__(self, objects: Objects, commit: str) -> None:
        self.objects, self.commit = objects, commit
        self.trees: dict[str, list[tuple[bytes, bytes, str]]] = {}
        self.files = self.directories = 0
        content = objects.get(commit, b"commit", "the commit this installer names")
        match = re.match(rb"tree ([0-9a-f]{40})\n", content)
        if match is None:
            raise Refused(f"object {commit} (the commit this installer names) doesn't name a tree")
        self.root = match.group(1).decode("ascii")

    def tree(self, name: str, path: bytes) -> list[tuple[bytes, bytes, str]]:
        if name not in self.trees:
            what = f"the directory {shown(path)}" if path else "the commit's own tree"
            content = self.objects.get(name, b"tree", what)
            entries, at = [], 0
            while at < len(content):
                space = content.find(b" ", at)
                end = content.find(b"\0", space + 1)
                entry = content[space + 1:end]
                if (space == -1 or end == -1 or end + 21 > len(content) or entry in (b"", b".", b"..")
                        or b"/" in entry):
                    raise Refused(f"object {name} ({what}) isn't a tree as git writes it")
                entries.append((content[at:space], entry, content[end + 1:end + 21].hex()))
                at = end + 21
            self.trees[name] = entries
        return self.trees[name]

    def find(self, path: bytes) -> tuple[bytes, str]:
        mode, name, walked = DIRECTORY, self.root, b""
        for part in path.split(b"/"):
            found = [entry for entry in self.tree(name, walked) if entry[1] == part] if mode == DIRECTORY else []
            if len(found) != 1:
                raise Refused(f"the version {self.commit[:12]} has no {shown(path)}")
            mode, name = found[0][0], found[0][2]
            walked = walked + b"/" + part if walked else part
        return mode, name

    def take(self, mode: bytes, name: str, path: bytes, target: bytes | None) -> None:
        if mode == DIRECTORY:
            entries = self.tree(name, path)
            if target is not None:
                make_directory(target)
            self.directories += 1
            for child_mode, entry, child in entries:
                self.take(child_mode, child, path + b"/" + entry, target and target + b"/" + entry)
        elif mode in FILE_MODES:
            content = self.objects.get(name, b"blob", f"the file {shown(path)}")
            if target is not None:
                handle = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(handle, "wb") as out:
                    out.write(content)
                os.chmod(target, FILE_MODES[mode])
            self.files += 1
        else:
            kind = OTHER_ENTRIES.get(mode, f"an entry of mode {shown(mode)}")
            raise Refused(f"{shown(path)} is {kind} in the version {self.commit[:12]}: "
                          "only files and directories are installed")


def make_directory(path: bytes) -> None:
    os.mkdir(path)
    os.chmod(path, 0o755)


def relative(path: str) -> bytes:
    parts = path.split("/")
    if not path or any(part in ("", ".", "..") for part in parts):
        raise ValueError(path)
    return os.fsencode(path)


def main(argv: list[str]) -> int:
    try:
        cut = argv.index("--")
        mine, command = argv[:cut], argv[cut + 1:]
        commit, into, needs, paths = mine[0], None, [], []
        words = iter(mine[1:])
        for word in words:
            if word == "--into":
                into = os.fsencode(next(words))
            elif word == "--need":
                needs.append(relative(next(words)))
            else:
                paths.append(relative(word))
        if not command or not paths:
            raise ValueError("nothing to ask, or nothing to ask for")
    except (ValueError, IndexError, StopIteration):
        print(__doc__.split("\n\n")[1].strip(), file=sys.stderr)
        return 2
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        print("the version must be named by the 40 digits of a commit's SHA-1 name", file=sys.stderr)
        return 1

    objects, made = None, False
    try:
        objects = Objects(command)
        version = Version(objects, commit)
        if into is not None:
            make_directory(into)
            made = True
        for path in paths:
            mode, name = version.find(path)
            target = None
            if into is not None:
                target = into
                for part in path.split(b"/")[:-1]:
                    target = target + b"/" + part
                    if not os.path.isdir(target):
                        make_directory(target)
                target = target + b"/" + path.split(b"/")[-1]
            version.take(mode, name, path, target)
        for path in needs:
            version.find(path)
    except (Refused, OSError) as error:
        if made:
            shutil.rmtree(into, ignore_errors=True)
        if isinstance(error, Refused):
            print(error, file=sys.stderr)
        else:
            print(f"the version could not be written into {shown(into or b'')} ({type(error).__name__}: "
                  f"{error.strerror})", file=sys.stderr)
        return 1
    finally:
        if objects is not None:
            objects.close()
    print(f"{version.files} files in {version.directories} directories, and the hash of every object is the name "
          "the commit gives it")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
