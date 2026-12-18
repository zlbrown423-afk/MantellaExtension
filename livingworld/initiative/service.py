"""The game's initiative poll, the pending opener, and what became of each remark.

One ``InitiativeService`` per server. ``handle`` answers a poll on the store of the world the game names; the
in-memory schedule (gaps, turn-taking, the counters' previous values) is kept per world and starts afresh when the
game is relaunched (its real-time clock goes back). Remarks and their outcomes go to the store (migration 046).
"""
from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from livingworld import initiative as K
from livingworld.initiative import compose, history as H, observe
from livingworld.initiative.occasions import Occasion, Recent, personal_occasions, world_occasions
from livingworld.initiative.schedule import Candidate, Choice, Scheduler
from livingworld.initiative.traits import ConversationalTraits, TraitBook
from src import utils

logger = utils.get_logger()

WINDOW = 300.0            # real seconds the looting / kill counters are summed over
POLL_GAP_QUIET = 25.0     # a longer gap between polls means a conversation or a menu: the quiet spell restarts
PENDING_FOR = 45.0        # real seconds a chosen remark waits for the game to start the conversation
APPROACH_BEYOND = 6.0     # metres: further than this, the companion walks over first
DEFAULT_POLL = 6.0


@dataclass
class Pending:
    remark_id: int | None
    form: int
    mantella_id: str
    npc_id: int | None
    name: str
    kind: str
    brief: str
    category: str
    chosen_at: float              # time.monotonic()
    started: bool = False
    spoken: bool = False
    answered: bool | None = None
    conv_id: int | None = None


@dataclass
class _World:
    scheduler: Scheduler = field(default_factory=Scheduler)
    last_real: float = -1.0
    stats: dict[str, int] | None = None
    window: list[tuple[float, dict[str, int]]] = field(default_factory=list)
    weather: int = -1
    in_combat: bool = False
    combat_ended_at: float = -1.0
    quiet_since: float | None = None


def empty_reply() -> dict[str, Any]:
    return {K.KEY_SPEAK: False, K.KEY_SPEAKER: 0, K.KEY_KIND: "", K.KEY_EVENT: "", K.KEY_APPROACH: False,
            K.KEY_POLL_AFTER: DEFAULT_POLL, K.KEY_NOTICE: ""}


