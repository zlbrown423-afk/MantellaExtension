"""The scene speaker's prompt: their own one-on-one identity and memories, plus a note on the scene as THEY see it.

The system prompt is built from the speaker's focused context (``Context.focused_on``), so it carries only their
bio and their own recalled rows. The note adds who else is here and how this speaker regards each of them, read
from the speaker's OWN relationship rows. Nothing about how the others feel, or what they remember, is put here.
"""
from __future__ import annotations

SCENE_PROMPT = """# Overview
You are {name}, a {gender} {race}, in Skyrim. {equipment}

# Background
{bio}

# History
{conversation_summary}

# Current Scene
You are now in {location}. The time is {time} {time_group} on Day {current_day}. {weather}

# Rules
{actions}
Output ONLY spoken dialogue. No narration, no descriptions, no thoughts.
Do not use quotation marks.
Stay in character.

Respond as {name} now in {language}."""

NOTE = """

# Talking among yourselves
{player} has stepped back and left you to talk with {others}. Speak only as {name}, to the people here (not to {player}), in one to three sentences.
Lines spoken by others are shown as "Name: what they said". Never write lines for anyone else.
{views}
Say what {name} would really say: bring up something {name} cares about, answer, ask a question, disagree when {name} disagrees, or admit {name} has nothing to add. Do not repeat what was already said, and do not just agree politely. Keep private things private unless {name} would share them here.
You may open your reply with one tag, which is never spoken:
<scene pass> when {name} has nothing worth saying right now (write nothing after it),
<scene topic WORDS> when {name} brings up a new subject (WORDS: the subject in a few words),
<scene leave REASON> when {name} wants to end their part and walk away (REASON: bored, disagreement, uncomfortable, tired or obligation); then say a short parting line."""

OPENING = "\nNobody has spoken since {player} stepped back. {name} speaks first: start with something {name} would actually bring up with these people."
SUBJECT = "\nThe subject so far: {subject}."
LOSING_INTEREST = "\n{name} is losing interest in this conversation."


def view_words(name: str, row: dict | None) -> str:
    """How the speaker regards ``name``, from the speaker's own relationship row (None = no row)."""
    if not row:
        return f"- {name}: you do not know them well."
    parts = []
    status = row.get("status")
    if status and status not in ("acquaintance", "stranger"):
        parts.append(str(status).replace("_", " "))
    affinity = float(row.get("affinity") or 0.0)
    if affinity >= 0.4:
        parts.append("you like them a lot")
    elif affinity >= 0.15:
        parts.append("you like them")
    elif affinity <= -0.4:
        parts.append("you strongly dislike them")
    elif affinity <= -0.15:
        parts.append("you dislike them")
    respect = float(row.get("respect") or 0.0)
    if respect >= 0.3:
        parts.append("you respect them")
    elif respect <= -0.3:
        parts.append("you think little of them")
    trust = float(row.get("trust") or 0.0)
    if trust <= -0.3:
        parts.append("you do not trust them")
    elif trust >= 0.4:
        parts.append("you trust them")
    familiarity = float(row.get("familiarity") or 0.0)
    if not parts:
        parts.append("you know them" if familiarity >= 0.2 else "you do not know them well")
    return f"- {name}: " + ", ".join(parts) + "."


def note(name: str, player: str, others: list[str], views: list[str], subject: str | None, opening: bool,
         engagement: float) -> str:
    text = NOTE.format(player=player or "The player", name=name, others=_join(others),
                       views=("How " + name + " sees the others:\n" + "\n".join(views)) if views else "")
    if subject:
        text += SUBJECT.format(subject=subject)
    if opening:
        text += OPENING.format(player=player or "the player", name=name)
    if engagement < 0.3:
        text += LOSING_INTEREST.format(name=name)
    return text


def _join(names: list[str]) -> str:
    if not names:
        return "the others"
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + " and " + names[-1]
