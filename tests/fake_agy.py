#!/usr/bin/env python3
from __future__ import annotations

import base64
import binascii
import contextlib
import json
import os
import queue
import re
import shlex
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

HOME = Path(os.environ.get("FAKE_AGY_HOME") or Path(os.environ.get("HOME", "~")).expanduser() / ".gemini" / "antigravity-cli")
HOOKS_JSON = Path(os.environ.get("FAKE_AGY_HOOKS_JSON") or Path(os.environ.get("HOME", "~")).expanduser() / ".gemini" / "config" / "hooks.json")
VERSION = "1.5.3"
MODELS_TEXT = """gemini-4-argon-medium\tGemini 4 Argon (Medium)
gemini-4-argon-high\tGemini 4 Argon (High)
gemini-4-argon-low\tGemini 4 Argon (Low)
gemini-3.8-flash-high\tGemini 3.8 Flash (High)
gemini-3.8-flash-medium\tGemini 3.8 Flash (Medium)
gemini-3.8-flash-low\tGemini 3.8 Flash (Low)
claude-opus-5-5-low\tClaude Opus 5.5 (Low)
claude-opus-5-5-medium\tClaude Opus 5.5 (Medium)
claude-opus-5-5-high\tClaude Opus 5.5 (High)
claude-sonnet-5-5-low\tClaude Sonnet 5.5 (Low)
claude-sonnet-5-5-medium\tClaude Sonnet 5.5 (Medium)
claude-sonnet-5-5-high\tClaude Sonnet 5.5 (High)
gpt-oss-120b-medium\tGPT-OSS 120B (Medium)
gemini-pro-orchestrator-g1-pro\tOrchestrator (Argon)
"""
MODEL_OPTIONS = [{"value": "gemini-4-argon", "name": "Gemini 4 Argon"}, {"value": "gemini-3.8-flash", "name": "Gemini 3.8 Flash"},
                 {"value": "claude-opus-5-5", "name": "Claude Opus 5.5"}, {"value": "claude-sonnet-5-5", "name": "Claude Sonnet 5.5"},
                 {"value": "gpt-oss-120b-medium", "name": "GPT-OSS 120B (Medium)"},
                 {"value": "gemini-pro-orchestrator-g1-pro", "name": "Orchestrator (Argon)"}]
ORCHESTRATOR = "gemini-pro-orchestrator-g1-pro"
WORKER_MODEL = "gemini-flash-worker-agy"
LEVEL_OPTIONS = [{"value": "low", "name": "Low"}, {"value": "medium", "name": "Medium"}, {"value": "high", "name": "High"}]
MODE_OPTIONS = [{"value": "default", "name": "Default"}, {"value": "accept-edits", "name": "Accept edits"}, {"value": "plan", "name": "Plan"}]
AVAILABLE_MODELS = [{"modelId": line.split("\t")[0], "name": line.split("\t")[1]} for line in MODELS_TEXT.strip().splitlines()]
MODES = {"currentModeId": "default", "availableModes": [
    {"id": "default", "name": "Default", "description": "Ask before edits and commands, per your permission settings."},
    {"id": "accept-edits", "name": "Accept edits", "description": "Approve file edits in the workspace without asking."},
    {"id": "plan", "name": "Plan", "description": "Plan carefully before executing a task."}]}
COMMANDS = [{"name": "goal", "description": "Run until the specified goal is completely finished."},
            {"name": "compact", "description": "Compact the conversation now (summarize history to free up the context window)."},
            {"name": "plan", "description": "Plan carefully before executing a task."}]
AGENT_CAPABILITIES = {"loadSession": True, "promptCapabilities": {"image": not os.environ.get("FAKE_AGY_NO_IMAGES"), "audio": False, "embeddedContext": True},
                      "sessionCapabilities": {"resume": {}, "close": {}, "load": {}, "list": {}, "additionalDirectories": {}},
                      "auth": {"logout": {}}}
FIRST_CALL = {"input": 1000, "read": 0, "output": 25}
LATER_CALL = {"input": 200, "read": 800, "output": 25}
AFTER_RESPONSE = bool(os.environ.get("FAKE_AGY_AFTER_RESPONSE"))
END_LAG = float(os.environ.get("FAKE_AGY_END_LAG") or 0.5)
SPAWN_LAG = float(os.environ.get("FAKE_AGY_SPAWN_LAG") or 0)
HOLD = bool(os.environ.get("FAKE_AGY_HOLD"))
NO_ECHO = bool(os.environ.get("FAKE_AGY_NO_ECHO")) or HOLD
LAZY_MCP = bool(os.environ.get("FAKE_AGY_LAZY_MCP"))
MCP_SERVER, MCP_TOOL = "atlas", "atlas_search"
LIVE = AFTER_RESPONSE or HOLD


def _ahead(*, hours: float) -> str:
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


