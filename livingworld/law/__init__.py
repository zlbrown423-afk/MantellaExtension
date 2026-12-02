"""The legal system (design doc 2026-12-01, https://claude.ai/artifact/Qt2sHKnsL4PN6GMaCxpNKi).

Rules decide every legal outcome; the AI only voices it. This package sits on top of the evidence layer
(``livingworld/evidence``), which owns matters, exhibits and element support. Phase J1 (here) holds:

* the **legal code** (``code.py``): offense definitions with their elements (``data/offenses.json``, shared with
  the evidence layer), the Imperial and Stormcloak codes, hold edicts, and edicts, amendments and repeals made in
  play (``law_change``, migration 034). ``in_force(db, hold, gt)`` is the law of one hold on one day;
* the **offices** (``offices.py``): Jarl, steward, housecarl, magistrate, judge, captain, reeve per hold, with
  their powers; defaults from ``data/offices.json``, appointments and removals made in play in ``office_term``;
* **legal knowledge by role** (``literacy.py``): a resident, a merchant, a guard and an official each know a
  different slice of the law, and an NPC's prompt shows at most two lines of it, only when the player's words
  touch the law.

Cases, charges, hearings, judgments, sentences, appeals and pardons come in J2 to J5.

OFF unless ``MANTELLA_LW_LAW=1``. Children never take part.
"""
from __future__ import annotations

import os

ENV = "MANTELLA_LW_LAW"
_ON = {"1", "true", "yes", "on"}


def law_enabled() -> bool:
    return os.environ.get(ENV, "").strip().lower() in _ON
