"""Statements for an investigation, read on the extraction call that already runs (no new AI call).

``memory/extraction.py`` asks one AI call per NPC for that NPC's memories. When this NPC is a party to an open
matter and the matter's investigator (an NPC, or the player) is in the conversation, the call also asks for
``evidence``: what *this NPC* said on a line about the matter, how they know it, and which parts of the offence it
bears on. When this NPC holds authority (a guard of the hold, an official) and someone tells them of a crime, it
also asks for ``complaints``, which open a matter as UNVERIFIED.

Every item is checked like a report: the line must exist and be the owner's own (or, for a complaint, said by
someone else to the owner); element keys must belong to the offence; children are left out. The model never sets a
weight: an exhibit's class and cap come from rules (records.classify, support.py), and a model's "I saw it" is
still at most firsthand testimony, one root, capped at 0.6.
"""
from __future__ import annotations

from livingworld.evidence import enabled, records as R, review as RV, standards as ST

MAX_ITEMS = 3
BASES = {"saw": "witnessed", "took_part": "participated", "heard_from": "reported", "read": "document",
         "believes": "inferred"}

SECTION = """
Also return "evidence": what {owner} said, in this conversation, about a matter being looked into. [] if nothing.
The open matters {owner} is part of:
{matters}
At most {max_items} items, each:
{{"matter": <matter number>, "line": <line number>, "said_by": "<name>", "statement": "<short, what they said>",
 "basis": "<saw|took_part|heard_from|read|believes>", "heard_from": "<name or ''>",
 "supports": [<part keys the statement shows>], "contradicts": [<part keys it denies>], "retracts": <true|false>}}
Evidence rules:
- Only {owner}'s own lines{player_rule}. Never record anyone else's, and never guess what anyone knows.
- basis: saw = the speaker saw or heard it happen; took_part = they were part of it; heard_from = someone told them
  (heard_from = who); read = a letter, note or record they read; believes = their own suspicion or opinion.
- retracts: true only when the speaker takes back something they said before about the matter.
"""

COMPLAINT_SECTION = """
Also return "complaints": crimes someone reported to {owner} in this conversation, because {owner} has the
authority to look into them. [] if none. At most 2 items, each:
{{"line": <line number>, "said_by": "<name>", "offense": "<{offenses}>", "suspect": "<name, a description, or ''>",
 "what": "<short neutral phrase of what they say happened>", "basis": "<saw|took_part|heard_from|read|believes>",
 "heard_from": "<name or ''>"}}
Complaint rules: a complaint is a person asking {owner} to act on a crime. Gossip, jokes and questions are not
complaints. Record what was said, not whether it is true.
"""


def matters_in_play(db, owner_id: int, people: list[tuple[int, str, bool]]) -> list[R.Matter]:
    """Open matters this NPC is a party to, whose investigator or official is in the conversation; and matters this
    NPC runs, when the player is here to tell them something (the player has no extraction call of their own)."""
    if not enabled():
        return []
    present = {p[0] for p in people}
    player = next((p[0] for p in people if p[2]), None)
    out = []
    for m in R.matters(db, statuses=("UNVERIFIED", "UNDER_INVESTIGATION", "INSUFFICIENT_EVIDENCE"), party_id=owner_id):
        runners = {p.npc_id for p in R.parties(db, m.matter_id) if p.role in ("investigator", "official")}
        if (runners - {owner_id}) & present or (owner_id in runners and player is not None and player != owner_id):
            out.append(m)
    return out[-3:]


def _speakers(db, m: R.Matter, owner_id: int, people) -> set[int]:
    """Whose lines may become statements on this owner's call: their own; the player's too when the owner runs it."""
    out = {owner_id}
    runners = {p.npc_id for p in R.parties(db, m.matter_id) if p.role in ("investigator", "official")}
    player = next((p[0] for p in people if p[2]), None)
    if owner_id in runners and player is not None:
        out.add(player)
    return out


def can_take_complaints(db, owner_id: int, people: list[tuple[int, str, bool]]) -> bool:
    if not enabled() or len(people) < 2:
        return False
    try:
        from livingworld.guard import store as S
        svc = S.current(db, owner_id)
    except Exception:
        return False
    return svc is not None and svc.serving


