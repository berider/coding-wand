from __future__ import annotations

import argparse
import errno
import logging
from logging.handlers import RotatingFileHandler
import os
import tempfile
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .accounts import active_account, list_accounts, resolve as resolve_account
from . import config, diskspace, housekeeping, say_spool, send_spool, usage_spool
from . import work_spool
from . import console_link
from . import console_words
from . import tell_spool
from . import board_spool
from . import attachments as attachments_module
from .attachments import AttachmentFetcher
from .antigravity_runner import AntigravityRunner
from .claude_runner import CONSOLE_ENTRYPOINT, ENTRYPOINT, ClaudeRunner
from .codex_runner import CodexRunner
from .config import ConfigError, Settings, load_env_file
from .events import EventDecodeError, StreamMessageEvent, ServerEventDecoder
from .executor import (
    ExecutorActionHandler, REACTION_OUTCOME, REACTION_QUEUED, REACTION_RUNNING, TurnExecutor, interrupted_notice,
)
from .ingress import Ingress
from .ipv4_relay import Ipv4Relay
from .listener import Listener
from .native_sync import NativeSyncer
from .policy import AccessPolicy
from .pricing import load_pricing
from . import extra_mcp, keepalive, memory_watch
from .state import StateStore
from .transport_server import ServerTransport, build_client, build_fetcher, edit_limit_note
from .versions import check as check_cli_versions, format_notice, ide_bundled_binaries
from . import i18n
from .i18n import tr


RESTART_EXIT_STATUS = 75
LOCKED_EXIT_STATUS = 3
LOCK_NAME = "listen.lock"
LOCK_OFFSET = 4096
PARENT_POLL_SECONDS = 3.0
VERSION_TOPICS = {"zh": "CLI 版本变化", "en": "CLI version changes"}

log = logging.getLogger("coding_wand")


def default_env_file() -> Path:
    return config.own_directory(config._runtime_home() / ".config") / "config.env"


def load_settings(env_file: str | None) -> Settings:
    path = Path(env_file) if env_file else default_env_file()
    in_file, twice_there = config.new_names(load_env_file(path)) if path.is_file() else ({}, ())
    in_environment, twice_here = config.new_names(os.environ)
    return Settings.from_env({**in_file, **in_environment}, named_twice=twice_there + twice_here)


def require_ready(settings: Settings) -> None:
    issues = settings.deployment_issues()
    if issues:
        for issue in issues:
            print(f"blocked: {issue}", file=sys.stderr)
        raise SystemExit(2)


UNREACHABLE = ("UnrecoverableNetworkError", "ConnectionError")


def connect(settings: Settings) -> tuple[ServerTransport, frozenset[int], frozenset[int]]:
    client = build_client(settings.keyfile_path, builtin=getattr(settings, "builtin_client", False))
    transport = ServerTransport(client, fetch=build_fetcher(client))
    try:
        identity = transport.identity()
    except Exception as exc:
        if not any(cls.__name__ in UNREACHABLE for cls in type(exc).__mro__):
            raise
        site = transport.server_url or str(getattr(client, "base_url", "") or "?")
        print(tr("连不上 {site}：检查 keyfile 里的 site=", site=site), file=sys.stderr)
        from . import server_client
        if isinstance(exc, (server_client.UnrecoverableNetworkError, server_client.ConnectionError)) and str(exc):
            print(tr("原因：{reason}", reason=str(exc)), file=sys.stderr)
        raise SystemExit(1) from None
    if not identity.is_bot:
        raise SystemExit("The credentials in the keyfile don't belong to a bot account.")
    private = transport.private_stream_ids()
    from .server_client import Client as OwnClient
    log.info("the server is reached with %s", "the Bot's own client" if isinstance(client, OwnClient) else "the client package")
    log.info(
        "bot user %s (%s); private channels subscribed: %s",
        identity.user_id,
        identity.full_name,
        sorted(private),
    )
    return transport, frozenset({identity.user_id}), private


