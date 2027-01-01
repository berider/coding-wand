
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

COOKIE = "zcba"


@dataclass
class Identity:
    user_id: int
    user_name: str
    role: str = "member"
    device_id: int = 1
    device_name: str = "测试手机"
    session_id: str = ""
    fresh: bool = False
    set_cookie: str | None = None


@dataclass
class AuthResponse:
    status: int = 200
    headers: list[tuple[str, str]] = field(default_factory=list)
    body: bytes = b""


class FakeAuth:
    MAX_BODY = 2048
    BODY_PATHS = frozenset({"/auth/enroll", "/auth/verify", "/auth/link", "/auth/revoke", "/auth/logout",
                            "/auth/logout-all"})
    cookie_name = COOKIE
    insecure_cookies = True

    def __init__(self, on_session_end: Any = None) -> None:
        self.on_session_end = on_session_end
        self.sessions: dict[str, Identity] = {}
        self.due: set[str] = set()
        self.audits: list[tuple[int, str, Any, str]] = []
        self.handled: list[dict[str, Any]] = []
        self.swept = 0
        self.codes: dict[str, str] = {}
        self.verified: list[tuple[str, Any, str]] = []
        self.answer = AuthResponse(200, [("Content-Type", "text/html; charset=utf-8")], "<p>登录页</p>".encode())

    def login(self, user_id: int, name: str, role: str = "member") -> str:
        value = f"cookie-{user_id}-{len(self.sessions) + 1}"
        self.sessions[value] = Identity(user_id=user_id, user_name=name, role=role, device_id=len(self.sessions) + 1,
                                        session_id=f"session-{user_id}-{len(self.sessions) + 1}")
        return value

    def end(self, value: str) -> None:
        identity = self.sessions.pop(value)
        if self.on_session_end is not None:
            self.on_session_end(identity.session_id)

    def check(self, headers: Any, renew: bool = True) -> Identity | None:
        found = []
        for header in headers.get_all("Cookie") or []:
            for part in header.split(";"):
                key, sep, value = part.strip().partition("=")
                if sep and key == COOKIE:
                    found.append(value.strip())
        identity = self.sessions.get(found[0]) if len(found) == 1 else None
        if identity is None or not renew or found[0] not in self.due:
            return identity
        self.due.remove(found[0])
        return replace(identity, set_cookie=f"{COOKIE}={found[0]}; Max-Age=2592000")

    def verify(self, identity: Identity, code: Any, peer: str = "") -> str:
        self.verified.append((identity.session_id, code, peer))
        said = self.codes.get(code, "wrong") if isinstance(code, str) else "wrong"
        if said == "ok":
            del self.codes[code]
        return said

    def handle(self, method: str, path: str, query: Any, headers: Any, body: bytes, peer: str) -> AuthResponse:
        self.handled.append({"method": method, "path": path, "query": query, "body": body, "peer": peer})
        return self.answer

    def audit(self, identity: Identity, action: str, detail: Any = None, peer: str = "") -> None:
        self.audits.append((identity.user_id, action, detail, peer))

    def sweep(self) -> None:
        self.swept += 1
