"""The Whiterun Crisis: Embassy Fallout (doc https://claude.ai/artifact/HoxtUL8WY6LJHNbkKadK7Z, Milestone 1).

The Dragonborn stormed the Thalmor Embassy with Ulfric Stormcloak's men and then ordered a ceasefire. The Thalmor
remember both the insult and the restraint, and from there they may send envoys, make demands, camp outside
Whiterun, patrol, take people, or talk; Whiterun, the Empire and the Stormcloaks react. Nothing here forces an
outcome and the Thalmor never turn hostile only because time passed.

Split of work, as everywhere in Living World:

* the GAME (LWCrisis.esp, from Milestone 2) owns every body: envoys, camp, patrols, wagons, prisoners;
* LIVING WORLD (this package) owns what each person knows and remembers (existing world_event, memory,
  knowledge and claim rows, type ``crisis.<kind>``), how each power regards each other power and the player
  (``faction_stance_change``), where the crisis stands (``crisis_change``), what the Thalmor intend next
  (``crisis_move``), and everyone held captive (``detainee``), with the rule that a captive always keeps at least
  one open way home.

Decisions are rules (``director.py``) and doctrine (``livingworld/tactics``), never a model call. Migration 045.
OFF unless ``MANTELLA_LW_CRISIS=1``. Test commands ("debug crisis ...") follow ``MANTELLA_LW_CRISIS_DEBUG`` (on with
the crisis unless set to 0). Companion capture follows ``MANTELLA_LW_CRISIS_COMPANION_CAPTURE`` (on unless 0;
how often is in data/crisis.json). Children never take part.
"""
from __future__ import annotations

import os

ENV = "MANTELLA_LW_CRISIS"
DEBUG_ENV = "MANTELLA_LW_CRISIS_DEBUG"
COMPANION_ENV = "MANTELLA_LW_CRISIS_COMPANION_CAPTURE"
_ON = {"1", "true", "yes", "on"}
_OFF = {"0", "false", "no", "off"}

EVENT_PREFIX = "crisis."
PHASES = ("dormant", "diplomatic", "presence", "hostilities", "settled", "ended")
DIMENSIONS = ("regard", "trust", "respect", "grievance")
HELD = ("missing", "in_transit", "held")            # still captive
FREE = ("released", "rescued", "exchanged", "escaped", "home")
ROUTES = ("rescue", "investigate", "negotiate", "exchange", "ransom", "wait_release")
KEY_DO = "mantella_lw_crisis_do"                    # Milestone 2: planned moves sent to the plugin


def crisis_enabled() -> bool:
    return os.environ.get(ENV, "").strip().lower() in _ON


def crisis_debug_enabled() -> bool:
    return crisis_enabled() and os.environ.get(DEBUG_ENV, "").strip().lower() not in _OFF


def companion_capture_enabled() -> bool:
    return os.environ.get(COMPANION_ENV, "").strip().lower() not in _OFF
