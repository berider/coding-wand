
from __future__ import annotations

import json
import logging
import os
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any

from .actions import typed_needs
from .config import BACKENDS

log = logging.getLogger("zcb_console")

MAX_BUTTONS = 40
MAX_LABEL = 20
MAX_TEXT = 4000
MAX_FILE_BYTES = 512 * 1024
KEYS = ("label", "text", "confirm", "backends")


class ButtonsError(ValueError):
    pass


def _one_line(text: str) -> bool:
    return not any(unicodedata.category(char) in ("Cc", "Cs", "Zl", "Zp") for char in text)


def check(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, list):
        raise ButtonsError("the file must be a JSON list of buttons")
    if len(data) > MAX_BUTTONS:
        raise ButtonsError(f"{len(data)} buttons; at most {MAX_BUTTONS}")
    rows = []
    for number, entry in enumerate(data, start=1):
        def bad(why: str) -> ButtonsError:
            return ButtonsError(f"entry {number}: {why}")

        if not isinstance(entry, dict):
            raise bad("not an object")
        unknown = sorted("".join(char if char.isascii() and (char.isalnum() or char in "_-") else "?" for char in key[:20])
                         for key in entry if key not in KEYS)
        if unknown:
            raise bad(f"unknown key(s) {', '.join(unknown)} (known: {', '.join(KEYS)})")
        label, text = entry.get("label"), entry.get("text")
        if not isinstance(label, str) or not 1 <= len(label.strip()) <= MAX_LABEL or not _one_line(label):
            raise bad(f"label must be 1 to {MAX_LABEL} characters on one line")
        if not isinstance(text, str):
            raise bad("text must be a string")
        text = text.replace("\r\n", "\n")
        if not text.strip() or len(text) > MAX_TEXT:
            raise bad(f"text must be 1 to {MAX_TEXT} characters")
        if any(char != "\n" and unicodedata.category(char) in ("Cc", "Cs") for char in text):
            raise bad("text must hold no control characters other than line breaks")
        confirm = entry.get("confirm", False)
        if not isinstance(confirm, bool):
            raise bad("confirm must be true or false")
        backends = entry.get("backends", list(BACKENDS))
        if not isinstance(backends, list) or not backends or any(name not in BACKENDS for name in backends):
            raise bad(f"backends must be a list of one or more of {', '.join(BACKENDS)}")
        rows.append({"label": label.strip(), "text": text, "confirm": confirm, "backends": list(backends)})
    return rows


class CustomButtons:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.lock = threading.Lock()
        self._stamp: Any = ()
        self._rows: list[dict[str, Any]] = []

    def _read(self) -> list[dict[str, Any]]:
        with open(self.path, "rb") as handle:
            raw = handle.read(MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES:
            raise ButtonsError(f"larger than {MAX_FILE_BYTES} bytes")
        try:
            data = json.loads(raw.decode("utf-8"))
        except RecursionError:
            raise ButtonsError("nested too deep") from None
        except ValueError as exc:
            raise ButtonsError(f"not valid JSON in UTF-8 ({type(exc).__name__})") from None
        return check(data)

    def rows(self) -> list[dict[str, Any]]:
        with self.lock:
            try:
                status = os.stat(self.path)
                stamp: Any = (status.st_mtime_ns, status.st_size, status.st_ino)
            except OSError:
                stamp = None
            if stamp != self._stamp:
                self._stamp = stamp
                self._rows = []
                if stamp is not None:
                    try:
                        self._rows = self._read()
                    except (ButtonsError, OSError) as exc:
                        why = str(exc) if isinstance(exc, ButtonsError) else type(exc).__name__
                        log.warning("%s gives no custom buttons: %s", self.path.name, why)
            return self._rows

    def for_conversation(self, backend: str | None, *, owner: bool) -> list[dict[str, Any]]:
        return [{"label": row["label"], "text": row["text"], "confirm": row["confirm"]} for row in self.rows()
                if backend in row["backends"] and (owner or not typed_needs(row["text"])[0])]


def put_in_place(source: Path, target: Path, *, tries: int = 40, pause: float = 0.05, sleep=time.sleep) -> None:
    for attempt in range(tries):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == tries - 1:
                raise
            sleep(pause)
