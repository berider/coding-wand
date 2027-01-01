from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from test_transport import FakeApi
from coding_wand import i18n
from coding_wand.attachments import (
    MAX_DOWNLOAD_BYTES,
    MAX_UPLOAD_BYTES,
    AttachmentFetcher,
    extract_uploads,
    link_uploads,
    plan_local_paths,
    safe_filename,
)
from coding_wand.state import StateStore
from coding_wand.transport import PARTIAL_SUFFIX, upload_path_is_safe
from coding_wand.transport_server import ServerApiError, ServerTransport


class ExtractTests(unittest.TestCase):
    def test_links_are_removed_and_text_kept(self) -> None:
        content = (
            "看看这张图\n[screen.png](/user_uploads/2/ab/xYz/screen.png)\n\n\n"
            "还有 [报告 v2.pdf](/user_uploads/2/cd/QqQ/%E6%8A%A5%E5%91%8A%20v2.pdf) 谢谢"
        )
        links, text = extract_uploads(content)
        self.assertEqual([(l.name, l.remote_path) for l in links], [
            ("screen.png", "/user_uploads/2/ab/xYz/screen.png"),
            ("报告 v2.pdf", "/user_uploads/2/cd/QqQ/%E6%8A%A5%E5%91%8A%20v2.pdf"),
        ])
        self.assertEqual(text, "看看这张图\n\n还有  谢谢")

    def test_external_links_and_plain_text_are_untouched(self) -> None:
        links, text = extract_uploads("见 [文档](https://example.com/a.pdf) 和 /user_uploads/2/x/y.png")
        self.assertEqual(links, [])
        self.assertEqual(text, "见 [文档](https://example.com/a.pdf) 和 /user_uploads/2/x/y.png")

    def test_attachment_only_message_has_empty_text(self) -> None:
        links, text = extract_uploads("[](/user_uploads/2/ab/xYz/photo.jpg)")
        self.assertEqual(links[0].name, "photo.jpg")
        self.assertEqual(text, "")

    def test_safe_filename_strips_paths_and_limits_length(self) -> None:
        self.assertEqual(safe_filename("../../etc/passwd"), "passwd")
        self.assertEqual(safe_filename("a\\b\\c.txt"), "c.txt")
        self.assertEqual(safe_filename("..", fallback="f1"), "f1")
        self.assertEqual(safe_filename("图 (1).png"), "图 (1).png")
        self.assertEqual(safe_filename("x" * 200 + ".png")[-4:], ".png")
        self.assertLessEqual(len(safe_filename("x" * 200 + ".png")), 120)
        self.assertEqual(safe_filename("x" * 200 + ".png"), "x" * 116 + ".png")

    def test_a_long_chinese_name_still_fits_a_file_system_with_what_is_added_to_it(self) -> None:
        from coding_wand.attachments import UploadLink, plan_local_paths
        from coding_wand.transport import PARTIAL_SUFFIX
        long = "报" * 83 + ".pdf"
        name = safe_filename(long)
        self.assertTrue(name.endswith(".pdf") and name.startswith("报" * 60), name)
        self.assertLessEqual(len(name.encode()), 200)
        self.assertEqual(safe_filename("图" * 100), "图" * 66)
        with tempfile.TemporaryDirectory() as temporary:
            links = [UploadLink(name=long, remote_path=f"/user_uploads/1/ab/{number}.pdf") for number in range(2)]
            paths = plan_local_paths(Path(temporary), "s1", 7, links)
            self.assertEqual(len({path.name for path in paths}), 2)
            for path in paths:
                self.assertLessEqual(len((path.name + PARTIAL_SUFFIX).encode()), 255)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.with_name(path.name + PARTIAL_SUFFIX).write_bytes(b"made up")
        self.assertEqual(safe_filename("a/b*c?.tar.gz"), "b_c_.tar.gz")

    def test_plan_local_paths_numbers_duplicates(self) -> None:
        links, _ = extract_uploads(
            "[a.png](/user_uploads/2/1/x/a.png) [a.png](/user_uploads/2/2/y/a.png) [A.PNG](/user_uploads/2/3/z/A.PNG)"
        )
        paths = plan_local_paths(Path("/data/attachments"), "sess", 42, links)
        self.assertEqual(
            [str(p) for p in paths],
            [
                "/data/attachments/inbound/sess/42/a.png",
                "/data/attachments/inbound/sess/42/a-2.png",
                "/data/attachments/inbound/sess/42/A-3.PNG",
            ],
        )


