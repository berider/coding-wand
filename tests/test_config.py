from __future__ import annotations

import os
import sys
import tempfile
import unittest
from dataclasses import replace as dataclasses_replace
from pathlib import Path
from unittest import mock

from coding_wand import config
from coding_wand.config import (
    DEFAULT_CLAUDE_ALLOWED_TOOLS,
    ConfigError,
    Settings,
    load_env_file,
)


class EnvFileTests(unittest.TestCase):
    def test_parses_systemd_style_environment_file(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "config.env"
            path.write_text(
                "# comment\n\nWAND_ALLOWED_USER_IDS=8\nexport WAND_ALLOWED_STREAM_IDS = 4\n"
                'WAND_WORKSPACE_ROOTS="/srv/workspaces"\n',
                encoding="utf-8",
            )
            self.assertEqual(
                load_env_file(path),
                {
                    "WAND_ALLOWED_USER_IDS": "8",
                    "WAND_ALLOWED_STREAM_IDS": "4",
                    "WAND_WORKSPACE_ROOTS": "/srv/workspaces",
                },
            )

    def test_malformed_line_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "config.env"
            path.write_text("JUST_A_WORD\n", encoding="utf-8")
            with self.assertRaisesRegex(ConfigError, "expected KEY=VALUE"):
                load_env_file(path)


class SettingsTests(unittest.TestCase):
    def test_defaults_are_fail_closed(self) -> None:
        settings = Settings.from_env({})
        self.assertEqual(settings.max_concurrent_turns, 3)
        self.assertEqual(settings.allowed_user_ids, frozenset())
        self.assertEqual(settings.allowed_stream_ids, frozenset())
        self.assertIn("WAND_ALLOWED_USER_IDS is empty", settings.deployment_issues())
        self.assertIn("WAND_ALLOWED_STREAM_IDS is empty", settings.deployment_issues())
        self.assertTrue(str(settings.claude_accounts_dir).endswith("/claude-accounts"))
        self.assertEqual(
            Settings.from_env({"WAND_CLAUDE_ACCOUNTS_DIR": "/srv/tokens"}).claude_accounts_dir, Path("/srv/tokens")
        )

    def test_numeric_allowlists_are_parsed_and_deduplicated(self) -> None:
        settings = Settings.from_env(
            {
                "WAND_ALLOWED_USER_IDS": "12, 34,12",
                "WAND_ALLOWED_STREAM_IDS": "56",
            }
        )
        self.assertEqual(settings.allowed_user_ids, frozenset({12, 34}))
        self.assertEqual(settings.allowed_stream_ids, frozenset({56}))

    def test_invalid_allowlist_is_rejected(self) -> None:
        with self.assertRaisesRegex(ConfigError, "numeric IDs"):
            Settings.from_env({"WAND_ALLOWED_USER_IDS": "12,person@example.com"})

    def test_claude_settings_default_and_override(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            (home / ".local" / "bin").mkdir(parents=True)
            (home / ".claude").mkdir()
            installed = home / ".local" / "bin" / "claude"
            installed.write_text("#!/bin/sh\n", encoding="utf-8")
            installed.chmod(0o755)
            with mock.patch.object(config, "_runtime_home", return_value=home), \
                    mock.patch.dict(os.environ, {"PATH": str(home / "nothing-here")}):
                settings = Settings.from_env({})
        self.assertEqual(settings.claude_bin, str(installed))
        self.assertIsNone(settings.claude_model)
        self.assertEqual(tuple(settings.claude_allowed_tools), DEFAULT_CLAUDE_ALLOWED_TOOLS)
        self.assertIn("Bash", list(settings.claude_allowed_tools))

        custom = Settings.from_env(
            {
                "WAND_CLAUDE_BIN": "/opt/claude",
                "WAND_CLAUDE_MODEL": " opus ",
                "WAND_CLAUDE_ALLOWED_TOOLS": "Read, Grep,,",
            }
        )
        self.assertEqual(custom.claude_bin, "/opt/claude")
        self.assertEqual(custom.claude_model, "opus")
        self.assertEqual(custom.claude_allowed_tools, ("Read", "Grep"))
        self.assertEqual(settings.claude_permission_mode, "auto")
        self.assertEqual(settings.claude_setting_sources, "user,project,local")
        strict = Settings.from_env(
            {"WAND_CLAUDE_PERMISSION_MODE": "acceptEdits", "WAND_CLAUDE_SETTING_SOURCES": "project,local"}
        )
        self.assertEqual(strict.claude_permission_mode, "acceptEdits")
        self.assertEqual(strict.claude_setting_sources, "project,local")
        with self.assertRaisesRegex(ConfigError, "PERMISSION_MODE"):
            Settings.from_env({"WAND_CLAUDE_PERMISSION_MODE": "bypassPermissions"})
        with self.assertRaisesRegex(ConfigError, "SETTING_SOURCES"):
            Settings.from_env({"WAND_CLAUDE_SETTING_SOURCES": "user,global"})
        with self.assertRaisesRegex(ConfigError, "absolute path"):
            Settings.from_env({"WAND_CLAUDE_BIN": "claude"})
        with self.assertRaisesRegex(ConfigError, "at least one tool"):
            Settings.from_env({"WAND_CLAUDE_ALLOWED_TOOLS": " , "})

    def test_antigravity_network_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with mock.patch.object(config, "_runtime_home", return_value=home), mock.patch.dict(os.environ, {"PATH": tmp}):
                settings = Settings.from_env({})
                self.assertIsNone(settings.antigravity_proxy)
                self.assertFalse(settings.antigravity_ipv4_only)
                settings = Settings.from_env({"WAND_ANTIGRAVITY_PROXY": " http://127.0.0.1:3128 ", "WAND_ANTIGRAVITY_IPV4_ONLY": "yes"})
                self.assertEqual(settings.antigravity_proxy, "http://127.0.0.1:3128")
                self.assertTrue(settings.antigravity_ipv4_only)
                with self.assertRaises(ConfigError):
                    Settings.from_env({"WAND_ANTIGRAVITY_PROXY": "127.0.0.1:3128"})

    def test_antigravity_cli_is_optional_like_codex(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary) / "home"
            (home / ".local" / "bin").mkdir(parents=True)
            with mock.patch.object(config, "_runtime_home", return_value=home), \
                    mock.patch.dict(os.environ, {"PATH": str(home / "nothing-here")}):
                found = Settings.from_env({})
                self.assertEqual((found.antigravity_bin, found.antigravity_bin_explicit, found.antigravity_bin_skipped), (None, False, None))
                installed = home / ".local" / "bin" / "agy"
                installed.write_text("#!/bin/sh\n", encoding="utf-8")
                installed.chmod(0o755)
                skipped = Settings.from_env({})
                self.assertEqual((skipped.antigravity_bin, skipped.antigravity_bin_skipped), (None, str(installed)))
                self.assertFalse(skipped.antigravity_bin_explicit)
                self.assertFalse(any("Antigravity's home" in issue for issue in skipped.deployment_issues()))
                (home / ".gemini" / "antigravity-cli").mkdir(parents=True)
                found = Settings.from_env({})
                self.assertEqual((found.antigravity_bin, found.antigravity_bin_explicit, found.antigravity_bin_skipped), (str(installed), False, None))
                elsewhere = Path(temporary) / "agy-elsewhere"
                elsewhere.write_text("#!/bin/sh\n", encoding="utf-8")
                elsewhere.chmod(0o755)
                explicit = Settings.from_env({"WAND_ANTIGRAVITY_BIN": str(elsewhere)})
                self.assertEqual((explicit.antigravity_bin, explicit.antigravity_bin_explicit), (str(elsewhere), True))
                no_home = Settings.from_env({"WAND_ANTIGRAVITY_BIN": str(elsewhere), "WAND_ANTIGRAVITY_HOME": str(home / "nowhere")})
                self.assertEqual(no_home.antigravity_bin, str(elsewhere))
                self.assertIn(f"Antigravity's home isn't a directory: {home / 'nowhere'}. Run the CLI once as this user and log in, or correct WAND_ANTIGRAVITY_HOME", no_home.deployment_issues())
                plain = Path(temporary) / "not-a-cli"
                plain.write_text("", encoding="utf-8")
                self.assertIsNone(Settings.from_env({"WAND_ANTIGRAVITY_BIN": str(plain)}).antigravity_bin)
                self.assertIsNone(Settings.from_env({"WAND_ANTIGRAVITY_BIN": ""}).antigravity_bin)
                with self.assertRaisesRegex(ConfigError, "WAND_ANTIGRAVITY_BIN must be an absolute path"):
                    Settings.from_env({"WAND_ANTIGRAVITY_BIN": "agy"})
                self.assertEqual(Settings.from_env({}).antigravity_home, home / ".gemini" / "antigravity-cli")
                self.assertEqual(
                    Settings.from_env({"WAND_ANTIGRAVITY_HOME": "/srv/agy-home"}).antigravity_home, Path("/srv/agy-home")
                )
                with self.assertRaisesRegex(ConfigError, "WAND_ANTIGRAVITY_HOME must be an absolute path"):
                    Settings.from_env({"WAND_ANTIGRAVITY_HOME": "agy-home"})

    def test_a_codex_found_by_chance_without_a_home_is_skipped_like_agy(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary) / "home"
            (home / ".local" / "bin").mkdir(parents=True)
            with mock.patch.object(config, "_runtime_home", return_value=home), \
                    mock.patch.dict(os.environ, {"PATH": str(home / "nothing-here")}):
                installed = home / ".local" / "bin" / "codex"
                installed.write_text("#!/bin/sh\n", encoding="utf-8")
                installed.chmod(0o755)
                skipped = Settings.from_env({})
                self.assertEqual((skipped.codex_bin, skipped.codex_bin_skipped), (None, str(installed)))
                self.assertFalse(any("Codex's home" in issue for issue in skipped.deployment_issues()))
                (home / ".codex").mkdir()
                found = Settings.from_env({})
                self.assertEqual((found.codex_bin, found.codex_bin_skipped), (str(installed), None))
                explicit = Settings.from_env({"WAND_CODEX_BIN": str(installed), "WAND_CODEX_HOME": str(home / "nowhere")})
                self.assertEqual((explicit.codex_bin, explicit.codex_bin_skipped), (str(installed), None))
                self.assertIn(f"Codex's home isn't a directory: {home / 'nowhere'}. Run the CLI once as this user and log in, or correct WAND_CODEX_HOME", explicit.deployment_issues())

    def test_check_says_how_to_enable_a_skipped_codex(self) -> None:
        import contextlib
        import dataclasses
        import io
        from coding_wand import __main__ as main_module
        with tempfile.TemporaryDirectory() as temporary:
            keyfile = Path(temporary) / "keyfile"
            keyfile.write_text("[api]\nemail = bot@example.com\nkey = made-up\nsite = https://chat.example.com\n", encoding="utf-8")
            keyfile.chmod(0o600)
            claude = Path(temporary) / "claude"
            claude.write_text("#!/bin/sh\n", encoding="utf-8")
            claude.chmod(0o755)
            settings = Settings.from_env({
                "WAND_ALLOWED_USER_IDS": "1", "WAND_ALLOWED_STREAM_IDS": "2", "WAND_WORKSPACE_ROOTS": temporary,
                "WAND_KEYFILE": str(keyfile), "WAND_CLAUDE_BIN": str(claude), "WAND_CLAUDE_HOME": temporary,
                "WAND_CODEX_BIN": "", "WAND_ANTIGRAVITY_BIN": "",
            })
            settings = dataclasses.replace(settings, codex_bin_skipped="/opt/demo/codex")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main_module.cmd_check(settings), 0)
        self.assertIn("so it was never run or logged in here. The Bot does without it. To use it, run `codex` once as this user and log in", out.getvalue())
        self.assertIn(f"claude: {claude}", out.getvalue())

    def test_claude_is_optional_too(self) -> None:
        import contextlib
        import io
        from coding_wand import __main__ as main_module
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary) / "home"
            (home / ".local" / "bin").mkdir(parents=True)
            keyfile = Path(temporary) / "keyfile"
            keyfile.write_text("[api]\nemail = bot@example.com\nkey = made-up\nsite = https://chat.example.com\n", encoding="utf-8")
            keyfile.chmod(0o600)
            base = {"WAND_ALLOWED_USER_IDS": "1", "WAND_ALLOWED_STREAM_IDS": "2",
                    "WAND_WORKSPACE_ROOTS": temporary, "WAND_KEYFILE": str(keyfile)}
            codex = Path(temporary) / "codex"
            codex.write_text("#!/bin/sh\n", encoding="utf-8")
            codex.chmod(0o755)
            with mock.patch.object(config, "_runtime_home", return_value=home), \
                    mock.patch.dict(os.environ, {"PATH": str(home / "nothing-here")}):
                only_codex = Settings.from_env({**base, "WAND_CLAUDE_BIN": "", "WAND_CODEX_BIN": str(codex),
                                                "WAND_CODEX_HOME": temporary, "WAND_ANTIGRAVITY_BIN": ""})
                self.assertIsNone(only_codex.claude_bin)
                self.assertEqual(only_codex.deployment_issues(), ())
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(main_module.cmd_check(only_codex), 0)
                self.assertIn("claude: not used\n", out.getvalue())
                self.assertIn(f"codex: {codex}\n", out.getvalue())
                nothing = Settings.from_env(base)
                self.assertEqual((nothing.claude_bin, nothing.claude_bin_skipped), (None, None))
                self.assertEqual(nothing.deployment_issues(), (
                    "there's no coding CLI to use. Install at least one of claude, codex and agy, and log in to it as this user",
                ))
                installed = home / ".local" / "bin" / "claude"
                installed.write_text("#!/bin/sh\n", encoding="utf-8")
                installed.chmod(0o755)
                skipped = Settings.from_env(base)
                self.assertEqual((skipped.claude_bin, skipped.claude_bin_skipped), (None, str(installed)))
                self.assertEqual(skipped.deployment_issues(), (
                    "there's no coding CLI to use. Install at least one of claude, codex and agy, and log in to it as this user"
                    f". Found, but never run here: {installed} (no {home / '.claude'})",
                ))
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(main_module.cmd_check(dataclasses_replace(skipped, codex_bin=str(codex),
                                                                               codex_home=Path(temporary))), 0)
                self.assertIn("claude: not used\n", out.getvalue())
                self.assertIn("so it was never run or logged in here. The Bot does without it. To use it, run `claude` once as this user and log in", out.getvalue())
                (home / ".claude").mkdir()
                found = Settings.from_env(base)
                self.assertEqual((found.claude_bin, found.claude_bin_skipped), (str(installed), None))
                self.assertEqual(found.deployment_issues(), ())
                typo = Settings.from_env({**base, "WAND_CLAUDE_BIN": str(home / "no-such-claude"),
                                          "WAND_CODEX_BIN": str(codex), "WAND_CODEX_HOME": temporary})
                self.assertEqual(typo.claude_bin, str(home / "no-such-claude"))
                self.assertIn(f"WAND_CLAUDE_BIN isn't an executable file: {home / 'no-such-claude'}", typo.deployment_issues())
                no_home = Settings.from_env({**base, "WAND_CLAUDE_BIN": str(installed),
                                             "WAND_CLAUDE_HOME": str(home / "nowhere")})
                self.assertIn(f"Claude's home isn't a directory: {home / 'nowhere'}. Run the CLI once as this user and log in, or correct WAND_CLAUDE_HOME", no_home.deployment_issues())

    def test_antigravity_home_is_checked_only_when_its_cli_is_configured(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            cli = Path(temporary) / "agy"
            cli.write_text("#!/bin/sh\n", encoding="utf-8")
            cli.chmod(0o755)
            missing = str(Path(temporary) / "no-such-home")
            issue = f"Antigravity's home isn't a directory: {missing}. Run the CLI once as this user and log in, or correct WAND_ANTIGRAVITY_HOME"
            with_cli = Settings.from_env({"WAND_ANTIGRAVITY_BIN": str(cli), "WAND_ANTIGRAVITY_HOME": missing})
            self.assertIn(issue, with_cli.deployment_issues())
            without = Settings.from_env({"WAND_ANTIGRAVITY_BIN": "", "WAND_ANTIGRAVITY_HOME": missing})
            self.assertNotIn(issue, without.deployment_issues())

    def test_gemini_api_key_and_base_url_are_read_but_the_key_is_kept_out_of_repr(self) -> None:
        settings = Settings.from_env({})
        self.assertIsNone(settings.gemini_api_key)
        self.assertIsNone(settings.gemini_base_url)
        settings = Settings.from_env({"GEMINI_API_KEY": " dummy-key-value ", "GOOGLE_GEMINI_BASE_URL": "https://gateway.example/v1 "})
        self.assertEqual((settings.gemini_api_key, settings.gemini_base_url), ("dummy-key-value", "https://gateway.example/v1"))
        self.assertNotIn("dummy-key-value", repr(settings))
        self.assertIsNone(Settings.from_env({"GEMINI_API_KEY": ""}).gemini_api_key)

    def test_watch_units(self) -> None:
        self.assertEqual(Settings.from_env({}).watch_units, ())
        settings = Settings.from_env({"WAND_WATCH_UNITS": " a.service , ,b.service,"})
        self.assertEqual(settings.watch_units, ("a.service", "b.service"))
        with self.assertRaisesRegex(ConfigError, "WAND_WATCH_UNITS"):
            Settings.from_env({"WAND_WATCH_UNITS": "a.service,--user"})

    def test_dual_concurrency_is_allowed(self) -> None:
        settings = Settings.from_env({"WAND_MAX_CONCURRENT_TURNS": "2"})
        self.assertEqual(settings.max_concurrent_turns, 2)

    def test_concurrency_outside_supported_range_is_rejected(self) -> None:
        for value in ("0", "9", "-1"):
            with self.subTest(value=value), self.assertRaisesRegex(ConfigError, "between 1 and 8"):
                Settings.from_env({"WAND_MAX_CONCURRENT_TURNS": value})

    def test_relative_security_path_is_rejected(self) -> None:
        with self.assertRaisesRegex(ConfigError, "absolute path"):
            Settings.from_env({"WAND_KEYFILE": "./keyfile"})

    def test_filesystem_root_is_rejected_as_workspace(self) -> None:
        with self.assertRaisesRegex(ConfigError, "must not be the filesystem root"):
            Settings.from_env({"WAND_WORKSPACE_ROOTS": "/"})

    def test_secure_keyfile_passes_file_checks(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            keyfile = Path(temporary) / "keyfile"
            keyfile.write_text("[api]\nemail = bot@example.com\nkey = made-up\nsite = https://chat.example.com\n", encoding="utf-8")
            keyfile.chmod(0o600)
            settings = Settings.from_env(
                {
                    "WAND_KEYFILE": str(keyfile),
                    "WAND_ALLOWED_USER_IDS": "1",
                    "WAND_ALLOWED_STREAM_IDS": "2",
                    "WAND_WORKSPACE_ROOTS": temporary,
                    "WAND_CLAUDE_BIN": sys.executable,
                    "WAND_CLAUDE_HOME": temporary,
                    "WAND_CODEX_HOME": temporary,
                    "WAND_ANTIGRAVITY_HOME": temporary,
                }
            )
            self.assertEqual(settings.deployment_issues(), ())

    def test_a_key_file_cut_short_does_not_pass_the_check(self) -> None:
        whole = ("email = bot@example.com", "key = made-up", "site = https://chat.example.com")
        with tempfile.TemporaryDirectory() as temporary:
            keyfile = Path(temporary) / "keyfile"
            settings = Settings.from_env({"WAND_KEYFILE": str(keyfile), "WAND_ALLOWED_USER_IDS": "1", "WAND_ALLOWED_STREAM_IDS": "2"})
            for missing in ("email", "key", "site"):
                keyfile.write_text("[api]\n" + "\n".join(line for line in whole if not line.startswith(missing)) + "\n", encoding="utf-8")
                keyfile.chmod(0o600)
                issues = [issue for issue in settings.deployment_issues() if "[api]" in issue]
                self.assertEqual(len(issues), 1, missing)
                self.assertIn(f"missing or empty: {missing}", issues[0])
                self.assertNotIn("made-up", issues[0])

    def test_symlink_keyfile_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "actual-keyfile"
            target.write_text("[api]\nemail = bot@example.com\nkey = made-up\nsite = https://chat.example.com\n", encoding="utf-8")
            target.chmod(0o600)
            link = Path(temporary) / "keyfile"
            link.symlink_to(target)
            settings = Settings.from_env({"WAND_KEYFILE": str(link)})
            self.assertTrue(
                any("symbolic link" in issue for issue in settings.deployment_issues())
            )

    def test_group_readable_keyfile_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            keyfile = Path(temporary) / "keyfile"
            keyfile.write_text("[api]\nemail = bot@example.com\nkey = made-up\nsite = https://chat.example.com\n", encoding="utf-8")
            keyfile.chmod(0o640)
            settings = Settings.from_env({"WAND_KEYFILE": str(keyfile)})
            self.assertTrue(
                any("0600 or stricter" in issue for issue in settings.deployment_issues())
            )


if __name__ == "__main__":
    unittest.main()


class SubscriptionApiFlagTests(unittest.TestCase):
    def test_off_unless_asked_for(self) -> None:
        base = {"WAND_ALLOWED_USER_IDS": "1", "WAND_ALLOWED_STREAM_IDS": "2"}
        self.assertFalse(Settings.from_env(base).subscription_api)
        for value in ("1", "true", "YES", "on"):
            self.assertTrue(Settings.from_env({**base, "WAND_SUBSCRIPTION_API": value}).subscription_api, value)
        self.assertFalse(Settings.from_env({**base, "WAND_SUBSCRIPTION_API": "0"}).subscription_api)


class NativeSlashFlagTests(unittest.TestCase):
    def test_off_unless_asked_for(self) -> None:
        base = {"WAND_ALLOWED_USER_IDS": "1", "WAND_ALLOWED_STREAM_IDS": "2"}
        self.assertFalse(Settings.from_env(base).native_slash)
        for value in ("1", "true", "YES", "on"):
            self.assertTrue(Settings.from_env({**base, "WAND_NATIVE_SLASH": value}).native_slash, value)
        for value in ("0", "", "no", "off"):
            self.assertFalse(Settings.from_env({**base, "WAND_NATIVE_SLASH": value}).native_slash, value)


class DefaultLanguageTests(unittest.TestCase):
    def test_default_language_is_english_and_validated(self) -> None:
        import tempfile
        from coding_wand.config import ConfigError, Settings
        with tempfile.TemporaryDirectory() as temporary:
            base = {"WAND_ALLOWED_USER_IDS": "1", "WAND_ALLOWED_STREAM_IDS": "2", "WAND_WORKSPACE_ROOTS": temporary}
            self.assertEqual(Settings.from_env(base).default_language, "en")
            self.assertEqual(Settings.from_env({**base, "WAND_DEFAULT_LANGUAGE": "ZH"}).default_language, "zh")
            with self.assertRaises(ConfigError):
                Settings.from_env({**base, "WAND_DEFAULT_LANGUAGE": "fr"})


class ProgramNamesTests(unittest.TestCase):
    def test_the_distribution_and_its_two_scripts(self) -> None:
        import tomllib
        from coding_wand import __main__ as main_module
        project = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.assertEqual(project["name"], "coding-wand")
        self.assertEqual(project["scripts"]["coding-wand"], "coding_wand.__main__:main")
        self.assertTrue(callable(main_module.main))


class OldNamesTests(unittest.TestCase):

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        (self.home / "keyfile").write_text("[api]\nemail = bot@example.com\nkey = made-up\nsite = https://chat.example.com\n", encoding="utf-8")
        (self.home / "keyfile").chmod(0o600)
        (self.home / "claude").write_text("#!/bin/sh\n", encoding="utf-8")
        (self.home / "claude").chmod(0o755)
        self.whole = {"ALLOWED_USER_IDS": "7", "ALLOWED_STREAM_IDS": "9", "WORKSPACE_ROOTS": str(self.home),
                      "KEYFILE": str(self.home / "keyfile"), "CLAUDE_BIN": str(self.home / "claude"), "CLAUDE_HOME": str(self.home),
                      "CODEX_BIN": "", "ANTIGRAVITY_BIN": "", "STATE_DIR": str(self.home / "state"), "DATA_DIR": str(self.home / "data")}

    @staticmethod
    def spelled(prefix: str, values: dict[str, str]) -> dict[str, str]:
        return {prefix + name: value for name, value in values.items()}

    def loaded(self, in_file: dict[str, str], in_environment: dict[str, str]) -> Settings:
        from coding_wand import __main__ as main_module
        path = self.home / "config.env"
        path.write_text("".join(f"{name}={value}\n" for name, value in in_file.items()), encoding="utf-8")
        with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin", **in_environment}, clear=True):
            return main_module.load_settings(str(path))

    def test_a_file_with_only_old_only_new_or_both_names(self) -> None:
        old, new = self.spelled("ZCB_", self.whole), self.spelled("WAND_", self.whole)
        only_new = self.loaded(new, {})
        self.assertEqual(only_new.deployment_issues(), ())
        self.assertEqual(only_new.settings_notes(), ())
        self.assertEqual(self.loaded(old, {}), only_new)
        for both in ({"ZCB_ALLOWED_USER_IDS": "8", **new}, {**new, "ZCB_ALLOWED_USER_IDS": "8"}):
            settings = self.loaded(both, {})
            self.assertEqual(settings.allowed_user_ids, frozenset({7}))
            (note,) = settings.settings_notes()
            self.assertIn("WAND_ALLOWED_USER_IDS is set in the same place under its old name too, ZCB_ALLOWED_USER_IDS", note)

    def test_an_environment_with_only_old_only_new_or_both_names(self) -> None:
        old, new = self.spelled("ZCB_", self.whole), self.spelled("WAND_", self.whole)
        only_new = self.loaded({}, new)
        self.assertEqual((only_new.deployment_issues(), only_new.settings_notes()), ((), ()))
        self.assertEqual(self.loaded({}, old), only_new)
        settings = self.loaded({}, {**new, "ZCB_ALLOWED_USER_IDS": "8"})
        self.assertEqual((settings.allowed_user_ids, settings.named_twice), (frozenset({7}), ("WAND_ALLOWED_USER_IDS",)))

    def test_the_environment_wins_over_the_file_whichever_names_they_use(self) -> None:
        for there in ("ZCB_", "WAND_"):
            for here in ("ZCB_", "WAND_"):
                with self.subTest(file=there, environment=here):
                    settings = self.loaded(self.spelled(there, self.whole), {f"{here}ALLOWED_USER_IDS": "8"})
                    self.assertEqual(settings.allowed_user_ids, frozenset({8}))
                    self.assertEqual(settings.settings_notes(), (), "two places are not one: nothing to say")

    def test_an_old_name_with_an_empty_value_is_that_value(self) -> None:
        self.assertIsNone(self.loaded(self.spelled("ZCB_", self.whole), {}).codex_bin)
        self.assertIsNone(Settings.from_env({"ZCB_CLAUDE_BIN": ""}).claude_bin)

    def test_check_passes_on_an_untouched_old_file_and_names_what_is_there_twice(self) -> None:
        import subprocess
        path = self.home / "config.env"
        for more, said in ("", False), ("WAND_ALLOWED_STREAM_IDS=9\n", True):
            path.write_text("".join(f"ZCB_{name}={value}\n" for name, value in self.whole.items()) + more, encoding="utf-8")
            done = subprocess.run([sys.executable, "-m", "coding_wand", "--env-file", str(path), "check"],
                                  env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(Path(config.__file__).resolve().parents[1])},
                                  capture_output=True, text=True, timeout=120, check=False)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn("configuration ready\nallowed users: [7]\nallowed channels: [9]\n", done.stdout)
            self.assertEqual("note: WAND_ALLOWED_STREAM_IDS is set in the same place" in done.stdout, said, done.stdout)

    def test_the_launchers_id_is_read_under_both_names_and_is_no_note(self) -> None:
        from coding_wand import __main__ as main_module
        for environment, value in (({"ZCB_PARENT_PID": "41"}, "41"), ({"WAND_PARENT_PID": "42"}, "42"),
                                   ({"ZCB_PARENT_PID": "42", "WAND_PARENT_PID": "42"}, "42"), ({}, None)):
            with self.subTest(environment), mock.patch.dict(os.environ, environment, clear=True):
                self.assertEqual(main_module.launcher_setting(), value)
                self.assertEqual(Settings.from_env().settings_notes(), ())


class OwnDirectoriesTests(unittest.TestCase):

    BASES = (".config", ".local/state", ".local/share")

    def used(self, home: Path) -> list[str]:
        from coding_wand import __main__ as main_module
        with mock.patch.object(config, "_runtime_home", return_value=home), \
                mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}, clear=True):
            settings = Settings.from_env({})
            return [str(path.relative_to(home)) for path in (
                main_module.default_env_file(), settings.keyfile_path, settings.claude_accounts_dir, settings.state_dir, settings.data_dir)]

    def test_a_new_installation_an_old_one_and_one_with_only_some(self) -> None:
        def places(etc: str, state: str, data: str) -> list[str]:
            return [f".config/{etc}/config.env", f".config/{etc}/keyfile", f".config/{etc}/claude-accounts",
                    f".local/state/{state}", f".local/share/{data}"]
        new = "coding-wand"
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            self.assertEqual(self.used(home), places(new, new, new))
            for base in self.BASES:
                (home / base / new).mkdir(parents=True)
            self.assertEqual(self.used(home), places(new, new, new))


