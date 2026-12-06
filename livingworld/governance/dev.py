"""Developer tool (outside the game): ``python -m livingworld.governance.dev <command>``.

    validate                         check data/governance.json
    scenario [name|all] [--days N]   play scripted weeks in memory (careful, reckless, absent, miser, no_clerk)
    status <db.sqlite>               read-only status of a world database (never writes)
    check <db.sqlite>                read-only consistency check of a world database
    ledger <db.sqlite> [section]     the Court Ledger's pages, read-only
"""
from __future__ import annotations

import argparse
import sqlite3
import sys

from livingworld.governance import data as D
from livingworld.governance import invariants as INV
from livingworld.governance import ledger_book as LB
from livingworld.governance import scenarios as S
from livingworld.governance import tick as TK


def _readonly(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m livingworld.governance.dev")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("validate")
    sc = sub.add_parser("scenario")
    sc.add_argument("name", nargs="?", default="all")
    sc.add_argument("--days", type=int, default=56)
    for c in ("status", "check", "ledger"):
        p = sub.add_parser(c)
        p.add_argument("db")
        if c == "ledger":
            p.add_argument("section", nargs="?", default="all")
    a = ap.parse_args(argv)
    if a.cmd == "validate":
        problems = D.validate()
        print("\n".join(problems) if problems else "governance.json is sound")
        return 1 if problems else 0
    if a.cmd == "scenario":
        names = list(S.SCENARIOS) if a.name == "all" else [a.name]
        for n in names:
            S.play(n, a.days, out=print)
        return 0
    conn = _readonly(a.db)
    now = conn.execute("SELECT COALESCE(MAX(game_time), 0) FROM utterance").fetchone()[0]
    if a.cmd == "status":
        print(TK.status(conn, now))
    elif a.cmd == "check":
        problems = INV.check(conn)
        print("\n".join(problems) if problems else "consistent")
        return 1 if problems else 0
    else:
        print("\n\n".join(LB.pages(conn, now, a.section)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
