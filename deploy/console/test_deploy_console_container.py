from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_deploy_console import (BUTTONS_EXAMPLE, HERE, HOST, PATH_LINE, REPO, code, committed, megabytes, private, run,
                                 unit, values, with_stand_ins)

BOX = HERE / "container"
SCRIPTS = (BOX / "setup", BOX / "console-container-backup")
UID = "61000"

DOCKER = r'''#!%(python)s
import json, os, re, shutil, signal, subprocess, sys, time
from pathlib import Path

STATE = Path(%(state)r)
words = sys.argv[1:]
with open(STATE / "calls", "a", encoding="utf-8") as log:
    log.write(json.dumps(words) + "\n")
images, containers = STATE / "images", STATE / "containers"


def image(name):
    for path in images.iterdir():
        about = json.loads((path / "about.json").read_text())
        if name in (about["tag"], about["id"]):
            return path, about
    print(f"no such image: {name}", file=sys.stderr)
    sys.exit(1)


def container(name):
    path = containers / f"{name}.json"
    if not path.exists():
        print(f"no such container: {name}", file=sys.stderr)
        sys.exit(1)
    about = json.loads(path.read_text())
    try:
        os.kill(about["pid"], 0)
    except OSError:
        about["pid"] = 0
    return path, about


def command(name, argv, mounts):
    """A command of a container, as it is here: its words and its environment."""
    path, about = image(name)
    places = {**mounts, "/app": str(path / "root" / "app")}

    def here(word):
        for inside, outside in places.items():
            word = re.sub(rf"^{inside}(?=/|$)", lambda _: outside, word)
        return word
    env = {key: here(value) for key, value in about["env"].items()}
    return [here(word) for word in argv], {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", **env}


def start(name):
    path, about = container(name)
    argv, env = command(about["image"], image(about["image"])[1]["cmd"], {"/data": about["data"]})
    with open(STATE / f"{name}.log", "ab") as log:
        about["pid"] = subprocess.Popen(argv, env=env, cwd=about["data"], stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                        start_new_session=True).pid
    path.write_text(json.dumps(about))


def stop(name):
    path, about = container(name)
    if about["pid"]:
        os.kill(about["pid"], signal.SIGTERM)
        for _ in range(400):
            if not Path(f"/proc/{about['pid']}").exists():
                break
            time.sleep(0.05)


verb, rest = words[0], words[1:]
if verb == "version" or words[:2] == ["compose", "version"]:
    print("made up")
elif words[:2] == ["image", "inspect"]:
    print(image(rest[-1])[1]["id"])
elif words[:2] == ["container", "inspect"]:
    rest.pop(0)
    about = container(rest[-1])[1]
    if rest[0] == "-f":
        print({"{{.State.Pid}}": about["pid"], "{{.State.Running}}": "true" if about["pid"] else "false",
               "{{.Config.Image}}": about["image"], "{{.Image}}": about["image_id"], "{{.Id}}": about["id"],
               '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Source}}{{end}}{{end}}': about["data"]}[rest[1]])
elif verb == "build":
    context, tag = Path(rest[-1]), rest[rest.index("-t") + 1]
    if (STATE / "build-fails").exists():
        sys.exit("made up: the base image cannot be had")
    for old in images.iterdir():   # the name goes to the new image
        about = json.loads((old / "about.json").read_text())
        if about["tag"] == tag:
            (old / "about.json").write_text(json.dumps({**about, "tag": ""}))
    path = images / str(len(list(images.iterdir())))
    text = re.sub(r"\\\n", " ", (context / "Dockerfile").read_text())
    env = {}
    for line in re.findall(r"(?m)^ENV (.+)$", text):
        env.update(word.split("=", 1) for word in line.split())
    for source, target in re.findall(r"(?m)^COPY (\S+) (\S+)$", text):
        target = path / "root" / target.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        (shutil.copytree if (context / source).is_dir() else shutil.copy2)(context / source, target)
    shutil.copytree(context, path / "context")
    (path / "about.json").write_text(json.dumps({"tag": tag, "id": f"sha256:{path.name}", "env": env,
                                                 "cmd": json.loads(re.search(r"(?m)^CMD (.+)$", text).group(1))}))
elif verb == "run":
    mounts = {}
    while rest[0].startswith("--"):
        word = rest.pop(0)
        if word in ("--rm", "--read-only"):
            continue
        value = rest.pop(0)
        if word == "--mount":
            parts = dict(part.split("=", 1) for part in value.split(","))
            mounts[parts["target"]] = parts["source"]
    argv, env = command(rest[0], rest[1:], mounts)
    sys.exit(subprocess.run(argv, env=env, cwd=mounts["/data"], stdin=subprocess.DEVNULL).returncode)
elif verb == "exec":
    if rest[0] == "-i":
        rest.pop(0)
    about = container(rest[0])[1]
    argv, env = command(about["image_id"], rest[1:], {"/data": about["data"]})
    os.chdir(about["data"])
    os.execvpe(argv[0], argv, env)
elif verb == "compose":
    text = Path(rest[rest.index("-f") + 1]).read_text()
    name, tag, data = (re.search(rf"(?m)^\s+{key}: (\S+)$", text).group(1) for key in ("container_name", "image", "source"))
    path = containers / f"{name}.json"
    if path.exists():
        stop(name)
    path.write_text(json.dumps({"id": str(time.time_ns()), "image": tag, "image_id": image(tag)[1]["id"], "data": data, "pid": 0}))
    start(name)
elif verb == "restart":
    stop(rest[0])
    start(rest[0])
elif verb == "stop":
    stop(rest[0])
else:
    sys.exit(f"the stand-in docker does not know: {words}")
'''


def free_ports(count: int) -> list[int]:
    held = [socket.socket() for _ in range(count)]
    try:
        for one in held:
            one.bind(("127.0.0.1", 0))
        return [one.getsockname()[1] for one in held]
    finally:
        for one in held:
            one.close()


