
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
from urllib.parse import quote

DIGITS = 6
STEP = 30
WINDOW = 1


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii")


def _key(secret: str) -> bytes:
    return base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)


def hotp(key: bytes, counter: int, digits: int = DIGITS) -> str:
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10 ** digits).zfill(digits)


def step_of(at: float) -> int:
    return int(at // STEP)


def code_at(secret: str, at: float) -> str:
    return hotp(_key(secret), step_of(at))


def verify(secret: str, code: object, at: float, last_step: int) -> int | None:
    given = code.encode("ascii") if isinstance(code, str) and code.isascii() else b""
    key = _key(secret)
    present = step_of(at)
    found = None
    for step in range(present - WINDOW, present + WINDOW + 1):
        if step < 0:
            continue
        same = hmac.compare_digest(hotp(key, step).encode("ascii"), given)
        if same and step > last_step:
            found = step
    return found


def otpauth_uri(secret: str, account: str, issuer: str) -> str:
    issuer, account = quote(issuer, safe=""), quote(account, safe="")
    return (f"otpauth://totp/{issuer}:{account}?secret={secret}&issuer={issuer}"
            f"&algorithm=SHA1&digits={DIGITS}&period={STEP}")
