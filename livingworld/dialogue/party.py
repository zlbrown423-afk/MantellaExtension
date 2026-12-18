"""Party command: a companion speaks for the player.

"Lydia, take over", "Mjoll, speak for me", "Grelka, question him", "Lydia, ask Hulda about the dragon" hand the
floor to a companion; "I'll handle this", "let me talk", "that's enough, Lydia" take it back. While a companion
holds the floor, group talk lets her speak first, to the person the player was talking to, and that person
answers her (``group.GroupTurn``). She speaks as herself: her own prompt, memories and view of the
conversation, the same one-NPC-per-call path every group turn uses, so she knows only what she knows.

Nothing here is stored. The floor lasts one conversation; a new conversation or a loaded save starts with the
player speaking. Lines are stored under whoever said them, as always.

Party members are adults the game says follow the player (``mantella_lw_follower``: a teammate or in Mantella's
follow faction), or, with older game scripts that do not send the flag, active members of the player's squad.

On with the Living World unless ``MANTELLA_LW_PARTY_COMMAND=0``.
``MANTELLA_LW_PARTY_ROUNDS`` (default 2): exchanges the companion and the other person have after a command
before the player is asked to speak again; 0 waits for the player after every exchange.
``MANTELLA_LW_PARTY_INTERJECT`` (default 4): a follower may add a short remark at most once every this many
player lines while the player talks; 0 = followers speak only when someone names them.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

ENV = "MANTELLA_LW_PARTY_COMMAND"
ROUNDS_ENV = "MANTELLA_LW_PARTY_ROUNDS"
INTERJECT_ENV = "MANTELLA_LW_PARTY_INTERJECT"
_OFF = {"0", "false", "no", "off"}

FOLLOWER_KEY = "mantella_lw_follower"     # custom actor value from the game (MantellaConversation.buildActorSetting)
NEARBY_FOLLOWER_KEY = "follower"          # on each nearby actor entry (MantellaConversation.BuildNearbyActorsContext)
ADD_ACTION = "mantella_npc_addtoconversation"

DEFAULT_ROUNDS = 2
MAX_ROUNDS = 5
DEFAULT_INTERJECT = 4


def enabled() -> bool:
    return os.environ.get(ENV, "").strip().lower() not in _OFF


def _int_env(name: str, default: int, low: int, high: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        value = default
    return max(low, min(high, value))


def rounds() -> int:
    return _int_env(ROUNDS_ENV, DEFAULT_ROUNDS, 0, MAX_ROUNDS)


def interject_every() -> int:
    return _int_env(INTERJECT_ENV, DEFAULT_INTERJECT, 0, 100)


# ---- the words ---------------------------------------------------------------------------------

_LEAD_IN = r"(?:(?:ok(?:ay)?|alright|all\s+right|hey|right|now|so|well)[,\s]+)?"
_NEGATION = re.compile(r"\b(?:don'?t|do\s+not|never|no\s+need\s+to|won'?t|shouldn'?t|can'?t|cannot)\b", re.IGNORECASE)
_PRONOUN_OBJ = r"(?:him|her|them|this\s+\w+|that\s+\w+|the\s+\w+)"

# what the player says to a companion to hand over the floor; {target} = the names of the others present
_DELEGATE = (
    r"\b(?:speak|talk)\s+(?:for|on\s+behalf\s+of)\s+(?:me|us)\b"
    r"|\bon\s+my\s+behalf\b"
    r"|\btake\s+over\b"
    r"|\b(?:you\s+)?do\s+the\s+talking\b"
    r"|\byou\s+(?:talk|speak)\s+to\s+(?:{obj})\b"
    r"|\b(?:question|interrogate|handle|deal\s+with|negotiate\s+with|reason\s+with|persuade|convince)\s+(?:{obj})\b"
    r"|\bhandle\s+(?:this|it)\b"
    r"|\b(?:ask|tell)\s+(?:{obj})\b"
)

_RECLAIM = re.compile(
    r"\bi'?ll\s+(?:handle|take\s+it\s+from\s+here|take\s+over|do\s+the\s+talking|speak\s+for\s+myself|talk\s+to\s+(?:him|her|them))\b"
    r"|\bi\s+will\s+(?:handle|take\s+it\s+from\s+here|take\s+over|do\s+the\s+talking|speak\s+for\s+myself)\b"
    r"|\bi\s+can\s+handle\s+(?:this|it|him|her|them)\b"
    r"|\bi(?:'?ve)?\s+got\s+(?:this|it)\b"
    r"|\blet\s+me\s+(?:talk|speak|handle|do\s+the\s+talking|take\s+(?:it|over))\b"
    r"|\bthat'?s\s+enough\b"
    r"|\bstop\s+talking\b"
    r"|\bi'?m\s+taking\s+over\b",
    re.IGNORECASE)


def _name_words(name: str) -> list[str]:
    """The ways a player says this name: in full, or by first name."""
    words = [name]
    first = name.split()[0] if name.split() else name
    if first != name and len(first) >= 3:
        words.append(first)
    return [w for w in words if len(w) >= 3]


def addressed(text: str, name: str) -> bool:
    """Whether the line is spoken TO ``name``: their name opens the line ("Lydia, ...") or closes it ("..., Lydia.")."""
    if not text or not name:
        return False
    for word in _name_words(name):
        w = re.escape(word)
        if re.match(rf"^\s*{_LEAD_IN}{w}\b", text, re.IGNORECASE):
            return True
        if re.search(rf"[,;]\s*{w}\s*[.!?]*\s*$", text, re.IGNORECASE):
            return True
    return False


def names_in(text: str, name: str) -> int:
    """Where ``name`` (or its first word) first appears in ``text``, or -1."""
    best = -1
    for word in _name_words(name):
        m = re.search(rf"\b{re.escape(word)}\b", text, re.IGNORECASE)
        if m and (best < 0 or m.start() < best):
            best = m.start()
    return best


def _delegate_pattern(others: Iterable[str]) -> re.Pattern:
    names = [re.escape(w) for n in others for w in _name_words(n)]
    obj = "|".join([_PRONOUN_OBJ] + names)
    return re.compile(_DELEGATE.format(obj=obj), re.IGNORECASE)


@dataclass(frozen=True)
class Command:
    kind: str                     # "delegate" or "reclaim"
    name: str | None = None       # the companion (delegate)
    target: str | None = None     # a person named in the line as the one to talk to


def parse(text: str, party: Iterable[str], others: Iterable[str]) -> Command | None:
    """What the player's line asks of the party, if anything.

    ``party``: names of the companions who could take the floor. ``others``: the other people present (the
    ones who could be talked to). A delegation needs the companion addressed by name and a hand-over phrase
    with no negation before it; a reclaim needs one of the take-back phrases.
    """
    if not text or not text.strip():
        return None
    party, others = list(party), list(others)
    if _RECLAIM.search(text):
        return Command("reclaim")
    for name in party:
        if not addressed(text, name):
            continue
        m = _delegate_pattern(others).search(text)
        if m is None or _NEGATION.search(text[:m.start()]):
            continue
        named = sorted(((names_in(text, o), o) for o in others if o != name and names_in(text, o) >= 0))
        return Command("delegate", name, named[0][1] if named else None)
    return None


# ---- the floor ---------------------------------------------------------------------------------

@dataclass
class Floor:
    """Who speaks for the player in this conversation. ``delegate`` None = the player speaks for themselves."""
    delegate: str | None = None
    target: str | None = None
    brief: str = ""
    rounds_left: int = 0
    waiting_to_join: bool = False     # the delegate is nearby but not in the conversation yet
    join_sent: bool = False
    player_turns: int = 0
    last_interject: int = 0
    plain_line: bool = False          # the player's latest line was not a command (they speak while she holds the floor)
    log: list[str] = field(default_factory=list)

    @property
    def held(self) -> bool:
        return self.delegate is not None

    def hand_to(self, name: str, target: str | None, brief: str, extra_rounds: int, waiting: bool) -> None:
        self.delegate, self.target, self.brief = name, target, brief.strip()
        self.rounds_left = extra_rounds
        self.waiting_to_join, self.join_sent = waiting, False
        self.plain_line = False

    def take_back(self) -> None:
        self.delegate = self.target = None
        self.brief = ""
        self.rounds_left = 0
        self.waiting_to_join = self.join_sent = False
        self.plain_line = False


@dataclass
class TurnPlan:
    """One group turn: who speaks, in order; the extra prompt note for each; whose "..." means saying nothing."""
    order: list
    notes: dict
    mute: set


# ---- party membership --------------------------------------------------------------------------

def follower_flag(character: Any) -> bool | None:
    """The game's word on whether this NPC follows the player; None when the game did not say (older scripts)."""
    try:
        value = character.get_custom_character_value(FOLLOWER_KEY)
    except AttributeError:
        return None
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes"}
    return bool(value)


