
from __future__ import annotations

import sys
import time
import unittest

from tests.helpers import SRC
from zcb_console import cards
from zcb_console.chat import is_progress_card

try:
    sys.path.insert(0, str(SRC))
    from coding_wand import i18n
    from coding_wand.claude_runner import PermissionAsk, TaskItem
    from coding_wand.executor import ask_items, permission_item, permission_message
    from coding_wand.i18n import tr
    from coding_wand.progress import ASK_BACKGROUND_CHARS, AskCard, ProgressReporter, asked_items, asked_parts
    MISSING = ""
except ImportError as exc:
    MISSING = f"the Bot's code is not importable ({exc.name})"

LANGUAGES = ("zh", "en")


class Transport:

    def __init__(self) -> None:
        self.posted: list[str] = []
        self.edited: list[str] = []
        self.texts: list[str] = []
        self.latest: dict[int, str] = {}

    def send(self, *, stream_id: int, topic: str, content: str) -> int:
        self.posted.append(content)
        self.latest[len(self.posted)] = content
        return len(self.posted)

    def edit(self, *, message_id: int, content: str) -> None:
        self.edited.append(content)
        if message_id in self.latest:
            self.latest[message_id] = content

    def deliveries(self) -> int:
        return len(self.posted) + len(self.edited)

    def send_text(self, *, stream_id: int, topic: str, content: str) -> list[int]:
        self.texts.append(content)
        return [100 + len(self.texts)]


def where(number: int | None, at: str = "20:55") -> str:
    return tr("进度第 {number} 条 · {at}", number=number, at=at) if number else at


def ask_cards(language: str, rounds: list[tuple[str, str | int]], *, label: str = "Claude Code",
              ref: str | None = "1a2b3c4d", old: bool = False, **options) -> Transport:
    transport = Transport()
    with i18n.use(language):
        card = AskCard(transport, stream_id=1, topic="甲", label=label, ref=ref, **options)
        for text, said in rounds:
            said = where(said) if isinstance(said, int) else said
            if old:
                card.add(asked_items(text), where=said)
            else:
                card.collect(text, where=said)
            card.close()
    return transport


def running_card(case: unittest.TestCase, language: str, steps, *, label: str = "Codex",
                 ref: str = "0a0b0c0d") -> tuple[str, str]:
    transport = Transport()
    reporter = ProgressReporter(transport, stream_id=1, topic="甲", label=label, flush_seconds=0.01,
                                thinking_seconds=0.01, ref=ref)
    for method, argument in steps:
        before = transport.deliveries()
        getattr(reporter, method)(argument)
        deadline = time.monotonic() + 20
        while transport.deliveries() == before and time.monotonic() < deadline:
            time.sleep(0.005)
        case.assertGreater(transport.deliveries(), before, f"{method} was never delivered ({language})")
    running = transport.edited[-1]
    reporter.close()
    return running, transport.edited[-1]


def progress_cards(language: str, steps, *, label: str = "{agent}", **options) -> Transport:
    transport = Transport()
    with i18n.use(language):
        reporter = ProgressReporter(transport, stream_id=1, topic="甲", label=tr(label, agent="Claude Code"),
                                    flush_seconds=0.01, thinking_seconds=0.01, ref="1a2b3c4d", **options)
        for method, argument in steps:
            getattr(reporter, method)(argument)
        reporter.close()
    return transport


SAID_LONG = ("先看了目录，结论有三条：\n\n1. 入口在 `app/main.py`\n2. 测试缺两处\n\n**要改的地方**\n\n"
             "```python\nprint('x')\n\nprint('y')\n```\n\n- 甲\n- 乙\n\n❓ 要不要加缓存？回「加」或「先不加」")
STEPS = [
    ("note", "开始了"),
    ("meta", "opus-5.5 · 12%"),
    ("activity", "**Bash** ls -la"),
    ("activity", "**Read** notes.txt"),
    ("progress", SAID_LONG),
    ("tasks", None),
    ("thinking", 1200),
    ("activity", "**Edit** notes.txt"),
    ("progress", "改完了，再跑一遍测试。"),
    ("activity", "**Bash** pytest -q"),
]


