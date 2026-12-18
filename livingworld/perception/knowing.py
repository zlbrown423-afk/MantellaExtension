"""How an NPC came to know something, said in every line of their prompt (knowledge source classes).

The stores already record the source of every piece of knowledge (``memory/provenance.py`` lists the
columns). This module turns that column into words, so the model never meets a bare fact whose source it
has to guess, and speculation is never shown as knowledge:

==================  =====================================  ==============================================
class               stored as                              shown as
==================  =====================================  ==============================================
participated        memory.source_kind 'experienced'       "(..., it happened to me)"
witnessed           'witnessed' / origin 'witnessed'       "(..., I saw it myself)"
heard, unseen       'heard'                                "(..., I heard it but did not see it)"
overheard           origin 'overheard'                     "I overheard X say that ..."
told                'told' / origin 'told'                 "X told me that ... I did not see it myself."
read                origin 'read'                          "I read, in something X wrote, that ..."
rumor               origin 'rumor'                         "X passed on a rumour that ... Only a rumour."
inferred            'inferred' / origin 'inferred'         "I suspect, but do not know, that ..."
unknown             no row at all                          nothing: the block says anything not listed is
                                                           not known
==================  =====================================  ==============================================

Fixes two old renderings in ``v_known_facts``: 'overheard' and 'read' rows read "Hilde overheard that ..."
(as if the teller had overheard it), and a plain 'inferred' row read "I know ...".

Off with ``MANTELLA_LW_SENSES=0`` (the same switch as the sense gate): the old wording comes back.
"""
from __future__ import annotations

from livingworld.perception import senses

SOURCE_CLASSES = ("participated", "witnessed", "heard", "overheard", "told", "read", "rumor", "inferred", "unknown")

_MEMORY_TAGS = {
    "experienced": ", it happened to me",
    "witnessed": ", I saw it myself",
    "heard": ", I heard it but did not see it",
    "told": ", someone told me; I did not see it",
    "inferred": ", my own guess, not something I know",
}
_OLD_TAGS = {"experienced": ", it happened to me", "witnessed": ", I saw it myself"}


def source_class(source_kind: str | None = None, origin: str | None = None) -> str:
    """One class name for a memory ``source_kind`` or a knowledge ``origin``."""
    if source_kind:
        return {"experienced": "participated", "witnessed": "witnessed", "heard": "heard", "told": "told",
                "inferred": "inferred"}.get(source_kind, "unknown")
    if origin:
        return {"self": "participated", "witnessed": "witnessed", "told": "told", "overheard": "overheard",
                "read": "read", "rumor": "rumor", "inferred": "inferred"}.get(origin, "unknown")
    return "unknown"


def memory_tag(source_kind: str | None) -> str:
    """The bracketed source note after a memory's time ("(yesterday, I saw it myself) ...")."""
    table = _MEMORY_TAGS if senses.enabled() else _OLD_TAGS
    return table.get(source_kind or "", "")


def _about(subject: str | None, topic: str | None, predicate: str, value: str) -> str:
    return f"{subject or topic}'s {predicate} is {value}"


def fact_line(line: str, origin: str | None, told_by: str | None, subject: str | None, topic: str | None,
              predicate: str | None, value: str | None) -> str:
    """A ``v_known_facts`` row, with its source said right. Only the renderings that were wrong change."""
    if not senses.enabled() or not predicate:
        return line
    if origin == "overheard" and told_by:
        return f"I overheard {told_by} say that {_about(subject, topic, predicate, value or '')}"
    if origin == "read" and told_by:
        return f"I read, in something {told_by} wrote, that {_about(subject, topic, predicate, value or '')}"
    if origin == "rumor" and told_by:
        return (f"{told_by} passed on a rumour that {_about(subject, topic, predicate, value or '')}; "
                f"it is only a rumour")
    if origin == "inferred" and not predicate.startswith("belief:"):
        return f"I suspect, but do not know, that {_about(subject, topic, predicate, value or '')}"
    return line


def heard_origins_sql() -> str:
    """The knowledge origins recalled as secondhand news (quoted, for an SQL IN list)."""
    if not senses.enabled():
        return "'told'"
    return "'told','overheard','read','rumor'"


def secondhand_line(origin: str, teller: str, text: str, doubt: str) -> str:
    """One piece of secondhand news, worded by how it reached them."""
    if origin == "overheard":
        return f"I overheard {teller} saying that {text}. {doubt} Nobody told me directly and I did not see it."
    if origin == "read":
        return f"I read, in something {teller} wrote, that {text}. {doubt} I did not see it myself."
    if origin == "rumor":
        return f"{teller} passed on a rumour that {text}. It is only a rumour; I did not see it."
    return f"{teller} told me that {text}. {doubt} I did not see it myself."
