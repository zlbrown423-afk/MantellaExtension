"""Networks, authority and topics, read from ``data/`` (see each file's ``_about``)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).parent / "data"
CLASSIFICATIONS = ("public", "internal", "restricted", "secret")
TOPICS = ("security", "crime", "commerce", "civic", "politics", "covert")
STATUSES = ("unverified", "supported", "corroborated", "verified")


def rank(classification: str) -> int:
    return CLASSIFICATIONS.index(classification)


@dataclass(frozen=True)
class Brief:
    seat: str
    topics: tuple[str, ...]
    only: str | None = None          # 'verified': only items at that status


@dataclass(frozen=True)
class Seat:
    key: str
    title: str
    holder: object                   # 'player' | dict
    clearance: str
    topics: tuple[str, ...]
    compartments: tuple[str, ...]
    reports_to: tuple[str, ...]
    briefs: tuple[Brief, ...]
    tasks: tuple[str, ...]
    remote: bool
    channel: str | None

    def cleared(self, classification: str, compartment: str | None) -> bool:
        return rank(classification) <= rank(self.clearance) and (compartment is None or compartment in self.compartments)

    def covers(self, topic: str) -> bool:
        return topic in self.topics


@dataclass(frozen=True)
class Network:
    key: str
    name: str
    hold: str
    area: str
    political_people: tuple[str, ...]
    political_places: tuple[str, ...]
    seats: tuple[Seat, ...]
    courier_days: float
    report_hour: int

    def seat(self, key: str) -> Seat | None:
        return next((s for s in self.seats if s.key == key), None)

    def is_political(self, *, person: str | None = None, place: str | None = None) -> bool:
        if person and person.lower() in {p.lower() for p in self.political_people}:
            return True
        if place:
            low = place.lower()
            return any(p.lower().removeprefix("the ") in low for p in self.political_places)
        return False


def _seat(s: dict) -> Seat:
    clearance = s.get("clearance", "internal")
    if clearance not in CLASSIFICATIONS:
        raise ValueError(f"seat {s['key']}: unknown clearance {clearance!r}")
    topics = tuple(s.get("topics") or ())
    bad = [t for t in topics if t not in TOPICS]
    if bad:
        raise ValueError(f"seat {s['key']}: unknown topics {bad}")
    briefs = tuple(Brief(b["seat"], tuple(b.get("topics") or ()), b.get("only")) for b in s.get("briefs") or ())
    return Seat(s["key"], s.get("title", s["key"]), s["holder"], clearance, topics, tuple(s.get("compartments") or ()),
                tuple(s.get("reports_to") or ()), briefs, tuple(s.get("tasks") or ()), bool(s.get("remote")),
                s.get("channel"))


def _network(d: dict) -> Network:
    seats = tuple(_seat(s) for s in d["seats"])
    keys = {s.key for s in seats}
    for s in seats:
        for target in list(s.reports_to) + [b.seat for b in s.briefs] + list(s.tasks):
            if target not in keys:
                raise ValueError(f"network {d['key']}: seat {s.key} names unknown seat {target!r}")
    pol = d.get("political") or {}
    return Network(d["key"], d.get("name", d["key"]), d["hold"], d.get("area", d["hold"]),
                   tuple(pol.get("people") or ()), tuple(pol.get("places") or ()), seats,
                   float(d.get("courier_days", 2.0)), int(d.get("report_hour", 18)))


@lru_cache(maxsize=1)
def networks() -> tuple[Network, ...]:
    out = []
    for p in sorted((DATA / "networks").glob("*.json")):
        with open(p, encoding="utf-8") as f:
            out.append(_network(json.load(f)))
    return tuple(out)


def by_key(key: str) -> Network | None:
    return next((n for n in networks() if n.key == key), None)


@dataclass(frozen=True)
class Action:
    key: str
    category: str
    needs: str | None
    words: str
    seats: tuple[str, ...]
    topics: tuple[str, ...]


@lru_cache(maxsize=1)
def _authority() -> dict:
    with open(DATA / "authority.json", encoding="utf-8") as f:
        return json.load(f)


@lru_cache(maxsize=1)
def actions() -> dict[str, Action]:
    out = {}
    for k, a in _authority()["actions"].items():
        if a["category"] not in ("A", "B", "C"):
            raise ValueError(f"action {k}: category must be A, B or C")
        if a.get("needs") and a["needs"] not in STATUSES:
            raise ValueError(f"action {k}: unknown status {a['needs']!r}")
        out[k] = Action(k, a["category"], a.get("needs"), a.get("words", k), tuple(a.get("seats") or ()),
                        tuple(a.get("topics") or ()))
    return out


def offscreen() -> dict:
    return dict(_authority().get("offscreen") or {})


@lru_cache(maxsize=1)
def topic_rules() -> dict:
    with open(DATA / "topics.json", encoding="utf-8") as f:
        return json.load(f)


def topic_of_act(act: str | None) -> str | None:
    for topic, acts in topic_rules()["acts"].items():
        if act in acts:
            return topic
    return None


def topic_of_event(etype: str | None) -> str | None:
    for topic, prefixes in topic_rules()["events"].items():
        if etype and any(etype == p or etype.startswith(p) for p in prefixes):
            return topic
    return None


def topic_of_text(text: str) -> str:
    low = (text or "").lower()
    for topic, words in topic_rules()["words"].items():
        if any(w in low for w in words):
            return topic
    return "civic"
