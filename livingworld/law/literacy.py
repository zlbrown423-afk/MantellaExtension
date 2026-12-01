"""What an NPC knows of the law, by who they are (design doc section 5.4).

Four tiers, from data the world already holds:

====  ===========  ==============================================================================================
tier  who          how it is found
====  ===========  ==============================================================================================
3     legal        holds a judicial or executive office (``offices.py``: Jarl, steward, magistrate, judge, reeve)
2     enforcement  holds the captaincy or housecarl's office, is a guard the player has met (``guard_profile``),
                   serves in a guard (``v_service``), or the game says they are a guard
1     trade        their role in a community, or their name, says they trade (merchant, smith, innkeeper...)
0     resident     everyone else
====  ===========  ==============================================================================================

A prompt gets law lines only when the player's last words touch the law (``data/literacy.json`` topics), and then at
most two: the law in force in the hold, and the one topic, each at the highest tier the NPC reaches. Lower tiers are
told plainly that they do not know the finer points, so the AI does not invent procedure for a farmer. Nothing here
reveals a case or anyone's private knowledge: it is only what a person in that position would know of the law.
"""
from __future__ import annotations

import functools
import json
import re
from dataclasses import dataclass
from pathlib import Path

from livingworld.law import code as LC
from livingworld.law import offices as OF

DATA = Path(__file__).parent / "data"
MAX_LINES = 2
TRADE_WORDS = ("merchant", "trader", "trade", "shop", "store", "smith", "innkeeper", "inn keeper", "keeper",
               "alchemist", "fletcher", "jeweler", "jeweller", "fence", "tanner", "baker", "brewer", "meadery",
               "fishmonger", "vendor", "stall", "peddler", "pawnbroker", "apothecary", "general goods")


@functools.lru_cache(maxsize=1)
def _data() -> dict:
    with open(DATA / "literacy.json", encoding="utf-8") as f:
        return json.load(f)


@dataclass(frozen=True)
class Topic:
    key: str
    pattern: re.Pattern
    lines: dict[int, str]


def _pattern(words: list[str]) -> re.Pattern:
    parts = []
    for w in words:
        if w.endswith("*"):
            parts.append(r"\b" + re.escape(w[:-1]))
        else:
            parts.append(r"\b" + re.escape(w) + r"\b")
    return re.compile("|".join(parts), re.IGNORECASE)


@functools.lru_cache(maxsize=1)
def topics() -> tuple[Topic, ...]:
    return tuple(Topic(t["key"], _pattern(t["words"]), {int(k): v for k, v in t["lines"].items()})
                 for t in _data()["topics"])


def topics_in(text: str | None) -> list[str]:
    """The law topics the words touch, in the order the data lists them."""
    if not text or not text.strip():
        return []
    return [t.key for t in topics() if t.pattern.search(text)]


def _best(lines: dict[int, str], tier: int) -> str | None:
    usable = [t for t in lines if t <= tier]
    return lines[max(usable)] if usable else None


# ---- who knows how much ----

def _is_guard(db, npc_id: int) -> bool:
    if db.execute("SELECT 1 FROM guard_profile WHERE npc_id = ?", (npc_id,)).fetchone():
        return True
    return db.execute("SELECT 1 FROM v_service WHERE member_id = ? AND status IN ('probation','active')"
                      " AND NOT is_reset", (npc_id,)).fetchone() is not None


def _trades(db, npc_id: int) -> bool:
    texts = [r[0] for r in db.execute("SELECT role FROM membership WHERE npc_id = ? AND role IS NOT NULL",
                                      (npc_id,)).fetchall()]
    r = db.execute("SELECT display_name FROM npc WHERE npc_id = ?", (npc_id,)).fetchone()
    if r:
        texts.append(r[0])
    blob = " ".join(t.lower() for t in texts if t)
    return any(re.search(r"\b" + re.escape(w), blob) for w in TRADE_WORDS)


def tier_of(db, npc_id: int, *, is_guard: bool = False) -> int:
    held = OF.offices_of(db, npc_id)
    if held:
        return max(h.office.literacy for h in held)
    if is_guard or _is_guard(db, npc_id):
        return 2
    if _trades(db, npc_id):
        return 1
    return 0


# ---- the lines ----

def _who(h: OF.Holder | None, fallback: str, prefix: str = "") -> str:
    if h is None or not h.exercising or not h.name:
        return fallback
    return f"{prefix}{h.name}" if prefix and not h.name.lower().startswith(prefix.strip().lower()) else h.name


def facts(db, hold: str, gt: float) -> dict[str, str]:
    """The placeholders the literacy lines use, for this hold on this day."""
    law = LC.in_force(db, hold, gt)
    if hold in OF.holds_with_courts():
        jarl = OF.holder(db, hold, "jarl")
        magistrate = OF.holder(db, hold, "magistrate")
        captain = OF.holder(db, hold, "guard_captain")
    else:
        jarl = magistrate = captain = None
    jarl_name = _who(jarl, "the Jarl", "Jarl ")
    return {
        "hold": hold,
        "code": law.code.name,
        "jarl": jarl_name,
        "Jarl": jarl_name[0].upper() + jarl_name[1:],
        "magistrate": _who(magistrate, "the hold's magistrate"),
        "captain": _who(captain, "the captain of the guard"),
        "talos": ("forbidden by the White-Gold Concordat" if law.applies("talos_worship")
                  else "allowed, whatever the Concordat says"),
    }


def lines(db, npc_id: int, name: str, hold: str | None, said: str | None, gt: float, *,
          is_guard: bool = False) -> list[str]:
    """At most two lines of law for this NPC, or none when the player's words do not touch the law."""
    if not hold or hold not in LC.holds():
        return []
    found = topics_in(said)
    if not found:
        return []
    from livingworld.store.minors import is_child
    if is_child(db, npc_id):
        return []
    return lines_at(db, tier_of(db, npc_id, is_guard=is_guard), name, hold, found[0], gt)


def lines_at(db, tier: int, name: str, hold: str, topic_key: str, gt: float) -> list[str]:
    """The lines a person of ``tier`` gets on one topic (the dev tool shows these without an NPC)."""
    values = dict(facts(db, hold, gt), name=name)
    out: list[str] = []
    head = _best({int(k): v for k, v in _data()["law_in_force"].items()}, tier)
    if head:
        out.append(head.format(**values))
    topic = next(t for t in topics() if t.key == topic_key)
    line = _best(topic.lines, tier)
    if line:
        out.append(line.format(**values))
    return out[:MAX_LINES]


def validate() -> list[str]:
    out = []
    d = _data()
    sample = {"name": "N", "hold": "H", "code": "C", "jarl": "J", "Jarl": "J", "magistrate": "M", "captain": "K",
              "talos": "T"}
    if "0" not in d["law_in_force"]:
        out.append("law_in_force has no tier-0 line")
    for k, v in d["law_in_force"].items():
        try:
            v.format(**sample)
        except (KeyError, IndexError) as e:
            out.append(f"law_in_force {k}: unknown placeholder {e}")
    keys = set()
    for t in d["topics"]:
        if t["key"] in keys:
            out.append(f"topic {t['key']} twice")
        keys.add(t["key"])
        if "0" not in t["lines"]:
            out.append(f"topic {t['key']}: no tier-0 line")
        for k, v in t["lines"].items():
            if int(k) not in (0, 1, 2, 3):
                out.append(f"topic {t['key']}: tier {k} out of range")
            try:
                v.format(**sample)
            except (KeyError, IndexError) as e:
                out.append(f"topic {t['key']} tier {k}: unknown placeholder {e}")
    return out
