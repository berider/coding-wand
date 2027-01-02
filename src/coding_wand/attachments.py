from __future__ import annotations

import logging
import os
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence
from urllib.parse import unquote, urlsplit

from . import i18n
from .backends import hears_audio
from .images import CONVERTIBLE, shrink
from .state import StateStore
from .transport import UPLOADS_PREFIX, ChatTransport, upload_path_is_safe
from .i18n import N_, tr
from .i18n_en import EN


log = logging.getLogger(__name__)

UPLOAD_LINK = re.compile(r"\[([^\]\n]*)\]\((/user_uploads/[^)\s]+)\)")
_MD_LINK = r"""\[([^\[\]\n]*)\]\(([^()\[\]\s]++)(?:[ \t]+(?:"[^"\n]*"|'[^'\n]*'))?\)"""
_ANGLE_URL = r"<(https?://[^\s<>]+)>"
_BARE_URL = r"(?<![A-Za-z0-9_/])(https?://[^\s<>()\[\]{}\"'`,;\u3000-\u303f\uff00-\uffef]+)"
_UPLOAD_OR_URL = re.compile(f"{_MD_LINK}|{_ANGLE_URL}|{_BARE_URL}", re.IGNORECASE)
_EXTENSION = re.compile(r"\.[A-Za-z0-9]{1,10}(?![A-Za-z0-9])(?![._~%+\-/][A-Za-z0-9])")
_GLUED_URL = re.compile(r"https?://", re.IGNORECASE)
_PLAIN_AUTHORITY = re.compile(r"https?://(?:[A-Za-z0-9.\-]+|\[[0-9A-Fa-f:.]+\])(?::\d+)?(?=[/?#]|$)", re.IGNORECASE)
MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024
MAX_UPLOAD_BYTES = 100 * 1024 * 1024
MAX_TURN_UPLOAD_BYTES = 200 * 1024 * 1024
UPLOAD_BATCH = 9
IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"})
AUDIO_SUFFIXES = frozenset({".wav", ".mp3", ".aiff", ".aif", ".aac", ".ogg", ".flac", ".m4a", ".opus"})
_CONSOLE_RECORDING = re.compile(r"voice-\d{8}-\d{6}\.webm", re.IGNORECASE)
_UNSAFE = re.compile(r"[^\w.\-()\[\] ]", re.UNICODE)
LOCAL_LINK = re.compile(r"(!?)\[([^\]\n]*)\]\((?:<([^>\n]+)>|([^)\s]+))\)")
_CODE = re.compile(r"(`{3,}|~{3,})[\s\S]*?(?:\1|\Z)|`[^`\n]+`")
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")
_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
UPLOAD_TOKEN = "zcb-upload:{index}"


@dataclass(frozen=True, slots=True)
class UploadLink:
    name: str
    remote_path: str


def _own_upload_path(url: str, server_url: str | None) -> str | None:
    if not server_url or not _PLAIN_AUTHORITY.match(url):
        return None
    try:
        link, own = urlsplit(url), urlsplit(server_url)
        same = (link.hostname, link.port) == (own.hostname, own.port)
    except ValueError:
        return None
    if not same or not own.hostname:
        return None
    return link.path if link.path.startswith(UPLOADS_PREFIX) else None


def _is_upload(path: str | None) -> bool:
    return path is not None and not path.endswith("/") and upload_path_is_safe(path)


def _bare_url(candidate: str) -> str | None:
    start = candidate.find(UPLOADS_PREFIX)
    if start < 0:
        return None
    glued = _GLUED_URL.search(candidate, start)
    candidate = candidate[: glued.start()] if glued else candidate
    end = _EXTENSION.search(candidate, start)
    if end is not None:
        return candidate[: end.end()]
    if candidate.isascii():
        return candidate.rstrip(".:!?")
    return None


_UPLOAD_ADDRESS = re.compile(r"/user_uploads/+\d+/+[0-9a-fA-F]{2}/+[A-Za-z0-9_-]{16,64}")


def names_upload(text: str, server_url: str | None = None) -> bool:
    current = text
    for _ in range(5):
        if _UPLOAD_ADDRESS.search(current):
            return True
        decoded = unquote(current)
        if decoded == current:
            break
        current = decoded
    return bool(extract_uploads(text, server_url)[0])


