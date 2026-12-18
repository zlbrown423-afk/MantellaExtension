"""What the game measured at one poll, parsed and checked. Everything an interjection may state comes from here or
from the speaker's own records; nothing is guessed.

Companion entries (``KEY_COMPANIONS``, nested dicts):
    mantella_actor_refid / mantella_actor_baseid (int), mantella_actor_name, mantella_actor_base_plugin,
    mantella_actor_ref_plugin, mantella_lw_init_dist (metres to the player), mantella_lw_init_los (the companion
    can see the player), mantella_lw_init_busy (in combat, sitting in a scene, talking to someone, dead ...).
People entries (``KEY_PEOPLE``, nested dicts, children already left out by the game):
    the same identity keys, mantella_lw_init_dist, mantella_lw_init_seen_by (int[]: ref ids of the companions who
    have line of sight to them), mantella_lw_init_hostile, mantella_lw_init_dead.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from livingworld import initiative as K
from livingworld.store.identity import KEY_BASE_PLUGIN, KEY_REF_PLUGIN, parse_form_id

KEY_REFID = "mantella_actor_refid"
KEY_BASEID = "mantella_actor_baseid"
KEY_NAME = "mantella_actor_name"
KEY_DIST = "mantella_lw_init_dist"
KEY_LOS = "mantella_lw_init_los"
KEY_BUSY = "mantella_lw_init_busy"
KEY_SEEN_BY = "mantella_lw_init_seen_by"
KEY_HOSTILE = "mantella_lw_init_hostile"
KEY_DEAD = "mantella_lw_init_dead"

STATES = ("in_combat", "sneaking", "weapon_drawn", "swimming", "mounted", "menu", "quiet")
WEATHER = {0: "pleasant", 1: "cloudy", 2: "rainy", 3: "snowy"}

# how far a companion can be and still take part in what the player is doing (metres)
NEAR = 20.0
EARSHOT = 25.0   # a remark is heard by the player from up to here (an approach covers the rest)


def _f(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _i(v: Any, default: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _b(v: Any) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes")
    return bool(v)


@dataclass(frozen=True)
class Actor:
    form: int                      # the runtime form id as the game sent it (echoed back to the game)
    ref_key: str                   # "plugin|0x00xxxxxx" of the reference
    base_plugin: str
    base_local: str
    mantella_id: str               # the 6-hex id Mantella's Character.ref_id uses
    name: str
    dist: float
    los: bool = False              # companions: can see the player
    busy: bool = False
    seen_by: tuple[int, ...] = ()  # people: companion forms with line of sight to them
    hostile: bool = False
    dead: bool = False


def _actor(raw: Any, companion: bool) -> Actor | None:
    if not isinstance(raw, dict) or raw.get(KEY_REFID) in (None, "") or not raw.get(KEY_NAME):
        return None
    try:
        ref = parse_form_id(raw[KEY_REFID], raw.get(KEY_REF_PLUGIN))
        base = parse_form_id(raw.get(KEY_BASEID, raw[KEY_REFID]), raw.get(KEY_BASE_PLUGIN))
    except (TypeError, ValueError):
        return None
    seen = tuple(_i(x) for x in (raw.get(KEY_SEEN_BY) or []) if x not in (None, ""))
    return Actor(form=_i(raw[KEY_REFID]), ref_key=ref.full, base_plugin=base.plugin, base_local=base.local_id,
                 mantella_id=ref.mantella_id.lower(), name=str(raw[KEY_NAME]).strip(), dist=max(0.0, _f(raw.get(KEY_DIST), 999.0)),
                 los=_b(raw.get(KEY_LOS)) if companion else False, busy=_b(raw.get(KEY_BUSY)),
                 seen_by=seen, hostile=_b(raw.get(KEY_HOSTILE)), dead=_b(raw.get(KEY_DEAD)))


@dataclass
class Observation:
    world_id: str
    game_days: float
    real_time: float
    location: str
    location_prev: str
    location_ago: float            # -1 when no change since the game loaded
    interior: bool
    weather: int                   # -1 indoors / unknown
    loaded_ago: float
    state: frozenset[str]
    stats: dict[str, int]
    companions: list[Actor] = field(default_factory=list)
    people: list[Actor] = field(default_factory=list)
    watchers: int = 0

    @property
    def place(self) -> str:
        return self.location or "the wilds"

    def weather_word(self) -> str:
        return WEATHER.get(self.weather, "")

    def hour(self) -> float:
        return (self.game_days % 1.0) * 24.0

    def near_companions(self) -> list[Actor]:
        """Companions who can take part: close enough, not busy."""
        return [c for c in self.companions if not c.busy and not c.dead and c.dist <= EARSHOT]


def parse(request: dict[str, Any]) -> Observation:
    stats_raw = list(request.get(K.KEY_STATS) or [])
    stats = {name: _i(stats_raw[i]) for i, name in enumerate(K.STAT_NAMES) if i < len(stats_raw)}
    state = frozenset(str(s).strip().lower() for s in (request.get(K.KEY_STATE) or []) if str(s).strip().lower() in STATES)
    companions = [a for a in (_actor(r, True) for r in (request.get(K.KEY_COMPANIONS) or [])) if a is not None]
    forms = {c.form for c in companions}
    people = [a for a in (_actor(r, False) for r in (request.get(K.KEY_PEOPLE) or []))
              if a is not None and a.form not in forms]
    return Observation(
        world_id=str(request.get(K.KEY_WORLD_ID) or ""),
        game_days=_f(request.get(K.KEY_GAME_DAYS)),
        real_time=_f(request.get(K.KEY_REAL_TIME)),
        location=str(request.get(K.KEY_LOCATION) or "").strip(),
        location_prev=str(request.get(K.KEY_LOCATION_PREV) or "").strip(),
        location_ago=_f(request.get(K.KEY_LOCATION_AGO), -1.0),
        interior=_b(request.get(K.KEY_INTERIOR)),
        weather=_i(request.get(K.KEY_WEATHER), -1),
        loaded_ago=_f(request.get(K.KEY_LOADED_AGO), 9999.0),
        state=state,
        stats=stats,
        companions=companions,
        people=people,
        watchers=max(0, _i(request.get(K.KEY_WATCHERS))),
    )