class DefaultEnvFileTests(unittest.TestCase):
    def test_the_default_config_file_is_in_the_accounts_home_not_in_HOME(self) -> None:
        from coding_wand import __main__ as main_module
        with tempfile.TemporaryDirectory() as account, tempfile.TemporaryDirectory() as elsewhere:
            mine = Path(account) / ".config" / "coding-wand" / "config.env"
            mine.parent.mkdir(parents=True)
            mine.write_text("WAND_ALLOWED_USER_IDS=7\nWAND_ALLOWED_STREAM_IDS=9\n"
                            f"WAND_WORKSPACE_ROOTS={account}\n", encoding="utf-8")
            other = Path(elsewhere) / ".config" / "coding-wand" / "config.env"
            other.parent.mkdir(parents=True)
            other.write_text("WAND_ALLOWED_USER_IDS=1\nWAND_ALLOWED_STREAM_IDS=2\n"
                             f"WAND_WORKSPACE_ROOTS={elsewhere}\n", encoding="utf-8")
            names = ("WAND_ALLOWED_USER_IDS", "WAND_ALLOWED_STREAM_IDS", "WAND_WORKSPACE_ROOTS")
            clean = {key: value for key, value in config.new_names(os.environ)[0].items() if key not in names}
            with mock.patch.dict(os.environ, {**clean, "HOME": elsewhere}, clear=True), \
                    mock.patch.object(config, "_runtime_home", return_value=Path(account)):
                self.assertEqual(main_module.default_env_file(), mine)
                settings = main_module.load_settings(None)
            self.assertEqual((settings.allowed_user_ids, settings.workspace_roots), (frozenset({7}), (Path(account),)))


