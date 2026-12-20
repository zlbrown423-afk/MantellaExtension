"""The enforcement data files, level names, and the provisional-policy log."""
from __future__ import annotations

import functools
import json
import logging
import os
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

DATA = os.path.join(os.path.dirname(__file__), "data")

RESISTANCE = ("R0", "R1", "R2", "R3", "R4", "R5", "R6")
FORCE = ("F0", "F1", "F2", "F3")
SEVERITY = ("S1", "S2", "S3", "S4", "S5")
BELIEFS = ("justified", "doubtful", "wrong")
ACTIONS = ("attack", "arrest", "intervene")


@functools.lru_cache(maxsize=1)
def rules() -> dict:
    with open(os.path.join(DATA, "rules.json"), encoding="utf-8") as f:
        return json.load(f)


@functools.lru_cache(maxsize=1)
def convictions() -> dict:
    with open(os.path.join(DATA, "convictions.json"), encoding="utf-8") as f:
        return json.load(f)


def person(name: str | None) -> dict:
    """The convictions entry for a display name (aliases followed), or {} when nothing is known."""
    people = convictions()["people"]
    entry = people.get((name or "").strip()) or {}
    if "alias_of" in entry:
        entry = people.get(entry["alias_of"]) or {}
    return entry


def group(key: str) -> dict:
    return convictions()["groups"].get(key) or {}


def force_index(f: str) -> int:
    return FORCE.index(f)


def resistance_index(r: str) -> int:
    return RESISTANCE.index(r)


def severity_index(s: str) -> int:
    return SEVERITY.index(s)


def r3(x: float) -> float:
    """Every score is rounded to 3 decimals before it is compared with a threshold, so a boundary is exact."""
    return round(float(x) + 0.0, 3)


@dataclass
class Provisional:
    """The gaps one judgement filled by a documented provisional policy. Stored with the row and logged."""
    items: list[dict] = field(default_factory=list)

    def add(self, what: str, policy: str, used: object) -> None:
        self.items.append({"missing": what, "policy": policy, "used": used})
        logger.log(23, f"Living World enforce: provisional policy used: {what} unknown, {policy} (used {used!r})")

    def json(self) -> str:
        return json.dumps(self.items)

    def __bool__(self) -> bool:
        return bool(self.items)


def validate() -> list[str]:
    """Problems in the shipped enforcement data (empty when sound)."""
    out = []
    r = rules()
    c = r["conscience"]
    b = c["bands"]
    if not (b["willing_min"] > b["torn_min"]):
        out.append("conscience bands out of order")
    if not (c["accomplice_min"] >= b["willing_min"]):
        out.append("accomplice_min must not be below willing_min")
    for k, w in c["weights"].items():
        if k not in c["ranges"]:
            out.append(f"conscience factor {k} has no range")
    pos = sum(w * max(c["ranges"][k]) for k, w in c["weights"].items() if w > 0)
    neg = sum(w * max(abs(v) for v in c["ranges"][k]) for k, w in c["weights"].items() if w < 0)
    if pos > 1.0 + 1e-9 or -neg > 1.0 + 1e-9:
        out.append("conscience weights can exceed the -1..1 scale before clamping")
    f = r["force"]["by_resistance"]
    for lvl in RESISTANCE:
        if lvl not in f:
            out.append(f"force table has no {lvl}")
    if set(f["R3"]) != set(SEVERITY):
        out.append("R3 must name every original-offence severity S1..S5")
    if any(v == "F3" for v in f["R3"].values()):
        out.append("flight must never allow lethal force")
    for lvl, v in f.items():
        if lvl != "R6" and v == "F3":
            out.append(f"{lvl} allows lethal force; only R6 may")
    amounts = [e["amount"] for e in r["bounty"]["vanilla"]]
    if amounts != sorted(set(amounts)):
        out.append("vanilla bounty table must be strictly ascending")
    from livingworld.law import code as LC
    for k, key in r["offences"].items():
        if not k.startswith("_") and LC.offense(key) is None:
            out.append(f"offence {key} is not in law/data/offenses.json")
    for name, p in convictions()["people"].items():
        if "alias_of" in p:
            if p["alias_of"] not in convictions()["people"]:
                out.append(f"{name}: alias of unknown {p['alias_of']}")
            continue
        if p.get("morality") is not None and "verified" not in (p.get("morality_source") or ""):
            out.append(f"{name}: a morality value without a verified source")
        for g in list(p.get("groups") or []) + list((p.get("opposes") or {})):
            if g not in convictions()["groups"]:
                out.append(f"{name}: unknown group {g}")
    return out
