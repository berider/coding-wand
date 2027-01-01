
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONSOLE = HERE.parent
REPO = CONSOLE.parent
SRC = REPO / "src"
FAKES = REPO / "tests"
BACKENDS = ("claude", "codex", "antigravity")
FAKE_SCRIPTS = {"claude": "fake_claude.py", "codex": "fake_codex.py", "antigravity": "fake_agy.py"}
BIN_SETTINGS = {"claude": "WAND_CLAUDE_BIN", "codex": "WAND_CODEX_BIN", "antigravity": "WAND_ANTIGRAVITY_BIN"}
BOT_READY = re.compile(r"registered event queue|resuming event queue")


class PairError(RuntimeError):
    pass


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@dataclass
class Person:
    name: str
    role: str
    secret: str
    auth_user: int
    server_id: int
    roots: list[str] = field(default_factory=list)
    printed: str = ""


class Pair:
    def __init__(self, root: Path, *, fake_cli: bool, backends: tuple[str, ...] = BACKENDS,
                 fake_env: dict[str, str] | None = None, bot_env_file: Path | None = None,
                 service_settings: dict[str, object] | None = None, app_name: str | None = "我的魔杖",
                 language: str = "zh", python: str = sys.executable) -> None:
        self.root = Path(root).resolve()
        self.console_dir = self.root / "console"
        self.bot_dir = self.root / "bot"
        self.work = self.root / "work"
        self.home = self.root / "home"
        self.fake_cli = fake_cli
        self.backends = tuple(backends)
        self.fake_env = dict(fake_env or {})
        self.bot_env_file = bot_env_file
        self.service_settings = dict(service_settings or {})
        self.app_name = app_name
        self.language = language
        self.python = python
        self.service_log = self.root / "service.log"
        self.bot_log = self.root / "bot.log"
        self.service: subprocess.Popen | None = None
        self.bot: subprocess.Popen | None = None
        self.phone_port = 0
        self.bot_port = 0


    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.phone_port}"

    @property
    def auth_db(self) -> Path:
        return self.console_dir / "auth.sqlite3"

    def _tool_env(self) -> dict[str, str]:
        return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(self.home), "LANG": "C.UTF-8",
                "PYTHONPATH": str(CONSOLE), "PYTHONUNBUFFERED": "1"}

    def run(self, module: str, *args: str) -> str:
        done = subprocess.run([self.python, "-m", module, *args], env=self._tool_env(), cwd=str(self.root),
                              capture_output=True, text=True, timeout=60)
        if done.returncode != 0:
            raise PairError(f"python -m {module} {' '.join(args[:3])} … exited {done.returncode}: "
                            f"{done.stdout[-500:]}{done.stderr[-500:]}")
        return done.stdout

    def console_admin(self, command: str, *args: str) -> str:
        return self.run("zcb_console", command, "--dir", str(self.console_dir), *args)

    def auth_admin(self, *args: str) -> str:
        return self.run("zcb_auth", "--db", str(self.auth_db), "--app-name", self.app_name, *args)

    def setup(self) -> None:
        for path in (self.root, self.bot_dir, self.work, self.home):
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
        config = self.console_dir / "config.json"
        if not config.exists():
            phone, bot = free_port(), free_port()
            self.console_admin("init", "--public-origin", f"http://127.0.0.1:{phone}",
                               *(("--app-name", self.app_name) if self.app_name is not None else ()),
                               "--phone-port", str(phone), "--bot-port", str(bot), "--language", self.language)
        settings = json.loads(config.read_text(encoding="utf-8"))
        if any(settings.get(key) != value for key, value in self.service_settings.items()):
            settings.update(self.service_settings)
            config.write_text(json.dumps(settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        self.phone_port, self.bot_port = int(settings["phone_port"]), int(settings["bot_port"])
        if settings.get("language") in ("en", "zh"):
            self.language = settings["language"]
        if self.app_name is None:
            self.app_name = str(settings["app_name"])
        keyfile = self.bot_dir / "keyfile"
        if not keyfile.exists():
            shutil.copyfile(self.console_dir / "keyfile", keyfile)
            os.chmod(keyfile, 0o600)

    def add_person(self, name: str, role: str = "member", roots: list[str] | None = None) -> Person:
        roots = [str(self.work)] if roots is None else list(roots)
        shown = self.auth_admin("add-user", name, "--role", role)
        secret = re.search(r"secret=([A-Z2-7]+)", shown)
        if secret is None:
            raise PairError("add-user printed no otpauth address")
        auth_user = next((int(line.split()[0]) for line in self.auth_admin("list-users").splitlines()
                          if line.split()[1:2] == [name] and line.split()[0].isdigit()), None)
        if auth_user is None:
            raise PairError(f"list-users does not show {name}")
        printed = self.console_admin("add-person", "--auth-user", str(auth_user), "--name", name,
                                     *[arg for root in roots for arg in ("--root", root)])
        server_id = re.search(r"person (\d+):", printed)
        if server_id is None:
            raise PairError(f"add-person did not say the person's id: {printed!r}")
        return Person(name, role, secret.group(1), auth_user, int(server_id.group(1)), roots, shown)

    def people_ids(self) -> list[int]:
        return [int(line.split()[0]) for line in self.console_admin("list-people").splitlines()
                if line.split() and line.split()[0].isdigit()]

    def link(self, name: str) -> str:
        return self.auth_admin("link", name).strip().splitlines()[-1].strip()


    def _spawn(self, argv: list[str], env: dict[str, str], log: Path) -> subprocess.Popen:
        with open(log, "ab") as out:
            return subprocess.Popen(argv, cwd=str(self.root), env=env, stdin=subprocess.DEVNULL, stdout=out,
                                    stderr=subprocess.STDOUT, start_new_session=True)

    @staticmethod
    def _listening(port: int) -> bool:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
        except OSError:
            return False
        return True

    def start_service(self, timeout: float = 60.0) -> None:
        if self.service is not None and self.service.poll() is None:
            raise PairError("the service is running already")
        self.service = self._spawn([self.python, "-m", "zcb_console", "serve", "--dir", str(self.console_dir),
                                    "--insecure-cookies"], self._tool_env(), self.service_log)
        deadline = time.monotonic() + timeout
        while not (self._listening(self.phone_port) and self._listening(self.bot_port)):
            if self.service.poll() is not None or time.monotonic() > deadline:
                raise PairError("the service did not start:\n" + tail(self.service_log))
            time.sleep(0.05)

    def _fake_bin(self, backend: str) -> str:
        bin_dir = self.root / "bin"
        bin_dir.mkdir(exist_ok=True)
        agy_home = self.home / ".gemini" / "antigravity-cli"
        env = {"FAKE_CLAUDE_PROJECTS_DIR": str(self.home / ".claude" / "projects"),
               "FAKE_CODEX_HOME": str(self.home / ".codex"), "FAKE_AGY_HOME": str(agy_home), **self.fake_env}
        for path in (self.home / ".claude", self.home / ".codex", agy_home, self.home / "accounts"):
            path.mkdir(parents=True, exist_ok=True)
        lines = ["#!/bin/sh", *[f"export {key}={shlex.quote(value)}" for key, value in sorted(env.items())],
                 f"exec {shlex.quote(self.python)} {shlex.quote(str(FAKES / FAKE_SCRIPTS[backend]))} \"$@\""]
        target = bin_dir / backend
        target.write_text("\n".join(lines) + "\n", encoding="utf-8")
        target.chmod(0o755)
        return str(target)

    def bot_settings(self) -> dict[str, str]:
        settings = {
            "WAND_KEYFILE": str(self.bot_dir / "keyfile"),
            "WAND_ALLOWED_STREAM_IDS": "1",
            "WAND_ALLOWED_USER_IDS": ",".join(str(i) for i in self.people_ids()),
            "WAND_WORKSPACE_ROOTS": os.pathsep.join(self.workspace_roots()),
            "WAND_STATE_DIR": str(self.bot_dir / "state"),
            "WAND_DATA_DIR": str(self.bot_dir / "data"),
            "WAND_NATIVE_SLASH": "1",
            "WAND_CONSOLE_LINK": "1",
            "WAND_WATCH_UNITS": "",
            "WAND_DEFAULT_LANGUAGE": self.language,
        }
        if self.fake_cli:
            settings.update({
                "WAND_CLAUDE_HOME": str(self.home / ".claude"), "WAND_CLAUDE_ACCOUNTS_DIR": str(self.home / "accounts"),
                "WAND_CODEX_HOME": str(self.home / ".codex"),
                "WAND_ANTIGRAVITY_HOME": str(self.home / ".gemini" / "antigravity-cli"),
                "WAND_KEEPALIVE_DEFAULT_HOURS": "0",
            })
            for backend in BACKENDS:
                settings[BIN_SETTINGS[backend]] = self._fake_bin(backend) if backend in self.backends else ""
        else:
            for backend in BACKENDS:
                if backend not in self.backends:
                    settings[BIN_SETTINGS[backend]] = ""
        return settings

    def workspace_roots(self) -> list[str]:
        roots: list[str] = []
        for line in self.console_admin("list-people").splitlines():
            _, _, listed = line.partition("  roots ")
            roots += [root.strip() for root in listed.split(", ") if root.strip()]
        return list(dict.fromkeys(roots)) or [str(self.work)]

    def start_bot(self, timeout: float = 90.0) -> None:
        if self.bot is not None and self.bot.poll() is None:
            raise PairError("the Bot is running already")
        if self.fake_cli:
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(self.home), "LANG": "C.UTF-8",
                   "PYTHONUNBUFFERED": "1", "AGY_CLI_DISABLE_AUTO_UPDATE": "true"}
        else:
            env = dict(os.environ)
        env.update(self.bot_settings())
        env["PYTHONPATH"] = str(SRC)
        env_file = self.bot_env_file
        if env_file is None:
            env_file = self.bot_dir / "empty.env"
            env_file.write_text("", encoding="utf-8")
        started_at = self.bot_log.stat().st_size if self.bot_log.exists() else 0
        self.bot = self._spawn([self.python, "-m", "coding_wand", "--env-file", str(env_file), "listen"],
                               env, self.bot_log)
        deadline = time.monotonic() + timeout
        while True:
            with open(self.bot_log, "rb") as log:
                log.seek(started_at)
                if BOT_READY.search(log.read().decode("utf-8", "replace")):
                    return
            if self.bot.poll() is not None or time.monotonic() > deadline:
                raise PairError("the Bot did not start:\n" + tail(self.bot_log))
            time.sleep(0.1)

    @staticmethod
    def _stop(process: subprocess.Popen | None, grace: float) -> None:
        if process is None or process.poll() is not None:
            return
        process.send_signal(signal.SIGTERM)
        try:
            process.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=10)

    def stop_bot(self) -> None:
        self._stop(self.bot, 40)
        self.bot = None

    def stop_service(self) -> None:
        self._stop(self.service, 20)
        self.service = None

    def stop(self) -> None:
        for process in (self.bot, self.service):
            if process is not None and process.poll() is None:
                process.send_signal(signal.SIGTERM)
        self.stop_bot()
        self.stop_service()

    def logs(self, chars: int = 4000) -> str:
        return (f"--- service log (last {chars}) ---\n{tail(self.service_log, chars)}\n"
                f"--- bot log (last {chars}) ---\n{tail(self.bot_log, chars)}")


