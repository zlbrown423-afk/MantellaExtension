"""Directives: what a seat holder proposes to do about intelligence, who may authorise it, and what offscreen work
finds.

Authority (``data/authority.json``):

* A: the proposer acts alone.
* B: acts alone when the item's status meets the action's condition; until then it waits for the player, and is
  authorised by itself the moment the condition is met.
* C: only the player may approve. Any action on a politically protected person or place is C.

Life: proposed -> authorized | pending_player -> assigned -> executed -> outcome_recorded, or declined, failed,
expired, withdrawn. Offscreen work (observe, search, interview) can only *reveal* something the game or an admin
scenario recorded; it never invents a result, and its findings are capped at corroborated. Anything that would need
a body in the world (detain, arrest) stays assigned until the game or the player says it was done: nobody claims an
action that did not happen.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from livingworld.intel import EVENT_PREFIX, config as C, records as R
from livingworld.intel.seats import name, seats_of, timeline

OPEN = ("proposed", "authorized", "pending_player", "assigned")
DONE = ("executed", "outcome_recorded", "declined", "failed", "expired", "withdrawn")
OFFSCREEN = ("observe", "search", "interview")
PROPOSER_ORDER = ("captain", "wardens", "handler", "merchant", "civilian", "jarl", "guard", "undercover", "political")


@dataclass(frozen=True)
class Directive:
    directive_id: int
    net_key: str
    action: str
    category: str
    target_id: int | None
    place: str | None
    intel_id: int | None
    proposed_by: int | None
    proposer_seat: str
    assignee_id: int | None
    summary: str
    created_gt: float


def _d(r) -> Directive:
    return Directive(r["directive_id"], r["net_key"], r["action"], r["category"], r["target_id"], r["place"],
                     r["intel_id"], r["proposed_by"], r["proposer_seat"], r["assignee_id"], r["summary"],
                     r["created_gt"])


def get(db, directive_id: int) -> Directive | None:
    r = db.execute("SELECT * FROM v_directive WHERE directive_id = ?", (directive_id,)).fetchone()
    return _d(r) if r else None


def state(db, directive_id: int) -> str:
    r = db.execute("SELECT state FROM v_directive_change WHERE directive_id = ? ORDER BY game_time DESC, change_id DESC"
                   " LIMIT 1", (directive_id,)).fetchone()
    return r[0] if r else "proposed"


def directives(db, net_key: str, states: tuple[str, ...] | None = None) -> list[Directive]:
    out = [_d(r) for r in db.execute("SELECT * FROM v_directive WHERE net_key = ? ORDER BY created_gt, directive_id",
                                     (net_key,))]
    return [d for d in out if states is None or state(db, d.directive_id) in states]


def mark(db, d: Directive, new_state: str, gt: float, *, by_id: int | None = None, reason: str = "",
         simulated: bool = False, outcome_intel_id: int | None = None) -> int:
    return db.execute("INSERT INTO directive_change (timeline_id, directive_id, state, by_id, simulated, outcome_intel_id,"
                      " reason, game_time) VALUES (?,?,?,?,?,?,?,?)",
                      (timeline(db), d.directive_id, new_state, by_id, int(simulated), outcome_intel_id, reason,
                       gt)).lastrowid


# ---- authority ----

def category(net: C.Network, action: str, *, target: str | None = None, place: str | None = None) -> str:
    a = C.actions()[action]
    if net.is_political(person=target, place=place):
        return "C"
    return a.category


def may_act(db, d: Directive) -> tuple[bool, str]:
    """(may proceed without the player, why)."""
    if d.category == "A":
        return True, "within the holder's own authority"
    if d.category == "C":
        return False, "only Zachary Lex may approve this"
    a = C.actions().get(d.action)
    if a is None or a.needs is None:
        return True, "within the holder's authority"
    if d.intel_id is not None and R.at_least(db, d.intel_id, a.needs):
        return True, f"the intelligence is {R.status(db, d.intel_id)}"
    return False, f"needs the intelligence {a.needs} first, or Zachary Lex's approval"


def propose(db, net: C.Network, chart: dict, action: str, gt: float, *, proposer: int, seat: C.Seat,
            intel_id: int | None, target_id: int | None = None, place: str | None = None,
            summary: str | None = None) -> Directive | None:
    """A new directive, once per (action, target, place, cause). Its first state follows its authority."""
    a = C.actions().get(action)
    if a is None or seat.key not in a.seats:
        return None
    tname = name(db, target_id) if target_id is not None else None
    cat = category(net, action, target=tname, place=place)
    obj = tname or place or "it"
    text = summary or f"{a.words} {obj}"
    key = f"{action}|{target_id}|{(place or '').lower()}|{intel_id}"
    if db.execute("SELECT 1 FROM v_directive WHERE net_key = ? AND dedupe_key = ?", (net.key, key)).fetchone():
        return None
    did = db.execute("INSERT INTO directive (timeline_id, net_key, action, category, target_id, place, intel_id,"
                     " proposed_by, proposer_seat, summary, dedupe_key, created_gt) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (timeline(db), net.key, action, cat, target_id, place, intel_id, proposer, seat.key, text, key,
                      gt)).lastrowid
    d = get(db, did)
    mark(db, d, "proposed", gt, by_id=proposer, reason=f"in answer to item #{intel_id}" if intel_id else "")
    advance(db, net, chart, d, gt)
    return d


def _assignee(db, net: C.Network, chart: dict, d: Directive) -> int | None:
    seat = net.seat(d.proposer_seat)
    for key in seat.tasks if seat else ():
        pool = chart.get(key) or []
        if pool:
            return pool[d.directive_id % len(pool)]
    return d.proposed_by


def advance(db, net: C.Network, chart: dict, d: Directive, gt: float) -> str:
    """Move a waiting directive on when its authority allows. Returns the state it ends in."""
    s = state(db, d.directive_id)
    if s in ("proposed", "pending_player"):
        ok, why = may_act(db, d)
        if ok:
            mark(db, d, "authorized", gt, by_id=d.proposed_by, reason=why, simulated=True)
            s = "authorized"
        elif s == "proposed":
            mark(db, d, "pending_player", gt, by_id=d.proposed_by, reason=why)
            return "pending_player"
        else:
            return s
    if s == "authorized":
        who = _assignee(db, net, chart, d)
        db.execute("INSERT INTO directive_change (timeline_id, directive_id, state, by_id, simulated, reason, game_time)"
                   " VALUES (?,?, 'assigned', ?, 1, ?, ?)",
                   (timeline(db), d.directive_id, who, f"assigned to {name(db, who)}", gt))
        s = "assigned"
    return s


def assignee_of(db, directive_id: int) -> int | None:
    r = db.execute("SELECT by_id FROM v_directive_change WHERE directive_id = ? AND state = 'assigned'"
                   " ORDER BY game_time DESC, change_id DESC LIMIT 1", (directive_id,)).fetchone()
    return r[0] if r else None


def answer(db, net: C.Network, chart: dict, directive_id: int, approve: bool, gt: float, *, by_id: int | None,
           reason: str = "") -> str:
    """The player's answer to a directive waiting for them."""
    d = get(db, directive_id)
    if d is None:
        raise ValueError(f"no directive {directive_id}")
    s = state(db, directive_id)
    if s not in ("pending_player", "proposed"):
        return s
    if not approve:
        mark(db, d, "declined", gt, by_id=by_id, reason=reason or "Zachary Lex declined")
        return "declined"
    mark(db, d, "authorized", gt, by_id=by_id, reason=reason or "approved by Zachary Lex")
    return advance(db, net, chart, d, gt)


