"""The legal ruling on an arrest and each use of force in it: four tests, the first to fail decides.

1. Authority: a guard of the hold, the player (or anyone) in guard service of that hold, or an active commission for
   the hold (a Warden inside the charter, a written commission, someone deputised). Without it, only stopping a crime
   in progress is allowed; an arrest fails.
2. Grounds: a live warrant in the hold that the enforcer knows of, or a crime the enforcer saw that its severity lets
   them arrest for without one. A grave crime (S4, S5) seen in progress may be stopped, but custody needs a warrant.
3. Procedure: a demand was made before force, unless the suspect had already begun an attack (R5, R6).
4. Proportion: the force used is at most what the force table allows at the moment the blow BEGAN (``force.py``).

Authority or grounds failing gives ``unlawful``; procedure or proportion failing gives ``excessive``. Force used back
against unlawful or excessive force is ``self_defence``. This ruling is the LEGAL judgement only: it never reads what
anyone believes or wants (conscience.py / belief.py), and nothing here writes a memory.

What a ruling feeds (evidence layer, migration 033):

* lawful: no assault matter may open from it; an assault matter that names the enforcer for this act gets an
  official-record exhibit contradicting its ``unjustified`` element;
* excessive: opens abuse_of_authority (an official) or assault, with the witnesses who saw it as firsthand exhibits;
* unlawful: opens unlawful_detention (custody without grounds or authority) or assault (force).
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field

from livingworld.enforce import config as C

logger = logging.getLogger(__name__)

LAWFUL, EXCESSIVE, UNLAWFUL, SELF_DEFENCE, NOTED = "lawful", "excessive", "unlawful", "self_defence", "noted"


@dataclass
class Ruling:
    ruling: str
    failed_test: str | None = None
    allowed_force: str | None = None
    used_force: str | None = None
    reasons: list[str] = field(default_factory=list)
    provisional: bool = False


def authority(db, enforcer_id: int, hold: str | None, now: float) -> str | None:
    """What authority ``enforcer_id`` holds in ``hold`` at ``now`` (None = none found)."""
    if not hold:
        return None
    row = db.execute("SELECT kind FROM v_commission WHERE holder_id = ? AND hold = ? AND status = 'active'"
                     " AND from_gt <= ? AND (until_gt IS NULL OR until_gt > ?) ORDER BY from_gt DESC LIMIT 1",
                     (enforcer_id, hold, now, now)).fetchone()
    if row:
        return f"commission:{row[0]}"
    try:
        from livingworld.guard import orgs as GO, profiles as GP, store as GS
        svc = GS.current(db, enforcer_id)
        org = GO.by_key(svc.org_key) if svc is not None else None
        if org is not None and org.hold == hold:
            return "guard_service"
        prof = GP.get(db, enforcer_id)
        org = GO.by_key(prof.org_key) if prof is not None else None
        if org is not None and org.hold == hold:
            return "hold_guard"
    except Exception:
        logger.exception("Living World enforce: could not read guard service; treating as no authority")
    return None


def grant_commission(db, holder_id: int, hold: str, kind: str, gt: float, *, reason: str,
                     granted_by_id: int | None = None, until_gt: float | None = None) -> int:
    from livingworld.store.minors import is_child
    if is_child(db, holder_id):
        raise ValueError("children never hold a commission")
    tl = db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]
    cid = db.execute("INSERT INTO commission (timeline_id, holder_id, hold, kind, granted_by_id, reason, from_gt, until_gt)"
                     " VALUES (?,?,?,?,?,?,?,?)", (tl, holder_id, hold, kind, granted_by_id, reason, gt, until_gt)).lastrowid
    db.execute("INSERT INTO commission_change (timeline_id, commission_id, status, reason, game_time) VALUES (?,?,?,?,?)",
               (tl, cid, "active", reason, gt))
    return cid


def revoke_commission(db, commission_id: int, gt: float, *, reason: str) -> None:
    tl = db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]
    db.execute("INSERT INTO commission_change (timeline_id, commission_id, status, reason, game_time) VALUES (?,?,?,?,?)",
               (tl, commission_id, "revoked", reason, gt))


@dataclass(frozen=True)
class Grounds:
    arrest: bool          # may detain
    stop: bool            # may stop a crime in progress
    basis: str            # warrant | crime_seen | crime_seen_grave | none
    warrant_id: int | None
    severity: str | None


def grounds(db, enforcer_id: int, suspect_id: int, hold: str | None, now: float, *,
            seen_offense: str | None = None, seen_recent: bool = False) -> Grounds:
    from livingworld.enforce import belief as B, warrants as WR
    for w in WR.known_live(db, enforcer_id, suspect_id, now, hold=hold):
        return Grounds(True, True, "warrant", w.warrant_id, w.basis_severity)
    if seen_offense:
        from livingworld.law import code as LC
        off = LC.offense(seen_offense)
        sev = off.severity if off else None
        if sev and B.warrantless_arrest_allowed(sev, recent=seen_recent):
            return Grounds(True, True, "crime_seen", None, sev)
        if sev and seen_recent:
            return Grounds(False, True, "crime_seen_grave", None, sev)
    return Grounds(False, False, "none", None, None)


def rule_demand(auth: str | None, g: Grounds) -> Ruling:
    """The ruling on making the arrest at all (the demand), before any force."""
    if auth is None:
        if g.stop:
            return Ruling(UNLAWFUL, "authority", reasons=["no authority to arrest here; only stopping the crime was allowed"])
        return Ruling(UNLAWFUL, "authority", reasons=["no authority to arrest here"])
    if not g.arrest:
        if g.basis == "crime_seen_grave":
            return Ruling(UNLAWFUL, "grounds", reasons=[f"a {g.severity} crime may be stopped on sight, but arrest needs a warrant"])
        return Ruling(UNLAWFUL, "grounds", reasons=["no live warrant known to the enforcer and no crime seen"])
    return Ruling(LAWFUL, reasons=[f"authority: {auth}; grounds: {g.basis}"])


def rule_force(demand: Ruling, *, demanded_before: bool, resistance_at_start: str, verdict, stopping_crime: bool) -> Ruling:
    """The ruling on one blow by the enforcing side, given the demand's ruling and the blow judgement."""
    r = Ruling(demand.ruling, demand.failed_test, verdict.allowed, verdict.used, list(demand.reasons) + list(verdict.reasons),
               verdict.provisional)
    if demand.ruling == UNLAWFUL and not (stopping_crime and demand.failed_test in ("authority", "grounds")):
        return r
    if demand.ruling == UNLAWFUL and stopping_crime:
        # stopping a crime in progress needs no authority; the force is still bounded
        r.ruling, r.failed_test = LAWFUL, None
        r.reasons.append("force used only to stop a crime in progress")
    if not demanded_before and C.resistance_index(resistance_at_start) < C.resistance_index("R5"):
        r.ruling, r.failed_test = EXCESSIVE, "procedure"
        r.reasons.append("force before any demand, and the suspect had not attacked")
        return r
    if verdict.verdict == "noted":
        r.ruling, r.failed_test = NOTED, None
        return r
    if verdict.verdict == "excessive":
        r.ruling, r.failed_test = EXCESSIVE, "proportion"
        return r
    return r


def record(db, encounter_id: int, step_id: int | None, subject_id: int, ruling: Ruling, gt: float,
           matter_id: int | None = None) -> int:
    tl = db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]
    return db.execute(
        "INSERT INTO force_ruling (timeline_id, encounter_id, step_id, subject_id, ruling, failed_test, allowed_force,"
        " used_force, reasons_json, provisional, matter_id, game_time) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (tl, encounter_id, step_id, subject_id, ruling.ruling, ruling.failed_test, ruling.allowed_force,
         ruling.used_force, json.dumps(ruling.reasons), int(ruling.provisional), matter_id, gt)).lastrowid


def assault_may_open(db, encounter_id: int, actor_id: int, step_id: int | None = None) -> bool:
    """False when every ruling on ``actor_id``'s force in this encounter (or on that step) is lawful or noted."""
    sql = "SELECT ruling FROM v_force_ruling WHERE encounter_id = ? AND subject_id = ?"
    params: tuple = (encounter_id, actor_id)
    if step_id is not None:
        sql += " AND step_id = ?"
        params += (step_id,)
    rulings = [r[0] for r in db.execute(sql, params)]
    return any(r in (EXCESSIVE, UNLAWFUL) for r in rulings) or not rulings
