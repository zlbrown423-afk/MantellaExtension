"""EQ analysis (mic capture design, step 3), run on the PC from the MantellaExtension folder in Mantella's venv:

    python -m tools.voice_lab.eq                     analyse the active mic's calibration recordings (dry run)
    python -m tools.voice_lab.eq --apply             ... and write the filters that earned their place to its profile
    python -m tools.voice_lab.eq --mic "Steam"       pick another calibrated mic by (part of) its name
    python -m tools.voice_lab.eq --stt moonshine:tiny/quantized    choose the recogniser (default: Mantella's own,
                                                     read from config.ini)

Reads Documents\\My Games\\Mantella\\data\\audio\\calibration\\<mic>\\{silence,normal,loud,quiet}.wav (made by the
calibration page), runs livingworld.audio.eq, prints a short report and writes the numbers (no audio, no
transcripts) to data\\audio\\eq_reports\\<mic>_<time>.json. Recordings never leave the PC."""
from __future__ import annotations

import argparse
import configparser
import json
import os
import sys
import time
import wave
from pathlib import Path
from typing import Any

import numpy as np

from livingworld.audio import eq as EQ
from livingworld.audio.profile import MicProfile, ProfileStore, profile_key
from tools.voice_lab.calibration import STEP_BY_ID
from tools.voice_lab.storage import default_root, mic_slug

PASSAGE_STEPS = ("normal", "loud", "quiet")


def read_audio(path: Path) -> tuple[np.ndarray, int]:
    try:
        import soundfile as sf
        audio, sr = sf.read(str(path), dtype="float32", always_2d=True)
        return audio[:, 0].copy(), int(sr)
    except ImportError:
        pass
    with wave.open(str(path), "rb") as wf:
        sr, ch, width = wf.getframerate(), wf.getnchannels(), wf.getsampwidth()
        raw = wf.readframes(wf.getnframes())
    if width != 2:
        raise ValueError(f"{path}: install soundfile to read non-16-bit WAV")
    audio = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    return (audio.reshape(-1, ch)[:, 0] if ch > 1 else audio).copy(), sr


def calibrated_mics(root: Path) -> list[Path]:
    d = root / "calibration"
    if not d.exists():
        return []
    return sorted((p for p in d.iterdir() if (p / "silence.wav").exists() and (p / "normal.wav").exists()),
                  key=lambda p: (p / "normal.wav").stat().st_mtime, reverse=True)


def profile_for_folder(store: ProfileStore, folder: Path) -> tuple[str | None, MicProfile | None]:
    for key, prof in store.all().items():
        if mic_slug(f"{prof.device_name}_{prof.hostapi}") == folder.name:
            return key, prof
    return None, None


def pick_folder(root: Path, store: ProfileStore, mic: str | None) -> Path | None:
    folders = calibrated_mics(root)
    if not folders:
        return None
    if mic:
        want = mic_slug(mic)
        hits = [f for f in folders if want in f.name]
        return hits[0] if hits else None
    active = store.active()
    if active is not None:
        slug = mic_slug(f"{active.device_name}_{active.hostapi}")
        for f in folders:
            if f.name == slug:
                return f
    return folders[0]


def mantella_stt_spec(save_folder: Path) -> tuple[str, str | None]:
    """The recogniser Mantella is set to, from config.ini: ('moonshine:tiny/quantized', models_dir) or
    ('whisper:base', None). Falls back to Mantella's default (Moonshine tiny, quantized)."""
    cfg = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        cfg.read(save_folder / "config.ini", encoding="utf-8")
    except (OSError, configparser.Error):
        pass

    def get(key: str, default: str = "") -> str:
        for sec in cfg.sections():
            if cfg.has_option(sec, key):
                return cfg.get(sec, key).strip()
        return default

    if get("stt_service", "Moonshine").lower() == "whisper":
        return f"whisper:{get('whisper_model_size', 'base')}", None
    model = get("moonshine_model_size", "moonshine/tiny/quantized")
    name = model.split("/", 1)[1] if model.startswith("moonshine/") else model
    folder = get("moonshine_folder")
    models_dir = None
    if folder:
        cand = Path(folder).parent / model
        if (cand / "encoder_model.onnx").exists():
            models_dir = str(cand)
    return f"moonshine:{name}", models_dir


