"""The player's post at court: Clerk of the Court, an office_term of the law package (migration 034).

Appointment, suspension and restoration are office_term / office_term_change rows, so the law package and the
governance engine agree on who holds the office. The spending limit is the latest weekly review's, else the base.
"""
from __future__ import annotations

from dataclasses import dataclass

from livingworld.governance import OFFICE, core
from livingworld.governance import data as D
from livingworld.law import offices as OF


@dataclass(frozen=True)
class Post:
    holder_id: int | None
    status: str                  # active | suspended | removed | resigned | replaced | none
    limit: int
    since_gt: float | None

    @property
    def active(self) -> bool:
        return self.status == "active"


def post(db, player: int | None = None) -> Post:
    """The player's post (status 'none' when they do not hold it)."""
    player = player if player is not None else core.player_id(db)
    h = OF.holder(db, D.hold(), OFFICE)
    if h is None or player is None or h.npc_id != player:
        return Post(None, "none", 0, None)
    since = None
    if h.term_id is not None:
        r = db.execute("SELECT COALESCE((SELECT MAX(c.game_time) FROM office_term_change c WHERE c.term_id = t.term_id),"
                       " t.start_gt) FROM office_term t WHERE t.term_id = ?", (h.term_id,)).fetchone()
        since = r[0] if r else None
    return Post(player, h.status, limit(db, player), since)


def limit(db, player: int) -> int:
    r = db.execute("SELECT limit_gold FROM v_admin_standing WHERE hold = ? AND player_id = ?"
                   " ORDER BY week DESC, standing_id DESC LIMIT 1", (D.hold(), player)).fetchone()
    return int(r[0]) if r else int(D.authority()["base_limit"])


def appoint(db, player: int, gt: float, reason: str = "appointed by the steward with the Jarl's leave") -> Post:
    current = post(db, player)
    if current.status in ("active", "suspended"):
        return current
    steward = core.official_id(db, "steward")
    eid = core.event(db, "gov.appointed", gt, [player] + ([steward] if steward else []),
                     {"office": OFFICE, "hold": D.hold()})
    OF.appoint(db, D.hold(), OFFICE, gt, holder_id=player, appointed_by=steward, reason=reason, cause_event_id=eid)
    core.notice(db, "You are now Clerk of the Court at Dragonsreach. Petitions will come to the steward's desk.", gt)
    for role in ("steward", "jarl"):
        core.know(db, core.official_id(db, role), player, f"{core.name_of(db, player)} was made Clerk of the Court",
                  gt, eid, predicate="court_office", importance=0.6)
    return post(db, player)


def set_status(db, player: int, status: str, gt: float, reason: str) -> Post:
    """Suspend ('suspended') or restore ('active') the player's post; removal ends it."""
    if post(db, player).status == "none":
        raise ValueError("the player holds no post")
    eid = core.event(db, f"gov.post_{status}", gt, [player], {"office": OFFICE, "reason": reason})
    OF.set_status(db, D.hold(), OFFICE, status, gt, reason=reason, cause_event_id=eid)
    return post(db, player)


def eligible_for_offer(db, player: int) -> bool:
    """Proventus may offer the post: the player has none, has met him, and the Jarl thinks well enough of them."""
    if post(db, player).status != "none" or core.official_id(db, "steward") is None:
        return False
    jarl = core.regard(db, core.official_id(db, "jarl"), player)
    return jarl is not None and jarl >= float(D.authority()["offer_regard"])
