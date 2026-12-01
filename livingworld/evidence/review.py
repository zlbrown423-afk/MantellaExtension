"""The investigation states, and what moves a matter between them.

UNVERIFIED -> UNDER_INVESTIGATION (someone with authority takes it up; objectives = the elements still missing;
budget 14 game days) -> review -> SUBSTANTIATED (every element at least supported, none disputed) or
INSUFFICIENT_EVIDENCE (budget spent, or no leads left). A review never asks a model; it reads ``support``.

Finite by construction: the objective list is fixed when the investigation starts; the budget is extended once by
7 days only if something new came in during its last 3 days; a closed matter reopens only for an exhibit from a
*new* root bearing on a missing element, at most twice. A conversation that repeats known points adds nothing.

Only the legal layer (law/, migration 034) writes FORMALLY_CHARGED, ESTABLISHED_BY_AUTHORITY and DISMISSED, through
``set_status`` with a cause (its case step). An NPC's own suspicion lives in ``standing_change`` / ``belief`` and may
differ from any of this.
"""
from __future__ import annotations

from livingworld.evidence import records as R, standards as ST, support as SU


def has_authority(db, m: R.Matter, npc_id: int) -> bool:
    """May this person run (and close) the investigation? An official or investigator named on the matter; a guard of
    the matter's hold (the player at any serving rank, an NPC from the third rank up, i.e. a sergeant)."""
    if any(p.npc_id == npc_id and p.role in ("investigator", "official") for p in R.parties(db, m.matter_id)):
        return True
    try:
        from livingworld.guard import orgs as O, store as S
    except Exception:
        return False
    svc = S.current(db, npc_id)
    if svc is None:
        return False
    org = O.by_key(svc.org_key)
    if org is None:
        return False
    if m.jurisdiction and org.hold.casefold() != m.jurisdiction.casefold():
        return False
    is_player = db.execute("SELECT is_player FROM npc WHERE npc_id = ?", (npc_id,)).fetchone()
    if is_player and is_player[0]:
        return True
    return org.rank_index(svc.rank_key) >= 2


def investigate(db, matter_id: int, investigator_id: int, gt: float, *, authority: str = "",
                check_authority: bool = True) -> R.Matter:
    m = R.get(db, matter_id)
    if m.status not in ("UNVERIFIED",):
        raise ValueError(f"matter {matter_id} is {m.status}, not unverified")
    if check_authority and not has_authority(db, m, investigator_id):
        raise PermissionError("no authority to investigate this matter here")
    R.add_party(db, matter_id, "investigator", gt, npc_id=investigator_id)
    missing = SU.missing_elements(db, matter_id)
    R._change(db, matter_id, "investigating", "UNDER_INVESTIGATION", gt, by_id=investigator_id, authority=authority,
              until_gt=gt + ST.standards()["budget_days"], review={"objectives": missing},
              reason="investigation opened")
    return R.get(db, matter_id)


def objectives(db, matter_id: int) -> list[str]:
    """The objective list fixed when the investigation (or its latest reopening) began."""
    import json
    row = db.execute("SELECT review_json FROM v_matter_change WHERE matter_id = ? AND kind IN ('investigating','reopened')"
                     " ORDER BY game_time DESC, change_id DESC LIMIT 1", (matter_id,)).fetchone()
    return list(json.loads(row[0]).get("objectives") or []) if row else []


def leads(db, matter_id: int) -> list[R.Party]:
    """People named on the matter (witnesses, victims, complainants) who have not given anything yet."""
    gave = {r[0] for r in db.execute("SELECT DISTINCT source_id FROM v_exhibit WHERE matter_id = ? AND source_id IS NOT NULL",
                                     (matter_id,))}
    out = []
    for p in R.parties(db, matter_id):
        if p.role not in ("witness", "victim", "complainant"):
            continue
        if p.npc_id is not None and p.npc_id in gave:
            continue
        if p.npc_id is None and p.description and _description_heard(db, matter_id, p.description):
            continue
        out.append(p)
    return out


def _description_heard(db, matter_id: int, description: str) -> bool:
    return db.execute("SELECT 1 FROM v_exhibit WHERE matter_id = ? AND lower(source_desc) = lower(?)",
                      (matter_id, description)).fetchone() is not None


def snapshot(db, matter_id: int, excluded=()) -> dict:
    return {s.element_key: {"facet": s.facet, "support": s.support, "contradiction": s.contradiction,
                            "roots": len(s.roots), "status": s.status}
            for s in SU.all_support(db, matter_id, excluded)}


def review(db, matter_id: int, gt: float, *, by_id: int | None = None, force: bool = False) -> str:
    """Review an open investigation. Returns the status after it. Before the deadline it only concludes when every
    element is met (or when ``force`` and no leads remain)."""
    m = R.get(db, matter_id)
    if m.status != "UNDER_INVESTIGATION":
        return m.status
    st = ST.standards()
    snap = snapshot(db, matter_id)
    met = all(v["status"] in (SU.ESTABLISHED, SU.SUPPORTED) for v in snap.values())
    disputed = any(v["status"] == SU.DISPUTED for v in snap.values())
    if met and not disputed:
        R._change(db, matter_id, "review", "SUBSTANTIATED", gt, by_id=by_id, review={"elements": snap},
                  reason="every element is supported")
        return "SUBSTANTIATED"
    deadline = m.until_gt if m.until_gt is not None else gt
    if gt >= deadline:
        last_investigating = _last_start_gt(db, matter_id)
        recent = [e for e in R.new_since(db, matter_id, max(last_investigating, deadline - st["extend_if_new_within_days"]))]
        if recent and not _extended_since(db, matter_id, last_investigating):
            R._change(db, matter_id, "extended", "UNDER_INVESTIGATION", gt, by_id=by_id,
                      until_gt=deadline + st["extension_days"], review={"elements": snap},
                      reason="new evidence came in near the deadline")
            return "UNDER_INVESTIGATION"
    if gt >= deadline or (force and not leads(db, matter_id)):
        missing = [k for k, v in snap.items() if v["status"] not in (SU.ESTABLISHED, SU.SUPPORTED)]
        R._change(db, matter_id, "review", "INSUFFICIENT_EVIDENCE", gt, by_id=by_id,
                  review={"elements": snap, "missing": missing},
                  reason="budget spent" if gt >= deadline else "no leads left")
        return "INSUFFICIENT_EVIDENCE"
    return "UNDER_INVESTIGATION"


