
from __future__ import annotations

import unittest

from coding_wand import boards, tell, workers
from coding_wand.executor import delivery_note, followup_note, unanswered_note


def opening(language: str, *, send: bool = True, offers: bool = True) -> str:
    note = delivery_note(language, send=send)
    return boards.with_offer(workers.with_offer(tell.with_offer(note, language), language), language) if offers else note


OPENING = {
    "D1 final reply accounts for every request": (
        ["逐项交代每个要求", "做完的给结果", "没做完的说卡在哪", "后台任务", "不要只写「见上文」"],
        ["account for every request one by one", "results for what is done", "what blocks what is not",
         "background tasks", "never just 'see above'"]),
    "D2 files by Markdown link to this turn's new files": (
        ["Markdown 链接", "本轮新建文件的路径", "Bot 会上传"],
        ["Markdown", "each file created this turn", "the Bot uploads it"]),
    "D3 what the user must see goes out before the next tool call": (
        ["地址、二维码链接、问题", "调用下一个工具前", "写在思考里用户看不到"],
        ["an address, a QR code link, a question", "before the next tool call", "thinking is never shown"]),
    "D4 one short sentence as text, the rest through agent-say, and why": (
        ["不超过 40 个字的一句话可写成正文", "更长、分段或带 ❓ 的", "`agent-say 文字…`", "`agent-say <<'EOF'`", "算作正文",
         "工具调用前的长正文可能显示不出来"],
        ["one sentence of at most 20 words may be visible text", "anything longer, in paragraphs or with a ❓",
         "`agent-say <text>…`", "`agent-say <<'EOF'`", "counted as text", "long text before a tool call may not be shown"]),
    "D5 a ❓ line for each thing to answer or do": (
        ["每件另起一行、以「❓」开头", "写明做什么、怎么回复"],
        ["its own line beginning with ❓", "saying what to do and how to reply"]),
    "D6 options as a list right under it": (
        ["选项紧接其下、不空行", "每项一行写成 `- 选项`", "短、最多五六个"],
        ["options directly under it, no blank line between", "one per line as `- option`", "short, at most five or six"]),
    "D7 the background in the same message, before the question": (
        ["背景写在同一条正文里、问题之前"], ["what they need to know goes in the same message, before the question"]),
    "D8 raise it when it comes up; progress has no ❓": (
        ["出现就提，别留到最后", "普通进度不加「❓」"], ["Raise it when it comes up, not at the end", "ordinary progress carries no ❓"]),
    "D9 they go into the card": (["「待你处理」卡片"], ["the Bot gathers these into a separate card"]),
    "D10 each mid-task message: a marked reply first": (
        ["中途用户发来的每条消息", "以「答：」开头", "问话就答，吩咐就确认一句", "再接着做"],
        ["each message the user sends mid-task", 'beginning with "Answer:"',
         "answer a question, acknowledge an instruction in one line", "then go on"]),
    "D11 agent-send": (["`agent-send 文件路径…`", "马上单独发出"], ["`agent-send <path>…`", "posts it at once, on its own"]),
    "D12 agent-usage": (["各账号额度", "5 小时、每周窗口", "`agent-usage`"],
                      ["Each account's usage now", "5-hour and weekly windows", "`agent-usage`"]),
    "D13 descriptions in the session's language": (
        ["工具调用里给用户看的说明", "进度说明用中文写"], ["user-facing tool-call descriptions", "progress notes in English"]),
    "D14 agent-tell": (
        ["运行 `agent-tell '会话名' 文字…`", "`agent-tell --list`", "只是提出", "用户同意后才送", "不用等"],
        ["run `agent-tell '<session name>' <text>…`", "`agent-tell --list`", "only proposed", "delivered once the user agrees",
         "do not wait"]),
    "D15 agent-work": (
        ["该花另一个账号的活", "运行 `agent-work start <任务说明文件>`", "`agent-work --help`", "机主指定给 worker 的账号",
         "看不到这段对话", "只靠文件交接", "写报告", "在后台用 `agent-work wait <编号>`", "要这段对话上下文的活仍用 CLI 自己的子 agent"],
        ["Work that should spend the other account", "`agent-work start <brief-file>`", "`agent-work --help`",
         "the account the owner designated for workers", "sees nothing of this conversation", "by files only",
         "writes a report", "`agent-work wait <N>` in the background",
         "Work needing this conversation's context stays with the CLI's own sub-agents"]),
    "D16 agent-board": (
        ["用户让你看留言板", "或往上面发时", "各会话、各机器的 agent", "用 `agent-board`", "`agent-board --help`"],
        ["read a board", "post to one", "agents of all sessions and machines", "when the user asks", "use `agent-board`",
         "`agent-board --help`"]),
}
FOLLOWUP = {
    "F1 a marked reply first, then go on": (
        ["任务中途发来的", "请先", "以「答：」开头", "问话就答，吩咐就确认一句", "再接着做"],
        ["sent while the task runs", "First reply", '"Answer:"', "answer a question, acknowledge an instruction in one line",
         "then go on"]),
}
FOLLOWUP_SEND = {
    "F2 the longer reply through agent-say": (
        ["不超过 40 个字的一句话可写成正文", "`agent-say '答：…'`", "`agent-say <<'EOF'`"],
        ["one sentence of at most 20 words may be visible text", "`agent-say 'Answer: …'`", "`agent-say <<'EOF'`"]),
    "F4 a file asked for goes at once": (["`agent-send 文件路径`", "当场发"], ["`agent-send <path>`", "send it at once"]),
}
FOLLOWUP_MOVES = {
    "F3 the Bot, not the user, moved the running step": (
        ["刚被转到了后台", "Bot 为让你先读这条转的", "不是用户手动转的", "跑完并通知你"],
        ["just moved to the background", "the Bot moved it so you read this now", "not the user",
         "it carries on and you are notified"]),
}
UNANSWERED = {
    "U1 not replied in text: one marked short sentence now": (
        ["你读到了用户刚才的消息", "还没用正文回复", "不超过 40 个字", "以「答：」开头", "再接着做"],
        ["you have read the user's latest message", "not replied in visible text", "at most 20 words", '"Answer:"',
         "then go on"]),
}
UNANSWERED_SEND = {
    "U2 no reply received; what was written was not shown; agent-say now": (
        ["你读到了用户刚才的消息", "Bot 还没收到你的回复", "要是写过，那段正文没有显示出来", "`agent-say '答：…'`",
         "`agent-say <<'EOF'`", "再接着做"],
        ["you have read the user's latest message", "the Bot has no reply", "if you wrote one, it was not shown",
         "`agent-say 'Answer: …'`", "`agent-say <<'EOF'`", "then go on"]),
}