def section(owner: str, matters: list[R.Matter], complaints: bool, player: str | None = None) -> str:
    out = ""
    if matters:
        listing = "\n".join(
            f"[{m.matter_id}] {m.title} ({m.offense.name}); parts: "
            + "; ".join(f"{e.key} = {e.label}" for e in m.offense.elements) for m in matters)
        rule = (f", and {player}'s lines when they tell {owner}, who is looking into the matter, what they know"
                if player else "")
        out += SECTION.format(owner=owner, matters=listing, max_items=MAX_ITEMS, player_rule=rule)
    if complaints:
        out += COMPLAINT_SECTION.format(owner=owner, offenses="|".join(ST.offense_keys()))
    return out


def _named(db, name: str, by_name: dict[str, int]) -> int | None:
    n = (name or "").strip().lower()
    if not n:
        return None
    if n in by_name:
        return by_name[n]
    rows = db.execute("SELECT npc_id FROM npc WHERE lower(display_name) = ? AND is_player = 0", (n,)).fetchall()
    return rows[0][0] if len(rows) == 1 else None


def _know_id(db, owner_id: int, teller_id: int | None, suspects: list[int]) -> int | None:
    """The owner's copy of what the teller told them about a suspect, so the root is traced (roots.trace)."""
    if teller_id is None or not suspects:
        return None
    marks = ",".join("?" * len(suspects))
    row = db.execute(f"SELECT know_id FROM v_claim_knowledge WHERE holder_id = ? AND told_by_id = ? AND subject_id IN"
                     f" ({marks}) ORDER BY learned_gt DESC LIMIT 1", (owner_id, teller_id, *suspects)).fetchone()
    return row[0] if row else None


def _keys(m: R.Matter, raw) -> list[str]:
    keys = [str(k).strip() for k in (raw or []) if isinstance(k, (str, int))]
    return [k for k in dict.fromkeys(keys) if m.offense.element(k) is not None]


def apply(db, conv_id: int, owner_id: int, data: dict, by_seq: dict, names: dict[int, str], people,
          location: str | None, gt: float, rejected: list[str]) -> dict[str, int]:
    """Write checked statements and complaints. Returns counts."""
    from livingworld.store.minors import is_child
    done = {"statements": 0, "retractions": 0, "complaints": 0}
    if not enabled() or is_child(db, owner_id):
        return done
    by_name = {n.lower(): i for i, n in names.items()}
    allowed = {m.matter_id: m for m in matters_in_play(db, owner_id, people)}
    present = {p[0] for p in people}
    for item in (data.get("evidence") or [])[:MAX_ITEMS]:
        try:
            m = allowed.get(int(item.get("matter")))
            line = by_seq.get(int(item.get("line")))
            statement = " ".join(str(item.get("statement", "")).split())[:240]
            basis = str(item.get("basis", "")).strip().lower()
        except (TypeError, ValueError, AttributeError):
            rejected.append(f"malformed evidence item: {item}")
            continue
        if m is None or line is None or line.speaker_id not in _speakers(db, m, owner_id, people) or not statement:
            rejected.append(f"evidence not said on that line by someone it may come from, or not a matter in play: "
                            f"{item}")
            continue
        speaker = line.speaker_id
        named = by_name.get(str(item.get("said_by", "")).strip().lower())
        if named is not None and named != speaker:
            rejected.append(f"evidence said_by does not match the line's speaker: {item}")
            continue
        investigator = owner_id if speaker != owner_id else next(
            (p.npc_id for p in R.parties(db, m.matter_id) if p.role in ("investigator", "official")
             and p.npc_id in present and p.npc_id != owner_id), None)
        if item.get("retracts") is True:
            mine = [e for e in R.exhibits(db, m.matter_id, include_dropped=False) if e.source_id == speaker]
            if mine:
                R.change_exhibit(db, mine[-1].exhibit_id, "retracted", gt, by_id=speaker, utt_id=line.utt_id,
                                 reason=statement)
                done["retractions"] += 1
            continue
        bearings = [(k, "supports") for k in _keys(m, item.get("supports"))]
        bearings += [(k, "contradicts") for k in _keys(m, item.get("contradicts")) if (k, "supports") not in bearings]
        if not bearings:
            rejected.append(f"evidence bearing on no part of the offence: {item}")
            continue
        provenance = BASES.get(basis, "inferred")
        teller = _named(db, str(item.get("heard_from", "")), by_name) if provenance == "reported" else None
        if teller == speaker:
            teller = None
        if _repeat(db, m.matter_id, speaker, bearings):
            continue   # the same person saying the same thing again adds nothing
        ex = R.add_exhibit(
            db, m.matter_id, statement, gt, provenance=provenance, acquisition="interview", source_id=speaker,
            told_by_id=teller, know_id=_know_id(db, speaker, teller, R.suspects(db, m.matter_id)),
            utt_id=line.utt_id, document_key=statement if provenance == "document" else None, location=location,
            acquired_by_id=investigator, bearings=bearings)
        if ex is not None:
            done["statements"] += 1
    if data.get("complaints") and can_take_complaints(db, owner_id, people):
        for item in (data.get("complaints") or [])[:2]:
            if _complaint(db, owner_id, item, by_seq, by_name, location, gt, rejected):
                done["complaints"] += 1
    return done


