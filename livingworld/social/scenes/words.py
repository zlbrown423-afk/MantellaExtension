"""Step-back phrases: the player leaving the gathered NPCs to talk among themselves."""
from __future__ import annotations

import re

_GROUP = r"(?:you two|you three|you four|you both|both of you|you all|all of you|the two of you|the three of you|you lot)"
PATTERNS = [
    rf"\b(?:i(?:'ll| will)|let me|i'm going to|i am going to|i'll just)\s+(?:leave|let)\s+(?:you|{_GROUP})\b"
    r"(?:\s+(?:two|three|both|all))?\s+(?:to it|to talk|to chat|talk|chat|be|alone|to get acquainted|get acquainted|"
    r"to get to know each other|get to know each other|to your conversation|to catch up|catch up)",
    rf"\b{_GROUP}\s+(?:should\s+|can\s+|could\s+)?(?:talk|chat|catch up)(?:\s+(?:for a (?:bit|while)|to each other|"
    r"together|amongst yourselves|among yourselves))?\s*[.!]*$",
    rf"\b{_GROUP}\s+(?:should\s+|can\s+|could\s+)?get (?:acquainted|to know each other)\b",
    r"\bget to know each other\b",
    r"\b(?:i(?:'ll| will)|let me)\s+(?:step back|step away|give you (?:two |three |both |all )?(?:some )?(?:room|space))",
    r"\bi'm stepping (?:back|away)\b",
    r"\btalk amongst yourselves\b|\btalk among yourselves\b",
]
_COMPILED = [re.compile(p, re.IGNORECASE) for p in PATTERNS]


def is_step_back(text: str) -> bool:
    text = re.sub(r"\s+", " ", (text or "").replace("’", "'")).strip()
    return any(p.search(text) for p in _COMPILED)
