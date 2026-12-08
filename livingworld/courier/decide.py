"""Whether a person writes, and the letter if they do.

For each occasion (``occasions.py``) the sender's own judgement is scored from: how pressing the reason is, how they
feel about the player (``v_relationship``), the relationship stage, their character (pride, patience, duty, warmth,
reserve) and the correspondence record (answered, ignored, declined, counsel given). A stable hash of the sender and
the occasion, not a dice roll, breaks near-ties, so reloading a save makes the same decision. Then flood control:
the sender's cooldown at that urgency, the same topic within a few days, one non-urgent letter per two days overall,
and at most three waiting. Critical news skips the overall limits.

Worked once per 6-hour period (``catch_up``): at the courier's poll on each location change, and at conversation
start. Every decision is logged and kept in ``courier_decision``, including the letters people chose not to write.
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from dataclasses import dataclass, field

from livingworld.courier import compose as C
from livingworld.courier import model as M
from livingworld.courier import occasions as O
from src import utils

logger = utils.get_logger()

PERIOD = 0.25                 # game days
FIRST_LOOKBACK = 3.0          # the first period on a timeline looks this far back
MAX_PERIODS = 56              # at most 14 days are caught up at once (older occasions are stale anyway)
HISTORY_DAYS = 60.0
DUTY_CATEGORIES = ("military_dispatch", "warning", "emergency", "royal_summons", "diplomatic_invitation")
NEEDS_PLACE = ("counsel", "private_meeting", "royal_summons", "personal", "emergency", "diplomatic_invitation")


@dataclass
class Decision:
    outcome: str                  # sent | held | suppressed | cooldown
    category: str
    score: float
    factors: dict = field(default_factory=dict)
    msg_id: int | None = None


def _jitter(sender: int, key: str) -> float:
    h = int(hashlib.sha1(f"{sender}:{key}".encode()).hexdigest()[:8], 16)
    return round((h / 0xFFFFFFFF) * 0.1 - 0.05, 4)


def _pick_category(occ: O.Occasion, rel: dict, stage: str, prof: M.Profile) -> tuple[str | None, list[str]]:
    why = []
    for cat in occ.categories:
        rule = M.category_rule(cat)
        short = [] if occ.owed else [d for d, need in rule["needs"].items() if rel.get(d, 0.0) < need]
        if short:
            why.append(f"{cat}: {', '.join(short)} too low")
            continue
        if not occ.owed and M.STAGE_RANK[stage] < M.STAGE_RANK[rule["stage"]]:
            why.append(f"{cat}: stage {stage} below {rule['stage']}")
            continue
        if (cat == "counsel" and occ.kind == "political_move" and prof.counsel_style == "private"
                and M.STAGE_RANK[stage] >= 2):
            return "private_meeting", why
        return cat, why
    return None, why


def score(occ: O.Occasion, cat: str, rel: dict, stage: str, prof: M.Profile, rec: M.Record) -> tuple[float, dict]:
    rule = M.category_rule(cat)
    needs = rule["needs"]
    fit = (0.5 * sum(max(-0.3, min(0.3, rel.get(d, 0.0) - n)) for d, n in needs.items()) / len(needs)) if needs else 0.1
    rank = M.STAGE_RANK[stage]
    f: dict = {"reason": round(rule["weight"] + occ.weight, 3), "relationship_fit": round(fit, 3),
               "stage": stage, "stage_bonus": round(0.05 * rank, 3)}
    personality = 0.0
    if cat in ("counsel", "private_meeting"):
        personality = -0.3 * prof.pride * (1.0 - rank / 3.0) + 0.4 * rec.reliance
        if prof.counsel_style == "private" and prof.pride >= 0.7 and rank == 0:
            personality -= 0.1
    elif cat in DUTY_CATEGORIES:
        personality = 0.2 * prof.duty
    elif cat == "personal":
        personality = 0.15 * prof.warmth - 0.15 * prof.reserve
    elif cat == "political":
        personality = 0.1 * prof.duty - 0.1 * prof.reserve
    f["personality"] = round(personality, 3)
    harsh = 0.04 + 0.2 * prof.pride * (1.0 - prof.patience)
    history = -rec.ignored * harsh - 0.03 * rec.declined * prof.pride
    if cat in DUTY_CATEGORIES:
        history *= 0.5
    if cat in ("counsel", "private_meeting") and rec.disagreed and (prof.honor >= 0.6 or prof.bold >= 0.6):
        history += 0.03       # an honest argument is worth having again
    f["history"] = round(history, 3)
    f["record"] = {"sent": rec.sent, "answered": rec.answered, "ignored": rec.ignored, "declined": rec.declined,
                   "counsel_answered": rec.counsel_answered, "reliance": round(rec.reliance, 3)}
    f["jitter"] = _jitter(prof.npc_id, occ.key)
    total = f["reason"] + fit + f["stage_bonus"] + personality + history + f["jitter"]
    return round(total, 4), f


def _flood(db, occ: O.Occasion, sender: int, player: int, urgency: int, gt: float) -> str | None:
    """Why flood control stops this letter, or None."""
    if occ.owed:
        return None
    fl = M.rules()["flood"]
    last = db.execute("SELECT MAX(created_gt) FROM v_courier_message WHERE sender_id = ? AND recipient_id = ?"
                      " AND urgency <= ?", (sender, player, urgency)).fetchone()[0]
    cool = M.urgency_rule(urgency)["cooldown_days"]
    if last is not None and cool > 0 and gt - last < cool:
        return f"sender wrote {gt - last:.1f} days ago (cooldown {cool:g} at {M.URGENCY_WORDS[urgency]})"
    if occ.topic_key and db.execute(
            "SELECT 1 FROM v_courier_message WHERE sender_id = ? AND topic_key = ? AND created_gt > ?",
            (sender, occ.topic_key, gt - fl["topic_days"])).fetchone():
        return f"already wrote on {occ.topic_key} within {fl['topic_days']:g} days"
    if urgency >= 4:
        return None
    if urgency <= 2 and db.execute("SELECT 1 FROM v_courier_message WHERE recipient_id = ? AND urgency <= 2"
                                   " AND created_gt > ?", (player, gt - fl["min_gap_days"])).fetchone():
        return f"the player had a non-urgent letter within {fl['min_gap_days']:g} days"
    waiting = len(M.messages(db, M.WAITING + M.IN_FLIGHT, player))
    if waiting >= fl["max_waiting"] and urgency < 3:
        return f"{waiting} letters already waiting"
    return None


def _log_decision(db, occ: O.Occasion, sender: int, d: Decision, gt: float) -> None:
    db.execute("INSERT OR IGNORE INTO courier_decision (timeline_id, sender_id, reason_kind, reason_key, outcome, category,"
               " score, factors_json, msg_id, game_time) VALUES (?,?,?,?,?,?,?,?,?,?)",
               (M.timeline(db), sender, occ.kind, occ.key, d.outcome, d.category, d.score,
                json.dumps(d.factors, sort_keys=True), d.msg_id, gt))
    logger.log(23, f"Living World courier [decide] {M.name_of(db, sender)} / {occ.kind} {occ.key}: {d.outcome}"
                   f" ({d.category}, score {d.score:.2f}) factors {json.dumps(d.factors, sort_keys=True)}")


def judge(db, occ: O.Occasion, player: int, gt: float) -> Decision | None:
    """Decide one occasion for its sender. None when it was already decided on this timeline."""
    sender = occ.sender_id
    if not M.may_write(db, sender):
        return None
    if db.execute("SELECT 1 FROM v_courier_message WHERE sender_id = ? AND reason_key = ?", (sender, occ.key)).fetchone():
        return None
    if db.execute("SELECT 1 FROM v_courier_decision WHERE sender_id = ? AND reason_key = ?", (sender, occ.key)).fetchone():
        return None
    prof = M.profile(db, sender)
    rel = M.relation(db, sender, player)
    rec = M.record(db, sender, player, since=gt - HISTORY_DAYS)
    st = M.stage(db, sender, player, rel, rec, prof)
    cat, why = _pick_category(occ, rel, st, prof)
    if cat is None:
        d = Decision("held", occ.categories[0], 0.0, {"relationship": {k: rel[k] for k in M.DIMS}, "stage": st,
                                                      "why": why or ["no category fits"]})
        _log_decision(db, occ, sender, d, gt)
        return d
    total, f = score(occ, cat, rel, st, prof, rec)
    f["relationship"] = {k: rel[k] for k in M.DIMS}
    if why:
        f["passed_over"] = why
    threshold = M.rules()["flood"]["threshold"]
    if (not occ.owed and cat in ("counsel", "private_meeting") and prof.pride >= 0.7 and rec.ignored >= 2
            and rec.ignored > rec.answered):
        f["why"] = "has been left unanswered too often to ask again"
        d = Decision("held", cat, total, f)
        _log_decision(db, occ, sender, d, gt)
        return d
    if total < threshold and not occ.owed:
        f["why"] = f"score below {threshold}"
        d = Decision("held", cat, total, f)
        _log_decision(db, occ, sender, d, gt)
        return d
    urgency = occ.urgency or M.category_rule(cat)["urgency"]
    stop = _flood(db, occ, sender, player, urgency, gt)
    if stop:
        f["why"] = stop
        d = Decision("cooldown" if "wrote" in stop or "letter" in stop else "suppressed", cat, total, f)
        _log_decision(db, occ, sender, d, gt)
        return d
    msg_id = write(db, occ, cat, urgency, player, gt, prof, rel, st, f)
    d = Decision("sent", cat, total, f, msg_id)
    _log_decision(db, occ, sender, d, gt)
    return d


def write(db, occ: O.Occasion, cat: str, urgency: int, player: int, gt: float, prof: M.Profile | None = None,
          rel: dict | None = None, st: str | None = None, factors: dict | None = None, ready_now: bool = False) -> int:
    """The letter itself: composed, timed and queued for the courier."""
    sender = occ.sender_id
    prof = prof or M.profile(db, sender)
    rel = rel or M.relation(db, sender, player)
    st = st or M.stage(db, sender, player, rel, None, prof)
    place = occ.meeting_place or (prof.seat if cat in NEEDS_PLACE else None)
    to_hold = M.hold_of(M.player_place(db))
    travel = 0.0 if ready_now else M.travel_days(urgency, prof.hold, to_hold)
    ready = gt + travel
    expires = ready + M.urgency_rule(urgency)["valid_days"]
    text = C.body(cat, occ.kind, occ.subject, place, st, prof, M.name_of(db, player), occ.letter_text)
    respond = bool(M.category_rule(cat)["response"])
    msg_id = db.execute(
        "INSERT INTO courier_message (timeline_id, sender_id, recipient_id, category, urgency, reason_kind, reason_key,"
        " topic_key, subject, body, private_note, meeting_place, response_required, event_id, link_kind, link_id,"
        " relationship_json, decision_json, created_gt, ready_gt, expires_gt) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (M.timeline(db), sender, player, cat, urgency, occ.kind, occ.key, occ.topic_key, occ.subject, text,
         occ.private_note, place, int(respond), occ.event_id, occ.link_kind, occ.link_id,
         json.dumps({**rel, "stage": st}, sort_keys=True), json.dumps(factors or {}, sort_keys=True), gt, ready,
         expires)).lastrowid
    M.change(db, msg_id, "queued", gt, f"travel {travel:.2f} d from {prof.hold or 'unknown'} to {to_hold or 'unknown'}")
    logger.log(23, f"Living World courier [compose] letter {msg_id}: {prof.name} -> {M.name_of(db, player)}, {cat},"
                   f" {M.URGENCY_WORDS[urgency]}, ready in {travel:.2f} d, expires day {expires:.1f}, place {place or '-'}")
    return msg_id


@dataclass
class TickResult:
    periods: int = 0
    occasions: int = 0
    sent: list[int] = field(default_factory=list)
    swept: int = 0
    took_ms: float = 0.0


def catch_up(db, now: float) -> TickResult:
    """Work every 6-hour period that has ended by ``now`` and has not been worked on this timeline."""
    from livingworld.courier import delivery as D
    started = time.perf_counter()
    out = TickResult()
    player = M.player_id(db)
    if player is None:
        return out
    end = math.floor(now / PERIOD) * PERIOD
    last = db.execute("SELECT MAX(period_gt) FROM v_courier_tick").fetchone()[0]
    first = (last + PERIOD) if last is not None else max(0.0, end - FIRST_LOOKBACK)
    first = max(first, end - MAX_PERIODS * PERIOD)
    p = first
    while p < end - 1e-9:
        until = p + PERIOD
        occs = O.find(db, player, p, until)
        out.occasions += len(occs)
        for occ in occs:
            d = judge(db, occ, player, until)
            if d and d.msg_id:
                out.sent.append(d.msg_id)
        out.swept += D.sweep(db, until)
        db.execute("INSERT OR IGNORE INTO courier_tick (timeline_id, period_gt, summary_json, game_time) VALUES (?,?,?,?)",
                   (M.timeline(db), p, json.dumps({"occasions": len(occs)}), until))
        out.periods += 1
        p = until
    out.took_ms = (time.perf_counter() - started) * 1000.0
    if out.periods:
        logger.log(23, f"Living World courier [decide] {out.periods} period(s) to day {end:.2f}: {out.occasions}"
                       f" occasion(s), {len(out.sent)} letter(s), {out.swept} settled, {out.took_ms:.0f} ms")
    return out