def load_passages(folder: Path) -> list[EQ.Passage]:
    out = []
    for sid in PASSAGE_STEPS:
        p = folder / f"{sid}.wav"
        if p.exists():
            audio, sr = read_audio(p)
            out.append(EQ.Passage(sid, audio, sr, STEP_BY_ID[sid].text))
    return out


def apply_to_profile(store: ProfileStore, key: str, prof: MicProfile, result: EQ.EqResult, stt_name: str) -> None:
    prof.stt_filters = dict(result.kept)
    prof.eq_result = {"date": time.strftime("%Y-%m-%d %H:%M:%S"), "stt": stt_name,
                      "baseline_wer": result.baseline.wer, "final_wer": (result.final or result.baseline).wer,
                      "tried": [{k: t[k] for k in ("name", "wer", "kept")} for t in result.tried]}
    store.save(prof, make_active=(store.active() is not None and profile_key(store.active().device_name,
                                                                              store.active().hostapi) == key))


def report_lines(folder: Path, stt_name: str, gain: float, result: EQ.EqResult) -> list[str]:
    r = result
    lines = [f"Mic: {folder.name}   recogniser: {stt_name}   fixed gain {gain:+.1f} dB",
             f"Without filters: {r.baseline.errors} word errors in {r.baseline.words} words (WER {r.baseline.wer:.1%})"]
    for t in r.tried:
        lines.append(f"  {'KEEP' if t['kept'] else 'drop'}  {t['name']:<28} WER {t['wer']:.1%} ({t['errors']} errors)"
                     f"  - {t['why']}")
    if r.kept:
        f = r.final or r.baseline
        lines.append(f"Kept: {json.dumps(r.kept)}  -> WER {f.wer:.1%} ({f.errors} errors)")
    else:
        lines.append("Kept: nothing. The speech-to-text path stays unfiltered.")
    lines += [f"Note: {n}" for n in r.notes]
    return lines


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.voice_lab.eq", description=__doc__.splitlines()[0])
    ap.add_argument("--data-dir", help="audio folder (default Documents\\My Games\\Mantella\\data\\audio)")
    ap.add_argument("--mic", help="calibrated mic by (part of) its name; default the active profile's")
    ap.add_argument("--stt", help="whisper:<model> | moonshine:<tiny|base>[/precision]; default Mantella's setting")
    ap.add_argument("--apply", action="store_true", help="write the kept filters to that mic's profile")
    args = ap.parse_args(argv)

    root = Path(args.data_dir) if args.data_dir else default_root()
    store = ProfileStore(root)
    folder = pick_folder(root, store, args.mic)
    if folder is None:
        print(f"No calibration recordings found under {root / 'calibration'}. Run the calibration page "
              "(python -m tools.voice_lab, then /calibrate) and record at least Room silence and Normal speech.")
        return 2
    passages = load_passages(folder)
    silence, silence_sr = read_audio(folder / "silence.wav")
    key, prof = profile_for_folder(store, folder)
    gain = float(prof.analysis_gain_db or 0.0) if prof else 0.0

    from tools.voice_lab.stt import Transcriber
    spec, models_dir = (args.stt, None) if args.stt else mantella_stt_spec(root.parent.parent)
    print(f"Loading speech-to-text {spec} ...")
    stt = Transcriber(spec, models_dir=models_dir)
    print(f"Analysing {', '.join(p.name for p in passages)} from {folder} ...")
    result = EQ.run_eq(passages, silence, silence_sr, gain, stt.transcribe)

    lines = report_lines(folder, stt.name, gain, result)
    print("\n".join(lines))
    out_dir = root / "eq_reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{folder.name}_{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps({"mic": folder.name, "profile": key, "stt": stt.name, "gain_db": gain,
                               **result.to_json()}, indent=2), encoding="utf-8")
    print(f"Numbers written to {out}")
    if args.apply:
        if prof is None or key is None:
            print("No saved profile for this mic: save one on the calibration page first. Nothing applied.")
            return 1
        apply_to_profile(store, key, prof, result, stt.name)
        print(f"Profile '{key}' updated: stt_filters = {json.dumps(prof.stt_filters)}. Takes effect at the next "
              "conversation when MANTELLA_LW_AUDIO_V2=1.")
    else:
        print("Dry run: profile not changed. Add --apply to write the kept filters.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
