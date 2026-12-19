"""Skyrim words that speech-to-text keeps getting wrong, Whisper priming, and modern words NPCs should not use.

Three lists, all extendable from one plain text file the player can edit (``words.txt`` next to the speech
audit logs, ``data/livingworld/speech/words.txt``; ``MANTELLA_LW_SPEECH_WORDS`` names another file):

- **Sure words** (``heard = Meant``): rewritten every time, whatever the context. Each pattern is specific
  enough that it is never the player's real words ("yarl" -> "Jarl", "dragons reach" -> "Dragonsreach",
  "rifton" -> "Riften", "Baalgruf" -> "Balgruuf"). Used by ``normalize`` before every other correction, so
  NPCs, the transcript, memories and summaries get the right word. Off: ``MANTELLA_LW_SURE_WORDS=0``.
- **Priming words** (a bare word or name on its own line): added to the hint Whisper gets before each turn
  ("This is a conversation with Lydia in Whiterun. Jarl, Dragonsreach, Riften, ..."), which makes Whisper
  spell them right in the first place. The echo guard (``audio/prompt_echo.py``) drops the list if Whisper
  writes it back on silence. Off: ``MANTELLA_LW_SPEECH_PRIME=0``.
- **Period words** (``!modern = replacement``): words too modern for Skyrim ("okay", "mission", "teamwork",
  "intel") swapped for Skyrim ones in what NPCs say (voice, subtitles, transcript) and in new summaries, and
  named in the prompt so the model avoids them. ``!word =`` with nothing after it drops the word.
  Off: ``MANTELLA_LW_PERIOD_WORDS=0``.

The built-in lists below always apply; the file adds to them (a file line with the same heard words wins).
The file is read again when it changes, so edits apply from the next line spoken.
"""
from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass, field

SURE_ENV = "MANTELLA_LW_SURE_WORDS"
PRIME_ENV = "MANTELLA_LW_SPEECH_PRIME"
PERIOD_ENV = "MANTELLA_LW_PERIOD_WORDS"
FILE_ENV = "MANTELLA_LW_SPEECH_WORDS"
_OFF = {"0", "false", "no", "off"}

MAX_PRIME = 40        # Whisper reads at most ~224 prompt tokens; the hint itself takes some
_SFX = r"(?P<sfx>'s|s')?"   # possessive kept: "the yarl's guard" -> "the Jarl's guard"


def _on(env: str) -> bool:
    return os.environ.get(env, "").strip().lower() not in _OFF


def sure_enabled() -> bool:
    return _on(SURE_ENV)


def prime_enabled() -> bool:
    return _on(PRIME_ENV)


def period_enabled() -> bool:
    return _on(PERIOD_ENV)


