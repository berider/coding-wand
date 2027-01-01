
from __future__ import annotations

import base64
import contextlib
import errno
import http.client
import json
import logging
import os
import platform
import select
import ssl
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import quote, unquote, urlencode, urljoin, urlsplit
from urllib.request import getproxies, proxy_bypass

from .transport_server import CLIENT_NAME, OneTry, _loopback

log = logging.getLogger(__name__)

REQUEST_SECONDS = 15.0
LONGPOLL_SECONDS = 90.0
RETRIES = 10
RETRY_SECONDS = 1.0
IDLE_CONNECTIONS = 4
CHUNK = 65536
_PATH_SAFE = "!$%&'()*+,/:;=@~"


class ConnectionError(OSError):
    pass


class Timeout(OSError):
    pass


class ConnectTimeout(ConnectionError, Timeout):
    pass


class ReadTimeout(Timeout):
    pass


class SSLError(ConnectionError):
    pass


class UnrecoverableNetworkError(Exception):
    pass


def _why(exc: BaseException) -> str:
    if isinstance(exc, ssl.SSLCertVerificationError):
        return "certificate verify failed: " + str(exc.verify_message).partition(", certificate is not valid for")[0]
    if isinstance(exc, ssl.SSLError):
        return str(exc.reason or type(exc).__name__)
    if isinstance(exc, OSError) and exc.errno is not None:
        return f"{type(exc).__name__}: [Errno {exc.errno}] {exc.strerror}"
    if isinstance(exc, OSError) and str(exc).startswith("Tunnel connection failed: "):
        return str(exc)
    return type(exc).__name__


class Response:

    def __init__(self, raw: http.client.HTTPResponse, content: bytes | None, done: Callable[[bool], None]) -> None:
        self.status_code = raw.status
        self.headers = raw.headers
        self._raw = raw
        self._content = content
        self._done = done

    @property
    def content(self) -> bytes:
        if self._content is None:
            self._content = b"".join(self.iter_content(CHUNK))
        return self._content

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", "replace")

    def json(self) -> Any:
        return json.loads(self.content)

    def iter_content(self, chunk_size: int = CHUNK) -> Iterator[bytes]:
        if self._content is not None:
            yield from (self._content[at:at + chunk_size] for at in range(0, len(self._content), chunk_size))
            return
        while True:
            try:
                chunk = self._raw.read(chunk_size)
            except TimeoutError as exc:
                self.close()
                raise ReadTimeout("the answer's body stopped coming") from exc
            except (OSError, http.client.HTTPException) as exc:
                self.close()
                raise ConnectionError(f"the connection broke in the answer's body ({type(exc).__name__})") from exc
            if not chunk:
                short = self._raw.length
                self.close()
                if short:
                    raise ConnectionError("the connection ended before the answer's body was whole")
                return
            yield chunk

    def close(self) -> None:
        done, self._done = self._done, lambda _whole: None
        self._raw.close()
        done(False)


