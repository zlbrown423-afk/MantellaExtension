"""Intake, routing and delivery: how an item enters a network and moves along its reporting lines.

* Intake: what a seat holder newly knows (a claim they hold, an event they witnessed) becomes a network item, and
  their own copy of it. Only topics the network deals in are taken: a flirtation is nobody's intelligence.
* Routing: each holder passes an item up their reporting lines and to the seats they brief on that topic, never to
  someone not cleared for it, at most ``MAX_ROUTES`` passings per holder per period, highest priority first. Someone
  who distrusts a colleague still reports to their superior but briefs nobody they distrust.
* Delivery: an in-person passing arrives the next period, a courier to a remote seat after ``courier_days``, a
  report to the player when its author next speaks to them (``reports.deliver``).

Nothing here reaches anyone outside the seat chart: no omniscience, no everyone-tells-everyone.
"""
from __future__ import annotations

from livingworld.intel import config as C, records as R
from livingworld.intel.seats import name, player_id, seats_of, timeline

MAX_ROUTES = 3            # passings per holder per period
DISTRUST = -0.1           # trust below this: report up only, brief nobody
INTAKE_WINDOW = 0.5       # days back a period's intake looks (overlap is harmless: items are deduplicated)
FIRST_INTAKE = 7.0        # days back the very first period looks


# ---- intake ----

def _claim_summary(db, c) -> str:
    from livingworld.social import acts
    subject = name(db, c["subject_id"])
    place = f" in {c['location']}" if c["location"] else ""
    if c["act"] in ("reported", "declared"):
        return f"{subject} {c['detail'].strip()}{place}".strip()
    obj = f" {name(db, c['object_id'])}" if c["object_id"] is not None and c["act"] not in ("arrested", "cleared") else ""
    verb = acts.act(c["act"]).verb if obj else acts.NO_OBJECT.get(c["act"], acts.act(c["act"]).verb)
    return f"{subject} {verb}{obj}{c['detail']}{place}"


def _kind(level: str) -> str:
    return {"firsthand": "observation", "testimony": "statement", "secondhand": "statement", "rumour": "rumor",
            "suspicion": "suspicion"}[level]


def _root(db, know_id: int, holder: int, level: str):
    from livingworld.evidence.roots import root_of
    if level == "firsthand":
        return root_of(db, provenance="witnessed", source_id=holder)
    if level == "suspicion":
        return root_of(db, provenance="inferred", source_id=holder)
    return root_of(db, provenance="reported", source_id=holder, know_id=know_id)


