from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from coding_wand.accounts import (
    LOGIN,
    active_account,
    config_dir,
    effective_account,
    list_accounts,
    read_token,
    resolve,
    set_active_account,
)


class AccountsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        self.accounts = root / "accounts"
        self.state = root / "state"
        self.accounts.mkdir()

    def token(self, name: str, text: str = "sk-ant-oat01-test\n") -> Path:
        path = self.accounts / name
        path.write_text(text)
        os.chmod(path, 0o600)
        return path

    def test_login_is_always_listed_and_files_need_sane_names(self) -> None:
        self.assertEqual(list_accounts(self.accounts / "missing"), [LOGIN])
        self.token("b.token")
        self.token("work-2.token")
        self.token("B.token")
        self.token("login.token")
        self.token("notes.txt")
        (self.accounts / "dir.token").mkdir()
        self.assertEqual(list_accounts(self.accounts), [LOGIN, "b", "work-2"])

    def test_read_token_strips_and_returns_none_when_unusable(self) -> None:
        self.token("b.token", "  sk-ant-oat01-abc \n\n")
        self.assertEqual(read_token(self.accounts, "b"), "sk-ant-oat01-abc")
        self.assertIsNone(read_token(self.accounts, LOGIN))
        self.assertIsNone(read_token(self.accounts, "missing"))
        self.assertIsNone(read_token(self.accounts, "../b"))
        self.token("empty.token", "\n")
        self.assertIsNone(read_token(self.accounts, "empty"))

    def test_read_token_drops_a_utf8_bom(self) -> None:
        path = self.accounts / "b.token"
        path.write_bytes(b"\xef\xbb\xbffake-token\r\n")
        os.chmod(path, 0o600)
        self.assertEqual(read_token(self.accounts, "b"), "fake-token")

    def test_active_account_round_trips_and_defaults_to_login(self) -> None:
        self.assertEqual(active_account(self.state), LOGIN)
        set_active_account(self.state, "b")
        self.assertEqual(active_account(self.state), "b")
        self.assertEqual((self.state / "claude-account").read_text(), "b\n")
        (self.state / "claude-account").write_text("Not A Label")
        self.assertEqual(active_account(self.state), LOGIN)
        with self.assertRaises(ValueError):
            set_active_account(self.state, "Bad Label")

    def test_an_account_can_also_be_a_config_dir_with_its_own_login(self) -> None:
        self.token("b.token", "sk-ant-oat01-b")
        self.assertIsNone(config_dir(self.accounts, "b"))
        (self.accounts / "b").mkdir()
        self.assertIsNone(config_dir(self.accounts, "b"))
        (self.accounts / "b" / ".credentials.json").write_text("{}")
        self.assertEqual(config_dir(self.accounts, "b"), self.accounts / "b")
        (self.accounts / "c").mkdir()
        (self.accounts / "c" / ".credentials.json").write_text("{}")
        self.assertEqual(list_accounts(self.accounts), [LOGIN, "b", "c"])
        home = self.accounts.parent / "claude-home"
        self.assertIsNone(config_dir(self.accounts, LOGIN, claude_home=home))
        home.mkdir()
        (home / ".credentials.json").write_text("{}")
        self.assertEqual(config_dir(self.accounts, LOGIN, claude_home=home), home)
        self.assertIsNone(config_dir(self.accounts, "../etc", claude_home=home))

    def test_a_missing_token_keeps_its_label_instead_of_becoming_login(self) -> None:
        self.assertEqual(resolve(self.state, self.accounts), (LOGIN, None))
        self.token("b.token", "sk-ant-oat01-b")
        set_active_account(self.state, "b")
        self.assertEqual(resolve(self.state, self.accounts), ("b", "sk-ant-oat01-b"))
        (self.accounts / "b.token").unlink()
        self.assertEqual(resolve(self.state, self.accounts), ("b", None))
        self.assertEqual(effective_account(self.state, self.accounts), "b")


if __name__ == "__main__":
    unittest.main()
