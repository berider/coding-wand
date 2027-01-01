"""What Tailscale on this computer says of itself, read for console_desktop.py (`setup --tailscale`, `status`).

It only reads: `tailscale status --json` and `tailscale serve status --json`, each with a time limit. It signs
in to nothing and changes nothing of Tailscale's: the commands that do are written out for the person to run.
Neither output is a documented format, so what is not understood is "not known" (Unreadable), never a crash and
never taken for "nothing there".

Standard library only (certifi's list of authorities is used when it is there).
"""

from __future__ import annotations

import contextlib
import http.client
import ipaddress
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Sequence
from urllib.parse import urlsplit

READ_SECONDS = 15
ADDRESS_SECONDS = 40
DIRECT_SECONDS = 15
TAILNET_RANGES = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
KEY_NOTICE_DAYS = 30
MACHINES_PAGE = "https://console.tailscale.com/admin/machines"
DNS_PAGE = "https://console.tailscale.com/admin/dns"
DOWNLOAD_PAGE = "https://tailscale.com/download"
MAC_APP = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
SERVE_KEYS = {"TCP", "Web", "Services", "AllowFunnel", "Foreground", "ETag"}


class Unreadable(Exception):
    pass


@dataclass(frozen=True)
class Program:
    path: str
    typed: str
    system: str
    sudo: bool

    def command(self, *words: str) -> str:
        return " ".join((["sudo"] if self.sudo else []) + [self.typed, *words])

    def serve(self, web_port: int, local_port: int) -> str:
        return self.command("serve", "--bg", *([] if web_port == 443 else [f"--https={web_port}"]), str(local_port))


def find(*, system: str = sys.platform, env: dict[str, str] | None = None,
         which: Callable[[str], str | None] = shutil.which,
         is_file: Callable[[str], bool] = os.path.isfile) -> Program | None:
    env = dict(os.environ) if env is None else env
    on_path = which("tailscale")
    if system == "win32":
        usual = (env.get("ProgramFiles") or r"C:\Program Files") + r"\Tailscale\tailscale.exe"
        path = usual if is_file(usual) else on_path
        return Program(path, "tailscale" if on_path else f'& "{path}"', system, False) if path else None
    if system == "darwin":
        app = is_file(MAC_APP)
        path = on_path or next((p for p in ("/usr/local/bin/tailscale", "/opt/homebrew/bin/tailscale") if is_file(p)), None)
        if path is None and not app:
            return None
        return Program(path or MAC_APP, "tailscale" if on_path else path or MAC_APP, system, not app)
    path = on_path or next((p for p in ("/usr/bin/tailscale", "/usr/local/bin/tailscale") if is_file(p)), None)
    return Program(path, "tailscale" if on_path else path, system, True) if path else None


def _read(program: Program, *words: str) -> Any:
    flags: dict[str, Any] = {"creationflags": 0x08000000} if os.name == "nt" else {}
    env = {**os.environ, "TAILSCALE_BE_CLI": "1"}
    try:
        done = subprocess.run([program.path, *words], stdin=subprocess.DEVNULL, capture_output=True, env=env,
                              timeout=READ_SECONDS, **flags)
    except subprocess.TimeoutExpired:
        raise Unreadable(f"no answer within {READ_SECONDS} seconds") from None
    except OSError as exc:
        raise Unreadable(f"its program cannot be run: {exc.strerror or type(exc).__name__}") from None
    if done.returncode != 0:
        lines = done.stderr.decode("utf-8", "replace").split("\n")
        said = next((line.strip() for line in lines if line.strip()), "")
        raise Unreadable(f"it says: {said[:200]}" if said else f"exit {done.returncode}, without a word")
    try:
        return json.loads(done.stdout.decode("utf-8", "replace"))
    except ValueError:
        raise Unreadable("its answer is not in a form known here") from None


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


@dataclass(frozen=True)
class State:
    backend: str
    name: str = ""
    key_end: datetime | None = None
    key_known: bool = True
    expired: bool = False
    magic_dns: bool | None = None
    https: bool | None = None
    addresses: tuple[str, ...] = ()

    @property
    def running(self) -> bool:
        return self.backend == "Running" and not self.expired


