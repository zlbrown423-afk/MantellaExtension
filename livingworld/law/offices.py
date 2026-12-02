"""Judicial and executive offices: who holds each one in a hold, and what the office may do.

``data/offices.json`` names each office's powers and the holders a new game starts with: vanilla NPCs by plugin and
base form ID, or off-screen named holders where Skyrim has no such person (a magistrate, a judge, a reeve). In play,
``appoint`` writes an ``office_term`` row and ``set_status`` an ``office_term_change`` (suspended, removed, resigned,
restored). A default holder becomes a real term row the first time something happens to them, so every later change
has a row to hang on. All on the save timeline (migration 034).

A suspended or removed holder no longer exercises the office: ``holder()`` still reports them, with that status, so
the rules can say the office is vacant until the Jarl appoints someone.
"""
from __future__ import annotations

import functools
import json
from dataclasses import dataclass
from pathlib import Path

from livingworld.law import code as LC

DATA = Path(__file__).parent / "data"
STATUSES = ("active", "suspended", "removed", "resigned", "replaced")


@dataclass(frozen=True)
class Office:
    key: str
    title: str
    powers: tuple[str, ...]
    literacy: int


@dataclass(frozen=True)
class Holder:
    hold: str
    office: Office
    name: str
    npc_id: int | None          # None: off-screen, or a vanilla NPC this world has not met yet
    status: str                 # 'active' | 'suspended' | 'removed' | 'resigned' | 'replaced'
    term_id: int | None         # None: the data default, untouched in play
    offscreen: bool = False

    @property
    def exercising(self) -> bool:
        return self.status == "active"

    def can(self, power: str) -> bool:
        return self.exercising and power in self.office.powers


@functools.lru_cache(maxsize=1)
def _raw() -> dict:
    with open(DATA / "offices.json", encoding="utf-8") as f:
        return json.load(f)


@functools.lru_cache(maxsize=1)
def offices() -> dict[str, Office]:
    return {o["key"]: Office(o["key"], o["title"], tuple(o.get("powers") or ()), int(o.get("literacy", 0)))
            for o in _raw()["offices"]}


def office(key: str) -> Office | None:
    return offices().get(key)


def court(hold: str) -> dict | None:
    h = _raw()["holds"].get(hold)
    return dict(h["court"]) if h else None


def default_holder(hold: str, office_key: str) -> dict | None:
    h = _raw()["holds"].get(hold)
    return dict(h["holders"][office_key]) if h and office_key in h["holders"] else None


def holds_with_courts() -> tuple[str, ...]:
    return tuple(_raw()["holds"])


def _npc_by_form(db, plugin: str | None, base_id: str | None) -> int | None:
    if not base_id:
        return None
    from livingworld.lordship.data import norm_form
    want = norm_form(base_id)
    for npc_id, p, base in db.execute("SELECT npc_id, plugin, base_form_id FROM npc WHERE is_player = 0"
                                      " AND upper(base_form_id) LIKE ? ORDER BY npc_id",
                                      ("%" + want.lstrip("0")[-6:],)).fetchall():
        if norm_form(base) == want and (p or "").lower() == (plugin or "Skyrim.esm").lower():
            return npc_id
    return None


def _default(db, hold: str, off: Office) -> Holder | None:
    d = default_holder(hold, off.key)
    if d is None:
        return None
    offscreen = bool(d.get("offscreen"))
    npc_id = None if offscreen else _npc_by_form(db, d.get("plugin"), d.get("base_id"))
    return Holder(hold, off, d["name"], npc_id, "active", None, offscreen)


def holder(db, hold: str, office_key: str) -> Holder | None:
    """Who holds the office now (on the active save timeline); None when the hold has no such office."""
    off = office(office_key)
    if off is None:
        raise ValueError(f"unknown office {office_key!r}")
    r = db.execute("SELECT term_id, holder_id, holder_name, status FROM v_office_now WHERE hold = ? AND office_key = ?",
                   (hold, office_key)).fetchone()
    if r is None:
        return _default(db, hold, off)
    return Holder(hold, off, r[2], r[1], r[3], r[0], r[1] is None)


def bench(db, hold: str) -> list[Holder]:
    """Every office of the hold with its holder, in the order offices.json lists them."""
    out = []
    for key in offices():
        h = holder(db, hold, key)
        if h is not None:
            out.append(h)
    return out


def offices_of(db, npc_id: int) -> list[Holder]:
    """The offices this NPC holds now and still exercises (any hold)."""
    out = []
    for hold in holds_with_courts():
        for h in bench(db, hold):
            if h.npc_id == npc_id and h.exercising:
                out.append(h)
    return out


def _timeline(db) -> int:
    return db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]