@unittest.skipIf(MISSING, MISSING)
class AskCardTests(unittest.TestCase):
    def test_the_card_and_the_pointer_an_old_copy_becomes_are_told_apart_in_both_languages(self) -> None:
        for language in LANGUAGES:
            transport = ask_cards(language, [("❓ 用哪个目录？", 3), ("说明一下。\n\n❓ 要不要提交？", 9)])
            self.assertEqual(len(transport.texts), 2, language)
            self.assertEqual(len(transport.edited), 1, language)
            for text in transport.texts:
                self.assertEqual(cards.ask_kind(text), "ask", (language, text[:60]))
                self.assertFalse(cards.is_ask_pointer(text))
                self.assertFalse(is_progress_card(text))
            self.assertEqual(cards.ask_kind(transport.edited[0]), "ask_old", (language, transport.edited[0]))
            self.assertIsNone(cards.parse_ask(transport.edited[0]))

    def test_nothing_else_the_bot_writes_is_either(self) -> None:
        for language in LANGUAGES:
            with i18n.use(language):
                steps = [step if step[0] != "tasks" else ("tasks", (TaskItem("1", "读代码", "completed"),))
                         for step in STEPS]
                recap = AskCard(Transport(), stream_id=1, topic="甲", label="Claude Code")
                recap.add(["❓ 用哪个目录？"])
                recap.close()
                texts = [*progress_cards(language, steps).posted, *progress_cards(language, steps).edited,
                         "回答在这里。" + recap.recap("回答在这里。")]
            for text in texts:
                self.assertEqual(cards.ask_kind(text), "", (language, text[:60]))
        for text in ("", "**❓ 待你处理**", "❓ 待你处理 · Claude Code（1 件）", "**❓ 待你处理 · Claude Code**（1 件）",
                     "说明：**❓ 待你处理 · Claude Code**（1 件）\n\n**1.** ❓ 甲", "*❓ 「待你处理」已更新*",
                     "上面那张：*❓ 「待你处理」已更新为下面那张（共 2 件）。*",
                     "**❓ 待你处理 · Claude Code**（1 件）是上一张的标题\n\n**1.** ❓ 甲",
                     "*❓ 「待你处理」已更新为下面那张（共 2 件）。* 这句是引用的，后面还有话。"):
            self.assertEqual(cards.ask_kind(text), "", text)
        self.assertIsNone(cards.parse_ask("说明：**❓ 待你处理 · Claude Code**（1 件）\n\n**1.** ❓ 甲"))
        self.assertIsNone(cards.parse_ask("**❓ 待你处理 · Claude Code**（1 件）是上一张的标题\n\n**1.** ❓ 甲"))
        self.assertFalse(cards.is_ask_pointer("上面那张：*❓ 「待你处理」已更新为下面那张（共 2 件）。*"))
        self.assertFalse(cards.is_ask_pointer("*❓ 「待你处理」已更新为下面那张（共 2 件）。* 这句是引用的，后面还有话。"))

    def test_the_card_as_data_label_ref_items_and_where_each_was_said(self) -> None:
        for language in LANGUAGES:
            transport = ask_cards(language, [
                ("先说结论。\n\n❓ 用哪个目录？\n\n另外：\n\n❓ 要不要提交？\n现在工作区有三处改动。", 3),
                ("❓ 最后一件：发不发版？", where(None, "21:07")),
            ], label="Codex")
            first, second = (cards.parse_ask(text) for text in transport.texts)
            self.assertEqual((first["label"], first["ref"]), ("Codex", "1a2b3c4d"), language)
            self.assertEqual(first["items"], [
                {"n": 1, "text": "用哪个目录？", "entry": 3, "at": "20:55", "options": [], "background": "先说结论。\n\n另外："},
                {"n": 2, "text": "要不要提交？\n现在工作区有三处改动。", "entry": 3, "at": "20:55", "options": [],
                 "background": "先说结论。\n\n另外："},
            ], language)
            self.assertEqual(second["items"][:2], first["items"], language)
            self.assertEqual(second["items"][2], {"n": 3, "text": "最后一件：发不发版？", "entry": None, "at": "21:07",
                                                  "options": [], "background": None}, language)

    def test_a_card_without_a_ref_and_an_item_without_a_where_line(self) -> None:
        for language in LANGUAGES:
            with i18n.use(language):
                transport = Transport()
                card = AskCard(transport, stream_id=1, topic="甲", label="Claude Code")
                card.add(["❓ 用哪个目录？"])
                card.close()
            data = cards.parse_ask(transport.texts[0])
            self.assertEqual(data, {"label": "Claude Code", "ref": None, "items": [
                {"n": 1, "text": "用哪个目录？", "entry": None, "at": None, "options": [], "background": None}]}, language)

    def test_codex_own_questions_come_with_their_choices(self) -> None:
        questions = (("用哪个方案？", ("方案甲：快但费内存", "方案乙：慢但省", "都不要")), ("要不要顺手升级依赖？", ()))
        for language in LANGUAGES:
            transport = Transport()
            with i18n.use(language):
                card = AskCard(transport, stream_id=1, topic="甲", label="Codex", ref="9f8e7d6c")
                items = ask_items("Codex", questions)
                card.add(items, where=where(12))
                card.close()
                how = tr("*{how}；{agent} 不停下来等，没有回答就按自己的判断往下做。*", agent="Codex",
                         how=tr("直接回复你的答案"))
            data = cards.parse_ask(transport.texts[0])
            self.assertEqual(data["ref"], "9f8e7d6c")
            self.assertEqual(data["items"][0], {
                "n": 1, "text": "用哪个方案？\n" + how, "entry": 12, "at": "20:55",
                "options": ["方案甲：快但费内存", "方案乙：慢但省", "都不要"], "background": None}, language)
            self.assertEqual(data["items"][1]["options"], [], language)
            self.assertEqual(data["items"][1]["text"], "要不要顺手升级依赖？\n" + how, language)

    def test_a_permission_question_comes_with_its_answers_as_choices(self) -> None:
        rule = {"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "make"}], "behavior": "allow",
                "destination": "localSettings"}
        for language in LANGUAGES:
            for suggestions, words in (((rule,), ("允许", "永久允许", "拒绝")), ((), ("允许", "拒绝"))):
                transport = Transport()
                with i18n.use(language):
                    ask = PermissionAsk("perm-1", "Bash", {"command": "make"}, "跑 make", suggestions=suggestions)
                    card = AskCard(transport, stream_id=1, topic="甲", label="Claude Code", ref="9f8e7d6c")
                    card.add([permission_item(permission_message(ask, "/work/proj", 0), ask)])
                    card.close()
                    choices = [tr(word) for word in words]
                (item,) = cards.parse_ask(transport.texts[0])["items"]
                self.assertEqual(item["options"], choices, (language, words))
                self.assertIn("```text\nmake\n```", item["text"], language)
                self.assertNotIn("\n- ", item["text"], language)

    def test_a_command_to_run_stays_with_its_item_blank_lines_and_all(self) -> None:
        text = ("❓ 请在服务器上运行，完成后回「好了」：\n```bash\ncd /srv/demo\n\n**2.** 这一行在代码块里\n\n./deploy.sh\n```\n\n"
                "❓ 第二件：要不要通知大家？")
        for language in LANGUAGES:
            data = cards.parse_ask(ask_cards(language, [(text, 5)]).texts[0])
            self.assertEqual(len(data["items"]), 2, language)
            self.assertEqual(data["items"][0]["text"],
                             "请在服务器上运行，完成后回「好了」：\n```bash\ncd /srv/demo\n\n**2.** 这一行在代码块里\n\n./deploy.sh\n```")
            self.assertEqual(data["items"][0]["options"], ["好了"])
            self.assertEqual(data["items"][1]["text"], "第二件：要不要通知大家？")

    def test_an_item_that_leaves_its_code_block_open_does_not_swallow_the_next(self) -> None:
        for language in LANGUAGES:
            transport = ask_cards(language, [("❓ 第一件，运行：\n```bash\nmake all", 2),
                                             ("❓ 第二件：行不行？", 4)])
            data = cards.parse_ask(transport.texts[1])
            self.assertEqual([item["text"] for item in data["items"]],
                             ["第一件，运行：\n```bash\nmake all", "第二件：行不行？"], language)
            self.assertEqual([item["entry"] for item in data["items"]], [2, 4], language)

    def test_only_what_is_numbered_on_from_one_is_an_item(self) -> None:
        self.assertIsNone(cards.parse_ask("**❓ 待你处理 · Claude Code**（2 件）\n\n没有条目。"))
        self.assertIsNone(cards.parse_ask("**❓ 待你处理 · Claude Code**（1 件）\n\n**2.** ❓ 从二开始"))
        data = cards.parse_ask("**❓ 待你处理 · Claude Code**（3 件）\n\n**1.** ❓ 甲\n*（20:01）*\n\n**2.** ❓ 乙")
        self.assertEqual([(item["n"], item["text"], item["at"]) for item in data["items"]],
                         [(1, "甲", "20:01"), (2, "乙", None)])
        data = cards.parse_ask("**❓ 待你处理 · Claude Code**（1 件）\n\n**1.** ❓ 甲\n**2.** 不是新的一件\n\n*脚注* *回合 ab12*")
        self.assertEqual([item["text"] for item in data["items"]], ["甲\n**2.** 不是新的一件"])
        self.assertEqual(data["ref"], "ab12")


