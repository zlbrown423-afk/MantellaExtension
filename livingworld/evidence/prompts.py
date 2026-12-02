"""What an NPC knows of the matters they are part of, written by rules (no model decides any of it).

Only a party sees a matter: the investigator or official running it sees what is supported, what is still missing
and who has not been heard; a witness remembers what they said; a suspect hears of it only when they gave a statement
themselves or the legal layer charged them. Nothing private (a claim someone holds but never told) appears here,
because only exhibits, which someone actually gave, are read.
"""
from __future__ import annotations

from livingworld.evidence import records as R, review as RV, support as SU

MAX_MATTERS = 3
MAX_STATEMENTS = 2

_STATUS = {
    "UNVERIFIED": "reported, but nobody with authority has taken it up yet",
    "UNDER_INVESTIGATION": "under investigation",
    "SUBSTANTIATED": "investigated: every part of it is supported by the evidence, but only a court can charge or "
                     "convict anyone",
    "INSUFFICIENT_EVIDENCE": "closed for want of evidence; it reopens only if someone new comes forward with "
                             "something that bears on what was missing",
    "FORMALLY_CHARGED": "formally charged, and waiting on the court",
    "ESTABLISHED_BY_AUTHORITY": "decided by the court",
    "DISMISSED": "dismissed",
}


def _name(db, npc_id: int | None, fallback: str = "someone") -> str:
    if npc_id is None:
        return fallback
    row = db.execute("SELECT display_name FROM npc WHERE npc_id = ?", (npc_id,)).fetchone()
    return row[0] if row and row[0] else fallback


def _labels(m: R.Matter, keys) -> list[str]:
    out = []
    for k in keys:
        el = m.offense.element(k)
        out.append(el.label if el is not None else k)
    return out


def _days(until: float | None, gt: float) -> str:
    if until is None:
        return ""
    left = until - gt
    if left <= 0:
        return " The time set for it has run out; it is due for review."
    n = max(1, round(left))
    return f" About {n} day{'s' if n != 1 else ''} are left before it is reviewed."


def _investigator(db, m: R.Matter, npc_id: int, name: str, present_ids, gt: float) -> list[str]:
    snap = SU.all_support(db, m.matter_id)
    met = [s.element_key for s in snap if s.met]
    disputed = [s.element_key for s in snap if s.status == SU.DISPUTED]
    missing = [s.element_key for s in snap if not s.met and s.status != SU.DISPUTED]
    out = [f"{name} is looking into \"{m.title}\" ({m.offense.name}), {_STATUS.get(m.status, m.status.lower())}."
           + (_days(m.until_gt, gt) if m.status == "UNDER_INVESTIGATION" else "")]
    if met:
        out.append("So far the evidence supports: " + "; ".join(_labels(m, met)) + ".")
    if disputed:
        out.append("Witnesses disagree on: " + "; ".join(_labels(m, disputed)) + ".")
    if missing:
        out.append("Nothing yet shows: " + "; ".join(_labels(m, missing)) + ". Suspicion, rumour and repetition do "
                   f"not count; {name} needs someone who saw it, a document or a record.")
    unheard = []
    for p in RV.leads(db, m.matter_id)[:4]:
        who = _name(db, p.npc_id, p.description or "someone") if p.npc_id is not None else (p.description or "someone")
        unheard.append(who + (" (here now)" if p.npc_id in present_ids else ""))
    if unheard:
        out.append("Not yet heard from: " + ", ".join(unheard) + ".")
    weak = []
    for e in R.exhibits(db, m.matter_id, include_dropped=False)[-6:]:
        notes = SU.conflict(db, m.matter_id, e.source_id, "supports")
        if e.standing == "impeached":
            notes = notes + ["their account has been shown to be unreliable"]
        if notes and e.source_id is not None:
            weak.append(f"{_name(db, e.source_id)}: {notes[0]}")
    if weak:
        out.append("Weigh with care: " + "; ".join(dict.fromkeys(weak)) + ".")
    return out


def _statement_lines(db, m: R.Matter, npc_id: int, name: str) -> list[str]:
    said = [e for e in R.exhibits(db, m.matter_id) if e.source_id == npc_id]
    if not said:
        return []
    out = [f"{name} gave an account about \"{m.title}\", which is {_STATUS.get(m.status, m.status.lower())}."]
    for e in said[-MAX_STATEMENTS:]:
        if e.standing == "retracted":
            out.append(f"{name} took back what they said: \"{e.statement}\".")
        else:
            out.append(f"{name} said: \"{e.statement}\". They remember saying it and would say the same again "
                       f"unless they have reason to take it back.")
    return out


def lines_for(db, npc_id: int, name: str, present_ids, gt: float) -> list[str]:
    """Prompt lines for one NPC. ``present_ids``: everyone in the conversation (used to point out a lead who is here)."""
    present = set(present_ids or ())
    out: list[str] = []
    shown = 0
    for m in reversed(R.matters(db, party_id=npc_id)):   # newest first
        if shown >= MAX_MATTERS:
            break
        roles = {p.role for p in R.parties(db, m.matter_id) if p.npc_id == npc_id}
        if roles & {"investigator", "official"} and m.status in ("UNVERIFIED", "UNDER_INVESTIGATION", "SUBSTANTIATED",
                                                                 "INSUFFICIENT_EVIDENCE"):
            out += _investigator(db, m, npc_id, name, present, gt)
            shown += 1
            continue
        if "suspect" in roles:
            mine = _statement_lines(db, m, npc_id, name)
            if m.status in ("FORMALLY_CHARGED", "ESTABLISHED_BY_AUTHORITY", "DISMISSED"):
                out.append(f"{name} stands accused in \"{m.title}\" ({m.offense.name}); the matter is "
                           f"{_STATUS[m.status]}.")
                shown += 1
            elif mine:
                out.append(f"{name} has been questioned about \"{m.title}\" ({m.offense.name}).")
                shown += 1
            out += mine
            continue
        mine = _statement_lines(db, m, npc_id, name)
        if mine:
            out += mine
            shown += 1
    return out
