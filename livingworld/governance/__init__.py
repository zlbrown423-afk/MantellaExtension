"""Dragonsreach governance, milestone G1 "The Steward's Desk" (plan doc https://claude.ai/artifact/YNSq5kUpAXTqjBHXD2NsLo).

The player can hold an administrative post at Whiterun's court (Clerk of the Court, an ``office_term`` from the law
package), receive petitions that real world facts raise, decide them within a spending limit or refer them to the
Jarl, and see the consequences: money on the court's paper ledger (``civic``), officials' and townsfolk's feelings,
news, follow-up petitions and people sent to see to things. A weekly review judges the player's record and can
raise their limit, warn them, or have the Jarl suspend them. The world goes on without the player: a petition nobody
decides lapses and the steward settles it his own way.

The engine owns every number and every decision; there are no model calls here. Mantella only voices what the
tables say (``prompts.py``), and the player's words reach the engine through plain patterns plus a spoken yes/no
(``words.py``). All state is on the save timeline (migration 040).

OFF unless ``MANTELLA_LW_GOVERNANCE=1``. Test commands ("debug court ...") follow ``MANTELLA_LW_GOVERNANCE_DEBUG``
(on with governance unless set to 0). Children never take part.
"""
from __future__ import annotations

import os

ENV = "MANTELLA_LW_GOVERNANCE"
DEBUG_ENV = "MANTELLA_LW_GOVERNANCE_DEBUG"
_ON = {"1", "true", "yes", "on"}
_OFF = {"0", "false", "no", "off"}

OFFICE = "court_clerk"
NET_KEY = "gov:whiterun"          # report.net_key for the court's weekly reports (intel's report table)

# The game reading the Court Ledger or the "Court business" power (its own request, outside any conversation)
REQUEST_LEDGER = "mantella_lw_gov_ledger"
KEY_WORLD_ID = "mantella_lw_gov_world_id"       # string: the save's world key
KEY_GAME_DAYS = "mantella_lw_gov_game_days"     # float: GameDaysPassed
KEY_SECTION = "mantella_lw_gov_section"         # string: all | treasury | petitions | standing | reports
REPLY_LEDGER = "mantella_lw_gov_ledger_pages"
KEY_PAGES = "mantella_lw_gov_pages"             # string[]: one message box each
KEY_TITLE = "mantella_lw_gov_title"             # string
KEY_WAITING = "mantella_lw_gov_waiting"         # int: petitions waiting for the player (journal objective)
# Sent with an NPC line in conversation
KEY_GIVE_LEDGER = "mantella_lw_gov_give_ledger"  # bool: hand the player the Court Ledger and the power (appointed)
# conversation start: the player's post ("none" | "active" | "suspended") and petitions waiting for them, so the
# ledger plugin can keep the book, the power and the journal objective in step
KEY_POST = "mantella_lw_gov_post"
KEY_POST_WAITING = KEY_WAITING                 # int, as in the ledger reply


def governance_enabled() -> bool:
    return os.environ.get(ENV, "").strip().lower() in _ON


def governance_debug_enabled() -> bool:
    return governance_enabled() and os.environ.get(DEBUG_ENV, "").strip().lower() not in _OFF
