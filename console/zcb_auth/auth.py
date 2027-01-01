
from __future__ import annotations

import html
import ipaddress
import json
import logging
import re
import secrets
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlsplit

from . import texts, totp
from .store import FRESH_SECONDS, LINK_SECONDS, SESSION_SECONDS, Store, sha256_hex

log = logging.getLogger("zcb_auth")

COOKIE = "zcba"
SECURE_COOKIE = "__Host-zcba"
_SECRET = re.compile(r"[A-Za-z0-9_-]{43}")
_ICON = re.compile(r"/(?!/)[A-Za-z0-9._~/-]*")

ADDRESS_FAILS = 10
ADDRESS_WINDOW = 600
ADDRESS_KEYS = 10000

PERMISSIONS_POLICY = ("accelerometer=(), camera=(), clipboard-read=(), clipboard-write=(self), display-capture=(), "
                      "geolocation=(), gyroscope=(), magnetometer=(), microphone=(), midi=(), payment=(), usb=()")

SECURITY_HEADERS = (
    ("Content-Security-Policy",
     "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; "
     "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("X-Frame-Options", "DENY"),
    ("Cache-Control", "no-store"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
    ("Permissions-Policy", PERMISSIONS_POLICY),
)
STATIC_DIR = Path(__file__).parent / "static"
STATIC_PREFIX = "/auth/static/"
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8"}
PAGES = ("enroll.html", "devices.html", "closed.html")
JSON_TYPE = "application/json; charset=utf-8"


@dataclass(frozen=True)
class Identity:
    user_id: int
    user_name: str
    role: str
    device_id: int
    device_name: str
    session_id: str
    fresh: bool
    set_cookie: str | None = None
    verified_ago: float | None = None


class AuthResponse(NamedTuple):
    status: int
    headers: list[tuple[str, str]]
    body: bytes


def normal_origin(origin: str, *, allow_http: bool = False) -> str:
    parts = urlsplit(str(origin).strip().rstrip("/"))
    if (parts.scheme not in ("https", "http") or not parts.hostname or parts.path or parts.query or parts.fragment
            or parts.username is not None or parts.password is not None):
        raise ValueError(f"not an origin: {origin!r}")
    if parts.scheme == "http" and not allow_http:
        raise ValueError(f"the origin must be https: {origin!r}")
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    port = parts.port
    default = 443 if parts.scheme == "https" else 80
    return f"{parts.scheme}://{host}" + (f":{port}" if port is not None and port != default else "")


def throttle_key(address: str) -> str:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address[:64]
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.IPv6Network((ip, 64), strict=False))
    return str(ip)


class Addresses:

    def __init__(self) -> None:
        self.failures: OrderedDict[str, deque[float]] = OrderedDict()
        self.lock = threading.Lock()

    def blocked(self, key: str, now: float) -> bool:
        with self.lock:
            times = self.failures.get(key)
            if times is None:
                return False
            while times and now - times[0] > ADDRESS_WINDOW:
                times.popleft()
            return len(times) >= ADDRESS_FAILS

    def fail(self, key: str, now: float) -> None:
        with self.lock:
            times = self.failures.setdefault(key, deque(maxlen=ADDRESS_FAILS))
            self.failures.move_to_end(key)
            times.append(now)
            while len(self.failures) > ADDRESS_KEYS:
                self.failures.popitem(last=False)


def _clean(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    kept = "".join(char if char.isprintable() else " " for char in value[:4 * limit])
    return " ".join(kept.split())[:limit]


def _header(headers: Any, name: str) -> list[str]:
    try:
        get_all = getattr(headers, "get_all", None)
        if callable(get_all):
            values = get_all(name) or []
        else:
            values = [value for key, value in headers.items() if isinstance(key, str) and key.lower() == name.lower()]
        return [value for value in values if isinstance(value, str)]
    except Exception:
        return []


def _load_static(app_name: str, icon: str | None = None) -> dict[str, tuple[str, bytes]]:
    link = f'<link rel="icon" href="{html.escape(icon)}">' if icon else ""
    files = {}
    for path in sorted(STATIC_DIR.iterdir()):
        if path.is_file() and path.suffix in STATIC_TYPES:
            data = path.read_bytes()
            if path.suffix == ".html":
                data = data.replace(b"{{app}}", html.escape(app_name).encode("utf-8"))
                data = data.replace(b"{{icon}}", link.encode("utf-8"))
                for key, text in (("lang", texts.HTML_LANG[texts.LANGUAGE]), ("needs_js", texts.PAGE_NEEDS_JS),
                                  ("closed", texts.PAGE_CLOSED)):
                    data = data.replace(b"{{" + key.encode() + b"}}", html.escape(text).encode("utf-8"))
            files[path.name] = (STATIC_TYPES[path.suffix], data)
    for page in PAGES:
        files[page]
    return files


class Auth:
    MAX_BODY = 4096
    BODY_PATHS = frozenset({"/auth/enroll", "/auth/verify", "/auth/link", "/auth/revoke", "/auth/logout",
                            "/auth/logout-all"})
    REFUSE_SECONDS = 0.25

    def __init__(self, db_path: Any, origin: str, app_name: str, insecure_cookies: bool = False,
                 on_session_end: Callable[[str], None] | None = None, now: Callable[[], float] = time.time,
                 icon: str | None = None,
                 on_enrolled: Callable[[int, int, str], None] | None = None, language: str = "zh") -> None:
        texts.use(language)
        self.origin = normal_origin(origin, allow_http=insecure_cookies)
        if icon is not None and not (isinstance(icon, str) and _ICON.fullmatch(icon)):
            raise ValueError(f"the icon must be a path on this origin: {icon!r}")
        self.app_name = str(app_name)
        self.insecure_cookies = bool(insecure_cookies)
        self.on_session_end = on_session_end
        self.on_enrolled = on_enrolled
        self.now = now
        self.cookie_name = COOKIE if self.insecure_cookies else SECURE_COOKIE
        self.store = Store(db_path)
        self.store.set_meta("origin", self.origin)
        self.store.set_meta("app_name", self.app_name)
        self.store.set_meta("language", language)
        self._addresses = Addresses()
        self._enrolling = threading.Lock()
        self._spare_secret = totp.new_secret()
        self._static = _load_static(self.app_name, icon)
        self._monotonic = time.monotonic
        self._sleep = time.sleep
        self._gets = {"/auth": self._home, "/auth/": self._home, "/auth/enroll": self._enroll_page,
                      "/auth/state": self._state}
        self._posts = {"/auth/enroll": self._enroll, "/auth/verify": self._verify, "/auth/link": self._link,
                       "/auth/revoke": self._revoke, "/auth/logout": self._logout,
                       "/auth/logout-all": self._logout_all}

    def close(self) -> None:
        self.store.close()


    def check(self, headers: Any, renew: bool = True) -> Identity | None:
        try:
            value = self._cookie_value(headers)
            if value is None:
                return None
            now = self.now()
            row = self.store.session(sha256_hex(value), now, renew=renew)
            if row is None:
                return None
            ago = now - row["verified"]
            return Identity(
                user_id=row["user_id"], user_name=row["user_name"], role=row["role"], device_id=row["id"],
                device_name=row["name"], session_id=row["session_id"],
                fresh=0 <= ago < FRESH_SECONDS,
                set_cookie=self._cookie(value, SESSION_SECONDS) if row["renewed"] else None,
                verified_ago=ago if ago >= 0 else None)
        except Exception:
            log.exception("check failed; the request counts as not signed in")
            return None

    def verify(self, identity: Identity, code: object, peer: str = "") -> str:
        outcome, ended = self.store.verify(identity.device_id, code, _clean(peer, 64), self.now())
        self._tell(ended)
        return outcome

    def handle(self, method: str, path: str, query: Any, headers: Any, body: bytes, peer: str) -> AuthResponse:
        try:
            return self._route(method, path, headers, body, _clean(peer, 64))
        except Exception:
            log.exception("a request under /auth/ failed")
            return self._error(500, "INTERNAL", texts.INTERNAL)

    def audit(self, identity: Identity | None, action: str, detail: str | None = None, peer: str = "") -> None:
        try:
            who = None if identity is None else (identity.user_id, identity.user_name, identity.device_id)
            self.store.audit(self.now(), _clean(action, 64) or "?", who=who, peer=_clean(peer, 64),
                             detail=None if detail is None else _clean(str(detail), 500))
        except Exception:
            log.exception("an audit line could not be written")

    def sweep(self) -> None:
        try:
            self._tell(self.store.sweep(self.now()))
        except Exception:
            log.exception("sweep failed")


    def _tell(self, session_ids: list[str]) -> None:
        for session_id in session_ids:
            if self.on_session_end is not None:
                try:
                    self.on_session_end(session_id)
                except Exception:
                    log.exception("on_session_end failed for session %s", session_id)

    def _cookie_value(self, headers: Any) -> str | None:
        found = []
        for header in _header(headers, "Cookie"):
            for part in header.split(";"):
                key, sep, value = part.partition("=")
                if sep and key.strip() == self.cookie_name:
                    found.append(value.strip())
        if len(found) != 1 or not _SECRET.fullmatch(found[0]):
            return None
        return found[0]

    def _cookie(self, value: str, max_age: int) -> str:
        secure = "" if self.insecure_cookies else " Secure;"
        return f"{self.cookie_name}={value}; HttpOnly;{secure} SameSite=Strict; Path=/; Max-Age={max_age}"

    def _gone(self) -> tuple[str, str]:
        return ("Set-Cookie", self._cookie("", 0))

    def _answer(self, status: int, content_type: str, body: bytes,
                extra: tuple[tuple[str, str], ...] = ()) -> AuthResponse:
        return AuthResponse(status, [("Content-Type", content_type), *SECURITY_HEADERS, *extra], body)

    def _json(self, data: dict[str, Any], status: int = 200, extra: tuple[tuple[str, str], ...] = ()) -> AuthResponse:
        return self._answer(status, JSON_TYPE, json.dumps(data, ensure_ascii=False).encode("utf-8"), extra)

    def _error(self, status: int, code: str, text: str, extra: tuple[tuple[str, str], ...] = ()) -> AuthResponse:
        return self._json({"error": text, "code": code}, status, extra)

    def _page(self, name: str) -> AuthResponse:
        content_type, body = self._static[name]
        return self._answer(200, content_type, body)

    def _route(self, method: str, path: str, headers: Any, body: Any, peer: str) -> AuthResponse:
        if not isinstance(method, str) or not isinstance(path, str):
            return self._error(400, "BAD_REQUEST", texts.BAD_REQUEST)
        if path.startswith(STATIC_PREFIX):
            name = path[len(STATIC_PREFIX):]
            if name not in self._static or name.endswith(".html"):
                return self._error(404, "NOT_FOUND", texts.NOT_FOUND)
            return self._page(name) if method == "GET" else self._error(405, "METHOD_NOT_ALLOWED", texts.NO_METHOD)
        if path not in self._gets and path not in self._posts:
            return self._error(404, "NOT_FOUND", texts.NOT_FOUND)
        if method == "GET" and path in self._gets:
            identity = self.check(headers)
            return self._renewed(identity, self._gets[path](identity))
        if method != "POST" or path not in self._posts:
            return self._error(405, "METHOD_NOT_ALLOWED", texts.NO_METHOD)
        if _header(headers, "X-ZCB") != ["1"] or _header(headers, "Origin") not in ([], [self.origin]):
            return self._error(403, "BAD_ORIGIN", texts.BAD_ORIGIN)
        if not isinstance(body, (bytes, bytearray)):
            return self._error(400, "BAD_REQUEST", texts.BAD_REQUEST)
        if len(body) > self.MAX_BODY:
            return self._error(413, "TOO_LARGE", texts.TOO_LARGE)
        data: Any = {}
        if body.strip():
            try:
                data = json.loads(bytes(body).decode("utf-8"))
            except Exception:
                data = None
        if not isinstance(data, dict):
            return self._error(400, "BAD_REQUEST", texts.BAD_REQUEST)
        if path == "/auth/enroll":
            return self._enroll(data, headers, peer)
        identity = self.check(headers)
        return self._renewed(identity, self._posts[path](identity, data, peer))

    @staticmethod
    def _renewed(identity: Identity | None, response: AuthResponse) -> AuthResponse:
        if identity is not None and identity.set_cookie and not any(key == "Set-Cookie" for key, _ in response.headers):
            response.headers.append(("Set-Cookie", identity.set_cookie))
        return response


    def _home(self, identity: Identity | None) -> AuthResponse:
        return self._page("devices.html" if identity is not None else "closed.html")

    def _enroll_page(self, identity: Identity | None) -> AuthResponse:
        return self._page("enroll.html")


    def _state(self, identity: Identity | None) -> AuthResponse:
        if identity is None:
            return self._error(401, "LOGIN", texts.LOGIN)

        def view(row: dict[str, Any]) -> dict[str, Any]:
            return {"id": row["id"], "name": row["name"], "created": row["created"], "last_used": row["last_used"],
                    "current": row["id"] == identity.device_id}

        data = {"app": {"name": self.app_name},
                "user": {"id": identity.user_id, "name": identity.user_name, "role": identity.role},
                "device": {"id": identity.device_id, "name": identity.device_name},
                "fresh": identity.fresh,
                "session_ends": self.store.session_ends(identity.device_id),
                "devices": [view(row) for row in self.store.devices(identity.user_id)]}
        if identity.role == "owner":
            others: dict[int, dict[str, Any]] = {}
            for row in self.store.devices():
                if row["user_id"] != identity.user_id:
                    others.setdefault(row["user_id"], {"user": {"id": row["user_id"], "name": row["user_name"]},
                                                       "devices": []})["devices"].append(view(row))
            data["others"] = list(others.values())
        return self._json(data)

    def _enroll(self, data: dict[str, Any], headers: Any, peer: str) -> AuthResponse:
        began = self._monotonic()
        now = self.now()
        address = throttle_key(peer)
        token = data.get("token")
        if not isinstance(token, str) or not _SECRET.fullmatch(token):
            token = ""
        cookie = secrets.token_urlsafe(32)
        with self._enrolling:
            if self._addresses.blocked(address, now):
                return self._error(429, "TOO_MANY", texts.TOO_MANY)
            device, why = self.store.enroll(
                sha256_hex(token), data.get("code"), sha256_hex(cookie), secrets.token_hex(8),
                _clean(data.get("device_name"), 40) or texts.DEVICE_UNNAMED,
                _clean(" ".join(_header(headers, "User-Agent")), 200), peer, now, self._spare_secret)
            if device is None:
                self._addresses.fail(address, now)
        if device is None:
            log.warning("an enrolment was refused (%s), from %s", why or "no link of ours", peer or "?")
            left = self.REFUSE_SECONDS - (self._monotonic() - began)
            if left > 0:
                self._sleep(left)
            return self._error(403, "DENIED", texts.DENIED)
        log.warning("a device was enrolled for %s: device %d (%s), from %s", device["user_name"], device["id"],
                    device["name"], peer or "?")
        if self.on_enrolled is not None:
            try:
                self.on_enrolled(device["user_id"], device["id"], device["name"])
            except Exception:
                log.exception("on_enrolled failed for device %d", device["id"])
        return self._json({"user": {"id": device["user_id"], "name": device["user_name"], "role": device["role"]},
                           "device": {"id": device["id"], "name": device["name"]}},
                          extra=(("Set-Cookie", self._cookie(cookie, SESSION_SECONDS)),))

    def _verify(self, identity: Identity | None, data: dict[str, Any], peer: str) -> AuthResponse:
        if identity is None:
            return self._error(401, "LOGIN", texts.LOGIN)
        outcome = self.verify(identity, data.get("code"), peer)
        if outcome == "ok":
            return self._json({"fresh": True, "fresh_seconds": FRESH_SECONDS})
        if outcome == "locked":
            return self._error(429, "TOO_MANY", texts.LOCKED)
        if outcome == "gone":
            return self._error(401, "LOGIN", texts.LOGIN, extra=(self._gone(),))
        return self._error(403, "BAD_CODE", texts.BAD_CODE)

    def _link(self, identity: Identity | None, data: dict[str, Any], peer: str) -> AuthResponse:
        if identity is None:
            return self._error(401, "LOGIN", texts.LOGIN)
        if not identity.fresh:
            return self._error(403, "REVERIFY", texts.REVERIFY)
        token = secrets.token_urlsafe(32)
        if not self.store.make_link(identity.user_id, sha256_hex(token), self.now(), device_id=identity.device_id,
                                    peer=peer):
            return self._error(401, "LOGIN", texts.LOGIN)
        return self._json({"url": f"{self.origin}/auth/enroll#{token}", "expires_in": LINK_SECONDS})

    def _revoke(self, identity: Identity | None, data: dict[str, Any], peer: str) -> AuthResponse:
        if identity is None:
            return self._error(401, "LOGIN", texts.LOGIN)
        device_id = data.get("device_id")
        if type(device_id) is not int or not 0 < device_id < 2 ** 53:
            return self._error(400, "BAD_REQUEST", texts.BAD_REQUEST)
        if device_id == identity.device_id:
            return self._logout(identity, data, peer)
        if not identity.fresh:
            return self._error(403, "REVERIFY", texts.REVERIFY)
        ended = self.store.revoke(device_id, self.now(), peer=peer,
                                  only_user=None if identity.role == "owner" else identity.user_id,
                                  who=(identity.user_id, identity.user_name, identity.device_id))
        self._tell(ended)
        if not ended:
            return self._error(404, "NOT_FOUND", texts.NO_DEVICE)
        return self._json({})

    def _logout(self, identity: Identity | None, data: dict[str, Any], peer: str) -> AuthResponse:
        if identity is not None:
            self._tell(self.store.revoke(identity.device_id, self.now(), only_user=identity.user_id, action="logout",
                                         who=(identity.user_id, identity.user_name, identity.device_id), peer=peer))
        return self._json({}, extra=(self._gone(),))

    def _logout_all(self, identity: Identity | None, data: dict[str, Any], peer: str) -> AuthResponse:
        if identity is None:
            return self._error(401, "LOGIN", texts.LOGIN)
        if not identity.fresh:
            return self._error(403, "REVERIFY", texts.REVERIFY)
        self._tell(self.store.logout_all(identity.user_id, self.now(), peer=peer,
                                         who=(identity.user_id, identity.user_name, identity.device_id)))
        return self._json({}, extra=(self._gone(),))
