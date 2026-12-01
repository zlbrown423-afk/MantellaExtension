"""Evidence, investigations and findings (design doc TNTkKs9uLTTpaSHB4Dm3JQ, migration 033).

Rules only, no AI call of its own. What people say stays theirs (``knowledge``, ``memory``); what is entered into an
investigation is an *exhibit* of a *matter*, with a copy of the words and a pointer to where they came from, so
forgetting a conversation never removes evidence and remembering an allegation never makes it a fact.

* ``records``  matters, parties, exhibits, bearings, retractions (append-only, on the save timeline)
* ``roots``    where an exhibit really comes from: independence is decided on its root, never on how often it is said
* ``support``  per-element support and contradiction from independent roots
* ``review``   the investigation states, budgets, reviews, reopening; the legal layer's three statuses
* ``prompts``  the few rule-written lines an investigator or witness sees
* ``extract``  statements given to an investigator, from the extraction call that already runs
* ``bridge``   guard incidents (guard/incident.py) become matters

Off with ``MANTELLA_LW_EVIDENCE=0`` (the tables stay empty and every older path is unchanged).
"""
from __future__ import annotations

import os

ENV = "MANTELLA_LW_EVIDENCE"


def enabled() -> bool:
    return os.environ.get(ENV, "").strip().lower() not in {"0", "false", "no", "off"}
