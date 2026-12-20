"""Warrants for NPCs: issue, charges, who knows, status, lapse.

A warrant is issued on one of four bases:

* ``probable_cause``: an evidence matter in that hold whose identity element is at least supported;
* ``sighting``: the issuing person saw the crime AND the offence's severity allows arrest without a court
  (S4 and S5 never do: a guard who sees a grave crime may stop it, but the warrant must come through a matter);
* ``court``: an office holder ordered it (the reason names the order);
* ``escape``: the suspect got away from a lawful arrest (carries the original offence plus evading_arrest).

Its ``basis_severity`` is the most severe ORIGINAL charge. Charges added in an encounter (evading or resisting arrest,
assault on the officer) are role 'added' with their own ``charge_severity`` and never change it.

A warrant lapses ``lapse_days`` after issue. Lapse is worked out from time, never stored, so loading an older save
brings a lapsed warrant back exactly as it was. The player is never given an LW warrant (their bounty is vanilla's).
"""
from __future__ import annotations

from dataclasses import dataclass

from livingworld.enforce import config as C
from livingworld.store.minors import is_child

BASES = ("probable_cause", "sighting", "court", "escape")


@dataclass(frozen=True)
class Warrant:
    warrant_id: int
    subject_id: int
    hold: str
    basis: str
    basis_offense: str
    basis_severity: str
    issued_by_id: int | None
    matter_id: int | None
    issued_gt: float
    lapse_gt: float
    status: str
    reason: str

    def live(self, now: float) -> bool:
        return self.status == "active" and self.issued_gt <= now < self.lapse_gt


def _timeline(db) -> int:
    return db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]


def _severity(offense_key: str) -> str:
    from livingworld.law import code as LC
    off = LC.offense(offense_key)
    if off is None:
        raise ValueError(f"unknown offence {offense_key!r}")
    return off.severity


def _row(r) -> Warrant:
    return Warrant(r["warrant_id"], r["subject_id"], r["hold"], r["basis"], r["basis_offense"], r["basis_severity"],
                   r["issued_by_id"], r["matter_id"], r["issued_gt"], r["lapse_gt"], r["status"], r["reason"])


def get(db, warrant_id: int) -> Warrant | None:
    r = db.execute("SELECT * FROM v_warrant WHERE warrant_id = ?", (warrant_id,)).fetchone()
    return _row(r) if r else None


def for_subject(db, subject_id: int, *, hold: str | None = None) -> list[Warrant]:
    sql = "SELECT * FROM v_warrant WHERE subject_id = ?" + (" AND hold = ?" if hold else "") + " ORDER BY issued_gt"
    return [_row(r) for r in db.execute(sql, (subject_id, hold) if hold else (subject_id,))]


def live(db, subject_id: int, now: float, *, hold: str | None = None) -> list[Warrant]:
    return [w for w in for_subject(db, subject_id, hold=hold) if w.live(now)]


def known_live(db, knower_id: int, subject_id: int, now: float, *, hold: str | None = None) -> list[Warrant]:
    known = {r[0] for r in db.execute("SELECT warrant_id FROM v_warrant_knower WHERE npc_id = ? AND learned_gt <= ?",
                                      (knower_id, now))}
    return [w for w in live(db, subject_id, now, hold=hold) if w.warrant_id in known]


def knows(db, warrant_id: int, npc_id: int, gt: float, *, how: str, told_by_id: int | None = None) -> bool:
    """Record that ``npc_id`` knows of the warrant. Returns False (nothing written) for a child or a repeat."""
    if is_child(db, npc_id):
        return False
    if db.execute("SELECT 1 FROM v_warrant_knower WHERE warrant_id = ? AND npc_id = ?", (warrant_id, npc_id)).fetchone():
        return False
    db.execute("INSERT INTO warrant_knower (timeline_id, warrant_id, npc_id, how, told_by_id, learned_gt)"
               " VALUES (?,?,?,?,?,?)", (_timeline(db), warrant_id, npc_id, how, told_by_id, gt))
    return True


