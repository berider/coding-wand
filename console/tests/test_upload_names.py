
from __future__ import annotations

import sys
import unittest

from tests.helpers import SRC
from zcb_console.uploads import clean_name, parse_url, url_for

try:
    sys.path.insert(0, str(SRC))
    from coding_wand.attachments import extract_uploads
    from coding_wand.transport import upload_path_is_safe
    MISSING = ""
except ImportError as exc:
    MISSING = f"the Bot's code is not importable ({exc.name})"

AWKWARD = [
    '报告 [草稿] (v2) "最终" \'单\' <b>粗 100%.txt',
    "a]b[c.pdf",
    "[x](/etc/passwd).txt",
    "%2e%2e%2Fsecret.txt",
    "..",
    "  空格  很多  .png",
    "*重要* ~~删~~ `x` _a_.txt",
    "C:\\fakepath\\照片.jpg",
    "a;b,c=d&e#f?g.txt",
    "x" * 300 + ".txt",
]


@unittest.skipIf(MISSING, MISSING)
class StoredLineReachesTheBot(unittest.TestCase):
    def test_awkward_names(self) -> None:
        for raw in AWKWARD:
            with self.subTest(raw=raw):
                name = clean_name(raw)
                url = url_for("ab/" + "A" * 24, name)
                self.assertEqual(parse_url(url), ("ab/" + "A" * 24, name))
                self.assertTrue(upload_path_is_safe(url), url)
                line = f"看附件\n[{name}]({url})"
                links, rest = extract_uploads(line, "http://127.0.0.1:9")
                self.assertEqual([(link.name, link.remote_path) for link in links], [(name, url)])
                self.assertEqual(rest, "看附件")
                for bad in "[]%<>\"\x00\n":
                    self.assertNotIn(bad, name)

    def test_name_keeps_what_does_not_break_a_link(self) -> None:
        self.assertEqual(clean_name('报告 [草稿] (v2) "最终" \'单\' <b>粗 100%.txt'),
                         "报告 _草稿_ (v2) _最终_ '单' _b_粗 100_.txt")
        self.assertEqual(clean_name("C:\\fakepath\\照片.jpg"), "照片.jpg")


if __name__ == "__main__":
    unittest.main()
