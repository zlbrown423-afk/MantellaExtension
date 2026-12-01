"""What the player is asking for: a small, rule-based representation of one line's intent.

"Have Lydia establish a perimeter around the entrance." becomes
    Intent(kind="command", targets=["Lydia"], action="perimeter",
           gloss="set a guard around it and watch every way in", location="the entrance",
           objective="so none get in or out unseen", consequential=True)

A line can hold several orders ("Lydia, hold the bridge while Faendal scouts ahead"); each is a ``Part``.
Nothing here makes anything happen in the game: the parts become a short note so the NPC understands the
instruction, and ``safeguard`` decides whether it is clear enough to act on.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from livingworld.speech import vocabulary
from livingworld.speech.normalize import Person

COMMAND, QUESTION, STATEMENT = "command", "question", "statement"

_IMPERATIVE = {
    "establish", "set", "form", "secure", "hold", "guard", "watch", "scout", "recon", "go", "head", "move", "get",
    "bring", "take", "give", "follow", "wait", "stay", "stand", "attack", "kill", "slay", "engage", "flank", "cover",
    "fall", "retreat", "pull", "withdraw", "patrol", "sweep", "clear", "check", "search", "find", "gather", "collect",
    "distribute", "hand", "evacuate", "negotiate", "talk", "speak", "question", "interrogate", "keep", "make", "help",
    "protect", "defend", "fight", "run", "come", "meet", "regroup", "rally", "stop", "halt", "open", "close", "lock",
    "put", "drop", "pick", "fetch", "carry", "lead", "show", "ask", "release", "free", "let", "charge", "eliminate",
    "neutralize", "neutralise", "deploy", "station", "post", "escort", "track", "spy", "listen", "sneak", "draw",
    "light", "burn", "barricade", "block", "seal", "organize", "organise", "coordinate", "report", "tell", "send",
}
_REQUEST = re.compile(
    r"^\s*(?:please\s+|now\s+|okay\s+|ok\s+|alright\s+|right\s+|quick(?:ly)?\s*,?\s+)*"
    r"(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?|i\s+(?:need|want)\s+you\s+(?:two\s+|all\s+)?to\s+|"
    r"you\s+(?:should|must|need\s+to|have\s+to|go)\s+|i\s+want\s+(?:you\s+)?|let'?s\s+|go\s+and\s+)",
    re.IGNORECASE)
_DELEGATE = re.compile(r"\b(?:have|get|tell|order|ask|make|send|let)\s+(?P<who>[A-Z][\w'\-]*(?:\s*(?:,|and)\s*[A-Z][\w'\-]*)*"
                       r"|him|her|them|everyone|everybody)\s+(?:to\s+)?", re.IGNORECASE)
_EVERYONE = re.compile(r"\b(?:everyone|everybody|all\s+of\s+you|you\s+all|both\s+of\s+you|you\s+two|you\s+lot|y'?all)\b",
                       re.IGNORECASE)
_LOCATION = re.compile(
    r"\b(?:around|at|by|near|outside|inside|behind|beside|in\s+front\s+of|over|to|toward|towards|on|across|along|into|"
    r"from|up|down|past|through)\s+(?P<loc>(?:the|that|this|those|these|our|my|your|his|her)\s+[a-z'\-]+(?:\s+(?:gate|door|"
    r"entrance|bridge|road|tower|wall|hall|camp|room|cave|stairs|pass|ridge|hill|river|line|post|house|keep|barracks|farm|"
    r"mine|mill|square|market|stables|docks|inn)s?)?|[A-Z][a-z'\-]+(?:\s+[A-Z][a-z'\-]+)*)")
_OBJECTIVE = re.compile(r"\b(?:so\s+that|so|in\s+order\s+to|to\s+make\s+sure|to\s+keep|to\s+stop|to\s+protect)\s+(?P<obj>[^.,;!?]+)",
                        re.IGNORECASE)
_SPLIT = re.compile(r"\s*(?:;|\bwhile\b|\band\s+then\b|,?\s+then\b|\.\s+)\s*", re.IGNORECASE)
_SARCASM = re.compile(
    r"\byeah,?\s+right\b|\boh,?\s+(?:great|sure|wonderful|brilliant|perfect|lovely|fantastic)\b|\bsure,?\s+why\s+not\b|"
    r"\bwhat\s+could\s+(?:possibly\s+)?go\s+wrong\b|\b(?:brilliant|great|genius|wonderful)\s+idea\b(?!\s*[,.]?\s*(?:let'?s|do\s+it))|"
    r"\bas\s+if\b|\breal(?:ly)?\s+smart\b|\bbecause\s+that\s+(?:worked|went)\s+so\s+well\b|/s\b|\bnot\b\s*[.!]?\s*$",
    re.IGNORECASE)
_DISCOURSE = re.compile(r"^(?:(?:oh|ah|well|great|sure|yeah|fine|right|okay|ok|alright|so|now|hey|look|listen|go\s+ahead\s+and|"
                        r"just)\b[\s,!.]*)+", re.IGNORECASE)
_NOT_A_NAME = {"Yes", "No", "Well", "Look", "Listen", "Please", "Fine", "Right", "Okay", "Ok", "Sure", "Now", "Then", "So",
               "And", "But", "Oh", "Ah", "Hey", "Alright", "Great", "Good", "Thanks", "Sorry", "Wait", "Stop", "Quick",
               "Quickly", "Again", "Honestly", "Seriously", "Besides", "Also", "Anyway", "Indeed", "Aye", "Nay", "Gods",
               "Shor", "Talos", "Damn", "Fine", "First", "Second", "Next", "Afterwards", "Later", "Tomorrow", "Today",
               "Tonight", "Here", "There", "Careful", "Easy", "Remember", "Note", "Friend", "Friends", "Folks"}
_WH = re.compile(r"^\s*(?:who|what|where|when|why|how|which|whose|is|are|was|were|do|does|did|have|has|had|should|shall|"
                 r"may|might|am)\b", re.IGNORECASE)


@dataclass
class Part:
    text: str
    kind: str = STATEMENT
    targets: list[str] = field(default_factory=list)
    target_words: str = ""          # how the player named them ("Lydia", "her", "you", "everyone")
    action: str | None = None       # concept key
    action_words: str = ""
    gloss: str = ""
    location: str | None = None
    objective: str = ""
    consequential: bool = False
    ambiguities: list[str] = field(default_factory=list)


@dataclass
class Intent:
    kind: str
    parts: list[Part] = field(default_factory=list)
    modern_terms: list[str] = field(default_factory=list)
    sarcasm: bool = False

    @property
    def consequential(self) -> bool:
        return any(p.consequential for p in self.parts)

    @property
    def targets(self) -> list[str]:
        out: list[str] = []
        for p in self.parts:
            out += [t for t in p.targets if t not in out]
        return out

    def as_dict(self) -> dict:
        d = asdict(self)
        d["consequential"] = self.consequential
        return d


def interpret(text: str, people: list[Person], player_name: str = "The player") -> Intent:
    """One line -> Intent. ``people`` are the NPCs in the conversation."""
    text = (text or "").strip()
    modern = vocabulary.modern_words(text)
    sarcasm = bool(_SARCASM.search(text))
    chunks = [c.strip(" ,") for c in _SPLIT.split(text) if c and c.strip(" ,")]
    parts: list[Part] = []
    last_targets: list[str] = []
    for chunk in chunks or [text]:
        part = _part(chunk, people)
        if part.kind == COMMAND and not part.targets and last_targets and not part.target_words:
            part.targets = list(last_targets)          # "Lydia, hold the bridge and then scout ahead"
            part.ambiguities = [a for a in part.ambiguities if not a.startswith("who")]
        if part.targets:
            last_targets = part.targets
        parts.append(part)
    kinds = {p.kind for p in parts}
    kind = COMMAND if COMMAND in kinds else QUESTION if QUESTION in kinds else STATEMENT
    if kind != COMMAND:
        for p in parts:
            p.consequential = False
    if sarcasm:
        for p in parts:
            if p.consequential:
                p.ambiguities.append("sarcasm: said mockingly, may not be meant")
    return Intent(kind, parts, modern, sarcasm)


def _part(chunk: str, people: list[Person]) -> Part:
    part = Part(chunk)
    names = {p.name: p for p in people}
    first_names = {p.name.split()[0]: p.name for p in people if p.name}
    body = _DISCOURSE.sub("", chunk, count=1) or chunk
    # vocative: "Lydia, ...", "Lydia and Faendal, ..."
    voc = re.match(r"^\s*(?:(?:hey|oi|okay|ok|right|alright)\s*,?\s+)?(?P<who>[A-Z][\w'\-]*(?:\s+[A-Z][\w'\-]*)?"
                   r"(?:\s*(?:,|and)\s*[A-Z][\w'\-]*(?:\s+[A-Z][\w'\-]*)?)*)\s*[,:]\s*(?P<rest>.+)$", body)
    if voc:
        words = voc.group("who")
        who = _resolve_names(words, names, first_names)
        if who:
            part.targets, part.target_words, body = who, words, voc.group("rest")
        elif _EVERYONE.fullmatch(words.strip()) or words.strip().lower() in ("everyone", "everybody", "all"):
            part.targets, part.target_words, body = [p.name for p in people], words, voc.group("rest")
        elif words.split()[0] not in _NOT_A_NAME:
            # someone named who is not in the conversation (or a misheard name): the order has no clear target
            part.target_words, body = words, voc.group("rest")
            part.ambiguities.append(f'who: "{words}" is not anyone in the conversation')
    if not part.targets:
        # "... while Faendal scouts ahead", "Faendal should scout ahead": a name, then what they are to do
        third = re.match(r"^\s*(?P<who>[A-Z][\w'\-]*)\s+(?:should\s+|will\s+|can\s+|must\s+|to\s+|is\s+to\s+|needs\s+to\s+)?"
                         r"(?P<verb>[a-z]+)\b", body)
        if third:
            who = _resolve_names(third.group("who"), names, first_names)
            verb = third.group("verb")
            stem = verb[:-2] if verb.endswith("es") and verb[:-2] in _IMPERATIVE else verb[:-1] if verb.endswith("s") else verb
            if who and (stem in _IMPERATIVE or verb in _IMPERATIVE):
                rest = body[third.end("verb"):]
                part.targets, part.target_words, body = who, third.group("who"), (stem if stem in _IMPERATIVE else verb) + rest
                part.kind = COMMAND
    body = _DISCOURSE.sub("", body, count=1) or body
    dele = _DELEGATE.search(body)
    if dele and (not part.targets or dele.start() == 0):
        words = dele.group("who")
        resolved = _resolve_names(words, names, first_names) if words[:1].isupper() else _pronoun(words, people)
        if resolved is not None:
            part.targets, part.target_words = resolved, words
            body = body[:dele.start()] + body[dele.end():]
            part.kind = COMMAND
        elif words.lower() in ("him", "her", "them"):
            part.target_words = words
            part.ambiguities.append(f'who: not clear who "{words}" means here')
            body = body[:dele.start()] + body[dele.end():]
            part.kind = COMMAND
    found = vocabulary.find(body)
    stripped = _REQUEST.sub("", body, count=1)
    first = (re.findall(r"[A-Za-z']+", stripped) or [""])[0].lower()
    is_request = bool(_REQUEST.match(body))
    if part.kind != COMMAND:
        if first in _IMPERATIVE or is_request or (found and (part.targets or first in _IMPERATIVE)):
            part.kind = COMMAND
        elif body.rstrip().endswith("?") or _WH.match(body):
            part.kind = QUESTION
    if part.kind == QUESTION and is_request:
        part.kind = COMMAND           # "Can you guard the door?" is an order, politely put
    if found:
        f = found[0]
        part.action, part.action_words, part.gloss = f.concept.key, f.words, f.concept.gloss
        part.objective = f.concept.objective
        part.consequential = f.concept.consequential and part.kind == COMMAND
    elif part.kind == COMMAND and first in _IMPERATIVE:
        part.action_words = first
    loc = _LOCATION.search(body)
    if not loc and part.action_words:
        # "hold the bridge", "guard the gate": the place is the object of the order
        loc = re.search(r"\b(?P<loc>(?:the|that|this|our)\s+[a-z'\-]+)\s*$", part.action_words, re.IGNORECASE)
    if loc:
        place = loc.group("loc").strip()
        if not (place.split()[0] in names or place in first_names):
            part.location = place
    obj = _OBJECTIVE.search(body)
    if obj and part.kind == COMMAND:
        part.objective = obj.group(0).strip()
    if part.kind == COMMAND and not part.targets:
        if _EVERYONE.search(body):
            part.targets, part.target_words = [p.name for p in people], "everyone"
        elif len(people) == 1 and not part.target_words:
            part.targets, part.target_words = [people[0].name], "you"
        elif len(people) > 1 and part.consequential and not part.target_words:
            part.ambiguities.append("who: several people are here and the order names none of them")
    return part


def _resolve_names(words: str, names: dict, first_names: dict) -> list[str] | None:
    out: list[str] = []
    for w in re.split(r"\s*(?:,|\band\b)\s*", words):
        w = w.strip()
        if not w:
            continue
        if w in names:
            out.append(w)
        elif w in first_names:
            out.append(first_names[w])
        elif w.split()[0] in first_names:
            out.append(first_names[w.split()[0]])
        else:
            return None
    return out or None


def _pronoun(word: str, people: list[Person]) -> list[str] | None:
    w = word.lower()
    if w in ("everyone", "everybody"):
        return [p.name for p in people] or None
    if w == "them":
        return [p.name for p in people] if len(people) == 2 else None
    want = {"him": "male", "her": "female"}.get(w)
    if want is None:
        return None
    match = [p.name for p in people if (p.gender or "").lower() == want]
    return match if len(match) == 1 else None