class AbsoluteUploadTests(unittest.TestCase):

    SITE = "https://chat.example.test"

    def extract(self, content: str, site: str | None = SITE) -> tuple[list[tuple[str, str]], str]:
        links, text = extract_uploads(content, site)
        return [(l.name, l.remote_path) for l in links], text

    def test_a_markdown_link_with_an_absolute_target_is_an_upload(self) -> None:
        found, text = self.extract("看这个 [报告.pdf](https://chat.example.test/user_uploads/2/ab/Q/%E6%8A%A5%E5%91%8A.pdf) 谢谢")
        self.assertEqual(found, [("报告.pdf", "/user_uploads/2/ab/Q/%E6%8A%A5%E5%91%8A.pdf")])
        self.assertEqual(text, "看这个  谢谢")

    def test_a_bare_url_is_an_upload_named_after_its_last_segment(self) -> None:
        found, text = self.extract("看 https://chat.example.test/user_uploads/2/ab/Q/%E6%8A%A5%E5%91%8A.pdf，谢谢")
        self.assertEqual(found, [("报告.pdf", "/user_uploads/2/ab/Q/%E6%8A%A5%E5%91%8A.pdf")])
        self.assertEqual(text, "看 ，谢谢")
        found, text = self.extract("见 https://chat.example.test/user_uploads/2/cd/R/a.png. 和 <https://chat.example.test/user_uploads/2/ef/S/b.txt>")
        self.assertEqual(found, [("a.png", "/user_uploads/2/cd/R/a.png"), ("b.txt", "/user_uploads/2/ef/S/b.txt")])
        self.assertEqual(text, "见 . 和")

    def test_both_forms_mix_with_a_relative_link_and_a_file_counts_once(self) -> None:
        found, text = self.extract(
            "一 [a.png](/user_uploads/2/ab/x/a.png)\n"
            "二 [b.txt](https://chat.example.test/user_uploads/2/cd/y/b.txt)\n"
            "三 https://chat.example.test/user_uploads/2/ef/z/c.zip\n"
            "又一次 https://chat.example.test/user_uploads/2/ab/x/a.png 和 [b](https://chat.example.test/user_uploads/2/cd/y/b.txt)"
        )
        self.assertEqual(found, [
            ("a.png", "/user_uploads/2/ab/x/a.png"),
            ("b.txt", "/user_uploads/2/cd/y/b.txt"),
            ("c.zip", "/user_uploads/2/ef/z/c.zip"),
        ])
        self.assertEqual(text, "一 \n二 \n三 \n又一次  和")

    def test_another_host_or_no_known_server_is_left_alone(self) -> None:
        for content in (
            "[a.png](https://other.example.test/user_uploads/2/ab/x/a.png)",
            "https://other.example.test/user_uploads/2/ab/x/a.png",
            "https://chat.example.test.other.example/user_uploads/2/ab/x/a.png",
            "https://chat.example.test:8443/user_uploads/2/ab/x/a.png",
            "https://chat.example.test/api/v1/users 和 [x](https://chat.example.test/#narrow)",
            "ftp://chat.example.test/user_uploads/2/ab/x/a.png",
        ):
            self.assertEqual(self.extract(content), ([], content))
        self.assertEqual(self.extract("https://chat.example.test/user_uploads/2/ab/x/a.png", site=None),
                         ([], "https://chat.example.test/user_uploads/2/ab/x/a.png"))

    def test_host_case_and_scheme_do_not_matter(self) -> None:
        found, _ = self.extract(
            "[a](http://Chat.Example.TEST/user_uploads/2/ab/x/a.png) HTTPS://CHAT.example.test/user_uploads/2/cd/y/b.png",
            site="https://chat.example.test",
        )
        self.assertEqual(found, [("a", "/user_uploads/2/ab/x/a.png"), ("b.png", "/user_uploads/2/cd/y/b.png")])
        found, _ = self.extract("https://chat.example.test/user_uploads/2/ab/x/a.png", site="http://CHAT.EXAMPLE.TEST")
        self.assertEqual(found, [("a.png", "/user_uploads/2/ab/x/a.png")])

    def test_the_server_url_comes_from_the_client(self) -> None:
        api = FakeApi()
        api.base_url = "https://chat.example.test/api/"
        self.assertEqual(ServerTransport(api).server_url, "https://chat.example.test")
        self.assertIsNone(ServerTransport(FakeApi()).server_url)