class ReadKeyfileTests(unittest.TestCase):
    RC = "[api]\nemail = bot@example.com\nkey = fake-key\nsite = https://chat.example.com\n"
    VALUES = {"email": "bot@example.com", "key": "fake-key", "site": "https://chat.example.com"}

    def path_with(self, data: bytes) -> Path:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / "keyfile"
        path.write_bytes(data)
        return path

    def error(self, data: bytes, **kwargs: bool) -> str:
        with self.assertRaises(config.KeyfileError) as raised:
            config.read_keyfile(self.path_with(data), **kwargs)
        message = str(raised.exception)
        for value in ("bot@example.com", "fake-key", "chat.example.com"):
            self.assertNotIn(value, message)
        return message

    def test_plain_and_utf8_bom_read_the_same(self) -> None:
        self.assertEqual(config.read_keyfile(self.path_with(self.RC.encode())), self.VALUES)
        self.assertEqual(config.read_keyfile(self.path_with(b"\xef\xbb\xbf" + self.RC.encode())), self.VALUES)

    def test_utf16_is_named_as_such(self) -> None:
        self.assertIn("UTF-16", self.error(self.RC.encode("utf-16")))
        self.assertIn("UTF-16", self.error(self.RC.encode("utf-16-le")))

    def test_missing_section_key_or_content(self) -> None:
        self.assertIn("no [api] section", self.error(b"[other]\nemail = bot@example.com\nkey = fake-key\n"))
        self.assertIn("can't be read as a settings file", self.error(b"email = bot@example.com\nkey = fake-key\n"))
        self.assertIn(": key", self.error(self.RC.replace("key = fake-key\n", "").encode()))
        self.assertIn("key", self.error(self.RC.replace("fake-key", "").encode()))
        self.assertIn("no [api] section", self.error(b""))
        self.assertEqual(config.read_keyfile(self.path_with(b"[api]\n"), require_keys=False), {})