class Session:

    def __init__(self, *, auth: tuple[str, str], user_agent: str, context: Callable[[], ssl.SSLContext],
                 trust_env: bool = True) -> None:
        self.auth = auth
        self.headers = {"User-Agent": user_agent}
        self.trust_env = trust_env
        self._context = context
        self._idle: dict[tuple[str, str, int], list[http.client.HTTPConnection]] = {}
        self._lock = threading.Lock()

    def get(self, url: str, **kwargs: Any) -> Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> Response:
        return self.request("POST", url, **kwargs)

    def close(self) -> None:
        with self._lock:
            idle, self._idle = self._idle, {}
        for connections in idle.values():
            for connection in connections:
                connection.close()


    def request(self, method: str, url: str, *, params: dict[str, str] | None = None, data: Any = None,
                files: list[tuple[str, Any]] | None = None, headers: dict[str, str] | None = None,
                auth: tuple[str, str] | None = None, timeout: float | tuple[float, float] | None = None,
                allow_redirects: bool = False, stream: bool = False) -> Response:
        parts = urlsplit(url)
        scheme, host = parts.scheme.lower(), parts.hostname or ""
        if scheme not in ("http", "https") or not host:
            raise ConnectionError("the address is no http:// or https:// address")
        port = parts.port or (443 if scheme == "https" else 80)
        target = quote(parts.path or "/", safe=_PATH_SAFE)
        query = "&".join(part for part in (quote(parts.query, safe=_PATH_SAFE + "?"), urlencode(params) if params else "") if part)
        if query:
            target += "?" + query
        connect_seconds, read_seconds = timeout if isinstance(timeout, tuple) else (timeout, timeout)

        sent = dict(self.headers)
        sent["Accept"] = "*/*"
        user, key = auth or self.auth
        sent["Authorization"] = "Basic " + base64.b64encode(f"{user}:{key}".encode()).decode()
        body: Any = None
        if files:
            body, kind, length = _multipart(data if isinstance(data, dict) else {}, files)
            sent["Content-Type"], sent["Content-Length"] = kind, str(length)
        elif isinstance(data, dict):
            if data:
                body = urlencode(data).encode()
                sent["Content-Type"] = "application/x-www-form-urlencoded"
        elif data:
            body = data
        sent.update(headers or {})

        where = (scheme, host, port)
        connection = self._connection(where, connect_seconds)
        broke = False
        try:
            try:
                connection.sock.settimeout(connect_seconds)
                via = getattr(connection, "proxy_headers", None)
                if via is not None:
                    target, sent = f"{scheme}://{parts.netloc}{target}", {**sent, **via}
                connection.request(method, target, body=body, headers=sent)
            except TimeoutError as exc:
                raise ConnectionError("the request could not be sent in its time") from exc
            except OSError as exc:
                if exc.errno not in (errno.EPIPE, errno.ECONNRESET, errno.EPROTOTYPE):
                    raise
                broke = True
            try:
                connection.sock.settimeout(read_seconds)
                raw = connection.getresponse()
                with contextlib.ExitStack() as failed:
                    failed.callback(raw.close)
                    content = None if stream else raw.read()
                    failed.pop_all()
            except TimeoutError as exc:
                raise ReadTimeout("no answer in the time the request had") from exc
        except ssl.SSLError as exc:
            connection.close()
            raise SSLError(f"TLS failed: {_why(exc)}") from exc
        except (ConnectionError, Timeout):
            connection.close()
            raise
        except (OSError, http.client.HTTPException) as exc:
            connection.close()
            raise ConnectionError(f"the connection broke: {_why(exc)}") from exc

        def done(whole: bool) -> None:
            if whole and not raw.will_close and not broke:
                self._keep(where, connection)
            else:
                connection.close()

        response = Response(raw, content, done)
        if not stream:
            response._done = lambda _whole: None
            done(True)
        return response


    def _connection(self, where: tuple[str, str, int], seconds: float | None) -> http.client.HTTPConnection:
        while True:
            with self._lock:
                idle = self._idle.get(where)
                connection = idle.pop() if idle else None
            if connection is None:
                return self._connect(where, seconds)
            try:
                if connection.sock is not None and not select.select([connection.sock], [], [], 0)[0]:
                    return connection
            except (OSError, ValueError):
                pass
            connection.close()

    def _keep(self, where: tuple[str, str, int], connection: http.client.HTTPConnection) -> None:
        with self._lock:
            idle = self._idle.setdefault(where, [])
            if len(idle) < IDLE_CONNECTIONS:
                idle.append(connection)
                return
        connection.close()

    def _connect(self, where: tuple[str, str, int], seconds: float | None) -> http.client.HTTPConnection:
        scheme, host, port = where
        proxy = self._proxy(scheme, host, port)
        connection: http.client.HTTPConnection
        if scheme == "https":
            try:
                context = self._context()
            except (OSError, ValueError) as exc:
                raise SSLError(f"TLS could not be set up: {_why(exc)}") from exc
            if proxy is None:
                connection = http.client.HTTPSConnection(host, port, timeout=seconds, context=context)
            else:
                connection = http.client.HTTPSConnection(proxy[0], proxy[1], timeout=seconds, context=context)
                connection.set_tunnel(host, port, headers=proxy[2])
        elif proxy is None:
            connection = http.client.HTTPConnection(host, port, timeout=seconds)
        else:
            connection = http.client.HTTPConnection(proxy[0], proxy[1], timeout=seconds)
            connection.proxy_headers = proxy[2]
        try:
            connection.connect()
        except TimeoutError as exc:
            connection.close()
            raise ConnectTimeout("no connection in the time the request had") from exc
        except ssl.SSLError as exc:
            connection.close()
            raise SSLError(f"TLS failed: {_why(exc)}") from exc
        except (OSError, http.client.HTTPException) as exc:
            connection.close()
            raise ConnectionError(f"no connection: {_why(exc)}") from exc
        return connection

    def _proxy(self, scheme: str, host: str, port: int) -> tuple[str, int, dict[str, str]] | None:
        if not self.trust_env:
            return None
        proxies = getproxies()
        address = proxies.get(scheme) or proxies.get("all")
        if not address or proxy_bypass(f"{host}:{port}"):
            return None
        parts = urlsplit(address if "://" in address else "http://" + address)
        if parts.scheme.lower() != "http" or not parts.hostname:
            raise ConnectionError(f"a proxy is set that this client cannot use ({parts.scheme}); it speaks to http:// proxies only")
        headers = {}
        if parts.username:
            secret = f"{unquote(parts.username)}:{unquote(parts.password or '')}"
            headers["Proxy-Authorization"] = "Basic " + base64.b64encode(secret.encode()).decode()
        return parts.hostname, parts.port or 80, headers


