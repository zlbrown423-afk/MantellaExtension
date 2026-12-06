"""Scripted weeks for checking the rules without the game (``python -m livingworld.governance.dev scenario``).

Each scenario builds a fresh in-memory world (the player, the court officials, Whiterun's townsfolk), appoints the
player, then plays out days with a policy for every petition that reaches the desk. Tests assert the outcomes:
a careful clerk is commended and trusted with more, a reckless one drains the treasury and is suspended, an absent
one lets petitions lapse and is warned, and the world runs without any clerk at all.
"""
from __future__ import annotations

from typing import Callable

from livingworld.governance import core
from livingworld.governance import data as D
from livingworld.governance import decisions as DC
from livingworld.governance import invariants as INV
from livingworld.governance import petitions as P
from livingworld.governance import post as POST
from livingworld.governance import tick as TK
from livingworld.governance import treasury as T
from livingworld.store.world_store import WorldStore

START = 10.0


def _npc(db, base_id: str, name: str, player: bool = False) -> int:
    return db.execute("INSERT INTO npc (plugin, base_form_id, ref_form_id, display_name, is_player, created_gt)"
                      " VALUES ('Skyrim.esm', ?, NULL, ?, ?, 0)", (base_id, name, int(player))).lastrowid


def world(db, jarl_regard: float = 0.3, townsfolk: int = 6, camp: str | None = None) -> dict[str, int]:
    ids = {"player": _npc(db, "0x00000007", "Zachary", player=True)}
    for role, o in D.officials().items():
        ids[role] = _npc(db, o.base_id, o.name)
        start = jarl_regard if role == "jarl" else 0.15
        db.execute("INSERT INTO relationship (from_id, to_id, status, trust, affinity, respect, updated_gt)"
                   " VALUES (?,?,'acquaintance',?,?,?,0)", (ids[role], ids["player"], start, start, start))
    cid = db.execute("INSERT INTO community (key, name, kind, location) VALUES (?,?,?,?)",
                     (D.community_key(), "Whiterun", "settlement", "Whiterun")).lastrowid
    for i in range(townsfolk):
        n = _npc(db, f"0x00F0{i:04X}", f"Townsperson {i + 1}")
        db.execute("INSERT INTO membership (npc_id, community_id, influence) VALUES (?,?,?)", (n, cid, 1.0))
        db.execute("INSERT INTO relationship (from_id, to_id, status, trust, affinity, respect, updated_gt)"
                   " VALUES (?,?,'acquaintance',0.05,0.05,0.05,0)", (n, ids["player"]))
    if camp:
        db.execute("INSERT INTO territory_change (timeline_id, site_key, kind, owner_before, owner_after, strength, held_since,"
                   " source, game_time) VALUES (1, ?, 'occupied', 'unoccupied', 'bandit', 4, 1.0, 'admin', 1.0)", (camp,))
    return ids


def careful(db, p: P.Petition, gt: float) -> None:
    """Grants what the clerk may afford and the reserve allows; refers the rest when the treasury is healthy."""
    player = core.player_id(db)
    affordable = [o for o in p.options if 0 < o["cost"] and DC.authorise(db, p, o["key"], player).allowed]
    if T.reserve_weeks(db, gt) > 5 and affordable:
        DC.player_decides(db, p, affordable[0]["key"], gt)
    elif T.reserve_weeks(db, gt) > 6 and any(o["cost"] > 0 for o in p.options):
        DC.refer(db, p, next(o for o in p.options if o["cost"] > 0)["key"], gt)
    else:
        cheap = min(p.options, key=lambda o: o["cost"])
        DC.player_decides(db, p, cheap["key"], gt)


def reckless(db, p: P.Petition, gt: float) -> None:
    """Spends on everything, referring whatever is over the limit with the costliest option."""
    costliest = max(p.options, key=lambda o: o["cost"])
    ok, _ = DC.player_decides(db, p, costliest["key"], gt)
    if not ok:
        DC.refer(db, p, costliest["key"], gt)


def absent(db, p: P.Petition, gt: float) -> None:
    """Never decides anything."""


def miser(db, p: P.Petition, gt: float) -> None:
    """Refuses or delays everything."""
    DC.player_decides(db, p, min(p.options, key=lambda o: o["cost"])["key"], gt)


SCENARIOS: dict[str, tuple[str, Callable | None, dict]] = {
    "careful": ("decides on time, spends within means", careful, {}),
    "reckless": ("spends on everything, wants the Jarl to pay the rest", reckless, {"opening": 1900}),
    "absent": ("holds the post but never decides", absent, {}),
    "miser": ("refuses everything", miser, {}),
    "no_clerk": ("nobody holds the post: the steward runs the court", None, {}),
}


def play(name: str, days: int = 56, out: Callable[[str], None] | None = None, camp: str | None = "halted_stream_camp") -> dict:
    about, policy, opts = SCENARIOS[name]
    store = WorldStore(":memory:")
    with store.transaction() as db:
        ids = world(db, camp=camp)
        TK.catch_up(db, START + 0.5)
        if "opening" in opts:   # start poorer: one adjustment on the court's purse
            from livingworld.civic import ledger
            T.tag(db, ledger.record(db, T.purse(), opts["opening"] - T.balance(db), "adjustment", START + 0.5,
                                    None, "scenario start"), "other", "scenario")
        if policy is not None:
            POST.appoint(db, ids["player"], START + 0.5)
        for d in range(1, days + 1):
            gt = START + d + 0.25
            if policy is not None:
                for p in P.waiting(db, ("open",)):
                    policy(db, p, gt)
            r = TK.catch_up(db, START + d + 0.5)
            for line in r.reviews:
                if out:
                    out(f"  {line}")
        post = POST.post(db, ids["player"])
        bands = [r[0] for r in db.execute("SELECT band FROM v_admin_standing ORDER BY week")]
        result = {"scenario": name, "about": about, "treasury": T.balance(db), "post": post.status, "limit": post.limit,
                  "bands": bands,
                  "decided": dict(db.execute("SELECT role, COUNT(*) FROM v_gov_decision GROUP BY role").fetchall()),
                  "petitions": db.execute("SELECT COUNT(*) FROM v_petition").fetchone()[0],
                  "warned": db.execute("SELECT COUNT(*) FROM v_visible_event WHERE type = 'gov.warning'").fetchone()[0],
                  "problems": INV.check(db)}
        if out:
            out(f"{name}: {about} -> {result}")
        return result
