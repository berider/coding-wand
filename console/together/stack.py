#!/usr/bin/env python3
"""The real stack for a real browser: one pair (the service, a Bot of its own, the fake CLIs), one
person, and in front of the service an entrance that passes what the deployment's nginx passes and
nothing else. `page_e2e.cjs` starts this and drives a browser against it.

    python console/together/stack.py [DIR]

Without DIR everything lives in a temporary directory that is removed at the end. Once both processes
run it prints one JSON line (`{"ready": true, "origin": …}`), then reads one JSON command per line
from standard input and answers each with one JSON line. It ends, and stops everything it started,
when its input ends.

    {"op": "link"}                         a one-time link, as the login module's command line prints it
    {"op": "code"} / {"op": "wrong_code"}  the person's authenticator: the current code, or six digits that are none
    {"op": "stop_service"} / "start_service" / "stop_bot" / "start_bot"
    {"op": "entrance"}                     what the entrance refused and how much it passed, since the last "entrance"
    {"op": "logs"}                         the end of both logs

A second machine (another computer whose Bot the same service drives), made only when asked, so that
everything before is one machine:

    {"op": "machine_add"}                  `add-machine`, roots there for the person, its Bot started: its
                                           id, name, the person's root there and its directories
    {"op": "machine_stop_bot"} / "machine_start_bot"
    {"op": "machine_remove"}               `remove-machine`
    {"op": "notice", "topic": …, "text": …}  a message with machine 1's Bot's key into a topic that is no
                                           conversation: a notice
    {"op": "reached", "text": …}           whether the text reached machine 1's fake CLIs ("here") and
                                           machine 2's ("there")

The entrance stands in for nginx (deploy/console/nginx-site.conf.in): the browser only ever talks to it.
What the page needs from a path nginx does not proxy therefore fails here as it would in the
deployment, and the refusal is on record. The service's public origin is the entrance's address, as it
is nginx's in the deployment; the cookies are the plain-http ones (`serve --insecure-cookies`: the
service refuses an http origin without it). It stands in for nginx as installed with --machines: the
Bots' API (`/api/v1/`) and a Bot's downloads go to the third listener, so a second machine's Bot comes
in through it as it would through nginx.
"""

from __future__ import annotations

import argparse
import base64
import configparser
import http.client
import json
import re
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode, urlsplit

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from together.harness import Authenticator
from together.pair import OtherMachine, Pair, PairError, free_port, reached

PASS_EXACT = ("/", "/sw.js", "/manifest.webmanifest", "/auth")
PASS_PREFIX = ("/static/", "/auth/", "/c/", "/user_uploads/")
_NOT_FORWARDED = ("host", "connection", "keep-alive", "proxy-connection", "transfer-encoding", "upgrade", "te",
                  "x-real-ip", "x-forwarded-for")
_NOT_RETURNED = ("connection", "keep-alive", "transfer-encoding")


MACHINES_PREFIX = ("/api/v1/",)


def post_as_the_bot(keyfile: Path, topic: str, text: str) -> None:
    settings = configparser.ConfigParser(interpolation=None)
    settings.read(keyfile, encoding="utf-8")
    api = settings["api"]
    site = urlsplit(api["site"])
    connection = http.client.HTTPConnection(site.hostname, site.port, timeout=30)
    try:
        connection.request(
            "POST", "/api/v1/messages", body=urlencode({"type": "stream", "to": "1", "topic": topic, "content": text}),
            headers={"Authorization": "Basic " + base64.b64encode(f"{api['email']}:{api['key']}".encode()).decode(),
                     "Content-Type": "application/x-www-form-urlencoded"})
        answer = connection.getresponse()
        said = answer.read(2000).decode("utf-8", "replace")
    finally:
        connection.close()
    if answer.status != 200:
        raise PairError(f"the Bot's listener did not take the message: HTTP {answer.status} {said[:200]}")


def passes(path: str) -> bool:
    return path in PASS_EXACT or path.startswith(PASS_PREFIX)


def to_machines(path: str, authorization: str | None) -> bool:
    return path.startswith(MACHINES_PREFIX) or (path.startswith("/user_uploads/")
                                                and (authorization or "").startswith("Basic "))


class Entrance(ThreadingHTTPServer):

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, upstream_port: int = 0, machines_port: int = 0) -> None:
        super().__init__(("127.0.0.1", 0), _EntranceHandler)
        self.upstream_port = upstream_port
        self.machines_port = machines_port
        self.lock = threading.Lock()
        self.refused: list[list[str]] = []
        self.passed = 0

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    def report(self) -> dict[str, object]:
        with self.lock:
            refused, passed = self.refused, self.passed
            self.refused, self.passed = [], 0
        return {"refused": refused, "passed": passed}