class Box(unittest.TestCase):

    @classmethod
    def setUpClass(cls) -> None:
        if os.getuid() == 0:
            raise unittest.SkipTest("these tests are not for root")
        cls.shared = Path(tempfile.mkdtemp(prefix="zcb-console-container-shared."))
        cls.addClassCleanup(shutil.rmtree, cls.shared, ignore_errors=True)
        cls.repo = cls.shared / "repo"
        files = {str(path.relative_to(REPO)): path.read_bytes()
                 for package in ("zcb_console", "zcb_auth") for path in sorted((REPO / "console" / package).rglob("*"))
                 if path.is_file() and "__pycache__" not in path.parts}
        too_old = {name: content.replace(b"--no-local-bot", b"--made-up") for name, content in files.items()}
        cls.too_old = committed(cls.repo, too_old)
        cls.first = committed(cls.repo, {**files, "made-up-secret.txt": b"not the program's\n"})
        cls.second = committed(cls.repo, {"console/zcb_console/made_up.py": b"# made up: another version\n"})

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="zcb-console-container-test."))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.state = self.tmp / "docker"
        for name in ("images", "containers"):
            (self.state / name).mkdir(parents=True)
        self.addCleanup(self.stop_all)
        stubs = self.tmp / "stubs"
        stubs.mkdir()
        self.sbin = self.tmp / "sbin"
        self.sbin.mkdir()
        self.dir = self.tmp / "lib" / "coding-wand-console"
        self.dir.parent.mkdir()
        for name, text in {
            "docker": DOCKER % {"python": "/usr/bin/python3", "state": str(self.state)},
            "id": '#!/bin/bash\nif [ "$*" = -u ]; then echo 0; else exec /usr/bin/id "$@"; fi\n',
            "stat": f'#!/bin/bash\ncase "$2" in\n    "%u %a") mode="$(/usr/bin/stat -c %a "$3")" || exit 1\n'
                    f'        if grep -qxF -e "$3" "{self.tmp}/not-roots" 2>/dev/null; then echo "1000 $mode"; else echo "0 $mode"; fi ;;\n'
                    f'    %u) echo "$(cat "{self.tmp}/owner" 2>/dev/null || echo {UID})" ;;\n'
                    '    *) exec /usr/bin/stat "$@" ;;\nesac\n',
            "install": f'#!/bin/bash\necho "install $*" >> "{self.tmp}/installs"\nwords=()\n'
                       'while [ $# -gt 0 ]; do case "$1" in -o|-g) shift 2 ;; *) words+=("$1"); shift ;; esac; done\n'
                       'exec /usr/bin/install "${words[@]}"\n',
            "iptables": f'#!/bin/bash\n[ ! -e "{self.tmp}/iptables-fails" ] || exit 4\n[ "$1 $2" = "-w -C" ] || exit 97\nshift 2\n'
                        f'if grep -qxF -e "$*" "{self.tmp}/rules" 2>/dev/null; then exit 0; fi\n'
                        'if [ "$*" = "OUTPUT -j CODING_WAND_CONSOLE" ]; then exit 2; fi\nexit 1\n',
            "runuser": '#!/bin/bash\n[ "$1" = -u ] && [ "$3" = -- ] || exit 97\nshift 3\nexec "$@"\n',
        }.items():
            (stubs / name).write_text(text, encoding="utf-8")
            (stubs / name).chmod(0o755)
        self.stubs = stubs
        self.scripts = self.tmp / "tree" / "deploy" / "console"
        (self.scripts / "container").mkdir(parents=True)
        for path in [*BOX.iterdir(), HERE / "console-admin", HERE / "nginx-site.conf.in"]:
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")
            if re.search(PATH_LINE, text):
                text = with_stand_ins(text, stubs, then="/usr/bin:/bin:/usr/sbin:/sbin")
            text = text.replace('SBIN="/usr/local/sbin"', f'SBIN="{self.sbin}"')
            text = text.replace('OPT_DIR="/opt"; VAR_DIR="/var/lib"', f'OPT_DIR="{self.tmp}/opt"; VAR_DIR="{self.tmp}/lib"')
            text = re.sub(r'(?m)^(OPT|VAR)="/(?:opt|var/lib)/', lambda match: f'{match.group(1)}="{self.tmp}/{match.group(1).lower()}/', text)
            (self.scripts / path.relative_to(HERE)).write_text(text, encoding="utf-8")
            (self.scripts / path.relative_to(HERE)).chmod(0o644)
        for path in (self.scripts, self.scripts / "container"):
            path.chmod(0o755)
        self.phone, self.remote = free_ports(2)

    def stop_all(self) -> None:
        for path in (self.state / "containers").iterdir():
            try:
                os.kill(json.loads(path.read_text())["pid"] or 2 ** 22 + 1, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def setup_(self, *words: str) -> subprocess.CompletedProcess:
        (self.state / "calls").unlink(missing_ok=True)
        return run(["bash", str(self.scripts / "container" / "setup"), *words], env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})

    def install(self, *words: str, commit: str | None = None) -> subprocess.CompletedProcess:
        done = self.setup_("--host", HOST, "--commit", commit or self.first, "--source", str(self.repo), "--dir", str(self.dir),
                           "--phone-port", str(self.phone), "--remote-port", str(self.remote), *words)
        return done

    def installed(self) -> None:
        done = self.install()
        self.assertEqual(done.returncode, 0, self.told(done))

    def told(self, done: subprocess.CompletedProcess) -> str:
        logs = "".join(path.read_text(errors="replace") for path in self.state.glob("*.log"))
        return f"{done.stdout}\n{done.stderr}\nthe service's log:\n{logs}"

    def asked(self) -> list[list[str]]:
        path = self.state / "calls"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def changed(self) -> list[str]:
        return [words[0] for words in self.asked() if words[0] in ("build", "compose", "restart", "stop") and words[1:2] != ["version"]]

    def container(self, name: str = "coding-wand-console") -> dict:
        return json.loads((self.state / "containers" / f"{name}.json").read_text())

    def admin(self, *words: str, input: str | None = None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        return run(["bash", str(self.scripts / "console-admin"), *words], input=input,
                   env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "SUDO_UID": str(os.getuid()), **(env or {})})


