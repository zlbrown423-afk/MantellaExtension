"""EQ procedure (step 3) and the Microphone tab (step 6), with synthetic audio and a fake recogniser: no device,
no model, no network."""
from __future__ import annotations

import json

import numpy as np
import pytest

from livingworld.audio import eq as EQ
from livingworld.audio import settings, ui_tab
from livingworld.audio.profile import MicProfile, ProfileStore, profile_key
from tools.voice_lab.calibration import RAINBOW

SR = 48000
RNG = np.random.default_rng(7)


def speechlike(dur, amp=0.1, sr=SR, f0=150):
    t = np.arange(int(dur * sr)) / sr
    sig = sum(np.sin(2 * np.pi * f0 * k * t) / k for k in range(1, 20) if f0 * k < 6000)
    env = np.clip(np.sin(2 * np.pi * 0.8 * t), 0, None) ** 0.5
    return (amp * sig * env / 2).astype(np.float32)


def hum(dur, amp=0.02, base=60, sr=SR):
    t = np.arange(int(dur * sr)) / sr
    return (amp * sum(np.sin(2 * np.pi * base * h * t) / h for h in (1, 2, 3))).astype(np.float32)


def noise(dur, amp=1e-4, sr=SR):
    return (amp * RNG.standard_normal(int(dur * sr))).astype(np.float32)


def hum_ratio(a16):
    spec = np.abs(np.fft.rfft(a16)) ** 2
    f = np.fft.rfftfreq(len(a16), 1 / 16000)
    sel = np.zeros_like(f, dtype=bool)
    for h in (60, 120, 180):
        sel |= np.abs(f - h) < 3
    return spec[sel].sum() / max(spec.sum(), 1e-12)


def fake_stt(text, hum_errors=6):
    """Drops ``hum_errors`` words whenever audible hum remains: a recogniser that hum confuses."""
    ws = text.split()

    def transcribe(a16):
        if len(a16) == 0:
            return ""
        return " ".join(ws[hum_errors:]) if hum_ratio(a16) > 0.01 else text
    return transcribe


# text -----------------------------------------------------------------------------------------------------------
def test_words_and_edit_distance():
    assert EQ.words("When the sunlight, strikes 3 raindrops!") == ["when", "the", "sunlight", "strikes", "three", "raindrops"]
    assert EQ.edit_distance("a b c d".split(), "a x c".split()) == 2
    assert EQ.edit_distance([], "a b".split()) == 2


def test_best_reference_handles_repeated_reading():
    once = "the rainbow is a division of white light"
    ref, e = EQ.best_reference(once, once + " the rainbow is a")
    assert e == 0 and len(ref) == len(EQ.words(once)) + 4
    ref, e = EQ.best_reference(once, once)
    assert e == 0


