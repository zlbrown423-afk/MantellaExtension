"""The company's people, read from ``data/company.json`` (see its ``_about``)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).parent / "data"
ORIGINS = {"legion": "silver", "stormcloak": "gold"}
ORIGIN_WORDS = {"legion": "the Imperial Legion", "stormcloak": "the Stormcloaks"}
MEASURES = ("discipline", "morale", "training")


@dataclass(frozen=True)
class Soldier:
    key: str
    name: str
    base_id: str
    origin: str
    race: str
    voice: str
    archetype: str
    start: dict[str, float]
    suspicion: float

    @property
    def ring(self) -> str:
        return ORIGINS[self.origin]

    @property
    def side(self) -> str:
        return ORIGIN_WORDS[self.origin]


@dataclass(frozen=True)
class Person:
    key: str
    name: str
    plugin: str
    base_id: str | None


@dataclass(frozen=True)
class Company:
    plugin: str
    key: str
    name: str
    area: str
    hold: str
    soldiers: tuple[Soldier, ...]
    people: dict[str, Person]

    def soldier_by_base(self, plugin: str | None, base_id: str | None) -> Soldier | None:
        if (plugin or "").lower() != self.plugin.lower() or not base_id:
            return None
        want = int(base_id, 16) & 0xFFFFFF
        return next((s for s in self.soldiers if int(s.base_id, 16) & 0xFFFFFF == want), None)

    def soldier(self, key: str) -> Soldier | None:
        return next((s for s in self.soldiers if s.key == key), None)

    def person_key(self, plugin: str | None, base_id: str | None, name: str | None = None) -> str | None:
        """Which questline person (idolaf, adrianne, ...) this is, by Skyrim.esm base ID, else by exact name."""
        for p in self.people.values():
            if p.base_id and base_id and (plugin or "").lower() == p.plugin.lower() \
                    and int(p.base_id, 16) & 0xFFFFFF == int(base_id, 16) & 0xFFFFFF:
                return p.key
        if name:
            return next((p.key for p in self.people.values() if p.name.lower() == name.strip().lower()), None)
        return None


def _soldier(d: dict) -> Soldier:
    if d["origin"] not in ORIGINS:
        raise ValueError(f"soldier {d['key']}: unknown origin {d['origin']!r}")
    start = {k: float(d.get("start", {}).get(k, 0.5)) for k in MEASURES}
    return Soldier(str(d["key"]), str(d["name"]), str(d["base_id"]), d["origin"], str(d.get("race", "")),
                   str(d.get("voice", "")), str(d.get("archetype", "")), start, float(d.get("suspicion", 0.0)))


@lru_cache(maxsize=1)
def company() -> Company:
    raw = json.loads((DATA / "company.json").read_text(encoding="utf-8"))
    soldiers = tuple(_soldier(s) for s in raw["soldiers"])
    if len({s.key for s in soldiers}) != len(soldiers) or len({s.base_id for s in soldiers}) != len(soldiers):
        raise ValueError("two soldiers share a key or a base form ID")
    if len({s.name.split()[0].lower() for s in soldiers}) != len(soldiers):
        raise ValueError("two soldiers share a first name (orders by name would be ambiguous)")
    people = {k: Person(k, str(p["name"]), str(p.get("plugin", "Skyrim.esm")), p.get("base_id"))
              for k, p in raw.get("people", {}).items()}
    c = raw["company"]
    return Company(str(raw["plugin"]), str(c["key"]), str(c["name"]), str(c["area"]), str(c.get("hold", "")),
                   soldiers, people)