class Setup(Box):
    def test_the_first_run_builds_makes_starts_and_checks(self) -> None:
        looked = self.install("--check")
        self.assertEqual(looked.returncode, 0, self.told(looked))
        self.assertEqual((self.changed(), self.dir.exists(), list(self.sbin.iterdir())), ([], False, []))
        done = self.install("--language", "zh")
        self.assertEqual(done.returncode, 0, self.told(done))
        would = [line[len("would: "):] for line in looked.stdout.splitlines() if line.startswith("would: ")]
        self.assertEqual([line.replace("language en", "language zh") for line in would],
                         [line for line in done.stdout.splitlines() if line.replace("language zh", "language en") in would])
        self.assertEqual(len(would), 11, would)
        self.assertIn(f"The console is running: container coding-wand-console, version {self.first}. Both ports answer 401 without a session or a key", done.stdout)
        self.assertIn(f"--uid {UID} --phone-port {self.phone} --remote-port {self.remote}", done.stdout)
        (image,) = (self.state / "images").iterdir()
        context = image / "context"
        self.assertEqual({str(path.relative_to(context)) for path in [*context.iterdir(), *(context / "console").iterdir()]},
                         {"Dockerfile", "VERSION", "console", "console/zcb_console", "console/zcb_auth"})
        for path in context.rglob("*"):
            self.assertEqual(path.stat().st_mode & 0o7755, 0o755 if path.is_dir() else path.stat().st_mode & 0o100 or 0o644, path)
            self.assertEqual(path.stat().st_mode & 0o022, 0, path)
        said = run(["/usr/bin/python3", "-c", "from zcb_console.release import VERSION_PATH; print(open(VERSION_PATH).read(), end='')"],
                   env={"PYTHONPATH": str(image / "root" / "app" / "console"), "PYTHONDONTWRITEBYTECODE": "1"})
        self.assertEqual(said.stdout, self.first + "\n", said.stderr)
        config = json.loads((self.dir / "data" / "config.json").read_text(encoding="utf-8"))
        self.assertEqual((config["public_origin"], config["language"], config["phone_port"], config["remote_bot_port"], config["local_bot"]),
                         (f"https://{HOST}", "zh", self.phone, self.remote, False))
        self.assertFalse((self.dir / "data" / "keyfile").exists())
        self.assertEqual((self.dir / "data").stat().st_mode & 0o777, 0o700)
        self.assertIn(f"install -d -o {UID} -g {UID} -m 700 {self.dir}/data", (self.tmp / "installs").read_text())
        for name in ("console-admin", "console-container-backup"):
            self.assertEqual((self.sbin / name).stat().st_mode & 0o777, 0o755)
            self.assertEqual(os.readlink(self.sbin / f"zcb-{name}"), name)
        for words in self.asked():
            if words[0] == "run":
                for option in ("--rm", "--read-only", "--network none", "--cap-drop ALL", f"--user {UID}:{UID}", "--pull never"):
                    self.assertIn(option, " ".join(words))

    def test_a_second_run_changes_nothing_and_later_words_are_few(self) -> None:
        self.installed()
        before = self.container()
        for words in ((), ("--check",)):
            done = self.install(*words)
            self.assertEqual((done.returncode, self.changed()), (0, []), self.told(done))
            self.assertNotIn("would:", done.stdout)
        done = self.setup_("--commit", self.first, "--source", str(self.repo), "--dir", str(self.dir))
        self.assertEqual((done.returncode, self.changed(), self.container()), (0, [], before), self.told(done))

    def test_another_version_and_back(self) -> None:
        self.installed()
        (self.dir / "data" / "made-up").write_text("stays\n")
        words = ("--source", str(self.repo), "--dir", str(self.dir))
        done = self.setup_("--commit", self.second, *words)
        self.assertEqual((done.returncode, self.changed()), (0, ["build", "compose"]), self.told(done))
        self.assertIn(f"The previous version is still there (coding-wand-console:{self.first}). To go back to it: setup --commit {self.first}", done.stdout)
        self.assertEqual(self.container()["image"], f"coding-wand-console:{self.second}")
        done = self.setup_("--commit", self.first, *words)
        self.assertEqual((done.returncode, self.changed()), (0, ["compose"]), "going back builds nothing: " + self.told(done))
        self.assertEqual(self.container()["image"], f"coding-wand-console:{self.first}")
        self.assertTrue((self.dir / "data" / "made-up").exists())
        done = self.setup_("--commit", self.first, "--rebuild", *words)
        self.assertEqual((done.returncode, self.changed()), (0, ["build", "compose"]), self.told(done))
        self.assertIn("--pull", next(asked for asked in self.asked() if asked[0] == "build"))

    def test_other_ports_later(self) -> None:
        self.installed()
        phone, remote = free_ports(2)
        done = self.setup_("--commit", self.first, "--source", str(self.repo), "--dir", str(self.dir),
                           "--phone-port", str(phone), "--remote-port", str(remote))
        self.assertEqual((done.returncode, self.changed()), (0, ["restart"]), self.told(done))
        config = json.loads((self.dir / "data" / "config.json").read_text(encoding="utf-8"))
        self.assertEqual((config["phone_port"], config["remote_bot_port"]), (phone, remote))
        self.assertEqual((self.dir / "data" / "config.json").stat().st_mode & 0o777, 0o600)

    def test_a_version_that_does_not_come_up_says_the_way_back(self) -> None:
        self.installed()
        broken = committed(self.repo, {"console/zcb_console/server.py": b"raise SystemExit('made up: broken')\n"})
        script = self.scripts / "container" / "setup"
        script.write_text(script.read_text().replace("seq 1 60", "seq 1 4"))
        done = self.setup_("--commit", broken, "--source", str(self.repo), "--dir", str(self.dir))
        self.assertEqual(done.returncode, 1, self.told(done))
        self.assertIn("docker logs --tail 50 coding-wand-console", done.stderr)
        self.assertIn(f"To go back to it: setup --commit {self.first}", done.stderr)

    def test_a_console_with_the_names_of_before_is_updated_as_it_is(self) -> None:
        place = self.tmp / "lib" / "zcb-console"
        words = ("--source", str(self.repo), "--dir", str(place))
        place.mkdir()
        (place / "compose.yaml").write_text("# made up\n")
        ports = ("--phone-port", str(self.phone), "--remote-port", str(self.remote))
        done = self.setup_("--host", HOST, "--commit", self.first, *words, *ports)
        self.assertEqual(done.returncode, 0, self.told(done))
        self.assertEqual(self.container("zcb-console")["image"], f"zcb-console:{self.first}")
        self.assertIn(f"--uid {UID} --phone-port {self.phone}", done.stdout)
        self.assertIn("systemctl restart zcb-console-firewall\n", done.stdout)
        for by_its_container in (False, True):
            if by_its_container:
                (place / "compose.yaml").rename(place / "compose.yaml.aside")
                place.rename(self.tmp / "elsewhere")
                about = {**self.container("zcb-console"), "data": str(self.tmp / "elsewhere" / "data")}
                (self.state / "containers" / "zcb-console.json").write_text(json.dumps(about))
                (self.tmp / "elsewhere" / "compose.yaml.aside").rename(self.tmp / "elsewhere" / "compose.yaml")
                words = ("--source", str(self.repo), "--dir", str(self.tmp / "elsewhere"))
            with self.subTest(by_its_container=by_its_container):
                version = self.first if by_its_container else self.second
                done = self.setup_("--commit", version, *words)
                self.assertEqual(done.returncode, 0, self.told(done))
                self.assertEqual([path.name for path in (self.state / "containers").iterdir()], ["zcb-console.json"])
                self.assertEqual(self.container("zcb-console")["image"], f"zcb-console:{version}")
                self.assertIn("The previous version is still there (zcb-console:", done.stdout)
        said = self.setup_("--print-firewall", "--nginx-user", "daemon").stdout
        self.assertIn("/etc/systemd/system/zcb-console-firewall.service", said)
        self.assertIn(" -w -N ZCB_CONSOLE\n", said)
        self.assertNotRegex(said, r"(?i)coding.wand")
        listed = self.admin("list-machines")
        self.assertEqual((listed.returncode, listed.stdout), (0, ""), listed.stderr)
        copied = run(["bash", str(self.scripts / "container" / "console-container-backup"), "--to", str(self.tmp / "copies")])
        self.assertEqual(copied.returncode, 0, copied.stdout + copied.stderr)

    def test_a_trial_beside_it_and_an_exported_tree(self) -> None:
        tree = self.tmp / "exported"
        shutil.copytree(self.repo, tree, ignore=shutil.ignore_patterns(".git"))
        (tree / "console" / "zcb_console" / "__pycache__").mkdir()
        (tree / "console" / "zcb_console" / "__pycache__" / "x.pyc").write_bytes(b"made up")
        named = "5e" * 20
        place = self.tmp / "lib" / "zcb-trial"
        done = self.setup_("--host", HOST, "--commit", named, "--source", str(tree), "--name", "zcb-trial", "--dir", str(place),
                           "--phone-port", str(self.phone), "--remote-port", str(self.remote))
        self.assertEqual(done.returncode, 0, self.told(done))
        self.assertEqual(list(self.sbin.iterdir()), [], "a trial puts no command in place")
        self.assertIn("console-admin --container zcb-trial add-machine", done.stdout)
        self.assertEqual(list((self.state / "images").rglob("__pycache__/x.pyc")), [])
        listed = self.admin("--container", "zcb-trial", "list-machines")
        self.assertEqual((listed.returncode, listed.stdout), (0, ""), listed.stderr)

    def test_what_stops_it_before_anything_is_changed(self) -> None:
        def refused(said: str, *words: str, status: int = 1) -> None:
            with self.subTest(said=said):
                done = self.install(*words)
                self.assertEqual((done.returncode, self.changed()), (status, []), self.told(done))
                self.assertIn(said, done.stderr)

        for said, *words in (("needs a host name in lower case", "--host", "Console_X"), ("40 digits", "--commit", "HEAD"),
                             ("--dir needs an absolute path made of letters, digits and ._/+- only", "--dir", "/srv/a b"), ("--dir needs an absolute path made of letters, digits and ._/+- only", "--dir", "/srv/../etc"),
                             ("a port from 1024", "--phone-port", "80"), ("two different ports", "--phone-port", str(self.remote)),
                             ("needs the number of a user, and not root's", "--uid", "0"), ("lower-case", "--name", "a;b"), ("needs the name of an image", "--base", "--x"),
                             ("en or zh", "--language", "fr"), ("unknown argument", "--made-up")):
            refused(said, *words, status=2)
        self.assertEqual(self.setup_("--commit", self.first, "--dir", str(self.dir)).returncode, 2, "a first run needs --host")
        refused(f"the version {'5e' * 20} can't be taken from ", "--commit", "5e" * 20)
        refused("can't run a console without a Bot of its own", "--commit", self.too_old)
        refused("a user of this machine has the number", "--uid", str(os.getuid()))
        for name in ("coding-wand-console", "zcb-console"):
            (self.tmp / "opt" / name / "app").mkdir(parents=True)
            refused("installed here already, without a container")
            shutil.rmtree(self.tmp / "opt")
        with socket.create_server(("127.0.0.1", self.remote)):
            done = self.install()
            self.assertEqual(done.returncode, 1, self.told(done))
            self.assertIn(f"another program holds port {self.remote}", done.stderr)
            self.assertFalse((self.dir / "data" / "config.json").exists())
        self.installed()
        refused("not for https://other.example.org. Give the right --host, or leave it out.", "--host", "other.example.org")
        refused("Give the same --dir as before", "--dir", str(self.tmp / "elsewhere"))
        refused("belongs to the user", "--uid", "61001")

    def test_root_runs_only_a_tree_that_is_roots(self) -> None:
        box = self.scripts / "container"
        text = (BOX / "setup").read_text(encoding="utf-8")
        used = set(re.findall(r"\$HERE/([\w./-]+)", text)) - {"../../.."}
        self.assertEqual(used, {"..", "setup", "Dockerfile", "compose.yaml.in", "firewall.service.in", "console-container-backup",
                                "../console-admin", "../nginx-site.conf.in"})
        for name in ("", *sorted(used)):
            path = f"{box}/{name}" if name else str(box)
            with self.subTest(path=path):
                (self.tmp / "not-roots").write_text(path + "\n", encoding="utf-8")
                done = self.install("--check")
                self.assertEqual((done.returncode, self.changed()), (1, []), self.told(done))
                self.assertIn(f"{path} isn't there, doesn't belong to root", done.stderr)
                (self.tmp / "not-roots").unlink()
                mode = Path(path).stat().st_mode & 0o777
                Path(path).chmod(mode | 0o020)
                done = self.install()
                Path(path).chmod(mode)
                self.assertEqual((done.returncode, self.changed()), (1, []), self.told(done))
        (self.tmp / "not-roots").write_text(f"{box}\n", encoding="utf-8")
        self.assertEqual(self.setup_("--print-nginx", "--host", HOST).returncode, 0)
        self.assertEqual(self.setup_("--print-firewall", "--nginx-user", "daemon").returncode, 0)
        for line in re.findall(r"(?m)^.*\btar -xf -.*$", (BOX / "README.md").read_text(encoding="utf-8")):
            self.assertIn("--no-same-permissions", line)

    def test_a_console_with_a_bot_of_its_own_is_not_taken(self) -> None:
        self.installed()
        path = self.dir / "data" / "config.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "local_bot": True}))
        done = self.install()
        self.assertEqual((done.returncode, self.changed()), (1, []), self.told(done))
        self.assertIn("a Bot of its own", done.stderr)


