
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

DEPLOY = Path(__file__).resolve().parent.parent / "deploy"
BASH = shutil.which("bash")
NEW = "coding-wand"


@unittest.skipIf(BASH is None or os.name == "nt", "a bash script for Linux")
class LinuxInstall(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="zcb-linux-install."))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.home, self.units, self.repo = (self.root / name for name in ("home", "units", "repo"))
        for directory in (self.home, self.units, self.repo / "deploy", self.repo / ".venv" / "bin", self.root / "stubs"):
            directory.mkdir(parents=True)
        text = (DEPLOY / "install.sh").read_text(encoding="utf-8")
        for here, there in (("$EUID -ne 0", "0 -ne 0"), ("UNIT_DIR=/etc/systemd/system\n", f"UNIT_DIR={self.units}\n")):
            self.assertEqual(text.count(here), 1, here)
            text = text.replace(here, there)
        (self.repo / "deploy" / "install.sh").write_text(text, encoding="utf-8")
        shutil.copy(DEPLOY / "coding-wand.service", self.repo / "deploy")
        note = f'echo "${{0##*/}} $*" >> "{self.root}/calls"\n'
        for path, body in ((self.root / "stubs" / "getent", f'echo "made-up:x:1234:1234::{self.home}:/bin/bash"\n'),
                           (self.root / "stubs" / "id", "echo made-up\n"),
                           (self.root / "stubs" / "runuser", 'shift 3\nexec "$@"\n'),
                           (self.root / "stubs" / "systemctl", note), (self.root / "stubs" / "sleep", ""),
                           (self.repo / ".venv" / "bin" / "python", note)):
            path.write_text("#!/bin/bash\n" + body, encoding="utf-8")
            path.chmod(0o755)

    def settings(self, name: str, text: str = "WAND_WORKSPACE_ROOTS=/srv/made-up\n") -> Path:
        path = self.home / ".config" / name / "config.env"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def install(self) -> subprocess.CompletedProcess[str]:
        (self.root / "calls").unlink(missing_ok=True)
        return subprocess.run([BASH, str(self.repo / "deploy" / "install.sh"), "--user", "made-up"], capture_output=True, text=True,
                              env={"PATH": f"{self.root}/stubs:/usr/bin:/bin"}, timeout=60, stdin=subprocess.DEVNULL, check=False)

    def called(self) -> list[str]:
        calls = self.root / "calls"
        return calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []

    def installed(self, unit: str, config: Path) -> str:
        self.assertEqual([path.name for path in self.units.iterdir()], [f"{unit}.service"])
        calls = self.called()
        self.assertEqual(calls[0], f"python -m coding_wand --env-file {config} check")
        self.assertEqual(calls[1:4], ["systemctl daemon-reload", f"systemctl enable --now {unit}.service", f"systemctl restart {unit}.service"])
        text = (self.units / f"{unit}.service").read_text(encoding="utf-8")
        self.assertIn(f"\nExecStart={self.repo}/.venv/bin/python -m coding_wand --env-file {config} listen\n", text)
        self.assertNotRegex(text, r"@[A-Z]+@")
        self.assertIn(f"journalctl -u {unit}.service -f", text)
        return text

    def test_a_new_machine_and_a_second_run(self) -> None:
        config = self.settings(NEW)
        for _ in range(2):
            done = self.install()
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn(" -/srv/made-up\n", self.installed(NEW, config))


    def test_the_roots_line_under_either_name_and_the_new_one_first(self) -> None:
        for text, root in (("ZCB_WORKSPACE_ROOTS=/srv/old\n", "/srv/old"), ("WAND_WORKSPACE_ROOTS=/srv/new\n", "/srv/new"),
                           ("WAND_WORKSPACE_ROOTS=/srv/new\nZCB_WORKSPACE_ROOTS=/srv/old\n", "/srv/new")):
            with self.subTest(text):
                config = self.settings(NEW, text)
                self.assertEqual(self.install().returncode, 0)
                (paths,) = [line for line in self.installed(NEW, config).splitlines() if line.startswith("ReadWritePaths=")]
                self.assertEqual([word for word in paths.split() if word.startswith("-/srv")], [f"-{root}"])


if __name__ == "__main__":
    unittest.main()
