"""What one person knows about a detachment, as lines for their prompt.

Who sees what (design doc, "Undercover identity"):

* an undercover Warden: both identities, the post and shift, the colleagues in on it, and who in the room must be
  kept in the dark;
* the commander: the detachment, its posts and who keeps them;
* anyone who knows a present Warden's secret: that secret, and to keep it;
* everyone else: nothing from here. To them a Warden is the guard they appear to be (the uniform attitudes in
  ``guard/data/uniforms.json`` already make Riften folk wary of any Riften guard).
"""
from __future__ import annotations

from livingworld.wardens import config
from livingworld.wardens import store as S

MAX_ROSTER = 12
ORIGIN_WORDS = {"assigned": "they serve in the same detachment", "commander": "they command the detachment",
                "player": "they command the Plains Wardens", "told": "someone told them",
                "deduced": "they worked it out", "witnessed": "they saw something that gave it away",
                "exposed": "the cover was blown in front of them"}


def _hour_word(h: int) -> str:
    h %= 24
    if h == 0:
        return "midnight"
    if h == 12:
        return "noon"
    return f"{h if h <= 12 else h - 12} {'am' if h < 12 else 'pm'}"


def shift_words(shift: S.Shift | None, post_name: str | None) -> str:
    if shift is None or shift.post_key is None:
        return "no post at present"
    return f"{post_name or shift.post_key}, from {_hour_word(shift.start_hour)} to {_hour_word(shift.end_hour)}"


def _post_name(det_key: str, post_key: str | None) -> str | None:
    cfg = config.by_key(det_key)
    post = cfg.post(post_key) if cfg and post_key else None
    return post.name if post else post_key


def _names(db, ids) -> str:
    names = [S.name(db, i) for i in ids]
    return ", ".join(names) if names else "nobody"


def warden_lines(db, npc_id: int, name: str, present: list[int], hour: float | None, player_name: str) -> list[str]:
    found = S.posting(db, npc_id)
    if found is None:
        return []
    det, post = found
    if post.rank == "commander" or config.by_key(det.key) is None:
        return []   # a detachment another package owns (the Whiterun Company: livingworld/company) speaks for itself
    cover = S.cover_of(db, npc_id)
    commander = S.name(db, det.commander_id) if det.commander_id else "no one at present"
    shift = S.shift_of(db, npc_id)
    where = shift_words(shift, _post_name(det.key, shift.post_key if shift else None))
    out: list[str] = []
    if cover is not None:
        out.append(f"{name} is secretly a sworn Plains Warden of the {det.name}, answering to {commander} and, above "
                   f"that, to {player_name}, but passes in public as {cover.public_role}. Being found out would end "
                   f"the posting and could get people killed.")
    else:
        out.append(f"{name} is a Plains Warden of the {det.name}, answering to {commander} and to {player_name}.")
    state = S.state_of(db, npc_id)
    duty = ""
    if shift is not None and shift.post_key and hour is not None:
        duty = " (on duty now)" if shift.covers(hour) else " (off duty now)"
    out.append(f"{name}'s post: {where}{duty}." + ("" if state == "available" else f" Status: {state.replace('_', ' ')}."))
    fellows = [p.npc_id for p in S.wardens(db, det) if p.npc_id != npc_id]
    if fellows:
        out.append(f"Fellow Wardens in the detachment (they know {name}'s secret): {_names(db, fellows)}.")
    if cover is not None:
        holders = {r["holder_id"] for r in S.cover_holders(db, npc_id)}
        outsiders = [i for i in present if i != npc_id and i not in holders]
        insiders = [i for i in present if i != npc_id and i in holders]
        if outsiders:
            out.append(f"{_names(db, outsiders)} must believe {name} is just {cover.public_role}: say nothing of the "
                       f"Plains Wardens, {commander} or any real orders in front of them, and turn questions aside the "
                       f"way a guard would.")
        elif insiders:
            out.append(f"Everyone here knows the truth ({_names(db, insiders)}), so {name} may speak as a Warden, "
                       f"quietly.")
    return out


def commander_lines(db, npc_id: int, name: str, player_name: str, now: float | None = None) -> list[str]:
    out: list[str] = []
    for det in S.detachments(db):
        if det.commander_id != npc_id or det.status != "active":
            continue
        cfg = config.by_key(det.key)
        people = S.wardens(db, det)
        role = f"posing as {cfg.public_role}s" if cfg and cfg.undercover else "openly"
        out.append(f"{name} secretly commands the {det.name} of the Plains Wardens for {player_name}: "
                   f"{len(people)} Warden{'s' if len(people) != 1 else ''} serving {role} in {det.area}.")
        for p in people[:MAX_ROSTER]:
            shift = S.shift_of(db, p.npc_id)
            state = S.state_of(db, p.npc_id)
            out.append(f"{S.name(db, p.npc_id)}: {shift_words(shift, _post_name(det.key, shift.post_key if shift else None))}"
                       + ("" if state == "available" else f" ({state.replace('_', ' ')})") + ".")
        rules = config.rules()
        alone = [r.words for r in rules.values() if r.level == "independent"]
        asks = [r.words for r in rules.values() if r.level == "player"]
        out.append(f"{name} may {', '.join(alone)} without asking; needs {player_name}'s word to {', '.join(asks)}. "
                   f"{name} follows {player_name}'s orders but says so plainly when one cannot be done or would weaken "
                   f"the watch, and offers a better way.")
        for r in S.decisions(db, det.det_id, limit=3):
            if now is not None and now - r["game_time"] > 1.0:
                continue
            words = {"done": "did", "declined": "refused", "clarify": "asked what was meant by",
                     "pending_player": f"is waiting for {player_name}'s word on", "proposed": "proposed",
                     "approved": "got approval for", "denied": "was refused"}.get(r["outcome"], r["outcome"])
            out.append(f"Just now {name} {words} a matter ({r['kind'].replace('_', ' ')}): {r['reason']}")
        from livingworld.wardens import command
        for r in command.pending(db, det)[:3]:
            out.append(f"{name} has asked {player_name} to authorise: {r['kind'].replace('_', ' ')} ({r['reason']}). "
                       f"Raise it if {player_name} has not answered.")
        if cfg and cfg.doctrine_note:
            out.append(f"How {name} runs it: {cfg.doctrine_note}.")
        out.append(f"{name} only knows what reports and her own eyes tell them; {name} never "
                   f"claims a Warden did something no report says.")
    return out


def holder_lines(db, npc_id: int, name: str, present: list[int]) -> list[str]:
    """Secrets this person holds about the people in front of them (not their own detachment's roster, which the
    Warden and commander lines already give)."""
    if S.posting(db, npc_id) is not None or any(d.commander_id == npc_id for d in S.detachments(db)):
        return []
    out = []
    for r in S.covers_known_by(db, npc_id):
        if r["npc_id"] in present and S.cover_of(db, r["npc_id"]) is not None:
            cover = S.cover_of(db, r["npc_id"])
            out.append(f"{name} knows that {S.name(db, r['npc_id'])}, who passes as {cover.public_role}, is secretly "
                       f"a Plains Warden ({ORIGIN_WORDS.get(r['origin'], r['origin'])}). Keep it quiet.")
    return out


def lines(db, npc_id: int, name: str, present: list[int], hour: float | None, player_name: str,
          now: float | None = None) -> list[str]:
    return (warden_lines(db, npc_id, name, present, hour, player_name)
            + commander_lines(db, npc_id, name, player_name, now)
            + holder_lines(db, npc_id, name, present))