class BareUrlEdgeTests(unittest.TestCase):

    SITE = "https://chat.example.test"
    URL = "https://chat.example.test/user_uploads/2/ab/x"

    def extract(self, content: str) -> tuple[list[tuple[str, str]], str]:
        links, text = extract_uploads(content, self.SITE)
        return [(l.name, l.remote_path) for l in links], text

    def test_cjk_text_may_touch_the_url_on_either_side(self) -> None:
        self.assertEqual(self.extract(f"看{self.URL}/a.png这张图"),
                         ([("a.png", "/user_uploads/2/ab/x/a.png")], "看这张图"))
        for after in ("。", "，", "）", "这张图", "'s", ". 好", "?"):
            with self.subTest(after=after):
                self.assertEqual(self.extract(f"见 {self.URL}/a.png{after}"),
                                 ([("a.png", "/user_uploads/2/ab/x/a.png")], f"见 {after}".strip()))

    def test_a_bare_url_ends_at_the_first_extension_the_name_cannot_go_on_from(self) -> None:
        u = "/user_uploads/2/ab/x"
        for content, found, rest in (
            (f"{self.URL}/a.png和b.txt", [("a.png", f"{u}/a.png")], "和b.txt"),
            (f"{self.URL}/a.png,b.png", [("a.png", f"{u}/a.png")], ",b.png"),
            (f"{self.URL}/a.png;x.y", [("a.png", f"{u}/a.png")], ";x.y"),
            (f"{self.URL}/x.png,see.notes.txt", [("x.png", f"{u}/x.png")], ",see.notes.txt"),
            (f"{self.URL}/x.png, then see notes.txt", [("x.png", f"{u}/x.png")], ", then see notes.txt"),
            (f"{self.URL}/a.tar.gz", [("a.tar.gz", f"{u}/a.tar.gz")], ""),
            (f"{self.URL}/报告.v2.final.pdf这份", [("报告.v2.final.pdf", f"{u}/报告.v2.final.pdf")], "这份"),
            (f"{self.URL}/v1.2-rc.tar.gz。", [("v1.2-rc.tar.gz", f"{u}/v1.2-rc.tar.gz")], "。"),
            (f"{self.URL}/x.png...", [("x.png", f"{u}/x.png")], "..."),
            (f"{self.URL}/x.png?x=1.5", [("x.png", f"{u}/x.png")], "?x=1.5"),
            (f"{self.URL}/a.png{self.URL}/b.png", [("a.png", f"{u}/a.png"), ("b.png", f"{u}/b.png")], ""),
            (f"{self.URL}/README{self.URL}/b.png", [("README", f"{u}/README"), ("b.png", f"{u}/b.png")], ""),
            (f"{self.URL}/a.pnghttps://other.example.test/user_uploads/2/c.png和",
             [("a.png", f"{u}/a.png")], "https://other.example.test/user_uploads/2/c.png和"),
            (f"{self.URL}/第1.5版方案.pdf", [("第1.5", f"{u}/第1.5")], "版方案.pdf"),
        ):
            with self.subTest(content=content):
                self.assertEqual(self.extract(content), (found, rest))

    def test_a_raw_non_ascii_name_ends_at_its_extension(self) -> None:
        self.assertEqual(self.extract(f"{self.URL}/截图.png这张"),
                         ([("截图.png", "/user_uploads/2/ab/x/截图.png")], "这张"))
        self.assertEqual(self.extract(f"{self.URL}/截图 1.png"),
                         ([], f"{self.URL}/截图 1.png"))

    def test_a_name_without_an_extension(self) -> None:
        self.assertEqual(self.extract(f"{self.URL}/README，看看"),
                         ([("README", "/user_uploads/2/ab/x/README")], "，看看"))
        self.assertEqual(self.extract(f"{self.URL}/README. 好"),
                         ([("README", "/user_uploads/2/ab/x/README")], ". 好"))
        self.assertEqual(self.extract(f"{self.URL}/说明这个文件"), ([], f"{self.URL}/说明这个文件"))

    def test_a_markdown_link_with_a_title(self) -> None:
        self.assertEqual(self.extract(f'看 [图]({self.URL}/a.png "标题") 和 [b](/user_uploads/2/cd/y/b.txt \'t\')'),
                         ([("图", "/user_uploads/2/ab/x/a.png"), ("b", "/user_uploads/2/cd/y/b.txt")], "看  和"))

    def test_absolute_links_in_code_stay_and_relative_ones_keep_todays_behaviour(self) -> None:
        for content in (f"`{self.URL}/a.png`", f"```\n{self.URL}/a.png\n[a]({self.URL}/a.png)\n```",
                        f"`[a]({self.URL}/a.png)`"):
            self.assertEqual(self.extract(content), ([], content))
        found, _ = self.extract("```\n[b.txt](/user_uploads/2/cd/y/b.txt)\n```")
        self.assertEqual(found, [("b.txt", "/user_uploads/2/cd/y/b.txt")])

    def test_the_authority_must_be_just_host_and_port(self) -> None:
        for url in ("https://evil.test@chat.example.test/user_uploads/2/ab/x/a.png",
                    "https://evil.test\\@chat.example.test/user_uploads/2/ab/x/a.png",
                    "https://u:p@chat.example.test/user_uploads/2/ab/x/a.png"):
            for content in (url, f"[a]({url})", f"<{url}>"):
                with self.subTest(content=content):
                    self.assertEqual(self.extract(content), ([], content))


