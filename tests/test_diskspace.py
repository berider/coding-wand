import errno
import sqlite3
import unittest
from unittest import mock

from coding_wand import diskspace
from coding_wand.executor import _footer_parts


class DiskSpaceTests(unittest.TestCase):
    def test_nothing_is_checked_without_a_watch_path(self) -> None:
        self.assertIsNone(diskspace.WATCH_PATH)
        self.assertIsNone(diskspace.free_bytes())
        self.assertIsNone(diskspace.warning())
        self.assertIsNone(diskspace.status_line())
        self.assertNotIn("磁盘", " ".join(_footer_parts(model="m")))

    def test_warning_only_when_nearly_full(self) -> None:
        with mock.patch.object(diskspace, "free_bytes", return_value=1 * 1024 ** 3):
            self.assertEqual(diskspace.warning(), "磁盘剩 1.0 GB")
            self.assertEqual(diskspace.status_line(), "⚠️ 磁盘：剩 1.0 GB")
            self.assertIn("⚠️ 磁盘剩 1.0 GB", _footer_parts(model="m", account="a"))
            self.assertEqual(diskspace.full_notice(), "⚠️ 磁盘满了（剩 1.0 GB），我收不进消息、开不了任务；清出空间后自动恢复。")
        with mock.patch.object(diskspace, "free_bytes", return_value=10 * 1024 ** 3):
            self.assertIsNone(diskspace.warning())
            self.assertEqual(diskspace.status_line(), "磁盘：剩 10.0 GB")
            self.assertNotIn("磁盘", " ".join(_footer_parts(model="m")))
            self.assertEqual(diskspace.recovered_notice(), "✅ 磁盘有空间了（剩 10.0 GB），恢复正常。")

    def test_which_errors_mean_the_disk_is_full(self) -> None:
        self.assertTrue(diskspace.is_disk_full(sqlite3.OperationalError("database or disk is full")))
        self.assertTrue(diskspace.is_disk_full(OSError(errno.ENOSPC, "No space left on device")))
        self.assertFalse(diskspace.is_disk_full(sqlite3.OperationalError("database is locked")))
        self.assertFalse(diskspace.is_disk_full(OSError(errno.EACCES, "denied")))
        self.assertFalse(diskspace.is_disk_full(RuntimeError("x")))


if __name__ == "__main__":
    unittest.main()
