"""Review tool for the enforcement rules: ``python -m livingworld.enforce.dev <command>``.

* ``check``: validate the shipped data (rules, convictions, the two new offences).
* ``demo``: run the Mjoll and Mercer scenario's three variants on a throwaway in-memory database and print each
  decision, belief and ruling with its reasons.
* ``show --db PATH [--encounter N | --decision N | --ledger]``: print rows from a world database, opened READ-ONLY
  (never migrated, never written).
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys


def _print_decision(d: dict) -> None:
    print(f"  outcome {d['outcome']} (force cap {d['force_cap']}); willingness {d['willingness']} ({d['band']}); "
          f"belief {d['belief']['value']} ({d['belief']['basis']})")
    for r in d.get("reasons") or []:
        print(f"    - {r}")
    for p in d.get("provisional") or []:
        print(f"    provisional: {p['missing']} -> {p['policy']}")


def demo() -> int:
    from livingworld.enforce import belief as B, conscience as K, encounter as E, legitimacy as L, warrants as WR
    from livingworld.store.world_store import WorldStore
    store = WorldStore(":memory:")
    with store.transaction() as db:
        def npc(name, player=False):
            return db.execute("INSERT INTO npc (plugin, base_form_id, display_name, is_player, created_gt) VALUES"
                              " ('Skyrim.esm', ?, ?, ?, 0)", (f"0x{abs(hash(name)) % 0xFFFFFF:08X}", name, int(player))).lastrowid
        player, mjoll, mercer = npc("Zachary Lex", True), npc("Mjoll the Lioness"), npc("Mercer Frey")
        db.execute("INSERT INTO relationship (from_id, to_id, status, trust, affinity, updated_gt) VALUES (?,?,'friend',0.6,0.6,0)",
                   (mjoll, player))
        print("1. No warrant, no authority, Mercer not hostile:")
        d = K.judge(db, mjoll, mercer, player, 10.0, action="attack", in_service=True, hold="The Rift")
        _print_decision(K.as_dict(d))
        st = E.open_encounter(db, player, mercer, 10.0, hold="The Rift")
        print(f"  legal ruling on the order: {st.demand.ruling} ({st.demand.failed_test}): {'; '.join(st.demand.reasons)}")
        print("2. A Rift warrant Mjoll knows of, and the player holds a commission in the Rift:")
        L.grant_commission(db, player, "The Rift", "written", 10.0, reason="demo")
        w = WR.issue(db, mercer, "The Rift", "theft", 10.0, basis="court", reason="demo", issued_by_id=player)
        WR.knows(db, w.warrant_id, mjoll, 10.0, how="told", told_by_id=player)
        d = K.judge(db, mjoll, mercer, player, 10.1, action="arrest", in_service=True, hold="The Rift", authority_known=True)
        _print_decision(K.as_dict(d))
        st = E.open_encounter(db, player, mercer, 10.1, hold="The Rift")
        print(f"  legal ruling on the arrest: {st.demand.ruling}: {'; '.join(st.demand.reasons)}")
        print("3. Mercer attacking the player (Blindsighted):")
        d = K.judge(db, mjoll, mercer, player, 10.2, action="attack", in_service=True, hold="The Rift",
                    situation={"target_attacking_player": True, "attack_deadly": True},
                    belief_items=[B.Item(B.THREAT_ATTACK, 1.0, "situation:attack", deadly=True)])
        _print_decision(K.as_dict(d))
    return 0


def show(path: str, encounter: int | None, decision: int | None, ledger: bool) -> int:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    if encounter is not None:
        for r in conn.execute("SELECT * FROM v_arrest WHERE encounter_id = ?", (encounter,)):
            print(dict(r))
        for r in conn.execute("SELECT seq, kind, actor_id, resistance, armed, force, provisional_json FROM v_arrest_step"
                              " WHERE encounter_id = ? ORDER BY seq", (encounter,)):
            print("  step", dict(r))
        for r in conn.execute("SELECT * FROM v_force_ruling WHERE encounter_id = ?", (encounter,)):
            print("  ruling", dict(r))
    if decision is not None:
        for r in conn.execute("SELECT * FROM v_order_decision WHERE decision_id = ?", (decision,)):
            r = dict(r)
            r["factors_json"] = json.loads(r["factors_json"])
            print(json.dumps(r, indent=1))
    if ledger:
        for r in conn.execute("SELECT * FROM v_bounty_entry ORDER BY game_time, entry_id"):
            print(dict(r))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m livingworld.enforce.dev")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    sub.add_parser("demo")
    sp = sub.add_parser("show")
    sp.add_argument("--db", required=True)
    sp.add_argument("--encounter", type=int)
    sp.add_argument("--decision", type=int)
    sp.add_argument("--ledger", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "check":
        from livingworld.enforce import config as C
        from livingworld.law import code as LC
        problems = C.validate() + LC.validate()
        for p in problems:
            print("problem:", p)
        print("enforcement data OK" if not problems else f"{len(problems)} problem(s)")
        return 1 if problems else 0
    if a.cmd == "demo":
        return demo()
    return show(a.db, a.encounter, a.decision, a.ledger)


if __name__ == "__main__":
    sys.exit(main())
