"""Perception and assessment: what one observer sees, and what they make of the odds.

The game (or a test, or the crisis director for events away from the player) builds an ``Observation`` from the
observer's point of view. Only people the observer can see are counted: ``visible`` False, or further than the
observer's sight range (shorter at night, shorter still in fog or rain), and they do not exist for this
observer. The observer's own side counts everyone in it they can see, themselves included.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

SIGHT_DAY_M = 120.0          # open ground, daylight
SIGHT_NIGHT_M = 45.0
SIGHT_INTERIOR_M = 35.0
BAD_WEATHER = 0.6            # fog, heavy rain or snow shorten sight by this factor

ARMOR = {"none": 0.8, "clothes": 0.8, "light": 1.0, "heavy": 1.3, "robes": 0.9}
UNARMED = 0.25               # someone with no weapon drawn or sheathed and no magic counts this much
CASTER = 0.9                 # a visible mage (robes, hands glowing) counts as armed, a little less in a press
MOUNTED = 1.3
FORMATION = 1.1              # a group keeping order is worth more than the same people strung out
LEADER = 0.1                 # each recognised leader adds this share to their side, at most LEADER_CAP
LEADER_CAP = 0.2


@dataclass(frozen=True)
class Seen:
    """One person as the observer sees them. ``side`` is the APPARENT side, from uniform and banner ('thalmor',
    'whiterun', 'stormcloaks', 'empire', 'bandit', 'civilian', 'unknown'), not their true allegiance."""
    side: str
    armed: bool = True
    caster: bool = False
    armor: str = "light"
    health: float = 1.0          # 0..1 as it looks (limping, bloodied)
    distance_m: float = 20.0
    visible: bool = True
    leader: bool = False         # someone the observer recognises as in command (a known commander, a Jarl)
    mounted: bool = False
    in_formation: bool = False
    name: str | None = None


@dataclass(frozen=True)
class Ground:
    interior: bool = False
    night: bool = False
    bad_weather: bool = False
    own_cover: bool = False       # the observer's side has cover (rocks, walls, trees) the other side lacks
    high_ground: bool = False     # the observer's side holds higher ground
    defending_walls: bool = False # the observer's side defends a wall, gate or palisade
    unseen: bool = False          # the other side has not noticed the observer's side yet
    help_own_m: float | None = None   # how far the nearest help for the observer's side is, if any
    help_them_m: float | None = None  # how far help for the other side is, if the observer knows of any


@dataclass(frozen=True)
class Observation:
    observer_side: str
    own: tuple[Seen, ...]
    others: tuple[Seen, ...]
    ground: Ground = field(default_factory=Ground)
    hostile_sides: tuple[str, ...] = ()   # sides the observer's side is openly at war with right now


@dataclass(frozen=True)
class Assessment:
    own_count: int
    their_count: int
    own_strength: float
    their_strength: float
    ratio: float                  # own / theirs after ground; >1 favours the observer
    advantage: float              # log2(ratio) squashed to -1..1
    confidence: float             # 0..1, how sure the observer can be
    own_wounded: float            # share of the observer's side under half health
    their_wounded: float
    their_leaders: tuple[str, ...]
    own_leader: bool
    their_sides: tuple[str, ...]  # apparent sides of the others, most numerous first
    their_armed: int
    unseen: bool
    help_own: bool
    help_them: bool
    notes: tuple[str, ...]


def sight_range(g: Ground) -> float:
    r = SIGHT_INTERIOR_M if g.interior else (SIGHT_NIGHT_M if g.night else SIGHT_DAY_M)
    return r * (BAD_WEATHER if g.bad_weather and not g.interior else 1.0)


def perceived(people, g: Ground) -> list[Seen]:
    """The people this observer can actually see."""
    r = sight_range(g)
    return [p for p in people if p.visible and p.distance_m <= r]


def unit_value(p: Seen) -> float:
    if p.armed:
        v = 1.0
    elif p.caster:
        v = CASTER
    else:
        v = UNARMED
    v *= ARMOR.get(p.armor, 1.0)
    v *= 0.3 + 0.7 * max(0.0, min(1.0, p.health))
    if p.mounted:
        v *= MOUNTED
    return v


def side_strength(people: list[Seen]) -> float:
    if not people:
        return 0.0
    total = sum(unit_value(p) for p in people)
    if sum(1 for p in people if p.in_formation) * 2 >= len(people) and len(people) >= 3:
        total *= FORMATION
    leaders = sum(1 for p in people if p.leader)
    return total * (1.0 + min(LEADER_CAP, LEADER * leaders))


def assess(obs: Observation) -> Assessment:
    g = obs.ground
    own = perceived(obs.own, g) or [p for p in obs.own[:1]]     # the observer always counts themselves
    seen = perceived(obs.others, g)
    hidden = len(obs.others) - len(seen)
    own_s, their_s = side_strength(own), side_strength(seen)
    notes: list[str] = []
    mult = 1.0
    if g.defending_walls:
        mult *= 1.5
        notes.append("defending walls")
    if g.high_ground:
        mult *= 1.15
        notes.append("high ground")
    if g.own_cover:
        mult *= 1.1
        notes.append("in cover")
    if g.unseen:
        mult *= 1.25
        notes.append("not yet seen")
    help_own = g.help_own_m is not None and g.help_own_m <= 300
    help_them = g.help_them_m is not None and g.help_them_m <= 300
    if help_own:
        notes.append("help close by")
    if help_them:
        notes.append("their help close by")
    ratio = (own_s * mult) / max(their_s, 0.1)
    advantage = max(-1.0, min(1.0, math.log2(max(ratio, 1e-3)) / 2.0)) if seen else 1.0
    # confidence: falls at night, in bad weather, at long range, and when the observer saw people slip out of view
    conf = 1.0
    if g.night:
        conf -= 0.2
    if g.bad_weather:
        conf -= 0.1
    if seen:
        far = sum(1 for p in seen if p.distance_m > 0.6 * sight_range(g)) / len(seen)
        conf -= 0.2 * far
    if hidden:
        conf -= min(0.3, 0.1 * hidden)
    sides: dict[str, int] = {}
    for p in seen:
        sides[p.side] = sides.get(p.side, 0) + 1
    their_sides = tuple(k for k, _ in sorted(sides.items(), key=lambda kv: (-kv[1], kv[0])))
    return Assessment(
        own_count=len(own), their_count=len(seen), own_strength=round(own_s, 3), their_strength=round(their_s, 3),
        ratio=round(ratio, 3), advantage=round(advantage, 3), confidence=round(max(0.1, conf), 3),
        own_wounded=round(sum(1 for p in own if p.health < 0.5) / max(1, len(own)), 3),
        their_wounded=round(sum(1 for p in seen if p.health < 0.5) / max(1, len(seen)), 3),
        their_leaders=tuple(p.name or p.side for p in seen if p.leader),
        own_leader=any(p.leader for p in own), their_sides=their_sides,
        their_armed=sum(1 for p in seen if p.armed or p.caster), unseen=g.unseen, help_own=help_own,
        help_them=help_them, notes=tuple(notes))


def group(side: str, n: int, **kw) -> tuple[Seen, ...]:
    """n alike people (for tests, the director's offscreen odds, and the doc's examples)."""
    return tuple(Seen(side=side, **kw) for _ in range(max(0, n)))
