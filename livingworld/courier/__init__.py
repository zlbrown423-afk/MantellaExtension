"""The courier and autonomous summons network (design doc https://claude.ai/artifact/2DCCBcZnpLRFFJEfFZXg5t).

People, rulers, commanders and factions decide on their own to write to the player, for a reason the world gave
them: a political move, news from a contested camp, advice the player gave that events have overtaken, a court
warning, an invitation, a commitment gone quiet, an old friend not seen in weeks. The vanilla courier carries the
letter (the LWCourier plugin puts a "Sealed Letter" in his satchel), and the player answers it: come, ask for a later
meeting, decline, write back, or let it lie. The sender remembers the outcome, and it shapes what they do next.

Split of work:

* ``occasions.py`` finds reasons to write (deterministic rules; never a relationship number alone).
* ``decide.py`` judges each one for its sender (relationship, stage, traits, the correspondence record), applies
  cooldowns and flood control, and writes the letter (``compose.py``). Worked once per 6-hour period (``tick``).
* ``delivery.py`` is the courier service: ready letters for the game, dispatch, receipt, retries, expiry.
* ``outcomes.py`` is the player's answer and the meeting: memories, relationship changes, prompt lines.

No AI calls: decisions and letters are rules and templates; the live conversation model voices the sender only when
the player comes to them, from the private reason the letter never shows. OFF unless ``MANTELLA_LW_COURIER=1``;
test commands ("debug courier ...") follow ``MANTELLA_LW_COURIER_DEBUG`` (on with the courier unless set to 0).
Children never write or receive letters. All state is on the save timeline (migration 043).
"""
from __future__ import annotations

import os

ENV = "MANTELLA_LW_COURIER"
DEBUG_ENV = "MANTELLA_LW_COURIER_DEBUG"
_ON = {"1", "true", "yes", "on"}
_OFF = {"0", "false", "no", "off"}

# The game's own requests (LWCourier.esp, outside any conversation): one request type, the step in KEY_OP.
REQUEST = "mantella_lw_courier"
REPLY = "mantella_lw_courier_reply"
KEY_OP = "mantella_lw_courier_op"                 # poll | dispatched | received | read | answer
KEY_WORLD_ID = "mantella_lw_courier_world_id"     # string: the save's world key
KEY_GAME_DAYS = "mantella_lw_courier_game_days"   # float: GameDaysPassed + 1 (as Mantella counts days)
KEY_LOCATION = "mantella_lw_courier_location"     # string: the player's current location name
KEY_IDS = "mantella_lw_courier_ids"               # int[]: letters (dispatched / ready / read)
KEY_ID = "mantella_lw_courier_id"                 # int: the letter answered
KEY_RESPONSE = "mantella_lw_courier_response"     # accept | later | decline | reply | aside
KEY_STANCE = "mantella_lw_courier_stance"         # agree | caution | disagree | facts (a written reply)
KEY_RETRY = "mantella_lw_courier_retry"           # bool: the plugin is sending a stuck letter again
# reply
KEY_READY_SENDERS = "mantella_lw_courier_senders"     # string[]: per ready letter, the sender's name
KEY_READY_URGENCY = "mantella_lw_courier_urgency"     # int[]: per ready letter, 1..4
KEY_TEXTS = "mantella_lw_courier_texts"               # string[]: read: one message box per letter
KEY_NEEDS = "mantella_lw_courier_needs"               # int[]: read: 1 when the letter asks for an answer
KEY_NOTICE = "mantella_lw_courier_notice"             # string: one notification line ('' for none)
KEY_POPUP = "mantella_lw_courier_popup"               # string: critical news shown at once ('' for none)
KEY_SUMMONS_NAMES = "mantella_lw_courier_summons_names"     # string[]: open summons, sender's name (journal)
KEY_SUMMONS_FORMS = "mantella_lw_courier_summons_forms"     # int[]: sender's reference form ID (0 = unknown)
KEY_SUMMONS_PLUGINS = "mantella_lw_courier_summons_plugins" # string[]
KEY_SUMMONS_PLACES = "mantella_lw_courier_summons_places"   # string[]
KEY_UNREAD = "mantella_lw_courier_unread"             # int: delivered letters not yet read
# conversation start: the courier is on (the plugin learns the world and the port from it)
KEY_ON = "mantella_lw_courier_on"


def courier_enabled() -> bool:
    return os.environ.get(ENV, "").strip().lower() in _ON


def courier_debug_enabled() -> bool:
    return courier_enabled() and os.environ.get(DEBUG_ENV, "").strip().lower() not in _OFF
