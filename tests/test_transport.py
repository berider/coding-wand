from __future__ import annotations

import json
import tempfile
import unittest
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from coding_wand.transport_server import (
    KNOWN_LANGUAGES,
    QueueExpired,
    ServerApiError,
    ServerTransport,
    lift_fences,
    plain_fences,
    split_message,
)


def ok(**fields: object) -> dict:
    return {"result": "success", "msg": "", **fields}


class FakeApi:

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.responses: dict[str, deque] = defaultdict(deque)
        self.next_message_id = 500

    def queue(self, method: str, *responses: dict) -> None:
        self.responses[method].extend(responses)

    def _answer(self, method: str, request: dict, default: dict) -> dict:
        self.calls.append((method, request))
        pending = self.responses[method]
        return pending.popleft() if pending else default

    def register(self, event_types=None, narrow=None, **kwargs):
        request = {"event_types": event_types, "narrow": narrow, **kwargs}
        return self._answer(
            "register",
            request,
            ok(
                queue_id="q1",
                last_event_id=-1,
                event_queue_longpoll_timeout_seconds=90,
                max_message_length=10000,
                max_topic_length=60,
            ),
        )

    def get_events(self, **request):
        return self._answer("get_events", request, ok(events=[]))

    def deregister(self, queue_id, timeout=None):
        return self._answer("deregister", {"queue_id": queue_id}, ok())

    def get_messages(self, message_filters):
        return self._answer("get_messages", dict(message_filters), ok(messages=[], found_newest=True))

    def send_message(self, message_data):
        self.next_message_id += 1
        return self._answer("send_message", dict(message_data), ok(id=self.next_message_id))

    def send_once(self, message_data):
        return self.send_message(message_data)

    def update_message(self, message_data):
        return self._answer("update_message", dict(message_data), ok())

    def upload_file(self, file):
        return self._answer(
            "upload_file", {"name": Path(file.name).name}, ok(url="/user_uploads/1/ab/x.txt", filename="x.txt")
        )

    def add_reaction(self, reaction_data):
        return self._answer("add_reaction", dict(reaction_data), ok())

    def remove_reaction(self, reaction_data):
        return self._answer("remove_reaction", dict(reaction_data), ok())

    def reactions(self) -> list[str]:
        out = []
        for name, request in self.calls:
            if name == "add_reaction":
                out.append(f"+{request['emoji_name']}:{request['message_id']}")
            elif name == "remove_reaction":
                out.append(f"-{request['emoji_name']}:{request['message_id']}")
        return out

    def get_profile(self, request=None):
        return self._answer("get_profile", {}, ok(user_id=9, full_name="Coding Bot", is_bot=True))

    def get_subscriptions(self, request=None):
        return self._answer(
            "get_subscriptions",
            {},
            ok(
                subscriptions=[
                    {"stream_id": 4, "name": "project-private", "invite_only": True},
                    {"stream_id": 1, "name": "general", "invite_only": False},
                ]
            ),
        )

    def get_stream_topics(self, stream_id):
        return self._answer("get_stream_topics", {"stream_id": stream_id}, ok(topics=[]))

    def calls_to(self, method: str) -> list[dict]:
        return [request for name, request in self.calls if name == method]