class InstructionTests(unittest.TestCase):
    def check(self, table: dict, note_of) -> None:
        for name, (zh, en) in table.items():
            for language, words in (("zh", zh), ("en", en)):
                note = note_of(language)
                for word in words:
                    with self.subTest(instruction=name, language=language, word=word):
                        self.assertIn(word, note)

    def test_the_opening_note_keeps_every_instruction(self) -> None:
        self.check(OPENING, opening)

    def test_the_opening_note_without_the_commands_keeps_the_rest(self) -> None:
        without = {name: words for name, words in OPENING.items() if name[:3] not in ("D4 ", "D11", "D12", "D14", "D15", "D16")}
        without["D10 each mid-task message: a marked reply first"] = (
            ["中途用户发来的每条消息", "不超过 40 个字", "以「答：」开头", "问话就答，吩咐就确认一句", "再接着做"],
            ["each message the user sends mid-task", "at most 20 words", '"Answer:"',
             "answer a question, acknowledge an instruction in one line", "then go on"])
        self.check(without, lambda language: delivery_note(language))
        for language in ("zh", "en"):
            for command in ("agent-say", "agent-send", "agent-usage", "agent-tell", "agent-work", "agent-board"):
                self.assertNotIn(command, delivery_note(language), (language, command))

    def test_the_follow_up_note_keeps_every_instruction_under_its_condition(self) -> None:
        self.check(FOLLOWUP, lambda language: followup_note(language))
        self.check(FOLLOWUP, lambda language: followup_note(language, send=True, moves=True))
        self.check(FOLLOWUP_SEND, lambda language: followup_note(language, send=True))
        self.check(FOLLOWUP_MOVES, lambda language: followup_note(language, moves=True))
        for language in ("zh", "en"):
            self.assertNotIn("agent-", followup_note(language))
            self.assertNotIn("background", followup_note(language, send=True))
            self.assertNotIn("后台", followup_note(language, send=True))

    def test_the_reminder_keeps_every_instruction(self) -> None:
        self.check(UNANSWERED, lambda language: unanswered_note(language))
        self.check(UNANSWERED_SEND, lambda language: unanswered_note(language, send=True))


SIZES = {
    ("opening, every command", "zh"): (lambda: opening("zh"), 880),
    ("opening, every command", "en"): (lambda: opening("en"), 2240),
    ("opening, commands only", "zh"): (lambda: opening("zh", offers=False), 550),
    ("opening, no commands", "zh"): (lambda: delivery_note("zh"), 400),
    ("follow-up, Claude with commands", "zh"): (lambda: followup_note("zh", send=True, moves=True), 230),
    ("follow-up, Claude with commands", "en"): (lambda: followup_note("en", send=True, moves=True), 610),
    ("follow-up, commands", "zh"): (lambda: followup_note("zh", send=True), 170),
    ("reminder, commands", "zh"): (lambda: unanswered_note("zh", send=True), 130),
}


class SizeTests(unittest.TestCase):
    def test_the_notes_stay_short(self) -> None:
        for (name, language), (note_of, ceiling) in SIZES.items():
            with self.subTest(note=name, language=language):
                self.assertLessEqual(len(note_of().strip()), ceiling)

    def test_each_note_is_one_line_in_its_parenthesis(self) -> None:
        for language, start in (("zh", "（Bot 附注，不是用户写的："), ("en", "(Note from the Bot, not written by the user:")):
            for note in (opening(language), delivery_note(language), followup_note(language, send=True, moves=True),
                         followup_note(language), unanswered_note(language), unanswered_note(language, send=True)):
                self.assertTrue(note.strip().startswith(start), note[:40])
                self.assertNotIn("\n", note.strip())


if __name__ == "__main__":
    unittest.main()
