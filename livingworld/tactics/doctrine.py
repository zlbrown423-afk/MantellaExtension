"""Doctrine: how one leader (or one person on their own) weighs the odds. From a preset, a commander's own entry,
or the person's Living World traits (``social/traits.py``: bold, temper, dominance, anxiety, greedy, law, loyal)."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, replace
from functools import lru_cache

DATA = os.path.join(os.path.dirname(__file__), "data", "doctrines.json")
FIELDS = ("caution", "aggression", "ambition", "discipline", "desperation")


@dataclass(frozen=True)
class Doctrine:
    caution: float = 0.5
    aggression: float = 0.5
    ambition: float = 0.5
    discipline: float = 0.5
    desperation: float = 0.1
    prefers_detention: bool = False
    name: str = "average"

    def with_(self, **kw) -> "Doctrine":
        clean = {k: _clip(v) if k in FIELDS else v for k, v in kw.items() if v is not None}
        return replace(self, **clean)


def _clip(v) -> float:
    return max(0.0, min(1.0, float(v)))


@lru_cache(maxsize=1)
def presets() -> dict[str, Doctrine]:
    with open(DATA, encoding="utf-8") as fh:
        raw = json.load(fh)["presets"]
    out = {}
    for key, vals in raw.items():
        out[key] = Doctrine(**{k: _clip(vals[k]) for k in FIELDS}, prefers_detention=bool(vals.get("prefers_detention")),
                            name=key)
    return out


def preset(key: str) -> Doctrine:
    found = presets().get(key)
    if found is None:
        raise KeyError(f"no doctrine preset {key!r}; known: {', '.join(sorted(presets()))}")
    return found


def from_dict(d: dict, base: str | None = None, name: str | None = None) -> Doctrine:
    """A commander's entry: a preset to start from plus any values it sets."""
    start = preset(base or d.get("preset") or "thalmor_soldier")
    return start.with_(**{k: d[k] for k in FIELDS if k in d},
                       prefers_detention=d.get("prefers_detention", start.prefers_detention),
                       name=name or d.get("name") or start.name)


def from_traits(traits: dict[str, float], base: Doctrine | None = None, name: str = "traits") -> Doctrine:
    """A person's own temperament, blended half and half with their role's preset (a timid man in uniform is still
    a soldier). Traits are 0..1 with 0.5 average; missing traits count as average."""
    t = {k: float(traits.get(k, 0.5)) for k in ("bold", "temper", "dominance", "anxiety", "greedy", "law", "loyal",
                                                 "reserve")}
    own = Doctrine(
        caution=_clip(0.5 * t["anxiety"] + 0.3 * (1 - t["bold"]) + 0.2 * t["reserve"]),
        aggression=_clip(0.5 * t["temper"] + 0.3 * t["dominance"] + 0.2 * t["bold"]),
        ambition=_clip(0.5 * t["greedy"] + 0.3 * t["dominance"] + 0.2 * t["bold"]),
        discipline=_clip(0.5 * t["law"] + 0.3 * t["loyal"] + 0.2 * (1 - t["temper"])),
        desperation=0.1)
    if base is None:
        return replace(own, name=name)
    mixed = {k: round((getattr(own, k) + getattr(base, k)) / 2, 3) for k in FIELDS if k != "desperation"}
    return replace(base, **mixed, name=f"{base.name}+{name}")


def wire(d: Doctrine) -> str:
    """The numbers the game's cut-down decision table reads: caution|aggression|ambition|discipline|desperation|detain,
    each 0..100 (Papyrus parses ints faster and more safely than floats)."""
    vals = [round(getattr(d, k) * 100) for k in FIELDS] + [1 if d.prefers_detention else 0]
    return "|".join(str(v) for v in vals)
