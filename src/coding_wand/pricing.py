
from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MILLION = 1_000_000.0


@dataclass(frozen=True, slots=True)
class Price:

    input: float
    output: float
    cache_read: float = 0.0
    cache_write: float = 0.0
    cache_write_1h: float | None = None

    KEYS = ("input", "output", "cache_read", "cache_write", "cache_write_1h")

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any], name: str) -> Price:
        unknown = sorted(set(raw) - set(cls.KEYS))
        if unknown:
            raise ValueError(f"prices: {name} has unknown keys {unknown}; allowed: {list(cls.KEYS)}")
        missing = [key for key in cls.KEYS[:4] if key not in raw]
        if missing:
            raise ValueError(f"prices: {name} needs {missing} (per million tokens; 0 is allowed)")

        def number(key: str) -> float | None:
            value = raw.get(key)
            if value is None:
                return None
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0 or not math.isfinite(value):
                raise ValueError(f"prices: {name}.{key} must be a finite non-negative number")
            return float(value)

        return cls(
            input=number("input") or 0.0,
            output=number("output") or 0.0,
            cache_read=number("cache_read") or 0.0,
            cache_write=number("cache_write") or 0.0,
            cache_write_1h=number("cache_write_1h"),
        )


@dataclass(frozen=True, slots=True)
class Pricing:
    models: dict[str, Price]
    currency: str = "$"
    source: str = ""

    def price_for(self, model: str | None) -> Price | None:
        if model:
            if model in self.models:
                return self.models[model]
            prefixes = [key for key in self.models if key != "default" and model.startswith(key)]
            if prefixes:
                return self.models[max(prefixes, key=len)]
        return self.models.get("default")

    def cost(
        self,
        model: str | None,
        *,
        input_tokens: int = 0,
        cache_read: int = 0,
        cache_write: int = 0,
        cache_write_1h: int = 0,
        output_tokens: int = 0,
    ) -> float | None:
        price = self.price_for(model)
        if price is None:
            return None
        one_hour = price.cache_write_1h if price.cache_write_1h is not None else price.cache_write
        return (
            input_tokens * price.input
            + cache_read * price.cache_read
            + cache_write * price.cache_write
            + cache_write_1h * one_hour
            + output_tokens * price.output
        ) / MILLION


def load_pricing(path: Path | None) -> Pricing | None:
    if path is None or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise ValueError(f"{path}: cannot read it ({exc})") from exc
    except ValueError as exc:
        raise ValueError(f"{path}: not valid JSON ({exc})") from exc
    if not isinstance(data, dict) or not isinstance(data.get("models"), dict) or not data["models"]:
        raise ValueError(f'{path}: expected {{"currency": "$", "models": {{"<model id or prefix>": {{...}}}}}} with at least one model')
    models: dict[str, Price] = {}
    for name, raw in data["models"].items():
        if not isinstance(raw, Mapping):
            raise ValueError(f"{path}: models.{name} must be an object with the prices")
        models[str(name)] = Price.from_mapping(raw, str(name))
    currency = data.get("currency", "$")
    if not isinstance(currency, str) or not currency.strip() or len(currency) > 4:
        raise ValueError(f"{path}: currency must be a short symbol such as $ or ¥")
    return Pricing(models=models, currency=currency, source=str(path))


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


ANTHROPIC_KEYS = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")
ANTHROPIC_BUCKETS = ("ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens")


def merge_usage(total: Mapping[str, Any] | None, usage: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {key: _count(usage.get(key)) + (_count(total.get(key)) if total else 0) for key in ANTHROPIC_KEYS}
    buckets = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), Mapping) else {}
    before = total.get("cache_creation") if total and isinstance(total.get("cache_creation"), Mapping) else {}
    out["cache_creation"] = {key: _count(buckets.get(key)) + _count(before.get(key)) for key in ANTHROPIC_BUCKETS}
    return out


def add_counts(total: dict[str, int] | None, counts: dict[str, int]) -> dict[str, int]:
    if total is None:
        return dict(counts)
    return {key: total.get(key, 0) + counts.get(key, 0) for key in set(total) | set(counts)}


def anthropic_turn(usage: Mapping[str, Any], ttl: str | None = None) -> dict[str, int]:
    written = _count(usage.get("cache_creation_input_tokens"))
    buckets = usage.get("cache_creation")
    five = one_hour = 0
    if isinstance(buckets, Mapping):
        five = _count(buckets.get("ephemeral_5m_input_tokens"))
        one_hour = _count(buckets.get("ephemeral_1h_input_tokens"))
    if five + one_hour != written:
        five, one_hour = (0, written) if ttl == "1h" else (written, 0)
    return {
        "input_tokens": _count(usage.get("input_tokens")),
        "cache_read": _count(usage.get("cache_read_input_tokens")),
        "cache_write": five,
        "cache_write_1h": one_hour,
        "output_tokens": _count(usage.get("output_tokens")),
    }


def codex_turn(
    first_total: Mapping[str, Any], first_last: Mapping[str, Any], final_total: Mapping[str, Any]
) -> dict[str, int]:
    def rise(key: str) -> int:
        before = _count(first_total.get(key)) - _count(first_last.get(key))
        return max(_count(final_total.get(key)) - before, 0)

    input_all = rise("inputTokens")
    cached = min(rise("cachedInputTokens"), input_all)
    return {
        "input_tokens": input_all - cached,
        "cache_read": cached,
        "cache_write": rise("cacheWriteInputTokens"),
        "output_tokens": rise("outputTokens"),
    }
