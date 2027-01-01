
from __future__ import annotations

import ast
import importlib
import pathlib
import re
import string
import unittest

from coding_wand import i18n, search
from coding_wand.i18n import tr
from coding_wand.i18n_en import EN

SRC = pathlib.Path(__file__).resolve().parent.parent / "src" / "coding_wand"
CJK = re.compile(r"[　-〿一-鿿＀-￯]")
HAN = re.compile(r"[一-鿿]")

NOT_TRANSLATED = (
    "保温 tick：",
    "用户随消息发来的附件", "（原名 ", "：下载失败，无法读取（", "未知错误",
    "CLI 版本变化", "账号登录到期", "备份提醒", "内存提醒",
    "在本频道 ", "条消息里找到", "没有找到同时含 ",
    "在这台机器各个会话的 ",
    "（Bot 附注，不是用户写的",
    "（Bot：", "包括 sleep 之后的部分", "需要的话请重新执行后面的检查",
    "工具调用里给用户看的说明",
    "（旁问：这是一次性副本",
    "`agent-send ",
    "运行 `agent-usage`",
    "运行 `agent-work start ",
    "刚被转到了后台",
    "Bot 不显示结构化的问题", "Bot 不在聊天里收机密",
    "以「答：」开头",
    "`agent-say ",
    "工具调用前的长正文可能显示不出来",
    "写在思考里用户看不到",
    "「」『』",
    "这是一个 worker 会话：会话「",
    "`agent-tell '",
    "用 `{COMMAND}`（用法见 `{COMMAND} --help`）",
    "**「{session}」**", "」\\*\\*[ \\t]*",
    "」\\*\\* · (", "([^「」\\n]+)」",
    "（Bot 转交：",
)
TYPED_ALIASES = {"取消", "确定", "确认", "状态", "开", "关", "中文", "英文", "预览", "默认", "万",
                 "手动", "自动", "询问",
                 "「{name}」",
                 "允许", "同意", "可以", "批准", "好", "行",
                 "永久允许", "总是允许", "一直允许", "以后都允许", "以后不用问",
                 "拒绝", "不同意", "不可以", "不行", "不要",
                 "答", "：:"}
HAN_IN_ENGLISH: tuple[str, ...] = ()


def _tr_templates() -> dict[str, str]:
    found: dict[str, str] = {}
    for path in sorted(SRC.glob("*.py")):
        if path.name in ("i18n.py", "i18n_en.py"):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("tr", "N_")
                    and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                found.setdefault(node.args[0].value, f"{path.name}:{node.lineno}")
    return found


def _all_templates() -> dict[str, str]:
    found = _tr_templates()
    for path in SRC.glob("*.py"):
        importlib.import_module(f"coding_wand.{path.stem}")
    for template in i18n.MARKED:
        found.setdefault(template, "N_")
    return found


def _fields(text: str) -> list[tuple[str, str, str | None]]:
    return sorted((name, spec, conv) for _, name, spec, conv in string.Formatter().parse(text) if name is not None)


