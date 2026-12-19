"""Microphone tab in Mantella's settings page (mic capture design, step 6).

Shows whether the capture layer is on, the active mic profile (device, fixed gain, noise floor, SNR, clean-signal
verdict, speech-to-text filters and the last EQ test), lets you pick which calibrated mic is active, switch the
EQ filters on or off, and list the input devices Windows offers. Changes are read when the next conversation starts
listening. Recording and calibrating stay in Voice Lab (python -m tools.voice_lab), which has the live meters.

Hide the tab with MANTELLA_LW_MIC_TAB=0. The helpers below need no gradio, so they are tested on their own."""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from livingworld.audio import settings
from livingworld.audio.profile import MicProfile, ProfileStore, profile_key

log = logging.getLogger("livingworld.audio")

TAB_NAME = "Microphone (Living World)"
ENV_TAB = "MANTELLA_LW_MIC_TAB"
NO_PROFILE = "(none: Windows default mic, no gain, no filters)"


def tab_enabled() -> bool:
    return os.environ.get(ENV_TAB, "1").strip().lower() not in ("0", "false", "no", "off")


def _store(save_folder: str | os.PathLike) -> ProfileStore:
    return ProfileStore(settings.audio_root(save_folder))


def _fmt(v: Any, unit: str = "", signed: bool = False) -> str:
    if v is None:
        return "not measured"
    if isinstance(v, float):
        return f"{v:+.1f}{unit}" if signed else f"{v:.1f}{unit}"
    return f"{v}{unit}"


def describe_filters(f: dict[str, Any]) -> str:
    if not f:
        return "none"
    parts = []
    if f.get("highpass_hz"):
        parts.append(f"high-pass {f['highpass_hz']:g} Hz")
    if f.get("notch_hz"):
        parts.append("hum notches " + ", ".join(f"{x:g}" for x in f["notch_hz"]) + " Hz")
    for b in f.get("bands") or []:
        parts.append(f"band {b['f']:g} Hz {b['gain_db']:+.1f} dB")
    return "; ".join(parts) or "none"


def profile_choices(save_folder: str | os.PathLike) -> tuple[list[str], str]:
    store = _store(save_folder)
    keys = list(store.all().keys())
    active = store.active()
    current = profile_key(active.device_name, active.hostapi) if active else NO_PROFILE
    return (keys or [NO_PROFILE]), current


def status_markdown(save_folder: str | os.PathLike) -> str:
    on = settings.enabled()
    override = os.environ.get(settings.ENV_DEVICE, "").strip()
    lines = [f"**Capture layer** (`{settings.ENV_FLAG}`): {'ON' if on else 'off'}"
             + ("" if on else " - Mantella opens the Windows default mic itself; the profile below is not used.")]
    if override:
        lines.append(f"**Device override** (`{settings.ENV_DEVICE}`): `{override}`")
    store = _store(save_folder)
    p = store.active()
    if p is None:
        lines.append("**Active mic profile:** none yet. Calibrate in Voice Lab: run `python -m tools.voice_lab` from "
                     "the MantellaExtension folder and open http://127.0.0.1:7861/calibrate")
        return "\n\n".join(lines)
    clean = ("clean (no processing before Windows found)" if p.analysis_clean and p.clean_judged else
             "processed before Windows or not judged; vocal loudness is relative only")
    filt = describe_filters(p.stt_filters)
    if p.stt_filters and not p.stt_filters_enabled:
        filt += " (switched OFF below)"
    rows = [("Device", f"{p.device_name} ({p.hostapi}, {p.sample_rate} Hz)"), ("Calibrated", p.created),
            ("Fixed gain", _fmt(p.analysis_gain_db, " dB", signed=True)),
            ("Noise floor", _fmt(p.noise_floor_db, " dBFS")), ("Normal speech", _fmt(p.speech_level_db, " dBFS")),
            ("SNR", f"{_fmt(p.snr_db, ' dB')} ({p.snr_rating})"), ("Loud peak", _fmt(p.loud_peak_db, " dBFS")),
            ("Clipped samples", str(p.clipped_samples)), ("Signal", clean), ("Speech-to-text filters", filt)]
    if p.eq_result:
        e = p.eq_result
        rows.append(("Last EQ test", f"{e.get('date', '?')}, {e.get('stt', '?')}: word error rate "
                                     f"{float(e.get('baseline_wer', 0)):.1%} without filters, "
                                     f"{float(e.get('final_wer', 0)):.1%} with the kept ones"))
    else:
        rows.append(("Last EQ test", "not run (python -m tools.voice_lab.eq)"))
    lines.append("**Active mic profile**\n\n| | |\n|---|---|\n" + "\n".join(f"| {k} | {v} |" for k, v in rows))
    if p.advice:
        lines.append("**Calibration advice**\n\n" + "\n".join(f"- {a}" for a in p.advice))
    return "\n\n".join(lines)