class UploadPathTests(unittest.TestCase):

    BAD = (
        "/user_uploads/../api/v1/users/me", "/user_uploads/./x", "/user_uploads/%2e%2e/api/v1/users/me",
        "/user_uploads/%2E%2e/api/v1/users/me", "/user_uploads/2/.%2e/%2e%2e/api/v1/messages",
        "/user_uploads/%252e%252e/api/v1/users/me",
        "/user_uploads/2/ab%2f..%2f..%2fapi", "/user_uploads/2/ab%5c..%5capi", "/user_uploads/2/a\\b",
        "/user_uploads/2/a\x00b", "/user_uploads/2/a%00b", "/user_uploads/2/a%0ab", "/api/v1/users/me",
        "/user_uploads%2f..%2fapi", "/user_uploads/..;/api/v1/users/me", "/user_uploads/2/.;x/a.png",
        "/user_uploads/..%3B/api/v1/users/me", "/user_uploads/%2e%2e%3bjsessionid=1/api",
    )

    def test_the_rule(self) -> None:
        for path in ("/user_uploads/2/ab/x/a.png", "/user_uploads/2/ab/x/%E6%88%AA%E5%9B%BE.png",
                     "/user_uploads/2/ab/x/截图.png", "/user_uploads/2/ab/x/a..b.txt", "/user_uploads/2/ab/x/50%25.txt",
                     "/user_uploads/2/ab/x/a;b.txt", "/user_uploads/2/ab/x/..a;.txt"):
            self.assertTrue(upload_path_is_safe(path), path)
        for path in self.BAD:
            self.assertFalse(upload_path_is_safe(path), path)

    def test_such_links_are_not_taken_as_uploads(self) -> None:
        for path in self.BAD:
            if not path.startswith("/user_uploads/") or "\x00" in path or "\\" in path:
                continue
            for content in (f"[x]({path})", f"[x](https://chat.example.test{path})",
                            f"https://chat.example.test{path}"):
                with self.subTest(content=content):
                    links, text = extract_uploads(content, "https://chat.example.test")
                    self.assertEqual((links, text), ([], content))


class SameStemTests(unittest.TestCase):

    def test_a_png_and_a_webp_get_separate_paths_in_either_order(self) -> None:
        for names, expected in (
            (["a.png", "a.webp"], ["a.png", "a-2.webp"]),
            (["a.webp", "a.png"], ["a.webp", "a-2.png"]),
            (["a.png", "a.jpg"], ["a.png", "a-2.jpg"]),
            (["a.png", "a.png"], ["a.png", "a-2.png"]),
            (["a.txt", "a.webp"], ["a.txt", "a.webp"]),
        ):
            links, _ = extract_uploads(" ".join(f"[{n}](/user_uploads/2/{i}/x/{n})" for i, n in enumerate(names)))
            paths = plan_local_paths(Path("/data/attachments"), "sess", 42, links)
            self.assertEqual([p.name for p in paths], expected, names)


class LinkUploadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "work"
        self.cwd = self.root / "proj"
        self.cwd.mkdir(parents=True)

    def file(self, name: str, size: int = 4) -> Path:
        path = self.cwd / name
        with path.open("wb") as handle:
            handle.truncate(size)
        return path

    def link(self, text: str, written: list[Path]) -> tuple[str, list[str], int]:
        return link_uploads(text, written=[str(p) for p in written], cwd=str(self.cwd), roots=[self.root])

    def test_forms_of_a_local_target(self) -> None:
        pack = self.file("pack.zip")
        text, paths, used = self.link(
            f"[a]({pack}) [b](pack.zip) [c](<{pack}>) [d](file://{pack}) ![e](./pack.zip)", [pack],
        )
        self.assertEqual(text, "[a](zcb-upload:0) [b](zcb-upload:0) [c](zcb-upload:0) [d](zcb-upload:0) ![e](zcb-upload:0)")
        self.assertEqual((paths, used), ([str(pack)], 4))

    def test_what_is_left_alone(self) -> None:
        pack = self.file("pack.zip")
        text = (
            "[站](example.com) [页](https://example.com/pack.zip) [传](/user_uploads/2/ab/x.zip) "
            f"[话](#narrow/channel/4) [无]({self.cwd}/missing.zip) `[码]({pack})`\n```\n[块]({pack})\n```"
        )
        self.assertEqual(self.link(text, [pack]), (text, [], 0))

    def test_why_a_linked_file_is_not_uploaded(self) -> None:
        old = self.file("old.txt")
        empty = self.file("empty.txt", 0)
        huge = self.file("huge.bin", MAX_UPLOAD_BYTES + 1)
        outside = Path(self.tmp.name) / "outside.txt"
        outside.write_text("x")
        text, paths, _ = self.link(
            f"[旧](old.txt) [空](empty.txt) [大](huge.bin) [外]({outside})", [empty, huge, outside],
        )
        self.assertEqual(paths, [])
        self.assertEqual(text, (
            "旧（`old.txt`，不是本轮新建的，未上传；可用 `/send old.txt` 取） "
            "空（`empty.txt`，空文件，未上传） "
            "大（`huge.bin`，100.0 MB，超过单个 100 MB 上限，未上传） "
            f"外（`{outside}`，不在工作区，未上传）"
        ))
        self.assertTrue(old.exists())

    def test_the_turn_total_is_shared(self) -> None:
        from coding_wand import attachments as module
        default = module.MAX_TURN_UPLOAD_BYTES
        module.MAX_TURN_UPLOAD_BYTES = 50 * 1024 * 1024
        try:
            big = [self.file(f"b{i}.bin", 20 * 1024 * 1024) for i in range(3)]
            text, paths, used = self.link("[1](b0.bin) [2](b1.bin) [3](b2.bin)", big)
            self.assertEqual(paths, [str(big[0]), str(big[1])])
            self.assertEqual(used, 40 * 1024 * 1024)
            self.assertIn("3（`b2.bin`，本轮上传合计超过 50 MB，未上传；可用 `/send b2.bin` 取）", text)
        finally:
            module.MAX_TURN_UPLOAD_BYTES = default


