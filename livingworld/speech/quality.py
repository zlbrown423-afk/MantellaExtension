"""How clearly a line came through: a 0..1 score from the STT engine (when it says) and the words themselves.

The local Whisper model reports per-segment ``avg_logprob`` and ``no_speech_prob``; ``record_segments`` keeps
the last utterance's figures (src/stt/stt.py calls it). Moonshine and server Whisper report nothing, so the
text-only signs carry the score there: many words that are neither English nor a known name, a word stuck
on repeat, noise markers, or a line of one or two broken words.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import asdict, dataclass

from livingworld.speech import lexicon

_lock = threading.Lock()
_last: "SttSignal | None" = None
FRESH_SECONDS = 30.0


@dataclass
class SttSignal:
    avg_logprob: float | None = None
    no_speech_prob: float | None = None
    at: float = 0.0

    def as_dict(self) -> dict:
        return asdict(self)


def record_segments(segments) -> None:
    """Keep the engine's own confidence for the utterance just transcribed (local Whisper segments)."""
    global _last
    try:
        segs = list(segments)
        if not segs:
            return
        total = sum(max(len(getattr(s, "text", "") or ""), 1) for s in segs)
        lp = sum(float(getattr(s, "avg_logprob", 0.0)) * max(len(getattr(s, "text", "") or ""), 1) for s in segs) / total
        ns = max(float(getattr(s, "no_speech_prob", 0.0)) for s in segs)
        with _lock:
            _last = SttSignal(round(lp, 3), round(ns, 3), time.time())
    except Exception:
        pass


def latest(max_age: float = FRESH_SECONDS) -> SttSignal | None:
    with _lock:
        sig = _last
    if sig is None or time.time() - sig.at > max_age:
        return None
    return sig


def clear() -> None:
    global _last
    with _lock:
        _last = None


_NOISE = re.compile(r"\[(?:inaudible|noise|music|blank_audio|silence)\]|\((?:inaudible|noise|music)\)|\*[a-z ]+\*|\.\.\.|…",
                    re.IGNORECASE)


def quality(text: str, signal: SttSignal | None = None, known: set[str] | None = None,
            from_mic: bool = True) -> tuple[float, list[str]]:
    """(score 0..1, reasons it was marked down). Typed text scores 1."""
    if not from_mic:
        return 1.0, []
    reasons: list[str] = []
    score = 1.0
    words = re.findall(r"[A-Za-z][A-Za-z'\-]*", text or "")
    known = known or set()
    if not words:
        return 0.2, ["no words"]
    if _NOISE.search(text or ""):
        score -= 0.35
        reasons.append("noise marker in the transcript")
    long_words = [w for w in words if len(w) >= 3]
    if long_words:
        unknown = [w for w in long_words
                   if not lexicon.is_common(w) and lexicon.norm(w) not in known and lexicon.catalog().exact(w) is None]
        ratio = len(unknown) / len(long_words)
        if ratio > 0.2:
            score -= min(0.6, (ratio - 0.2) * 1.2)
            reasons.append(f"{len(unknown)} of {len(long_words)} words not recognised")
    lowered = [w.lower() for w in words]
    for i in range(len(lowered) - 2):
        if lowered[i] == lowered[i + 1] == lowered[i + 2]:
            score -= 0.3
            reasons.append(f'"{words[i]}" repeated')
            break
    if len(words) <= 2 and not re.search(r"[.!?]$", (text or "").strip()) and any(len(w) <= 2 for w in words):
        score -= 0.15
        reasons.append("very short fragment")
    if signal is not None:
        if signal.avg_logprob is not None:
            # Whisper: around -0.2 is clean speech, below -1 is mostly guessing
            eng = max(0.1, min(1.0, 1.0 + (signal.avg_logprob + 0.35) / 0.9))
            if eng < score:
                reasons.append(f"speech engine unsure (avg log prob {signal.avg_logprob})")
            score = min(score, eng)
        if signal.no_speech_prob is not None and signal.no_speech_prob > 0.6:
            score -= 0.25
            reasons.append(f"speech engine heard mostly noise ({signal.no_speech_prob})")
    return max(0.05, round(score, 3)), reasons
