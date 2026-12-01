"""Word lists and sound-alike scoring for the speech layer.

- ``is_common``: a real English word (from ``data/common_en.txt``). A common word is never rewritten into a
  Skyrim name: "I need some solitude" stays as it is, and "vault" is only ever noted as maybe "Vald".
- ``sound_key`` / ``similarity``: a rough English sound key (ph -> f, c -> k, doubled letters once, vowels
  folded) and a 0..1 score mixing spelling and sound, so "Devlin Mallory" scores high against "Delvin
  Mallory" and "Gerder" against "Gerdur".
- ``Catalog``: known Skyrim names (people from Mantella's character list, map-marker places, holds,
  factions, titles) for names that are not in the scene. Built once, lazily.
- ``GAME_TERMS``: commonly misheard game words that ``livingworld.dialogue.hearing`` does not already list
  (spells, shouts, items, factions). Same shape as ``hearing.MISHEARD``.
"""
from __future__ import annotations

import csv
import difflib
import json
import re
import threading
from dataclasses import dataclass
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_COMMON_FILE = _HERE / "data" / "common_en.txt"
_CHARACTERS_CSV = _HERE.parents[1] / "data" / "Skyrim" / "skyrim_characters.csv"
_MARKERS_JSON = _HERE.parent / "fog" / "data" / "map_markers.json"

_lock = threading.RLock()
_common: frozenset[str] | None = None
_catalog: "Catalog | None" = None

# (what the STT wrote, what was likely meant), whole-word and case-insensitive, like hearing.MISHEARD.
GAME_TERMS: list[tuple[str, str]] = [
    (r"\b(?:fuss|foos|fus)\s+(?:row|ro|roe|rho)\s+(?:dah|da|duh|dar)\b", "Fus Ro Dah"),
    (r"\bsole\s+gems?\b|\bsoul\s+jams?\b", "soul gem"),
    (r"\bsweet\s+(?:role|roll|rolls|roles)\b", "sweetroll"),
    (r"\b(?:day\s*dra|dade?ra|daydra|daedrah)\b", "Daedra"),
    (r"\b(?:day\s*dric|dade?ric|daydric)\b", "Daedric"),
    (r"\b(?:dwee\s*mer|dwemmer|dweemer|dwarmer|the\s+wemer)\b", "Dwemer"),
    (r"\b(?:sky\s+forge|skyforged)\b", "Skyforge"),
    (r"\b(?:stall\s*rim|stahl\s*rim|stal\s+rim)\b", "Stalhrim"),
    (r"\b(?:thal\s*more|tall\s*more|thalmore)\b", "Thalmor"),
    (r"\b(?:dawn\s+guard)\b", "Dawnguard"),
    (r"\bdark\s+brother\s*hood\b", "Dark Brotherhood"),
    (r"\b(?:silver\s+hands)\b(?=\s+(?:camp|members|hideout|are|were))", "Silver Hand"),
    (r"\b(?:for\s*sworn|four\s+sworn)\b", "Forsworn"),
    (r"\b(?:penitus\s+oculus|penitus\s+ocular|penny\s+tus\s+oculatus)\b", "Penitus Oculatus"),
    (r"\b(?:legate|leg\s+it)\s+(?:rickey|ricky|rikke)\b", "Legate Rikke"),
    (r"\b(?:sky\s+haven)\b", "Sky Haven"),
    (r"\b(?:high\s+roth\s*gar|high\s+rock\s*gar|hi\s+hrothgar)\b", "High Hrothgar"),
    (r"\b(?:solstheim|sols\s+time|soul\s+stine|sol\s+stein)\b", "Solstheim"),
    (r"\b(?:ivory\s+arm|ivar\s+stead|ivor\s+stead)\b", "Ivarstead"),
    (r"\b(?:roric\s+stead|rory\s+stead|rorick\s+stead)\b", "Rorikstead"),
    (r"\bfall\s+(?:creek|creeth|crest|wreath|reath|creath|kreath)\b", "Falkreath"),
    (r"\b(?:more\s+thal|mor\s+thal)\b", "Morthal"),
    (r"\b(?:mark\s+arth|mar\s+karth)\b", "Markarth"),
]

# Mishearings so unlike ordinary speech that they are rewritten even though each heard word is English
SURE_TERMS = {"Fus Ro Dah", "Dark Brotherhood", "Penitus Oculatus"}

# Kinds of catalogue entry, and how much a match of that kind is trusted on spelling alone.
PERSON, PLACE, FACTION, TITLE, TERM = "person", "place", "faction", "title", "term"

_FACTIONS = [
    "Thieves Guild", "Dark Brotherhood", "Companions", "Imperial Legion", "Stormcloaks", "Stormcloak",
    "College of Winterhold", "Thalmor", "Dawnguard", "Blades", "Greybeards", "Vigilants of Stendarr",
    "Silver Hand", "Forsworn", "Penitus Oculatus", "Bards College", "East Empire Company", "Volkihar",
    "Circle", "Synod", "Ysgramor", "Nightingales",
]
_TITLES = [
    "Jarl", "Thane", "Housecarl", "Steward", "Court Wizard", "Legate", "Tribune", "Centurion", "Quaestor",
    "Ice-Veins", "Harbinger", "Arch-Mage", "Listener", "Guildmaster", "Dragonborn", "Dovahkiin", "Thu'um",
]
_HOLDS = [
    "Whiterun", "Riften", "Solitude", "Windhelm", "Markarth", "Falkreath", "Morthal", "Dawnstar", "Winterhold",
    "Riverwood", "Rorikstead", "Ivarstead", "Helgen", "Dragon Bridge", "Karthwasten", "Shor's Stone",
    "Kynesgrove", "Raven Rock", "Haafingar", "Hjaalmarch", "Eastmarch", "The Reach", "The Pale", "The Rift",
    "Skyrim", "Cyrodiil", "Hammerfell", "High Rock", "Morrowind", "Elsweyr", "Valenwood", "Summerset",
    "Black Marsh", "Tamriel", "Sovngarde", "Dragonsreach", "Jorrvaskr", "High Hrothgar",
]