class SplitMessageTests(unittest.TestCase):
    def test_short_content_is_untouched(self) -> None:
        self.assertEqual(split_message("hello", 100), ["hello"])

    def test_splits_on_line_boundaries_within_limit(self) -> None:
        lines = [f"line {i:03d}" for i in range(40)]
        chunks = split_message("\n".join(lines), 100)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 100)
        self.assertEqual("\n".join(chunks).split("\n"), lines)

    def test_open_fence_is_closed_and_reopened(self) -> None:
        body = "\n".join(f"print({i})" for i in range(30))
        content = f"before\n```python\n{body}\n```\nafter"
        chunks = split_message(content, 120)
        self.assertGreater(len(chunks), 2)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 120)
            self.assertEqual(chunk.count("```") % 2, 0, chunk)
        self.assertTrue(chunks[0].startswith("before\n```python\n"))
        self.assertTrue(chunks[0].endswith("\n```"))
        self.assertTrue(chunks[1].startswith("```python\n"))
        self.assertTrue(chunks[-1].endswith("\n```\nafter"))

    def test_a_cut_table_gets_its_header_again(self) -> None:
        rows = [f"| {i:02d} | 值{i:02d} |" for i in range(20)]
        content = "表：\n| 序号 | 值 |\n|---|---|\n" + "\n".join(rows) + "\n\n之后"
        chunks = split_message(content, 120)
        self.assertGreater(len(chunks), 2)
        for chunk in chunks[1:]:
            if chunk.lstrip().startswith("| "):
                self.assertTrue(chunk.startswith("| 序号 | 值 |\n|---|---|\n"), chunk)
        body = [line for chunk in chunks for line in chunk.split("\n") if line not in ("| 序号 | 值 |", "|---|---|")]
        self.assertEqual(body, ["表："] + rows + ["", "之后"])
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 120)

    def test_a_header_row_is_not_left_behind_its_delimiter(self) -> None:
        content = "x" * 90 + "\n| a | b |\n|---|---|\n| 1 | 2 |"
        self.assertEqual(split_message(content, 110), ["x" * 90, "| a | b |\n|---|---|\n| 1 | 2 |"])

    def test_pipes_in_code_are_not_a_table(self) -> None:
        body = "\n".join(["| a | b |", "|---|---|"] + [f"| {i} | {i} |" for i in range(20)])
        chunks = split_message(f"```\n{body}\n```", 80)
        self.assertTrue(all(chunk.startswith("```") for chunk in chunks))
        self.assertEqual(sum(chunk.count("| a | b |") for chunk in chunks), 1)

    def test_oversized_single_line_is_hard_split(self) -> None:
        chunks = split_message("x" * 250, 100)
        self.assertEqual([len(c) for c in chunks], [96, 96, 58])
        self.assertEqual("".join(chunks), "x" * 250)

    def test_a_long_line_in_a_code_block_leaves_room_for_the_fences(self) -> None:
        line = "".join(chr(ord("a") + i % 26) for i in range(20_000))
        chunks = split_message(f"```python\n{line}\n```", 10_000)
        self.assertTrue(all(len(chunk) <= 10_000 for chunk in chunks), [len(chunk) for chunk in chunks])
        for chunk in chunks:
            self.assertTrue(chunk.startswith("```python\n") and chunk.endswith("\n```"), chunk[:20])
        self.assertEqual("".join(chunk[len("```python\n"):-len("\n```")] for chunk in chunks), line)
        near = "y" * 95
        chunks = split_message(f"```\n{'z' * 90}\n{near}\n```", 100)
        self.assertTrue(all(len(chunk) <= 100 for chunk in chunks), [len(chunk) for chunk in chunks])
        self.assertEqual("".join(chunk[len("```\n"):-len("\n```")] for chunk in chunks[1:]), near)
        table = "| a | b |\n|---|---|\n| " + "w" * 150 + " |"
        chunks = split_message("x" * 50 + "\n" + table, 100)
        self.assertTrue(all(len(chunk) <= 100 for chunk in chunks), [len(chunk) for chunk in chunks])

    def test_a_chunk_closes_the_fences_server_sees_and_only_those(self) -> None:
        def walk(text: str) -> tuple[list[str], str | None]:
            body, run = [], None
            for line in text.split("\n"):
                found = line.strip()[: len(line.strip()) - len(line.strip().lstrip("`~"))]
                if run is None and len(found) >= 3 and len(set(found)) == 1 and "`" not in line.strip()[len(found):]:
                    run = found
                elif run is not None and line.strip() == found and found[:1] == run[0] and len(found) >= len(run):
                    run = None
                else:
                    body.append(line)
            return body, run

        def check(content: str, limit: int) -> list[str]:
            chunks = split_message(content, limit)
            self.assertTrue(all(len(chunk) <= limit for chunk in chunks), [len(chunk) for chunk in chunks])
            for chunk in chunks:
                self.assertIsNone(walk(chunk)[1], chunk)
            self.assertEqual([line for chunk in chunks for line in walk(chunk)[0]], walk(content)[0])
            return chunks

        lines = "\n".join(f"第 {i} 行文字" for i in range(30))
        code = "\n".join(f"y{i} = {i}" for i in range(20))
        chunks = check(f"```foo``` 是行内代码\n{lines}\n```python\n{code}\n```\n之后", 120)
        self.assertEqual(sum(chunk.count("```foo```") for chunk in chunks), 1)
        self.assertEqual(check("```python\n" + "z" * 104 + "\n```\nafter", 120), ["```python\n" + "z" * 104 + "\n```", "after"])
        chunks = check("````markdown\n" + "\n".join(["```python", "print(1)", "```"] * 6) + "\n````\nafter", 60)
        self.assertTrue(all(chunk.startswith("````markdown\n") for chunk in chunks), chunks)


