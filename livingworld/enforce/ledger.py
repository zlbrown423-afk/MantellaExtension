"""The audit ledger for Mantella's ReportCrime and AbsolveCrime calls (amendment 6).

Every call Living World sees is one ``bounty_entry`` row, sent to the game or not, that fixes together: the charge,
the crime faction (the guard whose ``GetCrimeFaction()`` the game will use, as the game reported it, or 'unknown',
never guessed), the amount the AI asked for, the amount applied, and the reason (the words that led to it).

* ReportCrime: the amount snaps to the vanilla table printed in the action's own description (5, 10, 25, 40, 100,
  1000; a tie goes to the lower). The entry opens.
* AbsolveCrime: reverses one specific open report entry in the same crime faction with the same amount (the most
  recent), and names it (``reverses_entry_id``); the reversed entry becomes 'absolved'. With no matching entry (a
  bounty from vanilla or from before the flag) it still goes through, snapped, marked unlinked. A violent charge
  (assault, murder) is never absolved: the action is for non-violent crimes, so the call is dropped and recorded.
* Corrections: ``void`` marks an entry voided with its reason; voiding an absolve reopens the report it reversed.
  The game-side amount for a void is returned for E3 to send; E1 changes nothing in the game for it.

Loading an older save hides every entry and change after the save point, like everything else.
"""
from __future__ import annotations

from dataclasses import dataclass

from livingworld.enforce import config as C

UNKNOWN = "unknown"


@dataclass(frozen=True)
class Entry:
    entry_id: int
    kind: str
    crime_faction: str
    charge: str
    amount_requested: int
    amount_applied: int
    sent: bool
    reverses_entry_id: int | None
    drop_reason: str | None
    status: str | None
    reason: str = ""


def _tl(db) -> int:
    return db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]


def snap(amount) -> dict:
    """The vanilla table row nearest ``amount`` (a tie goes to the lower value)."""
    try:
        a = int(round(float(amount)))
    except (TypeError, ValueError):
        a = 0
    table = C.rules()["bounty"]["vanilla"]
    best = min(table, key=lambda e: (abs(e["amount"] - a), e["amount"]))
    return dict(best)


def get(db, entry_id: int) -> Entry | None:
    r = db.execute("SELECT * FROM v_bounty_entry WHERE entry_id = ?", (entry_id,)).fetchone()
    if r is None:
        return None
    return Entry(r["entry_id"], r["kind"], r["crime_faction"], r["charge"], r["amount_requested"], r["amount_applied"],
                 bool(r["sent"]), r["reverses_entry_id"], r["drop_reason"], r["status"], r["reason"])


def _change(db, entry_id: int, status: str, reason: str, gt: float, by_entry_id: int | None = None) -> None:
    db.execute("INSERT INTO bounty_entry_change (timeline_id, entry_id, status, by_entry_id, reason, game_time)"
               " VALUES (?,?,?,?,?,?)", (_tl(db), entry_id, status, by_entry_id, reason, gt))


def _insert(db, kind, *, subject_id, reporter_id, guard_id, faction, plugin, charge, requested, applied, reason,
            reverses, sent, drop_reason, conv_id, gt) -> int:
    return db.execute(
        "INSERT INTO bounty_entry (timeline_id, kind, subject_id, reporter_id, guard_id, crime_faction, crime_plugin,"
        " charge, amount_requested, amount_applied, reason, reverses_entry_id, sent, drop_reason, conv_id, game_time)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (_tl(db), kind, subject_id, reporter_id, guard_id, faction, plugin, charge, requested, applied, reason[:400],
         reverses, int(sent), drop_reason, conv_id, gt)).lastrowid


def report(db, requested, gt: float, *, reason: str, subject_id: int | None = None, reporter_id: int | None = None,
           guard_id: int | None = None, crime_faction: str | None = None, crime_plugin: str | None = None,
           conv_id: int | None = None, prov: C.Provisional | None = None) -> Entry:
    row = snap(requested)
    faction = crime_faction or UNKNOWN
    if crime_faction is None and prov is not None:
        prov.add("the crime faction", "recorded as 'unknown' (the game picks the first guard's faction)", UNKNOWN)
    try:
        req = int(requested)
    except (TypeError, ValueError):
        req = 0
    eid = _insert(db, "report", subject_id=subject_id, reporter_id=reporter_id, guard_id=guard_id, faction=faction,
                  plugin=crime_plugin, charge=row["charge"], requested=req, applied=row["amount"], reason=reason,
                  reverses=None, sent=True, drop_reason=None, conv_id=conv_id, gt=gt)
    _change(db, eid, "open", "reported", gt)
    return get(db, eid)


