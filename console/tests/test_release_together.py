
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

from zcb_console import texts
from zcb_console.errors import Refused
from zcb_console.release import Release

FILES = Path(__file__).resolve().parents[2] / "deploy" / "console" / "release_files.py"
PYTHON = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable

OLD = "1a" * 20
NEW = "2b" * 20
OTHER = "3c" * 20


@unittest.skipUnless(FILES.is_file(), "root's side (deploy/console/release_files.py) is not in this tree")
class TheTwoHalves(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="zcb-release-together-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.var = root / "var"
        self.var.mkdir(mode=0o700)
        (self.var / "service").mkdir(mode=0o700)
        self.status = root / "opt" / "release.json"
        version = root / "opt" / "app" / "VERSION"
        version.parent.mkdir(parents=True)
        self.version = version
        self.install(OLD)
        self.output = root / "said"
        self.behind = 300.0
        self.service = Release(self.var / "service" / "release", version_path=version, status_path=self.status,
                               clock=time.time)


    def install(self, commit: str) -> None:
        self.version.write_text(commit + "\n", encoding="ascii")

    def ask(self, commit: str, previous: str | None = None, *, at: float | None = None) -> dict[str, Any]:
        self.behind -= 3
        moment = time.time() - self.behind if at is None else at
        self.service.clock = lambda: moment
        try:
            self.service.offer(commit, previous)
            self.assertEqual(self.service.ask(commit, 10, lambda: None), commit)
        finally:
            self.service.clock = time.time
        return json.loads((self.service.dir / "asked.json").read_text(encoding="ascii"))

    def root(self, *args: str, code: int = 0) -> subprocess.CompletedProcess[str]:
        done = subprocess.run([PYTHON, "-I", str(FILES), *args], capture_output=True, text=True, timeout=60,
                              cwd="/", env={"PATH": "/usr/bin:/bin"})
        self.assertEqual(done.returncode, code, (args, done.stdout, done.stderr))
        return done

    def take(self, *, code: int = 0) -> subprocess.CompletedProcess[str]:
        return self.root("begin", str(self.status), "--request", str(self.var),
                         str(self.var / "service" / "release" / "request.json"), str(os.getuid()), code=code)

    def end(self, state: str, *words: str, said: str = "") -> None:
        self.output.write_text(said, encoding="utf-8")
        self.root("end", str(self.status), state, *words, "--output", str(self.output))

    def view(self) -> dict[str, Any]:
        return self.service.view()

    def release(self) -> dict[str, Any]:
        return self.view()["release"]

    def ended(self, asked: dict[str, Any], state: str, went_back: bool | None, tail: str) -> None:
        found = self.release()
        self.assertEqual({key: found[key] for key in ("commit", "state", "asked_at", "went_back", "tail")},
                         {"commit": asked["commit"], "state": state, "asked_at": asked["asked_at"],
                          "went_back": went_back, "tail": tail})
        self.assertIsInstance(found["finished_at"], int)


    def test_a_request_done_then_another_that_fails_and_goes_back(self) -> None:
        asked = self.ask(NEW)
        self.assertEqual(self.release()["state"], "asked")
        self.assertEqual(self.take().stdout, NEW + "\n")
        self.assertFalse((self.service.dir / "request.json").exists())
        self.assertEqual(self.release(), {"commit": NEW, "state": "running", "asked_at": asked["asked_at"],
                                          "finished_at": None, "went_back": None, "tail": ""})
        self.assertEqual(self.refused(NEW), "IN_PROGRESS")
        self.install(NEW)
        self.end("done", "--old", OLD, said="新版本装好了\n")
        self.ended(asked, "done", None, "新版本装好了\n")
        self.assertEqual(self.view()["previous"], OLD)
        asked = self.ask(OLD, previous=OLD)
        self.assertEqual(self.take().stdout, OLD + "\n")
        self.assertEqual(self.release()["state"], "running")
        self.end("failed", "--went-back", "yes", said="第 3 步没装上")
        self.ended(asked, "failed", True, "第 3 步没装上")
        self.assertEqual(self.view()["previous"], OLD)
        asked = self.ask(OLD, previous=OLD)
        self.take()
        self.end("failed", "--went-back", "no", said="也没回去")
        self.ended(asked, "failed", False, "也没回去")

    def test_a_failure_with_the_same_version(self) -> None:
        asked = self.ask(NEW)
        self.take()
        self.end("failed", said="同一个版本，没装上")
        self.ended(asked, "failed", None, "同一个版本，没装上")

    def test_refused_requests(self) -> None:
        self.behind = 700.0
        asked = self.ask(NEW)
        self.take(code=4)
        self.ended(asked, "refused", None, "Refused: the request was asked more than 600 seconds ago.")
        self.behind = -90.0
        asked = self.ask(NEW)
        self.take(code=4)
        self.ended(asked, "refused", None, "Refused: the request's time of asking was more than 60 seconds ahead "
                                           "of this machine's clock.")
        self.behind = 200.0
        taken = self.ask(NEW)
        kept = (self.service.dir / "request.json").read_bytes()
        self.take()
        self.end("failed", said="")
        before = self.status.read_bytes()
        (self.service.dir / "request.json").write_bytes(kept)
        self.take(code=4)
        self.assertEqual(self.status.read_bytes(), before)
        self.ended(taken, "failed", None, "")
        self.assertFalse((self.service.dir / "request.json").exists())

    def test_a_request_asked_before_the_last_one_is_taken(self) -> None:
        self.behind = 100.0
        self.ask(NEW)
        self.take()
        self.end("failed", said="")
        self.behind = 400.0
        asked = self.ask(NEW)
        self.assertEqual(self.take().stdout, NEW + "\n")
        self.assertEqual((self.release()["state"], self.release()["asked_at"]), ("running", asked["asked_at"]))

    def test_a_run_that_died_is_failed(self) -> None:
        asked = self.ask(NEW)
        self.take()
        self.assertEqual(self.release()["state"], "running")
        self.root("stale", str(self.status))
        found = self.release()
        self.assertEqual((found["state"], found["went_back"]), ("failed", None))
        self.assertIn("ended without saying how", found["tail"])
        self.assertNotEqual(found["tail"], texts.RELEASE_RUN_LOST)
        self.ended(asked, "failed", None, found["tail"])

    def test_a_terminal_run_in_between(self) -> None:
        asked = self.ask(NEW)
        self.take()
        self.install(NEW)
        self.end("done", "--old", OLD, said="装好了")
        self.ended(asked, "done", None, "装好了")
        self.root("begin", str(self.status), "--commit", OTHER)
        self.assertEqual(self.release(), {"commit": OTHER, "state": "running", "asked_at": None, "finished_at": None,
                                          "went_back": None, "tail": ""})
        self.service.offer(OLD)
        self.assertEqual(self.refused(OLD), "IN_PROGRESS")
        self.install(OTHER)
        self.end("done", "--old", NEW, said="终端装的")
        self.assertEqual(json.loads((self.service.dir / "asked.json").read_text(encoding="ascii"))["run"], 1)
        self.assertEqual(json.loads(self.status.read_text(encoding="utf-8"))["run"], 2)
        self.assertIsNone(self.release())
        self.assertEqual(self.view()["previous"], NEW)
        self.service.clock = lambda: time.time() + 2 * 600
        self.assertIsNone(self.release())
        self.service.clock = time.time
        asked = self.ask(NEW, previous=NEW)
        self.assertEqual(self.take().stdout, NEW + "\n")
        self.assertEqual(self.release()["state"], "running")

    def test_a_terminal_run_before_the_service_looked(self) -> None:
        self.ask(NEW)
        self.take()
        self.end("failed", "--went-back", "yes", said="第 4 步没装上")
        self.root("begin", str(self.status), "--commit", OTHER)
        self.install(OTHER)
        self.end("done", "--old", OLD, said="终端装的")
        self.assertIsNone(self.release())
        self.assertFalse((self.service.dir / "asked.json").exists())
        self.service.clock = lambda: time.time() + 2 * 600
        self.assertIsNone(self.release())
        self.assertFalse((self.service.dir / "asked.json").exists())
        self.service.clock = time.time

    def refused(self, commit: str) -> str:
        try:
            self.service.ask(commit, 10, lambda: None)
        except Refused as refused:
            return refused.code
        self.fail("not refused")


if __name__ == "__main__":
    unittest.main()
