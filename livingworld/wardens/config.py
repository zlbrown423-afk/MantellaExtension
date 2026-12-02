"""Detachment and authority definitions, read from ``data/*.json`` (see each file's ``_about``)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).parent / "data"
LEVELS = ("independent", "conditional", "player")


@dataclass(frozen=True)
class Person:
    name: str
    plugin: str
    base_id: str
    ref_id: str
    sex: str | None = None
    enabled: bool = True


@dataclass(frozen=True)
class Post:
    key: str
    name: str
    staff: int
    day_hours: tuple[int, int]
    marker: str | None
    words: tuple[str, ...] = ()


@dataclass(frozen=True)
class Detachment:
    key: str
    name: str
    area: str
    hold: str | None
    public_org: str | None        # None = an open detachment, nobody undercover
    public_role: str | None
    public_name: str | None
    commander: Person
    doctrine: dict[str, float]
    doctrine_note: str
    default_count: int
    posts: tuple[Post, ...]
    wardens: tuple[Person, ...]

    def post(self, key: str) -> Post | None:
        return next((p for p in self.posts if p.key == key), None)

    @property
    def undercover(self) -> bool:
        return self.public_org is not None


@dataclass(frozen=True)
class Rule:
    kind: str
    level: str
    words: str
    min_available: int | None = None
    max_risk: float | None = None


def _hours(v) -> tuple[int, int]:
    a, b = int(v[0]) % 24, int(v[1]) % 24
    if a == b:
        raise ValueError(f"post hours {v!r} start and end at the same hour")
    return a, b


def _person(p: dict, default_enabled: bool = True) -> Person:
    return Person(str(p["name"]), str(p["plugin"]), str(p["base_id"]), str(p["ref_id"]), p.get("sex"),
                  bool(p.get("enabled", default_enabled)))


def _detachment(d: dict) -> Detachment:
    cover = d.get("undercover") or {}
    cmd = d["commander"]
    posts = tuple(Post(str(p["key"]), str(p["name"]), max(0, int(p.get("staff", 1))), _hours(p.get("day_hours", [6, 20])),
                       p.get("marker"), tuple(str(w).lower() for w in p.get("words", []))) for p in d.get("posts", []))
    if len({p.key for p in posts}) != len(posts):
        raise ValueError(f"detachment {d['key']}: two posts share a key")
    wardens = tuple(_person(w) for w in d.get("wardens", []))
    if len({w.ref_id for w in wardens}) != len(wardens):
        raise ValueError(f"detachment {d['key']}: two wardens share a reference")
    return Detachment(str(d["key"]), str(d["name"]), str(d["area"]), d.get("hold"), cover.get("public_org"),
                      cover.get("public_role"), cover.get("public_name"), _person(cmd),
                      {k: float(v) for k, v in (cmd.get("doctrine") or {}).items()}, str(cmd.get("doctrine_note", "")),
                      int(d.get("default_count", sum(p.staff for p in posts))), posts, wardens)


@lru_cache(maxsize=1)
def detachments() -> tuple[Detachment, ...]:
    raw = json.loads((DATA / "detachments.json").read_text(encoding="utf-8"))
    out = tuple(_detachment(d) for d in raw["detachments"])
    if len({d.key for d in out}) != len(out):
        raise ValueError("two detachments share a key")
    return out


def by_key(key: str) -> Detachment | None:
    return next((d for d in detachments() if d.key == key), None)


@lru_cache(maxsize=1)
def rules() -> dict[str, Rule]:
    raw = json.loads((DATA / "authority.json").read_text(encoding="utf-8"))
    out = {}
    for kind, r in raw["decisions"].items():
        if r["level"] not in LEVELS:
            raise ValueError(f"authority {kind}: unknown level {r['level']!r}")
        out[kind] = Rule(kind, r["level"], str(r.get("words", kind)), r.get("min_available"), r.get("max_risk"))
    return out