def set_active(save_folder: str | os.PathLike, key: str) -> str:
    if not key or key == NO_PROFILE:
        return "No profile to activate."
    return ("Active mic changed. It is used from the next conversation." if _store(save_folder).set_active(key)
            else f"No saved profile called '{key}'.")


def set_filters_enabled(save_folder: str | os.PathLike, enabled: bool) -> str:
    store = _store(save_folder)
    p = store.active()
    if p is None:
        return "No active mic profile."
    store.update(profile_key(p.device_name, p.hostapi), stt_filters_enabled=bool(enabled))
    if not p.stt_filters:
        return "Saved. This profile has no speech-to-text filters (none passed the EQ test), so nothing changes."
    return f"Speech-to-text filters {'ON' if enabled else 'OFF'} from the next conversation."


def devices_markdown() -> str:
    try:
        from livingworld.audio.devices import list_devices
        devs = list_devices()
    except Exception as e:
        return f"Could not list input devices: {e}"
    if not devs:
        return "No input devices found."
    rows = [f"| {d.name} | {d.hostapi} | {d.sample_rate} | {d.channels} | {'yes' if d.is_default else ''} |"
            for d in devs]
    return ("| Device | Host API | Rate (Hz) | Channels | Windows default |\n|---|---|---|---|---|\n" + "\n".join(rows))


HELP = """**Calibrate or re-calibrate** (game closed, headset on, in your play position): from the MantellaExtension
folder run `python -m tools.voice_lab`, pick the mic, then open http://127.0.0.1:7861/calibrate.
Re-run after changing mic, headset connection, Windows mic level or room.

**EQ test** (after calibrating): `python -m tools.voice_lab.eq` analyses the calibration recordings and runs a
word-error A/B with your speech-to-text model; add `--apply` to keep the filters that lowered errors.

**Noise suppression:** not offered. It is off by design until an A/B test on your recordings shows it helps.
Echo cancellation is not needed unless the calibration echo check found NPC voices leaking into the mic."""


def build_tab(save_folder: str | os.PathLike) -> None:
    """Called inside a ``gr.Tab`` by src/ui/start_ui.py."""
    import gradio as gr

    status = gr.Markdown(status_markdown(save_folder))
    choices, current = profile_choices(save_folder)
    p = _store(save_folder).active()
    active_filters_on = p.stt_filters_enabled if p is not None else True
    with gr.Row():
        pick = gr.Dropdown(choices=choices, value=current, label="Active mic profile", interactive=True)
        filters = gr.Checkbox(value=active_filters_on, label="Use the speech-to-text filters from the EQ test",
                              interactive=True)
    message = gr.Markdown("")
    with gr.Row():
        refresh = gr.Button("Refresh")
        list_btn = gr.Button("List input devices")
    devices = gr.Markdown("")
    gr.Markdown(HELP)

    def _refresh():
        ch, cur = profile_choices(save_folder)
        prof = _store(save_folder).active()
        return (status_markdown(save_folder), gr.update(choices=ch, value=cur),
                gr.update(value=prof.stt_filters_enabled if prof else True), "")

    def _pick(key):
        msg = set_active(save_folder, key)
        prof = _store(save_folder).active()
        return status_markdown(save_folder), gr.update(value=prof.stt_filters_enabled if prof else True), msg

    def _filters(on):
        msg = set_filters_enabled(save_folder, on)
        return status_markdown(save_folder), msg

    refresh.click(_refresh, outputs=[status, pick, filters, message])
    pick.input(_pick, inputs=[pick], outputs=[status, filters, message])
    filters.input(_filters, inputs=[filters], outputs=[status, message])
    list_btn.click(devices_markdown, outputs=[devices])
