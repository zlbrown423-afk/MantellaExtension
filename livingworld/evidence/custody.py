"""E0: chain of custody for news passed on in conversation (gap G1 of the audit).

Before this, every conversation in which someone said "Maven bribes the guard" made a brand-new claim with no link
to where the teller had it from, so hearing one rumour from three people moved the listener's view three times
and looked like three sources. Now:

* when the teller already holds a matching claim about that person (seen, or heard from someone), the listener
  gets a copy of *that* claim, with ``parent_know_id`` pointing at the teller's copy;
* when the listener already holds the same news (the same claim, or a report in other words), nothing new is
  written and their view does not move again.

"Matching" is the content-word test the provenance rules already use (memory/provenance.py), in both directions.
Part of the evidence layer: off with ``MANTELLA_LW_EVIDENCE=0``.
"""
from __future__ import annotations

from livingworld.evidence import enabled  # noqa: F401  (re-exported for callers)
from livingworld.memory import provenance


def same_news(a: str, b: str) -> bool:
    return bool(a and b) and provenance.matches(a, b) and provenance.matches(b, a)


def _phrase(db, row, names: dict[int, str]) -> str:
    """What a held claim says, after the subject's name: 'reported' claims keep their words, others are rebuilt."""
    if row["act"] in ("reported", "declared"):
        return row["detail"] or ""
    from livingworld.social import acts
    obj = ""
    if row["object_id"] is not None:
        obj = names.get(row["object_id"]) or (db.execute("SELECT display_name FROM npc WHERE npc_id = ?",
                                                         (row["object_id"],)).fetchone() or [""])[0]
    return f"{acts.act(row['act']).verb} {obj}{row['detail'] or ''}".strip()


def _held(db, holder: int, about: int):
    return db.execute("SELECT * FROM v_claim_knowledge WHERE holder_id = ? AND subject_id = ? ORDER BY learned_gt DESC",
                      (holder, about)).fetchall()


def already_holds(db, holder: int, about: int, did: str, names: dict[int, str]) -> bool:
    return any(same_news(did, _phrase(db, r, names)) for r in _held(db, holder, about))


def teller_copy(db, teller: int, about: int, did: str, names: dict[int, str]) -> dict | None:
    """The teller's own copy of the news, when they hold it: witnessed copies first."""
    rows = sorted(_held(db, teller, about), key=lambda r: 0 if r["origin"] == "witnessed" else 1)
    for r in rows:
        if same_news(did, _phrase(db, r, names)):
            return {"claim_id": r["claim_id"], "know_id": r["know_id"], "believed": r["believed"] or 0.5,
                    "act": r["act"], "object_id": r["object_id"], "valence": r["valence"]}
    return None
