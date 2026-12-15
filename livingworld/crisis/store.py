"""Rows for the Whiterun Crisis: events, memories, feelings, faction stances, the crisis phase and planned moves.

All functions take an open connection; the caller owns the transaction. Writes go on the active save timeline and
reads go through the ``v_`` views, so an older save sees the crisis as it was then.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone

from livingworld.crisis import DIMENSIONS, EVENT_PREFIX, PHASES
from livingworld.crisis import config
from livingworld.store.minors import is_child


def timeline(db) -> int:
    return db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]


def player_id(db) -> int | None:
    r = db.execute("SELECT npc_id FROM npc WHERE is_player = 1").fetchone()
    return r[0] if r else None


def is_player(db, npc_id: int | None) -> bool:
    return npc_id is not None and npc_id == player_id(db)


def name(db, npc_id: int | None) -> str:
    if npc_id is None:
        return "someone"
    r = db.execute("SELECT display_name FROM npc WHERE npc_id = ?", (npc_id,)).fetchone()
    return r[0] if r else "someone"


def find_npc(db, words: str) -> int | None:
    """An npc by display name (whole name, then a first name), adults only, never the player."""
    w = (words or "").strip().lower()
    if not w:
        return None
    rows = db.execute("SELECT npc_id, display_name FROM npc WHERE is_player = 0 AND is_child = 0 ORDER BY npc_id").fetchall()
    for npc_id, nm in rows:
        if nm.lower() == w:
            return npc_id
    for npc_id, nm in rows:
        if nm.lower() in w or w in nm.lower():
            return npc_id
    for npc_id, nm in rows:
        if nm.lower().split()[0] in w.split():
            return npc_id
    return None


# ---- events and memories ----

def seen_key(db, game_key: str) -> bool:
    return db.execute("SELECT 1 FROM v_visible_event WHERE game_key = ? AND type LIKE 'crisis.%' LIMIT 1",
                      (game_key,)).fetchone() is not None


def event(db, kind: str, payload: dict, gt: float, *, location: str | None, actors: list[int],
          witnesses: list[int] = (), source: str = "sim", game_key: str | None = None) -> int:
    event_id = db.execute(
        "INSERT INTO world_event (timeline_id, type, location, actors_json, payload_json, source, game_time, game_key,"
        " real_time, confidence) VALUES (?,?,?,?,?,?,?,?,?, 1.0)",
        (timeline(db), EVENT_PREFIX + kind, location, json.dumps([a for a in actors if a is not None]),
         json.dumps(payload, sort_keys=True), source, gt, game_key,
         datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"))).lastrowid
    for npc_id in dict.fromkeys(list(actors) + list(witnesses)):
        if npc_id is not None and not is_child(db, npc_id):
            how = "participated" if npc_id in actors else "saw"
            db.execute("INSERT OR IGNORE INTO event_witness (event_id, npc_id, how) VALUES (?,?,?)", (event_id, npc_id, how))
    return event_id


def remember(db, owner_id: int, content: str, gt: float, event_id: int, *, about: list[int], location: str | None,
             importance: float = 0.7, valence: float = 0.0, intensity: float = 0.5, how: str = "experienced",
             created_by: str = "perception") -> int | None:
    """A first-person memory for one person only. Children and the player never get one."""
    if is_child(db, owner_id) or is_player(db, owner_id):
        return None
    if db.execute("SELECT 1 FROM memory WHERE owner_id = ? AND event_id = ? AND timeline_id = ?",
                  (owner_id, event_id, timeline(db))).fetchone():
        return None
    mem_id = db.execute(
        "INSERT INTO memory (timeline_id, owner_id, kind, content, about_ids_json, location, occurred_gt, importance,"
        " valence, intensity, created_by, source_kind, interpretation, confidence, event_id)"
        " VALUES (?,?, 'episodic', ?,?,?,?,?,?,?,?,?, NULL, 1.0, ?)",
        (timeline(db), owner_id, content, json.dumps([a for a in about if a is not None and a != owner_id]), location,
         gt, importance, valence, intensity, created_by, how, event_id)).lastrowid
    db.execute("INSERT INTO memory_source (mem_id, event_id) VALUES (?,?)", (mem_id, event_id))
    return mem_id


def feel(db, from_id: int, to_id: int, deltas: dict[str, float], reason: str, gt: float, event_id: int,
         mem_id: int | None = None) -> None:
    """One person's view of another moves (a relationship_change row, read through v_relationship)."""
    if from_id == to_id or is_child(db, from_id) or is_child(db, to_id) or not deltas:
        return
    db.execute("INSERT OR IGNORE INTO relationship (from_id, to_id, status, updated_gt) VALUES (?,?,?,?)",
               (from_id, to_id, "stranger", gt))
    db.execute("INSERT INTO relationship_change (timeline_id, from_id, to_id, deltas_json, cause_mem_id,"
               " cause_event_id, reason, game_time) VALUES (?,?,?,?,?,?,?,?)",
               (timeline(db), from_id, to_id, json.dumps({k: round(v, 4) for k, v in deltas.items()}), mem_id,
                event_id, reason, gt))


