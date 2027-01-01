import json
import tempfile
import unittest
from pathlib import Path

from coding_wand.versions import (
    SNAPSHOT_NAME,
    VersionChange,
    check,
    compare,
    format_notice,
    ide_bundled_binaries,
    build_label,
    build_of,
    probe,
    read_snapshot,
)


def fake_cli(directory: Path, name: str, output: str, *, exit_code: int = 0) -> str:
    path = directory / name
    path.write_text(f'#!/bin/sh\necho "{output}"\nexit {exit_code}\n')
    path.chmod(0o755)
    return str(path)


class ProbeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def test_probe_reads_the_first_line_and_survives_a_missing_binary(self) -> None:
        self.assertEqual(probe(fake_cli(self.root, "claude", "2.1.261 (Claude Code)")), "2.1.261 (Claude Code)")
        self.assertIsNone(probe(str(self.root / "nope")))
        self.assertIsNone(probe(None))
        self.assertIsNone(probe(fake_cli(self.root, "broken", "boom", exit_code=1)))

    def test_probe_starts_agy_with_auto_update_off(self) -> None:
        import subprocess
        from unittest import mock

        done = subprocess.CompletedProcess(["/opt/fake/agy", "--version"], 0, stdout="9.9.9\n", stderr="")
        with mock.patch("coding_wand.versions.subprocess.run", return_value=done) as run:
            self.assertEqual(probe("/opt/fake/agy"), "9.9.9")
        self.assertEqual(run.call_args.args[0], ["/opt/fake/agy", "--version"])
        self.assertEqual(run.call_args.kwargs["env"].get("AGY_CLI_DISABLE_AUTO_UPDATE"), "true")

    def test_probe_takes_agy_bare_version_line(self) -> None:
        self.assertEqual(probe(fake_cli(self.root, "agy", "1.4.6")), "1.4.6")
        binaries = {"Antigravity": fake_cli(self.root, "agy", "1.4.6"),
                    "Codex": fake_cli(self.root, "codex", "codex-cli 0.153.4")}
        self.assertEqual(check(self.root, binaries), ([], {"Antigravity": "1.4.6", "Codex": "codex-cli 0.153.4"}))
        binaries["Antigravity"] = fake_cli(self.root, "agy2", "1.4.7")
        changes, _ = check(self.root, binaries)
        self.assertEqual(changes, [VersionChange("Antigravity", "1.4.6", "1.4.7")])

    def test_a_build_is_the_file_the_launcher_points_at(self) -> None:
        import os
        versions = self.root / "versions"
        versions.mkdir()
        old = Path(fake_cli(versions, "2.1.280", "2.1.280 (Claude Code)"))
        new = Path(fake_cli(versions, "2.1.293", "2.1.293 (Claude Code)"))
        launcher = self.root / "claude"
        launcher.symlink_to(old)
        before = build_of(str(launcher))
        assert before is not None
        self.assertEqual(build_of(str(launcher)), before)
        self.assertEqual(build_label(before), "2.1.280")
        launcher.unlink()
        launcher.symlink_to(new)
        after = build_of(str(launcher))
        assert after is not None
        self.assertNotEqual(after, before)
        self.assertEqual(build_label(after), "2.1.293")
        os.utime(new, (1_000_000_000, 1_000_000_000))
        self.assertNotEqual(build_of(str(launcher)), after)
        self.assertEqual(build_label("/usr/lib/claude/cli.js|10|20"), "cli.js")
        self.assertIsNone(build_of(str(self.root / "gone")))
        self.assertIsNone(build_of(None))

    def test_first_run_records_without_reporting_a_change(self) -> None:
        binaries = {"Claude Code": fake_cli(self.root, "claude", "2.1.261 (Claude Code)"),
                    "Codex": fake_cli(self.root, "codex", "codex-cli 0.153.4")}
        changes, versions = check(self.root, binaries)
        self.assertEqual(changes, [])
        self.assertEqual(versions, {"Claude Code": "2.1.261 (Claude Code)", "Codex": "codex-cli 0.153.4"})
        self.assertEqual(read_snapshot(self.root / SNAPSHOT_NAME), versions)

        self.assertEqual(check(self.root, binaries)[0], [])

    def test_an_upgrade_is_reported_once_per_version_pair(self) -> None:
        binaries = {"Claude Code": fake_cli(self.root, "claude", "2.1.261 (Claude Code)"),
                    "Codex": fake_cli(self.root, "codex", "codex-cli 0.153.4")}
        check(self.root, binaries)
        binaries["Codex"] = fake_cli(self.root, "codex2", "codex-cli 0.154.0")
        changes, versions = check(self.root, binaries)
        self.assertEqual(changes, [VersionChange("Codex", "codex-cli 0.153.4", "codex-cli 0.154.0")])
        self.assertEqual(check(self.root, binaries)[0], [])
        notice = format_notice(changes, versions)
        self.assertIn("Codex：`codex-cli 0.153.4` → `codex-cli 0.154.0`", notice)
        self.assertIn("未变：Claude Code `2.1.261 (Claude Code)`", notice)
        self.assertIn("离线测试", notice)

    def test_a_silent_binary_keeps_the_last_known_version(self) -> None:
        good = {"Codex": fake_cli(self.root, "codex", "codex-cli 0.153.4")}
        check(self.root, good)
        changes, versions = check(self.root, {"Codex": str(self.root / "gone")})
        self.assertEqual(changes, [])
        self.assertEqual(versions, {})
        self.assertEqual(read_snapshot(self.root / SNAPSHOT_NAME), {"Codex": "codex-cli 0.153.4"})

    def test_unreadable_or_foreign_snapshot_reads_as_empty(self) -> None:
        path = self.root / SNAPSHOT_NAME
        path.write_text("not json")
        self.assertEqual(read_snapshot(path), {})
        path.write_text(json.dumps({"cli": {"Codex": "0.1"}}))
        self.assertEqual(read_snapshot(path), {})
        self.assertEqual(read_snapshot(self.root / "missing.json"), {})

    def test_ide_bundled_binaries_follow_the_registered_extension_only(self) -> None:
        ext = self.root / "extensions"
        for version in ("26.901.1", "26.903.5"):
            (ext / f"openai.chatgpt-{version}-linux-x64" / "bin" / "linux-x86_64").mkdir(parents=True)
            fake_cli(ext / f"openai.chatgpt-{version}-linux-x64" / "bin" / "linux-x86_64", "codex", f"codex-cli {version}")
        (ext / "anthropic.claude-code-2.1.266-linux-x64" / "resources" / "native-binary").mkdir(parents=True)
        fake_cli(ext / "anthropic.claude-code-2.1.266-linux-x64" / "resources" / "native-binary", "claude", "2.1.266 (Claude Code)")
        (ext / "extensions.json").write_text(json.dumps([
            {"identifier": {"id": "openai.chatgpt"}, "version": "26.901.1",
             "location": {"path": str(ext / "openai.chatgpt-26.901.1-linux-x64")}},
            {"identifier": {"id": "anthropic.claude-code"}, "version": "2.1.266",
             "relativeLocation": "anthropic.claude-code-2.1.266-linux-x64"},
            {"identifier": {"id": "ms-python.python"}, "version": "1"},
        ]))
        found = ide_bundled_binaries(self.root)
        self.assertEqual(set(found), {"Codex（VS Code 扩展内置）", "Claude Code（VS Code 扩展内置）"})
        self.assertIn("26.901.1", found["Codex（VS Code 扩展内置）"])
        self.assertEqual(probe(found["Claude Code（VS Code 扩展内置）"]), "2.1.266 (Claude Code)")
        self.assertEqual(ide_bundled_binaries(self.root / "nowhere"), {})
        (ext / "extensions.json").write_text("garbage")
        self.assertEqual(ide_bundled_binaries(self.root), {})

    def test_compare_ignores_new_and_vanished_entries(self) -> None:
        self.assertEqual(compare({}, {"Codex": "0.154.0"}), [])
        self.assertEqual(compare({"Codex": "0.153.4"}, {}), [])


if __name__ == "__main__":
    unittest.main()