def intake(db, net: C.Network, chart: dict[str, list[int]], since: float, until: float) -> list[int]:
    """New items from what seat holders came to know in (since, until]. Returns the new intel_ids."""
    holders = sorted({h for seat, hs in chart.items() if seat != "central" for h in hs})
    if not holders:
        return []
    marks = ",".join("?" * len(holders))
    rows = db.execute(
        f"SELECT k.know_id, k.holder_id, k.origin, k.told_by_id, k.confidence, k.believed, k.claim_id,"
        f" k.source_event_id, k.learned_gt FROM knowledge k JOIN v_timeline_scope s ON s.timeline_id = k.timeline_id"
        f" AND k.learned_gt <= s.cutoff_gt WHERE k.holder_id IN ({marks}) AND k.learned_gt > ? AND k.learned_gt <= ?"
        f" AND k.intel_id IS NULL AND k.superseded_by IS NULL AND k.origin <> 'self'"
        f" AND (k.claim_id IS NOT NULL OR k.source_event_id IS NOT NULL) ORDER BY k.learned_gt, k.know_id",
        (*holders, since, until)).fetchall()
    new: list[int] = []
    for r in rows:
        holder = r["holder_id"]
        topics = {t for s in seats_of(db, net, holder, chart) for t in s.topics}
        level = R.level_of(db, r["know_id"])
        if r["claim_id"] is not None:
            c = db.execute("SELECT * FROM claim WHERE claim_id = ?", (r["claim_id"],)).fetchone()
            if c is None:
                continue
            topic = C.topic_of_act(c["act"]) or (C.topic_of_text(c["detail"]) if c["act"] == "reported" else None)
            if topic is None or topic not in topics:
                continue
            summary, about, location, occurred = _claim_summary(db, c), c["subject_id"], c["location"], c["game_time"]
            truth, sensitivity, key = c["truth_event_id"], c["sensitivity"], f"claim:{c['claim_id']}"
        else:
            if level != "firsthand":
                continue
            e = db.execute("SELECT * FROM world_event WHERE event_id = ?", (r["source_event_id"],)).fetchone()
            if e is None or e["type"].startswith("intel."):
                continue
            topic = C.topic_of_event(e["type"])
            if topic is None or topic not in topics:
                continue
            import json
            payload = json.loads(e["payload_json"] or "{}")
            summary = str(payload.get("summary") or payload.get("text") or e["type"].replace(".", " ").replace("_", " "))
            about, location, occurred = None, e["location"], e["game_time"]
            truth, sensitivity, key = e["event_id"], None, f"event:{e['event_id']}"
        root = _root(db, r["know_id"], holder, level)
        intel_id, created = R.log_item(
            db, net, kind=_kind(level), topic=topic, summary=summary, root_key=root.key, root_known=root.known,
            gt=r["learned_gt"], created_by=holder, about_id=about, location=location, occurred_gt=occurred,
            truth_event_id=truth, claim_id=r["claim_id"], key=key, sensitivity=sensitivity,
            priority=0.7 if topic in ("crime", "security", "covert") else 0.5)
        it = R.item(db, intel_id)
        conf = min(R.LEVEL_CAP[level], r["believed"] if r["believed"] is not None else r["confidence"])
        origin = {"firsthand": "witnessed", "suspicion": "inferred"}.get(level, "told")
        R.give_copy(db, it, holder, r["learned_gt"], origin=origin,
                    told_by=r["told_by_id"] if origin == "told" else None,
                    parent_know_id=R.copy_of(db, r["told_by_id"], intel_id) if origin == "told" else None,
                    confidence=conf)
        if created:
            new.append(intel_id)
    return new


# ---- routing ----

def _trust(db, a: int, b: int) -> float:
    r = db.execute("SELECT trust FROM v_relationship WHERE from_id = ? AND to_id = ?", (a, b)).fetchone()
    return r[0] if r else 0.0


def targets(db, net: C.Network, chart: dict[str, list[int]], holder: int, it: R.Item) -> list[tuple[C.Seat, C.Seat, str]]:
    """(from seat, to seat, why) for every passing this holder owes this item, before limits."""
    out = []
    st = None
    for seat in seats_of(db, net, holder, chart):
        for key in seat.reports_to:
            to = net.seat(key)
            if to and to.covers(it.topic) and to.cleared(it.classification, it.compartment):
                out.append((seat, to, "reports_to"))
        for b in seat.briefs:
            to = net.seat(b.seat)
            if not to or it.topic not in b.topics or not to.cleared(it.classification, it.compartment):
                continue
            if b.only:
                st = st or R.status(db, it.intel_id)
                if st not in C.STATUSES or C.STATUSES.index(st) < C.STATUSES.index(b.only):
                    continue
            out.append((seat, to, "briefs"))
    return out


def _channel(net: C.Network, frm: C.Seat, to: C.Seat, to_id: int, player: int | None, wt: float) -> tuple[str, float]:
    if to_id == player:
        return "report", wt
    if to.remote or frm.remote:
        return "courier", wt + net.courier_days
    if frm.channel == "handler":
        return "handler", wt
    return "in_person", wt