class Firewall(Box):

    def rules(self, *words: str) -> None:
        done = run(["bash", str(BOX / "setup"), "--print-firewall", "--nginx-user", "daemon", *words])
        started = values(unit(done.stdout)["Service"], "ExecStart")
        lines = [re.sub(r"^\S+/iptables -w (?:-A|-I) (\w+)(?: 1)? ", r"\1 ", line) for line in started if "/iptables " in line]
        (self.tmp / "rules").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def ends(self, done: subprocess.CompletedProcess, confined: bool) -> None:
        self.assertEqual(done.returncode, 0, self.told(done))
        said = "The firewall rules for the console's ports and user are in place."
        if confined:
            self.assertEqual(done.stdout.splitlines()[-1], said)
            self.assertNotIn("NOT CONFINED", done.stdout)
        else:
            self.assertNotIn(said, done.stdout)
            last = done.stdout.strip().split("\n\n")[-1]
            self.assertTrue(last.startswith("NOT CONFINED: "), done.stdout)
            self.assertTrue(last.endswith(f"--print-firewall --nginx-user USER --uid {UID} --phone-port {self.phone} "
                                          f"--remote-port {self.remote}"), last)

    def test_every_run_looks(self) -> None:
        self.ends(self.install("--check"), confined=False)
        first = self.install()
        self.ends(first, confined=False)
        self.assertLess(first.stdout.index("The console is running"), first.stdout.index("NOT CONFINED"))
        self.assertLess(first.stdout.index("Next, run these yourself"), first.stdout.index("NOT CONFINED"))
        own = ("--uid", UID, "--phone-port", str(self.phone), "--remote-port", str(self.remote))
        self.rules(*own)
        for words in ((), ("--check",)):
            self.ends(self.install(*words), confined=True)
        self.ends(self.install("--commit", self.second), confined=True)
        self.rules("--uid", UID)
        self.ends(self.install(), confined=False)
        self.rules(*own[2:], "--uid", "61001")
        self.ends(self.install(), confined=False)
        self.rules(*own)
        rules = self.tmp / "rules"
        rules.write_text(rules.read_text().replace("OUTPUT -j CODING_WAND_CONSOLE\n", ""), encoding="utf-8")
        self.ends(self.install("--commit", self.second, "--check"), confined=False)
        rules.unlink()
        self.ends(self.install(), confined=False)

    def test_it_says_when_it_could_not_look(self) -> None:
        self.installed()
        (self.tmp / "iptables-fails").touch()
        done = self.install()
        self.assertEqual(done.returncode, 0, self.told(done))
        self.assertTrue(done.stdout.strip().splitlines()[-1].startswith("COULD NOT LOOK whether the firewall"), done.stdout)
        (self.stubs / "iptables").unlink()
        script = self.scripts / "container" / "setup"
        script.write_text(script.read_text(encoding="utf-8").replace(":/usr/sbin:/sbin", ""), encoding="utf-8")
        done = self.install("--check")
        self.assertEqual(done.returncode, 0, self.told(done))
        self.assertTrue(done.stdout.strip().splitlines()[-1].startswith("COULD NOT LOOK whether the firewall"), done.stdout)


