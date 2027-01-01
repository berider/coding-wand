
from __future__ import annotations

import ipaddress
import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from urllib.parse import urlsplit

CONFIG_NAME = "config.json"
DB_NAME = "console.sqlite3"
AUTH_DB_NAME = "auth.sqlite3"
UPLOADS_NAME = "uploads"
KEYFILE_NAME = "keyfile"
BUTTONS_NAME = "buttons.json"

REALM_ID = 2
BOT_USER_ID = 1
STREAM_ID = 1
STREAM_NAME = "console"
BOARD_STREAM_ID = 2
BOARD_STREAM_NAME = "boards"
BOARD_MACHINE = 0
FIRST_PERSON_ID = 10
MAX_TOPIC_LENGTH = 60
BACKENDS = ("claude", "codex", "antigravity")

MB = 1024 * 1024


class ConfigError(ValueError):
    pass


def normalize_origin(raw: str) -> str:
    parts = urlsplit(raw.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc or parts.path not in ("", "/") \
            or parts.query or parts.fragment or "@" in parts.netloc:
        raise ConfigError(f"public origin must look like https://host[:port], got {raw!r}")
    netloc = parts.netloc.lower()
    try:
        port = parts.port
    except ValueError as exc:
        raise ConfigError(f"public origin has a bad port: {raw!r}") from exc
    if port == {"https": 443, "http": 80}[parts.scheme]:
        netloc = netloc.rsplit(":", 1)[0]
    return f"{parts.scheme}://{netloc}"


@dataclass
class Config:
    public_origin: str
    app_name: str = "我的魔杖"
    language: str = "zh"
    phone_host: str = "127.0.0.1"
    phone_port: int = 8390
    bot_host: str = "127.0.0.1"
    bot_port: int = 8391
    remote_bot_port: int = 0
    local_bot: bool = True
    bot_name: str = "Bot"
    bot_email: str = "console-bot@example.invalid"
    max_message_chars: int = 20_000
    max_upload_bytes: int = 50 * MB
    max_total_upload_bytes: int = 2048 * MB
    max_person_upload_bytes: int = 0
    uploads_per_minute: int = 30
    messages_per_minute: int = 30
    max_body_bytes: int = 256 * 1024
    max_bot_body_bytes: int = 2 * MB
    longpoll_seconds: float = 15.0
    ping_seconds: float = 20.0
    queue_idle_seconds: float = 600.0
    max_streams_per_user: int = 6
    max_streams_per_session: int = 3
    max_connections: int = 256
    client_ip_header: str = "X-Real-IP"
    reserved_topics: list[str] = field(default_factory=list)
    worker_archive_hours: int = 24
    worker_delete_days: int = 7

    dir: Path = field(default=Path("."), compare=False)

    @property
    def db_path(self) -> Path:
        return self.dir / DB_NAME

    @property
    def auth_db_path(self) -> Path:
        return self.dir / AUTH_DB_NAME

    @property
    def uploads_dir(self) -> Path:
        return self.dir / UPLOADS_NAME

    @property
    def keyfile_path(self) -> Path:
        return self.dir / KEYFILE_NAME

    @property
    def buttons_path(self) -> Path:
        return self.dir / BUTTONS_NAME

    @property
    def person_upload_bytes(self) -> int:
        return self.max_person_upload_bytes or self.max_total_upload_bytes // 4

    @property
    def static_dir(self) -> Path:
        return Path(__file__).resolve().parent / "static"

    def validate(self) -> None:
        self.public_origin = normalize_origin(self.public_origin)
        if not isinstance(self.app_name, str) or not 1 <= len(self.app_name) <= 40:
            raise ConfigError("app_name is 1 to 40 characters")
        if self.language not in ("zh", "en"):
            raise ConfigError(f"language is \"zh\" or \"en\", got {self.language!r}")
        for label, host in (("phone_host", self.phone_host), ("bot_host", self.bot_host)):
            try:
                address = ipaddress.ip_address(host)
            except ValueError:
                address = None
            if address is None or address.version != 4 or not address.is_loopback:
                raise ConfigError(f"{label} must be an IPv4 loopback address (127.x.x.x), got {host!r}")
        if not isinstance(self.local_bot, bool):
            raise ConfigError("local_bot must be true or false")
        for name in ("phone_port", "bot_port", "remote_bot_port"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 65535:
                raise ConfigError(f"{name} must be a port number")
        for name in ("max_message_chars", "max_upload_bytes", "max_total_upload_bytes", "messages_per_minute",
                     "max_body_bytes", "max_bot_body_bytes", "uploads_per_minute", "max_connections",
                     "max_streams_per_user", "max_streams_per_session"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ConfigError(f"{name} must be a positive integer")
        for name in ("max_person_upload_bytes", "worker_archive_hours", "worker_delete_days"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ConfigError(f"{name} must be 0 or a positive integer")
        for name in ("longpoll_seconds", "ping_seconds", "queue_idle_seconds"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                raise ConfigError(f"{name} must be a positive number")
        if not isinstance(self.reserved_topics, list) \
                or not all(isinstance(topic, str) and topic.strip() for topic in self.reserved_topics):
            raise ConfigError("reserved_topics must be a list of topic names")

    def save(self) -> None:
        data = {k: v for k, v in asdict(self).items() if k != "dir"}
        path = self.dir / CONFIG_NAME
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(path)

    @classmethod
    def load(cls, directory: Path) -> Config:
        directory = Path(directory).resolve()
        path = directory / CONFIG_NAME
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ConfigError(f"{path} does not exist; run `init` first") from exc
        except ValueError as exc:
            raise ConfigError(f"{path}: {exc}") from exc
        if not isinstance(raw, dict):
            raise ConfigError(f"{path}: must be a JSON object")
        unknown = set(raw) - ({f.name for f in fields(cls)} - {"dir"})
        if unknown:
            raise ConfigError(f"{path}: unknown settings {sorted(unknown)}")
        if "public_origin" not in raw:
            raise ConfigError(f"{path}: public_origin is missing")
        config = cls(**raw, dir=directory)
        config.validate()
        return config