def route(db, net: C.Network, chart: dict[str, list[int]], wt: float, since: float) -> int:
    """Pass on what holders hold. Returns the number of new routes."""
    player = player_id(db)
    holders = sorted({h for hs in chart.values() for h in hs if h != player})
    made = 0
    for holder in holders:
        rows = db.execute(
            "SELECT k.know_id, k.intel_id FROM knowledge k JOIN v_timeline_scope s ON s.timeline_id = k.timeline_id"
            " AND k.learned_gt <= s.cutoff_gt JOIN v_intel_item i ON i.intel_id = k.intel_id AND i.net_key = ?"
            " WHERE k.holder_id = ? AND k.learned_gt > ? AND k.learned_gt <= ?"
            " ORDER BY i.priority DESC, k.learned_gt, k.know_id", (net.key, holder, since, wt)).fetchall()
        sent = 0
        for know_id, intel_id in rows:
            if sent >= MAX_ROUTES:
                break
            it = R.item(db, intel_id)
            if it is None or R.status(db, intel_id) in ("refuted", "closed"):
                continue
            for frm, to, why in targets(db, net, chart, holder, it):
                for to_id in chart.get(to.key, []):
                    if sent >= MAX_ROUTES:
                        break
                    if to_id == holder or R.copy_of(db, to_id, intel_id) is not None:
                        continue
                    if why == "briefs" and _trust(db, holder, to_id) < DISTRUST:
                        continue
                    if db.execute("SELECT 1 FROM v_intel_route WHERE intel_id = ? AND to_id = ?",
                                  (intel_id, to_id)).fetchone():
                        continue
                    channel, due = _channel(net, frm, to, to_id, player, wt)
                    db.execute("INSERT INTO intel_route (timeline_id, intel_id, from_id, to_id, from_seat, to_seat, why,"
                               " channel, sent_gt, due_gt) VALUES (?,?,?,?,?,?,?,?,?,?)",
                               (timeline(db), intel_id, holder, to_id, frm.key, to.key, why, channel, wt, due))
                    made += 1
                    sent += 1
    return made


def deliver(db, net: C.Network, wt: float) -> int:
    """Hand over every passing that has arrived by ``wt`` (not reports: those wait for a conversation)."""
    rows = db.execute(
        "SELECT r.* FROM v_intel_route r JOIN v_intel_item i ON i.intel_id = r.intel_id AND i.net_key = ?"
        " WHERE r.channel <> 'report' AND r.due_gt <= ? AND r.sent_gt < ?"
        " AND NOT EXISTS (SELECT 1 FROM v_intel_delivery d WHERE d.route_id = r.route_id)"
        " ORDER BY r.due_gt, r.route_id", (net.key, wt, wt)).fetchall()
    n = 0
    for r in rows:
        n += hand_over(db, r, wt)
    return n


def hand_over(db, r, gt: float) -> int:
    """One route arrives: the recipient's copy (told by the sender, parent = the sender's copy) and the delivery row."""
    it = R.item(db, r["intel_id"])
    parent = R.copy_of(db, r["from_id"], r["intel_id"])
    conf = 0.6
    if parent is not None:
        p = db.execute("SELECT confidence FROM knowledge WHERE know_id = ?", (parent,)).fetchone()
        conf = min(p[0], R.LEVEL_CAP["testimony"]) if p else conf
    know = R.give_copy(db, it, r["to_id"], gt, origin="told", told_by=r["from_id"], parent_know_id=parent,
                       confidence=conf)
    if know is None:
        know = R.copy_of(db, r["to_id"], r["intel_id"])
    db.execute("INSERT OR IGNORE INTO intel_delivery (route_id, timeline_id, know_id, delivered_gt) VALUES (?,?,?,?)",
               (r["route_id"], timeline(db), know, gt))
    return 1


def pending_routes(db, net_key: str) -> list:
    return db.execute("SELECT r.* FROM v_intel_route r JOIN v_intel_item i ON i.intel_id = r.intel_id AND i.net_key = ?"
                      " WHERE NOT EXISTS (SELECT 1 FROM v_intel_delivery d WHERE d.route_id = r.route_id)"
                      " ORDER BY r.due_gt", (net_key,)).fetchall()
