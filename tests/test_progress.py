from __future__ import annotations

import time
import unittest

from test_transport import FakeApi
from coding_wand.claude_runner import TaskItem
from coding_wand import i18n
from coding_wand.progress import (
    ASK_BACKGROUND_CHARS, ASK_CARD_FOOTER, CLOSED_FOOTER, CONTINUED_FOOTER, AskCard, ProgressReporter, asked_items,
    asked_parts,
)
from coding_wand.transport_server import ServerTransport


class ProgressReporterTests(unittest.TestCase):
    def test_a_line_opening_with_inline_code_leaves_no_fence_open(self) -> None:
        from coding_wand.progress import _open_fence
        self.assertIsNone(_open_fence("```a``` 是行内代码\n后文"))
        self.assertEqual(_open_fence("```python\nprint(1)"), "```")
        self.assertIsNone(_open_fence("````md\n```\ninner\n```\n````"))

    def setUp(self) -> None:
        self.api = FakeApi()
        self.transport = ServerTransport(self.api, sleep=lambda _: None)
        self.message_ids: list[int] = []

    def reporter(self, **overrides) -> ProgressReporter:
        options = dict(stream_id=4, topic="Task one", label="Claude Code", flush_seconds=0.2, max_chars=400)
        options.update(overrides)
        return ProgressReporter(self.transport, on_message_id=self.message_ids.append, **options)

    def test_the_card_counts_workers_and_other_clis_beside_its_sub_agents(self) -> None:
        from coding_wand.claude_runner import SubagentSummary, TurnStatus_
        from coding_wand.executor import TurnExecutor
        from coding_wand.shell_agents import ShellAgentSummary

        status = TurnStatus_(
            actual_model="claude-opus-5",
            subagents=SubagentSummary(total=2, running=1, completed=1, failed=0, stopped=0, models=()),
            shell_agents=ShellAgentSummary((("codex", 1), ("antigravity", 2)), running=1, detached=1),
        )
        meta = TurnExecutor._meta_line(status)
        self.assertIn("子 agent 2（运行 1 · 完成 1） · 其他 CLI 3（Codex 1 · Antigravity 2；运行 1 · 已脱离 1 不跟踪）", meta)
        line: list = ["worker 2（运行 1 · 完成 1）"]

        def workers() -> str | None:
            if isinstance(line[0], Exception):
                raise line[0]
            return line[0]

        reporter = self.reporter(max_chars=3000, workers=workers)
        reporter.meta(meta)
        reporter.note("任务已启动")
        time.sleep(0.1)
        first = self.api.calls_to("send_message")[0]["content"]
        self.assertIn(f"*{meta}*\n*worker 2（运行 1 · 完成 1）*", first)
        line[0] = "worker 2（完成 2）"
        reporter.progress("在等 worker")
        time.sleep(0.4)
        self.assertIn(f"*{meta}*\n*worker 2（完成 2）*", self.api.calls_to("update_message")[-1]["content"])
        line[0] = RuntimeError("made up")
        with self.assertLogs("coding_wand.progress", "ERROR"):
            reporter.progress("继续")
            time.sleep(0.4)
        later = self.api.calls_to("update_message")[-1]["content"]
        self.assertNotIn("worker 2", later)
        self.assertIn("继续", later)
        reporter.close()

    def test_first_note_posts_immediately_then_edits_are_coalesced(self) -> None:
        reporter = self.reporter()
        reporter.note("任务已启动")
        time.sleep(0.05)
        self.assertEqual(len(self.api.calls_to("send_message")), 1)
        self.assertEqual(self.message_ids, [501])

        reporter.progress("先读文件")
        reporter.activity("**Read** · 正在读取 `a.py`")
        reporter.activity("**Read** · 正在读取 `a.py`")
        reporter.tasks((TaskItem("todo:1", "第一步", "completed"), TaskItem("todo:2", "第二步", "in_progress")))
        time.sleep(0.1)
        self.assertEqual(self.api.calls_to("update_message"), [])
        time.sleep(0.3)
        edits = self.api.calls_to("update_message")
        self.assertEqual(len(edits), 1)
        content = edits[0]["content"]
        self.assertEqual(edits[0]["message_id"], 501)
        self.assertIn("**1. 状态**\n任务已启动", content)
        self.assertIn("**2. 进度**\n先读文件", content)
        self.assertIn("```spoiler 🔧 工具 ×1（Read 1）\n**3.** **Read** · 正在读取 `a.py`\n```\n\n"
                      "*最近：* **Read** · 正在读取 `a.py`", content)
        self.assertNotIn("**4.", content)
        self.assertIn("✅ ~~第一步~~", content)
        self.assertIn("🔄 第二步", content)
        self.assertIn("已记录 3 条事件。任务仍在运行。", content)

        reporter.meta("模型 claude-opus-5[1m] · 思考 开")
        reporter.meta("模型 claude-opus-5[1m] · 思考 开 · 上下文 12k/1.0M")
        reporter.close()
        final = self.api.calls_to("update_message")[-1]["content"]
        self.assertIn(CLOSED_FOOTER, final)
        meta = "*模型 claude-opus-5[1m] · 思考 开 · 上下文 12k/1.0M*"
        self.assertTrue(final.startswith(f"**Claude Code · 本轮进度**\n\n{meta}\n\n"))
        self.assertTrue(final.endswith(f"\n\n{meta}\n\n*已记录 3 条事件。{CLOSED_FOOTER}*"))
        self.assertEqual(final.count(meta), 2)
        self.assertLess(final.index("**3.**"), final.index("**任务清单**"))
        self.assertNotIn("最近：", final)
        self.assertLess(final.index("**任务清单**"), final.rindex(meta))
        self.assertEqual(len(self.api.calls_to("send_message")), 1)

    def test_a_card_with_only_the_meta_line_shows_it_once(self) -> None:
        reporter = self.reporter()
        reporter.meta("模型 claude-opus-5[1m] · 思考 开")
        reporter.close()
        final = self.api.calls[-1][1]["content"]
        self.assertEqual(final.count("*模型 claude-opus-5[1m] · 思考 开*"), 1)

    def test_the_meta_line_says_how_long_the_turn_has_run_without_an_edit_of_its_own(self) -> None:
        from coding_wand.executor import _footer_parts
        for language, running, took in (("zh", "已运行 ", "用时 "), ("en", "running for ", "took ")):
            with self.subTest(language=language), i18n.use(language):
                self.api = FakeApi()
                self.transport = ServerTransport(self.api, sleep=lambda _: None)
                reporter = self.reporter(max_chars=3000)
                reporter.start_clock(time.monotonic() - 30)
                reporter.meta("模型 claude-opus-5 · 保温 关")
                reporter.note("任务已启动")
                time.sleep(0.1)
                first = self.api.calls_to("send_message")[0]["content"]
                self.assertIn(f"*模型 claude-opus-5 · 保温 关 · {running}3", first)
                reporter._started -= 720
                reporter.tasks((TaskItem("1", "看目录", "in_progress"),))
                time.sleep(0.4)
                edits = len(self.api.calls_to("update_message"))
                reporter.tasks((TaskItem("1", "看目录", "in_progress"),))
                reporter.meta("模型 claude-opus-5 · 保温 关")
                time.sleep(0.5)
                self.assertEqual(len(self.api.calls_to("update_message")), edits)
                reporter.progress("看完了")
                time.sleep(0.4)
                card = self.api.calls_to("update_message")[-1]["content"]
                minutes = i18n.tr('约 {p1} 分钟', p1=13)
                self.assertEqual(card.count(f"*模型 claude-opus-5 · 保温 关 · {running}{minutes}*"), 2, card)
                reporter.close(elapsed=1000.0)
                closed = self.api.calls[-1][1]["content"]
                footer = _footer_parts(elapsed=1000.0)[0]
                self.assertTrue(footer.startswith(took), footer)
                self.assertEqual(closed.count(f"*模型 claude-opus-5 · 保温 关 · {footer}*"), 2, closed)
                self.assertNotIn(running, closed)

    def test_a_duration_of_an_hour_or_more_is_said_in_hours_and_minutes(self) -> None:
        from coding_wand.progress import elapsed_text
        wanted = {"zh": ("约 59 分钟", "约 1 小时", "约 1 小时 1 分钟", "约 5 小时 45 分钟", "17s"),
                  "en": ("about 59 min", "about 1 h", "about 1 h 1 min", "about 5 h 45 min", "17s")}
        for language, texts in wanted.items():
            with i18n.use(language):
                self.assertEqual(tuple(elapsed_text(s) for s in (59 * 60, 60 * 60, 61 * 60, 345 * 60, 17.4)), texts)

    def test_no_clock_before_the_turn_starts_and_none_without_a_meta_line(self) -> None:
        reporter = self.reporter()
        reporter.meta("模型 claude-opus-5")
        reporter.note("排队")
        time.sleep(0.1)
        self.assertNotIn("已运行", self.api.calls_to("send_message")[0]["content"])
        reporter.close()
        other = self.reporter()
        other.start_clock(time.monotonic())
        other.note("只有一条")
        other.close(elapsed=5.0)
        self.assertNotIn("用时", self.api.calls[-1][1]["content"])

    def test_overflow_continues_in_a_new_message_without_deleting(self) -> None:
        reporter = self.reporter(max_chars=300)
        reporter.note("开始")
        for index in range(6):
            reporter.progress(f"进度 {index} " + "内容" * 30)
        reporter.close()

        sends = self.api.calls_to("send_message")
        edits = self.api.calls_to("update_message")
        self.assertGreater(len(sends), 1)
        frozen = [e["content"] for e in edits if CONTINUED_FOOTER in e["content"]]
        self.assertTrue(frozen, "the full message should be frozen with a pointer")
        self.assertIn("**1. 状态**", sends[0]["content"])
        numbers = [
            int(line.split(".")[0].strip("*"))
            for message in (*[s["content"] for s in sends], *[e["content"] for e in edits])
            for line in message.split("\n")
            if line.startswith("**") and line[2].isdigit()
        ]
        self.assertEqual(max(numbers), 7)
        last_method, last_request = self.api.calls[-1]
        self.assertIn(last_method, {"send_message", "update_message"})
        self.assertTrue(last_request["content"].endswith(f"*已记录 7 条事件。{CLOSED_FOOTER}*"))
        self.assertEqual(self.message_ids, [501 + index for index in range(len(sends))])

    def test_delivery_failures_do_not_crash_and_recover_in_new_message(self) -> None:
        reporter = self.reporter(flush_seconds=0.05)
        reporter.note("开始")
        time.sleep(0.05)
        self.api.queue(
            "update_message",
            {"result": "error", "code": "BAD_REQUEST", "msg": "Invalid message(s)"},
            {"result": "error", "code": "BAD_REQUEST", "msg": "Invalid message(s)"},
            {"result": "error", "code": "BAD_REQUEST", "msg": "Invalid message(s)"},
        )
        for index in range(3):
            reporter.progress(f"步骤 {index}")
            time.sleep(0.15)
        reporter.progress("恢复后")
        reporter.close()
        sends = self.api.calls_to("send_message")
        self.assertEqual(len(sends), 2)
        self.assertIn("恢复后", sends[1]["content"])

    def test_a_card_past_the_edit_limit_goes_on_in_a_new_message_at_once(self) -> None:
        asked: list[tuple[float, Exception]] = []
        reporter = self.reporter(flush_seconds=0.05, on_edit_refused=lambda age, exc: asked.append((age, exc)) or True)
        reporter.note("开始")
        time.sleep(0.05)
        refused = {"result": "error", "code": "BAD_REQUEST", "msg": "The time limit for editing this message has passed"}
        self.api.queue("update_message", refused)
        with self.assertLogs("coding_wand.progress", "WARNING") as logged:
            reporter.progress("十分钟以后的一步")
            deadline = time.monotonic() + 5
            while len(self.api.calls_to("send_message")) < 2 and time.monotonic() < deadline:
                time.sleep(0.02)
        self.assertEqual([(record.levelname, record.exc_info) for record in logged.records], [("WARNING", None)])
        sends = self.api.calls_to("send_message")
        self.assertEqual(len(sends), 2)
        self.assertIn("开始", sends[1]["content"])
        self.assertIn("十分钟以后的一步", sends[1]["content"])
        self.assertEqual(len(asked), 1)
        self.assertGreaterEqual(asked[0][0], 0.0)
        reporter.close()
        self.assertEqual(len(self.api.calls_to("send_message")), 2)
        self.assertEqual(self.api.calls_to("update_message")[-1]["message_id"], 502)
        self.assertIn(CLOSED_FOOTER, self.api.calls_to("update_message")[-1]["content"])

    def test_a_refused_edit_that_is_not_the_limit_keeps_the_three_tries(self) -> None:
        reporter = self.reporter(flush_seconds=0.05, on_edit_refused=lambda age, exc: False)
        reporter.note("开始")
        time.sleep(0.05)
        self.api.queue("update_message", {"result": "error", "code": "BAD_REQUEST", "msg": "Invalid message(s)"})
        reporter.progress("一步")
        time.sleep(0.2)
        self.assertEqual(len(self.api.calls_to("send_message")), 1)
        reporter.close()

    def test_a_run_of_tool_calls_is_one_fold_between_what_the_model_says(self) -> None:
        reporter = self.reporter(max_chars=9000)
        reporter.progress("先看仓库。")
        for activity in ("**Bash** · 查看状态", "**Read** · 正在读取 `a.py`", "**Bash** · 跑测试\n```\n第二行"):
            reporter.activity(activity)
        reporter.progress("测试过了，改文档。")
        reporter.activity("**Edit** · 正在修改 `docs/a.md`")
        time.sleep(0.5)
        content = self.api.calls[-1][1]["content"]
        self.assertIn("**1. 进度**\n先看仓库。\n\n```spoiler 🔧 工具 ×3（Bash 2、Read 1）\n"
                      "**2.** **Bash** · 查看状态\n\n**3.** **Read** · 正在读取 `a.py`\n\n"
                      "**4.** **Bash** · 跑测试 ``` 第二行\n```\n\n**5. 进度**\n测试过了，改文档。", content)
        self.assertIn("```spoiler 🔧 工具 ×1（Edit 1）\n**6.** **Edit** · 正在修改 `docs/a.md`\n```\n\n"
                      "*最近：* **Edit** · 正在修改 `docs/a.md`", content)
        self.assertEqual(content.count("最近："), 1)
        reporter.progress("写完了。")
        reporter.close()
        self.assertNotIn("最近：", self.api.calls[-1][1]["content"])
        unnamed = self.reporter(max_chars=9000)
        unnamed.activity("工具 run_command 出错：超时")
        unnamed.close()
        self.assertIn("```spoiler 🔧 工具 ×1\n**1.** 工具 run_command 出错：超时\n```", self.api.calls[-1][1]["content"])

    def test_the_fold_title_counts_every_entry_and_keeps_no_fence_characters(self) -> None:
        title = ProgressReporter._render_tools([(1, "**Read** · a"), (2, "工具 x 出错"), (3, "**Odd`name~** · b")])
        self.assertTrue(title.startswith("```spoiler 🔧 工具 ×3（Read 1、Oddname 1、其他 1）\n"), title)

    def test_a_tool_run_split_by_a_full_message_numbers_on_and_the_frozen_part_has_no_latest_line(self) -> None:
        reporter = self.reporter(max_chars=700)
        for index in range(15):
            reporter.activity(f"**Bash** · 第 {index + 1} 条命令，" + "说明" * 10)
        reporter.close()
        contents = [request["content"] for _method, request in self.api.calls]
        frozen = [c for c in contents if CONTINUED_FOOTER in c]
        self.assertTrue(frozen)
        self.assertFalse(any("最近：" in c for c in frozen))
        self.assertTrue(all(len(c) <= 700 + 200 for c in contents))
        numbers = sorted({int(n) for c in contents for n in __import__("re").findall(r"\*\*(\d+)\.\*\* \*\*Bash", c)})
        self.assertEqual(numbers, list(range(1, 16)))
        self.assertTrue(self.api.calls_to("send_message")[-1]["content"].startswith("**Claude Code · 本轮进度**\n\n```spoiler"))

    def test_an_entry_too_long_for_any_card_is_cut_to_fit_with_the_task_list(self) -> None:
        reporter = self.reporter(max_chars=9000)
        reporter.progress("先说两句。")
        time.sleep(0.05)
        reporter.tasks(tuple(TaskItem(f"todo:{i}", f"第 {i} 步" + "细" * 300, "pending") for i in range(5)))
        reporter.progress("长" * 12_000)
        reporter.close()
        contents = [request["content"] for _method, request in self.api.calls]
        self.assertTrue(all(len(content) <= 9000 + 50 for content in contents), [len(c) for c in contents])
        last = self.api.calls_to("send_message")[-1]["content"]
        self.assertIn("**2. 进度**\n长", last)
        self.assertIn("…（过长，已截断，共 12000 字）", last)
        self.assertIn("第 4 步", last)
        self.assertTrue(last.endswith(f"{CLOSED_FOOTER}*"), last[-60:])
        self.assertEqual(len(self.api.calls_to("send_message")), 2)
        reporter = self.reporter(max_chars=600)
        reporter.progress("跑这个：\n```\n" + "x = 1\n" * 200 + "```")
        reporter.close()
        content = self.api.calls[-1][1]["content"]
        self.assertLessEqual(len(content), 600 + 50)
        self.assertIn("\n```\n…（过长，已截断，共 1212 字）\n\n*已记录 1 条事件。", content)
        self.assertEqual(content.count("```"), 2)

    def test_a_long_tool_call_is_counted_once_and_its_latest_line_is_short(self) -> None:
        command = "**Bash** · `" + "echo 1; " * 200 + "`"
        reporter = self.reporter(max_chars=2000)
        reporter.activity(command)
        time.sleep(0.05)
        content = self.api.calls_to("send_message")[-1]["content"]
        self.assertIn(f"**1.** {command}\n```", content)
        self.assertNotIn("过长", content)
        latest = content.split("*最近：* ")[1].split("\n")[0]
        self.assertTrue(latest.startswith("**Bash** · `echo 1; echo 1;") and latest.endswith("…"), latest)
        self.assertLessEqual(len(latest), 201)
        reporter.activity("**Bash** · `" + "x" * 2500 + "`")
        time.sleep(0.5)
        content = self.api.calls_to("send_message")[-1]["content"]
        self.assertLessEqual(len(content), 2000)
        self.assertIn("**2.** **Bash** · `" + "x" * 1500, content)
        self.assertIn("…（过长，已截断，共 2513 字）", content)
        reporter.close()
        contents = [request["content"] for _method, request in self.api.calls]
        self.assertTrue(all(len(c) <= 2000 + 50 for c in contents), [len(c) for c in contents])

    def test_a_task_list_that_would_overfill_the_card_starts_a_new_one(self) -> None:
        reporter = self.reporter(max_chars=1000)
        reporter.progress("进度 " + "长" * 700)
        time.sleep(0.05)
        reporter.tasks(tuple(TaskItem(f"todo:{i}", f"第 {i} 步" + "细" * 80, "pending") for i in range(5)))
        reporter.close()
        contents = [request["content"] for _method, request in self.api.calls]
        self.assertTrue(all(len(c) <= 1000 + 50 for c in contents), [len(c) for c in contents])
        self.assertEqual(len(self.api.calls_to("send_message")), 2)
        frozen = self.api.calls_to("update_message")[-1]["content"]
        self.assertIn("长" * 700, frozen)
        self.assertIn(CONTINUED_FOOTER, frozen)
        self.assertNotIn("任务清单", frozen)
        last = self.api.calls_to("send_message")[-1]["content"]
        self.assertIn("第 4 步", last)
        self.assertTrue(last.endswith(f"{CLOSED_FOOTER}*"), last[-60:])

    def test_kinds_are_drawn_in_the_cards_language(self) -> None:
        from coding_wand import i18n
        with i18n.use("en"):
            reporter = self.reporter(max_chars=9000)
        reporter.progress("reading")
        reporter.activity("**Read** · a.py")
        time.sleep(0.4)
        content = self.api.calls[-1][1]["content"]
        reporter.close()
        self.assertIn("**1. Progress**\nreading", content)
        self.assertIn("```spoiler 🔧 Tools ×1 (Read 1)", content)
        self.assertIn("*Latest:* **Read** · a.py", content)

    def last_card(self) -> str:
        return self.api.calls_to("update_message")[-1]["content"]

    def test_thinking_is_one_line_until_it_is_over_or_the_next_step(self) -> None:
        reporter = self.reporter(max_chars=2000, thinking_seconds=0.3)
        reporter.note("任务已启动")
        time.sleep(0.05)
        reporter.thinking(1450)
        time.sleep(0.45)
        self.assertIn("*思考中，约 1,450 token*", self.last_card())
        self.assertIn("已记录 1 条事件。", self.last_card())
        reporter.thinking(0)
        time.sleep(0.45)
        self.assertNotIn("思考中", self.last_card())
        reporter.thinking(300)
        time.sleep(0.45)
        reporter.activity("**Read** · 正在读取 `a.py`")
        time.sleep(0.35)
        self.assertNotIn("思考中", self.last_card())
        self.assertIn("*最近：* **Read** · 正在读取 `a.py`", self.last_card())
        reporter.thinking(None)
        time.sleep(0.45)
        self.assertTrue(self.last_card().index("*最近：*") < self.last_card().index("*思考中…*"))
        reporter.activity("**Read** · 正在读取 `a.py`")
        time.sleep(0.35)
        self.assertNotIn("思考中", self.last_card())
        self.assertIn("已记录 2 条事件。", self.last_card())
        reporter.thinking(80)
        reporter.close()
        self.assertNotIn("思考中", self.last_card())
        reporter.thinking(90)
        self.assertEqual(len(self.api.calls_to("send_message")), 1)
        from coding_wand import i18n
        with i18n.use("en"):
            english = self.reporter(max_chars=2000, thinking_seconds=0.3)
        english.note("started")
        time.sleep(0.05)
        english.thinking(2000)
        time.sleep(0.45)
        self.assertIn("*Thinking, about 2,000 tokens*", self.last_card())
        english.close()

    def test_thinking_alone_edits_the_card_at_most_every_15_seconds(self) -> None:
        reporter = self.reporter(max_chars=2000)
        reporter.note("任务已启动")
        time.sleep(0.05)
        for tokens in range(50, 2550, 50):
            reporter.thinking(tokens)
            time.sleep(0.02)
        time.sleep(0.3)
        self.assertEqual(self.api.calls_to("update_message"), [])
        reporter.progress("先读文件")
        time.sleep(0.35)
        self.assertEqual(len(self.api.calls_to("update_message")), 1)
        self.assertNotIn("思考中", self.last_card())
        reporter.close()
        scaled = self.reporter(max_chars=2000, thinking_seconds=0.6)
        scaled.note("任务已启动")
        time.sleep(0.05)
        before = len(self.api.calls_to("update_message"))
        began = time.monotonic()
        for tokens in range(50, 2550, 50):
            scaled.thinking(tokens)
            time.sleep(0.024)
        time.sleep(0.7)
        edits = self.api.calls_to("update_message")[before:]
        self.assertLessEqual(len(edits), int((time.monotonic() - began) / 0.6) + 1)
        self.assertIn("*思考中，约 2,500 token*", edits[-1]["content"])
        for _ in range(50):
            scaled.thinking(2500)
        time.sleep(0.7)
        self.assertEqual(len(self.api.calls_to("update_message")) - before, len(edits))
        scaled.close()
        self.assertEqual(len(self.api.calls_to("send_message")), 2)

    def test_thinking_never_makes_a_post_a_new_card_or_a_retry(self) -> None:
        failed = {"result": "error", "code": "BAD_REQUEST", "msg": "Invalid message(s)"}
        self.api.queue("send_message", *[failed] * 30)
        reporter = self.reporter(max_chars=2000, thinking_seconds=0.1)
        with self.assertLogs("coding_wand.progress", "ERROR"):
            reporter.note("任务已启动")
            time.sleep(0.1)
            for tokens in range(50, 1050, 50):
                reporter.thinking(tokens)
                time.sleep(0.02)
            time.sleep(0.3)
        self.assertEqual(len(self.api.calls_to("send_message")), 1)
        self.api.responses["send_message"].clear()
        reporter.close()

        self.api.calls.clear()
        self.api.queue("update_message", *[failed] * 60)
        refused: list[float] = []
        reporter = self.reporter(max_chars=2000, thinking_seconds=0.1, on_edit_refused=lambda age, exc: refused.append(age) or False)
        with self.assertLogs("coding_wand.progress", "WARNING"):
            reporter.note("任务已启动")
            time.sleep(0.05)
            for tokens in range(50, 2050, 50):
                reporter.thinking(tokens)
                time.sleep(0.02)
            time.sleep(0.2)
            reporter.progress("第二步")
            time.sleep(0.35)
            reporter.close()
        self.assertEqual(len(self.api.calls_to("send_message")), 1)
        edits = self.api.calls_to("update_message")
        self.assertEqual(sum("思考中" in edit["content"] for edit in edits), 1)
        self.assertEqual(len(refused), 2)

    def test_an_edit_that_would_change_nothing_is_not_sent(self) -> None:
        reporter = self.reporter(max_chars=2000, thinking_seconds=0.2)
        reporter.note("任务已启动")
        reporter.activity("**Read** · 正在读取 `a.py`")
        time.sleep(0.35)
        edits = len(self.api.calls_to("update_message"))
        reporter.thinking(None)
        reporter.activity("**Read** · 正在读取 `a.py`")
        time.sleep(0.45)
        self.assertEqual(len(self.api.calls_to("update_message")), edits)
        items = (TaskItem("todo:1", "第一步", "in_progress"),)
        reporter.tasks(items)
        time.sleep(0.35)
        reporter.tasks(items)
        time.sleep(0.35)
        self.assertEqual(len(self.api.calls_to("update_message")), edits + 1)
        reporter.close()


