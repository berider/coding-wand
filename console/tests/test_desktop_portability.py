
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import ORIGIN, Instance, run_admin
from zcb_console import __main__ as admin_module
from zcb_console import buttons
from zcb_console.store import Store

STAND_IN_BINARY = 0o100000


class _Without:

    def __init__(self, *, absent: tuple[str, ...] = (), added: dict[str, int] | None = None) -> None:
        self.absent, self.added = absent, added or {}

    def __enter__(self) -> None:
        self.saved = {name: getattr(os, name) for name in (*self.absent, *self.added) if hasattr(os, name)}
        for name in self.absent:
            if hasattr(os, name):
                delattr(os, name)
        for name, value in self.added.items():
            setattr(os, name, value)

    def __exit__(self, *_: object) -> None:
        for name in (*self.absent, *self.added):
            if hasattr(os, name):
                delattr(os, name)
        for name, value in self.saved.items():
            setattr(os, name, value)


class RecordedOpens:

    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []
        self.real = os.open

    def __call__(self, path, flags, *args, **kwargs):
        self.calls.append((str(path), flags))
        return self.real(path, flags & ~STAND_IN_BINARY, *args, **kwargs)


class DownloadWithoutNoFollow(unittest.TestCase):

    def setUp(self) -> None:
        self.instance = Instance()
        self.addCleanup(self.instance.close)
        self.ming = self.instance.person("小明", 1, role="owner")

    def test_a_download_works_without_the_constant_and_asks_for_binary(self) -> None:
        data = bytes(range(256)) * 4
        status, up = self.ming.upload("p.png", data)
        self.assertEqual(status, 200, up)
        opens = RecordedOpens()
        with _Without(absent=("O_NOFOLLOW",), added={"O_BINARY": STAND_IN_BINARY}), mock.patch.object(os, "open", opens):
            status, _, body = self.ming.request("GET", up["url"])
        self.assertEqual((status, body), (200, data))
        stored = str(self.instance.app.uploads.file_path(self.instance.app.store.upload(up["id"])["path_id"]))
        self.assertTrue(any(path == stored and flags & STAND_IN_BINARY for path, flags in opens.calls), opens.calls)

    def test_a_link_in_place_of_the_file_is_still_refused(self) -> None:
        _, up = self.ming.upload("n.txt", b"n")
        stored = self.instance.app.uploads.file_path(self.instance.app.store.upload(up["id"])["path_id"])
        outside = self.instance.root / "outside.txt"
        outside.write_text("never")
        stored.unlink()
        try:
            stored.symlink_to(outside)
        except OSError as exc:
            self.skipTest(f"no symbolic link here: {exc}")
        with _Without(absent=("O_NOFOLLOW",)):
            status, _, body = self.ming.request("GET", up["url"])
        self.assertEqual(status, 404)
        self.assertNotIn(b"never", body)