def _last_start_gt(db, matter_id: int) -> float:
    row = db.execute("SELECT game_time FROM v_matter_change WHERE matter_id = ? AND kind IN ('investigating','reopened')"
                     " ORDER BY game_time DESC, change_id DESC LIMIT 1", (matter_id,)).fetchone()
    return row[0] if row else 0.0


def _extended_since(db, matter_id: int, since: float) -> bool:
    return db.execute("SELECT 1 FROM v_matter_change WHERE matter_id = ? AND kind = 'extended' AND game_time >= ?",
                      (matter_id, since)).fetchone() is not None


def reopen_count(db, matter_id: int) -> int:
    return db.execute("SELECT COUNT(*) FROM v_matter_change WHERE matter_id = ? AND kind = 'reopened'",
                      (matter_id,)).fetchone()[0]


def on_new_exhibit(db, matter_id: int, exhibit_id: int, gt: float) -> bool:
    """Reopen a matter closed for insufficient evidence when this exhibit is a new root bearing (in support) on an
    element the last review found missing. Returns True when it reopened."""
    m = R.get(db, matter_id)
    if m is None or m.status != "INSUFFICIENT_EVIDENCE":
        return False
    if reopen_count(db, matter_id) >= int(ST.standards()["max_reopen"]):
        return False
    import json
    row = db.execute("SELECT review_json, game_time FROM v_matter_change WHERE matter_id = ? AND status = 'INSUFFICIENT_EVIDENCE'"
                     " ORDER BY game_time DESC, change_id DESC LIMIT 1", (matter_id,)).fetchone()
    missing = set(json.loads(row[0]).get("missing") or [])
    closed_gt = row[1]
    ex = db.execute("SELECT root_key FROM v_exhibit WHERE exhibit_id = ?", (exhibit_id,)).fetchone()
    old_roots = {r[0] for r in db.execute("SELECT root_key FROM v_exhibit WHERE matter_id = ? AND acquired_gt <= ?"
                                          " AND exhibit_id <> ?", (matter_id, closed_gt, exhibit_id))}
    if ex is None or ex[0] in old_roots:
        return False
    touches = {r[0] for r in db.execute("SELECT element_key FROM exhibit_bearing WHERE exhibit_id = ? AND bearing = 'supports'",
                                        (exhibit_id,))}
    if not touches & missing:
        return False
    by = db.execute("SELECT acquired_by_id FROM exhibit WHERE exhibit_id = ?", (exhibit_id,)).fetchone()[0]
    R._change(db, matter_id, "reopened", "UNDER_INVESTIGATION", gt, by_id=by, cause_exhibit_id=exhibit_id,
              until_gt=gt + ST.standards()["budget_days"], review={"objectives": sorted(missing)},
              reason="a new source on a missing element")
    return True


def on_exhibit_changed(db, matter_id: int, gt: float) -> None:
    """A finding that rested on a withdrawn or discredited exhibit goes back to review (never silently stays)."""
    m = R.get(db, matter_id)
    if m is None or m.status != "SUBSTANTIATED":
        return
    snap = snapshot(db, matter_id)
    if all(v["status"] in (SU.ESTABLISHED, SU.SUPPORTED) for v in snap.values()):
        return
    R._change(db, matter_id, "review", "UNDER_INVESTIGATION", gt, review={"elements": snap},
              until_gt=gt + ST.standards()["extension_days"], reason="a finding lost its support")


def catch_up(db, gt: float) -> list[tuple[int, str]]:
    """Review every investigation whose budget has run out. Called lazily (conversation start, dev CLI)."""
    out = []
    for m in R.matters(db, statuses=("UNDER_INVESTIGATION",)):
        if m.until_gt is not None and gt >= m.until_gt:
            out.append((m.matter_id, review(db, m.matter_id, gt)))
    return out


def set_status(db, matter_id: int, status: str, gt: float, *, cause_ref: str, by_id: int | None = None,
               authority: str = "", reason: str = "") -> None:
    """The legal layer's write-back: only these three statuses, only with a cause (its case step)."""
    if status not in R.LEGAL_STATUSES:
        raise ValueError(f"{status} is not a legal status")
    if not cause_ref:
        raise ValueError("a legal status needs its cause (the case step)")
    m = R.get(db, matter_id)
    allowed = {"FORMALLY_CHARGED": ("SUBSTANTIATED",),
               "ESTABLISHED_BY_AUTHORITY": ("FORMALLY_CHARGED",),
               "DISMISSED": ("UNVERIFIED", "UNDER_INVESTIGATION", "SUBSTANTIATED", "INSUFFICIENT_EVIDENCE",
                             "FORMALLY_CHARGED", "ESTABLISHED_BY_AUTHORITY")}[status]
    if m.status not in allowed:
        raise ValueError(f"matter {matter_id} is {m.status}; cannot become {status}")
    R._change(db, matter_id, "status", status, gt, by_id=by_id, authority=authority, cause_ref=cause_ref,
              reason=reason or status.lower().replace("_", " "))
