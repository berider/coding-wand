from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from coding_wand import send_spool


def setUpModule() -> None:
    saved = os.environ.pop("ZCB_LANGUAGE", None)
    if saved is not None:
        unittest.addModuleCleanup(os.environ.__setitem__, "ZCB_LANGUAGE", saved)


class SendSpoolTests(unittest.TestCase):
    def setUp(self) -> None:
        names = (send_spool.SEND_ENV, send_spool.ROOTS_ENV, send_spool.MAX_ENV)
        saved = {name: os.environ.pop(name) for name in names if name in os.environ}
        self.addCleanup(os.environ.update, saved)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        self.spool = self.tmp / "send" / "session-1"
        self.work = self.tmp / "work"
        self.work.mkdir()
        self.env = {**os.environ, send_spool.SEND_ENV: str(self.spool)}

    def run_main(self, *args: str) -> int:
        saved = os.environ.get(send_spool.SEND_ENV)
        os.environ[send_spool.SEND_ENV] = str(self.spool)
        try:
            return send_spool.main(list(args))
        finally:
            if saved is None:
                os.environ.pop(send_spool.SEND_ENV, None)
            else:
                os.environ[send_spool.SEND_ENV] = saved

    def test_a_snapshot_then_a_manifest_by_rename(self) -> None:
        clip = self.work / "clip.mp4"
        clip.write_bytes(b"v1")
        self.assertEqual(self.run_main(str(clip), "--note", "月度报告定稿"), 0)
        (manifest,) = send_spool.ready(self.spool.parent)
        data = send_spool.load(manifest)
        self.assertEqual(data["note"], "月度报告定稿")
        (item,) = data["files"]
        self.assertEqual((item["name"], item["source"], item["size"]), ("clip.mp4", os.path.realpath(clip), 2))
        clip.write_bytes(b"v2, changed after it was handed over")
        self.assertEqual(Path(item["snapshot"]).read_bytes(), b"v1")
        self.assertEqual(list(self.spool.glob("*.tmp")), [])

    def test_note_without_quotes_same_named_files_limits_and_pruning(self) -> None:
        (self.work / "d1").mkdir()
        (self.work / "d2").mkdir()
        (self.work / "d1" / "x.png").write_bytes(b"A")
        (self.work / "d2" / "1-x.png").write_bytes(b"B")
        (self.work / "x.png").write_bytes(b"C")
        args = [str(self.work / "d1" / "x.png"), str(self.work / "d2" / "1-x.png"), str(self.work / "x.png")]
        self.assertEqual(self.run_main(*args, "--note", "周报", "附图三张"), 0)
        (manifest,) = send_spool.ready(self.spool.parent)
        data = send_spool.load(manifest)
        self.assertEqual(data["note"], "周报 附图三张")
        self.assertEqual([Path(item["snapshot"]).read_bytes() for item in data["files"]], [b"A", b"B", b"C"])
        os.environ[send_spool.ROOTS_ENV] = str(self.work / "d1")
        os.environ[send_spool.MAX_ENV] = "1"
        try:
            self.assertEqual(self.run_main(str(self.work / "x.png")), 1)
            (self.work / "d1" / "big.bin").write_bytes(b"12")
            self.assertEqual(self.run_main(str(self.work / "d1" / "big.bin")), 1)
        finally:
            os.environ.pop(send_spool.ROOTS_ENV)
            os.environ.pop(send_spool.MAX_ENV)
        self.assertEqual(len(send_spool.ready(self.spool.parent)), 1)
        (self.spool / "20000101-000000-1-1").mkdir()
        (self.spool / "20000101-000000-1-1.tmp").write_text("{}")
        self.assertEqual(send_spool.prune(self.spool.parent, 3, now=time.time() + 4 * 86400), 2)
        self.assertEqual(len(send_spool.ready(self.spool.parent)), 1)

    def test_refusals(self) -> None:
        self.assertEqual(self.run_main(str(self.work / "nope.mp4")), 1)
        self.assertEqual(send_spool.ready(self.spool.parent), [])
        saved = os.environ.pop(send_spool.SEND_ENV, None)
        try:
            self.assertEqual(send_spool.main([str(self.work)]), 2)
        finally:
            if saved is not None:
                os.environ[send_spool.SEND_ENV] = saved

    def test_queued_manifests_name_what_was_sent(self) -> None:
        a = self.work / "a.png"
        a.write_bytes(b"png")
        before = time.time() - 1
        self.run_main(str(a))
        (manifest,) = send_spool.ready(self.spool.parent)
        send_spool.mark(manifest, send_spool.QUEUED)
        self.assertEqual(send_spool.ready(self.spool.parent), [])
        self.assertEqual(send_spool.sent_since(self.spool, before), {send_spool.fingerprint(a)})
        self.assertEqual(send_spool.sent_since(self.spool, time.time() + 60), set())
        a.write_bytes(b"png, edited")
        self.assertNotIn(send_spool.fingerprint(a), send_spool.sent_since(self.spool, before))
        self.assertEqual(send_spool.prune(self.spool.parent, 3), 0)
        self.assertEqual(send_spool.prune(self.spool.parent, 3, now=time.time() + 4 * 86400), 1)
        self.assertEqual(list(self.spool.iterdir()), [])

    def test_prune_does_not_follow_a_link_in_a_session_directorys_place(self) -> None:
        outside = self.tmp / "elsewhere"
        outside.mkdir()
        (outside / "notes.txt").write_text("made-up notes")
        (outside / "old-folder").mkdir()
        (outside / "old-folder" / "kept.txt").write_text("made-up")
        self.spool.mkdir(parents=True)
        (self.spool / "leftover.tmp").write_text("cut short")
        (self.spool.parent / "session-2").symlink_to(outside, target_is_directory=True)
        later = time.time() + 4 * 86400
        self.assertEqual(send_spool.prune(self.spool.parent, 3, now=later), 1)
        self.assertEqual(list(self.spool.iterdir()), [])
        self.assertEqual(sorted(p.name for p in outside.iterdir()), ["notes.txt", "old-folder"])
        self.assertTrue((outside / "old-folder" / "kept.txt").exists())
        self.assertTrue((self.spool.parent / "session-2").is_symlink())

    def test_prune_skips_a_session_directory_that_went_away_and_prunes_the_rest(self) -> None:
        self.spool.mkdir(parents=True)
        (self.spool / "leftover.tmp").write_text("cut short")
        gone = self.spool.parent / "session-0"
        real = send_spool.spool.folders
        self.addCleanup(setattr, send_spool.spool, "folders", real)
        send_spool.spool.folders = lambda root: [gone, *real(root)]
        self.assertEqual(send_spool.prune(self.spool.parent, 3, now=time.time() + 4 * 86400), 1)
        self.assertEqual(list(self.spool.iterdir()), [])

    def test_a_manifest_is_read_only_from_a_regular_file_in_a_real_session_directory(self) -> None:
        import threading
        self.spool.mkdir(parents=True)
        outside = self.tmp / "outside.json"
        outside.write_text(json.dumps({"files": [], "note": "别人的文件"}), encoding="utf-8")
        fifo = self.spool / f"a{send_spool.READY}"
        os.mkfifo(fifo)
        outcome: list = []

        def load() -> None:
            try:
                outcome.append(send_spool.load(fifo))
            except ValueError as exc:
                outcome.append(exc)
        thread = threading.Thread(target=load, daemon=True)
        thread.start()
        thread.join(5)
        self.assertFalse(thread.is_alive(), "the Bot waits on a FIFO")
        self.assertIsInstance(outcome[0], ValueError)
        link = self.spool / f"b{send_spool.READY}"
        link.symlink_to(outside)
        folder = self.spool / f"c{send_spool.READY}"
        folder.mkdir()
        listed = self.spool / f"d{send_spool.READY}"
        listed.write_text("[1, 2]", encoding="utf-8")
        big = self.spool / f"e{send_spool.READY}"
        big.write_text(json.dumps({"note": "x" * send_spool.MANIFEST_MAX_BYTES}), encoding="utf-8")
        for bad in (link, folder, listed, big):
            with self.assertRaises(ValueError, msg=bad.name):
                send_spool.load(bad)
        for index, content in enumerate(("[1]", json.dumps({"created": "soon"}), json.dumps({"created": 9e9, "files": [{"source": "/x"}]}),
                                         json.dumps({"created": 9e9, "files": [5]}))):
            (self.spool / f"q{index}{send_spool.QUEUED}").write_text(content, encoding="utf-8")
        os.mkfifo(self.spool / f"q9{send_spool.QUEUED}")
        self.assertEqual(send_spool.sent_since(self.spool, 0.0), set())
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / f"notes{send_spool.READY}").write_text("{}", encoding="utf-8")
        (self.spool.parent / "session-linked").symlink_to(elsewhere, target_is_directory=True)
        self.assertEqual(sorted(path.name for path in send_spool.ready(self.spool.parent)), [f"{name}{send_spool.READY}" for name in "abcde"])
        self.assertEqual(send_spool.ready(self.tmp / "no-such-root"), [])

    def test_the_wrapper_runs_the_command(self) -> None:
        wrapper = send_spool.install(self.tmp / "bin")
        self.assertTrue(os.access(wrapper, os.X_OK))
        note = self.work / "说明.txt"
        note.write_text("x")
        done = subprocess.run([str(wrapper), str(note)], env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("已交给 Bot：说明.txt", done.stdout)
        self.assertEqual(len(send_spool.ready(self.spool.parent)), 1)


if __name__ == "__main__":
    unittest.main()
