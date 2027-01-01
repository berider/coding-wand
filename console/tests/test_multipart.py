from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

from zcb_console import multipart


class Reader(io.BytesIO):

    def __init__(self, data: bytes, step: int) -> None:
        super().__init__(data)
        self.step = step

    def read(self, size: int = -1) -> bytes:
        return super().read(min(self.step, size if size >= 0 else self.step))


def body(boundary: str, parts: list[tuple[str, bytes]]) -> bytes:
    out = b"preamble\r\n"
    for headers, data in parts:
        out += f"--{boundary}\r\n{headers}\r\n\r\n".encode("utf-8") + data + b"\r\n"
    return out + f"--{boundary}--\r\nepilogue".encode()


class MultipartTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.count = 0

    def open_temp(self):
        self.count += 1
        path = Path(self.tmp.name) / f"part{self.count}"
        return path, open(path, "wb")

    def parse(self, data: bytes, boundary: str = "XyZ", step: int = 7, max_file: int = 10_000):
        return multipart.parse(Reader(data, step), len(data), boundary.encode(), max_file_bytes=max_file,
                               open_temp=self.open_temp)

    def test_file_and_field_across_small_reads(self) -> None:
        content = b"line one --XyZ is not a boundary without CRLF before it\r\n-XyZ\r\n" + bytes(range(256)) * 20
        data = body("XyZ", [
            ('Content-Disposition: form-data; name="note"', "Ada 2030".encode()),
            ('Content-Disposition: form-data; name="/tmp/x"; filename="报告 %22a%22.txt"\r\nContent-Type: text/plain',
             content),
        ])
        for step in (1, 3, 7, 64, 100_000):
            self.count = 0
            parsed = self.parse(data, step=step)
            self.assertEqual(parsed.fields, {"note": "Ada 2030"})
            self.assertEqual(len(parsed.files), 1)
            part = parsed.files[0]
            self.assertEqual(part.filename, '报告 "a".txt')
            self.assertEqual(part.path.read_bytes(), content)
            self.assertEqual(part.size, len(content))

    def test_rfc5987_filename(self) -> None:
        data = body("b", [("Content-Disposition: form-data; name=f; filename*=UTF-8''%E4%BE%BF%E6%9D%A1.txt", b"x")])
        self.assertEqual(self.parse(data, "b").files[0].filename, "便条.txt")

    def test_file_over_limit_is_refused_and_removed(self) -> None:
        data = body("b", [('Content-Disposition: form-data; name="f"; filename="big.bin"', b"z" * 5000)])
        with self.assertRaises(multipart.MultipartError) as caught:
            self.parse(data, "b", max_file=1000)
        self.assertEqual(caught.exception.status, 413)
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [])

    def test_truncated_body(self) -> None:
        data = body("b", [('Content-Disposition: form-data; name="f"; filename="a"', b"abc" * 100)])
        cut = data[: len(data) // 2]
        with self.assertRaises(multipart.MultipartError):
            multipart.parse(io.BytesIO(cut), len(data), b"b", max_file_bytes=10_000, open_temp=self.open_temp)
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [])

    def test_oversized_headers_and_fields(self) -> None:
        data = b"--b\r\nX-Pad: " + b"a" * 20_000 + b"\r\n\r\nx\r\n--b--"
        with self.assertRaises(multipart.MultipartError):
            self.parse(data, "b")
        data = body("b", [('Content-Disposition: form-data; name="f"', b"v" * 100_000)])
        with self.assertRaises(multipart.MultipartError) as caught:
            self.parse(data, "b")
        self.assertEqual(caught.exception.status, 413)

    def test_boundary_of(self) -> None:
        self.assertEqual(multipart.boundary_of('multipart/form-data; boundary="a b"'), b"a b")
        self.assertEqual(multipart.boundary_of("multipart/form-data; charset=utf-8; boundary=xyz"), b"xyz")
        with self.assertRaises(multipart.MultipartError):
            multipart.boundary_of("application/json")


if __name__ == "__main__":
    unittest.main()
