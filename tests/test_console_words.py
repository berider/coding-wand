
from __future__ import annotations

import pathlib
import re
import string
import unittest

from coding_wand import console_words, i18n, search
from coding_wand.i18n import tr
from coding_wand.i18n_en import EN

REPO = pathlib.Path(__file__).resolve().parent.parent
PAGE = REPO / "console" / "zcb_console" / "static" / "js"
OTHER_FRONT = re.compile(r"话题|频道|私信|(?i:\btopics?\b|\bchannels?\b|private messages?)")
PLACEHOLDER = re.compile(r"\{[^{}]*\}")


def fields(text: str) -> list[str]:
    return sorted({name for _, name, _, _ in string.Formatter().parse(text) if name is not None})


def spoken(text: str) -> str:
    return PLACEHOLDER.sub("", text)


class Catalogue(unittest.TestCase):
    def test_no_text_that_reaches_a_console_speaks_of_a_topic_a_channel_or_private_messages(self) -> None:
        left = console_words.LEFT | {EN[template] for template in console_words.LEFT}
        for template, english in EN.items():
            for text in (template, english):
                said = console_words.rewrite(text)
                if text in left:
                    self.assertEqual(said, text)
                else:
                    self.assertIsNone(OTHER_FRONT.search(spoken(said)), said)

    def test_the_pass_adds_no_placeholder(self) -> None:
        changed = 0
        for template, english in EN.items():
            for text in (template, english):
                said = console_words.rewrite(text)
                changed += said != text
                self.assertLessEqual(set(fields(said)), set(fields(text)), said)
        self.assertGreater(changed, 80)

    def test_a_text_without_those_words_is_not_touched(self) -> None:
        for template, english in EN.items():
            for text in (template, english):
                if not OTHER_FRONT.search(spoken(text)):
                    self.assertEqual(console_words.rewrite(text), text)

    def test_every_entry_still_has_its_template(self) -> None:
        for template in list(console_words.LEFT) + list(console_words.WHOLE):
            self.assertIn(template, EN, template[:40])
        texts = list(EN) + list(EN.values())
        for old, _ in console_words.PHRASES_ZH + console_words.PHRASES_EN:
            self.assertTrue(any(old in text for text in texts), old[:60])
        for chinese, english in console_words.WHOLE.values():
            self.assertTrue(chinese is not None or english is not None)

    def test_the_pages_labels_named_here_are_the_pages(self) -> None:
        tables = [(PAGE / name).read_text(encoding="utf-8") for name in ("texts.js", "texts_en.js")]
        for key, labels in (("fork", console_words.FORK), ("newTitle", console_words.NEW_CHAT),
                            ("newTabAttach", console_words.RESUME)):
            for table, label in zip(tables, labels):
                self.assertIn(f"\n  {key}: '{label}',", table)


class Wiring(unittest.TestCase):
    def test_main_installs_the_pass_for_a_console_and_for_nothing_else(self) -> None:
        import ast

        source = (REPO / "src" / "coding_wand" / "__main__.py").read_text(encoding="utf-8")
        calls = [node for node in ast.walk(ast.parse(source))
                 if isinstance(node, ast.If) and ast.unparse(node.test) == "getattr(settings, 'console_link', False)"
                 and [ast.unparse(line) for line in node.body] == ["i18n.set_rewrite(console_words.rewrite)"] and not node.orelse]
        self.assertEqual(len(calls), 1)
        self.assertEqual(source.count("set_rewrite"), 1)
        self.assertIsNone(i18n._rewrite)


class Said(unittest.TestCase):

    def setUp(self) -> None:
        self.addCleanup(i18n.set_rewrite, None)

    def both(self, template: str, **params: object) -> tuple[str, str]:
        with i18n.use("zh"):
            chinese = tr(template, **params)
        with i18n.use("en"):
            return chinese, tr(template, **params)

    def test_a_console_says_chat_and_the_other_front_says_topic(self) -> None:
        files = "本话题里还没有 Bot 发过的文件。"
        bound = "当前话题已绑定会话，用 `/status` 查看；要开新会话请新开话题。"
        self.assertEqual(self.both(files), (files, "The Bot hasn't sent any files in this topic yet."))
        self.assertEqual(self.both(bound)[1], "This topic already has a session. `/status` shows it. To start a new one, open a new topic.")
        i18n.set_rewrite(console_words.rewrite)
        self.assertEqual(self.both(files), ("本会话里还没有 Bot 发过的文件。", "The Bot hasn't sent any files in this chat yet."))
        self.assertEqual(self.both(bound), (
            "当前会话已经接着一个 CLI 会话，用 `/status` 查看；要另开一个，请新建会话。",
            "This chat already has a session. `/status` shows it. To start a new one, open a new chat."))
        self.assertEqual(self.both("「{name}」已经换了话题", name="话题 topic"),
                         ("「话题 topic」已经换了会话", "“话题 topic” has moved to another chat"))
        self.assertEqual(self.both("该会话已绑定到话题「{current_topic}」。", current_topic="登录页"),
                         ("这个 CLI 会话已经接在会话「登录页」上。", "That session is already in the chat “登录页”."))

    def test_help_for_a_console(self) -> None:
        from coding_wand.ingress import HELP_TEXT

        i18n.set_rewrite(console_words.rewrite)
        chinese, english = self.both(HELP_TEXT)
        self.assertIn("- `/fork [-N] [预览]`：", chinese)
        self.assertIn("要把支线开成一个新会话，用会话菜单里的「分叉」", chinese)
        self.assertIn("- `/find <词>`：在这台机器的各个会话里做纯字符串搜索（任何会话可用", chinese)
        self.assertIn("- `/restart`：重启 Bot 进程以加载新代码（任何会话可用；", chinese)
        self.assertIn("- `/fork [-N] [preview]`: branch off.", english)
        self.assertIn("To branch into a new chat instead, use “Fork” in the chat's menu.", english)
        self.assertIn("- `/find <words>`: search this machine's chats for exactly that text (works in any chat).", english)
        self.assertIn("- `/restart`: restart the Bot to load new code (works in any chat).", english)

    def test_find_recognises_its_own_results_as_a_console_words_them(self) -> None:
        i18n.set_rewrite(console_words.rewrite)
        for language in ("zh", "en"):
            with i18n.use(language):
                none = search.render("x", [], scanned=3)
                some = search.render("x", [search.Hit(message_id=1, stream_id=1, stream_name="", topic="运维", sender="Ada",
                                                      at="01-01 10:00", text="x")], scanned=3, links=False)
            self.assertNotRegex(none + some, OTHER_FRONT)
            self.assertTrue(search.is_search_traffic(none), none)
            self.assertTrue(search.is_search_traffic(some), some)
        self.assertEqual(none, "No message in this machine's chats contains “x” (scanned 3).")
        self.assertTrue(some.startswith("Found **1** of 3 messages in this machine's chats containing “x”"), some)


if __name__ == "__main__":
    unittest.main()