class BinaryWrites(unittest.TestCase):

    def test_an_upload_part_is_appended_in_binary(self) -> None:
        instance = Instance()
        self.addCleanup(instance.close)
        ming = instance.person("小明", 1, role="owner")
        data = b"a\nb\r\nc" * 100
        status, started = ming.json("POST", "/c/upload/start", {"name": "x.bin", "size": len(data)})
        self.assertEqual(status, 200, started)
        opens = RecordedOpens()
        with _Without(added={"O_BINARY": STAND_IN_BINARY}), mock.patch.object(os, "open", opens):
            status, done = ming.json("PUT", f"/c/upload/part?id={started['id']}&offset=0", raw=data,
                                     headers={"Content-Type": "application/octet-stream"})
        self.assertEqual(status, 200, done)
        appends = [flags for _, flags in opens.calls if flags & os.O_APPEND]
        self.assertTrue(appends and all(flags & STAND_IN_BINARY for flags in appends), opens.calls)
        self.assertEqual(ming.request("GET", done["url"])[2], data)

    def test_the_keyfiles_are_written_in_binary_with_plain_line_ends(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "instance"
            opens = RecordedOpens()
            with _Without(added={"O_BINARY": STAND_IN_BINARY}), mock.patch.object(os, "open", opens):
                run_admin("init", "--dir", str(directory), "--public-origin", ORIGIN)
                run_admin("add-machine", "--dir", str(directory), "公司", "--keyfile", str(Path(tmp) / "w"))
            written = [(path, flags) for path, flags in opens.calls if flags & os.O_CREAT]
            names = {Path(path).name for path, _ in written}
            self.assertTrue({"keyfile", "w"} <= names, written)
            self.assertTrue(all(flags & STAND_IN_BINARY for path, flags in written
                                if Path(path).name in ("keyfile", "w")), written)
            self.assertNotIn(b"\r", (directory / "keyfile").read_bytes())


class WindowsMachineOne(unittest.TestCase):

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = str(Path(self.tmp.name) / "instance")

    def paths_of_machine_one(self) -> str:
        store = Store(Path(self.dir) / "console.sqlite3")
        try:
            return store.machine(1)["paths"]
        finally:
            store.close()

    def test_this_systems_paths(self) -> None:
        with mock.patch.object(os, "name", "nt"):
            self.assertEqual(admin_module.own_paths(), "windows")
        with mock.patch.object(os, "name", "posix"):
            self.assertEqual(admin_module.own_paths(), "posix")

    def test_init_on_windows_makes_machine_one_windows(self) -> None:
        with mock.patch.object(admin_module, "own_paths", lambda: "windows"):
            run_admin("init", "--dir", self.dir, "--public-origin", ORIGIN)
        self.assertEqual(self.paths_of_machine_one(), "windows")

    def test_init_here_keeps_posix_and_the_word_says_it(self) -> None:
        run_admin("init", "--dir", self.dir, "--public-origin", ORIGIN)
        self.assertEqual(self.paths_of_machine_one(), "posix")
        other = str(Path(self.tmp.name) / "other")
        run_admin("init", "--dir", other, "--public-origin", ORIGIN, "--paths", "windows")
        store = Store(Path(other) / "console.sqlite3")
        self.addCleanup(store.close)
        self.assertEqual(store.machine(1)["paths"], "windows")

    def test_add_person_takes_a_drive_path_on_machine_one(self) -> None:
        run_admin("init", "--dir", self.dir, "--public-origin", ORIGIN, "--paths", "windows")
        said = run_admin("add-person", "--dir", self.dir, "--auth-user", "1", "--name", "Ada",
                         "--root", "C:/Code/proj/", "--root", "D:\\notes")
        self.assertIn("roots C:\\Code\\proj, D:\\notes", said)
        with self.assertRaises(AssertionError):
            run_admin("add-person", "--dir", self.dir, "--auth-user", "1", "--name", "Ada", "--root", "/srv/work")


class WindowsMachineOneOverTheWire(unittest.TestCase):

    def test_new_on_a_windows_machine_one(self) -> None:
        instance = Instance()
        self.addCleanup(instance.close)
        instance.app.store.set_machine_paths(1, "windows")
        ada = instance.person("Ada", 1, role="owner", roots=("C:\\Code",))
        status, data = ada.json("POST", "/c/new", {"backend": "claude", "cwd": "c:/code/app"})
        self.assertEqual(status, 200, data)
        self.assertEqual(data["conversation"]["cwd"], "c:\\code\\app")
        self.assertEqual(ada.json("POST", "/c/new", {"backend": "claude", "cwd": "/srv/work"})[0], 400)


class ReplacingAnOpenFile(unittest.TestCase):

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.source, self.target = Path(self.tmp.name) / "new", Path(self.tmp.name) / "buttons.json"
        self.source.write_text("new")
        self.target.write_text("old")
        self.pauses: list[float] = []

    def refusing(self, times: int):
        real, left = os.replace, [times]

        def replace(src, dst):
            if left[0]:
                left[0] -= 1
                raise PermissionError(13, "The process cannot access the file")
            return real(src, dst)
        return mock.patch.object(os, "replace", replace)

    def test_refused_for_a_moment(self) -> None:
        with self.refusing(3):
            buttons.put_in_place(self.source, self.target, sleep=self.pauses.append)
        self.assertEqual((self.target.read_text(), len(self.pauses)), ("new", 3))

    def test_refused_for_good(self) -> None:
        with self.refusing(100), self.assertRaises(PermissionError):
            buttons.put_in_place(self.source, self.target, tries=5, sleep=self.pauses.append)
        self.assertEqual((self.target.read_text(), len(self.pauses)), ("old", 4))


if __name__ == "__main__":
    unittest.main()
