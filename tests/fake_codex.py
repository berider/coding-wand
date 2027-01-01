#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

HOME = Path(os.environ["FAKE_CODEX_HOME"])
CREDITS_FILE = HOME / "reset-credits.json"


def credits_state() -> dict:
    try:
        return json.loads(CREDITS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"count": 3, "primary": 0, "secondary": 100, "keys": []}


def save_credits(state: dict) -> None:
    CREDITS_FILE.parent.mkdir(parents=True, exist_ok=True)
    CREDITS_FILE.write_text(json.dumps(state), encoding="utf-8")
OUT_LOCK = threading.Lock()
EFFORTS: dict[str, str] = {}


def effort_of(thread_id: str) -> str:
    return EFFORTS.get(thread_id, "medium")


def model_of(thread_id: str) -> str:
    model = "gpt-5.6-sol"
    try:
        for _holder, entry in history(thread_id):
            if entry.get("type") == "fake_model":
                model = entry["payload"]["model"]
    except (OSError, ValueError, KeyError):
        pass
    return model


def emit(message: dict) -> None:
    with OUT_LOCK:
        sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def notify(method: str, params: dict) -> None:
    emit({"method": method, "params": params, "emittedAtMs": int(time.time() * 1000)})


def rollout_path(thread_id: str) -> Path:
    matches = list((HOME / "sessions").rglob(f"rollout-*-{thread_id}.jsonl")) if (HOME / "sessions").is_dir() else []
    if matches:
        return matches[0]
    folder = HOME / "sessions" / "2026" / "09" / "07"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"rollout-2026-09-07T00-00-00-{thread_id}.jsonl"


EPHEMERAL: set[str] = set()


def own_records(thread_id: str) -> list[dict]:
    path = rollout_path(thread_id)
    entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
    for index, entry in enumerate(entries):
        entry.setdefault("ordinal", entries[index - 1]["ordinal"] + 1 if index else 0)
    return entries


def record(thread_id: str, kind: str, payload: dict, first: int = 0) -> None:
    if thread_id in EPHEMERAL:
        return
    own = own_records(thread_id)
    ordinal = own[-1]["ordinal"] + 1 if own else first
    with rollout_path(thread_id).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"timestamp": "2026-09-07T00:00:00.000Z", "ordinal": ordinal, "type": kind,
                                 "payload": payload}, ensure_ascii=False) + "\n")


def history(thread_id: str, before: int | None = None) -> list[tuple[str, dict]]:
    own = own_records(thread_id)
    inherited: list[tuple[str, dict]] = []
    base = own[0]["payload"].get("history_base") if own and own[0].get("type") == "session_meta" else None
    if base and base.get("thread_id") != thread_id:
        inherited = [(holder, entry) for holder, entry in history(base["thread_id"], base["end_ordinal_exclusive"])
                     if entry.get("type") != "session_meta"]
    return [(holder, entry) for holder, entry in inherited + [(thread_id, entry) for entry in own]
            if before is None or entry["ordinal"] < before]


def thread_meta(thread_id: str, cwd: str, name: str | None) -> dict:
    return {
        "id": thread_id, "sessionId": thread_id, "preview": "", "cwd": cwd, "name": name,
        "model": model_of(thread_id), "reasoningEffort": effort_of(thread_id), "modelProvider": "openai", "source": "appServer",
        "status": {"type": "notLoaded"}, "turns": [], "path": str(rollout_path(thread_id)),
        "createdAt": 1788700000, "updatedAt": int(time.time()), "cliVersion": "fake", "ephemeral": False,
        "parentThreadId": None, "forkedFromId": None, "projectId": None, "historyMode": "legacy",
    }