class CheckKeyfileTests(unittest.TestCase):
    def run_check(self, data: bytes) -> tuple[int, str]:
        import contextlib
        import io
        from coding_wand import __main__ as main_module
        with tempfile.TemporaryDirectory() as temporary:
            keyfile = Path(temporary) / "keyfile"
            keyfile.write_bytes(data)
            keyfile.chmod(0o600)
            claude = Path(temporary) / "claude"
            claude.write_text("#!/bin/sh\n", encoding="utf-8")
            claude.chmod(0o755)
            settings = Settings.from_env({
                "WAND_ALLOWED_USER_IDS": "1", "WAND_ALLOWED_STREAM_IDS": "2", "WAND_WORKSPACE_ROOTS": temporary,
                "WAND_KEYFILE": str(keyfile), "WAND_CLAUDE_BIN": str(claude), "WAND_CLAUDE_HOME": temporary,
                "WAND_CODEX_BIN": "", "WAND_ANTIGRAVITY_BIN": "",
            })
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status = main_module.cmd_check(settings)
        return status, out.getvalue()

    def test_a_keyfile_that_cannot_be_read_blocks_check(self) -> None:
        rc = "[api]\nemail = bot@example.com\nkey = fake-key\nsite = https://chat.example.com\n"
        status, out = self.run_check(rc.encode("utf-16"))
        self.assertNotEqual(status, 0)
        self.assertIn("blocked: keyfile isn't UTF-8", out)
        self.assertNotIn("fake-key", out)
        status, out = self.run_check(b"key = fake-key\n")
        self.assertNotEqual(status, 0)
        self.assertIn("blocked: keyfile can't be read as a settings file", out)
        self.assertNotIn("fake-key", out)
        for good in (rc.encode(), b"\xef\xbb\xbf" + rc.encode()):
            status, out = self.run_check(good)
            self.assertEqual(status, 0, out)
            self.assertIn("configuration ready", out)


