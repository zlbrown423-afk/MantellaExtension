"""Support for each element of a matter's offence, from independent sources.

For one element: take every standing exhibit that bears on it; cap each bearing by its class, by whether its class
can carry that facet alone, by whether an item was ever seen by the game, and by a conflict of interest; keep the
strongest per root; combine the roots as independent (1 minus the product of 1 minus each). Contradiction is the
same over 'contradicts' bearings. A tenth retelling of one rumour adds nothing; a second witness adds a lot.

Intent is never established without words (testimony of what was said, a letter, a record) unless two independent
sources show it. Numbers live in ``evidence/data/standards.json``.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from livingworld.evidence import records as R, standards as ST

ESTABLISHED, SUPPORTED, DISPUTED, UNSUPPORTED = "established", "supported", "disputed", "unsupported"
CLOSE = ("spouse", "partner", "courting", "betrothed", "close_friend")
HOSTILE = ("rival", "enemy")


@dataclass
class Support:
    element_key: str
    facet: str
    support: float = 0.0
    contradiction: float = 0.0
    roots: list[str] = field(default_factory=list)            # independent roots that support it
    contra_roots: list[str] = field(default_factory=list)
    classes: list[str] = field(default_factory=list)
    exhibits: list[int] = field(default_factory=list)
    status: str = UNSUPPORTED

    @property
    def corroborated(self) -> bool:
        return len(self.roots) >= 2

    @property
    def met(self) -> bool:
        return self.status in (ESTABLISHED, SUPPORTED)


def _relation(db, a: int, b: int) -> tuple[str | None, str | None]:
    row = db.execute("SELECT kinship, status FROM v_relationship WHERE from_id = ? AND to_id = ?", (a, b)).fetchone()
    return (row[0], row[1]) if row else (None, None)


def conflict(db, matter_id: int, source_id: int | None, bearing: str) -> list[str]:
    """Reasons a source has a stake in what they are saying, in the direction they are saying it."""
    if source_id is None:
        return []
    out: list[str] = []
    suspects = R.suspects(db, matter_id)
    stake = {p.role for p in R.parties(db, matter_id) if p.npc_id == source_id}
    notes = [p.interest_note for p in R.parties(db, matter_id) if p.npc_id == source_id and p.interest_note]
    if bearing == "contradicts":
        if source_id in suspects:
            out.append("the suspect speaking in their own defence")
        for s in suspects:
            kin, status = _relation(db, source_id, s)
            if kin or status in CLOSE:
                out.append("close to the suspect")
                break
    else:
        if stake & {"complainant", "victim"}:
            out.append("has a stake as the complainant")
        for s in suspects:
            if s == source_id:
                continue
            _, status = _relation(db, source_id, s)
            if status in HOSTILE:
                out.append("is the suspect's rival or enemy")
                break
    out += notes
    return out


def element_support(db, matter_id: int, element_key: str, excluded: tuple[int, ...] | list[int] = ()) -> Support:
    """Support for one element. ``excluded``: exhibit ids a court ruled out (the legal layer's admissibility)."""
    m = R.get(db, matter_id)
    el = m.offense.element(element_key)
    if el is None:
        raise KeyError(element_key)
    st = ST.standards()
    out = Support(element_key, el.facet)
    best: dict[str, dict[str, float]] = {"supports": {}, "contradicts": {}}
    worded = False
    rows = db.execute(
        "SELECT e.exhibit_id, e.class, e.source_id, e.root_key, e.root_known, e.game_verified, e.standing,"
        " b.bearing, b.weight FROM v_exhibit e JOIN exhibit_bearing b ON b.exhibit_id = e.exhibit_id"
        " WHERE e.matter_id = ? AND b.element_key = ?", (matter_id, element_key)).fetchall()
    for exhibit_id, cls, source_id, root, root_known, verified, standing, bearing, weight in rows:
        if standing in ("retracted", "found_fabricated") or exhibit_id in excluded:
            continue
        w = min(weight, st["class_max"][cls])
        if el.facet not in st["class_facets"][cls]:
            w = min(w, st["off_facet_cap"])
        if cls in ("DOCUMENTARY_EVIDENCE", "PHYSICAL_EVIDENCE") and not verified:
            w = min(w, st["unverified_item_cap"])
        if not root_known and cls not in ("RUMOR", "UNVERIFIED_ALLEGATION"):
            w = min(w, st["unknown_root_cap"])
        if conflict(db, matter_id, source_id, bearing):
            w *= st["conflict_factor"]
        if standing == "impeached":
            w *= st["impeached_factor"]
        if w <= 0:
            continue
        pool = best[bearing]
        pool[root] = max(pool.get(root, 0.0), w)
        if bearing == "supports":
            out.exhibits.append(exhibit_id)
            if cls not in out.classes:
                out.classes.append(cls)
            if cls in st["word_classes"] and w >= st["supported"] - 0.2:
                worded = True
    out.support = _combine(best["supports"].values())
    out.contradiction = _combine(best["contradicts"].values())
    out.roots = sorted(best["supports"])
    out.contra_roots = sorted(best["contradicts"])
    if el.facet == "intent" and not worded and len(out.roots) < 2:
        out.support = min(out.support, st["intent_without_words_cap"])
    out.support, out.contradiction = round(out.support, 4), round(out.contradiction, 4)
    out.status = _status(out.support, out.contradiction)
    return out


def _combine(weights) -> float:
    miss = 1.0
    for w in weights:
        miss *= (1.0 - max(0.0, min(1.0, w)))
    return 1.0 - miss


def _status(support: float, contra: float) -> str:
    st = ST.standards()
    if support >= st["disputed"] and contra >= st["disputed"]:
        return DISPUTED
    if support >= st["established"] and contra < st["established_max_contra"]:
        return ESTABLISHED
    if support >= st["supported"] and contra < support:
        return SUPPORTED
    return UNSUPPORTED


def all_support(db, matter_id: int, excluded=()) -> list[Support]:
    m = R.get(db, matter_id)
    return [element_support(db, matter_id, e.key, excluded) for e in m.offense.elements]


def missing_elements(db, matter_id: int, excluded=()) -> list[str]:
    """Elements not yet supported (or disputed), in the offence's own order."""
    return [s.element_key for s in all_support(db, matter_id, excluded) if not s.met]


def corroborated_exhibits(db, matter_id: int) -> set[int]:
    """Exhibits that agree with an independent source on some element (the CORROBORATED_EVIDENCE label)."""
    out: set[int] = set()
    for s in all_support(db, matter_id):
        if s.corroborated:
            out.update(s.exhibits)
    return out


def contradictory_exhibits(db, matter_id: int) -> set[int]:
    """Exhibits that contradict an element (the CONTRADICTORY_EVIDENCE label)."""
    return {r[0] for r in db.execute(
        "SELECT DISTINCT e.exhibit_id FROM v_exhibit e JOIN exhibit_bearing b ON b.exhibit_id = e.exhibit_id"
        " WHERE e.matter_id = ? AND b.bearing = 'contradicts' AND e.standing NOT IN ('retracted','found_fabricated')",
        (matter_id,))}
