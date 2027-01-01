
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from coding_wand import extra_mcp

SERVER = "atlas"
TOOLS = ("atlas_search", "atlas_fetch")
KEY_NAME = "atlas-key"
KEY_ENV = "ATLAS_KEY_FILE"
MODULE = "atlas_server"
DIGEST = "0a1b2c3d4e5f6071"


def declaration(path: Path | None) -> dict[str, Any] | None:
    if path is None:
        return None
    try:
        if not path.is_file() or path.stat().st_size == 0:
            return None
    except OSError:
        return None
    return {"command": sys.executable, "args": ["-m", MODULE], "env": {"PYTHONPATH": "/made/up", KEY_ENV: str(path)}}


PROVIDER = extra_mcp.Provider(server_name=SERVER, tool_names=TOOLS, key_file_name=KEY_NAME,
                              declaration=declaration, request_digest=lambda: DIGEST)


def install(case: unittest.TestCase, provider: extra_mcp.Provider | None = PROVIDER) -> None:
    patcher = mock.patch.object(extra_mcp, "provider", return_value=provider)
    patcher.start()
    case.addCleanup(patcher.stop)


def key_in(directory: Path) -> Path:
    path = Path(directory) / KEY_NAME
    path.write_text("made-up-key\n", encoding="utf-8")
    return path
