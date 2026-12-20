"""Bystanders at an arrest: at most three are judged, with the same belief function as followers.

Each bystander's belief is about the ARREST (belief.py, action 'arrest'), from what they know: a warrant they know of,
a crime they saw, rumours, the suspect's known group. Whether they know the enforcer has authority: a guard of the
hold (uniform) is visible authority; a commission is not visible, so it is unknown unless they know of it.

Outcome, first that applies:

1. on duty in that hold's law (a guard of the hold) and belief justified -> assist_enforcer;
2. bonded to the suspect (0.50 or more, family or partner, or the same group) and belief doubtful or wrong
   -> defend_suspect;
3. lawful-minded (a guard, or lawful in the convictions file) and the arrest or any force in it was ruled unlawful or
   excessive -> report;
4. otherwise stay_out.

More than three bystanders: the three with the strongest tie to the scene (duty, then bond to either party) are judged;
ties are broken by an order seeded on the encounter, so a rerun picks the same three.
"""
from __future__ import annotations

import json
import random

from livingworld.enforce import belief as B, config as C, legitimacy as L
from livingworld.store.minors import is_child


def _bond(db, a: int, b: int) -> tuple[float, bool]:
    r = db.execute("SELECT trust, affinity, kinship, status FROM v_relationship WHERE from_id = ? AND to_id = ?",
                   (a, b)).fetchone()
    if r is None:
        return 0.0, False
    family = bool(r["kinship"]) or r["status"] in ("spouse", "partner")
    return (1.0 if family else C.r3(0.5 * max(0.0, r["trust"]) + 0.5 * max(0.0, r["affinity"]))), family


def _name(db, n: int) -> str | None:
    r = db.execute("SELECT display_name FROM npc WHERE npc_id = ?", (n,)).fetchone()
    return r[0] if r else None


def judge(db, encounter_id: int, bystanders: list[int], gt: float) -> list[dict]:
    from livingworld.enforce import encounter as E
    st = E.load(db, encounter_id)
    cfg = C.rules()["intervention"]
    people = [b for b in dict.fromkeys(bystanders) if b not in (st.enforcer_id, st.suspect_id) and not is_child(db, b)]
    rng = random.Random(f"enforce:{encounter_id}")
    tiebreak = {b: rng.random() for b in sorted(people)}

    def tie(b: int) -> tuple:
        duty = 1.0 if L.authority(db, b, st.hold, gt) else 0.0
        return (-duty, -max(_bond(db, b, st.suspect_id)[0], _bond(db, b, st.enforcer_id)[0]), tiebreak[b])
    chosen = sorted(people, key=tie)[: cfg["max_bystanders"]]
    rulings = [r["ruling"] for r in E.rulings(db, encounter_id)]
    bad_force = any(r in (L.UNLAWFUL, L.EXCESSIVE) for r in rulings)
    visible_authority = st.authority in ("hold_guard", "guard_service")
    sus_groups = set(C.person(_name(db, st.suspect_id)).get("groups") or [])
    out = []
    for b in chosen:
        on_duty = L.authority(db, b, st.hold, gt) in ("hold_guard", "guard_service")
        knows_commission = on_duty and (st.authority or "").startswith("commission")   # guards know their hold's commissions
        auth_known: bool | None = True if (visible_authority or knows_commission) else (False if st.authority is None else None)
        items = B.gather(db, b, st.suspect_id, gt, hold=st.hold)
        bl = B.evaluate("arrest", items, authority_known=auth_known)
        bond, family = _bond(db, b, st.suspect_id)
        my = C.person(_name(db, b))
        same_group = bool(sus_groups & set(my.get("groups") or []))
        bonded = bond >= cfg["bond_defend_min"] or family or same_group
        lawful_minded = on_duty or bool(my.get("lawful"))
        reasons = [f"belief about the arrest: {bl.value} ({bl.basis})"]
        if on_duty and bl.value == "justified":
            outcome = "assist_enforcer"
            reasons.append("serves the hold's law")
        elif bonded and bl.value in ("doubtful", "wrong"):
            outcome = "defend_suspect"
            reasons.append("bonded to the suspect" if not same_group else "of the suspect's group")
        elif lawful_minded and (st.demand.ruling == L.UNLAWFUL or bad_force):
            outcome = "report"
            reasons.append("saw unlawful or excessive force")
        else:
            outcome = "stay_out"
        tl = db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]
        iid = db.execute("INSERT INTO intervention (timeline_id, encounter_id, bystander_id, belief, belief_basis, outcome,"
                         " reasons_json, game_time) VALUES (?,?,?,?,?,?,?,?)",
                         (tl, encounter_id, b, bl.value, bl.basis, outcome, json.dumps(reasons), gt)).lastrowid
        out.append({"intervention_id": iid, "bystander_id": b, "belief": bl.value, "outcome": outcome, "reasons": reasons})
    return out
