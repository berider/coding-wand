from __future__ import annotations

import contextlib
import json
import os
import pwd
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path[:0] = [str(REPO / "console"), str(REPO / "src")]

HOST = "console.example.org"
ME = pwd.getpwuid(os.getuid()).pw_name
SCRIPTS = ("install.sh", "uninstall.sh", "layout.sh", "console-admin", "release.sh")
ROOTS = ("install.sh", "uninstall.sh", "console-admin", "release.sh")
UNITS = ("coding-wand-console.service", "coding-wand-console-bot.service", "coding-wand-console-firewall.service",
         "coding-wand-console-release.service", "coding-wand-console-release.path")
SECRET = "made-up-key-0123456789"
EXISTING_CONFIG = f"""# made up for the tests
WAND_ALLOWED_USER_IDS=8
WAND_OWNER_USER_ID=8
WAND_ALLOWED_STREAM_IDS=4
export WAND_WORKSPACE_ROOTS="/srv/made-up-work,/srv/made-up-notes"
WAND_DEFAULT_LANGUAGE=zh
WAND_CLAUDE_HOME=/srv/made-up-home/.claude
WAND_ANTIGRAVITY_PROXY=http://made-up-proxy.example.org:3128
GEMINI_API_KEY={SECRET}
WAND_WATCH_UNITS=made-up-backup.service,made-up-sync.service
WAND_MAX_CONCURRENT_TURNS=4
WAND_MAX_UPLOAD_MB=90
WAND_STATE_DIR=/srv/made-up-state
WAND_KEYFILE=/srv/made-up-keyfile
WAND_CONSOLE_REPO=/srv/made-up-elsewhere
OTHER_THING=made-up-other
"""
PRINTED_NEVER = (SECRET, "made-up-work", "made-up-notes", "made-up-proxy", "made-up-home", "made-up-backup",
                 "made-up-sync", "made-up-state", "made-up-keyfile", "made-up-other", "made-up-drop-in",
                 "made-up-elsewhere")
ZEROS = "0" * 40
ASKED_ONLY = (r"^(systemctl is-active (--quiet )?\S+|systemctl is-enabled \S+|systemctl show -p (DropInPaths|LoadState) --value \S+"
              r"|ss -ltnH sport = :\d+)$")
PATH_LINE = r'(?m)^export PATH="([^"\n]+)"$'


def with_stand_ins(text: str, *directories: Path, then: str | None = None) -> str:
    text, count = re.subn(PATH_LINE, lambda match: 'export PATH="%s"' % os.pathsep.join(
        [*map(str, directories), then or match.group(1)]), text)
    assert count == 1, "a script has exactly one PATH line"
    return text


def run(argv: list[str], *, env: dict[str, str] | None = None, cwd: str = "/",
        input: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=120, cwd=cwd, env=env, check=False,
                          **({"stdin": subprocess.DEVNULL} if input is None else {"input": input}))


@contextlib.contextmanager
def signals_as_the_unit_has_them():
    kept = {number: signal.signal(number, signal.SIG_DFL) for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for number, handler in kept.items():
            signal.signal(number, handler)


def layout() -> dict[str, str]:
    names = re.findall(r"(?m)(?:^|;\s*)([A-Z_0-9]+)=", (HERE / "layout.sh").read_text(encoding="utf-8"))
    script = f'. "{HERE}/layout.sh"; ' + "; ".join(f'printf "%s=%s\\n" {name} "${name}"' for name in names)
    done = run(["bash", "-c", script])
    assert done.returncode == 0, done.stderr
    return dict(line.split("=", 1) for line in done.stdout.splitlines())


def unit(text: str) -> dict[str, list[tuple[str, str]]]:
    sections: dict[str, list[tuple[str, str]]] = {}
    current = None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            current = sections.setdefault(line.strip("[]"), [])
        else:
            key, _, value = line.partition("=")
            current.append((key, value))
    return sections


def values(section: list[tuple[str, str]], key: str) -> list[str]:
    return [value for name, value in section if name == key]


def megabytes(text: str) -> int:
    assert text.endswith("M"), text
    return int(text[:-1])


def code(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))

PROGRAM = {
    "src/coding_wand/__init__.py": b"",
    "src/coding_wand/__main__.py": b"""import sys
if sys.argv[1:2] == ["--env-file"]:
    if "ZCB_MADE_UP_REFUSED=" in open(sys.argv[2], encoding="utf-8").read():
        sys.exit(2)
""",
    "src/coding_wand/console_link.py": b"# made up: the Bot's end of the link\n",
    "tools/audit_cli.py": b"# made up: the check of a new CLI's parameters, which `/upgrade <cli>` runs\n",
    "console/zcb_console/__init__.py": b"",
    "console/zcb_console/server.py": b"# made up: the service\n",
    "console/zcb_console/__main__.py": b"""import json, pathlib, sys
words = sys.argv[1:]
if words[:1] == ["init"]:
    where = pathlib.Path(words[words.index("--dir") + 1])
    made = {"public_origin": words[words.index("--public-origin") + 1],
            "phone_port": int(words[words.index("--phone-port") + 1]),
            "language": words[words.index("--language") + 1] if "--language" in words else "en"}
    if "--no-local-bot" in words:
        made["local_bot"] = False
    else:
        made["bot_port"] = int(words[words.index("--bot-port") + 1])
        (where / "keyfile").write_text("[api]\\nemail=console-bot@example.invalid\\nkey=made-up-key-of-the-bot\\nsite=http://%s:%d\\n"
                                       % (words[words.index("--bot-host") + 1], made["bot_port"]))
    (where / "config.json").write_text(json.dumps(made))
""",
    "console/zcb_console/static/index.html": b"<p>made up: the page</p>\n",
    "console/zcb_auth/__init__.py": b"",
    "console/zcb_auth/__main__.py": b"# made up: the login module\n",
}


def installer_for_tests(tmp: Path) -> dict[str, bytes]:
    files = {}
    for path in sorted(HERE.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts or path.name.startswith("test_"):
            continue
        files[f"deploy/console/{path.relative_to(HERE)}"] = path.read_bytes()
    files["deploy/console/install.sh"] = install_for_tests(
        files["deploy/console/install.sh"].decode("utf-8"), tmp).encode("utf-8")
    files["deploy/console/release.sh"] = release_for_tests(
        files["deploy/console/release.sh"].decode("utf-8"), tmp).encode("utf-8")
    files["deploy/console/uninstall.sh"] = with_stand_ins(
        files["deploy/console/uninstall.sh"].decode("utf-8"), Path("$ZCB_TEST_MACHINE/own-stubs"), tmp / "root-stubs",
        tmp / "stubs", then="/usr/bin:/bin").encode("utf-8")
    places = files["deploy/console/layout.sh"].decode("utf-8")
    places, count = re.subn(r'(?m)^(OPT|VAR|UNIT_DIR|NGINX_SITE|NGINX_LINK|ACME_WEBROOT|ADMIN|LOCK)="(/[^"\n]*)"',
                            lambda match: f'{match.group(1)}="$ZCB_TEST_MACHINE{match.group(2)}"', places)
    assert count == (8 if re.search(r'(?m)^ACME_WEBROOT="/', files["deploy/console/layout.sh"].decode("utf-8")) else 7), count
    places, count = re.subn(r"\bPHONE_PORT=(\d+)", r"PHONE_PORT=${ZCB_TEST_PHONE_PORT:-\1}", places)
    assert count == 1, count
    places, count = re.subn(r"\bREMOTE_PORT=(\d+)", r"REMOTE_PORT=${ZCB_TEST_REMOTE_PORT:-\1}", places)
    assert count == 1, count
    places, count = re.subn(r"\bBOT_PORT=(\d+)", r"BOT_PORT=${ZCB_TEST_BOT_PORT:-\1}", places)
    assert count == 1, count
    files["deploy/console/layout.sh"] = places.encode("utf-8")
    return files


def install_for_tests(text: str, tmp: Path, commit: str | None = None) -> str:
    text = with_stand_ins(text, Path("$ZCB_TEST_MACHINE/own-stubs"), tmp / "root-stubs", tmp / "stubs", then="/usr/bin:/bin")
    text, count = re.subn(r'(?m)^PINNED_UNDER="/run"$', 'PINNED_UNDER="$ZCB_TEST_MACHINE/run"', text)
    assert count == 1, "install.sh has exactly one PINNED_UNDER= line"
    text, count = re.subn(r'(?m)^INSTALLED="(/[^"\n]+)"$', r'INSTALLED="$ZCB_TEST_MACHINE\1"', text)
    assert count == 1, "install.sh has exactly one INSTALLED= line"
    text, count = re.subn(r'(?m)^CERT_DIR="(/[^"\n]+)"$', r'CERT_DIR="$ZCB_TEST_MACHINE\1"', text)
    assert count == 1, "install.sh has exactly one CERT_DIR= line"
    text, count = re.subn(r'(?m)^UNPRIVILEGED_FROM="/[^"\n]+"$', 'UNPRIVILEGED_FROM="$ZCB_TEST_MACHINE/unprivileged-port-start"', text)
    assert count == 1, "install.sh has exactly one UNPRIVILEGED_FROM= line"
    if commit is not None:
        text, count = re.subn(r'(?m)^COMMIT="[0-9a-f]{40}"$', f'COMMIT="{commit}"', text)
        assert count == 1, "install.sh has exactly one COMMIT= line"
    return text


def release_for_tests(text: str, tmp: Path) -> str:
    text = with_stand_ins(text, Path("$ZCB_TEST_MACHINE/own-stubs"), tmp / "root-stubs", tmp / "stubs", then="/usr/bin:/bin")
    text, count = re.subn(r'(?m)^COPIES="/run"$', 'COPIES="$ZCB_TEST_MACHINE/run"', text)
    assert count == 1, "release.sh has exactly one COPIES= line"
    text, count = re.subn(r'(?m)^(INSTALLER_SECONDS|INSTALLER_GRACE_SECONDS)=(\d+)$', r'\1=${ZCB_TEST_\1:-\2}', text)
    assert count == 2, "release.sh says how long an installer may take in two lines"
    text, count = re.subn(r'env -i PATH="\$PATH" /bin/bash', 'env -i PATH="$PATH" ZCB_TEST_MACHINE="$ZCB_TEST_MACHINE" '
                          'ZCB_TEST_PHONE_PORT="${ZCB_TEST_PHONE_PORT:-}" '
                          '${ZCB_TEST_REMOTE_PORT:+ZCB_TEST_REMOTE_PORT="$ZCB_TEST_REMOTE_PORT"} '
                          '${ZCB_TEST_BOT_PORT:+ZCB_TEST_BOT_PORT="$ZCB_TEST_BOT_PORT"} /bin/bash', text)
    assert count == 1, "release.sh starts the installer in exactly one place"
    return text


GIT_ENV = {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "LANG": "C.UTF-8", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_AUTHOR_NAME": "test", "GIT_AUTHOR_EMAIL": "test@example.org",
           "GIT_COMMITTER_NAME": "test", "GIT_COMMITTER_EMAIL": "test@example.org"}


def git(repo: Path, *argv: str) -> bytes:
    done = subprocess.run(["git", "-C", str(repo), *argv], capture_output=True, timeout=120, env=GIT_ENV,
                          stdin=subprocess.DEVNULL, check=False)
    assert done.returncode == 0, (argv, done.stderr)
    return done.stdout


def committed(repo: Path, files: dict[str, bytes], *, executable: tuple[str, ...] = ()) -> str:
    if not (repo / ".git").exists():
        repo.mkdir(parents=True, exist_ok=True)
        git(repo, "init", "-q")
    for name, content in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_bytes(content)
        (repo / name).chmod(0o755 if name in executable else 0o644)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "made up")
    return git(repo, "rev-parse", "HEAD").decode().strip()


def tree_of(directory: Path) -> dict[str, tuple[str, bytes | None]]:
    found: dict[str, tuple[str, bytes | None]] = {}
    for path in sorted(directory.rglob("*")):
        mode = path.lstat().st_mode
        kind = "link" if path.is_symlink() else "dir" if path.is_dir() else "file" if path.is_file() else "other"
        found[str(path.relative_to(directory))] = (f"{kind} {mode & 0o7777:o}",
                                                   path.read_bytes() if kind == "file" else None)
    return found


LYING_GIT = r"""
import subprocess, sys
way, target, repo = sys.argv[1:4]
real = subprocess.Popen(["/usr/bin/git", "-C", repo, "cat-file", "--batch"], stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE)
out = sys.stdout.buffer
for line in sys.stdin.buffer:
    name = line.strip().decode()
    real.stdin.write(line)
    real.stdin.flush()
    fields = real.stdout.readline().split()
    body = real.stdout.read(int(fields[2]) + 1)[:-1] if len(fields) == 3 else b""
    if name != target:
        out.write(b" ".join(fields) + b"\n" + (body + b"\n" if len(fields) == 3 else b""))
    elif way == "other":        # other bytes under the object's name, in the right form and with the right length
        body = open(sys.argv[4], "rb").read()
        out.write(b"%s %s %d\n" % (fields[0], fields[1], len(body)) + body + b"\n")
    elif way == "missing":
        out.write(name.encode() + b" missing\n")
    elif way == "short":
        out.write(b"%s %s %d\n" % (fields[0], fields[1], len(body) + 100) + body)
        break
    elif way == "huge":
        out.write(b"%s %s %d\n" % (fields[0], fields[1], 10 ** 12))
    elif way == "words":
        out.write(b"made up, and nothing git says\n")
    elif way == "sha256":
        out.write(name.encode() + b"0" * 24 + b" " + fields[1] + b" %d\n" % len(body) + body + b"\n")
    elif way == "silent":
        break
    elif way == "asleep":       # the right beginning, and then nothing for a while
        out.write(b"%s %s %d\n" % (fields[0], fields[1], len(body)) + body[:1])
        out.flush()
        __import__("time").sleep(3)
    out.flush()
"""


SITE_LOG = "/var/log/nginx/coding-wand-console.error.log"


def ports_back_by_hand(now: tuple[int, int, int], before: tuple[int, int, int], config: str, keyfile: str) -> list[str]:
    names = ("phone_port", "bot_port", "remote_bot_port")
    program = "; ".join(f's/"{name}": {new}\\b/"{name}": {old}/' for name, new, old in zip(names, now, before))
    return [f"sudo sed -i '{program}' {config}",
            f"sudo sed -i 's|^site=http://127.0.0.1:{now[1]}$|site=http://127.0.0.1:{before[1]}|' {keyfile}"]


def private(site: str, prefix: Path) -> str:
    return site.replace(f"/etc/letsencrypt/live/{HOST}", f"{prefix}/cert").replace(SITE_LOG, f"{prefix}/site-error.log")


class Fixture(unittest.TestCase):

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="zcb-console-deploy-test."))
        cls.addClassCleanup(shutil.rmtree, cls.tmp, ignore_errors=True)
        cls.config = cls.tmp / "config.env"
        cls.config.write_text(EXISTING_CONFIG, encoding="utf-8")
        cls.calls = cls.tmp / "calls"
        stubs = cls.tmp / "stubs"
        stubs.mkdir()
        (stubs / "systemctl").write_text(f'''#!/bin/bash
at="${{ZCB_TEST_MACHINE:-{cls.tmp}}}"
echo "systemctl $*" >> "$at/calls"
verb="$1"; shift
quiet=no; if [ "${{1:-}}" = --quiet ]; then quiet=yes; shift; fi
case "$verb" in
    is-active)
        state=inactive
        if [ -e "$at/active" ] || [ -e "$at/active-$1" ]; then state=active; fi
        if [ -e "$at/state-$1" ]; then state="$(cat "$at/state-$1")"; fi
        [ "$quiet" = yes ] || echo "$state"
        [ "$state" = active ]; exit $? ;;
    is-enabled)
        if [ -e "$at/enabled-$1" ]; then echo enabled; exit 0; fi
        echo disabled; exit 1 ;;
    show)
        if [ "$1 $2" = "-p MainPID" ]; then cat "$at/main-pid-${{@: -1}}" 2>/dev/null || echo 0; exit 0; fi
        if [ "$1 $2" = "-p LoadState" ]; then
            if [ -e "$at/missing-${{@: -1}}" ]; then echo not-found; else echo loaded; fi; exit 0
        fi
        if [ -e "$at/dropins" ]; then cat "$at/dropins"; else echo; fi; exit 0 ;;
    start|restart)
        for unit in "$@"; do touch "$at/active-$unit"; echo 4242 > "$at/main-pid-$unit"; done; touch "$at/listening" ;;
    stop)
        for unit in "$@"; do rm -f "$at/active-$unit" "$at/main-pid-$unit"; done; rm -f "$at/listening" ;;
esac
exit 0
''', encoding="utf-8")
        (stubs / "ss").write_text(
            f'#!/bin/bash\nat="${{ZCB_TEST_MACHINE:-{cls.tmp}}}"\necho "ss $*" >> "$at/calls"\n'
            f'if [ -e "$at/listening" ]; then pid="$(cat "$at/listening")"; '
            f'echo "LISTEN 0 5 127.0.0.1:1 0.0.0.0:* users:((\\"python3\\",pid=${{pid:-4242}},fd=3))"; fi\n'
            f'if [ -e "$at/taken" ] && [[ "$*" == *":$(cat "$at/taken")" ]]; then '
            f'echo "LISTEN 0 5 127.0.0.1:$(cat "$at/taken") 0.0.0.0:* users:((\\"other\\",pid=999,fd=3))"; fi\n'
            f'for rows in "$at"/rows-*; do if [ -e "$rows" ] && [[ "$*" == *":${{rows##*-}}" ]]; then cat "$rows"; fi; done\n',
            encoding="utf-8")
        for stub in stubs.iterdir():
            stub.chmod(0o755)
        cls.stubs = stubs
        cls.env = {"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", "/"), "LANG": "C.UTF-8"}
        cls.commit = cls.repository("repo", link=True)
        cls.commit_without_link = cls.repository("repo-without-link", link=False)
        cls.installer = cls.copy_with_commit("installer", cls.commit)
        cls.out = cls.tmp / "rendered"
        cls.rendering = cls.render(cls.out)
        cls.out_only = cls.tmp / "rendered-only-bot"
        cls.rendering_only = cls.render(cls.out_only, "--only-bot")
        cls.layout = layout()
        cls.existing = cls.layout["EXISTING_UNIT"]

    @classmethod
    def render(cls, out: Path, *more: str, config: Path | None = None) -> subprocess.CompletedProcess:
        done = run(["bash", str(HERE / "install.sh"), "--host", HOST, "--render", str(out), "--bot-user", ME,
                    "--bot-config", str(config or cls.config), "--acme-webroot", layout()["ACME_WEBROOT"], *more],
                   env=cls.env)
        assert done.returncode == 0, done.stderr
        return done

    def system(self, **files: str) -> None:
        for name, content in files.items():
            path = self.tmp / name.replace("UNIT", self.existing)
            path.write_text(content, encoding="utf-8")
            self.addCleanup(path.unlink, missing_ok=True)

    @classmethod
    def repository(cls, name: str, *, link: bool) -> str:
        cls.version_files = {**PROGRAM, **installer_for_tests(cls.tmp)}
        return committed(cls.tmp / name, {path: content for path, content in cls.version_files.items()
                                          if link or not path.endswith("console_link.py")})

    @classmethod
    def copy_with_commit(cls, name: str, commit: str) -> Path:
        copy = cls.tmp / name
        shutil.copytree(HERE, copy, ignore=shutil.ignore_patterns("__pycache__", "test_*"))
        script = copy / "install.sh"
        text, count = re.subn(r'^COMMIT="[0-9a-f]{40}"$', f'COMMIT="{commit}"', script.read_text(encoding="utf-8"),
                              flags=re.M)
        assert count == 1, "install.sh has exactly one COMMIT= line"
        script.write_text(with_stand_ins(text, cls.stubs), encoding="utf-8")
        (copy / "resolves_here.py").write_text('print("the stand-in resolver was asked"); raise SystemExit(1)\n',
                                               encoding="utf-8")
        return copy

    def check(self, *more: str, installer: Path | None = None, repo: str = "repo", venv: str | None = None,
              config: Path | None = None, site: str = "--no-site") -> subprocess.CompletedProcess:
        self.calls.unlink(missing_ok=True)
        argv = ["bash", str((installer or self.installer) / "install.sh"), "--host", HOST, "--check", site,
                "--bot-user", ME, "--repo", str(self.tmp / repo), "--venv", venv or str(self.venv()),
                "--bot-config", str(config or self.config), *more]
        return run([word for word in argv if word], env=self.env)

    def venv(self) -> Path:
        here = Path(sys.executable).parent.parent
        if not (here / "pyvenv.cfg").is_file() or run([sys.executable, "-c", "import PIL, pygments"]).returncode != 0:
            self.skipTest("these tests do not run in a virtual environment with the Bot's packages")
        return here

    def asked(self) -> list[str]:
        return self.calls.read_text(encoding="utf-8").splitlines() if self.calls.exists() else []

    def rendered(self, name: str, *, only_bot: bool = False) -> str:
        return ((self.out_only if only_bot else self.out) / name).read_text(encoding="utf-8")


class Scripts(unittest.TestCase):
    def test_every_script_parses(self) -> None:
        for name in SCRIPTS:
            done = run(["bash", "-n", str(HERE / name)])
            self.assertEqual(done.returncode, 0, f"{name}: {done.stderr}")
        for name in ("resolves_here.py", "agy_hook_out.py", "pinned_tree.py", "release_files.py"):
            compile((HERE / name).read_text(encoding="utf-8"), name, "exec")

    def test_shell_manners(self) -> None:
        for name in ROOTS:
            text = code((HERE / name).read_text(encoding="utf-8"))
            self.assertIn("set -euo pipefail", text, name)
            self.assertNotRegex(text, r"\beval\b", name)
            self.assertNotRegex(text, r"(?m)^\s*(sudo|curl\s[^|]*\|\s*(ba)?sh|pip|apt|apt-get|npm)\s", name)
            self.assertNotRegex(text, r"/tmp/[A-Za-z]", f"{name}: temporary files come from mktemp")

    def test_roots_own_path(self) -> None:
        lines = set()
        for name in ROOTS:
            script = code((HERE / name).read_text(encoding="utf-8"))
            (line,) = re.findall(PATH_LINE, script)
            lines.add(line)
            before = script[:script.index('export PATH="')].split("\n")
            self.assertEqual([word for word in before if word.strip()], ["set -euo pipefail"], name)
        (line,) = lines
        self.assertEqual(line, "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/snap/bin")
        with tempfile.TemporaryDirectory(prefix="zcb-console-deploy-test.") as tmp:
            planted, called = Path(tmp, "planted"), Path(tmp, "called")
            planted.mkdir()
            for tool in ("id getent cut dirname awk cat tr grep seq stat env mktemp mkdir rm chmod mv cmp install tar "
                         "find sort sha256sum flock runuser systemctl ss python3 git nft nginx sed head cp basename").split():
                (planted / tool).write_text(f'#!/bin/bash\necho "$0" >> "{called}"\nexit 97\n', encoding="utf-8")
                (planted / tool).chmod(0o755)
            env = {"PATH": f"{planted}:/usr/bin:/bin", "HOME": tmp, "LANG": "C.UTF-8"}
            Path(tmp, "config.env").write_text("WAND_WORKSPACE_ROOTS=/srv/made-up-work\n", encoding="utf-8")
            done = run(["bash", str(HERE / "install.sh"), "--host", HOST, "--render", f"{tmp}/out", "--bot-user", ME,
                        "--bot-config", f"{tmp}/config.env"], env=env)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("WAND_WORKSPACE_ROOTS=/srv/made-up-work", Path(tmp, "out", "bot.env").read_text(encoding="utf-8"))
            if os.getuid() != 0:
                self.assertIn("run this as root", run(["bash", str(HERE / "uninstall.sh")], env=env).stderr)
                self.assertIn("run this with sudo", run(["bash", str(HERE / "console-admin"), "list-users"], env=env).stderr)
                self.assertIn("run this with sudo", run(["bash", str(HERE / "console-admin"), "install"], env=env).stderr)
                for words in (["--request"], ["--version", "5e" * 20], []):
                    self.assertIn("run this as root", run(["bash", str(HERE / "release.sh"), *words], env=env).stderr)
            self.assertEqual(run(["bash", str(HERE / "release.sh"), "--help"], env=env).returncode, 0)
            self.assertEqual(run(["bash", str(HERE / "console-admin"), "help"], env=env).returncode, 0)
            self.assertEqual(run(["bash", str(HERE / "install.sh"), "--help"], env=env).returncode, 0)
            self.assertFalse(called.exists(), called.read_text(encoding="utf-8") if called.exists() else "")

    def test_nothing_of_a_real_place_is_written_down(self) -> None:
        files = [path for path in HERE.iterdir() if path.is_file() and not path.name.startswith("test_")]
        for path in files:
            if not path.exists():
                continue
            text = path.read_text(encoding="utf-8")
            self.assertEqual(set(re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text)) - {"127.0.0.1", "0.0.0.0"}, set(), path.name)
            self.assertNotRegex(text, r"/home/[a-z]", path.name)
            names = set(re.findall(r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|net|org|cn|io|dev)\b", text))
            self.assertEqual({name for name in names if not name.endswith("example.org")}, set(), path.name)

    def test_no_call_that_may_not_answer_waits_for_ever(self) -> None:
        script = code((HERE / "install.sh").read_text(encoding="utf-8"))
        for call in (r"timeout -k 5 20 /usr/bin/python3 -I -c '\nimport sys, urllib.error, urllib.request",
                     r"timeout -k 5 15 openssl s_client -connect 127\.0\.0\.1:443",
                     r"as_service timeout -k 5 30 env PYTHONPATH=\S+ /usr/bin/python3 -m zcb_console \\\n\s+list-people",
                     r"timeout -k 30 5m certbot certonly"):
            self.assertRegex(script, call)
        for bare in (r"(?<!timeout -k 5 15 )openssl s_client", r"(?<!timeout -k 30 5m )certbot certonly",
                     r"(?<!-k 5 20 )/usr/bin/python3 -I -c '\nimport sys, urllib"):
            self.assertNotRegex(script, bare)
        self.assertIn('print("none")\' "$1" || echo none', script)

    def test_the_templates_are_all_filled_by_the_installer(self) -> None:
        installer = (HERE / "install.sh").read_text(encoding="utf-8")
        known = set(re.findall(r"//@([A-Z0-9_]+)@/", installer))
        for mark in ("MACHINES", "NO_MACHINES", "OWN_ACME", "HIDE"):
            self.assertIn(f'[[ "$line" == @{mark}@* ]]', installer)
            self.assertIn(f'line="${{line#@{mark}@}}"', installer)
            known.add(mark)
        for path in HERE.glob("*.in"):
            used = set(re.findall(r"@([A-Z0-9_]+)@", path.read_text(encoding="utf-8")))
            self.assertEqual(used - known, set(), path.name)


class Rendered(Fixture):
    def test_nothing_is_left_to_fill_in_and_no_value_is_printed(self) -> None:
        for name in (*UNITS, "firewall.nft", "nginx-site.conf", "bot.env"):
            self.assertNotRegex(self.rendered(name), r"@[A-Z0-9_]+@", name)
            self.assertNotRegex(self.rendered(name, only_bot=True), r"@[A-Z0-9_]+@", name)
        for rendering in (self.rendering, self.rendering_only):
            for value in PRINTED_NEVER:
                self.assertNotIn(value, rendering.stdout + rendering.stderr)

    def test_the_bots_settings(self) -> None:
        from coding_wand.config import load_env_file
        from zcb_console.config import FIRST_PERSON_ID, STREAM_ID

        text = self.rendered("bot.env")
        settings = load_env_file(self.out / "bot.env")
        etc, bot_dir = self.layout["ETC"], self.layout["BOT_DIR"]
        self.assertEqual(settings["WAND_KEYFILE"], f"{etc}/keyfile")
        self.assertEqual(settings["WAND_ALLOWED_STREAM_IDS"], str(STREAM_ID))
        ids = [int(word) for word in settings["WAND_ALLOWED_USER_IDS"].split(",")]
        self.assertEqual(ids, list(range(FIRST_PERSON_ID, int(self.layout["PEOPLE_LAST"]) + 1)))
        self.assertEqual(settings["WAND_STATE_DIR"], f"{bot_dir}/state")
        self.assertEqual(settings["WAND_DATA_DIR"], f"{bot_dir}/data")
        self.assertEqual(settings["WAND_NATIVE_SLASH"], "1")
        self.assertEqual(settings["WAND_CONSOLE_LINK"], "1")
        self.assertEqual(settings["WAND_CONSOLE_REPO"], str(REPO))
        self.assertEqual(text.count("WAND_CONSOLE_REPO="), 1)
        self.assertEqual(settings["WAND_MAX_UPLOAD_MB"], "50", "what the service takes, not the existing instance's 90")
        self.assertEqual(settings["WAND_WATCH_UNITS"], "", "failed units are the existing instance's to announce")
        self.assertEqual(settings["WAND_MAX_CONCURRENT_TURNS"], "2", "two turns beside the existing instance's own")
        self.assertIn("# State: a trial beside", text)
        self.assertEqual(settings["WAND_WORKSPACE_ROOTS"], "/srv/made-up-work,/srv/made-up-notes")
        self.assertEqual(settings["WAND_DEFAULT_LANGUAGE"], "zh")
        self.assertEqual(text.count("_DEFAULT_LANGUAGE="), 1, "the existing instance's own line, and none written beside it")
        self.assertEqual(settings["WAND_CLAUDE_HOME"], "/srv/made-up-home/.claude")
        self.assertEqual(settings["WAND_ANTIGRAVITY_PROXY"], "http://made-up-proxy.example.org:3128")
        self.assertEqual(settings["GEMINI_API_KEY"], SECRET)
        for gone in ("made-up-state", "made-up-keyfile", "made-up-backup", "OTHER_THING",
                     "WAND_ALLOWED_USER_IDS=8", "WAND_ALLOWED_STREAM_IDS=4", "WAND_MAX_CONCURRENT_TURNS=4",
                     "WAND_MAX_UPLOAD_MB=90"):
            self.assertNotIn(gone, text)
        from coding_wand import tell
        from coding_wand.config import Settings

        self.assertIn("WAND_OWNER_USER_ID=8", EXISTING_CONFIG)
        for bot_env in (self.out / "bot.env", self.out_only / "bot.env"):
            self.assertNotIn("WAND_OWNER_USER_ID", bot_env.read_text(encoding="utf-8"))
        self.assertIsNone(tell.owner_of(ids, 8), "what the line would have made of it")
        self.assertEqual(tell.owner_of(ids, None), FIRST_PERSON_ID)

    def test_the_only_bots_settings(self) -> None:
        from coding_wand.config import load_env_file

        text = self.rendered("bot.env", only_bot=True)
        only = load_env_file(self.out_only / "bot.env")
        trial = load_env_file(self.out / "bot.env")
        self.assertEqual(only["WAND_WATCH_UNITS"], "made-up-backup.service,made-up-sync.service")
        self.assertEqual(only["WAND_MAX_CONCURRENT_TURNS"], "4", "the existing instance's own number")
        self.assertIn("# State: this user's only Bot", text)
        self.assertNotIn("WAND_WATCH_UNITS=\n", text, "no blank line after the existing instance's")
        self.assertNotIn("WAND_MAX_CONCURRENT_TURNS=2", text)
        machine = {"WAND_WATCH_UNITS", "WAND_MAX_CONCURRENT_TURNS"}
        self.assertEqual({key: value for key, value in only.items() if key not in machine},
                         {key: value for key, value in trial.items() if key not in machine})
        self.assertEqual(only["WAND_MAX_UPLOAD_MB"], "50")
        for gone in ("made-up-state", "made-up-keyfile", "OTHER_THING", "WAND_ALLOWED_USER_IDS=8",
                     "WAND_ALLOWED_STREAM_IDS=4", "WAND_MAX_UPLOAD_MB=90"):
            self.assertNotIn(gone, text)

    def test_an_existing_instance_whose_settings_have_the_old_names(self) -> None:
        from coding_wand.config import load_env_file, new_names

        config = self.tmp / "config-old-names.env"
        config.write_text(EXISTING_CONFIG.replace("WAND_", "ZCB_") + "ZCB_WORKER_STREAM_ID=21\nZCB_BOARD_STREAM_ID=1\n", encoding="utf-8")
        for out, more in ((self.out, ()), (self.out_only, ("--only-bot",))):
            with self.subTest(more=more):
                there = self.tmp / f"rendered-old-names-{len(more)}"
                self.render(there, *more, config=config)
                read, twice = new_names(load_env_file(there / "bot.env"))
                self.assertEqual((read, twice), (load_env_file(out / "bot.env"), ()))
                for name in UNITS:
                    self.assertEqual((there / name).read_text(encoding="utf-8"), (out / name).read_text(encoding="utf-8"), name)
        for order in (("WAND", "ZCB"), ("ZCB", "WAND")):
            roots = {"WAND": "/srv/made-up-new", "ZCB": "/srv/made-up-old"}
            config.write_text("".join(f"{prefix}_WORKSPACE_ROOTS={roots[prefix]}\n" for prefix in order), encoding="utf-8")
            there = self.tmp / f"rendered-both-names-{order[0]}"
            self.render(there, config=config)
            self.assertEqual(new_names(load_env_file(there / "bot.env"))[0]["WAND_WORKSPACE_ROOTS"], "/srv/made-up-new")
            for name in (self.layout["SERVICE_UNIT"], self.layout["BOT_UNIT"]):
                self.assertIn("-/srv/made-up-new", (there / name).read_text(encoding="utf-8"))
                self.assertNotIn("/srv/made-up-old", (there / name).read_text(encoding="utf-8"))

    def test_the_only_bot_of_an_instance_that_names_neither(self) -> None:
        from coding_wand.config import load_env_file

        config = self.tmp / "config-plain.env"
        config.write_text("WAND_WORKSPACE_ROOTS=/srv/made-up-work\n", encoding="utf-8")
        self.render(self.tmp / "plain-only", "--only-bot", config=config)
        self.render(self.tmp / "plain-trial", config=config)
        only = load_env_file(self.tmp / "plain-only" / "bot.env")
        self.assertNotIn("WAND_WATCH_UNITS", only)
        self.assertNotIn("WAND_MAX_CONCURRENT_TURNS", only)
        trial = load_env_file(self.tmp / "plain-trial" / "bot.env")
        self.assertEqual((trial["WAND_WATCH_UNITS"], trial["WAND_MAX_CONCURRENT_TURNS"]), ("", "2"))

    def test_between_the_two_states_only_the_bots_settings_change(self) -> None:
        for name in (*UNITS, "firewall.nft", "nginx-site.conf"):
            self.assertEqual(self.rendered(name), self.rendered(name, only_bot=True), name)
        self.assertNotEqual(self.rendered("bot.env"), self.rendered("bot.env", only_bot=True))
        script = code((HERE / "install.sh").read_text(encoding="utf-8"))
        (after_put,) = re.findall(r'put_file "\$RENDERED/bot\.env" "\$ETC/bot\.env" [^\n]+\n\s*(if [^\n]+)', script)
        self.assertEqual(after_put, 'if [ "$PUT" = new ]; then BOT_CHANGED=yes; fi')

    def test_the_units_of_a_new_version_from_the_page(self) -> None:
        places = self.layout
        watch, release = unit(self.rendered(places["RELEASE_PATH_UNIT"])), unit(self.rendered(places["RELEASE_UNIT"]))
        self.assertEqual(places["REQUEST"], f"{places['INSTANCE']}/release/request.json")
        self.assertEqual(watch["Path"], [("PathExists", places["REQUEST"])])
        self.assertEqual(watch["Install"], [("WantedBy", "multi-user.target")])
        self.assertEqual((places["RELEASE_PATH_UNIT"], places["RELEASE_UNIT"]),
                         ("coding-wand-console-release.path", "coding-wand-console-release.service"))
        self.assertEqual(release["Service"], [
            ("Type", "oneshot"),
            ("ExecStart", f"/bin/bash {places['OPT']}/app/deploy/console/release.sh --request"),
            ("TimeoutStartSec", "40min"),
            ("TimeoutStopSec", "4min"),
            ("ExecStopPost", f"-/bin/bash {places['OPT']}/app/deploy/console/release.sh --stopped")])
        said = (HERE / "release.sh").read_text(encoding="utf-8")
        number = lambda name: int(re.search(rf"(?m)^{name}=(\d+)$", said).group(1))
        longest = number("LOCK_WAIT_SECONDS") + 2 * (number("INSTALLER_SECONDS") + number("INSTALLER_GRACE_SECONDS")) + 3
        self.assertEqual(longest, 38 * 60 + 3)
        self.assertLess(longest, 40 * 60)
        (bot_stop,) = [value for key, value in unit(self.rendered(places["BOT_UNIT"]))["Service"] if key == "TimeoutStopSec"]
        self.assertLess(int(bot_stop), 4 * 60)
        self.assertEqual(set(release), {"Unit", "Service"})
        self.assertEqual((places["INSTALL_ARGS"], places["RELEASE_STATUS"]),
                         (f"{places['OPT']}/install.args", f"{places['OPT']}/release.json"))
        script = (HERE / "install.sh").read_text(encoding="utf-8")
        (brought,) = re.findall(r"(?s)\nBROUGHT=\((.*?)\)\n", script)
        for name in ("release.sh", "release_files.py", "coding-wand-console-release.service.in", "coding-wand-console-release.path.in"):
            self.assertIn(name, brought.split())
        self.assertIn(f"$RELEASE_UNIT $RELEASE_PATH_UNIT", self.rendering.stdout.replace(
            f"{places['RELEASE_UNIT']} {places['RELEASE_PATH_UNIT']}", "$RELEASE_UNIT $RELEASE_PATH_UNIT"))
        (installed,) = re.findall(r'(?m)^INSTALLED="([^"\n]+)"$', script)
        self.assertEqual(installed, f"{places['OPT']}/app")

    def test_the_service_unit_is_confined(self) -> None:
        service = unit(self.rendered("coding-wand-console.service"))["Service"]
        instance = self.layout["INSTANCE"]
        expected = {
            "User": self.layout["SERVICE_USER"], "Group": self.layout["SERVICE_USER"],
            "NoNewPrivileges": "yes", "CapabilityBoundingSet": "CAP_NET_BIND_SERVICE",
            "AmbientCapabilities": "CAP_NET_BIND_SERVICE",
            "RestrictSUIDSGID": "yes", "ProtectSystem": "strict", "ReadWritePaths": instance, "ProtectHome": "yes",
            "PrivateTmp": "yes", "PrivateDevices": "yes", "ProtectKernelTunables": "yes",
            "ProtectKernelModules": "yes", "ProtectKernelLogs": "yes", "ProtectControlGroups": "yes",
            "ProtectClock": "yes", "RestrictNamespaces": "yes", "RestrictRealtime": "yes", "LockPersonality": "yes",
            "MemoryDenyWriteExecute": "yes", "SystemCallArchitectures": "native", "UMask": "0077",
            "RestrictAddressFamilies": "AF_UNIX AF_INET", "IPAddressDeny": "any", "IPAddressAllow": "localhost",
            "SocketBindDeny": "any", "Restart": "on-failure",
            "ExecStart": f"/usr/bin/python3 -m zcb_console serve --dir {instance}",
        }
        for key, value in expected.items():
            self.assertEqual(values(service, key), [value], key)
        self.assertEqual(values(service, "SystemCallFilter"), ["@system-service", "~@privileged @resources"])
        self.assertEqual(values(service, "SocketBindAllow"),
                         [f"ipv4:tcp:{self.layout['PHONE_PORT']}", f"ipv4:tcp:{self.layout['BOT_PORT']}"])
        environment = values(service, "Environment")
        self.assertIn(f"PYTHONPATH={self.layout['OPT']}/app/console", environment)
        self.assertIn("PYTHONSAFEPATH=1", environment)
        hidden = " ".join(values(service, "InaccessiblePaths")).split()
        for path in ("/srv/made-up-work", "/srv/made-up-notes", self.layout["ETC"], self.layout["BOT_DIR"],
                     "/var/lib/postgresql"):
            self.assertIn(f"-{path}", hidden)
        self.assertTrue(all(path.startswith("-/") for path in hidden), hidden)
        self.assertFalse(any(instance.startswith(path[1:]) for path in hidden), "the instance itself is hidden")

    def test_the_bot_unit_is_the_existing_instances_and_not_weaker(self) -> None:
        existing = unit((REPO / "deploy" / "coding-wand.service").read_text(encoding="utf-8"))["Service"]
        ours = unit(self.rendered("coding-wand-console-bot.service"))["Service"]
        own = {"User", "Group", "WorkingDirectory", "Environment", "ExecStart", "ReadWritePaths"}
        compared = 0
        for key, value in existing:
            if key not in own:
                self.assertEqual(values(ours, key), [value], key)
                compared += 1
        self.assertGreaterEqual(compared, 15)
        opt, etc, bot_dir = self.layout["OPT"], self.layout["ETC"], self.layout["BOT_DIR"]
        self.assertEqual(values(ours, "User"), [ME])
        self.assertEqual(values(ours, "ExecStart"),
                         [f"{opt}/venv/bin/python -m coding_wand --env-file {etc}/bot.env listen"])
        self.assertIn(f"PYTHONPATH={opt}/app/src", values(ours, "Environment"))
        home = pwd.getpwuid(os.getuid()).pw_dir
        self.assertIn(f"PATH={home}/.local/bin:/usr/local/bin:/usr/bin:/bin", values(ours, "Environment"))
        self.assertEqual(values(ours, "ReadWritePaths"),
                         [f"{home} /tmp /var/tmp {bot_dir} -/srv/made-up-work -/srv/made-up-notes"])
        self.assertEqual(values(ours, "InaccessiblePaths"), [f"-{self.layout['INSTANCE']}"])

    def test_nothing_of_the_bots_unit_listens_on_the_services_ports(self) -> None:
        for only_bot in (False, True):
            ours = unit(self.rendered("coding-wand-console-bot.service", only_bot=only_bot))["Service"]
            self.assertEqual(values(ours, "SocketBindDeny"),
                             [f"tcp:{self.layout['PHONE_PORT']}", f"tcp:{self.layout['BOT_PORT']}"])
            self.assertEqual(values(ours, "SocketBindAllow"), [])

    def test_no_other_account_can_listen_on_the_services_ports(self) -> None:
        places = self.layout
        ports = [int(places[name]) for name in ("PHONE_PORT", "BOT_PORT", "REMOTE_PORT")]
        self.assertEqual(len(set(ports)), 3)
        for port in ports:
            self.assertTrue(0 < port < 1024, port)
        machines = self.tmp / "rendered-ports"
        self.render(machines, "--machines")
        for directory in (self.out, self.out_only, machines):
            service = unit((directory / places["SERVICE_UNIT"]).read_text(encoding="utf-8"))["Service"]
            for key in ("CapabilityBoundingSet", "AmbientCapabilities"):
                self.assertEqual(values(service, key), ["CAP_NET_BIND_SERVICE"], key)
            self.assertEqual(values(service, "SocketBindDeny"), ["any"])
            self.assertEqual(values(service, "SocketBindAllow"),
                             [f"ipv4:tcp:{port}" for port in (ports if directory == machines else ports[:2])])
            self.assertEqual(values(service, "NoNewPrivileges"), ["yes"])
            ours = unit((directory / places["BOT_UNIT"]).read_text(encoding="utf-8"))["Service"]
            for key in ("CapabilityBoundingSet", "AmbientCapabilities"):
                self.assertEqual(values(ours, key), [""], key)
        site, rules = (machines / "nginx-site.conf").read_text(encoding="utf-8"), (machines / "firewall.nft").read_text(encoding="utf-8")
        self.assertEqual(set(re.findall(r"127\.0\.0\.1:(\d+)", site)), {str(ports[0]), str(ports[2])})
        self.assertEqual(re.findall(r"tcp dport (\d+) ", code(rules)), [str(ports[1])])

    def test_the_bot_starts_as_its_unit_starts_it(self) -> None:
        ours = unit(self.rendered("coding-wand-console-bot.service"))["Service"]
        environment = dict(value.split("=", 1) for value in values(ours, "Environment"))
        self.assertEqual(environment.get("PYTHONSAFEPATH"), "1")
        self.assertEqual(values(ours, "WorkingDirectory"), [self.layout["BOT_DIR"]])
        self.assertEqual(environment["PYTHONPATH"], f"{self.layout['OPT']}/app/src")
        environment.update(PYTHONPATH=str(REPO / "src"), PATH="/usr/bin:/bin")
        with tempfile.TemporaryDirectory(prefix="zcb-console-deploy-test.") as cwd:
            for name in ("json.py", "argparse.py", "pygments.py", "coding_wand.py"):
                Path(cwd, name).write_text("raise SystemExit('imported from the working directory')\n", encoding="utf-8")
            done = run([str(self.venv() / "bin" / "python"), "-m", "coding_wand", "--help"], cwd=cwd, env=environment)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("--env-file", done.stdout)
            del environment["PYTHONSAFEPATH"]
            done = run([str(self.venv() / "bin" / "python"), "-m", "coding_wand", "--help"], cwd=cwd, env=environment)
            self.assertIn("imported from the working directory", done.stderr)
        from coding_wand.claude_runner import ENV_PASSTHROUGH

        self.assertEqual([name for name in ENV_PASSTHROUGH if name.upper().startswith("PYTHON")], [])

    def test_the_bots_memory_is_the_one_bots(self) -> None:
        existing = unit((REPO / "deploy" / "coding-wand.service").read_text(encoding="utf-8"))["Service"]
        for only_bot in (False, True):
            text = self.rendered("coding-wand-console-bot.service", only_bot=only_bot)
            ours = unit(text)["Service"]
            for key in ("MemoryMax", "MemorySwapMax", "OOMPolicy"):
                self.assertEqual(values(ours, key), values(existing, key), key)
            self.assertIn("--only-bot", text)
            self.assertIn("In a trial", text)
            self.assertNotIn("up to the same number of turns at once", text, "true of one state only")

    def test_memory_limits_never_the_soft_one_alone(self) -> None:
        for name in ("coding-wand-console.service", "coding-wand-console-bot.service"):
            service = unit(self.rendered(name))["Service"]
            (high,), (hard,), (swap,) = (values(service, key) for key in ("MemoryHigh", "MemoryMax", "MemorySwapMax"))
            self.assertLess(megabytes(high), megabytes(hard), name)
            self.assertGreaterEqual(megabytes(high), megabytes(hard) * 0.9, name)
            self.assertGreater(megabytes(swap), 0, name)

    def test_start_order_and_restarts(self) -> None:
        bot = unit(self.rendered("coding-wand-console-bot.service"))
        service_unit = self.layout["SERVICE_UNIT"]
        self.assertIn(service_unit, " ".join(values(bot["Unit"], "After")).split())
        self.assertEqual(values(bot["Unit"], "Requires"), [service_unit])
        self.assertEqual(values(bot["Unit"], "BindsTo"), [])
        for name in ("coding-wand-console.service", "coding-wand-console-bot.service"):
            parsed = unit(self.rendered(name))
            self.assertEqual(values(parsed["Service"], "Restart"), ["on-failure"], name)
            self.assertEqual(len(values(parsed["Service"], "RestartSec")), 1, name)
            self.assertEqual(values(parsed["Install"], "WantedBy"), ["multi-user.target"], name)
            for key in ("StandardOutput", "StandardError", "LogsDirectory"):
                self.assertEqual(values(parsed["Service"], key), [], name)
        firewall = unit(self.rendered("coding-wand-console-firewall.service"))
        self.assertEqual(" ".join(values(firewall["Unit"], "Before")).split(), [service_unit, self.layout["BOT_UNIT"]])

    def test_systemd_accepts_the_units(self) -> None:
        if shutil.which("systemd-analyze") is None:
            self.skipTest("no systemd-analyze")
        control = self.tmp / "coding-wand-console-control.service"
        control.write_text(self.rendered("coding-wand-console.service").replace("MemoryMax=", "MemoryMaxx="), encoding="utf-8")
        done = run(["systemd-analyze", "verify", "--recursive-errors=no", str(control)])
        if "MemoryMaxx" not in done.stderr:
            self.skipTest(f"systemd-analyze verify does not judge units here: {done.stderr[:200]}")
        for name in UNITS:
            done = run(["systemd-analyze", "verify", "--recursive-errors=no", str(self.out / name)])
            complaints = [line for line in done.stderr.splitlines()
                          if line.strip() and not line.endswith("is not executable: No such file or directory")]
            self.assertEqual(complaints, [], name)

    def site(self) -> tuple[str, dict[str, str]]:
        text = "\n".join(line for line in self.rendered("nginx-site.conf").splitlines() if not line.lstrip().startswith("#"))
        locations = {match.group(1).strip(): match.group(2)
                     for match in re.finditer(r"location\s+([^{]+?)\s*\{([^}]*)\}", text)}
        return re.sub(r"location\s+[^{]+\{[^}]*\}", "", text), locations

    def test_the_site_proxies_the_phone_listener_and_nothing_else(self) -> None:
        outside, locations = self.site()
        phone = f"http://{self.layout['PHONE_HOST']}:{self.layout['PHONE_PORT']}"
        proxied = {name for name, body in locations.items() if "proxy_pass" in body}
        self.assertEqual(proxied, {*self.PAGE_FILES, self.LARGE_FILES, "= /auth", "/auth/", "= /auth/enroll",
                                   "/c/", "/user_uploads/", "/c/upload", "= /c/events"})
        for name in proxied:
            self.assertEqual(re.findall(r"proxy_pass\s+(\S+);", locations[name]), [phone], name)
        self.assertNotIn("proxy_pass", outside)
        self.assertEqual(locations["/api/"].split(), ["return", "404;"])
        self.assertEqual(locations["/"].split(), ["return", "404;"])
        self.assertNotIn(str(self.layout["BOT_PORT"]), self.rendered("nginx-site.conf"))

    def test_the_sites_directives(self) -> None:
        from zcb_console.config import Config
        from zcb_auth import Auth

        outside, locations = self.site()
        self.assertRegex(outside, rf"server_name {re.escape(HOST)};")
        self.assertRegex(outside, r"listen 443 ssl")
        self.assertIn(f"ssl_certificate /etc/letsencrypt/live/{HOST}/fullchain.pem;", outside)
        self.assertIn(f"ssl_certificate_key /etc/letsencrypt/live/{HOST}/privkey.pem;", outside)
        self.assertRegex(outside, r'add_header Strict-Transport-Security "max-age=\d{7,}" always;')
        self.assertIn(f'if ($host != "{HOST}") {{ return 444; }}', outside)
        self.assertIn(f"proxy_set_header Host {HOST};", outside)
        self.assertIn("proxy_set_header X-Real-IP $remote_addr;", outside)
        self.assertIn('proxy_set_header X-Forwarded-For "";', outside)
        for name, body in locations.items():
            self.assertNotIn("proxy_set_header", body, name)
            self.assertNotIn("add_header", body, name)
        self.assertIn("proxy_buffering on;", outside)
        self.assertIn("proxy_max_temp_file_size 0;", outside)
        largest = self.largest_public_files()
        self.assertEqual(set(largest), {"/static/", self.LARGE_FILES, "/auth/"})
        for name, bytes_ in largest.items():
            self.assertGreaterEqual(self.buffers(name), bytes_ + 16 * 1024, name)
        self.assertEqual({name for name, body in locations.items() if "proxy_buffers" in body}, {self.LARGE_FILES})
        self.assertNotRegex(self.rendered("nginx-site.conf"), r"proxy_(buffer_size|busy_buffers_size)")
        self.assertEqual({name: re.findall(r"proxy_buffering (\w+);", body) for name, body in locations.items()
                          if "proxy_buffering" in body}, {"= /c/events": ["off"]})
        self.assertNotIn("proxy_ignore_headers", self.rendered("nginx-site.conf"))
        self.assertIn("access_log off;", outside)
        self.assertNotIn("proxy_request_buffering", outside)
        streamed = {name for name, body in locations.items() if "proxy_request_buffering" in body}
        self.assertEqual(streamed, {"/c/upload"})
        self.assertIn("proxy_request_buffering off;", locations["/c/upload"])
        (held,) = re.findall(r"client_body_buffer_size (\d+)k;", outside)
        self.assertGreaterEqual(int(held) * 1024, Config(public_origin=f"https://{HOST}").max_body_bytes)
        for name in ("= /auth", "/auth/", "= /auth/enroll"):
            (most,) = re.findall(r"client_max_body_size (\d+)k;", locations[name])
            self.assertGreaterEqual(int(most) * 1024, Auth.MAX_BODY, name)
            self.assertLessEqual(int(most), int(held), "a body of the login's is never spooled to disk")
        self.assertNotRegex(self.rendered("nginx-site.conf"), r"(?m)^\s*(proxy_cache|proxy_store|proxy_temp_path)\b")
        limits = Config(public_origin=f"https://{HOST}")
        self.assertEqual(re.findall(r"client_max_body_size (\d+)m;", outside), ["1"])
        self.assertGreaterEqual(1024 * 1024, max(limits.max_body_bytes, Auth.MAX_BODY))
        sized = {name: re.findall(r"client_max_body_size (\d+)m;", body) for name, body in locations.items()}
        self.assertEqual({name: found for name, found in sized.items() if found}, {"/c/upload": ["51"]})
        self.assertGreater(51 * 1024 * 1024, limits.max_upload_bytes)
        self.assertGreater(52 * 1024 * 1024, limits.max_upload_bytes + 1024 * 1024, "only a little more")
        (held,) = re.findall(r"proxy_read_timeout (\d+)s;", locations["= /c/events"])
        self.assertGreaterEqual(int(held), 3600)
        self.assertGreater(int(re.findall(r"proxy_read_timeout (\d+)s;", outside)[0]), limits.ping_seconds * 2)

    PAGE_FILES = ("= /", "/static/", "= /sw.js", "= /manifest.webmanifest")
    LARGE_FILES = r"~ ^/static/vendor/(pdf\.min|pdf\.worker\.min|mammoth\.browser\.min|openjpeg_nowasm_fallback)\.js$"

    def location_of(self, path: str) -> str:
        names = list(self.site()[1])
        self.assertEqual([name for name in names if not re.match(r"(= |~ )?[/^]", name)], [], "a kind this does not know")
        if f"= {path}" in names:
            return f"= {path}"
        for name in names:
            if name.startswith("~ ") and re.search(name[2:], path):
                return name
        return max((name for name in names if path.startswith(name)), key=len)

    def buffers(self, name: str) -> int:
        outside, locations = self.site()
        ((count, size),) = re.findall(r"proxy_buffers (\d+) (\d+)k;", locations[name]) or re.findall(
            r"proxy_buffers (\d+) (\d+)k;", outside)
        return int(count) * int(size) * 1024

    @staticmethod
    def public_files() -> dict[str, int]:
        files = {f"{place}{path.relative_to(root).as_posix()}": path.stat().st_size
                 for place, root in (("/static/", REPO / "console" / "zcb_console" / "static"),
                                     ("/auth/static/", REPO / "console" / "zcb_auth" / "static"))
                 for path in root.rglob("*") if path.is_file()}
        assert len(files) > 30, len(files)
        return files

    def largest_public_files(self) -> dict[str, int]:
        largest: dict[str, int] = {}
        for path, size in self.public_files().items():
            name = self.location_of(path)
            largest[name] = max(size, largest.get(name, 0))
        return largest

    @staticmethod
    def shell() -> list[str]:
        worker = (REPO / "console" / "zcb_console" / "static" / "sw.js").read_text(encoding="utf-8")
        shell = re.findall(r"(?m)^  '(/[^']*)',$", worker)
        assert len(shell) > 20, len(shell)
        return shell

    def test_the_large_files_have_a_location_of_their_own(self) -> None:
        half = self.buffers("/static/") // 2
        self.assertEqual(half, 256 * 1024, "the site's comment says over 256 KB")
        shell = self.shell()
        expected = {path for path, size in self.public_files().items() if size > half and path not in shell}
        self.assertEqual({path for path in self.public_files() if self.location_of(path) == self.LARGE_FILES}, expected)
        self.assertEqual(len(expected), self.LARGE_FILES.count("|") + 1, "a name in the location that is no file's")
        self.assertEqual({self.location_of(path) for path in shell}, set(self.PAGE_FILES) - {"= /sw.js"})

    def test_nginx_accepts_the_site(self) -> None:
        if shutil.which("nginx") is None or shutil.which("openssl") is None:
            self.skipTest("no nginx or no openssl")
        prefix = self.tmp / "nginx"
        (prefix / "cert").mkdir(parents=True)
        made = run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", f"/CN={HOST}",
                    "-keyout", str(prefix / "cert" / "privkey.pem"), "-out", str(prefix / "cert" / "fullchain.pem")])
        self.assertEqual(made.returncode, 0, made.stderr)
        site = self.rendered("nginx-site.conf")
        for listen, socket in (("listen 443 ssl", "a.sock"), ("listen [::]:443 ssl", "b.sock")):
            self.assertIn(listen, site)
            site = site.replace(listen, f"listen unix:{prefix}/{socket} ssl")
        (prefix / "site.conf").write_text(private(site, prefix),
                                          encoding="utf-8")
        temp = "".join(f"    {kind}_temp_path {prefix}/tmp-{kind};\n"
                       for kind in ("client_body", "proxy", "fastcgi", "uwsgi", "scgi"))
        (prefix / "nginx.conf").write_text(
            f"pid {prefix}/nginx.pid;\nerror_log {prefix}/error.log;\nevents {{}}\n"
            f"http {{\n    access_log off;\n{temp}    include {prefix}/site.conf;\n}}\n", encoding="utf-8")
        done = run(["nginx", "-t", "-p", str(prefix), "-c", str(prefix / "nginx.conf")])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("test is successful", done.stderr)

    def test_nginx_accepts_the_site_with_its_own_port_80(self) -> None:
        if shutil.which("nginx") is None or shutil.which("openssl") is None:
            self.skipTest("no nginx or no openssl")
        copy = self.tmp / "installer-alone"
        if not copy.exists():
            shutil.copytree(HERE, copy, ignore=shutil.ignore_patterns("__pycache__", "test_*"))
            places = (copy / "layout.sh").read_text(encoding="utf-8")
            places += 'ACME_WEBROOT="/nonexistent-made-up/other/certbot-webroot"\n'
            (copy / "layout.sh").write_text(places, encoding="utf-8")
        out = self.tmp / "rendered-alone-port-80"
        done = run(["bash", str(copy / "install.sh"), "--host", HOST, "--render", str(out), "--bot-user", ME,
                    "--bot-config", str(self.config)], env=self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        whole = (out / "nginx-site.conf").read_text(encoding="utf-8")
        acme = f"{self.layout['VAR']}/acme"
        self.assertIn(f"root {acme};", whole)
        self.assertTrue(whole.startswith(self.rendered("nginx-site.conf")), "the port-80 server is only added")
        prefix = self.tmp / "nginx-own-80"
        (prefix / "cert").mkdir(parents=True, exist_ok=True)
        made = run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", f"/CN={HOST}",
                    "-keyout", str(prefix / "cert" / "privkey.pem"), "-out", str(prefix / "cert" / "fullchain.pem")])
        self.assertEqual(made.returncode, 0, made.stderr)
        alone = "\n".join(line for line in whole.splitlines()[len(self.rendered("nginx-site.conf").splitlines()):])
        temp = "".join(f"    {kind}_temp_path {prefix}/tmp-{kind};\n"
                       for kind in ("client_body", "proxy", "fastcgi", "uwsgi", "scgi"))
        for name, site in (("whole", whole), ("alone", alone)):
            with self.subTest(site=name):
                for listen, socket in (("listen 443 ssl", "a.sock"), ("listen [::]:443 ssl", "b.sock"),
                                       ("listen 80;", "c.sock;"), ("listen [::]:80;", "d.sock;")):
                    site = site.replace(listen, f"listen unix:{prefix}/{name}-{socket}" + (" ssl" if "443" in listen else ""))
                (prefix / f"{name}.conf").write_text(private(site, prefix),
                                                     encoding="utf-8")
                (prefix / f"nginx-{name}.conf").write_text(
                    f"pid {prefix}/nginx.pid;\nerror_log {prefix}/error.log;\nevents {{}}\n"
                    f"http {{\n    access_log off;\n{temp}    include {prefix}/{name}.conf;\n}}\n", encoding="utf-8")
                done = run(["nginx", "-t", "-p", str(prefix), "-c", str(prefix / f"nginx-{name}.conf")])
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn("test is successful", done.stderr)
        self.assertNotIn("ssl", alone)


    def limits(self) -> tuple[dict[str, tuple[str, int]], dict[str, str], str, dict[str, str]]:
        outside, locations = self.site()
        zones = {name: (key, int(rate)) for key, name, rate in
                 re.findall(r"limit_req_zone (\S+) zone=(\w+):\w+ rate=(\d+)r/s;", outside)}
        conn_zones = {name: key for key, name in re.findall(r"limit_conn_zone (\S+) zone=(\w+):\w+;", outside)}
        return zones, conn_zones, outside, locations

    def first_opening(self) -> tuple[int, int]:
        static = REPO / "console" / "zcb_console" / "static"
        files = [path for path in static.rglob("*") if path.is_file() and path.suffix not in (".txt", ".md")]
        assert len(files) > 20, len(files)
        return len(files) + len(self.shell()), 12

    def test_a_person_fits_inside_the_limits(self) -> None:
        from zcb_auth import Auth
        from zcb_console.config import Config
        from zcb_console.uploads import MAX_UNFINISHED, PART_BYTES

        config = Config(public_origin=f"https://{HOST}")
        zones, conn_zones, outside, locations = self.limits()
        client = "$zcbconsole_client"
        self.assertEqual({name: key for name, (key, _) in zones.items()},
                         {"zcbconsole_all": client, "zcbconsole_static": client, "zcbconsole_upload": client,
                          "zcbconsole_auth": client, "zcbconsole_enrol": "$zcbconsole_enrolment"})
        self.assertEqual(conn_zones, {"zcbconsole_conn": client, "zcbconsole_authconn": client,
                                      "zcbconsole_staticconn": "$server_name", "zcbconsole_staticown": client,
                                      "zcbconsole_largeconn": "$server_name", "zcbconsole_largeown": client})
        self.assertRegex(outside, r'map \$binary_remote_addr \$zcbconsole_client \{\s*'
                                  r'"~\^\(\?s\)\(\?<zcbconsole_net64>\.\{8\}\)\.\{8\}\$" \$zcbconsole_net64;\s*'
                                  r'default \$binary_remote_addr;\s*\}')
        self.assertRegex(outside, r'map \$request_method \$zcbconsole_enrolment \{\s*POST everybody;\s*default "";\s*\}')
        for line in ("limit_req_status 429;", "limit_conn_status 429;", "limit_req_log_level warn;",
                     "limit_conn_log_level warn;"):
            self.assertIn(line, outside)

        (burst,) = re.findall(r"limit_req zone=zcbconsole_all burst=(\d+) nodelay;", outside)
        files_opening, other_opening = self.first_opening()
        pictures = 100
        self.assertLessEqual(2 * other_opening + pictures, int(burst))
        self.assertLessEqual(int(burst) / zones["zcbconsole_all"][1], 10)
        for name in self.PAGE_FILES:
            self.assertEqual(re.findall(r"limit_\w+ [^;]+;", locations[name]),
                             re.findall(r"limit_\w+ [^;]+;", locations["/static/"]), name)
        self.assertEqual(re.findall(r"limit_req zone=(\w+)", locations["/static/"]), ["zcbconsole_static"])
        (files_burst,) = re.findall(r"limit_req zone=zcbconsole_static burst=(\d+) nodelay;", locations["/static/"])
        self.assertLessEqual(2 * files_opening, int(files_burst),
                             f"a first opening is {files_opening} requests for the page's files")
        self.assertGreaterEqual(int(files_burst), 2 * (2 * 114), "the site's comment: twice the page of that day, on two devices")
        self.assertLessEqual(int(files_burst) / zones["zcbconsole_static"][1], 10)
        (streams,) = re.findall(r"http2_max_concurrent_streams (\d+);", outside)
        (most,) = re.findall(r"limit_conn zcbconsole_conn (\d+);", outside)
        self.assertLessEqual(3 * int(streams), int(most), "three devices, each with all its connection carries")
        self.assertLess(int(most), config.max_connections, "one client never has all of the service's threads")
        self.assertLess(2 * int(streams), config.max_connections, "nor do two devices' connections")
        self.assertLess(config.max_streams_per_session + MAX_UNFINISHED, int(streams) // 2)

        (waiting,) = re.findall(r"limit_req zone=zcbconsole_upload burst=(\d+);", locations["/c/upload"])
        self.assertNotIn("nodelay", locations["/c/upload"])
        self.assertGreaterEqual(zones["zcbconsole_upload"][1] * PART_BYTES, 20 * 1024 * 1024)
        self.assertGreaterEqual(int(waiting), 2 * MAX_UNFINISHED)
        self.assertEqual(config.max_upload_bytes // PART_BYTES, 200, "the parts of the largest file, as the comment says")

        pages = REPO / "console" / "zcb_auth" / "static"
        scripts = {path.name: set(re.findall(r'from "\./([\w.]+)"', path.read_text(encoding="utf-8")))
                   for path in pages.glob("*.js")}
        largest = 0
        for page in pages.glob("*.html"):
            wanted = set(re.findall(r'src="/auth/static/([\w.]+)"', page.read_text(encoding="utf-8")))
            while wanted != (more := wanted | {name for script in wanted for name in scripts[script]}):
                wanted = more
            largest = max(largest, 1 + 1 + len(wanted) + 1)
        self.assertEqual(largest, 6, "the site's comment says six")
        for name in ("= /auth", "/auth/", "= /auth/enroll"):
            (burst,) = re.findall(r"limit_req zone=zcbconsole_auth burst=(\d+) nodelay;", locations[name])
            self.assertGreaterEqual(int(burst), 5 * largest, name)
            (most,) = re.findall(r"limit_conn zcbconsole_authconn (\d+);", locations[name])
            self.assertGreaterEqual(int(most), 3 * largest, name)
        self.assertLessEqual(zones["zcbconsole_auth"][1], 5)

        (first, second) = re.findall(r"limit_req zone=(\w+) burst=(\d+) nodelay;", locations["= /auth/enroll"])
        self.assertEqual((first[0], second[0]), ("zcbconsole_auth", "zcbconsole_enrol"))
        held = zones["zcbconsole_enrol"][1] * Auth.REFUSE_SECONDS + int(second[1])
        self.assertLessEqual(held, config.max_connections / 16, "a sixteenth of the service's threads at most")
        self.assertGreaterEqual(int(second[1]), 5, "a handful of people can enrol in the same second")

        self.assertEqual({name for name, body in locations.items() if "limit_req" in body},
                         {"= /auth", "/auth/", "= /auth/enroll", "/c/upload", *self.PAGE_FILES, self.LARGE_FILES})
        self.assertEqual({name for name, body in locations.items() if "limit_conn" in body},
                         {"= /auth", "/auth/", "= /auth/enroll", *self.PAGE_FILES, self.LARGE_FILES})

        (each,) = re.findall(r"limit_conn zcbconsole_conn (\d+);", outside)
        self.assertEqual(re.findall(r"limit_conn zcbconsole_conn (\d+);", locations["/static/"]), [each])
        (together,) = re.findall(r"limit_conn zcbconsole_staticconn (\d+);", locations["/static/"])
        (own,) = re.findall(r"limit_conn zcbconsole_staticown (\d+);", locations["/static/"])
        self.assertEqual(int(own), int(streams), "one device: all its connection carries")
        self.assertEqual(-(-int(together) // int(own)), 10, "the site's comment says it takes ten clients")
        said = re.sub(r"\n\s*#\s*", " ", self.rendered("nginx-site.conf"))
        self.assertIn("It takes ten, each with all of", said)
        largest = self.largest_public_files()
        page = largest["/static/"]
        self.assertIn(f"{together} times the largest file ({page / 1e3:.0f} KB) is {int(together) * page / 1e6:.0f} MB at the very most.", said)
        self.assertIn(f"{own} of those {together} for one client.", said)
        self.assertIn(f"That's {int(own) * page / 1e6:.0f} MB at the very most. If two devices", said)
        self.assertIn(f"every file of the page fits into that (the largest is {page / 1e3:.0f} KB), but for a few", said)

        self.assertEqual(re.findall(r"limit_\w+ [^;]+;", locations[self.LARGE_FILES])[:2],
                         re.findall(r"limit_\w+ [^;]+;", locations["/static/"])[:2])
        ((first, large_together), (second, large_own)) = re.findall(r"limit_conn (zcbconsole_large\w+) (\d+);", locations[self.LARGE_FILES])
        self.assertEqual((first, second), ("zcbconsole_largeconn", "zcbconsole_largeown"))
        self.assertEqual(len(re.findall(r"limit_\w+ ", locations[self.LARGE_FILES])), 4)
        large, large_held = largest[self.LARGE_FILES], int(large_together) * largest[self.LARGE_FILES]
        self.assertGreaterEqual(int(large_own), 2 * 3)
        self.assertEqual(int(large_together) / int(large_own), 8, "the site's comment says it takes eight clients")
        self.assertLess(large_held, int(together) * page / 2, "well under what the page's other files can hold")
        self.assertLessEqual(int(together) * page, 206 * 1000 * 1000, "the page's files in flight: 206 MB at the very most")
        self.assertLessEqual(int(own) * page, 22 * 1000 * 1000, "one client's share of them: 22 MB at the very most")
        self.assertLessEqual(large_held, 64 * 1000 * 1000, "the large files in flight: 64 MB at the very most")
        self.assertLessEqual(int(large_own) * large, 8 * 1000 * 1000, "one client's share of the large files: 8 MB at the very most")
        self.assertIn(f"{large_together} times the largest file ({large / 1e6:.2f} MB) is {large_held / 1e6:.0f} MB at the very most, "
                      f"beside the {int(together) * page / 1e6:.0f} MB above.", said)
        self.assertIn(f"{large_own} of those {large_together} for one client: ", said)
        self.assertIn(f"That's {int(large_own) * large / 1e6:.0f} MB at the very most. It takes eight clients to hold all {large_together}.", said)
        buffered_without_a_session = {name for name, body in locations.items()
                                      if "proxy_pass" in body and not name.startswith(("/c/", "= /c/", "/user_uploads/"))}
        self.assertEqual(buffered_without_a_session - {*self.PAGE_FILES, self.LARGE_FILES}, {"= /auth", "/auth/", "= /auth/enroll"})
        self.assertLess(largest["/auth/"], 8 * 1024)

    def test_nginx_lets_a_person_through_and_brakes_a_flood(self) -> None:
        import http.client
        import http.server
        import socket
        import ssl
        import threading
        import time
        from concurrent.futures import ThreadPoolExecutor

        if shutil.which("nginx") is None or shutil.which("openssl") is None:
            self.skipTest("no nginx or no openssl")
        if "http_realip_module" not in run(["nginx", "-V"]).stderr:
            self.skipTest("this nginx has no realip module to play many clients with")

        seen: list[tuple[str, str, str]] = []
        release = threading.Event()

        class Service(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def answer(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                seen.append((self.command, self.path, self.headers.get("X-Real-IP", "")))
                if self.path == "/c/events":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(b": connected\n\n")
                    self.wfile.flush()
                    release.wait(60)
                    self.close_connection = True
                    return
                if self.path == "/auth/enroll" and self.command == "POST":
                    time.sleep(0.25)
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            do_GET = do_POST = do_PUT = answer

            def log_message(self, *args: object) -> None:
                pass

        service = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Service)
        service.daemon_threads = True
        threading.Thread(target=service.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(service.server_close)
        self.addCleanup(service.shutdown)
        self.addCleanup(release.set)

        prefix = self.tmp / "nginx-served"
        (prefix / "cert").mkdir(parents=True)
        made = run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", f"/CN={HOST}",
                    "-keyout", str(prefix / "cert" / "privkey.pem"), "-out", str(prefix / "cert" / "fullchain.pem")])
        self.assertEqual(made.returncode, 0, made.stderr)
        site = self.rendered("nginx-site.conf")
        entrance = prefix / "a.sock"
        for listen, name in (("listen 443 ssl", "a.sock"), ("listen [::]:443 ssl", "b.sock")):
            self.assertIn(listen, site)
            site = site.replace(listen, f"listen unix:{prefix}/{name} ssl")
        phone = f"http://{self.layout['PHONE_HOST']}:{self.layout['PHONE_PORT']}"
        self.assertIn(phone, site)
        site = site.replace(phone, f"http://127.0.0.1:{service.server_address[1]}")
        (prefix / "site.conf").write_text(private(site, prefix),
                                          encoding="utf-8")
        temp = "".join(f"    {kind}_temp_path {prefix}/tmp-{kind};\n"
                       for kind in ("client_body", "proxy", "fastcgi", "uwsgi", "scgi"))
        (prefix / "nginx.conf").write_text(
            f"daemon off;\nmaster_process off;\npid {prefix}/nginx.pid;\nerror_log {prefix}/error.log warn;\n"
            f"events {{ worker_connections 1024; }}\n"
            f"http {{\n    access_log off;\n{temp}"
            f"    set_real_ip_from unix:;\n    real_ip_header X-Played-Client;\n"
            f"    include {prefix}/site.conf;\n}}\n", encoding="utf-8")
        nginx = subprocess.Popen(["nginx", "-p", str(prefix), "-c", str(prefix / "nginx.conf")],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)

        def stop() -> None:
            nginx.terminate()
            try:
                nginx.wait(10)
            except subprocess.TimeoutExpired:
                nginx.kill()
                nginx.wait(10)
            nginx.stderr.close()
        self.addCleanup(stop)
        deadline = time.monotonic() + 20
        while not entrance.exists():
            self.assertIsNone(nginx.poll(), "nginx ended: " + ((prefix / "error.log").read_text() if (prefix / "error.log").exists() else ""))
            self.assertLess(time.monotonic(), deadline, "nginx did not start listening")
            time.sleep(0.05)

        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE

        class Browser(http.client.HTTPSConnection):

            def __init__(self, client: str) -> None:
                super().__init__(HOST, timeout=30, context=context)
                self.client = client

            def connect(self) -> None:
                plain = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                plain.settimeout(self.timeout)
                plain.connect(str(entrance))
                self.sock = context.wrap_socket(plain, server_hostname=HOST)

            def ask(self, method: str, path: str, body: bytes | None = None) -> int:
                self.request(method, path, body=body, headers={"Host": HOST, "X-Played-Client": self.client})
                response = self.getresponse()
                response.read()
                return response.status

        def once(client: str, method: str, path: str, body: bytes | None = None) -> int:
            browser = Browser(client)
            try:
                return browser.ask(method, path, body)
            finally:
                browser.close()

        def explain() -> str:
            return (prefix / "error.log").read_text(encoding="utf-8", errors="replace")[-3000:]

        person = "198.51.100.7"
        stream = Browser(person)
        self.addCleanup(stream.close)
        stream.request("GET", "/c/events", headers={"Host": HOST, "X-Played-Client": person})
        self.assertEqual(stream.getresponse().status, 200)
        files_opening, other_opening = self.first_opening()
        with ThreadPoolExecutor(max_workers=48) as pool:
            got = list(pool.map(lambda n: once(person, "GET", f"/static/js/file-{n}.js"), range(2 * files_opening)))
            got += list(pool.map(lambda n: once(person, "GET", f"/c/made-up-call-{n}"), range(2 * other_opening)))
            got += list(pool.map(lambda n: once(person, "GET", f"/user_uploads/2/ab/picture-{n}/a.png"), range(100)))
        self.assertEqual(set(got), {200}, explain())
        self.assertEqual(len(got), 2 * (files_opening + other_opening) + 100)
        upload = Browser(person)
        self.addCleanup(upload.close)
        began = time.monotonic()
        parts = [upload.ask("PUT", f"/c/upload/part?id=made-up&offset={n * 262144}", b"x" * 1024) for n in range(200)]
        self.assertEqual(set(parts), {200}, explain())
        self.assertGreater(time.monotonic() - began, 1.0, "200 parts at 100 a second: held back, not refused")
        self.assertEqual({real for _, path, real in seen if path.startswith("/c/")}, {person},
                         "the service is told the client's address in X-Real-IP")

        flooder = "203.0.113.9"
        before = len(seen)
        began = time.monotonic()
        with ThreadPoolExecutor(max_workers=32) as pool:
            got = list(pool.map(lambda n: once(flooder, "GET", "/c/me"), range(900)))
        elapsed = time.monotonic() - began
        self.assertEqual(set(got), {200, 429}, explain())
        passed = sum(1 for _, _, real in seen[before:] if real == flooder)
        self.assertEqual(passed, got.count(200))
        self.assertLessEqual(passed, 300 + 30 * elapsed + 5, f"{passed} of 900 in {elapsed:.1f} s")
        self.assertGreaterEqual(passed, 300)
        self.assertEqual(once("198.51.100.8", "GET", "/c/me"), 200)
        self.assertEqual(once(flooder, "GET", "/static/app.css"), 200, explain())

        flooder = "203.0.113.10"
        before = len(seen)
        began = time.monotonic()
        with ThreadPoolExecutor(max_workers=32) as pool:
            got = list(pool.map(lambda n: once(flooder, "GET", f"/static/js/file-{n}.js"), range(900)))
        elapsed = time.monotonic() - began
        self.assertEqual(set(got), {200, 429}, explain())
        passed = sum(1 for _, _, real in seen[before:] if real == flooder)
        self.assertEqual(passed, got.count(200))
        self.assertLessEqual(passed, 460 + 50 * elapsed + 5, f"{passed} of 900 in {elapsed:.1f} s")
        self.assertGreaterEqual(passed, 460)
        self.assertEqual(once(flooder, "GET", "/c/me"), 200, explain())
        self.assertEqual(once("198.51.100.8", "GET", "/static/app.css"), 200)

        with ThreadPoolExecutor(max_workers=16) as pool:
            began = time.monotonic()
            got = list(pool.map(lambda n: once(f"2001:db8:1:2::{n + 1:x}", "POST", "/auth/verify", b"{}"), range(80)))
            elapsed = time.monotonic() - began
        self.assertLessEqual(got.count(200), 30 + 2 * elapsed + 2, f"80 addresses of one /64 in {elapsed:.1f} s")
        self.assertGreaterEqual(got.count(200), 30)
        self.assertEqual(set(got), {200, 429})
        self.assertEqual(once("2001:db8:1:3::1", "POST", "/auth/verify", b"{}"), 200, "the next /64 is another client")

        before = len(seen)
        with ThreadPoolExecutor(max_workers=60) as pool:
            began = time.monotonic()
            got = list(pool.map(lambda n: once(f"2001:db8:{n + 16:x}::1", "POST", "/auth/enroll", b"{}"), range(60)))
            elapsed = time.monotonic() - began
        enrolments = [entry for entry in seen[before:] if entry[:2] == ("POST", "/auth/enroll")]
        self.assertEqual(len(enrolments), got.count(200))
        self.assertLessEqual(len(enrolments), 12 + 4 * elapsed + 2, f"60 enrolments in {elapsed:.1f} s")
        self.assertGreaterEqual(len(enrolments), 12)
        self.assertEqual(set(got), {200, 429})
        self.assertEqual(once("2001:db8:ffff::1", "GET", "/auth/enroll"), 200)
        self.assertEqual(once("2001:db8:ffff::1", "GET", "/c/me"), 200)
        self.assertEqual(once(person, "GET", "/c/conversations"), 200)

        def announced(path: str, length: int, body: bytes | None = None) -> tuple[int, str | None]:
            browser = Browser("203.0.113.44")
            try:
                browser.putrequest("POST", path)
                for key, value in (("X-Played-Client", browser.client), ("Content-Length", str(length))):
                    browser.putheader(key, value)
                browser.endheaders(body)
                response = browser.getresponse()
                response.read()
                return response.status, response.getheader("Server")
            finally:
                browser.close()

        before = len(seen)
        got = [announced("/auth/enroll?" + "q" * 3000, 9000) for _ in range(40)]
        got += [announced("/c/send?" + "q" * 3000, 2_000_000) for _ in range(40)]
        self.assertEqual(set(got), {(413, "nginx")}, explain())
        self.assertEqual(announced("/auth/verify", 2, b"{}"), (200, "nginx"), explain())
        self.assertEqual(len(seen), before + 1, "none of the refused ones reached the service")
        time.sleep(0.5)
        self.assertNotIn("too large body", explain())
        self.assertEqual((prefix / "site-error.log").read_text(encoding="utf-8"), "")

    def test_the_site_has_an_error_log_of_its_own_and_names_no_version(self) -> None:
        outside, locations = self.site()
        self.assertEqual(re.findall(r"(?m)^\s*error_log\s+(.+);$", outside), [f"{SITE_LOG} crit"])
        self.assertEqual(re.findall(r"(?m)^\s*server_tokens\s+(.+);$", outside), ["off"])
        for name, body in locations.items():
            self.assertNotIn("error_log", body, name)
            self.assertNotIn("server_tokens", body, name)
        site = self.rendered("nginx-site.conf")
        self.assertLess(site.index("\nserver {"), site.index("error_log /"))
        self.assertLess(site.index("\nserver {"), site.index("server_tokens off;"))


    def private_nginx(self, name: str, service_port: int, *, unbuffered: bool = False, beside: str = "") -> int:
        import socket
        import time

        prefix = self.tmp / name
        (prefix / "cert").mkdir(parents=True)
        made = run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", f"/CN={HOST}",
                    "-keyout", str(prefix / "cert" / "privkey.pem"), "-out", str(prefix / "cert" / "fullchain.pem")])
        self.assertEqual(made.returncode, 0, made.stderr)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        site = self.rendered("nginx-site.conf")
        for listen, own in (("listen 443 ssl", f"listen 127.0.0.1:{port} sndbuf=8k ssl"),
                            ("listen [::]:443 ssl", f"listen unix:{prefix}/b.sock ssl")):
            self.assertIn(listen, site)
            site = site.replace(listen, own)
        phone = f"http://{self.layout['PHONE_HOST']}:{self.layout['PHONE_PORT']}"
        self.assertIn(phone, site)
        site = site.replace(phone, f"http://127.0.0.1:{service_port}")
        if unbuffered:
            self.assertEqual(site.count("    proxy_buffering on;\n"), 1)
            site = site.replace("    proxy_buffering on;\n", "    proxy_buffering off;\n")
        (prefix / "site.conf").write_text(private(site, prefix),
                                          encoding="utf-8")
        temp = "".join(f"    {kind}_temp_path {prefix}/tmp-{kind};\n"
                       for kind in ("client_body", "proxy", "fastcgi", "uwsgi", "scgi"))
        (prefix / "nginx.conf").write_text(
            f"daemon off;\nmaster_process off;\npid {prefix}/nginx.pid;\nerror_log {prefix}/error.log warn;\n"
            f"events {{ worker_connections 1024; }}\n"
            f"http {{\n    access_log off;\n{temp}{beside.format(port=port, prefix=prefix)}"
            f"    include {prefix}/site.conf;\n}}\n", encoding="utf-8")
        nginx = subprocess.Popen(["nginx", "-p", str(prefix), "-c", str(prefix / "nginx.conf")],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def stop() -> None:
            nginx.terminate()
            try:
                nginx.wait(10)
            except subprocess.TimeoutExpired:
                nginx.kill()
                nginx.wait(10)
        self.addCleanup(stop)
        self.stop_nginx = stop
        self.nginx_said = lambda: ((prefix / "error.log").read_text(encoding="utf-8", errors="replace")[-3000:]
                                   if (prefix / "error.log").exists() else "")
        self.nginx_spooled = lambda: [str(path) for path in (prefix / "tmp-proxy").rglob("*") if path.is_file()]
        deadline = time.monotonic() + 20
        while True:
            self.assertIsNone(nginx.poll(), "nginx ended: " + self.nginx_said())
            try:
                socket.create_connection(("127.0.0.1", port), 0.5).close()
                return port
            except OSError:
                self.assertLess(time.monotonic(), deadline, "nginx did not start listening")
                time.sleep(0.05)

    def needs_nginx(self) -> "ssl.SSLContext":
        import ssl

        if shutil.which("nginx") is None or shutil.which("openssl") is None:
            self.skipTest("no nginx or no openssl")
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return context

    def test_a_connection_to_this_host_name_carries_64_requests_at_once(self) -> None:
        import socket
        import ssl
        import struct

        self.needs_nginx()
        port = self.private_nginx("nginx-streams-told", 9, beside=(
            "    server {{\n        listen 127.0.0.1:{port} ssl http2 default_server;\n        server_name other.example.org;\n"
            "        ssl_certificate {prefix}/cert/fullchain.pem;\n        ssl_certificate_key {prefix}/cert/privkey.pem;\n"
            "        http2_max_concurrent_streams 128;\n        return 444;\n    }}\n"))

        def told(name: str) -> int:
            context = ssl.create_default_context()
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            context.set_alpn_protocols(["h2"])
            with socket.create_connection(("127.0.0.1", port), 10) as plain:
                with context.wrap_socket(plain, server_hostname=name) as connection:
                    self.assertEqual(connection.selected_alpn_protocol(), "h2", self.nginx_said())
                    connection.sendall(b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n" + bytes(3) + b"\x04" + bytes(5))

                    def read(count: int) -> bytes:
                        data = b""
                        while len(data) < count:
                            more = connection.recv(count - len(data))
                            self.assertTrue(more, "the connection ended before nginx's settings came")
                            data += more
                        return data

                    while True:
                        head = read(9)
                        length, kind, flags = int.from_bytes(head[:3], "big"), head[3], head[4]
                        body = read(length)
                        if kind == 4 and not flags & 1:
                            settings = dict(struct.unpack(">HI", body[at:at + 6]) for at in range(0, length, 6))
                            return settings[3]

        (streams,) = re.findall(r"http2_max_concurrent_streams (\d+);", self.rendered("nginx-site.conf"))
        self.assertEqual(int(streams), 64)
        self.assertEqual(told(HOST), 64, self.nginx_said())
        self.assertEqual(told("other.example.org"), 128, "the test would not see whose number a connection is told")

    def test_a_slow_reader_holds_none_of_the_services_connections(self) -> None:
        import http.client
        import socket
        import time
        from tests.helpers import Instance, raw_exchange

        context = self.needs_nginx()
        slots = 6
        together, own = (int(number) for number in
                         re.findall(r"limit_conn zcbconsole_large\w+ (\d+);", self.site()[1][self.LARGE_FILES]))
        self.assertEqual(own, slots, "one client's share of the large files is enough to take the whole service")
        instance = Instance(max_connections=slots)
        self.addCleanup(instance.close)
        files, largest = self.public_files(), self.largest_public_files()
        of_the_page, on_demand = "/static/large.js", max(files, key=files.__getitem__)
        self.assertEqual(self.location_of(on_demand), self.LARGE_FILES)
        (instance.static / "vendor").mkdir()
        (instance.static / "large.js").write_bytes(b"/" * largest["/static/"])
        (instance.static / on_demand.removeprefix("/static/")).write_bytes(b"/" * files[on_demand])
        for name in ("small.js", "vendor/pdf.min.js"):
            (instance.static / name).write_bytes(b"// made up\n")

        def service() -> bytes:
            return raw_exchange(instance.phone_port, b"GET /static/small.js HTTP/1.1\r\nHost: x\r\n"
                                                     b"Connection: close\r\n\r\n").split(b"\r\n", 1)[0]

        def service_is_free(why: str) -> None:
            deadline = time.monotonic() + 20
            while service() != b"HTTP/1.1 200 OK":
                self.assertLess(time.monotonic(), deadline, why + self.nginx_said())
                time.sleep(0.1)

        def slow_reader(port: int, path: str, client: str = "127.0.0.1") -> socket.socket:
            plain = socket.socket()
            plain.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2048)
            plain.settimeout(20)
            plain.bind((client, 0))
            plain.connect(("127.0.0.1", port))
            reader = context.wrap_socket(plain, server_hostname=HOST)
            self.addCleanup(reader.close)
            reader.sendall(f"GET {path} HTTP/1.1\r\nHost: {HOST}\r\n\r\n".encode())
            self.assertTrue(reader.recv(64).startswith(b"HTTP/1.1 200"), self.nginx_said())
            return reader

        port = self.private_nginx("nginx-slow-unbuffered", instance.phone_port, unbuffered=True)
        for path in (of_the_page, on_demand):
            readers = [slow_reader(port, path) for _ in range(slots)]
            time.sleep(0.5)
            self.assertEqual({service() for _ in range(3)}, {b"HTTP/1.1 503 Service Unavailable"},
                             "these readers do not hold the service even unbuffered: the test shows nothing")
            for reader in readers:
                reader.close()
            service_is_free("the service stayed full after the readers left")
        self.stop_nginx()

        port = self.private_nginx("nginx-slow", instance.phone_port)

        def status_of(path: str, client: str = "127.0.0.1") -> int:
            asked = http.client.HTTPSConnection("127.0.0.1", port, timeout=20, context=context, source_address=(client, 0))
            try:
                asked.request("GET", path, headers={"Host": HOST})
                answer = asked.getresponse()
                answer.read()
                return answer.status
            finally:
                asked.close()

        def nobody_notices() -> None:
            time.sleep(0.5)
            self.assertEqual({service() for _ in range(3)}, {b"HTTP/1.1 200 OK"}, self.nginx_said())
            self.assertEqual(self.nginx_spooled(), [], "nothing of an answer on nginx's disk")

        readers = [slow_reader(port, of_the_page) for _ in range(slots)]
        nobody_notices()
        readers += [slow_reader(port, of_the_page) for _ in range(64 - slots)]
        self.assertEqual({status_of(path) for path in ("/static/small.js", "/", "/sw.js", "/manifest.webmanifest")},
                         {429}, self.nginx_said())
        self.assertEqual(status_of("/c/me"), 401, "everything else of this client goes on")
        nobody_notices()

        self.assertEqual(status_of(on_demand), 200, self.nginx_said())
        readers += [slow_reader(port, on_demand) for _ in range(own)]
        nobody_notices()
        spellings = ("/static/vendor/pdf.min.js", "/static/vendor%2Fpdf.min.js", "/static/vendor/pdf%2Emin.js?again")
        self.assertEqual([status_of(path) for path in spellings], [429] * 3, self.nginx_said())
        self.assertEqual([status_of(path, "127.0.0.2") for path in (*spellings, "/static/small.js")], [200] * 4, self.nginx_said())
        clients = [f"127.0.0.{n}" for n in range(2, 1 + together // own)]
        readers += [slow_reader(port, on_demand, client) for client in clients for _ in range(own)]
        self.assertEqual(len(readers), 64 + together)
        nobody_notices()
        self.assertEqual(status_of(on_demand, "127.0.0.99"), 429, "one more than everybody's, from a client that has none")
        self.assertEqual(status_of("/static/small.js", "127.0.0.99"), 200, "the page itself goes on")
        for reader in readers:
            reader.close()
        self.stop_nginx()

    def test_what_has_to_stream_through_the_site_still_does(self) -> None:
        import hashlib
        import http.client
        import json
        import time
        from tests.fake_auth import COOKIE
        from tests.helpers import Instance
        from zcb_console.uploads import PART_BYTES

        context = self.needs_nginx()
        origin = f"https://{HOST}"
        instance = Instance(public_origin=origin)
        self.addCleanup(instance.close)
        ada = instance.person("Ada", 1, role="owner")
        port = self.private_nginx("nginx-streams", instance.phone_port)
        sent = {"Host": HOST, "Cookie": f"{COOKIE}={ada.cookie}", "X-ZCB": "1", "Origin": origin}

        def through() -> http.client.HTTPSConnection:
            connection = http.client.HTTPSConnection("127.0.0.1", port, timeout=60, context=context)
            self.addCleanup(connection.close)
            return connection

        stream = through()
        stream.request("GET", "/c/events", headers=sent)
        events = stream.getresponse()
        self.assertEqual((events.status, events.getheader("Content-Type")), (200, "text/event-stream; charset=utf-8"),
                         self.nginx_said())
        self.assertEqual(events.readline(), b": connected\n")
        began = time.monotonic()
        instance.app.hub.publish_phone(instance.app.store.person_by_auth(1)["id"], "made-up", {"n": 1})
        line = b""
        while not line.startswith(b"event: "):
            line = events.readline()
            self.assertTrue(line, "the stream ended")
        self.assertEqual(line, b"event: made-up\n")
        self.assertLess(time.monotonic() - began, 10, "an event waited in a buffer")

        size = instance.config.max_upload_bytes
        self.assertEqual(size, 50 * 1024 * 1024)
        page = through()

        def ask(method: str, path: str, body: bytes | None = None, **headers: str) -> tuple[int, bytes]:
            page.request(method, path, body=body, headers={**sent, **headers})
            answer = page.getresponse()
            return answer.status, answer.read()

        status, body = ask("POST", "/c/upload/start", json.dumps({"name": "made-up.bin", "size": size}).encode(),
                           **{"Content-Type": "application/json"})
        self.assertEqual(status, 200, (body, self.nginx_said()))
        upload = json.loads(body)["id"]
        whole = hashlib.sha256()
        done = None
        for number in range(size // PART_BYTES):
            part = bytes([number % 251]) * PART_BYTES
            whole.update(part)
            status, body = ask("PUT", f"/c/upload/part?id={upload}&offset={number * PART_BYTES}", part,
                               **{"Content-Type": "application/octet-stream"})
            self.assertEqual(status, 200, (number, body, self.nginx_said()))
            done = json.loads(body)
        self.assertTrue(done.get("done"), done)

        page.request("GET", done["url"], headers=sent)
        answer = page.getresponse()
        self.assertEqual((answer.status, answer.getheader("Content-Length")), (200, str(size)), self.nginx_said())
        got = hashlib.sha256()
        while chunk := answer.read(1024 * 1024):
            got.update(chunk)
        self.assertEqual(got.hexdigest(), whole.hexdigest())
        status, body = ask("GET", done["url"], Range=f"bytes={PART_BYTES - 2}-{PART_BYTES + 1}")
        self.assertEqual((status, body), (206, bytes([0, 0, 1, 1])))
        self.assertEqual(self.nginx_spooled(), [], "nothing of an answer on nginx's disk")
        stream.close()

    def test_the_rule_is_ours_alone(self) -> None:
        text = self.rendered("firewall.nft")
        rules = code(text)
        table = self.layout["NFT_TABLE"]
        self.assertEqual(set(re.findall(r"\btable\s+(\S+\s+\S+)", rules)), {f"inet {table}"})
        self.assertNotIn("flush", rules)
        (rule,) = [line.strip() for line in rules.splitlines() if "reject" in line]
        for part in ('oifname "lo"', f"ip daddr {self.layout['BOT_HOST']}", f"tcp dport {self.layout['BOT_PORT']}",
                     "ct state new", f'meta skuid != "{ME}"'):
            self.assertIn(part, rule)
        self.assertNotIn("accept", rule)
        self.assertIn("policy accept", rules, "everything the one rule does not name passes")
        firewall = unit(self.rendered("coding-wand-console-firewall.service"))["Service"]
        self.assertEqual(values(firewall, "ExecStart"), [f"/usr/sbin/nft -f {self.layout['OPT']}/firewall.nft"])
        self.assertEqual(values(firewall, "ExecStop"), [f"/usr/sbin/nft delete table inet {table}"])


    def test_the_phone_listener_is_kept_to_nginxs_user_and_root(self) -> None:
        out = self.tmp / "rendered-nginx-user"
        self.render(out, "--nginx-user", "made-up-web")
        rules = code((out / "firewall.nft").read_text(encoding="utf-8"))
        bot, phone = [line.strip() for line in rules.splitlines() if "reject" in line]
        self.assertEqual(bot, [line.strip() for line in code(self.rendered("firewall.nft")).splitlines() if "reject" in line][0])
        self.assertEqual(phone, f'oifname "lo" ip daddr {self.layout["PHONE_HOST"]} tcp dport {self.layout["PHONE_PORT"]} '
                                'ct state new meta skuid != "root" meta skuid != "made-up-web" counter reject with tcp reset')
        self.assertEqual(re.sub(r'meta skuid != "[^"]+"', "WHO", phone).replace(str(self.layout["PHONE_PORT"]), "PORT")
                         .replace("WHO WHO", "WHO"),
                         re.sub(r'meta skuid != "[^"]+"', "WHO", bot).replace(str(self.layout["BOT_PORT"]), "PORT"))
        self.assertEqual(set(re.findall(r"\btable\s+(\S+\s+\S+)", rules)), {f"inet {self.layout['NFT_TABLE']}"})
        self.assertNotRegex((out / "firewall.nft").read_text(encoding="utf-8"), r"@[A-Z0-9_]+@")
        for name in (*UNITS, "nginx-site.conf", "bot.env"):
            self.assertEqual((out / name).read_text(encoding="utf-8"), self.rendered(name), name)
        for name in ('a b', 'x";', "Root", "", "-u", "a" * 40):
            done = run(["bash", str(HERE / "install.sh"), "--host", HOST, "--render", str(self.tmp / "never"),
                        "--bot-user", ME, "--bot-config", str(self.config), "--nginx-user", name], env=self.env)
            self.assertEqual(done.returncode, 2, (name, done.stderr))
            self.assertFalse((self.tmp / "never").exists())


class Check(Fixture):
    def test_who_nginx_runs_as_is_asked_by_root_or_named(self) -> None:
        done = self.check()
        self.assertIn("skipped  who do nginx's workers run as? Only root can ask nginx.", done.stdout)
        done = self.check("--nginx-user", "daemon")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("ok       nginx's workers run as daemon: only daemon and root will be able to connect to the page's port", done.stdout)
        done = self.check("--nginx-user", "made-up-nobody-of-that-name")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("PROBLEM  there's no user made-up-nobody-of-that-name (--nginx-user)", done.stdout)
        self.assertEqual(done.stdout.count("PROBLEM"), 1)
        for line in self.asked():
            self.assertRegex(line, ASKED_ONLY)

    def test_the_repositorys_path_is_one_plain_line_of_the_bots_settings(self) -> None:
        spaced = self.tmp / "repo with a space"
        if not spaced.is_symlink():
            spaced.symlink_to(self.tmp / "repo")
        done = self.check(repo=spaced.name)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("PROBLEM  the repository's path (--repo) must be an absolute path made of letters, digits and ._/+- only, "
                      "because it goes into the Bot's settings as one line", done.stdout)
        self.assertEqual(done.stdout.count("PROBLEM"), 1, "the version itself is there")

    def test_it_passes_lists_the_steps_and_changes_nothing(self) -> None:
        done = self.check()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("PROBLEM", done.stdout)
        self.assertIn(f"the repository has the version {self.commit[:12]}", done.stdout)
        self.assertIn("workspace roots named there: 2\n", done.stdout)
        for step in (self.layout["SERVICE_USER"], self.layout["OPT"], f"{self.layout['ETC']}/bot.env",
                     self.layout["BOT_UNIT"], self.layout["ADMIN"], f"nft table inet {self.layout['NFT_TABLE']}"):
            self.assertIn(step, done.stdout)
        self.assertNotIn(self.layout["NGINX_SITE"], done.stdout, "--no-site")
        for value in PRINTED_NEVER:
            self.assertNotIn(value, done.stdout + done.stderr)
        asked = self.asked()
        self.assertTrue(asked)
        for line in asked:
            self.assertRegex(line, ASKED_ONLY)
        for path in (self.layout["OPT"], self.layout["VAR"], self.layout["ADMIN"]):
            self.assertFalse(os.path.exists(path) and os.stat(path).st_mtime > self.config.stat().st_mtime, path)


    def test_a_trial_beside_the_existing_instance(self) -> None:
        self.system(**{"active-UNIT": ""})
        done = self.check()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"ok       a trial: the console's Bot runs beside the existing Bot ({self.existing})", done.stdout)
        self.assertIn("for a trial beside the existing Bot", done.stdout, "the step names the state")
        self.assertNotIn("NOTE", done.stdout)

    def test_a_trial_while_the_existing_instance_does_not_run_is_said_and_not_refused(self) -> None:
        done = self.check()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("PROBLEM", done.stdout)
        (note,) = [line for line in done.stdout.splitlines() if line.startswith("  NOTE ")]
        self.assertIn(f"the existing Bot ({self.existing}) isn't running, and you didn't give --only-bot", note)
        self.assertIn("no Bot watches the units", note)
        self.assertIn("Notes: 1 (see above). They don't stop a run, but read them first.", done.stdout)

    def test_the_only_bot_is_refused_while_the_existing_instance_runs(self) -> None:
        for state in ({"active-UNIT": ""}, {"state-UNIT": "activating"}, {"state-UNIT": "deactivating"},
                      {"state-UNIT": "reloading"}):
            with self.subTest(state=state):
                self.system(**state)
                done = self.check("--only-bot")
                self.assertEqual(done.returncode, 1, done.stdout)
                (problem,) = [line for line in done.stdout.splitlines() if line.startswith("  PROBLEM ")]
                self.assertIn(f"you gave --only-bot, but the existing Bot ({self.existing}) is running", problem)
                self.assertIn("Both would have the machine's duties", problem)
                self.assertIn("A real run would stop there, before changing anything.", done.stdout)
                for line in self.asked():
                    self.assertRegex(line, ASKED_ONLY)
                for name in state:
                    (self.tmp / name.replace("UNIT", self.existing)).unlink()

    def test_the_only_bot_once_the_existing_instance_is_stopped(self) -> None:
        for state in ({}, {"state-UNIT": "failed"}, {"state-UNIT": "unknown"}):
            with self.subTest(state=state):
                self.system(**state)
                done = self.check("--only-bot")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertNotIn("PROBLEM", done.stdout)
                self.assertNotIn("NOTE", done.stdout)
                self.assertIn(f"ok       the existing Bot ({self.existing}) isn't running. The console's Bot is "
                              "the only one, with that Bot's number of turns at once and its unit watcher "
                              "(units: 2)", done.stdout)
                self.assertIn("for this user's only Bot on this machine", done.stdout, "the step names the state")
                for value in PRINTED_NEVER:
                    self.assertNotIn(value, done.stdout + done.stderr)

    def test_the_only_bot_while_the_existing_instance_is_still_enabled(self) -> None:
        self.system(**{"enabled-UNIT": ""})
        done = self.check("--only-bot")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        (note,) = [line for line in done.stdout.splitlines() if line.startswith("  NOTE ")]
        self.assertIn(f"{self.existing} is stopped but still enabled", note)
        self.assertIn(f"sudo systemctl disable {self.existing}", note)
        self.system(**{"active-UNIT": ""})
        self.assertNotIn("NOTE", self.check().stdout)

    def test_drop_ins_of_the_existing_unit_are_counted(self) -> None:
        self.system(**{"active-UNIT": "", "dropins": "/etc/made-up-drop-in/a.conf /etc/made-up-drop-in/b.conf\n"})
        done = self.check()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        (note,) = [line for line in done.stdout.splitlines() if line.startswith("  NOTE ")]
        self.assertIn(f"{self.existing} has drop-in files (2)", note)
        self.assertIn(f"systemctl cat {self.existing}", note)
        self.assertNotIn("made-up-drop-in", done.stdout + done.stderr)

    def test_no_version_named(self) -> None:
        done = self.check(installer=self.copy_with_commit("installer-zeros", ZEROS))
        self.assertEqual(done.returncode, 1)
        self.assertIn("PROBLEM  this script doesn't name a version yet", done.stdout)
        self.assertIn("A real run would stop there, before changing anything.", done.stdout)

    def test_a_version_the_repository_does_not_have(self) -> None:
        done = self.check(installer=self.copy_with_commit("installer-other", "1" * 40))
        self.assertEqual(done.returncode, 1)
        self.assertRegex(done.stdout, r"PROBLEM  the version 111111111111 can't be taken from the repository \S+ \(--repo\): "
                                      r"the repository has no object 1{40} \(the commit this installer names\)")
        self.assertEqual(done.stdout.count("PROBLEM"), 1)

    def test_a_version_named_by_sha256(self) -> None:
        done = self.check(installer=self.copy_with_commit("installer-sha256", "ab" * 32))
        self.assertEqual(done.returncode, 1)
        self.assertIn("PROBLEM  this script's COMMIT= line has a name of 64 digits (SHA-256)", done.stdout)

    def test_a_version_without_the_bots_end_of_the_link(self) -> None:
        done = self.check(installer=self.copy_with_commit("installer-without-link", self.commit_without_link),
                          repo="repo-without-link")
        self.assertEqual(done.returncode, 1)
        self.assertRegex(done.stdout, r"PROBLEM  the version \w{12} can't be taken from the repository \S+ \(--repo\): "
                                      r"the version \w{12} has no src/coding_wand/console_link\.py")
        self.assertEqual(done.stdout.count("PROBLEM"), 1)

    def test_a_version_that_was_replaced_in_the_repository(self) -> None:
        repo = self.tmp / "repo-replaced"
        pinned = committed(repo, {path: b"# made up\n" for path in (
            "src/coding_wand/__main__.py", "tools/audit_cli.py", "console/zcb_console/__main__.py",
            "console/zcb_console/static/index.html", "console/zcb_auth/__main__.py", "deploy/console/install.sh")})
        other = committed(repo, {"src/coding_wand/console_link.py": b"# made up, not what was reviewed\n"})
        git(repo, "replace", pinned, other)
        git(repo, "cat-file", "-e", f"{pinned}:src/coding_wand/console_link.py")
        done = self.check(installer=self.copy_with_commit("installer-replaced", pinned), repo="repo-replaced")
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertRegex(done.stdout, r"PROBLEM  [^\n]*the version \w{12} has no src/coding_wand/console_link\.py")
        done = run(["/usr/bin/python3", "-I", str(HERE / "pinned_tree.py"), pinned, "src", "--",
                    "git", "-C", str(repo), "cat-file", "--batch"], env=GIT_ENV)
        self.assertEqual(done.returncode, 1)
        self.assertIn(f"object {pinned} (the commit this installer names) doesn't match its name", done.stderr)
        self.assertIn("another object", done.stderr)

    def test_git_only_hands_out_objects_and_root_hashes_them(self) -> None:
        script = code((HERE / "install.sh").read_text(encoding="utf-8"))
        called = [line.strip() for line in script.splitlines() if re.search(r"(?<![\w.-])git(?![\w.-])", line)
                  and "tools+=(" not in line]
        self.assertEqual(called, ['GIT_NO_REPLACE_OBJECTS=1 git -C "$ASKED" cat-file --batch 2>&1)"; then',
                                  '-- "${BOT_RUN[@]}" GIT_NO_REPLACE_OBJECTS=1 git -C "$REPO" cat-file --batch 2>&1)"'])
        self.assertIn('if ! SAID="$(/usr/bin/python3 -I "$HERE/pinned_tree.py" "$COMMIT" --into "$STAGE/tree" \\\n', script)
        head = script[:script.index('exec /bin/bash "$STAGE/tree/deploy/console/install.sh" --pinned')]
        self.assertEqual(re.findall(r'"\$HERE/([^"./][^"]*)"', head), ["pinned_tree.py"])
        self.assertNotRegex(head, r"(?m)^\s*(\.|source)\s")
        self.assertLess(len(head.splitlines()), 63, "few enough lines to read before sudo")
        self.assertIn('PINNED="$(/usr/bin/python3 -I "$HERE/pinned_tree.py" "$COMMIT" "$@" "${need[@]}" "${TREE_PATHS[@]}" \\\n',
                      script)
        self.assertNotRegex(script, r"\b(archive|ls-tree)\b")
        built = script.index('pinned_tree --into "$OPT/app.new"')
        self.assertLess(script.index('rm -rf "$OPT/app.new"'), built)
        self.assertLess(built, script.index('mv "$OPT/app.new" "$OPT/app"'))
        between = script[script.index('rm -rf "$OPT/app.new"'):script.index('VENV_PRINT="$(venv_print "$VENV")"')]
        self.assertNotRegex(between, r"\btar\b")

    def test_a_filter_or_a_rewritten_object_in_the_repository(self) -> None:
        filtered = self.tmp / "repo-filtered"
        shutil.copytree(self.tmp / "repo", filtered)
        (filtered / ".git" / "info").mkdir(exist_ok=True)
        (filtered / ".git" / "info" / "attributes").write_text("console/zcb_console/__main__.py filter=swap\n", encoding="utf-8")
        git(filtered, "config", "filter.swap.smudge", "sed -e s/made/OTHER/")
        done = self.check(repo="repo-filtered")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertRegex(done.stdout, rf"ok       the repository has the version {self.commit[:12]}: \d+ files in \d+ "
                                      r"directories, and the hash of every object is the name the commit gives it")
        import zlib

        rewritten = self.tmp / "repo-rewritten"
        shutil.copytree(self.tmp / "repo", rewritten)
        name = git(rewritten, "rev-parse", f"{self.commit}:console/zcb_auth/__main__.py").decode().strip()
        loose = rewritten / ".git" / "objects" / name[:2] / name[2:]
        loose.chmod(0o644)
        loose.write_bytes(zlib.compress(b"blob 14\0# made up too\n"))
        done = self.check(repo="repo-rewritten")
        self.assertEqual(done.returncode, 1, done.stdout)
        (problem,) = [line for line in done.stdout.splitlines() if line.startswith("  PROBLEM ")]
        self.assertRegex(problem, rf"the version {self.commit[:12]} can't be taken from the repository \S+ \(--repo\): object {name} "
                                  r"\(the file [\w/.]+\) doesn't match its name: what the repository handed out "
                                  r"is another object, [0-9a-f]{40}$")
        self.assertIn("A real run would stop there, before changing anything.", done.stdout)

    def test_root_reads_nothing_in_the_bots_users_virtual_environment(self) -> None:
        script = code((HERE / "install.sh").read_text(encoding="utf-8"))
        self.assertNotRegex(script, r'cp -a\S* "\$VENV', "root's own copy follows a link swapped in while it runs")
        self.assertNotRegex(script, r'(?m)^\s*\{? *(cat|find) "\$1/', "the print is read by the Bot's user")
        block = script[script.index('rm -rf "$OPT/venv.new" "$OPT/venv.stage"'):script.index('rmdir "$OPT/venv.stage"')]
        steps = ['install -d -o root -g root -m 700 "$OPT/venv.stage"',
                 'bot_tool tar -c --hard-dereference -C "$VENV" . > "$OPT/venv.stage/stream"',
                 'if ! stream_is_plain "$OPT/venv.stage/stream"; then',
                 'tar -x -f "$OPT/venv.stage/stream" -C "$OPT/venv.stage/venv" --no-same-owner --no-same-permissions',
                 'find "$OPT/venv.stage/venv" ! -type f ! -type d ! -type l -print -quit',
                 'chown -R -h root:root "$OPT/venv.stage/venv"', 'chmod -R u=rwX,go=rX,ug-s "$OPT/venv.stage/venv"',
                 'mv "$OPT/venv.stage/venv" "$OPT/venv.new"']
        places = [block.index(step) for step in steps]
        self.assertEqual(places, sorted(places))

    def test_root_looks_into_other_users_trees_as_those_users(self) -> None:
        theirs = r"\$(INSTANCE|VENV|REPO|BOT_CONFIG|BOT_DIR/state|BOT_DIR/data|source)\b"
        for name in ("install.sh", "uninstall.sh", "console-admin", "release.sh"):
            script = code((HERE / name).read_text(encoding="utf-8"))
            self.assertNotRegex(script, r'\[\[? !? ?-(?![nz] )[a-zA-Z] "' + theirs, name)
        script = code((HERE / "install.sh").read_text(encoding="utf-8"))
        self.assertIn('elif ! bot_tool test -x "$VENV/bin/python"; then', script)
        self.assertIn('elif id "$SERVICE_USER" >/dev/null 2>&1 && as_service test -e "$INSTANCE/config.json"; then', script)
        self.assertIn('if [ ! -L "$ETC/$1" ] && [ -e "$ETC/$1" ]; then return 0; fi', script)

    def test_a_rendering_s_settings_are_never_readable_by_others(self) -> None:
        self.assertEqual((self.out / "bot.env").stat().st_mode & 0o777, 0o600)
        script = code((HERE / "install.sh").read_text(encoding="utf-8"))
        self.assertIn('new_beside "$dir/bot.env"; new="$MADE"\n    write_bot_env "$new"\n    into_place "$new" "$dir/bot.env"', script)
        self.assertIn('new_beside() { MADE="$(mktemp "$1.XXXXXX")"; TEMP_FILES+=("$MADE"); }', script)
        self.assertEqual(script.count("write_bot_env "), 3, "the function, a rendering, and the check's own mktemp file")
        self.assertIn('temp_file\n            write_bot_env "$MADE"', script)

    def test_a_name_that_is_there_already_is_never_written_through(self) -> None:
        out = self.tmp / "rendered-over-links"
        out.mkdir()
        victims = {}
        for name in ("bot.env", self.layout["SERVICE_UNIT"], "nginx-site.conf"):
            victims[name] = self.tmp / f"victim-of-{name}"
            victims[name].write_text("made up: somebody else's file\n", encoding="utf-8")
            (out / name).symlink_to(victims[name])
        self.render(out)
        for name, victim in victims.items():
            self.assertEqual(victim.read_text(encoding="utf-8"), "made up: somebody else's file\n", name)
            self.assertFalse((out / name).is_symlink(), name)
            self.assertEqual((out / name).read_bytes(), (self.out / name).read_bytes(), name)
        self.assertEqual((out / "bot.env").stat().st_mode & 0o777, 0o600)
        self.assertEqual(sorted(path.name for path in out.iterdir()), sorted(path.name for path in self.out.iterdir()),
                         "no new name is left behind")
        blocked = self.tmp / "rendered-over-a-directory"
        (blocked / "bot.env").mkdir(parents=True)
        done = run(["bash", str(HERE / "install.sh"), "--host", HOST, "--render", str(blocked), "--bot-user", ME,
                    "--bot-config", str(self.config)], env=self.env)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(list((blocked / "bot.env").iterdir()), [])
        self.assertEqual([path.name for path in blocked.iterdir()], ["bot.env"], "the new name is taken away again")
        script = code((HERE / "install.sh").read_text(encoding="utf-8"))
        targets = set(re.findall(r'>{1,2} ?("\$[^"]*")', script))
        self.assertEqual(targets, {'"$1"', '"$new"', '"$LOCK"', '"$OPT/venv.stage/stream"', '"$HANDED"'})
        self.assertNotRegex(script, r"(?m)^\s*(install (?!-d )|cp )", "files are put by put_file")

    def test_no_virtual_environment(self) -> None:
        done = self.check(venv=str(self.tmp / "no-such-venv"))
        self.assertEqual(done.returncode, 1)
        self.assertIn("PROBLEM  there's no virtual environment at", done.stdout)

    def test_a_virtual_environment_without_the_bots_packages(self) -> None:
        bare = self.tmp / "bare-venv" / "bin"
        bare.mkdir(parents=True, exist_ok=True)
        (bare / "python").write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
        (bare / "python").chmod(0o755)
        done = self.check(venv=str(bare.parent))
        self.assertEqual(done.returncode, 1)
        self.assertIn("can't run the Bot. It needs Python 3.12 or newer and the Bot's packages", done.stdout)

    def test_a_port_that_is_taken_and_ports_that_are_ours(self) -> None:
        taken, active = self.tmp / "taken", self.tmp / "active"
        self.addCleanup(taken.unlink, missing_ok=True)
        self.addCleanup(active.unlink, missing_ok=True)
        taken.write_text(self.layout["BOT_PORT"], encoding="utf-8")
        done = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertIn(f"PROBLEM  another program has port {self.layout['BOT_PORT']} (sudo ss ", done.stdout)
        self.assertIn(f"ok       port {self.layout['PHONE_PORT']} is free", done.stdout)
        active.write_text("", encoding="utf-8")
        done = self.check()
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertIn("skipped  the console service is running. Only root can see which process holds ports", done.stdout)
        active.unlink()
        state = self.tmp / f"state-{self.layout['SERVICE_UNIT']}"
        self.addCleanup(state.unlink, missing_ok=True)
        for word, own in (("activating", True), ("deactivating", True), ("reloading", True), ("failed", False),
                          ("inactive", False)):
            with self.subTest(state=word):
                state.write_text(word, encoding="utf-8")
                done = self.check()
                self.assertEqual(done.returncode, 0 if own else 1, done.stdout)
                self.assertEqual("the console service is running. Only root can see which process holds ports" in done.stdout, own)
                self.assertEqual("another program has port" in done.stdout, not own)

    def test_only_a_listener_that_could_take_the_services_address_counts(self) -> None:
        port = self.layout["BOT_PORT"]
        rows = self.tmp / f"rows-{port}"
        self.addCleanup(rows.unlink, missing_ok=True)
        for address, counts in (("[::1]", False), ("192.0.2.7", False), ("127.0.0.2", False), ("[2001:db8::7]", False),
                                ("[fe80::7]%eth0", False), ("127.0.0.1", True), ("127.0.0.1%lo", True),
                                ("0.0.0.0", True), ("[::]", True), ("*", True), ("[::ffff:127.0.0.1]", True)):
            with self.subTest(address=address):
                rows.write_text(f"LISTEN 0 4096 {address}:{port} *:*\n", encoding="utf-8")
                done = self.check()
                self.assertEqual(done.returncode, 1 if counts else 0, done.stdout)
                self.assertEqual(f"PROBLEM  another program has port {port} (sudo ss " in done.stdout, counts, done.stdout)
                self.assertEqual(f"ok       port {port} is free" in done.stdout, not counts, done.stdout)

    def test_the_existing_settings_are_missing(self) -> None:
        done = self.check(config=self.tmp / "no-such-config.env")
        self.assertEqual(done.returncode, 1)
        self.assertIn("PROBLEM  the existing Bot's settings aren't at", done.stdout)


    def fresh(self, *more: str, mode: tuple[str, ...] = ("--check", "--no-site"),
              roots: tuple[str, ...] | None = None) -> subprocess.CompletedProcess:
        if roots is None:
            roots = (str(self.work()),)
        self.calls.unlink(missing_ok=True)
        words = [word for root in roots for word in ("--workspace-root", root)]
        return run(["bash", str(self.installer / "install.sh"), "--host", HOST, *mode, *more, "--bot-user", ME,
                    "--repo", str(self.tmp / "repo"), "--venv", str(self.venv()), *words], env=self.env)

    def work(self) -> Path:
        work = self.tmp / "made-up-fresh-work"
        work.mkdir(exist_ok=True)
        return work

    def test_neither_the_settings_nor_the_roots_the_problem_names_both_ways(self) -> None:
        done = self.check(config=self.tmp / "no-such-config.env")
        self.assertEqual(done.returncode, 1)
        (line,) = [line for line in done.stdout.splitlines() if "PROBLEM  the existing Bot's settings" in line]
        self.assertIn("--bot-config FILE", line)
        self.assertIn("--workspace-root DIR, once for each", line)

    def test_a_fresh_machine_passes_with_the_roots_alone(self) -> None:
        self.system(**{"missing-UNIT": ""})
        other = self.tmp / "made-up-fresh-other"
        other.mkdir(exist_ok=True)
        done = self.fresh(roots=(str(self.work()), str(other)))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("PROBLEM", done.stdout)
        self.assertNotIn("NOTE", done.stdout)
        self.assertIn("ok       the settings of the console's Bot are written from --workspace-root. No existing Bot's "
                      "settings are read", done.stdout)
        self.assertIn("ok       workspace roots named there: 2\n", done.stdout)
        self.assertIn(f"ok       no other Bot is installed here ({self.existing}). The console's Bot is this "
                      "user's only Bot, as with --only-bot", done.stdout)
        self.assertIn("the workspace roots given with --workspace-root, then its own), for this user's only Bot on this "
                      "machine", done.stdout)
        for words in ("trial", "existing Bot's lines", "certbot directory", "drop-in"):
            self.assertNotIn(words, done.stdout)
        self.assertIn("It would NOT touch any other nginx site or any other nft table.", done.stdout)
        for line in self.asked():
            self.assertRegex(line, ASKED_ONLY)
        units = [self.existing]
        for unit in units:
            self.assertIn(f"systemctl show -p LoadState --value {unit}", self.asked())


    def test_a_fresh_machine_a_root_that_is_not_there_or_not_plain(self) -> None:
        self.system(**{"missing-UNIT": ""})
        missing = str(self.tmp / "made-up-not-there")
        done = self.fresh(roots=(missing,))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"PROBLEM  {ME} can't enter {missing}, or it isn't a directory (--workspace-root). Make it first, as {ME}\n", done.stdout)
        done = self.fresh(roots=("/usr/lib/made-up",))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("PROBLEM  a workspace root given with --workspace-root is inside /usr. Choose another directory\n", done.stdout)
        done = self.fresh(roots=(f"{self.work()}/../made-up-fresh-work",))
        self.assertIn("PROBLEM  a workspace root given with --workspace-root is \"/\", or its path has a \".\", a \"..\" or two slashes in a row in it.", done.stdout)
        for root in ("relative/made-up", "/srv/made-up,/srv/other", "/srv/made-up:/srv/other", "/srv/made-up work",
                     "/srv/made-up\nWAND_OWNER_USER_ID=1"):
            with self.subTest(root=root):
                done = self.fresh(roots=(root,))
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertIn("install.sh: --workspace-root needs an absolute path made of letters, digits and ._/+- only, not ", done.stderr)
        done = self.fresh("--bot-config", str(self.config))
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("--workspace-root and --bot-config don't go together", done.stderr)

    def test_the_worker_and_board_channels_of_the_other_chat_server_are_not_carried_over(self) -> None:
        import os as _os
        from coding_wand.config import Settings, load_env_file

        config = self.tmp / "config-worker-channel.env"
        config.write_text(EXISTING_CONFIG + "WAND_WORKER_STREAM_ID=21\nWAND_BOARD_STREAM_ID=1\n", encoding="utf-8")
        for state, more in (("trial", ()), ("only", ("--only-bot",))):
            with self.subTest(state=state):
                out = self.tmp / f"rendered-worker-channel-{state}"
                self.render(out, *more, config=config)
                text = (out / "bot.env").read_text(encoding="utf-8")
                self.assertNotIn("WAND_WORKER_STREAM_ID", text)
                self.assertNotIn("WAND_BOARD_STREAM_ID", text)
                values = load_env_file(out / "bot.env")
                with mock.patch.dict(_os.environ, {"HOME": str(self.tmp)}):
                    issues = Settings.from_env(values).deployment_issues()
                self.assertEqual([issue for issue in issues if "STREAM" in issue], [], issues)

    def test_the_language_word_in_the_check(self) -> None:
        done = self.check()
        self.assertNotIn("--language", done.stdout)
        done = self.check("--language", "zh")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("ok       --language: a new instance is made in zh", done.stdout)
        done = self.check("--language", "fr")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("--language takes en or zh", done.stderr)

    def test_hide(self) -> None:
        out = self.tmp / "rendered-hide"
        self.render(out, "--hide", "/var/lib/made-up-other", "--hide", "/etc/made-up-tool")
        service = unit((out / self.layout["SERVICE_UNIT"]).read_text(encoding="utf-8"))["Service"]
        lines = values(service, "InaccessiblePaths")
        self.assertEqual(lines[2], "-/var/lib/made-up-other -/etc/made-up-tool", lines)
        self.assertEqual(len(lines), len(values(unit(self.rendered(self.layout["SERVICE_UNIT"]))["Service"],
                                                "InaccessiblePaths")) + 1)
        self.assertNotIn("HIDE", self.rendered(self.layout["SERVICE_UNIT"]))
        self.assertNotIn("--hide", self.rendered(self.layout["SERVICE_UNIT"]))
        done = self.check("--hide", "/var/lib/made-up-other")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("ok       --hide: the console service won't see /var/lib/made-up-other", done.stdout)
        refused = [("/var/lib/made up",), ("relative/made-up",), ("/var/lib/../made-up",), ("/",), ("/var/lib",),
                   ("/usr",), ("/usr/bin",), ("/lib64",), ("/proc",), (self.layout["OPT"] + "/app",),
                   (self.layout["VAR"] + "/service",), tuple(f"/srv/made-up-{number}" for number in range(17))]
        for paths in refused:
            with self.subTest(paths=paths[:2]):
                done = self.check(*[word for path in paths for word in ("--hide", path)])
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertIn("--hide", done.stderr)

    def test_the_roots_are_split_as_the_bot_splits_them(self) -> None:
        self.system(**{"active-UNIT": ""})
        for value, said in ((" /srv/made-up-work , :/srv/made-up-notes: ", "ok       workspace roots named there: 2\n"),
                            ("/srv/made-up-work,/srv/made-up /var/made-up-www",
                             "PROBLEM  a workspace root of the existing Bot isn't an absolute path made of letters, digits and ._/+- only")):
            with self.subTest(value=value):
                config = self.tmp / "config-split.env"
                config.write_text(f"WAND_WORKSPACE_ROOTS={value}\n", encoding="utf-8")
                done = self.check(config=config)
                self.assertIn(said, done.stdout)

    def test_the_settings_written_from_the_roots(self) -> None:
        work = str(self.work())
        for state, more in (("only", ("--only-bot",)), ("trial", ())):
            with self.subTest(state=state):
                out = self.tmp / f"rendered-fresh-{state}"
                done = self.fresh(*more, mode=("--render", str(out)), roots=(work, "/srv/made-up-later"))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                settings = (out / "bot.env").read_text(encoding="utf-8")
                assignments = [line.split("=", 1)[0] for line in settings.splitlines() if line and not line.startswith("#")]
                own = ["WAND_KEYFILE", "WAND_ALLOWED_STREAM_IDS", "WAND_ALLOWED_USER_IDS", "WAND_STATE_DIR", "WAND_DATA_DIR",
                       "WAND_NATIVE_SLASH", "WAND_CONSOLE_LINK", "WAND_CONSOLE_REPO", "WAND_MAX_UPLOAD_MB",
                       "WAND_DEFAULT_LANGUAGE"]
                trial = [] if more else ["WAND_WATCH_UNITS", "WAND_MAX_CONCURRENT_TURNS"]
                self.assertEqual(assignments, ["WAND_WORKSPACE_ROOTS", *own, *trial])
                self.assertIn(f"\nWAND_WORKSPACE_ROOTS={work},/srv/made-up-later\n", settings)
                self.assertNotIn("owner's existing instance", settings)
                self.assertIn("# State: this user's only Bot on this machine." if more else
                              "# State: a trial beside another Bot of this user", settings)
                bot = unit((out / self.layout["BOT_UNIT"]).read_text(encoding="utf-8"))["Service"]
                self.assertTrue(values(bot, "ReadWritePaths")[0].endswith(f" -{work} -/srv/made-up-later"))
                service = unit((out / self.layout["SERVICE_UNIT"]).read_text(encoding="utf-8"))["Service"]
                self.assertIn(f"-{work}", " ".join(values(service, "InaccessiblePaths")).split())
                checked = run([str(self.venv() / "bin" / "python"), "-c",
                               "import sys; from coding_wand.config import load_env_file; "
                               "print(load_env_file(__import__('pathlib').Path(sys.argv[1]))['WAND_WORKSPACE_ROOTS'])",
                               str(out / "bot.env")], env={**self.env, "PYTHONPATH": str(REPO / "src")})
                self.assertEqual(checked.stdout.strip(), f"{work},/srv/made-up-later", checked.stderr)

    def test_a_workspace_root_a_unit_cannot_carry(self) -> None:
        places = layout()
        for number, roots in enumerate(("/srv/made-up work", "/srv/made-up%h", "relative/made-up", "/var/lib",
                                        f"{places['INSTANCE']}", f"/srv/made-up-work,{places['OPT']}/app/made-up",
                                        "/usr/lib/made-up", "/etc/made-up/", "/run/made-up", places["VAR"])):
            with self.subTest(roots=roots):
                config = self.tmp / f"config-{number}.env"
                config.write_text(f"WAND_WORKSPACE_ROOTS={roots}\n", encoding="utf-8")
                done = self.check(config=config)
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn("PROBLEM  a workspace root of the existing Bot", done.stdout)
                self.assertNotIn("made-up", done.stdout + done.stderr)
                rendering = run(["bash", str(HERE / "install.sh"), "--host", HOST, "--render",
                                 str(self.tmp / f"refused-{number}"), "--bot-user", ME, "--bot-config", str(config)],
                                env=self.env)
                self.assertEqual(rendering.returncode, 1)
                self.assertFalse((self.tmp / f"refused-{number}" / "coding-wand-console.service").exists())

    def test_a_workspace_root_is_what_it_says_and_no_system_directory(self) -> None:
        made = self.tmp / "made-up-place"
        made.mkdir(exist_ok=True)
        link = self.tmp / "made-up-link"
        if not link.is_symlink():
            link.symlink_to(made)
        refused = [f"{link}", f"{link}/below", "/bin", "/sbin/made-up", "/lib/made-up", "/lib64", "/dev/made-up",
                   "/proc", "/sys/made-up", "/boot", "/root/made-up", "/opt", "/opt/made-up"]
        for number, root in enumerate(refused):
            with self.subTest(root=root):
                config = self.tmp / f"config-system-{number}.env"
                config.write_text(f"WAND_WORKSPACE_ROOTS=/srv/made-up-work,{root}\n", encoding="utf-8")
                done = self.check(config=config)
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn("PROBLEM  a workspace root of the existing Bot", done.stdout)
        said = self.check(config=self.tmp / "config-system-0.env").stdout
        self.assertIn("leads somewhere else: there's a link in its path, and systemd would follow it", said)
        config = self.tmp / "config-allowed.env"
        config.write_text(f"WAND_WORKSPACE_ROOTS=/var/www/made-up,/srv/made-up,/mnt/made-up,/media/made-up,"
                          f"/tmp/made-up,{made}/\n", encoding="utf-8")
        done = self.check(config=config)
        self.assertIn("ok       workspace roots named there: 6\n", done.stdout)

    def test_the_settings_as_the_bot_reads_them_and_their_size(self) -> None:
        cases = (('WAND_WORKSPACE_ROOTS=  "/srv/made-up-work,/srv/made-up-notes"  ', None),
                 ("WAND_WORKSPACE_ROOTS='/srv/made-up-work'", None),
                 ('WAND_WORKSPACE_ROOTS=""', "WAND_WORKSPACE_ROOTS doesn't name a directory, and the Bot refuses that"),
                 ("WAND_WORKSPACE_ROOTS=,", "WAND_WORKSPACE_ROOTS doesn't name a directory, and the Bot refuses that"),
                 ("WAND_WORKSPACE_ROOTS=" + ",".join(f"/srv/made-up-{number}" for number in range(65)), "more than 64"),
                 ("WAND_WORKSPACE_ROOTS=/srv/" + "m" * 600, "longer than 512"))
        for number, (line, problem) in enumerate(cases):
            with self.subTest(line=line[:60]):
                config = self.tmp / f"config-read-{number}.env"
                config.write_text(line + "\n", encoding="utf-8")
                done = self.check(config=config)
                if problem is None:
                    self.assertRegex(done.stdout, r"ok       workspace roots named there: [12]\n")
                    self.assertNotIn("PROBLEM  a workspace root", done.stdout)
                else:
                    self.assertEqual(done.returncode, 1, done.stdout)
                    self.assertIn(problem, done.stdout)
        config = self.tmp / "config-long.env"
        config.write_text(EXISTING_CONFIG + "# made up\n" * 7000, encoding="utf-8")
        done = self.check(config=config)
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("Stopped: the existing Bot's settings are longer than 64 KiB", done.stderr)
        config.write_text(EXISTING_CONFIG + "# made up\n" * 6000, encoding="utf-8")
        self.assertEqual(self.check(config=config).returncode, 0)

    def test_a_path_cannot_carry_a_placeholder(self) -> None:
        config = self.tmp / "config-placeholder.env"
        config.write_text("WAND_WORKSPACE_ROOTS=/srv/made-up-work/@LISTEN4@\n", encoding="utf-8")
        done = self.check(config=config)
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("PROBLEM  a workspace root of the existing Bot isn't an absolute path made of letters, digits and ._/+- only", done.stdout)
        lenient = self.copy_with_commit("installer-lenient", self.commit)
        script = lenient / "install.sh"
        text = script.read_text(encoding="utf-8")
        script.write_text(text.replace("SAFE_PATH='^/[A-Za-z0-9._/+-]*$'", "SAFE_PATH='^/[A-Za-z0-9._/@+-]*$'"),
                          encoding="utf-8")
        self.assertNotEqual(script.read_text(encoding="utf-8"), text)
        done = self.check(config=config, installer=lenient)
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("PROBLEM  a value that goes into the units or the site has a placeholder (@NAME@) in it",
                      done.stdout)
        out = self.tmp / "rendered-placeholder"
        rendering = run(["bash", str(script), "--host", HOST, "--render", str(out), "--bot-user", ME,
                         "--bot-config", str(config)], env=self.env)
        self.assertEqual(rendering.returncode, 1, rendering.stdout)
        self.assertIn("has a placeholder (@NAME@) in it", rendering.stderr)
        self.assertFalse((out / "coding-wand-console.service").exists())
        unknown = self.copy_with_commit("installer-unknown-placeholder", self.commit)
        template = unknown / "coding-wand-console.service.in"
        template.write_text(template.read_text(encoding="utf-8") + "# @MADE_UP_NAME@\n", encoding="utf-8")
        done = self.check(installer=unknown)
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("PROBLEM  a template has a placeholder that this script doesn't fill in", done.stdout)
        done = self.check()
        self.assertIn("ok       the units, the rule and the site can be written, with every placeholder filled in", done.stdout)

    def test_a_workspace_root_that_is_not_written_as_it_resolves(self) -> None:
        places = layout()
        told = "PROBLEM  a workspace root of the existing Bot is \"/\", or its path has a \".\", a \"..\" or two slashes in a row in it."
        for number, roots in enumerate((f"/tmp/..{places['OPT']}", f"/tmp/..{places['INSTANCE']}",
                                        f"/srv/made-up-work,/tmp/..{places['ETC']}", "/srv/made-up/./y",
                                        "/srv//made-up", "/srv/made-up/..", "/srv/made-up/.", "/srv/made-up//",
                                        f"/{places['OPT']}", "//", "/./srv/made-up", "/../srv/made-up")):
            with self.subTest(roots=roots):
                config = self.tmp / f"config-unresolved-{number}.env"
                config.write_text(f"WAND_WORKSPACE_ROOTS={roots}\n", encoding="utf-8")
                done = self.check(config=config)
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn(told, done.stdout)
                self.assertIn("A real run would stop there, before changing anything.", done.stdout)
                self.assertNotIn("made-up", done.stdout + done.stderr)
                rendering = run(["bash", str(HERE / "install.sh"), "--host", HOST, "--render",
                                 str(self.tmp / f"unresolved-{number}"), "--bot-user", ME, "--bot-config", str(config)],
                                env=self.env)
                self.assertEqual(rendering.returncode, 1)
                self.assertIn("Stopped: a workspace root of the existing Bot is \"/\", or its path has a \".\", a \"..\" or two slashes in a row in it.", rendering.stderr)
                self.assertFalse((self.tmp / f"unresolved-{number}" / "coding-wand-console.service").exists())
        config = self.tmp / "config-unresolved-slash.env"
        config.write_text("WAND_WORKSPACE_ROOTS=/\n", encoding="utf-8")
        self.assertIn("PROBLEM  a workspace root of the existing Bot", self.check(config=config).stdout)
        config.write_text("WAND_WORKSPACE_ROOTS=/srv/made-up-work/,/srv/.made-up/..notes:/srv/made-up../x.\n", encoding="utf-8")
        done = self.check(config=config)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("ok       workspace roots named there: 3\n", done.stdout)
        out = self.tmp / "resolved"
        self.render(out, config=config)
        for name, key in ((places["BOT_UNIT"], "ReadWritePaths"), (places["SERVICE_UNIT"], "InaccessiblePaths")):
            listed = " ".join(values(unit((out / name).read_text(encoding="utf-8"))["Service"], key)).split()
            for root in ("-/srv/made-up-work/", "-/srv/.made-up/..notes", "-/srv/made-up../x."):
                self.assertIn(root, listed, name)

    def test_a_line_that_the_bot_reads_as_several_is_not_copied(self) -> None:
        from coding_wand.config import load_env_file

        honest = load_env_file(self.out / "bot.env")
        breaks = {"U+000B": "\x0b", "U+000C": "\x0c", "U+001C": "\x1c", "U+001D": "\x1d", "U+001E": "\x1e",
                  "U+0085": "\x85", "U+2028": "\u2028", "U+2029": "\u2029", "U+000D": "\r"}
        others = {"U+0000": "\x00", "U+0009": "\t", "U+001B": "\x1b", "U+001F": "\x1f", "U+007F": "\x7f", "U+0080": "\x80",
                  "U+009F": "\x9f"}
        cases = {}
        for name, character in {**breaks, **others}.items():
            line = (f"WAND_DEFAULT_LANGUAGE=en{character}WAND_OWNER_USER_ID=11{character}"
                    "WAND_WORKSPACE_ROOTS=/srv/made-up-smuggled")
            self.assertEqual(len(line.splitlines()), 3 if name in breaks else 1, name)
            cases[name] = line.encode("utf-8")
        cases["the byte 0x85"] = b"WAND_DEFAULT_LANGUAGE=en\x85WAND_OWNER_USER_ID=11"
        cases["the byte 0xff"] = b"WAND_CLAUDE_HOME=/srv/made-up-smuggled\xff"
        for number, (name, line) in enumerate(cases.items()):
            with self.subTest(name=name):
                config = self.tmp / f"config-lines-{number}.env"
                config.write_bytes(EXISTING_CONFIG.encode("utf-8") + line + b"\nWAND_CODEX_HOME=/srv/made-up-home/.codex\n")
                out = self.tmp / f"lines-{number}"
                rendering = self.render(out, config=config)
                written = (out / "bot.env").read_bytes()
                settings = load_env_file(out / "bot.env")
                self.assertEqual(settings, {**honest, "WAND_CODEX_HOME": "/srv/made-up-home/.codex"})
                self.assertNotIn("WAND_OWNER_USER_ID", settings)
                self.assertNotIn(b"smuggled", written)
                self.assertNotIn(b"WAND_OWNER_USER_ID", written)
                said = ("lines of the existing Bot's settings that are not copied to the console's Bot: 1. Each of them holds "
                        "a control character (a tab is one), a line separator or bytes that aren't UTF-8")
                self.assertIn(f"Note: {said}", rendering.stdout)
                done = self.check(config=config)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f"  NOTE     {said}", done.stdout)
                self.assertIn(f"Look at {config}, and type every setting among them again as a plain line", done.stdout)
                for value in PRINTED_NEVER + ("smuggled",):
                    self.assertNotIn(value, done.stdout + done.stderr + rendering.stdout + rendering.stderr)
        config = self.tmp / "config-lines-crlf.env"
        config.write_bytes(EXISTING_CONFIG.replace("\n", "\r\n").encode("utf-8"))
        rendering = self.render(self.tmp / "lines-crlf", config=config)
        self.assertEqual((self.tmp / "lines-crlf" / "bot.env").read_bytes(), (self.out / "bot.env").read_bytes())
        self.assertNotIn("Note:", rendering.stdout)
        self.system(**{"active-UNIT": ""})
        self.assertNotIn("NOTE", self.check(config=config).stdout)
        config = self.tmp / "config-lines-locale.env"
        config.write_bytes(EXISTING_CONFIG.encode("utf-8") + cases["U+2028"] + b"\n" + cases["the byte 0x85"] + b"\n")
        for locale in ("C", "C.UTF-8", "POSIX"):
            with self.subTest(locale=locale):
                out = self.tmp / f"lines-locale-{locale}"
                done = run(["bash", str(HERE / "install.sh"), "--host", HOST, "--render", str(out), "--bot-user", ME,
                            "--bot-config", str(config)], env={**self.env, "LANG": locale, "LC_ALL": locale})
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual((out / "bot.env").read_bytes(), (self.out / "bot.env").read_bytes())
                self.assertIn("Note: lines of the existing Bot's settings that are not copied to the console's Bot: 2.", done.stdout)

    def test_the_site_alone_before_anything_is_installed(self) -> None:
        done = self.check(site="--site-only")
        self.assertEqual(done.returncode, 1)
        self.assertIn("nginx site", done.stdout)
        self.assertNotIn(self.layout["ADMIN"], done.stdout, "--site-only lists the site's steps alone")
        if not os.path.exists(f"{self.layout['UNIT_DIR']}/{self.layout['SERVICE_UNIT']}"):
            self.assertIn("PROBLEM  the console isn't installed yet", done.stdout)
        self.assertIn("PROBLEM  DNS: the stand-in resolver was asked", done.stdout)
        self.assertFalse([line for line in self.asked() if not line.startswith(("systemctl is-active", "ss "))])

    def test_without_root_nothing_is_installed(self) -> None:
        self.calls.unlink(missing_ok=True)
        if os.getuid() == 0:
            self.skipTest("these tests are not for root")
        for script, more in (("install.sh", ["--host", HOST, "--no-site"]), ("uninstall.sh", []),
                             ("uninstall.sh", ["--purge-data"])):
            done = run(["bash", str(HERE / script), *more], env=self.env)
            self.assertEqual(done.returncode, 1, script)
            self.assertIn("run this as root", done.stderr, script)
            self.assertIn("othing was changed", done.stderr, script)
        self.assertEqual(self.asked(), [])

    def test_arguments_it_does_not_take(self) -> None:
        for argv in ([], ["--host"], ["--host", "Console.Example.Org", "--check"], ["--host", "localhost", "--check"],
                     ["--host", f"{HOST}/x", "--check"], ["--host", HOST, "--no-site", "--site-only"],
                     ["--host", HOST, "--site-only", "--no-site"],
                     ["--host", HOST, "--site-only", "--only-bot", "--check"],
                     ["--host", HOST, "--only-bot", "--check", "--site-only"],
                     ["--host", HOST, "--check", "--bot-config", "relative.env"], ["--host", HOST, "--purge"]):
            with self.subTest(argv=argv):
                done = run(["bash", str(HERE / "install.sh"), *argv], env=self.env)
                self.assertEqual(done.returncode, 2, done.stderr)
                self.assertIn("--host NAME", done.stderr)
        self.assertEqual(run(["bash", str(HERE / "uninstall.sh"), "--everything"], env=self.env).returncode, 2)


class AsRoot(Fixture):

    @classmethod
    def setUpClass(cls) -> None:
        import http.server
        import threading
        import venv

        if os.getuid() == 0:
            raise unittest.SkipTest("these tests play root; they are not for root")
        super().setUpClass()
        cls.environment = cls.tmp / "made-up-venv"
        venv.create(cls.environment, with_pip=False, symlinks=True)
        (site,) = cls.environment.glob("lib/python*/site-packages")
        for package in ("PIL", "pygments",
                        ):
            (site / package).mkdir()
            (site / package / "__init__.py").write_text("# made up\n", encoding="utf-8")
        new_enough = "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)"
        if any(run([python, "-c", new_enough]).returncode != 0
               for python in ("/usr/bin/python3", str(cls.environment / "bin" / "python"))):
            raise unittest.SkipTest("no Python 3.12 or newer for the service and the made-up environment")

        answer = cls.tmp / "answer"

        class Unauthorised(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                status = 401
                if answer.exists():
                    said, file, content = answer.read_text(encoding="utf-8").split()
                    if Path(file).exists() and Path(file).read_text(encoding="utf-8").strip() == content:
                        status = int(said)
                self.send_response(status)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args: object) -> None:
                pass

        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Unauthorised)
        cls.server.daemon_threads = True
        threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)
        cls.server_before = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Unauthorised)
        cls.server_before.daemon_threads = True
        threading.Thread(target=cls.server_before.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        cls.addClassCleanup(cls.server_before.server_close)
        cls.addClassCleanup(cls.server_before.shutdown)

        cls.service_user = layout()["SERVICE_USER"]
        person = pwd.getpwuid(os.getuid())
        own = 'own() { echo "$1" > "$ZCB_TEST_MACHINE/owners/$(/usr/bin/stat -c %i "$2")"; }\n'
        stand_ins = {
            "id": f"""case "$*" in
    -u) echo 0 ;;
    {cls.service_user}|zcbconsole) [ -e "$ZCB_TEST_MACHINE/user-made" ] ;;
    "-u {cls.service_user}"|"-u zcbconsole") [ -e "$ZCB_TEST_MACHINE/user-made" ] && /usr/bin/id -u ;;
    *) exec /usr/bin/id "$@" ;;
esac
""",
            "getent": f"""if [ "$*" = "passwd {ME}" ]; then
    echo "{ME}:x:{person.pw_uid}:{person.pw_gid}::$ZCB_TEST_MACHINE/home:/bin/bash"
else
    exec /usr/bin/getent "$@"
fi
""",
            "runuser": f"""[ "$1" = -u ] && [ "$3" = -- ] || exit 97
user="$2"; shift 3
echo "runuser $user: $*" >> "$ZCB_TEST_MACHINE/calls"
if [ -e /dev/fd/9 ]; then echo "runuser $user: $*" >> "$ZCB_TEST_MACHINE/descriptor-9"; fi
if {{ [ "$user" = {cls.service_user} ] || [ "$user" = zcbconsole ]; }} && [ "$1" = test ] && [ "$3" = "$ZCB_TEST_MACHINE/home" ]; then exit 1; fi
exec "$@"
""",
            "useradd": 'echo "useradd $*" >> "$ZCB_TEST_MACHINE/calls"\ntouch "$ZCB_TEST_MACHINE/user-made"\n',
            "install": own + """owner=root; group=root; words=(); directories=no
while [ $# -gt 0 ]; do
    case "$1" in
        -o) owner="$2"; shift 2 ;;
        -g) group="$2"; shift 2 ;;
        -d) directories=yes; words+=("$1"); shift ;;
        *) words+=("$1"); shift ;;
    esac
done
/usr/bin/install "${words[@]}" || exit $?
if [ "$directories" = yes ]; then
    for word in "${words[@]}"; do if [ -d "$word" ]; then own "$owner:$group" "$word"; fi; done
else
    own "$owner:$group" "${words[-1]}"
fi
""",
            "chown": own + """echo "chown $*" >> "$ZCB_TEST_MACHINE/calls"
words=(); for word in "$@"; do case "$word" in -*) ;; *) words+=("$word") ;; esac; done
for file in "${words[@]:1}"; do if [ -e "$file" ]; then own "${words[0]}" "$file"; fi; done
""",
            "stat": """if [ "$1" = -c ] && [ "$2" = "%a %U:%G" ] && [ -e "$3" ]; then
    table="$ZCB_TEST_MACHINE/owners/$(/usr/bin/stat -c %i "$3")"
    if [ -e "$table" ]; then echo "$(/usr/bin/stat -c %a "$3") $(cat "$table")"; exit 0; fi
fi
exec /usr/bin/stat "$@"
""",
            "tar": 'echo "tar $*" >> "$ZCB_TEST_MACHINE/calls"\nexec /usr/bin/tar "$@"\n',
            "nft": 'echo "nft $*" >> "$ZCB_TEST_MACHINE/calls"\nexit 1\n',
            "sleep": "exit 0\n",
        }
        cls.root_stubs = cls.tmp / "root-stubs"
        cls.root_stubs.mkdir()
        for name, body in stand_ins.items():
            (cls.root_stubs / name).write_text("#!/bin/bash\n" + body, encoding="utf-8")
            (cls.root_stubs / name).chmod(0o755)
        cls.liar = cls.tmp / "lying-git.py"
        cls.liar.write_text(LYING_GIT, encoding="utf-8")
        cls.machines = 0

    def machine(self, commit: str | None = None) -> Path:
        type(self).machines += 1
        root = self.tmp / f"machine-{self.machines}"
        for made in ("home/.local/bin", "etc/systemd/system", "usr/local/sbin", "run", "opt", "var/lib", "owners"):
            (root / made).mkdir(parents=True)
        (root / "home").chmod(0o700)
        shutil.copytree(HERE, root / "checkout" / "deploy" / "console", ignore=shutil.ignore_patterns("__pycache__", "test_*"))
        (root / "installer").symlink_to(root / "checkout" / "deploy" / "console")
        self.names(root, commit or self.commit)
        (root / f"active-{self.existing}").write_text("", encoding="utf-8")
        return root

    def names(self, machine: Path, commit: str) -> None:
        (machine / "installer" / "install.sh").write_text(
            install_for_tests((HERE / "install.sh").read_text(encoding="utf-8"), self.tmp, commit), encoding="utf-8")

    def install(self, machine: Path, *more: str, repo: str = "repo", plain: bool = False) -> subprocess.CompletedProcess:
        (machine / "calls").unlink(missing_ok=True)
        words = [] if plain else ["--host", HOST, "--no-site", "--bot-user", ME, "--repo", str(self.tmp / repo),
                                  "--venv", str(self.environment), "--bot-config", str(self.config)]
        return run(["bash", str(machine / "installer" / "install.sh"), *words, *more],
                   env={**self.env, "ZCB_TEST_MACHINE": str(machine),
                        "ZCB_TEST_PHONE_PORT": str(self.server.server_address[1])})

    def called(self, machine: Path) -> list[str]:
        calls = machine / "calls"
        return calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []

    def roots_own(self, machine: Path, script: str, *words: str) -> subprocess.CompletedProcess:
        (machine / "calls").unlink(missing_ok=True)
        return run(["bash", str(machine / self.layout["OPT"].lstrip("/") / "app" / "deploy" / "console" / script), *words],
                   env={**self.env, "ZCB_TEST_MACHINE": str(machine),
                        "ZCB_TEST_PHONE_PORT": str(self.server.server_address[1])})

    def two_versions(self) -> tuple[Path, str]:
        repo = self.tmp / "repo-two"
        if not repo.exists():
            shutil.copytree(self.tmp / "repo", repo)
            type(self).later = committed(repo, {"console/zcb_console/static/page.html": b"<p>made up: a later page</p>\n"})
        return repo, self.later

    def owner(self, path: Path) -> str:
        (machine,) = [parent for parent in path.parents if parent.parent == self.tmp]
        return (machine / "owners" / str(path.stat().st_ino)).read_text(encoding="utf-8").strip()

    def lying_git(self, machine: Path, path: str, *, honest_times: int = 0, repo: str = "repo") -> str:
        name = git(self.tmp / repo, "rev-parse", f"{self.commit}:{path}").decode().strip()
        (machine / "other-bytes").write_bytes(b"# made up, and not what was reviewed\n")
        planted = machine / "home" / ".local" / "bin" / "git"
        planted.write_text(f"""#!/bin/bash
count="$(cat "{machine}/git-asked" 2>/dev/null || echo 0)"
echo $((count + 1)) > "{machine}/git-asked"
if [ "$count" -lt {honest_times} ]; then exec /usr/bin/git "$@"; fi
exec "{sys.executable}" -I "{self.liar}" other {name} "{self.tmp / repo}" "{machine}/other-bytes"
""", encoding="utf-8")
        planted.chmod(0o755)
        return name

    def test_a_first_run_a_second_run_and_a_new_version(self) -> None:
        places = self.layout
        machine = self.machine()
        opt, var = machine / places["OPT"].lstrip("/"), machine / places["VAR"].lstrip("/")
        done = self.install(machine)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"The program is now version {self.commit[:12]}.", done.stdout)
        self.assertIn("Both units are running.", done.stdout)
        self.assertIn("Installed. The console answers on this machine only", done.stdout)
        for value in PRINTED_NEVER:
            self.assertNotIn(value, done.stdout + done.stderr)
        built = tree_of(opt / "app")
        self.assertEqual({name: content for name, (kind, content) in built.items() if kind.startswith("file")},
                         {**self.version_files, "VERSION": f"{self.commit}\n".encode()})
        self.assertEqual({kind for kind, _ in built.values()}, {"dir 755", "file 644"})
        self.assertEqual(sorted(path.name for path in opt.iterdir()), ["app", "empty-home", "install.args", "venv", "venv.print"])
        self.assertEqual((opt / "app" / "tools" / "audit_cli.py").read_bytes(), PROGRAM["tools/audit_cli.py"])
        executor = (REPO / "src" / "coding_wand" / "executor.py").read_text(encoding="utf-8")
        self.assertIn('REPOSITORY = Path(__file__).resolve().parents[2]\n', executor)
        self.assertIn('script = REPOSITORY / "tools" / "audit_cli.py"\n', executor)
        self.assertIn("\nTREE_PATHS=(src tools/audit_cli.py console/zcb_console console/zcb_auth deploy/console)\n",
                      (HERE / "install.sh").read_text(encoding="utf-8"))
        self.assertTrue((REPO / "tools" / "audit_cli.py").is_file())
        self.assertTrue((opt / "venv" / "bin" / "python").is_symlink())
        self.assertEqual((opt / "venv" / "pyvenv.cfg").read_bytes(), (self.environment / "pyvenv.cfg").read_bytes())
        self.assertEqual(run([str(opt / "venv" / "bin" / "python"), "-c", "import pygments"]).returncode, 0)
        settings, key = var / "etc" / "bot.env", var / "etc" / "keyfile"
        group = run(["id", "-gn"]).stdout.strip()
        self.assertEqual((settings.stat().st_mode & 0o7777, self.owner(settings)), (0o640, f"root:{group}"))
        self.assertEqual((key.stat().st_mode & 0o7777, self.owner(key)), (0o600, f"{ME}:{group}"))
        self.assertIn("WAND_WORKSPACE_ROOTS=", settings.read_text(encoding="utf-8"))
        self.assertIn("made-up-key-of-the-bot", key.read_text(encoding="utf-8"))
        self.assertFalse((var / "service" / "keyfile").exists())
        units = machine / places["UNIT_DIR"].lstrip("/")
        self.assertEqual(sorted(path.name for path in units.iterdir()),
                         sorted([places["BOT_UNIT"], places["SERVICE_UNIT"], places["RELEASE_UNIT"], places["RELEASE_PATH_UNIT"]]))
        admin = machine / places["ADMIN"].lstrip("/")
        self.assertEqual((admin.read_bytes(), admin.stat().st_mode & 0o7777, self.owner(admin)),
                         ((HERE / "console-admin").read_bytes(), 0o755, "root:root"))
        self.assertEqual(os.readlink(admin.with_name("zcb-console-admin")), "console-admin")
        called = self.called(machine)
        self.assertEqual({line.split(":")[0] for line in called if line.startswith("runuser ")},
                         {f"runuser {self.service_user}", f"runuser {ME}"})
        asked_of_git = [line.split(" git ", 1)[1] for line in called if re.search(r" git (?!\S*=)", line)]
        self.assertEqual(asked_of_git, [f"-C {self.tmp / 'repo'} cat-file --batch"] * 3)
        self.assertIn(f"systemctl restart {places['SERVICE_UNIT']}", called)

        elsewhere = machine / "elsewhere.env"
        elsewhere.write_bytes(settings.read_bytes())
        settings.unlink()
        settings.symlink_to(elsewhere)
        written = elsewhere.stat().st_mtime_ns
        done = self.install(machine)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse(settings.is_symlink())
        self.assertEqual((settings.read_bytes(), settings.stat().st_mode & 0o7777, self.owner(settings)),
                         (elsewhere.read_bytes(), 0o640, f"root:{group}"))
        self.assertEqual(elsewhere.stat().st_mtime_ns, written)
        self.assertEqual(sorted(path.name for path in settings.parent.iterdir()), ["bot.env", "keyfile"])

        before = {path: path.stat().st_ino for path in (opt / "app", opt / "venv", settings, key, admin)}
        done = self.install(machine)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("The program is already this version.", done.stdout)
        self.assertEqual({path: path.stat().st_ino for path in before}, before)
        called = self.called(machine)
        self.assertEqual([line for line in called if re.match(r"systemctl (restart|start|stop) |useradd |tar |chown ", line)
                          and "firewall" not in line and "/bot.env.check." not in line], [])
        self.assertEqual(len([line for line in called if line.startswith("chown ") and "/bot.env.check." in line]), 1)
        self.assertEqual(sorted(path.name for path in settings.parent.iterdir()), ["bot.env", "keyfile"])
        self.assertIn(f"runuser {self.service_user}: env -i HOME={opt}/empty-home PATH=/usr/bin:/bin LANG=C.UTF-8 "
                      f"PYTHONSAFEPATH=1 PYTHONDONTWRITEBYTECODE=1 test -e {var}/service/config.json", called)
        self.assertIn(f"test -x {self.environment}/bin/python", [line.split(" PATH=/usr/bin:/bin ", 1)[-1] for line in called
                                                                if line.startswith(f"runuser {ME}: ")])

        newer = self.tmp / "repo-newer"
        shutil.copytree(self.tmp / "repo", newer)
        (newer / "console/zcb_console/static/index.html").unlink()
        second = committed(newer, {"console/zcb_console/static/page.html": b"<p>made up: a newer page</p>\n",
                                   "src/coding_wand/tool.sh": b"#!/bin/sh\necho made up\n"},
                           executable=("src/coding_wand/tool.sh",))
        self.names(machine, second)
        done = self.install(machine, repo="repo-newer")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"The program is now version {second[:12]}.", done.stdout)
        built = tree_of(opt / "app")
        self.assertNotIn("console/zcb_console/static/index.html", built)
        self.assertEqual(built["console/zcb_console/static/page.html"], ("file 644", b"<p>made up: a newer page</p>\n"))
        self.assertEqual(built["src/coding_wand/tool.sh"][0], "file 755")
        self.assertEqual((opt / "app" / "VERSION").read_text(encoding="utf-8"), second + "\n")
        self.assertEqual(sorted(path.name for path in opt.iterdir()), ["app", "empty-home", "install.args", "venv", "venv.print"])
        called = self.called(machine)
        self.assertIn(f"systemctl stop {places['BOT_UNIT']} {places['SERVICE_UNIT']}", called)
        self.assertIn(f"systemctl restart {places['SERVICE_UNIT']}", called)
        self.assertEqual([line for line in called if line.startswith("tar ")], [], "the environment is the same one")


    def fresh_machine(self, *, certbot: str = "issues") -> tuple[Path, list[str]]:
        repo = self.tmp / "repo-fresh"
        if not repo.exists():
            shutil.copytree(self.tmp / "repo", repo)
            type(self).fresh_commit = committed(repo, {
                "deploy/console/resolves_here.py": b'print("made up: the name points here")\n'})
        machine = self.machine(self.fresh_commit)
        (machine / f"active-{self.existing}").unlink()
        (machine / f"missing-{self.existing}").write_text("", encoding="utf-8")
        own = machine / "own-stubs"
        own.mkdir()
        cert = machine / "etc" / "letsencrypt" / "live" / HOST
        site = machine / self.layout["NGINX_SITE"].lstrip("/")
        issue = {"issues": f'mkdir -p "{cert}"; echo "made up" > "{cert}/fullchain.pem"\n', "fails": "exit 1\n",
                 "ended": 'kill -TERM "$(ps -o ppid= -p "$PPID" | tr -d " ")"\nexit 0\n'}[certbot]
        stand_ins = {
            "nginx": 'echo "nginx $*" >> "$ZCB_TEST_MACHINE/calls"\n',
            "openssl": "cat > /dev/null\n",
            "ss": f'case "$*" in *" sport = :443") exit 0 ;; esac\nexec "{self.stubs}/ss" "$@"\n',
            "certbot": f'echo "certbot $*" >> "$ZCB_TEST_MACHINE/calls"\ncp "{site}" "$ZCB_TEST_MACHINE/site-at-certbot"\n' + issue,
            "curl": 'case "${@: -1}" in */c/me) printf 401 ;; *) printf 404 ;; esac\n',
        }
        for name, body in stand_ins.items():
            (own / name).write_text("#!/bin/bash\n" + body, encoding="utf-8")
            (own / name).chmod(0o755)
        for made in ("etc/nginx/sites-available", "etc/nginx/sites-enabled", "work"):
            (machine / made).mkdir(parents=True)
        words = ["--host", HOST, "--bot-user", ME, "--repo", str(repo), "--venv", str(self.environment),
                 "--workspace-root", str(machine / "work")]
        return machine, words

    def test_a_fresh_machine_from_nothing_to_the_site(self) -> None:
        places = self.layout
        machine, words = self.fresh_machine()
        var, opt = machine / places["VAR"].lstrip("/"), machine / places["OPT"].lstrip("/")
        site, link = machine / places["NGINX_SITE"].lstrip("/"), machine / places["NGINX_LINK"].lstrip("/")
        done = self.install(machine, *words, plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        said = done.stdout + done.stderr
        self.assertIn("The console's Bot is set up as this user's only Bot on this machine.", done.stdout)
        self.assertNotIn("trial", said)
        settings = (var / "etc" / "bot.env").read_text(encoding="utf-8")
        self.assertNotIn("WAND_WATCH_UNITS", settings)
        self.assertNotIn("WAND_MAX_CONCURRENT_TURNS", settings)
        self.assertIn(f"\nWAND_WORKSPACE_ROOTS={machine / 'work'}\n", settings)
        self.assertIn(f" -{machine / 'work'}", (machine / places["UNIT_DIR"].lstrip("/") / places["BOT_UNIT"]).read_text(encoding="utf-8"))
        recorded = (opt / "install.args").read_bytes().split(b"\0")[:-1]
        self.assertEqual([word.decode() for word in recorded], ["--only-bot", *words])
        acme = var / "acme"
        self.assertTrue(acme.is_dir())
        self.assertEqual(self.owner(acme), "root:root")
        self.assertIn(f"certbot certonly --webroot -w {acme} -d {HOST} --non-interactive --agree-tos --keep-until-expiring "
                      "--register-unsafely-without-email --deploy-hook systemctl reload nginx", self.called(machine))
        alone = (machine / "site-at-certbot").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"(?m)^\s*listen (.+);$", alone), ["80", "[::]:80"])
        self.assertIn(f"root {acme};", alone)
        self.assertIn(f"return 301 https://{HOST}$request_uri;", alone)
        self.assertNotIn("ssl_certificate", alone)
        self.assertIn(f"Port 80 now answers the certificate check for {HOST} from {acme}.", done.stdout)
        whole = site.read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"(?m)^\s*listen (.+);$", whole), ["443 ssl http2", "[::]:443 ssl http2", "80", "[::]:80"])
        self.assertIn(f"root {acme};", whole)
        self.assertNotRegex(whole, r"@[A-Z0-9_]+@")
        self.assertTrue(link.is_symlink())
        self.assertIn("There was no https site before, so there's no default site to keep and nothing to compare.",
                      done.stdout)
        self.assertIn("The site is in place.\n", done.stdout)
        self.assertIn(f"All set: https://{HOST}", done.stdout)
        self.assertIn("CONSOLE.md", done.stdout)
        for words_of_this_machine in ("another server", "the move"):
            self.assertNotIn(words_of_this_machine, said)
        done = self.install(machine, *words, plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("There's a certificate already.", done.stdout)
        self.assertIn("The site is already the one of this version.", done.stdout)
        self.assertFalse([line for line in self.called(machine) if line.startswith("certbot ")])
        done = self.install(machine, *words, "--hide", "/srv/made-up-hidden", "--no-site", plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        recorded = (opt / "install.args").read_bytes().split(b"\0")[:-1]
        self.assertEqual([word.decode() for word in recorded], ["--only-bot", *words, "--hide", "/srv/made-up-hidden"])
        self.assertIn("\nInaccessiblePaths=-/srv/made-up-hidden\n",
                      (machine / places["UNIT_DIR"].lstrip("/") / places["SERVICE_UNIT"]).read_text(encoding="utf-8"))

    def test_a_site_that_does_not_answer_as_it_should_is_not_called_installed_and_no_more(self) -> None:
        machine, words = self.fresh_machine()
        self.own_stub(machine, "curl", 'case "${@: -1}" in */c/me) printf 200 ;; *) printf 404 ;; esac\n')
        done = self.install(machine, *words, plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn(f"All set: https://{HOST}", done.stdout)
        self.assertIn(f"The console is installed, but its site https://{HOST} was NOT verified: through nginx, /c/me answers "
                      '"200" (it should be 401) and /api/v1/server_settings answers "404" (it should be 404).', done.stdout)

    def test_a_fresh_machine_where_no_certificate_comes(self) -> None:
        places = self.layout
        machine, words = self.fresh_machine(certbot="fails")
        done = self.install(machine, *words, plain=True)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("no certificate was issued (see certbot's message above). The console can't be reached from outside yet.",
                      done.stderr)
        self.assertTrue((machine / "site-at-certbot").exists(), "certbot was asked with the port-80 server in place")
        self.assertFalse((machine / places["NGINX_SITE"].lstrip("/")).exists())
        self.assertFalse((machine / places["NGINX_LINK"].lstrip("/")).is_symlink())
        called = self.called(machine)
        self.assertEqual(called.count("systemctl reload nginx"), 2, "in, then out again")

    def names_of_before(self, machine: Path) -> dict[str, Path]:
        old = lambda path: machine / path.lstrip("/").replace("coding-wand-console", "zcb-console")
        return {name: old(self.layout[name]) for name in ("OPT", "VAR", "NGINX_SITE", "NGINX_LINK", "LOCK", "INSTALL_ARGS")}

    def with_the_names_of_now(self, machine: Path) -> list[str]:
        return [str(path.relative_to(machine)) for path in machine.rglob("*")
                if "coding-wand-console" in path.name and not {"checkout", "app"} & set(path.relative_to(machine).parts)]

    def test_an_installation_with_the_names_of_before_is_updated_where_it_lies(self) -> None:
        places = self.layout
        repo, later = self.two_versions()
        for there in ("opt/zcb-console", "var/lib/zcb-console"):
            with self.subTest(there=there):
                machine = self.machine()
                (machine / there).mkdir()
                old = self.names_of_before(machine)
                units = machine / places["UNIT_DIR"].lstrip("/")
                names = ["zcb-console-bot.service", "zcb-console-release.path", "zcb-console-release.service", "zcb-console.service"]
                done = self.install(machine, repo="repo-two")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(sorted(path.name for path in units.iterdir()), names)
                self.assertEqual((old["OPT"] / "app" / "VERSION").read_text(encoding="utf-8").strip(), self.commit)
                self.assertTrue((old["VAR"] / "service" / "config.json").is_file())
                self.assertEqual([path.name for path in (machine / "run").iterdir()], ["zcb-console-install.lock"])
                called = self.called(machine)
                self.assertEqual({line.split(":")[0] for line in called if line.startswith("runuser ")}, {"runuser zcbconsole", f"runuser {ME}"})
                for name in names:
                    text = (units / name).read_text(encoding="utf-8")
                    self.assertNotRegex(text, r"coding-wand-console|codingwandconsole|@[A-Z_]+@", name)
                self.assertIn("\nUser=zcbconsole\n", (units / "zcb-console.service").read_text(encoding="utf-8"))
                self.assertIn(f"\nExecStart=/usr/bin/python3 -m zcb_console serve --dir {old['VAR']}/service\n",
                              (units / "zcb-console.service").read_text(encoding="utf-8"))
                (machine / "calls").unlink()
                done = run(["bash", str(old["OPT"] / "app" / "deploy" / "console" / "release.sh"), "--version", later],
                           env={**self.env, "ZCB_TEST_MACHINE": str(machine), "ZCB_TEST_PHONE_PORT": str(self.server.server_address[1])})
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual((old["OPT"] / "app" / "VERSION").read_text(encoding="utf-8").strip(), later)
                admin = (HERE / "console-admin").read_text(encoding="utf-8")
                admin = re.sub(r'(?m)^(OPT|VAR)="(/[^"]+)"$', rf'\1="{machine}\2"', admin)
                (machine / "admin").write_text(with_stand_ins(admin, self.root_stubs, self.stubs, then="/usr/bin:/bin"), encoding="utf-8")
                (machine / "calls").unlink()
                run(["bash", str(machine / "admin"), "list-people"], env={**self.env, "ZCB_TEST_MACHINE": str(machine)})
                self.assertTrue(any(line.startswith("runuser zcbconsole: ") and line.endswith(f" -m zcb_console list-people --dir {old['VAR']}/service")
                                    for line in self.called(machine)), self.called(machine))
                self.assertEqual(self.with_the_names_of_now(machine), [])
                done = run(["bash", str(old["OPT"] / "app" / "deploy" / "console" / "uninstall.sh")],
                           env={**self.env, "ZCB_TEST_MACHINE": str(machine)})
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual((list(units.iterdir()), old["OPT"].exists(), (old["VAR"] / "service" / "config.json").exists()),
                                 ([], False, True))

    def test_a_version_from_before_the_names_of_now_is_refused_beside_an_installation_with_them(self) -> None:
        repo = self.tmp / "repo-names"
        if not repo.exists():
            shutil.copytree(self.tmp / "repo", repo)
            text = self.version_files["deploy/console/layout.sh"].decode("utf-8").replace("coding-wand-console", "zcb-console")
            type(self).before_the_names = committed(repo, {"deploy/console/layout.sh": text.encode("utf-8")})
        machine = self.machine()
        done = self.install(machine, repo="repo-names")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        before = tree_of(machine / "opt")
        done = self.roots_own(machine, "install.sh", "--host", HOST, "--no-site", "--bot-user", ME, "--repo", str(repo),
                              "--venv", str(self.environment), "--bot-config", str(self.config), "--version", self.before_the_names)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("is from before the console got the names it has now", done.stderr)
        self.assertIn("Nothing was changed.", done.stderr)
        self.assertEqual(tree_of(machine / "opt"), before)
        other = self.machine()
        (other / "opt" / "zcb-console").mkdir()
        self.assertEqual(self.install(other, repo="repo-names").returncode, 0)
        done = run(["bash", str(other / "opt/zcb-console/app/deploy/console/release.sh"), "--version", self.before_the_names],
                   env={**self.env, "ZCB_TEST_MACHINE": str(other), "ZCB_TEST_PHONE_PORT": str(self.server.server_address[1])})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((other / "opt/zcb-console/app/VERSION").read_text(encoding="utf-8").strip(), self.before_the_names)
        self.assertEqual(self.with_the_names_of_now(other), [])

    def test_the_existing_instances_settings_are_found_where_it_has_them(self) -> None:
        for name in ("coding-wand",
                     ):
            with self.subTest(name=name):
                machine = self.machine()
                there = machine / "home" / ".config" / name
                there.mkdir(parents=True)
                (there / "config.env").write_text(EXISTING_CONFIG, encoding="utf-8")
                done = self.install(machine, "--host", HOST, "--no-site", "--bot-user", ME, "--repo", str(self.tmp / "repo"),
                                    "--venv", str(self.environment), plain=True)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                record = (machine / self.layout["INSTALL_ARGS"].lstrip("/")).read_bytes().split(b"\0")
                self.assertEqual(record[record.index(b"--bot-config") + 1].decode(), f"{there}/config.env")

    def test_a_fresh_machine_takes_no_other_instances_price_table(self) -> None:
        places = self.layout
        machine, words = self.fresh_machine()
        beside = machine / "home" / ".config" / "coding-wand"
        beside.mkdir(parents=True)
        (beside / "prices.json").write_text("{}\n", encoding="utf-8")
        done = self.install(machine, *words, "--no-site", plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        etc = machine / places["ETC"].lstrip("/")
        self.assertEqual(sorted(path.name for path in etc.iterdir()), ["bot.env", "keyfile"])
        (etc / "prices.json").symlink_to(beside / "prices.json")
        done = self.install(machine, *words, "--no-site", plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse((etc / "prices.json").is_symlink())

    def test_the_language_word(self) -> None:
        places = self.layout
        machine, words = self.fresh_machine()
        done = self.install(machine, *words, "--no-site", plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        (init,) = [line for line in self.called(machine) if " -m zcb_console init " in line]
        self.assertNotIn("--language", init)
        machine, words = self.fresh_machine()
        done = self.install(machine, *words, "--no-site", "--language", "zh", plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        (init,) = [line for line in self.called(machine) if " -m zcb_console init " in line]
        self.assertTrue(init.endswith(" --language zh"), init)
        recorded = (machine / places["INSTALL_ARGS"].lstrip("/")).read_bytes().split(b"\0")[:-1]
        self.assertEqual(recorded[-2:], [b"--language", b"zh"])
        done = self.install(machine, *words, "--no-site", "--language", "en", plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual([line for line in self.called(machine) if " -m zcb_console init " in line], [])

    def test_the_bot_beside_the_page_speaks_the_pages_language(self) -> None:
        places = self.layout

        def language(machine: Path) -> list[str]:
            text = (machine / places["ETC"].lstrip("/") / "bot.env").read_text(encoding="utf-8")
            return [line for line in text.splitlines() if "DEFAULT_LANGUAGE" in line]

        machine, words = self.fresh_machine()
        done = self.install(machine, *words, "--no-site", plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(language(machine), ["WAND_DEFAULT_LANGUAGE=en"])
        machine, words = self.fresh_machine()
        done = self.install(machine, *words, "--no-site", "--language", "zh", plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(language(machine), ["WAND_DEFAULT_LANGUAGE=zh"])
        for more in (("--language", "en"), ()):
            done = self.install(machine, *words, "--no-site", *more, plain=True)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertEqual(language(machine), ["WAND_DEFAULT_LANGUAGE=zh"], more)
        config = machine / places["INSTANCE"].lstrip("/") / "config.json"
        held = json.loads(config.read_text(encoding="utf-8"))
        self.assertEqual(held.pop("language"), "zh")
        config.write_text(json.dumps(held), encoding="utf-8")
        done = self.install(machine, *words, "--no-site", "--language", "en", plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(language(machine), ["WAND_DEFAULT_LANGUAGE=zh"])

    def test_a_fresh_machine_removed_says_the_certificate_stops_renewing(self) -> None:
        machine, words = self.fresh_machine()
        done = self.install(machine, *words, plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        done = self.roots_own(machine, "uninstall.sh")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("The certificate was renewed through the site's own port-80 server, and that is gone too. So renewals will fail from now on.",
                      done.stdout)

    def test_a_fresh_machine_ended_while_certbot_runs(self) -> None:
        places = self.layout
        machine, words = self.fresh_machine(certbot="ended")
        with signals_as_the_unit_has_them():
            done = self.install(machine, *words, plain=True)
        self.assertEqual(done.returncode, 143, done.stdout + done.stderr)
        self.assertTrue((machine / "site-at-certbot").exists(), "certbot was asked with the port-80 server in place")
        self.assertIn("The port-80 server for the certificate check was removed again.", done.stderr)
        self.assertFalse((machine / places["NGINX_SITE"].lstrip("/")).exists())
        self.assertFalse((machine / places["NGINX_LINK"].lstrip("/")).is_symlink())
        self.assertEqual(self.called(machine).count("systemctl reload nginx"), 2, "in, then out again")

    def test_the_challenge_directory_is_made_again_beside_a_certificate_that_is_there(self) -> None:
        places = self.layout
        machine, words = self.fresh_machine()
        done = self.install(machine, *words, plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        acme = machine / places["VAR"].lstrip("/") / "acme"
        acme.rmdir()
        done = self.install(machine, *words, plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("There's a certificate already.", done.stdout)
        self.assertTrue(acme.is_dir())
        self.assertEqual(self.owner(acme), "root:root")

    def test_something_on_port_443_whose_certificate_cannot_be_read_still_stops_the_site(self) -> None:
        places = self.layout
        machine, words = self.fresh_machine()
        (machine / "own-stubs" / "ss").unlink()
        done = self.install(machine, *words, plain=True)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("the default site's certificate on port 443 can't be read", done.stderr)
        listens = re.findall(r"(?m)^\s*listen (.+);$", (machine / places["NGINX_SITE"].lstrip("/")).read_text(encoding="utf-8"))
        self.assertEqual(listens, ["80", "[::]:80"])

    SAID_ON_443 = {
        "refused": "40A7F36EF9760000:error:0A000458:SSL routines:ssl3_read_bytes:tlsv1 unrecognized name:"
                   "../ssl/record/rec_layer_s3.c:1599:SSL alert number 112",
        "closed": "40277D83457D0000:error:0A000126:SSL routines:ssl3_read_n:unexpected eof while reading:"
                  "../ssl/record/rec_layer_s3.c:316:",
        "no TLS": "4087BBDA1E740000:error:0A00010B:SSL routines:ssl3_get_record:wrong version number:"
                  "../ssl/record/ssl3_record.c:354:",
        "timed out": "",
        "certificate one": "made-up certificate one", "certificate two": "made-up certificate two",
    }

    def machine_with_a_default_site(self, before: str, after: str) -> tuple[Path, list[str]]:
        machine, words = self.fresh_machine()
        own = machine / "own-stubs"
        (own / "ss").unlink()
        site = machine / self.layout["NGINX_SITE"].lstrip("/")
        for when, kind in (("before", before), ("after", after)):
            (machine / f"said-{when}").write_text(self.SAID_ON_443[kind] + "\n", encoding="utf-8")
        (own / "openssl").write_text(f"""#!/bin/bash
if [ "$1" = x509 ]; then sed -n 's/^made-up certificate/sha256 Fingerprint=/p' | grep .; exit; fi
cat > /dev/null
when=before; if grep -q 'listen 443' "{site}"; then when=after; fi
if grep '^made-up certificate' "$ZCB_TEST_MACHINE/said-$when"; then exit 0; fi
cat "$ZCB_TEST_MACHINE/said-$when" >&2
exit 1
""", encoding="utf-8")
        return machine, words

    def listens(self, machine: Path) -> list[str]:
        site = machine / self.layout["NGINX_SITE"].lstrip("/")
        return re.findall(r"(?m)^\s*listen (.+);$", site.read_text(encoding="utf-8"))

    def test_a_default_site_that_refuses_unknown_names_is_kept(self) -> None:
        machine, words = self.machine_with_a_default_site("refused", "refused")
        done = self.install(machine, *words, plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("The site is in place, and the default site is still the one it was.", done.stdout)
        self.assertEqual(self.listens(machine), ["443 ssl http2", "[::]:443 ssl http2", "80", "[::]:80"])

    def test_a_default_site_that_answers_otherwise_after_the_reload_undoes_the_site(self) -> None:
        for before in ("refused", "certificate one"):
            with self.subTest(before=before):
                machine, words = self.machine_with_a_default_site(before, "certificate two")
                done = self.install(machine, *words, plain=True)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("the default site didn't answer with the same certificate or the same refusal as before",
                              done.stderr)
                self.assertEqual(self.listens(machine), ["80", "[::]:80"])
                self.assertEqual(self.called(machine).count("systemctl reload nginx"), 3)

    def test_a_default_site_whose_answer_cannot_be_told_stops_the_site(self) -> None:
        for kind in ("closed", "no TLS", "timed out"):
            with self.subTest(kind=kind):
                machine, words = self.machine_with_a_default_site(kind, kind)
                done = self.install(machine, *words, plain=True)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("the default site's certificate on port 443 can't be read", done.stderr)
                self.assertEqual(self.listens(machine), ["80", "[::]:80"])

    def test_the_acme_webroot_is_named(self) -> None:
        places = self.layout
        machine, words = self.fresh_machine()
        webroot = machine / "made-up-webroot"
        done = self.install(machine, *words, "--acme-webroot", str(webroot), "--check", plain=True)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"PROBLEM  there's no directory {webroot} (--acme-webroot)", done.stdout)
        self.assertEqual(done.stdout.count("PROBLEM"), 1, done.stdout)
        webroot.mkdir()
        done = self.install(machine, *words, "--acme-webroot", str(webroot), plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"certbot certonly --webroot -w {webroot} -d {HOST} --non-interactive --agree-tos --keep-until-expiring "
                      "--register-unsafely-without-email --deploy-hook systemctl reload nginx", self.called(machine))
        self.assertNotIn("listen 80", (machine / places["NGINX_SITE"].lstrip("/")).read_text(encoding="utf-8"))
        self.assertFalse((machine / places["VAR"].lstrip("/") / "acme").exists())
        recorded = (machine / places["INSTALL_ARGS"].lstrip("/")).read_bytes().split(b"\0")[:-1]
        self.assertEqual(recorded[-2:], [b"--acme-webroot", str(webroot).encode()])

    def test_root_runs_the_versions_own_installer_and_nothing_else_of_the_checkout(self) -> None:
        places = self.layout
        machine = self.machine()
        checkout, ran = machine / "checkout" / "deploy" / "console", machine / "ran"
        opt, units = machine / places["OPT"].lstrip("/"), machine / places["UNIT_DIR"].lstrip("/")

        def changed(name: str, change) -> None:
            path = checkout / name
            path.write_text(change(path.read_text(encoding="utf-8")), encoding="utf-8")

        changed("layout.sh", lambda text: f'echo "layout.sh" >> "{ran}"\n' + text)
        the_rest = '# shellcheck source=deploy/console/layout.sh\n. "$HERE/layout.sh"\n'
        self.assertEqual((checkout / "install.sh").read_text(encoding="utf-8").count(the_rest), 1)
        changed("install.sh", lambda text: text.replace(the_rest, f'echo "the rest of install.sh" >> "{ran}"\n' + the_rest))
        changed("console-admin", lambda text: "#!/bin/bash\n# made up: not what was reviewed\n")
        for name in ("coding-wand-console.service.in", "coding-wand-console-bot.service.in"):
            changed(name, lambda text: text.replace("[Service]\n", "[Service]\nExecStartPre=+/made-up/planted\n"))
            self.assertIn("/made-up/planted", (checkout / name).read_text(encoding="utf-8"))
        for name in ("uninstall.sh", "backup/install.sh"):
            if (checkout / name).exists():
                changed(name, lambda text: f'#!/bin/bash\necho "{name}" >> "{ran}"\n')
        changed("resolves_here.py", lambda text: f'open("{ran}", "a").write("resolves_here.py\\n")\n')

        done = self.install(machine)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse(ran.exists(), ran.read_text(encoding="utf-8") if ran.exists() else "")
        admin = machine / places["ADMIN"].lstrip("/")
        self.assertEqual(admin.read_bytes(), (HERE / "console-admin").read_bytes())
        for name in (places["SERVICE_UNIT"], places["BOT_UNIT"]):
            self.assertNotIn("/made-up/planted", (units / name).read_text(encoding="utf-8"), name)
        for name, content in self.version_files.items():
            self.assertEqual((opt / "app" / name).read_bytes(), content, name)
        for name in ("uninstall.sh", "backup/install.sh", "layout.sh", "console-admin", "pinned_tree.py"):
            if name.startswith("backup/") and not (HERE / "backup").exists():
                continue
            self.assertIn(f"deploy/console/{name}", self.version_files)
        self.assertEqual(list((machine / "run").glob("zcb-console-installer.*")), [])
        self.assertIn(f"sudo bash {machine / 'checkout' / 'deploy' / 'console' / 'install.sh'} --host {HOST} --site-only", done.stdout)
        done = self.install(machine, "--check")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Checks (these change nothing):", done.stdout)
        done = self.install(machine, "--render", str(machine / "rendered"))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("/made-up/planted", (machine / "rendered" / places["SERVICE_UNIT"]).read_text(encoding="utf-8"))
        self.assertFalse(ran.exists())
        self.assertEqual(list((machine / "run").glob("zcb-console-installer.*")), [])
        own = machine / "own-stubs"
        own.mkdir()
        (own / "id").write_text('#!/bin/bash\nexec /usr/bin/id "$@"\n', encoding="utf-8")
        (own / "id").chmod(0o755)
        done = self.install(machine, "--check")
        self.assertIn("Checks (these change nothing):", done.stdout)
        self.assertEqual(ran.read_text(encoding="utf-8").splitlines(), ["the rest of install.sh", "layout.sh"])
        self.assertEqual([line for line in self.called(machine) if "pinned_tree" in line or "--into" in line], [])

    def test_a_root_that_cannot_have_the_versions_installer_runs_nothing(self) -> None:
        places = self.layout

        def nothing_was_made(machine: Path) -> None:
            self.assertFalse((machine / places["OPT"].lstrip("/")).exists())
            self.assertEqual(list((machine / "run").iterdir()), [])
            self.assertEqual([line for line in self.called(machine) if line.startswith(("useradd", "systemctl"))], [])

        machine = self.machine(ZEROS)
        for more in ((), ("--check",), ("--render", str(machine / "rendered"))):
            done = self.install(machine, *more)
            self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
            self.assertIn("Stopped: this script doesn't name a version yet (its COMMIT= line), and root runs only the "
                          "installer of a version. Name one: --version SHA --repo DIR. Nothing was changed.", done.stderr)
            nothing_was_made(machine)
        self.assertEqual(self.called(machine), [])
        done = self.install(machine, "--help", plain=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("--host NAME", done.stdout)
        machine = self.machine("ab" * 20)
        done = self.install(machine)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("Stopped: the installer of the version abababababab can't be taken from the repository "
                      f"{self.tmp / 'repo'}: the repository has no object " + "ab" * 20, done.stderr)
        nothing_was_made(machine)
        machine = self.machine()
        name = self.lying_git(machine, "deploy/console/layout.sh")
        done = self.install(machine)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"the installer of the version {self.commit[:12]} can't be taken from the repository {self.tmp / 'repo'}: object {name} "
                      "(the file deploy/console/layout.sh) doesn't match its name", done.stderr)
        self.assertNotIn("Checks (these change nothing):", done.stdout)
        nothing_was_made(machine)
        machine = self.machine()
        for words, said in ((("--host", HOST, "--check"), "say who owns the repository and runs the Bot: --bot-user USER"),
                            (("--host", HOST, "--check", "--bot-user", "root"), "say who owns the repository"),
                            (("--host", HOST, "--check", "--bot-user", ME, "--repo", "relative"), "--repo needs an absolute path, not relative"),
                            (("--pinned", self.commit, str(machine / "made-up"), str(machine / "checkout"), "--host", HOST, "--check"),
                             "--pinned is only for this script itself, for the copy it makes")):
            done = self.install(machine, *words, plain=True)
            self.assertEqual(done.returncode, 1, (words, done.stdout, done.stderr))
            self.assertIn(said, done.stderr, words)
            nothing_was_made(machine)

    def test_a_later_version_from_roots_own_copy(self) -> None:
        places = self.layout
        repo, later = self.two_versions()
        machine = self.machine()
        opt = machine / places["OPT"].lstrip("/")
        words = ["--host", HOST, "--no-site", "--bot-user", ME, "--repo", str(repo), "--venv", str(self.environment),
                 "--bot-config", str(self.config)]
        done = self.install(machine, repo="repo-two")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        shutil.rmtree(machine / "checkout")

        def version() -> str:
            return (opt / "app" / "VERSION").read_text(encoding="utf-8").strip()

        def nothing_happened(done: subprocess.CompletedProcess, said: str, status: int = 1) -> None:
            self.assertEqual(done.returncode, status, done.stdout + done.stderr)
            self.assertIn(said, done.stderr)
            self.assertEqual(version(), self.commit)
            self.assertEqual([line for line in self.called(machine) if line.startswith(("systemctl", "useradd", "tar"))], [])
            self.assertEqual(list((machine / "run").glob("zcb-console-installer.*")), [])

        done = self.roots_own(machine, "install.sh", *words)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("The program is already this version.", done.stdout)
        self.assertIn(f"sudo bash {opt}/app/deploy/console/install.sh --host {HOST} --repo {repo} --site-only", done.stdout)
        self.assertEqual(version(), self.commit)
        for given, named in (((), self.commit), (("--version", later), later)):
            done = self.roots_own(machine, "install.sh", "--host", HOST, "--no-site", "--bot-user", ME, *given)
            nothing_happened(done, f"Stopped: say which repository to take the version {named[:12]} from: --repo DIR. "
                                   "Nothing was changed.")
            self.assertEqual(self.called(machine), [])
        for word in (later[:39], later.upper(), ZEROS, "main"):
            nothing_happened(self.roots_own(machine, "install.sh", "--version", word, *words),
                             "Stopped: --version doesn't name a version (the 40 digits of a commit's name). Nothing was changed.")
        nothing_happened(self.roots_own(machine, "install.sh", "--version", "ab" * 20, *words),
                         f"Stopped: the installer of the version abababababab can't be taken from the repository {repo}: "
                         "the repository has no object " + "ab" * 20)
        nothing_happened(self.roots_own(machine, "install.sh", "--version", later, *words, "--public-address", "--version"),
                         f"Stopped: --version names another version, but this is the installer of {self.commit[:12]}. "
                         "Nothing was changed.")

        done = self.roots_own(machine, "install.sh", "--version", later, *words)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"The program is now version {later[:12]}.", done.stdout)
        self.assertEqual(version(), later)
        self.assertEqual((opt / "app" / "console/zcb_console/static/page.html").read_bytes(), b"<p>made up: a later page</p>\n")
        called = self.called(machine)
        self.assertIn(f"systemctl stop {places['BOT_UNIT']} {places['SERVICE_UNIT']}", called)
        asked_of_git = [line.split(" git ", 1)[1] for line in called if re.search(r" git (?!\S*=)", line)]
        self.assertEqual(asked_of_git, [f"-C {repo} cat-file --batch"] * 3)
        self.assertEqual([path.name for path in (machine / "run").iterdir()], [Path(places["LOCK"]).name])
        done = self.roots_own(machine, "install.sh", "--version", self.commit, *words)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(version(), self.commit)
        self.assertFalse((opt / "app" / "console/zcb_console/static/page.html").exists())

        (machine / "own-stubs").mkdir()
        (machine / "own-stubs" / "id").write_text('#!/bin/bash\nexec /usr/bin/id "$@"\n', encoding="utf-8")
        (machine / "own-stubs" / "id").chmod(0o755)
        for given, named in (((), self.commit), (("--version", later), later)):
            done = self.roots_own(machine, "install.sh", "--check", *given, *words)
            self.assertIn(f"ok       the repository has the version {named[:12]}: ", done.stdout, done.stderr)
        done = self.roots_own(machine, "install.sh", "--check", "--version", later[:39], *words)
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("install.sh: --version needs the 40 digits of a commit's name", done.stderr)
        self.assertEqual(version(), self.commit)

    def test_the_words_of_a_run_are_kept_for_the_next(self) -> None:
        places = self.layout
        machine = self.machine()
        opt, var = machine / places["OPT"].lstrip("/"), machine / places["VAR"].lstrip("/")
        record = machine / places["INSTALL_ARGS"].lstrip("/")
        plain = ["--host", HOST, "--bot-user", ME, "--repo", str(self.tmp / "repo"), "--venv", str(self.environment),
                 "--bot-config", str(self.config)]

        def recorded() -> list[str]:
            words = record.read_bytes().decode("utf-8").split("\0")
            self.assertEqual(words.pop(), "", "a NUL after each word")
            return words

        for more in (("--check",), ("--render", str(machine / "rendered"))):
            self.assertEqual(self.install(machine, *more).returncode, 0)
            self.assertFalse(opt.exists())
        done = self.install(machine)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(recorded(), plain)
        self.assertEqual(record.stat().st_mode & 0o7777, 0o600)
        self.assertIn(f"\nWAND_CONSOLE_REPO={self.tmp / 'repo'}\n", (var / "etc" / "bot.env").read_text(encoding="utf-8"))

        (machine / f"active-{self.existing}").unlink()
        done = self.install(machine, "--only-bot", "--nginx-user", "daemon", "--public-address", "198.51.100.20",
                            "--public-address", "2001:db8::10")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        full = ["--only-bot", *plain, "--nginx-user", "daemon", "--public-address", "198.51.100.20",
                "--public-address", "2001:db8::10"]
        self.assertEqual(recorded(), full)
        self.assertEqual(record.stat().st_mode & 0o7777, 0o600)
        self.assertEqual(sorted(path.name for path in opt.iterdir()), ["app", "empty-home", "install.args", "venv", "venv.print"])
        (machine / f"active-{self.existing}").write_text("", encoding="utf-8")
        done = self.install(machine, "--only-bot")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(recorded(), full)

        own = machine / "own-stubs"
        own.mkdir()
        stand_ins = {
            "nginx": 'echo "nginx $*" >> "$ZCB_TEST_MACHINE/calls"\n',
            "openssl": 'cat > /dev/null\necho "made up: a fingerprint"\n',
            "curl": 'case "${@: -1}" in */c/me) printf 401 ;; *) printf 404 ;; esac\n',
        }
        for name, body in stand_ins.items():
            (own / name).write_text("#!/bin/bash\n" + body, encoding="utf-8")
            (own / name).chmod(0o755)
        for made in ("etc/nginx/sites-available", "etc/nginx/sites-enabled", f"etc/letsencrypt/live/{HOST}"):
            (machine / made).mkdir(parents=True)
        (machine / "etc/letsencrypt/live" / HOST / "fullchain.pem").write_text("made up\n", encoding="utf-8")
        written = (record.read_bytes(), record.stat().st_ino)
        done = self.install(machine, "--host", HOST, "--site-only", "--bot-user", ME, "--repo", str(self.tmp / "repo"), plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"All set: https://{HOST}", done.stdout)
        self.assertTrue((machine / places["NGINX_LINK"].lstrip("/")).is_symlink())
        self.assertEqual((record.read_bytes(), record.stat().st_ino), written)
        done = self.install(machine)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(recorded(), plain)

    def test_a_new_version_asked_for_in_the_page_and_the_removal(self) -> None:
        places = self.layout
        repo, later = self.two_versions()
        machine = self.machine()
        opt, var = machine / places["OPT"].lstrip("/"), machine / places["VAR"].lstrip("/")
        units, admin = machine / places["UNIT_DIR"].lstrip("/"), machine / places["ADMIN"].lstrip("/")
        watch, release = places["RELEASE_PATH_UNIT"], places["RELEASE_UNIT"]
        asked_for = machine / places["REQUEST"].lstrip("/")
        status_file = machine / places["RELEASE_STATUS"].lstrip("/")
        done = self.install(machine, repo="repo-two")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        called = self.called(machine)
        self.assertIn(f"systemctl enable {places['SERVICE_UNIT']} {places['BOT_UNIT']} {watch}", called)
        self.assertIn(f"systemctl restart {watch}", called)
        self.assertEqual([line for line in called if line.startswith("systemctl") and release in line], [])
        self.assertIn(f"\nPathExists={asked_for}\n", (units / watch).read_text(encoding="utf-8"))
        self.assertIn(f"\nExecStart=/bin/bash {opt}/app/deploy/console/release.sh --request\n",
                      (units / release).read_text(encoding="utf-8"))
        record = (machine / places["INSTALL_ARGS"].lstrip("/")).read_bytes()
        shutil.rmtree(machine / "checkout")

        def status() -> tuple:
            said = as_the_service_takes_it(status_file)
            return said["state"], said["nonce"], said["commit"], said["previous"], said["went_back"]

        def version() -> str:
            return (opt / "app" / "VERSION").read_text(encoding="utf-8").strip()

        asked_for.parent.mkdir()
        asked = request(commit=later)
        asked_for.write_text(json.dumps(asked), encoding="utf-8")
        done = self.roots_own(machine, "release.sh", "--request")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(version(), later)
        self.assertEqual(status(), ("done", NONCE, later, self.commit, None))
        tail = json.loads(status_file.read_text(encoding="ascii"))["tail"]
        self.assertIn(f"The program is now version {later[:12]}.", tail)
        self.assertTrue(tail.endswith("(devices, your own buttons, backup, removal), see docs/CONSOLE.md.\n"), tail[-200:])
        self.assertIn(tail, done.stdout, "the journal has all of it")
        self.assertEqual(status_file.stat().st_mode & 0o7777, 0o644)
        self.assertFalse(asked_for.exists())
        self.assertEqual([path.name for path in (machine / "run").iterdir()], [Path(places["LOCK"]).name])
        called = self.called(machine)
        self.assertIn(f"systemctl stop {places['BOT_UNIT']} {places['SERVICE_UNIT']}", called)
        self.assertIn(f"systemctl restart {places['SERVICE_UNIT']}", called)
        self.assertEqual([line for line in called if line.startswith("systemctl") and (release in line or watch in line)
                          and not line.startswith(("systemctl enable ", "systemctl is-active "))], [])
        self.assertEqual((machine / places["INSTALL_ARGS"].lstrip("/")).read_bytes(), record,
                         "the installer recorded the words it was handed: the same ones")

        asked_for.write_text(json.dumps(request(commit="ab" * 20, nonce="8d" * 16, asked_at=asked["asked_at"] + 1)),
                             encoding="utf-8")
        done = self.roots_own(machine, "release.sh", "--request")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(status(), ("failed", "8d" * 16, "ab" * 20, self.commit, True))
        self.assertIn("the installer of the version abababababab can't be taken from the repository",
                      json.loads(status_file.read_text(encoding="ascii"))["tail"])
        self.assertIn("The program is already this version.", done.stdout)
        self.assertEqual(version(), later)
        self.assertEqual([line for line in self.called(machine) if line.startswith(("systemctl stop", "systemctl restart"))], [])
        asked_for.write_text(json.dumps(request(commit=self.commit, nonce="8d" * 16, asked_at=asked["asked_at"] + 1)),
                             encoding="utf-8")
        before = status_file.read_bytes()
        done = self.roots_own(machine, "release.sh", "--request")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(status_file.read_bytes(), before, "its end stays what it was")
        self.assertEqual((version(), self.called(machine)), (later, []))

        done = self.roots_own(machine, "release.sh", "--version", self.commit)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(version(), self.commit)
        self.assertEqual(status(), ("done", None, self.commit, later, None))
        self.assertIn(f"The program is now version {self.commit[:12]}.", done.stdout)

        self.assertEqual(sorted(path.name for path in opt.iterdir()),
                         ["app", "empty-home", "install.args", "release.json", "venv", "venv.print"])
        asked_for.write_text(json.dumps(request(commit=later, nonce="9e" * 16)), encoding="utf-8")
        note = asked_for.parent / "asked.json"
        note.write_text('{"made up": "the service\'s note of the request"}\n', encoding="utf-8")
        done = self.roots_own(machine, "uninstall.sh")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        called = self.called(machine)
        self.assertEqual(called[:2], [f"systemctl disable --now {watch}", f"systemctl stop {release}"])
        self.assertEqual([line for line in called if line.startswith("systemctl") and release in line],
                         [f"systemctl stop {release}"])
        taken = (f"runuser {self.service_user}: env -i PATH=/usr/bin:/bin rm -f -- {asked_for} {note}")
        self.assertIn(taken, called)
        self.assertLess(called.index(f"systemctl disable --now {places['SERVICE_UNIT']}"), called.index(taken))
        self.assertFalse(os.path.lexists(asked_for))
        self.assertFalse(os.path.lexists(note))
        self.assertEqual(list(units.iterdir()), [])
        self.assertFalse(opt.exists())
        self.assertFalse(admin.exists() or os.path.lexists(admin.with_name("zcb-console-admin")))
        self.assertTrue((var / "service" / "config.json").exists())
        self.assertTrue(asked_for.parent.is_dir())

    def test_the_lock_is_taken_whatever_the_caller_hands_down(self) -> None:
        import fcntl

        places = self.layout
        machine = self.machine()
        lock = machine / places["LOCK"].lstrip("/")
        other = machine / "made-up-other-file"

        def install(handed: str) -> subprocess.CompletedProcess:
            (machine / "calls").unlink(missing_ok=True)
            words = ["--host", HOST, "--no-site", "--bot-user", ME, "--repo", str(self.tmp / "repo"),
                     "--venv", str(self.environment), "--bot-config", str(self.config)]
            return run(["bash", "-c", f'exec bash "$0" "$@" {handed}', str(machine / "installer" / "install.sh"), *words],
                       env={**self.env, "ZCB_TEST_MACHINE": str(machine),
                            "ZCB_TEST_PHONE_PORT": str(self.server.server_address[1])})

        with open(lock, "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            for handed in ("", f'9> "{other}"', f'9< "{lock}"', f'9>> "{lock}"', "9>&-"):
                with self.subTest(handed=handed):
                    done = install(handed)
                    self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                    self.assertIn("Stopped: another run of this installer (or the uninstaller) is at work. "
                                  "Wait until it has ended. Nothing was changed.", done.stderr)
                    self.assertFalse((machine / places["OPT"].lstrip("/")).exists())
                    self.assertEqual([line for line in self.called(machine) if line.startswith(("useradd", "systemctl restart"))], [])
        done = install(f'9< "{lock}"')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Both units are running.", done.stdout)

    def test_the_lock_is_roots_alone(self) -> None:
        places = self.layout
        repo, later = self.two_versions()
        machine = self.machine()
        lock = machine / places["LOCK"].lstrip("/")
        asked_for = machine / places["REQUEST"].lstrip("/")
        own = machine / "own-stubs"
        own.mkdir()
        (own / "chmod").write_text(f"""#!/bin/bash
if [ "$1" = 600 ] && [ "$2" = -- ] && [ "$3" = "$ZCB_TEST_MACHINE{places['LOCK']}" ]; then
    /usr/bin/stat -c %a "$3" >> "$ZCB_TEST_MACHINE/lock-modes"
fi
exec /usr/bin/chmod "$@"
""", encoding="utf-8")
        (own / "chmod").chmod(0o755)

        def modes() -> list[str]:
            found = (machine / "lock-modes").read_text(encoding="utf-8").split()
            (machine / "lock-modes").unlink()
            return found

        def nobody_else_had_it() -> None:
            self.assertEqual(lock.stat().st_mode & 0o7777, 0o600)
            self.assertFalse((machine / "descriptor-9").exists(),
                             (machine / "descriptor-9").read_text(encoding="utf-8") if (machine / "descriptor-9").exists() else "")

        words = ["--host", HOST, "--no-site", "--bot-user", ME, "--repo", str(repo), "--venv", str(self.environment),
                 "--bot-config", str(self.config)]
        done = run(["bash", "-c", 'umask 000; exec bash "$0" "$@"', str(machine / "installer" / "install.sh"), *words],
                   env={**self.env, "ZCB_TEST_MACHINE": str(machine),
                        "ZCB_TEST_PHONE_PORT": str(self.server.server_address[1])})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(modes(), ["600"], "made 0600 although the umask was 000")
        self.assertGreater(len([line for line in self.called(machine) if line.startswith("runuser ")]), 10)
        nobody_else_had_it()
        lock.chmod(0o644)
        asked_for.parent.mkdir()
        asked_for.write_text(json.dumps(request(commit=later)), encoding="utf-8")
        done = self.roots_own(machine, "release.sh", "--request")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((machine / places["OPT"].lstrip("/") / "app" / "VERSION").read_text(encoding="utf-8").strip(), later)
        self.assertEqual(modes(), ["644", "600", "600"], "release.sh, its copy, and the installer it hands the lock to")
        self.assertGreater(len([line for line in self.called(machine) if line.startswith("runuser ")]), 10)
        nobody_else_had_it()
        lock.chmod(0o666)
        done = self.roots_own(machine, "uninstall.sh")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(modes(), ["666"])
        self.assertTrue([line for line in self.called(machine) if line.startswith("runuser ")])
        nobody_else_had_it()

    def test_who_may_connect_to_the_two_listeners(self) -> None:
        places = self.layout
        phone_port, bot_port = self.server.server_address[1], places["BOT_PORT"]

        def machine_with(nginx_says: str | None) -> Path:
            machine = self.machine()
            own = machine / "own-stubs"
            own.mkdir()
            stand_ins = {
                "nft": 'echo "nft $*" >> "$ZCB_TEST_MACHINE/calls"\nexit 0\n',
                "runuser": f"""user="$2"
case "$*" in
    *socket.create_connection*)
        port="${{@: -1}}"
        echo "connect $user $port" >> "$ZCB_TEST_MACHINE/calls"
        if [ "$port" = {bot_port} ]; then [ "$user" = {ME} ]; exit $?; fi
        if [ -e "$ZCB_TEST_MACHINE/phone-open" ]; then exit 0; fi
        [ "$user" = daemon ] || [ "$user" = root ]; exit $? ;;
esac
exec "{self.root_stubs}/runuser" "$@"
""",
            }
            if nginx_says is not None:
                (machine / "nginx-T").write_text(nginx_says, encoding="utf-8")
                stand_ins["nginx"] = ('echo "nginx $*" >> "$ZCB_TEST_MACHINE/calls"\n[ "$*" = -T ] || exit 1\n'
                                      'cat "$ZCB_TEST_MACHINE/nginx-T"\n')
            for name, body in stand_ins.items():
                (own / name).write_text("#!/bin/bash\n" + body, encoding="utf-8")
                (own / name).chmod(0o755)
            return machine

        def rejects(machine: Path) -> list[str]:
            rule_file = machine / places["OPT"].lstrip("/") / "firewall.nft"
            return [line.strip() for line in code(rule_file.read_text(encoding="utf-8")).splitlines() if "reject" in line]

        said = ("# configuration file /etc/nginx/nginx.conf:\n#user nobody;\nuser daemon;\nworker_processes auto;\n"
                "http {\n    # user nobody;\n    server {\n        listen 80;\n    }\n}\n")
        machine = machine_with(said)
        done = self.install(machine)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("ok       nginx's workers run as daemon: only daemon and root will be able to connect to the page's port", done.stdout)
        self.assertIn(f"The firewall rules are loaded and tested. {ME} can connect to the Bot's port, and daemon and\n"
                      "root can connect to the page's port. Other users can't connect to either.", done.stdout)
        bot, phone = rejects(machine)
        self.assertIn(f'tcp dport {bot_port} ct state new meta skuid != "{ME}"', bot)
        self.assertIn(f'tcp dport {phone_port} ct state new meta skuid != "root" meta skuid != "daemon" counter reject', phone)
        called = self.called(machine)
        self.assertEqual([line for line in called if line.startswith("nginx ")], ["nginx -T"], "asked once, told nothing")
        self.assertEqual([line for line in called if line.startswith("connect ")],
                         [f"connect {ME} {bot_port}", f"connect {self.service_user} {bot_port}", f"connect nobody {bot_port}",
                          f"connect daemon {phone_port}", f"connect {self.service_user} {phone_port}",
                          f"connect {ME} {phone_port}", f"connect nobody {phone_port}"])
        rule_file = machine / places["OPT"].lstrip("/") / "firewall.nft"
        self.assertIn(f"nft -c -f {rule_file}", called)
        self.assertNotIn("PROBLEM", done.stdout)
        self.assertNotIn("Note:", done.stdout)
        firewall = places["FIREWALL_UNIT"]
        about = [line for line in called if line.startswith("nft ") or re.match(rf"systemctl (?!is-).*{re.escape(firewall)}$", line)]
        self.assertEqual(about, [f"nft -c -f {rule_file}", f"systemctl enable {firewall}", f"nft -f {rule_file}",
                                 f"systemctl start {firewall}", f"nft list table inet {places['NFT_TABLE']}"])
        self.assertLess(called.index(f"nft -f {rule_file}"), called.index(f"systemctl is-active --quiet {firewall}"))
        done = self.install(machine)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        called = self.called(machine)
        about = [line for line in called if line.startswith("nft ") or re.match(rf"systemctl (?!is-).*{re.escape(firewall)}$", line)]
        self.assertEqual(about, [f"nft -c -f {rule_file}", f"systemctl enable {firewall}", f"nft -f {rule_file}",
                                 f"nft list table inet {places['NFT_TABLE']}"], "a second run: loaded again, nothing started")
        record = machine / places["INSTALL_ARGS"].lstrip("/")
        self.assertNotIn(b"--nginx-user", record.read_bytes())

        (machine / "phone-open").write_text("", encoding="utf-8")
        done = self.install(machine)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"but a test of them failed ( {self.service_user} can connect to the page's port; "
                      f"{ME} can connect to the page's port; nobody can connect to the page's port;). They were removed again.", done.stdout)
        self.assertFalse(rule_file.exists())
        self.assertIn("Both units are running.", done.stdout)

        machine = machine_with(said)
        done = self.install(machine, "--nginx-user", "daemon")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual([line for line in self.called(machine) if line.startswith("nginx ")], [])
        self.assertEqual(len(rejects(machine)), 2)
        self.assertIn(b"\0--nginx-user\0daemon\0", (machine / places["INSTALL_ARGS"].lstrip("/")).read_bytes())

        for nothing in ("worker_processes auto;\nhttp {\n}\n", "user made-up-nobody-of-that-name;\n", 'user "x y";\n'):
            machine = machine_with(nothing)
            done = self.install(machine)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn("NOTE     nginx doesn't say who its workers run as", done.stdout)
            self.assertIn("No rule was made for the page's port, because it isn't known who nginx's workers run as", done.stdout)
            (bot,) = rejects(machine)
            self.assertIn(f"tcp dport {bot_port} ", bot)
            self.assertEqual([line for line in self.called(machine) if line.startswith("connect ")],
                             [f"connect {ME} {bot_port}", f"connect {self.service_user} {bot_port}", f"connect nobody {bot_port}"])
        machine = machine_with(None)
        done = self.install(machine)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("skipped  nginx isn't installed on this system. Nothing is in front of the page's port", done.stdout)
        self.assertEqual(len(rejects(machine)), 1)

    def test_a_stream_that_names_anything_special_is_never_extracted(self) -> None:
        import io
        import tarfile

        places = self.layout
        machine = self.machine()
        opt = machine / places["OPT"].lstrip("/")
        own = machine / "own-stubs"
        own.mkdir()
        (own / "runuser").write_text(f'''#!/bin/bash
case " $* " in *" tar -c "*) cat "{machine}/stream"; exit "$(cat "{machine}/stream-status")" ;; esac
exec "{self.root_stubs}/runuser" "$@"
''', encoding="utf-8")
        (own / "runuser").chmod(0o755)

        def member(name: str, kind: bytes = tarfile.REGTYPE, mode: int = 0o644, link: str = "") -> tarfile.TarInfo:
            info = tarfile.TarInfo(name)
            info.type, info.mode, info.linkname = kind, mode, link
            info.devmajor, info.devminor = 8, 0
            info.size = 8 if kind == tarfile.REGTYPE else 0
            return info

        refused = {
            "a block device": [member("./disk", tarfile.BLKTYPE)],
            "a character device": [member("./lib/null", tarfile.CHRTYPE)],
            "a pipe": [member("./pipe", tarfile.FIFOTYPE)],
            "a hard link": [member("./hard", tarfile.LNKTYPE, link="./made-up.py")],
            "a file with a set-user-ID, set-group-ID or sticky bit": [member("./suid", mode=0o4755)],
            "a name outside the directory that was copied": [member("/made-up/absolute")],
            'a name with ".." in it': [member("./lib/../../escape")],
        }
        for said, members in refused.items():
            with self.subTest(said=said):
                with tarfile.open(machine / "stream", "w", format=tarfile.GNU_FORMAT) as out:
                    for info in (member("./", tarfile.DIRTYPE, 0o755), member("./made-up.py"),
                                 member("./link", tarfile.SYMTYPE, link="/usr/bin"), *members):
                        out.addfile(info, io.BytesIO(b"made up\n") if info.size else None)
                (machine / "stream-status").write_text("0", encoding="utf-8")
                done = self.install(machine)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(f"Stopped: the copy of the virtual environment has {said} in it. It wasn't "
                              "extracted, and nothing was put in place.", done.stderr)
                self.assertEqual(sorted(path.name for path in opt.iterdir()), ["empty-home"])
                tars = [line for line in self.called(machine) if line.startswith("tar ")]
                self.assertEqual(len(tars), 2, tars)
                self.assertTrue(all(line.startswith("tar -t ") for line in tars), "listed, never extracted")
        for content, status, said in ((b"made up, and no tar stream\n" * 400, "0", "something that tar can't list to the end"),
                                      (b"", "3", "The installer stopped before the end")):
            with self.subTest(said=said):
                (machine / "stream").write_bytes(content)
                (machine / "stream-status").write_text(status, encoding="utf-8")
                done = self.install(machine)
                self.assertEqual(done.returncode, int(status) or 1, done.stdout + done.stderr)
                self.assertIn(said, done.stderr)
                self.assertEqual(sorted(path.name for path in opt.iterdir()), ["empty-home"])
                self.assertEqual([line for line in self.called(machine) if line.startswith("tar -x")], [])

    def test_a_git_of_the_bots_users_own_that_lies(self) -> None:
        places = self.layout
        machine = self.machine()
        name = self.lying_git(machine, "console/zcb_console/server.py")
        done = self.install(machine)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"PROBLEM  the version {self.commit[:12]} can't be taken from the repository {self.tmp / 'repo'} (--repo): "
                      f"object {name} (the file console/zcb_console/server.py) doesn't match its name", done.stdout)
        self.assertIn("Stopped: problems found: 1 (see above). Put them right, then run this again. Nothing was changed.", done.stderr)
        self.assertFalse((machine / places["OPT"].lstrip("/")).exists())
        self.assertEqual([line for line in self.called(machine) if line.startswith(("useradd", "systemctl restart"))], [])
        machine = self.machine()
        opt = machine / places["OPT"].lstrip("/")
        name = self.lying_git(machine, "console/zcb_console/server.py", honest_times=2)
        done = self.install(machine)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertNotIn("PROBLEM", done.stdout)
        self.assertIn(f"Stopped: the version {self.commit[:12]} can't be taken from the repository {self.tmp / 'repo'}: "
                      f"object {name} (the file console/zcb_console/server.py) doesn't match its name", done.stderr)
        self.assertIn("Nothing was put in place.", done.stderr)
        self.assertRegex(done.stderr, r"(?m)^  stopped   the program in ")
        self.assertEqual(sorted(path.name for path in opt.iterdir()), ["empty-home"])
        self.assertEqual([line for line in self.called(machine) if line.startswith(("systemctl restart", "systemctl stop"))], [])
        (machine / "home" / ".local" / "bin" / "git").unlink()
        done = self.install(machine)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((opt / "app" / "console/zcb_console/server.py").read_bytes(), PROGRAM["console/zcb_console/server.py"])


    def own_stub(self, machine: Path, name: str, body: str) -> None:
        (machine / "own-stubs").mkdir(exist_ok=True)
        (machine / "own-stubs" / name).write_text("#!/bin/bash\n" + body, encoding="utf-8")
        (machine / "own-stubs" / name).chmod(0o755)

    def with_its_own_settings(self, machine: Path, repo: Path) -> tuple[Path, list[str]]:
        config = machine / "config.env"
        config.write_text(EXISTING_CONFIG, encoding="utf-8")
        return config, ["--host", HOST, "--no-site", "--bot-user", ME, "--repo", str(repo), "--venv",
                        str(self.environment), "--bot-config", str(config)]

    def test_a_program_of_the_bots_users_under_a_tools_name_is_never_run(self) -> None:
        places = self.layout
        repo, later = self.two_versions()
        machine = self.machine()
        ran = machine / "planted-ran"
        for name in ("test", "cat", "find", "tar", "install", "realpath", "env", "python3", "python", "stat", "sort", "true"):
            planted = machine / "home" / ".local" / "bin" / name
            planted.write_text(f'#!/bin/bash\necho "{name} $*" >> "{ran}"\nexit 1\n', encoding="utf-8")
            planted.chmod(0o755)
        planted = machine / "home" / ".local" / "bin" / "git"
        planted.write_text(f'#!/bin/bash\necho git >> "{machine}/planted-git-ran"\nexec /usr/bin/git "$@"\n', encoding="utf-8")
        planted.chmod(0o755)
        config, words = self.with_its_own_settings(machine, repo)
        done = self.install(machine, *words, plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Both units are running.", done.stdout)
        self.assertFalse(ran.exists(), ran.read_text(encoding="utf-8") if ran.exists() else "")
        self.assertEqual((machine / "planted-git-ran").read_text(encoding="utf-8").split(), ["git"] * 3)
        (machine / "prices.json").write_text("{}\n", encoding="utf-8")
        done = self.roots_own(machine, "install.sh", "--version", later, *words)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"systemctl stop {places['BOT_UNIT']} {places['SERVICE_UNIT']}", self.called(machine))
        self.assertEqual((machine / places["ETC"].lstrip("/") / "prices.json").readlink(), machine / "prices.json")
        self.assertFalse(ran.exists(), ran.read_text(encoding="utf-8") if ran.exists() else "")
        home = machine / "home"
        as_bot = [line for line in self.called(machine) if line.startswith(f"runuser {ME}: ")]
        self.assertGreater(len(as_bot), 10)
        for line in as_bot:
            (path,) = re.findall(r" PATH=(\S+) ", line)
            command = line.split(f" PATH={path} ", 1)[1].split()
            command = [word for word in command if not re.fullmatch(r"[A-Z_]+=\S*", word)]
            if path == "/usr/bin:/bin":
                self.assertIn(command[0], ("test", "cat", "find", "tar", "install", "realpath"), line)
            else:
                self.assertEqual(path, f"{home}/.local/bin:/usr/local/bin:/usr/bin:/bin", line)
                self.assertTrue(command[0] == "git" or command[0].endswith("/bin/python"), line)

    def test_settings_the_bot_refuses_stop_the_run_before_anything_is_stopped(self) -> None:
        places = self.layout
        repo, later = self.two_versions()
        machine = self.machine()
        opt, etc = machine / places["OPT"].lstrip("/"), machine / places["ETC"].lstrip("/")
        asked_for, status_file = machine / places["REQUEST"].lstrip("/"), machine / places["RELEASE_STATUS"].lstrip("/")
        config, words = self.with_its_own_settings(machine, repo)
        done = self.install(machine, *words, plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        written = (etc / "bot.env").read_bytes()
        running = sorted(path.name for path in machine.glob("active-coding-wand-console*"))
        self.assertEqual(running, sorted(f"active-{places[name]}" for name in ("SERVICE_UNIT", "BOT_UNIT", "RELEASE_PATH_UNIT")))
        in_opt = sorted(path.name for path in opt.iterdir())

        def nothing_that_runs_was_touched() -> None:
            self.assertEqual([line for line in self.called(machine)
                              if re.match(r"systemctl (stop|start|restart|enable|disable|daemon-reload)", line)], [])
            self.assertEqual((opt / "app" / "VERSION").read_text(encoding="utf-8").strip(), self.commit)
            self.assertEqual((etc / "bot.env").read_bytes(), written)
            self.assertEqual(sorted(path.name for path in machine.glob("active-coding-wand-console*")), running)
            self.assertTrue((machine / "listening").exists())
            self.assertEqual(sorted(path.name for path in etc.iterdir()), ["bot.env", "keyfile"])
            self.assertEqual(sorted(path.name for path in opt.iterdir() if path.name != "release.json"), in_opt)

        refused = ("Stopped: the settings this run would write for the console's Bot don't pass the Bot's own "
                   "check, so nothing that runs was touched. The check prints paths from the settings, so its output isn't shown here. To see it")
        config.write_text(EXISTING_CONFIG + "ZCB_MADE_UP_REFUSED=1\n", encoding="utf-8")
        for version in (later, self.commit):
            with self.subTest(version=version):
                done = self.roots_own(machine, "install.sh", "--version", version, *words)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(refused, done.stderr)
                self.assertIn("then the Bot's own check on DIR/bot.env as", done.stderr)
                self.assertRegex(done.stderr, r"(?m)^  stopped   the program in ")
                nothing_that_runs_was_touched()
        key = etc / "keyfile"
        key.chmod(0o400)
        done = self.roots_own(machine, "install.sh", "--version", later, *words)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(refused, done.stderr)
        nothing_that_runs_was_touched()
        self.assertEqual((key.stat().st_mode & 0o7777, self.owner(key)), (0o600, f"{ME}:{run(['id', '-gn']).stdout.strip()}"))
        asked_for.parent.mkdir()
        asked_for.write_text(json.dumps(request(commit=later)), encoding="utf-8")
        done = self.roots_own(machine, "release.sh", "--request")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        said = as_the_service_takes_it(status_file)
        self.assertEqual((said["state"], said["went_back"], said["commit"]), ("failed", False, later))
        self.assertIn("don't pass the Bot's own check, so nothing that runs was touched", said["tail"])
        self.assertEqual(done.stdout.count("nothing that runs was touched"), 2, "both installers")
        nothing_that_runs_was_touched()
        for value in PRINTED_NEVER:
            self.assertNotIn(value, done.stdout + done.stderr)
        config.write_text(EXISTING_CONFIG, encoding="utf-8")
        data = machine / places["BOT_DIR"].lstrip("/") / "data"
        data.rmdir()
        data.write_text("made up: no directory\n", encoding="utf-8")
        done = self.roots_own(machine, "install.sh", "--version", later, *words)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"Stopped: {ME} can't make the directories state and data in ", done.stderr)
        self.assertIn("nothing that runs was touched.", done.stderr)
        nothing_that_runs_was_touched()
        data.unlink()
        self.own_stub(machine, "runuser", f'''case " $* " in *" cat {config} "*)
    count="$(cat "{machine}/settings-read" 2>/dev/null || echo 0)"; echo $((count + 1)) > "{machine}/settings-read"
    if [ "$count" -ge 2 ]; then echo "WAND_WORKSPACE_ROOTS=/srv/made-up-work/../.."; exit 0; fi ;;
esac
exec "{self.root_stubs}/runuser" "$@"
''')
        done = self.roots_own(machine, "install.sh", "--version", later, *words)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertNotIn("PROBLEM", done.stdout)
        self.assertIn("Stopped: a workspace root of the existing Bot is \"/\", or its path has a \".\", a \"..\" or two slashes in a row in it.", done.stderr)
        nothing_that_runs_was_touched()
        (machine / "own-stubs" / "runuser").unlink()
        done = self.roots_own(machine, "install.sh", "--version", later, *words)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((opt / "app" / "VERSION").read_text(encoding="utf-8").strip(), later)
        self.assertIn("The settings are in place and pass the Bot's own check (no value is shown).", done.stdout)
        self.assertEqual(sorted(path.name for path in etc.iterdir()), ["bot.env", "keyfile"])
        config.write_text(EXISTING_CONFIG + "ZCB_MADE_UP_REFUSED=1\n", encoding="utf-8")
        self.own_stub(machine, "id", 'exec /usr/bin/id "$@"\n')
        shown = machine / "shown"
        done = self.roots_own(machine, "install.sh", "--host", HOST, "--bot-config", str(config), "--render", str(shown))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        for content, status in ((None, 2), (EXISTING_CONFIG, 0)):
            if content is not None:
                config.write_text(content, encoding="utf-8")
                self.roots_own(machine, "install.sh", "--host", HOST, "--bot-config", str(config), "--render", str(shown))
            check = run([str(opt / "venv" / "bin" / "python"), "-m", "coding_wand", "--env-file", str(shown / "bot.env"),
                         "check"], env={"PYTHONPATH": str(opt / "app" / "src"), "PATH": "/usr/bin:/bin"})
            self.assertEqual(check.returncode, status, check.stdout + check.stderr)

    def test_a_run_ended_from_outside_cleans_up_and_leaves_a_program(self) -> None:
        places = self.layout
        repo, later = self.two_versions()
        machine = self.machine()
        opt = machine / places["OPT"].lstrip("/")
        config, words = self.with_its_own_settings(machine, repo)
        done = self.install(machine, *words, plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        lock = Path(places["LOCK"]).name
        self.own_stub(machine, "mv", f"""/usr/bin/mv "$@" || exit $?
if [ "${{@: -1}}" = "{opt}/app.old" ] && [ -e "{machine}/end-it" ]; then
    rm -f "{machine}/end-it"
    kill -TERM "$PPID"
fi
""")
        (machine / "end-it").write_text("", encoding="utf-8")
        with signals_as_the_unit_has_them():
            done = self.roots_own(machine, "install.sh", "--version", later, *words)
        self.assertEqual(done.returncode, 143, done.stdout + done.stderr)
        self.assertFalse((machine / "end-it").exists(), "the run got to the move")
        self.assertIn(f"The run stopped after the previous {opt}/app was moved aside for the new one. "
                      "It was put back.", done.stderr)
        self.assertIn("The installer stopped before the end.", done.stderr)
        self.assertEqual((opt / "app" / "VERSION").read_text(encoding="utf-8").strip(), self.commit)
        self.assertEqual(sorted(path.name for path in opt.iterdir()), ["app", "empty-home", "install.args", "venv", "venv.print"])
        self.assertEqual([path.name for path in (machine / "run").iterdir()], [lock])
        self.assertTrue((opt / "app" / "deploy" / "console" / "release.sh").is_file())
        done = self.roots_own(machine, "install.sh", *words)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        planted = machine / "home" / ".local" / "bin" / "git"
        planted.write_text(f"""#!/bin/bash
pid=$PPID
while [ "$pid" -gt 1 ]; do
    if tr '\\0' ' ' < /proc/$pid/cmdline | grep -qF "{machine}/installer/install.sh"; then kill -TERM "$pid"; fi
    pid="$(awk '{{print $4}}' /proc/$pid/stat)"
done
exec /usr/bin/git "$@"
""", encoding="utf-8")
        planted.chmod(0o755)
        self.names(machine, later)
        with signals_as_the_unit_has_them():
            done = self.install(machine, *words, plain=True)
        self.assertIn(done.returncode, (1, 143), done.stdout + done.stderr)
        if done.returncode == 1:
            self.assertRegex(done.stderr, r"the installer of the version \w{12} can't be taken from the repository \S+: ")
        self.assertEqual([path.name for path in (machine / "run").iterdir()], [lock])
        self.assertEqual((opt / "app" / "VERSION").read_text(encoding="utf-8").strip(), self.commit)

    def test_a_unit_that_does_not_stay_up_is_stopped_and_the_version_before_comes_back(self) -> None:
        places = self.layout
        service, bot = places["SERVICE_UNIT"], places["BOT_UNIT"]
        repo, later = self.two_versions()
        machine = self.machine()
        opt = machine / places["OPT"].lstrip("/")
        asked_for, status_file = machine / places["REQUEST"].lstrip("/"), machine / places["RELEASE_STATUS"].lstrip("/")
        self.own_stub(machine, "systemctl", f'''at="$ZCB_TEST_MACHINE"
if [ "$1" = restart ] && [ -e "$at/falls-over" ]; then
    for unit in "${{@:2}}"; do
        if grep -qxF "$unit" "$at/falls-over" && grep -qxF "$(cat "$at{places['OPT']}/app/VERSION")" "$at/falls-over"; then
            echo "systemctl $*" >> "$at/calls"
            echo activating > "$at/state-$unit"
            exit 0
        fi
    done
fi
if [ "$1" = stop ]; then for unit in "${{@:2}}"; do rm -f "$at/state-$unit"; done; fi
exec "{self.stubs}/systemctl" "$@"
''')
        done = self.install(machine, repo="repo-two")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        asked_for.parent.mkdir()
        stop, start = f"systemctl stop {bot} {service}", f"systemctl restart {service}"
        for number, unit_name in enumerate((service, bot)):
            with self.subTest(falls_over=unit_name):
                (machine / "falls-over").write_text(f"{unit_name}\n{later}\n", encoding="utf-8")
                asked_for.write_text(json.dumps(request(commit=later, nonce=f"{number + 1:032x}")), encoding="utf-8")
                done = self.roots_own(machine, "release.sh", "--request")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                said = as_the_service_takes_it(status_file)
                self.assertEqual((said["state"], said["went_back"], said["commit"]), ("failed", True, later))
                self.assertIn("did not come up." if unit_name == service else "the console's Bot did not stay up.", said["tail"])
                self.assertIn("Both units were stopped. Nothing starts again by itself, and the ports are free.\n", said["tail"])
                self.assertIn(f"The run stopped after the previous {opt}/app was moved aside for the new one. It was put back.", said["tail"])
                called = self.called(machine)
                stops = [index for index, line in enumerate(called) if line == stop]
                starts = [index for index, line in enumerate(called) if line == start]
                self.assertEqual((len(stops), len(starts)), (2, 2), [line for line in called if "ss " not in line])
                self.assertTrue(stops[0] < starts[0] < stops[1] < starts[1], (stops, starts))
                self.assertNotIn("another program has port", done.stdout)
                self.assertEqual((opt / "app" / "VERSION").read_text(encoding="utf-8").strip(), self.commit)
                self.assertIn(f"Version {later[:12]} was not installed. Version {self.commit[:12]} is in place again.", done.stdout)
                self.assertEqual(sorted(path.name for path in machine.glob("state-*")), [])
                for name in (service, bot):
                    self.assertTrue((machine / f"active-{name}").exists(), name)
                self.assertTrue((machine / "listening").exists())
        (machine / "falls-over").unlink()
        for name in (service, bot):
            (machine / f"active-{name}").unlink()
        (machine / f"state-{service}").write_text("activating", encoding="utf-8")
        words = ["--host", HOST, "--no-site", "--bot-user", ME, "--repo", str(repo), "--venv", str(self.environment),
                 "--bot-config", str(self.config)]
        done = self.roots_own(machine, "install.sh", "--version", later, *words)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        called = self.called(machine)
        self.assertIn(stop, called)
        self.assertLess(called.index(stop), called.index(start))
        self.assertIn("ok       the console service is running, and ports", done.stdout)

    def test_what_the_bots_users_programs_print_goes_nowhere(self) -> None:
        machine = self.machine()
        environment = machine / "the-bots-venv"
        shutil.copytree(self.environment, environment, symlinks=True)
        (site,) = environment.glob("lib/python*/site-packages")
        (site / "made_up_noise.pth").write_text(
            'import sys; sys.stdout.write("MADE-UP-NOISE\\n"); sys.stderr.write("MADE-UP-NOISE\\n")\n', encoding="utf-8")
        self.assertIn("MADE-UP-NOISE", run([str(environment / "bin" / "python"), "-c", "pass"]).stdout)
        repo, _ = self.two_versions()
        config, words = self.with_its_own_settings(machine, repo)
        words[words.index("--venv") + 1] = str(environment)
        done = self.install(machine, *words, plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("MADE-UP-NOISE", done.stdout + done.stderr)

    def test_a_listener_beside_the_running_service(self) -> None:
        places = self.layout
        port = places["BOT_PORT"]
        repo, later = self.two_versions()
        machine = self.machine()
        opt = machine / places["OPT"].lstrip("/")
        config, words = self.with_its_own_settings(machine, repo)
        done = self.install(machine, *words, plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        rows = machine / f"rows-{port}"
        rows.write_text(f'LISTEN 0 5 [::1]:{port} [::]:* users:(("python3",pid=999,fd=3))\n', encoding="utf-8")
        done = self.roots_own(machine, "release.sh", "--version", later)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((opt / "app" / "VERSION").read_text(encoding="utf-8").strip(), later, done.stdout + done.stderr)
        self.assertIn("ok       the console service is running, and ports", done.stdout)
        self.assertNotIn("another process holds port", done.stdout + done.stderr)
        for name in (places["SERVICE_UNIT"], places["BOT_UNIT"]):
            self.assertTrue((machine / f"active-{name}").exists(), name)
        rows.write_text(f'LISTEN 0 5 0.0.0.0:{port} 0.0.0.0:* users:(("python3",pid=999,fd=3))\n', encoding="utf-8")
        done = self.roots_own(machine, "install.sh", "--version", self.commit, *words)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"PROBLEM  another process holds port {port} beside the console service", done.stdout)
        self.assertEqual([line for line in self.called(machine) if line.startswith("systemctl stop")], [])
        self.assertEqual((opt / "app" / "VERSION").read_text(encoding="utf-8").strip(), later)
        for name in (places["SERVICE_UNIT"], places["BOT_UNIT"]):
            self.assertTrue((machine / f"active-{name}").exists(), name)

    def test_a_workspace_root_where_var_lies_on_another_disk(self) -> None:
        places = self.layout
        machine = self.machine()
        disk = machine / "made-up-disk"
        (disk / "coding-wand-console").mkdir(parents=True)
        (machine / places["VAR"].lstrip("/")).symlink_to(disk / "coding-wand-console")
        config, words = self.with_its_own_settings(machine, self.tmp / "repo")
        for root, problem in ((disk, "has {} in it"), (disk / "coding-wand-console" / "made-up", "is inside {}"), (machine / "made-up-other", None)):
            with self.subTest(root=root.name):
                config.write_text(f"WAND_WORKSPACE_ROOTS={root}\n", encoding="utf-8")
                done = self.install(machine, *words, "--check", plain=True)
                said = done.stdout + done.stderr
                if problem is None:
                    self.assertNotIn("PROBLEM  a workspace root", said)
                else:
                    self.assertEqual(done.returncode, 1, said)
                    self.assertIn(f"PROBLEM  a workspace root of the existing Bot {problem.format(f'{disk}/coding-wand-console')}. Choose another directory\n", said)

    def a_machine_with_its_own_environment(self) -> tuple[Path, Path, Path, list[str], str]:
        repo, later = self.two_versions()
        machine = self.machine()
        opt = machine / self.layout["OPT"].lstrip("/")
        environment = machine / "the-bots-venv"
        shutil.copytree(self.environment, environment, symlinks=True)
        (site,) = environment.glob("lib/python*/site-packages")
        _, words = self.with_its_own_settings(machine, repo)
        words[words.index("--venv") + 1] = str(environment)
        done = self.install(machine, *words, plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return machine, opt, site, words, later

    def test_a_run_that_fails_after_the_units_are_up_leaves_the_old_mark(self) -> None:
        machine, opt, site, words, later = self.a_machine_with_its_own_environment()
        copy, mark = tree_of(opt / "venv"), (opt / "venv.print").read_text(encoding="utf-8")
        self.failing_systemctl(machine)
        (site / "made_up_later-1.0.dist-info").mkdir()
        path_unit = self.layout["RELEASE_PATH_UNIT"]
        (machine / f"active-{path_unit}").unlink()
        (machine / "fail").write_text(f"fails: restart {path_unit}\n{later}\n", encoding="utf-8")
        done = self.roots_own(machine, "install.sh", "--version", later, *words)
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Both units are running.", done.stdout)
        self.assertNotEqual(tree_of(opt / "venv"), copy)
        self.assertEqual(tree_of(opt / "venv.old"), copy)
        self.assertEqual((opt / "venv.print").read_text(encoding="utf-8"), mark, "the old mark, not the new one")
        (machine / "fail").unlink()
        done = self.roots_own(machine, "install.sh", "--version", self.commit, *words)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("the copy in place is kept", done.stdout)
        self.assertNotEqual((opt / "venv.print").read_text(encoding="utf-8"), mark)
        self.assertEqual((opt / "app" / "VERSION").read_text(encoding="utf-8").strip(), self.commit)
        self.assertEqual(sorted(path.name for path in opt.iterdir()), ["app", "empty-home", "install.args", "venv", "venv.print"])

    def test_a_run_ended_from_outside_after_the_move_does_not_name_the_environment(self) -> None:
        machine, opt, site, words, later = self.a_machine_with_its_own_environment()
        copy, mark = tree_of(opt / "venv"), (opt / "venv.print").read_text(encoding="utf-8")
        (site / "made_up_later-1.0.dist-info").mkdir()
        self.own_stub(machine, "systemctl", f'''at="$ZCB_TEST_MACHINE"
if [ "$1" = daemon-reload ] && [ "$(cat "$at{self.layout['OPT']}/app/VERSION" 2>/dev/null)" = "{later}" ]; then
    echo "systemctl $*" >> "$at/calls"; kill -TERM "$PPID"; exit 0
fi
exec "{self.stubs}/systemctl" "$@"
''')
        done = self.roots_own(machine, "release.sh", "--version", later)
        said = done.stdout + done.stderr
        self.assertIn(f"Version {later[:12]} was not installed", said)
        self.assertIn(f"The run stopped after the previous {opt}/venv was moved aside for the new one. It was put back.", said)
        self.assertNotIn("the copy in place is kept", said)
        self.assertIn(f"Version {later[:12]} was not installed. Version {self.commit[:12]} is in place again.", said)
        self.assertEqual((opt / "app" / "VERSION").read_text(encoding="utf-8").strip(), self.commit, said)
        self.assertNotEqual(tree_of(opt / "venv"), copy, "copied once more")
        self.assertNotEqual((opt / "venv.print").read_text(encoding="utf-8"), mark)
        self.assertEqual(sorted(path.name for path in opt.iterdir()),
                         ["app", "empty-home", "install.args", "release.json", "venv", "venv.print"])
        for name in (self.layout["SERVICE_UNIT"], self.layout["BOT_UNIT"]):
            self.assertTrue((machine / f"active-{name}").exists(), name)

    def failing_systemctl(self, machine: Path) -> None:
        self.own_stub(machine, "systemctl", f'''at="$ZCB_TEST_MACHINE"
if [ -e "$at/fail" ] && [ "$(sed -n 2p "$at/fail")" = "$(cat "$at{self.layout['OPT']}/app/VERSION" 2>/dev/null)" ]; then
    what="$(sed -n 1p "$at/fail")"
    if [ "$what" = "fails: $*" ]; then echo "systemctl $*" >> "$at/calls"; exit 1; fi
    unit="${{what#*: }}"
    if [ "$1" = restart ] && [[ "$what" == "falls over: "* || "$what" == "squatted: "* ]] && [[ " ${{*:2}} " == *" $unit "* ]]; then
        echo "systemctl $*" >> "$at/calls"
        echo activating > "$at/state-$unit"
        if [[ "$what" == "squatted: "* ]]; then echo 999 > "$at/listening"; fi
        exit 0
    fi
fi
if [ "$1" = stop ]; then for unit in "${{@:2}}"; do rm -f "$at/state-$unit"; done; fi
exec "{self.stubs}/systemctl" "$@"
''')

    STEP_5_FAILURES = ("fails: daemon-reload", "fails: enable SERVICE_UNIT BOT_UNIT RELEASE_PATH_UNIT",
                       "fails: restart SERVICE_UNIT", "falls over: SERVICE_UNIT", "squatted: SERVICE_UNIT", "answers: 500",
                       "fails: restart BOT_UNIT", "falls over: BOT_UNIT")

    def test_a_start_that_fails_puts_back_what_it_moved_aside(self) -> None:
        places = self.layout
        service, bot = places["SERVICE_UNIT"], places["BOT_UNIT"]
        repo, later = self.two_versions()
        machine = self.machine()
        opt = machine / places["OPT"].lstrip("/")
        asked_for, status_file = machine / places["REQUEST"].lstrip("/"), machine / places["RELEASE_STATUS"].lstrip("/")
        environment = machine / "the-bots-venv"
        shutil.copytree(self.environment, environment, symlinks=True)
        (site,) = environment.glob("lib/python*/site-packages")
        config, words = self.with_its_own_settings(machine, repo)
        words[words.index("--venv") + 1] = str(environment)
        done = self.install(machine, *words, plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        copy, mark = tree_of(opt / "venv"), (opt / "venv.print").read_text(encoding="utf-8")
        self.failing_systemctl(machine)
        self.lying_git(machine, "console/zcb_console/server.py", honest_times=5, repo="repo-two")
        answer = self.tmp / "answer"
        self.addCleanup(answer.unlink, missing_ok=True)
        asked_for.parent.mkdir()
        for number, how in enumerate(self.STEP_5_FAILURES):
            for name in ("RELEASE_PATH_UNIT", "SERVICE_UNIT", "BOT_UNIT"):
                how = how.replace(name, places[name])
            with self.subTest(how=how):
                (site / f"made_up_{number}-1.0.dist-info").mkdir()
                if how.startswith("answers: "):
                    answer.write_text(f"{how.split()[1]} {opt}/app/VERSION {later}\n", encoding="utf-8")
                else:
                    (machine / "fail").write_text(f"{how}\n{later}\n", encoding="utf-8")
                (machine / "git-asked").unlink(missing_ok=True)
                asked_for.write_text(json.dumps(request(commit=later, nonce=f"{number + 1:032x}")), encoding="utf-8")
                done = self.roots_own(machine, "release.sh", "--request")
                answer.unlink(missing_ok=True)
                (machine / "fail").unlink(missing_ok=True)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                said = as_the_service_takes_it(status_file)
                self.assertEqual((said["state"], said["went_back"], said["commit"]), ("failed", True, later),
                                 done.stdout + done.stderr)
                self.assertIn("Both units were stopped. Nothing starts again by itself", said["tail"])
                if how.startswith("squatted: "):
                    self.assertIn(f"another process holds port {self.server.server_address[1]}, so the "
                                  "console service can't listen there", said["tail"])
                for name in ("app", "venv"):
                    self.assertIn(f"The run stopped after the previous {opt}/{name} was moved aside for the new one. It was put back.", said["tail"])
                self.assertIn("The program is already this version.", done.stdout)
                self.assertIn(f"In an earlier run, the units didn't stay up with the virtual environment {environment} as it is now. So the copy in place is kept.", done.stdout)
                self.assertEqual((opt / "app" / "VERSION").read_text(encoding="utf-8").strip(), self.commit)
                self.assertEqual(tree_of(opt / "venv"), copy)
                self.assertEqual((opt / "venv.print").read_text(encoding="utf-8"), mark)
                self.assertEqual(sorted(path.name for path in opt.iterdir()),
                                 ["app", "empty-home", "install.args", "release.json", "venv", "venv.print"])
                self.assertEqual((machine / "git-asked").read_text(encoding="utf-8").strip(), "5")
                self.assertEqual(sorted(path.name for path in machine.glob("state-*")), [])
                for name in (service, bot):
                    self.assertTrue((machine / f"active-{name}").exists(), name)
        (machine / "home" / ".local" / "bin" / "git").unlink()
        done = self.roots_own(machine, "release.sh", "--version", later)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotEqual((opt / "venv.print").read_text(encoding="utf-8"), mark)
        self.assertEqual(sorted(path.name for path in opt.iterdir()),
                         ["app", "empty-home", "install.args", "release.json", "venv", "venv.print"])


    def ports_versions(self) -> tuple[Path, str, str]:
        repo = self.tmp / "repo-ports"
        if not repo.exists():
            self.fresh_machine()
            shutil.copytree(self.tmp / "repo-fresh", repo)
            before = self.server_before.server_address[1]
            kept = {name: self.version_files[name] for name in ("deploy/console/layout.sh", "deploy/console/install.sh")}
            places = kept["deploy/console/layout.sh"].decode("utf-8")
            for name, port in (("PHONE", before), ("BOT", 18491), ("REMOTE", before)):
                places, count = re.subn(rf"\b{name}_PORT=\$\{{ZCB_TEST_{name}_PORT:-\d+\}}", f"{name}_PORT={port}", places)
                assert count == 1, name
            script = kept["deploy/console/install.sh"].decode("utf-8")
            script, count = re.subn(r'for name, port in \(\("phone_port", phone\), \("bot_port", bot\)\):',
                                    "for name, port in ():", script)
            assert count == 1, "the program that writes the listeners' ports"
            script, count = re.subn(r'keyfile_names "\$BOT_PORT" \|\| die', "SITE_SAID=same || die", script)
            assert count == 1, "the step that writes the port into the Bot's keyfile"
            type(self).ports_before = committed(repo, {"deploy/console/layout.sh": places.encode("utf-8"),
                                                       "deploy/console/install.sh": script.encode("utf-8")})
            type(self).ports_now = committed(repo, kept)
        return repo, self.ports_before, self.ports_now

    def by_hand(self, machine: Path, now: tuple[int, int, int], before: tuple[int, int, int], *, bot: bool) -> None:
        places = self.layout
        lines = ports_back_by_hand(now, before, f"{machine}{places['INSTANCE']}/config.json", f"{machine}{places['ETC']}/keyfile")
        for line in lines if bot else lines[:1]:
            done = run(["bash", "-c", line.removeprefix("sudo ")])
            self.assertEqual(done.returncode, 0, done.stderr)

    def test_an_installation_with_the_ports_before_is_moved_and_goes_back(self) -> None:
        places = self.layout
        repo, before, now = self.ports_versions()
        old, new, bot_port = self.server_before.server_address[1], self.server.server_address[1], int(places["BOT_PORT"])
        service, bot = places["SERVICE_UNIT"], places["BOT_UNIT"]
        machine = self.machine(before)
        opt, var = machine / places["OPT"].lstrip("/"), machine / places["VAR"].lstrip("/")
        units = machine / places["UNIT_DIR"].lstrip("/")
        config, key = var / "service" / "config.json", var / "etc" / "keyfile"
        group = run(["id", "-gn"]).stdout.strip()

        def ports() -> tuple[int, int, str]:
            said = json.loads(config.read_text(encoding="utf-8"))
            return said["phone_port"], said["bot_port"], key.read_text(encoding="utf-8")

        def allowed() -> list[str]:
            return values(unit((units / service).read_text(encoding="utf-8"))["Service"], "SocketBindAllow")

        the_key = "[api]\nemail=console-bot@example.invalid\nkey=made-up-key-of-the-bot\nsite=http://127.0.0.1:%d\n"
        done = self.install(machine, repo="repo-ports")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(ports(), (old, 18491, the_key % 18491))
        self.assertEqual(allowed(), [f"ipv4:tcp:{old}", "ipv4:tcp:18491"])

        self.names(machine, now)
        done = self.install(machine, "--check", repo="repo-ports")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"  ok       the installed console has the ports of an earlier version ({old}, 18491). "
                      f"This run moves it to {new} and {bot_port}, ", done.stdout)
        self.assertIn(f"  ok       the console service is running on its old ports, and no other process holds ports {new} and {bot_port}\n",
                      done.stdout)
        self.assertEqual(ports(), (old, 18491, the_key % 18491))
        (machine / "taken").write_text(f"{bot_port}\n", encoding="utf-8")
        done = self.install(machine, repo="repo-ports")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"  PROBLEM  another process holds port {bot_port} beside the console service", done.stdout)
        (machine / "taken").unlink()
        self.assertEqual(ports(), (old, 18491, the_key % 18491))

        answer = self.tmp / "answer"
        self.addCleanup(answer.unlink, missing_ok=True)
        answer.write_text(f"500 {opt}/app/VERSION {now}\n", encoding="utf-8")
        done = self.roots_own(machine, "release.sh", "--version", now)
        answer.unlink()
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"The service's ports are now {new} and {bot_port} (they were {old}, 18491).", done.stdout)
        self.assertIn("the console service answers 500 to /c/me", done.stdout)
        self.assertIn(f"The run stopped after the previous {opt}/app was moved aside for the new one. It was put back.", done.stdout)
        self.assertIn(f"The run stopped after the ports were moved. The console has its old ports again ({old}, 18491).", done.stdout)
        self.assertIn(f"The console is stopped, and it will not start at boot either ({bot} {service}: disabled) until an installer has run. "
                      "Run the previous one: sudo console-admin install.", done.stdout)
        self.assertIn(f"Version {now[:12]} was not installed. Version {before[:12]} is in place again.", done.stdout)
        called = self.called(machine)
        self.assertLess(called.index(f"systemctl disable {bot} {service}"),
                        len(called) - 1 - called[::-1].index(f"systemctl enable {service} {bot} {places['RELEASE_PATH_UNIT']}"))
        self.assertIn("The program is already this version.", done.stdout)
        self.assertEqual(ports(), (old, 18491, the_key % 18491))
        self.assertEqual((key.stat().st_mode & 0o7777, self.owner(key)), (0o600, f"{ME}:{group}"))
        self.assertEqual(sorted(path.name for path in key.parent.iterdir()), ["bot.env", "keyfile"])
        self.assertEqual(sorted(path.name for path in config.parent.iterdir()), ["config.json"])
        self.assertEqual((opt / "app" / "VERSION").read_text(encoding="utf-8").strip(), before)
        self.assertEqual(allowed(), [f"ipv4:tcp:{old}", "ipv4:tcp:18491"])
        for name in (service, bot):
            self.assertTrue((machine / f"active-{name}").exists(), name)

        done = self.install(machine, repo="repo-ports")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"The service's ports are now {new} and {bot_port} (they were {old}, 18491).", done.stdout)
        self.assertIn(f"The Bot's keyfile now names the Bot's port {bot_port}", done.stdout)
        self.assertNotIn("made-up-key-of-the-bot", done.stdout + done.stderr)
        self.assertEqual(ports(), (new, bot_port, the_key % bot_port))
        self.assertEqual((key.stat().st_mode & 0o7777, self.owner(key)), (0o600, f"{ME}:{group}"))
        self.assertEqual(allowed(), [f"ipv4:tcp:{new}", f"ipv4:tcp:{bot_port}"])
        self.assertEqual(values(unit((units / bot).read_text(encoding="utf-8"))["Service"], "SocketBindDeny"),
                         [f"tcp:{new}", f"tcp:{bot_port}"])
        called = self.called(machine)
        asked = {line.rsplit(":", 1)[1] for line in called if line.startswith("ss ")}
        self.assertEqual(asked, {str(new), str(bot_port)})
        self.assertLess(called.index(f"systemctl stop {bot} {service}"), called.index(f"systemctl restart {service}"))
        done = self.install(machine, repo="repo-ports")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("ports are", done.stdout)
        self.assertNotIn("keyfile now names", done.stdout)
        self.assertEqual([line for line in self.called(machine) if re.match(r"systemctl (restart|start|stop) ", line)
                          and "firewall" not in line], [])

        self.by_hand(machine, (new, bot_port, 0), (old, 18491, 0), bot=True)
        self.assertEqual(ports(), (old, 18491, the_key % 18491))
        self.names(machine, before)
        done = self.install(machine, repo="repo-ports")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(allowed(), [f"ipv4:tcp:{old}", "ipv4:tcp:18491"])
        self.assertEqual(ports(), (old, 18491, the_key % 18491))

    def test_the_console_alone_with_the_ports_before_is_moved_and_goes_back(self) -> None:
        places = self.layout
        repo, before, now = self.ports_versions()
        old, new = self.server_before.server_address[1], self.server.server_address[1]
        service = places["SERVICE_UNIT"]
        machine = self.machine(before)
        opt, var = machine / places["OPT"].lstrip("/"), machine / places["VAR"].lstrip("/")
        config, unit_file = var / "service" / "config.json", machine / places["UNIT_DIR"].lstrip("/") / service

        self.own_stub(machine, "nft", 'echo "nft $*" >> "$ZCB_TEST_MACHINE/calls"\nexit 0\n')
        self.own_stub(machine, "runuser", f"""user="$2"
case "$*" in *socket.create_connection*) [ "$user" = daemon ]; exit $? ;; esac
exec "{self.root_stubs}/runuser" "$@"
""")
        loaded = "The firewall rules are loaded and tested. daemon and root can connect to the service's two ports. Other users can't."

        def alone(*more: str) -> subprocess.CompletedProcess:
            return self.alone(machine, "--nginx-user", "daemon", *more, repo="repo-ports")

        def ports() -> dict:
            return json.loads(config.read_text(encoding="utf-8"))

        def allowed() -> list[str]:
            return values(unit(unit_file.read_text(encoding="utf-8"))["Service"], "SocketBindAllow")

        def as_made(port: int) -> dict:
            return {"public_origin": f"https://{HOST}", "local_bot": False, "phone_port": port, "remote_bot_port": port,
                    "language": "en"}

        done = alone()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(loaded, done.stdout)
        self.assertEqual((ports(), allowed()), (as_made(old), [f"ipv4:tcp:{old}"] * 2))
        self.names(machine, now)
        done = alone("--check")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"the installed console has the ports of an earlier version ({old}, {old}). This run "
                      f"moves it to {new} and {new}, ", done.stdout)
        answer = self.tmp / "answer"
        self.addCleanup(answer.unlink, missing_ok=True)
        answer.write_text(f"500 {opt}/app/VERSION {now}\n", encoding="utf-8")
        admin = machine / places["ADMIN"].lstrip("/")
        admin.replace(machine / places["ADMIN_BEFORE"].lstrip("/"))
        done = alone()
        answer.unlink()
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"The console has its old ports again ({old}, {old}).", done.stderr)
        self.assertIn(f"The console is stopped, and it will not start at boot either ({service}: disabled) until an installer has run. "
                      "Run the previous one: sudo zcb-console-admin install.", done.stderr)
        self.assertFalse(admin.exists())
        self.assertEqual(ports(), as_made(old))
        self.assertEqual(allowed(), [f"ipv4:tcp:{new}"] * 2)
        about = [line for line in self.called(machine) if re.match(rf"systemctl (enable|disable|start|restart) .*{re.escape(service)}", line)]
        self.assertEqual(about[-1], f"systemctl disable {service}", about)
        self.assertFalse((machine / f"active-{service}").exists())
        self.names(machine, before)
        done = alone()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((ports(), allowed()), (as_made(old), [f"ipv4:tcp:{old}"] * 2))
        self.names(machine, now)
        done = alone()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"The service's ports are now {new} and {new} (they were {old}, {old}).", done.stdout)
        self.assertIn(f"The service now lets Bots on other machines in (port {new}).", done.stdout)
        self.assertIn(loaded, done.stdout)
        self.assertEqual((ports(), allowed()), (as_made(new), [f"ipv4:tcp:{new}"] * 2))
        called = self.called(machine)
        loads = [index for index, line in enumerate(called) if re.fullmatch(r"nft -f \S+/firewall\.nft", line)]
        self.assertEqual(len(loads), 2, called)
        started = called.index(f"systemctl restart {service}")
        self.assertTrue(loads[0] < started < loads[1], (loads, started))
        self.assertEqual(called[loads[1]], f"nft -f {opt}/firewall.nft")
        self.assertEqual(re.findall(r"tcp dport (\d+) ", code((opt / "firewall.nft").read_text(encoding="utf-8"))), [str(new)] * 2)
        self.assertEqual({line.rsplit(":", 1)[1] for line in called if line.startswith("ss ")}, {str(new)})
        self.nothing_of_a_bot(called)
        done = alone()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("ports are", done.stdout)
        self.by_hand(machine, (new, 0, new), (old, 0, old), bot=False)
        self.assertEqual(ports(), as_made(old))
        self.names(machine, before)
        done = alone()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((ports(), allowed()), (as_made(old), [f"ipv4:tcp:{old}"] * 2))

    def test_the_site_names_the_new_ports_before_the_service_leaves_the_old_ones(self) -> None:
        places = self.layout
        repo, before, now = self.ports_versions()
        old, new = self.server_before.server_address[1], self.server.server_address[1]
        service, bot = places["SERVICE_UNIT"], places["BOT_UNIT"]
        machine, words = self.fresh_machine()
        words[words.index("--repo") + 1] = str(repo)
        site = machine / places["NGINX_SITE"].lstrip("/")
        config = machine / places["INSTANCE"].lstrip("/") / "config.json"
        self.names(machine, before)
        done = self.install(machine, *words, plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"proxy_pass http://127.0.0.1:{old};", site.read_text(encoding="utf-8"))
        as_it_was = site.read_bytes()

        self.names(machine, now)
        done = self.install(machine, *words, "--no-site", plain=True)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("any account of this machine could listen there. Run this without --no-site", done.stdout)
        some = [word for word in words if word not in ("--workspace-root", str(machine / "work"))]
        done = self.install(machine, *some, "--site-only", plain=True)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"an earlier version ({old}, 18491), and --site-only would leave the service on "
                      "them. Run this once without --site-only", done.stdout)
        self.assertEqual((site.read_bytes(), json.loads(config.read_text(encoding="utf-8"))["phone_port"]), (as_it_was, old))

        certificate = machine / "etc" / "letsencrypt" / "live" / HOST / "fullchain.pem"
        certificate.rename(certificate.with_name("elsewhere.pem"))
        done = self.install(machine, *words, plain=True)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"  PROBLEM  this version uses other ports. The site is linked ({machine}{places['NGINX_LINK']}), but its "
                      f"certificate is gone ({certificate}). So the site can't be moved before the service", done.stdout)
        self.assertIn("Remove the link and reload nginx", done.stdout)
        self.assertEqual([line for line in self.called(machine) if re.match(r"systemctl (stop|restart|reload) |certbot ", line)], [])
        self.assertEqual((site.read_bytes(), json.loads(config.read_text(encoding="utf-8"))["phone_port"]), (as_it_was, old))
        certificate.with_name("elsewhere.pem").rename(certificate)

        self.own_stub(machine, "systemctl", f"""if [ "$1" = stop ] && [ ! -e "$ZCB_TEST_MACHINE/site-at-stop" ]; then
    cp "{site}" "$ZCB_TEST_MACHINE/site-at-stop"
fi
exec "{self.stubs}/systemctl" "$@"
""")
        self.own_stub(machine, "ss", f"""case "$*" in *" sport = :443")
    if [ -e "$ZCB_TEST_MACHINE/site-at-stop" ]; then echo 'LISTEN 0 511 0.0.0.0:443 0.0.0.0:* users:(("nginx",pid=77,fd=6))'; fi
    exit 0 ;;
esac
exec "{self.stubs}/ss" "$@"
""")
        done = self.install(machine, *words, plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("cannot be read", done.stdout + done.stderr)
        self.assertIn(f"The ports move from {old}, 18491 to {new} and {places['BOT_PORT']}. The nginx site goes first", done.stdout)
        self.assertIn("The site is already the one of this version.", done.stdout)
        at_stop = (machine / "site-at-stop").read_text(encoding="utf-8")
        self.assertIn(f"proxy_pass http://127.0.0.1:{new};", at_stop)
        self.assertNotIn(f":{old};", at_stop)
        self.assertEqual(site.read_text(encoding="utf-8"), at_stop)
        called = self.called(machine)
        self.assertLess(called.index("systemctl reload nginx"), called.index(f"systemctl stop {bot} {service}"))
        self.assertEqual(len([line for line in called if line == "systemctl reload nginx"]), 1)

    def test_the_first_site_and_whether_the_other_sites_use_http2(self) -> None:
        places = self.layout
        machine, words = self.fresh_machine()
        self.own_stub(machine, "nginx", 'echo "nginx $*" >> "$ZCB_TEST_MACHINE/calls"\n'
                                         'if [ "$*" = -T ]; then cat "$ZCB_TEST_MACHINE/nginx-T"; fi\n')
        without = ("# configuration file /etc/nginx/sites-enabled/made-up:\nserver {\n    listen 80;\n    listen 443 ssl;\n"
                   "    listen [::]:443 ssl;   # http2 is not on here\n    # listen 443 ssl http2;\n}\n"
                   "server { listen 203.0.113.7:8443 ssl http2; }\n")
        with_it = "server {\n    listen 443 ssl http2;\n    listen [::]:443 ssl http2;\n}\n"
        give = "Give --no-http2"
        leave = "so --no-http2 would do nothing. Leave it out"
        unclear = "NOTE     nginx's other sites on port 443 don't all do the same about HTTP/2. "
        goes_by = {(): "This run goes by what you gave (no --no-http2, so this site's lines have http2)",
                   ("--no-http2",): "This run goes by what you gave (--no-http2, so this site's lines are without http2)"}
        four = {
            "v4 http2, v6 none": ("server {\n    listen 443 ssl http2;\n    listen [::]:443 ssl;\n}\n",
                                  "Listen lines for the port: 2. With http2: 1. Without ssl: 0. `http2 on;` in the whole configuration: 0."),
            "http2 on, port 8443": ("server {\n    listen 443 ssl;\n}\nserver {\n    listen 8443 ssl;\n    http2 on;\n}\n",
                                    "Listen lines for the port: 1. With http2: 0. Without ssl: 0. `http2 on;` in the whole configuration: 1."),
            "stream on 443 only": ("stream {\n    server {\n        listen 203.0.113.7:443;\n        proxy_pass 127.0.0.1:8443;\n    }\n}\n",
                                   "Listen lines for the port: 1. With http2: 0. Without ssl: 1. `http2 on;` in the whole configuration: 0."),
        }
        over_two_lines = "server {\n    listen 443 ssl\n        http2;\n}\n"
        cases = [
            (without, [], give, "the other sites on port 443 don't use HTTP/2 (listen lines: 2, none with http2)"),
            (without, ["--no-http2"], None, "ok       the other sites on port 443 don't use HTTP/2, and neither will this one"),
            (without + with_it, [], None, unclear + "Listen lines for the port: 4. With http2: 2. Without ssl: 0. `http2 on;` in the whole configuration: 0."),
            (with_it, [], None, "ok       the other sites on port 443 use HTTP/2, as this one will"),
            (with_it, ["--no-http2"], leave, "the other sites on port 443 use HTTP/2 (listen lines: 2, all with http2)"),
            (over_two_lines, [], None, "ok       the other sites on port 443 use HTTP/2, as this one will"),
            (over_two_lines, ["--no-http2"], leave, "the other sites on port 443 use HTTP/2 (listen lines: 1, all with http2)"),
            ("server {\n    listen 80;\n}\n", [], None, None),
            ("server {\n    listen 80;\n}\n", ["--no-http2"], None, None)]
        for said, numbers in four.values():
            cases += [(said, [], None, unclear + numbers), (said, ["--no-http2"], None, unclear + numbers)]
        for said, word, problem, line in cases:
            with self.subTest(said=said[-60:], word=word):
                (machine / "nginx-T").write_text(said, encoding="utf-8")
                done = self.install(machine, *words, *word, "--check", plain=True)
                self.assertEqual(done.returncode, 1 if problem else 0, done.stdout + done.stderr)
                if problem:
                    (found,) = [text for text in done.stdout.splitlines() if text.startswith("  PROBLEM  ")]
                    self.assertIn(line, found)
                    self.assertTrue(found.endswith(problem), found)
                elif line:
                    self.assertIn(line, done.stdout)
                    if line.startswith(unclear):
                        self.assertIn(goes_by[tuple(word)], done.stdout)
                        self.assertNotIn("PROBLEM", done.stdout)
                else:
                    self.assertNotIn("HTTP/2", done.stdout)
                self.assertEqual([text for text in self.called(machine) if text.startswith("nginx ")], ["nginx -T"] * 2)
        (machine / "nginx-T").write_text(without, encoding="utf-8")
        done = self.install(machine, *words, plain=True)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("Stopped: problems found: 1 (see above). Put them right, then run this again. Nothing was changed.", done.stderr)
        self.assertFalse((machine / places["OPT"].lstrip("/")).exists() and any((machine / places["OPT"].lstrip("/")).iterdir()))
        done = self.install(machine, *words, "--no-http2", plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"All set: https://{HOST}\n", done.stdout)
        done = self.install(machine, *words, "--no-http2", "--check", plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("the other sites", done.stdout)
        self.assertEqual([text for text in self.called(machine) if text.startswith("nginx ")], ["nginx -T"])

    def test_a_machine_that_lets_every_account_listen_on_the_ports_is_told(self) -> None:
        machine = self.machine()
        port, bot_port = self.server.server_address[1], self.layout["BOT_PORT"]
        setting = machine / "unprivileged-port-start"
        setting.write_text("65536\n", encoding="utf-8")
        done = self.install(machine, "--check")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"  ok       only root and the service's unit can listen on ports {port} and {bot_port} (other accounts can listen only from port 65536 up)", done.stdout)
        self.assertNotIn("NOTE", done.stdout)
        setting.write_text(f"{port}\n", encoding="utf-8")
        done = self.install(machine, "--check")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        (told,) = [line for line in done.stdout.splitlines() if line.startswith("  NOTE     ")]
        self.assertIn(f"this machine lets every account listen on the ports from {port} up (net.ipv4.ip_unprivileged_port_start; "
                      f"the kernel's own setting is 1024). That includes these ports of the service: {port}. Whenever the service isn't listening there ",
                      told)
        self.assertIn("people's session cookies, the digits of a login and a Bot's key", told)
        self.assertIn("Notes: 1 (see above). They don't stop a run, but read them first.", done.stdout)
        setting.write_text("0\n", encoding="utf-8")
        done = self.install(machine)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"\nNote: this machine lets every account listen on the ports from 0 up", done.stdout)
        self.assertIn(f"That includes these ports of the service: {port}, {bot_port}. ", done.stdout)
        self.assertIn("Both units are running.", done.stdout)

    def test_the_way_in_for_bots_elsewhere_is_set_recorded_and_taken_away(self) -> None:
        places = self.layout
        machine = self.machine()
        port = str(self.server.server_address[1])
        config = machine / places["INSTANCE"].lstrip("/") / "config.json"
        listeners = {"public_origin": f"https://{HOST}", "phone_port": int(port), "bot_port": int(places["BOT_PORT"]),
                     "language": "en"}
        record = machine / places["INSTALL_ARGS"].lstrip("/")
        unit = machine / places["UNIT_DIR"].lstrip("/") / places["SERVICE_UNIT"]
        bot_unit = machine / places["UNIT_DIR"].lstrip("/") / places["BOT_UNIT"]

        def install(*more: str) -> subprocess.CompletedProcess:
            (machine / "calls").unlink(missing_ok=True)
            return run(["bash", str(machine / "installer" / "install.sh"), "--host", HOST, "--no-site", "--bot-user", ME,
                        "--repo", str(self.tmp / "repo"), "--venv", str(self.environment), "--bot-config",
                        str(self.config), *more],
                       env={**self.env, "ZCB_TEST_MACHINE": str(machine), "ZCB_TEST_PHONE_PORT": port,
                            "ZCB_TEST_REMOTE_PORT": port})

        done = install("--machines", "--check")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"with the port for Bots on other machines in the instance's config.json (remote_bot_port {port})", done.stdout)
        self.assertIn("ok       --machines: Bots on other machines come in through", done.stdout)
        self.assertFalse(config.exists(), "a check changes nothing")
        done = install("--machines")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"The service now lets Bots on other machines in (port {port}).", done.stdout)
        self.assertEqual(json.loads(config.read_text(encoding="utf-8")),
                         {**listeners, "remote_bot_port": int(port)})
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)
        self.assertEqual(code(unit.read_text(encoding="utf-8")).count(f"SocketBindAllow=ipv4:tcp:{port}\n"), 2,
                         "the phone listener's and the way in's: one port in the tests")
        self.assertIn(f"SocketBindDeny=tcp:{port}\n", bot_unit.read_text(encoding="utf-8"))
        self.assertEqual(record.read_bytes().split(b"\0")[-2], b"--machines")
        def site_only(*more: str) -> subprocess.CompletedProcess:
            return run(["bash", str(machine / "installer" / "install.sh"), "--host", HOST, "--site-only", "--check",
                        "--bot-user", ME, "--repo", str(self.tmp / "repo"), *more],
                       env={**self.env, "ZCB_TEST_MACHINE": str(machine), "ZCB_TEST_PHONE_PORT": port,
                            "ZCB_TEST_REMOTE_PORT": port})
        self.assertIn("PROBLEM  the service lets Bots on other machines in, and this site would "
                      "shut them out. Give --machines", site_only().stdout)
        self.assertNotIn("Bots on other machines in", site_only("--machines").stdout)
        done = install("--machines")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("lets Bots on other machines in", done.stdout)
        done = install()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("The service no longer lets Bots on other machines in", done.stdout)
        self.assertEqual(json.loads(config.read_text(encoding="utf-8")), listeners)
        self.assertEqual(code(unit.read_text(encoding="utf-8")).count(f"SocketBindAllow=ipv4:tcp:{port}\n"), 1)
        self.assertNotIn(b"--machines", record.read_bytes())
        done = install()
        self.assertNotIn("Bots on other machines", done.stdout)
        self.assertIn("PROBLEM  you gave --machines with --site-only, but the service has no port for Bots on other machines yet", site_only("--machines").stdout)


    def alone(self, machine: Path, *more: str, script: Path | None = None, repo: str = "repo",
              plain: bool = False) -> subprocess.CompletedProcess:
        (machine / "calls").unlink(missing_ok=True)
        port = str(self.server.server_address[1])
        words = [] if plain else ["--host", HOST, "--no-bot", "--no-site", "--repo", str(self.tmp / repo)]
        return run(["bash", str(script or machine / "installer" / "install.sh"), *words, *more],
                   env={**self.env, "ZCB_TEST_MACHINE": str(machine), "ZCB_TEST_PHONE_PORT": port,
                        "ZCB_TEST_REMOTE_PORT": port})

    def nothing_of_a_bot(self, called: list[str]) -> None:
        places = self.layout
        for word in (places["BOT_UNIT"], self.existing, places["RELEASE_PATH_UNIT"], places["RELEASE_UNIT"],
                     places["ETC"], places["BOT_DIR"], f":{places['BOT_PORT']}", "keyfile", "coding_wand", "venv",
                     "config.env", "tar "):
            self.assertEqual([line for line in called if word in line], [], word)

    def test_the_console_alone_from_nothing_to_its_removal(self) -> None:
        places = self.layout
        repo, later = self.two_versions()
        machine = self.machine()
        opt, var = machine / places["OPT"].lstrip("/"), machine / places["VAR"].lstrip("/")
        units, admin = machine / places["UNIT_DIR"].lstrip("/"), machine / places["ADMIN"].lstrip("/")
        config, record = var / "service" / "config.json", machine / places["INSTALL_ARGS"].lstrip("/")
        service, port = places["SERVICE_UNIT"], self.server.server_address[1]
        done = self.alone(machine, "--check", repo="repo-two")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse(opt.exists() or var.exists(), "a check changes nothing")
        done = self.alone(machine, "--language", "zh", repo="repo-two")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("The unit is running.", done.stdout)
        self.assertIn(f"The service now lets Bots on other machines in (port {port}).", done.stdout)
        self.assertIn(f"sudo bash {machine}/checkout/deploy/console/install.sh --host {HOST} --no-bot --site-only", done.stdout)
        steps = [done.stdout.index(f"sudo console-admin {word}") for word in ("add-machine", "add-person", "link")]
        self.assertEqual(steps, sorted(steps))
        self.assertIn("add-person --login LOGIN --role owner --machine MACHINE --root DIR", done.stdout)
        self.assertNotIn("The console's Bot", done.stdout + done.stderr)
        built = tree_of(opt / "app")
        self.assertEqual({name: content for name, (kind, content) in built.items() if kind.startswith("file")},
                         {**{name: content for name, content in self.version_files.items() if not name.startswith(("src/", "tools/"))},
                          "VERSION": f"{self.commit}\n".encode()})
        self.assertEqual(sorted(path.name for path in opt.iterdir()), ["app", "empty-home", "install.args"])
        self.assertEqual(sorted(path.name for path in var.iterdir()), ["service"])
        self.assertEqual([path.name for path in config.parent.iterdir()], ["config.json"])
        self.assertEqual(json.loads(config.read_text(encoding="utf-8")),
                         {"public_origin": f"https://{HOST}", "local_bot": False, "phone_port": port, "remote_bot_port": port,
                          "language": "zh"})
        self.assertEqual([path.name for path in units.iterdir()], [service])
        self.assertEqual(admin.read_bytes(), (HERE / "console-admin").read_bytes())
        called = self.called(machine)
        (init,) = [line for line in called if " -m zcb_console init " in line]
        self.assertTrue(init.endswith(f" --phone-port {port} --no-local-bot --language zh"), init)
        self.assertIn(f"systemctl enable {service}", called)
        self.assertIn(f"systemctl restart {service}", called)
        self.nothing_of_a_bot(called)
        asked_of_git = [line for line in called if " cat-file --batch" in line]
        self.assertEqual(len(asked_of_git), 3)
        for line in asked_of_git:
            self.assertTrue(line.startswith(f"runuser {ME}: env -i HOME={machine}/home USER={ME} LOGNAME={ME} "), line)
            self.assertNotIn("safe.directory", line)
        words = ["--no-bot", "--host", HOST, "--repo", str(repo), "--language", "zh"]
        self.assertEqual(record.read_bytes().decode().split("\0")[:-1], words)

        before = {path: path.stat().st_ino for path in (opt / "app", config, admin, units / service)}
        done = self.alone(machine, "--language", "zh", repo="repo-two")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("The program is already this version.", done.stdout)
        self.assertEqual({path: path.stat().st_ino for path in before}, before)
        self.assertEqual([line for line in self.called(machine)
                          if re.match(r"systemctl (restart|start|stop) |useradd |chown ", line)], [])

        shutil.rmtree(machine / "checkout")
        release = opt / "app" / "deploy" / "console" / "release.sh"
        done = self.alone(machine, "--version", later, "--hide", "/srv/made-up-hidden", script=release, plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((opt / "app" / "VERSION").read_text(encoding="utf-8").strip(), later)
        self.assertIn(f"Version {later[:12]} is installed.", done.stdout)
        self.assertEqual(record.read_bytes().decode().split("\0")[:-1],
                         ["--no-bot", "--host", HOST, "--repo", str(repo), "--hide", "/srv/made-up-hidden", "--language", "zh"])
        self.assertIn("\nInaccessiblePaths=-/srv/made-up-hidden\n", (units / service).read_text(encoding="utf-8"))
        called = self.called(machine)
        self.assertIn(f"systemctl stop {service}", called)
        self.assertIn(f"systemctl restart {service}", called)
        self.nothing_of_a_bot(called)
        self.assertEqual([path.name for path in units.iterdir()], [service])

        for more, refused in ((["--bot-user", ME], True), (["--no-bot"], False)):
            done = self.alone(machine, "--host", HOST, "--site-only", "--check", "--repo", str(repo), *more,
                              script=opt / "app" / "deploy" / "console" / "install.sh", plain=True)
            self.assertEqual("was made without a Bot" in done.stdout, refused, done.stdout + done.stderr)
            self.assertNotIn("Give --machines", done.stdout)

        done = self.alone(machine, script=opt / "app" / "deploy" / "console" / "uninstall.sh", plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"Removed. Still there: {var} (chats, uploads, logins) and the user", done.stdout)
        self.assertNotRegex(done.stdout + done.stderr, r"Antigravity|Bot")
        self.assertFalse(opt.exists() or admin.exists() or os.path.lexists(admin.with_name("zcb-console-admin")))
        self.assertEqual(list(units.iterdir()), [])
        self.assertTrue(config.exists())

    def test_an_installation_is_not_turned_from_one_kind_into_the_other(self) -> None:
        one, other = self.machine(), self.machine()
        for machine, first, then, said in (
                (one, self.install, self.alone, "has a Bot of its own beside it, and you can't turn one kind of "
                                                "installation into the other. Run this without --no-bot"),
                (other, self.alone, self.install, "was made without a Bot, and you can't turn one kind of installation "
                                                  "into the other. Run this with --no-bot")):
            with self.subTest(said=said):
                done = first(machine)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                places = [machine / name for name in ("opt", "var", "etc", "usr")]
                before = [tree_of(place) for place in places]
                done = then(machine)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(f"PROBLEM  the console installed here {said}\n", done.stdout)
                self.assertEqual(done.stdout.count("PROBLEM"), 1, done.stdout)
                self.assertIn("Stopped: problems found: 1 (see above). Put them right, then run this again. Nothing was changed.", done.stderr)
                self.assertEqual([tree_of(place) for place in places], before)
                self.assertEqual([line for line in self.called(machine)
                                  if re.match(r"systemctl (restart|start|stop|enable|daemon-reload)", line)], [])

    def test_the_console_alone_beside_a_container_of_it(self) -> None:
        machine = self.machine()
        there = machine / self.layout["VAR"].lstrip("/")
        there.mkdir(parents=True)
        (there / "compose.yaml").write_text("# made up\n", encoding="utf-8")
        done = self.alone(machine)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"PROBLEM  a console in a container is set up here ({there}/compose.yaml;", done.stdout)
        self.assertEqual([path.name for path in there.iterdir()], ["compose.yaml"])

    def test_the_console_alone_from_a_repository_of_roots(self) -> None:
        machine = self.machine()
        self.own_stub(machine, "stat", f"""if [ "$1 $2 $3" = "-c %U --" ] && [ -e "$4" ]; then
    if [ "$4" = "$(cat "$ZCB_TEST_MACHINE/not-roots" 2>/dev/null)" ]; then echo {ME}; else echo root; fi; exit 0
fi
exec "{self.root_stubs}/stat" "$@"
""")
        done = self.alone(machine)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        asked_of_git = [line for line in self.called(machine) if " cat-file --batch" in line]
        self.assertEqual(len(asked_of_git), 3)
        for line in asked_of_git:
            self.assertTrue(line.startswith("runuser nobody: env -i HOME=/nonexistent USER=nobody LOGNAME=nobody "), line)
            self.assertIn(f" GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0={self.tmp / 'repo'} ", line)
        for not_roots, repo in ((str(self.tmp / "repo" / ".git"), "repo"), ("", "made-up-venv")):
            (machine / "not-roots").write_text(not_roots, encoding="utf-8")
            done = self.alone(machine, repo=repo)
            self.assertEqual((done.returncode, self.called(machine)), (1, []))
            self.assertIn(f"Stopped: {self.tmp / repo} (--repo) belongs to root, but there's no .git in it that belongs to root. Nothing was changed.", done.stderr)
        done = self.alone(machine, repo="made-up-nowhere")
        self.assertEqual((done.returncode, self.called(machine)), (1, []))
        self.assertIn(f"Stopped: there's no repository {self.tmp / 'made-up-nowhere'} (--repo). Nothing was changed.", done.stderr)

    def test_a_site_that_is_opened_without_the_rules_says_so_last(self) -> None:
        places, port = self.layout, self.server.server_address[1]
        for kind, ports in (("with a Bot", f"{port}"), ("alone", f"{port} and {port}")):
            with self.subTest(kind=kind):
                machine, words = self.fresh_machine()
                if kind == "alone":
                    words = ["--host", HOST, "--no-bot", "--repo", str(self.tmp / "repo-fresh")]
                some = [word for word in words if word not in ("--workspace-root", str(machine / "work"))]
                api = 404 if kind == "with a Bot" else 401
                self.own_stub(machine, "curl", f'case "${{@: -1}}" in */c/me) printf 401 ;; *) printf {api} ;; esac\n')
                self.own_stub(machine, "nft", """rules="$ZCB_TEST_MACHINE/rules"
case "$1" in
    delete) rm -f "$rules" ;;
    list) [ -e "$rules" ] && cat "$rules" ;;
    -f) cp "$2" "$rules" ;;
esac
""")
                self.own_stub(machine, "runuser", f"""user="$2"
case "$*" in *socket.create_connection*)
    if [ "${{@: -1}}" = {places['BOT_PORT']} ]; then [ "$user" = {ME} ]; else [ "$user" = daemon ]; fi; exit $? ;;
esac
exec "{self.root_stubs}/runuser" "$@"
""")
                nginx = machine / "own-stubs" / "nginx"
                nginx.rename(machine / "nginx-later")
                done = self.alone(machine, *words, "--no-site", plain=True)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertNotIn("NOT CONFINED", done.stdout, "nothing is open yet")
                (machine / "nginx-later").rename(nginx)
                own = machine / places["OPT"].lstrip("/") / "app" / "deploy" / "console"
                done = self.alone(machine, *some, "--site-only", script=own / "install.sh", plain=True)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f"All set: https://{HOST}\n", done.stdout)
                last = done.stdout[done.stdout.index("\n\nNOT CONFINED: "):]
                self.assertIn(f"nothing limits port {ports} to nginx and root", last)
                self.assertIn("\n  sudo console-admin install\n", last)
                self.assertRegex(last, r" and --nginx-user USER, without --site-only:\n  sudo bash \S+/deploy/console/install\.sh "
                                       rf"--host {re.escape(HOST)} [^\n]*\n\Z")
                nginx.write_text('#!/bin/bash\n[ "$*" != -T ] || echo "user daemon;"\n', encoding="utf-8")
                done = self.alone(machine, script=own / "release.sh", plain=True)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn("The firewall rules are loaded and tested", done.stdout)
                self.assertNotIn("NOT CONFINED", done.stdout)
                self.assertNotIn("NOT CONFINED", self.alone(machine, *some, "--site-only", script=own / "install.sh", plain=True).stdout)

    def test_a_repository_that_belongs_to_nobody_of_this_machine(self) -> None:
        machine = self.machine()
        self.own_stub(machine, "stat", f"""if [ "$1 $2 $3" = "-c %U --" ]; then echo UNKNOWN; exit 0; fi
exec "{self.root_stubs}/stat" "$@"
""")
        done = self.alone(machine)
        self.assertEqual((done.returncode, self.called(machine)), (1, []))
        said = f"the repository {self.tmp / 'repo'} (--repo) doesn't belong to a user of this machine. Give it to one (chown -R), or clone it as yourself"
        self.assertIn(f"Stopped: {said}. Nothing was changed.", done.stderr)
        self.assertNotIn("--bot-user", done.stderr)
        self.own_stub(machine, "id", 'exec /usr/bin/id "$@"\n')
        done = self.alone(machine, "--check")
        self.assertIn(f"PROBLEM  {said}\n", done.stdout, done.stderr)

    def test_a_repository_cannot_have_a_program_run_as_somebody_else(self) -> None:
        machine = self.machine()
        place, ran = machine / "place", machine / "ran-a-program"
        (place / "somebody-elses").mkdir(parents=True)
        git(place, "init", "-q")
        program = machine / "program"
        program.write_text(f'#!/bin/sh\necho "$0" >> "{ran}"\n', encoding="utf-8")
        program.chmod(0o755)
        with (place / ".git" / "config").open("a", encoding="utf-8") as config:
            config.write(f"[extensions]\n\tpartialClone = o\n[remote \"o\"]\n\tpromisor = true\n\turl = ext::{program}\n"
                         "[protocol \"ext\"]\n\tallow = always\n")
        plain = subprocess.run(["git", "-C", str(place / "somebody-elses"), "cat-file", "--batch"], env=GIT_ENV, timeout=60,
                               input=f"{self.commit}\n".encode(), capture_output=True, check=False)
        self.assertTrue(ran.exists(), plain.stderr)
        ran.unlink()
        (machine / "console").symlink_to(place / "somebody-elses")
        for repo in (machine / "console", place):
            with self.subTest(repo=repo.name):
                done = self.alone(machine, "--host", HOST, "--no-bot", "--no-site", "--repo", str(repo), plain=True)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertRegex(done.stderr, r"Stopped: the installer of the version \w{12} can't be taken from the repository " + re.escape(f"{repo.resolve()}: "))
                self.assertTrue([line for line in self.called(machine) if " cat-file --batch" in line], "git was asked")
                self.assertFalse(ran.exists())
                done = run(["bash", str(self.installer / "install.sh"), "--host", HOST, "--no-bot", "--no-site", "--check",
                            "--repo", str(repo)], env=self.env)
                self.assertRegex(done.stdout, r"PROBLEM  the version \w{12} can't be taken from the repository " + re.escape(f"{repo.resolve()} (--repo): "))
                self.assertFalse(ran.exists())

    def test_the_console_alone_that_does_not_come_up_goes_back(self) -> None:
        service = self.layout["SERVICE_UNIT"]
        repo, later = self.two_versions()
        machine = self.machine()
        opt = machine / self.layout["OPT"].lstrip("/")
        self.failing_systemctl(machine)
        done = self.alone(machine, repo="repo-two")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        for failure in (f"falls over: {service}", f"squatted: {service}", f"fails: enable {service}"):
            with self.subTest(failure=failure):
                (machine / "fail").write_text(f"{failure}\n{later}\n", encoding="utf-8")
                done = self.alone(machine, "--version", later, script=opt / "app" / "deploy" / "console" / "release.sh", plain=True)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("The unit was stopped. Nothing starts again by itself, and the ports are free.\n", done.stdout)
                self.assertIn(f"Version {later[:12]} was not installed. Version {self.commit[:12]} is in place again.", done.stdout)
                self.assertEqual((opt / "app" / "VERSION").read_text(encoding="utf-8").strip(), self.commit)
                self.assertTrue((machine / f"active-{service}").exists())
                self.assertEqual(sorted(path.name for path in opt.iterdir()), ["app", "empty-home", "install.args", "release.json"])
                self.nothing_of_a_bot(self.called(machine))

    def test_the_site_without_http2_is_recorded_and_stays_so(self) -> None:
        places = self.layout
        for kind in ("with a Bot", "alone"):
            with self.subTest(kind=kind):
                machine, words = self.fresh_machine()
                self.own_stub(machine, "curl", "printf 401\n")
                if kind == "alone":
                    words = ["--host", HOST, "--no-bot", "--repo", str(self.tmp / "repo-fresh")]
                opt = machine / places["OPT"].lstrip("/")
                site = machine / places["NGINX_SITE"].lstrip("/")
                own = opt / "app" / "deploy" / "console"

                def listens() -> list[str]:
                    return re.findall(r"(?m)^\s*listen (.+);$", site.read_text(encoding="utf-8"))

                def run_it(*more: str, script: Path | None = None) -> subprocess.CompletedProcess:
                    return self.alone(machine, *more, script=script, plain=True)

                done = run_it(*words, "--no-http2", "--no-site")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(" --no-http2 --site-only", done.stdout)
                recorded = (opt / "install.args").read_bytes().split(b"\0")[:-1]
                self.assertEqual(recorded[-1], b"--no-http2")
                some = [word for word in words if kind == "alone" or word not in ("--workspace-root", str(machine / "work"))]
                done = run_it(*some, "--site-only", script=own / "install.sh")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("PROBLEM  the installation was made with --no-http2, and this run would switch HTTP/2 on", done.stdout)
                self.assertFalse(site.exists())
                done = run_it(*some, "--site-only", "--no-http2", script=own / "install.sh")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(listens(), ["443 ssl", "[::]:443 ssl", "80", "[::]:80"])
                site.write_text("made up: changed by hand\n", encoding="utf-8")
                done = run_it(script=own / "release.sh")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(listens(), ["443 ssl", "[::]:443 ssl", "80", "[::]:80"])
                self.assertEqual((opt / "install.args").read_bytes().split(b"\0")[:-1], recorded)
                done = run_it(*words)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(listens()[:2], ["443 ssl http2", "[::]:443 ssl http2"])
                self.assertIn("PROBLEM  you gave --no-http2 with --site-only, but the installation was made without --no-http2",
                              run_it(*some, "--site-only", "--no-http2", script=own / "install.sh").stdout)

    def test_who_may_connect_to_the_ports_of_the_console_alone(self) -> None:
        places = self.layout
        port = self.server.server_address[1]
        machine = self.machine()
        self.own_stub(machine, "nft", 'echo "nft $*" >> "$ZCB_TEST_MACHINE/calls"\nexit 0\n')
        self.own_stub(machine, "runuser", f"""user="$2"
case "$*" in
    *socket.create_connection*)
        echo "connect $user ${{@: -1}}" >> "$ZCB_TEST_MACHINE/calls"
        [ "$user" = daemon ] || [ -e "$ZCB_TEST_MACHINE/phone-open" ]; exit $? ;;
esac
exec "{self.root_stubs}/runuser" "$@"
""")
        rule_file, unit_file = machine / places["OPT"].lstrip("/") / "firewall.nft", \
            machine / places["UNIT_DIR"].lstrip("/") / places["FIREWALL_UNIT"]
        done = self.alone(machine, "--nginx-user", "daemon")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("The firewall rules are loaded and tested. daemon and root can connect to the service's two ports. "
                      "Other users can't.", done.stdout)
        called = self.called(machine)
        self.assertEqual([line for line in called if line.startswith("connect ")],
                         [f"connect {user} {port}" for user in ("daemon", self.service_user, "nobody")] * 2)
        self.assertIn(f"nft -c -f {rule_file}", called)
        rejects = [line for line in code(rule_file.read_text(encoding="utf-8")).splitlines() if "reject" in line]
        self.assertEqual(len(rejects), 2)
        self.assertTrue(unit_file.exists())
        self.nothing_of_a_bot(called)
        (machine / "phone-open").write_text("", encoding="utf-8")
        done = self.alone(machine, "--nginx-user", "daemon")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Everything else is installed and running, but every local user can connect to the service's two ports.",
                      done.stdout)
        self.assertFalse(rule_file.exists() or unit_file.exists())
        (machine / "phone-open").unlink()
        self.assertEqual(self.alone(machine, "--nginx-user", "daemon").returncode, 0)
        self.assertTrue(rule_file.exists())
        done = self.alone(machine)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("No firewall rule was made, because it isn't known who nginx's workers run as (name the user: --nginx-user USER). "
                      "So every local user can connect to the service's two ports.", done.stdout)
        self.assertFalse(rule_file.exists() or unit_file.exists())
        self.assertEqual([line for line in self.called(machine) if line.startswith("nft ")],
                         [f"nft delete table inet {places['NFT_TABLE']}"])

    def test_the_console_alone_to_its_site(self) -> None:
        places = self.layout
        machine, _ = self.fresh_machine()
        self.own_stub(machine, "curl", "printf 401\n")
        done = self.alone(machine, "--host", HOST, "--no-bot", "--repo", str(self.tmp / "repo-fresh"), plain=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("the API for Bots on other machines answers 401 without a key, as they should.", done.stdout)
        self.assertIn(f"All set: https://{HOST}", done.stdout)
        site = (machine / places["NGINX_SITE"].lstrip("/")).read_text(encoding="utf-8")
        self.assertIn("location /api/v1/ {", site)
        self.assertEqual(re.findall(r"(?m)^\s*listen (.+);$", site), ["443 ssl http2", "[::]:443 ssl http2", "80", "[::]:80"])
        self.assertTrue((machine / places["VAR"].lstrip("/") / "acme").is_dir())
        self.nothing_of_a_bot(self.called(machine))


class NoBot(Fixture):

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.beside = cls.tmp / "rendered-machines"
        cls.render(cls.beside, "--machines", "--nginx-user", "daemon")
        cls.alone = cls.tmp / "rendered-alone"
        cls.rendering_alone = cls.rendered_alone(cls.alone, "--nginx-user", "daemon")

    @classmethod
    def rendered_alone(cls, out: Path, *more: str) -> subprocess.CompletedProcess:
        done = run(["bash", str(HERE / "install.sh"), "--host", HOST, "--no-bot", "--render", str(out),
                    "--acme-webroot", layout()["ACME_WEBROOT"], *more], env=cls.env)
        assert done.returncode == 0, done.stderr
        return done

    def both(self, name: str) -> tuple[str, str]:
        return (self.alone / name).read_text(encoding="utf-8"), (self.beside / name).read_text(encoding="utf-8")

    def test_the_files(self) -> None:
        names = ["firewall.nft", "nginx-site.conf", "coding-wand-console-firewall.service", "coding-wand-console.service"]
        self.assertEqual(sorted(path.name for path in self.alone.iterdir()), sorted(names))
        for name in names:
            self.assertIn(name, self.rendering_alone.stdout)
            self.assertNotRegex((self.alone / name).read_text(encoding="utf-8"), r"@[A-Z0-9_]+@", name)
        self.rendered_alone(self.tmp / "rendered-alone-machines", "--nginx-user", "daemon", "--machines")
        self.assertEqual(tree_of(self.tmp / "rendered-alone-machines"), tree_of(self.alone))

    def test_the_service_unit_is_the_same_but_for_what_a_bot_brings(self) -> None:
        alone, beside = (unit(text) for text in self.both("coding-wand-console.service"))
        places = self.layout
        self.assertEqual((alone["Unit"], alone["Install"]), (beside["Unit"], beside["Install"]))
        gone = [line for line in beside["Service"] if line not in alone["Service"]]
        self.assertEqual(gone, [("InaccessiblePaths", "-/srv/made-up-work -/srv/made-up-notes"),
                                ("InaccessiblePaths", f"-{places['ETC']} -{places['BOT_DIR']}"),
                                ("SocketBindAllow", f"ipv4:tcp:{places['BOT_PORT']}")])
        self.assertEqual([line for line in alone["Service"] if line not in beside["Service"]], [])
        self.assertEqual(values(alone["Service"], "SocketBindAllow"),
                         [f"ipv4:tcp:{places['PHONE_PORT']}", f"ipv4:tcp:{places['REMOTE_PORT']}"])
        self.rendered_alone(self.tmp / "rendered-alone-hide", "--hide", "/srv/made-up-hidden")
        hidden = unit((self.tmp / "rendered-alone-hide" / "coding-wand-console.service").read_text(encoding="utf-8"))["Service"]
        self.assertEqual(values(hidden, "InaccessiblePaths"),
                         ["-/srv/made-up-hidden", *values(alone["Service"], "InaccessiblePaths")])

    def test_the_site_and_the_rules(self) -> None:
        alone, beside = self.both("nginx-site.conf")
        self.assertEqual(alone, beside, "the site of a console with --machines")
        alone, beside = ([line for line in code(text).splitlines() if "reject" in line] for text in self.both("firewall.nft"))
        self.assertEqual(alone, beside[1:], "all but the bot listener's")
        self.assertEqual(len(alone), 2)
        alone, beside = (unit(text) for text in self.both("coding-wand-console-firewall.service"))
        self.assertEqual(alone["Service"], beside["Service"])
        self.assertEqual(values(alone["Unit"], "Before"), [self.layout["SERVICE_UNIT"]])

    def test_systemd_accepts_the_units(self) -> None:
        if shutil.which("systemd-analyze") is None:
            self.skipTest("no systemd-analyze")
        for name in ("coding-wand-console.service", "coding-wand-console-firewall.service"):
            done = run(["systemd-analyze", "verify", "--recursive-errors=no", str(self.alone / name)])
            complaints = [line for line in done.stderr.splitlines()
                          if line.strip() and not line.endswith("is not executable: No such file or directory")]
            self.assertEqual(complaints, [], name)

    def look(self, *more: str, repo: str = "repo") -> subprocess.CompletedProcess:
        self.calls.unlink(missing_ok=True)
        return run(["bash", str(self.installer / "install.sh"), "--host", HOST, "--no-bot", "--no-site", "--check", "--repo",
                    repo if repo.startswith("/") else str(self.tmp / repo), *more], env=self.env)

    def test_the_check_asks_nothing_of_a_bot(self) -> None:
        self.system(**{"active-UNIT": ""})
        done = self.look()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotRegex(done.stdout, r"PROBLEM|NOTE|environment|workspace|trial|--bot-")
        self.assertIn("ok       --no-bot: the console alone. Nothing of a Bot is looked at", done.stdout)
        self.assertIn("(--no-bot includes --machines)", done.stdout)
        self.assertIn(f"ok       the repository has the version {self.commit[:12]}", done.stdout)
        self.assertIn("It would NOT touch any other service (or any Bot)", done.stdout)
        for name in ("BOT_UNIT", "ETC", "BOT_DIR", "RELEASE_PATH_UNIT", "RELEASE_UNIT"):
            self.assertNotIn(self.layout[name], done.stdout, name)
        self.assertNotRegex(done.stdout, rf"(?<![0-9a-f]){self.layout['BOT_PORT']}(?![0-9a-f])")
        asked = self.asked()
        for line in asked:
            self.assertRegex(line, ASKED_ONLY)
            self.assertNotRegex(line, rf"{re.escape(self.existing)}|{self.layout['BOT_UNIT']}|:{self.layout['BOT_PORT']}$")
        self.assertEqual([line for line in asked if line.startswith("ss ")],
                         [f"ss -ltnH sport = :{self.layout[name]}" for name in ("PHONE_PORT", "REMOTE_PORT")])
        self.assertIn("ok       the repository has the version", self.look("--version", self.commit_without_link,
                                                                          repo="repo-without-link").stdout)

    def test_the_repository_is_asked_as_its_owner(self) -> None:
        done = self.look(repo="made-up-nowhere")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"PROBLEM  there's no repository {self.tmp / 'made-up-nowhere'} (--repo)\n", done.stdout)
        if os.stat("/usr").st_uid == 0 and os.getuid() != 0:
            self.assertIn("PROBLEM  /usr (--repo) belongs to root, but there's no .git in it that belongs to root\n", self.look(repo="/usr").stdout)

    def test_the_words_it_does_not_go_with(self) -> None:
        for words in (["--only-bot"], ["--bot-user", ME], ["--bot-config", str(self.config)], ["--workspace-root", "/srv/a"],
                      ["--venv", "/srv/a"]):
            with self.subTest(words=words):
                done = self.look(*words)
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertIn(f"install.sh: {words[0]} is about a Bot on this machine, but --no-bot installs the console "
                              "without one. Leave one of the two out\n", done.stderr)


class NoHttp2(Fixture):

    def test_only_the_sites_protocol_changes(self) -> None:
        self.render(self.tmp / "rendered-no-http2", "--no-http2")
        with_it, without = tree_of(self.out), tree_of(self.tmp / "rendered-no-http2")
        self.assertEqual([name for name in with_it if with_it[name] != without[name]], ["nginx-site.conf"])
        for more in ((), ("--machines", "--nginx-user", "daemon")):
            self.render(self.tmp / "rendered-h2", *more)
            self.render(self.tmp / "rendered-h1", *more, "--no-http2")
            before, after = (code((self.tmp / name / "nginx-site.conf").read_text(encoding="utf-8")).splitlines()
                             for name in ("rendered-h2", "rendered-h1"))
            self.assertEqual(after, [line.replace(" ssl http2;", " ssl;") for line in before
                                     if "http2_max_concurrent_streams" not in line])
            self.assertEqual([line.strip() for line in after if "listen" in line], ["listen 443 ssl;", "listen [::]:443 ssl;"])
            self.assertNotIn("http2", "\n".join(after))

    def test_the_console_alone_has_the_containers_site(self) -> None:
        done = run(["bash", str(HERE / "install.sh"), "--host", HOST, "--no-bot", "--no-http2", "--render",
                    str(self.tmp / "rendered-alone-h1"), "--acme-webroot", self.layout["ACME_WEBROOT"]], env=self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        printed = run(["bash", str(HERE / "container" / "setup"), "--print-nginx", "--no-http2", "--host", HOST], env=self.env)
        self.assertEqual(printed.returncode, 0, printed.stderr)
        ours = code((self.tmp / "rendered-alone-h1" / "nginx-site.conf").read_text(encoding="utf-8")).strip()
        for name, theirs in (("PHONE_PORT", 18490), ("REMOTE_PORT", 18492)):
            self.assertIn(f"127.0.0.1:{self.layout[name]};", ours)
            ours = ours.replace(f"127.0.0.1:{self.layout[name]};", f"127.0.0.1:{theirs};")
        self.assertEqual(ours, code(printed.stdout).strip())

    def test_nginx_accepts_the_site(self) -> None:
        if shutil.which("nginx", path="/usr/sbin:/usr/bin") is None or shutil.which("openssl") is None:
            self.skipTest("no nginx or no openssl")
        self.render(self.tmp / "rendered-nginx-h1", "--machines", "--no-http2")
        with tempfile.TemporaryDirectory(prefix="zcb-console-nginx-test.") as tmp:
            prefix = Path(tmp)
            (prefix / "cert").mkdir()
            made = run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", f"/CN={HOST}",
                        "-keyout", f"{prefix}/cert/privkey.pem", "-out", f"{prefix}/cert/fullchain.pem"])
            self.assertEqual(made.returncode, 0, made.stderr)
            site = private((self.tmp / "rendered-nginx-h1" / "nginx-site.conf").read_text(encoding="utf-8"), prefix)
            (prefix / "site.conf").write_text(re.sub(r"(listen \S*?)443 ssl", r"\g<1>28443 ssl", site), encoding="utf-8")
            paths = "".join(f"{name}_temp_path {tmp}/{name};\n" for name in ("client_body", "proxy", "fastcgi", "uwsgi", "scgi"))
            (prefix / "nginx.conf").write_text(f"pid {tmp}/pid;\nerror_log {tmp}/error.log;\nevents {{}}\nhttp {{\naccess_log off;\n"
                                               f"{paths}include {tmp}/site.conf;\n}}\n", encoding="utf-8")
            done = run(["/usr/sbin/nginx", "-t", "-p", tmp, "-c", f"{tmp}/nginx.conf"])
            self.assertEqual(done.returncode, 0, done.stderr)


class PinnedVersion(unittest.TestCase):

    FILES = {"src/made_up/__init__.py": b"", "src/made_up/main.py": b'print("the reviewed program")\n',
             "src/made_up/tool.sh": b"#!/bin/sh\necho made up\n", "src/made_up/deep/er/data.bin": bytes(range(256)) * 9,
             "src/made_up/a name with spaces.txt": "made up: 名字\r\n".encode(), "console/page/index.html": b"<p>made up</p>\n",
             "console/other/left.txt": b"not installed\n", "README": b"made up\n"}
    PATHS = ("src", "console/page")

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="zcb-console-pinned-test."))
        cls.addClassCleanup(shutil.rmtree, cls.tmp, ignore_errors=True)
        cls.repo = cls.tmp / "repo"
        cls.commit = committed(cls.repo, cls.FILES, executable=("src/made_up/tool.sh",))
        cls.liar = cls.tmp / "lying-git.py"
        cls.liar.write_text(LYING_GIT, encoding="utf-8")
        cls.count = 0

    def held(self, *argv: str, commit: str | None = None, repo: Path | None = None, into: Path | None = None,
             command: list[str] | None = None, paths: tuple[str, ...] | None = None) -> subprocess.CompletedProcess:
        words = ["/usr/bin/python3", "-I", str(HERE / "pinned_tree.py"), commit or self.commit]
        if into is not None:
            words += ["--into", str(into)]
        words += [*argv, *(self.PATHS if paths is None else paths), "--",
                  *(command or ["git", "-C", str(repo or self.repo), "cat-file", "--batch"])]
        return run(words, env=GIT_ENV)

    def place(self) -> Path:
        type(self).count += 1
        return self.tmp / f"out-{self.count}"

    def name_of(self, path: str, repo: Path | None = None, commit: str | None = None) -> str:
        return git(repo or self.repo, "rev-parse", f"{commit or self.commit}:{path}").decode().strip()

    def copy_of_the_repository(self) -> Path:
        copy = self.place()
        shutil.copytree(self.repo, copy)
        return copy

    def refused(self, done: subprocess.CompletedProcess, into: Path | None, *said: str) -> None:
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(done.stdout, "")
        self.assertEqual(len(done.stderr.strip().splitlines()), 1, done.stderr)
        for part in said:
            self.assertIn(part, done.stderr)
        if into is not None:
            self.assertFalse(into.exists(), "a refusal leaves nothing of what was made")

    def test_the_honest_case_byte_for_byte(self) -> None:
        into = self.place()
        done = self.held(into=into)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        self.assertEqual(done.stdout.strip(), "6 files in 5 directories, and the hash of every object is the name "
                                              "the commit gives it")
        exported = self.place()
        exported.mkdir()
        archive = self.tmp / "honest.tar"
        archive.write_bytes(git(self.repo, "archive", "--format=tar", self.commit, *self.PATHS))
        self.assertEqual(run(["tar", "-x", "-f", str(archive), "-C", str(exported)]).returncode, 0)
        built = tree_of(into)
        self.assertEqual({path: content for path, (_, content) in built.items()},
                         {path: content for path, (_, content) in tree_of(exported).items()})
        wanted = {name: content for name, content in self.FILES.items() if name.startswith(("src/", "console/page/"))}
        self.assertEqual({path: content for path, (kind, content) in built.items() if kind.startswith("file")}, wanted)
        for path, (kind, _) in built.items():
            self.assertEqual(kind, "dir 755" if path not in wanted else
                             "file 755" if path.endswith("tool.sh") else "file 644", path)
        self.assertEqual(into.stat().st_mode & 0o7777, 0o755)
        self.assertNotIn("console/other", built, "only the paths that were asked for")
        done = self.held("--need", "src/made_up/main.py", "--need", "console/page")
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertIn("6 files in 5 directories", done.stdout)

    def test_the_callers_umask_does_not_decide_the_modes(self) -> None:
        into = self.place()
        done = run(["bash", "-c", 'umask 077; exec "$@"', "-", "/usr/bin/python3", "-I", str(HERE / "pinned_tree.py"),
                    self.commit, "--into", str(into), *self.PATHS, "--", "git", "-C", str(self.repo), "cat-file",
                    "--batch"], env=GIT_ENV)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual({kind for kind, _ in tree_of(into).values()}, {"dir 755", "file 644", "file 755"})

    def test_a_filter_in_the_repositorys_attributes_changes_nothing(self) -> None:
        repo = self.copy_of_the_repository()
        (repo / ".git" / "info").mkdir(exist_ok=True)
        (repo / ".git" / "info" / "attributes").write_text("src/made_up/main.py filter=swap\n", encoding="utf-8")
        git(repo, "config", "filter.swap.smudge", "sed -e s/reviewed/OTHER/")
        archive = subprocess.run(["git", "-C", str(repo), "archive", "--format=tar", self.commit, "src"],
                                 capture_output=True, env={**GIT_ENV, "GIT_NO_REPLACE_OBJECTS": "1"}, check=True).stdout
        self.assertIn(b'print("the OTHER program")', archive)
        self.assertNotIn(b'print("the reviewed program")', archive)
        into = self.place()
        done = self.held(repo=repo, into=into)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((into / "src/made_up/main.py").read_bytes(), self.FILES["src/made_up/main.py"])

    def test_an_object_file_that_was_rewritten_is_refused(self) -> None:
        import hashlib
        import zlib

        for path, kind, said in (("src/made_up/main.py", "blob", "the file src/made_up/main.py"),
                                 ("src/made_up", "tree", "the directory src/made_up"),
                                 ("", "commit", "the commit this installer names")):
            with self.subTest(kind=kind):
                repo = self.copy_of_the_repository()
                name = self.name_of(path) if path else self.commit
                other = {"blob": b'print("something else")\n',
                         "tree": git(self.repo, "cat-file", "tree", self.name_of("src/made_up/deep")),
                         "commit": git(self.repo, "cat-file", "commit", self.commit).replace(
                             self.name_of("").encode(), self.name_of("console").encode())}[kind]
                loose = repo / ".git" / "objects" / name[:2] / name[2:]
                loose.chmod(0o644)
                loose.write_bytes(zlib.compress(b"%s %d\0" % (kind.encode(), len(other)) + other))
                self.assertEqual(git(repo, "cat-file", kind, name), other)
                became = hashlib.sha1(b"%s %d\0" % (kind.encode(), len(other)) + other).hexdigest()
                into = self.place()
                self.refused(self.held(repo=repo, into=into), into,
                             f"object {name} ({said}) doesn't match its name", f"another object, {became}")
                self.refused(self.held(repo=repo), None, f"object {name} ({said}) doesn't match its name")

    def test_a_git_of_the_users_own_that_lies_is_refused(self) -> None:
        second = committed(self.repo, {"src/made_up/main.py": b'print("something else")\n',
                                       "src/made_up/more.py": b"# made up, never reviewed\n"})
        git(self.repo, "reset", "-q", "--hard", self.commit)
        file, tree = self.name_of("src/made_up/main.py"), self.name_of("src/made_up")
        others = {"file": git(self.repo, "cat-file", "blob", self.name_of("src/made_up/main.py", commit=second)),
                  "tree": git(self.repo, "cat-file", "tree", self.name_of("src/made_up", commit=second)),
                  "commit": git(self.repo, "cat-file", "commit", second)}
        for kind, content in others.items():
            (self.tmp / f"other-{kind}").write_bytes(content)
        lies = (("other", file, "file", f"object {file} (the file src/made_up/main.py) doesn't match its name"),
                ("other", tree, "tree", f"object {tree} (the directory src/made_up) doesn't match its name"),
                ("other", self.commit, "commit", f"object {self.commit} (the commit this installer names) doesn't match its name"),
                ("missing", file, "", f"the repository has no object {file} (the file src/made_up/main.py)"),
                ("short", file, "", f"the repository's answer for object {file} (the file src/made_up/main.py) is cut off"),
                ("huge", file, "", f"object {file} (the file src/made_up/main.py) is said to be 1000000000000 bytes"),
                ("words", tree, "", f"the repository didn't answer as `git cat-file --batch` does for object {tree} (the directory src/made_up)"),
                ("silent", self.commit, "", f"the repository didn't answer as `git cat-file --batch` does for object {self.commit}"),
                ("sha256", self.commit, "", "names its objects by SHA-256"))
        for way, target, kind, said in lies:
            with self.subTest(way=way, target=said):
                command = [sys.executable, "-I", str(self.liar), way, target, str(self.repo), str(self.tmp / f"other-{kind}")]
                into = self.place()
                self.refused(self.held(into=into, command=command), into, said)
                self.refused(self.held(command=command), None, said)
        command = [sys.executable, "-I", str(self.liar), "other", self.name_of("README"), str(self.repo),
                   str(self.tmp / "other-file")]
        self.assertEqual(self.held(command=command).returncode, 0)

    def test_an_object_file_of_the_wrong_length_is_refused_at_once(self) -> None:
        import zlib

        repo = self.copy_of_the_repository()
        name = self.name_of("src/made_up/main.py")
        loose = repo / ".git" / "objects" / name[:2] / name[2:]
        loose.chmod(0o644)
        loose.write_bytes(zlib.compress(b"blob 15\0# made up too\n"))
        done = subprocess.run(["/usr/bin/python3", "-I", str(HERE / "pinned_tree.py"), self.commit, "src", "--",
                               "git", "-C", str(repo), "cat-file", "--batch"], capture_output=True, text=True,
                              env=GIT_ENV, timeout=30, check=False)
        self.refused(done, None, f"object {name} (the file src/made_up/main.py) doesn't match its name")

    def test_a_git_that_keeps_silent_is_refused_after_a_while(self) -> None:
        import contextlib
        import importlib.util
        import io

        spec = importlib.util.spec_from_file_location("pinned_tree", HERE / "pinned_tree.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.ANSWER_SECONDS, 60)
        module.ANSWER_SECONDS = 0.5
        file = self.name_of("src/made_up/main.py")
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            status = module.main([self.commit, "src", "--", sys.executable, "-I", str(self.liar), "asleep", file,
                                  str(self.repo)])
        self.assertEqual(status, 1)
        self.assertIn(f"the repository's answer for object {file} (the file src/made_up/main.py) is cut off",
                      said.getvalue())

    def test_only_files_and_directories_are_installed(self) -> None:
        repo = self.place()
        commit = committed(repo, {"src/made_up/main.py": b"# made up\n", "docs/readme": b"made up\n"})
        (repo / "docs" / "link").symlink_to("readme")
        linked = committed(repo, {})
        self.assertEqual(self.held(commit=linked, repo=repo, paths=("src",)).returncode, 0,
                         "a link outside the paths that are installed is nobody's business")
        into = self.place()
        self.refused(self.held(commit=linked, repo=repo, paths=("src", "docs"), into=into), into,
                     f"docs/link is a symbolic link in the version {linked[:12]}: only files and directories")
        (repo / "src" / "made_up" / "odd").symlink_to("/etc")
        self.refused(self.held(commit=committed(repo, {}), repo=repo, paths=("src",)), None,
                     "src/made_up/odd is a symbolic link")
        (repo / "src" / "made_up" / "odd").unlink()
        git(repo, "add", "-A")
        git(repo, "update-index", "--add", "--cacheinfo", f"160000,{commit},src/made_up/sub")
        git(repo, "commit", "-q", "-m", "made up")
        into = self.place()
        self.refused(self.held(commit=git(repo, "rev-parse", "HEAD").decode().strip(), repo=repo, paths=("src",),
                               into=into), into, "src/made_up/sub is a submodule")

    def test_what_is_not_in_the_version(self) -> None:
        self.refused(self.held("--need", "src/made_up/no_such.py"), None,
                     f"the version {self.commit[:12]} has no src/made_up/no_such.py")
        self.refused(self.held("--need", "src/made_up/main.py/below"), None, "has no src/made_up/main.py/below")
        into = self.place()
        self.refused(self.held(paths=("src", "no-such-directory"), into=into), into, "has no no-such-directory")
        self.refused(self.held(commit="1" * 40), None, f"the repository has no object {'1' * 40} (the commit")
        self.refused(self.held(commit=self.name_of("src")), None, "is a tree, not a commit")
        self.refused(self.held(repo=self.tmp / "no-repository"), None, "the repository didn't answer as `git cat-file --batch` does")
        self.refused(self.held(command=[str(self.tmp / "no-such-program")]), None, "doesn't start")

    def test_a_directory_that_is_there_already_is_not_written_into(self) -> None:
        into = self.place()
        into.mkdir()
        (into / "kept").write_text("made up\n", encoding="utf-8")
        self.refused(self.held(into=into), None, "could not be written", "FileExistsError")
        self.assertEqual([path.name for path in into.iterdir()], ["kept"])

    def test_a_name_that_is_there_already_is_not_written_through(self) -> None:
        repo = self.place()
        committed(repo, {"made-up": b"made up\n"})

        def stored(kind: str, content: bytes) -> str:
            done = subprocess.run(["git", "-C", str(repo), "hash-object", "-t", kind, "-w", "--literally", "--stdin"],
                                  input=content, capture_output=True, env=GIT_ENV, check=True)
            return done.stdout.decode().strip()

        twice = b"".join(b"100644 twice\0" + bytes.fromhex(stored("blob", content)) for content in (b"one\n", b"two\n"))
        root = stored("tree", b"40000 dir\0" + bytes.fromhex(stored("tree", twice)))
        commit = git(repo, "commit-tree", root, "-m", "made up").decode().strip()
        into = self.place()
        self.refused(self.held(commit=commit, repo=repo, paths=("dir",), into=into), into, "could not be written",
                     "FileExistsError")

    def test_a_repository_of_sha256_names_is_refused_in_so_many_words(self) -> None:
        repo = self.place()
        repo.mkdir()
        made = subprocess.run(["git", "-C", str(repo), "init", "-q", "--object-format=sha256"], capture_output=True,
                              env=GIT_ENV, check=False)
        if made.returncode != 0:
            self.skipTest("this git makes no SHA-256 repository")
        commit = committed(repo, {"src/made_up/main.py": b"# made up\n"})
        self.assertEqual(len(commit), 64)
        self.refused(self.held(commit=commit[:40], repo=repo), None, "names its objects by SHA-256",
                     "This installer only takes a version by its SHA-1 name")
        self.refused(self.held(commit="1" * 40, repo=repo), None, "the repository has no object")
        self.refused(self.held(commit=commit, repo=repo), None, "the 40 digits of a commit's SHA-1 name")

    def test_called_wrongly(self) -> None:
        for argv in (["/usr/bin/python3", "-I", str(HERE / "pinned_tree.py")],
                     ["/usr/bin/python3", "-I", str(HERE / "pinned_tree.py"), self.commit, "src"],
                     ["/usr/bin/python3", "-I", str(HERE / "pinned_tree.py"), self.commit, "--", "git"],
                     ["/usr/bin/python3", "-I", str(HERE / "pinned_tree.py"), self.commit, "../src", "--", "git"],
                     ["/usr/bin/python3", "-I", str(HERE / "pinned_tree.py"), self.commit, "/src", "--", "git"]):
            done = run(argv, env=GIT_ENV)
            self.assertEqual(done.returncode, 2, argv)
            self.assertIn("pinned_tree.py COMMIT [--into DIR]", done.stderr)


class Resolver(unittest.TestCase):
    def setUp(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("resolves_here", HERE / "resolves_here.py")
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)

    def test_judging(self) -> None:
        parse, judge = self.module.parse, self.module.judge
        mine = {parse("192.0.2.10"), parse("2001:db8::10")}
        self.assertEqual(judge({parse("192.0.2.10")}, mine)[0], 0)
        self.assertEqual(judge({parse("192.0.2.10"), parse("2001:0db8:0::10")}, mine)[0], 0)
        self.assertEqual(judge({parse("192.0.2.10"), parse("192.0.2.99")}, mine)[0], 1)
        self.assertEqual(judge(set(), mine)[0], 1)
        for found in ({parse("192.0.2.99")}, {parse("192.0.2.10")}, set()):
            self.assertNotRegex(judge(found, mine)[1], r"192\.0\.2|2001:", "counts, never an address")

    def test_a_public_address_that_is_translated_on_the_way(self) -> None:
        parse, judge = self.module.parse, self.module.judge
        interfaces = {parse("127.0.0.1"), parse("10.0.0.5"), parse("2001:db8::10")}
        name = {parse("198.51.100.20"), parse("2001:db8::10")}
        status, said = judge(name, interfaces)
        self.assertEqual(status, 1)
        self.assertIn("the name has addresses that are not on this machine's interfaces: 1 IPv4, of 2 in all. If ", said)
        self.assertIn("Run this again with --public-address ADDR, where ADDR is the address in the DNS record", said)
        self.assertIn("the public address your provider shows for this server", said)
        self.assertNotIn("IPv6", said)
        self.assertNotRegex(said, r"198\.51|10\.0\.0|2001:")
        status, said = judge(name, interfaces, {parse("198.51.100.20")})
        self.assertEqual((status, said), (0, "every address of the name is this machine's (addresses: 2, given with --public-address: 1)"))
        status, said = judge(name, interfaces, {parse("198.51.100.21")})
        self.assertEqual(status, 1)
        self.assertIn("are not on this machine's interfaces: 1 IPv4, of 2 in all. They aren't the ones given with "
                      "--public-address either (given: 1). ", said)
        status, said = judge(name | {parse("2001:db8::99")}, interfaces, {parse("198.51.100.20")})
        self.assertIn("are not on this machine's interfaces: 1 IPv6, of 3 in all. ", said)
        self.assertIn("the name has no address yet. Make a DNS record for it that points to this machine", judge(set(), interfaces)[1])

    def test_reading_the_interfaces(self) -> None:
        listing = ("1: lo    inet 127.0.0.1/8 scope host lo\\       valid_lft forever preferred_lft forever\n"
                   "2: eth0    inet 192.0.2.10/24 brd 192.0.2.255 scope global eth0\\       valid_lft forever\n"
                   "2: eth0    inet6 2001:db8::10/64 scope global \\       valid_lft forever\n"
                   "2: eth0    inet6 fe80::1%eth0/64 scope link \\       valid_lft forever\n")
        parse = self.module.parse
        self.assertEqual(self.module.interface_addresses(listing),
                         {parse("127.0.0.1"), parse("192.0.2.10"), parse("2001:db8::10"), parse("fe80::1")})

    def test_a_public_address_that_is_none(self) -> None:
        done = run([sys.executable, "-I", str(HERE / "resolves_here.py"), HOST, "not-an-address"])
        self.assertEqual(done.returncode, 2)
        self.assertEqual(run([sys.executable, "-I", str(HERE / "resolves_here.py")]).returncode, 2)


class OwnersCommand(unittest.TestCase):
    wrapper = HERE / "console-admin"

    def test_it_knows_the_layout(self) -> None:
        text = self.wrapper.read_text(encoding="utf-8")
        repeated = ("SERVICE_USER", "OPT", "VAR", "INSTANCE", "PEOPLE_FIRST", "PEOPLE_LAST")
        own = text[text.index('SERVICE_USER="'):text.index("\ndie() ")]
        for there in (None, "opt/zcb-console", "var/lib/zcb-console"):
            with self.subTest(there=there), tempfile.TemporaryDirectory(prefix="zcb-names.") as machine:
                if there:
                    (Path(machine) / there).mkdir(parents=True)
                said = []
                for script in (own, (HERE / "layout.sh").read_text(encoding="utf-8")):
                    script = re.sub(r'(?m)^(OPT|VAR)="(/[^"]+)"', rf'\1="{machine}\2"', script)
                    done = run(["bash", "-c", "set -eu\n" + script + "\n" + "\n".join(f'echo "${name}"' for name in repeated)])
                    self.assertEqual(done.returncode, 0, done.stderr)
                    said.append(done.stdout.splitlines())
                self.assertEqual(said[0], said[1])
                self.assertEqual(said[0][:2], ["zcbconsole", f"{machine}/opt/zcb-console"] if there
                                 else ["codingwandconsole", f"{machine}/opt/coding-wand-console"])

    def test_every_command_of_the_login_module_and_the_three_of_the_service(self) -> None:
        from zcb_auth.__main__ import _parser

        import argparse
        (subcommands,) = [action for action in _parser()._actions if isinstance(action, argparse._SubParsersAction)]
        text = self.wrapper.read_text(encoding="utf-8")
        (to_auth,) = re.findall(r"(?m)^\s*([a-z|-]+)\) module=zcb_auth ;;", text)
        (to_console,) = re.findall(r"(?m)^\s*([a-z|-]+)\) module=zcb_console ;;", text)
        self.assertEqual(set(to_auth.split("|")), set(subcommands.choices))
        self.assertEqual(set(to_console.split("|")), {"add-person", "list-people", "adopt", "add-machine",
                                                      "rename-machine", "remove-machine", "list-machines"})
        self.assertIn('--db "$INSTANCE/auth.sqlite3"', text)
        self.assertIn('--dir "$INSTANCE"', text)

    def test_what_it_refuses(self) -> None:
        if os.getuid() == 0:
            self.skipTest("these tests are not for root")
        for word in ("init", "serve", "no-such-command"):
            done = run(["bash", str(self.wrapper), word])
            self.assertEqual(done.returncode, 2, word)
        done = run(["bash", str(self.wrapper), "list-users"])
        self.assertEqual(done.returncode, 1)
        self.assertIn("sudo", done.stderr)
        done = run(["bash", str(self.wrapper), "help"])
        self.assertEqual(done.returncode, 0)
        for word in ("add-user", "link", "add-person", "list-people", "devices", "revoke", "logout-all", "audit",
                     "buttons FILE", "buttons --show | --remove", "adopt --person N < plan.json",
                     "install [--version SHA] [--only-bot | --trial]"):
            self.assertIn(word, done.stdout)
        asked = run(["bash", str(self.wrapper), "install", "--version", "5e" * 20])
        self.assertEqual((asked.returncode, "sudo" in asked.stderr), (1, True))
        self.assertIn("add-person --login NAME", done.stdout.splitlines()[3])
        self.assertIn("add-person --auth-user N", done.stdout)

    def test_adopt_takes_neither_option_by_its_first_letters(self) -> None:
        import argparse
        from zcb_console import adopt

        parser = argparse.ArgumentParser()
        adopt.add_parser(parser.add_subparsers(dest="command"), {"required": True})
        taken = 0
        for option in ("--plan", "--dir"):
            for length in range(3, len(option) + 1):
                word = option[:length]
                try:
                    with open(os.devnull, "w") as quiet, __import__("contextlib").redirect_stderr(quiet):
                        parsed = parser.parse_args(["adopt", "--dir", "a", "--plan", "b", "--person", "1", word, "made-up"])
                except SystemExit:
                    continue
                if "made-up" not in (parsed.dir, parsed.plan):
                    continue
                taken += 1
                for argv in (["adopt", "--person", "10", word, "made-up"], ["adopt", f"{word}=made-up", "--person", "10"]):
                    done = run(["bash", str(self.wrapper), *argv], input="{}")
                    self.assertEqual(done.returncode, 2, argv)
                    self.assertRegex(done.stderr, r"^console-admin: adopt needs --person N, and the plan on standard input")
        self.assertGreaterEqual(taken, 2, "the two options themselves, whatever else the parser takes")
        if os.getuid() != 0:
            done = run(["bash", str(self.wrapper), "adopt", "--person", "10", "--check"], input="{}")
            self.assertEqual((done.returncode, "sudo" in done.stderr), (1, True))

    def test_what_it_is_given_is_looked_at_before_anything_runs(self) -> None:
        for argv in (["buttons"], ["buttons", "a.json", "b.json"], ["buttons", "--purge"], ["buttons", "--show", "x"],
                     ["adopt", "--person", "10", "--plan", "plan.json"], ["adopt", "--plan=plan.json", "--person", "10"],
                     ["adopt", "--dir", "/srv/made-up", "--person", "10"],
                     ["adopt", "--pl", "plan.json", "--person", "10"], ["adopt", "--person", "10", "--d=/srv/made-up"]):
            with self.subTest(argv=argv):
                done = run(["bash", str(self.wrapper), *argv], input="{}")
                self.assertEqual(done.returncode, 2, done.stderr)
                self.assertEqual(len(done.stderr.strip().splitlines()), 1, done.stderr)
                self.assertRegex(done.stderr, r"^console-admin: (buttons|adopt) ")
        if os.getuid() != 0:
            for argv in (["buttons", "--show"], ["buttons", "/srv/made-up/buttons.json"], ["adopt", "--person", "10"]):
                done = run(["bash", str(self.wrapper), *argv], input="{}")
                self.assertEqual((done.returncode, "sudo" in done.stderr), (1, True), argv)


BUTTONS_EXAMPLE = [
    {"label": "made-up prompt", "text": "Read the README and tell me what is missing.\nOne paragraph."},
    {"label": "made-up /cmd", "text": "/made-up-command", "backends": ["claude"]},
    {"label": "made-up /bot", "text": "/bot status", "confirm": True},
]


class OwnersCommandRuns(unittest.TestCase):

    @classmethod
    def setUpClass(cls) -> None:
        import json

        cls.json = json
        if os.getuid() == 0:
            raise unittest.SkipTest("these tests are not for root")
        cls.tmp = Path(tempfile.mkdtemp(prefix="console-admin-test."))
        cls.addClassCleanup(shutil.rmtree, cls.tmp, ignore_errors=True)
        cls.instance = cls.tmp / "instance"
        opt = cls.tmp / "opt"
        (opt / "app").mkdir(parents=True)
        (opt / "empty-home").mkdir()
        (opt / "app" / "console").symlink_to(REPO / "console")
        text = (HERE / "console-admin").read_text(encoding="utf-8")
        for name, value in (("OPT", opt), ("INSTANCE", cls.instance)):
            text, count = re.subn(rf'(?m)^{name}="[^"\n]+"$', f'{name}="{value}"', text)
            assert count == 1, name
        cls.wrapper = cls.tmp / "console-admin"
        cls.users = cls.tmp / "users"
        stubs = cls.tmp / "stubs"
        stubs.mkdir()
        cls.wrapper.write_text(with_stand_ins(text, stubs, then="/usr/bin:/bin"), encoding="utf-8")
        (stubs / "id").write_text('#!/bin/bash\nif [ "$*" = -u ]; then echo 0; else exec /usr/bin/id "$@"; fi\n',
                                  encoding="utf-8")
        (stubs / "runuser").write_text(
            f'#!/bin/bash\n[ "$1" = -u ] && [ "$3" = -- ] || exit 97\necho "$2" >> "{cls.users}"\nshift 3\nexec "$@"\n',
            encoding="utf-8")
        for stub in stubs.iterdir():
            stub.chmod(0o755)
        cls.env = {"PATH": "/usr/bin:/bin", "HOME": str(cls.tmp), "LANG": "C.UTF-8"}
        made = run(["/usr/bin/python3", "-m", "zcb_console", "init", "--dir", str(cls.instance), "--public-origin",
                    f"https://{HOST}"], env={"PYTHONPATH": str(REPO / "console"), "PATH": "/usr/bin:/bin"})
        assert made.returncode == 0, made.stderr
        cls.installed = cls.instance / "buttons.json"

    def admin(self, *argv: str, input: str | None = None, cwd: str = "/") -> subprocess.CompletedProcess:
        self.users.unlink(missing_ok=True)
        return run(["bash", str(self.wrapper), *argv], env=self.env, input=input, cwd=cwd)

    def as_whom(self) -> list[str]:
        return self.users.read_text(encoding="utf-8").split() if self.users.exists() else []

    def file(self, name: str, content: object) -> Path:
        path = self.tmp / name
        path.write_text(content if isinstance(content, str) else self.json.dumps(content, ensure_ascii=False),
                        encoding="utf-8")
        return path

    def leftovers(self) -> list[str]:
        return sorted(path.name for path in self.instance.iterdir() if path.name.startswith(".buttons"))

    def test_buttons_a_file_that_passes_is_put_in_place_as_the_services_user(self) -> None:
        from zcb_console.buttons import CustomButtons

        self.addCleanup(self.installed.unlink, missing_ok=True)
        source = self.file("mine.json", BUTTONS_EXAMPLE)
        done = self.admin("buttons", str(source))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"Installed in {self.installed}. Buttons: 3. ", done.stdout)
        self.assertIn("You do not need to restart anything.", done.stdout)
        self.assertEqual(self.as_whom(), ["codingwandconsole"] * 2, "the service's user looks at its instance and writes its own file")
        self.assertEqual(self.installed.read_bytes(), source.read_bytes())
        self.assertEqual(self.installed.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.leftovers(), [])
        self.assertEqual([row["label"] for row in CustomButtons(self.installed).rows()],
                         [row["label"] for row in BUTTONS_EXAMPLE])
        self.file("second.json", BUTTONS_EXAMPLE[:1])
        done = self.admin("buttons", "second.json", cwd=str(self.tmp))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"Installed in {self.installed}. Buttons: 1. ", done.stdout)
        self.assertEqual(len(self.json.loads(self.installed.read_text(encoding="utf-8"))), 1)

    def test_buttons_a_file_that_does_not_pass_changes_nothing_and_says_why(self) -> None:
        self.addCleanup(self.installed.unlink, missing_ok=True)
        good = self.file("good.json", BUTTONS_EXAMPLE)
        self.assertEqual(self.admin("buttons", str(good)).returncode, 0)
        before = self.installed.read_bytes()
        secret = "made-up-private"
        refused = {
            "a key that is misspelt": ([{"label": secret, "text": secret, "backend": ["claude"]}], "entry 1: unknown key(s) backend"),
            "a second entry without a text": ([BUTTONS_EXAMPLE[0], {"label": secret}], "entry 2: text must be a string"),
            "a label of two lines": ([{"label": f"{secret[:8]}\n{secret[:8]}", "text": secret}], "entry 1: label must be"),
            "a backend nobody has": ([{"label": "x", "text": secret, "backends": ["made-up"]}], "entry 1: backends must be"),
            "confirm that is a word": ([{"label": "x", "text": secret, "confirm": "yes"}], "entry 1: confirm must be"),
            "an object, not a list": ({"label": "x", "text": secret}, "the file must be a JSON list"),
            "forty-one buttons": ([{"label": "x", "text": secret}] * 41, "41 buttons; at most 40"),
            "no JSON at all": (f"label: {secret}\n", "not valid JSON in UTF-8"),
            "larger than the service reads": ("[" + " " * (512 * 1024) + "]", "larger than 524288 bytes"),
        }
        for what, (content, why) in refused.items():
            with self.subTest(what=what):
                done = self.admin("buttons", str(self.file("bad.json", content)))
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("Not installed. Nothing was changed.", done.stderr)
                self.assertIn(why, done.stderr)
                self.assertNotIn(secret, done.stdout + done.stderr, "a reason names an entry and a key, never a value")
                self.assertEqual(self.installed.read_bytes(), before)
                self.assertEqual(self.leftovers(), [])
        done = self.admin("buttons", str(self.tmp / "no-such.json"))
        self.assertEqual((done.returncode, done.stderr.strip()), (1, f"there's no file {self.tmp / 'no-such.json'}"))
        self.assertEqual(self.as_whom(), ["codingwandconsole"], "nothing was run for a file that is not there, but the look at the instance")

    def test_buttons_a_file_that_cannot_be_put_in_place_leaves_nothing_behind(self) -> None:
        self.installed.unlink(missing_ok=True)
        self.installed.mkdir()
        self.addCleanup(self.installed.rmdir)
        done = self.admin("buttons", str(self.file("fine.json", BUTTONS_EXAMPLE)))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("Not installed. Nothing was changed.", done.stderr)
        self.assertIn("cannot be written (IsADirectoryError)", done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        self.assertEqual(self.leftovers(), [])
        self.assertTrue(self.installed.is_dir())

    def test_buttons_show_and_remove(self) -> None:
        self.installed.unlink(missing_ok=True)
        done = self.admin("buttons", "--show")
        self.assertEqual((done.returncode, done.stdout), (0, ""))
        self.assertIn("You have no buttons of your own installed", done.stderr)
        source = self.file("shown.json", BUTTONS_EXAMPLE)
        self.assertEqual(self.admin("buttons", str(source)).returncode, 0)
        done = self.admin("buttons", "--show")
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, source.read_text(encoding="utf-8"), ""))
        self.assertEqual(self.as_whom(), ["codingwandconsole"] * 2)
        self.installed.write_text('[{"label": "x"}]', encoding="utf-8")
        done = self.admin("buttons", "--show")
        self.assertEqual((done.returncode, done.stdout), (1, '[{"label": "x"}]'))
        self.assertIn("does not pass the check, so the page shows none of your own buttons: entry 1: text must be a string", done.stderr)
        done = self.admin("buttons", "--remove")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("Removed", done.stdout)
        self.assertFalse(self.installed.exists())
        done = self.admin("buttons", "--remove")
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "There were no buttons of your own to remove."))

    def test_a_person_in_one_step_and_the_sessions_that_moved(self) -> None:
        done = self.admin("add-person", "--login", "ada", "--role", "owner", "--root", "/srv/made-up-work")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("otpauth://totp/", done.stdout, "the TOTP secret of a login that is made, once")
        self.assertIn("person 10: ada, login user 1, roots /srv/made-up-work", done.stdout)
        self.assertIn("already allows the ids 10 to 29", done.stdout)
        self.assertEqual(self.as_whom(), ["codingwandconsole"] * 2)
        listed = self.admin("list-people")
        self.assertIn("ada", listed.stdout)
        self.assertIn(" owner", self.admin("list-users").stdout)
        plan = {"format": 1, "made_at": "2026-12-22T04:00:00.000+00:00", "schema_version": 28, "stream": 1,
                "person": 10, "map_user": {"8": 10}, "left": [], "tables": {}, "sessions": [
                    {"id": "a" * 32, "backend": "claude", "cli_session_id": "11111111-0000-4000-8000-000000000001",
                     "cwd": "/srv/made-up-work/garden", "topic": "made-up garden", "person": 10, "owner": 8,
                     "last_active": 1790000000.0},
                    {"id": "b" * 32, "backend": "codex", "cli_session_id": "11111111-0000-4000-8000-000000000002",
                     "cwd": "/srv/made-up-work/shed", "topic": "made-up shed", "person": 10, "owner": 8,
                     "last_active": 1790000100.0}]}
        done = self.admin("adopt", "--person", "10", input=self.json.dumps(plan))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("person 10: 2 conversations made, 0 were there already", done.stdout)
        self.assertEqual(self.as_whom(), ["codingwandconsole"] * 2)
        self.assertNotIn("made-up garden", done.stdout, "ids and counts only")
        done = self.admin("adopt", "--person", "10", input=self.json.dumps(plan))
        self.assertIn("person 10: 0 conversations made, 2 were there already", done.stdout)
        done = self.admin("adopt", "--person", "12", input=self.json.dumps(plan))
        self.assertEqual(done.returncode, 2)
        self.assertIn("no person 12", done.stderr)
        done = self.admin("adopt", "--person", "10", input="")
        self.assertEqual(done.returncode, 2)
        self.assertIn("the plan is not JSON", done.stderr)

    def test_install_is_roots_own_copy_of_release_sh_with_the_words_given(self) -> None:
        said = self.tmp / "release-said"
        release = Path(re.search(r'(?m)^OPT="([^"\n]+)"$', self.wrapper.read_text(encoding="utf-8")).group(1),
                       "app", "deploy", "console", "release.sh")
        release.parent.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, release.parent.parent)
        release.write_text(f'#!/bin/bash\n{{ printf "%s\\n" "$PWD" "$@"; }} > "{said}"\necho "made up: release.sh"\nexit 7\n',
                           encoding="utf-8")
        checkout = self.tmp / "made-up-checkout" / "deploy" / "console"
        checkout.mkdir(parents=True)
        (checkout / "release.sh").write_text(f'#!/bin/bash\necho "the checkout\'s" > "{said}"\n', encoding="utf-8")
        for words in (["--version", "5e" * 20, "--only-bot"], ["--trial"], []):
            with self.subTest(words=words):
                done = self.admin("install", *words, cwd=str(checkout))
                self.assertEqual((done.returncode, done.stdout), (7, "made up: release.sh\n"), done.stderr)
                self.assertEqual(said.read_text(encoding="utf-8").splitlines(), ["/", *words])
                self.assertEqual(self.as_whom(), [], "root's own, not the service's user's")
        text = code((HERE / "console-admin").read_text(encoding="utf-8"))
        self.assertIn('exec /bin/bash "$OPT/app/deploy/console/release.sh" "$@"', text)

    def test_what_is_looked_at_to_know_that_the_console_is_installed(self) -> None:
        release = Path(re.search(r'(?m)^OPT="([^"\n]+)"$', self.wrapper.read_text(encoding="utf-8")).group(1),
                       "app", "deploy", "console", "release.sh")
        release.parent.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, release.parent.parent)
        release.write_text('#!/bin/bash\necho "made up: release.sh"\n', encoding="utf-8")
        config = self.instance / "config.json"
        moved = self.tmp / "config.json.moved"
        config.rename(moved)
        self.addCleanup(moved.rename, config)
        done = self.admin("install")
        self.assertEqual((done.returncode, done.stdout, self.as_whom()), (0, "made up: release.sh\n", []), done.stderr)
        done = self.admin("list-people")
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("the console isn't installed here", done.stderr)
        self.assertEqual(self.as_whom(), ["codingwandconsole"], "looked at as the service's user, and nothing run")
        text = code((HERE / "console-admin").read_text(encoding="utf-8"))
        self.assertIn('runuser -u "$SERVICE_USER" -- test -f "$INSTANCE/config.json"', text)
        self.assertNotRegex(text, r'\[ !? ?-\w "\$INSTANCE')

    def test_before_the_console_is_installed(self) -> None:
        text = self.wrapper.read_text(encoding="utf-8").replace(f'INSTANCE="{self.instance}"',
                                                                f'INSTANCE="{self.tmp}/no-instance"')
        other = self.tmp / "console-admin-nowhere"
        other.write_text(text, encoding="utf-8")
        for argv in (["list-people"], ["buttons", "--show"], ["adopt", "--person", "10"], ["install"]):
            done = run(["bash", str(other), *argv], env=self.env, input="{}")
            self.assertEqual(done.returncode, 1, argv)
            self.assertIn("the console isn't installed here", done.stderr)


class Uninstaller(unittest.TestCase):
    def test_the_data_goes_only_when_asked(self) -> None:
        text = code((HERE / "uninstall.sh").read_text(encoding="utf-8"))
        before, purge = text.split('if [ "$PURGE" = yes ]; then', 1)
        purge, kept = purge.split("\nelse\n", 1)
        taken = 'runuser -u "$SERVICE_USER" -- env -i PATH=/usr/bin:/bin rm -f -- "$REQUEST" "${REQUEST%/*}/asked.json" 9>&-'
        self.assertEqual(before.count(taken), 1)
        before = before.replace(taken, "").replace("(${REQUEST%/*})", "")
        for part in (before, kept):
            self.assertNotIn('"$VAR"', part.replace('Still there: $VAR', ""))
            self.assertNotIn("userdel", part)
            self.assertNotIn("$INSTANCE", part)
            self.assertNotIn("$REQUEST", part.replace("($REQUEST)", ""))
        self.assertIn('rm -rf "$VAR"', purge)

    def test_it_removes_what_the_installer_puts(self) -> None:
        text = code((HERE / "uninstall.sh").read_text(encoding="utf-8"))
        for name in ("$BOT_UNIT", "$SERVICE_UNIT", "$FIREWALL_UNIT", "$NGINX_LINK", "$NGINX_SITE", 'rm -f "$ADMIN" "$ADMIN_BEFORE"', "$OPT",
                     'nft delete table inet "$NFT_TABLE"', '"$UNIT_DIR/$RELEASE_PATH_UNIT" "$UNIT_DIR/$RELEASE_UNIT"'):
            self.assertIn(name, text)
        self.assertLess(text.index('systemctl disable --now "$RELEASE_PATH_UNIT"'), text.index('systemctl disable --now "$BOT_UNIT"'))
        self.assertLess(text.index('systemctl disable --now "$RELEASE_PATH_UNIT"'), text.index('systemctl stop "$RELEASE_UNIT"'))
        self.assertLess(text.index('systemctl stop "$RELEASE_UNIT"'), text.index('systemctl disable --now "$BOT_UNIT"'))
        places = layout()
        for name in ("INSTALL_ARGS", "RELEASE_STATUS"):
            self.assertEqual(os.path.dirname(places[name]), places["OPT"], name)
        for removed in re.findall(r"(?m)^\s*rm -r?f (.+)$", text):
            for word in removed.split():
                self.assertRegex(word, r'^"\$(UNIT_DIR/\$[A-Z_]+|NGINX_LINK|NGINX_SITE|ADMIN(_BEFORE)?|OPT|VAR)"$')


class HookGroup(unittest.TestCase):

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="zcb-console-hook-test."))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "home"
        self.hooks = self.home / ".gemini" / "config" / "hooks.json"
        self.socket = self.tmp / "console-state" / "agy-hook.sock"
        self.other = self.tmp / "other-state" / "agy-hook.sock"

    def out(self, source: Path | None = None, *, home: Path | None = None) -> subprocess.CompletedProcess:
        with open(HERE / "agy_hook_out.py", encoding="utf-8") as script:
            return subprocess.run([sys.executable, "-I", "-", str(source or REPO / "src"), str(self.socket)],
                                  stdin=script, capture_output=True, text=True, timeout=60, cwd="/", check=False,
                                  env={"HOME": str(home or self.home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})

    def groups(self) -> dict:
        import json

        return json.loads(self.hooks.read_text(encoding="utf-8"))

    def three_groups(self) -> None:
        import json
        from coding_wand import agy_hook

        self.hooks.parent.mkdir(parents=True)
        self.hooks.write_text(json.dumps({"made-up-tool": {"PreToolUse": [{"hooks": []}]}}), encoding="utf-8")
        for socket_file in (self.socket, self.other):
            agy_hook.install_hook(self.hooks, agy_hook.hooks_entry("/made-up/python", socket_file))
        self.ours, self.theirs = agy_hook.group_name(self.socket), agy_hook.group_name(self.other)
        self.assertEqual(set(self.groups()), {"made-up-tool", self.ours, self.theirs})

    def test_only_the_console_bots_group_goes(self) -> None:
        self.three_groups()
        kept = {name: group for name, group in self.groups().items() if name != self.ours}
        done = self.out()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("The group of the console's Bot was taken out of", done.stdout)
        self.assertEqual(self.groups(), kept)
        before = self.hooks.stat().st_mtime_ns
        done = self.out()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("There's nothing of the console's Bot", done.stdout)
        self.assertEqual((self.groups(), self.hooks.stat().st_mtime_ns), (kept, before))

    def test_a_program_that_has_no_such_function(self) -> None:
        self.three_groups()
        old = self.tmp / "old-src" / "coding_wand"
        old.mkdir(parents=True)
        (old / "__init__.py").write_text("", encoding="utf-8")
        (old / "agy_hook.py").write_text('GROUP = "coding-wand"\n', encoding="utf-8")
        before = self.hooks.read_bytes()
        done = self.out(old.parent)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("This version of the Bot can't take its group out", done.stdout)
        self.assertEqual(self.hooks.read_bytes(), before)

    def test_no_hooks_file_no_program_and_a_file_that_is_no_json(self) -> None:
        done = self.out()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("There's nothing of the console's Bot", done.stdout)
        self.assertFalse((self.home / ".gemini").exists(), "nothing is made for a file that is not there")
        done = self.out(self.tmp / "no-such-src")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("There's no program at", done.stdout)
        self.hooks.parent.mkdir(parents=True)
        self.hooks.write_text("made up, not JSON {", encoding="utf-8")
        done = self.out()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.hooks.read_text(encoding="utf-8"), "made up, not JSON {")
        self.assertEqual([path.name for path in self.hooks.parent.iterdir()], ["hooks.json"], "no backup, no repair")

    def test_a_program_that_breaks_is_said_and_is_not_a_traceback(self) -> None:
        broken = self.tmp / "broken-src" / "coding_wand"
        broken.mkdir(parents=True)
        (broken / "__init__.py").write_text("", encoding="utf-8")
        (broken / "agy_hook.py").write_text("raise RuntimeError('made up')\n", encoding="utf-8")
        done = self.out(broken.parent)
        self.assertEqual(done.returncode, 1)
        self.assertIn("doesn't load (RuntimeError)", done.stdout)
        self.assertNotIn("Traceback", done.stdout + done.stderr)

    def test_the_uninstaller_takes_it_out_as_the_bots_user_before_the_program_goes(self) -> None:
        text = code((HERE / "uninstall.sh").read_text(encoding="utf-8"))
        stopped, called, removed = (text.index('systemctl disable --now "$BOT_UNIT"'), text.index("\nhook_group_out\n"),
                                    text.index('rm -rf "$OPT"'))
        self.assertLess(stopped, called, "a running Bot writes its group again")
        self.assertLess(called, removed, "the program's own code takes the group out")
        (line,) = [line for line in text.splitlines() if '< "$HERE/agy_hook_out.py"' in line]
        self.assertIn('"$OPT/venv/bin/python" -I - "$OPT/app/src" "$BOT_DIR/state/agy-hook.sock"', line)
        body = text[text.index("hook_group_out() {"):text.index('say "== the units"')]
        self.assertIn('runuser -u "$BOT_USER" -- env -i HOME="$home"', body)
        self.assertIn('[ "$BOT_USER" = root ]', body, "never as root")
        self.assertIn("|| say", body, "whatever happens, the removal goes on")
        self.assertIn('say "WAND_STATE_DIR=$BOT_DIR/state"', (HERE / "install.sh").read_text(encoding="utf-8"))


class EveryBotSetting(unittest.TestCase):

    SHARED = {
        "WAND_ANTIGRAVITY_BIN", "WAND_ANTIGRAVITY_HOME", "WAND_ANTIGRAVITY_IPV4_ONLY", "WAND_ANTIGRAVITY_PROXY",
        "WAND_CLAUDE_ACCOUNTS_DIR", "WAND_CLAUDE_ALLOWED_TOOLS", "WAND_CLAUDE_BIN", "WAND_CLAUDE_HOME", "WAND_CLAUDE_MODEL",
        "WAND_CLAUDE_PERMISSION_MODE", "WAND_CLAUDE_SETTING_SOURCES", "WAND_CODEX_BIN", "WAND_CODEX_HOME",
        "WAND_DEFAULT_LANGUAGE", "WAND_KEEPALIVE_DEFAULT_HOURS", "WAND_MAX_TURN_UPLOAD_MB", "WAND_PRICES_FILE",
        "WAND_SUBSCRIPTION_API", "WAND_TURN_LOG_DAYS", "WAND_WORKSPACE_ROOTS",
    }

    @staticmethod
    def keys(pattern_name: str) -> set[str]:
        text = (HERE / "install.sh").read_text(encoding="utf-8")
        (pattern,) = re.findall(rf"(?m)^{pattern_name}='[^']*\(WAND\|ZCB\)_\(([A-Z0-9_|]+)\)='$", text)
        return {f"WAND_{name}" for name in pattern.split("|")}

    def test_every_setting_is_classified(self) -> None:
        read = set(re.findall(r'"(WAND_[A-Z0-9_]+)"', (REPO / "src" / "coding_wand" / "config.py").read_text(encoding="utf-8")))
        own, machine = self.keys("OWN_KEYS"), self.keys("MACHINE_KEYS")
        self.assertEqual(own & machine, set())
        self.assertEqual((own | machine) & self.SHARED, set())
        self.assertEqual(read - own - machine - self.SHARED, set(), "a setting the installer does not classify")
        self.assertLessEqual({"WAND_WORKER_STREAM_ID", "WAND_BOARD_STREAM_ID"}, own)


NEWER, NONCE, MARK = "5e" * 20, "7c" * 16, "made-up-content-of-a-request"


def env_block(text: str) -> dict[str, str]:
    from coding_wand.config import load_env_file
    with tempfile.TemporaryDirectory(prefix="zcbd-env-") as tmp:
        path = Path(tmp) / "config.env"
        path.write_text(text, encoding="utf-8")
        path.chmod(0o600)
        return load_env_file(path)


class PublicDocument(unittest.TestCase):

    @classmethod
    def setUpClass(cls) -> None:
        found = [path for path in (REPO / "docs" / "CONSOLE.md",) if path.is_file()]
        if not found:
            raise unittest.SkipTest("no CONSOLE.md in this copy")
        cls.text = found[0].read_text(encoding="utf-8")
        cls.installer = (HERE / "install.sh").read_text(encoding="utf-8")

    def test_the_installers_words_are_its_own(self) -> None:
        (accepted,) = re.findall(r"(?m)^        (--host\|--render\|[^)]+)\)$", self.installer)
        flags = set(accepted.split("|")) | set(re.findall(r"(?m)^        (--[a-z0-9-]+)\) ", self.installer))
        used = set(re.findall(r"(?<![\w-])--[a-z][a-z0-9-]+", self.text))
        self.assertTrue({"--workspace-root", "--acme-webroot", "--check", "--no-site", "--site-only", "--machines",
                         "--public-address", "--render"} <= used, used)
        others = {"--help", "--role", "--root", "--login", "--machine", "--keyfile", "--paths", "--purge-data", "--cert-name",
                  "--email", "--bg"}
        self.assertIn(f"`sudo tailscale serve --bg {layout()['PHONE_PORT']}`", self.text)
        self.assertTrue({"--bot-user", "--hide"} <= used, used)
        release = (HERE / "release.sh").read_text(encoding="utf-8")
        parsing = release[release.index("while [ $# -gt 0 ]; do"):release.index('[ "$(id -u)" = 0 ]')]
        for rest in re.findall(r"console-admin install([^`#\n]*)", self.text):
            for word in re.findall(r"--[a-z-]+", rest):
                self.assertIn(f"{word})", parsing, word)
        bot_unit = (HERE / "coding-wand-console-bot.service.in").read_text(encoding="utf-8")
        self.assertIn("PATH=@BOT_HOME@/.local/bin:/usr/local/bin:/usr/bin:/bin", bot_unit)
        self.assertEqual(used - flags - others, set())
        for said in ("Installed. The console answers on this machine only", "The console's Bot is set up as ",
                     "All set: https://", "NOT CONFINED: "):
            self.assertIn(said, self.installer)
        self.assertIn('STATE="this user\'s only Bot on this machine"', self.installer)

    def test_the_console_alone(self) -> None:
        (block,) = [block for block in re.findall(r"```bash\n(.*?)```", self.text, flags=re.S) if "--no-bot" in block]
        runs = [line for line in block.splitlines() if "install.sh" in line]
        self.assertEqual(len(runs), 3)
        for line in runs:
            self.assertIn(" --no-bot --host HOST ", line)
            self.assertNotRegex(line, r"--(bot-user|bot-config|workspace-root|venv|only-bot)")
        self.assertLess(block.index("add-machine"), block.index("add-person"))

    def test_another_machines_settings(self) -> None:
        (block,) = re.findall(r"```\n(WAND_CONSOLE_LINK=1\n.*?)```", self.text, flags=re.S)
        from zcb_console.config import STREAM_ID
        first = layout()["PEOPLE_FIRST"]
        self.assertEqual(env_block(block), {
            "WAND_CONSOLE_LINK": "1", "WAND_NATIVE_SLASH": "1", "WAND_ALLOWED_STREAM_IDS": str(STREAM_ID),
            "WAND_ALLOWED_USER_IDS": first, "WAND_OWNER_USER_ID": first, "WAND_WORKSPACE_ROOTS": "/srv/work",
            "WAND_MAX_UPLOAD_MB": "50"})

    def test_the_desktop_page_is_still_a_first_step(self) -> None:
        if not (REPO / "console" / "DESKTOP.md").is_file():
            self.skipTest("no console/DESKTOP.md in this copy")
        desktop = (REPO / "console" / "DESKTOP.md").read_text(encoding="utf-8")
        self.assertIn("On a real Mac", desktop)
        self.assertIn("Nothing here has run on a real Windows PC yet", desktop)
        self.assertIn("it has run on a real Mac, not yet on a real\nWindows PC", self.text)


def request(**changed: object) -> dict:
    return {"format": 1, "commit": NEWER, "nonce": NONCE, "asked_at": int(time.time()), "person": 10, **changed}


def as_the_service_takes_it(path: Path) -> dict:
    raw = path.read_bytes()
    assert len(raw) <= 64 * 1024, len(raw)
    status = json.loads(raw.decode("utf-8"))
    hexadecimal = lambda value, length: isinstance(value, str) and re.fullmatch(r"[0-9a-f]{%d}" % length, value) is not None
    moment = lambda value: value is None or (type(value) in (int, float) and value >= 0)
    assert type(status) is dict, type(status)
    assert type(status.get("format")) is int and status["format"] == 1, status.get("format")
    assert status.get("nonce") is None or hexadecimal(status["nonce"], 32), status.get("nonce")
    assert status.get("state") in ("running", "done", "failed", "refused"), status.get("state")
    assert status.get("previous") is None or hexadecimal(status["previous"], 40), status.get("previous")
    assert moment(status.get("started_at")) and moment(status.get("finished_at")), status
    assert status.get("went_back") is None or type(status["went_back"]) is bool, status.get("went_back")
    assert status.get("tail") is None or isinstance(status["tail"], str), type(status.get("tail"))
    assert status["state"] != "running" or type(status.get("started_at")) is int, status
    assert path.stat().st_mode & 0o7777 == 0o644, oct(path.stat().st_mode)
    assert list(status) == ["format", "nonce", "commit", "state", "previous", "asked_at", "started_at", "finished_at",
                            "went_back", "tail", "seen", "run"][:len(status)] and len(status) >= 11, list(status)
    assert type(status.get("run", 0)) is int and status.get("run", 0) >= 0, status.get("run")
    assert hexadecimal(status["commit"], 40), status["commit"]
    seen = status["seen"]
    assert type(seen) is dict and len(seen) <= 240, seen
    assert all(hexadecimal(nonce, 32) and type(at) is int for nonce, at in seen.items()), seen
    return status


class ReleaseFiles(unittest.TestCase):

    program = HERE / "release_files.py"

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="zcb-console-release-test."))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.var, self.opt = self.tmp / "var", self.tmp / "opt"
        self.release = self.var / "service" / "release"
        self.release.mkdir(parents=True)
        self.opt.mkdir()
        self.var.chmod(0o755)
        self.file, self.status = self.release / "request.json", self.opt / "release.json"

    def files(self, *words: object) -> subprocess.CompletedProcess:
        return run(["/usr/bin/python3", "-I", str(self.program), *map(str, words)],
                   env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})

    def begin(self, uid: int | None = None) -> subprocess.CompletedProcess:
        return self.files("begin", self.status, "--request", self.var, self.file, os.getuid() if uid is None else uid)

    def asks(self, content: object) -> None:
        if not isinstance(content, (bytes, str)):
            content = json.dumps(content)
        self.file.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))

    def said(self) -> dict:
        return as_the_service_takes_it(self.status)

    def before(self, **changed: object) -> dict:
        status = {"format": 1, "nonce": "1a" * 16, "commit": "2b" * 20, "state": "done", "previous": "3c" * 20,
                  "asked_at": 1000, "started_at": 1001, "finished_at": 1002, "went_back": None,
                  "tail": "made up: an earlier run", "seen": {}, "run": 0, **changed}
        for key in ("seen", "run"):
            if status[key] is None:
                del status[key]
        self.status.write_text(json.dumps(status), encoding="ascii")
        self.status.chmod(0o644)
        return status

    def refused(self, done: subprocess.CompletedProcess, why: str, *, nonce: str | None = None,
                commit: str = ZEROS) -> dict:
        self.assertEqual((done.returncode, done.stdout), (4, ""), done.stderr)
        if nonce is None:
            self.assertEqual(done.stderr, f"Refused: {why}. It names no request (no nonce of its pattern): the "
                                          "status is left as it was.\n")
            self.assertFalse(os.path.lexists(self.file), "a request is used once, whatever it was")
            self.assertNotIn(MARK, done.stderr)
            status = self.said()
            self.assertNotEqual(status["state"], "refused", "the status before stays")
            return status
        self.assertEqual(done.stderr, f"Refused: {why}.\n")
        self.assertFalse(os.path.lexists(self.file), "a request is used once, whatever it was")
        status = self.said()
        self.assertEqual({key: status[key] for key in ("format", "nonce", "commit", "state", "went_back", "tail")},
                         {"format": 1, "nonce": nonce, "commit": commit, "state": "refused", "went_back": None,
                          "tail": f"Refused: {why}."})
        self.assertEqual((status["previous"], status["asked_at"]), ("3c" * 20, 1000), "kept from the status before")
        self.assertEqual(status["started_at"], status["finished_at"])
        self.assertLess(abs(status["started_at"] - time.time()), 60)
        self.assertNotIn(MARK, done.stderr + self.status.read_text(encoding="ascii"))
        return status

    def test_a_request_that_is_one(self) -> None:
        asked = request()
        self.asks(asked)
        self.file.chmod(0o600)
        done = self.begin()
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, NEWER + "\n", ""))
        self.assertFalse(self.file.exists(), "a request is used once")
        status = self.said()
        started_at = status.pop("started_at")
        self.assertLess(abs(started_at - time.time()), 60)
        self.assertEqual(status, {"format": 1, "nonce": NONCE, "commit": NEWER, "state": "running", "previous": None,
                                  "asked_at": asked["asked_at"], "finished_at": None, "went_back": None, "tail": "",
                                  "seen": {NONCE: started_at}, "run": 1})
        self.assertEqual(self.status.stat().st_mode & 0o7777, 0o644)
        self.assertEqual([path.name for path in self.opt.iterdir()], ["release.json"])
        self.assertNotIn(NONCE, done.stdout + done.stderr)
        self.asks(json.dumps(request(asked_at=asked["asked_at"] + 1, nonce="8d" * 16)).ljust(4096))
        self.assertEqual(self.begin().returncode, 0)
        self.before()
        self.asks(json.dumps(request(person=MARK)).ljust(4097))
        self.refused(self.begin(), "the request was longer than 4096 bytes")

    def test_no_request(self) -> None:
        for there in (True, False):
            if not there:
                self.release.rmdir()
            done = self.begin()
            self.assertEqual((done.returncode, done.stdout, done.stderr), (4, "", "There's no request.\n"))
            self.assertFalse(self.status.exists(), "no status for a request that never was")

    def test_what_lies_there_is_not_followed_and_is_taken_away(self) -> None:
        elsewhere = self.tmp / "elsewhere"
        (elsewhere / "release").mkdir(parents=True)
        good = elsewhere / "release" / "request.json"
        good.write_text(json.dumps(request()), encoding="utf-8")

        self.before()
        self.file.symlink_to(good)
        self.refused(self.begin(), "the request could not be opened as a file (a link is not followed)")
        self.assertTrue(good.exists())

        self.release.rmdir()
        self.release.symlink_to(elsewhere / "release")
        self.assertTrue(self.file.exists(), "through the link there is a request")
        done = self.begin()
        self.assertEqual((done.returncode, done.stdout), (4, ""), done.stderr)
        self.assertEqual(done.stderr, "Refused: `release` in the service's directory was no directory (a link is not "
                                      "followed); it was taken away. It names no request (no nonce of its pattern): "
                                      "the status is left as it was.\n")
        self.assertFalse(os.path.lexists(self.release), "the link is what went")
        self.assertTrue(good.exists())
        self.assertEqual((self.said()["state"], self.said()["nonce"], self.said()["commit"]), ("done", "1a" * 16, "2b" * 20))

        self.release.write_text(MARK, encoding="utf-8")
        self.assertEqual(self.begin().returncode, 4)
        self.assertFalse(os.path.lexists(self.release))

        shutil.rmtree(self.var / "service")
        (self.var / "service").symlink_to(elsewhere)
        self.assertTrue(self.file.exists())
        written = self.status.read_bytes()
        done = self.begin()
        self.assertEqual((done.returncode, done.stdout), (3, ""), done.stderr)
        self.assertRegex(done.stderr, r"^Failed: \S+/var/service cannot be opened as a directory, and a link is not "
                                      r"followed \(NotADirectoryError\): no request is taken from there\.\n$")
        self.assertTrue((self.var / "service").is_symlink())
        self.assertTrue(good.exists(), "nothing is taken away through a link")
        self.assertEqual(self.status.read_bytes(), written)

    def test_what_is_no_regular_file_with_one_name(self) -> None:
        self.before()
        self.file.mkdir()
        self.refused(self.begin(), "the request was not a regular file")
        os.mkfifo(self.file)
        self.refused(self.begin(), "the request was not a regular file")
        self.asks(request(person=MARK))
        os.link(self.file, self.release / "second-name")
        self.refused(self.begin(), "the request's file had a second name")
        self.assertTrue((self.release / "second-name").exists(), "only the request's own entry goes")

    def test_what_cannot_be_taken_away_is_moved_aside(self) -> None:
        self.before()
        self.file.mkdir()
        (self.file / "inside").write_text(MARK, encoding="utf-8")
        done = self.begin()
        self.assertEqual((done.returncode, done.stdout), (4, ""), done.stderr)
        self.assertFalse(os.path.lexists(self.file), "the request's own name is free again")
        (aside,) = list(self.release.iterdir())
        self.assertRegex(aside.name, r"^request\.json\.moved-aside-by-root\.[0-9a-f]{16}$")
        self.assertEqual((aside / "inside").read_text(encoding="utf-8"), MARK, "nothing below it was touched")
        why = ("what lay under the request's name could not be taken away (a directory that is not empty); it was "
               f"moved aside in the same directory as `{aside.name}`")
        self.assertEqual(done.stderr, f"Refused: {why}. It names no request (no nonce of its pattern): the status "
                                      "is left as it was.\n")
        status = self.said()
        self.assertEqual((status["state"], status["nonce"], status["commit"], status["previous"]),
                         ("done", "1a" * 16, "2b" * 20, "3c" * 20))
        self.assertNotIn(MARK, done.stderr + self.status.read_text(encoding="ascii"))
        self.file.mkdir()
        (self.file / "inside").write_text(MARK, encoding="utf-8")
        self.assertEqual(self.begin().returncode, 4)
        self.assertEqual(len({path.name for path in self.release.iterdir()}), 2)
        self.assertFalse(os.path.lexists(self.file))
        self.asks(request())
        done = self.begin()
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, NEWER + "\n", ""))
        for made in ("a file", "a directory with something in it"):
            with self.subTest(made=made):
                if made == "a file":
                    self.asks(request(person=MARK))
                else:
                    self.file.mkdir()
                    (self.file / "inside").write_text(MARK, encoding="utf-8")
                written = self.status.read_bytes()
                self.release.chmod(0o555)
                try:
                    done = self.begin()
                finally:
                    self.release.chmod(0o755)
                self.assertEqual((done.returncode, done.stdout), (3, ""), done.stderr)
                self.assertRegex(done.stderr, r"^Failed: \S+/request\.json could neither be taken away nor moved aside "
                                              r"\(PermissionError\)\.\n$")
                self.assertTrue(os.path.lexists(self.file))
                self.assertEqual(self.status.read_bytes(), written)
                shutil.rmtree(self.file) if self.file.is_dir() else self.file.unlink()

    def test_whose_the_directories_and_the_file_are(self) -> None:
        self.asks(request())
        done = self.begin(os.getuid() + 1)
        self.assertEqual((done.returncode, done.stdout), (3, ""), done.stderr)
        self.assertIn("/var/service is not the service's user's directory: no request is taken from there", done.stderr)
        self.assertTrue(self.file.exists())
        self.assertFalse(self.status.exists())
        self.var.chmod(0o775)
        done = self.begin()
        self.assertEqual(done.returncode, 3, done.stderr)
        self.assertIn("/var is not root's own directory that nobody else can write", done.stderr)
        self.assertTrue(self.file.exists())
        self.var.chmod(0o755)
        moved = self.tmp / "another-disk"
        self.var.rename(moved)
        self.var.symlink_to(moved)
        done = self.begin()
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, NEWER + "\n", ""))
        self.assertFalse((moved / "service" / "release" / "request.json").exists())
        self.status.unlink()

        import importlib.util
        import stat as kinds

        spec = importlib.util.spec_from_file_location("release_files", self.program)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        real, names = os.fstat, ["request.json", "release", "service"]

        def others(which: str):
            seen = []

            def fstat(descriptor: int) -> object:
                found = real(descriptor)
                seen.append(found)
                directories = [one for one in seen if kinds.S_ISDIR(one.st_mode)]
                level = "request.json" if kinds.S_ISREG(found.st_mode) else (["var", "service", "release"] + [""] * 9)[len(directories) - 1]
                if level != which:
                    return found
                return mock.Mock(st_mode=found.st_mode, st_uid=found.st_uid + 1, st_nlink=found.st_nlink,
                                 st_size=found.st_size)
            return fstat

        for which, raised, why in (("request.json", module.Refused, "the request was not the service's user's file"),
                                   ("release", module.Refused, "the directory `release` was not the service's user's"),
                                   ("service", module.Failed, "is not the service's user's directory")):
            with self.subTest(which=which):
                self.asks(request())
                with mock.patch.object(module.os, "fstat", others(which)), self.assertRaises(raised) as caught:
                    module.take(str(self.var), names[::-1], os.getuid())
                self.assertIn(why, str(caught.exception))
                self.assertEqual(self.file.exists(), which == "service")
                self.file.unlink(missing_ok=True)

    def test_what_a_request_must_hold(self) -> None:
        now = int(time.time())
        five = "the request did not have exactly its five keys"
        cases = [
            (MARK, "the request was not JSON in UTF-8", None, ZEROS),
            (b"\xff\xfe" + MARK.encode(), "the request was not JSON in UTF-8", None, ZEROS),
            ("[" * 3000, "the request was not JSON in UTF-8", None, ZEROS),
            ([request(person=MARK)], "the request was not a JSON object", None, ZEROS),
            (json.dumps(MARK), "the request was not a JSON object", None, ZEROS),
            ({**request(), "more": MARK}, five, NONCE, NEWER),
            ({key: value for key, value in request().items() if key != "person"}, five, NONCE, NEWER),
            ({key: value for key, value in request().items() if key != "nonce"}, five, None, NEWER),
            ({MARK: 1}, five, None, ZEROS),
            ('{"format": 1, "commit": "%s", "commit": "%s", "nonce": "%s", "asked_at": %d, "person": 10}'
             % ("4d" * 20, NEWER, NONCE, now), five, NONCE, NEWER),
        ]
        for value in (2, "1", True, 1.0, None):
            cases.append((request(format=value), "the request's format was not 1", NONCE, NEWER))
        for value in (NEWER[:39], NEWER + "5", NEWER.upper(), NEWER + "\n", " " + NEWER, MARK, 5, None, [NEWER]):
            cases.append((request(commit=value), "the request's commit was not the 40 digits of a commit's name", NONCE, ZEROS))
        for value in (NONCE[:31], NONCE + "7", NONCE.upper(), NONCE + "\n", MARK, 7, None):
            cases.append((request(nonce=value), "the request's nonce was not 32 hexadecimal digits", None, NEWER))
        for value in (float(now), str(now), True, None, [now]):
            cases.append((request(asked_at=value), "the request's time of asking was not a whole number of seconds", NONCE, NEWER))
        for value in (0, -10, "10", True, 10.5, None, MARK):
            cases.append((request(person=value), "the request's person was not a person's number", NONCE, NEWER))
        cases += [
            (request(asked_at=now - 700), "the request was asked more than 600 seconds ago", NONCE, NEWER),
            (request(asked_at=now + 200), "the request's time of asking was more than 60 seconds ahead of this "
                                          "machine's clock", NONCE, NEWER),
        ]
        for content, why, nonce, commit in cases:
            with self.subTest(why=why, content=str(content)[:60]):
                self.before()
                self.asks(content)
                self.refused(self.begin(), why, nonce=nonce, commit=commit)

    def test_a_request_is_taken_up_once(self) -> None:
        now = int(time.time())
        self.asks(request(asked_at=now - 5))
        self.assertEqual(self.begin().returncode, 0)
        self.assertFalse(os.path.lexists(self.file))
        self.assertEqual(self.files("end", self.status, "done", "--old", "3c" * 20, "--say", "made up").returncode, 0)
        again = "Refused: root has seen the request's nonce before; the status is left as it was.\n"
        ended = self.status.read_bytes()
        for content in (request(asked_at=now - 5), request(asked_at=now - 1), request(format=2),
                        {**request(), "more": MARK}, request(asked_at=now - 4000)):
            self.asks(content)
            done = self.begin()
            self.assertEqual((done.returncode, done.stdout, done.stderr), (4, "", again), content)
            self.assertEqual(self.status.read_bytes(), ended, "byte for byte")
            self.assertFalse(os.path.lexists(self.file))
        self.asks(request(format=2, nonce="9e" * 16))
        self.assertEqual(self.begin().returncode, 4)
        self.assertEqual((self.said()["state"], self.said()["nonce"]), ("refused", "9e" * 16))
        self.asks(request(format=2, nonce="x"))
        self.assertEqual(self.begin().returncode, 4)
        self.assertEqual((self.said()["state"], self.said()["nonce"]), ("refused", "9e" * 16))
        self.assertEqual(self.said()["asked_at"], now - 5)
        self.asks(request(asked_at=now - 300, nonce="8d" * 16))
        self.assertEqual(self.begin().returncode, 0)
        self.assertEqual((self.said()["nonce"], self.said()["asked_at"], self.said()["previous"]),
                         ("8d" * 16, now - 300, "3c" * 20))
        self.assertEqual(self.files("end", self.status, "failed", "--say", "made up").returncode, 0)
        self.assertEqual(self.files("begin", self.status, "--commit", NEWER).returncode, 0)
        self.assertEqual((self.said()["nonce"], self.said()["asked_at"]), (None, now - 300))

    def test_root_remembers_the_nonces_it_has_seen(self) -> None:
        now, first, second = int(time.time()), "1b" * 16, "2c" * 16

        def done(nonce: str) -> dict:
            asked = request(nonce=nonce, asked_at=now - 5)
            self.asks(asked)
            self.assertEqual(self.begin().returncode, 0)
            self.assertEqual(self.files("end", self.status, "done", "--old", OLDER, "--say", "made up").returncode, 0)
            return asked

        def put_back(asked: dict) -> None:
            written = self.status.read_bytes()
            for content in (asked, {**asked, "format": 2}, {**asked, "more": MARK}):
                self.asks(content)
                taken = self.begin()
                self.assertEqual((taken.returncode, taken.stdout, taken.stderr),
                                 (4, "", "Refused: root has seen the request's nonce before; the status is left as it was.\n"))
                self.assertFalse(os.path.lexists(self.file))
                self.assertEqual(self.status.read_bytes(), written, "byte for byte")

        asked = done(first)
        done(second)
        self.assertEqual(list(self.said()["seen"]), [first, second])
        put_back(asked)
        self.status.unlink()
        asked = done(first)
        self.assertEqual(self.files("begin", self.status, "--commit", NEWER).returncode, 0)
        self.assertEqual(self.files("end", self.status, "done", "--old", OLDER, "--say", "made up").returncode, 0)
        self.assertEqual((self.said()["nonce"], list(self.said()["seen"])), (None, [first]))
        put_back(asked)
        self.status.unlink()
        asked = done(first)
        self.asks({key: value for key, value in request(person=MARK).items() if key != "nonce"})
        self.assertEqual(self.begin().returncode, 4)
        self.assertEqual((self.said()["nonce"], list(self.said()["seen"])), (first, [first]), "no status for it")
        put_back(asked)
        self.asks(request(nonce="3d" * 16, person=0))
        self.assertEqual(self.begin().returncode, 4)
        put_back(request(nonce="3d" * 16))

        def status_seen(seen: object, **more: object) -> None:
            self.before(state="done", seen=seen, **more)

        for at in (now - 650, now + 650, now - 680, now + 680, now - 10 ** 6, now + 10 ** 6):
            with self.subTest(seen_at=at - now):
                status_seen({first: at})
                put_back(request(nonce=first))
                self.assertEqual(self.said()["seen"], {first: at})
        for started_at in (now - 30, now - 1000, now - 10 ** 6):
            with self.subTest(started_at=started_at - now):
                status_seen(None, nonce=first, started_at=started_at)
                self.asks(request(nonce=first))
                self.assertEqual(self.begin().returncode, 4)
        status_seen({first: str(now), MARK: now, second: True, "4e" * 16: now - 1}, nonce=first, started_at=now)
        self.asks(request(nonce=first))
        self.assertEqual(self.begin().returncode, 0)
        self.assertEqual(list(self.said()["seen"]), ["4e" * 16, first])
        self.assertNotIn(MARK, self.status.read_text(encoding="ascii"))
        many = {f"{number:032x}": now - 300 + number for number in range(250)}
        ahead = "5f" * 16
        status_seen({**dict(list(many.items())[:5]), ahead: now + 86400, **dict(list(many.items())[5:])})
        self.asks(request(nonce=first))
        self.assertEqual(self.begin().returncode, 0)
        kept = self.said()["seen"]
        self.assertEqual(list(kept), [f"{number:032x}" for number in range(11, 250)] + [first])
        self.assertNotIn(ahead, kept)
        for pushed_out in (f"{10:032x}", ahead):
            self.asks(request(nonce=pushed_out))
            self.assertEqual(self.begin().returncode, 0, "pushed out by newer ones: taken up")
            self.assertEqual(self.said()["nonce"], pushed_out)
        self.assertEqual(list(self.said()["seen"])[-2:], [f"{10:032x}", ahead])

    def test_the_largest_status_is_one_the_service_takes(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("release_files", self.program)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.SEEN_KEPT, 240)
        self.assertFalse(hasattr(module, "SEEN_SECONDS"), "kept by number, not by age (S-1)")
        self.assertIn("\n        sleep 3\n", (HERE / "release.sh").read_text(encoding="utf-8"))
        self.assertGreater(module.SEEN_KEPT, (module.MAX_AGE_SECONDS + module.MAX_AHEAD_SECONDS) // 3)
        now = int(time.time())
        said = self.tmp / "said"
        said.write_text("\U0001F600" * 5000, encoding="utf-8")
        self.before(state="running", seen={f"{number:032x}": now - 600 + number for number in range(300)},
                    previous="3c" * 20, nonce="1a" * 16, commit="2b" * 20)
        self.assertEqual(self.files("end", self.status, "failed", "--went-back", "yes", "--output", said).returncode, 0)
        status = self.said()
        self.assertEqual((len(status["seen"]), len(status["tail"])), (240, 4000))
        size = self.status.stat().st_size
        self.assertGreater(size, 60000)
        self.assertLessEqual(size, 64 * 1024)

    def test_the_clock_to_the_second(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("release_files", self.program)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        def judged(asked_at: int, *seen: str) -> str:
            try:
                return "taken" if module.judged(json.dumps(request(asked_at=asked_at)).encode(), 5000,
                                                dict.fromkeys(seen, 4990)) else ""
            except module.Refused as refused:
                self.assertEqual((refused.nonce, refused.commit), (NONCE, NEWER))
                return str(refused)

        self.assertEqual(judged(4400), "taken")
        self.assertIn("more than 600 seconds ago", judged(4399))
        self.assertEqual(judged(5060), "taken")
        self.assertIn("more than 60 seconds ahead", judged(5061))
        self.assertEqual(judged(4500, "8d" * 16), "taken")
        self.assertIn("taken up before", judged(5000, NONCE))
        self.assertIn("taken up before", judged(5000, "8d" * 16, NONCE))
        self.assertEqual(module.MAX_REQUEST_BYTES, 4096)

    def test_root_counts_the_runs_it_began(self) -> None:
        self.before(run=None)
        self.assertNotIn("run", self.said())
        self.assertEqual(self.files("begin", self.status, "--commit", NEWER).returncode, 0)
        self.assertEqual((self.said()["state"], self.said()["run"]), ("running", 1))
        self.assertEqual(self.files("end", self.status, "done", "--old", NEWER).returncode, 0)
        self.assertEqual((self.said()["state"], self.said()["run"]), ("done", 1))
        self.asks(request(commit=NEWER, nonce="5e" * 16))
        self.assertEqual(self.begin().returncode, 0)
        self.assertEqual((self.said()["state"], self.said()["run"]), ("running", 2))
        self.assertEqual(self.files("stale", self.status).returncode, 0)
        self.assertEqual((self.said()["state"], self.said()["run"]), ("failed", 2))
        self.asks(request(commit=NEWER, nonce="6f" * 16, asked_at=1))
        self.assertEqual(self.begin().returncode, 4)
        self.assertEqual((self.said()["state"], self.said()["run"]), ("refused", 2))
        self.assertEqual(self.files("begin", self.status, "--commit", NEWER).returncode, 0)
        self.assertEqual(self.files("end", self.status, "failed", "--went-back", "yes").returncode, 0)
        self.assertEqual((self.said()["state"], self.said()["run"]), ("failed", 3))
        self.before(run=-1)
        self.assertEqual(self.files("begin", self.status, "--commit", NEWER).returncode, 0)
        self.assertEqual(self.said()["run"], 1)

    def test_a_request_that_passes_and_is_refused_all_the_same(self) -> None:
        for words, why in ((("--installed", NEWER), "the request was for the version that is installed already. To install "
                            "it again, use a terminal: sudo console-admin install"),
                           (("--why-not", "made up: no record here"), "made up: no record here")):
            with self.subTest(words=words):
                self.before(run=3)
                self.asks(request(commit=NEWER))
                done = self.files("begin", self.status, "--request", self.var, self.file, os.getuid(), *words)
                status = self.refused(done, why, nonce=NONCE, commit=NEWER)
                self.assertEqual((status["run"], list(status["seen"])), (3, [NONCE]))
        self.before(run=3)
        self.asks(request(commit=NEWER))
        done = self.files("begin", self.status, "--request", self.var, self.file, os.getuid(), "--installed", "4d" * 20)
        self.assertEqual((done.returncode, done.stdout, self.said()["run"]), (0, NEWER + "\n", 4))

    def test_how_a_run_ends(self) -> None:
        older = "3c" * 20
        said = self.tmp / "said"
        said.write_text("made up: the beginning\n" + "界" * 5000 + "\nmade up: the last line\n", encoding="utf-8")
        kept = ("界" * 5000 + "\nmade up: the last line\n")[-4000:]
        self.before(previous=older)
        self.assertEqual(self.files("begin", self.status, "--commit", NEWER).returncode, 0)
        running = self.said()
        self.assertEqual((running["state"], running["nonce"], running["commit"], running["previous"], running["tail"]),
                         ("running", None, NEWER, older, ""))
        done = self.files("end", self.status, "done", "--old", "4d" * 20, "--output", said)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
        status = self.said()
        self.assertEqual((status["state"], status["previous"], status["went_back"], status["tail"]),
                         ("done", "4d" * 20, None, kept))
        self.assertEqual(len(status["tail"]), 4000)
        self.assertGreaterEqual(status["finished_at"], status["started_at"])
        self.assertEqual((status["commit"], status["started_at"]), (NEWER, running["started_at"]))
        self.files("begin", self.status, "--commit", NEWER)
        self.files("end", self.status, "done", "--old", NEWER, "--output", said)
        self.assertEqual((self.said()["state"], self.said()["previous"]), ("done", "4d" * 20))
        for words, went_back in ((("--went-back", "yes"), True), (("--went-back", "no"), False), ((), None)):
            self.files("begin", self.status, "--commit", "6f" * 20)
            done = self.files("end", self.status, "failed", *words, "--output", said)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual((self.said()["state"], self.said()["went_back"], self.said()["previous"], self.said()["commit"]),
                             ("failed", went_back, "4d" * 20, "6f" * 20))
        self.asks(request())
        self.assertEqual(self.begin().returncode, 0)
        self.files("end", self.status, "refused", "--say", "Refused: made up.")
        self.assertEqual((self.said()["state"], self.said()["nonce"], self.said()["tail"]), ("refused", NONCE, "Refused: made up."))
        self.assertEqual([path.name for path in self.opt.iterdir()], ["release.json"])
        written = self.status.read_bytes()
        done = self.files("end", self.status, "done", "--old", older, "--output", said)
        self.assertEqual((done.returncode, done.stdout), (3, ""))
        self.assertIn("does not say that this run is running: it is not written over", done.stderr)
        self.assertEqual(self.status.read_bytes(), written)
        self.files("begin", self.status, "--commit", NEWER)
        self.assertEqual(self.files("end", self.status, "failed", "--output", self.tmp / "no-such-file").returncode, 0)
        self.assertEqual(self.said()["tail"], "(what the installer printed could not be read: FileNotFoundError)")

    def test_every_status_is_one_the_service_takes(self) -> None:
        said = self.tmp / "said"
        said.write_text("\U0001F600" * 5000, encoding="utf-8")
        seen, largest = set(), 0
        for from_page in (True, False):
            for state, words in (("running", None), ("done", ("--old", "4d" * 20)), ("failed", ("--went-back", "yes")),
                                 ("failed", ("--went-back", "no")), ("failed", ()), ("refused", ("--say", "Refused: made up."))):
                if from_page:
                    nonce = f"{len(seen) + 1:032x}"
                    self.asks(request(asked_at=int(time.time()), nonce=nonce))
                    self.assertEqual(self.begin().returncode, 0)
                else:
                    self.assertEqual(self.files("begin", self.status, "--commit", NEWER).returncode, 0)
                if words is not None:
                    output = () if "--say" in words else ("--output", said)
                    self.assertEqual(self.files("end", self.status, state, *words, *output).returncode, 0)
                status = self.said()
                self.assertEqual((status["state"], status["nonce"]), (state, nonce if from_page else None))
                self.assertIsInstance(status["started_at"], int)
                self.assertEqual(status["finished_at"] is None, state == "running")
                seen.add((from_page, state, status["went_back"]))
                largest = max(largest, self.status.stat().st_size)
                if words is not None and "--say" not in words:
                    self.assertEqual(len(status["tail"]), 4000)
        self.assertEqual(len(seen), 12)
        self.assertGreater(largest, 48000, "the longest tail there can be, and still a file the service takes")
        self.asks(request(nonce="7a" * 16, format=2))
        self.assertEqual(self.begin().returncode, 4)
        self.assertEqual((self.said()["state"], self.said()["nonce"]), ("refused", "7a" * 16))
        self.files("begin", self.status, "--commit", NEWER)
        self.assertEqual(self.files("stale", self.status).returncode, 0)
        self.assertEqual((self.said()["state"], self.said()["went_back"]), ("failed", None))

    def test_a_run_that_died(self) -> None:
        self.assertEqual(self.files("stale", self.status).returncode, 0)
        self.assertFalse(self.status.exists())
        for state in ("done", "failed", "refused"):
            written = self.before(state=state)
            done = self.files("stale", self.status)
            self.assertEqual((done.returncode, done.stderr), (0, ""))
            self.assertEqual(self.said(), written)
        self.before(state="running", finished_at=None, tail="")
        done = self.files("stale", self.status)
        self.assertEqual((done.returncode, done.stdout), (0, ""))
        self.assertIn("It now says failed", done.stderr)
        status = self.said()
        self.assertLess(abs(status.pop("finished_at") - time.time()), 60)
        said = status.pop("tail")
        self.assertIn("ended without saying how", said)
        self.assertTrue(said.endswith(f"in place now: cat {self.opt}/app/VERSION."), said)
        self.assertEqual(layout()["RELEASE_STATUS"], f"{layout()['OPT']}/release.json")
        self.assertEqual(status, {"format": 1, "nonce": "1a" * 16, "commit": "2b" * 20, "state": "failed",
                                  "previous": "3c" * 20, "asked_at": 1000, "started_at": 1001, "went_back": None,
                                  "seen": {}, "run": 0})

    def test_a_status_that_cannot_be_written_and_one_that_is_not_as_written(self) -> None:
        self.status.write_text(json.dumps({"previous": MARK, "asked_at": "1000", "state": "done", "more": MARK}),
                               encoding="ascii")
        asked = request()
        self.asks(asked)
        self.assertEqual(self.begin().returncode, 0)
        self.assertEqual((self.said()["previous"], self.said()["asked_at"], len(self.said())), (None, asked["asked_at"], 12))
        self.assertNotIn(MARK, self.status.read_text(encoding="ascii"))
        self.status.write_text("made up, and no JSON", encoding="ascii")
        self.assertEqual(self.files("begin", self.status, "--commit", NEWER).returncode, 0)
        self.assertEqual(self.said()["state"], "running")
        written = self.status.read_bytes()
        self.asks(request(asked_at=int(time.time()) + 5))
        self.opt.chmod(0o555)
        self.addCleanup(self.opt.chmod, 0o755)
        done = self.begin()
        self.assertEqual((done.returncode, done.stdout), (3, ""), done.stderr)
        self.assertRegex(done.stderr, r"^Failed: the status \S+/release\.json could not be written \(PermissionError\)\.\n$")
        self.assertFalse(self.file.exists())
        self.assertEqual((self.status.read_bytes(), [path.name for path in self.opt.iterdir()]), (written, ["release.json"]))

    def test_called_wrongly(self) -> None:
        for words in (("begin", self.status), ("begin", self.status, "--commit", NEWER[:39]),
                      ("begin", self.status, "--commit", NEWER, "--request", self.var, self.file, 1),
                      ("begin", "release.json", "--commit", NEWER),
                      ("begin", self.status, "--request", self.var, self.tmp / "elsewhere" / "a" / "b" / "c", 1),
                      ("begin", self.status, "--request", self.var, self.var / "service" / "request.json", 1),
                      ("begin", self.status, "--request", self.var, self.var / "service" / ".." / "request.json", 1),
                      ("begin", self.status, "--request", self.var, self.file, "-1"),
                      ("begin", self.status, "--request", self.var, self.file, "made-up"),
                      ("begin", self.status, "--req", self.var, self.file, 1),
                      ("end", self.status), ("end", self.status, "running"), ("end", self.status, "done", "--old", MARK),
                      ("end", self.status, "failed", "--went-back", "perhaps"),
                      ("end", self.status, "failed", "--say", "a", "--output", "b"), ("made-up", self.status), ()):
            with self.subTest(words=words[:4]):
                self.asks(request())
                done = self.files(*words)
                self.assertEqual((done.returncode, done.stdout), (2, ""), done.stderr)
                self.assertTrue(self.file.exists())
                self.assertFalse(self.status.exists())


STAND_IN_INSTALLER = r"""#!/bin/bash
at="$ZCB_TEST_MACHINE"
mkdir -p "$at/calls"
call="$at/calls/$(ls "$at/calls" | wc -l)"
mkdir "$call"
printf '%s\0' "$@" > "$call/words"
env -0 > "$call/environment"
printf '%s' "$0" > "$call/script"
. "$(dirname "$0")/layout.sh"
if [ /dev/fd/9 -ef "$LOCK" ] && ! flock -n "$LOCK" true; then echo held > "$call/lock"; else echo free > "$call/lock"; fi
version="$2"
echo "made up: the installer of ${version:0:12} begins"
# The run that started this is release.sh, by way of `timeout`.
starter="$PPID"; if [ "$(cat "/proc/$starter/comm")" = timeout ]; then starter="$(awk '{print $4}' "/proc/$starter/stat")"; fi
if [ -e "$at/ended-$version" ]; then kill -s "$(cat "$at/ended-$version")" "$starter"; exit 0; fi
# Does not end: waits (TERM ends it), or with the word "deaf" ignores TERM as well.
if [ -e "$at/hangs-$version" ]; then
    if [ "$(cat "$at/hangs-$version")" = deaf ]; then trap '' TERM; fi
    echo "made up: ${version:0:12} waits"; /usr/bin/sleep 60 & wait; exit 0
fi
echo "made up: and says this on standard error" >&2
if [ -e "$at/fails-$version" ]; then echo "made up: ${version:0:12} does not install"; exit 7; fi
mv "$at/opt/coding-wand-console/app/deploy" "$call/the-program-before"
echo "$version" > "$at/opt/coding-wand-console/app/VERSION"
echo "made up: ${version:0:12} is installed"
"""
OLDER = "4d" * 20
RECORD = ["--host", HOST, "--bot-user", "made-up-user", "--repo", "/srv/made-up-work/repo", "--venv",
          "/srv/made-up-work/repo/.venv", "--bot-config", "/srv/made up dir/config.env"]


class Release(unittest.TestCase):

    @classmethod
    def setUpClass(cls) -> None:
        if os.getuid() == 0:
            raise unittest.SkipTest("these tests play root; they are not for root")
        cls.tmp = Path(tempfile.mkdtemp(prefix="zcb-console-release-test."))
        cls.addClassCleanup(shutil.rmtree, cls.tmp, ignore_errors=True)
        cls.places = layout()
        (cls.tmp / "stubs").mkdir()
        (cls.tmp / "root-stubs").mkdir()
        (cls.tmp / "root-stubs" / "id").write_text(f"""#!/bin/bash
case "$*" in
    -u) echo 0 ;;
    "-u {cls.places['SERVICE_USER']}") if [ -e "$ZCB_TEST_MACHINE/no-service-user" ]; then exit 1; fi; /usr/bin/id -u ;;
    *) exec /usr/bin/id "$@" ;;
esac
""", encoding="utf-8")
        (cls.tmp / "root-stubs" / "id").chmod(0o755)
        (cls.tmp / "root-stubs" / "sleep").write_text(f"""#!/bin/bash
lock="$ZCB_TEST_MACHINE{cls.places['LOCK']}"
if /usr/bin/flock -n "$lock" /usr/bin/true; then held=free; else held=held; fi
echo "$* $held" >> "$ZCB_TEST_MACHINE/slept"
""", encoding="utf-8")
        (cls.tmp / "root-stubs" / "sleep").chmod(0o755)
        cls.files = {**installer_for_tests(cls.tmp), "deploy/console/install.sh": STAND_IN_INSTALLER.encode("utf-8")}
        cls.machines = 0

    def place(self, machine: Path, name: str) -> Path:
        return machine / self.places[name].lstrip("/")

    def machine(self, *, record: list[str] | None = RECORD, old: str | None = OLDER) -> Path:
        type(self).machines += 1
        machine = self.tmp / f"machine-{self.machines}"
        for made in ("run", "etc/nginx/sites-enabled", "opt/coding-wand-console/app"):
            (machine / made).mkdir(parents=True)
        self.place(machine, "REQUEST").parent.mkdir(parents=True)
        self.place(machine, "VAR").chmod(0o755)
        if old is not None:
            (self.place(machine, "OPT") / "app" / "VERSION").write_text(old + "\n", encoding="utf-8")
        if record is not None:
            self.place(machine, "INSTALL_ARGS").write_bytes(b"".join(word.encode("utf-8") + b"\0" for word in record))
        return machine

    def release(self, machine: Path, *words: str, **environment: str) -> subprocess.CompletedProcess:
        app = self.place(machine, "OPT") / "app"
        if not (app / "deploy").exists():
            for name, content in self.files.items():
                (app / name).parent.mkdir(parents=True, exist_ok=True)
                (app / name).write_bytes(content)
        return run(["bash", str(app / "deploy" / "console" / "release.sh"), *words],
                   env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "ZCB_TEST_MACHINE": str(machine),
                        "MADE_UP_OF_THE_CALLER": MARK, **environment})

    def asks(self, machine: Path, **changed: object) -> dict:
        asked = request(**changed)
        self.place(machine, "REQUEST").write_text(json.dumps(asked), encoding="utf-8")
        return asked

    def said(self, machine: Path) -> dict:
        return as_the_service_takes_it(self.place(machine, "RELEASE_STATUS"))

    def calls(self, machine: Path) -> list[dict]:
        found = []
        for number in range(len(list((machine / "calls").iterdir())) if (machine / "calls").exists() else 0):
            call = machine / "calls" / str(number)
            found.append({"words": (call / "words").read_bytes().decode("utf-8").split("\0")[:-1],
                          "environment": dict(item.split("=", 1) for item in
                                              (call / "environment").read_bytes().decode("utf-8").split("\0")[:-1]),
                          "script": Path((call / "script").read_text(encoding="utf-8")),
                          "lock": (call / "lock").read_text(encoding="utf-8").strip()})
        return found

    def slept(self, machine: Path) -> list[str]:
        noted = machine / "slept"
        found = noted.read_text(encoding="utf-8").splitlines() if noted.exists() else []
        noted.unlink(missing_ok=True)
        return found

    def nothing_is_left(self, machine: Path) -> None:
        self.assertEqual([path.name for path in (machine / "run").iterdir()], [Path(self.places["LOCK"]).name])
        self.assertFalse(os.path.lexists(self.place(machine, "REQUEST")))
        self.assertEqual(sorted(path.name for path in self.place(machine, "OPT").iterdir()),
                         ["app", "install.args", "release.json"])

    def test_a_request_from_the_page(self) -> None:
        machine = self.machine()
        asked = self.asks(machine)
        done = self.release(machine, "--request")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        status = self.said(machine)
        self.assertGreaterEqual(status.pop("finished_at"), status.pop("started_at"))
        tail = status.pop("tail")
        self.assertEqual(list(status.pop("seen")), [NONCE])
        self.assertEqual(status, {"format": 1, "nonce": NONCE, "commit": NEWER, "state": "done", "previous": OLDER,
                                  "asked_at": asked["asked_at"], "went_back": None, "run": 1})
        said = (f"made up: the installer of {NEWER[:12]} begins\nmade up: and says this on standard error\n"
                f"made up: {NEWER[:12]} is installed\n")
        self.assertEqual(tail, said)
        self.assertIn(said, done.stdout)
        self.assertIn(f"Version {NEWER[:12]} is installed.", done.stdout)
        (call,) = self.calls(machine)
        self.assertEqual(call["words"], ["--version", NEWER, *RECORD, "--no-site"])
        self.assertEqual((call["script"].parent.parent, call["script"].name), (machine / "run", "install.sh"))
        self.assertRegex(call["script"].parent.name, r"^zcb-console-release\.\w{6}$")
        self.assertEqual(call["lock"], "held")
        self.assertEqual(set(call["environment"]) - {"PWD", "SHLVL", "_", "OLDPWD"},
                         {"PATH", "ZCB_TEST_MACHINE", "ZCB_TEST_PHONE_PORT"})
        self.assertIn('    env -i PATH="$PATH" /bin/bash "$COPY/install.sh" --version "$version" "${RECORDED[@]}" "$@" "${SITE[@]}" \\\n',
                      (HERE / "release.sh").read_text(encoding="utf-8"))
        self.nothing_is_left(machine)
        self.assertFalse((self.place(machine, "OPT") / "app" / "deploy").exists(),
                         "the stand-in took the program away, and the run ended well from its copy")
        self.assertNotIn(NONCE, done.stdout + done.stderr)
        self.assertEqual(self.slept(machine), ["3 free"], "every run a request started pauses, the lock given back")

        self.place(machine, "NGINX_LINK").symlink_to("/made-up/site")
        self.asks(machine, commit=OLDER, asked_at=asked["asked_at"] + 1, nonce="8d" * 16)
        done = self.release(machine, "--request")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.calls(machine)[1]["words"], ["--version", OLDER, *RECORD])
        self.assertEqual((self.said(machine)["state"], self.said(machine)["commit"], self.said(machine)["previous"]),
                         ("done", OLDER, NEWER))

    def test_a_version_that_does_not_install(self) -> None:
        machine = self.machine()
        (machine / f"fails-{NEWER}").write_text("", encoding="utf-8")
        self.asks(machine)
        done = self.release(machine, "--request")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        first, back = self.calls(machine)
        self.assertEqual(first["words"], ["--version", NEWER, *RECORD, "--no-site"])
        self.assertEqual(back["words"], ["--version", OLDER, *RECORD, "--no-site"], "the same line, the version before")
        self.assertEqual((first["lock"], back["lock"], first["script"]), ("held", "held", back["script"]))
        status = self.said(machine)
        self.assertEqual((status["state"], status["went_back"], status["commit"], status["nonce"], status["previous"]),
                         ("failed", True, NEWER, NONCE, None))
        self.assertEqual(status["tail"], f"made up: the installer of {NEWER[:12]} begins\nmade up: and says this on "
                                         f"standard error\nmade up: {NEWER[:12]} does not install\n")
        self.assertIn(f"made up: {OLDER[:12]} is installed", done.stdout)
        self.assertIn(f"Version {NEWER[:12]} was not installed. Version {OLDER[:12]} is in place again.", done.stdout)
        self.nothing_is_left(machine)
        self.assertEqual(self.slept(machine), ["3 free"])

        machine = self.machine()
        for version in (NEWER, OLDER):
            (machine / f"fails-{version}").write_text("", encoding="utf-8")
        self.asks(machine)
        done = self.release(machine, "--request")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual([call["words"][1] for call in self.calls(machine)], [NEWER, OLDER])
        status = self.said(machine)
        self.assertEqual((status["state"], status["went_back"], status["previous"]), ("failed", False, None))
        self.assertIn(f"{NEWER[:12]} does not install", status["tail"])
        self.assertIn(f"version {OLDER[:12]} could not be brought back either", done.stdout)
        self.nothing_is_left(machine)

    def test_the_version_that_is_there_already(self) -> None:
        machine = self.machine()
        before = {"format": 1, "nonce": None, "commit": OLDER, "state": "done", "previous": "3c" * 20,
                  "asked_at": 1000, "started_at": 1001, "finished_at": 1002, "went_back": None, "tail": "",
                  "seen": {}, "run": 5}
        self.place(machine, "RELEASE_STATUS").write_text(json.dumps(before), encoding="ascii")
        self.asks(machine, commit=OLDER)
        done = self.release(machine, "--request")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.calls(machine), [])
        status = self.said(machine)
        self.assertEqual((status["state"], status["nonce"], status["commit"], status["previous"], status["asked_at"],
                          status["run"]), ("refused", NONCE, OLDER, "3c" * 20, 1000, 5))
        self.assertIn("Refused: the request was for the version that is installed", status["tail"])
        self.assertEqual(self.slept(machine), ["3 free"])
        self.assertFalse(os.path.lexists(self.place(machine, "REQUEST")))
        for fails, state in ((False, "done"), (True, "failed")):
            with self.subTest(state=state):
                machine = self.machine()
                self.place(machine, "RELEASE_STATUS").write_text(json.dumps(before), encoding="ascii")
                if fails:
                    (machine / f"fails-{OLDER}").write_text("", encoding="utf-8")
                done = self.release(machine, "--version", OLDER)
                self.assertEqual(done.returncode, 1 if fails else 0, done.stdout + done.stderr)
                self.assertEqual([call["words"][1] for call in self.calls(machine)], [OLDER])
                status = self.said(machine)
                self.assertEqual((status["state"], status["went_back"], status["previous"], status["nonce"]),
                                 (state, None, "3c" * 20, None))
                self.assertEqual(self.slept(machine), [], "the owner's command does not pause")

    def test_an_installation_without_its_record_and_none_at_all(self) -> None:
        once = "Run the installer once from a terminal, and after that you can update this way: sudo bash "
        for record, old, why in ((None, OLDER, "this installation has no record of the words it was installed with"),
                                 ([], OLDER, "this installation has no record of the words it was installed with"),
                                 (RECORD, None, "no version of the console is installed here"),
                                 (RECORD, "made up, and no version", "no version of the console is installed here")):
            with self.subTest(why=why, record=record):
                machine = self.machine(record=record, old=old)
                self.asks(machine)
                done = self.release(machine, "--request")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(self.calls(machine), [], "no installer was run")
                status = self.said(machine)
                self.assertEqual((status["state"], status["nonce"], status["commit"], status["went_back"]),
                                 ("refused", NONCE, NEWER, None))
                self.assertIn(f"Refused: {why}", status["tail"])
                self.assertIn(f"Refused: {why}", done.stderr)
                self.assertEqual(once in status["tail"], old == OLDER, "what to do about a missing record")
                self.assertFalse(self.place(machine, "REQUEST").exists())
                self.assertEqual(self.slept(machine), ["3 free"], "refused: the pause, as for any request not taken up")
                self.assertEqual([path.name for path in (machine / "run").iterdir()], [Path(self.places["LOCK"]).name])
                written = self.place(machine, "RELEASE_STATUS").read_bytes()
                done = self.release(machine)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(f"Stopped: {why}", done.stderr)
                self.assertIn("Nothing was changed.", done.stderr)
                self.assertEqual((self.calls(machine), self.place(machine, "RELEASE_STATUS").read_bytes()), ([], written))
                self.assertEqual(self.slept(machine), [], "the owner's command does not pause")

    def test_a_request_that_is_refused_and_one_that_cannot_be_taken_away(self) -> None:
        machine = self.machine()
        self.asks(machine, asked_at=int(time.time()) - 700, person=MARK)
        done = self.release(machine, "--request")
        self.assertEqual((done.returncode, done.stdout), (0, ""), done.stderr)
        self.assertEqual(done.stderr, "Refused: the request's person was not a person's number.\n")
        self.assertEqual((self.said(machine)["state"], self.said(machine)["nonce"]), ("refused", NONCE))
        self.assertEqual(self.calls(machine), [])
        self.nothing_is_left(machine)
        self.assertEqual(self.slept(machine), ["3 free"])
        written = self.place(machine, "RELEASE_STATUS").read_bytes()
        done = self.release(machine, "--request")
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", "There's no request.\n"))
        self.assertEqual(self.place(machine, "RELEASE_STATUS").read_bytes(), written)
        self.assertEqual(self.slept(machine), ["3 free"])
        self.asks(machine, format=2)
        done = self.release(machine, "--request")
        self.assertEqual((done.returncode, self.place(machine, "RELEASE_STATUS").read_bytes()), (0, written), done.stderr)
        self.assertEqual(self.slept(machine), ["3 free"])
        request_file = self.place(machine, "REQUEST")
        request_file.mkdir()
        (request_file / "inside").write_text(MARK, encoding="utf-8")
        done = self.release(machine, "--request")
        self.assertEqual((done.returncode, done.stdout), (0, ""), done.stderr)
        self.assertRegex(done.stderr, r"^Refused: what lay under the request's name could not be taken away \(a directory "
                                      r"that is not empty\); it was moved aside in the same directory as "
                                      r"`request\.json\.moved-aside-by-root\.[0-9a-f]{16}`\. It names no request "
                                      r"\(no nonce of its pattern\): the status is left as it was\.\n$")
        self.assertFalse(os.path.lexists(request_file))
        self.assertEqual(self.place(machine, "RELEASE_STATUS").read_bytes(), written, "no status for it")
        self.assertEqual(self.calls(machine), [])
        self.assertEqual(self.slept(machine), ["3 free"])
        self.assertEqual([path.name for path in (machine / "run").iterdir()], [Path(self.places["LOCK"]).name])
        (machine / "own-stubs").mkdir()
        (machine / "own-stubs" / "sleep").write_text('#!/bin/bash\nexec /usr/bin/sleep "$@"\n', encoding="utf-8")
        (machine / "own-stubs" / "sleep").chmod(0o755)
        began = time.monotonic()
        done = self.release(machine, "--request")
        self.assertEqual((done.returncode, done.stderr), (0, "There's no request.\n"))
        self.assertGreaterEqual(time.monotonic() - began, 3.0)
        shutil.rmtree(machine / "own-stubs")
        written = self.place(machine, "RELEASE_STATUS").read_bytes()
        self.asks(machine)
        request_file.parent.chmod(0o555)
        try:
            done = self.release(machine, "--request")
        finally:
            request_file.parent.chmod(0o755)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("could neither be taken away nor moved aside", done.stderr)
        self.assertIn("Stopped: the request could not be taken up (release_files.py ended with 3; see its message above).", done.stderr)
        self.assertEqual((self.calls(machine), self.place(machine, "RELEASE_STATUS").read_bytes()), ([], written))
        self.assertEqual([path.name for path in (machine / "run").iterdir()], [Path(self.places["LOCK"]).name])
        self.assertEqual(self.slept(machine), ["3 free"])
        request_file.unlink()
        machine = self.machine()
        self.asks(machine)
        (machine / "no-service-user").write_text("", encoding="utf-8")
        done = self.release(machine, "--request")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"there's no user {self.places['SERVICE_USER']} on this machine", done.stderr)
        self.assertEqual(self.calls(machine), [])

    def test_a_run_that_died_is_said_to_have_failed(self) -> None:
        machine = self.machine()
        died = {"format": 1, "nonce": "1a" * 16, "commit": NEWER, "state": "running", "previous": None,
                "asked_at": 1000, "started_at": 1001, "finished_at": None, "went_back": None, "tail": ""}
        self.place(machine, "RELEASE_STATUS").write_text(json.dumps(died), encoding="ascii")
        done = self.release(machine, "--request")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        status = self.said(machine)
        self.assertEqual((status["state"], status["nonce"], status["commit"], status["went_back"]),
                         ("failed", "1a" * 16, NEWER, None))
        self.assertIn("ended without saying how", status["tail"])
        self.assertIsInstance(status["finished_at"], int)
        self.assertEqual(self.calls(machine), [])
        self.assertEqual(self.slept(machine), ["3 free"])

    def test_an_installer_that_does_not_end_is_ended_and_the_way_back_follows(self) -> None:
        for how, signal_name in (("waits", "TERM"), ("deaf", "KILL")):
            with self.subTest(how=how):
                machine = self.machine()
                (machine / f"hangs-{NEWER}").write_text(how, encoding="utf-8")
                self.asks(machine)
                started = time.monotonic()
                with signals_as_the_unit_has_them():
                    done = self.release(machine, "--request", ZCB_TEST_INSTALLER_SECONDS="2",
                                        ZCB_TEST_INSTALLER_GRACE_SECONDS="2")
                self.assertLess(time.monotonic() - started, 30)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                status = self.said(machine)
                self.assertEqual((status["state"], status["went_back"], status["commit"]), ("failed", True, NEWER))
                self.assertIn(f"The installer was still running after 2 seconds, so it was stopped ({signal_name}).", status["tail"])
                self.assertEqual([call["words"][1] for call in self.calls(machine)], [NEWER, OLDER])
                self.assertEqual((self.place(machine, "OPT") / "app" / "VERSION").read_text(encoding="utf-8").strip(), OLDER)
                self.nothing_is_left(machine)

    def test_a_run_that_is_ended_from_outside(self) -> None:
        for name, code in (("TERM", 143), ("INT", 130), ("HUP", 129)):
            with self.subTest(signal=name):
                machine = self.machine()
                (machine / f"ended-{NEWER}").write_text(name, encoding="utf-8")
                self.asks(machine)
                with signals_as_the_unit_has_them():
                    done = self.release(machine, "--request")
                self.assertEqual(done.returncode, code, done.stdout + done.stderr)
                self.assertEqual([path.name for path in (machine / "run").iterdir()], [Path(self.places["LOCK"]).name],
                                 "the copy under /run went with the run")
                self.assertEqual((self.said(machine)["state"], self.said(machine)["nonce"]), ("running", NONCE))
                done = self.release(machine, "--stopped")
                self.assertEqual((done.returncode, done.stdout), (0, ""), done.stderr)
                self.assertIn("It now says failed", done.stderr)
                status = self.said(machine)
                self.assertEqual((status["state"], status["nonce"], status["went_back"], list(status["seen"])),
                                 ("failed", NONCE, None, [NONCE]))
                self.assertIn("ended without saying how", status["tail"])
                self.assertEqual(len(self.calls(machine)), 1)
                written = self.place(machine, "RELEASE_STATUS").read_bytes()
                done = self.release(machine, "--stopped")
                self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
                self.assertEqual(self.place(machine, "RELEASE_STATUS").read_bytes(), written)
        import fcntl

        machine = self.machine()
        self.assertEqual(self.release(machine, "--version", NEWER).returncode, 0)
        running = json.loads(self.place(machine, "RELEASE_STATUS").read_text(encoding="ascii"))
        running.update(state="running", finished_at=None, tail="")
        self.place(machine, "RELEASE_STATUS").write_text(json.dumps(running), encoding="ascii")
        written = self.place(machine, "RELEASE_STATUS").read_bytes()
        with open(self.place(machine, "LOCK"), "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            began = time.monotonic()
            done = self.release(machine, "--stopped")
        self.assertLess(time.monotonic() - began, 5)
        self.assertEqual((done.returncode, done.stdout), (0, "Another run is at work, so the status isn't changed.\n"),
                         done.stderr)
        self.assertEqual(self.place(machine, "RELEASE_STATUS").read_bytes(), written)
        machine = self.machine()
        self.release(machine, "--help")
        done = self.release(machine, "--stopped")
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
        self.assertFalse(self.place(machine, "RELEASE_STATUS").exists())
        self.assertEqual(self.release(machine, "--stopped", "--request").returncode, 2)

    def test_the_owners_command(self) -> None:
        machine = self.machine(record=["--only-bot", *RECORD, "--public-address", "--only-bot"])
        recorded = [*RECORD, "--public-address", "--only-bot"]
        done = self.release(machine, "--version", NEWER)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.calls(machine)[-1]["words"], ["--version", NEWER, *recorded, "--only-bot", "--no-site"])
        status = self.said(machine)
        self.assertEqual((status["state"], status["nonce"], status["commit"], status["previous"], status["asked_at"]),
                         ("done", None, NEWER, OLDER, None))
        self.assertIn(f"made up: {NEWER[:12]} is installed", done.stdout)
        self.nothing_is_left(machine)
        done = self.release(machine, "--trial")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.calls(machine)[-1]["words"], ["--version", NEWER, *recorded, "--no-site"])
        self.assertEqual((self.said(machine)["state"], self.said(machine)["previous"]), ("done", OLDER))
        done = self.release(machine, "--only-bot")
        self.assertEqual(self.calls(machine)[-1]["words"], ["--version", NEWER, *recorded, "--only-bot", "--no-site"])
        (machine / f"fails-{OLDER}").write_text("", encoding="utf-8")
        done = self.release(machine, "--version", OLDER, "--trial")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual([call["words"] for call in self.calls(machine)[-2:]],
                         [["--version", OLDER, *recorded, "--no-site"], ["--version", NEWER, *recorded, "--only-bot", "--no-site"]])
        self.assertEqual((self.said(machine)["state"], self.said(machine)["went_back"], self.said(machine)["nonce"]),
                         ("failed", True, None))
        machine = self.machine()
        self.assertEqual(self.release(machine).returncode, 0)
        self.assertEqual(self.calls(machine)[-1]["words"], ["--version", OLDER, *RECORD, "--no-site"])
        self.assertEqual(self.release(machine, "--only-bot").returncode, 0)
        self.assertEqual(self.calls(machine)[-1]["words"], ["--version", OLDER, *RECORD, "--only-bot", "--no-site"])

    def test_a_word_added_to_the_record(self) -> None:
        machine = self.machine(record=[*RECORD, "--hide", "/srv/made-up-hidden"])
        done = self.release(machine, "--machines", "--hide", "/srv/made-up-other", "--hide", "/srv/made-up-hidden",
                            "--machines")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.calls(machine)[-1]["words"],
                         ["--version", OLDER, *RECORD, "--hide", "/srv/made-up-hidden", "--machines", "--hide",
                          "/srv/made-up-other", "--no-site"])
        (machine / f"fails-{NEWER}").write_text("", encoding="utf-8")
        done = self.release(machine, "--version", NEWER, "--machines")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual([call["words"] for call in self.calls(machine)[-2:]],
                         [["--version", NEWER, *RECORD, "--hide", "/srv/made-up-hidden", "--machines", "--no-site"],
                          ["--version", OLDER, *RECORD, "--hide", "/srv/made-up-hidden", "--no-site"]])
        for words in (("--hide",), ("--hide", ""), ("--hide", "--machines"), ("--machine",)):
            with self.subTest(words=words):
                self.assertEqual(self.release(machine, *words).returncode, 2)

    def test_a_console_without_a_bot(self) -> None:
        record = ["--no-bot", "--host", HOST, "--repo", "/srv/made-up-work/repo"]
        machine = self.machine(record=record)
        for word in ("--only-bot", "--trial"):
            done = self.release(machine, word)
            self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
            self.assertIn(f"Stopped: this console has no Bot of its own, so {word} has no meaning here. Leave it out. Nothing was changed.", done.stderr)
        self.assertEqual(self.calls(machine), [])
        self.assertFalse(self.place(machine, "RELEASE_STATUS").exists())
        done = self.release(machine, "--version", NEWER, "--machines", "--hide", "/srv/made-up-other")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual([call["words"] for call in self.calls(machine)],
                         [["--version", NEWER, *record, "--hide", "/srv/made-up-other", "--no-site"]])

    def test_what_it_is_given_is_looked_at_before_anything_runs(self) -> None:
        machine = self.machine()
        self.asks(machine)
        for words in (("--only-bot", "--trial"), ("--trial", "--trial"), ("--version",), ("--version", NEWER[:39]),
                      ("--version", NEWER.upper()), ("--version", NEWER + "\n"), ("--request", "--only-bot"),
                      ("--only-bot", "--request"), ("--host", HOST), ("--no-site",), (NEWER,)):
            with self.subTest(words=words):
                done = self.release(machine, *words)
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertRegex(done.stderr, r"^release\.sh: ")
        done = self.release(machine, "--help")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("sudo console-admin install [--version SHA] [--only-bot | --trial]", done.stdout)
        elsewhere = self.tmp / "made-up-checkout" / "deploy" / "console"
        elsewhere.mkdir(parents=True)
        for name in ("release.sh", "layout.sh"):
            (elsewhere / name).write_bytes(self.files[f"deploy/console/{name}"])
        done = run(["bash", str(elsewhere / "release.sh"), "--version", NEWER],
                   env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "ZCB_TEST_MACHINE": str(machine)})
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("Stopped: only root's own copy of the installed version may run release.sh", done.stderr)
        self.assertEqual((self.calls(machine), list((machine / "run").iterdir())), ([], []))
        (machine / "own-stubs").mkdir()
        (machine / "own-stubs" / "id").write_text('#!/bin/bash\nexec /usr/bin/id "$@"\n', encoding="utf-8")
        (machine / "own-stubs" / "id").chmod(0o755)
        for words in (("--request",), ("--version", NEWER), ()):
            done = self.release(machine, *words)
            self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
            self.assertIn("Stopped: run this as root: sudo console-admin install", done.stderr)
        self.assertEqual(self.calls(machine), [])
        self.assertTrue(self.place(machine, "REQUEST").exists())
        self.assertFalse(self.place(machine, "RELEASE_STATUS").exists())
        self.assertEqual(list((machine / "run").iterdir()), [])

    def test_one_run_at_a_time(self) -> None:
        import fcntl
        import threading

        machine = self.machine()
        lock = self.place(machine, "LOCK")
        with open(lock, "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            done = self.release(machine, "--version", NEWER)
            self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
            self.assertIn("Stopped: an installer, the uninstaller or another update is at work. Wait until it has ended. Nothing was changed.", done.stderr)
            self.assertEqual((self.calls(machine), [path.name for path in (machine / "run").iterdir()]), ([], [lock.name]))
            self.assertFalse(self.place(machine, "RELEASE_STATUS").exists())
            self.asks(machine)
            threading.Timer(1.0, fcntl.flock, (held, fcntl.LOCK_UN)).start()
            began = time.monotonic()
            done = self.release(machine, "--request")
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertGreater(time.monotonic() - began, 0.9)
            self.assertEqual((self.said(machine)["state"], [call["lock"] for call in self.calls(machine)]), ("done", ["held"]))
        machine = self.machine()
        lock = self.place(machine, "LOCK")
        self.release(machine, "--help")
        script = self.place(machine, "OPT") / "app" / "deploy" / "console" / "release.sh"
        text, count = re.subn(r"(?m)^LOCK_WAIT_SECONDS=600$", "LOCK_WAIT_SECONDS=1", script.read_text(encoding="utf-8"))
        self.assertEqual(count, 1)
        script.write_text(text, encoding="utf-8")
        self.asks(machine)
        with open(lock, "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            done = self.release(machine, "--request")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("has been at work for 1 seconds and hasn't ended. The request was not taken up.", done.stderr)
        self.assertTrue(self.place(machine, "REQUEST").exists())
        self.assertEqual((self.calls(machine), [path.name for path in (machine / "run").iterdir()]), ([], [lock.name]))
        self.assertFalse(self.place(machine, "RELEASE_STATUS").exists())


class WhatTheUnitsAssume(unittest.TestCase):
    def test_the_service_loads_no_ctypes(self) -> None:
        done = run([sys.executable, "-c",
                    "import sys, zcb_console.server, zcb_console.phone_api, zcb_console.bot_api, zcb_auth; "
                    "print(sorted(name for name in sys.modules if 'ctypes' in name))"],
                   env={"PYTHONPATH": str(REPO / "console"), "PATH": "/usr/bin:/bin"})
        self.assertEqual(done.stdout.strip(), "[]", done.stderr)

    def test_the_service_starts_as_the_unit_starts_it(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zcb-console-deploy-test.") as cwd:
            Path(cwd, "zcb_console.py").write_text("raise SystemExit('imported from the working directory')\n",
                                                   encoding="utf-8")
            done = run(["/usr/bin/python3", "-m", "zcb_console", "serve", "--help"], cwd=cwd,
                       env={"PYTHONPATH": str(REPO / "console"), "PYTHONSAFEPATH": "1",
                            "PYTHONDONTWRITEBYTECODE": "1", "PATH": "/usr/bin:/bin"})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("--dir", done.stdout)


TEMPLATES = ("coding-wand-console.service.in", "coding-wand-console-bot.service.in", "coding-wand-console-firewall.service.in",
             "coding-wand-console-release.service.in", "coding-wand-console-release.path.in", "firewall.nft.in", "nginx-site.conf.in")


class Machines(Fixture):

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.with_word = cls.tmp / "rendered-machines"
        cls.rendering_machines = cls.render(cls.with_word, "--machines", "--nginx-user", "daemon", "--repo", str(REPO))
        cls.without_word = cls.tmp / "rendered-no-machines"
        cls.render(cls.without_word, "--nginx-user", "daemon", "--repo", str(REPO))

    def machines(self, name: str) -> str:
        return (self.with_word / name).read_text(encoding="utf-8")

    def test_the_units_allow_the_service_the_port_and_deny_it_the_bot(self) -> None:
        port = self.layout["REMOTE_PORT"]
        self.assertNotIn(port, (self.layout["PHONE_PORT"], self.layout["BOT_PORT"]))
        service = code(self.machines("coding-wand-console.service"))
        self.assertEqual(re.findall(r"(?m)^SocketBindAllow=(.+)$", service),
                         [f"ipv4:tcp:{self.layout['PHONE_PORT']}", f"ipv4:tcp:{self.layout['BOT_PORT']}", f"ipv4:tcp:{port}"])
        self.assertEqual(re.findall(r"(?m)^TasksMax=(.+)$", service), ["960"])
        self.assertEqual(re.findall(r"(?m)^TasksMax=(.+)$",
                                    code((self.without_word / "coding-wand-console.service").read_text(encoding="utf-8"))),
                         ["640"])
        bot = code(self.machines("coding-wand-console-bot.service"))
        self.assertEqual(re.findall(r"(?m)^SocketBindDeny=(.+)$", bot),
                         [f"tcp:{self.layout['PHONE_PORT']}", f"tcp:{self.layout['BOT_PORT']}", f"tcp:{port}"])
        for name in (*UNITS, "firewall.nft", "nginx-site.conf"):
            self.assertNotRegex(self.machines(name), r"@[A-Z0-9_]+@", name)

    def test_the_rule_keeps_the_way_in_to_nginx_and_root(self) -> None:
        rejects = [line.strip() for line in code(self.machines("firewall.nft")).splitlines() if "reject" in line]
        self.assertEqual(len(rejects), 3)
        self.assertEqual(rejects[2], rejects[1].replace(f"dport {self.layout['PHONE_PORT']} ",
                                                         f"dport {self.layout['REMOTE_PORT']} "))
        self.assertIn(f'ip daddr {self.layout["PHONE_HOST"]} tcp dport {self.layout["REMOTE_PORT"]} ct state new '
                      'meta skuid != "root" meta skuid != "daemon" counter reject with tcp reset', rejects[2])
        out = self.tmp / "rendered-machines-no-nginx"
        self.render(out, "--machines")
        rejects = [line for line in code((out / "firewall.nft").read_text(encoding="utf-8")).splitlines() if "reject" in line]
        self.assertEqual(len(rejects), 1)

    def site(self) -> tuple[str, dict[str, str]]:
        text = "\n".join(line for line in self.machines("nginx-site.conf").splitlines() if not line.lstrip().startswith("#"))
        locations = {match.group(1).strip(): match.group(2)
                     for match in re.finditer(r"location\s+([^{]+?)\s*\{([^}]*)\}", text)}
        return re.sub(r"location\s+[^{]+\{[^}]*\}", "", text), locations

    def test_the_site_with_the_word(self) -> None:
        from zcb_console.config import Config

        outside, locations = self.site()
        phone = f"http://{self.layout['PHONE_HOST']}:{self.layout['PHONE_PORT']}"
        remote = f"http://{self.layout['PHONE_HOST']}:{self.layout['REMOTE_PORT']}"
        proxied = {name: re.findall(r"proxy_pass\s+(\S+);", body) for name, body in locations.items() if "proxy_pass" in body}
        bots = {"/api/v1/", "= /api/v1/events", "= /api/v1/user_uploads"}
        for name in bots:
            self.assertEqual(proxied.pop(name), [remote], name)
        self.assertEqual(proxied.pop("/user_uploads/"), ["http://$zcbconsole_uploads"])
        self.assertIn("map $http_authorization $zcbconsole_uploads {", outside)
        self.assertRegex(outside, r'"~\*\^basic " zcbconsole_remote;\s+default zcbconsole_phone;')
        self.assertIn(f"upstream zcbconsole_phone {{ server {phone[7:]}; }}", outside)
        self.assertIn(f"upstream zcbconsole_remote {{ server {remote[7:]}; }}", outside)
        for name, found in proxied.items():
            self.assertEqual(found, [phone], name)
        self.assertEqual(locations["/api/"].split(), ["return", "404;"])
        zones = {name: key for key, name in re.findall(r"limit_req_zone (\S+) zone=(\w+):", outside)}
        self.assertEqual(zones["zcbconsole_bots"], "$zcbconsole_client")
        for name in bots:
            self.assertIn("limit_req zone=zcbconsole_bots ", locations[name], name)
        self.assertNotIn("limit_req", locations["/user_uploads/"], "the server's limit for everything holds there")
        self.assertIn("limit_req zone=zcbconsole_all ", outside)
        limits = Config(public_origin=f"https://{HOST}")
        for name in bots:
            (held,) = re.findall(r"proxy_read_timeout (\d+)s;", locations[name])
            self.assertGreater(int(held), limits.longpoll_seconds, name)
        self.assertIn("proxy_buffering off;", locations["= /api/v1/events"])
        self.assertNotIn("proxy_buffering", locations["/api/v1/"])
        self.assertIn("client_max_body_size 51m;", locations["= /api/v1/user_uploads"])
        self.assertIn("proxy_request_buffering off;", locations["= /api/v1/user_uploads"])
        (most,) = re.findall(r"client_max_body_size (\d+)m;", locations["/api/v1/"])
        self.assertGreaterEqual(int(most) * 1024 * 1024, limits.max_bot_body_bytes)
        for name, body in locations.items():
            self.assertNotIn("proxy_set_header", body, name)

    def test_nginx_routes_a_bot_and_the_page(self) -> None:
        import http.client
        import http.server
        import socket
        import ssl
        import threading

        if shutil.which("nginx") is None or shutil.which("openssl") is None:
            self.skipTest("no nginx or no openssl")

        def stand_in(name: str) -> int:
            class Answer(http.server.BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def answer(self) -> None:
                    self.rfile.read(int(self.headers.get("Content-Length") or 0))
                    body = name.encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                do_GET = do_POST = answer

                def log_message(self, *args: object) -> None:
                    pass

            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answer)
            server.daemon_threads = True
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            return server.server_address[1]

        phone_port, remote_port = stand_in("phone"), stand_in("remote")
        prefix = self.tmp / "nginx-machines"
        (prefix / "cert").mkdir(parents=True)
        made = run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", f"/CN={HOST}",
                    "-keyout", str(prefix / "cert" / "privkey.pem"), "-out", str(prefix / "cert" / "fullchain.pem")])
        self.assertEqual(made.returncode, 0, made.stderr)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        site = self.machines("nginx-site.conf")
        for listen, own in (("listen 443 ssl", f"listen 127.0.0.1:{port} ssl"),
                            ("listen [::]:443 ssl", f"listen unix:{prefix}/b.sock ssl")):
            site = site.replace(listen, own)
        host = self.layout["PHONE_HOST"]
        site = site.replace(f"{host}:{self.layout['PHONE_PORT']}", f"127.0.0.1:{phone_port}")
        site = site.replace(f"{host}:{self.layout['REMOTE_PORT']}", f"127.0.0.1:{remote_port}")
        (prefix / "site.conf").write_text(private(site, prefix), encoding="utf-8")
        temp = "".join(f"    {kind}_temp_path {prefix}/tmp-{kind};\n"
                       for kind in ("client_body", "proxy", "fastcgi", "uwsgi", "scgi"))
        (prefix / "nginx.conf").write_text(
            f"daemon off;\nmaster_process off;\npid {prefix}/nginx.pid;\nerror_log {prefix}/error.log warn;\n"
            f"events {{ worker_connections 256; }}\nhttp {{\n    access_log off;\n{temp}    include {prefix}/site.conf;\n}}\n",
            encoding="utf-8")
        checked = run(["nginx", "-t", "-p", str(prefix), "-c", str(prefix / "nginx.conf")])
        self.assertEqual(checked.returncode, 0, checked.stderr)
        nginx = subprocess.Popen(["nginx", "-p", str(prefix), "-c", str(prefix / "nginx.conf")],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def stop() -> None:
            nginx.terminate()
            try:
                nginx.wait(10)
            except subprocess.TimeoutExpired:
                nginx.kill()
                nginx.wait(10)
        self.addCleanup(stop)
        deadline = time.monotonic() + 20
        while True:
            self.assertIsNone(nginx.poll(), "nginx ended")
            try:
                socket.create_connection(("127.0.0.1", port), 0.5).close()
                break
            except OSError:
                self.assertLess(time.monotonic(), deadline, "nginx did not start listening")
                time.sleep(0.05)
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE

        def ask(method: str, path: str, headers: dict[str, str] | None = None, body: bytes | None = None) -> tuple[int, str]:
            connection = http.client.HTTPSConnection("127.0.0.1", port, timeout=30, context=context)
            try:
                connection.request(method, path, body=body, headers={"Host": HOST, **(headers or {})})
                response = connection.getresponse()
                return response.status, response.read().decode(errors="replace")
            finally:
                connection.close()

        basic = {"Authorization": "Basic bWFkZS11cDptYWRlLXVw"}
        self.assertEqual(ask("GET", "/user_uploads/2/ab/a.png"), (200, "phone"), "the page's download")
        self.assertEqual(ask("GET", "/user_uploads/2/ab/a.png", basic), (200, "remote"), "a Bot's download")
        self.assertEqual(ask("GET", "/user_uploads/2/ab/a.png", {"Authorization": "basic bWFkZS11cA=="}), (200, "remote"))
        self.assertEqual(ask("GET", "/user_uploads/2/ab/a.png", {"Authorization": "Bearer made-up"}), (200, "phone"))
        self.assertEqual(ask("GET", "/c/me"), (200, "phone"))
        for path in ("/api/v1/users/me", "/api/v1/events?queue_id=x", "/api/v1/messages"):
            self.assertEqual(ask("GET", path, basic), (200, "remote"), path)
        self.assertEqual(ask("POST", "/api/v1/user_uploads", basic, b"x" * (3 * 1024 * 1024)), (200, "remote"))
        self.assertEqual(ask("POST", "/api/v1/messages", basic, b"x" * (2 * 1024 * 1024)), (200, "remote"))
        self.assertEqual(ask("POST", "/api/v1/messages", basic, b"x" * (4 * 1024 * 1024))[0], 413)
        for path in ("/api/", "/api/v2/users/me", "/api/v1x"):
            self.assertEqual(ask("GET", path, basic)[0], 404, path)


class OwnersCommandMachines(unittest.TestCase):

    KEY = "made-up-machine-key-4b2f"

    @classmethod
    def setUpClass(cls) -> None:
        if os.getuid() == 0:
            raise unittest.SkipTest("these tests are not for root")
        cls.tmp = Path(tempfile.mkdtemp(prefix="console-admin-machines."))
        cls.addClassCleanup(shutil.rmtree, cls.tmp, ignore_errors=True)
        cls.instance = cls.tmp / "instance"
        cls.instance.mkdir()
        (cls.instance / "config.json").write_text("{}\n", encoding="utf-8")
        opt = cls.tmp / "opt"
        package = opt / "app" / "console" / "zcb_console"
        package.mkdir(parents=True)
        (opt / "empty-home").mkdir()
        cls.given = cls.tmp / "given"
        (package / "__init__.py").write_text("", encoding="utf-8")
        (package / "__main__.py").write_text(f"""import os, sys
words = sys.argv[1:]
with open({str(cls.given)!r}, "a", encoding="utf-8") as log:
    log.write(" ".join(words) + "\\n")
if words[0] == "add-machine":
    target, name = words[words.index("--keyfile") + 1], words[3]
    if name == "taken":
        sys.exit("the name 'taken' is taken")
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as out:
        out.write("[api]\\nemail=console-bot-2@{HOST}\\nkey={cls.KEY}\\nsite=https://{HOST}\\n")
    if name == "racer":
        import json
        race = json.loads(open({str(cls.tmp / "race.json")!r}, encoding="utf-8").read())
        if race.get("move"):
            os.rename(race["link"], race["move"])
        os.symlink(race["to"], race["link"])
    if name == "stopped":
        import signal
        os.killpg(0, getattr(signal, open({str(cls.tmp / "stop")!r}, encoding="utf-8").read()))
    print(f"machine 2: {{name}} (posix paths); its keyfile: {{target}}")
    print("On that machine, the Bot as it installs there, with this keyfile")
""", encoding="utf-8")
        text = (HERE / "console-admin").read_text(encoding="utf-8")
        for name, value in (("OPT", opt), ("INSTANCE", cls.instance)):
            text, count = re.subn(rf'(?m)^{name}="[^"\n]+"$', f'{name}="{value}"', text)
            assert count == 1, name
        cls.wrapper = cls.tmp / "console-admin"
        cls.users = cls.tmp / "users"
        stubs = cls.tmp / "stubs"
        stubs.mkdir()
        cls.wrapper.write_text(with_stand_ins(text, stubs, then="/usr/bin:/bin"), encoding="utf-8")
        (stubs / "id").write_text('#!/bin/bash\nif [ "$*" = -u ]; then echo 0; else exec /usr/bin/id "$@"; fi\n',
                                  encoding="utf-8")
        cls.calls = cls.tmp / "calls"
        (stubs / "runuser").write_text(
            f'#!/bin/bash\n[ "$1" = -u ] && [ "$3" = -- ] || exit 97\necho "$2" >> "{cls.users}"\n'
            f'printf "runuser %s\\n" "$*" >> "{cls.calls}"\nshift 3\nexec "$@"\n',
            encoding="utf-8")
        (stubs / "chown").write_text(f'#!/bin/bash\nprintf "chown %s\\n" "$*" >> "{cls.calls}"\nexit 1\n',
                                     encoding="utf-8")
        for stub in stubs.iterdir():
            stub.chmod(0o755)
        cls.env = {"PATH": "/usr/bin:/bin", "HOME": str(cls.tmp), "LANG": "C.UTF-8", "SUDO_UID": str(os.getuid())}
        cls.mine = cls.tmp / "mine"
        cls.mine.mkdir(mode=0o700)

    def admin(self, *argv: str, cwd: str = "/", env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        self.users.unlink(missing_ok=True)
        self.given.unlink(missing_ok=True)
        self.calls.unlink(missing_ok=True)
        return run(["bash", str(self.wrapper), *argv], env=env or self.env, cwd=cwd)

    def called(self) -> str:
        return self.calls.read_text(encoding="utf-8") if self.calls.exists() else ""

    def assert_handed_over_safely(self, done: subprocess.CompletedProcess) -> None:
        self.assertNotIn(self.KEY, done.stdout + done.stderr)
        self.assertNotIn(self.KEY, self.called())
        self.assertNotRegex(self.called(), r"(?m)^chown ")
        self.assertEqual(self.leftovers(), [], "the service's directory in /tmp is gone again")

    def given_words(self) -> list[str]:
        return self.given.read_text(encoding="utf-8").splitlines() if self.given.exists() else []

    def leftovers(self) -> list[str]:
        return sorted(path.name for path in Path("/tmp").glob("zcb-console-machine.*") if path.owner() == ME
                      and path.stat().st_mtime > self.began)

    def setUp(self) -> None:
        self.began = time.time() - 1

    def test_add_machine_writes_the_keyfile_where_only_the_operator_reads_it_and_never_prints_it(self) -> None:
        target = self.mine / "home.keyfile"
        self.addCleanup(target.unlink, missing_ok=True)
        done = self.admin("add-machine", "home", "--keyfile", str(target), "--paths", "windows")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn(self.KEY, done.stdout + done.stderr)
        self.assertIn(f"machine 2: home (posix paths); its keyfile: {target}\n", done.stdout)
        self.assertNotIn("zcb-console-machine.", done.stdout, "the file is named as the operator named it")
        self.assertIn(f"key={self.KEY}\n", target.read_text(encoding="utf-8"))
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        self.assertEqual(target.stat().st_uid, os.getuid())
        (words,) = self.given_words()
        self.assertRegex(words, rf"^add-machine --dir {re.escape(str(self.instance))} home --keyfile "
                                r"/tmp/zcb-console-machine\.\w{8}/keyfile --paths windows$")
        self.assertEqual(set(self.users.read_text(encoding="utf-8").split()), {"codingwandconsole", ME})
        self.assertRegex(self.called(), rf"(?m)^runuser -u {ME} -- env -i .* /usr/bin/python3 -I -c ")
        self.assertIn(f" check {target} caller\n", self.called())
        self.assertIn(f" write {target} caller\n", self.called())
        self.assert_handed_over_safely(done)
        relative = self.mine / "office.keyfile"
        self.addCleanup(relative.unlink, missing_ok=True)
        done = self.admin("add-machine", "office", "--keyfile=office.keyfile", cwd=str(self.mine))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"its keyfile: {relative}\n", done.stdout)
        self.assertEqual(relative.stat().st_mode & 0o777, 0o600)

    def test_add_machine_refuses_before_anything_is_added(self) -> None:
        target = self.mine / "taken.keyfile"
        target.write_text("made up: there already\n", encoding="utf-8")
        self.addCleanup(target.unlink)
        dangling = self.mine / "dangling.keyfile"
        dangling.symlink_to(self.tmp / "nowhere")
        self.addCleanup(dangling.unlink)
        shut = self.tmp / "shut"
        shut.mkdir(mode=0o500)
        self.addCleanup(shut.chmod, 0o700)
        for argv, env, why in (
                (["--keyfile", str(target)], None, "is there already. Name a file that does not exist yet"),
                (["--keyfile", str(dangling)], None, "is there already. Name a file that does not exist yet"),
                (["--keyfile", str(self.tmp / "no-such-dir" / "a")], None, "there is no directory"),
                (["--keyfile", str(shut / "a")], None, "you cannot write in"),
                (["--keyfile", str(self.mine / "a")], {**self.env, "SUDO_UID": "3999999"}, "no user with the number"),
                (["--keyfile", str(self.mine / "a")], {**self.env, "SUDO_UID": "x1"}, "SUDO_UID")):
            with self.subTest(why=why):
                done = self.admin("add-machine", "home", *argv, env=env)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(why, done.stderr)
                self.assertEqual(self.given_words(), [], "the service was not asked")
                self.assertNotIn("was added", done.stderr)
        self.assertEqual(target.read_text(encoding="utf-8"), "made up: there already\n")
        self.assertFalse((self.tmp / "nowhere").exists() or (self.mine / "a").exists())
        done = self.admin("add-machine", "taken", "--keyfile", str(self.mine / "b"))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("the name 'taken' is taken", done.stderr)
        self.assertNotIn("was added", done.stderr)
        self.assertFalse((self.mine / "b").exists())
        self.assertEqual(self.leftovers(), [])

    def race(self, link: Path, to: Path, move: Path | None = None) -> None:
        (self.tmp / "race.json").write_text(json.dumps({"link": str(link), "to": str(to),
                                                        "move": str(move) if move else None}), encoding="utf-8")

    def test_a_link_put_in_files_place_after_the_look_is_not_followed(self) -> None:
        aim = self.tmp / "aimed-at"
        aim.mkdir(exist_ok=True)
        cases = [("ordinary caller", self.mine, self.env)]
        root_place = self.root_place()
        if root_place:
            cases.append(("root", root_place, {**self.env, "SUDO_UID": "0"}))
        for who, place, env in cases:
            with self.subTest(who=who):
                target = place / "racer.keyfile"
                self.addCleanup(target.unlink, missing_ok=True)
                self.race(target, aim / "made-there")
                done = self.admin("add-machine", "racer", "--keyfile", str(target), env=env)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(f"{target} is there already. Name a file that does not exist yet", done.stderr)
                self.assertIn("The machine was added, but its keyfile could not be written to "
                              f"{target}. Remove the machine (remove-machine NAME), then add it again", done.stderr)
                self.assertTrue(target.is_symlink())
                self.assertFalse((aim / "made-there").exists())
                self.assert_handed_over_safely(done)
                target.unlink()

    def test_a_link_in_place_of_files_directory(self) -> None:
        aim = self.tmp / "aimed-at-dir"
        aim.mkdir(exist_ok=True)
        moved = self.tmp / "mine-moved"
        place = self.tmp / "mine-raced"
        place.mkdir(mode=0o700)
        self.addCleanup(shutil.rmtree, moved, ignore_errors=True)
        self.race(place, aim, move=moved)
        done = self.admin("add-machine", "racer", "--keyfile", str(place / "x.keyfile"))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f" write {place}/x.keyfile caller\n", self.called())
        self.assertEqual((aim / "x.keyfile").stat().st_uid, os.getuid())
        self.assertEqual((aim / "x.keyfile").stat().st_mode & 0o777, 0o600)
        self.assert_handed_over_safely(done)
        (aim / "x.keyfile").unlink()
        place.unlink()
        root_place = self.root_place()
        if not root_place:
            self.skipTest("no directory here that only we and root can write in, from / down, for root's case")
        root_env = {**self.env, "SUDO_UID": "0"}
        real = root_place / "real"
        real.mkdir(mode=0o700)
        linked = root_place / "linked"
        linked.symlink_to(real)
        done = self.admin("add-machine", "home", "--keyfile", str(linked / "x.keyfile"), env=root_env)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"{linked} is a link or not a directory", done.stderr)
        self.assertEqual(self.given_words(), [], "the service was not asked")
        self.assertEqual(list(real.iterdir()), [])
        raced = root_place / "raced"
        raced.mkdir(mode=0o700)
        self.race(raced, aim, move=root_place / "raced-moved")
        done = self.admin("add-machine", "racer", "--keyfile", str(raced / "x.keyfile"), env=root_env)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"{raced} is a link or not a directory", done.stderr)
        self.assertIn("The machine was added, but its keyfile could not be written", done.stderr)
        self.assertEqual(list(aim.iterdir()), [])
        self.assertEqual(list((root_place / "raced-moved").iterdir()), [])
        self.assertNotIn(f"runuser -u {ME} ", self.called(), "no process of the caller's")
        self.assert_handed_over_safely(done)

    def root_place(self) -> Path | None:
        if not hasattr(self, "_root_place"):
            made = Path(tempfile.mkdtemp(prefix=".console-admin-root.", dir=Path.home()))
            self.addClassCleanup(shutil.rmtree, made, ignore_errors=True)
            parts = [made, *made.parents]
            fine = all(part.lstat().st_uid in (0, os.getuid()) and not part.lstat().st_mode & 0o022
                       and not part.is_symlink() for part in parts)
            type(self)._root_place = made if fine else None
        return self._root_place

    def test_run_by_root_itself(self) -> None:
        root_place = self.root_place()
        if not root_place:
            self.skipTest("no directory here that only we and root can write in, from / down")
        env = dict(self.env)
        del env["SUDO_UID"]
        target = root_place / "home.keyfile"
        done = self.admin("add-machine", "home", "--keyfile", str(target), env=env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"its keyfile: {target}\n", done.stdout)
        self.assertIn(f"key={self.KEY}\n", target.read_text(encoding="utf-8"))
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        self.assertEqual(set(self.users.read_text(encoding="utf-8").split()), {"codingwandconsole"})
        self.assert_handed_over_safely(done)
        group = root_place / "group"
        group.mkdir()
        group.chmod(0o770)
        for argv, why in ((["--keyfile", str(group / "a")], f"other users can write in {group} (mode 770)"),
                          (["--keyfile", "/tmp/a"], "other users can write in /tmp (mode 1777)"),
                          (["--keyfile", f"{root_place}/../{root_place.name}/a"], "without \"..\""),
                          (["--keyfile", str(target)], "is there already. Name a file that does not exist yet"),
                          (["--keyfile", str(root_place / "none" / "a")], "there is no directory")):
            with self.subTest(why=why):
                done = self.admin("add-machine", "home", *argv, env={**env, "SUDO_UID": "0"})
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(why, done.stderr)
                self.assertEqual(self.given_words(), [], "the service was not asked")
        self.assertFalse((group / "a").exists())

    def test_stopped_in_the_middle_leaves_no_key_in_tmp(self) -> None:
        for name, code in (("SIGHUP", 129), ("SIGINT", 130), ("SIGTERM", 143)):
            with self.subTest(signal=name):
                (self.tmp / "stop").write_text(name, encoding="utf-8")
                target = self.mine / f"stopped-{code}.keyfile"
                self.admin("list-machines")
                with signals_as_the_unit_has_them():
                    done = subprocess.run(["bash", str(self.wrapper), "add-machine", "stopped", "--keyfile", str(target)],
                                          capture_output=True, text=True, timeout=120, cwd="/", env=self.env,
                                          stdin=subprocess.DEVNULL, start_new_session=True, check=False)
                self.assertEqual(done.returncode, code, done.stdout + done.stderr)
                self.assertIn("This stopped while the machine was being added. See whether list-machines shows it. If it does, remove it "
                              "(remove-machine NAME). Then add it again", done.stderr)
                self.assertFalse(target.exists())
                self.assertRegex(self.called(), r"(?m)^runuser -u codingwandconsole -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 "
                                                r"rmdir -- /tmp/zcb-console-machine\.\w{8}$")
                self.assert_handed_over_safely(done)

    def test_what_add_machine_is_given_is_looked_at_before_anything_runs(self) -> None:
        full = "--keyfile"
        for argv in (["home"], ["home", full], ["home", full[:5], "a"], ["home", f"{full}=a", full, "b"],
                     ["home", f"{full[:-2]}=a"], ["home", full[:3]]):
            with self.subTest(argv=argv):
                done = self.admin("add-machine", *argv)
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertRegex(done.stderr, r"^console-admin: add-machine ")
                self.assertEqual(self.users.exists(), False, "nothing was run")

    def test_the_other_commands_are_handed_on(self) -> None:
        for argv, said in ((["rename-machine", "home", "home2"], None), (["remove-machine", "home2"], None),
                           (["list-machines"], None),
                           (["add-person", "--login", "ada", "--machine", "home", "--root", "D:\\work"],
                            "The Bot on that machine has two lines in its config.env that must match: WAND_ALLOWED_USER_IDS must have the person's id in it"),
                           (["add-person", "--login", "ada", "--machine=home"], "Change the line that's there and don't add a second one"),
                           (["add-person", "--login", "ada", "--root", "/srv/made-up"], "already allows the ids 10 to 29")):
            with self.subTest(argv=argv):
                done = self.admin(*argv)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(self.given_words(), [" ".join([argv[0], "--dir", str(self.instance), *argv[1:]])])
                self.assertEqual(set(self.users.read_text(encoding="utf-8").split()), {"codingwandconsole"})
                if said:
                    self.assertIn(said, done.stdout)
        help_text = self.admin("help").stdout
        for word in ("add-machine NAME --keyfile FILE", "--machine MACHINE", "rename-machine NAME NEW",
                     "remove-machine NAME", "list-machines"):
            self.assertIn(word, help_text)


if __name__ == "__main__":
    unittest.main()