class PlainFencesTests(unittest.TestCase):
    KNOWN = frozenset({"bash", "python", "text"})

    def test_an_unknown_language_becomes_text(self) -> None:
        content = "改 .env：\n\n```dotenv\nKEY=1\n```\n\n```bash\nls\n```\n~~~ Mermaid\ngraph\n~~~"
        self.assertEqual(plain_fences(content, self.KNOWN),
                         "改 .env：\n\n```text\nKEY=1\n```\n\n```bash\nls\n```\n~~~ text\ngraph\n~~~")

    def test_what_is_left_as_written(self) -> None:
        content = (
            "```spoiler 答案\n内容\n```\n```quote\n引文\n```\n```math\nx^2\n```\n"
            "```sudo systemctl restart x```\n"
            "````\n```dotenv\n````\n"
            "```python title\nprint(1)\n```"
        )
        self.assertEqual(plain_fences(content, self.KNOWN), content)
        self.assertEqual(plain_fences("```dotenv\nA\n```", None), "```dotenv\nA\n```")

    def test_the_real_table_knows_the_common_ones(self) -> None:
        from coding_wand.transport_server import KNOWN_LANGUAGES
        if KNOWN_LANGUAGES is None:
            self.skipTest("pygments not installed")
        self.assertTrue({"bash", "json", "python", "powershell", "text", "yaml"} <= KNOWN_LANGUAGES)
        self.assertNotIn("dotenv", KNOWN_LANGUAGES)


class LiftFencesTests(unittest.TestCase):
    def test_a_fence_under_a_list_item_moves_to_column_zero_with_its_body(self) -> None:
        text = "1. 第一步：\n   ```bash\n   ls -la\n   cd /tmp\n   ```\n2. 第二步"
        self.assertEqual(
            lift_fences(text), "1. 第一步：\n```bash\nls -la\ncd /tmp\n```\n2. 第二步"
        )

    def test_body_indentation_deeper_than_the_fence_is_kept(self) -> None:
        text = "- 步骤\n  ```python\n  def f():\n      return 1\n  ```"
        self.assertEqual(lift_fences(text), "- 步骤\n```python\ndef f():\n    return 1\n```")

    def test_top_level_fences_and_their_contents_are_untouched(self) -> None:
        text = "前\n````md\n   ```\n   inner\n   ```\n````\n后\n~~~\n  x\n~~~"
        self.assertEqual(lift_fences(text), text)

    def test_a_body_line_shallower_than_the_fence_is_left_alone(self) -> None:
        text = "- a\n  ```\n  ok\nodd\n  ```"
        self.assertEqual(lift_fences(text), "- a\n```\nok\nodd\n```")

    def test_send_text_lifts_before_splitting(self) -> None:
        api = FakeApi()
        transport = ServerTransport(api, sleep=lambda s: None)
        transport.send_text(stream_id=4, topic="t", content="1. x\n   ```\n   y\n   ```")
        sent = api.calls_to("send_message")[-1]["content"]
        self.assertEqual(sent, "1. x\n```\ny\n```")


class ServerTransportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.api = FakeApi()
        self.sleeps: list[float] = []
        self.transport = ServerTransport(self.api, sleep=self.sleeps.append, max_rate_limit_retries=2)

    def test_rate_limit_is_retried_after_server_delay_then_gives_up(self) -> None:
        limited = {"result": "error", "code": "RATE_LIMIT_HIT", "retry-after": 2.5, "msg": "slow down"}
        self.api.queue("send_message", limited, ok(id=7))
        self.assertEqual(self.transport.send(stream_id=4, topic="t", content="hi"), 7)
        self.assertEqual(self.sleeps, [2.5])

        self.api.queue("send_message", limited, limited, limited)
        with self.assertRaises(ServerApiError) as raised:
            self.transport.send(stream_id=4, topic="t", content="hi")
        self.assertEqual(raised.exception.code, "RATE_LIMIT_HIT")
        self.assertEqual(len(self.sleeps), 3)

    def test_expired_queue_raises_specific_error(self) -> None:
        self.api.queue(
            "get_events",
            {"result": "error", "code": "BAD_EVENT_QUEUE_ID", "msg": "Bad event queue ID: q1"},
        )
        with self.assertRaises(QueueExpired):
            self.transport.poll("q1", 5)
        self.assertEqual(self.api.calls_to("get_events")[0], {"queue_id": "q1", "last_event_id": 5, "dont_block": False})

    def test_register_declares_raw_markdown_and_empty_topics(self) -> None:
        self.api.queue(
            "register",
            ok(queue_id="q9", last_event_id=3, event_queue_longpoll_timeout_seconds=75, max_message_length=5000, max_topic_length=50),
        )
        registration = self.transport.register_queue()
        request = self.api.calls_to("register")[0]
        self.assertEqual(request["event_types"], ["message", "update_message"])
        self.assertIs(request["apply_markdown"], False)
        self.assertIs(request["client_capabilities"]["empty_topic_name"], True)
        self.assertEqual(request["idle_queue_timeout"], 3600)
        self.assertEqual(registration.queue_id, "q9")
        self.assertEqual(registration.last_event_id, 3)
        self.assertEqual(registration.longpoll_timeout, 75)
        self.assertEqual(self.transport.max_message_length, 5000)
        self.assertEqual(self.transport.max_topic_length, 50)

    def test_the_organisations_edit_limit_is_read_from_the_realm(self) -> None:
        from coding_wand.transport_server import edit_limit_note, edit_limit_of, edit_limit_passed
        self.assertEqual(edit_limit_of({"realm_message_content_edit_limit_seconds": 600}), 600)
        self.assertIsNone(edit_limit_of({"realm_message_content_edit_limit_seconds": None}))
        self.assertIsNone(edit_limit_of({"realm_message_content_edit_limit_seconds": 0}))
        self.assertEqual(edit_limit_of({"realm_allow_message_editing": False,
                                        "realm_message_content_edit_limit_seconds": None}), 0)
        self.assertIsNone(edit_limit_of({}))
        self.assertIn("for 10 minutes only: a card older than that cannot be updated", edit_limit_note(600))
        self.assertIn("does not allow editing messages", edit_limit_note(0))
        self.assertIn("Organization permissions", edit_limit_note(0))
        refused = ServerApiError("BAD_REQUEST", "any wording, any language")
        self.assertTrue(edit_limit_passed(refused, 590.0, 600))
        self.assertFalse(edit_limit_passed(refused, 120.0, 600))
        self.assertFalse(edit_limit_passed(refused, 900.0, None))
        self.assertFalse(edit_limit_passed(ServerApiError("RATE_LIMIT_HIT", "slow"), 900.0, 600))
        self.api.queue("register", ok(queue_id="q2", last_event_id=1, realm_message_content_edit_limit_seconds=600))
        self.transport.register_queue()
        self.assertEqual(self.transport.edit_limit, 600)
        self.api.queue("register", ok(queue_id="q3", last_event_id=1, realm_message_content_edit_limit_seconds=None))
        self.assertIsNone(self.transport.read_edit_limit())
        request = self.api.calls_to("register")[-1]
        self.assertEqual((request["event_types"], request["fetch_event_types"]), (["realm"], ["realm"]))
        self.assertEqual(self.api.calls_to("deregister")[-1], {"queue_id": "q3"})

    def test_listen_says_the_edit_limit_once_and_reads_a_failure_as_no_news(self) -> None:
        from coding_wand import __main__ as main_module
        self.api.queue("register", ok(queue_id="q4", last_event_id=1, realm_message_content_edit_limit_seconds=600))
        with self.assertLogs("coding_wand", "INFO") as logged:
            main_module.note_edit_limit(self.transport)
        self.assertEqual([record.levelname for record in logged.records], ["WARNING"])
        self.assertIn("progress goes on in a new card", logged.output[0])
        self.api.queue("register", {"result": "error", "code": "BAD_REQUEST", "msg": "nope"})
        with self.assertLogs("coding_wand", "INFO") as logged:
            main_module.note_edit_limit(self.transport)
        self.assertEqual([record.levelname for record in logged.records], ["INFO"])

    def test_messages_after_paginates_per_channel_until_newest(self) -> None:
        self.api.queue(
            "get_messages",
            ok(messages=[{"id": 101}, {"id": 102}], found_newest=False),
            ok(messages=[{"id": 103}], found_newest=True),
        )
        ids = [m["id"] for m in self.transport.messages_after(stream_ids={4}, anchor=100, batch_size=2)]
        self.assertEqual(ids, [101, 102, 103])
        requests = self.api.calls_to("get_messages")
        self.assertEqual(requests[0]["anchor"], 100)
        self.assertEqual(requests[1]["anchor"], 102)
        self.assertIs(requests[0]["include_anchor"], False)
        self.assertEqual(requests[0]["narrow"], [{"operator": "channel", "operand": 4}])
        self.assertIs(requests[0]["apply_markdown"], False)

    def test_a_channels_topics_and_one_topics_messages_for_the_boards(self) -> None:
        self.api.queue("get_stream_topics", ok(topics=[{"name": "接口", "max_id": 12}, {"name": "空的", "max_id": 0, "id": 31}, {"name": "", "max_id": 5}]))
        self.assertEqual(self.transport.topics(2), [("接口", 12, None), ("空的", 0, 31)])
        self.assertEqual(self.api.calls_to("get_stream_topics"), [{"stream_id": 2}])
        narrow = [{"operator": "channel", "operand": 2}, {"operator": "topic", "operand": "接口"}]
        self.api.queue("get_messages", ok(messages=[{"id": 11}, {"id": 12}], found_oldest=False, found_newest=True),
                       ok(messages=[{"id": 12}], found_oldest=False, found_newest=True), ok(messages=[], found_newest=False))
        self.assertEqual(self.transport.topic_messages(stream_id=2, topic="接口", limit=2), ([{"id": 11}, {"id": 12}], True))
        self.assertEqual(self.transport.topic_messages(stream_id=2, topic="接口", after=11, limit=50), ([{"id": 12}], False))
        self.assertEqual(self.transport.topic_messages(stream_id=2, topic="接口", after=0, limit=50), ([], True))
        newest, after, start = self.api.calls_to("get_messages")
        self.assertEqual((newest["anchor"], newest["num_before"], newest["num_after"], newest["narrow"]), ("newest", 2, 0, narrow))
        self.assertEqual((after["anchor"], after["include_anchor"], after["num_before"], after["num_after"]), (11, False, 0, 50))
        self.assertEqual((start["anchor"], start["include_anchor"]), (0, False))
        self.assertIs(newest["apply_markdown"], False)

    def test_send_uses_integer_channel_id_and_chunks_long_text(self) -> None:
        self.transport.max_message_length = 50
        ids = self.transport.send_text(stream_id=4, topic="Task", content="\n".join(["a" * 20] * 5))
        self.assertEqual(len(ids), 3)
        for request in self.api.calls_to("send_message"):
            self.assertEqual(request["type"], "stream")
            self.assertEqual(request["to"], 4)
            self.assertEqual(request["topic"], "Task")
            self.assertLessEqual(len(request["content"]), 50)

    def test_a_turns_files_go_with_the_last_part_and_only_when_there_are_any(self) -> None:
        self.transport.max_message_length = 50
        files = [{"name": "总表.png", "path": "/work/总表.png"}]
        self.transport.send_or_attach(stream_id=4, topic="Task", content="\n".join(["a" * 20] * 5), files=files)
        self.transport.send_or_attach(stream_id=4, topic="Task", content="b")
        sent = self.api.calls_to("send_message")
        self.assertEqual(["files" in request for request in sent], [False, False, True, False])
        self.assertEqual(json.loads(sent[2]["files"]), files)

    def test_a_single_post_and_an_edit_get_the_same_markdown_fixes_as_send_text(self) -> None:
        text = "1. 配置：\n   ```dotenv\n   A=1\n   ```"
        self.transport.send(stream_id=4, topic="Task", content=text)
        self.transport.edit(message_id=12, content=text)
        self.transport.send_text(stream_id=4, topic="Task", content=text)
        sent = [request["content"] for request in self.api.calls_to("send_message")]
        edited = self.api.calls_to("update_message")[0]["content"]
        self.assertEqual(sent[0], sent[1])
        self.assertEqual(edited, sent[0])
        self.assertIn("\n```", sent[0])
        if KNOWN_LANGUAGES is not None:
            self.assertNotIn("dotenv", sent[0])

    def test_edit_truncates_defensively(self) -> None:
        self.transport.max_message_length = 40
        self.transport.edit(message_id=12, content="y" * 100)
        request = self.api.calls_to("update_message")[0]
        self.assertEqual(request["message_id"], 12)
        self.assertLessEqual(len(request["content"]), 40)
        self.assertTrue(request["content"].endswith("（已截断）"))

    def test_identity_private_channels_and_upload(self) -> None:
        identity = self.transport.identity()
        self.assertEqual((identity.user_id, identity.is_bot), (9, True))
        self.assertEqual(self.transport.private_stream_ids(), frozenset({4}))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "x.txt"
            path.write_text("data")
            self.assertEqual(self.transport.upload(path), ("/user_uploads/1/ab/x.txt", "x.txt"))

    def test_an_upload_tried_again_after_the_rate_limit_sends_the_whole_file(self) -> None:
        read: list[bytes] = []
        answer = self.api.upload_file

        def upload_file(file):
            read.append(file.read())
            if len(read) % 2:
                return {"result": "error", "code": "RATE_LIMIT_HIT", "retry-after": 1, "msg": "slow down"}
            return answer(file)

        self.api.upload_file = upload_file
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "x.txt"
            path.write_text("data")
            self.assertEqual(self.transport.upload(path), ("/user_uploads/1/ab/x.txt", "x.txt"))
        self.transport.upload_text("message.md", "全文")
        self.assertEqual(read, [b"data", b"data", "全文".encode(), "全文".encode()])


if __name__ == "__main__":
    unittest.main()
