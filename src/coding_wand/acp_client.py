
from __future__ import annotations

import json
import logging
import queue
import subprocess
import threading
from typing import Any, Mapping, TextIO

from .claude_runner import _close_pipes, _end_group, _terminate, spawn_kwargs

log = logging.getLogger(__name__)

PROTOCOL_VERSION = 1
CLIENT_INFO = {"name": "coding-wand", "title": "Wand", "version": "1"}
CLIENT_CAPABILITIES: dict[str, Any] = {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}


class AcpError(RuntimeError):
    pass


def loggable(message: Mapping[str, Any]) -> Mapping[str, Any]:
    def redact(value: Any) -> Any:
        if isinstance(value, Mapping):
            if value.get("type") == "image" and isinstance(value.get("data"), str):
                return {**value, "data": f"<{len(value['data'])} base64 characters>"}
            changed = {key: redact(item) for key, item in value.items()}
            return value if all(changed[key] is value[key] for key in value) else changed
        if isinstance(value, list):
            changed_list = [redact(item) for item in value]
            return value if all(new is old for new, old in zip(changed_list, value)) else changed_list
        return value
    return redact(message)


class AcpClient:

    def __init__(self, args: list[str], *, cwd: str, env: dict[str, str], raw: TextIO | None = None) -> None:
        self.args = list(args)
        self.process = subprocess.Popen(
            args, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", bufsize=1, **spawn_kwargs(),
        )
        self._raw = raw
        self._raw_lock = threading.Lock()
        self._lock = threading.Lock()
        self._next_id = 1
        self._pending: dict[int, queue.Queue[dict[str, Any]]] = {}
        self.events: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self.stderr_tail: list[str] = []
        self._outbox: queue.Queue[str | None] = queue.Queue()
        self._closed = False
        self._gone = False
        self._abandoned = False
        self.write_failed = False
        pid = self.process.pid
        threading.Thread(target=self._read, daemon=True, name=f"acp-out-{pid}").start()
        threading.Thread(target=self._read_stderr, daemon=True, name=f"acp-err-{pid}").start()
        threading.Thread(target=self._pump_stdin, daemon=True, name=f"acp-in-{pid}").start()


    def _log(self, direction: str, message: Mapping[str, Any]) -> None:
        if self._raw is None:
            return
        with self._raw_lock:
            try:
                self._raw.write(json.dumps({direction: loggable(message)}, ensure_ascii=False) + "\n")
                self._raw.flush()
            except (OSError, ValueError):
                pass

    def _read(self) -> None:
        assert self.process.stdout is not None
        try:
            for line in self.process.stdout:
                if self._abandoned:
                    continue
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                self._log("received", message)
                message_id = message.get("id")
                if "method" not in message and isinstance(message_id, int):
                    with self._lock:
                        waiter = self._pending.pop(message_id, None)
                    if waiter is not None:
                        waiter.put(message)
                        continue
                self.events.put(message)
        except (OSError, ValueError):
            pass
        finally:
            with self._lock:
                self._gone = True
                pending = list(self._pending.values())
                self._pending.clear()
            for waiter in pending:
                waiter.put({"error": {"code": -32000, "message": "agent exited"}})
            self.events.put(None)

    @property
    def output_ended(self) -> bool:
        return self._gone

    def _check_alive(self, what: str) -> None:
        if self._gone or self.process.poll() is not None:
            raise AcpError(f"{what}: agent exited")

    def _read_stderr(self) -> None:
        assert self.process.stderr is not None
        try:
            for line in self.process.stderr:
                self.stderr_tail.append(line)
                if len(self.stderr_tail) > 200:
                    del self.stderr_tail[0]
        except (OSError, ValueError):
            pass

    def _pump_stdin(self) -> None:
        stdin = self.process.stdin
        if stdin is None:
            return
        try:
            while (line := self._outbox.get()) is not None:
                stdin.write(line)
                stdin.flush()
        except (OSError, ValueError):
            self.write_failed = True
        finally:
            try:
                stdin.close()
            except (OSError, ValueError):
                pass

    def _write(self, message: dict[str, Any]) -> None:
        self._check_alive(str(message.get("method") or "response"))
        with self._lock:
            if self._closed or self.write_failed or self.process.stdin is None:
                raise AcpError("agent stdin is closed")
            self._outbox.put(json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n")
        self._log("sent", message)


    def start(self, method: str, params: Mapping[str, Any] | None = None) -> int:
        with self._lock:
            request_id = self._next_id
            self._next_id += 1
        self._write({"jsonrpc": "2.0", "id": request_id, "method": method, "params": dict(params or {})})
        return request_id

    def request(self, method: str, params: Mapping[str, Any] | None = None, timeout: float = 30.0) -> dict[str, Any]:
        self._check_alive(method)
        with self._lock:
            request_id = self._next_id
            self._next_id += 1
            waiter: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
            self._pending[request_id] = waiter
        try:
            self._write({"jsonrpc": "2.0", "id": request_id, "method": method, "params": dict(params or {})})
        except AcpError:
            with self._lock:
                self._pending.pop(request_id, None)
            raise
        try:
            response = waiter.get(timeout=timeout)
        except queue.Empty:
            with self._lock:
                self._pending.pop(request_id, None)
            raise AcpError(f"{method}: no response within {int(timeout)}s") from None
        return unwrap(method, response)

    def notify(self, method: str, params: Mapping[str, Any] | None = None) -> None:
        self._write({"jsonrpc": "2.0", "method": method, "params": dict(params or {})})

    def respond(self, request_id: Any, result: Mapping[str, Any]) -> None:
        self._write({"jsonrpc": "2.0", "id": request_id, "result": dict(result)})

    def respond_error(self, request_id: Any, message: str, code: int = -32601) -> None:
        self._write({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}})

    def initialize(self, timeout: float = 60.0) -> dict[str, Any]:
        return self.request("initialize", {"protocolVersion": PROTOCOL_VERSION, "clientCapabilities": CLIENT_CAPABILITIES,
                                           "clientInfo": CLIENT_INFO}, timeout=timeout)


    def close_stdin(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._outbox.put(None)

    def close(self, grace: float = 3.0) -> int | None:
        self.close_stdin()
        process = self.process
        try:
            process.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            _terminate(process)
        else:
            _end_group(process)
        self.release_pipes()
        return process.returncode

    def release_pipes(self) -> None:
        self._abandoned = True
        _close_pipes(self.process)


def unwrap(method: str, response: Mapping[str, Any]) -> dict[str, Any]:
    error = response.get("error")
    if error is not None:
        raise AcpError(f"{method}: {error_text(error)}")
    result = response.get("result")
    return result if isinstance(result, dict) else {}


def error_text(error: Any) -> str:
    if not isinstance(error, Mapping):
        return str(error)
    message = str(error.get("message") or "").strip()
    data = error.get("data")
    if isinstance(data, str) and data.strip() and data.strip() not in message:
        message = f"{message}: {data.strip()}" if message else data.strip()
    elif isinstance(data, Mapping):
        detail = data.get("details") or data.get("detail") or data.get("message")
        if isinstance(detail, str) and detail.strip() and detail.strip() not in message:
            message = f"{message}: {detail.strip()}" if message else detail.strip()
    code = error.get("code")
    return message or (f"error {code}" if code is not None else "error")
