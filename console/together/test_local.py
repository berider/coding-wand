
from __future__ import annotations

import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from together.harness import PATIENCE, Authenticator, Browser
from together.pair import CONSOLE, Pair, tail

LOCAL = CONSOLE / "together" / "local.py"


class Local(unittest.TestCase):
    def start(self, directory: Path, *extra: str) -> tuple[subprocess.Popen, str]:
        out = directory.parent / f"local-{time.monotonic_ns()}.out"
        env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
        with open(out, "wb") as handle:
            process = subprocess.Popen([sys.executable, str(LOCAL), str(directory), "--fake-cli", *extra], env=env,
                                       stdin=subprocess.DEVNULL, stdout=handle, stderr=subprocess.STDOUT)
        self.addCleanup(self.end, process, signal.SIGKILL)
        deadline = time.monotonic() + PATIENCE
        while "Running." not in tail(out, 100000):
            if process.poll() is not None or time.monotonic() > deadline:
                self.fail(f"local.py did not come up:\n{tail(out, 6000)}")
            time.sleep(0.1)
        return process, tail(out, 100000)

    @staticmethod
    def end(process: subprocess.Popen, how: int) -> int | None:
        if process.poll() is None:
            process.send_signal(how)
        try:
            return process.wait(timeout=60)
        except subprocess.TimeoutExpired:
            return None

    @staticmethod
    def listening(port: int) -> bool:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
        except OSError:
            return False
        return True

    def test_start_use_stop_and_start_again(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="zcbl-")
        self.addCleanup(tmp.cleanup)
        directory = Path(tmp.name) / "trial"
        process, printed = self.start(directory, "--name", "ada")

        secret = re.search(r"secret=([A-Z2-7]+)", printed).group(1)
        link = re.search(r"^\s+(http://127\.0\.0\.1:\d+/auth/enroll#\S+)$", printed, re.MULTILINE).group(1)
        pair = Pair(directory, fake_cli=True)
        pair.setup()
        self.assertIn(f"The console is at {pair.origin}/", printed)
        self.assertEqual((pair.language, pair.bot_settings()["WAND_DEFAULT_LANGUAGE"]), ("zh", "zh"))
        browser = Browser(pair)
        codes = Authenticator(secret)
        status, answer = browser.enrol(link, codes.code())
        self.assertEqual(status, 200, f"{answer}\n{printed}\n{pair.logs()}")
        self.assertEqual(browser.get("/c/me")["user"], {"id": 1, "name": "ada", "role": "owner"})
        root = browser.get("/c/choices")["workspace_roots"]
        self.assertEqual(root, [str(directory.resolve() / "work")])
        cid = browser.new(root[0], "claude")["id"]
        sent = browser.send(cid, "本地试一条")
        deadline = time.monotonic() + PATIENCE
        while not any(m["from"] == "bot" and "完成：本地试一条" in m["content"] for m in browser.messages(cid)):
            self.assertLess(time.monotonic(), deadline, f"no answer to message {sent}\n{pair.logs()}")
            time.sleep(0.2)

        self.assertEqual(self.end(process, signal.SIGINT), 0)
        self.assertFalse(self.listening(pair.phone_port) or self.listening(pair.bot_port))
        leftover = subprocess.run(["pgrep", "-f", str(directory)], capture_output=True, text=True).stdout.split()
        self.assertEqual(leftover, [], "processes of the trial are still running")

        process, printed = self.start(directory)
        self.assertNotIn("secret=", printed)
        self.assertIn(f"The console is at {pair.origin}/", printed)
        self.assertIn("To enrol a browser as ada", printed)
        self.assertEqual([c["id"] for c in browser.get("/c/conversations")["conversations"]], [cid])
        browser.send(cid, "重启以后再来一条")
        deadline = time.monotonic() + PATIENCE
        while not any(m["from"] == "bot" and "完成：重启以后再来一条" in m["content"] for m in browser.messages(cid)):
            self.assertLess(time.monotonic(), deadline, f"no answer after the second start\n{pair.logs()}")
            time.sleep(0.2)
        self.assertEqual(len(browser.get(f"/c/history?conversation={cid}")["turns"]), 2)
        self.assertEqual(self.end(process, signal.SIGTERM), 0)
        self.assertFalse(self.listening(pair.phone_port) or self.listening(pair.bot_port))
