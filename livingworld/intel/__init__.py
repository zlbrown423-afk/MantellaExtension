"""Autonomous information exchange and delegated governance (plan doc https://claude.ai/artifact/P1t7ZCkBS1H3Row14MVtZ1).

An organisation around the player (a "network", e.g. Riften's guard, merchants, Wardens and court) gathers what its
people learn, passes it along fixed reporting lines, judges how far it is verified, proposes what to do about it,
acts alone only where its authority allows, and reports to the player in its holders' own voices.

Rules, not models, decide everything here; the only AI involved is the normal reply of the NPC the player is talking
to, which gets a few prompt lines. The work runs in one deterministic catch-up per 6-hour game period (``tick``),
at conversation start, capped at 14 days, with no polling.

* Each person's copy of an item is their own ``knowledge`` row (column ``intel_id``): one memory system.
* Independence of sources is the evidence layer's root rule: repeating a rumour never makes it verified.
* Offscreen work reveals, never invents: it can only find something the game (``truth_event_id``) or an admin
  scenario recorded.
* All on the save timeline (migrations 037, 038). OFF unless ``MANTELLA_LW_INTEL=1``. Children never take part.
"""
from __future__ import annotations

import os

ENV = "MANTELLA_LW_INTEL"
DEBUG_ENV = "MANTELLA_LW_INTEL_DEBUG"
_ON = {"1", "true", "yes", "on"}
_OFF = {"0", "false", "no", "off"}

EVENT_PREFIX = "intel."
PERIOD_DAYS = 0.25          # one tick = 6 game hours
CATCH_UP_DAYS = 14.0        # a longer absence is worked from its last 14 days only


def intel_enabled() -> bool:
    return os.environ.get(ENV, "").strip().lower() in _ON


def intel_debug_enabled() -> bool:
    return intel_enabled() and os.environ.get(DEBUG_ENV, "").strip().lower() not in _OFF