# ---- built-in sure words: (regex, meant). Case-insensitive, whole words. Found in the 2026-12-19 audit of
# ZacharyLex1 (player lines): yarl x115, rifton x80, "dragons reach", Balgriffe/Borgriff, Tolius/Talias, ...
SURE: list[tuple[str, str]] = [
    # titles
    (r"\byarls\b", "Jarls"),
    (r"\byarl\b", "Jarl"),
    (r"\b(?:the|my|our|your|to\s+the)\s+(?:yara|yaro|yoroll|yarrow)\b", "{0} Jarl"),
    (r"\b(?:yara|yaro|yoroll)\s+(?=of\b|ba+l\w*|borg\w*|balgruuf|ulfric|elisif|laila|idgrod|skald|siddgeir|igmund|korir)", "Jarl "),
    (r"\bhouse\s+(?:carl|curl|girl|call)s?\b", "housecarl"),
    # places
    (r"\bdragon'?s?\s+(?:reach|reech|ridge)\b|\bdragon\s+reach\b|\bdragonreach\b", "Dragonsreach"),
    (r"\b(?:rifton|riftin|rifting|rift\s+ton|riff\s+ten|rift\s+ten|riff\s+tin)\b", "Riften"),
    (r"\briftens\b", "Riften's"),
    (r"\blight\s*run\b|\bwy\s?run\b", "Whiterun"),
    (r"\bfal(?:k|c)\s*(?:reeth|reet|rete|creth|reath)\b|\bfalcrete\b|\bfall\s+creek\b", "Falkreath"),
    (r"\bmark\s*hart\b", "Markarth"),
    (r"\bmorthalm\b", "Morthal"),
    (r"\broark\s*stead\b|\broarkstead\b", "Rorikstead"),
    (r"\b(?:honing|hunting|running|cunning|honey|honnin)\s*(?:brew|broom|bru|brue)\s+(?:metery|meetery|meadery|adry|meadowy)\b", "Honningbrew Meadery"),
    (r"\b(?:metery|meetery)\b", "meadery"),
    (r"\bwinking\s+skee(?:per|ver|vor)\b", "Winking Skeever"),
    (r"\b(?:begris|beggars|beggar's|beggers)\s+row\b", "Beggar's Row"),
    (r"\bblack\s*(?:brire|brower|brier|briar|bryer|friar)\b", "Black-Briar"),
    (r"\bmist\s*(?:vale|veil|whale)\s+(?:keep|cape)\b", "Mistveil Keep"),
    # people
    (r"\bb(?:a|aa|ah|o|u)l+\s*-?\s*g(?:r|ru|roo)?(?:u+|oo|ou|i)?(?:f+|ph)e?\b(?<!\bbalgruuf)", "Balgruuf"),
    (r"\b(?:baal|bal|ball)\s*(?:gruf|gruff|groof|griff|griffe|groove|grove|grof|gruuf)\b", "Balgruuf"),
    (r"\bborg(?:r|ru)?(?:iff?|uff?|uf)\b", "Balgruuf"),
    (r"\bgeneral\s+(?:t[aeou]ll?[iy]?(?:a|e|u|o)s|tolius|tollius|talias|tellos|talius|tullus|tulius|tilius)\b", "General Tullius"),
    (r"\b(?:tolius|tollius|tullus|tulius)\b", "Tullius"),
    (r"\bcommander\s+(?:kai|kye|ky|kaius|kyus|kais|kai's)\b", "Commander Caius"),
    (r"\bkaius\b", "Caius"),
    (r"\b(?:carlaya|carliah|karlia|carlia)\b", "Karliah"),
    (r"\b(?:law\s*giver|log\s*giver|loggiver)\b", "Law-Giver"),
    (r"\b(?:lodgever|lodge\s+giver)\b", "Law-Giver"),
    (r"\b(?:jarl|yarl)\s+layla\b", "Jarl Laila"),
    (r"\blayla(?=\s+law-giver|\s+(?:law|log|lodge)\s*-?\s*giver|\s+lodgever|\s+loggiver)", "Laila"),
    (r"\b(?:sidgear|sid\s+gear|sit-gear|sit\s+gear)\b(?=\s+of\s+fal)", "Siddgeir"),
    (r"\bsidgear\b", "Siddgeir"),
    (r"\bleggett\b", "Legate"),
    (r"\bsolonia\b", "Salonia"),
    (r"\bcopulus\b", "Corpulus"),
    (r"\bsubjorn\b", "Sabjorn"),
    (r"\b(?:ulfert|ulfberg)\b", "Ulfberth"),
    (r"\b(?:i\s+rel?\s*eth|irilith|ira\s+leth|ear\s+a\s+leth)\b", "Irileth"),
    (r"\b(?:ulf\s+rick|olfrick|alfrick|elf\s+rick|ulf\s+rich)\b", "Ulfric"),
    # peoples, factions, lore
    (r"\b(?:down\s*more|dun\s*more|done\s*more)\b", "Dunmer"),
    (r"\b(?:thoumore|thalmore|thal\s*more|tall\s*more)\b", "Thalmor"),
    (r"\bstorm\s*(?:cote|coat|clock|clocks|coats|cloaks)\b", "Stormcloaks"),
    (r"\bplainsw(?:a|o)r?(?:d|th|t)?(?:e|a|o)?n?s\b|\bplains\s+w(?:a|o)rd(?:e|a|o)ns\b|\bplainsworn\b|\bplainswarns\b", "Plains Wardens"),
    (r"\bplainsw(?:a|o)r?(?:d|th|t)?(?:e|a|o)n\b|\bplains\s+w(?:a|o)rd(?:e|a|o)n\b", "Plains Warden"),
    (r"\bcalvary\b", "cavalry"),
    (r"\b(?:septums?|sceptims?|sept\s+ims?)\b", "septims"),
    (r"\b(?:dova\s*keen|dovakin|dove\s+a\s+keen|dover\s+keen|dova\s+kin)\b", "Dovahkiin"),
]

