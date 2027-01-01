#!/usr/bin/env python3
from __future__ import annotations

import io
import json
import os
import re
import select
import shlex
import signal
import sys
import time
import subprocess
import uuid
from pathlib import Path

signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))


def emit(event: dict) -> None:
    sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def note_control(message: dict) -> None:
    if os.environ.get("FAKE_CLAUDE_CONTROL_LOG"):
        with open(os.environ["FAKE_CLAUDE_CONTROL_LOG"], "a", encoding="utf-8") as handle:
            handle.write(json.dumps(message.get("request") or {}, ensure_ascii=False) + "\n")


def arg_value(flag: str) -> str | None:
    argv = sys.argv[1:]
    return argv[argv.index(flag) + 1] if flag in argv and argv.index(flag) + 1 < len(argv) else None


def mcp_server_names() -> list[str]:
    try:
        servers = json.loads(arg_value("--mcp-config") or "{}").get("mcpServers")
    except (ValueError, AttributeError):
        return []
    return list(servers) if isinstance(servers, dict) else []


SLASH_COMMANDS = [
    {"name": "compact", "description": "Clear the conversation but keep a summary", "argumentHint": "<optional instructions>", "builtin": True},
    {"name": "context", "description": "Show what fills the context", "argumentHint": "", "builtin": True},
    {"name": "code-review", "description": "Review the current diff, or a target, for correctness bugs. Use when the user asks for a review.",
     "menuDescription": "Review the current changes", "argumentHint": "[target]", "builtin": True, "aliases": ["review"]},
    {"name": "tidy", "description": "Tidy the named file (a project skill)", "argumentHint": "<file>", "source": "project"},
    {"name": "config", "description": "Open the settings", "argumentHint": "key=value", "builtin": True},
    {"name": "color", "description": "Set the prompt bar color for this session", "argumentHint": "<color>", "builtin": True},
]
TERMINAL_COMMANDS = ["color"]


NEEDS_TERMINAL = ("help", "status", "resume", "permissions", "btw", "rewind", "diff", "fork", "exit", "memory", "export")


def local_usage_records(session_id: str, parent: str | None) -> str:
    entrypoint = os.environ.get("CLAUDE_CODE_ENTRYPOINT", "sdk-cli")
    lines = []
    for record in (
            {"type": "user", "isMeta": True, "message": {"role": "user", "content":
             "<local-command-caveat>The command below was run directly in Claude Code.</local-command-caveat>"}},
            {"type": "user", "message": {"role": "user", "content": "<command-name>/usage</command-name>\n            "
                                                                    "<command-message>usage</command-message>\n            "
                                                                    "<command-args></command-args>"}},
            {"type": "system", "subtype": "local_command", "isMeta": False, "level": "info",
             "content": "<local-command-stdout>usage</local-command-stdout>"}):
        uid = str(uuid.uuid4())
        lines.append(json.dumps({**record, "entrypoint": entrypoint, "cwd": os.getcwd(), "sessionId": session_id,
                                 "uuid": uid, "parentUuid": parent}))
        parent = uid
    return "\n".join(lines) + "\n"


def own_answer(text: str) -> str | None:
    found = re.match(r"/([A-Za-z0-9:_-]+)(?:\s|\Z)", text)
    if found is None:
        return None
    name = found.group(1)
    if name == "context":
        return "Context: 42k of 200k tokens used.\n收到「" + text + "」"
    if name == "cost":
        return "Total cost: $0.0100 (this session)\n收到「" + text + "」"
    if name == "quiet":
        return ""
    if name == "config":
        return "Set " + text[len("/config"):].strip()
    if name in NEEDS_TERMINAL:
        return f"/{name} isn't available in this environment."
    return None


RATE_LIMIT = {
    "status": "allowed",
    "unifiedWindows": {
        "five_hour": {"utilization": 0.15, "resetsAt": int(time.time()) + 3 * 3600},
        "seven_day": {"utilization": 0.14, "resetsAt": int(time.time()) + 2 * 86400},
    },
}


def cache_usage() -> dict:
    read = int(os.environ.get("FAKE_CLAUDE_CACHE_READ", "2998"))
    written = int(os.environ.get("FAKE_CLAUDE_CACHE_WRITE", "0"))
    usage = {"cache_read_input_tokens": read, "cache_creation_input_tokens": written}
    tier = os.environ.get("FAKE_CLAUDE_CACHE_TTL", "")
    if tier:
        usage["cache_creation"] = {
            "ephemeral_5m_input_tokens": written if tier == "5m" else 0,
            "ephemeral_1h_input_tokens": written if tier == "1h" else 0,
        }
    return usage


def load_checkpoints(transcript: Path) -> dict:
    path = transcript.with_suffix(".ckpt.json")
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_checkpoints(transcript: Path, checkpoints: dict) -> None:
    transcript.with_suffix(".ckpt.json").write_text(json.dumps(checkpoints, ensure_ascii=False), encoding="utf-8")