def claim(db, subject_id: int, phrase: str, gt: float, event_id: int, *, location: str | None,
          valence: float = 0.0, magnitude: float = 0.7, sensitivity: str = "public") -> int:
    """A spreadable statement tied to the event's truth; every perceiver of the event gets their own copy
    (social/claims.py), and from there it travels only through people who talk to each other."""
    from livingworld.social import claims
    claim_id = db.execute(
        "INSERT INTO claim (timeline_id, subject_id, act, object_id, detail, valence, magnitude, location, game_time,"
        " truth_event_id, sensitivity) VALUES (?,?, 'reported', NULL, ?,?,?,?,?,?,?)",
        (timeline(db), subject_id, phrase, valence, magnitude, location, gt, event_id, sensitivity)).lastrowid
    ids = [r[0] for r in db.execute("SELECT npc_id FROM event_witness WHERE event_id = ?", (event_id,))]
    claims.witnesses_added(db, event_id, ids)
    return claim_id


def knows(db, holder_id: int, topic: str, predicate: str, value: str, gt: float, *, event_id: int | None,
          origin: str = "inferred", told_by: int | None = None, privacy: str = "private",
          importance: float = 0.8) -> int | None:
    """A topic fact in one person's head (knowledge row). origin 'inferred' = noticed it themselves."""
    if is_child(db, holder_id) or is_player(db, holder_id):
        return None
    old = db.execute("SELECT know_id FROM knowledge WHERE holder_id = ? AND topic = ? AND predicate = ?"
                     " AND superseded_by IS NULL AND timeline_id = ?", (holder_id, topic, predicate, timeline(db))).fetchall()
    know_id = db.execute(
        "INSERT INTO knowledge (timeline_id, holder_id, subject_id, topic, predicate, value, origin, told_by_id,"
        " source_event_id, confidence, privacy, importance, learned_gt) VALUES (?,?,NULL,?,?,?,?,?,?,1.0,?,?,?)",
        (timeline(db), holder_id, topic, predicate, value, origin, told_by, event_id, privacy, importance,
         gt)).lastrowid
    for (k,) in old:
        db.execute("UPDATE knowledge SET superseded_by = ? WHERE know_id = ?", (know_id, k))
    return know_id


# ---- faction stances ----

def _clip(dim: str, v: float) -> float:
    lo = 0.0 if dim == "grievance" else -1.0
    return round(max(lo, min(1.0, v)), 4)


def stance(db, a: str, b: str) -> dict[str, float]:
    """How party a regards party b now: the latest change per dimension, else the configured starting value."""
    start = config.cfg()["stances"].get(f"{a}>{b}", {})
    out = {d: float(start.get(d, 0.0)) for d in DIMENSIONS}
    for dim, value in db.execute("SELECT dimension, value FROM v_faction_stance WHERE from_party = ? AND to_party = ?",
                                 (a, b)):
        out[dim] = float(value)
    return out