def tail(path: Path, chars: int = 4000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-chars:]
    except OSError as exc:
        return f"({path.name}: {exc})"


def reached(home: Path, text: str) -> bool:
    forms = (text, json.dumps(text)[1:-1])
    return any(form in path.read_text(encoding="utf-8", errors="replace") for path in home.rglob("*")
               if path.is_file() and path.stat().st_size < 4_000_000 for form in forms)


class OtherMachine(Pair):

    def __init__(self, pair: Pair, name: str) -> None:
        super().__init__(pair.root / f"machine-{name}", fake_cli=pair.fake_cli, backends=pair.backends,
                         fake_env=pair.fake_env, app_name=pair.app_name, language=pair.language, python=pair.python)
        self.main = pair
        self.name = name
        self.console_dir = pair.console_dir
        self.machine_id = 0

    def setup(self) -> None:
        for path in (self.root, self.bot_dir, self.work, self.home):
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
        settings = json.loads((self.console_dir / "config.json").read_text(encoding="utf-8"))
        self.phone_port, remote = int(settings["phone_port"]), int(settings.get("remote_bot_port") or 0)
        if not remote:
            raise PairError("the service has no remote_bot_port: a machine elsewhere has no way in")
        keyfile = self.bot_dir / "keyfile"
        if not keyfile.exists():
            said = self.console_admin("add-machine", self.name, "--keyfile", str(keyfile))
            found = re.search(r"machine (\d+):", said)
            if found is None:
                raise PairError(f"add-machine did not say the machine's id: {said!r}")
            self.machine_id = int(found.group(1))
            keyfile.write_text(re.sub(r"site=.*", f"site=http://127.0.0.1:{remote}", keyfile.read_text()))
        self.bot_port = remote

    def give_roots(self, person: Person, roots: list[str]) -> None:
        self.console_admin("add-person", "--auth-user", str(person.auth_user), "--name", person.name,
                           "--machine", self.name, *[arg for root in roots for arg in ("--root", root)])

    def workspace_roots(self) -> list[str]:
        return [str(self.work)]
