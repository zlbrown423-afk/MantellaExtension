"""Finding the places a line names, and whether each one is real (no AI call; plain text rules).

A line is read for capitalised names in a place position: after a place word ("try the Beanery", "head to Fort
Greymoor", "at the Bee and Barb", "drinks at the Frozen Hearth") or ending in a building word ("Haldor's Tavern",
"the Copper Kettle Inn"). Each name is then looked up in the gazetteer:

- ``verified``: a real place in this game (vanilla, installed mods, or the Living World's own records);
- ``realm``: a real name of the wider world (Cyrodiil, Sovngarde) or a hold/region;
- ``unverified``: in a place position, but nothing in the game has that name. This is what the rest of the
  grounding package acts on.

Names of people (anyone in the conversation, anyone in the world database, any character Mantella knows, with or
without a title in front), gods, factions, races and months are not places and are skipped, and so is a single
ordinary word with a capital ("the Way", "the End", "the Truth"): a made-up place is a name, not a dictionary
word. Lowercase descriptions ("the tavern near the market") are never names, so a generic
recommendation always passes.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from livingworld.grounding.gazetteer import Gazetteer, Place, gazetteer, norm

# words after which a capitalised name is a place
_CUES = (r"try|visit|visiting|head|heading|headed|go|going|went|travel|travelling|traveling|walk|ride|stop by|drop by|"
         r"pop into|check out|check|ask around|ask at|ask in|look in|look around|search|meet me|meet them|meet him|"
         r"meet her|find (?:him|her|them|me|it|one|someone|work)|drink|drinks|drinking|stay|staying|"
         r"at|in|inside|into|near|by|behind|outside|beside|past|across|toward|towards|from|to|over to|down to|up to|"
         r"over at|out at|out to")
_CUE_RE = re.compile(rf"(?:^|[^A-Za-z'])(?:{_CUES})\s+$", re.IGNORECASE)

# building and place words: a name ending in one is a place wherever it stands
VENUE_WORDS = {
    "inn", "tavern", "alehouse", "taproom", "cornerclub", "club", "hall", "keep", "fort", "mine", "cave", "cavern",
    "shop", "store", "market", "lodge", "manor", "house", "den", "hideout", "temple", "shrine", "tower", "mill",
    "farm", "camp", "docks", "dock", "barrow", "ruins", "ruin", "hollow", "grotto", "sanctuary", "meadery",
    "brewery", "bunkhouse", "stables", "post", "emporium", "goods", "wares", "cauldron", "forge", "smithy",
    "outfitters", "trading", "warehouse", "guildhall", "chapel", "crypt", "tomb", "pass", "falls", "bridge",
    "square", "district", "quarter", "plaza", "gardens", "garden", "estate", "cottage", "shack", "hut", "cabin",
    "palace", "castle", "citadel", "stronghold", "outpost", "watchtower", "lighthouse", "harbor", "harbour", "port",
    "village", "hamlet", "town", "city", "lair", "hold", "bathhouse", "brothel", "kitchen", "bakery", "apothecary",
}

# words for groups of people: "the Riften Council", "the Calvary Unit", "the Guard" are not places
ORG_WORDS = {"council", "unit", "guard", "guards", "legion", "company", "army", "order", "court", "militia",
             "regiment", "squad", "cavalry", "calvary", "wardens", "guild", "brotherhood", "companions", "circle",
             "watch", "patrol", "garrison", "family", "clan", "crew", "gang", "band", "men", "folk"}
# a building word alone, or with only other generic words ("the Stables", "the Guild Hall", "the Imperial Camp"),
# is a description with capitals, not a name
GENERIC_WORDS = VENUE_WORDS | ORG_WORDS | {"imperial", "stormcloak", "old", "new", "great", "high", "low", "main",
                                           "north", "south", "east", "west", "northern", "southern", "eastern",
                                           "western", "upper", "lower", "royal", "jarl's", "jarls", "city", "guild"}
# "General Tullius", "King Ulfric", "Commander Caius": a title in front makes it a person
TITLES = {"king", "queen", "general", "commander", "legate", "jarl", "captain", "sergeant", "lord", "lady", "thane",
          "housecarl", "steward", "master", "brother", "sister", "ser", "sir", "elder", "emperor", "empress", "count",
          "countess", "high", "prince", "princess", "guardsman", "guard", "father", "mother", "uncle", "aunt",
          "old", "young", "little", "big", "mistress", "madam", "madame", "dame", "arch-mage", "archmage", "court"}
# ordinary words: "the Way" (of the Voice), "the End", "the Truth" said with a capital are not names of places.
# A single-word name made of one of these is never taken as a place; "the Beanery" is not in it.
COMMON_WORDS = {
    "way", "path", "road", "end", "beginning", "start", "truth", "light", "dark", "darkness", "voice", "word",
    "words", "law", "laws", "one", "ones", "all", "gods", "god", "divine", "divines", "dead", "living", "night",
    "day", "dawn", "dusk", "morning", "evening", "sun", "moon", "moons", "stars", "sky", "storm", "wind", "fire",
    "ice", "frost", "snow", "rain", "sea", "water", "earth", "land", "lands", "world", "realm", "north", "south",
    "east", "west", "people", "folk", "men", "man", "woman", "women", "family", "home", "house", "hall", "throne",
    "crown", "king", "queen", "jarl", "empire", "war", "peace", "battle", "fight", "blood", "honor", "honour",
    "glory", "faith", "hope", "fate", "doom", "time", "past", "future", "today", "tomorrow", "plan", "deal", "job",
    "work", "task", "matter", "business", "trade", "coin", "gold", "silver", "letter", "note", "book", "map",
    "list", "law-giver", "lawgiver", "watch", "guard", "door", "gate", "gates", "wall", "walls", "street",
    "streets", "market", "square", "city", "town", "village", "hold", "keep", "camp", "inn", "tavern", "shop",
    "wilds", "wild", "wilderness", "mountains", "mountain", "hills", "hill", "woods", "wood", "forest", "river",
    "lake", "coast", "shore", "border", "frontier", "front", "line", "lines", "plains", "tundra", "marsh",
    "swamp", "beast", "beasts", "dragon", "dragons", "wolf", "bear", "dream", "dreams", "mind", "soul", "souls",
    "spirit", "spirits", "heart", "hand", "eye", "eyes", "voice", "thu'um", "tongue", "tongues", "call", "cause",
    "order", "chaos", "void", "abyss", "beyond", "afterlife", "other", "others", "rest", "rule", "rules", "code",
    "oath", "vow", "promise", "game", "games", "hunt", "chase", "feast", "festival", "wedding", "funeral",
    "harvest", "lord", "lady", "master", "boss", "chief", "elder", "elders", "council", "court", "crowd", "dock",
    "docks", "outside", "inside", "south", "first", "last", "next", "same", "old", "new", "great", "greatest",
}
NEAR_CUTOFF = 0.85          # "Cunning Brew Meadery" -> Honningbrew Meadery
SUGGEST_CUTOFF = 0.6        # a guess shown to the player, who confirms it or spells the name
NEAR_CUTOFF_SAME_START = 0.75   # "Haunting Brew Metery" -> Honningbrew Meadery (same first letter)


# a capitalised run: words with an initial capital, joined by of/and/the/&/'s, hyphens allowed inside words
_WORD = r"[A-Z][A-Za-z'’\-]*"
_NAME_RE = re.compile(rf"\b((?:[Tt]he\s+)?{_WORD}(?:\s+(?:of\s+the\s+|(?:of|and|the|&|in|on)\s+)?{_WORD})*)")
_SENTENCE_START = re.compile(r"(?:^|[.!?;:\"“]\s*)$")


@dataclass(frozen=True)
class Mention:
    name: str              # as written, without a leading "the" kept from the sentence ("the Beanery")
    key: str               # norm(name)
    status: str            # verified | realm | near | unverified
    place: Place | None
    start: int
    end: int


def _strip_tail(name: str) -> str:
    return re.sub(r"[’']s$", "", name).strip()


def _people_key(name: str) -> set[str]:
    """'Vekel the Man' -> {'vekel the man', 'vekel'}; 'Mjoll the Lioness' -> {..., 'mjoll'}."""
    key = norm(name)
    out = {key} if key else set()
    first = key.split(" ")[0] if key else ""
    if len(first) >= 3:
        out.add(first)
    return out


def people_keys(names) -> set[str]:
    out: set[str] = set()
    for n in names or ():
        out |= _people_key(str(n))
    return out


_LEAD = {"try", "visit", "head", "go", "going", "check", "ask", "meet", "find", "look", "search", "stop", "drop",
         "travel", "walk", "ride", "stay", "at", "in", "inside", "near", "by", "from", "to", "into", "then", "and",
         "but", "or", "so", "if", "maybe", "perhaps", "you", "i", "we", "they", "he", "she", "it", "just", "start",
         "come", "aye", "yes", "no", "well", "now", "first", "also", "oh", "ah", "please", "let's", "lets"}


def _candidates(text: str):
    for m in _NAME_RE.finditer(text):
        raw = m.group(1)
        start = m.start(1)
        # a capitalised sentence opener is not part of the name: "Try the Beanery" -> "the Beanery"
        while True:
            first, _, rest = raw.partition(" ")
            if rest and first.lower() in _LEAD:
                start += len(first) + 1
                raw = rest.lstrip()
                continue
            break
        # trim trailing joiners the regex can leave ("Riften and")
        raw = re.sub(r"\s+(?:of|and|the|&|in|on)$", "", raw)
        yield raw, start, start + len(raw)


def find(text: str, people: set[str] | None = None, g: Gazetteer | None = None) -> list[Mention]:
    """The place names in ``text``, verified or not, in order."""
    g = g or gazetteer()
    people = people or set()
    out: list[Mention] = []
    if not text:
        return out
    for raw, start, end in _candidates(text):
        before = text[:start]
        has_the = raw.lower().startswith("the ")
        body = raw[4:] if has_the else raw
        words = body.split()
        last = re.sub(r"[^a-z]", "", words[-1].lower()) if words else ""
        venue = len(words) >= 2 and last in VENUE_WORDS
        cue = bool(_CUE_RE.search(before))
        at_start = bool(_SENTENCE_START.search(before))
        # "the" + capital after a cue, or a building word at the end; a bare capital after a cue is a place
        # only when it is not someone's name (checked below)
        if not (cue or venue):
            continue
        if at_start and not has_the and not venue:
            continue          # "Taverns are...", "Try asking..." start a sentence
        name = _strip_tail(raw)
        key = norm(name)
        if len(key) < 3:
            continue
        if g.is_not_place(name) or key in people or norm(body) in people or g.is_person(body):
            continue
        if len(words) == 1 and norm(body) in COMMON_WORDS:
            continue      # "the Way", "the End": an ordinary word with a capital
        found = g.find(name)
        if not found and venue:
            # "the Bee and Barb Inn" / "the Ragged Flagon Tavern": the name without its building word
            found = g.find(" ".join(name.split()[:-1]))
        if not found:
            # "Riften's Bee and Barb": a town's possessive in front
            m = re.match(r"^(?:the\s+)?([A-Z][\w\-]+(?:\s[A-Z][\w\-]+)?)[’']s\s+(.+)$", name)
            if m and g.settlement_for(m.group(1)):
                found = g.find(m.group(2))
        if found:
            out.append(Mention(name, key, "verified", found[0], start, end))
            continue
        if key in g.realms or g.settlement_for(name) == name:
            out.append(Mention(name, key, "realm", None, start, end))
            continue
        if not has_the and not venue:
            # "go to Brynjolf", "ask Vekel": a bare name after a cue is someone's name far more often than a place
            if any(w in people or w in g.people for w in (norm(x) for x in words)) or len(words) == 1:
                continue
        if all(norm(w) in people or norm(w) in g.people or g.is_not_place(w) for w in words):
            continue
        plain = [re.sub(r"[^a-z'\-]", "", w.lower()) for w in words]
        if plain and plain[0] in TITLES and not venue and (not has_the or len(words) >= 2):
            continue      # "General Tullius", "the Jarl Laila"
        if all(w in GENERIC_WORDS or g.settlement_for(w) == w.capitalize() for w in plain if w):
            continue      # "the Stables", "the Riften Council", "the Imperial Camp"
        if plain and plain[-1] in ORG_WORDS:
            continue      # "the Calvary Unit"
        if " and " in body and not venue and all(len(part.split()) == 1 for part in body.split(" and ")):
            continue      # "Thalia and Lurian": two names
        near = _near(name, g)
        if near is not None:
            out.append(Mention(name, key, "near", near, start, end))
            continue
        out.append(Mention(name, key, "unverified", None, start, end))
    return out


def _squash(name: str) -> str:
    return re.sub(r"[^a-z]", "", norm(name))


def _best(name: str, g: Gazetteer) -> tuple[Place | None, float]:
    import difflib
    want = _squash(name)
    if len(want) < 6:
        return None, 0.0
    best, score = None, 0.0
    for key, bucket in g.places.items():
        have = _squash(key)
        if abs(len(have) - len(want)) > max(6, len(want) // 2):
            continue
        r = difflib.SequenceMatcher(None, want, have).ratio()
        if r > score:
            best, score = bucket[0], r
    return best, score


def _near(name: str, g: Gazetteer) -> Place | None:
    """A misheard or misspelt real place ("Dragon's Reach", "Haunting Brew Metery"), or None."""
    best, score = _best(name, g)
    if best is None:
        return None
    want = _squash(name)
    same_start = _squash(best.name)[:1] == want[:1]
    if score >= NEAR_CUTOFF or (same_start and score >= NEAR_CUTOFF_SAME_START):
        return best
    return None


def suggest(name: str, g: Gazetteer | None = None, cutoff: float = SUGGEST_CUTOFF) -> Place | None:
    """The real place a name most likely was, looser than ``_near``: only ever offered to the player as a question
    ("Did you mean Valtheim Keep?"), never taken as meant."""
    g = g or gazetteer()
    near = _near(name, g)
    if near is not None:
        return near
    best, score = _best(name, g)
    return best if best is not None and score >= cutoff else None


def unverified(text: str, people: set[str] | None = None, g: Gazetteer | None = None) -> list[Mention]:
    seen, out = set(), []
    for m in find(text, people, g):
        if m.status == "unverified" and m.key not in seen:
            seen.add(m.key)
            out.append(m)
    return out
