"""Apply the game's company records: events, each person's own memory, feelings, profiles and measures.

Every record is stored once (by the game's key, on every timeline this one can see). A bad record is logged and
skipped, never fatal. Only the people a record names or lists as witnesses learn of it, each in their own words.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from livingworld.company import config
from livingworld.company import records as R
from livingworld.company import store as S
from livingworld.perception.records import BadRecord

logger = logging.getLogger("livingworld.company")

SEE_RANGE = 30.0      # metres: farther than this nobody makes out what happened at a ceremony or a bout
HEAR_RANGE = 15.0     # metres: close enough to hear the commander's words without a clear line of sight


@dataclass
class Result:
    applied: int = 0
    duplicate: int = 0
    skipped: int = 0


@dataclass(frozen=True)
class Seen:
    npc_id: int
    soldier: config.Soldier | None
    person: str | None      # 'idolaf', 'adrianne', ... or None


def _who(identities, actor, gt: float) -> Seen | None:
    ident = actor.identity()
    npc_id = identities.ensure_npc(ident, gt)
    if npc_id is None:
        return None
    c = config.company()
    return Seen(npc_id, c.soldier_by_base(ident.base.plugin, ident.base.local_id),
                c.person_key(ident.base.plugin, ident.base.local_id, ident.name))


def ingest(store, identities, raw: list[str]) -> Result:
    out = Result()
    for text in raw:
        try:
            rec = R.parse(text)
        except (BadRecord, ValueError) as e:
            logger.error(f"Living World: company record skipped ({e}): {text[:200]}")
            out.skipped += 1
            continue
        try:
            npc = _who(identities, rec.npc, rec.game_time) if rec.npc is not None else None
            if rec.npc is not None and rec.npc.is_player:
                npc = None
            seen: list[Seen] = []
            for w in rec.witnesses:
                if w.actor.is_player:
                    continue
                if w.distance_m <= HEAR_RANGE or (w.distance_m <= SEE_RANGE and w.had_los):
                    s = _who(identities, w.actor, rec.game_time)
                    if s is not None:
                        seen.append(s)
            with store.transaction() as db:
                if S.seen_key(db, rec.key):
                    out.duplicate += 1
                    continue
                apply(db, rec, npc, seen)
            out.applied += 1
        except Exception:
            out.skipped += 1
            logger.exception(f"Living World: company record {rec.key} failed; carrying on")
    return out


def apply(db, rec: R.CompanyRecord, npc: Seen | None, seen: list[Seen]) -> int | None:
    seen = [s for s in seen if npc is None or s.npc_id != npc.npc_id]
    if rec.via in ("quote", "haggle", "decline", "accept", "ready", "inspect", "deliver"):
        return _commission(db, rec, npc, seen)
    if rec.via == "muster":
        return _muster(db, rec, npc, seen)
    if rec.via in ("armour", "ring"):
        return _presentation(db, rec, npc, seen)
    if rec.via == "address":
        return _address(db, rec, seen)
    if rec.via == "session":
        return _session(db, rec, npc, seen)
    if rec.via == "bout":
        return _bout(db, rec, npc, seen)
    return None


def _player(db) -> tuple[int | None, str]:
    pid = S.player_id(db)
    return pid, (S.name(db, pid) if pid is not None else "the commander")


# ---- the commission ----

def _days(rec: R.CompanyRecord) -> str:
    if rec.days is None:
        return "some days"
    d = max(1, int(round(rec.days)))
    return "a day" if d == 1 else f"{d} days"


def _commission(db, rec: R.CompanyRecord, smith: Seen | None, seen: list[Seen]) -> int:
    pid, P = _player(db)
    sid = smith.npc_id if smith else None
    steps = S.commission(db)
    price = rec.price if rec.price is not None else (steps[-1].price if steps else 0)
    eid = S.event(db, "commission." + rec.via, {"price": price, "paid": rec.paid or 0, "due": rec.due,
                                                "days": rec.days, "mats": rec.mats, "ok": rec.ok},
                  rec.game_time, location=rec.location, actors=[i for i in (pid, sid) if i is not None],
                  witnesses=[s.npc_id for s in seen], game_key=rec.key)
    status = {"quote": "quoted", "haggle": "haggled", "decline": "declined", "accept": "accepted", "ready": "ready",
              "inspect": "inspected", "deliver": "delivered"}[rec.via]
    S.commission_step(db, status, rec.game_time, smith_id=sid, price=price, paid=rec.paid or 0, due=rec.due,
                      detail={"days": rec.days, "mats": rec.mats, "ok": rec.ok}, event_id=eid)
    if sid is None:
        return eid
    own = " with his own steel and leather" if rec.mats else ""
    text = {
        "quote": f"{P} asked me to make ten full sets of Whiterun guard armour, and ten identification rings, for a "
                 f"new company of the Plains Wardens. I quoted {price} gold and about {_days(rec)}{own}.",
        "haggle": (f"{P} haggled over my price for the ten sets of guard armour and talked me down to {price} gold."
                   if rec.ok else f"{P} tried to haggle me down on the ten sets of guard armour. I held to {price} gold."),
        "decline": f"{P} turned down my quote of {price} gold for the ten sets of guard armour, for now.",
        "accept": f"{P} agreed to my price of {price} gold for ten sets of Whiterun guard armour and ten rings, and paid "
                  f"{rec.paid or 0} gold down. I promised them in about {_days(rec)}.",
        "ready": f"I finished the ten sets of Whiterun guard armour and the ten rings {P} ordered for the Plains Wardens.",
        "inspect": f"{P} came to Warmaiden's and looked over the ten sets of guard armour I made.",
        "deliver": f"{P} paid the rest, {rec.paid or 0} gold, and took delivery of the ten sets of armour and the rings.",
    }[rec.via]
    mem = S.remember(db, sid, text, rec.game_time, eid, about=[pid] if pid else [], location=rec.location,
                     importance=0.7 if rec.via in ("accept", "deliver") else 0.5,
                     valence=-0.1 if (rec.via == "haggle" and not rec.ok) or rec.via == "decline" else 0.3)
    if pid is not None:
        moves = {"haggle": {"respect": 0.02} if rec.ok else {"affinity": -0.02},
                 "accept": {"trust": 0.03, "affinity": 0.02},
                 "deliver": {"trust": 0.02, "familiarity": 0.02}}.get(rec.via)
        if moves:
            S.feel(db, sid, pid, moves, "the armour commission", rec.game_time, eid, mem)
    return eid


# ---- the muster and the presentations ----

def _soldiers(db, people: list[Seen], gt: float) -> list[tuple[int, config.Soldier]]:
    out = []
    for s in people:
        if s.soldier is not None:
            S.enrol(db, s.npc_id, s.soldier, gt)
            if S.profile(db, s.npc_id) is not None:
                out.append((s.npc_id, s.soldier))
    return out


def _muster(db, rec: R.CompanyRecord, npc: Seen | None, seen: list[Seen]) -> int:
    pid, P = _player(db)
    people = _soldiers(db, ([npc] if npc else []) + seen, rec.game_time)
    ids = [i for i, _ in people]
    eid = S.event(db, "muster", {"soldiers": ids}, rec.game_time, location=rec.location,
                  actors=([pid] if pid else []) + ids, witnesses=[s.npc_id for s in seen], game_key=rec.key)
    for i, s in people:
        mem = S.remember(db, i, f"I reported to {P} for the first muster of the Whiterun Company: ten of us, five from "
                                f"the Legion and five from the Stormcloaks, to serve together in Whiterun guard armour. "
                                f"I came from {s.side}.", rec.game_time, eid, about=([pid] if pid else []) + ids,
                         location=rec.location, importance=0.8, valence=0.2, intensity=0.5)
        if pid is not None:
            S.feel(db, i, pid, {"familiarity": 0.05}, "the first muster", rec.game_time, eid, mem)
        for j, t in people:
            if j == i:
                continue
            move = {"familiarity": 0.03}
            if s.origin != t.origin and s.suspicion > 0 and not _seeded(db, i, j):
                move["suspicion"] = s.suspicion   # how wary he starts of the other side; earned away later
            S.feel(db, i, j, move, "the first muster", rec.game_time, eid, mem)
    S.result(db, "muster", rec.game_time, npc_id=pid, detail={"soldiers": len(ids)}, event_id=eid)
    return eid


def _seeded(db, a: int, b: int) -> bool:
    return db.execute("SELECT 1 FROM relationship_change WHERE from_id = ? AND to_id = ? AND reason = 'the first muster'"
                      " AND json_extract(deltas_json, '$.suspicion') IS NOT NULL", (a, b)).fetchone() is not None


def _presentation(db, rec: R.CompanyRecord, npc: Seen | None, seen: list[Seen]) -> int | None:
    pid, P = _player(db)
    if npc is None or npc.soldier is None:
        logger.error(f"Living World: company {rec.via} record for someone who is not one of the ten: {rec.raw[:200]}")
        return None
    S.enrol(db, npc.npc_id, npc.soldier, rec.game_time)
    s = npc.soldier
    eid = S.event(db, rec.via, {"soldier": npc.npc_id, "ring": rec.ring}, rec.game_time, location=rec.location,
                  actors=([pid] if pid else []) + [npc.npc_id], witnesses=[w.npc_id for w in seen], game_key=rec.key)
    if rec.via == "armour":
        mem = S.remember(db, npc.npc_id, f"{P} presented me with my Whiterun guard armour, shield and sword in front of "
                                         f"the company.", rec.game_time, eid, about=[pid] if pid else [],
                         location=rec.location, importance=0.7, valence=0.4)
        if pid is not None:
            S.feel(db, npc.npc_id, pid, {"respect": 0.03, "familiarity": 0.03}, "presented his armour", rec.game_time,
                   eid, mem)
        S.measure(db, "soldier", "morale", 0.03, "armour presented", rec.game_time, npc_id=npc.npc_id, event_id=eid)
        S.result(db, "armour", rec.game_time, npc_id=npc.npc_id, other_id=pid, event_id=eid)
        return eid
    right = rec.ring == s.ring
    text = (f"{P} gave me my {rec.ring} ring of the Whiterun Company. It marks that I came from {s.side}; it says "
            f"nothing about where my loyalty lies now.") if right else \
        (f"{P} gave me a {rec.ring} ring of the Whiterun Company, though men from {s.side} were meant to have "
         f"{s.ring} ones. A careless start.")
    mem = S.remember(db, npc.npc_id, text, rec.game_time, eid, about=[pid] if pid else [], location=rec.location,
                     importance=0.75, valence=0.4 if right else -0.2)
    if pid is not None:
        S.feel(db, npc.npc_id, pid, {"affinity": 0.03, "respect": 0.02} if right else {"respect": -0.02},
               "presented his ring", rec.game_time, eid, mem)
    S.measure(db, "soldier", "morale", 0.02 if right else -0.02, "ring presented", rec.game_time, npc_id=npc.npc_id,
              event_id=eid)
    S.result(db, "ring", rec.game_time, npc_id=npc.npc_id, other_id=pid, score=1.0 if right else 0.0,
             detail={"ring": rec.ring, "expected": s.ring}, event_id=eid)
    return eid


def _address(db, rec: R.CompanyRecord, seen: list[Seen]) -> int:
    pid, P = _player(db)
    people = _soldiers(db, seen, rec.game_time)
    ids = [i for i, _ in people]
    others = [s.npc_id for s in seen if s.soldier is None]
    eid = S.event(db, "address", {"soldiers": ids}, rec.game_time, location=rec.location,
                  actors=([pid] if pid else []) + ids, witnesses=others, game_key=rec.key)
    for i, s in people:
        mem = S.remember(db, i, f"{P} addressed the company: whatever side we came from, we are one company now. Jarl "
                                f"Balgruuf directs our duties inside Whiterun, {P} commands our training and discipline, "
                                f"and Idolaf Battle-Born will teach us weapons.", rec.game_time, eid,
                         about=([pid] if pid else []) + ids, location=rec.location, importance=0.7, valence=0.3)
        for j, t in people:
            if j != i and s.origin != t.origin:
                S.feel(db, i, j, {"familiarity": 0.02}, "stood in the same ranks", rec.game_time, eid, mem)
    for o in others:   # townsfolk who watched: the company's first public face
        S.remember(db, o, f"I watched {P} address ten soldiers in Whiterun guard armour, a new company of the Plains "
                          f"Wardens: men from the Legion and from the Stormcloaks standing in the same ranks.",
                   rec.game_time, eid, about=([pid] if pid else []) + ids, location=rec.location, importance=0.4,
                   valence=0.1, witnessed=True)
    if ids:
        S.measure(db, "unit", "morale", 0.04, "the commander's address", rec.game_time, event_id=eid)
        S.measure(db, "unit", "discipline", 0.02, "the commander's address", rec.game_time, event_id=eid)
    if others:
        S.measure(db, "unit", "civilian_trust", min(0.04, 0.01 * len(others)), "townsfolk saw the company formed",
                  rec.game_time, event_id=eid)
    S.result(db, "address", rec.game_time, npc_id=pid, detail={"soldiers": len(ids), "townsfolk": len(others)},
             event_id=eid)
    return eid


# ---- training ----

def _session(db, rec: R.CompanyRecord, npc: Seen | None, seen: list[Seen]) -> int:
    pid, P = _player(db)
    iid = npc.npc_id if npc else None
    eid = S.event(db, "session", {"at": rec.at}, rec.game_time, location=rec.location,
                  actors=[i for i in (pid, iid) if i is not None], witnesses=[s.npc_id for s in seen], game_key=rec.key)
    if iid is not None:
        S.remember(db, iid, f"{P} asked me to start drilling the ten men of the Whiterun Company, five Legion men and "
                            f"five Stormcloaks. I gave my word I'd train them, Stormcloaks or not, and set the first "
                            f"session at the company's yard for the next morning.", rec.game_time, eid,
                   about=[pid] if pid else [], location=rec.location, importance=0.6, valence=0.1)
    return eid


def verdict(win: bool, php: float | None, ohp: float | None) -> tuple[float, str]:
    """The instructor's judgement of a bout, by rules: a score 0..1 and what he makes of it."""
    p = 1.0 if php is None else php
    o = 1.0 if ohp is None else ohp
    if win and p >= 0.5:
        return 0.85, "won it cleanly and kept a good guard; a fine start, though one bout proves little"
    if win:
        return 0.65, "won it, but took far too many blows doing so; the guard drops when the commander attacks"
    if o < 0.4:
        return 0.45, "lost it, but made the instructor work for it; the footwork needs drilling"
    return 0.2, "lost it badly; guard too low, feet too slow, and the men saw every mistake"


