"""The unit's measures, read from what happened (``company_measure`` deltas, results, relationships, postings).

Nothing here is ever set from a menu: every value is a start of 0.5 plus the recorded changes, clamped to 0..1.

* discipline, morale, training: per soldier; the unit's value is the soldiers' mean plus any unit-wide change;
* civilian_trust: the unit only;
* cohesion: never stored. It is read live from the relationship view across Legion-Stormcloak pairs only: the mean
  of (trust + respect) / 2 minus suspicion, in both directions, mapped from -1..1 to 0..1;
* readiness: the mean of training, discipline and cohesion, scaled by the share of soldiers fit for duty and the
  share equipped (armour presented).
"""
from __future__ import annotations

from dataclasses import dataclass

from livingworld.company import COMPANY
from livingworld.company import store as S
from livingworld.wardens import store as W

START = 0.5
SOLDIER_KEYS = ("discipline", "morale", "training")
WORDS = ((0.8, "excellent"), (0.65, "good"), (0.5, "fair"), (0.35, "uneasy"), (0.0, "poor"))


def word(v: float | None) -> str:
    if v is None:
        return "unknown"
    return next(w for t, w in WORDS if v >= t)


def _clamp(v: float) -> float:
    return max(0.0, min(1.0, v))


def _sum(db, scope: str, key: str, npc_id: int | None) -> float:
    if scope == "unit":
        r = db.execute("SELECT COALESCE(SUM(delta), 0) FROM v_company_measure WHERE company = ? AND scope = 'unit'"
                       " AND key = ?", (COMPANY, key)).fetchone()
    else:
        r = db.execute("SELECT COALESCE(SUM(delta), 0) FROM v_company_measure WHERE company = ? AND scope = 'soldier'"
                       " AND key = ? AND npc_id = ?", (COMPANY, key, npc_id)).fetchone()
    return float(r[0])


def soldier_value(db, npc_id: int, key: str) -> float:
    return _clamp(START + _sum(db, "soldier", key, npc_id))


def cohesion(db) -> float | None:
    """None until there is at least one pair from opposite sides."""
    people = S.soldiers(db)
    legion = [p.npc_id for p in people if p.origin == "legion"]
    storm = [p.npc_id for p in people if p.origin == "stormcloak"]
    if not legion or not storm:
        return None
    total, n = 0.0, 0
    for a in legion:
        for b in storm:
            for x, y in ((a, b), (b, a)):
                f = S.feelings(db, x, y)
                total += (f.get("trust", 0.0) + f.get("respect", 0.0)) / 2 - f.get("suspicion", 0.0)
                n += 1
    return _clamp((total / n + 1.0) / 2.0)


def equipped_share(db) -> float:
    people = S.soldiers(db)
    if not people:
        return 0.0
    got = {r["npc_id"] for r in db.execute("SELECT npc_id FROM v_company_result WHERE company = ? AND kind = 'armour'",
                                           (COMPANY,))}
    return sum(1 for p in people if p.npc_id in got) / len(people)


def fit_share(db) -> float:
    people = S.soldiers(db)
    if not people:
        return 0.0
    return sum(1 for p in people if W.state_of(db, p.npc_id) == "available") / len(people)


@dataclass(frozen=True)
class Status:
    soldiers: int
    discipline: float | None
    morale: float | None
    training: float | None
    cohesion: float | None
    civilian_trust: float
    readiness: float | None

    def lines(self) -> list[str]:
        return [f"Readiness: {word(self.readiness)}", f"Discipline: {word(self.discipline)}",
                f"Cohesion: {word(self.cohesion)}", f"Morale: {word(self.morale)}",
                f"Civilian trust: {word(self.civilian_trust)}", f"Training: {word(self.training)}"]


def status(db) -> Status:
    people = S.soldiers(db)
    unit: dict[str, float | None] = {}
    for key in SOLDIER_KEYS:
        if people:
            unit[key] = _clamp(sum(soldier_value(db, p.npc_id, key) for p in people) / len(people)
                               + _sum(db, "unit", key, None))
        else:
            unit[key] = None
    coh = cohesion(db)
    trust = _clamp(START + _sum(db, "unit", "civilian_trust", None))
    ready = None
    if people and coh is not None:
        base = (unit["training"] + unit["discipline"] + coh) / 3
        ready = _clamp(base * (0.5 + 0.5 * fit_share(db)) * (0.6 + 0.4 * equipped_share(db))
                       + _sum(db, "unit", "readiness", None))
    return Status(len(people), unit["discipline"], unit["morale"], unit["training"], coh, trust, ready)