class Admin(Box):
    def setUp(self) -> None:
        super().setUp()
        self.installed()

    def test_the_commands_reach_the_console_in_the_container(self) -> None:
        mine = self.tmp / "mine"
        mine.mkdir(mode=0o700)
        target = mine / "home.keyfile"
        done = self.admin("add-machine", "home", "--keyfile", str(target))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"its keyfile: {target}", done.stdout)
        text = target.read_text(encoding="utf-8")
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        self.assertIn(f"site=https://{HOST}\n", text)
        key = re.search(r"(?m)^key=(\w{48})$", text).group(1)
        self.assertNotIn(key, done.stdout + done.stderr + (self.state / "calls").read_text())
        for path in [*self.dir.rglob("*"), *self.state.glob("*")]:
            if path.is_file():
                self.assertNotIn(key.encode(), path.read_bytes(), path)
        self.assertEqual([path for path in Path("/tmp").glob("zcb-console-machine.*")
                          if path.stat().st_uid == os.getuid() and time.time() - path.stat().st_mtime < 60], [])
        email = re.search(r"(?m)^email=(\S+)$", text).group(1)
        asked = run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "--noproxy", "*", "-K", "-",
                     f"http://127.0.0.1:{self.remote}/api/v1/users/me"], input=f'user = "{email}:{key}"\n')
        self.assertEqual(asked.stdout, "200", asked.stderr)

        done = self.admin("add-person", "--login", "ada", "--role", "owner", "--root", "/srv/made-up")
        self.assertEqual(done.returncode, 2)
        self.assertIn("no Bot of its own", done.stderr)
        done = self.admin("add-person", "--login", "ada", "--role", "owner", "--machine", "home", "--root", "/srv/made-up")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("WAND_WORKSPACE_ROOTS", done.stdout)
        self.assertIn("on home: roots /srv/made-up", self.admin("list-people").stdout)
        self.assertIn("ada", self.admin("list-users").stdout)
        self.assertIn("home", self.admin("list-machines").stdout)
        self.assertIn(f"https://{HOST}/", self.admin("link", "ada").stdout)
        self.assertEqual(self.admin("audit", "--tail", "3").returncode, 0)
        self.assertEqual(self.admin("rename-machine", "home", "attic").returncode, 0)
        self.assertEqual(self.admin("remove-machine", "attic").returncode, 0)
        buttons = mine / "buttons.json"
        buttons.write_text(json.dumps(BUTTONS_EXAMPLE), encoding="utf-8")
        done = self.admin("buttons", str(buttons))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.admin("buttons", "--show").stdout, buttons.read_text(encoding="utf-8"))
        self.assertEqual(self.admin("buttons", "--remove").returncode, 0)

    def test_what_is_refused_there(self) -> None:
        done = self.admin("adopt", "--person", "10", input="{}")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("no Bot of its own", done.stderr)
        done = self.admin("install", "--version", self.second)
        self.assertEqual(done.returncode, 1)
        self.assertIn("deploy/console/container/setup --commit", done.stderr)
        self.assertEqual(self.admin("--container", "--x", "list-people").returncode, 2)
        run([str(self.stubs / "docker"), "stop", "coding-wand-console"])
        done = self.admin("list-people")
        self.assertEqual(done.returncode, 1)
        self.assertIn("docker start coding-wand-console", done.stderr)

    def test_a_stopped_add_machine_leaves_nothing_in_the_container(self) -> None:
        mine = self.tmp / "mine"
        mine.mkdir(mode=0o700)
        began = time.time() - 1
        docker = self.stubs / "docker"
        real = docker.read_text(encoding="utf-8")
        docker.write_text(real.replace('elif verb == "exec":', f'elif verb == "exec":\n    if "add-machine" in rest: open({str(mine / "x")!r}, "w")', 1))
        done = self.admin("add-machine", "home", "--keyfile", str(mine / "x"))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("Remove the machine (remove-machine NAME), then add it again", done.stderr)
        self.assertEqual([path for path in Path("/tmp").glob("zcb-console-machine.*")
                          if path.stat().st_uid == os.getuid() and path.stat().st_mtime > began], [])


