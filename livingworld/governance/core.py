"""Small shared helpers: the active timeline, people by role, world events, feelings, knowledge, notices."""
from __future__ import annotations

import json

from livingworld.governance import data as D
from livingworld.store.minors import is_child


def timeline(db) -> int:
    return db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]


def player_id(db) -> int | None:
    r = db.execute("SELECT npc_id FROM npc WHERE is_player = 1").fetchone()
    return r[0] if r else None


def name_of(db, npc_id: int | None, default: str = "someone") -> str:
    if not npc_id:
        return default
    r = db.execute("SELECT display_name FROM npc WHERE npc_id = ?", (npc_id,)).fetchone()
    return r[0] if r else default


def npc_by_form(db, plugin: str, base_id: str) -> int | None:
    want = D.norm_form(base_id)
    for npc_id, plug, base in db.execute("SELECT npc_id, plugin, base_form_id FROM npc WHERE is_player = 0"
                                         " ORDER BY npc_id").fetchall():
        if D.norm_form(base) == want and (plug or "").lower() == plugin.lower():
            return npc_id
    return None


def official_id(db, role: str) -> int | None:
    """The NPC who fills this court role in this world, once the player has met them (None before)."""
    o = D.officials().get(role)
    return npc_by_form(db, o.plugin, o.base_id) if o else None


def official_name(role: str) -> str:
    o = D.officials().get(role)
    return o.name if o else role


def role_of(db, npc_id: int) -> str | None:
    for role in D.officials():
        if official_id(db, role) == npc_id:
            return role
    return None


def event(db, etype: str, gt: float, actors: list[int], payload: dict, *, location: str | None = "Dragonsreach",
          source: str = "sim", witnesses: list[int] | tuple = ()) -> int:
    cur = db.execute("INSERT INTO world_event (timeline_id, type, location, actors_json, payload_json, source, game_time)"
                     " VALUES (?,?,?,?,?,?,?)",
                     (timeline(db), etype, location, json.dumps(actors), json.dumps(payload), source, gt))
    eid = cur.lastrowid
    for a in actors:
        if a and not is_child(db, a):
            db.execute("INSERT OR IGNORE INTO event_witness (event_id, npc_id, how) VALUES (?,?,'participated')", (eid, a))
    for w in witnesses:
        if w and w not in actors and not is_child(db, w):
            db.execute("INSERT OR IGNORE INTO event_witness (event_id, npc_id, how) VALUES (?,?,'saw')", (eid, w))
    return eid


def feel(db, from_id: int | None, to_id: int | None, deltas: dict, reason: str, gt: float, event_id: int | None = None) -> bool:
    """One relationship change (from_id's feelings towards to_id). Children and self-regard are left out."""
    if not from_id or not to_id or from_id == to_id or is_child(db, from_id):
        return False
    deltas = {k: float(v) for k, v in deltas.items() if k in ("affinity", "trust", "respect") and v}
    if not deltas:
        return False
    db.execute("INSERT OR IGNORE INTO relationship (from_id, to_id, status, updated_gt) VALUES (?,?,?,?)",
               (from_id, to_id, "acquaintance", gt))
    db.execute("INSERT INTO relationship_change (timeline_id, from_id, to_id, deltas_json, cause_event_id, reason,"
               " game_time) VALUES (?,?,?,?,?,?,?)", (timeline(db), from_id, to_id, json.dumps(deltas), event_id, reason, gt))
    return True


def regard(db, from_id: int | None, to_id: int | None) -> float | None:
    if not from_id or not to_id:
        return None
    r = db.execute("SELECT trust, affinity, respect FROM v_relationship WHERE from_id = ? AND to_id = ?",
                   (from_id, to_id)).fetchone()
    return None if r is None else round((r[0] + r[1] + r[2]) / 3.0, 4)


def know(db, holder: int | None, subject: int | None, value: str, gt: float, event_id: int | None,
         predicate: str = "court_decision", importance: float = 0.5) -> int | None:
    """``holder`` saw or took part in this (first-hand): a knowledge row about ``subject`` (usually the player)."""
    if not holder or is_child(db, holder):
        return None
    topic = None if subject else "Whiterun court"
    cur = db.execute("INSERT INTO knowledge (timeline_id, holder_id, subject_id, topic, predicate, value, origin,"
                     " source_event_id, confidence, privacy, importance, learned_gt) VALUES (?,?,?,?,?,?,'witnessed',?,1.0,"
                     "'public',?,?)", (timeline(db), holder, subject if subject != holder else None,
                                       topic if subject != holder else "Whiterun court", predicate, value, event_id,
                                       importance, gt))
    return cur.lastrowid


def notice(db, text: str, gt: float) -> int:
    cur = db.execute("INSERT INTO gov_notice (timeline_id, hold, text, created_gt) VALUES (?,?,?,?)",
                     (timeline(db), D.hold(), text, gt))
    return cur.lastrowid


def take_notices(db, gt: float, limit: int = 3) -> list[str]:
    """Notices the player has not been shown yet (oldest first), marked shown now."""
    rows = db.execute("SELECT n.notice_id, n.text FROM v_gov_notice n WHERE n.hold = ? AND NOT EXISTS"
                      " (SELECT 1 FROM v_gov_notice_shown s WHERE s.notice_id = n.notice_id)"
                      " ORDER BY n.created_gt, n.notice_id LIMIT ?", (D.hold(), limit)).fetchall()
    for nid, _ in rows:
        db.execute("INSERT OR IGNORE INTO gov_notice_shown (notice_id, timeline_id, shown_gt) VALUES (?,?,?)",
                   (nid, timeline(db), gt))
    return [t for _, t in rows]


def gold_words(n: int) -> str:
    """Rounded, for prompt lines: 'about 4,200 gold'."""
    n = int(n)
    if abs(n) < 100:
        return f"{n} gold"
    step = 100 if abs(n) < 2000 else 500
    return f"about {int(round(n / step) * step):,} gold"
