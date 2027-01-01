from __future__ import annotations

import os
import shutil
import stat
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path


class ConfigError(ValueError):
    pass


class KeyfileError(ValueError):
    pass


UTF8_BOM = b"\xef\xbb\xbf"


def read_keyfile(path: Path, *, require_keys: bool = True) -> dict[str, str]:
    import configparser

    data = Path(path).read_bytes()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\x00" in data:
        raise KeyfileError("keyfile isn't UTF-8 (it looks like UTF-16, which PowerShell's > writes)")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise KeyfileError("keyfile isn't UTF-8") from None
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(text, source="keyfile")
        if not parser.has_section("api"):
            raise KeyfileError("keyfile has no [api] section")
        values = {name: parser.get("api", name) for name in parser.options("api")}
    except configparser.Error as exc:
        line = getattr(exc, "lineno", None)
        where = f" at line {line}" if line else ""
        raise KeyfileError(f"keyfile can't be read as a settings file{where} ({type(exc).__name__})") from None
    if require_keys:
        missing = [name for name in ("email", "key", "site") if not values.get(name, "").strip()]
        if missing:
            raise KeyfileError(f"these lines of keyfile's [api] section are missing or empty: {', '.join(missing)}")
    return values


DEFAULT_CLAUDE_ALLOWED_TOOLS = (
    "Bash", "Read", "Edit", "Write", "Glob", "Grep", "TodoWrite", "WebSearch", "WebFetch"
)
DEFAULT_CLAUDE_PERMISSION_MODE = "auto"
CLAUDE_PERMISSION_MODES = ("acceptEdits", "auto", "manual", "dontAsk", "plan")
DEFAULT_CLAUDE_SETTING_SOURCES = "user,project,local"
CONSOLE_BOARD_STREAM_ID = 2


def _runtime_home() -> Path:
    if os.name == "nt":
        return Path.home()
    import pwd

    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def own_directory(base: Path) -> Path:
    return base / "coding-wand"


def both_directories(base: Path) -> str | None:
    return None


def _default_claude_bin(home: Path) -> str:
    found = shutil.which("claude")
    if found:
        return found
    if os.name == "nt":
        return str(home / ".local" / "bin" / "claude.exe")
    return str(home / ".local" / "bin" / "claude")


def _claude_cli(source: Mapping[str, str], home: Path, claude_home: Path) -> tuple[str | None, str | None]:
    if "WAND_CLAUDE_BIN" in source:
        path = source["WAND_CLAUDE_BIN"].strip() or None
        if path and not Path(path).is_absolute():
            raise ConfigError("WAND_CLAUDE_BIN must be an absolute path")
        return path, None
    path = _default_claude_bin(home)
    if not os.access(path, os.X_OK):
        return None, None
    if not claude_home.is_dir():
        return None, path
    return path, None


def _optional_cli(source: Mapping[str, str], var: str, command: str, home: Path) -> str | None:
    path = source.get(var, shutil.which(command) or str(home / ".local" / "bin" / command)).strip() or None
    if path and not Path(path).is_absolute():
        raise ConfigError(f"{var} must be an absolute path")
    if path and not os.access(path, os.X_OK):
        return None
    return path


def _read_env_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{path} isn't UTF-8 text. Save it as UTF-8, not UTF-16") from exc


def _absolute_path(raw: str, name: str) -> Path:
    path = Path(raw)
    if not path.is_absolute():
        raise ConfigError(f"{name} must be an absolute path")
    normalized = Path(os.path.abspath(path))
    if normalized == Path(normalized.anchor):
        raise ConfigError(f"{name} must not be the filesystem root")
    return normalized


