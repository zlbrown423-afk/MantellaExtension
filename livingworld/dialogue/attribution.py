"""Speaker attribution: who said each line, to whom, and about whom. Deterministic, never the AI's guess.

Why this exists (audit 2026-12-18, thread "Fix speaker attribution and identity"): NPCs sometimes took the
player for a nearby NPC, credited a line to the wrong person, or called the player by another NPC's name.
Every one of those came from how the conversation was *rendered*, not from what was recorded:

* a line's speaker was shown only when Mantella's ``is_multi_npc_message`` flag was set, and that flag is
  rewritten on every message whenever the conversation changes size. When Lydia left a three-way talk, her
  old lines lost their "Lydia:" label and sat in the remaining NPC's thread as the NPC's own words;
* in a group view the player's line was merged straight under another NPC's labelled line, so an
  unlabelled player line read as that NPC still talking ("Lydia: I'll watch the door.\\nWhat do you think?");
* own lines were picked by name, so two "Whiterun Guard"s each saw the other's lines as their own;
* whoever was *named* in the player's line was taken as the one being spoken to ("Lydia told me..." made
  Lydia answer), and the same for names in an NPC's reply;
* a one-on-one reply was generated for ``last_added_character`` (the last NPC to enter), not the NPC in it;
* the "Characters nearby" hint sat on the player's line with nothing saying those people were not talking.

The authoritative record is the structured message objects (and the ``utterance`` rows written from them):
each ``UserMessage`` carries ``speaker_id`` ("player" for the player's own words, None for stand-ins nobody
said aloud) and each ``AssistantMessage`` sentence carries its ``Character``. This module reads only those.
It never infers a speaker from proximity, from names mentioned in the text, from the last NPC named or the
last NPC to arrive, or from old transcript text.

Three identities are kept apart for every turn: the **speaker** (from the record), the **recipient** (who the
line is said to: a name used in direct address, else the conversational default) and the **referenced**
people (named in the line but not addressed). A referenced person is never treated as speaker or addressee.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from src.llm.message_thread import message_thread

PLAYER = "player"          # the player's stable, immutable speaker id
SPEAKER_PLAYER = "player"  # speaker_type values
SPEAKER_NPC = "npc"


# ---- identities -----------------------------------------------------------------------------------------------

def speaker_key(character: Any) -> str:
    """A speaker id that never confuses two people: "player" for the player; for an NPC the game reference id
    together with the name (two "Whiterun Guard"s differ by reference id). Never empty for a real character."""
    if character is None:
        return ""
    if getattr(character, "is_player_character", False):
        return PLAYER
    ref = getattr(character, "ref_id", None)
    name = str(getattr(character, "name", "") or "")
    return f"{ref}:{name}" if ref not in (None, "") else f"name:{name}"


def same_speaker(a: Any, b: Any) -> bool:
    return bool(a is not None and b is not None and speaker_key(a) == speaker_key(b))


@dataclass(frozen=True)
class Turn:
    """One attributed dialogue turn (one speaker's run of lines)."""
    turn_id: int
    conversation_id: Any
    speaker_id: str
    speaker_name: str
    speaker_type: str
    recipient_id: str | None
    utterance: str
    timestamp: float | None
    message_index: int
    referenced_ids: tuple[str, ...] = ()

    @property
    def is_player(self) -> bool:
        return self.speaker_id == PLAYER


# ---- direct address vs. mention -------------------------------------------------------------------------------

_LEAD_INS = {"hey", "hi", "hello", "oi", "ok", "okay", "so", "well", "and", "now", "thanks", "thank", "yes", "no",
             "yeah", "sorry", "greetings", "morning", "evening", "afternoon", "dear", "right", "alright", "please",
             "good", "ah", "oh", "listen", "look", "excuse", "me", "say", "you", "but", "hmm", "um", "uh", "farewell",
             "goodbye", "bye", "welcome"}
# a name at the start of a clause followed by one of these is being spoken to ("Lydia, ..." / "Lydia what do you think")
_ADDRESS_NEXT = {"you", "your", "yours", "what", "what's", "whats", "how", "how's", "why", "where", "where's", "when",
                 "who", "which", "please", "come", "tell", "go", "wait", "stop", "listen", "look", "follow", "stay",
                 "help", "let's", "lets", "let", "give", "take", "show", "bring", "hold", "shall", "don't", "dont",
                 "stand", "sit", "meet", "quiet", "enough", "thanks", "thank", "i", "i'm", "i've", "i'll", "we",
                 "we're", "over", "here", "get", "keep", "put", "watch", "lead", "guard", "remember"}
# "Lydia did it" mentions her; "Lydia did you see it" speaks to her
_MODALS = {"do", "does", "did", "are", "can", "could", "would", "will", "have", "has", "should", "is", "was", "were",
           "may", "might", "must", "had", "won't", "can't", "isn't", "aren't", "didn't"}
_MODAL_SUBJECTS = {"you", "we", "i", "they", "she", "he", "anyone", "everyone"}   # not "it": "Lydia did it" is about her
_BOUNDARY = re.compile(r"[.!?;:\n\"(\[*]\s*$")
_WORD = re.compile(r"[A-Za-z][A-Za-z'\-]*")


def call_names(name: str) -> list[str]:
    """The ways a person can be called: the full name, and the first word when it is a real name (3+ letters,
    not a title like "the")."""
    name = " ".join((name or "").split())
    out = [name] if name else []
    first = name.split(" ")[0] if name else ""
    if first and first != name and len(first) >= 3 and first.lower() not in {"the", "old", "young"}:
        out.append(first)
    return out


def _clause_start(before: str) -> bool:
    """Nothing but lead-in words ("hey", "well, ...") between the last sentence boundary and here."""
    stripped = before.rstrip()
    if not stripped or _BOUNDARY.search(stripped):
        return True
    cut = max(stripped.rfind(c) for c in ".!?;:\n\"([*")
    tail = stripped[cut + 1:] if cut >= 0 else stripped
    words = [w.lower() for w in _WORD.findall(tail)]
    return bool(words) and all(w in _LEAD_INS for w in words)


def _is_addressed(before: str, after: str) -> bool:
    if re.match(r"'s\b", after):
        return False                                   # "Lydia's sword": about her
    a = after.lstrip()
    trailing_vocative = before.rstrip().endswith(",") and (a == "" or a[:1] in ".!?," or a.startswith("..."))
    if trailing_vocative:
        return True                                    # "what do you think, Lydia?" / "As I said, Lydia, ..."
    if not _clause_start(before):
        return False
    if a == "" or a[:1] in ",!?:.-":
        return True                                    # "Lydia!" / "Lydia, come here" / "Hey Lydia."
    words = [w.lower() for w in _WORD.findall(a)[:2]]
    if not words:
        return True
    if words[0] in _ADDRESS_NEXT:
        return True
    return words[0] in _MODALS and len(words) > 1 and words[1] in _MODAL_SUBJECTS


def name_uses(text: str, name: str) -> list[tuple[int, bool]]:
    """Every use of ``name`` (or its first word) in ``text``: (position, addressed). Whole words, any case."""
    uses: list[tuple[int, bool]] = []
    taken: list[tuple[int, int]] = []
    for candidate in sorted(call_names(name), key=len, reverse=True):
        for m in re.finditer(rf"(?<![A-Za-z']){re.escape(candidate)}(?![A-Za-z])", text or "", re.IGNORECASE):
            if any(s <= m.start() < e for s, e in taken):
                continue                               # "Lydia" inside "Lydia Stormcloak" already counted
            taken.append((m.start(), m.end()))
            uses.append((m.start(), _is_addressed(text[:m.start()], text[m.end():])))
    return sorted(uses)


def addressed_in(text: str, people: Iterable[Any]) -> list[Any]:
    """The people spoken to by name in ``text``, in the order they are addressed. A name only mentioned
    ("Lydia told me", "ask Lydia", "Lydia's sword") does not count."""
    found = []
    for person in people:
        hits = [pos for pos, addressed in name_uses(text, getattr(person, "name", "")) if addressed]
        if hits:
            found.append((hits[0], person))
    return [p for _, p in sorted(found, key=lambda t: t[0])]


def referenced_in(text: str, people: Iterable[Any]) -> list[Any]:
    """The people named in ``text`` without being spoken to."""
    found = []
    for person in people:
        uses = name_uses(text, getattr(person, "name", ""))
        if uses and not any(addressed for _, addressed in uses):
            found.append((uses[0][0], person))
    return [p for _, p in sorted(found, key=lambda t: t[0])]


# ---- the record: turns from Mantella's structured messages ----------------------------------------------------

def _is_user(m: Any) -> bool:
    return type(m).__name__ == "UserMessage"


def _is_assistant(m: Any) -> bool:
    return type(m).__name__ == "AssistantMessage"


def _sentences(m: Any) -> list[Any]:
    got = getattr(m, "sentences", None)
    if got is None:
        got = getattr(m, "_AssistantMessage__sentences", [])
    return list(got or [])


def _is_speech(sentence: Any) -> bool:
    kind = getattr(getattr(sentence, "sentence_type", None), "name", "SPEECH")
    return bool((getattr(sentence, "text", "") or "").strip()) and kind != "NARRATION"


def is_player_speech(message: Any) -> bool:
    """A user message holding the player's own words (not a stand-in, an instruction or events only)."""
    return _is_user(message) and getattr(message, "speaker_id", None) == PLAYER and bool((message.text or "").strip())


def build_turns(messages: Any, conversation_id: Any = None, people: Sequence[Any] = (),
                player: Any = None) -> list[Turn]:
    """The attributed turns of a Mantella ``message_thread`` (or list of messages), oldest first.

    ``people``: everyone who may be addressed or referenced (participants, past participants, nearby NPCs).
    The speaker always comes from the message objects; recipients and references from ``people`` only."""
    people = [p for p in people if p is not None]
    if player is not None and all(not same_speaker(player, p) for p in people):
        people = [player] + people
    npcs = [p for p in people if not getattr(p, "is_player_character", False)]
    turns: list[Turn] = []
    seq = 0
    last_npc: str | None = None
    for index in range(len(messages)):
        m = messages[index]
        runs: list[tuple[Any, str]] = []            # (speaker, text)
        if is_player_speech(m):
            who = player if player is not None else _PlayerStub(getattr(m, "player_character_name", "") or "the player")
            runs.append((who, m.text.strip()))
        elif _is_assistant(m):
            for sentence in _sentences(m):
                if not _is_speech(sentence):
                    continue
                if runs and same_speaker(runs[-1][0], sentence.speaker):
                    runs[-1] = (runs[-1][0], runs[-1][1] + " " + sentence.text.strip())
                else:
                    runs.append((sentence.speaker, sentence.text.strip()))
        for who, text in runs:
            key = speaker_key(who)
            others = [p for p in people if not same_speaker(p, who)]
            addressed = addressed_in(text, others)
            if addressed:
                recipient = speaker_key(addressed[0])
            elif key == PLAYER:
                present = [p for p in npcs]
                recipient = last_npc if last_npc else (speaker_key(present[0]) if len(present) == 1 else None)
            else:
                recipient = PLAYER if player is not None else (last_npc if last_npc and last_npc != key else None)
            refs = tuple(speaker_key(p) for p in referenced_in(text, others))
            seq += 1
            turns.append(Turn(
                turn_id=int(getattr(m, "turn_id", 0) or 0) * 1000 + seq % 1000,
                conversation_id=conversation_id,
                speaker_id=key,
                speaker_name=str(getattr(who, "name", "") or ""),
                speaker_type=SPEAKER_PLAYER if key == PLAYER else SPEAKER_NPC,
                recipient_id=recipient,
                utterance=text,
                timestamp=getattr(m, "created_at", None),
                message_index=index,
                referenced_ids=refs,
            ))
            if key != PLAYER:
                last_npc = key
    return turns


class _PlayerStub:
    is_player_character = True
    ref_id = None

    def __init__(self, name: str) -> None:
        self.name = name


def turns_from_rows(rows: Iterable[Sequence[Any]], keys: dict[int, tuple[str, str]], conversation_id: Any = None) -> list[Turn]:
    """Turns from ``utterance`` rows (seq, speaker npc_id, display name, text, game time). ``keys`` maps npc ids
    to (speaker id, name); the player's row maps to "player". Rows of unknown speakers keep an id of their own."""
    turns: list[Turn] = []
    for seq, npc_id, display, text, game_time in rows:
        key, name = keys.get(npc_id, (f"npc:{npc_id}", display))
        turns.append(Turn(turn_id=int(seq), conversation_id=conversation_id, speaker_id=key, speaker_name=name or display,
                          speaker_type=SPEAKER_PLAYER if key == PLAYER else SPEAKER_NPC, recipient_id=None,
                          utterance=text or "", timestamp=game_time, message_index=int(seq)))
    return turns


def latest_speaker(turns: Sequence[Turn]) -> Turn | None:
    return turns[-1] if turns else None


# ---- participants vs. observers vs. people only talked about -------------------------------------------------

@dataclass
class ParticipantRegistry:
    """Who is in the conversation, who left it, who is only nearby, and who is only talked about.

    Presence does not make anyone a participant: nearby NPCs and NPCs who are only mentioned never become
    speakers, recipients of the player's default address, or holders of the conversation's lines."""
    active: dict[str, Any] = field(default_factory=dict)
    departed: dict[str, Any] = field(default_factory=dict)
    observers: dict[str, str] = field(default_factory=dict)     # nearby, not in the conversation: key -> name
    mentioned: dict[str, str] = field(default_factory=dict)     # named in a line, never spoke: key -> name
    player: Any = None

    @classmethod
    def from_characters(cls, characters: Any, turns: Sequence[Turn] = ()) -> "ParticipantRegistry":
        reg = cls()
        reg.player = characters.get_player_character()
        for c in characters.get_non_player_characters():
            reg.active[speaker_key(c)] = c
        try:
            since_start = characters.get_all_characters_since_start()
        except AttributeError:
            since_start = []
        for c in since_start:
            key = speaker_key(c)
            if key not in reg.active:
                reg.departed[key] = c
        active_names = {c.name for c in reg.active.values()} | {c.name for c in reg.departed.values()}
        try:
            nearby = characters.get_nearby_npcs()
        except AttributeError:
            nearby = []
        for n in nearby:
            name = str(n.get("name", "") or "")
            if name and name not in active_names:
                reg.observers[f"nearby:{name}"] = name
        spoke = {t.speaker_id for t in turns}
        for t in turns:
            for ref in t.referenced_ids:
                if ref not in spoke and ref not in reg.active and ref != PLAYER:
                    reg.mentioned[ref] = ref.split(":", 1)[-1]
        return reg

    def role(self, key: str) -> str:
        if key == PLAYER:
            return "player"
        if key in self.active:
            return "participant"
        if key in self.departed:
            return "departed"
        if key in self.observers:
            return "observer"
        if key in self.mentioned:
            return "mentioned"
        return "unknown"

    def participants(self) -> list[Any]:
        return list(self.active.values())


# ---- which earlier statement a line refers to -----------------------------------------------------------------

_STOP = {"the", "and", "that", "this", "with", "for", "you", "your", "are", "was", "were", "have", "has", "had", "not",
         "but", "all", "they", "them", "she", "her", "his", "him", "its", "it's", "our", "out", "about", "there",
         "their", "what", "when", "where", "who", "will", "would", "could", "should", "just", "said", "told", "say",
         "says", "mentioned", "earlier", "before", "from", "into", "some", "been", "being", "than", "then", "also",
         "very", "too", "one", "can", "did", "does", "here", "now", "well", "yes", "know"}


def _tokens(text: str) -> set[str]:
    return {w for w in (t.lower().strip("'") for t in _WORD.findall(text or "")) if len(w) >= 3 and w not in _STOP}


def statement_score(content: str, utterance: str) -> float:
    want = _tokens(content)
    if not want:
        return 0.0
    return len(want & _tokens(utterance)) / len(want)


def find_statement(turns: Sequence[Turn], content: str, said_by: str | None = None, before: int | None = None,
                   threshold: float = 0.5) -> Turn | None:
    """The earlier turn that best holds ``content`` (by its words, any age), optionally only by ``said_by``.
    Not simply the previous turn: an older line that matches better wins. None when nothing matches well
    enough to be sure; the caller must then not attribute the statement to anyone."""
    best: tuple[float, int, Turn] | None = None
    pool = turns if before is None else turns[:before]
    for pos, t in enumerate(pool):
        if said_by is not None and t.speaker_id != said_by:
            continue
        score = statement_score(content, t.utterance)
        if score >= threshold and len(_tokens(content) & _tokens(t.utterance)) >= min(2, len(_tokens(content))):
            if best is None or (score, pos) >= (best[0], best[1]):
                best = (score, pos, t)
    return best[2] if best else None


_REPORT = re.compile(
    r"(?:^|[\s,.;!?\"(])(?:[Aa]s\s+|[Ll]ike\s+)?(?P<who>[A-Z][A-Za-z'\-]*(?:\s+[A-Z][A-Za-z'\-]*)?|you|You)\s+"
    r"(?:just\s+|already\s+)?(?:said|told\s+(?:me|us|you|him|her)|mentioned|was\s+saying|were\s+saying|"
    r"says|claimed)\s*(?:earlier\s*|before\s*)?(?:,\s*|that\s+|:\s*)?(?P<content>[^.?!;]{6,})")


@dataclass(frozen=True)
class Attribution:
    claimed_id: str           # who the line says said it
    claimed_name: str
    content: str
    actual: Turn | None       # the turn that really holds it, when found
    correct: bool | None      # True: the claimed person said it; False: someone else did; None: not found


def attributions_in(line: str, speaker: Any, turns: Sequence[Turn], people: Sequence[Any],
                    recipient_id: str | None = PLAYER) -> list[Attribution]:
    """Statements ``line`` credits to someone ("Lydia said the mill is burning", "you told me you were from
    Falkreath"), each checked against what was actually said. "you" is the line's recipient."""
    out: list[Attribution] = []
    by_key = {speaker_key(p): p for p in people if p is not None}
    for m in _REPORT.finditer(line or ""):
        who, content = m.group("who"), m.group("content").strip()
        if who.lower() == "you":
            claimed = recipient_id
        else:
            matches = [p for p in people if p is not None and not same_speaker(p, speaker)
                       and any(n.lower() == who.lower() or who.lower().startswith(n.lower() + " ")
                               or who.lower().endswith(" " + n.lower())
                               for n in call_names(getattr(p, "name", "")))]
            if not matches:
                continue
            claimed = speaker_key(matches[0])
        if not claimed:
            continue
        name = getattr(by_key.get(claimed), "name", None) or ("the player" if claimed == PLAYER else claimed)
        own = find_statement(turns, content, said_by=claimed)
        if own is not None:
            out.append(Attribution(claimed, name, content, own, True))
            continue
        other = find_statement(turns, content)
        if other is not None and other.speaker_id != claimed and other.speaker_id != speaker_key(speaker):
            out.append(Attribution(claimed, name, content, other, False))
        else:
            out.append(Attribution(claimed, name, content, None, None))
    return out


def correction_note(attribution: Attribution) -> str | None:
    """A note for the speaker alone when a line credited a statement to the wrong person (only when the
    record shows who really said it). Unresolved references get no note: they may come from an older talk."""
    if attribution.correct is not False or attribution.actual is None:
        return None
    quote = attribution.actual.utterance
    if len(quote) > 120:
        quote = quote[:120].rsplit(" ", 1)[0] + "..."
    return (f"(For you alone: it was {attribution.actual.speaker_name}, not {attribution.claimed_name}, who said "
            f"\"{quote}\". Do not credit it to {attribution.claimed_name} again.)")


# ---- the conversation as one speaker sees it ------------------------------------------------------------------

def has_foreign_lines(messages: Any, speaker: Any) -> bool:
    """True when the thread holds spoken lines by an NPC other than ``speaker``."""
    for i in range(len(messages)):
        m = messages[i]
        if _is_assistant(m):
            for s in _sentences(m):
                if _is_speech(s) and not getattr(s.speaker, "is_player_character", False) \
                        and not same_speaker(s.speaker, speaker):
                    return True
    return False


def labelled_user_message(message: Any, viewer: Any = None) -> Any:
    """The user message as ``viewer`` sees it, with the player's name in front of the player's own words
    (stand-ins and instructions stay unlabelled: nobody said them). The thread is not changed."""
    from livingworld.dialogue import private_notes
    view = private_notes.view_for(message, getattr(viewer, "ref_id", None))
    if is_player_speech(view) and not view.is_multi_npc_message:
        view = copy.copy(view) if view is message else view
        view.is_multi_npc_message = True
    return view


def own_and_foreign(message: Any, speaker: Any) -> list[tuple[str, str]]:
    """An assistant message split into (role, text) runs from ``speaker``'s side: their own spoken lines as
    "assistant", everyone else's as "user" with the speaker's name in front."""
    runs: list[tuple[str, str]] = []
    for s in _sentences(message):
        if not _is_speech(s):
            continue
        if same_speaker(s.speaker, speaker):
            role, text = "assistant", s.text.strip()
        else:
            role, text = "user", f"{s.speaker.name}: {s.text.strip()}"
        if runs and runs[-1][0] == role and role == "assistant":
            runs[-1] = (role, runs[-1][1] + " " + text)
        elif runs and runs[-1][0] == role and runs[-1][1].startswith(f"{s.speaker.name}: "):
            runs[-1] = (role, runs[-1][1] + " " + s.text.strip())
        else:
            runs.append((role, text))
    return runs


def one_on_one_view(speaker: Any, messages: Any, config: Any) -> Any:
    """A one-on-one thread for ``speaker`` after other NPCs have spoken in it (they joined and left): their
    lines become "Name: text" user lines, the player's lines carry the player's name, and everything else
    (system prompt, tool calls, tool results) is passed on unchanged. Messages the reply adds (tool calls)
    are also added to the real thread."""
    from livingworld.dialogue.group import PlainMessage

    view = _ForwardingThread(config, messages[0] if len(messages) else None, messages)
    for i in range(1, len(messages)):
        m = messages[i]
        if _is_user(m):
            view.add_quietly(labelled_user_message(m, speaker))
        elif _is_assistant(m) and any(_is_speech(s) and not same_speaker(s.speaker, speaker) for s in _sentences(m)):
            for role, text in own_and_foreign(m, speaker):
                view.add_quietly(PlainMessage(role, text))
        else:
            view.add_quietly(m)
    return view


class _ForwardingThread(message_thread):
    def __init__(self, config: Any, system: Any, real: Any) -> None:
        super().__init__(config, system)
        self._real = real

    def add_quietly(self, message: Any) -> None:
        super().add_message(message)

    def add_message(self, new_message: Any) -> None:   # tool calls made by the reply belong in the real history
        super().add_message(new_message)
        self._real.add_message(new_message)
