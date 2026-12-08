"""Test commands said or typed in a conversation: "debug courier <verb> [category]".

    debug courier status              every letter to the player and its state, and the last decisions (logged)
    debug courier tick                work every period up to now, ahead of the next poll
    debug courier write [category]    the person you are talking to writes you a letter now, ready at once
                                      (counsel, political, royal summons, military, invitation, warning, emergency,
                                      private, personal; default counsel). It skips the decision, not the courier.

All of it is on the save timeline, so an older save undoes it.
"""
from __future__ import annotations

import re

from livingworld.courier import decide as DC
from livingworld.courier import model as M
from livingworld.courier import occasions as O

_LINE = re.compile(r"^\W*debug\s+(?:courier|couriers|carrier|curry[ae]r)\b\s*(\w+)?\s*(.*)$", re.I)
_CATS = {"counsel": "counsel", "political": "political", "politics": "political", "royal": "royal_summons",
         "summons": "royal_summons", "military": "military_dispatch", "dispatch": "military_dispatch",
         "invitation": "diplomatic_invitation", "invite": "diplomatic_invitation", "warning": "warning",
         "emergency": "emergency", "private": "private_meeting", "personal": "personal"}


def parse(text: str | None) -> tuple[str, str] | None:
    m = _LINE.match(text or "")
    if not m:
        return None
    return (m.group(1) or "status").lower(), (m.group(2) or "").strip().lower()


def status(db, now: float) -> str:
    player = M.player_id(db)
    rows = db.execute("SELECT * FROM v_courier_message WHERE recipient_id = ? ORDER BY created_gt DESC LIMIT 8",
                      (player,)).fetchall()
    parts = [f"#{m['msg_id']} {M.name_of(db, m['sender_id'])} {m['category']} {M.URGENCY_WORDS[m['urgency']]}"
             f" {m['state']} (ready day {m['ready_gt']:.2f}, expires {m['expires_gt']:.2f})" for m in rows]
    dec = db.execute("SELECT * FROM v_courier_decision ORDER BY game_time DESC, decision_id DESC LIMIT 5").fetchall()
    parts += [f"decision {M.name_of(db, d['sender_id'])} {d['reason_kind']}: {d['outcome']} ({d['score']:.2f})" for d in dec]
    return f"day {now:.2f}: " + ("; ".join(parts) if parts else "no letters and no decisions yet")


def run(db, text: str | None, npc_id: int | None, now: float | None) -> str | None:
    parsed = parse(text)
    if not parsed or now is None:
        return None
    verb, rest = parsed
    if verb == "status":
        return status(db, now)
    if verb == "tick":
        r = DC.catch_up(db, now)
        return f"{r.periods} period(s), {r.occasions} occasion(s), letters {r.sent}, {r.swept} settled"
    if verb == "write":
        player = M.player_id(db)
        if npc_id is None or player is None or not M.may_write(db, npc_id):
            return "nobody here can write"
        cat = next((v for k, v in _CATS.items() if k in rest), "counsel")
        occ = O.Occasion(npc_id, "scenario", f"debug:{now:.4f}:{cat}", (cat,), "a test of the courier",
                         "This letter was a test of the courier service; say so if asked.", now,
                         topic_key=f"debug:{now:.4f}")
        msg_id = DC.write(db, occ, cat, M.category_rule(cat)["urgency"], player, now, ready_now=True)
        return f"letter {msg_id} ({cat}) from {M.name_of(db, npc_id)} is waiting for a courier"
    return None