def record_done(db, directive_id: int, gt: float, *, by_id: int | None, outcome: str, ok: bool = True) -> str:
    """The game or the player says an assigned action was really carried out (or failed)."""
    d = get(db, directive_id)
    if d is None or state(db, directive_id) != "assigned":
        raise ValueError("only an assigned directive can be carried out")
    mark(db, d, "executed" if ok else "failed", gt, by_id=by_id, reason=outcome)
    return "executed" if ok else "failed"


# ---- what intelligence calls for ----

def _proposer(db, net: C.Network, chart: dict, intel_id: int, action: str) -> tuple[int, C.Seat] | None:
    a = C.actions()[action]
    holders = set(R.holders_of(db, intel_id))
    for key in PROPOSER_ORDER:
        if key not in a.seats:
            continue
        seat = net.seat(key)
        for h in chart.get(key, []) if seat else []:
            if h in holders:
                return h, seat
    return None


def consider(db, net: C.Network, chart: dict, it: R.Item, gt: float) -> list[Directive]:
    """The directives an item calls for now (rules, no model). Each is proposed once."""
    out: list[Directive] = []
    st = R.status(db, it.intel_id)
    if st in ("refuted", "misleading", "closed"):
        return out
    place = it.place or (it.location if it.location and it.location.lower() != net.area.lower() else None)
    wants: list[tuple[str, int | None, str | None]] = []
    if place and (it.topic in ("crime", "security") or net.is_political(place=place)):
        wants.append(("observe", None, place))
    if it.topic == "crime" and it.about_id is not None:
        wants.append(("interview", it.about_id, None))
        if st in ("corroborated", "verified") and place:
            wants.append(("search", None, place))
        if st == "verified":
            pol = net.is_political(person=name(db, it.about_id))
            wants.append(("arrest_political" if pol else "detain", it.about_id, None))
    if it.topic == "covert" and st in ("corroborated", "verified"):
        wants.append(("covert_operation", it.about_id, place))
    for action, target, where in wants:
        if action not in C.actions():
            continue
        found = _proposer(db, net, chart, it.intel_id, action)
        if found is None:
            continue
        d = propose(db, net, chart, action, gt, proposer=found[0], seat=found[1], intel_id=it.intel_id,
                    target_id=target, place=where)
        if d is not None:
            out.append(d)
    return out


# ---- offscreen work: reveal, never invent ----

def roll(*parts) -> float:
    h = hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()
    return int(h[:8], 16) / 0xFFFFFFFF


def _matches(place: str | None, other: str | None) -> bool:
    if not place or not other:
        return False
    a, b = place.lower().removeprefix("the "), other.lower().removeprefix("the ")
    return a in b or b in a


