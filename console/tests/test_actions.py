
from __future__ import annotations

import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import SRC
from zcb_console import actions, texts
from zcb_console.actions import (
    ACTIONS, GROUPS, NO_ROW, Action, action_line, attach_line, buttons_for, clean_directory, inside, model_line, new_line,
)
from zcb_console.config import BACKENDS
from zcb_console.errors import Refused

try:
    sys.path.insert(0, str(SRC))
    from coding_wand import i18n, ingress, keepalive, native_slash
    from coding_wand.backends import normalize as normalize_backend
    from coding_wand.config import Settings
    from coding_wand.events import StreamMessageEvent
    from coding_wand.ingress import BOT_COMMANDS, MODEL_PATTERN, SESSION_ID_PATTERN, Ingress, resolve_workspace
    from coding_wand.policy import AccessPolicy
    from coding_wand.state import StateStore
    MISSING = ""
except ImportError as exc:
    MISSING = f"the Bot's code is not importable ({exc.name})"

SESSION = "0a1b2c3d-1111-2222-3333-444455556666"
ROOTS = ["/srv/work/ada", "/srv/shared"]
MEMBERS_ROWS = {"stop", "model", "effort", "permission", "keepalive", "queue", "btw", "review", "language", "close",
                "context", "compact", "autocompact", "recap", "rewind", "diff", "restore", "files", "help"}


