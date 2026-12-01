"""Where an NPC's knowledge came from, and the rules that keep it straight (2026-12-01 audit).

Provenance already lives in existing columns; this module only reads and guards them:

=====================  ===============================================================================
firsthand observation  ``memory.source_kind='witnessed'``, ``event_witness.how='saw'``, ``knowledge.origin='witnessed'``
direct participation   ``memory.source_kind='experienced'``, ``event_witness.how='participated'``, and every
                       extraction memory (what was said in a conversation they were in; ``memory_source.utt_id``
                       gives the conversation, line and time)
reported information   ``knowledge.origin`` told / overheard / read / rumor, with ``told_by_id``
inferred               ``knowledge.origin='inferred'``, ``memory.source_kind='inferred'``
unknown                none of the above
=====================  ===============================================================================

The Dec 1 failure: Mjoll stood in the Ragged Flagon while Zachary read the proclamation to Delvin and answered it
herself, yet later "remembered" that Zachary *told* her about it and that she had not seen it. The extraction had
taken Zachary's own words as a report to her. The rules here:

1. **One listening window.** A companion (the player's follower or squad member) hears a conversation from its
   start, even when Mantella adds them late: they were walking with the player. Everyone else hears from when
   they joined. The dialogue view (``dialogue/group.py``), the memory extraction and Mantella's summaries all
   use this, so nobody answers what they will later "not have heard", and a late stranger is not shown what
   was said before they came.
2. **A report is not hearsay when the listener was there.** A report the extraction finds ("Zachary announced
   the proclamation to Delvin") is dropped as hearsay when the listener heard the subject *do* it in words, in
   a conversation they took part in (this one or one in the last ``WITNESS_DAYS``): a line with the report's
   content words that is the act itself, not a telling of it afterwards ("I helped Gerdur yesterday" is a
   telling, and stays a report). The memory of the conversation already holds it, as participation.
3. **Never downgrade.** Someone who saw an event, or holds its claim as witnessed, never also gets a told copy.
4. **Recall says "I did not see it myself" only when they were not there.**

Off with ``MANTELLA_LW_PROVENANCE=0``.
"""
from __future__ import annotations

import os
import re

ENV = "MANTELLA_LW_PROVENANCE"
WITNESS_DAYS = 2.0
_STOP = {"the", "and", "that", "this", "with", "they", "them", "their", "there", "then", "what", "when", "from",
         "have", "has", "had", "was", "were", "been", "for", "into", "onto", "about", "said", "told", "our", "your",
         "his", "her", "him", "she", "you", "are", "will", "would", "could", "some", "just", "very"}


def enabled() -> bool:
    return os.environ.get(ENV, "").strip().lower() not in {"0", "false", "no", "off"}


def _stem(word: str) -> str:
    for suffix in ("ation", "ing", "ed", "es", "s"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def content_words(text: str) -> set[str]:
    return {_stem(w) for w in re.findall(r"[a-z']+", (text or "").lower()) if len(w) > 3 and w not in _STOP}


def matches(did: str, line: str, need: float = 0.6) -> bool:
    """The line holds most of the report's content words (stemmed): 'announced the Proclamation to Delvin' and
    'Delvin, I proclaim ... by this proclamation' share 'proclam' and 'delvin'."""
    want = content_words(did)
    if not want:
        return False
    have = content_words(line)
    hits = sum(1 for w in want if w in have or any(h.startswith(w[:5]) and len(w) >= 5 for h in have))
    return hits / len(want) >= need


def listener_was_there(db, holder: int, subject: int, did: str, conv_id: int | None, game_time: float | None,
                       days: float = WITNESS_DAYS, any_line: bool = False) -> int | None:
    """The utterance id of a line in which ``subject`` said what the report says they did, in a conversation
    ``holder`` was part of (``conv_id`` or one started in the ``days`` before ``game_time``) while it was said;
    None when the holder was not there for it.

    ``any_line`` (for rows written before the listening-window rule): any line of those conversations counts,
    since a companion Mantella added late was still standing there."""
    seq_rule = "" if any_line else " AND u.seq > p.joined_seq AND (p.left_seq IS NULL OR u.seq <= p.left_seq)"
    rows = db.execute(
        "SELECT u.utt_id, u.text FROM v_utterance u"
        " JOIN participant p ON p.conv_id = u.conv_id AND p.npc_id = ?"
        " JOIN conversation c ON c.conv_id = u.conv_id"
        f" WHERE u.speaker_id = ?{seq_rule}"
        " AND (u.conv_id = ? OR (c.started_gt >= ? AND c.started_gt <= ?))"
        " ORDER BY u.game_time DESC LIMIT 400",
        (holder, subject, conv_id if conv_id is not None else -1,
         (game_time or 0.0) - days, (game_time or 0.0) + 1e-6)).fetchall()
    for utt_id, text in rows:
        if matches(did, text) and not narrates(did, text):
            return utt_id
    return None


_PAST = re.compile(r"\b(yesterday|ago|earlier|already|last (?:night|week|month|time)|the other day|before|"
                   r"i've|we've|i'd|we'd|i had|we had|did|was|were)\b", re.IGNORECASE)


def narrates(did: str, line: str) -> bool:
    """The line tells of the act afterwards ("I helped Gerdur fix the mill wheel yesterday") rather than being the
    act itself ("Delvin Mallory, by this proclamation ..."): it uses the report's own past-tense verb, or speaks of
    the past. Only a line that is the act shows the listener was there."""
    verb = (did.split() or [""])[0].lower()
    if verb and re.search(rf"\b{re.escape(verb)}\b", line.lower()):
        return True
    return bool(_PAST.search(line))


def holds_firsthand(db, holder: int, claim_id: int | None = None, event_id: int | None = None) -> bool:
    """The holder saw the event or took part in it, or holds the claim as witnessed."""
    if claim_id is not None:
        if db.execute("SELECT 1 FROM knowledge WHERE holder_id = ? AND claim_id = ? AND origin = 'witnessed'"
                      " AND superseded_by IS NULL", (holder, claim_id)).fetchone():
            return True
        if event_id is None:
            row = db.execute("SELECT truth_event_id FROM claim WHERE claim_id = ?", (claim_id,)).fetchone()
            event_id = row[0] if row else None
    if event_id is not None and db.execute("SELECT 1 FROM event_witness WHERE event_id = ? AND npc_id = ?",
                                           (event_id, holder)).fetchone():
        return True
    return False


def heard_in_person(db, holder: int, claim: dict) -> bool:
    """For a 'reported' claim (a told copy): the subject did the thing in words, in the conversation the report
    came from or one shortly before it, and the holder was part of that conversation. Checked at recall, so rows written before
    these rules existed read right too (the Dec 1 proclamation)."""
    if claim.get("act") != "reported" or not claim.get("source_utt_id"):
        return False
    row = db.execute("SELECT conv_id FROM utterance WHERE utt_id = ?", (claim["source_utt_id"],)).fetchone()
    if row is None:
        return False
    return listener_was_there(db, holder, claim["subject_id"], claim.get("detail") or "", row[0],
                              claim.get("game_time"), any_line=True) is not None