def issue(db, subject_id: int, hold: str, offense_key: str, gt: float, *, basis: str, reason: str,
          issued_by_id: int | None = None, matter_id: int | None = None, event_id: int | None = None,
          encounter_id: int | None = None, lapse_gt: float | None = None,
          extra_charges: list[tuple[str, str]] = ()) -> Warrant:
    """A new warrant. ``extra_charges``: (offense_key, reason) added as role 'added'. Raises ValueError when the basis
    does not hold (a child, the player, a grave crime on a mere sighting, a matter that does not show who did it)."""
    if basis not in BASES:
        raise ValueError(f"unknown basis {basis!r}")
    if is_child(db, subject_id):
        raise ValueError("children are never subject to warrants")
    if db.execute("SELECT is_player FROM npc WHERE npc_id = ?", (subject_id,)).fetchone()[0]:
        raise ValueError("the player's bounty is the game's; Living World never issues a warrant for the player")
    sev = _severity(offense_key)
    if basis == "sighting":
        from livingworld.law import code as LC
        if LC.severity_info(sev)["arrest_without_warrant"] == "never":
            raise ValueError(f"{offense_key} is {sev}: a sighting may stop it, but the warrant needs a matter or a court")
        if issued_by_id is None or event_id is None:
            raise ValueError("a sighting warrant needs the person who saw it and the event they saw")
    if basis == "probable_cause":
        if matter_id is None:
            raise ValueError("a probable-cause warrant needs its matter")
        if not probable_cause(db, matter_id, subject_id):
            raise ValueError(f"matter {matter_id} does not yet show who did it (identity unsupported)")
    if basis == "court" and issued_by_id is None:
        raise ValueError("a court warrant needs the office holder who ordered it")
    lapse = lapse_gt if lapse_gt is not None else gt + C.rules()["warrant"]["lapse_days"]
    tl = _timeline(db)
    wid = db.execute(
        "INSERT INTO warrant (timeline_id, subject_id, hold, basis, basis_offense, basis_severity, issued_by_id,"
        " matter_id, event_id, encounter_id, reason, issued_gt, lapse_gt) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (tl, subject_id, hold, basis, offense_key, sev, issued_by_id, matter_id, event_id, encounter_id, reason, gt,
         lapse)).lastrowid
    db.execute("INSERT INTO warrant_charge (timeline_id, warrant_id, offense_key, charge_severity, role, encounter_id,"
               " reason, added_gt) VALUES (?,?,?,?,?,?,?,?)", (tl, wid, offense_key, sev, "basis", encounter_id, reason, gt))
    for key, why in extra_charges:
        add_charge(db, wid, key, gt, reason=why, encounter_id=encounter_id)
    db.execute("INSERT INTO warrant_change (timeline_id, warrant_id, status, by_id, encounter_id, reason, game_time)"
               " VALUES (?,?,?,?,?,?,?)", (tl, wid, "active", issued_by_id, encounter_id, "issued: " + reason, gt))
    if issued_by_id is not None:
        knows(db, wid, issued_by_id, gt, how="issued")
    return get(db, wid)


def add_charge(db, warrant_id: int, offense_key: str, gt: float, *, reason: str, encounter_id: int | None = None) -> int:
    """An added charge. Its severity is its own and never changes the warrant's basis_severity."""
    return db.execute(
        "INSERT INTO warrant_charge (timeline_id, warrant_id, offense_key, charge_severity, role, encounter_id, reason,"
        " added_gt) VALUES (?,?,?,?,?,?,?,?)",
        (_timeline(db), warrant_id, offense_key, _severity(offense_key), "added", encounter_id, reason, gt)).lastrowid


def charges(db, warrant_id: int) -> list[dict]:
    return [dict(r) for r in db.execute("SELECT * FROM v_warrant_charge WHERE warrant_id = ? ORDER BY added_gt, charge_id",
                                        (warrant_id,))]


def set_status(db, warrant_id: int, status: str, gt: float, *, reason: str, by_id: int | None = None,
               encounter_id: int | None = None) -> None:
    db.execute("INSERT INTO warrant_change (timeline_id, warrant_id, status, by_id, encounter_id, reason, game_time)"
               " VALUES (?,?,?,?,?,?,?)", (_timeline(db), warrant_id, status, by_id, encounter_id, reason, gt))


def probable_cause(db, matter_id: int, subject_id: int) -> bool:
    """The matter's identity element(s) at least supported, with ``subject_id`` among its suspects."""
    from livingworld.evidence import records as R, support as SP
    m = R.get(db, matter_id)
    if m is None or subject_id not in R.suspects(db, matter_id):
        return False
    ids = [e.key for e in m.offense.elements if e.facet == "identity"]
    return bool(ids) and all(SP.element_support(db, matter_id, k).status in (SP.SUPPORTED, SP.ESTABLISHED) for k in ids)