def _quoted(value: str) -> str:
    return value.replace('"', "%22").replace("\r", "%0D").replace("\n", "%0A")


def _multipart(fields: dict[str, str], files: list[tuple[str, Any]]) -> tuple[Iterator[bytes], str, int]:
    boundary = uuid.uuid4().hex
    pieces: list[Any] = []
    length = 0
    for name, value in fields.items():
        pieces.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{_quoted(name)}"\r\n\r\n{value}\r\n'.encode())
    for field, handle in files:
        name = getattr(handle, "name", None)
        filename = os.path.basename(name) if isinstance(name, str) and name and name[0] != "<" else field
        pieces.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{_quoted(field)}"; '
                       f'filename="{_quoted(filename)}"\r\n\r\n').encode())
        start = handle.tell()
        size = handle.seek(0, os.SEEK_END) - start
        handle.seek(start)
        pieces.append((handle, size))
        pieces.append(b"\r\n")
    pieces.append(f"--{boundary}--\r\n".encode())
    length = sum(piece[1] if isinstance(piece, tuple) else len(piece) for piece in pieces)

    def body() -> Iterator[bytes]:
        for piece in pieces:
            if not isinstance(piece, tuple):
                yield piece
                continue
            handle, left = piece
            while left > 0:
                chunk = handle.read(min(CHUNK, left))
                if not chunk:
                    raise ConnectionError("the file became shorter while it was sent")
                left -= len(chunk)
                yield chunk

    return body(), f"multipart/form-data; boundary={boundary}", length


def _user_agent(client: str) -> str:
    try:
        system, release = platform.system(), platform.release()
    except OSError:
        system = release = ""
    return f"{client} ({system}; {release})"