# Names whose lower-case spelling is only ever the name: written with a capital ("riften" -> "Riften")
CAPITALISE = ["Jarl", "Jarls", "Riften", "Whiterun", "Windhelm", "Markarth", "Falkreath", "Morthal", "Dawnstar",
              "Winterhold", "Riverwood", "Helgen", "Dragonsreach", "Jorrvaskr", "Balgruuf", "Ulfric", "Tullius",
              "Irileth", "Stormcloaks", "Stormcloak", "Thalmor", "Dunmer", "Septim", "Ivarstead", "Rorikstead",
              "Mjoll", "Maven", "Brynjolf", "Elisif", "Skyrim", "Tamriel", "Cyrodiil", "Talos"]

# ---- built-in priming words (what Whisper is told to expect). Short: names the player says a lot.
PRIME: list[str] = [
    "Jarl", "Jarl Balgruuf", "Dragonsreach", "Whiterun", "Riften", "Windhelm", "Solitude", "Markarth", "Falkreath",
    "Morthal", "Dawnstar", "Winterhold", "Riverwood", "Ulfric", "General Tullius", "Irileth", "Stormcloaks",
    "Imperial Legion", "Thalmor", "Dunmer", "septims", "Talos", "thane", "housecarl", "Plains Wardens", "cavalry",
    "Honningbrew Meadery", "Jorrvaskr", "Black-Briar", "Mistveil Keep", "Laila Law-Giver", "Commander Caius",
]

# ---- built-in period words: (regex, replacement). Only swaps that read naturally in a Skyrim mouth; most
# common modern words the audit found in NPC lines and summaries (mission x164, team x69, intel x36, ...).
PERIOD: list[tuple[str, str]] = [
    (r"\bokay\b|\bOK\b|\bokey\b", "all right"),
    (r"\bteammates?\b", "companions"),
    (r"\bteamwork\b", "working together"),
    (r"\bteams\b(?!-)", "companies"),
    (r"\bteam\b(?!-)", "company"),
    (r"\bmissions\b", "tasks"),
    (r"\bmission\b", "task"),
    (r"\bintel\b", "information"),
    (r"\blogistics\b", "provisioning"),
    (r"\bstressful\b", "trying"),
    (r"\bstressed(?:\s+out)?\b", "troubled"),
    (r"\bstress\b", "strain"),
    (r"\bprotocols?\b", "practice"),
    (r"\bschedules?\b", "routine"),
    (r"\b(?:an|any)\s+update\b", "any news"),
    (r"\bupdate\s+(?=you\b|me\b|him\b|her\b|them\b)", "tell "),
    (r"\b(?:a|one)\s+(?:sec|second|minute)\b(?=\s*(?:[,.!?;:]|$|to\b|and\b|or\b|now\b|please\b|here\b|longer\b|more\b))", "a moment"),
    (r"\bvibes?\b", "feeling"),
    (r"\bchill(?:ed)?\s+out\b|\bchilling\s+out\b", "calm down"),
    (r"\bhang(?:ing)?\s+out\b", "spend time"),
    (r"\bawesome\b", "splendid"),
    (r"\b(?:that's|that\s+is|sounds|it's)\s+cool\b", "{0} fine"),
    (r"\byou\s+guys\b", "you all"),
    (r"\bguys\b", "friends"),
    (r"\bdude\b", "friend"),
    (r"\bgonna\b", "going to"),
    (r"\bwanna\b", "want to"),
    (r"\bgotta\b", "have to"),
    (r"\bkinda\b", "somewhat"),
    (r"\bsorta\b", "somewhat"),
    (r"\byeah\b|\byep\b|\byup\b", "aye"),
    (r"\bnope\b", "no"),
    (r"\baffirmative\b", "aye"),
    (r"\b(?:roger|copy)\s+that\b", "understood"),
    (r"\bliterally\s+", ""),
    (r"\bbasically,?\s+", ""),
    (r"\btotally\b", "truly"),
    (r"\bcops?\b", "guards"),
    (r"\bpolice\b", "guards"),
    (r"\bdollars?\b|\bbucks\b", "septims"),
]

# the modern words named in the NPC prompt (the commonest the model reaches for)
PROMPT_WORDS = ["okay", "mission", "team", "teamwork", "intel", "logistics", "stress", "protocol", "schedule",
                "update", "vibe", "guys", "awesome", "gonna"]


