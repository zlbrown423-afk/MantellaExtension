"""Situational awareness and tactical choice for any NPC or group, of any faction (Whiterun Crisis doc, section 4).

Three steps, kept apart on purpose:

1. **perception** (``assess.py``): what ONE observer can actually see right now: how many people, armed or not,
   in what armour, how hurt, which side they appear to be on, whether a leader they recognise is among them,
   formation, and the ground. Anyone the observer cannot see is not counted. Nothing here knows a hidden truth.
2. **assessment** (``assess.py``): the observer's estimate of relative strength, with a confidence that falls at
   night, at range and when part of the other group is out of sight.
3. **decision** (``decide.py``): what this observer chooses, from the assessment, their mission and their
   **doctrine** (``doctrine.py``): caution, aggression, ambition, discipline and desperation, from a named
   preset, a commander's entry, or the person's own Living World traits. A cautious commander, an ambitious officer
   and a desperate bandit facing the same odds do not choose the same thing.

All pure rules, no model call, no database writes; deterministic for the same input. The game will run a cut-down
copy of ``decide`` in Papyrus for split-second choices (Milestone 2), fed the doctrine numbers from here
(``doctrine.wire``); Python uses the full version for anything resolved while the player is away and as the
tested reference. Not a Living World switch of its own: whoever calls it (``livingworld/crisis``) is.
"""
from __future__ import annotations

ACTIONS = ("engage", "detain", "intimidate", "negotiate", "shadow", "ambush", "call_reinforcements", "retreat",
           "avoid")
MISSIONS = ("patrol", "escort", "hold", "hunt", "capture", "parley", "travel")
