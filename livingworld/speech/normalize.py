"""Context-aware correction of one transcribed player line, without an LLM.

``normalize(raw, ctx)`` returns a ``Normalized``: the raw transcript (never changed), the corrected text the
NPCs hear, and each correction with its confidence, reason and the context that supported it.

Sources of a correction, most trusted first:

1. Known mishearings (``hearing.MISHEARD`` + ``lexicon.GAME_TERMS``): "white run" -> "Whiterun". A
   multi-word pattern is trusted on its own; a one-word one ("Gertrude" -> "Gerdur") only when the name
   it points to is in context (in the scene, said recently, a lead, the place here).
2. Names in context: words that sound like someone in the scene, someone named in the last few lines,
   a lead, an objective, the location, or a worn item or spell.
3. The wider catalogue (every named Skyrim NPC, map-marker places, holds, factions, titles): a two- or
   three-word name close enough in spelling and sound ("Devlin Malory" -> "Delvin Mallory").

Safety rules:
- A real English word is never rewritten into a name ("vault", "mortal", "solitude"), at most noted.
- Nothing is rewritten below ``APPLY`` confidence; between ``NOTE`` and ``APPLY`` it is only noted for
  the NPC as a possible mishearing (the existing hearing note does the same for known mishearings).
- Grammar, homophones (their/there, knight/night), slang and profanity are left as spoken.
"""
from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass, field
from typing import Iterable

from livingworld.dialogue import hearing
from livingworld.speech import lexicon, terms
from livingworld.speech.quality import SttSignal, quality as stt_quality

APPLY = 0.8     # at or above: the NPC hears the corrected word
NOTE = 0.55     # at or above (below APPLY): the NPC gets a "may be" note; the words stay as heard

# where a name in context came from, and how much that lifts a sound-alike match
SCENE, RECENT, LEAD, OBJECTIVE, LOCATION, EQUIPMENT, CATALOG, KNOWN = (
    "in the conversation", "named in recent dialogue", "a lead the player is following", "a current objective",
    "the current location", "equipment or spells in the scene", "known Skyrim name", "known mishearing")
SURE = "always-corrected word"   # speech/terms.py: built-in list + the player's words file
_BOOST = {SCENE: 0.12, LEAD: 0.1, OBJECTIVE: 0.1, RECENT: 0.08, LOCATION: 0.08, EQUIPMENT: 0.06}


@dataclass
class Person:
    name: str
    gender: str | None = None     # "male" / "female" / None
    bio: str = ""
    is_guard: bool = False


@dataclass
class SpeechContext:
    player_name: str = "The player"
    people: list[Person] = field(default_factory=list)     # NPCs in the conversation
    location: str = ""
    recent: list[str] = field(default_factory=list)        # the last few lines, oldest first
    leads: list[str] = field(default_factory=list)
    objectives: list[str] = field(default_factory=list)
    terms: list[str] = field(default_factory=list)         # worn items, weapons, spells
    from_mic: bool = True

    def names(self) -> dict[str, tuple[str, str]]:
        """normalized name -> (name as written, where it comes from). Full names and their parts."""
        out: dict[str, tuple[str, str]] = {}

        def add(name: str, source: str) -> None:
            name = (name or "").strip()
            if not name:
                return
            key = lexicon.norm(name)
            if len(key) >= 3:
                out.setdefault(key, (name, source))
            parts = re.findall(r"[A-Za-z][A-Za-z'\-]*", name)
            if len(parts) > 1:
                for p in parts:
                    if len(p) >= 4 and not lexicon.is_common(p):
                        out.setdefault(lexicon.norm(p), (p, source))

        for p in self.people:
            add(p.name, SCENE)
        for n in self.leads:
            add(n, LEAD)
        for line in self.objectives:
            for n in _proper_names(line):
                add(n, OBJECTIVE)
        add(self.location, LOCATION)
        for n in _proper_names(self.location):
            add(n, LOCATION)
        for line in self.recent[-8:]:
            for n in _proper_names(line):
                add(n, RECENT)
        for t in self.terms:
            for n in _proper_names(t):
                add(n, EQUIPMENT)
        return out


@dataclass
class Correction:
    heard: str
    meant: str
    start: int
    end: int
    confidence: float
    reason: str
    context: str            # which context supported it (SCENE, RECENT, CATALOG, KNOWN, ...)
    applied: bool = False


