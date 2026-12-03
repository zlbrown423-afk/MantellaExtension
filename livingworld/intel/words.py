"""The player's words to a seat holder: approving or declining an order that waits for them, and asking for the
latest intelligence. Plain patterns, no model: an unclear line does nothing."""
from __future__ import annotations

import re

from livingworld.intel import config as C, directives as D, reports as RP, seats as S

_APPROVE = re.compile(r"\b(?:i\s+)?(?:approve|authori[sz]e|permission granted|you have my (?:leave|permission)|"
                      r"go ahead(?: with it)?|do it|make it so)\b", re.I)
_DENY = re.compile(r"\b(?:i\s+)?(?:deny|decline|forbid|refuse)\b|\b(?:don't|do not) (?:do it|go ahead)\b|"
                   r"\bpermission denied\b|\bstand down\b", re.I)
_ORDER = re.compile(r"\border\s*(?:number\s*)?#?\s*(\d+)\b", re.I)
_QUERY = re.compile(r"\b(?:latest|any) (?:intelligence|intel|news|reports?)\b|\bwhat (?:happened|went on|did i miss)"
                    r"\b.*\b(?:away|gone|absence)\b|\breport\b.*\bto me\b|\bgive me your report\b", re.I)


def notes(db, holder: int, text: str, gt: float) -> list[str]:
    """Notes for the dialogue model (the holder answers with the decision), after recording any approval."""
    out: list[str] = []
    player = S.player_id(db)
    if player is None or not text:
        return out
    for net in C.networks():
        if not S.seats_of(db, net, holder):
            continue
        waiting = [d for d, s in D.mine(db, net, holder) if s == "pending_player" and d.proposed_by == holder]
        m = _ORDER.search(text)
        if m:
            waiting = [d for d in waiting if d.directive_id == int(m.group(1))]
        deny, approve = bool(_DENY.search(text)), bool(_APPROVE.search(text))
        if waiting and (deny != approve):
            if len(waiting) > 1:
                out.append(f"{S.name(db, holder)} has {len(waiting)} orders waiting; ask which one (by number).")
            else:
                d = waiting[0]
                s = D.answer(db, net, S.chart(db, net), d.directive_id, approve, gt, by_id=player)
                who = D.assignee_of(db, d.directive_id)
                out.append(f"{S.name(db, player)} {'approved' if approve else 'declined'} order #{d.directive_id} "
                           f"({d.summary}). " + (f"It is now assigned to {S.name(db, who)}; it has not been done yet."
                                                 if s == "assigned" else "It will not be done."))
        if _QUERY.search(text):
            latest = RP.latest(db, player, limit=3)
            out.append("What has been reported to " + S.name(db, player) + " so far: "
                       + (" / ".join(latest) if latest else "nothing yet") + ". Answer only from this and what you hold.")
    return out
