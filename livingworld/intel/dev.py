"""Read-only journal of a network for a database copy: python -m livingworld.intel.dev <db> [network] [--tick GT]

Prints the seats and their holders, every item with its status and sources, routes, orders and reports. With
--tick it works the due periods first, on the copy you name. Never point it at the live database while the game
or Mantella runs: --tick writes.
"""
from __future__ import annotations

import argparse

from livingworld.intel import config as C, directives as D, records as R, reports as RP, seats as S, tick as T
from livingworld.store.world_store import WorldStore


def journal(db, net: C.Network) -> list[str]:
    ch = S.chart(db, net)
    out = [f"== {net.name} =="]
    for s in net.seats:
        out.append(f"  {s.key:<11} {s.title:<28} {', '.join(S.name(db, h) for h in ch[s.key]) or '(vacant)'}")
    out.append("-- items --")
    for it in reversed(R.items(db, net.key, limit=500)):
        out.append("  " + R.describe(db, it) + f" holders: {', '.join(S.name(db, h) for h in R.holders_of(db, it.intel_id))}")
    out.append("-- orders --")
    for d in D.directives(db, net.key):
        out.append(f"  #{d.directive_id} [{d.category}] {d.summary} by {S.name(db, d.proposed_by)}: "
                   f"{D.state(db, d.directive_id)}")
    out.append("-- reports --")
    for r in db.execute("SELECT * FROM v_report WHERE net_key = ? ORDER BY created_gt", (net.key,)):
        out.append(f"  report #{r['report_id']} (day {RP.day_of(r['created_gt'])}):\n    " + r["text"].replace("\n", "\n    "))
    return out


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("db")
    ap.add_argument("network", nargs="?", default="riften")
    ap.add_argument("--tick", type=float, default=None, help="work due periods up to this game time first (writes)")
    a = ap.parse_args(argv)
    store = WorldStore(a.db)
    net = C.by_key(a.network)
    if net is None:
        raise SystemExit(f"no network {a.network!r}")
    with store.transaction() as db:
        if a.tick is not None:
            T.catch_up(db, a.tick, budget_s=60)
        print("\n".join(journal(db, net)))


if __name__ == "__main__":
    main()
