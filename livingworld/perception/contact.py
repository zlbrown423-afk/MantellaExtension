"""Was it an attack? Contact intent for ``hit`` records, before anyone forms a memory of it.

The December 1 Ratway session (audit doc WL1rkD93uEF247qCmeozeb): two unarmed contacts with followers in a tight
corridor were stored as assaults, so Mjoll remembered Zachary "hitting" Lydia and Marcurio, decided he was quick
to violence, trusted him less and passed it on. The game sends a hit for any physical contact it scores as one
(in VR, PLANCK turns hand and weapon collisions into game hits), so a hit alone says nothing about intent.

Here one hit is classed from several independent indicators the game can give (``records.CONTACT_FIELDS``):

* ``defensive``   the victim was already fighting the player: fighting back is not news;
* ``intentional`` the game counted a crime (``via=assault``), or real damage to someone who is not the player's
                  follower, or the victim turned on the player, or a power, sneak or bash attack that hurt, or a
                  run of damaging hits on one person;
* ``collision``   no damage at all, with bare hands or the weapon put away;
* ``accidental``  a follower, hardly hurt, no fight and no crime;
* ``ambiguous``   anything else (a light hit with a weapon out on a stranger), and every record from an older
                  game build that sends no indicators, unless the game counted it as a crime.

Only ``intentional`` makes the memories, opinion changes, gossip and reputation that a hit always made.
``ambiguous`` leaves a small memory with no verdict and changes nothing else. The rest are kept only as the
event row, with the class and the reasons, so a correction or an audit can see them.
Rules only, no model call. Off with ``MANTELLA_LW_CONTACT_INTENT=0`` (every hit is an attack again).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

ENV = "MANTELLA_LW_CONTACT_INTENT"

INTENTIONAL = "intentional"
AMBIGUOUS = "ambiguous"
ACCIDENTAL = "accidental"
COLLISION = "collision"
DEFENSIVE = "defensive"
INTENTS = (INTENTIONAL, AMBIGUOUS, ACCIDENTAL, COLLISION, DEFENSIVE)

HURT = 0.05          # a share of health lost at or over this is real damage
SCRATCH = 0.005      # under this, no damage at all
STREAK = 3           # damaging hits on one person within ten seconds (the game counts them) that make a beating


def enabled() -> bool:
    return os.environ.get(ENV, "").strip().lower() not in {"0", "false", "no", "off"}


@dataclass
class Contact:
    intent: str
    confidence: float
    reasons: list[str] = field(default_factory=list)

    @property
    def is_attack(self) -> bool:
        return self.intent == INTENTIONAL

    def payload(self) -> dict:
        return {"intent": self.intent, "intent_confidence": self.confidence, "intent_reasons": self.reasons}


def _flag(c: dict, key: str) -> bool | None:
    v = c.get(key)
    return None if v is None else v in ("1", "true", "yes")


def _share(c: dict, key: str) -> float | None:
    try:
        return max(0.0, min(1.0, float(c[key])))
    except (KeyError, ValueError):
        return None


def damage(c: dict) -> float | None:
    """Share of health the hit took (0..1), or None when the game did not say."""
    before, after = _share(c, "hp0"), _share(c, "hp1")
    if before is None or after is None:
        return None
    return round(max(0.0, before - after), 3)


def classify(record) -> Contact:
    """The intent of one ``hit`` record. Never raises on odd values: an unreadable field counts as unknown."""
    c = record.contact or {}
    via = (record.via or "").lower()
    if not enabled():
        return Contact(INTENTIONAL, 1.0, ["contact intent switched off"])
    if _flag(c, "pre"):
        return Contact(DEFENSIVE, 0.9, ["the victim was already fighting the player"])
    if via == "assault":
        return Contact(INTENTIONAL, 0.95, ["the game counted an assault"])
    if not c:
        return Contact(AMBIGUOUS, 0.3, ["no intent indicators from the game (older build)"])
    dmg = damage(c)
    team = bool(_flag(c, "team"))
    drawn = _flag(c, "drawn")
    src = c.get("src") or ""
    turned = (c.get("vc") or "") == "player"
    special = [name for key, name in (("pa", "power attack"), ("sn", "sneak attack"), ("ba", "bash"))
               if _flag(c, key)]
    try:
        streak = int(c.get("streak") or 0)
    except ValueError:
        streak = 0
    hurt = dmg is not None and dmg >= HURT
    reasons: list[str] = []
    if turned:
        reasons.append("the victim turned on the player")
    if hurt and not team:
        reasons.append(f"took {round(dmg * 100)}% of their health")
    if special and dmg is not None and dmg >= SCRATCH:
        reasons.append(" and ".join(special) + " that hurt")
    if streak >= STREAK and dmg is not None and dmg >= SCRATCH:
        reasons.append(f"{streak} hits on them in a few seconds")
    if hurt and team and (streak >= 2 or special):
        reasons.append(f"a follower hurt ({round(dmg * 100)}%) more than once")
    if reasons:
        return Contact(INTENTIONAL, min(0.95, 0.6 + 0.15 * len(reasons)), reasons)
    no_damage = dmg is not None and dmg < SCRATCH
    if no_damage and (src == "unarmed" or drawn is False):
        return Contact(COLLISION, 0.85, ["no damage", "bare hands" if src == "unarmed" else "weapon put away"])
    if team and (dmg is None or dmg < HURT):
        return Contact(ACCIDENTAL, 0.75 if dmg is not None else 0.6,
                       ["a follower", "no damage" if no_damage else "hardly hurt", "no fight, no crime"])
    return Contact(AMBIGUOUS, 0.5, ["contact without clear signs either way"])