@dataclass
class Normalized:
    raw: str
    text: str                                   # what the NPCs hear
    corrections: list[Correction] = field(default_factory=list)
    stt_quality: float = 1.0
    stt_reasons: list[str] = field(default_factory=list)
    confidence: float = 1.0
    tier: str = "high"                          # high / moderate / low
    context_used: dict = field(default_factory=dict)
    at: float = field(default_factory=time.time)

    @property
    def changed(self) -> bool:
        return self.text != self.raw

    def applied(self) -> list[Correction]:
        return [c for c in self.corrections if c.applied]

    def noted(self) -> list[Correction]:
        return [c for c in self.corrections if not c.applied]

    def as_dict(self) -> dict:
        d = asdict(self)
        d["changed"] = self.changed
        return d


def tier_of(confidence: float) -> str:
    if confidence >= APPLY:
        return "high"
    if confidence >= 0.5:
        return "moderate"
    return "low"


def normalize(raw: str, ctx: SpeechContext | None = None, signal: SttSignal | None = None,
              rewrite: bool = True) -> Normalized:
    """Correct one player line. ``rewrite=False`` finds and scores corrections but applies none."""
    ctx = ctx or SpeechContext()
    raw = raw or ""
    if not raw.strip():
        return Normalized(raw, raw, stt_quality=1.0)
    names = ctx.names()
    found: list[Correction] = []
    taken: list[tuple[int, int]] = []
    known = _known_mishearings(raw, names, [])
    strong = [c for c in known if c.confidence >= APPLY]       # "stain of white run": the longer fix wins
    taken += [(c.start, c.end) for c in strong]
    found += strong + _sure_words(raw, taken)                  # then the always-corrected words
    for c in known:
        if c.confidence < APPLY and not any(c.start < e and s < c.end for s, e in taken):
            taken.append((c.start, c.end))
            found.append(c)
    found += _sound_alikes(raw, names, taken)
    for c in found:
        c.applied = rewrite and c.confidence >= APPLY
    found = [c for c in found if c.applied or c.confidence >= NOTE]
    text = _apply(raw, [c for c in found if c.applied])
    q, why = stt_quality(text, signal if ctx.from_mic else None, known=set(names), from_mic=ctx.from_mic)
    conf = min([q] + [c.confidence for c in found if c.applied])
    used = {
        "people": [p.name for p in ctx.people], "location": ctx.location, "leads": list(ctx.leads),
        "objectives": list(ctx.objectives), "recent_names": sorted({n for k, (n, s) in names.items() if s == RECENT}),
        "terms": list(ctx.terms)[:12], "from_mic": ctx.from_mic,
    }
    if signal is not None:
        used["stt_signal"] = signal.as_dict()
    found.sort(key=lambda c: c.start)
    return Normalized(raw, text, found, round(q, 3), why, round(conf, 3), tier_of(conf), used)


# ---- sure words (always corrected) ----

def _sure_words(text: str, taken: list[tuple[int, int]]) -> list[Correction]:
    if not terms.sure_enabled():
        return []
    out = []
    for h in terms.words().sure_hits(text):
        if any(h.start < e and s < h.end for s, e in taken):
            continue
        taken.append((h.start, h.end))
        out.append(Correction(h.heard, h.meant, h.start, h.end, 0.97,
                              f'"{h.heard}" is always "{h.meant.strip()}"', SURE))
    return out


# ---- known mishearings ----

_KNOWN = [(re.compile(p, re.IGNORECASE), meant) for p, meant in lexicon.GAME_TERMS]


def _known_mishearings(text: str, names: dict[str, tuple[str, str]], taken: list[tuple[int, int]]) -> list[Correction]:
    out: list[Correction] = []
    # hearing.matches gives (heard, meant, bare) for its own table; find each span in order
    pos = 0
    for heard, meant, bare in hearing.matches(text):
        i = text.lower().find(heard.lower(), pos)
        if i < 0:
            i = text.lower().find(heard.lower())
        if i < 0:
            continue
        pos = i + len(heard)
        if lexicon.norm(bare) in lexicon.norm(heard):
            continue   # "the Greybeards": said right, the pattern only took a word with it
        out.append(_score_known(text, heard, meant, bare, i, i + len(heard), names))
    for rx, meant in _KNOWN:
        for m in rx.finditer(text):
            heard = m.group(0)
            if lexicon.norm(heard) == lexicon.norm(meant):
                continue
            out.append(_score_known(text, heard, meant, meant, m.start(), m.end(), names))
    kept: list[Correction] = []
    for c in sorted(out, key=lambda c: (-(c.end - c.start), c.start)):
        if any(c.start < e and s < c.end for s, e in taken):
            continue
        taken.append((c.start, c.end))
        kept.append(c)
    return kept


