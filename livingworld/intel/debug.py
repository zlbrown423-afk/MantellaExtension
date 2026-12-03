"""Test commands said or typed in a conversation: "debug intel <verb> ...". Off with MANTELLA_LW_INTEL_DEBUG=0.

    debug intel status              seats and holders, items, open orders (logged)
    debug intel seed                the Riften seed now (Maul pardoned and appointed Captain), if not done yet
    debug intel tick                work every due 6-hour period now
    debug intel report              what has been reported to you, and who still owes you a report
    debug intel away                what the network did since your last conversation with anyone
    debug intel approve N           approve order N          debug intel deny N     decline order N
    debug intel done N              order N was really carried out (the game side or you saw it done)
    debug intel scenario warehouse  the approved test fact: a night delivery at the Black-Briar warehouse, day 94
    debug intel tell <words>        the person you are talking to hears <words> from you, firsthand (a statement)

Everything is written on the save timeline, so an older save undoes it.
"""
from __future__ import annotations

import re

from livingworld.intel import config as C, directives as D, records as R, reports as RP, seats as S, tick as T

COMMANDS = ("status", "seed", "tick", "report", "away", "approve", "deny", "done", "scenario", "tell")
_LINE = re.compile(r"^\W*debug\s+intel(?:ligence)?\b\s*(\w+)?\s*(.*)$", re.I)
DEFAULT = "riften"
WAREHOUSE = {"net": "riften", "place": "the Black-Briar warehouse", "topic": "crime", "occurs_day": 94, "hour": 23,
             "summary": "a cart came to the Black-Briar warehouse after dark and men unloaded unmarked crates "
                        "without a ledger entry"}


def parse(text: str | None) -> tuple[str, str] | None:
    m = _LINE.match(text or "")
    if not m:
        return None
    verb = (m.group(1) or "status").lower()
    if verb not in COMMANDS:
        return None
    return verb, (m.group(2) or "").strip().rstrip(".!?")


def status(db) -> str:
    parts = []
    for net in C.networks():
        ch = S.chart(db, net)
        seats = "; ".join(f"{s.key}={','.join(S.name(db, h) for h in ch[s.key]) or 'vacant'}" for s in net.seats)
        items = R.items(db, net.key, limit=5)
        orders = D.directives(db, net.key, D.OPEN)
        parts.append(f"{net.name}: {seats}. Items: " + (" | ".join(R.describe(db, i) for i in items) or "none")
                     + ". Open orders: " + (", ".join(f"#{d.directive_id} {d.summary} [{D.state(db, d.directive_id)}]"
                                                       for d in orders) or "none"))
    return " || ".join(parts)


def scenario(db, gt: float, which: str = "warehouse") -> str:
    """The approved scenario fact, recorded as an admin truth that offscreen work may later find (never told)."""
    if which.split()[:1] not in (["warehouse"], []):
        return f"unknown scenario {which!r}"
    have = db.execute("SELECT 1 FROM world_event e JOIN v_timeline_scope s ON s.timeline_id = e.timeline_id"
                      " AND e.game_time <= s.cutoff_gt WHERE e.type = 'intel.scenario'"
                      " AND json_extract(e.payload_json, '$.place') = ?", (WAREHOUSE["place"],)).fetchone()
    if have:
        return "the warehouse scenario is already recorded"
    occurs = WAREHOUSE["occurs_day"] - 1 + WAREHOUSE["hour"] / 24.0     # game_days counts from 0 = day 1
    payload = {k: v for k, v in WAREHOUSE.items() if k not in ("occurs_day", "hour")}
    payload["occurs_gt"] = occurs
    S.event(db, "scenario", payload, gt, location="Riften", source="admin")
    return f"scenario recorded: {WAREHOUSE['summary']} (day {WAREHOUSE['occurs_day']}, nobody has seen it yet)"


def run(db, command: tuple[str, str], npc_id: int | None, gt: float) -> str | None:
    verb, rest = command
    net = C.by_key(DEFAULT)
    if net is None:
        return "no network data"
    player = S.player_id(db)
    if verb == "status":
        return status(db)
    if verb == "seed":
        return "; ".join(S.seed(db, net, gt)) or "seed already in place"
    if verb == "tick":
        done = T.catch_up(db, gt)
        return ", ".join(f"{k}: {len(v)} period(s) {v[-1] if v else ''}" for k, v in done.items()) or "nothing due"
    if verb == "report":
        return " | ".join(RP.latest(db, player)) if player else "no player"
    if verb == "away":
        last = db.execute("SELECT MAX(started_gt) FROM conversation c JOIN v_timeline_scope s ON s.timeline_id ="
                          " c.timeline_id AND c.started_gt <= s.cutoff_gt WHERE c.started_gt < ?",
                          (gt - 0.01,)).fetchone()[0]
        return " | ".join(RP.while_away(db, player, last or gt - 1.0, gt)) or "nothing happened"
    if verb in ("approve", "deny", "done"):
        m = re.search(r"\d+", rest)
        if not m:
            return f"say which order: debug intel {verb} <number>"
        did = int(m.group())
        if verb == "done":
            return D.record_done(db, did, gt, by_id=player, outcome="confirmed by the player")
        return D.answer(db, net, S.chart(db, net), did, verb == "approve", gt, by_id=player)
    if verb == "scenario":
        return scenario(db, gt, rest or "warehouse")
    if verb == "tell":
        if npc_id is None or player is None or not rest:
            return "say: debug intel tell <what you tell them>"
        return tell(db, net, npc_id, player, rest, gt)
    return None


def tell(db, net: C.Network, holder: int, player: int, words: str, gt: float) -> str:
    """The player, a firsthand source, tells a seat holder something: a statement item with the player as root."""
    if not S.seats_of(db, net, holder):
        return f"{S.name(db, holder)} holds no seat in {net.name}"
    topic = C.topic_of_text(words)
    from livingworld.evidence.roots import root_of
    root = root_of(db, provenance="witnessed", source_id=player)
    iid, _ = R.log_item(db, net, kind="statement", topic=topic, summary=f"{S.name(db, player)} says {words}",
                        root_key=root.key, root_known=root.known, gt=gt, created_by=holder)
    R.give_copy(db, R.item(db, iid), holder, gt, origin="told", told_by=player, confidence=0.7)
    return f"item #{iid} ({topic}) now held by {S.name(db, holder)}"
