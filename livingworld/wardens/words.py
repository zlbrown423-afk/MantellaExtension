"""Reading the player's orders to a detachment commander. Plain pattern rules, no model call.

Narrow on purpose (like ``squad/words.py``): an order is a plain instruction ("put Haldor on the gate", "take
command of the Riften detachment"), never a question about it ("would you take command?") or a condition ("if you
take command"). Anything unclear is left for the conversation.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_NOT = re.compile(r"\b(?:don'?t|do\s+not|never|if|unless|would\s+you|could\s+you\s+ever|whether|should\s+i)\b", re.I)

_APPOINT = re.compile(
    r"\b(?:take|assume)\s+command\s+of\s+(?:the\s+)?(?:\w+\s+)?(?:detachment|wardens|watch)|"
    r"(?:i\s*'?m|i\s+am)\s+(?:appointing|making|naming)\s+you\s+(?:the\s+)?(?:commander|captain)|"
    r"you\s+(?:now\s+)?command\s+(?:the\s+)?(?:\w+\s+)?(?:detachment|wardens|watch)|"
    r"you\s*'?re\s+(?:now\s+)?(?:in\s+command|the\s+(?:new\s+)?commander)", re.I)

_ASSIGN = re.compile(r"\b(?:put|move|send|assign|station|post|place|switch|transfer)\s+(?P<who>[A-Z][\w'-]+)\s+"
                     r"(?:to|on|at|onto|over\s+to|by|near)\s+(?P<where>[^.!?;]+)", re.I)

_INSIST = re.compile(r"\b(?:i\s+insist|that\s*'?s\s+an\s+order|that\s+is\s+an\s+order|do\s+it\s+anyway|do\s+as\s+i\s+say|"
                     r"i\s+don'?t\s+care|regardless)\b", re.I)

_APPROVE = re.compile(r"\b(?:you\s+have\s+my\s+(?:permission|authori[sz]ation|approval|blessing|leave)|"
                      r"(?:i\s+)?(?:authori[sz]e|approve)\s+(?:it|that|the)|permission\s+granted|request\s+approved|"
                      r"go\s+ahead\s+with\s+(?:it|the))\b", re.I)
_DENY = re.compile(r"\b(?:request\s+denied|permission\s+denied|(?:i\s+)?(?:deny|refuse|forbid)\s+(?:it|that|the)|"
                   r"not\s+authori[sz]ed|stand\s+down\s+on\s+that)\b", re.I)

_RAID = re.compile(r"\b(?i:raid|storm|attack|assault|clear\s+out|sweep)\s+(?i:the\s+)?(?P<where>(?i:ratway|ragged\s+flagon|"
                   r"cistern|warehouse)|[A-Z][\w'-]+(?:\s+[A-Z][\w'-]+)?)")   # a named place, not "attack them"
_NOT_NAMES = {"the", "a", "an", "it", "that", "this", "him", "her", "them", "your", "my", "some", "everyone", "someone",
              "one", "two", "all", "me", "us", "you"}


@dataclass(frozen=True)
class Order:
    verb: str                 # appoint | assign | approve | deny | raid
    who: str | None = None    # a Warden's name as said
    where: str | None = None  # the place words as said
    insist: bool = False


def _clean(text: str) -> str:
    return (text or "").replace("’", "'").replace("‘", "'").strip()


def orders(text: str) -> list[Order]:
    t = _clean(text)
    if not t:
        return []
    out: list[Order] = []
    insist = bool(_INSIST.search(t))
    for sentence in re.split(r"(?<=[.!?;])\s+", t):
        if _NOT.search(sentence) or sentence.rstrip().endswith("?"):
            continue
        if _APPOINT.search(sentence):
            out.append(Order("appoint"))
            continue
        for m in _ASSIGN.finditer(sentence):
            if m.group("who").lower() not in _NOT_NAMES:
                where = re.split(r",|\bthat\b|\band\b\s+(?:then|keep)", m.group("where"))[0].strip()
                out.append(Order("assign", m.group("who"), where, insist))
        if _APPROVE.search(sentence):
            out.append(Order("approve"))
        elif _DENY.search(sentence):
            out.append(Order("deny"))
        m = _RAID.search(sentence)
        if m and not _ASSIGN.search(sentence):
            out.append(Order("raid", where=m.group("where"), insist=insist))
    return out