class MainStreamsTests(unittest.TestCase):
    def run_main_start(self, os_name: str) -> tuple[mock.Mock, mock.Mock]:
        import types
        from coding_wand import __main__ as main_module

        class Stop(Exception):
            pass

        out = types.SimpleNamespace(reconfigure=mock.Mock())
        err = types.SimpleNamespace(reconfigure=mock.Mock())
        fake_argparse = types.SimpleNamespace(ArgumentParser=mock.Mock(side_effect=Stop))
        with mock.patch.object(main_module.os, "name", os_name), \
                mock.patch.object(main_module.sys, "stdout", out), mock.patch.object(main_module.sys, "stderr", err), \
                mock.patch.object(main_module, "argparse", fake_argparse), self.assertRaises(Stop):
            main_module.main(["check"])
        return out.reconfigure, err.reconfigure

    def test_on_windows_unencodable_output_is_escaped_not_raised(self) -> None:
        for reconfigure in self.run_main_start("nt"):
            reconfigure.assert_called_once_with(errors="backslashreplace")

    def test_elsewhere_the_streams_are_left_alone(self) -> None:
        for reconfigure in self.run_main_start("posix"):
            reconfigure.assert_not_called()


class ConnectTests(unittest.TestCase):
    def test_an_unreachable_server_is_one_line_and_exit_status_1(self) -> None:
        import contextlib
        import io
        import types
        from coding_wand import __main__ as main_module, i18n

        class UnrecoverableNetworkError(Exception):
            pass

        def get_profile() -> dict:
            raise UnrecoverableNetworkError("cannot connect to server https://chat.example.test/api/")

        client = types.SimpleNamespace(base_url="https://chat.example.test/api/", get_profile=get_profile)
        settings = types.SimpleNamespace(keyfile_path=Path("/nonexistent/keyfile"))
        errors = io.StringIO()
        with mock.patch.object(main_module, "build_client", return_value=client), \
                mock.patch.object(main_module, "build_fetcher", return_value=lambda path: iter(())), \
                contextlib.redirect_stderr(errors), i18n.use("en"), self.assertRaises(SystemExit) as raised:
            main_module.connect(settings)
        self.assertEqual(raised.exception.code, 1)
        self.assertEqual(errors.getvalue().strip().splitlines(), ["Can't reach https://chat.example.test. Check site= in the keyfile"])

    def test_other_errors_still_raise(self) -> None:
        import types
        from coding_wand import __main__ as main_module

        def get_profile() -> dict:
            raise KeyError("profile")

        client = types.SimpleNamespace(base_url="https://chat.example.test/api/", get_profile=get_profile)
        with mock.patch.object(main_module, "build_client", return_value=client), \
                mock.patch.object(main_module, "build_fetcher", return_value=lambda path: iter(())), \
                self.assertRaises(KeyError):
            main_module.connect(types.SimpleNamespace(keyfile_path=Path("/nonexistent/keyfile")))


