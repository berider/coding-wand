
from __future__ import annotations

import json
import logging
import math
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from .clock import epoch_of

log = logging.getLogger(__name__)

USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
MODELS_URL = "https://api.anthropic.com/v1/models"
OAUTH_BETA = "oauth-2025-04-20"
ANTHROPIC_VERSION = "2023-06-01"
KIND_TO_WINDOW = {
    "session": "five_hour",
    "weekly_all": "seven_day",
    "weekly_scoped": "seven_day_overage_included",
}


def _epoch(value: Any) -> int | None:
    moment = epoch_of(value) if isinstance(value, str) else None
    return int(moment) if moment is not None else None


def parse_windows(payload: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    windows: dict[str, dict[str, Any]] = {}
    limits = payload.get("limits")
    if isinstance(limits, list):
        for entry in limits:
            if not isinstance(entry, Mapping):
                continue
            name = KIND_TO_WINDOW.get(str(entry.get("kind")))
            percent = entry.get("percent")
            if name is None or not isinstance(percent, (int, float)):
                continue
            scope = entry.get("scope")
            model = None
            if isinstance(scope, Mapping) and isinstance(scope.get("model"), Mapping):
                display = scope["model"].get("display_name")
                model = str(display) if display else None
            windows[name] = {
                "utilization": float(percent) / 100.0,
                "resetsAt": _epoch(entry.get("resets_at")),
                "model": model,
            }
    spend = _spend(payload)
    if spend is not None:
        windows["extra_usage"] = spend
    for key in ("five_hour", "seven_day"):
        block = payload.get(key)
        if key in windows or not isinstance(block, Mapping):
            continue
        utilization = block.get("utilization")
        if isinstance(utilization, (int, float)):
            windows[key] = {
                "utilization": float(utilization) / 100.0,
                "resetsAt": _epoch(block.get("resets_at")),
                "model": None,
            }
    return windows


def _money(value: Any) -> float | None:
    if not isinstance(value, Mapping):
        return None
    minor, exponent = value.get("amount_minor"), value.get("exponent")
    if not isinstance(minor, (int, float)) or not isinstance(exponent, int):
        return None
    return float(minor) / (10**exponent)


def _spend(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    block = payload.get("spend")
    if not isinstance(block, Mapping) or not block.get("enabled"):
        return None
    used, limit, percent = _money(block.get("used")), _money(block.get("limit")), block.get("percent")
    if used is None or not isinstance(percent, (int, float)):
        return None
    return {
        "utilization": float(percent) / 100.0,
        "resetsAt": None,
        "model": f"${used:.2f}" + (f" / ${limit:.2f}" if limit else ""),
    }


def _oauth(claude_home: Path) -> dict[str, Any]:
    try:
        data = json.loads((Path(claude_home) / ".credentials.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    oauth = data.get("claudeAiOauth") if isinstance(data, dict) else None
    return oauth if isinstance(oauth, dict) else {}


def login_token(claude_home: Path) -> str | None:
    token = _oauth(claude_home).get("accessToken")
    return str(token) if token else None


def token_expiry(claude_home: Path) -> float | None:
    expires = _oauth(claude_home).get("expiresAt")
    return float(expires) / 1000.0 if isinstance(expires, (int, float)) else None


def login_expiry(claude_home: Path) -> float | None:
    expires = _oauth(claude_home).get("refreshTokenExpiresAt")
    if isinstance(expires, bool) or not isinstance(expires, (int, float)):
        return None
    if not math.isfinite(expires) or expires <= 0 or expires / 1000.0 > LOGIN_EXPIRY_CEILING:
        return None
    return float(expires) / 1000.0


LOGIN_EXPIRY_CEILING = 4102444800.0


def fetch_models(
    token: str,
    *,
    timeout: float = 20.0,
    opener: Callable[[urllib.request.Request, float], bytes] | None = None,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    after: str | None = None
    for _page in range(10):
        url = MODELS_URL + "?limit=100" + (f"&after_id={after}" if after else "")
        request = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "anthropic-beta": OAUTH_BETA,
                "anthropic-version": ANTHROPIC_VERSION,
                "Accept": "application/json",
            },
        )
        if opener is not None:
            body = opener(request, timeout)
        else:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read()
        payload = json.loads(body)
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise ValueError("models response was not {data: [...]}")
        items.extend(entry for entry in payload["data"] if isinstance(entry, dict))
        after = payload.get("last_id") if payload.get("has_more") is True else None
        if not isinstance(after, str) or not after:
            break
    return items


def fetch_windows(
    token: str,
    *,
    timeout: float = 20.0,
    opener: Callable[[urllib.request.Request, float], bytes] | None = None,
) -> dict[str, dict[str, Any]]:
    request = urllib.request.Request(
        USAGE_URL,
        headers={
            "Authorization": f"Bearer {token}",
            "anthropic-beta": OAUTH_BETA,
            "Accept": "application/json",
        },
    )
    if opener is not None:
        body = opener(request, timeout)
    else:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
    payload = json.loads(body)
    if not isinstance(payload, dict):
        raise ValueError("usage response was not an object")
    return parse_windows(payload)
