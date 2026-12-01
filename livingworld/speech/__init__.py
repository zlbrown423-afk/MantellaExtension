"""Context-aware speech normalization and intent (Issue 8).

Between the speech-to-text transcript and the LLM prompt, without any extra LLM call:

- ``normalize``: corrects misheard Skyrim names, places and terms from context (people in the scene, recent
  lines, leads, objectives, location, equipment, the Skyrim name catalogue). The raw transcript is never
  changed; the corrected one is what the NPCs hear.
- ``intent``: a small semantic representation of orders ("Have Lydia establish a perimeter around the
  entrance" -> target Lydia, action perimeter, location the entrance, objective).
- ``vocabulary``: modern words understood for their meaning; NPCs answer in their own Skyrim words, as fits
  their background.
- ``safeguard``: a weak or ambiguous order is never acted on silently: the NPC asks, and consequential tool
  calls are held for that reply.
- ``audit``: every line's raw text, corrected text, corrections (confidence, reason, context), intent and
  verdict go to a JSON-lines log next to the world database.

On with the Living World unless ``MANTELLA_LW_SPEECH=0``. Finer switches:
``MANTELLA_LW_SPEECH_REWRITE=0`` (notes only, the NPC hears the raw words),
``MANTELLA_LW_SPEECH_INTENT=0`` (no intent / vocabulary notes),
``MANTELLA_LW_SPEECH_CLARIFY=0`` (no clarification hold),
``MANTELLA_LW_SPEECH_AUDIT=0`` (no audit file).
"""
from __future__ import annotations

import os

ENV = "MANTELLA_LW_SPEECH"
REWRITE_ENV = "MANTELLA_LW_SPEECH_REWRITE"
INTENT_ENV = "MANTELLA_LW_SPEECH_INTENT"
CLARIFY_ENV = "MANTELLA_LW_SPEECH_CLARIFY"
AUDIT_ENV = "MANTELLA_LW_SPEECH_AUDIT"
_OFF = {"0", "false", "no", "off"}


def _on(env: str) -> bool:
    return os.environ.get(env, "").strip().lower() not in _OFF


def speech_enabled() -> bool:
    return _on(ENV)


def rewrite_enabled() -> bool:
    return _on(REWRITE_ENV)


def intent_enabled() -> bool:
    return _on(INTENT_ENV)


def clarify_enabled() -> bool:
    return _on(CLARIFY_ENV)


def audit_enabled() -> bool:
    return _on(AUDIT_ENV)