@unittest.skipIf(MISSING, MISSING)
class CardBackgroundTests(unittest.TestCase):

    SAID = "先看了配置，有两处要你定。\n\n❓ 端口用哪个？\n- 8080\n- 9090\n\n迁移脚本会删旧表。\n\n❓ 要不要先备份？回「备份」或「不用」"
    REST = "先看了配置，有两处要你定。\n\n迁移脚本会删旧表。"

    def test_the_background_is_read_off_the_card_for_every_item_of_its_text(self) -> None:
        for language in LANGUAGES:
            transport = ask_cards(language, [("❓ 早先的一件", 1), (self.SAID, 4), ("❓ 后来的一件", 9)])
            data = cards.parse_ask(transport.texts[-1])
            self.assertEqual(data["items"], [
                {"n": 1, "text": "早先的一件", "entry": 1, "at": "20:55", "options": [], "background": None},
                {"n": 2, "text": "端口用哪个？", "entry": 4, "at": "20:55", "options": ["8080", "9090"], "background": self.REST},
                {"n": 3, "text": "要不要先备份？回「备份」或「不用」", "entry": 4, "at": "20:55", "options": ["备份", "不用"],
                 "background": self.REST},
                {"n": 4, "text": "后来的一件", "entry": 9, "at": "20:55", "options": [], "background": None},
            ], (language, transport.texts[-1]))
            self.assertEqual(data["ref"], "1a2b3c4d", language)

    def test_a_card_written_before_reads_as_it_did(self) -> None:
        for language in LANGUAGES:
            new = cards.parse_ask(ask_cards(language, [(self.SAID, 4)]).texts[0])
            old = cards.parse_ask(ask_cards(language, [(self.SAID, 4)], old=True).texts[0])
            self.assertEqual([item["background"] for item in old["items"]], [None, None], language)
            self.assertEqual([{**item, "background": None} for item in new["items"]], old["items"], language)
            self.assertEqual(old["ref"], "1a2b3c4d", language)

    def test_an_item_without_a_place_and_a_card_without_a_ref(self) -> None:
        for language in LANGUAGES:
            data = cards.parse_ask(ask_cards(language, [(self.SAID, "")], ref=None).texts[0])
            self.assertEqual([(item["text"], item["entry"], item["at"], item["background"]) for item in data["items"]],
                             [("端口用哪个？", None, None, self.REST),
                              ("要不要先备份？回「备份」或「不用」", None, None, self.REST)], language)
            self.assertIsNone(data["ref"])

    def test_code_blocks_of_the_item_and_of_its_background_stay_where_they_are(self) -> None:
        said = ("配置现在是：\n````md\n```spoiler 背景\n假的\n```\n````\n\n**3.** 这一行不是第三件\n\n"
                "❓ 在服务器上运行，完成后回「好了」：\n```bash\n./deploy.sh\n\n./check.sh\n```")
        rest = "配置现在是：\n````md\n```spoiler 背景\n假的\n```\n````\n\n**3.** 这一行不是第三件"
        for language in LANGUAGES:
            transport = ask_cards(language, [("❓ 第一件", 1), (said, 4), ("❓ 第三件", 7)])
            data = cards.parse_ask(transport.texts[-1])
            self.assertEqual([item["text"] for item in data["items"]],
                             ["第一件", "在服务器上运行，完成后回「好了」：\n```bash\n./deploy.sh\n\n./check.sh\n```", "第三件"],
                             (language, transport.texts[-1]))
            self.assertEqual([item["background"] for item in data["items"]], [None, rest, None], language)
            self.assertEqual(data["items"][1]["options"], ["好了"], language)
            self.assertEqual([item["entry"] for item in data["items"]], [1, 4, 7], language)

    def test_a_background_the_bot_cut_says_so_itself(self) -> None:
        for language in LANGUAGES:
            long = "很长的说明。" * 400
            data = cards.parse_ask(ask_cards(language, [(long + "\n\n❓ 看完回我", 4)]).texts[0])
            with i18n.use(language):
                note = tr("*（背景过长，已截断；全文在本轮进度卡，{where}）*", where=where(4))
            self.assertEqual(data["items"][0]["background"], long[:ASK_BACKGROUND_CHARS] + "…\n\n" + note, language)
            self.assertEqual((data["items"][0]["text"], data["items"][0]["entry"]), ("看完回我", 4), language)

    def test_a_card_that_had_no_room_for_a_background_says_where_it_is_and_reads_without_it(self) -> None:
        for language in LANGUAGES:
            transport = ask_cards(language, [("甲" * 300 + "\n\n❓ 第一件？\n\n❓ 另一问？", 3),
                                             ("乙" * 300 + "\n\n❓ 第二件？", 6)], max_chars=800)
            first, second = (cards.parse_ask(text) for text in transport.texts)
            self.assertEqual([item["background"] for item in first["items"]], ["甲" * 300] * 2, language)
            self.assertNotIn("甲甲", transport.texts[1])
            self.assertEqual(second["items"], [
                {"n": 1, "text": "第一件？", "entry": 3, "at": "20:55", "options": [], "background": None},
                {"n": 2, "text": "另一问？", "entry": 3, "at": "20:55", "options": [], "background": None},
                {"n": 3, "text": "第二件？", "entry": 6, "at": "20:55", "options": [], "background": "乙" * 300},
            ], (language, transport.texts[1]))

    def test_the_line_on_where_an_item_was_said_may_stand_after_a_blank_line(self) -> None:
        said = "两种都能做。\n\n❓ 用哪个方案？\n- 方案甲\n- 方案乙\n\n❓ 顺手升级依赖吗？\n1. 升\n2. 不升"
        for language in LANGUAGES:
            text = ask_cards(language, [(said, 3)]).texts[0]
            self.assertIn("- 方案乙\n\n*", text)
            data = cards.parse_ask(text)
            self.assertEqual(data["items"], [
                {"n": 1, "text": "用哪个方案？", "entry": 3, "at": "20:55", "options": ["方案甲", "方案乙"], "background": "两种都能做。"},
                {"n": 2, "text": "顺手升级依赖吗？", "entry": 3, "at": "20:55", "options": ["升", "不升"], "background": "两种都能做。"},
            ], (language, text))
            cut = text[:text.index("\n\n**2.**")]
            self.assertEqual(cards.parse_ask(cut)["items"],
                             [{"n": 1, "text": "用哪个方案？", "entry": 3, "at": "20:55", "options": ["方案甲", "方案乙"],
                               "background": None}], (language, cut))

    def test_only_the_bots_own_fold_under_an_item_is_its_background(self) -> None:
        head = "**❓ 待你处理 · Claude Code**（1 件）\n\n**1.** ❓ 甲\n"
        for card, text, background in (
            (head + "*（20:01）*\n\n```spoiler 背景\n说明\n```", "甲", "说明"),
            (head + "\n```spoiler 背景\n说明\n\n两段\n```\n\n*脚注* *回合 ab12*", "甲", "说明\n\n两段"),
            (head + "\n```spoiler 详情\n说明\n```", "甲\n\n```spoiler 详情\n说明\n```", None),
            (head + "\n```spoiler 背景\n说明\n```\n后面还有话", "甲\n\n```spoiler 背景\n说明\n```\n后面还有话", None),
            (head + "\n````spoiler 背景\n说明\n```", "甲\n\n````spoiler 背景\n说明\n```", None),
            (head + "```spoiler 背景\n说明\n```", "甲\n```spoiler 背景\n说明\n```", None),
            (head + "*（20:01 · 背景见第 7 件）*", "甲", None),
            (head + "*（）*", "甲\n*（）*", None),
        ):
            data = cards.parse_ask(card)
            self.assertEqual((data["items"][0]["text"], data["items"][0]["background"]), (text, background), card)


