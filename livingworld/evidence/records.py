"""Matters, parties, exhibits, bearings and retractions: the investigation file (migration 033).

Everything here is append-only and on the save timeline. An exhibit's class is decided by rules from where it
came from (``classify``), and its root (``roots.root_of``) decides whether it is independent of the others. Nobody,
and no model, sets a weight directly: a bearing's weight is capped by its class (``support``).
"""
from __future__ import annotations

import json
from dataclasses import dataclass

from livingworld.evidence import roots, standards as ST
from livingworld.store.minors import is_child

OPEN = ("UNVERIFIED", "UNDER_INVESTIGATION")
EVIDENCE_STATUSES = ("UNVERIFIED", "UNDER_INVESTIGATION", "SUBSTANTIATED", "INSUFFICIENT_EVIDENCE")
LEGAL_STATUSES = ("FORMALLY_CHARGED", "ESTABLISHED_BY_AUTHORITY", "DISMISSED")
ROLES = ("suspect", "victim", "complainant", "witness", "investigator", "official")
OPENED_FROM = ("complaint", "report", "incident", "player", "official", "admin")
ACQUISITIONS = ("interview", "overheard", "found", "seized", "handed_over", "official_request", "hearing", "seed",
                "admin")


@dataclass(frozen=True)
class Matter:
    matter_id: int
    timeline_id: int
    offense_key: str
    title: str
    jurisdiction: str | None
    location: str | None
    window_from_gt: float | None
    window_to_gt: float | None
    opened_from: str
    opened_by_id: int | None
    origin_claim_id: int | None
    incident_event_id: int | None
    created_gt: float
    status: str
    until_gt: float | None

    @property
    def offense(self) -> ST.Offense:
        o = ST.offense(self.offense_key)
        if o is None:
            raise KeyError(f"unknown offence {self.offense_key!r}")
        return o


@dataclass(frozen=True)
class Party:
    party_id: int
    npc_id: int | None
    description: str | None
    role: str
    interest_note: str


@dataclass(frozen=True)
class Exhibit:
    exhibit_id: int
    matter_id: int
    cls: str
    statement: str
    source_id: int | None
    source_desc: str | None
    provenance: str
    told_by_id: int | None
    root_key: str
    root_known: bool
    acquired_gt: float
    acquisition: str
    game_verified: bool
    standing: str            # 'standing' | 'retracted' | 'impeached' | 'found_fabricated' | 'restored'

    @property
    def counts(self) -> bool:
        return self.standing not in ("retracted", "found_fabricated")


def active_timeline(db) -> int:
    return db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]


# ---- matters ----

def open_matter(db, offense_key: str, title: str, gt: float, *, opened_from: str, jurisdiction: str | None = None,
                location: str | None = None, window: tuple[float | None, float | None] = (None, None),
                opened_by_id: int | None = None, origin_claim_id: int | None = None,
                incident_event_id: int | None = None, suspects: list[int | str] = (), by_id: int | None = None,
                reason: str = "") -> Matter:
    """A new matter, status UNVERIFIED. ``suspects``: npc ids, or descriptions of people not yet known."""
    if ST.offense(offense_key) is None:
        raise ValueError(f"unknown offence {offense_key!r}")
    if opened_from not in OPENED_FROM:
        raise ValueError(f"unknown origin {opened_from!r}")
    timeline = active_timeline(db)
    matter_id = db.execute(
        "INSERT INTO matter (timeline_id, offense_key, title, jurisdiction, location, window_from_gt, window_to_gt,"
        " opened_from, opened_by_id, origin_claim_id, incident_event_id, created_gt) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (timeline, offense_key, title, jurisdiction, location, window[0], window[1], opened_from, opened_by_id,
         origin_claim_id, incident_event_id, gt)).lastrowid
    _change(db, matter_id, "opened", "UNVERIFIED", gt, by_id=by_id if by_id is not None else opened_by_id,
            reason=reason or f"opened from a {opened_from}")
    for s in suspects:
        add_party(db, matter_id, "suspect", gt, **({"npc_id": s} if isinstance(s, int) else {"description": s}))
    return get(db, matter_id)


def get(db, matter_id: int) -> Matter | None:
    r = db.execute("SELECT matter_id, timeline_id, offense_key, title, jurisdiction, location, window_from_gt,"
                   " window_to_gt, opened_from, opened_by_id, origin_claim_id, incident_event_id, created_gt, status,"
                   " until_gt FROM v_matter WHERE matter_id = ?", (matter_id,)).fetchone()
    return Matter(*tuple(r)) if r else None


def matters(db, *, statuses: tuple[str, ...] | None = None, party_id: int | None = None) -> list[Matter]:
    sql = ("SELECT matter_id, timeline_id, offense_key, title, jurisdiction, location, window_from_gt, window_to_gt,"
           " opened_from, opened_by_id, origin_claim_id, incident_event_id, created_gt, status, until_gt FROM v_matter m")
    params: list = []
    where = []
    if statuses:
        where.append(f"status IN ({','.join('?' * len(statuses))})")
        params += list(statuses)
    if party_id is not None:
        where.append("EXISTS (SELECT 1 FROM v_matter_party p WHERE p.matter_id = m.matter_id AND p.npc_id = ?)")
        params.append(party_id)
    if where:
        sql += " WHERE " + " AND ".join(where)
    return [Matter(*tuple(r)) for r in db.execute(sql + " ORDER BY created_gt, matter_id", params)]


