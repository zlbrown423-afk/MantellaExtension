"""The brief a companion gets when they speak up, and the stand-in line that opens the conversation.

The brief goes into that companion's own prompt only (never another person's). It lists the facts the occasion
rests on, says plainly that the player has said nothing, gives the manner (from their conversational traits) and
the length, and lists the companion's own recent lines so they do not repeat themselves. The stand-in line carries
no speaker: nobody said it aloud, and it is never credited to the player (``UserMessage.speaker_id`` stays None).
"""
from __future__ import annotations

from livingworld.initiative.traits import ConversationalTraits

WHY = {
    "arrival": "you have just arrived somewhere",
    "departure": "you have just left a place",
    "weather": "the weather has turned",
    "looting": "{player} keeps stopping to pick through every container",
    "theft_seen": "you saw {player} steal",
    "crime_seen": "you saw {player} commit a crime",
    "crime_heard": "you heard a fight nearby but could not see it",
    "lockpick": "you watched {player} pick a lock",
    "after_fight": "a fight has just ended",
    "quest_done": "{player} has just finished a job",
    "dungeon_cleared": "you have just cleared a place together",
    "discovery": "you have come upon somewhere new",
    "known_face": "you have spotted someone you know",
    "recall_words": "something {player} said earlier has stayed with you",
    "own_memory": "something has been on your mind",
    "grievance": "something {player} did bothers you",
    "objection": "a disagreement with {player} was never settled",
    "silence": "you have been travelling in silence a while and have something to say",
}

KIND = {
    "remark": ("Make a remark, an observation, an opinion, a joke or a complaint, that does not need an answer. "
               "Do not end with a question."),
    "question": "Ask {player} a question about it, the kind that invites a real answer.",
}

STAND_IN = "({name} speaks up on their own. {player} has not said anything to {name}.)"
EVENT = "{name} speaks up to {player}."


def brief(name: str, player: str, category: str, facts: list[str], kind: str, traits: ConversationalTraits,
          recent_lines: list[str] | None = None) -> str:
    """The prompt block for the companion who speaks up."""
    sub = lambda s: s.replace("{player}", player)   # noqa: E731
    lines = [f"# {name} speaks up",
             f"{name} decides to say something to {player} without being spoken to, because "
             f"{sub(WHY.get(category, 'something has come up'))}. {player} has not said anything to {name}.",
             f"What {name} actually knows about it (the game recorded it; treat nothing else as fact):"]
    lines += [f"- {sub(f)}" for f in facts]
    if category == "silence":
        lines.append(f"Talk about something from {name}'s own life, views or plans, or about {player}, or about "
                     f"the surroundings listed above. Mention nothing else about the surroundings.")
    manner = traits.style_words()
    lines.append(f"How: {sub(KIND.get(kind, KIND['remark']))} Keep it to {traits.sentences()}, in {name}'s own voice"
                 + (f" ({'; '.join(manner)})." if manner else "."))
    lines.append(f"Speak as {name} only. Do not describe things, people or events not listed here or in what "
                 f"{name} knows; do not claim {player} said or did anything the record does not show; do not answer "
                 f"for {player}.")
    if category in ("recall_words",):
        lines.append(f"Those words are {player}'s. Do not credit them to anyone else.")
    if recent_lines:
        lines.append(f"{name} said these lately; do not repeat them or say the same thing again:")
        lines += [f"- \"{t[:160]}\"" for t in recent_lines[:5]]
    return "\n".join(lines)


def stand_in(name: str, player: str) -> str:
    return STAND_IN.format(name=name, player=player)


def event_line(name: str, player: str) -> str:
    return EVENT.format(name=name, player=player)
