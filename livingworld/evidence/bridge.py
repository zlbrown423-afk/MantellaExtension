"""The guard's arrest rules read investigations (guard/arrest.py ``evidence``).

A matter in the guard's hold that names this person as a suspect counts towards an arrest only as far as the
evidence identifies them: the support for the offence's identity element, never the bare suspicion. Unverified
matters, closed ones and dismissed ones add nothing; a matter the court has decided against them counts in full.
"""
from __future__ import annotations

from livingworld.evidence import enabled, records as R, support as SU

COUNTS = ("UNDER_INVESTIGATION", "SUBSTANTIATED", "FORMALLY_CHARGED", "ESTABLISHED_BY_AUTHORITY")


def arrest_grounds(db, hold: str | None, npc_id: int) -> list[tuple[str, str, float, int]]:
    """(offence key, why, strength 0..1, matter id) for each matter that identifies ``npc_id`` as the culprit."""
    if not enabled():
        return []
    out = []
    for m in R.matters(db, statuses=COUNTS, party_id=npc_id):
        if npc_id not in R.suspects(db, m.matter_id):
            continue
        if hold and m.jurisdiction and m.jurisdiction.casefold() != hold.casefold():
            continue
        identity = next((e for e in m.offense.elements if e.facet == "identity"), None)
        if identity is None:
            continue
        s = SU.element_support(db, m.matter_id, identity.key)
        strength = 1.0 if m.status == "ESTABLISHED_BY_AUTHORITY" else (s.support if s.met else 0.0)
        if strength <= 0:
            continue
        out.append((m.offense_key, f"named in the investigation of {m.title.rstrip('.')} ({s.status})",
                    round(min(1.0, strength), 3), m.matter_id))
    return out
