
from __future__ import annotations
from .i18n import N_, tr

import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping


@dataclass(frozen=True, slots=True)
class ModelInfo:

    value: str
    display: str
    resolved: str | None = None
    efforts: tuple[str, ...] = ()
    description: str = ""
    is_default: bool = False
    context_window: int | None = None
    lookup_only: bool = False

    def supports(self, effort: str) -> bool:
        return effort.lower() in self.efforts


def _efforts(raw: Any) -> tuple[str, ...]:
    levels: list[str] = []
    for item in raw if isinstance(raw, (list, tuple)) else ():
        if isinstance(item, str) and item:
            levels.append(item)
        elif isinstance(item, Mapping) and isinstance(item.get("reasoningEffort"), str):
            levels.append(item["reasoningEffort"])
    return tuple(dict.fromkeys(levels))


def parse_claude_models(payload: Any) -> list[ModelInfo]:
    models = payload.get("models") if isinstance(payload, Mapping) else None
    catalogue: list[ModelInfo] = []
    for entry in models if isinstance(models, list) else ():
        if not isinstance(entry, Mapping):
            continue
        value = entry.get("value")
        if not isinstance(value, str) or not value:
            continue
        resolved = entry.get("resolvedModel")
        catalogue.append(ModelInfo(
            value=value,
            display=str(entry.get("displayName") or value),
            resolved=resolved if isinstance(resolved, str) and resolved else None,
            efforts=_efforts(entry.get("supportedEffortLevels")),
            description=str(entry.get("description") or ""),
            is_default=value == "default",
        ))
    return catalogue


EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
ONE_MILLION = 1_000_000


def parse_official_models(items: Iterable[Any]) -> list[ModelInfo]:
    dated: list[tuple[str, ModelInfo]] = []
    for entry in items:
        if not isinstance(entry, Mapping):
            continue
        model_id = entry.get("id")
        if not isinstance(model_id, str) or not model_id:
            continue
        capabilities = entry.get("capabilities")
        effort = capabilities.get("effort") if isinstance(capabilities, Mapping) else None
        levels: tuple[str, ...] = ()
        if isinstance(effort, Mapping) and effort.get("supported") is not False:
            levels = tuple(
                level for level in EFFORT_LEVELS
                if isinstance(effort.get(level), Mapping) and effort[level].get("supported") is True
            )
        max_input = entry.get("max_input_tokens")
        big = isinstance(max_input, int) and max_input >= ONE_MILLION
        context = "1M" if big else (f"{max_input // 1000}k" if isinstance(max_input, int) else "")
        display = str(entry.get("display_name") or model_id) + (tr(' · 上下文 {context}', context=context) if context else "")
        dated.append((str(entry.get("created_at") or ""), ModelInfo(
            value=f"{model_id}[1m]" if big else model_id,
            display=display,
            resolved=model_id if big else None,
            efforts=levels,
            context_window=max_input if isinstance(max_input, int) and max_input > 0 else None,
        )))
    dated.sort(key=lambda pair: pair[0], reverse=True)
    return [info for _created, info in dated]


def _base(name: str) -> str:
    return name.split("[", 1)[0].strip().lower()


CODEX_EFFORTS_NOT_OFFERED = frozenset({"persistent"})


def parse_codex_models(items: Iterable[Any], *, every_level: bool = False) -> list[ModelInfo]:
    catalogue: list[ModelInfo] = []
    for entry in items:
        if not isinstance(entry, Mapping):
            continue
        value = entry.get("id") or entry.get("model")
        if not isinstance(value, str) or not value:
            continue
        model = entry.get("model")
        catalogue.append(ModelInfo(
            value=value,
            display=str(entry.get("displayName") or value),
            resolved=model if isinstance(model, str) and model != value else None,
            efforts=tuple(level for level in _efforts(entry.get("supportedReasoningEfforts"))
                          if every_level or level not in CODEX_EFFORTS_NOT_OFFERED),
            description=str(entry.get("description") or ""),
            is_default=entry.get("isDefault") is True,
        ))
    return catalogue


AGY_EFFORT_SUFFIX = re.compile(r"-(low|medium|high|xhigh|max)$")
_AGY_DISPLAY_LEVEL = re.compile(r"\s*\((?:low|medium|high|xhigh|max)\)\s*$", re.IGNORECASE)


def parse_agy_models(text: str) -> list[ModelInfo]:
    bases: dict[str, tuple[str, list[str]]] = {}
    full: list[tuple[str, str, str | None]] = []
    for line in text.splitlines():
        if "\t" not in line:
            continue
        model_id, _tab, display = line.partition("\t")
        model_id, display = model_id.strip(), display.strip()
        if not model_id:
            continue
        match = AGY_EFFORT_SUFFIX.search(model_id)
        if match:
            shown, levels = bases.setdefault(
                model_id[: match.start()], (_AGY_DISPLAY_LEVEL.sub("", display) or model_id[: match.start()], []),
            )
            if match.group(1) not in levels:
                levels.append(match.group(1))
        full.append((model_id, display or model_id, model_id[: match.start()] if match else None))
    grouped = [
        ModelInfo(value=base, display=shown, efforts=tuple(levels), is_default=position == 0)
        for position, (base, (shown, levels)) in enumerate(bases.items())
    ]
    levels_of = {base: tuple(levels) for base, (_shown, levels) in bases.items()}
    return grouped + [
        ModelInfo(value=value, display=display, resolved=base, efforts=levels_of.get(base, ()) if base else (),
                  lookup_only=base is not None)
        for value, display, base in full
    ]


ORCHESTRATOR_HINT = N_("先做计划，再把活分给几个 worker 去做；worker 都汇报完、它给出总结才算这一轮结束")


def orchestrates(name: str | None) -> bool:
    return bool(name) and "orchestrator" in str(name).lower()


def agy_base(name: str) -> str:
    return AGY_EFFORT_SUFFIX.sub("", name.strip())


def find(catalogue: Iterable[ModelInfo], name: str) -> ModelInfo | None:
    wanted = name.strip().lower()
    entries = list(catalogue)
    for entry in entries:
        if entry.value.lower() == wanted:
            return entry
    for entry in entries:
        if entry.resolved and entry.resolved.lower() == wanted:
            return entry
    base = _base(wanted)
    for entry in entries:
        if _base(entry.value) == base or (entry.resolved and _base(entry.resolved) == base):
            return entry
    if base.isalpha():
        matches = [entry for entry in entries if base in _base(entry.resolved or entry.value).split("-")[1:]]
        versions = [_versioned_family(_base(entry.resolved or entry.value)) for entry in matches]
        numbers = [found[1] for found in versions if found is not None and found[0] == base]
        if matches and len(numbers) == len(matches):
            return matches[numbers.index(max(numbers))]
        return matches[0] if matches else None
    return None


_VERSION = re.compile(r"\d+(?:\.\d+)*")


def _versioned_family(model_id: str) -> tuple[str, tuple[int, ...]] | None:
    parts = model_id.split("-")
    for index in range(1, len(parts)):
        if parts[index].isalpha() and _VERSION.fullmatch(parts[index - 1]):
            return parts[index], tuple(int(number) for number in parts[index - 1].split("."))
    return None


def family_words(catalogue: Iterable[ModelInfo]) -> list[str]:
    words = (_versioned_family(_base(entry.resolved or entry.value)) for entry in catalogue)
    return list(dict.fromkeys(found[0] for found in words if found is not None))