class ActionTableTests(unittest.TestCase):
    def refused(self, func, *args) -> Refused:
        with self.assertRaises(Refused) as caught:
            func(*args)
        return caught.exception

    def test_args_never_reach_the_line_unchecked(self) -> None:
        rows = {"effort": Action("/bot effort", args="required"), "queue": Action("/bot queue", args="optional")}
        with mock.patch.dict(ACTIONS, rows):
            self.assertEqual(action_line("effort", " high ")[1], "/bot effort high")
            self.assertEqual(action_line("queue", None)[1], "/bot queue")
            self.assertEqual(action_line("queue", "cancel 1")[1], "/bot queue cancel 1")
            for bad in ("high\n/bot permission bypass", "a\rb", "a\tb", "a\x00b", "a\u2028b", "a\u200bb", "x" * 501,
                        5, ["high"], True):
                self.assertEqual(self.refused(action_line, "effort", bad).code, "BAD_REQUEST", repr(bad))
            self.assertEqual(self.refused(action_line, "effort", None).code, "BAD_REQUEST")
            self.assertEqual(self.refused(action_line, "effort", " ").code, "BAD_REQUEST")
            self.assertEqual(self.refused(action_line, "stop", "now").code, "BAD_REQUEST")
            self.assertEqual(len(action_line("effort", "x" * 500)[1]), len("/bot effort ") + 500)

    def test_the_members_rows_are_the_ones_whose_answers_were_read(self) -> None:
        self.assertEqual({name for name, row in ACTIONS.items() if not row.owner}, MEMBERS_ROWS)
        self.assertTrue(ACTIONS["status"].owner, "the Bot's /status names every other topic that has work (S1)")
        self.assertNotIn("status", [row["name"] for row in buttons_for("claude", owner=False)])
        self.assertIn("status", [row["name"] for row in buttons_for("claude", owner=True)])

    def test_a_typed_bot_command_is_told_from_everything_else(self) -> None:
        for text, words in (("/bot find 登录", ["find", "登录"]), ("  /BOT\tSessions  claude", ["sessions", "claude"]),
                            ("/bot", []), ("/Bot\nattach claude x", ["attach", "claude", "x"]),
                            ("/zcb find 登录", ["find", "登录"]), ("  /ZCB\tSessions  claude", ["sessions", "claude"]),
                            ("/zcb", []), ("/Zcb\nattach claude x", ["attach", "claude", "x"])):
            self.assertEqual(actions.typed_command(text), words, text)
        for text in ("/botx find", "bot find", "说 /bot find", "/compact", "/b ot", "", "  ", "//bot find", "/ bot find",
                     "/zcbx find", "zcb find", "//zcb find"):
            self.assertIsNone(actions.typed_command(text), text)

    def test_the_workers_account_is_designated_through_the_accounts_row(self) -> None:
        for args, line in (("worker b", "/bot account worker b"), ("worker off", "/bot account worker off"),
                           ("  worker   b-2 ", "/bot account worker b-2"), ("worker", "/bot account worker"), ("b", "/bot account b")):
            row, said = actions.action_line("account", args)
            self.assertEqual((said, row.owner, row.fresh), (line, True, True), args)
        for args in ("worker b c", "worker b\n/account worker c", "workers b", "worker /x"):
            with self.assertRaises(Refused, msg=args):
                actions.action_line("account", args)
        hint = texts.BUTTONS["account"][1]
        self.assertIn("worker 加标签", hint)
        self.assertIn("worker off", hint)
        actions.action_line("account", "worker off")
        for text in ("/account worker b", "/bot account worker off", "/zcb account worker off", "/ACCOUNT Worker b"):
            self.assertEqual(actions.typed_needs(text), (True, True), text)

    def test_a_typed_line_that_is_a_command_of_the_bots_needs_what_its_row_needs(self) -> None:
        needs = actions.typed_needs
        for name, want in (("stop", (False, False)), ("model", (False, False)), ("find", (True, False)),
                           ("permission", (False, True)), ("restart", (True, True)), ("account", (True, True))):
            for text in (f"/{name}", f"/{name} x y", f"/{name.upper()}", f"  /{name}\n第二行", f"/bot {name}",
                         f"  /BOT\t{name.capitalize()}  x", f"/bot\n{name}", f"/bot /{name}", f"/zcb {name}",
                         f"  /ZCB\t{name.capitalize()}  x", f"/zcb\n{name}", f"/zcb /{name}"):
                self.assertEqual(needs(text), want, text)
        self.assertEqual(set(NO_ROW), {"new", "attach", "rename", "fork"})
        for name in NO_ROW:
            for text in (f"/{name} x", f"/bot {name} x", f"/zcb {name} x", f"/{name.upper()}"):
                self.assertEqual(needs(text), (True, False), text)
        for text in ("/bot", "/bot ", "/BOT nosuch", "/bot 帮助", "/bot bot stop", "/bot zcb stop",
                     "/zcb", "/zcb ", "/ZCB nosuch", "/zcb zcb stop"):
            self.assertEqual(needs(text), (True, False), text)
        for text in ("", "  ", "你好", "stop", "说 /restart", "/", "//restart", "/ restart", "/restartx", "/re-start",
                     "/restart.sh", "/restart/now", "/clear", "/cost", "/botx restart", "bot restart", "/bots", "/zcbx restart", "zcb restart",
                     "> /restart",
                     "/usage-credits", "/permissions", "/\uff53top", "/f\u00f6rk 支线"):
            self.assertEqual(needs(text), (False, False), text)
        self.assertEqual(needs("/for\u212a 支线"), (True, False))
        self.assertEqual(needs("/FOR\u212a 支线"), (True, False))
        self.assertEqual(needs("/\u212aeepalive on"), needs("/keepalive on"))
        self.assertEqual(needs("/bot for\u212a 支线"), (True, False))
        self.assertEqual(needs("/ZC\u212a stop"), (False, False))

    def test_a_letter_that_lower_cases_into_a_name_is_read_as_that_name(self) -> None:
        folds: dict[str, list[str]] = {}
        for code in range(128, 0x110000):
            lowered = chr(code).lower()
            if len(lowered) == 1 and lowered.isascii() and lowered.isalpha():
                folds.setdefault(lowered, []).append(chr(code))
        self.assertIn("\u212a", folds.get("k", []))
        tried = 0
        for name in sorted(set(ACTIONS) | set(NO_ROW)):
            row = ACTIONS.get(name)
            want = (True, False) if row is None else (row.owner, row.fresh)
            for letter, others in folds.items():
                for other in others:
                    for variant in {name.replace(letter, other), name.replace(letter, other, 1), name.upper().replace(letter.upper(), other)}:
                        if variant.lower() != name or variant == name:
                            continue
                        tried += 1
                        for text in (f"/{variant}", f"/{variant} x y", f"  /{variant}\n第二行", f"/bot {variant} x"):
                            self.assertEqual(actions.typed_needs(text), want, (name, ascii(text)))
        self.assertGreaterEqual(tried, 2)
        self.assertEqual(actions.typed_needs("/for\u212a 支线"), (True, False))
        self.assertEqual(actions.typed_needs("/\u212aeepalive on"), (ACTIONS["keepalive"].owner, ACTIONS["keepalive"].fresh))

    def test_a_rows_line_is_the_reserved_name_and_the_rows_own(self) -> None:
        for name, row in ACTIONS.items():
            self.assertEqual(row.line, f"/bot {name}")

    def test_new_line(self) -> None:
        self.assertEqual(new_line("claude", "/srv/work/ada/proj", ROOTS),
                         ("/srv/work/ada/proj", "/bot new claude /srv/work/ada/proj"))
        self.assertEqual(new_line("codex", "/srv/shared", ROOTS)[1], "/bot new codex /srv/shared")
        self.assertEqual(new_line("antigravity", "/srv/work/ada/我的 项目 (v2)", ROOTS)[1],
                         "/bot new antigravity /srv/work/ada/我的 项目 (v2)")

    def test_a_directory_that_is_not_absolute_and_normalised_is_refused(self) -> None:
        for bad in ("proj", "./proj", "", "/srv/work/ada/../ben", "/srv/work/ada/", "/srv/work/ada//x", "//srv/work/ada",
                    "/srv/work/ada/.", "/srv/work/ada/a\nb", "/srv/work/ada/a\rb", "/srv/work/ada/a\tb",
                    "/srv/work/ada/a\x00b", "/srv/work/ada/a\u2028b", "/srv/work/ada/a\u202eb", "/srv/work/ada/x ",
                    "/srv/work/ada/x\u3000", "/srv/work/ada/x'", '/srv/work/ada/x"', "/srv/work/ada/x`",
                    "/srv/work/ada/" + "x" * 1000, None, 5, ["/srv/work/ada"], {"cwd": "/srv/work/ada"}):
            error = self.refused(new_line, "claude", bad, ROOTS)
            self.assertEqual((error.status, error.code), (400, "BAD_REQUEST"), repr(bad))

    def test_a_directory_outside_the_persons_roots_is_forbidden(self) -> None:
        for outside in ("/srv/work/ben", "/srv/work/adam", "/srv/work", "/", "/etc", "/srv/sharedx/y"):
            error = self.refused(new_line, "claude", outside, ROOTS)
            self.assertEqual((error.status, error.code), (403, "FORBIDDEN"), outside)
        self.assertEqual(self.refused(new_line, "claude", "/srv/work/ada", []).code, "FORBIDDEN")
        self.assertTrue(inside("/etc/x", ["/"]))
        self.assertFalse(inside("/srv/work/adam", ["/srv/work/ada"]))
        self.assertIsNone(clean_directory("/srv/work/ada/"))
        self.assertEqual(clean_directory("/"), "/")

    def test_attach_model_and_backend(self) -> None:
        self.assertEqual(attach_line("codex", SESSION.upper()), f"/bot attach codex {SESSION}")
        for bad in ("", "abc", SESSION + "\n", SESSION + " x", " " + SESSION, SESSION[:-1], None, 5, [SESSION]):
            self.assertEqual(self.refused(attach_line, "codex", bad).code, "BAD_REQUEST", repr(bad))
        self.assertEqual(model_line("opus-5.5[1m]"), "/bot model opus-5.5[1m]")
        for bad in ("", "a b", "a\nb", "-x", "x" * 65, "模型", None, 5):
            self.assertEqual(self.refused(model_line, bad).code, "BAD_REQUEST", repr(bad))
        self.assertEqual(actions.backend_of("antigravity"), "antigravity")
        for bad in ("agy", "Claude", "", None, 5, ["claude"]):
            self.assertEqual(self.refused(actions.backend_of, bad).code, "BAD_REQUEST", repr(bad))
        self.assertEqual(actions.rename_line("新名字 2"), "/bot rename 新名字 2")