class SettingsTableTests(unittest.TestCase):
    def test_every_setting_config_reads_is_in_the_development_table(self) -> None:
        import re
        root = Path(__file__).resolve().parents[1]
        read = set(re.findall(r"WAND_[A-Z0-9_]+", Path(config.__file__).read_text(encoding="utf-8")))
        document = (root / "docs" / "DEVELOPMENT.md").read_text(encoding="utf-8")
        section = document.split("\n## 6. ", 1)[1].split("\n## 7. ", 1)[0]
        rows = [line.split("|")[1] for line in section.splitlines() if line.startswith("| WAND_")]
        table = set(re.findall(r"WAND_[A-Z0-9_]+", " ".join(rows)))
        self.assertGreater(len(read), 20)
        self.assertEqual(sorted(read - table), [])


class BoardStreamTests(unittest.TestCase):
    BASE = {"WAND_ALLOWED_USER_IDS": "8", "WAND_ALLOWED_STREAM_IDS": "4,9"}

    def test_the_boards_channel_is_optional_on_server_and_the_consoles_own_by_default(self) -> None:
        self.assertIsNone(Settings.from_env(self.BASE).board_stream_id)
        self.assertIsNone(Settings.from_env({**self.BASE, "WAND_BOARD_STREAM_ID": " "}).board_stream_id)
        self.assertEqual(Settings.from_env({**self.BASE, "WAND_BOARD_STREAM_ID": "15"}).board_stream_id, 15)
        self.assertEqual(Settings.from_env({**self.BASE, "WAND_CONSOLE_LINK": "1"}).board_stream_id, 2)
        self.assertEqual(Settings.from_env({**self.BASE, "WAND_CONSOLE_LINK": "1", "WAND_BOARD_STREAM_ID": "15"}).board_stream_id, 15)
        for bad in ("0", "-3", "boards", "4,9", "٧"):
            with self.subTest(bad), self.assertRaises(ConfigError):
                Settings.from_env({**self.BASE, "WAND_BOARD_STREAM_ID": bad})

    def test_a_channel_the_bot_takes_messages_from_cannot_be_the_boards(self) -> None:
        for env in ({"WAND_BOARD_STREAM_ID": "9"}, {"WAND_CONSOLE_LINK": "1", "WAND_ALLOWED_STREAM_IDS": "1,2"}):
            with self.subTest(env), self.assertRaisesRegex(ConfigError, "WAND_BOARD_STREAM_ID . is also in WAND_ALLOWED_STREAM_IDS"):
                Settings.from_env({**self.BASE, **env})