def for_incident(db, event_id: int) -> Matter | None:
    r = db.execute("SELECT matter_id FROM v_matter WHERE incident_event_id = ? ORDER BY matter_id LIMIT 1",
                   (event_id,)).fetchone()
    return get(db, r[0]) if r else None


def _change(db, matter_id: int, kind: str, status: str, gt: float, *, by_id: int | None = None, authority: str = "",
            until_gt: float | None = None, cause_exhibit_id: int | None = None, cause_ref: str | None = None,
            review: dict | None = None, reason: str = "") -> int:
    return db.execute(
        "INSERT INTO matter_change (matter_id, timeline_id, kind, status, by_id, authority, until_gt, cause_exhibit_id,"
        " cause_ref, review_json, reason, game_time) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (matter_id, active_timeline(db), kind, status, by_id, authority, until_gt, cause_exhibit_id, cause_ref,
         json.dumps(review or {}), reason, gt)).lastrowid


def changes(db, matter_id: int) -> list[dict]:
    return [dict(r) for r in db.execute("SELECT * FROM v_matter_change WHERE matter_id = ? ORDER BY game_time, change_id",
                                        (matter_id,))]


# ---- parties ----

def add_party(db, matter_id: int, role: str, gt: float, *, npc_id: int | None = None, description: str | None = None,
              interest_note: str = "") -> int | None:
    """Adds a party once per (person, role). Children are never parties."""
    if role not in ROLES:
        raise ValueError(f"unknown role {role!r}")
    if npc_id is not None:
        if is_child(db, npc_id):
            return None
        hit = db.execute("SELECT party_id FROM v_matter_party WHERE matter_id = ? AND npc_id = ? AND role = ?",
                         (matter_id, npc_id, role)).fetchone()
    else:
        hit = db.execute("SELECT party_id FROM v_matter_party WHERE matter_id = ? AND npc_id IS NULL AND role = ?"
                         " AND lower(description) = lower(?)", (matter_id, role, description)).fetchone()
    if hit:
        return hit[0]
    return db.execute("INSERT INTO matter_party (matter_id, timeline_id, npc_id, description, role, interest_note,"
                      " added_gt) VALUES (?,?,?,?,?,?,?)",
                      (matter_id, active_timeline(db), npc_id, description, role, interest_note, gt)).lastrowid


def parties(db, matter_id: int, role: str | None = None) -> list[Party]:
    sql = "SELECT party_id, npc_id, description, role, interest_note FROM v_matter_party WHERE matter_id = ?"
    params: list = [matter_id]
    if role:
        sql += " AND role = ?"
        params.append(role)
    return [Party(*tuple(r)) for r in db.execute(sql + " ORDER BY party_id", params)]


def suspects(db, matter_id: int) -> list[int]:
    return [p.npc_id for p in parties(db, matter_id, "suspect") if p.npc_id is not None]


# ---- exhibits ----

def classify(provenance: str, root_known: bool, root_is_witness: bool, *, ledger: bool = False) -> str:
    """The class of an exhibit, from where it came from. Corroborated and contradictory are never classes: they
    are computed from independent roots (support.py)."""
    if provenance in ("witnessed", "participated"):
        return "FIRSTHAND_TESTIMONY"
    if provenance == "reported":
        return "SECONDHAND_TESTIMONY" if root_known and root_is_witness else "RUMOR"
    if provenance == "document":
        return "FINANCIAL_RECORD" if ledger else "DOCUMENTARY_EVIDENCE"
    if provenance == "record":
        return "OFFICIAL_RECORD"
    if provenance == "object":
        return "PHYSICAL_EVIDENCE"
    return "UNVERIFIED_ALLEGATION"   # inferred, unknown


