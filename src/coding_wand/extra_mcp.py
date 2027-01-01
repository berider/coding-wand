"""The Bot's optional extra MCP server, as the core sees it.

On top of whatever a CLI is configured with, the Bot can hand every backend one stdio MCP
server of its own. What that server is comes from a provider: the module `extra_mcp_provider`
next to this one, which calls `register()` as it is imported. The core asks this module and
nothing else: it never names a provider, and no module of any other name is looked for. A tree
without that module has no such server: every function here then returns its "nothing" value
(None, an empty tuple or set, False), and nothing is added to a command line, a session, a
permission rule or the keepalive fingerprint. What a provider registers is `Provider` below;
docs/DEVELOPMENT.md has an example of the file.

The provider is imported once, on first use. Only "there is no such module" means "no
provider": any other failure of that import is not caught, a module the provider itself imports
and which is missing included. A provider that is there and broken must stop the start, not
silently take its tools out of every request.
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


@dataclass(frozen=True)
class Provider:
    """What a provider module registers.

    `server_name`: what every backend is told to call the server. `tool_names`: its tools, by
    their own names. `key_file_name`: the file the provider needs, looked for in the Bot's
    configuration directory. `declaration(key file)`: how a backend starts the server over
    stdio, `{"command", "args", "env"}` in that order, or None while it is not offered (the
    file is not there). `request_digest()`: a short digest of what of the server reaches a
    model's request (its tools as it lists them), for the keepalive fingerprint."""
    server_name: str
    tool_names: tuple[str, ...]
    key_file_name: str
    declaration: Callable[[Path | None], dict[str, Any] | None]
    request_digest: Callable[[], str]


PROVIDER_MODULE = "extra_mcp_provider"

_registered: Provider | None = None
_looked = False


def register(provider: Provider) -> None:
    """Called by the provider module as it is imported. There is one server: a second, different
    provider is an error; the same one again changes nothing."""
    global _registered
    if _registered is None:
        _registered = provider
    elif _registered != provider:
        raise RuntimeError(f"the extra MCP server already has a provider ({_registered.server_name!r}); a second one "
                           f"({provider.server_name!r}) cannot be registered: only {PROVIDER_MODULE} registers, once")


def provider() -> Provider | None:
    """The provider this tree has, or None."""
    global _looked
    if not _looked:
        name = f"{__name__.rpartition('.')[0]}.{PROVIDER_MODULE}"
        try:
            importlib.import_module(name)
        except ModuleNotFoundError as missing:
            if missing.name != name:
                raise
        _looked = True
    return _registered


def key_file(config_dir: Path) -> Path | None:
    """Where the provider's key file is looked for: under its own name in `config_dir`."""
    found = provider()
    return None if found is None else Path(config_dir) / found.key_file_name


def declaration(key: Path | None) -> dict[str, Any] | None:
    """How a backend starts the server (`command`, `args`, `env`), or None: not offered now —
    there is no provider, or its key file is not there."""
    found = provider()
    return None if found is None else found.declaration(key)


def offered(key: Path | None) -> bool:
    """Is the server handed to a CLI started now?"""
    return declaration(key) is not None


def server_name() -> str | None:
    found = provider()
    return None if found is None else found.server_name


def tool_names() -> tuple[str, ...]:
    """The server's tools by their own names."""
    found = provider()
    return () if found is None else tuple(found.tool_names)


def claude_tool_names() -> tuple[str, ...]:
    """The tools as Claude Code names them: `mcp__<server>__<tool>`."""
    found = provider()
    return () if found is None else tuple(f"mcp__{found.server_name}__{name}" for name in found.tool_names)


def is_claude_tool(name: str) -> bool:
    """A Claude Code tool name under this server, whichever tool: `mcp__<server>__…`."""
    found = provider()
    return found is not None and name.startswith(f"mcp__{found.server_name}__")


def agy_tool_names() -> frozenset[str]:
    """The tools as agy names them when it loads them up front: `mcp_<server>_<tool>`."""
    found = provider()
    return frozenset() if found is None else frozenset(f"mcp_{found.server_name}_{name}" for name in found.tool_names)


def request_digest() -> str | None:
    """The provider's digest of what of its server reaches a model's request; None without a provider."""
    found = provider()
    return None if found is None else found.request_digest()