@dataclass
class SureHit:
    start: int
    end: int
    heard: str
    meant: str


@dataclass
class WordLists:
    sure: list[tuple[re.Pattern, str]] = field(default_factory=list)
    prime: list[str] = field(default_factory=list)
    period: list[tuple[re.Pattern, str]] = field(default_factory=list)
    period_words: list[str] = field(default_factory=list)   # the modern words, for the prompt
    capitalise: dict[str, str] = field(default_factory=dict)


def _phrase_pattern(heard: str) -> str:
    """A file entry's heard words as a whole-word, case-insensitive pattern. ``|`` separates alternatives."""
    alts = []
    for alt in heard.split("|"):
        words = re.findall(r"[\w']+", alt)
        if words:
            alts.append(r"[\s\-]*".join(re.escape(w) for w in words))
    return r"\b(?:" + "|".join(alts) + r")\b" if alts else ""


def _compile(pairs: list[tuple[str, str]]) -> list[tuple[re.Pattern, str]]:
    out = []
    for p, meant in pairs:
        try:
            out.append((re.compile(p, re.IGNORECASE), meant))
        except re.error:
            continue
    return out


def parse_file(text: str) -> tuple[list[tuple[str, str]], list[str], list[tuple[str, str]]]:
    """(sure pairs, priming words, period pairs) from the words file. Lines starting with # are comments."""
    sure: list[tuple[str, str]] = []
    prime: list[str] = []
    period: list[tuple[str, str]] = []
    for line in (text or "").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("!"):
            heard, _, repl = line[1:].partition("=")
            pat = _phrase_pattern(heard)
            if pat:
                period.append((pat, repl.strip()))
            continue
        if "=" in line:
            heard, _, meant = line.partition("=")
            pat, meant = _phrase_pattern(heard), meant.strip()
            if pat and meant:
                sure.append((pat, meant))
                prime.append(meant)
            continue
        prime.append(line.lstrip("+").strip())
    return sure, prime, period


def default_path(audit_path: str | None) -> str | None:
    env = os.environ.get(FILE_ENV, "").strip()
    if env:
        return env
    if not audit_path:
        return None
    return os.path.join(os.path.dirname(audit_path), "words.txt")


TEMPLATE = """# Living World speech words. Edit and save; changes apply from the next line spoken.
#
#   heard words = Right Word     always rewrite what speech-to-text wrote (also primes Whisper)
#                                use | for several spellings:  yarl | yaro = Jarl
#   Right Word                   only prime Whisper (it is told to expect this word)
#   !modern word = skyrim word   NPCs never say the modern word; they say the other one
#   !modern word =               NPCs' lines drop the word
#
# Built-in lists (yarl -> Jarl, dragons reach -> Dragonsreach, rifton -> Riften, Baalgruf -> Balgruuf,
# okay -> all right, mission -> task, ...) always apply; add your own below. Switches in the launcher:
# MANTELLA_LW_SURE_WORDS=0, MANTELLA_LW_SPEECH_PRIME=0, MANTELLA_LW_PERIOD_WORDS=0.

"""