def _repeat(db, matter_id: int, owner_id: int, bearings) -> bool:
    have = {(r[0], r[1]) for r in db.execute(
        "SELECT b.element_key, b.bearing FROM v_exhibit e JOIN exhibit_bearing b ON b.exhibit_id = e.exhibit_id"
        " WHERE e.matter_id = ? AND e.source_id = ? AND e.standing NOT IN ('retracted','found_fabricated')",
        (matter_id, owner_id))}
    return set(bearings) <= have


def _complaint(db, owner_id: int, item, by_seq, by_name, location, gt, rejected) -> bool:
    from livingworld.store.minors import is_child
    try:
        line = by_seq.get(int(item.get("line")))
        said_by = by_name.get(str(item.get("said_by", "")).strip().lower())
        offense = str(item.get("offense", "")).strip().lower()
        what = " ".join(str(item.get("what", "")).split())[:200]
        basis = str(item.get("basis", "")).strip().lower()
    except (TypeError, ValueError, AttributeError):
        rejected.append(f"malformed complaint: {item}")
        return False
    off = ST.offense(offense)
    if off is None or line is None or said_by is None or line.speaker_id != said_by or said_by == owner_id or not what:
        rejected.append(f"complaint not said to the owner on that line, or unknown offence: {item}")
        return False
    if is_child(db, said_by):
        return False
    suspect_name = str(item.get("suspect", "")).strip()
    suspect = _named(db, suspect_name, by_name)
    if suspect is not None and (suspect in (owner_id, said_by) or is_child(db, suspect)):
        suspect = None
    # the same complainant, offence and suspect already on file: one matter, not one per retelling
    for m in R.matters(db, statuses=("UNVERIFIED", "UNDER_INVESTIGATION"), party_id=said_by):
        if m.offense_key == offense and any(p.role == "complainant" and p.npc_id == said_by
                                            for p in R.parties(db, m.matter_id)):
            if suspect is None or suspect in R.suspects(db, m.matter_id):
                return False
    from livingworld.guard import orgs as O, store as S
    svc = S.current(db, owner_id)
    org = O.by_key(svc.org_key) if svc else None
    suspects: list = [suspect] if suspect is not None else ([suspect_name] if suspect_name else [])
    m = R.open_matter(db, offense, f"{what[:1].upper()}{what[1:]}", gt, opened_from="complaint",
                      jurisdiction=org.hold if org else None, location=location, opened_by_id=said_by,
                      suspects=suspects, by_id=owner_id, reason=f"reported to {owner_id}")
    R.add_party(db, m.matter_id, "complainant", gt, npc_id=said_by)
    provenance = BASES.get(basis, "inferred")
    teller = _named(db, str(item.get("heard_from", "")), by_name) if provenance == "reported" else None
    first = m.offense.elements[0].key
    R.add_exhibit(db, m.matter_id, what, gt, provenance=provenance, acquisition="interview", source_id=said_by,
                  told_by_id=teller, utt_id=line.utt_id, location=location, acquired_by_id=owner_id,
                  bearings=[(first, "supports")] + ([(m.offense.elements[1].key, "supports")] if suspect else []),
                  reopen=False)
    if RV.has_authority(db, m, owner_id):
        RV.investigate(db, m.matter_id, owner_id, gt, authority=org.key if org else "")
    return True