USAGE_DATA = {
    "description": "Within each group, models share a weekly limit and a 5-hour limit.",
    "groups": [
        {"name": "Gemini Models", "description": "Models within this group: Gemini Flash, Gemini Pro", "buckets": [
            {"id": "gemini-weekly", "name": "Weekly Limit Remaining", "window": "weekly", "remaining_fraction": 1, "reset_time": _ahead(hours=6 * 24 + 23)},
            {"id": "gemini-5h", "name": "Five Hour Limit Remaining", "window": "5h", "remaining_fraction": 0.75, "reset_time": _ahead(hours=4)}]},
        {"name": "Claude and GPT models", "description": "Models within this group: Claude Opus, Claude Sonnet, GPT-OSS", "buckets": [
            {"id": "3p-weekly", "name": "Weekly Limit Remaining", "window": "weekly", "remaining_fraction": 1, "reset_time": _ahead(hours=6 * 24 + 23)},
            {"id": "3p-5h", "name": "Five Hour Limit Remaining", "window": "5h", "remaining_fraction": 1, "reset_time": _ahead(hours=4)}]},
        {"name": "Gemini 4 Argon", "description": "For paid Pro plans, Argon quota is separate.", "buckets": [
            {"id": "gemini-argon-wtu-weekly", "name": "Gemini 4 Argon Weekly Limit", "description": "You have used some of your weekly limit.", "window": "weekly", "remaining_fraction": 0.9999, "reset_time": _ahead(hours=6 * 24 + 23)}]},
    ],
}
ZERO_USAGE = {"input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "cache_read_tokens": 0, "total_tokens": 0}

_out_lock = threading.Lock()
_record_lock = threading.Lock()


def emit(message: dict) -> None:
    with _out_lock:
        sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def arg_value(flag: str) -> str | None:
    argv = sys.argv[1:]
    return argv[argv.index(flag) + 1] if flag in argv and argv.index(flag) + 1 < len(argv) else None


def transcript_path(conversation_id: str) -> Path:
    return HOME / "brain" / conversation_id / ".system_generated" / "logs" / "transcript_full.jsonl"


def transcript_steps(conversation_id: str) -> list[dict]:
    try:
        lines = transcript_path(conversation_id).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    steps = []
    for line in lines:
        try:
            steps.append(json.loads(line))
        except ValueError:
            continue
    return steps


def record(conversation_id: str, index: int, kind: str, source: str, **fields) -> None:
    step = {"step_index": index, "source": source, "type": kind, "status": "DONE",
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **fields}
    path = transcript_path(conversation_id)
    mode = os.environ.get("FAKE_AGY_TRANSCRIPT")
    if mode == "none":
        path = path.with_name("moved-elsewhere.jsonl")
    line = json.dumps(step, ensure_ascii=False) if mode != "garbled" else f"{kind} #{index}: {fields.get('content', '')!r}"
    path.parent.mkdir(parents=True, exist_ok=True)
    with _record_lock, path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def user_request(text: str, uploads: list[str] = ()) -> str:
    local = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    pictures = "" if not uploads else (f"\n\nThe user has uploaded {len(uploads)} image(s):\n" + "".join(f"- {path}\n" for path in uploads)
                                       + "You can embed this image in an artifact if you need the USER to review it.")
    return f"<USER_REQUEST>\n{text}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nThe current local time is: {local}.{pictures}\n</ADDITIONAL_METADATA>"


def created_text(worker_id: str, cwd: str) -> str:
    return ("Created the following subagent:\n{\n"
            f'  "conversationId":  "{worker_id}",\n'
            f'  "logAbsoluteUri":  "file://{transcript_path(worker_id).with_name("transcript.jsonl")}",\n'
            f'  "workspaceUris":  [\n    "file://{cwd}"\n  ]\n}}\n'
            "The subagent will send you a message when it has completed its task or requires guidance. "
            "There is no need to poll for its response.")


def task_started_text(task_id: str, command: str) -> str:
    local = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    log = transcript_path(task_id.split("/")[0]).parent.parent / "tasks" / f"{task_id.split('/')[-1]}.log"
    return (f"Created At: {local}\nTool is running as a background task with task id: {task_id}\nTask Description: {command}\n"
            f"Task logs are available at: file://{log}\nYOU MUST TAKE ONE OF THE FOLLOWING TWO ACTIONS: A) either proceed to "
            "other relevant work (if any) or, B) simply update the user with a short message and end the turn.")


def task_ended_text(task_id: str, output: str) -> str:
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return ("The following is a <SYSTEM_MESSAGE> not actually sent by the user. It is provided by the system as important "
            "information to pay attention to.\n\n<SYSTEM_MESSAGE>\n"
            f"[Message] timestamp={stamp} sender={task_id} priority=MESSAGE_PRIORITY_HIGH content=Task id \"{task_id}\" "
            f"finished with result:\n{output}\n</SYSTEM_MESSAGE>")


RESUME_NOTICE = ("The following is a <SYSTEM_MESSAGE> not actually sent by the user. It is provided by the system as important "
                 "information to pay attention to.\n\n<SYSTEM_MESSAGE>\n[Message] timestamp={stamp} sender=system "
                 "priority=MESSAGE_PRIORITY_LOW content=[Notice] All your subagents and background tasks have been stopped due "
                 "to server restart.\n</SYSTEM_MESSAGE>")


def report_text(worker_id: str, message: str) -> str:
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return ("The following is a <SYSTEM_MESSAGE> not actually sent by the user. It is provided by the system as important "
            "information to pay attention to.\n\n<SYSTEM_MESSAGE>\n"
            f"[Message] timestamp={stamp} sender={worker_id} priority=MESSAGE_PRIORITY_HIGH content={message}\n</SYSTEM_MESSAGE>")


def run_hooks(conversation_id: str, cwd: str, tool: str, args: dict, step: int, model_name: str, last_input: str) -> dict:
    try:
        groups = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"decision": "allow"}
    if not isinstance(groups, dict):
        return {"decision": "allow"}
    payload = json.dumps({"artifactDirectoryPath": str(HOME / "brain" / conversation_id), "conversationId": conversation_id,
                          "lastUserInput": last_input, "modelName": model_name, "stepIdx": step,
                          "toolCall": {"args": args, "name": tool}, "transcriptPath": str(transcript_path(conversation_id)),
                          "workspacePaths": [cwd]})
    decisions: list[dict] = []
    for name, group in groups.items():
        if not isinstance(group, dict) or group.get("enabled") is False:
            continue
        for matcher in group.get("PreToolUse") or []:
            pattern = matcher.get("matcher") or "*"
            if pattern not in ("*", "") and not re.fullmatch(pattern, tool):
                continue
            for hook in matcher.get("hooks") or []:
                if hook.get("type") != "command":
                    continue
                decision: dict | None = None
                try:
                    completed = subprocess.run(shlex.split(hook["command"]), input=payload, capture_output=True, text=True,
                                               timeout=float(hook.get("timeout") or 30))
                except (OSError, subprocess.SubprocessError) as exc:
                    sys.stderr.write(f"hook of group {name} could not run: {exc}\n")
                else:
                    sys.stderr.write(completed.stderr)
                    try:
                        decision = json.loads(completed.stdout)
                    except ValueError:
                        decision = None
                    if not (isinstance(decision, dict) and decision.get("decision")):
                        decision = None
                if os.environ.get("FAKE_AGY_HOOK_LOG"):
                    with open(os.environ["FAKE_AGY_HOOK_LOG"], "a", encoding="utf-8") as handle:
                        handle.write(json.dumps({"group": name, "conversation": conversation_id, "step": step, "tool": tool,
                                                 "decision": decision}, ensure_ascii=False) + "\n")
                if decision is not None:
                    decisions.append(decision)
    if not decisions:
        return {"decision": "allow"}
    return decisions[-1] if os.environ.get("FAKE_AGY_HOOK_PICK") == "last" else decisions[0]


class Cancelled(Exception):
    pass


class Session:
    def __init__(self, session_id: str, cwd: str) -> None:
        self.id = session_id
        self.cwd = cwd
        self.model = "gemini-4-argon"
        self.level = "medium"
        self.mode = "default"
        self.cancel = threading.Event()
        self.closed = False
        self.executing = False
        self.resumed = False
        self.answered = threading.Event()
        self.agent = threading.RLock()
        self._take_lock = threading.Lock()
        self.step = len(transcript_steps(session_id))

    def take(self) -> int:
        with self._take_lock:
            index = self.step
            self.step += 1
            return index

    def model_name(self) -> str:
        if self.model == ORCHESTRATOR:
            return WORKER_MODEL if self.executing else ORCHESTRATOR
        return self.model if re.search(r"-(low|medium|high)$", self.model) else f"{self.model}-{self.level}"

    def config_options(self) -> list[dict]:
        level = [] if self.model == ORCHESTRATOR else [
            {"id": "thought_level", "name": "Thinking Level", "category": "thought_level", "type": "select", "currentValue": self.level, "options": LEVEL_OPTIONS}]
        return [{"id": "model", "name": "Model", "category": "model", "type": "select", "currentValue": self.model, "options": MODEL_OPTIONS},
                *level,
                {"id": "mode", "name": "Mode", "category": "mode", "type": "select", "currentValue": self.mode, "options": MODE_OPTIONS}]

    def opened(self) -> dict:
        return {"sessionId": self.id, "modes": {**MODES, "currentModeId": self.mode}, "configOptions": self.config_options(),
                "models": {"availableModels": AVAILABLE_MODELS}, "_meta": {}}


