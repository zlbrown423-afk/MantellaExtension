"""Rows for the Whiterun Company: events, memories, feelings, profiles, the commission, results, measures.

All functions take an open connection; the caller owns the transaction. Writes go on the active save timeline and
reads go through the ``v_`` views, so an older save sees the company as it was then.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone

from livingworld.company import COMPANY, EVENT_PREFIX, config
from livingworld.store.minors import is_child
from livingworld.territory import store as garrison
from livingworld.wardens import FACTION, site_key
from livingworld.wardens import store as W


def timeline(db) -> int:
    return db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]


def seen_key(db, game_key: str) -> bool:
    """A record the game sent again (after a reload) is stored once per timeline this one can see."""
    return db.execute("SELECT 1 FROM v_visible_event WHERE game_key = ? AND type LIKE 'company.%' LIMIT 1",
                      (game_key,)).fetchone() is not None


def event(db, kind: str, payload: dict, gt: float, *, location: str | None, actors: list[int],
          witnesses: list[int], game_key: str | None) -> int:
    event_id = db.execute(
        "INSERT INTO world_event (timeline_id, type, location, actors_json, payload_json, source, game_time, game_key,"
        " real_time, confidence) VALUES (?,?,?,?,?, 'game', ?,?,?, 1.0)",
        (timeline(db), EVENT_PREFIX + kind, location, json.dumps(actors), json.dumps(payload, sort_keys=True), gt,
         game_key, datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"))).lastrowid
    for npc_id in dict.fromkeys(actors + witnesses):
        if npc_id is not None and not is_child(db, npc_id):
            how = "participated" if npc_id in actors else "saw"
            db.execute("INSERT OR IGNORE INTO event_witness (event_id, npc_id, how) VALUES (?,?,?)", (event_id, npc_id, how))
    return event_id


def remember(db, owner_id: int, content: str, gt: float, event_id: int, *, about: list[int], location: str | None,
             importance: float = 0.6, valence: float = 0.2, intensity: float = 0.4, witnessed: bool = False) -> int | None:
    """A first-person memory for one person only. Children never get one."""
    if is_child(db, owner_id) or is_player(db, owner_id):
        return None
    mem_id = db.execute(
        "INSERT INTO memory (timeline_id, owner_id, kind, content, about_ids_json, location, occurred_gt, importance,"
        " valence, intensity, created_by, source_kind, interpretation, confidence, event_id)"
        " VALUES (?,?, 'episodic', ?,?,?,?,?,?,?, 'perception', ?, NULL, 1.0, ?)",
        (timeline(db), owner_id, content, json.dumps([a for a in about if a != owner_id]), location, gt, importance,
         valence, intensity, "witnessed" if witnessed else "experienced", event_id)).lastrowid
    db.execute("INSERT INTO memory_source (mem_id, event_id) VALUES (?,?)", (mem_id, event_id))
    return mem_id


def feel(db, from_id: int, to_id: int, deltas: dict[str, float], reason: str, gt: float, event_id: int,
         mem_id: int | None = None) -> None:
    """One person's view of another moves a little (a relationship_change row, read through v_relationship)."""
    if from_id == to_id or is_child(db, from_id) or is_child(db, to_id) or not deltas:
        return
    db.execute("INSERT OR IGNORE INTO relationship (from_id, to_id, status, updated_gt) VALUES (?,?,?,?)",
               (from_id, to_id, "stranger", gt))
    db.execute("INSERT INTO relationship_change (timeline_id, from_id, to_id, deltas_json, cause_mem_id,"
               " cause_event_id, reason, game_time) VALUES (?,?,?,?,?,?,?,?)",
               (timeline(db), from_id, to_id, json.dumps({k: round(v, 4) for k, v in deltas.items()}), mem_id,
                event_id, reason, gt))


def feelings(db, from_id: int, to_id: int) -> dict[str, float]:
    r = db.execute("SELECT * FROM v_relationship WHERE from_id = ? AND to_id = ?", (from_id, to_id)).fetchone()
    if r is None:
        return {}
    keys = r.keys()
    return {k: float(r[k] or 0.0) for k in ("trust", "affinity", "respect", "familiarity", "suspicion") if k in keys}


def is_player(db, npc_id: int | None) -> bool:
    return npc_id is not None and db.execute("SELECT 1 FROM npc WHERE npc_id = ? AND is_player = 1",
                                             (npc_id,)).fetchone() is not None


def player_id(db) -> int | None:
    return W.player_id(db)


def name(db, npc_id: int | None) -> str:
    return W.name(db, npc_id)


# ---- soldiers ----

@dataclass(frozen=True)
class Profile:
    npc_id: int
    key: str
    origin: str
    ring: str
    archetype: str
    assignment: str
    game_time: float

    @property
    def soldier(self) -> config.Soldier | None:
        return config.company().soldier(self.key)