def nearby_followers(nearby: Iterable[dict[str, Any]]) -> list[str]:
    """Names of nearby people (not in the conversation) whom the game marks as following the player."""
    out = []
    for entry in nearby or []:
        try:
            if entry.get(NEARBY_FOLLOWER_KEY) and entry.get("name"):
                out.append(str(entry["name"]))
        except AttributeError:
            continue
    return out


def add_action(name: str) -> dict[str, Any]:
    """Mantella's own AddToConversation action, as the game reads it (MantellaAdvancedAction_AddToConv)."""
    return {"identifier": ADD_ACTION, "arguments": {"source": [name]}}


# ---- what each speaker is told -----------------------------------------------------------------

DELEGATE_NOTE = """

# Speaking for {player}
{player} has asked you to speak for them to {target}. {player}'s words to you: "{brief}"
{player} is still here, listening, and can take over again at any time. Talk to {target} directly, as {name}, in your own voice and manner. Use only what you yourself know or have heard here: if something comes up that you do not know, say so plainly or turn to {player}. Never speak as {player} or pretend to be {player}."""

DELEGATE_GOES_ON = """

# Speaking for {player}
You are still speaking to {target} for {player}, who is here and listening. Carry the talk on where it left off, as {name}. If you have what {player} wanted, or the talk has run its course, say so to {player}."""