class Server:
    def __init__(self, cwd: str) -> None:
        self.cwd = cwd
        self.sessions: dict[str, Session] = {}
        self.answers: dict[str, "queue.Queue[dict]"] = {}
        self.prompts: "queue.Queue[tuple[Session, int, str, list[str]] | None]" = queue.Queue()
        self.next_id = 1
        self.lock = threading.Lock()
        self.running_tasks: dict[str, dict] = {}
        self.responded: set = set()


    def update(self, session: Session, update: dict) -> None:
        emit({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session.id, "update": update}})

    def respond(self, request_id, result: dict) -> None:
        self.responded.add(request_id)
        emit({"jsonrpc": "2.0", "result": result, "id": request_id})

    def error(self, request_id, code: int, message: str) -> None:
        emit({"jsonrpc": "2.0", "error": {"code": code, "message": message}, "id": request_id})

    def ask(self, session: Session, params: dict) -> dict:
        with self.lock:
            request_id = str(self.next_id)
            self.next_id += 1
            waiter: queue.Queue[dict] = queue.Queue(maxsize=1)
            self.answers[request_id] = waiter
        emit({"jsonrpc": "2.0", "id": request_id, "method": "session/request_permission", "params": {"sessionId": session.id, **params}})
        while True:
            try:
                answer = waiter.get(timeout=0.05)
            except queue.Empty:
                if session.cancel.is_set():
                    with self.lock:
                        self.answers.pop(request_id, None)
                    raise Cancelled()
                continue
            outcome = (answer.get("result") or {}).get("outcome") or {}
            if outcome.get("outcome") == "cancelled":
                raise Cancelled()
            return outcome


    def handle(self, message: dict) -> None:
        method = message.get("method")
        request_id = message.get("id")
        params = message.get("params") or {}
        if method is None:
            with self.lock:
                waiter = self.answers.pop(str(request_id), None)
            if waiter is not None:
                waiter.put(message)
            return
        if method == "initialize":
            self.respond(request_id, {"protocolVersion": 1, "agentCapabilities": AGENT_CAPABILITIES,
                                      "agentInfo": {"name": "Antigravity ACP Server (fake)", "version": VERSION},
                                      "authMethods": [{"id": "oauth-personal", "name": "Log in with Google"}]})
        elif method == "session/new":
            session = Session(str(uuid.uuid4()), params.get("cwd") or self.cwd)
            self.sessions[session.id] = session
            self.respond(request_id, session.opened())
            self.update(session, {"sessionUpdate": "available_commands_update", "availableCommands": COMMANDS})
        elif method in ("session/resume", "session/load"):
            session_id = str(params.get("sessionId") or "")
            if not transcript_path(session_id).is_file():
                self.error(request_id, -32603, f"Failed to read session {session_id}; retry, or load it with session/load")
                return
            session = Session(session_id, params.get("cwd") or self.cwd)
            session.resumed = True
            self.sessions[session.id] = session
            self.respond(request_id, session.opened())
            self.update(session, {"sessionUpdate": "available_commands_update", "availableCommands": COMMANDS})
            self.update(session, {"sessionUpdate": "session_info_update", "title": "Fake Conversation"})
        elif method == "session/list":
            brain = HOME / "brain"
            found = []
            for entry in sorted(brain.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True) if brain.is_dir() else []:
                if transcript_path(entry.name).is_file():
                    found.append({"sessionId": entry.name, "cwd": self.cwd, "title": "Fake Conversation",
                                  "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(entry.stat().st_mtime))})
            self.respond(request_id, {"sessions": found})
        elif method == "session/close":
            closed = self.sessions.pop(str(params.get("sessionId") or ""), None)
            if closed is not None:
                closed.closed = True
            self.respond(request_id, {})
        elif method == "session/set_config_option":
            session = self.sessions.get(str(params.get("sessionId") or ""))
            if session is None:
                self.error(request_id, -32602, "session not found")
                return
            option, value = params.get("configId"), params.get("value")
            table = {"model": MODEL_OPTIONS, "thought_level": LEVEL_OPTIONS, "mode": MODE_OPTIONS}.get(str(option))
            if table is None or value not in [item["value"] for item in table]:
                self.error(request_id, -32602, f"invalid value for {option}: {value}")
                return
            if option == "thought_level" and session.model == ORCHESTRATOR:
                self.error(request_id, -32602, f'Thinking level "{value}" is not offered for model "Orchestrator (Argon)"')
                return
            setattr(session, {"model": "model", "thought_level": "level", "mode": "mode"}[str(option)], value)
            self.respond(request_id, {"configOptions": session.config_options()})
            self.update(session, {"sessionUpdate": "config_option_update", "configOptions": session.config_options()})
        elif method == "session/prompt":
            session = self.sessions.get(str(params.get("sessionId") or ""))
            if session is None:
                self.error(request_id, -32602, "session not found")
                return
            blocks = [block for block in params.get("prompt") or [] if isinstance(block, dict)]
            text = "".join(str(block.get("text") or "") for block in blocks if block.get("type", "text") == "text")
            images = [block for block in blocks if block.get("type") == "image"]
            if images and os.environ.get("FAKE_AGY_NO_IMAGES"):
                self.error(request_id, -32602, "image content is not supported")
                return
            if any(not block.get("data") or not str(block.get("mimeType") or "").startswith("image/") for block in images):
                self.error(request_id, -32602, "invalid image block")
                return
            for index, block in enumerate(blocks):
                broken = undecodable(block) if block.get("type") == "image" else None
                if broken:
                    self.error(request_id, -32602, f"Invalid prompt: prompt[{index}]: image: invalid {block.get('mimeType')} payload: {broken}")
                    return
            self.prompts.put((session, request_id, text, [str(block["mimeType"]) for block in images]))
        elif method == "session/cancel":
            session = self.sessions.get(str(params.get("sessionId") or ""))
            if session is not None:
                session.cancel.set()
        elif request_id is not None:
            self.error(request_id, -32601, f"method not found: {method}")


    def serve_prompts(self) -> None:
        while (item := self.prompts.get()) is not None:
            session, request_id, text, media = item
            if session.cancel.is_set() and self.prompts.empty():
                session.cancel.clear()
            elif session.cancel.is_set():
                self.respond(request_id, {"stopReason": "cancelled", "usage": self.usage([])})
                continue
            self.answering = request_id
            session.answered.clear()
            try:
                with session.agent:
                    result = self.turn(session, text, media)
            except Cancelled:
                result = {"stopReason": "cancelled", "usage": self.usage([])}
            except _PromptError as exc:
                self.error(request_id, -32000, str(exc))
                continue
            finally:
                session.cancel.clear()
            if result is not None and self.answering not in self.responded:
                self.respond(self.answering, result)
            session.answered.set()

    @staticmethod
    def usage(calls: list[dict]) -> dict:
        sent = sum(call["input"] for call in calls)
        read = sum(call["read"] for call in calls)
        out = sum(call["output"] for call in calls)
        return {"inputTokens": sent, "outputTokens": out, "cachedReadTokens": read, "cachedWriteTokens": 0,
                "thoughtTokens": 5 * len(calls), "totalTokens": sent + out}

    def pause(self, session: Session, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while True:
            if session.cancel.is_set():
                raise Cancelled()
            if time.monotonic() >= deadline:
                return
            time.sleep(0.02)

    def plan(self, session: Session, calls: list[dict], tool: str, args: dict) -> None:
        call = FIRST_CALL if not calls else LATER_CALL
        calls.append(call)
        record(session.id, session.take(), "PLANNER_RESPONSE", "MODEL", input_tokens=call["input"],
               cache_read_tokens=call["read"], output_tokens=call["output"], tool_calls=[{"name": tool, "args": args}])
        if HOLD:
            self.update(session, {"sessionUpdate": "usage_update", "used": 9000, "size": 1048576})

    def say(self, session: Session, calls: list[dict], text: str) -> None:
        call = LATER_CALL if calls else {**LATER_CALL}
        calls.append(call)
        head, tail = text[: max(1, len(text) // 2)], text[max(1, len(text) // 2):]
        for chunk in (head, tail):
            if chunk:
                self.update(session, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": chunk}})
        if HOLD:
            self.update(session, {"sessionUpdate": "usage_update", "used": 9000, "size": 1048576})
        record(session.id, session.take(), "PLANNER_RESPONSE", "MODEL", input_tokens=call["input"],
               cache_read_tokens=call["read"], output_tokens=call["output"], content=text.strip())

    def hold_until(self, session: Session, calls: list[dict], done: threading.Event) -> bool:
        while not done.is_set():
            if not self.hold_for(session, calls, 0.05):
                return False
        return True

    def hold_for(self, session: Session, calls: list[dict], seconds: float | None) -> bool:
        deadline = None if seconds is None else time.monotonic() + seconds
        while deadline is None or time.monotonic() < deadline:
            if session.closed or session.cancel.is_set():
                return False
            try:
                item = self.prompts.get_nowait()
            except queue.Empty:
                time.sleep(0.02)
                continue
            if item is None:
                return False
            _session, request_id, text, media = item
            if self.answering not in self.responded:
                self.respond(self.answering, {"stopReason": "end_turn", "usage": self.usage(calls)})
            calls.clear()
            self.answering = request_id
            result = self.turn(session, text, media)
            if result is not None:
                usage = result.get("usage") or {}
                calls.append({"input": usage.get("inputTokens", 0), "read": usage.get("cachedReadTokens", 0),
                              "output": usage.get("outputTokens", 0)})
        return not (session.closed or session.cancel.is_set())

    def tool_call(self, session: Session, calls: list[dict], name: str, args: dict, *, kind: str, title: str,
                  run, policy: str, last_input: str, extra: dict | None = None, background: str | None = None) -> str:
        self.plan(session, calls, name, args)
        step = session.take()
        call_id = f"call_{uuid.uuid4().int % 10**19}"
        base = {"toolCallId": call_id, "name": name, "title": title, "kind": kind, "rawInput": dict(args), **(extra or {})}
        self.update(session, {"sessionUpdate": "tool_call", **base, "status": "in_progress"})
        decision = run_hooks(session.id, session.cwd, name, args, step, session.model_name(), last_input)
        verdict = decision.get("decision")
        effective = {**args, **(decision.get("overwrite") or {})}
        if verdict == "deny":
            record(session.id, step, "GENERIC", "MODEL", content=f"tool call denied by pre-tool hook: {decision.get('reason') or ''}")
            self.update(session, {"sessionUpdate": "tool_call_update", **base, "status": "failed",
                                  "content": [{"type": "content", "content": {"type": "text", "text": ""}}], "rawOutput": {"output": ""}})
            return f"denied: {decision.get('reason') or ''}"
        if verdict != "auto_approve" and policy == "ask":
            self.update(session, {"sessionUpdate": "tool_call_update", **base, "status": "pending"})
            outcome = self.ask(session, {"toolCall": {"sessionUpdate": "tool_call", **base, "args": dict(args), "status": "pending"},
                                         "options": [{"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                                                     {"optionId": "deny", "name": "Deny", "kind": "reject_once"}]})
            if outcome.get("optionId") != "allow":
                record(session.id, step, "GENERIC", "MODEL", content="Tool call rejected by the user.")
                self.update(session, {"sessionUpdate": "tool_call_update", **base, "status": "failed",
                                      "content": [{"type": "content", "content": {"type": "text", "text": ""}}], "rawOutput": {"output": ""}})
                return "rejected"
            self.update(session, {"sessionUpdate": "tool_call_update", **base, "status": "in_progress"})
        if background is not None:
            record(session.id, step, "GENERIC", "MODEL", status="RUNNING",
                   content=task_started_text(background, str(effective.get("CommandLine"))))
            self.running_tasks[background] = base
            return "background"
        output = run(effective)
        changed = "A pre-tool hook changed the arguments of this tool call before it ran. Changed: CommandLine.\n\n" if effective != args else ""
        if name == "invoke_subagent" and SPAWN_LAG:
            threading.Timer(SPAWN_LAG, record, args=(session.id, step, "GENERIC", "MODEL"), kwargs={"content": output}).start()
        else:
            record(session.id, step, "GENERIC", "MODEL", content=output)
        done = {"sessionUpdate": "tool_call_update", **base, "status": "completed"}
        if kind == "edit":
            done["content"] = [{"type": "diff", "path": effective.get("Path"), "newText": effective.get("Content")}]
            done["rawOutput"] = {}
        else:
            done["content"] = [{"type": "content", "content": {"type": "text", "text": changed + output}}]
            done["rawOutput"] = {"output": output}
        self.update(session, done)
        return "ran"

    def turn(self, session: Session, text: str, media: list[str] = ()) -> dict:
        calls: list[dict] = []
        if text.strip() == "/compact":
            record(session.id, session.take(), "USER_INPUT", "USER_EXPLICIT", content=user_request("/compact"))
            self.pause(session, float(os.environ.get("FAKE_AGY_COMPACT_SECONDS") or 0))
            if not os.environ.get("FAKE_AGY_COMPACT_NO_CHECKPOINT"):
                record(session.id, session.take(), "CHECKPOINT", "SYSTEM",
                       content="# Resuming from a compaction\n\nYou are continuing work on the task described above. Summary: compacted.")
            return {"stopReason": "end_turn", "usage": self.usage([{"input": 1000, "read": 0, "output": 100}])}
        if not NO_ECHO:
            self.update(session, {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": text}})
        uploads =[str(HOME / "brain" / session.id / ".user_uploaded" / f"uploaded_media_{index}.{mime.split('/')[1]}")
                   for index, mime in enumerate(media)]
        record(session.id, session.take(), "USER_INPUT", "USER_EXPLICIT", content=user_request(text, uploads),
               **({"media": str([{"mime_type": mime, "uri": uri} for mime, uri in zip(media, uploads)])} if media else {}))
        if session.resumed:
            session.resumed = False
            record(session.id, session.take(), "SYSTEM_MESSAGE", "SYSTEM",
                   content=RESUME_NOTICE.format(stamp=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
        if "你读到了用户刚才的消息" in text or "you have read the user's latest message" in text:
            self.say(session, calls, ("Answer: " if "Answer:" in text else "答：") + "在跑命令。")
            target = Path(session.cwd) / "agy-note.txt"
            self.tool_call(session, calls, "write_file", {"Content": "after the reminder\n", "Path": str(target)}, kind="edit",
                           title=f"File {target.name}", run=lambda effective: Path(effective["Path"]).write_text(effective["Content"]) and "",
                           policy="allow", last_input=text, extra={"locations": [{"path": str(target)}]})
            self.say(session, calls, "完成：提醒之后")
            return {"stopReason": "end_turn", "usage": self.usage(calls)}
        custom = re.search(r"CMD:(.+)$", text)
        keywords = text[: custom.start()] if custom else text
        unreadable = "INVALID_ARGUMENT (code 400): Unable to process input: the file or media data is empty, corrupted, or malformed."
        if any("badmedia" in str(step.get("content")) for step in transcript_steps(session.id) if step["type"] == "USER_INPUT"):
            self.say(session, calls, "⚠ " + unreadable)
            return {"stopReason": "end_turn", "usage": self.usage(calls)}
        if "fail" in keywords:
            message = unreadable if "failedmedia" in keywords else "FAILED_PRECONDITION (code 400): fake failure"
            sys.stderr.write(f"error: {message}\nAGY_ERROR: " + json.dumps({"short_error": message, "status": "INVALID_ARGUMENT",
                             "error_code": 400, "code_kind": "http", "retryable": False, "error_id": "fake-1"}) + "\n")
            sys.stderr.flush()
            raise _PromptError(message)
        if "hang" in keywords:
            while True:
                time.sleep(0.05)
        if "sleep" in keywords:
            match = re.search(r"sleep\s+(\d+(?:\.\d+)?)", keywords)
            self.pause(session, float(match.group(1)) if match else 2.0)
        if "vanish" in keywords:
            os._exit(0)
        notes: list[str] = [f"images: {len(media)} {','.join(media)}"] if media else []
        if "tool" in keywords:
            command = custom.group(1).strip() if custom else "agent-say 答：在跑命令" if "zcbsay" in keywords else "echo hi"
            if "zcbsay" in keywords and "chained" in keywords:
                command += "; true"
            if "preface" in keywords:
                self.say(session, calls, "我用 agent-say 回复用户。")
            args = {"CommandLine": command, "WaitMsBeforeAsync": 5000, "toolSummary": f"Run {command}"}
            ran = [command]

            def run_command(effective: dict) -> str:
                ran[0] = effective.get("CommandLine", command)
                if ran[0].startswith("agent-say "):
                    import subprocess
                    done = subprocess.run(["bash", "-c", ran[0]], capture_output=True, text=True)
                    return f"Command exited with code {done.returncode}.\n\nCommand output:\n{done.stdout}{done.stderr}"
                return "Command exited with code 0.\n\nCommand output:\nhi\n"

            outcome = self.tool_call(session, calls, "run_command", args, kind="execute", title=command,
                                     run=run_command, policy="ask", last_input=text)
            if outcome == "ran":
                notes.append(f"tool ran: {ran[0]}")
            elif outcome.startswith("denied: "):
                notes.append(f"tool denied: {outcome[len('denied: '):]}")
            else:
                notes.append("tool rejected: command")
        if "write" in keywords:
            target = Path(session.cwd) / "agy-note.txt"
            self.say(session, calls, "看过了。")
            args = {"Content": "written by fake agy\n", "Path": str(target)}

            def write_file(effective: dict) -> str:
                Path(effective["Path"]).write_text(effective["Content"], encoding="utf-8")
                return ""

            outcome = self.tool_call(session, calls, "write_file", args, kind="edit", title=f"File {target.name}",
                                     run=write_file, policy="allow", last_input=text, extra={"locations": [{"path": str(target)}]})
            notes.append("wrote agy-note.txt" if outcome == "ran" else f"write {outcome}")
        if "mcpsearch" in keywords:
            if LAZY_MCP:
                name, kind, title = "call_mcp_tool", "execute", f"MCP Tool {MCP_TOOL}"
                args = {"Arguments": {"count": 1, "query": "Agent Client Protocol"}, "ServerName": MCP_SERVER,
                        "ToolName": MCP_TOOL}
            else:
                name, kind, title = f"mcp_{MCP_SERVER}_{MCP_TOOL}", "other", MCP_TOOL
                args = {"count": 1, "query": "Agent Client Protocol", "toolSummary": "search the web"}
            outcome = self.tool_call(session, calls, name, args, kind=kind, title=title,
                                     run=lambda _effective: "1. Agent Client Protocol — https://example.org\n",
                                     policy="ask", last_input=text)
            notes.append(f"mcp {name} {outcome}")
        if "mcpstall" in keywords:
            args = {"Arguments": {"count": 1, "query": "ACP"}, "ServerName": MCP_SERVER, "ToolName": MCP_TOOL}
            self.plan(session, calls, "call_mcp_tool", args)
            session.take()
            self.update(session, {"sessionUpdate": "tool_call", "toolCallId": f"call_{uuid.uuid4().int % 10**19}",
                                  "name": "call_mcp_tool", "title": f"MCP Tool {MCP_TOOL}", "kind": "execute",
                                  "rawInput": dict(args), "status": "in_progress"})
            while not session.cancel.is_set():
                time.sleep(0.05)
        if "mcppair" in keywords:
            pair = [("github", "create_issue", {"title": "probe"}), (MCP_SERVER, MCP_TOOL, {"count": 1, "query": "ACP"})]
            held = []
            for server, tool, arguments in pair:
                args = {"Arguments": arguments, "ServerName": server, "ToolName": tool}
                self.plan(session, calls, "call_mcp_tool", args)
                step = session.take()
                base = {"toolCallId": f"call_{uuid.uuid4().int % 10**19}", "name": "call_mcp_tool",
                        "title": f"MCP Tool {tool}", "kind": "execute", "rawInput": dict(args)}
                self.update(session, {"sessionUpdate": "tool_call", **base, "status": "in_progress"})
                decision = run_hooks(session.id, session.cwd, "call_mcp_tool", args, step, session.model_name(), text)
                held.append((tool, step, base, decision))
            for tool, step, base, decision in reversed(held):
                if decision.get("decision") == "deny":
                    record(session.id, step, "GENERIC", "MODEL", content=f"tool call denied by pre-tool hook: {decision.get('reason') or ''}")
                    self.update(session, {"sessionUpdate": "tool_call_update", **base, "status": "failed",
                                          "content": [{"type": "content", "content": {"type": "text", "text": ""}}]})
                    notes.append(f"mcp {tool} denied")
                else:
                    record(session.id, step, "GENERIC", "MODEL", content="ok")
                    self.update(session, {"sessionUpdate": "tool_call_update", **base, "status": "completed",
                                          "content": [{"type": "content", "content": {"type": "text", "text": "ok"}}]})
                    notes.append(f"mcp {tool} ran")
        if "subagent" in keywords:
            args = {"Prompt": "create agy-sub.txt in the workspace", "Role": "worker", "TypeName": "self", "Workspace": "inherit"}
            sub_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{session.id}/sub/worker"))
            outcome = self.tool_call(session, calls, "invoke_subagent", args, kind="other", title="Run invoke_subagent",
                                     run=lambda _effective: created_text(sub_id, session.cwd), policy="allow", last_input=text)
            if outcome == "ran" and "hook" in keywords:
                target = Path(session.cwd) / "agy-sub.txt"
                decision = run_hooks(sub_id, session.cwd, "write_file", {"Content": "sub\n", "Path": str(target)}, 0,
                                     WORKER_MODEL, text)
                if decision.get("decision") == "auto_approve":
                    target.write_text("sub\n", encoding="utf-8")
                notes.append(f"subagent hook: {decision.get('decision')}")
                self.report(session, sub_id, f"subagent hook: {decision.get('decision')}", text)
            elif outcome != "ran":
                notes.append(f"subagent {outcome}")
        if re.search(r"\bdaemon\b", keywords):
            task_id = f"{session.id}/task-{session.step + 1}"
            args = {"CommandLine": "python3 -m http.server 8000", "IsDaemon": True, "WaitMsBeforeAsync": 500,
                    "toolSummary": "Start the server"}
            outcome = self.tool_call(session, calls, "run_command", args, kind="execute", title=args["CommandLine"],
                                     run=lambda _effective: "", policy="ask", last_input=text, background=task_id)
            self.say(session, calls, "The server is running." if outcome == "background" else f"daemon {outcome}")
            return {"stopReason": "end_turn", "usage": self.usage(calls)}
        background = re.search(r"\bbg\s+(\d+(?:\.\d+)?|forever|quick)", keywords)
        task_done: threading.Event | None = None
        if background:
            task_id = f"{session.id}/task-{session.step + 1}"
            command = "sleep 20 && echo done"
            args = {"CommandLine": command, "WaitMsBeforeAsync": 3000, "toolSummary": "Run it in the background"}
            outcome = self.tool_call(session, calls, "run_command", args, kind="execute", title=command,
                                     run=lambda _effective: "", policy="ask", last_input=text, background=task_id)
            if outcome != "background":
                notes.append(f"bg {outcome}")
            elif background.group(1) == "quick":
                self.pause(session, 0.2)
                self.finish_task(session, task_id, prompt_open=True)
                notes.append("bg ended: done")
            else:
                seconds = None if background.group(1) == "forever" else float(background.group(1))
                chain = re.search(r"\bbgchain\s+(\d+)", keywords)
                if HOLD and not (re.search(r"\bworkers\s+(\d+)", keywords) or "delegate" in keywords):
                    self.say(session, calls, "The command is running in the background; I will report when it finishes.")
                    if not self.task_phase(session, task_id, seconds, text, ("bgfollow" in keywords or "bgsay" in keywords),
                                           int(chain.group(1)) if chain else 0, calls=calls):
                        self.cancel_tasks(session)
                        raise Cancelled()
                    return {"stopReason": "end_turn", "usage": self.usage(calls)}
                task_done = threading.Event()
                threading.Thread(target=lambda: (self.task_phase(session, task_id, seconds, text, ("bgfollow" in keywords or "bgsay" in keywords),
                                                                 int(chain.group(1)) if chain else 0, inside=HOLD),
                                                 task_done.set()),
                                 daemon=True, name="fake-agy-task").start()
                if not (re.search(r"\bworkers\s+(\d+)", keywords) or "delegate" in keywords):
                    self.say(session, calls, "The command is running in the background; I will report when it finishes.")
                    return {"stopReason": "end_turn", "usage": self.usage(calls)}
        workers = re.search(r"\bworkers\s+(\d+)", keywords)
        if workers or "delegate" in keywords:
            if session.model == ORCHESTRATOR:
                self.tool_call(session, calls, "exit_plan_mode", {"plan": "1. one worker per file"}, kind="other",
                               title="exit_plan_mode", run=lambda _effective: "Plan approved.", policy="allow", last_input=text)
                session.executing = True
            started: list[str] = []
            for number in range(1, int(workers.group(1)) + 1 if workers else 2):
                worker_id = str(uuid.uuid4())
                args = {"Prompt": f"create w{number}.txt in the workspace, then report", "Role": f"Writer {number}",
                        "TypeName": "self", "Workspace": "inherit"}
                outcome = self.tool_call(session, calls, "invoke_subagent", args, kind="other", title="Run invoke_subagent",
                                         run=lambda _effective, worker_id=worker_id: created_text(worker_id, session.cwd),
                                         policy="allow", last_input=text)
                if outcome == "ran":
                    started.append(worker_id)
            self.say(session, calls, f"Launched {len(started)} worker(s); waiting for their reports.")
            if HOLD:
                if not self.workers_phase(session, started, text, keywords, calls=calls) or not (
                        task_done is None or self.hold_until(session, calls, task_done)):
                    self.cancel_tasks(session)
                    raise Cancelled()
                return {"stopReason": "end_turn", "usage": self.usage(calls)}
            threading.Thread(target=self.workers_phase, args=(session, started, text, keywords), daemon=True,
                             name="fake-agy-workers").start()
            return {"stopReason": "end_turn", "usage": self.usage(calls)}
        if "midanswer" in keywords:
            calls.append(LATER_CALL)
            self.update(session, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "这句话说到一半，"}})
            deadline = time.monotonic() + 5
            while self.prompts.empty() and time.monotonic() < deadline:
                time.sleep(0.02)
            early = not self.prompts.empty()
            if early:
                self.respond(self.answering, {"stopReason": "end_turn", "usage": self.usage(calls)})
                time.sleep(0.1)
            for chunk in ("后半句也说完了。", "\n\n还有第二段。"):
                self.update(session, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": chunk}})
            record(session.id, session.take(), "PLANNER_RESPONSE", "MODEL", input_tokens=LATER_CALL["input"],
                   cache_read_tokens=LATER_CALL["read"], output_tokens=LATER_CALL["output"], content="这句话说到一半，后半句也说完了。\n\n还有第二段。")
            return None if early else {"stopReason": "end_turn", "usage": self.usage(calls)}
        if "awaitnext" in keywords:
            deadline = time.monotonic() + 5
            while self.prompts.empty() and time.monotonic() < deadline:
                time.sleep(0.02)
        self.pause(session, 0)
        if not self.prompts.empty():
            return {"stopReason": "end_turn", "usage": self.usage(calls)}
        answer = f"完成：{keywords.strip()}" + ("" if not notes else " [" + "; ".join(notes) + "]")
        self.say(session, calls, answer)
        return {"stopReason": "end_turn", "usage": self.usage(calls)}


    def finish_task(self, session: Session, task_id: str, *, prompt_open: bool) -> None:
        base = self.running_tasks.pop(task_id, None)
        output = "Command exited with code 0.\n\nCommand output:\ndone\n"
        done = None if base is None else {
            "sessionUpdate": "tool_call_update", **base, "status": "completed",
            "content": [{"type": "content", "content": {"type": "text", "text": output}}],
            "rawOutput": {"output": output, "exit_code": 0}}
        if done is not None and LIVE and not prompt_open:
            self.update(session, done)
            time.sleep(END_LAG)
        record(session.id, session.take(), "SYSTEM_MESSAGE", "SYSTEM", content=task_ended_text(task_id, output))
        if prompt_open and done is not None:
            self.update(session, done)


    def cancel_tasks(self, session: Session) -> None:
        for task_id in [task for task in self.running_tasks if task.startswith(session.id + "/")]:
            base = self.running_tasks.pop(task_id)
            self.update(session, {"sessionUpdate": "tool_call_update", **base, "status": "failed"})

    def post_text(self, session: Session, text: str, calls: list[dict] | None = None) -> None:
        if calls is not None:
            calls.append(LATER_CALL)
        if LIVE:
            said = "\n\n" + text
            for chunk in (said[: len(said) // 2], said[len(said) // 2:]):
                self.update(session, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": chunk}})
            self.update(session, {"sessionUpdate": "usage_update", "used": 9000, "size": 1048576})
        record(session.id, session.take(), "PLANNER_RESPONSE", "MODEL", input_tokens=LATER_CALL["input"],
               cache_read_tokens=LATER_CALL["read"], output_tokens=LATER_CALL["output"], content=text)

    def post_command(self, session: Session, command: dict, last_input: str, *, output: str | None,
                     background: bool = False, calls: list[dict] | None = None, say: str | None = None) -> str:
        if calls is not None:
            calls.append(LATER_CALL)
        if say and LIVE:
            self.update(session, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "\n\n" + say}})
        step = session.take()
        record(session.id, step, "PLANNER_RESPONSE", "MODEL", input_tokens=LATER_CALL["input"],
               cache_read_tokens=LATER_CALL["read"], output_tokens=LATER_CALL["output"],
               tool_calls=[{"name": "run_command", "args": command}], **({"content": say} if say else {}))
        base = {"toolCallId": f"call_{uuid.uuid4().int % 10**19}", "name": "run_command", "title": command["CommandLine"],
                "kind": "execute", "rawInput": dict(command)}
        if LIVE:
            self.update(session, {"sessionUpdate": "usage_update", "used": 9000, "size": 1048576})
            self.update(session, {"sessionUpdate": "tool_call", **base, "status": "in_progress"})
        decision = run_hooks(session.id, session.cwd, "run_command", command, step + 1, session.model_name(), last_input)
        verdict = decision.get("decision")
        if verdict == "deny":
            record(session.id, session.take(), "GENERIC", "MODEL", content="denied")
            if LIVE:
                self.update(session, {"sessionUpdate": "tool_call_update", **base, "status": "failed"})
            return "denied"
        if verdict != "auto_approve":
            if not LIVE:
                return "stuck"
            self.update(session, {"sessionUpdate": "tool_call_update", **base, "status": "pending"})
            try:
                outcome = self.ask(session, {"toolCall": {"sessionUpdate": "tool_call", **base, "status": "pending"},
                                             "options": [{"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                                                         {"optionId": "deny", "name": "Deny", "kind": "reject_once"}]})
            except Cancelled:
                return "stuck"
            if outcome.get("optionId") != "allow":
                record(session.id, session.take(), "GENERIC", "MODEL", content="Tool call rejected by the user.")
                self.update(session, {"sessionUpdate": "tool_call_update", **base, "status": "failed"})
                return "rejected"
            self.update(session, {"sessionUpdate": "tool_call_update", **base, "status": "in_progress"})
        if background:
            running = session.take()
            task_id = f"{session.id}/task-{running}"
            record(session.id, running, "GENERIC", "MODEL", status="RUNNING", content=task_started_text(task_id, command["CommandLine"]))
            self.running_tasks[task_id] = base
            return task_id
        record(session.id, session.take(), "GENERIC", "MODEL", content=output or "")
        if LIVE:
            self.update(session, {"sessionUpdate": "tool_call_update", **base, "status": "completed",
                                  "content": [{"type": "content", "content": {"type": "text", "text": output or ""}}],
                                  "rawOutput": {"output": output or "", "exit_code": 0}})
        return "ran"

    def task_phase(self, session: Session, task_id: str, seconds: float | None, last_input: str, follow_tool: bool,
                   chain: int = 0, calls: list[dict] | None = None, inside: bool = False) -> bool:
        def alive_for(wait: float | None) -> bool:
            if calls is not None:
                return self.hold_for(session, calls, wait)
            deadline = None if wait is None else time.monotonic() + wait
            while deadline is None or time.monotonic() < deadline:
                if session.closed or session.cancel.is_set():
                    return False
                time.sleep(0.02)
            return not (session.closed or session.cancel.is_set())

        agent = contextlib.nullcontext() if inside else session.agent
        if calls is None and not inside and not session.answered.wait(30):
            return False
        for link in range(chain + 1):
            if not alive_for(seconds):
                return False
            self.finish_task(session, task_id, prompt_open=calls is not None or inside)
            if not alive_for(0.3):
                return False
            if link < chain:
                command = {"CommandLine": f"sleep 20 && echo part-{link + 2}", "WaitMsBeforeAsync": 3000,
                           "toolSummary": "Run the next part in the background"}
                with agent:
                    started = self.post_command(session, command, last_input, output=None, background=True, calls=calls)
                if "/task-" not in started:
                    return True
                task_id = started
                if not alive_for(0.2):
                    return False
                with agent:
                    self.post_text(session, f"Part {link + 2} is running in the background; I will report when it finishes.", calls)
        with agent:
            if "bgdaemon" in last_input:
                command = {"CommandLine": "python3 -m http.server 8001", "IsDaemon": True, "WaitMsBeforeAsync": 500,
                           "toolSummary": "Start the server"}
                if "/task-" not in self.post_command(session, command, last_input, output=None, background=True, calls=calls):
                    return True
                time.sleep(0.1)
            if follow_tool:
                command = {"CommandLine": "echo after", "WaitMsBeforeAsync": 5000, "toolSummary": "One more command"}
                said = "It finished; one more command first." if "bgsay" in last_input else None
                if self.post_command(session, command, last_input, output="Command exited with code 0.\n\nCommand output:\nafter\n",
                                     calls=calls, say=said) == "stuck":
                    return True
                time.sleep(0.1)
            if session.closed:
                return False
            self.post_text(session, "The background command finished and printed: done" + (" (then: after)" if follow_tool else ""), calls)
        return True

    def report(self, session: Session, worker_id: str, message: str, last_input: str) -> bool:
        decision = run_hooks(worker_id, session.cwd, "send_message", {"Message": message, "Recipient": session.id}, 3,
                             WORKER_MODEL, last_input)
        if decision.get("decision") == "deny":
            return False
        record(session.id, session.take(), "SYSTEM_MESSAGE", "SYSTEM", content=report_text(worker_id, message))
        return True

    def workers_phase(self, session: Session, workers: list[str], last_input: str, keywords: str,
                      calls: list[dict] | None = None) -> bool:
        pause = float(os.environ.get("FAKE_AGY_WORKER_SECONDS") or 0.3)

        def gone() -> bool:
            return session.closed or session.cancel.is_set()

        def sleep(seconds: float | None) -> None:
            if calls is not None:
                self.hold_for(session, calls, seconds)
            else:
                time.sleep(seconds or 0)

        said: list[str] = []
        for number, worker_id in enumerate(workers, 1):
            sleep(pause)
            if gone():
                return False
            record(worker_id, 0, "USER_INPUT", "USER_EXPLICIT", content=user_request(f"create w{number}.txt"))
            target = Path(session.cwd) / f"w{number}.txt"
            decision = run_hooks(worker_id, session.cwd, "write_file", {"Content": f"worker {number}\n", "Path": str(target)}, 2,
                                 WORKER_MODEL, last_input)
            if decision.get("decision") == "deny":
                message = f"w{number}.txt not written: denied by the hook: {decision.get('reason') or ''}"
            elif decision.get("decision") != "auto_approve":
                message = f"w{number}.txt not written: Permission prompt for write_file timed out"
            else:
                target.write_text(f"worker {number}\n", encoding="utf-8")
                message = f"wrote w{number}.txt"
            record(worker_id, 1, "PLANNER_RESPONSE", "MODEL", input_tokens=300, cache_read_tokens=0, output_tokens=20, content=message)
            if gone() or ("silent" in keywords and number == len(workers)):
                continue
            with session.agent:
                if not self.report(session, worker_id, message, last_input):
                    continue
                said.append(message)
                if len(said) < len(workers) and "quiet" not in keywords:
                    self.post_text(session, f"{len(said)} of {len(workers)} worker(s) reported; waiting for the rest.", calls)
        if gone():
            return False
        if len(said) < len(workers):
            if calls is not None:
                sleep(None)
            return not gone()
        sleep(pause)
        command = {"CommandLine": "ls", "WaitMsBeforeAsync": 5000, "toolSummary": "List the workspace"}
        listing = " ".join(sorted(path.name for path in Path(session.cwd).iterdir() if path.is_file()))
        with session.agent:
            if self.post_command(session, command, last_input, calls=calls,
                                 output=f"Command exited with code 0.\n\nCommand output:\n{listing}\n") == "stuck":
                return True
        sleep(pause)
        if gone():
            return False
        with session.agent:
            self.post_text(session, f"All {len(workers)} worker(s) reported: " + "; ".join(said) + f". Workspace: {listing}", calls)
        return True


class _PromptError(Exception):
    pass


def acp_main() -> int:
    server = Server(arg_value("--add-dir") or os.getcwd())
    threading.Thread(target=server.serve_prompts, daemon=True, name="fake-agy-turns").start()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if isinstance(message, dict):
            server.handle(message)
    from fakes import hold_pipes
    hold_pipes()
    return 0


def envelope(conversation_id: str, status: str, response: str = "", *, error: str = "", num_turns: int = 1,
             usage: dict | None = None, **extra) -> dict:
    body = {"conversation_id": conversation_id, "status": status, "response": response, "error": error,
            "duration_seconds": 0, "num_turns": num_turns, "usage": dict(usage or ZERO_USAGE)}
    body.update(extra)
    return body


def print_mode(prompt: str) -> int:
    if prompt == "/usage":
        emit(envelope("", "SUCCESS", "Gemini Models\tWeekly Limit Remaining\t100%\n", num_turns=0,
                      command={"name": "usage", "data": USAGE_DATA}))
        return 0
    if prompt == "/credits":
        emit(envelope("", "SUCCESS", "Remaining credits\t0\n", num_turns=0,
                      command={"name": "credits", "data": {"remaining_credits": 0, "upgrade_uri": "https://antigravity.google/g1-upgrade"}}))
        return 0
    model, effort = arg_value("--model"), arg_value("--effort")
    if model and effort and re.search(r"-(low|medium|high|xhigh|max)$", model):
        conflict = f'invalid model selection (--model "{model}" --effort "{effort}"): --model {model} conflicts with --effort={effort}'
        sys.stderr.write(f"error: {conflict}\n")
        emit(envelope("", "ERROR", error=conflict, num_turns=0))
        return 1
    if prompt.startswith("/"):
        emit(envelope("", "ERROR", error="slash commands are disabled" if "--disable-slash-commands" in sys.argv
                      else f"unknown command: {prompt}", num_turns=0))
        return 2
    conversation_id = str(uuid.uuid4())
    if "fail" in prompt:
        sys.stderr.write("AGY_ERROR: " + json.dumps({"short_error": "fake side failure", "status": "INVALID_ARGUMENT"}) + "\n")
        emit(envelope(conversation_id, "ERROR", error="fake side failure"))
        return 3
    workspace = arg_value("--add-dir") or os.getcwd()
    notes = f"[workspace {workspace}] "
    wanted = re.search(r"SIDEWRITE:(\S+)", prompt)
    if wanted:
        target = Path(workspace) / wanted.group(1)
        decision = run_hooks(conversation_id, workspace, "write_file", {"Content": "side\n", "Path": str(target)}, 1,
                             model or "gemini-4-argon-medium", prompt)
        if decision.get("decision") in ("allow", "auto_approve"):
            target.write_text("side\n", encoding="utf-8")
        notes += f"[side write: {decision.get('decision')}: {decision.get('reason') or ''}] "
    emit(envelope(conversation_id, "SUCCESS", f"旁答：{notes}{prompt}\n",
                  usage={"input_tokens": 1000, "output_tokens": 25, "thinking_tokens": 5, "cache_read_tokens": 0, "total_tokens": 1025}))
    return 0


def undecodable(block: dict) -> str | None:
    try:
        data = base64.b64decode(str(block.get("data") or ""), validate=True)
    except (binascii.Error, ValueError):
        return "illegal base64 data"
    if block.get("mimeType") == "image/png" and not (
            data.startswith(b"\x89PNG\r\n\x1a\n") and data[12:16] == b"IHDR" and data.endswith(b"IEND\xaeB`\x82")):
        return "png: invalid format: not enough pixel data"
    return None


def main() -> int:
    if os.environ.get("FAKE_EXIT_AT_ONCE"):
        code = int(os.environ["FAKE_EXIT_AT_ONCE"])
        if code < 0:
            import signal
            if -code not in (signal.SIGKILL, signal.SIGSTOP):
                signal.signal(-code, signal.SIG_DFL)
            os.kill(os.getpid(), -code)
        os._exit(code)
    if os.environ.get("FAKE_LEFTOVER"):
        leftover = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with open(os.environ["FAKE_LEFTOVER"], "a", encoding="utf-8") as pids:
            pids.write(f"{leftover.pid}\n")
    argv = sys.argv[1:]
    if argv == ["--version"]:
        print(VERSION)
        return 0
    if argv[:1] == ["update"]:
        print(f"Antigravity CLI is up to date ({VERSION}, fake)")
        return 0
    if argv[:1] == ["models"]:
        if "--output-format" in argv:
            sys.stderr.write("error: unknown flag: --output-format\n")
            return 1
        if os.environ.get("FAKE_AGY_MODELS_FAIL"):
            sys.stderr.write("error: Fetching available models failed: network unreachable\n")
            return 1
        time.sleep(float(os.environ.get("FAKE_AGY_MODELS_SECONDS") or 0))
        sys.stderr.write("Fetching available models...\n")
        sys.stdout.write(MODELS_TEXT)
        return 0
    if argv[:1] == ["acp"]:
        return acp_main()
    prompt = arg_value("-p")
    if prompt is None:
        prompt = arg_value("--print")
    if prompt is not None:
        return print_mode(prompt)
    sys.stderr.write("error: fake agy needs -p or acp\n")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
