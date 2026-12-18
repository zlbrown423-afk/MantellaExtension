"""Overheard conversations: people near a conversation but not in it catch all, part or none of it.

Before this, a bystander heard nothing at all (Mantella only gives a conversation to its participants), and
someone who joined late was shown nothing from before they joined (``memory/provenance.py`` rule 1). Both
stay true for anything they could not hear. What they *could* hear, worked out by the shared sense gate
(``perception/senses.py``) from where the game says they stood each turn, now reaches them, and only that
much:

* ``clear``: the line word for word;
* ``partial``: fragments only. Words are dropped in runs and the gaps shown as "...", picked by a fixed hash so
  the same line always breaks the same way; the model is told not to fill the gaps in;
* ``indistinct``: that someone was talking, no words;
* without line of sight they cannot tell who spoke ("someone"), unless they can see the speaker.

Where it goes:

* a bystander who joins later gets "before joining, X overheard only this much" in their own prompt, for this
  conversation only;
* when the conversation ends, each person who overheard something gets one memory of it
  (``memory.source_kind='heard'``, ``created_by='perception'``), so they can bring it up later, labelled as
  overheard. Nothing is written as ``knowledge`` or a claim: an overheard fragment is not a fact.

The game sends where each nearby person stands with every request (``nearby_actors`` with ``distance``,
``los``, ``angle``, ``asleep``). Distance is to the player; the people talking stand with the player, so
that is used for every line. Builds that do not send ``los`` give no overhearing at all (nothing is guessed).
Children are never bystanders. Off with ``MANTELLA_LW_SENSES=0``.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field

from livingworld.perception import senses

MAX_JOIN_LINES = 6          # lines shown to someone who joins late
MAX_MEMORY_LINES = 4        # lines kept in the memory of what they overheard
MAX_LINE_CHARS = 160
KEEP_SHARE = 0.45           # partial: about this share of words survives
RUN = 3                     # partial: words are kept and dropped in runs of up to this many


@dataclass
class Heard:
    seq: int
    speaker_id: int
    speaker: str             # as the bystander would name them: the name, or "someone" when unseen
    text: str                # what reached them (fragments for 'partial', "" for 'indistinct')
    level: str


@dataclass
class Bystander:
    npc_id: int
    name: str
    lines: list[Heard] = field(default_factory=list)
    nearest_m: float = 99.0


def fragments(text: str, salt: str = "") -> str:
    """The words a listener caught of ``text``, the rest as "...". Deterministic for (text, salt)."""
    words = text.split()
    if len(words) <= 2:
        return "..."
    digest = hashlib.sha256((salt + "\x00" + text).encode("utf-8")).digest()
    out: list[str] = []
    i, k, gap = 0, 0, False
    while i < len(words):
        b = digest[k % len(digest)]
        k += 1
        run = 1 + b % RUN
        keep = (b / 255.0) < KEEP_SHARE
        chunk = words[i:i + run]
        if keep:
            out.extend(chunk)
            gap = False
        elif not gap:
            out.append("...")
            gap = True
        i += run
    if not any(w != "..." for w in out):
        return "..."
    line = " ".join(out)
    return re.sub(r"\s+([,.!?;:])", r"\1", line)


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= MAX_LINE_CHARS else text[:MAX_LINE_CHARS - 3].rstrip() + "..."


class OverhearTracker:
    """What each bystander caught of the current conversation. One per Living World session."""

    def __init__(self) -> None:
        self.conv_id: int | None = None
        self.by: dict[int, Bystander] = {}

    def start(self, conv_id: int) -> None:
        self.conv_id = conv_id
        self.by = {}

    def note(self, conv_id: int, seq: int, speaker_id: int, speaker_name: str, text: str,
             bystanders: list[tuple[int, str, senses.Senses, float]]) -> None:
        """One spoken line. ``bystanders``: (npc_id, name, where they stand, attention factor) for each person
        near the conversation and not in it, as the game reported them this turn."""
        if conv_id != self.conv_id or not text.strip():
            return
        for npc_id, name, where, focus in bystanders:
            if npc_id == speaker_id:
                continue
            level = senses.hearing(where, attention_factor=focus).level
            if level == "none":
                continue
            who = speaker_name if where.los and not where.asleep else "someone"
            caught = {"clear": _short(text), "partial": _short(fragments(text, f"{conv_id}:{npc_id}:{seq}"))}.get(level, "")
            b = self.by.setdefault(npc_id, Bystander(npc_id, name))
            b.lines.append(Heard(seq, speaker_id, who, caught, level))
            b.nearest_m = min(b.nearest_m, where.distance_m)

    def before_join(self, npc_id: int, joined_seq: int) -> list[Heard]:
        b = self.by.get(npc_id)
        return [h for h in b.lines if h.seq <= joined_seq] if b else []

    def join_lines(self, npc_id: int, name: str, joined_seq: int | None) -> list[str]:
        """Prompt lines for someone in the conversation who joined late: exactly what they caught before."""
        if not joined_seq:
            return []
        heard = self.before_join(npc_id, joined_seq)
        if not heard:
            return []
        lines = [f"Before {name} joined this conversation, {name} was standing nearby and overheard only this much "
                 f"of it; {name} heard nothing else said before joining, and does not fill in the gaps marked '...':"]
        for h in heard[-MAX_JOIN_LINES:]:
            lines.append("  - " + _render(h))
        return lines


def _render(h: Heard) -> str:
    if h.level == "indistinct":
        return f"{h.speaker} was talking, too far off or muffled to make out a word"
    if h.level == "partial":
        return f"{h.speaker}, only partly heard: \"{h.text}\""
    return f"{h.speaker}: \"{h.text}\""


def memory_text(heard: list[Heard], location: str | None) -> tuple[str, float]:
    """The bystander's own memory of what they overheard, and how much it matters."""
    place = f" in {location}" if location else ""
    voices = sorted({h.speaker for h in heard if h.speaker != "someone"})
    who = " and ".join(voices) if voices else "people I couldn't see"
    worded = [h for h in heard if h.level in ("clear", "partial")]
    if not worded:
        return f"I heard {who} talking nearby{place}, but I couldn't make out the words.", 0.1
    bits = "; ".join(_render(h) for h in worded[-MAX_MEMORY_LINES:])
    some = "some of" if any(h.level == "partial" for h in worded) else "part of"
    return (f"I overheard {some} a conversation between {who}{place}, without being part of it: {bits}. "
            f"That is all I heard of it.", 0.3 if len(worded) >= 2 else 0.2)