def cmd_check(settings: Settings) -> int:
    issues = settings.deployment_issues()
    if issues:
        for issue in issues:
            print(f"blocked: {issue}")
        for note in settings.directory_notes():
            print(f"note: {note}")
        return 2
    try:
        pricing = load_pricing(settings.prices_file)
    except ValueError as exc:
        print(f"blocked: {exc}")
        return 2
    print("configuration ready")
    print(f"allowed users: {sorted(settings.allowed_user_ids)}")
    print(f"allowed channels: {sorted(settings.allowed_stream_ids)}")
    print(f"max concurrent turns: {settings.max_concurrent_turns}")
    print(f"claude: {settings.claude_bin or 'not used'}")
    print(f"codex: {settings.codex_bin or 'not used'}")
    print(f"antigravity: {settings.antigravity_bin or 'not used'}")
    if pricing is None:
        print("prices: none (Claude's costs are the ones its CLI reports; Codex and Antigravity show none)")
    else:
        print(f"prices: {len(pricing.models)} entries from {pricing.source}, in {pricing.currency}")
    if settings.claude_bin_skipped:
        print(f"claude: found at {settings.claude_bin_skipped}, but there's no {settings.claude_home}, so it was never "
              "run or logged in here. The Bot does without it. To use it, run `claude` once as this user and log in "
              "(or set WAND_CLAUDE_BIN and WAND_CLAUDE_HOME)")
    if settings.codex_bin_skipped:
        print(f"codex: found at {settings.codex_bin_skipped}, but there's no {settings.codex_home}, so it was never "
              "run or logged in here. The Bot does without it. To use it, run `codex` once as this user and log in "
              "(or set WAND_CODEX_BIN and WAND_CODEX_HOME)")
    if settings.antigravity_bin_skipped:
        print(f"antigravity: agy found at {settings.antigravity_bin_skipped}, but there's no {settings.antigravity_home}, "
              "so it was never run or logged in here. The Bot does without it. To use it, run `agy` once as this user "
              "and log in")
    print(f"GEMINI_API_KEY: {'set' if settings.gemini_api_key else 'unset'}; "
          f"GOOGLE_GEMINI_BASE_URL: {'set' if settings.gemini_base_url else 'unset'}")
    for note in (*settings.directory_notes(), *settings.settings_notes(), *settings.platform_notes()):
        print(f"note: {note}")
    return 0


def cmd_probe(settings: Settings, seconds: int) -> int:
    require_ready(settings)
    transport, _, private = connect(settings)
    registration = transport.register_queue()
    decoder = ServerEventDecoder(registration.queue_id)
    print(
        f"queue {registration.queue_id} registered; longpoll {registration.longpoll_timeout}s; "
        f"limits message={registration.max_message_length} topic={registration.max_topic_length}"
    )
    if transport.edit_limit is not None:
        print(f"note: {edit_limit_note(transport.edit_limit)}")
    last_event_id = registration.last_event_id
    deadline = time.monotonic() + seconds
    try:
        while time.monotonic() < deadline:
            for event in transport.poll(registration.queue_id, last_event_id):
                last_event_id = max(last_event_id, int(event.get("id", -1)))
                kind = event.get("type")
                if kind == "heartbeat":
                    print(f"[{time.strftime('%H:%M:%S')}] heartbeat event {event.get('id')}")
                    continue
                try:
                    decoded = decoder.decode(event)
                except EventDecodeError as exc:
                    print(f"undecodable {kind}: {exc}")
                    continue
                if decoded is None:
                    print(f"skipped {kind} event {event.get('id')}")
                elif isinstance(decoded, StreamMessageEvent):
                    scope = decoded.policy_scope(
                        private_stream_ids=private, bot_user_ids=frozenset()
                    )
                    print(
                        f"message id={decoded.message_id} sender={decoded.sender_id} "
                        f"stream={decoded.stream_id} private={scope.is_private_stream} "
                        f"topic={decoded.topic!r} chars={len(decoded.content)}"
                    )
                else:
                    print(
                        f"update actor={decoded.actor_user_id} ids={decoded.message_ids} "
                        f"stream={decoded.original_stream_id}->{decoded.new_stream_id} "
                        f"topic={decoded.topic!r}"
                    )
    finally:
        transport.deregister(registration.queue_id)
        print("queue deregistered")
    return 0


