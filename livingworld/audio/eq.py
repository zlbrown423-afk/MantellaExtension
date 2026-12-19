"""EQ procedure (mic capture design, step 3): which speech-to-text filters, if any, earn their place on this mic.

Works on the calibration recordings only (room silence + the read passages), offline, on this PC:

  1. long-term average speech spectrum of the read speech in 1/3-octave bands (voiced stretches only), and the same
     for room silence;
  2. candidate filters, only where the evidence is clear:
       - a high-pass where room noise is within 3 dB of speech (or louder) in the low bands,
       - notches on mains-hum harmonics found in the silence,
       - at most three broad peaking bands (+-6 dB cap) where speech deviates from a standard speech spectrum by more
         than 6 dB over an octave or more;
  3. an A/B word-error test: the read passages go through the exact speech-to-text path the capture layer uses
     (DC blocker, fixed gain, 16 kHz resampler, filters, soft limiter) with and without each candidate, are
     transcribed by the same engine Mantella uses, and scored against the known text;
  4. a filter is kept only if it lowers the word error count; kept filters are then checked together.

Nothing here touches an audio device or the network. Audio stays where it is; the result is numbers only.
Speech/silence is told apart by level (more than 10 dB over the room's noise floor), so no VAD model is needed."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

import numpy as np

from livingworld.audio import metrics as M
from livingworld.audio.paths import (MAX_BAND_GAIN_DB, STT_RATE, DCBlocker, StreamFilters, StreamResampler,
                                     db_to_lin, soft_limit)

# Standard speech spectrum, normal vocal effort, as 1/3-octave band levels in dB (ANSI S3.5-1997 table 3 spectrum
# levels plus 10*log10(bandwidth); values quoted from memory, so treat them as approximate). Only the SHAPE is used:
# both curves are aligned on their median over 250 Hz - 4 kHz before comparing, and every candidate still has to
# win the word-error test, so a small error here can't put a bad filter into the profile.
SPEECH_REFERENCE_DB = {
    "160": 48.1, "200": 51.1, "250": 52.4, "315": 52.6, "400": 54.3, "500": 54.9, "630": 53.7, "800": 50.9,
    "1000": 48.6, "1250": 47.6, "1600": 45.8, "2000": 44.0, "2500": 40.8, "3150": 40.2, "4000": 39.0, "5000": 35.9,
    "6300": 34.2, "8000": 33.7,
}
COMPARE_LO, COMPARE_HI = 250.0, 4000.0      # alignment range for the reference
BAND_LO, BAND_HI = 160.0, 6300.0            # peaking bands only inside this range (STT path tops out at 8 kHz)
DEVIATION_DB = 6.0                          # a band candidate needs a broad deviation larger than this
HIGHPASS_STEPS = (80, 100, 120, 150, 200)
HUM_EXCESS_DB = 10.0
BLOCK_S = 0.032


# text ------------------------------------------------------------------------------------------------------
_NUM = {"0": "zero", "1": "one", "2": "two", "3": "three", "4": "four", "5": "five", "6": "six", "7": "seven",
        "8": "eight", "9": "nine", "10": "ten"}


def words(text: str) -> list[str]:
    """Lower case, punctuation dropped, apostrophes kept inside words, single digits spelled out."""
    out = []
    for w in re.findall(r"[a-z0-9']+", (text or "").lower()):
        w = w.strip("'")
        if w:
            out.append(_NUM.get(w, w))
    return out


def edit_distance(ref: Sequence[str], hyp: Sequence[str]) -> int:
    """Word-level Levenshtein distance (substitutions + deletions + insertions)."""
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        cur = [i] + [0] * len(hyp)
        for j, h in enumerate(hyp, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h))
        prev = cur
    return prev[-1]


def best_reference(text: str, hyp: str, max_repeats: int = 3) -> tuple[list[str], int]:
    """People asked to 'repeat the passage if you finish early' read it 1-3 times, the last time often only partly.
    Score the hypothesis against every reading length from one full passage up to ``max_repeats`` passages (one
    edit-distance table gives all of them) and keep the length with the fewest errors."""
    base, h = words(text), words(hyp)
    ref = base * max_repeats
    prev = list(range(len(h) + 1))
    best_i, best_e = len(base), None
    for i, r in enumerate(ref, 1):
        cur = [i] + [0] * len(h)
        for j, w in enumerate(h, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != w))
        prev = cur
        if i >= len(base) and (best_e is None or cur[-1] < best_e):
            best_i, best_e = i, cur[-1]
    if best_e is None:                      # empty passage text
        return [], len(h)
    return ref[:best_i], best_e


# signal ----------------------------------------------------------------------------------------------------
def stt_path(audio: np.ndarray, sr: int, gain_db: float, filters: dict[str, Any] | None,
             block: int | None = None) -> np.ndarray:
    """Replay a native-rate recording through the capture layer's speech-to-text path, block by block, exactly as
    AudioCapture.process_block does: DC blocker -> fixed gain -> 16 kHz resampler -> filters -> soft limiter."""
    audio = np.asarray(audio, dtype=np.float32)
    dc, res, flt = DCBlocker(sr), StreamResampler(sr, STT_RATE), StreamFilters(STT_RATE, filters or {})
    g = np.float32(db_to_lin(gain_db))
    block = block or max(1, int(round(BLOCK_S * sr)))
    out = []
    for i in range(0, len(audio), block):
        a = (dc.process(audio[i:i + block]) * g).astype(np.float32)
        out.append(soft_limit(flt.process(res.process(a))))
    return np.concatenate(out) if out else np.zeros(0, dtype=np.float32)


def level_mask(audio: np.ndarray, sr: int, floor_db: float, margin_db: float = 10.0) -> tuple[np.ndarray, np.ndarray]:
    """Per-sample and per-block speech mask by level: blocks more than ``margin_db`` above the room floor."""
    bs = max(1, int(round(BLOCK_S * sr)))
    n = len(audio) // bs
    if n == 0:
        return np.zeros(len(audio), dtype=bool), np.zeros(0, dtype=bool)
    blocks = np.asarray(audio[:n * bs], dtype=np.float64).reshape(n, bs)
    lv = 10 * np.log10(np.maximum(np.mean(blocks ** 2, axis=1), 1e-12))
    on = lv > floor_db + margin_db
    mask = np.zeros(len(audio), dtype=bool)
    mask[:n * bs] = np.repeat(on, bs)
    return mask, on


def chunks_for_stt(audio16k: np.ndarray, max_s: float = 15.0, min_gap_s: float = 0.25,
                   floor_db: float | None = None) -> list[np.ndarray]:
    """Split a long 16 kHz read into pieces Mantella would also hand the recogniser (a few seconds to max_s),
    cutting in the quietest pause. The same cut points are reused for every filter, so the A/B is fair."""
    return [audio16k[a:b] for a, b in cut_points(audio16k, max_s, min_gap_s, floor_db)]


def cut_points(audio16k: np.ndarray, max_s: float = 15.0, min_gap_s: float = 0.25,
               floor_db: float | None = None) -> list[tuple[int, int]]:
    sr, bs = STT_RATE, int(BLOCK_S * STT_RATE)
    n = len(audio16k) // bs
    if n == 0:
        return [(0, len(audio16k))] if len(audio16k) else []
    lv = 10 * np.log10(np.maximum(np.mean(np.asarray(audio16k[:n * bs], np.float64).reshape(n, bs) ** 2, axis=1),
                                  1e-12))
    floor = floor_db if floor_db is not None else float(np.percentile(lv, 10))
    quiet = lv < floor + 6.0
    max_blocks = int(max_s / BLOCK_S)
    min_gap = max(1, int(min_gap_s / BLOCK_S))
    out, start = [], 0
    while start < n:
        if n - start <= max_blocks:
            out.append((start * bs, len(audio16k)))
            break
        window = quiet[start + max_blocks // 3:start + max_blocks]
        cut = None
        run = 0
        for i, q in enumerate(window):          # last pause long enough inside the window
            run = run + 1 if q else 0
            if run >= min_gap:
                cut = start + max_blocks // 3 + i - run // 2
        if cut is None:
            seg = lv[start + max_blocks // 3:start + max_blocks]
            cut = start + max_blocks // 3 + int(np.argmin(seg))
        out.append((start * bs, cut * bs))
        start = cut
    return [(a, b) for a, b in out if b - a > bs * 8]


# candidates ------------------------------------------------------------------------------------------------
@dataclass
class Candidate:
    name: str
    filters: dict[str, Any]
    why: str


def aligned_deviation(speech_bands: dict[str, float]) -> dict[str, float]:
    """Speech level minus the reference, per band, after aligning the two on their median over 250 Hz - 4 kHz."""
    common = [k for k in SPEECH_REFERENCE_DB if k in speech_bands]
    if not common:
        return {}
    raw = {k: speech_bands[k] - SPEECH_REFERENCE_DB[k] for k in common}
    mid = [v for k, v in raw.items() if COMPARE_LO <= float(k) <= COMPARE_HI]
    off = float(np.median(mid)) if mid else float(np.median(list(raw.values())))
    return {k: round(v - off, 1) for k, v in raw.items()}


def propose(speech_bands: dict[str, float], noise_bands: dict[str, float], hum_base: int | None,
            hum_excess: dict[int, float] | None = None) -> list[Candidate]:
    out: list[Candidate] = []
    # high-pass: highest low band (<= 200 Hz) where the room is within 3 dB of the speech
    noisy = [float(k) for k in speech_bands if float(k) <= 200 and k in noise_bands
             and noise_bands[k] >= speech_bands[k] - 3.0]
    if noisy:
        top = max(noisy) * 2 ** (1 / 6)            # upper edge of that band
        hp = next((h for h in HIGHPASS_STEPS if h >= top), HIGHPASS_STEPS[-1])
        out.append(Candidate(f"highpass {hp} Hz", {"highpass_hz": hp},
                             f"room noise is within 3 dB of speech up to {max(noisy):g} Hz"))
    # notches on hum harmonics
    if hum_base:
        hs = [h for h, e in sorted((hum_excess or {}).items()) if e >= HUM_EXCESS_DB] or [1, 2, 3]
        freqs = [float(hum_base * h) for h in hs][:5]
        out.append(Candidate(f"hum notches {hum_base} Hz", {"notch_hz": freqs},
                             f"mains hum at {', '.join(f'{f:g}' for f in freqs)} Hz in the room silence"))
    # broad bands: >= 3 adjacent 1/3-octave bands (one octave) whose deviation exceeds 6 dB, same sign
    dev = aligned_deviation(speech_bands)
    keys = [k for k in SPEECH_REFERENCE_DB if k in dev and BAND_LO <= float(k) <= BAND_HI]
    runs: list[list[str]] = []
    cur: list[str] = []
    for k in keys:
        if cur and abs(dev[k]) > DEVIATION_DB and np.sign(dev[k]) == np.sign(dev[cur[-1]]):
            cur.append(k)
            continue
        if len(cur) >= 3:
            runs.append(cur)
        cur = [k] if abs(dev[k]) > DEVIATION_DB else []
    if len(cur) >= 3:
        runs.append(cur)
    runs.sort(key=lambda r: -abs(float(np.mean([dev[k] for k in r]))) * len(r))
    for r in runs[:3]:
        lo, hi = float(r[0]), float(r[-1])
        f0 = float(np.sqrt(lo * hi))
        octaves = max(1.0, np.log2(hi / lo) + 1 / 3)
        q = round(float(np.sqrt(2 ** octaves) / (2 ** octaves - 1)), 2)
        gain = round(float(-np.clip(np.mean([dev[k] for k in r]), -MAX_BAND_GAIN_DB, MAX_BAND_GAIN_DB)), 1)
        out.append(Candidate(f"band {f0:.0f} Hz {gain:+.1f} dB", {"bands": [{"f": round(f0), "gain_db": gain, "q": q}]},
                             f"speech is {-gain:+.1f} dB off a standard speech spectrum from {lo:g} to {hi:g} Hz"))
    return out


def merge(filter_sets: Sequence[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for f in filter_sets:
        if "highpass_hz" in f:
            out["highpass_hz"] = max(out.get("highpass_hz", 0), f["highpass_hz"])
        if f.get("notch_hz"):
            out["notch_hz"] = sorted(set(out.get("notch_hz", [])) | set(f["notch_hz"]))
        if f.get("bands"):
            out["bands"] = out.get("bands", []) + list(f["bands"])
    return out


# A/B -------------------------------------------------------------------------------------------------------
@dataclass
class Passage:
    """One known-text recording at its native rate."""
    name: str
    audio: np.ndarray
    sample_rate: int
    text: str


@dataclass
class Score:
    errors: int
    words: int

    @property
    def wer(self) -> float:
        return round(self.errors / self.words, 3) if self.words else 1.0


@dataclass
class EqResult:
    baseline: Score
    tried: list[dict[str, Any]] = field(default_factory=list)
    kept: dict[str, Any] = field(default_factory=dict)
    final: Score | None = None
    spectrum: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {"baseline_wer": self.baseline.wer, "baseline_errors": self.baseline.errors,
                "words": self.baseline.words, "tried": self.tried, "kept_filters": self.kept,
                "final_wer": self.final.wer if self.final else self.baseline.wer,
                "final_errors": self.final.errors if self.final else self.baseline.errors,
                "spectrum": self.spectrum, "notes": self.notes}


Transcribe = Callable[[np.ndarray], str]


def score(passages: Sequence[Passage], gain_db: float, filters: dict[str, Any], transcribe: Transcribe,
          cuts: dict[str, list[tuple[int, int]]], noise_floor_db: float | None = None) -> Score:
    errors = total = 0
    for p in passages:
        a16 = stt_path(p.audio, p.sample_rate, gain_db, filters)
        if p.name not in cuts:
            cuts[p.name] = cut_points(a16)
        hyp = " ".join(transcribe(a16[a:b]) for a, b in cuts[p.name])
        ref, e = best_reference(p.text, hyp)
        errors += e
        total += len(ref)
    return Score(errors, total)


def run_eq(passages: Sequence[Passage], silence: np.ndarray, silence_sr: int, gain_db: float,
           transcribe: Transcribe, min_gain_words: int = 1) -> EqResult:
    """The whole procedure. ``transcribe`` takes 16 kHz float32 and returns text (Mantella's own engine on the PC,
    a fake in tests). A candidate is kept only if it removes at least ``min_gain_words`` word errors."""
    floor = M.noise_floor_db(silence, silence_sr) if len(silence) else -90.0
    longest = max(passages, key=lambda p: len(p.audio))
    mask, _ = level_mask(longest.audio, longest.sample_rate, floor)
    speech_bands = M.third_octave_db(longest.audio, longest.sample_rate, mask=mask)
    noise_bands = M.third_octave_db(silence, silence_sr) if len(silence) else {}
    hum = M.detect_hum(silence, silence_sr) if len(silence) >= silence_sr else M.Hum(None)
    cands = propose(speech_bands, noise_bands, hum.base_hz, hum.excess_db)

    cuts: dict[str, list[tuple[int, int]]] = {}
    base = score(passages, gain_db, {}, transcribe, cuts)
    res = EqResult(base, spectrum={"noise_floor_db": round(floor, 1), "speech_bands_db": speech_bands,
                                   "noise_bands_db": noise_bands, "deviation_db": aligned_deviation(speech_bands),
                                   "hum_hz": hum.base_hz})
    if not cands:
        res.notes.append("No filter candidates: the spectrum shows no low-end noise, hum or broad coloration.")
    winners: list[tuple[Candidate, Score]] = []
    for c in cands:
        s = score(passages, gain_db, c.filters, transcribe, cuts)
        keep = s.errors <= base.errors - min_gain_words
        res.tried.append({"name": c.name, "filters": c.filters, "why": c.why, "wer": s.wer, "errors": s.errors,
                          "kept": keep})
        if keep:
            winners.append((c, s))
    if winners:
        combo = merge([c.filters for c, _ in winners])
        best_c, best_s = min(winners, key=lambda w: w[1].errors)
        if len(winners) > 1:
            s = score(passages, gain_db, combo, transcribe, cuts)
            if s.errors <= best_s.errors:
                res.kept, res.final = combo, s
            else:
                res.kept, res.final = best_c.filters, best_s
                res.notes.append(f"Kept filters together did worse ({s.errors} errors) than '{best_c.name}' alone "
                                 f"({best_s.errors}); keeping that one only.")
        else:
            res.kept, res.final = best_c.filters, best_s
    elif cands:
        res.notes.append("No candidate lowered the word error count; the speech-to-text path stays unfiltered.")
    res.notes.append("Noise suppression not tested: no RNNoise binding is installed, and the design keeps it off "
                     "unless an A/B test shows fewer errors.")
    return res
