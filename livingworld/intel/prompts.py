"""Prompt lines for a seat holder in conversation: their place in the network, what they hold, their orders, the
report they owe the player, and the rules that keep them honest.

Privacy: an item is spoken of only if everyone else listening is cleared for it (the player always is; another NPC
only when they hold a seat cleared for its classification and compartment, or already hold the item). Anything
else is held back with a plain warning, so a group conversation never leaks network business.
"""
from __future__ import annotations

from livingworld.intel import config as C, directives as D, records as R, reports as RP
from livingworld.intel.seats import chart, name, player_id, seats_of

MAX_ITEMS = 5
MAX_DIRECTIVES = 3
HONESTY = ("Speak of intelligence only as the record above gives it: say how you came by it and how sure it is. "
           "Never say an order was carried out, a place searched or a person arrested unless a line above says so.")


def _cleared(db, net: C.Network, ch: dict, listener: int, it: R.Item, player: int | None) -> bool:
    if listener == player:
        return True
    if R.copy_of(db, listener, it.intel_id) is not None:
        return True
    return any(s.cleared(it.classification, it.compartment) and s.covers(it.topic)
               for s in seats_of(db, net, listener, ch))


def held(db, net: C.Network, npc_id: int, limit: int = 40) -> list[R.Item]:
    rows = db.execute("SELECT DISTINCT i.intel_id FROM knowledge k JOIN v_timeline_scope s ON s.timeline_id = k.timeline_id"
                      " AND k.learned_gt <= s.cutoff_gt JOIN v_intel_item i ON i.intel_id = k.intel_id AND i.net_key = ?"
                      " WHERE k.holder_id = ? ORDER BY i.priority DESC, k.learned_gt DESC LIMIT ?",
                      (net.key, npc_id, limit)).fetchall()
    return [R.item(db, r[0]) for r in rows]


def lines(db, npc_id: int, present: list[int], gt: float | None = None, *,
          deliver_reports: bool = False) -> list[str]:
    """Lines for this NPC, or [] when they hold no seat. ``deliver_reports``: the player is in the conversation and
    this is the conversation's first look, so any report the NPC owes the player is delivered now."""
    out: list[str] = []
    player = player_id(db)
    for net in C.networks():
        ch = chart(db, net)
        mine = seats_of(db, net, npc_id, ch)
        if not mine:
            continue
        seat = mine[0]
        ups = [f"{name(db, h)} ({net.seat(k).title})" for k in seat.reports_to for h in ch.get(k, [])][:3]
        out.append(f"You serve {net.name} as its {seat.title}" + (f"; you report to {', '.join(ups)}" if ups else "")
                   + ". This is confidential business: never talk about it in front of people who are not part of it.")
        others = [p for p in present if p != npc_id]
        shown = withheld = 0
        for it in held(db, net, npc_id):
            if shown >= MAX_ITEMS:
                break
            if not all(_cleared(db, net, ch, o, it, player) for o in others):
                withheld += 1
                continue
            know = R.copy_of(db, npc_id, it.intel_id)
            level = R.level_of(db, know) if know else "secondhand"
            told = db.execute("SELECT told_by_id FROM knowledge WHERE know_id = ?", (know,)).fetchone() if know else None
            src = f", from {name(db, told[0])}" if told and told[0] else ""
            out.append(f"You know: {it.summary} ({RP.LEVEL_WORDS[level]}{src}; "
                       f"{RP.STATUS_WORDS.get(R.status(db, it.intel_id), 'unconfirmed')}).")
            shown += 1
        if withheld:
            out.append(f"You hold {withheld} more matter(s) that someone here is not cleared to hear: keep them to "
                       f"yourself until you are alone with the right person.")
        for d, s in D.mine(db, net, npc_id)[:MAX_DIRECTIVES]:
            if any(o != player and not any(x.cleared("internal", None) for x in seats_of(db, net, o, ch)) for o in others):
                break
            if s == "pending_player":
                out.append(f"You have asked {name(db, player)} for leave to {d.summary} (order #{d.directive_id}); "
                           f"it is not approved yet, so it has not happened.")
            elif s == "assigned" and D.assignee_of(db, d.directive_id) == npc_id:
                out.append(f"Your orders: {d.summary}. Not done yet.")
            elif s == "assigned":
                out.append(f"{name(db, D.assignee_of(db, d.directive_id))} has been set to {d.summary}. "
                           f"Not done yet, as far as you know.")
            else:
                out.append(f"Order #{d.directive_id}, {d.summary}: {s.replace('_', ' ')}.")
        if player is not None and player in present:
            alone = all(o == player for o in others)
            if alone and deliver_reports and gt is not None:
                owed = RP.deliver(db, npc_id, player, gt)
                if owed:
                    out.append("You came to give your report. Give it now, in your own words, briefly:\n"
                               + "\n".join(owed))
            elif RP.undelivered(db, npc_id, player):
                out.append(f"You have a report for {name(db, player)}, but others are listening: offer to give it "
                           f"in private.")
        out.append(HONESTY)
    return out