@unittest.skipIf(MISSING, MISSING)
class ProgressCardTests(unittest.TestCase):
    def steps(self):
        return [step if step[0] != "tasks" else
                ("tasks", (TaskItem("1", "读代码", "completed"), TaskItem("2", "写测试", "in_progress")))
                for step in STEPS]

    def test_what_was_said_in_order_with_its_number_and_nothing_else(self) -> None:
        for language in LANGUAGES:
            for label in ("{agent}", "{agent} · 压缩上下文"):
                transport = progress_cards(language, self.steps(), label=label)
                final = cards.parse_progress(transport.edited[-1])
                with i18n.use(language):
                    self.assertEqual(final["label"], tr(label, agent="Claude Code"), language)
                self.assertEqual(final["ref"], "1a2b3c4d", language)
                self.assertEqual(final["entries"], [
                    {"n": 1, "kind": "status", "text": "开始了"},
                    {"n": 4, "kind": "progress", "text": SAID_LONG},
                    {"n": 6, "kind": "progress", "text": "改完了，再跑一遍测试。"},
                ], (language, transport.edited[-1]))
                seen = set()
                for text in transport.posted + transport.edited:
                    self.assertTrue(is_progress_card(text))
                    data = cards.parse_progress(text)
                    self.assertEqual(data["entries"], final["entries"][:len(data["entries"])], (language, text))
                    self.assertEqual(data["ref"], "1a2b3c4d")
                    seen.add(len(data["entries"]))
                self.assertIn(3, seen)

    def test_a_card_with_everything_under_its_entries_while_it_runs(self) -> None:
        for language in LANGUAGES:
            with i18n.use(language):
                running, closed = running_card(self, language, (
                    ("progress", "第一句。"), ("meta", "gpt-6 · 3%"), ("progress", "第二句，\n\n分两段。"),
                    ("activity", "**Bash** make"), ("tasks", (TaskItem("1", "读代码", "pending"),)), ("thinking", 900)))
                for mark in ("900", tr("**任务清单**"), tr("*最近：* {text}", text="**Bash** make"), "*gpt-6 · 3%*\n\n**1."):
                    self.assertIn(mark, running, language)
            wanted = [{"n": 1, "kind": "progress", "text": "第一句。"},
                      {"n": 2, "kind": "progress", "text": "第二句，\n\n分两段。"}]
            self.assertEqual(cards.parse_progress(running), {"label": "Codex", "ref": "0a0b0c0d", "entries": wanted},
                             (language, running))
            self.assertEqual(cards.parse_progress(closed)["entries"], wanted, language)

    def test_the_tail_right_under_a_last_entry_that_was_said_is_not_its_text(self) -> None:
        wanted = [{"n": 1, "kind": "progress", "text": "第一句。"},
                  {"n": 2, "kind": "progress", "text": "第二句，\n\n分两段。"}]
        for language in LANGUAGES:
            with i18n.use(language):
                tasks = (TaskItem("1", "读代码", "completed"), TaskItem("2", "写测试", "in_progress"),
                         TaskItem("3", "发版", "pending"))
                steps = [("progress", "第一句。"), ("meta", "gpt-6 · 3%"), ("progress", "第二句，\n\n分两段。")]
                for tail in ([("thinking", 900)], [("tasks", tasks)], [("tasks", tasks), ("thinking", None)],
                             [("tasks", ())]):
                    running, closed = running_card(self, language, steps + tail)
                    first = "*" if tail[-1][0] == "thinking" else tr("**任务清单**")
                    self.assertIn("分两段。\n\n" + first, running,
                                  "the tail does not stand right under the entry: the test tests nothing")
                    self.assertTrue(running.count("*gpt-6 · 3%*") == 2, running)
                    for text in (running, closed):
                        self.assertEqual(cards.parse_progress(text)["entries"], wanted, (language, tail, text))

    def test_the_time_the_turn_has_run_on_the_line_of_model_and_context_is_left_out_like_the_rest(self) -> None:
        wanted = [{"n": 1, "kind": "progress", "text": "第一句。"},
                  {"n": 2, "kind": "progress", "text": "第二句，\n\n分两段。"}]
        for language in LANGUAGES:
            with i18n.use(language):
                transport = Transport()
                reporter = ProgressReporter(transport, stream_id=1, topic="甲", label="Codex", flush_seconds=0.01,
                                            thinking_seconds=0.01, ref="0a0b0c0d")
                reporter.start_clock(time.monotonic() - 750)
                for method, argument in (("progress", "第一句。"), ("meta", "gpt-6 · 3%"), ("progress", "第二句，\n\n分两段。")):
                    before = transport.deliveries()
                    getattr(reporter, method)(argument)
                    deadline = time.monotonic() + 20
                    while transport.deliveries() == before and time.monotonic() < deadline:
                        time.sleep(0.005)
                running = transport.edited[-1]
                reporter.close(elapsed=800.0)
                closed = transport.edited[-1]
                for text, item in ((running, tr("已运行 {elapsed_text}", elapsed_text=tr("约 {p1} 分钟", p1=13))),
                                   (closed, tr("用时 {elapsed_text}", elapsed_text=tr("约 {p1} 分钟", p1=13)))):
                    self.assertEqual(text.count(f"*gpt-6 · 3% · {item}*"), 2, text)
                    self.assertEqual(cards.parse_progress(text), {"label": "Codex", "ref": "0a0b0c0d", "entries": wanted},
                                     (language, text))

    def test_a_last_paragraph_that_only_begins_like_the_bots_lines_is_the_entrys_own(self) -> None:
        for language in LANGUAGES:
            with i18n.use(language):
                own_list = "小结：\n\n" + tr("**任务清单**") + "\n- 读代码\n- 写测试"
            for said in (own_list, "还没想清楚。\n\n*思考中的几个疑点，先记在这里。*",
                         "Not sure yet.\n\n*Thinking it over: two doubts are noted here.*"):
                transport = progress_cards(language, [("note", "开始了"), ("progress", said)])
                for text in transport.posted + transport.edited:
                    entries = cards.parse_progress(text)["entries"]
                    if len(entries) == 2:
                        self.assertEqual(entries[1], {"n": 2, "kind": "progress", "text": said}, (language, text))
                self.assertEqual(len(cards.parse_progress(transport.edited[-1])["entries"]), 2, language)

    def test_a_head_or_a_fold_right_under_a_line_of_text_is_that_text(self) -> None:
        said = ("卡片上的一条长这样：\n**2. 进度**\n上面那行紧跟着正文，不是新的一条。\n"
                "```spoiler \U0001f527 工具 ×1\n这也不是折叠\n```")
        for language in LANGUAGES:
            transport = progress_cards(language, [("progress", said), ("progress", "下一句。")])
            data = cards.parse_progress(transport.edited[-1])
            self.assertEqual(data["entries"], [{"n": 1, "kind": "progress", "text": said},
                                               {"n": 2, "kind": "progress", "text": "下一句。"}], language)

    def test_a_card_that_continues_in_a_new_message_numbers_on(self) -> None:
        for language in LANGUAGES:
            transport = progress_cards(language, self.steps(), max_chars=420)
            self.assertGreater(len(transport.latest), 1, "the card never ran over into a second message")
            numbers = []
            for text in transport.latest.values():
                data = cards.parse_progress(text)
                self.assertEqual((data["label"], data["ref"]), ("Claude Code", "1a2b3c4d"), language)
                numbers += [entry["n"] for entry in data["entries"]]
            self.assertEqual(numbers, [1, 4, 6], (language, list(transport.latest.values())))

    def test_an_entry_may_hold_what_looks_like_the_cards_own_lines(self) -> None:
        said = ("引用上一张卡片：\n\n```\n**9. 进度**\n假的\n\n**任务清单**\n✅ 假的\n```\n\n**任务清单**\n\n- 这是我自己的小标题\n\n"
                "**7. 进度**\n\n*思考中…* 不是卡片的那一行\n\n**小结**\n完了。")
        for language in LANGUAGES:
            transport = progress_cards(language, [("progress", said), ("activity", "**Bash** ls"),
                                                  ("progress", "下一句。")])
            data = cards.parse_progress(transport.edited[-1])
            self.assertEqual(data["entries"], [{"n": 1, "kind": "progress", "text": said},
                                               {"n": 3, "kind": "progress", "text": "下一句。"}], language)

    def test_an_entry_that_leaves_its_code_block_open_does_not_swallow_the_rest(self) -> None:
        for language in LANGUAGES:
            transport = progress_cards(language, [("progress", "先跑：\n```bash\nmake all"), ("activity", "**Bash** make"),
                                                  ("progress", "跑完了。")])
            data = cards.parse_progress(transport.edited[-1])
            self.assertEqual([(entry["n"], entry["text"]) for entry in data["entries"]],
                             [(1, "先跑：\n```bash\nmake all"), (3, "跑完了。")], language)

    def test_a_card_with_nothing_said(self) -> None:
        for language in LANGUAGES:
            transport = progress_cards(language, [("activity", "**Bash** ls"), ("meta", "opus-5.5 · 1%")])
            for text in transport.posted + transport.edited:
                self.assertEqual(cards.parse_progress(text), {"label": "Claude Code", "ref": "1a2b3c4d", "entries": []},
                                 (language, text))


