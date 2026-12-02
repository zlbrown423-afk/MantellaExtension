"""Applying the player's spoken orders (``words.py``) through the commander's rules (``command.py``).

Who is being ordered: a commander of an active detachment who is in the conversation. Taking command needs no
detachment yet: "Grelka, take command of the Riften detachment" deploys it (the data's default count) under the
person addressed, the real way into phase 1 outside the test commands.

Returns plain notes for the dialogue model ("Grelka refused: ... Instead: ..."), so the commander answers with the
decision the rules made; the decisions themselves are ``command_decision`` rows.
"""
from __future__ import annotations

from livingworld.wardens import command as C, config, deploy as D
from livingworld.wardens import store as S
from livingworld.wardens.words import Order

FIRST = "riften"
OUTCOME = {"done": "agreed and saw to it", "declined": "refused", "clarify": "asked what was meant",
           "pending_player": "said it needs the commander's word", "proposed": "proposed instead"}


def _note(name: str, v: C.Verdict) -> str:
    text = f"{name} {OUTCOME.get(v.outcome, v.outcome)}: {v.reason}."
    if v.alternative:
        text += f" {name} suggests: {v.alternative}."
    return text + f" {name} says this in their own words, without inventing anything else."


def _commanded(db, people: dict[int, str]) -> tuple[S.Detachment, int] | None:
    for det in S.detachments(db):
        if det.status == "active" and det.commander_id in people:
            return det, det.commander_id
    return None


def _addressee(db, people: dict[int, str]) -> int | None:
    """Whom "take command" is said to: the data's commander if present, else the only person present."""
    cfg = config.by_key(FIRST)
    if cfg is not None:
        cid = S.find_person(db, cfg.commander)
        if cid in people:
            return cid
    return next(iter(people)) if len(people) == 1 else None


def _warden_named(db, det: S.Detachment, said: str | None) -> int | None:
    if not said:
        return None
    said = said.lower()
    for p in S.wardens(db, det):
        n = S.name(db, p.npc_id).lower()
        if n == said or n.split()[0] == said:
            return p.npc_id
    return None


def apply(db, found: list[Order], people: dict[int, str], now: float) -> list[str]:
    notes: list[str] = []
    for order in found:
        if order.verb == "appoint":
            who = _addressee(db, people)
            if who is None:
                continue
            det = S.detachment(db, FIRST)
            if det is None:
                D.deploy(db, FIRST, now, set_by="player", commander=False)
                det = S.detachment(db, FIRST)
            elif det.status != "active":
                S.add_change(db, det.det_id, "status", now, set_by="player", status="active", reason="command given")
                det = S.detachment(db, FIRST)
            if D.appoint(db, det, who, now, set_by="player", reason="appointed by the player in person"):
                n = len(S.wardens(db, det))
                notes.append(f"{people[who]} has just been given command of the {det.name} of the Plains Wardens "
                             f"({n} Wardens{', serving undercover' if config.by_key(FIRST).undercover else ''}). "
                             f"{people[who]} accepts or voices doubts in their own words.")
            continue
        found_cmd = _commanded(db, people)
        if found_cmd is None:
            continue
        det, cid = found_cmd
        name = people[cid]
        if order.verb == "assign":
            cfg = config.by_key(det.key)
            wid = _warden_named(db, det, order.who)
            post = C._find_post(cfg, order.where or "") if cfg else None
            v = C.assign(db, det, wid, post.key if post else None, now, by="player", insist=order.insist)
            notes.append(_note(name, v))
        elif order.verb in ("approve", "deny"):
            waiting = C.pending(db, det)
            if not waiting:
                continue
            C.answer(db, det, waiting[-1]["decision_id"], order.verb == "approve", now)
            notes.append(f"{name} hears that the request ({waiting[-1]['kind'].replace('_', ' ')}) is "
                         f"{'approved' if order.verb == 'approve' else 'denied'}.")
        elif order.verb == "raid":
            v = C.judge(db, det, "dangerous_raid", by_player=True, insist=order.insist)
            v = C._record(db, det, v, now, "player", {"target": order.where, "insist": order.insist})
            if v.outcome == "done":
                notes.append(f"{name} agrees to plan a raid on {order.where}. Nothing has happened yet: the raid is "
                             f"planned, not carried out, so {name} must not speak as if it is done.")
            else:
                notes.append(_note(name, v))
    return notes