class Fake:
    def __init__(self) -> None:
        self.threads: dict[str, dict] = {}
        self.names: dict[str, str] = {}
        self.active: dict[str, dict] = {}
        self.server_requests = 0
        self.replies: dict[int, dict] = {}

    def handle(self, message: dict) -> None:
        method = message.get("method")
        req_id = message.get("id")
        params = message.get("params") or {}
        if method == "initialize":
            emit({"id": req_id, "result": {"userAgent": "fake/0.153.4", "codexHome": str(HOME)}})
            notify("configWarning", {"summary": "Codex could not find bubblewrap on PATH.", "details": None})
        elif method == "initialized":
            return
        elif method in {"thread/start", "thread/resume"}:
            cwd = params.get("cwd") or os.getcwd()
            if method == "thread/resume":
                thread_id = params["threadId"]
                if not rollout_path(thread_id).exists():
                    emit({"id": req_id, "error": {"code": -32600, "message": f"thread not found: {thread_id}"}})
                    return
            else:
                thread_id = str(uuid.uuid4())
                record(thread_id, "session_meta", {"id": thread_id, "session_id": thread_id, "cwd": cwd, "originator": "coding_wand", "source": "appServer"})
            self.threads[thread_id] = {"cwd": cwd}
            meta = thread_meta(thread_id, cwd, self.names.get(thread_id))
            if method == "thread/resume" and not params.get("excludeTurns"):
                meta["turns"] = [{"id": "old-turn", "items": [{"type": "userMessage", "content": "HISTORY-ECHO"}]}]
            record(thread_id, "event_msg", {"type": "thread_settings_applied", "thread_id": thread_id, "thread_settings": {"model": params.get("model") or "gpt-5.6-sol", "reasoning_effort": effort_of(thread_id)}})
            emit({"id": req_id, "result": {"thread": meta, "model": params.get("model") or model_of(thread_id), "reasoningEffort": effort_of(thread_id), "cwd": cwd, "approvalPolicy": params.get("approvalPolicy"), "sandbox": params.get("sandbox"), "modelProvider": "openai"}})
            notify("thread/started", {"thread": thread_meta(thread_id, cwd, self.names.get(thread_id))})
        elif method == "thread/fork" and not params.get("ephemeral"):
            source = params["threadId"]
            if not rollout_path(source).exists():
                emit({"id": req_id, "error": {"code": -32600, "message": f"thread not found: {source}"}})
                return
            records = history(source)
            starts = {entry["payload"].get("turn_id"): (holder, entry["ordinal"]) for holder, entry in records
                      if entry.get("type") == "event_msg" and entry["payload"].get("type") == "task_started"}
            if params.get("beforeTurnId") and params["beforeTurnId"] not in starts:
                emit({"id": req_id, "error": {"code": -32600, "message":
                      f"thread/fork: turn {params['beforeTurnId']} does not have a persisted start boundary"}})
                return
            new_id = str(uuid.uuid4())
            cwd = params.get("cwd") or self.threads.get(source, {}).get("cwd") or os.getcwd()
            if params.get("beforeTurnId"):
                holder, cut = starts[params["beforeTurnId"]]
            else:
                holder, cut = source, records[-1][1]["ordinal"] + 1
            end_byte = 0
            lines = rollout_path(holder).read_text(encoding="utf-8").splitlines(keepends=True)
            for line, entry in zip(lines, own_records(holder)):
                if entry["ordinal"] >= cut:
                    break
                end_byte += len(line.encode("utf-8"))
            meta = dict(own_records(source)[0]["payload"])
            meta.update({"id": new_id, "session_id": new_id, "forked_from_id": source, "forked_from_ordinal_exclusive": cut,
                         "history_mode": "paginated",
                         "history_base": {"thread_id": holder, "end_ordinal_exclusive": cut, "end_byte_offset": end_byte}})
            record(new_id, "session_meta", meta, first=cut)
            record(new_id, "event_msg", {"type": "thread_settings_applied", "thread_id": new_id,
                                         "thread_settings": {"model": model_of(new_id), "reasoning_effort": effort_of(source)}})
            self.threads[new_id] = {"cwd": cwd}
            emit({"id": req_id, "result": {"thread": thread_meta(new_id, cwd, self.names.get(source)), "model": "gpt-5.6-sol", "reasoningEffort": "medium", "cwd": cwd}})
            notify("thread/started", {"thread": thread_meta(new_id, cwd, self.names.get(source))})
        elif method == "thread/fork" and params.get("ephemeral"):
            new_id = str(uuid.uuid4())
            EPHEMERAL.add(new_id)
            self.threads[new_id] = {"cwd": params.get("cwd") or os.getcwd(), "ephemeral": True, "sandbox": params.get("sandbox")}
            emit({"id": req_id, "result": {"thread": thread_meta(new_id, self.threads[new_id]["cwd"], None), "model": "gpt-5.6-sol", "reasoningEffort": "medium"}})
        elif method == "thread/name/set":
            self.names[params["threadId"]] = params["name"]
            with (HOME / "session_index.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"id": params["threadId"], "thread_name": params["name"], "updated_at": "2026-09-07T00:00:00Z"}, ensure_ascii=False) + "\n")
            emit({"id": req_id, "result": {}})
            notify("thread/name/updated", {"threadId": params["threadId"], "threadName": params["name"]})
        elif method == "thread/list":
            data = [thread_meta(t, info["cwd"], self.names.get(t)) for t, info in self.threads.items()]
            emit({"id": req_id, "result": {"data": data[: params.get("limit") or 10], "nextCursor": None}})
        elif method == "thread/read":
            thread_id = params["threadId"]
            emit({"id": req_id, "result": {"thread": thread_meta(thread_id, self.threads.get(thread_id, {}).get("cwd", "/"), self.names.get(thread_id))}})
        elif method == "model/list":
            emit({"id": req_id, "result": {"data": [
                {"id": "gpt-5.6-sol", "model": "gpt-5.6-sol", "displayName": "GPT-5.6-Sol", "isDefault": True,
                 "description": "default", "hidden": False, "defaultReasoningEffort": "medium",
                 "supportedReasoningEfforts": [{"reasoningEffort": e, "description": e}
                                               for e in ("low", "medium", "high", "xhigh", "max", "ultra")]},
                {"id": "gpt-5.6-luna", "model": "gpt-5.6-luna", "displayName": "GPT-5.6-Luna", "isDefault": False,
                 "description": "Fast and affordable", "hidden": False, "defaultReasoningEffort": "medium",
                 "supportedReasoningEfforts": [{"reasoningEffort": e, "description": e}
                                               for e in ("low", "medium", "high", "xhigh", "max")]},
                {"id": "gpt-5.5", "model": "gpt-5.5", "displayName": "GPT-5.5", "isDefault": False,
                 "description": "older", "hidden": False, "defaultReasoningEffort": "xhigh",
                 "supportedReasoningEfforts": [{"reasoningEffort": e, "description": e}
                                               for e in ("low", "medium", "high", "xhigh")]},
            ], "nextCursor": None}})
        elif method == "account/rateLimits/read":
            state = credits_state()
            emit({"id": req_id, "result": {
                "rateLimits": {
                    "limitId": "codex",
                    "primary": {"usedPercent": state["primary"], "windowDurationMins": 300, "resetsAt": int(time.time()) + 4 * 3600},
                    "secondary": {"usedPercent": state["secondary"], "windowDurationMins": 10080, "resetsAt": int(time.time()) + 5 * 86400},
                    "credits": {"hasCredits": False, "unlimited": False, "balance": None},
                    "spendControlReached": False, "planType": "team", "rateLimitReachedType": None,
                },
                "rateLimitResetCredits": {
                    "availableCount": state["count"],
                    "credits": [
                        {"id": f"credit-{i}", "resetType": "codexRateLimits", "status": "available",
                         "expiresAt": int(time.time()) + (7 + i) * 86400,
                         "title": "Full reset (Weekly + 5 hr)"}
                        for i in range(state["count"])
                    ],
                },
            }})
        elif method == "account/rateLimitResetCredit/consume":
            state = credits_state()
            key = params.get("idempotencyKey")
            if key in state["keys"]:
                outcome = "alreadyRedeemed"
            elif state["primary"] < 100 and state["secondary"] < 100:
                outcome = "nothingToReset"
            elif state["count"] <= 0:
                outcome = "noCredit"
            else:
                state.update(count=state["count"] - 1, primary=0, secondary=0)
                state["keys"].append(key)
                outcome = "reset"
            save_credits(state)
            emit({"id": req_id, "result": {"outcome": outcome}})
        elif method == "thread/compact/start":
            thread_id = params["threadId"]
            emit({"id": req_id, "result": {}})
            record(thread_id, "compacted", {"message": "", "replacement_history": []})
            record(thread_id, "event_msg", {"type": "context_compacted"})
            notify("item/started", {"threadId": thread_id, "turnId": "compact", "item": {"type": "contextCompaction", "id": "c1"}, "startedAtMs": 0})
            notify("item/completed", {"threadId": thread_id, "turnId": "compact", "item": {"type": "contextCompaction", "id": "c1"}, "completedAtMs": 0})
            notify("thread/compacted", {"threadId": thread_id, "turnId": "compact"})
        elif method == "thread/settings/update":
            thread_id = params["threadId"]
            if isinstance(params.get("model"), str):
                record(thread_id, "fake_model", {"model": params["model"]})
            emit({"id": req_id, "result": {}})
            notify("thread/settings/updated", {"threadId": thread_id, "threadSettings": {
                "model": model_of(thread_id), "reasoningEffort": effort_of(thread_id)}})
        elif method == "turn/start":
            thread_id = params["threadId"]
            turn_id = str(uuid.uuid4())
            if isinstance(params.get("model"), str):
                record(thread_id, "fake_model", {"model": params["model"]})
            text = "".join(part.get("text", "") for part in params.get("input", []) if part.get("type") == "text")
            text += "".join(f" [看图 {Path(part['path']).name}]" for part in params.get("input", []) if part.get("type") == "localImage")
            if isinstance(params.get("effort"), str):
                EFFORTS[thread_id] = params["effort"]
                notify("thread/settings/updated", {"threadId": thread_id, "threadSettings": {
                    "model": params.get("model") or "gpt-5.6-sol", "effort": params["effort"]}})
            self.active[thread_id] = {"turn": turn_id, "steers": [], "interrupted": False}
            emit({"id": req_id, "result": {"turn": {"id": turn_id, "status": "inProgress", "items": [], "error": None}}})
            threading.Thread(target=self.run_turn, args=(thread_id, turn_id, text), daemon=True).start()
        elif method == "review/start":
            thread_id, target = params["threadId"], params.get("target") or {}
            if "rpcfail" in json.dumps(target):
                emit({"id": req_id, "error": {"code": -32600, "message": "模拟拒绝：审查目标无效"}})
                return
            review_id, inner_id = str(uuid.uuid4()), str(uuid.uuid4())
            self.active[thread_id] = {"turn": inner_id, "review": review_id, "steers": [], "interrupted": False}
            with (HOME / "reviews.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"threadId": thread_id, "target": target, "delivery": params.get("delivery")},
                                        ensure_ascii=False) + "\n")
            emit({"id": req_id, "result": {"turn": {"id": review_id, "status": "inProgress", "error": None, "items": [
                {"type": "userMessage", "id": review_id, "content": [{"type": "text", "text": "current changes"}]}]},
                "reviewThreadId": thread_id}})
            threading.Thread(target=self.run_review, args=(thread_id, review_id, inner_id, target), daemon=True).start()
        elif method == "turn/steer":
            thread_id = params["threadId"]
            state = self.active.get(thread_id)
            if not state or state["turn"] != params.get("expectedTurnId"):
                emit({"id": req_id, "error": {"code": -32600, "message": "no matching turn"}})
                return
            text = "".join(part.get("text", "") for part in params.get("input", []) if part.get("type") == "text")
            text += "".join(f" [看图 {Path(part['path']).name}]" for part in params.get("input", []) if part.get("type") == "localImage")
            state["steers"].append(text)
            emit({"id": req_id, "result": {"turnId": state["turn"]}})
        elif method == "turn/interrupt":
            state = self.active.get(params["threadId"])
            if state and state.get("review") and params.get("turnId") != state["turn"]:
                emit({"id": req_id, "error": {"code": -32600, "message":
                      f"turn/interrupt: expected active turn id {params.get('turnId')} but found {state['turn']}"}})
                return
            if state:
                state["interrupted"] = True
            emit({"id": req_id, "result": {}})
        elif method is None and req_id is not None:
            self.replies[req_id] = message
        elif req_id is not None:
            emit({"id": req_id, "error": {"code": -32601, "message": f"unknown method {method}"}})

    def run_review(self, thread_id: str, review_id: str, inner_id: str, target: dict) -> None:
        state = self.active[thread_id]
        words = json.dumps(target, ensure_ascii=False)
        label = {"uncommittedChanges": "current changes", "baseBranch": f"changes against '{target.get('branch')}'",
                 "commit": f"commit {str(target.get('sha'))[:7]}"}.get(target.get("type"), target.get("instructions"))
        prompt = "Review the current code changes (staged, unstaged, and untracked files) and provide prioritized findings."

        def item(method: str, body: dict) -> None:
            notify(method, {"threadId": thread_id, "turnId": review_id, "item": body})

        item("item/started", {"type": "enteredReviewMode", "id": "e1", "review": label})
        item("item/completed", {"type": "enteredReviewMode", "id": "e1", "review": label})
        notify("turn/started", {"threadId": thread_id, "turn": {"id": inner_id, "rootTurnId": review_id, "status": "inProgress",
                                                                "items": [], "error": None}})
        item("item/started", {"type": "userMessage", "id": "u0", "content": [{"type": "text", "text": prompt}]})
        record(thread_id, "event_msg", {"type": "task_started", "turn_id": inner_id, "root_turn_id": review_id,
                                        "model_context_window": 258400})
        record(thread_id, "event_msg", {"type": "user_message", "message": prompt, "client_id": str(uuid.uuid4())})
        item("item/started", {"type": "commandExecution", "id": "c1", "command": "/bin/bash -lc 'git diff HEAD'"})
        item("item/completed", {"type": "commandExecution", "id": "c1", "command": "/bin/bash -lc 'git diff HEAD'", "exitCode": 0})
        item("item/started", {"type": "agentMessage", "id": "hidden", "text": "", "phase": "final_answer"})
        if "sleep" in words:
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and not state["interrupted"]:
                time.sleep(0.05)
        if state["interrupted"]:
            item("item/completed", {"type": "exitedReviewMode", "id": "x1", "review": "Reviewer failed to output a response."})
            item("item/completed", {"type": "agentMessage", "id": "m1", "phase": None,
                                    "text": "Review was interrupted. Please re-run /review and wait for it to complete."})
            notify("turn/completed", {"threadId": thread_id, "turn": {"id": review_id, "rootTurnId": review_id,
                                                                      "status": "interrupted", "items": [], "error": None}})
            record(thread_id, "event_msg", {"type": "turn_aborted", "turn_id": review_id})
            self.active.pop(thread_id, None)
            return
        text = f"审查了 {label}，发现一处问题。\n\nReview comment:\n\n- [P1] 循环少算一项 — /work/lib.py:4-4\n  上界不该减一。"
        if "oddshape" in words:
            item("item/completed", {"type": "exitedReviewMode", "id": "x1", "review": {"findings": []}})
        elif "emptyreview" in words:
            item("item/completed", {"type": "exitedReviewMode", "id": "x1", "review": ""})
        elif "noexit" not in words:
            item("item/started", {"type": "exitedReviewMode", "id": "x1", "review": text})
            item("item/completed", {"type": "exitedReviewMode", "id": "x1", "review": text})
        if not any(word in words for word in ("noexit", "oddshape", "emptyreview")):
            item("item/completed", {"type": "agentMessage", "id": "m1", "text": text, "phase": None})
        record(thread_id, "event_msg", {"type": "agent_message", "message": text, "phase": None})
        record(thread_id, "event_msg", {"type": "task_complete", "turn_id": review_id, "last_agent_message": text})
        notify("turn/completed", {"threadId": thread_id, "turn": {"id": review_id, "rootTurnId": review_id,
                                                                  "status": "completed", "items": [], "error": None}})
        self.active.pop(thread_id, None)

    def run_turn(self, thread_id: str, turn_id: str, text: str) -> None:
        cwd = self.threads.get(thread_id, {}).get("cwd", os.getcwd())
        state = self.active[thread_id]
        record(thread_id, "event_msg", {"type": "task_started", "turn_id": turn_id, "model_context_window": 258400})
        record(thread_id, "event_msg", {"type": "user_message", "message": text, "client_id": str(uuid.uuid4())})
        turns_on_file = sum(1 for _holder, entry in history(thread_id)
                            if entry.get("type") == "event_msg" and entry["payload"].get("type") == "token_count") + 1
        record(thread_id, "event_msg", {"type": "token_count", "info": {
            "last_token_usage": {"total_tokens": 100 * turns_on_file}, "model_context_window": 258400}})
        notify("turn/started", {"threadId": thread_id, "turn": {"id": turn_id, "status": "inProgress", "items": [], "error": None}})
        notify("item/started", {"threadId": thread_id, "turnId": turn_id, "startedAtMs": 0,
                                "item": {"type": "userMessage", "id": "u0", "content": [{"type": "text", "text": text}]}})
        ended = re.search(r"endstatus=(\w+)", text)
        if ended:
            finished = {"id": turn_id, "status": ended.group(1), "items": [], "error": None}
            if ended.group(1) == "none":
                del finished["status"]
            notify("turn/completed", {"threadId": thread_id, "turn": finished})
            record(thread_id, "event_msg", {"type": "task_complete", "turn_id": turn_id, "last_agent_message": None})
            return
        if "fail" in re.sub(r"stopstatus=\w+", "", text):
            notify("turn/completed", {"threadId": thread_id, "turn": {"id": turn_id, "status": "failed", "items": [], "error": {"message": "模拟失败：配额用尽", "codexErrorInfo": {"usageLimitReached": {}}}}})
            record(thread_id, "event_msg", {"type": "task_complete", "turn_id": turn_id, "last_agent_message": None})
            return
        if "flaky" in text:
            for attempt in (2, 3):
                notify("error", {"threadId": thread_id, "turnId": turn_id, "willRetry": True,
                                 "error": {"message": f"Reconnecting... {attempt}/5", "codexErrorInfo": "responseStreamDisconnected"}})
        if "plan" in text:
            notify("turn/plan/updated", {"threadId": thread_id, "turnId": turn_id, "explanation": None, "plan": [{"step": "读代码", "status": "completed"}, {"step": "改代码", "status": "inProgress"}, {"step": "跑测试", "status": "pending"}]})
        if "tool" in text:
            notify("item/completed", {"threadId": thread_id, "turnId": turn_id, "completedAtMs": 0, "item": {"type": "agentMessage", "id": "m0", "text": "先看看目录。", "phase": "commentary"}})
            notify("item/started", {"threadId": thread_id, "turnId": turn_id, "startedAtMs": 0, "item": {"type": "commandExecution", "id": "c1", "command": ["ls", "-la"], "cwd": cwd}})
            notify("item/completed", {"threadId": thread_id, "turnId": turn_id, "completedAtMs": 0, "item": {"type": "commandExecution", "id": "c1", "command": ["ls", "-la"], "cwd": cwd, "exitCode": 0}})
            Path(cwd, "notes.txt").write_text("x")
            notify("item/completed", {"threadId": thread_id, "turnId": turn_id, "completedAtMs": 0, "item": {"type": "fileChange", "id": "f1", "status": "completed", "changes": [{"path": "notes.txt", "kind": {"type": "add"}}]}})
        if "subagent" in text:
            child, child_turn = str(uuid.uuid4()), str(uuid.uuid4())
            notify("item/started", {"threadId": thread_id, "turnId": turn_id, "startedAtMs": 0, "item": {"type": "subAgentActivity", "id": "s1", "agents": [child]}})
            notify("turn/started", {"threadId": child, "turn": {"id": child_turn, "status": "inProgress", "items": [], "error": None}})
            notify("item/completed", {"threadId": child, "turnId": child_turn, "completedAtMs": 0, "item": {"type": "fileChange", "id": "cf1", "status": "completed", "changes": [{"path": "child.txt", "kind": {"type": "add"}}]}})
            notify("thread/tokenUsage/updated", {"threadId": child, "turnId": child_turn, "tokenUsage": {"last": {"totalTokens": 99, "inputTokens": 90, "cachedInputTokens": 0, "cacheWriteInputTokens": 0, "outputTokens": 9, "reasoningOutputTokens": 0}, "total": {"totalTokens": 99, "inputTokens": 90, "cachedInputTokens": 0, "cacheWriteInputTokens": 0, "outputTokens": 9, "reasoningOutputTokens": 0}, "modelContextWindow": 258400}})
            notify("item/completed", {"threadId": child, "turnId": child_turn, "completedAtMs": 0, "item": {"type": "agentMessage", "id": "cm1", "text": "子任务摘要：测试全过。", "phase": "final_answer"}})
            notify("turn/completed", {"threadId": child, "turn": {"id": child_turn, "status": "completed", "items": [], "error": None}})
            notify("item/completed", {"threadId": thread_id, "turnId": turn_id, "completedAtMs": 0, "item": {"type": "subAgentActivity", "id": "s1", "agents": [child]}})
            time.sleep(0.2)
        if "midcompact" in text:
            for _ in range(2):
                notify("item/started", {"threadId": thread_id, "turnId": turn_id, "startedAtMs": 0, "item": {"type": "contextCompaction", "id": "ac1"}})
            notify("item/completed", {"threadId": thread_id, "turnId": turn_id, "completedAtMs": 0, "item": {"type": "contextCompaction", "id": "ac1"}})
            notify("item/started", {"threadId": str(uuid.uuid4()), "turnId": "other", "startedAtMs": 0, "item": {"type": "contextCompaction", "id": "ac9"}})
        if "askme" in text:
            asked = {"type": "agentMessage", "id": "call_q1", "text": "用哪种风格？\n- 简洁\n- 详细", "phase": "final_answer",
                     "memoryCitation": None, "delivery": "async", "questions": [{"title": "用哪种风格？", "options": ["简洁", "详细"]}]}
            notify("item/started", {"threadId": thread_id, "turnId": turn_id, "startedAtMs": 0, "item": asked})
            notify("item/completed", {"threadId": thread_id, "turnId": turn_id, "completedAtMs": 0, "item": asked})
        asked_kind = re.search(r"userinput(\w*)", text)
        if asked_kind:
            kind = asked_kind.group(1)
            questions = [{"id": "colour", "header": "Colour", "question": "Which colour should the button be?", "isOther": True,
                          "isSecret": kind == "secret", "options": [{"label": "Red", "description": "warm"}, {"label": "Blue", "description": "calm"}]}]
            if kind == "2":
                questions.append({"id": "size", "header": "Size", "question": "Which size?", "isOther": False, "isSecret": False,
                                  "options": [{"label": "Small", "description": "compact"}, {"label": "Large", "description": "roomy"}]})
            request_id = self.server_requests
            self.server_requests += 1
            emit({"id": request_id, "method": "item/tool/requestUserInput", "params": {
                "threadId": str(uuid.uuid4()) if kind == "other" else thread_id, "turnId": turn_id, "itemId": "exec-1",
                "questions": questions, "isBlocking": True, "autoResolutionMs": None}})
            while request_id not in self.replies and not state["interrupted"]:
                time.sleep(0.05)
            reply = self.replies.get(request_id)
            if reply is None:
                notify("serverRequest/resolved", {"threadId": thread_id, "requestId": request_id})
                state["notes"] = "\n[question cleared]"
            else:
                notify("serverRequest/resolved", {"threadId": thread_id, "requestId": request_id})
                given = reply.get("result") if "result" in reply else {"answers": {}}
                state["notes"] = "\n[answers " + json.dumps(given, ensure_ascii=False, sort_keys=True) + "]"
        if "reply then work" in text:
            notify("item/completed", {"threadId": thread_id, "turnId": turn_id, "completedAtMs": 0, "item": {"type": "agentMessage", "id": "r1", "text": "刚才在跑测试，跑到一半了。", "phase": "final_answer"}})
            notify("item/started", {"threadId": thread_id, "turnId": turn_id, "startedAtMs": 0, "item": {"type": "commandExecution", "id": "c9", "command": ["true"], "cwd": cwd}})
            notify("item/completed", {"threadId": thread_id, "turnId": turn_id, "completedAtMs": 0, "item": {"type": "commandExecution", "id": "c9", "command": ["true"], "cwd": cwd, "exitCode": 0}})
        if "tellmarked" in text:
            told = {"type": "agentMessage", "id": "call_t2", "text": "测试跑到一半。\n❓ 要不要先提交？", "phase": "final_answer",
                    "memoryCitation": None, "delivery": "async", "questions": []}
            notify("item/started", {"threadId": thread_id, "turnId": turn_id, "startedAtMs": 0, "item": told})
            notify("item/completed", {"threadId": thread_id, "turnId": turn_id, "completedAtMs": 0, "item": told})
        if "tellme" in text:
            told = {"type": "agentMessage", "id": "call_t1", "text": "正在跑全量测试，大约还要 3 分钟。", "phase": "final_answer",
                    "memoryCitation": None, "delivery": "async", "questions": []}
            notify("item/started", {"threadId": thread_id, "turnId": turn_id, "startedAtMs": 0, "item": told})
            notify("item/completed", {"threadId": thread_id, "turnId": turn_id, "completedAtMs": 0, "item": told})
        if "sleep" in text:
            match = re.search(r"sleep\s+(\d+(?:\.\d+)?)", text)
            deadline = time.monotonic() + (float(match.group(1)) if match else 2.0)
            while time.monotonic() < deadline and not state["interrupted"]:
                time.sleep(0.05)
        if "stuck" in text:
            match = re.search(r"stuck\s+(\d+(?:\.\d+)?)", text)
            time.sleep(float(match.group(1)) if match else 2.0)
        if state["interrupted"]:
            stopped = re.search(r"stopstatus=(\w+)", text)
            notify("turn/completed", {"threadId": thread_id, "turn": {"id": turn_id, "status": stopped.group(1) if stopped else "interrupted", "items": [], "error": None}})
            record(thread_id, "event_msg", {"type": "turn_aborted", "turn_id": turn_id})
            return
        if "steerwork" in text or "steersaid" in text:
            notify("item/completed", {"threadId": thread_id, "turnId": turn_id, "completedAtMs": 0, "item": {"type": "agentMessage", "id": "w0", "text": "先说一句。", "phase": "final_answer"}})
        for index, steer in enumerate(state["steers"], 1):
            notify("item/started", {"threadId": thread_id, "turnId": turn_id, "startedAtMs": 0,
                                    "item": {"type": "userMessage", "id": f"u{index}", "content": [{"type": "text", "text": steer}]}})
        if "steerask" in text and state["steers"]:
            asked = {"type": "agentMessage", "id": "call_q2", "text": "先确认一下：全跑还是只跑改过的？", "phase": "final_answer",
                     "memoryCitation": None, "delivery": "async", "questions": [{"title": "全跑还是只跑改过的？", "options": ["全跑", "只跑改过的"]}]}
            notify("item/started", {"threadId": thread_id, "turnId": turn_id, "startedAtMs": 0, "item": asked})
            notify("item/completed", {"threadId": thread_id, "turnId": turn_id, "completedAtMs": 0, "item": asked})
        if "steersay" in text and state["steers"]:
            import shlex
            import subprocess
            spoken = "答：" + state["steers"][-1].split("\n")[0]
            line = ["/bin/bash", "-lc", "agent-say " + shlex.quote(spoken)]
            if "chained" in text.split():
                line = ["/bin/bash", "-lc", "agent-say <<'EOF'\n" + spoken + "\nEOF\ntrue"]
            for word, phase in (("preface", "commentary"), ("prefacefinal", "final_answer")):
                if word in text.split():
                    notify("item/completed", {"threadId": thread_id, "turnId": turn_id, "completedAtMs": 0, "item": {
                        "type": "agentMessage", "id": "p7", "text": "我用 agent-say 回复用户。", "phase": phase}})
            notify("item/started", {"threadId": thread_id, "turnId": turn_id, "startedAtMs": 0, "item": {"type": "commandExecution", "id": "c7", "command": line, "cwd": cwd}})
            done = subprocess.run(["agent-say", spoken], capture_output=True, text=True)
            notify("item/completed", {"threadId": thread_id, "turnId": turn_id, "completedAtMs": 0, "item": {"type": "commandExecution", "id": "c7", "command": line, "cwd": cwd, "exitCode": done.returncode}})
            state["notes"] = state.get("notes", "") + f"\n[say {done.returncode}]"
        if "steerwork" in text and state["steers"]:
            mark = "回：" if "plain" in text else "答："
            for number, said in ((8, None), (9, mark + state["steers"][-1].split("\n")[0])):
                if said:
                    notify("item/completed", {"threadId": thread_id, "turnId": turn_id, "completedAtMs": 0, "item": {"type": "agentMessage", "id": f"w{number}", "text": said, "phase": "final_answer"}})
                notify("item/started", {"threadId": thread_id, "turnId": turn_id, "startedAtMs": 0, "item": {"type": "commandExecution", "id": f"c{number}", "command": ["true"], "cwd": cwd}})
                notify("item/completed", {"threadId": thread_id, "turnId": turn_id, "completedAtMs": 0, "item": {"type": "commandExecution", "id": f"c{number}", "command": ["true"], "cwd": cwd, "exitCode": 0}})
        for number, (verdict, line) in enumerate(re.findall(r"SHELLRUN\[(declined:)?(.*?)\]", text, re.DOTALL), 1):
            command = ["/bin/bash", "-lc", line]
            notify("item/started", {"threadId": thread_id, "turnId": turn_id, "startedAtMs": 0, "item": {
                "type": "commandExecution", "id": f"s{number}", "command": command, "cwd": cwd, "status": "inProgress"}})
            notify("item/completed", {"threadId": thread_id, "turnId": turn_id, "completedAtMs": 0, "item": {
                "type": "commandExecution", "id": f"s{number}", "command": command, "cwd": cwd,
                "status": "declined" if verdict else "completed", "exitCode": None if verdict else 0}})
        answer = f"完成：{text}" if "long" not in text else "y" * 25000
        limit = next((arg.split("=", 1)[1] for arg in sys.argv if arg.startswith("model_auto_compact_token_limit=")), None)
        if limit:
            answer += f"\n[autocompact {limit}]"
        if state["steers"]:
            answer += "\n\n补充：" + "；".join(state["steers"])
        answer += state.get("notes", "")
        notify("thread/tokenUsage/updated", {"threadId": thread_id, "turnId": turn_id, "tokenUsage": {"last": {"totalTokens": 14408, "inputTokens": 14000, "cachedInputTokens": 12160, "cacheWriteInputTokens": 0, "outputTokens": 408, "reasoningOutputTokens": 0}, "total": {"totalTokens": 14408, "inputTokens": 14000, "cachedInputTokens": 12160, "cacheWriteInputTokens": 0, "outputTokens": 408, "reasoningOutputTokens": 0}, "modelContextWindow": 258400}})
        notify("account/rateLimits/updated", {"rateLimits": {"limitId": "codex", "primary": {"usedPercent": 12, "windowDurationMins": 300, "resetsAt": 1788758317}, "secondary": {"usedPercent": 45, "windowDurationMins": 10080, "resetsAt": 1788751860}}})
        notify("item/completed", {"threadId": thread_id, "turnId": turn_id, "completedAtMs": 0, "item": {"type": "agentMessage", "id": "m1", "text": answer, "phase": "final_answer"}})
        record(thread_id, "event_msg", {"type": "agent_message", "message": answer, "phase": "final_answer"})
        record(thread_id, "event_msg", {"type": "task_complete", "turn_id": turn_id, "last_agent_message": answer})
        notify("turn/completed", {"threadId": thread_id, "turn": {"id": turn_id, "status": "completed", "items": [], "error": None}})
        self.active.pop(thread_id, None)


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
    if sys.argv[1:] == ["--version"]:
        print("codex-cli 0.999.0 (fake)")
        return 0
    if sys.argv[1:] == ["update"]:
        print("Codex CLI 0.999.0 installed successfully (fake)")
        return 0
    fake = Fake()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        fake.handle(message)
    from fakes import hold_pipes
    hold_pipes()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
