"""Mantella's own tool calls, judged before the game receives them (only with MANTELLA_LW_ENFORCE=1).

* Attack (``mantella_npc_offended``) by a FOLLOWER on someone other than the player: the follower's decision is
  worked out (conscience.py) and stored; a follower who refuses is taken out of the call's sources, and a call with no
  sources left is dropped, so nothing reaches Papyrus. ``comply_nonlethal`` still passes: E1 cannot make the game's
  attack non-lethal (that needs E4); the follower is told to hold back and the decision records the cap.
  Non-followers' Attack calls (an NPC offended by the player) pass unchanged. A target Living World cannot identify
  (someone nearby who is not in the conversation) passes unchanged, logged as provisional: E1 never blocks what it
  cannot judge.
* ReportCrime (``mantella_npc_reportcrime``): the amount snaps to the vanilla table and the call is written to the
  ledger with charge, crime faction, amount and reason.
* AbsolveCrime (``mantella_npc_absolvecrime``): linked to the exact report it reverses, or recorded as unlinked;
  dropped for a violent charge.

The vanilla follower command (dialogue or the VR pointer) never passes through here and is not changed.
"""
from __future__ import annotations

import copy
import logging
from dataclasses import dataclass

from livingworld.enforce import conscience as K, config as C, ledger as LG

logger = logging.getLogger(__name__)

ATTACK, REPORT, ABSOLVE = "mantella_npc_offended", "mantella_npc_reportcrime", "mantella_npc_absolvecrime"
REFUSALS = (K.REFUSE, K.DEFEND, K.LEAVE)


@dataclass(frozen=True)
class Person:
    name: str
    npc_id: int | None
    is_player: bool = False
    is_follower: bool = False
    is_guard: bool = False
    crime_faction: str | None = None
    crime_plugin: str | None = None


def _by_name(people: list[Person], name) -> Person | None:
    if not isinstance(name, str):
        return None
    n = name.strip().lower()
    return next((p for p in people if p.name.strip().lower() == n), None)


def judge(db, actions: list, people: list[Person], *, now: float, conv_id: int | None, hold: str | None,
          player_text: str = "", source: str = "tool_call") -> tuple[list, list[str]]:
    """The actions to send, and log lines saying what changed and why."""
    out, said = [], []
    player = next((p for p in people if p.is_player), None)
    npcs = [p for p in people if not p.is_player]
    for action in actions:
        if not isinstance(action, dict):
            out.append(action)
            continue
        ident = action.get("identifier")
        if ident == ATTACK:
            kept = _attack(db, action, people, player, now=now, conv_id=conv_id, hold=hold, source=source, said=said)
            if kept is not None:
                out.append(kept)
        elif ident in (REPORT, ABSOLVE):
            kept = _bounty(db, action, npcs, player, now=now, conv_id=conv_id, player_text=player_text, said=said)
            if kept is not None:
                out.append(kept)
        else:
            out.append(action)
    return out, said


def _attack(db, action: dict, people, player, *, now, conv_id, hold, source, said) -> dict | None:
    args = action.get("arguments") or {}
    target = _by_name(people, args.get("target"))
    sources = args.get("source")
    names = sources if isinstance(sources, list) else [sources]
    if target is None or target.is_player or target.npc_id is None:
        if target is None:
            C.Provisional().add("the attack target", "passed unchanged (not someone Living World can identify)",
                                args.get("target"))
        return action
    keep = []
    for name in names:
        p = _by_name(people, name)
        if p is None or not p.is_follower or p.npc_id is None:
            keep.append(name)
            continue
        recent = K.latest(db, p.npc_id, target.npc_id, since=now - 0.01)
        if recent is not None and recent["conv_id"] == conv_id and recent["source"] == "words":
            outcome = recent["outcome"]
        else:
            d = K.judge(db, p.npc_id, target.npc_id, player.npc_id if player else None, now, action="attack",
                        in_service=True, hold=hold)
            K.store(db, p.npc_id, target.npc_id, d, now, action="attack",
                    ordered_by_id=player.npc_id if player else None, source=source, conv_id=conv_id)
            outcome = d.outcome
        if outcome in REFUSALS:
            said.append(f"{p.name} refuses to attack {target.name} ({outcome}); Attack call not sent for them")
        else:
            keep.append(name)
    if not keep:
        return None
    if keep == names:
        return action
    new = copy.deepcopy(action)
    new["arguments"]["source"] = keep if isinstance(sources, list) else keep[0]
    return new


def _bounty(db, action: dict, npcs, player, *, now, conv_id, player_text, said) -> dict | None:
    args = action.get("arguments") or {}
    requested = args.get("crime_gold")
    guard = next((p for p in npcs if p.is_guard), None)
    reporter = npcs[0] if len(npcs) == 1 else None
    prov = C.Provisional()
    reason = (f"{reporter.name if reporter else 'someone in the conversation'} acted on: "
              f"\"{(player_text or '').strip()[:200]}\"")
    kw = dict(reason=reason, subject_id=player.npc_id if player else None,
              reporter_id=reporter.npc_id if reporter else None, guard_id=guard.npc_id if guard else None,
              crime_faction=guard.crime_faction if guard else None, crime_plugin=guard.crime_plugin if guard else None,
              conv_id=conv_id, prov=prov)
    if action["identifier"] == REPORT:
        e = LG.report(db, requested, now, **kw)
    else:
        e = LG.absolve(db, requested, now, **kw)
    if not e.sent:
        said.append(f"AbsolveCrime of {requested} gold not sent: {e.drop_reason} (ledger entry {e.entry_id})")
        return None
    if e.amount_applied != requested:
        said.append(f"{action['identifier']} {requested} gold sent as {e.amount_applied} ({e.charge}; ledger entry {e.entry_id})")
        new = copy.deepcopy(action)
        new["arguments"]["crime_gold"] = e.amount_applied
        return new
    return action
