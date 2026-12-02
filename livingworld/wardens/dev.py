"""Developer-only Wardens tools. Never reachable from the game.

    python -m livingworld.wardens.dev plan [--count N]                 who would stand where (no database)
    python -m livingworld.wardens.dev --db "<world>.sqlite" status     the detachments in that save's timeline

Run with the Mantella server NOT running. Opened read-only (no migration runs). Deploying goes through the game ("debug wardens deploy") so it
lands on the right save timeline.
"""
from __future__ import annotations

import argparse
import sys

from livingworld.wardens import config, debug as WD, deploy as D


def run(argv: list[str], out=print) -> int:
    p = argparse.ArgumentParser(prog="python -m livingworld.wardens.dev", description=__doc__.split("\n\n")[0])
    p.add_argument("--db", help="path to the world's .sqlite file")
    sub = p.add_subparsers(dest="cmd", required=True)
    pl = sub.add_parser("plan")
    pl.add_argument("--count", type=int)
    pl.add_argument("--detachment", default="riften")
    sub.add_parser("status")
    a = p.parse_args(argv)
    if a.cmd == "plan":
        cfg = config.by_key(a.detachment)
        if cfg is None:
            p.error(f"no detachment {a.detachment!r}")
        for s in D.plan(cfg, a.count):
            out(f"{s.person.name:10} {s.post.name:24} {s.start:02d}:00-{s.end:02d}:00")
        return 0
    if not a.db:
        p.error("--db is needed for status")
    import pathlib
    import sqlite3
    # opened read-only on purpose: WorldStore would run pending migrations on a live save
    db = sqlite3.connect(pathlib.Path(a.db).resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        version = db.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
        if version is None or version < 35 or not db.execute(
                "SELECT 1 FROM schema_version WHERE version = 35").fetchone():
            out(f"this save has no Wardens tables yet (schema {version}); start the server once to upgrade it")
            return 1
        out(WD.status(db))
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
