"""Each companion's conversational character: how often they speak up and how.

Values are 0..1 (0.5 = average):

* ``initiative``        how readily they start talking unprompted (the main frequency knob)
* ``verbosity``         short remarks (low) or a few sentences (high)
* ``sarcasm``           how often a remark comes out dry, mocking or sarcastic
* ``opinionated``       how readily they give a view nobody asked for
* ``curiosity``         questions and interest in new places, people and things
* ``confidence``        social confidence: asking, teasing, disagreeing out loud
* ``interruptibility``  how readily they cut into a conversation the player is having with someone else
* ``challenge``         willingness to criticise or contradict the player
* ``silence_tolerance`` how long they are content to travel without talking (high = long)
* ``awareness``         how much of the surroundings they pick up and comment on

Sources, strongest first: a hand-set file (``MANTELLA_LW_INITIATIVE_TRAITS``, or ``initiative_traits.json`` in the
Living World data folder), the built-in companion entries (``data/companions.json``), and values worked out from
the person's personality traits (``social/traits.py``, seeded from their bio) and bio words, with a small fixed
per-person nudge so two similar people still differ. Nothing is random at run time.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field, fields, replace
from typing import Any

from livingworld.initiative import TRAITS_FILE_ENV

NUMBERS = ("initiative", "verbosity", "sarcasm", "opinionated", "curiosity", "confidence", "interruptibility",
           "challenge", "silence_tolerance", "awareness")
_DATA = os.path.join(os.path.dirname(__file__), "data", "companions.json")
USER_FILE = "initiative_traits.json"

# bio words that move a conversational trait (each capped at +-0.3)
CUES: dict[str, tuple[tuple[float, tuple[str, ...]], ...]] = {
    "sarcasm": ((0.18, ("sarcastic", "sardonic", "cynical", "snarky", "mocking", "wry", "dry", "witty", "caustic",
                        "acerbic", "jaded", "bitter", "sharp-tongued", "irreverent")),
                (-0.15, ("earnest", "sincere", "gentle", "innocent", "naive", "pious"))),
    "opinionated": ((0.18, ("opinionated", "outspoken", "blunt", "stubborn", "judgmental", "judgemental", "brash",
                            "headstrong", "proud", "arrogant", "righteous", "zealous", "vocal")),
                    (-0.15, ("meek", "humble", "quiet", "timid", "deferential"))),
    "curiosity": ((0.18, ("curious", "inquisitive", "scholar", "scholarly", "mage", "wizard", "explorer",
                          "adventurous", "studies", "learned", "researcher", "historian", "wanderer", "traveller",
                          "traveler")),
                  (-0.12, ("incurious", "dull", "simple", "set in"))),
    "initiative": ((0.15, ("talkative", "chatty", "outgoing", "loud", "boisterous", "gregarious", "outspoken",
                           "bard", "storyteller")),
                   (-0.18, ("quiet", "taciturn", "reserved", "shy", "withdrawn", "solitary", "stoic", "silent"))),
    "verbosity": ((0.15, ("talkative", "chatty", "rambling", "storyteller", "bard", "boastful", "theatrical")),
                  (-0.15, ("terse", "taciturn", "laconic", "quiet", "curt", "stoic"))),
    "challenge": ((0.15, ("blunt", "honest", "stubborn", "defiant", "rebellious", "argumentative", "righteous")),
                  (-0.15, ("loyal", "obedient", "dutiful", "servant", "deferential", "meek"))),
    "awareness": ((0.15, ("hunter", "huntress", "scout", "thief", "perceptive", "observant", "sharp", "ranger",
                          "tracker", "spy", "watchful", "guard")),
                  (-0.1, ("oblivious", "drunk", "dreamy", "absent-minded"))),
}
MAX_CUE = 0.3
NUDGE = 0.05


@dataclass(frozen=True)
class ConversationalTraits:
    initiative: float = 0.5
    verbosity: float = 0.5
    sarcasm: float = 0.35
    opinionated: float = 0.5
    curiosity: float = 0.5
    confidence: float = 0.5
    interruptibility: float = 0.4
    challenge: float = 0.4
    silence_tolerance: float = 0.5
    awareness: float = 0.6
    interests: tuple[str, ...] = ()
    home: tuple[str, ...] = ()
    style: str = ""
    source: str = "derived"

    def as_dict(self) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    def style_words(self) -> list[str]:
        """Plain words for the prompt: how this person tends to talk (never lines to repeat)."""
        words = []
        if self.style:
            words.append(self.style)
        if self.sarcasm >= 0.65:
            words.append("often sarcastic or dry")
        elif self.sarcasm <= 0.2:
            words.append("rarely sarcastic")
        if self.opinionated >= 0.7:
            words.append("quick to give an opinion")
        if self.curiosity >= 0.7:
            words.append("curious, given to asking questions")
        if self.challenge >= 0.7:
            words.append("will tell the player plainly when they think the player is wrong")
        elif self.challenge <= 0.25:
            words.append("slow to criticise the player")
        if self.confidence <= 0.3:
            words.append("diffident")
        if self.verbosity <= 0.3:
            words.append("says little")
        elif self.verbosity >= 0.7:
            words.append("talks at some length")
        return words

    def sentences(self) -> str:
        """How long a remark should be, from verbosity."""
        if self.verbosity <= 0.35:
            return "one short sentence"
        if self.verbosity >= 0.7:
            return "two or three sentences"
        return "one or two sentences"

    def interested_in(self, text: str) -> bool:
        low = (text or "").lower()
        return any(word and word.lower() in low for word in self.interests)

    def calls_home(self, place: str) -> bool:
        low = (place or "").strip().lower()
        return bool(low) and any(h.lower() == low or h.lower() in low for h in self.home)


def _clamp(v: float) -> float:
    return round(max(0.05, min(0.95, v)), 2)


def derive(social: dict[str, float] | None, bio: str = "", who: str = "") -> ConversationalTraits:
    """Conversational traits worked out from personality traits (``social/traits.py``) and bio words."""
    s = {k: float(v) for k, v in (social or {}).items() if isinstance(v, (int, float))}
    g = lambda k: s.get(k, 0.5) - 0.5   # noqa: E731
    base = {
        "initiative": 0.45 + 0.5 * g("gossipy") + 0.3 * g("bold") - 0.5 * g("reserve") + 0.2 * g("warmth"),
        "verbosity": 0.45 + 0.6 * g("gossipy") - 0.4 * g("reserve"),
        "sarcasm": 0.35 - 0.4 * g("warmth") + 0.2 * g("temper") - 0.2 * g("trusting"),
        "opinionated": 0.45 + 0.4 * g("dominance") + 0.3 * g("temper") + 0.2 * g("bold"),
        "curiosity": 0.45 + 0.2 * g("bold") - 0.1 * g("reserve"),
        "confidence": 0.5 + 0.5 * g("bold") - 0.4 * g("anxiety") + 0.2 * g("dominance"),
        "interruptibility": 0.4 + 0.4 * g("dominance") + 0.3 * g("gossipy") - 0.3 * g("reserve"),
        "challenge": 0.4 + 0.4 * g("dominance") + 0.3 * g("temper") + 0.2 * g("honest") + 0.2 * g("bold")
                     - 0.3 * g("loyal"),
        "silence_tolerance": 0.5 + 0.6 * g("reserve") - 0.4 * g("gossipy"),
        "awareness": 0.6 + 0.2 * g("anxiety"),
    }
    words = set(re.findall(r"[a-z][a-z\-]*", (bio or "").lower()))
    for trait, rules in CUES.items():
        shift = 0.0
        for change, keys in rules:
            hits = len(words & set(keys))
            if hits:
                shift += change * min(hits, 2)
        base[trait] += max(-MAX_CUE, min(MAX_CUE, shift))
    out = {}
    for trait, value in base.items():
        nudge = 0.0
        if who:
            digest = hashlib.sha256(f"{who}:conv:{trait}".encode()).digest()
            nudge = (digest[0] / 255.0 - 0.5) * 2 * NUDGE
        out[trait] = _clamp(value + nudge)
    return ConversationalTraits(**out)


def _entry_to_traits(entry: dict[str, Any], under: ConversationalTraits, source: str) -> ConversationalTraits:
    changes: dict[str, Any] = {}
    for key in NUMBERS:
        value = entry.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            changes[key] = _clamp(float(value))
    for key in ("interests", "home"):
        value = entry.get(key)
        if isinstance(value, list):
            changes[key] = tuple(str(v) for v in value if str(v).strip())
    if isinstance(entry.get("style"), str):
        changes["style"] = entry["style"].strip()
    if not changes:
        return under
    return replace(under, source=source, **changes)


def _load(path: str) -> dict[str, dict[str, Any]]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k).strip().lower(): v for k, v in data.items() if isinstance(v, dict) and not str(k).startswith("_")}


class TraitBook:
    """Looks up a person's conversational traits. Files are read again when they change on disk."""

    def __init__(self, user_paths: list[str] | None = None, builtin_path: str = _DATA) -> None:
        paths = list(user_paths or [])
        env = os.environ.get(TRAITS_FILE_ENV, "").strip()
        if env:
            paths.insert(0, env)
        self.user_paths = paths
        self.builtin_path = builtin_path
        self._cache: dict[str, tuple[float, dict[str, dict[str, Any]]]] = {}

    def _file(self, path: str) -> dict[str, dict[str, Any]]:
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return {}
        hit = self._cache.get(path)
        if hit and hit[0] == mtime:
            return hit[1]
        data = _load(path)
        self._cache[path] = (mtime, data)
        return data

    def lookup(self, name: str, social: dict[str, float] | None = None, bio: str = "", who: str = "",
               keys: tuple[str, ...] = ()) -> ConversationalTraits:
        """``keys``: other ways a hand-set file may name this person (e.g. "Skyrim.esm|0x0001A6D5")."""
        traits = derive(social, bio, who or name)
        names = [str(name or "").strip().lower()] + [k.strip().lower() for k in keys if k]
        builtin = self._file(self.builtin_path)
        for n in names:
            if n in builtin:
                traits = _entry_to_traits(builtin[n], traits, "builtin")
                break
        for path in self.user_paths:
            data = self._file(path)
            for n in names:
                if n in data:
                    traits = _entry_to_traits(data[n], traits, "file")
                    break
        return traits