def _profile(r) -> Profile:
    return Profile(r["npc_id"], r["key"], r["origin"], r["ring"], r["archetype"], r["assignment"], r["game_time"])


def profile(db, npc_id: int) -> Profile | None:
    r = db.execute("SELECT * FROM v_company_soldier WHERE npc_id = ?", (npc_id,)).fetchone()
    return _profile(r) if r else None


def soldiers(db) -> list[Profile]:
    return [_profile(r) for r in db.execute("SELECT * FROM v_company_soldier WHERE company = ? ORDER BY soldier_id",
                                            (COMPANY,))]


def enrol(db, npc_id: int, s: config.Soldier, gt: float) -> bool:
    """The soldier's profile, his posting in the company and his starting values. Once per soldier per timeline."""
    if profile(db, npc_id) is not None or is_child(db, npc_id):
        return False
    db.execute("INSERT INTO company_soldier (timeline_id, npc_id, company, key, origin, ring, archetype, game_time)"
               " VALUES (?,?,?,?,?,?,?,?)", (timeline(db), npc_id, COMPANY, s.key, s.origin, s.ring, s.archetype, gt))
    det = ensure_detachment(db, gt)
    garrison.assign(db, det.site_key, npc_id, FACTION, gt, rank="warden", duty="company")
    W.set_state(db, npc_id, det.det_id, "available", gt, "game", "mustered")
    for key, v in s.start.items():
        measure(db, "soldier", key, v - 0.5, "starting value", gt, npc_id=npc_id)
    return True


def ensure_detachment(db, gt: float) -> W.Detachment:
    c = config.company()
    found = W.detachment(db, c.key)
    if found is not None:
        return found
    db.execute("INSERT INTO detachment (timeline_id, key, name, site_key, area, hold, founded_gt) VALUES (?,?,?,?,?,?,?)",
               (timeline(db), c.key, c.name, site_key(c.key), c.area, c.hold, gt))
    det = W.detachment(db, c.key)
    pid = player_id(db)
    if pid is not None:   # the player commands the company's training and discipline
        W.add_change(db, det.det_id, "commander", gt, set_by="game", commander_id=pid, reason="the company mustered")
    return W.detachment(db, c.key)


# ---- the commission ----

@dataclass(frozen=True)
class Step:
    status: str
    smith_id: int | None
    price: int
    paid: int
    due_gt: float | None
    detail: dict
    game_time: float


def commission_step(db, status: str, gt: float, *, smith_id: int | None, price: int = 0, paid: int = 0,
                    due: float | None = None, detail: dict | None = None, event_id: int | None = None) -> int:
    return db.execute(
        "INSERT INTO company_commission (timeline_id, company, status, smith_id, price, paid, due_gt, detail_json,"
        " event_id, game_time) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (timeline(db), COMPANY, status, smith_id, max(0, int(price)), max(0, int(paid)), due,
         json.dumps(detail or {}, sort_keys=True), event_id, gt)).lastrowid


def commission(db) -> list[Step]:
    return [Step(r["status"], r["smith_id"], r["price"], r["paid"], r["due_gt"], json.loads(r["detail_json"]),
                 r["game_time"])
            for r in db.execute("SELECT * FROM v_company_commission WHERE company = ? ORDER BY game_time, step_id",
                                (COMPANY,))]


# ---- results and measures ----

def result(db, kind: str, gt: float, *, npc_id: int | None, other_id: int | None = None, score: float | None = None,
           detail: dict | None = None, event_id: int | None = None) -> int:
    return db.execute(
        "INSERT INTO company_result (timeline_id, company, kind, npc_id, other_id, score, detail_json, event_id,"
        " game_time) VALUES (?,?,?,?,?,?,?,?,?)",
        (timeline(db), COMPANY, kind, npc_id, other_id, None if score is None else max(0.0, min(1.0, score)),
         json.dumps(detail or {}, sort_keys=True), event_id, gt)).lastrowid


def results(db, kind: str, limit: int = 10) -> list:
    return db.execute("SELECT * FROM v_company_result WHERE company = ? AND kind = ? ORDER BY game_time DESC,"
                      " result_id DESC LIMIT ?", (COMPANY, kind, limit)).fetchall()


def measure(db, scope: str, key: str, delta: float, reason: str, gt: float, *, npc_id: int | None = None,
            event_id: int | None = None) -> int | None:
    if not delta:
        return None
    return db.execute(
        "INSERT INTO company_measure (timeline_id, company, scope, npc_id, key, delta, reason, event_id, game_time)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (timeline(db), COMPANY, scope, npc_id if scope == "soldier" else None, key, round(delta, 4), reason, event_id,
         gt)).lastrowid
