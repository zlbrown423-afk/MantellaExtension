"""Fights and swims the game reports, kept only as plain facts on the save timeline.

The hygiene (dirt) system that used to read these is gone (removed 2026-12-04). Two things still need them:

* a fight record must count once, even when the game sends it again after an older save is loaded (guard duty
  counts bandit fights from it);
* a swim washes off the mess after an intimate scene (``intimacy/climax.py``).

They go into the existing ``hygiene_change`` table (migration 006, kept so old saves and databases still open),
with no dirt or blood: nothing works out how clean anyone is any more.
"""
from __future__ import annotations


def record(db, npc_id: int, gt: float, cause: str, game_key: str | None) -> bool:
    """Store a ``fight`` or ``swim``. False when this game record was already stored on the visible timeline."""
    if cause not in ("fight", "swim"):
        raise ValueError(cause)
    if game_key is not None and db.execute("SELECT 1 FROM v_hygiene_change WHERE game_key = ? LIMIT 1",
                                           (game_key,)).fetchone():
        return False
    timeline = db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]
    cur = db.execute("INSERT OR IGNORE INTO hygiene_change (timeline_id, npc_id, game_time, cause, game_key)"
                     " VALUES (?,?,?,?,?)", (timeline, npc_id, gt, cause, game_key))
    return cur.rowcount > 0
