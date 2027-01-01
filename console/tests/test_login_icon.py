
from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from tests.helpers import ORIGIN, Phone, run_admin
from zcb_console.__main__ import AUTH_ICON, login_module
from zcb_console.config import Config
from zcb_console.server import App


class LoginIcon(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="zcbc-")
        self.addCleanup(tmp.cleanup)
        directory = Path(tmp.name) / "instance"
        run_admin("init", "--dir", str(directory), "--public-origin", ORIGIN, "--phone-port", "0", "--bot-port", "0")
        config = Config.load(directory)
        self.app = App(config, lambda on_session_end: login_module(config, False, on_session_end))
        self.app.poll_interval = 0.01
        self.addCleanup(self.app.auth.close)
        self.addCleanup(self.app.stop)
        self.phone = Phone(self.app.start()[0])

    def test_every_page_of_the_login_module_names_an_icon_the_service_serves(self) -> None:
        for path in ("/auth/", "/auth", "/auth/enroll"):
            status, _, body = self.phone.request("GET", path)
            self.assertEqual(status, 200, path)
            self.assertEqual(re.findall(r'<link rel="icon" href="([^"]+)">', body.decode("utf-8")), [AUTH_ICON], path)
        self.assertTrue(AUTH_ICON.startswith("/static/"), "nginx passes /static/ and no other place for a file")
        status, headers, body = self.phone.request("GET", AUTH_ICON)
        self.assertEqual((status, headers["content-type"]), (200, "image/png"))
        self.assertTrue(body.startswith(b"\x89PNG"))
        self.assertEqual(self.phone.request("GET", "/favicon.ico")[0], 404)


if __name__ == "__main__":
    unittest.main()
