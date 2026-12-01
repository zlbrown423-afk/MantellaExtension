"""Correct a hit the world misread: a bump stored as an assault (migration 032, perception/contact.py).

Nothing is deleted. One ``event_reclass`` row says what the event really was and why; ``event_reclass_effect``
lists every row it touched, so the correction can be audited and undone exactly:

* the memories of it are hidden (superseded by themselves), as are the knowledge copies of its gossip claim,
  including copies passed on to people who only heard about it;
* the relationship and standing changes it caused are marked void, so ``v_relationship`` and ``v_standing``
  stop counting them (the rows stay);
* each holder's opinions are reviewed again (``reputation.review``): a "violent and dangerous" opinion that no
  longer has evidence behind it is dropped by a new belief row; the old row stays in the history.

The event row itself is never changed. Undo writes another reclass row that restores exactly what the first
one touched.

    python -m livingworld.perception.reclassify <world.sqlite> --list [--days 30]
    python -m livingworld.perception.reclassify <world.sqlite> <event_id> collision --note "..." [--apply]
    python -m livingworld.perception.reclassify <world.sqlite> --undo <reclass_id> [--apply]

Without ``--apply`` it only shows what would change. Only for the live world with the game and Mantella closed,
and only for events the player confirms.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone

from livingworld.perception.contact import INTENTIONAL, INTENTS

SOURCES = ("player_confirmed", "admin")


@dataclass
class Plan:
    event_id: int
    old_intent: str | None
    new_intent: str
    memories: list[int] = field(default_factory=list)
    knowledge: list[int] = field(default_factory=list)
    relationship_changes: list[int] = field(default_factory=list)
    standing_changes: list[int] = field(default_factory=list)
    holders: list[tuple[int, int]] = field(default_factory=list)   # (holder, subject) whose opinions to review
    reclass_id: int | None = None

    def summary(self) -> str:
        return (f"event {self.event_id}: {self.old_intent or 'attack (no intent recorded)'} -> {self.new_intent}; "
                f"hides {len(self.memories)} memories and {len(self.knowledge)} knowledge copies, voids "
                f"{len(self.relationship_changes)} relationship and {len(self.standing_changes)} standing changes")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def candidates(db: sqlite3.Connection, days: float = 30.0) -> list[dict]:
    """Violence events of the last ``days`` game days that were not counted as a crime by the game: the ones a
    bump could have caused. Newest first, with who was hit and how many memories it left."""
    latest = db.execute("SELECT MAX(game_time) FROM world_event").fetchone()[0] or 0.0
    rows = db.execute(
        "SELECT e.event_id, e.game_time, e.location, e.payload_json, e.actors_json FROM world_event e"
        " WHERE e.type = 'violence' AND e.game_time >= ? ORDER BY e.game_time DESC", (latest - days,)).fetchall()
    out = []
    for event_id, gt, location, payload, actors in rows:
        p = json.loads(payload or "{}")
        if p.get("via") == "assault" or _current_intent(db, event_id, p) != INTENTIONAL:
            continue
        ids = json.loads(actors or "[]")
        names = [db.execute("SELECT display_name FROM npc WHERE npc_id = ?", (i,)).fetchone()[0] for i in ids]
        mems = db.execute("SELECT COUNT(*) FROM memory WHERE event_id = ? AND superseded_by IS NULL",
                          (event_id,)).fetchone()[0]
        out.append({"event_id": event_id, "game_time": gt, "location": location, "weapon": p.get("weapon") or "",
                    "via": p.get("via"), "actor": names[0] if names else "?", "target": names[1] if len(names) > 1 else "?",
                    "memories": mems})
    return out


def _current_intent(db, event_id: int, payload: dict) -> str:
    row = db.execute("SELECT new_intent FROM event_reclass WHERE event_id = ? ORDER BY reclass_id DESC LIMIT 1",
                     (event_id,)).fetchone()
    if row:
        return row[0]
    return payload.get("intent") or INTENTIONAL


def plan(db: sqlite3.Connection, event_id: int, new_intent: str) -> Plan:
    if new_intent not in INTENTS:
        raise ValueError(f"intent must be one of {INTENTS}")
    row = db.execute("SELECT type, payload_json FROM world_event WHERE event_id = ?", (event_id,)).fetchone()
    if row is None:
        raise ValueError(f"no event {event_id}")
    if row[0] != "violence":
        raise ValueError(f"event {event_id} is {row[0]}, not a hit")
    old = _current_intent(db, event_id, json.loads(row[1] or "{}"))
    if old == new_intent:
        raise ValueError(f"event {event_id} is already {new_intent}")
    if new_intent == INTENTIONAL:
        raise ValueError("making an event an attack again is done with --undo of the correction")
    p = Plan(event_id, old, new_intent)
    p.memories = [r[0] for r in db.execute("SELECT mem_id FROM memory WHERE event_id = ? AND superseded_by IS NULL",
                                           (event_id,))]
    claims = [r[0] for r in db.execute("SELECT claim_id FROM claim WHERE truth_event_id = ?", (event_id,))]
    if claims:
        marks = ",".join("?" * len(claims))
        p.knowledge = [r[0] for r in db.execute(
            f"SELECT know_id FROM knowledge WHERE claim_id IN ({marks}) AND superseded_by IS NULL", claims)]
    marks_m = ",".join("?" * len(p.memories)) or "NULL"
    p.relationship_changes = [r[0] for r in db.execute(
        f"SELECT change_id FROM relationship_change WHERE void_reclass_id IS NULL AND (cause_event_id = ?"
        f" OR cause_mem_id IN ({marks_m}))", (event_id, *p.memories))]
    marks_c = ",".join("?" * len(claims)) or "NULL"
    p.standing_changes = [r[0] for r in db.execute(
        f"SELECT change_id FROM standing_change WHERE void_reclass_id IS NULL AND (cause_event_id = ?"
        f" OR claim_id IN ({marks_c}))", (event_id, *claims))]
    if p.standing_changes:
        marks_s = ",".join("?" * len(p.standing_changes))
        p.holders = [tuple(r) for r in db.execute(
            f"SELECT DISTINCT holder_id, subject_id FROM standing_change WHERE change_id IN ({marks_s})",
            p.standing_changes)]
    return p


def apply(db: sqlite3.Connection, p: Plan, reason: str, source: str = "player_confirmed") -> Plan:
    if source not in SOURCES:
        raise ValueError(f"source must be one of {SOURCES}")
    rid = db.execute("INSERT INTO event_reclass (event_id, old_intent, new_intent, reason, source, real_time)"
                     " VALUES (?,?,?,?,?,?)", (p.event_id, p.old_intent, p.new_intent, reason, source, _now())).lastrowid
    p.reclass_id = rid
    effects = ([("memory", m) for m in p.memories] + [("knowledge", k) for k in p.knowledge]
               + [("relationship_change", c) for c in p.relationship_changes]
               + [("standing_change", c) for c in p.standing_changes])
    db.executemany("INSERT INTO event_reclass_effect (reclass_id, kind, row_id) VALUES (?,?,?)",
                   [(rid, k, r) for k, r in effects])
    db.executemany("UPDATE memory SET superseded_by = mem_id WHERE mem_id = ? AND superseded_by IS NULL",
                   [(m,) for m in p.memories])
    db.executemany("UPDATE knowledge SET superseded_by = know_id WHERE know_id = ? AND superseded_by IS NULL",
                   [(k,) for k in p.knowledge])
    db.executemany("UPDATE relationship_change SET void_reclass_id = ? WHERE change_id = ?",
                   [(rid, c) for c in p.relationship_changes])
    db.executemany("UPDATE standing_change SET void_reclass_id = ? WHERE change_id = ?",
                   [(rid, c) for c in p.standing_changes])
    _review(db, p.event_id, p.holders)
    return p


def undo(db: sqlite3.Connection, reclass_id: int, reason: str, source: str = "player_confirmed",
         dry_run: bool = False) -> Plan:
    row = db.execute("SELECT event_id, old_intent, new_intent, undo_of FROM event_reclass WHERE reclass_id = ?",
                     (reclass_id,)).fetchone()
    if row is None:
        raise ValueError(f"no correction {reclass_id}")
    event_id, old, new, undo_of = row
    if undo_of is not None:
        raise ValueError(f"correction {reclass_id} is itself an undo")
    if db.execute("SELECT 1 FROM event_reclass WHERE undo_of = ?", (reclass_id,)).fetchone():
        raise ValueError(f"correction {reclass_id} was already undone")
    effects = db.execute("SELECT kind, row_id FROM event_reclass_effect WHERE reclass_id = ?", (reclass_id,)).fetchall()
    p = Plan(event_id, new, old or INTENTIONAL)
    for kind, rid in effects:
        {"memory": p.memories, "knowledge": p.knowledge, "relationship_change": p.relationship_changes,
         "standing_change": p.standing_changes}[kind].append(rid)
    if p.standing_changes:
        marks = ",".join("?" * len(p.standing_changes))
        p.holders = [tuple(r) for r in db.execute(
            f"SELECT DISTINCT holder_id, subject_id FROM standing_change WHERE change_id IN ({marks})", p.standing_changes)]
    if dry_run:
        return p
    new_id = db.execute("INSERT INTO event_reclass (event_id, old_intent, new_intent, reason, source, undo_of, real_time)"
                        " VALUES (?,?,?,?,?,?,?)", (event_id, new, old or INTENTIONAL, reason, source, reclass_id,
                                                    _now())).lastrowid
    p.reclass_id = new_id
    db.executemany("UPDATE memory SET superseded_by = NULL WHERE mem_id = ? AND superseded_by = mem_id",
                   [(m,) for m in p.memories])
    db.executemany("UPDATE knowledge SET superseded_by = NULL WHERE know_id = ? AND superseded_by = know_id",
                   [(k,) for k in p.knowledge])
    db.execute("UPDATE relationship_change SET void_reclass_id = NULL WHERE void_reclass_id = ?", (reclass_id,))
    db.execute("UPDATE standing_change SET void_reclass_id = NULL WHERE void_reclass_id = ?", (reclass_id,))
    _review(db, event_id, p.holders)
    return p


def _review(db, event_id: int, holders: list[tuple[int, int]]) -> None:
    """Each holder's opinions of the subject, from their standings as they now are."""
    if not holders:
        return
    from livingworld.social import reputation
    timeline, gt = db.execute("SELECT timeline_id, game_time FROM world_event WHERE event_id = ?", (event_id,)).fetchone()
    latest = db.execute("SELECT MAX(game_time) FROM world_event WHERE timeline_id = ?", (timeline,)).fetchone()[0]
    for holder, subject in holders:
        reputation.review(db, timeline, holder, subject, max(gt, latest or gt))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("world")
    ap.add_argument("event_id", nargs="?", type=int)
    ap.add_argument("intent", nargs="?", choices=[i for i in INTENTS if i != INTENTIONAL])
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--days", type=float, default=30.0)
    ap.add_argument("--undo", type=int)
    ap.add_argument("--note", default="")
    ap.add_argument("--source", default="player_confirmed", choices=SOURCES)
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    from livingworld.store.world_store import WorldStore
    store = WorldStore(a.world)   # opening it runs any pending migration (with its own backup)
    with store.transaction() as db:
        if a.list:
            for c in candidates(db, a.days):
                print(f"{c['event_id']:>6}  day {c['game_time']:.2f}  {c['location'] or '?'}: {c['actor']} hit "
                      f"{c['target']} {('with ' + c['weapon']) if c['weapon'] else '(no weapon)'} via {c['via']}; "
                      f"{c['memories']} memories")
            return 0
        if a.undo is not None:
            p = undo(db, a.undo, a.note or "undo", a.source, dry_run=not a.apply)
        else:
            if a.event_id is None or a.intent is None:
                ap.error("give an event id and the intent it really was, or --list, or --undo")
            p = plan(db, a.event_id, a.intent)
            if a.apply:
                apply(db, p, a.note or f"player confirmed: {a.intent}", a.source)
        print(p.summary())
        print("applied" if a.apply else "not applied (add --apply)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
