import json
import tempfile
import unittest
from pathlib import Path

from coding_wand import pending_restart


class MarkerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def test_arm_read_clear_round_trip(self) -> None:
        self.assertIsNone(pending_restart.read(self.root))
        self.assertFalse(pending_restart.clear(self.root))
        pending_restart.arm(self.root, reason="改了 src", stream_id=4, topic="话题")
        marker = pending_restart.read(self.root)
        assert marker is not None
        self.assertEqual((marker["reason"], marker["stream_id"], marker["topic"]),
                         ("改了 src", 4, "话题"))
        self.assertIsInstance(marker["armed_at"], float)
        self.assertTrue(pending_restart.clear(self.root))
        self.assertIsNone(pending_restart.read(self.root))

    def test_arming_twice_keeps_the_latest_reason(self) -> None:
        pending_restart.arm(self.root, reason="第一次")
        pending_restart.arm(self.root, reason="第二次")
        marker = pending_restart.read(self.root)
        assert marker is not None
        self.assertEqual(marker["reason"], "第二次")

    def test_a_damaged_marker_reads_as_none_and_leaves_no_debris(self) -> None:
        pending_restart.path_for(self.root).write_text("{not json", encoding="utf-8")
        self.assertIsNone(pending_restart.read(self.root))
        pending_restart.path_for(self.root).write_text(json.dumps([1, 2]), encoding="utf-8")
        self.assertIsNone(pending_restart.read(self.root))

    def test_arming_leaves_no_partial_files_behind(self) -> None:
        pending_restart.arm(self.root, reason="x")
        self.assertEqual([p.name for p in self.root.iterdir()], [pending_restart.FILENAME])

    def test_the_directory_is_created_if_it_is_not_there_yet(self) -> None:
        nested = self.root / "state" / "deeper"
        pending_restart.arm(nested, reason="x")
        self.assertIsNotNone(pending_restart.read(nested))


if __name__ == "__main__":
    unittest.main()
