
from __future__ import annotations

import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import fake_extra_mcp
from coding_wand import __main__ as main_module
from coding_wand import antigravity_runner as ar
from coding_wand import extra_mcp
from coding_wand.claude_runner import ClaudeRunner
from coding_wand.codex_runner import CodexRunner, mcp_overrides
from coding_wand.config import Settings

PROVIDER_MODULE = '''\
from . import extra_mcp

extra_mcp.register(extra_mcp.Provider(
    server_name="toy", tool_names=("toy_look",), key_file_name="toy-key",
    declaration=lambda path: None if path is None else {"command": "toy", "args": [], "env": {}},
    request_digest=lambda: "0000000000000000",
))
'''
REGISTRATION = PROVIDER_MODULE.partition("\n\n")[2]
OTHER_MODULE = PROVIDER_MODULE.replace("toy", "other")
NEVER = "raise RuntimeError('not the provider: never imported')\n"
RACE = '''\
import json, sys, threading
from zcb_seam_race import extra_mcp as seam

sys.setswitchinterval(1e-6)
gate, answers = threading.Barrier(48), []

def ask():
    gate.wait()
    found = seam.provider()
    answers.append(None if found is None else found.server_name)

threads = [threading.Thread(target=ask) for _ in range(48)]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()
print(json.dumps({"answers": answers, "imports": seam.imports}))
'''


