"""Hand-edited rules (``data/governance.json``): treasury lines, authority, officials, petition kinds."""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

DATA = Path(__file__).parent / "data"
EFFECT_TYPES = ("regard", "public", "news", "followup", "assign")
ROLES = ("steward", "jarl", "commander", "housecarl")


@dataclass(frozen=True)
class Line:
    line: str
    category: str
    kind: str
    amount: int
    words: str


@dataclass(frozen=True)
class Official:
    role: str
    key: str
    name: str
    plugin: str
    base_id: str


@lru_cache(maxsize=1)
def raw() -> dict[str, Any]:
    with open(DATA / "governance.json", encoding="utf-8") as f:
        return json.load(f)


def hold() -> str:
    return str(raw()["hold"])


def court_key() -> str:
    return str(raw()["court"])


def community_key() -> str:
    return str(raw().get("community") or "")


def treasury() -> dict[str, Any]:
    return raw()["treasury"]


def week_days() -> int:
    return int(treasury().get("week_days", 7))


def income() -> list[Line]:
    return [Line(l["line"], l["category"], l["kind"], int(l["amount"]), l.get("words", l["line"]))
            for l in treasury().get("income", [])]


def expense() -> list[Line]:
    return [Line(l["line"], l["category"], l["kind"], int(l["amount"]), l.get("words", l["line"]))
            for l in treasury().get("expense", [])]


def weekly_expense() -> int:
    return sum(l.amount for l in expense())


def authority() -> dict[str, Any]:
    return raw()["authority"]


def officials() -> dict[str, Official]:
    return {role: Official(role, o["key"], o["name"], o["plugin"], o["base_id"])
            for role, o in raw()["officials"].items()}


def petition_kinds() -> dict[str, dict[str, Any]]:
    return raw()["petitions"]


def kind(key: str) -> dict[str, Any] | None:
    return petition_kinds().get(key)


def works() -> list[str]:
    return list(raw().get("works", []))


def norm_form(form: str | int | None) -> int | None:
    if form is None or form == "":
        return None
    try:
        return int(str(form), 16) & 0xFFFFFF if isinstance(form, str) else int(form) & 0xFFFFFF
    except ValueError:
        return None


def validate() -> list[str]:
    """Problems in the data file ([] when it is sound)."""
    out = []
    t = treasury()
    if int(t.get("opening", 0)) < 0:
        out.append("treasury.opening below zero")
    for role in ROLES:
        if role not in raw().get("officials", {}):
            out.append(f"no official for role {role!r}")
    for key, k in petition_kinds().items():
        opts = k.get("options") or []
        if len(opts) < 2:
            out.append(f"petition {key}: fewer than two options")
        keys = [o.get("key") for o in opts]
        if len(set(keys)) != len(keys):
            out.append(f"petition {key}: option keys repeat")
        if k.get("default") not in keys:
            out.append(f"petition {key}: default {k.get('default')!r} is not an option")
        if int(k.get("wait_days", 0)) <= 0:
            out.append(f"petition {key}: wait_days must be positive")
        for o in opts:
            if not o.get("words"):
                out.append(f"petition {key}.{o.get('key')}: no words")
            for e in o.get("effects", []) + [x for e in o.get("effects", []) for x in e.get("on_done", []) + e.get("on_failed", [])]:
                if e.get("type") not in EFFECT_TYPES:
                    out.append(f"petition {key}.{o.get('key')}: unknown effect {e.get('type')!r}")
                if e.get("type") == "followup" and e.get("kind") not in petition_kinds():
                    out.append(f"petition {key}.{o.get('key')}: follow-up of unknown kind {e.get('kind')!r}")
                if e.get("type") in ("regard",) and e.get("who") not in ROLES + ("petitioner",):
                    out.append(f"petition {key}.{o.get('key')}: regard for unknown role {e.get('who')!r}")
                if e.get("type") == "assign" and e.get("agent") not in ROLES:
                    out.append(f"petition {key}.{o.get('key')}: assignment to unknown role {e.get('agent')!r}")
    return out