class CatalogueTests(unittest.TestCase):
    def test_every_template_has_english_with_the_same_placeholders(self) -> None:
        for template, where in _all_templates().items():
            with self.subTest(where=where, template=template[:40]):
                self.assertIn(template, EN)
                self.assertEqual(_fields(template), _fields(EN[template]))
                english = EN[template]
                for place in HAN_IN_ENGLISH:
                    english = english.replace(place, "")
                self.assertIsNone(HAN.search(english))

    def test_no_stale_entries(self) -> None:
        self.assertEqual(sorted(set(EN) - set(_all_templates())), [])

    def test_no_text_offers_a_task_command_by_its_former_name(self) -> None:
        former = re.compile(r"zcb-(?:say|send|tell|usage|work)\b")
        found = []
        for path in sorted(SRC.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            skipped = {id(leaf) for node in ast.walk(tree) for leaf in ast.walk(node)
                       if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
                       or isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "FORMER"
                       or isinstance(node, ast.Call) and ast.unparse(node.func).startswith("log.")}
            found += [f"{path.name}:{node.lineno}" for node in ast.walk(tree)
                      if isinstance(node, ast.Constant) and isinstance(node.value, str) and former.search(node.value) and id(node) not in skipped]
        self.assertEqual(found, [])

    def test_no_chinese_string_bypasses_tr(self) -> None:
        leaks = []
        for path in sorted(SRC.glob("*.py")):
            if path.name in ("i18n.py", "i18n_en.py", "send_spool.py", "usage_spool.py", "say_spool.py", "tell_spool.py",
                             "work_spool.py", "board_spool.py", "console_words.py"):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Constant) and isinstance(node.value, str) and CJK.search(node.value)):
                    continue
                parent = parents.get(node)
                if isinstance(parent, ast.Expr) and isinstance(parents.get(parent), (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if isinstance(parent, ast.Call) and isinstance(parent.func, ast.Name) and parent.func.id in ("tr", "N_") and parent.args and parent.args[0] is node:
                    continue
                if node.value in TYPED_ALIASES or any(marker in node.value for marker in NOT_TRANSLATED):
                    continue
                if isinstance(parent, ast.JoinedStr) or isinstance(parent, ast.FormattedValue):
                    whole = parent
                    if any(marker in ast.unparse(whole) for marker in NOT_TRANSLATED):
                        continue
                inside_log = False
                cursor = node
                while cursor in parents:
                    cursor = parents[cursor]
                    if (isinstance(cursor, ast.Call) and isinstance(cursor.func, ast.Attribute)
                            and isinstance(cursor.func.value, ast.Name) and cursor.func.value.id == "log"):
                        inside_log = True
                        break
                if not inside_log:
                    leaks.append(f"{path.name}:{node.lineno} {node.value[:40]!r}")
        self.assertEqual(leaks, [])


class TranslateTests(unittest.TestCase):
    def test_default_is_chinese_and_unknown_templates_fall_back(self) -> None:
        self.assertEqual(tr("任务已启动，等待 {agent} 响应…", agent="Claude"), "任务已启动，等待 Claude 响应…")
        with i18n.use("en"):
            self.assertEqual(tr("任务已启动，等待 {agent} 响应…", agent="Claude"), "Started. Waiting for Claude…")
            self.assertEqual(tr("没有这条模板"), "没有这条模板")
            self.assertEqual(tr("会话已改名为「{name}」。", name="运行"), "Session renamed to “运行”.")
        with i18n.use("xx"):
            self.assertEqual(i18n.current(), "zh")

    def test_outside_any_session_the_configured_default_applies(self) -> None:
        self.addCleanup(i18n.set_default, i18n.DEFAULT)
        i18n.set_default("en")
        self.assertEqual(tr("任务已启动，等待 {agent} 响应…", agent="Claude"), "Started. Waiting for Claude…")
        with i18n.use("zh"):
            self.assertEqual(tr("任务已启动，等待 {agent} 响应…", agent="Claude"), "任务已启动，等待 Claude 响应…")

    def test_find_recognises_its_own_results_in_both_languages(self) -> None:
        for language in ("zh", "en"):
            with i18n.use(language):
                none = tr("没有找到同时含 {quoted} 的消息（扫了本频道 {scanned} 条）。\n`/find` 只搜发出命令的这个频道，搜不到私信和别的频道。",
                          quoted="“x”", scanned=3)
                some = tr("在本频道 {scanned} 条消息里找到 **{p2}** 条含 {quoted}", scanned=3, p2=1, quoted="“x”")
            self.assertTrue(search.is_search_traffic(none), none)
            self.assertTrue(search.is_search_traffic(some), some)
        self.assertFalse(search.is_search_traffic("Found a bug in the messages"))


if __name__ == "__main__":
    unittest.main()
