"""Opinions follow evidence (Dec 1 Riften audit, issue 4).

One witnessed shove in Riften became Mjoll's settled view that Zachary is "quick to violence". A single event can
move how someone feels; it does not, on its own, become a judgement of character:

* one event moves a standing by at most ``EVENT_CAP`` per domain (reputation.deltas);
* the strong form of an opinion ("is very ...", "is badly ...") needs ``STRONG_EVIDENCE`` distinct events;
* a bystander who is not close to the victim keeps what they saw, without a verdict on the attacker's nature
  (perception/formation.hit_for_witness).

Off with ``MANTELLA_LW_EVIDENCE_RULE=0``.
"""
from __future__ import annotations

import os

ENV = "MANTELLA_LW_EVIDENCE_RULE"
EVENT_CAP = 0.25
STRONG_EVIDENCE = 2


def enabled() -> bool:
    return os.environ.get(ENV, "").strip().lower() not in {"0", "false", "no", "off"}
