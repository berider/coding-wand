
from __future__ import annotations

import contextlib
import http.client
import io
import json
import os
import socket
import ssl
import stat
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from tests.test_desktop_program import Base, desktop, run

tailnet = desktop.tailnet

NAME = "hazel-pc.tail0f0f.ts.net"
WIN = r"C:\Program Files\Tailscale\tailscale.exe"
FAKE = """#!{python}
import json, os, sys, time
here = {here!r}
with open(os.path.join(here, "asked"), "a") as out:
    out.write(json.dumps([sys.argv[1:], os.environ.get("TAILSCALE_BE_CLI")]) + "\\n")
name = "serve" if sys.argv[1] == "serve" else "status"
answer = json.load(open(os.path.join(here, name)))
time.sleep(answer.get("sleep", 0))
sys.stdout.write(answer.get("out", ""))
sys.stderr.write(answer.get("err", ""))
sys.exit(answer.get("code", 0))
"""


def days(number: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=number)).strftime("%Y-%m-%dT%H:%M:%SZ")


def status(backend: str = "Running", name: str = NAME, **more: object) -> dict:
    own = {"HostName": name.split(".")[0], "DNSName": f"{name}." if name else "", "Online": True}
    own.update({key: value for key, value in more.items() if key in ("KeyExpiry", "Expired")})
    return {"Version": "1.102.3", "BackendState": backend, "Self": own, "CertDomains": more.get("certs", [name]),
            "CurrentTailnet": {"Name": "made up", "MagicDNSSuffix": "tail0f0f.ts.net",
                               "MagicDNSEnabled": more.get("magic", True)}}


def serving(ports: dict[int, str], *, funnel: tuple[int, ...] = (), name: str = NAME) -> dict:
    return {"TCP": {str(port): {"HTTPS": True} for port in ports},
            "Web": {f"{name}:{port}": {"Handlers": {"/": {"Proxy": target}}} for port, target in ports.items()},
            **({"AllowFunnel": {f"{name}:{port}": True for port in funnel}} if funnel else {})}


OURS, OTHER = "http://127.0.0.1:8390", "http://127.0.0.1:8080"