class _EntranceHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: Entrance

    def log_message(self, format: str, *args: object) -> None:
        pass

    def _plain(self, status: int, text: str) -> None:
        body = f"<html><body><center><h1>{status} {text}</h1></center></body></html>\n".encode("ascii")
        self.send_response_only(status, text)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _serve(self) -> None:
        path = self.path.partition("?")[0]
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        machines = bool(self.server.machines_port) and to_machines(path, self.headers.get("Authorization"))
        if not machines and not passes(path):
            with self.server.lock:
                self.server.refused.append([self.command, path])
            self._plain(404, "Not Found")
            return
        with self.server.lock:
            self.server.passed += 1
        upstream = http.client.HTTPConnection("127.0.0.1", self.server.machines_port if machines else self.server.upstream_port,
                                              timeout=3600 if path == "/c/events" else 120)
        try:
            upstream.putrequest(self.command, self.path, skip_host=True, skip_accept_encoding=True)
            for name, value in self.headers.items():
                if name.lower() not in _NOT_FORWARDED:
                    upstream.putheader(name, value)
            upstream.putheader("Host", self.server.origin.partition("://")[2])
            upstream.putheader("X-Real-IP", self.client_address[0])
            upstream.putheader("Connection", "close")
            upstream.endheaders(body)
            answer = upstream.getresponse()
        except OSError:
            upstream.close()
            self._plain(502, "Bad Gateway")
            return
        try:
            self.send_response_only(answer.status, answer.reason)
            for name, value in answer.getheaders():
                if name.lower() not in _NOT_RETURNED:
                    self.send_header(name, value)
            if answer.getheader("Content-Length") is None:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            while chunk := answer.read1(65536):
                self.wfile.write(chunk)
                self.wfile.flush()
        except OSError:
            self.close_connection = True
        finally:
            upstream.close()

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _serve


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="stack.py", description=__doc__.split("\n\n")[0])
    parser.add_argument("dir", nargs="?", help="where everything is kept (default: a temporary directory)")
    args = parser.parse_args(argv)
    temporary = None if args.dir else tempfile.TemporaryDirectory(prefix="zcbp-")
    root = Path(args.dir or temporary.name).resolve()
    entrance = Entrance()
    threading.Thread(target=entrance.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()
    pair = Pair(root, fake_cli=True, service_settings={"public_origin": entrance.origin, "longpoll_seconds": 2.0,
                                                       "messages_per_minute": 600, "remote_bot_port": free_port()})
    others: list[OtherMachine] = []

    def say(data: dict[str, object]) -> None:
        print(json.dumps(data, ensure_ascii=False), flush=True)

    try:
        pair.setup()
        entrance.upstream_port = pair.phone_port
        entrance.machines_port = int(pair.service_settings["remote_bot_port"])
        home = pair.work / "ada"
        projects = [home / "harbor-api", home / "night-jobs"]
        for project in projects:
            project.mkdir(parents=True, exist_ok=True)
            (project / "README.md").write_text("made up for the test\n", encoding="utf-8")
        person = pair.add_person("ada", "owner", [str(home)])
        codes = Authenticator(person.secret)
        pair.start_service()
        pair.start_bot()
        say({"ready": True, "origin": entrance.origin, "name": person.name, "root": str(home),
             "projects": [str(project) for project in projects]})
        def machine_add() -> dict[str, object]:
            if others:
                raise PairError("one second machine only")
            other = OtherMachine(pair, "家里的电脑")
            other.setup()
            others.append(other)
            keyfile = other.bot_dir / "keyfile"
            keyfile.write_text(re.sub(r"site=.*", f"site={entrance.origin}", keyfile.read_text(encoding="utf-8")),
                               encoding="utf-8")
            there = other.work / "ada"
            made = [there / "garden-site", there / "only-at-home"]
            for project in made:
                project.mkdir(parents=True, exist_ok=True)
                (project / "README.md").write_text("made up for the test\n", encoding="utf-8")
            other.give_roots(person, [str(there)])
            other.start_bot()
            return {"machine": other.machine_id, "name": other.name, "root": str(there),
                    "projects": [str(project) for project in made]}

        def machine() -> OtherMachine:
            if not others:
                raise PairError("no second machine: machine_add first")
            return others[0]

        operations = {
            "machine_add": machine_add,
            "machine_stop_bot": lambda: machine().stop_bot(),
            "machine_start_bot": lambda: machine().start_bot(),
            "machine_remove": lambda: {"said": pair.console_admin("remove-machine", machine().name).strip()},
            "link": lambda: {"url": pair.link(person.name)},
            "code": lambda: {"code": codes.code()},
            "wrong_code": lambda: {"code": codes.wrong_code()},
            "stop_service": pair.stop_service, "start_service": pair.start_service,
            "stop_bot": pair.stop_bot, "start_bot": pair.start_bot,
            "entrance": entrance.report,
            "logs": lambda: {"logs": pair.logs()},
        }
        for line in sys.stdin:
            if not line.strip():
                continue
            asked = None
            try:
                command = json.loads(line)
                asked = command.get("id")
                if command["op"] == "reached":
                    text = str(command["text"])
                    answer = {"here": reached(pair.home, text), "there": bool(others) and reached(others[0].home, text)}
                elif command["op"] == "notice":
                    post_as_the_bot(pair.bot_dir / "keyfile", str(command["topic"]), str(command["text"]))
                    answer = {}
                else:
                    answer = operations[command["op"]]() or {}
                say({"id": asked, "ok": True, **answer})
            except Exception as error:
                say({"id": asked, "ok": False, "error": f"{type(error).__name__}: {error}"})
        return 0
    except PairError as error:
        say({"ready": False, "error": str(error)})
        return 1
    finally:
        for other in others:
            other.stop_bot()
        pair.stop()
        entrance.shutdown()
        entrance.server_close()
        if temporary is not None:
            temporary.cleanup()


if __name__ == "__main__":
    sys.exit(main())
