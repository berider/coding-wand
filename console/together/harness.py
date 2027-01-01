
from __future__ import annotations

import contextlib
import http.client
import json
import socket
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, urlsplit

from together.pair import BACKENDS, Pair, Person
from zcb_auth import totp

PATIENCE = 90.0


class Authenticator:

    def __init__(self, secret: str) -> None:
        self.secret = secret
        self.last_step = -1

    def code(self) -> str:
        step = max(self.last_step + 1, totp.step_of(time.time()))
        while step > totp.step_of(time.time()) + totp.WINDOW:
            time.sleep(0.5)
        self.last_step = step
        return totp.code_at(self.secret, step * totp.STEP)

    def wrong_code(self) -> str:
        present = totp.step_of(time.time())
        good = {totp.code_at(self.secret, step * totp.STEP) for step in range(present - 2, present + 4)}
        return next(code for code in ("000000", "111111", "222222", "333333", "444444", "555555", "666666")
                    if code not in good)


class Browser:

    _peers = iter(range(1, 250))

    def __init__(self, pair: Pair) -> None:
        self.port = pair.phone_port
        self.origin = pair.origin
        self.cookies: dict[str, str] = {}
        self.peer = f"198.51.100.{next(Browser._peers)}"

    def _headers(self, method: str, extra: dict[str, str] | None) -> dict[str, str]:
        sent = {"X-Real-IP": self.peer}
        if self.cookies:
            sent["Cookie"] = "; ".join(f"{name}={value}" for name, value in self.cookies.items())
        if method != "GET":
            sent["X-ZCB"] = "1"
            sent["Origin"] = self.origin
        sent.update(extra or {})
        return sent

    def _take_cookies(self, response: http.client.HTTPResponse) -> None:
        for header in response.headers.get_all("Set-Cookie") or []:
            pair, _, attributes = header.partition(";")
            name, _, value = pair.strip().partition("=")
            if "max-age=0" in attributes.lower().replace(" ", "") or not value:
                self.cookies.pop(name, None)
            else:
                self.cookies[name] = value

    def request(self, method: str, path: str, body: Any = None, *, raw: bytes | None = None,
                headers: dict[str, str] | None = None, timeout: float = 60.0) -> tuple[int, dict[str, str], bytes]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        sent = self._headers(method, headers)
        data = raw
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            sent.setdefault("Content-Type", "application/json")
        try:
            connection.request(method, path, body=data, headers=sent)
            response = connection.getresponse()
            payload = response.read()
            self._take_cookies(response)
            return response.status, {key.lower(): value for key, value in response.getheaders()}, payload
        finally:
            connection.close()

    def json(self, method: str, path: str, body: Any = None, **more: Any) -> tuple[int, Any]:
        status, _, payload = self.request(method, path, body, **more)
        try:
            return status, json.loads(payload.decode("utf-8")) if payload else None
        except ValueError:
            return status, payload

    def get(self, path: str) -> Any:
        status, data = self.json("GET", path)
        assert status == 200, (path, status, data)
        return data

    def post(self, path: str, body: Any) -> Any:
        status, data = self.json("POST", path, body)
        assert status == 200, (path, status, data)
        return data


    def enrol(self, link: str, code: str, device_name: str = "test device") -> tuple[int, Any]:
        parts = urlsplit(link)
        assert parts.path == "/auth/enroll" and parts.fragment, link
        status, _, _ = self.request("GET", parts.path)
        assert status == 200, f"the enrol page answered {status}"
        return self.json("POST", "/auth/enroll", {"token": parts.fragment, "code": code, "device_name": device_name})

    def new(self, cwd: str, backend: str, **extra: Any) -> dict[str, Any]:
        return self.post("/c/new", {"backend": backend, "cwd": cwd, **extra})["conversation"]

    def send(self, conversation: int, content: str, **extra: Any) -> int:
        return self.post("/c/send", {"conversation": conversation, "content": content,
                                     "client_id": str(uuid.uuid4()), **extra})["id"]

    def messages(self, conversation: int) -> list[dict[str, Any]]:
        return self.get(f"/c/messages?conversation={conversation}&limit=100")["messages"]

    def conversation(self, conversation: int) -> dict[str, Any] | None:
        listed = self.get("/c/conversations")["conversations"] + self.get("/c/conversations?archived=1")["conversations"]
        return next((item for item in listed if item["id"] == conversation), None)

    def upload(self, name: str, data: bytes) -> dict[str, Any]:
        status, answer = self.json("PUT", f"/c/upload?name={quote(name)}", raw=data,
                                   headers={"Content-Type": "application/octet-stream"})
        assert status == 200, (status, answer)
        return answer


