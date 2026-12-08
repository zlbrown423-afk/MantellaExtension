"""Autonomous social scenes: NPCs talking among themselves after the player steps back (MANTELLA_LW_SOCIAL=1).

The player gathers several NPCs in an ordinary Mantella conversation, introduces them, then steps back
("I'll leave you two to talk"). The game takes the player out of the conversation and the NPCs carry on: Mantella
turns it into an NPC-only (radiant) conversation, and this package runs it instead of Mantella's radiant prompt,
which would put every NPC's bio and memories into one AI call.

* ``store``: the scene and its members in the world database (migration 042), on the save timeline.
* ``scoring``: who wants to speak next, from traits, mood, relationships, being addressed, recency and
  engagement. Numbers only, no AI call; a seeded draw keeps it from becoming a rotation.
* ``tags``: the optional ``<scene pass|topic ...|leave ...>`` tag a reply may open with, cut before speech.
* ``prompt``: the speaker's own scene note (who is here, how *they* see each person, the subject so far).
* ``manager``: the scene's life (step back, turns, suspension when the player rejoins, the end).
* ``words``: the step-back phrases.

Each turn is one AI call for the chosen speaker through group talk (``dialogue/group.py``), with that NPC's own
prompt and memories only. Memories come from the usual per-NPC extraction when the conversation closes; it also
asks each NPC for line-cited impressions of the others (``memory/extraction.py``), written as
``relationship_change`` rows with reason ``social_scene``. Being in the same scene changes nothing by itself.

Switches (environment, like every other Living World switch):
MANTELLA_LW_SOCIAL=1 on (off by default), MANTELLA_LW_SOCIAL_DEBUG=1 score tables in the log and decision_trace,
MANTELLA_LW_SOCIAL_MAX_PARTICIPANTS (2..4, default 2), MANTELLA_LW_SOCIAL_COOLDOWN (game hours, default 24),
MANTELLA_LW_SOCIAL_MAX_DURATION (real seconds, default 360), MANTELLA_LW_SOCIAL_MAX_LINES (default 16).
"""
from __future__ import annotations

import os

ENV = "MANTELLA_LW_SOCIAL"
DEBUG_ENV = "MANTELLA_LW_SOCIAL_DEBUG"
MAX_PARTICIPANTS_ENV = "MANTELLA_LW_SOCIAL_MAX_PARTICIPANTS"
COOLDOWN_ENV = "MANTELLA_LW_SOCIAL_COOLDOWN"
MAX_DURATION_ENV = "MANTELLA_LW_SOCIAL_MAX_DURATION"
MAX_LINES_ENV = "MANTELLA_LW_SOCIAL_MAX_LINES"

HARD_MAX_PARTICIPANTS = 4   # the game's conversation holds 5 actors; four NPCs is the design limit

# Sent with the player-talk reply after a step back: the game takes the player out of the conversation.
KEY_STEP_BACK = "mantella_lw_scene_step_back"


def enabled() -> bool:
    return os.environ.get(ENV, "0").strip() == "1"


def debug() -> bool:
    return os.environ.get(DEBUG_ENV, "0").strip() == "1"


def _number(name: str, default: float, low: float, high: float) -> float:
    try:
        value = float(os.environ.get(name, "").strip() or default)
    except ValueError:
        value = default
    return max(low, min(high, value))


def max_participants() -> int:
    return int(_number(MAX_PARTICIPANTS_ENV, 2, 2, HARD_MAX_PARTICIPANTS))


def cooldown_hours() -> float:
    return _number(COOLDOWN_ENV, 24.0, 0.0, 24.0 * 30)


def max_duration_seconds() -> float:
    return _number(MAX_DURATION_ENV, 360.0, 30.0, 3600.0)


def max_lines() -> int:
    return int(_number(MAX_LINES_ENV, 16, 2, 80))
