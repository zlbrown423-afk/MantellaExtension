"""Reports to the player, and the answers to "latest intelligence" and "what happened while I was away".

Once a day (the period holding the network's ``report_hour``) every holder with something for the player writes one
report: the items they passed to the player that day, with how they came by each and how far it is verified, and
the directives they proposed or that wait for the player. A report is words on the record, not yet said: it is
*delivered* when its author next speaks to the player, and only then does the player hold the items (their own
knowledge copies, told by the author). The author voices it in their normal reply: no extra model call.
"""
from __future__ import annotations

import json
import math

from livingworld.intel import config as C, directives as D, records as R
from livingworld.intel.routing import hand_over
from livingworld.intel.seats import name, player_id, seats_of, timeline

STATUS_WORDS = {"unverified": "unconfirmed", "supported": "one good source", "corroborated":
                "confirmed by separate sources", "verified": "verified", "refuted": "shown false",
                "misleading": "misleading", "closed": "closed"}
LEVEL_WORDS = {"firsthand": "saw it myself", "testimony": "from someone who saw it", "secondhand": "heard it secondhand",
               "rumour": "only a rumour", "suspicion": "a suspicion"}
MAX_LINES = 6


def day_of(gt: float) -> int:
    return int(math.floor(gt)) + 1


def _line(db, author: int, it: R.Item) -> str:
    know = R.copy_of(db, author, it.intel_id)
    level = R.level_of(db, know) if know else "secondhand"
    return f"{it.summary} ({LEVEL_WORDS[level]}; {STATUS_WORDS.get(R.status(db, it.intel_id), 'unconfirmed')})"


def _dline(db, d: D.Directive) -> str:
    s = D.state(db, d.directive_id)
    if s == "pending_player":
        return f"asks your leave to {d.summary} (order #{d.directive_id})"
    if s == "assigned":
        return f"has {name(db, D.assignee_of(db, d.directive_id))} set to {d.summary}"
    if s == "outcome_recorded":
        return f"{d.summary}: done, and it turned something up"
    return f"{d.summary}: {s.replace('_', ' ')}"


def compose(db, net: C.Network, author: int, seat: C.Seat, items: list[R.Item], ds: list[D.Directive],
            player: str, gt: float) -> str:
    head = f"{name(db, author)}, {seat.title}, report to {player} for day {day_of(gt)}"
    lines = [_line(db, author, it) for it in items[:MAX_LINES]]
    lines += [_dline(db, d) for d in ds[:3]]
    return head + ":\n" + "\n".join(f"- {l}" for l in lines)


def write_due(db, net: C.Network, chart: dict, wt: float, period: float) -> list[int]:
    """The daily reports, written in the period that holds the report hour. Returns new report ids."""
    hour = net.report_hour / 24.0
    day_start = math.floor(period)
    if not (period <= day_start + hour < period + 0.25):
        return []
    player = player_id(db)
    if player is None:
        return []
    out = []
    authors = sorted({h for s in net.seats if "central" in s.reports_to for h in chart.get(s.key, [])})
    for author in authors:
        last = db.execute("SELECT MAX(period_end) FROM v_report WHERE net_key = ? AND author_id = ? AND recipient_id = ?",
                          (net.key, author, player)).fetchone()[0]
        start = last if last is not None else wt - 1.0
        routes = db.execute("SELECT intel_id FROM v_intel_route WHERE from_id = ? AND to_id = ? AND channel = 'report'"
                            " AND sent_gt > ? AND sent_gt <= ? ORDER BY sent_gt, route_id",
                            (author, player, start, wt)).fetchall()
        items = [R.item(db, r[0]) for r in routes]
        items = [i for i in items if i is not None and i.net_key == net.key]
        ds = [d for d, s in D.mine(db, net, author) if d.created_gt > start or s == "pending_player"]
        if not items and not ds:
            continue
        seat = next((s for s in seats_of(db, net, author, chart) if "central" in s.reports_to), None)
        text = compose(db, net, author, seat, items, ds, name(db, player), wt)
        cur = db.execute("INSERT OR IGNORE INTO report (timeline_id, net_key, author_id, author_seat, recipient_id,"
                         " period_start, period_end, items_json, directives_json, text, created_gt)"
                         " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (timeline(db), net.key, author, seat.key, player, start, wt,
                          json.dumps([i.intel_id for i in items]), json.dumps([d.directive_id for d in ds]), text, wt))
        if cur.rowcount:
            out.append(cur.lastrowid)
    return out