def main() -> int:
    if os.environ.get("FAKE_CLAUDE_ENV_LOG"):
        with open(os.environ["FAKE_CLAUDE_ENV_LOG"], "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"argv": sys.argv[1:], "DISABLE_AUTOUPDATER": os.environ.get("DISABLE_AUTOUPDATER"),
                                     "CLAUDE_CODE_OAUTH_TOKEN": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")}) + "\n")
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
    if sys.argv[1:] == ["--version"]:
        print("2.1.999 (fake Claude Code)")
        return 0
    if sys.argv[1:2] == ["install"]:
        print(f"Installed {sys.argv[2] if len(sys.argv) > 2 else 'latest'} (fake)")
        return 0
    session_id = arg_value("--session-id") or arg_value("--resume") or str(uuid.uuid4())
    model = arg_value("--model") or "claude-opus-5"
    if "--no-session-persistence" in sys.argv and "--input-format" in sys.argv:
        request = sys.stdin.read()
        if "control_request" in request:
            emit({"type": "control_response", "response": {"subtype": "success", "request_id": "1", "response": {
                "models": [
                    {"value": "default", "resolvedModel": "claude-opus-5[1m]", "displayName": "Default (recommended)",
                     "supportedEffortLevels": ["low", "medium", "high", "xhigh", "max"], "description": "Opus"},
                    {"value": "sonnet", "resolvedModel": "claude-sonnet-5", "displayName": "Sonnet",
                     "supportedEffortLevels": ["low", "medium", "high", "xhigh", "max"], "description": "Sonnet"},
                    {"value": "haiku", "resolvedModel": "claude-haiku-4-5-20251001", "displayName": "Haiku",
                     "description": "Haiku"},
                ]}}})
            return 0
    if "--no-session-persistence" in sys.argv:
        emit({"type": "system", "subtype": "init", "session_id": session_id, "model": model, "cwd": os.getcwd(), "permissionMode": "default"})
        emit({"type": "rate_limit_event", "rate_limit_info": RATE_LIMIT, "session_id": session_id})
        emit({"type": "assistant", "message": {"model": model, "role": "assistant", "content": [{"type": "text", "text": "OK"}], "stop_reason": "end_turn"}, "session_id": session_id})
        emit({"type": "result", "subtype": "success", "is_error": False, "result": "OK", "session_id": session_id, "num_turns": 1, "total_cost_usd": 0.001, "modelUsage": {model: {"contextWindow": 200000}}})
        return 0
    if "--fork-session" in sys.argv:
        projects = Path(os.environ["FAKE_CLAUDE_PROJECTS_DIR"])
        slug = re.sub(r"[^A-Za-z0-9]", "-", os.getcwd())
        source = projects / slug / f"{session_id}.jsonl"
        forked = str(uuid.uuid4())
        keep = arg_value("--resume-session-at")
        if source.exists():
            lines = source.read_text(encoding="utf-8").splitlines()
            if keep:
                cut = next(i for i, line in enumerate(lines) if f'"uuid": "{keep}"' in line)
                lines = lines[: cut + 1]
            tip = next((json.loads(line).get("uuid") for line in reversed(lines) if '"uuid"' in line), None)
            (projects / slug / f"{forked}.jsonl").write_text(
                "\n".join(lines).replace(session_id, forked) + "\n" + local_usage_records(forked, keep or tip), encoding="utf-8"
            )
        emit({"type": "system", "subtype": "init", "session_id": forked, "model": model, "cwd": os.getcwd(), "permissionMode": "default"})
        emit({"type": "result", "subtype": "success", "is_error": False, "result": "usage", "session_id": forked,
              "num_turns": int(os.environ.get("FAKE_CLAUDE_FORK_TURNS", "0")), "total_cost_usd": 0})
        return 0
    if arg_value("--resume-session-at") and arg_value("--print") == "/usage":
        projects = Path(os.environ["FAKE_CLAUDE_PROJECTS_DIR"])
        slug = re.sub(r"[^A-Za-z0-9]", "-", os.getcwd())
        with (projects / slug / f"{session_id}.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(local_usage_records(session_id, arg_value("--resume-session-at")))
        emit({"type": "system", "subtype": "init", "session_id": session_id, "model": model, "cwd": os.getcwd(), "permissionMode": "default"})
        emit({"type": "result", "subtype": "success", "is_error": False, "result": "usage", "session_id": session_id, "num_turns": 0, "total_cost_usd": 0})
        return 0
    name = arg_value("--name")
    entrypoint = os.environ.get("CLAUDE_CODE_ENTRYPOINT", "sdk-cli")
    swallow_flag = os.environ.get("FAKE_CLAUDE_SWALLOW_FLAG", "/tmp/fake-claude-swallowed")
    projects = Path(os.environ["FAKE_CLAUDE_PROJECTS_DIR"])
    slug = re.sub(r"[^A-Za-z0-9]", "-", os.getcwd())
    transcript = projects / slug / f"{session_id}.jsonl"
    transcript.parent.mkdir(parents=True, exist_ok=True)
    resumed = transcript.exists()
    chain_tip = None
    answered = 0
    if resumed:
        for old in transcript.read_text(encoding="utf-8").splitlines():
            try:
                previous = json.loads(old)
            except ValueError:
                continue
            chain_tip = previous.get("uuid") or chain_tip
            answered += previous.get("type") == "assistant"
    with transcript.open("a", encoding="utf-8") as record:
        if not resumed and name:
            record.write(json.dumps({"type": "custom-title", "sessionId": session_id, "customTitle": name}) + "\n")

        emit(
            {
                "type": "system",
                "subtype": "init",
                "session_id": session_id,
                "model": model,
                "cwd": os.getcwd(),
                "permissionMode": arg_value("--permission-mode") or "default",
                "claude_code_version": "fake",
                "slash_commands": (os.environ["FAKE_CLAUDE_COMMANDS"].split(",") if os.environ.get("FAKE_CLAUDE_COMMANDS")
                                   else [command["name"] for command in SLASH_COMMANDS]),
                "terminal_slash_commands": TERMINAL_COMMANDS,
                "resumed": resumed,
                "argv": sys.argv[1:],
                "uuid": str(uuid.uuid4()),
                **({"per_turn_effort_active": os.environ["FAKE_CLAUDE_PER_TURN_EFFORT"] == "1"}
                   if "FAKE_CLAUDE_PER_TURN_EFFORT" in os.environ else {}),
            }
        )
        emit({"type": "system", "subtype": "thinking_tokens", "estimated_tokens": 12, "session_id": session_id})
        if os.environ.get("FAKE_CLAUDE_STALE_TASK"):
            emit({"type": "system", "subtype": "task_notification", "task_id": "old1", "status": "stopped",
                  "summary": "Background agent \"x\" didn't finish before the previous session ended", "session_id": session_id})
            emit({"type": "result", "subtype": "success", "is_error": False, "duration_api_ms": 0, "num_turns": 0,
                  "stop_reason": None, "session_id": session_id, "total_cost_usd": 50.0,
                  "usage": {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}})

        hook = None
        mcp = {"asked": 0, "reconnected": False, "mode": os.environ.get("FAKE_CLAUDE_MCP", "connected")}
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            message = json.loads(line)
            if message.get("type") == "control_request":
                note_control(message)
                request = message.get("request") or {}
                if request.get("subtype") == "rewind_files":
                    checkpoints = load_checkpoints(transcript)
                    point = request.get("user_message_id")
                    if point not in checkpoints:
                        body = {"canRewind": False, "error": "No file checkpoint found for this message."}
                    else:
                        restore: dict = {}
                        for key in list(checkpoints)[list(checkpoints).index(point):]:
                            for path, before in checkpoints[key].items():
                                restore.setdefault(path, before)
                        if request.get("dry_run"):
                            body = {"canRewind": True, "filesChanged": list(restore), "insertions": 1, "deletions": 2}
                        else:
                            for path, before in restore.items():
                                if before is None:
                                    Path(path).unlink(missing_ok=True)
                                else:
                                    Path(path).write_text(before, encoding="utf-8")
                            body = {"canRewind": True, "skippedLinks": 0}
                    emit({"type": "control_response", "response": {"subtype": "success", "request_id": message.get("request_id"), "response": body}})
                    continue
                if request.get("subtype") == "side_question":
                    emit({"type": "system", "subtype": "control_request_progress", "request_id": message.get("request_id"), "status": "started"})
                    ledger = transcript.with_suffix(".cost")
                    total = round((float(ledger.read_text()) if ledger.exists() else 0.0) + 0.002, 6)
                    ledger.write_text(str(total))
                    record.write(json.dumps({"type": "cost-state", "sessionId": session_id, "totalCostUSD": total}) + "\n")
                    record.flush()
                    emit({"type": "control_response", "response": {"subtype": "success", "request_id": message.get("request_id"),
                          "response": {"response": f"旁答：{request.get('question')}（模型 {model}）", "synthetic": False}}})
                    continue
                if request.get("subtype") == "mcp_reconnect":
                    known = request.get("serverName") in mcp_server_names()
                    mcp["reconnected"] = mcp["reconnected"] or known
                    ok = known and mcp["mode"] == "reconnect"
                    emit({"type": "control_response", "response": {"subtype": "success" if ok else "error", "request_id": message.get("request_id"),
                          **({} if ok else {"error": "ENOENT: no such file" if known else f"Server not found: {request.get('serverName')}"})}})
                    continue
                if request.get("subtype") == "mcp_status" and mcp["mode"] == "unsupported":
                    emit({"type": "control_response", "response": {"subtype": "error", "request_id": message.get("request_id"),
                          "error": "Unknown control request subtype: mcp_status"}})
                    continue
                if request.get("subtype") == "mcp_status" and mcp["mode"] == "exit":
                    print("fatal: settings.json is not valid JSON", file=sys.stderr, flush=True)
                    sys.exit(1)
                if request.get("subtype") == "mcp_status":
                    mcp["asked"] += 1
                    mode = mcp["mode"]
                    status = ("pending" if mode.startswith("pending:") and mcp["asked"] <= int(mode.split(":")[1])
                              else "failed" if mode == "failed" or mode == "reconnect" and not mcp["reconnected"]
                              else "connected")
                    servers = [{"name": name, "status": status, **({"error": "ENOENT: no such file"} if status == "failed" else {})}
                               for name in mcp_server_names()]
                    emit({"type": "control_response", "response": {"subtype": "success", "request_id": message.get("request_id"),
                          "response": {"mcpServers": servers}}})
                    continue
                if request.get("subtype") == "initialize":
                    for matcher in (request.get("hooks") or {}).get("PreToolUse") or []:
                        if matcher.get("matcher") == "Bash":
                            hook = (matcher["hookCallbackIds"][0], matcher.get("timeout"))
                emit({"type": "control_response", "response": {"subtype": "success", "request_id": message.get("request_id"),
                      "fake_seeded": request.get("path") if request.get("subtype") == "seed_read_state" else None,
                      **({"response": {"commands": SLASH_COMMANDS, "models": [], "pid": os.getpid()}}
                         if request.get("subtype") == "initialize" else {})}})
                continue
            text = "".join(
                part.get("text", "") for part in message["message"]["content"] if part.get("type") == "text"
            )
            if text.startswith("MERGED "):
                parts = [{"type": "text", "text": text + "\n"}]
                for _ in range(int(text.split()[1])):
                    more = json.loads(sys.stdin.readline())
                    parts += [{"type": "text", "text": part.get("text", "") + "\n"}
                              for part in more["message"]["content"] if part.get("type") == "text"]
                message["message"] = {**message["message"], "content": parts}
                text = "".join(part["text"] for part in parts).rstrip("\n")
            prompt_uuid = str(uuid.uuid4())
            recorded = message["message"]
            said_alone = own_answer(text)
            typed = re.match(r"/([A-Za-z0-9:_-]+)\s*(.*)\Z", text, re.DOTALL)
            if typed is not None and typed.group(1) in ("clear", "reset", "new"):
                fresh = str(uuid.uuid4())
                emit({"type": "conversation_reset", "new_conversation_id": str(uuid.uuid4()), "trigger": "clear",
                      "session_id": session_id, "uuid": str(uuid.uuid4())})
                transcript.with_name(f"{fresh}.jsonl").write_text(
                    json.dumps({"type": "custom-title", "sessionId": fresh, "customTitle": name or "cleared"}) + "\n", encoding="utf-8")
                emit({"type": "system", "subtype": "init", "session_id": fresh, "model": model, "cwd": os.getcwd(),
                      "permissionMode": arg_value("--permission-mode") or "default", "claude_code_version": "fake",
                      "slash_commands": [command["name"] for command in SLASH_COMMANDS], "uuid": str(uuid.uuid4())})
                emit({"type": "result", "subtype": "success", "is_error": False, "result": "", "session_id": fresh,
                      "queued_turn_count": 0, "num_turns": 0, "duration_api_ms": 0, "total_cost_usd": 0,
                      "usage": {"input_tokens": 0, "output_tokens": 0}, "modelUsage": {}, "local_command": typed.group(1)})
                continue
            wrote_line = False
            if said_alone is not None and typed.group(1) in NEEDS_TERMINAL:
                wrote_line = True
                record.write(json.dumps({"type": "system", "subtype": "local_command", "entrypoint": entrypoint, "cwd": os.getcwd(),
                                         "sessionId": session_id, "content": text, "isMeta": False, "level": "info",
                                         "uuid": prompt_uuid, "parentUuid": chain_tip}) + "\n")
            elif said_alone is not None:
                caveat = str(uuid.uuid4())
                record.write(json.dumps({"type": "user", "isMeta": True, "entrypoint": entrypoint, "cwd": os.getcwd(), "sessionId": session_id,
                                         "uuid": caveat, "parentUuid": chain_tip, "message": {"role": "user", "content":
                                         "<local-command-caveat>The command below was run directly in Claude Code.</local-command-caveat>"}}) + "\n")
                chain_tip = caveat
                recorded = {"role": "user", "content": f"<command-name>/{typed.group(1)}</command-name>\n            "
                                                       f"<command-message>{typed.group(1)}</command-message>\n            "
                                                       f"<command-args>{typed.group(2)}</command-args>"}
            elif typed is not None and typed.group(1) == "tidy":
                recorded = {"role": "user", "content": f"<command-message>tidy</command-message>\n<command-name>/tidy</command-name>"
                                                       + (f"\n<command-args>{typed.group(2)}</command-args>" if typed.group(2) else "")}
            if text.startswith("/review"):
                caveat = str(uuid.uuid4())
                record.write(json.dumps({"type": "user", "isMeta": True, "entrypoint": entrypoint, "cwd": os.getcwd(), "sessionId": session_id,
                                         "uuid": caveat, "parentUuid": chain_tip, "message": {"role": "user", "content":
                                         "<local-command-caveat>The command below was run directly in Claude Code.</local-command-caveat>"}}) + "\n")
                chain_tip = caveat
                recorded = {"role": "user", "content": "/code-review" + text[len("/review"):]}
            if not wrote_line:
                record.write(
                    json.dumps({"type": "user", "entrypoint": entrypoint, "cwd": os.getcwd(), "message": recorded, "sessionId": session_id,
                                "uuid": prompt_uuid, "parentUuid": chain_tip})
                    + "\n"
                )
            chain_tip = prompt_uuid
            if said_alone is None and typed is not None and typed.group(1) == "tidy":
                expansion = str(uuid.uuid4())
                record.write(json.dumps({"type": "user", "isMeta": True, "entrypoint": entrypoint, "cwd": os.getcwd(), "sessionId": session_id,
                                         "uuid": expansion, "parentUuid": chain_tip, "message": {"role": "user", "content": [
                                             {"type": "text", "text": "Tidy the named file.\n"}]}}) + "\n")
                chain_tip = expansion
            if said_alone is None:
                emit({"type": "user", "isReplay": True, "message": message["message"], "session_id": session_id, "uuid": str(uuid.uuid4())})
            if text.startswith("EXITCASE "):
                mode = text.split()[1]
                here = Path(os.getcwd())
                emit({"type": "assistant", "message": {"model": model, "role": "assistant", "content": [{"type": "text", "text": "第一条的回答"}],
                      "stop_reason": "end_turn", "usage": {"input_tokens": 2, "output_tokens": 20}}, "session_id": session_id, "uuid": str(uuid.uuid4())})
                (here / "exitcase-ready").write_text("")
                more = None
                if mode in ("a", "c", "d", "e"):
                    more = json.loads(sys.stdin.readline())
                else:
                    deadline = time.time() + 10
                    while not (here / "exitcase-go").exists() and time.time() < deadline:
                        time.sleep(0.05)
                if mode != "d":
                    emit({"type": "result", "subtype": "success", "is_error": False, "result": "第一条的回答", "session_id": session_id,
                          "queued_turn_count": 1, "num_turns": 1, "total_cost_usd": 0.01})
                if mode == "c":
                    emit({"type": "user", "isReplay": True, "message": more["message"], "session_id": session_id, "uuid": str(uuid.uuid4())})
                    emit({"type": "assistant", "message": {"model": model, "role": "assistant", "content": [{"type": "text", "text": "追加的半截回答"}],
                          "stop_reason": None, "usage": {"input_tokens": 2, "output_tokens": 5}}, "session_id": session_id, "uuid": str(uuid.uuid4())})
                if mode == "e":
                    time.sleep(60)
                sys.stdout.flush()
                os._exit(int(os.environ.get("FAKE_EXIT_CODE", "0")))
            if os.environ.get("FAKE_CLAUDE_SCRIPT"):
                script = json.loads(Path(os.environ["FAKE_CLAUDE_SCRIPT"]).read_text(encoding="utf-8"))
                notes = Path(os.environ["FAKE_CLAUDE_SCRIPT_LOG"])
                at_eof = False

                def poll_eof(wait: float) -> None:
                    nonlocal at_eof
                    while not at_eof and select.select([sys.stdin], [], [], wait)[0]:
                        if sys.stdin.readline() == "":
                            at_eof = True
                            with notes.open("a", encoding="utf-8") as handle:
                                handle.write(f"eof before {emitted}\n")

                emitted = 0
                for item in script:
                    poll_eof(0.02)
                    if "_pause" in item:
                        time.sleep(item["_pause"])
                        continue
                    emit({**item, "session_id": session_id})
                    emitted += 1
                poll_eof(3.0)
                if not at_eof:
                    with notes.open("a", encoding="utf-8") as handle:
                        handle.write("no eof\n")
                return 0
            checkpoints = load_checkpoints(transcript)
            if os.environ.get("CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING"):
                checkpoints[prompt_uuid] = {}
                save_checkpoints(transcript, checkpoints)

            def assistant(content: list[dict], stop_reason: str | None = None) -> None:
                emit(
                    {
                        "type": "assistant",
                        "message": {
                            "model": model,
                            "role": "assistant",
                            "content": content,
                            "stop_reason": stop_reason,
                            "usage": {"input_tokens": 2, "output_tokens": 20, **cache_usage()},
                        },
                        "session_id": session_id,
                        "uuid": str(uuid.uuid4()),
                    }
                )

            overload_count = transcript.with_suffix(".overload")
            overloaded = int(overload_count.read_text()) if overload_count.exists() else 0
            if overloaded < int(os.environ.get("FAKE_CLAUDE_OVERLOAD", "0")):
                overload_count.write_text(str(overloaded + 1))
                shape = os.environ.get("FAKE_CLAUDE_OVERLOAD_SHAPE", "529")
                if shape.startswith("rejected"):
                    emit({"type": "rate_limit_event", "session_id": session_id, "rate_limit_info": {
                        **RATE_LIMIT, "status": "rejected", "rateLimitType": "five_hour", "resetsAt": int(time.time()) + 2 * 3600,
                        "utilization": 1.0, "surpassedThreshold": 1.0, "isUsingOverage": False, "overageStatus": "rejected",
                        "overageDisabledReason": "org_level_disabled"}})
                    sys.stdout.flush()
                    if shape == "rejected-silent":
                        os._exit(1)
                    if shape == "rejected-hang":
                        time.sleep(60)
                        os._exit(1)
                    shape = "429"
                code = 429 if shape == "429" else 529
                kind = "rate_limit_error" if code == 429 else "overloaded_error"
                said = f'API Error: {code} {{"type":"error","error":{{"type":"{kind}","message":"Overloaded"}}}}'
                status_fields = {} if shape == "text" else {"api_error_status": code}
                zero = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
                if shape == "replied":
                    emit({"type": "assistant", "message": {"model": model, "role": "assistant", "content": [{"type": "text", "text": "在"}],
                          "stop_reason": None, "usage": zero}, "session_id": session_id, "uuid": str(uuid.uuid4())})
                if shape == "cached":
                    zero = {**zero, "cache_read_input_tokens": 2998}
                emit({"type": "assistant", "message": {"model": "<synthetic>", "role": "assistant", "content": [{"type": "text", "text": said}],
                      "stop_reason": "stop_sequence", "usage": zero}, "is_api_error_message": True, **status_fields,
                      "session_id": session_id, "uuid": str(uuid.uuid4())})
                record.write(json.dumps({"type": "assistant", "entrypoint": entrypoint, "cwd": os.getcwd(), "sessionId": session_id,
                                         "isApiErrorMessage": True, **({} if shape == "text" else {"apiErrorStatus": code}),
                                         "message": {"model": "<synthetic>", "content": [{"type": "text", "text": said}]},
                                         "uuid": str(uuid.uuid4()), "parentUuid": chain_tip}) + "\n")
                record.flush()
                emit({"type": "result", "subtype": "success", "is_error": True, **status_fields, "terminal_reason": "api_error",
                      "result": said, "session_id": session_id, "num_turns": 1, "total_cost_usd": 0, "usage": zero, "modelUsage": {}})
                continue
            if text.startswith("INTERNAL "):
                kind = text.split()[1]
                if kind == "plain":
                    emit({"type": "user", "isReplay": True, "message": message["message"], "session_id": session_id, "uuid": str(uuid.uuid4())})
                (Path(os.getcwd()) / "prompt-echoed").write_text("")
                more = json.loads(sys.stdin.readline())
                if kind in ("task", "peer"):
                    emit({"type": "user", "isReplay": True, "session_id": session_id, "uuid": str(uuid.uuid4()),
                          "message": {"role": "user", "content": [{"type": "text", "text": "<task-notification>b1 done</task-notification>"}]},
                          **({"origin": {"kind": "task-notification"}} if kind == "task"
                             else {"isSynthetic": True, "origin": {"kind": "peer"}})})
                assistant([{"type": "text", "text": f"完成：{text}"}], stop_reason="end_turn")
                emit({"type": "result", "subtype": "success", "is_error": False, "result": f"完成：{text}", "session_id": session_id,
                      "queued_turn_count": 0, "num_turns": 1, "total_cost_usd": 0.01})
                closed = bool(select.select([sys.stdin], [], [], 0.5)[0])
                follow = "".join(part.get("text", "") for part in more["message"]["content"] if part.get("type") == "text")
                echoed = more["message"]
                if not follow.strip() or follow.startswith("/"):
                    echoed = {"role": "user", "content": follow if follow.strip() else "(no content)"}
                (Path(os.getcwd()) / "followup-echoed").write_text("")
                emit({"type": "user", "isReplay": True, "message": echoed, "session_id": session_id, "uuid": str(uuid.uuid4())})
                done = f"完成：{follow.strip() or '(no content)'} [stdin {'closed' if closed else 'open'}]"
                assistant([{"type": "text", "text": done}], stop_reason="end_turn")
                emit({"type": "result", "subtype": "success", "is_error": False, "result": done, "session_id": session_id,
                      "queued_turn_count": 0, "num_turns": 1, "total_cost_usd": 0.02})
                continue
            if text.startswith("READMID"):
                words = text.splitlines()[0].split()
                assistant([{"type": "text", "text": "先说一句。"}])
                (Path(os.getcwd()) / "readmid-ready").write_text("")

                def next_user() -> dict:
                    while True:
                        incoming = json.loads(sys.stdin.readline())
                        if incoming.get("type") == "user":
                            return incoming
                        if incoming.get("type") == "control_request":
                            note_control(incoming)
                            emit({"type": "control_response", "response": {"subtype": "success", "request_id": incoming.get("request_id"), "response": {}}})

                def words_of(incoming: dict) -> str:
                    return "".join(p.get("text", "") for p in incoming["message"]["content"] if p.get("type") == "text")

                follows: list[dict] = [next_user() for _ in range(2 if "two" in words else 1)]
                for follow in follows:
                    emit({"type": "user", "isReplay": True, "message": follow["message"], "session_id": session_id, "uuid": str(uuid.uuid4())})
                mark = "回：" if "plain" in words else "Answer: " if "Note from the Bot" in words_of(follows[-1]) else "答："
                said = mark + words_of(follows[-1]).split("\n")[0]
                calls = iter(range(1, 100))

                def step(remark: str | None = None) -> None:
                    tool_id = f"toolu_rm{next(calls)}"
                    assistant(([{"type": "text", "text": remark}] if remark else [])
                              + [{"type": "tool_use", "id": tool_id, "name": "Bash", "input": {"command": "true"}}])
                    emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_id, "content": "ok"}]}, "session_id": session_id})

                def say(spoken: str, *, beside: bool = False, shape: str | None = None) -> int:
                    tool_id = f"toolu_rm{next(calls)}"
                    piped = "\n" in spoken
                    command = "agent-say <<'EOF'\n" + spoken + "\nEOF" if piped else "agent-say " + shlex.quote(spoken)
                    texts = [spoken]
                    if shape == "chained":
                        command, piped = "agent-say <<'EOF'\n" + spoken + "\nEOF\ntrue", True
                    elif shape == "twice":
                        texts.append("答：再补充一句。")
                        command = "; ".join("agent-say " + shlex.quote(text) for text in texts)
                    elif shape == "after":
                        command = "true && agent-say " + shlex.quote(spoken)
                    elif shape == "quiet":
                        command = "agent-say " + shlex.quote(spoken) + " > /dev/null; true"
                    elif shape == "unsaid":
                        command, texts = "false && agent-say " + shlex.quote(spoken), []
                    program = "zcb-say" if "former" in words else "agent-say"
                    command = command.replace("agent-say", program)
                    blocks = [{"type": "tool_use", "id": tool_id, "name": "Bash", "input": {"command": command}}]
                    if beside:
                        blocks.append({"type": "tool_use", "id": tool_id + "b", "name": "Bash", "input": {"command": "true"}})
                    if "before" in words:
                        blocks.insert(0, {"type": "tool_use", "id": tool_id + "a", "name": "Bash", "input": {"command": "true"}})
                    if "preface" in words:
                        blocks.insert(0, {"type": "text", "text": "我用 agent-say 回复用户。"})
                    if "prefaceupdate" in words:
                        blocks.insert(0, {"type": "thinking", "thinking": "准备回复用户的问题。", "signature": "c2ln"})
                    tools = [block for block in blocks if block["type"] == "tool_use"]
                    reply = f"msg_{uuid.uuid4().hex[:12]}"
                    for block in blocks:
                        emit({"type": "assistant", "message": {"id": reply, "model": model, "role": "assistant", "content": [block],
                                                               "usage": {"input_tokens": 2, "output_tokens": 20}},
                              "session_id": session_id, "uuid": str(uuid.uuid4())})
                    if "before" in words:
                        tools = [block for block in tools if block["id"] != tool_id + "a"]
                        emit({"type": "user", "message": {"role": "user", "content": [
                            {"type": "tool_result", "tool_use_id": tool_id + "a", "content": "ok"}]}, "session_id": session_id})
                    held: list[dict] = []
                    if shape and hook is not None:
                        emit({"type": "control_request", "request_id": f"hk-{tool_id}", "request": {
                            "subtype": "hook_callback", "callback_id": hook[0], "tool_use_id": tool_id,
                            "input": {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}}})
                        while True:
                            incoming = json.loads(sys.stdin.readline())
                            if incoming.get("type") == "control_response":
                                break
                            if incoming.get("type") == "user":
                                held.append(incoming)
                            elif incoming.get("type") == "control_request":
                                note_control(incoming)
                                emit({"type": "control_response", "response": {"subtype": "success", "request_id": incoming.get("request_id"), "response": {}}})
                    said_all: list[str] = []
                    for text in texts:
                        done = subprocess.run([program] if piped else [program, text], input=text if piped else None,
                                              capture_output=True, text=True)
                        said_all.append((done.stdout + done.stderr).strip() or f"exit {done.returncode}")
                        with (Path(os.getcwd()) / "readmid-says").open("a", encoding="utf-8") as log:
                            log.write(json.dumps([done.returncode, said_all[-1]], ensure_ascii=False) + "\n")
                    printed = "" if shape == "quiet" else "\n".join(said_all)
                    for block in tools:
                        emit({"type": "user", "message": {"role": "user", "content": [
                            {"type": "tool_result", "tool_use_id": block["id"], "content": printed if block["id"] == tool_id else "ok"}]},
                            "session_id": session_id})
                    for reminder in held:
                        take_reminder(reminder)
                    return len(held)

                def update(summary: str, *, parent: str | None = None) -> None:
                    tool_id = f"toolu_rm{next(calls)}"
                    reply = f"msg_{uuid.uuid4().hex[:12]}"
                    for block in ({"type": "thinking", "thinking": summary, "signature": "c2ln"},
                                  {"type": "tool_use", "id": tool_id, "name": "Bash", "input": {"command": "true"}}):
                        emit({"type": "assistant", "message": {"id": reply, "model": model, "role": "assistant", "content": [block],
                                                               "usage": {"input_tokens": 2, "output_tokens": 20}},
                              "parent_tool_use_id": parent, "session_id": session_id, "uuid": str(uuid.uuid4())})
                    emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_id, "content": "ok"}]},
                          "parent_tool_use_id": parent, "session_id": session_id})

                def take_reminder(reminder: dict | None = None) -> None:
                    reminder = reminder or next_user()
                    with (Path(os.getcwd()) / "readmid-steers").open("a", encoding="utf-8") as log:
                        log.write(json.dumps(words_of(reminder), ensure_ascii=False) + "\n")
                    emit({"type": "user", "isReplay": True, "message": reminder["message"], "session_id": session_id, "uuid": str(uuid.uuid4())})

                if "update" in words:
                    summary = "告诉用户：" + words_of(follows[-1]).split("\n")[0]
                    if "ask" in words:
                        summary += "\n❓ 要不要顺便清缓存？"
                    if "child" in words:
                        update("子 agent 自己的话。", parent="toolu_agent")
                    if "late" in words:
                        step()
                        take_reminder()
                    update(summary)
                    while "late" in words and select.select([sys.stdin], [], [], 2.0)[0]:
                        take_reminder()
                        step()
                    said = "完成：" + " ".join(words)
                elif "say" in words:
                    spoken = said
                    if "long" in words:
                        spoken = said + "\n\n第二段：`a*b` 和 $HOME 原样。\n\n❓ 要不要顺便清缓存？"
                    if "swallowed" in words:
                        while True:
                            assistant([{"type": "thinking", "thinking": "", "signature": "c2ln"}])
                            step()
                            if not select.select([sys.stdin], [], [], 2.0)[0]:
                                break
                            take_reminder()
                    else:
                        if "think" in words:
                            assistant([{"type": "thinking", "thinking": "", "signature": "c2ln"}])
                            step()
                            take_reminder()
                        if "late" in words:
                            step()
                            step(said)
                            take_reminder()
                        shape = next((word for word in ("chained", "twice", "after", "quiet", "unsaid") if word in words), None)
                        reminded = say(spoken, beside="beside" in words, shape=shape)
                        if shape == "unsaid":
                            if not reminded:
                                take_reminder()
                            say(spoken)
                        if "more" in words:
                            step()
                            say("答：再补充一句。")
                    said = (said.split("：", 1)[-1].strip() + "\n\n---\n\n" if "again" in words else "") + "完成：" + " ".join(words)
                elif {"think", "ignore", "late"} & set(words):
                    if "think" in words:
                        assistant([{"type": "thinking", "thinking": "", "signature": "c2ln"}])
                    step()
                    if "late" in words:
                        step(said)
                        take_reminder()
                    elif "think" in words:
                        step("接着改代码。")
                        take_reminder()
                        step(said)
                    else:
                        take_reminder()
                        if "chatty" not in words:
                            step()
                        step("接着改代码。")
                        while select.select([sys.stdin], [], [], 2.0)[0]:
                            take_reminder()
                            step()
                    said = "完成：" + " ".join(words)
                elif "end" not in words:
                    step(said)
                    said = "完成：" + " ".join(words)
                assistant([{"type": "text", "text": said}], stop_reason="end_turn")
                emit({"type": "result", "subtype": "success", "is_error": False, "result": said, "session_id": session_id,
                      "queued_turn_count": 0, "num_turns": 1, "total_cost_usd": 0.01})
                continue
            if text.startswith("YIELD"):
                words = text.splitlines()[0].split()
                kind = words[1] if len(words) > 1 else "bash"
                seconds = float(next((w.split("=", 1)[1] for w in words if w.startswith("secs=")), "3"))
                late, refuse, gone = "late" in words, "error" in words, "gone" in words
                here = Path(os.getcwd())
                held: list[dict] = []
                feed = io.TextIOWrapper(io.FileIO(0, closefd=False), encoding="utf-8")
                feed._CHUNK_SIZE = 1

                def system(subtype: str, **fields) -> None:
                    emit({"type": "system", "subtype": subtype, "session_id": session_id, "uuid": str(uuid.uuid4()), **fields})

                def result_for(tool_id: str, content, parent: str | None = None) -> None:
                    emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_id, "content": content}]},
                          "parent_tool_use_id": parent, "session_id": session_id})

                def answer(messages: list[dict], new_segment: bool, origin: dict | None = None, said: str | None = None) -> None:
                    if new_segment:
                        system("init", model=model, cwd=os.getcwd(), permissionMode=arg_value("--permission-mode") or "default")
                    for follow in messages:
                        emit({"type": "user", "isReplay": True, "message": follow["message"], "session_id": session_id, "uuid": str(uuid.uuid4())})
                    if said is None:
                        said = "已读追加：" + "；".join("".join(p.get("text", "") for p in m["message"]["content"]).split("\n")[0] for m in messages)
                    assistant([{"type": "text", "text": said}], stop_reason="end_turn")
                    emit({"type": "result", "subtype": "success", "is_error": False, "result": said, "session_id": session_id,
                          "queued_turn_count": 0, "num_turns": 1, "total_cost_usd": 0.01, **({"origin": origin} if origin else {})})

                steps: dict[str, str] = {}
                moved: dict[str, str] = {}
                if kind in ("bash", "two"):
                    calls = ["toolu_y1"] + (["toolu_y2"] if kind == "two" else [])
                    assistant([{"type": "tool_use", "id": call, "name": "Bash", "input": {"command": "make test", "description": "跑测试"}} for call in calls])
                    if late:
                        held.append(json.loads(feed.readline()))
                    for number, call in enumerate(calls, 1):
                        steps[call] = f"by{number}"
                        system("task_started", task_id=f"by{number}", tool_use_id=call, task_type="local_bash", is_backgrounded=False, description="跑测试")
                else:
                    background = kind == "bgagent"
                    assistant([{"type": "tool_use", "id": "toolu_ya", "name": "Agent",
                                "input": {"description": "查资料", "prompt": "查一下", "run_in_background": background}}])
                    system("task_started", task_id="ya", tool_use_id="toolu_ya", task_type="local_agent", is_backgrounded=background, description="查资料")
                    if background:
                        result_for("toolu_ya", "Async agent launched successfully.")
                        answer([], False, said="已派出子 agent。")
                    else:
                        steps["toolu_ya"] = "ya"
                    emit({"type": "assistant", "parent_tool_use_id": "toolu_ya", "session_id": session_id, "message": {"model": model, "role": "assistant",
                          "content": [{"type": "tool_use", "id": "toolu_ys", "name": "Bash", "input": {"command": "make test"}}]}})
                    system("task_started", task_id="ys", tool_use_id="toolu_ys", task_type="local_bash", is_backgrounded=False,
                           owned_by_subagent=True, parent_task_id="ya", description="make test")
                (here / "yield-started").write_text("")
                deadline = time.time() + seconds
                closed = False
                while time.time() < deadline:
                    if not select.select([0], [], [], max(0.0, deadline - time.time()))[0]:
                        break
                    line = feed.readline()
                    if not line:
                        closed = True
                        break
                    if not line.strip():
                        continue
                    incoming = json.loads(line)
                    if incoming.get("type") == "user":
                        if steps:
                            held.append(incoming)
                        else:
                            answer([incoming], True)
                        continue
                    if incoming.get("type") != "control_request":
                        continue
                    note_control(incoming)
                    request = incoming.get("request") or {}
                    request_id = incoming.get("request_id")
                    if request.get("subtype") != "background_tasks":
                        emit({"type": "control_response", "response": {"subtype": "success", "request_id": request_id, "response": {}}})
                        continue
                    if refuse:
                        emit({"type": "control_response", "response": {"subtype": "error", "request_id": request_id,
                              "error": "background_tasks is not supported in this context (callback not registered)"}})
                        continue
                    call = request.get("tool_use_id")
                    if gone or call not in steps:
                        emit({"type": "control_response", "response": {"subtype": "success", "request_id": request_id, "response": {"backgrounded": False}}})
                        continue
                    task = moved[call] = steps.pop(call)
                    system("background_tasks_changed", tasks=[{"task_id": t, "task_type": "local_agent" if t == "ya" else "local_bash"} for t in moved.values()])
                    system("task_updated", task_id=task, patch={"is_backgrounded": True})
                    emit({"type": "control_response", "response": {"subtype": "success", "request_id": request_id, "response": {"backgrounded": True}}})
                    result_for(call, "Async agent launched successfully." if task == "ya"
                               else f"Command was manually backgrounded by user with ID: {task}.")
                    if not steps:
                        answer(held, False)
                        held = []
                if closed:
                    break
                if kind in ("agent", "bgagent"):
                    system("task_notification", task_id="ys", tool_use_id="toolu_ys", status="completed", owned_by_subagent=True, summary="make test")
                    result_for("toolu_ys", "tests passed", parent="toolu_ya")
                    emit({"type": "assistant", "parent_tool_use_id": "toolu_ya", "session_id": session_id, "message": {"model": model, "role": "assistant",
                          "content": [{"type": "text", "text": "子 agent 报告：测试通过"}]}})
                for call, task in steps.items():
                    system("task_notification", task_id=task, tool_use_id=call, status="completed", summary="跑测试")
                    result_for(call, "子 agent 报告：测试通过" if task == "ya" else "tests passed")
                if steps:
                    answer(held, False, said=("已读追加：" + "；".join("".join(p.get("text", "") for p in m["message"]["content"]).split("\n")[0] for m in held))
                           if held else "步骤跑完了。")
                for call, task in list(moved.items()) + ([("toolu_ya", "ya")] if kind == "bgagent" else []):
                    system("task_updated", task_id=task, patch={"status": "completed", "end_time": 1})
                    system("task_notification", task_id=task, tool_use_id=call, status="completed",
                           summary="子 agent 报告：测试通过" if task == "ya" else "跑测试")
                    system("background_tasks_changed", tasks=[])
                    answer([], True, origin={"kind": "task-notification"}, said=f"后台步骤 {task} 完成。")
                continue
            interrupted = False
            for index in range(text.count("ASKQ")):
                tool_id = f"toolu_ask{index}"
                question = {"question": "Which colour?", "header": "Colour", "multiSelect": False,
                            "options": [{"label": "Red", "description": "warm"}, {"label": "Blue", "description": "calm"}]}
                assistant([{"type": "tool_use", "id": tool_id, "name": "AskUserQuestion", "input": {"questions": [question]}}])
                outcome = "No such tool available: AskUserQuestion"
                if "--permission-prompt-tool" in sys.argv:
                    request_id = f"ask-{uuid.uuid4().hex[:8]}"
                    emit({"type": "control_request", "request_id": request_id, "request": {
                        "subtype": "can_use_tool", "tool_name": "AskUserQuestion", "display_name": "AskUserQuestion",
                        "input": {"questions": [question]}, "tool_use_id": tool_id, "requires_user_interaction": True}})
                    while True:
                        reply = json.loads(sys.stdin.readline())
                        if reply.get("type") == "control_response" and reply["response"].get("request_id") == request_id:
                            break
                    decision = reply["response"]["response"]
                    outcome = f"{decision.get('behavior')}: {decision.get('message')}"
                emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_id, "content": outcome}]}, "session_id": session_id})
                text += f"\n[ask {outcome}]"
            if "OWNCHOICE" in text:
                assistant([{"type": "text", "text": "先问一句。\n\n❓ 可以继续吗？\n- 允许\n- 拒绝"},
                           {"type": "tool_use", "id": "toolu_own", "name": "Bash", "input": {"command": "true"}}])
                emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_own", "content": "ok"}]}, "session_id": session_id})
            for index, command in enumerate(re.findall(r"ASKPERM:(\{[^}]*\}|\S+)", text)):
                command = command[1:-1] if command.startswith("{") else command
                tool_id = f"toolu_perm{index}"
                assistant([{"type": "tool_use", "id": tool_id, "name": "Bash", "input": {"command": command, "description": f"跑 {command}"}}])
                outcome = f"denied without asking: {command}"
                local_settings = Path(os.getcwd()) / ".claude" / "settings.local.json"
                allowed = json.loads(local_settings.read_text(encoding="utf-8")).get("permissions", {}).get("allow", []) if local_settings.exists() else []
                if f"Bash({command})" in allowed:
                    outcome = f"ran {command} (allowed by settings)"
                elif "--permission-prompt-tool" in sys.argv:
                    request_id = f"perm-{uuid.uuid4().hex[:8]}"
                    emit({"type": "control_request", "request_id": request_id, "request": {
                        "subtype": "can_use_tool", "tool_name": "Bash", "display_name": "Bash",
                        "input": {"command": command, "description": f"跑 {command}"}, "description": f"跑 {command}",
                        "tool_use_id": tool_id,
                        "permission_suggestions": [
                            {"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": command}], "behavior": "allow", "destination": "localSettings"},
                            {"type": "addDirectories", "directories": [os.getcwd()], "destination": "session"},
                            {"type": "setMode", "mode": "acceptEdits", "destination": "session"},
                        ]}})
                    withdrawn, stopped = command.startswith("withdrawn"), False
                    while not withdrawn:
                        reply = json.loads(sys.stdin.readline())
                        if reply.get("type") == "control_response" and reply["response"].get("request_id") == request_id:
                            break
                        if reply.get("type") == "control_request" and (reply.get("request") or {}).get("subtype") == "interrupt":
                            note_control(reply)
                            emit({"type": "control_response", "response": {"subtype": "success", "request_id": reply.get("request_id")}})
                            stopped = True
                            break
                    if withdrawn or stopped:
                        emit({"type": "control_cancel_request", "request_id": request_id})
                    if stopped:
                        emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_id, "is_error": True,
                              "content": "The user doesn't want to proceed with this tool use. The tool use was rejected."}]}, "session_id": session_id})
                        emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "session_id": session_id,
                              "queued_turn_count": 0, "num_turns": 1, "total_cost_usd": 0.01})
                        interrupted = True
                        break
                    decision = {} if withdrawn else reply["response"]["response"]
                    if withdrawn:
                        outcome = f"withdrawn {command}"
                    else:
                        outcome = (f"ran {command}" if decision.get("behavior") == "allow"
                                   else f"refused {command}: {decision.get('message')}")
                    for update in decision.get("updatedPermissions") or []:
                        rules = [f"{r['toolName']}({r['ruleContent']})" for r in update.get("rules", [])]
                        local_settings.parent.mkdir(parents=True, exist_ok=True)
                        local_settings.write_text(json.dumps({"permissions": {"allow": allowed + rules}}))
                        outcome += f", remembered {', '.join(rules)}"
                emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_id, "content": outcome}]}, "session_id": session_id})
                text += f"\n[{outcome}]"
            if interrupted:
                continue
            for index, name in enumerate(re.findall(r"EDIT:(\S+)", text)):
                assistant([{"type": "tool_use", "id": f"toolu_e{index}", "name": "Edit",
                            "input": {"file_path": name, "old_string": "a", "new_string": "b"}}])
            for relative, content in re.findall(r"WRITE:(\S+?)=(\S+)", text):
                target = Path(os.getcwd()) / relative
                if prompt_uuid in checkpoints and str(target) not in checkpoints[prompt_uuid]:
                    checkpoints[prompt_uuid][str(target)] = target.read_text(encoding="utf-8") if target.exists() else None
                    save_checkpoints(transcript, checkpoints)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
                assistant([{"type": "tool_use", "id": f"toolu_{uuid.uuid4().hex[:8]}", "name": "Write", "input": {"file_path": str(target), "content": content}}])
            if "fail" in text:
                emit(
                    {
                        "type": "result",
                        "subtype": "error_during_execution",
                        "is_error": True,
                        "result": "模拟失败：模型拒绝了请求",
                        "session_id": session_id,
                        "queued_turn_count": 0,
                        "num_turns": 1,
                    }
                )
                return 1
            if text.startswith("/review"):
                emit({"type": "system", "subtype": "task_started", "task_id": "rv1", "description": "/code-review",
                      "subagent_type": "general-purpose", "task_type": "local_agent", "is_backgrounded": False,
                      "spawn_depth": 1, "session_id": session_id})
                if "sleep" in text:
                    time.sleep(float(re.search(r"sleep\s*([\d.]+)", text).group(1)) if re.search(r"sleep\s*([\d.]+)", text) else 2.0)
                said = "审查结果：收到「" + text + "」\n\n- [P1] 循环少算一项 — lib.py:4"
                emit({"type": "system", "subtype": "task_notification", "task_id": "rv1", "status": "completed",
                      "summary": "/code-review", "session_id": session_id})
                output_uuid = str(uuid.uuid4())
                record.write(json.dumps({"type": "system", "subtype": "local_command", "entrypoint": entrypoint, "cwd": os.getcwd(),
                                         "sessionId": session_id, "content": f"<local-command-stdout>{said}</local-command-stdout>",
                                         "isMeta": False, "uuid": output_uuid, "parentUuid": chain_tip}) + "\n")
                chain_tip = output_uuid
                emit({"type": "assistant", "message": {"model": "<synthetic>", "role": "assistant", "content": [{"type": "text", "text": said}],
                      "stop_reason": "end_turn", "usage": {"input_tokens": 0, "output_tokens": 0}}, "session_id": session_id,
                      "parent_tool_use_id": None, "uuid": str(uuid.uuid4())})
                emit({"type": "result", "subtype": "success", "is_error": False, "result": said, "session_id": session_id,
                      "queued_turn_count": 0, "num_turns": 0, "total_cost_usd": 0.04, "usage": {"input_tokens": 0, "output_tokens": 0}})
                continue
            if said_alone is not None:
                shape = os.environ.get("FAKE_CLAUDE_LOCAL", "")
                ran = text.split(None, 1)[0].lstrip("/")
                refused = ran in NEEDS_TERMINAL
                output_uuid = str(uuid.uuid4())
                output = {"type": "system", "subtype": "local_command", "content": f"<local-command-stdout>{said_alone}</local-command-stdout>",
                          "isMeta": False, "uuid": output_uuid}
                record.write(json.dumps({**output, "entrypoint": entrypoint, "cwd": os.getcwd(), "sessionId": session_id,
                                         "parentUuid": chain_tip}) + "\n")
                record.flush()
                chain_tip = output_uuid
                ledger = transcript.with_suffix(".cost")
                running_cost = float(ledger.read_text()) if ledger.exists() else 0.0
                if os.environ.get("FAKE_CLAUDE_LOCAL_COST"):
                    running_cost = float(os.environ["FAKE_CLAUDE_LOCAL_COST"])
                if shape in ("event", "bare"):
                    emit({**output, "session_id": session_id})
                elif said_alone:
                    emit({"type": "assistant", "message": {"model": "<synthetic>", "role": "assistant", "content": [{"type": "text", "text": said_alone}],
                          "stop_reason": "end_turn", "usage": {"input_tokens": 0, "output_tokens": 0}}, "session_id": session_id,
                          "parent_tool_use_id": None, "uuid": str(uuid.uuid4()), "local_command_source": output["content"],
                          **({} if refused else {"local_command_run": {"command": ran, "args": text.split(None, 1)[1] if " " in text.strip() else ""}})})
                if shape != "bare":
                    emit({"type": "result", "subtype": "success", "is_error": False, "result": "" if shape == "event" else said_alone,
                          "session_id": session_id, "queued_turn_count": 0, "num_turns": 0, "duration_api_ms": 0, "total_cost_usd": running_cost,
                          "usage": {"input_tokens": 0, "output_tokens": 0}, "modelUsage": {model: {"contextWindow": 200000}},
                          **({} if refused else {"local_command": ran})})
                continue
            if "hang" in text:
                time.sleep(60)
            if text.startswith("保温 tick") and os.environ.get("FAKE_CLAUDE_TICK_SECONDS"):
                time.sleep(float(os.environ["FAKE_CLAUDE_TICK_SECONDS"]))
            if "sleep" in text and "BASH:" not in text:
                assistant([{"type": "text", "text": "开始处理，需要一点时间。"}])
                time.sleep(float(re.search(r"sleep\s*([\d.]+)", text).group(1)) if re.search(r"sleep\s*([\d.]+)", text) else 2.0)
            if "tool" in text:
                assistant([{"type": "text", "text": "先看一下文件。"}, {"type": "tool_use", "id": "toolu_1", "name": "Read", "input": {"file_path": os.path.join(os.getcwd(), "README.md")}}])
                emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "ok"}]}, "session_id": session_id})
                assistant([{"type": "tool_use", "id": "toolu_2", "name": "Bash", "input": {"command": "ls", "description": "列出目录"}}])
                emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_2", "content": "ok"}]}, "session_id": session_id})
            if "write many images" in text:
                shots = Path(os.getcwd()) / "shots"
                shots.mkdir(exist_ok=True)
                names = [f"shots/p{i:02d}.png" for i in range(1, 13)] + ["shots/huge.png"]
                for index, name in enumerate(names):
                    target = Path(os.getcwd()) / name
                    if name.endswith("huge.png"):
                        with target.open("wb") as handle:
                            handle.truncate(31 * 1024 * 1024)
                    else:
                        target.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes([index]))
                    assistant([{"type": "tool_use", "id": f"toolu_m{index}", "name": "Write", "input": {"file_path": name, "content": "..."}}])
                    emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"toolu_m{index}", "content": "ok"}]}, "session_id": session_id})
            elif "write zip" in text:
                out = Path(os.getcwd()) / "out" / "pack.zip"
                out.parent.mkdir(exist_ok=True)
                out.write_bytes(b"PK\x05\x06" + bytes(18))
                assistant([{"type": "tool_use", "id": "toolu_z", "name": "Write", "input": {"file_path": "out/pack.zip", "content": "..."}}])
                emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_z", "content": "ok"}]}, "session_id": session_id})
            elif "write image" in text:
                out = Path(os.getcwd()) / "out" / "plot.png"
                out.parent.mkdir(exist_ok=True)
                out.write_bytes(b"\x89PNG\r\n\x1a\n")
                assistant([{"type": "tool_use", "id": "toolu_w", "name": "Write", "input": {"file_path": "out/plot.png", "content": "..."}}])
                emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_w", "content": "ok"}]}, "session_id": session_id})
            elif "write quietly" in text:
                out = Path(os.getcwd()) / "out"
                out.mkdir(exist_ok=True)
                for name in ("a.png", "b.png"):
                    (out / name).write_bytes(b"\x89PNG\r\n\x1a\n")
            if "progress link" in text:
                out = Path(os.getcwd()) / "out"
                out.mkdir(exist_ok=True)
                (out / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\n")
                assistant([{"type": "text", "text": f"修好了：![截图]({out / 'shot.png'})，旧的见 [说明](notes.txt)。"},
                           {"type": "tool_use", "id": "toolu_p", "name": "Bash", "input": {"command": "ls", "description": "列出目录"}}])
                emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_p", "content": "ok"}]}, "session_id": session_id})
            if "ask twice" in text:
                for number, line in enumerate(("❓ 打开 https://example.com/login 登录，好了回我一句", "❓ 选 A 还是 B？"), 1):
                    assistant([{"type": "text", "text": f"第 {number} 步。\n\n{line}"},
                               {"type": "tool_use", "id": f"toolu_q{number}", "name": "Bash", "input": {"command": "true"}}])
                    emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"toolu_q{number}", "content": "ok"}]}, "session_id": session_id})
            if "agent-usage it" in text:
                assistant([{"type": "tool_use", "id": "toolu_g1", "name": "Bash", "input": {"command": "agent-usage"}}])
                asked = subprocess.run(["agent-usage"], capture_output=True, text=True)
                emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_g1", "content": (asked.stdout + asked.stderr).strip() or f"exit {asked.returncode}"}]}, "session_id": session_id})
            if "agent-send it" in text:
                out = Path(os.getcwd()) / "out"
                out.mkdir(exist_ok=True)
                (out / "clip.png").write_bytes(b"\x89PNG\r\n\x1a\nclip")
                assistant([{"type": "tool_use", "id": "toolu_s1", "name": "Write", "input": {"file_path": "out/clip.png", "content": "..."}}])
                emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_s1", "content": "ok"}]}, "session_id": session_id})
                done = subprocess.run(["agent-send", "out/clip.png", "--note", "第一张"], capture_output=True, text=True)
                assistant([{"type": "tool_use", "id": "toolu_s2", "name": "Bash", "input": {"command": "agent-send out/clip.png"}}])
                emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_s2", "content": (done.stdout + done.stderr).strip() or f"exit {done.returncode}"}]}, "session_id": session_id})
            work_said: list[str] = []
            for number, (which, asked) in enumerate(re.findall(r"(ZCBWORK|AGENTBOARD)\[(.*?)\]", text, re.DOTALL), 1):
                argv = ["agent-work" if which == "ZCBWORK" else "agent-board", *shlex.split(asked)]
                assistant([{"type": "tool_use", "id": f"toolu_w{number}", "name": "Bash", "input": {"command": shlex.join(argv)}}])
                done = subprocess.run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL)
                work_said.append(f"exit {done.returncode}: " + (done.stdout + done.stderr).strip())
                emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"toolu_w{number}", "content": work_said[-1]}]}, "session_id": session_id})
            for number, command in enumerate(re.findall(r"BASHRUN\[(.*?)\]", text, re.DOTALL), 1):
                assistant([{"type": "tool_use", "id": f"toolu_r{number}", "name": "Bash", "input": {"command": command}}])
                emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"toolu_r{number}", "content": "ok"}]}, "session_id": session_id})
            if "update mid-turn" in text:
                assistant([{"type": "thinking", "thinking": "先跑一遍测试，看哪几个失败。", "signature": "c2ln"}])
                assistant([{"type": "tool_use", "id": "toolu_u1", "name": "Bash", "input": {"command": "true"}}])
                emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_u1", "content": "ok"}]}, "session_id": session_id})
            if "say mid-turn" in text:
                spoken = ("答：" if "marked" in text else "") + "在跑测试，还要两分钟。\n\n跑完再看日志。\n❓ 要不要顺便清缓存？"
                assistant([{"type": "tool_use", "id": "toolu_y1", "name": "Bash", "input": {"command": "agent-say <<'EOF'\n" + spoken + "\nEOF"}}])
                done = subprocess.run(["agent-say"], input=spoken, capture_output=True, text=True)
                emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_y1", "content": (done.stdout + done.stderr).strip() or f"exit {done.returncode}"}]}, "session_id": session_id})
            told = re.search(r"ZCBTELL\[(.*?)\]\[(.*?)\]", text, re.DOTALL)
            tell_said = None
            if told:
                argv = ["agent-tell", "--list"] if told.group(1) == "--list" else ["agent-tell", told.group(1), told.group(2)]
                done = subprocess.run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL)
                tell_said = (done.stdout + done.stderr).strip() or f"exit {done.returncode}"
                assistant([{"type": "tool_use", "id": "toolu_t1", "name": "Bash", "input": {"command": " ".join(argv)}}])
                emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_t1", "content": tell_said}]}, "session_id": session_id})
            for number, spoken in enumerate(re.findall(r"ZCBSAY\[(.*?)\]", text, re.DOTALL), 1):
                assistant([{"type": "tool_use", "id": f"toolu_z{number}", "name": "Bash", "input": {"command": "agent-say <<'EOF'\n" + spoken + "\nEOF"}}])
                done = subprocess.run(["agent-say"], input=spoken, capture_output=True, text=True)
                work_said.append(f"agent-say exit {done.returncode}: " + (done.stdout + done.stderr).strip())
                emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"toolu_z{number}", "content": work_said[-1]}]}, "session_id": session_id})
            if "answer mid-turn" in text:
                assistant([{"type": "text", "text": "在跑测试，还要两分钟。\n\n跑完再看日志。\n❓ 要不要顺便清缓存？"},
                           {"type": "tool_use", "id": "toolu_m1", "name": "Bash", "input": {"command": "true"}}])
                emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_m1", "content": "ok"}]}, "session_id": session_id})
            if "midcompact" in text:
                variant = text.split("midcompact", 1)[1].split()[0] if text.split("midcompact", 1)[1].split() else "snake"
                snake = {"trigger": "auto", "pre_tokens": 180000, "post_tokens": 12000}
                camel = {"trigger": "auto", "preTokens": 180000, "postTokens": 12000}
                metas = {"snake": {"compact_metadata": snake}, "camel": {"compactMetadata": camel},
                         "both": {"compact_metadata": snake, "compactMetadata": camel},
                         "clash": {"compact_metadata": snake, "compactMetadata": {"trigger": "manual", "preTokens": 170000, "postTokens": 12000}},
                         "twice": {"compact_metadata": snake}, "child": {"compact_metadata": snake}}
                assistant([{"type": "tool_use", "id": "toolu_c1", "name": "Bash", "input": {"command": "true", "description": "压缩前的一步"}}])
                emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_c1", "content": "ok"}]}, "session_id": session_id})
                boundary = {"type": "system", "subtype": "compact_boundary", "session_id": session_id, "uuid": "cb-0001",
                            "parent_tool_use_id": "toolu_agent" if variant == "child" else None, **metas.get(variant, metas["snake"])}
                emit(boundary)
                if variant == "twice":
                    emit(boundary)
                    emit({**boundary, "uuid": "cb-0002", "compact_metadata": {"trigger": "auto", "pre_tokens": 190000, "post_tokens": 15000}})
            if "todo" in text:
                assistant([{"type": "tool_use", "id": "toolu_3", "name": "TodoWrite", "input": {"todos": [{"content": "第一步", "status": "completed"}, {"content": "第二步", "status": "in_progress"}, {"content": "第三步", "status": "pending"}]}}])
                emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_3", "content": "Todos have been modified"}]}, "session_id": session_id})
            if "BASH:" in text:
                command = text.split("BASH:", 1)[1].strip()
                announce = "STARTED" in text.split("BASH:", 1)[0]

                def announced() -> None:
                    if announce:
                        emit({"type": "system", "subtype": "task_started", "task_id": "bb1", "tool_use_id": "toolu_b",
                              "task_type": "local_bash", "is_backgrounded": False, "description": command, "session_id": session_id})

                parent = "toolu_agent" if "SUBAGENT" in text else None
                assistant_event = {"type": "assistant", "message": {"model": model, "role": "assistant", "content": [
                    {"type": "tool_use", "id": "toolu_b", "name": "Bash", "input": {"command": command}}]},
                    "parent_tool_use_id": parent, "session_id": session_id}
                emit(assistant_event)
                outcome, queued, reason = "ran", [], ""
                if hook is not None:
                    emit({"type": "control_request", "request_id": "hk1", "request": {
                        "subtype": "hook_callback", "callback_id": hook[0], "tool_use_id": "toolu_b",
                        "input": {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command},
                                  **({"agent_id": "a1"} if parent else {})}}})
                    while True:
                        reply = json.loads(sys.stdin.readline())
                        if reply.get("type") == "control_response":
                            answer = (reply.get("response") or {}).get("response") or {}
                            decided = (answer.get("hookSpecificOutput") or {})
                            if decided.get("permissionDecision") == "deny":
                                outcome, reason = "denied", decided.get("permissionDecisionReason", "")
                            elif isinstance(decided.get("updatedInput"), dict):
                                announced()
                                announce = False
                                ran = subprocess.run(["bash", "-c", decided["updatedInput"]["command"]],
                                                     capture_output=True, text=True, timeout=60)
                                outcome, reason = f"updated rc={ran.returncode}", (ran.stdout + ran.stderr).strip()
                            break
                        if reply.get("type") == "control_request":
                            note_control(reply)
                        if reply.get("type") == "user":
                            queued.append("".join(part.get("text", "") for part in reply["message"]["content"]))
                            emit({"type": "user", "isReplay": True, "message": reply["message"], "session_id": session_id, "uuid": str(uuid.uuid4())})
                announced()
                emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_b", "content": reason or "ok"}]}, "parent_tool_use_id": parent, "session_id": session_id})
                text = f"{text} → bash {outcome}; queued {queued}; reason {reason}; hook timeout {hook[1] if hook else None}"
            emit({"type": "rate_limit_event", "rate_limit_info": RATE_LIMIT, "session_id": session_id})
            if "swallow" in text and not os.path.exists(swallow_flag):
                open(swallow_flag, "w").close()
                emit({"type": "system", "subtype": "task_notification", "task_id": "b1", "status": "stopped", "session_id": session_id})
                record.write(json.dumps({"type": "user", "entrypoint": entrypoint, "cwd": os.getcwd(), "sessionId": session_id, "message": {"role": "user", "content": text}}) + "\n")
                emit({"type": "result", "subtype": "success", "is_error": False, "result": "", "session_id": session_id, "num_turns": 0, "total_cost_usd": 0.0})
                continue
            if text.startswith("MOVED"):
                variant = text.split()[1] if len(text.split()) > 1 else ""
                task = "bx1"
                child = None
                if variant in ("alive", "silent", "mute"):
                    child = subprocess.Popen(["sleep", os.environ.get("FAKE_CLAUDE_BG_SECONDS", "2.5")], start_new_session=True)

                def task_event(subtype: str, **fields) -> None:
                    emit({"type": "system", "subtype": subtype, "task_id": task, "session_id": session_id, "uuid": str(uuid.uuid4()), **fields})

                def task_ends(status: str) -> None:
                    task_event("task_updated", patch={"status": status, "end_time": 1})
                    task_event("task_notification", status=status if status != "killed" else "stopped",
                               tool_use_id="toolu_mv", output_file="/tmp/bx1.output", summary="sleep 30 && echo done")
                    emit({"type": "system", "subtype": "background_tasks_changed", "tasks": [], "session_id": session_id, "uuid": str(uuid.uuid4())})

                assistant([{"type": "tool_use", "id": "toolu_mv", "name": "Bash", "input": {"command": "sleep 30 && echo done", "timeout": 1000}}])
                if variant == "mute":
                    task_event("task_started", task_type="local_bash", is_backgrounded=True, tool_use_id="toolu_mv", description="sleep 30 && echo done")
                    sys.stdin.read()
                    break
                if variant != "unknown":
                    task_event("task_started", task_type="local_bash", is_backgrounded=False, tool_use_id="toolu_mv", description="sleep 30 && echo done")
                if variant == "other":
                    task_event("task_updated", patch={"description": "sleep 30"})
                    assistant([{"type": "text", "text": "命令跑完了。"}], stop_reason="end_turn")
                else:
                    emit({"type": "system", "subtype": "background_tasks_changed", "session_id": session_id, "uuid": str(uuid.uuid4()),
                          "tasks": [{"task_id": task, "task_type": "local_bash", "description": "sleep 30 && echo done", "run_id": "r1"}]})
                    task_event("task_updated", patch={"is_backgrounded": True})
                    emit({"type": "user", "session_id": session_id, "message": {"role": "user", "content": [{
                        "type": "tool_result", "tool_use_id": "toolu_mv",
                        "content": f"Command did not complete within its 1s timeout and was moved to the background (ID: {task})."}]}})
                    if variant == "early":
                        task_ends("completed")
                        assistant([{"type": "text", "text": "命令跑完了。"}], stop_reason="end_turn")
                    else:
                        assistant([{"type": "text", "text": "命令转到后台了，跑完再报。"}], stop_reason="end_turn")
                said = "命令跑完了。" if variant in ("early", "other") else "命令转到后台了，跑完再报。"
                emit({"type": "result", "subtype": "success", "is_error": False, "result": said, "session_id": session_id,
                      "queued_turn_count": 0, "num_turns": 2, "total_cost_usd": 0.01, "usage": {"input_tokens": 100, "output_tokens": 20}})
                if variant in ("early", "other"):
                    continue
                if variant == "alive":
                    ended_by_host = False
                    while child.poll() is None and not ended_by_host:
                        ended_by_host = bool(select.select([sys.stdin], [], [], 0.1)[0]) and not sys.stdin.readline()
                    if ended_by_host:
                        child.kill()
                        task_ends("killed")
                        break
                else:
                    wait = None if variant in ("never", "silent") else 0.5
                    if select.select([sys.stdin], [], [], wait)[0] and not sys.stdin.readline():
                        task_ends("killed")
                        break
                task_ends("completed")
                emit({"type": "user", "isReplay": True, "session_id": session_id, "uuid": str(uuid.uuid4()), "origin": {"kind": "task-notification"},
                      "message": {"role": "user", "content": [{"type": "text", "text": f"<task-notification>{task} completed</task-notification>"}]}})
                assistant([{"type": "text", "text": "后台命令完成：done"}], stop_reason="end_turn")
                emit({"type": "result", "subtype": "success", "is_error": False, "result": "后台命令完成：done", "session_id": session_id,
                      "queued_turn_count": 0, "num_turns": 1, "total_cost_usd": 0.02, "origin": {"kind": "task-notification"},
                      "usage": {"input_tokens": 50, "output_tokens": 10}})
                continue
            if "workflow" in text:
                emit({"type": "system", "subtype": "task_started", "task_id": "wf1", "task_type": "local_workflow", "is_backgrounded": True, "session_id": session_id})
                assistant([{"type": "text", "text": "已启动工作流。"}], stop_reason="end_turn")
                emit({"type": "result", "subtype": "success", "is_error": False, "result": "已启动工作流。", "session_id": session_id, "queued_turn_count": 0, "num_turns": 1, "total_cost_usd": 0.01})
                time.sleep(0.2)
                emit({"type": "system", "subtype": "task_notification", "task_id": "wf1", "status": "completed", "summary": "workflow", "session_id": session_id})
                done = f"工作流完成：{text}"
                assistant([{"type": "text", "text": done}], stop_reason="end_turn")
                record.write(json.dumps({"type": "assistant", "entrypoint": entrypoint, "cwd": os.getcwd(), "sessionId": session_id, "message": {"model": model, "content": [{"type": "text", "text": done}], "stop_reason": "end_turn"}}) + "\n")
                emit({"type": "result", "subtype": "success", "is_error": False, "result": done, "session_id": session_id, "queued_turn_count": 0, "num_turns": 2, "total_cost_usd": 0.02})
                continue
            if "two agents" in text or "late notice" in text:
                def empty_notice(cost: float) -> None:
                    emit({"type": "system", "subtype": "init", "session_id": session_id, "model": model,
                          "cwd": os.getcwd(), "permissionMode": arg_value("--permission-mode") or "default", "uuid": str(uuid.uuid4())})
                    emit({"type": "result", "subtype": "success", "is_error": False, "result": "", "session_id": session_id,
                          "queued_turn_count": 0, "num_turns": 0, "duration_api_ms": 0, "total_cost_usd": cost,
                          "usage": {"input_tokens": 0, "output_tokens": 0},
                          "origin": {"kind": "task-notification", "producer": "session-task"}})

                def hand_back(task: str, said: str, cost: float) -> None:
                    emit({"type": "system", "subtype": "task_notification", "task_id": task, "status": "completed", "handback": "send", "session_id": session_id})
                    emit({"type": "user", "isReplay": True, "isSynthetic": True, "origin": {"kind": "peer", "handback": True}, "session_id": session_id,
                          "uuid": str(uuid.uuid4()), "message": {"role": "user", "content": f"[Subagent hand-back] {task}"}})
                    assistant([{"type": "text", "text": said}], stop_reason="end_turn")
                    emit({"type": "result", "subtype": "success", "is_error": False, "result": said, "session_id": session_id, "queued_turn_count": 0,
                          "num_turns": 1, "origin": {"kind": "peer", "handback": True}, "total_cost_usd": cost,
                          "usage": {"input_tokens": 10, "output_tokens": 5}})

                tasks_started = ("ag1", "ag2") if "two agents" in text else ("ag1",)
                for task in tasks_started:
                    emit({"type": "system", "subtype": "task_started", "task_id": task, "task_type": "local_agent", "is_backgrounded": True, "session_id": session_id})
                assistant([{"type": "text", "text": "已派出子 agent。"}], stop_reason="end_turn")
                emit({"type": "result", "subtype": "success", "is_error": False, "result": "已派出子 agent。", "session_id": session_id, "queued_turn_count": 0,
                      "num_turns": 3, "total_cost_usd": 0.01, "usage": {"input_tokens": 100, "output_tokens": 20}})
                time.sleep(0.2)
                if "two agents" in text:
                    hand_back("ag2", "乙组查完了。", 0.02)
                    empty_notice(0.02)
                    time.sleep(0.5)
                    hand_back("ag1", "甲组也查完了。", 0.03)
                else:
                    emit({"type": "system", "subtype": "task_notification", "task_id": "ag1", "status": "completed", "session_id": session_id})
                    empty_notice(0.01)
                continue
            compacting = text.split(None, 1)[:1] == ["/compact"]
            if compacting and os.environ.get("FAKE_CLAUDE_COMPACT_FAIL"):
                emit({"type": "system", "subtype": "status", "status": "compacting", "session_id": session_id})
                emit({"type": "system", "subtype": "status", "status": None, "compact_result": "failed", "compact_error": "Error during compaction: 429 rate_limit_error", "session_id": session_id})
                emit({"type": "result", "subtype": "success", "is_error": False, "result": "", "session_id": session_id, "queued_turn_count": 0, "num_turns": 0, "total_cost_usd": 0.0})
                continue
            if compacting:
                asked = text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else ""
                record.write(json.dumps({"type": "system", "subtype": "compact_boundary", "content": "Conversation compacted", "isMeta": False, "entrypoint": entrypoint, "cwd": os.getcwd(), "sessionId": session_id, "compactMetadata": {"trigger": "manual", "preTokens": 5000}}) + "\n")
                record.write(json.dumps({"type": "user", "isCompactSummary": True, "isVisibleInTranscriptOnly": True, "entrypoint": entrypoint, "cwd": os.getcwd(), "sessionId": session_id, "message": {"role": "user", "content": "This session is being continued from a previous conversation. Summary..."
                                         + (f" (as instructed: {asked})" if asked else "")}}) + "\n")
                meta = {"none": {"compact_metadata": {"pre_tokens": 5000}},
                        "clash": {"compact_metadata": {"trigger": "manual", "pre_tokens": 5000}, "compactMetadata": {"trigger": "auto", "preTokens": 5000}},
                        }.get(os.environ.get("FAKE_CLAUDE_COMPACT_META", ""), {"compact_metadata": {"trigger": "manual", "pre_tokens": 5000}})
                emit({"type": "system", "subtype": "compact_boundary", "session_id": session_id, "uuid": str(uuid.uuid4()), **meta})
                emit({"type": "result", "subtype": "success", "is_error": False, "result": "", "session_id": session_id, "queued_turn_count": 0, "num_turns": 0, "total_cost_usd": 0.015, "modelUsage": {model: {"contextWindow": 200000}}})
                continue
            final = f"完成：{text}" if "long" not in text else "x" * 25000
            for said in work_said:
                final += f"\n[agent-work: {said}]"
            if tell_said is not None:
                final += f"\n[agent-tell: {tell_said}]"
            if "ponder" in text:
                for tokens in (0, 50, 200, 350):
                    emit({"type": "system", "subtype": "thinking_tokens", "estimated_tokens": tokens, "estimated_tokens_delta": 150,
                          "session_id": session_id, "uuid": str(uuid.uuid4())})
                emit({"type": "system", "subtype": "thinking_tokens", "estimated_tokens": 999, "estimated_tokens_delta": 999,
                      "parent_tool_use_id": "toolu_agent", "session_id": session_id, "uuid": str(uuid.uuid4())})
            if arg_value("--autocompact"):
                final += f"\n[autocompact {arg_value('--autocompact')}]"
            assistant([{"type": "thinking", "thinking": "", "signature": "c2ln"}])
            assistant([{"type": "text", "text": final}], stop_reason="end_turn")
            answer_uuid = str(uuid.uuid4())
            answered += 1
            record.write(json.dumps({"type": "assistant", "entrypoint": entrypoint, "cwd": os.getcwd(), "effort": "xhigh", "message": {"model": model, "content": [{"type": "text", "text": final}], "stop_reason": "end_turn", "usage": {"input_tokens": 100 * answered, "output_tokens": 20}}, "sessionId": session_id, "uuid": answer_uuid, "parentUuid": chain_tip}) + "\n")
            chain_tip = answer_uuid
            if "subagent" in text:
                assistant([{"type": "text", "text": "交给子代理查。"}, {"type": "tool_use", "id": "toolu_a", "name": "Agent", "input": {"prompt": "查一下", "subagent_type": "Explore"}}])
                emit({"type": "user", "parent_tool_use_id": "toolu_a", "message": {"role": "user", "content": [{"type": "text", "text": "查一下"}]}, "session_id": session_id})
                emit({"type": "assistant", "parent_tool_use_id": "toolu_a", "message": {"id": "msg_sub1", "model": "claude-haiku-4-5", "role": "assistant",
                      "content": [{"type": "text", "text": "子代理：全部通过。"}, {"type": "tool_use", "id": "toolu_a1", "name": "Bash", "input": {"command": "ls", "description": "子代理列目录"}}],
                      "usage": {"input_tokens": 170000, "output_tokens": 30, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 170000,
                                **({"cache_creation": {"ephemeral_5m_input_tokens": 170000, "ephemeral_1h_input_tokens": 0}}
                                   if os.environ.get("FAKE_CLAUDE_SUBAGENT_5M") else {})}}, "session_id": session_id, "uuid": str(uuid.uuid4())})
                emit({"type": "user", "parent_tool_use_id": "toolu_a", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_a1", "content": "ok"}]}, "session_id": session_id})
                emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_a", "content": "子代理：全部通过。"}]}, "session_id": session_id})
            if "fallback" in text:
                emit({"type": "system", "subtype": "model_refusal_fallback", "original_model": model, "fallback_model": "claude-opus-5-5",
                      "scope": "session", "direction": "retry", "level": "warning", "content": "已切换到 Opus 继续", "session_id": session_id, "uuid": str(uuid.uuid4())})
                model = "claude-opus-5-5"
                assistant([{"type": "text", "text": "由 Opus 接手回答。"}], stop_reason="end_turn")
            usage_by_model = {model: {"inputTokens": 1000, "outputTokens": 20, "contextWindow": 200000}}
            if "subagent" in text:
                usage_by_model["claude-haiku-4-5"] = {"inputTokens": 170000, "outputTokens": 30, "contextWindow": 200000}
            ledger = transcript.with_suffix(".cost")
            prior = float(ledger.read_text()) if ledger.exists() else 0.0
            total = float(os.environ["FAKE_CLAUDE_COST_TOTAL"]) if os.environ.get("FAKE_CLAUDE_COST_TOTAL") else round(prior + 0.01, 6)
            ledger.write_text(str(total))
            record.write(json.dumps({"type": "cost-state", "sessionId": session_id, "totalCostUSD": total}) + "\n")
            emit(
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "result": final,
                    "session_id": session_id,
                    "queued_turn_count": 0,
                    "num_turns": 1,
                    "duration_ms": 10,
                    "total_cost_usd": total,
                    "stop_reason": "end_turn",
                    "usage": {"input_tokens": 1000, "output_tokens": 20},
                    "modelUsage": usage_by_model,
                }
            )
    from fakes import hold_pipes
    hold_pipes()
    return 0


if __name__ == "__main__":
    try:
        status = main()
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise SystemExit(status)