def assigned_at(db, directive_id: int) -> float | None:
    r = db.execute("SELECT game_time FROM v_directive_change WHERE directive_id = ? AND state = 'assigned'"
                   " ORDER BY game_time DESC, change_id DESC LIMIT 1", (directive_id,)).fetchone()
    return r[0] if r else None


def hidden_truths(db, net: C.Network, d: Directive, wt: float) -> list:
    """Recorded truths this directive could uncover by ``wt``. A watch or a search only sees what happens at its
    place (or to its target) while it runs; asking questions can also confirm the game event behind its cause."""
    out = []
    since = assigned_at(db, d.directive_id) or d.created_gt
    looking_back = d.action == "interview"
    for e in db.execute("SELECT e.* FROM world_event e JOIN v_timeline_scope s ON s.timeline_id = e.timeline_id"
                        " AND e.game_time <= s.cutoff_gt WHERE e.type = ? ORDER BY e.event_id",
                        (EVENT_PREFIX + "scenario",)):
        p = json.loads(e["payload_json"] or "{}")
        occurs = float(p.get("occurs_gt", e["game_time"]))
        if p.get("net") != net.key or occurs > wt or (occurs < since and not looking_back):
            continue
        if _matches(d.place, p.get("place")) or (d.target_id is not None and p.get("about_id") == d.target_id):
            out.append(e)
    if looking_back and d.intel_id is not None:
        it = R.item(db, d.intel_id)
        if it and it.truth_event_id is not None:
            e = db.execute("SELECT * FROM world_event WHERE event_id = ? AND source = 'game' AND game_time <= ?",
                           (it.truth_event_id, wt)).fetchone()
            if e is not None:
                out.append(e)
    return out


def work(db, net: C.Network, chart: dict, wt: float, period: float) -> dict:
    """One period of offscreen work on every assigned observe/search/interview."""
    cfg = C.offscreen()
    chance, expire = float(cfg.get("chance", 0.7)), float(cfg.get("expire_days", 7))
    found = expired = 0
    for d in directives(db, net.key, ("assigned",)):
        if d.action not in OFFSCREEN:
            continue
        who = assignee_of(db, d.directive_id) or d.proposed_by
        truths = [e for e in hidden_truths(db, net, d, wt)]
        if truths and roll(net.key, d.directive_id, period) < chance:
            e = truths[0]
            p = json.loads(e["payload_json"] or "{}")
            topic = p.get("topic") if p.get("topic") in C.TOPICS else (R.item(db, d.intel_id).topic if d.intel_id else "security")
            summary = p.get("summary") or (R.item(db, d.intel_id).summary if d.intel_id else e["type"])
            fid, _ = R.log_item(db, net, kind="finding", topic=topic, summary=summary, root_key=f"event:{e['event_id']}",
                                root_known=True, gt=wt, created_by=who, about_id=p.get("about_id"),
                                place=p.get("place") or d.place, location=e["location"],
                                occurred_gt=float(p.get("occurs_gt", e["game_time"])), truth_event_id=e["event_id"],
                                simulated=True, priority=0.8, key=f"event:{e['event_id']}")
            if who is not None:
                R.give_copy(db, R.item(db, fid), who, wt, origin="witnessed", confidence=0.7, event_id=e["event_id"])
            if d.intel_id is not None and d.intel_id != fid:
                R.add_root(db, d.intel_id, f"event:{e['event_id']}", True, wt, by_id=who, simulated=True,
                           reason=f"{name(db, who)} saw it while carrying out: {d.summary}")
            mark(db, d, "executed", wt, by_id=who, simulated=True, reason=f"{name(db, who)}: {d.summary}")
            mark(db, d, "outcome_recorded", wt, by_id=who, simulated=True, outcome_intel_id=fid,
                 reason="found what the record shows")
            found += 1
        elif wt - d.created_gt >= expire:
            mark(db, d, "expired", wt, by_id=who, simulated=True, reason="nothing found in the time allowed")
            expired += 1
    return {"found": found, "expired": expired}


def recheck(db, net: C.Network, chart: dict, gt: float) -> int:
    """Directives waiting on a condition that the intelligence now meets go ahead by themselves."""
    n = 0
    for d in directives(db, net.key, ("pending_player",)):
        if d.category == "B" and may_act(db, d)[0]:
            advance(db, net, chart, d, gt)
            n += 1
    return n


def seat_can(net: C.Network, seats: list[C.Seat], action: str) -> bool:
    a = C.actions().get(action)
    return a is not None and any(s.key in a.seats for s in seats)


def mine(db, net: C.Network, npc_id: int) -> list[tuple[Directive, str]]:
    """Open directives this person proposed or was assigned, with their state."""
    out = []
    for d in directives(db, net.key, OPEN):
        s = state(db, d.directive_id)
        if d.proposed_by == npc_id or assignee_of(db, d.directive_id) == npc_id:
            out.append((d, s))
    return out


__all__ = ["Directive", "advance", "answer", "consider", "directives", "get", "mine", "propose", "record_done",
           "recheck", "seats_of", "state", "work"]
