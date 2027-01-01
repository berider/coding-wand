
from __future__ import annotations

import contextlib
import errno
import http.client
import io
import json
import logging
import re
import socket
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from tests.fake_auth import COOKIE, FakeAuth
from zcb_console.__main__ import main as admin
from zcb_console.config import Config
from zcb_console.server import App

ORIGIN = "https://console.example.test"
REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"
logging.getLogger("zcb_console").setLevel(logging.WARNING)


def run_admin(*argv: str) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = admin(list(argv))
    if code != 0:
        raise AssertionError(f"admin {argv} exited {code}: {out.getvalue()}")
    return out.getvalue()


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Instance:

    def __init__(self, **overrides: Any) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="zcbc-")
        self.root = Path(self._tmp.name)
        self.dir = self.root / "instance"
        run_admin("init", "--dir", str(self.dir), "--public-origin", ORIGIN, "--phone-port", "0", "--bot-port", "0",
                  "--language", overrides.get("language", "zh"),
                  *(["--no-local-bot"] if overrides.get("local_bot") is False else []))
        config = Config.load(self.dir)
        for key, value in overrides.items():
            setattr(config, key, value)
        self.config = config
        self.static = self.root / "static"
        self.static.mkdir()
        self.version_path = self.root / "opt" / "app" / "VERSION"
        self.status_path = self.root / "opt" / "release.json"
        self.version_path.parent.mkdir(parents=True)
        self.app = self.make_app()
        self.auth: FakeAuth = self.app.auth
        self.phone_port, self.bot_port = self.start_app()
        rc = self.dir / "keyfile"
        if self.config.local_bot:
            rc.write_text(re.sub(r"site=.*", f"site=http://127.0.0.1:{self.bot_port}", rc.read_text()))
        self.keyfile = rc

    def start_app(self) -> tuple[int, int]:
        for left in reversed(range(5)):
            try:
                return self.app.start()
            except OSError as exc:
                if exc.errno != errno.EADDRINUSE or not self.config.remote_bot_port or not left:
                    raise
                for server in self.app.servers:
                    server.server_close()
                self.config.remote_bot_port = free_port()
        raise AssertionError("not reached")

    def make_app(self) -> App:
        app = App(self.config, lambda on_session_end: FakeAuth(on_session_end), static_dir=self.static,
                  version_path=self.version_path, status_path=self.status_path)
        app.poll_interval = 0.01
        app.presence_seconds = 0.02
        return app

    def person(self, name: str, auth_user: int, *, role: str = "member", roots: tuple[str, ...] | None = None) -> Phone:
        roots = roots if roots is not None else (f"/srv/work/{name.lower()}",)
        run_admin("add-person", "--dir", str(self.dir), "--auth-user", str(auth_user), "--name", name,
                  *[arg for root in roots for arg in ("--root", root)])
        return self.device(name, auth_user, role=role)

    def device(self, name: str, auth_user: int, *, role: str = "member") -> Phone:
        phone = Phone(self.phone_port)
        phone.cookie = self.auth.login(auth_user, name, role)
        return phone

    def topic(self, conversation: int) -> str:
        return self.app.store.conversation(conversation)["topic"]

    def bot_key(self) -> tuple[str, str]:
        text = self.keyfile.read_text()
        return re.search(r"email=(.*)", text).group(1).strip(), re.search(r"key=(.*)", text).group(1).strip()

    def close(self) -> None:
        self.app.stop()
        self._tmp.cleanup()


