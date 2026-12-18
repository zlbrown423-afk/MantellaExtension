"""Companion initiative: companions speak up on their own, about what they actually saw, heard or remember.

The player should not have to start every exchange. A companion travelling with the player notices the city they
arrive in, the rain setting in, the third chest emptied in a row, the pocket the player just picked in front of a
guard, a face they know across the square, or something the player said yesterday that has stayed with them, and
now and then says so: a remark that needs no answer, or a question that invites one.

Split of work (no AI call here; the live dialogue model voices the remark from a grounded brief):

* ``observe.py``    reads the game's poll (what the game measured: places, weather, the companions' and bystanders'
                    distance and line of sight, the game's own counters for looting, theft, kills and quests).
* ``traits.py``     each companion's conversational character (initiative, verbosity, sarcasm, curiosity, how readily
                    they challenge the player, tolerance for silence ...) from a hand-set file, built-in companion
                    entries, the person's bio traits (``social/traits.py``) and a fixed per-person nudge.
* ``occasions.py``  reasons to speak, each with the facts it rests on and who could perceive them. Facts come from
                    the poll or from the speaker's own records (lines they heard, memories they own); never invented.
* ``schedule.py``   cooldowns, suppression and turn-taking: who speaks (the most relevant companion), when, and
                    how often (personality-dependent), with separate cooldowns per category.
* ``compose.py``    the brief for the speaker's prompt and the stand-in line that opens the conversation.
* ``history.py``    the store side: what was said before (no repeats), the conversations a companion took part in.
* ``service.py``    the game's request, the pending opener, and the outcome of each remark.

Delivery: the game polls every few seconds while no conversation runs. When the server picks a remark, the game
starts a one-on-one Mantella conversation with that companion, who speaks first. A remark the player leaves
unanswered ends the conversation quietly after a few seconds (``MANTELLA_LW_INITIATIVE_SILENCE``); a question waits
longer (``MANTELLA_LW_INITIATIVE_QUESTION_WAIT``). Answering turns it into an ordinary conversation.

OFF unless ``MANTELLA_LW_INITIATIVE=1``. Children never take part. Rows are on the save timeline (migration 046).
"""
from __future__ import annotations

import os

ENV = "MANTELLA_LW_INITIATIVE"
DEBUG_ENV = "MANTELLA_LW_INITIATIVE_DEBUG"
GAP_ENV = "MANTELLA_LW_INITIATIVE_GAP"                     # seconds between any two unsolicited remarks (default 90)
RATE_ENV = "MANTELLA_LW_INITIATIVE_RATE"                   # 0..3, scales how often everyone speaks up (default 1)
SILENCE_ENV = "MANTELLA_LW_INITIATIVE_SILENCE"             # seconds a remark waits for an answer (default 8)
QUESTION_WAIT_ENV = "MANTELLA_LW_INITIATIVE_QUESTION_WAIT" # seconds a question waits for an answer (default 20)
TRAITS_FILE_ENV = "MANTELLA_LW_INITIATIVE_TRAITS"          # optional path to a hand-set traits file

_ON = {"1", "true", "yes", "on"}
_OFF = {"0", "false", "no", "off"}

# ---- the game's request (MantellaListenerScript, outside any conversation) ----
REQUEST = "mantella_lw_initiative"
REPLY = "mantella_lw_initiative_reply"
KEY_WORLD_ID = "mantella_lw_init_world_id"
KEY_GAME_DAYS = "mantella_lw_init_game_days"         # float: GameDaysPassed + 1 (as Mantella counts days)
KEY_REAL_TIME = "mantella_lw_init_real_time"         # float: Utility.GetCurrentRealTime() (seconds since launch)
KEY_LOCATION = "mantella_lw_init_location"           # string: the player's location ("" in the wilds)
KEY_LOCATION_PREV = "mantella_lw_init_location_prev" # string: the location before the last change
KEY_LOCATION_AGO = "mantella_lw_init_location_ago"   # float: real seconds since the last location change (-1 none)
KEY_INTERIOR = "mantella_lw_init_interior"           # bool
KEY_WEATHER = "mantella_lw_init_weather"             # int: Weather.GetClassification() outdoors, -1 indoors
KEY_LOADED_AGO = "mantella_lw_init_loaded_ago"       # float: real seconds since the save was loaded
KEY_STATE = "mantella_lw_init_state"                 # string[]: in_combat, sneaking, weapon_drawn, swimming,
                                                     #   mounted, menu, quiet (a scene, jail, a watch shift ...)
KEY_STATS = "mantella_lw_init_stats"                 # int[]: Game.QueryStat for STAT_NAMES, in that order
KEY_COMPANIONS = "mantella_lw_init_companions"       # nested dicts, see observe.py
KEY_PEOPLE = "mantella_lw_init_people"               # nested dicts, see observe.py
KEY_WATCHERS = "mantella_lw_init_watchers"           # int: other people within 15 m with line of sight to the player

KEY_SPEAK = "mantella_lw_init_speak"                 # bool
KEY_SPEAKER = "mantella_lw_init_speaker"             # int: the companion's runtime form id (as the game sent it)
KEY_KIND = "mantella_lw_init_kind"                   # remark | question
KEY_EVENT = "mantella_lw_init_event"                 # in-game event line for the conversation start
KEY_APPROACH = "mantella_lw_init_approach"           # bool: walk over first (further than a few metres away)
KEY_POLL_AFTER = "mantella_lw_init_poll_after"       # float: seconds until the next poll is worth sending
KEY_NOTICE = "mantella_lw_init_notice"               # string: debug notification (debug only)

# Game.QueryStat names, exactly as the General Stats menu shows them (UESP Skyrim:Statistics). Order matters: the
# game sends the values in this order.
STAT_NAMES = ("Chests Looted", "Items Stolen", "Pockets Picked", "Locks Picked", "People Killed", "Animals Killed",
              "Creatures Killed", "Undead Killed", "Daedra Killed", "Quests Completed", "Misc Objectives Completed",
              "Dungeons Cleared", "Locations Discovered", "Murders", "Assaults", "Trespasses")


def enabled() -> bool:
    return os.environ.get(ENV, "").strip().lower() in _ON


def debug() -> bool:
    return enabled() and os.environ.get(DEBUG_ENV, "").strip().lower() in _ON


def _float_env(name: str, default: float, low: float, high: float) -> float:
    raw = os.environ.get(name, "").strip()
    try:
        value = float(raw) if raw else default
    except ValueError:
        value = default
    return max(low, min(high, value))


def global_gap() -> float:
    return _float_env(GAP_ENV, 90.0, 20.0, 3600.0)


def rate() -> float:
    return _float_env(RATE_ENV, 1.0, 0.0, 3.0)


def silence_wait() -> float:
    return _float_env(SILENCE_ENV, 8.0, 3.0, 60.0)


def question_wait() -> float:
    return _float_env(QUESTION_WAIT_ENV, 20.0, 5.0, 120.0)