@unittest.skipIf(MISSING, MISSING)
class BackgroundTests(unittest.TestCase):
    TEXTS = (
        "先说结论。\n\n❓ 用哪个目录？\n\n另外：\n\n❓ 要不要提交？\n现在工作区有三处改动。\n\n最后一段。",
        "❓ 只有一句问话",
        "没有问话，\n\n只有两段。",
        "- ❓ 列表里的问话\n- 另一行\n\n> ❓ 引用里的问话\n\n1. ❓ 编号里的问话\n\n后面还有话。",
        "要你回答的以 ❓ 开头，这句不是问话。\n\n```\n❓ 代码块里的不是\n```\n\n❓ 这句才是：\n```bash\nmake\n\nmake test\n```\n跑完告诉我。",
        "❓\n\n❓️ 带变体符的问号\n紧跟的一行",
        "前文。\n\n❓ 问话后面是没关的代码块\n```\nabc\n\ndef",
        "两种做法。\n\n❓ 用哪个？\n- `甲`\n- 乙\n\n- 这个列表在空行之后，不是选项",
    )

    def test_the_items_are_cut_as_the_bot_cuts_them(self) -> None:
        for text in self.TEXTS:
            self.assertEqual(cards.split_asked(text)[0], asked_items(text), text)

    def test_what_is_left_is_what_the_bot_puts_under_the_items_on_its_card(self) -> None:
        for text in (*self.TEXTS, "前文。\n\n```\na\n\n\n\nb  \n```\n\n\n\n❓ 问话\n\n\n后文。  \n"):
            self.assertEqual(cards.split_asked(text), asked_parts(text), text)

    def test_what_is_left_is_the_text_without_its_items(self) -> None:
        self.assertEqual(cards.background(self.TEXTS[0]), "先说结论。\n\n另外：\n\n最后一段。")
        self.assertIsNone(cards.background(self.TEXTS[1]))
        self.assertEqual(cards.background(self.TEXTS[2]), self.TEXTS[2])
        self.assertEqual(cards.background(self.TEXTS[3]), "后面还有话。")
        self.assertEqual(cards.background(self.TEXTS[4]), "要你回答的以 ❓ 开头，这句不是问话。\n\n```\n❓ 代码块里的不是\n```")
        self.assertIsNone(cards.background(self.TEXTS[5]))
        self.assertEqual(cards.background(self.TEXTS[6]), "前文。")

    def test_a_question_of_codex_own_has_no_background_that_says_it_again(self) -> None:
        questions = (("用哪个方案？", ("方案甲：快但费内存", "方案乙：慢但省")), ("要不要顺手升级依赖？", ()))
        for language in LANGUAGES:
            with i18n.use(language):
                for asked in (questions[:1], questions):
                    entry = "\n\n".join(ask_items("Codex", asked))
                    self.assertIsNone(cards.background(entry), (language, entry))
                    self.assertEqual(len(cards.split_asked(entry)[0]), len(asked), language)

    def test_an_item_on_the_card_is_what_was_cut_from_the_entry_it_points_at(self) -> None:
        for language in LANGUAGES:
            transport = Transport()
            with i18n.use(language):
                reporter = ProgressReporter(transport, stream_id=1, topic="甲", label="Claude Code", flush_seconds=0.01,
                                            ref="1a2b3c4d")
                card = AskCard(transport, stream_id=1, topic="甲", label="Claude Code", ref="1a2b3c4d")
                reporter.note("开始了")
                number = reporter.progress(self.TEXTS[0])
                card.collect(self.TEXTS[0], where=where(number))
                card.close()
                reporter.close()
            ask = cards.parse_ask(transport.texts[0])
            progress = cards.parse_progress(transport.edited[-1])
            self.assertEqual(ask["ref"], progress["ref"])
            entry = {entry["n"]: entry for entry in progress["entries"]}[ask["items"][0]["entry"]]
            self.assertEqual(cards.background(entry["text"]), "先说结论。\n\n另外：\n\n最后一段。", language)
            self.assertEqual([item["text"] for item in ask["items"]], ["用哪个目录？", "要不要提交？\n现在工作区有三处改动。"])


