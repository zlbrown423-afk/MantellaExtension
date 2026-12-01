"""Routine follower mechanics are state, not memories (2026-12-01, issue 7).

Telling Lydia to follow, wait, come back, mount up, or hold a formation is how Skyrim is played. Before this, each
such exchange could become one of the three memories the extraction keeps from a conversation ("Zachary asked me
to accompany him, and I agreed"), and repeated ones piled up, crowding out what mattered and nudging the NPC to
keep asking whether they should come along.

Three kinds, kept apart:

1. **Operational state** (who follows, waits, is dismissed, formation): the game and the squad tables already
   hold it; the prompt states it as the present ("Lydia is with Zachary as his companion; that is settled").
2. **Routine interaction** (a plain follow, wait, dismiss, mount, gear or travel order, a repeated confirmation):
   never stored as a memory. Filtered here, before the memory row is written, never written and removed later.
3. **Significant narrative events**: everything else, including a follower exchange that carries weight: a
   refusal on moral grounds, joining or leaving after a quarrel, an offer to come along into danger, being
   dismissed after a betrayal. Those stay memories.

And repeats: a memory about a companion exchange that says what one of the NPC's recent memories already says is not
written again ("I agreed to come along into the Ratway" once, not after every reload). Other repeats are left alone:
helping with the firewood again is a new day's news.

Rules only, no model call; the extraction prompt is told the same. Off with ``MANTELLA_LW_ROUTINE_FILTER=0``.
"""
from __future__ import annotations

import os
import re

ENV = "MANTELLA_LW_ROUTINE_FILTER"
REPEAT_DAYS = 3.0
REPEAT_OVERLAP = 0.8

EXTRACTION_RULE = """- Not memories: routine companion mechanics, such as being asked to follow, wait, come back, keep up, mount or
  dismount, take or hold gear, keep a formation, travel to a place, being dismissed, or agreeing to any of these
  again. They are kept elsewhere as the current state. Exception: when the exchange carried real weight (a refusal
  on principle, joining or leaving after a quarrel, choosing to come along into danger, being sent away after a
  betrayal), it is a memory."""

_ROUTINE = re.compile(
    r"\b(follow(?:ing|ed)?|accompan(?:y|ied|ying)|come (?:along|with)|came (?:along|with)|tag along|join(?:ed)? (?:him|her|them|"
    r"you)|wait(?:ed|ing)? (?:here|there|for)|stay(?:ed)? (?:here|behind|put)|come back|return(?:ed)? to (?:him|her|them)|"
    r"keep up|catch up|dismiss(?:ed)?|part(?:ed)? ways|go home|mount(?:ed)?|dismount(?:ed)?|horse|saddle|"
    r"(?:carry|carried|hold|held) (?:his|her|their|the) (?:gear|things|pack|items)|equip(?:ment|ped)?|armou?r on|"
    r"formation|fall in|line up|take point|lead the way|travel(?:led|ed)? (?:to|with))\b", re.IGNORECASE)

_WEIGHT = re.compile(
    r"\b(refus\w*|won't|will not|wouldn't|disagree\w*|argu\w*|quarrel\w*|fight with|angry|furious|betray\w*|lied|"
    r"trust\w*|danger\w*|deadly|risk\w*|mission|operation|swore|sworn|promis\w*|vow\w*|oath|moral\w*|wrong|"
    r"forgiv\w*|apolog\w*|despite|even though|because|love|grief|mourn\w*|honou?r|duty|guild|thieves|war|"
    r"proud|ashamed|afraid|scared)\b", re.IGNORECASE)


def enabled() -> bool:
    return os.environ.get(ENV, "").strip().lower() not in {"0", "false", "no", "off"}


def is_routine(text: str) -> bool:
    """A memory that only records a companion mechanic, with nothing that makes it matter."""
    return bool(_ROUTINE.search(text or "")) and not _WEIGHT.search(text or "")


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z']+", (text or "").lower()) if len(w) > 2}


def repeats(db, owner_id: int, text: str, game_time: float | None) -> bool:
    """A companion exchange one of the owner's memories from the last ``REPEAT_DAYS`` already records (most of the
    same words)."""
    if not _ROUTINE.search(text or ""):
        return False
    mine = _words(text)
    if len(mine) < 3:
        return False
    rows = db.execute("SELECT content FROM memory WHERE owner_id = ? AND superseded_by IS NULL AND occurred_gt >= ?"
                      " ORDER BY occurred_gt DESC LIMIT 60", (owner_id, (game_time or 0.0) - REPEAT_DAYS)).fetchall()
    for (content,) in rows:
        theirs = _words(content)
        if theirs and len(mine & theirs) / len(mine | theirs) >= REPEAT_OVERLAP:
            return True
    return False
