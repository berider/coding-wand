import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SKILL = Path(__file__).resolve().parent.parent
PLACES = {"claude": ".claude/skills", "codex": ".agents/skills", "agy": ".gemini/config/skills"}


@unittest.skipUnless(os.name == "posix", "Linux and macOS")
@unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "install.py refuses to run as root")
class InstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="brothers-install-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        stub = self.root / "bin" / "stub"
        stub.parent.mkdir()
        stub.write_text("#!/bin/sh\nexit 1\n")
        stub.chmod(0o700)
        self.env = {"HOME": str(self.home), "PATH": str(self.root / "empty"), "PYTHONDONTWRITEBYTECODE": "1",
                    **{f"BROTHERS_{key.upper()}_BIN": str(stub) for key in PLACES}}

    def run_it(self, *args):
        done = subprocess.run([sys.executable, str(SKILL / "install.py"), *args], env=self.env, cwd=self.root,
                              capture_output=True, text=True, timeout=60)
        self.assertNotIn("Traceback", done.stderr)
        return done

    def place(self, key):
        return self.home / PLACES[key] / "brothers"

    def test_links_all_three_says_where_and_what_is_missing(self):
        done = self.run_it()
        for key in PLACES:
            self.assertEqual(self.place(key).resolve(), SKILL)
            self.assertIn(f"{key}: linked at {self.place(key)}", done.stdout)
        self.assertEqual(done.returncode, 1)
        for name, command in (("Claude Code", "claude auth login"), ("Codex", "codex login"), ("Antigravity", "agy login")):
            self.assertRegex(done.stdout, rf"{name} is left out: it is installed, but .*`{command}`")
        self.assertNotIn("sudo", done.stdout)
        self.assertEqual(self.run_it().stdout.count("linked at"), 3)

    def test_a_cli_that_is_not_there_stops_nothing(self):
        for key in PLACES:
            del self.env[f"BROTHERS_{key.upper()}_BIN"]
        done = self.run_it()
        self.assertEqual(done.stdout.count("linked at"), 3)
        self.assertEqual(done.stdout.count("is left out: it is not installed"), 3, done.stdout)

    def test_a_copy_holds_what_a_host_needs_and_is_renewed(self):
        self.run_it("--copy")
        for key in PLACES:
            place = self.place(key)
            self.assertFalse(place.is_symlink())
            for name in ("SKILL.md", "members.json", "scripts/panel.py", "scripts/panel_runtime.py"):
                self.assertEqual((place / name).read_bytes(), (SKILL / name).read_bytes())
            (place / "SKILL.md").write_text("old")
        self.run_it("--copy")
        self.assertNotEqual((self.place("agy") / "SKILL.md").read_text(), "old")
        self.run_it()
        self.assertTrue(self.place("claude").is_symlink())

    def test_nothing_of_somebody_elses_is_overwritten_or_removed(self):
        other = self.place("codex")
        other.mkdir(parents=True)
        (other / "SKILL.md").write_text("theirs")
        elsewhere = self.place("agy")
        elsewhere.parent.mkdir(parents=True)
        elsewhere.symlink_to(self.root / "gone")
        for args in ((), ("--copy",)):
            done = self.run_it(*args)
            self.assertNotEqual(done.returncode, 0)
            self.assertIn("Nothing was changed", done.stderr)
            self.assertIn(str(other), done.stderr)
            self.assertIn(str(elsewhere), done.stderr)
            self.assertFalse(os.path.lexists(self.place("claude")))
        self.assertEqual(self.run_it("--remove").stdout.count("left alone"), 2)
        self.assertEqual((other / "SKILL.md").read_text(), "theirs")
        self.assertTrue(elsewhere.is_symlink())

    def test_the_checkout_itself_is_never_taken_for_an_installed_copy(self):
        (self.home / ".claude").mkdir()
        (self.home / ".claude/skills").symlink_to(SKILL.parent)
        for args in ((), ("--copy",), ("--remove",)):
            self.run_it(*args)
            self.assertTrue((SKILL / "SKILL.md").is_file())

    def test_remove_takes_links_and_copies_away(self):
        for args in ((), ("--copy",)):
            self.run_it(*args)
            self.assertEqual(self.run_it("--remove").returncode, 0)
            self.assertFalse(any(os.path.lexists(self.place(key)) for key in PLACES))
        self.assertTrue((SKILL / "scripts/panel.py").is_file())
        self.assertEqual(self.run_it("--remove").stdout.count("nothing at"), 3)

    def test_another_directory_can_be_named(self):
        done = self.run_it("--codex-dir", str(self.root / "elsewhere"))
        self.assertIn(f"codex: linked at {self.root / 'elsewhere' / 'brothers'}", done.stdout)
        self.assertFalse(os.path.lexists(self.place("codex")))


if __name__ == "__main__":
    unittest.main()