def _ensure_court(db, hold: str, gt: float) -> None:
    c = court(hold)
    if c is None:
        return
    from livingworld.civic import institutions
    jarl = holder(db, hold, "jarl")
    institutions.ensure(db, c["key"], c["name"], "court", gt, hold, jarl.npc_id if jarl else None)


def _term(db, hold: str, off: Office, gt: float, holder_id: int | None, name: str, appointed_by: int | None,
          reason: str) -> int:
    cur = db.execute("INSERT INTO office_term (timeline_id, hold, office_key, holder_id, holder_name, appointed_by,"
                     " reason, start_gt) VALUES (?,?,?,?,?,?,?,?)",
                     (_timeline(db), hold, off.key, holder_id, name, appointed_by, reason, gt))
    return cur.lastrowid


def _change(db, term_id: int, status: str, gt: float, reason: str, cause_event_id: int | None) -> int:
    cur = db.execute("INSERT INTO office_term_change (timeline_id, term_id, status, reason, cause_event_id, game_time)"
                     " VALUES (?,?,?,?,?,?)", (_timeline(db), term_id, status, reason, cause_event_id, gt))
    return cur.lastrowid


def materialise(db, hold: str, office_key: str, gt: float) -> Holder:
    """The current holder as a term row (the data default written down if nothing has happened to it yet)."""
    h = holder(db, hold, office_key)
    if h is None:
        raise ValueError(f"{hold} has no {office_key}")
    if h.term_id is not None:
        return h
    _ensure_court(db, hold, gt)
    term_id = _term(db, hold, h.office, gt, h.npc_id, h.name, None, "holder at the start of play")
    return Holder(hold, h.office, h.name, h.npc_id, "active", term_id, h.offscreen)


def appoint(db, hold: str, office_key: str, gt: float, *, holder_id: int | None = None, holder_name: str | None = None,
            appointed_by: int | None = None, reason: str = "", cause_event_id: int | None = None) -> Holder:
    """A new holder takes the office; the previous one (if any) is marked replaced."""
    off = office(office_key)
    if off is None:
        raise ValueError(f"unknown office {office_key!r}")
    if holder_id is None and not (holder_name or "").strip():
        raise ValueError("an appointment needs a person or an off-screen holder's name")
    if holder_id is not None and not holder_name:
        r = db.execute("SELECT display_name FROM npc WHERE npc_id = ?", (holder_id,)).fetchone()
        if r is None:
            raise ValueError(f"no npc {holder_id}")
        holder_name = r[0]
    old = holder(db, hold, office_key)
    _ensure_court(db, hold, gt)
    if old is not None:
        if old.term_id is None:
            old = materialise(db, hold, office_key, gt)
        if old.status in ("active", "suspended"):
            _change(db, old.term_id, "replaced", gt, reason or "replaced by a new appointment", cause_event_id)
    term_id = _term(db, hold, off, gt, holder_id, holder_name or "", appointed_by, reason)
    return Holder(hold, off, holder_name or "", holder_id, "active", term_id, holder_id is None)


def set_status(db, hold: str, office_key: str, status: str, gt: float, *, reason: str,
               cause_event_id: int | None = None) -> Holder:
    """Suspend, remove, record a resignation, or restore ('active') the current holder."""
    if status not in ("active", "suspended", "removed", "resigned"):
        raise ValueError(f"unknown status {status!r}")
    if not reason.strip():
        raise ValueError("a change of office needs a reason")
    h = materialise(db, hold, office_key, gt)
    if h.status in ("removed", "resigned", "replaced") and status != "active":
        raise ValueError(f"{h.name} no longer holds the office ({h.status})")
    _change(db, h.term_id, status, gt, reason, cause_event_id)
    return Holder(hold, h.office, h.name, h.npc_id, status, h.term_id, h.offscreen)


def validate() -> list[str]:
    out = []
    raw = _raw()
    known = set(LC.holds())
    for hold, h in raw["holds"].items():
        if hold not in known:
            out.append(f"offices for unknown hold {hold!r}")
        if "court" not in h or not h["court"].get("key"):
            out.append(f"{hold}: no court")
        for key, d in h["holders"].items():
            if key not in offices():
                out.append(f"{hold}: unknown office {key!r}")
            if not d.get("name"):
                out.append(f"{hold}.{key}: no name")
            if not d.get("offscreen") and not d.get("base_id"):
                out.append(f"{hold}.{key}: neither a base form ID nor off-screen")
        for key in offices():
            if key not in h["holders"]:
                out.append(f"{hold}: nobody holds {key!r}")
    for o in offices().values():
        if not 0 <= o.literacy <= 3:
            out.append(f"office {o.key}: literacy {o.literacy} out of range")
    return out
