"""Test commands said or typed in a conversation: "debug court <verb> [number] [option]".

    debug court status               treasury, post, petitions waiting, last review (logged)
    debug court appoint              make the player Clerk of the Court now
    debug court petition [kind]      raise a test petition now (works, farm_relief, more_guards, merchant_complaint,
                                     wage_dispute, unrest, wardens_expense)
    debug court decide N [option K]  decide petition N with option K (default the first), skipping the yes/no
    debug court refer N              refer petition N to the Jarl
    debug court day | week           work the next day / the next 7 days now, ahead of the clock
    debug court suspend | restore    suspend or restore the player's post
    debug court ledger               the Court Ledger's pages (logged)
    debug court check                the consistency checker

All of it is on the save timeline, so an older save undoes it.
"""
from __future__ import annotations

import re

from livingworld.governance import data as D
from livingworld.governance import decisions as DC
from livingworld.governance import invariants as INV
from livingworld.governance import ledger_book as LB
from livingworld.governance import petitions as P
from livingworld.governance import post as POST
from livingworld.governance import tick as TK

COMMANDS = ("status", "appoint", "petition", "decide", "refer", "day", "week", "suspend", "restore", "ledger", "check")
_LINE = re.compile(r"^\W*debug\s+court\b\s*(\w+)?", re.I)
_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_FAKE = {"works": {"work": "the railings around the Gildergreen"},
         "farm_relief": {"place": "Halted Stream Camp", "holder": "bandits", "site": "halted_stream_camp"},
         "more_guards": {"count": 3}, "merchant_complaint": {"owner": "Belethor", "count": 2},
         "wage_dispute": {"balance": 900}, "unrest": {}, "wardens_expense": {"period": 1}}


def parse(text: str | None) -> tuple[str, list[int], str | None] | None:
    if not text:
        return None
    m = _LINE.match(text)
    if not m:
        return None
    verb = (m.group(1) or "status").lower()
    if verb not in COMMANDS:
        return None
    rest = text[m.end():]
    nums = [int(n) for n in re.findall(r"\d+", rest)] + [_NUMBERS[w] for w in re.findall(r"[a-z]+", rest.lower()) if w in _NUMBERS]
    kind = next((k for k in D.petition_kinds() if k.replace("_", " ") in rest.lower().replace("_", " ")), None)
    return verb, nums, kind


def _day_end(db, now: float) -> float:
    last = TK.last_day(db)
    return max(now, (last or now) + 1e-6)


def run(db, text: str, player_id: int | None, now: float) -> str | None:
    parsed = parse(text)
    if parsed is None or player_id is None:
        return None
    verb, nums, kind = parsed
    at = _day_end(db, now)
    if verb == "status":
        return TK.status(db, now)
    if verb == "appoint":
        return f"post: {POST.appoint(db, player_id, at, 'developer test command').status}"
    if verb == "petition":
        k = kind or "works"
        p = P.raise_petition(db, k, at, dict(_FAKE.get(k, {})), f"debug:{k}:{at:.6f}")
        return P.text(p) if p else "not raised"
    if verb in ("decide", "refer"):
        if not nums:
            return "say which petition (by number)"
        p = P.get(db, nums[0])
        if p is None:
            return f"no petition {nums[0]}"
        idx = (nums[1] if len(nums) > 1 else 1) - 1
        if not 0 <= idx < len(p.options):
            return f"petition {p.petition_id} has {len(p.options)} options"
        key = p.options[idx]["key"]
        ok, msg = DC.refer(db, p, key, at) if verb == "refer" else DC.player_decides(db, p, key, at)
        return f"{'done' if ok else 'refused'}: {msg}"
    if verb in ("day", "week"):
        last = TK.last_day(db) or float(int(now))
        r = TK.catch_up(db, last + (1 if verb == "day" else 7) + 0.5)
        return (f"worked {len(r.days)} day(s): {r.petitions} petition(s), {r.decisions} decision(s), {r.consequences} "
                f"consequence(s); {'; '.join(r.reviews) or 'no review'}. " + TK.status(db, now))
    if verb in ("suspend", "restore"):
        return f"post: {POST.set_status(db, player_id, 'suspended' if verb == 'suspend' else 'active', at, 'developer test command').status}"
    if verb == "ledger":
        return " || ".join(LB.pages(db, at))
    if verb == "check":
        problems = INV.check(db)
        return "ledger and records consistent" if not problems else "; ".join(problems[:6])
    return None
