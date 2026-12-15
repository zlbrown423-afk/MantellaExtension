"""Reads ``data/crisis.json`` once and checks it, so a typo fails loudly in tests rather than quietly in play."""
from __future__ import annotations

import json
import os
from functools import lru_cache

from livingworld.crisis import DIMENSIONS

DATA = os.path.join(os.path.dirname(__file__), "data", "crisis.json")
SEED = os.path.join(os.path.dirname(__file__), "data", "embassy_seed.json")


def _check(cfg: dict) -> dict:
    parties = set(cfg["parties"])
    for pair, dims in cfg["stances"].items():
        a, b = pair.split(">")
        if a not in parties or b not in parties or a == b:
            raise ValueError(f"crisis.json: bad stance pair {pair!r}")
        for d in dims:
            if d not in DIMENSIONS:
                raise ValueError(f"crisis.json: bad dimension {d!r} in {pair}")
    for kind, eff in cfg["effects"].items():
        for key in eff.get("stance", {}):
            pair, dim = key.split(".")
            a, b = pair.split(">")
            if a not in parties or b not in parties or dim not in DIMENSIONS:
                raise ValueError(f"crisis.json: bad stance move {key!r} in effect {kind}")
    chain = cfg["detention"]["thalmor_transfer_chain"]
    if any(s not in cfg["detention"]["sites"] for s in chain):
        raise ValueError("crisis.json: transfer chain names an unknown site")
    return cfg


@lru_cache(maxsize=1)
def cfg() -> dict:
    with open(DATA, encoding="utf-8") as fh:
        return _check(json.load(fh))


def key() -> str:
    return cfg()["crisis_key"]


def party_name(p: str) -> str:
    return cfg()["parties"].get(p, p)


def up(text: str) -> str:
    """First letter upper case, the rest left alone ('the Thalmor' -> 'The Thalmor')."""
    return text[:1].upper() + text[1:]


def effect(kind: str) -> dict:
    found = cfg()["effects"].get(kind)
    if found is None:
        raise KeyError(f"no crisis effect {kind!r}")
    return found


def site_name(site: str | None) -> str:
    if not site:
        return "somewhere unknown"
    return cfg()["detention"]["sites"].get(site, site.replace("_", " "))


def load_seed(path: str | None = None) -> dict:
    with open(path or SEED, encoding="utf-8") as fh:
        return json.load(fh)
