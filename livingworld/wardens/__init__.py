"""Plains Wardens detachments (design doc https://claude.ai/artifact/6YQwSqDFkZqA6KCFUkAFKH, 2026-12-02).

A detachment is a body of Plains Wardens with an area, posts, a commander and (for Riften) undercover Wardens who
pass in public as city guards. Phase 1 (this code): the detachment, its roster, posts, patrol shifts and the cover
identities, with prompt lines that let each person know only what they should. Later phases add the commander's
decisions, incidents, quests, the offscreen tick and couriers.

Split of work, as everywhere in Living World:

* the GAME (LWRiftenWatch.esp, in the save) owns the Warden actors, their outfits and their patrol packages;
* LIVING WORLD (this package) owns who they really are, who commands them, where they are posted and when, and
  who knows the truth. Rules decide; nothing here asks a model to choose.

The roster is the territory garrison roster (``territory/store.py``) with site key ``det:<key>`` and faction
``wardens``. OFF unless ``MANTELLA_LW_WARDENS=1``. Children never take part.
"""
from __future__ import annotations

import os

ENV = "MANTELLA_LW_WARDENS"
DEBUG_ENV = "MANTELLA_LW_WARDENS_DEBUG"
_ON = {"1", "true", "yes", "on"}
_OFF = {"0", "false", "no", "off"}

FACTION = "wardens"
SITE_PREFIX = "det:"
EVENT_PREFIX = "wardens."


def wardens_enabled() -> bool:
    return os.environ.get(ENV, "").strip().lower() in _ON


def wardens_debug_enabled() -> bool:
    return wardens_enabled() and os.environ.get(DEBUG_ENV, "").strip().lower() not in _OFF


def site_key(det_key: str) -> str:
    return SITE_PREFIX + det_key


def is_detachment_site(key: str | None) -> bool:
    return bool(key) and key.startswith(SITE_PREFIX)
