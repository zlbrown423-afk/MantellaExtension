"""The letter as the player reads it: templates by category, shaped by the sender's voice and the relationship stage.

A letter only ever says what the sender would put on paper: the public subject, the request, where to come. The
sender's private reason (``Occasion.private_note``) stays out of it; it reaches the sender's own prompt when the player
comes. No AI call: the live conversation model voices the meeting itself.
"""
from __future__ import annotations

from livingworld.courier import model as M

HEADERS = {1: "", 2: "Important. ", 3: "URGENT. ", 4: "CRITICAL, by fast rider. "}


def _opening(voice: str, player: str, stage: str) -> str:
    if voice == "royal":
        return f"{player}," if M.STAGE_RANK[stage] >= 2 else f"To {player},"
    if voice == "military":
        return f"{player}."
    if voice == "courtly":
        return f"To {player}, with respect,"
    if voice == "warm":
        return f"Dear {player},"
    return f"{player},"


def _closing(voice: str, name: str, stage: str) -> str:
    if voice == "royal":
        return f"{name}"
    if voice == "military":
        return f"- {name}"
    if voice == "courtly":
        return f"Your servant in this, {name}"
    if voice == "warm":
        return f"Your friend, {name}"
    return f"- {name}"


def body(cat: str, kind: str, subject: str, place: str | None, stage: str, prof: M.Profile, player: str,
         letter_text: str | None = None) -> str:
    rank = M.STAGE_RANK[stage]
    where = place or "me"
    come = f"Come to {where} when you can." if place else "Come and find me when you can."
    if cat == "counsel":
        if kind == "advice_challenge":
            core = (f"I have not forgotten the counsel you gave me on {subject}. Events have moved since, and I am not "
                    f"persuaded. {come} Make your case again.")
        elif kind == "advice_revisit":
            core = f"Events have touched {subject}. I want to know whether you still hold to what you told me. {come}"
        else:
            lead = "You have given me straight counsel before; I want it again. " if rank >= 2 else ""
            core = f"{lead}There is a matter, {subject}, on which I would hear your judgement before I give my answer. {come}"
            if prof.counsel_style == "private":
                core += " Speak of this to no one."
    elif cat == "private_meeting":
        core = (f"There are things about {subject} I will not put before my court. {come} Come alone if you can, "
                f"and keep this letter to yourself.")
    elif cat == "political":
        core = (f"You will hear of it soon enough, so you may as well have it from me: there is news concerning {subject}."
                + (" I would value your thoughts, when next we meet." if rank >= 1 else ""))
    elif cat == "royal_summons":
        core = f"You are summoned to {where} on the matter of {subject}. Do not keep the court waiting."
    elif cat == "military_dispatch":
        core = f"Dispatch concerning {subject}. You should know how matters stand." + (
            f" Report to {place} if you can be spared." if place else "")
    elif cat == "diplomatic_invitation":
        core = f"You are invited to {subject}. Send your answer back with the courier."
    elif cat == "warning":
        core = letter_text or f"A warning, concerning {subject}. Take care, and trust the roads less than usual."
    elif cat == "emergency":
        core = f"{subject[0].upper() + subject[1:]}. Come at once{(' to ' + place) if place else ''}. There is no time to waste."
    else:   # personal
        if kind == "commitment":
            core = f"I have heard nothing about {subject} since we last spoke. Where do things stand? {come}"
        else:
            core = f"It has been too long since we talked. Nothing is wrong; I would simply like to see you. {come}"
    return f"{_opening(prof.voice, player, stage)}\n\n{core}\n\n{_closing(prof.voice, prof.name, stage)}"


def header(urgency: int, cat: str, sender: str) -> str:
    kind = {"royal_summons": "A royal summons", "military_dispatch": "A military dispatch",
            "diplomatic_invitation": "An invitation", "counsel": "A letter", "private_meeting": "A private letter",
            "warning": "A warning", "emergency": "An emergency message", "political": "A letter",
            "personal": "A letter"}[cat]
    return f"{HEADERS[urgency]}{kind} from {sender}."


def shown(db, row) -> str:
    """One message box: the header, then the letter."""
    return f"{header(row['urgency'], row['category'], M.name_of(db, row['sender_id']))}\n\n{row['body']}"
