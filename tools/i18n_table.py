#!/usr/bin/env python3
"""Maintain src/coding_wand/i18n_en.py: report gaps, or apply additions/removals.

  .venv/bin/python tools/i18n_table.py            list templates without English, and stale entries
  .venv/bin/python tools/i18n_table.py FILE.py    FILE defines ADD = {zh: en}; stale entries are dropped

The table keeps its order; new entries go at the end. tests/test_i18n.py is the check.
"""
from __future__ import annotations

import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

import test_i18n
from coding_wand.i18n_en import EN

TABLE = ROOT / "src" / "coding_wand" / "i18n_en.py"


def main() -> int:
    used = test_i18n._all_templates()
    stale = [key for key in EN if key not in used]
    missing = [(where, key) for key, where in sorted(used.items(), key=lambda kv: kv[1]) if key not in EN]
    if len(sys.argv) < 2:
        for where, key in missing:
            print(f"missing {where}\t{key!r}")
        for key in stale:
            print(f"stale\t{key[:80]!r}")
        return 1 if missing or stale else 0
    additions = runpy.run_path(sys.argv[1])["ADD"]
    table = {key: value for key, value in EN.items() if key in used}
    table.update(additions)
    head = TABLE.read_text(encoding="utf-8").split("EN: dict[str, str] = {", 1)[0]
    body = "".join(f"    {key!r}:\n        {value!r},\n" for key, value in table.items())
    TABLE.write_text(head + "EN: dict[str, str] = {\n" + body + "}\n", encoding="utf-8")
    print(f"{len(additions)} added, {len(stale)} stale removed, {len(table)} entries")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
