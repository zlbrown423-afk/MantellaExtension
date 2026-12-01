"""The speech layer for one Mantella session: normalize, interpret, safeguard, note, audit.

``SpeechLayer.process(raw, ctx)`` runs once per player line, before the LLM prompt is built, and returns a
``Turn``: the text the NPCs hear, the notes to add to the player's message, and the clarification verdict.
It keeps the last few lines for context and remembers the last turn so the rest of the Living World can
look up the corrected text for a raw line (``heard_as``) and hold back actions (``hold``).
"""
from __future__ import annotations

import collections
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from livingworld import speech
from livingworld.speech import audit, intent as intent_mod, safeguard, vocabulary
from livingworld.speech.normalize import KNOWN, Normalized, SpeechContext, normalize
from livingworld.speech.quality import SttSignal

_BASIC = {"follow", "hold", "attack", "retreat", "release"}   # plain orders the NPC needs no gloss for


@dataclass
class Turn:
    normalized: Normalized
    intent: intent_mod.Intent | None
    verdict: safeguard.Verdict
    notes: list[str] = field(default_factory=list)
    held: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return self.normalized.text

    def record(self) -> dict[str, Any]:
        return {
            "normalized": self.normalized.as_dict(),
            "intent": self.intent.as_dict() if self.intent else None,
            "verdict": self.verdict.as_dict(),
            "notes": list(self.notes),
            "held_actions": list(self.held),
        }


class SpeechLayer:
    def __init__(self, audit_path: str | None = None, hearing_notes: bool = True) -> None:
        self.audit_path = audit_path if speech.audit_enabled() else None
        self.hearing_notes = hearing_notes      # the hearing module already notes known mishearings
        self.rewrite = speech.rewrite_enabled()
        self.intents = speech.intent_enabled()
        self.clarify = speech.clarify_enabled()
        self.recent: collections.deque[str] = collections.deque(maxlen=10)
        self.last: Turn | None = None
        self._lock = threading.Lock()
        self._audit_extra: dict[str, Any] = {}

    def heard_line(self, text: str) -> None:
        """A line someone said (NPC or player), kept as context for names said recently."""
        if text and text.strip():
            self.recent.append(text.strip())

    def process(self, raw: str, ctx: SpeechContext, signal: SttSignal | None = None,
                audit_extra: dict[str, Any] | None = None) -> Turn:
        ctx.recent = list(self.recent) + list(ctx.recent)
        norm = normalize(raw, ctx, signal, rewrite=self.rewrite)
        it = intent_mod.interpret(norm.text, ctx.people, ctx.player_name) if (self.intents or self.clarify) else None
        verdict = safeguard.decide(norm, it) if (self.clarify and it is not None) else safeguard.Verdict()
        turn = Turn(norm, it, verdict)
        turn.notes = self._notes(turn, ctx)
        with self._lock:
            self.last = turn
            self._audit_extra = dict(audit_extra or {})
        self.heard_line(norm.text)
        self._audit(turn)
        return turn

    def heard_as(self, raw: str) -> str:
        """The corrected text for a raw line this layer just processed; the line itself otherwise."""
        with self._lock:
            t = self.last
        if t is not None and raw is not None and raw.strip() == t.normalized.raw.strip():
            return t.normalized.text
        return raw

    def hold(self, actions: list) -> list:
        """Tool calls for the reply to the last line: consequential ones are held while it needs clarifying."""
        with self._lock:
            t = self.last
        if t is None or not t.verdict.clarify or not actions:
            return actions
        kept, dropped = safeguard.hold_actions(actions)
        if dropped:
            with self._lock:
                t.held += dropped
            self._audit(t, update=True)
        return kept

    def turn_done(self) -> None:
        """The player spoke again or the conversation ended: the hold no longer applies."""
        with self._lock:
            self.last = None

    # ---- notes for the NPC ----

    def _notes(self, turn: Turn, ctx: SpeechContext) -> list[str]:
        player = ctx.player_name or "The player"
        notes: list[str] = []
        maybe = [c for c in turn.normalized.noted() if not (self.hearing_notes and c.context == KNOWN)]
        if maybe:
            notes.append(f"{player}'s words may have been misheard: "
                         + "; ".join(f'"{c.heard}" may be "{c.meant}"' for c in maybe) + ".")
        it = turn.intent
        if self.intents and it is not None:
            order = self._order_note(it, player) if it.kind == intent_mod.COMMAND else None
            if order:
                notes.append(order)
            if it.modern_terms:
                notes.append(self._vocabulary_note(turn.text, it, ctx, player))
        if turn.verdict.clarify:
            reasons = "; ".join(dict.fromkeys(turn.verdict.reasons))
            ask = ""
            if turn.verdict.readings:
                ask = " (for example: " + " or ".join(f'"{r}"' for r in turn.verdict.readings[:2]) + "?)"
            notes.append(f"{player}'s order was not clear enough to act on: {reasons}. Do not carry it out yet and do "
                         f"not guess. Ask {player}, briefly and in character, what exactly they want{ask}.")
        return notes

    def _order_note(self, it: intent_mod.Intent, player: str) -> str | None:
        parts = [p for p in it.parts if p.kind == intent_mod.COMMAND and (p.action or p.action_words)]
        if not parts:
            return None
        worth = (it.modern_terms or len(parts) > 1 or any(len(p.targets) > 1 for p in parts)
                 or any(p.action and p.action not in _BASIC for p in parts)
                 or any(p.target_words and p.target_words.lower() not in ("you",) and p.targets for p in parts if p.action))
        if not worth:
            return None
        bits = []
        for p in parts:
            who = " and ".join(p.targets) if p.targets else "someone (not said who)"
            what = p.gloss or p.action_words
            if p.action == "attack":
                what = f"attack ({p.action_words})"
            where = f", at {p.location}" if p.location else ""
            why = f", {p.objective}" if p.objective else ""
            bits.append(f"{who}: {what}{where}{why}")
        lead = "What {0} is asking".format(player)
        if it.sarcasm:
            lead += " (though it may be said mockingly)"
        return lead + ": " + "; ".join(bits) + "."

    def _vocabulary_note(self, text: str, it: intent_mod.Intent, ctx: SpeechContext, player: str) -> str:
        found = vocabulary.find(text)
        meanings = {f.words.lower(): f.concept for f in found}
        words = []
        for w in it.modern_terms[:4]:
            concept = next((c for k, c in meanings.items() if w in k), None)
            words.append(f'"{w}" ({concept.gloss})' if concept is not None and concept.key != "attack" else f'"{w}"')
        concept = found[0].concept if found else None
        who = []
        for person in ctx.people[:4]:
            bg = vocabulary.background(person.name, person.bio, person.is_guard)
            who.append(f"{person.name} {vocabulary.grasp(bg, concept)}")
        return (f"{player} used outlandish words: " + ", ".join(words) + ". " + "; ".join(who)
                + ". Understand the meaning, but answer in your own words, never these.")

    # ---- audit ----

    def _audit(self, turn: Turn, update: bool = False) -> None:
        if not self.audit_path:
            return
        rec = turn.record()
        rec.update(self._audit_extra)
        if update:
            rec["update"] = "actions held"
        rec["timestamp"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(turn.normalized.at))
        try:
            audit.write(self.audit_path, rec)
        except OSError:
            pass