def add_exhibit(db, matter_id: int, statement: str, gt: float, *, provenance: str, acquisition: str,
                source_id: int | None = None, source_desc: str | None = None, told_by_id: int | None = None,
                event_id: int | None = None, utt_id: int | None = None, know_id: int | None = None,
                claim_id: int | None = None, ledger_entry_id: int | None = None, diary_entry_id: int | None = None,
                document_key: str | None = None, location: str | None = None, occurred_gt: float | None = None,
                acquired_by_id: int | None = None, confidence: float = 1.0, game_verified: bool = False,
                proceeding_ref: str | None = None, bearings: list[tuple[str, str]] = (),
                weight: float | None = None, reopen: bool = True) -> int | None:
    """Enter one piece of evidence. ``bearings``: (element_key, 'supports'|'contradicts'). Returns the exhibit id,
    or None when it may not be entered (a child source, an unknown element). Reopens a matter closed for
    insufficient evidence when it is a genuinely new source on a missing element (review.on_new_exhibit)."""
    m = get(db, matter_id)
    if m is None:
        raise ValueError(f"no matter {matter_id}")
    if source_id is not None and is_child(db, source_id):
        return None
    if acquisition not in ACQUISITIONS:
        raise ValueError(f"unknown acquisition {acquisition!r}")
    offense = m.offense
    for element_key, bearing in bearings:
        if offense.element(element_key) is None or bearing not in ("supports", "contradicts"):
            return None
    root = roots.root_of(db, provenance=provenance, source_id=source_id, told_by_id=told_by_id, know_id=know_id,
                         document_key=document_key or source_desc, ledger_entry_id=ledger_entry_id,
                         diary_entry_id=diary_entry_id)
    cls = classify(provenance, root.known, root.is_witness, ledger=ledger_entry_id is not None)
    verified = bool(game_verified or ledger_entry_id is not None or diary_entry_id is not None
                    or (event_id is not None and provenance in ("object", "record")))
    exhibit_id = db.execute(
        "INSERT INTO exhibit (matter_id, timeline_id, class, statement, source_id, source_desc, provenance, told_by_id,"
        " root_key, root_known, event_id, utt_id, know_id, claim_id, ledger_entry_id, diary_entry_id, location,"
        " occurred_gt, acquired_gt, acquired_by_id, acquisition, confidence, conflict_json, game_verified,"
        " proceeding_ref) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (matter_id, active_timeline(db), cls, statement[:600], source_id, source_desc, provenance, told_by_id,
         root.key, int(root.known), event_id, utt_id, know_id, claim_id, ledger_entry_id, diary_entry_id, location,
         occurred_gt, gt, acquired_by_id, acquisition, max(0.0, min(1.0, confidence)), "[]", int(verified),
         proceeding_ref)).lastrowid
    cap = ST.standards()["class_max"][cls]
    for element_key, bearing in bearings:
        el = offense.element(element_key)
        db.execute("INSERT OR REPLACE INTO exhibit_bearing (exhibit_id, element_key, facet, bearing, weight)"
                   " VALUES (?,?,?,?,?)", (exhibit_id, element_key, el.facet, bearing,
                                           round(min(cap, weight if weight is not None else cap), 4)))
    if source_id is not None:
        role = "suspect" if source_id in suspects(db, matter_id) else "witness"
        if role == "witness":
            add_party(db, matter_id, "witness", gt, npc_id=source_id)
    if reopen:
        from livingworld.evidence import review
        review.on_new_exhibit(db, matter_id, exhibit_id, gt)
    return exhibit_id


def exhibits(db, matter_id: int, *, include_dropped: bool = True) -> list[Exhibit]:
    rows = db.execute("SELECT exhibit_id, matter_id, class, statement, source_id, source_desc, provenance, told_by_id,"
                      " root_key, root_known, acquired_gt, acquisition, game_verified, standing FROM v_exhibit"
                      " WHERE matter_id = ? ORDER BY acquired_gt, exhibit_id", (matter_id,)).fetchall()
    out = [Exhibit(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8], bool(r[9]), r[10], r[11], bool(r[12]), r[13])
           for r in rows]
    return out if include_dropped else [e for e in out if e.counts]


def bearings(db, exhibit_id: int) -> list[tuple[str, str, str, float]]:
    """(element_key, facet, bearing, weight) of one exhibit."""
    return [tuple(r) for r in db.execute("SELECT element_key, facet, bearing, weight FROM exhibit_bearing"
                                         " WHERE exhibit_id = ? ORDER BY element_key", (exhibit_id,))]


def change_exhibit(db, exhibit_id: int, kind: str, gt: float, *, by_id: int | None = None, utt_id: int | None = None,
                   reason: str = "") -> int:
    """Retract (only its own source may), impeach, flag as fabricated, or restore an exhibit. Re-reviews a finding
    that rested on it (review.on_exhibit_changed)."""
    if kind not in ("retracted", "impeached", "found_fabricated", "restored"):
        raise ValueError(f"unknown change {kind!r}")
    row = db.execute("SELECT matter_id, source_id FROM v_exhibit WHERE exhibit_id = ?", (exhibit_id,)).fetchone()
    if row is None:
        raise ValueError(f"no exhibit {exhibit_id}")
    if kind == "retracted" and by_id is not None and row[1] is not None and by_id != row[1]:
        raise ValueError("only the person who gave a statement can retract it")
    change_id = db.execute("INSERT INTO exhibit_change (exhibit_id, timeline_id, kind, by_id, utt_id, reason, game_time)"
                           " VALUES (?,?,?,?,?,?,?)",
                           (exhibit_id, active_timeline(db), kind, by_id, utt_id, reason, gt)).lastrowid
    from livingworld.evidence import review
    review.on_exhibit_changed(db, row[0], gt)
    return change_id


def new_since(db, matter_id: int, gt: float) -> list[Exhibit]:
    return [e for e in exhibits(db, matter_id, include_dropped=False) if e.acquired_gt > gt]
