"""Decision: what an observer chooses, from their assessment, mission and doctrine.

Every possible action gets a score from the same few terms (the odds, how sure they are, what the mission asks,
and the five doctrine values); the highest wins, ties broken by the fixed order in ``tactics.ACTIONS``. The
reasons list the terms that carried the choice, so a log or a prompt can say why ("outnumbered three to one at
night; a cautious commander shadows instead of attacking").

Hard rules before scoring, so no doctrine can produce nonsense:
* ``ambush`` only when the other side has not noticed them; ``call_reinforcements`` only when help exists;
* ``detain`` only for a side that takes prisoners, with the odds clearly in their favour and a mission that
  allows it; never against a side much stronger;
* nobody ``negotiate``s with a side that has not been seen.
"""
from __future__ import annotations

from dataclasses import dataclass

from livingworld.tactics import ACTIONS
from livingworld.tactics.assess import Assessment
from livingworld.tactics.doctrine import Doctrine

MISSION_BONUS = {
    "hunt": {"engage": 0.2, "ambush": 0.15, "shadow": 0.1, "detain": 0.15},
    "capture": {"detain": 0.35, "shadow": 0.15, "ambush": 0.1},
    "hold": {"engage": 0.1, "intimidate": 0.1, "retreat": -0.2, "avoid": -0.2},
    "patrol": {"intimidate": 0.1, "shadow": 0.1, "call_reinforcements": 0.05},
    "escort": {"avoid": 0.2, "retreat": 0.05, "engage": -0.1, "ambush": -0.2},
    "parley": {"negotiate": 0.45, "engage": -0.3, "ambush": -0.4},
    "travel": {"avoid": 0.15, "negotiate": 0.05},
}


@dataclass(frozen=True)
class Decision:
    action: str
    scores: dict
    reasons: tuple[str, ...]

    def line(self) -> str:
        return f"{self.action}: " + "; ".join(self.reasons)


def _odds_words(a: Assessment) -> str:
    if not a.their_count:
        return "nobody in sight"
    r = a.ratio
    if r >= 2.5:
        return f"far stronger ({a.own_count} against {a.their_count})"
    if r >= 1.3:
        return f"stronger ({a.own_count} against {a.their_count})"
    if r > 0.77:
        return f"evenly matched ({a.own_count} against {a.their_count})"
    if r > 0.4:
        return f"outmatched ({a.own_count} against {a.their_count})"
    return f"badly outmatched ({a.own_count} against {a.their_count})"


def decide(a: Assessment, d: Doctrine, mission: str = "patrol", *, at_war: bool = False,
           takes_prisoners_from: bool = True) -> Decision:
    """``at_war``: the observer's side is openly fighting the side it sees (else fighting needs a real reason).
    ``takes_prisoners_from``: the other side is one this observer would take alive (not wild beasts)."""
    adv, conf = a.advantage, a.confidence
    bonus = MISSION_BONUS.get(mission, {})
    peace = 0.0 if at_war else 0.25        # not at war: starting a fight has a political cost
    s: dict[str, float] = {}
    s["engage"] = 0.55 * adv + 0.4 * d.aggression - 0.3 * d.caution + 0.15 * d.ambition + 0.25 * d.desperation \
        - 0.25 * (1 - conf) * d.caution - peace - 0.3 * a.own_wounded
    s["intimidate"] = (0.35 * adv + 0.25 * d.ambition + 0.2 * d.discipline + 0.1 * d.aggression
                       - 0.2 * d.desperation) if adv > 0 else -1.0
    s["negotiate"] = (0.35 * d.caution + 0.2 * d.discipline - 0.3 * d.aggression - 0.2 * d.desperation
                      + 0.1 * max(0.0, -adv) + (0.1 if not at_war else -0.2)) if a.their_count else -1.0
    s["retreat"] = -0.6 * adv + 0.35 * d.caution - 0.3 * d.discipline - 0.45 * d.desperation + 0.4 * a.own_wounded - 0.25
    s["call_reinforcements"] = (0.25 + 0.3 * d.discipline + 0.2 * d.caution - 0.4 * max(0.0, adv)
                                - 0.2 * d.ambition) if a.help_own and a.their_count else -1.0
    s["shadow"] = 0.3 * d.caution + 0.2 * (1 - conf) + 0.15 * d.discipline - 0.25 * abs(adv) - 0.1 * d.aggression \
        if a.their_count else -1.0
    s["ambush"] = (0.2 + 0.3 * d.ambition + 0.3 * d.aggression - 0.25 * d.caution + 0.3 * adv - peace
                   ) if a.unseen and a.their_count else -1.0
    s["avoid"] = (0.35 * d.caution - 0.2 * d.ambition - 0.3 * adv - 0.1 * d.aggression - 0.05) if a.unseen else -1.0
    s["detain"] = -1.0
    if d.prefers_detention and takes_prisoners_from and a.their_count and a.ratio >= 1.6 \
            and mission in ("capture", "hunt", "patrol", "hold"):
        s["detain"] = s["engage"] + 0.12 + 0.15 * d.discipline + (0.1 if a.their_armed == 0 else 0.0)
    for k, v in bonus.items():
        if s.get(k, -1.0) > -1.0:
            s[k] += v
    best = max(ACTIONS, key=lambda k: (round(s[k], 6), -ACTIONS.index(k)))
    reasons = [_odds_words(a)]
    if a.notes:
        reasons.append(", ".join(a.notes))
    if conf < 0.7:
        reasons.append("unsure how many there are")
    if a.own_wounded >= 0.5:
        reasons.append("half their own side is hurt")
    if a.their_leaders:
        reasons.append("recognises " + ", ".join(a.their_leaders))
    lean = max(("caution", d.caution), ("aggression", d.aggression), ("ambition", d.ambition),
               ("discipline", d.discipline), ("desperation", d.desperation), key=lambda kv: kv[1])
    reasons.append(f"{d.name.replace('_', ' ')}, who leans on {lean[0]}")
    if not at_war and best in ("engage", "ambush", "detain"):
        reasons.append("willing to start a fight outside open war")
    return Decision(best, {k: round(v, 3) for k, v in s.items()}, tuple(reasons))