class DiscoveryTests(unittest.TestCase):

    def tree(self, name: str, modules: dict[str, str]) -> Path:
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        folder = root / name
        folder.mkdir()
        (folder / "__init__.py").write_text("", encoding="utf-8")
        shutil.copyfile(extra_mcp.__file__, folder / "extra_mcp.py")
        for module, source in modules.items():
            (folder / f"{module}.py").write_text(source, encoding="utf-8")
        return root

    def package(self, name: str, modules: dict[str, str]):
        root = self.tree(name, modules)
        sys.path.insert(0, str(root))
        self.addCleanup(sys.path.remove, str(root))
        self.addCleanup(lambda: [sys.modules.pop(key) for key in list(sys.modules) if key == name or key.startswith(name + ".")])
        return importlib.import_module(f"{name}.extra_mcp")

    @staticmethod
    def imported(name: str) -> list[str]:
        return sorted(key for key in sys.modules if key.startswith(name + "."))

    def test_a_tree_without_the_provider_module_answers_nothing(self) -> None:
        seam = self.package("zcb_seam_none", {"runner": NEVER, "toy_mcp": NEVER, "extra_mcp_providers": NEVER,
                                              "my_extra_mcp_provider": NEVER, "provider": NEVER})
        self.assertIsNone(seam.provider())
        self.assertIsNone(seam.key_file(Path("/config")))
        self.assertIsNone(seam.declaration(Path(__file__)))
        self.assertFalse(seam.offered(Path(__file__)))
        self.assertIsNone(seam.server_name())
        self.assertEqual(seam.tool_names(), ())
        self.assertEqual(seam.claude_tool_names(), ())
        self.assertFalse(seam.is_claude_tool("mcp__None__x"))
        self.assertFalse(seam.is_claude_tool("mcp____x"))
        self.assertEqual(seam.agy_tool_names(), frozenset())
        self.assertIsNone(seam.request_digest())
        self.assertEqual(self.imported("zcb_seam_none"), ["zcb_seam_none.extra_mcp"])

    def test_the_provider_module_next_to_the_seam_is_found_and_registers_itself(self) -> None:
        seam = self.package("zcb_seam_one", {"extra_mcp_provider": PROVIDER_MODULE})
        self.assertEqual(self.imported("zcb_seam_one"), ["zcb_seam_one.extra_mcp"])
        self.assertEqual(seam.server_name(), "toy")
        self.assertIn("zcb_seam_one.extra_mcp_provider", sys.modules)
        self.assertEqual(seam.key_file(Path("/config")), Path("/config/toy-key"))
        self.assertIsNone(seam.declaration(None))
        self.assertFalse(seam.offered(None))
        self.assertEqual(seam.declaration(Path("/config/toy-key")), {"command": "toy", "args": [], "env": {}})
        self.assertTrue(seam.offered(Path("/config/toy-key")))
        self.assertEqual(seam.tool_names(), ("toy_look",))
        self.assertEqual(seam.claude_tool_names(), ("mcp__toy__toy_look",))
        self.assertTrue(seam.is_claude_tool("mcp__toy__anything"))
        self.assertFalse(seam.is_claude_tool("mcp__toys__toy_look"))
        self.assertEqual(seam.agy_tool_names(), frozenset({"mcp_toy_toy_look"}))
        self.assertEqual(seam.request_digest(), "0000000000000000")

    def test_another_mcp_module_next_to_the_seam_is_never_imported(self) -> None:
        seam = self.package("zcb_seam_two", {"extra_mcp_provider": PROVIDER_MODULE, "other_mcp": OTHER_MODULE, "zzz_mcp": NEVER})
        self.assertEqual(seam.server_name(), "toy")
        self.assertEqual(seam.claude_tool_names(), ("mcp__toy__toy_look",))
        self.assertEqual(self.imported("zcb_seam_two"), ["zcb_seam_two.extra_mcp", "zcb_seam_two.extra_mcp_provider"])

    def test_a_provider_that_cannot_be_imported_is_an_error_not_no_provider(self) -> None:
        seam = self.package("zcb_seam_broken", {"extra_mcp_provider": "raise RuntimeError('broken provider')\n"})
        with self.assertRaisesRegex(RuntimeError, "broken provider"):
            seam.provider()
        with self.assertRaisesRegex(RuntimeError, "broken provider"):
            seam.server_name()

    def test_a_provider_that_imports_a_module_that_does_not_exist_is_an_error_too(self) -> None:
        cases = (("import zcb_no_such_module_anywhere\n", "zcb_no_such_module_anywhere"),
                 ("from .no_such_sibling import thing\n", "zcb_seam_missing1.no_such_sibling"),
                 ("from . import no_such_sibling\n", None))
        for number, (source, missing) in enumerate(cases):
            with self.subTest(source):
                seam = self.package(f"zcb_seam_missing{number}", {"extra_mcp_provider": source})
                for _again in range(2):
                    with self.assertRaises(ImportError) as caught:
                        seam.provider()
                    if missing is not None:
                        self.assertIsInstance(caught.exception, ModuleNotFoundError)
                        self.assertEqual(caught.exception.name, missing)

    def test_a_second_different_registration_is_an_error(self) -> None:
        seam = self.package("zcb_seam_again", {"extra_mcp_provider": PROVIDER_MODULE})
        first = seam.provider()
        seam.register(first)
        seam.register(replace(first))
        self.assertIs(seam.provider(), first)
        with self.assertRaisesRegex(RuntimeError, r"already has a provider \('toy'\); a second one \('other'\)"):
            seam.register(replace(first, server_name="other"))
        with self.assertRaisesRegex(RuntimeError, "already has a provider"):
            seam.register(replace(first, request_digest=lambda: "1111111111111111"))
        self.assertIs(seam.provider(), first)
        seam = self.package("zcb_seam_twice", {"extra_mcp_provider": PROVIDER_MODULE + REGISTRATION.replace("toy", "other")})
        with self.assertRaisesRegex(RuntimeError, "already has a provider"):
            seam.provider()

    def test_the_example_provider_in_the_development_document_works_as_written(self) -> None:
        document = Path(__file__).resolve().parent.parent / "docs" / "DEVELOPMENT.md"
        if not document.is_file():
            self.skipTest("no docs/DEVELOPMENT.md next to the tests (an installed copy)")
        blocks = document.read_text(encoding="utf-8").split("```python\n")[1:]
        (example,) = [block.split("```", 1)[0] for block in blocks if "extra_mcp.register(" in block]
        seam = self.package("zcb_seam_document", {"extra_mcp_provider": example})
        self.assertEqual((seam.server_name(), seam.tool_names(), seam.request_digest()),
                         ("glossary", ("glossary_lookup",), "glossary-tools-1"))
        self.assertEqual(seam.key_file(Path("/config")), Path("/config/glossary-token"))
        self.assertFalse(seam.offered(None))
        self.assertFalse(seam.offered(Path(tempfile.gettempdir()) / "zcb-no-such-directory" / "glossary-token"))
        declared = seam.declaration(Path(__file__))
        self.assertEqual(list(declared), ["command", "args", "env"])
        self.assertEqual(declared["env"], {"GLOSSARY_TOKEN_FILE": __file__})

    def test_many_threads_asking_first_at_once_all_get_the_provider(self) -> None:
        slow = ("import time\nfrom . import extra_mcp\n\n"
                "extra_mcp.imports = getattr(extra_mcp, 'imports', 0) + 1\ntime.sleep(0.3)\n" + REGISTRATION)
        root = self.tree("zcb_seam_race", {"extra_mcp_provider": slow})
        for attempt in range(3):
            done = subprocess.run([sys.executable, "-c", RACE], cwd=root, env={**os.environ, "PYTHONPATH": str(root)},
                                  capture_output=True, text=True, timeout=120)
            self.assertEqual(done.returncode, 0, (attempt, done.stderr))
            self.assertEqual(json.loads(done.stdout), {"answers": ["toy"] * 48, "imports": 1}, (attempt, done.stderr))