class TusUploadTests(unittest.TestCase):

    def setUp(self) -> None:
        from coding_wand import transport_server as module
        self.module = module
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "big.bin"
        self.path.write_bytes(b"x" * (module.TUS_THRESHOLD_BYTES + 3))

    def _client(self, patches, result_url="/user_uploads/2/ab/x/big.bin"):
        import types
        requests_seen = patches
        location = "https://chat.example.com/api/v1/tus/2/ab/x/big.bin"
        size = self.path.stat().st_size

        class Resp:
            def __init__(self, status, headers=None, body=None):
                self.status_code = status; self.headers = headers or {}; self._body = body or {}; self.text = ""
            def json(self): return self._body

        class Session:
            def request(self, method, url, **kwargs):
                requests_seen.append((method, url, kwargs.get("headers", {}).get("Upload-Offset")))
                if method == "POST":
                    return Resp(201, {"Location": "/api/v1/tus/2/ab/x/big.bin"})
                offset = int(kwargs["headers"]["Upload-Offset"]) + len(kwargs["data"])
                body = {"url": result_url} if offset >= size else {}
                return Resp(204, {"Upload-Offset": str(offset)}, body)

        client = types.SimpleNamespace(
            base_url="https://chat.example.com/api/", email="bot@example.com",
            api_key="key", session=Session(), ensure_session=lambda: None,
        )
        return self.module.ServerTransport(client, sleep=lambda _: None)

    def test_large_file_goes_through_tus_and_returns_the_user_uploads_url(self) -> None:
        seen: list = []
        transport = self._client(seen)
        url, name = transport.upload(self.path)
        self.assertEqual(url, "/user_uploads/2/ab/x/big.bin")
        self.assertEqual(name, "big.bin")
        self.assertEqual(seen[0][0], "POST")
        self.assertTrue(all(m == "PATCH" for m, _, _ in seen[1:]))
        offsets = [o for _, _, o in seen[1:]]
        self.assertEqual(offsets[0], "0")


class DownloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.files: dict[str, bytes] = {"/user_uploads/2/ab/x/a.bin": b"hello world"}
        self.fetched: list[str] = []
        self.failures: dict[str, Exception] = {}

        def fetch(path: str):
            self.fetched.append(path)
            if path in self.failures:
                raise self.failures[path]
            if path not in self.files:
                raise ServerApiError("HTTP_404", "not found", status=404)
            data = self.files[path]
            for i in range(0, len(data), 4):
                yield data[i : i + 4]

        self.transport = ServerTransport(FakeApi(), sleep=lambda _: None, fetch=fetch)
        self.state = StateStore(self.root / "state.sqlite3")
        self.state.initialize()
        self.session = self.state.create_session(
            owner_user_id=8, stream_id=4, topic="t", created_by_message_id=1, backend="claude", cwd="/tmp"
        )

    def test_download_streams_to_file_and_enforces_cap(self) -> None:
        target = self.root / "in" / "a.bin"
        size = self.transport.download("/user_uploads/2/ab/x/a.bin", target, max_bytes=100)
        self.assertEqual(size, 11)
        self.assertEqual(target.read_bytes(), b"hello world")
        with self.assertRaises(ServerApiError) as caught:
            self.transport.download("/user_uploads/2/ab/x/a.bin", self.root / "big.bin", max_bytes=5)
        self.assertEqual(caught.exception.code, "UPLOAD_TOO_LARGE")
        self.assertFalse((self.root / "big.bin").exists())
        self.assertFalse((self.root / ("big.bin" + PARTIAL_SUFFIX)).exists())

    def test_download_refuses_foreign_paths(self) -> None:
        for bad in ("/api/v1/users", "/user_uploads/../etc", "https://evil/user_uploads/x", *UploadPathTests.BAD):
            with self.assertRaises(ServerApiError):
                self.transport.download(bad, self.root / "x", max_bytes=10)
        self.assertEqual(self.fetched, [])

    def test_fetcher_marks_ready_and_failed_rows(self) -> None:
        ok = self.state.add_attachment(
            session_id=self.session["id"], message_id=7, original_name="a.bin",
            local_path=str(self.root / "in" / "a.bin"), remote_path="/user_uploads/2/ab/x/a.bin",
        )
        missing = self.state.add_attachment(
            session_id=self.session["id"], message_id=7, original_name="gone.txt",
            local_path=str(self.root / "in" / "gone.txt"), remote_path="/user_uploads/2/ab/y/gone.txt",
        )
        fetcher = AttachmentFetcher(state=self.state, transport=self.transport)
        rows = fetcher.fetch(self.state.pending_attachments(self.session["id"]))
        self.assertEqual([(r["id"], r["status"]) for r in rows], [(ok["id"], "ready"), (missing["id"], "failed")])
        self.assertEqual(rows[0]["size_bytes"], 11)
        self.assertIn("HTTP_404", rows[1]["error"])
        block = AttachmentFetcher.prompt_block(rows)
        self.assertIn(f"- {self.root / 'in' / 'a.bin'}（原名 a.bin，11 B）", block)
        self.assertIn("- gone.txt：下载失败", block)
        english = AttachmentFetcher.prompt_block(rows, "en")
        self.assertIn("Attachments the user sent with the message", english)
        self.assertIn(f"- {self.root / 'in' / 'a.bin'} (originally a.bin, 11 B)", english)
        self.assertIn("- gone.txt: download failed, cannot be read (", english)
        self.assertEqual(AttachmentFetcher.notice(rows), "已附上 1 个附件，1 个附件下载失败：服务器上找不到这个文件（可能已被删除）")
        again = fetcher.fetch(rows)
        self.assertEqual([r["status"] for r in again], ["ready", "failed"])
        self.assertEqual(self.fetched.count("/user_uploads/2/ab/x/a.bin"), 1)

    def record(self, message_id: int, links: list) -> list[dict]:
        paths = plan_local_paths(self.root / "att", self.session["id"], message_id, links)
        for link, path in zip(links, paths):
            self.state.add_attachment(
                session_id=self.session["id"], message_id=message_id, original_name=link.name,
                local_path=str(path), remote_path=link.remote_path,
            )
        return AttachmentFetcher(state=self.state, transport=self.transport).fetch(
            self.state.pending_attachments(self.session["id"]))

    def test_a_png_shrunk_to_webp_and_a_real_webp_keep_their_own_files(self) -> None:
        from PIL import Image

        picture = Image.new("RGB", (64, 64))
        picture.putdata([((x * 4) % 256, (y * 4) % 256, 90) for y in range(64) for x in range(64)])
        with tempfile.TemporaryFile() as handle:
            picture.save(handle, "PNG")
            handle.seek(0)
            png = handle.read()
        self.files["/user_uploads/2/ab/p/a.png"] = png
        self.files["/user_uploads/2/cd/w/a.webp"] = b"RIFF-not-really-webp"
        self.files["/user_uploads/2/ef/q/a.png"] = png
        links, _ = extract_uploads(
            "[a.png](/user_uploads/2/ab/p/a.png) [a.webp](/user_uploads/2/cd/w/a.webp) [a.png](/user_uploads/2/ef/q/a.png)")
        rows = self.record(7, links)
        self.assertEqual([r["status"] for r in rows], ["ready"] * 3)
        paths = [Path(r["local_path"]) for r in rows]
        self.assertEqual(len(set(paths)), 3, paths)
        self.assertTrue(all(p.is_file() for p in paths))
        self.assertEqual(paths[1].read_bytes(), b"RIFF-not-really-webp")
        for converted in (paths[0], paths[2]):
            with Image.open(converted) as image:
                self.assertEqual((converted.suffix, image.format, image.size), (".webp", "WEBP", (64, 64)))
        self.assertEqual([p.name for p in paths], ["a.webp", "a-2.webp", "a-3.webp"])

    def test_the_download_cap_defaults_to_the_upload_cap(self) -> None:
        self.assertEqual(MAX_DOWNLOAD_BYTES, MAX_UPLOAD_BYTES)
        self.assertEqual(MAX_DOWNLOAD_BYTES, 100 * 1024 * 1024)

    def test_a_failed_download_says_why(self) -> None:
        from coding_wand import attachments as module

        module.MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024
        self.addCleanup(setattr, module, "MAX_DOWNLOAD_BYTES", MAX_DOWNLOAD_BYTES)

        class ReadTimeout(OSError):
            pass

        def too_big():
            yield b"\0" * (module.MAX_DOWNLOAD_BYTES + 1)

        self.failures["/user_uploads/2/ab/t/slow.bin"] = ReadTimeout("Read timed out. (read timeout=120)")
        self.failures["/user_uploads/2/ab/r/secret.pdf"] = ServerApiError("HTTP_403", "download failed", status=403)
        self.failures["/user_uploads/2/ab/s/other.pdf"] = ServerApiError("HTTP_401", "download failed", status=401)
        self.files["/user_uploads/2/ab/x/a.bin"] = b"hello world"
        links, _ = extract_uploads(
            "[big.mov](/user_uploads/2/ab/b/big.mov) [slow.bin](/user_uploads/2/ab/t/slow.bin) "
            "[secret.pdf](/user_uploads/2/ab/r/secret.pdf) [other.pdf](/user_uploads/2/ab/s/other.pdf) "
            "[a.bin](/user_uploads/2/ab/x/a.bin)")
        original = self.transport._fetch
        self.transport._fetch = lambda path: too_big() if path.endswith("big.mov") else original(path)
        rows = self.record(8, links)
        self.assertEqual([r["status"] for r in rows], ["failed"] * 4 + ["ready"])
        self.assertEqual(
            AttachmentFetcher.notice(rows),
            "已附上 1 个附件，4 个附件下载失败：1 个超过 50 MB 的下载上限，1 个下载超时，"
            "2 个服务器拒绝下载（Bot 没有这个文件的访问权限）",
        )
        self.assertEqual(AttachmentFetcher.notice(rows[:1]), "1 个附件下载失败：超过 50 MB 的下载上限")
        self.assertEqual(AttachmentFetcher.notice([{"status": "failed", "error": "ValueError: odd"}]),
                         "1 个附件下载失败：下载出错")
        with i18n.use("en"):
            self.assertEqual(
                AttachmentFetcher.notice(rows[:2]),
                "attachments that failed to download: 2 (1 over the 50 MB download limit, 1 timed out)",
            )

    def test_a_file_named_timeout_that_is_missing_is_not_a_timeout(self) -> None:
        links, _ = extract_uploads("[Timeout.txt](/user_uploads/2/ab/t/Timeout.txt) [x](/user_uploads/2/ab/t/timed%20out.log)")
        rows = self.record(9, links)
        self.assertEqual(AttachmentFetcher.notice(rows), "2 个附件下载失败：服务器上找不到这个文件（可能已被删除）")
        self.assertEqual(AttachmentFetcher.notice(
            [{"status": "failed", "error": "ConnectTimeout: HTTPSConnectionPool(host='h', port=443)"},
             {"status": "failed", "error": "ConnectionError: refused"},
             {"status": "failed", "error": "ServerApiError: HTTP_502: download failed for /user_uploads/2/Timeout"}]),
            "3 个附件下载失败：1 个下载超时，2 个连不上服务器")

    def test_a_read_that_stalls_is_a_timeout_and_a_path_never_decides(self) -> None:
        class ConnectionError(OSError):
            pass

        self.failures["/user_uploads/2/ab/s/slow.bin"] = ConnectionError(
            "HTTPSConnectionPool(host='chat.example.test', port=443): Read timed out.")
        self.failures["/user_uploads/2/ab/d/down.bin"] = ConnectionError(
            "HTTPSConnectionPool(host='chat.example.test', port=443): Max retries exceeded with url: "
            "/user_uploads/2/ab/d/timed%20out.bin (Caused by NewConnectionError('refused'))")
        links, _ = extract_uploads("[slow.bin](/user_uploads/2/ab/s/slow.bin) "
                                   "[ReadTimeout-trace.png](/user_uploads/2/ab/t/ReadTimeout-trace.png) "
                                   "[down.bin](/user_uploads/2/ab/d/down.bin)")
        rows = self.record(11, links)
        self.assertEqual(AttachmentFetcher.notice(rows),
                         "3 个附件下载失败：1 个下载超时，1 个服务器上找不到这个文件（可能已被删除），1 个连不上服务器")

    def test_a_download_or_a_conversion_does_not_write_over_another_attachment(self) -> None:
        from PIL import Image

        picture = Image.new("RGB", (64, 64))
        picture.putdata([((x * 4) % 256, (y * 4) % 256, 90) for y in range(64) for x in range(64)])
        with tempfile.TemporaryFile() as handle:
            picture.save(handle, "PNG")
            handle.seek(0)
            png = handle.read()
        self.files["/user_uploads/2/ab/p/a.png.part"] = b"first"
        self.files["/user_uploads/2/ab/q/a.webp.part"] = b"second"
        self.files["/user_uploads/2/ab/r/a.png"] = png
        links, _ = extract_uploads("[a.png.part](/user_uploads/2/ab/p/a.png.part) "
                                   "[a.webp.part](/user_uploads/2/ab/q/a.webp.part) [a.png](/user_uploads/2/ab/r/a.png)")
        rows = self.record(10, links)
        self.assertEqual([r["status"] for r in rows], ["ready"] * 3)
        self.assertEqual([Path(r["local_path"]).read_bytes()[:6] for r in rows[:2]], [b"first", b"second"])
        self.assertEqual(Path(rows[2]["local_path"]).name, "a.webp")


if __name__ == "__main__":
    unittest.main()
