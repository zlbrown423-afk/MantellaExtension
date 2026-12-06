"""The Court Ledger's pages (read in game outside conversations): treasury, petitions, the clerk's record, reports, news.

Each page is one message box in game, so pages are kept under PAGE_CHARS. All figures come from the tables.
"""
from __future__ import annotations

import json

from livingworld.civic import ledger
from livingworld.governance import core
from livingworld.governance import data as D
from livingworld.governance import petitions as P
from livingworld.governance import post as POST
from livingworld.governance import reports as RP
from livingworld.governance import review as RV
from livingworld.governance import treasury as T

PAGE_CHARS = 800
SECTIONS = ("treasury", "petitions", "standing", "reports", "news")


def _split(text: str) -> list[str]:
    pages, cur = [], ""
    for para in text.split("\n"):
        if cur and len(cur) + len(para) + 1 > PAGE_CHARS:
            pages.append(cur)
            cur = para
        else:
            cur = f"{cur}\n{para}" if cur else para
    if cur:
        pages.append(cur)
    return [p[:PAGE_CHARS] for p in pages]


def day_words(gt: float) -> str:
    return f"day {int(gt)}"


def treasury_page(db, now: float) -> str:
    bal = T.balance(db, now)
    got, spent = T.week_totals(db, now - D.week_days(), now)
    lines = [f"TREASURY OF WHITERUN, {day_words(now)}", f"Balance: {bal} gold ({T.reserve_weeks(db, now):.1f} weeks of costs).",
             f"Last 7 days: {got} in, {spent} out.",
             "Each week: " + ", ".join(f"+{l.amount} {l.words}" for l in D.income()) + "; "
             + ", ".join(f"-{l.amount} {l.words}" for l in D.expense()) + ".", "Latest entries:"]
    entries = ledger.entries(db, T.purse(), now - 21, now)[-6:]
    for e in reversed(entries):
        lines.append(f"  {day_words(e.game_time)}: {e.amount:+d} {e.memo[:70]}")
    return "\n".join(lines)


def petitions_pages(db, now: float) -> list[str]:
    waiting = P.waiting(db)
    if not waiting:
        return ["PETITIONS\nNone waiting."]
    text = "PETITIONS WAITING"
    for p in waiting:
        if p.state == "referred":
            text += f"\nNo. {p.petition_id} ({p.petitioner_name}): {p.subject}. With the Jarl."
            continue
        days = max(0, int(round(p.expires_gt - now)))
        opts = " / ".join(f"({i}) {o['label']}" + (f" [{o['cost']}g]" if o["cost"] else "") for i, o in enumerate(p.options, 1))
        text += f"\nNo. {p.petition_id} ({p.petitioner_name}): {p.subject}. Lapses in {days} day(s). {opts}"
    text += "\nDecide at the steward's desk: tell Proventus your choice."
    return _split(text)


def standing_page(db, player: int | None) -> str:
    post = POST.post(db, player)
    if post.status == "none":
        return "THE CLERK\nNo clerk is appointed. The steward decides every petition."
    r = RV.latest(db, player)
    lines = ["THE CLERK OF THE COURT", f"Status: {post.status}. Spending limit: {post.limit} gold."]
    if r is not None:
        m = json.loads(r["measures_json"])
        lines.append(f"Week {r['week']} review: {r['band']} ({r['score']:+.2f}).")
        for k, label in (("proventus", "Steward's regard"), ("jarl", "Jarl's regard"), ("on_time", "Petitions handled"),
                         ("treasury", "Treasury"), ("public", "Townsfolk")):
            if m.get(k) is not None:
                lines.append(f"  {label}: {m[k]:+.2f}")
    a = D.authority()
    lines.append(f"Two commended weeks raise the limit to {a['raised_limit']}. A failing week brings a warning; "
                 f"another within {a['warning_days']} days, suspension.")
    return "\n".join(lines)


def reports_page(db, player: int | None) -> str:
    texts = RP.latest(db, player, 2) if player else []
    return "REPORTS\n" + ("\n".join(texts) if texts else "No reports yet.")


def news_page(db, now: float) -> str:
    rows = db.execute("SELECT payload_json, game_time FROM v_visible_event WHERE type = 'gov.news' AND game_time <= ?"
                      " ORDER BY game_time DESC, event_id DESC LIMIT 6", (now + 1e-9,)).fetchall()
    items = [f"{day_words(g)}: {json.loads(p).get('text', '')}" for p, g in rows]
    return "NEWS AT COURT\n" + ("\n".join(items) if items else "Nothing recorded yet.")


def pages(db, now: float, section: str = "all") -> list[str]:
    player = core.player_id(db)
    out: list[str] = []
    if section in ("all", "treasury"):
        out.append(treasury_page(db, now))
    if section in ("all", "petitions"):
        out += petitions_pages(db, now)
    if section in ("all", "standing"):
        out.append(standing_page(db, player))
    if section in ("all", "reports"):
        out += _split(reports_page(db, player))
    if section in ("all", "news"):
        out.append(news_page(db, now))
    return out


def waiting_for_player(db) -> int:
    post = POST.post(db)
    return len(P.waiting(db, ("open",))) if post.active else 0