class CoreWiringTests(unittest.TestCase):

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.key = fake_extra_mcp.key_in(self.root)
        self.absent = self.root / "absent" / fake_extra_mcp.KEY_NAME

    def claude(self, key: Path | None, **more) -> ClaudeRunner:
        return ClaudeRunner(claude_bin="claude", projects_dir=self.root, logs_dir=self.root, allowed_dirs=("/w",),
                            extra_mcp_key=key, **more)

    def argv(self, key: Path | None, mode: str, **more) -> list[str]:
        return self.claude(key, **more).build_args(cli_session_id="s", resume=True, display_name=None, model=None,
                                                   permission_mode=mode)

    @staticmethod
    def allowed(args: list[str]) -> list[str]:
        return args[args.index("--allowedTools") + 1:args.index("--disallowedTools")]

    def test_claude_gets_the_server_and_its_tools_only_with_a_key(self) -> None:
        fake_extra_mcp.install(self)
        for mode in ("auto", "manual"):
            plain = self.argv(None, mode)
            self.assertNotIn("--mcp-config", plain)
            self.assertFalse([name for name in plain if name.startswith("mcp__")], plain)
            self.assertEqual(self.argv(self.absent, mode), plain)
            args = self.argv(self.key, mode)
            config = json.loads(args[args.index("--mcp-config") + 1])
            self.assertEqual(config, {"mcpServers": {"atlas": {
                "type": "stdio", "command": sys.executable, "args": ["-m", "atlas_server"],
                "env": {"PYTHONPATH": "/made/up", "ATLAS_KEY_FILE": str(self.key)}}}})
            self.assertEqual(self.allowed(args), [*self.allowed(plain), "mcp__atlas__atlas_search", "mcp__atlas__atlas_fetch"])
            rest = [value for index, value in enumerate(args)
                    if value != "--mcp-config" and args[index - 1] != "--mcp-config" and not value.startswith("mcp__atlas__")]
            self.assertEqual(rest, plain)
            self.assertNotIn("made-up-key", json.dumps(args))
        self.assertIn("Bash", self.allowed(self.argv(self.key, "auto")))
        self.assertNotIn("Bash", self.allowed(self.argv(self.key, "manual")))

    def test_claudes_manual_mode_keeps_the_servers_tools_from_the_configured_list(self) -> None:
        configured = ("Bash", "Read", "mcp__atlas__custom", "mcp__other__tool", "mcp__atlasx__tool")
        fake_extra_mcp.install(self)
        self.assertEqual(self.allowed(self.argv(None, "manual", allowed_tools=configured)), ["Read", "mcp__atlas__custom"])
        self.assertEqual(self.allowed(self.argv(self.key, "manual", allowed_tools=configured)),
                         ["Read", "mcp__atlas__custom", "mcp__atlas__atlas_search", "mcp__atlas__atlas_fetch"])
        self.assertEqual(self.allowed(self.argv(None, "auto", allowed_tools=configured)), list(configured))
        fake_extra_mcp.install(self, None)
        self.assertEqual(self.allowed(self.argv(self.key, "manual", allowed_tools=configured)), ["Read"])
        self.assertEqual(self.allowed(self.argv(self.key, "auto", allowed_tools=configured)), list(configured))

    def test_codex_gets_it_as_overrides_only_with_a_key(self) -> None:
        fake_extra_mcp.install(self)
        self.assertEqual(mcp_overrides(None), [])
        self.assertEqual(mcp_overrides(self.absent), [])
        expected = ["-c", f"mcp_servers.atlas.command={json.dumps(sys.executable)}",
                    "-c", 'mcp_servers.atlas.args=["-m", "atlas_server"]',
                    "-c", f'mcp_servers.atlas.env={{PYTHONPATH = "/made/up", ATLAS_KEY_FILE = {json.dumps(str(self.key))}}}']
        self.assertEqual(mcp_overrides(self.key), expected)

        def started(key: Path | None) -> list[str]:
            runner = CodexRunner(codex_bin="codex", codex_home=self.root, logs_dir=self.root, extra_mcp_key=key)
            with mock.patch("coding_wand.codex_runner._AppServer") as server:
                runner._spawn(str(self.root), autocompact=400_000)
            return server.call_args.args[0]

        limit = ["-c", "model_auto_compact_token_limit=400000"]
        self.assertEqual(started(self.key), ["codex", "app-server", "--stdio", *expected, *limit])
        self.assertEqual(started(None), ["codex", "app-server", "--stdio", *limit])
        fake_extra_mcp.install(self, None)
        self.assertEqual(mcp_overrides(self.key), [])
        self.assertEqual(started(self.key), ["codex", "app-server", "--stdio", *limit])

    def test_agy_gets_it_in_the_session_only_with_a_key(self) -> None:
        fake_extra_mcp.install(self)
        self.assertEqual(ar.mcp_servers(None), [])
        self.assertEqual(ar.mcp_servers(self.absent), [])
        expected = [{"name": "atlas", "command": sys.executable, "args": ["-m", "atlas_server"],
                     "env": [{"name": "PYTHONPATH", "value": "/made/up"}, {"name": "ATLAS_KEY_FILE", "value": str(self.key)}]}]
        self.assertEqual(ar.mcp_servers(self.key), expected)
        self.assertEqual(ar.session_params({"cwd": "/w"}, ar.mcp_servers(self.key)),
                         {"cwd": "/w", "mcpServers": expected, "_meta": {"antigravity": {"eagerMcpServers": ["atlas"]}}})
        fake_extra_mcp.install(self, None)
        self.assertEqual(ar.mcp_servers(self.key), [])
        self.assertEqual(ar.session_params({"cwd": "/w"}, ar.mcp_servers(self.key)), {"cwd": "/w", "mcpServers": []})

    def test_without_a_provider_claude_gets_nothing_even_with_a_key_file_there(self) -> None:
        fake_extra_mcp.install(self, None)
        for mode in ("auto", "manual"):
            with_file, without = self.argv(self.key, mode), self.argv(None, mode)
            self.assertEqual(with_file, without)
            self.assertNotIn("--mcp-config", with_file)
            self.assertFalse([name for name in with_file if name.startswith("mcp__")], with_file)

    def listen_until_the_executor(self) -> list[Path | None]:
        class Reached(Exception):
            pass

        config = self.root / "config"
        settings = replace(
            Settings.from_env({
                "WAND_KEYFILE": str(config / "keyfile"), "WAND_ALLOWED_USER_IDS": "8", "WAND_ALLOWED_STREAM_IDS": "4",
                "WAND_WORKSPACE_ROOTS": str(self.root), "WAND_STATE_DIR": str(self.root / "state"),
                "WAND_DATA_DIR": str(self.root / "data"), "WAND_CLAUDE_HOME": str(self.root / "claude"),
                "WAND_CLAUDE_ACCOUNTS_DIR": str(self.root / "accounts"), "WAND_CODEX_HOME": str(self.root / "codex"),
                "WAND_ANTIGRAVITY_HOME": str(self.root / "agy"),
            }),
            claude_bin="claude", codex_bin="codex", antigravity_bin="agy",
        )
        with mock.patch.object(main_module, "StateStore"), \
                mock.patch.object(main_module, "connect", return_value=(mock.Mock(), frozenset(), frozenset())), \
                mock.patch.object(main_module, "note_edit_limit"), \
                mock.patch.object(main_module, "load_pricing", return_value=None), \
                mock.patch.object(main_module, "list_accounts", return_value=[]), \
                mock.patch.object(main_module, "active_account", return_value="login"), \
                mock.patch.object(main_module, "ClaudeRunner") as claude, \
                mock.patch.object(main_module, "CodexRunner") as codex, \
                mock.patch.object(main_module, "AntigravityRunner") as agy, \
                mock.patch.object(main_module, "TurnExecutor", side_effect=Reached):
            with self.assertRaises(Reached):
                main_module._listen(settings, None)
        return [built.call_args.kwargs["extra_mcp_key"] for built in (claude, codex, agy)]

    def test_the_entry_point_names_the_providers_key_file_next_to_the_keyfile(self) -> None:
        fake_extra_mcp.install(self)
        self.assertEqual(self.listen_until_the_executor(), [self.root / "config" / "atlas-key"] * 3)
        fake_extra_mcp.install(self, None)
        self.assertEqual(self.listen_until_the_executor(), [None, None, None])

    def test_the_start_logs_whether_there_is_such_a_server_and_whether_its_key_file_is_there(self) -> None:
        def said() -> list[str]:
            with self.assertLogs("coding_wand", level="INFO") as logs:
                self.listen_until_the_executor()
            return [line for line in logs.output if "extra MCP server" in line]

        fake_extra_mcp.install(self)
        self.assertEqual(said(), ["INFO:coding_wand:extra MCP server: atlas, not offered (key file atlas-key is not there)"])
        (self.root / "config").mkdir()
        key = fake_extra_mcp.key_in(self.root / "config")
        self.assertEqual(said(), ["INFO:coding_wand:extra MCP server: atlas, offered to every backend "
                                  "(key file atlas-key is there)"])
        key.write_text("", encoding="utf-8")
        self.assertEqual(said(), ["INFO:coding_wand:extra MCP server: atlas, not offered (key file atlas-key is there)"])
        fake_extra_mcp.install(self, None)
        self.assertEqual(said(), ["INFO:coding_wand:extra MCP server: none in this tree"])


if __name__ == "__main__":
    unittest.main()
