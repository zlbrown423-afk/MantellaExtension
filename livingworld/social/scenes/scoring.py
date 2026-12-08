"""Who wants to speak next in a social scene: numbers only, no AI call.

Each member gets a score from their own traits, mood and relationship to the last speaker, whether they were
just addressed by name, whether the subject touches their own memories, how much they have already said, and how
engaged they still are. A small seeded draw is added so the same people do not fall into a fixed rotation, and the
same scene state always gives the same choice (tests, and a reload replaying the same moment).

Nobody above ``THRESHOLD`` means nobody speaks this tick: silence is a real outcome, not a failure.
"""
from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass, field

THRESHOLD = 0.3
ADDRESSED_BONUS = 0.5
SPOKE_LAST_PENALTY = 0.6
DISENGAGED = 0.12          # below this engagement a member no longer takes the floor


@dataclass
class Member:
    npc_id: int
    name: str
    traits: dict[str, float] = field(default_factory=dict)
    mood: float | None = None            # 0..10 (5 calm), None when unknown
    engagement: float = 0.6               # 0..1
    lines: int = 0                        # lines spoken in this scene
    addressed: bool = False               # named in the last line
    spoke_last: bool = False
    toward_last: dict[str, float] | None = None   # this member's OWN relationship row toward the last speaker
    topic_hits: int = 0                   # own memories/knowledge touching the current subject
    present: bool = True


@dataclass
class Choice:
    speaker: Member | None
    scores: dict[str, float]
    reasons: dict[str, dict[str, float]]


def _t(traits: dict[str, float], name: str) -> float:
    try:
        return float(traits.get(name, 0.5))
    except (TypeError, ValueError):
        return 0.5


def initiative(traits: dict[str, float]) -> float:
    """How readily this person speaks up in company, about -0.3..0.3 (0 = average)."""
    return (0.3 * (_t(traits, "bold") - 0.5) + 0.2 * (_t(traits, "gossipy") - 0.5) + 0.15 * (_t(traits, "warmth") - 0.5)
            - 0.25 * (_t(traits, "reserve") - 0.5) - 0.15 * (_t(traits, "anxiety") - 0.5)) * 2


def seed_for(*parts) -> random.Random:
    digest = hashlib.sha256("|".join(str(p) for p in parts).encode()).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


def score(m: Member, total_lines: int, rng: random.Random, fair_share: float = 0.5) -> tuple[float, dict[str, float]]:
    parts: dict[str, float] = {"base": 0.4, "initiative": initiative(m.traits)}
    if m.mood is not None:
        parts["mood"] = (float(m.mood) - 5.0) / 50.0
    if m.toward_last:
        affinity = float(m.toward_last.get("affinity") or 0.0)
        respect = float(m.toward_last.get("respect") or 0.0)
        # strong feelings either way make a reply more likely; a temper makes disagreement come out
        parts["relationship"] = 0.12 * abs(affinity) + 0.05 * affinity + 0.05 * respect
        if affinity < -0.2:
            parts["relationship"] += 0.1 * (_t(m.traits, "temper") - 0.5) * 2
    if m.addressed:
        parts["addressed"] = ADDRESSED_BONUS
    if m.topic_hits:
        parts["subject"] = 0.05 * min(m.topic_hits, 3)
    if m.spoke_last:
        parts["spoke_last"] = -SPOKE_LAST_PENALTY
    if total_lines:
        parts["share"] = -0.3 * (m.lines / total_lines - fair_share)   # more than their share of the talk: less eager
    parts["chance"] = rng.uniform(-0.1, 0.1)
    raw = sum(parts.values())
    engaged = max(0.0, min(1.0, m.engagement))
    value = raw * (0.4 + engaged) if engaged >= DISENGAGED else 0.0
    parts["engagement"] = engaged
    return round(value, 4), {k: round(v, 4) for k, v in parts.items()}


def choose(members: list[Member], total_lines: int, rng: random.Random) -> Choice:
    """The member with the highest score above the threshold, or nobody."""
    scores: dict[str, float] = {}
    reasons: dict[str, dict[str, float]] = {}
    best: Member | None = None
    best_score = THRESHOLD
    present = [m for m in members if m.present]
    fair = 1.0 / len(present) if present else 1.0
    for m in sorted(present, key=lambda x: x.npc_id):
        value, parts = score(m, total_lines, rng, fair)
        scores[m.name] = value
        reasons[m.name] = parts
        if value > best_score:
            best, best_score = m, value
    return Choice(best, scores, reasons)


# ---- engagement after a turn ----
FATIGUE_PER_LINE = 0.04
SPEAKER_LIFT = 0.05
ADDRESSED_LIFT = 0.1
NEW_SUBJECT_LIFT = 0.1
REPEAT_DROP = 0.1
PASS_DROP = 0.15


def after_line(engagement: dict[int, float], speaker_id: int, addressed: set[int], repeated: bool,
               new_subject: bool) -> dict[int, float]:
    out = {}
    for npc_id, value in engagement.items():
        value -= FATIGUE_PER_LINE
        if npc_id == speaker_id:
            value += SPEAKER_LIFT
        if npc_id in addressed:
            value += ADDRESSED_LIFT
        if new_subject:
            value += NEW_SUBJECT_LIFT
        if repeated:
            value -= REPEAT_DROP
        out[npc_id] = round(max(0.0, min(1.0, value)), 4)
    return out


def after_pass(value: float) -> float:
    return round(max(0.0, value - PASS_DROP), 4)


def words(text: str) -> set[str]:
    import re
    return {w for w in re.findall(r"[a-z']+", (text or "").lower()) if len(w) > 3}


def repeats(text: str, recent: list[str], overlap: float = 0.6) -> bool:
    """True when ``text`` says much the same as one of the recent lines (word overlap)."""
    mine = words(text)
    if len(mine) < 3:
        return False
    for other in recent:
        theirs = words(other)
        if theirs and len(mine & theirs) / len(mine | theirs) >= overlap:
            return True
    return False