class Phone:

    def __init__(self, port: int, *, origin: str | None = ORIGIN) -> None:
        self.port = port
        self.cookie: str | None = None
        self.origin = origin

    def request(self, method: str, path: str, body: Any = None, *, headers: dict[str, str] | None = None,
                raw: bytes | None = None, xzcb: bool = True) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        sent = {} if headers is None else dict(headers)
        if self.cookie:
            sent.setdefault("Cookie", f"{COOKIE}={self.cookie}")
        if method != "GET":
            if xzcb:
                sent.setdefault("X-ZCB", "1")
            if self.origin:
                sent.setdefault("Origin", self.origin)
        data = raw
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            sent.setdefault("Content-Type", "application/json")
        try:
            conn.request(method, path, body=data, headers=sent)
            response = conn.getresponse()
            payload = response.read()
            return response.status, {k.lower(): v for k, v in response.getheaders()}, payload
        finally:
            conn.close()

    def json(self, method: str, path: str, body: Any = None, **kwargs: Any) -> tuple[int, Any]:
        status, _, payload = self.request(method, path, body, **kwargs)
        try:
            return status, json.loads(payload.decode("utf-8")) if payload else None
        except ValueError:
            return status, payload

    def upload(self, name: str, data: bytes) -> tuple[int, Any]:
        return self.json("PUT", f"/c/upload?name={quote(name)}", raw=data,
                         headers={"Content-Type": "application/octet-stream"})

    def new(self, cwd: str, *, backend: str = "claude", **extra: Any) -> dict[str, Any]:
        status, data = self.json("POST", "/c/new", {"backend": backend, "cwd": cwd, **extra})
        assert status == 200, (status, data)
        return data["conversation"]

    def send(self, conversation: int, content: str, **extra: Any) -> tuple[int, Any]:
        return self.json("POST", "/c/send", {"conversation": conversation, "content": content, **extra})

    def messages(self, conversation: int) -> list[dict[str, Any]]:
        status, data = self.json("GET", f"/c/messages?conversation={conversation}&limit=100")
        assert status == 200, (status, data)
        return data["messages"]


class EventStream:

    def __init__(self, phone: Phone) -> None:
        self.conn = http.client.HTTPConnection("127.0.0.1", phone.port, timeout=10)
        self.conn.request("GET", "/c/events", headers={"Cookie": f"{COOKIE}={phone.cookie}"})
        self.response = self.conn.getresponse()
        self.headers = {k.lower(): v for k, v in self.response.getheaders()}

    def line(self) -> bytes:
        return self.response.fp.readline()

    def next(self) -> tuple[str, Any] | None:
        name = None
        while True:
            line = self.line()
            if not line:
                return None
            text = line.decode("utf-8").rstrip("\n")
            if text.startswith("event: "):
                name = text[len("event: "):]
            elif text.startswith("data: ") and name:
                return name, json.loads(text[len("data: "):])

    def until(self, wanted: str) -> Any:
        while True:
            event = self.next()
            assert event is not None, f"the stream ended before a {wanted} event"
            if event[0] == wanted:
                return event[1]

    def close(self) -> None:
        with contextlib.suppress(OSError, AttributeError):
            self.conn.sock.shutdown(socket.SHUT_RDWR)
        self.conn.close()


class BotQueue:

    def __init__(self, app: App) -> None:
        self.app = app
        self.queue = app.hub.register()
        self.acked = -1

    def messages(self) -> list[dict[str, Any]]:
        events = self.app.hub.poll(self.queue.queue_id, self.acked, block=False, timeout=0) or []
        self.acked = max([self.acked] + [event["id"] for event in events])
        return [event["message"] for event in events if event["type"] == "message"]

    def lines(self) -> list[tuple[str, str]]:
        return [(message["subject"], message["content"]) for message in self.messages()]


class LinkBot:

    def __init__(self, app: App, answer: Any) -> None:
        self.app = app
        self.answer = answer
        self.asked: list[tuple[str, dict[str, Any]]] = []
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self.stop.is_set():
            for query in self.app.link.poll(0.05):
                self.asked.append((query["op"], query["args"]))
                answer = self.answer(query["op"], query["args"])
                if answer is not None:
                    self.app.link.answer(query["id"], answer)

    def __enter__(self) -> LinkBot:
        self.thread.start()
        deadline = time.monotonic() + 5
        while not self.app.link.connected():
            assert time.monotonic() < deadline, "the link's poll never started"
            time.sleep(0.005)
        return self

    def __exit__(self, *exc: Any) -> None:
        self.stop.set()
        self.thread.join(timeout=5)


def raw_exchange(port: int, data: bytes, wait: float = 1.5) -> bytes:
    sock = socket.create_connection(("127.0.0.1", port), timeout=wait)
    received = b""
    try:
        sock.sendall(data)
        while True:
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                break
            if not chunk:
                break
            received += chunk
    finally:
        sock.close()
    return received