def state(program: Program, *, now: datetime | None = None) -> State:
    now = now or datetime.now(timezone.utc)
    data = _dict(_read(program, "status", "--json", "--peers=false"))
    backend = data.get("BackendState")
    if not isinstance(backend, str) or not backend:
        raise Unreadable("its answer is not in a form known here")
    own = _dict(data.get("Self"))
    name = own.get("DNSName")
    end, known = None, True
    if own.get("KeyExpiry"):
        try:
            end = datetime.fromisoformat(own["KeyExpiry"])
            end = end if end.tzinfo else end.replace(tzinfo=timezone.utc)
            if end.year < 2000:
                end = None
        except (TypeError, ValueError):
            known = False
    tailnet = _dict(data.get("CurrentTailnet"))
    magic = tailnet.get("MagicDNSEnabled")
    own_ips = own.get("TailscaleIPs")
    return State(backend=backend, name=name.rstrip(".").lower() if isinstance(name, str) else "", key_end=end,
                 key_known=known, expired=own.get("Expired") is True or (end is not None and end <= now),
                 magic_dns=magic if isinstance(magic, bool) else None,
                 https=bool(data["CertDomains"]) if "CertDomains" in data else None,
                 addresses=tuple(ip for ip in own_ips if isinstance(ip, str) and ip) if isinstance(own_ips, list) else ())


def trouble(program: Program, now: State) -> str | None:
    if now.expired:
        when = f" on {now.key_end:%Y-%m-%d}" if now.key_end else ""
        return (f"this computer's key ended{when}, so no device can reach it. Sign in to Tailscale again (its app, or "
                f"`{program.command('up', '--force-reauth')}`), then switch off key expiry for this computer ({MACHINES_PAGE})")
    if now.running:
        return None
    if now.backend == "Stopped":
        return f"switched off. Switch it on: in its app, or with `{program.command('up')}`"
    if now.backend == "NeedsLogin":
        return f"this computer is not signed in. Sign in: in its app, or with `{program.command('up')}`"
    if now.backend == "NeedsMachineAuth":
        return f"this computer waits for an administrator of your tailnet to approve it ({MACHINES_PAGE})"
    if now.backend in ("NoState", "Starting"):
        return "it is still starting. Try again in a minute"
    return f"not connected (it says {now.backend[:40]}). Look at its app"


def switched_off(now: State) -> list[str]:
    notes = []
    if now.magic_dns is False:
        notes.append(f"MagicDNS is switched off in your tailnet, so no device finds this name. Switch it on: {DNS_PAGE}")
    if now.https is False:
        notes.append("HTTPS is not switched on in your tailnet yet. The `serve` command shows a link where you do it; "
                     f"or switch it on here: {DNS_PAGE}")
    return notes


@dataclass
class Port:
    leads: dict[str, str]
    funnel: bool = False
    foreground: bool = False

    def to(self, host: str, port: int) -> bool:
        target = self.leads.get("/", "")
        try:
            parts = urlsplit(target if "://" in target else f"http://{target}")
            return (parts.scheme == "http" and parts.port == port and parts.hostname in (host, "localhost")
                    and parts.path in ("", "/"))
        except ValueError:
            return False

    def where(self) -> str:
        if list(self.leads) == ["/"]:
            return self.leads["/"]
        return ", ".join(f"{path} to {target}" for path, target in sorted(self.leads.items())) or "something else"


def served(program: Program) -> dict[int, Port]:
    data = _read(program, "serve", "status", "--json")
    if data is None:
        return {}
    if not isinstance(data, dict) or (data and not SERVE_KEYS & data.keys()):
        raise Unreadable("its answer is not in a form known here")
    ports: dict[int, Port] = {}
    for config, foreground in [(data, False), *((_dict(c), True) for c in _dict(data.get("Foreground")).values())]:
        found: dict[int, dict[str, str]] = {}
        for number, handler in _dict(config.get("TCP")).items():
            if str(number).isdigit():
                forward = _dict(handler).get("TCPForward")
                found[int(number)] = {"/": f"tcp://{forward}"} if forward else {}
        for host_port, web in _dict(config.get("Web")).items():
            number = str(host_port).rpartition(":")[2]
            if number.isdigit():
                leads = found.setdefault(int(number), {})
                for path, handler in _dict(_dict(web).get("Handlers")).items():
                    handler = _dict(handler)
                    leads[str(path)] = str(handler.get("Proxy") or handler.get("Path")
                                           or handler.get("Redirect") or "a fixed text")
        public = {str(host_port).rpartition(":")[2] for host_port, on in _dict(config.get("AllowFunnel")).items() if on}
        for number, leads in found.items():
            ports[number] = Port(leads, str(number) in public, foreground)
    return ports