class OptionTests(unittest.TestCase):

    def options(self, text: str) -> list[str]:
        return cards.options_of(text)[0]

    def test_a_list_inside_the_item(self) -> None:
        for text, wanted, shown in (
            ("用哪个方案？\n- 方案甲\n- 方案乙", ["方案甲", "方案乙"], "用哪个方案？"),
            ("用哪个方案？\n* 方案甲\n* 方案乙\n* 都不要", ["方案甲", "方案乙", "都不要"], "用哪个方案？"),
            ("用哪个方案？\n1. 方案甲：快但费内存\n2. 方案乙：慢但省\n*回复编号或直接写你的答案*",
             ["方案甲：快但费内存", "方案乙：慢但省"], "用哪个方案？\n*回复编号或直接写你的答案*"),
            ("Which one?\n1) keep it\n2) drop it", ["keep it", "drop it"], "Which one?"),
            ("分支选哪个？\n- **main**（稳定）\n- `release/2.x`\n- [dev](https://example.test/dev) 分支",
             ["main（稳定）", "release/2.x", "dev 分支"], "分支选哪个？"),
            ("文件名用哪个？\n- `__init__.py`\n- `2*3*4.txt`", ["__init__.py", "2*3*4.txt"], "文件名用哪个？"),
            ("选哪个？\n- 甲\n- 乙\n- 甲", ["甲", "乙"], "选哪个？"),
            ("写法用哪个？\n- `print(a ** b ** c)`\n- `[x](y)` 这种链接", ["print(a ** b ** c)", "[x](y) 这种链接"],
             "写法用哪个？"),
            ("1. 先定用哪个库\n2. 用甲库\n3. 用乙库", ["用甲库", "用乙库"], "1. 先定用哪个库"),
        ):
            self.assertEqual(cards.options_of(text), (wanted, shown), text)

    def test_a_list_that_cannot_be_buttons_gives_none(self) -> None:
        for text in (
            "只有一条：\n- 方案甲",
            "太多了：\n" + "\n".join(f"- 方案 {n}" for n in range(1, 10)),
            "太长了：\n- 短的\n- " + "长" * 81,
            "代码块里的不算：\n```\n- 甲\n- 乙\n```",
            "缩进的代码不算：\n    - 甲\n    - 乙",
            "命令不做成按钮：\n- /bot restart\n- /compact",
            "- 第一行本身是列表\n接着说",
            "- 甲方案行不行？\n- 还是用乙方案？",
        ):
            options, shown = cards.options_of(text)
            self.assertEqual(options, [], text)
            self.assertEqual(shown, text, "the text stays whole when nothing was taken out of it")
        self.assertEqual(len(self.options("正好八条：\n" + "\n".join(f"- 方案 {n}" for n in range(1, 9)))), 8)
        self.assertEqual(self.options("正好八十字：\n- 短的\n- " + "长" * 80), ["短的", "长" * 80])

    def test_a_reply_verb_followed_at_once_by_quoted_choices(self) -> None:
        for text, wanted in (
            ("要不要加缓存？回「加」或「先不加」", ["加", "先不加"]),
            ("要不要加缓存？回复「A」、「B」", ["A", "B"]),
            ("没问题的话回一句「继续」", ["继续"]),
            ("同意请回复「同意」或者「再想想」。", ["同意", "再想想」。".split("」")[0]]),
            ("三选一，请回「甲」、「乙」或「丙」", ["甲", "乙", "丙"]),
            ("你回“加”或“先不加”都行", ["加", "先不加"]),
            ("看完后回『好』/『不好』", ["好", "不好"]),
            ("直接回：「可以」或「不行」", ["可以", "不行"]),
            ("要是同意就回「行」", ["行"]),
            ("先看一眼 `deploy.sh`，没问题回我「上线」", ["上线"]),
            ('Shall I go on? Reply "yes" or "no".', ["yes", "no"]),
            ("Please reply with 'ship it', 'wait', or 'drop'", ["ship it", "wait", "drop"]),
            ('Answer "A" / "B"', ["A", "B"]),
            ("第一行是说明。\n第二行才问：回「加」或「先不加」", ["加", "先不加"]),
            ("回「加」或「先不加」；要是加，再回「全部」或「只核心」", ["加", "先不加"]),
        ):
            options, shown = cards.options_of(text)
            self.assertEqual(options, wanted, text)
            self.assertEqual(shown, text, "the sentence stays as it was said")

    def test_lines_that_offer_no_choice(self) -> None:
        for text in (
            "要不要把结果同步到「周报数据核对」那个会话？",
            "请在服务器上运行 `sudo systemctl restart demo`，完成后告诉我。",
            "规则写的是「要你回答的以 ❓ 开头」，这条保留吗？",
            "说明里那句『回「加」或「先不加」』要不要改成按钮？",
            "说明里写着 `回「加」或「先不加」`，要不要改？",
            "这一步不用回「好的」，直接往下做就行吗？",
            "不要回「取消」，除非真的不做了。",
            "点返回「设置」页，看看开关是不是开着？",
            "要不要撤回「草稿」那条？",
            "他昨天说「不用测试」，现在要不要补？",
            "标题用「甲」还是「乙」？",
            "回头看「部署」一节，对吗？",
            "回复里提到的「缓存」是指哪一层？",
            "想切换的话回「/bot permission auto」",
            "回「" + "长" * 81 + "」",
            'He did not reply "yes" yesterday; should I ask again?',
            "Don't reply \"ok\"; tell me which file.",
            "```\n回「加」或「先不加」\n```\n上面是示例，要不要照这个写？",
            "说明里那句『回复「加」或「先不加」』要不要改成按钮？",
            "The note says 'reply \"yes\" or \"no\"': keep that sentence?",
            "这一步不用回复「好的」，直接往下做就行吗？",
            "别回答「是」或「否」，说具体一点。",
            "无需答复「收到」。",
            "说明里写着 `请回复「加」或「先不加」`，要不要改？",
            "The docs say `reply \"yes\" or \"no\"`; change it?",
        ):
            self.assertEqual(cards.options_of(text), ([], text), text)

    def test_a_list_is_trusted_before_a_reply_verb(self) -> None:
        text = "怎么处理？回「都要」也行\n- 只修甲\n- 只修乙"
        self.assertEqual(cards.options_of(text), (["只修甲", "只修乙"], "怎么处理？回「都要」也行"))
        self.assertEqual(self.options("有九处：\n" + "\n".join(f"- 第 {n} 处" for n in range(1, 10)) + "\n全修就回「全修」"),
                         ["全修"])


if __name__ == "__main__":
    unittest.main()