class Client(OneTry):

    def __init__(self, *, email: str, api_key: str, site: str, client: str = CLIENT_NAME, insecure: bool = False,
                 cert_bundle: str | None = None, client_cert: str | None = None, client_cert_key: str | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.email = email
        self.api_key = api_key
        if site.startswith("localhost"):
            site = "http://" + site
        elif not site.startswith("http"):
            site = "https://" + site
        site = site.rstrip("/")
        self.base_url = site + ("/" if site.endswith("/api") else "/api/")
        self.client_name = client
        self.retry_on_errors = True
        self.has_connected = False
        self._sleep = sleep
        if insecure:
            log.warning("Insecure mode enabled. The server's TLS certificate will not be validated")

        made: list[ssl.SSLContext] = []

        def context() -> ssl.SSLContext:
            if not made:
                context = ssl.create_default_context(cafile=cert_bundle)
                if insecure:
                    context.check_hostname = False
                    context.verify_mode = ssl.CERT_NONE
                if client_cert:
                    context.load_cert_chain(client_cert, client_cert_key)
                made.append(context)
            return made[0]

        self.session = Session(auth=(email, api_key), user_agent=_user_agent(client), context=context,
                               trust_env=not _loopback(self.base_url))

    def ensure_session(self) -> None:
        pass


    def call_endpoint(self, url: str, method: str = "POST", request: dict[str, Any] | None = None,
                      longpolling: bool = False, timeout: float | None = None) -> dict[str, Any]:
        seconds = LONGPOLL_SECONDS if longpolling else timeout or REQUEST_SECONDS
        fields = {key: value if isinstance(value, str) else json.dumps(value)
                  for key, value in (request or {}).items() if value is not None}
        failures = 0

        def again() -> bool:
            nonlocal failures
            if not self.retry_on_errors or failures >= RETRIES:
                return False
            if longpolling:
                fields["dont_block"] = "true"
            self._sleep(RETRY_SECONDS)
            failures += 1
            return True

        while True:
            try:
                response = self.session.request(
                    method, urljoin(self.base_url, "v1/" + url), timeout=seconds,
                    **{"params" if method == "GET" else "data": fields})
            except Timeout:
                raise
            except SSLError as exc:
                raise UnrecoverableNetworkError(str(exc)) from exc
            except ConnectionError as exc:
                if not self.has_connected:
                    raise UnrecoverableNetworkError(str(exc)) from exc
                if again():
                    continue
                raise
            self.has_connected = True
            if 500 <= response.status_code < 600 and again():
                continue
            try:
                answer = response.json()
            except ValueError:
                answer = None
            if not isinstance(answer, dict):
                return {"msg": "Unexpected error from the server", "result": "http-error",
                        "status_code": response.status_code}
            if answer.get("result") != "success":
                answer.setdefault("status_code", response.status_code)
            return answer


    def register(self, event_types: Any = None, narrow: list | None = None, **kwargs: Any) -> dict[str, Any]:
        request = dict(event_types=None if event_types is None else list(event_types),
                       narrow=[] if narrow is None else narrow, **kwargs)
        return self.call_endpoint("register", request=request)

    def get_events(self, **request: Any) -> dict[str, Any]:
        return self.call_endpoint("events", "GET", request, longpolling=True)

    def deregister(self, queue_id: str, timeout: float | None = None) -> dict[str, Any]:
        return self.call_endpoint("events", "DELETE", {"queue_id": queue_id}, timeout=timeout)

    def get_messages(self, message_filters: dict[str, Any]) -> dict[str, Any]:
        return self.call_endpoint("messages", "GET", message_filters)

    def send_message(self, message_data: dict[str, Any]) -> dict[str, Any]:
        return self.call_endpoint("messages", request=message_data)

    def update_message(self, message_data: dict[str, Any]) -> dict[str, Any]:
        return self.call_endpoint(f"messages/{int(message_data['message_id'])}", "PATCH", message_data)

    def add_reaction(self, reaction_data: dict[str, Any]) -> dict[str, Any]:
        return self.call_endpoint(f"messages/{reaction_data['message_id']}/reactions", "POST", reaction_data)

    def remove_reaction(self, reaction_data: dict[str, Any]) -> dict[str, Any]:
        return self.call_endpoint(f"messages/{reaction_data['message_id']}/reactions", "DELETE", reaction_data)

    def get_profile(self, request: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.call_endpoint("users/me", "GET", request)

    def get_subscriptions(self, request: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.call_endpoint("users/me/subscriptions", "GET", request)

    def get_stream_topics(self, stream_id: int) -> dict[str, Any]:
        return self.call_endpoint(f"users/me/{stream_id}/topics", "GET")


def from_keyfile(values: dict[str, str], **kwargs: Any) -> Client:
    from .config import KeyfileError

    optional: dict[str, Any] = {name: values[name] for name in ("cert_bundle", "client_cert", "client_cert_key")
                                if values.get(name)}
    if "client_cert_key" in optional and "client_cert" not in optional:
        raise KeyfileError("client_cert_key is set without client_cert")
    for name, path in optional.items():
        if not os.path.isfile(path):
            raise KeyfileError(f"the file that {name} names does not exist")
    if "insecure" in values:
        insecure = {"true": True, "false": False}.get(values["insecure"].strip().lower())
        if insecure is None:
            raise KeyfileError("insecure must be 'true' or 'false'")
        optional["insecure"] = insecure
    return Client(email=values["email"], api_key=values["key"], site=values["site"], **optional, **kwargs)
