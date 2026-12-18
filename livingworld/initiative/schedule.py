"""When a companion speaks up, who it is, and how often: cooldowns, suppression and turn-taking.

* Nobody speaks while the game says the moment is wrong: in combat, in a menu, swimming, sneaking, during a scene
  or other quiet state, in the first seconds after a load or a doorway, or while a conversation is running.
  A drawn weapon allows only the remark after a fight.
* A global gap keeps remarks apart (``MANTELLA_LW_INITIATIVE_GAP``, default 90 s). Each companion has a gap of
  their own, longer for the reserved (initiative), and each category has its own cooldown (``occasions``).
  Something striking (interest >= 0.85) halves the companion's and the category's waits, never the global floor.
* Among several companions the most relevant one speaks: the score weighs the occasion's interest, how much this
  kind of occasion draws that person (``occasions.affinity``), their initiative and awareness, and a turn-taking
  penalty for whoever spoke last. One remark per poll at most.
* Silence: a companion only breaks a quiet spell once it has lasted longer than they tolerate
  (``silence_tolerance``: about 5 minutes for the restless, 25 for the content).
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field

from livingworld.initiative import global_gap, rate
from livingworld.initiative.observe import Actor, Observation
from livingworld.initiative.occasions import CONDUCT, Occasion, affinity
from livingworld.initiative.traits import ConversationalTraits

BLOCKING = {"in_combat", "menu", "swimming", "sneaking", "quiet"}
SETTLE_AFTER_LOAD = 20.0
SETTLE_AFTER_DOOR = 5.0
STRIKING = 0.85


def silence_threshold(traits: ConversationalTraits, speed: float) -> float:
    """Real seconds of quiet before this person breaks it."""
    return (300.0 + 1200.0 * traits.silence_tolerance) / max(0.1, speed)


def personal_gap(traits: ConversationalTraits, speed: float) -> float:
    return global_gap() * (2.2 - 1.6 * traits.initiative) / max(0.1, speed)


@dataclass
class Candidate:
    companion: Actor
    npc_id: int | None
    traits: ConversationalTraits
    occasion: Occasion
    mood_lift: float = 0.0     # -0.2..+0.2 from the companion's carried mood (angry: more conduct remarks)


@dataclass
class Choice:
    candidate: Candidate
    kind: str                  # remark | question
    score: float
    considered: int


@dataclass
class Scheduler:
    last_any: float = -1e9
    last_by: dict[int, float] = field(default_factory=dict)          # companion form -> real time
    last_category: dict[str, float] = field(default_factory=dict)
    last_speaker: int | None = None

    def reset(self) -> None:
        self.last_any = -1e9
        self.last_by.clear()
        self.last_category.clear()
        self.last_speaker = None

    def suppressed(self, obs: Observation, talking: bool) -> str | None:
        """Why nobody may speak right now, or None."""
        if talking:
            return "a conversation is running"
        blocked = obs.state & BLOCKING
        if blocked:
            return "state: " + ",".join(sorted(blocked))
        if obs.loaded_ago < SETTLE_AFTER_LOAD:
            return "just loaded"
        if 0.0 <= obs.location_ago < SETTLE_AFTER_DOOR:
            return "moving between places"
        return None

    def score(self, c: Candidate, others: int) -> float:
        t, o = c.traits, c.occasion
        s = o.interest * affinity(t, o.category) * (0.3 + 0.7 * t.initiative)
        if o.category not in ("recall_words", "own_memory", "grievance", "objection"):
            s *= 0.7 + 0.3 * t.awareness
        if o.category in CONDUCT:
            s *= 1.0 + c.mood_lift
        if others > 1 and self.last_speaker == c.companion.form:
            s *= 0.7
        return s

    def decide(self, obs: Observation, candidates: list[Candidate], rng: random.Random,
               talking: bool = False) -> tuple[Choice | None, str]:
        """The remark to make now, if any, with a reason for the log."""
        why = self.suppressed(obs, talking)
        if why:
            return None, why
        speed = rate()
        if speed <= 0:
            return None, "rate is 0"
        now = obs.real_time
        open_: list[tuple[float, Candidate]] = []
        speakers = {c.companion.form for c in candidates}
        for c in candidates:
            o = c.occasion
            if "weapon_drawn" in obs.state and o.category != "after_fight":
                continue
            striking = o.interest >= STRIKING
            if now - self.last_any < (max(30.0, global_gap() * 0.5) if striking else global_gap()) / speed:
                continue
            gap = personal_gap(c.traits, speed) * (0.5 if striking else 1.0)
            if now - self.last_by.get(c.companion.form, -1e9) < gap:
                continue
            if now - self.last_category.get(o.category, -1e9) < o.cooldown * (0.5 if striking else 1.0) / speed:
                continue
            if o.category == "silence" and o.extra.get("quiet_for", 0.0) < silence_threshold(c.traits, speed):
                continue
            open_.append((self.score(c, len(speakers)), c))
        if not open_:
            return None, "nothing due"
        open_.sort(key=lambda x: (-x[0], x[1].companion.form, x[1].occasion.topic_key))
        best_score, best = open_[0]
        chance = min(0.97, best_score * speed)
        if rng.random() >= chance:
            return None, f"held back ({best.companion.name} {best.occasion.category}, chance {chance:.2f})"
        t = best.traits
        q = best.occasion.question_chance * (0.5 + t.curiosity) * (0.6 + 0.6 * t.confidence)
        kind = "question" if rng.random() < q else "remark"
        return Choice(best, kind, best_score, len(open_)), "chosen"

    def spoke(self, choice: Choice, now: float) -> None:
        self.last_any = now
        self.last_by[choice.candidate.companion.form] = now
        self.last_category[choice.candidate.occasion.category] = now
        self.last_speaker = choice.candidate.companion.form
