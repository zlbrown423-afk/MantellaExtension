"""The shared sense gate: what one person can see and hear from where they stand, worked out in code.

Every Living World system that asks "could this NPC have perceived that?" asks here, so the answer is
the same everywhere: event witnesses (``perception/formation.py``), the per-NPC awareness block
(``perception/awareness.py``), overheard conversations (``perception/overhear.py``) and anything new
that lets an NPC speak about the world on their own (companion interjections) should call
``sight``/``hearing``/``can_perceive`` rather than measure distance themselves.

Inputs come from the game (Papyrus), never from the conversation text:

* ``distance_m``: metres from the person to what is perceived;
* ``los``: the game's ``HasLOS`` (three ray picks; walls, doors, floors and terrain block it). The game does
  NOT clip an NPC's ``HasLOS`` to where they face, so facing is a separate input;
* ``angle``: ``abs(GetHeadingAngle(target))`` in degrees, 0 = looking straight at it, 180 = back turned.
  Builds that do not send it leave it ``None`` and facing is not judged (older behaviour);
* ``asleep``: ``GetSleepState() == 3``.

Rules (numbers are metres; configurable here, documented in the README):

Sight
  no line of sight, asleep, or beyond ``SIGHT_RANGE_M``: nothing seen. For an instant event (a blow, a
  grab) facing matters: within ``CENTRAL_DEG`` a clear look, up to ``PERIPHERAL_DEG`` only the corner of the
  eye (``unclear``), further round nothing. A lasting state (someone standing there undressed) ignores facing:
  people turn their heads.
Hearing (speech at talking volume)
  ``clear`` within ``CLEAR_SPEECH_M``, ``partial`` (fragments) within ``PARTIAL_SPEECH_M``, ``indistinct``
  (voices, no words) within ``INDISTINCT_SPEECH_M``. Without line of sight (a wall or a door between them)
  each band is multiplied by ``WALL_FACTOR``. Loud sounds (a fight, a shout) use ``LOUD_FACTOR`` times the
  range. Asleep: only loud sounds within ``clear`` range reach them, as ``indistinct``.
Attention
  personality moves the hearing bands a little (``attention``): nosy, anxious or suspicious people catch
  more, trusting and easy-going ones less. It never turns "no line of sight" into "seen".

Off with ``MANTELLA_LW_SENSES=0``: every caller falls back to its old distance + line-of-sight test.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

ENV = "MANTELLA_LW_SENSES"

SIGHT_RANGE_M = 20.0          # same as formation.SIGHT_RANGE_M: further than this nobody is sure of anything
CLEAR_VIEW_M = 8.0
CENTRAL_DEG = 60.0            # within this of straight ahead: a proper look
PERIPHERAL_DEG = 110.0        # up to this: the corner of the eye; beyond it, behind them
PERIPHERAL_CONFIDENCE = 0.6   # what the corner of the eye is worth

CLEAR_SPEECH_M = 5.0
PARTIAL_SPEECH_M = 10.0
INDISTINCT_SPEECH_M = 18.0
WALL_FACTOR = 0.5
LOUD_FACTOR = 2.0

LEVELS = ("none", "indistinct", "partial", "clear")


def enabled() -> bool:
    return os.environ.get(ENV, "").strip().lower() not in {"0", "false", "no", "off"}


@dataclass(frozen=True)
class Senses:
    """Where one person stands relative to what might be perceived."""
    distance_m: float
    los: bool
    angle: float | None = None     # degrees off their facing; None = the game did not say
    asleep: bool = False

    @classmethod
    def of(cls, witness) -> "Senses":
        """From a ``records.Witness`` (or anything with the same fields)."""
        return cls(float(witness.distance_m), bool(witness.had_los), getattr(witness, "angle", None),
                   bool(getattr(witness, "asleep", False)))


@dataclass(frozen=True)
class Sight:
    level: str            # 'clear' | 'unclear' | 'none'
    confidence: float     # how sure they can be of what they saw (0 when none)
    reason: str           # why, for logs and tests


@dataclass(frozen=True)
class Hearing:
    level: str            # one of LEVELS
    reason: str


def attention(traits: dict[str, float] | None) -> float:
    """A multiplier on hearing range from personality, 0.8 .. 1.2 (1.0 for an average person)."""
    if not traits:
        return 1.0
    nosy = traits.get("gossipy", 0.5) - 0.5
    anxious = traits.get("anxiety", 0.5) - 0.5
    wary = 0.5 - traits.get("trusting", 0.5)
    score = 0.5 * nosy + 0.3 * anxious + 0.3 * wary
    return round(max(0.8, min(1.2, 1.0 + 0.4 * score)), 3)


def sight(s: Senses, instant: bool = True) -> Sight:
    """What they could see. ``instant``: a brief event, where facing matters; False for a lasting state."""
    if s.asleep:
        return Sight("none", 0.0, "asleep")
    if not s.los:
        return Sight("none", 0.0, "no line of sight")
    if s.distance_m > SIGHT_RANGE_M:
        return Sight("none", 0.0, "too far")
    if s.distance_m <= CLEAR_VIEW_M:
        confidence = 0.95
    else:
        confidence = round(0.95 - 0.45 * (s.distance_m - CLEAR_VIEW_M) / (SIGHT_RANGE_M - CLEAR_VIEW_M), 2)
    if instant and s.angle is not None:
        if s.angle > PERIPHERAL_DEG:
            return Sight("none", 0.0, "facing away")
        if s.angle > CENTRAL_DEG:
            return Sight("unclear", round(confidence * PERIPHERAL_CONFIDENCE, 2), "corner of the eye")
    return Sight("clear" if confidence >= 0.8 else "unclear", confidence, "in view")


def hearing(s: Senses, loud: bool = False, attention_factor: float = 1.0) -> Hearing:
    """How well they could hear speech (or a loud sound) from there."""
    scale = attention_factor * (LOUD_FACTOR if loud else 1.0) * (1.0 if s.los else WALL_FACTOR)
    d = s.distance_m
    where = "" if s.los else " through a wall or door"
    if s.asleep:
        if loud and d <= CLEAR_SPEECH_M * scale:
            return Hearing("indistinct", "woken by the noise")
        return Hearing("none", "asleep")
    if d <= CLEAR_SPEECH_M * scale:
        return Hearing("clear", "close enough" + where)
    if d <= PARTIAL_SPEECH_M * scale:
        return Hearing("partial", "fragments" + where)
    if d <= INDISTINCT_SPEECH_M * scale:
        return Hearing("indistinct", "voices only" + where)
    return Hearing("none", "out of earshot")


def at_least(level: str, floor: str) -> bool:
    return LEVELS.index(level) >= LEVELS.index(floor)


def can_perceive(s: Senses, *, loud: bool = False, instant: bool = True,
                 attention_factor: float = 1.0) -> tuple[Sight, Hearing]:
    """Both senses at once: the one call a new feature needs ("may this NPC comment on that?").
    A feature should let the NPC speak of what they *saw* only when ``sight.level != 'none'``, and of what
    they *heard* (and only that much) when ``hearing.level != 'none'``."""
    return sight(s, instant), hearing(s, loud, attention_factor)


# ---- nearby people right now (MantellaConversation.BuildNearbyActorsContext) ----

@dataclass(frozen=True)
class Nearby:
    """A person near the player but not in the conversation, as the game reported them this turn."""
    name: str
    senses: Senses
    reported: bool        # the game sent line of sight for them (newer builds); False = distance only


def nearby_from_context(entries) -> list[Nearby]:
    """Parse Mantella's nearby-actors list. Builds without the senses fields give ``los`` unknown: treated as
    having line of sight (the old assumption), with ``reported`` False so callers can tell."""
    out: list[Nearby] = []
    for entry in entries or []:
        try:
            name = str(entry.get("name") or "").strip()
            if not name:
                continue
            distance = float(entry.get("distance", 0.0) or 0.0)
            reported = "los" in entry
            los = bool(entry.get("los")) if reported else True
            angle = entry.get("angle")
            angle = None if angle is None or angle == "" else abs(float(angle))
            out.append(Nearby(name, Senses(distance, los, angle, bool(entry.get("asleep", False))), reported))
        except (TypeError, ValueError, AttributeError):
            continue
    return out
