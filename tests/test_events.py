from __future__ import annotations

import unittest

from coding_wand.events import (
    EventDecodeError,
    MessageUpdateEvent,
    StreamMessageEvent,
    ServerEventDecoder,
)


class ServerEventDecoderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.decoder = ServerEventDecoder("queue-abc")

    @staticmethod
    def message_event(**overrides: object) -> dict:
        message = {
            "id": 41,
            "type": "stream",
            "sender_id": 8,
            "stream_id": 4,
            "display_recipient": "project-private",
            "subject": "Task one",
            "content": "please `work`",
        }
        message.update(overrides)
        return {"id": 7, "type": "message", "message": message}

    def test_decodes_stream_message_and_builds_policy_scope(self) -> None:
        decoded = self.decoder.decode(self.message_event())

        self.assertIsInstance(decoded, StreamMessageEvent)
        self.assertEqual(decoded.event_key, "queue-abc:7")
        self.assertEqual(decoded.topic, "Task one")
        self.assertEqual(decoded.content, "please `work`")
        scope = decoded.policy_scope(
            private_stream_ids=frozenset({4}),
            bot_user_ids=frozenset({9}),
        )
        self.assertTrue(scope.is_private_stream)
        self.assertFalse(scope.sender_is_bot)

    def test_bot_and_unverified_stream_are_reflected_in_scope(self) -> None:
        decoded = self.decoder.decode(self.message_event(sender_id=9))
        scope = decoded.policy_scope(
            private_stream_ids=frozenset(),
            bot_user_ids=frozenset({9}),
        )

        self.assertFalse(scope.is_private_stream)
        self.assertTrue(scope.sender_is_bot)

    def test_the_first_event_of_a_fresh_queue_has_id_zero_and_decodes(self) -> None:
        event = self.message_event()
        event["id"] = 0
        decoded = self.decoder.decode(event)
        self.assertIsNotNone(decoded)
        self.assertEqual(decoded.event_key, f"{self.decoder.queue_id}:0")
        with self.assertRaises(EventDecodeError):
            self.decoder.decode({**event, "id": -1})

    def test_direct_message_and_unsubscribed_events_are_ignored(self) -> None:
        direct = self.message_event(type="private")
        self.assertIsNone(self.decoder.decode(direct))
        self.assertIsNone(self.decoder.decode({"id": 8, "type": "heartbeat"}))

    def test_missing_typed_message_fields_fail_closed(self) -> None:
        for field, value in (
            ("sender_id", "8"),
            ("stream_id", None),
            ("subject", None),
        ):
            with self.subTest(field=field), self.assertRaises(EventDecodeError):
                self.decoder.decode(self.message_event(**{field: value}))

    def test_empty_general_chat_topic_decodes_instead_of_failing(self) -> None:
        decoded = self.decoder.decode(self.message_event(subject=""))

        self.assertIsInstance(decoded, StreamMessageEvent)
        self.assertEqual(decoded.topic, "")

    def test_server_side_rerender_update_is_ignored(self) -> None:
        decoded = self.decoder.decode(
            {
                "id": 11,
                "type": "update_message",
                "user_id": None,
                "message_id": 41,
                "message_ids": [41],
                "content": "[img.png](/user_uploads/2/ab/img.png)",
                "rendered_content": "<p>...</p>",
                "rendering_only": True,
            }
        )

        self.assertIsNone(decoded)

    def test_decodes_topic_move_and_deduplicates_message_ids(self) -> None:
        decoded = self.decoder.decode(
            {
                "id": 9,
                "type": "update_message",
                "user_id": 8,
                "message_ids": [41, 42, 41],
                "stream_id": 4,
                "new_stream_id": 5,
                "subject": "Moved task",
            }
        )

        self.assertIsInstance(decoded, MessageUpdateEvent)
        self.assertEqual(decoded.event_key, "queue-abc:9")
        self.assertEqual(decoded.message_ids, (41, 42))
        self.assertEqual(decoded.original_stream_id, 4)
        self.assertEqual(decoded.new_stream_id, 5)
        self.assertEqual(decoded.topic, "Moved task")
        self.assertTrue(decoded.changes_topic_route)

    def test_content_only_update_does_not_change_topic_route(self) -> None:
        decoded = self.decoder.decode(
            {
                "id": 10,
                "type": "update_message",
                "user_id": 8,
                "stream_id": 4,
                "stream_name": "project-private",
                "message_id": 41,
                "content": "<p>edited</p>",
            }
        )

        self.assertIsInstance(decoded, MessageUpdateEvent)
        self.assertFalse(decoded.changes_topic_route)


if __name__ == "__main__":
    unittest.main()