class Copies(Box):
    def setUp(self) -> None:
        super().setUp()
        self.installed()
        self.to = self.tmp / "copies"
        self.data = self.dir / "data"

    def copy(self) -> Path:
        done = run(["bash", str(self.scripts / "container" / "console-container-backup"), "--to", str(self.to)],
                   env={"PATH": "/usr/bin:/bin"})
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        self.assertEqual([path.name for path in self.to.iterdir() if path.name.startswith(".")], [".lock"])
        return Path(re.match(r"copied to (\S+);", done.stdout).group(1))

    def test_a_copy_of_a_console_that_is_in_use(self) -> None:
        self.assertEqual(self.admin("add-machine", "home", "--keyfile", str(self.tmp / "z")).returncode, 0)
        self.assertEqual(self.admin("add-person", "--login", "ada", "--machine", "home", "--root", "/srv/x").returncode, 0)
        self.assertTrue((self.data / "console.sqlite3-wal").stat().st_size, "its latest rows are in the -wal file")
        (self.data / "uploads" / "ab").mkdir()
        (self.data / "uploads" / "ab" / "one").write_bytes(b"made up, one")
        (self.data / "uploads" / "ab" / "link").symlink_to("/etc/hostname")
        (self.data / "uploads" / ".tmp" / "half").write_bytes(b"made up, half")
        first = self.copy()
        self.assertEqual((self.to.stat().st_mode & 0o777, first.stat().st_mode & 0o777), (0o700, 0o700))
        self.assertEqual({str(path.relative_to(first)) for path in first.rglob("*")},
                         {"console.sqlite3", "auth.sqlite3", "config.json", "uploads", "uploads/ab", "uploads/ab/one"})
        for name in ("console.sqlite3", "auth.sqlite3", "config.json"):
            self.assertEqual((first / name).stat().st_mode & 0o077, 0, name)
        with sqlite3.connect(first / "console.sqlite3") as db:
            self.assertEqual(db.execute("SELECT name FROM machines WHERE id > 1").fetchall(), [("home",)])
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone(), ("delete",))
        db.close()
        (self.data / "uploads" / "ab" / "two").write_bytes(b"made up, two")
        time.sleep(1.1)
        second = self.copy()
        self.assertEqual((first / "uploads/ab/one").stat().st_ino, (second / "uploads/ab/one").stat().st_ino)
        (self.data / "uploads" / "ab" / "one").unlink()
        (self.data / "uploads" / "ab" / "two").unlink()
        (self.data / "uploads" / "ab" / "link").unlink()
        (self.data / "uploads" / "ab").rmdir()
        time.sleep(1.1)
        third = self.copy()
        self.assertEqual(list((third / "uploads").iterdir()), [])
        self.assertEqual((second / "uploads/ab/two").read_bytes(), b"made up, two")
        self.assertEqual((first / "uploads/ab/one").read_bytes(), b"made up, one")

    def test_a_copy_put_back_is_the_console_of_that_day(self) -> None:
        self.assertEqual(self.admin("add-machine", "home", "--keyfile", str(self.tmp / "z")).returncode, 0)
        copy = self.copy()
        self.assertEqual(self.admin("add-machine", "later", "--keyfile", str(self.tmp / "y")).returncode, 0)

        def next_message(database: Path) -> int:
            db = sqlite3.connect(database)
            try:
                return db.execute("INSERT INTO messages (sender_id, topic, topic_key, content, ts) VALUES (1, 'x', 'x', 'x', 0)").lastrowid
            finally:
                db.rollback()
                db.close()
        self.assertEqual((next_message(self.data / "console.sqlite3"), next_message(copy / "console.sqlite3")), (1, 1_000_001))
        run([str(self.stubs / "docker"), "stop", "coding-wand-console"])
        self.data.rename(self.dir / "data.before")
        shutil.copytree(copy, self.data)
        run([str(self.stubs / "docker"), "restart", "coding-wand-console"])
        done = self.install()
        self.assertEqual((done.returncode, self.changed()), (0, []), self.told(done))
        listed = self.admin("list-machines").stdout
        self.assertTrue("home" in listed and "later" not in listed, listed)

    def test_a_directory_of_others_is_left_alone(self) -> None:
        def refused(path: Path) -> None:
            before = (path.lstat().st_mode, sorted(path.iterdir()))
            done = run(["bash", str(self.scripts / "container" / "console-container-backup"), "--to", str(path)])
            self.assertEqual((done.returncode, "Give the copies a directory of their own: --to DIR" in done.stderr), (1, True), done.stderr)
            self.assertEqual((path.lstat().st_mode, sorted(path.iterdir())), before)

        self.to.mkdir()
        (self.to / "made-up.tar").touch()
        self.to.chmod(0o755)
        refused(self.to)
        (self.to / ".lock").touch()
        self.copy()
        self.assertEqual(self.to.stat().st_mode & 0o777, 0o700)
        (self.tmp / "not-roots").write_text(f"{self.to}\n", encoding="utf-8")
        refused(self.to)
        (self.tmp / "not-roots").unlink()
        (self.tmp / "link").symlink_to(self.to)
        refused(self.tmp / "link")

    def test_seven_are_kept_and_a_failure_leaves_them(self) -> None:
        self.to.mkdir(mode=0o700)
        for day in range(1, 9):
            (self.to / f"2026-01-0{day}_031700").mkdir()
        (self.to / "something-else").mkdir()
        (self.to / ".making").mkdir()
        new = self.copy()
        self.assertEqual(sorted(path.name for path in self.to.iterdir() if path.name != ".lock"),
                         [*(f"2026-01-0{day}_031700" for day in range(3, 9)), new.name, "something-else"])
        before = sorted(path.name for path in self.to.iterdir())
        run([str(self.stubs / "docker"), "stop", "coding-wand-console"])
        (self.data / "auth.sqlite3").write_bytes(b"made up: no database " * 400)
        done = run(["bash", str(self.scripts / "container" / "console-container-backup"), "--to", str(self.to)])
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("no copy was made", done.stderr)
        self.assertEqual(sorted(path.name for path in self.to.iterdir()), before)