class WorkerStreamTests(unittest.TestCase):
    def test_the_workers_channel_is_optional_one_id_and_must_be_an_allowed_channel(self) -> None:
        base = {"WAND_ALLOWED_USER_IDS": "8", "WAND_ALLOWED_STREAM_IDS": "4,9"}
        self.assertIsNone(Settings.from_env(base).worker_stream_id)
        self.assertIsNone(Settings.from_env({**base, "WAND_WORKER_STREAM_ID": " "}).worker_stream_id)
        settings = Settings.from_env({**base, "WAND_WORKER_STREAM_ID": "9"})
        self.assertEqual(settings.worker_stream_id, 9)
        self.assertFalse(any("WAND_WORKER_STREAM_ID" in issue for issue in settings.deployment_issues()))
        for bad in ("0", "-3", "seven", "4,9", "٧"):
            with self.subTest(bad), self.assertRaises(ConfigError):
                Settings.from_env({**base, "WAND_WORKER_STREAM_ID": bad})
        self.assertEqual(settings.settings_notes(), ())
        elsewhere = Settings.from_env({**base, "WAND_WORKER_STREAM_ID": "7"})
        self.assertIsNone(elsewhere.worker_stream_id)
        self.assertFalse(any("WAND_WORKER_STREAM_ID" in issue for issue in elsewhere.deployment_issues()))
        (note,) = elsewhere.settings_notes()
        self.assertIn("WAND_WORKER_STREAM_ID 7 isn't in WAND_ALLOWED_STREAM_IDS, so it's ignored", note)
        self.assertIn("if that line is called ZCB_ALLOWED_STREAM_IDS in your file, change it and don't add a second one", note)
        self.assertIn("subscribe the Bot to that private channel", note)
        self.assertIn("restart the Bot", note)

    def test_check_passes_with_a_workers_channel_that_is_not_allowed_and_prints_it_as_a_note(self) -> None:
        import contextlib
        import io
        import tempfile
        from coding_wand import __main__ as main_module
        with tempfile.TemporaryDirectory() as temporary:
            keyfile = Path(temporary) / "keyfile"
            keyfile.write_text("[api]\nemail = bot@example.com\nkey = made-up\nsite = https://chat.example.com\n", encoding="utf-8")
            keyfile.chmod(0o600)
            claude = Path(temporary) / "claude"
            claude.write_text("#!/bin/sh\n", encoding="utf-8")
            claude.chmod(0o755)
            settings = Settings.from_env({
                "WAND_ALLOWED_USER_IDS": "1", "WAND_ALLOWED_STREAM_IDS": "2", "WAND_WORKER_STREAM_ID": "9",
                "WAND_WORKSPACE_ROOTS": temporary, "WAND_KEYFILE": str(keyfile), "WAND_CLAUDE_BIN": str(claude),
                "WAND_CLAUDE_HOME": temporary, "WAND_CODEX_BIN": "", "WAND_ANTIGRAVITY_BIN": "",
            })
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status = main_module.cmd_check(settings)
        self.assertEqual(status, 0, out.getvalue())
        self.assertIn("note: WAND_WORKER_STREAM_ID 9 isn't in WAND_ALLOWED_STREAM_IDS, so it's ignored", out.getvalue())
        self.assertNotIn("blocked", out.getvalue())

    def test_the_bots_own_notices_never_go_to_the_workers_channel(self) -> None:
        base = {"WAND_ALLOWED_USER_IDS": "8"}
        self.assertEqual(Settings.from_env({**base, "WAND_ALLOWED_STREAM_IDS": "4,9"}).notice_stream_id, 4)
        self.assertEqual(Settings.from_env({**base, "WAND_ALLOWED_STREAM_IDS": "4,9", "WAND_WORKER_STREAM_ID": "9"}).notice_stream_id, 4)
        self.assertEqual(Settings.from_env({**base, "WAND_ALLOWED_STREAM_IDS": "4,9", "WAND_WORKER_STREAM_ID": "4"}).notice_stream_id, 9)
        self.assertEqual(Settings.from_env({**base, "WAND_ALLOWED_STREAM_IDS": "3,4,9", "WAND_WORKER_STREAM_ID": "3"}).notice_stream_id, 4)
        self.assertEqual(Settings.from_env({**base, "WAND_ALLOWED_STREAM_IDS": "4", "WAND_WORKER_STREAM_ID": "4"}).notice_stream_id, 4)
        source = Path(__file__).resolve().parent.parent / "src" / "coding_wand"
        for name in ("__main__.py", "executor.py"):
            self.assertNotIn("min(settings.allowed_stream_ids)", (source / name).read_text(encoding="utf-8").replace("self.", ""), name)
