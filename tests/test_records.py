
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from coding_wand import records
from coding_wand.records import find_agy_transcript, list_agy_conversations


def brain_dir(home: Path, conversation_id: str, *names: str, text: str = "{}\n") -> Path:
    logs = home / "brain" / conversation_id / ".system_generated" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    for name in names:
        (logs / name).write_text(text, encoding="utf-8")
    return logs


class AgyRecordTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.addCleanup(records.forget)
        self.home = Path(self.temporary.name)

    def test_find_prefers_the_full_transcript_and_falls_back_to_the_compact_one(self) -> None:
        both = brain_dir(self.home, "11111111-1111-4111-8111-111111111111", "transcript_full.jsonl", "transcript.jsonl")
        self.assertEqual(find_agy_transcript(self.home, "11111111-1111-4111-8111-111111111111"), both / "transcript_full.jsonl")
        compact_only = brain_dir(self.home, "22222222-2222-4222-8222-222222222222", "transcript.jsonl")
        self.assertEqual(find_agy_transcript(self.home, "22222222-2222-4222-8222-222222222222"), compact_only / "transcript.jsonl")
        brain_dir(self.home, "33333333-3333-4333-8333-333333333333")
        self.assertIsNone(find_agy_transcript(self.home, "33333333-3333-4333-8333-333333333333"))
        self.assertIsNone(find_agy_transcript(self.home, "44444444-4444-4444-8444-444444444444"))
        self.assertIsNone(find_agy_transcript(self.home / "nowhere", "11111111-1111-4111-8111-111111111111"))

    def test_a_remembered_path_is_dropped_once_the_file_is_gone(self) -> None:
        logs = brain_dir(self.home, "11111111-1111-4111-8111-111111111111", "transcript_full.jsonl")
        self.assertIsNotNone(find_agy_transcript(self.home, "11111111-1111-4111-8111-111111111111"))
        (logs / "transcript_full.jsonl").unlink()
        self.assertIsNone(find_agy_transcript(self.home, "11111111-1111-4111-8111-111111111111"))

    def test_list_is_newest_first_and_skips_directories_without_a_transcript(self) -> None:
        self.assertEqual(list_agy_conversations(self.home), [])
        old = brain_dir(self.home, "aaaaaaaa-0000-4000-8000-000000000001", "transcript_full.jsonl")
        new = brain_dir(self.home, "bbbbbbbb-0000-4000-8000-000000000002", "transcript_full.jsonl")
        brain_dir(self.home, "cccccccc-0000-4000-8000-000000000003")
        (self.home / "brain" / "stray.txt").write_text("", encoding="utf-8")
        os.utime(old / "transcript_full.jsonl", (1_000_000_000, 1_000_000_000))
        os.utime(new / "transcript_full.jsonl", (1_000_000_100, 1_000_000_100))
        self.assertEqual(
            list_agy_conversations(self.home),
            [("bbbbbbbb-0000-4000-8000-000000000002", new / "transcript_full.jsonl"),
             ("aaaaaaaa-0000-4000-8000-000000000001", old / "transcript_full.jsonl")],
        )
        self.assertEqual([cid for cid, _ in list_agy_conversations(self.home, limit=1)], ["bbbbbbbb-0000-4000-8000-000000000002"])


if __name__ == "__main__":
    unittest.main()
