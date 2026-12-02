"""Rows for detachments: the detachment and its commander, availability, shifts, cover identities, decisions.

All functions take an open connection; the caller owns the transaction. Every write goes on the active save
timeline; every read goes through the ``v_`` views, so an older save sees the detachment as it was then.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

from livingworld.store.minors import is_child
from livingworld.territory import store as garrison
from livingworld.wardens import EVENT_PREFIX, FACTION, site_key
from livingworld.wardens.config import Detachment as Config, Person

STATES = ("available", "off_duty", "injured", "missing", "intel_duty", "suspended", "dead")
COVER_ORIGINS = ("assigned", "commander", "player", "told", "deduced", "witnessed", "exposed")


def timeline(db) -> int:
    return db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]


@dataclass(frozen=True)
class Detachment:
    det_id: int
    key: str
    name: str
    site_key: str
    area: str
    hold: str | None
    commander_id: int | None
    status: str
    founded_gt: float


def _det(r) -> Detachment:
    return Detachment(r["det_id"], r["key"], r["name"], r["site_key"], r["area"], r["hold"], r["commander_id"],
                      r["status"], r["founded_gt"])


def detachment(db, key: str) -> Detachment | None:
    r = db.execute("SELECT * FROM v_detachment WHERE key = ? ORDER BY founded_gt, det_id LIMIT 1", (key,)).fetchone()
    return _det(r) if r else None


def detachments(db) -> list[Detachment]:
    return [_det(r) for r in db.execute("SELECT * FROM v_detachment ORDER BY founded_gt, det_id")]


def detachment_of_site(db, site: str) -> Detachment | None:
    r = db.execute("SELECT * FROM v_detachment WHERE site_key = ? ORDER BY founded_gt, det_id LIMIT 1", (site,)).fetchone()
    return _det(r) if r else None


def event(db, kind: str, payload: dict, gt: float, location: str | None = None, witnesses: list[int] | None = None) -> int:
    """A ``wardens.<kind>`` world event. ``actors`` stay empty on purpose: a detachment's business is secret, so the
    gossip appraisal must never turn it into a claim about a person. Only listed witnesses (if any) hold it."""
    event_id = db.execute(
        "INSERT INTO world_event (timeline_id, type, location, actors_json, payload_json, source, game_time)"
        " VALUES (?,?,?, '[]', ?, 'game', ?)",
        (timeline(db), EVENT_PREFIX + kind, location, json.dumps(payload, sort_keys=True), gt)).lastrowid
    for npc_id in dict.fromkeys(witnesses or []):
        if npc_id is not None and not is_child(db, npc_id):
            db.execute("INSERT OR IGNORE INTO event_witness (event_id, npc_id, how) VALUES (?,?, 'saw')", (event_id, npc_id))
    return event_id


def ensure_detachment(db, cfg: Config, gt: float) -> Detachment:
    found = detachment(db, cfg.key)
    if found is not None:
        return found
    db.execute("INSERT INTO detachment (timeline_id, key, name, site_key, area, hold, founded_gt) VALUES (?,?,?,?,?,?,?)",
               (timeline(db), cfg.key, cfg.name, site_key(cfg.key), cfg.area, cfg.hold, gt))
    return detachment(db, cfg.key)


def add_change(db, det_id: int, kind: str, gt: float, *, set_by: str, commander_id: int | None = None,
               status: str | None = None, setting_key: str | None = None, value=None, reason: str = "",
               event_id: int | None = None) -> int:
    return db.execute(
        "INSERT INTO detachment_change (timeline_id, det_id, kind, commander_id, status, setting_key, value_json, reason,"
        " set_by, event_id, game_time) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (timeline(db), det_id, kind, commander_id, status, setting_key, json.dumps(value), reason, set_by, event_id,
         gt)).lastrowid


def setting(db, det_id: int, key: str, default=None):
    r = db.execute("SELECT value_json FROM v_detachment_change WHERE det_id = ? AND kind = 'setting' AND setting_key = ?"
                   " ORDER BY game_time DESC, change_id DESC LIMIT 1", (det_id, key)).fetchone()
    return json.loads(r[0]) if r else default


# ---- people ----

def find_person(db, p: Person) -> int | None:
    r = db.execute("SELECT npc_id FROM npc WHERE plugin = ? AND base_form_id = ?"
                   " ORDER BY (ref_form_id = ?) DESC, is_child, npc_id LIMIT 1", (p.plugin, p.base_id, p.ref_id)).fetchone()
    return r[0] if r else None


def ensure_person(db, p: Person, gt: float) -> int:
    """The person's ``npc`` row, created ahead of their first conversation if the game has not shown them yet. The
    key matches what the game sends (plugin, plugin-relative base and reference IDs), so the row is the same one
    Mantella finds when they first speak."""
    found = find_person(db, p)
    if found is not None:
        return found
    return db.execute("INSERT INTO npc (plugin, base_form_id, ref_form_id, display_name, sex, is_player, created_gt)"
                      " VALUES (?,?,?,?,?,0,?)", (p.plugin, p.base_id, p.ref_id, p.name,
                                                  p.sex if p.sex in ("male", "female") else None, gt)).lastrowid


def name(db, npc_id: int | None) -> str:
    if npc_id is None:
        return "nobody"
    r = db.execute("SELECT display_name FROM npc WHERE npc_id = ?", (npc_id,)).fetchone()
    return r[0] if r else f"#{npc_id}"


def player_id(db) -> int | None:
    r = db.execute("SELECT npc_id FROM npc WHERE is_player = 1").fetchone()
    return r[0] if r else None


# ---- roster (the territory garrison roster under site key det:<key>) ----

def roster(db, det: Detachment) -> list[garrison.Post]:
    return garrison.roster(db, det.site_key, FACTION)


def wardens(db, det: Detachment) -> list[garrison.Post]:
    """Everyone posted to the detachment except its commander."""
    return [p for p in roster(db, det) if p.rank != "commander"]


def posting(db, npc_id: int) -> tuple[Detachment, garrison.Post] | None:
    """The detachment this person serves in now, with their posting, or None."""
    post = garrison.post_of(db, npc_id)
    if post is None or post.faction != FACTION:
        return None
    det = detachment_of_site(db, post.site_key)
    return (det, post) if det is not None else None


# ---- availability ----

def set_state(db, npc_id: int, det_id: int, state: str, gt: float, origin: str, note: str = "") -> int:
    if state not in STATES:
        raise ValueError(f"unknown personnel state {state!r}")
    return db.execute("INSERT INTO personnel_state (timeline_id, npc_id, det_id, state, origin, note, game_time)"
                      " VALUES (?,?,?,?,?,?,?)", (timeline(db), npc_id, det_id, state, origin, note, gt)).lastrowid


def state_of(db, npc_id: int) -> str:
    r = db.execute("SELECT state FROM v_personnel_state WHERE npc_id = ?", (npc_id,)).fetchone()
    return r[0] if r else "available"


# ---- shifts ----

@dataclass(frozen=True)
class Shift:
    npc_id: int
    post_key: str | None
    start_hour: int
    end_hour: int
    set_by: str
    game_time: float

    def covers(self, hour: float) -> bool:
        h = hour % 24
        if self.start_hour < self.end_hour:
            return self.start_hour <= h < self.end_hour
        return h >= self.start_hour or h < self.end_hour


def set_shift(db, det_id: int, npc_id: int, post_key: str | None, start: int, end: int, gt: float, *, set_by: str,
              reason: str = "", decision_id: int | None = None) -> int | None:
    """Give someone a shift. The same shift again writes nothing (returns None)."""
    now = shift_of(db, npc_id)
    if now is not None and (now.post_key, now.start_hour, now.end_hour) == (post_key, start % 24, end % 24):
        return None
    return db.execute(
        "INSERT INTO patrol_shift (timeline_id, det_id, npc_id, post_key, start_hour, end_hour, set_by, decision_id,"
        " reason, game_time) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (timeline(db), det_id, npc_id, post_key, start % 24, end % 24, set_by, decision_id, reason, gt)).lastrowid


def shift_of(db, npc_id: int) -> Shift | None:
    r = db.execute("SELECT * FROM v_patrol_shift WHERE npc_id = ?", (npc_id,)).fetchone()
    return Shift(r["npc_id"], r["post_key"], r["start_hour"], r["end_hour"], r["set_by"], r["game_time"]) if r else None


# ---- cover identities ----

@dataclass(frozen=True)
class Cover:
    npc_id: int
    det_id: int
    public_org: str
    public_role: str
    true_org: str
    game_time: float


def establish_cover(db, npc_id: int, det_id: int, public_org: str, public_role: str, gt: float) -> int | None:
    now = cover_of(db, npc_id)
    if now is not None and (now.det_id, now.public_org, now.public_role) == (det_id, public_org, public_role):
        return None
    return db.execute("INSERT INTO cover_identity (timeline_id, npc_id, det_id, public_org, public_role, game_time)"
                      " VALUES (?,?,?,?,?,?)", (timeline(db), npc_id, det_id, public_org, public_role, gt)).lastrowid


def end_cover(db, npc_id: int, gt: float, note: str = "") -> bool:
    now = cover_of(db, npc_id)
    if now is None:
        return False
    db.execute("INSERT INTO cover_identity (timeline_id, npc_id, det_id, public_org, public_role, status, note, game_time)"
               " VALUES (?,?,?,?,?, 'ended', ?, ?)", (timeline(db), npc_id, now.det_id, now.public_org, now.public_role,
                                                      note, gt))
    return True


def cover_of(db, npc_id: int) -> Cover | None:
    r = db.execute("SELECT * FROM v_cover_identity WHERE npc_id = ?", (npc_id,)).fetchone()
    return Cover(r["npc_id"], r["det_id"], r["public_org"], r["public_role"], r["true_org"], r["game_time"]) if r else None


def learn_cover(db, holder_id: int, npc_id: int, origin: str, gt: float, *, told_by: int | None = None,
                note: str = "") -> bool:
    """Record that ``holder_id`` knows ``npc_id``'s true allegiance. Children never learn it; a second source for the
    same pair changes nothing (the first way they learned it stands)."""
    if origin not in COVER_ORIGINS:
        raise ValueError(f"unknown cover origin {origin!r}")
    if holder_id == npc_id or is_child(db, holder_id) or (told_by is not None and told_by == holder_id):
        return False
    if knows_cover(db, holder_id, npc_id):
        return False
    db.execute("INSERT INTO cover_knowledge (timeline_id, holder_id, npc_id, origin, told_by_id, note, game_time)"
               " VALUES (?,?,?,?,?,?,?)", (timeline(db), holder_id, npc_id, origin, told_by, note, gt))
    return True


def knows_cover(db, holder_id: int, npc_id: int) -> bool:
    return db.execute("SELECT 1 FROM v_cover_knowledge WHERE holder_id = ? AND npc_id = ?",
                      (holder_id, npc_id)).fetchone() is not None


def cover_holders(db, npc_id: int) -> list:
    return db.execute("SELECT * FROM v_cover_knowledge WHERE npc_id = ? ORDER BY game_time, know_id", (npc_id,)).fetchall()


def covers_known_by(db, holder_id: int) -> list:
    return db.execute("SELECT * FROM v_cover_knowledge WHERE holder_id = ? ORDER BY game_time, know_id",
                      (holder_id,)).fetchall()


# ---- decisions ----

def decide(db, det_id: int, commander_id: int | None, kind: str, authority: str, outcome: str, gt: float, *,
           reason: str = "", decided_by: str = "rules", answers: int | None = None, detail: dict | None = None) -> int:
    return db.execute(
        "INSERT INTO command_decision (timeline_id, det_id, commander_id, kind, authority, outcome, reason, decided_by,"
        " answers_id, detail_json, game_time) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (timeline(db), det_id, commander_id, kind, authority, outcome, reason, decided_by, answers,
         json.dumps(detail or {}, sort_keys=True), gt)).lastrowid


def decisions(db, det_id: int, limit: int = 20) -> list:
    return db.execute("SELECT * FROM v_command_decision WHERE det_id = ? ORDER BY game_time DESC, decision_id DESC LIMIT ?",
                      (det_id, limit)).fetchall()