def undelivered(db, author: int, recipient: int) -> list:
    return db.execute("SELECT r.* FROM v_report r WHERE r.author_id = ? AND r.recipient_id = ?"
                      " AND NOT EXISTS (SELECT 1 FROM v_report_delivery d WHERE d.report_id = r.report_id)"
                      " ORDER BY r.created_gt, r.report_id", (author, recipient)).fetchall()


def deliver(db, author: int, recipient: int, gt: float) -> list[str]:
    """The author is speaking to the player: every report they owe is now said, and the player holds its items."""
    texts = []
    for r in undelivered(db, author, recipient):
        db.execute("INSERT INTO report_delivery (report_id, timeline_id, delivered_gt) VALUES (?,?,?)",
                   (r["report_id"], timeline(db), gt))
        for intel_id in json.loads(r["items_json"]):
            route = db.execute("SELECT * FROM v_intel_route WHERE intel_id = ? AND to_id = ? AND from_id = ?",
                               (intel_id, recipient, author)).fetchone()
            if route is not None and not db.execute("SELECT 1 FROM v_intel_delivery WHERE route_id = ?",
                                                    (route["route_id"],)).fetchone():
                hand_over(db, route, gt)
        texts.append(r["text"])
    return texts


def latest(db, recipient: int, *, since: float | None = None, limit: int = 8) -> list[str]:
    """What the player has been told (delivered reports), newest last, plus who still owes them one."""
    q = ("SELECT r.text, d.delivered_gt FROM v_report r JOIN v_report_delivery d ON d.report_id = r.report_id"
         " WHERE r.recipient_id = ?")
    args: list = [recipient]
    if since is not None:
        q += " AND d.delivered_gt > ?"
        args.append(since)
    rows = db.execute(q + " ORDER BY d.delivered_gt DESC, r.report_id DESC LIMIT ?", (*args, limit)).fetchall()
    out = [r[0] for r in reversed(rows)]
    owed = db.execute("SELECT author_id, COUNT(*) FROM v_report r WHERE recipient_id = ? AND NOT EXISTS"
                      " (SELECT 1 FROM v_report_delivery d WHERE d.report_id = r.report_id) GROUP BY author_id",
                      (recipient,)).fetchall()
    for author, n in owed:
        out.append(f"{name(db, author)} has {n} report(s) waiting to give you in person.")
    return out


def while_away(db, recipient: int, since: float, now: float) -> list[str]:
    """What the network did since ``since``, as the record shows it (for the journal and the debug line)."""
    out = []
    for net in C.networks():
        n_items = db.execute("SELECT COUNT(*) FROM v_intel_item WHERE net_key = ? AND created_gt > ? AND created_gt <= ?",
                             (net.key, since, now)).fetchone()[0]
        ds = [d for d in D.directives(db, net.key) if d.created_gt > since]
        waiting = D.directives(db, net.key, ("pending_player",))
        if not n_items and not ds and not waiting:
            continue
        out.append(f"{net.name}: {n_items} new item(s), {len(ds)} new order(s).")
        for d in ds[:5]:
            out.append(f"  order #{d.directive_id} by {name(db, d.proposed_by)}: {_dline(db, d)}")
        for d in waiting[:5]:
            if d.created_gt <= since:
                out.append(f"  still waiting for you: #{d.directive_id} {d.summary} ({name(db, d.proposed_by)})")
    return out