class EntryNumberTests(unittest.TestCase):
    def test_an_entry_knows_its_number_as_it_is_queued(self) -> None:
        api = FakeApi()
        reporter = ProgressReporter(ServerTransport(api, sleep=lambda _: None), stream_id=4, topic="t", label="x",
                                    flush_seconds=0.05)
        self.assertEqual(reporter.note("任务已启动"), 1)
        self.assertEqual(reporter.progress("先读文件"), 2)
        self.assertEqual(reporter.progress("先读文件"), 2)
        self.assertEqual(reporter.activity("**Read** · a.py"), 3)
        self.assertEqual(reporter.progress("   "), None)
        reporter.close()
        content = api.calls_to("update_message")[-1]["content"]
        self.assertIn("**2. 进度**\n先读文件", content)
        self.assertIn("**3.** **Read** · a.py", content)
        self.assertIsNone(reporter.progress("关了以后"))


class AskCardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.api = FakeApi()
        self.transport = ServerTransport(self.api, sleep=lambda _: None)

    def test_items_run_from_a_marked_line_to_a_blank_line(self) -> None:
        text = (
            "查到了。\n\n❓ 打开 https://example.com/login 登录\n好了回我一句\n\n接着干。\n"
            "- ❓ 选 A 还是 B？\n1. A\n2. B\n\n```\n❓ 代码里的不算\n```\n❓️ 第三件\n\n❓\n"
        )
        self.assertEqual(asked_items(text), [
            "❓ 打开 https://example.com/login 登录\n好了回我一句",
            "❓ 选 A 还是 B？\n1. A\n2. B",
            "❓ 第三件",
        ])
        self.assertEqual(asked_items("没有要问的。？"), [])
        self.assertEqual(asked_items("要你回答的以 ❓ 开头"), [])
        self.assertEqual(asked_items("❓ 请在你电脑上跑：\n```\nssh -L 1:2\n\nexit\n```\n\n别的"),
                         ["❓ 请在你电脑上跑：\n```\nssh -L 1:2\n\nexit\n```"])
        self.assertEqual(asked_items("```\n~~~\n```\n❓ 这才是"), ["❓ 这才是"])
        self.assertEqual(asked_items("```\n```python\n❓ 还在代码里\n```\n❓ 这才是"), ["❓ 这才是"])

    def test_the_choices_listed_right_under_a_question_are_the_items(self) -> None:
        self.assertEqual(asked_items("两种做法都行。\n\n❓ 用哪个方案？\n- 方案甲\n- 方案乙\n\n我先接着看日志。"),
                         ["❓ 用哪个方案？\n- 方案甲\n- 方案乙"])
        self.assertEqual(asked_items("❓ 部署到哪个分支？\n- `main`\n- `release/2.x`\n* `- 不是新的一行`\n\n别的"),
                         ["❓ 部署到哪个分支？\n- `main`\n- `release/2.x`\n* `- 不是新的一行`"])
        self.assertEqual(asked_parts("❓ 用哪个方案？\n\n- 方案甲\n- 方案乙"), (["❓ 用哪个方案？"], "- 方案甲\n- 方案乙"))

    def test_the_rest_of_a_text_is_what_it_says_besides_its_items_as_written(self) -> None:
        text = ("查到了，问题在缓存。\n\n```\nkey  = 1\n\n\n❓ 代码里的不算\n```\n\n❓ 要不要清缓存？\n清了要重新登录\n\n"
                "另外日志有 3 G。\n- ❓ 日志删不删？\n\n\n我先接着跑测试。")
        items, rest = asked_parts(text)
        self.assertEqual(items, asked_items(text))
        self.assertEqual(items, ["❓ 要不要清缓存？\n清了要重新登录", "❓ 日志删不删？"])
        self.assertEqual(rest, "查到了，问题在缓存。\n\n```\nkey  = 1\n\n\n❓ 代码里的不算\n```\n\n另外日志有 3 G。\n\n我先接着跑测试。")
        self.assertEqual(asked_parts("❓ 只有一句问话\n- 甲\n- 乙"), (["❓ 只有一句问话\n- 甲\n- 乙"], ""))
        self.assertEqual(asked_parts("没有问话，\n\n只有两段。"), ([], "没有问话，\n\n只有两段。"))
        self.assertEqual(asked_parts("❓\n\n  \n"), ([], ""))

    def card(self, **extra) -> AskCard:
        return AskCard(self.transport, stream_id=4, topic="Task one", label="Claude Code", **extra)

    def posted(self) -> str:
        return self.api.calls_to("send_message")[-1]["content"]

    FOOTER = "\n\n" + ASK_CARD_FOOTER

    def test_the_recap_leaves_out_an_item_that_is_over_with_the_turn(self) -> None:
        card = self.card()
        card.add(["❓ 🔐 请求权限：Bash `#1a2b3c4d`\n- 允许\n- 拒绝", "❓ 要不要清缓存？"])
        card.close()
        recap = card.recap("别的", over={"❓ 🔐 请求权限：Bash `#1a2b3c4d`\n- 允许\n- 拒绝"})
        self.assertIn("❓ 要不要清缓存？", recap)
        self.assertNotIn("请求权限", recap)
        self.assertEqual(card.recap("别的", over=set(card.items)), "")
        self.assertIn("请求权限", card.recap("别的"))

    def test_each_item_says_where_its_original_is(self) -> None:
        card = self.card()
        card.collect("在跑测试。\n\n❓ 要不要清缓存？", where="进度第 75 条 · 20:55")
        card.close()
        content = self.posted()
        self.assertIn("**1.** ❓ 要不要清缓存？\n*（进度第 75 条 · 20:55）*", content)
        self.assertIn("❓ 要不要清缓存？\n*（进度第 75 条 · 20:55）*", card.recap("别的"))
        self.assertNotIn("在跑测试", card.recap("别的"))
        self.assertEqual(card.recap("要不要清缓存？"), "")

    def test_what_was_said_with_a_question_comes_onto_the_card_folded_under_it(self) -> None:
        card = self.card()
        card.collect("查到了：缓存里有 3 天前的旧数据，\n清掉要重新登录。\n\n❓ 要不要清缓存？\n\n我先接着跑测试。",
                     where="进度第 75 条 · 20:55")
        card.close()
        self.assertEqual(self.posted(), (
            "**❓ 待你处理 · Claude Code**（1 件）\n\n"
            "**1.** ❓ 要不要清缓存？\n*（进度第 75 条 · 20:55）*\n\n"
            "```spoiler 背景\n查到了：缓存里有 3 天前的旧数据，\n清掉要重新登录。\n\n我先接着跑测试。\n```" + self.FOOTER))
        card.collect("❓ 第二件：发不发版？", where="进度第 80 条 · 21:00")
        card.close()
        self.assertTrue(self.posted().endswith("**2.** ❓ 第二件：发不发版？\n*（进度第 80 条 · 21:00）*" + self.FOOTER))
        self.assertEqual(self.posted().count("spoiler"), 1)
        with i18n.use("en"):
            english = self.card()
            english.collect("The cache holds old data.\n\n❓ Clear it?", where="progress entry 4 · 20:55")
            english.close()
        self.assertIn("**1.** ❓ Clear it?\n*(progress entry 4 · 20:55)*\n\n```spoiler Background\nThe cache holds old data.\n```",
                      self.posted())

    def test_the_questions_of_one_text_share_its_background_under_the_last_of_them(self) -> None:
        card = self.card()
        card.add(["❓ 早先的一件"], where="进度第 1 条 · 20:50")
        card.collect("先说结论。\n\n❓ 用哪个目录？\n\n另外：\n\n❓ 要不要提交？\n现在工作区有三处改动。\n\n❓ 早先的一件",
                     where="进度第 3 条 · 20:55")
        card.close()
        self.assertEqual(self.posted(), (
            "**❓ 待你处理 · Claude Code**（3 件）\n\n"
            "**1.** ❓ 早先的一件\n*（进度第 1 条 · 20:50）*\n\n"
            "**2.** ❓ 用哪个目录？\n*（进度第 3 条 · 20:55 · 背景见第 3 件）*\n\n"
            "**3.** ❓ 要不要提交？\n现在工作区有三处改动。\n*（进度第 3 条 · 20:55）*\n\n"
            "```spoiler 背景\n先说结论。\n\n另外：\n```" + self.FOOTER))
        bare = self.card()
        bare.collect("说明。\n\n❓ 甲？\n\n❓ 乙？")
        bare.close()
        self.assertIn("**1.** ❓ 甲？\n*（背景见第 2 件）*\n\n**2.** ❓ 乙？\n\n```spoiler 背景\n说明。\n```", self.posted())
        with i18n.use("en"):
            english = self.card()
            english.collect("Why.\n\n❓ A?\n\n❓ B?", where="progress entry 4 · 20:55")
            english.close()
        self.assertIn("**1.** ❓ A?\n*(progress entry 4 · 20:55 · background under item 2)*\n\n**2.** ❓ B?", self.posted())
        sends = len(self.api.calls_to("send_message"))
        bare.collect("换个说法。\n\n❓ 甲？")
        bare.close()
        self.assertEqual(len(self.api.calls_to("send_message")), sends)

    def test_the_line_on_where_an_item_stands_is_a_paragraph_of_its_own_under_a_list(self) -> None:
        card = self.card()
        card.collect("两种都能做。\n\n❓ 用哪个方案？\n- 方案甲\n- 方案乙\n\n❓ 顺手升级依赖吗？\n1. 升\n2) 不升",
                     where="进度第 3 条 · 20:55")
        card.close()
        self.assertIn("**1.** ❓ 用哪个方案？\n- 方案甲\n- 方案乙\n\n*（进度第 3 条 · 20:55 · 背景见第 2 件）*\n\n"
                      "**2.** ❓ 顺手升级依赖吗？\n1. 升\n2) 不升\n\n*（进度第 3 条 · 20:55）*\n\n```spoiler 背景", self.posted())
        self.assertIn("❓ 用哪个方案？\n- 方案甲\n- 方案乙\n\n*（进度第 3 条 · 20:55）*\n\n❓ 顺手", card.recap("别的"))
        self.assertNotIn("背景", card.recap("别的"))

    def test_a_background_keeps_its_links_working_and_its_code_blocks_inside_the_fold(self) -> None:
        card = self.card(links=lambda text: text.replace("(/srv/demo/report.md)", "(/user_uploads/1/ab/report.md)"))
        card.collect("见[报告](/srv/demo/report.md)。\n\n❓ 看完回我", where="进度第 2 条 · 20:55")
        card.close()
        self.assertIn("```spoiler 背景\n见[报告](/user_uploads/1/ab/report.md)。\n```", self.posted())
        card = self.card()
        card.collect("配置是：\n```python\nx = 1\n```\n\n❓ 改不改？")
        card.close()
        self.assertIn("\n\n````spoiler 背景\n配置是：\n```python\nx = 1\n```\n````" + self.FOOTER, self.posted())
        card = self.card()
        card.collect("示例：\n`````md\n````\n内层\n````\n`````\n\n❓ 照这个写？")
        card.close()
        self.assertIn("\n\n``````spoiler 背景\n示例：\n`````md\n````\n内层\n````\n`````\n``````" + self.FOOTER, self.posted())
        card = self.card()
        card.collect("在跑：\n~~~\nmake all\n\n❓ 等不等？")
        card.close()
        self.assertEqual(asked_parts("在跑：\n~~~\nmake all\n\n❓ 等不等？")[0], [])
        card = self.card()
        card.add(["❓ 等不等？"], background="在跑：\n~~~\nmake all")
        card.close()
        self.assertIn("**1.** ❓ 等不等？\n\n```spoiler 背景\n在跑：\n~~~\nmake all\n~~~\n```" + self.FOOTER, self.posted())
        card = self.card()
        card.collect("1. 先看配置：\n   ```dotenv\n   A=1\n   ```\n\n❓ 对不对？")
        card.close()
        self.assertIn("````spoiler 背景\n1. 先看配置：\n```text\nA=1\n```\n````", self.posted())

    def test_a_long_background_is_cut_to_its_own_limit_and_says_where_the_whole_stands(self) -> None:
        card = self.card()
        long = "字" * (ASK_BACKGROUND_CHARS - 10) + "见[报告](/home/user/project/report.md)" + "尾" * 50
        card.collect(long + "\n\n❓ 看完回我", where="进度第 9 条 · 21:30")
        card.close()
        self.assertIn("```spoiler 背景\n" + "字" * (ASK_BACKGROUND_CHARS - 10) + "见…\n\n"
                      "*（背景过长，已截断；全文在本轮进度卡，进度第 9 条 · 21:30）*\n```" + self.FOOTER, self.posted())
        card = self.card()
        card.collect("字" * ASK_BACKGROUND_CHARS + "\n\n❓ 看完回我")
        card.close()
        self.assertIn("```spoiler 背景\n" + "字" * ASK_BACKGROUND_CHARS + "\n```", self.posted())
        card = self.card()
        card.collect("输出：\n```\n" + "x = 1\n" * 400 + "```\n\n❓ 看完回我")
        card.close()
        content = self.posted()
        self.assertRegex(content, r"x = 1\n(x[ =1]*)?…\n```\n\n\*（背景过长，已截断；全文在本轮进度卡）\*\n````\n\n")
        self.assertLess(len(content), ASK_BACKGROUND_CHARS + 300)
        with i18n.use("en"):
            english = self.card()
            english.collect("a" * 2000 + "\n\n❓ Read it?", where="progress entry 4 · 20:55")
            english.close()
        self.assertIn("a…\n\n*(The background is cut short here. All of it is on this turn's progress card, "
                      "progress entry 4 · 20:55.)*\n```", self.posted())

    def test_a_card_too_long_for_one_message_loses_its_oldest_backgrounds_first_never_a_question(self) -> None:
        card = self.card(max_chars=700)
        card.collect("甲" * 250 + "\n\n❓ 第一件？\n\n❓ 第一件的另一问？", where="进度第 3 条 · 20:55")
        card.close()
        self.assertIn("```spoiler 背景\n" + "甲" * 250, self.posted())
        card.collect("乙" * 250 + "\n\n❓ 第二件？", where="进度第 6 条 · 20:58")
        card.close()
        content = self.posted()
        self.assertLessEqual(len(content), 700)
        self.assertNotIn("甲甲", content)
        self.assertIn("**1.** ❓ 第一件？\n*（进度第 3 条 · 20:55 · 背景留在进度卡，这里放不下）*\n\n"
                      "**2.** ❓ 第一件的另一问？\n*（进度第 3 条 · 20:55 · 背景留在进度卡，这里放不下）*\n\n"
                      "**3.** ❓ 第二件？\n*（进度第 6 条 · 20:58）*\n\n```spoiler 背景\n" + "乙" * 250, content)
        card.collect("丙" * 250 + "\n\n" + "\n\n".join(f"❓ 第 {n} 问：" + "问" * 100 for n in range(4, 10)), where="进度第 9 条 · 21:00")
        card.close()
        content = self.posted()
        self.assertGreater(len(content), 700)
        self.assertNotIn("spoiler", content)
        for number in range(1, 10):
            self.assertIn(f"**{number}.** ❓ 第", content)
        self.assertEqual(content.count("背景留在进度卡，这里放不下"), 9)
        with i18n.use("en"):
            english = self.card(max_chars=300)
            english.collect("a" * 400 + "\n\n❓ Read it?", where="progress entry 4 · 20:55")
            english.close()
        self.assertIn("**1.** ❓ Read it?\n*(progress entry 4 · 20:55 · background left on the progress card: no room here)*",
                      self.posted())

    def test_the_cards_limit_is_also_what_the_transport_says_one_message_holds(self) -> None:
        self.transport.max_message_length = 500
        card = self.card()
        card.collect("甲" * 480 + "\n\n❓ 第一件？", where="进度第 3 条 · 20:55")
        card.close()
        sent = self.api.calls_to("send_message")
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["content"], "**❓ 待你处理 · Claude Code**（1 件）\n\n**1.** ❓ 第一件？\n"
                         "*（进度第 3 条 · 20:55 · 背景留在进度卡，这里放不下）*" + self.FOOTER)

    def test_a_long_item_is_not_cut_inside_a_link_nor_a_code_block(self) -> None:
        from coding_wand.progress import ASK_ITEM_CHARS, _cut_outside_link
        text = "字" * (ASK_ITEM_CHARS - 10) + "见[报告](/home/user/project/report.md)" + "尾" * 50
        cut = _cut_outside_link(text, ASK_ITEM_CHARS)
        self.assertTrue(cut.endswith("见"), cut[-5:])
        self.assertEqual(_cut_outside_link("短[文](a.md)后", 100), "短[文](a.md)后")
        self.assertEqual(_cut_outside_link("前[还没写完的标签", 6), "前")
        (item,) = asked_items("❓ " + text)
        self.assertTrue(item.endswith("见…"), item[-5:])
        (item,) = asked_items("❓ 跑这个：\n```\n" + "x\n" * 2000 + "```")
        self.assertTrue(item.endswith("…\n```"), item[-20:])
        self.assertEqual(item.count("```"), 2)

    def test_each_new_item_posts_the_whole_card_and_points_the_old_copy_at_it(self) -> None:
        card = self.card(ref="abcd1234")
        card.collect("先看看。")
        card.close()
        self.assertEqual(self.api.calls_to("send_message"), [])
        card = self.card(ref="abcd1234")
        card.collect("❓ 打开 https://example.com 登录")
        card.collect("❓ 打开 https://example.com 登录")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not self.api.calls_to("send_message"):
            time.sleep(0.01)
        (first,) = self.api.calls_to("send_message")
        self.assertTrue(first["content"].startswith("**❓ 待你处理 · Claude Code**（1 件）"), first["content"])
        self.assertIn("**1.** ❓ 打开 https://example.com 登录", first["content"])
        self.assertIn("在本话题直接回复", first["content"])
        self.assertIn("回合 abcd1234", first["content"])
        card.collect("好了一半。\n\n❓ 选 A 还是 B？")
        card.close()
        second = self.api.calls_to("send_message")[-1]["content"]
        self.assertIn("**2.** ❓ 选 A 还是 B？", second)
        (edit,) = self.api.calls_to("update_message")
        self.assertEqual(edit["message_id"], 501)
        self.assertEqual(edit["content"], "*❓ 「待你处理」已更新为下面那张（共 2 件）。*")
        self.assertEqual(card.recap("完成。选 A 还是 B？我先按 A 做了。"),
                         "\n\n**❓ 本轮中途问过你的事**（汇总在上面的「待你处理」卡片）\n\n❓ 打开 https://example.com 登录")
        self.assertEqual(card.recap("打开 https://example.com 登录 / 选 A 还是 B？"), "")
        card.add(["❓ 最后一件"])
        card.close()
        self.assertIn("**3.** ❓ 最后一件", self.api.calls_to("send_message")[-1]["content"])

    def test_the_recap_compares_whole_items(self) -> None:
        card = self.card()
        card.add(["❓ 请确认：\n删掉 `old/` 目录吗？"])
        card.close()
        recap = card.recap("请确认：我先没删。")
        self.assertEqual(recap, "\n\n**❓ 本轮中途问过你的事**（汇总在上面的「待你处理」卡片）\n\n❓ 请确认：\n删掉 `old/` 目录吗？")
        self.assertEqual(card.recap("❓ 请确认：  删掉 `old/` 目录吗？"), "")

    def test_a_failed_post_is_logged_and_the_recap_does_not_point_at_it(self) -> None:
        card = self.card()
        self.transport.send_text = lambda **_: (_ for _ in ()).throw(RuntimeError("down"))
        with self.assertLogs("coding_wand.progress", level="ERROR"):
            card.collect("❓ 要不要继续？", where="进度第 3 条 · 21:00")
            card.close()
        self.assertEqual(card.items, ["❓ 要不要继续？"])
        self.assertEqual(card.recap("好的"), "\n\n**❓ 本轮中途问过你的事**\n\n❓ 要不要继续？\n*（进度第 3 条 · 21:00）*")

    def test_a_failed_post_is_tried_again_when_the_card_closes(self) -> None:
        card = self.card()
        original = self.transport.send_text
        attempts: list[str] = []

        def send_text(**kwargs):
            attempts.append(kwargs["content"])
            if len(attempts) == 1:
                raise RuntimeError("down")
            return original(**kwargs)

        self.transport.send_text = send_text
        with self.assertLogs("coding_wand.progress", level="ERROR"):
            card.collect("❓ 要不要继续？")
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not attempts:
                time.sleep(0.01)
            time.sleep(0.05)
            card.close()
        (sent,) = self.api.calls_to("send_message")
        self.assertIn("**1.** ❓ 要不要继续？", sent["content"])
        self.assertTrue(card.recap("好的").startswith("\n\n**❓ 本轮中途问过你的事**（汇总在上面的「待你处理」卡片）"))


    def test_the_recap_points_at_the_card_only_if_everything_it_lists_is_on_it(self) -> None:
        card = self.card()
        original = self.transport.send_text
        sends: list[str] = []

        def send_text(**kwargs):
            sends.append(kwargs["content"])
            if len(sends) > 1:
                raise RuntimeError("down")
            return original(**kwargs)

        self.transport.send_text = send_text
        with self.assertLogs("coding_wand.progress", level="ERROR"):
            card.collect("❓ 第一件？")
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not sends:
                time.sleep(0.01)
            time.sleep(0.05)
            card.collect("❓ 第二件？")
            card.close()
        recap = card.recap("好的")
        self.assertIn("第二件", recap)
        self.assertNotIn("汇总在上面", recap)
        self.assertTrue(card.recap("第二件？").startswith("\n\n**❓ 本轮中途问过你的事**（汇总在上面的「待你处理」卡片）"))


if __name__ == "__main__":
    unittest.main()