class Files(unittest.TestCase):

    def printed(self, *words: str) -> str:
        done = run(["bash", str(BOX / "setup"), *words])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotRegex(done.stdout, r"@[A-Z0-9_]+@")
        return done.stdout

    def test_shell_manners(self) -> None:
        for path in SCRIPTS:
            text = code(path.read_text(encoding="utf-8"))
            self.assertEqual(run(["bash", "-n", str(path)]).returncode, 0, path.name)
            self.assertIn("set -euo pipefail", text, path.name)
            self.assertEqual(re.findall(PATH_LINE, text), re.findall(PATH_LINE, (HERE / "install.sh").read_text(encoding="utf-8")))
            self.assertNotRegex(text, r"(?m)\beval\b|^\s*sudo\s", path.name)
            self.assertTrue(path.stat().st_mode & 0o100, path.name)
        help_text = run(["bash", str(BOX / "setup"), "--help"]).stdout
        for word in re.findall(r"--[a-z-]+", " ".join(re.findall(r"(?m)^        (--[a-z|-]+)\)", (BOX / "setup").read_text()))):
            self.assertIn(word, help_text)

    def test_nothing_of_a_real_place_is_written_down(self) -> None:
        for path in BOX.iterdir():
            text = path.read_text(encoding="utf-8")
            self.assertEqual(set(re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text)) - {"127.0.0.1"}, set(), path.name)
            self.assertNotRegex(text, r"/home/[a-z]", path.name)
            names = set(re.findall(r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|net|org|cn|io|dev)\b", text))
            self.assertEqual({name for name in names if not name.endswith("example.org")}, set(), path.name)

    def test_the_image_has_the_units_environment_and_command(self) -> None:
        text = (BOX / "Dockerfile").read_text(encoding="utf-8")
        environment = dict(word.split("=", 1) for word in re.search(r"(?ms)^ENV (.+?)\n\n", text).group(1).replace("\\\n", " ").split())
        service = unit((HERE / "coding-wand-console.service.in").read_text(encoding="utf-8"))["Service"]
        units = dict(value.split("=", 1) for value in values(service, "Environment"))
        self.assertEqual(set(environment), set(units))
        self.assertEqual({**units, "HOME": "", "PYTHONPATH": ""}, {**environment, "HOME": "", "PYTHONPATH": ""})
        (started,) = values(service, "ExecStart")
        self.assertEqual(started.replace("/usr/bin/", "").replace("@INSTANCE@", "/data").split(),
                         json.loads(re.search(r"(?m)^CMD (.+)$", text).group(1)))
        self.assertNotRegex(text, r"(?m)^(RUN|ADD|EXPOSE|VOLUME)")

    def test_the_container_is_as_closed_as_the_brief_of_it(self) -> None:
        try:
            import yaml
        except ImportError:
            self.skipTest("no yaml")
        text = (BOX / "compose.yaml.in").read_text(encoding="utf-8")
        for name, value in (("NAME", "coding-wand-console"), ("IMAGE", "coding-wand-console:" + "5e" * 20), ("UID", UID), ("DATA", "/srv/made-up/data"), ("TZ", "Etc/GMT+3")):
            text = text.replace(f"@{name}@", value)
        self.assertNotRegex(text, r"@[A-Z0-9_]+@")
        self.assertNotIn("$", text)
        box = yaml.safe_load(text)["services"]["console"]
        self.assertEqual((box["network_mode"], box["read_only"], box["cap_drop"], box["security_opt"], box["user"], box["pull_policy"]),
                         ("host", True, ["ALL"], ["no-new-privileges:true"], f"{UID}:{UID}", "never"))
        self.assertEqual([(mount["source"], mount["target"]) for mount in box["volumes"]], [("/srv/made-up/data", "/data")])
        self.assertNotIn("ports", box)
        self.assertEqual(box["logging"]["options"], {"max-size": "10m", "max-file": "3"})
        service = (HERE / "coding-wand-console.service.in").read_text(encoding="utf-8")
        limit = {name: re.findall(rf"(?m)^(?:@MACHINES@)?{name}=(\S+)$", service)[0] for name in ("MemoryMax", "MemorySwapMax", "TasksMax", "CPUQuota")}
        self.assertEqual(f"{box['cpus'] * 100:.0f}%", limit["CPUQuota"])
        memory = megabytes(limit["MemoryMax"])
        self.assertEqual((box["mem_limit"], box["memswap_limit"], box["pids_limit"]),
                         (f"{memory}m", f"{memory + megabytes(limit['MemorySwapMax'])}m", int(limit["TasksMax"])))

    def test_the_site_is_the_one_install_sh_makes(self) -> None:
        printed = self.printed("--print-nginx", "--host", HOST)
        with tempfile.TemporaryDirectory(prefix="zcb-console-container-test.") as tmp:
            Path(tmp, "config.env").write_text("WAND_WORKSPACE_ROOTS=/srv/made-up-work\n", encoding="utf-8")
            done = run(["bash", str(HERE / "install.sh"), "--host", HOST, "--render", f"{tmp}/out", "--machines", "--acme-webroot",
                        "/srv/made-up", "--bot-config", f"{tmp}/config.env", "--nginx-user", "daemon"])
            self.assertEqual(done.returncode, 0, done.stderr)
            ours = Path(tmp, "out", "nginx-site.conf").read_text(encoding="utf-8")
            places = (HERE / "layout.sh").read_text(encoding="utf-8")
            for name, theirs in (("PHONE_PORT", 18490), ("REMOTE_PORT", 18492)):
                (port,) = re.findall(rf"\b{name}=(\d+)", places)
                self.assertIn(f"127.0.0.1:{port};", ours)
                ours = ours.replace(f"127.0.0.1:{port};", f"127.0.0.1:{theirs};")
            self.assertTrue(printed.endswith("\n\n" + ours))
        other = self.printed("--print-nginx", "--host", HOST, "--phone-port", "28490", "--remote-port", "28492",
                             "--cert", "/srv/made-up/chain.pem", "--key", "/srv/made-up/key.pem", "--error-log", "/srv/made-up/error.log")
        for line in ("ssl_certificate /srv/made-up/chain.pem;", "ssl_certificate_key /srv/made-up/key.pem;", "error_log /srv/made-up/error.log crit;",
                     "proxy_pass http://127.0.0.1:28490;", "upstream zcbconsole_remote { server 127.0.0.1:28492; }"):
            self.assertIn(line, other)
        self.assertNotRegex(other, r"1849\d|letsencrypt/live|/var/log/nginx/zcb")

    def test_the_site_without_http2(self) -> None:
        with_it, without = (self.printed("--print-nginx", "--host", HOST, *words).splitlines() for words in ((), ("--no-http2",)))
        self.assertEqual([line for line in without if "http2" in line and not line.lstrip().startswith("#")], [])
        gone = [line for line in with_it if line not in without]
        self.assertEqual(gone, ["    listen 443 ssl http2;", "    listen [::]:443 ssl http2;", "    http2_max_concurrent_streams 64;"])
        self.assertEqual([line for line in without if line not in with_it], ["    listen 443 ssl;", "    listen [::]:443 ssl;"])

    def test_nginx_takes_the_site(self) -> None:
        for words in ((), ("--no-http2",)):
            with self.subTest(words=words):
                self.nginx_takes(*words)

    def nginx_takes(self, *words: str) -> None:
        if shutil.which("nginx", path="/usr/sbin:/usr/bin") is None or shutil.which("openssl") is None:
            self.skipTest("no nginx or no openssl")
        with tempfile.TemporaryDirectory(prefix="zcb-console-container-test.") as tmp:
            prefix = Path(tmp)
            (prefix / "cert").mkdir()
            made = run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", f"/CN={HOST}",
                        "-keyout", f"{tmp}/cert/privkey.pem", "-out", f"{tmp}/cert/fullchain.pem"])
            self.assertEqual(made.returncode, 0, made.stderr)
            (prefix / "site.conf").write_text(private(self.printed("--print-nginx", "--host", HOST, *words), prefix), encoding="utf-8")
            temp = "".join(f"{kind}_temp_path {tmp}/{kind};\n" for kind in ("client_body", "proxy", "fastcgi", "uwsgi", "scgi"))
            (prefix / "nginx.conf").write_text(f"pid {tmp}/pid;\nerror_log {tmp}/error.log;\nevents {{}}\nhttp {{\naccess_log off;\n{temp}"
                                               f"include {tmp}/site.conf;\n}}\n", encoding="utf-8")
            done = run(["/usr/sbin/nginx", "-t", "-p", tmp, "-c", f"{tmp}/nginx.conf"])
            self.assertTrue(done.returncode == 0 or "Permission denied" in done.stderr and "bind() to" in done.stderr, done.stderr)

    def test_the_firewall_unit(self) -> None:
        text = self.printed("--print-firewall", "--nginx-user", "daemon", "--uid", "61234", "--phone-port", "28490", "--remote-port", "28492")
        self.assertEqual(run(["bash", str(BOX / "setup"), "--print-firewall"]).returncode, 2)
        again = re.search(r"(?m)^#   \.\.\. setup (.+) \\$", text).group(1)
        self.assertEqual(self.printed(*again.split()), text)
        (typed,) = re.findall(r"(?m)^bash \S+/setup (--print-firewall .+) > ", (BOX / "README.md").read_text(encoding="utf-8"))
        for word in ("--nginx-user", "--uid", "--phone-port", "--remote-port"):
            self.assertIn(word, typed)
        service = unit(text)["Service"]
        rules = [re.sub(r"^\S*/iptables -w ", "", line) for line in values(service, "ExecStart") if "/iptables " in line]
        ports = "-o lo -d 127.0.0.1 -p tcp -m multiport --dports 28490,28492"
        self.assertEqual(rules, ["-N CODING_WAND_CONSOLE",
                                 "-A CODING_WAND_CONSOLE -m owner --uid-owner 61234 -o lo -s 127.0.0.1 -p tcp -m multiport --sports "
                                 "28490,28492 -m conntrack --ctstate ESTABLISHED -j RETURN",
                                 "-A CODING_WAND_CONSOLE -m owner --uid-owner 61234 -j REJECT",
                                 "-A CODING_WAND_CONSOLE -m conntrack ! --ctstate NEW -j RETURN",
                                 f"-A CODING_WAND_CONSOLE {ports} -m owner --uid-owner 0 -j RETURN",
                                 f"-A CODING_WAND_CONSOLE {ports} -m owner --uid-owner daemon -j RETURN",
                                 f"-A CODING_WAND_CONSOLE {ports} -j REJECT --reject-with tcp-reset",
                                 "-I OUTPUT 1 -j CODING_WAND_CONSOLE"])
        six = [re.sub(r"^\S*/ip6tables -w ", "", line) for line in values(service, "ExecStart") if "/ip6tables " in line]
        self.assertIn(six, ([], ["-N CODING_WAND_CONSOLE", "-A CODING_WAND_CONSOLE -m owner --uid-owner 61234 -j REJECT",
                                 "-I OUTPUT 1 -j CODING_WAND_CONSOLE"]))
        self.assertEqual(values(unit(text)["Unit"], "After"), ["iptables.service ip6tables.service firewalld.service ufw.service"])
        self.assertEqual(values(unit(text)["Unit"], "Before"), ["docker.service"])
        gone = ["-D OUTPUT -j CODING_WAND_CONSOLE", "-F CODING_WAND_CONSOLE", "-X CODING_WAND_CONSOLE"]
        for key in ("ExecStartPre", "ExecStop"):
            self.assertEqual([re.sub(r"^-\S*/iptables -w ", "", line) for line in values(service, key) if "/iptables " in line], gone, key)
        legacy = shutil.which("iptables-legacy", path="/usr/sbin:/usr/bin")
        if legacy and os.getuid() != 0:
            for line in [*values(service, "ExecStart"), *values(service, "ExecStop")]:
                tool = legacy.replace("iptables", "ip6tables") if "/ip6tables " in line else legacy
                done = run([tool, *line.split()[1:]])
                self.assertNotEqual(done.returncode, 2, f"{line}: {done.stderr}")
        analyze = shutil.which("systemd-analyze")
        if analyze:
            with tempfile.TemporaryDirectory(prefix="zcb-console-container-test.") as tmp:
                Path(tmp, "coding-wand-console-firewall.service").write_text(text, encoding="utf-8")
                done = run([analyze, "verify", "--man=no", f"{tmp}/coding-wand-console-firewall.service"])
                self.assertNotIn("coding-wand-console-firewall", done.stderr, done.stderr)

    def test_the_readme_types_words_the_scripts_take(self) -> None:
        text = (BOX / "README.md").read_text(encoding="utf-8")
        words = (BOX / "setup").read_text(encoding="utf-8")
        for line in re.findall(r"(?m)^.*container/setup .*$", text):
            for word in re.findall(r"(?<=\s)--[a-z-]+", line):
                self.assertRegex(words, rf"(?m)^\s+(--[a-z|-]+\|)?{word}[|)]", line)


if __name__ == "__main__":
    unittest.main()