def common_words() -> frozenset[str]:
    global _common
    if _common is None:
        with _lock:
            if _common is None:
                words: set[str] = set()
                try:
                    with open(_COMMON_FILE, encoding="utf-8") as f:
                        for line in f:
                            line = line.strip()
                            if line and not line.startswith("#"):
                                words.add(line)
                except OSError:
                    pass
                _common = frozenset(words)
    return _common


def is_common(word: str) -> bool:
    w = (word or "").lower().strip("'\".,!?;:")
    if w.endswith("'s"):
        w = w[:-2]
    return w in common_words()


def norm(s: str) -> str:
    return re.sub(r"[^a-z]", "", (s or "").lower())


def sound_key(s: str) -> str:
    """A rough sound key: "Gertrude" and "Gerdur" come out close, "Delvin" and "Devlin" share letters."""
    w = norm(s)
    if not w:
        return ""
    for a, b in (("ph", "f"), ("ck", "k"), ("qu", "kw"), ("q", "k"), ("x", "ks"), ("z", "s"), ("th", "t"),
                 ("dh", "d"), ("gh", "g"), ("kh", "k"), ("wh", "w"), ("sch", "sk"), ("c", "k"), ("y", "i")):
        w = w.replace(a, b)
    first = w[0]
    rest = re.sub(r"[aeiou]+", "a", w[1:])
    rest = re.sub(r"h", "", rest)
    rest = re.sub(r"(.)\1+", r"\1", rest)
    return first + rest


def first_sound(word: str) -> str:
    w = norm(word)
    if not w:
        return ""
    if w.startswith("ph"):
        return "f"
    if w[0] in "aeiou":
        return "@"   # all leading vowels sound alike to STT ("Irileth"/"ear a leth")
    return {"w": "v", "k": "c", "q": "c", "z": "s", "x": "s"}.get(w[0], w[0])


def similarity(heard: str, name: str) -> float:
    """0..1, spelling and sound together. Zero when the first sounds differ."""
    a, b = norm(heard), norm(name)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if first_sound(a) != first_sound(b):
        return 0.0
    spell = difflib.SequenceMatcher(None, a, b).ratio()
    sound = difflib.SequenceMatcher(None, sound_key(a), sound_key(b)).ratio()
    return round(0.5 * spell + 0.5 * sound, 3)


@dataclass(frozen=True)
class Entry:
    name: str        # as it should be written
    kind: str        # PERSON, PLACE, FACTION, TITLE, TERM
    words: int       # how many words in the name

    @property
    def key(self) -> str:
        return norm(self.name)


class Catalog:
    """Known Skyrim names, indexed by first sound and word count for quick sound-alike lookup."""

    def __init__(self, entries: list[Entry]) -> None:
        self.entries = entries
        self._exact: dict[str, Entry] = {}
        self._index: dict[tuple[str, int], list[Entry]] = {}
        for e in entries:
            self._exact.setdefault(e.key, e)
            self._index.setdefault((first_sound(e.name), e.words), []).append(e)

    def exact(self, text: str) -> Entry | None:
        return self._exact.get(norm(text))

    def best(self, heard: str, words: int, cutoff: float = 0.8) -> tuple[Entry, float] | None:
        """The closest known name with ``words`` words, if it scores at least ``cutoff``."""
        key = norm(heard)
        if len(key) < 4:
            return None
        best: tuple[Entry, float] | None = None
        for e in self._index.get((first_sound(heard), words), ()):
            n = len(e.key)
            if n < 0.7 * len(key) or n > 1.4 * len(key):
                continue
            s = similarity(heard, e.name)
            if s >= cutoff and (best is None or s > best[1]):
                best = (e, s)
        return best


def _name_ok(name: str) -> bool:
    """A catalogue name worth matching: at least one word that is not everyday English."""
    parts = re.findall(r"[A-Za-z']+", name)
    return bool(parts) and any(len(p) >= 4 and not is_common(p) for p in parts)


def catalog() -> Catalog:
    global _catalog
    if _catalog is None:
        with _lock:
            if _catalog is None:
                _catalog = Catalog(_load_entries())
    return _catalog


def _load_entries() -> list[Entry]:
    seen: set[str] = set()
    out: list[Entry] = []

    def add(name: str, kind: str) -> None:
        name = (name or "").strip()
        if not name or norm(name) in seen or not _name_ok(name):
            return
        seen.add(norm(name))
        out.append(Entry(name, kind, len(re.findall(r"[A-Za-z']+", name))))

    for n in _HOLDS:
        add(n, PLACE)
    for n in _FACTIONS:
        add(n, FACTION)
    for n in _TITLES:
        add(n, TITLE)
    try:
        with open(_CHARACTERS_CSV, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                name = (row.get("name") or "").strip()
                add(name, PERSON)
                parts = name.split()
                if len(parts) == 2 and len(parts[0]) >= 4 and not is_common(parts[0]):
                    add(parts[0], PERSON)   # "Delvin" for "Delvin Mallory"
    except OSError:
        pass
    try:
        with open(_MARKERS_JSON, encoding="utf-8") as f:
            for m in json.load(f):
                add(m.get("name", ""), PLACE)
    except (OSError, ValueError):
        pass
    return out