class InitiativeService:
    def __init__(self, traits: TraitBook | None = None, rng: random.Random | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.traits = traits or TraitBook()
        self.rng = rng or random.Random()
        self.clock = clock
        self._worlds: dict[str, _World] = {}
        self.pending: Pending | None = None
        self.active: Pending | None = None       # the remark whose conversation is running
        self.mood_of: Callable[[Any, int, float], float] | None = None   # (db, npc_id, game days)

    # ---- the poll ----
    def handle(self, store, request: dict[str, Any], talking: bool = False) -> dict[str, Any]:
        reply = empty_reply()
        obs = observe.parse(request)
        w = self._worlds.setdefault(obs.world_id, _World())
        recent = self._advance(w, obs, talking)
        self._expire(store)
        if self.pending is not None:
            return reply   # the game has not started the last one yet
        why = w.scheduler.suppressed(obs, talking)
        if why:
            reply[K.KEY_POLL_AFTER] = 10.0 if "conversation" in why or "combat" in why else DEFAULT_POLL
            return reply
        if not obs.near_companions():
            reply[K.KEY_POLL_AFTER] = 15.0
            return reply
        with store.transaction() as db:
            choice, reason, player = self._choose(db, w, obs, recent, talking)
            if choice is None:
                if K.debug():
                    logger.log(23, f"Living World initiative: nobody speaks ({reason})")
                return reply
            c, o = choice.candidate, choice.candidate.occasion
            recent_lines = H.own_recent_lines(db, c.npc_id, obs.game_days - 2.0)
            remark_id = H.log_remark(db, c.npc_id, c.companion.name, o.category, o.topic_key, choice.kind,
                                     obs.location, [f.replace("{player}", player) for f in o.facts], choice.score,
                                     obs.game_days)
        w.scheduler.spoke(choice, obs.real_time)
        w.quiet_since = obs.real_time
        self.pending = Pending(remark_id, c.companion.form, c.companion.mantella_id, c.npc_id, c.companion.name,
                               choice.kind, compose.brief(c.companion.name, player, o.category, o.facts, choice.kind,
                                                          c.traits, recent_lines),
                               o.category, self.clock())
        logger.log(23, f"Living World initiative: {c.companion.name} speaks up ({o.category}, {choice.kind}, "
                       f"score {choice.score:.2f}, {choice.considered} open) at {obs.place}")
        reply.update({K.KEY_SPEAK: True, K.KEY_SPEAKER: c.companion.form, K.KEY_KIND: choice.kind,
                      K.KEY_EVENT: compose.event_line(c.companion.name, player),
                      K.KEY_APPROACH: c.companion.dist > APPROACH_BEYOND,
                      K.KEY_NOTICE: f"{c.companion.name}: {o.category}" if K.debug() else ""})
        return reply

    def _advance(self, w: _World, obs: observe.Observation, talking: bool) -> Recent:
        now = obs.real_time
        if now < w.last_real:                       # the game was relaunched: start the schedule afresh
            w.__init__()
        gap = now - w.last_real if w.last_real >= 0 else 0.0
        if w.quiet_since is None or gap > POLL_GAP_QUIET or talking:
            w.quiet_since = now
        w.last_real = now
        deltas: dict[str, int] = {}
        if obs.stats:
            if w.stats is not None:
                deltas = {k: v - w.stats.get(k, v) for k, v in obs.stats.items() if v - w.stats.get(k, v) > 0}
                if any(v < w.stats.get(k, 0) for k, v in obs.stats.items()):
                    deltas = {}                     # a different save: start counting again
            w.stats = dict(obs.stats)
        if deltas:
            w.window.append((now, deltas))
        w.window = [(t, d) for t, d in w.window if now - t <= WINDOW]
        window: dict[str, int] = {}
        for _, d in w.window:
            for k, v in d.items():
                window[k] = window.get(k, 0) + v
        fighting = "in_combat" in obs.state
        if w.in_combat and not fighting:
            w.combat_ended_at = now
        w.in_combat = fighting
        weather_from = w.weather
        w.weather = obs.weather
        return Recent(deltas=deltas, window=window,
                      combat_ended_ago=(now - w.combat_ended_at) if w.combat_ended_at >= 0 else -1.0,
                      weather_from=weather_from, quiet_for=max(0.0, now - (w.quiet_since or now)))

    def _traits(self, db, actor: observe.Actor, npc_id: int | None) -> ConversationalTraits:
        bio, social = H.bio_and_traits(db, npc_id)
        return self.traits.lookup(actor.name, social, bio, who=f"{actor.base_plugin}:{actor.base_local}",
                                  keys=(f"{actor.base_plugin}|{actor.base_local}", actor.ref_key))

    def _choose(self, db, w: _World, obs: observe.Observation, recent: Recent,
                talking: bool) -> tuple[Choice | None, str, str]:
        player = H.player_id(db)
        player_name = H.player_name(db)
        companions = []
        for c in obs.near_companions():
            npc_id = H.npc_for(db, c)
            if not H.adult(db, npc_id):
                continue
            companions.append((c, npc_id, self._traits(db, c, npc_id)))
        if not companions:
            return None, "no adult companion near", player_name
        people_ids = {p.form: H.npc_for(db, p) for p in obs.people}
        shared = world_occasions(obs, recent)
        candidates: list[Candidate] = []
        for c, npc_id, traits in companions:
            mine: dict[str, Occasion] = {o.topic_key: o for o in shared if c.form in o.perceivers}
            for o in personal_occasions(db, c, npc_id, player, obs, traits, people_ids):
                mine[o.topic_key] = o            # a personal version replaces the shared one
            lift = 0.0
            if self.mood_of is not None and npc_id is not None:
                try:
                    lift = max(-0.2, min(0.2, float(self.mood_of(db, npc_id, obs.game_days))))
                except Exception:
                    lift = 0.0
            for o in mine.values():
                since = obs.game_days - o.topic_days
                if H.topic_used(db, o.topic_key, since, npc_id if o.private else None):
                    continue
                candidates.append(Candidate(c, npc_id, traits, o, lift))
        if not candidates:
            return None, "no occasion", player_name
        choice, reason = w.scheduler.decide(obs, candidates, self.rng, talking)
        return choice, reason, player_name

    def _expire(self, store) -> None:
        p = self.pending
        if p is None or p.started or self.clock() - p.chosen_at <= PENDING_FOR:
            return
        self.pending = None
        try:
            with store.transaction() as db:
                gt = db.execute("SELECT game_time FROM initiative_remark WHERE remark_id = ?", (p.remark_id,)).fetchone()
                H.change(db, p.remark_id, "dropped", float(gt[0]) if gt else 0.0)
        except Exception:
            logger.exception("Living World initiative: could not mark a remark dropped")

    # ---- the conversation the remark started ----
    def claim(self, characters: list[Any]) -> Pending | None:
        """At conversation start: the pending remark, if this is the one-on-one talk the game started for it."""
        p = self.pending
        if p is None or self.clock() - p.chosen_at > PENDING_FOR:
            return None
        npcs = [c for c in characters if not getattr(c, "is_player_character", False)]
        has_player = any(getattr(c, "is_player_character", False) for c in characters)
        if not has_player or len(npcs) != 1 or str(getattr(npcs[0], "ref_id", "")).lower().lstrip("0") \
                != p.mantella_id.lower().lstrip("0"):
            return None
        self.pending = None
        p.started = True
        self.active = p
        return p

    def finish(self) -> Pending | None:
        p, self.active = self.active, None
        return p
