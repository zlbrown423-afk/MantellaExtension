"""Test commands said in conversation ("debug company status"), when MANTELLA_LW_COMPANY_DEBUG allows them.

* ``debug company status``: the unit's measures and who is enrolled;
* ``debug company commission``: the commission's steps.
Read-only: nothing here changes the world.
"""
from __future__ import annotations

from livingworld.company import measures as M
from livingworld.company import store as S


def run(db, command: str, npc_id: int | None, now: float) -> str | None:
    words = (command or "").lower().split()
    if "company" not in words:
        return None
    if "commission" in words:
        steps = S.commission(db)
        if not steps:
            return "company: no commission yet"
        return "company commission: " + "; ".join(f"{s.status} {s.price}g paid {s.paid}" for s in steps)
    st = M.status(db)
    people = ", ".join(S.name(db, p.npc_id) for p in S.soldiers(db)) or "nobody yet"
    return f"company: {st.soldiers} enrolled ({people}); " + "; ".join(st.lines())