def _score_known(text: str, heard: str, meant: str, bare: str, start: int, end: int,
                 names: dict[str, tuple[str, str]]) -> Correction:
    multi = len(heard.split()) > 1
    in_ctx = names.get(lexicon.norm(bare))
    # "named vault" -> "named Vald": the pattern needs a context word, which only hints at the name
    hint_only = bare != meant and len(meant.split()) > 1 and meant.split()[0].lower() == heard.split()[0].lower()
    if meant.startswith("thane of") or (multi and not hint_only):
        conf, why = 0.9, f'"{heard}" is a known mishearing of "{meant}"'
    elif hint_only:
        conf, why = 0.75, f'"{heard}" may be "{meant}"'
    else:
        conf, why = 0.7, f'"{heard}" is often a mishearing of "{bare}"'
    if multi and not meant.startswith("thane of") and meant not in lexicon.SURE_TERMS and all(lexicon.is_common(w) for w in _WORD.findall(heard)):
        # "river would", "sole gems": every word is real English, so the line may mean just that. Only a
        # place written with capitals or after "to" / "from" ... (or one in context) is rewritten; else a note.
        entry = lexicon.catalog().exact(bare)
        if not (entry is not None and entry.kind == lexicon.PLACE and _place_frame(text, start, _WORD.findall(heard))):
            conf = min(conf, 0.75)
    if in_ctx is not None:
        conf = min(0.97, conf + 0.2)
        why += f"; {in_ctx[0]} is {in_ctx[1]}"
    if not multi and lexicon.is_common(heard) and in_ctx is None:
        conf = min(conf, 0.6)
    return Correction(heard, meant, start, end, round(conf, 3), why, in_ctx[1] if in_ctx else KNOWN)


# ---- sound-alike names ----

_WORD = re.compile(r"[A-Za-z][A-Za-z'\-]*")


def _sound_alikes(text: str, names: dict[str, tuple[str, str]], taken: list[tuple[int, int]]) -> list[Correction]:
    words = list(_WORD.finditer(text))
    cat = lexicon.catalog()
    out: list[Correction] = []
    for size in (3, 2, 1):
        for i in range(len(words) - size + 1):
            span = words[i:i + size]
            start, end = span[0].start(), span[-1].end()
            if any(start < e and s < end for s, e in taken):
                continue
            heard = text[start:end]
            heard_core = re.sub(r"'s$", "", heard)
            toks = [w.group(0) for w in span]
            key = lexicon.norm(heard_core)
            known = names.get(key) or ((cat.exact(heard_core).name, CATALOG) if cat.exact(heard_core) else None)
            if known is None and all(lexicon.is_common(t) for t in toks) and size > 1 \
                    and not (size == 2 and _place_frame(text, start, toks)):
                continue
            if size == 1 and (len(key) < 4 or heard_core.lower() in _NEVER):
                continue
            if size > 1 and known is None and any(lexicon.norm(t) in names or cat.exact(t) is not None for t in toks):
                continue   # "Dragonsreach and": one of the words is already a name said right
            if known is not None:
                if size > 1 and len(_WORD.findall(known[0])) != size:
                    # the right sounds, split up: "Dawn Star" -> "Dawnstar", "Wind helm" -> "Windhelm"
                    taken.append((start, end))
                    out.append(Correction(heard_core, known[0], start, start + len(heard_core), 0.9,
                                          f'"{heard_core}" is {known[0]} written apart', known[1]))
                elif size > 1 or key in names:
                    taken.append((start, end))     # said right: leave it, and its words, alone
                continue
            best = _best_in_context(heard_core, size, names)
            c = None
            if best is not None:
                name, source, score = best
                conf = score + _BOOST.get(source, 0.0)
                if size == 1 and lexicon.is_common(heard_core):
                    # a real word is never rewritten, and only a very close one is worth a note ("vault"/"Vald")
                    conf = min(conf, 0.6) if score >= 0.85 else 0.0
                c = Correction(heard_core, name, start, start + len(heard_core), round(min(conf, 0.97), 3),
                               f'"{heard_core}" sounds like {name} ({score:.2f})', source)
            elif size == 2 and _place_frame(text, start, toks) and (place := _joined_place(heard_core, names, cat)):
                name, source, score = place
                c = Correction(heard_core, name, start, start + len(heard_core), round(min(score + _BOOST.get(source, 0.0), 0.95), 3),
                               f'"{heard_core}" sounds like the place {name} ({score:.2f})', source)
            if c is None and (size > 1 or not lexicon.is_common(heard_core)):
                hit = cat.best(heard_core, size, cutoff=0.82 if size > 1 else 0.86)
                if hit is not None:
                    entry, score = hit
                    conf = score - (0.0 if size > 1 else 0.2)
                    c = Correction(heard_core, entry.name, start, start + len(heard_core), round(conf, 3),
                                   f'"{heard_core}" sounds like the {entry.kind} {entry.name} ({score:.2f})', CATALOG)
            if c is not None and c.confidence >= NOTE and lexicon.norm(c.heard) != lexicon.norm(c.meant):
                taken.append((start, end))
                out.append(c)
    return out