TARGET_NOTE = """

# {delegate} speaks for {player}
{player} has asked {delegate} to speak for them. {player} is still here and listening. Answer {delegate} as you would answer {player}'s companion."""

INTERJECT_NOTE = """

# A remark, if you have one
You are {player}'s companion and have been listening. Add one short remark only if you have something worth saying from what you yourself know. If not, reply with only "..." and nothing else."""

def interject_note(name: str, speaking_to: str, manner: list[str], length: str, challenge: float,
                   concerns_them: bool) -> str:
    """The note for a companion who may cut into the player's conversation with someone else (companion
    initiative, ``livingworld/initiative``): their own manner, and who said what kept straight."""
    lines = ["", "", "# A remark, if you have one",
             f"You are {{player}}'s companion and have been listening while {{player}} talks with {speaking_to}. "
             f"You may add one remark of your own ({length}), to {{player}} or to {speaking_to}, only if you have "
             f"something worth saying from what you yourself know or have heard here."]
    if concerns_them:
        lines.append("What is being talked about touches something you care about.")
    if challenge >= 0.5:
        lines.append(f"If you think {{player}} is wrong, you may say so plainly. If {speaking_to} said something you "
                     f"know to be untrue, you may correct it, naming {speaking_to} as the one who said it.")
    lines.append(f"Keep straight who said what: {{player}}'s words are {{player}}'s, {speaking_to}'s are "
                 f"{speaking_to}'s. Never speak for either of them.")
    if manner:
        lines.append("Your manner: " + "; ".join(manner) + ".")
    lines.append('If you have nothing worth adding, reply with only "..." and nothing else.')
    return "\n".join(lines)


GOES_ON_LINE = "({delegate} goes on speaking to {target} for {player}.)"


def handover_note(player: str, delegate: str, target: str | None) -> str:
    return (f"{player} asks {delegate} to speak to {target} for them." if target
            else f"{player} asks {delegate} to speak for them.")


def reclaim_note(player: str, delegate: str) -> str:
    return f"{player} takes the talking back from {delegate}."


def is_silent(text: str) -> bool:
    """An interjection that chose to say nothing ("...", "-", empty)."""
    return not re.search(r"[A-Za-z]", text or "")