def store_memories(db, tracker: OverhearTracker, conv_id: int, timeline_id: int, location: str | None,
                   game_time: float) -> dict[int, int]:
    """At the end of the conversation: one 'heard' memory per person who overheard part of it (for someone who
    joined, only what came before they joined). Returns npc_id -> mem_id."""
    if conv_id != tracker.conv_id:
        return {}
    from livingworld.store.minors import is_child
    joined = {npc: seq for npc, seq in db.execute(
        "SELECT npc_id, joined_seq FROM participant WHERE conv_id = ?", (conv_id,)).fetchall()}
    out: dict[int, int] = {}
    for npc_id, b in tracker.by.items():
        if is_child(db, npc_id):
            continue
        heard = b.lines if npc_id not in joined else [h for h in b.lines if h.seq <= (joined[npc_id] or 0)]
        if not heard:
            continue
        content, importance = memory_text(heard, location)
        about = sorted({h.speaker_id for h in heard if h.speaker != "someone" and h.speaker_id != npc_id})
        mem_id = db.execute(
            "INSERT INTO memory (timeline_id, owner_id, kind, content, about_ids_json, location, occurred_gt,"
            " importance, valence, intensity, created_by, source_kind, interpretation, confidence, event_id)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (timeline_id, npc_id, "episodic", content, json.dumps(about), location, game_time, importance,
             0.0, 0.1, "perception", "heard", None, 0.7 if any(h.level == "clear" for h in heard) else 0.4,
             None)).lastrowid
        out[npc_id] = mem_id
    return out
