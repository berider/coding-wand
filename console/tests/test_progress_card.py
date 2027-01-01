
from __future__ import annotations

import sys
import unittest

from tests.helpers import SRC
from zcb_console.chat import is_progress_card

try:
    sys.path.insert(0, str(SRC))
    from coding_wand import i18n
    from coding_wand.claude_runner import TaskItem
    from coding_wand.i18n import tr
    from coding_wand.progress import AskCard, ProgressReporter
    MISSING = ""
except ImportError as exc:
    MISSING = f"the Bot's code is not importable ({exc.name})"


class Transport:

    def __init__(self) -> None:
        self.posted: list[str] = []
        self.edited: list[str] = []
        self.texts: list[str] = []

    def send(self, *, stream_id: int, topic: str, content: str) -> int:
        self.posted.append(content)
        return len(self.posted)

    def edit(self, *, message_id: int, content: str) -> None:
        self.edited.append(content)

    def send_text(self, *, stream_id: int, topic: str, content: str) -> list[int]:
        self.texts.append(content)
        return [100 + len(self.texts)]


@unittest.skipIf(MISSING, MISSING)
class ProgressCardTests(unittest.TestCase):
    def card(self, language: str, label: str, **options) -> Transport:
        transport = Transport()
        with i18n.use(language):
            reporter = ProgressReporter(transport, stream_id=1, topic="甲", label=tr(label, agent="Claude Code"),
                                        flush_seconds=0.01, thinking_seconds=0.01, ref="1a2b3c4d", **options)
            reporter.note("开始了")
            reporter.meta("opus-5.5 · 12%")
            reporter.activity("**Bash** ls -la")
            reporter.activity("**Read** notes.txt")
            reporter.progress("先看目录，再改文件。\n\n```python\nprint('x')\n```")
            reporter.tasks((TaskItem("1", "读代码", "completed"), TaskItem("2", "写测试", "in_progress")))
            reporter.thinking(1200)
            reporter.activity("**Edit** notes.txt")
            reporter.close()
        return transport

    def test_every_post_and_edit_of_a_real_card_is_recognised(self) -> None:
        for language in ("zh", "en"):
            for label in ("{agent}", "{agent} · 压缩上下文", "{agent} · 代码审查"):
                transport = self.card(language, label)
                texts = transport.posted + transport.edited
                self.assertTrue(transport.posted and transport.edited, (language, label))
                for text in texts:
                    self.assertTrue(is_progress_card(text), (language, label, text[:80]))
        self.assertIn("本轮进度", self.card("zh", "{agent}").posted[0])
        self.assertIn("progress", self.card("en", "{agent}").posted[0])

    def test_a_card_that_continues_in_a_new_message_is_one_too(self) -> None:
        transport = self.card("zh", "{agent}", max_chars=260)
        self.assertGreater(len(transport.posted), 1, "the card never ran over into a second message")
        for text in transport.posted + transport.edited:
            self.assertTrue(is_progress_card(text), text[:80])

    def test_what_else_the_bot_writes_is_not_a_card(self) -> None:
        transport = Transport()
        for language in ("zh", "en"):
            with i18n.use(language):
                card = AskCard(transport, stream_id=1, topic="甲", label="Claude Code", ref="1a2b3c4d")
                card.add(["❓ 用哪个目录？"])
                card.close()
                card.add(["❓ 要不要提交？"])
                card.close()
        self.assertEqual(len(transport.texts), 4)
        for text in transport.texts + transport.edited:
            self.assertFalse(is_progress_card(text), text[:80])
        for text in ("已新建 claude 会话，目录 `/srv/work/ada`。直接发送文字开始任务。\n", "任务还在运行。", "",
                     "这一轮的进度都在上面的 **Claude Code · 本轮进度** 里。", "Claude Code · 本轮进度",
                     "答案：\n**Claude Code · 本轮进度**", "**本轮进度**", "** · progress**"):
            self.assertFalse(is_progress_card(text), text)


if __name__ == "__main__":
    unittest.main()
