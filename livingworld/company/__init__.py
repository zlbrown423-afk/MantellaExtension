"""The First Ten: the Whiterun Company (design doc https://claude.ai/artifact/1p7JYEXen5CwKka8Pitc7u, Phase B).

Jarl Balgruuf has authorised a ten-man Plains Wardens detachment in Whiterun: five soldiers from General Tullius,
five from Jarl Ulfric, all in Whiterun guard armour, Imperial-origin men with silver identification rings and
Stormcloak-origin men with gold ones. Adrianne Avenicci makes the armour, Idolaf Battle-Born trains them, and the
player (founder of the Plains Wardens) commands their training and discipline.

Split of work, as everywhere in Living World:

* the GAME (PlainsWardensCompany.esp, in the save) owns the soldiers, the commission timer, the armour, the rings,
  the ceremony and the bout. It runs the whole questline with menus, Mantella or not;
* LIVING WORLD (this package) owns who the soldiers are, what each person lived through and remembers, how they feel
  about one another, and the unit's measures. It learns everything from the game's ``company`` records and never
  asks a model to decide anything.

The company is a Wardens detachment (``wardens`` migration 035, key ``whiterun``) whose roster is the territory
garrison roster under site ``det:whiterun``. Its own rows are in migration 041. OFF unless ``MANTELLA_LW_COMPANY=1``.
Test commands ("debug company ...") follow ``MANTELLA_LW_COMPANY_DEBUG`` (on with the company unless set to 0).
Children never take part.
"""
from __future__ import annotations

import os

ENV = "MANTELLA_LW_COMPANY"
DEBUG_ENV = "MANTELLA_LW_COMPANY_DEBUG"
_ON = {"1", "true", "yes", "on"}
_OFF = {"0", "false", "no", "off"}

COMPANY = "whiterun"
EVENT_PREFIX = "company."
# Sent with an NPC line: what the player's words asked the plugin to do ("quote", "session", "muster", "address").
KEY_DO = "mantella_lw_company_do"


def company_enabled() -> bool:
    return os.environ.get(ENV, "").strip().lower() in _ON


def company_debug_enabled() -> bool:
    return company_enabled() and os.environ.get(DEBUG_ENV, "").strip().lower() not in _OFF