def cmd_send_test(settings: Settings, stream_id: int, topic: str, text: str) -> int:
    require_ready(settings)
    if stream_id not in settings.allowed_stream_ids:
        raise SystemExit(f"Channel {stream_id} isn't in WAND_ALLOWED_STREAM_IDS.")
    transport, _, private = connect(settings)
    if stream_id not in private:
        raise SystemExit(f"Channel {stream_id} isn't a private channel that the Bot is subscribed to.")
    registration = transport.register_queue()
    try:
        message_id = transport.send(stream_id=stream_id, topic=topic, content=text)
        print(f"sent message {message_id}")
        time.sleep(2)
        transport.edit(
            message_id=message_id, content=tr('{text}\n\n（已编辑：{p2}）', text=text, p2=time.strftime('%H:%M:%S'))
        )
        print(f"edited message {message_id}")
    finally:
        transport.deregister(registration.queue_id)
    return 0


CAFFEINATE = "/usr/bin/caffeinate"


def keep_awake() -> subprocess.Popen[bytes] | None:
    if sys.platform != "darwin" or not os.path.exists(CAFFEINATE):
        return None
    try:
        return subprocess.Popen([CAFFEINATE, "-i", "-w", str(os.getpid())],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        log.warning("could not start %s, the Mac may sleep while idle: %s", CAFFEINATE, exc)
        return None


def note_edit_limit(transport: ServerTransport) -> None:
    try:
        limit = transport.read_edit_limit()
    except Exception as exc:
        log.info("could not read the organization's message edit limit: %s", exc)
        return
    if limit is not None:
        log.warning("%s", edit_limit_note(limit))


def hold_state_lock(state_dir: Path) -> Any | None:
    state_dir.mkdir(parents=True, exist_ok=True)
    handle = os.fdopen(os.open(state_dir / LOCK_NAME, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644), "r+b")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(LOCK_OFFSET)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in (errno.EAGAIN, errno.EACCES):
            handle.close()
            return None
        log.warning("could not lock %s (%s); starting without the one-Bot check", state_dir / LOCK_NAME, exc)
        return handle
    handle.seek(0)
    handle.truncate()
    handle.write(f"{os.getpid()}\n".encode("ascii"))
    handle.flush()
    return handle


def release_state_lock(handle: Any) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(LOCK_OFFSET)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    finally:
        handle.close()


def _kernel32() -> tuple[Any, Any]:
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    return kernel32, ctypes.get_last_error


def pid_alive(pid: int, *, windows: bool = os.name == "nt") -> bool:
    if windows:
        kernel32, last_error = _kernel32()
        handle = kernel32.OpenProcess(0x00100000 | 0x1000, False, pid)
        if not handle:
            return last_error() == 5
        try:
            return kernel32.WaitForSingleObject(handle, 0) == 0x102
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def launcher_setting() -> str | None:
    return os.environ.get("WAND_PARENT_PID") or os.environ.get("ZCB_PARENT_PID")


def launcher_pids(value: str | None, *, warn: bool = False) -> list[int]:
    pids: list[int] = []
    for part in (value or "").split(","):
        try:
            pid = int(part)
        except ValueError:
            pid = 0
        if pid > 0 and pid != os.getpid():
            if pid not in pids:
                pids.append(pid)
        elif warn and value:
            log.warning("WAND_PARENT_PID=%r: %r is not another process's id; not watched", value, part.strip())
    return pids


def watch_parent(stop: threading.Event, value: str | None, *, interval: float = PARENT_POLL_SECONDS) -> threading.Thread | None:
    pids = launcher_pids(value, warn=True)
    if not pids:
        return None
    log.info("watching the launcher (pid %s): the Bot ends when it is gone", ", ".join(map(str, pids)))

    def run() -> None:
        while not stop.is_set():
            gone = next((pid for pid in pids if not pid_alive(pid)), None)
            if gone is not None:
                log.warning("the launcher (pid %s) is gone; shutting down", gone)
                stop.set()
                return
            stop.wait(interval)

    thread = threading.Thread(target=run, daemon=True, name="parent-watch")
    thread.start()
    return thread


def _task_commands(bin_dir: Path) -> Path:
    work_spool.install(bin_dir)
    tell_spool.install(bin_dir)
    board_spool.install(bin_dir)
    usage_spool.install(bin_dir)
    say_spool.install(bin_dir)
    return send_spool.install(bin_dir).parent


def cmd_listen(settings: Settings, seconds: int | None) -> int:
    require_ready(settings)
    gone = next((pid for pid in launcher_pids(launcher_setting()) if not pid_alive(pid)), None)
    if gone is not None:
        log.warning("the launcher (pid %s) is gone; not starting", gone)
        return 0
    lock = hold_state_lock(settings.state_dir)
    if lock is None:
        try:
            holder = (settings.state_dir / LOCK_NAME).read_text(encoding="ascii").strip() or "unknown"
        except (OSError, ValueError):
            holder = "unknown"
        log.error("another Bot is running on the state directory %s (pid %s); not starting", settings.state_dir, holder)
        return LOCKED_EXIT_STATUS
    data_lock = None
    if os.path.realpath(settings.data_dir) != os.path.realpath(settings.state_dir):
        data_lock = hold_state_lock(settings.data_dir)
        if data_lock is None:
            try:
                holder = (settings.data_dir / LOCK_NAME).read_text(encoding="ascii").strip() or "unknown"
            except (OSError, ValueError):
                holder = "unknown"
            log.error("another Bot is running on the data directory %s (pid %s): give each instance a WAND_DATA_DIR "
                      "of its own; not starting", settings.data_dir, holder)
            release_state_lock(lock)
            return LOCKED_EXIT_STATUS
    try:
        return _listen(settings, seconds)
    finally:
        if data_lock is not None:
            release_state_lock(data_lock)
        release_state_lock(lock)


def _listen(settings: Settings, seconds: int | None) -> int:
    state = StateStore(settings.state_dir / "bot.sqlite3")
    state.initialize()
    interrupted = state.recover_running_turns()
    transport, bot_ids, private = connect(settings)
    for note in settings.settings_notes():
        log.warning("%s", note)
    listening = settings.allowed_stream_ids & private
    for stream_id in sorted(settings.allowed_stream_ids - listening):
        log.warning("allowed channel %s is not a private channel the Bot is subscribed to: not listened in. "
                    "Make it private and subscribe the Bot to it, then restart the Bot", stream_id)
    note_edit_limit(transport)
    settings.attachments_dir.mkdir(parents=True, exist_ok=True)
    extra_mcp_key = extra_mcp.key_file(settings.keyfile_path.parent)
    if extra_mcp_key is None:
        log.info("extra MCP server: none in this tree")
    else:
        log.info("extra MCP server: %s, %s (key file %s %s)", extra_mcp.server_name(),
                 "offered to every backend" if extra_mcp.offered(extra_mcp_key) else "not offered",
                 extra_mcp_key.name, "is there" if os.path.isfile(extra_mcp_key) else "is not there")
    try:
        pricing = load_pricing(settings.prices_file)
    except ValueError as exc:
        log.error("price table ignored: %s", exc)
        pricing = None
    if pricing is not None:
        keepalive.CURRENCY = pricing.currency
        log.info("prices: %d entries from %s (%s)", len(pricing.models), pricing.source, pricing.currency)
    else:
        log.info("prices: none; costs as the Claude CLI reports them")
    runner = None
    entrypoint = CONSOLE_ENTRYPOINT if settings.console_link else ENTRYPOINT
    if settings.claude_bin:
        runner = ClaudeRunner(
            claude_bin=settings.claude_bin,
            projects_dir=settings.claude_home / "projects",
            logs_dir=settings.data_dir / "turn-logs",
            allowed_dirs=(*(str(root) for root in settings.workspace_roots), str(settings.attachments_dir), tempfile.gettempdir()),
            allowed_tools=settings.claude_allowed_tools,
            permission_mode=settings.claude_permission_mode,
            setting_sources=settings.claude_setting_sources,
            account=lambda: resolve_account(settings.state_dir, settings.claude_accounts_dir),
            extra_mcp_key=extra_mcp_key,
            pricing=pricing,
            entrypoint=entrypoint,
        )
        log.info(
            "Claude accounts: %s (active %s)",
            ", ".join(list_accounts(settings.claude_accounts_dir)), active_account(settings.state_dir),
        )
    elif settings.claude_bin_skipped:
        log.warning("claude found at %s but %s does not exist (never run/logged in); claude disabled",
                    settings.claude_bin_skipped, settings.claude_home)
    else:
        log.warning("Claude Code CLI not found or not configured; claude sessions will be refused")
    codex_runner = None
    if settings.codex_bin:
        codex_runner = CodexRunner(
            codex_bin=settings.codex_bin,
            codex_home=settings.codex_home,
            logs_dir=settings.data_dir / "turn-logs",
            extra_mcp_key=extra_mcp_key,
            pricing=pricing,
            every_effort=settings.native_slash,
        )
    elif settings.codex_bin_skipped:
        log.warning("codex found at %s but %s does not exist (never run/logged in); codex disabled",
                    settings.codex_bin_skipped, settings.codex_home)
    else:
        log.warning("Codex CLI not found; codex sessions will be refused")
    antigravity_runner = None
    relay: Ipv4Relay | None = None
    if settings.antigravity_bin:
        proxy = settings.antigravity_proxy
        if settings.antigravity_ipv4_only:
            relay = Ipv4Relay()
            relay.start()
            proxy = relay.url
            log.info("Antigravity traffic leaves over IPv4 through %s", proxy)
        antigravity_runner = AntigravityRunner(
            agy_bin=settings.antigravity_bin,
            agy_home=settings.antigravity_home,
            logs_dir=settings.data_dir / "turn-logs",
            allowed_dirs=(str(settings.attachments_dir), tempfile.gettempdir()),
            extra_mcp_key=extra_mcp_key,
            pricing=pricing,
            hook_socket=settings.state_dir / "agy-hook.sock",
            proxy=proxy,
            base_env={**os.environ, **{key: value for key, value in (
                ("GEMINI_API_KEY", settings.gemini_api_key),
                ("GOOGLE_GEMINI_BASE_URL", settings.gemini_base_url),
            ) if value}},
        )
    elif settings.antigravity_bin_skipped:
        log.warning("agy found at %s but %s does not exist (never run/logged in); antigravity disabled",
                    settings.antigravity_bin_skipped, settings.antigravity_home)
    else:
        log.warning("Antigravity CLI not found; antigravity sessions will be refused")
    executor = TurnExecutor(
        settings=settings,
        state=state,
        transport=transport,
        runner=runner,
        attachments=AttachmentFetcher(state=state, transport=transport),
        codex_runner=codex_runner,
        antigravity_runner=antigravity_runner,
        send_root=settings.data_dir / "send",
        send_bin=_task_commands(settings.data_dir / "bin"),
    )
    for turn_id in interrupted:
        turn = state.get_turn(turn_id)
        session = state.get_session(turn["session_id"]) if turn else None
        if session is not None and turn["kind"] == "tick":
            executor.redraw_card(str(session["id"]), key=f"final:{turn_id}")
        elif session is not None:
            message_id = int(turn["source_message_id"])
            transport.react(message_id, REACTION_RUNNING, remove=True)
            transport.react(message_id, REACTION_OUTCOME["interrupted"])
            for added in state.turn_inputs_for(turn_id):
                transport.react(int(added["source_message_id"]), REACTION_QUEUED, remove=True)
            content = interrupted_notice(state, session, turn_id)
            executor.outbox.enqueue(
                idempotency_key=f"final:{turn_id}",
                operation="send_message",
                payload={
                    "stream_id": int(session["stream_id"]),
                    "topic": str(session["current_topic"]),
                    "content": content,
                },
            )
    if interrupted:
        log.warning("marked %d turn(s) interrupted from a previous run", len(interrupted))
    binaries = {"Claude Code": settings.claude_bin, "Codex": settings.codex_bin,
                "Antigravity": settings.antigravity_bin, **ide_bundled_binaries()}
    changes, versions = check_cli_versions(settings.state_dir, binaries)
    if changes:
        fingerprint = ",".join(f"{name}={version}" for name, version in sorted(versions.items()))
        notice_stream = settings.notice_stream_id
        version_topic = VERSION_TOPICS[settings.default_language]
        with i18n.use(state.topic_language(notice_stream, version_topic)):
            notice = format_notice(changes, versions)
        executor.outbox.enqueue(
            idempotency_key=f"cli-versions:{fingerprint}",
            operation="send_message",
            payload={
                "stream_id": notice_stream,
                "topic": version_topic,
                "content": notice,
            },
        )
    stop = threading.Event()
    restart_requested = threading.Event()

    def request_restart() -> None:
        restart_requested.set()
        stop.set()

    executor.request_restart = request_restart
    actions = ExecutorActionHandler(
        executor=executor, transport=transport, state=state, request_restart=request_restart
    )
    ingress = Ingress(
        settings=settings,
        state=state,
        policy=AccessPolicy(settings.allowed_user_ids, settings.allowed_stream_ids),
        private_stream_ids=private,
        bot_user_ids=bot_ids,
        resolve_model=actions.resolve_model,
        server_url=transport.server_url,
        available_backends=frozenset(executor.runners),
    )
    executor.tells.route = ingress.told
    if settings.owner_user_id is not None and settings.owner_user_id not in settings.allowed_user_ids:
        log.warning("WAND_OWNER_USER_ID=%s is not in WAND_ALLOWED_USER_IDS: this Bot has no owner, and what is the "
                    "owner's (agent-tell, /tell) is refused to everybody", settings.owner_user_id)
    if not executor.boards.look(private) and settings.board_stream_id is not None:
        log.log(logging.INFO if settings.console_link else logging.WARNING,
                "boards: channel %s is not a private channel the Bot is subscribed to; no boards for now", settings.board_stream_id)
    executor.workers.route = ingress.worker_message
    executor.workers.stop_route = ingress.worker_stop
    executor.workers.listening = listening
    ingress.worker_wait = executor.workers.waiting_line
    ingress.person_wrote = executor.person_wrote
    listener = Listener(
        transport=transport,
        state=state,
        ingress=ingress,
        stream_ids=listening,
        on_action=actions,
        from_start=settings.console_link,
    )
    syncer = NativeSyncer(
        state=state, transport=transport, projects_dir=settings.claude_home / "projects",
        codex_home=settings.codex_home, antigravity_home=settings.antigravity_home, own_entrypoint=entrypoint,
    )
    if seconds is not None:
        threading.Timer(seconds, stop.set).start()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, lambda *_: stop.set())
    watch_parent(stop, launcher_setting())
    awake = keep_awake()
    if awake is not None:
        log.info("idle sleep held off while the Bot runs (caffeinate pid %s)", awake.pid)
    executor.memory_cgroup = memory_watch.own_cgroup()
    if executor.memory_cgroup is not None:
        log.info("watching %s for OOM kills", executor.memory_cgroup[1])
    executor.start()
    syncer.start()
    link = console_link.start(settings, client=transport.api, state=state, runners=executor.runners,
                              catalog=actions._catalog, usage=getattr(actions, "usage_now", None), boards=executor.boards.ids)
    try:
        listener.run(stop=stop)
    except KeyboardInterrupt:
        pass
    finally:
        if link is not None:
            link.shutdown()
        syncer.shutdown()
        executor.shutdown()
        stopped = ((runner.stop_all() if runner is not None else 0)
                   + (codex_runner.stop_all() if codex_runner is not None else 0)
                   + (antigravity_runner.stop_all() if antigravity_runner is not None else 0))
        if stopped:
            log.warning("interrupted %d running turn(s) for shutdown", stopped)
        if not executor.wait_idle(timeout=15):
            log.warning("exiting while a turn is still running; it will be marked interrupted on restart")
        if relay is not None:
            relay.stop()
    if restart_requested.is_set():
        log.info("exiting with status %d so the service manager relaunches us (/restart)", RESTART_EXIT_STATUS)
        return RESTART_EXIT_STATUS
    return 0