class WithTailscale(Base):
    system = "linux"

    def setUp(self) -> None:
        super().setUp()
        if os.name == "nt":
            self.skipTest("the stand-in is a script with a #! line")
        self.fake = self.root / "fake"
        self.fake.mkdir()
        path = self.fake / "tailscale"
        path.write_text(FAKE.format(python=sys.executable, here=str(self.fake)))
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        self.there(self.system)
        self.answers(status(), {})
        for name, value in (("ask", lambda origin: self.asked_page.append(origin) or "answers"),
                            ("proxy_in_the_way", lambda origin: False)):
            patch = mock.patch.object(tailnet, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.asked_page: list[str] = []

    def there(self, system: str) -> None:
        real = {"win32": lambda: FIND(system="win32", env={"ProgramFiles": r"C:\Program Files"},
                                      which=lambda name: WIN, is_file=lambda path: path == WIN),
                "darwin": lambda: FIND(system="darwin", which=lambda name: None,
                                       is_file=lambda path: path == tailnet.MAC_APP),
                "linux": lambda: FIND(system="linux", which=lambda name: "/usr/bin/tailscale")}[system]()
        program = tailnet.Program(str(self.fake / "tailscale"), real.typed, real.system, real.sudo)
        patch = mock.patch.object(tailnet, "find", lambda: program)
        patch.start()
        self.addCleanup(patch.stop)

    def answers(self, own: object = None, serve: object = None) -> None:
        for name, value in (("status", own), ("serve", serve)):
            if value is not None:
                self.raw(name, out=json.dumps(value))

    def raw(self, name: str, **answer: object) -> None:
        (self.fake / name).write_text(json.dumps(answer))

    def commands(self) -> list[list[str]]:
        return [json.loads(line)[0] for line in (self.fake / "asked").read_text().splitlines()]

    def set_up(self, *extra: str, code: int = 0) -> str:
        return self.cli("setup", "--tailscale", *extra, "--no-env", code=code)

    def config(self) -> dict:
        return json.loads(self.layout.config.read_text(encoding="utf-8"))

    def says(self, *wanted: str, absent: tuple[str, ...] = ()) -> str:
        said = self.cli("status", code=3)
        for text in wanted:
            self.assertIn(text, said)
        for text in absent:
            self.assertNotIn(text, said)
        return said

    def tearDown(self) -> None:
        if (self.fake / "asked").exists():
            for line in (self.fake / "asked").read_text().splitlines():
                words, cli = json.loads(line)
                self.assertIn(words, (["status", "--json", "--peers=false"], ["serve", "status", "--json"]))
                self.assertEqual(cli, "1")
        super().tearDown()


FIND = tailnet.find


class Finding(unittest.TestCase):
    def test_windows(self) -> None:
        env = {"ProgramFiles": r"C:\Program Files"}
        found = FIND(system="win32", env=env, which=lambda name: None, is_file=lambda path: path == WIN)
        self.assertEqual(found.path, WIN)
        self.assertEqual(found.serve(443, 8390), f'& "{WIN}" serve --bg 8390')
        found = FIND(system="win32", env=env, which=lambda name: WIN, is_file=lambda path: True)
        self.assertEqual(found.serve(8443, 8390), "tailscale serve --bg --https=8443 8390")
        self.assertIsNone(FIND(system="win32", env=env, which=lambda name: None, is_file=lambda path: False))

    def test_macos(self) -> None:
        app = FIND(system="darwin", which=lambda name: None, is_file=lambda path: path == tailnet.MAC_APP)
        self.assertEqual((app.path, app.serve(443, 8390)), (tailnet.MAC_APP, f"{tailnet.MAC_APP} serve --bg 8390"))
        launcher = FIND(system="darwin", which=lambda name: None,
                        is_file=lambda path: path in (tailnet.MAC_APP, "/usr/local/bin/tailscale"))
        self.assertEqual(launcher.serve(443, 8390), "/usr/local/bin/tailscale serve --bg 8390")
        daemon = FIND(system="darwin", which=lambda name: "/opt/homebrew/bin/tailscale", is_file=lambda path: False)
        self.assertEqual(daemon.serve(443, 8390), "sudo tailscale serve --bg 8390")
        self.assertIsNone(FIND(system="darwin", which=lambda name: None, is_file=lambda path: False))

    def test_the_document_gives_the_same_commands(self) -> None:
        text = (desktop.CONSOLE / "DESKTOP.md").read_text(encoding="utf-8")
        with_sudo = "Linux, macOS with Homebrew's Tailscale (no app)"
        for system, first in (("win32", "Windows, macOS with the Tailscale app"), ("linux", with_sudo), ("darwin", with_sudo)):
            found = FIND(system=system, which=lambda name: name, is_file=lambda path: False)
            self.assertIn(f"| {first} | `{found.serve(443, 8390)}` | `{found.serve(8443, 8390)}` |", text)

    def test_linux(self) -> None:
        found = FIND(system="linux", which=lambda name: "/usr/bin/tailscale", is_file=lambda path: False)
        self.assertEqual(found.serve(443, 8390), "sudo tailscale serve --bg 8390")
        self.assertIsNone(FIND(system="linux", which=lambda name: None, is_file=lambda path: False))


class SettingUp(WithTailscale):
    def test_the_address_is_this_computers_name(self) -> None:
        self.answers(status(KeyExpiry="2099-06-20T03:04:05Z"))
        said = self.set_up()
        self.assertEqual((self.config()["public_origin"], self.config()["client_ip_header"]),
                         (f"https://{NAME}", "X-Forwarded-For"))
        for text in (f"so Wand's address is\n  https://{NAME}\n", "The name must not change", "renaming the computer changes it",
                     "-> hazel-pc -> Edit machine name -> untick", "public register",
                     "signs this computer out on 2099-06-20",
                     "\n    sudo tailscale serve --bg 8390\n", f"says whether https://{NAME} leads here"):
            self.assertIn(text, said)
        order = [said.index(text) for text in ("add-person --login", " start\n", "serve --bg", " status  ", " link NAME")]
        self.assertEqual(order, sorted(order))
        self.assertNotIn("NOTE: HTTPS", said)
        self.assertNotIn("8443", said)
        self.assertNotIn("WARNING", said)

    def test_the_command_of_each_system(self) -> None:
        for system, command in (("win32", "tailscale serve --bg 8400"), ("darwin", f"{tailnet.MAC_APP} serve --bg 8400"),
                                ("linux", "sudo tailscale serve --bg 8400")):
            with self.subTest(system=system):
                self.there(system)
                self.instance = self.root / system
                self.layout = desktop.Layout(self.instance)
                self.assertIn(f"\n    {command}\n", self.set_up("--phone-port", "8400"))

    def test_443_leads_elsewhere(self) -> None:
        self.answers(serve=serving({443: OTHER}))
        said = self.set_up()
        self.assertEqual(self.config()["public_origin"], f"https://{NAME}:8443")
        self.assertIn(f"  https://{NAME}:8443\n", said)
        self.assertIn(f"Port 443 of that name already leads to {OTHER}. Wand leaves it alone and takes port 8443.", said)
        self.assertIn("\n    sudo tailscale serve --bg --https=8443 8390\n", said)

    def test_443_leads_here_already(self) -> None:
        self.answers(serve=serving({443: OURS}))
        self.assertNotIn("8443", self.set_up())
        self.assertEqual(self.config()["public_origin"], f"https://{NAME}")

    def test_both_ports_lead_elsewhere_and_a_port_is_named(self) -> None:
        self.answers(serve=serving({443: OTHER, 8443: "http://127.0.0.1:8380"}))
        said = self.set_up(code=1)
        self.assertIn("both lead elsewhere already (http://127.0.0.1:8080; http://127.0.0.1:8380)", said)
        self.assertFalse(self.layout.root.exists())
        self.assertIn("port 8443 of", self.set_up("8443", code=1))
        self.assertIn("serve --bg --https=8444 8390", self.set_up("8444"))
        self.assertEqual(self.config()["public_origin"], f"https://{NAME}:8444")

    def test_what_is_served_is_not_known(self) -> None:
        for raw in ({"out": "{\"Another\": 1}"}, {"out": "words"}, {"code": 1, "err": "access denied\nmore"}):
            with self.subTest(raw=raw):
                self.raw("serve", **raw)
                self.instance = self.root / f"inst{len(raw)}{raw.get('out', '')[:1]}"
                self.layout = desktop.Layout(self.instance)
                said = self.set_up()
                self.assertIn("WARNING: Tailscale did not say what this computer serves already", said)
                self.assertLess(said.index("WARNING"), said.index("tailscale serve --bg"))
        self.assertIn("(it says: access denied)", said)

    def test_what_the_tailnet_has_not_switched_on(self) -> None:
        self.answers(status(certs=None, magic=False))
        said = self.set_up()
        self.assertIn("NOTE: HTTPS is not switched on", said)
        self.assertIn("NOTE: MagicDNS is switched off", said)

    def test_no_name_no_setup(self) -> None:
        cases = {
            "is not signed in": status("NeedsLogin", ""),
            "switched off. Switch it on: in its app, or with `sudo tailscale up`": status("Stopped"),
            "still starting": status("NoState", ""),
            "to approve it": status("NeedsMachineAuth"),
            "not connected (it says Unheard)": status("Unheard"),
            "key ended on 2026-01-02": status("NeedsLogin", KeyExpiry="2026-01-02T03:04:05Z"),
            "no name that ends in .ts.net": status(name=""),
            "not in a form known here": {"Something": "else"},
        }
        for wanted, answer in cases.items():
            with self.subTest(wanted=wanted):
                self.answers(answer)
                said = self.set_up(code=1)
                self.assertIn(wanted, said)
                self.assertIn("Nothing was made", said)
                self.assertFalse(self.layout.root.exists())

    def test_not_installed_and_not_answering(self) -> None:
        self.raw("status", code=1, err="failed to connect to local Tailscale service\n")
        self.assertIn("does not answer (it says: failed to connect to local Tailscale service)", self.set_up(code=1))
        self.raw("status", sleep=5)
        with mock.patch.object(tailnet, "READ_SECONDS", 0.2):
            self.assertIn("no answer within 0.2 seconds", self.set_up(code=1))
        with mock.patch.object(tailnet, "find", lambda: tailnet.Program("/nowhere/tailscale", "tailscale", "linux", True)):
            self.assertIn("cannot be run: No such file", self.set_up(code=1))
        with mock.patch.object(tailnet, "find", lambda: None):
            self.assertIn("Tailscale is not found on this computer. Install it", self.set_up(code=1))
        self.assertFalse(self.layout.root.exists())

    def test_one_of_origin_and_tailscale(self) -> None:
        for words in (("--no-env",), ("--origin", f"https://{NAME}", "--tailscale"), ("--tailscale", "70000")):
            with self.subTest(words=words), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                run("--instance", str(self.instance), "setup", *words)


class Status(WithTailscale):
    def setUp(self) -> None:
        super().setUp()
        self.set_up()

    def test_all_well(self) -> None:
        self.answers(status(KeyExpiry=days(100)), serving({443: OURS}))
        said = self.says(f"address: https://{NAME}, over Tailscale", "tailscale: running", "name: as it was set up",
                         f"serve: leads to Wand ({OURS})", "public: no", "key: good until ", "page: answers",
                         absent=("NOTE", "PUBLIC", "Run"))
        self.assertLess(said.index("logs:"), said.index("address:"))
        self.assertEqual(self.asked_page, [f"https://{NAME}"])

    def test_an_address_elsewhere_has_no_such_lines(self) -> None:
        self.layout.config.write_text(json.dumps({**self.config(), "public_origin": "https://wand.example.test"}))
        before = len(self.commands())
        self.says(absent=("tailscale", "address:"))
        self.assertEqual(len(self.commands()), before)

    def test_tailscale_is_not_there_or_not_connected(self) -> None:
        for wanted, answer in (("tailscale: switched off", status("Stopped")),
                               ("tailscale: this computer is not signed in", status("NeedsLogin", "")),
                               ("tailscale: this computer's key ended on 2026-01-02", status("NeedsLogin", KeyExpiry="2026-01-02T03:04:05Z")),
                               ("tailscale: this computer's key ended, so", status(Expired=True))):
            with self.subTest(wanted=wanted):
                self.answers(answer)
                self.says(wanted, absent=("serve:", "page:", "name:"))
        self.raw("status", code=1, err="failed to connect\n")
        self.says("tailscale: installed, but it does not answer (it says: failed to connect). Start it", absent=("page:",))
        with mock.patch.object(tailnet, "find", lambda: None):
            self.says("tailscale: not found on this computer", absent=("page:",))

    def test_nothing_is_served(self) -> None:
        for empty in ("{}", "null"):
            self.raw("serve", out=empty)
            self.says("serve: Tailscale does not lead to Wand. Run: `sudo tailscale serve --bg 8390`", "key: Tailscale names no end date")

    def test_the_port_leads_elsewhere(self) -> None:
        self.answers(status(), serving({443: OTHER}))
        self.says(f"serve: https://{NAME} leads to {OTHER}, not to Wand ({OURS}). Wand does not replace it.",
                  absent=("page:", "public:"))
        self.assertEqual(self.asked_page, [])
        self.answers(status(), {"TCP": {"443": {"TCPForward": "127.0.0.1:22"}}})
        self.says("leads to tcp://127.0.0.1:22, not to Wand")
        self.answers(status(), {"TCP": {"443": {"HTTPS": True}}, "Web": {f"{NAME}:443": {"Handlers": {
            "/a": {"Path": "/made/up"}, "/b": {"Text": "hello"}}}}})
        self.says("leads to /a to /made/up, /b to a fixed text, not to Wand")

    def test_the_port_of_the_address_is_the_one_looked_at(self) -> None:
        self.layout.config.write_text(json.dumps({**self.config(), "public_origin": f"https://{NAME}:8443"}))
        self.answers(status(), serving({443: OTHER}))
        self.says("serve: Tailscale does not lead to Wand. Run: `sudo tailscale serve --bg --https=8443 8390`")
        self.answers(status(), serving({443: OTHER, 8443: OURS}))
        self.says("serve: leads to Wand", "public: no")

    def test_open_to_the_internet_comes_first(self) -> None:
        self.answers(status(), serving({443: OURS}, funnel=(443,)))
        said = self.says("PUBLIC: Wand is open to the whole internet, on port 443 (Tailscale Funnel). To close it: "
                         "`sudo tailscale serve --bg 8390`", absent=("public: no",))
        self.assertLess(said.index("PUBLIC"), said.index("tailscale: running"))
        self.answers(status(), serving({443: OURS, 10000: OURS, 8443: OTHER}, funnel=(10000, 8443)))
        self.says("on port 10000 (Tailscale Funnel). To close it: `sudo tailscale funnel --https=10000 off`",
                  absent=("on port 8443",))

    def test_serving_that_ends_with_its_terminal(self) -> None:
        self.answers(status(), {"Foreground": {"abc": serving({443: OURS})}})
        self.says("serve: leads to Wand, but only until the terminal it was started in closes", "run: `sudo tailscale serve --bg 8390`")

    def test_what_is_served_is_not_known(self) -> None:
        self.raw("serve", out="[1]")
        self.says("serve: not known, Tailscale did not say what it serves", "`tailscale serve status` should list",
                  "page: answers", absent=("public:",))

    def test_the_name_changed(self) -> None:
        self.answers(status(name="new-pc.tail0f0f.ts.net"), serving({443: OURS}))
        self.says(f"name: this computer is now new-pc.tail0f0f.ts.net; Wand was set up for {NAME}",
                  "Rename it back: `sudo tailscale set --hostname=hazel-pc`.", "every device then has to be set up again",
                  "`start`, then `sudo tailscale serve --bg 8390`", absent=("page:", "old entry", "leads to Wand"))
        self.assertEqual(self.asked_page, [])
        self.answers(status(name="hazel-pc-1.tail0f0f.ts.net"))
        self.says("If hazel-pc is an old entry of this same computer, remove that one first")
        self.answers(status(name="hazel-pc.other.ts.net"))
        self.says("It is in another tailnet", absent=("--hostname",))
        self.answers(status(name=""))
        self.says("name: not known")

    def test_the_keys_end(self) -> None:
        self.answers(status(KeyExpiry=days(29)))
        self.says(f"key: Tailscale signs this computer out on {days(29)[:10]}. Before then, switch off key expiry")
        self.answers(status(KeyExpiry="soon"))
        self.says("key: Tailscale's end date for it is not readable", "tailscale: running")
        self.answers(status(KeyExpiry="0001-01-01T00:00:00Z"))
        self.says("key: Tailscale names no end date")

    def test_a_proxy_on_this_computer_is_named_but_not_shown(self) -> None:
        self.answers(serve=serving({443: OURS}))
        with mock.patch.object(tailnet, "proxy_in_the_way", lambda origin: True):
            self.says("page: answers", "NOTE: this computer uses a proxy", "The phone is not affected")


class Asking(unittest.TestCase):

    def said(self, error: Exception | None = None, code: int = 200) -> str:
        made = []

        class Connection:
            def __init__(self, host, port, *, timeout, context) -> None:
                made.append((host, port, timeout, context.verify_mode, context.check_hostname))

            def request(self, *_: object, **__: object) -> None:
                if error is not None:
                    raise error

            def getresponse(self):
                return mock.Mock(status=code)

            def close(self) -> None:
                made.append("closed")
        with mock.patch.object(http.client, "HTTPSConnection", Connection):
            text = tailnet.ask(f"https://{NAME}:8443")
        self.assertEqual(made, [(NAME, 8443, 40, ssl.CERT_REQUIRED, True), "closed"])
        return text

    def test_what_each_end_says(self) -> None:
        certificate = ssl.SSLCertVerificationError(1, "bad")
        certificate.verify_message = "certificate has expired"
        for wanted, error, code in (
                ("answers", None, 200),
                ("Tailscale answers, but Wand behind it does not. Run `start`", None, 502),
                ("answers with status 404, not with Wand's page", None, 404),
                ("this computer cannot find the name", socket.gaierror(-2, "unknown"), 0),
                ("not accepted here (certificate has expired)", certificate, 0),
                ("no certificate yet", ssl.SSLError(1, "tlsv1 alert internal error"), 0),
                ("no answer within 40 seconds", TimeoutError("timed out"), 0),
                ("no answer (ConnectionRefusedError)", ConnectionRefusedError(111, "refused"), 0),
                ("no answer (RemoteDisconnected)", http.client.RemoteDisconnected("gone"), 0)):
            with self.subTest(wanted=wanted):
                self.assertIn(wanted, self.said(error, code))

    def test_a_proxy_of_this_computer(self) -> None:
        for env, wanted in (({}, False), ({"https_proxy": "http://127.0.0.1:1"}, True),
                            ({"https_proxy": "http://127.0.0.1:1", "no_proxy": ".ts.net"}, False)):
            with self.subTest(env=env), mock.patch.dict(os.environ, env, clear=True):
                self.assertIs(tailnet.proxy_in_the_way(f"https://{NAME}"), wanted)


class TheHeader(WithTailscale):
    def test_the_service_counts_by_the_address_serve_sets(self) -> None:
        self.set_up("--phone-port", "0", "--bot-port", "0")
        sys.path.insert(0, str(Path(desktop.CONSOLE)))
        from email.message import Message

        from zcb_console.config import Config
        from zcb_console.server import App
        headers = Message()
        headers["X-Forwarded-For"] = "100.64.0.7"
        headers["X-Real-IP"] = "192.0.2.9"
        app = mock.Mock(config=Config.load(self.layout.service))
        self.assertEqual(App.client_address(app, mock.Mock(peer="127.0.0.1", headers=headers)), "100.64.0.7")


if __name__ == "__main__":
    unittest.main()
