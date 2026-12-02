"""The player putting a misheard place name right, out loud.

Speech recognition mangles names ("Valtheim Keep" heard as "Balltime Keep"); an NPC repeats it, and without this it
would be recorded as a place someone made up. The player can say so in their own words:

    "I didn't mean Balltime Keep, I meant V-A-L-T-H-E-I-M Keep."
    "You heard me wrong. V A L T H E I M."
    "That's not what I said, I said Valtheim Keep."
    "No, Honningbrew: H O N N I N G B R E W."

``parse`` finds the correction words, the name meant (spelled letter by letter, or said plainly after "I meant" /
"I said"), and the misheard name when the player repeats it ("I didn't mean X"). ``resolve`` turns the meant name into
a real place when the game has one (spelled names are matched more loosely: the letters are what the player meant).
The caller then records it (``place_correction``), rewrites the misheard words in this conversation's stored lines
(``utterance_correction``, raw text kept), and tells every NPC present the right name.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from livingworld.grounding.gazetteer import Gazetteer, Place, gazetteer, norm

# words that say "you got my words wrong"
_CUE = re.compile(
    r"\b(?:i\s+didn'?t\s+mean|i\s+did\s+not\s+mean|i\s+didn'?t\s+say|i\s+did\s+not\s+say|you\s+heard\s+(?:me\s+)?wrong|"
    r"you\s+misheard|you\s+mis-heard|misheard\s+me|that'?s\s+not\s+what\s+i\s+said|that\s+is\s+not\s+what\s+i\s+said|"
    r"not\s+what\s+i\s+said|wrong\s+word|i\s+meant|what\s+i\s+meant|i\s+said|let\s+me\s+spell\s+it|spelled|spelt|"
    r"spelling)\b", re.IGNORECASE)
_STRONG = re.compile(r"\b(?:didn'?t\s+mean|did\s+not\s+mean|didn'?t\s+say|did\s+not\s+say|heard\s+(?:me\s+)?wrong|"
                     r"mis-?heard|not\s+what\s+i\s+said|wrong\s+word|spell)", re.IGNORECASE)

# letter names as speech recognition writes them
_LETTER_NAMES = {
    "a": "a", "ay": "a", "bee": "b", "be": "b", "b": "b", "see": "c", "cee": "c", "sea": "c", "c": "c", "dee": "d",
    "d": "d", "e": "e", "ee": "e", "ef": "f", "eff": "f", "f": "f", "gee": "g", "g": "g", "aitch": "h", "h": "h",
    "i": "i", "eye": "i", "jay": "j", "j": "j", "kay": "k", "k": "k", "el": "l", "ell": "l", "l": "l", "em": "m",
    "m": "m", "en": "n", "n": "n", "o": "o", "oh": "o", "pee": "p", "pea": "p", "p": "p", "q": "q", "cue": "q",
    "queue": "q", "ar": "r", "are": "r", "r": "r", "es": "s", "ess": "s", "s": "s", "tee": "t", "tea": "t", "t": "t",
    "u": "u", "you": "u", "vee": "v", "v": "v", "w": "w", "double-u": "w", "ex": "x", "x": "x", "y": "y", "why": "y",
    "wye": "y", "z": "z", "zed": "z", "zee": "z",
}


@dataclass(frozen=True)
class Spoken:
    meant: str                 # the words the player meant, as they gave them ("Valtheim Keep")
    spelled: str | None        # the spelled letters, if any ("VALTHEIM")
    heard: str | None          # the misheard name, when the player repeated it ("Balltime Keep")
    clear: bool = True         # the spelling has no letter that is also a word ("see", "you"): safe on its own


# letter names that are also ordinary words: in a run they count only beside clearer letters
_AMBIGUOUS = {"be", "see", "sea", "you", "are", "why", "oh", "tea", "pea", "eye", "queue", "cue", "ex"}


def _spelled_runs(text: str) -> list[tuple[str, int, int, bool]]:
    """(letters, start, end, clear) of each run of 3+ single letters or letter names: 'V-A-L-T-H-E-I-M',
    'v a l t', 'V. A. L.', 'vee ay el tee'. ``clear``: no member is also an ordinary word ("see", "you")."""
    toks = [(m.group(0), m.start(), m.end()) for m in re.finditer(r"[A-Za-z]+(?:-[uU])?", text)]
    runs, cur = [], []
    for word, s, e in toks:
        w = word.lower()
        letter = _LETTER_NAMES.get(w) if (len(word) == 1 or w in _LETTER_NAMES) else None
        if letter is None:
            _close(cur, runs)
            cur = []
            continue
        cur.append((letter, s, e, len(word) == 1 or w not in _AMBIGUOUS))
    _close(cur, runs)
    return runs


def _close(cur, runs) -> None:
    # trim ordinary words off the ends ("you heard me wrong. vee ay el ..." should not start with "you")
    while cur and not cur[0][3]:
        cur = cur[1:]
    while cur and not cur[-1][3]:
        cur = cur[:-1]
    # a run counts when it is 3+ letters and mostly clear letters (so "you are a" alone is not spelling)
    if len(cur) >= 3:
        clear = sum(1 for c in cur if c[3])
        if clear >= max(3, -(-len(cur) * 3 // 4)):
            runs.append(("".join(c[0] for c in cur), cur[0][1], cur[-1][2], clear == len(cur)))


def _name_after(text: str, pos: int) -> str:
    """The capitalised words (or the next few words) right after ``pos``: 'I meant Valtheim Keep.' -> 'Valtheim Keep'."""
    rest = text[pos:]
    rest = re.sub(r"^\s*(?:,|:|-)?\s*(?:was\s+|is\s+|it'?s\s+|the\s+)?", "", rest, flags=re.IGNORECASE)
    m = re.match(r"((?:[A-Z][\w'\-]*)(?:\s+(?:of\s+|and\s+|the\s+)?[A-Z][\w'\-]*)*)", rest)
    if m:
        return m.group(1).strip()
    m = re.match(r"([\w'\-]+(?:\s+[\w'\-]+){0,2})", rest)
    return m.group(1).strip() if m else ""


def parse(text: str, expecting: bool = False) -> Spoken | None:
    """The correction in a player line, or None when the line is not one. ``expecting``: the game just asked the
    player whether they meant a place, so a bare spelling ("V A L T H E I M") is an answer too."""
    if not text:
        return None
    runs = _spelled_runs(text)
    cued = bool(_CUE.search(text)) or bool(re.match(r"\s*(?:no|nope|wrong|not\s+quite)\b", text, re.IGNORECASE))
    if not cued and not (runs and expecting):
        return None
    heard = None
    m = re.search(r"\b(?:didn'?t|did\s+not)\s+(?:mean|say)\s+(?:the\s+)?([A-Z][\w'\-]*(?:\s+[A-Z][\w'\-]*)*)", text)
    if m:
        heard = m.group(1).strip()
    if runs:
        letters, start, end, clear = runs[-1]
        word = letters.capitalize()
        tail = re.match(r"\s*[,.]?\s*((?:[A-Z][\w'\-]*|keep|towers?|mine|cave|hall|inn|fort|barrow|farm|camp|mill|"
                        r"meadery|tavern|manor|house|ruins?|pass|hold)(?:\s+(?:[A-Z][\w'\-]*|keep|towers?|hall|inn))?)",
                        text[end:], re.IGNORECASE)
        meant = f"{word} {tail.group(1).title()}" if tail else word
        return Spoken(meant.strip(), letters.upper(), heard, clear)
    if not _CUE.search(text):
        return None
    if not _STRONG.search(text) and not re.search(r"\b(?:i\s+meant|i\s+said)\b", text, re.IGNORECASE):
        return None
    m = None
    for m in re.finditer(r"\b(?:i\s+meant|meant|i\s+said|i\s+was\s+saying|it'?s)\b", text, re.IGNORECASE):
        pass
    if m is None:
        return None
    meant = _name_after(text, m.end())
    if not meant or (heard and norm(meant) == norm(heard)):
        return None
    return Spoken(meant, None, heard)


def resolve(spoken: Spoken, g: Gazetteer | None = None) -> Place | None:
    """The real place the player meant, if the game has one."""
    from livingworld.grounding import detect
    g = g or gazetteer()
    tries = [spoken.meant]
    if spoken.spelled:
        tries.append(spoken.spelled.capitalize())
    for t in tries:
        found = g.find(t)
        if found:
            return found[0]
    for t in tries:
        near = detect._near(t, g)
        if near is not None:
            return near
    if spoken.spelled:   # the spelled letters are the word itself: any real place that starts with it
        want = spoken.spelled.lower()
        best = None
        for key, bucket in g.places.items():
            if re.sub(r"[^a-z]", "", key).startswith(want) and (best is None or len(key) < len(norm(best.name))):
                best = bucket[0]
        return best
    return None
