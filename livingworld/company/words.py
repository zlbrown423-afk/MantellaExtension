"""The player's words that ask the plugin to do something (sent as ``mantella_lw_company_do``).

Plain patterns, no model. The plugin checks the quest stage and who is near before acting, so a word heard at the
wrong time does nothing.

* ``quote``: to Adrianne or Ulfberth, about having armour made for ten;
* ``session``: to Idolaf, about training or drilling the men;
* ``muster``: to anyone, "call the muster", "fall in", "muster the company";
* ``address``: with three or more of the ten in the conversation, a speech of 15 words or more about the company.
"""
from __future__ import annotations

import re

ARMOUR = re.compile(r"\b(armou?r|sets?|kit|gear|uniforms?)\b", re.I)
ORDER = re.compile(r"\b(commission|order|make|forge|craft|smith|need|want|quote|price|cost|how much)\b", re.I)
TEN = re.compile(r"\b(ten|10|guard|guards|company|men|soldiers|wardens)\b", re.I)
TRAIN = re.compile(r"\b(train|training|drill|drilling|session|spar|sparring|teach|lesson|instruct)\w*", re.I)
MUSTER = re.compile(r"\b(muster|fall in|form up the company|assemble the (men|company|soldiers))\b", re.I)
SPEECH = re.compile(r"\b(company|together|one unit|serve|brothers|side by side|wardens)\b", re.I)


def actions(text: str, people: set[str], soldiers_present: int) -> list[str]:
    """``people``: questline keys of the NPCs in the conversation ('adrianne', 'idolaf', ...)."""
    t = (text or "").strip()
    if not t:
        return []
    out = []
    if people & {"adrianne", "ulfberth"} and ARMOUR.search(t) and ORDER.search(t) and TEN.search(t):
        out.append("quote")
    if "idolaf" in people and TRAIN.search(t):
        out.append("session")
    if MUSTER.search(t):
        out.append("muster")
    if soldiers_present >= 3 and len(t.split()) >= 15 and SPEECH.search(t):
        out.append("address")
    return out