_PLACE_PREP = re.compile(r"\b(?:to|in|at|from|near|toward|towards|outside|into|through|past|of)\s+$", re.IGNORECASE)


def _place_frame(text: str, start: int, toks: list[str]) -> bool:
    """Words that may be one place name split in two: written with capitals, or after "to", "in", "near"..."""
    return all(t[:1].isupper() for t in toks) or bool(_PLACE_PREP.search(text[:start]))


def _joined_place(heard: str, names: dict[str, tuple[str, str]], cat) -> tuple[str, str, float] | None:
    """A one-word place (in context first, then the catalogue) that two heard words run together sound like."""
    best: tuple[str, str, float] | None = None
    for key, (name, source) in names.items():
        if source == LOCATION and len(_WORD.findall(name)) == 1:
            sc = lexicon.similarity(heard, name)
            if sc >= 0.78 and (best is None or sc > best[2]):
                best = (name, source, sc)
    if best is None:
        hit = cat.best(heard, 1, cutoff=0.78)
        if hit is not None and hit[0].kind == lexicon.PLACE:
            best = (hit[0].name, CATALOG, hit[1] - 0.04)
    return best


_NEVER = {"debug", "okay", "yeah", "yes", "nope", "hmm", "huh", "uh", "um", "fuck", "fucking", "shit", "damn",
          "bloody", "bastard", "hell", "piss", "crap", "arse", "ass"}


def _best_in_context(heard: str, size: int, names: dict[str, tuple[str, str]]) -> tuple[str, str, float] | None:
    best: tuple[str, str, float] | None = None
    for key, (name, source) in names.items():
        n_words = len(_WORD.findall(name))
        if n_words != size:
            continue
        s = lexicon.similarity(heard, name)
        if s >= 0.72 and (best is None or s > best[2]):
            best = (name, source, s)
    return best


def _apply(text: str, corrections: Iterable[Correction]) -> str:
    out = text
    for c in sorted(corrections, key=lambda c: c.start, reverse=True):
        out = out[:c.start] + c.meant + out[c.end:]
    return out


_PROPER = re.compile(r"\b[A-Z][a-z'\-]+(?:\s+(?:of\s+|the\s+)?[A-Z][a-z'\-]+)*")
_STOP_CAPS = {"I", "I'm", "I'll", "I've", "I'd", "The", "A", "An", "And", "But", "Or", "So", "If", "You", "We",
              "He", "She", "They", "It", "This", "That", "What", "Why", "How", "Who", "Where", "When", "Yes", "No",
              "Well", "Oh", "Ah", "My", "Your", "Our", "Their", "His", "Her", "Its", "Do", "Don't", "Is", "Are"}


def _proper_names(line: str) -> list[str]:
    """Capitalised names in a line ("Delvin Mallory", "Valtheim Towers"), sentence-start words left out."""
    out = []
    for m in _PROPER.finditer(line or ""):
        name = m.group(0)
        first = name.split()[0]
        if first in _STOP_CAPS:
            rest = name.split(None, 1)
            if len(rest) < 2:
                continue
            name = rest[1]
        if len(name) >= 3:
            out.append(name)
    return out
