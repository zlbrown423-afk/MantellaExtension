"""Dynamic bounty, arrest and lawful hostility, phase E1 (design doc https://claude.ai/artifact/W67gsdkgbwb63WpDT7WYyf,
revision 2 with the eight E1 amendments).

Server rules only. Nothing here talks to Papyrus, changes a plugin, or touches the vanilla follower commands
(including the VR pointer). With ``MANTELLA_LW_ENFORCE=1`` the only live effect is on Mantella's own tool calls:

* a follower's Attack on someone other than the player is judged before it reaches the game (``gate.py``);
* ReportCrime amounts snap to the vanilla table and every ReportCrime / AbsolveCrime is written to an audit ledger
  that links charge, crime faction, amount and reason (``ledger.py``);
* a follower ordered in words to attack or arrest someone is told their decision in a per-turn note, and guards and
  followers recall warrants and their own decisions (``prompts.py``).

Three judgements are kept apart and stored side by side, never derived from each other:

* willingness (``conscience.py``): how much a person wants to do it, -1..1;
* belief (``belief.py``): whether, from what they know, the action is justified, doubtful or wrong; about one action
  (attack, arrest, or stopping a crime in progress), because being right to stop a crime is not being right to arrest;
* the legal ruling (``legitimacy.py`` with ``force.py``): lawful, excessive or unlawful, from authority, grounds,
  procedure and proportion. The player's vanilla bounty is a fourth record, kept by the game.

Missing information is never treated as verified: every gap filled by a provisional policy (unknown Morality,
unknown original-offence severity, an unrecorded swing start, an unknown crime faction) is stored with the row
(``provisional_json`` / ``provisional``) and logged (``provisional.py``).

``transitions.py`` is a Python MODEL of the E4 Resisting faction design. It shows the design is consistent; it is
not evidence of what Papyrus or Skyrim VR will do (every engine assumption is listed as an in-game question).

No AI calls. Children are never part of any of it. All state is on the save timeline (migration 047).
OFF unless ``MANTELLA_LW_ENFORCE=1``.
"""
from __future__ import annotations

import os

ENV = "MANTELLA_LW_ENFORCE"
_ON = {"1", "true", "yes", "on"}


def enforce_enabled() -> bool:
    return os.environ.get(ENV, "").strip().lower() in _ON
