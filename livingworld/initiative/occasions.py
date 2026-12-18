"""Reasons for a companion to speak up, each resting on facts the game measured or the companion's own records.

An occasion says what happened (``facts``, written to the speaker, with ``{player}`` for the player's name), who
could have perceived it (``perceivers``: companion forms; a companion outside that set never gets it), how much it
matters (``interest``), and a ``topic_key`` so the same thing is never raised twice. Occasions from records
(``recall_words``, ``own_memory``, ``grievance``, ``objection``, ``known_face``) are private to the one companion
they belong to.

Sensory rules (what the game can measure):
* being there: the companion is within ``observe.NEAR`` metres of the player (arrivals, weather, fights, quests);
* seeing the player do something: the companion has line of sight to the player and is within ``SEE`` metres
  at the poll right after the game's counter moved (theft, pickpocketing, assault, murder, lockpicking);
* seeing someone: the game reports the companion's line of sight to that person, within ``SEE_PERSON`` metres.
* hearing without seeing: a crime the companion could not see but was close enough to hear (the shared sense gate,
  ``perception/senses.py``, loud sound) gives ``crime_heard``: what they heard, never who did it.
Seeing goes through the same gate as every other Living World witness (off with ``MANTELLA_LW_SENSES=0``).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from livingworld.initiative.observe import NEAR, Actor, Observation
from livingworld.initiative.traits import ConversationalTraits

SEE = 15.0
SEE_PERSON = 15.0

# category -> (real seconds before the same category may come up again, game days a topic key stays used,
#              base interest, chance it is put as a question)
CATEGORIES: dict[str, tuple[float, float, float, float]] = {
    "arrival":         (120.0, 1.0, 0.70, 0.20),
    "departure":       (300.0, 0.5, 0.40, 0.10),
    "weather":         (600.0, 0.25, 0.35, 0.10),
    "looting":         (600.0, 0.08, 0.55, 0.25),
    "theft_seen":      (300.0, 0.02, 0.90, 0.20),
    "crime_seen":      (300.0, 0.02, 0.95, 0.30),
    "crime_heard":     (300.0, 0.02, 0.60, 0.50),
    "lockpick":        (900.0, 0.05, 0.35, 0.05),
    "after_fight":     (300.0, 0.02, 0.60, 0.25),
    "quest_done":      (120.0, 0.02, 0.65, 0.30),
    "dungeon_cleared": (120.0, 0.02, 0.70, 0.30),
    "discovery":       (300.0, 0.02, 0.50, 0.30),
    "known_face":      (600.0, 1.0, 0.55, 0.15),
    "recall_words":    (1200.0, 999.0, 0.45, 0.60),
    "own_memory":      (1200.0, 999.0, 0.50, 0.45),
    "grievance":       (1800.0, 999.0, 0.60, 0.35),
    "objection":       (1800.0, 1.0, 0.55, 0.40),
    "silence":         (600.0, 0.1, 0.30, 0.55),
}
# categories that answer to the player's own conduct: the speaker's willingness to challenge matters most
CONDUCT = {"looting", "theft_seen", "crime_seen", "grievance", "objection"}


@dataclass
class Occasion:
    category: str
    topic_key: str
    facts: list[str]
    interest: float
    perceivers: frozenset[int]          # companion forms who could perceive it
    private: bool = False               # from one companion's own records (topic used per speaker)
    question_bias: float = 0.0          # added to the category's question chance
    extra: dict = field(default_factory=dict)

    @property
    def cooldown(self) -> float:
        return CATEGORIES[self.category][0]

    @property
    def topic_days(self) -> float:
        return CATEGORIES[self.category][1]

    @property
    def question_chance(self) -> float:
        return max(0.0, min(0.95, CATEGORIES[self.category][3] + self.question_bias))


def affinity(traits: ConversationalTraits, category: str) -> float:
    """How much this kind of occasion draws this person to speak (about 0.5..1.6)."""
    t = traits
    table = {
        "looting": 0.6 + 0.6 * t.sarcasm + 0.3 * t.challenge,
        "theft_seen": 0.6 + 0.5 * t.challenge + 0.3 * t.opinionated,
        "crime_seen": 0.6 + 0.5 * t.challenge + 0.3 * t.opinionated,
        "crime_heard": 0.5 + 0.5 * t.curiosity + 0.3 * t.awareness,
        "lockpick": 0.5 + 0.4 * t.sarcasm + 0.3 * t.awareness,
        "arrival": 0.6 + 0.5 * t.curiosity + 0.3 * t.awareness,
        "departure": 0.5 + 0.3 * t.opinionated + 0.3 * t.awareness,
        "discovery": 0.6 + 0.6 * t.curiosity,
        "dungeon_cleared": 0.6 + 0.4 * t.curiosity + 0.3 * t.opinionated,
        "weather": 0.5 + 0.4 * t.sarcasm + 0.3 * t.awareness,
        "known_face": 0.6 + 0.4 * t.opinionated + 0.3 * t.awareness,
        "recall_words": 0.6 + 0.3 * t.curiosity + 0.3 * (1 - t.silence_tolerance),
        "own_memory": 0.6 + 0.3 * t.opinionated + 0.3 * (1 - t.silence_tolerance),
        "grievance": 0.5 + 0.7 * t.challenge + 0.3 * t.opinionated,
        "objection": 0.5 + 0.7 * t.challenge + 0.3 * t.opinionated,
        "after_fight": 0.7 + 0.3 * t.opinionated + 0.2 * t.sarcasm,
        "quest_done": 0.7 + 0.3 * t.opinionated + 0.2 * t.curiosity,
        "silence": 0.4 + 0.8 * (1 - t.silence_tolerance),
    }
    return table.get(category, 1.0)


@dataclass
class Recent:
    """What changed lately, from the game's own counters (service.py keeps the window)."""
    deltas: dict[str, int] = field(default_factory=dict)          # since the previous poll
    window: dict[str, int] = field(default_factory=dict)          # over the last few minutes
    combat_ended_ago: float = -1.0                                 # real seconds, -1 = no fight lately
    weather_from: int = -1                                         # the weather class before this poll
    quiet_for: float = 0.0                                         # real seconds without talk or remark


