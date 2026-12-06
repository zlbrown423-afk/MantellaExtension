"""Weekly reports by template (no model): the steward's on money and petitions, the commander's on the guard.

Written into intel's ``report`` table (net_key 'gov:whiterun') and delivered the first time the author speaks to the
player afterwards (``report_delivery``), so nobody remembers telling the player something they never said. An author
the player has not met writes nothing; the Court Ledger still shows the same figures.
"""
from __future__ import annotations


from livingworld.governance import NET_KEY, core
from livingworld.governance import data as D
from livingworld.governance import petitions as P
from livingworld.governance import treasury as T


def steward_text(db, since: float, until: float, week: int) -> str:
    got, spent = T.week_totals(db, since, until)
    bal = T.balance(db, until)
    rows = db.execute("SELECT role, COUNT(*) FROM v_gov_decision WHERE hold = ? AND game_time > ? AND game_time <= ?"
                      " GROUP BY role", (D.hold(), since, until)).fetchall()
    by = dict(rows)
    waiting = len(P.waiting(db))
    decided = sum(by.values())
    parts = [f"Week {week} at Dragonsreach: the treasury holds {bal} gold ({got} came in, {spent} went out).",
             f"Petitions: {decided} settled" + (f" ({by.get('player', 0)} by the clerk, {by.get('steward', 0)} by me when they"
                                                f" lapsed, {by.get('jarl', 0)} by the Jarl)" if decided else "")
             + f"; {waiting} still waiting."]
    weeks = T.reserve_weeks(db, until)
    if weeks < 2:
        parts.append("We cannot pay the guard for long at this rate.")
    elif weeks >= 8:
        parts.append("The coffers are comfortable.")
    return " ".join(parts)


def commander_text(db, since: float, until: float, week: int) -> str:
    incidents = db.execute("SELECT COUNT(*) FROM v_visible_event WHERE type = 'guard.incident' AND game_time > ? AND game_time <= ?",
                           (since, until)).fetchone()[0]
    thefts = db.execute("SELECT COUNT(*) FROM v_visible_event WHERE type = 'theft' AND game_time > ? AND game_time <= ?",
                        (since, until)).fetchone()[0]
    held = [s for s, o in db.execute("SELECT site_key, owner_after FROM v_territory_site WHERE game_time <= ?", (until,)).fetchall()
            if o in P.THREAT_OWNERS]
    rows = db.execute("SELECT state, COUNT(*) FROM v_assignment WHERE hold = ? AND start_gt <= ? AND (state IS NULL OR due_gt > ?)"
                      " GROUP BY state", (D.hold(), until, since)).fetchall()
    st = {k: v for k, v in rows}
    camps = f"{len(held)} camp(s) in the hold are held against us" if held else "no camp in the hold is held against us"
    return (f"Guard report for week {week}: {incidents} incident(s) and {thefts} theft(s) reported; {camps}. "
            f"Court assignments: {st.get('done', 0)} done, {st.get('failed', 0)} not done, {st.get(None, 0)} under way.")


def write_weekly(db, player: int, week: int, since: float, until: float) -> list[int]:
    out = []
    for role, text in (("steward", steward_text(db, since, until, week)), ("commander", commander_text(db, since, until, week))):
        author = core.official_id(db, role)
        if author is None:
            continue
        cur = db.execute("INSERT OR IGNORE INTO report (timeline_id, net_key, author_id, author_seat, recipient_id, period_start,"
                         " period_end, items_json, directives_json, text, created_gt) VALUES (?,?,?,?,?,?,?,'[]','[]',?,?)",
                         (core.timeline(db), NET_KEY, author, role, player, since, until, text, until))
        if cur.rowcount:
            out.append(cur.lastrowid)
    return out


def owed(db, author: int, player: int) -> list:
    return db.execute("SELECT r.* FROM v_report r WHERE r.net_key = ? AND r.author_id = ? AND r.recipient_id = ?"
                      " AND NOT EXISTS (SELECT 1 FROM v_report_delivery d WHERE d.report_id = r.report_id)"
                      " ORDER BY r.created_gt, r.report_id", (NET_KEY, author, player)).fetchall()


def deliver(db, author: int, player: int, gt: float) -> list[str]:
    texts = []
    for r in owed(db, author, player):
        db.execute("INSERT OR IGNORE INTO report_delivery (report_id, timeline_id, delivered_gt) VALUES (?,?,?)",
                   (r["report_id"], core.timeline(db), gt))
        texts.append(r["text"])
    return texts


def latest(db, player: int, limit: int = 2) -> list[str]:
    rows = db.execute("SELECT text FROM v_report WHERE net_key = ? AND recipient_id = ? ORDER BY created_gt DESC, report_id DESC"
                      " LIMIT ?", (NET_KEY, player, limit)).fetchall()
    return [r[0] for r in reversed(rows)]