@unittest.skipIf(MISSING, MISSING)
class AgainstTheBotsParser(unittest.TestCase):

    @staticmethod
    def parts(line: str) -> list[str]:
        assert line.startswith("/bot ")
        return ("/" + line[len("/bot "):]).strip().split(None, 2)

    def test_every_command_of_the_bots_is_a_row_or_named_as_none(self) -> None:
        self.assertEqual(set(ACTIONS) | set(NO_ROW), set(BOT_COMMANDS))

    def test_the_shapes_are_the_bots_own_words(self) -> None:
        def words(name: str) -> set[str]:
            return set(ACTIONS[name].shape.split("|"))

        self.assertEqual(words("permission"), set(ingress.PERMISSION_ALIASES))
        self.assertEqual(words("language"), set(ingress.LANGUAGE_ALIASES))
        for word in ingress.AUTOCOMPACT_RESET:
            self.assertEqual(action_line("autocompact", word)[1], f"/bot autocompact {word}")
        for size in ("40万", "400k", "0.4M", "400000", "400", "40 万 "):
            self.assertIsNotNone(ingress.parse_tokens(size))
            action_line("autocompact", size)
        for level in ("low", "high", "xhigh", "ultra", "auto"):
            self.assertTrue(ingress.EFFORT_PATTERN.match(level))
            action_line("effort", level)
        for name in ("rewind", "restore"):
            for args, read in (("-2", (2, False, "")), ("-2 预览", (2, True, "")), ("-10 preview", (10, True, ""))):
                self.assertEqual(ingress.branch_args(self.parts(action_line(name, args)[1])[1]
                                                     + " " + " ".join(self.parts(action_line(name, args)[1])[2:])), read)
        self.assertEqual(ingress.branch_args(action_line("diff", "-3")[1][len("/bot diff"):]), (3, False, ""))
        self.assertTrue({"预览", "preview"} <= ingress.DRY_RUN_WORDS)
        for backend in ("claude", "codex", "antigravity", "agy"):
            self.assertIn(normalize_backend(backend), BACKENDS)
            action_line("sessions", backend)
            action_line("upgrade", backend)

    def bot(self, tmp: Path, **more: str) -> "Ingress":
        settings = Settings.from_env({**more,
            "WAND_KEYFILE": str(tmp / "keyfile"), "WAND_ALLOWED_USER_IDS": "10", "WAND_ALLOWED_STREAM_IDS": "1",
            "WAND_WORKSPACE_ROOTS": str(tmp), "WAND_STATE_DIR": str(tmp / "state"), "WAND_DATA_DIR": str(tmp / "data"),
            "WAND_CLAUDE_HOME": str(tmp / "claude"), "WAND_CLAUDE_ACCOUNTS_DIR": str(tmp / "accounts"),
            "WAND_CODEX_HOME": str(tmp / "codex"), "WAND_ANTIGRAVITY_HOME": str(tmp / "agy")})
        state = StateStore(tmp / "state.sqlite3")
        state.initialize()
        return Ingress(settings=settings, state=state,
                       policy=AccessPolicy(settings.allowed_user_ids, settings.allowed_stream_ids),
                       private_stream_ids=frozenset({1}), bot_user_ids=frozenset({1}))

    def test_the_bot_knows_every_rows_line_and_refuses_it_where_the_row_is_not_offered(self) -> None:
        example = {"model": "opus-5.5", "effort": "high", "permission": "manual", "keepalive": "on 2", "queue": "cancel 1",
                   "btw": "这是做什么的", "review": "base main", "language": "zh", "compact": "sonnet force",
                   "autocompact": "40万", "recap": "2", "rewind": "-1 预览", "diff": "-1", "restore": "-1 预览",
                   "files": "pdf", "send": "README.md", "account": "b", "sessions": "claude 5", "find": "登录",
                   "restart": "cancel", "upgrade": "claude 2.1.353", "tell": "ok 1", "board": "接口 讨论"}
        self.assertEqual(set(example), {name for name, row in ACTIONS.items() if row.args != "none"})
        refusals = {"permission": "固定不询问", "autocompact": "没有这个开关", "restore": "没有文件备份",
                    "review": "没有 Bot 能启动的自带审查", "keepalive": "不提供保温"}
        with tempfile.TemporaryDirectory() as tmp, i18n.use("zh"):
            bot = self.bot(Path(tmp))
            number = 100
            for name, row in ACTIONS.items():
                for backend in BACKENDS:
                    for args in dict.fromkeys(("" if row.args != "required" else example[name], example.get(name, ""))):
                        number += 1
                        topic = f"{name} {backend} {number}"
                        session = bot.state.create_session(owner_user_id=10, stream_id=1, topic=topic,
                                                           created_by_message_id=number, backend=backend, cwd=tmp)
                        line = action_line(name, args)[1]
                        event = StreamMessageEvent(event_key=f"t:{number}", message_id=number, sender_id=10, stream_id=1,
                                                   stream_name="console", topic=topic, content=line)
                        done = bot._command(event, session, "/" + line[len("/bot "):])
                        said = " ".join(getattr(action, "content", "") for action in done)
                        self.assertNotIn("未知命令", said, line)
                        if name in refusals:
                            self.assertEqual(refusals[name] in said, backend not in row.backends, (line, backend, said))
        self.assertEqual(set(refusals) | {"rewind"}, {name for name, row in ACTIONS.items() if row.backends != BACKENDS})
        self.assertIsNotNone(keepalive.unavailable("antigravity"))
        from coding_wand.executor import _history_edit_refusal
        self.assertEqual([_history_edit_refusal(backend) is None for backend in BACKENDS], [True, True, False])

    def test_no_row_of_a_members_names_somebody_elses_conversation(self) -> None:
        theirs = "ada 的并购谈判（made up）"
        example = {"model": "opus-5.5", "effort": "high", "permission": "manual", "keepalive": "status", "queue": "cancel 1",
                   "btw": "这是做什么的", "review": "base main", "language": "zh", "compact": "sonnet force",
                   "autocompact": "40万", "recap": "2", "rewind": "-1 预览", "diff": "-1", "restore": "-1 预览",
                   "files": "pdf"}
        with tempfile.TemporaryDirectory() as tmp, i18n.use("zh"):
            bot = self.bot(Path(tmp))
            other = bot.state.create_session(owner_user_id=10, stream_id=1, topic=theirs, created_by_message_id=1,
                                             backend="claude", cwd=tmp)
            bot.state.enqueue_turn(session_id=other["id"], source_message_id=2, prompt="made up")

            def said(name: str, args: str, backend: str, number: int) -> str:
                topic = f"ben {name} {backend} {number}"
                session = bot.state.create_session(owner_user_id=11, stream_id=1, topic=topic,
                                                   created_by_message_id=number, backend=backend, cwd=tmp)
                line = action_line(name, args)[1]
                event = StreamMessageEvent(event_key=f"t:{number}", message_id=number, sender_id=11, stream_id=1,
                                           stream_name="console", topic=topic, content=line)
                return " ".join(getattr(action, "content", "") for action in bot._command(event, session, "/" + line[len("/bot "):]))

            number = 100
            for name in sorted(MEMBERS_ROWS):
                row = ACTIONS[name]
                for backend in BACKENDS:
                    for args in dict.fromkeys(("" if row.args != "required" else example[name], example.get(name, ""))):
                        number += 1
                        self.assertNotIn("并购谈判", said(name, args, backend, number), (name, args, backend))
            for backend in BACKENDS:
                number += 1
                answer = said("status", "", backend, number)
                self.assertIn("别处的任务", answer, backend)
                self.assertIn("并购谈判", answer, backend)

    def test_a_typed_line_is_read_as_the_bot_reads_it(self) -> None:
        self.assertEqual(actions.PREFIXES, tuple("/" + word for word in native_slash.RESERVED_SPELLINGS))
        names = sorted(BOT_COMMANDS)
        texts_tried = ["", " ", "你好", "/", "//", "/ stop", "/bot", "/bot ", "/botx stop", "/bot nosuch", "/bot\tbot stop",
                       "/zcb", "/zcb ", "/zcbx stop", "/zcb nosuch", "/zcb\tzcb stop", "/zcb for\u212a 支线",
                       "/nosuch", "/clear", "/cost", "/srv/work/x.py 看看", "说 /restart", "> /restart",
                       "/for\u212a 支线", "/\u212aeepalive on", "/bot for\u212a 支线", "/bot \u212aeepalive on",
                       "/\uff53top", "/bot \uff53top", "/ZC\u212a stop"]
        for name in names:
            texts_tried += [f"/{name}", f"/{name.upper()} x", f"/{name.capitalize()}\ny", f"  /{name}  x  y ", f"/bot {name}",
                            f"/BOT  {name.upper()} x", f"/bot\n{name}", f" /Bot\t{name} x\n", f"/bot /{name}", f"/{name}x",
                            f"/zcb {name}", f"/ZCB  {name.upper()} x", f"/zcb\n{name}", f" /Zcb\t{name} x\n", f"/zcb /{name}",
                            f"/{name}-x", f"/{name}.md", f"/{name}/x", f"/x{name}", f"/{name}:x",
                            f"/bot {name}x", f"/{name}\u200b", f"/bot\u200b {name}", f"/{name}\u3000x", f"/bot\u3000{name}"]
        with tempfile.TemporaryDirectory() as tmp:
            bot = self.bot(Path(tmp), WAND_NATIVE_SLASH="1")
            self.assertTrue(bot.settings.native_slash)
            for text in texts_tried:
                stored = text.rstrip()
                read = stored.strip()
                what, line = bot._slash(read) if read.startswith("/") else (ingress.PLAIN_TEXT, read)
                word = line.split(None, 1)[0].lower() if line.split() else ""
                the_bots = what == ingress.BOT_COMMAND and word[1:] in BOT_COMMANDS and word.startswith("/")
                needs = actions.typed_needs(text)
                first = read.split(None, 2)[0].lower() if read.startswith("/") else ""
                without = first[1:] if first[1:] in BOT_COMMANDS else ""
                if the_bots:
                    row = ACTIONS.get(word[1:])
                    self.assertEqual(needs, (True, False) if row is None else (row.owner, row.fresh), repr(text))
                    self.assertIn(without, ("", word[1:]), repr(text))
                elif without:
                    row = ACTIONS.get(without)
                    self.assertEqual(needs, (True, False) if row is None else (row.owner, row.fresh), ascii(text))
                elif what != ingress.BOT_COMMAND:
                    self.assertEqual(needs, (False, False), repr(text))
                else:
                    row = ACTIONS.get(word.lstrip("/"))
                    self.assertEqual(needs, (True, False) if row is None else (row.owner, row.fresh), repr(text))

    def test_the_directory_of_a_new_line_reaches_resolve_workspace_whole(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for name in ("proj", "我的 项目 (v2)", "a  b", "x'y\"z", "a;b&c|d$e"):
                directory = root / name
                directory.mkdir()
                cwd, line = new_line("claude", str(directory), [str(root)])
                parts = self.parts(line)
                self.assertEqual(parts[:2], ["/new", "claude"], line)
                self.assertEqual(resolve_workspace((root,), parts[2]), directory, line)
                self.assertEqual(cwd, str(directory))

    def test_the_patterns_are_the_bots(self) -> None:
        parts = self.parts(attach_line("claude", SESSION.upper()))
        self.assertEqual(parts[:2], ["/attach", "claude"])
        self.assertTrue(SESSION_ID_PATTERN.match(parts[2]))
        for model in ("opus-5.5", "gpt-6.1-codex", "gemini-4-carbon", "a", "x" * 64, "opus[1m]"):
            self.assertEqual(self.parts(model_line(model)), ["/model", model])
            self.assertTrue(MODEL_PATTERN.match(model), model)
        for sample in ("opus 5", "-x", "x" * 65, ""):
            self.assertFalse(MODEL_PATTERN.match(sample))
            with self.assertRaises(Refused):
                model_line(sample)


if __name__ == "__main__":
    unittest.main()
