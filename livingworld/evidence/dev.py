"""Developer-only investigation tools. Never reachable from the game or from conversation.

Run on the PC with the game's database, while the Mantella server is NOT running:

    python -m livingworld.evidence.dev --db "<world>.sqlite" list
    python -m livingworld.evidence.dev --db ... show 3                     (parties, exhibits, support per element)
    python -m livingworld.evidence.dev --db ... open murder "Deaths at the docks" --jurisdiction "The Rift"
            [--location Riften] [--suspect "Maven Black-Briar" | --suspect "a stranger in dark clothes"]
            [--investigator "Mjoll the Lioness" | --investigator player] [--official player --note "deputised by Laila"]
    python -m livingworld.evidence.dev --db ... investigate 3 --by player [--force-authority]
    python -m livingworld.evidence.dev --db ... party 3 witness "Grelka"
    python -m livingworld.evidence.dev --db ... review 3 [--force]
    python -m livingworld.evidence.dev --db ... catch-up

"Now" is the latest game time in the database unless ``--now`` is given. Everything is written on the active save
timeline, so loading an older save undoes it like anything else. Nothing here adds an exhibit: evidence comes from
what people say and what the game saw.
"""
from __future__ import annotations

import argparse
import sys

from livingworld.evidence import records as R, review as RV, support as SU
from livingworld.store.world_store import WorldStore
from livingworld.work.dev import _name, _npc, _player, server_running


def _now(db, given: float | None) -> float:
    if given is not None:
        return given
    return db.execute("SELECT MAX(gt) FROM (SELECT MAX(game_time) AS gt FROM world_event UNION ALL"
                      " SELECT MAX(game_time) FROM utterance)").fetchone()[0] or 0.0


def _who(db, name: str) -> int:
    if name.strip().lower() == "player":
        p = _player(db)
        if p is None:
            raise SystemExit("No player in this database yet.")
        return p
    return _npc(db, name)


def run(argv: list[str], out=print) -> int:
    p = argparse.ArgumentParser(prog="python -m livingworld.evidence.dev", description=__doc__.split("\n\n")[0])
    p.add_argument("--db", required=True)
    p.add_argument("--now", type=float)
    p.add_argument("--force", action="store_true", help="write even if a Mantella server seems to be running")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    sub.add_parser("show").add_argument("matter", type=int)
    o = sub.add_parser("open"); o.add_argument("offense"); o.add_argument("title")
    o.add_argument("--jurisdiction"); o.add_argument("--location"); o.add_argument("--suspect", action="append", default=[])
    o.add_argument("--investigator"); o.add_argument("--official"); o.add_argument("--note", default="")
    i = sub.add_parser("investigate"); i.add_argument("matter", type=int); i.add_argument("--by", required=True)
    i.add_argument("--force-authority", action="store_true")
    pa = sub.add_parser("party"); pa.add_argument("matter", type=int)
    pa.add_argument("role", choices=R.ROLES); pa.add_argument("who"); pa.add_argument("--note", default="")
    rv = sub.add_parser("review"); rv.add_argument("matter", type=int); rv.add_argument("--force", action="store_true")
    sub.add_parser("catch-up")
    args = p.parse_args(argv)
    writes = args.cmd not in ("list", "show")
    if writes and not args.force and server_running():
        out("The Mantella server seems to be running (port 4999). Stop it first, or pass --force.")
        return 2
    store = WorldStore(args.db)
    try:
        with (store.transaction() if writes else store.reading()) as db:
            return _dispatch(db, args, _now(db, args.now), out)
    finally:
        store.close()


def _show(db, matter_id: int, out) -> None:
    m = R.get(db, matter_id)
    if m is None:
        raise SystemExit(f"No matter {matter_id} on this timeline.")
    out(f"#{m.matter_id} {m.title} ({m.offense.name}), {m.status}"
        + (f", until day {m.until_gt:.2f}" if m.until_gt is not None else "") + f", {m.jurisdiction or 'no hold'}")
    for p in R.parties(db, matter_id):
        out(f"  {p.role:<12} {_name(db, p.npc_id) if p.npc_id is not None else p.description}"
            + (f" ({p.interest_note})" if p.interest_note else ""))
    for e in R.exhibits(db, matter_id):
        out(f"  exhibit {e.exhibit_id}: {e.cls} from {_name(db, e.source_id) if e.source_id else e.source_desc},"
            f" root {e.root_key}{'' if e.root_known else ' (unknown)'}, {e.standing}: \"{e.statement}\"")
        for el, facet, bearing, weight in R.bearings(db, e.exhibit_id):
            out(f"      {bearing} {el} ({facet}) up to {weight:.2f}")
    for s in SU.all_support(db, matter_id):
        out(f"  {s.element_key:<20} {s.status:<12} support {s.support:.2f} contra {s.contradiction:.2f}"
            f" roots {len(s.roots)}")
    for c in R.changes(db, matter_id):
        out(f"  day {c['game_time']:.2f} {c['kind']:<13} {c['status']:<22} {c['reason']}")


def _dispatch(db, args, now: float, out) -> int:
    cmd = args.cmd
    if cmd == "list":
        for m in R.matters(db):
            out(f"#{m.matter_id} {m.status:<22} {m.offense_key:<18} {m.title}")
        return 0
    if cmd == "show":
        _show(db, args.matter, out)
        return 0
    if cmd == "open":
        suspects = []
        for s in args.suspect:
            try:
                suspects.append(_npc(db, s))
            except SystemExit:
                suspects.append(s)   # someone not yet known: a description
        m = R.open_matter(db, args.offense, args.title, now, opened_from="admin", jurisdiction=args.jurisdiction,
                          location=args.location, suspects=suspects, reason="developer opened")
        if args.official:
            R.add_party(db, m.matter_id, "official", now, npc_id=_who(db, args.official), interest_note=args.note)
        if args.investigator:
            who = _who(db, args.investigator)
            R.add_party(db, m.matter_id, "investigator", now, npc_id=who)
            RV.investigate(db, m.matter_id, who, now, authority="developer", check_authority=False)
        _show(db, m.matter_id, out)
        return 0
    if cmd == "investigate":
        RV.investigate(db, args.matter, _who(db, args.by), now, authority="developer",
                       check_authority=not args.force_authority)
        _show(db, args.matter, out)
        return 0
    if cmd == "party":
        R.add_party(db, args.matter, args.role, now, npc_id=_who(db, args.who), interest_note=args.note)
        _show(db, args.matter, out)
        return 0
    if cmd == "review":
        out(RV.review(db, args.matter, now, force=args.force))
        return 0
    if cmd == "catch-up":
        for matter_id, status in RV.catch_up(db, now):
            out(f"#{matter_id}: {status}")
        return 0
    return 1


def main() -> None:
    sys.exit(run(sys.argv[1:]))


if __name__ == "__main__":
    main()