def _forms(actors: Iterable[Actor]) -> frozenset[int]:
    return frozenset(a.form for a in actors)


def _near(obs: Observation) -> list[Actor]:
    return [c for c in obs.near_companions() if c.dist <= NEAR]


def _seeing(obs: Observation) -> list[Actor]:
    from livingworld.perception import senses
    if senses.enabled():
        return [c for c in obs.near_companions() if c.dist <= SEE
                and senses.sight(senses.Senses(c.dist, c.los), instant=False).level != "none"]
    return [c for c in obs.near_companions() if c.los and c.dist <= SEE]


def _hearing_only(obs: Observation, seeing: list[Actor]) -> list[Actor]:
    """Companions who could not see the player but were close enough to hear a fight (shared sense gate)."""
    from livingworld.perception import senses
    if not senses.enabled():
        return []
    seen = {c.form for c in seeing}
    return [c for c in obs.near_companions() if c.form not in seen
            and senses.hearing(senses.Senses(c.dist, c.los), loud=True).level != "none"]


def _n(word: str, n: int) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def world_occasions(obs: Observation, recent: Recent) -> list[Occasion]:
    """Occasions from what the game measured at this poll (shared between the companions who perceived them)."""
    out: list[Occasion] = []
    near = _near(obs)
    seeing = _seeing(obs)
    d, w = recent.deltas, recent.window
    place = obs.place
    # arriving somewhere, a few seconds after the change (not during the load or the doorway)
    if obs.location and obs.location_prev != obs.location and 6.0 <= obs.location_ago <= 150.0 and near:
        verb = "come into" if obs.interior else "arrived in"
        facts = [f"You and {{player}} have just {verb} {obs.location}."]
        if obs.location_prev:
            facts.append(f"You came from {obs.location_prev}.")
        out.append(Occasion("arrival", f"arrive:{obs.location.lower()}", facts, CATEGORIES["arrival"][2],
                            _forms(near), extra={"place": obs.location}))
    elif not obs.location and obs.location_prev and 6.0 <= obs.location_ago <= 150.0 and near:
        out.append(Occasion("departure", f"leave:{obs.location_prev.lower()}",
                            [f"You and {{player}} have just left {obs.location_prev} behind and are out in the open."],
                            CATEGORIES["departure"][2], _forms(near), extra={"place": obs.location_prev}))
    # weather turning (outdoors only)
    if not obs.interior and obs.weather in (2, 3) and recent.weather_from in (0, 1) and near:
        word = "rain" if obs.weather == 2 else "snow"
        out.append(Occasion("weather", f"weather:{word}:{place.lower()}", [f"It has just started to {word}."],
                            CATEGORIES["weather"][2], _forms(near)))
    elif not obs.interior and obs.weather in (0, 1) and recent.weather_from in (2, 3) and near:
        word = "rain" if recent.weather_from == 2 else "snow"
        out.append(Occasion("weather", f"weather:clear:{place.lower()}", [f"The {word} has just stopped."],
                            CATEGORIES["weather"][2] * 0.7, _forms(near)))
    # the player's conduct, seen with the companion's own eyes
    stolen, pockets = d.get("Items Stolen", 0), d.get("Pockets Picked", 0)
    if (stolen or pockets) and seeing:
        what = "pick someone's pocket" if pockets else f"take {'something' if stolen == 1 else 'several things'} that was not theirs"
        facts = [f"You just saw {{player}} {what} (the game counted it as theft)."]
        if obs.watchers:
            facts.append(f"{_n('other person', obs.watchers)} close by had a clear view of {{player}} at that moment.")
        else:
            facts.append("You did not see anyone else watching.")
        out.append(Occasion("theft_seen", f"theft:{int(obs.game_days * 96)}", facts,
                            CATEGORIES["theft_seen"][2] + (0.05 if obs.watchers else 0.0), _forms(seeing),
                            extra={"watchers": obs.watchers}))
    murders, assaults = d.get("Murders", 0), d.get("Assaults", 0)
    if (murders or assaults) and seeing:
        what = "kill someone who had not threatened them (the game counted it as murder)" if murders \
            else "attack someone without cause (the game counted it as assault)"
        out.append(Occasion("crime_seen", f"crime:{int(obs.game_days * 96)}",
                            [f"You just saw {{player}} {what}."], CATEGORIES["crime_seen"][2], _forms(seeing)))
    heard_only = _hearing_only(obs, seeing) if (murders or assaults) else []
    if heard_only:
        out.append(Occasion("crime_heard", f"crime_heard:{int(obs.game_days * 96)}",
                            ["You just heard the sounds of a fight close by, where {player} was, but you could not see "
                             "it: you do not know who struck whom or why. Say only what you heard."],
                            CATEGORIES["crime_heard"][2], _forms(heard_only)))
    if d.get("Locks Picked", 0) and seeing:
        out.append(Occasion("lockpick", f"lock:{place.lower()}:{int(obs.game_days * 24)}",
                            ["You just watched {player} pick a lock."], CATEGORIES["lockpick"][2], _forms(seeing)))
    chests = w.get("Chests Looted", 0)
    if chests >= 4 and near:
        out.append(Occasion("looting", f"loot:{place.lower()}:{int(obs.game_days * 24)}",
                            [f"{{player}} has gone through {chests} chests and containers in the last few minutes"
                             f" while you stood by."],
                            min(0.85, CATEGORIES["looting"][2] + 0.04 * (chests - 4)), _forms(near),
                            extra={"chests": chests}))
    # after a fight: a few seconds after it ended, with what the counters say fell
    kills = {k: w.get(k, 0) for k in ("People Killed", "Animals Killed", "Creatures Killed", "Undead Killed",
                                       "Daedra Killed")}
    if 5.0 <= recent.combat_ended_ago <= 60.0 and near:
        fell = [f"{v} {k.split()[0].lower()}" for k, v in kills.items() if v]
        facts = ["A fight has just ended and you and {player} came through it."]
        if fell:
            facts.append("By the game's count it left dead: " + ", ".join(fell) + ".")
        out.append(Occasion("after_fight", f"fight:{int(obs.game_days * 288)}", facts, CATEGORIES["after_fight"][2],
                            _forms(near)))
    if d.get("Quests Completed", 0) and near:
        out.append(Occasion("quest_done", f"quest:{int(obs.game_days * 288)}",
                            ["{player} has just finished a piece of work they took on (the game marked a quest"
                             " complete). You do not know its name unless you heard it in conversation."],
                            CATEGORIES["quest_done"][2], _forms(near)))
    if d.get("Dungeons Cleared", 0) and near:
        out.append(Occasion("dungeon_cleared", f"cleared:{place.lower()}",
                            [f"You and {{player}} have just cleared {place if obs.location else 'this place'}"
                             f" (the game marked it cleared)."], CATEGORIES["dungeon_cleared"][2], _forms(near)))
    if d.get("Locations Discovered", 0) and near:
        out.append(Occasion("discovery", f"found:{place.lower()}",
                            [f"You and {{player}} have just come upon a place new to {{player}}"
                             f"{': ' + obs.location if obs.location else ''}."],
                            CATEGORIES["discovery"][2], _forms(near)))
    if recent.quiet_for > 0:
        facts = [f"You are with {{player}} in {place}."]
        if obs.weather_word() and not obs.interior:
            facts.append(f"The weather is {obs.weather_word()}.")
        facts.append(f"It is {time_words(obs.hour())}.")
        facts.append("Nobody has said anything for a while.")
        out.append(Occasion("silence", f"silence:{int(obs.game_days * 10)}", facts, CATEGORIES["silence"][2],
                            _forms(near), extra={"quiet_for": recent.quiet_for}))
    return out