# signal ---------------------------------------------------------------------------------------------------------
def test_stt_path_matches_rate_and_leaves_quiet_signal_alone():
    x = speechlike(2.0, amp=0.05)
    y = EQ.stt_path(x, SR, 0.0, {})
    assert abs(len(y) - len(x) // 3) < 2000
    assert np.max(np.abs(y)) < 0.9
    loud = EQ.stt_path(x * 30, SR, 0.0, {})
    assert np.max(np.abs(loud)) < 1.0          # soft limiter protects the int16 writer


def test_stt_path_notch_removes_hum():
    x = speechlike(3.0) + hum(3.0)
    raw = EQ.stt_path(x, SR, 0.0, {})
    notched = EQ.stt_path(x, SR, 0.0, {"notch_hz": [60.0, 120.0, 180.0]})
    assert hum_ratio(notched[16000:]) < hum_ratio(raw[16000:]) / 10


def test_cut_points_cover_long_audio_in_pieces():
    a16 = np.concatenate([speechlike(1.0, sr=16000), np.zeros(8000, np.float32)] * 25)
    cuts = EQ.cut_points(a16, max_s=10)
    assert len(cuts) >= 3
    assert all((b - a) / 16000 <= 10.01 for a, b in cuts)
    assert cuts[0][0] == 0 and cuts[-1][1] == len(a16)


# candidates -----------------------------------------------------------------------------------------------------
def test_propose_hum_highpass_and_band():
    ref = EQ.SPEECH_REFERENCE_DB
    speech = dict(ref)
    for k in ("1600", "2000", "2500", "3150"):      # +10 dB presence peak over an octave+
        speech[k] = ref[k] + 10
    speech.update({"63": -40.0, "80": -38.0, "100": -36.0, "125": -35.0})
    noise_b = {"63": -38.0, "80": -37.0, "100": -50.0, "125": -60.0}
    cands = EQ.propose(speech, noise_b, 60, {1: 20.0, 2: 15.0, 3: 4.0})
    names = [c.name for c in cands]
    hp = next(c for c in cands if "highpass_hz" in c.filters)
    assert hp.filters["highpass_hz"] == 100                # noise wins at 63 and 80 Hz
    notch = next(c for c in cands if "notch_hz" in c.filters)
    assert notch.filters["notch_hz"] == [60.0, 120.0]
    band = next(c for c in cands if "bands" in c.filters)
    b = band.filters["bands"][0]
    assert 1600 <= b["f"] <= 3150 and b["gain_db"] == -6.0     # capped at -6 dB
    assert len(names) == 3


def test_propose_nothing_for_a_flat_clean_mic():
    assert EQ.propose(dict(EQ.SPEECH_REFERENCE_DB), {k: -90.0 for k in EQ.SPEECH_REFERENCE_DB}, None) == []


def test_merge_filter_sets():
    m = EQ.merge([{"highpass_hz": 80}, {"highpass_hz": 120, "notch_hz": [60.0]}, {"bands": [{"f": 2000, "gain_db": -3}]}])
    assert m == {"highpass_hz": 120, "notch_hz": [60.0], "bands": [{"f": 2000, "gain_db": -3}]}


# A/B ------------------------------------------------------------------------------------------------------------
def test_run_eq_keeps_the_notch_that_lowers_errors():
    text = RAINBOW[:200]
    speech = speechlike(8.0) + hum(8.0) + noise(8.0)
    silence = hum(10.0) + noise(10.0)
    res = EQ.run_eq([EQ.Passage("normal", speech, SR, text)], silence, SR, 0.0, fake_stt(text))
    assert res.spectrum["hum_hz"] == 60
    assert res.baseline.errors == 6
    tried = {t["name"]: t for t in res.tried}
    notch = next(t for n, t in tried.items() if n.startswith("hum notches"))
    assert notch["kept"] and notch["errors"] == 0
    assert res.kept.get("notch_hz")[:2] == [60.0, 120.0]
    assert res.final.errors == 0
    js = res.to_json()
    assert js["final_wer"] == 0.0 and js["baseline_wer"] > 0
    json.dumps(js)                                     # numbers only, serialisable


def test_run_eq_keeps_nothing_when_no_filter_helps():
    text = RAINBOW[:150]
    speech = speechlike(6.0) + hum(6.0)
    silence = hum(10.0) + noise(10.0)
    res = EQ.run_eq([EQ.Passage("normal", speech, SR, text)], silence, SR, 0.0, lambda a: text)
    assert res.baseline.errors == 0
    assert res.kept == {} and all(not t["kept"] for t in res.tried)
    assert any("No candidate" in n for n in res.notes)


# runner (python -m tools.voice_lab.eq) --------------------------------------------------------------------------
def _calibrated(tmp_path, gain=3.0):
    sf = pytest.importorskip("soundfile")
    from tools.voice_lab.storage import mic_slug
    root = tmp_path / "Mantella" / "data" / "audio"
    folder = root / "calibration" / mic_slug("Steam Mic_MME")
    folder.mkdir(parents=True)
    sf.write(str(folder / "silence.wav"), hum(10.0) + noise(10.0), SR, subtype="FLOAT")
    sf.write(str(folder / "normal.wav"), speechlike(8.0) + hum(8.0) + noise(8.0), SR, subtype="FLOAT")
    store = ProfileStore(root)
    store.save(MicProfile("Steam Mic", "MME", SR, 2, analysis_gain_db=gain), make_active=True)
    return root, store


def test_eq_cli_dry_run_then_apply(tmp_path, monkeypatch, capsys):
    from tools.voice_lab import eq as runner
    from tools.voice_lab import stt as stt_mod
    root, store = _calibrated(tmp_path)

    class FakeTranscriber:
        def __init__(self, spec, models_dir=None):
            self.name = f"fake:{spec}"
            self._t = fake_stt(RAINBOW)

        def transcribe(self, a16):
            return self._t(a16)
    monkeypatch.setattr(stt_mod, "Transcriber", FakeTranscriber)

    assert runner.main(["--data-dir", str(root), "--stt", "x"]) == 0
    out = capsys.readouterr().out
    assert "Dry run" in out and "KEEP" in out
    assert store.active().stt_filters == {}
    reports = list((root / "eq_reports").glob("*.json"))
    assert len(reports) == 1
    rep = json.loads(reports[0].read_text())
    assert rep["gain_db"] == 3.0 and rep["kept_filters"].get("notch_hz")
    assert "transcript" not in json.dumps(rep).lower()

    assert runner.main(["--data-dir", str(root), "--stt", "x", "--apply"]) == 0
    p = store.active()
    assert p.stt_filters.get("notch_hz") and p.eq_result["final_wer"] < p.eq_result["baseline_wer"]
    assert settings.load(root.parent.parent).stt_filters == p.stt_filters


def test_eq_cli_without_recordings(tmp_path, capsys):
    from tools.voice_lab import eq as runner
    assert runner.main(["--data-dir", str(tmp_path)]) == 2
    assert "No calibration recordings" in capsys.readouterr().out


def test_mantella_stt_spec_from_config(tmp_path):
    from tools.voice_lab.eq import mantella_stt_spec
    assert mantella_stt_spec(tmp_path) == ("moonshine:tiny/quantized", None)
    (tmp_path / "config.ini").write_text("[Speech-to-Text]\nstt_service = Whisper\nwhisper_model_size = small\n")
    assert mantella_stt_spec(tmp_path) == ("whisper:small", None)
    (tmp_path / "config.ini").write_text("[Speech-to-Text]\nstt_service = Moonshine\n"
                                         "moonshine_model_size = moonshine/base/float\n")
    assert mantella_stt_spec(tmp_path) == ("moonshine:base/float", None)


# Microphone tab -------------------------------------------------------------------------------------------------
def test_tab_helpers(tmp_path, monkeypatch):
    monkeypatch.delenv(settings.ENV_FLAG, raising=False)
    monkeypatch.delenv(settings.ENV_DEVICE, raising=False)
    save = tmp_path / "Mantella"
    md = ui_tab.status_markdown(save)
    assert "off" in md and "none yet" in md
    assert ui_tab.profile_choices(save) == ([ui_tab.NO_PROFILE], ui_tab.NO_PROFILE)
    assert ui_tab.set_filters_enabled(save, False) == "No active mic profile."

    store = ProfileStore(settings.audio_root(save))
    a = MicProfile("Steam Mic", "MME", 44100, 8, analysis_gain_db=9.7, snr_db=59.0, snr_rating="good",
                   stt_filters={"notch_hz": [60.0]}, eq_result={"date": "d", "stt": "s", "baseline_wer": 0.1,
                                                                  "final_wer": 0.05})
    b = MicProfile("Razer Mic", "MME", 44100, 2)
    store.save(a, make_active=True)
    store.save(b)
    monkeypatch.setenv(settings.ENV_FLAG, "1")
    md = ui_tab.status_markdown(save)
    assert "ON" in md and "+9.7 dB" in md and "hum notches 60 Hz" in md and "10.0%" in md
    keys, cur = ui_tab.profile_choices(save)
    assert cur == profile_key("Steam Mic", "MME") and len(keys) == 2

    assert settings.load(save).stt_filters == {"notch_hz": [60.0]}
    assert "OFF" in ui_tab.set_filters_enabled(save, False)
    assert settings.load(save).stt_filters == {}
    assert "switched OFF" in ui_tab.status_markdown(save)
    assert store.active().stt_filters == {"notch_hz": [60.0]}     # filters themselves kept
    ui_tab.set_filters_enabled(save, True)
    assert settings.load(save).stt_filters == {"notch_hz": [60.0]}

    assert "changed" in ui_tab.set_active(save, profile_key("Razer Mic", "MME"))
    assert settings.load(save).device_name == "Razer Mic"
    assert "No saved profile" in ui_tab.set_active(save, "nope")
    assert ui_tab.describe_filters({"highpass_hz": 100, "bands": [{"f": 2000, "gain_db": -3.0}]}) == \
        "high-pass 100 Hz; band 2000 Hz -3.0 dB"


def test_profile_update_refuses_unknown_fields(tmp_path):
    store = ProfileStore(tmp_path)
    key = store.save(MicProfile("M", "MME", 48000, 1))
    assert store.update(key, stt_filters_enabled=False)
    assert not store.update(key, bogus=1)
    assert not store.update("missing", stt_filters_enabled=True)
    assert store.active().stt_filters_enabled is False


def test_old_profile_json_still_loads(tmp_path):
    (tmp_path / "mic_profiles.json").write_text(json.dumps({"version": 1, "active": "M | MME", "profiles": {
        "M | MME": {"device_name": "M", "hostapi": "MME", "sample_rate": 44100, "channels_available": 8,
                    "stt_filters": {}}}}))
    p = ProfileStore(tmp_path).active()
    assert p.stt_filters_enabled is True and p.eq_result == {}


def test_tab_builds_in_gradio(tmp_path, monkeypatch):
    gr = pytest.importorskip("gradio")
    monkeypatch.setenv(ui_tab.ENV_TAB, "1")
    with gr.Blocks() as demo:
        with gr.Tab(ui_tab.TAB_NAME):
            ui_tab.build_tab(tmp_path / "Mantella")
    assert demo is not None
    monkeypatch.setenv(ui_tab.ENV_TAB, "0")
    assert not ui_tab.tab_enabled()
