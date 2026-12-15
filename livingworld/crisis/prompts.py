"""What one person knows of the crisis, as a few lines for their own prompt. Nothing is shared between prompts.

Who sees what:

* a political figure of a power in the crisis (Elenwen, Ondolemar; Balgruuf, Irileth, Proventus; Ulfric, Galmar;
  Tullius, Rikke...): how their own side currently regards the player, as their side's line (they speak for it, they
  need not agree with it), and the prisoners their own side holds. Thalmor figures know the crisis phase they are
  driving; Whiterun's court knows it once the Thalmor have shown themselves (an envoy came, or a camp stands). The
  Empire and the Stormcloaks hear of events only through the normal gossip, reports and letters;
* a captive: that they are held, where (as far as they know), and for how long;
* family of a captive: that their relative is missing (or free again), as they noticed it;
* someone given a lead: where a prisoner is held, and how they learned it;
* everyone else: nothing from here. Memories of what they saw and gossip they heard reach them by the usual
  memory and gossip blocks, never from this one.
"""
from __future__ import annotations

import json

from livingworld.crisis import config
from livingworld.crisis import detention as D
from livingworld.crisis import store as S

MAX_LINES = 5
MAX_CHARS = 700
PARTY_OF_FACTION = {"thalmor": "thalmor", "empire": "empire", "stormcloaks": "stormcloaks", "whiterun": "whiterun"}


def _cap(lines: list[str]) -> list[str]:
    out, total = [], 0
    for line in lines[:MAX_LINES]:
        if total + len(line) > MAX_CHARS and out:
            break
        out.append(line)
        total += len(line)
    return out


def describe(st: dict[str, float]) -> str:
    """A stance in words: 'cold and distrustful, with grudging respect and a serious grievance'."""
    r, t, rs, g = st["regard"], st["trust"], st["respect"], st["grievance"]
    feel = ("hostile" if r <= -0.6 else "cold" if r <= -0.25 else "wary" if r < 0.1 else
            "cordial" if r < 0.4 else "warm")
    trust = ("deeply distrustful" if t <= -0.5 else "distrustful" if t <= -0.15 else "unsure whether to trust them"
             if t < 0.15 else "inclined to trust them")
    parts = [f"{feel} and {trust}"]
    if rs >= 0.35:
        parts.append("with real respect (or fear) of what they can do")
    elif rs >= 0.15:
        parts.append("with grudging respect")
    elif rs <= -0.2:
        parts.append("with contempt")
    if g >= 0.6:
        parts.append("and a grievance they mean to see answered")
    elif g >= 0.3:
        parts.append("and a serious grievance")
    elif g >= 0.1:
        parts.append("and a grudge")
    return ", ".join(parts)


PHASE_WORDS = {
    "diplomatic": "the Thalmor are pressing Whiterun and the Dragonborn through envoys and demands",
    "presence": "Thalmor soldiers are camped outside Whiterun and patrolling the hold",
    "hostilities": "the Thalmor have turned openly hostile to Whiterun; fighting could break out at any time",
    "settled": "terms have been reached with the Thalmor, for now",
}


def _poss(name: str) -> str:
    return name + ("'" if name.endswith("s") else "'s")


def _fought(db) -> bool:
    fighting = {k for k, e in config.cfg()["effects"].items() if e.get("fighting")}
    for (payload,) in db.execute("SELECT payload_json FROM v_visible_event WHERE type IN ('crisis.decision','crisis.happening')"):
        if json.loads(payload).get("effect") in fighting:
            return True
    return False


def _party(db, npc_id: int) -> str | None:
    from livingworld.diplomacy import figures
    fig = figures.figure_of(db, npc_id)
    return PARTY_OF_FACTION.get(fig.faction) if fig else None


def _whiterun_knows_phase(db) -> bool:
    st = S.state(db)
    if st.phase in ("presence", "hostilities"):
        return True
    return any(m["kind"] in ("envoy", "demand") for m in S.moves(db, status=("happened",)))


def lines(db, npc_id: int, name: str, player_name: str, now: float) -> list[str]:
    if S.is_player(db, npc_id):
        return []
    out: list[str] = []
    me = D.of_npc(db, npc_id)
    if me is not None:
        where = config.site_name(me.location_key) if me.location_key else "a place they have not let you see"
        mood = "frightened, watchful and wants out" if me.kind in ("civilian", "companion") else \
            "angry, watchful and means to get out on their own side's terms"
        out.append(f"{name} is a prisoner of {config.party_name(me.captor)}, held at {where} for "
                   f"{max(0, now - me.taken_gt):.0f} day(s). {name} is {mood}.")
    party = _party(db, npc_id)
    st = S.state(db)
    if party and st.phase != "dormant":
        view = S.stance(db, party, "player")
        out.append(f"{_poss(config.up(config.party_name(party)))} line on {player_name} (as {name} understands it; "
                   f"{name} may privately differ): {describe(view)}.")
        if party == "thalmor" or (party == "whiterun" and _whiterun_knows_phase(db)):
            if st.phase in PHASE_WORDS:
                words = PHASE_WORDS[st.phase]
                if st.phase == "hostilities" and _fought(db):
                    words = "there has been fighting between the Thalmor and Whiterun"
                out.append(f"Where things stand: {words}.")
        if party == "thalmor":
            them = S.stance(db, "thalmor", "whiterun")
            out.append(f"The Thalmor towards Whiterun: {describe(them)}.")
        ours = [d for d in D.all_(db, held_only=True, captor=party)]
        if ours:
            names = ", ".join(S.name(db, d.npc_id) for d in ours[:4])
            out.append(f"{config.up(config.party_name(party))} hold{'s' if party == 'whiterun' else ''} as prisoners: {names}.")
        held_from_us = [d for d in D.all_(db, held_only=True) if d.captor != party and _party(db, d.npc_id) == party]
        if held_from_us:
            names = ", ".join(S.name(db, d.npc_id) for d in held_from_us[:3])
            out.append(f"Your side's people held by others: {names}.")
    for r in db.execute(
            "SELECT k.topic, k.predicate, k.value, k.learned_gt FROM knowledge k JOIN v_timeline_scope s"
            " ON s.timeline_id = k.timeline_id AND k.learned_gt <= s.cutoff_gt WHERE k.holder_id = ?"
            " AND k.topic LIKE 'detainee:%' AND k.superseded_by IS NULL ORDER BY k.learned_gt DESC LIMIT 3",
            (npc_id,)):
        if me is not None and r["topic"] == D.topic(me.detainee_id):
            continue
        if r["predicate"] == "whereabouts":
            out.append(f"{name} knows: {r['value']} (noticed {max(0, now - r['learned_gt']):.0f} day(s) ago).")
        elif r["predicate"] == "held_at":
            out.append(f"{name} has learned: {r['value']}.")
    for r in db.execute(
            "SELECT k.value FROM knowledge k JOIN v_timeline_scope s ON s.timeline_id = k.timeline_id"
            " AND k.learned_gt <= s.cutoff_gt WHERE k.holder_id = ? AND k.topic = 'crisis:embassy'"
            " AND k.predicate = 'dragonborn_intent' AND k.superseded_by IS NULL LIMIT 1", (npc_id,)):
        out.append(f"{player_name} told {name} privately of the plan: {r['value']}. Keep it private.")
    return _cap(out)