def extract_uploads(content: str, server_url: str | None = None) -> tuple[list[UploadLink], str]:
    links: list[UploadLink] = []
    seen: set[str] = set()
    code = [match.span() for match in _CODE.finditer(content)]

    def keep(name: str, remote_path: str) -> str:
        if remote_path not in seen:
            seen.add(remote_path)
            links.append(UploadLink(name=name, remote_path=remote_path))
        return ""

    def take(match: re.Match[str]) -> str:
        whole = match.group(0)
        target = match.group(2)
        relative = target is not None and target.startswith(UPLOADS_PREFIX)
        if not relative and any(start <= match.start() < end for start, end in code):
            return whole
        if target is not None:
            path = target if relative else _own_upload_path(target, server_url)
            if not _is_upload(path):
                return whole
            name = match.group(1).strip() or unquote(path.rsplit("/", 1)[-1])
            return keep(name, path)
        if match.group(3):
            path = _own_upload_path(match.group(3), server_url)
            if not _is_upload(path):
                return whole
            return keep(unquote(path.rsplit("/", 1)[-1]), path)
        run = match.group(4)
        while True:
            url = _bare_url(run)
            path = _own_upload_path(url, server_url) if url else None
            if not _is_upload(path):
                return run
            keep(unquote(path.rsplit("/", 1)[-1]), path)
            run = run[len(url):]
            if not _GLUED_URL.match(run):
                return run

    remainder = _UPLOAD_OR_URL.sub(take, content)
    return links, re.sub(r"\n{3,}", "\n\n", remainder).strip()


MAX_NAME_BYTES = 200


def safe_filename(name: str, fallback: str = "file") -> str:
    base = unicodedata.normalize("NFC", name).replace("\\", "/").rsplit("/", 1)[-1].strip()
    base = _UNSAFE.sub("_", base).strip(" .")
    if not base or base in {".", ".."}:
        base = fallback
    if base.split(".", 1)[0].upper() in _RESERVED_NAMES:
        base = "_" + base
    if len(base) > 120 or len(base.encode()) > MAX_NAME_BYTES:
        stem, dot, suffix = base.rpartition(".")
        if not (dot and len(suffix) <= 10):
            stem, dot, suffix = base, "", ""
        room = MAX_NAME_BYTES - len((dot + suffix).encode())
        base = stem[: 120 - len(dot + suffix)].encode()[:room].decode("utf-8", "ignore") + dot + suffix
    return base


def plan_local_paths(root: Path, session_id: str, message_id: int, links: list[UploadLink]) -> list[Path]:
    folder = root / "inbound" / session_id / str(message_id)
    used: set[str] = set()
    paths: list[Path] = []

    def names(candidate: str) -> set[str]:
        claimed = {candidate.lower()}
        stem, dot, suffix = candidate.rpartition(".")
        if dot and stem and f".{suffix.lower()}" in CONVERTIBLE:
            claimed.add(f"{stem}.webp".lower())
        return claimed

    for index, link in enumerate(links, start=1):
        name = safe_filename(link.name, fallback=f"file{index}")
        candidate = name
        counter = 2
        while names(candidate) & used:
            stem, dot, suffix = name.rpartition(".")
            candidate = f"{stem}-{counter}{dot}{suffix}" if dot else f"{name}-{counter}"
            counter += 1
        used |= names(candidate)
        paths.append(folder / candidate)
    return paths


def is_image(path: str | Path) -> bool:
    return Path(path).suffix.lower() in IMAGE_SUFFIXES


def is_recording(name: str) -> bool:
    return Path(name).suffix.lower() in AUDIO_SUFFIXES or _CONSOLE_RECORDING.fullmatch(name.strip()) is not None


def upload_markup(path: str | Path, url: str, name: str) -> str:
    mark = "!" if is_image(path) else ""
    return f"{mark}[{name.replace('[', '').replace(']', '')}]({url})"