def open_entries(db, crime_faction: str | None = None) -> list[Entry]:
    sql = "SELECT entry_id FROM v_bounty_entry WHERE kind = 'report' AND status = 'open'"
    params: tuple = ()
    if crime_faction is not None:
        sql += " AND crime_faction = ?"
        params = (crime_faction,)
    return [get(db, r[0]) for r in db.execute(sql + " ORDER BY game_time DESC, entry_id DESC", params)]


def absolve(db, requested, gt: float, *, reason: str, subject_id: int | None = None, reporter_id: int | None = None,
            guard_id: int | None = None, crime_faction: str | None = None, crime_plugin: str | None = None,
            conv_id: int | None = None, prov: C.Provisional | None = None) -> Entry:
    row = snap(requested)
    faction = crime_faction or UNKNOWN
    if crime_faction is None and prov is not None:
        prov.add("the crime faction", "matched only against entries also recorded as 'unknown'", UNKNOWN)
    try:
        req = int(requested)
    except (TypeError, ValueError):
        req = 0
    match = next((e for e in open_entries(db, faction) if e.amount_applied == row["amount"]), None)
    violent = {e["charge"] for e in C.rules()["bounty"]["vanilla"] if e["violent"]}
    charge = match.charge if match else row["charge"]
    if charge in violent:
        eid = _insert(db, "absolve", subject_id=subject_id, reporter_id=reporter_id, guard_id=guard_id, faction=faction,
                      plugin=crime_plugin, charge=charge, requested=req, applied=0, reason=reason,
                      reverses=match.entry_id if match else None, sent=False,
                      drop_reason=f"{charge} is a violent charge; AbsolveCrime is for non-violent crimes", conv_id=conv_id,
                      gt=gt)
        return get(db, eid)
    if match is None:
        eid = _insert(db, "absolve", subject_id=subject_id, reporter_id=reporter_id, guard_id=guard_id, faction=faction,
                      plugin=crime_plugin, charge=charge, requested=req, applied=row["amount"],
                      reason="unlinked (no Living World report of this amount in this faction): " + reason,
                      reverses=None, sent=True, drop_reason=None, conv_id=conv_id, gt=gt)
        return get(db, eid)
    eid = _insert(db, "absolve", subject_id=subject_id, reporter_id=reporter_id, guard_id=guard_id, faction=faction,
                  plugin=crime_plugin, charge=charge, requested=req, applied=match.amount_applied, reason=reason,
                  reverses=match.entry_id, sent=True, drop_reason=None, conv_id=conv_id, gt=gt)
    _change(db, match.entry_id, "absolved", reason, gt, by_entry_id=eid)
    return get(db, eid)


def void(db, entry_id: int, gt: float, *, reason: str) -> int:
    """Mark an entry voided (an audit correction). Returns the gold the game would need to change to match
    (negative removes bounty); E1 sends nothing. Voiding an absolve reopens the report it reversed."""
    e = get(db, entry_id)
    if e is None:
        raise ValueError(f"no ledger entry {entry_id} on this timeline")
    _change(db, entry_id, "voided", reason, gt)
    if not e.sent:
        return 0
    if e.kind == "absolve":
        if e.reverses_entry_id is not None:
            _change(db, e.reverses_entry_id, "open", f"the absolve {entry_id} was voided: {reason}", gt)
        return e.amount_applied
    return -e.amount_applied


def balance(db, crime_faction: str) -> int:
    """Gold of bounty Living World passed to the game and that still stands, for one crime faction."""
    return sum(e.amount_applied for e in open_entries(db, crime_faction))


def history(db) -> list[dict]:
    return [dict(r) for r in db.execute("SELECT * FROM v_bounty_entry ORDER BY game_time, entry_id")]