def move_stance(db, a: str, b: str, deltas: dict[str, float], source: str, reason: str, gt: float,
                event_id: int | None = None) -> dict[str, float]:
    now = stance(db, a, b)
    for dim, dv in deltas.items():
        if dim not in DIMENSIONS or not dv:
            continue
        new = _clip(dim, now[dim] + dv)
        if new == now[dim]:
            continue
        db.execute("INSERT INTO faction_stance_change (timeline_id, from_party, to_party, dimension, value, delta, source,"
                   " reason, event_id, game_time) VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (timeline(db), a, b, dim, new, round(new - now[dim], 4), source, reason, event_id, gt))
        now[dim] = new
    return now


# ---- the crisis itself ----

@dataclass(frozen=True)
class State:
    phase: str
    pressure: float
    since_gt: float           # when this phase began
    changed_gt: float         # the latest change of any kind


def state(db) -> State:
    k = config.key()
    row = db.execute("SELECT phase, pressure, game_time FROM v_crisis WHERE crisis_key = ?", (k,)).fetchone()
    if row is None:
        return State("dormant", 0.0, 0.0, 0.0)
    phase, pressure, changed = row
    since = db.execute(
        "SELECT MIN(c.game_time) FROM crisis_change c JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id"
        " AND c.game_time <= s.cutoff_gt WHERE c.crisis_key = ? AND c.phase = ? AND c.game_time > COALESCE(("
        "  SELECT MAX(c2.game_time) FROM crisis_change c2 JOIN v_timeline_scope s2 ON s2.timeline_id = c2.timeline_id"
        "  AND c2.game_time <= s2.cutoff_gt WHERE c2.crisis_key = ? AND c2.phase <> ?), -1e9)",
        (k, phase, k, phase)).fetchone()[0]
    return State(phase, float(pressure), float(since if since is not None else changed), float(changed))


def set_state(db, phase: str, pressure: float, source: str, reason: str, gt: float, event_id: int | None = None) -> State:
    if phase not in PHASES:
        raise ValueError(f"unknown crisis phase {phase!r}")
    pressure = round(max(0.0, min(1.0, pressure)), 4)
    db.execute("INSERT INTO crisis_change (timeline_id, crisis_key, phase, pressure, source, reason, event_id, game_time)"
               " VALUES (?,?,?,?,?,?,?,?)", (timeline(db), config.key(), phase, pressure, source, reason, event_id, gt))
    return state(db)


def history(db, limit: int = 8) -> list:
    return db.execute("SELECT phase, pressure, source, reason, game_time FROM crisis_change c"
                      " JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id AND c.game_time <= s.cutoff_gt"
                      " WHERE crisis_key = ? ORDER BY game_time DESC, change_id DESC LIMIT ?",
                      (config.key(), limit)).fetchall()


def events(db, kind: str | None = None) -> list:
    if kind:
        return db.execute("SELECT * FROM v_visible_event WHERE type = ? ORDER BY game_time, event_id",
                          (EVENT_PREFIX + kind,)).fetchall()
    return db.execute("SELECT * FROM v_visible_event WHERE type LIKE 'crisis.%' ORDER BY game_time, event_id").fetchall()


def decisions(db, since_gt: float = -1e9) -> list[str]:
    """Kinds of the player's (and the world's) recorded crisis decisions since a time, oldest first."""
    return [json.loads(r["payload_json"]).get("decision") for r in events(db, "decision") if r["game_time"] >= since_gt]


# ---- planned moves ----

def plan(db, actor: str, kind: str, reason: str, gt: float, *, due_gt: float | None = None, target: str | None = None,
         doctrine: str | None = None) -> int:
    move_id = db.execute("INSERT INTO crisis_move (timeline_id, crisis_key, actor, kind, target, reason, doctrine, due_gt,"
                         " decided_gt) VALUES (?,?,?,?,?,?,?,?,?)",
                         (timeline(db), config.key(), actor, kind, target, reason, doctrine,
                          gt if due_gt is None else due_gt, gt)).lastrowid
    move_status(db, move_id, "planned", "", gt)
    return move_id


def move_status(db, move_id: int, status: str, reason: str, gt: float, event_id: int | None = None) -> None:
    db.execute("INSERT INTO crisis_move_change (timeline_id, move_id, status, reason, event_id, game_time) VALUES (?,?,?,?,?,?)",
               (timeline(db), move_id, status, reason, event_id, gt))


def moves(db, status: tuple[str, ...] | None = None, kind: str | None = None) -> list:
    sql = "SELECT * FROM v_crisis_move WHERE crisis_key = ?"
    args: list = [config.key()]
    if status:
        sql += " AND status IN (%s)" % ",".join("?" * len(status))
        args += list(status)
    if kind:
        sql += " AND kind = ?"
        args.append(kind)
    return db.execute(sql + " ORDER BY decided_gt, move_id", args).fetchall()


def last_move_gt(db, kind: str) -> float | None:
    r = db.execute("SELECT MAX(decided_gt) FROM v_crisis_move WHERE crisis_key = ? AND kind = ? AND status <> 'cancelled'",
                   (config.key(), kind)).fetchone()
    return r[0] if r and r[0] is not None else None
