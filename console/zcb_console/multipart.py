
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO
from urllib.parse import unquote

READ_SIZE = 64 * 1024
MAX_HEADER_BYTES = 8 * 1024
MAX_PARTS = 16


class MultipartError(Exception):
    def __init__(self, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class FilePart:
    field: str
    filename: str
    content_type: str
    path: Path
    size: int


@dataclass
class Parsed:
    fields: dict[str, str] = field(default_factory=dict)
    files: list[FilePart] = field(default_factory=list)


_BOUNDARY = re.compile(r'boundary=(?:"([^"]{1,200})"|([^\s;,]{1,200}))', re.IGNORECASE)


def boundary_of(content_type: str) -> bytes:
    if not content_type.lower().startswith("multipart/form-data"):
        raise MultipartError("not multipart/form-data")
    match = _BOUNDARY.search(content_type)
    if not match:
        raise MultipartError("no boundary")
    return (match.group(1) or match.group(2)).encode("latin-1")


def _param(header: str, name: str) -> str | None:
    star = re.search(rf"(?:^|;)\s*{name}\*\s*=\s*([^;]+)", header, re.IGNORECASE)
    if star:
        value = star.group(1).strip().strip('"')
        charset, _, rest = value.partition("''")
        try:
            return unquote(rest, encoding=charset or "utf-8", errors="strict")
        except (LookupError, UnicodeDecodeError):
            return None
    quoted = re.search(rf'(?:^|;)\s*{name}\s*=\s*"((?:[^"\\]|\\.)*)"', header, re.IGNORECASE)
    if quoted:
        value = re.sub(r"\\(.)", r"\1", quoted.group(1))
        return value.replace("%22", '"').replace("%0D", "\r").replace("%0A", "\n")
    bare = re.search(rf"(?:^|;)\s*{name}\s*=\s*([^;\s]+)", header, re.IGNORECASE)
    return bare.group(1) if bare else None


def _headers(block: bytes) -> dict[str, str]:
    headers: dict[str, str] = {}
    for line in block.split(b"\r\n"):
        if not line:
            continue
        key, sep, value = line.partition(b":")
        if not sep:
            raise MultipartError("malformed part header")
        headers[key.strip().decode("latin-1").lower()] = value.strip().decode("utf-8", "replace")
    return headers


def parse(
    source: BinaryIO,
    length: int,
    boundary: bytes,
    *,
    max_file_bytes: int,
    max_field_bytes: int = 64 * 1024,
    open_temp: Callable[[], tuple[Path, BinaryIO]],
) -> Parsed:
    result = Parsed()
    remaining = length
    buffer = b""
    eof = False

    def fill() -> bool:
        nonlocal buffer, remaining, eof
        if remaining <= 0:
            eof = True
            return False
        chunk = source.read(min(READ_SIZE, remaining))
        if not chunk:
            raise MultipartError("body ended early")
        remaining -= len(chunk)
        buffer += chunk
        return True

    opening = b"--" + boundary
    delimiter = b"\r\n--" + boundary
    created: list[Path] = []
    try:
        while True:
            index = buffer.find(opening)
            if index >= 0:
                buffer = buffer[index + len(opening):]
                break
            if len(buffer) > MAX_HEADER_BYTES:
                raise MultipartError("no opening boundary")
            if not fill():
                raise MultipartError("no opening boundary")
        while True:
            while len(buffer) < 2:
                if not fill():
                    raise MultipartError("truncated after boundary")
            if buffer.startswith(b"--"):
                break
            if not buffer.startswith(b"\r\n"):
                raise MultipartError("malformed boundary line")
            buffer = buffer[2:]
            if len(result.fields) + len(result.files) >= MAX_PARTS:
                raise MultipartError("too many parts")
            while (end := buffer.find(b"\r\n\r\n")) < 0:
                if len(buffer) > MAX_HEADER_BYTES or not fill():
                    raise MultipartError("part headers too long or truncated")
            headers = _headers(buffer[:end])
            buffer = buffer[end + 4:]
            disposition = headers.get("content-disposition", "")
            if not disposition.lower().startswith("form-data"):
                raise MultipartError("part without form-data disposition")
            name = _param(disposition, "name") or ""
            filename = _param(disposition, "filename")
            if filename is not None:
                path, handle = open_temp()
                created.append(path)
                size = 0
                with handle:
                    while True:
                        index = buffer.find(delimiter)
                        if index >= 0:
                            data, buffer = buffer[:index], buffer[index + len(delimiter):]
                        else:
                            cut = max(0, len(buffer) - (len(delimiter) - 1))
                            data, buffer = buffer[:cut], buffer[cut:]
                        size += len(data)
                        if size > max_file_bytes:
                            raise MultipartError("file too large", status=413)
                        handle.write(data)
                        if index >= 0:
                            break
                        if not fill():
                            raise MultipartError("file part truncated")
                result.files.append(FilePart(field=name, filename=filename,
                                             content_type=headers.get("content-type", "application/octet-stream"),
                                             path=path, size=size))
            else:
                while (index := buffer.find(delimiter)) < 0:
                    if len(buffer) > max_field_bytes + len(delimiter) or not fill():
                        raise MultipartError("field too large or truncated", status=413 if len(buffer) > max_field_bytes else 400)
                value, buffer = buffer[:index], buffer[index + len(delimiter):]
                if len(value) > max_field_bytes:
                    raise MultipartError("field too large", status=413)
                result.fields[name] = value.decode("utf-8", "replace")
        while remaining > 0:
            buffer = b""
            fill()
        return result
    except BaseException:
        for path in created:
            path.unlink(missing_ok=True)
        raise
