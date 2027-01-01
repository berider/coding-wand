from __future__ import annotations

import unittest

from coding_wand.files_index import PAGE, SentFile, matching, render, sent_files, unpreviewed


def message(mid: int, content: str, at: float = 1_761_280_000.0) -> dict:
    return {"id": mid, "content": content, "timestamp": at}


class FilesIndexTests(unittest.TestCase):
    def test_each_file_once_at_its_newest_mention_newest_first(self) -> None:
        messages = [
            message(30, "报告：[report1.pdf](/user_uploads/2/aa/report1.pdf)、[chart.png](/user_uploads/2/bb/chart.png)"),
            message(20, "进度：[report1.pdf](/user_uploads/2/aa/report1.pdf)"),
            message(10, "笔记 [`notes1.md`](/user_uploads/2/cc/notes1.md) 和外链 [站](https://example.com/x.png)"),
        ]
        files = sent_files(messages)
        self.assertEqual([(f.name, f.message_id) for f in files], [("report1.pdf", 30), ("chart.png", 30), ("notes1.md", 10)])

    def test_matching_takes_every_word_case_aside(self) -> None:
        files = [SentFile("Chart-横.PNG", "/user_uploads/2/a/Chart.PNG", 1, 0), SentFile("report1.pdf", "/user_uploads/2/b/report1.pdf", 1, 0)]
        self.assertEqual([f.name for f in matching(files, "chart")], ["Chart-横.PNG"])
        self.assertEqual([f.name for f in matching(files, "pdf")], ["report1.pdf"])
        self.assertEqual(matching(files, "chart 竖"), [])

    def test_links_are_written_so_server_draws_no_preview(self) -> None:
        self.assertEqual(unpreviewed("/user_uploads/2/aa/report1.pdf"), "/user_uploads/2/aa/report1%2Epdf")
        self.assertEqual(unpreviewed("/user_uploads/2/aa/README"), "/user_uploads/2/aa/README")
        self.assertEqual(unpreviewed("/user_uploads/2/a.b/README"), "/user_uploads/2/a.b/README")

    def test_pages_of_thirty(self) -> None:
        files = [SentFile(f"f{i}.png", f"/user_uploads/2/x/f{i}.png", i, 1_761_280_000.0) for i in range(65)]
        first = render(files, query="", start=0)
        self.assertTrue(first.startswith("**📎 本话题 Bot 发过的文件**（第 1–30 个，共 65 个，新的在前；再发一次同样的命令看后 30 个）"), first[:80])
        self.assertIn("\n1. [f0.png](/user_uploads/2/x/f0%2Epng) · ", first)
        self.assertNotIn("31. ", first)
        last = render(files, query="", start=60)
        self.assertIn("（第 61–65 个，共 65 个，新的在前；已到最早的一个）", last)
        self.assertEqual(render([], query="", start=0), "本话题里还没有 Bot 发过的文件。")
        self.assertEqual(render([], query="报告", start=0), "本话题里没有 Bot 发过的、名字含「报告」的文件。")
        self.assertIn("名字含「f」的文件**", render(files, query="f", start=0))
        self.assertEqual(PAGE, 30)


if __name__ == "__main__":
    unittest.main()
