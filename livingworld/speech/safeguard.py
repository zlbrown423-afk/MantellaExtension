"""Ambiguity safeguards: never turn a weak or ambiguous transcript into a consequential action.

- High confidence: go ahead.
- Moderate: go ahead on the contextual reading (the NPC gets notes on likely mishearings).
- Low, or an order whose meaning hangs on a doubtful word: the NPC asks the player to clarify, and
  consequential game actions (attack, follow, travel, give, release...) are held back for that reply.

``decide`` gives a ``Verdict``; ``hold_actions`` drops the held tool calls.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from livingworld.speech.intent import COMMAND, Intent
from livingworld.speech.normalize import APPLY, Normalized

# Words a noisy line can turn into another word that means something very different, as an order.
# (pattern on the heard line, the other reading). Only checked in orders.
CONFUSABLE: list[tuple[re.Pattern, str, str]] = [   # (frame, word as heard, the other word)
    (re.compile(r"\b(?i:stay)\s+(?:(?i:him|her|them|it|the\s+\w+)|[A-Z][a-z]+)\b(?!\s+(?:here|there|put|close|back|company))"), "stay", "slay"),
    (re.compile(r"\bslay\s+(?:here|there|put|back|close|with\s+(?:me|him|her|them))\b", re.IGNORECASE), "slay", "stay"),
    (re.compile(r"\blet\s+(?:him|her|them)\s+know\b", re.IGNORECASE), "know", "go"),
    (re.compile(r"\blet\s+(?:him|her|them)\s+go\b", re.IGNORECASE), "go", "know"),
    (re.compile(r"\bhire\s+(?:him|her|them|the\s+\w+)\b", re.IGNORECASE), "hire", "fire on"),
    (re.compile(r"\bfire\s+(?:him|her|them)\b", re.IGNORECASE), "fire", "hire"),
    (re.compile(r"\bsteal\s+(?:it|this|that|the\s+\w+)\b", re.IGNORECASE), "steal", "seal"),
    (re.compile(r"\bseal\s+(?:it|this|that|the\s+\w+)\b(?!\s+(?:off|up|shut))", re.IGNORECASE), "seal", "steal"),
    (re.compile(r"\bfree\s+(?:him|her|them)\b", re.IGNORECASE), "free", "three"),
]
# Readings that are flagged however clearly the line came through: the frame itself is odd
_ALWAYS = {"slay", "stay"}   # "stay him" / "slay here" make no sense either way

# Tool calls that are safe on a turn that waits for clarification
HARMLESS_ACTIONS = {
    "mantella_npc_emote", "mantella_npc_listen", "mantella_npc_vision", "mantella_npc_givedirections",
    "mantella_npc_shareconversation", "mantella_npc_offended_no", "mantella_npc_lw_mood",
}


@dataclass
class Verdict:
    clarify: bool = False
    reasons: list[str] = field(default_factory=list)
    readings: list[str] = field(default_factory=list)   # the different things the player may have meant

    def as_dict(self) -> dict:
        return asdict(self)


def decide(norm: Normalized, intent: Intent) -> Verdict:
    v = Verdict()
    if intent.kind != COMMAND:
        return v   # a question or a remark can always be answered; only orders can do harm
    confusions: list[tuple[str, str]] = []
    for rx, word, other in CONFUSABLE:
        m = rx.search(norm.text)
        if m and (other in _ALWAYS or norm.stt_quality < APPLY):
            heard = m.group(0)
            confusions.append((heard, re.sub(rf"\b{word}\b", other, heard, count=1, flags=re.IGNORECASE)))
    if not intent.consequential and not confusions:
        return v
    if norm.tier == "low":
        v.reasons.append("the words came through badly (" + (", ".join(norm.stt_reasons) or "low confidence") + ")")
    for part in intent.parts:
        if not part.consequential:
            continue
        v.reasons.extend(part.ambiguities)
        # the target, or the order's key word, rests on a doubtful correction
        for c in norm.corrections:
            if not c.applied and c.heard.lower() in part.text.lower():
                v.reasons.append(f'"{c.heard}" may be "{c.meant}"')
                v.readings += [part.text, part.text.replace(c.heard, c.meant)]
    for heard, other in confusions:
        v.reasons.append(f'"{heard}" could also have been "{other}"')
        v.readings += [heard, other]
    v.clarify = bool(v.reasons)
    return v


def hold_actions(actions: list) -> tuple[list, list[str]]:
    """(kept, dropped identifiers): only harmless tool calls go to the game while clarification is pending."""
    kept, dropped = [], []
    for a in actions or []:
        ident = a.get("identifier") if isinstance(a, dict) else getattr(a, "identifier", None)
        if ident is None or ident in HARMLESS_ACTIONS:
            kept.append(a)
        else:
            dropped.append(str(ident))
    return kept, dropped