def _bout(db, rec: R.CompanyRecord, opp: Seen | None, seen: list[Seen]) -> int:
    pid, P = _player(db)
    oid = opp.npc_id if opp else None
    O = S.name(db, oid) if oid else "the instructor"
    score, judged = verdict(rec.win, rec.php, rec.ohp)
    eid = S.event(db, "bout", {"win": rec.win, "php": rec.php, "ohp": rec.ohp, "score": score}, rec.game_time,
                  location=rec.location, actors=[i for i in (pid, oid) if i is not None],
                  witnesses=[s.npc_id for s in seen], game_key=rec.key)
    S.result(db, "bout", rec.game_time, npc_id=pid, other_id=oid, score=score,
             detail={"win": rec.win, "php": rec.php, "ohp": rec.ohp, "judged": judged,
                     "opponent": opp.person if opp else None}, event_id=eid)
    if oid is not None:
        mem = S.remember(db, oid, f"I sparred with {P}, fists only, in front of the company. {P} {judged}.",
                         rec.game_time, eid, about=[pid] if pid else [], location=rec.location, importance=0.7,
                         valence=0.3 if score >= 0.5 else -0.1)
        if pid is not None:
            S.feel(db, oid, pid, {"respect": round(0.06 * score - 0.015, 4), "familiarity": 0.03},
                   "sparred with the commander", rec.game_time, eid, mem)
    outcome = "won" if rec.win else "lost"
    for s in seen:
        if s.soldier is None:
            continue
        S.enrol(db, s.npc_id, s.soldier, rec.game_time)
        mem = S.remember(db, s.npc_id, f"I watched {P} spar with {O}, fists only, and {outcome}.", rec.game_time, eid,
                         about=[i for i in (pid, oid) if i is not None], location=rec.location, importance=0.5,
                         valence=0.3 if rec.win else 0.0, witnessed=True)
        if pid is not None:
            move = 0.03 if rec.win else (0.015 if score >= 0.45 else -0.01)
            if s.soldier.key == "hrolfgar":   # respects strength, and shows it
                move *= 2
            S.feel(db, s.npc_id, pid, {"respect": move}, "watched the commander spar", rec.game_time, eid, mem)
    S.measure(db, "unit", "morale", 0.02 if rec.win else -0.01, "the commander's bout", rec.game_time, event_id=eid)
    return eid