def load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for number, raw_line in enumerate(_read_env_text(path).splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, separator, value = line.partition("=")
        key = key.strip()
        if not separator or not key or not key.replace("_", "").isalnum():
            raise ConfigError(f"{path}:{number}: expected KEY=VALUE")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


PREFIX, OLD_PREFIX = "WAND_", "ZCB_"


def new_names(source: Mapping[str, str]) -> tuple[dict[str, str], tuple[str, ...]]:
    names: dict[str, str] = {}
    twice: list[str] = []
    for name, value in source.items():
        if name.startswith(OLD_PREFIX):
            new = PREFIX + name[len(OLD_PREFIX):]
            if new in source:
                if name != "ZCB_PARENT_PID":
                    twice.append(new)
                continue
            name = new
        names[name] = value
    return names, tuple(sorted(twice))


def _truthy(raw: str) -> bool:
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _positive_ids(raw: str, name: str) -> frozenset[int]:
    if not raw.strip():
        return frozenset()
    values: set[int] = set()
    for item in raw.split(","):
        item = item.strip()
        if not item or not item.isascii() or not item.isdecimal():
            raise ConfigError(f"{name} must contain comma-separated numeric IDs")
        value = int(item)
        if value <= 0:
            raise ConfigError(f"{name} IDs must be positive")
        values.add(value)
    return frozenset(values)


def _workspace_roots(raw: str) -> tuple[Path, ...]:
    roots = tuple(
        _absolute_path(value.strip(), "WAND_WORKSPACE_ROOTS")
        for value in raw.replace(",", os.pathsep).split(os.pathsep)
        if value.strip()
    )
    if not roots:
        raise ConfigError("WAND_WORKSPACE_ROOTS must contain at least one path")
    return roots


@dataclass(frozen=True, slots=True)
class Settings:

    keyfile_path: Path
    allowed_user_ids: frozenset[int]
    allowed_stream_ids: frozenset[int]
    workspace_roots: tuple[Path, ...]
    state_dir: Path
    data_dir: Path
    claude_home: Path
    codex_home: Path
    antigravity_home: Path
    claude_accounts_dir: Path
    max_concurrent_turns: int = 3
    keepalive_default_hours: float = 8.0
    turn_log_days: int = 30
    claude_bin: str | None = None
    claude_bin_skipped: str | None = None
    codex_bin: str | None = None
    antigravity_bin: str | None = None
    antigravity_bin_explicit: bool = False
    antigravity_bin_skipped: str | None = None
    codex_bin_skipped: str | None = None
    gemini_api_key: str | None = field(default=None, repr=False)
    gemini_base_url: str | None = None
    antigravity_proxy: str | None = None
    antigravity_ipv4_only: bool = False
    console_link: bool = False
    console_repo: Path | None = None
    claude_model: str | None = None
    claude_allowed_tools: tuple[str, ...] = DEFAULT_CLAUDE_ALLOWED_TOOLS
    claude_permission_mode: str = DEFAULT_CLAUDE_PERMISSION_MODE
    claude_setting_sources: str = DEFAULT_CLAUDE_SETTING_SOURCES
    subscription_api: bool = False
    prices_file: Path | None = None
    default_language: str = "en"
    max_upload_mb: int = 100
    max_turn_upload_mb: int = 200
    watch_units: tuple[str, ...] = ()

    native_slash: bool = False
    owner_user_id: int | None = None
    worker_stream_id: int | None = None
    worker_stream_ignored: int | None = None
    named_twice: tuple[str, ...] = ()
    board_stream_id: int | None = None

    @property
    def notice_stream_id(self) -> int:
        return min(self.allowed_stream_ids - {self.worker_stream_id} or self.allowed_stream_ids)

    def settings_notes(self) -> tuple[str, ...]:
        notes = [f"{name} is set in the same place under its old name too, {OLD_PREFIX}{name[len(PREFIX):]}. The Bot uses {name} "
                 "and ignores the old one. Take the old line out" for name in self.named_twice]
        if self.worker_stream_ignored is None:
            return tuple(notes)
        return (*notes, f"WAND_WORKER_STREAM_ID {self.worker_stream_ignored} isn't in WAND_ALLOWED_STREAM_IDS, so it's ignored: "
                "a new worker's topic goes into the channel of the session that started it. To use it, subscribe the Bot "
                "to that private channel, add its id to WAND_ALLOWED_STREAM_IDS too (if that line is called "
                "ZCB_ALLOWED_STREAM_IDS in your file, change it and don't add a second one), then restart the Bot",)

    @property
    def attachments_dir(self) -> Path:
        return self.data_dir / "attachments"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, *, named_twice: tuple[str, ...] = ()) -> Settings:
        source, twice = new_names(os.environ if env is None else env)
        home = _runtime_home()
        try:
            max_turns = int(source.get("WAND_MAX_CONCURRENT_TURNS", "3"))
        except ValueError as exc:
            raise ConfigError("WAND_MAX_CONCURRENT_TURNS must be an integer") from exc
        if not 1 <= max_turns <= 8:
            raise ConfigError("WAND_MAX_CONCURRENT_TURNS must be between 1 and 8")
        try:
            keepalive_hours = float(source.get("WAND_KEEPALIVE_DEFAULT_HOURS", "8") or "0")
        except ValueError as exc:
            raise ConfigError("WAND_KEEPALIVE_DEFAULT_HOURS must be a number of hours (0 = no limit)") from exc
        if keepalive_hours < 0:
            raise ConfigError("WAND_KEEPALIVE_DEFAULT_HOURS must not be negative")
        try:
            turn_log_days = int(source.get("WAND_TURN_LOG_DAYS", "30") or "30")
        except ValueError as exc:
            raise ConfigError("WAND_TURN_LOG_DAYS must be a whole number of days (0 = keep forever)") from exc
        if not 0 <= turn_log_days <= 3650:
            raise ConfigError("WAND_TURN_LOG_DAYS must be 0–3650")
        keyfile_path = _absolute_path(
            source.get("WAND_KEYFILE", str(own_directory(home / ".config") / "keyfile")), "WAND_KEYFILE"
        )
        default_language = source.get("WAND_DEFAULT_LANGUAGE", "en").strip().lower() or "en"
        if default_language not in ("zh", "en"):
            raise ConfigError("WAND_DEFAULT_LANGUAGE must be zh or en")
        try:
            max_upload_mb = int(source.get("WAND_MAX_UPLOAD_MB", "100") or "100")
            max_turn_upload_mb = int(source.get("WAND_MAX_TURN_UPLOAD_MB", "200") or "200")
        except ValueError as exc:
            raise ConfigError("WAND_MAX_UPLOAD_MB and WAND_MAX_TURN_UPLOAD_MB must be whole numbers of MB") from exc
        if not 1 <= max_upload_mb <= 5000 or not max_upload_mb <= max_turn_upload_mb <= 50000:
            raise ConfigError("WAND_MAX_UPLOAD_MB must be 1–5000 and WAND_MAX_TURN_UPLOAD_MB at least as large (up to 50000)")
        if source.get("WAND_PRICES_FILE", "").strip():
            prices_file: Path | None = _absolute_path(source["WAND_PRICES_FILE"].strip(), "WAND_PRICES_FILE")
            if not prices_file.is_file():
                raise ConfigError(f"WAND_PRICES_FILE does not exist: {prices_file}")
        else:
            prices_file = keyfile_path.parent / "prices.json"
        claude_home = _absolute_path(source.get("WAND_CLAUDE_HOME", str(home / ".claude")), "WAND_CLAUDE_HOME")
        claude_bin, claude_bin_skipped = _claude_cli(source, home, claude_home)
        claude_model = source.get("WAND_CLAUDE_MODEL", "").strip() or None
        codex_bin = _optional_cli(source, "WAND_CODEX_BIN", "codex", home)
        codex_home = _absolute_path(source.get("WAND_CODEX_HOME", str(home / ".codex")), "WAND_CODEX_HOME")
        codex_bin_skipped = None
        if codex_bin and not source.get("WAND_CODEX_BIN", "").strip() and not codex_home.is_dir():
            codex_bin_skipped, codex_bin = codex_bin, None
        antigravity_bin = _optional_cli(source, "WAND_ANTIGRAVITY_BIN", "agy", home)
        antigravity_bin_explicit = bool(source.get("WAND_ANTIGRAVITY_BIN", "").strip())
        antigravity_home = _absolute_path(
            source.get("WAND_ANTIGRAVITY_HOME", str(home / ".gemini" / "antigravity-cli")), "WAND_ANTIGRAVITY_HOME",
        )
        antigravity_bin_skipped = None
        if antigravity_bin and not antigravity_bin_explicit and not antigravity_home.is_dir():
            antigravity_bin_skipped, antigravity_bin = antigravity_bin, None
        antigravity_proxy = source.get("WAND_ANTIGRAVITY_PROXY", "").strip() or None
        if antigravity_proxy and not antigravity_proxy.startswith(("http://", "https://", "socks5://")):
            raise ConfigError("WAND_ANTIGRAVITY_PROXY must be an http://, https:// or socks5:// URL")
        tools_raw = source.get("WAND_CLAUDE_ALLOWED_TOOLS")
        allowed_tools = (
            tuple(item.strip() for item in tools_raw.split(",") if item.strip())
            if tools_raw is not None
            else DEFAULT_CLAUDE_ALLOWED_TOOLS
        )
        if not allowed_tools:
            raise ConfigError("WAND_CLAUDE_ALLOWED_TOOLS must list at least one tool")
        permission_mode = source.get(
            "WAND_CLAUDE_PERMISSION_MODE", DEFAULT_CLAUDE_PERMISSION_MODE
        ).strip()
        if permission_mode not in CLAUDE_PERMISSION_MODES:
            raise ConfigError(
                "WAND_CLAUDE_PERMISSION_MODE must be one of " + ", ".join(CLAUDE_PERMISSION_MODES)
            )
        setting_sources = source.get(
            "WAND_CLAUDE_SETTING_SOURCES", DEFAULT_CLAUDE_SETTING_SOURCES
        ).strip()
        if not setting_sources or any(
            part.strip() not in ("user", "project", "local") for part in setting_sources.split(",")
        ):
            raise ConfigError("WAND_CLAUDE_SETTING_SOURCES must list user, project and/or local")

        owner_raw = source.get("WAND_OWNER_USER_ID", "").strip()
        if owner_raw and not (owner_raw.isascii() and owner_raw.isdigit() and int(owner_raw) > 0):
            raise ConfigError("WAND_OWNER_USER_ID must be one user id (a positive whole number)")
        owner_user_id = int(owner_raw) if owner_raw else None
        worker_stream_raw = source.get("WAND_WORKER_STREAM_ID", "").strip()
        if worker_stream_raw and not (worker_stream_raw.isascii() and worker_stream_raw.isdigit() and int(worker_stream_raw) > 0):
            raise ConfigError("WAND_WORKER_STREAM_ID must be one channel id (a positive whole number)")
        worker_stream_id = int(worker_stream_raw) if worker_stream_raw else None
        allowed_stream_ids = _positive_ids(source.get("WAND_ALLOWED_STREAM_IDS", ""), "WAND_ALLOWED_STREAM_IDS")
        worker_stream_ignored = None
        if worker_stream_id is not None and worker_stream_id not in allowed_stream_ids:
            worker_stream_id, worker_stream_ignored = None, worker_stream_id

        console_link = _truthy(source.get("WAND_CONSOLE_LINK", ""))
        board_stream_raw = source.get("WAND_BOARD_STREAM_ID", "").strip()
        if board_stream_raw and not (board_stream_raw.isascii() and board_stream_raw.isdigit() and int(board_stream_raw) > 0):
            raise ConfigError("WAND_BOARD_STREAM_ID must be one channel id (a positive whole number)")
        board_stream_id = int(board_stream_raw) if board_stream_raw else CONSOLE_BOARD_STREAM_ID if console_link else None
        if board_stream_id is not None and board_stream_id in allowed_stream_ids:
            raise ConfigError(f"WAND_BOARD_STREAM_ID {board_stream_id} is also in WAND_ALLOWED_STREAM_IDS. The boards need a channel "
                              "of their own, or the Bot would take what is said on a board as a message to it")

        console_repo_raw = source.get("WAND_CONSOLE_REPO", "").strip()
        console_repo = _absolute_path(console_repo_raw, "WAND_CONSOLE_REPO") if console_repo_raw else None

        watch_units = tuple(item.strip() for item in source.get("WAND_WATCH_UNITS", "").split(",") if item.strip())
        if any(unit.startswith("-") for unit in watch_units):
            raise ConfigError("WAND_WATCH_UNITS takes the names of systemd units, separated by commas")

        return cls(
            claude_bin=claude_bin,
            claude_bin_skipped=claude_bin_skipped,
            codex_bin=codex_bin,
            antigravity_bin=antigravity_bin,
            antigravity_bin_explicit=antigravity_bin_explicit,
            antigravity_bin_skipped=antigravity_bin_skipped,
            gemini_api_key=source.get("GEMINI_API_KEY", "").strip() or None,
            gemini_base_url=source.get("GOOGLE_GEMINI_BASE_URL", "").strip() or None,
            antigravity_proxy=antigravity_proxy,
            antigravity_ipv4_only=_truthy(source.get("WAND_ANTIGRAVITY_IPV4_ONLY", "")),
            console_link=console_link,
            console_repo=console_repo,
            claude_model=claude_model,
            claude_allowed_tools=allowed_tools,
            claude_permission_mode=permission_mode,
            claude_setting_sources=setting_sources,
            keyfile_path=keyfile_path,
            allowed_user_ids=_positive_ids(
                source.get("WAND_ALLOWED_USER_IDS", ""), "WAND_ALLOWED_USER_IDS"
            ),
            allowed_stream_ids=allowed_stream_ids,
            workspace_roots=_workspace_roots(
                source.get("WAND_WORKSPACE_ROOTS", str(home / "code"))
            ),
            state_dir=_absolute_path(
                source.get(
                    "WAND_STATE_DIR",
                    str(own_directory(home / ".local" / "state")),
                ),
                "WAND_STATE_DIR",
            ),
            data_dir=_absolute_path(
                source.get(
                    "WAND_DATA_DIR",
                    str(own_directory(home / ".local" / "share")),
                ),
                "WAND_DATA_DIR",
            ),
            claude_home=claude_home,
            claude_accounts_dir=_absolute_path(
                source.get(
                    "WAND_CLAUDE_ACCOUNTS_DIR",
                    str(own_directory(home / ".config") / "claude-accounts"),
                ),
                "WAND_CLAUDE_ACCOUNTS_DIR",
            ),
            codex_home=codex_home,
            codex_bin_skipped=codex_bin_skipped,
            antigravity_home=antigravity_home,
            max_concurrent_turns=max_turns,
            keepalive_default_hours=keepalive_hours,
            turn_log_days=turn_log_days,
            prices_file=prices_file,
            default_language=default_language,
            max_upload_mb=max_upload_mb,
            max_turn_upload_mb=max_turn_upload_mb,
            subscription_api=_truthy(source.get("WAND_SUBSCRIPTION_API", "")),
            watch_units=watch_units,

            native_slash=_truthy(source.get("WAND_NATIVE_SLASH", "")),
            owner_user_id=owner_user_id,
            worker_stream_id=worker_stream_id,
            worker_stream_ignored=worker_stream_ignored,
            board_stream_id=board_stream_id,
            named_twice=tuple(sorted({*named_twice, *twice})),
        )

    def deployment_issues(self) -> tuple[str, ...]:
        issues: list[str] = []
        if not self.allowed_user_ids:
            issues.append("WAND_ALLOWED_USER_IDS is empty")
        if not self.allowed_stream_ids:
            issues.append("WAND_ALLOWED_STREAM_IDS is empty")
        issues.extend(self._secret_file_issues())
        for root in self.workspace_roots:
            if not root.is_dir():
                issues.append(f"this workspace root isn't a directory: {root}. Make it, or correct WAND_WORKSPACE_ROOTS")
        homes = []
        if self.claude_bin:
            homes.append(("Claude", self.claude_home))
        if self.codex_bin:
            homes.append(("Codex", self.codex_home))
        if self.antigravity_bin:
            homes.append(("Antigravity", self.antigravity_home))
        for name, path in homes:
            if not path.is_dir():
                issues.append(f"{name}'s home isn't a directory: {path}. Run the CLI once as this user and log in, "
                              f"or correct WAND_{name.upper()}_HOME")
        if self.claude_bin and not os.access(self.claude_bin, os.X_OK):
            issues.append(f"WAND_CLAUDE_BIN isn't an executable file: {self.claude_bin}")
        if not (self.claude_bin or self.codex_bin or self.antigravity_bin):
            issue = "there's no coding CLI to use. Install at least one of claude, codex and agy, and log in to it as this user"
            skipped = [
                f"{path} (no {home})"
                for path, home in (
                    (self.claude_bin_skipped, self.claude_home),
                    (self.codex_bin_skipped, self.codex_home),
                    (self.antigravity_bin_skipped, self.antigravity_home),
                )
                if path
            ]
            if skipped:
                issue += ". Found, but never run here: " + ", ".join(skipped)
            issues.append(issue)
        return tuple(issues)

    def directory_notes(self, home: Path | None = None) -> tuple[str, ...]:
        notes: tuple[str, ...] = ()
        return notes

    def platform_notes(self, platform: str | None = None, home: Path | None = None) -> tuple[str, ...]:
        if (platform or sys.platform) != "darwin":
            return ()
        home = home or _runtime_home()
        notes: list[str] = []
        guarded = [Path(os.path.realpath(home / name))
                   for name in ("Documents", "Desktop", "Downloads", "Library/Mobile Documents")]
        for root in self.workspace_roots:
            real = Path(os.path.realpath(root))
            for folder in guarded:
                if real.is_relative_to(folder):
                    notes.append(f"workspace root {root} is under {folder}. macOS asks you before an app may use "
                                 "that folder, and the Bot runs in the background, so it may be refused. "
                                 "A workspace somewhere else (~/code, say) avoids this")
                    break
        if self.antigravity_bin:
            socket = self.state_dir / "agy-hook.sock"
            if len(os.fsencode(str(socket))) > 103:
                notes.append(f"the path of the agy hook's socket is longer than 103 bytes ({socket}), and macOS can't use "
                             "it. agy's tool calls are then decided through ACP alone, without the Bot's hook. "
                             "To avoid that, set a shorter WAND_STATE_DIR")
        return tuple(notes)

    def _secret_file_issues(self) -> list[str]:
        path = self.keyfile_path
        try:
            file_stat = path.lstat()
        except FileNotFoundError:
            return [f"there's no keyfile at {path}"]
        except OSError as exc:
            return [f"the keyfile can't be looked at: {exc}"]
        if stat.S_ISLNK(file_stat.st_mode):
            return [f"the keyfile must be a file, not a symbolic link: {path}"]
        if not stat.S_ISREG(file_stat.st_mode):
            return [f"the keyfile isn't a regular file: {path}"]
        if os.name != "nt":
            if file_stat.st_uid != os.getuid():
                return [f"the keyfile must belong to the user who runs the Bot: {path}"]
            if stat.S_IMODE(file_stat.st_mode) & 0o077:
                return [f"other users may use the keyfile, and its mode must be 0600 or stricter: chmod 600 {path}"]
        try:
            read_keyfile(path)
        except KeyfileError as exc:
            return [f"{exc}: {path}"]
        except OSError as exc:
            return [f"the keyfile can't be read: {exc}"]
        return []
