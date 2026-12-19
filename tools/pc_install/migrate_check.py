"""Migration dry run on a COPY of one Living World database (run by install.py, not by hand).

Usage: python migrate_check.py --tree <new MantellaExtension folder> --db <copy.sqlite>

Opens the copy with the NEW tree's ``WorldStore`` (which applies every pending migration), then checks
the result and prints one JSON object on stdout:

    {"ok": bool, "before": int, "after": int, "expected": int, "integrity": "ok",
     "lost": {...}, "grew": {...}, "new_tables": [...], "error": str|null}

``ok`` is false when a migration raised, ``PRAGMA integrity_check`` is not ``ok``, the schema version
is not the newest migration in the tree, or a table that existed before lost rows or disappeared.
Only the copy is ever opened. The pre-migration backup is switched off (the copy is the backup).
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys


def _counts(path: str) -> tuple[int, dict[str, int]]:
    conn = sqlite3.connect(path)
    try:
        names = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        counts = {}
        for name in names:
            try:
                counts[name] = conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
            except sqlite3.DatabaseError:
                counts[name] = -1  # virtual tables whose module is missing here
        version = 0
        if "schema_version" in counts:
            version = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_version").fetchone()[0]
        return version, counts
    finally:
        conn.close()


def _integrity(path: str) -> str:
    conn = sqlite3.connect(path)
    try:
        return "; ".join(r[0] for r in conn.execute("PRAGMA integrity_check"))
    finally:
        conn.close()


def check(tree: str, db: str) -> dict:
    os.environ["MANTELLA_LW_MIGRATION_BACKUP"] = "0"
    sys.path.insert(0, os.path.abspath(tree))
    result = {"ok": False, "db": db, "error": None, "lost": {}, "grew": {}, "new_tables": []}
    before, counts_before = _counts(db)
    result["before"] = before
    try:
        from livingworld.store import world_store  # imported from the new tree
        result["expected"] = max((v for v, _ in world_store._migration_files()), default=0)
        store = world_store.WorldStore(db)
        store.close()
    except Exception as exc:  # noqa: BLE001 - report every failure as data
        result["error"] = f"{type(exc).__name__}: {exc}"
        result.setdefault("expected", None)
        result["after"] = _counts(db)[0]
        result["integrity"] = _integrity(db)
        return result
    after, counts_after = _counts(db)
    result["after"] = after
    result["integrity"] = _integrity(db)
    for name, n in counts_before.items():
        m = counts_after.get(name)
        if m is None:
            result["lost"][name] = f"{n} -> table gone"
        elif m < n:
            result["lost"][name] = f"{n} -> {m}"
        elif m > n and name != "schema_version":
            result["grew"][name] = f"{n} -> {m}"
    result["new_tables"] = sorted(set(counts_after) - set(counts_before))
    result["ok"] = (result["integrity"] == "ok" and not result["lost"]
                    and after == result["expected"])
    if after != result["expected"]:
        result["error"] = f"schema version {after} after migrating, newest migration is {result['expected']}"
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tree", required=True)
    ap.add_argument("--db", required=True)
    args = ap.parse_args(argv)
    res = check(args.tree, args.db)
    print(json.dumps(res))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