def _context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    with contextlib.suppress(ImportError, OSError):
        import certifi
        context.load_verify_locations(certifi.where())
    return context


class At(http.client.HTTPSConnection):

    def __init__(self, host: str, port: int, address: str, *, timeout: float, context: ssl.SSLContext) -> None:
        super().__init__(host, port, timeout=timeout, context=context)
        self.address, self.context = address, context

    def connect(self) -> None:
        plain = socket.create_connection((self.address, self.port), self.timeout)
        try:
            self.sock = self.context.wrap_socket(plain, server_hostname=self.host)
        except BaseException:
            plain.close()
            raise


def _one(connection: Any, seconds: int = ADDRESS_SECONDS) -> tuple[bool, str, BaseException | None]:
    try:
        connection.request("GET", "/", headers={"User-Agent": "coding-wand-status"})
        code = connection.getresponse().status
    except socket.gaierror as exc:
        return False, ("this computer cannot find the name. Switch on \"Use Tailscale DNS settings\" in Tailscale's settings "
                       "here (it is off after `--accept-dns=false`). The phone may still open the address: try it there"), exc
    except ssl.SSLCertVerificationError as exc:
        return True, (f"its certificate is not accepted here ({exc.verify_message or 'no reason given'}). Open the address "
                      "in a browser. If the browser warns too, wait a few minutes and run `status` again: Tailscale renews "
                      "certificates by itself"), exc
    except ssl.SSLError as exc:
        return False, (f"no certificate yet. Check that HTTPS is switched on ({DNS_PAGE}), wait a minute and run `status` "
                       "again"), exc
    except TimeoutError as exc:
        return False, (f"no answer within {seconds} seconds. The first certificate takes about half a minute: run "
                       "`status` once more"), exc
    except (OSError, http.client.HTTPException) as exc:
        return False, f"no answer ({type(exc).__name__}). Look at the lines above", exc
    finally:
        connection.close()
    if code == 200:
        return True, "answers", None
    if code == 502:
        return True, "Tailscale answers, but Wand behind it does not. Run `start`", None
    return True, f"answers with status {code}, not with Wand's page", None


def _of_the_tailnet(address: str, own: Sequence[str]) -> bool:
    if address in own:
        return True
    try:
        ip = ipaddress.ip_address(address.partition("%")[0])
    except ValueError:
        return False
    return any(ip in network for network in TAILNET_RANGES)


def _not_by_name(host: str, port: int, own: Sequence[str], broke: BaseException | None) -> str | None:
    if isinstance(broke, socket.gaierror):
        return ("it cannot find the name. Switch on \"Use Tailscale DNS settings\" in Tailscale's settings here (it is off "
                "after `--accept-dns=false`)")
    try:
        found = sorted({str(info[4][0]) for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)})
    except OSError:
        return None
    if found and not any(_of_the_tailnet(address, own) for address in found):
        return (f"here the name leads to {found[0]}, which is not a Tailscale address (a proxy or a DNS setting of this "
                "computer answers for the name). Have it leave `ts.net` names alone")
    return None


def ask(origin: str, addresses: Sequence[str] = ()) -> str:
    parts = urlsplit(origin)
    host, port = parts.hostname or "", parts.port or 443
    heard, sentence, broke = _one(http.client.HTTPSConnection(host, port, timeout=ADDRESS_SECONDS, context=_context()))
    if heard or not addresses:
        return sentence
    why = _not_by_name(host, port, addresses, broke)
    if why is None:
        return sentence
    address = next((a for a in addresses if ":" not in a), addresses[0])
    _, direct, _ = _one(At(host, port, address, timeout=DIRECT_SECONDS, context=_context()), DIRECT_SECONDS)
    if direct == "answers":
        return (f"answers. That was asked at this computer's own Tailscale address, because by its name this computer does "
                f"not reach it: {why}. A phone or another computer is not affected; a browser on this computer won't open "
                "the address until then")
    return f"{direct} (asked at this computer's own Tailscale address; by its name this computer does not reach it: {why})"


def proxy_in_the_way(origin: str) -> bool:
    host = urlsplit(origin).hostname or ""
    try:
        proxies = urllib.request.getproxies()
        return bool(proxies.get("https") or proxies.get("all")) and not urllib.request.proxy_bypass(host)
    except (OSError, ValueError):
        return False


def is_tailnet(origin: str) -> bool:
    return (urlsplit(origin).hostname or "").endswith(".ts.net")