def plan_uploads(
    paths: Sequence[str], used: int = 0, *, roots: Iterable[str | Path],
) -> tuple[list[list[str]], list[tuple[str, str]]]:
    inside = [Path(os.path.realpath(root)) for root in roots]
    batches: list[list[str]] = []
    skipped: list[tuple[str, str]] = []
    current: list[str] = []
    total = used
    for path in dict.fromkeys(paths):
        if not is_image(path) or not os.path.isfile(path):
            continue
        if not any(Path(os.path.realpath(path)).is_relative_to(root) for root in inside):
            skipped.append((path, tr("不在工作区内")))
            continue
        size = os.path.getsize(path)
        if size == 0:
            skipped.append((path, tr("空文件")))
            continue
        if size > MAX_UPLOAD_BYTES:
            skipped.append((path, tr('{format_size}，超过单个 {p2} MB 上限', format_size=format_size(size), p2=MAX_UPLOAD_BYTES // (1024 * 1024))))
            continue
        if total + size > MAX_TURN_UPLOAD_BYTES:
            skipped.append((path, tr('本轮上传合计超过 {p1} MB', p1=MAX_TURN_UPLOAD_BYTES // (1024 * 1024))))
            continue
        total += size
        current.append(path)
        if len(current) == UPLOAD_BATCH:
            batches.append(current)
            current = []
    if current:
        batches.append(current)
    return batches, skipped


def linked_paths(text: str, cwd: str) -> set[str]:
    code = [match.span() for match in _CODE.finditer(text)]
    found: set[str] = set()
    for match in LOCAL_LINK.finditer(text):
        if any(start <= match.start() < end for start, end in code):
            continue
        path = _local_path(match.group(3) or match.group(4), cwd)
        if path is not None:
            found.add(path)
    return found


def _local_path(target: str, cwd: str) -> str | None:
    if target.startswith("file://"):
        target = unquote(target[len("file://"):])
        if os.name == "nt" and len(target) > 2 and target[0] == "/" and target[2] == ":":
            target = target[1:]
    elif os.name == "nt" and _DRIVE.match(target):
        pass
    elif _SCHEME.match(target) or target.startswith(("/user_uploads/", "//", "#", "/#")):
        return None
    path = Path(os.path.expanduser(target))
    return os.path.realpath(path if path.is_absolute() else Path(cwd) / path)


def link_uploads(
    text: str, *, written: Iterable[str], cwd: str, roots: Iterable[str | Path],
) -> tuple[str, list[str], int]:
    new = {os.path.realpath(path) for path in written}
    inside = [Path(os.path.realpath(root)) for root in roots]
    code = [match.span() for match in _CODE.finditer(text)]
    paths: list[str] = []
    total = 0

    def swap(match: re.Match[str]) -> str:
        nonlocal total
        if any(start <= match.start() < end for start, end in code):
            return match.group(0)
        mark, label = match.group(1), match.group(2)
        path = _local_path(match.group(3) or match.group(4), cwd)
        if path is None or not os.path.isfile(path):
            return match.group(0)
        if path in paths:
            return f"{mark}[{label}]({UPLOAD_TOKEN.format(index=paths.index(path))})"
        try:
            shown = str(Path(path).relative_to(os.path.realpath(cwd)))
        except ValueError:
            shown = path
        shown = shown.replace("`", "ˋ")
        size = os.path.getsize(path)
        mb = MAX_UPLOAD_BYTES // (1024 * 1024)
        if not any(Path(path).is_relative_to(root) for root in inside):
            why = tr("不在工作区，未上传")
        elif path not in new:
            why = tr('不是本轮新建的，未上传；可用 `/send {shown}` 取', shown=shown)
        elif size == 0:
            why = tr("空文件，未上传")
        elif size > MAX_UPLOAD_BYTES:
            why = tr('{format_size}，超过单个 {p2} MB 上限，未上传', format_size=format_size(size), p2=mb)
        elif total + size > MAX_TURN_UPLOAD_BYTES:
            why = tr('本轮上传合计超过 {p1} MB，未上传；可用 `/send {shown}` 取', p1=MAX_TURN_UPLOAD_BYTES // (1024 * 1024), shown=shown)
        else:
            total += size
            paths.append(path)
            return f"{mark}[{label}]({UPLOAD_TOKEN.format(index=len(paths) - 1)})"
        return tr('{label}（`{shown}`，{why}）', label=label, shown=shown, why=why)

    return LOCAL_LINK.sub(swap, text), paths, total


def format_size(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    if size >= 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size} B"


HEARD_TEXT = N_(
    "其中的录音（{names}）是他说的话：先用读文件的工具把它打开听完，再照他说的办。"
    "回答的第一行写「我听到你说：……」；听不清的地方直说，请他再说一遍或打字，不要猜。"
)
NOT_HEARD_TEXT = N_(
    "其中有录音（{names}）：这个后端的模型听不了音频。不要假装听过，也不要去猜内容；"
    "告诉他这一家听不了语音，请他打字，或到 Antigravity 的会话里说。"
)


_BLOCK_HEAD = {
    "zh": "用户随消息发来的附件（已保存在本机，可直接读取）：",
    "en": "Attachments the user sent with the message (saved on this machine, readable directly):",
}
_BLOCK = re.compile(
    r"(?:\A|\n\n)(?:" + "|".join(map(re.escape, _BLOCK_HEAD.values())) + r")((?:\n- [^\n]+)+)"
    + r"(?:\n\n(?:" + "|".join(re.escape(text).replace(re.escape("{names}"), r"[^\n]*?")
                             for zh in (HEARD_TEXT, NOT_HEARD_TEXT) for text in (zh, EN[zh])) + "))?")
_BLOCK_NAMES = tuple(map(re.compile, (
    r"- .*（原名 (.+)，[^，]*）", r"- .*\(originally (.+), [^,]*\)",
    r"- (.+)：下载失败，无法读取（.*", r"- (.+): download failed, cannot be read \(.*",
)))


def names_for_blocks(text: str) -> str:
    def line(block: re.Match[str]) -> str:
        items = block.group(1).strip("\n").split("\n")
        names = [next((found.group(1) for shape in _BLOCK_NAMES if (found := shape.fullmatch(item))), item[2:]) for item in items]
        return "\n\n" + tr("附件：{names}", names=tr("、").join(names))
    return _BLOCK.sub(line, text).strip()


class AttachmentFetcher:

    def __init__(self, *, state: StateStore, transport: ChatTransport) -> None:
        self.state = state
        self.transport = transport

    def fetch(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for row in rows:
            if row.get("status") != "pending":
                result.append(row)
                continue
            target = Path(str(row["local_path"]))
            try:
                size = self.transport.download(
                    str(row["remote_path"]), target, max_bytes=MAX_DOWNLOAD_BYTES
                )
            except Exception as exc:
                log.warning("attachment %s download failed: %s", row["id"], exc)
                error = f"{type(exc).__name__}: {exc}"[:500]
                result.append(self.state.mark_attachment(int(row["id"]), status="failed", error=error))
                continue
            shrunk = shrink(target)
            if shrunk is not None:
                target, size = shrunk
            result.append(self.state.mark_attachment(
                int(row["id"]), status="ready", size_bytes=size, local_path=str(target)
            ))
        return result

    @staticmethod
    def prompt_block(rows: list[dict[str, Any]], language: str = "zh", backend: str | None = None) -> str:
        if not rows:
            return ""
        english = language == "en"
        lines = [_BLOCK_HEAD["en" if english else "zh"]]
        for row in rows:
            name = row["original_name"]
            if row.get("status") == "ready":
                size = format_size(int(row.get("size_bytes") or 0))
                lines.append(f"- {row['local_path']} (originally {name}, {size})" if english
                             else f"- {row['local_path']}（原名 {name}，{size}）")
            elif english:
                lines.append(f"- {name}: download failed, cannot be read ({row.get('error') or 'unknown error'})")
            else:
                lines.append(f"- {name}：下载失败，无法读取（{row.get('error') or '未知错误'}）")
        block = "\n\n" + "\n".join(lines)
        recordings = [str(row["original_name"]) for row in rows
                      if row.get("status") == "ready" and is_recording(str(row["original_name"]))]
        if recordings:
            with i18n.use(language):
                block += "\n\n" + tr(HEARD_TEXT if hears_audio(backend) else NOT_HEARD_TEXT,
                                     names=tr("、").join(recordings))
        return block

    @staticmethod
    def pictures(rows: list[dict[str, Any]]) -> list[str]:
        return [
            str(row["local_path"]) for row in rows
            if row.get("status") == "ready" and row.get("local_path") and is_image(str(row["local_path"]))
            and Path(str(row["local_path"])).suffix.lower() != ".svg" and Path(str(row["local_path"])).is_file()
        ]

    @staticmethod
    def notice(rows: list[dict[str, Any]]) -> str:
        ready = sum(1 for row in rows if row.get("status") == "ready")
        failed = len(rows) - ready
        parts = []
        if ready:
            parts.append(tr('已附上 {ready} 个附件', ready=ready))
        if failed:
            reasons: dict[str, int] = {}
            for row in rows:
                if row.get("status") != "ready":
                    reason = failure_reason(row.get("error"))
                    reasons[reason] = reasons.get(reason, 0) + 1
            if len(reasons) == 1:
                why = next(iter(reasons))
            else:
                why = tr("，").join(tr('{count} 个{reason}', count=count, reason=reason) for reason, count in reasons.items())
            parts.append(tr('{failed} 个附件下载失败：{why}', failed=failed, why=why))
        return tr("，").join(parts)


def failure_reason(error: Any) -> str:
    name, _, rest = str(error or "").partition(": ")
    code = rest.split(":", 1)[0].strip()
    if code == "UPLOAD_TOO_LARGE":
        return tr('超过 {mb} MB 的下载上限', mb=MAX_DOWNLOAD_BYTES // (1024 * 1024))
    if code in ("HTTP_401", "HTTP_403"):
        return tr("服务器拒绝下载（Bot 没有这个文件的访问权限）")
    if code == "HTTP_404":
        return tr("服务器上找不到这个文件（可能已被删除）")
    if code == "BAD_UPLOAD_PATH":
        return tr("链接地址不是本服务器的上传文件")
    if name.endswith("Timeout") or name in ("TimeoutError", "timeout"):
        return tr("下载超时")
    if name.endswith("ConnectionError") and " timed out" in rest:
        return tr("下载超时")
    if re.fullmatch(r"HTTP_5\d\d", code) or name.endswith("ConnectionError"):
        return tr("连不上服务器")
    return tr("下载出错")
