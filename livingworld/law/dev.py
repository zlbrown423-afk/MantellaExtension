"""Developer tool for the legal code (J1). Read-only: it never writes to a world database.

    python -m livingworld.law.dev validate
    python -m livingworld.law.dev code --hold "The Rift" [--at 120] [--db World.sqlite]
    python -m livingworld.law.dev offense bribery
    python -m livingworld.law.dev bench --hold "The Rift" [--db World.sqlite]
    python -m livingworld.law.dev lines --hold "The Rift" --say "Is it a crime to bribe a guard?" [--tier 0..3]

Without ``--db`` it uses a fresh in-memory world, which shows the law as a new game starts.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys

from livingworld.law import code as LC
from livingworld.law import literacy as LIT
from livingworld.law import offices as OF


def _open(path: str | None):
    if path:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        return conn
    from livingworld.store.world_store import WorldStore
    store = WorldStore(":memory:")
    return store._conn


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m livingworld.law.dev")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("validate")
    c = sub.add_parser("code")
    c.add_argument("--hold", required=True)
    c.add_argument("--at", type=float, default=1.0e9)
    c.add_argument("--db")
    o = sub.add_parser("offense")
    o.add_argument("key")
    b = sub.add_parser("bench")
    b.add_argument("--hold", required=True)
    b.add_argument("--db")
    li = sub.add_parser("lines")
    li.add_argument("--hold", required=True)
    li.add_argument("--say", required=True)
    li.add_argument("--tier", type=int, choices=(0, 1, 2, 3))
    li.add_argument("--db")
    a = ap.parse_args(argv)

    if a.cmd == "validate":
        problems = LC.validate() + OF.validate() + LIT.validate()
        for p in problems:
            print(p)
        print("law data OK" if not problems else f"{len(problems)} problem(s)")
        return 1 if problems else 0
    if a.cmd == "offense":
        off = LC.offense(a.key)
        if off is None:
            print(f"no offense {a.key!r}")
            return 1
        print(f"{off.name} ({off.key}), {off.severity} {LC.severity_info(off.severity)['name']}, forum {off.forum}")
        print(f"  {off.public}")
        for e in off.elements:
            print(f"  - [{e.facet}] {e.key}: {e.text}" + ("  (aggravates only)" if e.aggravating_only else ""))
        print(f"  defenses: {', '.join(off.defenses) or 'none'}")
        print(f"  penalties: {off.penalties}")
        if off.note:
            print(f"  note: {off.note}")
        return 0
    db = _open(getattr(a, "db", None))
    hold = next((h for h in LC.holds() if h.lower() == a.hold.lower()), None)
    if hold is None:
        print(f"unknown hold {a.hold!r}; known: {', '.join(LC.holds())}")
        return 1
    if a.cmd == "code":
        law = LC.in_force(db, hold, a.at)
        print(f"{hold}: {law.code.name} ({law.allegiance}), version {law.version}")
        for cat, label in LC.categories().items():
            keys = [o for o in law.offenses.values() if o.category == cat]
            if keys:
                print(f"  {label}: " + ", ".join(f"{o.key} {o.severity}" for o in keys))
        return 0
    if a.cmd == "bench":
        for h in OF.bench(db, hold):
            where = "off-screen" if h.offscreen else (f"npc {h.npc_id}" if h.npc_id else "not met yet")
            print(f"  {h.office.title}: {h.name} [{h.status}, {where}]")
        return 0
    if a.cmd == "lines":
        found = LIT.topics_in(a.say)
        if not found:
            print("(the words touch no law topic: no lines)")
            return 0
        tiers = [a.tier] if a.tier is not None else [0, 1, 2, 3]
        for t in tiers:
            print(f"tier {t} ({LIT._data()['tiers'][str(t)]}), topic {found[0]}:")
            for line in LIT.lines_at(db, t, "Someone", hold, found[0], 1.0e9):
                print(f"  - {line}")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
