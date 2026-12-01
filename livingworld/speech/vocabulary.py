"""Modern words the player may use, what they mean in Skyrim, and how well each NPC follows them.

The player can say "establish a perimeter", "reconnaissance" or "chain of command". Those words are read
for their meaning (a ``Concept``), never rejected. The NPC is told the meaning in plain Skyrim terms and
answers in their own words: modern player vocabulary never licenses modern NPC vocabulary.

``background`` sorts an NPC by what their bio and name say (soldier, underworld, learned, trade, common) so
the note can say who knows the idea well and who only half follows it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

MILITARY, UNDERWORLD, LEARNED, TRADE, COMMON = "military", "underworld", "learned", "trade", "common"


@dataclass(frozen=True)
class Concept:
    key: str
    pattern: str                    # regex, case-insensitive; matched against the normalized line
    gloss: str                      # what it means, in plain Skyrim words ("keep watch on every approach")
    objective: str = ""             # the usual point of it ("so none get in or out unseen")
    consequential: bool = False     # carrying it out changes the world (moves, fights, gives, frees people)
    modern: bool = False            # a word out of place in Skyrim; the NPC is told to put it in their own words
    domains: tuple[str, ...] = ()   # backgrounds that know the idea well
    needs_object: bool = False      # only counts with something to act on after it ("attack him", not "attack")


# the object of a verb: a pronoun or "the ..." in any case, or a capitalised name (so "kill time" is not a name)
_WHO = r"(?:(?i:him|her|them|it|that|this|those|these|the\s+\w+)|[A-Z][a-z'\-]+)"

CONCEPTS: tuple[Concept, ...] = (
    Concept("perimeter", r"\b(?:establish|set\s+up|form|secure|hold|make|put\s+up)\s+(?:a\s+|the\s+)?perimeter\b|\bperimeter\b",
            "set a guard around it and watch every way in", "so none get in or out unseen", True, True, (MILITARY,)),
    Concept("recon", r"\brecon(?:naissance|noiter|noitre)?\b|\bscout(?:\s+(?:ahead|out|around|it|the))?\b|\bscouting\b",
            "go ahead quietly, see what is there, and come back to tell it", "to learn what lies ahead before the rest follow",
            True, False, (MILITARY, UNDERWORLD)),
    Concept("logistics", r"\blogistics?\b|\bsupply\s+(?:lines?|chain|run|distribution|depot)\b|\bsupplies\b(?=.*\b(?:distribut|hand|share|ration))"
            r"|\bdistribut\w*\s+(?:the\s+)?(?:supplies|food|rations|gear|weapons|arrows)\b|\bhand\s+out\s+(?:the\s+)?(?:supplies|rations|food|gear)\b",
            "see to provisions: food, arrows and gear, and who carries what to whom", "so nobody goes without",
            False, True, (MILITARY, TRADE)),
    Concept("command_chain", r"\bchain\s+of\s+command\b|\bwho\s+reports\s+to\s+whom\b|\breporting\s+line\b",
            "who gives orders to whom, and who answers for what", "", False, True, (MILITARY, LEARNED)),
    Concept("intel", r"\bintel\b|\bintelligence\s+(?:gathering|on|about|report)\b|\bgather(?:ing)?\s+(?:intel|intelligence|information)\b|\bsurveil\w*\b|\bstake\s*out\b",
            "quietly learn what others know: listen, ask about, watch without being seen", "to know their plans before they act",
            False, True, (UNDERWORLD, MILITARY, LEARNED)),
    Concept("checkpoint", r"\b(?:security\s+)?checkpoints?\b|\broad\s*block\b",
            "a guarded post on the road where every traveller is stopped and questioned", "so no one passes unchecked",
            True, True, (MILITARY,)),
    Concept("formation", r"\bdefensive\s+(?:formation|position|line|posture)\b|\b(?:get\s+in(?:to)?|form)\s+(?:a\s+)?(?:formation|line|wedge|column)\b|\bshield\s*wall\b|\bclose\s+ranks\b",
            "close ranks, shields up and hold the line together", "so the line does not break", True, False, (MILITARY,)),
    Concept("negotiate", r"\bnegotiat\w+\b|\bde-?escalat\w+\b|\bdiplomac\w*\b|\bparley\b|\bcut\s+a\s+deal\b|\bwork\s+out\s+a\s+deal\b",
            "parley: talk terms and find a bargain both sides can live with", "", False, False, (TRADE, LEARNED, MILITARY)),
    Concept("evacuate", r"\bevacuat\w+\b|\bget\s+(?:everyone|the\s+people|the\s+civilians|them\s+all)\s+out\b|\bclear\s+(?:the\s+)?civilians\b",
            "get the people out to safety, quickly and in good order", "so no one is caught when trouble comes", True, True, (MILITARY,)),
    Concept("overwatch", r"\boverwatch\b|\b(?:provide|give\s+me)\s+cover(?:ing\s+fire)?\b|\bcover\s+me\b|\bwatch\s+my\s+back\b|\bsniper?\b",
            "keep watch over me from a good spot, bow ready, and strike any who threaten me", "", True, True, (MILITARY,)),
    Concept("flank", r"\bflank(?:ing)?\b(?:\s+(?:them|him|her|it|the\s+\w+|left|right))?",
            "go round the side and strike where they are not looking", "", True, False, (MILITARY,)),
    Concept("rendezvous", r"\brendezvous\b|\brally\s+point\b|\bregroup\b|\bmeet\s+(?:me\s+)?back\s+at\b|\bfall\s+back\s+to\b",
            "meet again at an agreed place", "", True, True, (MILITARY,)),
    Concept("guard_post", r"\bstand\s+guard\b|\bkeep\s+(?:a\s+)?watch\b|\b(?:guard|secure|watch)\s+(?:the|this|that|our)\s+[a-z'\-]+\b|\bhold\s+(?:the|this|that|our)\s+(?:bridge|gate|door|entrance|road|pass|line|room|hall|tower|wall|camp|stairs?)\b",
            "keep watch over it and let none past", "so no one gets through", True, False, (MILITARY,)),
    Concept("attack", rf"\b(?i:attack|kill|slay|engage|neutrali[sz]e|eliminate|take\s+out|fight|strike\s+down|cut\s+down)\s+{_WHO}"
            r"|\b(?i:attack|charge)\s*(?:!|\.|$)",
            "attack", "", True, False, (MILITARY,), needs_object=True),
    Concept("follow", r"\bfollow\s+me\b|\bcome\s+with\s+me\b|\bon\s+me\b|\bfall\s+in\b|\bstay\s+close\b|\bkeep\s+up\b",
            "come along and keep close", "", True, False, ()),
    Concept("hold", r"\bwait\s+(?:here|there|for\s+me)\b|\bhold\s+(?:your\s+)?position\b|\bstay\s+(?:here|put|there|back)\b|\bstand\s+by\b",
            "stay where you are until called", "", True, False, (MILITARY,)),
    Concept("retreat", r"\bfall\s+back\b|\bretreat\b|\bwithdraw\b|\bpull\s+back\b|\bbreak\s+off\b",
            "fall back, away from the fight", "", True, False, (MILITARY,)),
    Concept("interrogate", r"\binterrogat\w+\b|\bdebrief\w*\b|\bquestion\s+(?:him|her|them|the\s+\w+)\b|\bgrill\s+(?:him|her|them)\b",
            "question them closely and get the truth out of them", "", False, True, (MILITARY, UNDERWORLD)),
    Concept("patrol", r"\bpatrol\b|\bsweep\s+(?:the|this|that)\b|\bclear\s+(?:the|this|that)\s+(?:area|room|building|house|hall|cave|camp)\b",
            "walk the ground and look for trouble", "so nothing is missed", True, False, (MILITARY,)),
    Concept("release", rf"\b(?i:let|set)\s+{_WHO}\s+(?i:go|free|loose)\b|\b(?i:release)\s+{_WHO}|\b(?i:free)\s+(?i:him|her|them|the\s+\w+)\b",
            "let them go free", "", True, False, (), needs_object=True),
)

# needs_object patterns mark their own case-insensitive parts: a name object must be capitalised
_COMPILED = [(c, re.compile(c.pattern, 0 if c.needs_object else re.IGNORECASE)) for c in CONCEPTS]

# Single modern words worth telling the NPC about even outside a known concept.
MODERN_WORDS = {
    "perimeter", "reconnaissance", "recon", "logistics", "logistic", "intel", "intelligence", "checkpoint",
    "evacuation", "evacuate", "overwatch", "rendezvous", "neutralize", "neutralise", "eliminate", "debrief",
    "surveillance", "surveil", "protocol", "protocols", "tactical", "strategic", "objective", "objectives",
    "operation", "op", "ops", "asap", "eta", "roger", "affirmative", "negative", "copy", "logistically",
    "infrastructure", "personnel", "civilians", "civilian", "deploy", "deployment", "coordinate", "coordinates",
    "escalate", "de-escalate", "deescalate", "bureaucracy", "administration", "administrative", "paperwork",
    "budget", "strategy", "tactics", "security", "sector", "unit", "units", "squad", "hq", "headquarters",
    "comms", "radio", "okay", "ok",
}
# Words here are not worth a note on their own (everyday modern speech the NPC can shrug off)
_SILENT_MODERN = {"okay", "ok", "copy", "negative", "unit", "units", "squad", "security", "objective", "operation"}

_BACKGROUND_WORDS = {
    MILITARY: r"\b(?:guard|guards|soldier|legion\w*|legate|tribune|centurion|stormcloak\w*|housecarl|captain|commander|"
              r"general|mercenar\w+|sellsword|warrior|companions?|fighter|officer|veteran|dawnguard|vigilant|blades?|"
              r"bodyguard|sentry|knight|warden|wardens|marshal|militia|penitus|oculatus|harbinger|thane)\b",
    UNDERWORLD: r"\b(?:thie(?:f|ves)|guild|assassin|brotherhood|fence|smuggler|bandit|cutpurse|spy|agent|informant|nightingale|skooma)\b",
    LEARNED: r"\b(?:mage|wizard|scholar|college|priest|priestess|alchemist|steward|court|scribe|bard|thalmor|"
             r"jarl|noble|historian|scholarly|librarian|arch-?mage|healer|emissary|diplomat)\b",
    TRADE: r"\b(?:merchant|trader|innkeeper|inn|blacksmith|smith|shop|shopkeeper|vendor|caravan|bartender|tavern|"
           r"fletcher|tanner|grocer|apothecary|farmer|miller|fisherman|hunter|courier|carriage|stable)\b",
}
_BG_RE = {k: re.compile(v, re.IGNORECASE) for k, v in _BACKGROUND_WORDS.items()}

_GRASP = {
    MILITARY: "knows such ideas from soldiering and puts them as a soldier of Skyrim would",
    UNDERWORLD: "knows watching, lookouts and quiet word-gathering from the shadows, and talks of them in thieves' terms",
    LEARNED: "follows the idea and speaks of it in a learned way",
    TRADE: "knows stock, supplies and bargaining well, and soldiering talk less",
    COMMON: "may not know the word, but grasps the gist from what else was said, or asks plainly what is meant",
}


@dataclass
class Found:
    concept: Concept
    words: str          # the player's words for it
    start: int
    end: int


def find(text: str) -> list[Found]:
    """Concepts in one line, in the order they appear, without overlaps."""
    out: list[Found] = []
    taken: list[tuple[int, int]] = []
    for concept, rx in _COMPILED:
        for m in rx.finditer(text):
            if any(m.start() < e and s < m.end() for s, e in taken):
                continue
            taken.append((m.start(), m.end()))
            out.append(Found(concept, m.group(0).strip(), m.start(), m.end()))
    out.sort(key=lambda f: f.start)
    return out


def modern_words(text: str) -> list[str]:
    """Out-of-place modern words in the line, worth a note to the NPC (everyday ones like "okay" left out)."""
    seen: list[str] = []
    for w in re.findall(r"[A-Za-z][A-Za-z\-']*", text or ""):
        lw = w.lower()
        if lw in MODERN_WORDS and lw not in _SILENT_MODERN and lw not in seen:
            seen.append(lw)
    for phrase in ("chain of command", "security checkpoint", "defensive formation", "supply distribution",
                   "intelligence gathering", "supply line", "supply chain", "rally point"):
        if phrase in (text or "").lower() and phrase not in seen:
            seen.append(phrase)
    return seen


def background(name: str, bio: str = "", is_guard: bool = False) -> str:
    """What sort of talk this NPC knows best: military, underworld, learned, trade or common."""
    if is_guard:
        return MILITARY
    text = f"{name or ''} {(bio or '')[:600]}"
    hits = {k: len(rx.findall(text)) for k, rx in _BG_RE.items()}
    # the name counts double ("Whiterun Guard", "Legate Rikke")
    for k, rx in _BG_RE.items():
        if rx.search(name or ""):
            hits[k] += 2
    best = max(hits.items(), key=lambda kv: kv[1])
    return best[0] if best[1] > 0 else COMMON


def grasp(bg: str, concept: Concept | None = None) -> str:
    if concept is not None and concept.domains and bg not in concept.domains and bg != COMMON:
        return f"follows the gist, though it is not their trade ({_GRASP[bg]})"
    return _GRASP.get(bg, _GRASP[COMMON])


def prompt_lines(npc_names: list[str], player_name: str) -> list[str]:
    """The standing rule, once per prompt: understand any words, answer in Skyrim's own."""
    names = [n for n in npc_names if n]
    if not names:
        return []
    return [
        f"{player_name} sometimes uses odd, foreign-sounding or scholarly words (\"perimeter\", \"logistics\", "
        "\"reconnaissance\", \"chain of command\"). Understand what is meant and do not reject it for the wording.",
        "Always answer in the plain speech of Skyrim, as fits who you are: never use such words yourself. "
        "A soldier knows tactics, a merchant knows supplies and bargains, common folk may need it put plainly.",
    ]


@dataclass
class Listener:
    name: str
    background: str = COMMON
    notes: list[str] = field(default_factory=list)