class Words:
    """The merged lists, reloaded when the words file changes."""

    def __init__(self, path: str | None = None, create: bool = True) -> None:
        self.path = path
        self._mtime: float | None = None
        self._lock = threading.Lock()
        self._lists = self._build("")
        if path and create and not os.path.exists(path):
            try:
                os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
                with open(path, "w", encoding="utf-8") as f:
                    f.write(TEMPLATE)
            except OSError:
                pass

    @staticmethod
    def _build(text: str) -> WordLists:
        f_sure, f_prime, f_period = parse_file(text)
        lists = WordLists()
        lists.sure = _compile(f_sure) + _compile(SURE)          # the player's entries are tried first
        prime = list(dict.fromkeys([w for w in f_prime if w] + PRIME))
        lists.prime = prime[:MAX_PRIME]
        lists.period = _compile(f_period) + _compile(PERIOD)
        file_words = [" ".join(re.findall(r"[\w']+", line.strip()[1:].split("#", 1)[0].partition("=")[0].split("|")[0]))
                      for line in (text or "").splitlines() if line.strip().startswith("!")]
        lists.period_words = list(dict.fromkeys([w for w in file_words if w] + PROMPT_WORDS))
        lists.capitalise = {w.lower(): w for w in CAPITALISE}
        for pat, meant in f_sure:
            if re.fullmatch(r"[A-Z][\w'\-]+", meant):
                lists.capitalise.setdefault(meant.lower(), meant)
        return lists

    def lists(self) -> WordLists:
        if not self.path:
            return self._lists
        try:
            mtime = os.path.getmtime(self.path)
        except OSError:
            return self._lists
        with self._lock:
            if mtime != self._mtime:
                try:
                    with open(self.path, encoding="utf-8") as f:
                        self._lists = self._build(f.read())
                except OSError:
                    pass
                self._mtime = mtime
            return self._lists

    # ---- sure words ----

    def sure_hits(self, text: str) -> list[SureHit]:
        """Every sure-word fix in a player line, left to right, without overlaps."""
        if not text:
            return []
        lists = self.lists()
        hits: list[SureHit] = []
        taken: list[tuple[int, int]] = []

        def free(s: int, e: int) -> bool:
            return not any(s < te and ts < e for ts, te in taken)

        for rx, meant in lists.sure:
            for m in rx.finditer(text):
                s, e = m.start(), m.end()
                heard = m.group(0)
                if not heard.strip() or not free(s, e):
                    continue
                out = meant
                if "{0}" in meant:
                    out = meant.format(heard.rsplit(None, 1)[0])
                elif heard.endswith((" ", "\t")):
                    out = meant.rstrip() + " "
                gd = m.groupdict()
                if gd.get("sfx"):
                    out += gd["sfx"]
                if out == heard:
                    continue
                taken.append((s, e))
                hits.append(SureHit(s, e, heard, out))
        for m in re.finditer(r"[A-Za-z][A-Za-z']*", text):
            word = m.group(0)
            base = re.sub(r"'s$", "", word)
            right = lists.capitalise.get(base.lower())
            if right and base != right and base.islower() and free(m.start(), m.start() + len(base)):
                taken.append((m.start(), m.start() + len(base)))
                hits.append(SureHit(m.start(), m.start() + len(base), base, right))
        hits.sort(key=lambda h: h.start)
        return hits

    def fix_names(self, text: str) -> str:
        """``text`` with every sure word fixed (for summaries and stored lines)."""
        out = text
        for h in sorted(self.sure_hits(text), key=lambda h: h.start, reverse=True):
            out = out[:h.start] + h.meant + out[h.end:]
        return out

    # ---- priming ----

    def prime_sentence(self, already: str = "") -> str:
        """The words to add to Whisper's hint, as one sentence; words already in the hint left out."""
        have = already.lower()
        words = [w for w in self.lists().prime if w.lower() not in have]
        return (", ".join(words) + ".") if words else ""

    # ---- period words ----

    def fix_period(self, text: str) -> str:
        """An NPC line or summary with modern words swapped for Skyrim ones."""
        if not text:
            return text
        out = text
        for rx, repl in self.lists().period:
            out = rx.sub(lambda m, r=repl: _swap(m, r), out)
        if out != text:
            out = re.sub(r"(?<=\S)[ \t]{2,}(?=\S)", " ", out)
            out = re.sub(r"(?<=\w) +([,.!?;:])", r"\1", out)
        return out

    def prompt_line(self, limit: int = 14) -> str:
        words = self.lists().period_words[:limit]
        if not words:
            return ""
        return ("Speak only as people of Skyrim do. Never use modern words such as " + ", ".join(f'"{w}"' for w in words)
                + "; say it the old way instead (\"all right\", \"task\", \"company\", \"news\").")


def _swap(m: re.Match, repl: str) -> str:
    heard = m.group(0)
    if "{0}" in repl:
        repl = repl.format(heard.rsplit(None, 1)[0])
    if not repl:
        return ""
    if heard[:1].isupper() and repl[:1].islower():
        repl = repl[0].upper() + repl[1:]
    if heard.isupper() and len(heard) > 2:
        repl = repl.upper()
    return repl


_default: Words | None = None


def words(audit_path: str | None = None) -> Words:
    """The shared word lists (one per process; the words file sits next to the speech audit logs)."""
    global _default
    if _default is None or (audit_path and _default.path is None):
        _default = Words(default_path(audit_path))
    return _default


def reset() -> None:
    global _default
    _default = None