def time_words(hour: float) -> str:
    if hour < 5:
        return "the dead of night"
    if hour < 8:
        return "early morning"
    if hour < 12:
        return "morning"
    if hour < 14:
        return "midday"
    if hour < 18:
        return "afternoon"
    if hour < 21:
        return "evening"
    return "night"


def days_words(days: float) -> str:
    if days < 0.1:
        return "a little while ago"
    if days < 0.75:
        return "earlier today"
    if days < 1.5:
        return "yesterday"
    return f"about {int(round(days))} days ago"


def personal_occasions(db, companion: Actor, npc_id: int | None, player: int | None, obs: Observation,
                       traits: ConversationalTraits, people_ids: dict[int, int | None]) -> list[Occasion]:
    """Occasions from one companion's own records and senses: the arrival made personal, a face they know, words
    the player said in their hearing, their own memories, a grievance, an objection nobody settled."""
    from livingworld.initiative import history as H
    out: list[Occasion] = []
    me = frozenset({companion.form})
    now = obs.game_days
    # a person this companion can see and knows (relationship or a memory of their own)
    for p in obs.people:
        if companion.form not in p.seen_by or p.dist > SEE_PERSON or p.dead:
            continue
        other = people_ids.get(p.form)
        if other is None or not H.adult(db, other):
            continue
        known = H.acquaintance(db, npc_id, other)
        if known is None:
            continue
        facts = [f"You can see {p.name} nearby, about {int(round(p.dist))} metres from {{player}}."]
        facts.append(f"You know {p.name}: to you they are a {known.status.replace('_', ' ')}"
                     f"{' you like' if known.affinity >= 0.3 else ' you dislike' if known.affinity <= -0.3 else ''}"
                     f"{' and do not trust' if known.trust <= -0.3 else ''}.")
        if known.memory:
            facts.append(f"What you remember about them: {known.memory}")
        if p.hostile:
            facts.append(f"{p.name} is hostile to {{player}}.")
        out.append(Occasion("known_face", f"face:{other}", facts,
                            CATEGORIES["known_face"][2] + 0.25 * max(abs(known.affinity), abs(known.trust)), me,
                            private=True, extra={"person": p.name}))
    if player is None:
        return out
    # words the player said in this companion's hearing, a while ago
    for line in H.player_words(db, npc_id, player, now)[:6]:
        if H.topic_used(db, f"utt:{line.utt_id}", 0.0):
            continue
        heard = "to you" if line.to_them else "while you were there"
        where = f" in {line.location}" if line.location else ""
        out.append(Occasion("recall_words", f"utt:{line.utt_id}",
                            [f"{days_words(now - line.game_time).capitalize()}{where}, {{player}} said this {heard}:"
                             f" \"{line.text}\"", "These are {player}'s own words (the record says {player} said them)."],
                            CATEGORIES["recall_words"][2] + (0.1 if line.to_them else 0.0), me, private=True,
                            extra={"utt_id": line.utt_id}))
        break
    for mem in H.own_memories(db, npc_id, player, now)[:3]:
        if H.topic_used(db, f"mem:{mem.mem_id}", 0.0, npc_id):
            continue
        out.append(Occasion("own_memory", f"mem:{mem.mem_id}",
                            [f"Something you keep thinking about ({days_words(now - mem.occurred_gt)}): {mem.content}"],
                            CATEGORIES["own_memory"][2] + 0.3 * (mem.importance - 0.5), me, private=True,
                            extra={"valence": mem.valence}))
        break
    hurt = H.grievance(db, npc_id, player, now)
    if hurt and not H.topic_used(db, f"grievance:{hurt[0]}", 0.0, npc_id):
        out.append(Occasion("grievance", f"grievance:{hurt[0]}",
                            [f"Something {{player}} did lately sits badly with you. Your own memory of it: {hurt[1]}"],
                            CATEGORIES["grievance"][2], me, private=True))
    for commit_id, mission, text in H.open_objections(db, npc_id, player)[:1]:
        out.append(Occasion("objection", f"objection:{commit_id}",
                            [f"You objected to the plan \"{mission}\" with {{player}} and it was never settled."
                             f" What you said then: \"{text}\""], CATEGORIES["objection"][2], me, private=True))
    # an arrival somewhere this companion calls home, or has been before with the player
    if obs.location and obs.location_prev != obs.location and 6.0 <= obs.location_ago <= 150.0 \
            and companion.dist <= NEAR:
        facts = []
        if traits.calls_home(obs.location) or (H.home_of(db, npc_id) or "").lower() == obs.location.lower():
            facts.append(f"{obs.location} is a place you know well and call home.")
        last = H.last_visit_gt(db, npc_id, obs.location, now - 0.05)
        if last is not None:
            facts.append(f"You were last here {days_words(now - last)}.")
        if facts:
            out.append(Occasion("arrival", f"arrive:{obs.location.lower()}",
                                [f"You and {{player}} have just {'come into' if obs.interior else 'arrived in'}"
                                 f" {obs.location}."] + facts,
                                CATEGORIES["arrival"][2] + (0.15 if traits.calls_home(obs.location) else 0.05), me,
                                private=False, extra={"place": obs.location, "personal": True}))
    return out