def log_handlers(log_file: str | None, stderr: Any) -> list[logging.Handler]:
    console = logging.StreamHandler(stderr)
    handlers: list[logging.Handler] = [console]
    if log_file:
        Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        handlers.append(RotatingFileHandler(log_file, maxBytes=5_000_000, backupCount=3, encoding="utf-8"))
        try:
            terminal = bool(stderr.isatty())
        except (AttributeError, ValueError, OSError):
            terminal = False
        if not terminal:
            console.setLevel(logging.WARNING)
    return handlers


def main(argv: list[str] | None = None) -> int:
    if os.name == "nt":
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(prog="coding-wand")
    parser.add_argument("--env-file", help=f"the settings file, with KEY=VALUE lines (default {default_env_file()})")
    parser.add_argument("-v", "--verbose", action="store_true", help="log more, for debugging")
    parser.add_argument("--log-file", help="write the log to this file too (UTF-8, rotated at 5 MB); "
                        "the Windows task and the macOS LaunchAgent use it")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="check the configuration on this machine, without the network")
    probe = commands.add_parser("probe", help="connect and print the events as they come; changes nothing and sends nothing")
    probe.add_argument("--seconds", type=int, default=120,
                       help="stop after N seconds (it ends with the first event after that, "
                            "which can take up to about a minute: the server's heartbeat)")
    send = commands.add_parser("send-test", help="send one message to a channel and edit it once")
    send.add_argument("--stream-id", type=int, required=True)
    send.add_argument("--topic", required=True)
    send.add_argument("--text", default=None, help="default: a test sentence in WAND_DEFAULT_LANGUAGE")
    listen = commands.add_parser("listen", help="run the Bot")
    listen.add_argument("--seconds", type=int, default=None, help="stop after N seconds")
    args = parser.parse_args(argv)

    handlers = log_handlers(args.log_file, sys.stderr)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
    )
    try:
        settings = load_settings(args.env_file)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    i18n.set_default(settings.default_language)
    if getattr(settings, "console_link", False):
        i18n.set_rewrite(console_words.rewrite)
    attachments_module.MAX_UPLOAD_BYTES = settings.max_upload_mb * 1024 * 1024
    attachments_module.MAX_DOWNLOAD_BYTES = attachments_module.MAX_UPLOAD_BYTES
    diskspace.WATCH_PATH = settings.state_dir
    housekeeping.TURN_LOGS = settings.data_dir / "turn-logs"
    housekeeping.TURN_LOG_DAYS = settings.turn_log_days
    housekeeping.SEND_ROOT = settings.data_dir / "send"
    attachments_module.MAX_TURN_UPLOAD_BYTES = settings.max_turn_upload_mb * 1024 * 1024

    if args.command == "check":
        return cmd_check(settings)
    if args.command == "probe":
        return cmd_probe(settings, args.seconds)
    if args.command == "send-test":
        return cmd_send_test(settings, args.stream_id, args.topic,
                             args.text if args.text is not None else tr("我的魔杖：传输测试"))
    if args.command == "listen":
        return cmd_listen(settings, args.seconds)
    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
