"""The evidence standards (``evidence/data/standards.json``) and the offence elements (``law/data/offenses.json``)."""
from __future__ import annotations

import functools
import json
from dataclasses import dataclass
from pathlib import Path

_HERE = Path(__file__).resolve().parent
STANDARDS_FILE = _HERE / "data" / "standards.json"
OFFENSES_FILE = _HERE.parent / "law" / "data" / "offenses.json"

CLASSES = ("RUMOR", "UNVERIFIED_ALLEGATION", "FIRSTHAND_TESTIMONY", "SECONDHAND_TESTIMONY", "PHYSICAL_EVIDENCE",
           "DOCUMENTARY_EVIDENCE", "FINANCIAL_RECORD", "OFFICIAL_RECORD")
FACETS = ("event", "identity", "intent", "responsibility")


@functools.lru_cache(maxsize=1)
def standards() -> dict:
    return json.loads(STANDARDS_FILE.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Element:
    key: str
    facet: str
    label: str


@dataclass(frozen=True)
class Offense:
    key: str
    name: str
    elements: tuple[Element, ...]

    def element(self, key: str) -> Element | None:
        return next((e for e in self.elements if e.key == key), None)


@functools.lru_cache(maxsize=1)
def _offenses() -> dict[str, Offense]:
    raw = json.loads(OFFENSES_FILE.read_text(encoding="utf-8"))["offenses"]
    out = {}
    for key, o in raw.items():
        elements = tuple(Element(e["key"], e["facet"], e.get("label", e["key"])) for e in o.get("elements") or ())
        if any(e.facet not in FACETS for e in elements):
            raise ValueError(f"offence {key}: unknown facet")
        out[key] = Offense(key, o.get("name", key), elements)
    return out


def offense(key: str) -> Offense | None:
    return _offenses().get(key)


def offense_keys() -> list[str]:
    return sorted(_offenses())
