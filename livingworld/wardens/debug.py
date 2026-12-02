"""Test commands said or typed in a conversation: "debug wardens <verb> ...". Off with MANTELLA_LW_WARDENS_DEBUG=0.

    debug wardens status            every detachment: commander, Wardens, posts, shifts (logged)
    debug wardens deploy [N]        deploy Riften with N Wardens (default from the data, 8)
    debug wardens appoint           the person you are talking to takes command of Riften
    debug wardens shift <name> <post> [start end]   move a Warden to a post (hours default to the post's day hours)
    debug wardens tell <name>       the person you are talking to learns that <name> is a Warden (told by the player)
    debug wardens recall            stand the Riften detachment down (everyone recalled, covers ended)

Everything is written on the save timeline with set_by / origin 'admin', so an older save undoes it.
"""
from __future__ import annotations

import re

from livingworld.territory import store as garrison
from livingworld.wardens import FACTION, config
from livingworld.wardens import deploy as D
from livingworld.wardens import store as S
from livingworld.wardens.prompts import shift_words

COMMANDS = ("status", "deploy", "appoint", "shift", "tell", "recall")
_LINE = re.compile(r"^\W*debug\s+wardens?\b\s*(\w+)?\s*(.*)$", re.I)
DEFAULT = "riften"


def parse(text: str | None) -> tuple[str, str] | None:
    m = _LINE.match(text or "")
    if not m:
        return None
    verb = (m.group(1) or "status").lower()
    if verb not in COMMANDS:
        return None
    return verb, (m.group(2) or "").strip().rstrip(".!?")


def _find_warden(db, det: S.Detachment, words: str) -> tuple[int, str] | None:
    words = words.lower()
    for p in S.wardens(db, det):
        n = S.name(db, p.npc_id)
        if n.lower() in words or words.startswith(n.lower()):
            return p.npc_id, words.replace(n.lower(), "", 1).strip()
    return None


def status(db) -> str:
    dets = S.detachments(db)
    if not dets:
        return "no detachment deployed"
    parts = []
    for det in dets:
        people = S.wardens(db, det)
        bits = []
        for p in people:
            sh = S.shift_of(db, p.npc_id)
            cfg = config.by_key(det.key)
            post = cfg.post(sh.post_key) if cfg and sh and sh.post_key else None
            bits.append(f"{S.name(db, p.npc_id)}@{shift_words(sh, post.name if post else None)}"
                        + ("" if S.cover_of(db, p.npc_id) else " (no cover)"))
        parts.append(f"{det.name} [{det.status}] commander {S.name(db, det.commander_id)}; {len(people)} Wardens: "
                     + "; ".join(bits))
    return " | ".join(parts)


def run(db, text: str | None, npc_id: int | None, now: float) -> str | None:
    parsed = parse(text)
    if parsed is None:
        return None
    verb, rest = parsed
    if verb == "status":
        return status(db)
    if verb == "deploy":
        m = re.search(r"\d+", rest)
        r = D.deploy(db, DEFAULT, now, int(m.group()) if m else None, set_by="admin")
        return f"Riften deployed: {r.summary()}"
    det = S.detachment(db, DEFAULT)
    if det is None:
        return "Riften is not deployed yet: say 'debug wardens deploy' first"
    if verb == "appoint":
        if npc_id is None:
            return "nobody to appoint"
        D.appoint(db, det, npc_id, now, set_by="admin", reason="test command")
        return f"{S.name(db, npc_id)} now commands the {det.name}"
    if verb == "recall":
        r = D.deploy(db, DEFAULT, now, 0, set_by="admin", commander=False)
        S.add_change(db, det.det_id, "status", now, set_by="admin", status="suspended", reason="recalled by test command")
        return f"{det.name} stood down: {len(r.recalled)} recalled"
    if verb == "tell":
        found = _find_warden(db, det, rest)
        if found is None or npc_id is None:
            return "say 'debug wardens tell <Warden's name>' to the person who should learn it"
        pid = S.player_id(db)
        if pid == npc_id:
            return "the player already knows"
        ok = S.learn_cover(db, npc_id, found[0], "told", now, told_by=pid, note="test command")
        return f"{S.name(db, npc_id)} {'now knows' if ok else 'already knew'} that {S.name(db, found[0])} is a Warden"
    if verb == "shift":
        found = _find_warden(db, det, rest)
        cfg = config.by_key(DEFAULT)
        if found is None:
            return "say 'debug wardens shift <name> <post> [start end]'"
        wid, tail = found
        post = next((p for p in cfg.posts if p.key.replace("_", " ") in tail or p.name.lower() in tail
                     or p.key in tail), None)
        if post is None:
            return "unknown post; posts: " + ", ".join(p.key for p in cfg.posts)
        hours = [int(h) for h in re.findall(r"\b\d{1,2}\b", tail)][:2]
        start, end = (hours[0], hours[1]) if len(hours) == 2 and hours[0] % 24 != hours[1] % 24 else post.day_hours
        garrison.assign(db, det.site_key, wid, FACTION, now, rank="warden", duty=post.key)
        S.set_shift(db, det.det_id, wid, post.key, start, end, now, set_by="admin", reason="test command")
        return f"{S.name(db, wid)} now keeps {post.name} from {start % 24}:00 to {end % 24}:00"
    return None