class Events(threading.Thread):

    def __init__(self, browser: Browser) -> None:
        super().__init__(daemon=True)
        self.connection = http.client.HTTPConnection("127.0.0.1", browser.port, timeout=600)
        self.connection.request("GET", "/c/events", headers=browser._headers("GET", None))
        self.response = self.connection.getresponse()
        self.status = self.response.status
        self.events: list[tuple[str, Any]] = []
        self.lock = threading.Lock()
        self.ended = threading.Event()
        self.start()

    def run(self) -> None:
        name = None
        try:
            while True:
                line = self.response.fp.readline()
                if not line:
                    return
                text = line.decode("utf-8").rstrip("\n")
                if text.startswith("event: "):
                    name = text[len("event: "):]
                elif text.startswith("data: ") and name:
                    with self.lock:
                        self.events.append((name, json.loads(text[len("data: "):])))
                    name = None
        except (OSError, ValueError):
            return
        finally:
            self.ended.set()

    def all(self, name: str | None = None) -> list[Any]:
        with self.lock:
            return [data for kind, data in self.events if name is None or kind == name]

    def close(self) -> None:
        with contextlib.suppress(OSError, AttributeError):
            self.connection.sock.shutdown(socket.SHUT_RDWR)
        self.connection.close()


class PairCase(unittest.TestCase):

    PEOPLE: tuple[tuple[str, str], ...] = (("ada", "owner"),)
    BACKENDS: tuple[str, ...] = BACKENDS
    FAKE_ENV: dict[str, str] = {}
    SERVICE_SETTINGS: dict[str, object] = {"longpoll_seconds": 2.0, "messages_per_minute": 600}
    START_BOT = True
    pair: Pair
    people: dict[str, Person]
    codes: dict[str, Authenticator]
    _browsers: dict[str, Browser]

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="zcbt-")
        cls.addClassCleanup(cls._tmp.cleanup)
        cls.pair = Pair(Path(cls._tmp.name), fake_cli=True, backends=cls.BACKENDS, fake_env=cls.FAKE_ENV,
                        service_settings=cls.SERVICE_SETTINGS)
        cls.pair.setup()
        cls.addClassCleanup(cls.pair.stop)
        cls.people, cls.codes, cls._browsers = {}, {}, {}
        for name, role in cls.PEOPLE:
            root = cls.pair.work / name
            (root / "proj").mkdir(parents=True)
            (root / "proj" / "README.md").write_text("made up for the test\n", encoding="utf-8")
            cls.people[name] = cls.pair.add_person(name, role, [str(root)])
            cls.codes[name] = Authenticator(cls.people[name].secret)
        cls.pair.start_service()
        if cls.START_BOT:
            cls.pair.start_bot()


    def explain(self, what: str) -> str:
        return f"{what}\n{self.pair.logs()}"

    def wait_for(self, what: str, check: Callable[[], Any], timeout: float = PATIENCE) -> Any:
        deadline = time.monotonic() + timeout
        last: Any = None
        while time.monotonic() < deadline:
            last = check()
            if last:
                return last
            time.sleep(0.1)
        self.fail(self.explain(f"timed out after {timeout:.0f} s waiting for {what}; last seen: {last!r}"))

    def enrolled(self, name: str, device: str = "test device") -> Browser:
        browser = Browser(self.pair)
        status, answer = browser.enrol(self.pair.link(name), self.codes[name].code(), device)
        self.assertEqual(status, 200, self.explain(f"enrolment of {name} refused: {answer}"))
        return browser

    def browser(self, name: str) -> Browser:
        if name not in self._browsers:
            self._browsers[name] = self.enrolled(name)
        return self._browsers[name]

    def events(self, browser: Browser) -> Events:
        stream = Events(browser)
        self.addCleanup(stream.close)
        self.assertEqual(stream.status, 200, "GET /c/events")
        return stream

    def project(self, name: str) -> str:
        return str(self.pair.work / name / "proj")

    def bot_message(self, browser: Browser, conversation: int, needle: str, after: int = 0,
                    timeout: float = PATIENCE) -> dict[str, Any]:
        return self.wait_for(f"a message of the Bot's with {needle!r} in conversation {conversation}", lambda: next(
            (m for m in browser.messages(conversation) if m["from"] == "bot" and m["id"] > after
             and needle in m["content"]), None), timeout)

    def conversation(self, browser: Browser, name: str, backend: str, title: str | None = None) -> int:
        made = browser.new(self.project(name), backend, **({"title": title} if title else {}))
        self.bot_message(browser, made["id"], "已新建")
        return made["id"]

    def ask(self, browser: Browser, conversation: int, text: str, **extra: Any) -> tuple[int, dict[str, Any]]:
        sent = browser.send(conversation, text, **extra)
        return sent, self.wait_for(f"the Bot's answer to {text!r}", lambda: next(
            (m for m in browser.messages(conversation) if m["id"] > sent and m["from"] == "bot" and m["kind"] == ""),
            None))

    def cards_after(self, browser: Browser, conversation: int, message_id: int) -> list[dict[str, Any]]:
        return [m for m in browser.messages(conversation) if m["id"] > message_id and m["kind"] == "progress"]

    def message(self, browser: Browser, conversation: int, message_id: int) -> dict[str, Any]:
        return next(m for m in browser.messages(conversation) if m["id"] == message_id)

    def settled(self, browser: Browser, conversation: int, message_id: int) -> dict[str, Any]:
        return self.wait_for(f"an outcome mark on message {message_id}", lambda: (
            lambda m: m if {"check", "cross_mark", "stop_button"} & set(m["reactions"]) else None)(
                self.message(browser, conversation, message_id)))
